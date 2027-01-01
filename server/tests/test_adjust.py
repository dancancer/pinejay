"""自动修图：用一个假的 RawLab 程序代替真的，检查结果怎么存、怎么显示、怎么换回原片。"""
import io
import json
import shutil
import sqlite3
import threading
import time
from pathlib import Path
from urllib.parse import quote

import pytest
from PIL import Image

from pinejay import adjust, preview, settings
from pinejay.indexer import Context, Indexer
from pinejay.store import LIBRARY_VERSION, Store

from .conftest import make_photo, make_program, with_config

FAKE = """import json, sys, uuid
from pathlib import Path
from PIL import Image
args = sys.argv[1:]
if "--capabilities" in args:
    print(json.dumps({{"ok": True, "result": {{"commands": ["info"] + ["auto_adjust", "export"] * {supported}}}}}))
    sys.exit()
if "--recipe" in args:
    job = json.loads(Path(args[args.index("--recipe") + 1]).read_text(encoding="utf-8"))
    if set(job) - {{"schema_version", "processing", "input", "edits", "output"}}:
        print(json.dumps({{"ok": False, "error": {{"code": "invalid_recipe", "message": "参数不认识"}}}}))
        sys.exit(1)
    if "--preview" in args:
        tone = job["edits"]["tone"]
        im = Image.new("RGB", (300, 200), (50, 90, 150))
        if "crush" in Path(job["input"]["path"]).name and tone["black_point"] < -0.1:
            im.paste((0, 0, 0), (0, 150, 300, 200))
        im.save(args[args.index("--preview") + 1])
        print(json.dumps({{"ok": True, "result": {{}}}}))
        sys.exit()
    Image.new("RGB", (3000, 2000), (10, 250, 10) if "big" in job["input"]["path"] else (250, 10, 10)).save(job["output"]["path"], quality=job["output"]["jpeg_quality"])
    print(json.dumps({{"ok": True, "result": {{"format": "jpeg", "input": job["input"]["path"]}}}}))
    sys.exit()
path = args[args.index("--auto-adjust") + 1]
name = Path(path).name
# 每次各记一个文件：几个程序同时往一个文件追加，在 Windows 上会丢行
log = Path(__file__).with_suffix(".log")
log.mkdir(exist_ok=True)
(log / f"{{uuid.uuid4().hex}} {{Path(path).name}}").touch()
if "bad" in path:
    print(json.dumps({{"ok": False, "error": {{"code": "decode_failed", "message": "读不出来"}}}}))
    sys.exit(1)
size = (4200, 2800) if "big" in name and int(args[args.index("--long-edge") + 1]) > 4200 else (300, 200)
Image.new("RGB", size, (20, 30, 50) if "night" in name else (70, 110, 170) if "dusk" in name else (250, 10, 10)).save(args[args.index("--preview") + 1])
changed = "plain" not in path
edits = {{"exposure": {{"mode": "preview", "ev": 0.45}}, "tone": {{"highlights": 0.2, "shadows": 0.33}}}} if changed else {{"exposure": {{"mode": "preview"}}}}
print(json.dumps({{"ok": True, "result": {{"changed": changed, "notes": [], "recipe": {{"schema_version": 24, "edits": edits, **({{"processing": {{"family": "rawlab", "version": 4 if "old" in name else 5}}}} if "dusk" in name else {{}})}}}}}}))
"""


@pytest.fixture
def rawlab(tmp_path):
    def make(supported=1):
        return make_program(tmp_path / f"rawlab{supported}", FAKE.format(supported=supported))
    return make


@pytest.fixture
def shots(library, rawlab):
    """每张都是 RAW + JPEG：预览来自 JPEG，修图用 RAW。"""
    for i, name in enumerate(("dark", "plain", "bad")):
        make_photo(library.root / f"{name}.jpg", seed=i)
        (library.root / f"{name}.arw").write_bytes(f"raw {name}".encode())
    make_photo(library.root / "phone.jpg", seed=9)
    with_config(library.store, rawlab=rawlab())
    library.index()
    settings.update(library.store, {"auto_adjust": True})
    return library


def run(library, limit=100) -> int:
    time.sleep(0.02)  # Windows 的时钟约 16 毫秒才走一格，挨得太近分不出是不是同一轮
    ctx = Context(library.store, threading.Event())
    try:
        return adjust.run(ctx, limit)
    finally:
        ctx.close()


def color(client, url):
    r = client.get(url)
    assert r.status_code == 200, r.text
    return Image.open(io.BytesIO(r.content)).convert("RGB").getpixel((5, 5)), r


def test_adjusted_version_is_shown_and_can_be_switched_back(shots, client):
    pid = shots.id("dark.arw")
    before = client.get(f"/api/v1/photos/{pid}").json()
    assert before["adjusted"] is False and before["adjustment"] is None
    assert run(shots) == 3

    d = client.get(f"/api/v1/photos/{pid}").json()
    assert d["adjusted"] and (d["width"], d["height"]) == (300, 200)
    assert d["adjustment"] == {"keep_original": False, "changes": [
        {"field": "exposure", "value": 0.45}, {"field": "highlights", "value": -0.2}, {"field": "shadows", "value": 0.33}],
        "download_url": f"/api/v1/photos/{pid}/adjusted", "download_edge": None}
    for key in ("thumb_url", "preview_url"):
        assert d[key] != before[key]
        pixel, r = color(client, d[key])
        assert pixel[0] > 240 and pixel[1] < 30 and "immutable" in r.headers["cache-control"]
        assert color(client, before[key])[0] != pixel, "原来的预览不应被覆盖"

    d = client.patch(f"/api/v1/photos/{pid}", json={"keep_original": True}).json()
    assert d["adjusted"] is False and d["preview_url"] == before["preview_url"] and d["adjustment"]["keep_original"]
    listed = {p["id"]: p for p in client.get("/api/v1/photos").json()["photos"]}
    assert listed[pid]["thumb_url"] == before["thumb_url"] and (listed[pid]["width"], listed[pid]["height"]) == (320, 240)
    assert client.patch(f"/api/v1/photos/{pid}", json={"keep_original": False}).json()["adjusted"]


def test_photos_without_raw_or_without_need_stay_as_they_are(shots, client):
    run(shots)
    for name in ("phone.jpg", "plain.arw", "bad.arw"):
        d = client.get(f"/api/v1/photos/{shots.id(name)}").json()
        assert not d["adjusted"] and d["adjustment"] is None and d["preview_url"]
    problems = client.get(f"/api/v1/photos/{shots.id('bad.arw')}").json()["problems"]
    assert ("adjust", "读不出来") in [(p["stage"], p["message"].split(": ")[-1]) for p in problems]


def test_each_photo_is_done_once_and_turning_it_off_shows_originals(shots, client):
    run(shots)
    log = Path(shots.store.cfg.rawlab).with_suffix(".log")
    assert sorted((f.name.split(" ", 1)[1] for f in log.iterdir())) == ["bad.arw", "dark.arw", "plain.arw"]
    assert run(shots) == 1, "只有失败的那张会再试"
    pid = shots.id("dark.arw")
    settings.update(shots.store, {"auto_adjust": False})
    d = client.get(f"/api/v1/photos/{pid}").json()
    assert not d["adjusted"] and d["adjustment"] is None
    settings.update(shots.store, {"auto_adjust": True})
    assert client.get(f"/api/v1/photos/{pid}").json()["adjusted"], "重新打开时不用再算一遍"


def test_choice_survives_a_rebuilt_library(shots, client):
    run(shots)
    client.patch(f"/api/v1/photos/{shots.id('dark.arw')}", json={"keep_original": True})
    shots.rebuild()
    shots.index()
    run(shots)
    row = shots.store.conn.execute("SELECT k.keep_original FROM u.marks k JOIN u.links l ON l.mark_id=k.id WHERE l.photo_id=?",
                                   (shots.id("dark.arw"),)).fetchone()
    assert row[0] == 1


def test_missing_picture_is_made_again(shots, client):
    run(shots)
    pid = shots.id("dark.arw")
    url = client.get(f"/api/v1/photos/{pid}").json()["preview_url"]
    shots.store.preview_conn.execute("DELETE FROM previews")
    shots.store.preview_conn.commit()
    assert client.get(url).status_code == 404
    assert client.get(f"/api/v1/photos/{pid}").json()["adjusted"] is False
    shots.index()
    run(shots)
    assert color(client, client.get(f"/api/v1/photos/{pid}").json()["preview_url"])[0][0] > 240


def edit_recipe(library, pid, engine=None, **more):
    """模拟别处调好放进来的参数。"""
    row = library.store.conn.execute("SELECT a.content_id, a.recipe FROM adjustments a JOIN files f ON f.content_id=a.content_id WHERE f.photo_id=?", (pid,)).fetchone()
    recipe = json.loads(row["recipe"])
    recipe.update(more)
    with library.store.tx() as c:
        c.execute("UPDATE adjustments SET recipe=?, engine=COALESCE(?, engine) WHERE content_id=?", (json.dumps(recipe), engine, row["content_id"]))


def test_adjusted_photo_can_be_downloaded_in_full_size(shots, client):
    run(shots)
    pid = shots.id("dark.arw")
    url = client.get(f"/api/v1/photos/{pid}").json()["adjustment"]["download_url"]
    edit_recipe(shots, pid, ai_denoise_mode="quality")
    r = client.get(url)
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert quote("dark-自动修图.jpg") in r.headers["content-disposition"]
    assert Image.open(io.BytesIO(r.content)).size == (3000, 2000)
    assert client.head(url).status_code == 200
    # 看着原片时也能下；没修过的、关掉开关后都没有
    client.patch(f"/api/v1/photos/{pid}", json={"keep_original": True})
    assert client.get(url).status_code == 200
    assert client.get(f"/api/v1/photos/{shots.id('phone.jpg')}/adjusted").json()["error"]["code"] == "not_ready"
    settings.update(shots.store, {"auto_adjust": False})
    assert client.get(url).status_code == 404


def test_download_without_rawlab_gives_the_stored_picture(shots, client):
    run(shots)
    pid = shots.id("dark.arw")
    with_config(shots.store, rawlab=None)
    d = client.get(f"/api/v1/photos/{pid}").json()["adjustment"]
    assert d["download_edge"] == 300
    r = client.get(d["download_url"])
    im = Image.open(io.BytesIO(r.content))
    assert im.format == "JPEG" and im.size == (300, 200)


def test_failed_or_offline_download_says_why(shots, client):
    run(shots)
    pid = shots.id("dark.arw")
    url = f"/api/v1/photos/{pid}/adjusted"
    edit_recipe(shots, pid, unknown=True)
    r = client.get(url)
    assert r.status_code == 500 and r.json()["error"]["code"] == "render_failed"
    (shots.root / "dark.arw").unlink()
    assert client.get(url).json()["error"]["code"] == "file_missing"


def test_results_made_elsewhere_are_not_redone(shots, client):
    run(shots)
    pid = shots.id("dark.arw")
    edit_recipe(shots, pid, engine="rawlab-agent-1")
    assert run(shots) == 1, "只有失败的那张会再试"
    assert shots.store.conn.execute("SELECT COUNT(*) FROM adjustments WHERE engine='rawlab-agent-1'").fetchone()[0] == 1
    # 自己以前版本做的仍然会重做
    edit_recipe(shots, pid, engine="rawlab-auto-0")
    assert run(shots) == 2


def test_engine_must_be_installed_and_new_enough(library, client, rawlab):
    state = lambda: client.get("/api/v1/library").json()["features"]["auto_adjust"]
    assert state() == "not_installed"
    with_config(library.store, rawlab=rawlab(0))
    assert state() == "not_installed"
    with_config(library.store, rawlab=rawlab(1))
    assert state() == "off"
    settings.update(library.store, {"auto_adjust": True})
    assert state() == "ready"


def test_background_round_adjusts_only_when_turned_on(shots):
    def once():
        ctx = Context(shots.store, threading.Event())
        try:
            return Indexer(shots.store)._insight_round(ctx)
        finally:
            ctx.close()
    settings.update(shots.store, {"auto_adjust": False})
    assert once() == 4, "先给四张原片看过要不要 4K 那档"
    assert once() == 0
    settings.update(shots.store, {"auto_adjust": True})
    assert once() == 3
    assert Indexer(shots.store).status()["progress"]["adjust"] == {"done": 2, "total": 3, "failed": 1, "enabled": True}


def test_databases_from_the_first_version_are_upgraded(library, cfg):
    make_photo(library.root / "a.jpg")
    library.index()
    library.store.close()
    for path, added in ((cfg.library_db, "DROP TABLE adjustments; DROP TABLE faces; DROP TABLE face_scans; DROP INDEX photos_copies; ALTER TABLE photos DROP COLUMN copy_of; "
                         "DROP INDEX photos_like; ALTER TABLE photos DROP COLUMN like_of; ALTER TABLE photos DROP COLUMN like_kind; "
                         "DROP INDEX photos_video; DROP TABLE videos; ALTER TABLE photos DROP COLUMN is_video; ALTER TABLE photos DROP COLUMN tucked; ALTER TABLE meta DROP COLUMN apple_id; "
                         "ALTER TABLE contents DROP COLUMN large_edge; ALTER TABLE contents DROP COLUMN look; ALTER TABLE contents DROP COLUMN sharp; ALTER TABLE contents DROP COLUMN color; "
                         "DROP TABLE embeddings; CREATE TABLE embeddings(content_id INTEGER PRIMARY KEY, model TEXT NOT NULL, vec BLOB NOT NULL); "
                         "INSERT INTO embeddings SELECT id, 'chinese-clip-vit-b16-q8', x'0000803f' FROM contents"),
                        (cfg.user_db, "ALTER TABLE sessions DROP COLUMN role_id; DROP TABLE roles; ALTER TABLE albums DROP COLUMN description; ALTER TABLE marks DROP COLUMN keep_original; ALTER TABLE marks DROP COLUMN tucked; DROP TABLE person_faces; DROP TABLE people; ALTER TABLE albums DROP COLUMN filters; DROP TABLE IF EXISTS renders; DROP TABLE edit_snapshots; DROP TABLE edits; DROP TABLE shares; ALTER TABLE sessions DROP COLUMN role; ALTER TABLE folders DROP COLUMN family_hidden")):
        with sqlite3.connect(path) as c:
            c.executescript(added)
            c.execute("PRAGMA user_version=1")
        c.close()
    library.store = Store(cfg)
    assert library.store.conn.execute("PRAGMA user_version").fetchone()[0] == LIBRARY_VERSION
    assert library.store.conn.execute("PRAGMA u.user_version").fetchone()[0] == 9
    assert library.id("a.jpg")
    assert library.store.conn.execute("SELECT COUNT(*) FROM adjustments").fetchone()[0] == 0
    assert library.store.conn.execute("SELECT COUNT(*) FROM u.edits").fetchone()[0] == 0
    assert library.store.conn.execute("SELECT COUNT(*) FROM u.edit_snapshots").fetchone()[0] == 0
    assert library.store.conn.execute("SELECT COUNT(*) FROM u.renders").fetchone()[0] == 0
    assert library.store.conn.execute("SELECT COUNT(*) FROM u.shares").fetchone()[0] == 0
    assert "role" in [r[1] for r in library.store.conn.execute("PRAGMA u.table_info(sessions)")]
    assert "family_hidden" in [r[1] for r in library.store.conn.execute("PRAGMA u.table_info(folders)")]
    # 看过的照片不用重看，搜索接着用原来那个模型的结果
    assert [tuple(r) for r in library.store.conn.execute("SELECT content_id, model, vec FROM embeddings")] == [(1, "chinese-clip-vit-b16-q8", b"\0\0\x80?")]
    assert library.store.conn.execute("SELECT value FROM state WHERE key='embed_model'").fetchone()[0] == "chinese-clip-vit-b16-q8"
    assert "keep_original" in [r[1] for r in library.store.conn.execute("PRAGMA u.table_info(marks)")]


def label(library, name, time_of_day="蓝调时刻", traits="天空渐变|灯光点光源"):
    with library.store.tx() as c:
        c.execute("""INSERT OR REPLACE INTO vision(content_id, model, prompt_ver, created_at, description, time_of_day, traits)
                     SELECT p.content_id, 'm', 'p1', '2024-07-01', '湖边', ?, ? FROM photos p JOIN files f ON f.photo_id=p.id WHERE f.rel_path=?""", (time_of_day, traits, name))


def stored(library, name) -> tuple[str, dict, list]:
    r = library.store.conn.execute("""SELECT a.engine, a.recipe, a.notes FROM adjustments a JOIN files f ON f.content_id=a.content_id WHERE f.rel_path=?""", (name,)).fetchone()
    return r["engine"], json.loads(r["recipe"])["edits"], [n["reason_code"] for n in json.loads(r["notes"])]


@pytest.fixture
def evening(library, rawlab):
    for i, name in enumerate(("dusk", "dusk-crush", "dusk-night", "dusk-old", "dusk-plain", "noon")):
        make_photo(library.root / f"{name}.jpg", seed=i)
        (library.root / f"{name}.arw").write_bytes(f"raw {name}".encode())
    with_config(library.store, rawlab=rawlab())
    library.index()
    settings.update(library.store, {"auto_adjust": True})
    return library


def test_blue_dusk_gets_a_deeper_sky_once_it_is_labelled(evening):
    assert run(evening) == 6
    plain = stored(evening, "dusk.arw")
    assert plain[0] == adjust.ENGINE and plain[2] == []
    for name in ("dusk", "dusk-crush", "dusk-night", "dusk-old", "dusk-plain"):
        label(evening, f"{name}.arw")
    label(evening, "noon.arw", "白天")
    assert run(evening) == 5 and run(evening) == 0  # 标上以后各重做一次，白天的那张不动

    engine, edits, notes = stored(evening, "dusk.arw")
    assert engine == adjust.ENGINE + adjust.DUSK and notes == ["blue_dusk"]
    assert edits["exposure"] == {"mode": "preview", "ev": 0.15}
    assert edits["tone"] == {"highlights": 0.35, "shadows": 0.33, "contrast": 1.17, "black_point": -0.18} and edits["color"] == {"vibrance": 0.2}
    assert stored(evening, "dusk-plain.arw")[2] == ["blue_dusk"]  # 规则觉得不用调的也压
    assert stored(evening, "dusk-crush.arw")[1]["tone"]["black_point"] == -0.06  # 地面变成死黑就收回来
    for name in ("dusk-night.arw", "dusk-old.arw"):  # 天已经黑了，或者 RawLab 是滑杆力度不同的旧版本
        assert stored(evening, name)[1:] == plain[1:]
    assert stored(evening, "noon.arw")[0] == adjust.ENGINE


def test_photos_sharing_a_raw_do_not_undo_each_other(evening):
    (evening.root / "again").mkdir()
    shutil.copy(evening.root / "dusk.arw", evening.root / "again" / "dusk.arw")
    make_photo(evening.root / "again" / "dusk.jpg", seed=40)
    evening.index()
    label(evening, "dusk.arw")
    label(evening, "again/dusk.arw", "夜晚")
    assert run(evening) == 6 and run(evening) == 0
    assert stored(evening, "again/dusk.arw")[2] == ["blue_dusk"]


@pytest.fixture
def big(library, rawlab):
    make_photo(library.root / "big.jpg", seed=1)
    (library.root / "big.arw").write_bytes(b"raw big")
    with_config(library.store, rawlab=rawlab())
    library.index()
    settings.update(library.store, {"auto_adjust": True})
    return library


def large_of(client, pid):
    d = client.get(f"/api/v1/photos/{pid}").json()
    im = Image.open(io.BytesIO(client.get(d["large_url"]).content))
    return d, im.size, im.convert("RGB").getpixel((5, 5))


def test_big_photos_get_a_picture_for_4k_screens(big, client):
    assert run(big) == 1
    d, size, pixel = large_of(client, big.id("big.arw"))
    assert size == (3240, 2160) and pixel[0] > 240 and (d["width"], d["height"]) == (1600, 1067)


@pytest.mark.parametrize("engine", [None, "rawlab-agent-1"])
def test_pictures_made_the_old_way_are_redone_from_the_stored_settings(big, client, engine):
    run(big)
    pid = big.id("big.arw")
    edit_recipe(big, pid, engine=engine)
    with big.store.tx() as c:
        c.execute("UPDATE adjustments SET large_edge=NULL, created_at='2024-01-01'")
    old, kept = client.get(f"/api/v1/photos/{pid}").json(), stored(big, "big.arw")
    assert old["adjusted"] and old["large_url"] is None, "重出之前照样看得到原来那张"
    assert Indexer(big.store).status()["progress"]["adjust"]["done"] == 0
    assert run(big) == 1 and run(big) == 0
    d, size, pixel = large_of(client, pid)
    assert size == (3000, 2000) or size == (3240, 2160)
    assert pixel[1] > 240, "图是按存着的参数出的，没有重新自动调整"
    assert d["preview_url"] != old["preview_url"], "网址要变，否则浏览器一直用旧图"
    assert stored(big, "big.arw") == kept
    assert big.store.conn.execute("SELECT created_at FROM adjustments").fetchone()[0] == "2024-01-01"
    assert len(list(Path(big.store.cfg.rawlab).with_suffix(".log").iterdir())) == 1


def test_noisy_photos_are_not_sharpened(tmp_path):
    noise = Image.effect_noise((600, 400), 40).convert("RGB")
    noise.save(tmp_path / "a.png")
    made = lambda iso, ev=0: dict((b[0], b[2]) for b in adjust._pictures(tmp_path / "a.png", {"edits": {"exposure": {"ev": ev}}}, (50, 80, 200), iso)["blobs"])["adjusted-large"]
    plain = preview.large_tier(noise, 200, "x")[2][0][2]
    assert made(100) == made(None) != plain
    assert made(6400) == plain
    assert made(1600, 1) == plain and made(1600) != plain, "提亮多的也算"
