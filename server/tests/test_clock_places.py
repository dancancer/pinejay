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
