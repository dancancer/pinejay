"""截图和证件默认收起：规则表、显示范围、用户手动覆写、增量重算、家人/分享、升级与 7 万张测速。"""
import sqlite3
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
    # 建一本自动相册包含截图并分享，确认分享相册完全不受收起影响
    auto_alb = userdata.create_album(library.store, "全部分享", [], filters={"formats": ["png"]})

    auth.set_password(library.store, OWNER_PW)
    auth.set_family_password(library.store, FAMILY_PW)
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

    # 分享相册不受收起影响：自动相册里的两张截图照常显示
    share = owner.post(f"/api/v1/albums/{auto_alb}/shares", json={"expires_days": 7, "allow_download": False}).json()
    assert anon.get(f"/api/v1/shared/{share['token']}/photos").json()["total"] == 2
    assert {p["id"] for p in anon.get(f"/api/v1/shared/{share['token']}/photos").json()["photos"]} == {vis_shot, sec_shot}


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

    def spy_refresh(store, *, content_ids=None, photo_ids=None):
        seen_ids.append(content_ids)
        return real_refresh(store, content_ids=content_ids, photo_ids=photo_ids)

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
        c.executescript("ALTER TABLE photos DROP COLUMN tucked; DELETE FROM state WHERE key='tuck_ready'; PRAGMA user_version=8;")
    c.close()
    with sqlite3.connect(cfg.user_db) as c:
        c.executescript("ALTER TABLE marks DROP COLUMN tucked; PRAGMA user_version=7;")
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

    def timed_ms(fn):
        t0 = time.process_time()
        fn()
        return (time.process_time() - t0) * 1000

    off_tls, on_tls, off_pgs, on_pgs = [], [], [], []
    for _ in range(7):
        settings.update(library.store, {"tuck_screenshots": False})
        off_tls.append(timed_ms(lambda: search.timeline(conn, {})))
        off_pgs.append(timed_ms(lambda: search.page(conn, {}, "newest", None, 100)))
        settings.update(library.store, {"tuck_screenshots": True})
        on_tls.append(timed_ms(lambda: search.timeline(conn, {})))
        on_pgs.append(timed_ms(lambda: search.page(conn, {}, "newest", None, 100)))

    off_tl, on_tl = sorted(off_tls)[3], sorted(on_tls)[3]
    off_pg, on_pg = sorted(off_pgs)[3], sorted(on_pgs)[3]

    assert on_tl - off_tl <= 10.0, f"7 万张时间线开启收起慢了 {on_tl - off_tl:.2f}ms (off={off_tl:.2f}ms, on={on_tl:.2f}ms)"
    assert on_pg - off_pg <= 10.0, f"7 万张首页开启收起慢了 {on_pg - off_pg:.2f}ms (off={off_pg:.2f}ms, on={on_pg:.2f}ms)"
