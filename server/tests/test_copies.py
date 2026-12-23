"""内容完全相同的照片只显示一份。"""
import shutil

from .conftest import make_photo


def shown(client, **params):
    return {p["id"] for p in client.get("/api/v1/photos", params=params).json()["photos"]}


def test_identical_photos_are_listed_once_but_every_folder_stays_complete(library, client):
    make_photo(library.root / "旅行/a.jpg", seed=1)
    make_photo(library.root / "旅行/b.jpg", seed=2)
    shutil.copytree(library.root / "旅行", library.root / "备份/旅行")
    make_photo(library.root / "备份/旅行/b.jpg", seed=2, note="改过说明，不算相同")
    library.index()
    a, copy = library.id("旅行/a.jpg"), library.id("备份/旅行/a.jpg")
    kept, extra = min(a, copy), max(a, copy)
    assert shown(client) == {kept, library.id("旅行/b.jpg"), library.id("备份/旅行/b.jpg")}
    assert len(shown(client, include_copies="true")) == 4
    assert shown(client, dir="备份/旅行") == {copy, library.id("备份/旅行/b.jpg")}
    info = client.get("/api/v1/library").json()
    assert (info["photos"], info["copies"]) == (3, 1)
    assert client.get("/api/v1/photos/timeline").json()["total"] == 3
    assert sum(c["count"] for c in client.get("/api/v1/photos/facets").json()["cameras"]) == 3

    found = client.get("/api/v1/copies").json()
    size = (library.root / "旅行/a.jpg").stat().st_size
    assert (found["total"], found["photos"], found["bytes"]) == (1, 1, size)
    group = found["groups"][0]
    assert group["photo"]["id"] == group["kept"]["photo_id"] == kept
    assert [c["photo_id"] for c in group["copies"]] == [extra]
    assert {group["kept"]["path"], group["copies"][0]["path"]} == {f"{library.root}/旅行", f"{library.root}/备份/旅行"}
    for photo_id, other in ((kept, extra), (extra, kept)):
        assert [c["photo_id"] for c in client.get(f"/api/v1/photos/{photo_id}").json()["copies"]] == [other]


def test_the_fullest_copy_is_kept(library, client):
    make_photo(library.root / "1/a.jpg", seed=1)
    library.index()
    # 后来放进来的那份还带着 RAW，应当显示它
    make_photo(library.root / "2/a.png", seed=5).rename(library.root / "2/a.arw")
    shutil.copy(library.root / "1/a.jpg", library.root / "2/a.jpg")
    library.index()
    assert shown(client) == {library.id("2/a.jpg")}
    # 两份各有对方没有的文件时都要显示
    make_photo(library.root / "1/a.png", seed=6)
    library.index()
    assert len(shown(client)) == 2


def test_a_copy_comes_back_when_the_kept_one_is_gone_or_the_user_touched_it(library, client):
    make_photo(library.root / "1/a.jpg", seed=1)
    (library.root / "2").mkdir()
    shutil.copy(library.root / "1/a.jpg", library.root / "2/a.jpg")
    library.index()
    kept = shown(client).pop()
    extra = next(iter(shown(client, include_copies="true") - {kept}))
    assert client.post("/api/v1/photos/star", json={"photo_ids": [extra], "starred": True}).status_code < 300
    assert extra in shown(client) and shown(client, starred="true") == {extra}
    library.index()
    assert shown(client) == {extra}  # 用户动过的那份留下，另一份收起来
    path = library.store.conn.execute("SELECT rel_path FROM files WHERE photo_id=?", (extra,)).fetchone()[0]
    (library.root / path).unlink()
    library.index(accept_missing=(library.folder_id,))
    assert shown(client) == {kept}
    assert client.get("/api/v1/copies").json() == {"groups": [], "total": 0, "photos": 0, "bytes": 0}
