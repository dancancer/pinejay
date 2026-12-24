import base64
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
import pytest

from pinejay import embed, onnxcut, settings, store as st, vision, vocab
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


def test_only_close_matches_count():
    assert embed.close_enough([(1, 0.10), (2, 0.08), (3, 0.06)]) == 2
    assert embed.close_enough([(1, 0.04), (2, 0.03)]) == 0  # 库里没有这种内容，就一张也不算
    assert embed.close_enough([]) == 0


def _field(number: int, body: bytes) -> bytes:
    return onnxcut._pack(number, [body])


def test_model_keeps_only_the_half_it_needs():
    node = lambda uses, makes: _field(1, b"".join(_field(1, x) for x in uses) + _field(2, makes))
    value = lambda number, name: _field(number, _field(1, name))
    tensor = lambda name: _field(5, _field(8, name) + _field(9, bytes(300)))  # 超过 127 字节，长度要占两个字节
    text = [node([b"ids"], b"t"), node([b"t", b"weight_t"], b"text"), tensor(b"weight_t"), value(11, b"ids"), value(12, b"text")]
    image = [node([b"pixels", b"weight_i"], b"image"), tensor(b"weight_i"), value(11, b"pixels"), value(12, b"image")]
    head = b"\x08\x08"  # 版本号之类的字段原样留下
    mixed = [x for pair in zip(text, image + [b""]) for x in pair]
    assert onnxcut.keep(head + _field(7, b"".join(mixed)), "text") == head + _field(7, b"".join(text))
    assert onnxcut.keep(head + _field(7, b"".join(mixed)), "image") == head + _field(7, b"".join(image))
    with pytest.raises(ValueError):
        onnxcut.keep(head + _field(7, b"".join(mixed)), "没有这一项")


def test_query_removes_what_every_photo_shares():
    e = object.__new__(embed.Embedder)
    shared = embed.COMMON / np.linalg.norm(embed.COMMON)
    own = np.eye(len(shared), dtype=np.float32)[0]
    own = own - shared * (own @ shared)
    own /= np.linalg.norm(own)
    e.text = lambda t: (0.8 * shared + 0.6 * own).astype(np.float32)
    # 只有“跟谁都像”那部分的照片得分低，真有这个内容的得分高
    assert e.query("海边的猫") @ shared < 0.1 < e.query("海边的猫") @ own


def test_semantic_search_pages_by_similarity(lib, client, monkeypatch):
    c = lib.store.conn
    settings.update(lib.store, {"semantic_enabled": True})
    rows = c.execute("SELECT id, content_id FROM photos ORDER BY id").fetchall()
    for n, r in enumerate(rows):
        c.execute("INSERT INTO embeddings VALUES(?,?,?)", (r["content_id"], embed.MODEL, np.array([1, n], dtype=np.float32).tobytes()))
    monkeypatch.setattr(embed, "installed", lambda: True)
    # 模型还没下好时不报“没开启”，而是说正在准备
    feature = lambda: client.get("/api/v1/library").json()["features"]["semantic_search"]
    waiting = client.get("/api/v1/photos", params={"semantic": "猫"})
    assert feature() == "preparing" and waiting.status_code == 409 and waiting.json()["error"]["details"]["reason"] == "preparing"
    monkeypatch.setattr(embed.models, "present", lambda *_: True)
    monkeypatch.setattr(embed.models, "fetch", lambda *_: [])
    monkeypatch.setattr(embed, "Embedder", type("E", (), {"__init__": lambda self, files, threads: None,
                                                          "query": lambda self, t: np.array([0, 1], dtype=np.float32)}))
    assert feature() == "ready"
    # 分数是 3、2、1、0：只有够得上最像那张七成的才列出，要看其余的得明说
    close = client.get("/api/v1/photos", params={"semantic": "猫"}).json()
    assert [p["id"] for p in close["photos"]] == [rows[3]["id"]] and close["total"] == 1 and close["less_similar"] == 3
    # 其余的可以接着往下取，不用从头再来
    more = client.get("/api/v1/photos", params={"semantic": "猫", "loose": "true", "cursor": close["less_similar_cursor"]}).json()
    assert [p["id"] for p in more["photos"]] == [rows[n]["id"] for n in (2, 1, 0)] and more["next_cursor"] is None
    ask = {"semantic": "猫", "limit": 3, "loose": "true"}
    first = client.get("/api/v1/photos", params=ask).json()
    second = client.get("/api/v1/photos", params={**ask, "cursor": first["next_cursor"]}).json()
    assert [p["id"] for p in first["photos"] + second["photos"]] == [r["id"] for r in reversed(rows)] and first["total"] == 4
    similar = client.get("/api/v1/photos", params={"similar_to": rows[0]["id"]}).json()
    assert rows[0]["id"] not in [p["id"] for p in similar["photos"]] and similar["total"] == 3
    assert st.split_tags("|a|b|") == ["a", "b"]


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
