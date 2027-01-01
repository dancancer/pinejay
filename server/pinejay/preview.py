"""为每份内容生成预览图（320 WebP、480 WebP、1600 AVIF，大图另有 4K AVIF），装进 previews.db。只读原片，子进程编码、主进程写库。"""
import ctypes
import hashlib
import io
import logging
import multiprocessing
import os
import shutil
import sqlite3
import subprocess
import threading
import time
from collections import deque
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path

from PIL import Image, ImageFilter, ImageOps

from . import models, scan, video
from .store import ONLINE, clear_error, record_error, retryable

log = logging.getLogger(__name__)

try:
    _malloc_trim = ctypes.CDLL(None).malloc_trim
except (AttributeError, OSError, TypeError):  # 只有 Linux 常见的 glibc 才有，别的系统会自己收回
    _malloc_trim = None

Image.MAX_IMAGE_PIXELS = 400_000_000
MIN_EMBEDDED_EDGE = 900
WEBP_QUALITY = 80
AVIF_QUALITY = 65
AVIF_SPEED = 6
LEGACY_JPEG_QUALITY = 85
MIGRATE_ROUND = 8.0
VIDEO_BATCH_SECONDS = 20.0
VIDEO_ITEM_TIMEOUT = 20.0
VIDEO_WORKERS = 2
LOW_SPACE_MSG = "硬盘空间不够，旧预览图先不转换，照片照常能看"
# 4K 那档在 3840×2160 的屏幕上全屏时，一个图像点正好对一个屏幕点；竖片多留一些，放大看更清楚
LARGE_WIDE, LARGE_TALL = (3840, 2160), 2560
LARGE_WORTH = 1.05  # 比 1600 那档大不了多少就不另存
LARGE_KEEP_FREE = 5 * 2 ** 30
LARGE_SPACE_MSG = "硬盘空间不够，先不做 4K 预览图，照片照常能看"
SHARPEN = ImageFilter.UnsharpMask(radius=.6, percent=40, threshold=0)  # 补回缩小时变软的那一点；力度是按 4K 屏上的对比图选的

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


def render(path: Path, kind: str, orientation: int | None, edge: int, exiftool: str | None, *,
           ffmpeg: str | None = None, ffprobe: str | None = None, thumb: Path | None = None,
           proxy: Path | None = None, timeout: float = 20.0, stop=None) -> tuple[Image.Image, str]:
    if kind == "video":
        tools = video.Tools(ffmpeg, ffprobe, "config", "ready", ()) if ffmpeg and ffprobe else None
        return video.extract_cover(path, tools=tools, thumb=thumb, proxy=proxy, timeout=timeout, stop=stop), "video"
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


def avg_color(im: Image.Image) -> str:
    """整张照片的平均色，图片没加载出来前先铺在格子里。"""
    r, g, b = im.resize((1, 1), Image.Resampling.BOX).convert("RGB").getpixel((0, 0))
    return f"#{r:02x}{g:02x}{b:02x}"


def _encode(im: Image.Image, fmt: str, **kw) -> bytes:
    buf = io.BytesIO()
    im.save(buf, fmt, **kw)
    return buf.getvalue()


def to_jpeg(data: bytes, quality: int = 88) -> bytes:
    """遇到不认 AVIF 的旧浏览器或 MCP 时，临时转成 JPEG。"""
    with Image.open(io.BytesIO(data)) as im:
        return _encode(im.convert("RGB"), "JPEG", quality=quality, optimize=True)


def _legacy_jpeg_sha(im: Image.Image) -> str:
    """按旧版 1600 JPEG（quality=85, optimize=True）在内存里算校验值，只为与老库对齐以沿用模型结果。"""
    return hashlib.sha256(_encode(im, "JPEG", quality=LEGACY_JPEG_QUALITY, optimize=True)).hexdigest()


def encode_tiers(im: Image.Image, small_edge: int, thumb_edge: int, preview_edge: int, *,
                 adjusted: bool = False, prefix: str | None = None, include_large: bool = True, include_smalls: bool = True, want_sha: bool = False):
    """统一缩图与编码：按需产出 1600 AVIF、480 WebP、320 WebP、平均色与旧规 JPEG 校验值。"""
    im = _flatten(im)
    blobs: list[tuple[str, str, bytes, str | None]] = []
    size, color, sha = im.size, None, None
    large_kind = prefix or ("adjusted" if adjusted else "preview")
    small_kinds = (f"{prefix}-thumb", f"{prefix}-small") if prefix else (("adjusted-thumb", "adjusted-small") if adjusted else ("thumb", "small"))
    if include_large:
        im.thumbnail((preview_edge, preview_edge), Image.Resampling.LANCZOS)
        size = im.size
        if want_sha and not adjusted and not prefix:
            sha = _legacy_jpeg_sha(im)
        blobs.append((large_kind, "image/avif", _encode(im, "AVIF", quality=AVIF_QUALITY, speed=AVIF_SPEED), sha))
    if include_smalls:
        im.thumbnail((thumb_edge, thumb_edge), Image.Resampling.LANCZOS)
        thumb = _encode(im, "WEBP", quality=WEBP_QUALITY, method=4)
        im.thumbnail((small_edge, small_edge), Image.Resampling.LANCZOS)
        small = _encode(im, "WEBP", quality=WEBP_QUALITY, method=4)
        color = avg_color(im)
        blobs.extend([(small_kinds[0], "image/webp", thumb, None), (small_kinds[1], "image/webp", small, None)])
    return size, color, sha, blobs


def large_tier(im: Image.Image, preview_edge: int, kind: str, *, sharpen: bool = False) -> tuple[Image.Image, int, list]:
    """缩到 4K 屏幕的大小，返回 (缩好的图, 长边, 要存的图)。原图不够大时长边是 0，也没有要存的。"""
    im = _flatten(im)
    w, h = im.size
    scale = min(1, LARGE_WIDE[0] / w, LARGE_WIDE[1] / h) if w >= h else min(1, LARGE_TALL / h)
    if scale < 1:
        im = im.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.Resampling.LANCZOS)
    if sharpen:
        im = im.filter(SHARPEN)
    if max(im.size) <= preview_edge * LARGE_WORTH:
        return im, 0, []
    return im, max(im.size), [(kind, "image/avif", _encode(im, "AVIF", quality=AVIF_QUALITY, speed=AVIF_SPEED), None)]


def release_memory() -> None:
    """整张大图用完后，Linux 不会马上收回内存，几个子进程闲着也各占 1 GB；做完一张就还回去，约 0.02 秒。"""
    if _malloc_trim:
        _malloc_trim(0)


def make_large(task: dict) -> dict:
    """子进程里执行，给原片补 4K 那档。单独做，不动 1600 那档：模型看过的结果靠它的校验值对应。"""
    try:
        return _make_large(task)
    finally:
        release_memory()


def _make_large(task: dict) -> dict:
    try:
        im, _ = render(Path(task["path"]), task["kind"], task["orientation"], LARGE_WIDE[0], task["exiftool"])
        _, edge, blobs = large_tier(im, task["edge"], "large")
        return {"ok": True, "edge": edge, "blobs": blobs}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def make(task: dict) -> dict:
    """子进程里执行，只生成图片字节与校验值，不碰数据库。"""
    try:
        im, source = render(Path(task["path"]), task["kind"], task["orientation"], task["edge"], task["exiftool"])
        size, color, sha, blobs = encode_tiers(im, task["small_edge"], task["thumb_edge"], task["edge"], want_sha=True)
        return {"ok": True, "source": source, "size": size, "color": color, "sha": sha, "blobs": blobs}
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
                AND {retryable('preview')}"""


def _existing(store, fp: str) -> tuple[tuple[int, int], str, str] | None:
    """library.db 重建后，previews.db 或旧 JPEG 还在就直接沿用，不再重读原片；坏图返回 None 交由原片重做。"""
    if store.has_previews(fp, "small", "thumb", "preview"):
        large, small = store.get_preview_meta(fp, "preview"), store.get_preview(fp, "small")
        if large and small:
            try:
                with Image.open(io.BytesIO(large[1])) as im:
                    im.load()
                    size = im.size
                    sha = large[2] or _legacy_jpeg_sha(_flatten(im))
                with Image.open(io.BytesIO(small[1])) as im:
                    color = avg_color(im)
                return size, color, sha
            except Exception as exc:
                log.warning("已有预览库记录 %s 损坏，将从原片重做：%s", fp, exc)
                return None
    thumb_p, large_p = store.cfg.image_path(fp, "thumb"), store.cfg.image_path(fp, "preview")
    if thumb_p.is_file() and large_p.is_file():
        try:
            data = large_p.read_bytes()
            with Image.open(io.BytesIO(data)) as im:
                im.load()
                size = im.size
            with Image.open(thumb_p) as im:
                color = avg_color(im)
            return size, color, hashlib.sha256(data).hexdigest()
        except Exception as exc:
            log.warning("旧预览文件 %s 损坏，将从原片重做：%s", fp, exc)
            return None
    return None


def _run_videos(ctx, limit: int, *, deadline: float | None = None, yield_check=None) -> int:
    cfg, store = ctx.cfg, ctx.store
    if not scan.has_ffmpeg(cfg):
        return 0
    todo = store.conn.execute(PENDING + " AND p.is_video=1 GROUP BY c.id ORDER BY p.taken_at DESC, p.id DESC LIMIT :limit",
                              {"since": ctx.since, "limit": limit, "edge": cfg.preview_edge}).fetchall()
    if not todo:
        return 0
    pids = [r["id"] for r in todo]
    marks = ",".join("?" * len(pids))
    companions: dict[int, dict[str, str]] = {}
    for cf in store.conn.execute(
        f"SELECT photo_id, kind, rel_path FROM files WHERE photo_id IN ({marks}) AND kind IN ('thumb','proxy') ORDER BY rel_path",
        pids,
    ):
        companions.setdefault(cf["photo_id"], {}).setdefault(cf["kind"], cf["rel_path"])

    tasks, done = [], 0
    for r in todo:
        if r["preview_edge"] is None and (reused := _existing(store, r["fingerprint"])):
            size, color, sha = reused
            with store.tx() as c:
                c.execute("UPDATE contents SET width=?, height=?, preview_edge=?, preview_source='existing', preview_sha=?, color=? WHERE id=?",
                          (*size, cfg.preview_edge, sha, color, r["content_id"]))
                _reuse_analysis(c, r["content_id"], sha)
                clear_error(c, r["id"], "preview")
            done += 1
            continue
        comp = companions.get(r["id"], {})
        tasks.append({
            "photo_id": r["id"], "content_id": r["content_id"], "fp": r["fingerprint"],
            "path": os.path.join(r["root"], r["rel_path"]), "kind": "video", "orientation": r["orientation"],
            "edge": cfg.preview_edge, "thumb_edge": cfg.thumb_edge, "small_edge": cfg.small_edge,
            "thumb": os.path.join(r["root"], comp["thumb"]) if "thumb" in comp else None,
            "proxy": os.path.join(r["root"], comp["proxy"]) if "proxy" in comp else None,
        })
    if not tasks:
        return done

    batch_deadline = deadline if deadline is not None else time.monotonic() + VIDEO_BATCH_SECONDS
    paused = lambda: ctx.stopped() or bool(yield_check and yield_check())

    def make_video(task: dict) -> dict:
        try:
            im, source = render(
                Path(task["path"]), "video", task["orientation"], task["edge"], cfg.exiftool,
                ffmpeg=cfg.ffmpeg, ffprobe=cfg.ffprobe,
                thumb=Path(task["thumb"]) if task["thumb"] else None,
                proxy=Path(task["proxy"]) if task["proxy"] else None,
                timeout=VIDEO_ITEM_TIMEOUT,
                stop=paused,
            )
            size, color, sha, blobs = encode_tiers(im, task["small_edge"], task["thumb_edge"], task["edge"], want_sha=True)
            return {"ok": True, "source": source, "size": size, "color": color, "sha": sha, "blobs": blobs}
        except video.VideoError as exc:
            return {"ok": False, "stopped": exc.code == "stopped", "error": exc.message}
        except Exception as exc:
            return {"ok": False, "stopped": False, "error": f"{type(exc).__name__}: {exc}"}

    t_iter = iter(tasks)
    with ThreadPoolExecutor(max_workers=VIDEO_WORKERS) as ex:
        inflight: dict = {}
        for _ in range(VIDEO_WORKERS):
            nxt = next(t_iter, None)
            if nxt is None or paused() or time.monotonic() >= batch_deadline:
                break
            inflight[ex.submit(make_video, nxt)] = nxt
        while inflight:
            for fut in as_completed(list(inflight)):
                task = inflight.pop(fut)
                try:
                    r = fut.result()
                except Exception as exc:
                    r = {"ok": False, "stopped": False, "error": f"{type(exc).__name__}: {exc}"}
                try:
                    if not r["ok"]:
                        if not r.get("stopped"):
                            with store.tx() as c:
                                record_error(c, task["photo_id"], "preview", r["error"])
                            done += 1
                    else:
                        store.put_previews([(task["fp"], kind, mime, data, sha) for kind, mime, data, sha in r["blobs"]])
                        cleanup_legacy_for(store, task["fp"], adjusted=False)
                        with store.tx() as c:
                            c.execute("UPDATE contents SET width=?, height=?, preview_edge=?, preview_source=?, preview_sha=?, color=? WHERE id=?",
                                      (*r["size"], task["edge"], r["source"], r["sha"], r["color"], task["content_id"]))
                            _reuse_analysis(c, task["content_id"], r["sha"])
                            clear_error(c, task["photo_id"], "preview")
                        done += 1
                except Exception as exc:
                    log.warning("保存视频封面失败 photo=%s: %s", task["photo_id"], exc)
                    with store.tx() as c:
                        record_error(c, task["photo_id"], "preview", f"{type(exc).__name__}: {exc}")
                    done += 1
                if not paused() and time.monotonic() < batch_deadline:
                    nxt = next(t_iter, None)
                    if nxt is not None:
                        inflight[ex.submit(make_video, nxt)] = nxt
                break
    return done


def run(ctx, limit: int, media: str | None = None, *, deadline: float | None = None, yield_check=None) -> int:
    if media == "video":
        return _run_videos(ctx, limit, deadline=deadline, yield_check=yield_check)
    cfg, store = ctx.cfg, ctx.store
    todo = store.conn.execute(PENDING + " AND p.is_video=0 GROUP BY c.id ORDER BY p.taken_at DESC, p.id DESC LIMIT :limit",
                              {"since": ctx.since, "limit": limit, "edge": cfg.preview_edge}).fetchall()
    if not todo:
        return 0 if media == "photo" else _run_videos(ctx, limit, deadline=deadline, yield_check=yield_check)
    tasks, done = [], 0
    for r in todo:
        if r["preview_edge"] is None and (reused := _existing(store, r["fingerprint"])):
            size, color, sha = reused
            with store.tx() as c:
                c.execute("UPDATE contents SET width=?, height=?, preview_edge=?, preview_source='existing', preview_sha=?, color=? WHERE id=?",
                          (*size, cfg.preview_edge, sha, color, r["content_id"]))
                _reuse_analysis(c, r["content_id"], sha)
                clear_error(c, r["id"], "preview")
            done += 1
            continue
        tasks.append({"photo_id": r["id"], "content_id": r["content_id"], "fp": r["fingerprint"],
                      "path": os.path.join(r["root"], r["rel_path"]), "kind": r["kind"], "orientation": r["orientation"],
                      "edge": cfg.preview_edge, "thumb_edge": cfg.thumb_edge, "small_edge": cfg.small_edge, "exiftool": cfg.exiftool})
    for task, r in ctx.pool.map(make, tasks, stop=ctx.stopped):
        done += 1
        if not r["ok"]:
            with store.tx() as c:
                record_error(c, task["photo_id"], "preview", r["error"])
            continue
        store.put_previews([(task["fp"], kind, mime, data, sha) for kind, mime, data, sha in r["blobs"]])
        cleanup_legacy_for(store, task["fp"], adjusted=False)
        with store.tx() as c:
            c.execute("UPDATE contents SET width=?, height=?, preview_edge=?, preview_source=?, preview_sha=?, color=? WHERE id=?",
                      (*r["size"], task["edge"], r["source"], r["sha"], r["color"], task["content_id"]))
            _reuse_analysis(c, task["content_id"], r["sha"])
            clear_error(c, task["photo_id"], "preview")
    return done


PENDING_LARGE = f"""SELECT p.id, d.path AS root, f.rel_path, f.kind, m.orientation, c.id AS content_id, c.fingerprint
                    FROM photos p JOIN files f ON f.id=p.preview_file_id JOIN contents c ON c.id=f.content_id
                    LEFT JOIN meta m ON m.photo_id=p.id {ONLINE}
                    WHERE c.preview_edge IS NOT NULL AND c.large_edge IS NULL AND p.is_video=0 AND {retryable('large')}
                    GROUP BY c.id ORDER BY p.taken_at DESC, p.id DESC LIMIT :limit"""


def run_large(ctx, limit: int, stop=lambda: False) -> int:
    """后台给原片补 4K 那档，新照片先做。stop() 为真时做完手上几张就停。"""
    cfg, store = ctx.cfg, ctx.store
    todo = store.conn.execute(PENDING_LARGE, {"since": ctx.since, "limit": limit}).fetchall()
    if not todo:
        return 0
    if shutil.disk_usage(cfg.data_dir).free < LARGE_KEEP_FREE:
        raise models.ModelMissing(LARGE_SPACE_MSG)
    tasks = [{"photo_id": r["id"], "content_id": r["content_id"], "fp": r["fingerprint"], "path": os.path.join(r["root"], r["rel_path"]),
              "kind": r["kind"], "orientation": r["orientation"], "edge": cfg.preview_edge, "exiftool": cfg.exiftool} for r in todo]
    done = 0
    for task, r in ctx.pool.map(make_large, tasks, stop=lambda: ctx.stopped() or stop()):
        done += 1
        if r["ok"]:
            store.put_previews([(task["fp"], *blob) for blob in r["blobs"]])
        with store.tx() as c:
            if r["ok"]:
                c.execute("UPDATE contents SET large_edge=? WHERE id=?", (r["edge"], task["content_id"]))
                clear_error(c, task["photo_id"], "large")
            else:
                record_error(c, task["photo_id"], "large", r["error"])
    return done


def _reuse_analysis(c, content_id: int, sha: str) -> None:
    """只改了拍摄信息的文件内容变了、画面没变，预览图一模一样，模型看过的结果直接沿用。"""
    twin = c.execute("SELECT id FROM contents WHERE preview_sha=? AND id<>?", (sha, content_id)).fetchall()
    for table in ("vision", "embeddings"):
        columns = ", ".join(r[1] for r in c.execute(f"PRAGMA table_info({table})") if r[1] != "content_id")
        for (other,) in twin:
            c.execute(f"INSERT OR IGNORE INTO {table}(content_id, {columns}) SELECT ?, {columns} FROM {table} WHERE content_id=?",
                      (content_id, other))


# ---------- 后台把旧的 previews/**.jpg 转换进 previews.db ----------

SMALL_SUFFIXES = (".thumb.jpg", ".adjusted-thumb.jpg")
LARGE_SUFFIXES = (".preview.jpg", ".adjusted.jpg")


def _try_encode(raw: bytes, task: dict, *, include_large: bool, include_smalls: bool) -> dict:
    with Image.open(io.BytesIO(raw)) as im:
        _, color, _, blobs = encode_tiers(
            im, task["small_edge"], task["thumb_edge"], task["edge"],
            adjusted=task["adjusted"], include_large=include_large, include_smalls=include_smalls, want_sha=False)
        if not color and task.get("need_color"):
            small_im = _flatten(im)
            small_im.thumbnail((task["small_edge"], task["small_edge"]), Image.Resampling.LANCZOS)
            color = avg_color(small_im)
    if include_large and not task["adjusted"]:
        kind, mime, data, _ = blobs[0]
        blobs[0] = (kind, mime, data, hashlib.sha256(raw).hexdigest())
    return {"ok": True, "color": color, "blobs": blobs}


def _convert_legacy(task: dict) -> dict:
    """子进程：先读字节再解码，两种错分开。读失败（IO 错）留文件；解不出画面即损坏。1600 坏而 480 好时回退用 480。"""
    source, fallback = Path(task["source"]), Path(task["fallback"]) if task.get("fallback") else None
    large_corrupt = False
    try:
        raw = source.read_bytes()
    except OSError as exc:
        if fallback is None:
            return {"ok": False, "io_error": True, "error": f"{type(exc).__name__}: {exc}"}
        raw = None
    if raw is not None:
        try:
            return _try_encode(raw, task, include_large=task["include_large"], include_smalls=task["include_smalls"])
        except Exception as exc:
            if fallback is None:
                return {"ok": False, "corrupt": True, "error": f"{type(exc).__name__}: {exc}"}
            large_corrupt = True
    # 阶段一 1600 大图读不到或已损坏：回退读 480 旧小图
    try:
        fb_raw = fallback.read_bytes()
    except OSError as exc:
        return {"ok": False, "io_error": True, "large_corrupt": large_corrupt, "error": f"{type(exc).__name__}: {exc}"}
    try:
        out = _try_encode(fb_raw, task, include_large=False, include_smalls=True)
        out["large_corrupt"] = large_corrupt
        return out
    except Exception as exc:
        return {"ok": False, "corrupt": True, "large_corrupt": large_corrupt, "error": f"{type(exc).__name__}: {exc}"}


def verify_stored(store, fp: str, expected: list[tuple[str, str, bytes, str | None]]) -> bool:
    """写进 previews.db 后必须读回来核对字节与校验值并能解开，核对不过绝不删旧 JPEG。"""
    for item in expected:
        kind, mime, data, sha = item[0], item[1], item[2], (item[3] if len(item) > 3 else None)
        got = store.get_preview_meta(fp, kind)
        if got is None or got[0] != mime or got[1] != data or (sha is not None and got[2] != sha):
            return False
        try:
            with Image.open(io.BytesIO(got[1])) as im:
                im.load()
        except Exception:
            return False
    return True


def _verify_existing(store, fp: str, kinds: tuple[str, ...]) -> tuple[bool, str | None]:
    color = None
    for kind in kinds:
        got = store.get_preview(fp, kind)
        if got is None:
            return False, None
        try:
            with Image.open(io.BytesIO(got[1])) as im:
                im.load()
                if kind in ("small", "adjusted-small") or color is None:
                    color = avg_color(im)
        except Exception:
            return False, None
    return True, color


def _save_colors(store, updates: list[tuple[str, bool, str]]) -> None:
    """按批补平均色，绝不动 contents.preview_sha，避免模型重看或人脸重认。"""
    orig = [(color, fp) for fp, adj, color in updates if not adj and color]
    adj_rows = [(color, fp) for fp, adj, color in updates if adj and color]
    if not orig and not adj_rows:
        return
    with store.tx() as c:
        if orig:
            c.executemany("UPDATE contents SET color=? WHERE fingerprint=? AND color IS NULL", orig)
        if adj_rows:
            c.executemany("UPDATE adjustments SET color=? WHERE content_id=(SELECT id FROM contents WHERE fingerprint=?) AND color IS NULL", adj_rows)


def _check_room(folder: Path, need: int) -> None:
    try:
        models.room(folder, need, "预览图")
    except models.ModelMissing:
        raise models.ModelMissing(LOW_SPACE_MSG) from None


def _ignored_name(name: str) -> bool:
    return name.startswith((".", "@")) or name.lower() == "thumbs.db"


def _rmdir_quiet(path: Path) -> None:
    try:
        path.rmdir()
    except OSError:
        pass


def cleanup_legacy_for(store, fp: str, *, adjusted: bool = False) -> None:
    """从原片重做好预览后，清掉该指纹残留的旧 JPEG，让旧目录能清空。"""
    root = store.cfg.data_dir / "previews"
    if not root.is_dir():
        return
    removed = False
    for kind in (("adjusted-thumb", "adjusted") if adjusted else ("thumb", "preview")):
        p = store.cfg.image_path(fp, kind)
        if p.exists():
            p.unlink(missing_ok=True)
            removed = True
            _rmdir_quiet(p.parent)
    if removed:
        _prune_empty(root)


def _remove_junk_files(folder: Path) -> None:
    try:
        with os.scandir(folder) as it:
            entries = list(it)
    except OSError:
        return
    if any(not _ignored_name(e.name) for e in entries):
        return
    for e in entries:
        if e.is_file() and (e.name == ".DS_Store" or e.name.lower() == "thumbs.db"):
            Path(e.path).unlink(missing_ok=True)


def _prune_empty(root: Path) -> None:
    if not root.is_dir():
        return
    with os.scandir(root) as it:
        for entry in it:
            if entry.is_dir() and not _ignored_name(entry.name):
                sub = Path(entry.path)
                _remove_junk_files(sub)
                _rmdir_quiet(sub)
    _remove_junk_files(root)
    _rmdir_quiet(root)


def migration_pending(store) -> bool:
    """旧 previews/ 目录不存在，或已标为转换完成（仅剩系统杂项）时直接跳过。"""
    if not (store.cfg.data_dir / "previews").is_dir():
        return False
    row = store.conn.execute("SELECT value FROM state WHERE key='migrate_done'").fetchone()
    return not (row and row[0] == "1")


def _mark_migrate_done(store) -> None:
    with store.tx() as c:
        c.execute("INSERT OR REPLACE INTO state(key, value) VALUES('migrate_done', '1')")


class _MigrateScanner:
    """按 256 个子目录逐个扫描旧预览图：每个阶段每个子目录只列一遍，跳过系统杂项与本轮 IO 出错的文件。"""

    def __init__(self, root: Path):
        self.root = root
        self.phase = "small"
        self.subs = self._list_subs()
        self.idx = 0
        self.queue: deque[tuple[Path, str, bool]] = deque()
        self.skipped: set[Path] = set()

    def _list_subs(self) -> list[Path]:
        if not self.root.is_dir():
            return []
        with os.scandir(self.root) as it:
            return sorted((Path(e.path) for e in it if e.is_dir() and not _ignored_name(e.name)), key=lambda p: p.name)

    def _scan_one(self, sub: Path, suffixes: tuple[str, ...]) -> list[tuple[Path, str, bool]]:
        found = []
        try:
            with os.scandir(sub) as it:
                for e in it:
                    if _ignored_name(e.name):
                        continue
                    for suf in suffixes:
                        if e.name.endswith(suf):
                            p = Path(e.path)
                            if p not in self.skipped:
                                found.append((p, e.name[:-len(suf)], suf.startswith(".adjusted")))
                            break
        except OSError:
            return []
        found.sort(key=lambda x: x[0].name)
        return found

    def next_batch(self, limit: int, *, stop_after_small: bool = False) -> tuple[bool, list[tuple[Path, str, bool]]]:
        """返回 (是否小图阶段, 至多 limit 条待转项)；同一批不混两阶段。"""
        while True:
            suffixes = SMALL_SUFFIXES if self.phase == "small" else LARGE_SUFFIXES
            batch: list[tuple[Path, str, bool]] = []
            while len(batch) < limit:
                if not self.queue:
                    while self.idx < len(self.subs):
                        sub = self.subs[self.idx]
                        self.idx += 1
                        items = self._scan_one(sub, suffixes)
                        if items:
                            self.queue.extend(items)
                            break
                        if self.phase == "large":
                            _rmdir_quiet(sub)
                    if not self.queue:
                        break
                batch.append(self.queue.popleft())
            if batch:
                return self.phase == "small", batch
            if self.phase == "small":
                self.phase = "large"
                self.subs = self._list_subs()
                self.idx = 0
                if stop_after_small:
                    return False, []
                continue
            self.phase = "done"
            _prune_empty(self.root)
            return False, []

    def put_back(self, items: list[tuple[Path, str, bool]]) -> None:
        for item in reversed(items):
            self.queue.appendleft(item)


def _unlink_and_sync(ctx, path: Path, fp: str, adjusted: bool) -> None:
    """删掉已确认损坏的旧图，并按唯一 1600 判断同步数据库标记。"""
    path.unlink(missing_ok=True)
    _rmdir_quiet(path.parent)
    if ctx.store.sync_preview_state(fp, adjusted=adjusted) and not adjusted:
        ctx.need_files = True


def _migrate_one_batch(ctx, scanner: _MigrateScanner, limit: int, *, stop_after_small: bool = False) -> tuple[int, bool]:
    """处理一批旧图：批内按批提交写库、核对后再删旧图；异常或中断时把未完成的全部放回队列。"""
    cfg, store = ctx.cfg, ctx.store
    phase_small, batch = scanner.next_batch(limit, stop_after_small=stop_after_small)
    if not batch:
        if scanner.phase == "done" and not scanner.skipped:
            _mark_migrate_done(store)
        return 0, False

    remaining = {old_path for old_path, _, _ in batch}
    tasks, done, color_updates = [], 0, []
    try:
        need = sum(p.stat().st_size for p, _, _ in batch if p.is_file())
        _check_room(cfg.data_dir, need)

        for old_path, fp, adjusted in batch:
            if ctx.stopped():
                break
            target_kinds = (("adjusted-thumb", "adjusted-small") if adjusted else ("thumb", "small")) if phase_small else (("adjusted",) if adjusted else ("preview",))
            if store.has_previews(fp, *target_kinds):
                ok, color = _verify_existing(store, fp, target_kinds)
                if ok:
                    if not phase_small and not adjusted:
                        meta = store.get_preview_meta(fp, "preview")
                        if meta and meta[2] is None and old_path.is_file():
                            store.put_previews([(fp, "preview", meta[0], meta[1], hashlib.sha256(old_path.read_bytes()).hexdigest())])
                    if color:
                        color_updates.append((fp, adjusted, color))
                    old_path.unlink(missing_ok=True)
                    remaining.discard(old_path)
                    if not phase_small:
                        _rmdir_quiet(old_path.parent)
                    done += 1
                    continue
            if phase_small:
                large_old = cfg.image_path(fp, "adjusted" if adjusted else "preview")
                use_large = large_old.is_file()
                tasks.append({"old": old_path, "fp": fp, "adjusted": adjusted,
                              "source": str(large_old if use_large else old_path), "fallback": str(old_path) if use_large else None,
                              "large_path": large_old if use_large else None,
                              "edge": cfg.preview_edge, "thumb_edge": cfg.thumb_edge, "small_edge": cfg.small_edge,
                              "include_large": False, "include_smalls": True, "need_color": False})
            else:
                small_kinds = ("adjusted-thumb", "adjusted-small") if adjusted else ("thumb", "small")
                need_color = store.conn.execute(
                    "SELECT 1 FROM adjustments a JOIN contents c ON c.id=a.content_id WHERE c.fingerprint=? AND a.color IS NULL" if adjusted
                    else "SELECT 1 FROM contents WHERE fingerprint=? AND color IS NULL", (fp,)).fetchone() is not None
                tasks.append({"old": old_path, "fp": fp, "adjusted": adjusted, "source": str(old_path), "fallback": None, "large_path": None,
                              "edge": cfg.preview_edge, "thumb_edge": cfg.thumb_edge, "small_edge": cfg.small_edge,
                              "include_large": True, "include_smalls": not store.has_previews(fp, *small_kinds), "need_color": need_color})

        if color_updates:
            _save_colors(store, color_updates)
            color_updates.clear()

        ready: list[tuple[dict, dict]] = []
        for task, r in ctx.pool.map(_convert_legacy, tasks, stop=ctx.stopped):
            if not r["ok"]:
                remaining.discard(task["old"])
                if r.get("large_corrupt") and task["large_path"]:
                    _unlink_and_sync(ctx, task["large_path"], task["fp"], task["adjusted"])
                if r.get("corrupt"):
                    log.warning("旧预览图 %s 已损坏，直接删除并交由原片重做：%s", task["old"], r["error"])
                    _unlink_and_sync(ctx, task["old"], task["fp"], task["adjusted"])
                else:
                    log.warning("读取旧预览图 %s 出错，本轮跳过下次再试：%s", task["old"], r["error"])
                    scanner.skipped.add(task["old"])
                continue
            ready.append((task, r))

        if ready:
            _check_room(cfg.data_dir, sum(len(d) for _, r in ready for _, _, d, _ in r["blobs"]))
            all_rows = [(task["fp"], kind, mime, data, sha) for task, r in ready for kind, mime, data, sha in r["blobs"]]
            try:
                store.put_previews(all_rows)
            except (sqlite3.OperationalError, OSError):
                raise models.ModelMissing(LOW_SPACE_MSG) from None

            verified: list[tuple[dict, dict]] = []
            for task, r in ready:
                if not verify_stored(store, task["fp"], r["blobs"]):
                    log.warning("预览图 %s 写库后核对未通过，保留旧文件", task["old"])
                    scanner.skipped.add(task["old"])
                    remaining.discard(task["old"])
                    continue
                verified.append((task, r))
                if r.get("color"):
                    color_updates.append((task["fp"], task["adjusted"], r["color"]))

            _save_colors(store, color_updates)
            for task, r in verified:
                task["old"].unlink(missing_ok=True)
                remaining.discard(task["old"])
                if r.get("large_corrupt") and task["large_path"]:
                    _unlink_and_sync(ctx, task["large_path"], task["fp"], task["adjusted"])
                if not phase_small:
                    _rmdir_quiet(task["old"].parent)
                done += 1
    finally:
        if remaining:
            put_back = [item for item in batch if item[0] in remaining]
            if put_back:
                scanner.put_back(put_back)

    if not phase_small and not scanner.queue and scanner.idx >= len(scanner.subs) and not scanner.skipped:
        _prune_empty(scanner.root)
        _mark_migrate_done(store)
    return done, phase_small


def migrate(ctx, limit: int = 64, budget: float | None = None) -> int:
    """把旧的 previews/**.jpg 转换进 previews.db：按 256 个子目录逐个处理，先补齐全部小图，再转大图。"""
    root = ctx.cfg.data_dir / "previews"
    if not root.is_dir():
        return 0

    scanner: _MigrateScanner | None = getattr(ctx, "_migrate_scanner", None)
    if scanner is None or scanner.root != root:
        scanner = ctx._migrate_scanner = _MigrateScanner(root)

    if budget is None:
        done, _ = _migrate_one_batch(ctx, scanner, limit)
        return done

    started = time.monotonic()
    total, did_small = 0, False
    while not ctx.stopped():
        done, phase_small = _migrate_one_batch(ctx, scanner, limit, stop_after_small=did_small)
        total += done
        if phase_small:
            did_small = True
            continue
        if did_small or scanner.phase == "done":
            break
        if done == 0 and not scanner.queue and scanner.idx >= len(scanner.subs):
            break
        if time.monotonic() - started >= budget:
            break
    return total
