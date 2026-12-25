"""为每份内容生成三档预览图（320 WebP、480 WebP、1600 AVIF），装进 previews.db。只读原片，子进程编码、主进程写库。"""
import hashlib
import io
import logging
import multiprocessing
import os
import sqlite3
import subprocess
import threading
from collections import deque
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
LEGACY_JPEG_QUALITY = 85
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
                AND {retryable('preview')}
              GROUP BY c.id"""


def _existing(store, fp: str) -> tuple[tuple[int, int], str, str] | None:
    """library.db 重建后，previews.db 或旧 JPEG 还在就直接沿用，不再重读原片。"""
    if store.has_previews(fp, "small", "thumb", "preview"):
        large, small = store.get_preview_meta(fp, "preview"), store.get_preview(fp, "small")
        if large and small:
            with Image.open(io.BytesIO(large[1])) as im:
                size = im.size
                sha = large[2] or _legacy_jpeg_sha(_flatten(im))
            with Image.open(io.BytesIO(small[1])) as im:
                color = avg_color(im)
            return size, color, sha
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
        store.put_previews([(task["fp"], kind, mime, data, sha) for kind, mime, data, sha in r["blobs"]])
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


def _save_color(store, fp: str, adjusted: bool, color: str | None) -> None:
    """只补平均色，绝不动 contents.preview_sha，避免模型重看或人脸重认。"""
    if not color:
        return
    with store.tx() as c:
        if adjusted:
            c.execute("UPDATE adjustments SET color=? WHERE content_id=(SELECT id FROM contents WHERE fingerprint=?) AND color IS NULL", (color, fp))
        else:
            c.execute("UPDATE contents SET color=? WHERE fingerprint=? AND color IS NULL", (color, fp))


def _check_room(folder: Path, need: int) -> None:
    try:
        models.room(folder, need, "预览图")
    except models.ModelMissing:
        raise models.ModelMissing(LOW_SPACE_MSG) from None


def _prune_empty(root: Path) -> None:
    if not root.is_dir():
        return
    with os.scandir(root) as it:
        for entry in it:
            if entry.is_dir():
                try:
                    os.rmdir(entry.path)
                except OSError:
                    pass
    try:
        root.rmdir()
    except OSError:
        pass


class _MigrateScanner:
    """按 256 个子目录逐个扫描旧预览图：每个阶段每个子目录只列一遍，中断后重开从剩余目录接着来。"""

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
            return sorted((Path(e.path) for e in it if e.is_dir()), key=lambda p: p.name)

    def _scan_one(self, sub: Path, suffixes: tuple[str, ...]) -> list[tuple[Path, str, bool]]:
        found = []
        try:
            with os.scandir(sub) as it:
                for e in it:
                    name = e.name
                    for suf in suffixes:
                        if name.endswith(suf):
                            p = Path(e.path)
                            if p not in self.skipped:
                                found.append((p, name[:-len(suf)], suf.startswith(".adjusted")))
                            break
        except FileNotFoundError:
            return []
        found.sort(key=lambda x: x[0].name)
        return found

    def next_batch(self, limit: int) -> tuple[bool, list[tuple[Path, str, bool]]]:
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
                continue
            if not self.skipped:
                _prune_empty(self.root)
            return False, []

    def put_back(self, items: list[tuple[Path, str, bool]]) -> None:
        for item in reversed(items):
            self.queue.appendleft(item)


def _legacy_files(root: Path, suffixes: tuple[str, ...]) -> list[tuple[Path, str, bool]]:
    """供测试/统计检查某个后缀是否还有未转完的旧图。"""
    if not root.is_dir():
        return []
    found = []
    with os.scandir(root) as it:
        subs = sorted((Path(e.path) for e in it if e.is_dir()), key=lambda p: p.name)
    for sub in subs:
        with os.scandir(sub) as entries:
            for e in sorted(entries, key=lambda x: x.name):
                for suf in suffixes:
                    if e.name.endswith(suf):
                        found.append((Path(e.path), e.name[:-len(suf)], suf.startswith(".adjusted")))
                        break
    return found


def migrate(ctx, limit: int = 64) -> int:
    """把旧的 previews/**.jpg 转换进 previews.db：按 256 个子目录逐个处理，先补齐全部小图，再转大图；每张读回核对后才删旧图。

    空间不足时抛出 models.ModelMissing 停下来说明，不删任何旧文件。
    """
    cfg, store = ctx.cfg, ctx.store
    root = cfg.data_dir / "previews"
    if not root.is_dir():
        return 0

    scanner: _MigrateScanner | None = getattr(ctx, "_migrate_scanner", None)
    if scanner is None or scanner.root != root:
        scanner = ctx._migrate_scanner = _MigrateScanner(root)

    phase_small, batch = scanner.next_batch(limit)
    if not batch:
        return 0

    # 先检查可用空间，不够就直接停下说明，绝不一边写一边把硬盘写满
    need = sum(p.stat().st_size for p, _, _ in batch if p.is_file())
    try:
        _check_room(cfg.data_dir, need)
    except models.ModelMissing:
        scanner.put_back(batch)
        raise

    tasks, done = [], 0
    for i, (old_path, fp, adjusted) in enumerate(batch):
        if ctx.stopped():
            scanner.put_back(batch[i:])
            break
        target_kinds = (("adjusted-thumb", "adjusted-small") if adjusted else ("thumb", "small")) if phase_small else (("adjusted",) if adjusted else ("preview",))
        if store.has_previews(fp, *target_kinds):
            ok, color = _verify_existing(store, fp, target_kinds)
            if ok:
                # 已有大图若缺 sha（如中断于旧版本），补记旧文件 sha 后再删
                if not phase_small and not adjusted:
                    meta = store.get_preview_meta(fp, "preview")
                    if meta and meta[2] is None and old_path.is_file():
                        old_sha = hashlib.sha256(old_path.read_bytes()).hexdigest()
                        store.put_previews([(fp, "preview", meta[0], meta[1], old_sha)])
                _save_color(store, fp, adjusted, color)
                old_path.unlink(missing_ok=True)
                if not phase_small:
                    try:
                        old_path.parent.rmdir()
                    except OSError:
                        pass
                done += 1
                continue
        if phase_small:
            # 优先从旧 1600 大图缩出小图，比从 480 JPEG 二次压缩更清楚，且同样不重读原片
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

    for task, r in ctx.pool.map(_convert_legacy, tasks, stop=ctx.stopped):
        if not r["ok"]:
            log.warning("转换旧预览图 %s 失败，保留原文件：%s", task["old"], r["error"])
            scanner.skipped.add(task["old"])
            continue
        blobs = r["blobs"]
        _check_room(cfg.data_dir, sum(len(d) for _, _, d, _ in blobs))
        try:
            store.put_previews([(task["fp"], kind, mime, data, sha) for kind, mime, data, sha in blobs])
        except (sqlite3.OperationalError, OSError):
            raise models.ModelMissing(LOW_SPACE_MSG) from None
        if not verify_stored(store, task["fp"], blobs):
            log.warning("预览图 %s 写库后核对未通过，保留旧文件", task["old"])
            scanner.skipped.add(task["old"])
            continue
        _save_color(store, task["fp"], task["adjusted"], r.get("color"))
        task["old"].unlink(missing_ok=True)
        if not phase_small:
            try:
                task["old"].parent.rmdir()
            except OSError:
                pass
        done += 1

    if not phase_small and not scanner.queue and scanner.idx >= len(scanner.subs) and not scanner.skipped:
        _prune_empty(root)
    return done
