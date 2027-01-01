"""内容完全相同的照片只显示一份。

老照片常被整夹复制过好几遍，时间线上会连着出现几张一样的。这里只看内容指纹：一张照片的所有文件在另一张里都有，
它就是多余的那份。只记在 library.db 里，不碰任何文件；看文件夹时照样全部列出，用户动过的（星标、相册、改过信息）也照常显示。
"""
from collections import defaultdict

from . import edits
from .errors import ApiError

# 用户真的动过（星标、相册、改时间/地点/说明、保留原图）；只含 tucked 的标记不算，不能击穿副本去重和连拍折叠
MARKED = """EXISTS (SELECT 1 FROM u.links cl JOIN u.marks cm ON cm.id=cl.mark_id WHERE cl.photo_id=p.id AND (
  cm.starred_at IS NOT NULL OR cm.taken_at IS NOT NULL OR cm.place IS NOT NULL
  OR cm.description IS NOT NULL OR cm.keep_original IS NOT NULL
  OR EXISTS (SELECT 1 FROM u.album_items ai WHERE ai.mark_id=cm.id)))"""

# 平时显示哪些：不是多余的那份、也没被归到别的照片下面（见 similar），或者用户动过它（含手动修过的非多余副本）
SHOWN = f"(p.copy_of IS NULL AND (p.like_of IS NULL OR p.id IN ({edits.EDITED_PHOTO_IDS_SQL})) OR {MARKED})"

SHARED = """SELECT f.photo_id, f.content_id FROM files f WHERE f.photo_id IN (
  SELECT photo_id FROM files WHERE content_id IN (SELECT content_id FROM files GROUP BY content_id HAVING COUNT(DISTINCT photo_id)>1))"""


def refresh(store, *, refresh_tuck: bool = True) -> int:
    """重新判断哪些是多余的，只写有变化的。主照片变化时同步重算收起标记。"""
    conn = store.conn
    contents: dict[int, set] = defaultdict(set)
    for photo_id, content_id in conn.execute(SHARED):
        contents[photo_id].add(content_id)
    holders: dict[int, list[int]] = defaultdict(list)
    for photo_id, ids in contents.items():
        for content_id in ids:
            holders[content_id].append(photo_id)
    # 留哪一份：先要没有对家人隐藏的，再要文件夹连着的、文件最全的、用户动过的，最后是最早入库的
    rank = {r["id"]: (not r["family_hidden"], r["online"], len(contents[r["id"]]), r["marked"], -r["id"]) for r in conn.execute(
        f"""SELECT p.id, COALESCE(d.family_hidden, 0) AS family_hidden,
                  {MARKED} AS marked,
                  NOT EXISTS(SELECT 1 FROM folder_state s WHERE s.folder_id=p.folder_id AND s.status='offline') AS online
           FROM photos p LEFT JOIN u.folders d ON d.id=p.folder_id""")
            if r["id"] in contents}
    found = {}
    for photo_id, ids in contents.items():
        if None in ids:  # 还有文件没算出指纹，不能断定
            continue
        full = [other for other in holders[next(iter(ids))] if ids <= contents[other]]
        best = max(full, key=rank.__getitem__)
        if best != photo_id:
            found[photo_id] = best
    before = dict(conn.execute("SELECT id, copy_of FROM photos WHERE copy_of IS NOT NULL").fetchall())
    changed = [(found.get(i), i) for i in found.keys() | before.keys() if found.get(i) != before.get(i)]
    if changed:
        with store.derive_lock:
            with store.tx() as c:
                c.executemany("UPDATE photos SET copy_of=? WHERE id=?", changed)
            if refresh_tuck:
                from . import tuck
                tuck.refresh(store)
    return len(changed)


def places(conn, photo_ids) -> dict[int, dict]:
    """每张照片放在哪、占多大。"""
    out = {}
    for r in conn.execute(f"""SELECT p.id, d.path, p.dir, MIN(f.rel_path) AS first, COUNT(*) AS files, SUM(f.size) AS bytes
                              FROM photos p JOIN u.folders d ON d.id=p.folder_id JOIN files f ON f.photo_id=p.id
                              WHERE p.id IN ({','.join('?' * len(photo_ids))}) GROUP BY p.id""", photo_ids):
        out[r["id"]] = {"photo_id": r["id"], "path": "/".join(x for x in (r["path"].rstrip("/"), r["dir"]) if x),
                        "name": r["first"].rsplit("/", 1)[-1], "files": r["files"], "bytes": r["bytes"]}
    return out


def of(conn, photo_id: int) -> list[dict]:
    """和这张完全相同的其他几份。"""
    ids = [r[0] for r in conn.execute("""SELECT id FROM photos WHERE id<>:id AND (copy_of=:id OR id=:main OR copy_of=:main) ORDER BY id""", {
        "id": photo_id, "main": conn.execute("SELECT copy_of FROM photos WHERE id=?", (photo_id,)).fetchone()[0]})]
    return list(places(conn, ids).values()) if ids else []


def groups(conn, offset: int, limit: int, fetch) -> dict:
    """多余的照片，占空间大的在前。fetch(编号列表) 返回列表用的照片信息。"""
    if offset < 0 or not 1 <= limit <= 200:
        raise ApiError("invalid_parameter", "offset 不能小于 0，limit 应在 1~200 之间")
    extra = "FROM photos p JOIN files f ON f.photo_id=p.id WHERE p.copy_of IS NOT NULL"
    total, photos, size = conn.execute(f"SELECT COUNT(DISTINCT p.copy_of), COUNT(DISTINCT p.id), COALESCE(SUM(f.size),0) {extra}").fetchone()
    kept = [r[0] for r in conn.execute(f"SELECT p.copy_of {extra} GROUP BY 1 ORDER BY SUM(f.size) DESC, 1 LIMIT ? OFFSET ?", (limit, offset))]
    out = {"groups": [], "total": total, "photos": photos, "bytes": size}
    if not kept:
        return out
    members = defaultdict(list)
    for r in conn.execute(f"SELECT id, copy_of FROM photos WHERE copy_of IN ({','.join('?' * len(kept))}) ORDER BY id", kept):
        members[r["copy_of"]].append(r["id"])
    where = places(conn, [*kept, *(i for ids in members.values() for i in ids)])
    for photo in fetch(kept):
        out["groups"].append({"photo": photo, "kept": where[photo["id"]], "copies": [where[i] for i in members[photo["id"]]]})
    return out
