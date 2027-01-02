import os

from pinejay import config, content, folders, meta, preview, scan
from pinejay.store import now

from .conftest import make_photo, make_program, with_config


def test_grouping_keeps_renumbered_copies_apart():
    g = scan.group_files(["d/X1.ARW", "d/X1.JPG", "d/X1-已增强-降噪.dng", "d/X2.PEF", "d/X2-2.PEF", "d/ORPHAN-enhanced.dng"])
    assert g["d/X1.JPG"][0] == g["d/X1.ARW"][0] == g["d/X1-已增强-降噪.dng"][0]
    assert g["d/X1-已增强-降噪.dng"][1] == "derivative"
    assert g["d/X2-2.PEF"][0] != g["d/X2.PEF"][0]
    assert g["d/ORPHAN-enhanced.dng"][1] == "primary"


def test_skips_hidden_and_system_dirs(library):
    for rel in ("ok/a.jpg", ".hidden/b.jpg", "@eaDir/c.jpg", "#recycle/d.jpg", "ok/._a.jpg", "skip/e.jpg", "ok/skip/f.jpg"):
        make_photo(library.root / rel)
    (library.root / "ok/movie.mp4").write_bytes(b"x")
    folders.update(library.store, library.folder_id, {"exclude": ["skip/"]})
    library.index()
    assert {r[0] for r in library.store.conn.execute("SELECT rel_path FROM files")} == {"ok/a.jpg", "ok/skip/f.jpg"}


def test_losing_most_files_waits_for_confirmation(library):
    for i in range(30):
        make_photo(library.root / f"d/{i}.jpg", seed=i, size=(64, 48))
    library.index()
    for i in range(20):
        (library.root / f"d/{i}.jpg").unlink()
    assert library.index()["folders"][library.folder_id]["status"] == "suspicious"
    count = lambda: library.store.conn.execute("SELECT COUNT(*) FROM photos").fetchone()[0]
    assert count() == 30
    library.index(accept_missing={library.folder_id})
    assert count() == 10


def test_unreadable_subfolder_is_not_treated_as_deleted(library):
    make_photo(library.root / "a/1.jpg", seed=1)
    make_photo(library.root / "b/2.jpg", seed=2)
    library.index()
    os.chmod(library.root / "a", 0)
    try:
        result = library.index()
    finally:
        os.chmod(library.root / "a", 0o755)
    assert result["folders"][library.folder_id]["removed"] == 0
    assert library.id("a/1.jpg")


def test_moved_photo_is_not_listed_as_newly_added(library):
    make_photo(library.root / "a.jpg", seed=1)
    library.index()
    library.store.conn.execute("UPDATE contents SET added_at='2020-01-01T00:00:00+00:00'")
    os.rename(library.root / "a.jpg", library.root / "b.jpg")
    make_photo(library.root / "fresh.jpg", seed=2)
    library.index()
    added = dict(library.store.conn.execute("SELECT stem, added_at FROM photos").fetchall())
    assert added["b"].startswith("2020") and not added["fresh"].startswith("2020")


def test_analysis_and_preview_follow_the_picture(library, monkeypatch):
    make_photo(library.root / "a/x.jpg", seed=3)
    library.index()
    c = library.store.conn
    c.execute("INSERT INTO vision(content_id, model, prompt_ver, created_at, description) SELECT content_id, 'm', 'p1', ?, '旧描述' FROM photos", (now(),))
    seen = lambda rel: c.execute("SELECT v.description FROM photos p JOIN vision v ON v.content_id=p.content_id WHERE p.id=?", (library.id(rel),)).fetchone()
    rendered = []
    original = preview.render
    monkeypatch.setattr(preview, "render", lambda *a: rendered.append(a[0].name) or original(*a))
    os.rename(library.root / "a", library.root / "b")
    library.index()
    assert seen("b/x.jpg")[0] == "旧描述" and rendered == []  # 搬动后不重新生成
    make_photo(library.root / "b/x.jpg", seed=3, taken="2011-01-01T00:00:00")
    library.index()
    assert seen("b/x.jpg")[0] == "旧描述" and rendered == ["x.jpg"]  # 只改拍摄信息，描述沿用
    make_photo(library.root / "b/x.jpg", seed=4)
    library.index()
    assert seen("b/x.jpg") is None  # 画面真的变了
    library.rebuild()
    rendered.clear()
    library.index()
    assert rendered == []  # 重建后直接用已有的预览图


def test_dropping_the_jpeg_switches_preview_to_the_other_file(library):
    make_photo(library.root / "x.jpg", seed=1)
    make_photo(library.root / "x.png", seed=2)
    library.index()
    content_of = lambda: library.store.conn.execute("SELECT content_id FROM photos").fetchone()[0]
    before = content_of()
    (library.root / "x.jpg").unlink()
    library.index()
    assert content_of() != before


def test_broken_files_are_reported_and_do_not_block_others(library):
    (library.root / "bad.jpg").write_bytes(b"\xff\xd8 broken")
    make_photo(library.root / "good.jpg", seed=1)
    library.index()
    rows = {r["stage"]: r["photo_id"] for r in library.store.conn.execute("SELECT * FROM errors")}
    assert rows == {"preview": library.id("bad.jpg")}
    for _ in range(4):
        library.index()
    assert library.store.conn.execute("SELECT attempts FROM errors").fetchone()[0] == 3


def _crash(task):
    if task == 3:
        os._exit(1)
    return {"ok": True, "n": task}


def test_crashing_decoder_only_fails_its_own_photo():
    pool = preview.Pool(2)
    try:
        results = dict(pool.map(_crash, list(range(6))))
    finally:
        pool.close()
    assert [n for n, r in results.items() if not r["ok"]] == [3] and len(results) == 6


def test_previews_are_made_in_worker_processes(library):
    with_config(library.store, workers=2)
    for i in range(3):
        make_photo(library.root / f"{i}.jpg", seed=i, orientation=6)
    library.index()
    sizes = {tuple(r) for r in library.store.conn.execute("SELECT width, height FROM contents")}
    assert sizes == {(240, 320)}


def test_fingerprint_reads_only_parts_of_large_files(tmp_path):
    big = tmp_path / "big"
    data = bytearray(os.urandom(content.WHOLE * 4))
    big.write_bytes(data)
    first = content.fingerprint(big)
    data[len(data) // 2] ^= 1
    big.write_bytes(data)
    assert content.fingerprint(big) != first
    assert config.Config(tmp_path).image_path(first, "thumb").name == f"{first}.thumb.jpg"


def test_folder_rules(library, tmp_path):
    import pytest

    from pinejay.errors import ApiError
    cases = {str(library.root): "folder_overlaps", str(library.root.parent): "folder_contains_data",
             str(library.store.cfg.data_dir): "folder_contains_data", str(tmp_path / "nope"): "folder_not_found", "relative": "invalid_request"}
    (library.root / "sub").mkdir()
    cases[str(library.root / "sub")] = "folder_overlaps"
    for path, code in cases.items():
        with pytest.raises(ApiError) as e:
            folders.add(library.store, path)
        assert e.value.code == code, path


def test_result_is_dropped_if_folder_was_removed_while_scanning(library, monkeypatch):
    make_photo(library.root / "a.jpg")
    original = scan.walk
    monkeypatch.setattr(scan, "walk", lambda *a: (original(*a), folders.remove(library.store, library.folder_id))[0])
    library.index()
    assert library.store.conn.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 0


def test_metadata_is_read_again_once_exiftool_is_available(library, tmp_path):
    fake = make_program(tmp_path / "exiftool", '''
import json, sys
assert "-stay_open" not in sys.argv
paths = [line.rstrip("\\r\\n") for line in sys.stdin if line.strip() and not line.startswith("-")]
print(json.dumps([{"SourceFile": p, "Model": "From exiftool", "DateTimeOriginal": "2020:02:02 02:02:02"} for p in paths]))
''')
    make_photo(library.root / "a.jpg", seed=1)
    library.index()
    model = lambda: library.store.conn.execute("SELECT model, reader FROM meta").fetchone()
    assert tuple(model()) == ("Cam-1", "basic")
    with_config(library.store, exiftool=fake)
    library.index()
    assert tuple(model()) == ("From exiftool", "exiftool")
    # 反过来，暂时找不到 exiftool 时不能把已经读全的换成简单结果
    with_config(library.store, exiftool=None)
    library.index()
    assert tuple(model()) == ("From exiftool", "exiftool")


def test_exiftool_nonzero_exit_still_reads_other_files(library, tmp_path):
    fake = make_program(tmp_path / "exiftool", '''
import json, sys
from pathlib import Path
paths = [line.rstrip("\\r\\n") for line in sys.stdin if line.strip() and not line.startswith("-")]
out, failed = [], False
for p in paths:
    if Path(p).name == "bad.jpg":
        out.append({"SourceFile": p, "Error": "File format error"})
        failed = True
    else:
        out.append({"SourceFile": p, "Model": "From exiftool", "DateTimeOriginal": "2020:02:02 02:02:02"})
print(json.dumps(out))
sys.exit(1 if failed else 0)
''')
    # 放 8 张（7 好 1 坏），4 路并发每批 2 张，确保坏文件和好文件在同一批 exiftool 调用里
    for i in range(7):
        make_photo(library.root / f"good{i}.jpg", seed=i)
    make_photo(library.root / "bad.jpg", seed=99)
    with_config(library.store, exiftool=fake)
    library.index()
    rows = {r["stem"]: (r["model"], r["reader"]) for r in library.store.conn.execute(
        "SELECT p.stem, m.model, m.reader FROM photos p JOIN meta m ON m.photo_id=p.id")}
    assert rows == {f"good{i}": ("From exiftool", "exiftool") for i in range(7)}
    errs = [(r["photo_id"], r["stage"], r["message"]) for r in library.store.conn.execute(
        "SELECT photo_id, stage, message FROM errors")]
    assert errs == [(library.id("bad.jpg"), "meta", "File format error")]


def test_exiftool_empty_batch_and_fallback(tmp_path, caplog):
    touched = tmp_path / "ran"
    empty_out = make_program(tmp_path / "empty_exiftool", f"""
from pathlib import Path
Path({str(touched)!r}).write_text("1", encoding="utf-8")
""")
    bad_json = make_program(tmp_path / "bad_json_exiftool", "print('not json')")
    assert meta.Reader(empty_out).read([]) == []
    assert not touched.exists()

    photo = make_photo(tmp_path / "a.jpg", seed=1)
    for exe in (empty_out, bad_json, str(tmp_path / "missing_exiftool")):
        caplog.clear()
        with caplog.at_level("WARNING"):
            recs = meta.Reader(exe).read([photo])
        assert recs[0]["Model"] == "Cam-1"
        assert any("改用简单读法" in r.message for r in caplog.records)


def test_folder_dates_are_used_before_photos_are_read(library, client):
    """照片刚搬过家，文件时间全是今天：还没读到拍摄时间时，先按文件夹名里的日期排。"""
    from pinejay import folders, scan
    make_photo(library.root / "2009/2009-05-03/a.jpg", taken="2009-05-03T08:00:00")
    make_photo(library.root / "随手拍/b.jpg", taken="2010-01-01T08:00:00")
    scan.run(library.store, folders.rows(library.store.conn)[0])
    rows = {r["stem"]: r for r in library.store.conn.execute("SELECT stem, taken_at, taken_src FROM photos")}
    assert (rows["a"]["taken_at"], rows["a"]["taken_src"]) == ("2009-05-03T00:00:00", "folder")
    assert rows["b"]["taken_src"] == "file"
