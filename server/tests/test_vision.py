import base64
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
import pytest

from pinejay import embed, geo, settings, store as st, vision, vocab
from pinejay.indexer import Context, Indexer

from .conftest import make_photo

GOOD = {"description": "窗台上的猫", "keywords": "猫,窗台", "scene": ["宠物"], "people": 0, "lighting": ["散射光"], "aesthetic": "4", "weather": "晴"}


@pytest.fixture
def model():
    """假的 OpenAI 兼容服务。"""
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            server = self.server
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            server.requests.append((self.path, self.headers.get("Authorization"), body))
            status, reply = server.answer(body)
            self.send_response(status)
            if status == 302:
                self.send_header("Location", server.redirect)
            self.end_headers()
            self.wfile.write(json.dumps({"choices": [{"message": {"content": reply}}]}).encode())

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.requests, server.answer = [], lambda body: (200, json.dumps(GOOD, ensure_ascii=False))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def lib(library, model):
    for i in range(4):
        make_photo(library.root / f"{i}.jpg", seed=i, taken=f"2024-03-0{i + 1}T10:00:00")
    library.index()
    settings.update(library.store, {"vision_enabled": True, "vision_base_url": f"http://127.0.0.1:{model.server_port}/v1", "vision_model": "m",
                                    "vision_api_key": "k", "vision_extra_body": {"extra": 1}})
    return library


def run(lib, limit=32):
    return vision.run(Context(lib.store, threading.Event()), limit)


def test_annotates_newest_first_and_sends_only_the_preview(lib, model):
    assert run(lib, 1) == 1
    assert lib.store.conn.execute("SELECT p.stem FROM photos p JOIN vision v ON v.content_id=p.content_id").fetchone()[0] == "3"
    path, key, body = model.requests[0]
    assert (path, key, body["extra"]) == ("/v1/chat/completions", "Bearer k", 1)
    image = base64.b64decode(body["messages"][-1]["content"][0]["image_url"]["url"].split(",")[1])
    assert image[:2] == b"\xff\xd8" and b"Exif" not in image  # 不把拍摄信息和坐标带出去
    assert run(lib) == 3 and vision.pending_count(lib.store.conn) == 0
    row = lib.store.conn.execute("SELECT description, scene, lighting, people, aesthetic FROM vision").fetchone()
    assert tuple(row) == ("窗台上的猫", "|宠物|", "|柔光|", "0", 4)


def test_bad_answer_fails_one_photo_and_outage_blames_none(lib, model):
    model.answer = lambda body: (200, "抱歉，我无法识别")
    assert run(lib, 1) == 1
    assert lib.store.conn.execute("SELECT COUNT(*) FROM errors WHERE stage='vision'").fetchone()[0] == 1
    model.answer = lambda body: (503, "")
    with pytest.raises(vision.ModelUnavailable):
        run(lib)
    assert lib.store.conn.execute("SELECT COUNT(*) FROM errors WHERE stage='vision'").fetchone()[0] == 1


def test_does_not_follow_redirects(lib, model):
    model.redirect, model.answer = f"http://127.0.0.1:{model.server_port}/elsewhere", lambda body: (302, "")
    run(lib, 1)
    assert {r[0] for r in model.requests} == {"/v1/chat/completions"}


def test_off_by_default_and_without_consent(library, model):
    make_photo(library.root / "a.jpg")
    library.index()
    assert run(library) == 0
    s = settings.Settings(vision_enabled=True, vision_model="m", vision_base_url="https://api.example.com/v1")
    assert not s.vision_ready
    for local in ("http://localhost:1", "http://192.168.0.2:1", "http://[::1]:1", "http://box.local/v1"):
        assert not settings.Settings(vision_base_url=local).vision_remote, local
    for remote in ("https://example.com", "http://8.8.8.8", "http://box.local.evil.com"):
        assert settings.Settings(vision_base_url=remote).vision_remote, remote


CHANGES = [{"analysis_paused": True}, {"vision_enabled": False}, {"vision_base_url": "http://127.0.0.1:9/v1"}]


@pytest.mark.parametrize("change", CHANGES)
def test_a_change_of_mind_stops_sending_photos_at_once(lib, model, change):
    """暂停、关掉或换了服务：已经发出去的收不回来，剩下的一张也不能再发。"""
    settings.update(lib.store, {"vision_concurrency": 1})
    model.answer = lambda body: settings.update(lib.store, change) and (200, json.dumps(GOOD, ensure_ascii=False))
    assert run(lib) == 1 and len(model.requests) == 1


def test_withdrawing_consent_stops_sending_photos_at_once(lib, monkeypatch):
    settings.update(lib.store, {"vision_concurrency": 1, "vision_base_url": "https://api.example.com/v1", "vision_upload_consent": True})
    sent = []

    def annotate(s, path, meta):
        sent.append(path)
        settings.update(lib.store, {"vision_enabled": False, "vision_upload_consent": False})
        return vocab.normalize(dict(GOOD)), ""
    monkeypatch.setattr(vision, "annotate", annotate)
    assert run(lib) == 1 and len(sent) == 1


@pytest.mark.parametrize("change", CHANGES)
def test_a_change_of_mind_stops_guessing_places(lib, model, change):
    for i in range(4):
        make_photo(lib.root / f"day/{i}.jpg", seed=10 + i, taken=f"2024-05-01T1{i}:00:00")
    lib.index()
    settings.update(lib.store, {"guess_places": True})
    assert run(lib) == 8  # 当天的都看过了才轮到猜地点
    model.requests.clear()
    look = lambda: geo.run(Context(lib.store, threading.Event()), 1)
    model.answer = lambda body: settings.update(lib.store, change) and (200, '{"country": "中国"}')
    assert look() == 0 and len(model.requests) == 1  # 一天分两组问，第二组不再发
    if "vision_base_url" not in change:
        assert look() == 0 and len(model.requests) == 1
    assert lib.store.conn.execute("SELECT COUNT(*) FROM geo_days").fetchone()[0] == 0


def test_background_worker_indexes_annotates_and_stops(lib, model):
    make_photo(lib.root / "late.jpg", seed=77, taken="2025-01-01T00:00:00")
    indexer = Indexer(lib.store)
    indexer.start()
    try:
        for _ in range(100):
            if lib.store.conn.execute("SELECT COUNT(*) FROM vision").fetchone()[0] == 5:
                break
            threading.Event().wait(0.1)
        else:
            pytest.fail(f"没有等到标注完成：{indexer.status()}")
    finally:
        assert indexer.close(10)
    from pinejay import userdata
    assert len(userdata.backups(lib.store.cfg)) == 1  # 启动时顺带做了当天的备份


def test_json_repair():
    text = '{\n  "description": "横幅上写着"欢迎"字样。",\n  "keywords": ["横幅"],\n}'
    assert vocab.extract_json(text)["description"] == "横幅上写着”欢迎”字样。"
    with pytest.raises(vocab.ParseError):
        vocab.normalize(vocab.extract_json('{"scene": ["风光"]}'))
    assert st.split_tags("|a|b|") == ["a", "b"]


def test_ranking_by_vectors(lib):
    c, model_name = lib.store.conn, "x"
    rows = c.execute("SELECT id, content_id FROM photos ORDER BY id").fetchall()
    for n, r in enumerate(rows[:3]):
        c.execute("INSERT INTO embeddings VALUES(?,?,?)", (r["content_id"], model_name, np.eye(3, dtype=np.float32)[n].tobytes()))
    ranked = embed.VectorIndex().rank(c, model_name, np.array([0.1, 0.9, 0.5], dtype=np.float32), [tuple(r) for r in rows])
    assert [i for i, _ in ranked] == [rows[1]["id"], rows[2]["id"], rows[0]["id"]]  # 没有向量的第 4 张不出现


def test_model_runtime_reports_nothing():
    # 在全新的进程里看：载入 onnxruntime 之前开关就已经设好
    code = "import os, sys, pinejay.embed; print(os.environ['ORT_DISABLE_TELEMETRY'], 'onnxruntime' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.split() == ["1", "False"]


# 问系统：这个进程有没有登记 onnxruntime 的诊断通道（Microsoft.ML.ONNXRuntime）。登记了才写得进去
REGISTERED = """
import ctypes, os, struct, sys, uuid
import pinejay.embed
if sys.argv[1] == "without":
    del os.environ["ORT_RUNNING_UNIT_TESTS"]
import onnxruntime
channel, out, size = uuid.UUID("3a26b1ff-7484-7484-7484-15261f42614d").bytes_le, ctypes.create_string_buffer(1 << 20), ctypes.c_ulong()
ctypes.WinDLL("advapi32").EnumerateTraceGuidsEx(1, channel, 16, out, len(out), ctypes.byref(size))
at, pids = 8, []
for _ in range(struct.unpack_from("<L", out)[0]):
    step, _, pid = struct.unpack_from("<3L", out, at)
    pids.append(pid)
    at += step
print(os.getpid() in pids)
"""


@pytest.mark.skipif(sys.platform != "win32", reason="只有 Windows 版会写进系统的诊断通道")
@pytest.mark.parametrize("switch, registered", [("with", "False"), ("without", "True")])
def test_model_runtime_stays_out_of_windows_diagnostics(switch, registered):
    # 这个开关是 onnxruntime 内部用的，升级后可能失效。去掉开关的那次用来证明问得准
    assert subprocess.run([sys.executable, "-c", REGISTERED, switch], capture_output=True, text=True, check=True).stdout.split() == [registered]


def test_setup_says_why_a_model_cannot_be_used(lib, model, client):
    """连不上时要说清楚原因；没列出来的模型可以自己填，先拿一张纯色小图试过。"""
    test = lambda **body: client.post("/api/v1/settings/vision/test", json=body)
    model.requests.clear()
    assert test(model="自己填的").json() == {"models": ["自己填的"]}
    (_, _, sent), = model.requests
    assert sent["model"] == "自己填的" and sent["extra"] == 1 and sent["messages"][0]["content"][0]["type"] == "image_url"
    assert client.get("/api/v1/settings").json()["vision_model"] == "m"
    for status, reason in ((403, "refused"), (404, "not_found"), (409, "busy"), (400, "rejected"), (503, "busy")):
        model.answer = lambda body: (status, "")
        r = test(model="m")
        assert (r.status_code, r.json()["error"]["details"]["reason"]) == (502, reason)
    client.patch("/api/v1/settings", json={"vision_base_url": "http://127.0.0.1:9/v1"})
    assert test().json()["error"]["details"]["reason"] == "no_answer"
    assert test(model=" ").status_code == 400


def test_names_without_a_dot_are_at_home():
    remote = lambda url: settings.Settings(vision_base_url=url).vision_remote
    assert not any(map(remote, ("http://ollama:11434/v1", "http://localhost/v1", "http://192.168.1.5/v1", "http://pc.local/v1")))
    assert all(map(remote, ("https://api.example.com/v1", "http://8.8.8.8/v1")))


@pytest.mark.parametrize("at_once", [1, 3])
def test_looks_at_as_many_photos_at_once_as_set(lib, model, at_once):
    """按设置的张数同时发请求：不能多发，也要真的一起发。"""
    settings.update(lib.store, {"vision_concurrency": at_once})
    lock, now, most, together = threading.Lock(), 0, 0, threading.Barrier(at_once)

    def answer(body):
        nonlocal now, most
        with lock:
            now += 1
            most = max(most, now)
            first = now <= at_once and len(model.requests) <= at_once
        if first:
            together.wait(10)  # 前几张要同时在路上才能往下走
        with lock:
            now -= 1
        return 200, json.dumps(GOOD, ensure_ascii=False)

    model.answer = answer
    assert run(lib) == 4 and most == at_once
