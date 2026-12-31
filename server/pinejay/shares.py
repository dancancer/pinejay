"""相册分享链接：创建、查询、收回、校验与只读视图。"""
import json
import mimetypes
import os
import secrets
import stat
from datetime import datetime, timedelta

from .errors import ApiError
from .store import now

MAX_EXPIRE_DAYS = 3650
EXPIRED_MSG = "这个链接已经失效，请向分享的人再要一个"


def _expired(expires_at: str | None) -> bool:
    return bool(expires_at) and datetime.fromisoformat(expires_at) <= datetime.now().astimezone()


def _item(r) -> dict:
    allow_dl = bool(r["allow_download"])
    return {
        "id": r["id"],
        "token": r["token"],
        "url": f"/s/{r['token']}",
        "album_id": r["album_id"],
        "album_title": r["album_title"],
        "allow_download": allow_dl,
        "allow_video": bool(r["allow_video"]) or allow_dl,
        "created_at": r["created_at"],
        "expires_at": r["expires_at"],
    }


def has_videos(conn, album_id: int) -> bool:
    """判断这本相册里当前是否包含视频，决定分享窗口要不要显示“可以播放视频”选项。"""
    from . import search, tuck

    if conn.execute("SELECT 1 FROM u.albums WHERE id=?", (album_id,)).fetchone() is None:
        return False
    f = search._opened(conn, {"album_id": album_id})
    where, args = search.build_where(f, tuck_enabled=tuck.enabled(conn))
    return conn.execute(
        f"SELECT 1 FROM {search._source(where)} WHERE ({where}) AND p.is_video=1 LIMIT 1",
        args,
    ).fetchone() is not None


def hidden_count(conn, album_id: int) -> int:
    """统计这本相册里当前有多少张属于“不给家人看”文件夹的照片。"""
    from . import search, tuck

    hidden = [r[0] for r in conn.execute("SELECT id FROM u.folders WHERE removed_at IS NULL AND family_hidden=1")]
    if not hidden:
        return 0
    if conn.execute("SELECT 1 FROM u.albums WHERE id=?", (album_id,)).fetchone() is None:
        return 0
    f = search._opened(conn, {"album_id": album_id})
    where, args = search.build_where(f, tuck_enabled=tuck.enabled(conn))
    marks = ",".join("?" * len(hidden))
    return conn.execute(
        f"SELECT COUNT(*) FROM {search._source(where)} WHERE ({where}) AND p.folder_id IN ({marks})",
        [*args, *hidden],
    ).fetchone()[0]


def create(store, album_id: int, expires_days: int | None = 7, allow_download: bool = False, allow_video: bool = False) -> dict:
    if expires_days is not None and (type(expires_days) is not int or not 1 <= expires_days <= MAX_EXPIRE_DAYS):
        raise ApiError("invalid_request", f"有效期应为 1~{MAX_EXPIRE_DAYS} 天或不限", details={"field": "expires_days"})
    if type(allow_download) is not bool:
        raise ApiError("invalid_request", "allow_download 应为 true 或 false", details={"field": "allow_download"})
    if type(allow_video) is not bool:
        raise ApiError("invalid_request", "allow_video 应为 true 或 false", details={"field": "allow_video"})
    effective_video = allow_video or allow_download
    with store.tx() as c:
        album = c.execute("SELECT id, title FROM u.albums WHERE id=?", (album_id,)).fetchone()
        if album is None:
            raise ApiError("not_found", "没有这个相册", 404)
        token = secrets.token_urlsafe(32)  # 256 位随机数
        t = datetime.now().astimezone()
        created = t.isoformat(timespec="seconds")
        expires = None if expires_days is None else (t + timedelta(days=expires_days)).isoformat(timespec="seconds")
        sid = c.execute(
            "INSERT INTO u.shares(token, album_id, allow_download, allow_video, created_at, expires_at) VALUES(?,?,?,?,?,?)",
            (token, album_id, int(allow_download), int(effective_video), created, expires),
        ).lastrowid
        row = c.execute(
            "SELECT s.*, a.title AS album_title FROM u.shares s JOIN u.albums a ON a.id=s.album_id WHERE s.id=?",
            (sid,),
        ).fetchone()
    return {**_item(row), "hidden_photos": hidden_count(store.conn, album_id)}


def listing(conn, album_id: int | None = None) -> list[dict]:
    """返回所有尚未过期的分享链接，新的在前。"""
    where, args = ("WHERE s.album_id=?", (album_id,)) if album_id is not None else ("", ())
    rows = conn.execute(
        f"SELECT s.*, a.title AS album_title FROM u.shares s JOIN u.albums a ON a.id=s.album_id {where} ORDER BY s.id DESC",
        args,
    ).fetchall()
    return [_item(r) for r in rows if not _expired(r["expires_at"])]


def revoke(store, share_id: int) -> None:
    with store.tx() as c:
        if c.execute("DELETE FROM u.shares WHERE id=?", (share_id,)).rowcount == 0:
            raise ApiError("not_found", "没有这个分享链接", 404)


def resolve(conn, token: str):
    """校验分享链接是否有效；过期、收回、乱写的链接全部返回同一个 404。"""
    if not token or len(token) > 128:
        raise ApiError("not_found", EXPIRED_MSG, 404)
    row = conn.execute(
        """SELECT s.id, s.token, s.album_id, s.allow_download, s.allow_video, s.expires_at,
                  a.title AS album_title, a.filters AS album_filters
           FROM u.shares s JOIN u.albums a ON a.id=s.album_id WHERE s.token=?""",
        (token,),
    ).fetchone()
    if row is None or _expired(row["expires_at"]):
        raise ApiError("not_found", EXPIRED_MSG, 404)
    return row


def photo_in_album(conn, share, photo_id: int) -> bool:
    """实时核对照片此刻是否仍在这本相册里（自动相册按当前条件现算）。"""
    from . import search, tuck

    if share["album_filters"]:
        where, args = search.build_where({"inside": json.loads(share["album_filters"])}, tuck_enabled=tuck.enabled(conn))
        row = conn.execute(
            f"SELECT 1 FROM {search._source(where)} WHERE p.id=? AND ({where}) LIMIT 1",
            [photo_id, *args],
        ).fetchone()
        return row is not None
    row = conn.execute(
        "SELECT 1 FROM u.album_items i JOIN u.links l ON l.mark_id=i.mark_id WHERE i.album_id=? AND l.photo_id=? LIMIT 1",
        (share["album_id"], photo_id),
    ).fetchone()
    return row is not None


def _downloadable_file(is_video: bool, kind: str) -> bool:
    """下载列表和实际下载接口共用的文件类型白名单：附属文件（.SRT/.XML/.XMP 等）一律不可下载。"""
    return kind == "video" if is_video else kind not in ("sidecar", "thumb", "proxy")


def _shared_video(conn, token: str, video_ids: list[int], *, allow_video: bool, allow_download: bool) -> dict[int, dict]:
    """只给播放要用的时长与分段地址；未开放视频时不返回播放地址；source=original 仅在允许下载时提供。"""
    from . import search

    raw = search._video_infos(conn, video_ids)
    out: dict[int, dict] = {}
    for pid, info in raw.items():
        if not allow_video:
            out[pid] = {
                "status": info["status"],
                "duration": info["duration"],
                "playable": False,
                "blocked": True,
                "parts": [],
                "original": None,
            }
            continue
        parts = [{"url": f"/api/v1/shared/{token}/photos/{pid}/video?part={i}", "duration": p["duration"]}
                 for i, p in enumerate(info["parts"])]
        orig = None
        if allow_download and info["original"]:
            orig = {
                "size": info["original"]["size"],
                "parts": [{"url": f"/api/v1/shared/{token}/photos/{pid}/video?part={i}&source=original", "duration": p["duration"]}
                          for i, p in enumerate(info["original"]["parts"])],
            }
        out[pid] = {
            "status": info["status"],
            "duration": info["duration"],
            "playable": info["playable"],
            "parts": parts,
            "original": orig,
        }
    return out


def _render_file_ready(store, ren) -> bool:
    if ren is None or not ren["full"]:
        return False
    path = store.cfg.render_path(ren["fingerprint"], ren["digest"])
    try:
        st = os.stat(path)
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and st.st_size == ren["size"]


def _shared_downloads(store, token: str, photo_ids: list[int], video_ids: set[int], renders: dict[int, object]) -> tuple[dict[int, list[dict]], set[int]]:
    """开启“允许下载原图”时优先提供修好的全尺寸 JPEG，没有再回退原图；不返回路径和文件名。"""
    if not photo_ids:
        return {}, set()
    out: dict[int, list[dict]] = {}
    ready_renders: set[int] = set()
    fallback_ids: list[int] = []
    for pid in photo_ids:
        ren = None if pid in video_ids else renders.get(pid)
        if _render_file_ready(store, ren):
            ready_renders.add(pid)
            out[pid] = [{
                "id": ren["file_id"],
                "kind": "edited",
                "ext": "jpg",
                "size": ren["size"],
                "url": f"/api/v1/shared/{token}/files/{ren['file_id']}",
            }]
        else:
            fallback_ids.append(pid)
    if fallback_ids:
        marks = ",".join("?" * len(fallback_ids))
        rows = store.conn.execute(
            f"""SELECT f.id, f.photo_id, f.kind, f.ext, f.role, f.size, f.rel_path FROM files f
                WHERE f.photo_id IN ({marks})
                ORDER BY f.photo_id, f.role='derivative',
                         CASE f.kind WHEN 'video' THEN 0 WHEN 'raw' THEN 1 WHEN 'proxy' THEN 3 WHEN 'thumb' THEN 4 WHEN 'sidecar' THEN 5 ELSE 2 END,
                         f.role<>'primary', f.id""",
            fallback_ids,
        ).fetchall()
        for r in rows:
            pid = r["photo_id"]
            if not _downloadable_file(pid in video_ids, r["kind"]):
                continue
            out.setdefault(pid, []).append({
                "id": r["id"],
                "kind": r["kind"],
                "ext": r["ext"],
                "size": r["size"],
                "url": f"/api/v1/shared/{token}/files/{r['id']}",
            })
    return out, ready_renders


def summary(conn, token: str) -> dict:
    from . import search

    share = resolve(conn, token)
    total = search.count(conn, {"album_id": share["album_id"]})
    allow_dl = bool(share["allow_download"])
    return {
        "title": share["album_title"],
        "photos": total,
        "allow_download": allow_dl,
        "allow_video": bool(share["allow_video"]) or allow_dl,
    }


def page(store, token: str, cursor: str | None, limit: int) -> dict:
    """只返回分享页显示需要的极简字段：编号、宽高、日期、是否视频、平均色、图片地址。"""
    from . import search, tuck

    conn = store.conn
    share = resolve(conn, token)
    if not 1 <= limit <= search.MAX_LIMIT:
        raise search.bad("limit", f"应在 1~{search.MAX_LIMIT} 之间")
    sort = "newest" if share["album_filters"] else "album"
    f = search._opened(conn, {"album_id": share["album_id"]})
    keys, direction = search.SORTS[sort]
    where, args = search.build_where(f, tuck_enabled=tuck.enabled(conn))
    source, first = search._source(where, keys), []
    if sort == "album":
        source += """ JOIN (SELECT l.photo_id, MIN(i.position) AS position FROM u.album_items i
                      JOIN u.links l ON l.mark_id=i.mark_id WHERE i.album_id=? GROUP BY 1) a ON a.photo_id=p.id"""
        first = [share["album_id"]]
    after = []
    if cursor:
        after = search._decode(cursor, sort, len(keys))
        where += f" AND ({', '.join(keys)}) {'<' if direction == 'DESC' else '>'} ({','.join('?' * len(keys))})"
    order = ", ".join(f"{k} {direction}" for k in keys)
    rows = conn.execute(
        f"SELECT {', '.join(keys)} FROM {source} WHERE {where} ORDER BY {order} LIMIT ?",
        [*first, *args, *after, limit + 1],
    ).fetchall()
    more, rows = len(rows) > limit, rows[:limit]
    ids = [r[-1] for r in rows]
    photos: list[dict] = []
    if ids:
        marks = ",".join("?" * len(ids))
        detail_rows = {
            r["id"]: r for r in conn.execute(
                f"""SELECT p.id, p.is_video, p.taken_at, c.fingerprint, c.preview_edge, c.color,
                           rc.fingerprint AS raw_fp, {search.ENGINE}, a.width AS aw, a.height AS ah, a.color AS acolor,
                           {search.SHOW_ADJUSTED} AS adjusted, {search.AVAILABLE} AS available,
                           COALESCE(c.width, CASE WHEN m.orientation>=5 THEN m.height ELSE m.width END) AS w,
                           COALESCE(c.height, CASE WHEN m.orientation>=5 THEN m.width ELSE m.height END) AS h
                    FROM photos p LEFT JOIN meta m ON m.photo_id=p.id LEFT JOIN contents c ON c.id=p.content_id{search.ADJUSTED}
                    WHERE p.id IN ({marks})""",
                ids,
            )
        }
        vids = [i for i in ids if i in detail_rows and detail_rows[i]["is_video"]]
        allow_dl = bool(share["allow_download"])
        allow_vid = bool(share["allow_video"]) or allow_dl
        vinfos = _shared_video(conn, token, vids, allow_video=allow_vid, allow_download=allow_dl)
        renders = search._photo_renders(conn, [i for i in ids if i in detail_rows and not detail_rows[i]["is_video"]])
        downloads, ready_renders = _shared_downloads(store, token, ids, set(vids), renders) if allow_dl else ({}, set())
        for i in ids:
            r = detail_rows.get(i)
            if r is None:
                continue
            ren = None if r["is_video"] else renders.get(i)
            if ren is not None:
                rv = search.render_version(ren["fingerprint"], ren["version"], ren["full"], ren["digest"])
                url = lambda size: f"/api/v1/shared/{token}/photos/{i}/{size}?v={rv}"
                w, h, color = ren["width"], ren["height"], ren["color"] or r["color"]
            else:
                full = r["preview_edge"] is not None
                has_small = full or r["color"] is not None
                adjusted = has_small and bool(r["adjusted"])
                ver = search.version(r["raw_fp"], r["engine"]) if adjusted else (search.version(r["fingerprint"]) if r["fingerprint"] else "")
                url = lambda size: f"/api/v1/shared/{token}/photos/{i}/{size}?v={ver}" if (full if size == "preview" else has_small) else None
                w, h = (r["aw"], r["ah"]) if adjusted else (r["w"], r["h"])
                color = r["acolor"] if adjusted else r["color"]
            entry = {
                "id": i,
                "width": w,
                "height": h,
                "date": r["taken_at"][:10],
                "is_video": bool(r["is_video"]),
                "color": color,
                "small_url": url("small"),
                "thumb_url": url("thumb"),
                "preview_url": url("preview"),
            }
            if r["is_video"]:
                entry["video"] = vinfos.get(i)
            if share["allow_download"]:
                entry["available"] = True if i in ready_renders else bool(r["available"])
                entry["downloads"] = downloads.get(i, [])
            photos.append(entry)
    out = {"photos": photos, "next_cursor": search._encode([sort, *rows[-1]]) if more else None}
    if not cursor:
        out["total"] = search.count(conn, f) if more else len(rows)
    return out


def download_file(store, token: str, file_id: int):
    """校验分享链接允许下载、文件所属照片仍在相册内；有修好的全尺寸图优先发修好的图，否则发原图。"""
    from . import edits, search

    conn = store.conn
    share = resolve(conn, token)
    if not share["allow_download"]:
        raise ApiError("forbidden", "这个分享没有开启下载原图", 403)
    row = conn.execute(
        "SELECT f.photo_id, f.kind, f.ext, p.is_video FROM files f JOIN photos p ON p.id=f.photo_id WHERE f.id=?",
        (file_id,),
    ).fetchone()
    if row is None or not photo_in_album(conn, share, row["photo_id"]) or not _downloadable_file(bool(row["is_video"]), row["kind"]):
        raise ApiError("not_found", EXPIRED_MSG, 404)
    if not row["is_video"]:
        ren = search._photo_renders(conn, [row["photo_id"]]).get(row["photo_id"])
        if ren is not None and ren["full"]:
            try:
                path, name, st, etag = edits.render_file(store, ren["file_id"])
                return search.OriginalFile(path, name, st, etag), f"photo-{row['photo_id']}.jpg", "image/jpeg"
            except ApiError as exc:
                if exc.code != "not_ready":
                    raise
    found = search.original_file(conn, file_id)
    ext = (row["ext"] or "").strip(".")
    prefix = "video" if row["kind"] == "video" else "photo"
    safe_name = f"{prefix}-{row['photo_id']}.{ext}" if ext else f"{prefix}-{row['photo_id']}"
    media_type = mimetypes.guess_type(found.name)[0] or "application/octet-stream"
    return found, safe_name, media_type
