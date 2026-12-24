"""连拍收成一叠，压缩过的小图归到原图下面。"""
from PIL import Image, ImageEnhance

from pinejay import settings, similar
from pinejay.indexer import derive

from .conftest import make_photo


def shown(client, **params):
    return {p["id"]: p["burst"] for p in client.get("/api/v1/photos", params=params).json()["photos"]}


def variant(source, target, seconds, change=lambda im: im):
    """同一画面略有变化的另一张，相机时间晚几秒。"""
    with Image.open(source) as im:
        exif = im.getexif()
        exif.get_ifd(0x8769)[0x9003] = f"2024:05:01 10:00:{seconds:02d}"
        change(im.convert("RGB")).save(target, quality=90, exif=exif)


def test_a_burst_shows_its_best_photo(library, client):
    root = library.root
    first = make_photo(root / "a/1.jpg", seed=1)
    soft = lambda im: im.resize((40, 30)).resize(im.size)
    variant(first, root / "a/2.jpg", 2, lambda im: ImageEnhance.Brightness(soft(im)).enhance(0.6))  # 包围曝光也算
    variant(first, root / "a/3.jpg", 5, soft)
    variant(first, root / "a/4.jpg", 30)                    # 隔得久了
    make_photo(root / "a/5.jpg", seed=9, taken="2024-05-01T10:00:06")  # 画面不同
    library.index()
    ids = {n: library.id(f"a/{n}.jpg") for n in range(1, 6)}
    assert shown(client) == {ids[1]: 3, ids[4]: 0, ids[5]: 0}
    assert len(shown(client, include_copies="true")) == len(shown(client, dir="a")) == 5
    for n in (1, 3):  # 从哪一张看都是同一叠，按时间排
        similar = client.get(f"/api/v1/photos/{ids[n]}").json()["similar"]
        assert [p["id"] for p in similar["burst"]] == [ids[1], ids[2], ids[3]] and similar["small"] == []

    # 用户选中的那张当封面
    client.post("/api/v1/photos/star", json={"photo_ids": [ids[3]], "starred": True})
    assert set(shown(client)) == {ids[1], ids[3], ids[4], ids[5]}  # 马上就能看到
    derive(library.store)
    assert shown(client) == {ids[3]: 3, ids[4]: 0, ids[5]: 0}

    settings.update(library.store, {"group_similar": False})
    derive(library.store)
    assert len(shown(client)) == 5


def test_two_quick_shots_stay_apart(library, client):
    first = make_photo(library.root / "1.jpg", seed=1)
    variant(first, library.root / "2.jpg", 1)
    library.index()
    assert len(shown(client)) == 2


def test_a_compressed_copy_goes_under_the_original(library, client):
    original = make_photo(library.root / "原图.jpg", seed=1, size=(960, 720))
    with Image.open(original) as im:
        im.resize((480, 360)).save(library.root / "微信.jpg", quality=40)
        im.resize((480, 480)).save(library.root / "拉方了.jpg", quality=40)
    make_photo(library.root / "别的.jpg", seed=2, make=None, taken=None)
    Image.new("RGB", (400, 300), (250, 250, 250)).save(library.root / "白图.jpg")
    make_photo(library.root / "白墙.jpg", seed=3)
    library.index()
    main, small = library.id("原图.jpg"), library.id("微信.jpg")
    assert set(shown(client)) == {library.id(f"{n}.jpg") for n in ("原图", "拉方了", "别的", "白图", "白墙")}
    assert [x["photo_id"] for x in client.get(f"/api/v1/photos/{main}").json()["similar"]["small"]] == [small]
    (library.root / "原图.jpg").unlink()
    library.index(accept_missing=[1])
    assert small in shown(client)  # 原图没了，小图就得露出来


def test_a_very_long_burst_is_shown_around_the_photo_being_viewed(library, client, monkeypatch):
    """延时摄影一叠上千张：封面上写全部张数，点开只给前后几张，往后翻能一直翻到底。"""
    monkeypatch.setattr(similar, "NEARBY", 2)
    first = make_photo(library.root / "00.jpg", seed=1)
    for i in range(1, 9):
        variant(first, library.root / f"{i:02d}.jpg", i * 2)
    library.index()
    ids = [library.id(f"{i:02d}.jpg") for i in range(9)]
    (cover, total), = shown(client).items()
    assert total == 9
    for n, expected in ((0, ids[:3]), (4, ids[2:7]), (8, ids[6:])):
        near = client.get(f"/api/v1/photos/{ids[n]}").json()["similar"]
        assert [p["id"] for p in near["burst"]] == expected
        assert (near["burst_start"], near["burst_total"], near["burst_cover"]) == (ids.index(expected[0]), 9, cover)
