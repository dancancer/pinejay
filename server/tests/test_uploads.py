"""从手机、电脑传照片进收件箱。"""
import asyncio
import errno
import http.client
import io
import json
import os
import subprocess
import sys
import threading
import time
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import pytest
from PIL import Image, ImageEnhance

from pinejay import app as app_mod
from pinejay import auth, folders, settings, uploads
from pinejay.content import fingerprint
from pinejay.indexer import Indexer

from .conftest import client_for, make_photo
from .test_serve import spawn  # noqa: F401

BATCH = "2026-12-26 20.30.45"
BIN = {"Content-Type": "application/octet-stream"}
SAMPLES = Path(__file__).parents[2] / "web/src/lib/fingerprint.samples.json"


@pytest.fixture
def box(library, client, tmp_path):
    """图库里有一张照片，收件箱是另一个空文件夹。"""
    make_photo(library.root / "old.jpg", seed=1)
    library.inbox = tmp_path / "inbox"
    library.inbox.mkdir()
    library.inbox_id = folders.add(library.store, str(library.inbox))
    library.index()
    library.client = client
    assert client.patch("/api/v1/settings", json={"inbox_folder_id": library.inbox_id}).json()["inbox_folder_id"] == library.inbox_id
    return library


def photo(tmp_path, seed, **kw) -> bytes:
    return make_photo(tmp_path / f"made/{seed}.jpg", seed=seed, **kw).read_bytes()


def send(client, data, name="IMG_0001.jpg", batch=BATCH, **kw):
    return client.put("/api/v1/uploads", params={"batch": batch, "name": name, **kw}, content=data, headers=BIN)


def code(r):
    return r.status_code, r.json()["error"]["code"]


def tree(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


def asgi_put(library, messages, query=b"batch=2026-12-26%2020.30.45&name=a.jpg", token=b"Bearer s", built=None, **headers):
    """直接喂 ASGI 消息，模拟断开、不报长度这些浏览器里难以稳定重现的情况。返回 (状态码, 读了几次正文)。"""
    built = built or app_mod.build(library.store, Indexer(library.store), token="s")
    sent, reads = [], 0

    async def receive():
        nonlocal reads
        reads += 1
        return next(messages)

    async def out(m):
        sent.append(m)

    head = {"host": b"127.0.0.1", "content-type": b"application/octet-stream", "transfer-encoding": b"chunked", **({"authorization": token} if token else {}),
            **{k.replace("_", "-"): v for k, v in headers.items()}}
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "PUT", "scheme": "http", "path": "/api/v1/uploads",
             "raw_path": b"/api/v1/uploads", "query_string": query, "root_path": "", "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 80),
             "headers": [(k.encode(), v) for k, v in head.items()]}
    asyncio.run(built(scope, receive, out))
    return next(m["status"] for m in sent if m["type"] == "http.response.start"), reads


def test_fingerprint_samples_shared_with_the_web(tmp_path):
    """网页先算好指纹来问有没有，两边算得不一样就永远查不到。web/src/lib/fingerprint.test.ts 用同一份样本。"""
    for size, expected in json.loads(SAMPLES.read_text()):
        path = tmp_path / str(size)
        path.write_bytes(bytes((i * 31 + (i >> 8) * 7) & 255 for i in range(size)))
        assert fingerprint(path) == expected, size


def test_uploaded_photo_shows_up_in_the_library(box, tmp_path):
    taken = datetime(2019, 3, 4, 5, 6, 7)
    r = send(box.client, photo(tmp_path, 5, taken=None, make=None), modified=int(taken.timestamp() * 1000))
    assert r.status_code == 200 and r.json() == {"status": "saved", "folder_id": box.inbox_id, "dir": BATCH, "name": "IMG_0001.jpg"}
    assert tree(box.inbox) == [f"{BATCH}/IMG_0001.jpg"]
    assert (box.inbox / BATCH / "IMG_0001.jpg").stat().st_mtime == taken.timestamp()
    box.index()
    got = box.client.get("/api/v1/photos", params={"folder_id": box.inbox_id, "dir": BATCH}).json()["photos"]
    # 没有拍摄参数时按文件时间推测，不能用文件夹名里的上传日期
    assert [(p["taken"]["at"], p["taken"]["source"]) for p in got] == [("2019-03-04T05:06:07", "file")]
    # 原来的照片文件夹没有多出东西
    assert tree(box.root) == ["old.jpg"]


def test_future_file_time_is_ignored(box, tmp_path):
    before = time.time()
    assert send(box.client, photo(tmp_path, 5), modified=int((before + 86400) * 1000)).status_code == 200
    assert before - 5 < (box.inbox / BATCH / "IMG_0001.jpg").stat().st_mtime < time.time() + 5
    assert code(send(box.client, b"x", modified="-1"))[1] == "invalid_parameter"


@pytest.mark.parametrize(("name", "saved"), [
    ("../../old.jpg", "old.jpg"), ("/etc/a.JPG", "a.JPG"), ("..\\..\\b.heic", "b.heic"), ("C:\\x\\c.jpg", "c.jpg"), ("...jpg", "photo.jpg"),
    (".@#hidden.jpg", "hidden.jpg"), ("a\x00\n\x1f:*?\"<>|b.jpg", "ab.jpg"), ("NUL.jpg", "_NUL.jpg"), ("com1.x.png", "_com1.x.png"),
    ("尾巴. .jpg", "尾巴.jpg"), ("照" * 200 + ".mov", "照" * 60 + ".mov"),
])
def test_odd_names_stay_inside_the_batch_folder(box, tmp_path, name, saved):
    before = (box.root / "old.jpg").read_bytes()
    r = send(box.client, photo(tmp_path, 9), name)
    assert r.status_code == 200, r.text
    assert r.json()["name"] == saved and tree(tmp_path / "inbox") == [f"{BATCH}/{saved}"]
    assert (box.root / "old.jpg").read_bytes() == before


@pytest.mark.parametrize("name", ["", "a", "a.txt", "a.jpg.exe", "x.lrv", "x.xml", "x.thm", "jpg"])
def test_unknown_formats_are_refused(box, name):
    assert code(send(box.client, b"x", name)) == (415, "unsupported_file")
    assert tree(box.inbox) == []


@pytest.mark.parametrize("batch", ["", "..", "../x", "2026-12-26", "2026-13-26 20.30.45", "2026-12-26 20:30:45", "2026-12-26 20.30.45/..",
                                   "2026-12-26 20.30.45\n", "２０２６-12-26 20.30.45", " 2026-12-26 20.30.45"])
def test_batch_must_be_a_time(box, tmp_path, batch):
    assert code(send(box.client, b"x", batch=batch)) == (400, "invalid_parameter")
    assert list(box.inbox.iterdir()) == []


def test_same_name_never_overwrites(box, tmp_path):
    datas = [photo(tmp_path, i) for i in range(10, 14)]
    names = [send(box.client, d, n).json()["name"] for d, n in zip(datas, ["IMG_1.jpg", "IMG_1.jpg", "img_1.JPG", "IMG_1.jpg"])]
    assert names == ["IMG_1.jpg", "IMG_1 (2).jpg", "img_1 (3).JPG", "IMG_1 (4).jpg"]
    assert [(box.inbox / BATCH / n).read_bytes() for n in names] == datas
    box.index()
    assert box.client.get("/api/v1/photos", params={"folder_id": box.inbox_id, "dir": BATCH}).json()["total"] == 4


def test_same_name_at_the_same_time(box, tmp_path):
    datas = [photo(tmp_path, i) for i in range(20, 32)]
    with ThreadPoolExecutor(6) as ex:
        names = [r.json()["name"] for r in ex.map(lambda d: send(box.client, d), datas)]
    assert len(set(names)) == 12
    assert [(box.inbox / BATCH / n).read_bytes() for n in names] == datas


def test_same_photo_at_the_same_time_is_kept_once(box, tmp_path):
    data = photo(tmp_path, 5)
    with ThreadPoolExecutor(6) as ex:
        got = [r.json()["status"] for r in ex.map(lambda i: send(box.client, data, f"{i}.jpg", batch=f"2026-12-26 20.30.4{i % 2}"), range(6))]
    assert sorted(got) == ["exists"] * 5 + ["saved"]
    assert len(tree(box.inbox)) == 1 and len(list(box.inbox.iterdir())) == 1  # 一张都没存下的那批不留空文件夹


def test_raw_and_jpeg_pair_up_but_other_formats_do_not_merge(box, tmp_path):
    """RAW 和同名 JPEG 是同一张；HEIC 和 JPEG 主名相同，是编号转了一圈的两张不同照片。"""
    jpg, raw, other = photo(tmp_path, 1001), b"raw" * 500, photo(tmp_path, 1002)
    assert send(box.client, jpg, "DSC1.JPG").json()["name"] == "DSC1.JPG"
    assert send(box.client, raw, "DSC1.ARW").json()["name"] == "DSC1.ARW"
    assert send(box.client, other, "DSC1.png").json()["name"] == "DSC1 (2).png"
    assert send(box.client, b"raw" * 501, "DSC1.ARW").json()["name"] == "DSC1 (2).ARW"
    assert send(box.client, b"mov" * 500, "DSC1.MOV").json()["name"] == "DSC1.MOV"  # 实况照片的视频要和照片同名才认得出
    box.index()
    rows = box.store.conn.execute("SELECT p.stem, p.formats FROM photos p WHERE p.folder_id=? AND p.is_video=0 ORDER BY 1", (box.inbox_id,)).fetchall()
    assert [tuple(r) for r in rows] == [("dsc1", "arw,jpg"), ("dsc1 (2)", "arw,png")]


def test_same_name_in_two_batches_stays_two_photos(box, tmp_path):
    for i, batch in enumerate([BATCH, "2026-12-26 20.30.46"]):
        assert send(box.client, photo(tmp_path, 40 + i), batch=batch).json()["name"] == "IMG_0001.jpg"
    box.index()
    assert box.client.get("/api/v1/photos", params={"folder_id": box.inbox_id}).json()["total"] == 2


def test_already_in_library_is_skipped(box, tmp_path):
    data = (box.root / "old.jpg").read_bytes()
    fp = fingerprint(box.root / "old.jpg")
    ask = lambda **kw: bool(box.client.post("/api/v1/files/lookup", json={"fingerprints": [fp], **kw}).json()["matches"][fp])
    assert ask() and ask(on_disk=True)
    assert send(box.client, data).json() == {"status": "exists"}
    assert list(box.inbox.iterdir()) == []
    # 文件刚被删掉、还没重新扫描：不能说“库里已有”，否则用户会以为存好了
    (box.root / "old.jpg").unlink()
    assert ask() and not ask(on_disk=True)
    assert send(box.client, data).json()["status"] == "saved"
    # 整个文件夹没连上时没法核对，仍按有算
    box.index()
    box.inbox.rename(tmp_path / "unplugged")
    assert ask(on_disk=True)


def heic_in_library(box, tmp_path, name="IMG_4384.HEIC"):
    """库里放一张 iPhone 拍的 HEIC，返回它的画面和拍摄信息。"""
    import pillow_heif
    pillow_heif.register_heif_opener()
    with Image.open(make_photo(tmp_path / "made/phone.jpg", seed=77, make="Apple", model="iPhone 14 Pro Max", size=(1280, 960))) as im:
        exif = im.getexif()
        exif.get_ifd(0x8769)
        im.save(box.root / name, format="HEIF", quality=90, exif=exif.tobytes())
    box.index()
    # 没有 exiftool 时，这样造出来的 HEIC 读不出拍摄信息（iPhone 自己存的读得出），直接填上
    with box.store.tx() as c:
        c.execute("""UPDATE meta SET make='Apple', model='iPhone 14 Pro Max', camera_at='2024-05-01T10:00:00'
                     WHERE photo_id=(SELECT id FROM photos WHERE stem=?)""", (name.partition(".")[0].casefold(),))
    with Image.open(box.root / name) as im:
        return im.convert("RGB"), exif


def as_jpeg(im, exif, quality=95) -> bytes:
    out = io.BytesIO()
    im.save(out, "JPEG", quality=quality, exif=exif.tobytes())
    return out.getvalue()


def test_jpeg_the_iphone_made_from_a_heic_in_the_library_is_skipped(box, tmp_path):
    im, exif = heic_in_library(box, tmp_path)
    assert send(box.client, as_jpeg(im, exif), "IMG_4384.jpeg").json() == {"status": "exists"}
    assert list(box.inbox.iterdir()) == []
    # 原图刚被删掉：这张 JPEG 就是唯一的一份了，要存
    (box.root / "IMG_4384.HEIC").unlink()
    assert send(box.client, as_jpeg(im, exif), "IMG_4384.jpeg").json()["status"] == "saved"


@pytest.mark.parametrize("change", ["brighter", "retouched", "cropped", "another name", "another second", "another phone", "no info"])
def test_jpeg_that_only_resembles_a_heic_in_the_library_is_kept(box, tmp_path, change):
    im, exif = heic_in_library(box, tmp_path)
    name = "IMG_4384.jpeg"
    if change == "brighter":
        im = ImageEnhance.Brightness(im).enhance(1.05)
    elif change == "retouched":
        im.paste((255, 0, 255), (600, 400, 612, 412))
    elif change == "cropped":
        im = im.crop((0, 0, 1280, 720))
    elif change == "another name":
        name = "IMG_4385.jpeg"
    elif change == "another second":
        exif.get_ifd(0x8769)[0x9003] = "2024:05:01 10:00:01"
    elif change == "another phone":
        exif[0x0110] = "iPhone 15"
    else:
        exif = Image.Exif()
    assert send(box.client, as_jpeg(im, exif), name).json()["status"] == "saved"


def test_choosing_the_same_photo_again_before_the_scan(box, tmp_path):
    data = photo(tmp_path, 5)
    first = send(box.client, data).json()
    assert send(box.client, data).json() == first  # 回复丢了又传一遍，不算“已有”
    assert send(box.client, data, batch="2026-12-26 21.00.00").json() == {"status": "exists"}
    assert tree(box.inbox) == [f"{BATCH}/IMG_0001.jpg"]
    (box.inbox / BATCH / "IMG_0001.jpg").unlink()
    assert send(box.client, data, batch="2026-12-26 21.00.00").json()["status"] == "saved"


def test_interrupted_upload_leaves_nothing(box, tmp_path):
    part = {"type": "http.request", "body": photo(tmp_path, 5)[:300], "more_body": True}
    assert asgi_put(box, iter([part, {"type": "http.disconnect"}])) == (499, 2)
    assert list(box.inbox.iterdir()) == []
    assert code(send(box.client, b"")) == (400, "empty_file")
    assert list(box.inbox.iterdir()) == []


def test_leftovers_are_swept_at_startup(box):
    batch = box.inbox / BATCH
    batch.mkdir()
    other = box.inbox / "我的文件夹"
    other.mkdir()
    for p in (batch / ".pinejay-upload-1.part", box.inbox / ".pinejay-upload-2.part", other / ".pinejay-upload-3.part", box.inbox / ".keep"):
        p.write_bytes(b"x")
    uploads.sweep(box.store.conn)
    assert tree(box.inbox) == [".keep", "我的文件夹/.pinejay-upload-3.part"] and not batch.exists()


def test_too_large_is_refused_before_and_while_reading(box, monkeypatch):
    monkeypatch.setattr(uploads, "MAX_BYTES", 1000)
    assert code(send(box.client, b"x" * 1001)) == (413, "request_too_large")
    chunks = iter([{"type": "http.request", "body": b"x" * 600, "more_body": True}] * 5)
    assert asgi_put(box, chunks) == (413, 2)
    assert asgi_put(box, iter([]), content_length=b"1001") == (413, 0)
    assert send(box.client, b"x" * 1000).status_code == 200
    assert tree(box.inbox) == [f"{BATCH}/IMG_0001.jpg"]


def test_not_enough_disk_space(box, monkeypatch):
    free = [uploads.KEEP_FREE + 500]
    monkeypatch.setattr(uploads.shutil, "disk_usage", lambda p: namedtuple("U", "free")(free[0]))
    assert code(send(box.client, b"x" * 501)) == (507, "disk_full")
    assert send(box.client, b"x" * 500).status_code == 200
    # 没报长度的边写边查
    monkeypatch.setattr(uploads, "CHECK_EVERY", 100)
    after = [uploads.KEEP_FREE, uploads.KEEP_FREE, uploads.KEEP_FREE - 1]
    monkeypatch.setattr(uploads.shutil, "disk_usage", lambda p: namedtuple("U", "free")(after.pop(0)))
    assert asgi_put(box, iter([{"type": "http.request", "body": b"y" * 100, "more_body": True}] * 5)) == (507, 2)
    # 系统说写不下了
    monkeypatch.undo()
    monkeypatch.setattr(uploads.os, "fsync", lambda fd: (_ for _ in ()).throw(OSError(errno.ENOSPC, "满了")))
    assert code(send(box.client, b"z" * 10, "b.jpg")) == (507, "disk_full")
    assert tree(box.inbox) == [f"{BATCH}/IMG_0001.jpg"]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows 不靠权限位拦写入")
def test_folder_that_cannot_be_written(box, tmp_path):
    other = tmp_path / "readonly"
    other.mkdir()
    fid = folders.add(box.store, str(other))
    other.chmod(0o555)
    box.inbox.chmod(0o555)
    try:
        r = box.client.patch("/api/v1/settings", json={"inbox_folder_id": fid})
        assert code(r) == (409, "folder_not_writable") and ":ro" in r.json()["error"]["message"]
        assert box.client.get("/api/v1/settings").json()["inbox_folder_id"] == box.inbox_id
        assert code(send(box.client, b"x")) == (409, "folder_not_writable")
    finally:
        other.chmod(0o755)
        box.inbox.chmod(0o755)
    assert box.client.patch("/api/v1/settings", json={"inbox_folder_id": fid}).status_code == 200
    assert list(other.iterdir()) == []  # 试写的文件不留下


def test_folder_not_connected(box, tmp_path):
    box.inbox.rename(tmp_path / "unplugged")
    assert code(send(box.client, b"x")) == (503, "folder_offline")
    assert not box.inbox.exists()  # 不能在原来的位置另建一个，磁盘接回来就看不见了
    assert code(box.client.patch("/api/v1/settings", json={"inbox_folder_id": box.inbox_id})) == (400, "folder_not_found")


def test_inbox_setting(box):
    c = box.client
    assert c.get("/api/v1/library").json()["inbox_folder_id"] == box.inbox_id
    assert code(c.patch("/api/v1/settings", json={"inbox_folder_id": 999})) == (404, "not_found")
    assert code(c.patch("/api/v1/settings", json={"inbox_folder_id": "1"})) == (400, "invalid_setting")
    # 移除后变回没设，重新添加也不会自己变回收件箱
    assert c.delete(f"/api/v1/folders/{box.inbox_id}").status_code == 204
    assert c.get("/api/v1/settings").json()["inbox_folder_id"] is None
    assert folders.add(box.store, str(box.inbox)) == box.inbox_id
    assert c.get("/api/v1/settings").json()["inbox_folder_id"] is None
    assert code(send(c, b"x")) == (409, "inbox_not_set")


def test_upload_requires_permission_and_origin(box):
    auth.set_password(box.store, "owner-secret-1234")
    rid = auth.save_role(box.store, {"name": "家人", "password": "family-secret-1234", "can": []})["id"]
    built = app_mod.build(box.store, Indexer(box.store), token=None)
    cookie = lambda role: f"{auth.COOKIE}={auth.Auth(box.store, None).issue(None, rid if role == "family" else None)}".encode()
    never = lambda: iter([])  # 读正文就会报错
    same = {"origin": b"http://127.0.0.1"}
    put = lambda **headers: asgi_put(box, never(), token=None, built=built, **headers)
    assert put(**same) == (401, 0)
    assert put(cookie=cookie("family"), **same) == (403, 0)
    assert put(cookie=cookie("owner"), origin=b"http://evil.example") == (403, 0)
    assert put(cookie=cookie("owner"), sec_fetch_site=b"cross-site") == (403, 0)
    assert put(cookie=cookie("owner")) == (403, 0)  # 说不清从哪来的
    assert put(cookie=cookie("owner"), content_type=b"application/json", **same) == (415, 0)
    assert put(cookie=cookie("owner"), content_type=b"text/plain", **same) == (415, 0)
    assert list(box.inbox.iterdir()) == []
    ok = iter([{"type": "http.request", "body": b"x", "more_body": False}])
    assert asgi_put(box, ok, token=None, built=built, cookie=cookie("owner"), **same)[0] == 200


def test_share_link_cannot_upload(box):
    auth.set_password(box.store, "owner-secret-1234")
    with client_for(box.store, token=None) as c:
        for url in ("/api/v1/uploads", "/api/v1/shared/abc/uploads"):
            r = c.put(url, params={"batch": BATCH, "name": "a.jpg"}, content=b"x", headers={**BIN, "Origin": "http://127.0.0.1:8686"})
            assert r.status_code in (401, 415), r.text
    assert list(box.inbox.iterdir()) == []


@pytest.mark.skipif(sys.platform == "win32", reason="用 ps 看内存")
def test_memory_does_not_grow_with_the_file(spawn, tmp_path):  # noqa: F811
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    p = spawn("serve", "--desktop")
    ready = json.loads(p.stdout.readline())
    conn = http.client.HTTPConnection(ready["url"].removeprefix("http://"), timeout=60)
    auth_header = {"Authorization": f"Bearer {ready['token']}"}

    def call(method, path, body):
        conn.request(method, f"/api/v1{path}", json.dumps(body), {**auth_header, "Content-Type": "application/json"})
        return json.loads(conn.getresponse().read())

    call("PATCH", "/settings", {"inbox_folder_id": call("POST", "/folders", {"path": str(inbox)})["id"]})
    rss = lambda: int(subprocess.run(["ps", "-o", "rss=", "-p", str(p.pid)], capture_output=True, text=True).stdout) // 1024
    big = tmp_path / "big.mov"
    with open(big, "wb") as f:
        for i in range(320):
            f.write(os.urandom(2 ** 20))
    before, peak, done = rss(), [0], threading.Event()

    def watch():
        while not done.wait(0.02):
            peak[0] = max(peak[0], rss())

    watcher = threading.Thread(target=watch)
    watcher.start()
    with open(big, "rb") as f:
        conn.request("PUT", "/api/v1/uploads?batch=2026-12-26%2020.30.45&name=big.mov", f, {**auth_header, **BIN, "Content-Length": str(big.stat().st_size)})
        r = conn.getresponse()
        assert r.status == 200, r.read()
    r.read()
    done.set()
    watcher.join()
    assert (inbox / BATCH / "big.mov").stat().st_size == big.stat().st_size
    assert peak[0] - before < 80, f"传 320 MB 时内存从 {before} MB 涨到 {peak[0]} MB"


def family_box(box):
    from .test_family import _login, _pw_app, FAMILY_PW, OWNER_PW
    built = _pw_app(box.store)
    role = auth.save_role(box.store, {"name": "家人", "password": FAMILY_PW, "can": ["upload"]})
    return built, role["id"], _login(built, FAMILY_PW), _login(built, OWNER_PW)


def test_family_lookup_upload_and_scan(box):
    _, _, fam, owner = family_box(box)
    old = box.root / "old.jpg"
    fp = fingerprint(old)
    ask = lambda: fam.post("/api/v1/files/lookup", json={"fingerprints": [fp], "on_disk": True}).json()
    assert ask() == {"matches": {fp: True}}
    folders.update(box.store, box.folder_id, {"family_hidden": True})
    assert ask() == {"matches": {fp: False}}
    assert send(fam, old.read_bytes()).json()["status"] == "saved"
    assert fam.post("/api/v1/scan", json={"accept_missing": [box.folder_id]}).status_code == 403
    assert fam.post("/api/v1/scan", json={}).json() == {}
    box.index()
    assert ask() == {"matches": {fp: True}}
    assert fam.get("/api/v1/photos").json()["total"] == owner.get("/api/v1/photos").json()["total"] == 1
    assert fam.get("/api/v1/photos", params={"folder_id": box.inbox_id, "dir": BATCH}).json()["total"] == 1
    folders.update(box.store, box.inbox_id, {"family_hidden": True})
    assert fam.get("/api/v1/library").json()["inbox_folder_id"] is None
    denied = send(fam, b"no")
    assert code(denied) == (409, "inbox_not_set")
    settings.update(box.store, {"inbox_folder_id": None})
    assert send(fam, b"no").json() == denied.json()


def test_family_hidden_heic_and_recent(box, tmp_path):
    im, exif = heic_in_library(box, tmp_path)
    _, _, fam, owner = family_box(box)
    settings.update(box.store, {"inbox_folder_id": box.folder_id})
    data = photo(tmp_path, 660)
    assert send(owner, data).json()["status"] == "saved"
    folders.update(box.store, box.folder_id, {"family_hidden": True})
    settings.update(box.store, {"inbox_folder_id": box.inbox_id})
    assert send(fam, data).json()["status"] == "saved"
    assert send(fam, as_jpeg(im, exif), "IMG_4384.jpeg").json()["status"] == "saved"
    assert len(tree(box.inbox)) == 2


def test_family_upload_stream_rechecks(box, tmp_path):
    built, rid, fam, owner = family_box(box)
    headers = {"token": None, "built": built, "cookie": f"{auth.COOKIE}={fam.cookies[auth.COOKIE]}".encode()}
    assert asgi_put(box, iter([]), origin=b"http://evil.example", **headers) == (403, 0)

    def messages():
        yield {"type": "http.request", "body": b"part", "more_body": True}
        assert owner.patch(f"/api/v1/roles/{rid}", json={"can": []}).status_code == 200
        yield {"type": "http.request", "body": b"end", "more_body": False}

    assert asgi_put(box, messages(), origin=b"http://127.0.0.1", **headers) == (403, 2)
    assert not tree(box.inbox)
    assert code(send(fam, b"x")) == (403, "forbidden")
    auth.save_role(box.store, {"can": ["upload"]}, rid)
    data = photo(tmp_path, 777)
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda i: send(fam, data, f"{i}.jpg").json()["status"], range(3)))
    assert sorted(results) == ["exists", "exists", "saved"] and len(tree(box.inbox)) == 1
    box.inbox.rename(tmp_path / "offline")
    denied = send(fam, b"x")
    assert code(denied) == (503, "folder_offline") and str(box.inbox) not in denied.text
