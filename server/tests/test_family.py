"""家人角色、隐藏文件夹零泄漏、路由权限表全覆盖与相册分享测试。"""
import http.server
import io
import json
import sqlite3
import sys
import threading
import time
from datetime import datetime, timedelta

import numpy as np
import pytest
from PIL import Image
from starlette.testclient import TestClient

from pinejay import access, api, app, auth, copies, edits, embed, folders, geo, people, places, scan, search, settings, shares, similar, trips, updates, userdata
from pinejay.indexer import Indexer
from pinejay.store import Store, now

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
    ("GET", "/photos/highlights"),
    ("GET", "/photos/memories"),
    ("GET", "/photos/facets"),
    ("GET", "/photos/understand"),
    ("GET", "/photos/map"),
    ("GET", "/photos/{id:int}"),
    ("GET", "/photos/{id:int}/small"),
    ("GET", "/photos/{id:int}/thumb"),
    ("GET", "/photos/{id:int}/preview"),
    ("GET", "/photos/{id:int}/large"),
    ("GET", "/photos/{id:int}/video"),

    ("GET", "/trips"),
    ("GET", "/albums"),
    ("GET", "/albums/{id:int}"),
    ("GET", "/folders"),
    ("GET", "/folders/{id:int}/children"),
    ("GET", "/people"),
    ("GET", "/people/{id:int}"),
    ("GET", "/people/{id:int}/together"),
    ("GET", "/people/{id:int}/face"),
}

PERMISSION_ROUTES = {
    ("GET", "/photos/{id:int}/adjusted"): ("download",),
    ("GET", "/photos/download"): ("download",),
    ("GET", "/files/{id:int}/original"): ("download",),
    ("GET", "/files/{id:int}/edited"): ("download",),
    ("PUT", "/uploads"): ("upload",),
    ("POST", "/scan"): ("upload",),
    ("POST", "/files/lookup"): ("upload",),
    ("POST", "/photos/star"): ("star",),
    ("POST", "/photos/correct"): ("info",),
    ("PATCH", "/photos/{id:int}"): ("info", "star"),
    ("PATCH", "/people/{id:int}"): ("info",),
    ("GET", "/places"): ("info",),
    ("POST", "/albums"): ("albums",),
    ("PATCH", "/albums/{id:int}"): ("albums",),
    ("PUT", "/albums/order"): ("albums",),
    ("POST", "/albums/{id:int}/photos"): ("albums",),
    ("POST", "/albums/{id:int}/photos/remove"): ("albums",),
    ("POST", "/albums/{id:int}/photos/move"): ("albums",),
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
    return path.replace("{id:int}", "1").replace("{snapshot_id:int}", "1").replace("{fingerprint:str}", "a" * 32).replace("{token:str}", "badtoken")


def _make_jpeg(size: tuple[int, int], color: tuple[int, int, int]) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "JPEG", quality=95)
    return buf.getvalue()


def _upload_edit_and_render(owner: TestClient, store, photo_id: int, jpeg: bytes, *, look: str | None = None, full: bool = True, monochrome: bool = False) -> tuple[int, str]:
    row = store.conn.execute(
        "SELECT f.id, c.fingerprint FROM files f JOIN contents c ON c.id=f.content_id WHERE f.photo_id=? ORDER BY f.id LIMIT 1",
        (photo_id,),
    ).fetchone()
    fid, fp = row["id"], row["fingerprint"]
    summary = {"look": look, "monochrome": monochrome} if (look or monochrome) else None
    r = owner.put(f"/api/v1/edits/{fp}", json={"expected_version": 0, "state": {"exposure": 0.5}, "summary": summary})
    assert r.status_code == 200, r.text
    r = owner.put(
        f"/api/v1/edits/{fp}/render",
        params={"version": 1, "full": str(full).lower()},
        content=jpeg,
        headers={"Content-Type": "image/jpeg"},
    )
    assert r.status_code == 200, r.text
    return fid, fp


def test_family_password_lifecycle_and_shared_lockout(library, client):
    assert client.get("/api/v1/roles").status_code == 404
    assert client.post("/api/v1/roles", json={}).status_code == 404
    built = _pw_app(library.store)
    owner = _login(built, OWNER_PW)
    assert owner.get("/api/v1/session").json() == {"authenticated": True, "mode": "password", "role": "owner", "can": list(access.PERMISSIONS)}
    assert owner.get("/api/v1/roles").json() == {"roles": []}

    def create(password):
        return owner.post("/api/v1/roles", json={"name": "家人", "password": password})

    assert create(OWNER_PW).json()["error"]["code"] == "same_password"
    assert create("short").json()["error"]["code"] == "weak_password"
    role = create(FAMILY_PW).json()
    assert set(role) == {"name", "id", "can", "created_at"}
    assert owner.get("/api/v1/roles").json() == {"roles": [role]}
    path = f"/api/v1/roles/{role['id']}"
    fam = _login(built, FAMILY_PW)
    assert fam.get("/api/v1/session").json() == {"authenticated": True, "mode": "password", "role": "family",
                                                  "can": ["upload", "download"], "role_name": "家人"}
    other = owner.post("/api/v1/roles", json={"name": "长辈", "password": "secret-222", "can": []}).json()
    viewer = _login(built, "secret-222")
    assert viewer.get("/api/v1/session").json()["can"] == []
    for change in ({"name": " "}, {"name": "x"*41}, {"name": " 长辈 "}, {"can": ["delete"]}, {"can": "star"}):
        assert owner.patch(path, json=change).status_code in (400, 409)
    for pw in [OWNER_PW, "secret-222"]:
        assert owner.patch(path, json={"password": pw}).json()["error"]["code"] == "same_password"
    assert owner.patch(path, json={"name": "爱人", "can": ["star"], "password": ""}).status_code == 200
    assert fam.get("/api/v1/session").json()["can"] == ["star"]
    assert fam.get("/api/v1/session").json()["role_name"] == "爱人"
    assert viewer.get("/api/v1/session").json()["role_name"] == other["name"]

    # 主人改密码也不能撞上家人密码
    assert owner.put("/api/v1/password", json={"current": OWNER_PW, "new": FAMILY_PW}).json()["error"]["code"] == "same_password"

    # 家人带 device 登录不能签发长期令牌（403），且不会混入主人令牌列表
    assert fam.post("/api/v1/session", json={"password": FAMILY_PW, "device": "FamilyApp"}).status_code == 403
    assert owner.post("/api/v1/session", json={"password": OWNER_PW, "device": "OwnerApp"}).status_code == 201
    assert [t["name"] for t in owner.get("/api/v1/tokens").json()["tokens"]] == ["OwnerApp"]
    # 即使库里异常存在 role='family' 的命名会话，tokens 列表也不返回；未知 role 的会话会被拒绝
    with library.store.tx() as c:
        c.execute("INSERT INTO u.sessions(digest, name, created_at, seen_at, expires_at, role) VALUES('deadbeef', 'RogueFam', ?, ?, NULL, 'family')", (now(), now()))
        c.execute("INSERT INTO u.sessions(digest, name, created_at, seen_at, expires_at, role) VALUES(?, NULL, ?, ?, NULL, 'unknown')", (auth._digest("rogue-role-tok"), now(), now()))
    assert [t["name"] for t in owner.get("/api/v1/tokens").json()["tokens"]] == ["OwnerApp"]
    assert auth.Auth(library.store, None).check("rogue-role-tok") is None
    with pytest.raises(api.ApiError) as e_none:
        access.for_session(library.store.conn, None)
    assert e_none.value.status == 401
    with pytest.raises(api.ApiError) as e_bad:
        access.for_session(library.store.conn, {"role": "unknown"})
    assert e_bad.value.status == 403

    # 改家人密码后，已登录的家人立刻退出，主人不受影响
    assert owner.patch(path, json={"password": FAMILY_PW2}).status_code == 200
    assert fam.get("/api/v1/library").status_code == 401
    assert owner.get("/api/v1/library").status_code == 200

    # 用新密码登录，再删除家人角色 -> 立刻退出，GET /session 返回 200 authenticated: false（含残留会话或并发删角色竞态）
    fam2 = _login(built, FAMILY_PW2)
    assert fam2.get("/api/v1/library").status_code == 200
    assert owner.delete(path).status_code == 204
    assert owner.get("/api/v1/roles").json() == {"roles": [other]}
    assert viewer.get("/api/v1/library").status_code == 200
    assert fam2.get("/api/v1/library").status_code == 401
    assert fam2.get("/api/v1/session").status_code == 200
    assert fam2.get("/api/v1/session").json() == {"authenticated": False, "mode": "password", "role": None, "can": []}

    # 直接从 u.roles 删掉角色而保留 u.sessions 孤儿会话行时，GET /session 同样返回 200 authenticated: false
    temp_role = owner.post("/api/v1/roles", json={"name": "临时", "password": "temp-role-pass"}).json()
    fam_orphan = _login(built, "temp-role-pass")
    assert fam_orphan.get("/api/v1/session").json()["authenticated"] is True
    library.store.conn.execute("PRAGMA foreign_keys=OFF")
    try:
        with library.store.tx() as c:
            c.execute("DELETE FROM u.roles WHERE id=?", (temp_role["id"],))
    finally:
        library.store.conn.execute("PRAGMA foreign_keys=ON")
    assert library.store.conn.execute("SELECT COUNT(*) FROM u.sessions WHERE role_id=?", (temp_role["id"],)).fetchone()[0] == 1
    r_orphan = fam_orphan.get("/api/v1/session")
    assert r_orphan.status_code == 200
    assert r_orphan.json() == {"authenticated": False, "mode": "password", "role": None, "can": []}

    # 试错锁定：家人密码成功不能清零失败计数——“错 4 次、家人登录一次”循环 5 轮必须触发 429 锁定
    assert create(FAMILY_PW).status_code == 201
    anon = TestClient(built, base_url=BASE, raise_server_exceptions=False, headers={"Origin": BASE})
    locked = False
    for round_i in range(5):
        for _ in range(4):
            resp = anon.post("/api/v1/session", json={"password": "wrong-pass"})
            if resp.status_code == 429:
                locked = True
                break
            assert resp.status_code == 401
        if locked:
            break
        # 第 1 轮错 4 次后家人登录仍可成功（尚未到 5 次），但不会清零计数，第 2 轮第 1 次错立刻锁
        r_fam = anon.post("/api/v1/session", json={"password": FAMILY_PW})
        assert r_fam.status_code == 200 and round_i == 0
    assert locked, "家人登录绕过了试错锁定"
    # 被锁后无论输主人密码还是家人密码都是 429
    assert anon.post("/api/v1/session", json={"password": FAMILY_PW}).status_code == 429
    assert anon.post("/api/v1/session", json={"password": OWNER_PW}).status_code == 429


def test_password_failures_reset_after_one_hour(library, monkeypatch):
    """离上次输错或锁定结束满 1 小时后，试错次数从 0 重新算起。"""
    monkeypatch.setattr(auth, "SCRYPT_LOG_N", 8)
    clock = [1000.0]
    monkeypatch.setattr(auth.time, "monotonic", lambda: clock[0])
    built = _pw_app(library.store)
    auth.save_role(library.store, {"name": "家人", "password": FAMILY_PW})
    anon = TestClient(built, base_url=BASE, raise_server_exceptions=False, headers={"Origin": BASE})

    # 连续输错 4 次（未锁定），满 1 小时后归零，再输错 4 次仍不锁定
    for _ in range(4):
        assert anon.post("/api/v1/session", json={"password": "wrong-pass"}).status_code == 401
    clock[0] += 3600.0
    for _ in range(4):
        assert anon.post("/api/v1/session", json={"password": "wrong-pass"}).status_code == 401

    # 未满 1 小时继续输错第 5 次 -> 触发 30 秒锁定（解锁时刻为 clock + 30）
    clock[0] += 10.0
    assert anon.post("/api/v1/session", json={"password": "wrong-pass"}).status_code == 401
    assert anon.post("/api/v1/session", json={"password": FAMILY_PW}).status_code == 429

    # 距上次输错已过 3610 秒、但距锁定结束只过 3599 秒（差 1 秒满 1 小时）：计数仍未清零，再错立即升为 60 秒锁定
    clock[0] += 30.0 + 3599.0
    assert anon.post("/api/v1/session", json={"password": "wrong-pass"}).status_code == 401
    r_locked = anon.post("/api/v1/session", json={"password": FAMILY_PW})
    assert r_locked.status_code == 429 and r_locked.json()["error"]["details"]["retry_after"] >= 60

    # 距本次 60 秒锁定结束满 1 小时后，计数归零，再错 4 次都不锁且家人可正常登录
    clock[0] += 60.0 + 3600.0
    for _ in range(4):
        assert anon.post("/api/v1/session", json={"password": "wrong-pass"}).status_code == 401
    assert anon.post("/api/v1/session", json={"password": FAMILY_PW}).status_code == 200


def test_family_login_interleaving_cannot_bypass_lockout(library, monkeypatch):
    """知道家人密码的人反复穿插成功登录，也不能清零试错次数去穷举主人密码。"""
    monkeypatch.setattr(auth, "SCRYPT_LOG_N", 8)
    clock = [500.0]
    monkeypatch.setattr(auth.time, "monotonic", lambda: clock[0])
    built = _pw_app(library.store)
    auth.save_role(library.store, {"name": "家人", "password": FAMILY_PW})
    anon = TestClient(built, base_url=BASE, raise_server_exceptions=False, headers={"Origin": BASE})

    for _ in range(4):
        clock[0] += 60.0
        assert anon.post("/api/v1/session", json={"password": "guess-owner-pw"}).status_code == 401
        # 每次输错后都用正确的家人密码登录一次
        assert anon.post("/api/v1/session", json={"password": FAMILY_PW}).status_code == 200

    # 第 5 次猜错主人密码后立即进入锁定，后续无论猜密码、输家人密码还是主人密码均返回 429
    clock[0] += 60.0
    assert anon.post("/api/v1/session", json={"password": "guess-owner-pw-5"}).status_code == 401
    assert anon.post("/api/v1/session", json={"password": "guess-owner-pw-6"}).status_code == 429
    assert anon.post("/api/v1/session", json={"password": FAMILY_PW}).status_code == 429
    assert anon.post("/api/v1/session", json={"password": OWNER_PW}).status_code == 429


def test_route_table_enforces_owner_by_default_and_covers_all_family_routes(library):
    built = _pw_app(library.store)
    auth.save_role(library.store, {"name": "家人", "password": FAMILY_PW})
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
                assert r.endpoint.needs == PERMISSION_ROUTES.get(key, ())
                family_routes.add(key)
            else:
                owner_routes.append(key)

    assert public_routes == EXPECTED_PUBLIC_ROUTES
    assert family_routes == COVERED_FAMILY_ROUTES | PERMISSION_ROUTES.keys(), f"路由表与覆盖清单不一致：{family_routes ^ COVERED_FAMILY_ROUTES}"
    assert set(owner_routes) == {(method, path) for method, paths in {
        "GET": "/small-videos /small-videos/estimate /roles /tokens /photos/{id:int}/clock /files/{id:int}/edit /edits/changes /edits/{fingerprint:str}/snapshots /edits/{fingerprint:str}/snapshots/{snapshot_id:int} /shares /folders/browse /folders/compare /folders/compare/items /folders/compare/csv /scan /scan/reports /scan/reports/{id:int} /copies /problems /settings /clock-rules /backups /backups/export",
        "POST": "/small-videos/folders /small-videos/folders/remove /small-videos/clear /roles /tokens /photos/tuck /photos/{id:int}/clock /edits/import /edits/{fingerprint:str}/snapshots /albums/{id:int}/shares /folders /folders/compare /folders/compare/cancel /folders/{id:int}/check /folders/{id:int}/exclude /scan/stop /people/{id:int}/merge /people/{id:int}/remove /problems/retry /settings/vision/test /settings/adjust/test /backups /backups/restore /updates/check",
        "PUT": "/password /edits/{fingerprint:str} /edits/{fingerprint:str}/render /clock-rules",
        "PATCH": "/roles/{id:int} /folders/{id:int} /settings",
        "DELETE": "/roles/{id:int} /tokens/{id:int} /edits/{fingerprint:str} /albums/{id:int} /shares/{id:int} /folders/{id:int}",
    }.items() for path in paths.split()}

    # 逐条验证：没标 family/public 的接口，家人（哪怕给了全部权限）访问一律 403
    auth.save_role(library.store, {"name": "全权家人", "password": FAMILY_PW2, "can": list(access.PERMISSIONS)})
    full_fam = _login(built, FAMILY_PW2)
    for client_fam in (fam, full_fam):
        for method, path in owner_routes:
            url = "/api/v1" + _sample_path(path)
            kw = {"json": {}} if method in ("POST", "PUT", "PATCH") else {}
            if path == "/uploads":  # 正文就是照片，类型不对时先被 415 拦下
                kw = {"content": b"x", "headers": {"Content-Type": "application/octet-stream"}}
            resp = client_fam.request(method, url, **kw)
            assert resp.status_code == 403, f"家人访问 {method} {path} 应为 403，实际 {resp.status_code}: {resp.text}"

    # PUT /edits/{fingerprint}/render 用 image/jpeg 上传时家人同样必须 403
    assert fam.put(
        f"/api/v1/edits/{'a' * 32}/render?version=1",
        content=_make_jpeg((64, 64), (10, 20, 30)),
        headers={"Content-Type": "image/jpeg"},
    ).status_code == 403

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
    auth.save_role(library.store, {"name": "家人", "password": FAMILY_PW})
    owner = _login(built, OWNER_PW)
    assert owner.get("/api/v1/trips").json()["trips"]  # 主人缓存里已有拉萨旅行
    assert any(a["id"] == sec_album for a in owner.get("/api/v1/albums").json()["albums"])
    assert any(p["name"] == "密友阿藏" for p in owner.get("/api/v1/people").json()["people"])
    owner_both = next(p for p in owner.get("/api/v1/people").json()["people"] if p["id"] == p_both)
    assert f"v={sec_face_id}" in owner_both["face_url"]

    # 给一张隐藏照片和一张可见照片都加上 RawLab 编辑记录、快照和修好的全尺寸成片
    vis_edited_pid, sec_edited_pid = vis_ids[1], sec_ids[1]
    vis_render_jpg = _make_jpeg((400, 300), (15, 235, 25))
    sec_render_jpg = _make_jpeg((400, 300), (235, 20, 25))
    vis_edited_fid, vis_edited_fp = _upload_edit_and_render(owner, library.store, vis_edited_pid, vis_render_jpg, look="可见胶片负片", monochrome=True)
    sec_edited_fid, sec_edited_fp = _upload_edit_and_render(owner, library.store, sec_edited_pid, sec_render_jpg, look="机密外观SECRET_LOOK")
    owner.post(f"/api/v1/edits/{vis_edited_fp}/snapshots", json={"version": 1, "state": {"secret_param": 42}})
    # 混合相册的封面改为隐藏的修图照片，验证家人侧封面照样不露出来
    userdata.add_to_album(library.store, mix_album, [sec_edited_pid])
    userdata.update_album(library.store, mix_album, {"cover_photo_id": sec_edited_pid})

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

    for by in ("year", "month"):
        hl_json = fam.get("/api/v1/photos/highlights", params={"by": by}).json()
        payloads.append(hl_json)
        assert hl_json["total"] == len(vis_ids) and {p["id"] for m in hl_json["months"] for p in m["photos"]} <= set(vis_ids)

    # 往年今天：可见日期能查到，隐藏文件夹日期零泄漏
    mem_vis = fam.get("/api/v1/photos/memories", params={"date": "2025-03-01"}).json()
    mem_sec = fam.get("/api/v1/photos/memories", params={"date": "2025-06-01"}).json()
    payloads.extend([mem_vis, mem_sec])
    assert mem_vis["mode"] == "exact" and all(it["photo"]["id"] in vis_ids for it in mem_vis["items"])
    assert mem_sec["items"] == [] and mem_sec["mode"] == "empty"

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

    # 单张照片、图片、视频、原文件、修好的图（隐藏文件夹里的修图照片全部 404）
    assert fam.get(f"/api/v1/photos/{sec_pid}").status_code == 404
    assert fam.get(f"/api/v1/photos/{sec_pid}/small").status_code == 404
    assert fam.get(f"/api/v1/photos/{sec_pid}/thumb").status_code == 404
    assert fam.get(f"/api/v1/photos/{sec_pid}/preview").status_code == 404
    assert fam.get(f"/api/v1/photos/{sec_edited_pid}").status_code == 404
    assert fam.get(f"/api/v1/photos/{sec_edited_pid}/small").status_code == 404
    assert fam.get(f"/api/v1/photos/{sec_edited_pid}/thumb").status_code == 404
    assert fam.get(f"/api/v1/photos/{sec_edited_pid}/preview").status_code == 404
    assert fam.get(f"/api/v1/photos/{sec_edited_pid}/preview", params={"view": "edited"}).status_code == 404
    assert fam.get(f"/api/v1/files/{sec_edited_fid}/edited").status_code == 404
    assert fam.get(f"/api/v1/photos/{sec_ids[-1]}/video").status_code == 404
    assert fam.get(f"/api/v1/files/{sec_file_id}/original").status_code == 404

    vis_detail = fam.get(f"/api/v1/photos/{vis_pid}").json()
    payloads.append(vis_detail)
    assert "path" not in vis_detail["folder"] and vis_detail["folder"]["name"]
    assert vis_detail["copies"] == [] and vis_detail["edits"] == [] and vis_detail["problems"] == []
    assert all("fingerprint" not in f for f in vis_detail["files"])
    assert vis_detail["file"] is None or "fingerprint" not in vis_detail["file"]
    no_ver_small = fam.get(f"/api/v1/photos/{vis_pid}/small")
    assert no_ver_small.status_code == 200 and "no-cache" in no_ver_small.headers["cache-control"]
    ver_small_fam = fam.get(vis_detail["small_url"])
    ver_small_owner = owner.get(vis_detail["small_url"])
    assert ver_small_fam.status_code == 200 and "immutable" in ver_small_fam.headers["cache-control"]
    assert ver_small_owner.status_code == 200 and "immutable" in ver_small_owner.headers["cache-control"]
    assert fam.get(f"/api/v1/photos/{vis_pid}/thumb").status_code == 200
    assert fam.get(f"/api/v1/photos/{vis_pid}/preview").status_code == 200
    assert fam.get(f"/api/v1/files/{vis_file_id}/original").status_code == 200

    # 家人看可见的已修图照片：默认显示修好的样子、能切原片、能下载修好的图，但不露参数/快照/指纹
    vis_edited_detail = fam.get(f"/api/v1/photos/{vis_edited_pid}").json()
    payloads.append(vis_edited_detail)
    assert vis_edited_detail["edited"] is True
    assert (vis_edited_detail["width"], vis_edited_detail["height"]) == (400, 300)
    assert "view=edited" in vis_edited_detail["preview_url"]
    assert vis_edited_detail["render"]["full"] is True and vis_edited_detail["render"]["download_url"] == f"/api/v1/files/{vis_edited_fid}/edited"
    assert len(vis_edited_detail["edits"]) == 1
    assert set(vis_edited_detail["edits"][0].keys()) == {"summary", "updated_at"}
    assert vis_edited_detail["edits"][0]["summary"] == {"look": "可见胶片负片"}
    assert all("fingerprint" not in f for f in vis_edited_detail["files"])
    assert "fingerprint" not in vis_edited_detail["file"]
    edited_img = fam.get(vis_edited_detail["preview_url"], headers={"Accept": "image/jpeg"})
    assert edited_img.status_code == 200 and "immutable" in edited_img.headers["cache-control"]
    with Image.open(io.BytesIO(edited_img.content)) as im:
        r_px, g_px, b_px = im.convert("RGB").getpixel((5, 5))
        assert g_px > 200 and r_px < 50
    orig_img = fam.get(f"/api/v1/photos/{vis_edited_pid}/preview", params={"view": "original"}, headers={"Accept": "image/jpeg"})
    assert orig_img.status_code == 200
    with Image.open(io.BytesIO(orig_img.content)) as im:
        assert im.convert("RGB").getpixel((5, 5))[1] < 200
    dl_edited = fam.get(f"/api/v1/files/{vis_edited_fid}/edited")
    assert dl_edited.status_code == 200 and dl_edited.content == vis_render_jpg
    # 家人不能看编辑参数、快照，也不能上传成片
    assert fam.get(f"/api/v1/files/{vis_edited_fid}/edit").status_code == 403
    assert fam.get(f"/api/v1/edits/{vis_edited_fp}/snapshots").status_code == 403
    assert fam.put(f"/api/v1/edits/{vis_edited_fp}/render?version=1", content=vis_render_jpg, headers={"Content-Type": "image/jpeg"}).status_code == 403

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
    assert fam.get(f"/api/v1/people/{p_sec_only}/together").status_code == 404
    assert fam.get(f"/api/v1/people/{p_sec_only}/face").status_code == 404
    assert fam.get(f"/api/v1/people/{p_both}").json()["photos"] == 1
    assert owner.get(f"/api/v1/people/{p_both}/together").json()["people"][0]["id"] == p_sec_only
    together_fam = fam.get(f"/api/v1/people/{p_both}/together").json()
    payloads.append(together_fam)
    assert together_fam["people"] == []
    face_r = fam.get(f"/api/v1/people/{p_both}/face")
    assert face_r.status_code == 200 and f"face-{p_both}-{vis_face_id}" in face_r.headers["etag"]
    assert "no-cache" in face_r.headers["cache-control"]
    ver_face_fam = fam.get(people_json["people"][0]["face_url"])
    ver_face_owner = owner.get(owner_both["face_url"])
    assert ver_face_fam.status_code == 200 and "immutable" in ver_face_fam.headers["cache-control"]
    assert ver_face_owner.status_code == 200 and "immutable" in ver_face_owner.headers["cache-control"]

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

    # 全部响应文本中绝不能出现被藏文件夹的任何信息、隐藏修图信息或指纹与服务器路径
    dumped = json.dumps(payloads, ensure_ascii=False)
    for forbidden in ("SecretVaultDir", "私密卷", "SECRET_SHOT", "SecretCam", "VaultX9", "密友阿藏", "绝密相册", "拉萨", "西藏", "SECRET_DESC", "SECRET_LOOK", "secret_param", vis_edited_fp, sec_edited_fp, str(library.root), str(secret_root)):
        assert forbidden not in dumped, f"家人响应里意外泄露了 {forbidden}"

    rid = auth.roles(library.store.conn)[0]["id"]
    auth.save_role(library.store, {"can": ["info"]}, rid)
    url = f"/api/v1/photos/{vis_edited_pid}"
    result = fam.patch(url, json={"description": "可见说明"})
    assert result.status_code == 200 and result.json() == fam.get(url).json()
    assert str(library.root) not in result.text and vis_edited_fp not in result.text and "exposure" not in str(result.json()["edits"])
    assert fam.patch(f"/api/v1/photos/{sec_pid}", json={"description": "不能改"}).status_code == 404
    assert fam.patch(f"/api/v1/people/{p_sec_only}", json={"name": "不能改"}).status_code == 404
    assert fam.patch(f"/api/v1/people/{p_both}", json={"hidden": True}).status_code == 403
    assert fam.patch(f"/api/v1/people/{p_both}", json={"name": "密友阿藏"}).json()["name"] == "密友阿藏"
    assert owner.patch(f"/api/v1/photos/{sec_pid}", json={"place": {"city": "秘密地名"}}).status_code == 200
    assert "秘密地名" in owner.get("/api/v1/places?q=秘密").text
    assert "秘密地名" not in fam.get("/api/v1/places?q=秘密").text

    # 家人退出登录正常且附带 Clear-Site-Data: "cache"
    logout_r = fam.delete("/api/v1/session")
    assert logout_r.status_code == 204
    assert logout_r.headers.get("clear-site-data") == '"cache"'
    assert fam.get("/api/v1/library").status_code == 401


def test_family_duplicates_borrowed_places_and_oracle_hardening(library, tmp_path):
    """重复照片优先留可见文件夹；相近时间借来的地点对家人统一去来源且坐标截到两位小数；报错与关联字段不泄密。"""
    secret_root = tmp_path / "SecretHardening"
    secret_root.mkdir()
    secret_fid = folders.add(library.store, str(secret_root), name="藏起来")
    vis_fid = library.folder_id

    # 1) 重复照片：先放隐藏文件夹并打星（正常情况下它会当主照片），再放完全相同内容到可见文件夹
    make_photo(secret_root / "dup_in_secret.jpg", seed=701, taken="2024-05-01T10:00:00")
    (library.root / "dup_in_visible.jpg").write_bytes((secret_root / "dup_in_secret.jpg").read_bytes())

    # 2) 借来的地点：两张无 GPS 可见照片，一张靠近可见 GPS 照片，另一张靠近隐藏 GPS 照片
    make_photo(library.root / "anchor_vis.jpg", seed=702, taken="2024-05-02T10:00:00", gps=(39.90427, 116.40748))
    make_photo(library.root / "near_vis.jpg", seed=703, taken="2024-05-02T10:15:00")
    make_photo(secret_root / "anchor_sec.jpg", seed=704, taken="2024-05-03T14:00:00", gps=(29.65259, 91.17218))
    make_photo(library.root / "near_sec.jpg", seed=705, taken="2024-05-03T14:20:00")

    # 3) 可见连拍（封面 + 非封面子帧），以及一个只在隐藏照片与该非封面子帧出现的人物
    make_photo(library.root / "burst_cover.jpg", seed=706, taken="2024-05-04T09:00:00", make="Sony", model="A7")
    make_photo(library.root / "burst_sub.jpg", seed=707, taken="2024-05-04T09:00:01", make="Sony", model="A7")
    library.index()

    dup_sec = library.id("dup_in_secret.jpg")
    dup_vis = library.id("dup_in_visible.jpg")
    near_vis = library.id("near_vis.jpg")
    near_sec = library.id("near_sec.jpg")
    burst_cover = library.id("burst_cover.jpg")
    burst_sub = library.id("burst_sub.jpg")
    anchor_sec = library.id("anchor_sec.jpg")

    # 故意先给隐藏重复照片打星并跑 copies.refresh：隐藏前它当主照片
    userdata.set_star(library.store, [dup_sec], True)
    copies.refresh(library.store)
    assert library.store.conn.execute("SELECT copy_of FROM photos WHERE id=?", (dup_vis,)).fetchone()[0] == dup_sec

    # 构造连拍子帧与仅在隐藏照片里满足 SHOWN 的人物
    with library.store.tx() as c:
        c.execute("UPDATE photos SET like_of=?, like_kind='burst' WHERE id=?", (burst_cover, burst_sub))
        sub_cid = c.execute("SELECT content_id FROM photos WHERE id=?", (burst_sub,)).fetchone()[0]
        sec_cid = c.execute("SELECT content_id FROM photos WHERE id=?", (anchor_sec,)).fetchone()[0]
        p_hidden_only = c.execute("INSERT INTO u.people(name, hidden, created_at) VALUES('仅隐藏人物', 0, ?)", (now(),)).lastrowid
        vec = np.ones(128, dtype=np.float32).tobytes()
        c.execute("INSERT INTO faces(content_id, x, y, w, h, score, vec, person_id) VALUES(?, 0.1, 0.1, 0.4, 0.4, 0.99, ?, ?)", (sec_cid, vec, p_hidden_only))
        c.execute("INSERT INTO faces(content_id, x, y, w, h, score, vec, person_id) VALUES(?, 0.1, 0.1, 0.4, 0.4, 0.99, ?, ?)", (sub_cid, vec, p_hidden_only))
    settings.update(library.store, {"people_enabled": True})

    # 自动相册：一个只命中隐藏照片，一个命中可见照片并带私密筛选词
    userdata.set_field(library.store, burst_cover, "description", "私密筛选词")
    search.refresh_texts(library.store)
    hidden_auto = userdata.create_album(library.store, "仅隐藏自动", [], filters={"date_from": "2024-05-03", "date_to": "2024-05-03", "camera": "None"})
    vis_auto = userdata.create_album(library.store, "五月可见自动", [], filters={"date_from": "2024-05-01", "date_to": "2024-05-31", "camera": "Sony A7", "q": "私密筛选词"})

    idx = Indexer(library.store)
    built = app.build(library.store, idx, token=None)
    auth.set_password(library.store, OWNER_PW)
    auth.save_role(library.store, {"name": "家人", "password": FAMILY_PW})
    owner = _login(built, OWNER_PW)

    # 勾选不给家人看 -> 后台重算 copies/similar 后，可见重复照片翻正为主照片
    assert owner.patch(f"/api/v1/folders/{secret_fid}", json={"family_hidden": True}).status_code == 200
    idx._run_similar_refresh()
    assert library.store.conn.execute("SELECT copy_of FROM photos WHERE id=?", (dup_vis,)).fetchone()[0] is None
    assert library.store.conn.execute("SELECT copy_of FROM photos WHERE id=?", (dup_sec,)).fetchone()[0] == dup_vis
    # 确保 burst_sub 仍是非封面连拍子帧（不满足 SHOWN），用于验证 people.in_photo 过滤
    with library.store.tx() as c:
        c.execute("UPDATE photos SET like_of=?, like_kind='burst' WHERE id=?", (burst_cover, burst_sub))

    fam = _login(built, FAMILY_PW)

    # 1) 重复照片不再被隐藏文件夹吞掉
    fam_ids = {p["id"] for p in fam.get("/api/v1/photos", params={"limit": 100}).json()["photos"]}
    assert dup_vis in fam_ids and dup_sec not in fam_ids

    # 2) 借来的地点：可见照片只从可见文件夹借（主人保留精确坐标与来源，家人去来源且截到两位小数）；不从隐藏文件夹借
    od = owner.get(f"/api/v1/photos/{near_vis}").json()["place"]
    assert od["source"] == "nearby" and od["from_photo_id"] is not None and od["minutes_apart"] is not None
    fd = fam.get(f"/api/v1/photos/{near_vis}").json()["place"]
    assert fd["source"] == "nearby" and fd["from_photo_id"] is None and fd["minutes_apart"] is None
    assert (fd["lat"], fd["lon"]) == (39.9, 116.41)
    assert owner.get(f"/api/v1/photos/{near_sec}").json()["place"] is None
    assert fam.get(f"/api/v1/photos/{near_sec}").json()["place"] is None
    # 地图上家人看到的可见 nearby 点坐标取到小数点后两位，且不出现原本靠近隐藏照片的那张
    pts = {pt["photo_id"]: pt for pt in fam.get("/api/v1/photos/map", params={"zoom": 14}).json()["points"]}
    assert (pts[near_vis]["lat"], pts[near_vis]["lon"]) == (39.9, 116.41)
    assert near_sec not in pts

    # 3) 4 条小漏洞防护验证
    # 3a) folders/{id}/children：非法 media 时隐藏文件夹与不存在编号统一返回 400
    assert fam.get(f"/api/v1/folders/{secret_fid}/children", params={"media": "bogus"}).status_code == 400
    assert fam.get("/api/v1/folders/999999/children", params={"media": "bogus"}).status_code == 400
    # 3b) 隐藏自动相册传合法 album 游标：与不存在相册一致返回 200 空结果，不抛 400 invalid_cursor
    album_cursor = search._encode(["album", 0, 1])
    r_hid_auto = fam.get("/api/v1/photos", params={"album_id": hidden_auto, "sort": "album", "cursor": album_cursor})
    r_missing = fam.get("/api/v1/photos", params={"album_id": 999999, "sort": "album", "cursor": album_cursor})
    assert r_hid_auto.status_code == 200 and r_hid_auto.json()["photos"] == []
    assert r_missing.status_code == 200 and r_missing.json()["photos"] == []
    # 3c) 可见自动相册给家人的 filters 只保留日期字段
    fam_albs = {a["id"]: a for a in fam.get("/api/v1/albums").json()["albums"]}
    assert vis_auto in fam_albs and hidden_auto not in fam_albs
    assert fam_albs[vis_auto]["filters"] == {"date_from": "2024-05-01", "date_to": "2024-05-31"}
    # 3d) 连拍非封面子帧详情不泄露只在隐藏照片里满足 SHOWN 的人物
    sub_detail = fam.get(f"/api/v1/photos/{burst_sub}").json()
    assert all(p["id"] != p_hidden_only for p in sub_detail["people"])


def test_album_sharing_minimal_fields_revocation_exif_free_and_security(library, tmp_path):
    make_photo(library.root / "trip/secret_file_name.jpg", seed=11,
               taken="2024-08-01T12:34:56", make="Leica", model="M11", gps=(35.0116, 135.7681), note="private note")
    make_photo(library.root / "trip/second.jpg", seed=12, taken="2024-08-02T09:00:00", make="Sony", model="A7M4")
    make_photo(library.root / "trip/edited_full.jpg", seed=14, taken="2024-08-02T11:00:00", make="Fuji", model="X100VI", gps=(35.6762, 139.6503))
    make_photo(library.root / "trip/edited_preview_only.jpg", seed=15, taken="2024-08-02T12:00:00", make="Fuji", model="X100VI")
    make_photo(library.root / "other/outside.jpg", seed=13, taken="2024-08-03T09:00:00", make="Nikon", model="Z8")
    hidden_root = tmp_path / "HiddenForShare"
    hidden_root.mkdir()
    hidden_fid = folders.add(library.store, str(hidden_root), name="不给家人")
    folders.update(library.store, hidden_fid, {"family_hidden": True})
    make_photo(hidden_root / "private_one.jpg", seed=16, taken="2024-08-04T09:00:00")
    library.index()
    p1 = library.id("trip/secret_file_name.jpg")
    p2 = library.id("trip/second.jpg")
    p_full = library.id("trip/edited_full.jpg")
    p_prev = library.id("trip/edited_preview_only.jpg")
    p_out = library.id("other/outside.jpg")
    p_hid = library.id("private_one.jpg")
    f1 = library.store.conn.execute("SELECT id FROM files WHERE photo_id=?", (p1,)).fetchone()[0]
    f_out = library.store.conn.execute("SELECT id FROM files WHERE photo_id=?", (p_out,)).fetchone()[0]
    userdata.set_field(library.store, p1, "description", "不要泄露的说明")

    alb = userdata.create_album(library.store, "京都行", [p1, p2, p_full, p_prev])
    auto_alb = userdata.create_album(library.store, "八月自动", [], filters={"month": "2024-08"})
    hidden_alb = userdata.create_album(library.store, "含隐藏照片的相册", [p1, p_hid])

    built = _pw_app(library.store)
    owner = _login(built, OWNER_PW)
    anon = TestClient(built, base_url=BASE, raise_server_exceptions=False)

    # 给一张修图照片上传全尺寸成片（亮蓝），另一张上传仅预览成片 full=False（亮黄）
    full_render_jpg = _make_jpeg((420, 280), (15, 30, 240))
    prev_render_jpg = _make_jpeg((360, 240), (245, 235, 20))
    f_full, _ = _upload_edit_and_render(owner, library.store, p_full, full_render_jpg, look="晴空蓝", full=True)
    f_prev, _ = _upload_edit_and_render(owner, library.store, p_prev, prev_render_jpg, look="暖阳黄", full=False)

    # 创建分享（默认不允许下载原图）
    created = owner.post(f"/api/v1/albums/{alb}/shares", json={"expires_days": 7, "allow_download": False})
    assert created.status_code == 201
    s1 = created.json()
    assert len(s1["token"]) >= 43 and s1["url"] == f"/s/{s1['token']}" and s1["allow_download"] is False
    assert s1["expires_at"] is not None and s1["hidden_photos"] == 0
    assert [x["id"] for x in owner.get("/api/v1/shares").json()["shares"]] == [s1["id"]]
    alb_shares = owner.get("/api/v1/shares", params={"album_id": alb}).json()
    assert [x["id"] for x in alb_shares["shares"]] == [s1["id"]] and alb_shares["hidden_photos"] == 0

    # 包含“不给家人看”照片的相册：照常分享，同时在列表与创建响应里返回 hidden_photos=1
    assert owner.get("/api/v1/shares", params={"album_id": hidden_alb}).json()["hidden_photos"] == 1
    s_hid = owner.post(f"/api/v1/albums/{hidden_alb}/shares", json={"expires_days": 7, "allow_download": False}).json()
    assert s_hid["hidden_photos"] == 1
    assert anon.get(f"/api/v1/shared/{s_hid['token']}/photos").json()["total"] == 2
    assert owner.delete(f"/api/v1/shares/{s_hid['id']}").status_code == 204

    # 无需登录访问分享接口，校验安全头与最小字段白名单
    info = anon.get(f"/api/v1/shared/{s1['token']}")
    assert info.status_code == 200
    assert info.headers["x-robots-tag"] == "noindex, nofollow"
    assert info.headers["referrer-policy"] == "no-referrer"
    assert info.json() == {"title": "京都行", "photos": 4, "allow_download": False, "allow_video": False}

    pg = anon.get(f"/api/v1/shared/{s1['token']}/photos").json()
    assert pg["total"] == 4 and [p["id"] for p in pg["photos"]] == [p1, p2, p_full, p_prev]
    allowed_keys = {"id", "width", "height", "date", "is_video", "color", "small_url", "thumb_url", "preview_url"}
    by_id = {entry["id"]: entry for entry in pg["photos"]}
    for entry in pg["photos"]:
        assert set(entry.keys()) == allowed_keys
        assert entry["date"] in ("2024-08-01", "2024-08-02")
    assert (by_id[p_full]["width"], by_id[p_full]["height"]) == (420, 280)
    assert (by_id[p_prev]["width"], by_id[p_prev]["height"]) == (360, 240)
    dumped = json.dumps(pg, ensure_ascii=False)
    for forbidden in ("secret_file_name", "Leica", "M11", "京都", "日本", "35.01", "135.76", "不要泄露", "晴空蓝", "暖阳黄", str(library.root)):
        assert forbidden not in dumped

    # 预览图可访问且不含 EXIF / GPS；修过的照片三档均显示修好的样子；相册外照片 404
    for sz in ("small", "thumb", "preview"):
        img_r = anon.get(f"/api/v1/shared/{s1['token']}/photos/{p1}/{sz}", headers={"Accept": "image/jpeg"})
        assert img_r.status_code == 200
        assert "no-cache" in img_r.headers["cache-control"]
        with Image.open(io.BytesIO(img_r.content)) as im:
            assert len(im.getexif()) == 0
            assert "exif" not in im.info and "gps" not in im.info
        ed_r = anon.get(f"/api/v1/shared/{s1['token']}/photos/{p_full}/{sz}", headers={"Accept": "image/jpeg"})
        assert ed_r.status_code == 200
        with Image.open(io.BytesIO(ed_r.content)) as im:
            assert len(im.getexif()) == 0 and "exif" not in im.info
            r_px, g_px, b_px = im.convert("RGB").getpixel((5, 5))
            assert b_px > 200 and r_px < 50
        assert anon.get(f"/api/v1/shared/{s1['token']}/photos/{p_out}/{sz}").status_code == 404

    # 未开启下载原图时禁止下载
    assert anon.get(f"/api/v1/shared/{s1['token']}/files/{f1}").status_code == 403
    assert anon.get(f"/api/v1/shared/{s1['token']}/files/{f_full}").status_code == 403

    # 移出相册后立刻看不到
    userdata.remove_from_album(library.store, alb, [p1])
    assert anon.get(f"/api/v1/shared/{s1['token']}/photos/{p1}/preview").status_code == 404
    assert anon.get(f"/api/v1/shared/{s1['token']}/photos").json()["total"] == 3

    # 允许下载的永久分享：有修好全尺寸图时下载修好的图，没有全尺寸图时回退原图；下载名不泄露原文件名
    s2 = owner.post(f"/api/v1/albums/{auto_alb}/shares", json={"expires_days": None, "allow_download": True}).json()
    assert s2["expires_at"] is None and s2["allow_download"] is True and s2["hidden_photos"] == 1
    pg2 = anon.get(f"/api/v1/shared/{s2['token']}/photos").json()
    assert pg2["total"] == 6
    by_id2 = {entry["id"]: entry for entry in pg2["photos"]}
    assert by_id2[p_full]["downloads"] == [{
        "id": f_full, "kind": "edited", "ext": "jpg", "size": len(full_render_jpg),
        "url": f"/api/v1/shared/{s2['token']}/files/{f_full}",
    }]
    assert by_id2[p_prev]["downloads"][0]["kind"] == "jpeg"
    dl_full = anon.get(f"/api/v1/shared/{s2['token']}/files/{f_full}")
    assert dl_full.status_code == 200 and dl_full.content == full_render_jpg
    assert f"photo-{p_full}.jpg" in dl_full.headers["content-disposition"]
    dl_prev = anon.get(f"/api/v1/shared/{s2['token']}/files/{f_prev}")
    assert dl_prev.status_code == 200 and dl_prev.content == (library.root / "trip/edited_preview_only.jpg").read_bytes()
    dl = anon.get(f"/api/v1/shared/{s2['token']}/files/{f1}")
    assert dl.status_code == 200
    assert "secret_file_name" not in dl.headers["content-disposition"]
    assert f"photo-{p1}.jpg" in dl.headers["content-disposition"]

    # 自动相册按打开那一刻的内容算：把 p_out 改到别月后立刻不再包含
    with library.store.tx() as c:
        c.execute("UPDATE photos SET taken_at='2023-01-01T00:00:00' WHERE id=?", (p_out,))
    assert anon.get(f"/api/v1/shared/{s2['token']}/photos").json()["total"] == 5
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

    # 主机名和跨站检查不放宽；多段乱写分享 API 返回统一失效文案；带点号和乱写 /s/ 路径返回 404 HTML
    assert anon.get(f"/api/v1/shared/{s2['token']}", headers={"Host": "evil.example.com"}).status_code == 421
    assert anon.get(f"/api/v1/shared/{s2['token']}", headers={"Origin": "https://evil.example.com"}).status_code == 403
    assert anon.get(f"/api/v1/shared/{s2['token']}", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    bad_sub = anon.get("/api/v1/shared/a/b")
    assert bad_sub.status_code == 404 and bad_sub.json()["error"]["message"] == shares.EXPIRED_MSG
    for bad_web in ("/s/totally-invalid", "/s/totally-invalid.", "/s/a/b"):
        wr = anon.get(bad_web)
        assert wr.status_code == 404 and "text/html" in wr.headers["content-type"]
    # 日志脱敏函数去掉分享令牌
    assert app._safe_log_path("/api/v1/shared/secret-token-abc/photos") == "/api/v1/shared/<redacted>/photos"
    assert app._safe_log_path("/s/secret-token-abc") == "/s/<redacted>"


def test_album_sharing_video_permissions_and_sidecar_blocking(library, monkeypatch):
    """分享视频默认禁播，开启播放后可播但不给 source=original，开启下载后含播放和原片；.SRT/.XML/.XMP/.THM/proxy 一律 404。"""
    monkeypatch.setattr(scan, "has_ffmpeg", lambda cfg: True)
    # 1) 照片 + .XMP 附属文件
    make_photo(library.root / "mix/pic.jpg", seed=91, taken="2024-09-01T10:00:00")
    xmp_file = library.root / "mix/pic.xmp"
    xmp_file.write_text("<xmp>secret recipe</xmp>", encoding="utf-8")
    # 2) 大疆视频（原片 + .LRF 小副本 + .SRT 逐帧 GPS 轨迹 + .THM 封面）
    dji_mp4 = library.root / "mix/DJI_0001.MP4"
    dji_lrf = library.root / "mix/DJI_0001.LRF"
    dji_srt = library.root / "mix/DJI_0001.SRT"
    dji_thm = library.root / "mix/DJI_0001.THM"
    dji_mp4.write_bytes(b"DJI-MP4-ORIGINAL-DATA")
    dji_lrf.write_bytes(b"DJI-LRF-PROXY-DATA")
    dji_srt.write_text("1\n00:00:00,000 --> 00:00:01,000\n[latitude: 39.9042] [longitude: 116.4074]\n", encoding="utf-8")
    dji_thm.write_bytes(b"DJI-THM-DATA")
    # 3) 索尼/手机无小副本视频（带 GPS 元数据 + *M01.XML 附属文件）
    sony_mp4 = library.root / "mix/C0001.MP4"
    sony_xml = library.root / "mix/C0001M01.XML"
    sony_mp4.write_bytes(b"SONY-MP4-WITH-GPS-DATA")
    sony_xml.write_text("<NonRealTimeMeta><Device serial='SECRET999'/></NonRealTimeMeta>", encoding="utf-8")
    library.index()

    pic_pid = library.id("mix/pic.jpg")
    dji_pid = library.id("mix/DJI_0001.MP4")
    sony_pid = library.id("mix/C0001.MP4")

    # 补齐视频表、GPS 标记及照片附属 .xmp 行（不依赖本机 ffprobe，直接验证权限与过滤逻辑）
    with library.store.tx() as c:
        st_xmp = xmp_file.stat()
        c.execute(
            "INSERT INTO files(folder_id, rel_path, dir, name, ext, kind, size, mtime, photo_id, role) VALUES(?, 'mix/pic.xmp', 'mix', 'pic.xmp', 'xmp', 'sidecar', ?, ?, ?, 'sidecar')",
            (library.folder_id, st_xmp.st_size, st_xmp.st_mtime, pic_pid),
        )
        for rel in ("mix/DJI_0001.MP4", "mix/DJI_0001.LRF", "mix/C0001.MP4"):
            cid = c.execute("SELECT content_id FROM files WHERE rel_path=?", (rel,)).fetchone()[0]
            c.execute(
                "INSERT OR REPLACE INTO videos(content_id, duration_s, width, height, fps, codec, audio, playable) VALUES(?, 12.5, 1920, 1080, 30.0, 'h264', 'aac', 1)",
                (cid,),
            )
        c.execute("UPDATE meta SET gps_lat=35.68, gps_lon=139.76 WHERE photo_id=?", (sony_pid,))

    def fid_of(rel: str) -> int:
        return library.store.conn.execute("SELECT id FROM files WHERE rel_path=?", (rel,)).fetchone()[0]

    photo_only_alb = userdata.create_album(library.store, "纯照片相册", [pic_pid])
    mix_alb = userdata.create_album(library.store, "含视频相册", [pic_pid, dji_pid, sony_pid])

    built = _pw_app(library.store)
    owner = _login(built, OWNER_PW)
    anon = TestClient(built, base_url=BASE, raise_server_exceptions=False)

    # 相册有没有视频由 GET /shares?album_id= 告诉前端
    assert owner.get("/api/v1/shares", params={"album_id": photo_only_alb}).json()["has_videos"] is False
    assert owner.get("/api/v1/shares", params={"album_id": mix_alb}).json()["has_videos"] is True

    # 1) 默认分享（allow_video=False, allow_download=False）：视频只显示封面且接口拒绝
    s_default = owner.post(f"/api/v1/albums/{mix_alb}/shares", json={"expires_days": 7, "allow_download": False, "allow_video": False}).json()
    assert s_default["allow_video"] is False and s_default["allow_download"] is False
    assert anon.get(f"/api/v1/shared/{s_default['token']}").json()["allow_video"] is False
    pg_def = {p["id"]: p for p in anon.get(f"/api/v1/shared/{s_default['token']}/photos").json()["photos"]}
    for vid_pid in (dji_pid, sony_pid):
        assert pg_def[vid_pid]["video"]["blocked"] is True
        assert pg_def[vid_pid]["video"]["playable"] is False
        assert pg_def[vid_pid]["video"]["parts"] == []
        assert pg_def[vid_pid]["video"]["original"] is None
        assert anon.get(f"/api/v1/shared/{s_default['token']}/photos/{vid_pid}/video").status_code == 403
        assert anon.get(f"/api/v1/shared/{s_default['token']}/photos/{vid_pid}/video", params={"source": "original"}).status_code == 403

    # 2) 允许播放视频但不允许下载原图（allow_video=True, allow_download=False）：可播但拒绝 source=original
    s_vid = owner.post(f"/api/v1/albums/{mix_alb}/shares", json={"expires_days": 7, "allow_download": False, "allow_video": True}).json()
    assert s_vid["allow_video"] is True and s_vid["allow_download"] is False
    pg_vid = {p["id"]: p for p in anon.get(f"/api/v1/shared/{s_vid['token']}/photos").json()["photos"]}
    assert pg_vid[dji_pid]["video"]["playable"] is True and pg_vid[dji_pid]["video"]["original"] is None
    assert pg_vid[sony_pid]["video"]["playable"] is True and pg_vid[sony_pid]["video"]["original"] is None
    # 大疆有小副本：默认播放走 .LRF 小副本；无小副本视频走可播 MP4；两者 source=original 一律 403
    r_dji = anon.get(f"/api/v1/shared/{s_vid['token']}/photos/{dji_pid}/video")
    assert r_dji.status_code == 200 and r_dji.content == b"DJI-LRF-PROXY-DATA"
    r_sony = anon.get(f"/api/v1/shared/{s_vid['token']}/photos/{sony_pid}/video")
    assert r_sony.status_code == 200 and r_sony.content == b"SONY-MP4-WITH-GPS-DATA"
    assert anon.get(f"/api/v1/shared/{s_vid['token']}/photos/{dji_pid}/video", params={"source": "original"}).status_code == 403
    assert anon.get(f"/api/v1/shared/{s_vid['token']}/photos/{sony_pid}/video", params={"source": "original"}).status_code == 403

    # 3) 开启允许下载（allow_download=True）：自动包含视频播放与 source=original；附属文件一律 404
    s_dl = owner.post(f"/api/v1/albums/{mix_alb}/shares", json={"expires_days": 7, "allow_download": True, "allow_video": False}).json()
    assert s_dl["allow_download"] is True and s_dl["allow_video"] is True
    pg_dl = {p["id"]: p for p in anon.get(f"/api/v1/shared/{s_dl['token']}/photos").json()["photos"]}
    assert pg_dl[dji_pid]["video"]["original"] is not None
    r_orig = anon.get(f"/api/v1/shared/{s_dl['token']}/photos/{dji_pid}/video", params={"source": "original"})
    assert r_orig.status_code == 200 and r_orig.content == b"DJI-MP4-ORIGINAL-DATA"
    # downloads 列表与下载接口共用白名单：只含主图/主视频，.SRT/.XML/.XMP/.THM/.LRF 全部 404
    assert [d["id"] for d in pg_dl[pic_pid]["downloads"]] == [fid_of("mix/pic.jpg")]
    assert [d["id"] for d in pg_dl[dji_pid]["downloads"]] == [fid_of("mix/DJI_0001.MP4")]
    assert [d["id"] for d in pg_dl[sony_pid]["downloads"]] == [fid_of("mix/C0001.MP4")]
    for forbidden_rel in ("mix/pic.xmp", "mix/DJI_0001.SRT", "mix/DJI_0001.THM", "mix/DJI_0001.LRF", "mix/C0001M01.XML"):
        r_forb = anon.get(f"/api/v1/shared/{s_dl['token']}/files/{fid_of(forbidden_rel)}")
        assert r_forb.status_code == 404 and r_forb.json()["error"]["message"] == shares.EXPIRED_MSG, f"{forbidden_rel} 应返回 404"
    r_vid_dl = anon.get(f"/api/v1/shared/{s_dl['token']}/files/{fid_of('mix/DJI_0001.MP4')}")
    assert r_vid_dl.status_code == 200 and r_vid_dl.content == b"DJI-MP4-ORIGINAL-DATA"
    assert f"video-{dji_pid}.mp4" in r_vid_dl.headers["content-disposition"]


def test_geo_refresh_isolates_hidden_nearby_and_geo_days_and_toggles_both_ways(library, tmp_path):
    """可见照片的 nearby 与 geo_days 都不借隐藏文件夹；隐藏照片可自由借；切换“不给家人看”双向即时重算。"""
    secret_root = tmp_path / "SecretGeo"
    secret_root.mkdir()
    secret_fid = folders.add(library.store, str(secret_root), name="私密地点")

    # 1) nearby：
    # - 2024-06-01：隐藏文件夹有拉萨 GPS，可见照片 vis_only_near_hid 距其 10 分钟；隐藏无 GPS 照片 hid_near_hid 距其 15 分钟
    # - 2024-06-02：隐藏文件夹有拉萨 GPS（10:00），可见文件夹有杭州 GPS（10:40），可见无 GPS 照片 vis_both（10:05）应跳过更近的隐藏锚点改借杭州；隐藏无 GPS 照片 hid_near_vis（10:45）可借可见杭州
    make_photo(secret_root / "hid_lhasa_1.jpg", seed=801, taken="2024-06-01T10:00:00", gps=(29.6525, 91.1721))
    make_photo(library.root / "vis_only_near_hid.jpg", seed=802, taken="2024-06-01T10:10:00")
    make_photo(secret_root / "hid_near_hid.jpg", seed=803, taken="2024-06-01T10:15:00")

    make_photo(secret_root / "hid_lhasa_2.jpg", seed=804, taken="2024-06-02T10:00:00", gps=(29.6525, 91.1721))
    make_photo(library.root / "vis_hz_gps.jpg", seed=805, taken="2024-06-02T10:40:00", gps=(30.25, 120.17))
    make_photo(library.root / "vis_both.jpg", seed=806, taken="2024-06-02T10:05:00")
    make_photo(secret_root / "hid_near_vis.jpg", seed=807, taken="2024-06-02T10:45:00")

    # 2) geo_days（model）：
    # - 2024-07-01 只有隐藏照片（京都）；2024-07-02 有可见的相机原始时间照片（成都）
    # - vis_probe 是另一天的可见无 GPS 照片，用来验证家人手改时间到 2024-07-01 借不到京都，改到 2024-07-02 可用成都
    make_photo(secret_root / "hid_kyoto.jpg", seed=808, taken="2024-07-01T09:00:00")
    make_photo(library.root / "vis_chengdu_cam.jpg", seed=809, taken="2024-07-02T09:00:00")
    make_photo(library.root / "vis_probe.jpg", seed=810, taken="2024-08-10T12:00:00")
    library.index()

    vis_only_near_hid = library.id("vis_only_near_hid.jpg")
    hid_near_hid = library.id("hid_near_hid.jpg")
    vis_both = library.id("vis_both.jpg")
    hid_near_vis = library.id("hid_near_vis.jpg")
    hid_kyoto = library.id("hid_kyoto.jpg")
    vis_chengdu_cam = library.id("vis_chengdu_cam.jpg")
    vis_probe = library.id("vis_probe.jpg")

    tn = now()
    with library.store.tx() as c:
        for pid in (hid_kyoto, vis_chengdu_cam, vis_probe):
            cid = c.execute("SELECT content_id FROM photos WHERE id=?", (pid,)).fetchone()[0]
            c.execute("INSERT OR REPLACE INTO vision(content_id, model, prompt_ver, created_at, description) VALUES(?, 'm', 'p1', ?, '街景')", (cid, tn))
        c.execute(
            "INSERT INTO geo_days(day, status, shots, attempts, model, prompt_ver, created_at, country, province, city, lat, lon, raw) "
            "VALUES('2024-07-01', 'agreed', 6, 1, 'm', 'p1', ?, '日本', '京都府', '京都', 35.0116, 135.7681, '{}')",
            (tn,),
        )
        c.execute(
            "INSERT INTO geo_days(day, status, shots, attempts, model, prompt_ver, created_at, country, province, city, lat, lon, raw) "
            "VALUES('2024-07-02', 'agreed', 6, 1, 'm', 'p1', ?, '中国', '四川省', '成都', 30.5728, 104.0668, '{}')",
            (tn,),
        )
    geo.refresh(library.store)
    search.refresh_texts(library.store)

    built = _pw_app(library.store)
    auth.save_role(library.store, {"name": "家人", "password": FAMILY_PW, "can": ["info"]})
    owner = _login(built, OWNER_PW)
    fam = _login(built, FAMILY_PW)

    # 隐藏前：vis_only_near_hid 与 vis_both 都借了更近的拉萨；先把 vis_probe 手改到 2024-07-01 时也能拿到京都（此时 secret_fid 尚未隐藏）
    assert owner.get(f"/api/v1/photos/{vis_only_near_hid}").json()["place"]["city"] == "拉萨"
    assert owner.get(f"/api/v1/photos/{vis_both}").json()["place"]["city"] == "拉萨"
    r_probe = fam.patch(f"/api/v1/photos/{vis_probe}", json={"taken_at": "2024-07-01T15:00:00"})
    assert r_probe.status_code == 200 and r_probe.json()["place"]["city"] == "京都"

    # 方向一：勾选“不给家人看” -> 立即重算地点、搜索词和词表
    assert owner.patch(f"/api/v1/folders/{secret_fid}", json={"family_hidden": True}).status_code == 200
    assert fam.get(f"/api/v1/photos/{vis_only_near_hid}").json()["place"] is None
    assert owner.get(f"/api/v1/photos/{vis_only_near_hid}").json()["place"] is None
    assert fam.get(f"/api/v1/photos/{vis_both}").json()["place"]["city"] == "杭州"
    assert fam.get(f"/api/v1/photos/{vis_probe}").json()["place"] is None
    # 隐藏照片依然可以借隐藏锚点、可见锚点以及隐藏日的 geo_days
    assert owner.get(f"/api/v1/photos/{hid_near_hid}").json()["place"]["city"] == "拉萨"
    assert owner.get(f"/api/v1/photos/{hid_near_vis}").json()["place"]["city"] == "杭州"
    assert owner.get(f"/api/v1/photos/{hid_kyoto}").json()["place"]["city"] == "京都"
    # 家人侧搜索、筛选项、understand 均搜不到拉萨与京都
    for secret_city in ("拉萨", "京都"):
        assert fam.get("/api/v1/photos", params={"q": secret_city}).json()["total"] == 0
        assert fam.get("/api/v1/photos", params={"place": secret_city}).json()["total"] == 0
        assert fam.get("/api/v1/photos/understand", params={"q": secret_city}).json()["parts"] == []
        assert all(p.get("city") != secret_city for p in fam.get("/api/v1/photos/facets").json()["places"])

    # 家人在隐藏状态下把照片时间手改到只有隐藏照片的 2024-07-01（单张 geo.refresh(only=...)）同样借不到京都
    r_try_secret_day = fam.patch(f"/api/v1/photos/{vis_probe}", json={"taken_at": "2024-07-01T18:00:00"})
    assert r_try_secret_day.status_code == 200 and r_try_secret_day.json()["place"] is None
    # 改到有可见非手改照片的 2024-07-02 则正常获得成都，再改回 2024-07-01 立即清空
    r_try_vis_day = fam.patch(f"/api/v1/photos/{vis_probe}", json={"taken_at": "2024-07-02T18:00:00"})
    assert r_try_vis_day.status_code == 200 and r_try_vis_day.json()["place"]["city"] == "成都"
    assert fam.patch(f"/api/v1/photos/{vis_probe}", json={"taken_at": "2024-07-01T18:00:00"}).json()["place"] is None

    # 单张重算与全量重算结果完全一致
    full_places = [tuple(r) for r in library.store.conn.execute("SELECT * FROM places ORDER BY photo_id")]
    for pid, *_ in full_places:
        library.store.conn.execute("DELETE FROM places WHERE photo_id=?", (pid,))
        geo.refresh(library.store, only=pid)
    assert [tuple(r) for r in library.store.conn.execute("SELECT * FROM places ORDER BY photo_id")] == full_places

    # 方向二：取消勾选“不给家人看” -> 立即恢复从该文件夹借地点与按天推测，再勾回再次清除
    assert owner.patch(f"/api/v1/folders/{secret_fid}", json={"family_hidden": False}).status_code == 200
    assert fam.get(f"/api/v1/photos/{vis_only_near_hid}").json()["place"]["city"] == "拉萨"
    assert fam.get(f"/api/v1/photos/{vis_both}").json()["place"]["city"] == "拉萨"
    assert fam.get(f"/api/v1/photos/{vis_probe}").json()["place"]["city"] == "京都"
    assert fam.get("/api/v1/photos", params={"q": "拉萨"}).json()["total"] >= 3
    assert fam.get("/api/v1/photos", params={"q": "京都"}).json()["total"] >= 2

    assert owner.patch(f"/api/v1/folders/{secret_fid}", json={"family_hidden": True}).status_code == 200
    assert fam.get(f"/api/v1/photos/{vis_only_near_hid}").json()["place"] is None
    assert fam.get(f"/api/v1/photos/{vis_both}").json()["place"]["city"] == "杭州"
    assert fam.get(f"/api/v1/photos/{vis_probe}").json()["place"] is None
    assert fam.get("/api/v1/photos", params={"q": "拉萨"}).json()["total"] == 0
    assert fam.get("/api/v1/photos", params={"q": "京都"}).json()["total"] == 0


@pytest.mark.timing
def test_geo_refresh_70k_performance(library, tmp_path):
    """7 万张照片（含隐藏文件夹、GPS 锚点与 100 天 geo_days）重算地点耗时平稳。"""
    secret_root = tmp_path / "hidden70k_geo"
    secret_root.mkdir()
    sec_fid = folders.add(library.store, str(secret_root), name="隐藏")
    folders.update(library.store, sec_fid, {"family_hidden": True})
    vis_fid = library.folder_id
    places.load(library.store.cfg.places_file)

    t0 = datetime(2018, 1, 1)
    tn = now()
    p_rows, m_rows, c_rows, v_rows = [], [], [], []
    for i in range(1, 70_001):
        dt = (t0 + timedelta(minutes=i * 37)).isoformat()
        fid = sec_fid if i % 14 == 0 else vis_fid
        p_rows.append((i, fid, "d", f"p{i:06d}", tn, dt, "camera", i))
        c_rows.append((i, f"{i:032x}", tn))
        has_gps = i % 3 == 0
        lat, lon = (39.9042, 116.4074) if (has_gps and fid == vis_fid) else ((29.6525, 91.1721) if has_gps else (None, None))
        m_rows.append((i, "s", "basic", dt, "camera", dt, lat, lon))
        if i % 5 == 0:
            v_rows.append((i, "m", "p1", tn, "风景"))
    d_rows = [
        ((t0 + timedelta(days=d * 15)).strftime("%Y-%m-%d"), "agreed", 10, 1, "m", "p1", tn, "中国", "北京市", "北京", 39.9, 116.4, "{}")
        for d in range(100)
    ]
    with library.store.tx() as c:
        c.executemany("INSERT INTO contents(id, fingerprint, added_at) VALUES(?,?,?)", c_rows)
        c.executemany("INSERT INTO photos(id, folder_id, dir, stem, added_at, taken_at, taken_src, content_id) VALUES(?,?,?,?,?,?,?,?)", p_rows)
        c.executemany("INSERT INTO meta(photo_id, sig, reader, auto_at, auto_src, utc_at, gps_lat, gps_lon) VALUES(?,?,?,?,?,?,?,?)", m_rows)
        c.executemany("INSERT INTO vision(content_id, model, prompt_ver, created_at, description) VALUES(?,?,?,?,?)", v_rows)
        c.executemany("INSERT INTO geo_days(day, status, shots, attempts, model, prompt_ver, created_at, country, province, city, lat, lon, raw) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", d_rows)

    geo.refresh(library.store)
    runs = []
    for _ in range(3):
        s = time.process_time()
        geo.refresh(library.store)
        runs.append((time.process_time() - s) * 1000)
    median_ms = sorted(runs)[1]
    # macOS（M3 Max 约 380ms）保持 800ms 上限不放宽；非 macOS 机器较慢（Windows 真机约 844ms、Linux 服务器 872~1275ms），放宽到 2000ms
    limit_ms = 800.0 if sys.platform == "darwin" else 2000.0
    assert median_ms < limit_ms, f"7 万张照片 geo.refresh 过慢：{median_ms:.1f}ms"


@pytest.mark.timing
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
    fam_acc = access.Access("family", hidden_folders=frozenset({sec_fid}))
    # 预热缓存页
    search.timeline(conn, {}, access=api.access.OWNER)
    search.timeline(conn, {}, access=fam_acc)
    search.page(conn, {}, "newest", None, 100, access=api.access.OWNER)
    search.page(conn, {}, "newest", None, 100, access=fam_acc)

    # Windows 上 process_time 步长约 15.6ms，单次量不出 10ms 差别；每轮连跑多遍均摊，既保留 CPU 用时口径又把步长误差压到 ~1.3ms
    rounds, reps = (5, 12) if sys.platform == "win32" else (7, 1)

    def timed_ms(fn):
        t0 = time.process_time()
        for _ in range(reps):
            fn()
        return (time.process_time() - t0) * 1000 / reps

    owner_tls, fam_tls, owner_pgs, fam_pgs = [], [], [], []
    for _ in range(rounds):
        owner_tls.append(timed_ms(lambda: search.timeline(conn, {}, access=api.access.OWNER)))
        fam_tls.append(timed_ms(lambda: search.timeline(conn, {}, access=fam_acc)))
        owner_pgs.append(timed_ms(lambda: search.page(conn, {}, "newest", None, 100, access=api.access.OWNER)))
        fam_pgs.append(timed_ms(lambda: search.page(conn, {}, "newest", None, 100, access=fam_acc)))

    mid = rounds // 2
    owner_tl, fam_tl = sorted(owner_tls)[mid], sorted(fam_tls)[mid]
    owner_pg, fam_pg = sorted(owner_pgs)[mid], sorted(fam_pgs)[mid]

    assert fam_tl - owner_tl <= 10.0, f"7 万张时间线家人比主人慢 {fam_tl - owner_tl:.2f}ms (owner={owner_tl:.2f}ms, family={fam_tl:.2f}ms)"
    assert fam_pg - owner_pg <= 10.0, f"7 万张首页家人比主人慢 {fam_pg - owner_pg:.2f}ms (owner={owner_pg:.2f}ms, family={fam_pg:.2f}ms)"


@pytest.mark.parametrize("from_ver", [5, 6, 7, 8])
def test_upgrade_without_roles(library, cfg, from_ver):
    make_photo(library.root / "u.jpg")
    library.index()
    library.store.close()
    downgrade = "ALTER TABLE sessions DROP COLUMN role_id; DROP TABLE roles; ALTER TABLE albums DROP COLUMN description; "
    if from_ver < 8:
        downgrade += "ALTER TABLE marks DROP COLUMN tucked;"
    if from_ver <= 6:
        downgrade = "DROP TABLE shares; ALTER TABLE sessions DROP COLUMN role; ALTER TABLE folders DROP COLUMN family_hidden; " + downgrade
    if from_ver == 5:
        downgrade = "DROP TABLE renders; " + downgrade
    with sqlite3.connect(cfg.user_db) as c:
        c.executescript(downgrade)
        c.execute(f"PRAGMA user_version={from_ver}")
    c.close()

    library.store = Store(cfg)
    conn = library.store.conn
    assert conn.execute("PRAGMA u.user_version").fetchone()[0] == 9
    assert auth.roles(conn) == []
    assert conn.execute("SELECT COUNT(*) FROM u.renders").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM u.shares").fetchone()[0] == 0
    assert "role" in [r[1] for r in conn.execute("PRAGMA u.table_info(sessions)")]
    assert "family_hidden" in [r[1] for r in conn.execute("PRAGMA u.table_info(folders)")]
    assert "tucked" in [r[1] for r in conn.execute("PRAGMA u.table_info(marks)")]
    # 原有文件夹默认对家人可见
    assert conn.execute("SELECT family_hidden FROM u.folders WHERE id=?", (library.folder_id,)).fetchone()[0] == 0


def test_migrate_family_password(library, cfg):
    auth.set_password(library.store, OWNER_PW)
    library.store.close()
    with sqlite3.connect(cfg.user_db) as c:
        c.executescript("ALTER TABLE sessions DROP COLUMN role_id; DROP TABLE roles; ALTER TABLE albums DROP COLUMN description; PRAGMA user_version=8;")
        c.execute("INSERT INTO kv VALUES ('family_password',?)", (auth.hash_password(FAMILY_PW),))
    library.store = Store(cfg)
    assert not library.store.conn.execute("SELECT 1 FROM u.kv WHERE key='family_password'").fetchone()
    fam = _login(app.build(library.store, Indexer(library.store), token=None), FAMILY_PW)
    who = fam.get("/api/v1/session").json()
    assert who["role_name"] == "家人" and who["can"] == ["upload", "download"]


def test_limit_and_all_passwords_checked(library, monkeypatch):
    monkeypatch.setattr(auth, "SCRYPT_LOG_N", 8)
    built = _pw_app(library.store)
    owner = _login(built, OWNER_PW)
    for i in range(11):
        r = owner.post("/api/v1/roles", json={"name": str(i), "password": f"password{i}"})
        assert r.status_code == (201 if i < 10 else 400)
    checked = []
    verify = auth.verify_password
    monkeypatch.setattr(auth, "verify_password", lambda p, h: checked.append(h) or verify(p, h))
    for password in [OWNER_PW, "password0", "password9"]:
        checked.clear()
        _login(built, password)
        assert len(set(checked)) == len(checked) == 11


def test_permissions_on_every_route(library, monkeypatch):
    monkeypatch.setattr(auth, "SCRYPT_LOG_N", 8)

    # POST /updates/check 会查版本更新，测试不能连外网，用本机假接口兜住
    class FakeReleases(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"[]")

        def log_message(self, *_):
            pass

    fake_github = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeReleases)
    threading.Thread(target=fake_github.serve_forever, daemon=True).start()
    monkeypatch.setattr(updates, "RELEASES_URL", f"http://127.0.0.1:{fake_github.server_port}/releases")
    try:
        store = library.store
        built = _pw_app(store)
        owner = _login(built, OWNER_PW)
        share = shares.create(store, userdata.create_album(store, "公开", []), allow_download=True)["token"]
        routes = api.routes(store, Indexer(store), auth.Auth(store, None))
        # 每个请求都经过 Gate 和路由。空参数和不存在的编号可以报业务错误，不能跳过验权。
        for mode in ["guest", "share", "none", *access.PERMISSIONS, "owner"]:
            if mode in ("guest", "share"):
                c = TestClient(built, base_url=BASE, headers={"Origin": BASE})
                if mode == "share":
                    c.headers["Authorization"] = f"Bearer {share}"
            elif mode == "owner":
                c = owner
            else:
                auth.save_role(store, {"name": mode, "password": "password-" + mode, "can": [] if mode == "none" else [mode]})
                c = _login(built, "password-" + mode)
            for route in sorted(routes, key=lambda r: r.path == "/session" and "DELETE" in r.methods):
                path = route.path
                method, = route.methods - {"HEAD"}
                key = method, path
                url = "/api/v1" + _sample_path(path.replace("{token:str}", share).replace("{id:int}", "99999"))
                kw = {"json": {}} if method in ("POST", "PATCH", "PUT") and path != "/uploads" else {}
                r = c.request(method, url, **kw)
                if key in EXPECTED_PUBLIC_ROUTES or mode == "owner":
                    allowed = r.status_code not in (401, 403)
                elif mode in ("guest", "share"):
                    allowed = r.status_code == 401
                elif key in COVERED_FAMILY_ROUTES or mode in PERMISSION_ROUTES.get(key, ()):
                    allowed = r.status_code not in (401, 403)
                else:
                    allowed = r.status_code == 403
                assert allowed and r.status_code < 500, (mode, key, r.status_code, r.text[:150])
    finally:
        fake_github.shutdown()
        fake_github.server_close()


def test_hidden_album_slots_and_edits(library, tmp_path):
    store = library.store
    secret = tmp_path / "secret"
    secret.mkdir()
    fid = folders.add(store, str(secret))
    for i in range(4):
        make_photo((secret if i == 1 else library.root) / f"{i}.jpg", seed=i, taken="1999-01-01T10:00:00" if i == 1 else "2024-05-01T10:00:00")
    library.index()
    a, hidden, b, d = [store.conn.execute("SELECT id FROM photos WHERE stem=?", (str(i),)).fetchone()[0] for i in range(4)]
    folders.update(store, fid, {"family_hidden": True})
    mix = userdata.create_album(store, "混合", [a, hidden, b, d])
    private = userdata.create_album(store, "私密", [hidden])
    other = userdata.create_album(store, "第二本", [b])
    userdata.update_album(store, mix, {"cover_photo_id": hidden})
    built = _pw_app(store)
    role = auth.save_role(store, {"name": "家人", "password": FAMILY_PW, "can": ["albums", "star"]})
    c = _login(built, FAMILY_PW)
    base = "/api/v1/albums"
    path = f"{base}/{mix}"
    for pid in [hidden, 99999]:
        for url in ["/api/v1/photos/star", base, path + "/photos", path + "/photos/remove", path + "/photos/move"]:
            body = {"photo_ids": [a, pid]}
            if url == base:
                body["title"] = "新建"
            if url.endswith("star"):
                body["starred"] = True
            assert c.post(url, json=body).status_code == 404
        assert c.patch(f"/api/v1/photos/{pid}", json={"starred": True}).status_code == 404
        assert c.patch(path, json={"cover_photo_id": pid}).status_code == 404
        assert c.post(path + "/photos/move", json={"photo_ids": [a], "before": pid}).status_code == 404
    for aid in [private, 99999]:
        assert c.patch(f"{base}/{aid}", json={"title": "改"}).status_code == 404
        assert c.post(f"{base}/{aid}/photos", json={"photo_ids": [b]}).status_code == 404
        assert c.put(base + "/order", json={"album_ids": [mix, aid, other]}).status_code == 409
    assert c.put(base + "/order", json={"album_ids": [other, mix]}).status_code == 200
    assert [r["id"] for r in userdata.albums(store.conn)] == [other, private, mix]
    renamed = c.patch(path, json={"title": "海边", "description": "夏天", "cover_photo_id": None}).json()
    assert renamed["title"] == "海边" and renamed["description"] == "夏天" and renamed["photos"] == 3
    assert renamed["taken_from"] == "2024-05-01" and userdata.albums(store.conn, mix)[0]["taken_from"] == "1999-01-01"  # 不透露隐藏照片的日期
    assert renamed["cover_photo_id"] == a and userdata.albums(store.conn, mix)[0]["cover_photo_id"] == hidden
    assert c.post(path + "/photos/remove", json={"photo_ids": [a]}).json()["photos"] == 2
    assert c.post(path + "/photos/move", json={"photo_ids": [d], "before": b}).json()["cover_photo_id"] == d
    assert [tuple(r) for r in store.conn.execute("""SELECT position,photo_id FROM u.album_items JOIN u.links USING(mark_id)
                                                   WHERE album_id=? ORDER BY position""", (mix,))] == [(2, hidden), (3, d), (4, b)]
    cursor = c.get("/api/v1/photos", params={"album_id": mix, "sort": "album", "limit": 1}).json()["next_cursor"]
    assert search._decode(cursor, "album", 2) == [1, d]
    assert c.post(path + "/photos/remove", json={"photo_ids": [b, d]}).json()["photos"] == 0
    assert c.get(path).status_code == 404
    assert c.post(base, json={"title": "家人建的", "photo_ids": [b]}).status_code == 201
    assert c.post(f"{base}/{other}/photos", json={"photo_ids": [a]}).json()["added"] == 1

    # 家人存自动相册：按自动相册展开口径计数，只有重复副本、连拍副张或隐藏照片时返回 400 且不留下空相册
    (library.root / "dup_sub").mkdir()
    (library.root / "dup_sub" / "copy.jpg").write_bytes((library.root / "2.jpg").read_bytes())
    library.index()
    dup_pid = library.id("dup_sub/copy.jpg")
    assert store.conn.execute("SELECT copy_of FROM photos WHERE id=?", (dup_pid,)).fetchone()[0] == b
    before_albums = store.conn.execute("SELECT COUNT(*) FROM u.albums").fetchone()[0]
    for empty_filters in (
        {"folder_id": library.folder_id, "dir": "dup_sub"},
        {"folder_id": fid},
        {"q": "不存在的词xyz"},
    ):
        r_empty = c.post(base, json={"title": "空自动相册", "filters": empty_filters})
        assert r_empty.status_code == 400 and r_empty.json()["error"]["code"] == "invalid_request"
        assert store.conn.execute("SELECT COUNT(*) FROM u.albums").fetchone()[0] == before_albums
    r_ok_auto = c.post(base, json={"title": "有照片的自动相册", "filters": {"folder_id": library.folder_id}})
    assert r_ok_auto.status_code == 201 and r_ok_auto.json()["photos"] >= 1

    photo = f"/api/v1/photos/{a}"
    assert c.patch(photo, json={"starred": True, "description": "不可改"}).status_code == 403
    assert not c.get(photo).json()["starred"]
    assert c.post("/api/v1/photos/star", json={"photo_ids": [a], "starred": True}).status_code == 200
    assert c.patch(photo, json={"starred": False}).json()["starred"] is False
    auth.save_role(store, {"can": ["info"]}, role["id"])
    for field in ("starred", "tucked", "keep_original"):
        assert c.patch(photo, json={field: True}).status_code == 403
    assert c.patch(photo, json={"description": "海边", "taken_at": "2026-01-02T13:14", "place": {"city": "厦门"}}).status_code == 200
