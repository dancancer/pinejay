"""RawLab 编辑参数的存储、冲突快照、增量同步和指纹查找。

编辑以 32 位小写十六进制文件内容指纹为主键保存在 user.db，与标记、照片编号和文件编号无关。
筛选、详情、搜索、连拍展示只认指纹相同；记录的位置只用于在文件原地改动时通过 previous 提示客户端。
"""
import json
import re
from collections import defaultdict
from pathlib import Path

from .content import fingerprint as file_fingerprint
from .errors import ApiError
from .store import MAX_ATTEMPTS, now

MAX_SNAPSHOTS, MAX_IMPORT, MAX_LOOKUP, MAX_CHANGES, MAX_EDIT_BYTES = 3, 500, 1000, 500, 2 * 1024 * 1024
SUMMARY_FIELDS = {"look", "monochrome", "hdr", "local_adjustments", "crop_aspect"}
FP_RE = re.compile(r"^[0-9a-f]{32}$")

# 唯一一段“未清除编辑 -> 现存文件与照片”的查询：筛选、详情、搜索、连拍展示共用，只认指纹相同
EDITED_PHOTO_IDS_SQL = "SELECT f.photo_id FROM u.edits e JOIN contents c ON c.fingerprint=e.fingerprint JOIN files f ON f.content_id=c.id WHERE e.cleared=0"
ACTIVE_FILES_SQL = """SELECT f.photo_id, f.id AS file_id, f.name AS file_name, e.fingerprint, e.version, e.seq, e.summary, e.updated_at
FROM u.edits e JOIN contents c ON c.fingerprint=e.fingerprint JOIN files f ON f.content_id=c.id WHERE e.cleared=0"""


def _payload(state, unknown_slices) -> tuple[str, str]:
    out = []
    for val, name in ((state, "state"), ({} if unknown_slices is None else unknown_slices, "unknown_slices")):
        if not isinstance(val, dict):
            raise ApiError("invalid_request", f"{name} 应为 JSON 对象", details={"field": name})
        out.append(json.dumps(val, ensure_ascii=False, separators=(",", ":")))
    if len(out[0].encode("utf-8")) + len(out[1].encode("utf-8")) > MAX_EDIT_BYTES:
        raise ApiError("request_too_large", "单条编辑数据不能超过 2 MB", 413)
    return out[0], out[1]


def _summary(value) -> str | None:
    if value is None:
        return None
    if not isinstance(value, dict) or (set(value) - SUMMARY_FIELDS):
        raise ApiError("invalid_request", "summary 格式或字段不对", details={"field": "summary"})
    out = {}
    for key, limit in (("look", 200), ("crop_aspect", 40)):
        raw = value.get(key)
        if raw is not None and (not isinstance(raw, str) or len(raw.strip()) > limit):
            raise ApiError("invalid_request", f"summary.{key} 应为不超过 {limit} 字的文字", details={"field": f"summary.{key}"})
        out[key] = raw.strip() or None if raw is not None else None
    for key in ("monochrome", "hdr", "local_adjustments"):
        if type(raw := value.get(key, False)) is not bool:
            raise ApiError("invalid_request", f"summary.{key} 应为 true 或 false", details={"field": f"summary.{key}"})
        out[key] = raw
    return json.dumps(out, ensure_ascii=False, separators=(",", ":"))


def _ver(value, name: str = "expected_version") -> int:
    if type(value) is not int or not 0 <= value < 2 ** 63:
        raise ApiError("invalid_request", f"{name} 应为非负整数", details={"field": name})
    return value


def _fp(value, field: str = "fingerprint") -> str:
    if not isinstance(value, str) or not FP_RE.fullmatch(value):
        raise ApiError("invalid_request", f"{field} 应为 32 位小写十六进制指纹", details={"field": field})
    return value


def _next_seq(c) -> int:
    row = c.execute("SELECT CAST(value AS INTEGER) FROM u.kv WHERE key='edit_seq'").fetchone()
    seq = (row[0] if row else 0) + 1
    c.execute("INSERT OR REPLACE INTO u.kv(key, value) VALUES('edit_seq', ?)", (str(seq),))
    return seq


def _files_for(conn, fp: str) -> list:
    return conn.execute(
        """SELECT f.id, f.photo_id, f.folder_id, f.rel_path, COALESCE(fs.status, '')='offline' AS offline
           FROM contents c JOIN files f ON f.content_id=c.id LEFT JOIN folder_state fs ON fs.folder_id=f.folder_id
           WHERE c.fingerprint=? ORDER BY f.id""", (fp,)).fetchall()


def _save_snapshot(c, fp: str, version: int, state_json: str, unk_json: str, summary_json: str | None) -> int:
    snap_id = c.execute("INSERT INTO u.edit_snapshots(fingerprint, version, state, unknown_slices, summary, created_at) VALUES(?,?,?,?,?,?)",
                        (fp, version, state_json, unk_json, summary_json, now())).lastrowid
    c.execute("DELETE FROM u.edit_snapshots WHERE fingerprint=? AND id NOT IN (SELECT id FROM u.edit_snapshots WHERE fingerprint=? ORDER BY id DESC LIMIT ?)", (fp, fp, MAX_SNAPSHOTS))
    return snap_id


def _body(row, snaps: int) -> dict:
    if row is None:
        return {"version": 0, "seq": 0, "cleared": False, "state": None, "unknown_slices": None, "summary": None, "updated_at": None, "snapshots": 0}
    cleared = bool(row["cleared"])
    return {"version": row["version"], "seq": row["seq"], "cleared": cleared,
            "state": None if cleared else json.loads(row["state"]), "unknown_slices": None if cleared else json.loads(row["unknown_slices"]),
            "summary": None if cleared or row["summary"] is None else json.loads(row["summary"]), "updated_at": row["updated_at"], "snapshots": snaps}


def _fmt(row, files: list, snaps: int, epoch: str, fp: str | None = None) -> dict:
    return {"epoch": epoch, "fingerprint": row["fingerprint"] if row else fp, "files": [{"file_id": f["id"], "photo_id": f["photo_id"]} for f in files], **_body(row, snaps)}


# ---------- 读写、清除与快照 ----------

def get(conn, file_id: int) -> dict:
    f = conn.execute(
        """SELECT f.id, f.photo_id, f.folder_id, f.rel_path, f.name, f.content_id, c.fingerprint, c.gone_at,
                  a.recipe AS auto_recipe,
                  COALESCE((SELECT json_extract(value, '$.auto_adjust') FROM u.kv WHERE key='settings'), 0) AS auto_adjust,
                  EXISTS (SELECT 1 FROM u.links l JOIN u.marks k ON k.id=l.mark_id WHERE l.photo_id=f.photo_id AND k.keep_original=1) AS keep_original
           FROM files f LEFT JOIN contents c ON c.id=f.content_id
           LEFT JOIN adjustments a ON a.content_id=f.content_id AND a.changed=1 WHERE f.id=?""",
        (file_id,)).fetchone()
    if f is None:
        raise ApiError("not_found", f"没有编号 {file_id} 的文件", 404, {"file_id": file_id})
    fp, gone = f["fingerprint"], f["gone_at"]
    if fp is None and (folder := conn.execute("SELECT path FROM u.folders WHERE id=?", (f["folder_id"],)).fetchone()):
        try:
            fp = file_fingerprint(Path(folder[0]) / f["rel_path"])
        except OSError:
            pass
        if fp is not None and (c_row := conn.execute("SELECT gone_at FROM contents WHERE fingerprint=?", (fp,)).fetchone()):
            gone = c_row[0]
    row = conn.execute("SELECT * FROM u.edits WHERE fingerprint=?", (fp,)).fetchone() if fp is not None else None
    prev = None
    if row is None and gone is None:
        if p := conn.execute("SELECT * FROM u.edits WHERE folder_id=? AND rel_path=? COLLATE NOCASE AND cleared=0", (f["folder_id"], f["rel_path"])).fetchone():
            prev = {"fingerprint": p["fingerprint"], "version": p["version"], "state": json.loads(p["state"]),
                    "unknown_slices": json.loads(p["unknown_slices"]), "summary": None if p["summary"] is None else json.loads(p["summary"]),
                    "updated_at": p["updated_at"]}
    snaps = conn.execute("SELECT COUNT(*) FROM u.edit_snapshots WHERE fingerprint=?", (fp,)).fetchone()[0] if row else 0
    epoch = conn.execute("SELECT value FROM u.kv WHERE key='edits_epoch'").fetchone()[0]
    auto_recipe = json.loads(f["auto_recipe"]) if f["auto_recipe"] and f["auto_adjust"] and not f["keep_original"] else None
    return {"epoch": epoch, "file_id": f["id"], "photo_id": f["photo_id"], "file_name": f["name"],
            "fingerprint": fp, "previous": prev, "auto_recipe": auto_recipe, **_body(row, snaps)}


def _write(store, fingerprint: str, expected_version, save_snapshot: bool, expected_epoch,
           cleared: int, state_json: str | None = None, unk_json: str | None = None, summary_json: str | None = None) -> tuple[dict, set[int]]:
    fp, expected = _fp(fingerprint), _ver(expected_version)
    if expected_epoch is not None and (not isinstance(expected_epoch, str) or not expected_epoch.strip()):
        raise ApiError("invalid_request", "expected_epoch 应为非空字符串", details={"field": "expected_epoch"})
    exp_epoch = expected_epoch.strip() if expected_epoch is not None else None
    if type(save_snapshot) is not bool:
        raise ApiError("invalid_request", "save_snapshot 应为 true 或 false", details={"field": "save_snapshot"})
    with store.tx() as c:
        row, files = c.execute("SELECT * FROM u.edits WHERE fingerprint=?", (fp,)).fetchone(), _files_for(c, fp)
        epoch, ver = c.execute("SELECT value FROM u.kv WHERE key='edits_epoch'").fetchone()[0], row["version"] if row else 0
        snaps = c.execute("SELECT COUNT(*) FROM u.edit_snapshots WHERE fingerprint=?", (fp,)).fetchone()[0] if row else 0
        if exp_epoch is not None and exp_epoch != epoch:
            raise ApiError("conflict", "图库已从备份恢复或重建，请先重新同步编辑记录", 409, {"reason": "epoch_changed", "epoch": epoch, "current": _fmt(row, files, snaps, epoch, fp)})
        if expected != ver:
            raise ApiError("conflict", "这份编辑已被其他设备更新，请先取最新版本", 409, {"reason": "version_mismatch", "epoch": epoch, "current": _fmt(row, files, snaps, epoch, fp)})
        if save_snapshot and row is not None and not row["cleared"] and row["state"] is not None:
            _save_snapshot(c, fp, row["version"], row["state"], row["unknown_slices"], row["summary"])
        prev = (row["folder_id"], row["rel_path"]) if row else (None, None)
        kept = next((f for f in files if prev[0] is not None and f["folder_id"] == prev[0] and f["rel_path"].casefold() == prev[1].casefold()), None)
        online = [f for f in files if not f["offline"]]
        folder_id, rel_path = (kept["folder_id"], kept["rel_path"]) if kept else ((online[0]["folder_id"], online[0]["rel_path"]) if online else prev)
        if folder_id is not None:
            c.execute("UPDATE u.edits SET folder_id=NULL, rel_path=NULL WHERE folder_id=? AND rel_path=? COLLATE NOCASE AND fingerprint<>?", (folder_id, rel_path, fp))
        c.execute("""INSERT INTO u.edits(fingerprint, folder_id, rel_path, version, seq, cleared, state, unknown_slices, summary, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)
                     ON CONFLICT(fingerprint) DO UPDATE SET folder_id=excluded.folder_id, rel_path=excluded.rel_path, version=excluded.version,
                     seq=excluded.seq, cleared=excluded.cleared, state=excluded.state, unknown_slices=excluded.unknown_slices, summary=excluded.summary, updated_at=excluded.updated_at""",
                  (fp, folder_id, rel_path, ver + 1, _next_seq(c), cleared, state_json, unk_json, summary_json, now()))
        saved = c.execute("SELECT * FROM u.edits WHERE fingerprint=?", (fp,)).fetchone()
        snaps = c.execute("SELECT COUNT(*) FROM u.edit_snapshots WHERE fingerprint=?", (fp,)).fetchone()[0]
        return _fmt(saved, files, snaps, epoch), {f["photo_id"] for f in files}


def put(store, fingerprint: str, expected_version, state, unknown_slices=None, summary=None, save_snapshot: bool = False, expected_epoch=None) -> tuple[dict, set[int]]:
    return _write(store, fingerprint, expected_version, save_snapshot, expected_epoch, 0, *_payload(state, unknown_slices), _summary(summary))

def clear(store, fingerprint: str, expected_version, save_snapshot: bool = False, expected_epoch=None) -> tuple[dict, set[int]]:
    return _write(store, fingerprint, expected_version, save_snapshot, expected_epoch, 1)

def _snap_meta(s) -> dict:
    return {"id": s["id"], "version": s["version"], "summary": None if s["summary"] is None else json.loads(s["summary"]), "created_at": s["created_at"]}

def list_snapshots(conn, fingerprint: str) -> list[dict]:
    fp = _fp(fingerprint)
    return [_snap_meta(s) for s in conn.execute("SELECT id, version, summary, created_at FROM u.edit_snapshots WHERE fingerprint=? ORDER BY id DESC LIMIT ?", (fp, MAX_SNAPSHOTS))]

def add_snapshot(store, fingerprint: str, version, state, unknown_slices=None, summary=None) -> dict:
    fp, ver, (state_json, unk_json), summary_json = _fp(fingerprint), _ver(version, "version"), _payload(state, unknown_slices), _summary(summary)
    with store.tx() as c:
        if not c.execute("SELECT 1 FROM u.edits WHERE fingerprint=?", (fp,)).fetchone():
            raise ApiError("not_found", f"指纹 {fp} 还没有编辑记录", 404, {"fingerprint": fp})
        snap_id = _save_snapshot(c, fp, ver, state_json, unk_json, summary_json)
        return _snap_meta(c.execute("SELECT id, version, summary, created_at FROM u.edit_snapshots WHERE id=?", (snap_id,)).fetchone())

def get_snapshot(conn, fingerprint: str, snapshot_id: int) -> dict:
    fp = _fp(fingerprint)
    snap = conn.execute("SELECT id, version, state, unknown_slices, summary, created_at FROM u.edit_snapshots WHERE id=? AND fingerprint=?", (snapshot_id, fp)).fetchone()
    if snap is None:
        raise ApiError("not_found", "没有这份快照", 404, {"snapshot_id": snapshot_id})
    return {**_snap_meta(snap), "fingerprint": fp, "state": json.loads(snap["state"]), "unknown_slices": json.loads(snap["unknown_slices"])}


# ---------- 增量同步、首次导入与指纹查找 ----------

def changes(conn, after: int = 0, limit: int = 100) -> dict:
    if after < 0 or not 1 <= limit <= MAX_CHANGES:
        raise ApiError("invalid_parameter", "after 不能小于 0，limit 应在 1~500 之间", details={"parameter": "after" if after < 0 else "limit"})
    epoch = conn.execute("SELECT value FROM u.kv WHERE key='edits_epoch'").fetchone()[0]
    rows = conn.execute("SELECT * FROM u.edits WHERE seq > ? ORDER BY seq ASC LIMIT ?", (after, limit + 1)).fetchall()
    has_more, page, files_by_fp, snaps_by_fp = len(rows) > limit, rows[:limit], defaultdict(list), {}
    if page:
        fps, ph = [r["fingerprint"] for r in page], ",".join("?" * len(page))
        for f in conn.execute(f"SELECT c.fingerprint, f.id, f.photo_id FROM contents c JOIN files f ON f.content_id=c.id WHERE c.fingerprint IN ({ph}) ORDER BY f.id", fps):
            files_by_fp[f["fingerprint"]].append(f)
        snaps_by_fp = dict(conn.execute(f"SELECT fingerprint, COUNT(*) FROM u.edit_snapshots WHERE fingerprint IN ({ph}) GROUP BY fingerprint", fps))
    latest = conn.execute("SELECT CAST(value AS INTEGER) FROM u.kv WHERE key='edit_seq'").fetchone()
    return {"epoch": epoch, "changes": [_fmt(r, files_by_fp[r["fingerprint"]], snaps_by_fp.get(r["fingerprint"], 0), epoch) for r in page],
            "next_after": page[-1]["seq"] if page else after, "has_more": has_more, "latest_seq": latest[0] if latest else 0}


def import_batch(store, items) -> tuple[dict, set[int]]:
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_IMPORT:
        raise ApiError("invalid_request", f"items 应为 1~{MAX_IMPORT} 条记录的列表", details={"field": "items"})
    parsed = []
    for i, item in enumerate(items):
        if not isinstance(item, dict) or (set(item) - {"fingerprint", "state", "unknown_slices", "summary"}):
            raise ApiError("invalid_request", f"items[{i}] 格式或字段不对", details={"field": "items"})
        parsed.append((_fp(item.get("fingerprint"), f"items[{i}].fingerprint"), *_payload(item.get("state"), item.get("unknown_slices")), _summary(item.get("summary"))))
    imported, skipped, touched = [], [], set()
    with store.tx() as c:
        t = now()
        for fp, state_json, unk_json, summary_json in parsed:
            if existing := c.execute("SELECT version, cleared FROM u.edits WHERE fingerprint=?", (fp,)).fetchone():
                skipped.append({"fingerprint": fp, "reason": "exists", "version": existing["version"], "cleared": bool(existing["cleared"])})
                continue
            files = _files_for(c, fp)
            online = [f for f in files if not f["offline"]]
            folder_id, rel_path = (online[0]["folder_id"], online[0]["rel_path"]) if online else (None, None)
            if folder_id is not None:
                c.execute("UPDATE u.edits SET folder_id=NULL, rel_path=NULL WHERE folder_id=? AND rel_path=? COLLATE NOCASE", (folder_id, rel_path))
            seq = _next_seq(c)
            c.execute("INSERT INTO u.edits(fingerprint, folder_id, rel_path, version, seq, cleared, state, unknown_slices, summary, updated_at) VALUES(?,?,?,?,?,0,?,?,?,?)",
                      (fp, folder_id, rel_path, 1, seq, state_json, unk_json, summary_json, t))
            imported.append({"fingerprint": fp, "version": 1, "seq": seq, "files": [{"file_id": f["id"], "photo_id": f["photo_id"]} for f in files]})
            touched.update(f["photo_id"] for f in files)
    return {"imported": imported, "skipped": skipped}, touched


def lookup_files(conn, fingerprints) -> dict:
    if not isinstance(fingerprints, list) or not 1 <= len(fingerprints) <= MAX_LOOKUP:
        raise ApiError("invalid_request", f"fingerprints 应为 1~{MAX_LOOKUP} 个指纹的列表", details={"field": "fingerprints"})
    unique = list(dict.fromkeys(_fp(fp, "fingerprints") for fp in fingerprints))
    matches, rows = {fp: [] for fp in unique}, []
    for i in range(0, len(unique), 500):
        chunk = unique[i:i + 500]
        rows.extend(conn.execute(
            f"""SELECT c.fingerprint, c.id AS content_id, f.id AS file_id, f.photo_id, f.folder_id, f.rel_path, f.name, f.kind, f.role, f.size, p.copy_of,
                       NOT EXISTS (SELECT 1 FROM folder_state fs WHERE fs.folder_id=f.folder_id AND fs.status='offline') AS online
                FROM contents c JOIN files f ON f.content_id=c.id JOIN photos p ON p.id=f.photo_id
                WHERE c.fingerprint IN ({','.join('?' * len(chunk))}) ORDER BY p.copy_of IS NOT NULL, online DESC, f.role='derivative', f.photo_id, f.id""", chunk).fetchall())
    main_by_key, seen = {(r["photo_id"], r["content_id"]): r for r in rows if r["copy_of"] is None}, defaultdict(set)
    for r in rows:
        target = main_by_key.get((r["copy_of"], r["content_id"]), r) if r["copy_of"] is not None else r
        if target["file_id"] not in seen[r["fingerprint"]]:
            seen[r["fingerprint"]].add(target["file_id"])
            matches[r["fingerprint"]].append({k: target[k] for k in ("photo_id", "file_id", "folder_id", "rel_path", "name", "kind", "role", "size")})
    pending = conn.execute(
        """SELECT COUNT(*) FROM files f LEFT JOIN folder_state fs ON fs.folder_id=f.folder_id
           WHERE f.content_id IS NULL AND COALESCE(fs.status, '')<>'offline'
             AND NOT EXISTS (SELECT 1 FROM errors e WHERE e.photo_id=f.photo_id AND e.stage='identify' AND e.attempts>=?)""",
        (MAX_ATTEMPTS,)).fetchone()[0]
    return {"matches": matches, "pending": pending}


# ---------- 照片详情、搜索词与位置同步 ----------

def for_photo(conn, photo_id: int) -> list[dict]:
    rows = conn.execute(f"{ACTIVE_FILES_SQL} AND f.photo_id=? ORDER BY e.updated_at DESC, e.seq DESC", (photo_id,)).fetchall()
    return [{"file_id": r["file_id"], "file_name": r["file_name"], "version": r["version"], "seq": r["seq"], "fingerprint": r["fingerprint"],
             "summary": None if r["summary"] is None else json.loads(r["summary"]), "updated_at": r["updated_at"]} for r in rows]

def summary_texts(conn, photo_id: int | None = None) -> dict[int, str]:
    extra, args = (" AND e.summary IS NOT NULL AND f.photo_id=?", (photo_id,)) if photo_id is not None else (" AND e.summary IS NOT NULL", ())
    by_photo: dict[int, list[str]] = defaultdict(list)
    for r in conn.execute(f"{ACTIVE_FILES_SQL}{extra}", args):
        s = json.loads(r["summary"])
        by_photo[r["photo_id"]].extend(w for w in (s.get("look"), "黑白 monochrome" if s.get("monochrome") else None, "hdr" if s.get("hdr") else None,
                                                   "局部调整 local" if s.get("local_adjustments") else None, s.get("crop_aspect")) if w)
    return {pid: " ".join(words) for pid, words in by_photo.items() if words}

def sync_locations(store) -> None:
    """只在没断开的文件夹里挑新位置；记着的位置上还是这份内容就不动，一个能用的都没有也不动；无变化不写库。"""
    moves = store.conn.execute(
        """SELECT e.fingerprint, f.folder_id, f.rel_path FROM u.edits e JOIN contents c ON c.fingerprint=e.fingerprint
           JOIN files f ON f.id=(SELECT MIN(f2.id) FROM files f2 LEFT JOIN folder_state fs ON fs.folder_id=f2.folder_id
                                 WHERE f2.content_id=c.id AND COALESCE(fs.status, '')<>'offline')
           WHERE e.folder_id IS NULL OR NOT EXISTS (SELECT 1 FROM files f3 WHERE f3.content_id=c.id AND f3.folder_id=e.folder_id AND f3.rel_path=e.rel_path)
           ORDER BY f.id""").fetchall()
    if not moves:
        return
    deduped = list({(fid, rel.casefold()): (fp, fid, rel) for fp, fid, rel in reversed(moves)}.values())
    with store.tx() as c:
        c.executemany("UPDATE u.edits SET folder_id=NULL, rel_path=NULL WHERE folder_id=? AND rel_path=? COLLATE NOCASE AND fingerprint<>?", [(fid, rel, fp) for fp, fid, rel in deduped])
        c.executemany("UPDATE u.edits SET folder_id=?, rel_path=? WHERE fingerprint=?", [(fid, rel, fp) for fp, fid, rel in deduped])
