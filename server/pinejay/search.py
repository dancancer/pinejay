"""照片的筛选、排序和翻页，网页接口和 MCP 共用。"""
import base64
import io
import json
import math
import mimetypes
import os
import re
import stat
import unicodedata
from collections.abc import Iterable
from pathlib import Path, PureWindowsPath
from typing import NamedTuple

from PIL import Image, ImageDraw, ImageFont

from . import copies, edits, geo, people, places, scan, settings, similar, small, tuck, video, vocab
from .access import OWNER, Access
from .errors import ApiError
from .store import split_tags

FROM = """photos p LEFT JOIN meta m ON m.photo_id=p.id LEFT JOIN contents c ON c.id=p.content_id
  LEFT JOIN vision v ON v.content_id=p.content_id LEFT JOIN places g ON g.photo_id=p.id LEFT JOIN texts x ON x.photo_id=p.id"""
CAMERA = "TRIM(COALESCE(m.make,'') || ' ' || COALESCE(m.model,''))"
PLACE = "COALESCE(g.country,'') || ' ' || COALESCE(g.province,'') || ' ' || COALESCE(g.city,'')"
DESCRIPTION = "COALESCE(p.description, v.description)"
STARRED = "EXISTS (SELECT 1 FROM u.links l JOIN u.marks k ON k.id=l.mark_id WHERE l.photo_id=p.id AND k.starred_at IS NOT NULL)"
# 手动修过：筛选、详情、搜索共用 edits.EDITED_PHOTO_IDS_SQL，只认指纹相同
EDITED = f"p.id IN ({edits.EDITED_PHOTO_IDS_SQL})"
EDITED_ONE = f"EXISTS ({edits.EDITED_PHOTO_IDS_SQL} AND f.photo_id=p.id)"
# 自动修图的结果挂在 RAW 的内容上；开关关掉或用户选了“用原片”时都显示原来的预览
# 图按新做法重出过的，网址跟着变，浏览器才不会一直用旧图
ENGINE = "a.engine || CASE WHEN a.large_edge IS NULL THEN '' ELSE '-2' END AS engine"
ADJUSTED = " LEFT JOIN files rf ON rf.id=p.meta_file_id LEFT JOIN contents rc ON rc.id=rf.content_id LEFT JOIN adjustments a ON a.content_id=rc.id AND a.changed=1 AND a.width IS NOT NULL"
KEEP_ORIGINAL = "EXISTS (SELECT 1 FROM u.links l JOIN u.marks k ON k.id=l.mark_id WHERE l.photo_id=p.id AND k.keep_original=1)"
AUTO_ADJUST = "COALESCE((SELECT json_extract(value, '$.auto_adjust') FROM u.kv WHERE key='settings'), 0)"
SHOW_ADJUSTED = f"(a.content_id IS NOT NULL AND {AUTO_ADJUST} AND NOT {KEEP_ORIGINAL})"
AVAILABLE = "NOT EXISTS (SELECT 1 FROM folder_state fs WHERE fs.folder_id=p.folder_id AND fs.status='offline')"
NAMES = """COALESCE((SELECT GROUP_CONCAT(k.name, ' ') FROM faces fa JOIN u.people k ON k.id=fa.person_id
  WHERE fa.content_id=p.content_id AND k.name IS NOT NULL AND k.hidden=0), '')"""
# 手写描述和模型原来的描述都参与搜索
SEARCHABLE = (f"(COALESCE(p.description,'') || ' ' || COALESCE(v.search_text, v.description, '') || ' ' || p.dir || ' ' || p.stem || ' ' || "
            f"{CAMERA} || ' ' || COALESCE(m.lens,'') || ' ' || {PLACE} || ' ' || {NAMES})")

# 排序键都以照片编号收尾，同一秒的连拍也有固定次序，翻页不会重复或漏掉
SORTS = {
    "newest": (("p.taken_at", "p.id"), "DESC"),
    "oldest": (("p.taken_at", "p.id"), "ASC"),
    "added": (("p.added_at", "p.id"), "DESC"),
    "best": (("COALESCE(v.aesthetic,0)", "p.taken_at", "p.id"), "DESC"),
    "name": (("p.dir", "p.stem", "p.id"), "ASC"),
    "album": (("a.position", "p.id"), "ASC"),
}

TEXT = ("q", "exclude", "camera", "lens", "dir", "date_from", "date_to", "month", "added_since", "place", "bbox", "media", "tucked")
LISTS = ("scene", "lighting", "traits", "color_mood", "people", "time_of_day", "weather", "formats", "place_source")
INTS = ("person_id", "album_id", "folder_id", "iso_min", "iso_max", "min_aesthetic", "year")
FLOATS = ("focal_min", "focal_max", "aperture_max", "shutter_min", "shutter_max")
BOOLS = ("include_copies", "include_subfolders", "starred", "edited", "has_raw", "has_place", "hide_defects", "available")
FILTERS = {*TEXT, *LISTS, *INTS, *FLOATS, *BOOLS}
MAX_LIMIT = 500


def bad(name: str, why: str) -> ApiError:
    return ApiError("invalid_parameter", f"{name}：{why}", details={"parameter": name})


def norm_dir(raw: str, name: str = "dir") -> str:
    """统一用 / 分隔相对子目录，兼容 Windows 反斜杠；不允许 .. 跳出目录。"""
    if "\x00" in raw:
        raise bad(name, "路径不对")
    parts = [p for p in raw.replace("\\", "/").split("/") if p and p != "."]
    if any(p == ".." for p in parts):
        raise bad(name, "不能包含 ..")
    return "/".join(parts)


def parse_filters(query) -> dict:
    """把网址参数转成筛选条件；不认识的参数直接报错，免得写错了名字还以为筛选生效。"""
    out = {}
    for key in dict.fromkeys(query.keys()):
        if key not in FILTERS:
            raise bad(key, "没有这个参数")
        if key == "dir":
            # 子目录名本身可能带首尾空格，不能先 strip 掉，须与 GET /folders/{id}/children 返回的 dir 一致
            raw_dirs = query.getlist(key)
            if raw_dirs:
                out[key] = norm_dir(raw_dirs[-1])
            continue
        values = [v.strip() for v in query.getlist(key) if v.strip()]
        if not values:
            continue
        if key in LISTS:
            out[key] = values
            continue
        if key == "person_id":
            try:
                nums = list(dict.fromkeys(int(v) for v in values))
            except ValueError:
                raise bad(key, "值不对") from None
            if any(abs(n) >= 2 ** 63 for n in nums):
                raise bad(key, "值超出范围")
            out[key] = nums[0] if len(nums) == 1 else nums
            continue
        raw = values[-1]
        try:
            if key in BOOLS:
                out[key] = {"true": True, "false": False, "1": True, "0": False}[raw]
            else:
                out[key] = int(raw) if key in INTS else float(raw) if key in FLOATS else raw
        except (KeyError, ValueError):
            raise bad(key, "值不对") from None
        if key in INTS and abs(out[key]) >= 2 ** 63 or key in FLOATS and not math.isfinite(out[key]):
            raise bad(key, "值超出范围")
    return out


def parse_bbox(text: str) -> tuple[float, float, float, float]:
    """“南,西,北,东”。西大于东表示跨越 180° 经线。"""
    try:
        south, west, north, east = (float(x) for x in str(text).split(","))
    except ValueError:
        raise bad("bbox", "应为“南,西,北,东”四个数") from None
    if not (-90 <= south <= north <= 90 and -180 <= west <= 180 and -180 <= east <= 180):
        raise bad("bbox", "范围不对")
    return south, west, north, east


def _like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _date(name: str, text: str, length: int = 10) -> str:
    try:
        return f"{geo.datetime.fromisoformat((text + '-01')[:10]):%Y-%m-%d}"[:length]
    except ValueError:
        raise bad(name, "日期不对") from None


def build_where(f: dict, access: Access = OWNER, *, tuck_enabled: bool = False) -> tuple[str, list]:
    # 指定了文件夹时照实列出那里的全部照片
    conds, args = ["1" if f.get("include_copies") or "folder_id" in f or "dir" in f else copies.SHOWN], []

    def add(sql, *values):
        conds.append(sql)
        args.extend(values)

    raw_tucked = f.get("tucked")
    if raw_tucked is not None and raw_tucked not in ("hide", "only", "all"):
        raise bad("tucked", "应为 hide、only 或 all")
    if raw_tucked is not None:
        tuck_mode = raw_tucked
    elif not tuck_enabled or f.get("include_copies") or "folder_id" in f or "dir" in f or "album_id" in f or "inside" in f or f.get("q"):
        tuck_mode = "all"
    else:
        tuck_mode = "hide"
    if tuck_mode == "hide" and tuck_enabled:
        add("p.tucked=0")
    elif tuck_mode == "only":
        add(tuck.TUCKED if tuck_enabled else "0")

    for term in f.get("q", "").casefold().split():
        add("instr(x.text, ?) > 0", term)
    for term in f.get("exclude", "").casefold().split():
        add("COALESCE(instr(x.text, ?), 0) = 0", term)
    for key in ("scene", "lighting", "traits", "color_mood", "people", "time_of_day", "weather"):
        items = f.get(key) or []
        if wrong := [i for i in items if i not in vocab.VOCAB[key]]:
            raise bad(key, f"没有“{wrong[0]}”这个取值")
        if key in ("people", "time_of_day", "weather"):  # 一张照片只有一个值，选了几个就是任一即可
            if items:
                add(f"v.{key} IN ({','.join('?' * len(items))})", *items)
        else:                                            # 一张照片有多个标签，选了几个就要都有
            for item in items:
                add(f"v.{key} LIKE ?", f"%|{item}|%")
    if f.get("hide_defects"):
        add("v.defects IS NULL")
    # 相机、镜头来自筛选列表，用整值匹配，避免选 X-T3 时带出 X-T30；模糊查找用 q
    for key, column in (("camera", CAMERA), ("lens", "m.lens")):
        if key in f:
            add(f"{column} = ?", f[key])
    if "include_subfolders" in f and "folder_id" not in f and "dir" not in f:
        raise bad("include_subfolders", "需要与 folder_id 或 dir 一起使用")
    if "dir" in f:
        d = norm_dir(f["dir"])
        if f.get("include_subfolders"):
            if d:
                # 走 (folder_id, dir, stem) 索引范围查询，避开同前缀兄弟目录（如 2024-01）
                add("p.dir >= ? AND p.dir < ? AND (p.dir = ? OR p.dir >= ?)", d, d + "0", d, d + "/")
        else:
            add("p.dir = ?", d)
    elif "folder_id" in f and f.get("include_subfolders") is False:
        add("p.dir = ''")
    if "folder_id" in f:
        add("p.folder_id = ?", f["folder_id"])
    for term in f.get("place", "").split():
        add(f"({PLACE} || ' ' || english_place(g.country, g.province, g.city)) LIKE ? ESCAPE '\\'", _like(term))
    if "bbox" in f:
        south, west, north, east = parse_bbox(f["bbox"])
        add("g.lat BETWEEN ? AND ?", south, north)
        add("g.lon BETWEEN ? AND ?" if west <= east else "(g.lon >= ? OR g.lon <= ?)", west, east)
    if sources := f.get("place_source"):
        if wrong := [s for s in sources if s not in geo.SOURCES]:
            raise bad("place_source", f"没有“{wrong[0]}”这个取值")
        add(f"g.source IN ({','.join('?' * len(sources))})", *sources)
    if "has_place" in f:
        add("g.photo_id IS NOT NULL" if f["has_place"] else "g.photo_id IS NULL")
    if formats := [x.lower().lstrip(".") for x in f.get("formats") or []]:
        add("(" + " OR ".join("(',' || p.formats || ',') LIKE ? ESCAPE '\\'" for _ in formats) + ")", *(_like(f",{x},") for x in formats))
    if "has_raw" in f:
        add("p.has_raw = ?", int(f["has_raw"]))
    if "media" in f:
        if f["media"] == "photo":
            add("p.is_video = 0")
        elif f["media"] == "video":
            add("p.is_video = 1")
        else:
            raise bad("media", "应为 photo 或 video")
    if "starred" in f:
        add(STARRED if f["starred"] else f"NOT {STARRED}")
    if "edited" in f:
        add(EDITED if f["edited"] else f"NOT {EDITED}")
    if "available" in f:
        add(AVAILABLE if f["available"] else f"NOT {AVAILABLE}")
    if "inside" in f:
        inner, values = build_where(f["inside"], access, tuck_enabled=tuck_enabled)
        add(f"({inner})", *values)
    if "album_id" in f:
        add("p.id IN (SELECT l.photo_id FROM u.album_items i JOIN u.links l ON l.mark_id=i.mark_id WHERE i.album_id=?)", f["album_id"])
    if "person_id" in f:
        raw_pids = f["person_id"]
        pids = list(dict.fromkeys(raw_pids if isinstance(raw_pids, list) else [raw_pids]))
        if not pids or any(type(pid) is not int or abs(pid) >= 2 ** 63 for pid in pids):
            raise bad("person_id", "值不对")
        if len(pids) == 1:
            add("p.content_id IN (SELECT content_id FROM faces WHERE person_id=?)", pids[0])
        else:
            inter = " INTERSECT ".join("SELECT content_id FROM faces WHERE person_id=?" for _ in pids)
            add(f"p.content_id IN ({inter})", *pids)
    for key, sql in {"iso_min": "m.iso >= ?", "iso_max": "m.iso <= ?", "aperture_max": "m.fnumber <= ?",
                     "focal_min": "COALESCE(m.focal35_mm, m.focal_mm) >= ?", "focal_max": "COALESCE(m.focal35_mm, m.focal_mm) <= ?",
                     "shutter_min": "m.exposure_s >= ?", "shutter_max": "m.exposure_s <= ?", "min_aesthetic": "v.aesthetic >= ?"}.items():
        if key in f:
            add(sql, f[key])
    if "year" in f:
        add("p.taken_at >= ? AND p.taken_at < ?", f"{f['year']:04d}", f"{f['year'] + 1:04d}")
    if "month" in f:
        month = _date("month", f["month"], 7)
        add("p.taken_at >= ? AND p.taken_at < ?", month, month + "~")
    if "added_since" in f:
        add("p.added_at >= ?", _date("added_since", f["added_since"]))
    if "date_from" in f:
        add("p.taken_at >= ?", _date("date_from", f["date_from"]))
    if "date_to" in f:
        add("p.taken_at < ?", _date("date_to", f["date_to"]) + "~")
    f_sql, f_args = access.folder_clause("p")
    if f_sql:
        add(f_sql, *f_args)
    return " AND ".join(conds), args


def _encode(value) -> str:
    return base64.urlsafe_b64encode(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()).decode().rstrip("=")


def _decode(cursor: str, sort: str, size: int) -> list:
    try:
        value = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        if value[0] == sort and len(value) == size + 1 and all(type(v) in (int, str, float) for v in value[1:]):
            return value[1:]
    except (ValueError, TypeError, KeyError, IndexError):
        pass
    raise ApiError("invalid_cursor", "翻页位置无效，请从头加载")


ITEM = f"""SELECT p.id, p.is_video, rc.fingerprint AS raw_fp, {ENGINE}, a.width AS aw, a.height AS ah, a.large_edge AS alarge, a.color AS acolor, {SHOW_ADJUSTED} AS adjusted, g.source AS place_source, g.country, g.province, g.city, g.name_inferred, p.taken_at, p.taken_src, p.added_at, p.formats, p.has_raw, c.fingerprint, c.preview_edge, c.large_edge, c.color,
  COALESCE(c.width, CASE WHEN m.orientation>=5 THEN m.height ELSE m.width END) AS w,
  COALESCE(c.height, CASE WHEN m.orientation>=5 THEN m.width ELSE m.height END) AS h,
  {STARRED} AS starred, {EDITED_ONE} AS edited, {AVAILABLE} AS available, {DESCRIPTION} AS description, p.description IS NOT NULL AS described,
  {tuck.TUCKED} AS eff_tucked,
  (SELECT COUNT(*) FROM photos b WHERE b.like_of=p.id AND b.like_kind='burst') AS burst"""

EDITED_LARGE = 1700  # 手动修好的图超过这么大，才另有 4K 那档
INFERRED_TIME = ("clock", "zone", "folder", "file")


def taken(r) -> dict:
    return {"at": r["taken_at"], "source": r["taken_src"], "inferred": r["taken_src"] in INFERRED_TIME}


def version(fingerprint: str, engine: str | None = None) -> str:
    """网址里带的版本：内容不变就能一直缓存，照片被改过、或换了修图引擎后网址跟着变。"""
    return fingerprint[:12] + (f"-{engine}" if engine else "")


def render_version(fingerprint: str, ver: int, full: int, digest: str) -> str:
    """修图成片的版本号：内容编号、编辑版本或是否全尺寸任一变化都会换新地址，防浏览器显示旧图。"""
    return version(fingerprint, f"e{ver}-{int(bool(full))}-{digest}")


def image_url(r, size: str, adjusted: bool) -> str:
    v = version(r["raw_fp"], r["engine"]) if adjusted else version(r["fingerprint"])
    return f"/api/v1/photos/{r['id']}/{size}?view={'adjusted' if adjusted else 'original'}&v={v}"


def _photo_renders(conn, photo_ids: list[int]) -> dict[int, object]:
    """先按 _file_rank 定出每张照片以哪个已编辑文件为准，只用那个文件的成片；视频没有修好的图。"""
    ids = list(dict.fromkeys(i for i in photo_ids if i is not None))
    if not ids or conn.execute("SELECT 1 FROM u.renders LIMIT 1").fetchone() is None:
        return {}
    by_photo: dict[int, list] = {}
    for i in range(0, len(ids), 900):
        chunk = ids[i:i + 900]
        for r in conn.execute(
            f"""SELECT f.photo_id, f.id, f.id AS file_id, f.kind, f.role, f.rel_path, e.fingerprint, e.version AS edit_version,
                       r.version, r.full, r.width, r.height, r.size, r.color, r.digest
                FROM photos p JOIN files f ON f.photo_id=p.id JOIN contents c ON c.id=f.content_id
                JOIN u.edits e ON e.fingerprint=c.fingerprint AND e.cleared=0
                LEFT JOIN u.renders r ON r.fingerprint=e.fingerprint
                WHERE p.id IN ({','.join('?' * len(chunk))}) AND p.is_video=0""", chunk):
            by_photo.setdefault(r["photo_id"], []).append(r)
    out: dict[int, object] = {}
    for pid, grp in by_photo.items():
        winner = min(grp, key=lambda r: _file_rank(r, True))
        if winner["digest"] is not None:
            out[pid] = winner
    return out


def _pick_playable(seg, proxies: list, seg_count: int):
    """优先选匹配这一段的小副本，其次选能直接播的原片，都没有返回 None。"""
    seg_stem = scan.split_name(seg["rel_path"])[2].casefold()
    gopro_key = None
    if m := video.GOPRO_MAIN_RE.match(seg_stem):
        gopro_key = f"gl{m.group(2)}{m.group(3)}"
    matched = None
    for pr in proxies:
        pr_stem = scan.split_name(pr["rel_path"])[2].casefold()
        if pr_stem == seg_stem or (gopro_key and pr_stem == gopro_key):
            matched = pr
            break
    if matched is None and seg_count == 1 and len(proxies) == 1:
        matched = proxies[0]
    if matched is not None and matched["playable"] == 1:
        return matched
    if seg["playable"] == 1:
        return seg
    return None


def _video_infos(conn, video_ids: list[int]) -> dict[int, dict]:
    """批量组装视频列表项所需的 {duration, width, height, fps, codec, hdr, playable, parts, original}。"""
    if not video_ids:
        return {}
    marks = ",".join("?" * len(video_ids))
    rows = conn.execute(
        f"""SELECT f.photo_id, f.id AS file_id, f.rel_path, f.kind, f.role, f.size, c.fingerprint,
                   v.duration_s, v.width, v.height, v.fps, v.codec, v.audio, v.hdr, v.log, v.bitrate, v.playable
            FROM files f LEFT JOIN videos v ON v.content_id=f.content_id LEFT JOIN contents c ON c.id=f.content_id
            WHERE f.photo_id IN ({marks}) AND f.kind IN ('video', 'proxy')
            ORDER BY f.photo_id, f.role<>'primary', f.rel_path""", video_ids,
    ).fetchall()
    by_photo: dict[int, list] = {}
    for r in rows:
        by_photo.setdefault(r["photo_id"], []).append(r)
    failed_ids = {
        r[0] for r in conn.execute(
            f"SELECT DISTINCT photo_id FROM errors WHERE photo_id IN ({marks}) AND stage IN ('identify','meta')", video_ids
        )
    }
    out: dict[int, dict] = {}
    small_dir = small.root_of(conn)
    for pid in video_ids:
        group = by_photo.get(pid, [])
        segments = [r for r in group if r["kind"] == "video"]
        proxies = [r for r in group if r["kind"] == "proxy"]
        main = segments[0] if segments else None
        codec = main["codec"] if main else None
        status = "ready" if codec else ("failed" if pid in failed_ids else "pending")
        seg_items = []
        for idx, seg in enumerate(segments):
            chosen = _pick_playable(seg, proxies, len(segments)) or (seg if small.ready(small_dir, seg["fingerprint"]) else None)
            dur = seg["duration_s"] if seg["duration_s"] is not None else (chosen["duration_s"] if chosen else None)
            seg_items.append((idx, dur, chosen, seg))
        playable = status == "ready" and bool(seg_items) and all(c is not None for _, _, c, _ in seg_items)
        parts = [{"url": f"/api/v1/photos/{pid}/video?part={idx}", "duration": dur} for idx, dur, _, _ in seg_items] if playable else []
        can_try_original = status == "ready" and bool(segments) and all(scan.split_name(s["rel_path"])[3] in ("mp4", "mov") for s in segments)
        original = {
            "size": sum(s["size"] for s in segments),
            "parts": [{"url": f"/api/v1/photos/{pid}/video?part={idx}&source=original", "duration": dur} for idx, dur, _, _ in seg_items],
        } if can_try_original else None
        durs = [d for _, d, _, _ in seg_items if d is not None]
        out[pid] = {
            "status": status,
            "duration": round(sum(durs), 3) if durs else None,
            "width": main["width"] if main else None,
            "height": main["height"] if main else None,
            "fps": main["fps"] if main else None,
            "codec": codec,
            "hdr": main["hdr"] if main else None,
            "playable": playable,
            "parts": parts,
            "original": original,
        }
    return out


def item(r, video_info: dict | None = None, ren=None, *, tuck_enabled: bool = True) -> dict:
    """列表里的一张照片或一条视频，只带排版和显示要用的。"""
    if not r["is_video"] and ren is not None:
        rv = render_version(ren["fingerprint"], ren["version"], ren["full"], ren["digest"])
        url = lambda size: f"/api/v1/photos/{r['id']}/{size}?view=edited&v={rv}"
        adjusted, w, h, color = False, ren["width"], ren["height"], ren["color"] or r["color"]
        large = max(w or 0, h or 0) > EDITED_LARGE
    else:
        full = r["preview_edge"] is not None
        # 离线照片丢了 1600 大图但小档和平均色还在时，列表照样能显示小图，重连后再补大图
        has_small = full or r["color"] is not None
        adjusted = has_small and bool(r["adjusted"])
        url = lambda size: image_url(r, size, adjusted) if (full if size == "preview" else has_small) else None
        # RAW 调出来的画面可能比相机 JPEG 宽一点或窄一点，排版按实际显示的那张算
        w, h = (r["aw"], r["ah"]) if adjusted else (r["w"], r["h"])
        color = r["acolor"] if adjusted else r["color"]
        large = not r["is_video"] and bool(r["alarge"] if adjusted else full and r["large_edge"])
    return {"id": r["id"], "taken": taken(r), "width": w, "height": h, "adjusted": adjusted, "edited": bool(r["edited"]) and not r["is_video"], "starred": bool(r["starred"]),
            "tucked": bool(r["eff_tucked"]) and tuck_enabled,
            "available": bool(r["available"]), "has_raw": bool(r["has_raw"]),
            "burst": r["burst"] + 1 if r["burst"] else 0,  # 这一叠连拍共几张
            "description": r["description"], "small_url": url("small"), "thumb_url": url("thumb"), "preview_url": url("preview"),
            "large_url": url("large") if large else None,  # 4K 屏幕上看大图用；没有就用 preview
            "color": color,
            "video": video_info if r["is_video"] else None,
            # 日期标题要显示去了哪里：给最具体的一级，界面不必为此逐张查详情
            "place_name": next(filter(None, reversed(places.shown(r["country"], r["province"], r["city"]))), None),
            "place_inferred": r["place_source"] in ("nearby", "model") or bool(r["name_inferred"])}


def _file_rank(f, edited: bool) -> tuple:
    """一张照片有多个文件时选主要文件的唯一规则：有编辑记录的优先，其次 RAW，再次主文件。"""
    return (not edited, f["kind"] != "raw", f["role"] == "derivative", f["rel_path"], f["id"])


def _file_summary(f) -> dict:
    return {"id": f["id"], "name": f["name"], "kind": f["kind"], "size": f["size"],
            "fingerprint": f["fingerprint"], "download_url": f"/api/v1/files/{f['id']}/original"}


def _primary_files(conn, photo_ids: list[int]) -> dict[int, dict]:
    if not photo_ids:
        return {}
    by_photo: dict[int, list] = {}
    for r in conn.execute(
        f"""SELECT f.id, f.photo_id, f.name, f.rel_path, f.kind, f.role, f.size, c.fingerprint,
                   EXISTS (SELECT 1 FROM u.edits e WHERE e.fingerprint=c.fingerprint AND e.cleared=0) AS edited
            FROM files f LEFT JOIN contents c ON c.id=f.content_id WHERE f.photo_id IN ({','.join('?' * len(photo_ids))})""", photo_ids):
        by_photo.setdefault(r["photo_id"], []).append(r)
    return {pid: _file_summary(min(grp, key=lambda r: _file_rank(r, bool(r["edited"])))) for pid, grp in by_photo.items()}


def cover_urls(conn, photo_ids: list[int], size: str = "small") -> dict[int, str | None]:
    """批量给相册封面、旅行封面和地图圆圈补上带版本号的小图地址，浏览器就能长期缓存。"""
    ids = list(dict.fromkeys(i for i in photo_ids if i is not None))
    if not ids:
        return {}
    renders = _photo_renders(conn, ids)
    rows = conn.execute(
        f"""SELECT p.id, c.fingerprint, c.preview_edge, rc.fingerprint AS raw_fp, {ENGINE}, {SHOW_ADJUSTED} AS adjusted
            FROM photos p LEFT JOIN contents c ON c.id=p.content_id{ADJUSTED}
            WHERE p.id IN ({','.join('?' * len(ids))})""", ids)
    out: dict[int, str | None] = {}
    for r in rows:
        if ren := renders.get(r["id"]):
            rv = render_version(ren["fingerprint"], ren["version"], ren["full"], ren["digest"])
            out[r["id"]] = f"/api/v1/photos/{r['id']}/{size}?view=edited&v={rv}"
            continue
        ready = r["preview_edge"] is not None
        out[r["id"]] = image_url(r, size, ready and bool(r["adjusted"])) if ready else None
    return out


def _fetch(conn, ids: list[int], include_file: bool = False, access: Access = OWNER) -> list[dict]:
    if not ids:
        return []
    rows = {r["id"]: r for r in conn.execute(f"{ITEM} FROM {FROM}{ADJUSTED} WHERE p.id IN ({','.join('?' * len(ids))})", ids)}
    vids = _video_infos(conn, [i for i in ids if i in rows and rows[i]["is_video"]])
    renders = _photo_renders(conn, [i for i in ids if i in rows and not rows[i]["is_video"]])
    files = _primary_files(conn, ids) if include_file and access.is_owner else None
    tuck_on = tuck.enabled(conn)
    return [item(rows[i], vids.get(i), renders.get(i), tuck_enabled=tuck_on) | ({"file": files.get(i)} if files is not None else {}) for i in ids if i in rows]


def thumb_urls(conn, photo_ids: list[int], size: str = "small") -> dict[int, str | None]:
    """批量取多张照片的封面小图地址；避免逐行重复查 u.kv/u.links，未开自动修图时跳过修图表。"""
    if not photo_ids:
        return {}
    renders = _photo_renders(conn, photo_ids)
    use_adjusted = settings.load(conn).auto_adjust and conn.execute(
        "SELECT 1 FROM adjustments WHERE changed=1 AND width IS NOT NULL LIMIT 1").fetchone() is not None
    kept_original = ({r[0] for r in conn.execute(
        "SELECT l.photo_id FROM u.links l JOIN u.marks k ON k.id=l.mark_id WHERE k.keep_original=1")}
        if use_adjusted else set())
    out: dict[int, str | None] = {}
    for i in range(0, len(photo_ids), 900):
        chunk = photo_ids[i:i + 900]
        marks = ",".join("?" * len(chunk))
        if use_adjusted:
            sql = (f"SELECT p.id, c.fingerprint, c.preview_edge, rc.fingerprint, {ENGINE} "
                   f"FROM photos p LEFT JOIN contents c ON c.id=p.content_id "
                   f"LEFT JOIN files rf ON rf.id=p.meta_file_id "
                   f"LEFT JOIN adjustments a ON a.content_id=rf.content_id AND a.changed=1 AND a.width IS NOT NULL "
                   f"LEFT JOIN contents rc ON rc.id=a.content_id "
                   f"WHERE p.id IN ({marks})")
            for pid, fp, edge, raw_fp, engine in conn.execute(sql, chunk):
                if ren := renders.get(pid):
                    rv = render_version(ren["fingerprint"], ren["version"], ren["full"], ren["digest"])
                    out[pid] = f"/api/v1/photos/{pid}/{size}?view=edited&v={rv}"
                elif edge is None:
                    out[pid] = None
                elif engine and pid not in kept_original:
                    out[pid] = f"/api/v1/photos/{pid}/{size}?view=adjusted&v={version(raw_fp, engine)}"
                else:
                    out[pid] = f"/api/v1/photos/{pid}/{size}?view=original&v={version(fp)}"
        else:
            sql = f"SELECT p.id, c.fingerprint, c.preview_edge FROM photos p LEFT JOIN contents c ON c.id=p.content_id WHERE p.id IN ({marks})"
            for pid, fp, edge in conn.execute(sql, chunk):
                if ren := renders.get(pid):
                    rv = render_version(ren["fingerprint"], ren["version"], ren["full"], ren["digest"])
                    out[pid] = f"/api/v1/photos/{pid}/{size}?view=edited&v={rv}"
                else:
                    out[pid] = f"/api/v1/photos/{pid}/{size}?view=original&v={version(fp)}" if edge is not None else None
    return out


def refresh_texts(store, photo_id: int | Iterable[int] | None = None) -> None:
    """更新供关键词搜索的文字，只写有变化的。现查现拼十万张要近半秒，提前拼好只要几十毫秒。"""
    ids: list[int] | None = None
    if photo_id is not None:
        ids = [photo_id] if isinstance(photo_id, int) and not isinstance(photo_id, bool) else list(dict.fromkeys(photo_id))
        if not ids:
            return
    edit_words = edits.summary_texts(store.conn, ids)
    if ids is None:
        rows = store.conn.execute(f"SELECT p.id, {SEARCHABLE} || ' ' || english_place(g.country, g.province, g.city), x.text FROM {FROM}")
    else:
        rows = []
        for i in range(0, len(ids), 900):
            chunk = ids[i:i + 900]
            rows.extend(store.conn.execute(
                f"SELECT p.id, {SEARCHABLE} || ' ' || english_place(g.country, g.province, g.city), x.text FROM {FROM} WHERE p.id IN ({','.join('?' * len(chunk))})",
                chunk,
            ))
    changed = [(r[0], text) for r in rows if (text := f"{r[1]} {edit_words.get(r[0], '')}".casefold()) != r[2]]
    if changed:
        with store.tx() as c:
            c.executemany("INSERT OR REPLACE INTO texts(photo_id, text) SELECT id, ? FROM photos WHERE id=?",
                          [(text, pid) for pid, text in changed])
    if ids is None:
        refresh_vocab(store)


VOCAB_KEY = "search_vocab"
_FILLERS = "的在去于和跟"
_YEAR_RE = re.compile(r"(\d{4})年?")
_FILE_RE = re.compile(r"[A-Za-z0-9_.-]+")


class _Vocab(NamedTuple):
    places: dict[str, tuple[str, str, str]]         # folded -> (filters.place, zh_label, en_label)
    places_zh: list[tuple[str, tuple[str, str, str]]]
    cameras: dict[str, str]
    max_words: int


class _Ctx(NamedTuple):
    conn: object
    people: dict[str, tuple[int, str]]
    people_zh: list[tuple[str, tuple[int, str]]]
    vocab: _Vocab
    english: bool
    access: Access = OWNER


class _Rule(NamedTuple):
    kind: str
    once: bool
    match: object
    split: object = None


def _is_cjk(text: str) -> bool:
    return bool(text) and all("\u3400" <= ch <= "\u9fff" for ch in text)


def _strip_accents(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c))


def _stored_vocab(conn) -> str | None:
    row = conn.execute("SELECT value FROM main.state WHERE key=?", (VOCAB_KEY,)).fetchone()
    return row[0] if row else None


def _places_vocab(conn, access: Access = OWNER) -> list[dict]:
    f_sql, f_args = access.folder_clause("p")
    extra = f" AND {f_sql}" if f_sql else ""
    return [{"country": r[0], "province": r[1], "city": r[2], "count": r[3]} for r in conn.execute(
        f"""SELECT g.country, g.province, g.city, COUNT(*) FROM places g JOIN photos p ON p.id=g.photo_id
            WHERE (g.country IS NOT NULL OR g.province IS NOT NULL OR g.city IS NOT NULL) AND {copies.SHOWN}{extra}
            GROUP BY 1, 2, 3 ORDER BY 4 DESC, 1, 2, 3""", f_args)]


def _cameras_vocab(conn, access: Access = OWNER) -> tuple[list[str], list[str]]:
    f_sql, f_args = access.folder_clause("p")
    extra = f" AND {f_sql}" if f_sql else ""
    cameras, lenses = set(), set()
    for make, model, lens in conn.execute(
        f"SELECT DISTINCT m.make, m.model, m.lens FROM meta m JOIN photos p ON p.id=m.photo_id WHERE {copies.SHOWN}{extra}", f_args):
        if name := " ".join(x for x in (make, model) if x):
            cameras.add(name)
        if lens:
            lenses.add(lens)
    return sorted(cameras), sorted(lenses)


def refresh_vocab(store, *, places_only: bool = False) -> None:
    """汇总库里实际有的地点（含国家、省、市与张数）与相机/镜头写进 state，供 understand 和地点候选直接读取。"""
    conn = store.conn
    old_text = _stored_vocab(conn)
    if places_only and old_text is not None:
        data = json.loads(old_text)
        data["places"] = _places_vocab(conn)
    else:
        cameras, lenses = _cameras_vocab(conn)
        data = {"places": _places_vocab(conn), "cameras": cameras, "lenses": lenses}
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    if text != old_text:
        with store.tx() as c:
            c.execute("INSERT OR REPLACE INTO main.state(key, value) VALUES(?, ?)", (VOCAB_KEY, text))


def vocab_data(conn, access: Access = OWNER) -> dict:
    """读取词表；有隐藏文件夹时不复用主人的缓存，现算可见范围。"""
    if not access.has_hidden and (raw := _stored_vocab(conn)) is not None:
        return json.loads(raw)
    cameras, lenses = _cameras_vocab(conn, access)
    return {"places": _places_vocab(conn, access), "cameras": cameras, "lenses": lenses}


def _vocab(conn, access: Access = OWNER) -> _Vocab:
    data = vocab_data(conn, access)
    place_map: dict[str, tuple[str, str, str]] = {}
    place_zh: dict[str, tuple[str, str, str]] = {}
    en_hits: dict[str, list[tuple[str, str]]] = {}

    for row in data.get("places", ()):
        zh_parts = (row.get("country"), row.get("province"), row.get("city"))
        if not any(zh_parts):
            continue
        en_parts = places.english(*zh_parts)
        for level, (zh, en) in enumerate(zip(zh_parts, en_parts)):
            if not zh:
                continue
            base = places.short(zh)
            en_label = en or base
            entry = (base, base, en_label)
            aliases = [zh, base]
            if _is_cjk(base) and len(base) >= 2 and not zh.endswith(("市", "省", "自治区", "特别行政区", "州", "府")):
                if level == 2:
                    aliases.append(base + "市")
                elif level == 1:
                    aliases.extend((base + "省", base + "市"))
            for alias in aliases:
                key = alias.casefold()
                # 同名同时是省和市时（如“纽约州”与“纽约”），选更短的 base，这样 filters.place 两边都能命中
                if key not in place_map or len(base) < len(place_map[key][0]):
                    place_map[key] = entry
                if _is_cjk(alias) and len(alias) >= 2 and (alias not in place_zh or len(base) < len(place_zh[alias][0])):
                    place_zh[alias] = entry
            if en:
                for en_alias in {en.casefold(), _strip_accents(en).casefold()}:
                    en_hits.setdefault(en_alias, []).append((base, en))

    for en_alias, hits in en_hits.items():
        if en_alias in place_map:
            continue
        bases = {b for b, _ in hits}
        shortest = min(bases, key=len)
        # 英文写法命中时 filters.place 用去变音的英文名，避免苏州/宿州、格鲁吉亚/佐治亚州等英文同名地漏掉另一处照片
        zh_label = shortest if all(b.startswith(shortest) for b in bases) else hits[0][1]
        en_label = hits[0][1]
        place_map[en_alias] = (_strip_accents(en_label), zh_label, en_label)

    camera_map: dict[str, str] = {}
    for text in (*data.get("cameras", ()), *data.get("lenses", ())):
        words = [w for raw in text.split() if (w := raw.strip(".,()[]"))]
        for start in range(len(words)):
            for end in range(start + 1, min(len(words), start + 8) + 1):
                phrase = " ".join(words[start:end])
                if len(phrase) >= 2 and any(ch.isalpha() for ch in phrase):
                    camera_map.setdefault(phrase.casefold(), phrase)

    max_words = max([1, *(k.count(" ") + 1 for k in place_map), *(k.count(" ") + 1 for k in camera_map)])
    return _Vocab(place_map, sorted(place_zh.items(), key=lambda x: -len(x[0])), camera_map, max_words)


def _split_cjk(token: str, names: list[tuple[str, object]], plain: set[str]):
    blocked_start = blocked_end = False
    for alias, entry in names:
        if len(token) <= len(alias):
            continue
        if not blocked_start and token.startswith(alias):
            if alias.casefold() in plain:
                blocked_start = True
                continue
            tail = token[len(alias):]
            trimmed = tail.lstrip(_FILLERS)
        elif not blocked_end and token.endswith(alias):
            if alias.casefold() in plain:
                blocked_end = True
                continue
            tail = token[:-len(alias)]
            trimmed = tail.rstrip(_FILLERS)
        else:
            continue
        # 去掉人名或地名后只剩虚字时一并去掉；否则须靠虚字隔开或还剩至少两个字（免得拆开“大理石”）
        if not trimmed or trimmed != tail or len(trimmed) >= 2:
            return alias, trimmed, entry
    return None


def _match_person(span: str, ctx: _Ctx):
    hit = ctx.people.get(span.casefold())
    return (hit[1], {"person_id": hit[0]}) if hit else None


def _split_person(token: str, ctx: _Ctx, plain: set[str]):
    hit = _split_cjk(token, ctx.people_zh, plain)
    if hit is None:
        return None
    matched, tail, (pid, name) = hit
    return matched, tail, name, {"person_id": pid}


def _match_place(span: str, ctx: _Ctx):
    hit = ctx.vocab.places.get(span.casefold())
    return (hit[2 if ctx.english else 1], {"place": hit[0]}) if hit else None


def _split_place(token: str, ctx: _Ctx, plain: set[str]):
    hit = _split_cjk(token, ctx.vocab.places_zh, plain)
    if hit is None:
        return None
    matched, tail, entry = hit
    return matched, tail, entry[2 if ctx.english else 1], {"place": entry[0]}


def _match_year(span: str, _ctx: _Ctx):
    m = _YEAR_RE.fullmatch(span)
    if m and 1900 <= (y := int(m.group(1))) <= 2100:
        return str(y), {"year": y}
    return None


def _match_camera(span: str, ctx: _Ctx):
    hit = ctx.vocab.cameras.get(span.casefold())
    return (hit, {"q": hit}) if hit else None


def _match_file(span: str, ctx: _Ctx):
    if not _FILE_RE.fullmatch(span) or span[0] == "." or span[-1] == ".":
        return None
    if not (any(ch.isascii() and ch.isalpha() for ch in span) and any(ch.isascii() and ch.isdigit() for ch in span)):
        return None
    f_sql, f_args = ctx.access.folder_clause("p")
    extra = f" AND {f_sql}" if f_sql else ""
    base, dot, ext = span.rpartition(".")
    if dot and ext.lower() in scan.KINDS and base:
        row = ctx.conn.execute(
            f"SELECT 1 FROM photos p WHERE p.stem IN (?, ?) AND instr(',' || p.formats || ',', ?) > 0 AND {copies.SHOWN}{extra} LIMIT 1",
            (base.casefold(), span.casefold(), f",{ext.lower()},", *f_args)).fetchone()
        return (span, {"q": span if ext.lower() in scan.VIDEO_EXT else base}) if row else None
    prefix = span.casefold()
    upper = prefix[:-1] + chr(ord(prefix[-1]) + 1)
    row = ctx.conn.execute(
        f"SELECT 1 FROM photos p WHERE p.stem >= ? AND p.stem < ? AND {copies.SHOWN}{extra} LIMIT 1",
        (prefix, upper, *f_args)).fetchone()
    return (span, {"q": span}) if row else None


# 顺次决定优先级：人名优先于地点，相机优先于文件名；once 表示现有筛选条件一次只收一个值
_UNDERSTAND_RULES = (
    _Rule("person", True, _match_person, _split_person),
    _Rule("place", True, _match_place, _split_place),
    _Rule("year", True, _match_year),
    _Rule("camera", False, _match_camera),
    _Rule("file", False, _match_file),
)


def understand(conn, q: str, plain: list[str] | None = None, access: Access = OWNER) -> dict:
    """把搜索词里能认出的人名、地点、年份、相机和文件名拆出来，其余留在 rest 里。只读、不查照片列表。"""
    tokens = q.split()
    if not tokens:
        return {"parts": [], "rest": ""}
    plain_set = {" ".join(p.casefold().split()) for p in (plain or ()) if p and p.strip()}
    people_map: dict[str, tuple[int, str]] = {}
    people_zh: list[tuple[str, tuple[int, str]]] = []
    if access.is_family:
        f_sql, f_args = access.folder_clause("p")
        extra = f" AND {f_sql}" if f_sql else ""
        shown = tuck.shown(conn)
        p_rows = conn.execute(
            f"""SELECT k.id, k.name FROM u.people k WHERE k.name IS NOT NULL AND k.hidden=0
                AND EXISTS (SELECT 1 FROM faces fa JOIN photos p ON p.content_id=fa.content_id
                            WHERE fa.person_id=k.id AND {shown}{extra})
                ORDER BY k.id""",
            f_args,
        )
    else:
        p_rows = conn.execute("SELECT id, name FROM u.people WHERE name IS NOT NULL AND hidden=0 ORDER BY id")
    for pid, name in p_rows:
        key = " ".join(name.casefold().split())
        if key and key not in people_map:
            people_map[key] = (pid, name)
            if _is_cjk(name) and len(name) >= 2:
                people_zh.append((name, (pid, name)))
    people_zh.sort(key=lambda x: -len(x[0]))
    vocab = _vocab(conn, access)
    ctx = _Ctx(conn, people_map, people_zh, vocab, places.language.get() == "en", access)
    max_words = max([vocab.max_words, *(k.count(" ") + 1 for k in people_map)])
    parts, rest, used_once, i = [], [], set(), 0
    while i < len(tokens):
        matched = False
        for size in range(min(max_words, len(tokens) - i), 0, -1):
            span = " ".join(tokens[i:i + size])
            if span.casefold() in plain_set:
                rest.extend(tokens[i:i + size])
                i += size
                matched = True
                break
            for rule in _UNDERSTAND_RULES:
                if rule.once and rule.kind in used_once:
                    continue
                hit = rule.match(span, ctx)
                if hit is not None:
                    label, filters = hit
                    parts.append({"text": span, "kind": rule.kind, "label": label, "filters": filters})
                    if rule.once:
                        used_once.add(rule.kind)
                    i += size
                    matched = True
                    break
            if matched:
                break
        if matched:
            continue
        token = tokens[i]
        for rule in _UNDERSTAND_RULES:
            if rule.split is None or (rule.once and rule.kind in used_once):
                continue
            hit = rule.split(token, ctx, plain_set)
            if hit is not None:
                text, tail, label, filters = hit
                parts.append({"text": text, "kind": rule.kind, "label": label, "filters": filters})
                if rule.once:
                    used_once.add(rule.kind)
                if tail:
                    tokens[i] = tail
                else:
                    i += 1
                matched = True
                break
        if not matched:
            rest.append(token)
            i += 1
    return {"parts": parts, "rest": " ".join(rest)}


def album_filters(conn, album_id: int) -> dict | None:
    """自动相册的筛选条件；普通相册为 None。"""
    row = conn.execute("SELECT filters FROM u.albums WHERE id=?", (album_id,)).fetchone()
    return json.loads(row[0]) if row and row[0] else None


def _opened(conn, f: dict, access: Access = OWNER) -> dict:
    """条件里指定了自动相册时，换成它自己的那组条件；家人看不到任何可见照片的自动相册视同不存在。"""
    inner = album_filters(conn, f["album_id"]) if "album_id" in f else None
    if inner is None:
        return f
    if access.is_family:
        where, args = build_where({"inside": inner}, access, tuck_enabled=tuck.enabled(conn))
        if conn.execute(f"SELECT 1 FROM {_source(where)} WHERE {where} LIMIT 1", args).fetchone() is None:
            return f
    return {k: v for k, v in f.items() if k != "album_id"} | {"inside": inner}


_JOIN_PREFIXES = ("m.", "c.", "v.", "g.", "x.")


def _source(where: str, keys=()) -> str:
    """只用到 photos 表字段时直接查 photos p，省去多余 LEFT JOIN 并允许走覆盖索引。"""
    text = f"{where} {' '.join(keys)}"
    return FROM if any(p in text for p in _JOIN_PREFIXES) else "photos p"


def count(conn, f: dict, access: Access = OWNER) -> int:
    where, args = build_where(_opened(conn, f, access), access, tuck_enabled=tuck.enabled(conn))
    return conn.execute(f"SELECT COUNT(*) FROM {_source(where)} WHERE {where}", args).fetchone()[0]


def taken_span(conn, f: dict, access: Access = OWNER) -> tuple[str | None, str | None]:
    """这些照片里最早和最晚的拍摄日期。"""
    where, args = build_where(_opened(conn, f, access), access, tuck_enabled=tuck.enabled(conn))
    return tuple(conn.execute(f"SELECT substr(MIN(p.taken_at), 1, 10), substr(MAX(p.taken_at), 1, 10) FROM {_source(where)} WHERE {where}", args).fetchone())


def _has_videos(conn, where: str, args: list, f: dict, total: int) -> bool:
    if total <= 0 or f.get("media") == "photo":
        return False
    if f.get("media") == "video":
        return True
    return conn.execute(f"SELECT 1 FROM {_source(where)} WHERE {where} AND p.is_video=1 LIMIT 1", args).fetchone() is not None


def page(conn, f: dict, sort: str, cursor: str | None, limit: int, include_file: bool = False, access: Access = OWNER) -> dict:
    """按排序键翻页（不用 OFFSET）：翻到第十万张和第一张一样快，中途有新照片入库也不会错位。"""
    if sort not in SORTS:
        raise bad("sort", "没有这种排序")
    if sort == "album" and "album_id" not in f:
        raise bad("sort", "按相册顺序排列时要指定 album_id")
    if not 1 <= limit <= MAX_LIMIT:
        raise bad("limit", f"应在 1~{MAX_LIMIT} 之间")
    f = _opened(conn, f, access)
    if sort == "album" and "inside" in f:
        sort = "newest"  # 自动相册没有手排的顺序
    keys, direction = SORTS[sort]
    where, args = build_where(f, access, tuck_enabled=tuck.enabled(conn))
    source, first = _source(where, keys), []
    if sort == "album":
        # 两份标记对应同一张照片时只出现一次
        # 家人的游标只包含可见的顺序，不能从位置空档数出藏了几张。
        first = [f["album_id"]]
        position, visible = "MIN(i.position)", ""
        if access.is_family:
            position = "ROW_NUMBER() OVER (ORDER BY MIN(i.position), l.photo_id)"
            restriction, ids = access.folder_clause("ap")
            if restriction:
                visible = f" AND l.photo_id IN (SELECT ap.id FROM photos ap WHERE {restriction})"
                first.extend(ids)
        source += f""" JOIN (SELECT l.photo_id, {position} AS position FROM u.album_items i
                       JOIN u.links l ON l.mark_id=i.mark_id WHERE i.album_id=?{visible} GROUP BY 1) a ON a.photo_id=p.id"""
    after = []
    if cursor:
        after = _decode(cursor, sort, len(keys))
        where += f" AND ({', '.join(keys)}) {'<' if direction == 'DESC' else '>'} ({','.join('?' * len(keys))})"
    order = ", ".join(f"{k} {direction}" for k in keys)
    rows = conn.execute(f"SELECT {', '.join(keys)} FROM {source} WHERE {where} ORDER BY {order} LIMIT ?",
                        [*first, *args, *after, limit + 1]).fetchall()
    more, rows = len(rows) > limit, rows[:limit]
    photos = _fetch(conn, [r[-1] for r in rows], include_file=include_file, access=access)
    out = {"photos": photos, "next_cursor": _encode([sort, *rows[-1]]) if more else None}
    if not cursor:
        out["total"] = count(conn, f, access) if more else len(rows)
        out["has_videos"] = any(p["video"] is not None for p in photos) or (more and _has_videos(conn, where, args, f, out["total"]))
    return out


def _user_text_matches(conn, where: str, args: list, text: str) -> list[int]:
    """用户自己写过的内容（手动描述、文件夹名、文件名）包含全部搜索词的照片，按拍摄时间新到旧排。"""
    terms = text.casefold().split()
    if not terms:
        return []
    # SQLite 的 lower() 只折叠 ASCII，中文不受影响；含非 ASCII 大小写字母（如 Café）时再在 Python 里核对一遍
    if any(not t.isascii() and t != t.swapcase() for t in terms):
        rows = conn.execute(
            f"SELECT p.id, p.description, p.dir, p.stem FROM {FROM} WHERE {where} ORDER BY p.taken_at DESC, p.id DESC", args)
        return [r[0] for r in rows if all(t in f"{r[1] or ''} {r[2]} {r[3]}".casefold() for t in terms)]
    own = "lower(COALESCE(p.description,'') || ' ' || p.dir || ' ' || p.stem)"
    extra = " AND ".join(f"instr({own}, ?) > 0" for _ in terms)
    return [r[0] for r in conn.execute(
        f"SELECT p.id FROM {FROM} WHERE {where} AND {extra} ORDER BY p.taken_at DESC, p.id DESC", [*args, *terms])]


def _text_matches(conn, where: str, args: list, text: str) -> list[int]:
    """texts.text（含模型描述、标签、地点、人名等）包含全部搜索词的照片，作按画面找图时的末尾兜底。"""
    terms = text.casefold().split()
    if not terms:
        return []
    extra = " AND ".join("instr(x.text, ?) > 0" for _ in terms)
    return [r[0] for r in conn.execute(
        f"SELECT p.id FROM {FROM} WHERE {where} AND {extra} ORDER BY p.taken_at DESC, p.id DESC", [*args, *terms])]


def ranked_page(conn, f: dict, rank, cursor: str | None, limit: int, enough=None, pin: str | None = None, loose: bool = False, include_file: bool = False, access: Access = OWNER) -> dict:
    """按相似程度排序。rank([(photo_id, content_id)]) -> [(photo_id, 分数)]；enough(结果) 返回前多少张算相关，其余不列出、只报张数。
    传了 pin 时分三段排：用户自己写过的内容排最前，画面过线的在中间，texts.text 包含全部词但画面未过线的兜底在最后。"""
    if not 1 <= limit <= MAX_LIMIT:
        raise bad("limit", f"应在 1~{MAX_LIMIT} 之间")
    offset = _decode(cursor, "relevance", 1)[0] if cursor else 0
    if not isinstance(offset, int) or offset < 0:
        raise ApiError("invalid_cursor", "翻页位置无效，请从头加载")
    opened = _opened(conn, f, access)
    # 按画面或相似照片找图默认不藏截图和证件；显式传了 tucked 或在自动相册内时按条件筛
    where, args = build_where(opened, access, tuck_enabled=tuck.enabled(conn) if ("tucked" in opened or "inside" in opened) else False)
    pinned = _user_text_matches(conn, where, args, pin) if pin else []
    fallback = _text_matches(conn, where, args, pin) if pin else []
    candidates = [tuple(r) for r in conn.execute(f"SELECT p.id, p.content_id FROM {FROM} WHERE {where} AND p.content_id IS NOT NULL", args)]
    visual = rank(candidates)
    visual_scores = dict(visual)
    n = enough(visual) if enough else len(visual)
    seen = set(pinned)
    close = [pid for pid, _ in visual[:n] if pid not in seen]
    seen.update(close)
    extra = [pid for pid in fallback if pid not in seen]
    seen.update(extra)
    tail = [pid for pid, _ in visual[n:] if pid not in seen]
    strict = pinned + close + extra
    ordered = strict + tail if loose or not enough else strict
    photos = _fetch(conn, ordered[offset:offset + limit], include_file=include_file, access=access)
    for p in photos:
        if p["id"] in visual_scores:
            p["score"] = round(visual_scores[p["id"]], 4)
    end = offset + limit
    out = {"photos": photos, "next_cursor": _encode(["relevance", end]) if end < len(ordered) else None}
    if not cursor:
        out["total"] = len(ordered)
        out["has_videos"] = any(p["video"] is not None for p in photos) or (
            len(ordered) > len(photos) and _has_videos(conn, where, args, opened, len(ordered))
        )
        if enough and not loose:
            out["less_similar"] = len(tail)
            out["less_similar_cursor"] = _encode(["relevance", len(strict)]) if tail else None
    return out


def timeline(conn, f: dict, access: Access = OWNER) -> dict:
    """每个月有多少张，新的在前。界面据此画时间轴、预留滚动高度，再按月取照片。"""
    opened = _opened(conn, f, access)
    where, args = build_where(opened, access, tuck_enabled=tuck.enabled(conn))
    months = [{"month": r[0], "count": r[1]} for r in conn.execute(
        f"SELECT substr(p.taken_at,1,7), COUNT(*) FROM {_source(where)} WHERE {where} GROUP BY 1 ORDER BY 1 DESC", args)]
    total = sum(m["count"] for m in months)
    return {"total": total, "has_videos": _has_videos(conn, where, args, opened, total), "months": months}


TOUCH = .8  # 两个点的距离小到半径之和的几成才算盖住


def pin_size(n: int) -> float:
    """地图上一个点画多大，和网页 MapView.tsx 的 pinSize 一致。"""
    return 40 + min(26.0, math.log10(n) * 9)


def _apart(cells: dict[tuple, list], zoom: float) -> list[tuple]:
    """按格子聚合后，挨着格子边的两堆仍会互相盖住：从大到小摆，会盖住已摆好的就并进去，边缘稍微碰到不算。"""
    world, items = 256 * 2 ** zoom, [(key[0], cell) for key, cell in cells.items()]
    while True:
        items.sort(key=lambda x: -x[1][0])
        near: dict[tuple, list] = {}
        out = []
        for approx, cell in items:
            lat, lon = cell[1] / cell[0], cell[2] / cell[0]
            x = (lon + 180) / 360 * world
            y = (1 - math.asinh(math.tan(math.radians(max(-85.0, min(85.0, lat))))) / math.pi) / 2 * world
            gx, gy = int(x // 70), int(y // 70)
            hit = next((o for i in (-1, 0, 1) for j in (-1, 0, 1) for o in near.get((approx, gx + i, gy + j), ())
                        if math.hypot(o[0] - x, o[1] - y) < (pin_size(o[2][0]) + pin_size(cell[0])) / 2 * TOUCH), None)
            if hit is None:
                near.setdefault((approx, gx, gy), []).append((x, y, cell))
                out.append((approx, cell))
                continue
            into = hit[2]
            into[0] += cell[0]
            into[1] += cell[1]
            into[2] += cell[2]
            into[3:7] = min(into[3], cell[3]), min(into[4], cell[4]), max(into[5], cell[5]), max(into[6], cell[6])
        if len(out) == len(items):
            return out
        items = out


CLUSTER_PX = 56  # 地图上相距不到这么多像素的照片合成一个点


def map_points(conn, f: dict, zoom: float, view: str | None, access: Access = OWNER) -> dict:
    """地图当前范围内的照片，按屏幕上的格子聚合。推测的只有大致位置，单独成点。"""
    south, west, north, east = parse_bbox(view) if view else (-90, -180, 90, 180)
    where, args = build_where(_opened(conn, f, access), access, tuck_enabled=tuck.enabled(conn))
    total = count(conn, f, access)
    scale = 256 * 2 ** max(0, min(zoom, 19)) / CLUSTER_PX
    cells: dict[tuple, list] = {}
    placed = shown = 0
    for pid, lat, lon, source, ref in conn.execute(f"SELECT p.id, g.lat, g.lon, g.source, g.ref FROM {FROM} WHERE {where} AND g.lat IS NOT NULL", args):
        if not access.is_owner and source == "nearby":
            lat, lon = round(lat, 2), round(lon, 2)
        placed += 1
        if not (south <= lat <= north and (west <= lon <= east if west <= east else lon >= west or lon <= east)):
            continue
        shown += 1
        y = math.asinh(math.tan(math.radians(max(-85.0, min(85.0, lat)))))
        approx = source == "model" or (source == "manual" and ref == "approx")
        key = (approx, int((lon + 180) / 360 * scale), int((1 - y / math.pi) / 2 * scale))
        cell = cells.setdefault(key, [0, 0.0, 0.0, lat, lon, lat, lon, pid])
        cell[0] += 1
        cell[1] += lat
        cell[2] += lon
        cell[3:7] = min(cell[3], lat), min(cell[4], lon), max(cell[5], lat), max(cell[6], lon)
    pins = _apart(cells, max(0, min(zoom, 19)))
    covers = cover_urls(conn, [cell[7] for _, cell in pins])
    points = [{"count": n, "lat": round(a / n, 5), "lon": round(b / n, 5), "inferred": approx, "photo_id": pid,
               "thumb_url": covers.get(pid),
               "bbox": ",".join(f"{v:.5f}" for v in (max(-90, s - 1e-5), max(-180, w - 1e-5), min(90, t + 1e-5), min(180, e + 1e-5)))}
              for approx, (n, a, b, s, w, t, e, pid) in pins]
    return {"total": total, "in_view": shown, "without_place": total - placed, "points": points}


def facets(conn, access: Access = OWNER) -> dict:
    """筛选项：有哪些相机、镜头、地点、格式、标签，各多少张。"""
    f_sql, f_args = access.folder_clause("p")
    extra = f" AND {f_sql}" if f_sql else ""
    shown = tuck.shown(conn)
    counts = lambda sql: [{"value": r[0], "count": r[1]} for r in conn.execute(sql, f_args) if r[0] not in (None, "")]
    meta = f"FROM photos p JOIN meta m ON m.photo_id=p.id WHERE {shown}{extra} GROUP BY 1 ORDER BY 2 DESC, 1"
    formats: dict[str, int] = {}
    for combo, n in conn.execute(f"SELECT formats, COUNT(*) FROM photos p WHERE {shown}{extra} GROUP BY 1", f_args):
        for ext in filter(None, combo.split(",")):
            formats[ext] = formats.get(ext, 0) + n
    tags: dict[str, dict] = {k: dict.fromkeys(values, 0) for k, values in vocab.VOCAB.items()}
    keys = [k for k in tags if k != "defects"]
    for r in conn.execute(f"SELECT {', '.join('v.' + k for k in keys)} FROM photos p JOIN vision v ON v.content_id=p.content_id WHERE {shown}{extra}", f_args):
        for k, value in zip(keys, r):
            for tag in split_tags(value):
                if tag in tags[k]:
                    tags[k][tag] += 1
    return {
        "cameras": counts(f"SELECT {CAMERA}, COUNT(*) {meta}"), "lenses": counts(f"SELECT m.lens, COUNT(*) {meta}"),
        "years": counts(f"SELECT CAST(substr(taken_at,1,4) AS INTEGER), COUNT(*) FROM photos p WHERE {shown}{extra} GROUP BY 1 ORDER BY 1 DESC"),
        "formats": [{"value": k, "count": n} for k, n in sorted(formats.items(), key=lambda x: (-x[1], x[0]))],
        "places": [dict(zip(geo.LEVELS, places.shown(*r[:3])), count=r[3]) for r in conn.execute(
            f"SELECT country, province, city, COUNT(*) FROM places g JOIN photos p ON p.id=g.photo_id WHERE country IS NOT NULL AND {shown}{extra} GROUP BY 1,2,3 ORDER BY 4 DESC", f_args)],
        "tags": {k: [{"value": t, "count": n} for t, n in tags[k].items()] for k in keys},
        "tucked": tuck.count(conn, access=access),
    }


def changes(edits: dict) -> list[dict]:
    """把配方里动过的项目整理成界面能直接列出来的样子。"""
    found = [("exposure", (edits.get("exposure") or {}).get("ev"))]
    wb = edits.get("white_balance") or {}
    found += [("temperature", wb.get("temperature_kelvin")), ("tint", wb.get("tint", wb.get("relative_tint")))]
    tone = edits.get("tone") or {}
    # 配方里高光正值是压暗，和修图软件里的习惯相反，这里转回来
    found += [("highlights", -tone["highlights"] if tone.get("highlights") else None)]
    found += [(k, tone.get(k)) for k in ("shadows", "black_point", "white_point")] + [("vibrance", (edits.get("color") or {}).get("vibrance"))]
    return [{"field": k, "value": v} for k, v in found if v]


def detail(conn, photo_id: int, access: Access = OWNER) -> dict:
    r = conn.execute(f"""{ITEM}, p.dir, p.folder_id, m.camera_at, m.auto_at, m.auto_src, m.make, m.model, m.lens, m.focal_mm, m.focal35_mm, m.fnumber,
        m.exposure_s, m.iso, m.ev_comp, m.flash, m.white_balance, m.picture_style, m.sensor, m.gps_alt, m.width AS mw, m.height AS mh,
        g.lat, g.lon, g.ref, g.gap_s,
        v.model AS vision_model, v.description AS model_description, v.keywords, v.subjects, v.scene, v.people, v.time_of_day, v.weather, v.lighting,
        v.color_mood, v.colors, v.traits, v.defects, v.aesthetic, f.path AS folder_path, f.name AS folder_name,
        p.content_id, a.recipe, {AUTO_ADJUST} AS auto_adjust, {KEEP_ORIGINAL} AS keep_original
        FROM {FROM}{ADJUSTED} JOIN u.folders f ON f.id=p.folder_id WHERE p.id=?""", (photo_id,)).fetchone()
    if r is None or not access.can_see_folder(r["folder_id"]):
        raise ApiError("not_found", f"没有编号 {photo_id} 的照片", 404, {"photo_id": photo_id})
    ren = None if r["is_video"] else _photo_renders(conn, [photo_id]).get(photo_id)
    out = item(r, _video_infos(conn, [photo_id]).get(photo_id) if r["is_video"] else None, ren, tuck_enabled=tuck.enabled(conn))
    out["taken"].update(camera_at=r["camera_at"], automatic_at=r["auto_at"] or r["taken_at"])
    out["added_at"] = r["added_at"]
    out["adjustment"] = None if r["recipe"] is None or not r["auto_adjust"] or r["preview_edge"] is None else {
        "keep_original": bool(r["keep_original"]), "changes": changes(json.loads(r["recipe"])["edits"]),
        "download_url": f"/api/v1/photos/{photo_id}/adjusted", "download_edge": max(r["aw"], r["ah"])}
    is_nearby = r["place_source"] == "nearby"
    if access.is_owner:
        from_pid = int(r["ref"]) if is_nearby and r["ref"] else None
        minutes_apart = round(r["gap_s"] / 60) if r["gap_s"] is not None else None
        p_lat, p_lon = r["lat"], r["lon"]
    else:
        from_pid = None
        minutes_apart = None if is_nearby else (round(r["gap_s"] / 60) if r["gap_s"] is not None else None)
        p_lat = round(r["lat"], 2) if is_nearby and r["lat"] is not None else r["lat"]
        p_lon = round(r["lon"], 2) if is_nearby and r["lon"] is not None else r["lon"]
    out["place"] = None if r["place_source"] is None else {
        "source": r["place_source"], "inferred": r["place_source"] in ("nearby", "model"), "name_inferred": bool(r["name_inferred"]),
        "lat": p_lat, "lon": p_lon, **dict(zip(geo.LEVELS, places.shown(*(r[k] for k in geo.LEVELS)))),
        "from_photo_id": from_pid,
        "minutes_apart": minutes_apart}
    out["description"] = None if r["description"] is None else {
        "text": r["description"], "source": "manual" if r["described"] else "model",
        "inferred": not r["described"], "model_text": r["model_description"]}
    out["camera"] = {"name": " ".join(x for x in (r["make"], r["model"]) if x) or None, "lens": r["lens"],
                     **{k: r[k] for k in ("focal_mm", "focal35_mm", "fnumber", "exposure_s", "iso", "ev_comp", "flash",
                                          "white_balance", "picture_style", "sensor")},
                     "width": r["mw"], "height": r["mh"], "altitude_m": r["gps_alt"]}
    out["tags"] = None if r["vision_model"] is None else {
        "inferred": True, "model": r["vision_model"], "people": r["people"], "time_of_day": r["time_of_day"], "weather": r["weather"],
        "aesthetic": r["aesthetic"], **{k: split_tags(r[k]) for k in ("keywords", "subjects", "scene", "lighting", "color_mood",
                                                                     "colors", "traits", "defects")}}
    out["folder"] = ({"id": r["folder_id"], "name": r["folder_name"], "path": r["folder_path"], "dir": r["dir"]}
                     if access.see_paths else {"id": r["folder_id"], "name": r["folder_name"], "dir": r["dir"]})
    raw_files = [dict(x, download_url=f"/api/v1/files/{x['id']}/original") for x in conn.execute(
        """SELECT f.id, f.rel_path, f.name, f.kind, f.role, f.size, c.fingerprint FROM files f
           LEFT JOIN contents c ON c.id=f.content_id WHERE f.photo_id=?
           ORDER BY f.role='derivative',
                    CASE f.kind WHEN 'video' THEN 0 WHEN 'raw' THEN 1 WHEN 'proxy' THEN 3 WHEN 'thumb' THEN 4 WHEN 'sidecar' THEN 5 ELSE 2 END,
                    f.role<>'primary', f.rel_path""", (photo_id,))]
    raw_edits = edits.for_photo(conn, photo_id)
    edited_ids = {e["file_id"] for e in raw_edits}
    primary = _file_summary(min(raw_files, key=lambda x: _file_rank(x, x["id"] in edited_ids))) if raw_files else None
    if access.is_owner:
        out["files"] = raw_files
        out["edits"] = raw_edits
        out["file"] = primary
    else:
        out["files"] = [{k: v for k, v in x.items() if k != "fingerprint"} for x in raw_files]
        ordered_edits = sorted(raw_edits, key=lambda e: (ren is None or e["file_id"] != ren["file_id"],))
        out["edits"] = [
            {
                "summary": {"look": e["summary"]["look"]} if (e["summary"] and e["summary"].get("look")) else None,
                "updated_at": e["updated_at"],
            }
            for e in ordered_edits
        ]
        out["file"] = {k: v for k, v in primary.items() if k != "fingerprint"} if primary is not None else None
    out["render"] = None if ren is None else {
        "version": ren["version"], "current": ren["version"] == ren["edit_version"], "full": bool(ren["full"]),
        "width": ren["width"], "height": ren["height"], "size": ren["size"],
        "download_url": f"/api/v1/files/{ren['file_id']}/edited" if ren["full"] else None,
    }
    out["copies"] = copies.of(conn, photo_id) if access.is_owner else []
    out["similar"] = similar.of(conn, photo_id, lambda c, ids: _fetch(c, ids, access=access), access=access)
    out["album_ids"] = [x[0] for x in conn.execute(
        "SELECT DISTINCT i.album_id FROM u.album_items i JOIN u.links l ON l.mark_id=i.mark_id WHERE l.photo_id=? ORDER BY 1", (photo_id,))]
    out["people"] = people.in_photo(conn, r["content_id"], access=access) if settings.load(conn).people_enabled else []
    out["problems"] = [dict(x) for x in conn.execute("SELECT stage, attempts, message FROM errors WHERE photo_id=?", (photo_id,))] if access.is_owner else []
    return out


class ImageInfo(NamedTuple):
    content_id: int | None
    fingerprint: str | None   # 还没处理完时为 None
    kind: str | None
    version: str | None
    adjusted: bool
    online: bool = True
    orig_id: int | None = None
    orig_fingerprint: str | None = None
    edited: bool = False
    raw_fingerprint: str | None = None
    raw_engine: str | None = None


_ADJUSTED_KIND = {"small": "adjusted-small", "thumb": "adjusted-thumb", "preview": "adjusted", "large": "adjusted-large"}
_EDITED_KIND = {"small": "edited-small", "thumb": "edited-thumb", "preview": "edited", "large": "edited-large"}


def image_info(conn, photo_id: int, size: str, view: str | None = None, access: Access = OWNER) -> ImageInfo:
    """view 为 original / adjusted / edited 时指定要哪一张；不指定按手动修图 → 自动修图 → 原图。"""
    r = conn.execute(f"""SELECT p.folder_id, p.is_video, c.id, c.fingerprint, c.preview_edge, c.color, rc.id AS raw_id, rc.fingerprint AS raw_fp, {ENGINE},
                                {SHOW_ADJUSTED} AS adjusted, {AVAILABLE} AS available
                         FROM photos p LEFT JOIN contents c ON c.id=p.content_id{ADJUSTED} WHERE p.id=?""", (photo_id,)).fetchone()
    if r is None or not access.can_see_folder(r["folder_id"]):
        raise ApiError("not_found", f"没有编号 {photo_id} 的照片", 404, {"photo_id": photo_id})
    online = bool(r["available"])
    if not r["is_video"] and view in (None, "edited") and (ren := _photo_renders(conn, [photo_id]).get(photo_id)):
        rv = render_version(ren["fingerprint"], ren["version"], ren["full"], ren["digest"])
        return ImageInfo(r["id"], edits.render_preview_key(ren["fingerprint"], ren["digest"]), _EDITED_KIND[size], rv, False, online,
                         r["id"], r["fingerprint"], True, r["raw_fp"], r["engine"] if r["adjusted"] else None)
    ready = r["preview_edge"] is not None or (size not in ("preview", "large") and r["color"] is not None)
    if not ready:
        return ImageInfo(r["id"], None, None, None, False, online, r["id"], r["fingerprint"])
    if r["engine"] and (view == "adjusted" or view is None and r["adjusted"]):
        return ImageInfo(r["raw_id"], r["raw_fp"], _ADJUSTED_KIND[size], version(r["raw_fp"], r["engine"]), True, online, r["id"], r["fingerprint"])
    return ImageInfo(r["id"], r["fingerprint"], size, version(r["fingerprint"]), False, online, r["id"], r["fingerprint"])


def read_image(store, photo_id: int, size: str, view: str | None = None) -> tuple[str, bytes] | None:
    info = image_info(store.conn, photo_id, size, view)
    return store.read_preview(info.fingerprint, info.kind) if info.fingerprint and info.kind else None


class OriginalFile(NamedTuple):
    path: Path
    name: str
    stat: os.stat_result
    etag: str


def original_file(conn, file_id: int, access: Access = OWNER) -> OriginalFile:
    """校验已登记文件的归属、连通性、路径安全与一致性，返回可安全流式读取的原文件信息。"""
    r = conn.execute(
        """SELECT f.id, f.folder_id, f.rel_path, f.name, f.size, f.mtime, d.path AS folder_path,
                  fs.status AS folder_status
           FROM files f
           JOIN u.folders d ON d.id=f.folder_id AND d.removed_at IS NULL
           LEFT JOIN folder_state fs ON fs.folder_id=f.folder_id
           WHERE f.id=?""", (file_id,)).fetchone()
    if r is None or not access.can_see_folder(r["folder_id"]):
        raise ApiError("not_found", f"没有编号 {file_id} 的文件", 404, {"file_id": file_id})
    rel = r["rel_path"]
    if not rel or "\x00" in rel or "\\" in rel or rel.startswith("/"):
        raise ApiError("path_not_allowed", "不能读取照片文件夹以外的文件", 403)
    parts = rel.split("/")
    if any(p in ("", ".", "..") or PureWindowsPath(p).drive for p in parts):
        raise ApiError("path_not_allowed", "不能读取照片文件夹以外的文件", 403)
    root = Path(r["folder_path"])
    if r["folder_status"] == "offline" or not root.is_dir():
        raise ApiError("folder_offline", "照片所在的文件夹没有连上，请先连接磁盘或重新挂载", 503)
    try:
        root_real = root.resolve(strict=True)
    except OSError as exc:
        raise ApiError("folder_offline", "照片所在的文件夹没有连上，请先连接磁盘或重新挂载", 503) from exc
    # 扫描从不跟随符号链接，这里逐段拦截任何符号链接和跳出目录的路径
    cur = root_real
    for part in parts:
        cur = cur / part
        try:
            st = os.lstat(cur)
        except (FileNotFoundError, NotADirectoryError) as exc:
            raise ApiError("file_missing", "找不到这个原文件，它可能已被移动或删除，请先重新扫描文件夹", 404) from exc
        except OSError as exc:
            raise ApiError("folder_offline", "照片所在的文件夹暂时读不到，请检查磁盘连接", 503) from exc
        if stat.S_ISLNK(st.st_mode):
            raise ApiError("path_not_allowed", "不能读取照片文件夹以外的文件", 403)
    try:
        resolved = cur.resolve(strict=True)
    except OSError as exc:
        raise ApiError("file_missing", "找不到这个原文件，它可能已被移动或删除，请先重新扫描文件夹", 404) from exc
    if not resolved.is_relative_to(root_real):
        raise ApiError("path_not_allowed", "不能读取照片文件夹以外的文件", 403)
    if not stat.S_ISREG(st.st_mode):
        raise ApiError("file_missing", "找不到这个原文件，它可能已被移动或删除，请先重新扫描文件夹", 404)
    if st.st_size != r["size"] or abs(st.st_mtime - r["mtime"]) > 0.001:
        raise ApiError("file_changed", "这个原文件已被改动，请先重新扫描文件夹再下载", 409)
    # 固定按文件编号、大小和纳秒修改时间生成强 ETag，避免 identify 算完指纹后 ETag 突变打断续传
    etag = f'"{r["id"]}-{st.st_size}-{st.st_mtime_ns}"'
    return OriginalFile(resolved, r["name"], st, etag)


def original_files(conn, photo_ids: list[int], access: Access = OWNER) -> tuple[list[OriginalFile], list[tuple[str, str]]]:
    """几张照片的全部原文件（相机自带的小视频和缩略图不算），以及拿不到的文件和原因。一个都拿不到时按第一个的原因报错。"""
    access.need_photos(conn, photo_ids)
    rows = {}
    for r in conn.execute(f"""SELECT id, photo_id, name FROM files WHERE photo_id IN ({','.join('?' * len(photo_ids))})
                              AND kind NOT IN ('proxy','thumb') ORDER BY role='derivative', role<>'primary', rel_path""", photo_ids):
        rows.setdefault(r["photo_id"], []).append(r)
    for pid in photo_ids:
        if pid not in rows:
            raise ApiError("not_found", f"没有编号 {pid} 的照片", 404, {"photo_id": pid})
    found, missing, first = [], [], None
    for r in (r for pid in photo_ids for r in rows[pid]):
        try:
            found.append(original_file(conn, r["id"], access))
        except ApiError as exc:
            first = first or exc
            missing.append((r["name"], exc.message))
    if not found:
        raise first
    return found, missing


def adjusted_source(conn, photo_id: int, access: Access = OWNER) -> tuple[OriginalFile, str, str, dict]:
    """下载自动修图要用的东西：RAW 文件、它在照片文件夹里的位置、指纹和存着的参数。"""
    r = conn.execute(f"SELECT p.folder_id, rf.id AS file_id, rf.rel_path, rc.fingerprint, a.recipe, {AUTO_ADJUST} AS auto_adjust FROM photos p{ADJUSTED} WHERE p.id=?", (photo_id,)).fetchone()
    if r is None or not access.can_see_folder(r["folder_id"]):
        raise ApiError("not_found", f"没有编号 {photo_id} 的照片", 404, {"photo_id": photo_id})
    if r["recipe"] is None or not r["auto_adjust"]:
        raise ApiError("not_ready", "这张照片没有自动修图的结果", 404, {"photo_id": photo_id})
    return original_file(conn, r["file_id"], access), r["rel_path"], r["fingerprint"], json.loads(r["recipe"])


def video_file(conn, photo_id: int, part: int = 0, source: str | None = None, access: Access = OWNER) -> tuple[OriginalFile, str]:
    """为 GET /photos/{id}/video?part=N 选出播放文件；source=original 直接返回 MP4/MOV 原片，默认优先小副本其次可直播原片。"""
    if part < 0:
        raise bad("part", "应为不小于 0 的整数")
    if source not in (None, "", "original"):
        raise bad("source", "只能为 original")
    row = conn.execute("SELECT is_video, folder_id FROM photos WHERE id=?", (photo_id,)).fetchone()
    if row is None or not access.can_see_folder(row["folder_id"]):
        raise ApiError("not_found", f"没有编号 {photo_id} 的照片", 404, {"photo_id": photo_id})
    if not row["is_video"]:
        raise ApiError("not_playable", "这不是视频，无法播放", 404, {"photo_id": photo_id})
    rows = conn.execute(
        """SELECT f.id AS file_id, f.rel_path, f.kind, f.role, v.duration_s, v.playable, c.fingerprint
           FROM files f LEFT JOIN videos v ON v.content_id=f.content_id LEFT JOIN contents c ON c.id=f.content_id
           WHERE f.photo_id=? AND f.kind IN ('video', 'proxy')
           ORDER BY f.role<>'primary', f.rel_path""", (photo_id,),
    ).fetchall()
    segments = [r for r in rows if r["kind"] == "video"]
    proxies = [r for r in rows if r["kind"] == "proxy"]
    if part >= len(segments):
        raise ApiError("not_playable", "没有这一段视频", 404, {"photo_id": photo_id, "part": part})
    if source == "original":
        seg = segments[part]
        if scan.split_name(seg["rel_path"])[3] not in ("mp4", "mov"):
            raise ApiError("not_playable", "这个视频太大或格式特殊，浏览器放不了，可以下载原文件", 404, {"photo_id": photo_id, "part": part})
        chosen = seg
    else:
        chosen = _pick_playable(segments[part], proxies, len(segments))
        if chosen is None and (made := small.ready(small.root_of(conn), segments[part]["fingerprint"])):
            # 后台生成好的小视频：路径和权限已经按原视频查过，看不到原视频的走不到这里
            st = made.stat()
            name = scan.split_name(segments[part]["rel_path"])[2] + ".mp4"
            return OriginalFile(made, name, st, f'"small-{made.stem}-{st.st_size}-{st.st_mtime_ns}"'), "video/mp4"
        if chosen is None:
            raise ApiError("not_playable", "这个视频太大或格式特殊，浏览器放不了，可以下载原文件", 404, {"photo_id": photo_id, "part": part})
    found = original_file(conn, chosen["file_id"])
    ext = scan.split_name(found.name)[3]
    if chosen["kind"] == "proxy" or ext in ("mp4", "m4v", "lrf", "lrv"):
        media_type = "video/mp4"
    elif ext == "mov":
        media_type = "video/quicktime"
    else:
        media_type = mimetypes.guess_type(found.name)[0] or "video/mp4"
    return found, media_type


def contact_sheet(store, photo_ids: list[int], cell: int = 256) -> bytes:
    """把多张小图拼成一张带编号的图，编号即照片编号。给 MCP 用。"""
    photo_ids = photo_ids[:30]
    cols = 4 if len(photo_ids) <= 8 else 6
    sheet = Image.new("RGB", (cols * cell, max(1, math.ceil(len(photo_ids) / cols)) * cell), (24, 24, 24))
    draw, font = ImageDraw.Draw(sheet), ImageFont.load_default(size=20)
    for i, pid in enumerate(photo_ids):
        x, y = (i % cols) * cell, (i // cols) * cell
        try:
            found = read_image(store, pid, "thumb")
            if found is not None:
                with Image.open(io.BytesIO(found[1])) as im:
                    im.thumbnail((cell - 6, cell - 6))
                    sheet.paste(im, (x + (cell - im.width) // 2, y + (cell - im.height) // 2))
        except (ApiError, OSError):
            pass  # 缺图的格子只留编号
        box = draw.textbbox((x + 4, y + 4), f"#{pid}", font=font)
        draw.rectangle((box[0] - 3, box[1] - 2, box[2] + 3, box[3] + 2), fill=(0, 0, 0))
        draw.text((x + 4, y + 4), f"#{pid}", fill=(255, 220, 0), font=font)
    buf = io.BytesIO()
    sheet.save(buf, "JPEG", quality=82)
    return buf.getvalue()
