"""从随程序附带的地名里挑出地图上要标的城市，写成 web/src/assets/cities.json。

    python tools/map/cities.py

每条是 [经度, 纬度, 人口（万）, 中文, 英文]，从大到小排，地图按这个先后决定谁先占位置。
归属有争议的地方不标；地图上也不写国家名。
"""
import gzip
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LEAST = 100_000
# 原始数据里这几处只有大片范围，没有城市点
ADDED = [(114.17, 22.30, 7_400_000, "香港", "Hong Kong"), (113.55, 22.19, 680_000, "澳门", "Macau"), (121.54, 25.04, 6_600_000, "台北", "Taipei"),
         (120.67, 24.15, 2_800_000, "台中", "Taichung"), (120.31, 22.63, 2_700_000, "高雄", "Kaohsiung")]

data = json.load(gzip.open(ROOT / "server/pinejay/data/places.json.gz"))
names, areas = data["names"], data["areas"]
found = [(x / 1000, y / 1000, people, *names[name]) for x, y, n, people, name in data["cities"] if people >= LEAST and areas[n][0] >= 0] + ADDED
rows = [[round(x, 2), round(y, 2), round(people / 10_000), zh, en] for x, y, people, zh, en in sorted(found, key=lambda c: -c[2])]
out = ROOT / "web/src/assets/cities.json"
out.write_text(json.dumps(rows, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
print(len(rows), "个城市", out.stat().st_size // 1024, "KB")
