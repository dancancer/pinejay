"""按层级列文件夹与 GET /photos 子目录筛选测试。"""
import os
import sys

from pinejay import folders

from .conftest import make_photo


def test_folder_children_hierarchy_covers_and_windows_paths(library, client):
    # 构造多层目录：根目录直放、中间空层 2024（无直接照片）、多层嵌套 2024/旅行/京都、易撞前缀的 2024-01 与 20240
    make_photo(library.root / "root.jpg", seed=1, taken="2024-01-01T10:00:00")
    make_photo(library.root / "2024/旅行/a.jpg", seed=2, taken="2024-05-01T10:00:00")
    make_photo(library.root / "2024/旅行/京都/b.jpg", seed=3, taken="2024-05-02T10:00:00")
    make_photo(library.root / "2024/旅行/京都/c.jpg", seed=4, taken="2024-05-03T10:00:00")
    make_photo(library.root / "2024-01/d.jpg", seed=5, taken="2024-01-10T10:00:00")
    make_photo(library.root / "20240/e.jpg", seed=6, taken="2024-02-10T10:00:00")
    library.index()

    fid = library.folder_id
    # 根目录：1 张直放 + 3 个顶层子目录（2024、2024-01、20240）
    root = client.get(f"/api/v1/folders/{fid}/children").json()
    assert root["folder_id"] == fid and root["dir"] == "" and root["status"] == "online"
    assert root["direct_photos"] == 1 and root["photos"] == 6
    by_name = {c["name"]: c for c in root["children"]}
    assert list(by_name) == ["2024", "2024-01", "20240"]
    assert by_name["2024"]["dir"] == "2024" and by_name["2024"]["photos"] == 3 and by_name["2024"]["direct_photos"] == 0
    assert by_name["2024"]["has_children"] is True
    assert by_name["2024"]["cover_photo_id"] in {library.id("2024/旅行/a.jpg"), library.id("2024/旅行/京都/b.jpg"), library.id("2024/旅行/京都/c.jpg")}
    assert by_name["2024"]["cover_thumb_url"].startswith(f"/api/v1/photos/{by_name['2024']['cover_photo_id']}/small?")
    assert by_name["2024-01"]["photos"] == 1 and by_name["2024-01"]["has_children"] is False

    # 中间层 2024：不会把 2024-01 和 20240 混进来
    y2024 = client.get(f"/api/v1/folders/{fid}/children", params={"dir": "2024"}).json()
    assert y2024["dir"] == "2024" and y2024["photos"] == 3 and y2024["direct_photos"] == 0
    assert [c["name"] for c in y2024["children"]] == ["旅行"]
    assert y2024["children"][0]["dir"] == "2024/旅行" and y2024["children"][0]["direct_photos"] == 1 and y2024["children"][0]["has_children"] is True

    # Windows 反斜杠和前后斜杠都能正确归整
    win = client.get(f"/api/v1/folders/{fid}/children", params={"dir": r"\2024\旅行\\"}).json()
    assert win["dir"] == "2024/旅行" and win["direct_photos"] == 1 and win["photos"] == 3
    assert [c["dir"] for c in win["children"]] == ["2024/旅行/京都"]
    assert win["children"][0]["photos"] == 2 and win["children"][0]["has_children"] is False

    # 叶子层：无子文件夹
    leaf = client.get(f"/api/v1/folders/{fid}/children", params={"dir": "2024/旅行/京都"}).json()
    assert leaf["photos"] == 2 and leaf["direct_photos"] == 2 and leaf["children"] == []

    # 非法路径和不存在的文件夹
    assert client.get(f"/api/v1/folders/{fid}/children", params={"dir": "../etc"}).status_code == 400
    assert client.get("/api/v1/folders/9999/children").status_code == 404


def test_folder_children_respects_copies_excludes_and_offline(library, client, tmp_path):
    # 同内容副本（seed 相同，会在主时间线被折叠），按文件夹浏览时应照常计入
    make_photo(library.root / "dup/a.jpg", seed=9, taken="2024-05-01T10:00:00")
    make_photo(library.root / "dup/copy.jpg", seed=9, taken="2024-05-01T10:00:00")
    # 不收录的子目录
    make_photo(library.root / "skip/hidden.jpg", seed=10, taken="2024-05-02T10:00:00")
    make_photo(library.root / "keep/ok.jpg", seed=11, taken="2024-05-03T10:00:00")
    library.index()
    fid = library.folder_id

    # 主时间线隐藏重复照片，但文件夹层级和按文件夹筛选照常全部计入
    assert client.get("/api/v1/photos").json()["total"] == 3
    root = client.get(f"/api/v1/folders/{fid}/children").json()
    counts = {c["name"]: c["photos"] for c in root["children"]}
    assert counts == {"dup": 2, "keep": 1, "skip": 1} and root["photos"] == 4

    # 设为不收录：重扫前（仅改了设置）与重扫后都不再出现 skip
    folders.update(library.store, fid, {"exclude": ["skip\\"]})
    before_scan = client.get(f"/api/v1/folders/{fid}/children").json()
    assert {c["name"]: c["photos"] for c in before_scan["children"]} == {"dup": 2, "keep": 1}
    assert client.get(f"/api/v1/folders/{fid}/children", params={"dir": "skip"}).json()["photos"] == 0
    library.index()
    after_scan = client.get(f"/api/v1/folders/{fid}/children").json()
    assert {c["name"]: c["photos"] for c in after_scan["children"]} == {"dup": 2, "keep": 1}

    # 文件夹断开后仍能正常浏览层级、张数和封面，状态标为 offline
    os.rename(library.root, tmp_path / "away")
    library.index()
    offline = client.get(f"/api/v1/folders/{fid}/children").json()
    assert offline["status"] == "offline" and offline["photos"] == 3
    assert {c["name"]: c["photos"] for c in offline["children"]} == {"dup": 2, "keep": 1}
    assert all(c["cover_thumb_url"] for c in offline["children"])


def test_photos_filter_by_folder_dir_and_include_subfolders(library, client):
    make_photo(library.root / "root.jpg", seed=20, taken="2024-01-01T10:00:00")
    make_photo(library.root / "2024/a.jpg", seed=21, taken="2024-05-01T10:00:00")
    make_photo(library.root / "2024/京都/b.jpg", seed=22, taken="2024-05-02T10:00:00")
    make_photo(library.root / "2024/京都/清水寺/c.jpg", seed=23, taken="2024-05-03T10:00:00")
    make_photo(library.root / "2024-01/d.jpg", seed=24, taken="2024-01-15T10:00:00")
    make_photo(library.root / "20240/e.jpg", seed=25, taken="2024-02-15T10:00:00")
    library.index()

    fid = library.folder_id
    ids = lambda **p: {x["id"] for x in client.get("/api/v1/photos", params=p).json()["photos"]}
    p_root = library.id("root.jpg")
    p_a = library.id("2024/a.jpg")
    p_b = library.id("2024/京都/b.jpg")
    p_c = library.id("2024/京都/清水寺/c.jpg")
    p_d = library.id("2024-01/d.jpg")
    p_e = library.id("20240/e.jpg")

    # 仅 folder_id：默认全部层；include_subfolders=false 只看根目录直接照片
    assert ids(folder_id=fid) == {p_root, p_a, p_b, p_c, p_d, p_e}
    assert ids(folder_id=fid, include_subfolders="true") == {p_root, p_a, p_b, p_c, p_d, p_e}
    assert ids(folder_id=fid, include_subfolders="false") == {p_root}

    # dir="" 表示根目录：默认只看根目录直接照片，include_subfolders=true 看全部
    assert ids(folder_id=fid, dir="") == {p_root}
    assert ids(folder_id=fid, dir="", include_subfolders="false") == {p_root}
    assert ids(folder_id=fid, dir="", include_subfolders="true") == {p_root, p_a, p_b, p_c, p_d, p_e}

    # 指定子目录：默认只看当前层；include_subfolders=true 包含更深层，且不误伤 2024-01 与 20240
    assert ids(folder_id=fid, dir="2024") == {p_a}
    assert ids(folder_id=fid, dir="2024", include_subfolders="false") == {p_a}
    assert ids(folder_id=fid, dir="2024", include_subfolders="true") == {p_a, p_b, p_c}

    # Windows 反斜杠路径同样生效
    assert ids(folder_id=fid, dir=r"2024\京都") == {p_b}
    assert ids(folder_id=fid, dir=r"\2024\京都\\", include_subfolders="true") == {p_b, p_c}

    # 单独传 include_subfolders 或传 .. 报 400
    assert client.get("/api/v1/photos", params={"include_subfolders": "true"}).status_code == 400
    assert client.get("/api/v1/photos", params={"folder_id": fid, "dir": "2024/../20240"}).status_code == 400


def test_folder_dir_with_leading_or_trailing_spaces_matches_photos(library, client):
    """子目录名首尾带空格时，children 返回的 dir 传给 GET /photos 能原样命中。"""
    make_photo(library.root / " Day 1/a.jpg", seed=31, taken="2024-06-01T10:00:00")
    # Windows 路径规范不允许文件夹名末尾带空格（系统会自动剥掉），只测开头带空格；非 Windows 首尾都测
    if sys.platform != "win32":
        make_photo(library.root / "2024/trip /b.jpg", seed=32, taken="2024-06-02T10:00:00")
        make_photo(library.root / "2024/trip /sub/c.jpg", seed=33, taken="2024-06-03T10:00:00")
    library.index()
    fid = library.folder_id

    root = client.get(f"/api/v1/folders/{fid}/children").json()
    day1 = next(c for c in root["children"] if c["name"] == " Day 1")
    assert day1["dir"] == " Day 1" and day1["photos"] == 1
    assert client.get("/api/v1/photos", params={"folder_id": fid, "dir": day1["dir"]}).json()["total"] == 1
    assert client.get("/api/v1/photos/timeline", params={"folder_id": fid, "dir": day1["dir"]}).json()["total"] == 1

    if sys.platform != "win32":
        y2024 = client.get(f"/api/v1/folders/{fid}/children", params={"dir": "2024"}).json()
        trip = next(c for c in y2024["children"] if c["name"] == "trip ")
        assert trip["dir"] == "2024/trip " and trip["photos"] == 2 and trip["direct_photos"] == 1
        assert client.get("/api/v1/photos", params={"folder_id": fid, "dir": trip["dir"]}).json()["total"] == 1
        assert client.get("/api/v1/photos", params={"folder_id": fid, "dir": trip["dir"], "include_subfolders": "true"}).json()["total"] == 2
        assert client.get("/api/v1/photos/timeline", params={"folder_id": fid, "dir": trip["dir"]}).json()["total"] == 1


def test_folder_children_cover_thumb_respects_auto_adjust_and_keep_original(library, client):
    from pinejay import settings

    make_photo(library.root / "adj/a.jpg", seed=41, taken="2024-07-01T10:00:00")
    make_photo(library.root / "kept/b.jpg", seed=42, taken="2024-07-02T10:00:00")
    library.index()
    pa, pb = library.id("adj/a.jpg"), library.id("kept/b.jpg")
    with library.store.tx() as c:
        for pid in (pa, pb):
            cid = c.execute("SELECT content_id FROM photos WHERE id=?", (pid,)).fetchone()[0]
            c.execute("INSERT INTO adjustments(content_id, engine, created_at, changed, width, height, recipe, notes) VALUES(?, 'rawlab', '2024-07-01', 1, 320, 240, '{}', '')", (cid,))
    settings.update(library.store, {"auto_adjust": True})
    client.patch(f"/api/v1/photos/{pb}", json={"keep_original": True})

    children = {c["name"]: c for c in client.get(f"/api/v1/folders/{library.folder_id}/children").json()["children"]}
    assert "view=adjusted" in children["adj"]["cover_thumb_url"]
    assert "view=original" in children["kept"]["cover_thumb_url"]


def test_sort_by_name_orders_case_insensitively_and_pages_past_300(library, client):
    """按文件名排序（sort=name）：同一层内不区分大小写按文件名排，无拍摄时间也能排，翻页跨 300 张不重不漏。"""
    # 故意让拍摄时间与文件名顺序相反，且包含无 EXIF 拍摄时间的照片与大写字母文件名
    make_photo(library.root / "album/c.jpg", seed=51, taken="2020-01-01T10:00:00")
    make_photo(library.root / "album/B.jpg", seed=52, taken=None)
    make_photo(library.root / "album/a.jpg", seed=53, taken="2025-01-01T10:00:00")
    library.index()
    fid = library.folder_id
    r = client.get("/api/v1/photos", params={"folder_id": fid, "dir": "album", "include_subfolders": "false", "sort": "name"}).json()
    assert [p["id"] for p in r["photos"]] == [library.id("album/a.jpg"), library.id("album/B.jpg"), library.id("album/c.jpg")]

    # 插入 350 张照片测试 sort=name 跨 300 张翻页不重不漏
    with library.store.tx() as tx:
        for i in range(350):
            stem = f"img_{i:04d}"
            tx.execute(
                "INSERT INTO photos(folder_id, dir, stem, formats, has_raw, added_at, taken_at, taken_src) "
                "VALUES(?, 'many', ?, 'jpg', 0, '2024-01-01T00:00:00', '2024-01-01T00:00:00', 'file')",
                (fid, stem))
    seen, cursor, pages = [], None, 0
    while True:
        params = {"folder_id": fid, "dir": "many", "include_subfolders": "false", "sort": "name", "limit": 300}
        if cursor:
            params["cursor"] = cursor
        page = client.get("/api/v1/photos", params=params).json()
        pages += 1
        seen += [p["id"] for p in page["photos"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert pages == 2 and len(seen) == 350 and len(set(seen)) == 350
    expected = [r[0] for r in library.store.conn.execute("SELECT id FROM photos WHERE folder_id=? AND dir='many' ORDER BY stem, id", (fid,))]
    assert seen == expected
