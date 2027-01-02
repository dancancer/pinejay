"""界面从备份恢复：选择性合并、校验拒绝、旧版升级、失败兜底与真实 serve --desktop 重启循环。"""
import errno
import io
import json
import logging
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import numpy as np
import pytest
from PIL import Image

from pinejay import __main__ as cli_main, auth, edits, folders, indexer, people, settings, shares, userdata
from pinejay.config import Config
from pinejay.store import Store, USER_VERSION, now

from .conftest import client_for, make_photo


def _file_fp(lib, rel: str) -> str:
    row = lib.store.conn.execute(
        "SELECT c.fingerprint FROM files f JOIN contents c ON c.id=f.content_id WHERE f.rel_path=?", (rel,)
    ).fetchone()
    assert row is not None
    return row[0]


def _make_jpeg(size: tuple[int, int] = (64, 64), color: tuple[int, int, int] = (40, 120, 200)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "JPEG", quality=90)
    return buf.getvalue()


def _wait_for_restore(http: httpx.Client, rid: str, timeout: float = 20.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            r = http.get("/api/v1/backups", timeout=2.0)
            if r.status_code == 200:
                body = r.json()
                last = body.get("last_restore")
                if last and last.get("id") == rid:
                    return body
        except httpx.HTTPError:
            pass
        time.sleep(0.15)
    raise AssertionError(f"等待恢复 {rid} 超时")


def test_desktop_serve_restore_roundtrip_and_undo(tmp_path):
    """走真的 serve --desktop 子进程：加星标和相册 → 备份 → 改掉 → 恢复 → 同地址同令牌可用 → 再用恢复前另存的那份换回来。"""
    photos = tmp_path / "photos"
    data = tmp_path / "data"
    for i, name in enumerate(("a.jpg", "b.jpg", "c.jpg")):
        make_photo(photos / name, seed=10 + i, taken=f"2024-05-0{i + 1}T10:00:00")

    env = {**os.environ, "PINEJAY_RELIEF_URL": "http://127.0.0.1:1/", "PINEJAY_WORKERS": "0"}
    subprocess.run([sys.executable, "-m", "pinejay", "--data-dir", str(data), "add-folder", str(photos)], check=True, env=env)
    subprocess.run([sys.executable, "-m", "pinejay", "--data-dir", str(data), "scan"], check=True, env=env)

    proc = subprocess.Popen(
        [sys.executable, "-m", "pinejay", "--data-dir", str(data), "serve", "--desktop"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
    )
    try:
        ready_line = proc.stdout.readline()
        ready = json.loads(ready_line)
        assert ready["event"] == "ready"
        url, token = ready["url"], ready["token"]

        with httpx.Client(base_url=url, headers={"Authorization": f"Bearer {token}", "Origin": url}, timeout=10.0) as http:
            items = http.get("/api/v1/photos").json()["photos"]
            assert len(items) == 3
            by_stem = {http.get(f"/api/v1/photos/{p['id']}").json()["files"][0]["rel_path"]: p["id"] for p in items}
            p_a, p_b, p_c = by_stem["a.jpg"], by_stem["b.jpg"], by_stem["c.jpg"]

            # 备份前：a 加星、建相册“回忆”含 a 和 b、改说明
            assert http.post("/api/v1/photos/star", json={"photo_ids": [p_a], "starred": True}).status_code == 200
            alb = http.post("/api/v1/albums", json={"title": "回忆", "photo_ids": [p_a, p_b]}).json()
            assert http.patch(f"/api/v1/photos/{p_a}", json={"description": "海边日落"}).status_code == 200
            bak1 = http.post("/api/v1/backups", json={}).json()["name"]

            # 改掉：取消 a 星标、给 c 加星、删旧相册建新相册、改说明
            assert http.post("/api/v1/photos/star", json={"photo_ids": [p_a], "starred": False}).status_code == 200
            assert http.post("/api/v1/photos/star", json={"photo_ids": [p_c], "starred": True}).status_code == 200
            assert http.delete(f"/api/v1/albums/{alb['id']}").status_code == 204
            assert http.post("/api/v1/albums", json={"title": "新相册", "photo_ids": [p_c]}).status_code == 201
            assert http.patch(f"/api/v1/photos/{p_a}", json={"description": "改坏了"}).status_code == 200

            # 发起恢复：返回 202，服务原地重启并用同一个地址和令牌恢复服务
            resp = http.post("/api/v1/backups/restore", json={"name": bak1})
            assert resp.status_code == 202
            rid1 = resp.json()["id"]
            after1 = _wait_for_restore(http, rid1)
            assert after1["last_restore"]["ok"] is True
            assert after1["last_restore"]["name"] == bak1
            assert after1["last_restore"]["reason"] is None
            assert "error" not in after1["last_restore"]

            # 同一个地址和令牌还能用，星标、相册、说明都回到 bak1，照片能对上
            starred = {p["id"] for p in http.get("/api/v1/photos?starred=true").json()["photos"]}
            assert starred == {p_a}
            albums_now = http.get("/api/v1/albums").json()["albums"]
            assert [a["title"] for a in albums_now] == ["回忆"]
            assert albums_now[0]["photos"] == 2
            assert http.get(f"/api/v1/photos/{p_a}").json()["description"]["text"] == "海边日落"

            # 用恢复前自动另存的那份（排在列表最前面的新备份）换回来
            safety_bak = after1["backups"][0]["name"]
            assert safety_bak != bak1
            resp2 = http.post("/api/v1/backups/restore", json={"name": safety_bak})
            assert resp2.status_code == 202
            after2 = _wait_for_restore(http, resp2.json()["id"])
            assert after2["last_restore"]["ok"] is True
            assert {p["id"] for p in http.get("/api/v1/photos?starred=true").json()["photos"]} == {p_c}
            assert [a["title"] for a in http.get("/api/v1/albums").json()["albums"]] == ["新相册"]
            assert http.get(f"/api/v1/photos/{p_a}").json()["description"]["text"] == "改坏了"

        # 关掉标准输入（模拟桌面外壳退出），循环必须结束且 ready 只打印过一次
        proc.stdin.close()
        assert proc.wait(timeout=10) == 0
        extra_stdout = proc.stdout.read()
        assert extra_stdout == ""
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=5)


def test_selective_merge_preserves_security_and_edits(library, tmp_path):
    """第 4 条全项检查：分享不复活、密码/会话/角色/不给家人看保持现状、修图不丢且补回独有修图、todo_album_id 对得上。"""
    secret_dir = tmp_path / "secret"
    secret_dir.mkdir()
    for i, name in enumerate(("one.jpg", "two.jpg", "three.jpg")):
        make_photo(library.root / name, seed=20 + i, taken=f"2024-06-0{i + 1}T10:00:00")
    make_photo(secret_dir / "s.jpg", seed=30, taken="2024-06-10T10:00:00")
    secret_fid = folders.add(library.store, str(secret_dir))
    library.index()

    store = library.store
    cfg = store.cfg
    p1, p2, p3 = library.id("one.jpg"), library.id("two.jpg"), library.id("three.jpg")
    fp1, fp2, fp3 = _file_fp(library, "one.jpg"), _file_fp(library, "two.jpg"), _file_fp(library, "three.jpg")

    # === 备份前的状态 ===
    auth.set_password(store, "old-owner-pass-1")
    old_role = auth.save_role(store, {"name": "旧家人", "password": "old-family-pass-1", "can": ["download"]})
    lib_uuid = store.library_uuid()
    old_epoch = store.edits_epoch()

    userdata.set_star(store, [p1], True)
    alb_todo = userdata.create_album(store, "旧待修", [p1])
    alb_shared = userdata.create_album(store, "共同相册", [p2])
    settings.update(store, {"todo_album_id": alb_todo, "scan_interval_minutes": 30})
    # 两个分享：一个将来保留，一个将来收回
    share_keep = shares.create(store, alb_shared, allow_download=False)
    share_revoked = shares.create(store, alb_shared, allow_download=True)
    # 人物
    with store.tx() as c:
        pid_person = c.execute("INSERT INTO u.people(name, hidden, created_at) VALUES('爷爷', 0, ?)", (now(),)).lastrowid
        c.execute("INSERT INTO u.person_faces(person_id, fingerprint, cx, cy, belongs) VALUES(?,?,?,?,1)", (pid_person, fp1, 0.5, 0.5))
    # RawLab 修图：fp1（备份后会被更新）和 fp2（备份后会被模拟丢失，只有备份里有，且带快照和渲染图）
    edits.put(store, fp1, 0, {"exp": 0.1}, summary={"look": "BackupLook"})
    edits.put(store, fp2, 0, {"exp": 0.2}, summary={"look": "OnlyInBackup"})
    edits.add_snapshot(store, fp2, 1, {"exp": 0.15}, summary={"look": "SnapBackup"})
    tmp_jpg = tmp_path / "r2.jpg"
    jpg_bytes = _make_jpeg()
    tmp_jpg.write_bytes(jpg_bytes)
    edits.save_render(store, fp2, 1, True, tmp_jpg, len(jpg_bytes), "1234567890abcdef")

    bak = userdata.backup(cfg)

    # === 备份后的变更 ===
    # 改主人密码、发新会话与长期令牌
    auth.set_password(store, "new-owner-pass-2")
    a = auth.Auth(store, None)
    owner_sess = a.issue()
    app_token = a.issue("我的助手")
    # 删掉旧角色、建新角色并发家人会话
    with store.tx() as c:
        c.execute("DELETE FROM u.roles WHERE id=?", (old_role["id"],))
    new_role = auth.save_role(store, {"name": "爱人", "password": "new-family-pass-2", "can": ["star", "albums"]})
    fam_sess = a.issue(None, new_role["id"])
    # 打开“不给家人看”
    folders.update(store, secret_fid, {"family_hidden": True})
    # 收回 share_revoked、改 share_keep 的内容、新建一个备份里没有的分享
    shares.revoke(store, share_revoked["id"])
    with store.tx() as c:
        c.execute("UPDATE u.shares SET allow_download=1 WHERE id=?", (share_keep["id"],))
    alb_new = userdata.create_album(store, "新相册", [p3])
    share_new = shares.create(store, alb_new, allow_download=False)
    # 改设置（scan_interval_minutes 保持现在，todo_album_id 改指新相册）
    settings.update(store, {"todo_album_id": alb_new, "scan_interval_minutes": 360})
    # 改星标、删人名
    userdata.set_star(store, [p1], False)
    userdata.set_star(store, [p3], True)
    with store.tx() as c:
        c.execute("DELETE FROM u.people")
    # 修图：更新 fp1（seq 往前推）、新增 fp3、人为删掉 fp2 模拟“只在备份里存在”
    edits.put(store, fp1, 1, {"exp": 0.9}, summary={"look": "CurrentLook"}, save_snapshot=True)
    edits.put(store, fp3, 0, {"exp": 0.3}, summary={"look": "OnlyCurrent"})
    with store.tx() as c:
        c.execute("DELETE FROM u.edits WHERE fingerprint=?", (fp2,))
    cur_max_seq = store.conn.execute("SELECT CAST(value AS INTEGER) FROM u.kv WHERE key='edit_seq'").fetchone()[0]
    assert cur_max_seq >= 4

    # === 执行选择性恢复 ===
    store.close()
    userdata.restore_from_backup(cfg, bak)
    store = Store(cfg)
    library.store = store
    userdata.relink(store)

    # 1. 整理结果回到备份：星标、相册、人物、todo_album_id
    assert library.starred() == {"one.jpg"}
    assert [a["title"] for a in userdata.albums(store.conn)] == ["旧待修", "共同相册"]
    assert [r["name"] for r in store.conn.execute("SELECT name FROM u.people")] == ["爷爷"]
    assert store.conn.execute("SELECT COUNT(*) FROM u.person_faces").fetchone()[0] == 1
    cur_settings = settings.load(store.conn)
    assert cur_settings.todo_album_id == alb_todo
    assert cur_settings.scan_interval_minutes == 360  # 其他设置保持现状

    # 2. 密码与当前登录、长期令牌保持有效，旧密码无效
    assert auth.verify_password("new-owner-pass-2", auth.stored_password(store.conn))
    assert not auth.verify_password("old-owner-pass-1", auth.stored_password(store.conn))
    checker = auth.Auth(store, None)
    assert checker.check(owner_sess)["role"] == "owner"
    assert checker.check(app_token)["name"] == "我的助手"
    assert checker.check(fam_sess)["role"] == "family"

    # 3. 角色与“不给家人看”保持现状（旧角色不复活）
    assert [r["name"] for r in auth.roles(store.conn)] == ["爱人"]
    assert store.conn.execute("SELECT family_hidden FROM u.folders WHERE id=?", (secret_fid,)).fetchone()[0] == 1

    # 4. 分享链接：收回的不复活、新建的（备份里无）清掉、两边都有的保留并按现在的内容
    live_shares = store.conn.execute("SELECT token, album_id, allow_download FROM u.shares").fetchall()
    assert [(r["token"], r["album_id"], r["allow_download"]) for r in live_shares] == [
        (share_keep["token"], alb_shared, 1)
    ]

    # 5. RawLab 修图：fp1/fp3 保持现状，fp2 补回来（含快照与渲染图），seq 接在现在最大之后且不重复，edit_seq 对得上
    rows = {r["fingerprint"]: r for r in store.conn.execute("SELECT * FROM u.edits")}
    assert set(rows) == {fp1, fp2, fp3}
    assert json.loads(rows[fp1]["state"]) == {"exp": 0.9}
    assert json.loads(rows[fp3]["state"]) == {"exp": 0.3}
    assert json.loads(rows[fp2]["state"]) == {"exp": 0.2}
    assert rows[fp2]["seq"] == cur_max_seq + 1
    assert len({r["seq"] for r in rows.values()}) == 3
    assert store.conn.execute("SELECT CAST(value AS INTEGER) FROM u.kv WHERE key='edit_seq'").fetchone()[0] == cur_max_seq + 1
    assert len(edits.list_snapshots(store.conn, fp2)) == 1
    assert store.conn.execute("SELECT digest FROM u.renders WHERE fingerprint=?", (fp2,)).fetchone()[0] == "1234567890abcdef"
    assert store.edits_epoch() != old_epoch
    assert store.library_uuid() == lib_uuid


def test_restore_from_unreadable_current_db_clears_sessions_and_shares(library):
    """现在的 user.db 读不了时，整份用备份的，但清掉 sessions 和 shares。"""
    make_photo(library.root / "a.jpg", seed=1, taken="2024-05-01T10:00:00")
    library.index()
    store = library.store
    cfg = store.cfg
    pid = library.id("a.jpg")
    userdata.set_star(store, [pid], True)
    alb = userdata.create_album(store, "相册", [pid])
    auth.set_password(store, "owner-pass-1234")
    auth.Auth(store, None).issue()
    shares.create(store, alb, allow_download=True)
    bak = userdata.backup(cfg)

    store.close()
    cfg.user_db.write_bytes(b"corrupted-not-sqlite" * 100)
    userdata.restore_from_backup(cfg, bak)

    store = Store(cfg)
    library.store = store
    userdata.relink(store)
    assert library.starred() == {"a.jpg"}
    assert store.conn.execute("SELECT COUNT(*) FROM u.sessions").fetchone()[0] == 0
    assert store.conn.execute("SELECT COUNT(*) FROM u.shares").fetchone()[0] == 0
    assert list(cfg.data_dir.glob("user.db.damaged-*"))


def test_reject_invalid_newer_and_path_backups(library, client):
    """坏的备份、比程序新的备份、名字带路径的、不存在的，都拒绝且不写待办文件、数据不变。"""
    make_photo(library.root / "a.jpg", seed=1)
    library.index()
    cfg = library.store.cfg
    good = userdata.backup(cfg)

    # 坏的备份
    corrupt = cfg.backup_dir / "user-20240101-000000.db"
    corrupt.write_bytes(b"not a database")
    assert client.post("/api/v1/backups/restore", json={"name": corrupt.name}).status_code == 409

    # 比程序新的备份
    newer = cfg.backup_dir / "user-20240102-000000.db"
    shutil.copy2(good, newer)
    conn = sqlite3.connect(newer)
    conn.execute(f"PRAGMA user_version={USER_VERSION + 1}")
    conn.close()
    r = client.post("/api/v1/backups/restore", json={"name": newer.name})
    assert r.status_code == 409 and r.json()["error"]["code"] == "incompatible_backup"

    # 名字带路径或不存在
    for bad in ("../user.db", f"backups/{good.name}", r"sub\user-20240101-000000.db", "..", ""):
        assert client.post("/api/v1/backups/restore", json={"name": bad}).status_code == 400
    assert client.post("/api/v1/backups/restore", json={"name": "user-19990101-000000.db"}).status_code == 404
    assert not userdata.has_pending_restore(cfg)


def test_old_v4_backup_can_be_restored_selectively(library, tmp_path):
    """旧版本（v4）的备份在内存里升到当前版本后再合并恢复，保留现状的角色与修图。"""
    make_photo(library.root / "a.jpg", seed=1, taken="2024-05-01T10:00:00")
    make_photo(library.root / "b.jpg", seed=2, taken="2024-05-02T10:00:00")
    library.index()
    store = library.store
    cfg = store.cfg
    p1, p2 = library.id("a.jpg"), library.id("b.jpg")
    fp2 = _file_fp(library, "b.jpg")
    userdata.set_star(store, [p1], True)
    userdata.create_album(store, "老相册", [p1])
    bak_src = userdata.backup(cfg)

    # 降级成 v4 旧备份（与 test_edits.py 同法）
    old_bak = cfg.backup_dir / "user-20230101-000000.db"
    shutil.copy2(bak_src, old_bak)
    conn = sqlite3.connect(old_bak)
    conn.execute("DROP TABLE IF EXISTS renders")
    conn.execute("DROP TABLE edit_snapshots")
    conn.execute("DROP TABLE edits")
    conn.executescript("ALTER TABLE sessions DROP COLUMN role_id; DROP TABLE roles; ALTER TABLE albums DROP COLUMN description;")
    conn.execute("DROP TABLE shares")
    conn.execute("ALTER TABLE sessions DROP COLUMN role")
    conn.execute("ALTER TABLE folders DROP COLUMN family_hidden")
    conn.execute("ALTER TABLE marks DROP COLUMN tucked")
    conn.execute("DELETE FROM kv WHERE key IN ('library_uuid', 'edit_seq')")
    conn.execute("PRAGMA user_version=4")
    conn.commit()
    conn.close()

    # 现在的库有新角色、新修图、取消了 p1 星标
    auth.set_password(store, "owner-pass-1234")
    auth.save_role(store, {"name": "家人", "password": "family-pass-1234"})
    userdata.set_star(store, [p1], False)
    edits.put(store, fp2, 0, {"keep": True})

    # 校验通过并能合并恢复
    assert userdata.validate_backup(cfg, old_bak.name) == old_bak
    store.close()
    userdata.restore_from_backup(cfg, old_bak)
    store = Store(cfg)
    library.store = store
    userdata.relink(store)

    assert store.conn.execute("PRAGMA u.user_version").fetchone()[0] == USER_VERSION
    assert library.starred() == {"a.jpg"}
    assert [a["title"] for a in userdata.albums(store.conn)] == ["老相册"]
    assert [r["name"] for r in auth.roles(store.conn)] == ["家人"]
    assert edits.is_active(store.conn, fp2)


def test_write_failure_keeps_data_and_clears_pending(library, monkeypatch, caplog):
    """写入中途失败（磁盘满 / 缺文件 / 坏备份 / 替换失败）：返回规范原因代码、原始错只进日志、数据不变、待办删掉。"""
    make_photo(library.root / "a.jpg", seed=1)
    library.index()
    store = library.store
    cfg = store.cfg
    pid = library.id("a.jpg")
    bak = userdata.backup(cfg)
    userdata.set_star(store, [pid], True)

    # 情况 1：写前 backup(cfg) 因磁盘满失败（SQLite OperationalError 与 ENOSPC 都归为 disk_full）
    caplog.set_level(logging.ERROR)
    pending1 = userdata.queue_restore(cfg, bak.name)
    store.close()
    monkeypatch.setattr(userdata, "backup", lambda _cfg: (_ for _ in ()).throw(sqlite3.OperationalError("database or disk is full")))
    res1 = userdata.apply_pending_restore(cfg)
    assert res1["id"] == pending1["id"] and res1["ok"] is False and res1["reason"] == "disk_full"
    assert "error" not in res1
    assert "database or disk is full" in caplog.text
    assert not userdata.has_pending_restore(cfg)
    store = Store(cfg)
    library.store = store
    userdata.relink(store)
    assert library.starred() == {"a.jpg"}  # 原数据未变

    # ENOSPC 也归为 disk_full
    pending_enospc = userdata.queue_restore(cfg, bak.name)
    store.close()
    monkeypatch.setattr(userdata, "backup", lambda _cfg: (_ for _ in ()).throw(OSError(errno.ENOSPC, "No space left on device")))
    res_enospc = userdata.apply_pending_restore(cfg)
    assert res_enospc["id"] == pending_enospc["id"] and res_enospc["ok"] is False and res_enospc["reason"] == "disk_full"
    store = Store(cfg)
    library.store = store

    # 情况 2：其他写入失败归为 failed，原数据不变，待办被删
    monkeypatch.undo()
    pending2 = userdata.queue_restore(cfg, bak.name)
    store.close()
    monkeypatch.setattr(userdata, "_write_user_db_atomic", lambda *a, **kw: (_ for _ in ()).throw(OSError("模拟写入失败")))
    res2 = userdata.apply_pending_restore(cfg)
    assert res2["id"] == pending2["id"] and res2["ok"] is False and res2["reason"] == "failed"
    assert not userdata.has_pending_restore(cfg)
    store = Store(cfg)
    library.store = store
    userdata.relink(store)
    assert library.starred() == {"a.jpg"}

    # 情况 3：待办指向已不存在的备份 -> missing；损坏备份 -> bad_backup
    cfg.restore_pending.write_text(json.dumps({"name": "user-19990101-000000.db", "id": "m1"}), encoding="utf-8")
    res_missing = userdata.apply_pending_restore(cfg)
    assert res_missing["ok"] is False and res_missing["reason"] == "missing" and not userdata.has_pending_restore(cfg)

    bad = cfg.backup_dir / "user-20200101-000000.db"
    bad.write_bytes(b"corrupt")
    cfg.restore_pending.write_text(json.dumps({"name": bad.name, "id": "b1"}), encoding="utf-8")
    res_bad = userdata.apply_pending_restore(cfg)
    assert res_bad["ok"] is False and res_bad["reason"] == "bad_backup" and not userdata.has_pending_restore(cfg)


def test_wal_removed_before_replace_and_failure_keeps_original_openable(library, monkeypatch):
    """替换前先删旧 -wal/-shm；即使替换失败，原库因已刷盘并切回 DELETE 模式，依然完整可打开。"""
    make_photo(library.root / "a.jpg", seed=1)
    library.index()
    store = library.store
    cfg = store.cfg
    pid = library.id("a.jpg")
    bak = userdata.backup(cfg)
    # 备份后加星标（写入 WAL），然后关闭 Store
    userdata.set_star(store, [pid], True)
    store.close()

    # 伪造残留的 -wal/-shm（模拟异常退出后重启恢复），并截获 replace 检查调用时序
    wal = cfg.user_db.with_name(cfg.user_db.name + "-wal")
    shm = cfg.user_db.with_name(cfg.user_db.name + "-shm")
    events: list[str] = []
    real_replace = Path.replace
    real_unlink = Path.unlink

    def spy_unlink(self, *a, **kw):
        if self in (wal, shm):
            events.append(f"unlink:{self.name}")
        return real_unlink(self, *a, **kw)

    def fail_replace(self, target):
        if target == cfg.user_db:
            assert not wal.exists() and not shm.exists()
            events.append("replace:user.db")
            raise OSError("模拟替换失败")
        return real_replace(self, target)

    # 先让 replace 失败：验证 -wal/-shm 已在 replace 前删除，且原库仍可正常打开并保留星标
    wal.write_bytes(b"stale-wal")
    shm.write_bytes(b"stale-shm")
    monkeypatch.setattr(Path, "unlink", spy_unlink)
    monkeypatch.setattr(Path, "replace", fail_replace)
    with pytest.raises(OSError, match="模拟替换失败"):
        userdata.restore_from_backup(cfg, bak)
    assert events.index(f"unlink:{wal.name}") < events.index("replace:user.db")
    assert events.index(f"unlink:{shm.name}") < events.index("replace:user.db")
    assert not (cfg.data_dir / "user.db.restore.tmp").exists()
    monkeypatch.undo()

    # 恢复失败后，原 user.db 依然健康且星标完好
    store = Store(cfg)
    library.store = store
    userdata.relink(store)
    assert library.starred() == {"a.jpg"}


def test_restore_triggers_background_derive_without_user_action(tmp_path):
    """恢复后开门前不跑 derive；重启后后台首轮整理自动跑完 derive，手动时间与地点无需操作就会更新回来。"""
    photos = tmp_path / "photos"
    data = tmp_path / "data"
    make_photo(photos / "a.jpg", seed=77, taken="2024-05-01T10:00:00")
    env = {**os.environ, "PINEJAY_RELIEF_URL": "http://127.0.0.1:1/", "PINEJAY_WORKERS": "0"}
    subprocess.run([sys.executable, "-m", "pinejay", "--data-dir", str(data), "add-folder", str(photos)], check=True, env=env)
    subprocess.run([sys.executable, "-m", "pinejay", "--data-dir", str(data), "scan"], check=True, env=env)

    proc = subprocess.Popen(
        [sys.executable, "-m", "pinejay", "--data-dir", str(data), "serve", "--desktop"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
    )
    try:
        ready = json.loads(proc.stdout.readline())
        url, token = ready["url"], ready["token"]
        with httpx.Client(base_url=url, headers={"Authorization": f"Bearer {token}", "Origin": url}, timeout=10.0) as http:
            pid = http.get("/api/v1/photos").json()["photos"][0]["id"]
            # 改时间和地点（这两项派生字段由 clock.run / geo.refresh 在 derive 里刷新，relink 不会改）
            assert http.patch(f"/api/v1/photos/{pid}", json={"taken_at": "2010-03-04T05:06:07", "place": {"city": "杭州"}}).status_code == 200
            bak = http.post("/api/v1/backups", json={}).json()["name"]
            # 撤销修改
            assert http.patch(f"/api/v1/photos/{pid}", json={"taken_at": None, "place": None}).status_code == 200
            before = http.get(f"/api/v1/photos/{pid}").json()
            assert before["taken"]["source"] != "manual" and before["place"] is None

            # 发起恢复后不点任何扫描，等后台首轮整理自己把 derive 跑完
            resp = http.post("/api/v1/backups/restore", json={"name": bak})
            assert resp.status_code == 202
            _wait_for_restore(http, resp.json()["id"])

            deadline = time.monotonic() + 15.0
            detail = None
            while time.monotonic() < deadline:
                detail = http.get(f"/api/v1/photos/{pid}").json()
                if detail["taken"]["source"] == "manual" and detail["place"] and detail["place"]["city"] == "杭州":
                    break
                time.sleep(0.15)
            assert detail["taken"]["source"] == "manual"
            assert detail["taken"]["at"] == "2010-03-04T05:06:07"
            assert detail["place"] and detail["place"]["city"] == "杭州"
        proc.stdin.close()
        assert proc.wait(timeout=10) == 0
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=5)


def test_post_restore_sync_logs_and_continues_on_errors(library, monkeypatch, caplog):
    """恢复后 relink、people.tidy 或 people.restore_confirmed 抛异常时只记日志，不中断其他步骤，也不挡服务启动。"""
    calls: list[str] = []

    def fail_relink(_store):
        calls.append("relink")
        raise RuntimeError("relink 模拟失败")

    def fail_tidy(_store):
        calls.append("tidy")
        raise RuntimeError("tidy 模拟失败")

    def fail_restore_confirmed(_store):
        calls.append("restore_confirmed")
        raise RuntimeError("restore_confirmed 模拟失败")

    monkeypatch.setattr(userdata, "relink", fail_relink)
    monkeypatch.setattr(people, "tidy", fail_tidy)
    monkeypatch.setattr(people, "restore_confirmed", fail_restore_confirmed)
    caplog.set_level(logging.ERROR)
    cli_main._post_restore_sync(library.store)
    assert calls == ["relink", "tidy", "restore_confirmed"]
    assert "relink 模拟失败" in caplog.text and "tidy 模拟失败" in caplog.text and "restore_confirmed 模拟失败" in caplog.text


def test_indexer_close_timeout_longer_only_when_restore_pending(tmp_path, monkeypatch):
    """有待恢复任务时 indexer.close 等 45 秒；平时正常退出仍保持 5 秒。"""
    cfg = Config(data_dir=tmp_path / "data", workers=0)
    Store(cfg).close()
    bak = userdata.backup(cfg)
    timeouts: list[float] = []
    runs = 0

    class FakeIndexer:
        def __init__(self, store):
            self.store = store
        def start(self):
            pass
        def close(self, timeout=5):
            timeouts.append(timeout)
            return True

    class FakeServer:
        def __init__(self, _config):
            self.started = True
            self.should_exit = False
        async def startup(self, sockets=None):
            pass
        def run(self, sockets=None):
            nonlocal runs
            runs += 1
            for s in sockets or ():
                s.close()
            if runs == 1:
                userdata.queue_restore(cfg, bak.name)

    import uvicorn
    monkeypatch.setattr(uvicorn, "Server", FakeServer)
    monkeypatch.setattr(indexer, "Indexer", FakeIndexer)
    args = SimpleNamespace(host="127.0.0.1", port=0, desktop=False)
    assert cli_main.serve(cfg, args) == 0
    assert timeouts == [45, 5]


def test_restore_older_backup_cleans_dangling_faces_and_regroups(library):
    """备份 → 新建人物并把脸归过去 → 恢复旧备份：人物页/详情/按人物搜索均正常，悬空脸能被重新分组。"""
    for i in range(6):
        make_photo(library.root / f"f{i}.jpg", seed=90 + i, taken=f"2024-07-0{i + 1}T10:00:00")
    library.index()
    store = library.store
    cfg = store.cfg
    settings.update(store, {"people_enabled": True})

    cids = [store.conn.execute("SELECT content_id FROM photos WHERE stem=?", (f"f{i}",)).fetchone()[0] for i in range(6)]
    pids = [library.id(f"f{i}.jpg") for i in range(6)]
    v1 = np.zeros(128, np.float32); v1[0] = 1.0
    v2 = np.zeros(128, np.float32); v2[1] = 1.0

    # 备份前：全部 6 张脸已扫完；0..2 属于小红（person 1），3..5 还没归属
    with store.tx() as c:
        p_red = c.execute("INSERT INTO u.people(name, hidden, created_at) VALUES('小红', 0, ?)", (now(),)).lastrowid
        for idx, cid in enumerate(cids):
            vec = v1 if idx < 3 else v2
            pid_face = p_red if idx < 3 else None
            c.execute("INSERT INTO faces(content_id, x, y, w, h, score, vec, person_id) VALUES(?,0.2,0.2,0.3,0.3,0.99,?,?)",
                      (cid, vec.tobytes(), pid_face))
            c.execute("INSERT INTO face_scans(content_id, model) VALUES(?,?)", (cid, people.MODEL))
        people.remember(c, [p_red])
    bak = userdata.backup(cfg)

    # 备份后：新建人物小明（person 2）并把 3..5 的脸归过去；同时把小红的第 0 张脸移出
    with store.tx() as c:
        p_blue = c.execute("INSERT INTO u.people(name, hidden, created_at) VALUES('小明', 0, ?)", (now(),)).lastrowid
        for cid in cids[3:]:
            c.execute("UPDATE faces SET person_id=? WHERE content_id=?", (p_blue, cid))
        people.remember(c, [p_blue])
    people.remove(store, p_red, [pids[0]])
    assert len(people.listing(store.conn)) == 2

    # 恢复旧备份，执行开门前的 relink + tidy
    store.close()
    userdata.restore_from_backup(cfg, bak)
    store = Store(cfg)
    library.store = store
    cli_main._post_restore_sync(store)

    with client_for(store) as c:
        # 人物页：只有小红（3 张），没有小明，也没有没名字的空人物
        listed = c.get("/api/v1/people").json()["people"]
        assert [(x["id"], x["name"], x["photos"]) for x in listed] == [(p_red, "小红", 3)]
        # 照片详情：小红的第 0 张恢复了归属，3..5 不报错且不指向已不存在的小明
        assert [x["name"] for x in c.get(f"/api/v1/photos/{pids[0]}").json()["people"]] == ["小红"]
        assert c.get(f"/api/v1/photos/{pids[3]}").json()["people"] == []
        # 按人物搜索：搜已不存在的小明（person 2）返回 0 张，搜小红返回 3 张
        assert c.get(f"/api/v1/photos?person_id={p_blue}").json()["photos"] == []
        assert len(c.get(f"/api/v1/photos?person_id={p_red}").json()["photos"]) == 3

    # 即使所有照片都已在 face_scans 里，后台 people.run 仍会把清成 NULL 的 3..5 重新分组
    ctx = indexer.Context(store, threading.Event())
    try:
        assert people.run(ctx, 64) == 1
    finally:
        ctx.close()
    listed_after = people.listing(store.conn)
    assert len(listed_after) == 2
    assert {(x["name"], x["photos"]) for x in listed_after} == {(None, 3), ("小红", 3)}


def test_close_confirmed_faces_never_swap_across_tidy_group_and_restore(library):
    """合照里挨得近的两张脸（相距 < SAME_SPOT）：tidy 不动、清空重分组各回各的、恢复备份各回各的，且不误伤旁边未确认的脸。"""
    make_photo(library.root / "g.jpg", seed=5)
    library.index()
    store = library.store
    cfg = store.cfg
    settings.update(store, {"people_enabled": True})
    cid = store.conn.execute("SELECT content_id FROM photos").fetchone()[0]
    a, b = np.zeros(128, np.float32), np.zeros(128, np.float32)
    a[0] = b[1] = 1
    gap = people.SAME_SPOT * 0.8

    with store.tx() as c:
        pa = c.execute("INSERT INTO u.people(name, hidden, created_at) VALUES('甲', 0, ?)", (now(),)).lastrowid
        pb = c.execute("INSERT INTO u.people(name, hidden, created_at) VALUES('乙', 0, ?)", (now(),)).lastrowid
        for x, v, p in ((0.30, a, pa), (0.30 + gap, b, pb)):
            c.execute("INSERT INTO faces(content_id, x, y, w, h, score, vec, person_id) VALUES(?,?,0.2,0.02,0.03,0.99,?,?)",
                      (cid, x, v.tobytes(), p))
        c.execute("INSERT INTO face_scans(content_id, model) VALUES(?,?)", (cid, people.MODEL))
        people.remember(c, [pa, pb])
    want = [pa, pb]

    # 1. 挨得近的甲、乙，tidy 后不变
    people.tidy(store)
    assert [r[0] for r in store.conn.execute("SELECT person_id FROM faces ORDER BY x")] == want

    # 2. person_id 都清空后跑 group(c, None)，各回各的
    with store.tx() as c:
        c.execute("UPDATE faces SET person_id=NULL")
        people.group(c, None)
    assert [r[0] for r in store.conn.execute("SELECT person_id FROM faces ORDER BY x")] == want

    # 3. 备份 → 改乱人物与归属 → 恢复备份后各回各的
    bak = userdata.backup(cfg)
    with store.tx() as c:
        pc = c.execute("INSERT INTO u.people(name, hidden, created_at) VALUES('丙', 0, ?)", (now(),)).lastrowid
        c.execute("UPDATE faces SET person_id=?", (pc,))
    store.close()
    userdata.restore_from_backup(cfg, bak)
    store = Store(cfg)
    library.store = store
    cli_main._post_restore_sync(store)
    assert [r[0] for r in store.conn.execute("SELECT person_id FROM faces ORDER BY x")] == want

    # 4. 甲确认过、旁边的脸没确认过时，旁边的脸不会被当成甲（restore_confirmed 与 group 两种路径都核对）
    with store.tx() as c:
        c.execute("DELETE FROM u.person_faces WHERE person_id=?", (pb,))
        c.execute("DELETE FROM u.people WHERE id=?", (pb,))
        c.execute("UPDATE faces SET person_id=NULL WHERE x>0.31")
    people.restore_confirmed(store)
    assert [r[0] for r in store.conn.execute("SELECT person_id FROM faces ORDER BY x")] == [pa, None]
    with store.tx() as c:
        people.group(c, None)
    assert [r[0] for r in store.conn.execute("SELECT person_id FROM faces ORDER BY x")] == [pa, None]
    with store.tx() as c:
        c.execute("UPDATE faces SET person_id=NULL")
        people.group(c, None)
    assert [r[0] for r in store.conn.execute("SELECT person_id FROM faces ORDER BY x")] == [pa, None]


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM 行为仅在类 Unix 上测")
def test_sigterm_exits_cleanly_even_with_pending_restore(tmp_path):
    """收到 SIGTERM 要真的退出，哪怕有待办文件也不能自己重启起来；下次打开才会接着恢复。"""
    photos = tmp_path / "photos"
    data = tmp_path / "data"
    make_photo(photos / "a.jpg", seed=1)
    env = {**os.environ, "PINEJAY_RELIEF_URL": "http://127.0.0.1:1/", "PINEJAY_WORKERS": "0"}
    subprocess.run([sys.executable, "-m", "pinejay", "--data-dir", str(data), "add-folder", str(photos)], check=True, env=env)
    subprocess.run([sys.executable, "-m", "pinejay", "--data-dir", str(data), "scan"], check=True, env=env)
    subprocess.run([sys.executable, "-m", "pinejay", "--data-dir", str(data), "backup"], check=True, env=env)

    proc = subprocess.Popen(
        [sys.executable, "-m", "pinejay", "--data-dir", str(data), "serve", "--desktop"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
    )
    try:
        ready = json.loads(proc.stdout.readline())
        url, token = ready["url"], ready["token"]
        # 提前放一个待办文件，验证 SIGTERM 真的退出、不会重进循环
        cfg = Config(data_dir=data)
        bak_name = userdata.backups(cfg)[0].name
        cfg.restore_pending.write_text(json.dumps({"name": bak_name, "id": "sigtest"}), encoding="utf-8")

        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=10) == 0
        # 退出时没有跑新一轮恢复，待办文件留到下次打开
        assert cfg.restore_pending.exists()

        # 下次打开自动接着恢复并清掉待办文件
        proc2 = subprocess.Popen(
            [sys.executable, "-m", "pinejay", "--data-dir", str(data), "serve", "--desktop"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
        )
        try:
            ready2 = json.loads(proc2.stdout.readline())
            with httpx.Client(base_url=ready2["url"], headers={"Authorization": f"Bearer {ready2['token']}"}, timeout=10.0) as http:
                b = http.get("/api/v1/backups").json()
                assert b["last_restore"]["id"] == "sigtest" and b["last_restore"]["ok"] is True
                assert not cfg.restore_pending.exists()
        finally:
            proc2.stdin.close()
            proc2.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
