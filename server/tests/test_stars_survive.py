"""星标、相册在文件变动后仍然跟着照片走。"""
import os
import shutil
import sqlite3
import sys

import pytest

from pinejay import folders, userdata
from pinejay.store import Store

from .conftest import make_photo


@pytest.fixture
def lib(library):
    for i, name in enumerate(("a/one.jpg", "a/two.jpg", "b/three.jpg")):
        make_photo(library.root / name, seed=i, taken=f"2024-05-0{i + 1}T10:00:00")
    library.index()
    userdata.set_star(library.store, [library.id("a/one.jpg")], True)
    album = userdata.create_album(library.store, "旅行", [library.id("a/two.jpg"), library.id("a/one.jpg")])
    library.album = album
    return library


def album_files(lib) -> list[str]:
    return [r[0] for r in lib.store.conn.execute(
        """SELECT f.rel_path FROM u.album_items i JOIN u.links l ON l.mark_id=i.mark_id JOIN files f ON f.photo_id=l.photo_id
           WHERE i.album_id=? ORDER BY i.position""", (lib.album,))]


def edit_metadata(path, seed, taken):
    before = path.read_bytes()
    make_photo(path, seed=seed, taken=taken, note="edited by another program")
    assert path.read_bytes() != before


def test_rename_and_move(lib):
    os.rename(lib.root / "a/one.jpg", lib.root / "a/renamed.jpg")
    os.rename(lib.root / "a/two.jpg", lib.root / "b/two.jpg")
    lib.index()
    assert lib.starred() == {"a/renamed.jpg"}
    assert album_files(lib) == ["b/two.jpg", "a/renamed.jpg"]


def test_move_to_another_photo_folder(lib, tmp_path):
    other = tmp_path / "disk2"
    other.mkdir()
    folders.add(lib.store, str(other))
    shutil.move(lib.root / "a/one.jpg", other / "x.jpg")
    lib.index()
    assert lib.starred() == {"x.jpg"}


def test_metadata_edited_in_place_then_moved(lib):
    edit_metadata(lib.root / "a/one.jpg", 0, "2020-01-01T00:00:00")
    lib.index()
    assert lib.starred() == {"a/one.jpg"}
    # 改过之后的新内容也要记住，再搬动仍能认出
    os.rename(lib.root / "a/one.jpg", lib.root / "b/one.jpg")
    lib.index()
    assert lib.starred() == {"b/one.jpg"}


def test_rebuild_library_db(lib):
    lib.rebuild()
    # 旧编号必须立刻作废，否则重建途中星标会短暂出现在碰巧同号的别的照片上
    assert lib.store.conn.execute("SELECT COUNT(*) FROM u.links").fetchone()[0] == 0
    lib.index()
    assert lib.starred() == {"a/one.jpg"}
    assert album_files(lib) == ["a/two.jpg", "a/one.jpg"]


def test_rebuild_and_move_at_the_same_time(lib):
    os.rename(lib.root / "a", lib.root / "c")
    lib.rebuild()
    lib.index()
    assert lib.starred() == {"c/one.jpg"}
    assert album_files(lib) == ["c/two.jpg", "c/one.jpg"]


def test_two_files_swapping_names(lib):
    one, two = lib.root / "a/one.jpg", lib.root / "a/two.jpg"
    os.rename(one, lib.root / "tmp")
    os.rename(two, one)
    os.rename(lib.root / "tmp", two)
    lib.index()
    assert lib.starred() == {"a/two.jpg"}


def test_star_does_not_jump_to_another_photo_taking_over_the_name(lib):
    (lib.root / "a/one.jpg").unlink()
    os.rename(lib.root / "b/three.jpg", lib.root / "a/one.jpg")
    lib.index()
    assert lib.starred() == set()


def test_deleted_photo_gets_its_star_back_when_restored(lib, tmp_path):
    shutil.move(lib.root / "a/one.jpg", tmp_path / "trash.jpg")
    lib.index()
    assert lib.starred() == set()
    assert userdata.albums(lib.store.conn)[0]["not_found"] == 1
    shutil.move(tmp_path / "trash.jpg", lib.root / "b/back.jpg")
    lib.index()
    assert lib.starred() == {"b/back.jpg"}
    assert album_files(lib) == ["a/two.jpg", "b/back.jpg"]


def test_raw_and_jpeg_pair_follow_either_file(lib):
    make_photo(lib.root / "p/x.jpg", seed=50)
    (lib.root / "p/x.dng").write_bytes(b"not really raw" * 100)
    lib.index()
    userdata.set_star(lib.store, [lib.id("p/x.jpg")], True)
    (lib.root / "p/x.jpg").unlink()
    os.rename(lib.root / "p/x.dng", lib.root / "p/y.dng")
    lib.index()
    assert "p/y.dng" in lib.starred()


def test_removing_and_readding_folder(lib):
    folders.remove(lib.store, lib.folder_id)
    assert lib.starred() == set()
    assert folders.add(lib.store, str(lib.root)) == lib.folder_id
    lib.index()
    assert lib.starred() == {"a/one.jpg"}


def test_offline_folder_keeps_everything(lib, tmp_path):
    away = tmp_path / "unplugged"
    os.rename(lib.root, away)
    result = lib.index()
    assert result["folders"][lib.folder_id]["status"] == "offline"
    assert lib.store.conn.execute("SELECT COUNT(*) FROM photos").fetchone()[0] == 3
    assert lib.starred() == {"a/one.jpg"}
    lib.root.mkdir()  # 挂载点还在、磁盘没挂上：目录存在但是空的
    assert lib.index()["folders"][lib.folder_id]["status"] == "offline"
    assert lib.starred() == {"a/one.jpg"}
    lib.root.rmdir()
    os.rename(away, lib.root)
    assert lib.index()["folders"][lib.folder_id]["status"] == "online"
    assert lib.starred() == {"a/one.jpg"}


def test_star_returns_to_original_disk_after_being_lent_to_a_copy(lib, tmp_path):
    """原盘没连上、库又重建过：星标先落在另一份相同的照片上，原盘连上后回到原处。"""
    other = tmp_path / "copy"
    other.mkdir()
    shutil.copy2(lib.root / "a/one.jpg", other / "same.jpg")
    folders.add(lib.store, str(other))
    os.rename(lib.root, tmp_path / "unplugged")
    lib.rebuild()
    lib.index()
    assert lib.starred() == {"same.jpg"}
    os.rename(tmp_path / "unplugged", lib.root)
    lib.index()
    assert lib.starred() == {"a/one.jpg"}


def test_star_set_before_fingerprint_is_known(library):
    make_photo(library.root / "new.jpg", seed=9)
    from pinejay import scan
    scan.run(library.store, folders.rows(library.store.conn)[0])  # 刚登记，还没算指纹
    userdata.set_star(library.store, [library.id("new.jpg")], True)
    os.rename(library.root / "new.jpg", library.root / "moved.jpg")
    library.index()
    assert library.starred() == {"moved.jpg"}


def test_unstar_clears_every_mark_on_the_photo(lib):
    shutil.copy2(lib.root / "a/one.jpg", lib.root / "b/copy.jpg")
    lib.index()
    userdata.set_star(lib.store, [lib.id("b/copy.jpg")], True)
    (lib.root / "b/copy.jpg").unlink()
    lib.index()
    assert lib.starred() == {"a/one.jpg"}
    userdata.set_star(lib.store, [lib.id("a/one.jpg")], False)
    lib.index()
    assert lib.starred() == set()


def test_backup_rotation_and_restore(lib):
    first = userdata.backup_if_due(lib.store.cfg)
    assert first and userdata.backup_if_due(lib.store.cfg) is None  # 一天一份
    userdata.set_star(lib.store, [lib.id("a/one.jpg")], False)
    assert lib.starred() == set()
    lib.store.close()
    userdata.restore(lib.store.cfg, first)
    lib.store = Store(lib.store.cfg)
    lib.index()
    assert lib.starred() == {"a/one.jpg"}
    if sys.platform != "win32":  # Windows 靠用户目录本身的权限
        assert first.stat().st_mode & 0o077 == 0


def test_old_backups_are_pruned_and_bad_ones_never_replace_good(lib, monkeypatch):
    cfg = lib.store.cfg
    cfg.backup_dir.mkdir()
    for day in range(1, 21):
        sqlite3.connect(cfg.backup_dir / f"user-202001{day:02d}-000000.db").close()
    monkeypatch.setattr(userdata, "_healthy", lambda conn: False)
    with pytest.raises(RuntimeError):
        userdata.backup(cfg)
    assert len(userdata.backups(cfg)) == 20
    monkeypatch.undo()
    newest = userdata.backup(cfg)
    kept = userdata.backups(cfg)
    assert len(kept) == cfg.backups_keep and kept[-1] == newest and kept[0].name.startswith("user-20200108")


def test_manual_corrections_survive_rebuild_and_can_be_undone(lib):
    pid = lib.id("a/one.jpg")
    userdata.set_field(lib.store, pid, "taken_at", "2001-02-03T04:05:06")
    userdata.set_field(lib.store, pid, "description", "外婆家的院子")
    lib.rebuild()
    lib.index()
    row = lambda: tuple(lib.store.conn.execute("SELECT taken_at, taken_src, description FROM photos WHERE id=?", (lib.id("a/one.jpg"),)).fetchone())
    assert row() == ("2001-02-03T04:05:06", "manual", "外婆家的院子")
    userdata.set_field(lib.store, lib.id("a/one.jpg"), "taken_at", None)
    lib.index()
    assert row()[:2] == ("2024-05-01T10:00:00", "camera")


def test_original_file_restored_over_an_edited_one(lib):
    os.rename(lib.root / "a/one.jpg", lib.root / "b/one.jpg")
    lib.index()
    original = (lib.root / "b/one.jpg").read_bytes()
    edit_metadata(lib.root / "b/one.jpg", 0, "2020-01-01T00:00:00")
    lib.index()
    assert lib.starred() == {"b/one.jpg"}
    (lib.root / "b/one.jpg").write_bytes(original)
    lib.index()
    assert lib.starred() == {"b/one.jpg"}


def test_original_restored_elsewhere_after_the_edited_copy_is_deleted(lib, tmp_path):
    shutil.copy2(lib.root / "a/one.jpg", tmp_path / "old-backup.jpg")
    edit_metadata(lib.root / "a/one.jpg", 0, "2020-01-01T00:00:00")
    lib.index()
    (lib.root / "a/one.jpg").unlink()
    shutil.copy2(tmp_path / "old-backup.jpg", lib.root / "b/again.jpg")
    lib.index()
    assert lib.starred() == {"b/again.jpg"}
