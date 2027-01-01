"""扫描照片文件夹，把文件按“目录 + 文件名主干”归成照片。只读目录信息，不打开文件。"""
import logging
import os
import re
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from . import scan_report
from .store import now

log = logging.getLogger(__name__)

RAW_EXT = {"arw", "pef", "dng", "x3f", "raf", "nef", "cr2", "cr3", "orf", "rw2", "srw", "3fr", "iiq", "nrw", "sr2"}
PHOTO_KINDS = {**dict.fromkeys(RAW_EXT, "raw"), **dict.fromkeys(("jpg", "jpeg"), "jpeg"),
               **dict.fromkeys(("hif", "heif", "heic"), "heif"), **dict.fromkeys(("png", "tif", "tiff", "webp"), "image")}
VIDEO_EXT = {"mp4", "mov", "m4v", "mts", "m2ts", "mkv", "avi", "3gp", "webm", "mxf", "insv"}
PROXY_EXT = {"lrf", "lrv"}
THUMB_EXT = {"thm"}
SIDECAR_EXT = {"srt", "aac", "xml"}
VIDEO_KINDS = {**dict.fromkeys(VIDEO_EXT, "video"), **dict.fromkeys(PROXY_EXT, "proxy"),
               **dict.fromkeys(THUMB_EXT, "thumb"), **dict.fromkeys(SIDECAR_EXT, "sidecar")}
KINDS = {**PHOTO_KINDS, **VIDEO_KINDS}

# Lightroom “增强”生成的 DNG（如 DSC02073-已增强-降噪.dng）与原片是同一画面，归入原片。
# 而 IMGP0081-2.PEF、xxx (2).jpg 是文件名撞号的另一张照片，不能合并。
DERIVATIVE_RE = re.compile(r"^(?P<parent>.+?)-(已增强|enhanced)(-.*)?$", re.IGNORECASE)

# 隐藏目录、NAS 系统目录（@eaDir、#recycle）和 macOS 的 ._ 文件
SKIP_PREFIXES = (".", "@", "#")

DATE_DIR = re.compile(r"(?<!\d)(\d{4})[-_.]?(\d{2})[-_.]?(\d{2})(?!\d)")
# 从手机传来的每一批放一个文件夹，见 uploads.py。名字是上传的时间，不能当成拍摄日期
BATCH_DIR = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}\.[0-9]{2}\.[0-9]{2}")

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


def has_ffmpeg(cfg) -> bool:
    """ffmpeg 和 ffprobe 都存在且可执行才收录和处理视频。"""
    return bool(
        cfg and cfg.ffmpeg and cfg.ffprobe
        and os.path.isfile(cfg.ffmpeg) and os.access(cfg.ffmpeg, os.X_OK)
        and os.path.isfile(cfg.ffprobe) and os.access(cfg.ffprobe, os.X_OK)
    )


def group_files(rel_paths, sizes: dict[str, int] | None = None) -> dict[str, tuple[tuple[str, str], str]]:
    """返回 rel_path -> ((目录, 主干), 角色)。只看文件名和大小，不打开文件。
    照片：按 (目录, 主干小写) 分组，角色为 primary / derivative，结果与之前完全一致。
    视频：stem 用带扩展名的完整文件名（小写），不与同名照片撞键；角色为 primary / segment / companion；无主配套文件不收。"""
    stems: dict[str, set[str]] = defaultdict(set)
    photo_parsed = {}
    video_by_dir: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for p in rel_paths:
        d, name, stem, ext = split_name(p)
        if ext in VIDEO_KINDS:
            video_by_dir[d].append((p, name))
        else:
            photo_parsed[p] = (d, stem.casefold())
            stems[d].add(stem.casefold())

    out: dict[str, tuple[tuple[str, str], str]] = {}
    for p, (d, key) in photo_parsed.items():
        m = DERIVATIVE_RE.match(key)
        if m and m.group("parent") in stems[d]:
            out[p] = ((d, m.group("parent")), "derivative")
        else:
            out[p] = ((d, key), "primary")

    if video_by_dir:
        from . import video
        size_map = sizes or {}
        for d, items in video_by_dir.items():
            name_to_rel = {name: rel for rel, name in items}
            dir_sizes = {name: size_map.get(rel, 0) for rel, name in items}
            grouped = video.group_files([name for _, name in items], sizes=dir_sizes)
            folded_counts: dict[str, int] = defaultdict(int)
            for vg in grouped["videos"]:
                folded_counts[vg["video"].casefold()] += 1
            for vg in grouped["videos"]:
                folded = vg["video"].casefold()
                # 同目录仅大小写不同的视频各自成一条，保留各自原始文件名作 stem，绝不互相覆盖或当成删除
                key = (d, vg["video"] if folded_counts[folded] > 1 else folded)
                for idx, seg in enumerate(vg["segments"]):
                    out[name_to_rel[seg]] = (key, "primary" if idx == 0 else "segment")
                for comp in (*vg["proxies"], *vg["thumbs"], *vg["sidecars"]):
                    out[name_to_rel[comp]] = (key, "companion")
    return out


def pick_files(files: list[dict]) -> tuple[int, int]:
    """为一张照片挑选读拍摄参数的文件（RAW 优先）和取预览的文件（相机 JPEG 优先）；视频两者都选主分段。"""
    if any(f["kind"] == "video" for f in files):
        main = min((f for f in files if f["kind"] == "video"), key=lambda f: (f["role"] != "primary", f["rel_path"]))["id"]
        return main, main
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
    c.executemany("UPDATE photos SET like_of=NULL, like_kind=NULL WHERE like_of=?", ids)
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
        if BATCH_DIR.fullmatch(part):
            continue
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
        "SELECT id, rel_path, size, mtime, kind, content_id FROM files WHERE folder_id=?", (fid,))}
    prev_state = store.conn.execute("SELECT files FROM folder_state WHERE folder_id=?", (fid,)).fetchone()
    is_initial = not known and (prev_state is None or prev_state["files"] is None)
    unchanged = {"added": 0, "changed": 0, "removed": 0, "files": len(known)}
    if not root.is_dir():
        with store.tx() as c:
            _set_state(c, fid, "offline", "找不到这个文件夹，可能是磁盘没有连接", None)
        return dict(unchanged, status="offline")

    walked, unreadable = walk(root, folder["exclude"])
    grouped = group_files([rel for rel, _, _ in walked], sizes={rel: sz for rel, sz, _ in walked})
    ffmpeg_ok = has_ffmpeg(store.cfg)
    skipped_videos = 0
    if ffmpeg_ok:
        found = [(rel, sz, mt) for rel, sz, mt in walked if rel in grouped]
    else:
        # 找不到 ffmpeg 时：不收新视频，但已收录的视频保留在 present 里，绝不当成删除
        video_groups: dict[tuple[str, str], list[tuple[str, int, float]]] = defaultdict(list)
        found = []
        for entry in walked:
            rel = entry[0]
            if rel not in grouped:
                continue
            if split_name(rel)[3] in VIDEO_KINDS:
                video_groups[grouped[rel][0]].append(entry)
            else:
                found.append(entry)
        for entries in video_groups.values():
            if any(rel in known for rel, _, _ in entries):
                found.extend(e for e in entries if e[0] in known)
            else:
                skipped_videos += 1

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
        added_rows = []
        for rel, size, mtime in found:
            row = known.get(rel)
            if row is None:
                d, name, _, ext = split_name(rel)
                kind = KINDS[ext]
                file_id = c.execute("INSERT INTO files(folder_id, rel_path, dir, name, ext, kind, size, mtime) VALUES(?,?,?,?,?,?,?,?)",
                                    (fid, rel, d, name, ext, kind, size, mtime)).lastrowid
                added_rows.append((file_id, rel, kind))
                added += 1
            elif row["size"] != size or abs(row["mtime"] - mtime) > 0.001:
                c.execute("UPDATE files SET size=?, mtime=?, content_id=NULL WHERE id=?", (size, mtime, row["id"]))
                changed += 1
        if added_rows or lost:
            scan_report.record_scan(c, fid, initial=is_initial, added_rows=added_rows, lost_rows=lost, exclude=folder["exclude"])
        forget_files(c, [r["id"] for r in lost])
        if added or changed or lost:
            _regroup(c, fid)
        if suspicious:
            message = f"上次有 {len(known)} 个文件，这次只找到 {len(found)} 个，请确认是否真的删除了"
        elif skipped_videos:
            message = f"有 {skipped_videos} 个视频没有收录，因为没有找到 ffmpeg"
        else:
            message = None
        _set_state(c, fid, "suspicious" if suspicious else "online", message, len(found))
    return {"status": "suspicious" if suspicious else "online", "files": len(found), "added": added,
            "changed": changed, "removed": len(lost), "skipped_videos": skipped_videos}


def _regroup(c, fid: int) -> None:
    files = [dict(r) for r in c.execute("SELECT id, rel_path, kind, ext, size, mtime, photo_id, role FROM files WHERE folder_id=?", (fid,))]
    groups = group_files([f["rel_path"] for f in files], sizes={f["rel_path"]: f["size"] for f in files})
    members: dict[tuple[str, str], list[dict]] = defaultdict(list)
    orphans = []
    for f in files:
        if f["rel_path"] not in groups:
            orphans.append(f["id"])
            continue
        key, f["new_role"] = groups[f["rel_path"]]
        members[key].append(f)
    if orphans:
        forget_files(c, orphans)
    existing = {(r["dir"], r["stem"]): r for r in c.execute(
        "SELECT id, dir, stem, meta_file_id, preview_file_id, formats, is_video FROM photos WHERE folder_id=?", (fid,))}
    drop_photos(c, [r["id"] for key, r in existing.items() if key not in members])
    seen_at, moved = now(), []
    for key, group in members.items():
        is_video = int(any(f["kind"] == "video" for f in group))
        for f in group:
            f["old_role"] = f["role"]
            f["role"] = f["new_role"]
        meta_id, preview_id = pick_files(group)
        formats = ",".join(sorted({f["ext"] for f in group if not is_video or f["kind"] == "video"}))
        row = existing.get(key)
        if row is None:
            by_id = {f["id"]: f for f in group}
            pid = c.execute(
                """INSERT INTO photos(folder_id, dir, stem, meta_file_id, preview_file_id, formats, has_raw, is_video, added_at,
                   taken_at, taken_src) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (fid, *key, meta_id, preview_id, formats, int(any(f["kind"] == "raw" for f in group)), is_video, seen_at,
                 *first_guess(key[0], by_id[meta_id]["mtime"]))).lastrowid
        else:
            pid = row["id"]
            if (row["meta_file_id"], row["preview_file_id"], row["formats"], row["is_video"]) != (meta_id, preview_id, formats, is_video):
                c.execute("UPDATE photos SET meta_file_id=?, preview_file_id=?, formats=?, has_raw=?, is_video=? WHERE id=?",
                          (meta_id, preview_id, formats, int(any(f["kind"] == "raw" for f in group)), is_video, pid))
        moved += [(pid, f["role"], f["id"]) for f in group if f["photo_id"] != pid or f.get("old_role") != f["role"]]
    c.executemany("UPDATE files SET photo_id=?, role=? WHERE id=?", moved)
    # 删掉了 JPEG 只留 RAW 之类的情况：改用的预览来源早已有指纹，直接换过去
    c.execute("""UPDATE photos SET content_id=f.content_id FROM files f WHERE f.id=photos.preview_file_id
                 AND photos.folder_id=? AND f.content_id IS NOT NULL AND photos.content_id IS NOT f.content_id""", (fid,))
