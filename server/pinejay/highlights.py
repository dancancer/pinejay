"""挑代表照片：“往年今天”和按年、按月看共用同一套标准。"""
from collections import defaultdict
from datetime import datetime, timedelta
from heapq import nlargest

from . import edits, search, tuck
from .access import OWNER, Access

APART = timedelta(hours=1)  # 同一天（往年今天是同一年）的两张要隔开，免得挑出几乎一样的
PER_MONTH = {"year": 1, "month": 12}

# 证件单据、失焦、误拍和文件夹没连上的不当代表
UNFIT = """COALESCE(v.sensitive_text,0) OR instr(COALESCE(v.scene,''),'|文档截图|')
  OR v.defects IS NOT NULL AND (instr(v.defects,'|失焦模糊|') OR instr(v.defects,'|抖动模糊|') OR instr(v.defects,'|误拍|'))
  OR p.folder_id IN (SELECT folder_id FROM folder_state WHERE status='offline')"""
# 先后依次是星标、修过、美观分、有预览、有地点、清晰度（不超过一百多万），拼成一个数，七万张也只用比一次
STAR, EDIT = 4e9, 2e9
SCORE = """COALESCE(v.aesthetic,0)*1e8 + (c.preview_edge IS NOT NULL)*2e7 + (g.photo_id IS NOT NULL)*1e7 + COALESCE(c.sharp,0)"""


def rate(conn, where: str, args: list, unfit: str = "0") -> list[tuple[float, int, str]]:
    """符合条件的每张照片：（分数，负的编号，拍摄时间）。越大越适合当代表，分数小于 0 的不适合。"""
    cur = conn.cursor()
    cur.row_factory = None
    ids = lambda sql: {-r[0] for r in cur.execute(sql)}
    # 这两样很少，先取出来再对，比让数据库逐张去查快得多
    starred = ids("SELECT l.photo_id FROM u.links l JOIN u.marks k ON k.id=l.mark_id WHERE k.starred_at IS NOT NULL")
    edited = ids(edits.EDITED_PHOTO_IDS_SQL)
    loved = starred | edited
    rows = cur.execute(f"SELECT CASE WHEN {UNFIT} OR {unfit} THEN -1.0 ELSE {SCORE} END, -p.id, p.taken_at FROM {search.FROM} WHERE {where}", args).fetchall()
    return [r if r[1] not in loved or r[0] < 0 else (r[0] + (r[1] in starred) * STAR + (r[1] in edited) * EDIT, *r[1:]) for r in rows]


def rate_ids(conn, ids: list[int]) -> list[tuple[float, int, str]]:
    """同 rate，给“往年今天”这种只有几十张的：逐张查星标和修图，只关联打分用得到的表，不扫全库。"""
    out = []
    for i in range(0, len(ids), 900):
        chunk = ids[i:i + 900]
        out += conn.execute(f"""SELECT CASE WHEN {UNFIT} THEN -1.0 ELSE {SCORE} + {search.STARRED}*{STAR} + {search.EDITED_ONE}*{EDIT} END, -p.id, p.taken_at
            FROM photos p LEFT JOIN contents c ON c.id=p.content_id LEFT JOIN vision v ON v.content_id=p.content_id LEFT JOIN places g ON g.photo_id=p.id
            WHERE p.id IN ({','.join('?' * len(chunk))})""", chunk).fetchall()
    return [tuple(r) for r in out]


def spaced(rated: list[tuple[float, int, str]], limit: int) -> list[tuple[float, int, str]]:
    """从最合适的开始挑，两张之间至少隔一小时；一叠连拍因此只会有一张。"""
    chosen, times = [], []
    for shot in sorted(rated, reverse=True):
        at = datetime.fromisoformat(shot[2][:19])
        if shot[0] < 0 or len(chosen) >= limit:
            break
        if all(abs(at - t) >= APART for t in times):
            times.append(at)
            chosen.append(shot)
    return chosen


def _choose(days: list[list], limit: int) -> list:
    """一个月里先一天一张，不够再从各天补第二张、第三张。全都不合适时用最早的一张，不让有照片的月份空着。"""
    best = [top for d in days if (top := max(d))[0] >= 0]
    if len(best) < limit:
        turns = sorted(((-n, shot) for d in days for n, shot in enumerate(spaced(d, limit))), reverse=True)
        best = [shot for _, shot in turns[:limit]]
    return nlargest(limit, best) or [min((shot for d in days for shot in d), key=lambda s: (s[2], -s[1]))]


def highlights(conn, f: dict, by: str | None, access: Access = OWNER) -> dict:
    """每个月有多少张、哪几张能代表它。月份新的在前，月份里按拍摄时间从早到晚。"""
    if by not in PER_MONTH:
        raise search.bad("by", "应为 year 或 month")
    opened, tucks = search._opened(conn, f, access), tuck.enabled(conn)
    where, args = search.build_where(opened, access, tuck_enabled=tucks)
    # 特意只看收起的那些时，才让它们当代表
    rated = rate(conn, where, args, tuck.TUCKED if tucks and f.get("tucked") != "only" else "0")
    days: dict[str, list] = defaultdict(list)
    for shot in rated:
        days[shot[2][:10]].append(shot)
    months: dict[str, list[list]] = defaultdict(list)
    for day, shots in days.items():
        months[day[:7]].append(shots)
    chosen = {m: sorted(_choose(found, PER_MONTH[by]), key=lambda s: (s[2], -s[1])) for m, found in months.items()}
    photos = _slim(conn, [-pid for shots in chosen.values() for _, pid, _ in shots])
    return {"total": len(rated), "has_videos": search._has_videos(conn, where, args, opened, len(rated)),
            "months": [{"month": m, "count": sum(map(len, months[m])), "photos": [photos[-pid] for _, pid, _ in chosen[m]]}
                       for m in sorted(months, reverse=True)]}


def _slim(conn, ids: list[int]) -> dict[int, dict]:
    """一次可能有两三千张，只带小图要用的。"""
    urls, out = search.thumb_urls(conn, ids), {}
    for i in range(0, len(ids), 900):
        chunk = ids[i:i + 900]
        rows = conn.execute(f"""SELECT p.id, p.taken_at, p.is_video, c.color FROM photos p LEFT JOIN contents c ON c.id=p.content_id
                                WHERE p.id IN ({','.join('?' * len(chunk))})""", chunk).fetchall()
        videos = search._video_infos(conn, [r["id"] for r in rows if r["is_video"]])
        for r in rows:
            out[r["id"]] = {"id": r["id"], "taken_at": r["taken_at"], "small_url": urls.get(r["id"]), "color": r["color"],
                            "video": {"duration": videos[r["id"]]["duration"]} if r["is_video"] else None}
    return out
