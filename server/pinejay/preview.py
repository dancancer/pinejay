"""为每份内容生成三档预览图（320 WebP、480 WebP、1600 AVIF），装进 previews.db。只读原片，子进程编码、主进程写库。"""
import hashlib
import io
import json
import logging
import multiprocessing
import os
import sqlite3
import subprocess
import threading
import time
from collections import deque
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path

from PIL import Image, ImageOps

from . import models, scan, video
from .store import ONLINE, clear_error, record_error, retryable

log = logging.getLogger(__name__)

Image.MAX_IMAGE_PIXELS = 400_000_000
MIN_EMBEDDED_EDGE = 900
WEBP_QUALITY = 80
AVIF_QUALITY = 65
AVIF_SPEED = 6
LEGACY_JPEG_QUALITY = 85
MIGRATE_ROUND = 8.0
VIDEO_BATCH_SECONDS = 20.0
VIDEO_WORKERS = 2
LOW_SPACE_MSG = "硬盘空间不够，旧预览图先不转换，照片照常能看"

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
           proxy: Path | None = None, stop=None) -> tuple[Image.Image, str]:
    if kind == "video":
        tools = video.Tools(ffmpeg, ffprobe, "config", "ready", ()) if ffmpeg and ffprobe else None
        return video.extract_cover(path, tools=tools, thumb=thumb, proxy=proxy, stop=stop), "video"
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


def _encode_webp(im: Image.Image) -> bytes:
    buf = io.BytesIO()
    im.save(buf, "WEBP", quality=WEBP_QUALITY, method=4)
    return buf.getvalue()


def _encode_avif(im: Image.Image) -> bytes:
    buf = io.BytesIO()
    im.save(buf, "AVIF", quality=AVIF_QUALITY, speed=AVIF_SPEED)
    return buf.getvalue()


def to_jpeg(data: bytes, quality: int = 88) -> bytes:
    """遇到不认 AVIF 的旧浏览器或 MCP 时，临时转成 JPEG。"""
    with Image.open(io.BytesIO(data)) as im:
        buf = io.BytesIO()
        im.convert("RGB").save(buf, "JPEG", quality=quality, optimize=True)
        return buf.getvalue()


def _legacy_jpeg_sha(im: Image.Image) -> str:
    """按旧版 1600 JPEG（quality=85, optimize=True）在内存里算校验值，只为与老库对齐以沿用模型结果。"""
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=LEGACY_JPEG_QUALITY, optimize=True)
    return hashlib.sha256(buf.getvalue()).hexdigest()


def encode_tiers(
    im: Image.Image,
    small_edge: int,
    thumb_edge: int,
    preview_edge: int,
    *,
    adjusted: bool = False,
    include_large: bool = True,
    include_smalls: bool = True,
    want_sha: bool = False,
) -> tuple[tuple[int, int], str | None, str | None, list[tuple[str, str, bytes, str | None]]]:
    """统一缩图与编码：按需产出 1600 AVIF、480 WebP、320 WebP、平均色与旧规 JPEG 校验值。"""
    im = _flatten(im)
    blobs: list[tuple[str, str, bytes, str | None]] = []
    size, color, sha = im.size, None, None
    if include_large:
        im.thumbnail((preview_edge, preview_edge), Image.Resampling.LANCZOS)
        size = im.size
        if want_sha and not adjusted:
            sha = _legacy_jpeg_sha(im)
        blobs.append(("adjusted" if adjusted else "preview", "image/avif", _encode_avif(im), sha))
    if include_smalls:
        im.thumbnail((thumb_edge, thumb_edge), Image.Resampling.LANCZOS)
        thumb = _encode_webp(im)
        im.thumbnail((small_edge, small_edge), Image.Resampling.LANCZOS)
        small = _encode_webp(im)
        color = avg_color(im)
        kinds = ("adjusted-thumb", "adjusted-small") if adjusted else ("thumb", "small")
        blobs.extend([(kinds[0], "image/webp", thumb, None), (kinds[1], "image/webp", small, None)])
    return size, color, sha, blobs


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
                stop=ctx.stopped,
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
                r = fut.result()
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


def _convert_legacy(task: dict) -> dict:
    """子进程：统一用 encode_tiers 从旧 JPEG 生成目标档位，不重读原片；旧大图记录原文件的校验值。"""
    try:
        raw = Path(task["source"]).read_bytes()
        with Image.open(io.BytesIO(raw)) as im:
            _, color, _, blobs = encode_tiers(
                im,
                task["small_edge"],
                task["thumb_edge"],
                task["edge"],
                adjusted=task["adjusted"],
                include_large=task["include_large"],
                include_smalls=task["include_smalls"],
                want_sha=False,
            )
            if not color and task.get("need_color"):
                small_im = _flatten(im)
                small_im.thumbnail((task["small_edge"], task["small_edge"]), Image.Resampling.LANCZOS)
                color = avg_color(small_im)
        if task["include_large"] and not task["adjusted"]:
            old_sha = hashlib.sha256(raw).hexdigest()
            kind, mime, data, _ = blobs[0]
            blobs[0] = (kind, mime, data, old_sha)
        return {"ok": True, "color": color, "blobs": blobs}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def verify_stored(store, fp: str, expected: list[tuple[str, str, bytes, str | None]]) -> bool:
    """写进 previews.db 后必须读回来核对字节与校验值并能解开，核对不过绝不删旧 JPEG。"""
    for item in expected:
        kind, mime, data = item[0], item[1], item[2]
        sha = item[3] if len(item) > 3 else None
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
    if not updates:
        return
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


def _load_bad(conn) -> dict[str, float]:
    row = conn.execute("SELECT value FROM state WHERE key='migrate_bad'").fetchone()
    if not row or not row[0]:
        return {}
    try:
        data = json.loads(row[0])
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def _save_bad(store, bad: dict[str, float]) -> None:
    with store.tx() as c:
        if bad:
            c.execute("INSERT OR REPLACE INTO state(key, value) VALUES('migrate_bad', ?)", (json.dumps(bad, ensure_ascii=False),))
        else:
            c.execute("DELETE FROM state WHERE key='migrate_bad'")


def _rel_key(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def _mark_online_for_regen(store, fp: str, adjusted: bool) -> bool:
    """坏旧图的原片在线时，标回待生成让 files/adjust 从原片重做；离线不动标记。返回是否标记了在线照片。"""
    with store.tx() as c:
        if adjusted:
            row = c.execute(
                f"""SELECT a.content_id FROM adjustments a JOIN contents c ON c.id=a.content_id
                    JOIN files f ON f.content_id=c.id JOIN photos p ON p.meta_file_id=f.id {ONLINE}
                    WHERE c.fingerprint=? AND a.changed=1 LIMIT 1""", (fp,)).fetchone()
            if row is None:
                return False
            c.execute("UPDATE adjustments SET width=NULL, height=NULL, color=NULL WHERE content_id=?", (row[0],))
            return True
        row = c.execute(
            f"""SELECT c.id FROM contents c JOIN photos p ON p.content_id=c.id {ONLINE}
                WHERE c.fingerprint=? LIMIT 1""", (fp,)).fetchone()
        if row is None:
            return False
        c.execute("UPDATE contents SET preview_edge=NULL, color=NULL WHERE id=?", (row[0],))
        return True


def cleanup_legacy_for(store, fp: str, *, adjusted: bool = False) -> None:
    """从原片重新生成好预览后，清掉该指纹残留的坏旧 JPEG 并移出 migrate_bad，让旧目录能清空。"""
    root = store.cfg.data_dir / "previews"
    if not root.is_dir():
        return
    kinds = ("adjusted-thumb", "adjusted") if adjusted else ("thumb", "preview")
    removed_keys = []
    for kind in kinds:
        p = store.cfg.image_path(fp, kind)
        if p.exists():
            p.unlink(missing_ok=True)
            removed_keys.append(_rel_key(root, p))
            try:
                p.parent.rmdir()
            except OSError:
                pass
    if removed_keys:
        bad = _load_bad(store.conn)
        changed = False
        for key in removed_keys:
            if key in bad:
                del bad[key]
                changed = True
        if changed:
            _save_bad(store, bad)
        _prune_empty(root)


def _remove_junk_files(folder: Path) -> None:
    """清理空目录里残留的 .DS_Store / Thumbs.db 等系统杂项文件，不碰 @eaDir 等非空子目录。"""
    try:
        with os.scandir(folder) as it:
            entries = list(it)
    except OSError:
        return
    if any(not _ignored_name(e.name) for e in entries):
        return
    for e in entries:
        if e.is_file() and (e.name == ".DS_Store" or e.name.lower() == "thumbs.db"):
            try:
                os.unlink(e.path)
            except OSError:
                pass


def _prune_empty(root: Path) -> None:
    if not root.is_dir():
        return
    with os.scandir(root) as it:
        for entry in it:
            if entry.is_dir() and not _ignored_name(entry.name):
                sub = Path(entry.path)
                _remove_junk_files(sub)
                try:
                    os.rmdir(entry.path)
                except OSError:
                    pass
    _remove_junk_files(root)
    try:
        root.rmdir()
    except OSError:
        pass


def migration_pending(store) -> bool:
    """后台循环用：旧 previews/ 目录不存在，或已标为转换完成（仅剩系统杂项/已知坏图）时直接跳过。"""
    root = store.cfg.data_dir / "previews"
    if not root.is_dir():
        return False
    row = store.conn.execute("SELECT value FROM state WHERE key='migrate_done'").fetchone()
    return not (row and row[0] == "1")


def _mark_migrate_done(store) -> None:
    with store.tx() as c:
        c.execute("INSERT OR REPLACE INTO state(key, value) VALUES('migrate_done', '1')")


class _MigrateScanner:
    """按 256 个子目录逐个扫描旧预览图：每个阶段每个子目录只列一遍，跳过系统杂项和已知坏图。"""

    def __init__(self, root: Path, bad: dict[str, float] | None = None):
        self.root = root
        self.phase = "small"
        self.subs = self._list_subs()
        self.idx = 0
        self.queue: deque[tuple[Path, str, bool]] = deque()
        self.skipped: set[Path] = set()
        self.bad: dict[str, float] = dict(bad or {})

    def _list_subs(self) -> list[Path]:
        if not self.root.is_dir():
            return []
        with os.scandir(self.root) as it:
            return sorted((Path(e.path) for e in it if e.is_dir() and not _ignored_name(e.name)), key=lambda p: p.name)

    def _is_known_bad(self, entry: os.DirEntry) -> bool:
        rel = _rel_key(self.root, Path(entry.path))
        recorded = self.bad.get(rel)
        if recorded is None:
            return False
        try:
            return abs(entry.stat().st_mtime - recorded) < 1e-3
        except OSError:
            return True

    def _scan_one(self, sub: Path, suffixes: tuple[str, ...]) -> list[tuple[Path, str, bool]]:
        found = []
        try:
            with os.scandir(sub) as it:
                for e in it:
                    name = e.name
                    if _ignored_name(name):
                        continue
                    for suf in suffixes:
                        if name.endswith(suf):
                            p = Path(e.path)
                            if p not in self.skipped and not self._is_known_bad(e):
                                found.append((p, name[:-len(suf)], suf.startswith(".adjusted")))
                            break
        except FileNotFoundError:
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
                            try:
                                sub.rmdir()
                            except OSError:
                                pass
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


def _record_bad(store, scanner: _MigrateScanner, path: Path) -> None:
    scanner.skipped.add(path)
    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = 0.0
    rel = _rel_key(scanner.root, path)
    scanner.bad[rel] = mtime
    _save_bad(store, scanner.bad)


def _migrate_one_batch(ctx, scanner: _MigrateScanner, limit: int, *, stop_after_small: bool = False) -> tuple[int, bool]:
    """处理一批旧图：批内按批提交写库、核对后再删旧图；异常或中断时把未完成的全部放回队列。"""
    cfg, store = ctx.cfg, ctx.store
    phase_small, batch = scanner.next_batch(limit, stop_after_small=stop_after_small)
    if not batch:
        if scanner.phase == "done":
            _mark_migrate_done(store)
        return 0, False

    remaining = {old_path for old_path, _, _ in batch}
    tasks, done = [], 0
    color_updates: list[tuple[str, bool, str]] = []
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
                            old_sha = hashlib.sha256(old_path.read_bytes()).hexdigest()
                            store.put_previews([(fp, "preview", meta[0], meta[1], old_sha)])
                    if color:
                        color_updates.append((fp, adjusted, color))
                    old_path.unlink(missing_ok=True)
                    remaining.discard(old_path)
                    if not phase_small:
                        try:
                            old_path.parent.rmdir()
                        except OSError:
                            pass
                    done += 1
                    continue
            if phase_small:
                large_old = cfg.image_path(fp, "adjusted" if adjusted else "preview")
                source = str(large_old if large_old.is_file() else old_path)
                tasks.append({"old": old_path, "fp": fp, "adjusted": adjusted, "source": source,
                              "edge": cfg.preview_edge, "thumb_edge": cfg.thumb_edge, "small_edge": cfg.small_edge,
                              "include_large": False, "include_smalls": True, "need_color": False})
            else:
                small_kinds = ("adjusted-thumb", "adjusted-small") if adjusted else ("thumb", "small")
                need_smalls = not store.has_previews(fp, *small_kinds)
                need_color = store.conn.execute(
                    "SELECT 1 FROM adjustments a JOIN contents c ON c.id=a.content_id WHERE c.fingerprint=? AND a.color IS NULL" if adjusted
                    else "SELECT 1 FROM contents WHERE fingerprint=? AND color IS NULL", (fp,)).fetchone() is not None
                tasks.append({"old": old_path, "fp": fp, "adjusted": adjusted, "source": str(old_path),
                              "edge": cfg.preview_edge, "thumb_edge": cfg.thumb_edge, "small_edge": cfg.small_edge,
                              "include_large": True, "include_smalls": need_smalls, "need_color": need_color})

        if color_updates:
            _save_colors(store, color_updates)
            color_updates.clear()

        ready: list[tuple[dict, dict]] = []
        for task, r in ctx.pool.map(_convert_legacy, tasks, stop=ctx.stopped):
            if not r["ok"]:
                log.warning("转换旧预览图 %s 失败，记入 state 并保留原文件：%s", task["old"], r["error"])
                _record_bad(store, scanner, task["old"])
                remaining.discard(task["old"])
                if _mark_online_for_regen(store, task["fp"], task["adjusted"]):
                    ctx.need_files = True
                continue
            ready.append((task, r))

        if ready:
            total_bytes = sum(len(d) for _, r in ready for _, _, d, _ in r["blobs"])
            _check_room(cfg.data_dir, total_bytes)
            all_rows = [(task["fp"], kind, mime, data, sha) for task, r in ready for kind, mime, data, sha in r["blobs"]]
            try:
                store.put_previews(all_rows)
            except (sqlite3.OperationalError, OSError):
                raise models.ModelMissing(LOW_SPACE_MSG) from None

            verified: list[tuple[dict, dict]] = []
            for task, r in ready:
                if not verify_stored(store, task["fp"], r["blobs"]):
                    log.warning("预览图 %s 写库后核对未通过，保留旧文件", task["old"])
                    _record_bad(store, scanner, task["old"])
                    remaining.discard(task["old"])
                    continue
                verified.append((task, r))
                if r.get("color"):
                    color_updates.append((task["fp"], task["adjusted"], r["color"]))

            _save_colors(store, color_updates)
            for task, _ in verified:
                task["old"].unlink(missing_ok=True)
                remaining.discard(task["old"])
                if not phase_small:
                    try:
                        task["old"].parent.rmdir()
                    except OSError:
                        pass
                done += 1
    finally:
        if remaining:
            put_back = [item for item in batch if item[0] in remaining]
            if put_back:
                scanner.put_back(put_back)

    if not phase_small and not scanner.queue and scanner.idx >= len(scanner.subs):
        _prune_empty(scanner.root)
        _mark_migrate_done(store)
    return done, phase_small


def migrate(ctx, limit: int = 64, budget: float | None = None) -> int:
    """把旧的 previews/**.jpg 转换进 previews.db：按 256 个子目录逐个处理，先补齐全部小图，再转大图。

    - budget 为 None 时每次处理一批（limit 张），方便测试逐步推进；
    - budget > 0（后台循环）时：小图阶段一口气转完全库再返回，大图阶段每轮连续转约 budget 秒后让给其他步骤。
    """
    root = ctx.cfg.data_dir / "previews"
    if not root.is_dir():
        return 0

    scanner: _MigrateScanner | None = getattr(ctx, "_migrate_scanner", None)
    if scanner is None or scanner.root != root:
        scanner = ctx._migrate_scanner = _MigrateScanner(root, _load_bad(ctx.store.conn))

    if budget is None:
        done, _ = _migrate_one_batch(ctx, scanner, limit)
        return done

    started = time.monotonic()
    total = 0
    started_in_small = scanner.phase == "small"
    while not ctx.stopped():
        # 从小图阶段开始的这一轮，一口气把全库小图都转完再让给 AI 步骤（不顺带转大图）
        if started_in_small and scanner.phase != "small":
            break
        done, phase_small = _migrate_one_batch(ctx, scanner, limit, stop_after_small=started_in_small and total > 0)
        total += done
        if scanner.phase == "done" or (done == 0 and not scanner.queue):
            break
        if phase_small:
            started_in_small = True
            continue
        if time.monotonic() - started >= budget:
            break
    return total
