"""把手机、电脑上选的照片存进收件箱。

照片文件夹里只有这里会写，而且只新建文件：不覆盖、不改动、不删除已有的。RawLab Photos 把同一文件夹里主名相同的文件当成一张照片，
两部手机又都有 IMG_0001，所以每一批单独放一个文件夹。
"""
import errno
import logging
import os
import re
import secrets
import shutil
import threading
import time
import unicodedata
from contextlib import contextmanager, suppress
from datetime import datetime
from pathlib import Path

from . import content, meta
from .access import OWNER, Access, for_session
from .errors import ApiError
from .scan import BATCH_DIR, PHOTO_KINDS, VIDEO_EXT

log = logging.getLogger(__name__)

PREFIX, SUFFIX = ".pinejay-upload-", ".part"  # 以点开头，扫描会跳过
MAX_BYTES = 8 * 2 ** 30
KEEP_FREE = 2 ** 30
CHECK_EVERY = 64 * 2 ** 20  # 每写这么多看一次磁盘还剩多少
MAX_STEM = 180  # 字节。多数系统的文件名上限是 255 字节，留出加“ (2)”的位置
KEEP_RECENT = 20_000
RESERVED = re.compile(r"(con|prn|aux|nul|com[0-9]|lpt[0-9])(\.|$)", re.IGNORECASE)  # Windows 留给设备的名字


def too_large() -> ApiError:
    return ApiError("request_too_large", "单个文件不能超过 8 GB", 413, {"max_bytes": MAX_BYTES})


def _disk_full() -> ApiError:
    return ApiError("disk_full", "收件箱所在的磁盘空间不够了，清出一些再传", 507)


def _not_writable(path: Path, exc: OSError) -> ApiError:
    return ApiError("folder_not_writable", "没法往这个文件夹里存照片。请检查文件夹的权限；NAS 版还要给它单独加一条可写的挂载（不带 :ro），见安装说明",
                    409, {"path": str(path), "reason": exc.strerror or type(exc).__name__})


@contextmanager
def _disk():
    try:
        yield
    except OSError as exc:
        if exc.errno in (errno.ENOSPC, errno.EDQUOT):
            raise _disk_full() from exc
        raise


def _new_temp(folder: Path):
    # 不用 tempfile：它在 Windows 上遇到不能写的文件夹会反复重试，建出来的文件也只有自己能读
    path = folder / f"{PREFIX}{secrets.token_hex(8)}{SUFFIX}"
    return path, open(path, "xb")


def check_inbox(conn, folder_id: int) -> None:
    """设成收件箱之前先真的写一次，免得选了一堆照片才发现存不进去。"""
    row = conn.execute("SELECT path FROM u.folders WHERE id=? AND removed_at IS NULL", (folder_id,)).fetchone()
    if row is None:
        raise ApiError("not_found", "没有这个照片文件夹", 404, {"folder_id": folder_id})
    root = Path(row["path"])
    if not root.is_dir():
        raise ApiError("folder_not_found", "找不到这个文件夹，可能是磁盘没有连接", details={"path": str(root)})
    try:
        path, f = _new_temp(root)
        f.close()
        path.unlink()
    except OSError as exc:
        raise _not_writable(root, exc) from exc


def inbox(conn) -> tuple[int, Path] | None:
    from . import settings
    folder_id = settings.load(conn).inbox_folder_id
    row = folder_id and conn.execute("SELECT path FROM u.folders WHERE id=?", (folder_id,)).fetchone()
    return (folder_id, Path(row["path"])) if row else None


def sweep(conn) -> None:
    """清掉上次没传完就退出留下的半截文件。只在开始接受上传之前做。"""
    found = inbox(conn)
    if not found:
        return
    try:
        folders = [found[1], *(d for d in found[1].iterdir() if BATCH_DIR.fullmatch(d.name) and d.is_dir() and not d.is_symlink())]
        for folder in folders:
            left = list(folder.glob(f"{PREFIX}*{SUFFIX}"))
            for path in left:
                path.unlink(missing_ok=True)
            if left and folder != found[1] and not any(folder.iterdir()):
                folder.rmdir()
    except OSError:
        pass  # 磁盘没连上或改成了只读，下次启动再清


def clean_name(raw: str) -> tuple[str, str]:
    """只留最后一段，去掉各系统不允许的字符；返回 (主名, 扩展名)。"""
    name = unicodedata.normalize("NFC", raw).replace("\\", "/").rpartition("/")[2]
    name = "".join(ch for ch in name if unicodedata.category(ch) not in ("Cc", "Cs") and ch not in '<>:"|?*').strip()
    stem, dot, ext = name.rpartition(".")
    if not dot or ext.lower() not in PHOTO_KINDS and ext.lower() not in VIDEO_EXT:
        raise ApiError("unsupported_file", "RawLab Photos 不认识这种格式的文件", 415, {"name": name})
    stem = stem.lstrip(".@# ").encode()[:MAX_STEM].decode(errors="ignore").rstrip(". ")
    return f"_{stem}" if RESERVED.match(stem) else stem or "photo", ext


def on_disk(conn, fingerprint: str, access: Access = OWNER) -> bool:
    """库里有这份内容，而且文件还在。刚被删掉、还没重新扫描的不能算有，否则用户会以为已经存好；文件夹没连上时没法核对，按有算。

    只在看得到的文件夹里找：说“已有”却又看不到，等于告诉家人有照片藏着。"""
    f_sql, f_args = access.folder_clause("f")
    extra = f" AND {f_sql}" if f_sql else ""
    return any(os.path.isfile(os.path.join(r["path"], r["rel_path"])) or not os.path.isdir(r["path"]) for r in conn.execute(
        f"""SELECT d.path, f.rel_path FROM contents c JOIN files f ON f.content_id=c.id JOIN u.folders d ON d.id=f.folder_id
            WHERE c.fingerprint=?{extra}""", (fingerprint, *f_args)))


def _shrunk(path: Path):
    from PIL import Image, ImageOps
    with Image.open(path) as im:
        return ImageOps.exif_transpose(im).convert("RGB").reduce(8)


def _from_heic(conn, path: Path, stem: str, access: Access) -> bool:
    """iPhone 默认先把 HEIC 转成 JPEG 再交给网页，指纹对不上，但库里可能早就有原图了。

    同名、同机型、同一秒拍的 HEIC 才拿来比画面。只转过格式的几乎没有差别；在手机上调过色、擦掉过东西的差得多，那是另一张，要存。
    拿不准就存：重复一张不要紧，漏掉一张就找不回来了。"""
    from PIL import ImageChops, ImageStat
    try:
        shot = meta.read_basic(path)
        at, model = meta.parse_datetime(shot["DateTimeOriginal"]), shot["Model"]
        if not at or not model:
            return False
        f_sql, f_args = access.folder_clause("f")
        extra = f" AND {f_sql}" if f_sql else ""
        for r in conn.execute(
                f"""SELECT d.path, f.rel_path FROM photos p JOIN meta m ON m.photo_id=p.id
                    JOIN files f ON f.photo_id=p.id AND f.kind='heif' JOIN u.folders d ON d.id=f.folder_id
                    WHERE p.stem=? AND m.camera_at=? AND m.model=?{extra}""", (stem.casefold(), at, str(model).strip(), *f_args)):
            import pillow_heif
            pillow_heif.register_heif_opener()
            original = Path(r["path"], r["rel_path"])
            if not original.is_file():
                continue
            a, b = _shrunk(original), _shrunk(path)
            if a.size != b.size:
                continue
            apart = ImageChops.difference(a, b)
            # iOS 27 转出来的平均差 0.4、最大差 5；提亮 3% 平均差就到 1.7，擦掉 12 像素见方的一块最大差有 54
            if max(ImageStat.Stat(apart).mean) < 1 and max(high for _, high in apart.getextrema()) < 16:
                return True
    except Exception as exc:  # 文件坏了或读到一半磁盘断开，都当作没认出来，照常存
        log.debug("没法和库里的 HEIC 比对 %s: %s", path, exc)
    return False


def _claim(folder: Path, stem: str, ext: str) -> Path:
    """占住一个没人用的文件名。RAW 和同名的 JPEG 或 HEIC 是一对，名字不变；其余主名相同的是另一张照片，要改名才不会被合并。"""
    taken, partners = set(), {}
    for name in os.listdir(folder):
        other, _, kind = name.casefold().rpartition(".")
        taken.add(name.casefold())
        if kind in PHOTO_KINDS:
            partners.setdefault(other, set()).add(PHOTO_KINDS[kind] == "raw")
    kind = PHOTO_KINDS.get(ext.lower())
    for n in range(1, len(taken) + 100):
        name = f"{stem} ({n})" if n > 1 else stem
        if f"{name}.{ext}".casefold() in taken or kind and (kind == "raw") in partners.get(name.casefold(), ()):
            continue
        path = folder / f"{name}.{ext}"
        try:
            open(path, "xb").close()  # 已经有了就报错，绝不覆盖
            return path
        except FileExistsError:
            continue
    raise ApiError("conflict", "这个文件夹里同名的文件太多了", 409)


def _not_set(access: Access) -> ApiError:
    # 收件箱对家人藏起来时也这么说，不透露有这么个文件夹
    return ApiError("inbox_not_set", "还没有选收件箱，请先在“设置 -> 照片文件夹”里选一个" if access.is_owner else "收件箱还没设好，请主人到设置里看看", 409)


class Inbox:
    """接收上传。同一份内容、同一个文件名可能同时传来，最后几步排队做。"""

    def __init__(self, store):
        self.store, self.lock = store, threading.Lock()
        self.recent: dict[str, tuple[Path, tuple, dict]] = {}  # 刚存好、还没扫描进库的，按指纹记着，免得重复收

    def begin(self, batch: str, name: str, modified: int | None, length: int | None, access: Access = OWNER) -> "Upload":
        try:
            datetime.strptime(batch if BATCH_DIR.fullmatch(batch) else "", "%Y-%m-%d %H.%M.%S")
        except ValueError:
            raise ApiError("invalid_parameter", "batch 应为 2026-12-26 20.30.45 这样的时间", details={"parameter": "batch"}) from None
        stem, ext = clean_name(name)
        found = inbox(self.store.conn)
        if found is None or not access.can_see_folder(found[0]):
            raise _not_set(access)
        folder_id, root = found
        if not root.is_dir():
            raise ApiError("folder_offline", "收件箱文件夹没有连上，请检查磁盘", 503, {"path": str(root)})
        if shutil.disk_usage(root).free - (length or 0) < KEEP_FREE:
            raise _disk_full()
        return Upload(self, folder_id, root / batch, (name, stem, ext), modified)


class Upload:
    def __init__(self, box: Inbox, folder_id: int, folder: Path, names: tuple[str, str, str], modified: int | None):
        self.box, self.folder_id, self.folder, self.names, self.modified = box, folder_id, folder, names, modified
        self.size = self.unchecked = 0
        try:
            with box.lock:  # 别的请求可能正要删掉空文件夹
                folder.mkdir(exist_ok=True)
                self.temp, self.file = _new_temp(folder)
        except OSError as exc:
            raise _not_writable(folder.parent, exc) from exc

    def write(self, chunk: bytes) -> None:
        self.size += len(chunk)
        self.unchecked += len(chunk)
        if self.size > MAX_BYTES:
            raise too_large()
        with _disk():
            if self.unchecked >= CHECK_EVERY:
                self.unchecked = 0
                if shutil.disk_usage(self.folder).free < KEEP_FREE:
                    raise _disk_full()
            self.file.write(chunk)

    def finish(self, session: dict) -> dict:
        """access 要在传完以后重新取：传一个大文件的工夫，主人可能关掉了上传，或把文件夹藏了起来。"""
        if not self.size:
            raise ApiError("empty_file", "这个文件是空的", 400)
        with _disk():
            self.file.flush()
            os.fsync(self.file.fileno())
            self.file.close()
            fingerprint = content.fingerprint(self.temp)
            if self.modified and self.modified <= time.time() * 1000:
                os.utime(self.temp, ns=(self.modified * 1_000_000,) * 2)
            with self.box.lock:
                conn = self.box.store.conn
                access = for_session(conn, session)
                access.need("upload")
                if not access.is_owner and (not access.can_see_folder(self.folder_id) or inbox(conn) != (self.folder_id, self.folder.parent)):
                    raise _not_set(access)
                return self._keep(fingerprint, access)

    def _keep(self, fingerprint: str, access: Access) -> dict:
        name, stem, ext = self.names
        conn, recent, source = self.box.store.conn, self.box.recent, (self.folder, name)
        if (hit := recent.get(fingerprint)) and access.can_see_folder(hit[2]["folder_id"]) and hit[0].is_file():
            # 回复在路上丢了，网页又传了一遍：还是同一张，照旧说存好了
            return hit[2] if hit[1] == source else {"status": "exists"}
        if on_disk(conn, fingerprint, access) or ext.lower() in ("jpg", "jpeg") and _from_heic(conn, self.temp, stem, access):
            return {"status": "exists"}
        path = _claim(self.folder, stem, ext)
        try:
            os.replace(self.temp, path)
        except OSError:
            path.unlink(missing_ok=True)
            raise
        result = {"status": "saved", "folder_id": self.folder_id, "dir": self.folder.name, "name": path.name}
        recent[fingerprint] = path, source, result
        if len(recent) > KEEP_RECENT:
            del recent[next(iter(recent))]
        return result

    def discard(self) -> None:
        """没存成就不留痕迹；存好以后临时文件已经改了名，什么也不会删。"""
        with suppress(OSError):  # 磁盘满时关文件也会报错
            self.file.close()
        with self.box.lock, suppress(OSError):
            self.temp.unlink(missing_ok=True)
            self.folder.rmdir()  # 里面有照片时删不掉，正好
