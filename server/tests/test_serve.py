"""真的启动进程，检查两种模式。"""
import json
import os
import signal
import socket
import subprocess
import sys
import time

import httpx
import pytest

from .conftest import make_photo


@pytest.fixture
def spawn(tmp_path):
    running = []

    def start(*args, env=None, **kw):
        p = subprocess.Popen([sys.executable, "-m", "pinejay", "--data-dir", str(tmp_path / "data"), *args], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env={**os.environ, "PINEJAY_WORKERS": "1", **(env or {})}, **kw)
        running.append(p)
        return p

    yield start
    for p in running:
        if p.poll() is None:
            p.kill()
        p.communicate()


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def children(pid):
    return subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True).stdout.split()


def wait_for(check, seconds=20):
    end = time.time() + seconds
    while time.time() < end:
        if result := check():
            return result
        time.sleep(0.05)
    raise AssertionError("等待超时")


def test_desktop_mode_end_to_end(spawn, tmp_path):
    for i in range(3):
        make_photo(tmp_path / f"photos/{i}.jpg", seed=i)
    p = spawn("serve", "--desktop")
    ready = json.loads(p.stdout.readline())
    assert ready["event"] == "ready" and ready["url"].startswith("http://127.0.0.1:") and len(ready["token"]) >= 40
    with httpx.Client(base_url=ready["url"], follow_redirects=True) as c:
        assert c.get("/api/v1/library").status_code == 401
        assert "Pinejay" in c.get("/open", params={"token": ready["token"]}).text
        headers = {"Origin": ready["url"]}
        assert c.post("/api/v1/folders", json={"path": str(tmp_path / "photos")}, headers=headers).status_code == 201
        wait_for(lambda: c.get("/api/v1/scan").json()["progress"]["preview"]["done"] == 3)
        assert all(c.get(x["thumb_url"]).status_code == 200 for x in c.get("/api/v1/photos").json()["photos"])
    second = spawn("serve", "--desktop")  # 同一数据目录不许开两个
    assert second.wait(20) != 0 and "已经有一个" in second.stderr.read()
    kids = children(p.pid)
    p.stdin.close()  # 外壳退出
    p.stdin = None
    assert p.wait(10) == 0
    for kid in kids:
        wait_for(lambda: subprocess.run(["ps", "-p", kid], capture_output=True).returncode != 0, 5)
    assert ready["token"] not in p.stderr.read()


def test_network_mode_requires_password_then_works(spawn, tmp_path):
    port = str(free_port())
    refused = spawn("serve", "--host", "0.0.0.0", "--port", port)
    assert refused.wait(20) != 0 and "必须先设置密码" in refused.stderr.read()
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", int(port)), 0.5)
    make_photo(tmp_path / "nas/a.jpg")
    p = spawn("serve", "--host", "0.0.0.0", "--port", port, env={"PINEJAY_PASSWORD": "long enough", "PINEJAY_FOLDERS": str(tmp_path / "nas")})
    assert "已启动" in p.stdout.readline()
    base = f"http://127.0.0.1:{port}"
    with httpx.Client(base_url=base) as c:
        assert c.get("/api/v1/photos").status_code == 401
        assert c.get("/open?token=x").status_code == 403
        assert c.post("/api/v1/session", json={"password": "long enough"}, headers={"Origin": base}).status_code == 200
        wait_for(lambda: c.get("/api/v1/photos").json()["total"] == 1)
        assert c.get("/api/v1/library", headers={"Host": "evil.example.com"}).status_code == 421
    p.send_signal(signal.SIGTERM)
    assert p.wait(10) == 0


def test_server_killed_hard_leaves_no_decoder_processes(spawn, tmp_path):
    for i in range(400):
        make_photo(tmp_path / f"photos/{i}.jpg", seed=i, size=(900, 600))
    p = spawn("serve", "--desktop", env={"PINEJAY_FOLDERS": str(tmp_path / "photos"), "PINEJAY_WORKERS": "2"})
    json.loads(p.stdout.readline())
    kids = wait_for(lambda: len(children(p.pid)) >= 3 and children(p.pid))
    p.kill()
    for kid in kids:
        wait_for(lambda: subprocess.run(["ps", "-p", kid], capture_output=True).returncode != 0, 10)


def test_set_password_from_stdin(spawn):
    p = spawn("set-password")
    out, _ = p.communicate("short\n")
    assert p.returncode != 0
    p = spawn("set-password")
    p.communicate("long enough\n")
    assert p.returncode == 0
