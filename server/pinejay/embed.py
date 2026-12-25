"""图像向量：支持“用一句话找图”和“找相似照片”。全部在本机完成；没开启时其余功能照常。"""
import importlib.util
import io
import logging
import math
import re
import threading
import time
from contextlib import suppress
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

import numpy as np

from . import models, onnxcut, settings, words
from .models import ModelFile
from .store import record_error, retryable

log = logging.getLogger(__name__)


class Model(NamedTuple):
    name: str       # 存进 embeddings.model，也是 data/common-<name>.npy 和模型文件的名字
    source: ModelFile
    size: int
    # 减掉“跟谁都像”的部分之后，至少要有多少分、要够得上最像那张的几成，才算相关。换模型要重新量
    floor: float
    share: float
    gpu: bool       # 压缩过的模型有些步骤显卡做不了，一直用处理器


# 设置里的选项 -> 模型。两个的词表、画面尺寸和调色都一样
MODELS = {
    # 库里没有的内容最高约 0.04，真正相关的大多在 0.056 以上
    "standard": Model("chinese-clip-vit-b16-q8", ModelFile(
        "Xenova/chinese-clip-vit-base-patch16", "f26904860903e70e050b8f48255e5f48401816e9", "onnx/model_quantized.onnx",
        "chinese-clip-vit-b16-q8.onnx", "a2c2849329eafb24100acec5a9421a39f8cb445296444c5c98855b69e5e7a751"), 190_842_404, 0.05, 0.7, False),
    "accurate": Model("chinese-clip-vit-l14", ModelFile(
        "Xenova/chinese-clip-vit-large-patch14", "82a6624751531459b3914fb6438cf0dff28c9e00", "onnx/model.onnx",
        "chinese-clip-vit-l14.onnx", "919a6618b89da10967b29ecf2c98d6ea790f82003114f9fecafdf4879a44f843"), 1_625_843_990, 0.05, 0.65, True)}
VOCAB = ModelFile("Xenova/chinese-clip-vit-base-patch16", "f26904860903e70e050b8f48255e5f48401816e9", "vocab.txt",
                  "chinese-clip-vocab.txt", "45bbac6b341c319adc98a532532882e91a9cefc0329aa57bac9ae761c27b291c")
EDGE = 224
MEAN = np.array([0.48145466, 0.4578275, 0.40821073], dtype=np.float32)
STD = np.array([0.26862954, 0.26130258, 0.27577711], dtype=np.float32)
# 同一个意思用几种句式各算一遍取平均，比只算用户写的那几个字稳
PHRASES = {True: ("{}", "一张{}的照片", "照片里有{}"), False: ("{}", "a photo of {}", "a picture with {} in it")}

BATCH = 16              # 一次算几张，决定占多少显存
ROUND = 30              # 一轮最多看这么多秒，再让给别的步骤
GPU_RETRY = 600         # 显卡出错后先用处理器，过这么多秒再试显卡
# 显存用到 2.5 GB 为止，要多少拿多少；其余几项是为了少占，不影响结果。用 6 万多张照片跑过，占用一直是 1.8 GB
CUDA = ("CUDAExecutionProvider", {"gpu_mem_limit": str(2560 << 20), "arena_extend_strategy": "kSameAsRequested",
                                  "cudnn_conv_algo_search": "HEURISTIC", "cudnn_conv_use_max_workspace": "0", "use_ep_level_unified_stream": "1"})


@lru_cache
def common(name: str) -> np.ndarray:
    """有些照片跟什么话都显得像。这是预先算好的“跟谁都像”的那部分（tools/search/common.py），搜索时减掉，剩下的分数才说明像不像。"""
    return np.load(Path(__file__).parent / "data" / f"common-{name}.npy")


def installed() -> bool:
    return importlib.util.find_spec("onnxruntime") is not None


# ---------- 模型文件 ----------

def _halves(cfg, model: Model) -> dict[str, Path]:
    """看图和读字分开存，用到哪半载入哪半。"""
    return {f"{half}_embeds": cfg.data_dir / "models" / f"{model.name}.{half}.onnx" for half in ("image", "text")}


def files(cfg, model: Model, stopped=lambda: False) -> dict[str, Path]:
    """返回看图、读字两半和词表的位置。没有就下载，拆成两半后不再留原文件，免得占两份硬盘。"""
    halves = _halves(cfg, model)
    vocab, = models.fetch(cfg, [VOCAB], stopped)
    with models.lock(halves["image_embeds"]):
        if not all(path.is_file() for path in halves.values()):
            got = model.size if models.present(cfg, [model.source]) else (downloading(cfg, model) or {"done": 0})["done"]
            models.room(halves["image_embeds"].parent, 2 * model.size - got)  # 拆的时候原文件还在，要两份的地方
            source, = models.fetch(cfg, [model.source], stopped)
            try:
                onnxcut.split(source, halves)
            except OSError as exc:
                raise models.ModelMissing(f"模型存不下：{exc}") from None
            with suppress(OSError):  # 删不掉也能用
                source.unlink()
        with suppress(OSError):  # 下到一半又自己放了完整文件的，剩下的那半个没用了
            _part(cfg, model).unlink(missing_ok=True)
    return {**halves, "vocab": vocab}


def present(cfg, model: Model) -> bool:
    return models.present(cfg, [VOCAB]) and (models.present(cfg, [model.source]) or all(path.is_file() for path in _halves(cfg, model).values()))


def _part(cfg, model: Model) -> Path:
    return cfg.data_dir / "models" / f"{model.source.name}.part"


def downloading(cfg, model: Model) -> dict | None:
    """下载到哪了，单位是字节。"""
    try:
        return {"done": _part(cfg, model).stat().st_size, "total": model.size}
    except OSError:
        return None


def usable(cfg, conn) -> Model | None:
    """搜索现在用哪个模型看过的结果；模型没下好、一张都没看过时是 None。换模型期间先是原来那个，见 _switch。"""
    name = conn.execute("SELECT value FROM state WHERE key='embed_model'").fetchone()
    model = next((m for m in MODELS.values() if name and m.name == name[0]), None)
    seen = model and conn.execute("SELECT 1 FROM embeddings WHERE model=? LIMIT 1", (model.name,)).fetchone()
    return model if seen and present(cfg, model) else None


# ---------- 算向量 ----------

def _open(path: Path, threads: int, *first):
    import onnxruntime as ort
    options = ort.SessionOptions()
    options.intra_op_num_threads = threads
    try:
        # 不让它自己悄悄改用处理器：那样界面上说的就不准了
        return ort.InferenceSession(path, options, providers=[*first, "CPUExecutionProvider"], enable_fallback=0)
    except Exception as exc:
        if first:
            raise
        # 用处理器也打不开的，算模型没准备好：说得出原因，后面的步骤照常
        if type(exc).__name__ not in ("InvalidProtobuf", "InvalidGraph", "InvalidArgument"):
            raise models.ModelMissing(f"模型打不开：{exc}") from exc
        path.unlink(missing_ok=True)  # 缺了一半，files 下次就会重新下载
        raise models.ModelMissing("模型文件坏了，稍后重新下载") from exc


def _run(session, output: str, inputs: dict) -> np.ndarray:
    x = session.run([output], inputs)[0]
    return (x / np.linalg.norm(x, axis=1, keepdims=True)).astype(np.float32)


class Looker:
    """看图的那一半，后台整理用。能用显卡就用；用不了的原因记在 reason 里，这时用处理器。"""

    def __init__(self, cfg, model: Model, stopped=lambda: False):
        self.model, self.path, self.threads = model, files(cfg, model, stopped)["image_embeds"], max(1, cfg.workers)
        self.retry_at, self.session = math.inf, None
        self.reason = self._try_gpu()
        if self.reason:
            self.session = _open(self.path, self.threads)

    def _try_gpu(self) -> str | None:
        import onnxruntime as ort
        if CUDA[0] not in ort.get_available_providers():
            return "no_gpu_support"
        if not self.model.gpu:
            return "standard_model"
        try:
            ort.preload_dlls(directory="")
            session = _open(self.path, self.threads, CUDA)
            if CUDA[0] not in session.get_providers():
                return "no_usable_gpu"
            # 太老的显卡要到真算的时候才报错，先算一张空图
            _run(session, "image_embeds", {"pixel_values": np.ones((1, 3, EDGE, EDGE), dtype=np.float32)})
        except Exception as exc:
            if re.search("memory|alloc", str(exc), re.I):  # 多半是别的程序正占着显存，过一会儿可能就有了
                return self._gpu_failed(exc)
            log.warning("没有能用的显卡，用处理器：%s", exc)
            return "no_usable_gpu"
        self.session = session
        return None

    def _gpu_failed(self, exc: Exception) -> str:
        log.warning("显卡出错，先用处理器：%s", exc)
        self.retry_at = time.monotonic() + GPU_RETRY
        return "gpu_failed"

    @property
    def device(self) -> dict:
        return {"on": "cpu" if self.reason else "gpu", "reason": self.reason}

    def images(self, images) -> np.ndarray:
        from PIL import Image
        pixels = np.stack([np.asarray(im.convert("RGB").resize((EDGE, EDGE), Image.Resampling.BICUBIC), dtype=np.float32) for im in images])
        inputs = {"pixel_values": ((pixels / 255 - MEAN) / STD).transpose(0, 3, 1, 2)}
        if not self.reason:
            try:
                return _run(self.session, "image_embeds", inputs)
            except Exception as exc:
                # 显存不够之后，原来的会话可能一直坏着，不能接着用
                self.session, self.reason = None, self._gpu_failed(exc)
        if self.session is None:
            self.session = _open(self.path, self.threads)
        return _run(self.session, "image_embeds", inputs)


class Reader:
    """读字的那一半，搜索用。总是用处理器：一句话用不了多久，不值得占显存。"""

    def __init__(self, cfg, model: Model):
        paths = files(cfg, model)
        self.model, self.vocab = model, paths["vocab"]
        self.session = _open(paths["text_embeds"], max(1, cfg.workers))

    def text(self, text: str) -> np.ndarray:
        ids = np.array([words.encode(text, self.vocab)], dtype=np.int64)
        return _run(self.session, "text_embeds", {"input_ids": ids, "attention_mask": np.ones_like(ids)})[0]

    def query(self, text: str) -> np.ndarray:
        """搜索用的向量：与照片向量相乘，得到“比一般内容更像这句话多少”。"""
        chinese = any("\u3400" <= ch <= "\u9fff" for ch in text)
        mean = np.mean([self.text(p.format(text)) for p in PHRASES[chinese]], axis=0)
        return (mean / np.linalg.norm(mean) - common(self.model.name)).astype(np.float32)


_reader: tuple | None = None
_reader_lock = threading.Lock()


def reader(cfg, model: Model) -> Reader:
    """载入后占几百 MB 内存，只留最近用的一份。"""
    global _reader
    with _reader_lock:
        if _reader is None or _reader[0] != (cfg.data_dir, model):
            _reader = None
            _reader = (cfg.data_dir, model), Reader(cfg, model)
        return _reader[1]


def close_enough(model: Model, ranked: list[tuple[int, float]]) -> int:
    """按相似程度排好的结果里，前多少张算得上相关。"""
    line = max(model.floor, ranked[0][1] * model.share) if ranked else 0
    return sum(score >= line for _, score in ranked)


# ---------- 后台步骤 ----------

PENDING = f"""SELECT p.id, c.id AS content_id, c.fingerprint FROM photos p JOIN contents c ON c.id=p.content_id
              LEFT JOIN embeddings e ON e.content_id=c.id AND e.model=:model
              WHERE c.preview_edge IS NOT NULL AND e.content_id IS NULL AND {retryable('embed')}
              GROUP BY c.id ORDER BY p.taken_at DESC, p.id DESC LIMIT :limit"""


def run(ctx, limit: int) -> int:
    conn = ctx.store.conn
    s = settings.load(conn)
    if not s.semantic_enabled or not installed():
        return 0
    model = MODELS[s.semantic_model]
    todo = conn.execute(PENDING, {"since": ctx.since, "limit": limit, "model": model.name}).fetchall()

    def stopped() -> bool:
        """中途换了模型、关掉或暂停的，不用等下载完、看完。"""
        now = settings.load(conn)
        return ctx.stopped() or now.analysis_paused or not now.semantic_enabled or now.semantic_model != s.semantic_model

    if not todo:
        ctx.looker = None  # 写描述可能还要跑几天，先把内存和显存还回去
        if not present(ctx.cfg, model) and _seen(conn, model.name):  # 照片都看过了，文件坏了或被删了：搜索还要用，补回来
            files(ctx.cfg, model, stopped)
        _switch(ctx.store, model)
        return 0
    if ctx.looker is None or ctx.looker.model != model or time.monotonic() > ctx.looker.retry_at:
        ctx.looker = None  # 先还掉旧的，再载入新的
        ctx.looker = Looker(ctx.cfg, model, stopped)
    did, until = 0, time.monotonic() + ROUND
    while did < len(todo) and not stopped() and (not did or time.monotonic() < until):
        _look(ctx, todo[did:did + BATCH])
        did = min(did + BATCH, len(todo))
    _switch(ctx.store, model)
    return did


def _look(ctx, rows) -> None:
    from PIL import Image
    model, ok, images = ctx.looker.model, [], []
    for r in rows:
        try:
            found = ctx.store.read_preview(r["fingerprint"], "thumb")
            if found is None:
                raise OSError("找不到这张照片的小图")
            with Image.open(io.BytesIO(found[1])) as im:
                images.append(im.convert("RGB"))
            ok.append(r)
        except OSError as exc:
            with ctx.store.tx() as c:
                record_error(c, r["id"], "embed", str(exc))
    if not ok:
        return
    vectors = ctx.looker.images(images)
    ctx.device.update(model=model.name, **ctx.looker.device)
    with ctx.store.tx() as c:
        c.executemany("INSERT OR REPLACE INTO embeddings(content_id, model, vec) VALUES(?,?,?)",
                      [(r["content_id"], model.name, v.tobytes()) for r, v in zip(ok, vectors)])
        if usable(ctx.cfg, c) is None:  # 原来没有能用的结果，看一张就能搜一张
            _use(c, model)


def _seen(conn, name: str) -> int:
    """用这个模型的结果能搜到多少张照片。"""
    return conn.execute("SELECT COUNT(*) FROM photos p JOIN embeddings e ON e.content_id=p.content_id AND e.model=?", (name,)).fetchone()[0]


def _use(c, model: Model) -> None:
    """搜索改用这个模型的结果。原来用哪个记在 embed_before 里，表示那一份等看完要删。"""
    c.execute("INSERT OR REPLACE INTO state(key, value) SELECT 'embed_before', value FROM state WHERE key='embed_model' AND value<>?", (model.name,))
    c.execute("INSERT OR REPLACE INTO state(key, value) VALUES('embed_model', ?)", (model.name,))


def _switch(store, model: Model) -> None:
    """选用的模型能搜到的照片赶上原来那个了，搜索就改用它的结果；全部看完后再删掉原来那个的。

    还能重试的照片不算看完。换到一半又改回来的，没看完的那份留着，下次接着看。"""
    state = dict(store.conn.execute("SELECT key, value FROM state WHERE key IN ('embed_model', 'embed_before')").fetchall())
    if state.get("embed_model") == model.name and "embed_before" not in state:
        return
    with store.tx() as c:
        seen = _seen(c, model.name)
        # 一张都没看成的，或者刚刚又换了主意的，都不能动原来的结果
        if not seen or MODELS[settings.load(c).semantic_model] != model:
            return
        finished = c.execute(PENDING, {"since": "9", "limit": 1, "model": model.name}).fetchone() is None
        if finished or seen >= _seen(c, state.get("embed_model")):
            _use(c, model)
        if finished:
            c.execute("DELETE FROM embeddings WHERE model<>?", (model.name,))
            c.execute("DELETE FROM state WHERE key='embed_before'")


class VectorIndex:
    """全部向量载入内存检索，10 万张约 200 MB，“更准确”的模型约 300 MB；用到时才载入。"""

    def __init__(self):
        self._loaded: tuple | None = None

    def _load(self, conn, model: str):
        stamp = (model, *conn.execute("SELECT COUNT(*), COALESCE(MAX(content_id), 0) FROM embeddings WHERE model=?", (model,)).fetchone())
        cached = self._loaded
        # 整理期间向量不断增加，每次都重载太慢，一分钟内先用旧的
        if cached and (cached[0] == stamp or (cached[0][0] == model and cached[0][1] and time.monotonic() - cached[3] < 60)):
            return cached
        if cached and cached[0][0] != model:
            cached = self._loaded = None  # 换了模型，先放掉旧的再载入，免得同时占两份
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
