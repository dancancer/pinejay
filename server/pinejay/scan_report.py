"""每轮扫描的变化报告：记录新发现、换了位置、没找到，按 RAW / JPEG·HEIC / 视频分开数。

扫描阶段先在同一个事务里把原始新增/消失事件写入 scan_pending（首次扫描大文件夹只记分类数量，
避免一次插入几万行）；等这一轮 identify 做完后再统一核对指纹、区分“换了位置”与“没找到”，
生成正式报告写入 scan_reports / scan_report_items，只保留最近 10 次有变化的。
"""
import json
from collections import defaultdict

from .errors import ApiError
from .store import MAX_ATTEMPTS, now

MAX_REPORTS = 10
MAX_ITEMS = 5000
CATEGORIES = ("raw", "jpeg", "video")
CHANGES = ("added", "moved", "missing")


def file_category(kind: str) -> str | None:
    """将 files.kind 归入报告的三类；视频附属小副本/字幕/封面不单独计数。"""
    if kind == "raw":
        return "raw"
    if kind in ("jpeg", "heif", "image"):
        return "jpeg"
    if kind == "video":
        return "video"
    return None


def _empty_counts() -> dict[str, dict[str, int]]:
    return {ch: {cat: 0 for cat in (*CATEGORIES, "total")} for ch in CHANGES}


def _under(rel: str, tops) -> bool:
    return any(rel == t or rel.startswith(t + "/") for t in tops)


def record_scan(c, folder_id: int, *, initial: bool, added_rows: list[tuple[int, str, str]],
                lost_rows: list, exclude=()) -> None:
    """在 scan.run 事务内（forget_files 之前）记下本文件夹的原始变化。"""
    if initial:
        by_cat: dict[str, int] = defaultdict(int)
        for _fid, _rel, kind in added_rows:
            if cat := file_category(kind):
                by_cat[cat] += 1
        if by_cat:
            c.executemany(
                "INSERT INTO scan_pending(kind, initial, folder_id, rel_path, file_kind, count) VALUES('initial_added', 1, ?, '', ?, ?)",
                [(folder_id, cat, n) for cat, n in by_cat.items()],
            )
        return

    lost_inserts = []
    for row in lost_rows:
        rel = row["rel_path"]
        if exclude and _under(rel, exclude):
            continue
        if file_category(row["kind"]) is None:
            continue
        # 若这份文件在本轮还没结算时刚被记为 added，现在又消失了，直接抵消，不重复也不误报
        removed = c.execute("DELETE FROM scan_pending WHERE kind='added' AND file_id=?", (row["id"],)).rowcount
        if removed:
            continue
        lost_inserts.append((folder_id, rel, row["kind"], row["content_id"]))
    if lost_inserts:
        c.executemany(
            "INSERT INTO scan_pending(kind, initial, folder_id, rel_path, file_kind, content_id) VALUES('lost', 0, ?, ?, ?, ?)",
            lost_inserts,
        )

    added_inserts = [
        (folder_id, rel, kind, fid)
        for fid, rel, kind in added_rows
        if file_category(kind) is not None
    ]
    if added_inserts:
        c.executemany(
            "INSERT INTO scan_pending(kind, initial, folder_id, rel_path, file_kind, file_id) VALUES('added', 0, ?, ?, ?, ?)",
            added_inserts,
        )


def drop_folder(c, folder_id: int) -> None:
    """移除文件夹时清掉它的待结算记录。"""
    c.execute("DELETE FROM scan_pending WHERE folder_id=?", (folder_id,))


def _has_unidentified(conn, since: str, has_lost_with_content: bool) -> bool:
    """是否还有待结算文件（或需要核对搬动的在库文件）尚未完成本轮指纹计算。"""
    if conn.execute(
        f"""SELECT 1 FROM scan_pending sp
            JOIN files f ON f.id=sp.file_id
            JOIN photos p ON p.id=f.photo_id
            JOIN u.folders d ON d.id=p.folder_id AND d.removed_at IS NULL
            JOIN folder_state fs ON fs.folder_id=p.folder_id AND fs.status<>'offline'
            WHERE sp.kind='added' AND f.content_id IS NULL
              AND NOT EXISTS (
                SELECT 1 FROM errors e WHERE e.photo_id=p.id AND e.stage='identify'
                  AND (e.attempts >= {MAX_ATTEMPTS} OR e.updated_at >= ?)
              )
            LIMIT 1""",
        (since,),
    ).fetchone():
        return True
    if has_lost_with_content and conn.execute(
        f"""SELECT 1 FROM files f
            JOIN photos p ON p.id=f.photo_id
            JOIN u.folders d ON d.id=p.folder_id AND d.removed_at IS NULL
            JOIN folder_state fs ON fs.folder_id=p.folder_id AND fs.status<>'offline'
            WHERE f.content_id IS NULL
              AND NOT EXISTS (
                SELECT 1 FROM errors e WHERE e.photo_id=p.id AND e.stage='identify'
                  AND (e.attempts >= {MAX_ATTEMPTS} OR e.updated_at >= ?)
              )
            LIMIT 1""",
        (since,),
    ).fetchone():
        return True
    return False


def _cap_items(buckets: dict[str, list[dict]], limit: int | None = None) -> tuple[dict[str, list[dict]], dict[str, int]]:
    """总条数超过 limit 时按桶大小均匀配额，优先保留条目少的关键分类（如少量没找到的文件）。"""
    cap = MAX_ITEMS if limit is None else limit
    total = sum(len(v) for v in buckets.values())
    if total <= cap:
        return buckets, {k: 0 for k in CHANGES}
    order = sorted(CHANGES, key=lambda k: len(buckets[k]))
    budget = cap
    kept: dict[str, list[dict]] = {}
    omitted: dict[str, int] = {}
    for i, key in enumerate(order):
        left = len(order) - i
        take = min(len(buckets[key]), budget // left)
        kept[key] = buckets[key][:take]
        omitted[key] = len(buckets[key]) - take
        budget -= take
    return kept, omitted


def finalize_if_ready(store, since: str) -> int | None:
    """若待结算记录的指纹已算完，则汇总生成一条扫描变化报告；无变化或未算完时返回 None。"""
    if not store.conn.execute("SELECT 1 FROM scan_pending LIMIT 1").fetchone():
        return None
    with store.tx() as c:
        pending = c.execute("SELECT * FROM scan_pending ORDER BY id").fetchall()
        if not pending:
            return None
        has_lost_fp = any(r["kind"] == "lost" and r["content_id"] is not None for r in pending)
        if _has_unidentified(c, since, has_lost_fp):
            return None

        folder_names = {r["id"]: r["name"] for r in c.execute("SELECT id, name FROM u.folders")}
        fname = lambda fid: folder_names.get(fid) or f"#{fid}"

        counts = _empty_counts()
        initial_only_added = False
        has_initial = False
        added_list: list[dict] = []
        lost_list = []

        # 一次性查出所有待结算 added 对应的最新 files 记录（含指纹与 photo_id）
        added_fids = [r["file_id"] for r in pending if r["kind"] == "added" and r["file_id"] is not None]
        live_files: dict[int, dict] = {}
        for i in range(0, len(added_fids), 500):
            chunk = added_fids[i:i + 500]
            marks = ",".join("?" * len(chunk))
            for fr in c.execute(f"SELECT id, folder_id, rel_path, kind, content_id, photo_id FROM files WHERE id IN ({marks})", chunk):
                live_files[fr["id"]] = dict(fr)

        seen_added_fids: set[int] = set()
        for r in pending:
            kind = r["kind"]
            if kind == "initial_added":
                cat = r["file_kind"]
                if cat in CATEGORIES and r["count"] > 0:
                    counts["added"][cat] += r["count"]
                    counts["added"]["total"] += r["count"]
                    has_initial = True
            elif kind == "added":
                fid = r["file_id"]
                if fid is None or fid in seen_added_fids or fid not in live_files:
                    continue
                seen_added_fids.add(fid)
                f = live_files[fid]
                cat = file_category(f["kind"])
                if cat is None:
                    continue
                added_list.append({
                    "file_id": f["id"],
                    "category": cat,
                    "folder_id": f["folder_id"],
                    "folder_name": fname(f["folder_id"]),
                    "rel_path": f["rel_path"],
                    "content_id": f["content_id"],
                    "photo_id": f["photo_id"],
                })
            elif kind == "lost":
                cat = file_category(r["file_kind"])
                if cat is not None:
                    lost_list.append({
                        "category": cat,
                        "folder_id": r["folder_id"],
                        "folder_name": fname(r["folder_id"]),
                        "rel_path": r["rel_path"],
                        "content_id": r["content_id"],
                    })

        # 按内容指纹匹配搬动：优先配对本轮新位置（不再重复算进“新发现”），再查库里别处已有副本（先复制后删除）
        added_by_cid: dict[int, list[int]] = defaultdict(list)
        for idx, item in enumerate(added_list):
            if item["content_id"] is not None:
                added_by_cid[item["content_id"]].append(idx)

        consumed_added: set[int] = set()
        moved_items: list[dict] = []
        missing_items: list[dict] = []

        # 为库里查找准备按 content_id 的缓存，避免重复查询
        lost_cids = sorted({x["content_id"] for x in lost_list if x["content_id"] is not None})
        existing_by_cid: dict[int, list[dict]] = defaultdict(list)
        for i in range(0, len(lost_cids), 500):
            chunk = lost_cids[i:i + 500]
            marks = ",".join("?" * len(chunk))
            for fr in c.execute(
                f"""SELECT f.folder_id, f.rel_path, f.photo_id, f.content_id FROM files f
                    JOIN u.folders d ON d.id=f.folder_id AND d.removed_at IS NULL
                    WHERE f.content_id IN ({marks}) ORDER BY f.id""",
                chunk,
            ):
                existing_by_cid[fr["content_id"]].append(dict(fr))

        for lost in lost_list:
            cid = lost["content_id"]
            if cid is None:
                missing_items.append({
                    "change": "missing",
                    "category": lost["category"],
                    "folder_id": lost["folder_id"],
                    "folder_name": lost["folder_name"],
                    "rel_path": lost["rel_path"],
                    "from_folder_id": None,
                    "from_folder_name": None,
                    "from_rel_path": None,
                    "photo_id": None,
                })
                continue

            dest = None
            pool = added_by_cid.get(cid)
            while pool:
                idx = pool.pop(0)
                if idx not in consumed_added:
                    consumed_added.add(idx)
                    dest = added_list[idx]
                    break
            if dest is None:
                candidates = existing_by_cid.get(cid) or []
                if candidates:
                    # 优先选不同于原位置的目标，避免刚好放回原处之外的其他副本干扰
                    dest = next((x for x in candidates if (x["folder_id"], x["rel_path"]) != (lost["folder_id"], lost["rel_path"])), candidates[0])
                    dest = {**dest, "folder_name": fname(dest["folder_id"])}

            if dest is None:
                missing_items.append({
                    "change": "missing",
                    "category": lost["category"],
                    "folder_id": lost["folder_id"],
                    "folder_name": lost["folder_name"],
                    "rel_path": lost["rel_path"],
                    "from_folder_id": None,
                    "from_folder_name": None,
                    "from_rel_path": None,
                    "photo_id": None,
                })
            elif (dest["folder_id"], dest["rel_path"]) == (lost["folder_id"], lost["rel_path"]):
                # 停掉再开期间删掉又放回原位：净变化为 0
                continue
            else:
                moved_items.append({
                    "change": "moved",
                    "category": lost["category"],
                    "folder_id": dest["folder_id"],
                    "folder_name": dest["folder_name"],
                    "rel_path": dest["rel_path"],
                    "from_folder_id": lost["folder_id"],
                    "from_folder_name": lost["folder_name"],
                    "from_rel_path": lost["rel_path"],
                    "photo_id": dest["photo_id"],
                })

        added_items = [
            {
                "change": "added",
                "category": item["category"],
                "folder_id": item["folder_id"],
                "folder_name": item["folder_name"],
                "rel_path": item["rel_path"],
                "from_folder_id": None,
                "from_folder_name": None,
                "from_rel_path": None,
                "photo_id": item["photo_id"],
            }
            for idx, item in enumerate(added_list)
            if idx not in consumed_added
        ]

        for ch, items in (("added", added_items), ("moved", moved_items), ("missing", missing_items)):
            for it in items:
                counts[ch][it["category"]] += 1
                counts[ch]["total"] += 1

        c.execute("DELETE FROM scan_pending")

        grand_total = sum(counts[ch]["total"] for ch in CHANGES)
        if grand_total == 0:
            return None

        initial_only_added = has_initial and not added_items
        kept, omitted = _cap_items({"added": added_items, "moved": moved_items, "missing": missing_items})
        report_id = c.execute(
            "INSERT INTO scan_reports(created_at, initial, counts, omitted) VALUES(?,?,?,?)",
            (now(), int(initial_only_added or has_initial), json.dumps(counts, ensure_ascii=False), json.dumps(omitted, ensure_ascii=False)),
        ).lastrowid

        rows_to_insert = []
        for ch in CHANGES:
            for it in kept[ch]:
                rows_to_insert.append((
                    report_id, it["change"], it["category"],
                    it["folder_id"], it["folder_name"], it["rel_path"],
                    it["from_folder_id"], it["from_folder_name"], it["from_rel_path"],
                    it["photo_id"],
                ))
        if rows_to_insert:
            c.executemany(
                """INSERT INTO scan_report_items(report_id, change, category, folder_id, folder_name, rel_path,
                   from_folder_id, from_folder_name, from_rel_path, photo_id)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                rows_to_insert,
            )

        c.execute(f"DELETE FROM scan_reports WHERE id NOT IN (SELECT id FROM scan_reports ORDER BY id DESC LIMIT {MAX_REPORTS})")
        return report_id


def _summary(row) -> dict:
    counts = json.loads(row["counts"])
    omitted = json.loads(row["omitted"])
    return {
        "id": row["id"],
        "created_at": row["created_at"],
        "initial": bool(row["initial"]),
        "counts": counts,
        "omitted": omitted,
        "omitted_total": sum(omitted.values()),
    }


def list_reports(conn) -> list[dict]:
    rows = conn.execute("SELECT id, created_at, initial, counts, omitted FROM scan_reports ORDER BY id DESC LIMIT ?", (MAX_REPORTS,)).fetchall()
    return [_summary(r) for r in rows]


def get_report(conn, report_id: int, *, change: str | None = None, offset: int = 0, limit: int = 200) -> dict:
    from . import search

    row = conn.execute("SELECT id, created_at, initial, counts, omitted FROM scan_reports WHERE id=?", (report_id,)).fetchone()
    if row is None:
        raise ApiError("not_found", "没有这份扫描记录", 404)
    if change is not None and change not in CHANGES:
        raise ApiError("invalid_request", "change 应为 added、moved 或 missing", details={"field": "change"})
    offset = max(0, offset)
    limit = max(1, min(limit, MAX_ITEMS))

    where = "WHERE i.report_id=?" + (" AND i.change=?" if change else "")
    args = (report_id, change) if change else (report_id,)
    total_listed = conn.execute(f"SELECT COUNT(*) FROM scan_report_items i {where}", args).fetchone()[0]
    item_rows = conn.execute(
        f"""SELECT i.*, p.id AS live_photo_id FROM scan_report_items i
            LEFT JOIN photos p ON p.id=i.photo_id
            {where} ORDER BY i.id LIMIT ? OFFSET ?""",
        (*args, limit, offset),
    ).fetchall()
    live_ids = [r["live_photo_id"] for r in item_rows if r["live_photo_id"] is not None]
    thumbs = search.thumb_urls(conn, live_ids)
    items = [
        {
            "change": r["change"],
            "category": r["category"],
            "folder_id": r["folder_id"],
            "folder_name": r["folder_name"],
            "rel_path": r["rel_path"],
            "from_folder_id": r["from_folder_id"],
            "from_folder_name": r["from_folder_name"],
            "from_rel_path": r["from_rel_path"],
            "photo_id": r["live_photo_id"],
            "thumb_url": thumbs.get(r["live_photo_id"]) if r["live_photo_id"] else None,
        }
        for r in item_rows
    ]
    return {**_summary(row), "change": change, "total_listed": total_listed, "items": items}
