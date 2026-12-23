import json

import pytest

from pinejay import clock, geo, settings, vision, vocab, search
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
