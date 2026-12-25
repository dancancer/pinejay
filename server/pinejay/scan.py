"""扫描照片文件夹，把文件按“目录 + 文件名主干”归成照片。只读目录信息，不打开文件。"""
import logging
import os
import re
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from .store import now

log = logging.getLogger(__name__)

RAW_EXT = {"arw", "pef", "dng", "x3f", "raf", "nef", "cr2", "cr3", "orf", "rw2", "srw", "3fr", "iiq", "nrw", "sr2"}
KINDS = {**dict.fromkeys(RAW_EXT, "raw"), **dict.fromkeys(("jpg", "jpeg"), "jpeg"),
         **dict.fromkeys(("hif", "heif", "heic"), "heif"), **dict.fromkeys(("png", "tif", "tiff", "webp"), "image")}

# Lightroom “增强”生成的 DNG（如 DSC02073-已增强-降噪.dng）与原片是同一画面，归入原片。
# 而 IMGP0081-2.PEF、xxx (2).jpg 是文件名撞号的另一张照片，不能合并。
DERIVATIVE_RE = re.compile(r"^(?P<parent>.+?)-(已增强|enhanced)(-.*)?$", re.IGNORECASE)

# 隐藏目录、NAS 系统目录（@eaDir、#recycle）和 macOS 的 ._ 文件
SKIP_PREFIXES = (".", "@", "#")

DATE_DIR = re.compile(r"(?<!\d)(\d{4})[-_.]?(\d{2})[-_.]?(\d{2})(?!\d)")

# 一次少掉一半以上的文件，多半是磁盘没挂好而不是用户删的；文件本来就很少时不做这个判断
SUSPICIOUS_MIN = 20


def split_name(rel_path: str) -> tuple[str, str, str, str]:
    d, _, name = rel_path.rpartition("/")
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    return d, name, stem, ext.lower()


def walk(root: Path, exclude=()) -> tuple[list[tuple[str, int, float]], list[str]]:
    """返回 ([(相对路径, 大小, 修改时间)], [读不出来的目录或文件])。"""
    excluded = set(exclude)
    found, unreadable, stack = [], [], [""]
    while stack:
        cur = stack.pop()
        prefix = cur + "/" if cur else ""
        try:
            with os.scandir(root / cur) as it:
                entries = list(it)
        except OSError as exc:
            log.warning("无法读取目录 %s: %s", root / cur, exc)
            unreadable.append(cur)
            continue
        for e in entries:
            if e.name.startswith(SKIP_PREFIXES):
                continue
            rel = prefix + e.name
            try:
                if e.is_dir(follow_symlinks=False):
                    if rel not in excluded:
                        stack.append(rel)
                elif e.is_file(follow_symlinks=False) and split_name(e.name)[3] in KINDS:
                    rel.encode("utf-8")  # 编码损坏的文件名存不进数据库
                    st = e.stat(follow_symlinks=False)
                    found.append((rel, st.st_size, st.st_mtime))
            except OSError as exc:
                log.warning("无法读取 %s: %s", root / rel, exc)
                unreadable.append(rel)
            except UnicodeEncodeError:
                log.warning("文件名编码无法识别，已跳过：%r", rel)
    return found, unreadable


def group_files(rel_paths) -> dict[str, tuple[tuple[str, str], str]]:
    """返回 rel_path -> ((目录, 主干), 角色)。角色为 primary 或 derivative。"""
    stems: dict[str, set[str]] = defaultdict(set)
    parsed = {}
    for p in rel_paths:
        d, _, stem, _ = split_name(p)
        parsed[p] = (d, stem.casefold())
        stems[d].add(stem.casefold())
    out = {}
    for p, (d, key) in parsed.items():
        m = DERIVATIVE_RE.match(key)
        if m and m.group("parent") in stems[d]:
            out[p] = ((d, m.group("parent")), "derivative")
        else:
            out[p] = ((d, key), "primary")
    return out


def pick_files(files: list[dict]) -> tuple[int, int]:
    """为一张照片挑选读拍摄参数的文件（RAW 优先）和取预览的文件（相机 JPEG 优先，RAW 内嵌预览其次）。"""
    pool = [f for f in files if f["role"] == "primary"] or files

    def first(kinds):
        return min(pool, key=lambda f: (kinds.index(f["kind"]), f["rel_path"]))["id"]

    return first(("raw", "heif", "jpeg", "image")), first(("jpeg", "raw", "heif", "image"))


def forget_files(c, file_ids: list[int]) -> None:
    ids = [(i,) for i in file_ids]
    # 记下这份内容从某处消失过：之后同一位置出现它，说明是别的照片改名过来的，不是原来那张被编辑
    c.executemany("UPDATE contents SET gone_at=? WHERE id=(SELECT content_id FROM files WHERE id=?)",
                  [(now(), i) for i in file_ids])
    c.executemany("DELETE FROM files WHERE id=?", ids)


def drop_photos(c, photo_ids: list[int]) -> None:
    ids = [(i,) for i in photo_ids]
    c.executemany("UPDATE photos SET copy_of=NULL WHERE copy_of=?", ids)  # 留着的那份没了，其他几份先都显示出来
    for table, column in (("meta", "photo_id"), ("places", "photo_id"), ("texts", "photo_id"), ("errors", "photo_id"), ("photos", "id")):
        c.executemany(f"DELETE FROM {table} WHERE {column}=?", ids)


def file_time(mtime: float) -> str:
    try:
        return datetime.fromtimestamp(mtime).isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return "1970-01-01T00:00:00"


def valid_datetime(y, mo, d, h=0, mi=0, s=0) -> str | None:
    try:
        dt = datetime(*(int(x) for x in (y, mo, d, h, mi, s)))
    except ValueError:  # 相机写了不存在的日期，如 2 月 30 日
        return None
    return dt.isoformat() if 1990 <= dt.year <= 2100 else None


def folder_date(rel_dir: str) -> str | None:
    # 离照片最近的目录优先
    for part in reversed(rel_dir.split("/")):
        for m in DATE_DIR.finditer(part):
            if found := valid_datetime(*m.groups()):
                return found
    return None


def first_guess(rel_dir: str, mtime: float) -> tuple[str, str]:
    """照片里没写拍摄时间，或还没读到时先用的时间。搬动、拷贝会改掉文件时间，所以文件夹名里的日期优先。"""
    if found := folder_date(rel_dir):
        return found, "folder"
    return file_time(mtime), "file"


def _set_state(c, folder_id: int, status: str, message: str | None, files: int | None) -> None:
    c.execute("""INSERT INTO folder_state(folder_id, status, message, files, scanned_at) VALUES(?,?,?,?,?)
                 ON CONFLICT(folder_id) DO UPDATE SET status=excluded.status, message=excluded.message,
                 files=COALESCE(excluded.files, files), scanned_at=excluded.scanned_at""",
              (folder_id, status, message, files, now()))


def run(store, folder: dict, accept_missing: bool = False) -> dict:
    """扫描一个照片文件夹。文件夹连不上，或看起来像没挂好时，保留原有记录，不当成删除。"""
    fid, root = folder["id"], Path(folder["path"])
    known = {r["rel_path"]: r for r in store.conn.execute(
        "SELECT id, rel_path, size, mtime FROM files WHERE folder_id=?", (fid,))}
    unchanged = {"added": 0, "changed": 0, "removed": 0, "files": len(known)}
    if not root.is_dir():
        with store.tx() as c:
            _set_state(c, fid, "offline", "找不到这个文件夹，可能是磁盘没有连接", None)
        return dict(unchanged, status="offline")

    found, unreadable = walk(root, folder["exclude"])
    under = lambda rel, tops: any(rel == t or rel.startswith(t + "/") for t in tops)
    if "" in unreadable or (not found and not accept_missing and any(not under(rel, folder["exclude"]) for rel in known)):
        with store.tx() as c:
            _set_state(c, fid, "offline", "文件夹打不开或是空的，可能是磁盘没有挂载", None)
        return dict(unchanged, status="offline")

    present = {rel for rel, _, _ in found}
    lost = [r for rel, r in known.items() if rel not in present and not under(rel, unreadable)]
    # 用户自己排除掉的目录不算“少了”
    vanished = sum(not under(r["rel_path"], folder["exclude"]) for r in lost)
    suspicious = not accept_missing and len(known) >= SUSPICIOUS_MIN and vanished > len(known) * 0.5
    if suspicious:
        lost = []

    added = changed = 0
    with store.tx() as c:
        # 扫描大文件夹要好几分钟，期间用户可能已把它移除或换了位置，这时结果作废
        if not c.execute("SELECT 1 FROM u.folders WHERE id=? AND path=? AND removed_at IS NULL", (fid, folder["path"])).fetchone():
            return dict(unchanged, status="removed", files=0)
        for rel, size, mtime in found:
            row = known.get(rel)
            if row is None:
                d, name, _, ext = split_name(rel)
                c.execute("INSERT INTO files(folder_id, rel_path, dir, name, ext, kind, size, mtime) VALUES(?,?,?,?,?,?,?,?)",
                          (fid, rel, d, name, ext, KINDS[ext], size, mtime))
                added += 1
            elif row["size"] != size or abs(row["mtime"] - mtime) > 0.001:
                c.execute("UPDATE files SET size=?, mtime=?, content_id=NULL WHERE id=?", (size, mtime, row["id"]))
                changed += 1
        forget_files(c, [r["id"] for r in lost])
        if added or changed or lost:
            _regroup(c, fid)
        message = f"上次有 {len(known)} 个文件，这次只找到 {len(found)} 个，请确认是否真的删除了" if suspicious else None
        _set_state(c, fid, "suspicious" if suspicious else "online", message, len(found))
    return {"status": "suspicious" if suspicious else "online", "files": len(found), "added": added,
            "changed": changed, "removed": len(lost)}


def _regroup(c, fid: int) -> None:
    files = [dict(r) for r in c.execute("SELECT id, rel_path, kind, ext, mtime, photo_id FROM files WHERE folder_id=?", (fid,))]
    groups = group_files([f["rel_path"] for f in files])
    members: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for f in files:
        key, f["role"] = groups[f["rel_path"]]
        members[key].append(f)
    existing = {(r["dir"], r["stem"]): r for r in c.execute(
        "SELECT id, dir, stem, meta_file_id, preview_file_id, formats FROM photos WHERE folder_id=?", (fid,))}
    drop_photos(c, [r["id"] for key, r in existing.items() if key not in members])
    seen_at, moved = now(), []
    for key, group in members.items():
        meta_id, preview_id = pick_files(group)
        formats = ",".join(sorted({f["ext"] for f in group}))
        row = existing.get(key)
        if row is None:
            by_id = {f["id"]: f for f in group}
            pid = c.execute(
                """INSERT INTO photos(folder_id, dir, stem, meta_file_id, preview_file_id, formats, has_raw, added_at,
                   taken_at, taken_src) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (fid, *key, meta_id, preview_id, formats, int(any(f["kind"] == "raw" for f in group)), seen_at,
                 *first_guess(key[0], by_id[meta_id]["mtime"]))).lastrowid
        else:
            pid = row["id"]
            if (row["meta_file_id"], row["preview_file_id"], row["formats"]) != (meta_id, preview_id, formats):
                c.execute("UPDATE photos SET meta_file_id=?, preview_file_id=?, formats=?, has_raw=? WHERE id=?",
                          (meta_id, preview_id, formats, int(any(f["kind"] == "raw" for f in group)), pid))
        moved += [(pid, f["role"], f["id"]) for f in group if f["photo_id"] != pid]
    c.executemany("UPDATE files SET photo_id=?, role=? WHERE id=?", moved)
    # 删掉了 JPEG 只留 RAW 之类的情况：改用的预览来源早已有指纹，直接换过去
    c.execute("""UPDATE photos SET content_id=f.content_id FROM files f WHERE f.id=photos.preview_file_id
                 AND photos.folder_id=? AND f.content_id IS NOT NULL AND photos.content_id IS NOT f.content_id""", (fid,))
