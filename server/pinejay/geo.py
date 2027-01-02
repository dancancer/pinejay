"""确定每张照片的拍摄地点。来源按可靠程度依次为：

1. manual：用户自己填的；
2. gps：照片自带；
3. nearby：借用两小时内另一张带 GPS 的照片（多半是手机照片），按世界时比较，见 clock.py；
4. model：用户开启后，把同一天的照片交错分成两组，让视觉模型各判断一次，写到两次都认同的那一级（市、省或国家）；
5. 都没有就留空。

单张照片直接问模型，自称“很有把握”也常常错；两组各问一次、只采纳相符的部分，错得少得多。
"""
import bisect
import json
import logging
import math
import random
import re
from collections.abc import Iterable
from datetime import datetime

from . import places, settings, userdata, vocab
from .store import MAX_ATTEMPTS, now, retryable
from .vision import ModelUnavailable, chat, image_part, stopped

log = logging.getLogger(__name__)

SOURCES = ("gps", "nearby", "model", "manual")
PROMPT_VER = "p1"
NEARBY_SECONDS = 2 * 3600
MIN_SHOTS = 4        # 少于 4 张分不出两组
GROUP_IMAGES = 6     # 每组最多给模型看几张
AGREE_KM = 50

LEVELS = ("country", "province", "city")
RESULT = (*LEVELS, "lat", "lon")
VALUES = ("source", "lat", "lon", *LEVELS, "name_inferred", "ref", "gap_s")

RULES = """你在做照片地理定位。规则：
1. 先从上到下找线索，再下结论：文字（店招、路牌、单位名、电话区号、落款）> 车牌、公交、出租车 > 可唯一识别的地标 > 基础设施 > 建筑形式 > 植被与地形。四角和边缘的小字也要看。
2. 如实标注线索状态：真正看清的文字是 read，直接看到的特征是 observed，推测是 inferred。看不清就不要编文字、注册号或地标名。
3. 名气和人口不是证据。先列出所有说得通的候选，不要默认选最有名的那个；相似的山、湖、古建筑、街道在很多地方都有。
4. 车辆、飞机、商品、证件、票据、书本和屏幕上的文字只说明它属于谁或内容是什么，不说明照片在哪里拍。
5. 把握分级：high 必须有看清的地名、单位名、车牌归属或可唯一识别的地标；medium 是多条独立弱线索一致；只有一条弱线索或凭感觉是 low。
6. 每一级分别评级；定不到市就只给省，定不到省就只给国家，不要编造精度。"""
TASK = """这些照片是同一个人在同一天前后拍的，地点相同或相距不远。请把所有照片的线索合在一起，判断这一天主要在哪里；个别照片（车内、室内、食物）没有线索时，以线索强的照片为准。
只输出一个 JSON：
{"clues":[{"text":"看到的线索原文或特征","kind":"文字|车牌|地标|建筑|地形|植被|其他","status":"read|observed|inferred","points_to":"指向哪里"}],
"candidates":["可能地点1","可能地点2"],
"country":"国家","province":"省/州","city":"市","county":"区县","place":"具体地点或景点","lat":纬度小数,"lon":经度小数,
"confidence":{"country":"high|medium|low","province":"high|medium|low","city":"high|medium|low","place":"high|medium|low"}}
国家、省、市、区县一律写中文通用名，每格只写一个，不加括号和外文。判断不出的层级填 null。lat/lon 填你认为最可能地点的坐标，连省都判断不出时填 null。clues 最多 8 条。"""


def valid(lat, lon) -> bool:
    return lat is not None and lon is not None and abs(lat) + abs(lon) > 0.02


def distance_km(a: tuple, b: tuple) -> float:
    p = math.pi / 180
    h = (math.sin((b[0] - a[0]) * p / 2) ** 2
         + math.cos(a[0] * p) * math.cos(b[0] * p) * math.sin((b[1] - a[1]) * p / 2) ** 2)
    return 12742 * math.asin(math.sqrt(min(1.0, h)))


# ---------- 把已知结果落到每张照片 ----------

# 证件、截图类照片不送模型判断地点，也不写推测或借来的地点；自带 GPS 的不受影响
PRIVATE = "(COALESCE(v.sensitive_text,0)=1 OR COALESCE(v.scene,'') LIKE '%|文档截图|%')"


def _seconds(at: str) -> float:
    return (datetime.fromisoformat(at[:19]) - datetime(1970, 1, 1)).total_seconds()


def _named(coords: tuple, names, day) -> tuple:
    """坐标对应的 (国家, 省, 市, 地名是否推测)。本地边界查不到时用模型对当天的判断：离得近才写到市，否则只写国家。"""
    found = names.lookup(*coords)
    if any(found) or day is None:
        return (*found, 0)
    if valid(day["lat"], day["lon"]) and distance_km(coords, (day["lat"], day["lon"])) < AGREE_KM:
        return (*(day[k] for k in LEVELS), 1)
    return day["country"], None, None, 1


def refresh(store, only: int | Iterable[int] | None = None) -> dict:
    """重新计算照片的地点，只写有变化的。不调用模型。only 给出单张或一组编号时只算这些。"""
    only_ids: list[int] | None = None
    if only is not None:
        only_ids = [only] if isinstance(only, int) and not isinstance(only, bool) else list(dict.fromkeys(only))
        if not only_ids:
            return {"changed": 0, "ids": []}
    with store.derive_lock:
        conn = store.conn
        names = places.load(store.cfg.places_file)
        hidden = {r[0] for r in conn.execute("SELECT id FROM u.folders WHERE removed_at IS NULL AND family_hidden=1")}
        if only_ids is None:
            manual = {i: json.loads(v) for i, v in userdata.corrections(conn, "place").items()}
            shots = conn.execute(
                f"""SELECT p.id, p.folder_id, p.taken_at, p.taken_src, m.utc_at, m.gps_lat, m.gps_lon, v.content_id IS NOT NULL AS seen, {PRIVATE} AS private
                    FROM photos p LEFT JOIN meta m ON m.photo_id=p.id LEFT JOIN vision v ON v.content_id=p.content_id""").fetchall()
        else:
            manual = {}
            shots = []
            for i in range(0, len(only_ids), 900):
                chunk = only_ids[i:i + 900]
                marks = ",".join("?" * len(chunk))
                for pid, raw in conn.execute(
                    f"""SELECT l.photo_id, k.place FROM u.marks k JOIN u.links l ON l.mark_id=k.id
                        WHERE k.place IS NOT NULL AND l.photo_id IN ({marks}) ORDER BY k.id DESC""", chunk):
                    manual[pid] = json.loads(raw)
                shots.extend(conn.execute(
                    f"""SELECT p.id, p.folder_id, p.taken_at, p.taken_src, m.utc_at, m.gps_lat, m.gps_lon, v.content_id IS NOT NULL AS seen, {PRIVATE} AS private
                        FROM photos p LEFT JOIN meta m ON m.photo_id=p.id LEFT JOIN vision v ON v.content_id=p.content_id
                        WHERE p.id IN ({marks})""", chunk).fetchall())
        days = {r["day"]: r for r in conn.execute("SELECT * FROM geo_days WHERE status='agreed'")}
        if days:
            cand = days.keys() if only_ids is None else ({r["taken_at"][:10] for r in shots if r["folder_id"] not in hidden} & days.keys())
            f_sql = f" AND folder_id NOT IN ({','.join('?' * len(hidden))})" if hidden else ""
            f_args = tuple(hidden)
            visible_days = {
                d: days[d] for d in cand
                if conn.execute(
                    f"SELECT 1 FROM photos WHERE taken_at >= ? AND taken_at < ? AND substr(taken_at,1,10)=? "
                    f"AND taken_src NOT IN ('manual','folder','file'){f_sql} LIMIT 1",
                    (d, f"{d}\uffff", d, *f_args),
                ).fetchone()
            }
        else:
            visible_days = days
        # 只有既无手动地点又无自带 GPS、且有世界时的非隐私照片，才需要查询附近 GPS 锚点
        need_near = [r for r in shots if r["id"] not in manual and r["gps_lat"] is None and r["utc_at"] and not r["private"]]
        if not need_near:
            anchors = vis_anchors = []
            times = vis_times = []
        else:
            near_by, args = "", ()
            if only_ids is not None:
                lo = min(r["utc_at"] for r in need_near)
                hi = max(r["utc_at"] for r in need_near)
                near_by = "AND m.utc_at BETWEEN strftime('%Y-%m-%dT%H:%M:%S', ?, '-3 hours') AND strftime('%Y-%m-%dT%H:%M:%S', ?, '+3 hours')"
                args = (lo, hi)
            if hidden:
                anchors = sorted(
                    (_seconds(r["utc_at"]), r["photo_id"], r["gps_lat"], r["gps_lon"], r["folder_id"] in hidden)
                    for r in conn.execute(
                        f"""SELECT m.photo_id, m.utc_at, m.gps_lat, m.gps_lon, p.folder_id
                            FROM meta m JOIN photos p ON p.id=m.photo_id
                            WHERE m.utc_at IS NOT NULL AND m.gps_lat IS NOT NULL {near_by}""", args)
                )
                vis_anchors = [a for a in anchors if not a[4]]
                times, vis_times = [a[0] for a in anchors], [a[0] for a in vis_anchors]
            else:
                anchors = sorted(
                    (_seconds(r["utc_at"]), r["photo_id"], r["gps_lat"], r["gps_lon"])
                    for r in conn.execute(
                        f"SELECT m.photo_id, m.utc_at, m.gps_lat, m.gps_lon FROM meta m WHERE m.utc_at IS NOT NULL AND m.gps_lat IS NOT NULL {near_by}", args)
                )
                vis_anchors = anchors
                times = vis_times = [a[0] for a in anchors]

        wanted = {}
        for r in shots:
            is_hidden = r["folder_id"] in hidden
            day_map = days if is_hidden else visible_days
            day = day_map.get(r["taken_at"][:10]) if r["taken_src"] not in ("folder", "file") else None
            if r["id"] in manual:
                wanted[r["id"]] = manual_values(manual[r["id"]], names)
                continue
            if r["gps_lat"] is not None:
                here = r["gps_lat"], r["gps_lon"]
                wanted[r["id"]] = ("gps", *here, *_named(here, names, day), None, None)
                continue
            if not r["utc_at"] or r["private"]:
                continue
            t = _seconds(r["utc_at"])
            anc, tms = (anchors, times) if is_hidden else (vis_anchors, vis_times)
            i = bisect.bisect(tms, t)
            near = min(anc[max(0, i - 1):i + 1], key=lambda a: abs(a[0] - t), default=None)
            if near and abs(near[0] - t) <= NEARBY_SECONDS:
                wanted[r["id"]] = ("nearby", near[2], near[3], *_named(near[2:4], names, day), str(near[1]), int(abs(near[0] - t)))
            # 没看过的还不知道是不是证件或截图，先不写推测的地点
            elif r["seen"] and day:
                wanted[r["id"]] = ("model", *(day[k] for k in ("lat", "lon", *LEVELS)), 1, day["day"], None)

        if only_ids is None:
            current = {r[0]: tuple(r[1:]) for r in conn.execute(f"SELECT photo_id, {', '.join(VALUES)} FROM places")}
        else:
            current = {}
            for i in range(0, len(only_ids), 900):
                chunk = only_ids[i:i + 900]
                marks = ",".join("?" * len(chunk))
                for r in conn.execute(f"SELECT photo_id, {', '.join(VALUES)} FROM places WHERE photo_id IN ({marks})", chunk):
                    current[r[0]] = tuple(r[1:])
        changed = [(i, *v) for i, v in wanted.items() if current.get(i) != v]
        gone = [(i,) for i in current if i not in wanted]
        if changed or gone:
            with store.tx() as c:
                c.executemany(f"INSERT OR REPLACE INTO places(photo_id, {', '.join(VALUES)}) VALUES({','.join('?' * (len(VALUES) + 1))})", changed)
                c.executemany("DELETE FROM places WHERE photo_id=?", gone)
        ids = [i for i, *_ in changed] + [i for (i,) in gone]
        return {"changed": len(ids), "ids": ids}


def manual_values(place: dict, names) -> tuple:
    """用户填的地点。只给了坐标时从本地边界补地名；只给了地名时用大致中心点并标为 approx，地图上按推测位置画。"""
    named = places.tidy(*(place.get(k) for k in LEVELS))
    lat, lon, ref = place.get("lat"), place.get("lon"), None
    if not any(named) and lat is not None:
        named = names.lookup(lat, lon)
    elif lat is None and any(named):
        if spot := names.center(*named):
            lat, lon, ref = *spot, "approx"
    return ("manual", lat, lon, *named, 0, ref, None)


# ---------- 用模型判断一天 ----------

DATED = "p.taken_src NOT IN ('folder','file')"


def pending_days(conn) -> list[tuple[str, list]]:
    """需要模型判断的日期和当天可用的照片，新的日期在前。

    有 GPS 但查不到地名的也送去判断，用来补地名。
    当天还有照片没看过时先等着：看过之后才知道哪些是证件或截图，不能送去判断。
    """
    waiting = {r[0] for r in conn.execute(
        f"""SELECT DISTINCT substr(p.taken_at,1,10) FROM photos p JOIN contents c ON c.id=p.content_id
            LEFT JOIN vision v ON v.content_id=c.id
            WHERE {DATED} AND c.preview_edge IS NOT NULL AND v.content_id IS NULL AND {retryable('vision')}""", {"since": "9"})}
    days: dict[str, list] = {}
    for r in conn.execute(
            f"""SELECT p.id, p.taken_at, c.fingerprint, v.description, v.scene, v.keywords
                FROM photos p JOIN contents c ON c.id=p.content_id JOIN vision v ON v.content_id=c.id
                LEFT JOIN places g ON g.photo_id=p.id AND g.source<>'model' AND g.country IS NOT NULL AND g.name_inferred=0
                WHERE {DATED} AND c.preview_edge IS NOT NULL AND g.photo_id IS NULL AND NOT {PRIVATE}
                ORDER BY p.taken_at, p.id"""):
        days.setdefault(r["taken_at"][:10], []).append(r)
    judged = {r["day"]: r for r in conn.execute("SELECT day, status, shots, attempts, prompt_ver, city FROM geo_days")}

    def needed(day, shots):
        if day in waiting or len(shots) < MIN_SHOTS:
            return False
        j = judged.get(day)
        if j is None or j["prompt_ver"] != PROMPT_VER:
            return True
        if j["status"] == "error":
            return j["attempts"] < MAX_ATTEMPTS
        # 没定到市的日子，等照片至少翻倍（补导入了另一张卡）再试
        return not j["city"] and len(shots) >= 2 * j["shots"]

    return [(d, days[d]) for d in sorted(days, reverse=True) if needed(d, days[d])]


CLUE_WORDS = ("建筑", "古", "寺", "塔", "街景", "地标", "牌")
VIEW_WORDS = ("山景", "风光", "航拍", "海边")
POOR_WORDS = ("美食", "静物", "室内", "微距")


def _clue_score(shot, rng) -> float:
    tags = (shot["scene"] or "") + (shot["keywords"] or "")
    has = lambda words: any(w in tags for w in words)
    # 描述里带引号的多半是认出了文字，最有助于判断地点
    return 3 * ("“" in (shot["description"] or "")) + 2 * has(CLUE_WORDS) + has(VIEW_WORDS) - 2 * has(POOR_WORDS) + rng.random()


def pick(shots: list, rng) -> list:
    """按时间均分成几段，每段挑一张最可能有地点线索的。"""
    n = min(GROUP_IMAGES, len(shots))
    return [max(shots[i * len(shots) // n:(i + 1) * len(shots) // n], key=lambda s: _clue_score(s, rng)) for i in range(n)]


def ask(ctx, s, shots: list) -> dict:
    content = []
    for i, shot in enumerate(shots, 1):
        found = ctx.store.read_preview(shot["fingerprint"], "preview")
        if found is None:
            raise OSError("找不到这张照片的预览图")
        content += [{"type": "text", "text": f"照片{i}，拍摄时间 {shot['taken_at'].replace('T', ' ')[:16]}"},
                    image_part(found[1])]
    content.append({"type": "text", "text": TASK})
    messages = [{"role": "system", "content": RULES}, {"role": "user", "content": content}]
    try:
        return vocab.extract_json(chat(s, messages, 0.2, 1500))
    except vocab.ParseError:
        return vocab.extract_json(chat(s, messages, 0.2, 1500))


def _coords(answer: dict) -> tuple | None:
    try:
        c = float(answer["lat"]), float(answer["lon"])
    except (KeyError, TypeError, ValueError):
        return None
    return c if valid(*c) and abs(c[0]) <= 90 and abs(c[1]) <= 180 else None


def _confidence(answer: dict, level: str) -> str:
    c = answer.get("confidence")
    return str(c.get(level) or "low") if isinstance(c, dict) else "low"


def _spellings(name) -> list[str]:
    """去掉括号里的注释；“巴黎 / 里昂”这样写了多个的拆开。"""
    name = re.sub(r"[（(][^（）()]*[）)]", "", str(name or ""))
    return [x for x in (re.sub(r"\s+", " ", part).strip() for part in re.split(r"[/／、]", name)) if len(x) >= 2]


def _same_name(a, b) -> str | None:
    """两个地名是否同一处（“湖北”和“湖北省”算同一处），是则返回较全的写法。"""
    for x in _spellings(a):
        for y in _spellings(b):
            short, full = sorted((x, y), key=len)
            if full.startswith(short):
                return full
    return None


def combine(a: dict, b: dict) -> dict | None:
    """两组各自的判断相符才返回地点，写到两组都认同的那一级；否则返回 None。

    写到省、市要求至少一组对市的判断不是低把握；坐标明显相近时，省名写法不同（国外常见）不影响写市。
    """
    names = {level: _same_name(a.get(level), b.get(level)) for level in LEVELS}
    if not names["country"]:
        return None
    ca, cb = _coords(a), _coords(b)
    close = bool(ca and cb) and distance_km(ca, cb) < AGREE_KM
    sure = "low" != _confidence(a, "city") or "low" != _confidence(b, "city")
    if sure and names["city"] and (names["province"] or close):
        # 市中心附近的大致坐标，只用来在地图上标个位置
        return dict(names, lat=(ca or cb or (None, None))[0], lon=(ca or cb or (None, None))[1])
    if sure and names["province"]:
        return dict(names, city=None)
    if _confidence(a, "country") == _confidence(b, "country") == "high":
        return dict(names, province=None, city=None)
    return None


def run(ctx, limit: int) -> int:
    """让模型判断几天的地点，返回处理的天数。模型连不上时抛 ModelUnavailable。"""
    conn, s = ctx.store.conn, settings.load(ctx.store.conn)
    if not (s.vision_ready and s.guess_places):
        return 0
    queue = pending_days(conn)[:limit]
    for n, (day, shots) in enumerate(queue):
        rng = random.Random(day)  # 固定种子，同样的照片每次挑出同样的几张
        answers, place, error = [], None, None
        try:
            for i in (0, 1):
                if stopped(ctx, s):
                    return n
                answers.append(ask(ctx, s, pick(shots[i::2], rng)))
            place = combine(*answers)
        except ModelUnavailable:
            raise
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"[:2000]
        status = "error" if error else "agreed" if place else "unsure"
        with ctx.store.tx() as c:
            c.execute(
                """INSERT INTO geo_days(day, status, shots, attempts, model, prompt_ver, created_at, country, province, city, lat, lon, raw)
                   VALUES(?,?,?,1,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(day) DO UPDATE SET status=excluded.status, shots=excluded.shots, attempts=attempts+1, model=excluded.model,
                   prompt_ver=excluded.prompt_ver, created_at=excluded.created_at, country=excluded.country,
                   province=excluded.province, city=excluded.city, lat=excluded.lat, lon=excluded.lon, raw=excluded.raw""",
                (day, status, len(shots), s.vision_model, PROMPT_VER, now(), *((place or {}).get(k) for k in RESULT),
                 error or json.dumps(answers, ensure_ascii=False)))
    return len(queue)
