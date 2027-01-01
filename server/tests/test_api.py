import os
import shutil

import pytest

from pinejay import userdata
from pinejay.store import now

from .conftest import make_photo


@pytest.fixture
def lib(library):
    make_photo(library.root / "2024/beach.jpg", seed=1, taken="2024-05-01T10:00:00", gps=(10.0, 20.0))
    make_photo(library.root / "2024/portrait.jpg", seed=2, taken="2024-05-20T10:00:00", make="FOTO", model="X-T3", orientation=6)
    make_photo(library.root / "2023-12-31/scan.png", seed=3, taken=None)
    make_photo(library.root / "misc/100%_done.jpg", seed=4, taken="2022-01-05T08:00:00", make="FOTO", model="X-T30")
    library.index()
    return library


def names(lib, response):
    assert response.status_code == 200, response.text
    return [lib.store.conn.execute("SELECT stem FROM photos WHERE id=?", (p["id"],)).fetchone()[0] for p in response.json()["photos"]]


def bulk(store, n, same_second=1):
    """直接往库里写 n 条记录，每 same_second 张同一时刻。"""
    from datetime import datetime, timedelta
    start = datetime(2015, 1, 1)
    with store.tx() as c:
        c.executemany("""INSERT INTO photos(folder_id, dir, stem, added_at, taken_at, taken_src) VALUES(1,'bulk',?,?,?,'camera')""",
                      [(f"b{i}", now(), (start + timedelta(hours=7 * (i // same_second))).isoformat()) for i in range(n)])


def walk(client, **params):
    ids, cursor, first = [], None, None
    while True:
        r = client.get("/api/v1/photos", params={**params, **({"cursor": cursor} if cursor else {})}).json()
        first = first or r
        ids += [p["id"] for p in r["photos"]]
        cursor = r["next_cursor"]
        if not cursor:
            return ids, first


@pytest.mark.parametrize("sort", ["newest", "oldest", "added", "best"])
def test_paging_has_no_gaps_or_repeats(library, client, sort):
    bulk(library.store, 1003, same_second=40)  # 连拍：很多张同一秒，页边界落在中间
    ids, first = walk(client, sort=sort, limit=17)
    assert first["total"] == 1003 and len(ids) == len(set(ids)) == 1003
    column = {"newest": "taken_at DESC, id DESC", "oldest": "taken_at, id", "added": "added_at DESC, id DESC", "best": "taken_at DESC, id DESC"}[sort]
    assert ids == [r[0] for r in library.store.conn.execute(f"SELECT id FROM photos ORDER BY {column}")]


def test_paging_is_stable_while_new_photos_arrive(library, client):
    bulk(library.store, 100)
    before = {r[0] for r in library.store.conn.execute("SELECT id FROM photos")}
    page = client.get("/api/v1/photos", params={"limit": 30}).json()
    ids = [p["id"] for p in page["photos"]]
    with library.store.tx() as c:
        c.executemany("INSERT INTO photos(folder_id, dir, stem, added_at, taken_at, taken_src) VALUES(1,'new',?,?,'2030-01-01T00:00:00','camera')",
                      [(f"n{i}", now()) for i in range(50)])
    while page["next_cursor"]:
        page = client.get("/api/v1/photos", params={"limit": 30, "cursor": page["next_cursor"]}).json()
        ids += [p["id"] for p in page["photos"]]
    assert set(ids) == before and len(ids) == 100


def test_timeline_matches_month_listing(library, client):
    bulk(library.store, 500)
    timeline = client.get("/api/v1/photos/timeline").json()
    assert timeline["total"] == 500 and timeline["months"] == sorted(timeline["months"], key=lambda m: m["month"], reverse=True)
    for m in timeline["months"]:
        assert len(walk(client, month=m["month"], limit=50)[0]) == m["count"]


def test_list_item_has_what_a_grid_needs(lib, client):
    item = next(p for p in client.get("/api/v1/photos").json()["photos"] if p["id"] == lib.id("2024/portrait.jpg"))
    assert (item["width"], item["height"]) == (240, 320)  # 已按方向转正
    assert item["taken"] == {"at": "2024-05-20T10:00:00", "source": "camera", "inferred": False}
    assert item["starred"] is False and item["available"] is True


def test_guessed_values_are_marked(lib, client):
    scan = client.get(f"/api/v1/photos/{lib.id('2023-12-31/scan.png')}").json()
    assert scan["taken"]["at"] == "2023-12-31T00:00:00"
    assert (scan["taken"]["source"], scan["taken"]["inferred"]) == ("folder", True)
    beach = client.get(f"/api/v1/photos/{lib.id('2024/beach.jpg')}").json()
    assert (beach["place"]["source"], beach["place"]["inferred"]) == ("gps", False)
    assert beach["place"]["lat"] == pytest.approx(10.0, abs=1e-4)
    assert beach["camera"]["name"] == "ACME Cam-1" and beach["camera"]["iso"] == 400 and beach["camera"]["fnumber"] == 2.8


def test_images_and_caching(lib, client):
    item = client.get("/api/v1/photos").json()["photos"][0]
    assert item["small_url"] and item["color"] and item["color"].startswith("#") and len(item["color"]) == 7
    r = client.get(item["thumb_url"])
    assert r.headers["content-type"] == "image/webp" and r.content[:4] == b"RIFF" and r.content[8:12] == b"WEBP"
    assert "immutable" in r.headers["cache-control"] and "private" in r.headers["cache-control"]
    assert client.get(item["thumb_url"], headers={"If-None-Match": r.headers["etag"]}).status_code == 304
    assert client.get(f"/api/v1/photos/{item['id']}/preview").headers["cache-control"] == "private, no-cache"
    # 预览被清理掉后，下一轮自动补上
    lib.store.preview_conn.execute("DELETE FROM previews")
    lib.store.preview_conn.commit()
    assert client.get(item["thumb_url"]).json()["error"]["code"] == "photo_not_ready"
    lib.index()
    assert client.get(item["thumb_url"]).status_code == 200


def test_filters(lib, client):
    get = lambda **p: names(lib, client.get("/api/v1/photos", params=p))
    assert get(q="foto") == ["portrait", "100%_done"]
    assert get(q="100%") == ["100%_done"] and get(q="0%_") == ["100%_done"]  # 通配符按普通字符处理
    assert get(q="foto", exclude="portrait") == ["100%_done"]
    assert get(camera="FOTO X-T3") == ["portrait"]
    assert get(date_from="2024-05-01", date_to="2024-05-01") == ["beach"]
    assert get(year=2022) == ["100%_done"] and get(month="2024-05") == ["portrait", "beach"]
    assert get(formats="png") == ["scan"] and get(has_place="true") == ["beach"]
    assert get(bbox="0,0,30,30") == ["beach"] and get(bbox="0,170,30,-170") == []
    assert get(iso_min=400, sort="oldest") == ["100%_done", "beach", "portrait"]
    assert get(q="' OR 1=1 --") == []


@pytest.mark.parametrize("params,code", [
    ({"colour": "red"}, "invalid_parameter"), ({"iso_min": "x"}, "invalid_parameter"), ({"limit": "0"}, "invalid_parameter"),
    ({"limit": "501"}, "invalid_parameter"), ({"cursor": "abc"}, "invalid_cursor"), ({"month": "2024-13"}, "invalid_parameter"),
    ({"sort": "random"}, "invalid_parameter"), ({"scene": "外星"}, "invalid_parameter"), ({"bbox": "1,2,3"}, "invalid_parameter"),
    ({"aperture_max": "nan"}, "invalid_parameter"), ({"iso_min": "9" * 40}, "invalid_parameter"), ({"starred": "maybe"}, "invalid_parameter")])
def test_bad_parameters_get_a_uniform_error(lib, client, params, code):
    r = client.get("/api/v1/photos", params=params)
    assert r.status_code == 400
    error = r.json()["error"]
    assert error["code"] == code and error["message"] and isinstance(error["details"], dict)


def test_cursor_from_another_sort_is_refused(library, client):
    bulk(library.store, 10)
    cursor = client.get("/api/v1/photos", params={"limit": 2}).json()["next_cursor"]
    assert client.get("/api/v1/photos", params={"sort": "oldest", "cursor": cursor}).json()["error"]["code"] == "invalid_cursor"


def test_unknown_routes_and_methods_use_the_same_error_shape(client):
    assert client.get("/api/v1/nope").json()["error"]["code"] == "not_found"
    assert client.get("/api/v3").json()["error"]["code"] == "not_found"
    assert client.delete("/api/v1/library").json()["error"]["code"] == "method_not_allowed"
    assert client.get("/api/v1/photos/999").json()["error"]["code"] == "not_found"
    assert client.post("/api/v1/albums", content="{", headers={"Content-Type": "application/json"}).json()["error"]["code"] == "invalid_request"


def test_stars(lib, client):
    ids = [lib.id("2024/beach.jpg"), lib.id("misc/100%_done.jpg")]
    assert client.post("/api/v1/photos/star", json={"photo_ids": ids, "starred": True}).status_code == 200
    assert names(lib, client.get("/api/v1/photos?starred=true")) == ["beach", "100%_done"]
    assert client.patch(f"/api/v1/photos/{ids[0]}", json={"starred": False}).json()["starred"] is False
    assert names(lib, client.get("/api/v1/photos?starred=true")) == ["100%_done"]
    assert client.get("/api/v1/library").json()["starred"] == 1
    # 有一张不存在就整体不生效
    r = client.post("/api/v1/photos/star", json={"photo_ids": [ids[0], 999], "starred": True})
    assert r.status_code == 404 and names(lib, client.get("/api/v1/photos?starred=true")) == ["100%_done"]


def test_correcting_time_place_and_description(lib, client):
    pid = lib.id("2024/beach.jpg")
    url = f"/api/v1/photos/{pid}"
    r = client.patch(url, json={"taken_at": "1999-12-31T23:59", "place": {"country": "测试国", "city": "甲市"}, "description": "第一次看海"}).json()
    assert r["taken"]["at"] == "1999-12-31T23:59:00" and r["taken"]["source"] == "manual" and not r["taken"]["inferred"]
    assert r["taken"]["camera_at"] == r["taken"]["automatic_at"] == "2024-05-01T10:00:00"
    assert (r["place"]["source"], r["place"]["city"], r["place"]["lat"]) == ("manual", "甲市", None)
    assert r["description"] == {"text": "第一次看海", "source": "manual", "inferred": False, "model_text": None}
    assert names(lib, client.get("/api/v1/photos?q=看海 甲市&year=1999")) == ["beach"]
    lib.index()
    assert client.get(url).json()["taken"]["source"] == "manual"
    r = client.patch(url, json={"taken_at": None, "place": None, "description": None}).json()
    assert r["taken"]["at"] == "2024-05-01T10:00:00" and r["place"]["source"] == "gps" and r["description"] is None
    for bad in ({"taken_at": "yesterday"}, {"taken_at": "2024-02-30"}, {"place": {}}, {"place": {"lat": 1}}, {"place": {"lat": 91, "lon": 0}},
                {"rating": 5}, {"starred": "yes"}):
        assert client.patch(url, json=bad).status_code == 400, bad


def test_undoing_a_date_on_a_photo_without_camera_time(lib, client):
    url = f"/api/v1/photos/{lib.id('2023-12-31/scan.png')}"
    client.patch(url, json={"taken_at": "1985-06-01"})
    assert client.patch(url, json={"taken_at": None}).json()["taken"]["source"] == "folder"


def test_manual_description_keeps_model_text_searchable_and_in_detail(lib, client):
    from pinejay import vision, vocab
    pid = lib.id("2024/beach.jpg")
    cid = lib.store.conn.execute("SELECT content_id FROM photos WHERE id=?", (pid,)).fetchone()[0]
    vision.save(lib.store.conn, cid, vocab.normalize({"description": "海边日落下的栈桥", "keywords": "栈桥"}), "{}", "m")
    lib.index()

    url = f"/api/v1/photos/{pid}"
    before = client.get(url).json()["description"]
    assert before == {"text": "海边日落下的栈桥", "source": "model", "inferred": True, "model_text": "海边日落下的栈桥"}

    # 手写后详情同时返回手写和模型原话，两边都能搜到
    edited = client.patch(url, json={"description": "那年夏天和朋友散步"}).json()["description"]
    assert edited == {"text": "那年夏天和朋友散步", "source": "manual", "inferred": False, "model_text": "海边日落下的栈桥"}
    assert names(lib, client.get("/api/v1/photos", params={"q": "散步"})) == ["beach"]
    assert names(lib, client.get("/api/v1/photos", params={"q": "栈桥"})) == ["beach"]
    assert names(lib, client.get("/api/v1/photos", params={"q": "日落"})) == ["beach"]

    # 模拟旧库里曾把模型原话从 texts 去掉：下次整理自动补回
    with lib.store.tx() as c:
        c.execute("UPDATE texts SET text='那年夏天和朋友散步' WHERE photo_id=?", (pid,))
    assert names(lib, client.get("/api/v1/photos", params={"q": "日落"})) == []
    lib.index()
    assert names(lib, client.get("/api/v1/photos", params={"q": "日落"})) == ["beach"]

    # 清空后回到模型原来的描述，手写词不再搜到
    restored = client.patch(url, json={"description": ""}).json()["description"]
    assert restored == {"text": "海边日落下的栈桥", "source": "model", "inferred": True, "model_text": "海边日落下的栈桥"}
    assert names(lib, client.get("/api/v1/photos", params={"q": "日落"})) == ["beach"]
    assert names(lib, client.get("/api/v1/photos", params={"q": "散步"})) == []


def test_merged_semantic_search_pins_manual_and_keeps_model_fallback(lib, client):
    from pinejay import search, vision, vocab
    a, b, c = lib.id("2024/beach.jpg"), lib.id("2024/portrait.jpg"), lib.id("2023-12-31/scan.png")
    cid_a = lib.store.conn.execute("SELECT content_id FROM photos WHERE id=?", (a,)).fetchone()[0]
    vision.save(lib.store.conn, cid_a, vocab.normalize({"description": "海边日落下的栈桥", "keywords": "栈桥"}), "{}", "m")
    client.patch(f"/api/v1/photos/{a}", json={"description": "和朋友散步"})
    client.patch(f"/api/v1/photos/{c}", json={"description": "栈桥合影"})
    lib.index()

    # 按画面搜“栈桥”：手写命中(c)排最前 -> 画面高分(b)居中 -> 改写过描述但保留模型原话且画面低分(a)在末尾兜底
    scores = {b: 0.9, a: 0.01, c: 0.01}
    rank = lambda found: sorted([(pid, scores.get(pid, 0.0)) for pid, _ in found], key=lambda x: -x[1])
    enough = lambda ranked: sum(1 for _, s in ranked if s >= 0.5)
    got = [p["id"] for p in search.ranked_page(lib.store.conn, {}, rank, None, 20, enough=enough, pin="栈桥")["photos"]]
    assert got == [c, b, a]
    # 搜手写词“散步”时 a 置顶
    got2 = [p["id"] for p in search.ranked_page(lib.store.conn, {}, rank, None, 20, enough=enough, pin="散步")["photos"]]
    assert got2[0] == a


def test_albums(lib, client):
    a, b, c, d = (lib.id(n) for n in ("2024/beach.jpg", "2024/portrait.jpg", "2023-12-31/scan.png", "misc/100%_done.jpg"))
    album = client.post("/api/v1/albums", json={"title": " 夏天 ", "photo_ids": [a, b]}).json()
    url = f"/api/v1/albums/{album['id']}"
    assert (album["title"], album["photos"], album["cover_photo_id"], album["cover_chosen"]) == ("夏天", 2, a, False)
    assert client.post(url + "/photos", json={"photo_ids": [b, c, d]}).json()["added"] == 2
    order = lambda: [p["id"] for p in client.get("/api/v1/photos", params={"album_id": album["id"], "sort": "album"}).json()["photos"]]
    assert order() == [a, b, c, d]
    client.post(url + "/photos/move", json={"photo_ids": [d, c], "before": a})
    assert order() == [d, c, a, b]
    client.post(url + "/photos/move", json={"photo_ids": [d], "before": None})
    assert order() == [c, a, b, d]
    assert walk(client, album_id=album["id"], sort="album", limit=1)[0] == [c, a, b, d]
    assert client.patch(url, json={"cover_photo_id": b, "title": "海"}).json()["cover_photo_id"] == b
    client.post(url + "/photos/remove", json={"photo_ids": [b]})
    after = client.get(url).json()
    assert (after["photos"], after["title"], after["cover_photo_id"]) == (3, "海", c)
    assert client.post(url + "/photos/move", json={"photo_ids": [b]}).status_code == 404
    second = client.post("/api/v1/albums", json={"title": "二"}).json()["id"]
    assert [x["id"] for x in client.put("/api/v1/albums/order", json={"album_ids": [second, album["id"]]}).json()["albums"]] == [second, album["id"]]
    assert client.put("/api/v1/albums/order", json={"album_ids": [second]}).status_code == 409
    assert client.delete(url).status_code == 204 and client.get(url).status_code == 404
    assert lib.store.conn.execute("SELECT COUNT(*) FROM u.album_items").fetchone()[0] == 0
    assert client.get("/api/v1/library").json()["photos"] == 4  # 删相册不删照片


def test_map_points(lib, client):
    r = client.get("/api/v1/photos/map?zoom=3").json()
    assert (r["total"], r["in_view"], r["without_place"]) == (4, 1, 3)
    p = r["points"][0]
    assert p["photo_id"] == lib.id("2024/beach.jpg") and p["inferred"] is False
    assert names(lib, client.get("/api/v1/photos", params={"bbox": p["bbox"]})) == ["beach"]
    assert client.get("/api/v1/photos/map", params={"view": "-5,170,5,-170"}).json()["in_view"] == 0


def test_map_points_do_not_cover_each_other():
    from pinejay import search
    # 一条横线上每隔 12 像素一堆，格子聚合后边界两侧的仍会互相盖住
    zoom, deg = 4.5, 360 / (256 * 2 ** 4.5)
    cells = {(False, i, 0): [1 + i * 7 % 50, (1 + i * 7 % 50) * 10.0, (1 + i * 7 % 50) * i * 12 * deg, 10, i * 12 * deg, 10, i * 12 * deg, i] for i in range(40)}
    cells[(True, 0, 0)] = [1, 10.0, 0.0, 10, 0, 10, 0, 99]
    total = sum(c[0] for c in cells.values())
    pins = search._apart({k: list(v) for k, v in cells.items()}, zoom)
    assert sum(c[0] for _, c in pins) == total and 5 < len(pins) < 25
    assert [c[7] for approx, c in pins if approx] == [99]  # 推测的地点不和准确的合在一起
    exact = sorted((c[2] / c[0] / deg, search.pin_size(c[0])) for approx, c in pins if not approx)
    for (x, a), (y, b) in zip(exact, exact[1:]):
        assert y - x >= (a + b) / 2 * search.TOUCH - 1e-6


def test_relief_tiles(lib, client):
    top = lambda: client.get("/api/v1/photos/map").json()["relief"]
    tile = "/relief/{}/3/6/3.webp"
    assert top() == 0 and client.get(tile.format("light")).status_code == 404
    for theme, levels in (("light", (3, 5, 10)), ("dark", (3, 5))):
        assert top() == 0  # 只有一种主题的不算
        for z in levels:
            f = lib.store.cfg.relief_dir / theme / str(z) / "6" / "3.webp"
            f.parent.mkdir(parents=True)
            f.write_bytes(theme.encode())
    assert top() == 5
    r = client.get(tile.format("dark"))
    assert (r.status_code, r.content, r.headers["content-type"], r.headers["cache-control"]) == (200, b"dark", "image/webp", "public, max-age=86400")
    assert client.get("/relief/light/3/0/0.webp").status_code == 404
    assert client.get("/relief/%2e%2e/library.db").status_code == 404
    shutil.rmtree(lib.store.cfg.relief_dir / "dark")
    (lib.store.cfg.relief_dir / "dark").write_text("读不了的文件夹")
    assert top() == 0  # 地形有问题也不能耽误看照片


def test_offline_folder_is_marked_unavailable(lib, client, tmp_path):
    os.rename(lib.root, tmp_path / "away")
    lib.index()
    page = client.get("/api/v1/photos").json()
    assert page["total"] == 4 and not any(p["available"] for p in page["photos"])
    assert client.get(page["photos"][0]["thumb_url"]).status_code == 200  # 预览还能看
    assert client.get("/api/v1/folders").json()["folders"][0]["status"] == "offline"
    assert client.get("/api/v1/photos?available=true").json()["total"] == 0


def test_folder_management(library, client, tmp_path):
    other = tmp_path / "other"
    make_photo(other / "sub/x.jpg", seed=8)
    r = client.post("/api/v1/folders", json={"path": str(other), "name": "旧硬盘"})
    assert r.status_code == 201 and r.json()["status"] == "pending"
    fid = r.json()["id"]
    library.index()
    assert client.get("/api/v1/folders").json()["folders"][1]["photos"] == 1
    # 换了挂载位置：改路径后照片编号不变
    pid = library.id("sub/x.jpg")
    os.rename(other, tmp_path / "moved")
    assert client.patch(f"/api/v1/folders/{fid}", json={"path": str(tmp_path / "moved")}).status_code == 200
    library.index()
    assert client.get(f"/api/v1/photos/{pid}").json()["available"] is True
    listing = client.get("/api/v1/folders/browse", params={"path": str(tmp_path)}).json()
    assert "moved" in [f["name"] for f in listing["folders"]]
    assert client.delete(f"/api/v1/folders/{fid}").status_code == 204
    assert client.get("/api/v1/library").json()["photos"] == 0 and (tmp_path / "moved/sub/x.jpg").exists()


def test_works_without_models(lib, client):
    features = client.get("/api/v1/library").json()["features"]
    assert features["vision"] == "off" and features["semantic_search"] in ("off", "not_installed")
    r = client.get("/api/v1/photos", params={"semantic": "海边"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "semantic_unavailable"
    facets = client.get("/api/v1/photos/facets").json()
    assert {c["value"]: c["count"] for c in facets["cameras"]} == {"ACME Cam-1": 1, "FOTO X-T3": 1, "FOTO X-T30": 1}
    assert facets["years"][0] == {"value": 2024, "count": 2}


def test_scan_status_and_problems(lib, client):
    (lib.root / "bad.jpg").write_bytes(b"nope")
    lib.index()
    status = client.get("/api/v1/scan").json()
    assert status["progress"]["photos"] == 5 and status["progress"]["preview"] == {"done": 4, "total": 5, "failed": 1, "enabled": True}
    problem = client.get("/api/v1/problems").json()["problems"][0]
    assert (problem["rel_path"], problem["stage"]) == ("bad.jpg", "preview")
    assert client.post("/api/v1/problems/retry", json={"stage": "preview"}).json() == {"cleared": 1}


def test_settings_validation(client):
    for bad in ({"scan_interval_minutes": 1}, {"scan_interval_minutes": True}, {"home_timezone": "Mars/Base"}, {"camera_clock": "x"}, {"semantic_model": "best"},
                {"vision_enabled": True}, {"vision_base_url": "file:///etc"}, {"nope": 1}, {"vision_upload_host": "x"}):
        r = client.patch("/api/v1/settings", json=bad)
        assert (r.status_code, r.json()["error"]["code"]) == (400, "invalid_setting"), bad
    assert client.patch("/api/v1/settings", json={"home_timezone": "Europe/Berlin", "scan_interval_minutes": 0}).status_code == 200


def test_mcp_search(lib, client):
    call = lambda name, **args: client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}},
                                            headers={"Accept": "application/json, text/event-stream"}).json()["result"]["content"]
    out = call("search_photos", text="beach")
    assert '"total": 1' in out[0]["text"] and out[1]["type"] == "image"
    assert call("get_photo", photo_id=lib.id("2024/beach.jpg"))[1]["mimeType"] == "image/jpeg"
    assert "semantic_unavailable" in call("search_photos", semantic="海")[0]["text"]
    assert "ACME Cam-1" in call("library_overview")[0]["text"]


def test_album_shows_a_photo_once_when_two_marks_meet(lib, client):
    shutil.copy2(lib.root / "2024/beach.jpg", lib.root / "copy.jpg")
    lib.index()
    album = userdata.create_album(lib.store, "x", [lib.id("2024/beach.jpg"), lib.id("copy.jpg")])
    (lib.root / "copy.jpg").unlink()
    lib.index()
    r = client.get("/api/v1/photos", params={"album_id": album, "sort": "album"}).json()
    assert r["total"] == len(r["photos"]) == 1


def test_album_cover_and_oldest_month_paging(lib, client):
    # beach(2024-05-01), portrait(2024-05-20), scan(2023-12-31), done(2022-01-05)
    a, b, c, d = (lib.id(n) for n in ("2024/beach.jpg", "2024/portrait.jpg", "2023-12-31/scan.png", "misc/100%_done.jpg"))
    album = client.post("/api/v1/albums", json={"title": "旅行", "photo_ids": [a, b, c]}).json()
    url = f"/api/v1/albums/{album['id']}"
    assert (album["cover_photo_id"], album["cover_chosen"]) == (a, False)

    # 最早和最晚一张的日期，加减照片后跟着变；空相册没有
    assert (album["taken_from"], album["taken_to"]) == ("2023-12-31", "2024-05-20")
    less = client.post(url + "/photos/remove", json={"photo_ids": [c]}).json()
    assert (less["taken_from"], less["taken_to"]) == ("2024-05-01", "2024-05-20")
    client.post(url + "/photos", json={"photo_ids": [c]})
    empty = client.post("/api/v1/albums", json={"title": "空的"}).json()
    assert (empty["taken_from"], empty["taken_to"]) == (None, None)

    # 设为封面后，单个相册和相册列表都立刻生效；相册外的照片被拒绝
    patched = client.patch(url, json={"cover_photo_id": b}).json()
    assert (patched["cover_photo_id"], patched["cover_chosen"]) == (b, True)
    listed = next(x for x in client.get("/api/v1/albums").json()["albums"] if x["id"] == album["id"])
    assert (listed["cover_photo_id"], listed["cover_chosen"]) == (b, True)
    assert client.patch(url, json={"cover_photo_id": d}).status_code == 404

    # 封面照片移出相册后回到自动选的第一张，且不再标记为手动指定；重新加回也不变回去
    removed = client.post(url + "/photos/remove", json={"photo_ids": [b]}).json()
    assert (removed["cover_photo_id"], removed["cover_chosen"]) == (a, False)
    listed = next(x for x in client.get("/api/v1/albums").json()["albums"] if x["id"] == album["id"])
    assert (listed["cover_photo_id"], listed["cover_chosen"]) == (a, False)
    client.post(url + "/photos", json={"photo_ids": [b]})
    assert client.get(url).json()["cover_chosen"] is False

    # 显式清空封面或把仅剩的封面照片也移出，都干净回退
    assert client.patch(url, json={"cover_photo_id": c}).json()["cover_chosen"] is True
    reset = client.patch(url, json={"cover_photo_id": None}).json()
    assert (reset["cover_photo_id"], reset["cover_chosen"]) == (a, False)
    assert client.patch(url, json={"cover_photo_id": c}).json()["cover_chosen"] is True
    empty = client.post(url + "/photos/remove", json={"photo_ids": [a, b, c]}).json()
    assert (empty["photos"], empty["cover_photo_id"], empty["cover_chosen"]) == (0, None, False)

    # 相册与日期范围的时间线不认 sort、按新月在前返回；按月配 sort=oldest 翻页正确
    client.post(url + "/photos", json={"photo_ids": [a, b, c]})
    assert client.get("/api/v1/photos/timeline", params={"album_id": album["id"], "sort": "oldest"}).status_code == 400
    tl = client.get("/api/v1/photos/timeline", params={"album_id": album["id"]}).json()
    assert tl["months"] == [{"month": "2024-05", "count": 2}, {"month": "2023-12", "count": 1}]
    assert walk(client, album_id=album["id"], sort="oldest", limit=1)[0] == [c, a, b]
    assert walk(client, album_id=album["id"], sort="newest", limit=1)[0] == [b, a, c]
    assert walk(client, album_id=album["id"], month="2024-05", sort="oldest", limit=1)[0] == [a, b]
    assert walk(client, album_id=album["id"], month="2024-05", sort="newest", limit=1)[0] == [b, a]
    assert walk(client, date_from="2023-12-31", date_to="2024-05-20", sort="oldest", limit=1)[0] == [c, a, b]


def test_serves_the_built_interface(library, tmp_path):
    from .conftest import client_for, with_config
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<p>app</p>")
    (dist / "assets/app-abc.js").write_text("1")
    with_config(library.store, web_dir=dist)
    with client_for(library.store) as c:
        assert c.get("/").text == c.get("/albums/3").text == "<p>app</p>"  # 页面地址由界面自己处理
        assert c.get("/albums/3").headers["cache-control"] == "no-cache"
        assert "immutable" in c.get("/assets/app-abc.js").headers["cache-control"]
        assert c.get("/assets/gone.js").status_code == 404 and c.get("/api/v1/gone").status_code == 404
