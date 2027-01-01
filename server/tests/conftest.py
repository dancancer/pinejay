"""测试数据全部现场合成，不含任何真实照片。"""
import http.server
import io
import random
import sqlite3
import struct
import sys
import threading
import zipfile
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
from PIL import Image
from starlette.testclient import TestClient

from pinejay import app, config, folders
from pinejay.indexer import Indexer, index_once
from pinejay.store import Store

BASE = "http://127.0.0.1:8686"


def rational(value: float):
    from PIL.TiffImagePlugin import IFDRational
    return IFDRational(round(value * 1_000_000), 1_000_000)


def dms(value: float):
    value = abs(value)
    return (rational(int(value)), rational(int(value * 60 % 60)), rational(value * 3600 % 60))


def make_photo(path: Path, seed: int = 0, taken: str | None = "2024-05-01T10:00:00", make="ACME", model="Cam-1", gps=None,
               offset=None, orientation=None, size=(320, 240), note=None) -> Path:
    """画面由 seed 决定：同一个 seed 画面相同，只有拍摄信息不同。"""
    rng = random.Random(seed)
    im = Image.new("RGB", size, tuple(rng.randrange(256) for _ in range(3)))
    for _ in range(12):
        x, y = rng.randrange(size[0]), rng.randrange(size[1])
        im.paste(tuple(rng.randrange(256) for _ in range(3)), (x, y, min(size[0], x + 60), min(size[1], y + 60)))
    exif = Image.Exif()
    if make:
        exif[0x010F], exif[0x0110] = make, model
    if orientation:
        exif[0x0112] = orientation
    if note:
        exif[0x010E] = note
    ifd = exif.get_ifd(0x8769)
    if taken:
        ifd[0x9003] = taken.replace("-", ":").replace("T", " ")
        ifd.update({0x829D: rational(2.8), 0x829A: rational(0.004), 0x8827: 400, 0x920A: rational(35), 0xA405: 52, 0xA434: "ACME 35mm F2"})
    if offset:
        ifd[0x9011] = offset
    if gps:
        exif.get_ifd(0x8825).update({1: "N" if gps[0] >= 0 else "S", 2: dms(gps[0]), 3: "E" if gps[1] >= 0 else "W", 4: dms(gps[1])})
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, quality=90, exif=exif) if path.suffix.lower() in (".jpg", ".jpeg") else im.save(path)
    return path


def _win_launcher(py: Path) -> bytes:
    """借用当前虚拟环境里的控制台启动器替换内嵌 zip，拼出真正的 .exe。
    .cmd 外壳在 Windows 上被 kill 时只杀掉 cmd.exe，子 Python 会继续占着管道直到跑完；
    启动器用作业对象管子进程，杀掉即刻退出，同时沿用当前虚拟环境（含 PIL 等依赖）。"""
    scripts = Path(sys.executable).parent
    tpl = next((scripts / n for n in ("pinejay.exe", "pytest.exe") if (scripts / n).is_file()), None)
    assert tpl is not None, f"在 {scripts} 下找不到可用的 Windows 启动器"
    data = tpl.read_bytes()
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    nsec = struct.unpack_from("<H", data, pe + 6)[0]
    sec = pe + 24 + struct.unpack_from("<H", data, pe + 20)[0]
    pe_end = max(
        struct.unpack_from("<I", data, sec + i * 40 + 20)[0] + struct.unpack_from("<I", data, sec + i * 40 + 16)[0]
        for i in range(nsec)
    )
    zip_start = data.find(b"PK\x03\x04", pe_end)
    eocd = data.rfind(b"PK\x05\x06")
    assert zip_start != -1 and eocd > zip_start, f"{tpl} 不是带内嵌 zip 的脚本启动器"
    eocd_end = eocd + 22 + struct.unpack_from("<H", data, eocd + 20)[0]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr("__main__.py", f"import runpy\nrunpy.run_path({str(py)!r}, run_name='__main__')\n")
    return data[:zip_start] + buf.getvalue() + data[eocd_end:]


def make_program(path: Path, source: str) -> str:
    """把一段 Python 写成可以直接运行的程序，返回它的路径。"""
    if sys.platform == "win32":
        py = path.with_suffix(".py")
        py.write_text(source, encoding="utf-8")
        exe = path.with_suffix(".exe")
        exe.write_bytes(_win_launcher(py))
        return str(exe)
    path.write_text(f"#!{sys.executable}\n{source}", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def reset_db(path: Path) -> None:
    """模拟删掉数据库重建；Windows 上测试客户端工作线程仍持有句柄删不掉，改为原地清空。"""
    if sys.platform == "win32":
        if not path.exists():
            return
        conn = sqlite3.connect(path, timeout=30)
        try:
            conn.setconfig(sqlite3.SQLITE_DBCONFIG_RESET_DATABASE, True)
            conn.execute("VACUUM")
            conn.setconfig(sqlite3.SQLITE_DBCONFIG_RESET_DATABASE, False)
        finally:
            conn.close()
        return
    for suffix in ("", "-wal", "-shm"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)


@dataclass
class Library:
    store: Store
    root: Path
    folder_id: int

    def index(self, **kw):
        return index_once(self.store, **kw)

    def rebuild(self) -> None:
        """删掉可重建的 library.db，重新打开。"""
        self.store.close()
        reset_db(self.store.cfg.library_db)
        self.store = Store(self.store.cfg)

    def id(self, name: str) -> int:
        """name 是相对路径。"""
        row = self.store.conn.execute("SELECT photo_id FROM files WHERE rel_path=?", (name,)).fetchone()
        assert row, f"没有 {name}"
        return row[0]

    def starred(self) -> set[str]:
        return {r[0] for r in self.store.conn.execute(
            """SELECT f.rel_path FROM u.marks k JOIN u.links l ON l.mark_id=k.id JOIN files f ON f.photo_id=l.photo_id
               WHERE k.starred_at IS NOT NULL""")}


@pytest.fixture
def cfg(tmp_path):
    return config.Config(data_dir=tmp_path / "data", workers=0)


@pytest.fixture
def library(tmp_path, cfg):
    root = tmp_path / "photos"
    root.mkdir()
    store = Store(cfg)
    lib = Library(store, root.resolve(), folders.add(store, str(root)))
    yield lib
    lib.store.close()


def client_for(store, token="t" * 43, **kw):
    indexer = Indexer(store)
    built = app.build(store, indexer, token, **kw)
    client = TestClient(built, base_url=BASE, raise_server_exceptions=False)
    if token:
        client.headers["Authorization"] = f"Bearer {token}"
    return client


@pytest.fixture
def client(library):
    with client_for(library.store) as c:
        yield c


def with_config(store, **kw):
    store.cfg = replace(store.cfg, **kw)


@pytest.fixture
def site():
    """一个支持续传的下载站，下什么都给 body；cut 不为 0 时传到一半就断。"""
    class Handler(http.server.BaseHTTPRequestHandler):
        body, cut, asked = b"", 0, []

        def do_GET(self):
            start = int((self.headers.get("Range") or "bytes=0-")[6:-1])
            Handler.asked.append(start)
            if start >= len(Handler.body):
                self.send_error(416)
                return
            self.send_response(206 if start else 200)
            self.send_header("Content-Length", str(len(Handler.body) - start))
            self.end_headers()
            self.wfile.write(Handler.body[start:Handler.cut or None])

        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.handle_error = lambda *_: None  # 对方下到一半不要了很正常
    threading.Thread(target=server.serve_forever, daemon=True).start()
    Handler.url = f"http://127.0.0.1:{server.server_port}/{{name}}"
    yield Handler
    server.shutdown()
