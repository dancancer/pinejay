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

MAX_SNAPSHOTS, MAX_IMPORT, MAX_LOOKUP, MAX_CHANGES = 3, 500, 1000, 500
SUMMARY_FIELDS = {"look", "monochrome", "hdr", "local_adjustments", "crop_aspect"}
FILE_COLS = "SELECT f.id, f.photo_id, f.folder_id, f.rel_path, f.name, f.kind, f.role, f.size, c.fingerprint FROM files f LEFT JOIN contents c ON c.id=f.content_id"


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


def _epoch_str(value) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ApiError("invalid_request", "expected_epoch 应为非空字符串", details={"field": "expected_epoch"})
    return value.strip()


def _epoch(conn) -> str:
    return conn.execute("SELECT value FROM u.kv WHERE key='edits_epoch'").fetchone()[0]


def _next_seq(c) -> int:
    row = c.execute("SELECT CAST(value AS INTEGER) FROM u.kv WHERE key='edit_seq'").fetchone()
    seq = (row[0] if row else 0) + 1
    c.execute("INSERT OR REPLACE INTO u.kv(key, value) VALUES('edit_seq', ?)", (str(seq),))
    return seq


def _latest_seq(conn) -> int:
    row = conn.execute("SELECT CAST(value AS INTEGER) FROM u.kv WHERE key='edit_seq'").fetchone()
    return row[0] if row else 0


# ---------- 文件与编辑的统一对应规则 ----------

def _match_file(edit, files):
    """把一条编辑对应到照片里的具体文件：先认同名同指纹，再认同指纹（改名），最后认同名（原地改内容）。"""
    fp, name = edit["fingerprint"], edit["file_name"]
    if fp:
        return next((f for f in files if f["fingerprint"] == fp and f["name"] == name), None) or \
               next((f for f in files if f["fingerprint"] == fp), None) or \
               next((f for f in files if f["name"] == name), None)
    return next((f for f in files if f["name"] == name), None)


def _group_by_file(files, edit_rows) -> list[tuple]:
    """按具体文件分组（edit_rows 已按 version DESC, seq DESC 排好），每组返回 (文件或 None, [编辑...])。"""
    groups: dict[tuple, tuple] = {}
    for r in edit_rows:
        f = _match_file(r, files)
        key = ("id", f["id"]) if f is not None else ("name", r["file_name"])
        groups.setdefault(key, (f, []))[1].append(r)
    return list(groups.values())


def _photo_files(conn, photo_id: int) -> list:
    return conn.execute(f"{FILE_COLS} WHERE f.photo_id=?", (photo_id,)).fetchall()


def _photo_edit_rows(conn, photo_id: int) -> list:
    return conn.execute(
        "SELECT e.* FROM u.edits e JOIN u.links l ON l.mark_id=e.mark_id WHERE l.photo_id=? ORDER BY e.version DESC, e.seq DESC",
        (photo_id,)).fetchall()


def _file(conn, file_id: int):
    row = conn.execute(f"{FILE_COLS} WHERE f.id=?", (file_id,)).fetchone()
    if row is None:
        raise ApiError("not_found", f"没有编号 {file_id} 的文件", 404, {"file_id": file_id})
    return row


def _file_fp(c, file_row) -> str | None:
    if file_row["fingerprint"] is not None:
        return file_row["fingerprint"]
    folder = c.execute("SELECT path FROM u.folders WHERE id=?", (file_row["folder_id"],)).fetchone()
    try:
        return fingerprint(Path(folder[0]) / file_row["rel_path"]) if folder else None
    except OSError:
        return None


def _file_edits(conn, file_row, fp: str | None = None) -> list:
    """用统一分组规则取这个文件的全部候选编辑（版本最新的排第一）。"""
    files = _photo_files(conn, file_row["photo_id"])
    if fp is not None and file_row["fingerprint"] is None:
        files = [dict(f, fingerprint=fp) if f["id"] == file_row["id"] else f for f in files]
    for matched, rows in _group_by_file(files, _photo_edit_rows(conn, file_row["photo_id"])):
        if matched is not None and matched["id"] == file_row["id"]:
            return rows
    return []


def _snap_count(conn, edit_ids: list[int]) -> int:
    if not edit_ids:
        return 0
    return conn.execute(
        f"SELECT COUNT(*) FROM u.edit_snapshots WHERE edit_id IN ({','.join('?' * len(edit_ids))})", edit_ids).fetchone()[0]


def _save_snapshot(c, edit_id: int, version: int, state_json: str, unk_json: str, summary_json: str | None) -> int:
    snap_id = c.execute(
        "INSERT INTO u.edit_snapshots(edit_id, version, state, unknown_slices, summary, created_at) VALUES(?,?,?,?,?,?)",
        (edit_id, version, state_json, unk_json, summary_json, now())).lastrowid
    c.execute(
        "DELETE FROM u.edit_snapshots WHERE edit_id=? AND id NOT IN (SELECT id FROM u.edit_snapshots WHERE edit_id=? ORDER BY id DESC LIMIT ?)",
        (edit_id, edit_id, MAX_SNAPSHOTS))
    return snap_id


def _format(row, file_row, snap_count: int, epoch: str) -> dict:
    if row is None:
        return {"epoch": epoch, "file_id": file_row["id"], "photo_id": file_row["photo_id"], "file_name": file_row["name"],
                "fingerprint": file_row["fingerprint"], "file_fingerprint": file_row["fingerprint"], "content_changed": False,
                "version": 0, "seq": 0, "cleared": False, "state": None, "unknown_slices": None, "summary": None,
                "updated_at": None, "snapshots": 0}
    cleared, file_fp = bool(row["cleared"]), file_row["fingerprint"] if file_row is not None else None
    return {"epoch": epoch, "file_id": file_row["id"] if file_row is not None else None,
            "photo_id": file_row["photo_id"] if file_row is not None else None,
            "file_name": file_row["name"] if file_row is not None else row["file_name"],
            "fingerprint": row["fingerprint"], "file_fingerprint": file_fp,
            "content_changed": bool(row["fingerprint"] and file_fp and row["fingerprint"] != file_fp),
            "version": row["version"], "seq": row["seq"], "cleared": cleared,
            "state": None if cleared else json.loads(row["state"]),
            "unknown_slices": None if cleared else json.loads(row["unknown_slices"]),
            "summary": None if cleared or row["summary"] is None else json.loads(row["summary"]),
            "updated_at": row["updated_at"], "snapshots": snap_count}


def _current(conn, file_row, rows: list) -> dict:
    epoch = _epoch(conn)
    return _format(rows[0], file_row, _snap_count(conn, [r["id"] for r in rows]), epoch) if rows else _format(None, file_row, 0, epoch)


def _guard(c, file_row, rows: list, expected_version: int, expected_epoch: str | None) -> int:
    epoch = _epoch(c)
    if expected_epoch is not None and expected_epoch != epoch:
        raise ApiError("conflict", "图库已从备份恢复或重建，请先重新同步编辑记录", 409,
                       {"reason": "epoch_changed", "epoch": epoch, "current": _current(c, file_row, rows)})
    current_ver = rows[0]["version"] if rows else 0
    if expected_version != current_ver:
        raise ApiError("conflict", "这份编辑已被其他设备更新，请先取最新版本", 409,
                       {"reason": "version_mismatch", "epoch": epoch, "current": _current(c, file_row, rows)})
    return current_ver


# ---------- 读写、清除与快照 ----------

def get(conn, file_id: int) -> dict:
    file_row = _file(conn, file_id)
    return _current(conn, file_row, _file_edits(conn, file_row))


def put(store, file_id: int, expected_version, state, unknown_slices=None, summary=None,
        save_snapshot: bool = False, expected_epoch=None) -> tuple[dict, int]:
    expected, exp_epoch = _version_int(expected_version), _epoch_str(expected_epoch)
    state_json, unk_json = _json_obj(state, "state"), _json_obj({} if unknown_slices is None else unknown_slices, "unknown_slices")
    summary_json = _parse_summary(summary)
    if type(save_snapshot) is not bool:
        raise ApiError("invalid_request", "save_snapshot 应为 true 或 false", details={"field": "save_snapshot"})
    with store.tx() as c:
        file_row = _file(c, file_id)
        fp = _file_fp(c, file_row)
        rows = _file_edits(c, file_row, fp)
        current_ver = _guard(c, file_row, rows, expected, exp_epoch)
        t, seq = now(), _next_seq(c)
        if rows:
            winner = rows[0]
            if save_snapshot and not winner["cleared"] and winner["state"] is not None:
                _save_snapshot(c, winner["id"], winner["version"], winner["state"], winner["unknown_slices"], winner["summary"])
            new_name = file_row["name"]
            if new_name != winner["file_name"] and c.execute(
                    "SELECT 1 FROM u.edits WHERE mark_id=? AND file_name=? AND id<>?", (winner["mark_id"], new_name, winner["id"])).fetchone():
                new_name = winner["file_name"]
            c.execute("UPDATE u.edits SET file_name=?, fingerprint=?, version=?, seq=?, cleared=0, state=?, unknown_slices=?, summary=?, updated_at=? WHERE id=?",
                      (new_name, fp, current_ver + 1, seq, state_json, unk_json, summary_json, t, winner["id"]))
        else:
            mark_id = userdata.ensure_marks(store, c, [file_row["photo_id"]])[file_row["photo_id"]]
            c.execute("INSERT INTO u.edits(mark_id, file_name, fingerprint, version, seq, cleared, state, unknown_slices, summary, updated_at) VALUES(?,?,?,?,?,0,?,?,?,?)",
                      (mark_id, file_row["name"], fp, 1, seq, state_json, unk_json, summary_json, t))
        return _current(c, file_row, _file_edits(c, file_row, fp)), file_row["photo_id"]


def clear(store, file_id: int, expected_version, save_snapshot: bool = False, expected_epoch=None) -> tuple[dict, int]:
    expected, exp_epoch = _version_int(expected_version), _epoch_str(expected_epoch)
    if type(save_snapshot) is not bool:
        raise ApiError("invalid_request", "save_snapshot 应为 true 或 false", details={"field": "save_snapshot"})
    with store.tx() as c:
        file_row = _file(c, file_id)
        fp = _file_fp(c, file_row)
        rows = _file_edits(c, file_row, fp)
        current_ver = _guard(c, file_row, rows, expected, exp_epoch)
        new_ver, t = current_ver + 1, now()
        if rows:
            winner = rows[0]
            if save_snapshot and not winner["cleared"] and winner["state"] is not None:
                _save_snapshot(c, winner["id"], winner["version"], winner["state"], winner["unknown_slices"], winner["summary"])
            for r in reversed(rows):
                c.execute("UPDATE u.edits SET version=?, seq=?, cleared=1, state=NULL, unknown_slices=NULL, summary=NULL, updated_at=? WHERE id=?",
                          (new_ver, _next_seq(c), t, r["id"]))
        else:
            mark_id = userdata.ensure_marks(store, c, [file_row["photo_id"]])[file_row["photo_id"]]
            c.execute("INSERT INTO u.edits(mark_id, file_name, fingerprint, version, seq, cleared, state, unknown_slices, summary, updated_at) VALUES(?,?,?,?,?,1,NULL,NULL,NULL,?)",
                      (mark_id, file_row["name"], fp, new_ver, _next_seq(c), t))
        return _current(c, file_row, _file_edits(c, file_row, fp)), file_row["photo_id"]


def _snap_meta(s) -> dict:
    return {"id": s["id"], "version": s["version"], "summary": None if s["summary"] is None else json.loads(s["summary"]), "created_at": s["created_at"]}


def add_snapshot(store, file_id: int, version, state, unknown_slices=None, summary=None) -> dict:
    ver, state_json = _version_int(version, "version"), _json_obj(state, "state")
    unk_json, summary_json = _json_obj({} if unknown_slices is None else unknown_slices, "unknown_slices"), _parse_summary(summary)
    with store.tx() as c:
        rows = _file_edits(c, _file(c, file_id))
        if not rows:
            raise ApiError("not_found", "这个文件还没有编辑记录", 404, {"file_id": file_id})
        snap_id = _save_snapshot(c, rows[0]["id"], ver, state_json, unk_json, summary_json)
        return _snap_meta(c.execute("SELECT id, version, summary, created_at FROM u.edit_snapshots WHERE id=?", (snap_id,)).fetchone())


def list_snapshots(conn, file_id: int) -> list[dict]:
    rows = _file_edits(conn, _file(conn, file_id))
    if not rows:
        return []
    ids = [r["id"] for r in rows]
    snaps = conn.execute(
        f"SELECT id, version, summary, created_at FROM u.edit_snapshots WHERE edit_id IN ({','.join('?' * len(ids))}) ORDER BY id DESC LIMIT ?",
        [*ids, MAX_SNAPSHOTS]).fetchall()
    return [_snap_meta(s) for s in snaps]


def get_snapshot(conn, file_id: int, snapshot_id: int) -> dict:
    file_row = _file(conn, file_id)
    rows = _file_edits(conn, file_row)
    ids = [r["id"] for r in rows]
    snap = conn.execute(
        f"SELECT id, version, state, unknown_slices, summary, created_at FROM u.edit_snapshots WHERE id=? AND edit_id IN ({','.join('?' * len(ids))})",
        [snapshot_id, *ids]).fetchone() if ids else None
    if snap is None:
        raise ApiError("not_found", "没有这份快照", 404, {"snapshot_id": snapshot_id})
    return {**_snap_meta(snap), "file_id": file_row["id"], "photo_id": file_row["photo_id"],
            "state": json.loads(snap["state"]), "unknown_slices": json.loads(snap["unknown_slices"])}


# ---------- 增量同步、首次导入与指纹查找 ----------

def changes(conn, after: int = 0, limit: int = 100) -> dict:
    if after < 0:
        raise ApiError("invalid_parameter", "after 不能小于 0", details={"parameter": "after"})
    if not 1 <= limit <= MAX_CHANGES:
        raise ApiError("invalid_parameter", f"limit 应在 1~{MAX_CHANGES} 之间", details={"parameter": "limit"})
    epoch = _epoch(conn)
    rows = conn.execute(
        "SELECT e.*, l.photo_id AS linked_photo_id FROM u.edits e LEFT JOIN u.links l ON l.mark_id=e.mark_id WHERE e.seq > ? ORDER BY e.seq ASC LIMIT ?",
        (after, limit + 1)).fetchall()
    has_more, page = len(rows) > limit, rows[:limit]
    files_cache: dict[int, list] = {}
    out = []
    for r in page:
        pid = r["linked_photo_id"]
        if pid is not None and pid not in files_cache:
            files_cache[pid] = _photo_files(conn, pid)
        out.append(_format(r, _match_file(r, files_cache[pid]) if pid is not None else None, _snap_count(conn, [r["id"]]), epoch))
    return {"epoch": epoch, "changes": out, "next_after": page[-1]["seq"] if page else after,
            "has_more": has_more, "latest_seq": _latest_seq(conn)}


def import_batch(store, items) -> tuple[dict, set[int]]:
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
            file_row = c.execute(f"{FILE_COLS} WHERE f.id=?", (fid,)).fetchone()
            if file_row is None:
                skipped.append({"file_id": fid, "photo_id": None, "reason": "not_found"})
                continue
            fp = _file_fp(c, file_row)
            if existing := _file_edits(c, file_row, fp):
                skipped.append({"file_id": fid, "photo_id": file_row["photo_id"], "reason": "exists",
                                "version": existing[0]["version"], "cleared": bool(existing[0]["cleared"])})
                continue
            mark_id = userdata.ensure_marks(store, c, [file_row["photo_id"]])[file_row["photo_id"]]
            seq = _next_seq(c)
            c.execute("INSERT INTO u.edits(mark_id, file_name, fingerprint, version, seq, cleared, state, unknown_slices, summary, updated_at) VALUES(?,?,?,?,?,0,?,?,?,?)",
                      (mark_id, file_row["name"], fp, 1, seq, state_json, unk_json, summary_json, t))
            imported.append({"file_id": fid, "photo_id": file_row["photo_id"], "version": 1, "seq": seq})
            touched.add(file_row["photo_id"])
    return {"imported": imported, "skipped": skipped}, touched


def lookup_files(conn, fingerprints) -> dict:
    if not isinstance(fingerprints, list) or not 1 <= len(fingerprints) <= MAX_LOOKUP:
        raise ApiError("invalid_request", f"fingerprints 应为 1~{MAX_LOOKUP} 个指纹的列表", details={"field": "fingerprints"})
    cleaned = []
    for fp in fingerprints:
        if not isinstance(fp, str) or not 1 <= len(fp.strip()) <= 128:
            raise ApiError("invalid_request", "fingerprints 里每一项都应为非空字符串", details={"field": "fingerprints"})
        cleaned.append(fp.strip())
    unique = list(dict.fromkeys(cleaned))
    matches, rows = {fp: [] for fp in unique}, []
    for i in range(0, len(unique), 500):
        chunk = unique[i:i + 500]
        rows.extend(conn.execute(
            f"""SELECT c.fingerprint, c.id AS content_id, f.id AS file_id, f.photo_id, f.folder_id, f.rel_path, f.name,
                       f.kind, f.role, f.size, p.copy_of,
                       NOT EXISTS (SELECT 1 FROM folder_state fs WHERE fs.folder_id=f.folder_id AND fs.status='offline') AS online
                FROM contents c JOIN files f ON f.content_id=c.id JOIN photos p ON p.id=f.photo_id
                WHERE c.fingerprint IN ({','.join('?' * len(chunk))})
                ORDER BY p.copy_of IS NOT NULL, online DESC, f.role='derivative', f.photo_id, f.id""", chunk).fetchall())
    main_by_key = {(r["photo_id"], r["content_id"]): r for r in rows if r["copy_of"] is None}
    seen: dict[str, set[int]] = defaultdict(set)
    for r in rows:
        target = main_by_key.get((r["copy_of"], r["content_id"]), r) if r["copy_of"] is not None else r
        if target["file_id"] in seen[r["fingerprint"]]:
            continue
        seen[r["fingerprint"]].add(target["file_id"])
        matches[r["fingerprint"]].append({k: target[k] for k in ("photo_id", "file_id", "folder_id", "rel_path", "name", "kind", "role", "size")})
    return {"matches": matches}


# ---------- 照片详情、搜索词与重连 ----------

def for_photo(conn, photo_id: int) -> list[dict]:
    edit_rows = _photo_edit_rows(conn, photo_id)
    if not edit_rows:
        return []
    out = []
    for matched, group in _group_by_file(_photo_files(conn, photo_id), edit_rows):
        r = group[0]
        if r["cleared"]:
            continue
        file_fp = matched["fingerprint"] if matched is not None else None
        out.append({"file_id": matched["id"] if matched is not None else None,
                    "file_name": matched["name"] if matched is not None else r["file_name"],
                    "version": r["version"], "seq": r["seq"], "fingerprint": r["fingerprint"],
                    "content_changed": bool(r["fingerprint"] and file_fp and r["fingerprint"] != file_fp),
                    "summary": None if r["summary"] is None else json.loads(r["summary"]), "updated_at": r["updated_at"]})
    out.sort(key=lambda x: (x["updated_at"], x["seq"]), reverse=True)
    return out


def _summary_words(summary_json: str | None) -> list[str]:
    if not summary_json:
        return []
    s = json.loads(summary_json)
    return [w for w in (s.get("look"), "黑白 monochrome" if s.get("monochrome") else None,
                        "hdr" if s.get("hdr") else None, "局部调整 local" if s.get("local_adjustments") else None,
                        s.get("crop_aspect")) if w]


def summary_texts(conn, photo_id: int | None = None) -> dict[int, str]:
    """把未清除编辑的摘要拼成搜索词，供 search.refresh_texts 写入 texts。"""
    where, args = ("WHERE l.photo_id=?", (photo_id,)) if photo_id is not None else ("", ())
    rows = conn.execute(
        f"SELECT l.photo_id, e.file_name, e.fingerprint, e.version, e.seq, e.cleared, e.summary "
        f"FROM u.edits e JOIN u.links l ON l.mark_id=e.mark_id {where} ORDER BY l.photo_id, e.version DESC, e.seq DESC",
        args).fetchall()
    if not rows:
        return {}
    by_photo: dict[int, list] = defaultdict(list)
    for r in rows:
        by_photo[r["photo_id"]].append(r)
    files_by_photo: dict[int, list] = defaultdict(list)
    if any(len(g) > 1 for g in by_photo.values()):
        sub = f"SELECT l.photo_id FROM u.edits e JOIN u.links l ON l.mark_id=e.mark_id {where} GROUP BY l.photo_id HAVING COUNT(*) > 1"
        for f in conn.execute(f"SELECT f.photo_id, f.id, f.name, c.fingerprint FROM files f LEFT JOIN contents c ON c.id=f.content_id WHERE f.photo_id IN ({sub})", args):
            files_by_photo[f["photo_id"]].append(f)
    out: dict[int, str] = {}
    for pid, group in by_photo.items():
        winners = [group[0]] if len(group) == 1 else [g[0] for _, g in _group_by_file(files_by_photo.get(pid, ()), group)]
        if words := [w for r in winners if not r["cleared"] for w in _summary_words(r["summary"])]:
            out[pid] = " ".join(words)
    return out


def relink(c) -> None:
    """只检查当前未能按“文件名+指纹”精确对上的编辑；改名时更新 file_name，原地改内容时保留原指纹。"""
    unmatched = """e.fingerprint IS NULL OR NOT EXISTS (
        SELECT 1 FROM files f JOIN contents c ON c.id=f.content_id
        WHERE f.photo_id=l.photo_id AND f.name=e.file_name AND c.fingerprint=e.fingerprint)"""
    rows = c.execute(f"SELECT e.id, e.mark_id, e.file_name, e.fingerprint, l.photo_id FROM u.edits e JOIN u.links l ON l.mark_id=e.mark_id WHERE {unmatched}").fetchall()
    if not rows:
        return
    by_photo: dict[int, list] = defaultdict(list)
    for f in c.execute(
        f"SELECT f.photo_id, f.id, f.name, c.fingerprint FROM files f LEFT JOIN contents c ON c.id=f.content_id "
        f"WHERE f.photo_id IN (SELECT DISTINCT l.photo_id FROM u.edits e JOIN u.links l ON l.mark_id=e.mark_id WHERE {unmatched})"):
        by_photo[f["photo_id"]].append(f)
    for r in rows:
        matched = _match_file(r, by_photo.get(r["photo_id"], ()))
        if matched is None:
            continue
        if r["fingerprint"] is None and matched["fingerprint"] is not None:
            c.execute("UPDATE u.edits SET fingerprint=? WHERE id=?", (matched["fingerprint"], r["id"]))
        elif r["fingerprint"] and matched["fingerprint"] == r["fingerprint"] and matched["name"] != r["file_name"]:
            if not c.execute("SELECT 1 FROM u.edits WHERE mark_id=? AND file_name=? AND id<>?", (r["mark_id"], matched["name"], r["id"])).fetchone():
                c.execute("UPDATE u.edits SET file_name=? WHERE id=?", (matched["name"], r["id"]))
