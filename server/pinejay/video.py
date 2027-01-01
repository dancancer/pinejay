"""读取视频文件信息、拍摄时间、地点、配套文件分组和封面帧。只读，不改动原文件。"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import statistics
import struct
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone as dt_timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from PIL import Image, ImageOps, ImageStat

from .scan import SKIP_PREFIXES, valid_datetime

VIDEO_EXT = {"mp4", "mov", "m4v", "mts", "m2ts", "mkv", "avi", "3gp", "webm", "mxf", "insv"}
PROXY_EXT = {"lrf", "lrv"}
THUMB_EXT = {"thm"}
SIDECAR_EXT = {"srt", "aac", "xml"}
LIVE_PHOTO_EXT = {"heic", "heif", "hif", "jpg", "jpeg"}

# 大疆 4 GB 分段阈值（FAT32/exFAT 常见切分点在 3.6~4.0 GiB）；运动相机短片远小于此
SPLIT_MIN_BYTES = 3_500_000_000
# 浏览器直接播放上限：1080p、H.264 8 位 4:2:0、AAC 或无声、20 Mbps 以内
DIRECT_PLAY_MAX_BITRATE = 20_000_000
DIRECT_PLAY_PIX_FMTS = {"yuv420p", "yuvj420p", "nv12"}
DIRECT_PLAY_FORMATS = {"mp4", "mov", "m4v", "3gp"}
IMAGE_FORMATS = {"image2", "image2pipe", "jpeg_pipe", "png_pipe", "webp_pipe", "tiff_pipe", "bmp_pipe", "gif", "mjpeg", "psd_pipe"}

# 字幕和 Sony XML 可能很大，只读开头 64 KB
SIDECAR_READ_BYTES = 65_536
# AVCHD (.MTS/.M2TS) H.264 SEI user_data_unregistered UUID + "MDPM"
AVCHD_MDPM_MARKER = bytes.fromhex("17ee8c60f84d11d98cd60800200c9a66") + b"MDPM"
# 同时整除 188 和 192（≈282 KB），最多读 16 块（≈4.6 MB）
AVCHD_TS_CHUNK_BYTES = 188 * 192 * 8
AVCHD_TS_MAX_BYTES = AVCHD_TS_CHUNK_BYTES * 16

DJI_SPLIT_RE = re.compile(r"^(dji_\d{4})_(\d{3})$", re.IGNORECASE)
DJI_BASE_RE = re.compile(r"^(dji_\d{4})$", re.IGNORECASE)
GOPRO_MAIN_RE = re.compile(r"^g([xh])(\d{2})(\d{4})$", re.IGNORECASE)
GOPRO_PROXY_RE = re.compile(r"^gl(\d{2})(\d{4})$", re.IGNORECASE)
SONY_XML_RE = re.compile(r"^(.+)m01$", re.IGNORECASE)

DJI_NAME_TIME_RE = re.compile(r"^dji_(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})_\d+_[a-z]$", re.IGNORECASE)
DJI_NAME_TIME2_RE = re.compile(r"^dji_(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})(?:_\d+)?$", re.IGNORECASE)
ACTION_NAME_TIME_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})_\d+$")
VID_NAME_TIME_RE = re.compile(r"^(?:vid|mov|pro_vid|lrv)_(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})(?!\d)", re.IGNORECASE)
VID_COMPACT_TIME_RE = re.compile(r"^vid(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})(?!\d)", re.IGNORECASE)
PIXEL_NAME_TIME_RE = re.compile(r"^pxl_(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})(?:\d{3})?(?!\d)", re.IGNORECASE)
PLAIN_DATE_TIME_RE = re.compile(r"(?<!\d)(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})(?!\d)")
SEQ_FRAME_RE = re.compile(r"^(.+?)(\d{3,6})$")

SRT_TIME_RE = re.compile(r"(\d{4})[-/.](\d{2})[-/.](\d{2})[ T](\d{2}):(\d{2}):(\d{2})")
SRT_LAT_RE = re.compile(r"\[latitude\s*:\s*([+-]?\d+(?:\.\d+)?)\]", re.IGNORECASE)
# 部分大疆固件把 longitude 拼成 longtitude
SRT_LON_RE = re.compile(r"\[longt?itude\s*:\s*([+-]?\d+(?:\.\d+)?)\]", re.IGNORECASE)
SRT_ALT_RE = re.compile(r"(?:\[altitude\s*:\s*|abs_alt\s*:\s*)([+-]?\d+(?:\.\d+)?)", re.IGNORECASE)
SRT_COLOR_RE = re.compile(r"\[color_md\s*:\s*([^\]]+)\]", re.IGNORECASE)
ISO6709_RE = re.compile(r"^([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)?/?$")
LOG_RE = re.compile(r"(d[_-]?log(?:[_-]?m)?|s[_-]?log[23]?|v[_-]?log|c[_-]?log[23]?|f[_-]?log2?|n[_-]?log|apple\s*log|cinelike)", re.IGNORECASE)


class VideoError(RuntimeError):
    """视频读取或抽帧失败。code 固定，message 给人看。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


@dataclass(frozen=True)
class Tools:
    ffmpeg: str | None
    ffprobe: str | None
    source: str
    status: str
    missing: tuple[str, ...]
    message: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def _exe(raw: str | Path | None) -> str | None:
    if not raw:
        return None
    text = str(raw).strip()
    if not text or "\x00" in text:
        return None
    p = Path(text).expanduser()
    if p.is_file() and os.access(p, os.X_OK):
        return str(p.resolve())
    found = shutil.which(text)
    return str(Path(found).resolve()) if found else None


def _in_dir(directory: Path, name: str) -> str | None:
    suffixes = (".exe", "") if sys.platform == "win32" else ("",)
    for suf in suffixes:
        cand = directory / f"{name}{suf}"
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand.resolve())
    return None


def _bundled_dirs(cfg=None, bundled_dir: Path | str | None = None, exiftool: str | None = None, web_dir: Path | None = None) -> list[Path]:
    dirs: list[Path] = []
    if bundled_dir:
        dirs.append(Path(bundled_dir))
    if env_dir := os.environ.get("PINEJAY_FFMPEG_DIR"):
        dirs.append(Path(env_dir))
    et = exiftool or (getattr(cfg, "exiftool", None) if cfg else None)
    if et:
        p = Path(et).resolve()
        if len(p.parents) > 1:
            dirs.append(p.parents[1] / "ffmpeg")
    wd = web_dir or (getattr(cfg, "web_dir", None) if cfg else None)
    if wd:
        dirs.append(Path(wd).resolve().parent / "ffmpeg")
    py = Path(sys.executable).resolve()
    for idx in (0, 1, 2):
        if idx < len(py.parents):
            dirs.append(py.parents[idx] / "ffmpeg")
    seen, out = set(), []
    for d in dirs:
        key = str(d)
        if key not in seen:
            seen.add(key)
            out.append(d)
    return out


def find_tools(cfg=None, *, ffmpeg: str | Path | None = None, ffprobe: str | Path | None = None,
               bundled_dir: str | Path | None = None, exiftool: str | None = None, web_dir: Path | None = None,
               search_path: bool = True) -> Tools:
    """按 配置指定 → 安装包自带目录 → 系统 PATH 查找 ffmpeg 和 ffprobe，不报错。"""
    cfg_ff = ffmpeg or (getattr(cfg, "ffmpeg", None) if cfg else None) or os.environ.get("PINEJAY_FFMPEG")
    cfg_fp = ffprobe or (getattr(cfg, "ffprobe", None) if cfg else None) or os.environ.get("PINEJAY_FFPROBE")
    found: dict[str, tuple[str | None, str | None]] = {"ffmpeg": (None, None), "ffprobe": (None, None)}

    # 1. 配置指定
    for name, raw in (("ffmpeg", cfg_ff), ("ffprobe", cfg_fp)):
        if raw:
            p = Path(str(raw)).expanduser()
            hit = _in_dir(p, name) if p.is_dir() else _exe(raw)
            if hit:
                found[name] = (hit, "config")
    # 只配了一个路径时，先在同一目录里找另一个
    for name, other in (("ffmpeg", "ffprobe"), ("ffprobe", "ffmpeg")):
        if found[name][0] is None and found[other][0] is not None:
            if hit := _in_dir(Path(found[other][0]).parent, name):
                found[name] = (hit, found[other][1])

    # 2. 安装包自带目录
    bdirs = _bundled_dirs(cfg, bundled_dir, exiftool, web_dir)
    for name in ("ffmpeg", "ffprobe"):
        if found[name][0] is None:
            for d in bdirs:
                if hit := _in_dir(d, name):
                    found[name] = (hit, "bundled")
                    break

    # 3. 系统 PATH
    if search_path:
        for name in ("ffmpeg", "ffprobe"):
            if found[name][0] is None:
                if hit := _exe(name):
                    found[name] = (hit, "path")

    ff_path, ff_src = found["ffmpeg"]
    fp_path, fp_src = found["ffprobe"]
    missing = tuple(n for n, p in (("ffmpeg", ff_path), ("ffprobe", fp_path)) if p is None)
    sources = {s for s in (ff_src, fp_src) if s}
    source = "missing" if not sources else next(iter(sources)) if len(sources) == 1 else "mixed"
    if missing:
        return Tools(ff_path, fp_path, source, "missing", missing, f"找不到 {' 和 '.join(missing)}，安装后即可读取视频")
    return Tools(ff_path, fp_path, source, "ready", (), None)


# ---------- 进程执行（带超时强杀） ----------

def _run(cmd: list[str], timeout: float, stop=None) -> tuple[int, bytes, bytes]:
    if stop and stop():
        raise VideoError("stopped", "已停止")
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    deadline = time.monotonic() + timeout
    try:
        while True:
            if stop and stop():
                proc.kill()
                proc.communicate()
                raise VideoError("stopped", "已停止")
            rem = deadline - time.monotonic()
            if rem <= 0:
                proc.kill()
                proc.communicate()
                raise VideoError("timeout", "读取视频超时，文件可能无法访问或已损坏")
            try:
                out, err = proc.communicate(timeout=min(0.2, rem))
                return proc.returncode, out, err
            except subprocess.TimeoutExpired:
                continue
    except BaseException:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()
        raise


# ---------- 附属文件、时间与地点解析（纯 Python，不依赖 ffmpeg） ----------

def _factory_date(iso: str) -> bool:
    """1904、1970、2000-01-01 这类出厂值不算真实拍摄时间。"""
    if not iso or len(iso) < 10:
        return True
    try:
        year = int(iso[:4])
    except ValueError:
        return True
    return year < 1990 or year > 2100 or iso.startswith("2000-01-01")


def _valid_coord(lat: float, lon: float) -> bool:
    if abs(lat) > 90 or abs(lon) > 180:
        return False
    # 0.0, 0.0 是没有定位
    return abs(lat) + abs(lon) >= 0.02


def parse_iso6709(value: str | None) -> dict | None:
    """解析苹果和安卓的 ISO 6709 地点标签，如 +35.0116+135.7681+042.500/。"""
    if not isinstance(value, str):
        return None
    m = ISO6709_RE.match(value.strip())
    if not m:
        return None
    lat, lon = float(m.group(1)), float(m.group(2))
    if not _valid_coord(lat, lon):
        return None
    alt = float(m.group(3)) if m.group(3) else None
    return {"lat": lat, "lon": lon, "alt": alt, "source": "tag"}


def _parse_zoned_iso(raw: str | None) -> tuple[str | None, str | None, bool]:
    """解析 ISO 时间字符串，返回 (当地时间 YYYY-MM-DDTHH:MM:SS, 偏移量如 +08:00 或 None, 是否为 UTC)。"""
    if not isinstance(raw, str) or not raw.strip():
        return None, None, False
    text = raw.split(";")[0].strip()  # 文件里写了两份时间时，ffprobe 9 会用分号连着给出，第一份是视频自身记的
    m = re.match(r"^(\d{4})[-:](\d{2})[-:](\d{2})[ T](\d{2}):(\d{2}):(\d{2})(?:\.\d+)?(Z|[+-]\d{2}:?\d{2})?$", text, re.IGNORECASE)
    if not m:
        return None, None, False
    local = valid_datetime(*m.groups()[:6])
    if not local or _factory_date(local):
        return None, None, False
    tz = m.group(7)
    if not tz:
        return local, None, False
    if tz.upper() == "Z":
        return local, "+00:00", True
    if len(tz) == 5:  # +0800 -> +08:00
        tz = f"{tz[:3]}:{tz[3:]}"
    return local, tz, tz in ("+00:00", "-00:00")


def _read_prefix(source: Path | str, limit: int = SIDECAR_READ_BYTES) -> str:
    if isinstance(source, Path):
        try:
            with open(source, "rb") as f:
                return f.read(limit).decode("utf-8", errors="replace")
        except OSError:
            return ""
    return source[:limit]


def parse_sony_xml(source: Path | str) -> dict:
    """解析索尼附属 XML（如 C0001M01.XML）：拍摄时间（带时区）、机型和 Log 曲线。"""
    text = _read_prefix(source)
    out: dict = {}
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return out
    for elem in root.iter():
        tag = elem.tag.rsplit("}", 1)[-1]
        if tag == "CreationDate" and "taken_at" not in out:
            raw = elem.attrib.get("value") or (elem.text or "").strip()
            local, offset, is_utc = _parse_zoned_iso(raw)
            if local:
                out["taken_at"] = local
                if offset:
                    out["utc_offset"] = offset
                out["is_utc"] = is_utc
        elif tag == "Device":
            if m := elem.attrib.get("manufacturer"):
                out["make"] = m.strip()
            if m := elem.attrib.get("modelName"):
                out["model"] = m.strip()
        elif tag == "Item" and elem.attrib.get("name") == "CaptureGammaEquation":
            val = (elem.attrib.get("value") or "").strip()
            if m := LOG_RE.search(val):
                out["log_profile"] = m.group(1).lower().replace("-", "_")
            elif "hlg" in val.lower():
                out["hdr"] = "hlg"
    return out


def parse_dji_srt(source: Path | str) -> dict:
    """解析大疆 .SRT 开头几十 KB：第一条当地时间、第一个有效定位和色彩模式。"""
    text = _read_prefix(source)
    out: dict = {}
    blocks = re.split(r"\r?\n\s*\r?\n", text.strip())
    for block in blocks:
        if "taken_at" not in out:
            if m := SRT_TIME_RE.search(block):
                dt = valid_datetime(*m.groups())
                if dt and not _factory_date(dt):
                    out["taken_at"] = dt
        if "place" not in out:
            mlat, mlon = SRT_LAT_RE.search(block), SRT_LON_RE.search(block)
            if mlat and mlon:
                lat, lon = float(mlat.group(1)), float(mlon.group(1))
                if _valid_coord(lat, lon):
                    malt = SRT_ALT_RE.search(block)
                    out["place"] = {"lat": lat, "lon": lon, "alt": float(malt.group(1)) if malt else None, "source": "srt"}
        if "color_md" not in out:
            if mc := SRT_COLOR_RE.search(block):
                cm = mc.group(1).strip().lower()
                if cm and cm != "default":
                    out["color_md"] = cm
        if "taken_at" in out and "place" in out and "color_md" in out:
            break
    if cm := out.get("color_md"):
        if m := LOG_RE.search(cm):
            out["log_profile"] = m.group(1).lower().replace("-", "_")
        elif "hlg" in cm:
            out["hdr"] = "hlg"
    return out


def _bcd(b: int) -> int | None:
    hi, lo = b >> 4, b & 0x0F
    return hi * 10 + lo if hi <= 9 and lo <= 9 else None


def _unescape_h264_rbsp(raw: bytes) -> bytes:
    """去掉 H.264 Annex B 的防竞争字节（00 00 03 -> 00 00）。"""
    if b"\x00\x00\x03" not in raw:
        return raw
    out = bytearray()
    i, n = 0, len(raw)
    while i < n:
        if i + 2 < n and raw[i] == 0 and raw[i + 1] == 0 and raw[i + 2] == 3:
            out.extend((0, 0))
            i += 3
        else:
            out.append(raw[i])
            i += 1
    return bytes(out)


def parse_avchd_sei_time(stream: bytes) -> str | None:
    """从连续的 H.264 码流里解析 AVCHD SEI（MDPM）当地时间。标签 0x18 首位时区字节不参与换算。"""
    pos = 0
    while True:
        idx = stream.find(AVCHD_MDPM_MARKER, pos)
        if idx < 0:
            return None
        body_start = idx + len(AVCHD_MDPM_MARKER)
        raw = stream[body_start : body_start + 1 + 255 * 5 + 64]
        if (sc := raw.find(b"\x00\x00\x01")) != -1:
            raw = raw[:sc]
        body = _unescape_h264_rbsp(raw)
        if body:
            count = body[0]
            date_bytes = time_bytes = None
            for i in range(count):
                off = 1 + i * 5
                if off + 5 > len(body):
                    break
                tag, val = body[off], body[off + 1 : off + 5]
                if tag == 0x18:
                    date_bytes = val
                elif tag == 0x19:
                    time_bytes = val
            if date_bytes is not None and time_bytes is not None:
                # 0x18: [tz(忽略), 年前两位, 年后两位, 月]; 0x19: [日, 时, 分, 秒]，全 BCD
                parts = [_bcd(b) for b in (date_bytes[1], date_bytes[2], date_bytes[3],
                                           time_bytes[0], time_bytes[1], time_bytes[2], time_bytes[3])]
                if all(p is not None for p in parts):
                    cc, yy, mo, dd, hh, mi, ss = parts  # type: ignore[misc]
                    dt = valid_datetime(cc * 100 + yy, mo, dd, hh, mi, ss)
                    if dt and not _factory_date(dt):
                        return dt
        pos = body_start


def _detect_ts_layout(buf: bytes) -> tuple[int, int] | None:
    """判断是 192 字节 BDAV/AVCHD（偏移 4 为 0x47）还是 188 字节标准 TS（偏移 0 为 0x47）。"""
    for pkt_size, sync_off in ((192, 4), (188, 0)):
        n_pkts = (len(buf) - sync_off) // pkt_size
        if n_pkts <= 0:
            continue
        checks = min(n_pkts, 8)
        if all(buf[sync_off + i * pkt_size] == 0x47 for i in range(checks)):
            if checks >= 2 or len(buf) < pkt_size * 2:
                return pkt_size, sync_off
    return None


def read_avchd_sei_time(source: Path | bytes, *, max_bytes: int = AVCHD_TS_MAX_BYTES) -> str | None:
    """只读 TS/M2TS 开头几 MB，先拆包还原连续视频码流，再解析 AVCHD SEI 拍摄时间。"""
    def _chunks():
        if isinstance(source, (bytes, bytearray, memoryview)):
            data = bytes(source[:max_bytes])
            for off in range(0, len(data), AVCHD_TS_CHUNK_BYTES):
                yield data[off : off + AVCHD_TS_CHUNK_BYTES]
        else:
            rem = max_bytes
            try:
                with open(source, "rb") as f:
                    while rem > 0:
                        chunk = f.read(min(AVCHD_TS_CHUNK_BYTES, rem))
                        if not chunk:
                            break
                        rem -= len(chunk)
                        yield chunk
            except OSError:
                return

    layout: tuple[int, int] | None = None
    video_pids: set[int] = set()
    es_by_pid: dict[int, bytearray] = {}
    skip_by_pid: dict[int, int] = {}
    scanned_by_pid: dict[int, int] = {}

    for chunk in _chunks():
        if layout is None:
            layout = _detect_ts_layout(chunk)
            if layout is None:
                return None
        pkt_size, sync_off = layout
        n_pkts = (len(chunk) - sync_off) // pkt_size
        for i in range(n_pkts):
            base = i * pkt_size + sync_off
            if chunk[base] != 0x47 or (chunk[base + 1] & 0x80) or (chunk[base + 3] & 0xC0):
                continue
            pusi = (chunk[base + 1] >> 6) & 1
            pid = ((chunk[base + 1] & 0x1F) << 8) | chunk[base + 2]
            if pid in (0x0000, 0x0001, 0x0002, 0x1FFF):
                continue
            afc = (chunk[base + 3] >> 4) & 3
            if afc == 1:
                pos = 4
            elif afc == 3:
                pos = 5 + chunk[base + 4]
            else:
                continue
            if pos >= 188:
                continue
            payload = chunk[base + pos : base + 188]
            if pusi:
                if len(payload) >= 9 and payload[0] == 0 and payload[1] == 0 and payload[2] == 1 and 0xE0 <= payload[3] <= 0xEF:
                    video_pids.add(pid)
                    pes_end = 9 + payload[8]
                    if pes_end <= len(payload):
                        skip_by_pid[pid] = 0
                        es_by_pid.setdefault(pid, bytearray()).extend(payload[pes_end:])
                    else:
                        skip_by_pid[pid] = pes_end - len(payload)
                        es_by_pid.setdefault(pid, bytearray())
                else:
                    skip_by_pid.pop(pid, None)
            elif pid in video_pids:
                if rem_skip := skip_by_pid.get(pid, 0):
                    if rem_skip >= len(payload):
                        skip_by_pid[pid] = rem_skip - len(payload)
                        continue
                    payload = payload[rem_skip:]
                    skip_by_pid[pid] = 0
                es_by_pid[pid].extend(payload)

        for pid, buf in es_by_pid.items():
            start = scanned_by_pid.get(pid, 0)
            if dt := parse_avchd_sei_time(bytes(buf[start:])):
                return dt
            # 保留 2048 字节重叠，防止 MDPM SEI 恰好跨块被截断
            scanned_by_pid[pid] = max(0, len(buf) - 2048)
    return None


def parse_filename_time(name: str) -> tuple[str | None, str | None]:
    """从大疆、运动相机或手机文件名提取拍摄时间，返回 (iso_time, kind)。PXL_ 返回 pixel_utc（世界时）。"""
    stem = Path(name).stem
    for kind, pattern, use_search in (
        ("dji_name", DJI_NAME_TIME_RE, False),
        ("dji_name", DJI_NAME_TIME2_RE, False),
        ("action_name", ACTION_NAME_TIME_RE, False),
        ("action_name", VID_NAME_TIME_RE, False),
        ("phone_name", VID_COMPACT_TIME_RE, False),
        ("pixel_utc", PIXEL_NAME_TIME_RE, False),
        ("phone_name", PLAIN_DATE_TIME_RE, True),
    ):
        m = pattern.search(stem) if use_search else pattern.match(stem)
        if m:
            dt = valid_datetime(*m.groups())
            if dt and not _factory_date(dt):
                return dt, kind
    return None, None


def _utc_to_local(utc_iso: str, place: dict | None, tz_name: str | None) -> tuple[str, str]:
    """把世界时换算成当地时间，返回 (local_iso, utc_offset)。优先用定位，再用用户时区，最后本机时区。"""
    utc_dt = datetime.fromisoformat(utc_iso).replace(tzinfo=dt_timezone.utc)
    if place is not None:
        lat, lon = place["lat"], place["lon"]
        from . import places
        # 中国全境统一东八区，其余按经度推算整点时区
        if places.builtin().lookup(lat, lon)[0] == "中国":
            hours = 8
        else:
            hours = max(-12, min(14, round(lon / 15.0)))
        offset = dt_timezone(timedelta(hours=hours))
        local = utc_dt.astimezone(offset)
        sign = "+" if hours >= 0 else "-"
        return local.replace(tzinfo=None).isoformat(timespec="seconds"), f"{sign}{abs(hours):02d}:00"
    if tz_name:
        try:
            local = utc_dt.astimezone(ZoneInfo(tz_name))
            off = int(local.utcoffset().total_seconds())
            sign = "+" if off >= 0 else "-"
            h, mi = divmod(abs(off) // 60, 60)
            return local.replace(tzinfo=None).isoformat(timespec="seconds"), f"{sign}{h:02d}:{mi:02d}"
        except (ZoneInfoNotFoundError, ValueError):
            pass
    local = utc_dt.astimezone()
    off = int((local.utcoffset() or timedelta()).total_seconds())
    sign = "+" if off >= 0 else "-"
    h, mi = divmod(abs(off) // 60, 60)
    return local.replace(tzinfo=None).isoformat(timespec="seconds"), f"{sign}{h:02d}:{mi:02d}"


def resolve_taken_time(name: str, *, sony_xml: dict | None = None, dji_srt: dict | None = None,
                       avchd_time: str | None = None, tags: dict | None = None, place: dict | None = None,
                       timezone: str | None = None, fmt_names: set[str] | None = None,
                       handlers: list[str] | None = None) -> dict:
    """按可靠程度确定视频拍摄时间，绝不用文件修改时间。"""
    # 1. 索尼 XML
    if sony_xml and sony_xml.get("taken_at"):
        return {"at": sony_xml["taken_at"], "source": "camera", "inferred": False,
                "via": "sony_xml", "utc_offset": sony_xml.get("utc_offset")}
    # 2. 大疆 SRT
    if dji_srt and dji_srt.get("taken_at"):
        return {"at": dji_srt["taken_at"], "source": "camera", "inferred": False,
                "via": "dji_srt", "utc_offset": None}
    # 3. AVCHD (.MTS/.M2TS) H.264 SEI MDPM 当地时间
    if avchd_time:
        return {"at": avchd_time, "source": "camera", "inferred": False,
                "via": "avchd_sei", "utc_offset": None}
    # 4. 大疆 / 运动相机 / 手机文件名（当地时间直接用；PXL_ 是世界时，留到苹果带时区标签之后换算）
    fname_at, fname_kind = parse_filename_time(name)
    if fname_at and fname_kind != "pixel_utc":
        return {"at": fname_at, "source": "camera", "inferred": False,
                "via": fname_kind, "utc_offset": None}
    low = {k.lower(): v for k, v in (tags or {}).items() if isinstance(v, str)}
    # 5. 苹果 QuickTime 带时区的 creationdate
    if qt := low.get("com.apple.quicktime.creationdate"):
        local, offset, _ = _parse_zoned_iso(qt)
        if local:
            return {"at": local, "source": "camera", "inferred": False,
                    "via": "quicktime", "utc_offset": offset}
    # 5b. Google Pixel PXL_ 文件名（世界时，按定位或用户时区换算并标为推测）
    if fname_at and fname_kind == "pixel_utc":
        converted, conv_off = _utc_to_local(fname_at, place, timezone)
        return {"at": converted, "source": "zone", "inferred": True,
                "via": "pixel_utc", "utc_offset": conv_off}
    # 6. 容器 creation_time
    if ct := low.get("creation_time"):
        local, offset, is_utc = _parse_zoned_iso(ct)
        if local:
            ext = _split_ext(name)[1]
            fmts = fmt_names or set()
            # AVI 的 creation_time 写的就是当地时间，来源算相机
            if ext == "avi" or "avi" in fmts:
                return {"at": local, "source": "camera", "inferred": False,
                        "via": "creation_time", "utc_offset": offset if (offset and not is_utc) else None}
            # 带非 UTC 偏移可直接信
            if offset and not is_utc:
                return {"at": local, "source": "camera", "inferred": False,
                        "via": "creation_time", "utc_offset": offset}
            # 索尼 MSNV 与 Ambarella 早期 MP4 写的是当地时间，但仍标成推测
            is_mp4 = ext == "mp4" or bool(fmts & DIRECT_PLAY_FORMATS)
            major_brand = low.get("major_brand", "").strip().upper()
            all_handlers = [low.get("handler_name", ""), *(handlers or ())]
            if is_mp4 and (major_brand == "MSNV" or any("ambarella" in h.lower() for h in all_handlers if h)):
                return {"at": local, "source": "zone", "inferred": True,
                        "via": "creation_time", "utc_offset": None}
            converted, conv_off = _utc_to_local(local, place, timezone)
            return {"at": converted, "source": "zone", "inferred": True,
                    "via": "creation_time", "utc_offset": conv_off}
    return {"at": None, "source": None, "inferred": False, "via": None, "utc_offset": None}


# ---------- 配套文件、分段、实况照片与延时摄影 ----------

def _split_ext(name: str) -> tuple[str, str]:
    stem, dot, ext = name.rpartition(".")
    return (stem, ext.lower()) if dot else (name, "")


def read_apple_content_id(path: Path) -> str | None:
    """从 HEIC/JPEG 的 Apple MakerNote（标签 0x0011）读出实况照片的 content.identifier。"""
    ext = path.suffix[1:].lower()
    if ext not in LIVE_PHOTO_EXT:
        return None
    try:
        if ext in ("heic", "heif", "hif"):
            import pillow_heif
            pillow_heif.register_heif_opener()
        with Image.open(path) as im:
            exif = im.getexif()
            maker = exif.get_ifd(0x8769).get(0x927C)
    except Exception:
        return None
    if not isinstance(maker, (bytes, bytearray)) or not maker.startswith(b"Apple iOS\x00\x00\x01"):
        return None
    if len(maker) < 16:
        return None
    order = ">" if maker[12:14] == b"MM" else "<" if maker[12:14] == b"II" else None
    if not order:
        return None
    count = struct.unpack_from(order + "H", maker, 14)[0]
    for i in range(count):
        off = 16 + i * 12
        if off + 12 > len(maker):
            break
        tag, typ, length, val = struct.unpack_from(order + "HHII", maker, off)
        if tag == 0x0011 and typ == 2 and length > 0:
            raw = maker[off + 8:off + 8 + length] if length <= 4 else maker[val:val + length]
            text = bytes(raw).split(b"\x00", 1)[0].decode("ascii", errors="ignore").strip()
            return text or None
    return None


def is_live_photo_pair(*, photo_cid: str | None = None, video_cid: str | None = None,
                       video_duration: float | None = None, photo_time: float | None = None,
                       video_time: float | None = None) -> bool:
    """判断同名照片和 MOV 是不是一对实况照片。两个都有 content.identifier 时以它为准。"""
    if photo_cid and video_cid:
        return photo_cid == video_cid
    if video_duration is None or not 0 < video_duration <= 4.0:
        return False
    if photo_time is None or video_time is None:
        return False
    return abs(photo_time - video_time) < 2.0


def _find_companions_on_disk(path: Path) -> dict:
    """在同目录里查找单个视频的配套文件（不区分大小写，跳过 ._）。"""
    parent = path.parent
    try:
        names = [e.name for e in os.scandir(parent) if not e.name.startswith(SKIP_PREFIXES) and e.is_file(follow_symlinks=False)]
    except OSError:
        return {}
    stem, _ = _split_ext(path.name)
    key = stem.casefold()
    by_lower = {n.casefold(): n for n in names}
    out: dict[str, str] = {}
    for ext_set, slot in ((PROXY_EXT, "proxy"), (THUMB_EXT, "thumb"), ({"srt"}, "srt"), ({"aac"}, "aac")):
        for ext in sorted(ext_set):
            if hit := by_lower.get(f"{key}.{ext}"):
                out[slot] = str(parent / hit)
                break
    # GoPro GL010001.LRV / .THM 对应 GX010001.MP4 或 GH010001.MP4
    if m := GOPRO_MAIN_RE.match(stem):
        gl = f"gl{m.group(2)}{m.group(3)}"
        if "proxy" not in out and (hit := by_lower.get(f"{gl}.lrv")):
            out["proxy"] = str(parent / hit)
        if "thumb" not in out and (hit := by_lower.get(f"{gl}.thm")):
            out["thumb"] = str(parent / hit)
    # 索尼 C0001M01.XML 或同名 XML
    for cand in (f"{key}m01.xml", f"{key}.xml"):
        if hit := by_lower.get(cand):
            out["xml"] = str(parent / hit)
            break
    return out


def group_files(names: list[str], *, sizes: dict[str, int] | None = None, live_meta: dict[str, dict] | None = None) -> dict:
    """把同一目录里的文件名分组：视频+配套文件、大疆 4 GB 分段、实况照片。不依赖 ffmpeg。"""
    sizes = sizes or {}
    live_meta = live_meta or {}
    ignored, videos, photos, companions = [], [], [], []
    for name in sorted(names, key=str.casefold):
        if name.startswith(SKIP_PREFIXES):
            ignored.append(name)
            continue
        stem, ext = _split_ext(name)
        if ext in VIDEO_EXT:
            videos.append(name)
        elif ext in LIVE_PHOTO_EXT:
            photos.append(name)
        elif ext in PROXY_EXT | THUMB_EXT | SIDECAR_EXT:
            companions.append(name)

    # 先认实况照片（同目录同名 HEIC/JPG + MOV，以 content.identifier 或时长/时间差确认）
    photo_by_stem: dict[str, list[str]] = {}
    for p in photos:
        photo_by_stem.setdefault(_split_ext(p)[0].casefold(), []).append(p)
    live_photos, live_movs = [], set()
    for v in videos:
        stem, ext = _split_ext(v)
        if ext != "mov":
            continue
        cands = photo_by_stem.get(stem.casefold(), [])
        if not cands:
            continue
        # 优先 HEIC，其次 JPG
        best_photo = min(cands, key=lambda n: (0 if _split_ext(n)[1] in ("heic", "heif", "hif") else 1, n.casefold()))
        pm, vm = live_meta.get(best_photo, {}), live_meta.get(v, {})
        if is_live_photo_pair(photo_cid=pm.get("content_id"), video_cid=vm.get("content_id"),
                              video_duration=vm.get("duration"), photo_time=pm.get("time"), video_time=vm.get("time")):
            live_photos.append({"photo": best_photo, "video": v})
            live_movs.add(v)
    videos = [v for v in videos if v not in live_movs]

    # 视频索引：以原始文件名为键，同目录只差大小写的独立视频各自成一条、绝不互相覆盖
    entries: dict[str, dict] = {}
    by_exact_stem: dict[str, str] = {}
    by_stem: dict[str, str] = {}
    for v in dict.fromkeys(videos):
        entries[v] = {"video": v, "segments": [v], "proxies": [], "thumbs": [], "sidecars": []}
        vstem = _split_ext(v)[0]
        by_exact_stem.setdefault(vstem, v)
        by_stem.setdefault(vstem.casefold(), v)

    # 配对小副本、缩略图和附属文件
    orphan_companions = []
    for c in companions:
        stem, ext = _split_ext(c)
        key = stem.casefold()
        target = by_exact_stem.get(stem) or by_stem.get(key)
        if target is None and ext in ("lrv", "thm") and (m := GOPRO_PROXY_RE.match(stem)):
            for prefix in ("gx", "gh"):
                if hit := by_stem.get(f"{prefix}{m.group(1)}{m.group(2)}"):
                    target = hit
                    break
        elif target is None and ext == "xml" and (m := SONY_XML_RE.match(stem)):
            target = by_exact_stem.get(m.group(1)) or by_stem.get(m.group(1).casefold())
        if target is None:
            orphan_companions.append(c)
            continue
        bucket = "proxies" if ext in PROXY_EXT else "thumbs" if ext in THUMB_EXT else "sidecars"
        entries[target][bucket].append(c)

    # 合并大疆 4 GB 分段：DJI_0045_001.MP4.._005.MP4（以及 DJI_0045.MP4 接近 4 GB 时接 _001）
    # 必须同扩展名、编号连续且前面每段都接近 4 GB；运动相机短片 DJI_0043_001.MP4 不会误合
    merged_away: set[str] = set()
    by_base: dict[tuple[str, str], list[tuple[int, str]]] = {}
    for fkey, entry in entries.items():
        stem, ext = _split_ext(entry["video"])
        if m := DJI_SPLIT_RE.match(stem):
            by_base.setdefault((m.group(1).casefold(), ext), []).append((int(m.group(2)), fkey))
        elif m := DJI_BASE_RE.match(stem):
            by_base.setdefault((m.group(1).casefold(), ext), []).append((0, fkey))

    for _, items in by_base.items():
        items.sort()
        if len(items) < 2:
            continue
        run_head: str | None = None
        prev_num: int | None = None
        prev_big = False
        for num, fkey in items:
            vname = entries[fkey]["video"]
            size = sizes.get(vname, 0)
            # 只有前一段接近 4 GB 且编号紧邻（0->1 或 n->n+1）才续接
            if run_head is not None and prev_big and prev_num is not None and num == prev_num + 1:
                head = entries[run_head]
                head["segments"].append(vname)
                head["proxies"].extend(entries[fkey]["proxies"])
                head["thumbs"].extend(entries[fkey]["thumbs"])
                head["sidecars"].extend(entries[fkey]["sidecars"])
                merged_away.add(fkey)
            else:
                run_head = fkey
            prev_num = num
            prev_big = size >= SPLIT_MIN_BYTES

    video_groups = [entries[k] for k in entries if k not in merged_away]
    return {"videos": video_groups, "live_photos": live_photos, "orphan_companions": orphan_companions, "ignored": ignored}


def _photo_epoch(path: Path) -> float | None:
    try:
        from .meta import parse_datetime, read_basic
        rec = read_basic(path)
        dt = next((parse_datetime(rec.get(k)) for k in ("SubSecDateTimeOriginal", "DateTimeOriginal", "CreateDate") if rec.get(k)), None)
        return datetime.fromisoformat(dt).timestamp() if dt else None
    except Exception:
        return None


def group_directory(directory: Path | str, *, tools: Tools | None = None) -> dict:
    """扫描一个目录并分组（只读）。遇到同名照片和 MOV 时检查实况照片。"""
    root = Path(directory)
    if not root.is_dir():
        raise VideoError("not_found", f"找不到目录：{root}")
    names, sizes = [], {}
    with os.scandir(root) as it:
        for e in it:
            if e.is_file(follow_symlinks=False):
                names.append(e.name)
                try:
                    sizes[e.name] = e.stat(follow_symlinks=False).st_size
                except OSError:
                    pass
    # 只对同目录同时出现同名照片和 MOV 的候选读取实况信息，不扫描其余文件
    photo_stems: dict[str, list[str]] = {}
    movs = []
    for n in names:
        if n.startswith(SKIP_PREFIXES):
            continue
        stem, ext = _split_ext(n)
        if ext in LIVE_PHOTO_EXT:
            photo_stems.setdefault(stem.casefold(), []).append(n)
        elif ext == "mov":
            movs.append(n)
    live_meta: dict[str, dict] = {}
    resolved_tools = tools or find_tools()
    for m in movs:
        cands = photo_stems.get(_split_ext(m)[0].casefold(), [])
        if not cands:
            continue
        photo = min(cands, key=lambda n: (0 if _split_ext(n)[1] in ("heic", "heif", "hif") else 1, n.casefold()))
        p_cid = read_apple_content_id(root / photo)
        v_meta: dict = {}
        if resolved_tools.ffprobe:
            try:
                info = probe(root / m, tools=resolved_tools)
                v_meta["content_id"] = info.get("content_identifier")
                v_meta["duration"] = info.get("duration")
                if info["taken"]["at"]:
                    v_meta["time"] = datetime.fromisoformat(info["taken"]["at"]).timestamp()
            except VideoError:
                pass
        p_meta: dict = {"content_id": p_cid}
        if not (p_cid and v_meta.get("content_id")):
            p_meta["time"] = _photo_epoch(root / photo)
        live_meta[photo], live_meta[m] = p_meta, v_meta
    return group_files(names, sizes=sizes, live_meta=live_meta)


def detect_timelapse(frames: list[dict], *, min_count: int = 200) -> dict:
    """判断一组照片是不是延时摄影（连号、间隔固定、参数接近）。拿不准返回 False。"""
    def nope(reason: str, **extra) -> dict:
        return {"is_timelapse": False, "count": len(frames), "prefix": None, "range": None,
                "interval_s": None, "interval_ratio": None, "reason": reason, **extra}

    if len(frames) < min_count:
        return nope(f"张数不足 {min_count} 张（当前 {len(frames)} 张）")

    # 按 (前缀, 序号) 去重（兼容 RAW + JPG 同拍）
    numbered: dict[tuple[str, int], dict] = {}
    unmatched = 0
    for f in frames:
        stem, _ = _split_ext(f["name"])
        m = SEQ_FRAME_RE.match(stem)
        if not m:
            unmatched += 1
            continue
        key = (m.group(1).casefold(), int(m.group(2)))
        numbered.setdefault(key, f)
    if not numbered:
        return nope("文件名没有连续编号")
    prefix, prefix_count = Counter(k[0] for k in numbered).most_common(1)[0]
    if prefix_count < min_count or prefix_count / (len(numbered) + unmatched) < 0.9:
        return nope("同一前缀的连号照片占比不够高")

    seq = sorted(((num, item) for (pref, num), item in numbered.items() if pref == prefix), key=lambda x: x[0])
    nums = [n for n, _ in seq]
    adj_step1 = sum(1 for a, b in zip(nums, nums[1:]) if b - a == 1) / max(1, len(nums) - 1)
    if adj_step1 < 0.95:
        return nope(f"编号不够连续（相邻递增加 1 的比例仅 {adj_step1:.0%}）", prefix=prefix, range=[nums[0], nums[-1]])

    times: list[float] = []
    for _, item in seq:
        t = item.get("taken_at")
        if isinstance(t, (int, float)):
            times.append(float(t))
        elif isinstance(t, str):
            try:
                times.append(datetime.fromisoformat(t[:19]).timestamp())
            except ValueError:
                pass
    if len(times) < len(seq) * 0.95:
        return nope("缺少足够多的拍摄时间", prefix=prefix, range=[nums[0], nums[-1]])

    deltas = [b - a for a, b in zip(times, times[1:]) if b >= a]
    if len(deltas) < (len(seq) - 1) * 0.95:
        return nope("拍摄时间顺序不一致", prefix=prefix, range=[nums[0], nums[-1]])
    med = statistics.median(deltas)
    if not 0.5 <= med <= 120.0:
        return nope(f"间隔 {med:.2f} 秒不在延时常见范围（0.5~120 秒）", prefix=prefix, range=[nums[0], nums[-1]], interval_s=round(med, 2))
    tol = max(1.0, med * 0.25)
    steady = sum(1 for d in deltas if abs(d - med) <= tol) / len(deltas)
    if steady < 0.85:
        return nope(f"拍摄间隔不够固定（稳定比例仅 {steady:.0%}）", prefix=prefix, range=[nums[0], nums[-1]],
                    interval_s=round(med, 2), interval_ratio=round(steady, 3))

    # 相机、焦距、光圈基本一致；ISO 和快门允许渐变（日出日落圣杯延时），不允许乱跳
    items = [it for _, it in seq]
    for field, label, ratio in (("camera", "相机型号", 0.95), ("focal_mm", "焦距", 0.90), ("fnumber", "光圈", 0.90)):
        vals = [it[field] for it in items if it.get(field) is not None]
        if len(vals) >= len(items) * 0.5:
            top = Counter(vals).most_common(1)[0][1] / len(vals)
            if top < ratio:
                return nope(f"{label}变化较大（一致率仅 {top:.0%}）", prefix=prefix, range=[nums[0], nums[-1]],
                            interval_s=round(med, 2), interval_ratio=round(steady, 3))
    for field, label in (("iso", "感光度"), ("exposure_s", "快门")):
        vals = [float(it[field]) for it in items if it.get(field) and float(it[field]) > 0]
        if len(vals) >= len(items) * 0.5:
            jumps = sum(1 for a, b in zip(vals, vals[1:]) if max(a / b, b / a) > 1.6) / max(1, len(vals) - 1)
            if jumps > 0.10:
                return nope(f"{label}相邻帧跳变过多（{jumps:.0%}）", prefix=prefix, range=[nums[0], nums[-1]],
                            interval_s=round(med, 2), interval_ratio=round(steady, 3))

    return {
        "is_timelapse": True, "count": len(seq), "prefix": prefix, "range": [nums[0], nums[-1]],
        "interval_s": round(med, 2), "interval_ratio": round(steady, 3),
        "reason": f"{len(seq)} 张连号照片，间隔约 {med:.1f} 秒且稳定率 {steady:.0%}，相机与曝光参数一致",
    }


# ---------- 读取视频信息（ffprobe） ----------

def _parse_fps(raw: str | None) -> float | None:
    if not raw or raw in ("0/0", "N/A"):
        return None
    if "/" in raw:
        a, _, b = raw.partition("/")
        try:
            num, den = float(a), float(b)
            return round(num / den, 3) if den > 0 and num > 0 else None
        except ValueError:
            return None
    try:
        v = float(raw)
        return round(v, 3) if v > 0 else None
    except ValueError:
        return None


def _parse_duration(fmt: dict, stream: dict) -> float | None:
    for raw in (fmt.get("duration"), stream.get("duration")):
        try:
            v = float(raw)
            if v > 0:
                return round(v, 3)
        except (TypeError, ValueError):
            pass
    # MKV / WebM 常把时长写在 tags.DURATION（HH:MM:SS.mmm）
    tag_dur = (stream.get("tags") or {}).get("DURATION") or (fmt.get("tags") or {}).get("DURATION")
    if isinstance(tag_dur, str) and (m := re.match(r"^(\d+):(\d+):(\d+(?:\.\d+)?)$", tag_dur.strip())):
        v = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
        if v > 0:
            return round(v, 3)
    return None


def _stream_rotation(stream: dict) -> int:
    for sd in stream.get("side_data_list") or ():
        if "rotation" in sd:
            try:
                return int(round(float(sd["rotation"]))) % 360
            except (TypeError, ValueError):
                pass
    raw = (stream.get("tags") or {}).get("rotate")
    if raw is not None:
        try:
            return int(round(float(raw))) % 360
        except (TypeError, ValueError):
            pass
    return 0


def _bit_depth(stream: dict) -> int:
    raw = stream.get("bits_per_raw_sample")
    if raw is not None:
        try:
            v = int(raw)
            if v > 0:
                return v
        except (TypeError, ValueError):
            pass
    pix = (stream.get("pix_fmt") or "").lower()
    if any(k in pix for k in ("16le", "16be", "p016")):
        return 16
    if any(k in pix for k in ("12le", "12be")):
        return 12
    if any(k in pix for k in ("10le", "10be", "p010")):
        return 10
    return 8


def _detect_hdr(stream: dict) -> str | None:
    for sd in stream.get("side_data_list") or ():
        stype = (sd.get("side_data_type") or "").lower()
        if "dovi" in stype or "dolby vision" in stype:
            return "dolby_vision"
    trc = (stream.get("color_transfer") or "").lower()
    if trc == "smpte2084":
        return "pq"
    if trc == "arib-std-b67":
        return "hlg"
    if (stream.get("color_primaries") or "").lower() == "bt2020":
        return "hdr"
    return None


def _classify_probe_error(stderr: str) -> VideoError:
    low = stderr.lower()
    if any(k in low for k in ("moov atom not found", "truncated", "end of file", "premature", "eof")):
        return VideoError("truncated", "视频文件不完整，可能只拷了一半")
    if any(k in low for k in ("invalid data", "could not find codec", "misdetection", "error opening")):
        return VideoError("corrupt", "打不开这个视频文件，可能已损坏或不是视频")
    return VideoError("corrupt", f"读取视频失败：{stderr.strip()[:200] or '未知错误'}")


def probe(path: Path | str, *, tools: Tools | None = None, timeout: float = 15.0, timezone: str | None = None, stop=None) -> dict:
    """用 ffprobe 读取单个视频信息（只读文件头尾），并结合同目录的 Sony XML / DJI SRT 给出时间和地点。"""
    p = Path(path)
    if not p.is_file():
        raise VideoError("not_found", f"找不到文件：{p}")
    t = tools or find_tools()
    if not t.ffprobe:
        raise VideoError("tool_missing", t.message or "找不到 ffprobe")
    if p.stat().st_size == 0:
        raise VideoError("truncated", "视频文件是空的")

    cmd = [
        t.ffprobe, "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams",
        "-probesize", "5000000", "-analyzeduration", "5000000",
        str(p),
    ]
    code, out, err = _run(cmd, timeout=timeout, stop=stop)
    if code != 0:
        raise _classify_probe_error(err.decode("utf-8", errors="replace"))
    try:
        data = json.loads(out.decode("utf-8", errors="replace"))
    except ValueError as exc:
        raise VideoError("corrupt", "ffprobe 返回结果无法解析") from exc

    fmt = data.get("format") or {}
    fmt_names = {x.strip().lower() for x in (fmt.get("format_name") or "").split(",") if x.strip()}
    if fmt_names and fmt_names <= IMAGE_FORMATS:
        raise VideoError("not_video", "这是图片文件，不是视频")

    streams = data.get("streams") or []
    cover_streams = [s for s in streams if s.get("codec_type") == "video" and (s.get("disposition") or {}).get("attached_pic") == 1]
    video_streams = [s for s in streams if s.get("codec_type") == "video" and (s.get("disposition") or {}).get("attached_pic") != 1]
    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
    if not video_streams:
        raise VideoError("not_video", "文件里没有视频画面")

    vs = video_streams[0]
    raw_w, raw_h = int(vs.get("width") or 0), int(vs.get("height") or 0)
    if raw_w <= 0 or raw_h <= 0:
        raise VideoError("corrupt", "读不出视频画面尺寸")
    rotation = _stream_rotation(vs)
    width, height = (raw_h, raw_w) if rotation in (90, 270) else (raw_w, raw_h)
    duration = _parse_duration(fmt, vs)
    if duration is None:
        raise VideoError("not_video", "读不出视频时长，可能不是视频或文件不完整")

    file_size = p.stat().st_size
    codec = (vs.get("codec_name") or "").lower()
    pix_fmt = (vs.get("pix_fmt") or "").lower()
    bit_depth = _bit_depth(vs)
    fps = _parse_fps(vs.get("avg_frame_rate")) or _parse_fps(vs.get("r_frame_rate"))
    bitrate = None
    for raw_br in (fmt.get("bit_rate"), vs.get("bit_rate")):
        try:
            v = int(raw_br)
            if v > 0:
                bitrate = v
                break
        except (TypeError, ValueError):
            pass
    if bitrate is None and duration > 0:
        bitrate = int(file_size * 8 / duration)

    has_audio = bool(audio_streams)
    audio_codec = (audio_streams[0].get("codec_name") or "").lower() if audio_streams else None

    companions = _find_companions_on_disk(p)
    sony_xml = parse_sony_xml(Path(companions["xml"])) if "xml" in companions else None
    dji_srt = parse_dji_srt(Path(companions["srt"])) if "srt" in companions else None

    merged_tags: dict[str, str] = {}
    for src_tags in (vs.get("tags") or {}, fmt.get("tags") or {}):
        for k, v in src_tags.items():
            if isinstance(v, str):
                merged_tags[k] = v
    low_tags = {k.lower(): v for k, v in merged_tags.items()}

    # 地点：优先大疆 SRT，再看苹果/安卓的 location 标签
    place = (dji_srt or {}).get("place")
    if place is None:
        for k in ("com.apple.quicktime.location.iso6709", "location", "location-eng", "©xyz"):
            if loc := parse_iso6709(low_tags.get(k)):
                place = loc
                break

    hdr = _detect_hdr(vs) or (sony_xml or {}).get("hdr") or (dji_srt or {}).get("hdr")
    log_profile = (sony_xml or {}).get("log_profile") or (dji_srt or {}).get("log_profile")
    if log_profile is None:
        for v in merged_tags.values():
            if m := LOG_RE.search(v):
                log_profile = m.group(1).lower().replace("-", "_")
                break

    avchd_time = None
    if p.suffix.lower() in (".mts", ".m2ts") or "mpegts" in fmt_names:
        avchd_time = read_avchd_sei_time(p)
    handlers = [str((s.get("tags") or {}).get("handler_name") or "") for s in streams]

    taken = resolve_taken_time(
        p.name, sony_xml=sony_xml, dji_srt=dji_srt, avchd_time=avchd_time,
        tags=merged_tags, place=place, timezone=timezone, fmt_names=fmt_names, handlers=handlers,
    )

    # 浏览器能否直接播放：MP4/MOV 容器 + H.264 8 位 4:2:0 + 非 HDR + AAC 或无声 + <=1080p + 码率合理
    audio_ok = (not has_audio) or all((a.get("codec_name") or "").lower() == "aac" for a in audio_streams)
    container_ok = bool(fmt_names & DIRECT_PLAY_FORMATS)
    direct_play = (
        container_ok and codec == "h264" and bit_depth == 8 and pix_fmt in DIRECT_PLAY_PIX_FMTS
        and hdr is None and audio_ok
        and max(width, height) <= 1920 and min(width, height) <= 1080
        and (bitrate is not None and bitrate <= DIRECT_PLAY_MAX_BITRATE)
    )

    make = (sony_xml or {}).get("make") or low_tags.get("com.apple.quicktime.make") or low_tags.get("com.android.manufacturer") or low_tags.get("make")
    model = (sony_xml or {}).get("model") or low_tags.get("com.apple.quicktime.model") or low_tags.get("com.android.model") or low_tags.get("model")
    camera = " ".join(x for x in (make, model) if x) or None

    return {
        "path": str(p),
        "size": file_size,
        "duration": duration,
        "width": width,
        "height": height,
        "rotation": rotation,
        "fps": fps,
        "codec": codec,
        "pix_fmt": pix_fmt,
        "bit_depth": bit_depth,
        "bitrate": bitrate,
        "has_audio": has_audio,
        "audio_codec": audio_codec,
        "hdr": hdr,
        "is_hdr": hdr is not None,
        "log_profile": log_profile,
        "is_log": log_profile is not None,
        "color_transfer": (vs.get("color_transfer") or "").lower() or None,
        "color_range": (vs.get("color_range") or "").lower() or None,
        "has_cover_stream": bool(cover_streams),
        "cover_stream_index": cover_streams[0]["index"] if cover_streams else None,
        "direct_play": direct_play,
        "make": make,
        "model": model,
        "camera": camera,
        "content_identifier": low_tags.get("com.apple.quicktime.content.identifier"),
        "taken": taken,
        "place": place,
        "companions": {k: Path(v).name for k, v in companions.items()},
    }


# ---------- 抽封面（返回 PIL Image，不写盘） ----------

def _is_blank(im: Image.Image) -> bool:
    """黑屏或全白画面判断。"""
    stat = ImageStat.Stat(im.convert("L"))
    mean, std = stat.mean[0], stat.stddev[0]
    return std < 10.0 and (mean < 12.0 or mean > 243.0)


def _frame_variance(im: Image.Image) -> float:
    return ImageStat.Stat(im.convert("L")).stddev[0]


def _hdr_filter(info: dict) -> str:
    tin = info.get("color_transfer")
    if tin not in ("smpte2084", "arib-std-b67"):
        tin = "arib-std-b67" if info.get("hdr") == "hlg" else "smpte2084"
    rin = "pc" if info.get("color_range") == "pc" else "tv"
    return (f"zscale=pin=bt2020:min=bt2020nc:tin={tin}:rin={rin}:p=bt709:t=linear:npl=100:m=gbr:r=pc,"
            "format=gbrpf32le,tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=gbr:r=pc,format=rgb24")


def _decode_frame(ffmpeg: str, path: Path, seek_s: float | None, vf: str | None, timeout: float, map_spec: str | None = None, stop=None) -> Image.Image:
    cmd = [ffmpeg, "-v", "error", "-nostdin"]
    if seek_s is not None and seek_s > 0:
        cmd += ["-ss", f"{seek_s:.3f}"]
    cmd += ["-i", str(path)]
    if map_spec:
        cmd += ["-map", map_spec]
    if vf:
        cmd += ["-vf", vf]
    cmd += ["-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "pipe:1"]
    code, out, err = _run(cmd, timeout=timeout, stop=stop)
    if code != 0 or not out:
        raise VideoError("corrupt", f"抽帧失败：{err.decode('utf-8', errors='replace').strip()[:200] or '没有输出画面'}")
    with Image.open(io.BytesIO(out)) as im:
        return ImageOps.exif_transpose(im).convert("RGB")


def _extract_from_video(ffmpeg: str, path: Path, info: dict, timeout, stop=None) -> Image.Image:
    duration = float(info.get("duration") or 0)
    if duration >= 0.5:
        stops = [min(duration * f, max(0.0, duration - 0.1)) for f in (0.10, 0.25, 0.45)]
    else:
        stops = [0.0]
    vf = _hdr_filter(info) if info.get("is_hdr") else None

    def rem() -> float:
        return timeout() if callable(timeout) else float(timeout)

    best: tuple[float, Image.Image] | None = None
    last_err: VideoError | None = None
    for sec in stops:
        try:
            im = _decode_frame(ffmpeg, path, sec, vf, rem(), stop=stop)
        except VideoError as exc:
            if exc.code in ("timeout", "stopped"):
                raise
            if vf is not None:
                # 极少数精简版 ffmpeg 没有 libzimg 时退回普通抽帧
                vf = None
                try:
                    im = _decode_frame(ffmpeg, path, sec, None, rem(), stop=stop)
                except VideoError as exc2:
                    if exc2.code in ("timeout", "stopped"):
                        raise
                    last_err = exc2
                    continue
            else:
                last_err = exc
                continue
        if not _is_blank(im):
            return im
        var = _frame_variance(im)
        if best is None or var > best[0]:
            best = (var, im)
    if best is not None:
        return best[1]
    raise last_err or VideoError("corrupt", "无法从视频抽出封面帧")


def extract_cover(path: Path | str, *, tools: Tools | None = None, info: dict | None = None,
                  thumb: Path | str | None = None, proxy: Path | str | None = None, timeout: float = 20.0, stop=None) -> Image.Image:
    """抽出视频封面，返回 PIL Image，不写盘。全流程共享总超时 timeout 秒。优先：内嵌 mjpeg 封面 → 同名 .THM → 小副本 → 原片 1/10 处（避开黑/白屏最多 3 次）。"""
    p = Path(path)
    if not p.is_file():
        raise VideoError("not_found", f"找不到文件：{p}")
    t = tools or find_tools()
    if not t.ffmpeg or not t.ffprobe:
        raise VideoError("tool_missing", t.message or "找不到 ffmpeg / ffprobe")
    end = time.monotonic() + timeout

    def left() -> float:
        if stop and stop():
            raise VideoError("stopped", "已停止")
        rem = end - time.monotonic()
        if rem <= 0:
            raise VideoError("timeout", f"命令超时（超过 {int(timeout)} 秒）")
        return rem

    meta = info or probe(p, tools=t, timeout=left(), stop=stop)
    companions = _find_companions_on_disk(p)

    # 1. 文件里自带的 mjpeg 封面
    if meta.get("cover_stream_index") is not None:
        try:
            return _decode_frame(t.ffmpeg, p, None, None, left(), map_spec=f"0:{meta['cover_stream_index']}", stop=stop)
        except VideoError as exc:
            if exc.code in ("stopped", "timeout"):
                raise

    # 2. 同名 .THM 缩略图
    thm_path = Path(thumb) if thumb else (Path(companions["thumb"]) if "thumb" in companions else None)
    if thm_path and thm_path.is_file():
        try:
            with Image.open(thm_path) as im:
                return ImageOps.exif_transpose(im).convert("RGB")
        except Exception:
            pass

    # 3. 小副本（.LRF / .LRV）
    proxy_path = Path(proxy) if proxy else (Path(companions["proxy"]) if "proxy" in companions else None)
    if proxy_path and proxy_path.is_file():
        try:
            proxy_info = probe(proxy_path, tools=t, timeout=left(), stop=stop)
            return _extract_from_video(t.ffmpeg, proxy_path, proxy_info, left, stop=stop)
        except VideoError as exc:
            if exc.code in ("stopped", "timeout"):
                raise

    # 4. 原片大约 1/10 处（避开黑屏/全白，最多试 3 次）
    return _extract_from_video(t.ffmpeg, p, meta, left, stop=stop)


# ---------- 命令行入口：python -m pinejay.video 路径… ----------

def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    tools = find_tools()
    if not args or args == ["--tools"]:
        print(json.dumps(tools.to_dict(), ensure_ascii=False))
        return 0 if tools.status == "ready" else 1
    rc = 0
    for raw in args:
        p = Path(raw).expanduser()
        try:
            if p.is_dir():
                print(json.dumps({"path": str(p), "kind": "directory", **group_directory(p, tools=tools)}, ensure_ascii=False))
            else:
                print(json.dumps(probe(p, tools=tools), ensure_ascii=False))
        except VideoError as exc:
            rc = 1
            print(json.dumps({"path": str(p), "error": {"code": exc.code, "message": exc.message}}, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
