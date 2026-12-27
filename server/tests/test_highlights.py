"""按年、按月的代表照片（GET /photos/highlights）测试。"""
import itertools

from starlette.testclient import TestClient

from pinejay import access, app, auth, edits, folders, highlights, userdata
from pinejay.indexer import Indexer
from pinejay.store import now

from .conftest import BASE, client_for

SERIAL = itertools.count(1)


def shot(lib, at: str, *, folder=None, camera="Cam-1", video=False, tucked=0, sharp=1.0, seen=True, **vision) -> int:
    """直接写进库里的一张照片；vision 里给了内容才算看过图。"""
    n = next(SERIAL)
    with lib.store.tx() as c:
        cid = c.execute("INSERT INTO contents(fingerprint, added_at, width, height, preview_edge, color, sharp) VALUES(?,?,300,200,?,'#336699',?)",
                        (f"{n:032x}", now(), 1600 if seen else None, sharp)).lastrowid
        pid = c.execute("""INSERT INTO photos(folder_id, dir, stem, content_id, formats, is_video, added_at, taken_at, taken_src, tucked)
                           VALUES(?,'',?,?,'jpg',?,?,?,'camera',?)""", (folder or lib.folder_id, f"s{n}", cid, int(video), now(), at, tucked)).lastrowid
        c.execute("INSERT INTO files(folder_id, rel_path, dir, name, ext, kind, size, mtime, content_id, photo_id, role) VALUES(?,?,'',?,'jpg','jpeg',1,1,?,?,'primary')",
                  (folder or lib.folder_id, f"s{n}.jpg", f"s{n}.jpg", cid, pid))
        c.execute("INSERT INTO meta(photo_id, sig, reader, auto_at, auto_src, model) VALUES(?,'x','basic',?,'camera',?)", (pid, at, camera))
        if vision:
            c.execute(f"INSERT INTO vision(content_id, model, prompt_ver, created_at, {', '.join(vision)}) VALUES(?,'m','p',?{',?' * len(vision)})", (cid, now(), *vision.values()))
    return pid


def picks(client, by="month", **params):
    r = client.get("/api/v1/photos/highlights", params={"by": by, **params})
    assert r.status_code == 200, r.text
    return {m["month"]: [p["id"] for p in m["photos"]] for m in r.json()["months"]}


def test_month_takes_one_per_day_first_and_year_takes_the_best(library):
    # 2024-05 有 15 天，每天一张平平的、一张好的；5 月 3 日那天有两张 5 分的，也只占一天
    good = {d: shot(library, f"2024-05-{d:02d}T15:00:00", aesthetic=4) for d in range(1, 16)}
    for d in good:
        shot(library, f"2024-05-{d:02d}T09:00:00", aesthetic=2)
    good[3] = shot(library, "2024-05-03T18:00:00", aesthetic=5, sharp=9.0)
    shot(library, "2024-05-03T21:00:00", aesthetic=5)
    with client_for(library.store) as c:
        body = c.get("/api/v1/photos/highlights?by=month").json()
        month = body["months"][0]
        assert (body["total"], body["has_videos"], month["month"], month["count"]) == (32, False, "2024-05", 32)
        ids = [p["id"] for p in month["photos"]]
        # 一天一张、一共 12 张，都是当天最好的，按时间从早到晚
        assert len(ids) == 12 and set(ids) <= set(good.values()) and good[3] in ids
        assert [p["taken_at"] for p in month["photos"]] == sorted(p["taken_at"] for p in month["photos"])
        assert month["photos"][0]["color"] == "#336699" and month["photos"][0]["small_url"].startswith(f"/api/v1/photos/{ids[0]}/small?")
        assert picks(c, "year") == {"2024-05": [good[3]]}
        assert all(picks(c) == {"2024-05": ids} for _ in range(3))


def test_few_days_fill_up_with_shots_an_hour_apart(library):
    a = shot(library, "2024-05-01T09:00:00", aesthetic=5)
    shot(library, "2024-05-01T09:00:02", aesthetic=5)   # 连拍的另一张
    shot(library, "2024-05-01T09:40:00", aesthetic=4)   # 隔得不够一小时
    b = shot(library, "2024-05-01T10:00:00", aesthetic=1)
    d = shot(library, "2024-05-20T08:00:00", aesthetic=1)
    for h in range(20):  # 6 月 1 日拍了一整天，2 日只有一张：2 日那张不会被挤掉
        shot(library, f"2024-06-01T{h:02d}:00:00", aesthetic=5)
    lone = shot(library, "2024-06-02T12:00:00", aesthetic=1)
    with client_for(library.store) as c:
        got = picks(c)
        assert got["2024-05"] == [a, b, d]
        assert len(got["2024-06"]) == 12 and got["2024-06"][-1] == lone


def test_star_then_edit_then_score_and_works_before_analysis(library):
    plain, sharp = shot(library, "2024-01-01T08:00:00"), shot(library, "2024-01-02T08:00:00", sharp=50.0)
    with client_for(library.store) as c:
        assert picks(c, "year") == {"2024-01": [sharp]}   # 还没看过图：比清晰度
        nice = shot(library, "2024-01-03T08:00:00", aesthetic=3)
        assert picks(c, "year") == {"2024-01": [nice]}
        edited = shot(library, "2024-01-04T08:00:00")
        fp = library.store.conn.execute("SELECT c.fingerprint FROM photos p JOIN contents c ON c.id=p.content_id WHERE p.id=?", (edited,)).fetchone()[0]
        edits.put(library.store, fp, 0, {"exposure": 0.4})
        assert picks(c, "year") == {"2024-01": [edited]}
        userdata.set_star(library.store, [plain], True)
        assert picks(c, "year") == {"2024-01": [plain]}
        assert picks(c, starred="true") == {"2024-01": [plain]}


def test_unfit_photos_step_aside_but_never_leave_a_month_blank(library, tmp_path):
    other = tmp_path / "gone"
    other.mkdir()
    offline = folders.add(library.store, str(other), "离线盘")
    bad = [dict(scene="|文档截图|"), dict(sensitive_text=1), dict(defects="|失焦模糊|"), dict(defects="|过曝|抖动模糊|"), dict(defects="|误拍|"), dict(folder=offline)]
    for i, why in enumerate(bad):
        shot(library, f"2024-03-{i + 1:02d}T10:00:00", aesthetic=5, **why)
    ok = shot(library, "2024-03-20T10:00:00", aesthetic=1, defects="|过曝|")
    first = shot(library, "2024-02-02T10:00:00", aesthetic=1, scene="|文档截图|")
    shot(library, "2024-02-03T10:00:00", aesthetic=5, defects="|误拍|")
    with library.store.tx() as c:
        c.execute("UPDATE folder_state SET status='offline' WHERE folder_id=?", (offline,))
        if not c.execute("SELECT changes()").fetchone()[0]:
            c.execute("INSERT INTO folder_state(folder_id, status) VALUES(?, 'offline')", (offline,))
    with client_for(library.store) as c:
        assert picks(c) == {"2024-03": [ok], "2024-02": [first]}
        assert picks(c, "year") == {"2024-03": [ok], "2024-02": [first]}
        body = c.get("/api/v1/photos/highlights?by=year").json()
        assert [m["count"] for m in body["months"]] == [7, 2]   # 不当代表的也算在张数里


def test_tucked_photos_only_stand_in_when_asked_for(library):
    keep = shot(library, "2024-03-01T10:00:00", aesthetic=1)
    away = [shot(library, f"2024-03-0{d}T10:00:00", aesthetic=5, tucked=1) for d in (2, 3)]
    with client_for(library.store) as c:
        assert picks(c) == {"2024-03": [keep]}
        assert picks(c, tucked="all") == {"2024-03": [keep]}
        assert c.get("/api/v1/photos/highlights?by=month&tucked=all").json()["total"] == 3
        assert picks(c, tucked="only") == {"2024-03": away}


def test_filters_year_boundary_video_and_bad_parameters(library):
    eve = shot(library, "2023-12-31T23:59:59", camera="Leica", video=True)
    new_year = shot(library, "2024-01-01T00:00:00")
    with client_for(library.store) as c:
        assert picks(c) == {"2024-01": [new_year], "2023-12": [eve]}
        assert picks(c, media="photo") == {"2024-01": [new_year]}
        body = c.get("/api/v1/photos/highlights", params={"by": "year", "camera": "Leica"}).json()
        assert body["total"] == 1 and body["has_videos"] is True and body["months"][0]["photos"][0]["video"] == {"duration": None}
        assert c.get("/api/v1/photos/highlights?by=year&q=nothing-like-this").json() == {"total": 0, "has_videos": False, "months": []}
        for query in ("", "?by=day", "?by=year&nope=1"):
            assert c.get(f"/api/v1/photos/highlights{query}").status_code == 400
        # 和时间线的张数永远一致
        months = c.get("/api/v1/photos/timeline").json()["months"]
        assert months == [{"month": m["month"], "count": m["count"]} for m in c.get("/api/v1/photos/highlights?by=month").json()["months"]]


def test_family_never_sees_or_counts_hidden_folders(library, tmp_path):
    other = tmp_path / "secret"
    other.mkdir()
    secret = folders.add(library.store, str(other), "不给看")
    folders.update(library.store, secret, {"family_hidden": True})
    seen = shot(library, "2024-03-01T10:00:00", aesthetic=1)
    hidden = [shot(library, "2024-03-02T10:00:00", aesthetic=5, folder=secret), shot(library, "2024-04-02T10:00:00", folder=secret)]

    auth.set_password(library.store, "owner-secret-1234")
    auth.save_role(library.store, {"name": "家人", "password": "family-pass-5678", "can": list(access.PERMISSIONS)})
    built = app.build(library.store, Indexer(library.store), token=None)

    def login(pw: str) -> TestClient:
        c = TestClient(built, base_url=BASE, raise_server_exceptions=False, headers={"Origin": BASE})
        assert c.post("/api/v1/session", json={"password": pw}).status_code == 200
        return c

    fam_c = login("family-pass-5678")
    owner_c = login("owner-secret-1234")
    for by in ("year", "month"):
        got = fam_c.get("/api/v1/photos/highlights", params={"by": by}).json()
        assert got["total"] == 1
        assert [(m["month"], m["count"], [p["id"] for p in m["photos"]]) for m in got["months"]] == [("2024-03", 1, [seen])]
        mine = owner_c.get("/api/v1/photos/highlights", params={"by": by}).json()
        assert mine["total"] == 3 and hidden[0] in [p["id"] for p in mine["months"][1]["photos"]]
    # 日视图的时间线与照片列表同样不含隐藏文件夹
    tl = fam_c.get("/api/v1/photos/timeline").json()
    assert tl["total"] == 1 and tl["months"] == [{"month": "2024-03", "count": 1}]
    day = fam_c.get("/api/v1/photos").json()
    assert day["total"] == 1 and [p["id"] for p in day["photos"]] == [seen]


def test_on_this_day_scores_the_same_without_scanning_and_leaves_mmap_alone(library):
    # “往年今天”只查几十张，走逐张查的路子；分数必须和全库那条一模一样
    ids = [shot(library, "2024-01-01T08:00:00"), shot(library, "2024-01-02T08:00:00", aesthetic=4, sharp=9.0),
           shot(library, "2024-01-03T08:00:00", aesthetic=5, defects="|误拍|"), shot(library, "2024-01-04T08:00:00", aesthetic=2)]
    userdata.set_star(library.store, [ids[0]], True)
    fp = library.store.conn.execute("SELECT c.fingerprint FROM photos p JOIN contents c ON c.id=p.content_id WHERE p.id=?", (ids[3],)).fetchone()[0]
    edits.put(library.store, fp, 0, {"exposure": 0.4})
    conn = library.store.conn
    full = highlights.rate(conn, f"p.id IN ({','.join('?' * len(ids))})", ids)
    assert sorted(highlights.rate_ids(conn, ids)) == sorted(full) and len(full) == 4
    assert conn.execute("PRAGMA main.mmap_size").fetchone()[0] == 0
