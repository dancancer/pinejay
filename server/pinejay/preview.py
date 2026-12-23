"""为每份内容生成两张 JPEG：列表用的小图和看大图用的预览图。只读原片，结果写在数据目录。"""
import hashlib
import io
import logging
import multiprocessing
import os
import subprocess
import threading
from concurrent.futures import ProcessPoolExecutor, as_completed
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path

from PIL import Image, ImageOps

from .store import ONLINE, clear_error, record_error, retryable

log = logging.getLogger(__name__)

Image.MAX_IMAGE_PIXELS = 400_000_000
MIN_EMBEDDED_EDGE = 900

_ORIENT_OPS = {
    2: Image.Transpose.FLIP_LEFT_RIGHT, 3: Image.Transpose.ROTATE_180, 4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE, 6: Image.Transpose.ROTATE_270, 7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}


def _from_jpeg_bytes(data: bytes, fallback_orientation: int | None, edge: int) -> Image.Image:
    im = Image.open(io.BytesIO(data))
    im.draft("RGB", (edge, edge))
    # 相机内嵌预览大多不带方向标签，此时用 RAW 本身的方向；带了就以预览自己的为准（如 RAF）
    if im.getexif().get(0x0112):
        return ImageOps.exif_transpose(im)
    im.load()
    op = _ORIENT_OPS.get(fallback_orientation or 1)
    return im if op is None else im.transpose(op)


def _embedded_via_rawpy(path: Path, exiftool) -> bytes | None:
    import rawpy
    with rawpy.imread(str(path)) as raw:
        thumb = raw.extract_thumb()
    return bytes(thumb.data) if thumb.format == rawpy.ThumbFormat.JPEG else None


def _embedded_via_exiftool(path: Path, exiftool) -> bytes | None:
    best = None
    for tag in ("JpgFromRaw", "PreviewImage", "OtherImage") if exiftool else ():
        out = subprocess.run([exiftool, "-b", f"-{tag}", str(path)], capture_output=True, timeout=120).stdout
        if out[:2] == b"\xff\xd8" and (best is None or len(out) > len(best)):
            best = out
    return best


def _develop(path: Path) -> Image.Image:
    import rawpy
    with rawpy.imread(str(path)) as raw:
        return Image.fromarray(raw.postprocess(half_size=True, use_camera_wb=True, output_bps=8))


def render(path: Path, kind: str, orientation: int | None, edge: int, exiftool: str | None) -> tuple[Image.Image, str]:
    if kind == "jpeg":
        return _from_jpeg_bytes(path.read_bytes(), None, edge), "jpeg"
    if kind in ("heif", "image"):
        if kind == "heif":
            import pillow_heif
            pillow_heif.register_heif_opener()
        with Image.open(path) as im:
            return ImageOps.exif_transpose(im), kind
    errors = []
    for name, fn in (("embedded", _embedded_via_rawpy), ("embedded_exiftool", _embedded_via_exiftool)):
        try:
            data = fn(path, exiftool)
            if data:
                im = _from_jpeg_bytes(data, orientation, edge)
                if max(im.size) >= MIN_EMBEDDED_EDGE:
                    return im, name
                errors.append(f"{name}: 内嵌预览过小 {im.size}")
        except Exception as exc:
            errors.append(f"{name}: {exc}")
    try:
        return _develop(path), "developed"
    except Exception as exc:
        errors.append(f"developed: {exc}")
    raise RuntimeError("; ".join(errors))


def _flatten(im: Image.Image) -> Image.Image:
    # 透明背景的 PNG 截图直接转 RGB 会变黑底
    if im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info:
        im = im.convert("RGBA")
        base = Image.new("RGBA", im.size, "white")
        base.alpha_composite(im)
        im = base
    elif im.mode.startswith("I;16"):
        im = im.point(lambda v: v / 256).convert("L")
    return im.convert("RGB")


def _write(data: bytes, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_bytes(data)
    tmp.replace(out)


def make(task: dict) -> dict:
    """子进程里执行，不碰数据库。"""
    try:
        thumb, large = Path(task["thumb"]), Path(task["preview"])
        if thumb.exists() and large.exists() and not task["force"]:
            # library.db 重建后，以前生成的还在，直接登记
            data = large.read_bytes()
            with Image.open(io.BytesIO(data)) as im:
                size = im.size
            source = "existing"
        else:
            im, source = render(Path(task["path"]), task["kind"], task["orientation"], task["edge"], task["exiftool"])
            im = _flatten(im)
            im.thumbnail((task["edge"], task["edge"]), Image.Resampling.LANCZOS)
            size, buf = im.size, io.BytesIO()
            im.save(buf, "JPEG", quality=85, optimize=True)
            data = buf.getvalue()
            _write(data, large)
            im.thumbnail((task["thumb_edge"], task["thumb_edge"]), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=80, optimize=True)
            _write(buf.getvalue(), thumb)
        return {"ok": True, "source": source, "size": size, "sha": hashlib.sha256(data).hexdigest()}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def _watch_parent() -> None:
    """服务端被强行结束时，子进程跟着退出，不留在后台。"""
    parent = multiprocessing.parent_process()

    def wait():
        parent.join()
        os._exit(1)

    threading.Thread(target=wait, daemon=True).start()


class Pool:
    """解 RAW 的库遇到损坏文件可能让整个进程崩溃，所以放在子进程里做，崩了只影响那一张。"""

    def __init__(self, workers: int):
        self.workers = workers
        self._ex: ProcessPoolExecutor | None = None

    def _executor(self) -> ProcessPoolExecutor:
        if self._ex is None:
            self._ex = ProcessPoolExecutor(self.workers, mp_context=multiprocessing.get_context("spawn"), initializer=_watch_parent)
        return self._ex

    def map(self, fn, tasks: list, stop=lambda: False):
        """逐个产出 (task, 结果)，先完成的先出；stop() 为真时放弃还没开始的。"""
        if not self.workers:
            for t in tasks:
                if stop():
                    return
                yield t, fn(t)
            return
        futures = {self._executor().submit(fn, t): t for t in tasks}
        broken = []
        for fut in as_completed(futures):
            if stop():
                for f in futures:
                    f.cancel()
            if fut.cancelled():
                continue
            try:
                yield futures[fut], fut.result()
            except BrokenProcessPool:
                broken.append(futures[fut])
        if broken:
            self.close()
        for t in broken:
            # 不知道是哪一张让进程崩的，逐张单独再试，崩的那张记为失败
            if stop():
                return
            try:
                yield t, self._executor().submit(fn, t).result()
            except BrokenProcessPool:
                self.close()
                yield t, {"ok": False, "error": "读取这个文件时程序崩溃，文件可能已损坏"}

    def close(self) -> None:
        if self._ex is not None:
            self._ex.shutdown(wait=False, cancel_futures=True)
            self._ex = None


# 等拍摄参数读完再做：RAW 内嵌预览要靠它的方向信息转正；参数读不出来的不能因此没有预览
PENDING = f"""SELECT p.id, d.path AS root, f.rel_path, f.kind, m.orientation, c.id AS content_id, c.fingerprint, c.preview_edge
              FROM photos p JOIN files f ON f.id=p.preview_file_id JOIN contents c ON c.id=f.content_id
              LEFT JOIN meta m ON m.photo_id=p.id {ONLINE}
              WHERE c.preview_edge IS NOT :edge AND (m.photo_id IS NOT NULL OR EXISTS (
                      SELECT 1 FROM errors e WHERE e.photo_id=p.id AND e.stage='meta'))
                AND {retryable('preview')}
              GROUP BY c.id"""


def run(ctx, limit: int) -> int:
    cfg = ctx.cfg
    todo = ctx.store.conn.execute(PENDING + " ORDER BY p.taken_at DESC, p.id DESC LIMIT :limit",
                                  {"since": ctx.since, "limit": limit, "edge": cfg.preview_edge}).fetchall()
    tasks = [{"photo_id": r["id"], "content_id": r["content_id"], "path": os.path.join(r["root"], r["rel_path"]),
              "kind": r["kind"], "orientation": r["orientation"], "edge": cfg.preview_edge, "thumb_edge": cfg.thumb_edge,
              "exiftool": cfg.exiftool, "force": r["preview_edge"] is not None,
              "thumb": str(cfg.image_path(r["fingerprint"], "thumb")),
              "preview": str(cfg.image_path(r["fingerprint"], "preview"))} for r in todo]
    done = 0
    for task, r in ctx.pool.map(make, tasks, stop=ctx.stopped):
        done += 1
        with ctx.store.tx() as c:
            if not r["ok"]:
                record_error(c, task["photo_id"], "preview", r["error"])
                continue
            c.execute("UPDATE contents SET width=?, height=?, preview_edge=?, preview_source=?, preview_sha=? WHERE id=?",
                      (*r["size"], task["edge"], r["source"], r["sha"], task["content_id"]))
            _reuse_analysis(c, task["content_id"], r["sha"])
            clear_error(c, task["photo_id"], "preview")
    return done


def _reuse_analysis(c, content_id: int, sha: str) -> None:
    """只改了拍摄信息的文件内容变了、画面没变，预览图一模一样，模型看过的结果直接沿用。"""
    twin = c.execute("SELECT id FROM contents WHERE preview_sha=? AND id<>?", (sha, content_id)).fetchall()
    for table in ("vision", "embeddings"):
        columns = ", ".join(r[1] for r in c.execute(f"PRAGMA table_info({table})") if r[1] != "content_id")
        for (other,) in twin:
            c.execute(f"INSERT OR IGNORE INTO {table}(content_id, {columns}) SELECT ?, {columns} FROM {table} WHERE content_id=?",
                      (content_id, other))
