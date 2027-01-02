import json

import pytest

from pinejay import clock, geo, places, settings, vision, vocab, search
from pinejay.indexer import derive

from .conftest import make_photo


def times(lib):
    return {r["stem"]: (r["taken_at"], r["taken_src"], r["utc_at"]) for r in lib.store.conn.execute(
        "SELECT p.stem, p.taken_at, p.taken_src, m.utc_at FROM photos p JOIN meta m ON m.photo_id=p.id")}


@pytest.fixture
def trip(library):
    """家在 UTC+8；手机在 UTC+1 的地方拍了一张，相机同一时刻也拍了一张。"""
    settings.update(library.store, {"home_timezone": "Asia/Shanghai"})
    make_photo(library.root / "phone.jpg", seed=1, taken="2024-06-10T12:00:00", make="Apple", model="Phone", offset="+01:00", gps=(10.0, 15.0))
    make_photo(library.root / "cam.jpg", seed=2, taken="2024-06-10T19:05:00")
    make_photo(library.root / "home.jpg", seed=3, taken="2024-07-10T19:05:00")
    return library


def test_camera_clock_is_trusted_by_default(trip):
    trip.index()
    t = times(trip)
    assert t["cam"][:2] == ("2024-06-10T19:05:00", "camera")
    assert t["phone"][2] == "2024-06-10T11:00:00"
    assert t["home"][2] == "2024-07-10T11:05:00"


def test_camera_kept_on_home_time_follows_the_phone_abroad(trip):
    settings.update(trip.store, {"camera_clock": "home"})
    trip.index()
    t = times(trip)
    assert t["cam"] == ("2024-06-10T12:05:00", "zone", "2024-06-10T11:05:00")
    assert t["home"][:2] == ("2024-07-10T19:05:00", "camera")
    assert t["phone"][:2] == ("2024-06-10T12:00:00", "camera")
    # 地点按世界时借用手机照片的
    place = trip.store.conn.execute("SELECT source, lat, gap_s FROM places WHERE photo_id=?", (trip.id("cam.jpg"),)).fetchone()
    assert place["source"] == "nearby" and place["lat"] == pytest.approx(10, abs=1e-3) and place["gap_s"] == 300
    # 改回去就恢复，反复计算结果不变
    settings.update(trip.store, {"camera_clock": "local"})
    derive(trip.store)
    derive(trip.store)
    assert times(trip)["cam"][:2] == ("2024-06-10T19:05:00", "camera")


def test_rule_fixes_a_reset_clock(trip):
    make_photo(trip.root / "DSC01234.jpg", seed=4, taken="2010-01-01T00:10:00", model="Cam-1")
    make_photo(trip.root / "DSC09999.jpg", seed=5, taken="2010-01-01T00:20:00", model="Cam-1")
    offset = clock._sec("2024-07-20T03:00:00") - clock._sec("2010-01-01T00:00:00")
    clock.save_rules(trip.store, [{"model": "Cam-1", "numbers": [[1200, 1300]], "offset_s": offset, "note": "测试"}])
    trip.index()
    t = times(trip)
    assert t["dsc01234"] == ("2024-07-20T11:10:00", "clock", "2024-07-20T03:10:00")
    assert t["dsc09999"][1] == "camera"


def test_home_timezone_follows_daylight_saving():
    home = clock.home_zone("Europe/Berlin")
    assert home(clock._sec("2024-01-10T12:00:00")) == 3600 and home(clock._sec("2024-07-10T12:00:00")) == 7200


def test_own_zone():
    assert clock.own_zone(0, "-03:30", None, None) == -12600
    camera = clock._sec("2024-06-10T12:00:00")
    assert clock.own_zone(camera, None, "2024:06:10 11:00:05Z", 15) == 3600
    assert clock.own_zone(camera, None, "2024:06:10 11:17:00Z", 15) is None  # GPS 时间过期
    assert clock.own_zone(camera, None, "2024:06:10 12:00:00Z", 120) is None  # 与经度不符


def test_place_names_from_local_boundaries(trip):
    square = lambda x, y, n: [[[x, y], [x + n, y], [x + n, y + n], [x, y + n], [x, y]]]
    trip.store.cfg.places_file.parent.mkdir()
    trip.store.cfg.places_file.write_text(json.dumps({"features": [
        {"properties": {"country": "甲国"}, "geometry": {"type": "Polygon", "coordinates": square(0, 0, 30)}},
        {"properties": {"country": "甲国", "province": "乙省", "city": "丙市"}, "geometry": {"type": "Polygon", "coordinates": square(14, 9, 2)}}]}), "utf-8")
    trip.index()
    row = trip.store.conn.execute("SELECT country, city, name_inferred FROM places WHERE photo_id=?", (trip.id("phone.jpg"),)).fetchone()
    assert tuple(row) == ("甲国", "丙市", 0)
    # 列表给出最具体的地名，借来的位置要标明是推测
    settings.update(trip.store, {"camera_clock": "home"})
    trip.index()
    names = {p["id"]: (p["place_name"], p["place_inferred"]) for p in search.page(trip.store.conn, {}, "newest", None, 50)["photos"]}
    assert names[trip.id("phone.jpg")] == ("丙市", False)
    assert names[trip.id("cam.jpg")] == ("丙市", True)


def test_own_boundaries_leave_other_places_to_the_builtin_data(library):
    library.store.cfg.places_file.parent.mkdir()
    library.store.cfg.places_file.write_text(json.dumps({"features": [
        {"properties": {"country": "中国", "province": "安徽省", "city": "黄山市"},
         "geometry": {"type": "Polygon", "coordinates": [[[118, 29.5], [118.5, 29.5], [118.5, 30.3], [118, 30.3], [118, 29.5]]]}}]}), "utf-8")
    names = places.load(library.store.cfg.places_file)
    assert names.lookup(30.1, 118.2) == ("中国", "安徽省", "黄山市")
    for spot in ((48.8566, 2.3522), (31.23, 121.47), (25.04, 121.56)):
        assert names.lookup(*spot) == places.builtin().lookup(*spot) != places.UNKNOWN


def test_two_answers_must_agree():
    sure = {k: "high" for k in geo.LEVELS}
    a = {"country": "甲国", "province": "乙山", "city": "丙市", "lat": 10, "lon": 20, "confidence": sure}
    assert geo.combine(a, dict(a, province="乙山省"))["province"] == "乙山省"
    assert geo.combine(a, dict(a, city="丁市"))["city"] is None
    assert geo.combine(a, dict(a, country="戊国")) is None
    assert geo.combine(a, dict(a, country=None)) is None


def test_day_is_guessed_by_model_and_marked_as_such(library, monkeypatch):
    for i in range(5):
        make_photo(library.root / f"{i}.jpg", seed=i, taken=f"2024-03-03T10:0{i}:00")
    library.index()
    ids = [r[0] for r in library.store.conn.execute("SELECT content_id FROM photos ORDER BY taken_at")]
    for n, cid in enumerate(ids):
        scene = ["文档截图"] if n == 4 else ["风光"]
        vision.save(library.store.conn, cid, vocab.normalize({"description": "山", "scene": scene}), "{}", "m")
    settings.update(library.store, {"vision_enabled": True, "vision_base_url": "http://127.0.0.1:9", "vision_model": "m", "guess_places": True})
    answer = {"country": "甲国", "province": "乙省", "city": "丙市", "lat": 10, "lon": 20, "confidence": {"city": "high"}}
    monkeypatch.setattr(geo, "chat", lambda *a: json.dumps(answer, ensure_ascii=False))

    import threading

    from pinejay.indexer import Context
    assert geo.run(Context(library.store, threading.Event()), 5) == 1
    geo.refresh(library.store)
    rows = {r["stem"]: r["source"] for r in library.store.conn.execute("SELECT p.stem, g.source FROM photos p JOIN places g ON g.photo_id=p.id")}
    assert rows == {str(i): "model" for i in range(4)}  # 截图不写推测的地点


def test_single_refresh_agrees_with_full_refresh(trip):
    settings.update(trip.store, {"camera_clock": "home"})
    trip.index()
    rows = lambda: [tuple(r) for r in trip.store.conn.execute("SELECT * FROM places ORDER BY photo_id")]
    full = rows()
    assert len(full) == 2
    for pid, *_ in full:
        trip.store.conn.execute("DELETE FROM places WHERE photo_id=?", (pid,))
        geo.refresh(trip.store, only=pid)
    assert rows() == full


@pytest.fixture
def reset_camera(trip):
    """相机没电后回到 2010 年：两天、两个文件夹，外加另一台相机和一部手机。"""
    for i, (path, at) in enumerate([("a/DSC0001.jpg", "2010-01-01T00:10:00"), ("a/DSC0002.jpg", "2010-01-01T09:00:00"),
                                    ("a/DSC0003.jpg", "2010-01-02T09:00:00"), ("ab/DSC0004.jpg", "2010-01-03T09:00:00")]):
        make_photo(trip.root / path, seed=20 + i, taken=at, model="Old")
    make_photo(trip.root / "a/other.jpg", seed=30, taken="2010-01-01T00:30:00", model="New")
    trip.index()
    return trip


def test_fixing_one_photo_can_fix_the_rest_of_that_camera(reset_camera, client):
    lib = reset_camera
    pid = lib.id("a/DSC0001.jpg")
    assert client.get(f"/api/v1/photos/{pid}/clock").json()["scopes"] == [
        {"scope": "day", "photos": 2}, {"scope": "folder", "photos": 3}, {"scope": "camera", "photos": 4}]
    assert client.get(f"/api/v1/photos/{lib.id('phone.jpg')}/clock").json() == {"scopes": []}

    client.patch(f"/api/v1/photos/{pid}", json={"taken_at": "2011-11-11T11:11:11"})
    r = client.post(f"/api/v1/photos/{pid}/clock", json={"taken_at": "2024-08-01T08:10:00", "scope": "folder"})
    assert r.json()["taken"] == {"at": "2024-08-01T08:10:00", "source": "clock", "inferred": True,
                                 "camera_at": "2010-01-01T00:10:00", "automatic_at": "2024-08-01T08:10:00"}
    t = times(lib)
    assert t["dsc0002"][0] == "2024-08-01T17:00:00" and t["dsc0003"][0] == "2024-08-02T17:00:00"
    assert t["dsc0004"][:2] == ("2010-01-03T09:00:00", "camera") and t["other"][1] == "camera"

    # 再改一次是替换，不是叠加；去掉规则就全部恢复
    client.post(f"/api/v1/photos/{pid}/clock", json={"taken_at": "2024-08-01T09:10:00", "scope": "folder"})
    rules = client.get("/api/v1/clock-rules").json()["rules"]
    assert len(rules) == 1 and times(lib)["dsc0002"][0] == "2024-08-01T18:00:00"
    client.put("/api/v1/clock-rules", json={"rules": []})
    derive(lib.store)
    assert times(lib)["dsc0001"][:2] == ("2010-01-01T00:10:00", "camera")


def test_fixing_from_a_photo_taken_abroad_uses_the_phone_zone(reset_camera, client):
    pid = reset_camera.id("a/DSC0001.jpg")
    # 手机照片说明当时在 UTC+1，用户填的是当地时间
    at = client.post(f"/api/v1/photos/{pid}/clock", json={"taken_at": "2024-06-10T13:00:00", "scope": "camera"}).json()["taken"]["at"]
    assert at == "2024-06-10T13:00:00" and times(reset_camera)["dsc0001"][2] == "2024-06-10T12:00:00"


def test_bad_clock_requests(reset_camera, client):
    pid, phone = reset_camera.id("a/DSC0001.jpg"), reset_camera.id("phone.jpg")
    for photo, body, status in ((pid, {"taken_at": "2024-06-10", "scope": "year"}, 400), (pid, {"scope": "day"}, 400),
                                (phone, {"taken_at": "2024-06-10", "scope": "day"}, 409)):
        assert client.post(f"/api/v1/photos/{photo}/clock", json=body).status_code == status
    assert client.get("/api/v1/clock-rules").json()["rules"] == []


def test_place_suggestions_search_library_and_builtin_in_zh_and_en(library, client):
    # 库里先放一张杭州、一张外婆家（自定义地名）
    make_photo(library.root / "hz.jpg", seed=1, taken="2024-05-01T10:00:00", gps=(30.25, 120.17))
    make_photo(library.root / "home.jpg", seed=2, taken="2024-05-02T10:00:00")
    library.index()
    client.patch(f"/api/v1/photos/{library.id('home.jpg')}", json={"place": {"city": "外婆家"}})

    # 不填关键词时给出库里已有的地点
    recent = client.get("/api/v1/places").json()["places"]
    assert len(recent) == 2 and {p["city"] for p in recent} == {"杭州", "外婆家"}

    # 中英文、变音符号、自定义地名都能搜，最多 8 条
    for q in ("杭州", "hangzhou", "京都", "kyoto", "北京", "zurich", "日本 京都"):
        found = client.get("/api/v1/places", params={"q": q}).json()["places"]
        assert 1 <= len(found) <= 8, q
    assert client.get("/api/v1/places", params={"q": "杭州"}).json()["places"][0] == {
        "country": "中国", "province": "浙江省", "city": "杭州", "name": "中国 浙江省 杭州"}
    assert client.get("/api/v1/places", params={"q": "外婆"}).json()["places"][0] == {
        "country": None, "province": None, "city": "外婆家", "name": "外婆家"}
    assert client.get("/api/v1/places", params={"q": "zurich"}).json()["places"][0]["city"] == "苏黎世"

    # 英文界面给出英文展示名，country/province/city 仍可直接传给 PATCH
    en = {"Accept-Language": "en-US,en;q=0.9"}
    kyoto = client.get("/api/v1/places", params={"q": "kyoto"}, headers=en).json()["places"][0]
    assert kyoto == {"country": "日本", "province": "京都府", "city": "京都", "name": "Kyoto, Japan"}
    hk = client.get("/api/v1/places", params={"q": "hong kong"}, headers=en).json()["places"][0]
    assert hk == {"country": "中国", "province": "香港特别行政区", "city": None, "name": "Hong Kong, China"}

    # 归属沿用现有数据口径
    taipei = client.get("/api/v1/places", params={"q": "台北"}).json()["places"][0]
    assert (taipei["country"], taipei["province"], taipei["city"]) == ("中国", "台湾省", "台北市")
    crimea = client.get("/api/v1/places", params={"q": "克里米亚"}).json()["places"][0]
    assert crimea["country"] is None and "克里米亚" in crimea["province"]


@pytest.mark.parametrize("query, expected", [
    ("杭州市", ("中国", "浙江省", "杭州")),
    ("青岛市", ("中国", "山东省", "青岛")),
    ("成都市", ("中国", "四川省", "成都")),
    ("京都市", ("日本", "京都府", "京都")),
    ("浙江杭州", ("中国", "浙江省", "杭州")),
    ("浙江省杭州", ("中国", "浙江省", "杭州")),
    ("云南大理", ("中国", "云南省", "大理")),
    ("日本京都", ("日本", "京都府", "京都")),
    ("中国杭州", ("中国", "浙江省", "杭州")),
    ("Kyoto, Japan", ("日本", "京都府", "京都")),
    ("Hangzhou, Zhejiang, China", ("中国", "浙江省", "杭州")),
    ("Hong Kong, China", ("中国", "香港特别行政区", None)),
    ("Taipei City, Taiwan, China", ("中国", "台湾省", "台北市")),
    ("浙江/杭州", ("中国", "浙江省", "杭州")),
    ("云南、大理", ("中国", "云南省", "大理")),
])
def test_place_suggestions_accept_common_formats(library, client, query, expected):
    found = client.get("/api/v1/places", params={"q": query}).json()["places"]
    assert found, query
    top = found[0]
    assert (top["country"], top["province"], top["city"]) == expected


def test_place_warmup_prepares_suggestions(library, client):
    places.warmup(library.store.cfg.places_file)
    res = client.get("/api/v1/places", params={"q": "杭州市"})
    assert res.status_code == 200 and res.json()["places"][0]["city"] == "杭州"


@pytest.mark.timing
def test_place_warmup_makes_first_suggestion_fast(library, client):
    import time
    places.warmup(library.store.cfg.places_file)
    # 按处理器用时算：机器忙的时候，实际用时会把排队也算进来
    start = time.process_time()
    res = client.get("/api/v1/places", params={"q": "杭州市"})
    elapsed_ms = (time.process_time() - start) * 1000
    assert res.status_code == 200 and res.json()["places"][0]["city"] == "杭州"
    assert elapsed_ms < 100


@pytest.mark.parametrize("expr", [
    "places.builtin().center('中国', '浙江省', '杭州市') == (30.252, 120.168)",
    "places.builtin().lookup(30.25, 120.17) == ('中国', '浙江省', '杭州')",
    "bool(places.builtin().english)",
    "bool(places.builtin().catalog)",
])
def test_builtin_cold_entry_points_do_not_deadlock(expr):
    import subprocess
    import sys
    code = f"from pinejay import places; assert {expr}"
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=15)
    assert r.returncode == 0, r.stderr


def test_manual_place_by_name_uses_approx_center_on_map_and_restores(library, client):
    make_photo(library.root / "gps.jpg", seed=1, taken="2024-05-01T10:00:00", gps=(30.25, 120.17))
    make_photo(library.root / "no_gps.jpg", seed=2, taken="2024-05-02T10:00:00")
    make_photo(library.root / "custom.jpg", seed=3, taken="2024-05-03T10:00:00")
    library.index()
    gps_id, no_gps_id, custom_id = library.id("gps.jpg"), library.id("no_gps.jpg"), library.id("custom.jpg")

    # 选一个候选只传地名（不传经纬度）：自动落到城市大致中心，且在地图上按推测位置（虚线圈）单成一点
    picked = client.get("/api/v1/places", params={"q": "杭州"}).json()["places"][0]
    r = client.patch(f"/api/v1/photos/{no_gps_id}", json={"place": {k: picked[k] for k in geo.LEVELS}}).json()
    assert (r["place"]["source"], r["place"]["inferred"], r["place"]["city"]) == ("manual", False, "杭州")
    assert r["place"]["lat"] == pytest.approx(30.25, abs=0.2) and r["place"]["lon"] == pytest.approx(120.17, abs=0.2)
    assert r["place"]["from_photo_id"] is None

    # 中英文都能搜到改后的地点
    for params in ({"q": "杭州"}, {"q": "hangzhou"}, {"place": "杭州"}, {"place": "Hangzhou"}):
        assert {p["id"] for p in client.get("/api/v1/photos", params=params).json()["photos"]} == {gps_id, no_gps_id}

    # 地图上精确 GPS 点与只填地名的大致位置分开聚合，后者 inferred=True
    pts = client.get("/api/v1/photos/map", params={"zoom": 8}).json()
    assert pts["in_view"] == 2 and pts["without_place"] == 1
    by_inferred = {p["inferred"]: p for p in pts["points"]}
    assert set(by_inferred) == {False, True}
    assert by_inferred[False]["photo_id"] == gps_id and by_inferred[True]["photo_id"] == no_gps_id

    # 直辖市和特别行政区只填省一级也能落到地图上
    hk = client.get("/api/v1/places", params={"q": "香港"}).json()["places"][0]
    r_hk = client.patch(f"/api/v1/photos/{no_gps_id}", json={"place": {k: hk[k] for k in geo.LEVELS}}).json()
    assert r_hk["place"]["lat"] == pytest.approx(22.3, abs=0.3) and r_hk["place"]["lon"] == pytest.approx(114.15, abs=0.3)

    # 候选里没有的自定义地名只存城市名，不编造坐标，但照常能搜到
    r_custom = client.patch(f"/api/v1/photos/{custom_id}", json={"place": {"city": "外婆家"}}).json()
    assert (r_custom["place"]["source"], r_custom["place"]["city"], r_custom["place"]["lat"]) == ("manual", "外婆家", None)
    assert [p["id"] for p in client.get("/api/v1/photos", params={"q": "外婆家"}).json()["photos"]] == [custom_id]

    # 手动传了精确坐标时地图按精确位置画（inferred=False）
    client.patch(f"/api/v1/photos/{custom_id}", json={"place": {"lat": 35.01, "lon": 135.77}})
    kyoto_pt = [p for p in client.get("/api/v1/photos/map", params={"zoom": 8}).json()["points"] if p["photo_id"] == custom_id][0]
    assert kyoto_pt["inferred"] is False

    # 恢复原来的地点：原无定位的回到空，原有 GPS 的回到 GPS，旧手改地名不再搜到
    assert client.patch(f"/api/v1/photos/{no_gps_id}", json={"place": None}).json()["place"] is None
    assert client.get("/api/v1/photos", params={"q": "香港"}).json()["photos"] == []
    client.patch(f"/api/v1/photos/{gps_id}", json={"place": {"country": "日本", "province": "京都府", "city": "京都"}})
    assert client.get("/api/v1/photos", params={"q": "京都"}).json()["total"] == 2
    restored = client.patch(f"/api/v1/photos/{gps_id}", json={"place": None}).json()
    assert (restored["place"]["source"], restored["place"]["city"]) == ("gps", "杭州")
    assert [p["id"] for p in client.get("/api/v1/photos", params={"q": "杭州"}).json()["photos"]] == [gps_id]
