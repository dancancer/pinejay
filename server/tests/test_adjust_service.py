"""修图服务：真的开一个服务，松鸦这边只发位置和指纹，检查结果、核对和断线时的表现。"""
import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from pinejay import adjust, adjust_service, settings
from pinejay.indexer import Indexer

from .conftest import with_config
from .test_adjust import color, evening, label, rawlab, run, shots, stored  # noqa: F401

KEY = "k" * 32


@pytest.fixture
def service(rawlab):  # noqa: F811
    """start(目录, 并行数) 返回地址；stop() 停掉。"""
    running = []

    def start(root, parallel=2, port=0):
        sock = socket.create_server(("127.0.0.1", port))
        server = uvicorn.Server(uvicorn.Config(adjust_service.build(rawlab(), [root], KEY, parallel), log_config=None))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        running.append((server, thread, sock))
        while not server.started:
            time.sleep(0.01)
        return f"http://127.0.0.1:{sock.getsockname()[1]}"

    def stop():
        while running:
            server, thread, sock = running.pop()
            server.should_exit = True
            thread.join(10)
            sock.close()

    start.stop = stop
    yield start
    stop()


@pytest.fixture
def remote(shots, service):  # noqa: F811
    """这台机器没有 RawLab，全靠服务。"""
    with_config(shots.store, rawlab=None)
    settings.update(shots.store, {"adjust_url": service(shots.root), "adjust_key": KEY})
    return shots


def test_results_match_the_local_ones(remote, client):
    assert client.get("/api/v1/library").json()["features"]["auto_adjust"] == "ready"
    assert client.post("/api/v1/settings/adjust/test", json={}).json() == {"parallel": 2}
    assert run(remote) == 3
    pid = remote.id("dark.arw")
    d = client.get(f"/api/v1/photos/{pid}").json()
    assert d["adjusted"] and (d["width"], d["height"]) == (300, 200) and d["adjustment"]["download_edge"] is None
    for key in ("thumb_url", "preview_url"):
        assert color(client, d[key])[0][0] > 240
    _, r = color(client, d["adjustment"]["download_url"])
    assert r.headers["content-type"] == "image/jpeg" and len(r.content) > 1000
    assert not client.get(f"/api/v1/photos/{remote.id('plain.arw')}").json()["adjusted"]
    problems = client.get(f"/api/v1/photos/{remote.id('bad.arw')}").json()["problems"]
    assert [p["message"].split(": ")[-1] for p in problems if p["stage"] == "adjust"] == ["读不出来"]


def test_blue_dusk_is_deepened_by_the_service_too(evening, service):  # noqa: F811
    label(evening, "dusk.arw")
    assert run(evening) == 6
    here = stored(evening, "dusk.arw")
    with evening.store.tx() as c:
        c.execute("DELETE FROM adjustments")
    with_config(evening.store, rawlab=None)
    settings.update(evening.store, {"adjust_url": service(evening.root), "adjust_key": KEY})
    assert run(evening, 1) == 6  # 交给服务时一批多拿几张
    assert stored(evening, "dusk.arw") == here and here[2] == ["blue_dusk"]
    assert stored(evening, "noon.arw")[2] == []


def test_a_different_file_at_the_same_place_is_refused(remote):
    (remote.root / "dark.arw").write_bytes(b"another photo")
    run(remote)
    messages = [r[0] for r in remote.store.conn.execute("SELECT message FROM errors WHERE stage='adjust'")]
    assert any("不是同一份" in m for m in messages)
    assert remote.store.conn.execute("SELECT COUNT(*) FROM adjustments WHERE changed=1").fetchone()[0] == 0


def test_service_down_waits_without_blaming_photos(remote, service, client):
    service.stop()
    with pytest.raises(adjust.Unavailable):
        run(remote)
    assert remote.store.conn.execute("SELECT COUNT(*) FROM errors WHERE stage='adjust'").fetchone()[0] == 0
    indexer = Indexer(remote.store)
    from pinejay.indexer import Context
    ctx = Context(remote.store, threading.Event())
    indexer._insight_round(ctx)
    assert remote.store.conn.execute("SELECT COUNT(*) FROM contents WHERE large_edge IS NULL AND preview_edge IS NOT NULL").fetchone()[0] == 0, "修图服务断了，不耽误给原片做 4K 那档"
    assert indexer._insight_round(ctx) == 0
    assert "连不上修图服务" in indexer.status()["insight"]["adjust_problem"]
    r = client.post("/api/v1/settings/adjust/test", json={})
    assert r.status_code == 502 and r.json()["error"]["details"]["reason"] == "no_answer"
    settings.update(remote.store, {"adjust_url": service(remote.root)})
    assert settings.load(remote.store.conn).adjust_key == "", "换了地址，原来的密钥不能带过去"
    with pytest.raises(adjust.Unavailable, match="密钥不对"):
        run(remote)
    settings.update(remote.store, {"adjust_key": KEY})
    assert indexer._insight_round(ctx) == 3 and indexer.status()["insight"]["adjust_problem"] is None
    ctx.close()


def test_originals_get_their_4k_tier_while_the_other_machine_works(remote, monkeypatch):
    from pinejay import preview
    from pinejay.indexer import Context
    left = lambda: remote.store.conn.execute("SELECT COUNT(*) FROM contents WHERE large_edge IS NULL AND preview_edge IS NOT NULL").fetchone()[0]
    total, seen, stops, real = left(), [], [], preview.run_large

    def slow(ctx, limit):
        until = time.monotonic() + 20
        while left() and time.monotonic() < until:
            time.sleep(0.02)
        seen.append(left())
        return 0

    monkeypatch.setattr(adjust, "run", slow)
    monkeypatch.setattr(preview, "run_large", lambda ctx, limit, stop=lambda: False: (stops.append(stop), real(ctx, 1, stop))[1])
    ctx = Context(remote.store, threading.Event())
    indexer = Indexer(remote.store)
    assert total and indexer._adjust(ctx, 1) == total and seen == [0], "不等修图这一批结束"
    assert stops[0](), "修完这一批就停手，别的步骤不用干等"

    def full(*_):
        raise preview.models.ModelMissing("硬盘空间不够")
    monkeypatch.setattr(preview, "run_large", full)
    monkeypatch.setattr(adjust, "run", lambda *_: 5)
    assert indexer._adjust(ctx, 1) == 5, "硬盘不够是 4K 那一步的事，不算修图出错"
    ctx.close()


def test_missing_photo_folder_is_not_the_photos_fault(shots, service, tmp_path):  # noqa: F811
    empty = tmp_path / "mount"
    empty.mkdir()
    settings.update(shots.store, {"adjust_url": service(empty), "adjust_key": KEY})
    with pytest.raises(adjust.Unavailable, match="读不到照片目录"):
        run(shots)
    assert shots.store.conn.execute("SELECT COUNT(*) FROM errors WHERE stage='adjust'").fetchone()[0] == 0


def test_only_raw_files_inside_the_folder_can_be_read(tmp_path):
    root = (tmp_path / "photos").resolve()
    root.mkdir()
    (root / "a.arw").write_bytes(b"raw")
    (tmp_path / "secret.arw").write_bytes(b"raw")
    (root / "link.arw").symlink_to(tmp_path / "secret.arw")
    fp = adjust_service.fingerprint(root / "a.arw")
    assert adjust_service.find([tmp_path / "gone", root], "a.arw", fp) == root / "a.arw"
    for bad in ("../secret.arw", "link.arw", str(tmp_path / "secret.arw"), "notes.txt", "", None, 3):
        with pytest.raises(adjust_service.ApiError):
            adjust_service.find([root], bad, fp)


def test_service_needs_a_key_and_a_capable_rawlab(rawlab, tmp_path):  # noqa: F811
    with pytest.raises(RuntimeError, match="密钥"):
        adjust_service.build(rawlab(), [tmp_path], "short", 2)
    for program in (None, rawlab(0)):
        with pytest.raises(RuntimeError, match="RawLab"):
            adjust_service.build(program, [tmp_path], KEY, 2)


def test_key_is_never_shown(remote, client):
    s = client.get("/api/v1/settings").json()
    assert s["adjust_key_set"] is True and "adjust_key" not in s and KEY not in str(s)


def test_address_can_be_tried_before_saving(remote, client, service):
    other = service(remote.root)
    ask = lambda **kw: client.post("/api/v1/settings/adjust/test", json=kw)
    assert ask(adjust_url=other).json()["error"]["details"]["reason"] == "refused", "没给密钥时，不能把给别的机器的密钥发过去"
    assert ask(adjust_url=other, adjust_key=KEY).json() == {"parallel": 2}
    assert ask(adjust_url="http://127.0.0.1:1", adjust_key=KEY).status_code == 502
    s = settings.load(remote.store.conn)
    assert s.adjust_url != other and s.adjust_key == KEY, "试的时候不保存"


def test_pictures_can_be_redone_without_adjusting_again(remote, client):
    run(remote)
    log = Path(remote.store.cfg.data_dir).parent
    count = lambda: len(list(next(log.glob("rawlab1*.log")).iterdir()))
    done, before = count(), stored(remote, "dark.arw")
    with remote.store.tx() as c:
        c.execute("DELETE FROM errors")
        c.execute("UPDATE adjustments SET large_edge=NULL")
        c.execute("INSERT INTO errors(photo_id, stage, attempts, message, updated_at) SELECT photo_id, 'adjust', 99, '', '' FROM files WHERE rel_path='bad.arw'")
    assert run(remote) == 1 and count() == done
    assert stored(remote, "dark.arw") == before
    d = client.get(f"/api/v1/photos/{remote.id('dark.arw')}").json()
    assert (d["width"], d["height"]) == (1600, 1067) and d["large_url"]


def test_several_services_share_the_work(shots, service, client, monkeypatch):  # noqa: F811
    first, second = service(shots.root, 1), service(shots.root, 1)
    with_config(shots.store, rawlab=None)
    settings.update(shots.store, {"adjust_url": f" {first}/  {second} ", "adjust_key": KEY})
    assert settings.load(shots.store.conn).adjust_url == f"{first} {second}"
    assert client.post("/api/v1/settings/adjust/test", json={}).json() == {"parallel": 2}
    asked, real = [], adjust._ask
    monkeypatch.setattr(adjust, "_ask", lambda s, url, path, *a, **k: (asked.append((url, path)), real(s, url, path, *a, **k))[1])
    assert run(shots) == 3
    assert {u for u, path in asked if path == "/v1/adjust"} == {first, second}


def test_one_lost_service_leaves_the_rest_working(shots, service, client, tmp_path):  # noqa: F811
    """一台关机、一台读不到照片，照片都转给剩下的那台，界面上说得出是谁断了。"""
    empty = tmp_path / "mount"
    empty.mkdir()
    good, blind, gone = service(shots.root), service(empty), "http://127.0.0.1:1"
    with_config(shots.store, rawlab=None)
    settings.update(shots.store, {"adjust_url": f"{gone} {blind} {good}", "adjust_key": KEY})
    said = client.post("/api/v1/settings/adjust/test", json={}).json()["error"]
    assert said["details"] == {"reason": "no_answer", "host": "127.0.0.1:1"}
    indexer = Indexer(shots.store)
    from pinejay.indexer import Context
    ctx = Context(shots.store, threading.Event())
    indexer._insight_round(ctx)
    assert "127.0.0.1:1 连不上修图服务" in indexer.status()["insight"]["adjust_problem"]
    assert stored(shots, "dark.arw")[0] and shots.store.conn.execute("SELECT COUNT(*) FROM errors WHERE stage='adjust'").fetchone()[0] == 1, "只有本来就坏的那张出错"
    settings.update(shots.store, {"adjust_url": good})
    assert settings.load(shots.store.conn).adjust_key == KEY, "只是去掉几台，密钥还是给它的"
    indexer._insight_round(ctx)
    assert indexer.status()["insight"]["adjust_problem"] is None
    ctx.close()


def test_service_of_another_version_is_not_used(remote, monkeypatch):
    monkeypatch.setattr(adjust, "_ask", lambda *a, **k: b'{"parallel": 2}')
    with pytest.raises(adjust.Unavailable) as e:
        run(remote)
    assert e.value.reason == "outdated"
    assert remote.store.conn.execute("SELECT COUNT(*) FROM adjustments").fetchone()[0] == 0
