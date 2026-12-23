"""读取拍摄参数。装了 exiftool 就用它（认得的相机和格式最全），没有就用自带的 exifread 读常见字段。"""
import json
import logging
import os
import re
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from .scan import RAW_EXT, file_time
from .store import ONLINE, clear_error, record_error, retryable

log = logging.getLogger(__name__)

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
]

BAD_LENS = re.compile(r"^(unknown|----|-+|0|n/a|none|\(?unknown.*)$", re.IGNORECASE)
# 富士用拜耳传感器的机型，其余 RAF 视为 X-Trans
FUJI_BAYER = re.compile(r"GFX|X-A\d|X-T100|X-T200|XF10|^X100$|FinePix", re.IGNORECASE)
DATE_DIR = re.compile(r"(?<!\d)(\d{4})[-_.]?(\d{2})[-_.]?(\d{2})(?!\d)")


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


def _datetime(y, mo, d, h=0, mi=0, s=0) -> str | None:
    try:
        dt = datetime(*(int(x) for x in (y, mo, d, h, mi, s)))
    except ValueError:  # 相机写了不存在的日期，如 2 月 30 日
        return None
    return dt.isoformat() if 1990 <= dt.year <= 2100 else None


def parse_datetime(v) -> str | None:
    m = re.match(r"(\d{4}):(\d{2}):(\d{2})[ T](\d{2}):(\d{2}):(\d{2})", _text(v) or "")
    return _datetime(*m.groups()) if m else None


def folder_date(rel_dir: str) -> str | None:
    # 离照片最近的目录优先
    for part in reversed(rel_dir.split("/")):
        for m in DATE_DIR.finditer(part):
            if found := _datetime(*m.groups()):
                return found
    return None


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
    elif found := folder_date(rel_dir):
        taken, src = found, "folder"
    else:
        taken, src = file_time(mtime), "file"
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
# 内容没变但修改时间变了时重读一次很便宜；反过来，只看内容可能漏掉采样范围之外的小改动
SIG = "(f.content_id || ':' || CAST(f.mtime AS INTEGER))"
PENDING = f"""SELECT p.id, d.path AS root, f.rel_path, f.ext, f.dir, f.mtime, {SIG} AS sig
              FROM photos p JOIN files f ON f.id=p.meta_file_id LEFT JOIN meta m ON m.photo_id=p.id {ONLINE}
              WHERE f.content_id IS NOT NULL AND (m.sig IS NULL OR m.sig <> {SIG} OR (m.reader='basic' AND :exiftool))
                AND {retryable('meta')}"""


def run(ctx, limit: int) -> int:
    todo = ctx.store.conn.execute(PENDING + " ORDER BY p.taken_at DESC, p.id DESC LIMIT :limit",
                                  {"since": ctx.since, "limit": limit, "exiftool": bool(ctx.reader.exe)}).fetchall()
    if not todo:
        return 0
    records = ctx.reader.read([Path(r["root"], r["rel_path"]) for r in todo])
    with ctx.store.derive_lock, ctx.store.tx() as c:
        for it, rec in zip(todo, records):
            if rec.get("Error"):
                record_error(c, it["id"], "meta", rec["Error"])
                continue
            row = extract(rec, it["ext"], it["dir"], it["mtime"])
            c.execute(f"INSERT OR REPLACE INTO meta(photo_id, sig, reader, {', '.join(COLUMNS)}) "
                      f"SELECT id, ?, ?, {', '.join('?' * len(COLUMNS))} FROM photos WHERE id=?",
                      [it["sig"], rec.get("Reader", "exiftool"), *(row[k] for k in COLUMNS), it["id"]])
            # 先用相机时间让照片尽快排到大致正确的位置，时区和时钟校正由 clock 统一处理
            c.execute("UPDATE photos SET taken_at=?, taken_src=? WHERE id=? AND taken_src<>'manual'",
                      (row["auto_at"], row["auto_src"], it["id"]))
            clear_error(c, it["id"], "meta")
    return len(todo)
