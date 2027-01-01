"""扫描变化报告测试：新增、搬动、先复制后删、无指纹消失、离线/异常/排除、停掉再开、上限与权限。"""
import os
import shutil
import sqlite3
import threading

import pytest

from pinejay import auth, content, folders, scan, scan_report, store
from pinejay.indexer import Indexer, index_once, index_video_batch
from pinejay.store import LIBRARY_VERSION, Store

from .conftest import make_photo


def _write_raw(path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def test_initial_scan_counts_only_and_no_change_creates_no_report(library, client, monkeypatch):
    monkeypatch.setattr(scan, "has_ffmpeg", lambda cfg: True)
    make_photo(library.root / "a.jpg", seed=1)
    _write_raw(library.root / "b.heic", b"HEIC-DATA-1" * 100)
    _write_raw(library.root / "a.arw", b"RAW-DATA-1" * 100)
    _write_raw(library.root / "clip.mp4", b"VIDEO-DATA-1" * 100)
    _write_raw(library.root / "clip.lrf", b"PROXY-DATA")  # 配套小副本不单独计数

    library.index()
    reports = client.get("/api/v1/scan/reports").json()["reports"]
    assert len(reports) == 1
    r = reports[0]
    assert r["initial"] is True
    assert r["counts"]["added"] == {"raw": 1, "jpeg": 2, "video": 1, "total": 4}
    assert r["counts"]["moved"]["total"] == 0
    assert r["counts"]["missing"]["total"] == 0

    # 首次加文件夹只记数量，不逐条列出
    detail = client.get(f"/api/v1/scan/reports/{r['id']}").json()
    assert detail["items"] == []
    assert detail["total_listed"] == 0

    # 无变化再次扫描，不新增报告
    library.index()
    assert len(client.get("/api/v1/scan/reports").json()["reports"]) == 1


def test_incremental_added_moved_missing_and_cross_folder(library, client, tmp_path, monkeypatch):
    monkeypatch.setattr(scan, "has_ffmpeg", lambda cfg: True)
    other = tmp_path / "other"
    other.mkdir()
    other_id = folders.add(library.store, str(other), name="副盘")

    make_photo(library.root / "keep.jpg", seed=10)
    make_photo(library.root / "rename_me.jpg", seed=11)
    make_photo(library.root / "cross_move.jpg", seed=12)
    make_photo(library.root / "delete_me.jpg", seed=13)
    _write_raw(library.root / "move_vid.mp4", b"VID-MOVE-CONTENT" * 100)
    library.index()

    # 第二轮：新增 1 RAW + 1 JPEG、同文件夹改名 1 张、跨文件夹移动 1 张、移动视频 1 个、删除 1 张
    make_photo(library.root / "brand_new.jpg", seed=20)
    _write_raw(library.root / "brand_new.arw", b"NEW-RAW-BYTES" * 100)
    os.rename(library.root / "rename_me.jpg", library.root / "renamed.jpg")
    shutil.move(str(library.root / "cross_move.jpg"), str(other / "arrived.jpg"))
    os.rename(library.root / "move_vid.mp4", library.root / "sub_vid.mp4")
    (library.root / "delete_me.jpg").unlink()

    library.index()
    reports = client.get("/api/v1/scan/reports").json()["reports"]
    assert len(reports) == 2
    latest = reports[0]
    assert latest["initial"] is False
    # 新位置那份不能重复算进“新发现”
    assert latest["counts"]["added"] == {"raw": 1, "jpeg": 1, "video": 0, "total": 2}
    assert latest["counts"]["moved"] == {"raw": 0, "jpeg": 2, "video": 1, "total": 3}
    assert latest["counts"]["missing"] == {"raw": 0, "jpeg": 1, "video": 0, "total": 1}

    added = client.get(f"/api/v1/scan/reports/{latest['id']}", params={"change": "added"}).json()
    assert {i["rel_path"] for i in added["items"]} == {"brand_new.jpg", "brand_new.arw"}
    assert all(i["photo_id"] is not None for i in added["items"])

    moved = client.get(f"/api/v1/scan/reports/{latest['id']}", params={"change": "moved"}).json()
    moves = {(i["from_rel_path"], i["rel_path"], i["folder_id"]) for i in moved["items"]}
    assert ("rename_me.jpg", "renamed.jpg", library.folder_id) in moves
    assert ("cross_move.jpg", "arrived.jpg", other_id) in moves
    assert ("move_vid.mp4", "sub_vid.mp4", library.folder_id) in moves
    cross = next(i for i in moved["items"] if i["from_rel_path"] == "cross_move.jpg")
    assert cross["folder_name"] == "副盘" and cross["photo_id"] is not None

    missing = client.get(f"/api/v1/scan/reports/{latest['id']}", params={"change": "missing"}).json()
    assert len(missing["items"]) == 1
    assert missing["items"][0]["rel_path"] == "delete_me.jpg"
    assert missing["items"][0]["photo_id"] is None


def test_copy_then_delete_across_two_rounds_is_moved(library, client):
    make_photo(library.root / "orig/a.jpg", seed=31)
    library.index()

    # 第一轮：先复制
    (library.root / "dest").mkdir()
    shutil.copy2(library.root / "orig/a.jpg", library.root / "dest/a_copy.jpg")
    library.index()
    r1 = client.get("/api/v1/scan/reports").json()["reports"][0]
    assert r1["counts"]["added"]["total"] == 1
    assert r1["counts"]["moved"]["total"] == 0

    # 第二轮：再删除原件 -> 必须识别为“换了位置”，不是“没找到”
    (library.root / "orig/a.jpg").unlink()
    library.index()
    r2 = client.get("/api/v1/scan/reports").json()["reports"][0]
    assert r2["counts"]["added"]["total"] == 0
    assert r2["counts"]["moved"] == {"raw": 0, "jpeg": 1, "video": 0, "total": 1}
    assert r2["counts"]["missing"]["total"] == 0
    moved = client.get(f"/api/v1/scan/reports/{r2['id']}", params={"change": "moved"}).json()["items"]
    assert moved[0]["from_rel_path"] == "orig/a.jpg"
    assert moved[0]["rel_path"] == "dest/a_copy.jpg"


def test_lost_without_fingerprint_is_missing(library, client):
    make_photo(library.root / "base.jpg", seed=40)
    library.index()

    # 只跑 scan.run 还没算指纹，然后文件就消失了
    make_photo(library.root / "unidentified.jpg", seed=41)
    f_row = folders.rows(library.store.conn)[0]
    scan.run(library.store, f_row)
    # 先把之前的 pending 清空、假装它在上一轮因为未算完指纹保留在库里且 content_id 为空
    with library.store.tx() as c:
        c.execute("DELETE FROM scan_pending")
    assert library.store.conn.execute("SELECT content_id FROM files WHERE rel_path='unidentified.jpg'").fetchone()[0] is None

    (library.root / "unidentified.jpg").unlink()
    library.index()
    r = client.get("/api/v1/scan/reports").json()["reports"][0]
    assert r["counts"]["missing"] == {"raw": 0, "jpeg": 1, "video": 0, "total": 1}
    assert r["counts"]["moved"]["total"] == 0


def test_offline_suspicious_and_excluded_do_not_report_missing(library, client):
    for i in range(24):
        make_photo(library.root / f"keep/{i:02d}.jpg", seed=50 + i, size=(64, 48))
    make_photo(library.root / "secret/x.jpg", seed=99, size=(64, 48))
    library.index()
    assert len(client.get("/api/v1/scan/reports").json()["reports"]) == 1

    # 1) 排除子目录 -> 不算“没找到”
    folders.update(library.store, library.folder_id, {"exclude": ["secret"]})
    library.index()
    assert len(client.get("/api/v1/scan/reports").json()["reports"]) == 1

    # 2) 一次删掉一半以上触发 suspicious -> 不算“没找到”
    for i in range(18):
        (library.root / f"keep/{i:02d}.jpg").unlink()
    assert library.index()["folders"][library.folder_id]["status"] == "suspicious"
    assert len(client.get("/api/v1/scan/reports").json()["reports"]) == 1

    # 3) 文件夹离线 -> 不算“没找到”
    missing_dir = library.root.parent / "gone_temporarily"
    os.rename(library.root, missing_dir)
    try:
        assert library.index()["folders"][library.folder_id]["status"] == "offline"
        assert len(client.get("/api/v1/scan/reports").json()["reports"]) == 1
    finally:
        os.rename(missing_dir, library.root)

    # 4) 用户确认真的删了 -> 这次正确记下 18 个没找到
    library.index(accept_missing={library.folder_id})
    reports = client.get("/api/v1/scan/reports").json()["reports"]
    assert len(reports) == 2
    assert reports[0]["counts"]["missing"]["jpeg"] == 18


def test_stop_mid_round_and_resume_produces_single_accurate_report(library, client, monkeypatch):
    make_photo(library.root / "a.jpg", seed=70)
    make_photo(library.root / "b.jpg", seed=71)
    library.index()
    assert len(client.get("/api/v1/scan/reports").json()["reports"]) == 1

    # 移动 a.jpg -> a_moved.jpg，新增 c.jpg；中途在 identify 阶段停止
    os.rename(library.root / "a.jpg", library.root / "a_moved.jpg")
    make_photo(library.root / "c.jpg", seed=72)
    stop = threading.Event()
    res = index_once(library.store, stop=stop, report=lambda stage=None, **kw: stop.set() if stage == "identify" else None)
    assert res["stopped"] is True
    # 中途停掉不能生成错误或不完整报告
    assert len(client.get("/api/v1/scan/reports").json()["reports"]) == 1

    # 恢复继续扫：生成准确的一份报告，无重复
    library.index()
    reports = client.get("/api/v1/scan/reports").json()["reports"]
    assert len(reports) == 2
    assert reports[0]["counts"]["moved"]["jpeg"] == 1
    assert reports[0]["counts"]["added"]["jpeg"] == 1
    assert reports[0]["counts"]["missing"]["total"] == 0

    # 再扫一次无变化，不重复生成
    library.index()
    assert len(client.get("/api/v1/scan/reports").json()["reports"]) == 2


def test_background_video_move_waits_for_video_identify(library, client, monkeypatch):
    """后台循环先跑 include_videos=False，再跑 index_video_batch；视频改名必须等视频指纹算完再结算。"""
    monkeypatch.setattr(scan, "has_ffmpeg", lambda cfg: True)
    _write_raw(library.root / "v1.mp4", b"VIDEO-BYTES-ABC" * 200)
    library.index()

    os.rename(library.root / "v1.mp4", library.root / "v2.mp4")
    index_once(library.store, include_videos=False)
    # 此时 v2.mp4 还没算指纹，不能提前把 v1.mp4 报成“没找到”
    assert len(client.get("/api/v1/scan/reports").json()["reports"]) == 1

    index_video_batch(library.store, threading.Event())
    reports = client.get("/api/v1/scan/reports").json()["reports"]
    assert len(reports) == 2
    assert reports[0]["counts"]["moved"]["video"] == 1
    assert reports[0]["counts"]["added"]["total"] == 0
    assert reports[0]["counts"]["missing"]["total"] == 0


def test_retention_limit_10_and_item_cap_5000(library, client, monkeypatch):
    make_photo(library.root / "seed.jpg", seed=1)
    library.index()

    # 再制造 12 次有变化的扫描，只保留最近 10 次
    for i in range(12):
        make_photo(library.root / f"batch_{i:02d}.jpg", seed=100 + i, size=(48, 36))
        library.index()
    reports = client.get("/api/v1/scan/reports").json()["reports"]
    assert len(reports) == 10
    detail = client.get(f"/api/v1/scan/reports/{reports[0]['id']}").json()
    assert detail["items"][0]["rel_path"] == "batch_11.jpg"

    # 验证单次列表上限截断及未列出数量说明（把上限临时调小以便快速测试）
    monkeypatch.setattr(scan_report, "MAX_ITEMS", 5)
    for i in range(8):
        make_photo(library.root / f"many_{i:02d}.jpg", seed=200 + i, size=(48, 36))
    (library.root / "batch_00.jpg").unlink()
    library.index()

    latest = client.get("/api/v1/scan/reports").json()["reports"][0]
    assert latest["counts"]["added"]["total"] == 8
    assert latest["counts"]["missing"]["total"] == 1
    assert latest["omitted_total"] == 4
    # 优先保留少量的 missing，剩余配额给 added
    assert latest["omitted"]["missing"] == 0
    assert latest["omitted"]["added"] == 4
    full = client.get(f"/api/v1/scan/reports/{latest['id']}").json()
    assert full["total_listed"] == 5


def test_library_db_upgrade_from_9(tmp_path, cfg):
    # 先构造一个版本 9 的 library.db（去掉 version 10 的表）
    s = Store(cfg)
    s.close()
    conn = sqlite3.connect(cfg.library_db)
    conn.execute("DROP TABLE scan_report_items")
    conn.execute("DROP TABLE scan_reports")
    conn.execute("DROP TABLE scan_pending")
    conn.execute("ALTER TABLE contents DROP COLUMN large_edge")
    conn.execute("ALTER TABLE adjustments DROP COLUMN large_edge")
    conn.execute("PRAGMA user_version=9")
    conn.commit()
    conn.close()

    upgraded = Store(cfg)
    try:
        assert upgraded.conn.execute("PRAGMA user_version").fetchone()[0] == LIBRARY_VERSION
        assert scan_report.list_reports(upgraded.conn) == []
    finally:
        upgraded.close()
