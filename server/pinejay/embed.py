"""图像向量：支持“用一句话找图”和“找相似照片”。全部在本机完成；没开启时其余功能照常。"""
import importlib.util
import logging
import threading
import time
from pathlib import Path

import numpy as np

from . import models, onnxcut, settings, words
from .models import ModelFile
from .store import record_error, retryable

log = logging.getLogger(__name__)

MODEL = "chinese-clip-vit-b16-q8"
_REPO = ("Xenova/chinese-clip-vit-base-patch16", "f26904860903e70e050b8f48255e5f48401816e9")
FILES = (ModelFile(*_REPO, "onnx/model_quantized.onnx", "chinese-clip-vit-b16-q8.onnx", "a2c2849329eafb24100acec5a9421a39f8cb445296444c5c98855b69e5e7a751"),
         ModelFile(*_REPO, "vocab.txt", "chinese-clip-vocab.txt", "45bbac6b341c319adc98a532532882e91a9cefc0329aa57bac9ae761c27b291c"))
EDGE = 224
MEAN = np.array([0.48145466, 0.4578275, 0.40821073], dtype=np.float32)
STD = np.array([0.26862954, 0.26130258, 0.27577711], dtype=np.float32)
# 同一个意思用几种句式各算一遍取平均，比只算用户写的那几个字稳
PHRASES = {True: ("{}", "一张{}的照片", "照片里有{}"), False: ("{}", "a photo of {}", "a picture with {} in it")}
# 有些照片跟什么话都显得像。这是预先算好的“跟谁都像”的那部分（tools/search/common.py），搜索时减掉，剩下的分数才说明像不像
COMMON = np.load(Path(__file__).parent / "data" / f"common-{MODEL}.npy")
# 减掉之后，库里没有的内容最高约 0.04，真正相关的大多在 0.056 以上；还要够得上最像那张的七成
FLOOR, SHARE = 0.05, 0.7


def installed() -> bool:
    return importlib.util.find_spec("onnxruntime") is not None


def usable(cfg, conn) -> bool:
    """模型已经下好、也看过一些照片了，才值得按画面找。"""
    return models.present(cfg, FILES) and conn.execute("SELECT 1 FROM embeddings WHERE model=? LIMIT 1", (MODEL,)).fetchone() is not None


class Embedder:
    def __init__(self, files, threads: int):
        self.model, self.vocab = files
        self.threads = threads
        self._sessions: dict = {}
        self._lock = threading.Lock()

    def _session(self, output: str):
        """看图和读字各载入各的一半，用到哪半才载入哪半。"""
        with self._lock:
            if output not in self._sessions:
                import onnxruntime as ort
                options = ort.SessionOptions()
                options.intra_op_num_threads = self.threads
                self._sessions[output] = ort.InferenceSession(onnxcut.keep(Path(self.model).read_bytes(), output), options, providers=["CPUExecutionProvider"])
            return self._sessions[output]

    def _run(self, output: str, inputs: dict) -> np.ndarray:
        x = self._session(output).run([output], inputs)[0]
        return (x / np.linalg.norm(x, axis=1, keepdims=True)).astype(np.float32)

    def images(self, images) -> np.ndarray:
        from PIL import Image
        pixels = np.stack([np.asarray(im.convert("RGB").resize((EDGE, EDGE), Image.Resampling.BICUBIC), dtype=np.float32) for im in images])
        return self._run("image_embeds", {"pixel_values": ((pixels / 255 - MEAN) / STD).transpose(0, 3, 1, 2)})

    def text(self, text: str) -> np.ndarray:
        ids = np.array([words.encode(text, self.vocab)], dtype=np.int64)
        return self._run("text_embeds", {"input_ids": ids, "attention_mask": np.ones_like(ids)})[0]

    def query(self, text: str) -> np.ndarray:
        """搜索用的向量：与照片向量相乘，得到“比一般内容更像这句话多少”。"""
        chinese = any("\u3400" <= ch <= "\u9fff" for ch in text)
        mean = np.mean([self.text(p.format(text)) for p in PHRASES[chinese]], axis=0)
        return (mean / np.linalg.norm(mean) - COMMON).astype(np.float32)


def close_enough(ranked: list[tuple[int, float]]) -> int:
    """按相似程度排好的结果里，前多少张算得上相关。"""
    line = max(FLOOR, ranked[0][1] * SHARE) if ranked else 0
    return sum(score >= line for _, score in ranked)


_loaded: tuple | None = None
_load_lock = threading.Lock()


def shared(cfg, stopped=lambda: False) -> Embedder:
    """载入后占几百 MB 内存，后台整理和搜索共用一份。"""
    global _loaded
    with _load_lock:
        if _loaded is None or _loaded[0] != cfg.data_dir:
            _loaded = (cfg.data_dir, Embedder(models.fetch(cfg, FILES, stopped), threads=max(1, cfg.workers)))
        return _loaded[1]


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
        {"since": ctx.since, "limit": limit, "model": MODEL}).fetchall()
    if not todo:
        return 0
    emb = shared(ctx.cfg, ctx.stopped)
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
                      [(r["content_id"], MODEL, v.tobytes()) for r, v in zip(ok, vectors)])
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
        scores = (mat @ query)[at[found]]  # 先全部算完再挑，比先挑出几万行再算快得多
        photos = photos[found]
        order = np.lexsort((photos, -scores))
        return [(int(photos[i]), float(scores[i])) for i in order]
