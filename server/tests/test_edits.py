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


def file_fp(lib, rel_path: str) -> str:
    row = lib.store.conn.execute(
        "SELECT c.fingerprint FROM files f JOIN contents c ON c.id=f.content_id WHERE f.rel_path=?", (rel_path,)).fetchone()
    assert row and row[0], f"没有指纹 {rel_path}"
    return row[0]


def file_ref(lib, rel_path: str) -> tuple[int, str]:
    return file_id(lib, rel_path), file_fp(lib, rel_path)


def test_read_write_conflict_and_snapshots(env):
    c = env.client
    fid, fp = file_ref(env, "a/one.jpg")
    # 从未修过：返回 version=0，cleared=False
    empty = c.get(f"/api/v1/files/{fid}/edit").json()
    assert empty["version"] == 0 and empty["cleared"] is False and empty["state"] is None and empty["snapshots"] == 0

    # 机器 A 首次写入 v0 -> v1
    r1 = c.put(f"/api/v1/files/{fid}/edit", json={
        "expected_version": 0,
        "fingerprint": fp,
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
        "fingerprint": fp,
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
        "fingerprint": fp,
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
            "fingerprint": fp,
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
    fid, fp = file_ref(env, "a/one.jpg")
    pid = env.id("a/one.jpg")
    c.put(f"/api/v1/files/{fid}/edit", json={"expected_version": 0, "fingerprint": fp, "state": {"exposure": 1.0}})

    # 版本号不对不能清除
    assert c.delete(f"/api/v1/files/{fid}/edit?expected_version=0&fingerprint={fp}").status_code == 409

    # 正确版本号清除：保留记录、版本号递增、seq 递增
    cleared = c.delete(f"/api/v1/files/{fid}/edit?expected_version=1&fingerprint={fp}")
    assert cleared.status_code == 200
    body = cleared.json()
    assert body["version"] == 2 and body["seq"] == 2 and body["cleared"] is True
    assert body["state"] is None and body["unknown_slices"] is None and body["summary"] is None

    # 照片不再算“我修过的”
    assert c.get(f"/api/v1/photos/{pid}").json()["edited"] is False
    assert c.get(f"/api/v1/photos/{pid}").json()["edits"] == []
    assert c.get("/api/v1/photos?edited=true").json()["total"] == 0

    # 用清除前的旧版本号重写会 409 并返回已清除的 v2
    stale = c.put(f"/api/v1/files/{fid}/edit", json={"expected_version": 1, "fingerprint": fp, "state": {"exposure": 2.0}})
    assert stale.status_code == 409 and stale.json()["error"]["details"]["current"]["cleared"] is True

    # 用 v2 重新写入成功 -> v3
    rewritten = c.put(f"/api/v1/files/{fid}/edit", json={
        "expected_version": 2,
        "fingerprint": fp,
        "state": {"exposure": 2.0},
        "summary": {"look": "Velvia"},
    })
    assert rewritten.status_code == 200
    assert rewritten.json()["version"] == 3 and rewritten.json()["cleared"] is False
    assert c.get(f"/api/v1/photos/{pid}").json()["edited"] is True

    # 也支持 DELETE 带 JSON 请求体清除
    cleared2 = c.request("DELETE", f"/api/v1/files/{fid}/edit", json={"expected_version": 3, "fingerprint": fp})
    assert cleared2.status_code == 200 and cleared2.json()["version"] == 4 and cleared2.json()["cleared"] is True


def test_changes_pagination_with_concurrent_mutations(env):
    c = env.client
    for i in range(4, 7):
        make_photo(env.root / f"c/p{i}.jpg", seed=50 + i, taken=f"2024-06-0{i}T10:00:00")
    env.index()
    refs = [file_ref(env, p) for p in ("a/one.jpg", "a/two.jpg", "b/three.jpg", "c/p4.jpg", "c/p5.jpg")]
    f6, fp6 = file_ref(env, "c/p6.jpg")

    for i, (fid, fp) in enumerate(refs):
        r = c.put(f"/api/v1/files/{fid}/edit", json={"expected_version": 0, "fingerprint": fp, "state": {"n": i}})
        assert r.status_code == 200

    # 拉第 1 页（每页 2 条）：拿到 seq 1, 2
    p1 = c.get("/api/v1/edits/changes?after=0&limit=2").json()
    assert [x["seq"] for x in p1["changes"]] == [1, 2]
    assert p1["next_after"] == 2 and p1["has_more"] is True and p1["latest_seq"] == 5

    # 翻页期间并发发生新变化：改已拉过的 #1、清除 #2、改尚未拉到的 #4、新增 #6
    c.put(f"/api/v1/files/{refs[0][0]}/edit", json={"expected_version": 1, "fingerprint": refs[0][1], "state": {"n": 100}})  # seq 6
    c.delete(f"/api/v1/files/{refs[1][0]}/edit?expected_version=1&fingerprint={refs[1][1]}")                                 # seq 7
    c.put(f"/api/v1/files/{refs[3][0]}/edit", json={"expected_version": 1, "fingerprint": refs[3][1], "state": {"n": 400}})  # seq 8
    c.put(f"/api/v1/files/{f6}/edit", json={"expected_version": 0, "fingerprint": fp6, "state": {"n": 600}})                 # seq 9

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
    assert latest_by_file[refs[0][0]]["state"] == {"n": 100}
    assert latest_by_file[refs[1][0]]["cleared"] is True
    assert latest_by_file[refs[2][0]]["state"] == {"n": 2}
    assert latest_by_file[refs[3][0]]["state"] == {"n": 400}
    assert latest_by_file[refs[4][0]]["state"] == {"n": 4}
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
            "expected_version": 0, "fingerprint": by_name[name]["fingerprint"],
            "state": {"which": val}, "summary": {"look": val},
        })
        assert r.status_code == 200

    # 三个文件的编辑完全独立
    for name, val in (("DSC0001.arw", "raw-v1"), ("DSC0001.jpg", "jpg-v1"), ("DSC0001-已增强-降噪.dng", "dng-v1")):
        assert c.get(f"/api/v1/files/{by_name[name]['id']}/edit").json()["state"] == {"which": val}
    assert len(c.get(f"/api/v1/photos/{pid}").json()["edits"]) == 3

    # 清除 RAW 不影响 JPEG 和增强 DNG
    c.delete(f"/api/v1/files/{by_name['DSC0001.arw']['id']}/edit?expected_version=1&fingerprint={by_name['DSC0001.arw']['fingerprint']}")
    d_after = c.get(f"/api/v1/photos/{pid}").json()
    assert d_after["edited"] is True and {e["file_name"] for e in d_after["edits"]} == {"DSC0001.jpg", "DSC0001-已增强-降噪.dng"}

    # 全清掉后照片不再显示为已修
    c.delete(f"/api/v1/files/{by_name['DSC0001.jpg']['id']}/edit?expected_version=1&fingerprint={by_name['DSC0001.jpg']['fingerprint']}")
    c.delete(f"/api/v1/files/{by_name['DSC0001-已增强-降噪.dng']['id']}/edit?expected_version=1&fingerprint={by_name['DSC0001-已增强-降噪.dng']['fingerprint']}")
    assert c.get(f"/api/v1/photos/{pid}").json()["edited"] is False


def test_two_marks_pointing_to_same_photo(env):
    c = env.client
    # 两份完全一样的照片，各自有独立的 mark 和编辑
    shutil.copy2(env.root / "a/one.jpg", env.root / "b/copy.jpg")
    env.index()
    f_one, fp = file_ref(env, "a/one.jpg")
    f_copy = file_id(env, "b/copy.jpg")

    c.put(f"/api/v1/files/{f_one}/edit", json={"expected_version": 0, "fingerprint": fp, "state": {"from": "one-v1"}})
    c.put(f"/api/v1/files/{f_copy}/edit", json={"expected_version": 0, "fingerprint": fp, "state": {"from": "copy-v1"}})
    c.put(f"/api/v1/files/{f_copy}/edit", json={"expected_version": 1, "fingerprint": fp, "state": {"from": "copy-v2"}, "summary": {"look": "CopyV2"}})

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
    cleared = c.delete(f"/api/v1/files/{file_id(env, 'a/one.jpg')}/edit?expected_version=2&fingerprint={fp}").json()
    assert cleared["cleared"] is True and cleared["version"] == 3
    rows = env.store.conn.execute("SELECT cleared, version, live FROM u.edits").fetchall()
    assert len(rows) == 2 and all(r["cleared"] == 1 and r["version"] == 3 and r["live"] == 0 for r in rows)
    assert c.get(f"/api/v1/photos/{pid}").json()["edited"] is False
    assert c.get("/api/v1/photos?edited=true").json()["total"] == 0


def test_offline_drive_mark_merge_keeps_latest_edits_after_reconnect(env, tmp_path):
    """评审 1：移动硬盘拔掉期间标记合流到主盘，连改两次后再接回，主盘编辑不退回旧版。"""
    c = env.client
    ext = tmp_path / "ext_drive"
    ext.mkdir()
    shutil.copy2(env.root / "a/one.jpg", ext / "one_backup.jpg")
    # 另一张在主盘只有星标（无编辑），验证主盘本来没编辑记录时也会补写
    shutil.copy2(env.root / "a/two.jpg", ext / "two_backup.jpg")
    folders.add(env.store, str(ext))
    env.index()

    fp1 = file_fp(env, "a/one.jpg")
    fp2 = file_fp(env, "a/two.jpg")
    # 主盘 a/one.jpg 修到 v1，移动硬盘副本修到 v2
    c.put(f"/api/v1/files/{file_id(env, 'a/one.jpg')}/edit", json={"expected_version": 0, "fingerprint": fp1, "state": {"ver": "main-v1"}})
    c.put(f"/api/v1/files/{file_id(env, 'one_backup.jpg')}/edit", json={"expected_version": 0, "fingerprint": fp1, "state": {"ver": "ext-v1"}})
    c.put(f"/api/v1/files/{file_id(env, 'one_backup.jpg')}/edit", json={"expected_version": 1, "fingerprint": fp1, "state": {"ver": "ext-v2"}})

    # 主盘 a/two.jpg 只打星标没修过，移动硬盘副本修到 v1
    userdata.set_star(env.store, [env.id("a/two.jpg")], True)
    c.put(f"/api/v1/files/{file_id(env, 'two_backup.jpg')}/edit", json={"expected_version": 0, "fingerprint": fp2, "state": {"ver": "ext-two-v1"}})

    # 拔掉移动硬盘（目录暂不可见）并重建 library.db：两份移动硬盘标记借挂到主盘照片上
    aside = tmp_path / "ext_unplugged"
    ext.rename(aside)
    env.rebuild()
    env.index()
    with client_for(env.store) as c2:
        p1, p2 = env.id("a/one.jpg"), env.id("a/two.jpg")
        assert len(env.store.conn.execute("SELECT mark_id FROM u.links WHERE photo_id=?", (p1,)).fetchall()) == 2
        assert len(env.store.conn.execute("SELECT mark_id FROM u.links WHERE photo_id=?", (p2,)).fetchall()) == 2

        # 在移动硬盘拔掉期间，主盘 a/one.jpg 连改两次（v2 -> v3 -> v4），a/two.jpg 改一次（v1 -> v2）
        f1 = file_id(env, "a/one.jpg")
        f2 = file_id(env, "a/two.jpg")
        assert c2.put(f"/api/v1/files/{f1}/edit", json={"expected_version": 2, "fingerprint": fp1, "state": {"ver": "v3"}}).status_code == 200
        assert c2.put(f"/api/v1/files/{f1}/edit", json={"expected_version": 3, "fingerprint": fp1, "state": {"ver": "v4"}, "summary": {"look": "FinalV4"}}).status_code == 200
        assert c2.put(f"/api/v1/files/{f2}/edit", json={"expected_version": 1, "fingerprint": fp2, "state": {"ver": "two-v2"}, "summary": {"look": "TwoV2"}}).status_code == 200

        # 接回移动硬盘并扫描：两份标记重新分开，各自回到主盘与移动硬盘
        aside.rename(ext)
        env.index()
        assert len(env.store.conn.execute("SELECT mark_id FROM u.links WHERE photo_id=?", (p1,)).fetchall()) == 1
        assert len(env.store.conn.execute("SELECT mark_id FROM u.links WHERE photo_id=?", (p2,)).fetchall()) == 1

        # 主盘两张照片仍保持最新编辑，详情、筛选和搜索全部一致
        got1 = c2.get(f"/api/v1/files/{file_id(env, 'a/one.jpg')}/edit").json()
        assert got1["version"] == 4 and got1["state"] == {"ver": "v4"}
        got2 = c2.get(f"/api/v1/files/{file_id(env, 'a/two.jpg')}/edit").json()
        assert got2["version"] == 2 and got2["state"] == {"ver": "two-v2"}
        assert c2.get(f"/api/v1/photos/{p1}").json()["edited"] is True
        assert c2.get(f"/api/v1/photos/{p2}").json()["edited"] is True
        assert p1 in [p["id"] for p in c2.get("/api/v1/photos", params={"q": "FinalV4"}).json()["photos"]]
        assert p2 in [p["id"] for p in c2.get("/api/v1/photos", params={"q": "TwoV2"}).json()["photos"]]


def test_fingerprint_required_and_blocks_reused_or_swapped_file_ids(env):
    """评审 2：缺少 fingerprint 返回 400；file_id 被删后复用或重建重排后，带旧指纹写/删/快照/导入均 409 file_changed。"""
    c = env.client
    f_three, fp_three = file_ref(env, "b/three.jpg")

    # 1. 四个写/清除/快照/导入接口缺 fingerprint 一律 400
    assert c.put(f"/api/v1/files/{f_three}/edit", json={"expected_version": 0, "state": {"a": 1}}).status_code == 400
    assert c.delete(f"/api/v1/files/{f_three}/edit?expected_version=0").status_code == 400
    assert c.post(f"/api/v1/files/{f_three}/edit/snapshots", json={"version": 1, "state": {"a": 1}}).status_code == 400
    assert c.post("/api/v1/edits/import", json={"items": [{"file_id": f_three, "state": {"a": 1}}]}).status_code == 400

    # 2. 删掉最大 file_id 的新照片 z/victim.jpg 并扫入全新照片 b/brand_new.jpg -> SQLite 复用同一个 file_id
    make_photo(env.root / "z/victim.jpg", seed=98, taken="2024-08-31T10:00:00")
    env.index()
    max_fid = env.store.conn.execute("SELECT MAX(id) FROM files").fetchone()[0]
    victim_fid, victim_fp = file_ref(env, "z/victim.jpg")
    assert victim_fid == max_fid
    (env.root / "z/victim.jpg").unlink()
    env.index()
    make_photo(env.root / "b/brand_new.jpg", seed=99, taken="2024-09-01T10:00:00")
    env.index()
    new_fid, new_fp = file_ref(env, "b/brand_new.jpg")
    assert new_fid == max_fid and new_fp != victim_fp

    # 先给新照片写一份 v1，再模拟客户端拿旧缓存（victim_fp）发 PUT / DELETE / POST snapshots / POST import
    assert c.put(f"/api/v1/files/{new_fid}/edit", json={"expected_version": 0, "fingerprint": new_fp, "state": {"owner": "brand-new"}}).status_code == 200

    for method, url, payload in (
        ("PUT", f"/api/v1/files/{new_fid}/edit", {"expected_version": 1, "fingerprint": victim_fp, "state": {"owner": "wrong"}}),
        ("DELETE", f"/api/v1/files/{new_fid}/edit", {"expected_version": 1, "fingerprint": victim_fp}),
        ("POST", f"/api/v1/files/{new_fid}/edit/snapshots", {"version": 1, "fingerprint": victim_fp, "state": {"owner": "wrong"}}),
        ("POST", "/api/v1/edits/import", {"items": [{"file_id": new_fid, "fingerprint": victim_fp, "state": {"owner": "wrong"}}]}),
    ):
        r = c.request(method, url, json=payload)
        assert r.status_code == 409, f"{method} {url} 应返回 409"
        details = r.json()["error"]["details"]
        assert details["reason"] == "file_changed" and details["fingerprint"] == new_fp

    # 新照片自己的编辑丝毫未受影响
    assert c.get(f"/api/v1/files/{new_fid}/edit").json()["state"] == {"owner": "brand-new"}

    # 3. 重建 library.db 导致 file_id 重排后，用旧 file_id + 旧指纹被拒，再用 /files/lookup 找回正确编号写入成功
    f_one, fp_one = file_ref(env, "a/one.jpg")
    f_two, fp_two = file_ref(env, "a/two.jpg")
    assert c.put(f"/api/v1/files/{f_one}/edit", json={"expected_version": 0, "fingerprint": fp_one, "state": {"k": "one"}}).status_code == 200
    assert c.put(f"/api/v1/files/{f_two}/edit", json={"expected_version": 0, "fingerprint": fp_two, "state": {"k": "two"}}).status_code == 200
    # 互换文件名位置让重建后的 file_id 顺序变化
    shutil.move(env.root / "a/one.jpg", env.root / "z_one.jpg")
    shutil.move(env.root / "a/two.jpg", env.root / "a/00_two.jpg")
    env.rebuild()
    env.index()
    with client_for(env.store) as c2:
        swapped_id = file_id(env, "a/00_two.jpg")
        assert swapped_id != file_id(env, "z_one.jpg")
        # 拿 fp_one 去写 swapped_id（现在对应的是 two）-> 409 file_changed
        r_bad = c2.put(f"/api/v1/files/{swapped_id}/edit", json={"expected_version": 1, "fingerprint": fp_one, "state": {"k": "one-v2"}})
        assert r_bad.status_code == 409 and r_bad.json()["error"]["details"]["reason"] == "file_changed"
        # 客户端按指纹查回正确的 file_id 再写 -> 200 成功
        found_id = c2.post("/api/v1/files/lookup", json={"fingerprints": [fp_one]}).json()["matches"][fp_one][0]["file_id"]
        assert found_id == file_id(env, "z_one.jpg")
        r_ok = c2.put(f"/api/v1/files/{found_id}/edit", json={"expected_version": 1, "fingerprint": fp_one, "state": {"k": "one-v2"}})
        assert r_ok.status_code == 200 and r_ok.json()["version"] == 2
        assert c2.get(f"/api/v1/files/{swapped_id}/edit").json()["state"] == {"k": "two"}


def test_fingerprint_wins_over_deleted_same_name_and_casefold_fallback(env):
    """评审 3：(1) 删旧文件后把同照片另一已修文件改名顶上，指纹匹配优先于已删高版本；(2) 原地改 EXIF 兼大小写改名仍能对上。"""
    c = env.client
    # 场景 1：DSC0001.dng (v3) 与 DSC0001-enhanced.dng (v1)
    make_photo(env.root / "p3/DSC0001.jpg", seed=120, taken="2024-07-02T10:00:00")
    (env.root / "p3/DSC0001.dng").write_bytes(b"ORIGINAL-DNG-CONTENT" * 100)
    (env.root / "p3/DSC0001-enhanced.dng").write_bytes(b"ENHANCED-DNG-CONTENT-LARGER" * 130)
    # 场景 2：DSC0002.ARW + DSC0002.JPG
    make_photo(env.root / "p4/DSC0002.JPG", seed=121, taken="2024-07-03T10:00:00")
    (env.root / "p4/DSC0002.ARW").write_bytes(b"RAW-DSC0002" * 100)
    env.index()

    f_dng, fp_dng = file_ref(env, "p3/DSC0001.dng")
    f_enh, fp_enh = file_ref(env, "p3/DSC0001-enhanced.dng")
    for v in range(3):
        c.put(f"/api/v1/files/{f_dng}/edit", json={
            "expected_version": v, "fingerprint": fp_dng, "state": {"src": f"old-dng-v{v + 1}"}, "summary": {"look": "OldDngLook"},
        })
    c.put(f"/api/v1/files/{f_enh}/edit", json={
        "expected_version": 0, "fingerprint": fp_enh, "state": {"src": "enhanced-v1"}, "summary": {"look": "EnhancedLook"},
    })
    seq_before = c.get("/api/v1/edits/changes?after=0").json()["latest_seq"]

    # 删掉原 DSC0001.dng，把 DSC0001-enhanced.dng 改名为 DSC0001.dng
    (env.root / "p3/DSC0001.dng").unlink()
    (env.root / "p3/DSC0001-enhanced.dng").rename(env.root / "p3/DSC0001.dng")
    env.index()

    new_f_dng = file_id(env, "p3/DSC0001.dng")
    got = c.get(f"/api/v1/files/{new_f_dng}/edit").json()
    assert got["version"] == 1 and got["state"] == {"src": "enhanced-v1"} and got["content_changed"] is False
    # 改名后 edits.relink 更新了 file_name 并发出新 seq，旧死记录保留但 live=0、不再进搜索或详情
    ch = c.get(f"/api/v1/edits/changes?after={seq_before}").json()["changes"]
    assert any(x["file_id"] == new_f_dng and x["file_name"] == "DSC0001.dng" and x["version"] == 1 for x in ch)
    assert c.get("/api/v1/photos", params={"q": "EnhancedLook"}).json()["total"] == 1
    assert c.get("/api/v1/photos", params={"q": "OldDngLook"}).json()["total"] == 0

    # 场景 2：编辑 DSC0002.JPG，然后原地改 EXIF 并改名为小写 DSC0002.jpg
    f_jpg, fp_jpg = file_ref(env, "p4/DSC0002.JPG")
    c.put(f"/api/v1/files/{f_jpg}/edit", json={
        "expected_version": 0, "fingerprint": fp_jpg, "state": {"src": "jpg-v1"}, "summary": {"look": "CaseFoldLook"},
    })
    (env.root / "p4/DSC0002.JPG").unlink()
    make_photo(env.root / "p4/DSC0002.jpg", seed=121, taken="2020-01-01T00:00:00", note="exif changed & lowercased")
    env.index()

    f_jpg_lower = file_id(env, "p4/DSC0002.jpg")
    p4_id = env.id("p4/DSC0002.jpg")
    got2 = c.get(f"/api/v1/files/{f_jpg_lower}/edit").json()
    assert got2["version"] == 1 and got2["state"] == {"src": "jpg-v1"} and got2["content_changed"] is True
    assert c.get(f"/api/v1/photos/{p4_id}").json()["edited"] is True
    assert [p["id"] for p in c.get("/api/v1/photos", params={"q": "CaseFoldLook"}).json()["photos"]] == [p4_id]


def test_removed_folder_changes_reemits_seq_on_reconnect_only(env, tmp_path):
    """评审 5：文件夹移除期间 changes 返回 file_id/photo_id 为 null；接回后分配新 seq 再通知一次；无变化扫描不重发。"""
    c = env.client
    extra = tmp_path / "removable"
    extra.mkdir()
    make_photo(extra / "trip.jpg", seed=130, taken="2024-07-05T10:00:00")
    fid_folder = folders.add(env.store, str(extra))
    env.index()

    f_trip, fp_trip = file_ref(env, "trip.jpg")
    r = c.put(f"/api/v1/files/{f_trip}/edit", json={"expected_version": 0, "fingerprint": fp_trip, "state": {"k": 1}})
    assert r.status_code == 200
    seq1 = r.json()["seq"]

    # 移除文件夹：客户端拉取 changes 收到 file_id=None, photo_id=None，游标推进到 seq1
    assert c.delete(f"/api/v1/folders/{fid_folder}").status_code == 204
    offline_page = c.get("/api/v1/edits/changes?after=0").json()
    assert len(offline_page["changes"]) == 1
    item = offline_page["changes"][0]
    assert item["seq"] == seq1 and item["file_id"] is None and item["photo_id"] is None
    assert offline_page["next_after"] == seq1

    # 重新加回文件夹并扫描：发出新 seq，客户端用 after=seq1 能收到重新绑定的 file_id 和 photo_id
    folders.add(env.store, str(extra))
    env.index()
    reconnected = c.get(f"/api/v1/edits/changes?after={seq1}").json()
    assert len(reconnected["changes"]) == 1
    rec_item = reconnected["changes"][0]
    assert rec_item["seq"] > seq1
    assert rec_item["file_id"] == file_id(env, "trip.jpg")
    assert rec_item["photo_id"] == env.id("trip.jpg")
    seq2 = reconnected["next_after"]

    # 再次无变化扫描：不再分配新 seq，且无变化的 relink 不写库
    env.index()
    noop = c.get(f"/api/v1/edits/changes?after={seq2}").json()
    assert noop["changes"] == [] and noop["latest_seq"] == seq2
    before_writes = env.store.conn.total_changes
    userdata.relink(env.store)
    assert env.store.conn.total_changes == before_writes


def test_survives_rebuild_move_rename_and_detects_content_change(env, tmp_path):
    c = env.client
    fid, fp = file_ref(env, "a/one.jpg")
    raw_state = {
        "exposure": 0.75,
        "unknown_future_node": {"curve": [0, 0.25, 1], "flag": True, "empty": None, "label": "未知参数"},
    }
    raw_unknown = {"ai_denoise_v9": {"strength": 0.42, "nested": ["a", "b"]}, "extra_int": 99}
    c.put(f"/api/v1/files/{fid}/edit", json={
        "expected_version": 0, "fingerprint": fp, "state": raw_state, "unknown_slices": raw_unknown,
        "summary": {"look": "Provia", "monochrome": False},
    })
    c.put(f"/api/v1/files/{fid}/edit", json={
        "expected_version": 1, "fingerprint": fp, "state": raw_state, "unknown_slices": raw_unknown,
        "summary": {"look": "Provia", "monochrome": False}, "save_snapshot": True,
    })

    # 换文件夹 + 改名 + 彻底重建 library.db
    other = tmp_path / "disk2"
    other.mkdir()
    folders.add(env.store, str(other))
    shutil.move(env.root / "a/one.jpg", other / "moved_renamed.jpg")
    env.rebuild()
    env.index()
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
    (f1, fp1), (f2, fp2), (f3, fp3) = file_ref(env, "a/one.jpg"), file_ref(env, "a/two.jpg"), file_ref(env, "b/three.jpg")
    # f1 已有编辑；f2 曾清除过（留下 tombstone）；f3 从未修过
    c.put(f"/api/v1/files/{f1}/edit", json={"expected_version": 0, "fingerprint": fp1, "state": {"keep": "server"}})
    c.delete(f"/api/v1/files/{f2}/edit?expected_version=0&fingerprint={fp2}")

    res = c.post("/api/v1/edits/import", json={"items": [
        {"file_id": f1, "fingerprint": fp1, "state": {"from": "import-1"}},
        {"file_id": f2, "fingerprint": fp2, "state": {"from": "import-2"}},
        {"file_id": f3, "fingerprint": fp3, "state": {"from": "import-3", "extra": [1, True]}, "unknown_slices": {"k": "v"},
         "summary": {"look": "Acros", "monochrome": True}},
        {"file_id": f3, "fingerprint": fp3, "state": {"from": "dup-in-same-batch"}},
        {"file_id": 999999, "fingerprint": "0000deadbeef", "state": {"from": "missing"}},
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
    assert len(matches[fp1]) == 1 and matches[fp1][0]["photo_id"] == main_pid and matches[fp1][0]["file_id"] == file_id(env, "a/one.jpg")
    assert len(matches[fp2]) == 1 and matches[fp2][0]["photo_id"] == env.id("a/two.jpg")


def test_edited_filter_auto_album_and_summary_search(env):
    c = env.client
    f1, fp1 = file_ref(env, "a/one.jpg")
    p1 = env.id("a/one.jpg")
    c.put(f"/api/v1/files/{f1}/edit", json={
        "expected_version": 0,
        "fingerprint": fp1,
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
    c.delete(f"/api/v1/files/{f1}/edit?expected_version=1&fingerprint={fp1}")
    assert c.get(f"/api/v1/albums/{aid}").json()["photos"] == 0
    assert c.get("/api/v1/photos", params={"q": "Acros"}).json()["total"] == 0


def test_library_uuid_persistence_backup_restore_and_v4_upgrade(env, tmp_path):
    c = env.client
    lib_id = c.get("/api/v1/library").json()["library_id"]
    assert isinstance(lib_id, str) and len(lib_id) >= 16

    fid, fp = file_ref(env, "a/one.jpg")
    c.put(f"/api/v1/files/{fid}/edit", json={"expected_version": 0, "fingerprint": fp, "state": {"exp": 0.4}, "summary": {"look": "Astia"}})
    snap_backup = userdata.backup(env.store.cfg)

    # 重建 library.db：长期图库编号不变
    env.rebuild()
    env.index()
    assert env.store.library_uuid() == lib_id

    # 清掉编辑再从备份恢复：图库编号和编辑都回来了
    edits.clear(env.store, file_id(env, "a/one.jpg"), 1, fp)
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
    assert env.store.library_uuid() == lib_id
    env.index()
    r, _ = edits.put(env.store, file_id(env, "a/one.jpg"), 0, fp, {"upgraded": True})
    assert r["version"] == 1 and r["state"] == {"upgraded": True}


def test_two_marks_where_newer_is_cleared_hides_stale_active_mark(env):
    c = env.client
    shutil.copy2(env.root / "a/one.jpg", env.root / "b/copy2.jpg")
    env.index()
    f_one, fp = file_ref(env, "a/one.jpg")
    f_copy = file_id(env, "b/copy2.jpg")
    c.put(f"/api/v1/files/{f_one}/edit", json={"expected_version": 0, "fingerprint": fp, "state": {"from": "old-active"}})
    c.put(f"/api/v1/files/{f_copy}/edit", json={"expected_version": 0, "fingerprint": fp, "state": {"from": "newer"}})
    c.delete(f"/api/v1/files/{f_copy}/edit?expected_version=1&fingerprint={fp}")  # v2 cleared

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
    fid, fp = file_ref(env, "a/one.jpg")
    assert c.get("/api/v1/files/999999/edit").status_code == 404
    assert c.put(f"/api/v1/files/{fid}/edit", json={"expected_version": -1, "fingerprint": fp, "state": {}}).status_code == 400
    assert c.put(f"/api/v1/files/{fid}/edit", json={"expected_version": 0, "fingerprint": fp, "state": [1, 2]}).status_code == 400
    assert c.put(f"/api/v1/files/{fid}/edit", json={"expected_version": 0, "fingerprint": fp, "state": {}, "summary": {"bogus": 1}}).status_code == 400
    assert c.get("/api/v1/edits/changes?after=-1").status_code == 400
    assert c.get("/api/v1/edits/changes?limit=0").status_code == 400
    assert c.post("/api/v1/files/lookup", json={"fingerprints": []}).status_code == 400
    assert c.post("/api/v1/edits/import", json={"items": []}).status_code == 400
    assert c.put(f"/api/v1/files/{fid}/edit", json={"expected_version": 0, "expected_epoch": "", "fingerprint": fp, "state": {}}).status_code == 400


def test_delete_query_param_validation(env):
    """可以改 1：DELETE 查询参数校验未知字段，save_snapshot 支持 true/false/1/0、非法值 400。"""
    c = env.client
    fid, fp = file_ref(env, "a/one.jpg")
    c.put(f"/api/v1/files/{fid}/edit", json={"expected_version": 0, "fingerprint": fp, "state": {"x": 1}})

    # 拼错或未知参数返回 400
    assert c.delete(f"/api/v1/files/{fid}/edit?expected_version=1&fingerprint={fp}&expected_epoc=old").status_code == 400
    # 非法布尔值返回 400
    assert c.delete(f"/api/v1/files/{fid}/edit?expected_version=1&fingerprint={fp}&save_snapshot=yes").status_code == 400
    # save_snapshot=1 正确保存快照
    r = c.delete(f"/api/v1/files/{fid}/edit?expected_version=1&fingerprint={fp}&save_snapshot=1")
    assert r.status_code == 200 and r.json()["snapshots"] == 1
    assert len(c.get(f"/api/v1/files/{fid}/edit/snapshots").json()["snapshots"]) == 1

    # save_snapshot=0 不增加快照
    c.put(f"/api/v1/files/{fid}/edit", json={"expected_version": 2, "fingerprint": fp, "state": {"x": 2}})
    r2 = c.delete(f"/api/v1/files/{fid}/edit?expected_version=3&fingerprint={fp}&save_snapshot=0")
    assert r2.status_code == 200 and r2.json()["snapshots"] == 1


def test_merged_marks_snapshots_capped_and_pruned_at_three(env):
    """可以改 2：双标记合流后，snapshots 计数与列表长度均不超过 3，再保存快照时跨标记一起裁到 3 份。"""
    c = env.client
    shutil.copy2(env.root / "a/one.jpg", env.root / "b/dup_snap.jpg")
    env.index()
    f_one, fp = file_ref(env, "a/one.jpg")
    f_dup = file_id(env, "b/dup_snap.jpg")

    # 两份标记各自存 2 份快照（共 4 份）
    for fid_cur in (f_one, f_dup):
        c.put(f"/api/v1/files/{fid_cur}/edit", json={"expected_version": 0, "fingerprint": fp, "state": {"s": 1}})
        c.put(f"/api/v1/files/{fid_cur}/edit", json={"expected_version": 1, "fingerprint": fp, "state": {"s": 2}, "save_snapshot": True})
        c.put(f"/api/v1/files/{fid_cur}/edit", json={"expected_version": 2, "fingerprint": fp, "state": {"s": 3}, "save_snapshot": True})

    # 删掉副本合并两份标记
    (env.root / "b/dup_snap.jpg").unlink()
    env.index()

    f_now = file_id(env, "a/one.jpg")
    got = c.get(f"/api/v1/files/{f_now}/edit").json()
    snaps = c.get(f"/api/v1/files/{f_now}/edit/snapshots").json()["snapshots"]
    assert got["snapshots"] == len(snaps) == 3

    # 再存一份快照：所有关联 edit_id 上的快照合并裁剪到只留 3 条
    c.post(f"/api/v1/files/{f_now}/edit/snapshots", json={"version": 3, "fingerprint": fp, "state": {"s": "extra"}})
    assert env.store.conn.execute("SELECT COUNT(*) FROM u.edit_snapshots").fetchone()[0] == 3
    assert c.get(f"/api/v1/files/{f_now}/edit").json()["snapshots"] == 3


def test_single_edit_payload_over_2mb_rejected(env):
    """可以改 3：单条 state + unknown_slices 超过 2 MB 返回 413。"""
    c = env.client
    fid, fp = file_ref(env, "a/one.jpg")
    c.put(f"/api/v1/files/{fid}/edit", json={"expected_version": 0, "fingerprint": fp, "state": {"ok": True}})

    big_state = {"mask": "x" * (1_500_000)}
    big_unk = {"extra": "y" * (700_000)}  # 合计 > 2 MB，但仍小于 app.py 的 4 MB 总请求体上限
    r_put = c.put(f"/api/v1/files/{fid}/edit", json={
        "expected_version": 1, "fingerprint": fp, "state": big_state, "unknown_slices": big_unk,
    })
    assert r_put.status_code == 413 and r_put.json()["error"]["code"] == "request_too_large"

    r_snap = c.post(f"/api/v1/files/{fid}/edit/snapshots", json={
        "version": 1, "fingerprint": fp, "state": big_state, "unknown_slices": big_unk,
    })
    assert r_snap.status_code == 413 and r_snap.json()["error"]["code"] == "request_too_large"

    f2, fp2 = file_ref(env, "a/two.jpg")
    r_imp = c.post("/api/v1/edits/import", json={"items": [{
        "file_id": f2, "fingerprint": fp2, "state": big_state, "unknown_slices": big_unk,
    }]})
    assert r_imp.status_code == 413 and r_imp.json()["error"]["code"] == "request_too_large"


def test_epoch_rotates_on_restore_and_user_db_recreate(env):
    c = env.client
    (f1, fp1), (f2, fp2) = file_ref(env, "a/one.jpg"), file_ref(env, "a/two.jpg")
    # 改几次 -> 备份
    r1 = c.put(f"/api/v1/files/{f1}/edit", json={"expected_version": 0, "fingerprint": fp1, "state": {"step": 1}}).json()
    e1 = r1["epoch"]
    r2 = c.put(f"/api/v1/files/{f1}/edit", json={"expected_version": 1, "expected_epoch": e1, "fingerprint": fp1, "state": {"step": 2}}).json()
    assert r2["version"] == 2 and r2["seq"] == 2 and r2["epoch"] == e1
    bak = userdata.backup(env.store.cfg)

    # 备份后再改 3 次：客户端同步游标推进到 after=5、epoch=e1
    c.put(f"/api/v1/files/{f1}/edit", json={"expected_version": 2, "expected_epoch": e1, "fingerprint": fp1, "state": {"step": 3}})
    c.put(f"/api/v1/files/{f1}/edit", json={"expected_version": 3, "expected_epoch": e1, "fingerprint": fp1, "state": {"step": 4}})
    c.put(f"/api/v1/files/{f2}/edit", json={"expected_version": 0, "expected_epoch": e1, "fingerprint": fp2, "state": {"step": 5}})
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
        # 恢复后服务端发生一次新修改：version=3
        post = c2.put(f"/api/v1/files/{f1_new}/edit", json={"expected_version": 2, "fingerprint": fp1, "state": {"step": "after-restore"}}).json()
        e2 = post["epoch"]
        assert e2 != e1 and post["version"] == 3

        # 带旧游标 after=5 问服务端：changes 为空，但返回的新 epoch 提醒客户端重拉
        poll = c2.get(f"/api/v1/edits/changes?after={client_after}").json()
        assert poll["changes"] == [] and poll["epoch"] == e2 and poll["epoch"] != client_epoch
        resync = c2.get("/api/v1/edits/changes?after=0").json()
        assert resync["epoch"] == e2
        assert [x["state"] for x in resync["changes"]] == [{"step": "after-restore"}]

        # 客户端哪怕版本号碰巧对得上（expected_version=3），带旧 epoch 写或清除都会 409 并说明原因
        bad_put = c2.put(f"/api/v1/files/{f1_new}/edit", json={
            "expected_version": 3, "expected_epoch": client_epoch, "fingerprint": fp1, "state": {"step": "stale-client"},
        })
        assert bad_put.status_code == 409
        d = bad_put.json()["error"]["details"]
        assert d["reason"] == "epoch_changed" and d["epoch"] == e2 and d["current"]["state"] == {"step": "after-restore"}

        bad_del = c2.delete(f"/api/v1/files/{f1_new}/edit?expected_version=3&expected_epoch={client_epoch}&fingerprint={fp1}")
        assert bad_del.status_code == 409 and bad_del.json()["error"]["details"]["reason"] == "epoch_changed"

    # 整个 user.db 丢失重建后，也会产生全新的 epoch
    env.store.close()
    for suffix in ("", "-wal", "-shm"):
        env.store.cfg.user_db.with_name(env.store.cfg.user_db.name + suffix).unlink(missing_ok=True)
    env.store = Store(env.store.cfg)
    assert env.store.edits_epoch() not in (e1, e2)


def test_four_surfaces_stay_consistent(env, tmp_path):
    """评审 4：筛选（?edited=）、详情（/photos/{id}）、搜索（?q=）、单文件编辑（/files/{id}/edit）四处口径完全一致。"""
    c = env.client
    # 1. 多文件照片 m1：RAW 清除、JPEG 留着 -> 已修（只搜到 JPEG 的外观，搜不到 RAW 的）
    make_photo(env.root / "m1/mix.jpg", seed=101, taken="2024-08-01T10:00:00")
    (env.root / "m1/mix.arw").write_bytes(b"RAW-M1" * 100)
    # 2. 多文件照片 m2：RAW 和 JPEG 全清除 -> 未修
    make_photo(env.root / "m2/clean.jpg", seed=102, taken="2024-08-02T10:00:00")
    (env.root / "m2/clean.arw").write_bytes(b"RAW-M2" * 100)
    # 3. 评审 4-1：跨标记“改名 + 原地改 EXIF”组合，较新标记已清除 -> 四处都算未修
    #    a/one.jpg 在 mark_1 修到 v1，后被原地改 EXIF 成 fp_2；另一副本 dup.jpg (fp_2) 在 mark_2 修后清到 v2 再删掉
    # 4. 评审 4-2：多文件照片 m5 (IMG01.arw + IMG01.jpg)，只修 .arw（黑白），随后删掉 .arw -> 不留幽灵已修；拷回后自动恢复
    make_photo(env.root / "m5/IMG01.jpg", seed=105, taken="2024-08-05T10:00:00")
    (env.root / "m5/IMG01.arw").write_bytes(b"RAW-M5-GHOST" * 100)
    # 5. 两份标记（旧的已清 v1 + 新的未清 v2）-> 已修
    (env.root / "m4").mkdir()
    shutil.copy2(env.root / "a/two.jpg", env.root / "m4/dup_active.jpg")
    env.index()

    # m1: RAW 清、JPEG 留
    f_m1_raw, fp_m1_raw = file_ref(env, "m1/mix.arw")
    f_m1_jpg, fp_m1_jpg = file_ref(env, "m1/mix.jpg")
    c.put(f"/api/v1/files/{f_m1_raw}/edit", json={"expected_version": 0, "fingerprint": fp_m1_raw, "state": {"a": 1}, "summary": {"look": "RawGoneLook"}})
    c.delete(f"/api/v1/files/{f_m1_raw}/edit?expected_version=1&fingerprint={fp_m1_raw}")
    c.put(f"/api/v1/files/{f_m1_jpg}/edit", json={"expected_version": 0, "fingerprint": fp_m1_jpg, "state": {"b": 2}, "summary": {"look": "JpgLiveLook"}})

    # m2: 全清
    for rel in ("m2/clean.arw", "m2/clean.jpg"):
        f_cur, fp_cur = file_ref(env, rel)
        c.put(f"/api/v1/files/{f_cur}/edit", json={"expected_version": 0, "fingerprint": fp_cur, "state": {"a": 1}, "summary": {"look": "CleanGone"}})
        c.delete(f"/api/v1/files/{f_cur}/edit?expected_version=1&fingerprint={fp_cur}")

    # 评审 4-1：a/one.jpg 先在 mark_1 修成 v1，然后原地改 EXIF，把改后的内容复制到 dup.jpg 在 mark_2 修后清除成 v2 再删掉 dup.jpg
    f_one, fp_one_old = file_ref(env, "a/one.jpg")
    c.put(f"/api/v1/files/{f_one}/edit", json={"expected_version": 0, "fingerprint": fp_one_old, "state": {"old": 1}, "summary": {"look": "StaleExifLook"}})
    make_photo(env.root / "a/one.jpg", seed=10, taken="2020-01-01T00:00:00", note="exif changed for review 4-1")
    (env.root / "m3").mkdir()
    shutil.copy2(env.root / "a/one.jpg", env.root / "m3/dup.jpg")
    env.index()
    f_dup, fp_one_new = file_ref(env, "m3/dup.jpg")
    c.put(f"/api/v1/files/{f_dup}/edit", json={"expected_version": 0, "fingerprint": fp_one_new, "state": {"new": 1}})
    c.delete(f"/api/v1/files/{f_dup}/edit?expected_version=1&fingerprint={fp_one_new}")
    (env.root / "m3/dup.jpg").unlink()

    # 评审 4-2：m5 只修 .arw（黑白），然后把 .arw 移走（删掉）
    f_m5_raw, fp_m5_raw = file_ref(env, "m5/IMG01.arw")
    c.put(f"/api/v1/files/{f_m5_raw}/edit", json={
        "expected_version": 0, "fingerprint": fp_m5_raw, "state": {"bw": True}, "summary": {"look": "GhostArwLook", "monochrome": True},
    })
    arw_backup = tmp_path / "IMG01.arw"
    shutil.move(env.root / "m5/IMG01.arw", arw_backup)

    # a/two.jpg 清成 v1，m4 写到 v2 再删 m4
    f_two, fp_two = file_ref(env, "a/two.jpg")
    f_m4 = file_id(env, "m4/dup_active.jpg")
    c.delete(f"/api/v1/files/{f_two}/edit?expected_version=0&fingerprint={fp_two}")
    c.put(f"/api/v1/files/{f_m4}/edit", json={"expected_version": 0, "fingerprint": fp_two, "state": {"v": 1}})
    c.put(f"/api/v1/files/{f_m4}/edit", json={"expected_version": 1, "fingerprint": fp_two, "state": {"v": 2}, "summary": {"look": "ActiveV2Look"}})
    (env.root / "m4/dup_active.jpg").unlink()

    env.index()

    def assert_all_surfaces_agree(expected_edited: dict[str, bool]):
        all_photos = c.get("/api/v1/photos?include_copies=true&limit=100").json()["photos"]
        edited_true = {p["id"] for p in c.get("/api/v1/photos?include_copies=true&edited=true&limit=100").json()["photos"]}
        edited_false = {p["id"] for p in c.get("/api/v1/photos?include_copies=true&edited=false&limit=100").json()["photos"]}
        assert len(all_photos) == len(expected_edited)
        for item in all_photos:
            pid = item["id"]
            detail = c.get(f"/api/v1/photos/{pid}").json()
            # 用每个现存文件的 GET /files/{id}/edit 聚合该照片是否已修
            live_from_files = []
            for f in detail["files"]:
                ed = c.get(f"/api/v1/files/{f['id']}/edit").json()
                if ed["version"] > 0 and not ed["cleared"]:
                    live_from_files.append(f["id"])
            want = bool(live_from_files)
            assert item["edited"] == detail["edited"] == (pid in edited_true) == (pid not in edited_false) == want
            assert {e["file_id"] for e in detail["edits"]} == set(live_from_files)
        for rel, want in expected_edited.items():
            assert (env.id(rel) in edited_true) is want, f"{rel} 预期 edited={want}"

    assert_all_surfaces_agree({
        "m1/mix.jpg": True,
        "m2/clean.jpg": False,
        "a/one.jpg": False,
        "m5/IMG01.jpg": False,
        "a/two.jpg": True,
        "b/three.jpg": False,
    })
    # 搜索结果同样与 live=1 一致
    assert [p["id"] for p in c.get("/api/v1/photos", params={"q": "JpgLiveLook"}).json()["photos"]] == [env.id("m1/mix.jpg")]
    assert [p["id"] for p in c.get("/api/v1/photos", params={"q": "ActiveV2Look"}).json()["photos"]] == [env.id("a/two.jpg")]
    for hidden_q in ("RawGoneLook", "CleanGone", "StaleExifLook", "GhostArwLook", "黑白"):
        assert c.get("/api/v1/photos", params={"q": hidden_q}).json()["total"] == 0, f"{hidden_q} 不应被搜到"

    # 把删掉的 IMG01.arw 拷回磁盘并重扫：原编辑自动恢复，四处同步变成已修、可搜到
    shutil.copy2(arw_backup, env.root / "m5/IMG01.arw")
    env.index()
    assert_all_surfaces_agree({
        "m1/mix.jpg": True,
        "m2/clean.jpg": False,
        "a/one.jpg": False,
        "m5/IMG01.jpg": True,
        "a/two.jpg": True,
        "b/three.jpg": False,
    })
    assert [p["id"] for p in c.get("/api/v1/photos", params={"q": "GhostArwLook"}).json()["photos"]] == [env.id("m5/IMG01.jpg")]
    assert [p["id"] for p in c.get("/api/v1/photos", params={"q": "黑白"}).json()["photos"]] == [env.id("m5/IMG01.jpg")]
