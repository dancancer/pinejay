"""图像向量：支持“用一句话找图”和“找相似照片”。需要可选依赖 semantic；没装或没开启时其余功能照常。"""
import importlib.util
import logging
import time

import numpy as np

from . import settings
from .store import record_error, retryable

log = logging.getLogger(__name__)


def installed() -> bool:
    return all(importlib.util.find_spec(m) for m in ("torch", "transformers"))


class Embedder:
    def __init__(self, model_name: str, threads: int):
        import torch
        from transformers import ChineseCLIPModel, ChineseCLIPProcessor
        torch.set_num_threads(threads)
        self.torch, self.name = torch, model_name
        self.model = ChineseCLIPModel.from_pretrained(model_name).eval()
        self.proc = ChineseCLIPProcessor.from_pretrained(model_name)

    @staticmethod
    def _unit(x) -> np.ndarray:
        # 不同 transformers 版本返回张量或带 pooler_output 的对象
        x = getattr(x, "pooler_output", x).detach().float().numpy()
        return (x / np.linalg.norm(x, axis=1, keepdims=True)).astype(np.float32)

    def images(self, images) -> np.ndarray:
        with self.torch.inference_mode():
            return self._unit(self.model.get_image_features(**self.proc(images=images, return_tensors="pt")))

    def text(self, text: str) -> np.ndarray:
        # get_text_features 依赖池化输出，而中文 CLIP 的文本模型不带池化层，
        # 这里按它的原始做法取最后一层 CLS 向量再投影
        with self.torch.inference_mode():
            inputs = self.proc(text=[text], return_tensors="pt", padding=True)
            return self._unit(self.model.text_projection(self.model.text_model(**inputs).last_hidden_state[:, 0, :]))[0]


PENDING_WHERE = f"""FROM photos p JOIN contents c ON c.id=p.content_id LEFT JOIN embeddings e ON e.content_id=c.id
                    WHERE c.preview_edge IS NOT NULL AND (e.content_id IS NULL OR e.model<>:model) AND {retryable('embed')}"""


def pending_count(conn, model: str) -> int:
    return conn.execute(f"SELECT COUNT(DISTINCT c.id) {PENDING_WHERE}", {"since": "9", "model": model}).fetchone()[0]


def run(ctx, limit: int) -> int:
    from PIL import Image
    s = settings.load(ctx.store.conn)
    if not s.semantic_enabled or not installed():
        return 0
    todo = ctx.store.conn.execute(
        f"SELECT p.id, c.id AS content_id, c.fingerprint {PENDING_WHERE} GROUP BY c.id ORDER BY p.taken_at DESC, p.id DESC LIMIT :limit",
        {"since": ctx.since, "limit": limit, "model": s.semantic_model}).fetchall()
    if not todo:
        return 0
    emb = ctx.embedder(s.semantic_model)
    ok, images = [], []
    for r in todo:
        try:
            with Image.open(ctx.cfg.image_path(r["fingerprint"], "thumb")) as im:
                images.append(im.convert("RGB"))
            ok.append(r)
        except OSError as exc:
            with ctx.store.tx() as c:
                record_error(c, r["id"], "embed", str(exc))
    vectors = emb.images(images) if images else []
    with ctx.store.tx() as c:
        c.executemany("INSERT OR REPLACE INTO embeddings(content_id, model, vec) VALUES(?,?,?)",
                      [(r["content_id"], s.semantic_model, v.tobytes()) for r, v in zip(ok, vectors)])
    return len(todo)


class VectorIndex:
    """全部向量载入内存检索，10 万张 × 512 维约 200MB；用到时才载入。"""

    def __init__(self):
        self._loaded: tuple | None = None

    def _load(self, conn, model: str):
        stamp = (model, *conn.execute("SELECT COUNT(*), COALESCE(MAX(content_id), 0) FROM embeddings WHERE model=?", (model,)).fetchone())
        cached = self._loaded
        # 整理期间向量不断增加，每次都重载太慢，一分钟内先用旧的
        if cached and (cached[0] == stamp or (cached[0][0] == model and cached[0][1] and time.monotonic() - cached[3] < 60)):
            return cached
        rows = conn.execute("SELECT content_id, vec FROM embeddings WHERE model=? ORDER BY content_id", (model,)).fetchall()
        ids = np.array([r[0] for r in rows], dtype=np.int64)
        mat = np.vstack([np.frombuffer(r[1], dtype=np.float32) for r in rows]) if rows else np.zeros((0, 1), dtype=np.float32)
        self._loaded = (stamp, ids, mat, time.monotonic())
        return self._loaded

    def vector(self, conn, model: str, content_id: int) -> np.ndarray | None:
        row = conn.execute("SELECT vec FROM embeddings WHERE content_id=? AND model=?", (content_id, model)).fetchone()
        return None if row is None else np.frombuffer(row[0], dtype=np.float32)

    def rank(self, conn, model: str, query: np.ndarray, candidates: list[tuple[int, int]]) -> list[tuple[int, float]]:
        """candidates 是 [(photo_id, content_id)]，返回 [(photo_id, 相似度)]，高的在前；还没有向量的不返回。"""
        _, ids, mat, _ = self._load(conn, model)
        if not len(ids) or not candidates:
            return []
        photos, contents = (np.array(x, dtype=np.int64) for x in zip(*candidates))
        at = np.searchsorted(ids, contents)
        found = (at < len(ids)) & (ids[np.minimum(at, len(ids) - 1)] == contents)
        scores = mat[at[found]] @ query
        photos = photos[found]
        order = np.lexsort((photos, -scores))
        return [(int(photos[i]), float(scores[i])) for i in order]
