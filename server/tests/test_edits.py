"""RawLab 编辑参数存储（按内容指纹主键）、冲突快照、增量同步、指纹查找、备份与升级测试。"""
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


def file_fp(lib, rel_path: str) -> str:
    row = lib.store.conn.execute(
        "SELECT c.fingerprint FROM files f JOIN contents c ON c.id=f.content_id WHERE f.rel_path=?", (rel_path,)).fetchone()
    assert row and row[0], f"没有指纹 {rel_path}"
    return row[0]


def assert_four_surfaces(env, c, expected_edited: dict[str, bool]):
    """校验筛选（?edited=）、详情（/photos/{id}）、列表项和单文件编辑四处口径完全一致。"""
    all_photos = c.get("/api/v1/photos?include_copies=true&limit=100").json()["photos"]
    edited_true = {p["id"] for p in c.get("/api/v1/photos?include_copies=true&edited=true&limit=100").json()["photos"]}
    edited_false = {p["id"] for p in c.get("/api/v1/photos?include_copies=true&edited=false&limit=100").json()["photos"]}
    assert len(all_photos) == len(expected_edited)
    for item in all_photos:
        pid = item["id"]
        detail = c.get(f"/api/v1/photos/{pid}").json()
        live_files = []
        for f in detail["files"]:
            ed = c.get(f"/api/v1/files/{f['id']}/edit").json()
            if ed["version"] > 0 and not ed["cleared"]:
                live_files.append(f["id"])
        want = bool(live_files)
        assert item["edited"] == detail["edited"] == (pid in edited_true) == (pid not in edited_false) == want
        assert {e["file_id"] for e in detail["edits"]} == set(live_files)
    for rel, want in expected_edited.items():
        assert (env.id(rel) in edited_true) is want, f"{rel} 预期 edited={want}"


def test_read_write_conflict_and_snapshots(env):
    """读写、两边同时改冲突（409）、快照上限 3 份与未知指纹 404。"""
    c = env.client
    fid, fp = file_id(env, "a/one.jpg"), file_fp(env, "a/one.jpg")
    # 从未修过：返回 version=0，cleared=False
    empty = c.get(f"/api/v1/files/{fid}/edit").json()
    assert empty["version"] == 0 and empty["cleared"] is False and empty["state"] is None
    assert empty["fingerprint"] == fp and empty["file_fingerprint"] == fp and empty["content_changed"] is False

    # 库里既没有这个指纹也没有编辑记录 -> 404
    assert c.put("/api/v1/edits/0000deadbeef", json={"expected_version": 0, "state": {}}).status_code == 404
    assert c.delete("/api/v1/edits/0000deadbeef?expected_version=0").status_code == 404
    assert c.get("/api/v1/edits/0000deadbeef/snapshots").status_code == 404
    assert c.post("/api/v1/edits/0000deadbeef/snapshots", json={"version": 1, "state": {}}).status_code == 404

    # 机器 A 首次写入 v0 -> v1
    r1 = c.put(f"/api/v1/edits/{fp}", json={
        "expected_version": 0,
        "state": {"exposure": 0.5, "look": "chrome"},
        "unknown_slices": {"v9": {"a": 1}},
        "summary": {"look": "Classic Chrome", "monochrome": False, "hdr": True, "local_adjustments": True, "crop_aspect": "3:2"},
    })
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["version"] == 1 and d1["seq"] == 1 and d1["cleared"] is False and d1["fingerprint"] == fp
    assert d1["files"] == [{"file_id": fid, "photo_id": env.id("a/one.jpg")}]
    assert d1["summary"]["look"] == "Classic Chrome"

    # 机器 B 两边同时改，拿过期版本号 0 写入：409 拒绝并返回当前版本 v1，不改动原数据
    r_conflict = c.put(f"/api/v1/edits/{fp}", json={"expected_version": 0, "state": {"exposure": -0.3}})
    assert r_conflict.status_code == 409
    err = r_conflict.json()["error"]
    assert err["code"] == "conflict" and err["details"]["reason"] == "version_mismatch"
    assert err["details"]["current"]["version"] == 1
    assert err["details"]["current"]["state"] == {"exposure": 0.5, "look": "chrome"}

    # 方式 1：机器 B 接受服务端版本，把本地冲突版本存为快照
    snap_res = c.post(f"/api/v1/edits/{fp}/snapshots", json={
        "version": 1,
        "state": {"exposure": -0.3, "note": "local-b"},
        "unknown_slices": {"x": [1, 2]},
        "summary": {"look": "Acros", "monochrome": True},
    })
    assert snap_res.status_code == 201
    snap1_id = snap_res.json()["id"]

    # 方式 2：覆盖服务端版本并同时 save_snapshot=True；超过 3 份时只留最新 3 份
    for step in range(1, 5):
        res = c.put(f"/api/v1/edits/{fp}", json={
            "expected_version": step,
            "state": {"exposure": step + 0.1},
            "unknown_slices": {"step": step},
            "save_snapshot": True,
        })
        assert res.status_code == 200 and res.json()["version"] == step + 1

    snaps = c.get(f"/api/v1/edits/{fp}/snapshots").json()["snapshots"]
    assert [s["version"] for s in snaps] == [4, 3, 2]
    assert c.get(f"/api/v1/edits/{fp}/snapshots/{snap1_id}").status_code == 404

    full_snap = c.get(f"/api/v1/edits/{fp}/snapshots/{snaps[0]['id']}").json()
    assert full_snap["fingerprint"] == fp and full_snap["version"] == 4
    assert full_snap["state"] == {"exposure": 3.1} and full_snap["unknown_slices"] == {"step": 3}

    # 不能拿别的指纹去读这份快照
    other_fp = file_fp(env, "a/two.jpg")
    assert c.get(f"/api/v1/edits/{other_fp}/snapshots/{snaps[0]['id']}").status_code == 404


def test_clear_tombstone_rewrite_and_delete_query_params(env):
    c = env.client
    fid, fp = file_id(env, "a/one.jpg"), file_fp(env, "a/one.jpg")
    pid = env.id("a/one.jpg")
    c.put(f"/api/v1/edits/{fp}", json={"expected_version": 0, "state": {"exposure": 1.0}, "summary": {"look": "TempLook"}})

    # 拼错或非法查询参数 -> 400；版本号不对 -> 409
    assert c.delete(f"/api/v1/edits/{fp}?expected_version=1&expected_epoc=x").status_code == 400
    assert c.delete(f"/api/v1/edits/{fp}?expected_version=1&save_snapshot=yes").status_code == 400
    assert c.delete(f"/api/v1/edits/{fp}?expected_version=0").status_code == 409

    # save_snapshot=1 正确保存快照并清除
    cleared = c.delete(f"/api/v1/edits/{fp}?expected_version=1&save_snapshot=1")
    assert cleared.status_code == 200
    body = cleared.json()
    assert body["version"] == 2 and body["seq"] == 2 and body["cleared"] is True and body["snapshots"] == 1
    assert body["state"] is None and body["unknown_slices"] is None and body["summary"] is None

    # 照片不再算“我修过的”，也搜不到
    assert c.get(f"/api/v1/photos/{pid}").json()["edited"] is False
    assert c.get(f"/api/v1/photos/{pid}").json()["edits"] == []
    assert c.get("/api/v1/photos?edited=true").json()["total"] == 0
    assert c.get("/api/v1/photos", params={"q": "TempLook"}).json()["total"] == 0

    # 用清除前的旧版本号重写会 409 并返回已清除的 v2
    stale = c.put(f"/api/v1/edits/{fp}", json={"expected_version": 1, "state": {"exposure": 2.0}})
    assert stale.status_code == 409 and stale.json()["error"]["details"]["current"]["cleared"] is True

    # 用 v2 重新写入成功 -> v3
    rewritten = c.put(f"/api/v1/edits/{fp}", json={"expected_version": 2, "state": {"exposure": 2.0}, "summary": {"look": "Velvia"}})
    assert rewritten.status_code == 200 and rewritten.json()["version"] == 3 and rewritten.json()["cleared"] is False
    assert c.get(f"/api/v1/photos/{pid}").json()["edited"] is True

    # 也支持 DELETE 带 JSON 请求体清除，且 save_snapshot=0 不增加快照
    cleared2 = c.request("DELETE", f"/api/v1/edits/{fp}?save_snapshot=0", json={"expected_version": 3})
    assert cleared2.status_code == 200 and cleared2.json()["version"] == 4 and cleared2.json()["cleared"] is True
    assert cleared2.json()["snapshots"] == 1


def test_changes_pagination_with_concurrent_mutations(env):
    c = env.client
    for i in range(4, 7):
        make_photo(env.root / f"c/p{i}.jpg", seed=50 + i, taken=f"2024-06-0{i}T10:00:00")
    env.index()
    fps = [file_fp(env, p) for p in ("a/one.jpg", "a/two.jpg", "b/three.jpg", "c/p4.jpg", "c/p5.jpg")]
    fp6 = file_fp(env, "c/p6.jpg")

    for i, fp in enumerate(fps):
        assert c.put(f"/api/v1/edits/{fp}", json={"expected_version": 0, "state": {"n": i}}).status_code == 200

    p1 = c.get("/api/v1/edits/changes?after=0&limit=2").json()
    assert [x["seq"] for x in p1["changes"]] == [1, 2]
    assert p1["next_after"] == 2 and p1["has_more"] is True and p1["latest_seq"] == 5

    # 翻页期间并发变更：改已拉过的 #1、清除 #2、改尚未拉到的 #4、新增 #6
    c.put(f"/api/v1/edits/{fps[0]}", json={"expected_version": 1, "state": {"n": 100}})   # seq 6
    c.delete(f"/api/v1/edits/{fps[1]}?expected_version=1")                                # seq 7
    c.put(f"/api/v1/edits/{fps[3]}", json={"expected_version": 1, "state": {"n": 400}})   # seq 8
    c.put(f"/api/v1/edits/{fp6}", json={"expected_version": 0, "state": {"n": 600}})      # seq 9

    seen_seqs = [x["seq"] for x in p1["changes"]]
    latest_by_fp = {x["fingerprint"]: x for x in p1["changes"]}
    after = p1["next_after"]
    while True:
        page = c.get(f"/api/v1/edits/changes?after={after}&limit=2").json()
        for item in page["changes"]:
            seen_seqs.append(item["seq"])
            latest_by_fp[item["fingerprint"]] = item
        after = page["next_after"]
        if not page["has_more"]:
            assert after == page["latest_seq"] == 9
            break

    assert seen_seqs == [1, 2, 3, 5, 6, 7, 8, 9]
    assert latest_by_fp[fps[0]]["state"] == {"n": 100}
    assert latest_by_fp[fps[1]]["cleared"] is True
    assert latest_by_fp[fps[2]]["state"] == {"n": 2}
    assert latest_by_fp[fps[3]]["state"] == {"n": 400}
    assert latest_by_fp[fps[4]]["state"] == {"n": 4}
    assert latest_by_fp[fp6]["state"] == {"n": 600}
    assert latest_by_fp[fp6]["files"] == [{"file_id": file_id(env, "c/p6.jpg"), "photo_id": env.id("c/p6.jpg")}]


def test_raw_jpeg_and_enhanced_dng_independent_edits(env):
    c = env.client
    make_photo(env.root / "pair/DSC0001.jpg", seed=80, taken="2024-07-01T10:00:00")
    (env.root / "pair/DSC0001.arw").write_bytes(b"RAW-DATA" * 100)
    (env.root / "pair/DSC0001-已增强-降噪.dng").write_bytes(b"ENHANCED-DNG" * 120)
    env.index()

    pid = env.id("pair/DSC0001.jpg")
    detail = c.get(f"/api/v1/photos/{pid}").json()
    by_name = {f["name"]: f for f in detail["files"]}
    assert set(by_name) == {"DSC0001.arw", "DSC0001.jpg", "DSC0001-已增强-降噪.dng"}

    for name, val in (("DSC0001.arw", "raw-v1"), ("DSC0001.jpg", "jpg-v1"), ("DSC0001-已增强-降噪.dng", "dng-v1")):
        r = c.put(f"/api/v1/edits/{by_name[name]['fingerprint']}", json={"expected_version": 0, "state": {"which": val}, "summary": {"look": val}})
        assert r.status_code == 200

    for name, val in (("DSC0001.arw", "raw-v1"), ("DSC0001.jpg", "jpg-v1"), ("DSC0001-已增强-降噪.dng", "dng-v1")):
        assert c.get(f"/api/v1/files/{by_name[name]['id']}/edit").json()["state"] == {"which": val}
    assert len(c.get(f"/api/v1/photos/{pid}").json()["edits"]) == 3

    # 清除 RAW 不影响 JPEG 和增强 DNG
    c.delete(f"/api/v1/edits/{by_name['DSC0001.arw']['fingerprint']}?expected_version=1")
    d_after = c.get(f"/api/v1/photos/{pid}").json()
    assert d_after["edited"] is True and {e["file_name"] for e in d_after["edits"]} == {"DSC0001.jpg", "DSC0001-已增强-降噪.dng"}

    c.delete(f"/api/v1/edits/{by_name['DSC0001.jpg']['fingerprint']}?expected_version=1")
    c.delete(f"/api/v1/edits/{by_name['DSC0001-已增强-降噪.dng']['fingerprint']}?expected_version=1")
    assert c.get(f"/api/v1/photos/{pid}").json()["edited"] is False


def test_same_content_two_places_and_delete_copy(env):
    """同内容两处共用同一条编辑、两处都显示修过；删副本后另一处不受影响，不发多余 seq。"""
    c = env.client
    shutil.copy2(env.root / "a/one.jpg", env.root / "b/copy.jpg")
    env.index()
    fp = file_fp(env, "a/one.jpg")
    p_one, p_copy = env.id("a/one.jpg"), env.id("b/copy.jpg")

    r = c.put(f"/api/v1/edits/{fp}", json={"expected_version": 0, "state": {"shared": True}, "summary": {"look": "SharedLook"}})
    assert r.status_code == 200
    assert {x["photo_id"] for x in r.json()["files"]} == {p_one, p_copy}

    # 两处都显示已修、详情都带编辑、搜索两处都能命中
    assert_four_surfaces(env, c, {"a/one.jpg": True, "b/copy.jpg": True, "a/two.jpg": False, "b/three.jpg": False})
    assert {p["id"] for p in c.get("/api/v1/photos", params={"include_copies": "true", "q": "SharedLook"}).json()["photos"]} == {p_one, p_copy}
    seq_before = r.json()["seq"]

    # 删掉其中一份副本并重扫：另一处依然保持编辑，且不发新 seq
    (env.root / "a/one.jpg").unlink()
    env.index()
    got = c.get(f"/api/v1/files/{file_id(env, 'b/copy.jpg')}/edit").json()
    assert got["version"] == 1 and got["state"] == {"shared": True}
    assert c.get(f"/api/v1/edits/changes?after={seq_before}").json()["changes"] == []
    # sync_locations 已把记录的位置改到还在的 b/copy.jpg
    loc = env.store.conn.execute("SELECT rel_path FROM u.edits WHERE fingerprint=?", (fp,)).fetchone()[0]
    assert loc == "b/copy.jpg"


def test_main_and_external_drive_offline_reconnect(env, tmp_path):
    """主盘和移动硬盘有同内容副本：拔盘重建、再改两次、接回，两边都是最新版本且不发多余 seq。"""
    c = env.client
    ext = tmp_path / "ext_drive"
    ext.mkdir()
    shutil.copy2(env.root / "a/one.jpg", ext / "one_backup.jpg")
    folders.add(env.store, str(ext))
    env.index()

    fp = file_fp(env, "a/one.jpg")
    c.put(f"/api/v1/edits/{fp}", json={"expected_version": 0, "state": {"ver": "v1"}})
    c.put(f"/api/v1/edits/{fp}", json={"expected_version": 1, "state": {"ver": "v2"}})

    # 拔掉移动硬盘并重建 library.db
    aside = tmp_path / "ext_unplugged"
    ext.rename(aside)
    env.rebuild()
    env.index()
    with client_for(env.store) as c2:
        # 拔盘期间在主盘连改两次 v2 -> v3 -> v4
        assert c2.put(f"/api/v1/edits/{fp}", json={"expected_version": 2, "state": {"ver": "v3"}}).status_code == 200
        r4 = c2.put(f"/api/v1/edits/{fp}", json={"expected_version": 3, "state": {"ver": "v4"}, "summary": {"look": "FinalV4"}})
        assert r4.status_code == 200
        seq4 = r4.json()["seq"]

        # 接回移动硬盘并扫描：两处都是 v4，不发多余 seq
        aside.rename(ext)
        env.index()
        assert c2.get(f"/api/v1/files/{file_id(env, 'a/one.jpg')}/edit").json()["version"] == 4
        assert c2.get(f"/api/v1/files/{file_id(env, 'one_backup.jpg')}/edit").json()["version"] == 4
        assert c2.get(f"/api/v1/edits/changes?after={seq4}").json()["changes"] == []
        p_main = env.id("a/one.jpg")
        assert c2.get(f"/api/v1/photos/{p_main}").json()["edited"] is True
        assert p_main in [p["id"] for p in c2.get("/api/v1/photos", params={"q": "FinalV4"}).json()["photos"]]


def test_file_id_reuse_and_rebuild_never_touch_wrong_photo(env):
    """删文件复用 file_id 或重建重排 file_id 后，按指纹写永远不会写到错照片上，且重建不发新 seq。"""
    c = env.client
    make_photo(env.root / "z/victim.jpg", seed=98, taken="2024-08-31T10:00:00")
    env.index()
    victim_id, victim_fp = file_id(env, "z/victim.jpg"), file_fp(env, "z/victim.jpg")
    assert victim_id == env.store.conn.execute("SELECT MAX(id) FROM files").fetchone()[0]

    # 删掉最大 file_id 的照片并扫入全新照片（复用同一个 file_id）
    (env.root / "z/victim.jpg").unlink()
    env.index()
    make_photo(env.root / "b/brand_new.jpg", seed=99, taken="2024-09-01T10:00:00")
    env.index()
    new_id, new_fp = file_id(env, "b/brand_new.jpg"), file_fp(env, "b/brand_new.jpg")
    assert new_id == victim_id and new_fp != victim_fp

    # 往旧指纹写被 404 拒绝，绝不会写到复用同一 file_id 的新照片上
    assert c.put(f"/api/v1/edits/{victim_fp}", json={"expected_version": 0, "state": {"wrong": True}}).status_code == 404
    assert c.get(f"/api/v1/files/{new_id}/edit").json()["version"] == 0

    # 重建 library.db 导致 file_id 重排：按指纹读写照常准确，且不发多余 seq
    fp_one, fp_two = file_fp(env, "a/one.jpg"), file_fp(env, "a/two.jpg")
    c.put(f"/api/v1/edits/{fp_one}", json={"expected_version": 0, "state": {"k": "one-v1"}})
    r_two = c.put(f"/api/v1/edits/{fp_two}", json={"expected_version": 0, "state": {"k": "two-v1"}})
    seq_before = r_two.json()["seq"]

    shutil.move(env.root / "a/one.jpg", env.root / "z_one.jpg")
    shutil.move(env.root / "a/two.jpg", env.root / "a/00_two.jpg")
    env.rebuild()
    env.index()
    with client_for(env.store) as c2:
        assert c2.get(f"/api/v1/edits/changes?after={seq_before}").json()["changes"] == []
        assert c2.put(f"/api/v1/edits/{fp_one}", json={"expected_version": 1, "state": {"k": "one-v2"}}).status_code == 200
        assert c2.get(f"/api/v1/files/{file_id(env, 'z_one.jpg')}/edit").json()["state"] == {"k": "one-v2"}
        assert c2.get(f"/api/v1/files/{file_id(env, 'a/00_two.jpg')}/edit").json()["state"] == {"k": "two-v1"}


def test_rename_content_change_adopt_new_fp_and_restore(env, tmp_path):
    """改名顶替、原地改内容、先改名再改内容、大小写改名兼改内容、沿用旧编辑写新指纹及旧文件拷回。"""
    c = env.client
    # 1. 改名顶替：删 DSC0001.dng (v3) 并把 DSC0001-enhanced.dng (v1) 改名为 DSC0001.dng
    make_photo(env.root / "p3/DSC0001.jpg", seed=120, taken="2024-07-02T10:00:00")
    orig_dng_bytes = b"ORIGINAL-DNG-CONTENT" * 100
    (env.root / "p3/DSC0001.dng").write_bytes(orig_dng_bytes)
    (env.root / "p3/DSC0001-enhanced.dng").write_bytes(b"ENHANCED-DNG-CONTENT-LARGER" * 130)
    # 2. 大小写改名 + 原地改 EXIF：DSC0002.ARW + DSC0002.JPG
    make_photo(env.root / "p4/DSC0002.JPG", seed=121, taken="2024-07-03T10:00:00")
    (env.root / "p4/DSC0002.ARW").write_bytes(b"RAW-DSC0002" * 100)
    env.index()

    fp_dng, fp_enh = file_fp(env, "p3/DSC0001.dng"), file_fp(env, "p3/DSC0001-enhanced.dng")
    for v in range(3):
        c.put(f"/api/v1/edits/{fp_dng}", json={"expected_version": v, "state": {"src": f"old-v{v + 1}"}, "summary": {"look": "OldDngLook"}})
    c.put(f"/api/v1/edits/{fp_enh}", json={"expected_version": 0, "state": {"src": "enh-v1"}, "summary": {"look": "EnhancedLook"}})

    (env.root / "p3/DSC0001.dng").unlink()
    (env.root / "p3/DSC0001-enhanced.dng").rename(env.root / "p3/DSC0001.dng")
    env.index()

    got_dng = c.get(f"/api/v1/files/{file_id(env, 'p3/DSC0001.dng')}/edit").json()
    assert got_dng["version"] == 1 and got_dng["fingerprint"] == fp_enh and got_dng["content_changed"] is False
    # 原 DSC0001.dng 的位置已被清空，不再冒充生效编辑
    assert env.store.conn.execute("SELECT folder_id, rel_path FROM u.edits WHERE fingerprint=?", (fp_dng,)).fetchone()[:] == (None, None)
    assert c.get("/api/v1/photos", params={"q": "EnhancedLook"}).json()["total"] == 1
    assert c.get("/api/v1/photos", params={"q": "OldDngLook"}).json()["total"] == 0

    # 把旧 DSC0001.dng 拷回另一个名字：按规则 1（指纹相同）自动接回 v3
    (env.root / "p3/DSC0001-recovered.dng").write_bytes(orig_dng_bytes)
    env.index()
    rec = c.get(f"/api/v1/files/{file_id(env, 'p3/DSC0001-recovered.dng')}/edit").json()
    assert rec["version"] == 3 and rec["fingerprint"] == fp_dng and rec["content_changed"] is False
    assert c.get("/api/v1/photos", params={"q": "OldDngLook"}).json()["total"] == 1

    # 2. 原地改 EXIF 兼大小写改名（DSC0002.JPG -> DSC0002.jpg）：按规则 2（忽略大小写位置）找回并标 content_changed=True
    fp_jpg_old = file_fp(env, "p4/DSC0002.JPG")
    orig_jpg_backup = tmp_path / "DSC0002_orig.JPG"
    shutil.copy2(env.root / "p4/DSC0002.JPG", orig_jpg_backup)
    c.put(f"/api/v1/edits/{fp_jpg_old}", json={"expected_version": 0, "state": {"src": "jpg-old"}, "summary": {"look": "CaseFoldOld"}})
    (env.root / "p4/DSC0002.JPG").unlink()
    make_photo(env.root / "p4/DSC0002.jpg", seed=121, taken="2020-01-01T00:00:00", note="exif changed & lowercased")
    env.index()

    f_jpg_new, fp_jpg_new = file_id(env, "p4/DSC0002.jpg"), file_fp(env, "p4/DSC0002.jpg")
    p4_id = env.id("p4/DSC0002.jpg")
    got2 = c.get(f"/api/v1/files/{f_jpg_new}/edit").json()
    assert got2["version"] == 1 and got2["content_changed"] is True
    assert got2["fingerprint"] == fp_jpg_old and got2["file_fingerprint"] == fp_jpg_new
    assert c.get(f"/api/v1/photos/{p4_id}").json()["edited"] is True
    assert [p["id"] for p in c.get("/api/v1/photos", params={"q": "CaseFoldOld"}).json()["photos"]] == [p4_id]

    # 用户决定沿用旧编辑：直接往新指纹写一条（expected_version=0），旧记录位置被清空并不再显示
    r_adopt = c.put(f"/api/v1/edits/{fp_jpg_new}", json={"expected_version": 0, "state": {"src": "jpg-adopted"}, "summary": {"look": "AdoptedNew"}})
    assert r_adopt.status_code == 200 and r_adopt.json()["version"] == 1
    assert env.store.conn.execute("SELECT folder_id, rel_path FROM u.edits WHERE fingerprint=?", (fp_jpg_old,)).fetchone()[:] == (None, None)
    got2_after = c.get(f"/api/v1/files/{f_jpg_new}/edit").json()
    assert got2_after["fingerprint"] == fp_jpg_new and got2_after["content_changed"] is False and got2_after["state"] == {"src": "jpg-adopted"}
    assert c.get("/api/v1/photos", params={"q": "CaseFoldOld"}).json()["total"] == 0
    assert [p["id"] for p in c.get("/api/v1/photos", params={"q": "AdoptedNew"}).json()["photos"]] == [p4_id]

    # 万一旧文件拷回：按规则 1 自动接回旧编辑
    shutil.copy2(orig_jpg_backup, env.root / "restored_old.jpg")
    env.index()
    assert c.get(f"/api/v1/files/{file_id(env, 'restored_old.jpg')}/edit").json()["state"] == {"src": "jpg-old"}

    # 3. 先改名再原地改内容（a/two.jpg -> a/two_renamed.jpg -> 扫描 -> 改 EXIF -> 扫描）
    fp_two = file_fp(env, "a/two.jpg")
    c.put(f"/api/v1/edits/{fp_two}", json={"expected_version": 0, "state": {"k": "two-v1"}, "summary": {"look": "MovedThenEdited"}})
    shutil.move(env.root / "a/two.jpg", env.root / "a/two_renamed.jpg")
    env.index()
    make_photo(env.root / "a/two_renamed.jpg", seed=11, taken="2019-01-01T00:00:00", note="exif changed after rename")
    env.index()
    got_two = c.get(f"/api/v1/files/{file_id(env, 'a/two_renamed.jpg')}/edit").json()
    assert got_two["version"] == 1 and got_two["content_changed"] is True and got_two["fingerprint"] == fp_two

    # 4. 改内容后的新指纹已有已清除记录：规则 1 的已清除记录胜出，不落回旧记录，四处均算未修
    fp_one_old = file_fp(env, "a/one.jpg")
    c.put(f"/api/v1/edits/{fp_one_old}", json={"expected_version": 0, "state": {"old": 1}, "summary": {"look": "ShouldHide"}})
    make_photo(env.root / "a/one.jpg", seed=10, taken="2020-01-01T00:00:00", note="exif changed then cleared")
    env.index()
    fp_one_new = file_fp(env, "a/one.jpg")
    c.put(f"/api/v1/edits/{fp_one_new}", json={"expected_version": 0, "state": {"new": 1}})
    c.delete(f"/api/v1/edits/{fp_one_new}?expected_version=1")
    got_one = c.get(f"/api/v1/files/{file_id(env, 'a/one.jpg')}/edit").json()
    assert got_one["cleared"] is True and got_one["fingerprint"] == fp_one_new
    assert c.get(f"/api/v1/photos/{env.id('a/one.jpg')}").json()["edited"] is False
    assert c.get("/api/v1/photos", params={"q": "ShouldHide"}).json()["total"] == 0


def test_delete_edited_raw_from_pair_and_copy_back(env, tmp_path):
    """删掉多文件照片中已修的 .arw：不留幽灵已修；拷回磁盘后自动恢复，四处完全一致。"""
    c = env.client
    make_photo(env.root / "m5/IMG01.jpg", seed=105, taken="2024-08-05T10:00:00")
    (env.root / "m5/IMG01.arw").write_bytes(b"RAW-M5-GHOST" * 100)
    env.index()

    fp_raw = file_fp(env, "m5/IMG01.arw")
    c.put(f"/api/v1/edits/{fp_raw}", json={
        "expected_version": 0, "state": {"bw": True}, "summary": {"look": "GhostArwLook", "monochrome": True},
    })
    assert_four_surfaces(env, c, {"a/one.jpg": False, "a/two.jpg": False, "b/three.jpg": False, "m5/IMG01.jpg": True})

    # 移走 .arw 只剩未修过的 .jpg
    arw_backup = tmp_path / "IMG01.arw"
    shutil.move(env.root / "m5/IMG01.arw", arw_backup)
    env.index()
    assert_four_surfaces(env, c, {"a/one.jpg": False, "a/two.jpg": False, "b/three.jpg": False, "m5/IMG01.jpg": False})
    assert c.get("/api/v1/photos", params={"q": "GhostArwLook"}).json()["total"] == 0
    assert c.get("/api/v1/photos", params={"q": "黑白"}).json()["total"] == 0

    # 拷回 .arw：四处同步恢复已修与搜索命中
    shutil.copy2(arw_backup, env.root / "m5/IMG01.arw")
    env.index()
    assert_four_surfaces(env, c, {"a/one.jpg": False, "a/two.jpg": False, "b/three.jpg": False, "m5/IMG01.jpg": True})
    assert [p["id"] for p in c.get("/api/v1/photos", params={"q": "GhostArwLook"}).json()["photos"]] == [env.id("m5/IMG01.jpg")]
    assert [p["id"] for p in c.get("/api/v1/photos", params={"q": "黑白"}).json()["photos"]] == [env.id("m5/IMG01.jpg")]


def test_remove_folder_readd_and_zero_write_steady_sync(env, tmp_path):
    """移除文件夹期间 changes 的 files 为空，接回后恢复且不发多余 seq；无变化同步 0 写库。"""
    c = env.client
    extra = tmp_path / "removable"
    extra.mkdir()
    make_photo(extra / "trip.jpg", seed=130, taken="2024-07-05T10:00:00")
    fid_folder = folders.add(env.store, str(extra))
    env.index()

    fp_trip = file_fp(env, "trip.jpg")
    r = c.put(f"/api/v1/edits/{fp_trip}", json={"expected_version": 0, "state": {"k": 1}, "summary": {"look": "TripLook"}})
    assert r.status_code == 200
    seq1 = r.json()["seq"]

    # 移除文件夹：changes 里 files 为空列表；已有编辑仍可按指纹更新
    assert c.delete(f"/api/v1/folders/{fid_folder}").status_code == 204
    offline_page = c.get("/api/v1/edits/changes?after=0").json()
    assert len(offline_page["changes"]) == 1
    assert offline_page["changes"][0]["fingerprint"] == fp_trip and offline_page["changes"][0]["files"] == []
    r2 = c.put(f"/api/v1/edits/{fp_trip}", json={"expected_version": 1, "state": {"k": 2}, "summary": {"look": "TripLook2"}})
    assert r2.status_code == 200 and r2.json()["files"] == []
    seq2 = r2.json()["seq"]
    assert seq2 > seq1

    # 重新加回文件夹并扫描：自动接上 v2，不发多余 seq，稳态 sync_locations 0 写库
    folders.add(env.store, str(extra))
    env.index()
    assert c.get(f"/api/v1/edits/changes?after={seq2}").json()["changes"] == []
    got = c.get(f"/api/v1/files/{file_id(env, 'trip.jpg')}/edit").json()
    assert got["version"] == 2 and got["state"] == {"k": 2}
    assert [p["id"] for p in c.get("/api/v1/photos", params={"q": "TripLook2"}).json()["photos"]] == [env.id("trip.jpg")]
    # 重新拉全量时 files 已填回当前编号
    full = c.get("/api/v1/edits/changes?after=0").json()["changes"]
    assert full[0]["files"] == [{"file_id": file_id(env, "trip.jpg"), "photo_id": env.id("trip.jpg")}]

    before_writes = env.store.conn.total_changes
    edits.sync_locations(env.store)
    assert env.store.conn.total_changes == before_writes


def test_initial_import_never_overwrites_existing_or_cleared(env):
    c = env.client
    fp1, fp2, fp3 = file_fp(env, "a/one.jpg"), file_fp(env, "a/two.jpg"), file_fp(env, "b/three.jpg")
    c.put(f"/api/v1/edits/{fp1}", json={"expected_version": 0, "state": {"keep": "server"}})
    c.delete(f"/api/v1/edits/{fp2}?expected_version=0")

    res = c.post("/api/v1/edits/import", json={"items": [
        {"fingerprint": fp1, "state": {"from": "import-1"}},
        {"fingerprint": fp2, "state": {"from": "import-2"}},
        {"fingerprint": fp3, "state": {"from": "import-3", "extra": [1, True]}, "unknown_slices": {"k": "v"},
         "summary": {"look": "Acros", "monochrome": True}},
        {"fingerprint": fp3, "state": {"from": "dup-in-same-batch"}},
        {"fingerprint": "0000deadbeef", "state": {"from": "missing"}},
    ]})
    assert res.status_code == 200
    body = res.json()
    assert [x["fingerprint"] for x in body["imported"]] == [fp3]
    skipped = {(x["fingerprint"], x["reason"]): x for x in body["skipped"]}
    assert skipped[(fp1, "exists")]["cleared"] is False
    assert skipped[(fp2, "exists")]["cleared"] is True
    assert skipped[(fp3, "exists")]["version"] == 1
    assert ("0000deadbeef", "not_found") in skipped

    assert c.get(f"/api/v1/files/{file_id(env, 'a/one.jpg')}/edit").json()["state"] == {"keep": "server"}
    assert c.get(f"/api/v1/files/{file_id(env, 'a/two.jpg')}/edit").json()["cleared"] is True
    got3 = c.get(f"/api/v1/files/{file_id(env, 'b/three.jpg')}/edit").json()
    assert got3["state"] == {"from": "import-3", "extra": [1, True]} and got3["unknown_slices"] == {"k": "v"}
    assert [p["id"] for p in c.get("/api/v1/photos", params={"q": "Acros"}).json()["photos"]] == [env.id("b/three.jpg")]


def test_lookup_by_fingerprints_resolves_copies_to_main_photo(env):
    c = env.client
    (env.root / "z").mkdir()
    shutil.copy2(env.root / "a/one.jpg", env.root / "z/dup_one.jpg")
    env.index()
    main_pid, dup_pid = env.id("a/one.jpg"), env.id("z/dup_one.jpg")
    assert env.store.conn.execute("SELECT copy_of FROM photos WHERE id=?", (dup_pid,)).fetchone()[0] == main_pid

    fp1, fp2 = content.fingerprint(env.root / "a/one.jpg"), content.fingerprint(env.root / "a/two.jpg")
    res = c.post("/api/v1/files/lookup", json={"fingerprints": [fp1, fp2, "0000deadbeef"]})
    assert res.status_code == 200
    matches = res.json()["matches"]
    assert matches["0000deadbeef"] == []
    assert len(matches[fp1]) == 1 and matches[fp1][0]["photo_id"] == main_pid and matches[fp1][0]["file_id"] == file_id(env, "a/one.jpg")
    assert len(matches[fp2]) == 1 and matches[fp2][0]["photo_id"] == env.id("a/two.jpg")


def test_edited_filter_auto_album_and_summary_search(env):
    c = env.client
    fp1, p1 = file_fp(env, "a/one.jpg"), env.id("a/one.jpg")
    c.put(f"/api/v1/edits/{fp1}", json={
        "expected_version": 0,
        "state": {"bw": True},
        "summary": {"look": "Acros 胶片", "monochrome": True, "hdr": False, "local_adjustments": True, "crop_aspect": "16:9"},
    })

    assert [p["id"] for p in c.get("/api/v1/photos?edited=true").json()["photos"]] == [p1]
    assert len(c.get("/api/v1/photos?edited=false").json()["photos"]) == 2
    assert c.get("/api/v1/photos/timeline?edited=true").json()["total"] == 1
    assert c.get("/api/v1/photos/map?edited=true").json()["total"] == 1
    assert [p["id"] for p in c.get("/api/v1/photos", params={"q": "京都 黑白"}).json()["photos"]] == [p1]
    assert [p["id"] for p in c.get("/api/v1/photos", params={"q": "Acros"}).json()["photos"]] == [p1]

    alb = c.post("/api/v1/albums", json={"title": "我修过的黑白", "filters": {"edited": True, "q": "黑白"}})
    assert alb.status_code == 201 and alb.json()["photos"] == 1
    aid = alb.json()["id"]
    assert [p["id"] for p in c.get(f"/api/v1/photos?album_id={aid}").json()["photos"]] == [p1]

    c.delete(f"/api/v1/edits/{fp1}?expected_version=1")
    assert c.get(f"/api/v1/albums/{aid}").json()["photos"] == 0
    assert c.get("/api/v1/photos", params={"q": "Acros"}).json()["total"] == 0


def test_library_uuid_backup_restore_epoch_rotation_and_v4_upgrade(env, tmp_path):
    """重建索引、恢复备份（epoch 轮换 + 旧游标检测 + 409 epoch_changed）与 v4 旧库升级。"""
    c = env.client
    lib_id = c.get("/api/v1/library").json()["library_id"]
    assert isinstance(lib_id, str) and len(lib_id) >= 16

    fp1, fp2 = file_fp(env, "a/one.jpg"), file_fp(env, "a/two.jpg")
    r1 = c.put(f"/api/v1/edits/{fp1}", json={"expected_version": 0, "state": {"step": 1}, "summary": {"look": "Astia"}}).json()
    e1 = r1["epoch"]
    r2 = c.put(f"/api/v1/edits/{fp1}", json={"expected_version": 1, "expected_epoch": e1, "state": {"step": 2}}).json()
    assert r2["version"] == 2 and r2["seq"] == 2 and r2["epoch"] == e1
    bak = userdata.backup(env.store.cfg)

    # 备份后再改 3 次，客户端游标推进到 after=5
    c.put(f"/api/v1/edits/{fp1}", json={"expected_version": 2, "expected_epoch": e1, "state": {"step": 3}})
    c.put(f"/api/v1/edits/{fp1}", json={"expected_version": 3, "expected_epoch": e1, "state": {"step": 4}})
    c.put(f"/api/v1/edits/{fp2}", json={"expected_version": 0, "expected_epoch": e1, "state": {"step": 5}})
    before_restore = c.get("/api/v1/edits/changes?after=0&limit=100").json()
    client_after, client_epoch = before_restore["next_after"], before_restore["epoch"]
    assert client_after == 5 and client_epoch == e1

    # 重建 library.db：长期图库编号不变
    env.rebuild()
    env.index()
    assert env.store.library_uuid() == lib_id

    # 恢复旧备份：edit_seq 和 version 退回到 2，epoch 换新，长期图库编号不变
    env.store.close()
    userdata.restore(env.store.cfg, bak)
    env.store = Store(env.store.cfg)
    env.index()
    assert env.store.library_uuid() == lib_id
    with client_for(env.store) as c2:
        post = c2.put(f"/api/v1/edits/{fp1}", json={"expected_version": 2, "state": {"step": "after-restore"}}).json()
        e2 = post["epoch"]
        assert e2 != e1 and post["seq"] == 3 and post["version"] == 3

        # 带旧游标 after=5 问服务端：返回新 epoch 提醒客户端从 after=0 重拉
        poll = c2.get(f"/api/v1/edits/changes?after={client_after}").json()
        assert poll["changes"] == [] and poll["epoch"] == e2 and poll["epoch"] != client_epoch
        resync = c2.get("/api/v1/edits/changes?after=0").json()
        assert [x["state"] for x in resync["changes"]] == [{"step": "after-restore"}]

        # 版本号碰巧对上但带旧 epoch：PUT 和 DELETE 均 409 epoch_changed
        bad_put = c2.put(f"/api/v1/edits/{fp1}", json={"expected_version": 3, "expected_epoch": client_epoch, "state": {"step": "stale"}})
        assert bad_put.status_code == 409 and bad_put.json()["error"]["details"]["reason"] == "epoch_changed"
        bad_del = c2.delete(f"/api/v1/edits/{fp1}?expected_version=3&expected_epoch={client_epoch}")
        assert bad_del.status_code == 409 and bad_del.json()["error"]["details"]["reason"] == "epoch_changed"

    # 模拟 v4 旧备份恢复升级
    old_db = tmp_path / "user-v4-backup.db"
    shutil.copy2(bak, old_db)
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
    assert env.store.library_uuid() == lib_id
    env.index()
    r_up, _ = edits.put(env.store, fp1, 0, {"upgraded": True})
    assert r_up["version"] == 1 and r_up["state"] == {"upgraded": True}

    # 整个 user.db 丢失重建也会产生全新 epoch
    env.store.close()
    for suffix in ("", "-wal", "-shm"):
        env.store.cfg.user_db.with_name(env.store.cfg.user_db.name + suffix).unlink(missing_ok=True)
    env.store = Store(env.store.cfg)
    assert env.store.edits_epoch() not in (e1, e2)


def test_validation_and_2mb_payload_limit(env):
    c = env.client
    fp1, fp2 = file_fp(env, "a/one.jpg"), file_fp(env, "a/two.jpg")
    assert c.get("/api/v1/files/999999/edit").status_code == 404
    assert c.put(f"/api/v1/edits/{fp1}", json={"expected_version": -1, "state": {}}).status_code == 400
    assert c.put(f"/api/v1/edits/{fp1}", json={"expected_version": 0, "state": [1, 2]}).status_code == 400
    assert c.put(f"/api/v1/edits/{fp1}", json={"expected_version": 0, "state": {}, "summary": {"bogus": 1}}).status_code == 400
    assert c.put(f"/api/v1/edits/{fp1}", json={"expected_version": 0, "expected_epoch": "", "state": {}}).status_code == 400
    assert c.get("/api/v1/edits/changes?after=-1").status_code == 400
    assert c.get("/api/v1/edits/changes?limit=0").status_code == 400
    assert c.post("/api/v1/files/lookup", json={"fingerprints": []}).status_code == 400
    assert c.post("/api/v1/edits/import", json={"items": []}).status_code == 400

    # 单条编辑超过 2 MB -> 413
    c.put(f"/api/v1/edits/{fp1}", json={"expected_version": 0, "state": {"ok": True}})
    big_state, big_unk = {"mask": "x" * 1_500_000}, {"extra": "y" * 700_000}
    assert c.put(f"/api/v1/edits/{fp1}", json={"expected_version": 1, "state": big_state, "unknown_slices": big_unk}).status_code == 413
    assert c.post(f"/api/v1/edits/{fp1}/snapshots", json={"version": 1, "state": big_state, "unknown_slices": big_unk}).status_code == 413
    assert c.post("/api/v1/edits/import", json={"items": [{"fingerprint": fp2, "state": big_state, "unknown_slices": big_unk}]}).status_code == 413
