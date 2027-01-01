"""视频收进图库、扫描、封面、实况照片、分段播放、旧库升级与 MCP 的端到端测试。全部使用 ffmpeg 现场合成素材。"""
import asyncio
import json
import os
import random
import sqlite3
import struct
import subprocess
import threading
import time
from pathlib import Path

import pytest
from PIL import Image

from pinejay import folders, indexer, mcp_server, meta, preview, scan, similar, store as store_mod, userdata, video
from pinejay.indexer import Indexer, index_once, index_video_batch
from pinejay.store import Store, now

from .conftest import client_for, make_photo, make_program, with_config
from .test_video import NEED_FFMPEG, TOOLS, _synth_video


def _enable_ffmpeg(store: Store) -> None:
    with_config(store, ffmpeg=TOOLS.ffmpeg, ffprobe=TOOLS.ffprobe)


def _make_live_jpg(path: Path, uuid: str, taken: str = "2025-08-08T08:08:08") -> Path:
    uuid_bytes = uuid.encode("ascii") + b"\x00"
    maker = b"Apple iOS\x00\x00\x01MM" + struct.pack(">H", 1) + struct.pack(">HHII", 0x0011, 2, len(uuid_bytes), 28) + uuid_bytes
    im = Image.new("RGB", (64, 48), (90, 140, 180))
    exif = Image.Exif()
    ifd = exif.get_ifd(0x8769)
    ifd[0x9003] = taken.replace("-", ":").replace("T", " ")
    ifd[0x927C] = maker
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, "JPEG", exif=exif)
    return path


def test_v7_database_upgrades_in_place_to_v8_without_losing_vision(tmp_path):
    cfg = store_mod.Store.__init__  # 仅确认符号存在
    assert cfg is not None
    from pinejay import config
    c = config.Config(data_dir=tmp_path / "data", workers=0)
    c.data_dir.mkdir(parents=True, exist_ok=True)

    # 先按旧版 7 的结构手工建 library.db 并写入已有照片和看图结果
    conn = sqlite3.connect(c.library_db)
    conn.executescript("""
        PRAGMA user_version = 7;
        CREATE TABLE contents(id INTEGER PRIMARY KEY, fingerprint TEXT NOT NULL UNIQUE, added_at TEXT NOT NULL, gone_at TEXT,
          width INTEGER, height INTEGER, preview_edge INTEGER, preview_source TEXT, preview_sha TEXT, color TEXT, look BLOB, sharp REAL);
        CREATE TABLE photos(id INTEGER PRIMARY KEY AUTOINCREMENT, folder_id INTEGER NOT NULL, dir TEXT NOT NULL, stem TEXT NOT NULL,
          meta_file_id INTEGER, preview_file_id INTEGER, content_id INTEGER, formats TEXT NOT NULL DEFAULT '', has_raw INTEGER NOT NULL DEFAULT 0,
          added_at TEXT NOT NULL, taken_at TEXT NOT NULL, taken_src TEXT NOT NULL, description TEXT, copy_of INTEGER, like_of INTEGER, like_kind TEXT,
          UNIQUE(folder_id, dir, stem));
        CREATE TABLE files(id INTEGER PRIMARY KEY, folder_id INTEGER NOT NULL, rel_path TEXT NOT NULL, dir TEXT NOT NULL, name TEXT NOT NULL,
          ext TEXT NOT NULL, kind TEXT NOT NULL, size INTEGER NOT NULL, mtime REAL NOT NULL, content_id INTEGER, photo_id INTEGER, role TEXT,
          UNIQUE(folder_id, rel_path));
        CREATE TABLE meta(photo_id INTEGER PRIMARY KEY, sig TEXT NOT NULL, reader TEXT NOT NULL, auto_at TEXT NOT NULL, auto_src TEXT NOT NULL,
          camera_at TEXT, utc_at TEXT, utc_offset TEXT, gps_time TEXT, make TEXT, model TEXT, lens TEXT, focal_mm REAL, focal35_mm REAL,
          fnumber REAL, exposure_s REAL, iso INTEGER, ev_comp REAL, width INTEGER, height INTEGER, orientation INTEGER, gps_lat REAL, gps_lon REAL,
          gps_alt REAL, sensor TEXT, picture_style TEXT, flash TEXT, white_balance TEXT, rating INTEGER);
        CREATE TABLE vision(content_id INTEGER PRIMARY KEY, model TEXT NOT NULL, prompt_ver TEXT NOT NULL, created_at TEXT NOT NULL,
          description TEXT, keywords TEXT, subjects TEXT, scene TEXT, people TEXT, faces_identifiable INTEGER, sensitive_text INTEGER,
          time_of_day TEXT, weather TEXT, lighting TEXT, color_mood TEXT, colors TEXT, traits TEXT, defects TEXT, aesthetic INTEGER, search_text TEXT, raw TEXT);
        CREATE TABLE places(photo_id INTEGER PRIMARY KEY, source TEXT NOT NULL, lat REAL, lon REAL, country TEXT, province TEXT, city TEXT,
          name_inferred INTEGER NOT NULL DEFAULT 0, ref TEXT, gap_s INTEGER);
        CREATE TABLE texts(photo_id INTEGER PRIMARY KEY, text TEXT NOT NULL);
        CREATE TABLE geo_days(day TEXT PRIMARY KEY, status TEXT NOT NULL, shots INTEGER NOT NULL, attempts INTEGER NOT NULL, model TEXT NOT NULL,
          prompt_ver TEXT NOT NULL, created_at TEXT NOT NULL, country TEXT, province TEXT, city TEXT, lat REAL, lon REAL, raw TEXT);
        CREATE TABLE errors(photo_id INTEGER NOT NULL, stage TEXT NOT NULL, attempts INTEGER NOT NULL, message TEXT, updated_at TEXT, PRIMARY KEY(photo_id, stage));
        CREATE TABLE folder_state(folder_id INTEGER PRIMARY KEY, status TEXT NOT NULL, message TEXT, files INTEGER, scanned_at TEXT);
        CREATE TABLE state(key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE embeddings(content_id INTEGER NOT NULL, model TEXT NOT NULL, vec BLOB NOT NULL, PRIMARY KEY(content_id, model));
        CREATE TABLE adjustments(content_id INTEGER PRIMARY KEY, engine TEXT NOT NULL, created_at TEXT NOT NULL, changed INTEGER NOT NULL,
          width INTEGER, height INTEGER, recipe TEXT NOT NULL, notes TEXT NOT NULL, color TEXT);
        CREATE TABLE faces(id INTEGER PRIMARY KEY AUTOINCREMENT, content_id INTEGER NOT NULL, x REAL NOT NULL, y REAL NOT NULL, w REAL NOT NULL,
          h REAL NOT NULL, score REAL NOT NULL, vec BLOB NOT NULL, person_id INTEGER);
        CREATE TABLE face_scans(content_id INTEGER PRIMARY KEY, model TEXT NOT NULL);
        INSERT INTO contents(id, fingerprint, added_at, width, height, preview_edge) VALUES(1, 'fp1', '2025-01-01T00:00:00+08:00', 100, 100, 1600);
        INSERT INTO photos(id, folder_id, dir, stem, content_id, formats, has_raw, added_at, taken_at, taken_src)
          VALUES(1, 1, '', 'old', 1, 'jpg', 0, '2025-01-01T00:00:00+08:00', '2025-01-01T10:00:00', 'camera');
        INSERT INTO vision(content_id, model, prompt_ver, created_at, description) VALUES(1, 'm', 'v1', '2025-01-01T00:00:00+08:00', '保留的看图结果');
    """)
    conn.close()

    st = Store(c)
    try:
        assert st.conn.execute("PRAGMA user_version").fetchone()[0] == store_mod.LIBRARY_VERSION
        assert st.conn.execute("SELECT is_video, tucked FROM photos WHERE id=1").fetchone()[:] == (0, 0)
        assert st.conn.execute("SELECT description FROM vision WHERE content_id=1").fetchone()[0] == "保留的看图结果"
        assert st.conn.execute("SELECT COUNT(*) FROM videos").fetchone()[0] == 0
    finally:
        st.close()


def test_scan_group_files_keeps_photo_grouping_and_separates_same_stem_video():
    g = scan.group_files([
        "d/IMG_0001.JPG", "d/IMG_0001.ARW", "d/IMG_0001-已增强-降噪.dng",
        "d/IMG_0001.MP4", "d/IMG_0001.SRT", "d/IMG_0001.LRF", "d/IMG_0001.THM",
        "d/GX010002.MP4", "d/GL010002.LRV",
        "d/ORPHAN.SRT", "d/ORPHAN.LRF", "d/ORPHAN.THM",
    ])
    # 照片分组与之前完全一致
    assert g["d/IMG_0001.JPG"] == (("d", "img_0001"), "primary")
    assert g["d/IMG_0001.ARW"] == (("d", "img_0001"), "primary")
    assert g["d/IMG_0001-已增强-降噪.dng"] == (("d", "img_0001"), "derivative")
    # 同名视频用完整文件名折小写，不与照片撞键
    assert g["d/IMG_0001.MP4"] == (("d", "img_0001.mp4"), "primary")
    assert g["d/IMG_0001.SRT"] == (("d", "img_0001.mp4"), "companion")
    assert g["d/IMG_0001.LRF"] == (("d", "img_0001.mp4"), "companion")
    assert g["d/IMG_0001.THM"] == (("d", "img_0001.mp4"), "companion")
    assert g["d/GL010002.LRV"] == (("d", "gx010002.mp4"), "companion")
    # 没有主人的配套文件不收
    assert "d/ORPHAN.SRT" not in g and "d/ORPHAN.LRF" not in g and "d/ORPHAN.THM" not in g


@NEED_FFMPEG
def test_mixed_folder_companions_filters_streaming_and_mcp(library):
    _enable_ffmpeg(library.store)
    # 1. 普通照片 + 同名视频 + 孤立配套文件
    make_photo(library.root / "trip/IMG_0001.jpg", seed=1, taken="2024-06-01T10:00:00", gps=(30.25, 120.17))
    # 带小副本和 SRT/THM 的不可直接播原片（10bit HEVC HDR + 720p H.264 LRF）
    _synth_video(library.root / "trip/DJI_0001.MP4", duration=2.0, size="160x90", hdr="pq", audio=None)
    _synth_video(library.root / "trip/DJI_0001.LRF", duration=2.0, size="160x90", color="yellow", audio="aac")
    (library.root / "trip/DJI_0001.SRT").write_text(
        "1\n00:00:00,000 --> 00:00:01,000\n<font>FrameCnt: 1\n2024-06-01 12:30:00.000\n"
        "[latitude: 30.250000] [longitude: 120.170000] [abs_alt: 12.0]</font>\n",
        encoding="utf-8",
    )
    Image.new("RGB", (80, 60), (20, 200, 40)).save(library.root / "trip/DJI_0001.THM", "JPEG")
    # 无小副本但可直接播的原片（带相机机型和 UTC 时间）
    _synth_video(
        library.root / "clip/direct.mp4", duration=1.5, size="160x90", color="red", audio="aac",
        metadata={"creation_time": "2024-06-02T04:00:00Z", "make": "ACME", "model": "Cam-V"},
        extra_args=["-movflags", "use_metadata_tags"],
    )
    # 无小副本且不可自动播的原片（10bit HEVC HDR MP4，无时间 -> 应走文件夹日期，但支持原片点播）
    _synth_video(library.root / "2023-07-04/raw_hdr.mp4", duration=1.5, size="160x90", hdr="pq", audio=None)
    # 非 MP4/MOV 容器的不可播视频（AVI）：original 必须为 null
    _synth_video(library.root / "2023-07-05/old_clip.avi", duration=1.5, size="160x90", codec="mpeg4", audio=None)
    # 无主配套文件：不收、不报错
    (library.root / "trip/ORPHAN.SRT").write_text("orphan", encoding="utf-8")
    (library.root / "trip/ORPHAN.LRF").write_bytes(b"orphan")

    library.index()
    assert library.store.conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    # 孤立配套文件未入库；原片和 LRF 小副本都记进了 videos 表
    assert {r[0] for r in library.store.conn.execute("SELECT rel_path FROM files")} == {
        "trip/IMG_0001.jpg", "trip/DJI_0001.MP4", "trip/DJI_0001.LRF", "trip/DJI_0001.SRT", "trip/DJI_0001.THM",
        "clip/direct.mp4", "2023-07-04/raw_hdr.mp4", "2023-07-05/old_clip.avi",
    }
    assert library.store.conn.execute("SELECT COUNT(*) FROM videos").fetchone()[0] == 5  # 4 原片 + 1 LRF

    with client_for(library.store) as c:
        # 概况统计
        lib_info = c.get("/api/v1/library").json()
        assert lib_info["photos"] == 5 and lib_info["videos"] == 4

        # 列表返回 video 字段；照片为 null，视频含 duration/width/height/fps/codec/hdr/playable/parts/original
        all_items = c.get("/api/v1/photos").json()
        assert all_items["total"] == 5 and all_items["has_videos"] is True
        by_id = {p["id"]: p for p in all_items["photos"]}
        photo_id = library.id("trip/IMG_0001.jpg")
        dji_id = library.id("trip/DJI_0001.MP4")
        direct_id = library.id("clip/direct.mp4")
        hdr_id = library.id("2023-07-04/raw_hdr.mp4")
        avi_id = library.id("2023-07-05/old_clip.avi")

        assert by_id[photo_id]["video"] is None
        assert by_id[dji_id]["video"]["playable"] is True
        assert by_id[dji_id]["video"]["hdr"] == "pq"
        assert by_id[dji_id]["video"]["parts"][0]["url"] == f"/api/v1/photos/{dji_id}/video?part=0"
        assert by_id[dji_id]["video"]["original"]["size"] == (library.root / "trip/DJI_0001.MP4").stat().st_size
        assert by_id[dji_id]["taken"] == {"at": "2024-06-01T12:30:00", "source": "camera", "inferred": False}
        assert by_id[direct_id]["video"]["playable"] is True
        assert by_id[direct_id]["taken"]["source"] == "zone" and by_id[direct_id]["taken"]["inferred"] is True
        assert by_id[hdr_id]["video"]["playable"] is False and by_id[hdr_id]["video"]["parts"] == []
        assert by_id[hdr_id]["video"]["original"]["size"] == (library.root / "2023-07-04/raw_hdr.mp4").stat().st_size
        assert by_id[hdr_id]["video"]["original"]["parts"][0]["url"] == f"/api/v1/photos/{hdr_id}/video?part=0&source=original"
        assert by_id[hdr_id]["taken"] == {"at": "2023-07-04T00:00:00", "source": "folder", "inferred": True}
        assert by_id[avi_id]["video"]["playable"] is False and by_id[avi_id]["video"]["parts"] == []
        assert by_id[avi_id]["video"]["original"] is None

        # 三档预览图（320 WebP / 480 WebP / 1600 AVIF）与平均色全部生成
        assert by_id[dji_id]["small_url"] and by_id[dji_id]["thumb_url"] and by_id[dji_id]["preview_url"] and by_id[dji_id]["color"]
        assert c.get(by_id[dji_id]["thumb_url"]).status_code == 200

        # media=photo|video 筛选口径在列表、时间线、地图、文件夹子目录上一致
        only_photos = c.get("/api/v1/photos?media=photo").json()
        only_videos = c.get("/api/v1/photos?media=video").json()
        assert only_photos["total"] == 1 and only_photos["has_videos"] is False and only_photos["photos"][0]["id"] == photo_id
        assert only_videos["total"] == 4 and only_videos["has_videos"] is True
        assert c.get("/api/v1/photos/timeline?media=photo").json()["total"] == 1
        assert c.get("/api/v1/photos/timeline?media=video").json()["total"] == 4
        assert c.get("/api/v1/photos/timeline?media=photo").json()["has_videos"] is False
        assert c.get("/api/v1/photos/timeline?media=video").json()["has_videos"] is True
        assert c.get("/api/v1/photos/map?media=video").json()["total"] == 4
        assert c.get(f"/api/v1/folders/{library.folder_id}/children?media=photo").json()["photos"] == 1
        assert c.get(f"/api/v1/folders/{library.folder_id}/children?media=video").json()["photos"] == 4
        assert c.get("/api/v1/photos?media=audio").status_code == 400

        # 播放流：优先小副本（Content-Type: video/mp4），支持 Range / 416 / ETag 304
        lrf_bytes = (library.root / "trip/DJI_0001.LRF").read_bytes()
        r_vid = c.get(f"/api/v1/photos/{dji_id}/video?part=0")
        assert r_vid.status_code == 200 and r_vid.headers["content-type"] == "video/mp4" and r_vid.content == lrf_bytes
        r_304 = c.get(f"/api/v1/photos/{dji_id}/video?part=0", headers={"If-None-Match": r_vid.headers["etag"]})
        assert r_304.status_code == 304
        r_206 = c.get(f"/api/v1/photos/{dji_id}/video?part=0", headers={"Range": "bytes=0-99"})
        assert r_206.status_code == 206 and len(r_206.content) == 100 and r_206.content == lrf_bytes[:100]
        assert c.get(f"/api/v1/photos/{dji_id}/video?part=0", headers={"Range": "bytes=99999999-"}).status_code == 416

        # 无小副本但能直接播的原片
        r_dir = c.get(f"/api/v1/photos/{direct_id}/video")
        assert r_dir.status_code == 200 and r_dir.content == (library.root / "clip/direct.mp4").read_bytes()

        # 越权符号链接返回 403，文件夹离线返回 503
        outside = library.root.parent / "secret.mp4"
        outside.write_bytes(b"secret")
        direct_path = library.root / "clip/direct.mp4"
        saved_bytes = direct_path.read_bytes()
        direct_path.unlink()
        os.symlink(outside, direct_path)
        try:
            assert c.get(f"/api/v1/photos/{direct_id}/video").status_code == 403
        finally:
            direct_path.unlink()
            direct_path.write_bytes(saved_bytes)
            library.index()
        direct_id = library.id("clip/direct.mp4")
        library.store.conn.execute("UPDATE folder_state SET status='offline' WHERE folder_id=?", (library.folder_id,))
        try:
            assert c.get(f"/api/v1/photos/{direct_id}/video").status_code == 503
        finally:
            library.store.conn.execute("UPDATE folder_state SET status='online' WHERE folder_id=?", (library.folder_id,))

        # 放不了自动播的视频：默认 404 not_playable；MP4/MOV 传 source=original 可分段播原片；AVI 传 source=original 仍 404；非法 source 400
        assert c.get(f"/api/v1/photos/{hdr_id}/video").status_code == 404
        assert c.get(f"/api/v1/photos/{hdr_id}/video").json()["error"]["code"] == "not_playable"
        hdr_bytes = (library.root / "2023-07-04/raw_hdr.mp4").read_bytes()
        r_orig = c.get(f"/api/v1/photos/{hdr_id}/video?part=0&source=original")
        assert r_orig.status_code == 200 and r_orig.headers["content-type"] == "video/mp4" and r_orig.content == hdr_bytes
        r_orig_206 = c.get(f"/api/v1/photos/{hdr_id}/video?part=0&source=original", headers={"Range": "bytes=0-63"})
        assert r_orig_206.status_code == 206 and r_orig_206.content == hdr_bytes[:64]
        assert c.get(f"/api/v1/photos/{avi_id}/video").json()["error"]["code"] == "not_playable"
        assert c.get(f"/api/v1/photos/{avi_id}/video?source=original").json()["error"]["code"] == "not_playable"
        assert c.get(f"/api/v1/photos/{hdr_id}/video?source=bad").status_code == 400
        assert c.get(f"/api/v1/photos/{photo_id}/video").json()["error"]["code"] == "not_playable"

        # 按文件夹看：根目录与子目录返回 has_videos、视频可当封面、sort=name 正常列出视频；视频文件的编辑接口返回空
        f_list = c.get("/api/v1/folders").json()["folders"]
        assert f_list[0]["has_videos"] is True and f_list[0]["cover_thumb_url"]
        assert c.get(f_list[0]["cover_thumb_url"]).status_code == 200
        tree = c.get(f"/api/v1/folders/{library.folder_id}/children").json()
        assert tree["has_videos"] is True and tree["photos"] == 5
        children_by_name = {ch["name"]: ch for ch in tree["children"]}
        assert children_by_name["clip"]["has_videos"] is True and children_by_name["clip"]["cover_photo_id"] == direct_id
        assert children_by_name["clip"]["cover_thumb_url"] and c.get(children_by_name["clip"]["cover_thumb_url"]).status_code == 200
        assert children_by_name["trip"]["has_videos"] is True and children_by_name["trip"]["photos"] == 2
        by_name = c.get(f"/api/v1/photos?folder_id={library.folder_id}&dir=trip&include_subfolders=false&sort=name").json()
        assert by_name["total"] == 2 and by_name["has_videos"] is True
        assert [p["id"] for p in by_name["photos"]] == [dji_id, photo_id]
        vid_file_id = library.store.conn.execute("SELECT id FROM files WHERE photo_id=? AND kind='video' LIMIT 1", (direct_id,)).fetchone()[0]
        edit_res = c.get(f"/api/v1/files/{vid_file_id}/edit")
        assert edit_res.status_code == 200
        assert edit_res.json()["version"] == 0 and edit_res.json()["state"] is None and edit_res.json()["summary"] is None

        # 相机时间校正对视频同样管用
        make_photo(library.root / "other/same_cam.jpg", seed=9, taken="2024-06-03T12:00:00", make="ACME", model="Cam-V")
        library.index()
        tree2 = c.get(f"/api/v1/folders/{library.folder_id}/children").json()
        assert {ch["name"]: ch["has_videos"] for ch in tree2["children"]}["other"] is False
        scopes = c.get(f"/api/v1/photos/{direct_id}/clock").json()["scopes"]
        assert any(s["scope"] == "camera" and s["photos"] == 2 for s in scopes)
        fixed = c.post(f"/api/v1/photos/{direct_id}/clock", json={"taken_at": "2024-06-02T15:00:00", "scope": "camera"}).json()
        assert fixed["taken"]["source"] == "clock" and fixed["taken"]["at"] == "2024-06-02T15:00:00"

        # MCP 返回标明视频和时长，且支持 media 筛选
        endpoint, lifespan = mcp_server.build(library.store, Indexer(library.store))
        async def call_mcp(tool_name, args):
            import httpx
            async with lifespan():
                transport = httpx.ASGITransport(app=endpoint)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as hc:
                    resp = await hc.post(
                        "/mcp",
                        headers={"Accept": "application/json, text/event-stream"},
                        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool_name, "arguments": args}},
                    )
                    return resp.json()["result"]["content"]
        mcp_res = asyncio.run(call_mcp("search_photos", {"media": "video", "contact_sheet": False}))
        mcp_data = json.loads(mcp_res[0]["text"])
        assert mcp_data["total"] == 4
        assert all(p["video"] is not None and p["video"]["duration"] > 0 and "original" not in p["video"] for p in mcp_data["photos"])


@NEED_FFMPEG
def test_dji_split_segments_play_and_download_in_order(library, monkeypatch):
    _enable_ffmpeg(library.store)
    monkeypatch.setattr(video, "SPLIT_MIN_BYTES", 1)
    _synth_video(library.root / "DJI_0045_001.MP4", duration=1.5, size="160x90", color="red", audio="aac")
    _synth_video(library.root / "DJI_0045_001.LRF", duration=1.5, size="160x90", color="red", audio="aac")
    _synth_video(library.root / "DJI_0045_002.MP4", duration=2.0, size="160x90", color="blue", audio="aac")
    _synth_video(library.root / "DJI_0045_002.LRF", duration=2.0, size="160x90", color="blue", audio="aac")
    library.index()

    with client_for(library.store) as c:
        items = c.get("/api/v1/photos").json()["photos"]
        assert len(items) == 1
        vid = items[0]
        assert vid["video"]["playable"] is True
        assert len(vid["video"]["parts"]) == 2
        assert vid["video"]["duration"] == pytest.approx(3.5, abs=0.4)
        assert [p["url"] for p in vid["video"]["parts"]] == [
            f"/api/v1/photos/{vid['id']}/video?part=0",
            f"/api/v1/photos/{vid['id']}/video?part=1",
        ]
        # 详情的 files 列出切段的每一段原文件
        detail = c.get(f"/api/v1/photos/{vid['id']}").json()
        orig_videos = [f for f in detail["files"] if f["kind"] == "video"]
        assert [f["rel_path"] for f in orig_videos] == ["DJI_0045_001.MP4", "DJI_0045_002.MP4"]
        # 分别播放两段与越界检查
        assert c.get(f"/api/v1/photos/{vid['id']}/video?part=0").content == (library.root / "DJI_0045_001.LRF").read_bytes()
        assert c.get(f"/api/v1/photos/{vid['id']}/video?part=1").content == (library.root / "DJI_0045_002.LRF").read_bytes()
        assert c.get(f"/api/v1/photos/{vid['id']}/video?part=2").json()["error"]["code"] == "not_playable"


@NEED_FFMPEG
def test_live_photo_pairing_and_videos_excluded_from_bursts(library):
    _enable_ffmpeg(library.store)
    # 实况照片对：content.identifier 匹配
    _make_live_jpg(library.root / "IMG_0001.JPG", "LIVE-PAIR-1")
    _synth_video(
        library.root / "IMG_0001.MOV", duration=1.5, size="160x90", audio=None,
        metadata={"com.apple.quicktime.content.identifier": "LIVE-PAIR-1", "com.apple.quicktime.creationdate": "2025-08-08T08:08:08+0800"},
        extra_args=["-movflags", "use_metadata_tags"],
    )
    # 同名但 identifier 不同：不是实况，两条都要单独显示
    _make_live_jpg(library.root / "IMG_0002.JPG", "LIVE-A")
    _synth_video(
        library.root / "IMG_0002.MOV", duration=1.5, size="160x90", audio=None,
        metadata={"com.apple.quicktime.content.identifier": "LIVE-B", "com.apple.quicktime.creationdate": "2025-08-08T08:08:08+0800"},
        extra_args=["-movflags", "use_metadata_tags"],
    )
    # 4 条连着拍的相同画面视频：绝不能被 similar 当成连拍收起来
    for i in range(4):
        _synth_video(
            library.root / f"V_{i}.MP4", duration=1.0, size="160x90", color="green", audio=None,
            metadata={"make": "ACME", "model": "Cam-1", "creation_time": f"2025-09-01T10:00:0{i}Z"},
        )
    library.index()

    photo1, mov1 = library.id("IMG_0001.JPG"), library.id("IMG_0001.MOV")
    mov2 = library.id("IMG_0002.MOV")
    row1 = library.store.conn.execute("SELECT like_of, like_kind FROM photos WHERE id=?", (mov1,)).fetchone()
    assert tuple(row1) == (photo1, "live")
    assert library.store.conn.execute("SELECT like_of FROM photos WHERE id=?", (mov2,)).fetchone()[0] is None
    # 视频不会被收进连拍
    for i in range(4):
        vid_id = library.id(f"V_{i}.MP4")
        assert library.store.conn.execute("SELECT like_of FROM photos WHERE id=?", (vid_id,)).fetchone()[0] is None

    with client_for(library.store) as c:
        shown_ids = {p["id"] for p in c.get("/api/v1/photos").json()["photos"]}
        assert photo1 in shown_ids and mov1 not in shown_ids and mov2 in shown_ids
        # 文件夹视图照实列出全部
        folder_ids = {p["id"] for p in c.get(f"/api/v1/photos?folder_id={library.folder_id}").json()["photos"]}
        assert mov1 in folder_ids
        # 关掉相似归拢后，实况照片仍保持归拢
        c.patch("/api/v1/settings", json={"group_similar": False})
        similar.refresh(library.store)
        assert tuple(library.store.conn.execute("SELECT like_of, like_kind FROM photos WHERE id=?", (mov1,)).fetchone()) == (photo1, "live")


@NEED_FFMPEG
def test_missing_ffmpeg_skips_new_videos_and_never_deletes_existing(library):
    make_photo(library.root / "a.jpg", seed=1)
    _synth_video(library.root / "v1.mp4", duration=1.0, size="160x90", audio=None)
    _synth_video(library.root / "v2.mp4", duration=1.0, size="160x90", audio=None)

    # 1. 没有 ffmpeg：不收新视频，文件夹状态写明数量
    library.index()
    assert library.store.conn.execute("SELECT COUNT(*) FROM photos").fetchone()[0] == 1
    st = library.store.conn.execute("SELECT status, message FROM folder_state WHERE folder_id=?", (library.folder_id,)).fetchone()
    assert st["status"] == "online" and st["message"] == "有 2 个视频没有收录，因为没有找到 ffmpeg"

    # 2. 装上 ffmpeg 后自动收进来，提示消失
    _enable_ffmpeg(library.store)
    library.index()
    assert library.store.conn.execute("SELECT COUNT(*) FROM photos WHERE is_video=1").fetchone()[0] == 2
    assert library.store.conn.execute("SELECT message FROM folder_state WHERE folder_id=?", (library.folder_id,)).fetchone()[0] is None

    # 3. ffmpeg 后来消失：已收录的 2 个视频不能当成删除；再新放 1 个视频时只跳过新的
    with_config(library.store, ffmpeg=None, ffprobe=None)
    _synth_video(library.root / "v3.mp4", duration=1.0, size="160x90", audio=None)
    library.index()
    assert library.store.conn.execute("SELECT COUNT(*) FROM photos WHERE is_video=1").fetchone()[0] == 2
    st2 = library.store.conn.execute("SELECT status, message FROM folder_state WHERE folder_id=?", (library.folder_id,)).fetchone()
    assert st2["status"] == "online" and st2["message"] == "有 1 个视频没有收录，因为没有找到 ffmpeg"


@NEED_FFMPEG
def test_broken_video_move_rename_and_fast_stop(library, tmp_path, monkeypatch):
    _enable_ffmpeg(library.store)
    make_photo(library.root / "ok.jpg", seed=1)
    _synth_video(library.root / "a/good.mp4", duration=1.5, size="160x90", color="blue", audio="aac")
    (library.root / "a/broken.mp4").write_bytes(b"corrupt mp4 data" * 20)
    library.index()

    # 坏视频记错误，不影响好照片和好视频；重试到 3 次停止
    good_id = library.id("a/good.mp4")
    bad_id = library.id("a/broken.mp4")
    assert library.store.conn.execute("SELECT preview_edge FROM contents WHERE id=(SELECT content_id FROM photos WHERE id=?)", (good_id,)).fetchone()[0] == 1600
    assert library.store.conn.execute("SELECT stage FROM errors WHERE photo_id=?", (bad_id,)).fetchall()
    for _ in range(4):
        library.index()
    assert all(r[0] == 3 for r in library.store.conn.execute("SELECT attempts FROM errors WHERE photo_id=?", (bad_id,)))

    # 给好视频加星并放进相册，然后改名移动：星标、相册、videos 记录和封面都保留且不重画封面
    with client_for(library.store) as c:
        c.post("/api/v1/photos/star", json={"photo_ids": [good_id], "starred": True})
        alb = c.post("/api/v1/albums", json={"title": "视频集", "photo_ids": [good_id]}).json()
        rendered = []
        orig_render = preview.render
        monkeypatch.setattr(preview, "render", lambda *a, **kw: rendered.append(a[0].name) or orig_render(*a, **kw))
        (library.root / "b").mkdir()
        os.rename(library.root / "a/good.mp4", library.root / "b/moved.mp4")
        library.index()
        assert rendered == []
        assert "b/moved.mp4" in library.starred()
        assert c.get(f"/api/v1/albums/{alb['id']}").json()["photos"] == 1
        assert library.store.conn.execute("SELECT COUNT(*) FROM videos").fetchone()[0] == 1

    # 停止时 5 秒内停下来，不留下 ffmpeg 进程，也不记为文件错误
    slow_fp = make_program(tmp_path / "slow_ffprobe", "import time; time.sleep(30)")
    with_config(library.store, ffmpeg=TOOLS.ffmpeg, ffprobe=slow_fp)
    _synth_video(library.root / "b/slow.mp4", duration=1.0, size="160x90", audio=None)
    stop = threading.Event()
    threading.Timer(0.4, stop.set).start()
    t0 = time.monotonic()
    res = index_once(library.store, stop=stop)
    elapsed = time.monotonic() - t0
    assert res["stopped"] is True and elapsed < 4.0
    slow_id = library.id("b/slow.mp4")
    assert library.store.conn.execute("SELECT COUNT(*) FROM errors WHERE photo_id=?", (slow_id,)).fetchone()[0] == 0


@NEED_FFMPEG
def test_live_photo_second_pass_opens_zero_files_and_backfills_only_mov_siblings(library, monkeypatch):
    _enable_ffmpeg(library.store)
    _make_live_jpg(library.root / "IMG_0001.JPG", "LIVE-PAIR-1")
    _synth_video(
        library.root / "IMG_0001.MOV", duration=1.5, size="160x90", audio=None,
        metadata={"com.apple.quicktime.content.identifier": "LIVE-PAIR-1", "com.apple.quicktime.creationdate": "2025-08-08T08:08:08+0800"},
        extra_args=["-movflags", "use_metadata_tags"],
    )
    make_photo(library.root / "IMG_0009.JPG", seed=5, taken="2025-08-08T09:00:00")
    library.index()

    photo1, mov1 = library.id("IMG_0001.JPG"), library.id("IMG_0001.MOV")
    photo9 = library.id("IMG_0009.JPG")
    assert library.store.conn.execute("SELECT apple_id FROM meta WHERE photo_id=?", (photo1,)).fetchone()[0] == "LIVE-PAIR-1"
    assert library.store.conn.execute("SELECT apple_id FROM meta WHERE photo_id=?", (photo9,)).fetchone()[0] == ""
    assert tuple(library.store.conn.execute("SELECT like_of, like_kind FROM photos WHERE id=?", (mov1,)).fetchone()) == (photo1, "live")

    # 第二次整理与实况刷新：绝不打开任何照片原文件读取苹果编号
    opened = []
    orig_read_id = video.read_apple_content_id
    orig_read_basic = meta.read_basic
    monkeypatch.setattr(video, "read_apple_content_id", lambda p: opened.append(("cid", Path(p).name)) or orig_read_id(p))
    monkeypatch.setattr(meta, "read_basic", lambda p: opened.append(("basic", Path(p).name)) or orig_read_basic(p))
    library.index()
    similar.refresh(library.store)
    assert opened == []
    assert tuple(library.store.conn.execute("SELECT like_of, like_kind FROM photos WHERE id=?", (mov1,)).fetchone()) == (photo1, "live")

    # 模拟旧库升级后 apple_id 为 NULL：只给旁边有同名 MOV 的照片补读一次，其他照片完全不碰
    with library.store.tx() as c:
        c.execute("UPDATE meta SET apple_id=NULL WHERE photo_id IN (?, ?)", (photo1, photo9))
    library.index()
    assert [name for kind, name in opened if kind == "basic"] == ["IMG_0001.JPG"]
    assert library.store.conn.execute("SELECT apple_id FROM meta WHERE photo_id=?", (photo1,)).fetchone()[0] == "LIVE-PAIR-1"
    assert library.store.conn.execute("SELECT apple_id FROM meta WHERE photo_id=?", (photo9,)).fetchone()[0] is None
    assert tuple(library.store.conn.execute("SELECT like_of, like_kind FROM photos WHERE id=?", (mov1,)).fetchone()) == (photo1, "live")

    # 补读完成后再次整理：同样 0 次打开文件
    opened.clear()
    library.index()
    assert opened == []


@NEED_FFMPEG
def test_new_photo_discovered_quickly_while_slow_videos_index(library, tmp_path, monkeypatch):
    # 模拟慢速视频信息读取（每条 0.65 秒）和短批时长，验证：
    # 1) 两个视频文件夹先一起扫出并写上完成时间，不等视频做完；
    # 2) 视频做到一半时放进新照片，30 秒内（这里几秒内）就能看到；
    # 3) 自动扫描到点时也会在当前视频批结束后立刻去扫新照片。
    slow_probe = make_program(
        tmp_path / "slow_probe",
        f"import subprocess, sys, time\ntime.sleep(0.65)\nsys.exit(subprocess.call([{TOOLS.ffprobe!r}, *sys.argv[1:]]))",
    )
    with_config(library.store, ffmpeg=TOOLS.ffmpeg, ffprobe=slow_probe)
    monkeypatch.setattr(indexer, "VIDEO_BATCH_SECONDS", 1.2)
    monkeypatch.setattr(meta, "VIDEO_WORKERS", 1)
    monkeypatch.setattr(preview, "VIDEO_WORKERS", 1)

    folder2 = tmp_path / "more_videos"
    folder2.mkdir()
    fid2 = folders.add(library.store, str(folder2), "第二批视频")
    colors = ("red", "green", "blue", "yellow", "orange", "purple", "cyan", "magenta", "pink", "brown")
    for i, color in enumerate(colors):
        _synth_video(library.root / f"v_{i:02d}.mp4", duration=1.0, size="160x90", color=color, audio=None)
    _synth_video(folder2 / "extra.mp4", duration=1.0, size="160x90", color="teal", audio=None)
    total_videos = len(colors) + 1

    idx = Indexer(library.store)
    idx.start()
    try:
        # 1) 两个文件夹很快都变成 online，第一轮完成时间已写上，running 已为 False 而 video.running 为 True
        deadline = time.monotonic() + 8.0
        saw_video_running = False
        while time.monotonic() < deadline:
            st = idx.status()
            f_states = {r[0]: r[1] for r in library.store.conn.execute("SELECT folder_id, status FROM folder_state")}
            if st["video"]["running"] and not st["running"]:
                saw_video_running = True
            if st["last_finished"] and f_states.get(library.folder_id) == "online" and f_states.get(fid2) == "online" and saw_video_running:
                break
            time.sleep(0.05)
        assert idx.status()["last_finished"] is not None
        assert saw_video_running is True
        assert {r[0]: r[1] for r in library.store.conn.execute("SELECT folder_id, status FROM folder_state")} == {
            library.folder_id: "online", fid2: "online",
        }
        # 确认此时视频确实还没全部做完
        done_videos = library.store.conn.execute("SELECT COUNT(*) FROM videos").fetchone()[0]
        assert done_videos < total_videos

        # 2) 视频做到一半时放进新照片并触发扫描：几秒内就能看到并出图
        prev_last_at = idx._last_at
        make_photo(library.root / "late_photo.jpg", seed=42, taken="2025-10-01T12:00:00")
        t0 = time.monotonic()
        idx.trigger()
        found_at = None
        while time.monotonic() - t0 < 20.0:
            row = library.store.conn.execute(
                "SELECT p.id, c.preview_edge FROM photos p LEFT JOIN contents c ON c.id=p.content_id WHERE p.stem='late_photo'").fetchone()
            if row and row["preview_edge"] is not None:
                found_at = time.monotonic() - t0
                break
            time.sleep(0.1)
        assert found_at is not None and found_at < 20.0
        # preview_edge 写完时 index_once 还在跑 derive，等这一轮真正更新完 _last_at 再改它，免得后台线程马上把 year=2020 盖回去
        while idx._last_at == prev_last_at and time.monotonic() - t0 < 20.0:
            time.sleep(0.05)

        # 3) 再放一张新照片，不手动 trigger，改为让自动扫描到点：当前视频批结束后也会立刻发现它
        make_photo(library.root / "due_photo.jpg", seed=43, taken="2025-10-02T12:00:00")
        t1 = time.monotonic()
        idx._last_at = idx._last_at.replace(year=2020)
        due_found = None
        while time.monotonic() - t1 < 20.0:
            row = library.store.conn.execute(
                "SELECT p.id, c.preview_edge FROM photos p LEFT JOIN contents c ON c.id=p.content_id WHERE p.stem='due_photo'").fetchone()
            if row and row["preview_edge"] is not None:
                due_found = time.monotonic() - t1
                break
            time.sleep(0.1)
        assert due_found is not None and due_found < 20.0

        # 4) 最终全部视频都会整理完成，video.running 回到 False
        end_wait = time.monotonic() + 30.0
        while time.monotonic() < end_wait:
            st = idx.status()
            if library.store.conn.execute("SELECT COUNT(*) FROM videos").fetchone()[0] == total_videos and not st["running"] and not st["video"]["running"]:
                break
            time.sleep(0.15)
        assert library.store.conn.execute("SELECT COUNT(*) FROM videos").fetchone()[0] == total_videos
        assert idx.status()["video"]["running"] is False
    finally:
        assert idx.close(timeout=5)


@NEED_FFMPEG
def test_review1_missing_ffmpeg_unmounted_dir_with_stray_video_stays_offline(library):
    """评审 1：库里原有 15 个文件（< SUSPICIOUS_MIN），缺少 ffmpeg 且挂载点只剩 1 个未收录新视频时，必须判为离线绝不误删。"""
    _enable_ffmpeg(library.store)
    for i in range(10):
        make_photo(library.root / f"p_{i:02d}.jpg", seed=i + 1)
    for i in range(5):
        _synth_video(library.root / f"v_{i:02d}.mp4", duration=1.0, size="160x90", color=["red", "green", "blue", "yellow", "orange"][i], audio=None)
    library.index()
    assert library.store.conn.execute("SELECT COUNT(*) FROM photos").fetchone()[0] == 15

    # 模拟未挂载到位且环境缺少 ffmpeg：原有 15 个文件全不在，只躺着 1 个从未收录过的新视频
    for f in list(library.root.iterdir()):
        f.unlink()
    _synth_video(library.root / "stray_new.mp4", duration=1.0, size="160x90", color="purple", audio=None)
    with_config(library.store, ffmpeg=None, ffprobe=None)
    folder = folders.rows(library.store.conn)[0]
    res = scan.run(library.store, folder)
    assert res["status"] == "offline" and res["removed"] == 0
    assert library.store.conn.execute("SELECT COUNT(*) FROM photos").fetchone()[0] == 15


def test_review2_video_group_files_case_sensitive_and_random_invariant(library, monkeypatch):
    """评审 2：video.group_files 对每个传入视频恰好出现一次；同目录仅大小写不同的视频各自成一条且不丢星标相册。"""
    rng = random.Random(202604)
    v_exts = ("mp4", "MP4", "Mp4", "mov", "MOV", "mkv", "avi", "mts")
    c_exts = ("lrf", "LRF", "lrv", "LRV", "thm", "THM", "srt", "SRT", "xml", "XML")
    stems = ("clip", "Clip", "CLIP", "DJI_0045_001", "dji_0045_001", "DJI_0045_002", "DJI_0045", "GX010002", "C0001", "IMG_0001")
    for _ in range(80):
        names_set: set[str] = set()
        expected_videos: list[str] = []
        for _ in range(rng.randint(1, 18)):
            kind = rng.choice(("v", "v", "v", "c", "p"))
            if kind == "v":
                name = f"{rng.choice(stems)}.{rng.choice(v_exts)}"
                if name not in names_set:
                    names_set.add(name)
                    expected_videos.append(name)
            elif kind == "c":
                s = rng.choice(stems)
                ext = rng.choice(c_exts)
                if ext.lower() == "xml":
                    s = f"{s}M01"
                names_set.add(f"{s}.{ext}")
            else:
                names_set.add(f"{rng.choice(stems)}.JPG")
        names = list(names_set)
        rng.shuffle(names)
        sizes = {n: rng.choice((1000, video.SPLIT_MIN_BYTES + 10)) for n in names}
        res = video.group_files(names, sizes=sizes)
        seen = [seg for g in res["videos"] for seg in g["segments"]] + [lp["video"] for lp in res["live_photos"]]
        assert sorted(seen) == sorted(expected_videos)
        assert len(seen) == len(set(seen))

    # 模拟大小写敏感文件系统：先有 clip.mp4（加星进相册），后来同目录又拷入 clip.MP4
    _enable_ffmpeg(library.store)
    _synth_video(library.root / "clip.mp4", duration=1.0, size="160x90", color="red", audio=None)
    library.index()
    vid_id = library.id("clip.mp4")
    with client_for(library.store) as c:
        c.post("/api/v1/photos/star", json={"photo_ids": [vid_id], "starred": True})
        alb = c.post("/api/v1/albums", json={"title": "大小写视频", "photo_ids": [vid_id]}).json()

        # 通过 monkeypatch scan.walk 模拟大小写敏感盘上同时扫出 clip.mp4 与 clip.MP4
        stat1 = (library.root / "clip.mp4").stat()
        other_bytes = _synth_video(library.root.parent / "upper_clip.mp4", duration=1.0, size="160x90", color="blue", audio=None).stat()
        monkeypatch.setattr(scan, "walk", lambda root, excl: (
            [("clip.mp4", stat1.st_size, stat1.st_mtime), ("clip.MP4", other_bytes.st_size, other_bytes.st_mtime)],
            set(),
        ))
        folder = folders.rows(library.store.conn)[0]
        res = scan.run(library.store, folder)
        assert res["removed"] == 0 and res["added"] == 1
        assert library.store.conn.execute("SELECT COUNT(*) FROM photos WHERE is_video=1").fetchone()[0] == 2
        assert {r[0] for r in library.store.conn.execute("SELECT stem FROM photos WHERE is_video=1")} == {"clip.mp4", "clip.MP4"}
        assert "clip.mp4" in library.starred()
        assert c.get(f"/api/v1/albums/{alb['id']}").json()["photos"] == 1


@NEED_FFMPEG
def test_review3_live_photo_across_duplicates_and_hidden_while_mov_pending(library):
    """评审 3：跨目录存在照片副本时实况配对仍生效；照片有苹果编号而 MOV 尚未探测时先收起，读出不是一对再放出来。"""
    _enable_ffmpeg(library.store)
    # 场景 A：dir1 有原照片，dir2 有同内容照片副本 + 实况 MOV
    src = _make_live_jpg(library.root / "dir1/IMG_0001.JPG", "LIVE-DUP-1")
    (library.root / "dir2").mkdir()
    (library.root / "dir2/IMG_0001.JPG").write_bytes(src.read_bytes())
    _synth_video(
        library.root / "dir2/IMG_0001.MOV", duration=1.5, size="160x90", audio=None,
        metadata={"com.apple.quicktime.content.identifier": "LIVE-DUP-1", "com.apple.quicktime.creationdate": "2025-08-08T08:08:08+0800"},
        extra_args=["-movflags", "use_metadata_tags"],
    )
    # 场景 B：一对真假实况，在仅跑完照片阶段（MOV 未读信息）时先全部收起；读完视频信息后假实况自动放出来
    _make_live_jpg(library.root / "batch/IMG_0002.JPG", "LIVE-OK")
    _synth_video(
        library.root / "batch/IMG_0002.MOV", duration=1.5, size="160x90", color="red", audio=None,
        metadata={"com.apple.quicktime.content.identifier": "LIVE-OK", "com.apple.quicktime.creationdate": "2025-08-08T08:08:08+0800"},
        extra_args=["-movflags", "use_metadata_tags"],
    )
    _make_live_jpg(library.root / "batch/IMG_0003.JPG", "LIVE-MISMATCH-P")
    _synth_video(
        library.root / "batch/IMG_0003.MOV", duration=1.5, size="160x90", color="green", audio=None,
        metadata={"com.apple.quicktime.content.identifier": "LIVE-MISMATCH-V", "com.apple.quicktime.creationdate": "2025-08-08T08:08:08+0800"},
        extra_args=["-movflags", "use_metadata_tags"],
    )

    # 先只跑照片阶段（后台第一轮）：3 个 MOV 均尚未探测，应全部被暂收，主时间线只有 3 张照片且 has_videos=False
    index_once(library.store, include_videos=False)
    with client_for(library.store) as c:
        before = c.get("/api/v1/photos").json()
        assert before["total"] == 3 and before["has_videos"] is False

    # 再跑视频批次：读出 MOV 信息后，跨目录副本实况（IMG_0001.MOV）与真实况（IMG_0002.MOV）继续隐藏，假实况（IMG_0003.MOV）自动放出来
    while index_video_batch(library.store, threading.Event()):
        pass
    mov1 = library.id("dir2/IMG_0001.MOV")
    mov2 = library.id("batch/IMG_0002.MOV")
    mov3 = library.id("batch/IMG_0003.MOV")
    p1_kept = library.store.conn.execute("SELECT id FROM photos WHERE stem='img_0001' AND copy_of IS NULL").fetchone()[0]
    assert tuple(library.store.conn.execute("SELECT like_of, like_kind FROM photos WHERE id=?", (mov1,)).fetchone()) == (p1_kept, "live")
    assert library.store.conn.execute("SELECT like_kind FROM photos WHERE id=?", (mov2,)).fetchone()[0] == "live"
    assert library.store.conn.execute("SELECT like_of FROM photos WHERE id=?", (mov3,)).fetchone()[0] is None
    with client_for(library.store) as c:
        after = c.get("/api/v1/photos").json()
        assert after["total"] == 4 and after["has_videos"] is True
        assert mov3 in {p["id"] for p in after["photos"]}


@NEED_FFMPEG
def test_review5_sidecar_error_isolation_total_timeout_wake_yield_and_stop_skips_derive(library, tmp_path, monkeypatch):
    """评审 5：无权限附属文件不卡死队列、单文件总超时 20s、wake 立刻打断 ffmpeg 且不记错误、停止时不跑 relink/derive。"""
    _enable_ffmpeg(library.store)
    # A. 较早的好视频 + 较新的带无权限 .srt 的视频 -> 两条视频都应成功读出信息并出封面
    _synth_video(library.root / "2024-01-01/good.mp4", duration=1.2, size="160x90", color="red", audio=None)
    _synth_video(library.root / "2025-01-01/clip.mp4", duration=1.2, size="160x90", color="blue", audio=None)
    bad_srt = library.root / "2025-01-01/clip.srt"
    bad_srt.write_text("1\n00:00:00,000 --> 00:00:01,000\n2025-01-01 10:00:00\n", encoding="utf-8")
    os.chmod(bad_srt, 0o000)
    try:
        index_once(library.store, include_videos=False)
        while index_video_batch(library.store, threading.Event()):
            pass
        assert library.store.conn.execute("SELECT COUNT(*) FROM videos").fetchone()[0] == 2
        assert library.store.conn.execute("SELECT COUNT(*) FROM contents WHERE preview_edge IS NOT NULL").fetchone()[0] == 2
    finally:
        os.chmod(bad_srt, 0o644)

    # A2. 单个视频在 probe 抛非 VideoError 异常时只记在它头上，同批其余视频照常完成
    _synth_video(library.root / "2025-02-01/boom.mp4", duration=1.0, size="160x90", color="yellow", audio=None)
    _synth_video(library.root / "2025-02-01/ok2.mp4", duration=1.0, size="160x90", color="green", audio=None)
    orig_probe = video.probe

    def flaky_probe(p, *a, **kw):
        if Path(p).name == "boom.mp4":
            raise RuntimeError("unexpected boom")
        return orig_probe(p, *a, **kw)

    monkeypatch.setattr(video, "probe", flaky_probe)
    index_once(library.store, include_videos=False)
    while index_video_batch(library.store, threading.Event()):
        pass
    monkeypatch.setattr(video, "probe", orig_probe)
    boom_id, ok2_id = library.id("2025-02-01/boom.mp4"), library.id("2025-02-01/ok2.mp4")
    assert library.store.conn.execute("SELECT COUNT(*) FROM errors WHERE photo_id=? AND stage='meta'", (boom_id,)).fetchone()[0] == 1
    assert library.store.conn.execute("SELECT COUNT(*) FROM errors WHERE photo_id=?", (ok2_id,)).fetchone()[0] == 0
    assert library.store.conn.execute("SELECT preview_edge FROM contents WHERE id=(SELECT content_id FROM photos WHERE id=?)", (ok2_id,)).fetchone()[0] == 1600

    # B1. 单文件从头到尾共享总超时（黑屏视频多次抽帧叠加也不超过总超时）
    black = _synth_video(tmp_path / "black.mp4", duration=3.0, size="160x90", color="black", audio=None)
    slow_ffmpeg = make_program(
        tmp_path / "slow_ffmpeg",
        f"import subprocess, sys, time\ntime.sleep(0.55)\nsys.exit(subprocess.call([{TOOLS.ffmpeg!r}, *sys.argv[1:]]))",
    )
    t0 = time.monotonic()
    with pytest.raises(video.VideoError) as exc_info:
        video.extract_cover(black, tools=video.Tools(slow_ffmpeg, TOOLS.ffprobe, "test", "ready", ()), timeout=0.9)
    assert exc_info.value.code == "timeout"
    assert time.monotonic() - t0 < 2.0

    # B2. wake 置位时正在跑的 ffmpeg 立刻停下让路、不记错误；且收到 stop 时不跑 relink 和 derive
    _synth_video(library.root / "2025-03-01/yield_me.mp4", duration=1.0, size="160x90", color="orange", audio=None)
    index_once(library.store, include_videos=False)
    hang_probe = make_program(tmp_path / "hang_probe", "import time; time.sleep(20)")
    with_config(library.store, ffmpeg=TOOLS.ffmpeg, ffprobe=hang_probe)
    wake = threading.Event()
    threading.Timer(0.3, wake.set).start()
    t1 = time.monotonic()
    index_video_batch(library.store, threading.Event(), yield_check=wake.is_set)
    assert time.monotonic() - t1 < 2.5
    yield_id = library.id("2025-03-01/yield_me.mp4")
    assert library.store.conn.execute("SELECT COUNT(*) FROM errors WHERE photo_id=?", (yield_id,)).fetchone()[0] == 0

    # B3. 停止信号置位后 index_video_batch 不再调用 relink 和 derive
    _enable_ffmpeg(library.store)
    stop_ev = threading.Event()
    called = []
    orig_derive = indexer.derive
    orig_relink = userdata.relink
    monkeypatch.setattr(indexer, "derive", lambda s: called.append("derive") or orig_derive(s))
    monkeypatch.setattr(userdata, "relink", lambda s: called.append("relink") or orig_relink(s))
    orig_meta_run = meta.run

    def meta_then_stop(*a, **kw):
        n = orig_meta_run(*a, **kw)
        stop_ev.set()
        return n

    monkeypatch.setattr(meta, "run", meta_then_stop)
    index_video_batch(library.store, stop_ev)
    assert called == []


@NEED_FFMPEG
def test_review6_staged_companions_and_segments_refresh_without_reprobing_primary(library, monkeypatch):
    """评审 6：先拷入原片完成读信息，后来补入 .LRF/.SRT/第二段时自动补读且不重读已读过的原片。"""
    _enable_ffmpeg(library.store)
    monkeypatch.setattr(video, "SPLIT_MIN_BYTES", 1)
    _synth_video(library.root / "DJI_0045_001.MP4", duration=1.5, size="160x90", hdr="pq", audio=None)
    library.index()
    vid_id = library.id("DJI_0045_001.MP4")
    with client_for(library.store) as c:
        v1 = c.get(f"/api/v1/photos/{vid_id}").json()
        assert v1["video"]["playable"] is False and v1["video"]["parts"] == []
        assert v1["place"] is None

    # 第二批拷入 .LRF、.SRT 和第二段原片 + 小副本
    _synth_video(library.root / "DJI_0045_001.LRF", duration=1.5, size="160x90", color="red", audio="aac")
    (library.root / "DJI_0045_001.SRT").write_text(
        "1\n00:00:00,000 --> 00:00:01,000\n<font>FrameCnt: 1\n2025-06-06 16:20:00.000\n"
        "[latitude: 30.250000] [longitude: 120.170000] [abs_alt: 15.0]</font>\n",
        encoding="utf-8",
    )
    _synth_video(library.root / "DJI_0045_002.MP4", duration=2.0, size="160x90", hdr="pq", audio=None)
    _synth_video(library.root / "DJI_0045_002.LRF", duration=2.0, size="160x90", color="blue", audio="aac")

    probed = []
    orig_probe = video.probe
    monkeypatch.setattr(video, "probe", lambda p, *a, **kw: probed.append(Path(p).name) or orig_probe(p, *a, **kw))
    library.index()

    # 原片 DJI_0045_001.MP4 已经读过，绝不重读；3 个新来的视频/小副本都已读入 videos
    assert "DJI_0045_001.MP4" not in probed
    assert {"DJI_0045_001.LRF", "DJI_0045_002.MP4", "DJI_0045_002.LRF"} <= set(probed)
    with client_for(library.store) as c:
        v2 = c.get(f"/api/v1/photos/{vid_id}").json()
        assert v2["video"]["playable"] is True and len(v2["video"]["parts"]) == 2
        assert v2["taken"]["at"] == "2025-06-06T16:20:00" and v2["taken"]["source"] == "camera" and v2["taken"]["inferred"] is False
        assert v2["place"] is not None and v2["place"]["lat"] == pytest.approx(30.25, abs=0.01)
        assert c.get(f"/api/v1/photos/{vid_id}/video?part=0").status_code == 200
        assert c.get(f"/api/v1/photos/{vid_id}/video?part=1").status_code == 200


@NEED_FFMPEG
def test_item7_pending_and_failed_video_status_in_api(library):
    """第 7 条：未读出信息的视频 status=pending 且无 original，读信息失败的视频 status=failed 且无 original。"""
    _enable_ffmpeg(library.store)
    _synth_video(library.root / "pending.mp4", duration=1.5, size="160x90", color="red", audio="aac")
    (library.root / "broken.mp4").write_bytes(b"not a real mp4 file" * 20)

    # 刚扫出、视频还没跑批次：status 都是 pending，没有 codec/duration/original
    index_once(library.store, include_videos=False)
    with client_for(library.store) as c:
        by_id = {p["id"]: p for p in c.get("/api/v1/photos").json()["photos"]}
        pid_ok, pid_bad = library.id("pending.mp4"), library.id("broken.mp4")
        assert by_id[pid_ok]["video"]["status"] == "pending" and by_id[pid_ok]["video"]["codec"] is None and by_id[pid_ok]["video"]["original"] is None
        assert by_id[pid_bad]["video"]["status"] == "pending" and by_id[pid_bad]["video"]["codec"] is None

    # 跑完视频批次：好视频变成 ready，坏视频变成 failed
    while index_video_batch(library.store, threading.Event()):
        pass
    with client_for(library.store) as c:
        by_id = {p["id"]: p for p in c.get("/api/v1/photos").json()["photos"]}
        assert by_id[pid_ok]["video"]["status"] == "ready" and by_id[pid_ok]["video"]["playable"] is True
        assert by_id[pid_bad]["video"]["status"] == "failed" and by_id[pid_bad]["video"]["codec"] is None and by_id[pid_bad]["video"]["original"] is None
