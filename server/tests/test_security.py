import json
import time

import pytest

from pinejay import __main__ as cli
from pinejay import auth, settings
from pinejay.errors import ApiError

from .conftest import client_for

PASSWORD = "correct horse"


@pytest.fixture
def locked(library):
    """设了密码的服务。"""
    auth.set_password(library.store, PASSWORD)
    with client_for(library.store, token=None, allowed_hosts=["photos.example.org"]) as c:
        yield c


def code(response):
    return response.status_code, response.json()["error"]["code"]


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.0.2.7", "", "myhost"])
def test_refuses_to_listen_beyond_this_machine_without_password(library, host):
    with pytest.raises(SystemExit):
        cli.access_mode(library.store, host, desktop=False)
    auth.set_password(library.store, PASSWORD)
    assert cli.access_mode(library.store, host, desktop=False) == "password"
    with pytest.raises(SystemExit):
        cli.access_mode(library.store, host, desktop=True)


def test_loopback_without_password_uses_a_token(library):
    for host in ("127.0.0.1", "localhost", "::1"):
        assert cli.access_mode(library.store, host, desktop=False) == "token"


def test_everything_except_the_shell_needs_login(library):
    from starlette.routing import Mount, Route

    with client_for(library.store) as c:
        del c.headers["Authorization"]
        app = c.app.app
        paths = [("/api/v1" + r.path, m) for mount in app.routes if isinstance(mount, Mount) and mount.path == "/api/v1"
                 for r in mount.routes if isinstance(r, Route) for m in r.methods]
        assert len(paths) > 30
        for path, method in [*paths, ("/mcp", "POST"), ("/mcp", "GET"), ("/api/v1/nothing", "GET"), ("/api/v2/x", "GET")]:
            if (method, path) in {("GET", "/api/v1/health"), ("GET", "/api/v1/session"), ("POST", "/api/v1/session")}:
                continue
            r = c.request(method, path.replace("{id:int}", "1").replace("{token:str}", "missing"), headers={"Origin": "http://127.0.0.1:8686"})
            if method in ("GET", "HEAD") and path.startswith("/api/v1/shared/"):
                assert r.status_code == 404, (method, path)
            else:
                assert r.status_code == 401, (method, path)
        assert c.get("/").status_code == 200
        assert c.get("/api/v1/health").json() == {"status": "ok"}
        assert c.get("/api/v1/session").json() == {"authenticated": False, "mode": "token", "role": None, "can": []}


def test_token_link_sets_cookie_and_leaves_no_token_in_address(library):
    with client_for(library.store) as c:
        del c.headers["Authorization"]
        assert c.get("/open?token=wrong", follow_redirects=False).status_code == 403
        r = c.get("/open?token=" + "t" * 43, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/"
        cookie = r.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=strict" in cookie
        assert c.get("/api/v1/library").status_code == 200


def test_password_login_logout(locked):
    assert code(locked.get("/api/v1/library")) == (401, "not_authenticated")
    assert code(locked.post("/api/v1/session", json={"password": "wrong"})) == (401, "wrong_password")
    r = locked.post("/api/v1/session", json={"password": PASSWORD}, headers={"Origin": "http://127.0.0.1:8686"})
    assert r.status_code == 200 and "token" not in r.json()
    assert "httponly" in r.headers["set-cookie"].lower() and "secure" not in r.headers["set-cookie"].lower()
    assert locked.get("/api/v1/library").status_code == 200
    old = dict(locked.cookies)
    assert locked.delete("/api/v1/session", headers={"Origin": "http://127.0.0.1:8686"}).status_code == 204
    locked.cookies.update(old)
    assert locked.get("/api/v1/library").status_code == 401  # 退出后旧 Cookie 也不能用


def test_password_is_stored_salted_and_sessions_as_digest(library, locked):
    first = auth.stored_password(library.store.conn)
    auth.set_password(library.store, PASSWORD)
    assert auth.stored_password(library.store.conn) != first and PASSWORD not in first
    token = locked.post("/api/v1/session", json={"password": PASSWORD, "device": "手机"}).json()["token"]
    dump = json.dumps([tuple(r) for r in library.store.conn.execute("SELECT * FROM u.sessions")])
    assert token not in dump
    with pytest.raises(ApiError):
        auth.set_password(library.store, "short")


def test_failed_logins_are_rate_limited(library):
    a = auth.Auth(library.store, None)
    auth.set_password(library.store, PASSWORD)
    for _ in range(5):
        with pytest.raises(ApiError) as e:
            a.verify("wrong", "192.0.2.1")
        assert e.value.code == "wrong_password"
    with pytest.raises(ApiError) as e:
        a.verify(PASSWORD, "192.0.2.1")  # 锁定期间密码对了也不放行
    assert (e.value.status, e.value.code) == (429, "too_many_attempts") and int(e.value.headers["Retry-After"]) > 0
    a.verify(PASSWORD, "192.0.2.2")
    for i in range(5):
        with pytest.raises(ApiError):
            a.verify("wrong", f"2001:db8::{i}")
    with pytest.raises(ApiError) as e:
        a.verify(PASSWORD, "2001:db8::ffff")
    assert e.value.status == 429


@pytest.mark.timing
def test_rate_limited_login_skips_password_hash(library):
    a = auth.Auth(library.store, None)
    auth.set_password(library.store, PASSWORD)
    for _ in range(5):
        with pytest.raises(ApiError):
            a.verify("wrong", "192.0.2.1")
    started = time.perf_counter()
    with pytest.raises(ApiError) as e:
        a.verify(PASSWORD, "192.0.2.1")
    assert (e.value.status, e.value.code) == (429, "too_many_attempts")
    assert time.perf_counter() - started < 0.02  # 锁定时不再花力气算哈希


def test_changing_password_logs_everyone_out(locked):
    device = locked.post("/api/v1/session", json={"password": PASSWORD, "device": "手机"}).json()["token"]
    as_device = {"Authorization": f"Bearer {device}"}
    assert locked.get("/api/v1/library", headers=as_device).status_code == 200
    r = locked.put("/api/v1/password", json={"current": PASSWORD, "new": "another password"}, headers=as_device)
    assert r.status_code == 200
    assert locked.get("/api/v1/library", headers=as_device).status_code == 401
    assert locked.get("/api/v1/library").status_code == 200  # 操作的这个浏览器换了新会话


def test_tokens_for_apps(client):
    token = client.post("/api/v1/tokens", json={"name": "助手"}).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/v1/library", headers=headers).status_code == 200
    listed = client.get("/api/v1/tokens").json()["tokens"]
    assert [t["name"] for t in listed] == ["助手"] and "token" not in listed[0]
    assert client.delete(f"/api/v1/tokens/{listed[0]['id']}").status_code == 204
    assert client.get("/api/v1/library", headers=headers).status_code == 401


@pytest.mark.parametrize("host,ok", [
    ("127.0.0.1:8686", True), ("192.0.2.9:9999", True), ("[2001:db8::1]:8686", True), ("nas:8686", True), ("nas.local", True),
    ("photos.example.org", True), ("evil.example.com", False), ("evil.example.com:8686", False), ("192.0.2.9.evil.com", False),
    ("photos.example.org.evil.com", False), ("127.0.0.1@evil.com", False), ("", False)])
def test_host_header_is_checked(locked, host, ok):
    r = locked.get("/api/v1/health", headers={"Host": host})
    assert r.status_code == (200 if ok else 421)


def test_desktop_only_accepts_its_own_address(library):
    with client_for(library.store, strict_hosts={"127.0.0.1:8686"}) as c:
        assert c.get("/api/v1/health").status_code == 200
        for host in ("127.0.0.1:1", "192.0.2.9:8686", "evil.com:8686", "nas"):
            assert c.get("/api/v1/health", headers={"Host": host}).status_code == 421


def test_cross_site_requests_are_refused(locked):
    login = {"password": PASSWORD}
    assert code(locked.post("/api/v1/session", json=login, headers={"Origin": "http://evil.example.com"})) == (403, "cross_site_request")
    assert locked.post("/api/v1/session", json=login).status_code == 200
    make = lambda **headers: locked.post("/api/v1/albums", json={"title": "x"}, headers=headers)
    assert make(Origin="http://127.0.0.1:8686").status_code == 201
    for bad in ({"Origin": "http://evil.example.com"}, {"Origin": "null"}, {"Origin": "http://127.0.0.1:9999"},
                {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"}, {}):
        assert code(make(**bad)) == (403, "cross_site_request"), bad
    # 图片等读取请求同样不许别的网站引用
    assert locked.get("/api/v1/library", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    # 网页表单能跨站提交的类型一律不收
    r = locked.post("/api/v1/albums", content='{"title":"x"}', headers={"Origin": "http://127.0.0.1:8686", "Content-Type": "text/plain"})
    assert code(r) == (415, "unsupported_media_type")
    assert len(locked.get("/api/v1/albums").json()["albums"]) == 1


def test_security_headers_and_no_store(client):
    r = client.get("/")
    assert "default-src 'self'" in r.headers["content-security-policy"] and r.headers["x-frame-options"] == "DENY"
    assert client.get("/api/v1/library").headers["cache-control"] == "no-store"


def test_webmanifest_mime_type_and_csp(library, monkeypatch):
    from dataclasses import replace

    web_dir = library.store.cfg.data_dir / "web"
    web_dir.mkdir(exist_ok=True)
    (web_dir / "index.html").write_text("<!doctype html><title>RawLab Photos</title>", encoding="utf-8")
    (web_dir / "manifest.webmanifest").write_text('{"name":"RawLab Photos","display":"standalone"}', encoding="utf-8")
    monkeypatch.setattr(library.store, "cfg", replace(library.store.cfg, web_dir=web_dir))
    with client_for(library.store) as c:
        r = c.get("/manifest.webmanifest")
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("application/manifest+json")
        assert r.headers["cache-control"] == "no-cache"
        assert "default-src 'self'" in r.headers["content-security-policy"]
        assert "object-src 'none'" in r.headers["content-security-policy"]
        assert r.json()["display"] == "standalone"


def test_static_files_do_not_leak(library, client):
    for path in ("/../user.db", "/%2e%2e/%2e%2e/user.db", "/..%2f..%2fuser.db", "/%2e%2e/app.py"):
        assert client.get(path).status_code in (404, 400), path


def test_oversized_body_is_refused(client):
    r = client.post("/api/v1/albums", content=b'{"title":"' + b"x" * 5_000_000 + b'"}', headers={"Content-Type": "application/json"})
    assert code(r) == (413, "request_too_large")


def test_api_key_is_write_only_and_dropped_with_new_host(library, client):
    r = client.patch("/api/v1/settings", json={"vision_base_url": "http://127.0.0.1:1/v1", "vision_model": "m", "vision_api_key": "SECRET-KEY"})
    assert r.json()["vision_api_key_set"] is True and "SECRET-KEY" not in r.text
    assert client.patch("/api/v1/settings", json={"vision_base_url": "http://192.0.2.1/v1"}).json()["vision_api_key_set"] is False


def test_remote_model_needs_explicit_consent(library, client):
    remote = {"vision_base_url": "https://api.example.com/v1", "vision_model": "m", "vision_enabled": True}
    r = client.patch("/api/v1/settings", json=remote)
    assert code(r) == (409, "upload_consent_required") and r.json()["error"]["details"] == {"host": "api.example.com"}
    assert client.patch("/api/v1/settings", json={**remote, "vision_upload_consent": True}).json()["vision_enabled"] is True
    assert settings.load(library.store.conn).vision_ready
    # 换到另一个外部地址要重新同意
    assert client.patch("/api/v1/settings", json={"vision_base_url": "https://other.example.com/v1"}).status_code == 409
    local = {"vision_base_url": "http://127.0.0.1:11434/v1"}
    assert client.patch("/api/v1/settings", json=local).json()["vision_remote"] is False
