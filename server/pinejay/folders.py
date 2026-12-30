"""照片文件夹的添加、修改和移除。这里只记路径，从不改动文件夹里的任何东西。"""
import json
import os
import stat
from pathlib import Path, PureWindowsPath

from .access import OWNER, Access
from .errors import ApiError
from .store import now

CHECK_SAMPLE = 50
CHECK_MISSING = 5


def rows(conn, include_removed: bool = False) -> list[dict]:
    where = "" if include_removed else "WHERE f.removed_at IS NULL"
    return [dict(r, exclude=json.loads(r["exclude"])) for r in conn.execute(f"SELECT f.* FROM u.folders f {where} ORDER BY f.id")]


def paths(conn) -> dict[int, Path]:
    return {f["id"]: Path(f["path"]) for f in rows(conn)}


def listing(conn, access: Access = OWNER) -> list[dict]:
    from . import search

    stats = {r[0]: (r[1], r[2], bool(r[3])) for r in conn.execute("SELECT folder_id, COUNT(*), MAX(id), MAX(is_video) FROM photos GROUP BY 1")}
    visible = [f for f in rows(conn) if access.can_see_folder(f["id"])]
    thumbs = search.thumb_urls(conn, [stats[f["id"]][1] for f in visible if f["id"] in stats and stats[f["id"]][1]])
    states = {r["folder_id"]: r for r in conn.execute("SELECT * FROM folder_state")}
    out = []
    for f in visible:
        s = states.get(f["id"])
        count, cover, has_videos = stats.get(f["id"], (0, None, False))
        item = {
            "id": f["id"], "name": f["name"], "photos": count, "has_videos": has_videos,
            "cover_photo_id": cover, "cover_thumb_url": thumbs.get(cover) if cover else None,
            "status": s["status"] if s else "pending",
        }
        if access.is_owner:
            item.update(
                path=f["path"], exclude=f["exclude"], family_hidden=bool(f["family_hidden"]),
                added_at=f["added_at"], message=s["message"] if s else None,
                scanned_at=s["scanned_at"] if s else None,
            )
        out.append(item)
    return out


def _check(store, raw: str, own_id: int | None = None) -> Path:
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
        raise ApiError("invalid_request", "缺少文件夹路径")
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise ApiError("invalid_request", "文件夹路径要写完整路径")
    path = path.resolve()
    if not path.is_dir():
        raise ApiError("folder_not_found", "找不到这个文件夹", details={"path": str(path)})
    data = store.cfg.data_dir
    # 数据目录放在照片文件夹里，就等于往原片目录写东西；反过来则会把预览图当成照片
    if data == path or path in data.parents or data in path.parents:
        raise ApiError("folder_contains_data", "这个文件夹里有 RawLab Photos 自己的数据，不能作为照片文件夹",
                       details={"data_dir": str(data)})
    for f in rows(store.conn):
        other = Path(f["path"])
        if f["id"] != own_id and (other == path or other in path.parents or path in other.parents):
            label = f["name"] or f["path"]
            raise ApiError("folder_overlaps", f"这个位置和已添加的“{label}”重叠，请选别的文件夹", 409,
                           {"folder_id": f["id"], "path": f["path"], "name": f["name"]})
    return path


def _excludes(value) -> str:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ApiError("invalid_request", "exclude 应为相对路径的列表")
    out = []
    for v in value:
        if "\x00" in v:
            raise ApiError("invalid_request", "exclude 只能写文件夹里面的相对路径")
        norm = v.replace("\\", "/")
        if norm.startswith("/") or PureWindowsPath(v).drive:
            raise ApiError("invalid_request", "exclude 只能写文件夹里面的相对路径")
        parts = [p for p in norm.split("/") if p]
        if ".." in parts or "." in parts:
            raise ApiError("invalid_request", "exclude 只能写文件夹里面的相对路径")
        if parts:
            out.append("/".join(parts))
    return json.dumps(sorted(set(out)), ensure_ascii=False)


def add(store, raw_path: str, name: str | None = None, exclude=()) -> int:
    path = _check(store, raw_path)
    title = (name or "").strip() or path.name or str(path)
    excluded = _excludes(list(exclude or []))
    with store.tx() as c:
        c.execute("""INSERT INTO u.folders(path, name, exclude, added_at) VALUES(?,?,?,?)
                     ON CONFLICT(path) DO UPDATE SET name=excluded.name, exclude=excluded.exclude, removed_at=NULL""",
                  (str(path), title, excluded, now()))
        return c.execute("SELECT id FROM u.folders WHERE path=?", (str(path),)).fetchone()[0]


def update(store, folder_id: int, changes: dict) -> None:
    if folder_id not in paths(store.conn):
        raise ApiError("not_found", "没有这个照片文件夹", 404)
    fields = {}
    if "path" in changes:
        # 换了盘符或挂载位置时只改路径，编号不变，星标和相册不受影响
        fields["path"] = str(_check(store, changes["path"], own_id=folder_id))
    if "name" in changes:
        if not isinstance(changes["name"], str) or not changes["name"].strip():
            raise ApiError("invalid_request", "名称不能为空")
        fields["name"] = changes["name"].strip()
    if "exclude" in changes:
        fields["exclude"] = _excludes(changes["exclude"])
    if "family_hidden" in changes:
        if type(changes["family_hidden"]) is not bool:
            raise ApiError("invalid_request", "family_hidden 应为 true 或 false", details={"field": "family_hidden"})
        fields["family_hidden"] = int(changes["family_hidden"])
    if unknown := set(changes) - {"path", "name", "exclude", "family_hidden"}:
        raise ApiError("invalid_request", f"不支持修改 {sorted(unknown)[0]}")
    with store.tx() as c:
        if "path" in fields:
            # 以前移除过的文件夹还占着这个路径，让出来
            c.execute("UPDATE u.folders SET path=path||'#'||id WHERE path=? AND removed_at IS NOT NULL", (fields["path"],))
        for key, value in fields.items():
            c.execute(f"UPDATE u.folders SET {key}=? WHERE id=?", (value, folder_id))


def remove(store, folder_id: int) -> None:
    """从 RawLab Photos 里移除，不碰磁盘上的照片。星标和相册留在 user.db，重新添加后接回。"""
    from . import copies, scan, scan_report, similar, tuck, userdata
    if folder_id not in paths(store.conn):
        raise ApiError("not_found", "没有这个照片文件夹", 404)
    with store.derive_lock:
        with store.tx() as c:
            c.execute("UPDATE u.folders SET removed_at=? WHERE id=?", (now(), folder_id))
            scan_report.drop_folder(c, folder_id)
            scan.forget_files(c, [r[0] for r in c.execute("SELECT id FROM files WHERE folder_id=?", (folder_id,))])
            scan.drop_photos(c, [r[0] for r in c.execute("SELECT id FROM photos WHERE folder_id=?", (folder_id,))])
            c.execute("DELETE FROM folder_state WHERE folder_id=?", (folder_id,))
        userdata.relink(store, refresh_tuck=False)
        copies.refresh(store, refresh_tuck=False)
        tuck.refresh(store, refresh_similar=False)
        similar.refresh(store)


def _match_file(root: Path, rel: str, expected_size: int) -> bool:
    """逐级检查路径：与 scan.walk 一致，不跟随任何软链接，也不越出 root。"""
    parts = [p for p in rel.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        return False
    cur = root
    try:
        for part in parts[:-1]:
            cur = cur / part
            if not stat.S_ISDIR(cur.lstat().st_mode):
                return False
        st = (cur / parts[-1]).lstat()
        return stat.S_ISREG(st.st_mode) and st.st_size == expected_size
    except OSError:
        return False


def check_path(store, folder_id: int, raw_path: str) -> dict:
    """换位置前抽样核对新目录里有没有原来的文件，不改任何数据。"""
    if folder_id not in paths(store.conn):
        raise ApiError("not_found", "没有这个照片文件夹", 404)
    root = _check(store, raw_path, own_id=folder_id)
    known = store.conn.execute("SELECT rel_path, size FROM files WHERE folder_id=? ORDER BY rel_path", (folder_id,)).fetchall()
    n = len(known)
    # 均匀抽样，覆盖头尾和各个子目录
    sample = known if n <= CHECK_SAMPLE else [known[i * (n - 1) // (CHECK_SAMPLE - 1)] for i in range(CHECK_SAMPLE)]
    found, missing = 0, []
    for row in sample:
        rel = row["rel_path"]
        if _match_file(root, rel, row["size"]):
            found += 1
        elif len(missing) < CHECK_MISSING:
            missing.append(rel)
    return {"checked": len(sample), "found": found, "missing": missing}


def add_exclude(store, folder_id: int, raw_path: str) -> None:
    """把选中的真实路径（含软链接或映射网络盘）解析后加入该文件夹的 exclude。"""
    folder = next((f for f in rows(store.conn) if f["id"] == folder_id), None)
    if folder is None:
        raise ApiError("not_found", "没有这个照片文件夹", 404)
    if not isinstance(raw_path, str) or not raw_path.strip() or "\x00" in raw_path:
        raise ApiError("invalid_request", "缺少文件夹路径")
    raw = Path(raw_path).expanduser()
    if not raw.is_absolute():
        raise ApiError("invalid_request", "文件夹路径要写完整路径")
    root = Path(folder["path"]).resolve()
    target = raw.resolve()
    if not target.is_dir():
        raise ApiError("folder_not_found", "找不到这个文件夹", details={"path": str(target)})
    if target == root or not target.is_relative_to(root):
        raise ApiError("invalid_request", "只能排除这个照片文件夹里面的子文件夹")
    rel = target.relative_to(root).as_posix()
    update(store, folder_id, {"exclude": [*folder["exclude"], rel]})


def browse(store, raw: str | None, parent: bool = False) -> dict:
    """列出服务端某个目录下的子目录，供 NAS 版在网页上选照片文件夹。只给目录名，不列文件。"""
    if raw is not None and (not isinstance(raw, str) or "\x00" in raw):
        raise ApiError("invalid_request", "路径不对")
    path = Path(raw).expanduser() if raw else Path.home()
    if not path.is_absolute():
        raise ApiError("invalid_request", "路径要写完整路径")
    if parent:
        # 选新位置时从旧位置最近一个还存在的上级目录开始
        path = path.parent
        while not path.is_dir() and path.parent != path:
            path = path.parent
    path = path.resolve()
    while True:
        try:
            with os.scandir(path) as it:
                names = sorted((e.name for e in it if not e.name.startswith((".", "@", "#")) and e.is_dir()), key=str.casefold)
            break
        except OSError as exc:
            if parent and path.parent != path:
                path = path.parent
                continue
            raise ApiError("folder_not_found", "打不开这个文件夹", details={"path": str(path)}) from exc
    return {"path": str(path), "parent": str(path.parent) if path.parent != path else None,
            "folders": [{"name": n, "path": str(path / n)} for n in names]}


def children(conn, folder_id: int, raw_dir: str = "", media: str | None = None, access: Access = OWNER) -> dict:
    """按层级列出某个照片文件夹某一层的直接子文件夹、各含照片数和封面；不查磁盘，离线时照常可用。"""
    from . import search

    if media not in (None, "", "photo", "video"):
        raise search.bad("media", "应为 photo 或 video")
    parent = search.norm_dir(raw_dir or "")
    media_sql = " AND is_video=0" if media == "photo" else " AND is_video=1" if media == "video" else ""
    row = conn.execute(
        """SELECT f.id, f.exclude, fs.status FROM u.folders f
           LEFT JOIN folder_state fs ON fs.folder_id=f.id
           WHERE f.id=? AND f.removed_at IS NULL""", (folder_id,)).fetchone()
    if row is None or not access.can_see_folder(folder_id):
        raise ApiError("not_found", "没有这个照片文件夹", 404)
    excluded = json.loads(row["exclude"])
    if parent:
        # 分两支走 (folder_id, dir, stem) 覆盖索引，避免扫过同前缀兄弟目录（如 2024-01）
        prefix = parent + "/"
        sql = f"""SELECT dir, COUNT(*), MAX(id), MAX(is_video) FROM photos WHERE folder_id=? AND dir=?{media_sql} GROUP BY dir
                 UNION ALL
                 SELECT dir, COUNT(*), MAX(id), MAX(is_video) FROM photos WHERE folder_id=? AND dir>=? AND dir<?{media_sql} GROUP BY dir"""
        grouped = conn.execute(sql, (folder_id, parent, folder_id, prefix, parent + "0")).fetchall()
    else:
        prefix = ""
        grouped = conn.execute(f"SELECT dir, COUNT(*), MAX(id), MAX(is_video) FROM photos WHERE folder_id=?{media_sql} GROUP BY dir", (folder_id,)).fetchall()

    direct_photos = total_photos = 0
    has_videos = False
    # name -> [total, direct, has_children, cover_photo_id, has_videos]
    subs: dict[str, list] = {}
    plen = len(prefix)
    for d, cnt, max_id, row_has_video in grouped:
        if excluded and any(d == ex or d.startswith(ex + "/") for ex in excluded):
            continue
        row_vid = bool(row_has_video)
        total_photos += cnt
        has_videos = has_videos or row_vid
        if d == parent:
            direct_photos += cnt
            continue
        rest = d[plen:]
        slash = rest.find("/")
        if slash < 0:
            name, deeper = rest, False
        else:
            name, deeper = rest[:slash], True
        entry = subs.get(name)
        if entry is None:
            subs[name] = [cnt, 0 if deeper else cnt, deeper, max_id, row_vid]
        else:
            entry[0] += cnt
            if deeper:
                entry[2] = True
            else:
                entry[1] += cnt
            if max_id > entry[3]:
                entry[3] = max_id
            if row_vid:
                entry[4] = True

    # GROUP BY dir 已按二进制有序输出，Python 稳定排序按不区分大小写排即可保留确定顺序且更快
    names = sorted(subs, key=str.casefold)
    thumbs = search.thumb_urls(conn, [subs[n][3] for n in names])
    items = []
    for name in names:
        total, direct, has_children, cover_id, sub_has_videos = subs[name]
        items.append({
            "name": name,
            "dir": prefix + name,
            "photos": total,
            "direct_photos": direct,
            "has_children": has_children,
            "has_videos": sub_has_videos,
            "cover_photo_id": cover_id,
            "cover_thumb_url": thumbs.get(cover_id),
        })
    return {
        "folder_id": folder_id,
        "dir": parent,
        "status": row["status"] or "pending",
        "photos": total_photos,
        "direct_photos": direct_photos,
        "has_videos": has_videos,
        "children": items,
    }
