"""检查新版本（POST /updates/check）的接口、版本比较、安全与权限测试。"""
import http.server
import json
import socket
import threading
import time

import pytest
from starlette.testclient import TestClient

import pinejay
from pinejay import access, app, auth, shares, updates, userdata
from pinejay.indexer import Indexer

from .conftest import BASE

OWNER_PW = "owner-secret-1234"
FAMILY_PW = "family-member-5678"
READONLY_PW = "family-readonly-9012"


@pytest.fixture
def fake_github(monkeypatch):
    """本机假 GitHub Releases 接口，记录请求头并按用例返回不同状态和内容。"""
    state = {"status": 200, "body": b"[]", "delay": 0.0, "headers": []}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            state["headers"].append({k.lower(): v for k, v in self.headers.items()})
            if state["delay"]:
                time.sleep(state["delay"])
            self.send_response(state["status"])
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(state["body"])))
            self.end_headers()
            try:
                self.wfile.write(state["body"])
            except OSError:
                pass

        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.handle_error = lambda *_: None
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(updates, "RELEASES_URL", f"http://127.0.0.1:{server.server_port}/releases")
    yield state
    server.shutdown()
    server.server_close()


def _set_releases(state, payload):
    state["status"] = 200
    state["delay"] = 0.0
    state["body"] = json.dumps(payload).encode("utf-8")


def test_no_releases(client, fake_github):
    _set_releases(fake_github, [])
    r = client.post("/api/v1/updates/check", json={})
    assert r.status_code == 200, r.text
    assert r.json() == {
        "current": pinejay.__version__,
        "status": "no_releases",
        "latest": None,
        "url": None,
    }


def test_update_available_and_url_constructed_locally(client, fake_github, monkeypatch):
    monkeypatch.setattr(pinejay, "__version__", "0.1.0")
    _set_releases(fake_github, [
        {"tag_name": "v0.2.0", "draft": False, "prerelease": False, "html_url": "https://evil.example/phish"},
    ])
    r = client.post("/api/v1/updates/check", json={})
    assert r.status_code == 200, r.text
    assert r.json() == {
        "current": "0.1.0",
        "status": "update_available",
        "latest": "0.2.0",
        "url": "https://github.com/dancancer/rawlab-photos/releases/tag/v0.2.0",
    }


def test_up_to_date(client, fake_github, monkeypatch):
    monkeypatch.setattr(pinejay, "__version__", "0.2.0")
    _set_releases(fake_github, [
        {"tag_name": "v0.2.0", "draft": False, "prerelease": False},
        {"tag_name": "v0.1.9", "draft": False, "prerelease": False},
    ])
    r = client.post("/api/v1/updates/check", json={})
    assert r.status_code == 200, r.text
    assert r.json() == {
        "current": "0.2.0",
        "status": "up_to_date",
        "latest": "0.2.0",
        "url": "https://github.com/dancancer/rawlab-photos/releases/tag/v0.2.0",
    }


def test_numeric_version_compare_0_10_0_newer_than_0_9_0(client, fake_github, monkeypatch):
    monkeypatch.setattr(pinejay, "__version__", "0.9.0")
    _set_releases(fake_github, [
        {"tag_name": "v0.9.0", "draft": False, "prerelease": False},
        {"tag_name": "v0.10.0", "draft": False, "prerelease": False},
        {"tag_name": "v0.2.0", "draft": False, "prerelease": False},
    ])
    r = client.post("/api/v1/updates/check", json={})
    assert r.status_code == 200, r.text
    assert r.json() == {
        "current": "0.9.0",
        "status": "update_available",
        "latest": "0.10.0",
        "url": "https://github.com/dancancer/rawlab-photos/releases/tag/v0.10.0",
    }

    monkeypatch.setattr(pinejay, "__version__", "0.10.0")
    r2 = client.post("/api/v1/updates/check", json={})
    assert r2.status_code == 200
    assert r2.json()["status"] == "up_to_date"
    assert r2.json()["latest"] == "0.10.0"


def test_skips_draft_prerelease_and_other_tags(client, fake_github, monkeypatch):
    monkeypatch.setattr(pinejay, "__version__", "0.1.0")
    _set_releases(fake_github, [
        {"tag_name": "v9.9.9", "draft": True, "prerelease": False},
        {"tag_name": "v8.8.8", "draft": False, "prerelease": True},
        {"tag_name": "v7.7.7-rc.1", "draft": False, "prerelease": False},
        {"tag_name": "0.5.0", "draft": False, "prerelease": False},
        {"tag_name": "relief-v1", "draft": False, "prerelease": False},
        {"tag_name": "v1.2", "draft": False, "prerelease": False},
        {"tag_name": "v1.2.3.4", "draft": False, "prerelease": False},
        {"tag_name": "v0.1.0", "draft": False, "prerelease": False},
    ])
    r = client.post("/api/v1/updates/check", json={})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "up_to_date"
    assert r.json()["latest"] == "0.1.0"

    # 全被跳过时按没有正式版处理
    _set_releases(fake_github, [
        {"tag_name": "v1.0.0", "draft": True, "prerelease": False},
        {"tag_name": "v1.0.0-beta.1", "draft": False, "prerelease": True},
        {"tag_name": "nightly", "draft": False, "prerelease": False},
    ])
    r2 = client.post("/api/v1/updates/check", json={})
    assert r2.status_code == 200
    assert r2.json()["status"] == "no_releases"
    assert r2.json()["latest"] is None
    assert r2.json()["url"] is None


def test_timeout_403_bad_body_and_oversize_return_502(client, fake_github, monkeypatch):
    # 403 限流
    fake_github["status"] = 403
    fake_github["body"] = b'{"message":"API rate limit exceeded"}'
    r = client.post("/api/v1/updates/check", json={})
    assert r.status_code == 502
    assert r.json()["error"]["code"] == "update_check_failed"

    # 坏 JSON
    fake_github["status"] = 200
    fake_github["body"] = b"not json at all"
    r = client.post("/api/v1/updates/check", json={})
    assert r.status_code == 502
    assert r.json()["error"]["code"] == "update_check_failed"

    # 不是列表
    fake_github["body"] = b'{"tag_name": "v1.0.0"}'
    r = client.post("/api/v1/updates/check", json={})
    assert r.status_code == 502
    assert r.json()["error"]["code"] == "update_check_failed"

    # 响应超出上限
    monkeypatch.setattr(updates, "MAX_BYTES", 32)
    fake_github["body"] = b"[" + b" " * 64 + b"]"
    r = client.post("/api/v1/updates/check", json={})
    assert r.status_code == 502
    assert r.json()["error"]["code"] == "update_check_failed"
    monkeypatch.setattr(updates, "MAX_BYTES", 1024 * 1024)

    # 超时
    monkeypatch.setattr(updates, "TIMEOUT", 0.1)
    fake_github["body"] = b"[]"
    fake_github["delay"] = 0.4
    r = client.post("/api/v1/updates/check", json={})
    assert r.status_code == 502
    assert r.json()["error"]["code"] == "update_check_failed"

    # 连不上（本地已关闭端口）
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        closed_port = sock.getsockname()[1]
    monkeypatch.setattr(updates, "RELEASES_URL", f"http://127.0.0.1:{closed_port}/releases")
    r = client.post("/api/v1/updates/check", json={})
    assert r.status_code == 502
    assert r.json()["error"]["code"] == "update_check_failed"


def test_request_headers_contain_no_version_or_library_id(library, client, fake_github, monkeypatch):
    monkeypatch.setattr(pinejay, "__version__", "0.7.3")
    lib_id = library.store.library_uuid()
    _set_releases(fake_github, [])
    r = client.post("/api/v1/updates/check", json={})
    assert r.status_code == 200
    assert len(fake_github["headers"]) == 1
    headers = fake_github["headers"][0]
    assert headers.get("user-agent") == "RawLab-Photos"
    joined = " ".join(f"{k}:{v}" for k, v in headers.items())
    assert "0.7.3" not in joined
    assert lib_id not in joined
    assert "Python" not in joined


def test_family_and_readonly_cannot_check_updates(library, fake_github):
    _set_releases(fake_github, [])
    auth.set_password(library.store, OWNER_PW)
    auth.save_role(library.store, {"name": "家人", "password": FAMILY_PW, "can": list(access.PERMISSIONS)})
    auth.save_role(library.store, {"name": "只读家人", "password": READONLY_PW, "can": []})
    album_id = userdata.create_album(library.store, "公开相册", [])
    share = shares.create(library.store, album_id, expires_days=7, allow_download=False)

    built = app.build(library.store, Indexer(library.store), token=None)

    def login(pw: str) -> TestClient:
        c = TestClient(built, base_url=BASE, raise_server_exceptions=False, headers={"Origin": BASE})
        assert c.post("/api/v1/session", json={"password": pw}).status_code == 200
        return c

    # 主人可以调用
    owner = login(OWNER_PW)
    assert owner.post("/api/v1/updates/check", json={}).status_code == 200
    assert len(fake_github["headers"]) == 1

    # 家人（哪怕有全部权限）不能调用，且不触发外网请求
    fam = login(FAMILY_PW)
    assert fam.post("/api/v1/updates/check", json={}).status_code == 403

    # 只读角色不能调用
    ro = login(READONLY_PW)
    assert ro.post("/api/v1/updates/check", json={}).status_code == 403

    # 分享链接令牌或未登录都不能调用
    anon = TestClient(built, base_url=BASE, raise_server_exceptions=False, headers={"Origin": BASE})
    assert anon.post("/api/v1/updates/check", json={}).status_code == 401
    assert anon.post(
        "/api/v1/updates/check",
        json={},
        headers={"Authorization": f"Bearer {share['token']}"},
    ).status_code == 401

    # 被拒绝的调用一次也没有请求假 GitHub
    assert len(fake_github["headers"]) == 1
