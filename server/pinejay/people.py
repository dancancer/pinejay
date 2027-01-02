"""人物：找出照片里的脸，把像同一个人的归到一起。全部在本机完成，默认关闭。

脸和分组在 library.db，可以重算；用户动过的人（起了名、隐藏、合并、移出照片）在 user.db，
并记下每张脸在哪份内容的什么位置，library.db 重建后凭它把名字接回来。
"""
import importlib.util
import io
import json
import logging
import threading
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from PIL import Image

from . import copies, settings, tuck
from .access import OWNER, Access
from .errors import ApiError
from .models import ModelFile
from .store import clear_error, now, record_error, retryable

log = logging.getLogger(__name__)

MODEL = "yunet-2023mar+sface-2021dec"
FILES = (   # 找脸、比对；YuNet 是 MIT，SFace 是 Apache 2.0
    ModelFile("opencv/face_detection_yunet", "3cc26e7f1014a5ee5d74a42acee58bafc9d0a310", "face_detection_yunet_2023mar.onnx",
              "face_detection_yunet_2023mar.onnx", "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"),
    ModelFile("opencv/face_recognition_sface", "3d7082438a6e4551e840c9b2bb60b71e8da4b524", "face_recognition_sface_2021dec.onnx",
              "face_recognition_sface_2021dec.onnx", "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"),
)

MIN_SCORE = 0.8       # 更低的多是花纹、远处的路人
MIN_EDGE = 40         # 预览图上小于这么多像素的脸看不清，归错的比归对的多
# 用真实家庭照片比较过：低于 0.4 会把几个婴儿并成一个，高于 0.5 会把同一个人拆成好几组
SAME = 0.42           # 与一组人的平均相似度达到它才算同一个人
SEED = 0.46           # 新成一组时要求两两更像一些
SAME_NAMED = 0.5      # 自动并进已经起过名的人，要求更严
NEW_GROUP = 3         # 至少这么多张脸才新成一组，免得满屏都是路人
SAME_SPOT = 0.03      # 同一份内容里，中心相差不到画面的这么多就是同一张脸
PARALLEL = 2


def installed() -> bool:
    return importlib.util.find_spec("cv2") is not None


class Finder:
    def __init__(self, files):
        self.files, self._local = files, threading.local()

    def _nets(self):
        if not hasattr(self._local, "nets"):
            import cv2
            self._local.nets = (cv2.FaceDetectorYN.create(str(self.files[0]), "", (320, 320), MIN_SCORE, 0.3, 500),
                                cv2.FaceRecognizerSF.create(str(self.files[1]), ""))
        return self._local.nets

    def faces(self, source: Path | bytes) -> list[dict]:
        """位置用占画面的比例表示，换了预览尺寸也不用重算。"""
        detector, recognizer = self._nets()
        with Image.open(io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source) as im:
            pixels = np.asarray(im.convert("RGB"))[:, :, ::-1].copy()
        h, w = pixels.shape[:2]
        detector.setInputSize((w, h))
        found, out = detector.detect(pixels)[1], []
        for f in found if found is not None else ():
            if min(f[2], f[3]) < MIN_EDGE:
                continue
            v = recognizer.feature(recognizer.alignCrop(pixels, f)).ravel().astype(np.float32)
            out.append({"x": float(f[0] / w), "y": float(f[1] / h), "w": float(f[2] / w), "h": float(f[3] / h),
                        "score": float(f[14]), "vec": v / np.linalg.norm(v)})
        return out


# ---------- 后台步骤 ----------

PENDING = f"""SELECT p.id, c.id AS content_id, c.fingerprint FROM photos p JOIN contents c ON c.id=p.content_id
              LEFT JOIN face_scans s ON s.content_id=c.id
              WHERE c.preview_edge IS NOT NULL AND (s.content_id IS NULL OR s.model<>:model) AND {retryable('people')}
              GROUP BY c.id ORDER BY p.taken_at DESC, p.id DESC LIMIT :limit"""


def run(ctx, limit: int, finder=None) -> int:
    store = ctx.store
    if not settings.load(store.conn).people_enabled:
        return 0
    todo = store.conn.execute(PENDING, {"model": MODEL, "since": ctx.since, "limit": limit}).fetchall()
    if not todo:
        # 恢复旧备份清掉悬空的人物编号后，即使没有未扫描的照片也要把这些脸重新分组
        if store.conn.execute("SELECT 1 FROM state WHERE key='people_regroup'").fetchone():
            with store.tx() as c:
                c.execute("DELETE FROM state WHERE key='people_regroup'")
                group(c, None)
            return 1
        return 0
    if not (finder or installed()):
        return 0
    finder = finder or ctx.face_finder()

    def work(r):
        try:
            found = store.read_preview(r["fingerprint"], "preview")
            if found is None:
                raise OSError("找不到这张照片的预览图")
            return finder.faces(found[1])
        except Exception as exc:
            return exc

    with ThreadPoolExecutor(PARALLEL) as pool:
        results = list(pool.map(work, todo))
    with store.tx() as c:
        for r, found in zip(todo, results):
            if isinstance(found, Exception):
                record_error(c, r["id"], "people", f"{type(found).__name__}: {found}")
                continue
            c.execute("DELETE FROM faces WHERE content_id=?", (r["content_id"],))
            c.executemany("INSERT INTO faces(content_id, x, y, w, h, score, vec) VALUES(?,?,?,?,?,?,?)",
                          [(r["content_id"], f["x"], f["y"], f["w"], f["h"], f["score"], f["vec"].tobytes()) for f in found])
            c.execute("INSERT OR REPLACE INTO face_scans(content_id, model) VALUES(?,?)", (r["content_id"], MODEL))
            clear_error(c, r["id"], "people")
        # 最后一批再把所有没归属的脸重新比一遍，补上先出现、后来才认得出的
        if len(todo) < limit:
            c.execute("DELETE FROM state WHERE key='people_regroup'")
        group(c, None if len(todo) < limit else {r["content_id"] for r in todo})
    return len(todo)


def _same_spot(a, b) -> bool:
    return abs(a[0] - b[0]) < SAME_SPOT and abs(a[1] - b[1]) < SAME_SPOT


def _spot_dist2(a: tuple[float, float], b: tuple[float, float]) -> float:
    dx, dy = a[0] - b[0], a[1] - b[1]
    return dx * dx + dy * dy


def _known(c) -> dict[str, list]:
    """内容指纹 -> [(中心, 人物, 是不是这个人)]，用户确认过的。"""
    out = defaultdict(list)
    for r in c.execute("SELECT fingerprint, cx, cy, person_id, belongs FROM u.person_faces"):
        out[r["fingerprint"]].append(((r["cx"], r["cy"]), r["person_id"], r["belongs"]))
    return out


def _match_known(faces: list[tuple[int, float, float]], records: list[tuple[tuple[float, float], int, int]],
                 valid_people) -> tuple[dict[int, int], dict[int, set[int]]]:
    """以 u.person_faces 记录为准匹配同一份内容里的脸：每条记录只认离它最近且在 SAME_SPOT 内的脸；
    一张脸被多条“是这个人”的记录选中时取最近的；“不是这个人”的记录也只作用在离它最近的那张脸上。
    """
    best: dict[int, tuple[float, int]] = {}
    barred: dict[int, set[int]] = defaultdict(set)
    for spot, pid, belongs in records:
        if belongs and pid not in valid_people:
            continue
        near = [(_spot_dist2(spot, (cx, cy)), fid) for fid, cx, cy in faces if _same_spot(spot, (cx, cy))]
        if not near:
            continue
        dist2, fid = min(near)
        if not belongs:
            barred[fid].add(pid)
        elif fid not in best or dist2 < best[fid][0]:
            best[fid] = (dist2, pid)
    return {fid: pid for fid, (_, pid) in best.items()}, barred


def group(c, fresh: set[int] | None = None) -> None:
    """给还没有归属的脸找人，再把其实是同一个人的组并起来。

    fresh 是刚找过脸的内容，只比它们的脸，库再大每批也不慢；None 表示全部重新比。
    """
    rows = c.execute("""SELECT a.id, a.content_id, a.vec, a.x+a.w/2 AS cx, a.y+a.h/2 AS cy, ct.fingerprint FROM faces a
                        JOIN contents ct ON ct.id=a.content_id WHERE a.person_id IS NULL ORDER BY a.id""").fetchall()
    if not rows:
        return
    known = _known(c)
    people = {r["id"]: r for r in c.execute("SELECT id, name, hidden FROM u.people")}
    sums, sizes, together = {}, Counter(), set()
    for pid, content_id, blob in c.execute("SELECT person_id, content_id, vec FROM faces WHERE person_id IS NOT NULL"):
        together.add((content_id, pid))   # 一张照片里不会有两个同一个人
        v = np.frombuffer(blob, np.float32)
        sums[pid] = sums[pid] + v if pid in sums else v.copy()
        sizes[pid] += 1
    vecs = np.stack([np.frombuffer(r["vec"], np.float32) for r in rows])
    owner: list[int | None] = [None] * len(rows)
    barred: list[set] = [set() for _ in rows]

    def join(i, pid):
        owner[i] = pid
        together.add((rows[i]["content_id"], pid))
        sums[pid] = sums[pid] + vecs[i] if pid in sums else vecs[i].copy()
        sizes[pid] += 1

    # 按整张图里的所有脸做最近匹配，避免已确认的脸把旁边没确认的脸也吸走
    wanted_by_fid: dict[int, int] = {}
    barred_by_fid: dict[int, set[int]] = defaultdict(set)
    fp_by_cid = {r["content_id"]: r["fingerprint"] for r in rows if r["fingerprint"] in known}
    if fp_by_cid:
        cids = list(fp_by_cid)
        all_faces: dict[int, list[tuple[int, float, float]]] = defaultdict(list)
        for i in range(0, len(cids), 900):
            chunk = cids[i:i + 900]
            marks = ",".join("?" * len(chunk))
            for f in c.execute(f"SELECT id, content_id, x+w/2 AS cx, y+h/2 AS cy FROM faces WHERE content_id IN ({marks})", chunk):
                all_faces[f["content_id"]].append((f["id"], f["cx"], f["cy"]))
        for cid, fp in fp_by_cid.items():
            wanted, barred_map = _match_known(all_faces[cid], known[fp], people)
            wanted_by_fid.update(wanted)
            for fid, pids in barred_map.items():
                barred_by_fid[fid].update(pids)

    for i, r in enumerate(rows):
        fid = r["id"]
        if fid in barred_by_fid:
            barred[i].update(barred_by_fid[fid])
        if (pid := wanted_by_fid.get(fid)) is not None and (r["content_id"], pid) not in together:
            join(i, pid)

    new = [i for i, r in enumerate(rows) if owner[i] is None and (fresh is None or r["content_id"] in fresh)]
    if new and (ids := [p for p in sums if p in people]):
        scores = vecs[new] @ np.stack([sums[p] / sizes[p] for p in ids]).T
        for n in np.argsort(-scores.max(1)):
            i = new[n]
            for k in np.argsort(-scores[n])[:5]:
                if scores[n, k] < SAME:
                    break
                if (scores[n, k] >= (SAME_NAMED if people[ids[k]]["name"] else SAME) and ids[k] not in barred[i]
                        and (rows[i]["content_id"], ids[k]) not in together):
                    join(i, ids[k])
                    break

    free = [i for i in range(len(rows)) if owner[i] is None and not barred[i]]
    if len(free) >= NEW_GROUP:
        V = vecs[free]
        news = set(new)
        near = {i: np.flatnonzero(V @ V[i] >= SEED) for i, row in enumerate(free) if row in news}
        for i in sorted(near, key=lambda i: -len(near[i])):
            if owner[free[i]] is not None:
                continue
            total, members, photos = V[i].copy(), [i], {rows[free[i]]["content_id"]}
            for j in sorted(near[i], key=lambda j: -float(V[i] @ V[j])):
                if (j != i and owner[free[j]] is None and rows[free[j]]["content_id"] not in photos
                        and float(total @ V[j]) / len(members) >= SAME):
                    members.append(j)
                    photos.add(rows[free[j]]["content_id"])
                    total += V[j]
            if len(members) >= NEW_GROUP:
                pid = c.execute("INSERT INTO u.people(created_at) VALUES(?)", (now(),)).lastrowid
                people[pid] = {"id": pid, "name": None, "hidden": 0}
                for j in members:
                    join(free[j], pid)
    c.executemany("UPDATE faces SET person_id=? WHERE id=?", [(p, r["id"]) for p, r in zip(owner, rows) if p is not None])
    _join_alike(c, people, sums, sizes, together)
    # 新归到已确认的人名下的脸也记下来，重建后不用重新猜
    remember(c, [p for p in set(owner) if p is not None and (people[p]["name"] or people[p]["hidden"])])


def _join_alike(c, people, sums, sizes, together) -> None:
    ids = [p for p in sums if p in people]
    if len(ids) < 2:
        return
    mean = np.stack([sums[p] / sizes[p] for p in ids])
    scores = mean @ mean.T
    np.fill_diagonal(scores, -1)
    alive = np.ones(len(ids), bool)
    where = defaultdict(set)
    for content_id, pid in together:
        where[pid].add(content_id)
    while True:
        a, b = np.unravel_index(scores.argmax(), scores.shape)
        if scores[a, b] < SAME:
            return
        one, two = people[ids[a]], people[ids[b]]
        settled = [bool(p["name"] or p["hidden"]) for p in (one, two)]
        # 常在同一张照片里出现的是两个人，长得再像也不并；个别重合可能是认错了一张，不算
        apart = len(where[ids[a]] & where[ids[b]]) * 10 > min(len(where[ids[a]]), len(where[ids[b]]))
        if apart or all(settled) or one["hidden"] or two["hidden"] or (any(settled) and scores[a, b] < SAME_NAMED):
            scores[a, b] = scores[b, a] = -1
            continue
        keep, drop = (b, a) if settled[1] or (not settled[0] and sizes[ids[b]] > sizes[ids[a]]) else (a, b)
        k, d = ids[keep], ids[drop]
        c.execute("UPDATE faces SET person_id=? WHERE person_id=?", (k, d))
        c.execute("DELETE FROM u.people WHERE id=?", (d,))
        sums[k], sizes[k] = sums[k] + sums[d], sizes[k] + sizes[d]
        where[k] |= where[d]
        if people[k]["name"]:
            remember(c, [k])
        alive[drop] = False
        scores[drop, :] = scores[:, drop] = -1
        row = mean @ (sums[k] / sizes[k])
        mean[keep] = sums[k] / sizes[k]
        row[~alive] = -1
        row[keep] = -1
        scores[keep, :] = scores[:, keep] = row


# ---------- 用户的操作 ----------

def remember(c, person_ids) -> None:
    for pid in person_ids:
        c.execute("""INSERT OR REPLACE INTO u.person_faces(person_id, fingerprint, cx, cy, belongs)
                     SELECT a.person_id, ct.fingerprint, ROUND(a.x+a.w/2, 4), ROUND(a.y+a.h/2, 4), 1
                     FROM faces a JOIN contents ct ON ct.id=a.content_id WHERE a.person_id=?""", (pid,))


def tidy(store) -> None:
    """清掉指向已不存在人物的悬空编号，并删掉没有脸的未命名分组。"""
    with store.tx() as c:
        cleared = c.execute(
            "UPDATE faces SET person_id=NULL WHERE person_id IS NOT NULL AND person_id NOT IN (SELECT id FROM u.people)"
        ).rowcount
        c.execute("DELETE FROM u.people WHERE name IS NULL AND hidden=0 AND id NOT IN (SELECT person_id FROM faces WHERE person_id IS NOT NULL)")
        if cleared:
            c.execute("INSERT OR REPLACE INTO state(key, value) VALUES('people_regroup', '1')")


def restore_confirmed(store) -> None:
    """恢复备份后，按备份里的 u.person_faces 把已确认归属（及排除）同步回 library.db 的 faces。"""
    with store.tx() as c:
        valid_people = {r[0] for r in c.execute("SELECT id FROM u.people")}
        known = _known(c)
        if not known:
            return
        cleared = 0
        fps = list(known)
        for i in range(0, len(fps), 500):
            chunk = fps[i:i + 500]
            marks = ",".join("?" * len(chunk))
            by_content: dict[int, tuple[str, list[tuple[int, float, float, int | None]]]] = {}
            for f in c.execute(
                f"""SELECT a.id, a.content_id, a.person_id, a.x+a.w/2 AS cx, a.y+a.h/2 AS cy, ct.fingerprint
                    FROM faces a JOIN contents ct ON ct.id=a.content_id WHERE ct.fingerprint IN ({marks})""",
                chunk,
            ).fetchall():
                entry = by_content.get(f["content_id"])
                if entry is None:
                    entry = (f["fingerprint"], [])
                    by_content[f["content_id"]] = entry
                entry[1].append((f["id"], f["cx"], f["cy"], f["person_id"]))
            for fp, face_rows in by_content.values():
                wanted, barred_map = _match_known([(fid, cx, cy) for fid, cx, cy, _ in face_rows], known[fp], valid_people)
                for fid, _, _, cur_pid in face_rows:
                    if fid in wanted:
                        if cur_pid != wanted[fid]:
                            c.execute("UPDATE faces SET person_id=? WHERE id=?", (wanted[fid], fid))
                    elif cur_pid is not None and cur_pid in barred_map.get(fid, ()):
                        c.execute("UPDATE faces SET person_id=NULL WHERE id=?", (fid,))
                        cleared += 1
        if cleared:
            c.execute("INSERT OR REPLACE INTO state(key, value) VALUES('people_regroup', '1')")


def _require(conn, person_id: int):
    row = conn.execute("SELECT * FROM u.people WHERE id=?", (person_id,)).fetchone()
    if row is None:
        raise ApiError("not_found", "没有这个人物", 404)
    return row


def update(store, person_id: int, changes: dict, access: Access = OWNER) -> None:
    visible = lambda pid: access.is_owner or bool(listing(store.conn, only=pid, access=access))
    if not visible(person_id):
        raise ApiError("not_found", "没有这个人物", 404)
    with store.tx() as c:
        _require(c, person_id)
        if "name" in changes:
            name = changes["name"]
            if name is not None and (not isinstance(name, str) or len(name.strip()) > 80):
                raise ApiError("invalid_parameter", "名字应为 80 字以内的文字", details={"parameter": "name"})
            name = (name or "").strip() or None
            # 和家人看不到的人重名时照样存，说“已经有了”就等于说出了那个人；主人看到两个同名的，自己合并就行
            other = next((r[0] for r in c.execute("SELECT id FROM u.people WHERE name=? AND id<>?", (name, person_id)).fetchall() if visible(r[0])), None) if name else None
            if other:
                raise ApiError("name_taken", f"已经有一个“{name}”了" + ("，要合并到一起吗？" if access.is_owner else ""), 409, {"person_id": other})
            c.execute("UPDATE u.people SET name=? WHERE id=?", (name, person_id))
        if "hidden" in changes:
            c.execute("UPDATE u.people SET hidden=? WHERE id=?", (int(changes["hidden"]), person_id))
        remember(c, [person_id])


def merge(store, person_id: int, others: list[int]) -> None:
    with store.tx() as c:
        target = _require(c, person_id)
        merged: set[int] = set()
        for other in dict.fromkeys(others):
            if other == person_id:
                continue
            row = _require(c, other)
            if not target["name"] and row["name"]:
                c.execute("UPDATE u.people SET name=? WHERE id=?", (row["name"], person_id))
                target = dict(target, name=row["name"])
            c.execute("UPDATE faces SET person_id=? WHERE person_id=?", (person_id, other))
            c.execute("UPDATE OR REPLACE u.person_faces SET person_id=? WHERE person_id=? AND belongs=1", (person_id, other))
            c.execute("DELETE FROM u.people WHERE id=?", (other,))
            merged.add(other)
        if merged:
            # 如果有自动相册按人物筛选引用了被并掉的人，一并改到保留的人物上
            for aid, raw_f in c.execute("SELECT id, filters FROM u.albums WHERE filters IS NOT NULL").fetchall():
                flt = json.loads(raw_f)
                if "person_id" not in flt:
                    continue
                val = flt["person_id"]
                if isinstance(val, list):
                    nxt = list(dict.fromkeys(person_id if x in merged else x for x in val))
                    if nxt != val:
                        flt["person_id"] = nxt[0] if len(nxt) == 1 else nxt
                        c.execute("UPDATE u.albums SET filters=? WHERE id=?", (json.dumps(flt, ensure_ascii=False), aid))
                elif val in merged:
                    flt["person_id"] = person_id
                    c.execute("UPDATE u.albums SET filters=? WHERE id=?", (json.dumps(flt, ensure_ascii=False), aid))
        remember(c, [person_id])


def remove(store, person_id: int, photo_ids: list[int]) -> None:
    """这些照片里的不是这个人；以后也不会再自动归进来。"""
    with store.tx() as c:
        _require(c, person_id)
        for pid in photo_ids:
            for f in c.execute("""SELECT a.id, ct.fingerprint, ROUND(a.x+a.w/2, 4) AS cx, ROUND(a.y+a.h/2, 4) AS cy FROM faces a
                                  JOIN contents ct ON ct.id=a.content_id JOIN photos p ON p.content_id=ct.id
                                  WHERE p.id=? AND a.person_id=?""", (pid, person_id)).fetchall():
                c.execute("INSERT OR REPLACE INTO u.person_faces(person_id, fingerprint, cx, cy, belongs) VALUES(?,?,?,?,0)",
                          (person_id, f["fingerprint"], f["cx"], f["cy"]))
                c.execute("UPDATE faces SET person_id=NULL WHERE id=?", (f["id"],))


# ---------- 查询 ----------

# 选头像用同一段查询：只从有预览图的照片里挑最清楚的一张，保证列表、304 与头像一致
BEST_FACE = """SELECT a.id FROM faces a JOIN contents ct ON ct.id=a.content_id
               WHERE a.person_id={pid} AND ct.preview_edge IS NOT NULL
               ORDER BY a.w*a.h*a.score DESC, a.id LIMIT 1"""


def _best_face_sql(conn, pid_expr: str, access: Access) -> tuple[str, list]:
    """选头像用同一段查询；过滤已收起照片，有隐藏文件夹时也只从可见照片里挑。"""
    f_sql, f_args = access.folder_clause("fp")
    tuck_on = tuck.enabled(conn)
    if not f_sql and not tuck_on:
        return BEST_FACE.format(pid=pid_expr), []
    shown_fp = tuck.shown(conn, "fp")
    extra = f" AND {f_sql}" if f_sql else ""
    sql = (f"SELECT a.id FROM faces a JOIN contents ct ON ct.id=a.content_id "
           f"WHERE a.person_id={pid_expr} AND ct.preview_edge IS NOT NULL "
           f"AND EXISTS (SELECT 1 FROM photos fp WHERE fp.content_id=a.content_id AND {shown_fp}{extra}) "
           f"ORDER BY a.w*a.h*a.score DESC, a.id LIMIT 1")
    return sql, f_args


def listing(conn, hidden: bool = False, only: int | None = None, access: Access = OWNER) -> list[dict]:
    if access.is_family and hidden:
        return []
    f_sql, f_args = access.folder_clause("p")
    face_sql, face_args = _best_face_sql(conn, "k.id", access)
    shown = tuck.shown(conn)
    join_extra = f" AND {f_sql}" if f_sql else ""
    if only is not None:
        where_sql = "k.id=? AND k.hidden=0" if access.is_family else "k.id=?"
        where_args = [only]
    else:
        where_sql = "k.hidden=?"
        where_args = [int(hidden)]
    having_sql = "HAVING photos>0" if access.is_family else "HAVING photos>0 OR k.name IS NOT NULL OR ? IS NOT NULL"
    having_args = [] if access.is_family else [only]
    rows = conn.execute(
        f"""SELECT k.id, k.name, k.hidden, COUNT(DISTINCT p.id) AS photos, ({face_sql}) AS face_id
            FROM u.people k LEFT JOIN faces a ON a.person_id=k.id LEFT JOIN photos p ON p.content_id=a.content_id AND {shown}{join_extra}
            WHERE {where_sql} GROUP BY k.id
            {having_sql}
            ORDER BY k.name IS NULL, photos DESC, k.id""",
        [*face_args, *f_args, *where_args, *having_args],
    ).fetchall()
    return [{"id": r["id"], "name": r["name"], "hidden": bool(r["hidden"]), "photos": r["photos"],
             "face_url": r["face_id"] and f"/api/v1/people/{r['id']}/face?v={r['face_id']}"} for r in rows]


def together(conn, person_id: int, with_ids: list[int] = (), limit: int = 6, access: Access = OWNER) -> list[dict]:
    """列出最常和指定人物（可叠加多位）同时出现的已命名人物，最多 limit 个。"""
    row = _require(conn, person_id)
    if access.is_family and row["hidden"]:
        raise ApiError("not_found", "没有这个人物", 404)
    f_sql, f_args = access.folder_clause("p")
    extra = f" AND {f_sql}" if f_sql else ""
    shown = tuck.shown(conn)
    if access.is_family:
        seen = conn.execute(
            f"SELECT 1 FROM faces a JOIN photos p ON p.content_id=a.content_id WHERE a.person_id=? AND {shown}{extra} LIMIT 1",
            [person_id, *f_args],
        ).fetchone()
        if seen is None:
            raise ApiError("not_found", "没有这个人物", 404)

    selected = list(dict.fromkeys([person_id, *(i for i in with_ids if i != person_id)]))
    if access.is_family and len(selected) > 1:
        others = selected[1:]
        marks = ",".join("?" * len(others))
        valid = conn.execute(f"SELECT COUNT(*) FROM u.people WHERE id IN ({marks}) AND hidden=0", others).fetchone()[0]
        if valid != len(others):
            return []

    if len(selected) == 1:
        shared_sql = "SELECT DISTINCT content_id FROM faces WHERE person_id=?"
    else:
        shared_sql = " INTERSECT ".join("SELECT content_id FROM faces WHERE person_id=?" for _ in selected)
    excl = ",".join("?" * len(selected))
    rows = conn.execute(
        f"""WITH shared_c AS ({shared_sql}),
                 visible_p AS (
                     SELECT p.id AS photo_id, p.content_id
                     FROM shared_c sc
                     JOIN photos p ON p.content_id=sc.content_id
                     WHERE {shown}{extra}
                 )
            SELECT k.id, k.name, COUNT(DISTINCT vp.photo_id) AS photos
            FROM visible_p vp
            JOIN faces f ON f.content_id=vp.content_id
            JOIN u.people k ON k.id=f.person_id
            WHERE k.hidden=0 AND k.name IS NOT NULL AND k.id NOT IN ({excl})
            GROUP BY k.id
            HAVING photos > 0
            ORDER BY photos DESC, k.id
            LIMIT ?""",
        [*selected, *f_args, *selected, limit],
    ).fetchall()
    if not rows:
        return []
    face_sql, face_args = _best_face_sql(conn, "?", access)
    out = []
    for r in rows:
        f_row = conn.execute(face_sql, [r["id"], *face_args]).fetchone()
        fid = f_row[0] if f_row else None
        out.append({"id": r["id"], "name": r["name"], "photos": r["photos"],
                    "face_url": fid and f"/api/v1/people/{r['id']}/face?v={fid}"})
    return out


def in_photo(conn, content_id: int | None, access: Access = OWNER) -> list[dict]:
    if access.is_owner:
        return [dict(r) for r in conn.execute(
            """SELECT k.id, k.name, MIN(a.x) AS x FROM faces a JOIN u.people k ON k.id=a.person_id
               WHERE a.content_id=? AND k.hidden=0 GROUP BY k.id ORDER BY x""", (content_id,))]
    f_sql, f_args = access.folder_clause("p")
    extra = f" AND {f_sql}" if f_sql else ""
    shown = tuck.shown(conn)
    return [dict(r) for r in conn.execute(
        f"""SELECT k.id, k.name, MIN(a.x) AS x FROM faces a JOIN u.people k ON k.id=a.person_id
            WHERE a.content_id=? AND k.hidden=0
              AND EXISTS (SELECT 1 FROM faces a2 JOIN photos p ON p.content_id=a2.content_id
                          WHERE a2.person_id=k.id AND {shown}{extra})
            GROUP BY k.id ORDER BY x""", [content_id, *f_args])]


def face_id(conn, person_id: int, access: Access = OWNER) -> int | None:
    """只查最清楚且有预览图那张脸的编号，不读预览图也不裁剪，供 304 快速校验。"""
    row = _require(conn, person_id)
    if access.is_family and row["hidden"]:
        raise ApiError("not_found", "没有这个人物", 404)
    sql, args = _best_face_sql(conn, "?", access)
    r = conn.execute(sql, [person_id, *args]).fetchone()
    if access.is_family and r is None:
        raise ApiError("not_found", "没有这个人物", 404)
    return r[0] if r else None


def face(store, person_id: int, edge: int = 240, access: Access = OWNER) -> tuple[bytes, int]:
    """最清楚且有预览图的那张脸，四周留一点头发和下巴。返回 (JPEG 字节, 脸部编号)。"""
    conn = store.conn
    fid = face_id(conn, person_id, access=access)
    r = conn.execute("SELECT a.*, ct.fingerprint FROM faces a JOIN contents ct ON ct.id=a.content_id WHERE a.id=?", (fid,)).fetchone() if fid else None
    found = store.read_preview(r["fingerprint"], "preview") if r else None
    if found is None:
        raise ApiError("photo_not_ready", "这个人物还没有可用的照片", 404)
    with Image.open(io.BytesIO(found[1])) as im:
        w, h = im.size
        half = min(max(r["w"] * w, r["h"] * h) * 0.8, w / 2, h / 2)
        cx = min(max((r["x"] + r["w"] / 2) * w, half), w - half)
        cy = min(max((r["y"] + r["h"] / 2) * h, half), h - half)
        buf = io.BytesIO()
        im.convert("RGB").resize((edge, edge), Image.Resampling.LANCZOS, box=(cx - half, cy - half, cx + half, cy + half)).save(buf, "JPEG", quality=88)
    return buf.getvalue(), fid
