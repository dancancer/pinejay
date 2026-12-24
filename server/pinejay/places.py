"""把坐标换成地名，只查本地的数据，坐标不发到任何外部服务。

附带的数据到省和主要城市，与中国有关的归属按中国的口径，其他国家之间有争议的地方不写国家，见 tools/places/build.py。
也可以自己放一份更细的 GeoJSON（data/geo/places.geojson），每个区域的 properties 带 country、province、city（后两项可空）。
"""
import gzip
import json
import logging
import math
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

    def _lookup(self, lat: float, lon: float) -> tuple:
        for x0, y0, x1, y1, (outer, *holes), names in self.areas:
            if x0 <= lon <= x1 and y0 <= lat <= y1 and _inside(lon, lat, outer) and not any(_inside(lon, lat, h) for h in holes):
                return names
        return UNKNOWN


class Builtin:
    """随软件附带的数据，由 tools/places/build.py 从 Natural Earth 生成：省界加上城市的位置，城市取附近最近的一个。"""

    NEAR = 100            # 海岸线和岛屿简化过，落在外面不到 0.1 度的算最近的那块地方
    # 城市多大，管多远（公里）
    REACH = ((1_000_000, 40), (200_000, 25), (0, 12))

    def __init__(self, data: dict):
        self.names = [zh for zh, _ in data["names"]]
        self.areas = []
        for n, (country, province, city, polygons) in enumerate(data["areas"]):
            for rings in polygons:
                outer, *holes = [_points(r) for r in rings]
                xs, ys = [p[0] for p in outer], [p[1] for p in outer]
                self.areas.append((min(xs), min(ys), max(xs), max(ys), outer, holes, n))
        self.keys = [a[:3] for a in data["areas"]]
        self.sea = len(self.keys) - 1  # 最后一块是海面，附近没有陆地时才用
        self.cities: dict[int, list] = {}
        for x, y, n, people, name in data["cities"]:
            reach = next(km for least, km in self.REACH if people >= least)
            self.cities.setdefault(n, []).append((x / 1000, y / 1000, reach, name))
        self.lookup = lru_cache(maxsize=20000)(self._lookup)

    def _lookup(self, lat: float, lon: float) -> tuple:
        n = self._area(lon * 1000, lat * 1000)
        if n is None:
            return UNKNOWN
        country, province, city = self.keys[n]
        if city < 0:
            squeeze = math.cos(math.radians(lat))
            away = [(math.hypot((x - lon) * squeeze, y - lat) * 111.2 / reach, name) for x, y, reach, name in self.cities.get(n, ())]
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


_CHINA_PARTS = {"台湾": "台湾省", "香港": "香港特别行政区", "澳门": "澳门特别行政区"}


def tidy(country: str | None, province: str | None, city: str | None) -> tuple:
    """模型判断或用户填写的地名也统一写法：台湾、香港、澳门写在中国下面。"""
    part = next((full for short, full in _CHINA_PARTS.items() if country and short in country), None)
    if part is None:
        return country, province, city
    if province and any(short in province for short in _CHINA_PARTS):
        province = None
    return "中国", part, city or province


@lru_cache(maxsize=1)
def builtin() -> Builtin:
    with resources.files(__package__).joinpath("data/places.json.gz").open("rb") as f:
        return Builtin(json.loads(gzip.decompress(f.read())))


_loaded: tuple | None = None


def load(path: Path) -> Places | Builtin:
    """用户自己放了数据就用那份，按文件修改时间缓存，换了不用重启；没有就用附带的。"""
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
