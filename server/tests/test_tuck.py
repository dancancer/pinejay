"""截图和证件默认收起：规则表、显示范围、用户手动覆写、增量重算、家人/分享、升级与 7 万张测速。"""
import sqlite3
import sys
import threading
import time
from datetime import datetime, timedelta

import numpy as np
import pytest
from PIL import Image
from starlette.testclient import TestClient

from pinejay import app, auth, edits, embed, folders, people, scan, search, settings, trips, tuck, userdata, vision
from pinejay.indexer import Context, Indexer
from pinejay.store import LIBRARY_VERSION, USER_VERSION, Store, join_tags, now

from .conftest import BASE, make_photo

OWNER_PW = "owner-tuck-1234"
FAMILY_PW = "family-tuck-5678"


def _make_png(path, size=(1080, 2400), color=(40, 120, 200)):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, format="PNG")
    return path


def _set_vision(store, photo_id: int, *, scene: list[str], sensitive_text: bool, people_val: str, faces_identifiable: bool, aesthetic: int = 2, description: str = "模型描述"):
    cid = store.conn.execute("SELECT content_id FROM photos WHERE id=?", (photo_id,)).fetchone()[0]
    with store.tx() as c:
        c.execute(
            """INSERT OR REPLACE INTO vision(content_id, model, prompt_ver, created_at, description, scene, people, faces_identifiable, sensitive_text, aesthetic, search_text)
               VALUES(?, 'test-vl', 'p1', ?, ?, ?, ?, ?, ?, ?, ?)""",
            (cid, now(), description, join_tags(scene), people_val, int(faces_identifiable), int(sensitive_text), aesthetic, description),
        )
    tuck.refresh(store, content_ids=[cid])


# 表格测试：每行一种典型场景，明确写明是否应该收起
RULE_CASES = [
    pytest.param("病历", "IMG_001.jpg", (400, 300), "Apple", "iPhone 15",
                 {"scene": ["文档截图"], "sensitive_text": True, "people_val": "0", "faces_identifiable": False}, None, True, id="medical_record"),
    pytest.param("合同", "IMG_002.jpg", (400, 300), "Apple", "iPhone 15",
                 {"scene": ["文档截图", "室内"], "sensitive_text": True, "people_val": "0", "faces_identifiable": False}, None, True, id="contract"),
    pytest.param("展览牌", "IMG_003.jpg", (400, 300), "Sony", "A7M4",
                 {"scene": ["文档截图"], "sensitive_text": False, "people_val": "0", "faces_identifiable": False}, None, False, id="museum_plaque"),
    pytest.param("大会演讲有人", "IMG_004.jpg", (400, 300), "Sony", "A7M4",
                 {"scene": ["文档截图", "室内"], "sensitive_text": True, "people_val": "1", "faces_identifiable": False}, None, False, id="conference_speaker"),
    pytest.param("手机截图-英文名", "Screenshot_20240501_120000.jpg", (360, 640), None, None, None, None, True, id="phone_screenshot_en"),
    pytest.param("手机截图-中文名", "截屏2024-05-01.jpg", (360, 640), None, None, None, None, True, id="phone_screenshot_zh"),
    pytest.param("手机截图-长PNG", "IMG_long.png", (300, 600), None, None, None, None, True, id="phone_screenshot_png"),
    pytest.param("横着的全景PNG", "pano.png", (900, 300), None, None, None, None, False, id="wide_png"),
    pytest.param("电脑截图-横PNG", "截屏2024-05-02 10.10.10.png", (640, 400), None, None, None, None, True, id="desktop_screenshot"),
    pytest.param("普通方PNG", "diagram.png", (400, 300), None, None, None, None, False, id="square_png"),
    pytest.param("带相机参数的截图文件名", "Screenshot_cam.jpg", (360, 640), "Apple", "iPhone 15", None, None, False, id="screenshot_name_with_camera"),
    pytest.param("有人脸的身份证", "IMG_005.jpg", (400, 300), "Apple", "iPhone 15",
                 {"scene": ["文档截图"], "sensitive_text": True, "people_val": "0", "faces_identifiable": True}, None, False, id="id_card_with_face"),
    pytest.param("微信转来的风景照", "mmexport1714567890.jpg", (400, 300), None, None,
                 {"scene": ["风光"], "sensitive_text": False, "people_val": "0", "faces_identifiable": False}, None, False, id="wechat_landscape"),
    pytest.param("加了星标的截图", "Screenshot_star.png", (300, 600), None, None, None, "star", False, id="starred_screenshot"),
    pytest.param("放进相册的截图", "Screenshot_album.png", (300, 600), None, None, None, "album", False, id="album_screenshot"),
    pytest.param("用户写过说明的截图", "Screenshot_note.png", (300, 600), None, None, None, "description", False, id="described_screenshot"),
    pytest.param("RawLab修过的截图", "Screenshot_edit.png", (300, 600), None, None, None, "edit", False, id="edited_screenshot"),
    pytest.param("带RAW的截图", "Screenshot_raw.jpg", (300, 600), None, None, None, "raw", False, id="raw_screenshot"),
    pytest.param("录屏视频", "Screenrecord_2024.mp4", (300, 600), None, None, None, "video", False, id="screenrecord_video"),
]


@pytest.mark.parametrize("label,filename,size,make,model,vis,protect,expected", RULE_CASES)
def test_tuck_rules_table(library, client, monkeypatch, label, filename, size, make, model, vis, protect, expected):
    if protect == "video":
        monkeypatch.setattr(scan, "has_ffmpeg", lambda cfg: True)
        (library.root / filename).write_bytes(b"FAKE-SCREENRECORD-MP4")
    elif filename.endswith(".png"):
        _make_png(library.root / filename, size=size)
    else:
        make_photo(library.root / filename, size=size, make=make, model=model, taken="2024-05-01T10:00:00" if model else None)
    if protect == "raw":
        (library.root / filename.replace(".jpg", ".arw")).write_bytes(b"RAW-BYTES")
    library.index()
    pid = library.id(filename)
    if vis:
        _set_vision(library.store, pid, **vis)
    if protect == "star":
        userdata.set_star(library.store, [pid], True)
    elif protect == "album":
        userdata.create_album(library.store, "保底相册", [pid])
    elif protect == "description":
        userdata.set_field(library.store, pid, "description", "我的备注")
    elif protect == "edit":
        fp = library.store.conn.execute(
            "SELECT c.fingerprint FROM files f JOIN contents c ON c.id=f.content_id WHERE f.photo_id=?", (pid,)
        ).fetchone()[0]
        edits.put(library.store, fp, 0, {"exposure": 0.2})

    detail = client.get(f"/api/v1/photos/{pid}").json()
    assert detail["tucked"] is expected, f"{label}: 期望 tucked={expected}，实际 {detail['tucked']}"
    wall_ids = [p["id"] for p in client.get("/api/v1/photos").json()["photos"]]
    assert (pid not in wall_ids) is expected, f"{label}: 墙上显示与预期不符"


def test_tuck_visibility_surfaces_manual_override_and_persistence(library, client):
    # 普通照片（含一次完整旅行 + 人物 + 地图）
    for d in range(1, 10):
        make_photo(library.root / f"trip/day_{d:02d}.jpg", seed=10 + d,
                   taken=f"2024-04-{d:02d}T10:00:00", make="Canon", model="R6", gps=(39.9042, 116.4074))
    for d in range(1, 10):
        make_photo(library.root / f"trip/away_{d:02d}.jpg", seed=30 + d,
                   taken=f"2024-07-{1 + d // 3:02d}T{10 + d:02d}:00:00", make="Canon", model="R6", gps=(35.0116, 135.7681))
    # 1 张自动收起的病历（带 GPS 与极高美观分），1 张自动收起的手机截图
    make_photo(library.root / "docs/medical_bill.jpg", seed=81,
               taken="2024-07-02T15:00:00", make="Apple", model="iPhone 15", gps=(22.5431, 114.0579))
    _make_png(library.root / "shots/Screenshot_20240702.png", size=(300, 600))
    library.index()

    normal_pid = library.id("trip/day_01.jpg")
    bill_pid = library.id("docs/medical_bill.jpg")
    shot_pid = library.id("shots/Screenshot_20240702.png")
    _set_vision(library.store, bill_pid, scene=["文档截图"], sensitive_text=True, people_val="0", faces_identifiable=False, aesthetic=5, description="门诊病历单据")
    search.refresh_texts(library.store)
    trips.refresh(library.store)

    # 给病历和普通照片放同一张人脸模型数据，验证人物列表不计已收起照片
    with library.store.tx() as c:
        bill_cid = c.execute("SELECT content_id FROM photos WHERE id=?", (bill_pid,)).fetchone()[0]
        p_bill_only = c.execute("INSERT INTO u.people(name, hidden, created_at) VALUES('单据人脸', 0, ?)", (now(),)).lastrowid
        vec = np.ones(128, dtype=np.float32).tobytes()
        c.execute("INSERT INTO faces(content_id, x, y, w, h, score, vec, person_id) VALUES(?, 0.1, 0.1, 0.4, 0.4, 0.9, ?, ?)", (bill_cid, vec, p_bill_only))
        # 给语义搜索写入向量
        evec = np.ones(4, dtype=np.float32).tobytes()
        c.execute("INSERT OR REPLACE INTO state(key, value) VALUES('embed_model', 'chinese-clip-vit-b16-q8')")
        for cid_row in c.execute("SELECT id FROM contents").fetchall():
            c.execute("INSERT OR REPLACE INTO embeddings(content_id, model, vec) VALUES(?, 'chinese-clip-vit-b16-q8', ?)", (cid_row[0], evec))
    settings.update(library.store, {"people_enabled": True, "semantic_enabled": True})

    # 1) 不出现在：照片墙、时间线、地图、旅行、人物、“最好看”排序、总张数
    lib = client.get("/api/v1/library").json()
    assert lib["photos"] == 18 and lib["tucked"] == 2
    assert client.get("/api/v1/photos/facets").json()["tucked"] == 2
    wall_ids = {p["id"] for p in client.get("/api/v1/photos", params={"limit": 100}).json()["photos"]}
    assert bill_pid not in wall_ids and shot_pid not in wall_ids and len(wall_ids) == 18
    assert client.get("/api/v1/photos/timeline").json()["total"] == 18
    best_ids = {p["id"] for p in client.get("/api/v1/photos", params={"sort": "best", "limit": 100}).json()["photos"]}
    assert bill_pid not in best_ids and shot_pid not in best_ids
    map_res = client.get("/api/v1/photos/map", params={"zoom": 4}).json()
    assert map_res["total"] == 18
    assert all(pt["photo_id"] not in (bill_pid, shot_pid) for pt in map_res["points"])
    p_row = next(p for p in client.get("/api/v1/people").json()["people"] if p["id"] == p_bill_only)
    assert p_row["photos"] == 0 and p_row["face_url"] is None
    assert client.get("/api/v1/photos", params={"person_id": p_bill_only}).json()["total"] == 0

    # 2) 照常出现在：文件夹视图、文字搜索、一句话搜索、直接打开详情、相册与筛选模式
    folder_ids = {p["id"] for p in client.get("/api/v1/photos", params={"folder_id": library.folder_id, "include_subfolders": "true", "limit": 100}).json()["photos"]}
    assert {bill_pid, shot_pid} <= folder_ids
    assert bill_pid in [p["id"] for p in client.get("/api/v1/photos", params={"q": "门诊病历"}).json()["photos"]]
    assert shot_pid in [p["id"] for p in client.get("/api/v1/photos", params={"q": "Screenshot_20240702"}).json()["photos"]]
    assert client.get(f"/api/v1/photos/{bill_pid}").status_code == 200
    assert client.get(f"/api/v1/photos/{bill_pid}/preview").status_code == 200
    assert {p["id"] for p in client.get("/api/v1/photos", params={"tucked": "only"}).json()["photos"]} == {bill_pid, shot_pid}
    assert client.get("/api/v1/photos", params={"tucked": "all", "limit": 100}).json()["total"] == 20

    # 一句话搜索照常能找到被收起的病历
    old_usable, old_installed, old_reader = embed.usable, embed.installed, embed.reader
    model = next(iter(embed.MODELS.values()))
    embed.installed = lambda: True
    embed.usable = lambda cfg, conn: model
    embed.reader = lambda cfg, m: type("R", (), {"query": lambda self, text: np.ones(4, dtype=np.float32)})()
    try:
        sem_ids = {p["id"] for p in client.get("/api/v1/photos", params={"semantic": "门诊病历"}).json()["photos"]}
        assert bill_pid in sem_ids
    finally:
        embed.usable, embed.installed, embed.reader = old_usable, old_installed, old_reader

    # 3) 用户点击“放回照片墙”后，重扫、重算和重建 library.db 都不能改回去
    patched = client.patch(f"/api/v1/photos/{shot_pid}", json={"tucked": False})
    assert patched.status_code == 200 and patched.json()["tucked"] is False
    assert client.get("/api/v1/library").json()["tucked"] == 1
    library.index()
    tuck.refresh(library.store)
    assert client.get(f"/api/v1/photos/{shot_pid}").json()["tucked"] is False
    library.rebuild()
    library.index()
    rebuilt_shot_pid = library.id("shots/Screenshot_20240702.png")
    rebuilt_normal_pid = library.id("trip/day_01.jpg")
    assert client.get(f"/api/v1/photos/{rebuilt_shot_pid}").json()["tucked"] is False

    # 4) 批量收起和放回
    assert client.post("/api/v1/photos/tuck", json={"photo_ids": [rebuilt_normal_pid], "tucked": True}).status_code == 200
    assert client.get(f"/api/v1/photos/{rebuilt_normal_pid}").json()["tucked"] is True
    assert rebuilt_normal_pid not in {p["id"] for p in client.get("/api/v1/photos", params={"limit": 100}).json()["photos"]}
    assert client.post("/api/v1/photos/tuck", json={"photo_ids": [rebuilt_normal_pid], "tucked": False}).status_code == 200
    assert client.get(f"/api/v1/photos/{rebuilt_normal_pid}").json()["tucked"] is False

    # 5) 关掉设置开关“把截图和证件收起来” -> 全部混在一起，tucked 数为 0
    assert client.patch("/api/v1/settings", json={"tuck_screenshots": False}).status_code == 200
    assert client.get("/api/v1/library").json()["photos"] == 20
    assert client.get("/api/v1/library").json()["tucked"] == 0
    assert client.get("/api/v1/photos/facets").json()["tucked"] == 0
    assert client.get("/api/v1/photos", params={"tucked": "only"}).json()["total"] == 0


def test_tuck_family_consistency_and_shared_album_unaffected(library, tmp_path):
    secret_root = tmp_path / "hidden_tuck"
    secret_root.mkdir()
    sec_fid = folders.add(library.store, str(secret_root), name="私密")
    make_photo(library.root / "normal.jpg", seed=1, taken="2024-06-01T10:00:00", make="Sony", model="A7")
    _make_png(library.root / "Screenshot_vis.png", size=(300, 600), color=(40, 120, 200))
    _make_png(secret_root / "Screenshot_sec.png", size=(300, 600), color=(200, 80, 40))
    library.index()

    normal_pid = library.id("normal.jpg")
    vis_shot = library.id("Screenshot_vis.png")
    sec_shot = library.id("Screenshot_sec.png")
    # 建一本自动相册（未写 tucked -> 默认收起）与一本显式 tucked="all" 的自动相册、一本普通相册
    auto_hide_alb = userdata.create_album(library.store, "自动PNG默认收起", [], filters={"formats": ["png"]})
    auto_all_alb = userdata.create_album(library.store, "自动PNG全含", [], filters={"formats": ["png"], "tucked": "all"})
    manual_alb = userdata.create_album(library.store, "手动相册", [vis_shot, sec_shot])
    # 即使手动把普通相册里的截图收起，普通相册与它的分享页仍照常显示
    userdata.set_tuck(library.store, [vis_shot, sec_shot], True)

    auth.set_password(library.store, OWNER_PW)
    auth.save_role(library.store, {"name": "家人", "password": FAMILY_PW})
    built = app.build(library.store, Indexer(library.store), token=None)

    def login(pw):
        c = TestClient(built, base_url=BASE, raise_server_exceptions=False, headers={"Origin": BASE})
        assert c.post("/api/v1/session", json={"password": pw}).status_code == 200
        return c

    owner = login(OWNER_PW)
    fam = login(FAMILY_PW)
    anon = TestClient(built, base_url=BASE, raise_server_exceptions=False)

    # 未隐藏任何文件夹时，家人与主人看到的张数、收起数完全一致
    assert owner.get("/api/v1/library").json()["photos"] == fam.get("/api/v1/library").json()["photos"] == 1
    assert owner.get("/api/v1/library").json()["tucked"] == fam.get("/api/v1/library").json()["tucked"] == 2
    assert fam.get("/api/v1/photos", params={"tucked": "only"}).json()["total"] == 2
    assert fam.get("/api/v1/photos", params={"tucked": "all"}).json()["total"] == 3
    # 家人不能改收起状态
    assert fam.post("/api/v1/photos/tuck", json={"photo_ids": [vis_shot], "tucked": False}).status_code == 403
    assert fam.patch(f"/api/v1/photos/{vis_shot}", json={"tucked": False}).status_code == 403

    # 隐藏私密文件夹后，家人的收起数只算可见文件夹的 1 张，不泄露隐藏截图
    assert owner.patch(f"/api/v1/folders/{sec_fid}", json={"family_hidden": True}).status_code == 200
    assert fam.get("/api/v1/library").json()["tucked"] == 1
    assert [p["id"] for p in fam.get("/api/v1/photos", params={"tucked": "only"}).json()["photos"]] == [vis_shot]

    # 自动相册未写 tucked 时分享页同样收起；显式 tucked="all" 与普通相册的分享页照常显示
    share_hide = owner.post(f"/api/v1/albums/{auto_hide_alb}/shares", json={"expires_days": 7, "allow_download": False}).json()
    assert anon.get(f"/api/v1/shared/{share_hide['token']}/photos").json()["total"] == 0
    share_all = owner.post(f"/api/v1/albums/{auto_all_alb}/shares", json={"expires_days": 7, "allow_download": False}).json()
    assert {p["id"] for p in anon.get(f"/api/v1/shared/{share_all['token']}/photos").json()["photos"]} == {vis_shot, sec_shot}
    share_manual = owner.post(f"/api/v1/albums/{manual_alb}/shares", json={"expires_days": 7, "allow_download": False}).json()
    assert {p["id"] for p in anon.get(f"/api/v1/shared/{share_manual['token']}/photos").json()["photos"]} == {vis_shot, sec_shot}


def test_tuck_vision_incremental_refresh_and_v8_background_upgrade(library, cfg, monkeypatch):
    # 1) 看图模型给出新结果后，只重算那几张
    make_photo(library.root / "bill.jpg", seed=51, taken="2024-06-01T10:00:00", make="Apple", model="iPhone 15")
    make_photo(library.root / "cat.jpg", seed=52, taken="2024-06-02T10:00:00", make="Apple", model="iPhone 15")
    library.index()
    bill_pid, cat_pid = library.id("bill.jpg"), library.id("cat.jpg")
    assert library.store.conn.execute("SELECT tucked FROM photos WHERE id=?", (bill_pid,)).fetchone()[0] == 0

    settings.update(library.store, {"vision_enabled": True, "vision_base_url": "http://127.0.0.1:11434/v1", "vision_model": "qwen"})
    seen_ids = []
    real_refresh = tuck.refresh

    def spy_refresh(store, *, content_ids=None, photo_ids=None, **kw):
        seen_ids.append(content_ids)
        return real_refresh(store, content_ids=content_ids, photo_ids=photo_ids, **kw)

    monkeypatch.setattr(tuck, "refresh", spy_refresh)
    monkeypatch.setattr(vision, "annotate", lambda s, img, r: (
        {
            "description": "病历", "keywords": ["病历"], "subjects": ["病历"],
            "scene": ["文档截图"] if r["id"] == bill_pid else ["宠物"],
            "people": "0", "faces_identifiable": False, "sensitive_text": r["id"] == bill_pid,
            "time_of_day": "白天", "weather": "室内", "lighting": ["柔光"], "color_mood": ["中性"],
            "colors": ["白"], "traits": [], "defects": [], "aesthetic": 2,
        },
        "{}",
    ))
    ctx = Context(library.store, threading.Event())
    try:
        assert vision.run(ctx, 10) == 2
    finally:
        ctx.close()
    assert len(seen_ids) == 1 and seen_ids[0] is not None and len(seen_ids[0]) == 2
    assert library.store.conn.execute("SELECT tucked FROM photos WHERE id=?", (bill_pid,)).fetchone()[0] == 1
    assert library.store.conn.execute("SELECT tucked FROM photos WHERE id=?", (cat_pid,)).fetchone()[0] == 0

    # 2) library.db v8 -> v9 升级不阻塞启动，置 pending=True，后台首次算完后 pending=False
    _make_png(library.root / "Screenshot_up.png", size=(300, 600))
    library.index()
    up_pid = library.id("Screenshot_up.png")
    library.store.close()
    with sqlite3.connect(cfg.library_db) as c:
        c.executescript("ALTER TABLE contents DROP COLUMN large_edge; ALTER TABLE adjustments DROP COLUMN large_edge; ALTER TABLE photos DROP COLUMN tucked; DELETE FROM state WHERE key='tuck_ready'; PRAGMA user_version=8;")
    c.close()
    with sqlite3.connect(cfg.user_db) as c:
        c.executescript("ALTER TABLE sessions DROP COLUMN role_id; DROP TABLE roles; ALTER TABLE albums DROP COLUMN description; ALTER TABLE marks DROP COLUMN tucked; PRAGMA user_version=7;")
    c.close()

    library.store = Store(cfg)
    assert library.store.conn.execute("PRAGMA user_version").fetchone()[0] == LIBRARY_VERSION
    assert library.store.conn.execute("PRAGMA u.user_version").fetchone()[0] == USER_VERSION
    # 启动时不阻塞重算，tuck.pending 为 True，后台算完才变为 False
    assert tuck.pending(library.store.conn) is True
    assert library.store.conn.execute("SELECT tucked FROM photos WHERE id=?", (up_pid,)).fetchone()[0] == 0
    real_refresh(library.store)
    assert tuck.pending(library.store.conn) is False
    assert library.store.conn.execute("SELECT tucked FROM photos WHERE id=?", (up_pid,)).fetchone()[0] == 1


@pytest.mark.timing
def test_tuck_70k_performance_overhead_under_10ms(library):
    """7 万张照片（含 3500 张收起截图与用户标记）时，开启收起比关闭多花不超过 10 毫秒。"""
    fid = library.folder_id
    start = datetime(2018, 1, 1)
    t_now = now()
    rows = [
        (fid, "d", f"p{i:06d}", t_now, (start + timedelta(minutes=i * 37)).isoformat(), "camera", 1 if i % 20 == 0 else 0)
        for i in range(70_000)
    ]
    with library.store.tx() as c:
        c.executemany(
            "INSERT INTO photos(folder_id, dir, stem, added_at, taken_at, taken_src, tucked) VALUES(?,?,?,?,?,?,?)",
            rows,
        )
        # 写入 100 条标记（星标 + 手动放回 + 手动收起）模拟真实使用
        for pid in range(1, 101):
            mid = c.execute(
                "INSERT INTO u.marks(created_at, starred_at, tucked) VALUES(?, ?, ?)",
                (t_now, t_now if pid <= 60 else None, 0 if 60 < pid <= 80 else (1 if pid > 80 else None)),
            ).lastrowid
            c.execute("INSERT INTO u.links(mark_id, photo_id) VALUES(?, ?)", (mid, pid))

    conn = library.store.conn

    # 预热缓存页后交替测量 7 轮，用进程 CPU 用时消除宿主机并发抖动
    for on in (False, True):
        settings.update(library.store, {"tuck_screenshots": on})
        search.timeline(conn, {})
        search.page(conn, {}, "newest", None, 100)

    # Windows 上 process_time 步长约 15.6ms，单次量不出 10ms 差别；每轮连跑多遍均摊，既保留 CPU 用时口径又把步长误差压到 ~1.3ms
    rounds, reps = (5, 12) if sys.platform == "win32" else (7, 1)

    def timed_ms(fn):
        t0 = time.process_time()
        for _ in range(reps):
            fn()
        return (time.process_time() - t0) * 1000 / reps

    off_tls, on_tls, off_pgs, on_pgs = [], [], [], []
    for _ in range(rounds):
        settings.update(library.store, {"tuck_screenshots": False})
        off_tls.append(timed_ms(lambda: search.timeline(conn, {})))
        off_pgs.append(timed_ms(lambda: search.page(conn, {}, "newest", None, 100)))
        settings.update(library.store, {"tuck_screenshots": True})
        on_tls.append(timed_ms(lambda: search.timeline(conn, {})))
        on_pgs.append(timed_ms(lambda: search.page(conn, {}, "newest", None, 100)))

    mid = rounds // 2
    off_tl, on_tl = sorted(off_tls)[mid], sorted(on_tls)[mid]
    off_pg, on_pg = sorted(off_pgs)[mid], sorted(on_pgs)[mid]

    assert on_tl - off_tl <= 10.0, f"7 万张时间线开启收起慢了 {on_tl - off_tl:.2f}ms (off={off_tl:.2f}ms, on={on_tl:.2f}ms)"
    assert on_pg - off_pg <= 10.0, f"7 万张首页开启收起慢了 {on_pg - off_pg:.2f}ms (off={off_pg:.2f}ms, on={on_pg:.2f}ms)"


def test_tuck_burst_and_copies_stack_untuck_cleanup_and_cover(library, client, tmp_path):
    """修改单第 1 条：整叠连拍与重复副本一起收放、放回时自动不收的清 mark/link 重新叠好、_bursts 没收起优先于 marked。"""
    import shutil
    from pinejay import similar

    dup_dir = tmp_path / "dup_folder"
    dup_dir.mkdir()
    dup_fid = folders.add(library.store, str(dup_dir), name="副本夹")

    # 3 张连拍（同一相机、同一秒、相同画面）+ 第 1 张的完全相同副本
    make_photo(library.root / "b1.jpg", seed=101, taken="2024-05-01T10:00:00", make="Sony", model="A7M4")
    make_photo(library.root / "b2.jpg", seed=101, taken="2024-05-01T10:00:01", make="Sony", model="A7M4")
    make_photo(library.root / "b3.jpg", seed=101, taken="2024-05-01T10:00:02", make="Sony", model="A7M4")
    # 轻微改字节让 b2/b3 不被 copies 合并，但画面几乎相同会被 similar 叠成连拍
    for idx, name in enumerate(("b2.jpg", "b3.jpg"), 1):
        p = library.root / name
        with Image.open(p) as im:
            im2 = im.copy()
            im2.putpixel((idx, idx), (10 * idx, 20 * idx, 30 * idx))
            exif = im.info.get("exif")
            im2.save(p, format="JPEG", quality=92, exif=exif)
    shutil.copy2(library.root / "b1.jpg", dup_dir / "b1_copy.jpg")
    _make_png(library.root / "Screenshot_stack.png", size=(300, 600))
    library.index()

    b1 = library.id("b1.jpg")
    b2 = library.id("b2.jpg")
    b3 = library.id("b3.jpg")
    b1_dup = library.id("b1_copy.jpg")
    shot = library.id("Screenshot_stack.png")
    conn = library.store.conn

    # 给 b1 最高清晰度，确保 b1 是连拍封面且 b1_dup 是 b1 的副本
    with library.store.tx() as c:
        for pid, sharp in ((b1, 50.0), (b2, 30.0), (b3, 10.0)):
            cid = c.execute("SELECT content_id FROM photos WHERE id=?", (pid,)).fetchone()[0]
            c.execute("UPDATE contents SET sharp=? WHERE id=?", (sharp, cid))
    similar.refresh(library.store)
    assert conn.execute("SELECT like_of, like_kind FROM photos WHERE id=?", (b2,)).fetchone()[:2] == (b1, "burst")
    assert conn.execute("SELECT like_of, like_kind FROM photos WHERE id=?", (b3,)).fetchone()[:2] == (b1, "burst")
    assert conn.execute("SELECT copy_of FROM photos WHERE id=?", (b1_dup,)).fetchone()[0] == b1

    # 1) 对连拍里任意一张（子帧 b2）点收起 -> 整叠连拍 + 重复副本全部一起收起
    assert client.post("/api/v1/photos/tuck", json={"photo_ids": [b2], "tucked": True}).status_code == 200
    for pid in (b1, b2, b3, b1_dup):
        assert conn.execute("SELECT tucked FROM photos WHERE id=?", (pid,)).fetchone()[0] == 1
    assert client.get("/api/v1/photos").json()["total"] == 0

    # 2) 放回时自动判断本来就不收 -> 清掉 marks.tucked 并删除无其他内容的 mark 和 link，连拍重新叠成 1 张
    assert client.post("/api/v1/photos/tuck", json={"photo_ids": [b2], "tucked": False}).status_code == 200
    for pid in (b1, b2, b3, b1_dup):
        assert conn.execute("SELECT tucked FROM photos WHERE id=?", (pid,)).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM u.links WHERE photo_id IN (?,?,?,?)", (b1, b2, b3, b1_dup)).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM u.marks").fetchone()[0] == 0
    wall = client.get("/api/v1/photos").json()
    assert wall["total"] == 1 and wall["photos"][0]["id"] == b1 and wall["photos"][0]["burst"] == 3

    # 3) 若某张同时有星标，放回只清 marks.tucked 为 NULL，不删星标 mark
    userdata.set_star(library.store, [b1], True)
    userdata.set_tuck(library.store, [b1], True)
    userdata.set_tuck(library.store, [b1], False)
    row = conn.execute(
        "SELECT k.starred_at, k.tucked FROM u.links l JOIN u.marks k ON k.id=l.mark_id WHERE l.photo_id=?", (b1,)
    ).fetchone()
    assert row["starred_at"] is not None and row["tucked"] is None
    userdata.set_star(library.store, [b1], False)

    # 4) 自动判断会收的截图点放回 -> 记录 marks.tucked=0，重算不改回
    userdata.set_tuck(library.store, [shot], False)
    row = conn.execute(
        "SELECT k.tucked FROM u.links l JOIN u.marks k ON k.id=l.mark_id WHERE l.photo_id=?", (shot,)
    ).fetchone()
    assert row is not None and row["tucked"] == 0
    tuck.refresh(library.store)
    assert conn.execute("SELECT tucked FROM photos WHERE id=?", (shot,)).fetchone()[0] == 0

    # 5) _bursts 选封面时没收起的优先，排在 marked 前面：把最清晰且有 mark（keep_original）的 b1 判为文档自动收起 -> 封面改选 b2
    userdata.keep_original(library.store, b1, True)
    _set_vision(library.store, b1, scene=["文档截图"], sensitive_text=True, people_val="0", faces_identifiable=False)
    similar.refresh(library.store)
    assert conn.execute("SELECT tucked FROM photos WHERE id=?", (b1,)).fetchone()[0] == 1
    assert conn.execute("SELECT like_of FROM photos WHERE id=?", (b2,)).fetchone()[0] is None
    assert conn.execute("SELECT like_of, like_kind FROM photos WHERE id=?", (b1,)).fetchone()[:2] == (b2, "burst")
    assert conn.execute("SELECT like_of, like_kind FROM photos WHERE id=?", (b3,)).fetchone()[:2] == (b2, "burst")
    wall_ids = [p["id"] for p in client.get("/api/v1/photos").json()["photos"]]
    assert b2 in wall_ids and b1 not in wall_ids


def test_tuck_auto_album_defaults_covers_and_shares(library, client):
    """修改单第 2 条：自动相册默认按收起、显式 only/all 照写的来、封面与分享页一致、普通相册不变。"""
    make_photo(library.root / "normal_2024.jpg", seed=11, taken="2024-05-01T10:00:00", make="Sony", model="A7M4")
    _make_png(library.root / "Screenshot_2024.png", size=(300, 600))
    library.index()
    normal_pid = library.id("normal_2024.jpg")
    shot_pid = library.id("Screenshot_2024.png")
    # 让截图时间更新，若未收起它会被选为自动相册封面
    with library.store.tx() as c:
        c.execute("UPDATE photos SET taken_at='2024-06-01T10:00:00' WHERE id=?", (shot_pid,))

    # 1) 未写 tucked 的自动相册默认收起：1 张，封面是正常照片，分享页同样 1 张且拒绝截图
    a_hide = client.post("/api/v1/albums", json={"title": "2024照片", "filters": {"year": 2024}}).json()
    assert a_hide["photos"] == 1 and a_hide["cover_photo_id"] == normal_pid
    assert [p["id"] for p in client.get("/api/v1/photos", params={"album_id": a_hide["id"]}).json()["photos"]] == [normal_pid]
    sh_hide = client.post(f"/api/v1/albums/{a_hide['id']}/shares", json={"expires_days": 7}).json()
    assert [p["id"] for p in client.get(f"/api/v1/shared/{sh_hide['token']}/photos").json()["photos"]] == [normal_pid]
    assert client.get(f"/api/v1/shared/{sh_hide['token']}/photos/{shot_pid}/preview").status_code == 404

    # 2) 写了 tucked="only" 的自动相册：只含截图（不再是 0 张）
    a_only = client.post("/api/v1/albums", json={"title": "只看截图", "filters": {"tucked": "only"}}).json()
    assert a_only["photos"] == 1 and a_only["cover_photo_id"] == shot_pid
    assert [p["id"] for p in client.get("/api/v1/photos", params={"album_id": a_only["id"]}).json()["photos"]] == [shot_pid]
    sh_only = client.post(f"/api/v1/albums/{a_only['id']}/shares", json={"expires_days": 7}).json()
    assert [p["id"] for p in client.get(f"/api/v1/shared/{sh_only['token']}/photos").json()["photos"]] == [shot_pid]

    # 3) 写了 tucked="all" 的自动相册：2 张全含
    a_all = client.post("/api/v1/albums", json={"title": "全部2024", "filters": {"year": 2024, "tucked": "all"}}).json()
    assert a_all["photos"] == 2
    assert {p["id"] for p in client.get("/api/v1/photos", params={"album_id": a_all["id"]}).json()["photos"]} == {normal_pid, shot_pid}

    # 4) 普通相册不变：即使里面照片被手动收起，相册页和分享页仍正常显示
    a_man = client.post("/api/v1/albums", json={"title": "普通相册", "photo_ids": [normal_pid, shot_pid]}).json()
    userdata.set_tuck(library.store, [shot_pid], True)
    assert client.get(f"/api/v1/albums/{a_man['id']}").json()["photos"] == 2
    assert {p["id"] for p in client.get("/api/v1/photos", params={"album_id": a_man["id"]}).json()["photos"]} == {normal_pid, shot_pid}


def test_tuck_staleness_restore_folder_copies_stop_and_trips(library, client, cfg, tmp_path, monkeypatch):
    """修改单第 4 条：恢复备份清 tuck_ready 与空表 relink 清说明、移除/隐藏文件夹与副本换主、扫描中途停止、旅行联动刷新。"""
    from pinejay import copies, indexer, preview

    # 1) 建一次旅行（普通照片 + 1 张带 GPS 的单据），验证星标/说明变化翻转 tucked 时自动刷新旅行
    for d in range(1, 10):
        make_photo(library.root / f"home_{d}.jpg", seed=200 + d, taken=f"2024-03-{d:02d}T10:00:00",
                   make="Sony", model="A7M4", gps=(39.9042, 116.4074))
    for d in range(1, 10):
        make_photo(library.root / f"trip_{d}.jpg", seed=210 + d, taken=f"2024-08-{1 + d // 3:02d}T{10 + d:02d}:00:00",
                   make="Sony", model="A7M4", gps=(35.0116, 135.7681))
    make_photo(library.root / "trip_bill.jpg", seed=220, taken="2024-08-02T18:00:00",
               make="Apple", model="iPhone 15", gps=(35.0116, 135.7681))
    library.index()
    shot_trip = library.id("trip_bill.jpg")
    _set_vision(library.store, shot_trip, scene=["文档截图"], sensitive_text=True, people_val="0", faces_identifiable=False)
    assert library.store.conn.execute("SELECT tucked FROM photos WHERE id=?", (shot_trip,)).fetchone()[0] == 1
    assert trips.listing(library.store.conn)[0]["photos"] == 9

    # 给旅行里的单据加星标 -> 不再收起 -> 旅行自动变为 10 张；取消星标 -> 重新收起 -> 回到 9 张
    userdata.set_star(library.store, [shot_trip], True)
    assert trips.listing(library.store.conn)[0]["photos"] == 10
    userdata.set_star(library.store, [shot_trip], False)
    assert trips.listing(library.store.conn)[0]["photos"] == 9

    # 2) 恢复空 mark_files 的备份：重绑清 tuck_ready，空表 relink 清残留 photos.description 并重算 tucked 与旅行
    bak = userdata.backup(cfg)
    userdata.set_field(library.store, shot_trip, "description", "临时说明")
    assert library.store.conn.execute("SELECT tucked, description FROM photos WHERE id=?", (shot_trip,)).fetchone()[:2] == (0, "临时说明")
    assert trips.listing(library.store.conn)[0]["photos"] == 10
    library.store.close()
    userdata.restore(cfg, bak)
    library.store = Store(cfg)
    assert tuck.pending(library.store.conn) is True
    userdata.relink(library.store)
    assert tuck.pending(library.store.conn) is False
    assert library.store.conn.execute("SELECT tucked, description FROM photos WHERE id=?", (shot_trip,)).fetchone()[:2] == (1, None)
    assert trips.listing(library.store.conn)[0]["photos"] == 9

    # 3) 两文件夹有相同照片：先对 f1 主图手动收起，再把 f2 副本加入；f1 改 family_hidden 或移除后，新主图保留收起状态
    import shutil
    extra_dir = tmp_path / "extra_copy"
    extra_dir.mkdir()
    dup_src = library.root / "home_1.jpg"
    home1 = library.id("home_1.jpg")
    userdata.set_tuck(library.store, [home1], True)
    shutil.copy2(dup_src, extra_dir / "home_1_dup.jpg")
    f2 = folders.add(library.store, str(extra_dir), name="第二夹")
    library.index()
    home1_dup = library.id("home_1_dup.jpg")
    assert library.store.conn.execute("SELECT copy_of FROM photos WHERE id=?", (home1_dup,)).fetchone()[0] == home1
    # 给 f1 勾 family_hidden -> 副本换主照片为 home1_dup，tucked 必须仍为 1
    built = app.build(library.store, Indexer(library.store), token="tok")
    c_api = TestClient(built, base_url=BASE, headers={"Authorization": "Bearer tok", "Origin": BASE})
    assert c_api.patch(f"/api/v1/folders/{library.folder_id}", json={"family_hidden": True}).status_code == 200
    assert library.store.conn.execute("SELECT copy_of, tucked FROM photos WHERE id=?", (home1_dup,)).fetchone()[:2] == (None, 1)
    # 恢复 f1 再移除 f1 -> 剩下的 home1_dup 依然保持 tucked=1
    assert c_api.patch(f"/api/v1/folders/{library.folder_id}", json={"family_hidden": False}).status_code == 200
    assert c_api.delete(f"/api/v1/folders/{library.folder_id}").status_code == 204
    assert library.store.conn.execute("SELECT copy_of, tucked FROM photos WHERE id=?", (home1_dup,)).fetchone()[:2] == (None, 1)

    # 4) 扫描被停止时，已读出参数的新截图也要算完 tucked
    _make_png(extra_dir / "Screenshot_stopped.png", size=(300, 600))
    stop_ev = threading.Event()

    def stop_at_preview(ctx, limit, media=None):
        stop_ev.set()
        return 0

    monkeypatch.setattr(
        indexer, "FILE_STEPS",
        tuple((n, stop_at_preview if n == "preview" else fn) for n, fn in indexer.FILE_STEPS),
    )
    res = indexer.index_once(library.store, stop=stop_ev)
    assert res["stopped"] is True
    stopped_pid = library.store.conn.execute("SELECT id FROM photos WHERE stem='screenshot_stopped'").fetchone()[0]
    assert library.store.conn.execute("SELECT tucked FROM photos WHERE id=?", (stopped_pid,)).fetchone()[0] == 1


def test_tuck_mcp_and_family_people_understand_consistency(library, tmp_path):
    """修改单第 5 条：MCP search_photos 支持 tucked 参数并写入说明；家人看 in_photo 与 understand 不因隐藏文件夹出现口径差。"""
    import asyncio
    import json
    from pinejay import mcp_server

    sec_dir = tmp_path / "unrelated_secret"
    sec_dir.mkdir()
    sec_fid = folders.add(library.store, str(sec_dir), name="无关私密")
    make_photo(library.root / "normal.jpg", seed=1, taken="2024-06-01T10:00:00", make="Sony", model="A7")
    make_photo(sec_dir / "sec.jpg", seed=2, taken="2024-06-02T10:00:00", make="Sony", model="A7")
    _make_png(library.root / "Screenshot_only_face.png", size=(300, 600))
    library.index()
    shot_pid = library.id("Screenshot_only_face.png")

    # 给截图里放一个已命名人物（该人物只出现在这张收起截图里）
    with library.store.tx() as c:
        shot_cid = c.execute("SELECT content_id FROM photos WHERE id=?", (shot_pid,)).fetchone()[0]
        pid_person = c.execute("INSERT INTO u.people(name, hidden, created_at) VALUES('截图人', 0, ?)", (now(),)).lastrowid
        vec = np.ones(128, dtype=np.float32).tobytes()
        c.execute("INSERT INTO faces(content_id, x, y, w, h, score, vec, person_id) VALUES(?, 0.1, 0.1, 0.4, 0.4, 0.9, ?, ?)",
                  (shot_cid, vec, pid_person))
    settings.update(library.store, {"people_enabled": True})

    # 1) MCP search_photos 支持 tucked 参数并在说明里写明
    assert "tucked" in mcp_server.INSTRUCTIONS
    built_mcp = app.build(library.store, Indexer(library.store), token="tok")

    with TestClient(built_mcp, base_url=BASE, headers={"Authorization": "Bearer tok", "Origin": BASE}) as mc:
        def call_mcp(args: dict):
            r = mc.post("/mcp", headers={"Accept": "application/json, text/event-stream"}, json={
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "search_photos", "arguments": {**args, "contact_sheet": False}},
            })
            assert r.status_code == 200
            return json.loads(r.json()["result"]["content"][0]["text"])

        assert call_mcp({"formats": ["png"]})["total"] == 0
        only_res = call_mcp({"formats": ["png"], "tucked": "only"})
        assert only_res["total"] == 1 and only_res["photos"][0]["id"] == shot_pid
        all_res = call_mcp({"formats": ["png"], "tucked": "all"})
        assert all_res["total"] == 1 and all_res["photos"][0]["id"] == shot_pid

    # 2) 家人视角：无论是否有隐藏文件夹，in_photo 与 understand 都按 tuck.shown 过滤，绝不出现口径差
    auth.set_password(library.store, OWNER_PW)
    auth.save_role(library.store, {"name": "家人", "password": FAMILY_PW})
    built = app.build(library.store, Indexer(library.store), token=None)
    owner = TestClient(built, base_url=BASE, headers={"Origin": BASE})
    fam = TestClient(built, base_url=BASE, headers={"Origin": BASE})
    assert owner.post("/api/v1/session", json={"password": OWNER_PW}).status_code == 200
    assert fam.post("/api/v1/session", json={"password": FAMILY_PW}).status_code == 200

    # 无隐藏文件夹时
    assert fam.get(f"/api/v1/photos/{shot_pid}").json()["people"] == []
    assert fam.get("/api/v1/photos/understand", params={"q": "截图人"}).json()["parts"] == []

    # 把无关文件夹设为不给家人看后，结果完全一致
    assert owner.patch(f"/api/v1/folders/{sec_fid}", json={"family_hidden": True}).status_code == 200
    assert fam.get(f"/api/v1/photos/{shot_pid}").json()["people"] == []
    assert fam.get("/api/v1/photos/understand", params={"q": "截图人"}).json()["parts"] == []


def test_tuck_does_not_break_burst_or_copy_folding(library, client, tmp_path):
    """只含 tucked 的标记不算“用户动过这张”：收起/放回连拍和带副本照片时不散开、不冒副本；加过星标的副本照旧单独显示。"""
    import shutil

    # 1) 普通连拍 3 帧
    for i in range(3):
        make_photo(library.root / f"burst_{i}.jpg", seed=500, taken=f"2024-06-01T10:00:0{i}",
                   make="Sony", model="A7M4", note=f"b{i}")
    # 2) 单据连拍 3 帧（稍后全部打上文档截图看图结果，自动收起）
    for i in range(3):
        make_photo(library.root / f"doc_burst_{i}.jpg", seed=510, taken=f"2024-06-02T10:00:0{i}",
                   make="Sony", model="A7M4", note=f"d{i}")
    # 3) 带跨目录副本的普通照片（含公开副本与隐藏文件夹副本）
    dup_src = make_photo(library.root / "dup_photo.jpg", seed=520, taken="2024-06-03T10:00:00", make="Sony", model="A7M4")
    # 4) 带跨目录副本的截图
    shot_src = _make_png(library.root / "Screenshot_dup.png", size=(300, 600))
    # 5) 带 2 份副本的普通照片（其中 1 份副本稍后加星标，另 1 份不加）
    star_src = make_photo(library.root / "star_dup.jpg", seed=530, taken="2024-06-04T10:00:00", make="Sony", model="A7M4")

    pub_copy = tmp_path / "pub_copy"
    hid_copy = tmp_path / "hid_copy"
    pub_copy.mkdir()
    hid_copy.mkdir()
    for src in (dup_src, shot_src, star_src):
        shutil.copy2(src, pub_copy / f"copy_{src.name}")
        shutil.copy2(src, hid_copy / f"hid_{src.name}")
    folders.add(library.store, str(pub_copy), name="公开备份")
    hid_fid = folders.add(library.store, str(hid_copy), name="私密备份")
    folders.update(library.store, hid_fid, {"family_hidden": True})

    library.index()
    store = library.store
    for i in range(3):
        _set_vision(store, library.id(f"doc_burst_{i}.jpg"), scene=["文档截图"], sensitive_text=True, people_val="0", faces_identifiable=False)

    # 给 star_dup 的私密备份副本加星标（不加星的公开备份副本仍隐藏）
    star_hid_pid = store.conn.execute(
        "SELECT photo_id FROM files WHERE folder_id=? AND rel_path='hid_star_dup.jpg'", (hid_fid,)
    ).fetchone()[0]
    star_pub_pid = library.id("copy_star_dup.jpg")
    star_main_pid = library.id("star_dup.jpg")
    userdata.set_star(store, [star_hid_pid], True)

    burst_cover = store.conn.execute(
        "SELECT id FROM photos WHERE stem LIKE 'burst_%' AND like_of IS NULL"
    ).fetchone()[0]
    doc_cover = store.conn.execute(
        "SELECT id FROM photos WHERE stem LIKE 'doc_burst_%' AND like_of IS NULL"
    ).fetchone()[0]
    dup_main = library.id("dup_photo.jpg")
    shot_main = library.id("Screenshot_dup.png")

    auto_album = client.post("/api/v1/albums", json={"title": "全部照片", "filters": {"media": "photo"}}).json()

    def counts():
        lib = client.get("/api/v1/library").json()
        wall = client.get("/api/v1/photos").json()
        rawlab = client.get("/api/v1/photos", params={"include": "file"}).json()
        tucked = client.get("/api/v1/photos", params={"tucked": "only"}).json()
        tl_total = sum(m["count"] for m in client.get("/api/v1/photos/timeline").json()["months"])
        hi_year = client.get("/api/v1/photos/highlights", params={"by": "year"}).json()["total"]
        hi_month = client.get("/api/v1/photos/highlights", params={"by": "month"}).json()["total"]
        facets = client.get("/api/v1/photos/facets").json()
        alb = client.get(f"/api/v1/albums/{auto_album['id']}").json()["photos"]
        assert lib["photos"] == wall["total"] == rawlab["total"] == tl_total == hi_year == hi_month == alb
        assert lib["tucked"] == tucked["total"] == facets["tucked"]
        return wall["total"], tucked["total"], wall["photos"], tucked["photos"]

    # 初始：主墙 4 张（普通连拍 1 叠 + dup_photo 1 + star_dup 主图 1 + star_dup 加星副本 1）；已收起 2 张（单据连拍 1 叠 + 截图 1）
    w0, t0, _, _ = counts()
    assert (w0, t0) == (4, 2)

    # 情况 1：普通连拍收起再放回
    assert client.post("/api/v1/photos/tuck", json={"photo_ids": [burst_cover], "tucked": True}).status_code == 200
    w, t, _, t_list = counts()
    assert (w, t) == (3, 3)
    assert [p for p in t_list if p["id"] == burst_cover][0]["burst"] == 3
    assert client.post("/api/v1/photos/tuck", json={"photo_ids": [burst_cover], "tucked": False}).status_code == 200
    assert counts()[:2] == (w0, t0)

    # 情况 2：单据连拍放回照片墙再收起
    assert client.post("/api/v1/photos/tuck", json={"photo_ids": [doc_cover], "tucked": False}).status_code == 200
    w, t, w_list, _ = counts()
    assert (w, t) == (5, 1)
    assert [p for p in w_list if p["id"] == doc_cover][0]["burst"] == 3
    assert client.post("/api/v1/photos/tuck", json={"photo_ids": [doc_cover], "tucked": True}).status_code == 200
    assert counts()[:2] == (w0, t0)

    # 情况 3：带副本的照片收起再放回（两份副本都不冒出）
    assert client.post("/api/v1/photos/tuck", json={"photo_ids": [dup_main], "tucked": True}).status_code == 200
    assert counts()[:2] == (3, 3)
    assert client.post("/api/v1/photos/tuck", json={"photo_ids": [dup_main], "tucked": False}).status_code == 200
    assert counts()[:2] == (w0, t0)

    # 情况 4：带副本的截图放回照片墙再收起（两份副本都不冒出，且副本上仍记有 tucked=0 防换主丢失）
    assert client.post("/api/v1/photos/tuck", json={"photo_ids": [shot_main], "tucked": False}).status_code == 200
    assert counts()[:2] == (5, 1)
    shot_marks = store.conn.execute(
        """SELECT COUNT(*) FROM u.links l JOIN u.marks k ON k.id=l.mark_id
           WHERE l.photo_id IN (SELECT id FROM photos WHERE id=? OR copy_of=?) AND k.tucked=0""",
        (shot_main, shot_main),
    ).fetchone()[0]
    assert shot_marks == 3
    assert client.post("/api/v1/photos/tuck", json={"photo_ids": [shot_main], "tucked": True}).status_code == 200
    assert counts()[:2] == (w0, t0)

    # 情况 5：副本里有一张加过星标 -> 收起后主图与加星副本都显示在“已收起”，未加星的公开备份副本绝不冒出；放回完全还原
    assert client.post("/api/v1/photos/tuck", json={"photo_ids": [star_main_pid], "tucked": True}).status_code == 200
    w, t, w_list, t_list = counts()
    assert (w, t) == (2, 4)
    t_ids = {p["id"] for p in t_list}
    assert {star_main_pid, star_hid_pid} <= t_ids and star_pub_pid not in t_ids
    assert client.post("/api/v1/photos/tuck", json={"photo_ids": [star_main_pid], "tucked": False}).status_code == 200
    w, t, w_list, _ = counts()
    assert (w, t) == (w0, t0)
    w_ids = {p["id"] for p in w_list}
    assert {star_main_pid, star_hid_pid} <= w_ids and star_pub_pid not in w_ids
