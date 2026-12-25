"""原图下载接口测试：Range/If-Range/ETag、中文文件名、令牌与 Cookie、路径越界与异常状态。"""
import os
from urllib.parse import unquote

import pytest
from starlette.testclient import TestClient

from pinejay import app, auth, folders
from pinejay.indexer import Indexer

from .conftest import BASE, make_photo


def test_original_download_detail_headers_range_and_if_range(library, client):
    raw_path = library.root / "旅行" / "西湖日落.ARW"
    jpg_path = library.root / "旅行" / "西湖日落.jpg"
    make_photo(jpg_path, seed=1, taken="2024-05-01T18:00:00")
    raw_bytes = bytes(i % 251 for i in range(150_000))  # 超过 64 KB 分块大小，测流式分段
    raw_path.write_bytes(raw_bytes)
    library.index()

    pid = library.id("旅行/西湖日落.jpg")
    detail = client.get(f"/api/v1/photos/{pid}").json()
    assert len(detail["files"]) == 2
    by_kind = {f["kind"]: f for f in detail["files"]}
    raw_info, jpg_info = by_kind["raw"], by_kind["jpeg"]
    assert raw_info["id"] > 0 and raw_info["size"] == len(raw_bytes)
    assert raw_info["download_url"] == f"/api/v1/files/{raw_info['id']}/original"
    assert jpg_info["download_url"] == f"/api/v1/files/{jpg_info['id']}/original"

    # 完整下载 + 中文文件名 + ETag + Accept-Ranges + 流式分块（不整文件读进内存）
    with client.stream("GET", raw_info["download_url"]) as s:
        chunks = list(s.iter_bytes())
        assert s.status_code == 200 and b"".join(chunks) == raw_bytes
        assert len(chunks) >= 3 and max(len(c) for c in chunks) <= 65536
        headers = s.headers
    assert headers["accept-ranges"] == "bytes"
    assert headers["cache-control"] == "private, no-cache"
    cd = headers["content-disposition"]
    assert cd.startswith("attachment;") and "filename*=UTF-8''" in cd
    assert unquote(cd.split("filename*=UTF-8''", 1)[1]) == "西湖日落.ARW"
    etag = headers["etag"]
    assert etag.startswith('"') and not etag.startswith("W/")

    # HEAD 与 If-None-Match (304)
    head = client.head(raw_info["download_url"])
    assert head.status_code == 200 and int(head.headers["content-length"]) == len(raw_bytes) and head.headers["etag"] == etag
    assert client.get(raw_info["download_url"], headers={"If-None-Match": etag}).status_code == 304

    # 分段读取与断点续传（Range + If-Range）
    part1 = client.get(raw_info["download_url"], headers={"Range": "bytes=0-65535"})
    assert part1.status_code == 206 and part1.content == raw_bytes[:65536]
    assert part1.headers["content-range"] == f"bytes 0-65535/{len(raw_bytes)}"

    part2 = client.get(raw_info["download_url"], headers={"Range": "bytes=65536-", "If-Range": etag})
    assert part2.status_code == 206 and part2.content == raw_bytes[65536:]
    assert part1.content + part2.content == raw_bytes

    suffix = client.get(raw_info["download_url"], headers={"Range": "bytes=-100"})
    assert suffix.status_code == 206 and suffix.content == raw_bytes[-100:]

    # If-Range 不匹配时退回完整 200
    stale = client.get(raw_info["download_url"], headers={"Range": "bytes=0-99", "If-Range": '"old-etag"'})
    assert stale.status_code == 200 and stale.content == raw_bytes

    # 越界 Range 返回统一 JSON 416，格式不对返回统一 JSON 400
    oob = client.get(raw_info["download_url"], headers={"Range": f"bytes={len(raw_bytes)}-999999"})
    assert oob.status_code == 416 and oob.headers["content-range"] == f"bytes */{len(raw_bytes)}"
    assert oob.json()["error"]["code"] == "invalid_request"
    for bad_range in ("bytes=100-50", "bytes=abc-def", "items=0-10"):
        bad = client.get(raw_info["download_url"], headers={"Range": bad_range})
        assert bad.status_code == 400 and bad.json()["error"]["code"] == "invalid_request"

    # If-None-Match 与 Range 同时存在时优先返回 304（RFC 9110 §13.2.2）
    both = client.get(raw_info["download_url"], headers={"If-None-Match": etag, "Range": "bytes=0-15"})
    assert both.status_code == 304 and both.content == b""

    # 刚入库尚未算指纹时开始下载，identify 完成后 ETag 不变，If-Range 续传仍返回 206
    with library.store.tx() as c:
        c.execute("UPDATE files SET content_id=NULL WHERE id=?", (raw_info["id"],))
    before_id = client.get(raw_info["download_url"], headers={"Range": "bytes=0-1023"})
    assert before_id.status_code == 206 and before_id.headers["etag"] == etag
    library.index()
    resumed = client.get(raw_info["download_url"], headers={"Range": "bytes=1024-2047", "If-Range": before_id.headers["etag"]})
    assert resumed.status_code == 206 and resumed.content == raw_bytes[1024:2048]


def test_original_download_auth_cookie_and_bearer(library):
    jpg_path = library.root / "plain.jpg"
    make_photo(jpg_path, seed=2)
    library.index()
    fid = library.store.conn.execute("SELECT id FROM files").fetchone()[0]
    url = f"/api/v1/files/{fid}/original"

    auth.set_password(library.store, "correct-horse-battery")
    with TestClient(app.build(library.store, Indexer(library.store)), base_url=BASE) as c:
        assert c.get(url).status_code == 401
        # 网页 Cookie 登录可下载
        assert c.post("/api/v1/session", json={"password": "correct-horse-battery"}, headers={"Origin": BASE}).status_code == 200
        r_cookie = c.get(url, headers={"Sec-Fetch-Site": "same-origin"})
        assert r_cookie.status_code == 200 and r_cookie.content == jpg_path.read_bytes()
        assert r_cookie.headers["content-disposition"] == 'attachment; filename="plain.jpg"'
        # 设备长期令牌（RawLab）可下载且无需 Cookie
        tok = c.post("/api/v1/session", json={"password": "correct-horse-battery", "device": "RawLab"}, headers={"Origin": BASE}).json()["token"]
        c.cookies.clear()
        r_tok = c.get(url, headers={"Authorization": f"Bearer {tok}"})
        assert r_tok.status_code == 200 and r_tok.content == jpg_path.read_bytes()


def test_original_download_errors_offline_missing_changed_and_unregistered(library, client, tmp_path):
    p1 = library.root / "a.jpg"
    p2 = library.root / "b.jpg"
    make_photo(p1, seed=3)
    make_photo(p2, seed=4)
    library.index()
    f1 = library.store.conn.execute("SELECT id FROM files WHERE rel_path='a.jpg'").fetchone()[0]
    f2 = library.store.conn.execute("SELECT id FROM files WHERE rel_path='b.jpg'").fetchone()[0]

    # 未登记文件
    r = client.get("/api/v1/files/999999/original")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"

    # 文件在磁盘上被改动（大小变化 / 修改时间变化）
    p1.write_bytes(p1.read_bytes() + b"extra")
    r = client.get(f"/api/v1/files/{f1}/original")
    assert r.status_code == 409 and r.json()["error"]["code"] == "file_changed"

    st = p2.stat()
    os.utime(p2, (st.st_atime, st.st_mtime + 10))
    r = client.get(f"/api/v1/files/{f2}/original")
    assert r.status_code == 409 and r.json()["error"]["code"] == "file_changed"

    # 文件不见了（文件夹仍在线）
    p2.unlink()
    r = client.get(f"/api/v1/files/{f2}/original")
    assert r.status_code == 404 and r.json()["error"]["code"] == "file_missing"

    # 父目录被删且同位置出现同名普通文件时，仍报 404 file_missing 而非 503 folder_offline
    sub_file = library.root / "nested/c.jpg"
    make_photo(sub_file, seed=12)
    library.index()
    f3 = library.store.conn.execute("SELECT id FROM files WHERE rel_path='nested/c.jpg'").fetchone()[0]
    sub_file.unlink()
    (library.root / "nested").rmdir()
    (library.root / "nested").write_bytes(b"not-a-dir")
    r = client.get(f"/api/v1/files/{f3}/original")
    assert r.status_code == 404 and r.json()["error"]["code"] == "file_missing"

    # 文件夹断开（未重扫前与重扫后均报 folder_offline）
    moved = tmp_path / "unplugged"
    os.rename(library.root, moved)
    r = client.get(f"/api/v1/files/{f1}/original")
    assert r.status_code == 503 and r.json()["error"]["code"] == "folder_offline"
    library.index()
    r = client.get(f"/api/v1/files/{f1}/original")
    assert r.status_code == 503 and r.json()["error"]["code"] == "folder_offline"

    # 移除文件夹后视为未登记
    os.rename(moved, library.root)
    folders.remove(library.store, library.folder_id)
    r = client.get(f"/api/v1/files/{f1}/original")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"


def test_original_download_blocks_symlinks_and_dotdot(library, client, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"top-secret")
    sub_photo = library.root / "sub" / "ok.jpg"
    make_photo(sub_photo, seed=5)
    library.index()
    fid = library.store.conn.execute("SELECT id FROM files WHERE rel_path='sub/ok.jpg'").fetchone()[0]

    # 1）文件本身被换成指向目录外的符号链接
    sub_photo.unlink()
    sub_photo.symlink_to(secret)
    r = client.get(f"/api/v1/files/{fid}/original")
    assert r.status_code == 403 and r.json()["error"]["code"] == "path_not_allowed"

    # 2）悬空符号链接也拦住
    sub_photo.unlink()
    sub_photo.symlink_to(tmp_path / "nonexistent")
    r = client.get(f"/api/v1/files/{fid}/original")
    assert r.status_code == 403 and r.json()["error"]["code"] == "path_not_allowed"

    # 3）父目录被换成指向目录外的符号链接
    sub_photo.unlink()
    (library.root / "sub").rmdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "ok.jpg").write_bytes(b"outside")
    (library.root / "sub").symlink_to(outside)
    r = client.get(f"/api/v1/files/{fid}/original")
    assert r.status_code == 403 and r.json()["error"]["code"] == "path_not_allowed"

    # 4）数据库里混入 .. 相对跳出路径也拦住
    for bad in ("../secret.txt", "sub/../../secret.txt", "/etc/passwd", "sub\\..\\secret.txt"):
        with library.store.tx() as c:
            c.execute("UPDATE files SET rel_path=? WHERE id=?", (bad, fid))
        r = client.get(f"/api/v1/files/{fid}/original")
        assert r.status_code == 403 and r.json()["error"]["code"] == "path_not_allowed"
