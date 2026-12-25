"""家人只读密码、隐藏文件夹零泄漏、路由权限表全覆盖与相册分享测试。"""
import io
import json
import time
from datetime import datetime, timedelta

import numpy as np
import pytest
from PIL import Image
from starlette.testclient import TestClient

from pinejay import api, app, auth, embed, folders, people, search, settings, shares, trips, userdata
from pinejay.indexer import Indexer
from pinejay.store import now

from .conftest import BASE, make_photo

OWNER_PW = "owner-secret-1234"
FAMILY_PW = "family-readonly-5678"
FAMILY_PW2 = "family-changed-9999"

# 家人允许访问的全部接口集合；路由表里新加任何标为 family 的接口都必须登记并纳入下面的隐藏文件夹泄漏测试
COVERED_FAMILY_ROUTES = {
    ("DELETE", "/session"),
    ("GET", "/library"),
    ("GET", "/photos"),
    ("GET", "/photos/timeline"),
    ("GET", "/photos/facets"),
    ("GET", "/photos/understand"),
    ("GET", "/photos/map"),
    ("GET", "/photos/{id:int}"),
    ("GET", "/photos/{id:int}/small"),
    ("GET", "/photos/{id:int}/thumb"),
    ("GET", "/photos/{id:int}/preview"),
    ("GET", "/photos/{id:int}/video"),
    ("GET", "/files/{id:int}/original"),
    ("GET", "/trips"),
    ("GET", "/albums"),
    ("GET", "/albums/{id:int}"),
    ("GET", "/folders"),
    ("GET", "/folders/{id:int}/children"),
    ("GET", "/people"),
    ("GET", "/people/{id:int}"),
    ("GET", "/people/{id:int}/face"),
}

EXPECTED_PUBLIC_ROUTES = {
    ("GET", "/health"),
    ("GET", "/session"),
    ("POST", "/session"),
    ("GET", "/shared/{token:str}"),
    ("GET", "/shared/{token:str}/photos"),
    ("GET", "/shared/{token:str}/photos/{id:int}/small"),
    ("GET", "/shared/{token:str}/photos/{id:int}/thumb"),
    ("GET", "/shared/{token:str}/photos/{id:int}/preview"),
    ("GET", "/shared/{token:str}/photos/{id:int}/video"),
    ("GET", "/shared/{token:str}/files/{id:int}"),
}


def _pw_app(store):
    auth.set_password(store, OWNER_PW)
    return app.build(store, Indexer(store), token=None)


def _login(built, password: str) -> TestClient:
    c = TestClient(built, base_url=BASE, raise_server_exceptions=False, headers={"Origin": BASE})
    r = c.post("/api/v1/session", json={"password": password})
    assert r.status_code == 200, r.text
    return c


def _sample_path(path: str) -> str:
    return path.replace("{id:int}", "1").replace("{snapshot_id:int}", "1").replace("{fingerprint:str}", "a" * 64).replace("{token:str}", "badtoken")


def test_family_password_lifecycle_and_shared_lockout(library, client):
    # 桌面版（token 模式）没有家人密码接口
    assert client.get("/api/v1/family-password").status_code == 404
    assert client.put("/api/v1/family-password", json={"password": FAMILY_PW}).status_code == 404
    assert client.delete("/api/v1/family-password").status_code == 404

    built = _pw_app(library.store)
    owner = _login(built, OWNER_PW)
    assert owner.get("/api/v1/session").json() == {"authenticated": True, "mode": "password", "role": "owner"}
    assert owner.get("/api/v1/family-password").json() == {"enabled": False}

    # 不能和主人密码相同，也不能太短
    assert owner.put("/api/v1/family-password", json={"password": OWNER_PW}).json()["error"]["code"] == "same_password"
    assert owner.put("/api/v1/family-password", json={"password": "short"}).json()["error"]["code"] == "weak_password"

    # 启用家人密码并登录
    assert owner.put("/api/v1/family-password", json={"password": FAMILY_PW}).json() == {"enabled": True}
    assert owner.get("/api/v1/family-password").json() == {"enabled": True}
    fam = _login(built, FAMILY_PW)
    assert fam.get("/api/v1/session").json() == {"authenticated": True, "mode": "password", "role": "family"}

    # 主人改密码也不能撞上家人密码
    assert owner.put("/api/v1/password", json={"current": OWNER_PW, "new": FAMILY_PW}).json()["error"]["code"] == "same_password"

    # 改家人密码后，已登录的家人立刻退出，主人不受影响
    assert owner.put("/api/v1/family-password", json={"password": FAMILY_PW2}).status_code == 200
    assert fam.get("/api/v1/library").status_code == 401
    assert owner.get("/api/v1/library").status_code == 200

    # 用新密码登录，再停用家人密码 -> 立刻退出
    fam2 = _login(built, FAMILY_PW2)
    assert fam2.get("/api/v1/library").status_code == 200
    assert owner.delete("/api/v1/family-password").status_code == 204
    assert owner.get("/api/v1/family-password").json() == {"enabled": False}
    assert fam2.get("/api/v1/library").status_code == 401

    # 两种密码共用一套试错计数与锁定
    assert owner.put("/api/v1/family-password", json={"password": FAMILY_PW}).status_code == 200
    anon = TestClient(built, base_url=BASE, raise_server_exceptions=False, headers={"Origin": BASE})
    for _ in range(auth.FREE_FAILURES):
        assert anon.post("/api/v1/session", json={"password": "wrong-pass"}).status_code == 401
    # 被锁后无论输主人密码还是家人密码都是 429
    assert anon.post("/api/v1/session", json={"password": FAMILY_PW}).status_code == 429
    assert anon.post("/api/v1/session", json={"password": OWNER_PW}).status_code == 429


def test_route_table_enforces_owner_by_default_and_covers_all_family_routes(library):
    built = _pw_app(library.store)
    auth.set_family_password(library.store, FAMILY_PW)
    fam = _login(built, FAMILY_PW)

    all_routes = api.routes(library.store, Indexer(library.store), auth.Auth(library.store, None))
    family_routes = set()
    public_routes = set()
    owner_routes = []
    for r in all_routes:
        level = getattr(r.endpoint, "access_level", "owner")
        methods = [m for m in r.methods if m != "HEAD"]
        for m in methods:
            key = (m, r.path)
            if level == "public":
                public_routes.add(key)
            elif level == "family":
                family_routes.add(key)
            else:
                owner_routes.append(key)

    assert public_routes == EXPECTED_PUBLIC_ROUTES
    assert family_routes == COVERED_FAMILY_ROUTES, f"路由表与覆盖清单不一致：{family_routes ^ COVERED_FAMILY_ROUTES}"
    assert len(owner_routes) > 30

    # 逐条验证：没标 family/public 的接口，家人访问一律 403
    for method, path in owner_routes:
        url = "/api/v1" + _sample_path(path)
        kw = {"json": {}} if method in ("POST", "PUT", "PATCH") else {}
        resp = fam.request(method, url, **kw)
        assert resp.status_code == 403, f"家人访问 {method} {path} 应为 403，实际 {resp.status_code}: {resp.text}"

    # /mcp（AI 助手接口）家人同样必须 403
    for method in ("GET", "POST", "DELETE"):
        kw = {"json": {"jsonrpc": "2.0", "id": 1, "method": "initialize"}} if method == "POST" else {}
        resp = fam.request(method, "/mcp", **kw)
        assert resp.status_code == 403, f"家人访问 {method} /mcp 应为 403，实际 {resp.status_code}"


def test_hidden_folder_completely_invisible_to_family(library, tmp_path):
    # 可见文件夹（北京）与隐藏文件夹（东京）
    secret_root = tmp_path / "SecretVaultDir"
    secret_root.mkdir()
    secret_fid = folders.add(library.store, str(secret_root), name="私密卷")
    vis_fid = library.folder_id

    # 可见照片：10 张在北京（形成常住地）+ 1 张带独立相机
    for d in range(1, 12):
        make_photo(library.root / f"beijing/vis_{d:02d}.jpg", seed=100 + d,
                   taken=f"2024-03-{d:02d}T10:00:00", make="Canon", model="R6", gps=(39.9042, 116.4074))
    # 隐藏照片：连续 3 天在拉萨（形成仅隐藏文件夹里的旅行）+ 独特相机/文件名/描述
    for d in range(1, 10):
        make_photo(secret_root / f"lhasa/SECRET_SHOT_{d:02d}.jpg", seed=500 + d,
                   taken=f"2024-06-{1 + d // 3:02d}T{10 + d:02d}:00:00",
                   make="SecretCam", model="VaultX9", gps=(29.6525, 91.1721))
    library.index()

    vis_ids = [r[0] for r in library.store.conn.execute("SELECT id FROM photos WHERE folder_id=? ORDER BY id", (vis_fid,))]
    sec_ids = [r[0] for r in library.store.conn.execute("SELECT id FROM photos WHERE folder_id=? ORDER BY id", (secret_fid,))]
    vis_pid, sec_pid = vis_ids[0], sec_ids[0]
    sec_file_id = library.store.conn.execute("SELECT id FROM files WHERE photo_id=?", (sec_pid,)).fetchone()[0]
    vis_file_id = library.store.conn.execute("SELECT id FROM files WHERE photo_id=?", (vis_pid,)).fetchone()[0]

    # 往隐藏照片写说明、星标、连拍、视频占位
    userdata.set_star(library.store, [vis_pid, sec_pid], True)
    userdata.set_field(library.store, sec_pid, "description", "机密备注SECRET_DESC")
    search.refresh_texts(library.store)
    with library.store.tx() as c:
        # 人物：SecretOnly 只在隐藏照片出现；BothPerson 两边都有，但在隐藏照片里脸更大
        vis_cid = c.execute("SELECT content_id FROM photos WHERE id=?", (vis_pid,)).fetchone()[0]
        sec_cid = c.execute("SELECT content_id FROM photos WHERE id=?", (sec_pid,)).fetchone()[0]
        p_sec_only = c.execute("INSERT INTO u.people(name, hidden, created_at) VALUES('密友阿藏', 0, ?)", (now(),)).lastrowid
        p_both = c.execute("INSERT INTO u.people(name, hidden, created_at) VALUES('共用小明', 0, ?)", (now(),)).lastrowid
        vec = np.ones(128, dtype=np.float32).tobytes()
        c.execute("INSERT INTO faces(content_id, x, y, w, h, score, vec, person_id) VALUES(?, 0.1, 0.1, 0.5, 0.5, 0.99, ?, ?)", (sec_cid, vec, p_sec_only))
        vis_face_id = c.execute("INSERT INTO faces(content_id, x, y, w, h, score, vec, person_id) VALUES(?, 0.1, 0.1, 0.2, 0.2, 0.9, ?, ?)", (vis_cid, vec, p_both)).lastrowid
        sec_face_id = c.execute("INSERT INTO faces(content_id, x, y, w, h, score, vec, person_id) VALUES(?, 0.1, 0.1, 0.8, 0.8, 0.99, ?, ?)", (sec_cid, vec, p_both)).lastrowid
        # 构造一条隐藏视频占位
        c.execute("UPDATE photos SET is_video=1 WHERE id=?", (sec_ids[-1],))
        # 写入嵌入向量以测试 similar_to
        evec = np.ones(4, dtype=np.float32).tobytes()
        c.execute("INSERT OR REPLACE INTO state(key, value) VALUES('embed_model', 'chinese-clip-vit-b16-q8')")
        for cid in (vis_cid, sec_cid):
            c.execute("INSERT OR REPLACE INTO embeddings(content_id, model, vec) VALUES(?, 'chinese-clip-vit-b16-q8', ?)", (cid, evec))
    settings.update(library.store, {"people_enabled": True})
    search.refresh_texts(library.store)
    trips.refresh(library.store)

    # 相册：仅隐藏相册、仅隐藏自动相册、混合相册（封面故意设成隐藏照片）
    sec_album = userdata.create_album(library.store, "绝密相册SecretAlb", [sec_pid])
    sec_auto = userdata.create_album(library.store, "绝密自动相册", [], filters={"camera": "SecretCam VaultX9"})
    mix_album = userdata.create_album(library.store, "家庭相册", [vis_pid, sec_pid])
    userdata.update_album(library.store, mix_album, {"cover_photo_id": sec_pid})

    # 确认主人确实能看到全部（且主人的缓存 trips、search_vocab 已生成）
    built = _pw_app(library.store)
    auth.set_family_password(library.store, FAMILY_PW)
    owner = _login(built, OWNER_PW)
    assert owner.get("/api/v1/trips").json()["trips"]  # 主人缓存里已有拉萨旅行
    assert any(a["id"] == sec_album for a in owner.get("/api/v1/albums").json()["albums"])
    assert any(p["name"] == "密友阿藏" for p in owner.get("/api/v1/people").json()["people"])
    owner_both = next(p for p in owner.get("/api/v1/people").json()["people"] if p["id"] == p_both)
    assert f"v={sec_face_id}" in owner_both["face_url"]

    # 勾选隐藏文件夹
    r = owner.patch(f"/api/v1/folders/{secret_fid}", json={"family_hidden": True})
    assert r.status_code == 200 and r.json()["family_hidden"] is True

    fam = _login(built, FAMILY_PW)
    # 逐一调用 COVERED_FAMILY_ROUTES 中的所有读接口并收集响应，严查零泄漏
    payloads = []
    lib_json = fam.get("/api/v1/library").json()
    payloads.append(lib_json)
    assert lib_json["photos"] == len(vis_ids) and lib_json["videos"] == 0
    assert lib_json["starred"] == 1 and lib_json["copies"] == 0 and lib_json["todo_album_id"] is None
    assert lib_json["albums"] == 1

    photos_json = fam.get("/api/v1/photos", params={"limit": 500}).json()
    payloads.append(photos_json)
    assert photos_json["total"] == len(vis_ids)
    assert {p["id"] for p in photos_json["photos"]} == set(vis_ids)
    assert fam.get("/api/v1/photos", params={"folder_id": secret_fid}).json()["total"] == 0
    assert fam.get("/api/v1/photos", params={"q": "SECRET_DESC"}).json()["total"] == 0
    assert fam.get("/api/v1/photos", params={"album_id": sec_album}).json()["total"] == 0
    assert fam.get("/api/v1/photos", params={"person_id": p_sec_only}).json()["total"] == 0

    tl_json = fam.get("/api/v1/photos/timeline").json()
    payloads.append(tl_json)
    assert tl_json["total"] == len(vis_ids)

    facets_json = fam.get("/api/v1/photos/facets").json()
    payloads.append(facets_json)
    assert not any("SecretCam" in c["value"] for c in facets_json["cameras"])
    assert not any("拉萨" in (p.get("city") or "") or "西藏" in (p.get("province") or "") for p in facets_json["places"])

    for q_text in ("密友阿藏", "拉萨", "SecretCam", "SECRET_SHOT_01"):
        u = fam.get("/api/v1/photos/understand", params={"q": q_text}).json()
        payloads.append(u["parts"])
        assert u["parts"] == [], f"understand 泄露了隐藏词 {q_text}: {u}"

    map_json = fam.get("/api/v1/photos/map", params={"zoom": 4}).json()
    payloads.append(map_json)
    assert map_json["total"] == len(vis_ids)
    assert all(pt["photo_id"] in vis_ids for pt in map_json["points"])

    # 单张照片、图片、视频、原文件
    assert fam.get(f"/api/v1/photos/{sec_pid}").status_code == 404
    assert fam.get(f"/api/v1/photos/{sec_pid}/small").status_code == 404
    assert fam.get(f"/api/v1/photos/{sec_pid}/thumb").status_code == 404
    assert fam.get(f"/api/v1/photos/{sec_pid}/preview").status_code == 404
    assert fam.get(f"/api/v1/photos/{sec_ids[-1]}/video").status_code == 404
    assert fam.get(f"/api/v1/files/{sec_file_id}/original").status_code == 404

    vis_detail = fam.get(f"/api/v1/photos/{vis_pid}").json()
    payloads.append(vis_detail)
    assert "path" not in vis_detail["folder"] and vis_detail["folder"]["name"]
    assert vis_detail["copies"] == [] and vis_detail["edits"] == [] and vis_detail["problems"] == []
    assert fam.get(f"/api/v1/photos/{vis_pid}/small").status_code == 200
    assert fam.get(f"/api/v1/photos/{vis_pid}/thumb").status_code == 200
    assert fam.get(f"/api/v1/photos/{vis_pid}/preview").status_code == 200
    assert fam.get(f"/api/v1/files/{vis_file_id}/original").status_code == 200

    # 旅行：不复用主人的缓存，拉萨旅行消失
    trips_json = fam.get("/api/v1/trips").json()
    payloads.append(trips_json)
    assert trips_json["trips"] == []

    # 相册：仅隐藏相册和自动相册消失，混合相册只计可见照片且封面回退到可见照片
    albums_json = fam.get("/api/v1/albums").json()
    payloads.append(albums_json)
    assert [a["id"] for a in albums_json["albums"]] == [mix_album]
    assert albums_json["albums"][0]["photos"] == 1
    assert albums_json["albums"][0]["cover_photo_id"] == vis_pid
    assert fam.get(f"/api/v1/albums/{sec_album}").status_code == 404
    assert fam.get(f"/api/v1/albums/{sec_auto}").status_code == 404
    assert fam.get(f"/api/v1/albums/{mix_album}").json()["cover_photo_id"] == vis_pid

    # 人物：仅隐藏人物消失且 404；共用人物只计可见照片且头像改为可见照片里的脸
    people_json = fam.get("/api/v1/people").json()
    payloads.append(people_json)
    assert [p["id"] for p in people_json["people"]] == [p_both]
    assert people_json["people"][0]["photos"] == 1
    assert f"v={vis_face_id}" in people_json["people"][0]["face_url"]
    assert fam.get("/api/v1/people", params={"hidden": "true"}).json()["people"] == []
    assert fam.get(f"/api/v1/people/{p_sec_only}").status_code == 404
    assert fam.get(f"/api/v1/people/{p_sec_only}/face").status_code == 404
    assert fam.get(f"/api/v1/people/{p_both}").json()["photos"] == 1
    face_r = fam.get(f"/api/v1/people/{p_both}/face")
    assert face_r.status_code == 200 and f"face-{p_both}-{vis_face_id}" in face_r.headers["etag"]

    # 文件夹：隐藏文件夹消失且 404；可见文件夹不露服务器完整路径
    folders_json = fam.get("/api/v1/folders").json()
    payloads.append(folders_json)
    assert [f["id"] for f in folders_json["folders"]] == [vis_fid]
    assert "path" not in folders_json["folders"][0]
    assert fam.get(f"/api/v1/folders/{secret_fid}/children").status_code == 404
    children_json = fam.get(f"/api/v1/folders/{vis_fid}/children").json()
    payloads.append(children_json)

    # 相似照片：查隐藏照片 404；查可见照片不出现隐藏照片；一句话搜索同样不出现隐藏照片
    settings.update(library.store, {"semantic_enabled": True})
    old_usable, old_installed, old_reader = embed.usable, embed.installed, embed.reader
    model = next(iter(embed.MODELS.values()))
    embed.installed = lambda: True
    embed.usable = lambda cfg, conn: model
    embed.reader = lambda cfg, m: type("R", (), {"query": lambda self, text: np.ones(4, dtype=np.float32)})()
    try:
        assert fam.get("/api/v1/photos", params={"similar_to": sec_pid}).status_code == 404
        sim_vis = fam.get("/api/v1/photos", params={"similar_to": vis_pid}).json()
        payloads.append(sim_vis)
        assert all(p["id"] not in sec_ids for p in sim_vis["photos"])
        sem_vis = fam.get("/api/v1/photos", params={"semantic": "SECRET_DESC"}).json()
        payloads.append(sem_vis)
        assert all(p["id"] not in sec_ids for p in sem_vis["photos"])
    finally:
        embed.usable, embed.installed, embed.reader = old_usable, old_installed, old_reader

    # 全部响应文本中绝不能出现被藏文件夹的任何信息或服务器路径
    dumped = json.dumps(payloads, ensure_ascii=False)
    for forbidden in ("SecretVaultDir", "私密卷", "SECRET_SHOT", "SecretCam", "VaultX9", "密友阿藏", "绝密相册", "拉萨", "西藏", "SECRET_DESC", str(library.root), str(secret_root)):
        assert forbidden not in dumped, f"家人响应里意外泄露了 {forbidden}"

    # 家人退出登录正常
    assert fam.delete("/api/v1/session").status_code == 204
    assert fam.get("/api/v1/library").status_code == 401


def test_album_sharing_minimal_fields_revocation_exif_free_and_security(library):
    make_photo(library.root / "trip/secret_file_name.jpg", seed=11,
               taken="2024-08-01T12:34:56", make="Leica", model="M11", gps=(35.0116, 135.7681), note="private note")
    make_photo(library.root / "trip/second.jpg", seed=12, taken="2024-08-02T09:00:00", make="Sony", model="A7M4")
    make_photo(library.root / "other/outside.jpg", seed=13, taken="2024-08-03T09:00:00", make="Nikon", model="Z8")
    library.index()
    p1, p2, p_out = library.id("trip/secret_file_name.jpg"), library.id("trip/second.jpg"), library.id("other/outside.jpg")
    f1 = library.store.conn.execute("SELECT id FROM files WHERE photo_id=?", (p1,)).fetchone()[0]
    f_out = library.store.conn.execute("SELECT id FROM files WHERE photo_id=?", (p_out,)).fetchone()[0]
    userdata.set_field(library.store, p1, "description", "不要泄露的说明")

    alb = userdata.create_album(library.store, "京都行", [p1, p2])
    auto_alb = userdata.create_album(library.store, "八月自动", [], filters={"month": "2024-08"})

    built = _pw_app(library.store)
    owner = _login(built, OWNER_PW)
    anon = TestClient(built, base_url=BASE, raise_server_exceptions=False)

    # 创建分享（默认不允许下载原图）
    created = owner.post(f"/api/v1/albums/{alb}/shares", json={"expires_days": 7, "allow_download": False})
    assert created.status_code == 201
    s1 = created.json()
    assert len(s1["token"]) >= 43 and s1["url"] == f"/s/{s1['token']}" and s1["allow_download"] is False
    assert s1["expires_at"] is not None
    assert [x["id"] for x in owner.get("/api/v1/shares").json()["shares"]] == [s1["id"]]
    assert [x["id"] for x in owner.get("/api/v1/shares", params={"album_id": alb}).json()["shares"]] == [s1["id"]]

    # 无需登录访问分享接口，校验安全头与最小字段白名单
    info = anon.get(f"/api/v1/shared/{s1['token']}")
    assert info.status_code == 200
    assert info.headers["x-robots-tag"] == "noindex, nofollow"
    assert info.headers["referrer-policy"] == "no-referrer"
    assert info.json() == {"title": "京都行", "photos": 2, "allow_download": False}

    pg = anon.get(f"/api/v1/shared/{s1['token']}/photos").json()
    assert pg["total"] == 2 and [p["id"] for p in pg["photos"]] == [p1, p2]
    allowed_keys = {"id", "width", "height", "date", "is_video", "color", "small_url", "thumb_url", "preview_url"}
    for entry in pg["photos"]:
        assert set(entry.keys()) == allowed_keys
        assert entry["date"] in ("2024-08-01", "2024-08-02")
    dumped = json.dumps(pg, ensure_ascii=False)
    for forbidden in ("secret_file_name", "Leica", "M11", "京都", "日本", "35.01", "135.76", "不要泄露", str(library.root)):
        assert forbidden not in dumped

    # 预览图可访问且不含 EXIF / GPS；相册外照片 404
    for sz in ("small", "thumb", "preview"):
        img_r = anon.get(f"/api/v1/shared/{s1['token']}/photos/{p1}/{sz}", headers={"Accept": "image/jpeg"})
        assert img_r.status_code == 200
        assert "no-cache" in img_r.headers["cache-control"]
        with Image.open(io.BytesIO(img_r.content)) as im:
            assert len(im.getexif()) == 0
            assert "exif" not in im.info and "gps" not in im.info
        assert anon.get(f"/api/v1/shared/{s1['token']}/photos/{p_out}/{sz}").status_code == 404

    # 未开启下载原图时禁止下载
    assert anon.get(f"/api/v1/shared/{s1['token']}/files/{f1}").status_code == 403

    # 移出相册后立刻看不到
    userdata.remove_from_album(library.store, alb, [p1])
    assert anon.get(f"/api/v1/shared/{s1['token']}/photos/{p1}/preview").status_code == 404
    assert anon.get(f"/api/v1/shared/{s1['token']}/photos").json()["total"] == 1

    # 允许下载原图的永久分享：下载名不泄露原文件名；相册外文件 404
    s2 = owner.post(f"/api/v1/albums/{auto_alb}/shares", json={"expires_days": None, "allow_download": True}).json()
    assert s2["expires_at"] is None and s2["allow_download"] is True
    pg2 = anon.get(f"/api/v1/shared/{s2['token']}/photos").json()
    assert pg2["total"] == 3 and pg2["photos"][0]["downloads"]
    dl = anon.get(f"/api/v1/shared/{s2['token']}/files/{f1}")
    assert dl.status_code == 200
    assert "secret_file_name" not in dl.headers["content-disposition"]
    assert f"photo-{p1}.jpg" in dl.headers["content-disposition"]

    # 自动相册按打开那一刻的内容算：把 p_out 改到别月后立刻不再包含
    with library.store.tx() as c:
        c.execute("UPDATE photos SET taken_at='2023-01-01T00:00:00' WHERE id=?", (p_out,))
    assert anon.get(f"/api/v1/shared/{s2['token']}/photos").json()["total"] == 2
    assert anon.get(f"/api/v1/shared/{s2['token']}/files/{f_out}").status_code == 404

    # 过期、收回、乱写全部返回同一个 404 文案
    assert owner.delete(f"/api/v1/shares/{s1['id']}").status_code == 204
    revoked_r = anon.get(f"/api/v1/shared/{s1['token']}")
    garbage_r = anon.get("/api/v1/shared/totally-invalid-token-xyz")
    with library.store.tx() as c:
        past = (datetime.now().astimezone() - timedelta(minutes=5)).isoformat(timespec="seconds")
        c.execute("UPDATE u.shares SET expires_at=? WHERE id=?", (past, s2["id"]))
    expired_r = anon.get(f"/api/v1/shared/{s2['token']}")
    for r in (revoked_r, garbage_r, expired_r):
        assert r.status_code == 404
        assert r.json()["error"]["message"] == shares.EXPIRED_MSG
    # 已过期的分享不再出现在有效列表里
    assert owner.get("/api/v1/shares").json()["shares"] == []

    # 主机名和跨站检查不放宽
    assert anon.get(f"/api/v1/shared/{s2['token']}", headers={"Host": "evil.example.com"}).status_code == 421
    assert anon.get(f"/api/v1/shared/{s2['token']}", headers={"Origin": "https://evil.example.com"}).status_code == 403
    assert anon.get(f"/api/v1/shared/{s2['token']}", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403


def test_family_70k_performance_overhead_under_10ms(library, tmp_path):
    """7 万张照片时，家人首页与时间线比主人多花不超过 10 毫秒。"""
    secret_root = tmp_path / "hidden70k"
    secret_root.mkdir()
    sec_fid = folders.add(library.store, str(secret_root), name="隐藏")
    folders.update(library.store, sec_fid, {"family_hidden": True})
    vis_fid = library.folder_id

    start = datetime(2018, 1, 1)
    t_now = now()
    rows = [
        (sec_fid if i % 14 == 0 else vis_fid, "d", f"p{i:06d}", t_now, (start + timedelta(minutes=i * 37)).isoformat(), "camera")
        for i in range(70_000)
    ]
    with library.store.tx() as c:
        c.executemany("INSERT INTO photos(folder_id, dir, stem, added_at, taken_at, taken_src) VALUES(?,?,?,?,?,?)", rows)

    conn = library.store.conn
    fam_acc = api.access.for_session(conn, {"role": "family"})
    # 预热缓存页
    search.timeline(conn, {}, access=api.access.OWNER)
    search.timeline(conn, {}, access=fam_acc)
    search.page(conn, {}, "newest", None, 100, access=api.access.OWNER)
    search.page(conn, {}, "newest", None, 100, access=fam_acc)

    def median_ms(fn, rounds=7):
        times = []
        for _ in range(rounds):
            t0 = time.perf_counter()
            fn()
            times.append((time.perf_counter() - t0) * 1000)
        return sorted(times)[rounds // 2]

    owner_tl = median_ms(lambda: search.timeline(conn, {}, access=api.access.OWNER))
    fam_tl = median_ms(lambda: search.timeline(conn, {}, access=fam_acc))
    owner_pg = median_ms(lambda: search.page(conn, {}, "newest", None, 100, access=api.access.OWNER))
    fam_pg = median_ms(lambda: search.page(conn, {}, "newest", None, 100, access=fam_acc))

    assert fam_tl - owner_tl <= 10.0, f"7 万张时间线家人比主人慢 {fam_tl - owner_tl:.2f}ms (owner={owner_tl:.2f}ms, family={fam_tl:.2f}ms)"
    assert fam_pg - owner_pg <= 10.0, f"7 万张首页家人比主人慢 {fam_pg - owner_pg:.2f}ms (owner={owner_pg:.2f}ms, family={fam_pg:.2f}ms)"
