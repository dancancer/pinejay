"""三档预览图、previews.db 存储、旧图后台转换、压缩与缓存测试。"""
import io
import os
import shutil
import sqlite3
import threading
from collections import namedtuple
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from pinejay import auth, embed, models, people, preview, settings, userdata, vision, vocab
from pinejay.indexer import Context, Indexer
from pinejay.store import LIBRARY_VERSION, Store

from .conftest import make_photo, reset_db


def _delete_previews(store, fp: str, *kinds: str) -> None:
    if kinds:
        marks = ",".join("?" * len(kinds))
        store.preview_conn.execute(f"DELETE FROM previews WHERE fingerprint=? AND kind IN ({marks})", (fp, *kinds))
    else:
        store.preview_conn.execute("DELETE FROM previews WHERE fingerprint=?", (fp,))
    store.preview_conn.commit()


def _write_legacy_jpegs(store, fp: str, color: tuple[int, int, int], *, adjusted: bool = False) -> tuple[os.PathLike, os.PathLike]:
    """按旧版目录结构写出一套 480 / 1600 JPEG，并删掉 previews.db 里的对应记录。"""
    thumb_kind = "adjusted-thumb" if adjusted else "thumb"
    large_kind = "adjusted" if adjusted else "preview"
    small_kind = "adjusted-small" if adjusted else "small"
    _delete_previews(store, fp, small_kind, thumb_kind, large_kind)
    thumb_path = store.cfg.image_path(fp, thumb_kind)
    large_path = store.cfg.image_path(fp, large_kind)
    thumb_path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (480, 320), color).save(thumb_path, "JPEG", quality=85)
    Image.new("RGB", (1200, 800), color).save(large_path, "JPEG", quality=88)
    return thumb_path, large_path


def test_three_tiers_average_color_and_backup_excludes_previews(library, client):
    # 生成一张偏蓝的图，校验三档尺寸、格式、平均色与备份边界
    p = library.root / "sky.jpg"
    Image.new("RGB", (1800, 1200), (40, 120, 220)).save(p, "JPEG", quality=92)
    library.index()

    item = client.get("/api/v1/photos").json()["photos"][0]
    detail = client.get(f"/api/v1/photos/{item['id']}").json()
    for view in (item, detail):
        assert view["small_url"] and view["thumb_url"] and view["preview_url"]
        assert view["color"] and view["color"].startswith("#") and len(view["color"]) == 7
    r_val, g_val, b_val = int(item["color"][1:3], 16), int(item["color"][3:5], 16), int(item["color"][5:7], 16)
    assert b_val > g_val > r_val

    small = client.get(item["small_url"])
    assert small.status_code == 200 and small.headers["content-type"] == "image/webp"
    assert max(Image.open(io.BytesIO(small.content)).size) == 320

    thumb = client.get(item["thumb_url"])
    assert thumb.status_code == 200 and thumb.headers["content-type"] == "image/webp"
    assert max(Image.open(io.BytesIO(thumb.content)).size) == 480

    large = client.get(item["preview_url"], headers={"Accept": "image/avif,image/webp,*/*"})
    assert large.status_code == 200 and large.headers["content-type"] == "image/avif"
    assert max(Image.open(io.BytesIO(large.content)).size) == 1600

    assert not (library.store.cfg.data_dir / "previews").exists()
    assert library.store.preview_conn.execute("SELECT COUNT(*) FROM previews").fetchone()[0] == 3

    # 每日备份只备份 user.db，不含 previews.db
    backed = userdata.backup(library.store.cfg)
    assert backed is not None and backed.name.startswith("user-")
    with sqlite3.connect(backed) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "folders" in tables and "previews" not in tables


def test_non_avif_browser_gets_jpeg_with_vary(library, client):
    make_photo(library.root / "sunset.jpg", size=(1000, 700), seed=5)
    library.index()
    item = client.get("/api/v1/photos").json()["photos"][0]

    avif = client.get(item["preview_url"], headers={"Accept": "image/avif,image/webp,*/*"})
    assert avif.status_code == 200
    assert avif.headers["content-type"] == "image/avif"
    assert avif.headers["vary"] == "Accept"
    assert "immutable" in avif.headers["cache-control"]

    jpeg = client.get(item["preview_url"], headers={"Accept": "image/webp,*/*"})
    assert jpeg.status_code == 200
    assert jpeg.headers["content-type"] == "image/jpeg"
    assert jpeg.content[:2] == b"\xff\xd8"
    assert jpeg.headers["vary"] == "Accept"
    assert "immutable" in jpeg.headers["cache-control"]
    assert jpeg.headers["etag"] != avif.headers["etag"]

    assert client.get(item["preview_url"], headers={"Accept": "image/avif,*/*", "If-None-Match": avif.headers["etag"]}).status_code == 304
    assert client.get(item["preview_url"], headers={"Accept": "image/webp,*/*", "If-None-Match": jpeg.headers["etag"]}).status_code == 304
    # AVIF 的 ETag 不能命中旧浏览器的请求
    assert client.get(item["preview_url"], headers={"Accept": "image/webp,*/*", "If-None-Match": avif.headers["etag"]}).status_code == 200


def test_migration_order_interrupt_resume_without_reading_originals(library, client, monkeypatch):
    colors = [(200, 40, 40), (40, 180, 60), (40, 80, 210), (210, 180, 40)]
    for i, rgb in enumerate(colors):
        Image.new("RGB", (900, 600), rgb).save(library.root / f"p{i}.jpg", "JPEG")
    library.index()

    fps = [r[0] for r in library.store.conn.execute("SELECT fingerprint FROM contents ORDER BY id")]
    legacy = [_write_legacy_jpegs(library.store, fp, colors[i]) for i, fp in enumerate(fps)]
    with library.store.tx() as c:
        c.execute("UPDATE contents SET color=NULL")

    # 删除原片并禁止 preview.render，证明转换全程不重读原片
    for p in library.root.glob("*.jpg"):
        p.unlink()
    monkeypatch.setattr(preview, "render", lambda *a, **k: (_ for _ in ()).throw(AssertionError("不应重读原片")))

    # 转换前：旧 JPEG 照常服务（small 回退到旧 thumb）
    photos = client.get("/api/v1/photos").json()["photos"]
    for item in photos:
        assert client.get(item["small_url"]).headers["content-type"] == "image/jpeg"
        assert client.get(item["preview_url"], headers={"Accept": "image/avif,*/*"}).headers["content-type"] == "image/jpeg"

    # 第一批：只转前 2 张的小图，所有旧大图都还在
    ctx1 = Context(library.store, threading.Event())
    try:
        assert preview.migrate(ctx1, limit=2) == 2
    finally:
        ctx1.close()
    assert sum(1 for t, _ in legacy if not t.exists()) == 2
    assert all(l.exists() for _, l in legacy), "小图还没补完前不应先转大图"
    # 转换中途：已转的和未转的都能正常打开
    for item in client.get("/api/v1/photos").json()["photos"]:
        assert client.get(item["small_url"]).status_code == 200
        assert client.get(item["thumb_url"]).status_code == 200
        assert client.get(item["preview_url"], headers={"Accept": "image/avif,*/*"}).status_code == 200

    # 模拟中断后重新建 Context 接着转，补完剩余 2 张小图
    ctx2 = Context(library.store, threading.Event())
    try:
        assert preview.migrate(ctx2, limit=2) == 2
        assert all(not t.exists() for t, _ in legacy)
        assert all(l.exists() for _, l in legacy)
        # 再继续：开始第二阶段转大图（每次 2 张）
        assert preview.migrate(ctx2, limit=2) == 2
        assert sum(1 for _, l in legacy if not l.exists()) == 2
        assert preview.migrate(ctx2, limit=2) == 2
        assert preview.migrate(ctx2, limit=2) == 0
    finally:
        ctx2.close()

    assert not (library.store.cfg.data_dir / "previews").exists()
    for item in client.get("/api/v1/photos").json()["photos"]:
        assert item["color"] and item["color"].startswith("#")
        assert client.get(item["small_url"]).headers["content-type"] == "image/webp"
        assert client.get(item["thumb_url"]).headers["content-type"] == "image/webp"
        assert client.get(item["preview_url"], headers={"Accept": "image/avif,*/*"}).headers["content-type"] == "image/avif"


def test_migration_keeps_old_file_when_verify_fails(library, monkeypatch):
    for i in range(3):
        make_photo(library.root / f"v{i}.jpg", seed=i + 1)
    library.index()
    fps = [r[0] for r in library.store.conn.execute("SELECT fingerprint FROM contents ORDER BY id")]
    legacy = [_write_legacy_jpegs(library.store, fp, (100, 120, 140)) for fp in fps]
    bad_fp = fps[0]

    real_verify = preview.verify_stored
    monkeypatch.setattr(preview, "verify_stored", lambda store, fp, blobs: False if fp == bad_fp else real_verify(store, fp, blobs))

    ctx = Context(library.store, threading.Event())
    try:
        while preview.migrate(ctx, limit=10):
            pass
    finally:
        ctx.close()

    # 核对失败的那张旧图必须保留，其余正常删掉并完成第二阶段
    assert legacy[0][0].is_file() and legacy[0][1].is_file()
    assert not legacy[1][0].exists() and not legacy[1][1].exists()
    assert not legacy[2][0].exists() and not legacy[2][1].exists()


def test_migration_stops_on_low_disk_space_without_deleting(library, monkeypatch):
    from pinejay import indexer as idx_mod

    for i in range(3):
        make_photo(library.root / f"d{i}.jpg", seed=i + 10)
    library.index()
    fps = [r[0] for r in library.store.conn.execute("SELECT fingerprint FROM contents ORDER BY id")]
    legacy = [_write_legacy_jpegs(library.store, fp, (80, 90, 100)) for fp in fps]

    Usage = namedtuple("Usage", "total used free")
    monkeypatch.setattr(shutil, "disk_usage", lambda _: Usage(10_000_000_000, 9_950_000_000, 50_000_000))

    # 默认 1 GB 门槛：这一轮什么都不做，旧图一张不删，并上报 disk_low
    indexer = Indexer(library.store)
    ctx = Context(library.store, threading.Event())
    try:
        assert indexer._insight_round(ctx) == 0
    finally:
        ctx.close()
    assert indexer.status()["disk_low"] is True
    assert all(t.is_file() and l.is_file() for t, l in legacy), "空间不足时绝不能删掉任何旧图"

    # 放开 1 GB 总门槛：仍核对旧预览转换自己的空间保护，给出 LOW_SPACE_MSG，旧图一张不删
    monkeypatch.setattr(idx_mod, "DISK_LOW_BYTES", 0)
    indexer2 = Indexer(library.store)
    ctx2 = Context(library.store, threading.Event())
    try:
        indexer2._insight_round(ctx2)
    finally:
        ctx2.close()

    assert indexer2.status()["insight"]["preview_problem"] == preview.LOW_SPACE_MSG
    assert all(t.is_file() and l.is_file() for t, l in legacy), "空间不足时绝不能删掉任何旧图"


def test_v6_upgrade_preserves_ai_results_faces_stars_and_preview_sha(library, cfg, client):
    make_photo(library.root / "keep.jpg", size=(800, 600), seed=42)
    library.index()
    pid = library.id("keep.jpg")
    row = library.store.conn.execute("SELECT id, fingerprint, preview_sha FROM contents").fetchone()
    cid, fp, old_sha = row["id"], row["fingerprint"], row["preview_sha"]

    # 写入星标、看图描述、向量、人脸与命名人物
    client.post("/api/v1/photos/star", json={"photo_ids": [pid], "starred": True})
    vec = np.ones(128, dtype=np.float32).tobytes()
    with library.store.tx() as c:
        c.execute("""INSERT INTO vision(content_id, model, prompt_ver, created_at, description, search_text)
                     VALUES(?, 'test-vision', ?, '2025-01-01', '海边日落', '海边日落')""", (cid, vocab.PROMPT_VER))
        c.execute("INSERT INTO embeddings(content_id, model, vec) VALUES(?, 'chinese-clip-vit-b16-q8', ?)", (cid, vec))
        c.execute("INSERT OR REPLACE INTO state(key, value) VALUES('embed_model', 'chinese-clip-vit-b16-q8')")
        person_id = c.execute("INSERT INTO u.people(name, created_at) VALUES('小满', '2025-01-01')").lastrowid
        c.execute("INSERT INTO faces(content_id, x, y, w, h, score, vec, person_id) VALUES(?, 0.2, 0.2, 0.3, 0.3, 0.95, ?, ?)",
                  (cid, vec, person_id))
        c.execute("INSERT INTO face_scans(content_id, model) VALUES(?, ?)", (cid, people.MODEL))

    # 降回旧版 v6 + 磁盘旧 JPEG，删掉 previews.db
    _write_legacy_jpegs(library.store, fp, (180, 120, 90))
    library.store.close()
    for suf in ("", "-wal", "-shm"):
        p = cfg.previews_db.with_name(cfg.previews_db.name + suf)
        if p.exists():
            p.unlink()
    with sqlite3.connect(cfg.library_db) as conn:
        conn.executescript("ALTER TABLE contents DROP COLUMN large_edge; ALTER TABLE adjustments DROP COLUMN large_edge; ALTER TABLE contents DROP COLUMN color; ALTER TABLE adjustments DROP COLUMN color; DROP INDEX photos_video; DROP TABLE videos; ALTER TABLE photos DROP COLUMN is_video; ALTER TABLE photos DROP COLUMN tucked; ALTER TABLE meta DROP COLUMN apple_id; PRAGMA user_version=6;")
    conn.close()

    # 重新打开：自动升到最新版并建 previews.db，再跑完整转换
    library.store = Store(cfg)
    assert library.store.conn.execute("PRAGMA user_version").fetchone()[0] == LIBRARY_VERSION
    ctx = Context(library.store, threading.Event())
    try:
        while preview.migrate(ctx, limit=16):
            pass
    finally:
        ctx.close()

    # preview_sha 原样保留，color 补齐，模型/向量/人脸/星标全都在且不会重跑
    after = library.store.conn.execute("SELECT preview_sha, color FROM contents WHERE id=?", (cid,)).fetchone()
    assert after["preview_sha"] == old_sha
    assert after["color"] and after["color"].startswith("#")
    assert library.store.conn.execute("SELECT description FROM vision WHERE content_id=?", (cid,)).fetchone()[0] == "海边日落"
    assert library.store.conn.execute("SELECT model FROM embeddings WHERE content_id=?", (cid,)).fetchone()[0] == "chinese-clip-vit-b16-q8"
    assert library.store.conn.execute("SELECT name FROM u.people").fetchone()[0] == "小满"
    assert library.store.conn.execute("SELECT COUNT(*) FROM faces WHERE content_id=? AND person_id IS NOT NULL", (cid,)).fetchone()[0] == 1
    assert library.store.conn.execute("SELECT COUNT(*) FROM u.marks WHERE starred_at IS NOT NULL").fetchone()[0] == 1
    assert library.store.conn.execute(embed.PENDING, {"model": "chinese-clip-vit-b16-q8", "since": ctx.since, "limit": 10}).fetchall() == []
    assert library.store.conn.execute(people.PENDING, {"model": people.MODEL, "since": ctx.since, "limit": 10}).fetchall() == []
    assert vision.pending_count(library.store.conn) == 0


def test_concurrent_reads_and_writes_on_previews_db(library):
    make_photo(library.root / "base.jpg", seed=1)
    library.index()
    fp = library.store.conn.execute("SELECT fingerprint FROM contents").fetchone()[0]
    sample = library.store.get_preview(fp, "thumb")
    assert sample is not None

    errors: list[Exception] = []
    stop = threading.Event()

    def writer():
        try:
            for i in range(40):
                library.store.put_previews([(f"fp-{i}", "small", "image/webp", sample[1]),
                                            (f"fp-{i}", "thumb", "image/webp", sample[1])])
        except Exception as exc:
            errors.append(exc)
        finally:
            stop.set()

    def reader():
        try:
            while not stop.is_set():
                got = library.store.read_preview(fp, "thumb")
                assert got is not None and got[0] == "image/webp" and len(got[1]) == len(sample[1])
                assert not library.store.preview_conn.in_transaction, "读完一张应立刻结束读取事务"
        except Exception as exc:
            errors.append(exc)
        finally:
            library.store.close()

    threads = [threading.Thread(target=writer)] + [threading.Thread(target=reader) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)
        assert not t.is_alive()
    assert errors == []


def test_gzip_compression_and_exclusions(library, client):
    for i in range(15):
        make_photo(library.root / f"g{i:02d}.jpg", seed=i + 1)
    library.index()

    # 列表 JSON 超过 500 字节，开启压缩
    res = client.get("/api/v1/photos", headers={"Accept-Encoding": "gzip"})
    assert res.status_code == 200
    assert res.headers.get("content-encoding") == "gzip"
    assert "Accept-Encoding" in res.headers.get("vary", "")
    item = res.json()["photos"][0]

    # 图片绝不压缩
    for url in (item["small_url"], item["thumb_url"], item["preview_url"]):
        img = client.get(url, headers={"Accept-Encoding": "gzip", "Accept": "image/avif,image/webp,*/*"})
        assert img.status_code == 200
        assert "content-encoding" not in img.headers

    # 登录与令牌相关接口绝不压缩（即使返回体超过 500 字节）
    auth.set_password(library.store, "correct-horse-battery")
    login = client.post("/api/v1/session", json={"password": "correct-horse-battery"}, headers={"Accept-Encoding": "gzip"})
    assert login.status_code == 200 and "content-encoding" not in login.headers
    for i in range(12):
        tok = client.post("/api/v1/tokens", json={"name": f"device-token-name-{i:02d}-long"}, headers={"Accept-Encoding": "gzip"})
        assert tok.status_code == 201 and "content-encoding" not in tok.headers
    toks = client.get("/api/v1/tokens", headers={"Accept-Encoding": "gzip"})
    assert toks.status_code == 200 and len(toks.content) > 500
    assert "content-encoding" not in toks.headers


def test_versioned_covers_map_and_face_immutable_caching(library, client):
    # 准备旅行 + 地图点 + 相册 + 人物
    hangzhou, kyoto = (30.2741, 120.1551), (35.0116, 135.7681)
    for i in range(20):
        make_photo(library.root / f"h{i}.jpg", seed=i, taken=f"2024-0{1 + i // 4}-{1 + i % 4 * 7:02d}T10:00:00", gps=hangzhou)
    for i in range(9):
        make_photo(library.root / f"k{i}.jpg", seed=100 + i, taken=f"2024-07-1{i // 3}T1{i % 3}:00:00", gps=kyoto)
    library.index()

    pid = library.id("k0.jpg")
    album = client.post("/api/v1/albums", json={"title": "京都", "photo_ids": [pid]}).json()
    trip = client.get("/api/v1/trips").json()["trips"][0]
    pt = client.get("/api/v1/photos/map", params={"zoom": 4}).json()["points"][0]

    # 插入一条人物人脸用于测试 face_url 缓存
    cid = library.store.conn.execute("SELECT content_id FROM photos WHERE id=?", (pid,)).fetchone()[0]
    with library.store.tx() as c:
        person_id = c.execute("INSERT INTO u.people(name, created_at) VALUES('阿明', '2025-01-01')").lastrowid
        c.execute("INSERT INTO faces(content_id, x, y, w, h, score, vec, person_id) VALUES(?, 0.2, 0.2, 0.3, 0.3, 0.9, ?, ?)",
                  (cid, np.ones(128, dtype=np.float32).tobytes(), person_id))
    person = client.get("/api/v1/people").json()["people"][0]

    for url in (album["cover_url"], trip["cover_url"], pt["thumb_url"], person["face_url"]):
        assert url and "v=" in url
        r = client.get(url)
        assert r.status_code == 200
        assert "immutable" in r.headers["cache-control"] and "private" in r.headers["cache-control"]
        assert client.get(url, headers={"If-None-Match": r.headers["etag"]}).status_code == 304

    # 人脸不带版本号时不能长期缓存
    plain_face = client.get(f"/api/v1/people/{person_id}/face")
    assert plain_face.status_code == 200 and plain_face.headers["cache-control"] == "private, no-cache"


def test_preview_sha_reuses_analysis_after_upgrade_exif_edit_and_rebuild(library, cfg):
    # 生成一张照片，先按旧版规则（1600 JPEG quality=85）落盘并登记 vision / embeddings
    photo = library.root / "lightroom.jpg"
    make_photo(photo, size=(1200, 800), seed=77, model="Cam-A")
    library.index()
    row = library.store.conn.execute("SELECT id, fingerprint, preview_sha FROM contents").fetchone()
    cid, fp, orig_sha = row["id"], row["fingerprint"], row["preview_sha"]

    # 用旧版规则重算原图 1600 JPEG，确认新生成逻辑的 preview_sha 与旧版字节完全一致
    with Image.open(photo) as im:
        legacy_im = preview._flatten(im)
    legacy_im.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    legacy_im.save(buf, "JPEG", quality=85, optimize=True)
    legacy_bytes = buf.getvalue()
    legacy_sha = __import__("hashlib").sha256(legacy_bytes).hexdigest()
    assert orig_sha == legacy_sha

    vec = np.ones(128, dtype=np.float32).tobytes()
    with library.store.tx() as c:
        c.execute("""INSERT INTO vision(content_id, model, prompt_ver, created_at, description, search_text)
                     VALUES(?, 'test-vision', ?, '2025-01-01', '夕阳下的灯塔', '夕阳下的灯塔')""", (cid, vocab.PROMPT_VER))
        c.execute("INSERT INTO embeddings(content_id, model, vec) VALUES(?, 'chinese-clip-vit-b16-q8', ?)", (cid, vec))

    # 模拟旧库 v6 + 磁盘旧 JPEG 升级并迁移到 previews.db
    _delete_previews(library.store, fp)
    thumb_p, large_p = cfg.image_path(fp, "thumb"), cfg.image_path(fp, "preview")
    thumb_p.parent.mkdir(parents=True, exist_ok=True)
    large_p.write_bytes(legacy_bytes)
    legacy_im.thumbnail((480, 480), Image.Resampling.LANCZOS)
    legacy_im.save(thumb_p, "JPEG", quality=80, optimize=True)

    library.store.close()
    for suf in ("", "-wal", "-shm"):
        p = cfg.previews_db.with_name(cfg.previews_db.name + suf)
        if p.exists():
            p.unlink()
    with sqlite3.connect(cfg.library_db) as conn:
        conn.executescript("ALTER TABLE contents DROP COLUMN large_edge; ALTER TABLE adjustments DROP COLUMN large_edge; ALTER TABLE contents DROP COLUMN color; ALTER TABLE adjustments DROP COLUMN color; DROP INDEX photos_video; DROP TABLE videos; ALTER TABLE photos DROP COLUMN is_video; ALTER TABLE photos DROP COLUMN tucked; ALTER TABLE meta DROP COLUMN apple_id; PRAGMA user_version=6;")
    conn.close()

    library.store = Store(cfg)
    ctx = Context(library.store, threading.Event())
    try:
        while preview.migrate(ctx, limit=16):
            pass
    finally:
        ctx.close()
    meta = library.store.get_preview_meta(fp, "preview")
    assert meta is not None and meta[2] == legacy_sha

    # 1. 改老照片的拍摄信息（EXIF 变、像素不变，模拟 Lightroom 改评分）：新内容应直接沿用 vision 和 embeddings
    raw = photo.read_bytes()
    # JPEG 尾注一段 EXIF/COM 注释：不改变解码后的像素，但文件内容和指纹都变了
    edited = raw[:-2] + b"\xff\xfe\x00\x09rating5" + raw[-2:]
    photo.write_bytes(edited)
    os.utime(photo, (photo.stat().st_atime + 5, photo.stat().st_mtime + 5))
    library.index()
    new_row = library.store.conn.execute("""SELECT c.id, c.fingerprint, c.preview_sha FROM photos p
                                            JOIN contents c ON c.id=p.content_id""").fetchone()
    assert new_row["fingerprint"] != fp
    assert new_row["preview_sha"] == legacy_sha
    assert library.store.conn.execute("SELECT description FROM vision WHERE content_id=?", (new_row["id"],)).fetchone()[0] == "夕阳下的灯塔"
    assert library.store.conn.execute("SELECT model FROM embeddings WHERE content_id=?", (new_row["id"],)).fetchone()[0] == "chinese-clip-vit-b16-q8"

    # 2. 重建 library.db：previews.db 仍在，应直接沿用库里存的 legacy_sha，且再次改 EXIF 仍能沿用模型结果
    library.rebuild()
    library.index()
    rebuilt = library.store.conn.execute("SELECT id, fingerprint, preview_sha FROM contents").fetchone()
    assert rebuilt["preview_sha"] == legacy_sha
    with library.store.tx() as c:
        c.execute("""INSERT INTO vision(content_id, model, prompt_ver, created_at, description, search_text)
                     VALUES(?, 'test-vision', ?, '2025-01-01', '重建后的灯塔', '重建后的灯塔')""", (rebuilt["id"], vocab.PROMPT_VER))
    edited2 = raw[:-2] + b"\xff\xfe\x00\x09rating4" + raw[-2:]
    photo.write_bytes(edited2)
    os.utime(photo, (photo.stat().st_atime + 10, photo.stat().st_mtime + 10))
    library.index()
    after_edit2 = library.store.conn.execute("""SELECT c.id, c.preview_sha FROM photos p
                                                JOIN contents c ON c.id=p.content_id""").fetchone()
    assert after_edit2["preview_sha"] == legacy_sha
    assert library.store.conn.execute("SELECT description FROM vision WHERE content_id=?", (after_edit2["id"],)).fetchone()[0] == "重建后的灯塔"


def test_migrate_scanner_scans_each_bucket_once_per_phase(library, monkeypatch):
    for i in range(10):
        make_photo(library.root / f"b{i}.jpg", seed=300 + i)
    library.index()
    fps = [r[0] for r in library.store.conn.execute("SELECT fingerprint FROM contents ORDER BY id")]
    for fp in fps:
        _write_legacy_jpegs(library.store, fp, (90, 130, 170))

    root = library.store.cfg.data_dir / "previews"
    scans: list[str] = []
    real_scandir = os.scandir

    def counting_scandir(path):
        p = __import__("pathlib").Path(path)
        if p.parent == root:
            scans.append(p.name)
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", counting_scandir)
    buckets = len([p for p in root.iterdir() if p.is_dir()])

    ctx = Context(library.store, threading.Event())
    try:
        batches = 0
        while preview.migrate(ctx, limit=2):
            batches += 1
    finally:
        ctx.close()

    assert batches >= 10
    # 每个子目录最多被扫 2 次（小图阶段 1 次 + 大图阶段 1 次），不会每批全扫
    assert len(scans) <= buckets * 2


def test_deleted_previews_db_recovers_online_and_waits_for_offline(library, cfg, tmp_path, monkeypatch):
    # 在线文件夹 + 离线文件夹各一张
    make_photo(library.root / "online.jpg", seed=1)
    off_dir = tmp_path / "offline_disk"
    off_dir.mkdir()
    make_photo(off_dir / "off.jpg", seed=2)
    off_id = __import__("pinejay.folders", fromlist=["add"]).add(library.store, str(off_dir), "外接盘")
    library.index()

    # 把第二个文件夹挪走模拟外接盘断开
    unplugged = tmp_path / "offline_disk_unplugged"
    off_dir.rename(unplugged)
    library.store.close()

    # 删除 previews.db（及 wal/shm）模拟预览库丢失
    for suf in ("", "-wal", "-shm"):
        p = cfg.previews_db.with_name(cfg.previews_db.name + suf)
        if p.exists():
            p.unlink()

    # 重启打开：两边编号对不上，自动把缺失预览标回待生成
    library.store = Store(cfg)
    assert library.store.conn.execute("SELECT COUNT(*) FROM contents WHERE preview_edge IS NOT NULL").fetchone()[0] == 0
    library.index()
    # 在线照片自动补齐，离线照片跳过不报错
    assert library.store.conn.execute("SELECT preview_edge FROM contents c JOIN photos p ON p.content_id=c.id WHERE p.folder_id=?", (library.folder_id,)).fetchone()[0] == 1600
    assert library.store.conn.execute("SELECT preview_edge FROM contents c JOIN photos p ON p.content_id=c.id WHERE p.folder_id=?", (off_id,)).fetchone()[0] is None

    # 离线硬盘重新连上后再扫描，自动补齐离线照片的预览
    unplugged.rename(off_dir)
    library.index()
    assert library.store.conn.execute("SELECT preview_edge FROM contents c JOIN photos p ON p.content_id=c.id WHERE p.folder_id=?", (off_id,)).fetchone()[0] == 1600

    # 正常重启（previews.db 编号一致）：不再做全量核对
    library.store.close()
    monkeypatch.setattr(Store, "_reconcile_missing_previews", lambda self: (_ for _ in ()).throw(AssertionError("正常重启不应重查全库")))
    library.store = Store(cfg)


def test_missing_adjusted_preview_keeps_recipe_and_falls_back_to_original(library, client):
    make_photo(library.root / "shot.jpg", seed=5)
    (library.root / "shot.arw").write_bytes(b"raw-bytes")
    library.index()
    pid = library.id("shot.arw")
    settings.update(library.store, {"auto_adjust": True})
    raw_cid, raw_fp = library.store.conn.execute(
        "SELECT c.id, c.fingerprint FROM photos p JOIN files f ON f.id=p.meta_file_id JOIN contents c ON c.id=f.content_id WHERE p.id=?",
        (pid,)).fetchone()
    recipe = '{"schema_version": 24, "edits": {"exposure": {"ev": 0.5}}}'
    with library.store.tx() as c:
        c.execute("INSERT INTO adjustments VALUES(?, 'fake-rawlab', '2025-01-01', 1, 300, 200, ?, '[]', '#8899aa', 0)", (raw_cid, recipe))
    # 故意不往 previews.db 放 adjusted*，模拟自动修图预览丢失
    url = client.get(f"/api/v1/photos/{pid}").json()["preview_url"]
    assert "view=adjusted" in url

    # 请求修图预览：不 404，回退原图预览且不长期缓存；配方保留、width 置空等待重做
    r = client.get(url, headers={"Accept": "image/avif,image/webp,*/*"})
    assert r.status_code == 200 and r.headers["cache-control"] == "private, no-cache"
    row = library.store.conn.execute("SELECT width, height, recipe FROM adjustments WHERE content_id=?", (raw_cid,)).fetchone()
    assert row is not None and row["recipe"] == recipe and row["width"] is None and row["height"] is None
    assert client.get(f"/api/v1/photos/{pid}").json()["adjusted"] is False

    # 离线文件夹缺原图预览时：不动 contents.preview_edge
    with library.store.tx() as c:
        c.execute("INSERT OR REPLACE INTO folder_state(folder_id, status, message, files, scanned_at) VALUES(?, 'offline', '离线', 1, '2025-01-01')", (library.folder_id,))
    orig_fp = library.store.conn.execute("SELECT c.fingerprint FROM photos p JOIN contents c ON c.id=p.content_id WHERE p.id=?", (pid,)).fetchone()[0]
    _delete_previews(library.store, orig_fp)
    assert client.get(f"/api/v1/photos/{pid}/preview").status_code == 404
    assert library.store.conn.execute("SELECT c.preview_edge FROM photos p JOIN contents c ON c.id=p.content_id WHERE p.id=?", (pid,)).fetchone()[0] == 1600


def test_missing_small_falls_back_to_resizing_large_without_404(library, client):
    make_photo(library.root / "bigonly.jpg", size=(1000, 700), seed=9)
    library.index()
    item = client.get("/api/v1/photos").json()["photos"][0]
    fp = library.store.conn.execute("SELECT fingerprint FROM contents").fetchone()[0]
    # 删掉 small 和 thumb，只留 preview 大图
    _delete_previews(library.store, fp, "small", "thumb")

    r_small = client.get(item["small_url"])
    assert r_small.status_code == 200 and r_small.headers["content-type"] == "image/webp"
    assert max(Image.open(io.BytesIO(r_small.content)).size) == 320

    r_thumb = client.get(item["thumb_url"])
    assert r_thumb.status_code == 200 and r_thumb.headers["content-type"] == "image/webp"
    assert max(Image.open(io.BytesIO(r_thumb.content)).size) == 480
    # 大图标记原封不动
    assert library.store.conn.execute("SELECT preview_edge FROM contents").fetchone()[0] == 1600


def test_corrupted_legacy_preview_does_not_crash_index_once(library):
    make_photo(library.root / "bad_old.jpg", seed=11)
    make_photo(library.root / "good_new.jpg", seed=12)
    library.index()
    fps = [r[0] for r in library.store.conn.execute("SELECT fingerprint FROM contents ORDER BY id")]
    # 把第一张的 previews.db 记录删掉，放一对损坏的旧 JPEG 在磁盘上，再清掉两张的 preview_edge
    _delete_previews(library.store, fps[0])
    for kind in ("thumb", "preview"):
        p = library.store.cfg.image_path(fps[0], kind)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"not-a-valid-jpeg")
    with library.store.tx() as c:
        c.execute("UPDATE contents SET preview_edge=NULL, color=NULL")

    # 整轮扫描不崩溃，两张都能正常生成，且损坏旧文件被顺手清理
    library.index()
    assert library.store.conn.execute("SELECT COUNT(*) FROM contents WHERE preview_edge=1600").fetchone()[0] == 2
    assert not library.store.cfg.image_path(fps[0], "thumb").exists()
    assert not library.store.cfg.image_path(fps[0], "preview").exists()


def test_migrate_mid_batch_put_back_bad_file_in_state_and_ignores_junk(library, monkeypatch):
    # A. 批内中途空间不足把未完成项放回队列，不漏小图也不提前切大图
    for i in range(6):
        make_photo(library.root / f"q{i}.jpg", seed=20 + i)
    library.index()
    fps = [r[0] for r in library.store.conn.execute("SELECT fingerprint FROM contents ORDER BY id")]
    legacy = [_write_legacy_jpegs(library.store, fp, (110, 120, 130)) for fp in fps]

    calls = 0
    real_check = preview._check_room

    def fail_second(folder, need):
        nonlocal calls
        calls += 1
        if calls == 2:  # 批前检查通过，写库前空间不足
            raise models.ModelMissing(preview.LOW_SPACE_MSG)
        real_check(folder, need)

    monkeypatch.setattr(preview, "_check_room", fail_second)
    ctx = Context(library.store, threading.Event())
    try:
        with pytest.raises(models.ModelMissing):
            preview.migrate(ctx, limit=4)
        # 空间恢复后用同一个 ctx 继续，剩余小图必须全部先补完再转大图
        monkeypatch.setattr(preview, "_check_room", real_check)
        assert preview.migrate(ctx, limit=4) == 4
        assert all(l.exists() for _, l in legacy), "小图未转完前绝不能提前转大图"
        assert preview.migrate(ctx, limit=4) == 2
        assert all(not t.exists() for t, _ in legacy)
        while preview.migrate(ctx, limit=4):
            pass
    finally:
        ctx.close()
    assert not (library.store.cfg.data_dir / "previews").exists()

    # B. 坏旧图直接删除（不再写 migrate_bad），在线原片重做补齐三档；IO 错则留着文件本轮跳过、不挡后续、下轮重试
    bad_fp, io_fp = fps[0], fps[1]
    _delete_previews(library.store, bad_fp)
    bad_thumb = library.store.cfg.image_path(bad_fp, "thumb")
    bad_thumb.parent.mkdir(parents=True, exist_ok=True)
    bad_thumb.write_bytes(b"corrupt")
    io_thumb, io_large = _write_legacy_jpegs(library.store, io_fp, (50, 60, 70))
    io_large.unlink()  # 只留 thumb，制造读字节 OSError
    with library.store.tx() as c:
        c.execute("DELETE FROM state WHERE key='migrate_done'")

    real_read_bytes = Path.read_bytes

    def flaky_read(self):
        if self == io_thumb:
            raise PermissionError("模拟磁盘权限不足")
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", flaky_read)
    ctx = Context(library.store, threading.Event())
    try:
        preview.migrate(ctx, limit=10)
        assert ctx.need_files is True
    finally:
        ctx.close()
    assert not bad_thumb.exists(), "解不出画面的坏旧图应直接删除"
    assert io_thumb.is_file(), "读字节 IO 错不是坏图，必须保留"
    assert library.store.conn.execute("SELECT value FROM state WHERE key='migrate_bad'").fetchone() is None
    assert preview.migration_pending(library.store) is True, "还有 IO 错跳过的文件时不能标完成"

    monkeypatch.setattr(Path, "read_bytes", real_read_bytes)
    library.index()
    assert library.store.has_previews(bad_fp, "small", "thumb", "preview")
    ctx = Context(library.store, threading.Event())
    try:
        while preview.migrate(ctx, limit=10):
            pass
    finally:
        ctx.close()
    assert not io_thumb.exists()
    assert library.store.has_previews(io_fp, "small", "thumb")

    # C. 跳过 .DS_Store / Thumbs.db / @eaDir，只剩这些时标为完成，不再反复扫描
    root = library.store.cfg.data_dir / "previews"
    (root / "@eaDir").mkdir(parents=True, exist_ok=True)
    (root / "@eaDir" / "SYNOFILE_THUMB_M.jpg").write_bytes(b"junk")
    (root / ".DS_Store").write_bytes(b"junk")
    (root / "aa").mkdir(exist_ok=True)
    (root / "aa" / "Thumbs.db").write_bytes(b"junk")
    with library.store.tx() as c:
        c.execute("DELETE FROM state WHERE key='migrate_done'")
    assert preview.migration_pending(library.store) is True
    indexer = Indexer(library.store)
    ctx = Context(library.store, threading.Event())
    try:
        indexer._insight_round(ctx)
    finally:
        ctx.close()
    assert not (root / "aa").exists()
    assert preview.migration_pending(library.store) is False


def test_migrate_finishes_all_smalls_in_one_go_and_slices_large_by_budget(library):
    for i in range(6):
        make_photo(library.root / f"m{i}.jpg", seed=50 + i)
    library.index()
    fps = [r[0] for r in library.store.conn.execute("SELECT fingerprint FROM contents ORDER BY id")]
    legacy = [_write_legacy_jpegs(library.store, fp, (140, 150, 160)) for fp in fps]

    ctx = Context(library.store, threading.Event())
    try:
        # budget 非空时：即便每批 limit=2，也会一口气把全库 6 张小图全部转完，不提前动大图
        assert preview.migrate(ctx, limit=2, budget=8.0) == 6
        assert all(not t.exists() for t, _ in legacy)
        assert all(l.exists() for _, l in legacy)
        # 下一轮大图阶段按极小时间片只跑 1 批（2 张）就让出
        assert preview.migrate(ctx, limit=2, budget=0.0001) == 2
        assert sum(1 for _, l in legacy if not l.exists()) == 2
        while preview.migrate(ctx, limit=2, budget=8.0):
            pass
    finally:
        ctx.close()
    assert not (library.store.cfg.data_dir / "previews").exists()


def test_304_does_not_read_blob_or_decode_image_or_face(library, client, monkeypatch):
    make_photo(library.root / "etag.jpg", size=(800, 600), seed=88)
    library.index()
    item = client.get("/api/v1/photos").json()["photos"][0]
    cid = library.store.conn.execute("SELECT content_id FROM photos WHERE id=?", (item["id"],)).fetchone()[0]
    with library.store.tx() as c:
        person_id = c.execute("INSERT INTO u.people(name, created_at) VALUES('小江', '2025-01-01')").lastrowid
        c.execute("INSERT INTO faces(content_id, x, y, w, h, score, vec, person_id) VALUES(?, 0.2, 0.2, 0.3, 0.3, 0.9, ?, ?)",
                  (cid, np.ones(128, dtype=np.float32).tobytes(), person_id))
    person = client.get("/api/v1/people").json()["people"][0]

    r_img = client.get(item["preview_url"], headers={"Accept": "image/webp,*/*"})
    r_face = client.get(person["face_url"])
    assert r_img.status_code == 200 and r_face.status_code == 200

    # 拦截读 BLOB、AVIF 转 JPEG 与人脸裁剪，304 命中时三者都绝不能被调用
    fail = lambda *a, **k: (_ for _ in ()).throw(AssertionError("304 不应读图或解码"))
    monkeypatch.setattr(library.store, "get_preview", fail)
    monkeypatch.setattr(preview, "to_jpeg", fail)
    monkeypatch.setattr(people, "face", fail)

    assert client.get(item["preview_url"], headers={"Accept": "image/webp,*/*", "If-None-Match": r_img.headers["etag"]}).status_code == 304
    assert client.get(person["face_url"], headers={"If-None-Match": r_face.headers["etag"]}).status_code == 304


def test_journal_size_limit_and_mcp_strips_small_url(library, client):
    assert library.store.conn.execute("PRAGMA journal_size_limit").fetchone()[0] == 16777216
    assert library.store.preview_conn.execute("PRAGMA journal_size_limit").fetchone()[0] == 16777216

    make_photo(library.root / "mcp.jpg", seed=99)
    library.index()
    import json
    out = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "search_photos", "arguments": {"limit": 5, "contact_sheet": False}}},
        headers={"Accept": "application/json, text/event-stream"},
    ).json()["result"]["content"]
    photos = json.loads(out[0]["text"])["photos"]
    assert len(photos) == 1
    assert "small_url" not in photos[0] and "thumb_url" not in photos[0] and "preview_url" not in photos[0]


def test_people_avatar_skips_missing_preview_and_returns_null_when_none(library, cfg, client, tmp_path):
    make_photo(library.root / "online_face.jpg", seed=1)
    off_dir = tmp_path / "off_people"
    off_dir.mkdir()
    make_photo(off_dir / "offline_face.jpg", seed=2)
    __import__("pinejay.folders", fromlist=["add"]).add(library.store, str(off_dir), "外接盘")
    library.index()

    on_cid = library.store.conn.execute("SELECT content_id FROM photos WHERE id=?", (library.id("online_face.jpg"),)).fetchone()[0]
    off_cid = library.store.conn.execute("SELECT content_id FROM photos WHERE stem='offline_face'").fetchone()[0]
    vec = np.ones(128, dtype=np.float32).tobytes()
    with library.store.tx() as c:
        mom = c.execute("INSERT INTO u.people(name, created_at) VALUES('妈妈', '2025-01-01')").lastrowid
        solo = c.execute("INSERT INTO u.people(name, created_at) VALUES('路人', '2025-01-01')").lastrowid
        # 妈妈最大的脸在离线盘、较小的脸在在线盘；路人只在离线盘
        f_on = c.execute("INSERT INTO faces(content_id, x, y, w, h, score, vec, person_id) VALUES(?, 0.2, 0.2, 0.2, 0.2, 0.8, ?, ?)", (on_cid, vec, mom)).lastrowid
        c.execute("INSERT INTO faces(content_id, x, y, w, h, score, vec, person_id) VALUES(?, 0.2, 0.2, 0.5, 0.5, 0.99, ?, ?)", (off_cid, vec, mom))
        c.execute("INSERT INTO faces(content_id, x, y, w, h, score, vec, person_id) VALUES(?, 0.2, 0.2, 0.4, 0.4, 0.95, ?, ?)", (off_cid, vec, solo))

    # 断开离线盘并删掉 previews.db，重启扫描在线盘
    unplugged = tmp_path / "off_people_unplugged"
    off_dir.rename(unplugged)
    library.store.close()
    for suf in ("", "-wal", "-shm"):
        p = cfg.previews_db.with_name(cfg.previews_db.name + suf)
        if p.exists():
            p.unlink()
    library.store = Store(cfg)
    library.index()

    by_name = {p["name"]: p for p in client.get("/api/v1/people").json()["people"]}
    assert by_name["妈妈"]["face_url"] == f"/api/v1/people/{mom}/face?v={f_on}"
    assert people.face_id(library.store.conn, mom) == f_on
    r = client.get(by_name["妈妈"]["face_url"])
    assert r.status_code == 200 and r.headers["etag"] == f'"face-{mom}-{f_on}"'
    assert client.get(by_name["妈妈"]["face_url"], headers={"If-None-Match": r.headers["etag"]}).status_code == 304
    # 没有可用预览的人物，face_url 为 None，不给会 404 的地址
    assert by_name["路人"]["face_url"] is None
    assert people.face_id(library.store.conn, solo) is None


def test_offline_corrupt_never_served_and_new_previews_db_clears_migrate_done(library, cfg, client, tmp_path):
    off_dir = tmp_path / "off_corrupt"
    off_dir.mkdir()
    make_photo(off_dir / "trip.jpg", size=(800, 600), seed=31)
    make_photo(library.root / "only_thumb.jpg", size=(800, 600), seed=32)
    __import__("pinejay.folders", fromlist=["add"]).add(library.store, str(off_dir), "外接盘")
    library.index()

    off_pid = library.store.conn.execute("SELECT id FROM photos WHERE stem='trip'").fetchone()[0]
    off_fp = library.store.conn.execute("SELECT c.fingerprint FROM photos p JOIN contents c ON c.id=p.content_id WHERE p.id=?", (off_pid,)).fetchone()[0]
    on_fp = library.store.conn.execute("SELECT c.fingerprint FROM photos p JOIN contents c ON c.id=p.content_id WHERE p.stem='only_thumb'").fetchone()[0]

    # 离线照片：1600 坏了、480 完好；在线照片：只留旧 480、缺 1600
    off_thumb, off_large = _write_legacy_jpegs(library.store, off_fp, (60, 140, 200))
    off_large.write_bytes(b"corrupt-1600-bytes")
    on_thumb, on_large = _write_legacy_jpegs(library.store, on_fp, (200, 100, 60))
    on_large.unlink()

    unplugged = tmp_path / "off_corrupt_unplugged"
    off_dir.rename(unplugged)
    with library.store.tx() as c:
        c.execute("INSERT OR REPLACE INTO folder_state(folder_id, status, message, files, scanned_at) SELECT id, 'offline', '离线', 1, '2025-01-01' FROM u.folders WHERE name='外接盘'")
        c.execute("INSERT OR REPLACE INTO state(key, value) VALUES('migrate_done', '1')")

    # 1. 接口绝不把坏旧图字节当 200 返回：读坏 1600 会直接删掉并同步 preview_edge=NULL
    assert client.get(f"/api/v1/photos/{off_pid}/preview").status_code == 404
    assert not off_large.exists()
    assert library.store.conn.execute("SELECT preview_edge FROM contents WHERE fingerprint=?", (off_fp,)).fetchone()[0] is None

    # 2. 换新 previews.db 时同一事务清掉 migrate_done，且仅剩 480 的在线照片被标回待生成
    library.store.close()
    reset_db(cfg.previews_db)
    library.store = Store(cfg)
    assert preview.migration_pending(library.store) is True
    assert library.store.conn.execute("SELECT preview_edge FROM contents WHERE fingerprint=?", (on_fp,)).fetchone()[0] is None

    # 跑完迁移：离线照片的完好 480 照常迁入 small/thumb + color，列表离线期间仍可显示小图；在线缺大图的扫描补齐三档
    ctx = Context(library.store, threading.Event())
    try:
        while preview.migrate(ctx, limit=16, budget=8.0):
            pass
    finally:
        ctx.close()
    assert not off_thumb.exists()
    assert library.store.has_previews(off_fp, "small", "thumb")
    listed = {p["id"]: p for p in client.get("/api/v1/photos").json()["photos"]}
    assert listed[off_pid]["small_url"] and listed[off_pid]["thumb_url"] and listed[off_pid]["color"]
    assert listed[off_pid]["preview_url"] is None
    # client 仍指向重启前的旧 Store，这里新建一个连到新 Store 的客户端校验接口返回 200 WebP
    from starlette.testclient import TestClient
    from pinejay import app as web
    fresh_client = TestClient(web.build(library.store, Indexer(library.store), token="t"), cookies={"pinejay_session": "t"})
    assert fresh_client.get(listed[off_pid]["small_url"]).status_code == 200

    # 插回离线盘再扫：离线照片和在线缺大图照片都自动补齐 1600
    unplugged.rename(off_dir)
    library.index()
    assert library.store.has_previews(off_fp, "small", "thumb", "preview")
    assert library.store.has_previews(on_fp, "small", "thumb", "preview")


def test_corrupt_large_fallback_rawlab_rule_and_small_phase_continues(library, tmp_path):
    from .conftest import make_program, with_config
    # A. 自动修图 1600 坏了、480 完好：无 RawLab 保留小图与宽高；有 RawLab 清空宽高等重做
    for name in ("no_rl", "with_rl"):
        make_photo(library.root / f"{name}.jpg", seed=61 if name == "no_rl" else 62)
        (library.root / f"{name}.arw").write_bytes(f"raw-{name}".encode())
    library.index()
    settings.update(library.store, {"auto_adjust": True})
    fps = {}
    for name in ("no_rl", "with_rl"):
        cid, fp = library.store.conn.execute(
            "SELECT c.id, c.fingerprint FROM photos p JOIN files f ON f.id=p.meta_file_id JOIN contents c ON c.id=f.content_id WHERE p.stem=?",
            (name,)).fetchone()
        fps[name] = (cid, fp)
        with library.store.tx() as c:
            c.execute("INSERT INTO adjustments VALUES(?, 'fake-rl', '2025-01-01', 1, 300, 200, '{}', '[]', '#223344', 0)", (cid,))

    # 1）未配置 RawLab：用 480 转出 adjusted-small/thumb，删坏 1600，保留 adjustments 宽高
    t1, l1 = _write_legacy_jpegs(library.store, fps["no_rl"][1], (200, 50, 50), adjusted=True)
    l1.write_bytes(b"broken-adjusted-1600")
    ctx = Context(library.store, threading.Event())
    try:
        while preview.migrate(ctx, limit=16, budget=8.0):
            pass
    finally:
        ctx.close()
    assert not t1.exists() and not l1.exists()
    assert library.store.has_previews(fps["no_rl"][1], "adjusted-small", "adjusted-thumb")
    assert library.store.conn.execute("SELECT width FROM adjustments WHERE content_id=?", (fps["no_rl"][0],)).fetchone()[0] == 300

    # 2）配置了 RawLab：删坏 1600 后清掉宽高等重做（保留配方）
    fake_rl = make_program(tmp_path / "rl", 'import json, sys; print(json.dumps({"ok": True, "result": {"commands": ["info", "auto_adjust"]}}))')
    with_config(library.store, rawlab=fake_rl)
    t2, l2 = _write_legacy_jpegs(library.store, fps["with_rl"][1], (50, 200, 50), adjusted=True)
    l2.write_bytes(b"broken-adjusted-1600")
    with library.store.tx() as c:
        c.execute("DELETE FROM state WHERE key='migrate_done'")
    ctx = Context(library.store, threading.Event())
    try:
        while preview.migrate(ctx, limit=16, budget=8.0):
            pass
    finally:
        ctx.close()
    assert not t2.exists() and not l2.exists()
    assert library.store.conn.execute("SELECT width, recipe FROM adjustments WHERE content_id=?", (fps["with_rl"][0],)).fetchone()[:] == (None, "{}")

    # B. 首桶全坏（done == 0）时小图阶段绝不提前退出，必须把后续桶的好小图一次转完
    root = library.store.cfg.data_dir / "previews"
    (root / "00").mkdir(parents=True, exist_ok=True)
    for i in range(2):
        (root / "00" / f"00deadbeef{i:06x}.thumb.jpg").write_bytes(b"corrupt")
    (root / "ff").mkdir(parents=True, exist_ok=True)
    good_thumb = root / "ff" / "ffgood0000000001.thumb.jpg"
    Image.new("RGB", (320, 240), (90, 180, 120)).save(good_thumb, "JPEG")
    with library.store.tx() as c:
        c.execute("DELETE FROM state WHERE key='migrate_done'")
    ctx = Context(library.store, threading.Event())
    try:
        assert preview.migrate(ctx, limit=2, budget=8.0) == 1
    finally:
        ctx.close()
    assert not good_thumb.exists()
    assert library.store.has_previews("ffgood0000000001", "small", "thumb")


def test_mixed_200_legacy_migration_end_to_end(library, cfg, client, tmp_path):
    """200 张混合旧图（正常、坏大图、坏小图、全坏、离线、自动修图），转完逐张核对且重启不重扫。"""
    from pinejay import adjust
    from .conftest import make_program, with_config
    from .test_adjust import FAKE as FAKE_RAWLAB

    off_dir = tmp_path / "off_200"
    off_dir.mkdir()
    # 160 张在线普通 + 10 张在线 RAW+JPG（自动修图）+ 30 张离线
    for i in range(160):
        make_photo(library.root / f"on_{i:03d}.jpg", size=(400, 300), seed=1000 + i)
    for i in range(10):
        make_photo(library.root / f"raw_{i:02d}.jpg", size=(400, 300), seed=2000 + i)
        (library.root / f"raw_{i:02d}.arw").write_bytes(f"raw-data-{i}".encode())
    for i in range(30):
        make_photo(off_dir / f"off_{i:02d}.jpg", size=(400, 300), seed=3000 + i)

    __import__("pinejay.folders", fromlist=["add"]).add(library.store, str(off_dir), "外接盘200")
    rl_bin = make_program(tmp_path / "rawlab200", FAKE_RAWLAB.format(supported=1))
    with_config(library.store, rawlab=rl_bin)
    library.index()
    settings.update(library.store, {"auto_adjust": True})
    ctx = Context(library.store, threading.Event())
    try:
        while adjust.run(ctx, 32):
            pass
    finally:
        ctx.close()

    # 收集每张照片的指纹并全部转成旧 JPEG 目录结构，再注入各类损坏
    rows = library.store.conn.execute("""SELECT p.id, p.stem, c.fingerprint AS fp, rc.fingerprint AS raw_fp
                                         FROM photos p JOIN contents c ON c.id=p.content_id
                                         LEFT JOIN files rf ON rf.id=p.meta_file_id
                                         LEFT JOIN contents rc ON rc.id=rf.content_id AND rf.kind='raw'""").fetchall()
    assert len(rows) == 200
    by_stem = {r["stem"]: r for r in rows}

    for r in rows:
        t_p, l_p = _write_legacy_jpegs(library.store, r["fp"], (80, 120, 160))
        stem = r["stem"]
        if stem.startswith("on_"):
            idx = int(stem.split("_")[1])
            if idx < 20:       # 坏大图 + 好小图
                l_p.write_bytes(b"bad-large")
            elif idx < 40:     # 好大图 + 坏小图
                t_p.write_bytes(b"bad-thumb")
            elif idx < 55:     # 全坏
                t_p.write_bytes(b"bad-thumb")
                l_p.write_bytes(b"bad-large")
        elif stem.startswith("off_"):
            idx = int(stem.split("_")[1])
            if idx < 10:       # 离线：坏大图 + 好小图
                l_p.write_bytes(b"bad-large")
            elif idx < 15:     # 离线：全坏
                t_p.write_bytes(b"bad-thumb")
                l_p.write_bytes(b"bad-large")
        if r["raw_fp"]:
            at_p, al_p = _write_legacy_jpegs(library.store, r["raw_fp"], (240, 30, 30), adjusted=True)
            idx = int(stem.split("_")[1])
            if idx < 5:        # 自动修图：坏大图 + 好小图（配了 RawLab，应重做）
                al_p.write_bytes(b"bad-adj-large")
    with library.store.tx() as c:
        c.execute("UPDATE contents SET color=NULL")
        c.execute("UPDATE adjustments SET color=NULL")

    # 断开离线盘
    unplugged = tmp_path / "off_200_unplugged"
    off_dir.rename(unplugged)
    with library.store.tx() as c:
        c.execute("INSERT OR REPLACE INTO folder_state(folder_id, status, message, files, scanned_at) SELECT id, 'offline', '离线', 30, '2025-01-01' FROM u.folders WHERE name='外接盘200'")

    # 跑完旧图迁移 + 在线重做（files + adjust）
    ctx = Context(library.store, threading.Event())
    try:
        while preview.migrate(ctx, limit=32, budget=8.0):
            pass
    finally:
        ctx.close()
    library.index()
    ctx = Context(library.store, threading.Event())
    try:
        while adjust.run(ctx, 32):
            pass
    finally:
        ctx.close()

    # 1. 旧 previews/ 目录应已完全清空，不剩任何旧文件
    assert not (cfg.data_dir / "previews").exists()

    # 2. 逐张核对：全部 170 张在线照片（含 10 张 RAW）三档齐全且可解码；10 张 RAW 自动修图三档齐全
    for i in range(160):
        fp = by_stem[f"on_{i:03d}"]["fp"]
        assert library.store.has_previews(fp, "small", "thumb", "preview"), f"on_{i:03d} 缺档位"
        assert library.store.conn.execute("SELECT preview_edge, color FROM contents WHERE fingerprint=?", (fp,)).fetchone()[:] == (1600, library.store.conn.execute("SELECT color FROM contents WHERE fingerprint=?", (fp,)).fetchone()[0])
        assert library.store.conn.execute("SELECT color FROM contents WHERE fingerprint=?", (fp,)).fetchone()[0] is not None
    for i in range(10):
        r = by_stem[f"raw_{i:02d}"]
        assert library.store.has_previews(r["fp"], "small", "thumb", "preview")
        assert library.store.has_previews(r["raw_fp"], "adjusted-small", "adjusted-thumb", "adjusted")

    # 3. 逐张核对 30 张离线照片：0..9 坏大图但小档在（列表可显示）；10..14 全坏（无图不返回坏字节）；15..29 正常三档齐全
    for i in range(30):
        r = by_stem[f"off_{i:02d}"]
        edge, color = library.store.conn.execute("SELECT preview_edge, color FROM contents WHERE fingerprint=?", (r["fp"],)).fetchone()
        if i < 10:
            assert edge is None and color is not None
            assert library.store.has_previews(r["fp"], "small", "thumb")
            assert client.get(f"/api/v1/photos/{r['id']}/small").status_code == 200
            assert client.get(f"/api/v1/photos/{r['id']}/preview").status_code == 404
        elif i < 15:
            assert edge is None and color is None
            assert client.get(f"/api/v1/photos/{r['id']}/small").status_code == 404
        else:
            assert edge == 1600 and color is not None
            assert library.store.has_previews(r["fp"], "small", "thumb", "preview")

    # 4. 重启后不再重复扫描迁移
    library.store.close()
    library.store = Store(cfg)
    assert preview.migration_pending(library.store) is False

    # 5. 插回离线盘扫描，原来坏掉的 15 张离线照片也全部从原片补齐三档
    unplugged.rename(off_dir)
    library.index()
    for i in range(30):
        fp = by_stem[f"off_{i:02d}"]["fp"]
        assert library.store.has_previews(fp, "small", "thumb", "preview"), f"off_{i:02d} 重连后未补齐"


def _make_large(library, limit=100) -> int:
    ctx = Context(library.store, threading.Event())
    try:
        return preview.run_large(ctx, limit)
    finally:
        ctx.close()


def test_memory_is_given_back_after_each_big_picture(tmp_path, monkeypatch):
    """子进程一直开着，不还的话几个加起来能占掉一台 NAS 的三分之一内存；读坏的文件也一样要还。"""
    given = []
    monkeypatch.setattr(preview, "_malloc_trim", given.append)
    make_photo(tmp_path / "wide.jpg", seed=1, size=(4200, 2800))
    (tmp_path / "bad.jpg").write_bytes(b"x")
    task = {"kind": "jpeg", "orientation": None, "edge": 1600, "exiftool": None}
    assert preview.make_large({**task, "path": str(tmp_path / "wide.jpg")})["ok"] and given == [0]
    assert not preview.make_large({**task, "path": str(tmp_path / "bad.jpg")})["ok"] and given == [0, 0]
    monkeypatch.setattr(preview, "_malloc_trim", None)  # 没有这个功能的系统
    assert preview.make_large({**task, "path": str(tmp_path / "wide.jpg")})["ok"]


def test_big_originals_get_a_tier_for_4k_screens(library, client):
    make_photo(library.root / "wide.jpg", seed=1, size=(4200, 2800))
    make_photo(library.root / "tall.jpg", seed=2, size=(3000, 4000))
    make_photo(library.root / "small.jpg", seed=3)
    library.index()
    before = {r["fingerprint"]: (r["preview_sha"], r["width"]) for r in library.store.conn.execute("SELECT fingerprint, preview_sha, width FROM contents")}
    assert client.get(f"/api/v1/photos/{library.id('wide.jpg')}").json()["large_url"] is None
    assert _make_large(library) == 3 and _make_large(library) == 0
    # 横片在 3840×2160 的屏幕上正好一点对一点，竖片长边 2560；1600 那档一点没动
    avif = {"Accept": "image/avif,*/*"}
    for name, size in (("wide.jpg", (3240, 2160)), ("tall.jpg", (1920, 2560))):
        d = client.get(f"/api/v1/photos/{library.id(name)}").json()
        r = client.get(d["large_url"], headers=avif)
        assert r.headers["content-type"] == "image/avif" and "immutable" in r.headers["cache-control"]
        assert Image.open(io.BytesIO(r.content)).size == size
        assert max(Image.open(io.BytesIO(client.get(d["preview_url"], headers=avif).content)).size) == 1600
    assert client.get(d["large_url"], headers={"Accept": "image/jpeg"}).headers["content-type"] == "image/jpeg"
    small = library.id("small.jpg")
    assert client.get(f"/api/v1/photos/{small}").json()["large_url"] is None
    assert Image.open(io.BytesIO(client.get(f"/api/v1/photos/{small}/large").content)).size == (320, 240)
    assert _make_large(library) == 0, "看过一次不够大的，不会反复重看"
    assert before == {r["fingerprint"]: (r["preview_sha"], r["width"]) for r in library.store.conn.execute("SELECT fingerprint, preview_sha, width FROM contents")}


def test_missing_large_picture_falls_back_and_is_made_again(library, client):
    make_photo(library.root / "wide.jpg", size=(4200, 2800))
    library.index()
    _make_large(library)
    url = client.get(f"/api/v1/photos/{library.id('wide.jpg')}").json()["large_url"]
    fp = library.store.conn.execute("SELECT fingerprint FROM contents").fetchone()[0]
    _delete_previews(library.store, fp, "large")
    r = client.get(url)
    assert max(Image.open(io.BytesIO(r.content)).size) == 1600 and "immutable" not in r.headers["cache-control"]
    assert _make_large(library) == 1
    assert max(Image.open(io.BytesIO(client.get(url).content)).size) == 3240


def test_large_pictures_wait_when_the_disk_is_nearly_full(library, monkeypatch):
    make_photo(library.root / "wide.jpg", size=(4200, 2800))
    library.index()
    monkeypatch.setattr(preview.shutil, "disk_usage", lambda _: namedtuple("U", "total used free")(10 ** 12, 10 ** 12, 10 ** 9))
    with pytest.raises(models.ModelMissing, match="硬盘空间不够"):
        _make_large(library)
    assert library.store.conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
