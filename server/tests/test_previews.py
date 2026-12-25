"""三档预览图、previews.db 存储、旧图后台转换、压缩与缓存测试。"""
import io
import os
import shutil
import sqlite3
import threading
from collections import namedtuple

import numpy as np
import pytest
from PIL import Image

from pinejay import auth, embed, models, people, preview, settings, userdata, vision, vocab
from pinejay.indexer import Context, Indexer
from pinejay.store import Store

from .conftest import make_photo


def _write_legacy_jpegs(store, fp: str, color: tuple[int, int, int], *, adjusted: bool = False) -> tuple[os.PathLike, os.PathLike]:
    """按旧版目录结构写出一套 480 / 1600 JPEG，并删掉 previews.db 里的对应记录。"""
    thumb_kind = "adjusted-thumb" if adjusted else "thumb"
    large_kind = "adjusted" if adjusted else "preview"
    small_kind = "adjusted-small" if adjusted else "small"
    store.delete_previews(fp, small_kind, thumb_kind, large_kind)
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
    for i in range(3):
        make_photo(library.root / f"d{i}.jpg", seed=i + 10)
    library.index()
    fps = [r[0] for r in library.store.conn.execute("SELECT fingerprint FROM contents ORDER BY id")]
    legacy = [_write_legacy_jpegs(library.store, fp, (80, 90, 100)) for fp in fps]

    Usage = namedtuple("Usage", "total used free")
    monkeypatch.setattr(shutil, "disk_usage", lambda _: Usage(10_000_000_000, 9_950_000_000, 50_000_000))

    indexer = Indexer(library.store)
    ctx = Context(library.store, threading.Event())
    try:
        indexer._insight_round(ctx)
    finally:
        ctx.close()

    assert indexer.status()["insight"]["preview_problem"] == preview.LOW_SPACE_MSG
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
        conn.executescript("ALTER TABLE contents DROP COLUMN color; ALTER TABLE adjustments DROP COLUMN color; PRAGMA user_version=6;")
    conn.close()

    # 重新打开：自动升到 v7 并建 previews.db，再跑完整转换
    library.store = Store(cfg)
    assert library.store.conn.execute("PRAGMA user_version").fetchone()[0] == 7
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
    library.store.delete_previews(fp)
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
        conn.executescript("ALTER TABLE contents DROP COLUMN color; ALTER TABLE adjustments DROP COLUMN color; PRAGMA user_version=6;")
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
