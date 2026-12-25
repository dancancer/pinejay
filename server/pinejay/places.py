"""把坐标换成地名，只查本地的数据，坐标不发到任何外部服务。

库里的地名一律存中文，给英文界面时才换成英文（english）。附带的数据到省和主要城市，与中国有关的归属按中国的口径，其他国家之间有争议的地方不写国家，见 tools/places/build.py。
也可以自己放一份更细的 GeoJSON（data/geo/places.geojson），每个区域的 properties 带 country、province、city（后两项可空）；它没覆盖到的地方仍用附带的数据。
"""
import gzip
import json
import logging
import math
import re
import threading
import unicodedata
from collections import defaultdict
from contextvars import ContextVar
from functools import lru_cache
from importlib import resources
from pathlib import Path

log = logging.getLogger(__name__)

UNKNOWN = (None, None, None)


def _inside(lon: float, lat: float, ring: list) -> bool:
    hit = False
    x1, y1 = ring[-1][:2]
    for point in ring:
        x2, y2 = point[:2]
        if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
            hit = not hit
        x1, y1 = x2, y2
    return hit


class Places:
    def __init__(self, features: list):
        self.areas = []
        for f in features:
            geo, props = f.get("geometry") or {}, f.get("properties") or {}
            if not props.get("country") or geo.get("type") not in ("Polygon", "MultiPolygon"):
                continue
            names = tuple(props.get(k) or None for k in ("country", "province", "city"))
            for polygon in [geo["coordinates"]] if geo["type"] == "Polygon" else geo["coordinates"]:
                xs, ys = [p[0] for p in polygon[0]], [p[1] for p in polygon[0]]
                self.areas.append((min(xs), min(ys), max(xs), max(ys), polygon, names))
        # 同一处被多个区域包含时（只有国界的和带市界的），取写得最细的
        self.areas.sort(key=lambda a: a[5].count(None))
        self.lookup = lru_cache(maxsize=20000)(self._lookup)
        self._catalog: list[tuple] | None = None

    def _lookup(self, lat: float, lon: float) -> tuple:
        for x0, y0, x1, y1, (outer, *holes), names in self.areas:
            if x0 <= lon <= x1 and y0 <= lat <= y1 and _inside(lon, lat, outer) and not any(_inside(lon, lat, h) for h in holes):
                return names
        return builtin().lookup(lat, lon)

    def center(self, country: str | None, province: str | None, city: str | None) -> tuple[float, float] | None:
        key = _place_key(country, province, city)
        best = None
        for x0, y0, x1, y1, _polygon, names in self.areas:
            if _place_key(*names) == key:
                span = (x1 - x0) * (y1 - y0)
                if best is None or span > best[0]:
                    best = (span, round((y0 + y1) / 2, 4), round((x0 + x1) / 2, 4))
        return best[1:] if best else builtin().center(country, province, city)

    @property
    def catalog(self) -> list[tuple]:
        if self._catalog is None:
            seen = {}
            for _x0, _y0, _x1, _y1, _polygon, names in self.areas:
                seen.setdefault(_place_key(*names), names)
            self._catalog = [_entry(key, named, 0) for key, named in seen.items()]
        return self._catalog


class Builtin:
    """随软件附带的数据，由 tools/places/build.py 从 Natural Earth 生成：省界加上城市的位置，城市取附近最近的一个。"""

    NEAR = 100            # 海岸线和岛屿简化过，落在外面不到 0.1 度的算最近的那块地方
    # 城市多大，管多远（公里）
    REACH = ((1_000_000, 40), (200_000, 25), (0, 12))

    def __init__(self, data: dict):
        self._lock = threading.Lock()
        self.names = [zh for zh, _ in data["names"]]
        self._en = [en for _, en in data["names"]]
        self._raw_areas = data["areas"]
        self._raw_cities = data["cities"]
        self.keys = [a[:3] for a in data["areas"]]
        self.sea = len(self.keys) - 1  # 最后一块是海面，附近没有陆地时才用
        self.cities: dict[int, list] = {}
        for x, y, n, people, name in data["cities"]:
            reach = next(km for least, km in self.REACH if people >= least)
            self.cities.setdefault(n, []).append((x / 1000, y / 1000, reach, name, people))
        self.lookup = lru_cache(maxsize=20000)(self._lookup)
        # 多边形解码、英文映射、搜索清单和中心点按需构建，避免首次调用候选接口时做无关计算
        self._areas: list | None = None
        self._english_map: dict | None = None
        self._catalog_entries: list | None = None
        self._centers_map: tuple[dict, dict] | None = None

    @property
    def areas(self) -> list:
        if self._areas is None:
            with self._lock:
                if self._areas is None:
                    areas = []
                    for n, (_, _, _, polygons) in enumerate(self._raw_areas):
                        for rings in polygons:
                            outer, *holes = [_points(r) for r in rings]
                            xs, ys = [p[0] for p in outer], [p[1] for p in outer]
                            areas.append((min(xs), min(ys), max(xs), max(ys), outer, holes, n))
                    self._areas = areas
        return self._areas

    @property
    def english(self) -> dict:
        if self._english_map is None:
            with self._lock:
                if self._english_map is None:
                    self._english_map = self._build_english()
        return self._english_map

    def _build_english(self) -> dict:
        """(国家, 省, 市) 的中文简称 → 该级的英文；没有的级别为 None。"""
        short_zh = [short(s) for s in self.names]
        s_of = lambda i: short_zh[i] if i >= 0 else None
        found = defaultdict(list)
        for country, province, city, _ in self._raw_areas:
            for level, i in enumerate((country, province, city)):
                if i >= 0:
                    found[tuple(s_of(x) if n <= level else None for n, x in enumerate((country, province, city)))].append(self._en[i])
        for _, _, n, _people, i in sorted(self._raw_cities, key=lambda c: -c[3]):  # 同名的以大的为准
            country, province, _ = self.keys[n]
            found[(s_of(country), s_of(province), s_of(i))].append(self._en[i])
        out = {}
        for key, names in found.items():
            # 同一个中文名对应几个不同的地方时说不准是哪个，除非只是长短写法不同
            least = min(names, key=len)
            if key[2] or all(n.startswith(least) for n in names):
                out[key] = names[0] if key[2] else least
        return out

    def _lookup(self, lat: float, lon: float) -> tuple:
        n = self._area(lon * 1000, lat * 1000)
        if n is None:
            return UNKNOWN
        country, province, city = self.keys[n]
        if city < 0:
            squeeze = math.cos(math.radians(lat))
            away = [(math.hypot((x - lon) * squeeze, y - lat) * 111.2 / reach, name) for x, y, reach, name, _ in self.cities.get(n, ())]
            best = min(away, default=(2, -1))
            city = best[1] if best[0] <= 1 else -1
        named = tuple(self.names[i] if i >= 0 else None for i in (country, province, city))
        return (*named[:2], None) if named[2] and named[1] in (named[2], named[2] + "市") else named

    def _area(self, x: float, y: float) -> int | None:
        near, at_sea = [], None
        for x0, y0, x1, y1, outer, holes, n in self.areas:
            if not (x0 - self.NEAR <= x <= x1 + self.NEAR and y0 - self.NEAR <= y <= y1 + self.NEAR):
                continue
            if x0 <= x <= x1 and y0 <= y <= y1 and _inside(x, y, outer) and not any(_inside(x, y, h) for h in holes):
                if n != self.sea:
                    return n
                at_sea = n
            elif n != self.sea:
                near.append((outer, n))
        squeeze = math.cos(math.radians(y / 1000))
        best = min(((_away(x, y, outer, squeeze), n) for outer, n in near), default=(self.NEAR + 1, None))
        return best[1] if best[0] <= self.NEAR else at_sea

    def _iter_places(self):
        """按城市人口降序、再按区域顺序遍历内置地名（省去与直辖市同名的市级）。"""
        short_zh = [short(s) for s in self.names]
        seen = set()
        for x, y, n, people, ci in sorted(self._raw_cities, key=lambda c: -c[3]):
            c_i, p_i, _ = self.keys[n]
            if p_i >= 0 and self.names[p_i] in (self.names[ci], self.names[ci] + "市"):
                ci = -1
            key = (short_zh[c_i] if c_i >= 0 else None, short_zh[p_i] if p_i >= 0 else None, short_zh[ci] if ci >= 0 else None)
            if key[1] and key[2] == key[1]:
                key = (key[0], key[1], None)
            if key not in seen:
                seen.add(key)
                yield key, (c_i, p_i, ci), people, (round(y / 1000, 4), round(x / 1000, 4)), -1
        for n in (*range(self.sea), self.sea):
            c_i, p_i, t_i = self.keys[n]
            if c_i < 0 and p_i < 0 and t_i < 0:
                continue
            key = (short_zh[c_i] if c_i >= 0 else None, short_zh[p_i] if p_i >= 0 else None, short_zh[t_i] if t_i >= 0 else None)
            if key[1] and key[2] == key[1]:
                key = (key[0], key[1], None)
            if key not in seen:
                seen.add(key)
                yield key, (c_i, p_i, t_i), 0, None, n

    @property
    def catalog(self) -> list[tuple]:
        if self._catalog_entries is None:
            with self._lock:
                if self._catalog_entries is None:
                    zh, plain_en = self.names, [_plain(s) for s in self._en]
                    entries = []
                    for key, (c_i, p_i, t_i), pop, _spot, _area_n in self._iter_places():
                        named = (zh[c_i] if c_i >= 0 else None, zh[p_i] if p_i >= 0 else None, zh[t_i] if t_i >= 0 else None)
                        en_plain = (plain_en[c_i] if c_i >= 0 else "", plain_en[p_i] if p_i >= 0 else "", plain_en[t_i] if t_i >= 0 else "")
                        entries.append(_make_entry(key, named, pop, en_plain))
                    self._catalog_entries = entries
        return self._catalog_entries

    @property
    def _centers(self) -> tuple[dict, dict]:
        if self._centers_map is None:
            with self._lock:
                if self._centers_map is None:
                    area_box: dict[int, tuple[int, float, float]] = {}
                    for x0, y0, x1, y1, _outer, _holes, n in self.areas:
                        span = (x1 - x0) * (y1 - y0)
                        if n not in area_box or span > area_box[n][0]:
                            area_box[n] = (span, round((y0 + y1) / 2000, 4), round((x0 + x1) / 2000, 4))
                    centers: dict[tuple, tuple[float, float]] = {}
                    by_country_city: dict[tuple[str, str], tuple[float, float]] = {}
                    for key, _idx, _pop, spot, area_n in self._iter_places():
                        if spot is None and area_n in area_box:
                            spot = area_box[area_n][1:]
                        if spot is not None:
                            centers.setdefault(key, spot)
                            if key[0] and (key[2] or key[1]):
                                by_country_city.setdefault((key[0], key[2] or key[1]), spot)
                    # 只细分到市、没有单独省级多边形的省（如台湾省），用省内已有中心点兜底
                    for key, spot in list(centers.items()):
                        if key[1] and key[2]:
                            centers.setdefault((key[0], key[1], None), spot)
                    self._centers_map = (centers, by_country_city)
        return self._centers_map

    def center(self, country: str | None, province: str | None, city: str | None) -> tuple[float, float] | None:
        centers, by_country_city = self._centers
        key = _place_key(country, province, city)
        if key in centers:
            return centers[key]
        if key[0] and not key[1] and key[2]:
            return by_country_city.get((key[0], key[2]))
        return None


def _points(flat: list[int]) -> list[tuple[int, int]]:
    out, x, y = [], 0, 0
    for dx, dy in zip(flat[::2], flat[1::2]):
        x, y = x + dx, y + dy
        out.append((x, y))
    return out


def _away(x: float, y: float, ring: list, squeeze: float) -> float:
    """到边线最近处的距离，单位同坐标；经度按纬度折算。"""
    best = math.inf
    ax, ay = (ring[-1][0] - x) * squeeze, ring[-1][1] - y
    for px, py in ring:
        bx, by = (px - x) * squeeze, py - y
        dx, dy = bx - ax, by - ay
        size = dx * dx + dy * dy
        t = max(0.0, min(1.0, -(ax * dx + ay * dy) / size)) if size else 0.0
        best = min(best, math.hypot(ax + t * dx, ay + t * dy))
        ax, ay = bx, by
    return best


def short(name: str) -> str:
    """口头上的叫法：山西省 → 山西，新疆维吾尔自治区 → 新疆。同一处不同写法也因此归到一起。"""
    cut = re.sub(r"(壮族|回族|维吾尔)?自治区$|特别行政区$|[省市]$", "", name)
    return cut if len(cut) >= 2 else name


def _key(*names) -> tuple:
    return tuple(n and short(n) for n in names)


def _place_key(country: str | None, province: str | None, city: str | None) -> tuple:
    """去重和查中心点用的规范键：直辖市等省市同名时省去市这一级。"""
    c, p, t = _key(country, province, city)
    return (c, p, None) if p and t == p else (c, p, t)


_SEP = re.compile(r"[\s,，、/·]+")
_PART_SEP = re.compile(r"[,，、/]+")


def _plain(text: str) -> str:
    if text.isascii():
        return text.casefold()
    # 中文字符在 0x3000 以上不含组合变音符，跳过 NFD 归一化
    if any(0x0080 <= ord(c) < 0x3000 for c in text):
        return "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c)).casefold()
    return text.casefold()


def _make_entry(key: tuple, named: tuple, pop: int, en_plain: tuple[str, str, str]) -> tuple:
    c, p, t = named
    sc, sp, st = key
    leaf_zh = t or p or c or ""
    leaf_short = st or sp or sc or ""
    leaf_en = en_plain[2] or en_plain[1] or en_plain[0] or ""
    raw_zh = [x for x in named if x]
    short_zh = [x for x in key if x]
    # 同时保留空格分隔与无空格连写（省+市、国+市等），兼容“浙江杭州”“浙江省杭州”“日本京都”“中国杭州”
    combos = [" ".join(raw_zh), "".join(raw_zh), "".join(short_zh)]
    if p and st:
        combos.append(p + st)
    if sp and t:
        combos.append(sp + t)
    if c and t:
        combos.append(c + t)
    if sc and st:
        combos.append(sc + st)
    if sc and sp:
        combos.append(sc + sp)
    full = " ".join(dict.fromkeys([*(x.casefold() for x in combos if x), *(x for x in en_plain if x)]))
    return (key, named, pop, leaf_zh.casefold(), leaf_short.casefold(), leaf_en, full)


def _entry(key: tuple, named: tuple, pop: int) -> tuple:
    en = english(*named)
    return _make_entry(key, named, pop, tuple(_plain(x) if x else "" for x in en))


@lru_cache(maxsize=20000)
def english(country: str | None, province: str | None, city: str | None) -> tuple:
    """中文地名换成英文，认不出的（多半是用户自己写的）原样留着。"""
    known, (c, p, t) = builtin().english, _key(country, province, city)
    return (country and known.get((c, None, None), country), province and known.get((c, p, None), province), city and known.get((c, p, t), city))


@lru_cache(maxsize=20000)
def english_text(*names) -> str:
    """供搜索用的英文地名，不带变音符号的写法也放进去：输入 zurich 能找到 Zürich。"""
    text = " ".join(filter(None, english(*names)))
    plain = "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c))
    return text if plain == unicodedata.normalize("NFD", text) else f"{text} {plain}"


# 这次请求要用的语言。接口层按请求头设好，拼结果的地方不必层层往下传
language: ContextVar[str] = ContextVar("language", default="zh")


def shown(country: str | None, province: str | None, city: str | None) -> tuple:
    return english(country, province, city) if language.get() == "en" else (country, province, city)


def display_name(country: str | None, province: str | None, city: str | None) -> str:
    """按当前语言拼出界面展示用的地名。"""
    parts = list(dict.fromkeys(filter(None, shown(country, province, city))))
    return ", ".join(reversed(parts)) if language.get() == "en" else " ".join(parts)


def suggest(conn, q: str, names: Places | Builtin | None = None, limit: int = 8) -> list[dict]:
    """根据输入给出地点候选：优先照片库里已有的，再从附带地名数据补全，最多 limit 条。"""
    from . import copies
    library = [(tuple(r[:3]), r[3]) for r in conn.execute(
        f"""SELECT g.country, g.province, g.city, COUNT(*) FROM places g JOIN photos p ON p.id=g.photo_id
            WHERE (g.country IS NOT NULL OR g.province IS NOT NULL OR g.city IS NOT NULL) AND {copies.SHOWN}
            GROUP BY 1, 2, 3 ORDER BY 4 DESC""")]
    text = _plain(q.strip())
    raw_terms = [t for t in _SEP.split(text) if t]
    terms = [short(t) for t in raw_terms]
    as_item = lambda named: {"country": named[0], "province": named[1], "city": named[2], "name": display_name(*named)}
    if not terms:
        seen, out = set(), []
        for named, _ in library:
            key = _place_key(*named)
            if key not in seen:
                seen.add(key)
                out.append(as_item(named))
                if len(out) >= limit:
                    break
        return out

    joined = " ".join(terms)
    parts = [short(p.strip()) for p in _PART_SEP.split(text) if p.strip()]
    focus = tuple(dict.fromkeys([joined, terms[0], terms[-1], parts[0], parts[-1]]))
    single = terms[0] if len(terms) == 1 else ""
    hits: dict[tuple, tuple] = {}

    def consider(entry: tuple, count: int) -> None:
        key, named, pop, lzh, lshort, len_, full = entry
        if not all(t in full for t in terms):
            return
        exact = any(t in (lzh, lshort, len_) for t in focus) or bool(single and lshort and single.endswith(lshort))
        prefix = not exact and any(x.startswith(t) for t in focus for x in (lzh, lshort, len_) if x)
        # 精确命中末级地名最靠前，其次前缀命中；同一档里优先库里已有的，再按人口排序
        score = (0 if exact else 1 if prefix else 2, 0 if count else 1, -count, 0 if pop else 1, -pop, 0 if named[2] else 1, len(lzh))
        prev = hits.get(key)
        if prev is None or score < prev[0]:
            hits[key] = (score, named)

    lib_counts: dict[tuple, int] = defaultdict(int)
    lib_named: dict[tuple, tuple] = {}
    for named, n in library:
        key = _place_key(*named)
        lib_counts[key] += n
        lib_named.setdefault(key, named)
    for key, named in lib_named.items():
        consider(_entry(key, named, 0), lib_counts[key])
    if isinstance(names, Places):
        for entry in names.catalog:
            if entry[0] not in lib_counts:
                consider(entry, 0)
    for entry in builtin().catalog:
        consider(entry, lib_counts.get(entry[0], 0))

    return [as_item(named) for _, named in sorted(hits.values(), key=lambda x: x[0])[:limit]]


_CHINA_PARTS = {"台湾": "台湾省", "香港": "香港特别行政区", "澳门": "澳门特别行政区", "Taiwan": "台湾省", "Hong Kong": "香港特别行政区",
                "Hongkong": "香港特别行政区", "Macau": "澳门特别行政区", "Macao": "澳门特别行政区"}


def tidy(country: str | None, province: str | None, city: str | None) -> tuple:
    """模型判断或用户填写的地名也统一写法：台湾、香港、澳门写在中国下面。"""
    part = next((full for short, full in _CHINA_PARTS.items() if country and short.casefold() in country.casefold()), None)
    if part is None:
        return country, province, city
    if province and any(short.casefold() in province.casefold() for short in _CHINA_PARTS):
        province = None
    return "中国", part, city or province


_builtin_lock = threading.Lock()
_builtin: Builtin | None = None


def builtin() -> Builtin:
    global _builtin
    if _builtin is None:
        with _builtin_lock:
            if _builtin is None:
                with resources.files(__package__).joinpath("data/places.json.gz").open("rb") as f:
                    _builtin = Builtin(json.loads(gzip.decompress(f.read())))
    return _builtin


def warmup(path: Path | None = None) -> None:
    """服务启动后在后台提前读好地名和候选清单，避免第一次打开改地点时卡顿。"""
    loaded = load(path) if path is not None else builtin()
    _ = builtin().catalog
    if isinstance(loaded, Places):
        _ = loaded.catalog


_loaded: tuple | None = None


def load(path: Path) -> Places | Builtin:
    """用户自己放了数据就先查那份，按文件修改时间缓存，换了不用重启；没有就用附带的。"""
    global _loaded
    if not path.exists():
        return builtin()
    key = (path, path.stat().st_mtime)
    if _loaded is None or _loaded[0] != key:
        try:
            _loaded = (key, Places(json.loads(path.read_text(encoding="utf-8"))["features"]))
        except (ValueError, KeyError, OSError) as exc:
            log.warning("地名数据 %s 读不了，改用附带的：%s", path, exc)
            _loaded = (key, builtin())
    return _loaded[1]
