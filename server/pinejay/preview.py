"""为每份内容生成三档预览图（320 WebP、480 WebP、1600 AVIF），装进 previews.db。只读原片，子进程编码、主进程写库。"""
import hashlib
import io
import logging
import multiprocessing
import os
import sqlite3
import subprocess
import threading
from concurrent.futures import ProcessPoolExecutor, as_completed
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path

from PIL import Image, ImageOps

from . import models
from .store import ONLINE, clear_error, record_error, retryable

log = logging.getLogger(__name__)

Image.MAX_IMAGE_PIXELS = 400_000_000
MIN_EMBEDDED_EDGE = 900
WEBP_QUALITY = 80
AVIF_QUALITY = 65
AVIF_SPEED = 6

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


def encode_tiers(im: Image.Image, small_edge: int, thumb_edge: int, preview_edge: int, *, adjusted: bool = False) -> tuple[tuple[int, int], str, list[tuple[str, str, bytes]]]:
    """一次缩出三档：1600 AVIF、480 WebP、320 WebP，顺带算出平均色。"""
    im = _flatten(im)
    im.thumbnail((preview_edge, preview_edge), Image.Resampling.LANCZOS)
    size = im.size
    large = _encode_avif(im)
    im.thumbnail((thumb_edge, thumb_edge), Image.Resampling.LANCZOS)
    thumb = _encode_webp(im)
    im.thumbnail((small_edge, small_edge), Image.Resampling.LANCZOS)
    small = _encode_webp(im)
    color = avg_color(im)
    kinds = ("adjusted", "adjusted-thumb", "adjusted-small") if adjusted else ("preview", "thumb", "small")
    return size, color, [(kinds[0], "image/avif", large), (kinds[1], "image/webp", thumb), (kinds[2], "image/webp", small)]


def make(task: dict) -> dict:
    """子进程里执行，只生成图片字节，不碰数据库。"""
    try:
        im, source = render(Path(task["path"]), task["kind"], task["orientation"], task["edge"], task["exiftool"])
        size, color, blobs = encode_tiers(im, task["small_edge"], task["thumb_edge"], task["edge"])
        return {"ok": True, "source": source, "size": size, "color": color, "sha": hashlib.sha256(blobs[0][2]).hexdigest(), "blobs": blobs}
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


def _existing(store, fp: str) -> tuple[tuple[int, int], str, str] | None:
    """library.db 重建后，previews.db 或旧 JPEG 还在就直接沿用，不再重读原片。"""
    if store.has_previews(fp, "small", "thumb", "preview"):
        large, small = store.get_preview(fp, "preview"), store.get_preview(fp, "small")
        if large and small:
            with Image.open(io.BytesIO(large[1])) as im:
                size = im.size
            with Image.open(io.BytesIO(small[1])) as im:
                color = avg_color(im)
            return size, color, hashlib.sha256(large[1]).hexdigest()
    thumb_p, large_p = store.cfg.image_path(fp, "thumb"), store.cfg.image_path(fp, "preview")
    if thumb_p.is_file() and large_p.is_file():
        data = large_p.read_bytes()
        with Image.open(io.BytesIO(data)) as im:
            size = im.size
        with Image.open(thumb_p) as im:
            color = avg_color(im)
        return size, color, hashlib.sha256(data).hexdigest()
    return None


def run(ctx, limit: int) -> int:
    cfg, store = ctx.cfg, ctx.store
    todo = store.conn.execute(PENDING + " ORDER BY p.taken_at DESC, p.id DESC LIMIT :limit",
                              {"since": ctx.since, "limit": limit, "edge": cfg.preview_edge}).fetchall()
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
        store.put_previews([(task["fp"], kind, mime, data) for kind, mime, data in r["blobs"]])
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

def _convert_smalls(task: dict) -> dict:
    """子进程：从旧 JPEG 生成 480 与 320 WebP 及平均色，不重读原片。"""
    try:
        with Image.open(task["source"]) as raw:
            im = _flatten(raw)
        im.thumbnail((task["thumb_edge"], task["thumb_edge"]), Image.Resampling.LANCZOS)
        thumb = _encode_webp(im)
        im.thumbnail((task["small_edge"], task["small_edge"]), Image.Resampling.LANCZOS)
        small = _encode_webp(im)
        color = avg_color(im)
        kinds = ("adjusted-thumb", "adjusted-small") if task["adjusted"] else ("thumb", "small")
        return {"ok": True, "color": color, "blobs": [(kinds[0], "image/webp", thumb), (kinds[1], "image/webp", small)]}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def _convert_large(task: dict) -> dict:
    """子进程：从旧 1600 JPEG 生成 1600 AVIF（若缺小图一并补齐），不重读原片。"""
    try:
        with Image.open(task["source"]) as raw:
            im = _flatten(raw)
        im.thumbnail((task["edge"], task["edge"]), Image.Resampling.LANCZOS)
        large = _encode_avif(im)
        kind = "adjusted" if task["adjusted"] else "preview"
        blobs = [(kind, "image/avif", large)]
        color = None
        if task["need_smalls"]:
            im.thumbnail((task["thumb_edge"], task["thumb_edge"]), Image.Resampling.LANCZOS)
            thumb = _encode_webp(im)
            im.thumbnail((task["small_edge"], task["small_edge"]), Image.Resampling.LANCZOS)
            small = _encode_webp(im)
            color = avg_color(im)
            small_kinds = ("adjusted-thumb", "adjusted-small") if task["adjusted"] else ("thumb", "small")
            blobs += [(small_kinds[0], "image/webp", thumb), (small_kinds[1], "image/webp", small)]
        elif task["need_color"]:
            im.thumbnail((task["small_edge"], task["small_edge"]), Image.Resampling.LANCZOS)
            color = avg_color(im)
        return {"ok": True, "color": color, "blobs": blobs}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def verify_stored(store, fp: str, expected: list[tuple[str, str, bytes]]) -> bool:
    """写进 previews.db 后必须读回来核对字节并能解开，核对不过绝不删旧 JPEG。"""
    for kind, mime, data in expected:
        got = store.get_preview(fp, kind)
        if got is None or got[0] != mime or got[1] != data:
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


def _save_color(store, fp: str, adjusted: bool, color: str | None) -> None:
    """只补平均色，绝不动 contents.preview_sha，避免模型重看或人脸重认。"""
    if not color:
        return
    with store.tx() as c:
        if adjusted:
            c.execute("UPDATE adjustments SET color=? WHERE content_id=(SELECT id FROM contents WHERE fingerprint=?) AND color IS NULL", (color, fp))
        else:
            c.execute("UPDATE contents SET color=? WHERE fingerprint=? AND color IS NULL", (color, fp))


def _legacy_files(root: Path, suffixes: tuple[str, ...]) -> list[tuple[Path, str, bool]]:
    if not root.is_dir():
        return []
    found = []
    for sub in sorted(root.iterdir()):
        if not sub.is_dir():
            continue
        for p in sorted(sub.iterdir()):
            name = p.name
            for suf in suffixes:
                if name.endswith(suf):
                    found.append((p, name[:-len(suf)], suf.startswith(".adjusted")))
                    break
    return found


def _prune_empty(root: Path) -> None:
    if not root.is_dir():
        return
    for sub in list(root.iterdir()):
        if sub.is_dir():
            try:
                sub.rmdir()
            except OSError:
                pass
    try:
        root.rmdir()
    except OSError:
        pass


def migrate(ctx, limit: int = 64) -> int:
    """把旧的 previews/**.jpg 转换进 previews.db：先补齐全部小图，再转大图；每张读回核对后才删旧图。

    空间不足时抛出 models.ModelMissing 停下来说明，不删任何旧文件。
    """
    cfg, store = ctx.cfg, ctx.store
    root = cfg.data_dir / "previews"
    if not root.is_dir():
        return 0

    skipped = getattr(ctx, "_migrate_failed", None)
    if skipped is None:
        skipped = ctx._migrate_failed = set()

    small_list = [x for x in _legacy_files(root, (".thumb.jpg", ".adjusted-thumb.jpg")) if x[0] not in skipped]
    phase_small = bool(small_list)
    batch = (small_list if phase_small else [x for x in _legacy_files(root, (".preview.jpg", ".adjusted.jpg")) if x[0] not in skipped])[:limit]
    if not batch:
        if not skipped:
            _prune_empty(root)
        return 0

    # 先检查可用空间，不够就直接停下说明，绝不一边写一边把硬盘写满
    need = sum(p.stat().st_size for p, _, _ in batch if p.is_file())
    models.room(cfg.data_dir, need, "预览图")

    tasks, done = [], 0
    for old_path, fp, adjusted in batch:
        if ctx.stopped():
            break
        target_kinds = (("adjusted-thumb", "adjusted-small") if adjusted else ("thumb", "small")) if phase_small else (("adjusted",) if adjusted else ("preview",))
        if store.has_previews(fp, *target_kinds):
            ok, color = _verify_existing(store, fp, target_kinds)
            if ok:
                _save_color(store, fp, adjusted, color)
                old_path.unlink(missing_ok=True)
                done += 1
                continue
        if phase_small:
            # 优先从旧 1600 大图缩出小图，比从 480 JPEG 二次压缩更清楚，且同样不重读原片
            large_old = cfg.image_path(fp, "adjusted" if adjusted else "preview")
            source = str(large_old if large_old.is_file() else old_path)
            tasks.append({"old": old_path, "fp": fp, "adjusted": adjusted, "source": source,
                          "thumb_edge": cfg.thumb_edge, "small_edge": cfg.small_edge})
        else:
            small_kinds = ("adjusted-thumb", "adjusted-small") if adjusted else ("thumb", "small")
            need_smalls = not store.has_previews(fp, *small_kinds)
            need_color = store.conn.execute(
                "SELECT 1 FROM adjustments a JOIN contents c ON c.id=a.content_id WHERE c.fingerprint=? AND a.color IS NULL" if adjusted
                else "SELECT 1 FROM contents WHERE fingerprint=? AND color IS NULL", (fp,)).fetchone() is not None
            tasks.append({"old": old_path, "fp": fp, "adjusted": adjusted, "source": str(old_path),
                          "edge": cfg.preview_edge, "thumb_edge": cfg.thumb_edge, "small_edge": cfg.small_edge,
                          "need_smalls": need_smalls, "need_color": need_color})

    worker = _convert_smalls if phase_small else _convert_large
    for task, r in ctx.pool.map(worker, tasks, stop=ctx.stopped):
        if not r["ok"]:
            log.warning("转换旧预览图 %s 失败，保留原文件：%s", task["old"], r["error"])
            skipped.add(task["old"])
            continue
        blobs = r["blobs"]
        models.room(cfg.data_dir, sum(len(d) for _, _, d in blobs), "预览图")
        try:
            store.put_previews([(task["fp"], kind, mime, data) for kind, mime, data in blobs])
        except (sqlite3.OperationalError, OSError) as exc:
            raise models.ModelMissing(f"硬盘空间不够，旧预览图存不进数据库：{exc}") from None
        if not verify_stored(store, task["fp"], blobs):
            log.warning("预览图 %s 写库后核对未通过，保留旧文件", task["old"])
            skipped.add(task["old"])
            continue
        _save_color(store, task["fp"], task["adjusted"], r.get("color"))
        task["old"].unlink(missing_ok=True)
        done += 1

    if not _legacy_files(root, (".thumb.jpg", ".adjusted-thumb.jpg", ".preview.jpg", ".adjusted.jpg")):
        _prune_empty(root)
    return done
