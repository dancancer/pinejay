"""统一搜索：认词接口（understand）与按画面找图的文字优先。"""
import pytest

from pinejay.store import now

from .conftest import make_photo


def _add_person(store, name: str | None, *, hidden: int = 0) -> int:
    with store.tx() as c:
        return c.execute("INSERT INTO u.people(name, hidden, created_at) VALUES(?,?,?)", (name, hidden, now())).lastrowid


@pytest.fixture
def rich(library):
    make_photo(library.root / "2019/DSC00123.jpg", seed=1, taken="2019-08-10T10:00:00", make="FOTO", model="X-T3", gps=(36.07, 120.38))  # 山东 青岛
    make_photo(library.root / "2020/IMG_4567.jpg", seed=2, taken="2020-05-01T10:00:00", make="ACME", model="Cam-1", gps=(25.60, 100.27))  # 云南 大理
    make_photo(library.root / "2021/ny_01.jpg", seed=3, taken="2021-10-01T10:00:00", make="Sony", model="ILCE-7M4", gps=(40.71, -74.00))  # 美国 纽约
    make_photo(library.root / "2022/zh_01.jpg", seed=4, taken="2022-07-01T10:00:00", make="Leica", model="Q3", gps=(47.37, 8.54))  # 瑞士 苏黎世
    library.index()
    return library


def test_understand_extracts_all_five_kinds(rich, client):
    duoduo = _add_person(rich.store, "朵朵")
    _add_person(rich.store, "隐藏人", hidden=1)
    _add_person(rich.store, None)

    r = client.get("/api/v1/photos/understand", params={"q": "朵朵 2019 青岛 X-T3 DSC00123 海边"}).json()
    assert r == {
        "parts": [
            {"text": "朵朵", "kind": "person", "label": "朵朵", "filters": {"person_id": duoduo}},
            {"text": "2019", "kind": "year", "label": "2019", "filters": {"year": 2019}},
            {"text": "青岛", "kind": "place", "label": "青岛", "filters": {"place": "青岛"}},
            {"text": "X-T3", "kind": "camera", "label": "X-T3", "filters": {"q": "X-T3"}},
            {"text": "DSC00123", "kind": "file", "label": "DSC00123", "filters": {"q": "DSC00123"}},
        ],
        "rest": "海边",
    }
    # 隐藏的人物不认
    assert client.get("/api/v1/photos/understand", params={"q": "隐藏人 海边"}).json() == {"parts": [], "rest": "隐藏人 海边"}
    # 空输入
    assert client.get("/api/v1/photos/understand").json() == {"parts": [], "rest": ""}


def test_understand_plain_reverts_name_collision_and_multiword(rich, client):
    dahai = _add_person(rich.store, "大海")
    ask = lambda **p: client.get("/api/v1/photos/understand", params=p).json()

    assert ask(q="大海 日落") == {
        "parts": [{"text": "大海", "kind": "person", "label": "大海", "filters": {"person_id": dahai}}],
        "rest": "日落",
    }
    assert ask(q="大海 日落", plain=["大海"]) == {"parts": [], "rest": "大海 日落"}

    # 多个词组成的名字取最长的，且 plain 可以整段退回
    r = client.get("/api/v1/photos/understand", params={"q": "new york sunset"}, headers={"Accept-Language": "en"}).json()
    assert r == {
        "parts": [{"text": "new york", "kind": "place", "label": "New York", "filters": {"place": "纽约"}}],
        "rest": "sunset",
    }
    assert client.get("/api/v1/photos/understand", params={"q": "new york sunset", "plain": ["new york"]}).json() == {
        "parts": [],
        "rest": "new york sunset",
    }
    # 多词相机名整段退回后不再拆成单个词
    assert client.get("/api/v1/photos/understand", params={"q": "FOTO X-T3"}).json()["parts"] == [
        {"text": "FOTO X-T3", "kind": "camera", "label": "FOTO X-T3", "filters": {"q": "FOTO X-T3"}},
    ]
    assert client.get("/api/v1/photos/understand", params={"q": "FOTO X-T3", "plain": ["FOTO X-T3"]}).json() == {
        "parts": [],
        "rest": "FOTO X-T3",
    }


def test_understand_chinese_prefix_suffix_and_dali_stone(rich, client):
    duoduo = _add_person(rich.store, "朵朵")
    ask = lambda q, plain=(): client.get("/api/v1/photos/understand", params={"q": q, "plain": list(plain)}).json()

    # 开头、结尾拆词，去掉“的”“在”“去”等虚字
    assert ask("朵朵海边") == {"parts": [{"text": "朵朵", "kind": "person", "label": "朵朵", "filters": {"person_id": duoduo}}], "rest": "海边"}
    assert ask("海边朵朵") == {"parts": [{"text": "朵朵", "kind": "person", "label": "朵朵", "filters": {"person_id": duoduo}}], "rest": "海边"}
    assert ask("朵朵的海边") == {"parts": [{"text": "朵朵", "kind": "person", "label": "朵朵", "filters": {"person_id": duoduo}}], "rest": "海边"}
    assert ask("朵朵的") == {"parts": [{"text": "朵朵", "kind": "person", "label": "朵朵", "filters": {"person_id": duoduo}}], "rest": ""}
    assert ask("在青岛") == {"parts": [{"text": "青岛", "kind": "place", "label": "青岛", "filters": {"place": "青岛"}}], "rest": ""}
    assert ask("青岛市海边") == {"parts": [{"text": "青岛市", "kind": "place", "label": "青岛", "filters": {"place": "青岛"}}], "rest": "海边"}
    assert ask("朵朵青岛") == {
        "parts": [
            {"text": "朵朵", "kind": "person", "label": "朵朵", "filters": {"person_id": duoduo}},
            {"text": "青岛", "kind": "place", "label": "青岛", "filters": {"place": "青岛"}},
        ],
        "rest": "",
    }
    # 拆出来的词点回普通词后，不再拆（也不会退回去拆“青岛市”的前缀“青岛”）
    assert ask("朵朵海边", plain=["朵朵"]) == {"parts": [], "rest": "朵朵海边"}
    assert ask("青岛市海边", plain=["青岛市"]) == {"parts": [], "rest": "青岛市海边"}
    # 单字中文名不拆词，整个词才认
    lin = _add_person(rich.store, "林")
    assert ask("林 海边") == {"parts": [{"text": "林", "kind": "person", "label": "林", "filters": {"person_id": lin}}], "rest": "海边"}
    assert ask("林海边") == {"parts": [], "rest": "林海边"}
    # “大理石”去掉“大理”只剩一个字，不拆
    assert ask("大理石") == {"parts": [], "rest": "大理石"}
    assert ask("大理古镇") == {"parts": [{"text": "大理", "kind": "place", "label": "大理", "filters": {"place": "大理"}}], "rest": "古镇"}


def test_understand_priority_limits_and_variants(rich, client):
    dali = _add_person(rich.store, "大理")
    xiaoming = _add_person(rich.store, "小明")
    ask = lambda q, lang="zh": client.get("/api/v1/photos/understand", params={"q": q}, headers={"Accept-Language": lang}).json()

    # 人名和地点撞名时，人名优先
    assert ask("大理 海边") == {"parts": [{"text": "大理", "kind": "person", "label": "大理", "filters": {"person_id": dali}}], "rest": "海边"}
    # 人名、地点、年份每种最多认一个，第二个留在 rest 里
    r = ask("大理 小明 青岛 纽约 2019年 2020")
    assert [p["kind"] for p in r["parts"]] == ["person", "place", "year"]
    assert r["parts"][0]["filters"] == {"person_id": dali}
    assert r["parts"][1]["filters"] == {"place": "青岛"}
    assert r["parts"][2] == {"text": "2019年", "kind": "year", "label": "2019", "filters": {"year": 2019}}
    assert r["rest"] == "小明 纽约 2020"
    assert xiaoming > 0

    # 带不带省/市、英文、不带变音符号都认；库里没有的地点不认
    assert ask("山东省")["parts"][0]["filters"] == {"place": "山东"}
    assert ask("山东")["parts"][0]["filters"] == {"place": "山东"}
    assert ask("青岛市")["parts"][0]["filters"] == {"place": "青岛"}
    assert ask("zurich", "en")["parts"][0] == {"text": "zurich", "kind": "place", "label": "Zürich", "filters": {"place": "苏黎世"}}
    assert ask("巴黎")["parts"] == []

    # 年份边界：1900~2100
    assert ask("1900")["parts"][0]["filters"] == {"year": 1900}
    assert ask("2100年")["parts"][0]["filters"] == {"year": 2100}
    assert ask("1899 2101")["parts"] == []

    # 相机与镜头只认完整单词，不认半截；文件名带不带扩展名都认，库里没有的不认
    assert ask("35mm")["parts"] == [{"text": "35mm", "kind": "camera", "label": "35mm", "filters": {"q": "35mm"}}]
    assert ask("ACM X-T")["parts"] == []
    assert ask("DSC00123.jpg")["parts"] == [{"text": "DSC00123.jpg", "kind": "file", "label": "DSC00123.jpg", "filters": {"q": "DSC00123"}}]
    assert ask("DSC00123.png")["parts"] == []
    assert ask("IMG_45")["parts"] == [{"text": "IMG_45", "kind": "file", "label": "IMG_45", "filters": {"q": "IMG_45"}}]
    assert ask("DSC99999")["parts"] == []

    # 认出来的 filters 直接传给 GET /photos 能查到对应照片
    f = ask("青岛市 2019年")["parts"]
    merged = {}
    for p in f:
        merged.update(p["filters"])
    photos = client.get("/api/v1/photos", params=merged).json()["photos"]
    assert [p["id"] for p in photos] == [rich.id("2019/DSC00123.jpg")]


def test_understand_picks_up_new_places_immediately(library, client):
    make_photo(library.root / "a.jpg", seed=1, taken="2024-01-01T10:00:00")
    library.index()
    assert client.get("/api/v1/photos/understand", params={"q": "青岛"}).json()["parts"] == []
    pid = library.id("a.jpg")
    client.patch(f"/api/v1/photos/{pid}", json={"place": {"country": "中国", "province": "山东省", "city": "青岛"}})
    assert client.get("/api/v1/photos/understand", params={"q": "青岛"}).json()["parts"] == [
        {"text": "青岛", "kind": "place", "label": "青岛", "filters": {"place": "青岛"}},
    ]
