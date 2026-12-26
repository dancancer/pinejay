"""RawLab 编辑参数存储（按 32 位指纹主键）、previous 提示、连拍展示、增量同步与备份升级测试。"""
import shutil
import sqlite3

import pytest
from PIL import Image

from pinejay import content, edits, folders, scan, similar, userdata
from pinejay.store import Store, USER_VERSION

from .conftest import client_for, make_photo

ZERO_FP = "0" * 32
OTHER_FP = "a1b2c3d4e5f60718293a4b5c6d7e8f90"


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
    """读写、两边同时改冲突（409）、快照上限 3 份与格式校验。"""
    c = env.client
    fid, fp = file_id(env, "a/one.jpg"), file_fp(env, "a/one.jpg")
    empty = c.get(f"/api/v1/files/{fid}/edit").json()
    assert empty["version"] == 0 and empty["cleared"] is False and empty["state"] is None
    assert empty["fingerprint"] == fp and empty["previous"] is None
    assert "content_changed" not in empty and "file_fingerprint" not in empty

    # 未建档的合法指纹查快照返回空列表；没有编辑记录不能直接 POST 快照（404）
    assert c.get(f"/api/v1/edits/{ZERO_FP}/snapshots").json() == {"snapshots": []}
    assert c.post(f"/api/v1/edits/{ZERO_FP}/snapshots", json={"version": 1, "state": {}}).status_code == 404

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

    # 机器 B 拿过期版本号 0 写入：409 返回当前版本 v1，不改动原数据
    r_conflict = c.put(f"/api/v1/edits/{fp}", json={"expected_version": 0, "state": {"exposure": -0.3}})
    assert r_conflict.status_code == 409
    err = r_conflict.json()["error"]
    assert err["code"] == "conflict" and err["details"]["reason"] == "version_mismatch"
    assert err["details"]["current"]["version"] == 1 and err["details"]["current"]["state"] == {"exposure": 0.5, "look": "chrome"}

    # 方式 1：把本地冲突版本存为快照；方式 2：覆盖时 save_snapshot=True，超过 3 份裁掉最旧的
    snap1_id = c.post(f"/api/v1/edits/{fp}/snapshots", json={
        "version": 1, "state": {"exposure": -0.3}, "unknown_slices": {"x": [1, 2]}, "summary": {"look": "Acros", "monochrome": True},
    }).json()["id"]
    for step in range(1, 5):
        res = c.put(f"/api/v1/edits/{fp}", json={
            "expected_version": step, "state": {"exposure": step + 0.1}, "unknown_slices": {"step": step}, "save_snapshot": True,
        })
        assert res.status_code == 200 and res.json()["version"] == step + 1

    snaps = c.get(f"/api/v1/edits/{fp}/snapshots").json()["snapshots"]
    assert [s["version"] for s in snaps] == [4, 3, 2]
    assert c.get(f"/api/v1/edits/{fp}/snapshots/{snap1_id}").status_code == 404
    full_snap = c.get(f"/api/v1/edits/{fp}/snapshots/{snaps[0]['id']}").json()
    assert full_snap["fingerprint"] == fp and full_snap["version"] == 4 and full_snap["state"] == {"exposure": 3.1}
    assert c.get(f"/api/v1/edits/{file_fp(env, 'a/two.jpg')}/snapshots/{snaps[0]['id']}").status_code == 404


def test_clear_tombstone_rewrite_and_delete_query_params(env):
    c = env.client
    fp, pid = file_fp(env, "a/one.jpg"), env.id("a/one.jpg")
    c.put(f"/api/v1/edits/{fp}", json={"expected_version": 0, "state": {"exposure": 1.0}, "summary": {"look": "TempLook"}})

    assert c.delete(f"/api/v1/edits/{fp}?expected_version=1&expected_epoc=x").status_code == 400
    assert c.delete(f"/api/v1/edits/{fp}?expected_version=1&save_snapshot=yes").status_code == 400
    assert c.delete(f"/api/v1/edits/{fp}?expected_version=0").status_code == 409

    cleared = c.delete(f"/api/v1/edits/{fp}?expected_version=1&save_snapshot=1")
    assert cleared.status_code == 200
    body = cleared.json()
    assert body["version"] == 2 and body["seq"] == 2 and body["cleared"] is True and body["snapshots"] == 1
    assert c.get(f"/api/v1/photos/{pid}").json()["edited"] is False
    assert c.get("/api/v1/photos?edited=true").json()["total"] == 0
    assert c.get("/api/v1/photos", params={"q": "TempLook"}).json()["total"] == 0

    stale = c.put(f"/api/v1/edits/{fp}", json={"expected_version": 1, "state": {"exposure": 2.0}})
    assert stale.status_code == 409 and stale.json()["error"]["details"]["current"]["cleared"] is True

    rewritten = c.put(f"/api/v1/edits/{fp}", json={"expected_version": 2, "state": {"exposure": 2.0}, "summary": {"look": "Velvia"}})
    assert rewritten.status_code == 200 and rewritten.json()["version"] == 3 and rewritten.json()["cleared"] is False
    assert c.get(f"/api/v1/photos/{pid}").json()["edited"] is True

    cleared2 = c.request("DELETE", f"/api/v1/edits/{fp}?save_snapshot=0", json={"expected_version": 3})
    assert cleared2.status_code == 200 and cleared2.json()["version"] == 4 and cleared2.json()["snapshots"] == 1


def test_cleared_location_never_leaks_previous_and_dismiss_flow(env, tmp_path):
    """评审 1：清除过的旧位置改内容不给 previous、不返回死指纹；有 previous 时可沿用或 DELETE 新指纹关闭提示。"""
    c = env.client
    # 1. a/one.jpg 修过又清除 -> 原地改 EXIF -> GET /files/{id}/edit 返回新指纹、version=0、previous=None
    fp1 = file_fp(env, "a/one.jpg")
    c.put(f"/api/v1/edits/{fp1}", json={"expected_version": 0, "state": {"old": 1}})
    c.delete(f"/api/v1/edits/{fp1}?expected_version=1")
    make_photo(env.root / "a/one.jpg", seed=10, taken="2020-01-01T00:00:00", note="exif changed after clear")
    env.index()
    f1_new, fp1_new = file_id(env, "a/one.jpg"), file_fp(env, "a/one.jpg")
    assert fp1_new != fp1
    got = c.get(f"/api/v1/files/{f1_new}/edit").json()
    assert got["fingerprint"] == fp1_new and got["version"] == 0 and got["cleared"] is False and got["previous"] is None
    # 按返回的 fingerprint 和 version=0 直接写到新指纹，不会写到死指纹上
    saved = c.put(f"/api/v1/edits/{got['fingerprint']}", json={"expected_version": got["version"], "state": {"fresh": True}})
    assert saved.status_code == 200 and saved.json()["fingerprint"] == fp1_new and len(saved.json()["files"]) == 1

    # 2. a/two.jpg 未清除的编辑 -> 原地改 EXIF（兼大小写改名）-> 给出 previous 提示
    fp2_old = file_fp(env, "a/two.jpg")
    orig_two = tmp_path / "two_orig.jpg"
    shutil.copy2(env.root / "a/two.jpg", orig_two)
    c.put(f"/api/v1/edits/{fp2_old}", json={"expected_version": 0, "state": {"exp": 0.6}, "unknown_slices": {"k": 1}, "summary": {"look": "OldTwo"}})
    (env.root / "a/two.jpg").unlink()
    make_photo(env.root / "a/TWO.JPG", seed=11, taken="2020-02-02T00:00:00", note="exif changed & case renamed")
    env.index()
    f2_new, fp2_new = file_id(env, "a/TWO.JPG"), file_fp(env, "a/TWO.JPG")
    # 筛选、详情、搜索只认指纹相同，所以改内容后尚未沿用前不算已修
    assert c.get(f"/api/v1/photos/{env.id('a/TWO.JPG')}").json()["edited"] is False
    assert c.get("/api/v1/photos", params={"q": "OldTwo"}).json()["total"] == 0
    # 但 GET /files/{id}/edit 在 previous 里给出旧编辑供 RawLab 询问用户
    hint = c.get(f"/api/v1/files/{f2_new}/edit").json()
    assert hint["fingerprint"] == fp2_new and hint["version"] == 0 and hint["previous"] is not None
    assert hint["previous"]["fingerprint"] == fp2_old and hint["previous"]["state"] == {"exp": 0.6} and hint["previous"]["unknown_slices"] == {"k": 1}

    # 用户选不沿用：客户端往新指纹 DELETE（expected_version=0），以后不再提示
    assert c.delete(f"/api/v1/edits/{fp2_new}?expected_version=0").status_code == 200
    after_dismiss = c.get(f"/api/v1/files/{f2_new}/edit").json()
    assert after_dismiss["fingerprint"] == fp2_new and after_dismiss["cleared"] is True and after_dismiss["previous"] is None

    # 旧文件日后拷回：按指纹自动接回原编辑
    shutil.copy2(orig_two, env.root / "restored_two.jpg")
    env.index()
    restored = c.get(f"/api/v1/files/{file_id(env, 'restored_two.jpg')}/edit").json()
    assert restored["fingerprint"] == fp2_old and restored["version"] == 1 and restored["state"] == {"exp": 0.6}


def test_offline_drive_never_steals_location_on_inplace_edit(env, tmp_path):
    """评审 2：冷备移动硬盘 offline 期间主盘原地改 EXIF，sync_locations 不把位置改去离线盘；移除离线盘后仍保留 previous 提示。"""
    c = env.client
    ext = tmp_path / "cold_backup"
    ext.mkdir()
    shutil.copy2(env.root / "a/one.jpg", ext / "one_bak.jpg")
    ext_folder_id = folders.add(env.store, str(ext))
    env.index()

    fp1 = file_fp(env, "a/one.jpg")
    c.put(f"/api/v1/edits/{fp1}", json={"expected_version": 0, "state": {"look": "wedding"}, "summary": {"look": "WeddingLook"}})
    assert env.store.conn.execute("SELECT folder_id, rel_path FROM u.edits WHERE fingerprint=?", (fp1,)).fetchone()[:] == (env.folder_id, "a/one.jpg")

    # 拔掉冷备移动硬盘：文件夹变为 offline，但 files 保留旧记录
    aside = tmp_path / "cold_backup_unplugged"
    ext.rename(aside)
    env.index()
    assert env.store.conn.execute("SELECT status FROM folder_state WHERE folder_id=?", (ext_folder_id,)).fetchone()[0] == "offline"

    # 主盘原地改 EXIF 并重扫：sync_locations 不能把位置挪去离线盘
    make_photo(env.root / "a/one.jpg", seed=10, taken="2020-03-03T00:00:00", note="gps added on main drive")
    env.index()
    assert env.store.conn.execute("SELECT folder_id, rel_path FROM u.edits WHERE fingerprint=?", (fp1,)).fetchone()[:] == (env.folder_id, "a/one.jpg")

    # 此时主盘 a/one.jpg 拿到 previous 提示；就算把离线文件夹整个移除，提示依然在
    f1, fp2 = file_id(env, "a/one.jpg"), file_fp(env, "a/one.jpg")
    assert c.get(f"/api/v1/files/{f1}/edit").json()["previous"]["fingerprint"] == fp1
    assert c.delete(f"/api/v1/folders/{ext_folder_id}").status_code == 204
    got = c.get(f"/api/v1/files/{f1}/edit").json()
    assert got["fingerprint"] == fp2 and got["version"] == 0 and got["previous"]["fingerprint"] == fp1

    # 用户选沿用：往新指纹 PUT（expected_version=0），位置归给新记录
    assert c.put(f"/api/v1/edits/{fp2}", json={"expected_version": 0, "state": got["previous"]["state"]}).status_code == 200
    assert c.get(f"/api/v1/files/{f1}/edit").json()["previous"] is None
    assert env.store.conn.execute("SELECT folder_id, rel_path FROM u.edits WHERE fingerprint=?", (fp1,)).fetchone()[:] == (None, None)


def test_moved_or_renamed_existing_file_gets_no_previous_hint(env):
    """评审 3：删掉已修照片后把库里另一张未修照片改名/搬来顶替，contents.gone_at 不为空，既不算已修也不给 previous 提示。"""
    c = env.client
    # 1. 跨照片：删掉已修的 a/one.jpg，把未修的 a/two.jpg 改名为 a/one.jpg
    fp_one = file_fp(env, "a/one.jpg")
    c.put(f"/api/v1/edits/{fp_one}", json={"expected_version": 0, "state": {"bw": True}, "summary": {"look": "AliceAcros", "monochrome": True}})
    (env.root / "a/one.jpg").unlink()
    (env.root / "a/two.jpg").rename(env.root / "a/one.jpg")
    env.index()

    got = c.get(f"/api/v1/files/{file_id(env, 'a/one.jpg')}/edit").json()
    assert got["version"] == 0 and got["previous"] is None
    assert c.get(f"/api/v1/photos/{env.id('a/one.jpg')}").json()["edited"] is False
    assert c.get("/api/v1/photos", params={"q": "AliceAcros"}).json()["total"] == 0

    # 2. 同照片多文件：删掉已修的 DSC0001.dng，把未修的 DSC0001-enhanced.dng 改名为 DSC0001.dng
    make_photo(env.root / "p3/DSC0001.jpg", seed=120, taken="2024-07-02T10:00:00")
    (env.root / "p3/DSC0001.dng").write_bytes(b"ORIGINAL-DNG-CONTENT" * 100)
    (env.root / "p3/DSC0001-enhanced.dng").write_bytes(b"ENHANCED-DNG-CONTENT-LARGER" * 130)
    env.index()
    fp_dng = file_fp(env, "p3/DSC0001.dng")
    c.put(f"/api/v1/edits/{fp_dng}", json={"expected_version": 0, "state": {"old_dng": True}})
    (env.root / "p3/DSC0001.dng").unlink()
    (env.root / "p3/DSC0001-enhanced.dng").rename(env.root / "p3/DSC0001.dng")
    env.index()

    got_dng = c.get(f"/api/v1/files/{file_id(env, 'p3/DSC0001.dng')}/edit").json()
    assert got_dng["version"] == 0 and got_dng["previous"] is None
    assert c.get(f"/api/v1/photos/{env.id('p3/DSC0001.jpg')}").json()["edited"] is False


def test_write_and_import_before_identify_plus_lookup_pending(env):
    """评审 4：文件刚扫入库还没算指纹（content_id IS NULL）时，PUT/DELETE/import 直接存，lookup 返回 pending；算完指纹后自动接上。"""
    c = env.client
    # 写入新照片，只跑 scan.run 不跑 identify（模拟后台正在算预览期间）
    new_path = env.root / "fresh/unidentified.jpg"
    make_photo(new_path, seed=150, taken="2024-09-01T10:00:00")
    folder_row = env.store.conn.execute("SELECT * FROM u.folders WHERE id=?", (env.folder_id,)).fetchone()
    scan.run(env.store, folder_row)

    new_fid = file_id(env, "fresh/unidentified.jpg")
    assert env.store.conn.execute("SELECT content_id FROM files WHERE id=?", (new_fid,)).fetchone()[0] is None
    disk_fp = content.fingerprint(new_path)

    # POST /files/lookup 告知 pending=1，提醒客户端稍后再查
    lk = c.post("/api/v1/files/lookup", json={"fingerprints": [disk_fp]}).json()
    assert lk["matches"][disk_fp] == [] and lk["pending"] == 1

    # GET /files/{id}/edit 当场算出指纹，紧接着 PUT /edits/{fp} 直接 200 成功（不再 404！）
    got = c.get(f"/api/v1/files/{new_fid}/edit").json()
    assert got["fingerprint"] == disk_fp and got["version"] == 0
    saved = c.put(f"/api/v1/edits/{disk_fp}", json={"expected_version": 0, "state": {"early": True}, "summary": {"look": "EarlyLook"}})
    assert saved.status_code == 200 and saved.json()["files"] == [] and saved.json()["version"] == 1

    # 库里尚未见过的合法指纹同样允许 DELETE 和 import；格式不对（非 32 位小写十六进制）一律 400
    assert c.delete(f"/api/v1/edits/{OTHER_FP}?expected_version=0").status_code == 200
    imp = c.post("/api/v1/edits/import", json={"items": [{"fingerprint": ZERO_FP, "state": {"pre": 1}}]})
    assert imp.status_code == 200 and [x["fingerprint"] for x in imp.json()["imported"]] == [ZERO_FP]
    for bad_fp in ("not-hex", "0000deadbeef", "A" * 32, "g" * 32):
        assert c.put(f"/api/v1/edits/{bad_fp}", json={"expected_version": 0, "state": {}}).status_code == 400
        assert c.delete(f"/api/v1/edits/{bad_fp}?expected_version=0").status_code == 400
        assert c.post("/api/v1/edits/import", json={"items": [{"fingerprint": bad_fp, "state": {}}]}).status_code == 400
        assert c.post("/api/v1/files/lookup", json={"fingerprints": [bad_fp]}).status_code == 400

    # 后台跑完 identify/derive 后：pending 归 0，lookup 命中，筛选和搜索自动对上刚才保存的编辑
    env.index()
    lk2 = c.post("/api/v1/files/lookup", json={"fingerprints": [disk_fp]}).json()
    assert lk2["pending"] == 0 and len(lk2["matches"][disk_fp]) == 1 and lk2["matches"][disk_fp][0]["file_id"] == new_fid
    pid = env.id("fresh/unidentified.jpg")
    assert c.get(f"/api/v1/photos/{pid}").json()["edited"] is True
    assert [p["id"] for p in c.get("/api/v1/photos?edited=true").json()["photos"]] == [pid]
    assert [p["id"] for p in c.get("/api/v1/photos", params={"q": "EarlyLook"}).json()["photos"]] == [pid]


def test_burst_and_small_edited_photos_shown_and_promoted_to_cover(env):
    """评审 5：连拍非封面与收拢压缩图修过后立即可见、可搜、进自动相册，整理后优先提为连拍封面；完全重复副本仍只显一份。"""
    c = env.client
    # 同一台相机 3 秒内连拍 3 张（画面一致 -> 收成一叠连拍）
    for i in range(3):
        make_photo(env.root / f"burst/B{i + 1}.jpg", seed=77, taken=f"2024-06-10T12:00:0{i}",
                   make="Sony", model="ILCE-7M4", note=f"shot-{i}")
    # 再造一张无相机信息的压缩小图（会被归为 like_kind='small'）
    small_path = env.root / "chat/B1_small.jpg"
    small_path.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(env.root / "burst/B1.jpg") as im:
        im.resize((im.width // 2, im.height // 2)).save(small_path, "JPEG", quality=80)
    # 再造一份完全相同的重复副本（copy_of IS NOT NULL），验证不重复显示两份
    shutil.copy2(env.root / "a/one.jpg", env.root / "b/one_dup.jpg")
    env.index()

    burst_ids = [env.id(f"burst/B{i + 1}.jpg") for i in range(3)]
    burst_rows = {r["id"]: r for r in env.store.conn.execute(
        f"SELECT id, like_of, like_kind FROM photos WHERE id IN ({','.join('?' * 3)})", burst_ids)}
    cover_id = next(i for i, r in burst_rows.items() if r["like_of"] is None)
    non_cover_id = next(i for i, r in burst_rows.items() if r["like_of"] == cover_id and r["like_kind"] == "burst")
    non_cover_rel = env.store.conn.execute("SELECT rel_path FROM files WHERE photo_id=?", (non_cover_id,)).fetchone()[0]
    small_id = env.id("chat/B1_small.jpg")
    assert env.store.conn.execute("SELECT like_kind FROM photos WHERE id=?", (small_id,)).fetchone()[0] == "small"

    # 修连拍里非封面那张（不打星标！）
    fp_burst = file_fp(env, non_cover_rel)
    c.put(f"/api/v1/edits/{fp_burst}", json={"expected_version": 0, "state": {"bw": True}, "summary": {"look": "BurstAcros", "monochrome": True}})

    # 立刻（甚至不用重跑 similar.refresh）在筛选、时间线、搜索、自动相册与首页全部可见
    assert [p["id"] for p in c.get("/api/v1/photos?edited=true").json()["photos"]] == [non_cover_id]
    assert c.get("/api/v1/photos/timeline?edited=true").json()["total"] == 1
    assert [p["id"] for p in c.get("/api/v1/photos", params={"q": "BurstAcros"}).json()["photos"]] == [non_cover_id]
    alb = c.post("/api/v1/albums", json={"title": "连拍精修", "filters": {"edited": True}}).json()
    assert alb["photos"] == 1
    assert non_cover_id in [p["id"] for p in c.get("/api/v1/photos?limit=50").json()["photos"]]

    # 重跑 similar.refresh 后，修过的那张被提为连拍封面
    similar.refresh(env.store)
    after_rows = {r["id"]: r for r in env.store.conn.execute(
        f"SELECT id, like_of, like_kind FROM photos WHERE id IN ({','.join('?' * 3)})", burst_ids)}
    assert after_rows[non_cover_id]["like_of"] is None
    assert all(after_rows[i]["like_of"] == non_cover_id for i in burst_ids if i != non_cover_id)

    # 修压缩小图（like_kind='small', copy_of IS NULL）：同样可见
    fp_small = file_fp(env, "chat/B1_small.jpg")
    c.put(f"/api/v1/edits/{fp_small}", json={"expected_version": 0, "state": {"s": 1}, "summary": {"look": "SmallLook"}})
    assert {p["id"] for p in c.get("/api/v1/photos?edited=true").json()["photos"]} == {non_cover_id, small_id}

    # 修有完全重复副本的照片：默认列表与 edited=true 只显示主照片一份，不重复列出两份
    fp_one = file_fp(env, "a/one.jpg")
    c.put(f"/api/v1/edits/{fp_one}", json={"expected_version": 0, "state": {"o": 1}})
    assert {p["id"] for p in c.get("/api/v1/photos?edited=true").json()["photos"]} == {non_cover_id, small_id, env.id("a/one.jpg")}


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
    assert [x["seq"] for x in p1["changes"]] == [1, 2] and p1["has_more"] is True

    c.put(f"/api/v1/edits/{fps[0]}", json={"expected_version": 1, "state": {"n": 100}})
    c.delete(f"/api/v1/edits/{fps[1]}?expected_version=1")
    c.put(f"/api/v1/edits/{fps[3]}", json={"expected_version": 1, "state": {"n": 400}})
    c.put(f"/api/v1/edits/{fp6}", json={"expected_version": 0, "state": {"n": 600}})

    seen_seqs = [x["seq"] for x in p1["changes"]]
    latest = {x["fingerprint"]: x for x in p1["changes"]}
    after = p1["next_after"]
    while True:
        page = c.get(f"/api/v1/edits/changes?after={after}&limit=2").json()
        for item in page["changes"]:
            seen_seqs.append(item["seq"])
            latest[item["fingerprint"]] = item
        after = page["next_after"]
        if not page["has_more"]:
            assert after == page["latest_seq"] == 9
            break

    assert seen_seqs == [1, 2, 3, 5, 6, 7, 8, 9]
    assert latest[fps[0]]["state"] == {"n": 100} and latest[fps[1]]["cleared"] is True and latest[fp6]["state"] == {"n": 600}


def test_raw_jpeg_and_enhanced_dng_independent_edits(env):
    c = env.client
    make_photo(env.root / "pair/DSC0001.jpg", seed=80, taken="2024-07-01T10:00:00")
    (env.root / "pair/DSC0001.arw").write_bytes(b"RAW-DATA" * 100)
    (env.root / "pair/DSC0001-已增强-降噪.dng").write_bytes(b"ENHANCED-DNG" * 120)
    env.index()

    pid = env.id("pair/DSC0001.jpg")
    by_name = {f["name"]: f for f in c.get(f"/api/v1/photos/{pid}").json()["files"]}
    for name, val in (("DSC0001.arw", "raw-v1"), ("DSC0001.jpg", "jpg-v1"), ("DSC0001-已增强-降噪.dng", "dng-v1")):
        assert c.put(f"/api/v1/edits/{by_name[name]['fingerprint']}", json={"expected_version": 0, "state": {"which": val}}).status_code == 200
    assert len(c.get(f"/api/v1/photos/{pid}").json()["edits"]) == 3
    c.delete(f"/api/v1/edits/{by_name['DSC0001.arw']['fingerprint']}?expected_version=1")
    assert {e["file_name"] for e in c.get(f"/api/v1/photos/{pid}").json()["edits"]} == {"DSC0001.jpg", "DSC0001-已增强-降噪.dng"}


def test_same_content_two_places_delete_copy_and_offline_drive_reconnect(env, tmp_path):
    """同内容两处共用编辑、删副本、拔插移动硬盘重建与接回均保持最新且不发多余 seq。"""
    c = env.client
    ext = tmp_path / "ext_drive"
    ext.mkdir()
    shutil.copy2(env.root / "a/one.jpg", ext / "one_backup.jpg")
    shutil.copy2(env.root / "a/two.jpg", env.root / "b/two_copy.jpg")
    folders.add(env.store, str(ext))
    env.index()

    fp1, fp2 = file_fp(env, "a/one.jpg"), file_fp(env, "a/two.jpg")
    r2 = c.put(f"/api/v1/edits/{fp2}", json={"expected_version": 0, "state": {"shared": True}, "summary": {"look": "SharedLook"}})
    assert {x["photo_id"] for x in r2.json()["files"]} == {env.id("a/two.jpg"), env.id("b/two_copy.jpg")}
    assert {p["id"] for p in c.get("/api/v1/photos", params={"include_copies": "true", "q": "SharedLook"}).json()["photos"]} == {env.id("a/two.jpg"), env.id("b/two_copy.jpg")}

    # 删掉 a/two.jpg，副本 b/two_copy.jpg 保留编辑并接管位置
    (env.root / "a/two.jpg").unlink()
    env.index()
    assert c.get(f"/api/v1/files/{file_id(env, 'b/two_copy.jpg')}/edit").json()["state"] == {"shared": True}
    assert env.store.conn.execute("SELECT rel_path FROM u.edits WHERE fingerprint=?", (fp2,)).fetchone()[0] == "b/two_copy.jpg"

    # 主盘 + 移动硬盘：拔盘重建 -> 改两次 -> 接回，两边都是 v4 且不发多余 seq
    c.put(f"/api/v1/edits/{fp1}", json={"expected_version": 0, "state": {"ver": "v1"}})
    c.put(f"/api/v1/edits/{fp1}", json={"expected_version": 1, "state": {"ver": "v2"}})
    aside = tmp_path / "ext_unplugged"
    ext.rename(aside)
    env.rebuild()
    env.index()
    with client_for(env.store) as c2:
        assert c2.put(f"/api/v1/edits/{fp1}", json={"expected_version": 2, "state": {"ver": "v3"}}).status_code == 200
        seq4 = c2.put(f"/api/v1/edits/{fp1}", json={"expected_version": 3, "state": {"ver": "v4"}}).json()["seq"]
        aside.rename(ext)
        env.index()
        assert c2.get(f"/api/v1/files/{file_id(env, 'a/one.jpg')}/edit").json()["version"] == 4
        assert c2.get(f"/api/v1/files/{file_id(env, 'one_backup.jpg')}/edit").json()["version"] == 4
        assert c2.get(f"/api/v1/edits/changes?after={seq4}").json()["changes"] == []


def test_delete_edited_raw_copy_back_and_remove_readd_folder(env, tmp_path):
    """删掉多文件照片中已修的 .arw 再拷回；移除文件夹再加回；无变化 sync_locations 0 写库。"""
    c = env.client
    make_photo(env.root / "m5/IMG01.jpg", seed=105, taken="2024-08-05T10:00:00")
    (env.root / "m5/IMG01.arw").write_bytes(b"RAW-M5-GHOST" * 100)
    extra = tmp_path / "removable"
    extra.mkdir()
    make_photo(extra / "trip.jpg", seed=130, taken="2024-07-05T10:00:00")
    fid_folder = folders.add(env.store, str(extra))
    env.index()

    fp_raw, fp_trip = file_fp(env, "m5/IMG01.arw"), file_fp(env, "trip.jpg")
    c.put(f"/api/v1/edits/{fp_raw}", json={"expected_version": 0, "state": {"bw": True}, "summary": {"look": "GhostArw", "monochrome": True}})
    seq_trip = c.put(f"/api/v1/edits/{fp_trip}", json={"expected_version": 0, "state": {"t": 1}, "summary": {"look": "TripLook"}}).json()["seq"]

    # 删 .arw -> 不留幽灵已修；拷回 -> 自动恢复
    arw_bak = tmp_path / "IMG01.arw"
    shutil.move(env.root / "m5/IMG01.arw", arw_bak)
    env.index()
    assert c.get(f"/api/v1/photos/{env.id('m5/IMG01.jpg')}").json()["edited"] is False
    assert c.get("/api/v1/photos", params={"q": "GhostArw"}).json()["total"] == 0
    shutil.copy2(arw_bak, env.root / "m5/IMG01.arw")
    env.index()
    assert c.get(f"/api/v1/photos/{env.id('m5/IMG01.jpg')}").json()["edited"] is True
    assert [p["id"] for p in c.get("/api/v1/photos", params={"q": "GhostArw"}).json()["photos"]] == [env.id("m5/IMG01.jpg")]

    # 移除文件夹 -> changes 里 files 为空；加回 -> 恢复且不发多余 seq，稳态 0 写库
    assert c.delete(f"/api/v1/folders/{fid_folder}").status_code == 204
    ch = {x["fingerprint"]: x for x in c.get("/api/v1/edits/changes?after=0").json()["changes"]}
    assert ch[fp_trip]["files"] == []
    folders.add(env.store, str(extra))
    env.index()
    assert c.get(f"/api/v1/edits/changes?after={seq_trip}").json()["changes"] == []
    assert c.get(f"/api/v1/files/{file_id(env, 'trip.jpg')}/edit").json()["state"] == {"t": 1}
    before_writes = env.store.conn.total_changes
    edits.sync_locations(env.store)
    assert env.store.conn.total_changes == before_writes


def test_initial_import_and_lookup_copies(env):
    c = env.client
    assert c.get("/api/v1/library").json()["rawlab_connected"] is False
    (env.root / "z").mkdir()
    shutil.copy2(env.root / "a/one.jpg", env.root / "z/dup_one.jpg")
    env.index()
    fp1, fp2, fp3 = file_fp(env, "a/one.jpg"), file_fp(env, "a/two.jpg"), file_fp(env, "b/three.jpg")

    c.put(f"/api/v1/edits/{fp1}", json={"expected_version": 0, "state": {"keep": "server"}})
    c.delete(f"/api/v1/edits/{fp2}?expected_version=0")

    res = c.post("/api/v1/edits/import", json={"items": [
        {"fingerprint": fp1, "state": {"from": "import-1"}},
        {"fingerprint": fp2, "state": {"from": "import-2"}},
        {"fingerprint": fp3, "state": {"from": "import-3"}, "unknown_slices": {"k": "v"}, "summary": {"look": "Acros", "monochrome": True}},
        {"fingerprint": fp3, "state": {"from": "dup-in-same-batch"}},
        {"fingerprint": ZERO_FP, "state": {"from": "not-in-lib-yet"}},
    ]})
    assert res.status_code == 200
    body = res.json()
    assert c.get("/api/v1/library").json()["rawlab_connected"] is True
    assert [x["fingerprint"] for x in body["imported"]] == [fp3, ZERO_FP]
    skipped = {(x["fingerprint"], x["reason"]): x for x in body["skipped"]}
    assert skipped[(fp1, "exists")]["cleared"] is False and skipped[(fp2, "exists")]["cleared"] is True and skipped[(fp3, "exists")]["version"] == 1
    assert [p["id"] for p in c.get("/api/v1/photos", params={"q": "Acros"}).json()["photos"]] == [env.id("b/three.jpg")]

    # lookup 自动把折叠副本对应到主照片，并附 pending=0
    lk = c.post("/api/v1/files/lookup", json={"fingerprints": [fp1, fp2, ZERO_FP]}).json()
    assert lk["pending"] == 0 and lk["matches"][ZERO_FP] == []
    assert len(lk["matches"][fp1]) == 1 and lk["matches"][fp1][0]["photo_id"] == env.id("a/one.jpg")


def test_edited_filter_auto_album_summary_search_and_four_surfaces(env):
    c = env.client
    fp1, p1 = file_fp(env, "a/one.jpg"), env.id("a/one.jpg")
    c.put(f"/api/v1/edits/{fp1}", json={
        "expected_version": 0, "state": {"bw": True},
        "summary": {"look": "Acros 胶片", "monochrome": True, "hdr": False, "local_adjustments": True, "crop_aspect": "16:9"},
    })
    assert_four_surfaces(env, c, {"a/one.jpg": True, "a/two.jpg": False, "b/three.jpg": False})
    assert c.get("/api/v1/photos/timeline?edited=true").json()["total"] == 1
    assert c.get("/api/v1/photos/map?edited=true").json()["total"] == 1
    assert [p["id"] for p in c.get("/api/v1/photos", params={"q": "京都 黑白"}).json()["photos"]] == [p1]

    alb = c.post("/api/v1/albums", json={"title": "我修过的黑白", "filters": {"edited": True, "q": "黑白"}})
    assert alb.status_code == 201 and alb.json()["photos"] == 1
    c.delete(f"/api/v1/edits/{fp1}?expected_version=1")
    assert c.get(f"/api/v1/albums/{alb.json()['id']}").json()["photos"] == 0


def test_library_uuid_backup_restore_epoch_rotation_and_v4_upgrade(env, tmp_path):
    """重建索引、恢复备份（epoch 轮换 + 旧游标检测 + 409 epoch_changed）与 v4 旧库升级。"""
    c = env.client
    lib_id = c.get("/api/v1/library").json()["library_id"]
    fp1, fp2 = file_fp(env, "a/one.jpg"), file_fp(env, "a/two.jpg")
    e1 = c.put(f"/api/v1/edits/{fp1}", json={"expected_version": 0, "state": {"step": 1}}).json()["epoch"]
    c.put(f"/api/v1/edits/{fp1}", json={"expected_version": 1, "expected_epoch": e1, "state": {"step": 2}})
    bak = userdata.backup(env.store.cfg)

    c.put(f"/api/v1/edits/{fp1}", json={"expected_version": 2, "expected_epoch": e1, "state": {"step": 3}})
    c.put(f"/api/v1/edits/{fp1}", json={"expected_version": 3, "expected_epoch": e1, "state": {"step": 4}})
    c.put(f"/api/v1/edits/{fp2}", json={"expected_version": 0, "expected_epoch": e1, "state": {"step": 5}})
    client_after = c.get("/api/v1/edits/changes?after=0&limit=100").json()["next_after"]
    assert client_after == 5

    env.rebuild()
    env.index()
    assert env.store.library_uuid() == lib_id

    env.store.close()
    userdata.restore(env.store.cfg, bak)
    env.store = Store(env.store.cfg)
    env.index()
    assert env.store.library_uuid() == lib_id
    with client_for(env.store) as c2:
        post = c2.put(f"/api/v1/edits/{fp1}", json={"expected_version": 2, "state": {"step": "after-restore"}}).json()
        e2 = post["epoch"]
        assert e2 != e1 and post["seq"] == 3 and post["version"] == 3
        poll = c2.get(f"/api/v1/edits/changes?after={client_after}").json()
        assert poll["changes"] == [] and poll["epoch"] == e2
        assert c2.put(f"/api/v1/edits/{fp1}", json={"expected_version": 3, "expected_epoch": e1, "state": {"s": 1}}).status_code == 409
        assert c2.delete(f"/api/v1/edits/{fp1}?expected_version=3&expected_epoch={e1}").status_code == 409

    # v4 旧备份升级
    old_db = tmp_path / "user-v4-backup.db"
    shutil.copy2(bak, old_db)
    conn = sqlite3.connect(old_db)
    conn.execute("DROP TABLE IF EXISTS renders")
    conn.execute("DROP TABLE edit_snapshots")
    conn.execute("DROP TABLE edits")
    conn.executescript("ALTER TABLE sessions DROP COLUMN role_id; DROP TABLE roles; ALTER TABLE albums DROP COLUMN description; ")
    conn.execute("DROP TABLE shares")
    conn.execute("ALTER TABLE sessions DROP COLUMN role")
    conn.execute("ALTER TABLE folders DROP COLUMN family_hidden")
    conn.execute("ALTER TABLE marks DROP COLUMN tucked")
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

    # user.db 重建换新 epoch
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

    c.put(f"/api/v1/edits/{fp1}", json={"expected_version": 0, "state": {"ok": True}})
    big_state, big_unk = {"mask": "x" * 1_500_000}, {"extra": "y" * 700_000}
    assert c.put(f"/api/v1/edits/{fp1}", json={"expected_version": 1, "state": big_state, "unknown_slices": big_unk}).status_code == 413
    assert c.post(f"/api/v1/edits/{fp1}/snapshots", json={"version": 1, "state": big_state, "unknown_slices": big_unk}).status_code == 413
    assert c.post("/api/v1/edits/import", json={"items": [{"fingerprint": fp2, "state": big_state, "unknown_slices": big_unk}]}).status_code == 413
