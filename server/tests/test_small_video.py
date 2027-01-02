"""提前生成 720p 小视频：要不要做、怎么做、断点续做、暂停让路、容量和磁盘、文件夹没连上、失败不反复、删掉重做、
同内容只做一次、改名不重做、权限和定位。素材全部用 ffmpeg 现场合成。"""
import json
import shutil
import subprocess
import threading
import time
from collections import namedtuple
from pathlib import Path

import pytest

from pinejay import app, auth, folders, settings, small, userdata, video
from pinejay.indexer import Indexer, index_once
from pinejay.store import Store

from .conftest import BASE, client_for, with_config
from .test_video import NEED_FFMPEG, TOOLS, _synth_video

pytestmark = NEED_FFMPEG
GO = lambda: "go"


def _hevc(path: Path, *, size="640x360", fps=30, duration=2.0, audio="aac", hdr=None, rotation=None, metadata=None, color="blue"):
    """浏览器放不动的那种：HEVC 10 位。"""
    if hdr:
        return _synth_video(path, size=size, fps=fps, duration=duration, audio=audio, hdr=hdr, rotation=rotation, metadata=metadata, color=color)
    return _synth_video(path, size=size, fps=fps, duration=duration, audio=audio, codec="libx265", pix_fmt="yuv420p10le", color=color,
                        rotation=rotation, metadata=metadata, extra_args=["-x265-params", "log-level=error", "-tag:v", "hvc1"])


def _ready(library):
    with_config(library.store, ffmpeg=TOOLS.ffmpeg, ffprobe=TOOLS.ffprobe)
    index_once(library.store)


def _select(library, dir=""):
    small.select(library.store, library.folder_id, dir)


def _drain(store, **kw) -> list[str]:
    out = []
    while (r := small.work(store, GO, **kw)) == "done":
        out.append(r)
    return out + [r]


def _out(store, library, rel) -> Path | None:
    fp = store.conn.execute("SELECT c.fingerprint FROM files f JOIN contents c ON c.id=f.content_id WHERE f.rel_path=?", (rel,)).fetchone()[0]
    return small.ready(small.root(store.cfg), fp)


def _probe_json(path: Path) -> dict:
    out = subprocess.run([TOOLS.ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
                         capture_output=True, check=True).stdout
    return json.loads(out)


def test_which_videos_need_one_and_what_comes_out(library):
    root = library.root
    _synth_video(root / "plays.mp4", size="320x180")                       # 原片能直接放：不做
    _hevc(root / "with_proxy" / "DJI_0001.MP4")                             # 有相机小副本：不做
    _synth_video(root / "with_proxy" / "DJI_0001.LRF", size="320x180", extra_args=["-f", "mp4"])
    _hevc(root / "big" / "wide.mp4", size="1600x900", fps=60, metadata={"location": "+35.0116+135.7681+042.500/"})
    _hevc(root / "big" / "tall.mp4", size="1600x900", rotation=90, audio=None)
    _hevc(root / "big" / "pq.mp4", hdr="pq")
    _hevc(root / "big" / "hlg.mp4", hdr="hlg")
    _ready(library)
    store = library.store

    # 默认一个都不选
    assert settings.load(store.conn).small_video_dirs == [] and small.work(store, GO) == "idle"
    _select(library)
    todo, unread = small.jobs(store.conn, settings.load(store.conn).small_video_dirs)
    assert sorted(j["rel_path"] for j in todo) == ["big/hlg.mp4", "big/pq.mp4", "big/tall.mp4", "big/wide.mp4"] and unread == 0

    assert _drain(store) == ["done"] * 4 + ["idle"]
    wide = _probe_json(_out(store, library, "big/wide.mp4"))
    v = next(s for s in wide["streams"] if s["codec_type"] == "video")
    a = next(s for s in wide["streams"] if s["codec_type"] == "audio")
    assert (v["codec_name"], v["pix_fmt"], v["width"], v["height"]) == ("h264", "yuv420p", 1280, 720)
    assert eval(v["avg_frame_rate"]) == pytest.approx(30, abs=0.5)   # 60 帧降到 30
    assert (a["codec_name"], a["channels"]) == ("aac", 2)
    # 原文件里的定位不带进去
    tags = json.dumps(wide["format"].get("tags", {})).lower() + json.dumps(v.get("tags", {})).lower()
    assert "location" not in tags and "+35.0116" not in tags and "xyz" not in tags
    # +faststart：moov 在 mdat 前面
    data = _out(store, library, "big/wide.mp4").read_bytes()
    assert data.find(b"moov") < data.find(b"mdat")

    tall = video.probe(_out(store, library, "big/tall.mp4"), tools=TOOLS)
    assert (tall["width"], tall["height"], tall["rotation"], tall["has_audio"]) == (720, 1280, 0, False)  # 旋转写正，无声不加声音
    for name in ("pq", "hlg"):
        hdr = video.probe(_out(store, library, f"big/{name}.mp4"), tools=TOOLS)
        assert hdr["is_hdr"] is False and hdr["bit_depth"] == 8 and hdr["color_transfer"] in (None, "bt709") and hdr["direct_play"]


def test_broken_and_truncated_are_recorded_once_and_listed_as_problems(library):
    good = _hevc(library.root / "good.mp4", duration=4.0)
    half = _hevc(library.root / "half.mp4", duration=4.0, color="red")
    bad = _hevc(library.root / "bad.mp4", duration=4.0, color="green")
    _ready(library)
    store = library.store
    # 扫描读完信息以后文件变坏（半截文件、坏文件），生成时才发现
    half.write_bytes(half.read_bytes()[: half.stat().st_size // 2])
    bad.write_bytes(b"\0" * bad.stat().st_size)
    assert good.is_file()
    _select(library)
    assert _drain(store).count("done") == 3
    errs = {r["rel_path"]: r for r in store.conn.execute(
        "SELECT f.rel_path, e.message, e.attempts FROM errors e JOIN files f ON f.photo_id=e.photo_id WHERE e.stage='small'")}
    assert set(errs) == {"half.mp4", "bad.mp4"} and all(e["attempts"] == 1 for e in errs.values())
    # 不反复重试
    assert small.work(store, GO) == "idle"
    assert store.conn.execute("SELECT SUM(attempts) FROM errors WHERE stage='small'").fetchone()[0] == 2
    with client_for(store) as c:
        problems = c.get("/api/v1/problems").json()["problems"]
        assert {p["stage"] for p in problems} == {"small"}
        assert c.get("/api/v1/small-videos").json()["folders"][0]["failed"] == 2
        assert c.post("/api/v1/problems/retry", json={"stage": "small"}).json()["cleared"] == 2


def test_resume_after_crash_pause_and_yield(library, monkeypatch):
    for i in range(2):
        _hevc(library.root / f"v{i}.mp4", size="1920x1080", duration=8.0, color=("red", "green")[i])
    _ready(library)
    store = library.store
    _select(library)
    tmp = small.root(store.cfg) / "tmp"
    tmp.mkdir(parents=True)
    (tmp / "job-deadbeef.mp4").write_bytes(b"half done")      # 上次断电留下的
    assert small.work(store, GO) == "done"
    assert not (tmp / "job-deadbeef.mp4").exists()
    small_root = small.root(store.cfg)
    first = next(p for p in small_root.rglob("*.mp4") if "tmp" not in p.relative_to(small_root).parts)
    mtime = first.stat().st_mtime_ns

    # 暂停要马上停下：生成到一半叫停，0.5 秒内收手，不留临时文件、不记失败
    began = {}
    def stop_soon():
        began.setdefault("t", time.monotonic())
        return "stop" if time.monotonic() - began["t"] > 0.3 else "go"
    t0 = time.monotonic()
    assert small.work(store, stop_soon, encoder="cpu") == "stopped"
    assert time.monotonic() - t0 < 5 and not list(tmp.glob("job-*"))
    assert store.conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    settings.update(store, {"small_video_paused": True})
    assert small.work(store, GO) == "paused"
    settings.update(store, {"small_video_paused": False})

    # 让路：别的后台任务有活时挂起（不重来），没活了接着做完
    calls = {"n": 0}
    def busy_then_free():
        calls["n"] += 1
        return "wait" if 3 <= calls["n"] < 15 else "go"
    assert small.work(store, busy_then_free, encoder="cpu") == "done"
    if hasattr(small.signal, "SIGSTOP"):
        # Windows 没有 SIGSTOP 不能挂起进程，转码低优先级跑完就结束，轮询次数不会凑满 15；Windows 的让路行为由下一项专门测试
        assert calls["n"] >= 15
    # 做完的不重做
    assert small.work(store, GO) == "idle" and first.stat().st_mtime_ns == mtime
    # 一开始就有别的活：先不开始
    settings.update(store, {"small_video_dirs": []})
    store.conn.execute("DELETE FROM errors")


def test_windows_without_sigstop_finishes_on_yield_and_stops_on_stop(library, monkeypatch):
    """模拟 Windows（无 signal.SIGSTOP）：别人忙时不开始下一个；转到一半来让路能一次转完；来停马上停且不留半成品。"""
    _hevc(library.root / "w0.mp4", size="1920x1080", duration=8.0, color="blue")
    _hevc(library.root / "w1.mp4", size="1920x1080", duration=8.0, color="yellow")
    _ready(library)
    store = library.store
    _select(library)
    monkeypatch.delattr(small.signal, "SIGSTOP", raising=False)

    # 1. 别人忙时不开始下一个
    runs = {"n": 0}
    real_run = small.run
    def count_run(*args, **kw):
        runs["n"] += 1
        return real_run(*args, **kw)
    monkeypatch.setattr(small, "run", count_run)
    assert small.work(store, lambda: "wait", encoder="cpu") == "busy"
    assert runs["n"] == 0

    # 2. 转到一半来了“让路”：低优先级跑完当前这一个，只转一次
    waits = {"n": 0}
    def yield_midway():
        waits["n"] += 1
        return "go" if waits["n"] == 1 else "wait"
    assert small.work(store, yield_midway, encoder="cpu") == "done"
    assert runs["n"] == 1 and waits["n"] >= 2
    assert _out(store, library, "w0.mp4") is not None
    assert store.conn.execute("SELECT COUNT(*) FROM errors WHERE stage='small'").fetchone()[0] == 0

    # 3. 转到一半来了“停”：马上停且不留半成品、不记失败
    tmp = small.root(store.cfg) / "tmp"
    began = {}
    def stop_soon():
        began.setdefault("t", time.monotonic())
        return "stop" if time.monotonic() - began["t"] > 0.3 else "go"
    t0 = time.monotonic()
    assert small.work(store, stop_soon, encoder="cpu") == "stopped"
    assert time.monotonic() - t0 < 5
    assert _out(store, library, "w1.mp4") is None
    assert not list(tmp.glob("job-*"))
    assert store.conn.execute("SELECT COUNT(*) FROM errors WHERE stage='small'").fetchone()[0] == 0


def test_pick_encoder_logs_fallback_without_photo_path(tmp_path, monkeypatch, caplog):
    """显卡试用失败时记录一行日志（含编码器名和原因，不含照片路径）并退回处理器。"""
    src = tmp_path / "secret-dir" / "private_clip.mov"
    src.parent.mkdir()
    src.write_bytes(b"")
    tools = video.Tools("/fake/ffmpeg", "/fake/ffprobe", "config", "ready", ())
    monkeypatch.setattr(small, "_hw", {})
    monkeypatch.setattr(small, "_hw_candidates", lambda _: ["vaapi"])
    monkeypatch.setattr(small, "command", lambda *a, **kw: ["fake"])

    def fail_run(*args, **kw):
        raise video.VideoError("corrupt", f"生成失败：{src}: No VA display found")

    monkeypatch.setattr(small, "run", fail_run)
    with caplog.at_level("WARNING", logger="pinejay.small"):
        enc = small.pick_encoder(tools, src, {"width": 1920, "height": 1080, "duration": 5.0}, tmp_path)
    assert enc == "cpu"
    msgs = [r.getMessage() for r in caplog.records if r.name == "pinejay.small"]
    assert len(msgs) == 1
    assert "vaapi" in msgs[0] and "No VA display found" in msgs[0]
    assert str(src) not in msgs[0] and "secret-dir" not in msgs[0] and "private_clip.mov" not in msgs[0]


def test_indexer_yields_to_scan_and_pause_stops_at_once(library):
    _hevc(library.root / "v.mp4")
    _ready(library)
    ix = Indexer(library.store)
    assert ix._small_control() == "go"
    ix._report("files", stage="scan")
    assert ix._small_control() == "wait"
    ix._report("files", stage=None)
    ix._report("insight", stage="embed")
    assert ix._small_control() == "wait"
    ix._report("insight", stage=None)
    ix.settings_changed(["small_video_paused"])
    assert ix._small_control() == "stop"


def test_capacity_disk_and_offline_folder(library, monkeypatch):
    _hevc(library.root / "a" / "v.mp4")
    _ready(library)
    store = library.store
    _select(library)
    # 容量满了就停下说明，不删已有的
    monkeypatch.setattr(small, "GB", 1000)
    settings.update(store, {"small_video_limit_gb": 1})
    assert small.work(store, GO) == "full"
    monkeypatch.setattr(small, "GB", 1024 ** 3)
    # 磁盘剩余不到 5 GB 就停
    real = shutil.disk_usage
    Usage = namedtuple("Usage", "total used free")
    monkeypatch.setattr(small.shutil, "disk_usage", lambda p: Usage(10 * small.GB, 6 * small.GB, 4 * small.GB))
    assert small.work(store, GO) == "disk"
    monkeypatch.setattr(small.shutil, "disk_usage", real)
    # 文件夹没连上就等它连上
    with store.tx() as c:
        c.execute("UPDATE folder_state SET status='offline' WHERE folder_id=?", (library.folder_id,))
    assert small.work(store, GO) == "offline"
    assert store.conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    with store.tx() as c:
        c.execute("UPDATE folder_state SET status='online' WHERE folder_id=?", (library.folder_id,))
    assert small.work(store, GO) == "done"


def test_same_content_once_rename_keeps_it_delete_and_redo(library):
    _hevc(library.root / "a" / "v.mp4")
    (library.root / "b").mkdir()
    shutil.copy(library.root / "a" / "v.mp4", library.root / "b" / "copy.mp4")
    _hevc(library.root / "c" / "other.mp4", duration=1.0, color="red")
    _ready(library)
    store = library.store
    _select(library, "a")
    _select(library, "b")
    assert _drain(store) == ["done", "idle"]   # 同一份内容只做一次
    small_root = small.root(store.cfg)
    made = [p for p in small_root.rglob("*.mp4") if "tmp" not in p.relative_to(small_root).parts]
    assert len(made) == 1
    # 选了上级就包含下级；以后新增的视频也自动排队
    _select(library)
    assert settings.load(store.conn).small_video_dirs == [{"folder_id": library.folder_id, "dir": ""}]
    _hevc(library.root / "a" / "new.mp4", duration=1.5, color="green")
    index_once(store)
    assert _drain(store).count("done") == 2
    # 改名、挪位置不重做
    (library.root / "a" / "v.mp4").rename(library.root / "c" / "renamed.mp4")
    index_once(store)
    assert small.work(store, GO) == "idle"
    with client_for(store) as cl:
        pid = library.id("c/renamed.mp4")
        info = cl.get(f"/api/v1/photos/{pid}").json()["video"]
        assert info["playable"] is True and "small" not in info
        r = cl.get(f"/api/v1/photos/{pid}/video", headers={"Range": "bytes=0-99"})
        assert r.status_code == 206 and r.headers["content-type"] == "video/mp4" and len(r.content) == 100
        # 删掉以后回到只有封面，再选上就重做
        st = cl.post("/api/v1/small-videos/folders/remove", json={"folder_id": library.folder_id, "dir": ""}).json()
        assert st["folders"] == []
        info = cl.get(f"/api/v1/photos/{pid}").json()["video"]
        assert info["playable"] is False and info["small"] == {"state": "none"}
        assert cl.get(f"/api/v1/photos/{pid}/video").status_code == 404
        cl.post("/api/v1/small-videos/folders", json={"folder_id": library.folder_id, "dir": "c"})
        assert cl.get(f"/api/v1/photos/{pid}").json()["video"]["small"] == {"state": "queued"}
        settings.update(store, {"small_video_paused": True})
        assert cl.get(f"/api/v1/photos/{pid}").json()["video"]["small"] == {"state": "paused"}
        settings.update(store, {"small_video_paused": False})
    assert _drain(store).count("done") == 2
    with client_for(store) as cl:
        assert cl.get(f"/api/v1/photos/{pid}").json()["video"]["playable"] is True
        cl.post("/api/v1/small-videos/clear", json={})
        assert cl.get("/api/v1/small-videos").json()["used_bytes"] == 0
        assert settings.load(store.conn).small_video_dirs == []


def test_estimate_status_api_and_owner_only(library):
    _hevc(library.root / "trip" / "a.mp4", duration=3.0)
    _hevc(library.root / "trip" / "b.mp4", duration=2.0, audio=None, color="red")
    _synth_video(library.root / "trip" / "fine.mp4", size="320x180")
    _ready(library)
    store = library.store
    with client_for(store) as c:
        est = c.get(f"/api/v1/small-videos/estimate?folder_id={library.folder_id}&dir=trip").json()
        assert est["videos"] == 2 and est["duration"] == pytest.approx(5.0, abs=0.3) and est["seconds"] is None
        assert est["bytes"] == pytest.approx(5.0 * 4_000_000 / 8 + 3.0 * 128_000 / 8, rel=0.1) and est["selected"] is False
        est = c.get(f"/api/v1/small-videos/estimate?folder_id={library.folder_id}&dir=trip&measure=true").json()
        assert est["seconds"] is not None and est["seconds"] >= 0   # 用其中一个视频实测
        assert c.get("/api/v1/small-videos/estimate?folder_id=999").status_code == 404
        st = c.post("/api/v1/small-videos/folders", json={"folder_id": library.folder_id, "dir": "trip"}).json()
        assert st["folders"][0] | {"bytes": 0} == {"folder_id": library.folder_id, "dir": "trip", "name": "photos", "total": 2, "done": 0,
                                                    "failed": 0, "unread": 0, "bytes": 0}
        assert st["limit_gb"] == 50 and st["paused"] is False and st["available"] is True
        assert c.patch("/api/v1/settings", json={"small_video_limit_gb": 0}).status_code == 400
        assert c.patch("/api/v1/settings", json={"small_video_dirs": "x"}).status_code == 400


def test_family_and_share_cannot_get_hidden_small_videos(library):
    _hevc(library.root / "open" / "v.mp4")
    _hevc(library.root / "secret" / "s.mp4", duration=1.0, color="red")
    _ready(library)
    store = library.store
    _select(library)
    assert _drain(store).count("done") == 2
    open_id, secret_id = library.id("open/v.mp4"), library.id("secret/s.mp4")

    # 把 secret 子目录单独做成一个不给家人看的照片文件夹
    other = library.root.parent / "hidden"
    other.mkdir()
    shutil.move(str(library.root / "secret"), other / "secret")
    hid = folders.add(store, str(other))
    folders.update(store, hid, {"family_hidden": True})
    index_once(store)
    secret_id = store.conn.execute("SELECT photo_id FROM files WHERE folder_id=? AND rel_path='secret/s.mp4'", (hid,)).fetchone()[0]
    assert small.work(store, GO) == "idle"   # 挪了位置，不重做

    auth.set_password(store, "owner-secret-1234")
    from starlette.testclient import TestClient
    built = app.build(store, Indexer(store), token=None)
    owner = TestClient(built, base_url=BASE, headers={"Origin": BASE})
    assert owner.post("/api/v1/session", json={"password": "owner-secret-1234"}).status_code == 200
    assert owner.post("/api/v1/roles", json={"name": "家人", "password": "family-readonly-5678", "can": []}).status_code == 201
    fam = TestClient(built, base_url=BASE, headers={"Origin": BASE})
    assert fam.post("/api/v1/session", json={"password": "family-readonly-5678"}).status_code == 200

    assert owner.get(f"/api/v1/photos/{secret_id}/video").status_code == 200
    assert fam.get(f"/api/v1/photos/{secret_id}/video").status_code == 404
    assert fam.get(f"/api/v1/photos/{open_id}/video").status_code == 200
    fam_info = fam.get(f"/api/v1/photos/{open_id}").json()["video"]
    assert fam_info["playable"] is True and "small" not in fam_info
    for path in ("/api/v1/small-videos", f"/api/v1/small-videos/estimate?folder_id={library.folder_id}"):
        assert fam.get(path).status_code == 403
    assert fam.post("/api/v1/small-videos/clear", json={}).status_code == 403

    # 分享链接：相册里没有的视频，小视频也拿不到
    album = owner.post("/api/v1/albums", json={"title": "x", "photo_ids": [open_id]}).json()
    token = owner.post(f"/api/v1/albums/{album['id']}/shares", json={"allow_video": True}).json()["token"]
    anon = TestClient(built, base_url=BASE)
    assert anon.get(f"/api/v1/shared/{token}/photos/{open_id}/video").status_code == 200
    assert anon.get(f"/api/v1/shared/{token}/photos/{secret_id}/video").status_code == 404


def test_small_videos_are_not_in_backups_and_folder_is_untouched(library):
    _hevc(library.root / "v.mp4")
    _ready(library)
    before = sorted((p.relative_to(library.root), p.stat().st_size, p.stat().st_mtime_ns) for p in library.root.rglob("*"))
    _select(library)
    assert _drain(library.store) == ["done", "idle"]
    after = sorted((p.relative_to(library.root), p.stat().st_size, p.stat().st_mtime_ns) for p in library.root.rglob("*"))
    assert before == after   # 原视频文件夹一个字节都不写
    b = userdata.backup(library.store.cfg)
    assert b.stat().st_size < 5_000_000 and b.suffix == ".db"
