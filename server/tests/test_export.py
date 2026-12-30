"""整理结果导出测试：流式 zip、照片.csv、相册.csv、XMP 规则、特殊字符/公式防护、exiftool 实测与权限。"""
import csv
import io
import json
import os
import shutil
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import numpy as np
import pytest

from pinejay import export, geo, settings, userdata
from pinejay.store import now

from .conftest import make_photo


def _find_exiftool() -> str | None:
    return shutil.which(os.environ.get("PINEJAY_EXIFTOOL") or "exiftool")


def test_export_zip_csv_xmp_and_exiftool_readback(library, client, tmp_path):
    # 1) RAW + JPEG 组合，含特殊字符、中文、表情、全套整理信息（星标、相册、人名、说明、手动改时间与地点）
    make_photo(library.root / "京都 🌸/IMG_0001.JPG", seed=1, taken="2024-05-01T10:00:00", gps=(39.9, 116.4))
    (library.root / "京都 🌸/IMG_0001.ARW").write_bytes(b"RAW-DATA-0001" * 100)
    # 2) 纯 JPEG，含人名带逗号/引号/换行，及公式开头说明，且时间来自文件推测、地点来自模型推测（不能写进 XMP）
    make_photo(library.root / "普通/IMG_0002.JPG", seed=2, taken=None)
    # 3) 未整理过的照片：进 照片.csv，但不生成 XMP
    make_photo(library.root / "普通/untouched.jpg", seed=3, taken="2024-05-03T09:00:00", gps=(35.0116, 135.7681))
    library.index()

    p1 = library.id("京都 🌸/IMG_0001.ARW")
    p2 = library.id("普通/IMG_0002.JPG")
    p3 = library.id("普通/untouched.jpg")

    # 给 p1 打星、改说明、改时间、改地点、加相册、加人物
    userdata.set_star(library.store, [p1], True)
    userdata.set_field(library.store, p1, "description", '晴天 & 樱花 <"真美">')
    with library.store.tx() as c:
        c.execute("UPDATE photos SET taken_at='2024-05-01T18:30:00', taken_src='manual' WHERE id=?", (p1,))
        c.execute(
            "INSERT OR REPLACE INTO places(photo_id, source, lat, lon, country, province, city) VALUES(?, 'manual', 35.0116, 135.7681, '日本', '京都府', '京都')",
            (p1,),
        )
        # 给 p2 设模型推测地点（绝对不能写入 XMP）和公式开头的说明
        c.execute(
            "INSERT OR REPLACE INTO places(photo_id, source, lat, lon, country, province, city) VALUES(?, 'model', 31.23, 121.47, '中国', '上海', '上海')",
            (p2,),
        )
    userdata.set_field(library.store, p2, "description", "=SUM(A1:A2)")

    alb_id = userdata.create_album(library.store, "京都行, 2024", [p2, p1])
    # 人物：含普通人名、以及带逗号/引号/换行/公式符号的人名
    with library.store.tx() as c:
        c1 = c.execute("SELECT content_id FROM photos WHERE id=?", (p1,)).fetchone()[0]
        c2 = c.execute("SELECT content_id FROM photos WHERE id=?", (p2,)).fetchone()[0]
        per1 = c.execute("INSERT INTO u.people(name, hidden, created_at) VALUES('小明', 0, ?)", (now(),)).lastrowid
        per2 = c.execute("INSERT INTO u.people(name, hidden, created_at) VALUES(?, 0, ?)", ('=王, "小"\n红', now())).lastrowid
        vec = np.ones(128, dtype=np.float32).tobytes()
        c.execute("INSERT INTO faces(content_id, x, y, w, h, score, vec, person_id) VALUES(?, 0.1, 0.1, 0.2, 0.2, 0.99, ?, ?)", (c1, vec, per1))
        c.execute("INSERT INTO faces(content_id, x, y, w, h, score, vec, person_id) VALUES(?, 0.2, 0.1, 0.2, 0.2, 0.99, ?, ?)", (c2, vec, per2))
    settings.update(library.store, {"people_enabled": True})

    # 下载流式 zip
    resp = client.get("/api/v1/backups/export")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/zip"
    assert "rawlab-photos-export-" in resp.headers["content-disposition"]

    zf = zipfile.ZipFile(io.BytesIO(resp.content))
    assert zf.testzip() is None
    names = set(zf.namelist())
    assert {"照片.csv", "相册.csv", "说明.txt"} <= names
    # 有 RAW 的叫 IMG_0001.xmp，无 RAW 的叫 IMG_0002.JPG.xmp；未整理的 untouched.jpg 不生成 XMP
    assert "xmp/photos/京都 🌸/IMG_0001.xmp" in names
    assert "xmp/photos/普通/IMG_0002.JPG.xmp" in names
    assert not any("untouched" in n for n in names)

    # 校验 照片.csv：带 BOM、来源列准确、公式注入防护、含逗号引号换行不乱列
    raw_photos_csv = zf.read("照片.csv")
    assert raw_photos_csv.startswith(b"\xef\xbb\xbf")
    photo_rows = list(csv.reader(io.StringIO(raw_photos_csv.decode("utf-8-sig"))))
    header = photo_rows[0]
    assert header == ["文件夹", "相对位置", "星标", "相册", "人名", "说明", "时间", "时间来源", "地点", "纬度", "经度", "地点来源"]
    by_rel = {row[1]: dict(zip(header, row)) for row in photo_rows[1:]}
    assert len(by_rel) == 3

    r1 = by_rel["京都 🌸/IMG_0001.ARW"]
    assert r1["星标"] == "是"
    assert r1["相册"] == "京都行, 2024"
    assert r1["人名"] == "小明"
    assert r1["说明"] == '晴天 & 樱花 <"真美">'
    assert r1["时间"] == "2024-05-01T18:30:00" and r1["时间来源"] == "你改过的"
    assert r1["地点"] == "日本 京都府 京都" and r1["地点来源"] == "你改过的"

    r2 = by_rel["普通/IMG_0002.JPG"]
    assert r2["星标"] == ""
    assert r2["人名"] == '\'=王, "小"\n红'  # 公式开头转义，逗号引号换行完整保留在一列
    assert r2["说明"] == "'=SUM(A1:A2)"
    assert r2["时间来源"] == "推测的"
    assert r2["地点来源"] == "推测的"

    r3 = by_rel["普通/untouched.jpg"]
    assert r3["时间来源"] == "照片自带"
    assert r3["地点来源"] == "照片自带"

    # 校验 相册.csv：带 BOM、含说明列、顺序与手动相册一致（p2 在前，p1 在后）
    raw_albums_csv = zf.read("相册.csv")
    assert raw_albums_csv.startswith(b"\xef\xbb\xbf")
    alb_rows = list(csv.reader(io.StringIO(raw_albums_csv.decode("utf-8-sig"))))
    assert alb_rows[0] == ["相册名", "说明", "顺序", "文件夹", "相对位置"]
    assert [(row[0], row[1], row[2], row[4]) for row in alb_rows[1:]] == [
        ("京都行, 2024", "", "1", "普通/IMG_0002.JPG"),
        ("京都行, 2024", "", "2", "京都 🌸/IMG_0001.ARW"),
    ]

    # 校验 说明.txt 包含 Lightroom 和 digiKam 指南
    readme = zf.read("说明.txt").decode("utf-8")
    assert "Lightroom" in readme and "digiKam" in readme

    # 解开 zip 校验 XMP XML 结构；环境装有 exiftool 时同步用 exiftool 读回全部字段
    extracted = tmp_path / "unzipped"
    zf.extractall(extracted)
    xmp1 = extracted / "xmp/photos/京都 🌸/IMG_0001.xmp"
    xmp2 = extracted / "xmp/photos/普通/IMG_0002.JPG.xmp"

    ns = {
        "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
        "xmp": "http://ns.adobe.com/xap/1.0/",
        "dc": "http://purl.org/dc/elements/1.1/",
        "exif": "http://ns.adobe.com/exif/1.0/",
        "photoshop": "http://ns.adobe.com/photoshop/1.0/",
        "Iptc4xmpExt": "http://iptc.org/std/Iptc4xmpExt/2008-02-29/",
    }
    desc1 = ET.fromstring(xmp1.read_bytes()).find(".//rdf:Description", ns)
    desc2 = ET.fromstring(xmp2.read_bytes()).find(".//rdf:Description", ns)
    assert desc1 is not None and desc2 is not None
    assert desc1.findtext("xmp:Rating", namespaces=ns) == "5"
    assert {el.text for el in desc1.findall("dc:subject/rdf:Bag/rdf:li", ns)} == {"京都行, 2024", "小明"}
    assert [el.text for el in desc1.findall("Iptc4xmpExt:PersonInImage/rdf:Bag/rdf:li", ns)] == ["小明"]
    assert desc1.findtext("dc:description/rdf:Alt/rdf:li", namespaces=ns) == '晴天 & 樱花 <"真美">'
    assert desc1.findtext("exif:DateTimeOriginal", namespaces=ns) == "2024-05-01T18:30:00"
    assert desc1.findtext("photoshop:DateCreated", namespaces=ns) == "2024-05-01T18:30:00"
    assert desc1.findtext("photoshop:Country", namespaces=ns) == "日本"
    assert desc1.findtext("photoshop:State", namespaces=ns) == "京都府"
    assert desc1.findtext("photoshop:City", namespaces=ns) == "京都"
    assert desc1.findtext("exif:GPSLatitude", namespaces=ns) == "35,0.696000N"
    assert desc1.findtext("exif:GPSLongitude", namespaces=ns) == "135,46.086000E"

    # p2 的时间和地点都是推测的，绝不能写入 XMP；只应有相册、人名、说明
    assert desc2.find("xmp:Rating", ns) is None
    assert desc2.find("exif:DateTimeOriginal", ns) is None and desc2.find("photoshop:DateCreated", ns) is None
    assert desc2.find("photoshop:Country", ns) is None and desc2.find("photoshop:City", ns) is None and desc2.find("exif:GPSLatitude", ns) is None
    assert desc2.findtext("dc:description/rdf:Alt/rdf:li", namespaces=ns) == "=SUM(A1:A2)"
    assert [el.text for el in desc2.findall("Iptc4xmpExt:PersonInImage/rdf:Bag/rdf:li", ns)] == ['=王, "小"\n红']
    assert {el.text for el in desc2.findall("dc:subject/rdf:Bag/rdf:li", ns)} == {"京都行, 2024", '=王, "小"\n红'}

    if exiftool := _find_exiftool():
        out = subprocess.check_output([exiftool, "-j", "-charset", "utf8", str(xmp1), str(xmp2)], text=True)
        parsed = json.loads(out)
        d1, d2 = parsed[0], parsed[1]

        assert d1["Rating"] == 5
        assert set(d1["Subject"]) == {"京都行, 2024", "小明"}
        assert d1["PersonInImage"] == "小明" or d1["PersonInImage"] == ["小明"]
        assert d1["Description"] == '晴天 & 樱花 <"真美">'
        assert d1["DateTimeOriginal"] == "2024:05:01 18:30:00"
        assert d1["DateCreated"] == "2024:05:01 18:30:00"
        assert d1["Country"] == "日本" and d1["State"] == "京都府" and d1["City"] == "京都"
        assert "35 deg" in d1["GPSLatitude"] and "135 deg" in d1["GPSLongitude"]

        assert "Rating" not in d2
        assert "DateTimeOriginal" not in d2 and "DateCreated" not in d2
        assert "Country" not in d2 and "City" not in d2 and "GPSLatitude" not in d2
        assert d2["Description"] == "=SUM(A1:A2)"
        assert '=王, "小"\n红' in (d2["PersonInImage"] if isinstance(d2["PersonInImage"], list) else [d2["PersonInImage"]])
        assert "京都行, 2024" in (d2["Subject"] if isinstance(d2["Subject"], list) else [d2["Subject"]])


def test_stream_zip_supports_zip64_entry_count(monkeypatch):
    """确认超过 65535 个条目阈值时自动切到 ZIP64 且能被标准 zipfile 完整校验。"""
    monkeypatch.setattr(export, "ZIP64_LIMIT_ENTRIES", 3)
    z = export._StreamZip()
    chunks = []
    for i in range(5):
        chunks.extend(z.write_bytes(f"f_{i}.txt", f"hello-{i}".encode()))
    chunks.extend(z.finish())
    data = b"".join(chunks)
    zf = zipfile.ZipFile(io.BytesIO(data))
    assert zf.testzip() is None
    assert len(zf.namelist()) == 5
    assert zf.read("f_4.txt") == b"hello-4"


def test_export_negative_coords_and_album_description_and_empty_album(library, client):
    """南半球、西半球负坐标直接写 6 位小数数字不被加单引号；说明列仍防公式；相册含说明列且保留空相册。"""
    make_photo(library.root / "rio.jpg", seed=10, taken="2024-06-01T10:00:00", gps=(-21.94, -43.1729))
    make_photo(library.root / "note.jpg", seed=11, taken="2024-06-02T10:00:00")
    library.index()

    p_rio = library.id("rio.jpg")
    p_note = library.id("note.jpg")
    userdata.set_field(library.store, p_rio, "description", "-负号开头说明")
    userdata.set_field(library.store, p_note, "description", "=SUM(1,2)")

    alb_with_desc = userdata.create_album(library.store, "南美之旅", [p_rio])
    userdata.update_album(library.store, alb_with_desc, {"description": "2024 年冬天的里约"})
    alb_empty = userdata.create_album(library.store, "待整理空相册", [])
    userdata.update_album(library.store, alb_empty, {"description": "还没挑好照片"})
    userdata.create_album(library.store, "无说明空相册", [])

    resp = client.get("/api/v1/backups/export")
    assert resp.status_code == 200
    zf = zipfile.ZipFile(io.BytesIO(resp.content))
    assert zf.testzip() is None

    # 1) 照片.csv：负经纬度可直接 float()，不带单引号，保留 6 位小数；说明以 - / = 开头仍有单引号
    photo_rows = list(csv.reader(io.StringIO(zf.read("照片.csv").decode("utf-8-sig"))))
    header = photo_rows[0]
    by_rel = {row[1]: dict(zip(header, row)) for row in photo_rows[1:]}

    rio = by_rel["rio.jpg"]
    assert rio["纬度"] == "-21.940000" and rio["经度"] == "-43.172900"
    assert not rio["纬度"].startswith("'") and not rio["经度"].startswith("'")
    assert float(rio["纬度"]) == pytest.approx(-21.94, abs=1e-6)
    assert float(rio["经度"]) == pytest.approx(-43.1729, abs=1e-6)
    assert rio["说明"] == "'-负号开头说明"
    assert by_rel["note.jpg"]["说明"] == "'=SUM(1,2)"

    # 2) 相册.csv：在相册名后有说明列；空相册出一行，顺序、文件夹、相对位置留空
    alb_rows = list(csv.reader(io.StringIO(zf.read("相册.csv").decode("utf-8-sig"))))
    assert alb_rows[0] == ["相册名", "说明", "顺序", "文件夹", "相对位置"]
    assert alb_rows[1:] == [
        ["南美之旅", "2024 年冬天的里约", "1", "photos", "rio.jpg"],
        ["待整理空相册", "还没挑好照片", "", "", ""],
        ["无说明空相册", "", "", "", ""],
    ]

    # 3) 说明.txt 提到了相册说明和空相册
    readme = zf.read("说明.txt").decode("utf-8")
    assert "相册名、说明" in readme and "空相册" in readme


def _unzip(resp):
    zf = zipfile.ZipFile(io.BytesIO(resp.content))
    assert zf.testzip() is None
    return {n: zf.read(n) for n in zf.namelist()}


def test_download_several_originals(library, client):
    """几张照片的原文件打成一包：内容一字不差，重名加序号，丢了的写进清单，一个都没有才报错。"""
    for d, seed in (("a", 1), ("b", 2), ("c", 3)):
        make_photo(library.root / d / "海边.jpg", seed=seed, taken="2024-06-01T10:00:00")
    library.index()
    paths = [library.root / d / "海边.jpg" for d in "abc"]
    ids = [library.id(f"{d}/海边.jpg") for d in "abc"]
    url = lambda x: f"/api/v1/photos/download?ids={','.join(map(str, x))}"

    r = client.get(url([*ids[:2], ids[0]]))
    assert r.headers["content-type"] == "application/zip" and "RawLab%20Photos%202%20" in r.headers["content-disposition"]
    assert _unzip(r) == {"海边.jpg": paths[0].read_bytes(), "海边 (2).jpg": paths[1].read_bytes()}
    head = client.head(url(ids))
    assert head.status_code == 200 and head.content == b""

    paths[1].unlink()
    got = _unzip(client.get(url(ids)))
    assert set(got) == {"海边.jpg", "海边 (2).jpg", "没有下载到的文件.txt"}
    assert got["海边 (2).jpg"] == paths[2].read_bytes() and "海边.jpg：找不到" in got["没有下载到的文件.txt"].decode("utf-8-sig")
    assert client.head(url([ids[1]])).status_code == 404 and client.get(url([ids[1]])).json()["error"]["code"] == "file_missing"

    assert client.get(url([ids[0], 999999])).status_code == 404
    for bad in ("", "1,,2", "x", ",".join(map(str, range(1, 502)))):
        assert client.get(f"/api/v1/photos/download?ids={bad}").status_code == 400, bad


def test_stream_zip_large_entry_uses_64_bit_sizes(monkeypatch):
    """接近 4 GB 的单个文件用 64 位长度，标准工具照样能读。"""
    monkeypatch.setattr(export, "ZIP64_LIMIT_SIZE", 0xFFFFFFFF)
    z = export._StreamZip()
    data = b"".join([*z.write_stream("大.mov", iter([b"x" * 70_000, b"y" * 9]), level=0, size=5 << 30), *z.write_stream("小.jpg", iter([b"z"]), level=0, size=1), *z.finish()])
    zf = zipfile.ZipFile(io.BytesIO(data))
    assert zf.testzip() is None and zf.read("大.mov") == b"x" * 70_000 + b"y" * 9 and zf.read("小.jpg") == b"z"
    d = data.index(b"PK\x07\x08")
    assert int.from_bytes(data[d + 16:d + 24], "little") == 70_009
