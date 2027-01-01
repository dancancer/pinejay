"""视频读取、字幕与元数据解析、配套文件分组、延时判断与抽封面的测试。全部用现场合成素材。"""
import json
import os
import struct
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from PIL import Image

from pinejay import video

from .conftest import make_photo, make_program

TOOLS = video.find_tools()
NEED_FFMPEG = pytest.mark.skipif(TOOLS.status != "ready", reason="本机没有安装 ffmpeg / ffprobe")


def _synth_video(path: Path, *, duration: float = 2.0, size: str = "160x90", color: str = "blue",
                 codec: str = "libx264", pix_fmt: str = "yuv420p", fps: int = 30, audio: str | None = "aac",
                 rotation: int | None = None, hdr: str | None = None, metadata: dict[str, str] | None = None,
                 extra_input: list[str] | None = None, extra_args: list[str] | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [TOOLS.ffmpeg, "-y", "-v", "error"]
    cmd += ["-f", "lavfi", "-i", f"color=c={color}:s={size}:r={fps}:d={duration}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"anullsrc=r=44100:cl=mono:d={duration}"]
    if extra_input:
        cmd += extra_input
    if hdr in ("pq", "hlg"):
        trc = "smpte2084" if hdr == "pq" else "arib-std-b67"
        cmd += ["-c:v", "libx265", "-pix_fmt", "yuv420p10le",
                "-x265-params", f"log-level=error:colorprim=bt2020:transfer={trc}:colormatrix=bt2020nc"]
    else:
        cmd += ["-c:v", codec, "-pix_fmt", pix_fmt]
    if audio:
        cmd += ["-c:a", audio, "-shortest"]
    for k, v in (metadata or {}).items():
        cmd += ["-metadata", f"{k}={v}"]
    if extra_args:
        cmd += extra_args
    if path.suffix.lower() in (".lrf", ".lrv"):
        cmd += ["-f", "mp4"]
    target = path.with_name(f".raw_{path.name}") if rotation is not None else path
    cmd.append(str(target))
    subprocess.run(cmd, check=True)
    if rotation is not None:
        # FFmpeg 7 用输入侧 -display_rotation 配合 -c copy 写入真正的 Display Matrix 旋转标记
        subprocess.run([TOOLS.ffmpeg, "-y", "-v", "error", "-display_rotation", str(rotation), "-i", str(target), "-c", "copy", str(path)], check=True)
        target.unlink()
    return path


def _avg_rgb(im: Image.Image) -> tuple[float, float, float]:
    import numpy as np
    arr = np.asarray(im.resize((8, 8)), dtype=float)
    return tuple(float(arr[:, :, i].mean()) for i in range(3))


# ---------- 不依赖 ffmpeg 的纯解析与分组测试（任何机器都必跑） ----------

def test_find_tools_priority_and_missing(tmp_path, monkeypatch):
    for key in ("PINEJAY_FFMPEG", "PINEJAY_FFPROBE", "PINEJAY_FFMPEG_DIR"):
        monkeypatch.delenv(key, raising=False)
    cfg_dir = tmp_path / "cfg"
    bun_dir = tmp_path / "bundled"
    cfg_dir.mkdir()
    bun_dir.mkdir()
    cfg_ff = make_program(cfg_dir / "ffmpeg", "import sys; sys.exit(0)")
    cfg_fp = make_program(cfg_dir / "ffprobe", "import sys; sys.exit(0)")
    make_program(bun_dir / "ffmpeg", "import sys; sys.exit(0)")
    make_program(bun_dir / "ffprobe", "import sys; sys.exit(0)")
    # 隔离宿主环境：_bundled_dirs 会查 sys.executable 上级目录里的 ffmpeg/，避免把测试机自带的 ffmpeg 扫进来
    monkeypatch.setattr(video.sys, "executable", str(tmp_path / "py" / "python"))

    # 配置优先于安装包目录
    t1 = video.find_tools(ffmpeg=cfg_ff, ffprobe=cfg_fp, bundled_dir=bun_dir, search_path=False)
    assert t1.status == "ready" and t1.source == "config" and t1.ffmpeg == str(Path(cfg_ff).resolve())

    # 只配 ffmpeg 时，自动同目录补齐 ffprobe
    t_sib = video.find_tools(ffmpeg=cfg_ff, bundled_dir=bun_dir, search_path=False)
    assert t_sib.status == "ready" and t_sib.source == "config" and t_sib.ffprobe == str(Path(cfg_fp).resolve())

    # 没配时用安装包自带目录
    t2 = video.find_tools(bundled_dir=bun_dir, search_path=False)
    assert t2.status == "ready" and t2.source == "bundled" and Path(t2.ffmpeg).parent == bun_dir.resolve()

    # 都没有时返回清楚状态、不报错
    t3 = video.find_tools(bundled_dir=tmp_path / "empty", search_path=False)
    assert t3.status == "missing" and t3.source == "missing" and t3.missing == ("ffmpeg", "ffprobe") and t3.message


def test_parse_dji_srt_both_formats_typo_and_prefix_only(tmp_path):
    srt1 = """1
00:00:00,000 --> 00:00:00,033
<font size="36">SrtCnt : 1, DiffTime : 33ms
2025-05-31 10:24:44,963,530
[iso : 100] [shutter : 1/60.0] [fnum : 280] [ev : 0] [ct : 5217] [color_md : d_log] [focal_len : 224] [latitude: 0.000000] [longtitude: 0.000000] [altitude: 0.000000]
</font>

2
00:00:00,033 --> 00:00:00,066
<font size="36">SrtCnt : 2, DiffTime : 33ms
2025-05-31 10:24:45,000,000
[latitude: 30.111111] [longtitude: 120.222222] [altitude: 33.000000]
</font>
"""
    r1 = video.parse_dji_srt(srt1)
    assert r1["taken_at"] == "2025-05-31T10:24:44"
    assert r1["log_profile"] == "d_log"
    assert r1["place"] == {"lat": 30.111111, "lon": 120.222222, "alt": 33.0, "source": "srt"}

    srt2 = """1
00:00:00,000 --> 00:00:00,033
<font size="28">FrameCnt: 1, DiffTime: 33ms
2026-04-28 19:51:23.456
[iso: 1860] [shutter: 1/100.0] [fnum: 2.2] [ev: 0] [ct: 4095] [color_md: default] [ae_meter_md: 0] [latitude: 30.111111] [longitude: 120.222222] [rel_alt: 1.200 abs_alt: 33.000]</font>
"""
    r2 = video.parse_dji_srt(srt2)
    assert r2["taken_at"] == "2026-04-28T19:51:23"
    assert "log_profile" not in r2
    assert r2["place"] == {"lat": 30.111111, "lon": 120.222222, "alt": 33.0, "source": "srt"}

    # 大字幕文件只读开头 64 KB（尾部坐标不会被扫到）
    big = tmp_path / "big.SRT"
    big.write_text(srt2 + ("\n" + "x" * 1000) * 120, encoding="utf-8")
    r_big = video.parse_dji_srt(big)
    assert r_big["taken_at"] == "2026-04-28T19:51:23" and r_big["place"]["lat"] == pytest.approx(30.111111)


def test_parse_sony_xml():
    xml_text = """<?xml version="1.0" encoding="UTF-8"?>
<NonRealTimeMeta xmlns="urn:schemas-professionalDisc:nonRealTimeMeta:ver.2.00">
  <CreationDate value="2024-10-05T18:20:15+08:00"/>
  <Device manufacturer="Sony" modelName="ILCE-7M4"/>
  <AcquisitionRecord>
    <Group name="CameraUnitMetadataSet">
      <Item name="CaptureGammaEquation" value="rec709-s-log3"/>
    </Group>
  </AcquisitionRecord>
</NonRealTimeMeta>"""
    r = video.parse_sony_xml(xml_text)
    assert r["taken_at"] == "2024-10-05T18:20:15" and r["utc_offset"] == "+08:00"
    assert r["make"] == "Sony" and r["model"] == "ILCE-7M4" and r["log_profile"] == "s_log3"


def test_parse_filename_time_and_iso6709():
    assert video.parse_filename_time("DJI_20250531102444_0001_D.MP4") == ("2025-05-31T10:24:44", "dji_name")
    assert video.parse_filename_time("20250531102444_0001.MP4") == ("2025-05-31T10:24:44", "action_name")
    assert video.parse_filename_time("VID_20240501_083000.mp4") == ("2024-05-01T08:30:00", "action_name")
    assert video.parse_filename_time("VID20211003144828.mp4") == ("2021-10-03T14:48:28", "phone_name")
    assert video.parse_filename_time("VID_20211003_144828.mp4") == ("2021-10-03T14:48:28", "action_name")
    assert video.parse_filename_time("PXL_20211003_064828123.mp4") == ("2021-10-03T06:48:28", "pixel_utc")
    assert video.parse_filename_time("PXL_20211003_064828123.TS.mp4") == ("2021-10-03T06:48:28", "pixel_utc")
    assert video.parse_filename_time("20211003_144828.mp4") == ("2021-10-03T14:48:28", "phone_name")
    # 前面紧挨数字或后面多数字都不能误认
    for bad_name in (
        "120211003_144828.mp4",
        "abc920211003_144828.mp4",
        "20211003_1448289.mp4",
        "9VID20211003144828.mp4",
        "VID202110031448289.mp4",
        "PXL_20211003_0648281234.mp4",
        "20211303_144828.mp4",
        "20210230_144828.mp4",
        "20211003_254828.mp4",
        "20211003_146028.mp4",
        "20211003_144860.mp4",
        "VID20211303144828.mp4",
        "PXL_20211003_254828123.mp4",
        "20000101000000_0001.MP4",
        "19700101000000_0001.MP4",
        "DJI_0045.MP4",
    ):
        assert video.parse_filename_time(bad_name) == (None, None), bad_name

    assert video.parse_iso6709("+35.0116+135.7681+042.500/") == {"lat": 35.0116, "lon": 135.7681, "alt": 42.5, "source": "tag"}
    assert video.parse_iso6709("-33.8688+151.2093/") == {"lat": -33.8688, "lon": 151.2093, "alt": None, "source": "tag"}
    assert video.parse_iso6709("+00.0000+000.0000/") is None
    assert video.parse_iso6709("+99.0+120.0/") is None


def _pack_ts(es: bytes, *, pid: int = 0x1011, pkt_size: int = 192, stream_id: int = 0xE0) -> bytes:
    """把裸 H.264 码流按 188/192 字节 TS/M2TS 打包，并在中间穿插音频包和适配字段。"""
    pes = bytes([0x00, 0x00, 0x01, stream_id, 0x00, 0x00, 0x80, 0x00, 0x00]) + es
    out = bytearray()
    cc = 0
    off = 0
    first = True
    while off < len(pes):
        # 穿插一个非视频 PID 包，验证拆包不会混流
        if not first and len(out) % (pkt_size * 2) == 0:
            aud = bytearray(188)
            aud[0], aud[1], aud[2], aud[3] = 0x47, 0x41, 0x00, 0x10
            out.extend((b"\x00\x00\x00\x00" if pkt_size == 192 else b"") + aud)
        chunk = pes[off : off + 184]
        off += len(chunk)
        pkt = bytearray(188)
        pkt[0] = 0x47
        pkt[1] = (0x40 if first else 0x00) | ((pid >> 8) & 0x1F)
        pkt[2] = pid & 0xFF
        pad = 184 - len(chunk)
        if pad == 0:
            pkt[3] = 0x10 | (cc & 0x0F)
            pkt[4:] = chunk
        elif pad == 1:
            pkt[3] = 0x30 | (cc & 0x0F)
            pkt[4] = 0
            pkt[5:] = chunk
        else:
            pkt[3] = 0x30 | (cc & 0x0F)
            pkt[4] = pad - 1
            pkt[5] = 0
            pkt[6 : 4 + pad] = b"\xff" * (pad - 2)
            pkt[4 + pad :] = chunk
        cc += 1
        first = False
        if pkt_size == 192:
            out.extend(b"\x00\x00\x00\x01")
        out.extend(pkt)
    return bytes(out)


def test_avchd_sei_mdpm_examples_and_packet_split():
    uuid = bytes.fromhex("17ee8c60f84d11d98cd60800200c9a66")
    # 真实例子 1：4d44504d 0d 18 10201210 19 07174023 70... -> 2012-10-07 17:40:23（忽略时区字节 0x10）
    mdpm1 = bytes.fromhex("4d44504d0d181020121019071740237000000000")
    assert video.parse_avchd_sei_time(uuid + mdpm1) == "2012-10-07T17:40:23"

    # 真实例子 2：18 10201502 19 19231614 -> 2015-02-19 23:16:14
    mdpm2 = bytes.fromhex("4d44504d0218102015021919231614")
    assert video.parse_avchd_sei_time(uuid + mdpm2) == "2015-02-19T23:16:14"

    # 含 H.264 防竞争字节 00 00 03（00:00:00 对应 19 05 00 00 03 00）
    mdpm_zero = bytes.fromhex("4d44504d021810201502190500000300")
    assert video.parse_avchd_sei_time(uuid + mdpm_zero) == "2015-02-05T00:00:00"

    # 刻意把 UUID + MDPM 切在 188 / 192 字节 TS 包边界上：原文件直接搜不到，拆包后必须能读到
    sei_nal = b"\x00\x00\x00\x01\x06\x05" + bytes([len(uuid + mdpm1)]) + uuid + mdpm1 + b"\x80"
    es = (b"\x99" * 165) + sei_nal + (b"\xaa" * 300)
    for pkt_size in (188, 192):
        ts_data = _pack_ts(es, pkt_size=pkt_size)
        assert video.AVCHD_MDPM_MARKER not in ts_data  # 已被包头切开
        assert video.read_avchd_sei_time(ts_data) == "2012-10-07T17:40:23"

    # 超过 max_bytes 上限后面的 SEI 不会继续读
    far_ts = _pack_ts((b"\x99" * 2000) + sei_nal, pkt_size=192)
    assert video.read_avchd_sei_time(far_ts, max_bytes=192 * 4) is None


def test_resolve_taken_time_avi_msnv_ambarella_and_phone_names():
    # 1. AVCHD SEI：当地时间、来源相机、非推测
    r_mts = video.resolve_taken_time("00001.MTS", avchd_time="2012-10-07T17:40:23", timezone="Asia/Shanghai")
    assert r_mts == {"at": "2012-10-07T17:40:23", "source": "camera", "inferred": False, "via": "avchd_sei", "utc_offset": None}

    # 2. AVI creation_time：当地时间不加 8 小时、来源相机、非推测
    r_avi = video.resolve_taken_time("MVI_0001.AVI", tags={"creation_time": "2011-05-06 14:20:30"}, timezone="Asia/Shanghai")
    assert r_avi == {"at": "2011-05-06T14:20:30", "source": "camera", "inferred": False, "via": "creation_time", "utc_offset": None}

    # 3. 索尼 MSNV 与 Ambarella MP4：按当地时间用、不加 8 小时，但仍标成推测
    r_msnv = video.resolve_taken_time(
        "MAH00001.MP4",
        tags={"major_brand": "MSNV", "creation_time": "2011-05-06T14:20:30.000000Z"},
        timezone="Asia/Shanghai",
    )
    assert r_msnv == {"at": "2011-05-06T14:20:30", "source": "zone", "inferred": True, "via": "creation_time", "utc_offset": None}

    r_amb = video.resolve_taken_time(
        "FILE0001.MP4",
        tags={"major_brand": "isom", "creation_time": "2014-08-12T09:15:00.000000Z"},
        handlers=["Ambarella AVC", "Ambarella AAC"],
        timezone="Asia/Shanghai",
    )
    assert r_amb == {"at": "2014-08-12T09:15:00", "source": "zone", "inferred": True, "via": "creation_time", "utc_offset": None}

    # 普通 MP4 仍正常按 UTC 换算
    r_std = video.resolve_taken_time(
        "FILE0001.MP4",
        tags={"major_brand": "isom", "creation_time": "2014-08-12T09:15:00.000000Z"},
        handlers=["VideoHandler"],
        timezone="Asia/Shanghai",
    )
    assert r_std["at"] == "2014-08-12T17:15:00" and r_std["inferred"] is True
    # 写了两份时间时，ffprobe 9 用分号连着给出
    assert video.resolve_taken_time(
        "FILE0001.MP4", tags={"major_brand": "isom", "creation_time": "2014-08-12T09:15:00.000000Z;2014-08-12T09:15:00Z"}, timezone="Asia/Shanghai",
    ) == r_std

    # 4. 手机文件名：前 3 种当地时间（非推测），PXL_ 是世界时（按时区/定位换算，推测）
    for name in ("VID20211003144828.mp4", "VID_20211003_144828.mp4", "20211003_144828.mp4"):
        r_ph = video.resolve_taken_time(name, timezone="Asia/Shanghai")
        assert r_ph["at"] == "2021-10-03T14:48:28" and r_ph["source"] == "camera" and r_ph["inferred"] is False

    r_pxl_cn = video.resolve_taken_time("PXL_20211003_064828123.mp4", timezone="Asia/Shanghai")
    assert r_pxl_cn == {"at": "2021-10-03T14:48:28", "source": "zone", "inferred": True, "via": "pixel_utc", "utc_offset": "+08:00"}
    r_pxl_jp = video.resolve_taken_time("PXL_20211003_064828123.mp4", place={"lat": 35.01, "lon": 135.77})
    assert r_pxl_jp == {"at": "2021-10-03T15:48:28", "source": "zone", "inferred": True, "via": "pixel_utc", "utc_offset": "+09:00"}


def test_resolve_taken_time_priority_and_factory_defaults():
    sony = {"taken_at": "2024-01-01T11:00:00", "utc_offset": "+08:00"}
    srt = {"taken_at": "2024-01-01T12:00:00"}
    tags = {
        "com.apple.quicktime.creationdate": "2024-01-01T14:00:00+0800",
        "creation_time": "2024-01-01T07:00:00.000000Z",
    }
    # 1. Sony XML 最优先
    r = video.resolve_taken_time("DJI_20240101130000_0001_D.MP4", sony_xml=sony, dji_srt=srt, tags=tags)
    assert r["at"] == "2024-01-01T11:00:00" and r["source"] == "camera" and r["inferred"] is False and r["via"] == "sony_xml"
    # 2. 其次 DJI SRT
    r = video.resolve_taken_time("DJI_20240101130000_0001_D.MP4", dji_srt=srt, tags=tags)
    assert r["at"] == "2024-01-01T12:00:00" and r["inferred"] is False and r["via"] == "dji_srt"
    # 3. 其次新大疆文件名
    r = video.resolve_taken_time("DJI_20240101130000_0001_D.MP4", tags=tags)
    assert r["at"] == "2024-01-01T13:00:00" and r["inferred"] is False and r["via"] == "dji_name"
    # 4. 其次苹果带时区的 quicktime.creationdate
    r = video.resolve_taken_time("IMG_1234.MOV", tags=tags)
    assert r["at"] == "2024-01-01T14:00:00" and r["utc_offset"] == "+08:00" and r["inferred"] is False and r["via"] == "quicktime"
    # 5. 其次容器 creation_time：按定位换算并标为推测
    r_cn = video.resolve_taken_time("clip.mp4", tags={"creation_time": "2024-01-01T07:00:00Z"}, place={"lat": 43.8, "lon": 87.6})
    assert r_cn["at"] == "2024-01-01T15:00:00" and r_cn["source"] == "zone" and r_cn["inferred"] is True  # 新疆也按中国东八区
    r_jp = video.resolve_taken_time("clip.mp4", tags={"creation_time": "2024-01-01T07:00:00Z"}, place={"lat": 35.01, "lon": 135.77})
    assert r_jp["at"] == "2024-01-01T16:00:00" and r_jp["utc_offset"] == "+09:00" and r_jp["inferred"] is True
    r_tz = video.resolve_taken_time("clip.mp4", tags={"creation_time": "2024-01-01T07:00:00Z"}, timezone="Asia/Tokyo")
    assert r_tz["at"] == "2024-01-01T16:00:00" and r_tz["inferred"] is True
    # 6. 出厂默认值过滤掉，没有时返回空（绝不用文件修改时间）
    for factory in ("1904-01-01T00:00:00Z", "1970-01-01T00:00:00Z", "2000-01-01T00:00:00Z"):
        r_bad = video.resolve_taken_time("clip.mp4", tags={"creation_time": factory})
        assert r_bad["at"] is None and r_bad["source"] is None


def test_group_files_companions_gopro_sony_case_and_ignored():
    names = [
        "._DJI_0001.MP4",
        "DJI_0001.mp4", "dji_0001.LRF", "DJI_0001.srt", "DJI_0001.THM", "DJI_0001.aac",
        "GX010002.MP4", "GL010002.LRV", "GL010002.THM",
        "GH010003.MP4", "gl010003.lrv",
        "C0001.MP4", "C0001M01.XML",
        "orphan.SRT",
    ]
    g = video.group_files(names)
    assert g["ignored"] == ["._DJI_0001.MP4"]
    assert g["orphan_companions"] == ["orphan.SRT"]
    by_v = {x["video"]: x for x in g["videos"]}
    assert by_v["DJI_0001.mp4"]["proxies"] == ["dji_0001.LRF"]
    assert by_v["DJI_0001.mp4"]["thumbs"] == ["DJI_0001.THM"]
    assert sorted(by_v["DJI_0001.mp4"]["sidecars"]) == ["DJI_0001.aac", "DJI_0001.srt"]
    assert by_v["GX010002.MP4"]["proxies"] == ["GL010002.LRV"] and by_v["GX010002.MP4"]["thumbs"] == ["GL010002.THM"]
    assert by_v["GH010003.MP4"]["proxies"] == ["gl010003.lrv"]
    assert by_v["C0001.MP4"]["sidecars"] == ["C0001M01.XML"]


def test_group_files_dji_4gb_segments_vs_action_cam():
    big = 3_950_000_000
    small = 400_000_000
    names = [
        # 大疆长视频 4 GB 分段：应合并
        "DJI_0045_001.MP4", "DJI_0045_002.MP4", "DJI_0045_003.MP4",
        "DJI_0045_001.SRT", "DJI_0045_002.SRT",
        # 独立短片 DJI_0045.MP4 与分段的 _001 同在但自身很小：不能被误并进去
        "DJI_0045.MP4",
        # 运动相机独立短片：编号连着但体积远小于 4 GB，不能合并
        "DJI_0043_001.MP4", "DJI_0043_002.MP4", "DJI_0043_003.MP4",
        # 中间缺号：不能合并
        "DJI_0046_001.MP4", "DJI_0046_003.MP4",
    ]
    sizes = {
        "DJI_0045.MP4": small,
        "DJI_0045_001.MP4": big, "DJI_0045_002.MP4": big, "DJI_0045_003.MP4": small,
        "DJI_0043_001.MP4": small, "DJI_0043_002.MP4": small, "DJI_0043_003.MP4": small,
        "DJI_0046_001.MP4": big, "DJI_0046_003.MP4": small,
    }
    g = video.group_files(names, sizes=sizes)
    segs = {x["video"]: x["segments"] for x in g["videos"]}
    assert segs["DJI_0045.MP4"] == ["DJI_0045.MP4"]
    assert segs["DJI_0045_001.MP4"] == ["DJI_0045_001.MP4", "DJI_0045_002.MP4", "DJI_0045_003.MP4"]
    assert segs["DJI_0043_001.MP4"] == ["DJI_0043_001.MP4"] and segs["DJI_0043_002.MP4"] == ["DJI_0043_002.MP4"]
    assert segs["DJI_0046_001.MP4"] == ["DJI_0046_001.MP4"] and segs["DJI_0046_003.MP4"] == ["DJI_0046_003.MP4"]

    # 如果 DJI_0045.MP4 本身就接近 4 GB 且紧接着 DJI_0045_001.MP4，则合并为一条
    g2 = video.group_files(["DJI_0045.MP4", "DJI_0045_001.MP4"], sizes={"DJI_0045.MP4": big, "DJI_0045_001.MP4": small})
    assert [x["segments"] for x in g2["videos"]] == [["DJI_0045.MP4", "DJI_0045_001.MP4"]]


def test_live_photo_pairing_rules():
    # content.identifier 一致 -> 是实况
    assert video.is_live_photo_pair(photo_cid="UUID-1", video_cid="UUID-1", video_duration=10.0) is True
    # content.identifier 不同 -> 即使很短、时间很近也不是实况
    assert video.is_live_photo_pair(photo_cid="UUID-1", video_cid="UUID-2", video_duration=2.0, photo_time=100.0, video_time=100.1) is False
    # 读不到 identifier 时：时长 <= 4s 且时间差 < 2s -> 是实况
    assert video.is_live_photo_pair(video_duration=3.0, photo_time=100.0, video_time=101.5) is True
    assert video.is_live_photo_pair(video_duration=4.5, photo_time=100.0, video_time=100.0) is False
    assert video.is_live_photo_pair(video_duration=2.5, photo_time=100.0, video_time=105.0) is False

    g = video.group_files(
        ["IMG_0001.HEIC", "IMG_0001.MOV", "IMG_0002.JPG", "IMG_0002.MOV"],
        live_meta={
            "IMG_0001.HEIC": {"content_id": "A"}, "IMG_0001.MOV": {"content_id": "A"},
            "IMG_0002.JPG": {"time": 1000.0}, "IMG_0002.MOV": {"time": 1010.0, "duration": 2.0},
        },
    )
    assert g["live_photos"] == [{"photo": "IMG_0001.HEIC", "video": "IMG_0001.MOV"}]
    assert [x["video"] for x in g["videos"]] == ["IMG_0002.MOV"]


def test_read_apple_content_id_from_makernote(tmp_path):
    # 构造带 Apple iOS MakerNote（标签 0x0011）的合成 JPEG
    uuid_bytes = b"11112222-3333-4444-5555-666677778888\x00"
    val_off = 16 + 12  # header(14) + count(2) + 1 entry(12)
    maker = b"Apple iOS\x00\x00\x01MM" + struct.pack(">H", 1) + struct.pack(">HHII", 0x0011, 2, len(uuid_bytes), val_off) + uuid_bytes
    p = tmp_path / "IMG_0001.jpg"
    im = Image.new("RGB", (32, 32), (80, 120, 160))
    exif = Image.Exif()
    exif.get_ifd(0x8769)[0x927C] = maker
    im.save(p, exif=exif)
    assert video.read_apple_content_id(p) == "11112222-3333-4444-5555-666677778888"


def test_detect_timelapse():
    start = datetime(2025, 5, 1, 18, 0, 0)
    good = [
        {"name": f"DJI_{i:04d}.DNG", "taken_at": (start + timedelta(seconds=2 * i)).isoformat(),
         "camera": "DJI Mavic 3", "focal_mm": 24.0, "fnumber": 2.8, "iso": 100 + i // 10, "exposure_s": 0.01}
        for i in range(1, 261)
    ]
    r = video.detect_timelapse(good)
    assert r["is_timelapse"] is True and r["count"] == 260 and r["interval_s"] == 2.0

    # 张数太少 -> 不合
    assert video.detect_timelapse(good[:80])["is_timelapse"] is False
    # 间隔杂乱 -> 不合
    irregular = [dict(f, taken_at=(start + timedelta(seconds=(i * i) % 97 + i * 3)).isoformat()) for i, f in enumerate(good)]
    assert video.detect_timelapse(irregular)["is_timelapse"] is False
    # 编号不连续 -> 不合
    gapped = [dict(f, name=f"DJI_{i * 3:04d}.DNG") for i, f in enumerate(good, 1)]
    assert video.detect_timelapse(gapped)["is_timelapse"] is False
    # 混用不同相机/焦距 -> 不合
    mixed = [dict(f, camera="CamA" if i % 2 else "CamB") for i, f in enumerate(good)]
    assert video.detect_timelapse(mixed)["is_timelapse"] is False


# ---------- 依赖本机 ffmpeg / ffprobe 的端到端测试（现场合成几秒小视频） ----------

@NEED_FFMPEG
def test_probe_direct_play_rotation_hdr_and_tags(tmp_path):
    # 1. 标准 1080p 以内 H.264 8bit + AAC -> 可直接播
    p1 = _synth_video(tmp_path / "ok.mp4", duration=2.0, size="320x180", codec="libx264", pix_fmt="yuv420p", audio="aac",
                      metadata={"creation_time": "2024-05-01T10:00:00Z", "location": "+35.0116+135.7681+042.500/"})
    r1 = video.probe(p1, tools=TOOLS)
    assert (r1["width"], r1["height"], r1["rotation"]) == (320, 180, 0)
    assert r1["codec"] == "h264" and r1["bit_depth"] == 8 and r1["has_audio"] is True and r1["audio_codec"] == "aac"
    assert r1["direct_play"] is True and r1["is_hdr"] is False and r1["duration"] == pytest.approx(2.0, abs=0.2)
    assert r1["place"] == {"lat": 35.0116, "lon": 135.7681, "alt": 42.5, "source": "tag"}
    assert r1["taken"]["at"] == "2024-05-01T19:00:00" and r1["taken"]["source"] == "zone" and r1["taken"]["inferred"] is True

    # 2. 旋转 90 度：宽高互换
    p_rot = _synth_video(tmp_path / "rot.mp4", duration=1.0, size="160x90", rotation=90, audio=None)
    r_rot = video.probe(p_rot, tools=TOOLS)
    assert (r_rot["width"], r_rot["height"]) == (90, 160) and r_rot["rotation"] in (90, 270) and r_rot["direct_play"] is True

    # 3. 10-bit PQ HDR：识别 HDR 且不能直接播
    p_hdr = _synth_video(tmp_path / "hdr.mp4", duration=1.0, size="160x90", pix_fmt="yuv420p10le", hdr="pq", audio=None)
    r_hdr = video.probe(p_hdr, tools=TOOLS)
    assert r_hdr["is_hdr"] is True and r_hdr["hdr"] == "pq" and r_hdr["bit_depth"] == 10 and r_hdr["direct_play"] is False

    # 4. 苹果 QuickTime creationdate + content.identifier（MOV 需要 -movflags use_metadata_tags）
    p_qt = _synth_video(
        tmp_path / "IMG_1001.MOV", duration=1.5, size="160x90", audio=None,
        metadata={"com.apple.quicktime.creationdate": "2025-08-08T08:08:08+0800",
                  "com.apple.quicktime.content.identifier": "LIVE-UUID-99",
                  "com.apple.quicktime.location.ISO6709": "+30.2500+120.1700/"},
        extra_args=["-movflags", "use_metadata_tags"],
    )
    r_qt = video.probe(p_qt, tools=TOOLS)
    assert r_qt["taken"]["at"] == "2025-08-08T08:08:08" and r_qt["taken"]["inferred"] is False and r_qt["taken"]["via"] == "quicktime"
    assert r_qt["content_identifier"] == "LIVE-UUID-99"
    assert r_qt["place"]["lat"] == pytest.approx(30.25)


@NEED_FFMPEG
def test_probe_avchd_mts_avi_msnv_and_ambarella(tmp_path):
    # 1. AVCHD 192 字节 .MTS（H.264 码流内嵌 MDPM SEI）
    h264 = tmp_path / "raw.h264"
    subprocess.run(
        [TOOLS.ffmpeg, "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=64x64:r=10:d=1",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-f", "h264", str(h264)],
        check=True,
    )
    uuid = bytes.fromhex("17ee8c60f84d11d98cd60800200c9a66")
    mdpm = bytes.fromhex("4d44504d0d181020121019071740237000000000")
    sei_nal = b"\x00\x00\x00\x01\x06\x05" + bytes([len(uuid + mdpm)]) + uuid + mdpm + b"\x80"
    h264.write_bytes(sei_nal + h264.read_bytes())
    tmp_mp4 = tmp_path / "00001.mp4"
    ts188 = tmp_path / "00001.ts"
    subprocess.run(
        [TOOLS.ffmpeg, "-y", "-v", "error", "-r", "10", "-f", "h264", "-i", str(h264), "-c", "copy", str(tmp_mp4)],
        check=True,
    )
    subprocess.run(
        [TOOLS.ffmpeg, "-y", "-v", "error", "-i", str(tmp_mp4), "-c", "copy", "-f", "mpegts", str(ts188)],
        check=True,
    )
    raw188 = ts188.read_bytes()
    mts192 = tmp_path / "00001.MTS"
    mts192.write_bytes(b"".join(b"\x00\x00\x00\x01" + raw188[i : i + 188] for i in range(0, len(raw188), 188)))
    r_mts = video.probe(mts192, tools=TOOLS, timezone="Asia/Shanghai")
    assert r_mts["taken"] == {"at": "2012-10-07T17:40:23", "source": "camera", "inferred": False, "via": "avchd_sei", "utc_offset": None}

    # 2. AVI RIFF IDIT（ffprobe 读成 creation_time，按当地时间且来源算相机）
    avi_raw = tmp_path / "MVI_0001.AVI"
    subprocess.run(
        [TOOLS.ffmpeg, "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=64x64:r=10:d=1", "-c:v", "mpeg4", str(avi_raw)],
        check=True,
    )
    buf = avi_raw.read_bytes()
    pos = buf.find(b"hdrl")
    hdrl_size = struct.unpack_from("<I", buf, pos - 4)[0]
    idit_val = b"Fri May 06 14:20:30 2011\n\x00"
    idit = b"IDIT" + struct.pack("<I", len(idit_val)) + idit_val + (b"\x00" if len(idit_val) % 2 else b"")
    ins = pos + hdrl_size
    patched = bytearray(buf[:ins] + idit + buf[ins:])
    struct.pack_into("<I", patched, pos - 4, hdrl_size + len(idit))
    struct.pack_into("<I", patched, 4, len(patched) - 8)
    avi_raw.write_bytes(patched)
    r_avi = video.probe(avi_raw, tools=TOOLS, timezone="Asia/Shanghai")
    assert r_avi["taken"] == {"at": "2011-05-06T14:20:30", "source": "camera", "inferred": False, "via": "creation_time", "utc_offset": None}

    # 3. 索尼 MSNV MP4 与 Ambarella MP4：按当地时间用、仍标成推测
    p_msnv = _synth_video(
        tmp_path / "MAH00001.MP4", duration=1.0, size="64x64", audio=None,
        metadata={"creation_time": "2011-05-06T14:20:30Z"},
        extra_args=["-brand", "MSNV"],
    )
    r_msnv = video.probe(p_msnv, tools=TOOLS, timezone="Asia/Shanghai")
    assert r_msnv["taken"] == {"at": "2011-05-06T14:20:30", "source": "zone", "inferred": True, "via": "creation_time", "utc_offset": None}

    p_amb = _synth_video(
        tmp_path / "AMBA0001.MP4", duration=1.0, size="64x64", audio=None,
        metadata={"creation_time": "2014-08-12T09:15:00Z"},
        extra_args=["-metadata:s:v:0", "handler_name=Ambarella AVC"],
    )
    r_amb = video.probe(p_amb, tools=TOOLS, timezone="Asia/Shanghai")
    assert r_amb["taken"] == {"at": "2014-08-12T09:15:00", "source": "zone", "inferred": True, "via": "creation_time", "utc_offset": None}


@NEED_FFMPEG
def test_probe_errors_and_timeout(tmp_path):
    # 文件不存在
    with pytest.raises(video.VideoError) as e:
        video.probe(tmp_path / "missing.mp4", tools=TOOLS)
    assert e.value.code == "not_found"

    # 坏文件
    bad = tmp_path / "corrupt.mp4"
    bad.write_bytes(b"not a valid video file at all" * 20)
    with pytest.raises(video.VideoError) as e:
        video.probe(bad, tools=TOOLS)
    assert e.value.code in ("corrupt", "truncated")

    # 只拷了一半（截掉尾部 moov）
    full = _synth_video(tmp_path / "full.mp4", duration=2.0, size="160x90", audio=None)
    half = tmp_path / "half.mp4"
    raw = full.read_bytes()
    half.write_bytes(raw[: len(raw) // 2])
    with pytest.raises(video.VideoError) as e:
        video.probe(half, tools=TOOLS)
    assert e.value.code == "truncated"

    # 普通图片（不是视频）
    jpg = make_photo(tmp_path / "pic.jpg", seed=1)
    with pytest.raises(video.VideoError) as e:
        video.probe(jpg, tools=TOOLS)
    assert e.value.code == "not_video"

    # 纯音频文件（没有视频流）
    mp3 = tmp_path / "sound.m4a"
    subprocess.run([TOOLS.ffmpeg, "-y", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono:d=1", "-c:a", "aac", str(mp3)], check=True)
    with pytest.raises(video.VideoError) as e:
        video.probe(mp3, tools=TOOLS)
    assert e.value.code == "not_video"

    # 超时必须杀掉子进程并报 timeout
    slow = make_program(tmp_path / "slow_ffprobe", "import time; time.sleep(30)")
    slow_tools = video.Tools(TOOLS.ffmpeg, slow, "config", "ready", ())
    with pytest.raises(video.VideoError) as e:
        video.probe(full, tools=slow_tools, timeout=0.3)
    assert e.value.code == "timeout"


@NEED_FFMPEG
def test_extract_cover_priority_blank_skip_rotation_and_hdr(tmp_path):
    # 1. 优先用内嵌 mjpeg 封面（红色封面 vs 蓝色正片）
    cover_jpg = tmp_path / "cover_red.jpg"
    Image.new("RGB", (80, 60), (220, 20, 20)).save(cover_jpg, "JPEG")
    p_emb = tmp_path / "with_cover.mp4"
    _synth_video(p_emb, duration=1.5, size="160x90", color="blue", audio=None,
                 extra_input=["-i", str(cover_jpg)],
                 extra_args=["-map", "0:v", "-map", "1:v", "-c:v:1", "copy", "-disposition:v:1", "attached_pic"])
    im_emb = video.extract_cover(p_emb, tools=TOOLS)
    r, g, b = _avg_rgb(im_emb)
    assert r > 180 and b < 60

    # 2. 其次同名 .THM（绿色 THM vs 蓝色正片）
    d2 = tmp_path / "d2"
    p2 = _synth_video(d2 / "clip.mp4", duration=1.5, size="160x90", color="blue", audio=None)
    Image.new("RGB", (80, 60), (20, 210, 20)).save(d2 / "CLIP.THM", "JPEG")
    im2 = video.extract_cover(p2, tools=TOOLS)
    r, g, b = _avg_rgb(im2)
    assert g > 170 and b < 60

    # 3. 其次小副本（黄色 LRF vs 蓝色原片）
    d3 = tmp_path / "d3"
    p3 = _synth_video(d3 / "DJI_0001.MP4", duration=1.5, size="160x90", color="blue", audio=None)
    _synth_video(d3 / "DJI_0001.LRF", duration=1.5, size="160x90", color="yellow", audio=None)
    im3 = video.extract_cover(p3, tools=TOOLS)
    r, g, b = _avg_rgb(im3)
    assert r > 180 and g > 180 and b < 60

    # 4. 黑屏开头 + 彩色后段：跳过 10% 处黑屏，在 3 次内抽到彩色帧
    d4 = tmp_path / "d4"
    d4.mkdir()
    p_black = d4 / "black_intro.mp4"
    subprocess.run([
        TOOLS.ffmpeg, "-y", "-v", "error",
        "-f", "lavfi", "-i", "color=c=black:s=160x90:r=10:d=1.5",
        "-f", "lavfi", "-i", "color=c=red:s=160x90:r=10:d=4.5",
        "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]", "-map", "[v]",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(p_black),
    ], check=True)
    im4 = video.extract_cover(p_black, tools=TOOLS)
    r, g, b = _avg_rgb(im4)
    assert r > 150 and g < 60

    # 4b. 白屏开头 + 彩色后段：跳过 10% 处白屏，在 3 次内抽到彩色帧
    p_white = d4 / "white_intro.mp4"
    subprocess.run([
        TOOLS.ffmpeg, "-y", "-v", "error",
        "-f", "lavfi", "-i", "color=c=white:s=160x90:r=10:d=1.5",
        "-f", "lavfi", "-i", "color=c=blue:s=160x90:r=10:d=4.5",
        "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]", "-map", "[v]",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(p_white),
    ], check=True)
    im4w = video.extract_cover(p_white, tools=TOOLS)
    r, g, b = _avg_rgb(im4w)
    assert b > 150 and r < 60

    # 5. 旋转视频封面方向正确
    p_rot = _synth_video(tmp_path / "rot_cover.mp4", duration=1.0, size="160x90", color="green", rotation=90, audio=None)
    im_rot = video.extract_cover(p_rot, tools=TOOLS)
    assert im_rot.size == (90, 160)

    # 6. HDR (PQ 与 HLG) 正常转成 SDR RGB 图像
    for kind in ("pq", "hlg"):
        p_hdr = _synth_video(tmp_path / f"hdr_{kind}.mp4", duration=1.0, size="160x90", color="orange", hdr=kind, audio=None)
        info_hdr = video.probe(p_hdr, tools=TOOLS)
        assert info_hdr["is_hdr"] is True and info_hdr["hdr"] == kind
        im_hdr = video.extract_cover(p_hdr, tools=TOOLS, info=info_hdr)
        assert im_hdr.mode == "RGB" and im_hdr.size == (160, 90)
        assert not video._is_blank(im_hdr)

    # 确认原片目录里没有多写任何临时文件
    assert sorted(p.name for p in d4.iterdir()) == ["black_intro.mp4", "white_intro.mp4"]


@NEED_FFMPEG
def test_group_directory_live_photo_by_content_identifier(tmp_path):
    d = tmp_path / "live"
    d.mkdir()
    for stem, photo_id, mov_id in (("IMG_0001", "LIVE-SAME", "LIVE-SAME"), ("IMG_0002", "LIVE-A", "LIVE-B")):
        uuid_bytes = photo_id.encode("ascii") + b"\x00"
        maker = b"Apple iOS\x00\x00\x01MM" + struct.pack(">H", 1) + struct.pack(">HHII", 0x0011, 2, len(uuid_bytes), 28) + uuid_bytes
        exif = Image.Exif()
        exif.get_ifd(0x8769)[0x927C] = maker
        Image.new("RGB", (32, 32), (100, 100, 100)).save(d / f"{stem}.JPG", exif=exif)
        _synth_video(d / f"{stem}.MOV", duration=1.5, size="160x90", audio=None,
                     metadata={"com.apple.quicktime.content.identifier": mov_id}, extra_args=["-movflags", "use_metadata_tags"])
    g = video.group_directory(d, tools=TOOLS)
    assert g["live_photos"] == [{"photo": "IMG_0001.JPG", "video": "IMG_0001.MOV"}]
    assert [x["video"] for x in g["videos"]] == ["IMG_0002.MOV"]


@NEED_FFMPEG
def test_cli_outputs_json_for_file_and_directory(tmp_path):
    d = tmp_path / "clipdir"
    p = _synth_video(d / "GX010009.MP4", duration=1.2, size="160x90", audio=None)
    _synth_video(d / "GL010009.LRV", duration=1.2, size="160x90", audio=None)
    res = subprocess.run([sys.executable, "-m", "pinejay.video", str(p), str(d)], capture_output=True, text=True, check=True)
    lines = [json.loads(line) for line in res.stdout.strip().splitlines()]
    assert len(lines) == 2
    assert lines[0]["width"] == 160 and lines[0]["companions"]["proxy"] == "GL010009.LRV"
    assert lines[1]["kind"] == "directory" and lines[1]["videos"][0]["proxies"] == ["GL010009.LRV"]
