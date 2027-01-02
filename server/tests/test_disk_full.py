"""硬盘写满提示、桌面版日志文件与低空间暂停后台整理。"""
import errno
import json
import logging
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from pinejay import __main__ as cli
from pinejay import app as web
from pinejay import indexer as idx_mod
from pinejay import settings
from pinejay.indexer import Indexer
from starlette.testclient import TestClient

from .conftest import BASE, client_for, make_photo, with_config


def test_mark_sqlite_full_returns_507_and_other_db_errors_stay_500(library, monkeypatch):
    make_photo(library.root / "p0.jpg", seed=1)
    library.index()
    pid = library.id("p0.jpg")

    orig_conn = type(library.store).conn.fget

    def capped_conn(self):
        c = orig_conn(self)
        # 限制 user.db 不能再分配新页；写入超过单页大小的标记说明会触发真实的 SQLITE_FULL
        c.execute("PRAGMA u.max_page_count = 1")
        return c

    monkeypatch.setattr(type(library.store), "conn", property(capped_conn))
    with client_for(library.store) as client:
        r = client.patch(f"/api/v1/photos/{pid}", json={"starred": True, "description": "x" * 4500})
    assert r.status_code == 507
    body = r.json()["error"]
    assert body["code"] == "disk_full"
    assert "硬盘满了" in body["message"]

    # 恢复后，其他数据库错误仍应返回 500 internal_error（区分 NAS 版和桌面版文案）
    monkeypatch.setattr(type(library.store), "conn", property(orig_conn))
    from pinejay import userdata

    def broken_star(*_a, **_kw):
        raise sqlite3.OperationalError("no such table: broken")

    monkeypatch.setattr(userdata, "set_star", broken_star)
    with client_for(library.store) as client:
        r_nas = client.post("/api/v1/photos/star", json={"photo_ids": [pid], "starred": True})
    assert r_nas.status_code == 500
    assert r_nas.json()["error"]["code"] == "internal_error"
    assert r_nas.json()["error"]["message"] == "服务端出错了，详情见日志"

    with_config(library.store, desktop=True)
    with client_for(library.store) as client:
        r_desk = client.post("/api/v1/photos/star", json={"photo_ids": [pid], "starred": True})
    assert r_desk.status_code == 500
    assert r_desk.json()["error"]["code"] == "internal_error"
    assert "设置 -> 关于" in r_desk.json()["error"]["message"]


def test_wrapped_enospc_cause_returns_507(library, monkeypatch):
    make_photo(library.root / "a.jpg", seed=1)
    library.index()
    pid = library.id("a.jpg")
    from pinejay import userdata

    def wrapped_enospc(*_a, **_kw):
        try:
            raise OSError(errno.ENOSPC, "No space left on device")
        except OSError as exc:
            raise RuntimeError("write failed") from exc

    monkeypatch.setattr(userdata, "set_star", wrapped_enospc)
    with client_for(library.store) as client:
        r = client.post("/api/v1/photos/star", json={"photo_ids": [pid], "starred": True})
    assert r.status_code == 507
    assert r.json()["error"]["code"] == "disk_full"


def test_desktop_log_file_created_without_token_and_normal_mode_skips_file(tmp_path):
    # 桌面模式：ready 行带 logs，生成 logs/server.log，里面没有登录令牌
    desk_dir = tmp_path / "desk"
    proc = subprocess.Popen(
        [sys.executable, "-m", "pinejay", "--data-dir", str(desk_dir), "serve", "--desktop"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        ready = json.loads(proc.stdout.readline())
        assert ready["event"] == "ready"
        log_dir = Path(ready["logs"])
        assert log_dir == (desk_dir / "logs").resolve()
        # 走一遍 /open?token=... 和带 Bearer 的接口，确认令牌不落进日志
        req = urllib.request.Request(f"{ready['url']}/api/v1/library", headers={"Authorization": f"Bearer {ready['token']}"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 200
        with urllib.request.urlopen(f"{ready['url']}/open?token={ready['token']}", timeout=5) as resp:
            assert resp.status == 200
    finally:
        proc.stdin.close()
        proc.wait(timeout=15)
        proc.stdout.close()
        proc.stderr.close()

    log_file = desk_dir / "logs" / "server.log"
    assert log_file.is_file()
    text = log_file.read_text(encoding="utf-8")
    assert text.strip()
    assert ready["token"] not in text

    # 普通模式：不创建 logs 目录和日志文件
    normal_dir = tmp_path / "normal"
    proc2 = subprocess.Popen(
        [sys.executable, "-m", "pinejay", "--data-dir", str(normal_dir), "serve", "--host", "127.0.0.1", "--port", "0"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        line = proc2.stdout.readline()
        assert "RawLab Photos 已启动" in line
    finally:
        proc2.terminate()
        proc2.wait(timeout=15)
        proc2.stdout.close()
        proc2.stderr.close()
    assert not (normal_dir / "logs").exists()


def test_desktop_log_handler_redacts_secret_and_ignores_disk_full(tmp_path):
    log_path = tmp_path / "logs" / "server.log"
    log_path.parent.mkdir()
    handler = cli._DesktopLogHandler(log_path)
    handler.setFormatter(logging.Formatter(cli.LOG_FORMAT))
    handler.secret = "super-secret-token-xyz"
    try:
        rec = logging.LogRecord("pinejay.test", logging.INFO, __file__, 1, "url=/open?token=super-secret-token-xyz", (), None)
        handler.emit(rec)
        handler.flush()
        content = log_path.read_text(encoding="utf-8")
        assert "super-secret-token-xyz" not in content
        assert "<redacted>" in content

        # 模拟硬盘满导致写入抛 ENOSPC：不能向外抛异常
        class FullStream:
            def write(self, _s):
                raise OSError(errno.ENOSPC, "No space left on device")

            def flush(self):
                raise OSError(errno.ENOSPC, "No space left on device")

        handler.stream.close()
        handler.stream = FullStream()
        handler.emit(rec)
    finally:
        handler.stream = None
        handler.close()


def test_disk_low_pauses_indexer_allows_user_writes_and_auto_resumes(library, monkeypatch):
    make_photo(library.root / "old.jpg", seed=1)
    library.index()
    old_id = library.id("old.jpg")

    # 切到剩余 500 MB（不到 1 GB），再放进一张新照片
    free_bytes = [500 * 2 ** 20]
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: shutil._ntuple_diskusage(10 * 2 ** 30, 9 * 2 ** 30, free_bytes[0]))
    monkeypatch.setattr(idx_mod, "DISK_CHECK_EVERY", 0.05)
    make_photo(library.root / "new.jpg", seed=2)

    indexer = Indexer(library.store)
    built = web.build(library.store, indexer, "t" * 43)
    indexer.start()
    try:
        with TestClient(built, base_url=BASE, raise_server_exceptions=False) as client:
            client.headers["Authorization"] = f"Bearer {'t' * 43}"
            time.sleep(0.25)
            st = client.get("/api/v1/scan").json()
            assert st["disk_low"] is True
            assert st["running"] is False
            # 后台没有扫描新照片
            assert library.store.conn.execute("SELECT COUNT(*) FROM files WHERE rel_path='new.jpg'").fetchone()[0] == 0

            # 已有照片照常浏览、加星标、建相册
            assert len(client.get("/api/v1/photos").json()["photos"]) == 1
            assert client.post("/api/v1/photos/star", json={"photo_ids": [old_id], "starred": True}).status_code == 200
            assert client.post("/api/v1/albums", json={"title": "低空间相册", "photo_ids": [old_id]}).status_code == 201

            # 恢复空间后，不用用户手动触发，后台应自动接着把新照片整理完
            free_bytes[0] = 10 * 2 ** 30
            deadline = time.monotonic() + 5.0
            ready = False
            while time.monotonic() < deadline:
                row = library.store.conn.execute(
                    """SELECT c.preview_edge FROM files f
                       JOIN photos p ON p.id=f.photo_id
                       LEFT JOIN contents c ON c.id=p.content_id
                       WHERE f.rel_path='new.jpg'""").fetchone()
                if row and row[0] is not None:
                    ready = True
                    break
                time.sleep(0.05)
            assert ready, "空间恢复后后台应自动扫描并生成预览"
            assert client.get("/api/v1/scan").json()["disk_low"] is False
    finally:
        indexer.close()


def test_relief_error_message_for_nas_and_desktop(library, monkeypatch):
    settings.update(library.store, {"map_relief": "on"})
    monkeypatch.setattr(idx_mod, "RELIEF_EVERY", 0.05)
    monkeypatch.setattr(idx_mod.relief, "fetch", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("boom")))

    for is_desktop, expected in ((False, "下载地形时出错了，详情见日志"), (True, "设置 -> 关于")):
        with_config(library.store, desktop=is_desktop)
        indexer = Indexer(library.store)
        indexer.relief.thread.start()
        try:
            deadline = time.monotonic() + 3.0
            problem = None
            while time.monotonic() < deadline:
                problem = indexer.status()["relief"]["problem"]
                if problem:
                    break
                time.sleep(0.02)
            assert problem is not None
            if is_desktop:
                assert expected in problem
            else:
                assert problem == expected
        finally:
            indexer.close()


def test_disk_low_keeps_daily_backup_and_avoids_log_spam_when_truly_full(library, monkeypatch, caplog):
    from pinejay import userdata

    free_bytes = [500 * 2 ** 20]
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: shutil._ntuple_diskusage(10 * 2 ** 30, 9 * 2 ** 30, free_bytes[0]))
    monkeypatch.setattr(idx_mod, "DISK_CHECK_EVERY", 0.05)

    # 剩几百 MB 时后台整理停住，但每日备份照常完成
    make_photo(library.root / "pending.jpg", seed=9)
    indexer = Indexer(library.store)
    indexer.start()
    try:
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not userdata.backups(library.store.cfg):
            time.sleep(0.02)
        assert len(userdata.backups(library.store.cfg)) == 1
        assert library.store.conn.execute("SELECT COUNT(*) FROM files WHERE rel_path='pending.jpg'").fetchone()[0] == 0
    finally:
        assert indexer.close(timeout=2)

    # 真写满导致备份失败时，每轮复查不重复刷错，且只记一行告警不打堆栈；空间恢复后再自动补上
    for p in userdata.backups(library.store.cfg):
        p.unlink()
    real_backup = userdata.backup_if_due
    attempts = [0]
    fail = [True]

    def flaky_backup(cfg):
        attempts[0] += 1
        if fail[0]:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_backup(cfg)

    monkeypatch.setattr(userdata, "backup_if_due", flaky_backup)
    caplog.set_level(logging.WARNING, logger="pinejay.indexer")
    indexer2 = Indexer(library.store)
    indexer2.start()
    try:
        time.sleep(0.3)
        assert attempts[0] == 1
        warns = [r for r in caplog.records if "自动备份用户数据失败" in r.getMessage()]
        assert len(warns) == 1
        assert warns[0].exc_info is None

        fail[0] = False
        free_bytes[0] = 10 * 2 ** 30
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not userdata.backups(library.store.cfg):
            time.sleep(0.02)
        assert len(userdata.backups(library.store.cfg)) == 1
    finally:
        assert indexer2.close(timeout=2)
