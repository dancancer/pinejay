"""统一搜索：认词接口（understand）与按画面找图的文字优先。"""
import numpy as np
import pytest

from pinejay import embed, settings, vocab
from pinejay.store import now

from .conftest import make_photo
from .test_embed import STANDARD, look, ort  # noqa: F401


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
        "parts": [{"text": "new york", "kind": "place", "label": "New York", "filters": {"place": "New York"}}],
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
    assert ask("zurich", "en")["parts"][0] == {"text": "zurich", "kind": "place", "label": "Zürich", "filters": {"place": "Zurich"}}
    assert [p["id"] for p in client.get("/api/v1/photos", params={"place": "Zurich"}).json()["photos"]] == [rich.id("2022/zh_01.jpg")]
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


def test_understand_english_homonym_places_keep_all_matches(library, client):
    make_photo(library.root / "suzhou_js.jpg", seed=1, taken="2024-01-01T10:00:00", gps=(31.30, 120.58))  # 江苏 苏州
    make_photo(library.root / "suzhou_ah.jpg", seed=2, taken="2024-01-02T10:00:00", gps=(33.63, 116.98))  # 安徽 宿州
    library.index()

    r = client.get("/api/v1/photos/understand", params={"q": "Suzhou sunset"}).json()
    assert r == {
        "parts": [{"text": "Suzhou", "kind": "place", "label": "Suzhou", "filters": {"place": "Suzhou"}}],
        "rest": "sunset",
    }
    found = {p["id"] for p in client.get("/api/v1/photos", params=r["parts"][0]["filters"]).json()["photos"]}
    assert found == {library.id("suzhou_js.jpg"), library.id("suzhou_ah.jpg")}
    # 用中文写明哪一个时仍只命中对应的城市
    js = client.get("/api/v1/photos/understand", params={"q": "苏州"}).json()["parts"][0]
    assert js["filters"] == {"place": "苏州"}
    assert [p["id"] for p in client.get("/api/v1/photos", params=js["filters"]).json()["photos"]] == [library.id("suzhou_js.jpg")]


def test_understand_long_camera_and_lens_names_stay_single_part(library, client):
    make_photo(library.root / "a.jpg", seed=1, taken="2024-01-01T10:00:00", make="Apple", model="iPhone 15 Pro Max")
    library.index()
    with library.store.tx() as c:
        c.execute("UPDATE meta SET lens=? WHERE photo_id=?", ("FE 24-70mm F2.8 GM II", library.id("a.jpg")))
    from pinejay import search
    search.refresh_vocab(library.store)

    r = client.get("/api/v1/photos/understand", params={"q": "Apple iPhone 15 Pro Max 日落"}).json()
    assert r == {
        "parts": [{"text": "Apple iPhone 15 Pro Max", "kind": "camera", "label": "Apple iPhone 15 Pro Max", "filters": {"q": "Apple iPhone 15 Pro Max"}}],
        "rest": "日落",
    }
    assert client.get("/api/v1/photos/understand", params={"q": "Apple iPhone 15 Pro Max", "plain": ["Apple iPhone 15 Pro Max"]}).json() == {
        "parts": [],
        "rest": "Apple iPhone 15 Pro Max",
    }
    r2 = client.get("/api/v1/photos/understand", params={"q": "FE 24-70mm F2.8 GM II"}).json()
    assert r2["parts"] == [{"text": "FE 24-70mm F2.8 GM II", "kind": "camera", "label": "FE 24-70mm F2.8 GM II", "filters": {"q": "FE 24-70mm F2.8 GM II"}}]


def test_understand_vocab_stored_in_state_and_updates_on_edit_and_remove(library, client, tmp_path):
    from pinejay import search
    make_photo(library.root / "a.jpg", seed=1, taken="2024-01-01T10:00:00", make="Leica", model="Q3")
    library.index()
    assert client.get("/api/v1/photos/understand", params={"q": "青岛"}).json()["parts"] == []
    pid = library.id("a.jpg")
    client.patch(f"/api/v1/photos/{pid}", json={"place": {"country": "中国", "province": "山东省", "city": "青岛"}})
    assert client.get("/api/v1/photos/understand", params={"q": "青岛"}).json()["parts"] == [
        {"text": "青岛", "kind": "place", "label": "青岛", "filters": {"place": "青岛"}},
    ]
    # state 里保存了结构化的地点（带国家、省、市与张数）以及相机和镜头
    vocab_state = search.vocab_data(library.store.conn)
    assert vocab_state["places"] == [{"country": "中国", "province": "山东省", "city": "青岛", "count": 1}]
    assert "Leica Q3" in vocab_state["cameras"]

    # 移除文件夹后词表同步更新，已移除文件夹的地点和相机不再识别
    assert client.delete(f"/api/v1/folders/{library.folder_id}").status_code == 204
    assert search.vocab_data(library.store.conn) == {"places": [], "cameras": [], "lenses": []}
    assert client.get("/api/v1/photos/understand", params={"q": "青岛 Leica Q3"}).json() == {"parts": [], "rest": "青岛 Leica Q3"}


def _prepare_semantic(library):
    home = library.store.cfg.data_dir / "models"
    home.mkdir(exist_ok=True)
    (home / embed.VOCAB.name).write_text("[UNK]\n[CLS]\n[SEP]", encoding="utf-8", newline="\n")
    for model in embed.MODELS.values():
        for path in embed._halves(library.store.cfg, model).values():
            path.write_bytes(b"")
    settings.update(library.store, {"semantic_enabled": True})


def _set_score(store, photo_id: int, score: float | None) -> None:
    cid = store.conn.execute("SELECT content_id FROM photos WHERE id=?", (photo_id,)).fetchone()[0]
    with store.tx() as c:
        if score is None:
            c.execute("DELETE FROM embeddings WHERE content_id=?", (cid,))
        else:
            c.execute("INSERT OR REPLACE INTO embeddings(content_id, model, vec) VALUES(?,?,?)",
                      (cid, STANDARD.name, np.array([score, 1.0], dtype=np.float32).tobytes()))


def _walk_semantic(client, **params):
    ids, cursor, first = [], None, None
    while True:
        r = client.get("/api/v1/photos", params={**params, **({"cursor": cursor} if cursor else {})}).json()
        first = first or r
        ids += [p["id"] for p in r["photos"]]
        cursor = r["next_cursor"]
        if not cursor:
            return ids, first


def test_semantic_pins_user_text_ahead_and_pages_cleanly(library, client, ort):
    make_photo(library.root / "2024/a.jpg", seed=1, taken="2024-02-09T20:00:00")
    make_photo(library.root / "2024/b.jpg", seed=2, taken="2024-02-09T19:00:00")
    make_photo(library.root / "年夜饭/c.jpg", seed=3, taken="2024-02-09T18:00:00")
    make_photo(library.root / "2024/d.jpg", seed=4, taken="2024-02-09T17:00:00")
    make_photo(library.root / "2024/e.jpg", seed=5, taken="2024-02-09T16:00:00")
    make_photo(library.root / "2024/f.jpg", seed=6, taken="2024-02-09T15:00:00")
    make_photo(library.root / "2024/g.jpg", seed=7, taken="2024-02-09T14:00:00")
    library.index()
    _prepare_semantic(library)
    look(library)

    a, b, c, d, e, f, g = (library.id(p) for p in ("2024/a.jpg", "2024/b.jpg", "年夜饭/c.jpg", "2024/d.jpg", "2024/e.jpg", "2024/f.jpg", "2024/g.jpg"))
    # a：手写说明包含全部词，且画面得分极低；b：手写说明包含全部词，且没有图像向量；c：文件夹名含“年夜饭”，画面得分高
    client.patch(f"/api/v1/photos/{a}", json={"description": "全家最后一顿年夜饭"})
    client.patch(f"/api/v1/photos/{b}", json={"description": "最后一顿年夜饭合影"})
    # f、g：模型描述/标签包含全部词，不是用户手写，不置顶，但画面未过线或未算向量时在末尾兜底不漏掉
    with library.store.tx() as tx:
        for pid, desc, text in ((f, "最后一顿年夜饭", "最后一顿年夜饭"), (g, "餐桌上的晚饭", "餐桌上的晚饭 最后一顿 年夜饭")):
            cid = tx.execute("SELECT content_id FROM photos WHERE id=?", (pid,)).fetchone()[0]
            tx.execute("INSERT INTO vision(content_id, model, prompt_ver, created_at, description, search_text) VALUES(?,?,?,?,?,?)",
                       (cid, "m", vocab.PROMPT_VER, now(), desc, text))
    from pinejay import search
    search.refresh_texts(library.store)

    _set_score(library.store, a, 0.01)   # 画面不像，但手写说明对得上 -> 第一段
    _set_score(library.store, b, None)   # 还没算向量，但手写说明对得上 -> 第一段
    _set_score(library.store, c, 0.90)   # 画面过线 -> 第二段（搜“年夜饭”时进第一段且不重复）
    _set_score(library.store, d, 0.80)   # 画面过线（高于 0.9 * 0.7 = 0.63）-> 第二段
    _set_score(library.store, e, 0.30)   # 不太像且文字不对 -> 较不相似
    _set_score(library.store, f, 0.20)   # 模型描述命中但画面未过线 -> 第三段兜底（不排在 c/d 前面，也不丢进较不相似）
    _set_score(library.store, g, None)   # 模型标签命中且还没算向量 -> 第三段兜底

    # 搜“最后一顿 年夜饭”：三段顺序 [a, b] -> [c, d] -> [f, g]，e 落在较不相似
    strict_ids, first = _walk_semantic(client, semantic="最后一顿 年夜饭", limit=1)
    assert strict_ids == [a, b, c, d, f, g]
    assert first["total"] == 6 and first["less_similar"] == 1
    assert "score" not in client.get("/api/v1/photos", params={"semantic": "最后一顿 年夜饭", "limit": 2}).json()["photos"][1]

    # 接着从 less_similar_cursor 取不太像的，不重不漏
    tail_ids, _ = _walk_semantic(client, semantic="最后一顿 年夜饭", loose="true", cursor=first["less_similar_cursor"], limit=1)
    assert tail_ids == [e]
    assert len(strict_ids + tail_ids) == len(set(strict_ids + tail_ids)) == 7

    # 直接 loose=true 从头翻页，与 strict + tail 顺序完全一致
    all_ids, all_first = _walk_semantic(client, semantic="最后一顿 年夜饭", loose="true", limit=2)
    assert all_ids == [a, b, c, d, f, g, e] and all_first["total"] == 7 and "less_similar" not in all_first

    # 搜“年夜饭”：a、b、c 进第一段，d 进第二段，f、g 进第三段，e 进较不相似，全库不重不漏
    ids2, first2 = _walk_semantic(client, semantic="年夜饭", limit=2)
    assert ids2 == [a, b, c, d, f, g] and first2["total"] == 6 and first2["less_similar"] == 1
    tail2, _ = _walk_semantic(client, semantic="年夜饭", loose="true", cursor=first2["less_similar_cursor"], limit=2)
    assert tail2 == [e]


def test_semantic_shows_text_matches_even_when_visual_finds_none(library, client, ort):
    make_photo(library.root / "2024/dinner_2024.jpg", seed=1, taken="2024-02-09T20:00:00")
    make_photo(library.root / "2024/other.jpg", seed=2, taken="2024-02-09T19:00:00")
    library.index()
    _prepare_semantic(library)
    look(library)

    a, b = library.id("2024/dinner_2024.jpg"), library.id("2024/other.jpg")
    # 两张画面得分都低于 STANDARD.floor (0.05)，纯画面找不到任何一张
    _set_score(library.store, a, 0.01)
    _set_score(library.store, b, 0.02)

    r = client.get("/api/v1/photos", params={"semantic": "dinner_2024"}).json()
    assert [p["id"] for p in r["photos"]] == [a] and r["total"] == 1 and r["less_similar"] == 1
    more = client.get("/api/v1/photos", params={"semantic": "dinner_2024", "loose": "true", "cursor": r["less_similar_cursor"]}).json()
    assert [p["id"] for p in more["photos"]] == [b]


def test_scoped_search_in_manual_and_auto_albums(library, client, ort):
    make_photo(library.root / "2024/a.jpg", seed=1, taken="2024-05-01T10:00:00", make="FOTO", model="X-T3")
    make_photo(library.root / "2024/b.jpg", seed=2, taken="2024-05-02T10:00:00", make="FOTO", model="X-T3")
    make_photo(library.root / "2023/c.jpg", seed=3, taken="2023-05-01T10:00:00", make="ACME", model="Cam-1")
    library.index()
    _prepare_semantic(library)
    look(library)

    a, b, c = library.id("2024/a.jpg"), library.id("2024/b.jpg"), library.id("2023/c.jpg")
    for pid in (a, b, c):
        client.patch(f"/api/v1/photos/{pid}", json={"description": "海边日落"})
        _set_score(library.store, pid, 0.8)

    manual = client.post("/api/v1/albums", json={"title": "精选", "photo_ids": [a]}).json()["id"]
    auto = client.post("/api/v1/albums", json={"title": "2024年", "filters": {"year": 2024}}).json()["id"]

    # 普通相册里搜索不带出相册外的照片（文字和画面都一样）
    assert [p["id"] for p in client.get("/api/v1/photos", params={"album_id": manual, "q": "海边"}).json()["photos"]] == [a]
    assert [p["id"] for p in client.get("/api/v1/photos", params={"album_id": manual, "semantic": "海边"}).json()["photos"]] == [a]
    # 自动相册里搜索不带出自动相册外的照片
    assert [p["id"] for p in client.get("/api/v1/photos", params={"album_id": auto, "q": "海边"}).json()["photos"]] == [b, a]
    assert [p["id"] for p in client.get("/api/v1/photos", params={"album_id": auto, "semantic": "海边"}).json()["photos"]] == [b, a]

    # 关掉找图时，用 understand 认出来的条件加 q 一样能搜
    settings.update(library.store, {"semantic_enabled": False})
    u = client.get("/api/v1/photos/understand", params={"q": "2024 X-T3 日落"}).json()
    assert [p["kind"] for p in u["parts"]] == ["year", "camera"] and u["rest"] == "日落"
    params = {"album_id": auto, "year": 2024, "q": "X-T3 日落"}
    assert [p["id"] for p in client.get("/api/v1/photos", params=params).json()["photos"]] == [b, a]
