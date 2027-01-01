"""旅行、附带的地名、自动相册。"""
from datetime import date, timedelta

import pytest

from pinejay import places, trips

from .conftest import make_photo

HANGZHOU, KYOTO, OSAKA, DALI = (30.25, 120.17), (35.01, 135.77), (34.69, 135.5), (25.6, 100.27)


@pytest.mark.parametrize("lat, lon, expected", [
    (30.6, 114.3, ("中国", "湖北省", "武汉")), (39.9, 116.4, ("中国", "北京市", None)), (*KYOTO, ("日本", "京都府", "京都")),
    # 与中国有关的归属按中国的口径
    (25.04, 121.56, ("中国", "台湾省", "台北市")), (24.45, 118.37, ("中国", "福建省", "金门县")), (22.3, 114.17, ("中国", "香港特别行政区", None)),
    (22.19, 113.55, ("中国", "澳门特别行政区", None)), (25.745, 123.47, ("中国", "台湾省", "钓鱼岛")), (27.59, 91.87, ("中国", "西藏自治区", None)),
    (35.2, 79.5, ("中国", "新疆维吾尔自治区", None)), (9.55, 112.89, ("中国", "海南省", "三沙市")), (15.15, 117.76, ("中国", "海南省", "三沙市")),
    # 邻近的别国地方不受影响；海边落在简化过的海岸线外也认得
    (14.6, 120.98, ("菲律宾", "马尼拉大都会", "马尼拉")), (12.24, 109.2, ("越南", "庆和省", "芽庄")), (18.25, 109.5, ("中国", "海南省", "三亚")),
    (26.21, 127.68, ("日本", "冲绳县", "那霸")), (26.18, 91.75, ("印度", "阿萨姆邦", "古瓦哈提")),
    # 其他国家之间有争议的不写国家；大洋里没有地名
    (44.95, 34.1, (None, "克里米亚自治共和国", "辛菲罗波尔")), (0, -150, (None, None, None)),
])
def test_built_in_names(lat, lon, expected):
    assert places.builtin().lookup(lat, lon) == expected


def test_other_sources_are_written_the_same_way():
    assert places.tidy("台湾", "台北市", None) == ("中国", "台湾省", "台北市")
    assert places.tidy("中国香港", "香港特别行政区", None) == ("中国", "香港特别行政区", None)
    assert places.tidy("日本", "京都府", "京都") == ("日本", "京都府", "京都")


def test_names_in_english():
    assert places.english("中国", "浙江省", "杭州") == ("China", "Zhejiang", "Hangzhou")
    assert places.english("中国", "浙江", "杭州市") == ("China", "Zhejiang", "Hangzhou")  # 模型给的写法不同也认得
    assert places.english("中国", "台湾省", "台北市") == ("China", "Taiwan", "Taipei City")
    assert places.english("中国", "香港特别行政区", None) == ("China", "Hong Kong", None)
    assert places.english("日本", "京都府", "京都") == ("Japan", "Kyoto", "Kyoto")
    assert places.english(None, "克里米亚自治共和国", None) == (None, "Crimea", None)
    assert places.english("中国", "浙江省", "外婆家") == ("China", "Zhejiang", "外婆家")
    assert places.tidy("Taiwan", "Taipei", None) == ("中国", "台湾省", "Taipei")


def test_bundled_names_are_simplified_and_corrected():
    names = dict(places.builtin().english)
    assert not [k for k in names if any(c in "縣區鎮國島聖薩" for part in k if part for c in part)]
    assert names["中国", "广西", "百色"] == "Baise" and names["中国", "天津", "汉沽"] == "Hangu" and names["中国", "陕西", "西安"] == "Xi'an"
    assert places.builtin().lookup(24.5, 118.1) == ("中国", "福建省", "厦门")


def life(*away):
    """一年里每周在家拍一天，外加几段出门：(开始, 天数, 坐标, 地名)。"""
    rows, gone = [], {}
    for start, days, spot, name in away:
        gone |= {date.fromisoformat(start) + timedelta(n): (spot, name) for n in range(days)}
    home = {date(2024, 1, 1) + timedelta(7 * n): (HANGZHOU, ("中国", "浙江省", "杭州")) for n in range(52)}
    for day, (spot, name) in (home | gone).items():
        rows += [(len(rows) + i, f"{day}T1{i}:00:00", *spot, *name) for i in range(5)]
    return rows


def test_trips_are_found_and_named():
    japan = lambda city: ("日本", "京都府" if city == "京都" else "大阪府", city)
    rows = life(("2024-04-02", 3, KYOTO, japan("京都")), ("2024-04-05", 2, OSAKA, japan("大阪")), ("2024-10-02", 4, DALI, ("中国", "云南省", "大理")),
                ("2024-06-05", 1, KYOTO, japan("京都")), ("2024-08-14", 3, (30.3, 120.3), ("中国", "浙江省", "杭州")))
    rows.append((9999, "2024-10-03T20:00:00", None, None, None, None, None))  # 那几天没有地点的也算进去
    found = trips.find(rows)
    assert [(t["title"], t["from"], t["to"], t["photos"]) for t in found] == [
        ("大理", "2024-10-02", "2024-10-05", 21), ("日本 京都、大阪", "2024-04-02", "2024-04-06", 25)]


def test_moving_house_is_not_a_trip():
    rows = life()
    rows += [(10000 + n, f"{date(2025, 1, 6) + timedelta(7 * n)}T10:00:00", *DALI, "中国", "云南省", "大理") for n in range(50)]
    assert trips.find(rows) == []


def test_titles_skip_places_passed_through():
    home = ("中国", "湖北省", "武汉")
    title = lambda **names: trips._title(trips.Counter({tuple(k.split("_")): n for k, n in names.items()}), home)
    assert title(中国_山西省_大同=50, 中国_山西_太原市=30, 中国_湖北省_武汉=40, 中国_陕西省_西安=3) == "大同、太原"
    assert trips._title(trips.Counter({("中国", "山西省", "大同"): 5, ("中国", "山西省", "太原"): 4}), home, english=True) == "Datong & Taiyuan"
    assert trips._title(trips.Counter({("日本", "京都府", "京都"): 5, ("日本", "大阪府", "大阪"): 4}), home, english=True) == "Kyoto & Osaka, Japan"
    assert trips._title(trips.Counter({("法国", "巴黎", None): 5, ("瑞士", None, None): 4, ("意大利", None, None): 3}), home, english=True) == "France, Switzerland & Italy"
    assert title(法国_巴黎_巴黎=50, 瑞士_伯尔尼_伯尔尼=30, 中国_湖北省_武汉=20) == "法国、瑞士"


def test_trips_over_http(library, client):
    for n in range(20):
        make_photo(library.root / f"home{n}.jpg", seed=n, taken=f"2024-0{1 + n // 4}-{1 + n % 4 * 7:02d}T10:00:00", gps=HANGZHOU)
    for n in range(9):
        make_photo(library.root / f"trip{n}.jpg", seed=100 + n, taken=f"2024-07-1{n // 3}T1{n % 3}:00:00", gps=KYOTO)
    library.index()
    star = library.id("trip4.jpg")
    client.post("/api/v1/photos/star", json={"photo_ids": [star], "starred": True})
    library.index()
    trip, = client.get("/api/v1/trips").json()["trips"]
    assert trip["cover_url"] and trip["cover_url"].startswith(f"/api/v1/photos/{star}/small?view=original&v=")
    assert {k: v for k, v in trip.items() if k != "cover_url"} == {
        "title": "日本 京都", "from": "2024-07-10", "to": "2024-07-12", "photos": 9, "cover_photo_id": star}
    listed = client.get("/api/v1/photos", params={"date_from": trip["from"], "date_to": trip["to"]}).json()
    assert listed["total"] == 9 and listed["photos"][0]["place_name"] == "京都"

    # 英文界面拿到英文地名；两种文字都能搜到
    english = {"Accept-Language": "en-US,en;q=0.9,zh;q=0.8"}
    assert client.get("/api/v1/trips", headers=english).json()["trips"][0]["title"] == "Kyoto, Japan"
    photo = client.get(f"/api/v1/photos/{star}", headers=english).json()
    assert (photo["place_name"], photo["place"]["country"], photo["place"]["province"]) == ("Kyoto", "Japan", "Kyoto")
    assert {"Kyoto", "Hangzhou"} == {p["city"] for p in client.get("/api/v1/photos/facets", headers=english).json()["places"]}
    for params in ({"q": "kyoto"}, {"q": "京都"}, {"place": "Kyoto"}, {"place": "Japan"}, {"place": "日本 京都"}):
        assert client.get("/api/v1/photos", params=params).json()["total"] == 9
    assert client.get("/api/v1/trips", headers={"Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}).json()["trips"][0]["title"] == "日本 京都"


def test_automatic_album(library, client):
    make_photo(library.root / "a.jpg", seed=1, taken="2024-07-10T10:00:00", model="One")
    make_photo(library.root / "b.jpg", seed=2, taken="2024-07-11T10:00:00", model="Two")
    make_photo(library.root / "c.jpg", seed=3, taken="2024-08-10T10:00:00", model="One")
    library.index()
    a, b, c = (library.id(f"{n}.jpg") for n in "abc")
    album = client.post("/api/v1/albums", json={"title": "七月", "filters": {"date_from": "2024-07-01", "date_to": "2024-07-31"}}).json()
    assert (album["photos"], album["cover_photo_id"], album["filters"]) == (2, b, {"date_from": "2024-07-01", "date_to": "2024-07-31"})
    assert (album["taken_from"], album["taken_to"]) == ("2024-07-10", "2024-07-11")
    ids = lambda **q: [p["id"] for p in client.get("/api/v1/photos", params={"album_id": album["id"], **q}).json()["photos"]]
    assert ids() == ids(sort="album") == [b, a] and ids(camera="ACME One") == [a]
    assert client.get("/api/v1/photos/timeline", params={"album_id": album["id"]}).json()["total"] == 2
    make_photo(library.root / "d.jpg", seed=4, taken="2024-07-20T10:00:00")
    library.index()
    assert len(ids()) == 3  # 新照片自己进来
    page = client.get("/api/v1/photos", params={"album_id": album["id"], "limit": 2, "sort": "album"}).json()
    assert ids(limit=2, sort="album", cursor=page["next_cursor"]) == [a]

    # 不能手动增减，也不能以别的相册或写错的条件建
    assert client.post(f"/api/v1/albums/{album['id']}/photos", json={"photo_ids": [c]}).status_code == 409
    assert client.patch(f"/api/v1/albums/{album['id']}", json={"cover_photo_id": a}).status_code == 409
    for filters in ({}, {"album_id": album["id"]}, {"nope": 1}, {"date_from": "昨天"}, [], {"q": ""}):
        assert client.post("/api/v1/albums", json={"title": "x", "filters": filters}).status_code == 400
    assert client.patch(f"/api/v1/albums/{album['id']}", json={"title": "夏天"}).json()["title"] == "夏天"
    assert client.delete(f"/api/v1/albums/{album['id']}").status_code == 204
