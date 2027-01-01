"""往年今天（GET /photos/memories）测试。"""
from pinejay import edits, folders, userdata
from pinejay.store import now

from .conftest import client_for, make_photo


def _set_vision(store, photo_id: int, *, aesthetic=None, scene=None, defects=None, sensitive_text=0):
    cid = store.conn.execute("SELECT content_id FROM photos WHERE id=?", (photo_id,)).fetchone()[0]
    with store.tx() as c:
        c.execute(
            """INSERT OR REPLACE INTO vision(content_id, model, prompt_ver, created_at, description, scene, defects, aesthetic, sensitive_text)
               VALUES(?, 'test', 'p1', ?, 'desc', ?, ?, ?, ?)""",
            (cid, now(), scene, defects, aesthetic, sensitive_text),
        )


def test_memories_ranking_filters_burst_offline_and_determinism(library, tmp_path):
    # 2023-06-15：放多张候选，测试排序（星标 > 修过 > 好看分）、过滤（截图/证件/失焦/离线/不可靠时间）和连拍只取 1 张
    make_photo(library.root / "y23/normal.jpg", seed=1, taken="2023-06-15T10:00:00", gps=(30.25, 120.17))
    make_photo(library.root / "y23/starred.jpg", seed=2, taken="2023-06-15T11:00:00", gps=(30.25, 120.17))
    make_photo(library.root / "y23/edited.jpg", seed=3, taken="2023-06-15T12:00:00")
    make_photo(library.root / "y23/high_aes.jpg", seed=4, taken="2023-06-15T13:00:00")
    make_photo(library.root / "y23/screenshot.jpg", seed=5, taken="2023-06-15T14:00:00")
    make_photo(library.root / "y23/idcard.jpg", seed=6, taken="2023-06-15T15:00:00")
    make_photo(library.root / "y23/blurry.jpg", seed=7, taken="2023-06-15T16:00:00")
    # 2022-06-15：一叠连拍，其中封面和一张副张都加星（copies.SHOWN 都会放出来），往年今天仍只取 1 张
    make_photo(library.root / "y22/b1.jpg", seed=10, taken="2022-06-15T09:00:01")
    make_photo(library.root / "y22/b2.jpg", seed=11, taken="2022-06-15T09:00:02")
    make_photo(library.root / "y22/soon.jpg", seed=12, taken="2022-06-15T09:20:00")  # 不是连拍，但离得太近，也不再挑
    # 2021-06-15：仅来自文件夹名/文件时间的照片，绝不能算
    make_photo(library.root / "2021-06-15/by_folder.jpg", seed=20, taken=None)
    # 今年（2026-06-15）不进入往年今天
    make_photo(library.root / "y26/today.jpg", seed=30, taken="2026-06-15T08:00:00")

    # 离线文件夹里的 2020-06-15 照片：离线时不能出现
    off_root = tmp_path / "offline_dir"
    off_root.mkdir()
    off_fid = folders.add(library.store, str(off_root), "离线盘")
    make_photo(off_root / "off.jpg", seed=40, taken="2020-06-15T10:00:00")

    library.index()

    p_star = library.id("y23/starred.jpg")
    p_edit = library.id("y23/edited.jpg")
    p_aes = library.id("y23/high_aes.jpg")
    p_scr = library.id("y23/screenshot.jpg")
    p_doc = library.id("y23/idcard.jpg")
    p_blur = library.id("y23/blurry.jpg")
    b1, b2 = library.id("y22/b1.jpg"), library.id("y22/b2.jpg")
    p_off = library.id("off.jpg")

    userdata.set_star(library.store, [p_star, b1, b2, p_scr, p_doc, p_blur], True)
    fp_edit = library.store.conn.execute(
        "SELECT c.fingerprint FROM photos p JOIN contents c ON c.id=p.content_id WHERE p.id=?", (p_edit,)
    ).fetchone()[0]
    edits.put(library.store, fp_edit, 0, {"exposure": 0.4})

    _set_vision(library.store, p_aes, aesthetic=5)
    _set_vision(library.store, p_scr, aesthetic=5, scene="|文档截图|")
    _set_vision(library.store, p_doc, aesthetic=5, sensitive_text=1)
    _set_vision(library.store, p_blur, aesthetic=5, defects="|失焦模糊|")
    with library.store.tx() as c:
        # 把 b2 设为 b1 的连拍副张，同时 b1/b2 都加了星，验证往年今天仍按连拍去重只取 1 张
        c.execute("UPDATE photos SET like_of=?, like_kind='burst' WHERE id=?", (b1, b2))
        c.execute("UPDATE folder_state SET status='offline' WHERE folder_id=?", (off_fid,))

    with client_for(library.store) as c:
        assert c.get("/api/v1/photos/memories").status_code == 400
        assert c.get("/api/v1/photos/memories?date=bad").status_code == 400

        res = c.get("/api/v1/photos/memories?date=2026-06-15").json()
        assert res["mode"] == "exact"
        assert res["date"] == "2026-06-15"
        # 2023 取星标 + 修过（共 2 张）；2022 连拍只取 1 张；2021 文件夹推测、2020 离线、2026 当年与截图/证件/失焦全被排除
        y23 = [it for it in res["items"] if it["year"] == 2023]
        y22 = [it for it in res["items"] if it["year"] == 2022]
        assert [it["photo"]["id"] for it in y23] == [p_star, p_edit]
        assert y23[0]["years_ago"] == 3 and y23[0]["photo"]["place_name"]
        assert len(y22) == 1 and y22[0]["years_ago"] == 4 and y22[0]["photo"]["id"] in (b1, b2)
        all_ids = {it["photo"]["id"] for it in res["items"]}
        assert not (all_ids & {p_scr, p_doc, p_blur, p_off, library.id("2021-06-15/by_folder.jpg"), library.id("y26/today.jpg")})

        # 同一天多次打开结果完全一致
        res2 = c.get("/api/v1/photos/memories?date=2026-06-15").json()
        assert [it["photo"]["id"] for it in res2["items"]] == [it["photo"]["id"] for it in res["items"]]

        # 若把 2023 的星标和修过都取消，模型高分（aesthetic=5）应排第一
        userdata.set_star(library.store, [p_star], False)
        edits.clear(library.store, fp_edit, 1)
        res3 = c.get("/api/v1/photos/memories?date=2026-06-15").json()
        y23_after = [it["photo"]["id"] for it in res3["items"] if it["year"] == 2023]
        assert y23_after[0] == p_aes


def test_memories_feb29_nearby_fallback_and_year_boundary(library):
    make_photo(library.root / "leap.jpg", seed=1, taken="2024-02-29T10:00:00")
    make_photo(library.root / "near.jpg", seed=2, taken="2023-08-18T10:00:00")
    make_photo(library.root / "ny_eve.jpg", seed=3, taken="2024-12-30T22:00:00")
    library.index()

    leap_id = library.id("leap.jpg")
    near_id = library.id("near.jpg")
    eve_id = library.id("ny_eve.jpg")

    with client_for(library.store) as c:
        # 1. 平年 2 月 28 日并入往年闰年的 2 月 29 日
        feb = c.get("/api/v1/photos/memories?date=2025-02-28").json()
        assert feb["mode"] == "exact" and [it["photo"]["id"] for it in feb["items"]] == [leap_id]
        assert feb["items"][0]["years_ago"] == 1

        # 2. 当天（08-15）没有，找前后 3 天（08-18）-> mode='nearby'
        nb = c.get("/api/v1/photos/memories?date=2026-08-15").json()
        assert nb["mode"] == "nearby" and [it["photo"]["id"] for it in nb["items"]] == [near_id]
        assert nb["items"][0]["years_ago"] == 3

        # 3. 跨年边界：2026-01-01 前后 3 天命中 2024-12-30（1 年前）
        ny = c.get("/api/v1/photos/memories?date=2026-01-01").json()
        assert ny["mode"] == "nearby" and [it["photo"]["id"] for it in ny["items"]] == [eve_id]
        assert ny["items"][0]["years_ago"] == 1

        # 4. 远日期全无命中 -> mode='empty'
        emp = c.get("/api/v1/photos/memories?date=2026-10-10").json()
        assert emp == {"date": "2026-10-10", "mode": "empty", "items": []}


def test_together_cooccurrence_multi_person_auto_album_merge_and_limit(library):
    import numpy as np

    # 创建 12 张照片，放 8 位已命名人物 + 1 位未命名人物 + 1 位隐藏人物
    for i in range(12):
        make_photo(library.root / f"g_{i:02d}.jpg", seed=200 + i, taken=f"2025-05-{i + 1:02d}T10:00:00")
    library.index()
    pids = [library.id(f"g_{i:02d}.jpg") for i in range(12)]
    cids = [library.store.conn.execute("SELECT content_id FROM photos WHERE id=?", (pid,)).fetchone()[0] for pid in pids]

    vec = np.ones(128, dtype=np.float32).tobytes()
    with library.store.tx() as c:
        p_main = c.execute("INSERT INTO u.people(name, hidden, created_at) VALUES('主角', 0, ?)", (now(),)).lastrowid
        named = [c.execute("INSERT INTO u.people(name, hidden, created_at) VALUES(?, 0, ?)", (f"朋友{i}", now())).lastrowid for i in range(8)]
        p_unnamed = c.execute("INSERT INTO u.people(name, hidden, created_at) VALUES(NULL, 0, ?)", (now(),)).lastrowid
        p_hidden = c.execute("INSERT INTO u.people(name, hidden, created_at) VALUES('路人甲', 1, ?)", (now(),)).lastrowid

        def add_face(photo_idx: int, person_id: int, slot: int):
            c.execute(
                "INSERT INTO faces(content_id, x, y, w, h, score, vec, person_id) VALUES(?, ?, 0.1, 0.12, 0.12, 0.95, ?, ?)",
                (cids[photo_idx], 0.05 + slot * 0.1, vec, person_id),
            )

        # 主角在 0..9 共 10 张照片中出现
        for i in range(10):
            add_face(i, p_main, 0)
        # 朋友0 与主角同框 5 张（0..4），朋友1 同框 4 张（0..3），朋友2 同框 3 张（0..2），朋友3..7 各同框 2/2/2/1/1 张
        counts_map = [(named[0], range(5)), (named[1], range(4)), (named[2], range(3)),
                      (named[3], [0, 5]), (named[4], [1, 6]), (named[5], [2, 7]),
                      (named[6], [8]), (named[7], [9]),
                      (p_unnamed, range(8)), (p_hidden, range(8))]
        for slot, (person_id, idxs) in enumerate(counts_map, start=1):
            for idx in idxs:
                add_face(idx, person_id, slot)

    with client_for(library.store) as c:
        # 1. 同框最多返回 6 个，不含未命名和隐藏人物，按合照张数降序
        r1 = c.get(f"/api/v1/people/{p_main}/together").json()["people"]
        assert len(r1) == 6
        assert [p["id"] for p in r1[:3]] == [named[0], named[1], named[2]]
        assert [p["photos"] for p in r1[:3]] == [5, 4, 3]
        assert p_unnamed not in {p["id"] for p in r1}
        assert p_hidden not in {p["id"] for p in r1}
        assert all(p["face_url"] for p in r1)

        # 2. 点一下看两人都在的照片，再加第三个人
        two = c.get(f"/api/v1/photos?person_id={p_main}&person_id={named[0]}").json()
        assert two["total"] == 5 and {p["id"] for p in two["photos"]} == set(pids[:5])
        with_b = c.get(f"/api/v1/people/{p_main}/together?with={named[0]}").json()["people"]
        assert with_b[0]["id"] == named[1] and with_b[0]["photos"] == 4
        three = c.get(f"/api/v1/photos?person_id={p_main}&person_id={named[0]}&person_id={named[1]}").json()
        assert three["total"] == 4 and {p["id"] for p in three["photos"]} == set(pids[:4])

        # 3. 存成“这几个人都在”的自动相册；新照片加入后自动出现
        alb = c.post("/api/v1/albums", json={"title": "三人行", "filters": {"person_id": [p_main, named[0], named[1]]}}).json()
        assert alb["photos"] == 4
        assert c.get(f"/api/v1/photos?album_id={alb['id']}").json()["total"] == 4
        with library.store.tx() as tx:
            for slot, person_id in enumerate((p_main, named[0], named[1])):
                tx.execute(
                    "INSERT INTO faces(content_id, x, y, w, h, score, vec, person_id) VALUES(?, ?, 0.2, 0.12, 0.12, 0.95, ?, ?)",
                    (cids[10], 0.1 + slot * 0.2, vec, person_id),
                )
        assert c.get(f"/api/v1/albums/{alb['id']}").json()["photos"] == 5
        assert pids[10] in {p["id"] for p in c.get(f"/api/v1/photos?album_id={alb['id']}").json()["photos"]}

        # 4. 合并朋友1 和 朋友6：朋友1 与主角的合照数应变成去重后的 5+1=6 张（0..3 + 10 + 8），朋友6 消失
        assert c.post(f"/api/v1/people/{named[1]}/merge", json={"person_ids": [named[6]]}).status_code == 200
        after_merge = c.get(f"/api/v1/people/{p_main}/together").json()["people"]
        by_id = {p["id"]: p["photos"] for p in after_merge}
        assert by_id[named[1]] == 6
        assert named[6] not in by_id



def test_tucked_photos_stay_out_of_memories_and_together(library):
    make_photo(library.root / "keep.jpg", seed=1, taken="2023-06-15T10:00:00")
    make_photo(library.root / "away.jpg", seed=2, taken="2023-06-15T14:00:00")
    library.index()
    keep, away = library.id("keep.jpg"), library.id("away.jpg")
    vec = bytes(128 * 4)
    with library.store.tx() as c:
        a, b = (c.execute("INSERT INTO u.people(name, hidden, created_at) VALUES(?, 0, ?)", (n, now())).lastrowid for n in ("甲", "乙"))
        for pid in (keep, away):
            for person in (a, b):
                c.execute("INSERT INTO faces(content_id, x, y, w, h, score, vec, person_id) SELECT content_id, 0.1, 0.1, 0.1, 0.1, 0.9, ?, ? FROM photos WHERE id=?", (vec, person, pid))

    with client_for(library.store) as c:
        days = lambda: {it["photo"]["id"] for it in c.get("/api/v1/photos/memories?date=2026-06-15").json()["items"]}
        both = lambda: [p["photos"] for p in c.get(f"/api/v1/people/{a}/together").json()["people"]]
        assert days() == {keep, away} and both() == [2]
        assert c.post("/api/v1/photos/tuck", json={"photo_ids": [away], "tucked": True}).status_code == 200
        assert days() == {keep} and both() == [1]
        assert c.post("/api/v1/photos/tuck", json={"photo_ids": [away], "tucked": False}).status_code == 200
        assert days() == {keep, away} and both() == [2]
