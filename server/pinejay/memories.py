"""往年今天：按设备本地日期挑选往年同日（或前后 3 天）最具代表性的照片。"""
import calendar
import re
from collections import defaultdict
from datetime import date, timedelta

from . import highlights, search, tuck
from .access import OWNER, Access

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
RELIABLE_SRC = ("camera", "clock", "zone", "manual")
PER_YEAR = 2
CHUNK_YEARS = 30


def _parse_date(raw: str | None) -> date:
    if not raw or not DATE_RE.fullmatch(raw):
        raise search.bad("date", "应为 YYYY-MM-DD 格式的日期")
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise search.bad("date", "日期无效") from None


def _exact_windows(target: date, min_year: int) -> list[tuple[int, str, str]]:
    out = []
    # 平年 2 月 28 日并入往年闰年的 2 月 29 日
    merge_feb29 = target.month == 2 and target.day == 28 and not calendar.isleap(target.year)
    for y in range(target.year - 1, min_year - 1, -1):
        if merge_feb29:
            out.append((y, f"{y:04d}-02-28", f"{y:04d}-03-01"))
        elif target.month == 2 and target.day == 29:
            if calendar.isleap(y):
                out.append((y, f"{y:04d}-02-29", f"{y:04d}-03-01"))
        else:
            d = date(y, target.month, target.day)
            out.append((y, d.isoformat(), (d + timedelta(days=1)).isoformat()))
    return out


def _nearby_windows(target: date, min_year: int) -> list[tuple[int, str, str]]:
    out = []
    for y in range(target.year - 1, min_year - 1, -1):
        anchor = date(y, 2, 28) if (target.month == 2 and target.day == 29 and not calendar.isleap(y)) else date(y, target.month, target.day)
        start = anchor - timedelta(days=3)
        end = min(anchor + timedelta(days=4), target)
        if start < end:
            out.append((y, start.isoformat(), end.isoformat()))
    return out


def _fetch_candidates(conn, windows: list[tuple[int, str, str]], access: Access) -> list:
    if not windows:
        return []
    f_sql, f_args = access.folder_clause("p")
    extra = f" AND {f_sql}" if f_sql else ""
    src_in = ",".join(f"'{s}'" for s in RELIABLE_SRC)
    branch = (f"SELECT ? AS anchor_year, p.id "
              f"FROM photos p "
              f"WHERE p.taken_at >= ? AND p.taken_at < ? AND p.taken_src IN ({src_in}) "
              f"AND {tuck.shown(conn)}{extra}")
    rows = []
    # 分块 UNION ALL，每段走 photos_taken 索引范围扫描，7 万张库仅触碰目标日期窗口的几百行
    for i in range(0, len(windows), CHUNK_YEARS):
        chunk = windows[i:i + CHUNK_YEARS]
        sql = " UNION ALL ".join(branch for _ in chunk)
        args = []
        for y, start, end in chunk:
            args.extend((y, start, end, *f_args))
        rows.extend(conn.execute(sql, args).fetchall())
    return rows


def _pick(conn, windows: list[tuple[int, str, str]], access: Access) -> list[tuple[int, int]]:
    # 去重：窗口按年倒序，跨年边缘如有同一张照片命中只保留第一条
    year_of: dict[int, int] = {}
    for r in _fetch_candidates(conn, windows, access):
        year_of.setdefault(r["id"], r["anchor_year"])
    ids = list(year_of)
    by_year: dict[int, list] = defaultdict(list)
    for i in range(0, len(ids), 900):
        chunk = ids[i:i + 900]
        for shot in highlights.rate(conn, f"p.id IN ({','.join('?' * len(chunk))})", chunk):
            by_year[year_of[-shot[1]]].append(shot)
    return [(y, -pid) for y in sorted(by_year, reverse=True) for _, pid, _ in highlights.spaced(by_year[y], PER_YEAR)]


def on_this_day(conn, raw_date: str | None, access: Access = OWNER) -> dict:
    """返回某设备本地日期的“往年今天”；当天没有则找前后 3 天（往年这几天）。"""
    target = _parse_date(raw_date)
    first = conn.execute(
        "SELECT substr(taken_at, 1, 4) FROM photos WHERE taken_at >= '1900' AND taken_at < ? ORDER BY taken_at ASC LIMIT 1",
        (f"{target.year:04d}-01-01",),
    ).fetchone()
    if not first:
        return {"date": raw_date, "mode": "empty", "items": []}
    try:
        min_year = max(1900, int(first[0]) - 1)
    except (TypeError, ValueError):
        return {"date": raw_date, "mode": "empty", "items": []}
    if min_year >= target.year:
        return {"date": raw_date, "mode": "empty", "items": []}

    mode = "exact"
    chosen = _pick(conn, _exact_windows(target, min_year), access)
    if not chosen:
        chosen = _pick(conn, _nearby_windows(target, min_year), access)
        mode = "nearby" if chosen else "empty"
    if not chosen:
        return {"date": raw_date, "mode": "empty", "items": []}

    fetched = {p["id"]: p for p in search._fetch(conn, [pid for _, pid in chosen], access=access)}
    items = [{"year": y, "years_ago": target.year - y, "photo": fetched[pid]} for y, pid in chosen if pid in fetched]
    return {"date": raw_date, "mode": mode if items else "empty", "items": items}
