"""RawLab 编辑参数存储、冲突快照、增量同步、指纹查找、备份与升级测试。"""
import shutil
import sqlite3

import pytest

from pinejay import content, edits, folders, userdata
from pinejay.store import Store, USER_VERSION

from .conftest import client_for, make_photo


@pytest.fixture
def env(library):
    for i, name in enumerate(("a/one.jpg", "a/two.jpg", "b/three.jpg")):
        make_photo(library.root / name, seed=10 + i, taken=f"2024-05-0{i + 1}T10:00:00",
                   gps=(35.01, 135.77) if i == 0 else None)
    library.index()
    with client_for(library.store) as client:
        library.client = client
        yield library


def file_id(lib, rel_path: str) -> int:
    row = lib.store.conn.execute("SELECT id FROM files WHERE rel_path=?", (rel_path,)).fetchone()
    assert row, f"没有文件 {rel_path}"
    return row[0]


def test_read_write_conflict_and_snapshots(env):
    c = env.client
    fid = file_id(env, "a/one.jpg")
    # 从未修过：返回 version=0，cleared=False
    empty = c.get(f"/api/v1/files/{fid}/edit").json()
    assert empty["version"] == 0 and empty["cleared"] is False and empty["state"] is None and empty["snapshots"] == 0

    # 机器 A 首次写入 v0 -> v1
    r1 = c.put(f"/api/v1/files/{fid}/edit", json={
        "expected_version": 0,
        "state": {"exposure": 0.5, "look": "chrome"},
        "unknown_slices": {"v9": {"a": 1}},
        "summary": {"look": "Classic Chrome", "monochrome": False, "hdr": True, "local_adjustments": True, "crop_aspect": "3:2"},
    })
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["version"] == 1 and d1["seq"] == 1 and d1["cleared"] is False and d1["summary"]["look"] == "Classic Chrome"

    # 机器 B 用过期版本号 0 写入：409 拒绝并返回当前版本 v1，不改动原数据
    r_conflict = c.put(f"/api/v1/files/{fid}/edit", json={
        "expected_version": 0,
        "state": {"exposure": -0.3},
    })
    assert r_conflict.status_code == 409
    err = r_conflict.json()["error"]
    assert err["code"] == "conflict"
    assert err["details"]["current"]["version"] == 1
    assert err["details"]["current"]["state"] == {"exposure": 0.5, "look": "chrome"}

    # 方式 1：机器 B 接受服务端版本，把本地冲突版本存为快照
    snap_res = c.post(f"/api/v1/files/{fid}/edit/snapshots", json={
        "version": 1,
        "state": {"exposure": -0.3, "note": "local-b"},
        "unknown_slices": {"x": [1, 2]},
        "summary": {"look": "Acros", "monochrome": True},
    })
    assert snap_res.status_code == 201
    snap1_id = snap_res.json()["id"]

    # 方式 2：后续冲突时覆盖服务端版本并同时把被替换的旧版存成快照；超过 3 份时只留最新 3 份
    for step in range(1, 5):
        res = c.put(f"/api/v1/files/{fid}/edit", json={
            "expected_version": step,
            "state": {"exposure": step + 0.1},
            "unknown_slices": {"step": step},
            "save_snapshot": True,
        })
        assert res.status_code == 200 and res.json()["version"] == step + 1

    snaps = c.get(f"/api/v1/files/{fid}/edit/snapshots").json()["snapshots"]
    assert len(snaps) == 3
    # 最早的 snap1 和 version=1 已被裁掉，保留 version 4, 3, 2
    assert [s["version"] for s in snaps] == [4, 3, 2]
    assert c.get(f"/api/v1/files/{fid}/edit/snapshots/{snap1_id}").status_code == 404

    full_snap = c.get(f"/api/v1/files/{fid}/edit/snapshots/{snaps[0]['id']}").json()
    assert full_snap["version"] == 4 and full_snap["state"] == {"exposure": 3.1} and full_snap["unknown_slices"] == {"step": 3}

    # 不能拿别的文件去读这个文件的快照
    other_fid = file_id(env, "a/two.jpg")
    assert c.get(f"/api/v1/files/{other_fid}/edit/snapshots/{snaps[0]['id']}").status_code == 404


def test_clear_tombstone_and_rewrite(env):
    c = env.client
    fid = file_id(env, "a/one.jpg")
    pid = env.id("a/one.jpg")
    c.put(f"/api/v1/files/{fid}/edit", json={"expected_version": 0, "state": {"exposure": 1.0}})

    # 版本号不对不能清除
    assert c.delete(f"/api/v1/files/{fid}/edit?expected_version=0").status_code == 409

    # 正确版本号清除：保留记录、版本号递增、seq 递增
    cleared = c.delete(f"/api/v1/files/{fid}/edit?expected_version=1")
    assert cleared.status_code == 200
    body = cleared.json()
    assert body["version"] == 2 and body["seq"] == 2 and body["cleared"] is True
    assert body["state"] is None and body["unknown_slices"] is None and body["summary"] is None

    # 照片不再算“我修过的”
    assert c.get(f"/api/v1/photos/{pid}").json()["edited"] is False
    assert c.get(f"/api/v1/photos/{pid}").json()["edits"] == []
    assert c.get("/api/v1/photos?edited=true").json()["total"] == 0

    # 用清除前的旧版本号重写会 409 并返回已清除的 v2
    stale = c.put(f"/api/v1/files/{fid}/edit", json={"expected_version": 1, "state": {"exposure": 2.0}})
    assert stale.status_code == 409 and stale.json()["error"]["details"]["current"]["cleared"] is True

    # 用 v2 重新写入成功 -> v3
    rewritten = c.put(f"/api/v1/files/{fid}/edit", json={
        "expected_version": 2,
        "state": {"exposure": 2.0},
        "summary": {"look": "Velvia"},
    })
    assert rewritten.status_code == 200
    assert rewritten.json()["version"] == 3 and rewritten.json()["cleared"] is False
    assert c.get(f"/api/v1/photos/{pid}").json()["edited"] is True

    # 也支持 DELETE 带 JSON 请求体清除
    cleared2 = c.request("DELETE", f"/api/v1/files/{fid}/edit", json={"expected_version": 3})
    assert cleared2.status_code == 200 and cleared2.json()["version"] == 4 and cleared2.json()["cleared"] is True


def test_changes_pagination_with_concurrent_mutations(env):
    c = env.client
    for i in range(4, 7):
        make_photo(env.root / f"c/p{i}.jpg", seed=50 + i, taken=f"2024-06-0{i}T10:00:00")
    env.index()
    fids = [file_id(env, p) for p in ("a/one.jpg", "a/two.jpg", "b/three.jpg", "c/p4.jpg", "c/p5.jpg")]
    f6 = file_id(env, "c/p6.jpg")

    for i, fid in enumerate(fids):
        r = c.put(f"/api/v1/files/{fid}/edit", json={"expected_version": 0, "state": {"n": i}})
        assert r.status_code == 200

    # 拉第 1 页（每页 2 条）：拿到 seq 1, 2
    p1 = c.get("/api/v1/edits/changes?after=0&limit=2").json()
    assert [x["seq"] for x in p1["changes"]] == [1, 2]
    assert p1["next_after"] == 2 and p1["has_more"] is True and p1["latest_seq"] == 5

    # 翻页期间并发发生新变化：改已拉过的 #1、清除 #2、改尚未拉到的 #4、新增 #6
    c.put(f"/api/v1/files/{fids[0]}/edit", json={"expected_version": 1, "state": {"n": 100}})   # seq 6
    c.delete(f"/api/v1/files/{fids[1]}/edit?expected_version=1")                                # seq 7
    c.put(f"/api/v1/files/{fids[3]}/edit", json={"expected_version": 1, "state": {"n": 400}})   # seq 8
    c.put(f"/api/v1/files/{f6}/edit", json={"expected_version": 0, "state": {"n": 600}})        # seq 9

    # 继续翻完所有页
    seen_seqs = [x["seq"] for x in p1["changes"]]
    latest_by_file = {x["file_id"]: x for x in p1["changes"]}
    after = p1["next_after"]
    while True:
        page = c.get(f"/api/v1/edits/changes?after={after}&limit=2").json()
        for item in page["changes"]:
            seen_seqs.append(item["seq"])
            latest_by_file[item["file_id"]] = item
        after = page["next_after"]
        if not page["has_more"]:
            assert after == page["latest_seq"] == 9
            break

    # 序号严格递增，未拉到的 #4 不会重复拿到旧值，6 个文件最终全部同步到最新状态
    assert seen_seqs == sorted(set(seen_seqs))
    assert seen_seqs == [1, 2, 3, 5, 6, 7, 8, 9]
    assert latest_by_file[fids[0]]["state"] == {"n": 100}
    assert latest_by_file[fids[1]]["cleared"] is True
    assert latest_by_file[fids[2]]["state"] == {"n": 2}
    assert latest_by_file[fids[3]]["state"] == {"n": 400}
    assert latest_by_file[fids[4]]["state"] == {"n": 4}
    assert latest_by_file[f6]["state"] == {"n": 600}


def test_raw_jpeg_and_enhanced_dng_independent_edits(env):
    c = env.client
    make_photo(env.root / "pair/DSC0001.jpg", seed=80, taken="2024-07-01T10:00:00")
    (env.root / "pair/DSC0001.arw").write_bytes(b"RAW-DATA" * 100)
    (env.root / "pair/DSC0001-已增强-降噪.dng").write_bytes(b"ENHANCED-DNG" * 100)
    env.index()

    pid = env.id("pair/DSC0001.jpg")
    detail = c.get(f"/api/v1/photos/{pid}").json()
    by_name = {f["name"]: f for f in detail["files"]}
    assert set(by_name) == {"DSC0001.arw", "DSC0001.jpg", "DSC0001-已增强-降噪.dng"}
    assert by_name["DSC0001-已增强-降噪.dng"]["role"] == "derivative"

    for name, val in (("DSC0001.arw", "raw-v1"), ("DSC0001.jpg", "jpg-v1"), ("DSC0001-已增强-降噪.dng", "dng-v1")):
        r = c.put(f"/api/v1/files/{by_name[name]['id']}/edit", json={
            "expected_version": 0, "state": {"which": val}, "summary": {"look": val},
        })
        assert r.status_code == 200

    # 三个文件的编辑完全独立
    for name, val in (("DSC0001.arw", "raw-v1"), ("DSC0001.jpg", "jpg-v1"), ("DSC0001-已增强-降噪.dng", "dng-v1")):
        assert c.get(f"/api/v1/files/{by_name[name]['id']}/edit").json()["state"] == {"which": val}
    assert len(c.get(f"/api/v1/photos/{pid}").json()["edits"]) == 3

    # 清除 RAW 不影响 JPEG 和增强 DNG
    c.delete(f"/api/v1/files/{by_name['DSC0001.arw']['id']}/edit?expected_version=1")
    d_after = c.get(f"/api/v1/photos/{pid}").json()
    assert d_after["edited"] is True and {e["file_name"] for e in d_after["edits"]} == {"DSC0001.jpg", "DSC0001-已增强-降噪.dng"}

    # 全清掉后照片不再显示为已修
    c.delete(f"/api/v1/files/{by_name['DSC0001.jpg']['id']}/edit?expected_version=1")
    c.delete(f"/api/v1/files/{by_name['DSC0001-已增强-降噪.dng']['id']}/edit?expected_version=1")
    assert c.get(f"/api/v1/photos/{pid}").json()["edited"] is False


def test_two_marks_pointing_to_same_photo(env):
    c = env.client
    # 两份完全一样的照片，各自有独立的 mark 和编辑
    shutil.copy2(env.root / "a/one.jpg", env.root / "b/copy.jpg")
    env.index()
    f_one = file_id(env, "a/one.jpg")
    f_copy = file_id(env, "b/copy.jpg")

    c.put(f"/api/v1/files/{f_one}/edit", json={"expected_version": 0, "state": {"from": "one-v1"}})
    c.put(f"/api/v1/files/{f_copy}/edit", json={"expected_version": 0, "state": {"from": "copy-v1"}})
    c.put(f"/api/v1/files/{f_copy}/edit", json={"expected_version": 1, "state": {"from": "copy-v2"}, "summary": {"look": "CopyV2"}})

    # 删掉 b/copy.jpg 后重连：两份 mark 现在都指到 a/one.jpg
    (env.root / "b/copy.jpg").unlink()
    env.index()
    pid = env.id("a/one.jpg")
    links = env.store.conn.execute("SELECT mark_id FROM u.links WHERE photo_id=?", (pid,)).fetchall()
    assert len(links) == 2

    # 读的时候取版本最新的（copy-v2, version=2）
    got = c.get(f"/api/v1/files/{file_id(env, 'a/one.jpg')}/edit").json()
    assert got["version"] == 2 and got["state"] == {"from": "copy-v2"}

    # 清除时两份标记一起清除
    cleared = c.delete(f"/api/v1/files/{file_id(env, 'a/one.jpg')}/edit?expected_version=2").json()
    assert cleared["cleared"] is True and cleared["version"] == 3
    rows = env.store.conn.execute("SELECT cleared, version FROM u.edits").fetchall()
    assert len(rows) == 2 and all(r["cleared"] == 1 and r["version"] == 3 for r in rows)
    assert c.get(f"/api/v1/photos/{pid}").json()["edited"] is False
    assert c.get("/api/v1/photos?edited=true").json()["total"] == 0


def test_survives_rebuild_move_rename_and_detects_content_change(env, tmp_path):
    c = env.client
    fid = file_id(env, "a/one.jpg")
    raw_state = {
        "exposure": 0.75,
        "unknown_future_node": {"curve": [0, 0.25, 1], "flag": True, "empty": None, "label": "未知参数"},
    }
    raw_unknown = {"ai_denoise_v9": {"strength": 0.42, "nested": ["a", "b"]}, "extra_int": 99}
    c.put(f"/api/v1/files/{fid}/edit", json={
        "expected_version": 0, "state": raw_state, "unknown_slices": raw_unknown,
        "summary": {"look": "Provia", "monochrome": False},
    })
    c.put(f"/api/v1/files/{fid}/edit", json={
        "expected_version": 1, "state": raw_state, "unknown_slices": raw_unknown,
        "summary": {"look": "Provia", "monochrome": False}, "save_snapshot": True,
    })

    # 换文件夹 + 改名 + 彻底重建 library.db
    other = tmp_path / "disk2"
    other.mkdir()
    folders.add(env.store, str(other))
    shutil.move(env.root / "a/one.jpg", other / "moved_renamed.jpg")
    env.rebuild()
    env.index()
    # TestClient 持有旧 store 引用，换重建后的 store 建新 client
    with client_for(env.store) as c2:
        new_fid = file_id(env, "moved_renamed.jpg")
        got = c2.get(f"/api/v1/files/{new_fid}/edit").json()
        assert got["version"] == 2 and got["cleared"] is False and got["content_changed"] is False
        assert got["state"] == raw_state and got["unknown_slices"] == raw_unknown
        assert got["snapshots"] == 1
        snaps = c2.get(f"/api/v1/files/{new_fid}/edit/snapshots").json()["snapshots"]
        assert c2.get(f"/api/v1/files/{new_fid}/edit/snapshots/{snaps[0]['id']}").json()["unknown_slices"] == raw_unknown

        # 文件原地被别的软件改写（EXIF 变化）：编辑仍能靠文件名对上，同时标记 content_changed=True 提醒 RawLab
        make_photo(other / "moved_renamed.jpg", seed=10, taken="2020-01-01T00:00:00", note="exif changed")
        env.index()
        changed = c2.get(f"/api/v1/files/{file_id(env, 'moved_renamed.jpg')}/edit").json()
        assert changed["version"] == 2 and changed["content_changed"] is True
        assert changed["fingerprint"] != changed["file_fingerprint"]


def test_initial_import_never_overwrites_existing_or_cleared(env):
    c = env.client
    f1, f2, f3 = file_id(env, "a/one.jpg"), file_id(env, "a/two.jpg"), file_id(env, "b/three.jpg")
    # f1 已有编辑；f2 曾清除过（留下 tombstone）；f3 从未修过
    c.put(f"/api/v1/files/{f1}/edit", json={"expected_version": 0, "state": {"keep": "server"}})
    c.delete(f"/api/v1/files/{f2}/edit?expected_version=0")

    res = c.post("/api/v1/edits/import", json={"items": [
        {"file_id": f1, "state": {"from": "import-1"}},
        {"file_id": f2, "state": {"from": "import-2"}},
        {"file_id": f3, "state": {"from": "import-3", "extra": [1, True]}, "unknown_slices": {"k": "v"},
         "summary": {"look": "Acros", "monochrome": True}},
        {"file_id": f3, "state": {"from": "dup-in-same-batch"}},
        {"file_id": 999999, "state": {"from": "missing"}},
    ]})
    assert res.status_code == 200
    body = res.json()
    assert [x["file_id"] for x in body["imported"]] == [f3]
    skipped = {(x["file_id"], x["reason"]): x for x in body["skipped"]}
    assert skipped[(f1, "exists")]["cleared"] is False
    assert skipped[(f2, "exists")]["cleared"] is True
    assert skipped[(f3, "exists")]["version"] == 1
    assert (999999, "not_found") in skipped

    assert c.get(f"/api/v1/files/{f1}/edit").json()["state"] == {"keep": "server"}
    assert c.get(f"/api/v1/files/{f2}/edit").json()["cleared"] is True
    got3 = c.get(f"/api/v1/files/{f3}/edit").json()
    assert got3["state"] == {"from": "import-3", "extra": [1, True]} and got3["unknown_slices"] == {"k": "v"}


def test_lookup_by_fingerprints_resolves_copies_to_main_photo(env):
    c = env.client
    # 加一份完全一样的副本，copies.refresh 会把它折叠到主照片
    (env.root / "z").mkdir()
    shutil.copy2(env.root / "a/one.jpg", env.root / "z/dup_one.jpg")
    env.index()
    main_pid = env.id("a/one.jpg")
    dup_pid = env.id("z/dup_one.jpg")
    assert env.store.conn.execute("SELECT copy_of FROM photos WHERE id=?", (dup_pid,)).fetchone()[0] == main_pid

    fp1 = content.fingerprint(env.root / "a/one.jpg")
    fp2 = content.fingerprint(env.root / "a/two.jpg")
    res = c.post("/api/v1/files/lookup", json={"fingerprints": [fp1, fp2, "0000deadbeef"]})
    assert res.status_code == 200
    matches = res.json()["matches"]
    assert matches["0000deadbeef"] == []
    # 副本被合并到主照片，只返回主照片这一份
    assert len(matches[fp1]) == 1 and matches[fp1][0]["photo_id"] == main_pid and matches[fp1][0]["file_id"] == file_id(env, "a/one.jpg")
    assert len(matches[fp2]) == 1 and matches[fp2][0]["photo_id"] == env.id("a/two.jpg")


def test_edited_filter_auto_album_and_summary_search(env):
    c = env.client
    f1 = file_id(env, "a/one.jpg")
    p1 = env.id("a/one.jpg")
    c.put(f"/api/v1/files/{f1}/edit", json={
        "expected_version": 0,
        "state": {"bw": True},
        "summary": {"look": "Acros 胶片", "monochrome": True, "hdr": False, "local_adjustments": True, "crop_aspect": "16:9"},
    })

    assert [p["id"] for p in c.get("/api/v1/photos?edited=true").json()["photos"]] == [p1]
    assert len(c.get("/api/v1/photos?edited=false").json()["photos"]) == 2
    assert c.get("/api/v1/photos/timeline?edited=true").json()["total"] == 1
    assert c.get("/api/v1/photos/map?edited=true").json()["total"] == 1

    # 摘要可被关键词搜索（如“京都 黑白”或外观名）
    assert [p["id"] for p in c.get("/api/v1/photos", params={"q": "京都 黑白"}).json()["photos"]] == [p1]
    assert [p["id"] for p in c.get("/api/v1/photos", params={"q": "Acros"}).json()["photos"]] == [p1]

    # 自动相册支持 edited 条件
    alb = c.post("/api/v1/albums", json={"title": "我修过的黑白", "filters": {"edited": True, "q": "黑白"}})
    assert alb.status_code == 201 and alb.json()["photos"] == 1
    aid = alb.json()["id"]
    assert [p["id"] for p in c.get(f"/api/v1/photos?album_id={aid}").json()["photos"]] == [p1]

    # 清除后自动相册和搜索立即更新
    c.delete(f"/api/v1/files/{f1}/edit?expected_version=1")
    assert c.get(f"/api/v1/albums/{aid}").json()["photos"] == 0
    assert c.get("/api/v1/photos", params={"q": "Acros"}).json()["total"] == 0


def test_library_uuid_persistence_backup_restore_and_v4_upgrade(env, tmp_path):
    c = env.client
    lib_id = c.get("/api/v1/library").json()["library_id"]
    assert isinstance(lib_id, str) and len(lib_id) >= 16

    fid = file_id(env, "a/one.jpg")
    c.put(f"/api/v1/files/{fid}/edit", json={"expected_version": 0, "state": {"exp": 0.4}, "summary": {"look": "Astia"}})
    snap_backup = userdata.backup(env.store.cfg)

    # 重建 library.db：长期图库编号不变
    env.rebuild()
    env.index()
    assert env.store.library_uuid() == lib_id

    # 清掉编辑再从备份恢复：图库编号和编辑都回来了
    edits.clear(env.store, file_id(env, "a/one.jpg"), 1)
    assert edits.get(env.store.conn, file_id(env, "a/one.jpg"))["cleared"] is True
    env.store.close()
    userdata.restore(env.store.cfg, snap_backup)
    env.store = Store(env.store.cfg)
    env.index()
    assert env.store.library_uuid() == lib_id
    restored = edits.get(env.store.conn, file_id(env, "a/one.jpg"))
    assert restored["cleared"] is False and restored["state"] == {"exp": 0.4}

    # 模拟从旧版（v4）user.db 升级和恢复旧版备份
    old_db = tmp_path / "user-v4-backup.db"
    shutil.copy2(snap_backup, old_db)
    conn = sqlite3.connect(old_db)
    conn.execute("DROP TABLE edit_snapshots")
    conn.execute("DROP TABLE edits")
    conn.execute("DELETE FROM kv WHERE key IN ('library_uuid', 'edit_seq')")
    conn.execute("PRAGMA user_version=4")
    conn.commit()
    conn.close()

    env.store.close()
    userdata.restore(env.store.cfg, old_db)
    env.store = Store(env.store.cfg)
    assert env.store.conn.execute("PRAGMA u.user_version").fetchone()[0] == USER_VERSION
    # 恢复不含 library_uuid 的旧版备份时，沿用了当前图库的长期编号
    assert env.store.library_uuid() == lib_id
    env.index()
    # 升级后的库可正常写入编辑
    r, _ = edits.put(env.store, file_id(env, "a/one.jpg"), 0, {"upgraded": True})
    assert r["version"] == 1 and r["state"] == {"upgraded": True}


def test_two_marks_where_newer_is_cleared_hides_stale_active_mark(env):
    c = env.client
    shutil.copy2(env.root / "a/one.jpg", env.root / "b/copy2.jpg")
    env.index()
    f_one = file_id(env, "a/one.jpg")
    f_copy = file_id(env, "b/copy2.jpg")
    c.put(f"/api/v1/files/{f_one}/edit", json={"expected_version": 0, "state": {"from": "old-active"}})
    c.put(f"/api/v1/files/{f_copy}/edit", json={"expected_version": 0, "state": {"from": "newer"}})
    c.delete(f"/api/v1/files/{f_copy}/edit?expected_version=1")  # v2 cleared

    (env.root / "b/copy2.jpg").unlink()
    env.index()
    pid = env.id("a/one.jpg")
    got = c.get(f"/api/v1/files/{file_id(env, 'a/one.jpg')}/edit").json()
    assert got["version"] == 2 and got["cleared"] is True
    assert c.get(f"/api/v1/photos/{pid}").json()["edited"] is False
    assert c.get(f"/api/v1/photos/{pid}").json()["edits"] == []
    assert c.get("/api/v1/photos?edited=true").json()["total"] == 0


def test_validation_errors(env):
    c = env.client
    fid = file_id(env, "a/one.jpg")
    assert c.get("/api/v1/files/999999/edit").status_code == 404
    assert c.put(f"/api/v1/files/{fid}/edit", json={"expected_version": -1, "state": {}}).status_code == 400
    assert c.put(f"/api/v1/files/{fid}/edit", json={"expected_version": 0, "state": [1, 2]}).status_code == 400
    assert c.put(f"/api/v1/files/{fid}/edit", json={"expected_version": 0, "state": {}, "summary": {"bogus": 1}}).status_code == 400
    assert c.get("/api/v1/edits/changes?after=-1").status_code == 400
    assert c.get("/api/v1/edits/changes?limit=0").status_code == 400
    assert c.post("/api/v1/files/lookup", json={"fingerprints": []}).status_code == 400
    assert c.post("/api/v1/edits/import", json={"items": []}).status_code == 400
    assert c.put(f"/api/v1/files/{fid}/edit", json={"expected_version": 0, "expected_epoch": "", "state": {}}).status_code == 400


def test_epoch_rotates_on_restore_and_user_db_recreate(env):
    c = env.client
    f1, f2 = file_id(env, "a/one.jpg"), file_id(env, "a/two.jpg")
    # 改几次 -> 备份
    r1 = c.put(f"/api/v1/files/{f1}/edit", json={"expected_version": 0, "state": {"step": 1}}).json()
    e1 = r1["epoch"]
    r2 = c.put(f"/api/v1/files/{f1}/edit", json={"expected_version": 1, "expected_epoch": e1, "state": {"step": 2}}).json()
    assert r2["version"] == 2 and r2["seq"] == 2 and r2["epoch"] == e1
    bak = userdata.backup(env.store.cfg)

    # 备份后再改 3 次：客户端同步游标推进到 after=5、epoch=e1
    c.put(f"/api/v1/files/{f1}/edit", json={"expected_version": 2, "expected_epoch": e1, "state": {"step": 3}})
    c.put(f"/api/v1/files/{f1}/edit", json={"expected_version": 3, "expected_epoch": e1, "state": {"step": 4}})
    c.put(f"/api/v1/files/{f2}/edit", json={"expected_version": 0, "expected_epoch": e1, "state": {"step": 5}})
    before_restore = c.get("/api/v1/edits/changes?after=0&limit=100").json()
    client_after, client_epoch = before_restore["next_after"], before_restore["epoch"]
    assert client_after == 5 and client_epoch == e1

    # 恢复旧备份：edit_seq 和 version 退回到 2，但 epoch 换成了新的
    env.store.close()
    userdata.restore(env.store.cfg, bak)
    env.store = Store(env.store.cfg)
    env.index()
    with client_for(env.store) as c2:
        f1_new = file_id(env, "a/one.jpg")
        # 恢复后服务端发生一次新修改：seq=3, version=3（仍小于客户端手里的 after=5）
        post = c2.put(f"/api/v1/files/{f1_new}/edit", json={"expected_version": 2, "state": {"step": "after-restore"}}).json()
        e2 = post["epoch"]
        assert e2 != e1 and post["seq"] == 3 and post["version"] == 3

        # 带旧游标 after=5 问服务端：changes 为空，但返回的新 epoch 提醒客户端重拉
        poll = c2.get(f"/api/v1/edits/changes?after={client_after}").json()
        assert poll["changes"] == [] and poll["epoch"] == e2 and poll["epoch"] != client_epoch
        resync = c2.get("/api/v1/edits/changes?after=0").json()
        assert resync["epoch"] == e2
        assert [x["state"] for x in resync["changes"]] == [{"step": "after-restore"}]

        # 客户端哪怕版本号碰巧对得上（expected_version=3），带旧 epoch 写或清除都会 409 并说明原因
        bad_put = c2.put(f"/api/v1/files/{f1_new}/edit", json={
            "expected_version": 3, "expected_epoch": client_epoch, "state": {"step": "stale-client"},
        })
        assert bad_put.status_code == 409
        d = bad_put.json()["error"]["details"]
        assert d["reason"] == "epoch_changed" and d["epoch"] == e2 and d["current"]["state"] == {"step": "after-restore"}

        bad_del = c2.delete(f"/api/v1/files/{f1_new}/edit?expected_version=3&expected_epoch={client_epoch}")
        assert bad_del.status_code == 409 and bad_del.json()["error"]["details"]["reason"] == "epoch_changed"

    # 整个 user.db 丢失重建后，也会产生全新的 epoch
    env.store.close()
    for suffix in ("", "-wal", "-shm"):
        env.store.cfg.user_db.with_name(env.store.cfg.user_db.name + suffix).unlink(missing_ok=True)
    env.store = Store(env.store.cfg)
    assert env.store.edits_epoch() not in (e1, e2)


def test_edited_sql_matches_python_file_grouping(env):
    """验证 search.EDITED 的 SQL 判定与 edits.for_photo 在各种多文件/多标记/改名/清除组合下完全一致。"""
    c = env.client
    # 1. 多文件照片 A：RAW 清除、JPEG 留着 -> edited=True
    make_photo(env.root / "m1/mix.jpg", seed=101, taken="2024-08-01T10:00:00")
    (env.root / "m1/mix.arw").write_bytes(b"RAW-M1" * 100)
    # 2. 多文件照片 B：RAW 和 JPEG 全部清除 -> edited=False
    make_photo(env.root / "m2/clean.jpg", seed=102, taken="2024-08-02T10:00:00")
    (env.root / "m2/clean.arw").write_bytes(b"RAW-M2" * 100)
    # 3. 两份标记（旧的未清 v1 + 新的已清 v2）-> edited=False
    (env.root / "m3").mkdir()
    shutil.copy2(env.root / "a/one.jpg", env.root / "m3/dup_cleared.jpg")
    # 4. 两份标记（旧的已清 v1 + 新的未清 v2）-> edited=True
    (env.root / "m4").mkdir()
    shutil.copy2(env.root / "a/two.jpg", env.root / "m4/dup_active.jpg")
    env.index()

    # m1: RAW 清、JPEG 留
    c.put(f"/api/v1/files/{file_id(env, 'm1/mix.arw')}/edit", json={"expected_version": 0, "state": {"a": 1}})
    c.delete(f"/api/v1/files/{file_id(env, 'm1/mix.arw')}/edit?expected_version=1")
    c.put(f"/api/v1/files/{file_id(env, 'm1/mix.jpg')}/edit", json={"expected_version": 0, "state": {"b": 2}})

    # m2: 全清
    c.put(f"/api/v1/files/{file_id(env, 'm2/clean.arw')}/edit", json={"expected_version": 0, "state": {"a": 1}})
    c.delete(f"/api/v1/files/{file_id(env, 'm2/clean.arw')}/edit?expected_version=1")
    c.put(f"/api/v1/files/{file_id(env, 'm2/clean.jpg')}/edit", json={"expected_version": 0, "state": {"b": 2}})
    c.delete(f"/api/v1/files/{file_id(env, 'm2/clean.jpg')}/edit?expected_version=1")

    # a/one.jpg + m3/dup_cleared.jpg: a/one 留 v1，m3 写后清 v2，然后删 m3 让两份标记合到 a/one
    c.put(f"/api/v1/files/{file_id(env, 'a/one.jpg')}/edit", json={"expected_version": 0, "state": {"old": 1}})
    c.put(f"/api/v1/files/{file_id(env, 'm3/dup_cleared.jpg')}/edit", json={"expected_version": 0, "state": {"new": 1}})
    c.delete(f"/api/v1/files/{file_id(env, 'm3/dup_cleared.jpg')}/edit?expected_version=1")
    (env.root / "m3/dup_cleared.jpg").unlink()

    # a/two.jpg + m4/dup_active.jpg: a/two 清成 v1，m4 写到 v2，然后删 m4 让两份标记合到 a/two
    c.delete(f"/api/v1/files/{file_id(env, 'a/two.jpg')}/edit?expected_version=0")
    c.put(f"/api/v1/files/{file_id(env, 'm4/dup_active.jpg')}/edit", json={"expected_version": 0, "state": {"v": 1}})
    c.put(f"/api/v1/files/{file_id(env, 'm4/dup_active.jpg')}/edit", json={"expected_version": 1, "state": {"v": 2}})
    (env.root / "m4/dup_active.jpg").unlink()

    # b/three.jpg 保持未动
    env.index()

    all_photos = c.get("/api/v1/photos?include_copies=true&limit=100").json()["photos"]
    edited_true = {p["id"] for p in c.get("/api/v1/photos?include_copies=true&edited=true&limit=100").json()["photos"]}
    edited_false = {p["id"] for p in c.get("/api/v1/photos?include_copies=true&edited=false&limit=100").json()["photos"]}

    expected_by_path = {
        "m1/mix.jpg": True,
        "m2/clean.jpg": False,
        "a/one.jpg": False,
        "a/two.jpg": True,
        "b/three.jpg": False,
    }
    assert len(all_photos) == len(expected_by_path)
    for item in all_photos:
        pid = item["id"]
        py_edited = bool(edits.for_photo(env.store.conn, pid))
        detail_edited = c.get(f"/api/v1/photos/{pid}").json()["edited"]
        assert py_edited == item["edited"] == detail_edited == (pid in edited_true) == (pid not in edited_false)
    for rel, want in expected_by_path.items():
        pid = env.id(rel)
        assert (pid in edited_true) is want, f"{rel} 预期 edited={want}"
