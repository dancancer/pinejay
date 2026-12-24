"""生成随软件附带的地名数据 server/pinejay/data/places.json.gz。

    uv run --no-project --with shapely==2.1.2 --with babel==2.17.0 python tools/places/build.py 数据目录

只改了 names.py 里的更正时，把“数据目录”换成 --names，不用重新下载原始数据。

数据目录里放 Natural Earth v5.1.2（公有领域）的两个文件：ne_10m_admin_1_states_provinces.geojson、ne_10m_populated_places.geojson。

归属的处理：原始数据按实际控制来标。这里与中国有关的一律按中国的口径（台湾、香港、澳门、藏南、钓鱼岛、南海诸岛等都写中国）；
其他国家之间有争议的地方只写地区名，不写国家。手画的几块范围只求照片落在里面时写对，不是精确的界线。
"""
import gzip
import json
import sys
from pathlib import Path

import shapely
from babel import Locale
from names import polish
from shapely.geometry import Polygon, box, shape

SCALE = 1000          # 坐标存成千分之一度的整数，约 100 米
SIMPLIFY = 0.008
CHINA = ("中国", "China")
ZH, EN = Locale("zh").territories, Locale("en").territories

HONG_KONG, MACAU = ("香港特别行政区", "Hong Kong"), ("澳门特别行政区", "Macau")
TAIWAN, FUJIAN, HAINAN, GUANGDONG = ("台湾省", "Taiwan"), ("福建省", "Fujian"), ("海南省", "Hainan"), ("广东省", "Guangdong")
XIZANG, HEILONGJIANG = ("西藏自治区", "Xizang"), ("黑龙江省", "Heilongjiang")
SANSHA = ("三沙市", "Sansha")

# 其他国家之间有争议：只写地区，不写国家
NO_COUNTRY = {("Russia", "Crimea"), ("Russia", "Sevastopol"), ("India", "Jammu and Kashmir"), ("India", "Ladakh"), ("Pakistan", "Azad Kashmir"),
              ("Pakistan", "Northern Areas"), ("Georgia", "Abkhazia"), ("Syria", "Quneitra"), ("Israel", "Jerusalem")}
NO_COUNTRY_ADMIN = {"Kosovo", "Northern Cyprus", "Western Sahara", "Siachen Glacier", "Somaliland", "Falkland Islands"}
# 断续线内的海域，沿线内侧粗画；只用来认岛礁和海面，不盖过别国的陆地
SOUTH_CHINA_SEA = Polygon([(109.9, 16.0), (110.1, 12.0), (108.4, 7.0), (111.7, 3.5), (112.8, 3.7), (115.6, 7.2), (118.4, 10.9), (119.0, 15.1), (119.9, 18.1),
                           (120.8, 20.6), (118.5, 21.9), (114.5, 21.3), (111.0, 19.6)])


def main(source: Path, target: Path) -> None:
    load = lambda name: json.loads((source / f"ne_10m_{name}.geojson").read_text(encoding="utf-8"))["features"]
    raw = [(f["properties"], shapely.make_valid(shape(f["geometry"]))) for f in load("admin_1_states_provinces")]
    land = {k: shapely.union_all([g for p, g in raw if p["admin"] == k]) for k in ("India", "Bhutan", "Russia", "Israel", "Syria")}
    arunachal = next(g for p, g in raw if p["name"] == "Arunachal Pradesh")

    # (国家, 省, 市, 范围)，先到先得
    special = [
        (CHINA, TAIWAN, ("钓鱼岛", "Diaoyu Dao"), box(123.3, 25.6, 124.7, 26.1)),
        (CHINA, FUJIAN, ("连江县", "Lianjiang"), box(119.85, 25.9, 120.55, 26.42)),                       # 马祖
        (CHINA, XIZANG, None, arunachal.difference(box(95.0, 26.0, 98.0, 27.75))),                        # 藏南，东南角不在内
        (CHINA, XIZANG, None, box(79.2, 32.4, 79.8, 33.0).intersection(land["India"])),                   # 巴里加斯
        (CHINA, XIZANG, None, box(88.88, 27.2, 89.1, 27.4).intersection(land["Bhutan"])),                 # 洞朗
        (CHINA, HEILONGJIANG, ("佳木斯市", "Jiamusi"), box(134.2, 48.2, 134.68, 48.45).intersection(land["Russia"])),  # 黑瞎子岛西侧
        (CHINA, GUANGDONG, ("东沙群岛", "Dongsha Qundao"), box(116.4, 20.4, 117.1, 21.0)),
        (None, ("戈兰高地", "Golan Heights"), None, box(35.63, 32.7, 35.95, 33.33).intersection(land["Israel"].union(land["Syria"]))),
        (None, ("千岛群岛", "Kuril Islands"), None, box(145.3, 43.3, 149.2, 45.7).intersection(land["Russia"])),
    ]
    taken = shapely.union_all([g for *_, g in special])
    areas, merged = list(special), {}
    for p, g in raw:
        admin, name = p["admin"], (p["name_zh"] or p["name"], p["name"])
        iso = p["iso_a2"] if p["iso_a2"] in ZH else None
        country, city = (ZH[iso], EN[iso]) if iso else None, None
        if admin == "Taiwan":
            country, name, city = CHINA, TAIWAN, name
            if p["name"] == "Kinmen":
                name = FUJIAN
        elif admin.startswith("Hong Kong") or admin.startswith("Macau"):
            country, name = CHINA, HONG_KONG if admin.startswith("Hong") else MACAU
        elif p["name"] == "Paracel Islands" or admin.startswith("Spratly"):
            country, name, city = CHINA, HAINAN, SANSHA
        elif (admin, p["name"]) in NO_COUNTRY or admin in NO_COUNTRY_ADMIN:
            country = None
        if iso == "SG":  # 城市国家，分区名没人用
            name = country
        if name[0] is None:
            continue
        merged.setdefault((country, name, city), []).append(g)
    for key, shapes in merged.items():
        areas.append((*key, shapely.union_all(shapes).difference(taken)))
    everything = shapely.union_all([a[3] for a in areas])
    areas.append((CHINA, HAINAN, SANSHA, SOUTH_CHINA_SEA.difference(everything)))

    simple = shapely.coverage_simplify([a[3] for a in areas], SIMPLIFY)
    names, table, out = [], {}, []

    def ref(pair):
        if pair is None:
            return -1
        if pair not in table:
            table[pair] = len(names)
            names.append(pair)
        return table[pair]

    def ring(points):
        """相邻两点只存差值，压缩后小得多。"""
        flat, px, py = [], 0, 0
        for x, y in ((round(x * SCALE), round(y * SCALE)) for x, y in points):
            if (x, y) != (px, py) or not flat:
                flat += [x - px, y - py]
            px, py = x, y
        return flat

    for (country, province, city, _), g in zip(areas, simple):
        polygons = [p for p in shapely.get_parts(g) if p.geom_type == "Polygon" and not p.is_empty] if g.geom_type != "Polygon" else [g]
        shapes = [[r for r in ([ring(p.exterior.coords)] + [ring(h.coords) for h in p.interiors]) if len(r) >= 8] for p in polygons]
        out.append([ref(country), ref(province), ref(city), [s for s in shapes if s]])

    tree, cities = shapely.STRtree([a[3] for a in areas]), []
    for f in load("populated_places"):
        p, (x, y) = f["properties"], f["geometry"]["coordinates"][:2]
        point = shapely.Point(x, y)
        hit = min(tree.query(point, predicate="dwithin", distance=0.1), key=lambda i: (areas[i][3].distance(point), i), default=None)
        if hit is None or areas[hit][2] is not None or hit < len(special) or areas[hit][1] in (HONG_KONG, MACAU):
            continue  # 市名已经写定的、手画的范围里都不用原始数据的城市名
        cities.append([round(x * SCALE), round(y * SCALE), int(hit), max(0, p["POP_MAX"]), *(ref((p["NAME_ZH"] or p["NAME"], p["NAME"])),)])
    write({"names": names, "areas": out, "cities": cities}, target)


def write(data: dict, target: Path):
    data = polish(data)
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
    with open(target, "wb") as f, gzip.GzipFile(fileobj=f, mode="wb", mtime=0, filename="") as z:
        z.write(text)
    print(f"{len(data['areas'])} 个区域，{len(data['cities'])} 个城市，{len(data['names'])} 个名字；{len(text) / 1e6:.1f} MB，压缩后 {target.stat().st_size / 1e6:.2f} MB")


if __name__ == "__main__":
    built = Path(__file__).resolve().parents[2] / "server/pinejay/data/places.json.gz"
    if sys.argv[1] == "--names":
        write(json.loads(gzip.decompress(built.read_bytes())), built)
    else:
        main(Path(sys.argv[1]), built)
