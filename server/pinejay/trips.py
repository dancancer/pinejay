"""从时间和地点里认出一次次旅行：离开常住的地方，连着几天都在外面拍照。

只看照片的时间和地点，不用模型。结果随时可以重算，存在 library.db 的 state 里；想留下来就存成相册。
"""
import json
import math
from collections import Counter, defaultdict
from datetime import date, timedelta

from . import places, tuck
from .access import OWNER, Access

AWAY_KM = 80         # 离常住地这么远才算出门
GAP_DAYS = 2         # 中间最多隔几天没有照片
MIN_DAYS = 2
MIN_PHOTOS = 8
PASSING = 0.08       # 占比低于它的地方不写进标题
MAX_DAYS = 60        # 再长的多半是搬去住了
CELL = 0.5           # 找常住地时把地图分成的格子，度
KEY = "trips"


def distance_km(a, b) -> float:
    x = math.radians(b[1] - a[1]) * math.cos(math.radians((a[0] + b[0]) / 2))
    return 6371 * math.hypot(x, math.radians(b[0] - a[0]))


def _homes(days: dict[date, tuple]) -> dict[int, tuple]:
    """每一年常住在哪：连同前后各一年，有照片的天数最多的地方。人会搬家，所以分年看。"""
    cells: dict[int, Counter] = defaultdict(Counter)
    spots: dict[tuple, list] = defaultdict(list)
    for day, (lat, lon) in days.items():
        cell = round(lat / CELL), round(lon / CELL)
        cells[day.year][cell] += 1
        spots[cell].append((lat, lon))
    out = {}
    for year in cells:
        total = Counter(cells[year])
        for near in (year - 1, year + 1):
            total.update(cells.get(near, {}))
        best = max(total, key=lambda c: (cells[year][c] * 2 + total[c], c))
        around = spots[best]
        out[year] = sum(p[0] for p in around) / len(around), sum(p[1] for p in around) / len(around)
    return out


def _title(names: Counter, home: tuple, english: bool = False) -> str | None:
    """去了哪里：一两个城市就写城市，多了写省，出国写国家。names 是 (国家, 省, 市) 各有几张，home 是常住地的 (国家, 省, 市)。"""
    count: Counter = Counter()
    for key, n in names.items():
        count[tuple(x and places.short(x) for x in key)] += n
    home = tuple(x and places.short(x) for x in home)
    away = Counter({k: n for k, n in count.items() if k[0] != home[0] or k[1] and k[1] != home[1]}) or count

    def most(level: int) -> list[str]:
        """这一级的地名，多的在前；只拍了几张的多半是路过，不写。"""
        found = Counter()
        for key, n in away.items():
            if key[level]:
                found[key[level]] += n
        return [name for name, n in found.most_common() if n >= found.total() * PASSING]

    def say(level: int, chosen: list[str]) -> str:
        if english:
            chosen = [next(places.english(*k)[level] for k in away if k[level] == name) for name in chosen]
            return " & ".join(x for x in (", ".join(chosen[:-1]), *chosen[-1:]) if x)
        return "、".join(chosen)

    countries, provinces, cities = most(0), most(1), most(2)
    if len(countries) > 1:
        return say(0, [c for c in countries if c != home[0]][:3])
    abroad = bool(countries) and countries[0] != home[0]
    # 有的照片只知道省，光写城市会漏掉别的省
    known = {key[1] for key in away if key[2]}
    text = say(2, cities) if cities and len(cities) <= 2 and set(provinces) <= known else say(1, provinces[:3] if len(provinces) <= 2 or not abroad else [])
    country = say(0, countries[:1])
    if not abroad or not countries:
        return text or country or None
    if not text or country in text:
        return country
    return f"{text}, {country}" if english else f"{country} {text}"


def find(rows) -> list[dict]:
    """rows 是 (编号, 拍摄时间, 纬度, 经度, 国家, 省, 市)，没有地点的后几项为空；返回的旅行从近到远。"""
    shots: dict[date, list] = defaultdict(list)
    for r in rows:
        shots[date.fromisoformat(r[1][:10])].append(r)
    days = {}
    for day, group in shots.items():
        placed = sorted((r[2], r[3]) for r in group if r[2] is not None)
        if placed:  # 取当天居中的一张，不受个别飞出去的定位影响
            days[day] = placed[len(placed) // 2]
    homes = _homes(days)
    names = {day: Counter(tuple(r[4:7]) for r in group if any(r[4:7])) for day, group in shots.items()}
    at_home = {day for day in days if distance_km(days[day], homes[day.year]) < AWAY_KM}
    home_names: dict[int, Counter] = defaultdict(Counter)
    for day in at_home:
        home_names[day.year].update(names[day])

    out, run = [], []

    def close():
        if run and (run[-1] - run[0]).days + 1 >= MIN_DAYS and (run[-1] - run[0]).days < MAX_DAYS:
            during = [r for n in range((run[-1] - run[0]).days + 1) for r in shots.get(run[0] + timedelta(n), ())]
            home = (home_names[run[0].year] or sum(home_names.values(), Counter())).most_common(1)
            went, lives = sum((names[day] for day in run), Counter()), home[0][0] if home else (None, None, None)
            title = _title(went, lives)
            if len(during) >= MIN_PHOTOS and title:
                out.append({"title": title, "title_en": _title(went, lives, english=True), "from": run[0].isoformat(), "to": run[-1].isoformat(), "photos": len(during), "ids": [r[0] for r in during]})

    for day in sorted(days):
        if day in at_home:
            close()
            run = []
        elif run and (day - run[-1]).days > GAP_DAYS + 1:
            close()
            run = [day]
        else:
            run.append(day)
    close()
    return out[::-1]


def _compute(conn, access: Access = OWNER) -> list[dict]:
    f_sql, f_args = access.folder_clause("p")
    extra = f" AND {f_sql}" if f_sql else ""
    shown = tuck.shown(conn)
    rows = conn.execute(
        f"""SELECT p.id, p.taken_at, g.lat, g.lon, g.country, g.province, g.city FROM photos p LEFT JOIN places g ON g.photo_id=p.id
            WHERE {shown} AND p.taken_src NOT IN ('folder','file'){extra}""",
        f_args,
    ).fetchall()
    found = find([tuple(r) for r in rows]) if any(r["lat"] is not None for r in rows) else []
    for trip in found:
        ids = trip.pop("ids")
        # 封面：先要加过星标的，再要模型觉得好看的，都没有就取中间一张
        best = conn.execute(f"""SELECT p.id FROM photos p LEFT JOIN vision v ON v.content_id=p.content_id
                                WHERE p.id IN ({','.join('?' * len(ids[:5000]))})
                                ORDER BY EXISTS(SELECT 1 FROM u.links l JOIN u.marks k ON k.id=l.mark_id WHERE l.photo_id=p.id AND k.starred_at IS NOT NULL) DESC,
                                         COALESCE(v.aesthetic, 0) DESC, abs(p.id - ?) LIMIT 1""", (*ids[:5000], ids[len(ids) // 2])).fetchone()
        trip["cover_photo_id"] = best[0]
    return found


def refresh(store) -> None:
    conn = store.conn
    found = _compute(conn)
    text = json.dumps(found, ensure_ascii=False)
    if text != (_stored(conn) or "[]"):
        with store.tx() as c:
            c.execute("INSERT OR REPLACE INTO main.state(key, value) VALUES(?, ?)", (KEY, text))


def _stored(conn) -> str | None:
    row = conn.execute("SELECT value FROM main.state WHERE key=?", (KEY,)).fetchone()
    return row[0] if row else None


def listing(conn, access: Access = OWNER) -> list[dict]:
    from . import search
    # 有隐藏文件夹时不复用主人的旅行缓存，按可见照片重新识别
    found = _compute(conn, access) if access.has_hidden else json.loads(_stored(conn) or "[]")
    covers = search.cover_urls(conn, [trip.get("cover_photo_id") for trip in found])
    for trip in found:
        english = trip.pop("title_en", trip["title"])
        if places.language.get() == "en":
            trip["title"] = english
        trip["cover_url"] = covers.get(trip.get("cover_photo_id"))
    return found
