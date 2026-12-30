"""将用户的整理结果（星标、相册、人名、说明、修改过的时间和地点）流式打包成 zip 下载。

全程边读库边压缩输出，不在内存里攒整份 zip，也不写临时大文件；只读数据库，绝不碰照片文件夹。
支持 UTF-8 文件名（flag 0x0800）、流式数据描述符（flag 0x0008）以及条目数超 65535 时的 ZIP64。
"""
import csv
import io
import os
import re
import sqlite3
import struct
import time
import zlib
from collections import defaultdict
from collections.abc import Iterator
from datetime import datetime
from xml.sax.saxutils import escape as xml_escape

from . import compare, folders

CHUNK_BYTES = 64 * 1024
BATCH_ROWS = 1000
ZIP_UTF8 = 0x0800
ZIP_DATA_DESC = 0x0008
ZIP_DEFLATE = 8
ZIP64_LIMIT_ENTRIES = 0xFFFF
ZIP64_LIMIT_SIZE = 0xFFFFFFFF

# XML 1.0 非法控制字符（保留 \t \n \r）
_BAD_XML_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")

TIME_SOURCE_LABELS = {
    "camera": "照片自带",
    "manual": "你改过的",
    "clock": "你改过的",
    "zone": "推测的",
    "folder": "推测的",
    "file": "推测的",
}

PLACE_SOURCE_LABELS = {
    "gps": "照片自带",
    "manual": "你改过的",
    "nearby": "推测的",
    "model": "推测的",
}

README_TEXT = """RawLab Photos 整理结果导出说明
================================

本压缩包只包含你在 RawLab Photos 里整理的信息，不包含照片和视频原文件。

一、压缩包里的文件
------------------
1. 照片.csv
   记录库里每张照片/视频的文件夹、相对位置、星标、相册、人名、说明、时间与时间来源、
   地点、纬度、经度与地点来源。文件带有 UTF-8 BOM，可直接用 Excel、Numbers 或 LibreOffice 打开。
   时间与地点来源说明：
   - 照片自带：来自照片原文件里的拍摄时间或 GPS 坐标
   - 你改过的：你在 RawLab Photos 里手动修改过的时间、相机校时或地点
   - 推测的：由 RawLab Photos 根据文件夹名、文件时间、相邻照片或模型推测得出

2. 相册.csv
   记录每个手动相册的相册名、说明、照片顺序和所在位置（文件夹、相对位置）；
   还没有放照片的空相册也会保留一行，留住相册名和说明。

3. xmp/
   按原来的文件夹结构，为整理过的照片（加过星标、放进相册、标了人名、写过说明、
   或手动改过时间/地点）各生成一份标准 XMP 附属文件：
   - 星标写入 xmp:Rating（5）
   - 相册名和人名写入 dc:subject，人名另写入 Iptc4xmpExt:PersonInImage
   - 说明写入 dc:description
   - 只有你手动改过的时间（exif:DateTimeOriginal / photoshop:DateCreated）和地点
     （photoshop:Country / State / City 与 exif:GPSLatitude / GPSLongitude）会写入，
     照片自带或推测的不会写入。
   - 命名规则：有 RAW 原片的叫“主干.xmp”（例如 IMG_0001.xmp）；没有 RAW 的叫“完整文件名.xmp”
     （例如 IMG_0001.JPG.xmp）。

二、怎么让 Lightroom 或 digiKam 读到这些 XMP
--------------------------------------------
开始前建议先备份原照片文件夹。把 xmp/<文件夹名>/ 下的 .xmp 文件按对应的子目录结构复制到原照片旁边
（与对应的照片文件放在同一个目录下）。

1. Adobe Lightroom Classic
   - RAW 照片（IMG_0001.xmp）：把 .xmp 放到对应 RAW 旁边后，在图库中选中照片，点击菜单
     “元数据 -> 从文件读取元数据”（Metadata -> Read Metadata from Files），即可读入星标、
     关键字、说明、人名及修改过的时间和地点。
   - JPEG / HEIC / PNG 照片：Lightroom Classic 默认直接读写照片内嵌元数据，不会主动读取
     IMG_0001.JPG.xmp 附属文件。如需写入照片内部，可先用副本测试后通过 ExifTool 合并：
     exiftool -tagsfromfile IMG_0001.JPG.xmp -all:all IMG_0001.JPG

2. digiKam
   - digiKam 支持“完整文件名.xmp”（如 IMG_0001.JPG.xmp），也兼容 Adobe 的“主干.xmp”
     （如 IMG_0001.xmp）。
   - 打开“设置 -> 配置 digiKam -> 元数据 -> 附属文件（Sidecars）”，勾选“从附属文件读取”
     （Read from sidecar files）。
   - 将 .xmp 放到原照片旁边后，选中照片点击菜单“项目 -> 从文件重新读取元数据”
     （Item -> Reread Metadata From File）。
"""


def _dos_datetime(ts: float | None = None) -> tuple[int, int]:
    lt = time.localtime(ts)
    year = max(1980, min(2107, lt.tm_year))
    dos_date = ((year - 1980) << 9) | (lt.tm_mon << 5) | lt.tm_mday
    dos_time = (lt.tm_hour << 11) | (lt.tm_min << 5) | (lt.tm_sec // 2)
    return dos_time, dos_date


class _StreamZip:
    """极简流式 ZIP 生成器：每个条目边压缩边 yield，只记录中央目录所需的极小元信息。"""

    def __init__(self):
        self._offset = 0
        self._entries: list[tuple[bytes, int, int, int, int, int, int, int, int]] = []
        self._dos_time, self._dos_date = _dos_datetime()

    def _emit(self, data: bytes) -> bytes:
        self._offset += len(data)
        return data

    def write_bytes(self, arcname: str, payload: bytes) -> Iterator[bytes]:
        name_b = arcname.encode("utf-8")
        local_offset = self._offset
        crc = zlib.crc32(payload) & 0xFFFFFFFF
        uncomp_size = len(payload)
        comp = zlib.compressobj(6, zlib.DEFLATED, -15)
        compressed = comp.compress(payload) + comp.flush()
        comp_size = len(compressed)
        flags = ZIP_UTF8
        header = struct.pack(
            "<4sHHHHHIIIHH",
            b"PK\x03\x04", 20, flags, ZIP_DEFLATE,
            self._dos_time, self._dos_date, crc, comp_size, uncomp_size,
            len(name_b), 0,
        )
        yield self._emit(header + name_b + compressed)
        self._entries.append((name_b, flags, ZIP_DEFLATE, self._dos_time, self._dos_date, crc, comp_size, uncomp_size, local_offset))

    def write_stream(self, arcname: str, chunks: Iterator[bytes], *, level: int = 6, size: int = 0, mtime: float | None = None) -> Iterator[bytes]:
        """level=0 不压缩（照片本来就压过）；size 是事先知道的大小，快到 4 GB 时改用 64 位的长度。"""
        name_b = arcname.encode("utf-8")
        local_offset = self._offset
        flags = ZIP_UTF8 | ZIP_DATA_DESC
        dos_time, dos_date = (self._dos_time, self._dos_date) if mtime is None else _dos_datetime(mtime)
        big = size >= ZIP64_LIMIT_SIZE - (64 << 20)  # 不压缩时每 64 KB 多几个字节，留出余量
        extra, hole = (struct.pack("<HHQQ", 0x0001, 16, 0, 0), ZIP64_LIMIT_SIZE) if big else (b"", 0)
        # 流式条目先发长度与 CRC 为 0 的本地头，结束后跟 16/24 字节数据描述符
        header = struct.pack(
            "<4sHHHHHIIIHH",
            b"PK\x03\x04", 45 if big else 20, flags, ZIP_DEFLATE,
            dos_time, dos_date, 0, hole, hole,
            len(name_b), len(extra),
        )
        yield self._emit(header + name_b + extra)

        comp = zlib.compressobj(level, zlib.DEFLATED, -15)
        crc = 0
        uncomp_size = 0
        comp_size = 0
        for raw in chunks:
            if not raw:
                continue
            crc = zlib.crc32(raw, crc) & 0xFFFFFFFF
            uncomp_size += len(raw)
            out = comp.compress(raw)
            if out:
                comp_size += len(out)
                yield self._emit(out)
        tail = comp.flush()
        if tail:
            comp_size += len(tail)
            yield self._emit(tail)

        desc = struct.pack("<4sIQQ" if big else "<4sIII", b"PK\x07\x08", crc, comp_size, uncomp_size)
        yield self._emit(desc)
        self._entries.append((name_b, flags, ZIP_DEFLATE, dos_time, dos_date, crc, comp_size, uncomp_size, local_offset))

    def finish(self) -> Iterator[bytes]:
        cd_offset = self._offset
        cd_size = 0
        buf = bytearray()
        for name_b, flags, method, dtime, ddate, crc, comp_size, uncomp_size, local_offset in self._entries:
            need_z64 = local_offset >= ZIP64_LIMIT_SIZE or comp_size >= ZIP64_LIMIT_SIZE or uncomp_size >= ZIP64_LIMIT_SIZE
            extra = b""
            c_sz, u_sz, l_off = comp_size, uncomp_size, local_offset
            ver_needed = 20
            if need_z64:
                ver_needed = 45
                fields = []
                if u_sz >= ZIP64_LIMIT_SIZE:
                    fields.append(uncomp_size)
                    u_sz = ZIP64_LIMIT_SIZE
                if c_sz >= ZIP64_LIMIT_SIZE:
                    fields.append(comp_size)
                    c_sz = ZIP64_LIMIT_SIZE
                if l_off >= ZIP64_LIMIT_SIZE:
                    fields.append(local_offset)
                    l_off = ZIP64_LIMIT_SIZE
                extra = struct.pack("<HH" + "Q" * len(fields), 0x0001, 8 * len(fields), *fields)
            entry = struct.pack(
                "<4sHHHHHHIIIHHHHHII",
                b"PK\x01\x02", 45 if need_z64 else 20, ver_needed, flags, method,
                dtime, ddate, crc, c_sz, u_sz,
                len(name_b), len(extra), 0, 0, 0, 0, l_off,
            ) + name_b + extra
            buf.extend(entry)
            cd_size += len(entry)
            if len(buf) >= CHUNK_BYTES:
                yield self._emit(bytes(buf))
                buf.clear()
        if buf:
            yield self._emit(bytes(buf))
            buf.clear()

        count = len(self._entries)
        need_z64_eocd = count >= ZIP64_LIMIT_ENTRIES or cd_size >= ZIP64_LIMIT_SIZE or cd_offset >= ZIP64_LIMIT_SIZE
        if need_z64_eocd:
            z64_eocd_offset = self._offset
            z64_eocd = struct.pack(
                "<4sQHHIIQQQQ",
                b"PK\x06\x06", 44, 45, 45, 0, 0, count, count, cd_size, cd_offset,
            )
            z64_locator = struct.pack("<4sIQI", b"PK\x06\x07", 0, z64_eocd_offset, 1)
            yield self._emit(z64_eocd + z64_locator)

        eocd = struct.pack(
            "<4sHHHHIIH",
            b"PK\x05\x06", 0, 0,
            min(count, ZIP64_LIMIT_ENTRIES),
            min(count, ZIP64_LIMIT_ENTRIES),
            min(cd_size, ZIP64_LIMIT_SIZE),
            min(cd_offset, ZIP64_LIMIT_SIZE),
            0,
        )
        yield self._emit(eocd)


def _xml_text(value: str) -> str:
    return xml_escape(_BAD_XML_CTRL.sub("", value), {'"': "&quot;", "'": "&apos;"})


def _xmp_gps(value: float, pos: str, neg: str) -> str:
    hemi = pos if value >= 0 else neg
    av = abs(value)
    deg = int(av)
    minutes = (av - deg) * 60.0
    return f"{deg},{minutes:.6f}{hemi}"


def _format_place(country: str | None, province: str | None, city: str | None) -> str:
    parts: list[str] = []
    for p in (country, province, city):
        if p and p not in parts:
            parts.append(p)
    return " ".join(parts)


def _safe_folder_segment(name: str, fid: int, used: set[str]) -> str:
    clean = name.replace("/", "_").replace("\\", "_").replace("\x00", "").strip()
    if not clean or clean in (".", ".."):
        clean = f"folder-{fid}"
    seg = clean
    if seg in used:
        seg = f"{clean} ({fid})"
    used.add(seg)
    return seg


def xmp_filename(primary_name: str, has_raw: bool) -> str:
    """有 RAW 用主干.xmp（Lightroom/Bridge 认），无 RAW 用完整文件名.xmp。"""
    if has_raw:
        stem, dot, _ext = primary_name.rpartition(".")
        base = stem if dot and stem else primary_name
        return f"{base}.xmp"
    return f"{primary_name}.xmp"


def build_xmp(*, starred: bool, albums: list[str], people: list[str], description: str | None,
              manual_time: str | None, manual_place: dict | None) -> bytes:
    """生成符合 Adobe XMP / IPTC Extension 规范、可被 exiftool / Lightroom / digiKam 读取的 XMP。"""
    lines = [
        '<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>',
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">',
        ' <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">',
        '  <rdf:Description rdf:about=""',
        '    xmlns:xmp="http://ns.adobe.com/xap/1.0/"',
        '    xmlns:dc="http://purl.org/dc/elements/1.1/"',
        '    xmlns:exif="http://ns.adobe.com/exif/1.0/"',
        '    xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/"',
        '    xmlns:Iptc4xmpExt="http://iptc.org/std/Iptc4xmpExt/2008-02-29/">',
    ]
    if starred:
        lines.append("   <xmp:Rating>5</xmp:Rating>")

    subjects = list(dict.fromkeys([*albums, *people]))
    if subjects:
        lines.append("   <dc:subject><rdf:Bag>")
        for s in subjects:
            lines.append(f"    <rdf:li>{_xml_text(s)}</rdf:li>")
        lines.append("   </rdf:Bag></dc:subject>")

    if people:
        lines.append("   <Iptc4xmpExt:PersonInImage><rdf:Bag>")
        for person in dict.fromkeys(people):
            lines.append(f"    <rdf:li>{_xml_text(person)}</rdf:li>")
        lines.append("   </rdf:Bag></Iptc4xmpExt:PersonInImage>")

    if description:
        lines.append(f'   <dc:description><rdf:Alt><rdf:li xml:lang="x-default">{_xml_text(description)}</rdf:li></rdf:Alt></dc:description>')

    if manual_time:
        t_val = _xml_text(manual_time)
        lines.append(f"   <exif:DateTimeOriginal>{t_val}</exif:DateTimeOriginal>")
        lines.append(f"   <photoshop:DateCreated>{t_val}</photoshop:DateCreated>")

    if manual_place:
        if manual_place.get("country"):
            lines.append(f"   <photoshop:Country>{_xml_text(manual_place['country'])}</photoshop:Country>")
        if manual_place.get("province"):
            lines.append(f"   <photoshop:State>{_xml_text(manual_place['province'])}</photoshop:State>")
        if manual_place.get("city"):
            lines.append(f"   <photoshop:City>{_xml_text(manual_place['city'])}</photoshop:City>")
        if manual_place.get("lat") is not None and manual_place.get("lon") is not None:
            lines.append(f"   <exif:GPSLatitude>{_xmp_gps(float(manual_place['lat']), 'N', 'S')}</exif:GPSLatitude>")
            lines.append(f"   <exif:GPSLongitude>{_xmp_gps(float(manual_place['lon']), 'E', 'W')}</exif:GPSLongitude>")

    lines.extend([
        "  </rdf:Description>",
        " </rdf:RDF>",
        "</x:xmpmeta>",
        '<?xpacket end="w"?>',
        "",
    ])
    return "\n".join(lines).encode("utf-8")


def _open_readonly_conn(store) -> sqlite3.Connection:
    # Starlette 的 StreamingResponse 可能在不同线程池线程间轮流推进生成器，
    # 独立连接 + check_same_thread=False 且由单个生成器顺序访问，避免跨线程报错。
    conn = sqlite3.connect(store.cfg.library_db, timeout=30, check_same_thread=False)
    conn.execute("ATTACH DATABASE ? AS u", (str(store.cfg.user_db),))
    conn.row_factory = sqlite3.Row
    return conn


class _Numeric(str):
    """已格式化好的纯数字文本（如负经纬度），写入 CSV 时不走公式转义。"""


def _csv_chunk_stream(header: list[str], rows_iter: Iterator[list]) -> Iterator[bytes]:
    buf = io.StringIO()
    buf.write("\ufeff")  # UTF-8 BOM
    writer = csv.writer(buf)
    writer.writerow(header)
    for row in rows_iter:
        writer.writerow([compare.excel_safe(v) if type(v) is str else v for v in row])
        if buf.tell() >= CHUNK_BYTES:
            yield buf.getvalue().encode("utf-8")
            buf.seek(0)
            buf.truncate(0)
    if buf.tell() > 0:
        yield buf.getvalue().encode("utf-8")


def filename() -> str:
    return f"rawlab-photos-export-{datetime.now().astimezone().strftime('%Y%m%d')}.zip"


def _read(path, size: int) -> Iterator[bytes]:
    """按登记的大小读；中途变短就断开，让浏览器报下载失败，不交出一份坏文件。"""
    left = size
    with open(path, "rb") as f:
        while left:
            data = f.read(min(left, 1 << 20))
            if not data:
                raise OSError(f"文件在下载途中变短了：{path}")
            left -= len(data)
            yield data


def originals_zip(found: list, missing: list[tuple[str, str]]) -> Iterator[bytes]:
    """把几张照片的原文件打成一包。重名的加序号；拿不到的写进清单，不悄悄少给。"""
    zipper, used = _StreamZip(), set()
    for f in found:
        stem, ext = os.path.splitext(f.name)
        name, n = f.name, 1
        while name.casefold() in used:
            n += 1
            name = f"{stem} ({n}){ext}"
        used.add(name.casefold())
        yield from zipper.write_stream(name, _read(f.path, f.stat.st_size), level=0, size=f.stat.st_size, mtime=f.stat.st_mtime)
    if missing:
        text = "\r\n".join(["下面这些文件没能放进来：", "", *(f"{name}：{why}" for name, why in missing), ""])
        yield from zipper.write_bytes("没有下载到的文件.txt", b"\xef\xbb\xbf" + text.encode())
    yield from zipper.finish()


def stream_zip(store) -> Iterator[bytes]:
    """流式产出完整导出 ZIP：照片.csv、相册.csv、xmp/、说明.txt。"""
    conn = _open_readonly_conn(store)
    try:
        folder_rows = folders.rows(conn, include_removed=True)
        folder_label: dict[int, str] = {}
        folder_seg: dict[int, str] = {}
        used_segs: set[str] = set()
        for f in folder_rows:
            name = f["name"] or f["path"]
            folder_label[f["id"]] = name
            folder_seg[f["id"]] = _safe_folder_segment(name, f["id"], used_segs)

        starred_ids = {
            r[0] for r in conn.execute(
                "SELECT l.photo_id FROM u.links l JOIN u.marks k ON k.id=l.mark_id WHERE k.starred_at IS NOT NULL"
            )
        }
        photo_albums: dict[int, list[str]] = defaultdict(list)
        for r in conn.execute(
            """SELECT l.photo_id, a.title FROM u.album_items ai
               JOIN u.albums a ON a.id=ai.album_id
               JOIN u.links l ON l.mark_id=ai.mark_id
               WHERE a.filters IS NULL
               ORDER BY a.position, a.id"""
        ):
            photo_albums[r["photo_id"]].append(r["title"])

        content_people: dict[int, list[str]] = defaultdict(list)
        for r in conn.execute(
            """SELECT fa.content_id, k.name FROM faces fa
               JOIN u.people k ON k.id=fa.person_id
               WHERE k.name IS NOT NULL AND k.hidden=0
               GROUP BY fa.content_id, k.id
               ORDER BY MIN(fa.x)"""
        ):
            content_people[r["content_id"]].append(r["name"])

        zipper = _StreamZip()

        # 1. 照片.csv（流式分批读库，不把全库加载进内存）
        def photo_csv_rows():
            cur = conn.execute(
                """SELECT p.id, p.folder_id, p.content_id, p.taken_at, p.taken_src, p.description,
                          COALESCE(mf.rel_path, pf.rel_path, '') AS rel_path,
                          g.source AS place_source, g.country, g.province, g.city, g.lat, g.lon
                   FROM photos p
                   LEFT JOIN files mf ON mf.id=p.meta_file_id
                   LEFT JOIN files pf ON pf.id=p.preview_file_id
                   LEFT JOIN places g ON g.photo_id=p.id
                   ORDER BY p.folder_id, rel_path, p.id"""
            )
            while batch := cur.fetchmany(BATCH_ROWS):
                for r in batch:
                    pid = r["id"]
                    cid = r["content_id"]
                    albs = photo_albums.get(pid) or []
                    ppl = content_people.get(cid) if cid is not None else None
                    yield [
                        folder_label.get(r["folder_id"], f"#{r['folder_id']}"),
                        r["rel_path"],
                        "是" if pid in starred_ids else "",
                        "; ".join(albs),
                        "; ".join(ppl or ()),
                        r["description"] or "",
                        r["taken_at"] or "",
                        TIME_SOURCE_LABELS.get(r["taken_src"], r["taken_src"] or ""),
                        _format_place(r["country"], r["province"], r["city"]),
                        "" if r["lat"] is None else _Numeric(f"{r['lat']:.6f}"),
                        "" if r["lon"] is None else _Numeric(f"{r['lon']:.6f}"),
                        PLACE_SOURCE_LABELS.get(r["place_source"], ""),
                    ]

        yield from zipper.write_stream(
            "照片.csv",
            _csv_chunk_stream(
                ["文件夹", "相对位置", "星标", "相册", "人名", "说明", "时间", "时间来源", "地点", "纬度", "经度", "地点来源"],
                photo_csv_rows(),
            ),
        )

        # 2. 相册.csv（手动相册按顺序导出，含说明；空相册也保留一行；离线照片回退到 mark_files）
        def album_csv_rows():
            cur = conn.execute(
                """SELECT a.id AS album_id, a.title, a.description, ai.mark_id,
                          COALESCE(p.folder_id, (SELECT mf2.folder_id FROM u.mark_files mf2 WHERE mf2.mark_id=ai.mark_id LIMIT 1)) AS folder_id,
                          COALESCE(mf.rel_path, pf.rel_path,
                                   (SELECT mf2.rel_path FROM u.mark_files mf2 WHERE mf2.mark_id=ai.mark_id LIMIT 1), '') AS rel_path
                   FROM u.albums a
                   LEFT JOIN u.album_items ai ON ai.album_id=a.id
                   LEFT JOIN u.links l ON l.mark_id=ai.mark_id
                   LEFT JOIN photos p ON p.id=l.photo_id
                   LEFT JOIN files mf ON mf.id=p.meta_file_id
                   LEFT JOIN files pf ON pf.id=p.preview_file_id
                   WHERE a.filters IS NULL
                   ORDER BY a.position, a.id, ai.position, ai.added_at"""
            )
            seq_by_album: dict[int, int] = defaultdict(int)
            while batch := cur.fetchmany(BATCH_ROWS):
                for r in batch:
                    desc = r["description"] or ""
                    if r["mark_id"] is None:
                        yield [r["title"], desc, "", "", ""]
                        continue
                    aid = r["album_id"]
                    seq_by_album[aid] += 1
                    fid = r["folder_id"]
                    yield [
                        r["title"],
                        desc,
                        seq_by_album[aid],
                        folder_label.get(fid, f"#{fid}") if fid is not None else "",
                        r["rel_path"],
                    ]

        yield from zipper.write_stream(
            "相册.csv",
            _csv_chunk_stream(["相册名", "说明", "顺序", "文件夹", "相对位置"], album_csv_rows()),
        )

        # 3. xmp/：仅给整理过的照片生成，按原文件夹结构存放
        seen_xmp_paths: set[str] = set()
        cur = conn.execute(
            """SELECT p.id, p.folder_id, p.dir, p.has_raw, p.content_id, p.taken_at, p.taken_src, p.description,
                      COALESCE(mf.name, pf.name, p.stem) AS primary_name,
                      g.source AS place_source, g.country, g.province, g.city, g.lat, g.lon
               FROM photos p
               LEFT JOIN files mf ON mf.id=p.meta_file_id
               LEFT JOIN files pf ON pf.id=p.preview_file_id
               LEFT JOIN places g ON g.photo_id=p.id
               ORDER BY p.folder_id, p.dir, p.id"""
        )
        while batch := cur.fetchmany(BATCH_ROWS):
            for r in batch:
                pid = r["id"]
                cid = r["content_id"]
                starred = pid in starred_ids
                albs = photo_albums.get(pid) or []
                ppl = (content_people.get(cid) or []) if cid is not None else []
                desc = r["description"] or None
                manual_time = r["taken_at"] if r["taken_src"] in ("manual", "clock") else None
                manual_place = (
                    {"country": r["country"], "province": r["province"], "city": r["city"], "lat": r["lat"], "lon": r["lon"]}
                    if r["place_source"] == "manual"
                    else None
                )
                if not (starred or albs or ppl or desc or manual_time or manual_place):
                    continue
                xmp_name = xmp_filename(r["primary_name"], bool(r["has_raw"]))
                fseg = folder_seg.get(r["folder_id"], f"folder-{r['folder_id']}")
                sub = r["dir"].strip("/")
                arc = f"xmp/{fseg}/{sub}/{xmp_name}" if sub else f"xmp/{fseg}/{xmp_name}"
                # 万一极少见的大小写/衍生文件撞名，补序号避免覆盖
                if arc in seen_xmp_paths:
                    stem, dot, ext = arc.rpartition(".")
                    arc = f"{stem}_{pid}.{ext}" if dot else f"{arc}_{pid}"
                seen_xmp_paths.add(arc)
                payload = build_xmp(
                    starred=starred, albums=albs, people=ppl,
                    description=desc, manual_time=manual_time, manual_place=manual_place,
                )
                yield from zipper.write_bytes(arc, payload)

        # 4. 说明.txt
        yield from zipper.write_bytes("说明.txt", README_TEXT.encode("utf-8"))

        # 5. 中央目录与结尾
        yield from zipper.finish()
    finally:
        conn.close()
