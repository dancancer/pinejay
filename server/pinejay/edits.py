"""RawLab 编辑参数的存储、冲突快照、增量同步和指纹查找。

编辑记录保存在 user.db 的 edits 表里，按“标记编号 + 文件名 + 内容指纹”认具体文件（同一张照片可以同时有
RAW、JPEG 和增强 DNG 的独立编辑）。松鸦原样保存 state 和 unknown_slices，不解读也不裁剪其中的未知字段。
"""
import json
from collections import defaultdict
from pathlib import Path

from . import userdata
from .content import fingerprint
from .errors import ApiError
from .store import now

MAX_SNAPSHOTS = 3
MAX_IMPORT = 500
MAX_LOOKUP = 1000
MAX_CHANGES = 500
SUMMARY_FIELDS = {"look", "monochrome", "hdr", "local_adjustments", "crop_aspect"}


def _json_obj(value, name: str) -> str:
    if not isinstance(value, dict):
        raise ApiError("invalid_request", f"{name} 应为 JSON 对象", details={"field": name})
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _parse_summary(value) -> str | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ApiError("invalid_request", "summary 应为 JSON 对象", details={"field": "summary"})
    if unknown := set(value) - SUMMARY_FIELDS:
        raise ApiError("invalid_request", f"summary 不支持字段：{sorted(unknown)[0]}", details={"field": "summary"})
    out = {}
    for key, limit in (("look", 200), ("crop_aspect", 40)):
        raw = value.get(key)
        if raw is not None:
            if not isinstance(raw, str) or len(raw.strip()) > limit:
                raise ApiError("invalid_request", f"summary.{key} 应为不超过 {limit} 字的文字", details={"field": f"summary.{key}"})
            raw = raw.strip() or None
        out[key] = raw
    for key in ("monochrome", "hdr", "local_adjustments"):
        raw = value.get(key, False)
        if type(raw) is not bool:
            raise ApiError("invalid_request", f"summary.{key} 应为 true 或 false", details={"field": f"summary.{key}"})
        out[key] = raw
    return json.dumps(out, ensure_ascii=False, separators=(",", ":"))


def _version_int(value, name: str = "expected_version") -> int:
    if type(value) is not int or not 0 <= value < 2 ** 63:
        raise ApiError("invalid_request", f"{name} 应为非负整数", details={"field": name})
    return value


def _next_seq(c) -> int:
    row = c.execute("SELECT CAST(value AS INTEGER) FROM u.kv WHERE key='edit_seq'").fetchone()
    seq = (row[0] if row else 0) + 1
    c.execute("INSERT OR REPLACE INTO u.kv(key, value) VALUES('edit_seq', ?)", (str(seq),))
    return seq


def _latest_seq(conn) -> int:
    row = conn.execute("SELECT CAST(value AS INTEGER) FROM u.kv WHERE key='edit_seq'").fetchone()
    return row[0] if row else 0


def _file(conn, file_id: int):
    row = conn.execute(
        """SELECT f.id, f.photo_id, f.folder_id, f.rel_path, f.name, f.kind, f.role, f.size, c.fingerprint
           FROM files f LEFT JOIN contents c ON c.id=f.content_id WHERE f.id=?""",
        (file_id,)).fetchone()
    if row is None:
        raise ApiError("not_found", f"没有编号 {file_id} 的文件", 404, {"file_id": file_id})
    return row


def _file_fp(c, file_row) -> str | None:
    if file_row["fingerprint"] is not None:
        return file_row["fingerprint"]
    folder = c.execute("SELECT path FROM u.folders WHERE id=?", (file_row["folder_id"],)).fetchone()
    if folder is None:
        return None
    try:
        return fingerprint(Path(folder[0]) / file_row["rel_path"])
    except OSError:
        return None


def _candidates(conn, photo_id: int, file_name: str, fp: str | None) -> list:
    """找到当前照片所连全部标记里对应这个文件的编辑记录，版本最新的排第一。"""
    if fp is not None:
        rows = conn.execute(
            """SELECT e.* FROM u.edits e JOIN u.links l ON l.mark_id=e.mark_id
               WHERE l.photo_id=? AND (e.fingerprint=? OR e.file_name=?)
               ORDER BY e.version DESC, e.seq DESC""",
            (photo_id, fp, file_name)).fetchall()
    else:
        rows = conn.execute(
            """SELECT e.* FROM u.edits e JOIN u.links l ON l.mark_id=e.mark_id
               WHERE l.photo_id=? AND e.file_name=?
               ORDER BY e.version DESC, e.seq DESC""",
            (photo_id, file_name)).fetchall()
    return rows


def _snap_count(conn, edit_ids: list[int]) -> int:
    if not edit_ids:
        return 0
    return conn.execute(
        f"SELECT COUNT(*) FROM u.edit_snapshots WHERE edit_id IN ({','.join('?' * len(edit_ids))})",
        edit_ids).fetchone()[0]


def _save_snapshot(c, edit_id: int, version: int, state_json: str, unk_json: str, summary_json: str | None) -> int:
    snap_id = c.execute(
        """INSERT INTO u.edit_snapshots(edit_id, version, state, unknown_slices, summary, created_at)
           VALUES(?,?,?,?,?,?)""",
        (edit_id, version, state_json, unk_json, summary_json, now())).lastrowid
    # 只留最新的 3 份冲突快照
    c.execute(
        """DELETE FROM u.edit_snapshots WHERE edit_id=? AND id NOT IN (
             SELECT id FROM u.edit_snapshots WHERE edit_id=? ORDER BY id DESC LIMIT ?
           )""",
        (edit_id, edit_id, MAX_SNAPSHOTS))
    return snap_id


def _format(row, file_row, snap_count: int) -> dict:
    if row is None:
        return {
            "file_id": file_row["id"],
            "photo_id": file_row["photo_id"],
            "file_name": file_row["name"],
            "fingerprint": file_row["fingerprint"],
            "file_fingerprint": file_row["fingerprint"],
            "content_changed": False,
            "version": 0,
            "seq": 0,
            "cleared": False,
            "state": None,
            "unknown_slices": None,
            "summary": None,
            "updated_at": None,
            "snapshots": 0,
        }
    cleared = bool(row["cleared"])
    file_fp = file_row["fingerprint"] if file_row is not None else None
    return {
        "file_id": file_row["id"] if file_row is not None else None,
        "photo_id": file_row["photo_id"] if file_row is not None else None,
        "file_name": file_row["name"] if file_row is not None else row["file_name"],
        "fingerprint": row["fingerprint"],
        "file_fingerprint": file_fp,
        "content_changed": bool(row["fingerprint"] and file_fp and row["fingerprint"] != file_fp),
        "version": row["version"],
        "seq": row["seq"],
        "cleared": cleared,
        "state": None if cleared else json.loads(row["state"]),
        "unknown_slices": None if cleared else json.loads(row["unknown_slices"]),
        "summary": None if cleared or row["summary"] is None else json.loads(row["summary"]),
        "updated_at": row["updated_at"],
        "snapshots": snap_count,
    }


def _current(conn, file_row, rows: list) -> dict:
    if not rows:
        return _format(None, file_row, 0)
    return _format(rows[0], file_row, _snap_count(conn, [r["id"] for r in rows]))


def get(conn, file_id: int) -> dict:
    file_row = _file(conn, file_id)
    rows = _candidates(conn, file_row["photo_id"], file_row["name"], file_row["fingerprint"])
    return _current(conn, file_row, rows)


def put(store, file_id: int, expected_version, state, unknown_slices=None, summary=None, save_snapshot: bool = False) -> tuple[dict, int]:
    """写入或更新一个文件的编辑参数。返回 (编辑对象, photo_id)。版本号不符时返回 409 并附带当前版本。"""
    expected = _version_int(expected_version)
    state_json = _json_obj(state, "state")
    unk_json = _json_obj({} if unknown_slices is None else unknown_slices, "unknown_slices")
    summary_json = _parse_summary(summary)
    if type(save_snapshot) is not bool:
        raise ApiError("invalid_request", "save_snapshot 应为 true 或 false", details={"field": "save_snapshot"})
    with store.tx() as c:
        file_row = _file(c, file_id)
        fp = _file_fp(c, file_row)
        rows = _candidates(c, file_row["photo_id"], file_row["name"], fp)
        current_ver = rows[0]["version"] if rows else 0
        if expected != current_ver:
            raise ApiError("conflict", "这份编辑已被其他设备更新，请先取最新版本", 409,
                           {"current": _current(c, file_row, rows)})
        t = now()
        seq = _next_seq(c)
        if rows:
            winner = rows[0]
            if save_snapshot and not winner["cleared"] and winner["state"] is not None:
                _save_snapshot(c, winner["id"], winner["version"], winner["state"], winner["unknown_slices"], winner["summary"])
            new_name = file_row["name"]
            if new_name != winner["file_name"]:
                clash = c.execute("SELECT 1 FROM u.edits WHERE mark_id=? AND file_name=? AND id<>?",
                                  (winner["mark_id"], new_name, winner["id"])).fetchone()
                if clash:
                    new_name = winner["file_name"]
            c.execute(
                """UPDATE u.edits SET file_name=?, fingerprint=?, version=?, seq=?, cleared=0,
                   state=?, unknown_slices=?, summary=?, updated_at=? WHERE id=?""",
                (new_name, fp, current_ver + 1, seq, state_json, unk_json, summary_json, t, winner["id"]))
        else:
            mark_id = userdata.ensure_marks(store, c, [file_row["photo_id"]])[file_row["photo_id"]]
            c.execute(
                """INSERT INTO u.edits(mark_id, file_name, fingerprint, version, seq, cleared, state, unknown_slices, summary, updated_at)
                   VALUES(?,?,?,?,?,0,?,?,?,?)""",
                (mark_id, file_row["name"], fp, 1, seq, state_json, unk_json, summary_json, t))
        updated = _candidates(c, file_row["photo_id"], file_row["name"], fp)
        return _current(c, file_row, updated), file_row["photo_id"]


def clear(store, file_id: int, expected_version, save_snapshot: bool = False) -> tuple[dict, int]:
    """清除一个文件的编辑，保留记录并增加版本号；同一张照片挂着多份标记时一起清除。"""
    expected = _version_int(expected_version)
    if type(save_snapshot) is not bool:
        raise ApiError("invalid_request", "save_snapshot 应为 true 或 false", details={"field": "save_snapshot"})
    with store.tx() as c:
        file_row = _file(c, file_id)
        fp = _file_fp(c, file_row)
        rows = _candidates(c, file_row["photo_id"], file_row["name"], fp)
        current_ver = rows[0]["version"] if rows else 0
        if expected != current_ver:
            raise ApiError("conflict", "这份编辑已被其他设备更新，请先取最新版本", 409,
                           {"current": _current(c, file_row, rows)})
        new_ver, t = current_ver + 1, now()
        if rows:
            winner = rows[0]
            if save_snapshot and not winner["cleared"] and winner["state"] is not None:
                _save_snapshot(c, winner["id"], winner["version"], winner["state"], winner["unknown_slices"], winner["summary"])
            # 先清其余标记上的重复记录，最后更新主记录，让主记录拿到最新序号
            for r in reversed(rows):
                c.execute(
                    """UPDATE u.edits SET version=?, seq=?, cleared=1, state=NULL, unknown_slices=NULL, summary=NULL, updated_at=?
                       WHERE id=?""",
                    (new_ver, _next_seq(c), t, r["id"]))
        else:
            mark_id = userdata.ensure_marks(store, c, [file_row["photo_id"]])[file_row["photo_id"]]
            c.execute(
                """INSERT INTO u.edits(mark_id, file_name, fingerprint, version, seq, cleared, state, unknown_slices, summary, updated_at)
                   VALUES(?,?,?,?,?,1,NULL,NULL,NULL,?)""",
                (mark_id, file_row["name"], fp, new_ver, _next_seq(c), t))
        updated = _candidates(c, file_row["photo_id"], file_row["name"], fp)
        return _current(c, file_row, updated), file_row["photo_id"]


def add_snapshot(store, file_id: int, version, state, unknown_slices=None, summary=None) -> dict:
    """保存一份冲突时被替换下来的快照（最多保留 3 份），给 RawLab 选择保留服务端版本时存本地冲突用。"""
    ver = _version_int(version, "version")
    state_json = _json_obj(state, "state")
    unk_json = _json_obj({} if unknown_slices is None else unknown_slices, "unknown_slices")
    summary_json = _parse_summary(summary)
    with store.tx() as c:
        file_row = _file(c, file_id)
        rows = _candidates(c, file_row["photo_id"], file_row["name"], file_row["fingerprint"])
        if not rows:
            raise ApiError("not_found", "这个文件还没有编辑记录", 404, {"file_id": file_id})
        snap_id = _save_snapshot(c, rows[0]["id"], ver, state_json, unk_json, summary_json)
        snap = c.execute("SELECT id, version, summary, created_at FROM u.edit_snapshots WHERE id=?", (snap_id,)).fetchone()
        return {"id": snap["id"], "version": snap["version"],
                "summary": None if snap["summary"] is None else json.loads(snap["summary"]),
                "created_at": snap["created_at"]}


def list_snapshots(conn, file_id: int) -> list[dict]:
    file_row = _file(conn, file_id)
    rows = _candidates(conn, file_row["photo_id"], file_row["name"], file_row["fingerprint"])
    if not rows:
        return []
    ids = [r["id"] for r in rows]
    snaps = conn.execute(
        f"""SELECT id, version, summary, created_at FROM u.edit_snapshots
            WHERE edit_id IN ({','.join('?' * len(ids))}) ORDER BY id DESC LIMIT ?""",
        [*ids, MAX_SNAPSHOTS]).fetchall()
    return [{"id": s["id"], "version": s["version"],
             "summary": None if s["summary"] is None else json.loads(s["summary"]),
             "created_at": s["created_at"]} for s in snaps]


def get_snapshot(conn, file_id: int, snapshot_id: int) -> dict:
    file_row = _file(conn, file_id)
    rows = _candidates(conn, file_row["photo_id"], file_row["name"], file_row["fingerprint"])
    if not rows:
        raise ApiError("not_found", "没有这份快照", 404, {"snapshot_id": snapshot_id})
    ids = [r["id"] for r in rows]
    snap = conn.execute(
        f"""SELECT id, version, state, unknown_slices, summary, created_at FROM u.edit_snapshots
            WHERE id=? AND edit_id IN ({','.join('?' * len(ids))})""",
        [snapshot_id, *ids]).fetchone()
    if snap is None:
        raise ApiError("not_found", "没有这份快照", 404, {"snapshot_id": snapshot_id})
    return {
        "id": snap["id"],
        "file_id": file_row["id"],
        "photo_id": file_row["photo_id"],
        "version": snap["version"],
        "state": json.loads(snap["state"]),
        "unknown_slices": json.loads(snap["unknown_slices"]),
        "summary": None if snap["summary"] is None else json.loads(snap["summary"]),
        "created_at": snap["created_at"],
    }


def _resolve_file_for_edit(conn, mark_id: int, file_name: str, fp: str | None):
    link = conn.execute("SELECT photo_id FROM u.links WHERE mark_id=?", (mark_id,)).fetchone()
    if link is None:
        return None
    files = conn.execute(
        """SELECT f.id, f.photo_id, f.name, c.fingerprint FROM files f
           LEFT JOIN contents c ON c.id=f.content_id WHERE f.photo_id=?""",
        (link["photo_id"],)).fetchall()
    if fp is not None:
        for f in files:
            if f["fingerprint"] == fp and f["name"] == file_name:
                return f
        for f in files:
            if f["fingerprint"] == fp:
                return f
    for f in files:
        if f["name"] == file_name:
            return f
    return None


def changes(conn, after: int = 0, limit: int = 100) -> dict:
    """按递增序号分页取 after 之后有变化的编辑记录。翻页途中被改过的会移到更高序号，后续页会再次拿到最新值，不漏不重。"""
    if after < 0:
        raise ApiError("invalid_parameter", "after 不能小于 0", details={"parameter": "after"})
    if not 1 <= limit <= MAX_CHANGES:
        raise ApiError("invalid_parameter", f"limit 应在 1~{MAX_CHANGES} 之间", details={"parameter": "limit"})
    rows = conn.execute(
        "SELECT * FROM u.edits WHERE seq > ? ORDER BY seq ASC LIMIT ?",
        (after, limit + 1)).fetchall()
    has_more, page = len(rows) > limit, rows[:limit]
    out = []
    for r in page:
        file_row = _resolve_file_for_edit(conn, r["mark_id"], r["file_name"], r["fingerprint"])
        out.append(_format(r, file_row, _snap_count(conn, [r["id"]])))
    return {
        "changes": out,
        "next_after": page[-1]["seq"] if page else after,
        "has_more": has_more,
        "latest_seq": _latest_seq(conn),
    }


def import_batch(store, items) -> tuple[dict, set[int]]:
    """首次批量导入本机已有编辑；松鸦里已有记录（含已清除的）一律不覆盖，返回导入与跳过清单。"""
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_IMPORT:
        raise ApiError("invalid_request", f"items 应为 1~{MAX_IMPORT} 条记录的列表", details={"field": "items"})
    parsed = []
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            raise ApiError("invalid_request", f"items[{i}] 应为 JSON 对象", details={"field": "items"})
        if unknown := set(item) - {"file_id", "state", "unknown_slices", "summary"}:
            raise ApiError("invalid_request", f"items[{i}] 不支持字段：{sorted(unknown)[0]}", details={"field": "items"})
        fid = item.get("file_id")
        if type(fid) is not int or not 0 < fid < 2 ** 63:
            raise ApiError("invalid_request", f"items[{i}].file_id 应为正整数", details={"field": "items"})
        parsed.append((fid, _json_obj(item.get("state"), "state"),
                       _json_obj({} if item.get("unknown_slices") is None else item.get("unknown_slices"), "unknown_slices"),
                       _parse_summary(item.get("summary"))))
    imported, skipped, touched = [], [], set()
    with store.tx() as c:
        t = now()
        for fid, state_json, unk_json, summary_json in parsed:
            file_row = c.execute(
                """SELECT f.id, f.photo_id, f.folder_id, f.rel_path, f.name, c.fingerprint
                   FROM files f LEFT JOIN contents c ON c.id=f.content_id WHERE f.id=?""", (fid,)).fetchone()
            if file_row is None:
                skipped.append({"file_id": fid, "photo_id": None, "reason": "not_found"})
                continue
            fp = _file_fp(c, file_row)
            existing = _candidates(c, file_row["photo_id"], file_row["name"], fp)
            if existing:
                top = existing[0]
                skipped.append({"file_id": fid, "photo_id": file_row["photo_id"], "reason": "exists",
                                "version": top["version"], "cleared": bool(top["cleared"])})
                continue
            mark_id = userdata.ensure_marks(store, c, [file_row["photo_id"]])[file_row["photo_id"]]
            seq = _next_seq(c)
            c.execute(
                """INSERT INTO u.edits(mark_id, file_name, fingerprint, version, seq, cleared, state, unknown_slices, summary, updated_at)
                   VALUES(?,?,?,?,?,0,?,?,?,?)""",
                (mark_id, file_row["name"], fp, 1, seq, state_json, unk_json, summary_json, t))
            imported.append({"file_id": fid, "photo_id": file_row["photo_id"], "version": 1, "seq": seq})
            touched.add(file_row["photo_id"])
    return {"imported": imported, "skipped": skipped}, touched


def lookup_files(conn, fingerprints) -> dict:
    """按内容指纹批量查照片和文件编号；命中的若是被折叠的重复照片，优先对应到主照片上的同一文件。"""
    if not isinstance(fingerprints, list) or not 1 <= len(fingerprints) <= MAX_LOOKUP:
        raise ApiError("invalid_request", f"fingerprints 应为 1~{MAX_LOOKUP} 个指纹的列表", details={"field": "fingerprints"})
    cleaned = []
    for fp in fingerprints:
        if not isinstance(fp, str) or not 1 <= len(fp.strip()) <= 128:
            raise ApiError("invalid_request", "fingerprints 里每一项都应为非空字符串", details={"field": "fingerprints"})
        cleaned.append(fp.strip())
    unique = list(dict.fromkeys(cleaned))
    matches: dict[str, list[dict]] = {fp: [] for fp in unique}
    rows = conn.execute(
        f"""SELECT c.fingerprint, c.id AS content_id, f.id AS file_id, f.photo_id, f.folder_id, f.rel_path, f.name,
                   f.kind, f.role, f.size, p.copy_of,
                   NOT EXISTS (SELECT 1 FROM folder_state fs WHERE fs.folder_id=f.folder_id AND fs.status='offline') AS online
            FROM contents c JOIN files f ON f.content_id=c.id JOIN photos p ON p.id=f.photo_id
            WHERE c.fingerprint IN ({','.join('?' * len(unique))})
            ORDER BY p.copy_of IS NOT NULL, online DESC, f.role='derivative', f.photo_id, f.id""",
        unique).fetchall()
    # 主照片上同内容的映射，便于把折叠副本的命中转到主照片
    main_by_key = {(r["photo_id"], r["content_id"]): r for r in rows if r["copy_of"] is None}
    seen: dict[str, set[int]] = defaultdict(set)
    for r in rows:
        target = main_by_key.get((r["copy_of"], r["content_id"]), r) if r["copy_of"] is not None else r
        if target["file_id"] in seen[r["fingerprint"]]:
            continue
        seen[r["fingerprint"]].add(target["file_id"])
        matches[r["fingerprint"]].append({
            "photo_id": target["photo_id"],
            "file_id": target["file_id"],
            "folder_id": target["folder_id"],
            "rel_path": target["rel_path"],
            "name": target["name"],
            "kind": target["kind"],
            "role": target["role"],
            "size": target["size"],
        })
    return {"matches": matches}


def for_photo(conn, photo_id: int) -> list[dict]:
    """照片详情用的手动编辑摘要列表（每个有未清除编辑的文件一条）。"""
    rows = conn.execute(
        """SELECT e.* FROM u.edits e JOIN u.links l ON l.mark_id=e.mark_id
           WHERE l.photo_id=? ORDER BY e.version DESC, e.seq DESC""",
        (photo_id,)).fetchall()
    if not rows:
        return []
    files = conn.execute(
        """SELECT f.id, f.photo_id, f.name, c.fingerprint FROM files f
           LEFT JOIN contents c ON c.id=f.content_id WHERE f.photo_id=?""",
        (photo_id,)).fetchall()
    winners: dict[tuple, tuple] = {}
    for r in rows:
        matched = None
        if r["fingerprint"]:
            matched = next((f for f in files if f["fingerprint"] == r["fingerprint"] and f["name"] == r["file_name"]), None) or \
                      next((f for f in files if f["fingerprint"] == r["fingerprint"]), None)
        if matched is None:
            matched = next((f for f in files if f["name"] == r["file_name"]), None)
        key = ("f", matched["id"]) if matched is not None else ("n", r["file_name"])
        if key not in winners:
            winners[key] = (r, matched)
    out = []
    for r, matched in winners.values():
        if r["cleared"]:
            continue
        file_fp = matched["fingerprint"] if matched is not None else None
        out.append({
            "file_id": matched["id"] if matched is not None else None,
            "file_name": matched["name"] if matched is not None else r["file_name"],
            "version": r["version"],
            "seq": r["seq"],
            "fingerprint": r["fingerprint"],
            "content_changed": bool(r["fingerprint"] and file_fp and r["fingerprint"] != file_fp),
            "summary": None if r["summary"] is None else json.loads(r["summary"]),
            "updated_at": r["updated_at"],
        })
    out.sort(key=lambda x: (x["updated_at"], x["seq"]), reverse=True)
    return out


def summary_texts(conn, photo_id: int | None = None) -> dict[int, str]:
    """把未清除编辑的摘要拼成搜索词（外观名、黑白、HDR、局部调整、裁切比例），供 search.refresh_texts 写入 texts。"""
    where, args = ("WHERE l.photo_id=?", (photo_id,)) if photo_id is not None else ("", ())
    rows = conn.execute(
        f"""SELECT l.photo_id, e.file_name, e.fingerprint, e.version, e.seq, e.cleared, e.summary
            FROM u.edits e JOIN u.links l ON l.mark_id=e.mark_id {where}
            ORDER BY l.photo_id, e.version DESC, e.seq DESC""",
        args).fetchall()
    if not rows:
        return {}
    by_photo: dict[int, list] = defaultdict(list)
    for r in rows:
        by_photo[r["photo_id"]].append(r)
    out: dict[int, str] = {}
    for pid, group in by_photo.items():
        # 按文件去重，只取每个文件版本最新的那条
        seen_names, seen_fps, tokens = set(), set(), []
        for r in group:
            if r["file_name"] in seen_names or (r["fingerprint"] and r["fingerprint"] in seen_fps):
                continue
            seen_names.add(r["file_name"])
            if r["fingerprint"]:
                seen_fps.add(r["fingerprint"])
            if r["cleared"] or not r["summary"]:
                continue
            s = json.loads(r["summary"])
            if s.get("look"):
                tokens.append(s["look"])
            if s.get("monochrome"):
                tokens.append("黑白 monochrome")
            if s.get("hdr"):
                tokens.append("hdr")
            if s.get("local_adjustments"):
                tokens.append("局部调整 local")
            if s.get("crop_aspect"):
                tokens.append(s["crop_aspect"])
        if tokens:
            out[pid] = " ".join(tokens)
    return out


def relink(c) -> None:
    """文件改名或搬动后，凭内容指纹把 edits.file_name 更新为现在的名字；内容变了时保留原指纹，留给 RawLab 提示用户。"""
    rows = c.execute(
        """SELECT e.id, e.mark_id, e.file_name, e.fingerprint, l.photo_id
           FROM u.edits e JOIN u.links l ON l.mark_id=e.mark_id""").fetchall()
    if not rows:
        return
    pids = sorted({r["photo_id"] for r in rows})
    by_photo: dict[int, list] = defaultdict(list)
    for f in c.execute(
        f"""SELECT f.photo_id, f.name, c.fingerprint FROM files f
            LEFT JOIN contents c ON c.id=f.content_id WHERE f.photo_id IN ({','.join('?' * len(pids))})""",
        pids):
        by_photo[f["photo_id"]].append(f)
    for r in rows:
        files = by_photo.get(r["photo_id"])
        if not files:
            continue
        if any(f["name"] == r["file_name"] and (r["fingerprint"] is None or f["fingerprint"] == r["fingerprint"]) for f in files):
            if r["fingerprint"] is None:
                matched = next((f for f in files if f["name"] == r["file_name"] and f["fingerprint"]), None)
                if matched:
                    c.execute("UPDATE u.edits SET fingerprint=? WHERE id=?", (matched["fingerprint"], r["id"]))
            continue
        if r["fingerprint"]:
            by_fp = [f for f in files if f["fingerprint"] == r["fingerprint"]]
            if by_fp and by_fp[0]["name"] != r["file_name"]:
                new_name = by_fp[0]["name"]
                clash = c.execute("SELECT 1 FROM u.edits WHERE mark_id=? AND file_name=? AND id<>?",
                                  (r["mark_id"], new_name, r["id"])).fetchone()
                if not clash:
                    c.execute("UPDATE u.edits SET file_name=? WHERE id=?", (new_name, r["id"]))
