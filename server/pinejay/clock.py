"""推算每张照片的世界时，并在有依据时校正拍摄时间。

照片文件不改；相机自己记录的时间一直留在 meta.camera_at，每次都从它重新算，所以改了规则或新增了手机照片会自动更新。

- 世界时：先看校正规则，再看照片自带的时区或 GPS 时间，再参照 12 小时内的手机照片，都没有就按家里的时区。
- 当地时间：手机的钟点就是当地时间。相机默认也当作准的；用户在设置里说明“相机一直是家里的时间”（camera_clock=home）时，
  才按手机照片的时区换成当地时间。

校正规则（user.db 的 clock_rules）用于相机没电后回到出厂日期之类的情况，靠前的优先：
{"model": 机型, "dir": 目录前缀, "numbers": [[起, 止]] 文件编号, "from"/"to": 相机时间范围, "offset_s": 世界时减相机时间的秒数, "note": 依据}
model 和 offset_s 必填。
"""
import bisect
import json
import logging
import re
from collections import Counter
from datetime import datetime, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

from . import settings, userdata
from .errors import ApiError

log = logging.getLogger(__name__)

ZONE_WITHIN = 12 * 3600
ZONE_VOTES = 3
PHONES = re.compile(r"apple|htc|meizu|realme|google|samsung|xiaomi|huawei|honor|oneplus|oppo|vivo|nokia|motorola", re.IGNORECASE)
NUMBER = re.compile(r"(\d{4,5})(?!.*\d{4})")
EPOCH = datetime(1970, 1, 1)


def _sec(text: str) -> int:
    return int((datetime.fromisoformat(text[:19]) - EPOCH).total_seconds())


def _iso(seconds: int) -> str:
    return (EPOCH + timedelta(seconds=seconds)).isoformat()


def home_zone(name: str):
    """返回 f(当地时间秒数) -> 时区偏移秒数。name 为空时用这台机器的时区。"""
    zone = ZoneInfo(name) if name else None

    @lru_cache(maxsize=100_000)
    def by_hour(hour: int) -> int:
        local = EPOCH + timedelta(hours=hour)
        try:
            aware = local.replace(tzinfo=zone) if zone else local.astimezone()
            return int(aware.utcoffset().total_seconds())
        except (OverflowError, OSError, ValueError):
            return 0

    return lambda local: by_hour(local // 3600)


def load_rules(conn) -> list[dict]:
    row = conn.execute("SELECT value FROM u.kv WHERE key='clock_rules'").fetchone()
    return json.loads(row[0]) if row else []


def save_rules(store, rules) -> list[dict]:
    allowed = {"model": str, "dir": str, "numbers": list, "from": str, "to": str, "offset_s": int, "note": str}
    bad = lambda why: ApiError("invalid_request", f"时钟规则不对：{why}")
    if not isinstance(rules, list) or len(rules) > 1000:
        raise bad("应为列表")
    for r in rules:
        if not isinstance(r, dict) or not {"model", "offset_s"} <= set(r) or not set(r) <= set(allowed):
            raise bad("每条要有 model 和 offset_s，且不能有别的字段")
        if wrong := [k for k, v in r.items() if not isinstance(v, allowed[k]) or isinstance(v, bool)]:
            raise bad(f"{wrong[0]} 的类型不对")
        if not all(isinstance(n, list) and len(n) == 2 and all(isinstance(x, int) for x in n) for n in r.get("numbers", [])):
            raise bad("numbers 应为 [[起, 止]]")
    with store.tx() as c:
        c.execute("INSERT OR REPLACE INTO u.kv(key, value) VALUES('clock_rules', ?)", (json.dumps(rules, ensure_ascii=False),))
    return rules


def _matches(rule: dict, shot) -> bool:
    if rule["model"] != shot["model"] or not f"{shot['dir']}/".startswith(f"{rule['dir'].rstrip('/')}/" if rule.get("dir") else ""):
        return False
    if not rule.get("from", "") <= shot["camera_at"] <= rule.get("to", "9"):
        return False
    if "numbers" not in rule:
        return True
    m = NUMBER.search(shot["stem"])
    return bool(m) and any(a <= int(m.group(1)) <= b for a, b in rule["numbers"])


def own_zone(camera: int, offset: str | None, gps: str | None, lon: float | None) -> int | None:
    """照片自己能说明的时区（秒）：写明的时区，或钟点与 GPS 时间之差（要和经度大致相符）。"""
    if m := re.fullmatch(r"([+-])(\d\d):(\d\d)", offset or ""):
        return (int(m[2]) * 3600 + int(m[3]) * 60) * (-1 if m[1] == "-" else 1)
    if m := re.match(r"(\d{4}):(\d\d):(\d\d) (\d\d:\d\d:\d\d)", gps or ""):
        if lon is None:
            return None
        try:
            diff = camera - _sec(f"{m[1]}-{m[2]}-{m[3]}T{m[4]}")
        except ValueError:
            return None
        zone = round(diff / 1800) * 1800
        # 差值不是整半小时，说明 GPS 时间是旧的；与经度不符，多半是有的手机把当地时间当世界时写了
        if abs(diff - zone) <= 120 and abs(zone / 3600 - lon / 15) <= 3.2:
            return zone
    return None


def _nearest_zone(times: list, zones: list, utc: int) -> int | None:
    """最近几张手机照片里多数的时区，票数相同取最近的；个别照片的 GPS 时间会过期，不能只看一张。"""
    i = bisect.bisect(times, utc)
    near = sorted((abs(times[k] - utc), k) for k in range(max(0, i - ZONE_VOTES), min(len(times), i + ZONE_VOTES)))
    votes = Counter(zones[k] for gap, k in near[:ZONE_VOTES] if gap <= ZONE_WITHIN)
    return votes.most_common(1)[0][0] if votes else None


def run(store) -> dict:
    with store.derive_lock:
        return _run(store)


def _rows(conn) -> list:
    return conn.execute(
        """SELECT m.photo_id, p.dir, p.stem, p.taken_at, p.taken_src, m.reader, m.model, COALESCE(m.make,'')||' '||COALESCE(m.model,'') AS device,
                  m.camera_at, m.auto_at, m.auto_src, m.utc_at, m.gps_lon, m.utc_offset, m.gps_time
           FROM meta m JOIN photos p ON p.id=m.photo_id""").fetchall()


def _with_zones(rows) -> tuple[list, list, list]:
    """每张照片的相机时间和自带时区，以及手机照片的（世界时、时区）供别的照片参照。"""
    shots, known = [], []
    for r in rows:
        if r["camera_at"] is None:
            shots.append((r, None, None, False))
            continue
        camera = _sec(r["camera_at"])
        zone, phone = own_zone(camera, r["utc_offset"], r["gps_time"], r["gps_lon"]), bool(PHONES.search(r["device"]))
        if phone and zone is not None:
            known.append((camera - zone, zone))
        shots.append((r, camera, zone, phone))
    known.sort()
    return shots, [k[0] for k in known], [k[1] for k in known]


def _run(store) -> dict:
    conn = store.conn
    options = settings.load(conn)
    home, follow_phones = home_zone(options.home_timezone), options.camera_clock == "home"
    rules, manual = load_rules(conn), userdata.corrections(conn, "taken_at")
    rows = _rows(conn)
    shots, times, zones = _with_zones(rows)

    auto_changes, taken_changes, days = [], [], set()
    for r, camera, zone, phone in shots:
        at, src, utc = r["auto_at"], r["auto_src"], None
        if camera is not None:
            # 写明了时区的已经是准的，不能再套规则
            rule = None if phone or r["utc_offset"] else next((x for x in rules if _matches(x, r)), None)
            nearby = lambda t: _nearest_zone(times, zones, t)
            if rule:
                utc = camera + rule["offset_s"]
            elif zone is not None:
                utc = camera - zone
            elif follow_phones and not phone:
                utc = camera - home(camera)
            else:
                guess = nearby(camera - home(camera))
                utc = camera - (home(camera) if guess is None else guess)
            if rule or (follow_phones and not phone):
                there = nearby(utc)
                local = utc + (home(camera) if there is None else there)
            else:
                local = camera
            at, src = _iso(local), "clock" if rule else "zone" if (local != camera or r["reader"] == "video_zone") else "camera"
        utc_at = None if utc is None else _iso(utc)
        if (at, src, utc_at) != (r["auto_at"], r["auto_src"], r["utc_at"]):
            auto_changes.append((at, src, utc_at, r["photo_id"]))
        shown = (manual[r["photo_id"]], "manual") if r["photo_id"] in manual else (at, src)
        if shown != (r["taken_at"], r["taken_src"]):
            taken_changes.append((*shown, r["photo_id"]))
            if shown[0][:10] != r["taken_at"][:10]:
                days |= {(shown[0][:10],), (r["taken_at"][:10],)}
    if auto_changes or taken_changes:
        with store.tx() as c:
            c.executemany("UPDATE meta SET auto_at=?, auto_src=?, utc_at=? WHERE photo_id=?", auto_changes)
            c.executemany("UPDATE photos SET taken_at=?, taken_src=? WHERE id=?", taken_changes)
            # 当天的照片变了，按旧日期判断出来的地点作废，由 geo 重新判断
            c.executemany("DELETE FROM geo_days WHERE day=?", sorted(days))
    return {"changed": len(taken_changes)}


# ---------- 从一张照片改起 ----------

def _correctable(r) -> bool:
    return bool(r["camera_at"] and r["model"]) and not r["utc_offset"] and not PHONES.search(r["device"])


def _scope_rules(rows, shot) -> dict[str, dict]:
    """同一台相机里还有哪些照片可以一起改：当天的、同一文件夹的、全部。"""
    day = shot["camera_at"][:10]
    here = [r["camera_at"] for r in rows if r["dir"] == shot["dir"] and r["model"] == shot["model"] and r["camera_at"]]
    folder = {"model": shot["model"], "from": min(here), "to": max(here)}
    if shot["dir"]:
        folder["dir"] = shot["dir"]
    return {"day": {"model": shot["model"], "from": f"{day}T00:00:00", "to": f"{day}T23:59:59"}, "folder": folder,
            "camera": {"model": shot["model"]}}


def _find(rows, photo_id: int):
    shot = next((r for r in rows if r["photo_id"] == photo_id), None)
    return shot if shot is not None and _correctable(shot) else None


def scopes(conn, photo_id: int) -> list[dict]:
    """改这张照片的时间时，还能一起改哪些；手机和写明时区的照片本来就准，不提供。"""
    rows = _rows(conn)
    shot = _find(rows, photo_id)
    if shot is None:
        return []
    usable = [r for r in rows if _correctable(r)]
    out, last = [], 1
    for name, rule in _scope_rules(rows, shot).items():
        n = sum(_matches(rule, r) for r in usable)
        if n > last:
            out.append({"scope": name, "photos": n})
            last = n
    return out


def fix_from(store, photo_id: int, taken_at: str, scope: str) -> dict:
    """用户说出这张照片的真实当地时间，据此给同一台相机的一批照片加一条校正规则。"""
    with store.derive_lock:
        rows = _rows(store.conn)
        shot = _find(rows, photo_id)
        if shot is None:
            raise ApiError("conflict", "这张照片的时间不能用来校正别的照片", 409)
        span = _scope_rules(rows, shot).get(scope)
        if span is None:
            raise ApiError("invalid_request", "scope 应为 day、folder 或 camera", details={"field": "scope"})
        _, times, zones = _with_zones(rows)
        camera, local = _sec(shot["camera_at"]), _sec(taken_at)
        # 与 _run 相反的换算：那时附近有手机照片就用手机的时区，没有就按家里的时区
        home = home_zone(settings.load(store.conn).home_timezone)(camera)
        there = _nearest_zone(times, zones, local - home)
        zone = there if there is not None and _nearest_zone(times, zones, local - there) == there else home
        rule = {**span, "offset_s": local - zone - camera, "note": f"按 {shot['stem']} 校正"}
        same = lambda r: {k: v for k, v in r.items() if k not in ("offset_s", "note")} == span
        with store.tx():
            save_rules(store, [rule, *(r for r in load_rules(store.conn) if not same(r))])
            userdata.set_field(store, photo_id, "taken_at", None)
        _run(store)
    return rule
