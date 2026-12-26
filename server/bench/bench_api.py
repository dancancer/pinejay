"""用合成的大库实测主要接口的耗时：uv run python bench/bench_api.py [张数]

记录直接写进临时数据库，不需要真的照片；服务端是真实启动的独立进程，耗时包含 HTTP 往返。
"""
import json
import random
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

import httpx

from pinejay import config, vocab
from pinejay.store import Store, join_tags, now

CAMERAS = [("ACME", f"A{i}", f"ACME {24 + i}mm F2") for i in range(12)]
WORDS = "山 海 城市 夜景 猫 狗 孩子 生日 雪 花 桥 车站 湖 树林 日落 街道 餐桌 老人 帆船 灯塔".split()


def fill(store: Store, n: int) -> None:
    rng, start, t = random.Random(1), datetime(2008, 1, 1), now()
    with store.tx() as c:
        c.execute("INSERT INTO u.folders(id, path, name, added_at) VALUES(1, '/synthetic', 'synthetic', ?)", (t,))
        for i in range(1, n + 1):
            taken = (start + timedelta(seconds=rng.randrange(18 * 365 * 86400))).isoformat()
            make, model, lens = rng.choice(CAMERAS)
            words = rng.sample(WORDS, 5)
            text = "，".join(words) + "，光线柔和，画面里还有一些远处的细节和人物。"
            # 偶数年按日期平铺（数千个顶层子目录），奇数年按年/月/日分三层，同时覆盖两种真实目录结构
            rel_dir = taken[:10] if int(taken[:4]) % 2 == 0 else f"{taken[:4]}/{taken[:7]}/{taken[:10]}"
            c.execute("INSERT INTO contents(id, fingerprint, added_at, width, height, preview_edge) VALUES(?,?,?,1600,1067,1600)", (i, f"{i:032x}", t))
            c.execute("""INSERT INTO photos(id, folder_id, dir, stem, content_id, formats, has_raw, added_at, taken_at, taken_src)
                         VALUES(?,1,?,?,?,'arw,jpg',1,?,?,'camera')""", (i, rel_dir, f"dsc{i:06d}", i, t, taken))
            c.execute("INSERT INTO files(folder_id, rel_path, dir, name, ext, kind, size, mtime, content_id, photo_id, role) VALUES(1,?,?,?,'jpg','jpeg',1,1,?,?,'primary')",
                      (f"{rel_dir}/DSC{i:06d}.jpg", rel_dir, f"DSC{i:06d}.jpg", i, i))
            c.execute("""INSERT INTO meta(photo_id, sig, reader, auto_at, auto_src, camera_at, utc_at, make, model, lens, focal35_mm, fnumber, exposure_s, iso)
                         VALUES(?,'x','basic',?,'camera',?,?,?,?,?,?,?,?,?)""",
                      (i, taken, taken, taken, make, model, lens, rng.choice((24, 35, 50, 85, 200)), rng.choice((1.8, 2.8, 4, 8)), 0.004, rng.choice((100, 400, 1600, 6400))))
            scene = rng.sample(vocab.SCENE, 2)
            c.execute("""INSERT INTO vision(content_id, model, prompt_ver, created_at, description, scene, people, aesthetic, search_text)
                         VALUES(?,'m',?,?,?,?,?,?,?)""", (i, vocab.PROMPT_VER, t, text, join_tags(scene), rng.choice(vocab.PEOPLE), rng.randrange(1, 6),
                                                          " ".join([text, *words, *scene])))
            if rng.random() < 0.6:
                c.execute("UPDATE meta SET gps_lat=?, gps_lon=? WHERE photo_id=?", (rng.uniform(-60, 60), rng.uniform(-180, 180), i))
        starred = rng.sample(range(1, n + 1), n // 50)
        for k, pid in enumerate(starred, 1):
            c.execute("INSERT INTO u.marks(id, created_at, starred_at) VALUES(?,?,?)", (k, t, t))
            c.execute("INSERT INTO u.mark_files SELECT ?, folder_id, rel_path, (SELECT fingerprint FROM contents WHERE id=content_id) FROM files WHERE photo_id=?", (k, pid))
            c.execute("INSERT INTO u.links VALUES(?,?)", (k, pid))


def boxes(path: Path) -> None:
    """合成的行政区边界：全球切成 30 个省、每省 10 个市的方格。"""
    features = []
    for i in range(300):
        x, y = -180 + (i % 30) * 12, -60 + (i // 30) * 12
        ring = [[x, y], [x + 12, y], [x + 12, y + 12], [x, y + 12], [x, y]]
        features.append({"properties": {"country": "甲国", "province": f"省{i % 30}", "city": f"市{i}"}, "geometry": {"type": "Polygon", "coordinates": [ring]}})
    path.parent.mkdir()
    path.write_text(json.dumps({"features": features}), "utf-8")


def main() -> None:
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 100_000
    with tempfile.TemporaryDirectory() as tmp:
        t0 = time.time()
        store = Store(config.Config(Path(tmp)))
        fill(store, n)
        boxes(store.cfg.places_file)
        store.close()
        print(f"合成 {n} 张用了 {time.time() - t0:.1f} 秒，library.db {Path(tmp, 'library.db').stat().st_size / 1e6:.0f} MB")
        p = subprocess.Popen([sys.executable, "-m", "pinejay", "--data-dir", tmp, "serve", "--desktop"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            ready = json.loads(p.stdout.readline())
            with httpx.Client(base_url=ready["url"] + "/api/v1", headers={"Authorization": "Bearer " + ready["token"]}, timeout=60) as c:
                while c.get("/scan").json()["last_finished"] is None:
                    time.sleep(0.1)
                measure(c, n)
        finally:
            p.stdin.close()
            p.wait(15)


def measure(c: httpx.Client, n: int) -> None:
    def timed(name, method, url, times=7, **kw):
        spent = []
        for _ in range(times):
            t = time.perf_counter()
            r = c.request(method, url, **kw)
            spent.append((time.perf_counter() - t) * 1000)
            assert r.status_code < 300, r.text
        print(f"{name:<34}中位 {statistics.median(spent):7.1f} ms   最慢 {max(spent):7.1f} ms   {len(r.content) / 1024:6.0f} KB")
        return r.json()

    get = lambda name, url, **params: timed(name, "GET", url, params=params)
    first = get("列表首页（100 张）", "/photos", limit=100)
    get("列表第 2 页", "/photos", limit=100, cursor=first["next_cursor"])
    get("跳到某个月（500 张）", "/photos", limit=500, month="2012-06")
    get("时间轴（全部）", "/photos/timeline")
    get("时间轴（只看星标）", "/photos/timeline", starred="true")
    get("按年看", "/photos/highlights", by="year")
    get("按月看", "/photos/highlights", by="month")
    get("星标列表", "/photos", starred="true")
    get("搜一个常见词", "/photos", q="日落")
    get("搜两个词", "/photos", q="灯塔 帆船")
    get("搜不存在的词", "/photos", q="不存在的词")
    get("组合筛选", "/photos", camera="ACME A3", iso_min=1600, scene="夜景", place="省3")
    get("按美观分排序", "/photos", sort="best")
    get("地图（全世界）", "/photos/map", zoom=2)
    get("筛选项", "/photos/facets")
    get("子文件夹（根目录）", "/folders/1/children")
    get("子文件夹（某一年）", "/folders/1/children", dir="2015")
    get("子文件夹（某一月）", "/folders/1/children", dir="2015/2015-06")
    get("按子目录筛选（含更深层）", "/photos", folder_id=1, dir="2015", include_subfolders="true")
    get("按文件名排序（单层）", "/photos", folder_id=1, dir="2015/2015-06/2015-06-01", include_subfolders="false", sort="name")
    get("搜索词识别（混合词）", "/photos/understand", q="省3 2019 A3 日落")
    get("搜索词识别（文件名）", "/photos/understand", q="DSC099999 日落")
    get("扫描进度", "/scan")
    detail = get("单张详情", f"/photos/{n // 2}")
    timed("打星", "PATCH", f"/photos/{n // 3}", json={"starred": True})
    timed("改时间", "PATCH", f"/photos/{n // 3}", json={"taken_at": "2001-01-01"})
    timed("撤销改时间", "PATCH", f"/photos/{n // 3}", json={"taken_at": None})
    assert detail["id"] == n // 2

    t, cursor, seen, pages = time.perf_counter(), None, set(), []
    while True:
        t1 = time.perf_counter()
        r = c.get("/photos", params={"limit": 500, **({"cursor": cursor} if cursor else {})}).json()
        pages.append((time.perf_counter() - t1) * 1000)
        seen.update(p["id"] for p in r["photos"])
        cursor = r["next_cursor"]
        if not cursor:
            break
    assert len(seen) == n
    print(f"从头翻到尾 {n} 张：{len(pages)} 页共 {time.perf_counter() - t:.1f} 秒，每页中位 {statistics.median(pages):.1f} ms，最慢 {max(pages):.1f} ms，无重复无遗漏")


if __name__ == "__main__":
    main()
