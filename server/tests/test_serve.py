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

from pinejay import __main__ as command

from .conftest import make_photo, make_program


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
    """它启动的进程；Windows 上连同下级一起算，因为虚拟环境里的 python.exe 只是个启动器。"""
    if sys.platform != "win32":
        return subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True).stdout.split()
    listed = subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | % { \"$($_.ProcessId) $($_.ParentProcessId)\" }"],
                            capture_output=True, text=True).stdout.split()
    parents, found = dict(zip(listed[::2], listed[1::2])), [str(pid)]
    for one in found:
        found += [child for child, parent in parents.items() if parent == one and child not in found]
    return found[1:]


def gone(pid) -> bool:
    if sys.platform != "win32":
        return subprocess.run(["ps", "-p", pid], capture_output=True).returncode != 0
    return pid not in subprocess.run(["tasklist", "/fi", f"pid eq {pid}", "/nh"], capture_output=True).stdout.decode(errors="replace").split()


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
        assert "RawLab Photos" in c.get("/open", params={"token": ready["token"]}).text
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
        wait_for(lambda: gone(kid), 5)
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
    if sys.platform == "win32":  # 那里没有“请退出”的信号，这种方式只用于 NAS
        return
    p.send_signal(signal.SIGTERM)
    assert p.wait(10) == 0


def test_server_killed_hard_leaves_no_decoder_processes(spawn, tmp_path):
    for i in range(400):
        make_photo(tmp_path / f"photos/{i}.jpg", seed=i, size=(900, 600))
    p = spawn("serve", "--desktop", env={"PINEJAY_FOLDERS": str(tmp_path / "photos"), "PINEJAY_WORKERS": "2"})
    json.loads(p.stdout.readline())
    kids = wait_for(lambda: len(found := children(p.pid)) >= 3 and found)
    p.kill()
    for kid in kids:
        wait_for(lambda: gone(kid), 10)


def test_server_killed_hard_leaves_no_exiftool_processes(spawn, tmp_path):
    make_photo(tmp_path / "photos/a.jpg", seed=1)
    started = tmp_path / "started"
    fake = make_program(tmp_path / "exiftool", f"""
import json, os, sys, time
from pathlib import Path

stay = "-stay_open" in sys.argv
marker = Path({str(started)!r})


def reply(paths, ready=False):
    tmp = marker.with_suffix(".tmp")
    tmp.write_text(str(os.getpid()), encoding="utf-8")
    tmp.replace(marker)
    time.sleep(2.5)
    try:
        print(json.dumps([{{"SourceFile": p, "Model": "FakeCam"}} for p in paths]), flush=True)
        if ready:
            print("{{ready}}", flush=True)
    except OSError:
        pass


if stay:
    paths, skip = [], False
    while True:
        line = sys.stdin.readline()
        if not line:
            # 真的 exiftool 带 -stay_open 时，输入断开并不退出，而是持续空转等待命令
            end = time.monotonic() + 30
            while time.monotonic() < end:
                time.sleep(0.05)
            break
        line = line.rstrip("\\r\\n")
        if skip:
            skip = False
        elif line == "-charset":
            skip = True
        elif line == "-execute":
            reply(paths, ready=True)
            paths = []
        elif line == "False":
            break
        elif line and not line.startswith("-"):
            paths.append(line)
else:
    paths, skip = [], False
    for raw in sys.stdin:
        line = raw.rstrip("\\r\\n")
        if skip:
            skip = False
        elif line == "-charset":
            skip = True
        elif line and not line.startswith("-"):
            paths.append(line)
    if paths:
        reply(paths)
""")
    p = spawn("serve", "--desktop", env={
        "PINEJAY_FOLDERS": str(tmp_path / "photos"),
        "PINEJAY_WORKERS": "0",
        "PINEJAY_EXIFTOOL": fake,
    })
    json.loads(p.stdout.readline())
    pid = wait_for(lambda: started.is_file() and started.read_text(encoding="utf-8").strip())
    kids = children(p.pid)
    assert pid in kids
    p.kill()
    p.wait(5)
    try:
        for kid in kids:
            wait_for(lambda k=kid: gone(k), 8)
    finally:
        for kid in kids:
            if not gone(kid):
                try:
                    os.kill(int(kid), signal.SIGKILL if sys.platform != "win32" else signal.SIGTERM)
                except OSError:
                    pass


def test_set_password_from_stdin(spawn):
    p = spawn("set-password")
    out, _ = p.communicate("short\n")
    assert p.returncode != 0
    p = spawn("set-password")
    p.communicate("long enough\n")
    assert p.returncode == 0


def test_random_port_is_one_browsers_accept(monkeypatch):
    class Even:
        def __contains__(self, port):
            return port % 2 == 0
    monkeypatch.setattr(command, "BLOCKED_PORTS", Even())
    socks = [command._listen("127.0.0.1", 0) for _ in range(12)]
    assert all(s.getsockname()[1] % 2 for s in socks)
    with pytest.raises(SystemExit, match="无法监听"):
        command._listen("127.0.0.1", socks[0].getsockname()[1]) if sys.platform == "win32" else command._listen("203.0.113.1", 0)
    for s in socks:
        s.close()
