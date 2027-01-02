"""硬盘写满提示、桌面版日志文件与低空间暂停后台整理。"""
import errno
import json
import logging
import os
import sqlite3
import subprocess
import sys
import urllib.request
from pathlib import Path

from pinejay import __main__ as cli
from pinejay import app as web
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
