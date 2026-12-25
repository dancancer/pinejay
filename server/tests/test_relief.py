import errno
import hashlib
import io
import shutil
import tarfile
import threading
import time

import pytest

from pinejay import indexer, models, relief, settings
from pinejay.indexer import Indexer

TILES = [f"{theme}/{z}/1/2.webp" for theme in ("light", "dark") for z in range(3)]


def packed(names) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as tar:
        for name in names:
            info = tarfile.TarInfo(name)
            info.size = len(name.encode())
            tar.addfile(info, io.BytesIO(name.encode()))
        link = tarfile.TarInfo("light/9/1/2.webp")
        link.type, link.linkname = tarfile.SYMTYPE, "/etc/hosts"
        tar.addfile(link)
    return out.getvalue()


@pytest.fixture
def pack(site, monkeypatch):
    """下载站上放着一包图块，里面混了不该有的东西。"""
    site.body = packed([*TILES, "../outside.webp", "/light/1/1/1.webp", "light/1/1/readme.txt", "library.db"])
    monkeypatch.setenv("PINEJAY_RELIEF_URL", site.url)
    monkeypatch.setattr(relief, "DIGEST", hashlib.sha256(site.body).hexdigest())
    monkeypatch.setattr(relief, "SIZE", len(site.body))
    return site


def wait(condition):
    end = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < end, "等太久了"
        time.sleep(0.02)


def files(folder) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if not p.is_dir())


def test_only_tiles_are_unpacked_and_nothing_else_is_left(cfg, pack):
    cfg.data_dir.mkdir()
    relief.fetch(cfg)
    assert files(cfg.data_dir) == sorted(f"relief/{name}" for name in TILES) and cfg.relief_top() == 2
    assert not list(cfg.data_dir.parent.glob("outside*"))
    asked = len(pack.asked)
    relief.fetch(cfg)
    assert len(pack.asked) == asked  # 有了就不再下载


def test_a_broken_download_continues_and_never_counts_as_relief(cfg, pack):
    cfg.data_dir.mkdir()
    pack.cut = 5000
    with pytest.raises(models.ModelMissing, match="地形下载不了"):
        relief.fetch(cfg)
    assert cfg.relief_top() == 0 and relief.progress(cfg) == {"done": 5000, "total": len(pack.body)}
    pack.cut = 0
    relief.fetch(cfg)
    assert cfg.relief_top() == 2 and pack.asked[-1] == 5000


def test_the_mirror_is_used_when_github_fails(cfg, pack, monkeypatch):
    cfg.data_dir.mkdir()
    monkeypatch.delenv("PINEJAY_RELIEF_URL")
    monkeypatch.setattr(relief, "SOURCES", ("http://127.0.0.1:1/relief.tar", pack.url))
    relief.fetch(cfg)
    assert cfg.relief_top() == 2


def test_unpacking_halfway_does_not_count(cfg, pack):
    """程序在解开途中退出，下次从头解，不用重新下载。"""
    cfg.data_dir.mkdir()
    models.download(cfg.data_dir / "relief.tar", [pack.url], relief.DIGEST)
    asked, turns = len(pack.asked), iter([False] * 4)
    with pytest.raises(models.ModelMissing):
        relief.fetch(cfg, lambda: next(turns, True))
    assert cfg.relief_top() == 0
    relief.fetch(cfg)
    assert cfg.relief_top() == 2 and len(pack.asked) == asked


def test_tiles_put_in_by_hand_are_never_replaced(cfg, pack):
    for name in ("light/6/0/0.webp", "dark/6/0/0.webp"):
        (cfg.relief_dir / name).parent.mkdir(parents=True)
        (cfg.relief_dir / name).write_bytes(b"mine")
    relief.fetch(cfg)
    assert files(cfg.relief_dir) == ["dark/6/0/0.webp", "light/6/0/0.webp"] and not pack.asked
    (cfg.relief_dir / "dark/6/0/0.webp").unlink()
    for folder in ("dark/6/0", "dark/6", "dark"):
        (cfg.relief_dir / folder).rmdir()
    with pytest.raises(models.ModelMissing, match="移走"):  # 不完整的也不动，请用户自己处理
        relief.fetch(cfg)
    assert files(cfg.relief_dir) == ["light/6/0/0.webp"] and not pack.asked


def test_nothing_is_downloaded_without_room(cfg, pack, monkeypatch):
    cfg.data_dir.mkdir()
    monkeypatch.setattr(models, "SPARE", 1 << 60)
    with pytest.raises(models.ModelMissing, match="存放地形"):
        relief.fetch(cfg)
    assert not pack.asked


def test_a_disk_that_fills_up_while_unpacking_is_given_back(cfg, pack, monkeypatch):
    cfg.data_dir.mkdir()

    def full(_):
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(relief.os, "fsync", full)
    with pytest.raises(models.ModelMissing, match="硬盘满了"):
        relief.fetch(cfg)
    assert not list(cfg.data_dir.iterdir())


def test_a_leftover_pack_is_removed(cfg, pack):
    cfg.data_dir.mkdir()
    relief.fetch(cfg)
    (cfg.data_dir / "relief.tar").write_bytes(b"x")
    relief.fetch(cfg)
    assert [p.name for p in cfg.data_dir.iterdir()] == ["relief"]


def test_the_switch(library, client, pack):
    """没动过开关：有图块就画，没有也不下载；打开才下载，暂停分析时也一样；关掉就不画，文件留着。"""
    store, state, drawn = library.store, lambda: client.get("/api/v1/scan").json()["relief"], lambda: client.get("/api/v1/photos/map").json()["relief"]
    worker = Indexer(store)
    worker.start()
    try:
        settings.update(store, {"analysis_paused": True})
        time.sleep(0.2)
        assert state() == {"top": 0, "download": None, "problem": None} and not pack.asked
        for value in ("on", "off", "on"):
            settings.update(store, {"map_relief": value})
            worker.settings_changed({"map_relief"})
        wait(lambda: worker.status()["relief"]["top"] == 2)
        assert worker.status()["relief"] == {"top": 2, "download": None, "problem": None} and drawn() == 2
        client.patch("/api/v1/settings", json={"map_relief": "off"})
        assert (state()["top"], drawn(), store.cfg.relief_top()) == (0, 0, 2)
        client.patch("/api/v1/settings", json={"map_relief": "auto"})
        assert drawn() == 2
        assert client.patch("/api/v1/settings", json={"map_relief": "yes"}).status_code == 400
    finally:
        assert worker.close()


def test_a_failed_download_is_reported_and_can_be_tried_again(library, pack):
    worker, body = Indexer(library.store), pack.body
    pack.body = b"something else"
    worker.start()
    try:
        settings.update(library.store, {"map_relief": "on"})
        worker.settings_changed({"map_relief"})
        wait(lambda: worker.status()["relief"]["problem"])
        assert worker.status()["relief"] == {"top": 0, "download": None, "problem": "地形下载不完整，稍后再试"}
        pack.body = body
        worker.settings_changed({"map_relief"})  # 关掉再打开，不用等下一次重试
        wait(lambda: worker.status()["relief"]["top"] == 2)
    finally:
        assert worker.close()


def test_deleted_relief_is_downloaded_again(library, pack, monkeypatch):
    """打开着却被删掉的，到时间重新下；没在下载时不能说正在下载。"""
    monkeypatch.setattr(indexer, "RELIEF_EVERY", 1)
    worker, state = Indexer(library.store), lambda: worker.status()["relief"]
    settings.update(library.store, {"map_relief": "on"})
    worker.start()
    try:
        wait(lambda: state()["top"] == 2 and not worker._relief_busy)
        shutil.rmtree(library.store.cfg.relief_dir)
        assert state() == {"top": 0, "download": None, "problem": None}
        wait(lambda: state()["top"] == 2)
    finally:
        assert worker.close()


def test_a_retry_does_not_show_the_old_problem(library, pack, monkeypatch):
    monkeypatch.setattr(indexer, "RELIEF_EVERY", 0.2)
    turns, again, enough, real = [], threading.Event(), threading.Event(), relief.fetch

    def fetch(cfg, stopped):
        turns.append(1)
        if len(turns) == 1:
            raise models.ModelMissing("连不上")
        again.set()
        assert enough.wait(10)
        real(cfg, stopped)
    monkeypatch.setattr(relief, "fetch", fetch)
    worker, state = Indexer(library.store), lambda: worker.status()["relief"]
    settings.update(library.store, {"map_relief": "on"})
    worker.start()
    try:
        assert again.wait(10)
        assert state()["problem"] is None and state()["download"]
        enough.set()
        wait(lambda: state()["top"] == 2)
    finally:
        enough.set()
        assert worker.close()
