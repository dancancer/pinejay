"""文件夹换位置核对、改名、不收录子文件夹的接口与行为测试。"""
import os
import shutil

import pytest

from pinejay import folders, preview, userdata
from pinejay.store import now

from .conftest import make_photo


def album_files(lib, album_id: int) -> list[str]:
    return [r[0] for r in lib.store.conn.execute(
        """SELECT f.rel_path FROM u.album_items i JOIN u.links l ON l.mark_id=i.mark_id JOIN files f ON f.photo_id=l.photo_id
           WHERE i.album_id=? ORDER BY i.position""", (album_id,))]


def test_check_path_matches_partial_none_and_size_mismatch(library, client, tmp_path):
    for i, rel in enumerate(("a/1.jpg", "a/2.jpg", "b/3.jpg")):
        make_photo(library.root / rel, seed=i, size=(64, 48))
    library.index()
    moved = tmp_path / "moved"
    shutil.copytree(library.root, moved)

    url = f"/api/v1/folders/{library.folder_id}/check"
    assert client.post(url, json={"path": str(moved)}).json() == {"checked": 3, "found": 3, "missing": []}

    # 大小不一致、缺失、被换成目录都不算对得上
    with open(moved / "a/2.jpg", "ab") as f:
        f.write(b"x")
    (moved / "b/3.jpg").unlink()
    assert client.post(url, json={"path": str(moved)}).json() == {"checked": 3, "found": 1, "missing": ["a/2.jpg", "b/3.jpg"]}

    (moved / "a/1.jpg").unlink()
    (moved / "a/1.jpg").mkdir()
    assert client.post(url, json={"path": str(moved)}).json() == {"checked": 3, "found": 0, "missing": ["a/1.jpg", "a/2.jpg", "b/3.jpg"]}

    empty = tmp_path / "other"
    empty.mkdir()
    assert client.post(url, json={"path": str(empty)}).json() == {"checked": 3, "found": 0, "missing": ["a/1.jpg", "a/2.jpg", "b/3.jpg"]}


def test_check_path_samples_evenly_up_to_50_and_caps_missing_at_5(library, client, tmp_path):
    for i in range(120):
        make_photo(library.root / f"d{i:03d}/p{i:03d}.jpg", seed=i, size=(32, 24))
    library.index()
    moved = tmp_path / "moved"
    shutil.copytree(library.root, moved)

    url = f"/api/v1/folders/{library.folder_id}/check"
    assert client.post(url, json={"path": str(moved)}).json() == {"checked": 50, "found": 50, "missing": []}

    # 删掉首尾文件，均匀抽样一定能抽到头尾
    (moved / "d000/p000.jpg").unlink()
    (moved / "d119/p119.jpg").unlink()
    r = client.post(url, json={"path": str(moved)}).json()
    assert r == {"checked": 50, "found": 48, "missing": ["d000/p000.jpg", "d119/p119.jpg"]}

    # 缺失很多时，missing 最多只列 5 个
    empty = tmp_path / "empty"
    empty.mkdir()
    r = client.post(url, json={"path": str(empty)}).json()
    assert r["checked"] == 50 and r["found"] == 0 and len(r["missing"]) == 5 and r["missing"][0] == "d000/p000.jpg"


def test_check_path_empty_folder(library, client, tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    r = client.post(f"/api/v1/folders/{library.folder_id}/check", json={"path": str(target)})
    assert r.status_code == 200 and r.json() == {"checked": 0, "found": 0, "missing": []}


def test_check_path_writes_nothing(library, client, tmp_path):
    make_photo(library.root / "a/1.jpg", seed=1, size=(64, 48))
    library.index()
    moved = tmp_path / "moved"
    shutil.move(str(library.root), str(moved))
    library.index()  # 原目录已 offline

    c = library.store.conn
    snap = lambda: (
        [tuple(r) for r in c.execute("SELECT * FROM u.folders ORDER BY id")],
        [tuple(r) for r in c.execute("SELECT * FROM folder_state ORDER BY folder_id")],
        [tuple(r) for r in c.execute("SELECT * FROM files ORDER BY id")],
        [tuple(r) for r in c.execute("SELECT * FROM photos ORDER BY id")],
    )
    before = snap()
    r = client.post(f"/api/v1/folders/{library.folder_id}/check", json={"path": str(moved)})
    assert r.status_code == 200 and r.json() == {"checked": 1, "found": 1, "missing": []}
    assert snap() == before
    folder = client.get("/api/v1/folders").json()["folders"][0]
    assert folder["path"] == str(library.root) and folder["status"] == "offline"


def test_check_path_errors_and_overlap_message(library, client, tmp_path):
    make_photo(library.root / "a/1.jpg", seed=1, size=(64, 48))
    library.index()
    other = tmp_path / "other_disk"
    (other / "sub").mkdir(parents=True)
    other_id = folders.add(library.store, str(other), name="老硬盘")

    url = f"/api/v1/folders/{library.folder_id}/check"
    assert client.post("/api/v1/folders/999/check", json={"path": str(library.root)}).status_code == 404
    for bad in ({}, {"path": ""}, {"path": "relative/dir"}, {"path": 123}, {"path": str(library.root), "extra": 1}):
        r = client.post(url, json=bad)
        assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_request", bad

    assert client.post(url, json={"path": str(tmp_path / "nope")}).json()["error"]["code"] == "folder_not_found"
    assert client.post(url, json={"path": str(library.root / "a/1.jpg")}).json()["error"]["code"] == "folder_not_found"
    assert client.post(url, json={"path": str(library.store.cfg.data_dir)}).json()["error"]["code"] == "folder_contains_data"

    # 与另一个已添加文件夹重叠（相同、子目录、父目录）时报错说人话
    for target in (other, other / "sub"):
        r = client.post(url, json={"path": str(target)})
        assert r.status_code == 409
        err = r.json()["error"]
        assert err["code"] == "folder_overlaps"
        assert err["details"]["folder_id"] == other_id and err["details"]["name"] == "老硬盘"
        assert "老硬盘" in err["message"] and "重叠" in err["message"]

    # 核对自己的路径或自己的子目录不报重叠
    assert client.post(url, json={"path": str(library.root)}).status_code == 200
    assert client.post(url, json={"path": str(library.root / "a")}).json() == {"checked": 1, "found": 0, "missing": ["a/1.jpg"]}

    # 已移除的文件夹返回 404
    folders.remove(library.store, other_id)
    assert client.post(f"/api/v1/folders/{other_id}/check", json={"path": str(other)}).status_code == 404


@pytest.mark.parametrize("how", ["rename", "copy_new_mtime"])
def test_move_folder_preserves_ids_stars_albums_vision_and_skips_preview_render(library, client, tmp_path, monkeypatch, how):
    rels = ("a/one.jpg", "a/two.jpg", "b/three.jpg")
    for i, rel in enumerate(rels):
        make_photo(library.root / rel, seed=i, taken=f"2024-05-0{i + 1}T10:00:00", size=(120, 90))
    library.index()
    ids_before = {rel: library.id(rel) for rel in rels}
    userdata.set_star(library.store, [ids_before["a/one.jpg"]], True)
    album_id = userdata.create_album(library.store, "旅行", [ids_before["a/two.jpg"], ids_before["a/one.jpg"]])
    library.store.conn.execute(
        "INSERT INTO vision(content_id, model, prompt_ver, created_at, description) SELECT content_id, 'm', 'p1', ?, '海边日落' FROM photos WHERE id=?",
        (now(), ids_before["a/one.jpg"]))

    moved = tmp_path / "new_drive"
    if how == "rename":
        os.rename(library.root, moved)
    else:
        shutil.copytree(library.root, moved)
        for p in moved.rglob("*.jpg"):
            st = p.stat()
            os.utime(p, (st.st_atime, st.st_mtime + 123))
        shutil.rmtree(library.root)

    # 先核对再换位置
    assert client.post(f"/api/v1/folders/{library.folder_id}/check", json={"path": str(moved)}).json() == {
        "checked": 3, "found": 3, "missing": [],
    }
    rendered = []
    original = preview.render
    monkeypatch.setattr(preview, "render", lambda *a: rendered.append(a[0].name) or original(*a))

    r = client.patch(f"/api/v1/folders/{library.folder_id}", json={"path": str(moved)})
    assert r.status_code == 200 and r.json()["path"] == str(moved.resolve())
    library.index()

    assert {rel: library.id(rel) for rel in rels} == ids_before
    assert library.starred() == {"a/one.jpg"}
    assert album_files(library, album_id) == ["a/two.jpg", "a/one.jpg"]
    assert userdata.albums(library.store.conn, album_id)[0]["not_found"] == 0
    desc = library.store.conn.execute(
        "SELECT v.description FROM photos p JOIN vision v ON v.content_id=p.content_id WHERE p.id=?",
        (ids_before["a/one.jpg"],)).fetchone()[0]
    assert desc == "海边日落"
    assert rendered == []
    detail = client.get(f"/api/v1/photos/{ids_before['a/one.jpg']}").json()
    assert detail["available"] is True and detail["folder"]["path"] == str(moved.resolve())


def test_move_offline_folder_back_online(library, client, tmp_path, monkeypatch):
    make_photo(library.root / "x.jpg", seed=1, size=(64, 48))
    library.index()
    pid = library.id("x.jpg")
    userdata.set_star(library.store, [pid], True)

    moved = tmp_path / "new_mount"
    os.rename(library.root, moved)
    library.index()
    assert client.get("/api/v1/folders").json()["folders"][0]["status"] == "offline"
    assert client.get(f"/api/v1/photos/{pid}").json()["available"] is False

    rendered = []
    original = preview.render
    monkeypatch.setattr(preview, "render", lambda *a: rendered.append(a[0].name) or original(*a))
    assert client.post(f"/api/v1/folders/{library.folder_id}/check", json={"path": str(moved)}).json() == {
        "checked": 1, "found": 1, "missing": [],
    }
    assert client.patch(f"/api/v1/folders/{library.folder_id}", json={"path": str(moved)}).status_code == 200
    library.index()
    assert client.get("/api/v1/folders").json()["folders"][0]["status"] == "online"
    assert library.id("x.jpg") == pid and library.starred() == {"x.jpg"} and rendered == []


def test_rename_folder(library, client):
    url = f"/api/v1/folders/{library.folder_id}"
    r = client.patch(url, json={"name": " 家庭相册 "})
    assert r.status_code == 200 and r.json()["name"] == "家庭相册"
    for bad in ("", "   ", None, 123):
        r = client.patch(url, json={"name": bad})
        assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_request", bad


def test_exclude_and_restore_preserves_stars_albums_and_files(library, client, monkeypatch):
    for i in range(25):
        make_photo(library.root / f"a/p{i:02d}.jpg", seed=i, size=(64, 48))
    make_photo(library.root / "b/keep.jpg", seed=99, size=(64, 48))
    library.index()

    userdata.set_star(library.store, [library.id("a/p00.jpg")], True)
    album_id = userdata.create_album(library.store, "合集", [library.id("b/keep.jpg"), library.id("a/p00.jpg"), library.id("a/p01.jpg")])

    # 排除占大半数量的子文件夹：照片从 RawLab Photos 里消失、原文件不动、不误判为 suspicious
    r = client.patch(f"/api/v1/folders/{library.folder_id}", json={"exclude": ["a"]})
    assert r.status_code == 200 and r.json()["exclude"] == ["a"]
    library.index()

    folder = client.get("/api/v1/folders").json()["folders"][0]
    assert folder["status"] == "online" and folder["photos"] == 1
    assert (library.root / "a/p00.jpg").is_file() and (library.root / "a/p24.jpg").is_file()
    assert library.starred() == set()
    album = userdata.albums(library.store.conn, album_id)[0]
    assert (album["photos"], album["not_found"]) == (1, 2)

    # 去掉排除后重新出现，星标和相册顺序都回来，也不重新生成预览
    rendered = []
    original = preview.render
    monkeypatch.setattr(preview, "render", lambda *a: rendered.append(a[0].name) or original(*a))
    r = client.patch(f"/api/v1/folders/{library.folder_id}", json={"exclude": []})
    assert r.status_code == 200 and r.json()["exclude"] == []
    library.index()

    folder = client.get("/api/v1/folders").json()["folders"][0]
    assert folder["status"] == "online" and folder["photos"] == 26
    assert library.starred() == {"a/p00.jpg"}
    assert album_files(library, album_id) == ["b/keep.jpg", "a/p00.jpg", "a/p01.jpg"]
    assert userdata.albums(library.store.conn, album_id)[0]["not_found"] == 0
    assert rendered == []


def test_exclude_only_subfolder_is_online_not_offline(library, client):
    make_photo(library.root / "only/1.jpg", seed=1, size=(64, 48))
    make_photo(library.root / "only/2.jpg", seed=2, size=(64, 48))
    library.index()
    assert client.patch(f"/api/v1/folders/{library.folder_id}", json={"exclude": ["only"]}).status_code == 200
    library.index()
    folder = client.get("/api/v1/folders").json()["folders"][0]
    assert folder["status"] == "online" and folder["photos"] == 0
    assert (library.root / "only/1.jpg").is_file()
    assert client.patch(f"/api/v1/folders/{library.folder_id}", json={"exclude": []}).status_code == 200
    library.index()
    assert client.get("/api/v1/folders").json()["folders"][0]["photos"] == 2


@pytest.mark.parametrize("bad", [
    "/etc", "/a/b", "/", "\\sub", "\\\\nas\\share\\sub",
    "C:\\photos\\sub", "C:/photos/sub", "D:sub",
    "..", "../other", "a/../b", "a\\..\\b", ".", "a/./b",
])
def test_exclude_rejects_absolute_and_traversal_paths(library, client, tmp_path, bad):
    r = client.patch(f"/api/v1/folders/{library.folder_id}", json={"exclude": [bad]})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_request"
    extra = tmp_path / "extra"
    extra.mkdir()
    r = client.post("/api/v1/folders", json={"path": str(extra), "exclude": [bad]})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_request"


def test_exclude_accepts_windows_backslash_relative_paths(library, client):
    for rel in ("a/keep.jpg", "a/sub/skip1.jpg", "b/nested/skip2.jpg"):
        make_photo(library.root / rel, size=(64, 48))
    r = client.patch(f"/api/v1/folders/{library.folder_id}", json={"exclude": ["a\\sub", "b\\nested\\", "a/sub"]})
    assert r.status_code == 200 and r.json()["exclude"] == ["a/sub", "b/nested"]
    library.index()
    assert {row[0] for row in library.store.conn.execute("SELECT rel_path FROM files")} == {"a/keep.jpg"}


def test_check_path_does_not_follow_intermediate_or_leaf_symlinks(library, client, tmp_path):
    make_photo(library.root / "real/ok.jpg", seed=1, size=(64, 48))
    make_photo(library.root / "linked/a.jpg", seed=2, size=(64, 48))
    make_photo(library.root / "leaf.jpg", seed=3, size=(64, 48))
    library.index()

    outside = tmp_path / "outside"
    make_photo(outside / "linked/a.jpg", seed=2, size=(64, 48))
    shutil.copy2(library.root / "linked/a.jpg", outside / "linked/a.jpg")
    shutil.copy2(library.root / "leaf.jpg", outside / "leaf.jpg")

    moved = tmp_path / "moved"
    (moved / "real").mkdir(parents=True)
    shutil.copy2(library.root / "real/ok.jpg", moved / "real/ok.jpg")
    os.symlink(outside / "linked", moved / "linked")
    os.symlink(outside / "leaf.jpg", moved / "leaf.jpg")

    r = client.post(f"/api/v1/folders/{library.folder_id}/check", json={"path": str(moved)})
    assert r.status_code == 200
    assert r.json() == {"checked": 3, "found": 1, "missing": ["leaf.jpg", "linked/a.jpg"]}


def test_add_exclude_resolves_symlink_and_rejects_outside(library, client, tmp_path):
    make_photo(library.root / "keep/a.jpg", seed=1, size=(64, 48))
    make_photo(library.root / "skip/b.jpg", seed=2, size=(64, 48))
    library.index()

    # 软链接指向照片文件夹（模拟桌面选择器返回的软链接或映射盘路径）
    link_root = tmp_path / "link_photos"
    os.symlink(library.root, link_root)
    url = f"/api/v1/folders/{library.folder_id}/exclude"
    r = client.post(url, json={"path": str(link_root / "skip")})
    assert r.status_code == 200 and r.json()["exclude"] == ["skip"]
    library.index()
    assert {row[0] for row in library.store.conn.execute("SELECT rel_path FROM files")} == {"keep/a.jpg"}

    # 文件夹本身、外部目录、指向外部的软链接都要拒绝
    outside = tmp_path / "outside"
    outside.mkdir()
    escape = library.root / "escape"
    os.symlink(outside, escape)
    for bad in (library.root, link_root, outside, escape):
        r = client.post(url, json={"path": str(bad)})
        assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_request", bad


def test_copy_move_preserves_file_mtime_and_manual_time_while_content_change_rereads(library, client, tmp_path):
    from datetime import datetime
    t_old = datetime(2021, 6, 15, 10, 0, 0).timestamp()
    t_new = datetime(2026, 12, 25, 12, 0, 0).timestamp()
    for i, rel in enumerate(("misc/shot.png", "misc/manual.png", "misc/edited.png")):
        p = make_photo(library.root / rel, seed=10 + i, taken=None, size=(64, 48))
        os.utime(p, (t_old, t_old))
    library.index()

    shot_id, manual_id, edited_id = library.id("misc/shot.png"), library.id("misc/manual.png"), library.id("misc/edited.png")
    userdata.set_field(library.store, manual_id, "taken_at", "2019-01-02T03:04:05")
    library.index()

    shot_before = library.store.conn.execute("SELECT taken_at, taken_src FROM photos WHERE id=?", (shot_id,)).fetchone()
    assert shot_before["taken_at"].startswith("2021-06-15") and shot_before["taken_src"] == "file"

    # 拷贝到新硬盘：文件时间全部变成当天；edited.png 的内容真的改变
    moved = tmp_path / "new_disk"
    shutil.copytree(library.root, moved)
    make_photo(moved / "misc/edited.png", seed=999, taken=None, size=(64, 48))
    for p in moved.rglob("*.png"):
        os.utime(p, (t_new, t_new))
    shutil.rmtree(library.root)

    assert client.patch(f"/api/v1/folders/{library.folder_id}", json={"path": str(moved)}).status_code == 200
    library.index()  # 完整走完 扫描(清空 content_id) → 识别 → 读信息 → clock

    c = library.store.conn
    shot_after = c.execute("SELECT taken_at, taken_src FROM photos WHERE id=?", (shot_id,)).fetchone()
    assert tuple(shot_after) == tuple(shot_before)
    manual_after = c.execute("SELECT p.taken_at, p.taken_src, m.auto_at FROM photos p JOIN meta m ON m.photo_id=p.id WHERE p.id=?", (manual_id,)).fetchone()
    assert (manual_after["taken_at"], manual_after["taken_src"]) == ("2019-01-02T03:04:05", "manual")
    assert manual_after["auto_at"].startswith("2021-06-15")
    edited_after = c.execute("SELECT taken_at, taken_src FROM photos WHERE id=?", (edited_id,)).fetchone()
    assert edited_after["taken_at"].startswith("2026-12-25") and edited_after["taken_src"] == "file"


def test_null_byte_paths_return_400_not_500(library, client):
    fid = library.folder_id
    for fn in (
        lambda: client.post("/api/v1/folders", json={"path": "/tmp/a\x00b"}),
        lambda: client.patch(f"/api/v1/folders/{fid}", json={"path": "/tmp/a\x00b"}),
        lambda: client.patch(f"/api/v1/folders/{fid}", json={"exclude": ["a\x00b"]}),
        lambda: client.post(f"/api/v1/folders/{fid}/check", json={"path": "/tmp/a\x00b"}),
        lambda: client.post(f"/api/v1/folders/{fid}/exclude", json={"path": "/tmp/a\x00b"}),
        lambda: client.get("/api/v1/folders/browse", params={"path": "/tmp/a\x00b"}),
    ):
        r = fn()
        assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_request"


def test_browse_parent_starts_at_nearest_existing_ancestor(client, tmp_path):
    base = tmp_path / "base"
    existing = base / "sub"
    existing.mkdir(parents=True)
    r = client.get("/api/v1/folders/browse", params={"path": str(existing / "gone1" / "gone2"), "parent": "true"})
    assert r.status_code == 200 and r.json()["path"] == str(existing.resolve())
    r2 = client.get("/api/v1/folders/browse", params={"path": str(existing), "parent": "true"})
    assert r2.status_code == 200 and r2.json()["path"] == str(base.resolve())
