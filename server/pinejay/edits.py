"""RawLab 编辑参数的存储、冲突快照、增量同步和指纹查找。

编辑记录保存在 user.db 的 edits 表里，按“标记编号 + 文件名 + 内容指纹”认具体文件（同一张照片可以同时有
RAW、JPEG 和增强 DNG 的独立编辑）。哪条编辑对现存文件生效统一由 _resolve_photo 算出并落到 live 列，
搜索筛选、照片详情、摘要词和 GET /files/{id}/edit 保持同一口径。
"""
import json
from collections import defaultdict
from pathlib import Path

from . import userdata
from .content import fingerprint
from .errors import ApiError
from .store import now

MAX_SNAPSHOTS, MAX_IMPORT, MAX_LOOKUP, MAX_CHANGES = 3, 500, 1000, 500
MAX_EDIT_BYTES = 2 * 1024 * 1024  # 单条编辑（state + unknown_slices）上限 2 MB，防止单条撑大 user.db 备份
SUMMARY_FIELDS = {"look", "monochrome", "hdr", "local_adjustments", "crop_aspect"}
FILE_COLS = "SELECT f.id, f.photo_id, f.folder_id, f.rel_path, f.name, f.kind, f.role, f.size, c.fingerprint FROM files f LEFT JOIN contents c ON c.id=f.content_id"


def _json_obj(value, name: str) -> str:
    if not isinstance(value, dict):
        raise ApiError("invalid_request", f"{name} 应为 JSON 对象", details={"field": name})
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _check_size(state_json: str, unk_json: str) -> None:
    if len(state_json.encode("utf-8")) + len(unk_json.encode("utf-8")) > MAX_EDIT_BYTES:
        raise ApiError("request_too_large", "单条编辑数据不能超过 2 MB", 413)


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


def _req_fp(value, field: str = "fingerprint") -> str:
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 128:
        raise ApiError("invalid_request", f"{field} 应为非空指纹字符串", details={"field": field})
    return value.strip()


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


# ---------- 唯一的文件-编辑对应与 live 计算 ----------

def _resolve_photo(files, edit_rows) -> tuple[dict[int, list], dict[int, object], set[int]]:
    """把一张照片的现存文件和编辑记录对应起来（edit_rows 已按 version DESC, seq DESC 排好）。

    规则：
    1. 指纹对得上现存文件的编辑先认领（同指纹多个文件时优先精确同名、再忽略大小写、再按文件编号）。
    2. 剩下的现存文件，才按文件名认领那些指纹在这张照片里对不上任何现存文件的编辑；先精确比较，再忽略大小写。
    3. 同一文件有多条时取版本最大、序号最大的；未清除的那条记为 live=1。
    4. 没对上现存文件的编辑原样保留但 live=0，文件回来后自动恢复。
    """
    by_id = {f["id"]: f for f in files}
    groups: dict[int, list] = {}
    if not files or not edit_rows:
        return groups, by_id, set()
    present_fps = {f["fingerprint"] for f in files if f["fingerprint"] is not None}
    unmatched = []
    for e in edit_rows:
        fp = e["fingerprint"]
        if fp is not None and fp in present_fps:
            cands = [f for f in files if f["fingerprint"] == fp]
            name, fold = e["file_name"], e["file_name"].casefold()
            target = next((f for f in cands if f["name"] == name), None) or \
                     next((f for f in cands if f["name"].casefold() == fold), None) or cands[0]
            groups.setdefault(target["id"], []).append(e)
        else:
            unmatched.append(e)
    unclaimed = [f for f in files if f["id"] not in groups]
    if unclaimed and unmatched:
        exact = {f["name"]: f for f in unclaimed}
        rest = []
        for e in unmatched:
            if (target := exact.get(e["file_name"])) is not None:
                groups.setdefault(target["id"], []).append(e)
            else:
                rest.append(e)
        unclaimed = [f for f in unclaimed if f["id"] not in groups]
        if unclaimed and rest:
            ci: dict[str, object] = {}
            for f in unclaimed:
                ci.setdefault(f["name"].casefold(), f)
            for e in rest:
                if (target := ci.get(e["file_name"].casefold())) is not None:
                    groups.setdefault(target["id"], []).append(e)
    live_ids = {rows[0]["id"] for rows in groups.values() if not rows[0]["cleared"]}
    return groups, by_id, live_ids


def _sync_live(c, photo_ids, fp_overrides: dict[int, str] | None = None) -> None:
    """只把 live 发生变化的记录写回数据库，没变的不写。"""
    ids = list(dict.fromkeys(photo_ids))
    if not ids:
        return
    updates: list[tuple[int, int]] = []
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        ph = ",".join("?" * len(chunk))
        files_by_photo: dict[int, list] = defaultdict(list)
        for f in c.execute(
            f"SELECT f.photo_id, f.id, f.name, c.fingerprint FROM files f LEFT JOIN contents c ON c.id=f.content_id "
            f"WHERE f.photo_id IN ({ph}) ORDER BY f.photo_id, f.id", chunk):
            if fp_overrides and f["fingerprint"] is None and f["id"] in fp_overrides:
                f = dict(f, fingerprint=fp_overrides[f["id"]])
            files_by_photo[f["photo_id"]].append(f)
        edits_by_photo: dict[int, list] = defaultdict(list)
        for e in c.execute(
            f"SELECT l.photo_id, e.id, e.file_name, e.fingerprint, e.version, e.seq, e.cleared, e.live "
            f"FROM u.edits e JOIN u.links l ON l.mark_id=e.mark_id WHERE l.photo_id IN ({ph}) "
            f"ORDER BY l.photo_id, e.version DESC, e.seq DESC", chunk):
            edits_by_photo[e["photo_id"]].append(e)
        for pid in chunk:
            rows = edits_by_photo.get(pid)
            if not rows:
                continue
            _, _, live_ids = _resolve_photo(files_by_photo.get(pid, ()), rows)
            for e in rows:
                want = 1 if e["id"] in live_ids else 0
                if e["live"] != want:
                    updates.append((want, e["id"]))
    if updates:
        c.executemany("UPDATE u.edits SET live=? WHERE id=?", updates)


def _photo_files(conn, photo_id: int) -> list:
    return conn.execute(f"{FILE_COLS} WHERE f.photo_id=? ORDER BY f.id", (photo_id,)).fetchall()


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


def _check_fp(c, file_row, given_fp: str) -> str:
    """写、清除、存快照和导入前必须核对指纹，防止 file_id 复用或重建重排后写错照片。"""
    fp = _file_fp(c, file_row)
    if fp is None or fp != given_fp:
        raise ApiError("conflict", "这个编号现在对应的文件内容已变，请先按指纹重新查找", 409,
                       {"reason": "file_changed", "file_id": file_row["id"], "fingerprint": fp})
    return fp


def _file_edits(conn, file_row, fp: str | None = None) -> list:
    """用 _resolve_photo 取这个文件的全部候选编辑（版本最新的排第一）。"""
    files = _photo_files(conn, file_row["photo_id"])
    if fp is not None and file_row["fingerprint"] is None:
        files = [dict(f, fingerprint=fp) if f["id"] == file_row["id"] else f for f in files]
    groups, _, _ = _resolve_photo(files, _photo_edit_rows(conn, file_row["photo_id"]))
    return groups.get(file_row["id"], [])


def _photo_marks(store, c, photo_id: int) -> list[int]:
    """返回这张照片在 u.links 里的全部标记；还没有标记时新建一份。"""
    marks = [r[0] for r in c.execute("SELECT mark_id FROM u.links WHERE photo_id=? ORDER BY mark_id", (photo_id,))]
    return marks if marks else [userdata.ensure_marks(store, c, [photo_id])[photo_id]]


def _snap_count(conn, edit_ids: list[int]) -> int:
    if not edit_ids:
        return 0
    n = conn.execute(
        f"SELECT COUNT(*) FROM u.edit_snapshots WHERE edit_id IN ({','.join('?' * len(edit_ids))})", edit_ids).fetchone()[0]
    return min(n, MAX_SNAPSHOTS)


def _save_snapshot(c, edit_id: int, all_edit_ids: list[int], version: int,
                   state_json: str, unk_json: str, summary_json: str | None) -> int:
    snap_id = c.execute(
        "INSERT INTO u.edit_snapshots(edit_id, version, state, unknown_slices, summary, created_at) VALUES(?,?,?,?,?,?)",
        (edit_id, version, state_json, unk_json, summary_json, now())).lastrowid
    ids = list(dict.fromkeys([edit_id, *all_edit_ids]))
    ph = ",".join("?" * len(ids))
    c.execute(
        f"DELETE FROM u.edit_snapshots WHERE edit_id IN ({ph}) AND id NOT IN "
        f"(SELECT id FROM u.edit_snapshots WHERE edit_id IN ({ph}) ORDER BY id DESC LIMIT ?)",
        [*ids, *ids, MAX_SNAPSHOTS])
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


def put(store, file_id: int, expected_version, fingerprint, state, unknown_slices=None, summary=None,
        save_snapshot: bool = False, expected_epoch=None) -> tuple[dict, int]:
    expected, exp_epoch, given_fp = _version_int(expected_version), _epoch_str(expected_epoch), _req_fp(fingerprint)
    state_json, unk_json = _json_obj(state, "state"), _json_obj({} if unknown_slices is None else unknown_slices, "unknown_slices")
    _check_size(state_json, unk_json)
    summary_json = _parse_summary(summary)
    if type(save_snapshot) is not bool:
        raise ApiError("invalid_request", "save_snapshot 应为 true 或 false", details={"field": "save_snapshot"})
    with store.tx() as c:
        file_row = _file(c, file_id)
        fp = _check_fp(c, file_row, given_fp)
        rows = _file_edits(c, file_row, fp)
        current_ver = _guard(c, file_row, rows, expected, exp_epoch)
        new_ver, t = current_ver + 1, now()
        if rows:
            winner = rows[0]
            if save_snapshot and not winner["cleared"] and winner["state"] is not None:
                _save_snapshot(c, winner["id"], [r["id"] for r in rows], winner["version"], winner["state"], winner["unknown_slices"], winner["summary"])
        # 照片连着几份标记时全部一起写，这样外接盘接回、标记分开后哪边都不会退回旧版本
        by_mark = defaultdict(list)
        for r in rows:
            by_mark[r["mark_id"]].append(r)
        for mid in _photo_marks(store, c, file_row["photo_id"]):
            seq = _next_seq(c)
            if mrows := by_mark.get(mid):
                c.execute(
                    "UPDATE u.edits SET file_name=?, fingerprint=?, version=?, seq=?, cleared=0, state=?, unknown_slices=?, summary=?, updated_at=? WHERE id=?",
                    (file_row["name"], fp, new_ver, seq, state_json, unk_json, summary_json, t, mrows[0]["id"]))
            else:
                c.execute(
                    "INSERT INTO u.edits(mark_id, file_name, fingerprint, version, seq, cleared, live, state, unknown_slices, summary, updated_at) VALUES(?,?,?,?,?,0,0,?,?,?,?)",
                    (mid, file_row["name"], fp, new_ver, seq, state_json, unk_json, summary_json, t))
        _sync_live(c, [file_row["photo_id"]], {file_row["id"]: fp})
        return _current(c, file_row, _file_edits(c, file_row, fp)), file_row["photo_id"]


def clear(store, file_id: int, expected_version, fingerprint, save_snapshot: bool = False, expected_epoch=None) -> tuple[dict, int]:
    expected, exp_epoch, given_fp = _version_int(expected_version), _epoch_str(expected_epoch), _req_fp(fingerprint)
    if type(save_snapshot) is not bool:
        raise ApiError("invalid_request", "save_snapshot 应为 true 或 false", details={"field": "save_snapshot"})
    with store.tx() as c:
        file_row = _file(c, file_id)
        fp = _check_fp(c, file_row, given_fp)
        rows = _file_edits(c, file_row, fp)
        current_ver = _guard(c, file_row, rows, expected, exp_epoch)
        new_ver, t = current_ver + 1, now()
        if rows:
            winner = rows[0]
            if save_snapshot and not winner["cleared"] and winner["state"] is not None:
                _save_snapshot(c, winner["id"], [r["id"] for r in rows], winner["version"], winner["state"], winner["unknown_slices"], winner["summary"])
        by_mark = defaultdict(list)
        for r in rows:
            by_mark[r["mark_id"]].append(r)
        for mid in _photo_marks(store, c, file_row["photo_id"]):
            if mrows := by_mark.get(mid):
                for r in reversed(mrows):
                    c.execute(
                        "UPDATE u.edits SET file_name=?, fingerprint=?, version=?, seq=?, cleared=1, live=0, state=NULL, unknown_slices=NULL, summary=NULL, updated_at=? WHERE id=?",
                        (file_row["name"], fp, new_ver, _next_seq(c), t, r["id"]))
            else:
                c.execute(
                    "INSERT INTO u.edits(mark_id, file_name, fingerprint, version, seq, cleared, live, state, unknown_slices, summary, updated_at) VALUES(?,?,?,?,?,1,0,NULL,NULL,NULL,?)",
                    (mid, file_row["name"], fp, new_ver, _next_seq(c), t))
        _sync_live(c, [file_row["photo_id"]], {file_row["id"]: fp})
        return _current(c, file_row, _file_edits(c, file_row, fp)), file_row["photo_id"]


def _snap_meta(s) -> dict:
    return {"id": s["id"], "version": s["version"], "summary": None if s["summary"] is None else json.loads(s["summary"]), "created_at": s["created_at"]}


def add_snapshot(store, file_id: int, version, fingerprint, state, unknown_slices=None, summary=None) -> dict:
    ver, given_fp = _version_int(version, "version"), _req_fp(fingerprint)
    state_json, unk_json = _json_obj(state, "state"), _json_obj({} if unknown_slices is None else unknown_slices, "unknown_slices")
    _check_size(state_json, unk_json)
    summary_json = _parse_summary(summary)
    with store.tx() as c:
        file_row = _file(c, file_id)
        fp = _check_fp(c, file_row, given_fp)
        rows = _file_edits(c, file_row, fp)
        if not rows:
            raise ApiError("not_found", "这个文件还没有编辑记录", 404, {"file_id": file_id})
        snap_id = _save_snapshot(c, rows[0]["id"], [r["id"] for r in rows], ver, state_json, unk_json, summary_json)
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
    ph = ",".join("?" * len(ids))
    snap = conn.execute(
        f"SELECT id, version, state, unknown_slices, summary, created_at FROM u.edit_snapshots "
        f"WHERE id=? AND id IN (SELECT id FROM u.edit_snapshots WHERE edit_id IN ({ph}) ORDER BY id DESC LIMIT ?)",
        [snapshot_id, *ids, MAX_SNAPSHOTS]).fetchone() if ids else None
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
    resolved_cache: dict[int, tuple[dict[int, list], dict[int, object], dict[int, int]]] = {}
    out = []
    for r in page:
        pid = r["linked_photo_id"]
        if pid is None:
            out.append(_format(r, None, _snap_count(conn, [r["id"]]), epoch))
            continue
        if pid not in resolved_cache:
            groups, by_id, _ = _resolve_photo(_photo_files(conn, pid), _photo_edit_rows(conn, pid))
            edit_to_fid = {e["id"]: fid for fid, grp in groups.items() for e in grp}
            resolved_cache[pid] = (groups, by_id, edit_to_fid)
        groups, by_id, edit_to_fid = resolved_cache[pid]
        fid = edit_to_fid.get(r["id"])
        matched = by_id[fid] if fid is not None else None
        snap_ids = [e["id"] for e in groups[fid]] if fid is not None else [r["id"]]
        out.append(_format(r, matched, _snap_count(conn, snap_ids), epoch))
    return {"epoch": epoch, "changes": out, "next_after": page[-1]["seq"] if page else after,
            "has_more": has_more, "latest_seq": _latest_seq(conn)}


def import_batch(store, items) -> tuple[dict, set[int]]:
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_IMPORT:
        raise ApiError("invalid_request", f"items 应为 1~{MAX_IMPORT} 条记录的列表", details={"field": "items"})
    parsed = []
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            raise ApiError("invalid_request", f"items[{i}] 应为 JSON 对象", details={"field": "items"})
        if unknown := set(item) - {"file_id", "fingerprint", "state", "unknown_slices", "summary"}:
            raise ApiError("invalid_request", f"items[{i}] 不支持字段：{sorted(unknown)[0]}", details={"field": "items"})
        fid = item.get("file_id")
        if type(fid) is not int or not 0 < fid < 2 ** 63:
            raise ApiError("invalid_request", f"items[{i}].file_id 应为正整数", details={"field": "items"})
        given_fp = _req_fp(item.get("fingerprint"), f"items[{i}].fingerprint")
        state_json = _json_obj(item.get("state"), "state")
        unk_json = _json_obj({} if item.get("unknown_slices") is None else item.get("unknown_slices"), "unknown_slices")
        _check_size(state_json, unk_json)
        parsed.append((fid, given_fp, state_json, unk_json, _parse_summary(item.get("summary"))))
    imported, skipped, touched, fp_overrides = [], [], set(), {}
    with store.tx() as c:
        t = now()
        for fid, given_fp, state_json, unk_json, summary_json in parsed:
            file_row = c.execute(f"{FILE_COLS} WHERE f.id=?", (fid,)).fetchone()
            if file_row is None:
                skipped.append({"file_id": fid, "photo_id": None, "reason": "not_found"})
                continue
            fp = _check_fp(c, file_row, given_fp)
            if existing := _file_edits(c, file_row, fp):
                skipped.append({"file_id": fid, "photo_id": file_row["photo_id"], "reason": "exists",
                                "version": existing[0]["version"], "cleared": bool(existing[0]["cleared"])})
                continue
            seq = 0
            for mid in _photo_marks(store, c, file_row["photo_id"]):
                seq = _next_seq(c)
                c.execute(
                    "INSERT INTO u.edits(mark_id, file_name, fingerprint, version, seq, cleared, live, state, unknown_slices, summary, updated_at) VALUES(?,?,?,?,?,0,0,?,?,?,?)",
                    (mid, file_row["name"], fp, 1, seq, state_json, unk_json, summary_json, t))
            imported.append({"file_id": fid, "photo_id": file_row["photo_id"], "version": 1, "seq": seq})
            touched.add(file_row["photo_id"])
            fp_overrides[fid] = fp
        _sync_live(c, touched, fp_overrides)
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
    live_rows = conn.execute(
        "SELECT e.* FROM u.edits e JOIN u.links l ON l.mark_id=e.mark_id WHERE l.photo_id=? AND e.live=1 ORDER BY e.updated_at DESC, e.seq DESC",
        (photo_id,)).fetchall()
    if not live_rows:
        return []
    groups, by_id, _ = _resolve_photo(_photo_files(conn, photo_id), live_rows)
    file_for_edit = {e["id"]: by_id[fid] for fid, rows in groups.items() for e in rows}
    out = []
    for r in live_rows:
        f = file_for_edit.get(r["id"])
        if f is None:
            continue
        file_fp = f["fingerprint"]
        out.append({"file_id": f["id"], "file_name": f["name"], "version": r["version"], "seq": r["seq"],
                    "fingerprint": r["fingerprint"],
                    "content_changed": bool(r["fingerprint"] and file_fp and r["fingerprint"] != file_fp),
                    "summary": None if r["summary"] is None else json.loads(r["summary"]), "updated_at": r["updated_at"]})
    return out


def _summary_words(summary_json: str | None) -> list[str]:
    if not summary_json:
        return []
    s = json.loads(summary_json)
    return [w for w in (s.get("look"), "黑白 monochrome" if s.get("monochrome") else None,
                        "hdr" if s.get("hdr") else None, "局部调整 local" if s.get("local_adjustments") else None,
                        s.get("crop_aspect")) if w]


def summary_texts(conn, photo_id: int | None = None) -> dict[int, str]:
    """把生效（live=1）编辑的摘要拼成搜索词，供 search.refresh_texts 写入 texts。"""
    where, args = ("WHERE e.live=1 AND e.summary IS NOT NULL AND l.photo_id=?", (photo_id,)) if photo_id is not None else \
                  ("WHERE e.live=1 AND e.summary IS NOT NULL", ())
    by_photo: dict[int, list[str]] = defaultdict(list)
    for pid, summary in conn.execute(
        f"SELECT l.photo_id, e.summary FROM u.edits e JOIN u.links l ON l.mark_id=e.mark_id {where}", args):
        by_photo[pid].extend(_summary_words(summary))
    return {pid: " ".join(words) for pid, words in by_photo.items() if words}


def relink(c, moved_marks=(), gone_marks=(), old_photos=()) -> None:
    """重算受影响照片的 live，并在标记改连照片或文件改名时发新 seq；没变化的不写库。"""
    if gone_marks:
        for i in range(0, len(gone_marks), 500):
            chunk = gone_marks[i:i + 500]
            c.execute(f"UPDATE u.edits SET live=0 WHERE live=1 AND mark_id IN ({','.join('?' * len(chunk))})", chunk)

    moved_edit_ids: list[int] = []
    dirty_photos: set[int] = set(old_photos)
    if moved_marks:
        for i in range(0, len(moved_marks), 500):
            chunk = moved_marks[i:i + 500]
            for eid, pid in c.execute(
                f"SELECT e.id, l.photo_id FROM u.edits e JOIN u.links l ON l.mark_id=e.mark_id "
                f"WHERE e.mark_id IN ({','.join('?' * len(chunk))}) ORDER BY e.seq", chunk):
                moved_edit_ids.append(eid)
                dirty_photos.add(pid)

    stale = """e.fingerprint IS NULL
       OR (e.cleared=0 AND e.live=0)
       OR (e.cleared=1 AND e.live=1)
       OR NOT EXISTS (
           SELECT 1 FROM files f JOIN contents c ON c.id=f.content_id
           WHERE f.photo_id=l.photo_id AND f.name=e.file_name AND c.fingerprint=e.fingerprint)"""
    for (pid,) in c.execute(f"SELECT DISTINCT l.photo_id FROM u.edits e JOIN u.links l ON l.mark_id=e.mark_id WHERE {stale}"):
        dirty_photos.add(pid)

    if not dirty_photos and not moved_edit_ids:
        return

    fp_updates: list[tuple[str, int]] = []
    name_updates: list[tuple[str, int]] = []
    live_updates: list[tuple[int, int]] = []
    renamed_ids: set[int] = set()
    dirty_list = sorted(dirty_photos)
    for i in range(0, len(dirty_list), 500):
        chunk = dirty_list[i:i + 500]
        ph = ",".join("?" * len(chunk))
        files_by_photo: dict[int, list] = defaultdict(list)
        for f in c.execute(
            f"SELECT f.photo_id, f.id, f.name, c.fingerprint FROM files f LEFT JOIN contents c ON c.id=f.content_id "
            f"WHERE f.photo_id IN ({ph}) ORDER BY f.photo_id, f.id", chunk):
            files_by_photo[f["photo_id"]].append(f)
        edits_by_photo: dict[int, list] = defaultdict(list)
        for e in c.execute(
            f"SELECT l.photo_id, e.id, e.file_name, e.fingerprint, e.version, e.seq, e.cleared, e.live "
            f"FROM u.edits e JOIN u.links l ON l.mark_id=e.mark_id WHERE l.photo_id IN ({ph}) "
            f"ORDER BY l.photo_id, e.version DESC, e.seq DESC", chunk):
            edits_by_photo[e["photo_id"]].append(e)
        for pid in chunk:
            rows = edits_by_photo.get(pid)
            if not rows:
                continue
            groups, by_id, live_ids = _resolve_photo(files_by_photo.get(pid, ()), rows)
            for fid, grp in groups.items():
                f = by_id[fid]
                for r in grp:
                    if r["fingerprint"] is None and f["fingerprint"] is not None:
                        fp_updates.append((f["fingerprint"], r["id"]))
                    elif r["fingerprint"] and f["fingerprint"] == r["fingerprint"] and f["name"] != r["file_name"]:
                        name_updates.append((f["name"], r["id"]))
                        renamed_ids.add(r["id"])
            for r in rows:
                want = 1 if r["id"] in live_ids else 0
                if r["live"] != want:
                    live_updates.append((want, r["id"]))

    if fp_updates:
        c.executemany("UPDATE u.edits SET fingerprint=? WHERE id=?", fp_updates)
    if name_updates:
        c.executemany("UPDATE u.edits SET file_name=? WHERE id=?", name_updates)
    to_bump = list(dict.fromkeys([*moved_edit_ids, *sorted(renamed_ids)]))
    if to_bump:
        row = c.execute("SELECT CAST(value AS INTEGER) FROM u.kv WHERE key='edit_seq'").fetchone()
        base = row[0] if row else 0
        c.executemany("UPDATE u.edits SET seq=? WHERE id=?", [(base + i, eid) for i, eid in enumerate(to_bump, 1)])
        c.execute("INSERT OR REPLACE INTO u.kv(key, value) VALUES('edit_seq', ?)", (str(base + len(to_bump)),))
        # seq 或文件名变了可能影响同版本竞选胜负，按最终顺序统一落一次 live
        _sync_live(c, dirty_list)
    elif live_updates:
        c.executemany("UPDATE u.edits SET live=? WHERE id=?", live_updates)
