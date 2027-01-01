"""用户自己的数据：星标、相册、手动修正，以及 user.db 的备份。

标记（marks）不直接指向 library.db 的照片编号，而是记下内容指纹和最后见到的位置，每轮扫描后由 relink 重新对应。
所以文件搬动、改名、被别的软件改了拍摄信息，或者整个 library.db 删掉重建，星标和相册都能接回；
暂时对不上的（磁盘没接、照片被删）原样留着，照片回来时自动恢复。
"""
import json
import logging
import os
import sqlite3
import uuid
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from .access import OWNER, Access
from .content import fingerprint
from .errors import ApiError
from .store import MAX_ATTEMPTS, ONLINE, now

log = logging.getLogger(__name__)


# ---------- 标记与照片的对应 ----------

def relink(store, *, refresh_tuck: bool = True) -> dict:
    """重算每个标记对应哪张照片，并更新它的指纹和位置。依次按：同位置同内容、同内容、同位置。"""
    from . import tuck
    with store.derive_lock:
        with store.tx() as c:
            recorded = defaultdict(list)
            for r in c.execute("SELECT * FROM u.mark_files"):
                recorded[r["mark_id"]].append(r)
            current = dict(c.execute("SELECT mark_id, photo_id FROM u.links").fetchall())
            if not recorded:
                if current:
                    c.execute("DELETE FROM u.links")
                desc_changed = _apply_descriptions(c)
                need_tuck = bool(current or desc_changed or tuck.pending(c))
                out = {"linked": 0, "unlinked": 0}
            else:
                at_place, same_content = defaultdict(list), defaultdict(list)
                for r in c.execute("""SELECT k.mark_id, f.photo_id, f.content_id, c.gone_at, c.fingerprint IS k.fingerprint AS same, c.preview_sha=o.preview_sha AS same_look
                                      FROM u.mark_files k JOIN files f ON f.folder_id=k.folder_id AND f.rel_path=k.rel_path
                                      LEFT JOIN contents c ON c.id=f.content_id LEFT JOIN contents o ON o.fingerprint=k.fingerprint"""):
                    at_place[r["mark_id"]].append(r)
                for r in c.execute("""SELECT k.mark_id, f.photo_id, k.rel_path AS old_path, f.rel_path, k.old FROM
                                        (SELECT mark_id, rel_path, fingerprint, 0 AS old FROM u.mark_files
                                         UNION ALL SELECT mark_id, '', fingerprint, 1 FROM u.mark_history) k
                                      JOIN contents c ON c.fingerprint=k.fingerprint JOIN files f ON f.content_id=c.id"""):
                    same_content[r["mark_id"]].append(r)
                live = {r[0] for r in c.execute("SELECT id FROM u.folders WHERE removed_at IS NULL")}
                settled = {r[0] for r in c.execute("SELECT folder_id FROM folder_state WHERE status='online'")}
                # 还有文件没算出指纹时，要找的照片可能就在里面：先不改记录，免得认错了再也改不回来。一直读不出来的不等
                waiting = c.execute(f"""SELECT 1 FROM files f JOIN photos p ON p.id=f.photo_id {ONLINE} WHERE f.content_id IS NULL AND NOT EXISTS
                                        (SELECT 1 FROM errors e WHERE e.photo_id=p.id AND e.stage='identify' AND e.attempts>=?) LIMIT 1""", (MAX_ATTEMPTS,)).fetchone()

                links, taken = {}, set()
                rest = []
                for mark_id in recorded:
                    exact = [r["photo_id"] for r in at_place[mark_id] if r["content_id"] and r["same"]]
                    if exact:
                        links[mark_id] = _most(exact)
                        taken.add(links[mark_id])
                        _remember(c, mark_id, links[mark_id])
                    else:
                        rest.append(mark_id)
                for mark_id in rest:
                    files = recorded[mark_id]
                    if copies := same_content[mark_id]:
                        # 先认现在的内容，再认以前的；有多份一样的照片时，优先选还没被别的标记占用的、文件名没变的
                        name = lambda p: p.rsplit("/", 1)[-1]
                        best = min(copies, key=lambda r: (r["old"], r["photo_id"] in taken, name(r["old_path"]) != name(r["rel_path"]), r["photo_id"]))
                        links[mark_id] = best["photo_id"]
                        taken.add(best["photo_id"])
                        # 原来的文件夹没连上，或原位置的文件还没算出指纹时，先借用这份内容相同的，不改记录，弄清楚后再对应回去
                        if (not waiting and all(f["folder_id"] not in live or f["folder_id"] in settled for f in files)
                                and all(r["content_id"] for r in at_place[mark_id])):
                            _remember(c, mark_id, best["photo_id"])
                        continue
                    for r in at_place[mark_id]:
                        if r["content_id"] is None:       # 指纹还没算出来，先沿用位置
                            links[mark_id] = r["photo_id"]
                        elif r["gone_at"] is None or r["same_look"]:  # 同一位置、内容变了：被别的软件改过拍摄信息，或者又改了回去
                            links[mark_id] = r["photo_id"]
                            if not waiting:
                                _remember(c, mark_id, r["photo_id"])
                        else:                             # 这份内容是从别处搬来或复制来的，原来那张已经不在了
                            continue
                        break

                gone = [(m,) for m in current if m not in links]
                moved = [(m, p) for m, p in links.items() if current.get(m) != p]
                c.executemany("DELETE FROM u.links WHERE mark_id=?", gone)
                c.executemany("INSERT OR REPLACE INTO u.links(mark_id, photo_id) VALUES(?,?)", moved)
                desc_changed = _apply_descriptions(c)
                need_tuck = bool(gone or moved or desc_changed or tuck.pending(c))
                out = {"linked": len(links), "unlinked": len(recorded) - len(links)}
        if refresh_tuck and need_tuck:
            tuck.refresh(store)
        return out


def _most(ids: list[int]) -> int:
    return max(sorted(set(ids)), key=ids.count)


def _remember(c, mark_id: int, photo_id: int) -> None:
    """把照片现在的文件位置和指纹记到标记上，有变化才写。"""
    old = {tuple(r) for r in c.execute("SELECT folder_id, rel_path, fingerprint FROM u.mark_files WHERE mark_id=?", (mark_id,))}
    new = {tuple(r) for r in c.execute(
        """SELECT f.folder_id, f.rel_path, c.fingerprint FROM files f LEFT JOIN contents c ON c.id=f.content_id
           WHERE f.photo_id=?""", (photo_id,))}
    # 还有文件没算出指纹时，那一份沿用旧记录，别把已知的指纹冲掉
    known = {(f, p): fp for f, p, fp in old}
    new = {(f, p, fp or known.get((f, p))) for f, p, fp in new}
    if new and new != old:
        c.execute("""INSERT OR IGNORE INTO u.mark_history SELECT mark_id, fingerprint FROM u.mark_files
                     WHERE mark_id=? AND fingerprint IS NOT NULL""", (mark_id,))
        c.execute("DELETE FROM u.mark_files WHERE mark_id=?", (mark_id,))
        c.executemany("INSERT INTO u.mark_files(mark_id, folder_id, rel_path, fingerprint) VALUES(?,?,?,?)",
                      [(mark_id, *r) for r in new])


def _apply_descriptions(c) -> list[int]:
    wanted = {r[0]: r[1] for r in c.execute(
        "SELECT l.photo_id, k.description FROM u.marks k JOIN u.links l ON l.mark_id=k.id WHERE k.description IS NOT NULL")}
    current = {r[0]: r[1] for r in c.execute("SELECT id, description FROM photos WHERE description IS NOT NULL")}
    updates = [(wanted.get(i), i) for i in wanted.keys() | current.keys() if wanted.get(i) != current.get(i)]
    if updates:
        c.executemany("UPDATE photos SET description=? WHERE id=?", updates)
    return [i for _, i in updates]


def ensure_marks(store, c, photo_ids: list[int]) -> dict[int, int]:
    """照片编号 -> 标记编号，没有标记的新建。照片必须都存在。"""
    out = {}
    folder_paths = {r[0]: Path(r[1]) for r in c.execute("SELECT id, path FROM u.folders")}
    for pid in dict.fromkeys(photo_ids):
        row = c.execute("SELECT mark_id FROM u.links WHERE photo_id=? ORDER BY mark_id LIMIT 1", (pid,)).fetchone()
        if row:
            out[pid] = row[0]
            continue
        files = c.execute("""SELECT f.folder_id, f.rel_path, c.fingerprint FROM files f LEFT JOIN contents c ON c.id=f.content_id
                             WHERE f.photo_id=?""", (pid,)).fetchall()
        if not files:
            raise ApiError("not_found", f"没有编号 {pid} 的照片", 404, {"photo_id": pid})
        mark_id = c.execute("INSERT INTO u.marks(created_at) VALUES(?)", (now(),)).lastrowid
        for f in files:
            fp = f["fingerprint"]
            if fp is None:
                # 刚扫描到、还没轮到算指纹的照片：当场算，免得打星之后马上搬动就认不出来
                try:
                    fp = fingerprint(folder_paths[f["folder_id"]] / f["rel_path"])
                except OSError:
                    pass
            c.execute("INSERT INTO u.mark_files(mark_id, folder_id, rel_path, fingerprint) VALUES(?,?,?,?)",
                      (mark_id, f["folder_id"], f["rel_path"], fp))
        c.execute("INSERT INTO u.links(mark_id, photo_id) VALUES(?,?)", (mark_id, pid))
        out[pid] = mark_id
    return out


def set_star(store, photo_ids: list[int], starred: bool) -> None:
    with store.tx() as c:
        if starred:
            ids = ensure_marks(store, c, photo_ids).values()
            c.executemany("UPDATE u.marks SET starred_at=COALESCE(starred_at, ?) WHERE id=?", [(now(), m) for m in ids])
        else:
            # 两份标记可能对应同一张照片（两张一样的照片只剩一张时），取消要一起取消
            c.executemany("UPDATE u.marks SET starred_at=NULL WHERE id IN (SELECT mark_id FROM u.links WHERE photo_id=?)",
                          [(p,) for p in photo_ids])
    if photo_ids:
        from . import tuck
        tuck.refresh(store, photo_ids=photo_ids)


def set_field(store, photo_id: int, key: str, value: str | None) -> None:
    """手动修正 taken_at / place / description；None 表示撤销修正，恢复自动得出的结果。"""
    assert key in ("taken_at", "place", "description")
    with store.tx() as c:
        ensure_marks(store, c, [photo_id])
        c.execute(f"UPDATE u.marks SET {key}=? WHERE id IN (SELECT mark_id FROM u.links WHERE photo_id=?)", (value, photo_id))
        if key == "description":
            c.execute("UPDATE photos SET description=? WHERE id=?", (value, photo_id))
    if key == "description":
        from . import tuck
        tuck.refresh(store, photo_ids=[photo_id])


def keep_original(store, photo_id: int, keep: bool) -> None:
    """这张照片不用自动修图的结果；选择跟着照片走，重建资料库后仍然有效。"""
    with store.tx() as c:
        if keep:
            ensure_marks(store, c, [photo_id])
        c.execute("UPDATE u.marks SET keep_original=? WHERE id IN (SELECT mark_id FROM u.links WHERE photo_id=?)",
                  (1 if keep else None, photo_id))


def _stack_ids(c, photo_ids: list[int]) -> list[int]:
    """把选中的照片扩展到同一叠连拍与同一份重复副本，保证整叠一起收、一起放回。"""
    def fetch_rows(sql_tpl: str, ids: list[int]):
        out = []
        for i in range(0, len(ids), 900):
            chunk = ids[i:i + 900]
            marks = ",".join("?" * len(chunk))
            out.extend(c.execute(sql_tpl.format(marks=marks), chunk).fetchall())
        return out

    found_files = {r[0] for r in fetch_rows("SELECT DISTINCT photo_id FROM files WHERE photo_id IN ({marks})", photo_ids)}
    for pid in photo_ids:
        if pid not in found_files:
            raise ApiError("not_found", f"没有编号 {pid} 的照片", 404, {"photo_id": pid})

    # 1) 扩到重复副本组 -> 2) 扩到连拍整叠 -> 3) 再扩到连拍各帧的重复副本
    seed_rows = fetch_rows("SELECT id, copy_of FROM photos WHERE id IN ({marks})", photo_ids)
    copy_roots = list({r["copy_of"] if r["copy_of"] is not None else r["id"] for r in seed_rows})
    burst_roots_set: set[int] = set()
    for i in range(0, len(copy_roots), 450):
        chunk = copy_roots[i:i + 450]
        marks = ",".join("?" * len(chunk))
        for r in c.execute(f"SELECT id, like_of, like_kind FROM photos WHERE id IN ({marks}) OR copy_of IN ({marks})", [*chunk, *chunk]):
            burst_roots_set.add(r["like_of"] if r["like_kind"] == "burst" and r["like_of"] is not None else r["id"])
    burst_roots = list(burst_roots_set)
    all_roots_set: set[int] = set()
    for i in range(0, len(burst_roots), 450):
        chunk = burst_roots[i:i + 450]
        marks = ",".join("?" * len(chunk))
        for r in c.execute(
            f"SELECT id, copy_of FROM photos WHERE id IN ({marks}) OR (like_of IN ({marks}) AND like_kind='burst')",
            [*chunk, *chunk],
        ):
            all_roots_set.add(r["copy_of"] if r["copy_of"] is not None else r["id"])
    all_roots = list(all_roots_set)
    result: list[int] = []
    seen: set[int] = set()
    for i in range(0, len(all_roots), 450):
        chunk = all_roots[i:i + 450]
        marks = ",".join("?" * len(chunk))
        for r in c.execute(f"SELECT id FROM photos WHERE id IN ({marks}) OR copy_of IN ({marks}) ORDER BY id", [*chunk, *chunk]):
            if r[0] not in seen:
                seen.add(r[0])
                result.append(r[0])
    return result


def set_tuck(store, photo_ids: list[int], tucked: bool) -> None:
    """用户手动收起（True -> 1）或放回照片墙（False -> 0）；作用于整叠连拍与重复副本。"""
    if not photo_ids:
        return
    from . import trips, tuck
    uniq = list(dict.fromkeys(photo_ids))
    want = int(bool(tucked))
    with store.derive_lock:
        changed = False
        with store.tx() as c:
            stack = _stack_ids(c, uniq)
            before: dict[int, int] = {}
            for i in range(0, len(stack), 900):
                chunk = stack[i:i + 900]
                for pid, cur in c.execute(f"SELECT id, tucked FROM photos WHERE id IN ({','.join('?' * len(chunk))})", chunk):
                    before[pid] = cur
            if tucked:
                ensure_marks(store, c, stack)
                c.executemany("UPDATE u.marks SET tucked=1 WHERE id IN (SELECT mark_id FROM u.links WHERE photo_id=?)",
                              [(pid,) for pid in stack])
            else:
                # 放回时先看自动判断：自动本来就不收的清成 NULL，mark 再无别的内容则连同 link 删掉让连拍重新叠好；
                # 只有自动判断会收的才记“手动放回”（0）
                need_override: list[int] = []
                clear_manual: list[int] = []
                for i in range(0, len(stack), 900):
                    chunk = stack[i:i + 900]
                    for r in c.execute(f"{tuck._SELECT} WHERE p.id IN ({','.join('?' * len(chunk))})", chunk):
                        (need_override if tuck.classify(r) else clear_manual).append(r["id"])
                if need_override:
                    ensure_marks(store, c, need_override)
                    c.executemany("UPDATE u.marks SET tucked=0 WHERE id IN (SELECT mark_id FROM u.links WHERE photo_id=?)",
                                  [(pid,) for pid in need_override])
                if clear_manual:
                    mark_ids: list[int] = []
                    for i in range(0, len(clear_manual), 900):
                        chunk = clear_manual[i:i + 900]
                        mark_ids.extend(r[0] for r in c.execute(
                            f"SELECT DISTINCT mark_id FROM u.links WHERE photo_id IN ({','.join('?' * len(chunk))})", chunk))
                    mark_ids = list(dict.fromkeys(mark_ids))
                    if mark_ids:
                        c.executemany("UPDATE u.marks SET tucked=NULL WHERE id=?", [(mid,) for mid in mark_ids])
                        empty_marks: list[int] = []
                        for i in range(0, len(mark_ids), 900):
                            chunk = mark_ids[i:i + 900]
                            marks = ",".join("?" * len(chunk))
                            empty_marks.extend(r[0] for r in c.execute(
                                f"""SELECT m.id FROM u.marks m
                                    WHERE m.id IN ({marks})
                                      AND m.starred_at IS NULL
                                      AND m.taken_at IS NULL
                                      AND m.place IS NULL
                                      AND m.description IS NULL
                                      AND m.keep_original IS NULL
                                      AND m.tucked IS NULL
                                      AND NOT EXISTS (SELECT 1 FROM u.album_items i WHERE i.mark_id=m.id)
                                      AND NOT EXISTS (SELECT 1 FROM u.albums a WHERE a.cover_mark_id=m.id)""",
                                chunk,
                            ))
                        if empty_marks:
                            pairs = [(mid,) for mid in empty_marks]
                            c.executemany("DELETE FROM u.links WHERE mark_id=?", pairs)
                            c.executemany("DELETE FROM u.mark_files WHERE mark_id=?", pairs)
                            c.executemany("DELETE FROM u.mark_history WHERE mark_id=?", pairs)
                            c.executemany("DELETE FROM u.marks WHERE id=?", pairs)
            c.executemany("UPDATE photos SET tucked=? WHERE id=?", [(want, pid) for pid in stack])
            changed = any(before.get(pid) != want for pid in stack)
        if changed:
            trips.refresh(store)


def corrections(conn, key: str) -> dict[int, str]:
    assert key in ("taken_at", "place")
    return dict(conn.execute(f"""SELECT l.photo_id, k.{key} FROM u.marks k JOIN u.links l ON l.mark_id=k.id
                                 WHERE k.{key} IS NOT NULL ORDER BY k.id DESC""").fetchall())


# ---------- 相册 ----------

def _touch(c, album_id: int) -> None:
    c.execute("UPDATE u.albums SET updated_at=? WHERE id=?", (now(), album_id))


def _require(conn, album_id: int):
    row = conn.execute("SELECT * FROM u.albums WHERE id=?", (album_id,)).fetchone()
    if row is None:
        raise ApiError("not_found", "没有这个相册", 404)
    return row


def albums(conn, album_id: int | None = None, access: Access = OWNER, emptied: bool = False) -> list[dict]:
    """家人看不到一张照片都没有的相册；emptied 用在他们刚把最后几张移出之后，仍然给出这一本。"""
    where, args = ("WHERE a.id=?", (album_id,)) if album_id is not None else ("", ())
    f_sql, f_args = access.folder_clause("p")
    out = []
    for a in conn.execute(f"SELECT * FROM u.albums a {where} ORDER BY a.position, a.id", args).fetchall():
        description = {"description": a["description"]} if a["description"] else {}
        if a["filters"]:
            from . import search
            newest = search.page(conn, {"album_id": a["id"]}, "newest", None, 1, access=access)
            if access.is_family and newest["total"] == 0 and not emptied:
                continue
            raw_filters = json.loads(a["filters"])
            dates = search.taken_span(conn, {"album_id": a["id"]}, access)
            shown_filters = {k: v for k, v in raw_filters.items() if k in ("date_from", "date_to", "year", "month")} if access.is_family else raw_filters
            out.append({**description, "id": a["id"], "title": a["title"], "photos": newest["total"], "not_found": 0, "filters": shown_filters,
                        "cover_photo_id": newest["photos"][0]["id"] if newest["photos"] else None, "cover_chosen": False,
                        "taken_from": dates[0], "taken_to": dates[1],
                        "created_at": a["created_at"], "updated_at": a["updated_at"]})
            continue
        if f_sql:
            n = conn.execute(
                f"""SELECT COUNT(DISTINCT p.id) FROM u.album_items i JOIN u.links l ON l.mark_id=i.mark_id
                    JOIN photos p ON p.id=l.photo_id WHERE i.album_id=? AND {f_sql}""",
                [a["id"], *f_args],
            ).fetchone()[0]
            if access.is_family and n == 0 and not emptied:
                continue
            lost = 0
            chosen = conn.execute(
                f"SELECT p.id FROM u.links l JOIN photos p ON p.id=l.photo_id WHERE l.mark_id=? AND {f_sql}",
                [a["cover_mark_id"], *f_args],
            ).fetchone() if a["cover_mark_id"] is not None else None
            first = conn.execute(
                f"""SELECT p.id FROM u.album_items i JOIN u.links l ON l.mark_id=i.mark_id
                    JOIN photos p ON p.id=l.photo_id WHERE i.album_id=? AND {f_sql} ORDER BY i.position LIMIT 1""",
                [a["id"], *f_args],
            ).fetchone()
        else:
            n, _total = conn.execute("""SELECT COUNT(DISTINCT l.photo_id), COUNT(*) FROM u.album_items i
                                        LEFT JOIN u.links l ON l.mark_id=i.mark_id WHERE i.album_id=?""", (a["id"],)).fetchone()
            if access.is_family and n == 0 and not emptied:
                continue
            lost = 0 if access.is_family else conn.execute("""SELECT COUNT(*) FROM u.album_items i LEFT JOIN u.links l ON l.mark_id=i.mark_id
                               WHERE i.album_id=? AND l.photo_id IS NULL""", (a["id"],)).fetchone()[0]
            chosen = conn.execute("SELECT photo_id FROM u.links WHERE mark_id=?", (a["cover_mark_id"],)).fetchone()
            first = conn.execute("""SELECT l.photo_id FROM u.album_items i JOIN u.links l ON l.mark_id=i.mark_id
                                    WHERE i.album_id=? ORDER BY i.position LIMIT 1""", (a["id"],)).fetchone()
        cover = chosen or first
        dates = conn.execute(f"""SELECT substr(MIN(p.taken_at), 1, 10), substr(MAX(p.taken_at), 1, 10) FROM u.album_items i JOIN u.links l ON l.mark_id=i.mark_id
                                 JOIN photos p ON p.id=l.photo_id WHERE i.album_id=? AND {f_sql or '1'}""", [a["id"], *f_args]).fetchone()
        out.append({**description, "id": a["id"], "title": a["title"], "photos": n, "not_found": lost, "filters": None,
                    "cover_photo_id": cover[0] if cover else None, "cover_chosen": chosen is not None,
                    "taken_from": dates[0], "taken_to": dates[1],
                    "created_at": a["created_at"], "updated_at": a["updated_at"]})
    from . import search
    covers = search.cover_urls(conn, [a["cover_photo_id"] for a in out])
    for a in out:
        a["cover_url"] = covers.get(a["cover_photo_id"]) if a["cover_photo_id"] is not None else None
    return out


def _title(value) -> str:
    title = value.strip() if isinstance(value, str) else ""
    if not 1 <= len(title) <= 200:
        raise ApiError("invalid_request", "相册名称应为 1~200 个字")
    return title


def _by_hand(conn, album_id: int) -> None:
    if _require(conn, album_id)["filters"]:
        raise ApiError("conflict", "自动相册里的照片按条件来，不能手动增减", 409)


def create_album(store, title, photo_ids: list[int], filters: dict | None = None) -> int:
    title = _title(title)
    if filters is not None and (photo_ids or not filters or "album_id" in filters):
        raise ApiError("invalid_request", "自动相册要有至少一个条件，不能同时指定照片，也不能以别的相册为条件", details={"field": "filters"})
    added: list[int] = []
    with store.tx() as c:
        t = now()
        album_id = c.execute("""INSERT INTO u.albums(title, position, created_at, updated_at, filters)
                                VALUES(?, (SELECT COALESCE(MAX(position), 0) + 1 FROM u.albums), ?, ?, ?)""",
                             (title, t, t, None if filters is None else json.dumps(filters, ensure_ascii=False))).lastrowid
        if photo_ids:
            added = _add_to_album(store, c, album_id, photo_ids)
    if added:
        from . import tuck
        tuck.refresh(store, photo_ids=added)
    return album_id


def _hidden_marks(c, album_id: int, access: Access) -> set[int]:
    """相册里家人看不到的：照片在藏起来的文件夹里，或者照片已经找不到了。排序时它们要留在原位。"""
    if access.is_owner:
        return set()
    f_sql, f_args = access.folder_clause("p")
    extra = f" OR NOT ({f_sql})" if f_sql else ""
    return {r[0] for r in c.execute(f"""SELECT i.mark_id FROM u.album_items i LEFT JOIN u.links l ON l.mark_id=i.mark_id LEFT JOIN photos p ON p.id=l.photo_id
                                        WHERE i.album_id=? AND (p.id IS NULL{extra})""", (album_id, *f_args))}


def update_album(store, album_id: int, changes: dict, access: Access = OWNER) -> None:
    with store.tx() as c:
        album = _require(c, album_id)
        if unknown := set(changes) - {"title", "description", "cover_photo_id"}:
            raise ApiError("invalid_request", f"不支持修改 {sorted(unknown)[0]}")
        if "title" in changes:
            c.execute("UPDATE u.albums SET title=? WHERE id=?", (_title(changes["title"]), album_id))
        if "description" in changes:
            c.execute("UPDATE u.albums SET description=? WHERE id=?", (changes["description"], album_id))
        if "cover_photo_id" in changes:
            _by_hand(c, album_id)
            pid, mark = changes["cover_photo_id"], None
            if pid is not None:
                row = c.execute("""SELECT i.mark_id FROM u.album_items i JOIN u.links l ON l.mark_id=i.mark_id
                                   WHERE i.album_id=? AND l.photo_id=?""", (album_id, pid)).fetchone()
                if row is None:
                    raise ApiError("not_found", "封面照片不在这个相册里", 404)
                mark = row[0]
            if mark is not None or album["cover_mark_id"] not in _hidden_marks(c, album_id, access):  # 主人选的封面家人看不到时，不能替主人取消
                c.execute("UPDATE u.albums SET cover_mark_id=? WHERE id=?", (mark, album_id))
        _touch(c, album_id)


def delete_album(store, album_id: int) -> None:
    with store.tx() as c:
        _require(c, album_id)
        affected = [r[0] for r in c.execute(
            "SELECT DISTINCT l.photo_id FROM u.album_items i JOIN u.links l ON l.mark_id=i.mark_id WHERE i.album_id=?",
            (album_id,),
        )]
        c.execute("DELETE FROM u.albums WHERE id=?", (album_id,))
        row = c.execute("SELECT value FROM u.kv WHERE key='settings'").fetchone()
        if row and (stored := json.loads(row[0])).get("todo_album_id") == album_id:
            stored["todo_album_id"] = None
            c.execute("INSERT OR REPLACE INTO u.kv(key, value) VALUES('settings', ?)", (json.dumps(stored, ensure_ascii=False),))
    if affected:
        from . import tuck
        tuck.refresh(store, photo_ids=affected)


def order_albums(store, album_ids: list[int], access: Access = OWNER) -> None:
    with store.tx() as c:
        existing = dict(c.execute("SELECT id, position FROM u.albums ORDER BY position, id"))
        hidden = set() if access.is_owner else set(existing) - {a["id"] for a in albums(c, access=access)}
        if sorted(album_ids) != sorted(set(existing) - hidden):
            raise ApiError("conflict", "相册列表已经变化，请刷新后再排序", 409)
        c.executemany("UPDATE u.albums SET position=? WHERE id=?", zip((pos for i, pos in existing.items() if i not in hidden), album_ids, strict=True))


def _add_to_album(store, c, album_id: int, photo_ids: list[int]) -> list[int]:
    _by_hand(c, album_id)
    inside = {r[0] for r in c.execute("""SELECT l.photo_id FROM u.album_items i JOIN u.links l ON l.mark_id=i.mark_id
                                         WHERE i.album_id=?""", (album_id,))}
    marks = ensure_marks(store, c, [p for p in photo_ids if p not in inside])
    last = c.execute("SELECT COALESCE(MAX(position), 0) FROM u.album_items WHERE album_id=?", (album_id,)).fetchone()[0]
    t = now()
    c.executemany("INSERT OR IGNORE INTO u.album_items(album_id, mark_id, position, added_at) VALUES(?,?,?,?)",
                  [(album_id, m, last + i, t) for i, m in enumerate(marks.values(), 1)])
    _touch(c, album_id)
    return list(marks.keys())


def add_to_album(store, album_id: int, photo_ids: list[int]) -> int:
    """加到相册末尾，已在里面的跳过。返回新加的张数。"""
    with store.tx() as c:
        added = _add_to_album(store, c, album_id, photo_ids)
    if added:
        from . import tuck
        tuck.refresh(store, photo_ids=added)
    return len(added)


def remove_from_album(store, album_id: int, photo_ids: list[int]) -> None:
    with store.tx() as c:
        _by_hand(c, album_id)
        c.executemany("""DELETE FROM u.album_items WHERE album_id=? AND mark_id IN
                         (SELECT mark_id FROM u.links WHERE photo_id=?)""", [(album_id, p) for p in photo_ids])
        c.execute("""UPDATE u.albums SET cover_mark_id=NULL WHERE id=? AND cover_mark_id NOT IN
                     (SELECT mark_id FROM u.album_items WHERE album_id=?)""", (album_id, album_id))
        _touch(c, album_id)
    if photo_ids:
        from . import tuck
        tuck.refresh(store, photo_ids=photo_ids)


def move_in_album(store, album_id: int, photo_ids: list[int], before: int | None, access: Access = OWNER) -> None:
    """把几张照片按给定顺序挪到 before 这张之前；before 为空则挪到末尾。"""
    if before in photo_ids:
        raise ApiError("invalid_request", "before 不能是正在移动的照片")
    with store.tx() as c:
        _by_hand(c, album_id)
        items = c.execute("""SELECT i.mark_id, l.photo_id, i.position FROM u.album_items i LEFT JOIN u.links l ON l.mark_id=i.mark_id
                             WHERE i.album_id=? ORDER BY i.position""", (album_id,)).fetchall()
        hidden = _hidden_marks(c, album_id, access)
        items = [r for r in items if r["mark_id"] not in hidden]
        inside = {r["photo_id"] for r in items}
        wanted = list(dict.fromkeys(photo_ids))
        if missing := [p for p in [*wanted, *([] if before is None else [before])] if p not in inside]:
            raise ApiError("not_found", "照片不在这个相册里", 404, {"photo_id": missing[0]})
        moving = [r["mark_id"] for p in wanted for r in items if r["photo_id"] == p]
        order = []
        for r in items:
            if before is not None and r["photo_id"] == before and moving:
                order += moving
                moving = []
            if r["photo_id"] not in wanted:
                order.append(r["mark_id"])
        order += moving
        c.executemany("UPDATE u.album_items SET position=? WHERE album_id=? AND mark_id=?",
                      [(row["position"], album_id, m) for row, m in zip(items, order, strict=True)])
        _touch(c, album_id)


# ---------- 备份 ----------

def backups(cfg) -> list[Path]:
    return sorted(cfg.backup_dir.glob("user-*.db"))


def _healthy(conn) -> bool:
    return conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"


def backup(cfg) -> Path:
    """用 SQLite 的备份接口复制 user.db（正在写入时直接复制文件会得到坏的副本），只保留最近若干份。"""
    cfg.backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = cfg.backup_dir / f"user-{datetime.now():%Y%m%d-%H%M%S}.db"
    tmp = target.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    src, dst, ok = sqlite3.connect(cfg.user_db, timeout=30), sqlite3.connect(tmp), False
    try:
        src.backup(dst)
        dst.execute("PRAGMA journal_mode=DELETE")  # 备份是单个文件，不带 -wal
        ok = _healthy(dst)
    finally:
        src.close()
        dst.close()
        if not ok:
            tmp.unlink(missing_ok=True)  # 不能让坏的副本把以前好的挤掉
    if not ok:
        raise RuntimeError("user.db 检查未通过，没有生成备份；以前的备份都还在")
    os.chmod(tmp, 0o600)
    tmp.replace(target)
    for old in backups(cfg)[:-cfg.backups_keep]:
        old.unlink()
    return target


def backup_if_due(cfg) -> Path | None:
    existing = backups(cfg)
    if existing and existing[-1].name[5:13] == f"{datetime.now():%Y%m%d}":
        return None
    path = backup(cfg)
    log.info("已备份用户数据：%s", path.name)
    return path


def restore(cfg, source: Path) -> None:
    """用备份覆盖 user.db。要在服务停止时执行；覆盖前先把现在的另存一份。"""
    src = sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)
    try:
        if not _healthy(src) or not src.execute("SELECT 1 FROM sqlite_master WHERE name='mark_files'").fetchone():
            raise RuntimeError(f"{source} 不是完好的备份")
        # 先读进内存：下面另存现状时会清理旧备份，可能正好清到要恢复的这一份
        content = sqlite3.connect(":memory:")
        src.backup(content)
    finally:
        src.close()  # 先关掉：Windows 上文件开着就不能删除或覆盖
    current_uuid = None
    if cfg.user_db.exists():
        try:
            cur = sqlite3.connect(f"{cfg.user_db.resolve().as_uri()}?mode=ro", uri=True)
            try:
                row = cur.execute("SELECT value FROM kv WHERE key='library_uuid'").fetchone()
                current_uuid = row[0] if row else None
            finally:
                cur.close()
        except sqlite3.DatabaseError:
            pass
        try:
            backup(cfg)
        except sqlite3.OperationalError:
            raise  # 磁盘满了、被占用之类，不是文件坏了
        except (sqlite3.DatabaseError, RuntimeError):
            # 现在这份已经坏了，做不成备份：原样挪到一边，不挡着恢复
            aside = f"{cfg.user_db.name}.damaged-{datetime.now():%Y%m%d-%H%M%S}"
            for suffix in ("-wal", "-shm", ""):
                if (part := cfg.user_db.with_name(cfg.user_db.name + suffix)).exists():
                    part.replace(cfg.user_db.with_name(aside + suffix))
            log.warning("现在的 user.db 已经损坏，原样留在 %s", aside)
    dst = sqlite3.connect(cfg.user_db, timeout=30)
    try:
        content.backup(dst)
        # 备份里的对应关系已经过时，强制重新对应；恢复没有 library_uuid 的旧版备份时沿用原图库编号；
        # 每次恢复都换新的 edits_epoch，避免 edit_seq/version 回退后让 RawLab 漏掉新变化
        dst.execute("DELETE FROM kv WHERE key='library_id'")
        dst.execute("INSERT OR REPLACE INTO kv(key, value) VALUES('edits_epoch', ?)", (uuid.uuid4().hex,))
        if current_uuid:
            dst.execute("INSERT OR IGNORE INTO kv(key, value) VALUES('library_uuid', ?)", (current_uuid,))
        dst.commit()
    finally:
        dst.close()
        content.close()


def place_json(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)
