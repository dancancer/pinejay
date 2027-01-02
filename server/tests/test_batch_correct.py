"""批量修改照片地点与时间（POST /api/v1/photos/correct）及 geo.refresh 批量模式测试。"""
import shutil

from starlette.testclient import TestClient

from pinejay import app, auth, edits, folders, geo, search, shares, userdata
from pinejay.indexer import Indexer

from .conftest import BASE, client_for, make_photo

OWNER_PW = "owner-secret-1234"
FAM_INFO_PW = "family-info-5678"
FAM_NOINFO_PW = "family-noinfo-9012"


def _pw_client(built, password: str) -> TestClient:
    c = TestClient(built, base_url=BASE, raise_server_exceptions=False, headers={"Origin": BASE})
    r = c.post("/api/v1/session", json={"password": password})
    assert r.status_code == 200, r.text
    return c


def test_batch_place_skip_gps_and_undo_restores_manual(library):
    """批量改地点：skip_gps 只跳过 source='gps'（不跳过 nearby/model/manual/无地点），撤销恢复以前的手动值。"""
    # p_gps: 自带 GPS（北京）；p_near: 两小时内无 GPS（会借用 nearby）；p_manual: 曾手动改过地点（即使有 GPS 也不算 gps 来源）；p_plain: 无地点
    make_photo(library.root / "gps.jpg", seed=1, taken="2024-06-01T10:00:00", gps=(39.9042, 116.4074))
    make_photo(library.root / "near.jpg", seed=2, taken="2024-06-01T10:30:00")
    make_photo(library.root / "manual.jpg", seed=3, taken="2024-06-02T10:00:00", gps=(39.9042, 116.4074))
    make_photo(library.root / "plain.jpg", seed=4, taken="2024-06-03T10:00:00")
    library.index()

    p_gps = library.id("gps.jpg")
    p_near = library.id("near.jpg")
    p_manual = library.id("manual.jpg")
    p_plain = library.id("plain.jpg")

    with client_for(library.store) as c:
        # 先把 p_manual 手动改成苏州
        r = c.patch(f"/api/v1/photos/{p_manual}", json={"place": {"country": "中国", "province": "江苏省", "city": "苏州"}})
        assert r.status_code == 200
        assert c.get(f"/api/v1/photos/{p_gps}").json()["place"]["source"] == "gps"
        assert c.get(f"/api/v1/photos/{p_near}").json()["place"]["source"] == "nearby"
        assert c.get(f"/api/v1/photos/{p_manual}").json()["place"]["source"] == "manual"
        assert c.get(f"/api/v1/photos/{p_plain}").json()["place"] is None

        # 1) skip_gps=True：只跳过 p_gps，其余三张（含 nearby 和以前手动改过的）都改成杭州
        res = c.post("/api/v1/photos/correct", json={
            "photo_ids": [p_gps, p_near, p_manual, p_plain],
            "place": {"country": "中国", "province": "浙江省", "city": "杭州"},
            "skip_gps": True,
        })
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["changed"] == 3 and body["skipped"] == 1
        assert {x["photo_id"] for x in body["before"]} == {p_near, p_manual, p_plain}

        # 详情和列表立即返回新地点
        assert c.get(f"/api/v1/photos/{p_gps}").json()["place"]["source"] == "gps"
        for pid in (p_near, p_manual, p_plain):
            d = c.get(f"/api/v1/photos/{pid}").json()
            assert d["place"]["source"] == "manual" and d["place"]["city"] == "杭州"
        listed = {p["id"]: p for p in c.get("/api/v1/photos").json()["photos"]}
        assert listed[p_plain]["place_name"] == "杭州" and listed[p_plain]["place_inferred"] is False

        # 2) 撤销：p_manual 恢复成以前的手动值“苏州”，p_near 恢复 nearby，p_plain 恢复无地点
        undo = c.post("/api/v1/photos/correct", json={"before": body["before"]})
        assert undo.status_code == 200, undo.text
        assert c.get(f"/api/v1/photos/{p_manual}").json()["place"]["source"] == "manual"
        assert c.get(f"/api/v1/photos/{p_manual}").json()["place"]["city"] == "苏州"
        assert c.get(f"/api/v1/photos/{p_near}").json()["place"]["source"] == "nearby"
        assert c.get(f"/api/v1/photos/{p_plain}").json()["place"] is None

        # 3) skip_gps=False：自带定位的 p_gps 也会被改
        res2 = c.post("/api/v1/photos/correct", json={
            "photo_ids": [p_gps],
            "place": {"country": "中国", "province": "浙江省", "city": "杭州"},
            "skip_gps": False,
        })
        assert res2.status_code == 200
        assert res2.json()["changed"] == 1 and res2.json()["skipped"] == 0
        assert c.get(f"/api/v1/photos/{p_gps}").json()["place"]["city"] == "杭州"
        assert c.get(f"/api/v1/photos/{p_gps}").json()["place"]["source"] == "manual"


def test_batch_time_shift_same_day_reset_and_undo(library):
    """整体挪动跨天跨年、同一天保留几点几分、恢复自动（含未改过时返回 0）、撤销恢复以前手动值。"""
    make_photo(library.root / "a.jpg", seed=10, taken="2023-12-31T23:30:15")
    make_photo(library.root / "b.jpg", seed=11, taken="2024-01-01T08:15:40")
    make_photo(library.root / "c.jpg", seed=12, taken="2024-02-29T19:05:09")
    library.index()
    a, b, c_id = library.id("a.jpg"), library.id("b.jpg"), library.id("c.jpg")

    with client_for(library.store) as c:
        # 未手动改过时恢复自动，changed=0
        r0 = c.post("/api/v1/photos/correct", json={"photo_ids": [a, b], "reset": True})
        assert r0.status_code == 200
        assert r0.json() == {"changed": 0, "skipped": 0, "before": []}

        # 先手动改 a 的时间，测试后面再改并撤销时是否恢复这个手动值
        assert c.patch(f"/api/v1/photos/{a}", json={"taken_at": "2023-12-31T23:45:00"}).status_code == 200

        # 1) 整体挪动 +2 小时：a 跨天跨年到 2024-01-01T01:45:00，b 到 2024-01-01T10:15:40
        r1 = c.post("/api/v1/photos/correct", json={"photo_ids": [a, b], "shift_s": 7200})
        assert r1.status_code == 200, r1.text
        b1 = r1.json()
        assert b1["changed"] == 2 and b1["skipped"] == 0
        assert c.get(f"/api/v1/photos/{a}").json()["taken"]["at"] == "2024-01-01T01:45:00"
        assert c.get(f"/api/v1/photos/{b}").json()["taken"]["at"] == "2024-01-01T10:15:40"

        # 撤销：a 回到以前的手动值 23:45:00，b 回到自动值 08:15:40 且 source='camera'
        assert c.post("/api/v1/photos/correct", json={"before": b1["before"]}).status_code == 200
        da = c.get(f"/api/v1/photos/{a}").json()["taken"]
        db = c.get(f"/api/v1/photos/{b}").json()["taken"]
        assert da["at"] == "2023-12-31T23:45:00" and da["source"] == "manual"
        assert db["at"] == "2024-01-01T08:15:40" and db["source"] == "camera"

        # 2) 都改成同一天（含闰日 2024-02-29）：各张保留原来的时分秒
        r2 = c.post("/api/v1/photos/correct", json={"photo_ids": [a, b, c_id], "date": "1998-07-01"})
        assert r2.status_code == 200, r2.text
        assert c.get(f"/api/v1/photos/{a}").json()["taken"]["at"] == "1998-07-01T23:45:00"
        assert c.get(f"/api/v1/photos/{b}").json()["taken"]["at"] == "1998-07-01T08:15:40"
        assert c.get(f"/api/v1/photos/{c_id}").json()["taken"]["at"] == "1998-07-01T19:05:09"

        # 同时给 b 改一个手动地点，再测 reset 清掉手动时间和地点
        assert c.patch(f"/api/v1/photos/{b}", json={"place": {"city": "外婆家"}}).status_code == 200
        r3 = c.post("/api/v1/photos/correct", json={"photo_ids": [a, b, c_id], "reset": True})
        assert r3.status_code == 200
        b3 = r3.json()
        assert b3["changed"] == 3 and b3["skipped"] == 0
        assert c.get(f"/api/v1/photos/{a}").json()["taken"]["at"] == "2023-12-31T23:30:15"
        assert c.get(f"/api/v1/photos/{a}").json()["taken"]["source"] == "camera"
        assert c.get(f"/api/v1/photos/{b}").json()["taken"]["at"] == "2024-01-01T08:15:40"
        assert c.get(f"/api/v1/photos/{b}").json()["place"] is None

        # 撤销 reset：恢复回 1998-07-01 与 b 的手动地点
        assert c.post("/api/v1/photos/correct", json={"before": b3["before"]}).status_code == 200
        assert c.get(f"/api/v1/photos/{b}").json()["taken"]["at"] == "1998-07-01T08:15:40"
        assert c.get(f"/api/v1/photos/{b}").json()["place"]["city"] == "外婆家"


def test_batch_expands_bursts_and_copies_and_reports_tile_count(library):
    """连拍和重复副本整叠一起改，返回数量按选中的格子数算，撤销恢复整叠。"""
    # 一叠 3 张连拍（同相机 1 秒内、内容几乎一样）
    for i in range(3):
        make_photo(library.root / f"burst_{i}.jpg", seed=50, taken=f"2024-07-01T10:00:0{i}")
    # 一对完全相同的副本
    src = make_photo(library.root / "orig.jpg", seed=60, taken="2024-07-02T12:00:00")
    copy_dir = library.root / "dup"
    copy_dir.mkdir()
    shutil.copy2(src, copy_dir / "orig_copy.jpg")
    library.index()

    burst_ids = [library.id(f"burst_{i}.jpg") for i in range(3)]
    orig_id = library.id("orig.jpg")
    copy_id = library.id("dup/orig_copy.jpg")

    # 确认连拍和副本已归拢
    conn = library.store.conn
    burst_cover = conn.execute(
        f"SELECT id FROM photos WHERE id IN ({','.join('?' * 3)}) AND like_of IS NULL", burst_ids
    ).fetchone()[0]
    kept_copy = conn.execute("SELECT id FROM photos WHERE id IN (?,?) AND copy_of IS NULL", (orig_id, copy_id)).fetchone()[0]

    with client_for(library.store) as c:
        r = c.post("/api/v1/photos/correct", json={
            "photo_ids": [burst_cover, kept_copy],
            "place": {"country": "中国", "province": "四川省", "city": "成都"},
            "skip_gps": True,
        })
        assert r.status_code == 200, r.text
        body = r.json()
        # 选了 2 格，返回 changed=2（不是展开后的 5）
        assert body["changed"] == 2 and body["skipped"] == 0
        # 整叠 3 张连拍 + 2 份副本全部改完且都在 before 里
        all_five = set(burst_ids) | {orig_id, copy_id}
        assert {x["photo_id"] for x in body["before"]} == all_five
        for pid in all_five:
            assert c.get(f"/api/v1/photos/{pid}").json()["place"]["city"] == "成都"

        # 撤销后整叠 5 张全部恢复
        assert c.post("/api/v1/photos/correct", json={"before": body["before"]}).status_code == 200
        for pid in all_five:
            assert c.get(f"/api/v1/photos/{pid}").json()["place"] is None


def test_batch_family_permissions_hidden_folder_and_share_token(library, tmp_path):
    """家人隔离与权限：无 info 权限 403、只读分享令牌 401、隐藏文件夹不能改且展开副本不改不返回。"""
    secret_dir = tmp_path / "secret"
    secret_dir.mkdir()
    sec_fid = folders.add(library.store, str(secret_dir), name="私密")
    vis_file = make_photo(library.root / "vis.jpg", seed=70, taken="2024-08-01T10:00:00")
    shutil.copy2(vis_file, secret_dir / "vis_hidden_copy.jpg")
    make_photo(secret_dir / "only_hidden.jpg", seed=71, taken="2024-08-02T10:00:00")
    library.index()
    folders.update(library.store, sec_fid, {"family_hidden": True})

    conn = library.store.conn
    vis_id = conn.execute("SELECT id FROM photos WHERE folder_id=? AND stem='vis'", (library.folder_id,)).fetchone()[0]
    hid_copy_id = conn.execute("SELECT id FROM photos WHERE folder_id=? AND stem='vis_hidden_copy'", (sec_fid,)).fetchone()[0]
    hid_only_id = conn.execute("SELECT id FROM photos WHERE folder_id=? AND stem='only_hidden'", (sec_fid,)).fetchone()[0]

    auth.set_password(library.store, OWNER_PW)
    auth.save_role(library.store, {"name": "可改信息", "password": FAM_INFO_PW, "can": ["info"]})
    auth.save_role(library.store, {"name": "无信息权", "password": FAM_NOINFO_PW, "can": ["star", "albums"]})
    share_token = shares.create(library.store, userdata.create_album(library.store, "分享", [vis_id]), allow_download=True)["token"]

    built = app.build(library.store, Indexer(library.store), token=None)
    fam_info = _pw_client(built, FAM_INFO_PW)
    fam_noinfo = _pw_client(built, FAM_NOINFO_PW)
    owner = _pw_client(built, OWNER_PW)

    # 1) 无 info 权限的家人被拒（403）
    assert fam_noinfo.post("/api/v1/photos/correct", json={"photo_ids": [vis_id], "shift_s": 3600}).status_code == 403

    # 2) 只读分享令牌不能调用（401）
    share_client = TestClient(built, base_url=BASE, headers={"Origin": BASE, "Authorization": f"Bearer {share_token}"})
    assert share_client.post("/api/v1/photos/correct", json={"photo_ids": [vis_id], "shift_s": 3600}).status_code == 401

    # 3) 有 info 权限的家人不能直接改隐藏文件夹里的照片，且批量里有隐藏照片时一张都不改
    assert fam_info.post("/api/v1/photos/correct", json={"photo_ids": [vis_id, hid_only_id], "shift_s": 3600}).status_code == 404
    assert owner.get(f"/api/v1/photos/{vis_id}").json()["taken"]["at"] == "2024-08-01T10:00:00"
    assert fam_info.post("/api/v1/photos/correct", json={"before": [{"photo_id": hid_only_id, "place": None}]}).status_code == 404

    # 4) 家人改可见照片时，展开到的隐藏文件夹副本不改、也不出现在 before 里
    r = fam_info.post("/api/v1/photos/correct", json={
        "photo_ids": [vis_id],
        "place": {"country": "中国", "city": "青岛"},
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["changed"] == 1
    assert [x["photo_id"] for x in body["before"]] == [vis_id]
    assert hid_copy_id not in [x["photo_id"] for x in body["before"]]
    assert owner.get(f"/api/v1/photos/{vis_id}").json()["place"]["city"] == "青岛"
    assert owner.get(f"/api/v1/photos/{hid_copy_id}").json()["place"] is None


def test_batch_atomicity_and_validation_errors(library):
    """任一编号不存在一张都不改；时间超年份范围、参数非法全部返回 400 且不改库。"""
    make_photo(library.root / "x.jpg", seed=80, taken="2024-05-01T10:00:00")
    make_photo(library.root / "y.jpg", seed=81, taken="2024-05-02T10:00:00")
    library.index()
    x, y = library.id("x.jpg"), library.id("y.jpg")

    with client_for(library.store) as c:
        # 1) 编号不存在：404 且 x 未改
        r = c.post("/api/v1/photos/correct", json={"photo_ids": [x, 999999], "shift_s": 3600})
        assert r.status_code == 404
        assert c.get(f"/api/v1/photos/{x}").json()["taken"]["at"] == "2024-05-01T10:00:00"

        # 2) 挪动超年份范围（超出 9999 年、低于 1 年、超 timedelta 上限）：返回 400 不是 500，且一张不改
        for bad_shift in (9000 * 365 * 86400, -3000 * 365 * 86400, 10**18):
            r = c.post("/api/v1/photos/correct", json={"photo_ids": [x, y], "shift_s": bad_shift})
            assert r.status_code == 400, (bad_shift, r.status_code, r.text)
        assert c.get(f"/api/v1/photos/{x}").json()["taken"]["at"] == "2024-05-01T10:00:00"
        assert c.get(f"/api/v1/photos/{y}").json()["taken"]["at"] == "2024-05-02T10:00:00"

        # 3) 非法日期、互斥字段、空 before、非法 before 项：全部 400
        for payload in (
            {"photo_ids": [x], "date": "1998-02-29"},
            {"photo_ids": [x], "shift_s": 60, "date": "1998-07-01"},
            {"photo_ids": [x], "place": None},
            {"photo_ids": [x], "shift_s": 60, "skip_gps": True},
            {"photo_ids": [x], "reset": False},
            {"before": []},
            {"before": [{"photo_id": x}]},
            {"before": [{"photo_id": x, "taken_at": "bad"}]},
            {"before": [{"photo_id": x, "place": {"city": "杭州"}}, {"photo_id": x, "place": None}]},
        ):
            r = c.post("/api/v1/photos/correct", json=payload)
            assert r.status_code == 400, (payload, r.status_code, r.text)

        # 4) before 里含不存在的编号：404 且 x 未改
        r = c.post("/api/v1/photos/correct", json={
            "before": [{"photo_id": x, "place": {"city": "杭州"}}, {"photo_id": 999999, "place": None}],
        })
        assert r.status_code == 404
        assert c.get(f"/api/v1/photos/{x}").json()["place"] is None


def test_geo_refresh_accepts_batch_ids(library):
    """geo.refresh(only=...) 支持传入一组编号，只重算指定照片。"""
    make_photo(library.root / "g1.jpg", seed=90, taken="2024-09-01T10:00:00")
    make_photo(library.root / "g2.jpg", seed=91, taken="2024-09-02T10:00:00")
    make_photo(library.root / "g3.jpg", seed=92, taken="2024-09-03T10:00:00")
    library.index()
    g1, g2, g3 = library.id("g1.jpg"), library.id("g2.jpg"), library.id("g3.jpg")

    for pid, city in ((g1, "南京"), (g2, "厦门"), (g3, "西安")):
        userdata.set_field(library.store, pid, "place", userdata.place_json({"country": "中国", "city": city}))

    assert geo.refresh(library.store, only=[]) == {"changed": 0, "ids": []}
    res = geo.refresh(library.store, only=[g1, g2])
    assert set(res["ids"]) == {g1, g2}
    conn = library.store.conn
    assert conn.execute("SELECT city FROM places WHERE photo_id=?", (g1,)).fetchone()[0] == "南京"
    assert conn.execute("SELECT city FROM places WHERE photo_id=?", (g2,)).fetchone()[0] == "厦门"
    assert conn.execute("SELECT city FROM places WHERE photo_id=?", (g3,)).fetchone() is None


def test_batch_place_and_undo_immediately_searchable_by_text(library):
    """批量改地点、恢复自动与撤销返回后，无需等后台整理就能立刻按文字搜到新地名、搜不到旧地名。"""
    make_photo(library.root / "s1.jpg", seed=95, taken="2024-10-01T10:00:00")
    make_photo(library.root / "s2.jpg", seed=96, taken="2024-10-02T10:00:00")
    library.index()
    s1, s2 = library.id("s1.jpg"), library.id("s2.jpg")

    with client_for(library.store) as c:
        # 先把两张改成苏州，再批量改成杭州：返回后立刻能搜到杭州、搜不到苏州
        r0 = c.post("/api/v1/photos/correct", json={
            "photo_ids": [s1, s2],
            "place": {"country": "中国", "province": "江苏省", "city": "苏州"},
        })
        assert r0.status_code == 200
        assert {p["id"] for p in c.get("/api/v1/photos", params={"q": "苏州"}).json()["photos"]} == {s1, s2}

        r1 = c.post("/api/v1/photos/correct", json={
            "photo_ids": [s1, s2],
            "place": {"country": "中国", "province": "浙江省", "city": "杭州"},
        })
        assert r1.status_code == 200
        assert {p["id"] for p in c.get("/api/v1/photos", params={"q": "杭州"}).json()["photos"]} == {s1, s2}
        assert c.get("/api/v1/photos", params={"q": "苏州"}).json()["photos"] == []

        # 撤销后立刻搜回苏州、搜不到杭州
        assert c.post("/api/v1/photos/correct", json={"before": r1.json()["before"]}).status_code == 200
        assert {p["id"] for p in c.get("/api/v1/photos", params={"q": "苏州"}).json()["photos"]} == {s1, s2}
        assert c.get("/api/v1/photos", params={"q": "杭州"}).json()["photos"] == []

        # 恢复自动后立刻搜不到苏州；撤销恢复自动后立刻又搜得到苏州
        r2 = c.post("/api/v1/photos/correct", json={"photo_ids": [s1, s2], "reset": True})
        assert r2.status_code == 200
        assert c.get("/api/v1/photos", params={"q": "苏州"}).json()["photos"] == []
        assert c.post("/api/v1/photos/correct", json={"before": r2.json()["before"]}).status_code == 200
        assert {p["id"] for p in c.get("/api/v1/photos", params={"q": "苏州"}).json()["photos"]} == {s1, s2}


def test_refresh_texts_and_summary_texts_accept_batch_ids(library):
    """search.refresh_texts 和 edits.summary_texts 支持传一组编号与空列表，只刷新指定照片。"""
    make_photo(library.root / "t1.jpg", seed=97, taken="2024-11-01T10:00:00")
    make_photo(library.root / "t2.jpg", seed=98, taken="2024-11-02T10:00:00")
    library.index()
    t1, t2 = library.id("t1.jpg"), library.id("t2.jpg")
    fp1 = library.store.conn.execute("SELECT c.fingerprint FROM files f JOIN contents c ON c.id=f.content_id WHERE f.photo_id=?", (t1,)).fetchone()[0]
    fp2 = library.store.conn.execute("SELECT c.fingerprint FROM files f JOIN contents c ON c.id=f.content_id WHERE f.photo_id=?", (t2,)).fetchone()[0]
    edits.put(library.store, fp1, 0, {"exp": 0.1}, summary={"look": "Velvia", "monochrome": False, "hdr": False, "local_adjustments": False})
    edits.put(library.store, fp2, 0, {"exp": 0.2}, summary={"look": "Acros", "monochrome": True, "hdr": False, "local_adjustments": False})

    assert edits.summary_texts(library.store.conn, []) == {}
    got = edits.summary_texts(library.store.conn, [t1, t2])
    assert "Velvia" in got[t1] and "Acros" in got[t2]

    search.refresh_texts(library.store, [])
    search.refresh_texts(library.store, [t1, t2])
    texts = dict(library.store.conn.execute("SELECT photo_id, text FROM texts WHERE photo_id IN (?,?)", (t1, t2)).fetchall())
    assert "velvia" in texts[t1] and "acros" in texts[t2]

