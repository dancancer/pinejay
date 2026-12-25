"""读取拍摄参数。装了 exiftool 就用它（认得的相机和格式最全），没有就用自带的 exifread 读常见字段。"""
import json
import logging
import os
import re
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import scan, settings, video
from .scan import RAW_EXT, first_guess, valid_datetime
from .store import ONLINE, clear_error, record_error, retryable

log = logging.getLogger(__name__)

VIDEO_BATCH_SECONDS = 20.0
VIDEO_WORKERS = 2

# 末尾带 # 的标签取数值形式，其余取可读文本
TAGS = [
    "Make", "Model", "LensModel", "LensID", "LensType", "Lens",
    "SubSecDateTimeOriginal", "DateTimeOriginal", "CreateDate", "OffsetTimeOriginal",
    # ISO 取文本：宾得等厂商私有字段的数值形式是编码（如 8 表示 ISO 200），文本形式才是真实感光度
    "FNumber#", "ExposureTime#", "ISO", "FocalLength#", "FocalLengthIn35mmFormat#", "ExposureCompensation#",
    "ImageWidth#", "ImageHeight#", "ExifImageWidth#", "ExifImageHeight#", "Orientation#",
    "Composite:GPSLatitude#", "Composite:GPSLongitude#", "Composite:GPSAltitude#", "Composite:GPSDateTime",
    "WhiteBalance", "Flash",
    # 画面风格：富士胶片模拟 / 索尼创意风格 / 宾得色调 / 适马色彩模式（宾得 PictureMode 是曝光模式，不能用）
    "FilmMode", "CreativeStyle", "ImageTone", "ColorMode", "Rating#",
    # 苹果实况照片配对编号
    "ContentIdentifier",
]

BAD_LENS = re.compile(r"^(unknown|----|-+|0|n/a|none|\(?unknown.*)$", re.IGNORECASE)
# 富士用拜耳传感器的机型，其余 RAF 视为 X-Trans
FUJI_BAYER = re.compile(r"GFX|X-A\d|X-T100|X-T200|XF10|^X100$|FinePix", re.IGNORECASE)


class ExifTool:
    """常驻进程，省去每批照片重新启动的时间。只传读取用的参数。"""

    def __init__(self, exe: str):
        self.proc = subprocess.Popen(
            [exe, "-stay_open", "True", "-@", "-", "-common_args", "-json", "-fast", "-charset", "filename=utf8"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.lock = threading.Lock()

    def metadata(self, paths: list[str]) -> list[dict]:
        # 参数按行传递，文件名里带换行就可能被当成别的参数（包括会改写文件的参数），调用方要先挑出来
        assert not any("\n" in p or "\r" in p for p in paths)
        with self.lock:
            self.proc.stdin.write(("\n".join([f"-{t}" for t in TAGS] + paths) + "\n-execute\n").encode("utf-8"))
            self.proc.stdin.flush()
            buf, fd = bytearray(), self.proc.stdout.fileno()
            while not buf.rstrip(b"\r\n").endswith(b"{ready}"):
                chunk = os.read(fd, 65536)
                if not chunk:
                    raise RuntimeError("exiftool 进程意外退出")
                buf.extend(chunk)
        out = bytes(buf).rstrip(b"\r\n")[: -len(b"{ready}")].strip()
        return json.loads(out) if out else []

    def close(self) -> None:
        try:
            self.proc.stdin.write(b"-stay_open\nFalse\n")
            self.proc.stdin.flush()
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()


def read_basic(path) -> dict:
    """不依赖外部程序的读法，结果的字段名与 exiftool 一致。"""
    import exifread
    from exifread.utils import get_gps_coords
    from PIL import Image

    with open(path, "rb") as f:
        try:
            tags = exifread.process_file(f, details=False)
        except Exception as exc:  # 截图、扫描件等没有拍摄信息的，或格式不认识
            log.debug("读不出拍摄信息 %s: %s", path, exc)
            tags = {}

    def raw(name):
        tag = tags.get(name)
        if tag is None:
            return None
        v = tag.values
        return v[0] if isinstance(v, (list, tuple)) and v else v or None

    def number(name):
        v = raw(name)
        try:
            return None if v is None else float(v)
        except (TypeError, ValueError, ZeroDivisionError):
            return None

    out = {
        "Make": raw("Image Make"), "Model": raw("Image Model"), "LensModel": raw("EXIF LensModel"),
        "DateTimeOriginal": raw("EXIF DateTimeOriginal"), "CreateDate": raw("EXIF DateTimeDigitized"),
        "OffsetTimeOriginal": raw("EXIF OffsetTimeOriginal"),
        "FNumber": number("EXIF FNumber"), "ExposureTime": number("EXIF ExposureTime"),
        "ISO": number("EXIF ISOSpeedRatings"), "FocalLength": number("EXIF FocalLength"),
        "FocalLengthIn35mmFormat": number("EXIF FocalLengthIn35mmFilm"),
        "ExposureCompensation": number("EXIF ExposureBiasValue"), "Orientation": number("Image Orientation"),
        "ExifImageWidth": number("EXIF ExifImageWidth"), "ExifImageHeight": number("EXIF ExifImageLength"),
        "Rating": number("Image Rating"),
    }
    for key, name in (("Flash", "EXIF Flash"), ("WhiteBalance", "EXIF WhiteBalance")):
        out[key] = str(tags[name].printable) if name in tags else None
    try:
        coords = get_gps_coords(tags)
    except Exception:
        coords = ()
    if coords:
        out["GPSLatitude"], out["GPSLongitude"] = coords
    if "GPS GPSDate" in tags and "GPS GPSTimeStamp" in tags:
        try:
            clock = ":".join(f"{int(float(x)):02d}" for x in tags["GPS GPSTimeStamp"].values)
            out["GPSDateTime"] = f"{raw_text(tags['GPS GPSDate'])} {clock}Z"
        except (TypeError, ValueError, ZeroDivisionError):
            pass
    if not out["ExifImageWidth"] and path.suffix[1:].lower() not in RAW_EXT:
        try:
            with Image.open(path) as im:
                out["ImageWidth"], out["ImageHeight"] = im.size
        except Exception as exc:  # 打不开的图在生成预览时会报错，这里不重复记
            log.debug("读不出尺寸 %s: %s", path, exc)
    ext = path.suffix[1:].lower()
    out["ContentIdentifier"] = (video.read_apple_content_id(path) or "") if ext in video.LIVE_PHOTO_EXT else ""
    return out


def raw_text(tag) -> str:
    return str(tag.values if isinstance(tag.values, str) else tag.printable).strip()


def _num(v):
    if isinstance(v, (int, float)):
        return v
    try:
        return float(str(v).split()[0])
    except (ValueError, IndexError):
        return None


def _text(v):
    if v is None:
        return None
    s = str(v).replace("\x00", "").strip()
    return None if not s or s.lower() in ("n/a", "unknown", "none") else s


def parse_datetime(v) -> str | None:
    m = re.match(r"(\d{4}):(\d{2}):(\d{2})[ T](\d{2}):(\d{2}):(\d{2})", _text(v) or "")
    return valid_datetime(*m.groups()) if m else None


def sensor_type(ext: str, model: str | None) -> str | None:
    if ext == "x3f":
        return "foveon"
    if ext == "raf":
        return "bayer" if model and FUJI_BAYER.search(model) else "xtrans"
    return "bayer" if ext in RAW_EXT else None


def extract(rec: dict, ext: str, rel_dir: str, mtime: float) -> dict:
    """把一条记录整理成 meta 表的列。"""
    camera = next((t for k in ("SubSecDateTimeOriginal", "DateTimeOriginal", "CreateDate") if (t := parse_datetime(rec.get(k)))), None)
    if camera:
        taken, src = camera, "camera"
    else:
        taken, src = first_guess(rel_dir, mtime)
    lens = next((v for k in ("LensModel", "LensID", "LensType", "Lens") if (v := _text(rec.get(k))) and not BAD_LENS.match(v)), None)
    model = _text(rec.get("Model"))
    integer = lambda key: None if _num(rec.get(key)) is None else int(_num(rec.get(key)))
    lat, lon = _num(rec.get("GPSLatitude")), _num(rec.get("GPSLongitude"))
    # 有的相机没定位时写 0,0
    if lat is None or lon is None or abs(lat) + abs(lon) < 0.02 or abs(lat) > 90 or abs(lon) > 180:
        lat = lon = None
    return {
        "auto_at": taken, "auto_src": src, "camera_at": camera,
        "utc_offset": _text(rec.get("OffsetTimeOriginal")), "gps_time": _text(rec.get("GPSDateTime")),
        "make": _text(rec.get("Make")), "model": model, "lens": lens,
        "focal_mm": _num(rec.get("FocalLength")), "focal35_mm": _num(rec.get("FocalLengthIn35mmFormat")) or None,
        "fnumber": _num(rec.get("FNumber")) or None, "exposure_s": _num(rec.get("ExposureTime")) or None,
        "iso": integer("ISO") or None, "ev_comp": _num(rec.get("ExposureCompensation")),
        "width": integer("ExifImageWidth") or integer("ImageWidth"),
        "height": integer("ExifImageHeight") or integer("ImageHeight"),
        "orientation": integer("Orientation") or 1,
        "gps_lat": lat, "gps_lon": lon, "gps_alt": _num(rec.get("GPSAltitude")),
        "sensor": sensor_type(ext, model),
        "picture_style": next((v for k in ("FilmMode", "CreativeStyle", "ImageTone", "ColorMode") if (v := _text(rec.get(k)))), None),
        "flash": _text(rec.get("Flash")), "white_balance": _text(rec.get("WhiteBalance")), "rating": integer("Rating"),
        "apple_id": _text(rec.get("ContentIdentifier")) or "",
    }


COLUMNS = list(extract({}, "jpg", "", 0))


class Reader:
    """一轮整理期间共用的读取器；exiftool 进程用到时才启动。"""

    def __init__(self, exiftool: str | None, workers: int = 4):
        self.exe, self.workers = exiftool, workers
        self._tools: list[ExifTool] = []

    def read(self, paths: list) -> list[dict]:
        """逐个返回记录，读不了的返回 {"Error": 原因}。"""
        if self.exe and not self._tools:
            self._tools = [ExifTool(self.exe) for _ in range(self.workers)]
        chunks = [list(range(i, len(paths), self.workers)) for i in range(min(self.workers, len(paths)))]
        out: list[dict] = [{}] * len(paths)

        def work(n: int) -> None:
            simple = [i for i in chunks[n] if self._tools and not set("\r\n") & set(str(paths[i]))]
            if simple:
                try:
                    found = {r.get("SourceFile"): r for r in self._tools[n].metadata([paths[i].as_posix() for i in simple])}
                    for i in simple:
                        out[i] = found.get(paths[i].as_posix()) or {"Error": "exiftool 没有返回结果"}
                except (OSError, RuntimeError, ValueError) as exc:
                    # 某个文件让它崩了：这一批改用自带的读法，进程重新启动
                    log.warning("exiftool 出错，改用简单读法：%s", exc)
                    self._tools[n].close()
                    self._tools[n] = ExifTool(self.exe)
                    simple = []
            for i in set(chunks[n]) - set(simple):
                try:
                    out[i] = read_basic(paths[i])
                    if not self.exe:  # 有 exiftool 却读不了的文件不标记，免得每轮都重读
                        out[i]["Reader"] = "basic"
                except OSError as exc:
                    out[i] = {"Error": f"{type(exc).__name__}: {exc.strerror}"}

        with ThreadPoolExecutor(self.workers) as ex:
            list(ex.map(work, range(len(chunks))))
        return out

    def close(self) -> None:
        for t in self._tools:
            t.close()
        self._tools = []


# 后来装上了 exiftool 时，之前用简单读法读的重读一遍，补全镜头和冷门格式。
# 旧库已读过的照片，只给同目录存在同名 MOV 的补读一次苹果实况编号（apple_id 从 NULL 变为具体值或空串）。
# 内容没变但修改时间变了时重读一次很便宜；反过来，只看内容可能漏掉采样范围之外的小改动
SIG = "(f.content_id || ':' || CAST(f.mtime AS INTEGER))"
# 视频的签名把名下所有文件（原片、分段、小副本、字幕、缩略图）的内容编号和修改时间都算进去；
# 后来分批拷入小副本、字幕或下一段时签名变化，自动补读新文件而不重读已读过的原片
VIDEO_SIG = "(f.content_id || ':' || COALESCE((SELECT GROUP_CONCAT(vf.kind || ':' || COALESCE(vf.content_id, 0) || ':' || CAST(vf.mtime AS INTEGER), ',') FROM files vf WHERE vf.photo_id=p.id), ''))"
NEED_APPLE_ID = """(p.is_video=0 AND m.apple_id IS NULL AND EXISTS (
    SELECT 1 FROM photos v WHERE v.folder_id=p.folder_id AND v.dir=p.dir
      AND v.is_video=1 AND lower(v.stem)=p.stem || '.mov'))"""
PENDING = f"""SELECT p.id, d.path AS root, f.rel_path, f.ext, f.dir, f.mtime, f.content_id,
                     m.sig AS old_sig, m.auto_at AS old_auto_at, m.auto_src AS old_auto_src, {SIG} AS sig
              FROM photos p JOIN files f ON f.id=p.meta_file_id LEFT JOIN meta m ON m.photo_id=p.id {ONLINE}
              WHERE f.content_id IS NOT NULL AND (m.sig IS NULL OR m.sig <> {SIG} OR (m.reader='basic' AND :exiftool) OR {NEED_APPLE_ID})
                AND {retryable('meta')}"""
VIDEO_PENDING = f"""SELECT p.id, d.path AS root, f.rel_path, f.ext, f.dir, f.mtime, f.content_id,
                           m.sig AS old_sig, m.auto_at AS old_auto_at, m.auto_src AS old_auto_src, {VIDEO_SIG} AS sig
                    FROM photos p JOIN files f ON f.id=p.meta_file_id LEFT JOIN meta m ON m.photo_id=p.id {ONLINE}
                    WHERE p.is_video=1 AND f.content_id IS NOT NULL AND (m.sig IS NULL OR m.sig <> {VIDEO_SIG})
                      AND NOT EXISTS (SELECT 1 FROM files vf WHERE vf.photo_id=p.id AND vf.kind IN ('video','proxy') AND vf.content_id IS NULL)
                      AND {retryable('meta')}"""
VIDEO_ITEM_TIMEOUT = 20.0


def _video_row(cid: int, info: dict) -> tuple:
    return (
        cid, info.get("duration"), info.get("width"), info.get("height"), info.get("fps"),
        info.get("codec"), info.get("audio_codec"), info.get("hdr"), info.get("log_profile"),
        info.get("bitrate"), int(bool(info.get("direct_play"))), info.get("content_identifier"),
    )


def _meta_from_video(info: dict, rel_dir: str, mtime: float) -> tuple[dict, str]:
    taken = info.get("taken") or {}
    if taken.get("at"):
        auto_at, auto_src = taken["at"], taken["source"]
        camera_at = taken["at"]
        # 只有相机明确写了时区（非推测）才记 utc_offset，否则 clock 会把它当成已带时区而不让校正
        utc_offset = None if taken.get("inferred") else taken.get("utc_offset")
        reader = "video_zone" if taken.get("inferred") else "video"
    else:
        auto_at, auto_src = first_guess(rel_dir, mtime)
        camera_at, utc_offset, reader = None, None, "video"
    place = info.get("place") or {}
    row = dict.fromkeys(COLUMNS, None)
    row.update(
        auto_at=auto_at, auto_src=auto_src, camera_at=camera_at, utc_offset=utc_offset,
        make=_text(info.get("make")), model=_text(info.get("model")),
        width=info.get("width"), height=info.get("height"), orientation=1,
        gps_lat=place.get("lat"), gps_lon=place.get("lon"), gps_alt=place.get("alt"),
        apple_id=info.get("content_identifier") or "",
    )
    return row, reader


def _sidecar_patch(sony_xml: dict | None, dji_srt: dict | None, home_tz: str | None) -> dict:
    """原片已经读过、后来新拷进 .SRT / *M01.XML 时，只解析附属文本补齐时间、地点、机型与色彩曲线。"""
    meta_updates: dict = {}
    video_updates: dict = {}
    taken = video.resolve_taken_time("", sony_xml=sony_xml, dji_srt=dji_srt, timezone=home_tz)
    if taken.get("at"):
        meta_updates["auto_at"] = taken["at"]
        meta_updates["auto_src"] = taken["source"]
        meta_updates["camera_at"] = taken["at"]
        meta_updates["utc_offset"] = None if taken.get("inferred") else taken.get("utc_offset")
        meta_updates["reader"] = "video_zone" if taken.get("inferred") else "video"
    if place := (dji_srt or {}).get("place"):
        meta_updates["gps_lat"] = place.get("lat")
        meta_updates["gps_lon"] = place.get("lon")
        meta_updates["gps_alt"] = place.get("alt")
    if make := _text((sony_xml or {}).get("make")):
        meta_updates["make"] = make
    if model := _text((sony_xml or {}).get("model")):
        meta_updates["model"] = model
    if hdr := ((sony_xml or {}).get("hdr") or (dji_srt or {}).get("hdr")):
        video_updates["hdr"] = hdr
    if log_profile := ((sony_xml or {}).get("log_profile") or (dji_srt or {}).get("log_profile")):
        video_updates["log"] = log_profile
    return {"meta": meta_updates, "video": video_updates}


def _run_videos(ctx, limit: int, *, deadline: float | None = None, yield_check=None) -> int:
    if not scan.has_ffmpeg(ctx.cfg):
        return 0
    conn = ctx.store.conn
    todo = conn.execute(
        VIDEO_PENDING + " ORDER BY p.taken_at DESC, p.id DESC LIMIT :limit",
        {"since": ctx.since, "limit": limit},
    ).fetchall()
    if not todo:
        return 0
    tools = video.Tools(ctx.cfg.ffmpeg, ctx.cfg.ffprobe, "config", "ready", ())
    home_tz = settings.load(conn).home_timezone or None
    pids = [r["id"] for r in todo]
    marks = ",".join("?" * len(pids))
    all_vfiles = conn.execute(
        f"""SELECT f.photo_id, f.id, f.rel_path, f.ext, f.kind, f.role, f.content_id
            FROM files f WHERE f.photo_id IN ({marks}) AND f.kind IN ('video','proxy','sidecar')
            ORDER BY f.photo_id, f.role<>'primary', f.rel_path""", pids,
    ).fetchall()
    by_photo: dict[int, list] = {}
    sidecars_by_photo: dict[int, list] = {}
    all_cids = {r["content_id"] for r in todo if r["content_id"] is not None}
    for vf in all_vfiles:
        if vf["kind"] == "sidecar":
            sidecars_by_photo.setdefault(vf["photo_id"], []).append(vf)
        else:
            by_photo.setdefault(vf["photo_id"], []).append(vf)
            if vf["content_id"] is not None:
                all_cids.add(vf["content_id"])
    known_cids = set()
    if all_cids:
        cm = ",".join("?" * len(all_cids))
        known_cids = {r[0] for r in conn.execute(f"SELECT content_id FROM videos WHERE content_id IN ({cm})", list(all_cids))}

    batch_deadline = deadline if deadline is not None else time.monotonic() + VIDEO_BATCH_SECONDS
    paused = lambda: ctx.stopped() or bool(yield_check and yield_check())
    done = 0

    def probe_one(it):
        try:
            end = time.monotonic() + VIDEO_ITEM_TIMEOUT

            def left() -> float:
                if paused():
                    raise video.VideoError("stopped", "已停止")
                rem = end - time.monotonic()
                if rem <= 0:
                    raise video.VideoError("timeout", f"命令超时（超过 {int(VIDEO_ITEM_TIMEOUT)} 秒）")
                return rem

            primary_path = Path(it["root"], it["rel_path"])
            reuse_primary = it["old_sig"] is not None and it["content_id"] in known_cids
            info = None
            patch = None
            if not reuse_primary:
                info = video.probe(primary_path, tools=tools, timezone=home_tz, timeout=left(), stop=paused)
            else:
                # 原片已读过：不再重读原片，仅在名下有附属文本时补全时间/地点/机型
                sidecars = sidecars_by_photo.get(it["id"], ())
                if sidecars:
                    sony_xml = dji_srt = None
                    for sf in sidecars:
                        sp = Path(it["root"], sf["rel_path"])
                        if sf["ext"] == "xml" and sony_xml is None:
                            sony_xml = video.parse_sony_xml(sp) or None
                        elif sf["ext"] == "srt" and dji_srt is None:
                            dji_srt = video.parse_dji_srt(sp) or None
                    if sony_xml or dji_srt:
                        patch = _sidecar_patch(sony_xml, dji_srt, home_tz)

            extra_rows = []
            for vf in by_photo.get(it["id"], ()):
                cid = vf["content_id"]
                if cid is None or cid == it["content_id"] or cid in known_cids:
                    continue
                if paused():
                    return it, None, [], None, video.VideoError("stopped", "已停止")
                try:
                    sub = video.probe(Path(it["root"], vf["rel_path"]), tools=tools, timezone=home_tz, timeout=left(), stop=paused)
                    extra_rows.append(_video_row(cid, sub))
                except video.VideoError as exc:
                    if exc.code == "stopped":
                        return it, None, [], None, exc
                    log.warning("读取视频附属文件信息失败 %s: %s", vf["rel_path"], exc.message)
                except Exception as exc:
                    log.warning("读取视频附属文件信息失败 %s: %s", vf["rel_path"], exc)
            return it, info, extra_rows, patch, None
        except video.VideoError as exc:
            return it, None, [], None, exc
        except Exception as exc:
            return it, None, [], None, video.VideoError("probe_failed", f"{type(exc).__name__}: {exc}")

    it_iter = iter(todo)
    with ThreadPoolExecutor(max_workers=VIDEO_WORKERS) as ex:
        inflight: dict = {}
        for _ in range(VIDEO_WORKERS):
            nxt = next(it_iter, None)
            if nxt is None or paused() or time.monotonic() >= batch_deadline:
                break
            inflight[ex.submit(probe_one, nxt)] = nxt
        while inflight:
            for fut in as_completed(list(inflight)):
                submitted = inflight.pop(fut)
                try:
                    it, info, extra_rows, patch, err = fut.result()
                except Exception as exc:
                    it, info, extra_rows, patch, err = submitted, None, [], None, video.VideoError("probe_failed", f"{type(exc).__name__}: {exc}")
                try:
                    if err is not None:
                        if err.code != "stopped":
                            with ctx.store.tx() as c:
                                record_error(c, it["id"], "meta", err.message)
                            done += 1
                    elif info is not None:
                        row, reader = _meta_from_video(info, it["dir"], it["mtime"])
                        old_cid = (it["old_sig"] or "").partition(":")[0]
                        if row["auto_src"] == "file" and it["old_auto_src"] == "file" and it["old_auto_at"] and old_cid == str(it["content_id"]):
                            row["auto_at"] = it["old_auto_at"]
                        vrows = [_video_row(it["content_id"], info), *extra_rows]
                        for vr in vrows:
                            known_cids.add(vr[0])
                        with ctx.store.derive_lock, ctx.store.tx() as c:
                            c.executemany(
                                """INSERT OR REPLACE INTO videos(content_id, duration_s, width, height, fps, codec, audio, hdr, log, bitrate, playable, apple_id)
                                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", vrows)
                            c.execute(f"INSERT OR REPLACE INTO meta(photo_id, sig, reader, {', '.join(COLUMNS)}) "
                                      f"SELECT id, ?, ?, {', '.join('?' * len(COLUMNS))} FROM photos WHERE id=?",
                                      [it["sig"], reader, *(row[k] for k in COLUMNS), it["id"]])
                            c.execute("UPDATE photos SET taken_at=?, taken_src=? WHERE id=? AND taken_src<>'manual'",
                                      (row["auto_at"], row["auto_src"], it["id"]))
                            clear_error(c, it["id"], "meta")
                        done += 1
                    else:
                        for vr in extra_rows:
                            known_cids.add(vr[0])
                        with ctx.store.derive_lock, ctx.store.tx() as c:
                            if extra_rows:
                                c.executemany(
                                    """INSERT OR REPLACE INTO videos(content_id, duration_s, width, height, fps, codec, audio, hdr, log, bitrate, playable, apple_id)
                                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", extra_rows)
                            m_up = dict((patch or {}).get("meta") or {})
                            m_up["sig"] = it["sig"]
                            assigns = ", ".join(f"{k}=?" for k in m_up)
                            c.execute(f"UPDATE meta SET {assigns} WHERE photo_id=?", [*m_up.values(), it["id"]])
                            if "auto_at" in m_up and "auto_src" in m_up:
                                c.execute("UPDATE photos SET taken_at=?, taken_src=? WHERE id=? AND taken_src<>'manual'",
                                          (m_up["auto_at"], m_up["auto_src"], it["id"]))
                            for vk, vv in ((patch or {}).get("video") or {}).items():
                                c.execute(f"UPDATE videos SET {vk}=COALESCE({vk}, ?) WHERE content_id=?", (vv, it["content_id"]))
                            clear_error(c, it["id"], "meta")
                        done += 1
                except Exception as exc:
                    log.warning("写入视频拍摄信息失败 photo=%s: %s", it["id"], exc)
                    with ctx.store.tx() as c:
                        record_error(c, it["id"], "meta", f"{type(exc).__name__}: {exc}")
                    done += 1
                if not paused() and time.monotonic() < batch_deadline:
                    nxt = next(it_iter, None)
                    if nxt is not None:
                        inflight[ex.submit(probe_one, nxt)] = nxt
                break
    return done


def run(ctx, limit: int, media: str | None = None, *, deadline: float | None = None, yield_check=None) -> int:
    if media == "video":
        return _run_videos(ctx, limit, deadline=deadline, yield_check=yield_check)
    todo = ctx.store.conn.execute(PENDING + " AND p.is_video=0 ORDER BY p.taken_at DESC, p.id DESC LIMIT :limit",
                                  {"since": ctx.since, "limit": limit, "exiftool": bool(ctx.reader.exe)}).fetchall()
    if not todo:
        return 0 if media == "photo" else _run_videos(ctx, limit, deadline=deadline, yield_check=yield_check)
    records = ctx.reader.read([Path(r["root"], r["rel_path"]) for r in todo])
    with ctx.store.derive_lock, ctx.store.tx() as c:
        for it, rec in zip(todo, records):
            if rec.get("Error"):
                record_error(c, it["id"], "meta", rec["Error"])
                continue
            row = extract(rec, it["ext"], it["dir"], it["mtime"])
            # 拷贝换盘会改掉文件修改时间；文件内容没变且时间原本取自文件时间时，沿用原来的时间
            old_cid = (it["old_sig"] or "").partition(":")[0]
            if row["auto_src"] == "file" and it["old_auto_src"] == "file" and it["old_auto_at"] and old_cid == str(it["content_id"]):
                row["auto_at"] = it["old_auto_at"]
            c.execute(f"INSERT OR REPLACE INTO meta(photo_id, sig, reader, {', '.join(COLUMNS)}) "
                      f"SELECT id, ?, ?, {', '.join('?' * len(COLUMNS))} FROM photos WHERE id=?",
                      [it["sig"], rec.get("Reader", "exiftool"), *(row[k] for k in COLUMNS), it["id"]])
            # 先用相机时间让照片尽快排到大致正确的位置，时区和时钟校正由 clock 统一处理
            c.execute("UPDATE photos SET taken_at=?, taken_src=? WHERE id=? AND taken_src<>'manual'",
                      (row["auto_at"], row["auto_src"], it["id"]))
            clear_error(c, it["id"], "meta")
    return len(todo)
