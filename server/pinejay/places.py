"""把坐标换成地名，只查本地的边界数据，坐标不发到任何外部服务。

数据是可选的 GeoJSON（data/geo/places.geojson），每个区域的 properties 带 country、province、city（后两项可空）。
Pinejay 目前不附带这份数据；没有它时坐标照常可用，只是没有地名。
"""
import json
import logging
from functools import lru_cache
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


_loaded: tuple | None = None


def load(path: Path) -> Places:
    """按文件修改时间缓存；换了数据文件不用重启。"""
    global _loaded
    key = (path, path.stat().st_mtime if path.exists() else None)
    if _loaded is None or _loaded[0] != key:
        features = []
        if key[1]:
            try:
                features = json.loads(path.read_text(encoding="utf-8"))["features"]
            except (ValueError, KeyError, OSError) as exc:
                log.warning("地名数据 %s 读不了，按没有处理：%s", path, exc)
        _loaded = (key, Places(features))
    return _loaded[1]
