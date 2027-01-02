"""RawLab 修图成片的上传、并发/中断处理、预览优先级、下载、重建与性能测试。"""
import asyncio
import hashlib
import io
import logging
import os
import sqlite3
import statistics
import threading
import time
from urllib.parse import unquote

import pytest
from PIL import Image
from starlette.testclient import TestClient

from pinejay import adjust, app as app_mod, edits, preview, search, settings, similar, userdata
from pinejay.indexer import Indexer
from pinejay.store import Store, USER_VERSION

from .conftest import client_for, make_photo, reset_db

ZERO_FP = "0" * 32


def jpg_digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def make_jpeg_bytes(color: tuple[int, int, int], size: tuple[int, int] = (400, 300), quality: int = 92) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def avg_rgb(data: bytes) -> tuple[int, int, int]:
    with Image.open(io.BytesIO(data)) as im:
        return im.convert("RGB").resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))


def file_row(lib, rel_path: str):
    row = lib.store.conn.execute(
        "SELECT f.id, f.photo_id, c.fingerprint FROM files f JOIN contents c ON c.id=f.content_id WHERE f.rel_path=?",
        (rel_path,)).fetchone()
    assert row, f"找不到文件 {rel_path}"
    return row


@pytest.fixture
def env(library):
    make_photo(library.root / "京都/晴空.jpg", seed=1, taken="2024-06-01T10:00:00", gps=(35.01, 135.77))
    make_photo(library.root / "京都/原片.jpg", seed=2, taken="2024-06-02T10:00:00")
    library.index()
    with client_for(library.store) as client:
        library.client = client
        yield library


def test_render_upload_download_versioning_and_clear(env, monkeypatch):
    c = env.client
    row = file_row(env, "京都/晴空.jpg")
    fid, pid, fp = row["id"], row["photo_id"], row["fingerprint"]

    # 未建编辑记录：404；非法的查询参数、格式、大小限制与安全检查
    small_jpg = make_jpeg_bytes((220, 40, 40), (320, 240))
    assert c.put(f"/api/v1/edits/{fp}/render?version=1&full=true", content=small_jpg, headers={"Content-Type": "image/jpeg"}).status_code == 404
    assert c.get(f"/api/v1/files/{fid}/edited").status_code == 404
    assert c.get(f"/api/v1/files/{fid}/edited").json()["error"]["code"] == "not_ready"

    # 先写入 v1 编辑
    assert c.put(f"/api/v1/edits/{fp}", json={
        "expected_version": 0, "state": {"exp": 0.5},
        "summary": {"look": "Classic Chrome", "monochrome": False, "hdr": False, "local_adjustments": False},
    }).status_code == 200

    # Gate 与参数校验：只对 render 放行 image/jpeg；其他接口依然要求 JSON；来源和登录照旧
    assert c.put(f"/api/v1/edits/{fp}/render?version=1", content=small_jpg, headers={"Content-Type": "application/json"}).status_code == 415
    assert c.put(f"/api/v1/edits/{fp}", content=small_jpg, headers={"Content-Type": "image/jpeg"}).status_code == 415
    assert c.put(f"/api/v1/edits/{fp}/render?version=1", content=small_jpg,
                 headers={"Content-Type": "image/jpeg", "Origin": "https://evil.example"}).status_code == 403
    assert c.put(f"/api/v1/edits/{fp}/render?version=1", content=small_jpg,
                 headers={"Content-Type": "image/jpeg", "Sec-Fetch-Site": "cross-site"}).status_code == 403
    with TestClient(app_mod.build(env.store, Indexer(env.store), token="test-secret")) as unauth:
        assert unauth.put(f"/api/v1/edits/{fp}/render?version=1", content=small_jpg,
                          headers={"Content-Type": "image/jpeg"}).status_code == 401
    assert c.put(f"/api/v1/edits/{fp}/render", content=small_jpg, headers={"Content-Type": "image/jpeg"}).status_code == 400
    assert c.put(f"/api/v1/edits/{fp}/render?version=0", content=small_jpg, headers={"Content-Type": "image/jpeg"}).status_code == 400
    assert c.put(f"/api/v1/edits/{fp}/render?version=1&full=maybe", content=small_jpg, headers={"Content-Type": "image/jpeg"}).status_code == 400
    assert c.put(f"/api/v1/edits/{fp}/render?version=1&bogus=1", content=small_jpg, headers={"Content-Type": "image/jpeg"}).status_code == 400
    assert c.put(f"/api/v1/edits/{fp}/render?version=2", content=small_jpg, headers={"Content-Type": "image/jpeg"}).status_code == 409

    # 解不开的字节、非 JPEG、截断 JPEG、像素超限都返回 400，且不留文件
    png_buf = io.BytesIO()
    Image.new("RGB", (40, 40), (10, 20, 30)).save(png_buf, "PNG")
    for bad in (b"", b"not-an-image", png_buf.getvalue(), small_jpg[:len(small_jpg) // 2]):
        r = c.put(f"/api/v1/edits/{fp}/render?version=1&full=true", content=bad, headers={"Content-Type": "image/jpeg"})
        assert r.status_code == 400
    monkeypatch.setattr(preview.Image, "MAX_IMAGE_PIXELS", 1000)
    assert c.put(f"/api/v1/edits/{fp}/render?version=1&full=true", content=small_jpg, headers={"Content-Type": "image/jpeg"}).status_code == 400
    monkeypatch.setattr(preview.Image, "MAX_IMAGE_PIXELS", 400_000_000)
    renders_dir = env.store.cfg.data_dir / "renders"
    assert not renders_dir.exists() or all(p.is_dir() for p in renders_dir.rglob("*"))

    # 超过 80 MB（测试用较小阈值模拟流式拒收与 Content-Length 拒收）返回 413 且不留文件
    monkeypatch.setattr(app_mod, "MAX_RENDER_BODY", 2048)
    monkeypatch.setattr(edits, "MAX_RENDER_BYTES", 2048)
    big_jpg = make_jpeg_bytes((100, 120, 140), (800, 600), quality=95)
    assert len(big_jpg) > 2048
    assert c.put(f"/api/v1/edits/{fp}/render?version=1&full=true", content=big_jpg, headers={"Content-Type": "image/jpeg"}).status_code == 413
    assert not renders_dir.exists() or all(p.is_dir() for p in renders_dir.rglob("*"))
    monkeypatch.setattr(app_mod, "MAX_RENDER_BODY", 80 * 2 ** 20)
    monkeypatch.setattr(edits, "MAX_RENDER_BYTES", 80 * 2 ** 20)

    # 先传小图版（full=false）：列表和大图立即生效，但下载全尺寸返回 404 not_ready
    r_small = c.put(f"/api/v1/edits/{fp}/render?version=1&full=false", content=small_jpg, headers={"Content-Type": "image/jpeg"})
    assert r_small.status_code == 200
    d_small_dig = jpg_digest(small_jpg)
    assert r_small.json()["full"] is False and r_small.json()["version"] == 1 and r_small.json()["digest"] == d_small_dig
    assert env.store.has_previews(edits.render_preview_key(fp, d_small_dig), "edited", "edited-thumb", "edited-small")
    d_small = c.get(f"/api/v1/photos/{pid}").json()
    assert d_small["render"] == {
        "version": 1, "current": True, "full": False,
        "width": 320, "height": 240, "size": len(small_jpg), "download_url": None,
    }
    assert "view=edited" in d_small["preview_url"] and d_small_dig in d_small["preview_url"]
    assert c.get(f"/api/v1/files/{fid}/edited").status_code == 404
    assert c.get(f"/api/v1/files/{fid}/edited").json()["error"]["code"] == "not_ready"

    # 再传同一版本的全尺寸裁切图（600x300 绿色）：网址版本变化，旧文件和旧预览被清理，宽高随之改变，全尺寸可下载
    full_v1 = make_jpeg_bytes((30, 210, 40), (600, 300), quality=92)
    dig_v1 = jpg_digest(full_v1)
    r_full = c.put(f"/api/v1/edits/{fp}/render?version=1&full=true", content=full_v1, headers={"Content-Type": "image/jpeg"})
    assert r_full.status_code == 200
    assert env.store.cfg.render_path(fp, dig_v1).read_bytes() == full_v1
    assert not env.store.cfg.render_path(fp, d_small_dig).exists()
    assert env.store.get_preview(edits.render_preview_key(fp, d_small_dig), "edited") is None
    d_v1 = c.get(f"/api/v1/photos/{pid}").json()
    assert d_v1["preview_url"] != d_small["preview_url"] and dig_v1 in d_v1["preview_url"]
    assert (d_v1["width"], d_v1["height"]) == (600, 300)
    assert d_v1["render"] == {
        "version": 1, "current": True, "full": True,
        "width": 600, "height": 300, "size": len(full_v1), "download_url": f"/api/v1/files/{fid}/edited",
    }

    # 同一版本重复传，结果与网址一致
    r_dup = c.put(f"/api/v1/edits/{fp}/render?version=1&full=true", content=full_v1, headers={"Content-Type": "image/jpeg"})
    assert r_dup.status_code == 200
    assert c.get(f"/api/v1/photos/{pid}").json()["preview_url"] == d_v1["preview_url"]
    assert env.store.cfg.render_path(fp, dig_v1).read_bytes() == full_v1

    # 预览图确实是绿色成片，且 view=original 照旧看原图，支持 AVIF/JPEG 协商与 304
    edited_resp = c.get(d_v1["preview_url"], headers={"Accept": "image/avif,image/webp,*/*"})
    assert edited_resp.status_code == 200 and edited_resp.headers["content-type"] == "image/avif"
    assert "immutable" in edited_resp.headers["cache-control"]
    g_r, g_g, g_b = avg_rgb(edited_resp.content)
    assert g_g > 180 and g_r < 80
    assert c.get(d_v1["preview_url"], headers={"Accept": "image/avif", "If-None-Match": edited_resp.headers["etag"]}).status_code == 304
    jpeg_fallback = c.get(d_v1["preview_url"], headers={"Accept": "image/jpeg"})
    assert jpeg_fallback.status_code == 200 and jpeg_fallback.headers["content-type"] == "image/jpeg"

    orig_resp = c.get(f"/api/v1/photos/{pid}/preview?view=original", headers={"Accept": "image/jpeg"})
    assert orig_resp.status_code == 200
    assert avg_rgb(orig_resp.content) != (g_r, g_g, g_b)

    # 下载修好的全尺寸图：中文名 原名-已修.jpg、HEAD、Range 206、ETag 304
    head = c.head(f"/api/v1/files/{fid}/edited")
    assert head.status_code == 200 and head.headers["content-type"] == "image/jpeg"
    assert "晴空-已修.jpg" in unquote(head.headers["content-disposition"])
    dl = c.get(f"/api/v1/files/{fid}/edited")
    assert dl.status_code == 200 and dl.content == full_v1
    part = c.get(f"/api/v1/files/{fid}/edited", headers={"Range": "bytes=0-99"})
    assert part.status_code == 206 and len(part.content) == 100 and part.content == full_v1[:100]
    assert c.get(f"/api/v1/files/{fid}/edited", headers={"If-None-Match": dl.headers["etag"]}).status_code == 304

    # 编辑升到 v2 但新图还没传到：先显示 v1 的图，current=False；再传 v1 返回 409；传 v2 换新网址
    assert c.put(f"/api/v1/edits/{fp}", json={"expected_version": 1, "state": {"exp": 1.0}}).status_code == 200
    d_stale = c.get(f"/api/v1/photos/{pid}").json()
    assert d_stale["preview_url"] == d_v1["preview_url"]
    assert d_stale["render"]["version"] == 1 and d_stale["render"]["current"] is False
    assert c.put(f"/api/v1/edits/{fp}/render?version=1&full=true", content=full_v1, headers={"Content-Type": "image/jpeg"}).status_code == 409

    full_v2 = make_jpeg_bytes((30, 60, 220), (500, 500), quality=92)
    dig_v2 = jpg_digest(full_v2)
    assert c.put(f"/api/v1/edits/{fp}/render?version=2&full=true", content=full_v2, headers={"Content-Type": "image/jpeg"}).status_code == 200
    d_v2 = c.get(f"/api/v1/photos/{pid}").json()
    assert d_v2["preview_url"] != d_v1["preview_url"] and dig_v2 in d_v2["preview_url"]
    assert d_v2["render"]["version"] == 2 and d_v2["render"]["current"] is True
    b_r, b_g, b_b = avg_rgb(c.get(d_v2["preview_url"], headers={"Accept": "image/jpeg"}).content)
    assert b_b > 180 and b_g < 90

    # 清除编辑：u.renders、磁盘文件、previews.db 里的 edited* 一起删，再传 render 返回 409
    assert c.delete(f"/api/v1/edits/{fp}?expected_version=2").status_code == 200
    assert env.store.conn.execute("SELECT 1 FROM u.renders WHERE fingerprint=?", (fp,)).fetchone() is None
    assert not env.store.cfg.render_path(fp, dig_v2).exists()
    for kind in edits.EDITED_PREVIEW_KINDS:
        assert env.store.get_preview(edits.render_preview_key(fp, dig_v2), kind) is None
    assert c.put(f"/api/v1/edits/{fp}/render?version=3&full=true", content=full_v2, headers={"Content-Type": "image/jpeg"}).status_code == 409
    assert c.get(f"/api/v1/files/{fid}/edited").status_code == 404
    d_cleared = c.get(f"/api/v1/photos/{pid}").json()
    assert d_cleared["render"] is None and "view=original" in d_cleared["preview_url"]


def test_render_priority_over_auto_adjust_and_covers(library):
    """有手动修好的图时优先于自动修图，封面与地图同步切换，清除后退回自动修图。"""
    make_photo(library.root / "shot.jpg", seed=5, taken="2024-07-01T12:00:00", gps=(35.01, 135.77))
    library.index()
    row = file_row(library, "shot.jpg")
    pid, fp = row["photo_id"], row["fingerprint"]
    cid = library.store.conn.execute("SELECT content_id FROM photos WHERE id=?", (pid,)).fetchone()[0]

    # 写入一份自动修图结果并开启 auto_adjust
    adj_im = Image.new("RGB", (400, 300), (220, 200, 20))
    size, color, _, blobs = preview.encode_tiers(adj_im, 320, 480, 1600, adjusted=True)
    library.store.put_previews([(fp, k, m, d, s) for k, m, d, s in blobs])
    settings.update(library.store, {"auto_adjust": True})
    with library.store.tx() as c:
        c.execute("INSERT INTO adjustments VALUES(?,?,?,?,?,?,?,?,?,0)",
                  (cid, "rawlab-auto-1", "2024-07-01T12:00:00", 1, *size, '{"edits":{"exposure":{"ev":0.5}}}', "[]", color))

    with client_for(library.store) as client:
        aid = client.post("/api/v1/albums", json={"title": "封面测试", "photo_ids": [pid]}).json()["id"]
        assert "view=adjusted" in client.get(f"/api/v1/photos/{pid}").json()["preview_url"]
        assert "view=adjusted" in client.get(f"/api/v1/albums/{aid}").json()["cover_url"]

        # 上传手动修图成片后，详情、列表、相册封面、文件夹封面、地图圆圈都改用 view=edited
        assert client.put(f"/api/v1/edits/{fp}", json={"expected_version": 0, "state": {"k": 1}}).status_code == 200
        edited_jpg = make_jpeg_bytes((20, 190, 200), (420, 280))
        assert client.put(f"/api/v1/edits/{fp}/render?version=1&full=true", content=edited_jpg, headers={"Content-Type": "image/jpeg"}).status_code == 200

        d = client.get(f"/api/v1/photos/{pid}").json()
        assert "view=edited" in d["preview_url"] and d["adjusted"] is False
        assert "view=edited" in client.get("/api/v1/photos").json()["photos"][0]["small_url"]
        assert "view=edited" in client.get(f"/api/v1/albums/{aid}").json()["cover_url"]
        assert "view=edited" in client.get("/api/v1/folders").json()["folders"][0]["cover_thumb_url"]
        assert "view=edited" in client.get("/api/v1/photos/map?zoom=4").json()["points"][0]["thumb_url"]
        # 仍可显式要 original 或 adjusted
        assert client.get(f"/api/v1/photos/{pid}/preview?view=original", headers={"Accept": "image/jpeg"}).status_code == 200
        adj_r = client.get(f"/api/v1/photos/{pid}/preview?view=adjusted", headers={"Accept": "image/jpeg"})
        assert adj_r.status_code == 200 and avg_rgb(adj_r.content)[0] > 180

        # 清除手动编辑后退回自动修图
        assert client.delete(f"/api/v1/edits/{fp}?expected_version=1").status_code == 200
        assert "view=adjusted" in client.get(f"/api/v1/photos/{pid}").json()["preview_url"]


def test_upload_interruption_leaves_no_partial_file(env, caplog):
    """上传中途断开时静默返回 499 不记错误堆栈，既不破坏已有成片，也不在 renders/ 留下临时或半截文件。"""
    row = file_row(env, "京都/晴空.jpg")
    fp = row["fingerprint"]
    assert env.client.put(f"/api/v1/edits/{fp}", json={"expected_version": 0, "state": {"v": 1}}).status_code == 200
    v1_jpg = make_jpeg_bytes((40, 180, 60), (400, 300))
    dig_v1 = jpg_digest(v1_jpg)
    assert env.client.put(f"/api/v1/edits/{fp}/render?version=1&full=true", content=v1_jpg, headers={"Content-Type": "image/jpeg"}).status_code == 200
    assert env.client.put(f"/api/v1/edits/{fp}", json={"expected_version": 1, "state": {"v": 2}}).status_code == 200

    asgi = app_mod.build(env.store, Indexer(env.store), token="test-secret")
    v2_half = make_jpeg_bytes((200, 50, 50), (400, 300))[:500]
    messages = iter([
        {"type": "http.request", "body": v2_half, "more_body": True},
        {"type": "http.disconnect"},
    ])
    sent = []

    async def receive():
        return next(messages)

    async def send(msg):
        sent.append(msg)

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "PUT", "scheme": "http",
        "path": f"/api/v1/edits/{fp}/render", "raw_path": f"/api/v1/edits/{fp}/render".encode(),
        "query_string": b"version=2&full=true", "root_path": "", "client": ("127.0.0.1", 12345), "server": ("127.0.0.1", 80),
        "headers": [(b"host", b"127.0.0.1"), (b"authorization", b"Bearer test-secret"), (b"content-type", b"image/jpeg")],
    }
    with caplog.at_level(logging.ERROR):
        asyncio.run(asgi(scope, receive, send))

    assert any(m.get("type") == "http.response.start" and m.get("status") == 499 for m in sent)
    assert not [rec for rec in caplog.records if rec.levelno >= logging.ERROR]
    # 旧成片完整保留，renders/ 根目录和子目录都没有残留 .tmp 文件
    target = env.store.cfg.render_path(fp, dig_v1)
    assert target.read_bytes() == v1_jpg
    assert [p.name for p in target.parent.iterdir()] == [target.name]
    assert not [p for p in (env.store.cfg.data_dir / "renders").iterdir() if p.is_file()]
    assert env.store.conn.execute("SELECT version, digest FROM u.renders WHERE fingerprint=?", (fp,)).fetchone()[:2] == (1, dig_v1)


def test_concurrent_uploads_two_versions(env, monkeypatch):
    """并发传 v1 和 v2：v1 解码期间编辑已升到 v2 并传完，v1 提交时必须 409，不能把 v2 盖成旧图。"""
    row = file_row(env, "京都/晴空.jpg")
    fp = row["fingerprint"]
    assert env.client.put(f"/api/v1/edits/{fp}", json={"expected_version": 0, "state": {"v": 1}}).status_code == 200

    v1_jpg = make_jpeg_bytes((220, 30, 30), (300, 200))
    v2_jpg = make_jpeg_bytes((30, 50, 230), (500, 400))
    dig_v2 = jpg_digest(v2_jpg)
    v1_entered = threading.Event()
    release_v1 = threading.Event()
    orig_decode = edits._decode_render_jpeg
    first_call = {"done": False}

    def slow_first_decode(path, cfg):
        res = orig_decode(path, cfg)
        if not first_call["done"] and res[0] == 300:
            first_call["done"] = True
            v1_entered.set()
            release_v1.wait(timeout=5)
        return res

    monkeypatch.setattr(edits, "_decode_render_jpeg", slow_first_decode)
    v1_status = {}

    def upload_v1():
        with client_for(env.store) as c1:
            r = c1.put(f"/api/v1/edits/{fp}/render?version=1&full=true", content=v1_jpg, headers={"Content-Type": "image/jpeg"})
            v1_status["code"] = r.status_code

    t = threading.Thread(target=upload_v1)
    t.start()
    assert v1_entered.wait(timeout=5)

    # 在 v1 还没提交前把编辑升到 v2 并上传 v2
    assert env.client.put(f"/api/v1/edits/{fp}", json={"expected_version": 1, "state": {"v": 2}}).status_code == 200
    r2 = env.client.put(f"/api/v1/edits/{fp}/render?version=2&full=true", content=v2_jpg, headers={"Content-Type": "image/jpeg"})
    assert r2.status_code == 200

    release_v1.set()
    t.join(timeout=5)
    assert v1_status["code"] == 409
    target = env.store.cfg.render_path(fp, dig_v2)
    assert target.read_bytes() == v2_jpg
    assert [p.name for p in target.parent.iterdir()] == [target.name]
    ren = env.store.conn.execute("SELECT version, width, height, digest FROM u.renders WHERE fingerprint=?", (fp,)).fetchone()
    assert tuple(ren) == (2, 500, 400, dig_v2)


def test_previews_db_rebuild_library_rebuild_and_v5_upgrade(env):
    """previews.db 删掉后能从 renders/ 重做；重建 library.db 后成片照常可用；v5 旧 user.db 平滑升级到 v6。"""
    row = file_row(env, "京都/晴空.jpg")
    fid, pid, fp = row["id"], row["photo_id"], row["fingerprint"]
    cid, old_sha = env.store.conn.execute("SELECT id, preview_sha FROM contents WHERE fingerprint=?", (fp,)).fetchone()
    assert env.client.put(f"/api/v1/edits/{fp}", json={"expected_version": 0, "state": {"v": 1}}).status_code == 200
    edited_jpg = make_jpeg_bytes((20, 210, 80), (480, 320))
    dig = jpg_digest(edited_jpg)
    pkey = edits.render_preview_key(fp, dig)
    assert env.client.put(f"/api/v1/edits/{fp}/render?version=1&full=true", content=edited_jpg, headers={"Content-Type": "image/jpeg"}).status_code == 200
    # 确认原图 preview_sha 未变动（看图描述、向量、人脸仍只用原图算，不会因修图重跑）
    assert env.store.conn.execute("SELECT preview_sha FROM contents WHERE id=?", (cid,)).fetchone()[0] == old_sha

    # 1) 删掉 previews.db，接口访问即时从 renders/ 重建三档预览，renders/ 文件完好
    cfg = env.store.cfg
    env.store.close()
    reset_db(cfg.previews_db)
    env.store = Store(cfg)
    assert cfg.render_path(fp, dig).read_bytes() == edited_jpg
    with client_for(env.store) as c2:
        resp = c2.get(f"/api/v1/photos/{pid}/preview", headers={"Accept": "image/jpeg"})
        assert resp.status_code == 200 and avg_rgb(resp.content)[1] > 180
        assert env.store.has_previews(pkey, "edited", "edited-thumb", "edited-small")

    # 2) 再删一次 previews.db，跑一轮 index_once 也能主动补齐三档预览
    env.store.close()
    reset_db(cfg.previews_db)
    env.store = Store(cfg)
    env.index()
    assert env.store.has_previews(pkey, "edited", "edited-thumb", "edited-small")

    # 3) 删掉 library.db 重建后，编辑与成片凭指纹自动接回
    env.rebuild()
    env.index()
    new_row = file_row(env, "京都/晴空.jpg")
    with client_for(env.store) as c3:
        d = c3.get(f"/api/v1/photos/{new_row['photo_id']}").json()
        assert d["render"]["version"] == 1 and d["render"]["full"] is True
        assert "view=edited" in d["preview_url"] and dig in d["preview_url"]
        dl = c3.get(f"/api/v1/files/{new_row['id']}/edited")
        assert dl.status_code == 200 and dl.content == edited_jpg

    # 4) v5 旧库升级到最新版本
    env.store.close()
    conn = sqlite3.connect(cfg.user_db)
    conn.executescript(
        "ALTER TABLE sessions DROP COLUMN role_id; DROP TABLE roles; ALTER TABLE albums DROP COLUMN description; DROP TABLE renders; DROP TABLE shares; ALTER TABLE sessions DROP COLUMN role; ALTER TABLE folders DROP COLUMN family_hidden; ALTER TABLE marks DROP COLUMN tucked;"
    )
    conn.execute("PRAGMA user_version=5")
    conn.commit()
    conn.close()
    env.store = Store(cfg)
    assert env.store.conn.execute("PRAGMA u.user_version").fetchone()[0] == USER_VERSION
    assert env.store.conn.execute("SELECT COUNT(*) FROM u.renders").fetchone()[0] == 0


def test_render_step_failures_reconcile_restore_and_dual_missing(env, monkeypatch, tmp_path):
    """在每一步之间模拟出错，验证旧图/新图始终一致、对账与恢复备份清理、双缺图触发原图重做。"""
    c = env.client
    row = file_row(env, "京都/晴空.jpg")
    fid, pid, fp = row["id"], row["photo_id"], row["fingerprint"]
    assert c.put(f"/api/v1/edits/{fp}", json={"expected_version": 0, "state": {"v": 1}}).status_code == 200
    v1_jpg = make_jpeg_bytes((30, 210, 40), (600, 300), quality=92)
    dig_v1 = jpg_digest(v1_jpg)
    pkey_v1 = edits.render_preview_key(fp, dig_v1)
    assert c.put(f"/api/v1/edits/{fp}/render?version=1&full=true", content=v1_jpg, headers={"Content-Type": "image/jpeg"}).status_code == 200
    d_v1 = c.get(f"/api/v1/photos/{pid}").json()

    # 升到 v2，准备一份完全不同的红图 v2_jpg
    assert c.put(f"/api/v1/edits/{fp}", json={"expected_version": 1, "state": {"v": 2}}).status_code == 200
    v2_jpg = make_jpeg_bytes((220, 40, 40), (320, 240), quality=92)
    dig_v2 = jpg_digest(v2_jpg)
    pkey_v2 = edits.render_preview_key(fp, dig_v2)

    def assert_v1_intact():
        assert env.store.cfg.render_path(fp, dig_v1).read_bytes() == v1_jpg
        assert env.store.has_previews(pkey_v1, *edits.EDITED_PREVIEW_KINDS)
        cur = c.get(f"/api/v1/photos/{pid}").json()
        assert cur["preview_url"] == d_v1["preview_url"]
        assert avg_rgb(c.get(cur["preview_url"], headers={"Accept": "image/jpeg"}).content)[1] > 180
        assert c.get(f"/api/v1/files/{fid}/edited").content == v1_jpg

    # 步骤 1→2 之间失败：os.replace 抛错
    real_replace = os.replace
    monkeypatch.setattr(os, "replace", lambda src, dst: (_ for _ in ()).throw(OSError("disk full")))
    assert c.put(f"/api/v1/edits/{fp}/render?version=2&full=true", content=v2_jpg, headers={"Content-Type": "image/jpeg"}).status_code == 500
    monkeypatch.setattr(os, "replace", real_replace)
    assert not [p for p in (env.store.cfg.data_dir / "renders").iterdir() if p.is_file()]
    assert_v1_intact()

    # 步骤 2→3 之间失败：put_previews 抛错（新文件已落盘但旧文件/旧预览/DB 都未被污染）
    real_put_previews = env.store.put_previews
    monkeypatch.setattr(env.store, "put_previews", lambda items: (_ for _ in ()).throw(sqlite3.OperationalError("previews full")))
    assert c.put(f"/api/v1/edits/{fp}/render?version=2&full=true", content=v2_jpg, headers={"Content-Type": "image/jpeg"}).status_code == 500
    monkeypatch.setattr(env.store, "put_previews", real_put_previews)
    assert_v1_intact()
    assert env.store.cfg.render_path(fp, dig_v2).is_file()
    # 刚落盘不到 1 小时的无主文件对账时保留；超过 1 小时才清理
    edits.rebuild_missing_renders(env.store, orphan_age_s=3600)
    assert env.store.cfg.render_path(fp, dig_v2).is_file()
    old_t = time.time() - 4000
    os.utime(env.store.cfg.render_path(fp, dig_v2), (old_t, old_t))
    edits.rebuild_missing_renders(env.store, orphan_age_s=3600)
    assert not env.store.cfg.render_path(fp, dig_v2).exists()

    # 步骤 3→4 之间失败：写 u.renders 时数据库报错（新文件与新预览已写，但 DB 仍指旧图、不污染旧缓存）
    real_tx = env.store.tx

    def fail_tx():
        raise sqlite3.OperationalError("user.db busy")

    monkeypatch.setattr(env.store, "tx", fail_tx)
    assert c.put(f"/api/v1/edits/{fp}/render?version=2&full=false", content=v2_jpg, headers={"Content-Type": "image/jpeg"}).status_code == 500
    monkeypatch.setattr(env.store, "tx", real_tx)
    assert_v1_intact()
    assert env.store.cfg.render_path(fp, dig_v2).is_file()
    assert env.store.has_previews(pkey_v2, *edits.EDITED_PREVIEW_KINDS)
    # 超过 1 小时后，无主文件与无主预览一起清掉
    os.utime(env.store.cfg.render_path(fp, dig_v2), (old_t, old_t))
    env.store.preview_conn.execute("UPDATE previews SET sha=? WHERE fingerprint=?", (str(int(old_t)), pkey_v2))
    edits.rebuild_missing_renders(env.store, orphan_age_s=3600)
    assert not env.store.cfg.render_path(fp, dig_v2).exists()
    assert env.store.get_preview(pkey_v2, "edited") is None

    # 步骤 4→5 之间失败：删除旧预览抛错，上传依然 200 成功、新图生效，旧预览待超 1 小时后对账清掉
    real_del_previews = env.store.delete_previews
    monkeypatch.setattr(env.store, "delete_previews", lambda *a, **kw: (_ for _ in ()).throw(sqlite3.OperationalError("locked")))
    assert c.put(f"/api/v1/edits/{fp}/render?version=2&full=true", content=v2_jpg, headers={"Content-Type": "image/jpeg"}).status_code == 200
    monkeypatch.setattr(env.store, "delete_previews", real_del_previews)
    d_v2 = c.get(f"/api/v1/photos/{pid}").json()
    assert dig_v2 in d_v2["preview_url"] and c.get(f"/api/v1/files/{fid}/edited").content == v2_jpg
    assert env.store.get_preview(pkey_v1, "edited") is not None
    env.store.preview_conn.execute("UPDATE previews SET sha=? WHERE fingerprint=?", (str(int(old_t)), pkey_v1))
    edits.rebuild_missing_renders(env.store, orphan_age_s=3600)
    assert env.store.get_preview(pkey_v1, "edited") is None

    # 清除编辑时数据库已提交，后续删预览出错只记日志、不报 500
    bak = userdata.backup(env.store.cfg)
    monkeypatch.setattr(env.store, "delete_previews", lambda *a, **kw: (_ for _ in ()).throw(sqlite3.OperationalError("locked")))
    assert c.delete(f"/api/v1/edits/{fp}?expected_version=2").status_code == 200
    monkeypatch.setattr(env.store, "delete_previews", real_del_previews)
    assert env.store.conn.execute("SELECT 1 FROM u.renders WHERE fingerprint=?", (fp,)).fetchone() is None

    # 恢复带 u.renders 的备份但磁盘 renders/ 已被删：重开 Store 即对账清掉失效记录，退回“正在准备”
    cfg = env.store.cfg
    env.store.close()
    userdata.restore(cfg, bak)
    env.store = Store(cfg)
    assert env.store.conn.execute("SELECT COUNT(*) FROM u.renders").fetchone()[0] == 0
    with client_for(env.store) as c2:
        env.index()
        d_restored = c2.get(f"/api/v1/photos/{pid}").json()
        assert d_restored["edited"] is True and d_restored["render"] is None
        assert "view=original" in d_restored["preview_url"]
        assert c2.get(f"/api/v1/files/{fid}/edited").status_code == 404

    # 修好的图和原图预览同时缺失：请求预览时补调 _forget_preview 清掉 preview_edge，触发原图预览重做
    assert env.store.conn.execute("SELECT preview_edge FROM contents WHERE fingerprint=?", (fp,)).fetchone()[0] is not None
    with client_for(env.store) as c3:
        assert c3.put(f"/api/v1/edits/{fp}/render?version=2&full=true", content=v2_jpg, headers={"Content-Type": "image/jpeg"}).status_code == 200
        # 人为把成片文件、修图预览与原图预览一起删掉
        cfg.render_path(fp, dig_v2).unlink()
        env.store.delete_previews(pkey_v2, *edits.EDITED_PREVIEW_KINDS)
        env.store.delete_previews(fp, "small", "thumb", "preview")
        assert c3.get(f"/api/v1/photos/{pid}/preview").status_code == 404
        assert env.store.conn.execute("SELECT preview_edge FROM contents WHERE fingerprint=?", (fp,)).fetchone()[0] is None


def test_raw_jpeg_pair_uses_file_rank_without_borrowing(library):
    """RAW+JPEG 同组照片按 _file_rank 定出主编辑文件：主编辑文件没成片时显示原图，不借用另一个文件的成片。"""
    make_photo(library.root / "pair.jpg", seed=31, taken="2024-08-01T10:00:00")
    (library.root / "pair.ARW").write_bytes(b"RAW-HEADER-" + b"x" * 8000)
    library.index()
    jpg_row = file_row(library, "pair.jpg")
    raw_row = file_row(library, "pair.ARW")
    assert jpg_row["photo_id"] == raw_row["photo_id"]
    pid = jpg_row["photo_id"]

    with client_for(library.store) as c:
        # 1) 先修 JPEG 并上传成片：唯一已编辑文件就是 JPEG，显示 JPEG 成片
        assert c.put(f"/api/v1/edits/{jpg_row['fingerprint']}", json={
            "expected_version": 0, "state": {"m": 1}, "summary": {"look": "Acros", "monochrome": True},
        }).status_code == 200
        jpg_render = make_jpeg_bytes((40, 40, 40), (400, 300))
        assert c.put(f"/api/v1/edits/{jpg_row['fingerprint']}/render?version=1&full=true",
                     content=jpg_render, headers={"Content-Type": "image/jpeg"}).status_code == 200
        d1 = c.get(f"/api/v1/photos/{pid}").json()
        assert d1["file"]["id"] == jpg_row["id"]
        assert d1["render"]["current"] is True and d1["render"]["download_url"] == f"/api/v1/files/{jpg_row['id']}/edited"
        assert "view=edited" in d1["preview_url"]

        # 2) 再修 RAW（按 _file_rank 优先于 JPEG）但暂未传 RAW 成片：不能借用 JPEG 成片！
        assert c.put(f"/api/v1/edits/{raw_row['fingerprint']}", json={
            "expected_version": 0, "state": {"m": 2}, "summary": {"look": "Velvia"},
        }).status_code == 200
        d2 = c.get(f"/api/v1/photos/{pid}").json()
        assert d2["file"]["id"] == raw_row["id"]
        assert d2["render"] is None
        assert "view=original" in d2["preview_url"]
        listed = c.get("/api/v1/photos?limit=10").json()["photos"][0]
        assert "view=original" in listed["small_url"]

        # 3) 传上 RAW 的成片后，立刻切到 RAW 成片与 RAW 下载地址
        raw_render = make_jpeg_bytes((20, 200, 120), (500, 350))
        assert c.put(f"/api/v1/edits/{raw_row['fingerprint']}/render?version=1&full=true",
                     content=raw_render, headers={"Content-Type": "image/jpeg"}).status_code == 200
        d3 = c.get(f"/api/v1/photos/{pid}").json()
        assert d3["render"]["current"] is True and d3["render"]["download_url"] == f"/api/v1/files/{raw_row['id']}/edited"
        assert jpg_digest(raw_render) in d3["preview_url"]


def test_burst_cover_updates_only_on_edit_state_toggle(library):
    """连拍照片编辑从无到有、从有到无时交给后台更新连拍封面，普通再次保存不触发。"""
    # 构造 3 张连拍，第 2 张最清晰，初始由第 2 张当封面
    for i, sec in enumerate((0, 1, 2)):
        make_photo(library.root / f"burst/b{i}.jpg", seed=77, taken=f"2024-09-01T10:00:0{sec}")
    library.index()
    rows = [file_row(library, f"burst/b{i}.jpg") for i in range(3)]
    with library.store.tx() as c:
        for r, sharp in zip(rows, (10.0, 90.0, 20.0)):
            c.execute("UPDATE contents SET sharp=? WHERE fingerprint=?", (sharp, r["fingerprint"]))
    similar.refresh(library.store)
    p0, p1, p2 = (r["photo_id"] for r in rows)
    assert library.store.conn.execute("SELECT like_of FROM photos WHERE id=?", (p0,)).fetchone()[0] == p1
    assert library.store.conn.execute("SELECT like_of FROM photos WHERE id=?", (p1,)).fetchone()[0] is None

    # 关掉定时扫描，启动真实后台 Indexer，并记录 refresh_similar 触发次数
    settings.update(library.store, {"scan_interval_minutes": 0})
    idx = Indexer(library.store)
    calls = {"similar": 0, "scan": 0}
    orig_refresh = idx.refresh_similar
    orig_trigger = idx.trigger
    idx.refresh_similar = lambda: (calls.__setitem__("similar", calls["similar"] + 1), orig_refresh())[1]
    idx.trigger = lambda *a, **kw: (calls.__setitem__("scan", calls["scan"] + 1), orig_trigger(*a, **kw))[1]
    idx.files.thread.start()
    try:
        built = app_mod.build(library.store, idx, "t" * 43)
        with TestClient(built, base_url="http://127.0.0.1:8686", headers={"Authorization": f"Bearer {'t' * 43}"}) as c:
            def wait_cover(want_cover_id):
                for _ in range(80):
                    like_of = library.store.conn.execute("SELECT like_of FROM photos WHERE id=?", (want_cover_id,)).fetchone()[0]
                    other = p1 if want_cover_id == p0 else p0
                    other_of = library.store.conn.execute("SELECT like_of FROM photos WHERE id=?", (other,)).fetchone()[0]
                    if like_of is None and other_of == want_cover_id:
                        return True
                    time.sleep(0.05)
                return False

            # 1) 从无到有：触发 refresh_similar（不触发全盘扫描），连拍封面切到 p0
            assert c.put(f"/api/v1/edits/{rows[0]['fingerprint']}", json={"expected_version": 0, "state": {"v": 1}}).status_code == 200
            assert calls["similar"] == 1 and calls["scan"] == 0
            assert wait_cover(p0), "修过连拍非封面张后，后台应把连拍封面切到这张"

            # 2) 普通再次保存（v1→v2）：不能再触发 refresh_similar
            assert c.put(f"/api/v1/edits/{rows[0]['fingerprint']}", json={"expected_version": 1, "state": {"v": 2}}).status_code == 200
            assert calls["similar"] == 1 and calls["scan"] == 0

            # 3) 从有到无（清除编辑）：触发 refresh_similar，连拍封面恢复为最清楚的 p1
            assert c.delete(f"/api/v1/edits/{rows[0]['fingerprint']}?expected_version=2").status_code == 200
            assert calls["similar"] == 2 and calls["scan"] == 0
            assert wait_cover(p1), "清除编辑后，后台应恢复最清楚的连拍封面"
    finally:
        idx.close()


def test_timeline_query_plan_skips_edits_and_renders(library):
    """时间线查询不触碰 u.edits / u.renders，且返回总数正确。"""
    make_photo(library.root / "a.jpg", seed=1, taken="2024-06-01T10:00:00")
    make_photo(library.root / "b.jpg", seed=2, taken="2024-06-02T10:00:00")
    library.index()
    conn = library.store.conn
    fp = conn.execute("SELECT fingerprint FROM contents LIMIT 1").fetchone()[0]
    with library.store.tx() as c:
        c.execute(
            "INSERT INTO u.edits(fingerprint, version, seq, cleared, state, unknown_slices, updated_at) VALUES(?,1,1,0,'{}','{}','2024-06-01T00:00:00')",
            (fp,))
        c.execute(
            "INSERT INTO u.renders(fingerprint, version, full, width, height, size, color, digest, created_at) VALUES(?,1,1,1600,1200,500000,'#123456','0123456789abcdef','2024-06-01T00:00:00')",
            (fp,))
    where, args = search.build_where({})
    tl_plan = " ".join(r["detail"] for r in conn.execute(
        f"EXPLAIN QUERY PLAN SELECT substr(p.taken_at,1,7), COUNT(*) FROM {search._source(where)} WHERE {where} GROUP BY 1 ORDER BY 1 DESC", args))
    assert "edits" not in tl_plan and "renders" not in tl_plan
    assert search.timeline(conn, {})["total"] == 2


@pytest.mark.timing
def test_70k_photos_500_edits_home_and_timeline_overhead_under_5ms(cfg):
    """7 万张照片里 500 条编辑时，首页和时间线查询多花不超过 5 毫秒。"""
    store = Store(cfg)
    n_photos, n_edits = 70_000, 500
    with store.tx() as c:
        c.execute("INSERT INTO u.folders(id, path, name, exclude, added_at) VALUES(1, '/photos', 'photos', '[]', '2024-01-01T00:00:00')")
        c.execute("INSERT INTO folder_state(folder_id, status, files, scanned_at) VALUES(1, 'online', ?, '2024-01-01T00:00:00')", (n_photos,))
        contents_rows = [(i, f"{i:032x}", "2024-01-01T00:00:00", 1600, 1200, 1600, "#808080") for i in range(1, n_photos + 1)]
        c.executemany("INSERT INTO contents(id, fingerprint, added_at, width, height, preview_edge, color) VALUES(?,?,?,?,?,?,?)", contents_rows)
        photos_rows = [
            (i, 1, "2024", f"img_{i:06d}", i, i, i, "jpg", 0, "2024-01-01T00:00:00",
             f"202{i % 5}-{(i % 12) + 1:02d}-{(i % 28) + 1:02d}T12:{i % 60:02d}:00", "camera")
            for i in range(1, n_photos + 1)
        ]
        c.executemany(
            "INSERT INTO photos(id, folder_id, dir, stem, meta_file_id, preview_file_id, content_id, formats, has_raw, added_at, taken_at, taken_src) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            photos_rows)
        files_rows = [(i, 1, f"2024/img_{i:06d}.jpg", "2024", f"img_{i:06d}.jpg", ".jpg", "jpeg", 1000, 1.0, i, i, "primary")
                      for i in range(1, n_photos + 1)]
        c.executemany(
            "INSERT INTO files(id, folder_id, rel_path, dir, name, ext, kind, size, mtime, content_id, photo_id, role) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            files_rows)

    def measure(fn, runs=15):
        fn()  # 预热页缓存
        samples = []
        for _ in range(runs):
            t0 = time.perf_counter()
            fn()
            samples.append((time.perf_counter() - t0) * 1000)
        return min(samples)

    conn = store.conn
    top_300 = [p["id"] for p in search.page(conn, {}, "newest", None, 300)["photos"]]
    top_100 = top_300[:100]
    base_fetch_100 = measure(lambda: search._fetch(conn, top_100))
    base_fetch_300 = measure(lambda: search._fetch(conn, top_300))

    # 写入 500 条编辑与 500 条成片（覆盖首页前 100 张里的一批以及分散在全库的一批）
    chosen = list(dict.fromkeys([*top_100[:20], *range(1, n_photos + 1, n_photos // n_edits)]))[:n_edits]
    with store.tx() as c:
        c.executemany(
            "INSERT INTO u.edits(fingerprint, version, seq, cleared, state, unknown_slices, updated_at) VALUES(?,1,?,0,'{}','{}','2024-06-01T00:00:00')",
            [(f"{pid:032x}", idx) for idx, pid in enumerate(chosen, 1)])
        c.executemany(
            "INSERT INTO u.renders(fingerprint, version, full, width, height, size, color, digest, created_at) VALUES(?,1,1,1600,1200,500000,'#123456',?,'2024-06-01T00:00:00')",
            [(f"{pid:032x}", f"{pid:016x}") for pid in chosen])

    after_fetch_100 = measure(lambda: search._fetch(conn, top_100))
    after_fetch_300 = measure(lambda: search._fetch(conn, top_300))
    render_300 = measure(lambda: search._photo_renders(conn, top_300))
    # 时间线查询不触碰 u.edits / u.renders，确认计划里无多余扫描且结果正常
    where, args = search.build_where({})
    tl_plan = " ".join(r["detail"] for r in conn.execute(
        f"EXPLAIN QUERY PLAN SELECT substr(p.taken_at,1,7), COUNT(*) FROM {search._source(where)} WHERE {where} GROUP BY 1 ORDER BY 1 DESC", args))
    assert "edits" not in tl_plan and "renders" not in tl_plan
    assert search.timeline(conn, {})["total"] == n_photos
    store.close()

    assert after_fetch_100 - base_fetch_100 <= 5.0, f"首页 100 张多花了 {after_fetch_100 - base_fetch_100:.2f}ms（前 {base_fetch_100:.2f}ms，后 {after_fetch_100:.2f}ms）"
    assert after_fetch_300 - base_fetch_300 <= 5.0, f"首页 300 张多花了 {after_fetch_300 - base_fetch_300:.2f}ms（前 {base_fetch_300:.2f}ms，后 {after_fetch_300:.2f}ms）"
    assert render_300 <= 5.0, f"_photo_renders(300) 耗时 {render_300:.2f}ms"


def test_indexer_video_batch_yields_for_similar_and_scan_then_resumes(library, monkeypatch):
    """正在补视频时，连拍重算和手动扫描都能及时插进来；连拍重算不触发整盘扫描，也不让视频停在一半不再继续。"""
    from pinejay import indexer as idx_mod

    settings.update(library.store, {"scan_interval_minutes": 0})
    events: list[str] = []
    remaining_videos = [3]
    in_video_1 = threading.Event()
    allow_video_1 = threading.Event()
    in_video_2 = threading.Event()
    allow_video_2 = threading.Event()
    all_done = threading.Event()
    scan_count = {"n": 0}

    def fake_index_once(store, accept_missing=(), stop=None, report=lambda **kw: None, *, include_videos=True):
        scan_count["n"] += 1
        events.append(f"scan#{scan_count['n']}")
        return {"folders": {}, "stopped": False}

    def fake_video_batch(store, stop, report=lambda **kw: None, *, budget=None, yield_check=None, since=None):
        if remaining_videos[0] <= 0:
            return 0
        if remaining_videos[0] == 3:
            events.append("video#1-start")
            in_video_1.set()
            assert allow_video_1.wait(timeout=5)
            assert yield_check and yield_check(), "连拍重算应立刻让当前视频批感知并让出"
            remaining_videos[0] -= 1
            return 1
        if remaining_videos[0] == 2:
            events.append("video#2-start")
            in_video_2.set()
            assert allow_video_2.wait(timeout=5)
            assert yield_check and yield_check(), "手动扫描应立刻让当前视频批感知并让出"
            remaining_videos[0] -= 1
            return 1
        events.append("video#3-done")
        remaining_videos[0] -= 1
        all_done.set()
        return 1

    def fake_similar_refresh(store):
        events.append("similar")

    monkeypatch.setattr(idx_mod, "index_once", fake_index_once)
    monkeypatch.setattr(idx_mod, "index_video_batch", fake_video_batch)
    monkeypatch.setattr(similar, "refresh", fake_similar_refresh)

    idx = Indexer(library.store)
    idx._scan_due.set()
    idx.files.wake.set()
    idx.files.thread.start()
    try:
        # 1) 正在跑第 1 批视频时插进连拍重算：必须不引起整盘扫描，做完连拍重算后继续跑第 2 批视频
        assert in_video_1.wait(timeout=5)
        idx.refresh_similar()
        allow_video_1.set()
        assert in_video_2.wait(timeout=5), f"连拍重算后视频未继续，事件序列：{events}"
        assert scan_count["n"] == 1, f"连拍重算不应引起整盘扫描：{events}"
        assert "similar" in events

        # 2) 正在跑第 2 批视频时插进手动扫描：必须跳出跑第 2 次扫描，然后继续把第 3 批视频补完
        idx.trigger()
        allow_video_2.set()
        assert all_done.wait(timeout=5), f"手动扫描后剩余视频未继续，事件序列：{events}"
        assert scan_count["n"] == 2
        assert events == ["scan#1", "video#1-start", "similar", "video#2-start", "scan#2", "video#3-done"]
    finally:
        idx.close()
