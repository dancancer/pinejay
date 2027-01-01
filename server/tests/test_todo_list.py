"""主要文件（include=file）、自动修图参数（auto_recipe）与待修清单（todo_album_id）后端测试。"""
import threading
import time

import pytest

from pinejay import adjust, settings
from pinejay.indexer import Context

from .conftest import client_for, make_photo, make_program, with_config
from .test_adjust import FAKE as FAKE_RAWLAB


@pytest.fixture
def env(library):
    make_photo(library.root / "solo.jpg", seed=1, taken="2024-05-01T10:00:00")
    make_photo(library.root / "pair/DSC0001.jpg", seed=2, taken="2024-05-02T10:00:00")
    (library.root / "pair/DSC0001.arw").write_bytes(b"RAW-PAIR-0001" * 80)
    (library.root / "pair/DSC0001-已增强-降噪.dng").write_bytes(b"DERIV-DNG-0001" * 100)
    library.index()
    with client_for(library.store) as client:
        library.client = client
        yield library


def file_row(lib, rel_path: str):
    row = lib.store.conn.execute(
        "SELECT f.id, c.fingerprint FROM files f LEFT JOIN contents c ON c.id=f.content_id WHERE f.rel_path=?",
        (rel_path,)).fetchone()
    assert row, f"没有文件 {rel_path}"
    return row["id"], row["fingerprint"]


def test_photos_include_file_and_detail_share_primary_rule(env):
    c = env.client
    pid_solo, pid_pair = env.id("solo.jpg"), env.id("pair/DSC0001.jpg")
    f_solo, fp_solo = file_row(env, "solo.jpg")
    f_raw, fp_raw = file_row(env, "pair/DSC0001.arw")
    f_jpg, fp_jpg = file_row(env, "pair/DSC0001.jpg")
    f_dng, fp_dng = file_row(env, "pair/DSC0001-已增强-降噪.dng")

    # 不带 include 时行为不变，不含 file 字段；未知 include 值返回 400
    plain = c.get("/api/v1/photos").json()["photos"]
    assert all("file" not in p for p in plain)
    assert c.get("/api/v1/photos?include=other").status_code == 400

    def check_primary(want_pair_id: int, want_pair_name: str):
        listed = {p["id"]: p["file"] for p in c.get("/api/v1/photos?include=file").json()["photos"]}
        assert listed[pid_solo] == {
            "id": f_solo, "name": "solo.jpg", "kind": "jpeg",
            "size": (env.root / "solo.jpg").stat().st_size, "fingerprint": fp_solo,
            "download_url": f"/api/v1/files/{f_solo}/original",
        }
        assert listed[pid_pair]["id"] == want_pair_id and listed[pid_pair]["name"] == want_pair_name
        assert listed[pid_pair]["download_url"] == f"/api/v1/files/{want_pair_id}/original"
        # GET /photos/{id} 用同一规则标出主要文件
        detail = c.get(f"/api/v1/photos/{pid_pair}").json()
        assert detail["file"] == listed[pid_pair]

    # 1. 都未修：主 RAW 优先于 JPEG 和衍生 DNG
    check_primary(f_raw, "DSC0001.arw")

    # 2. 只修了 JPEG：有编辑记录的优先（胜过未修 RAW）
    assert c.put(f"/api/v1/edits/{fp_jpg}", json={"expected_version": 0, "state": {"exp": 0.3}}).status_code == 200
    check_primary(f_jpg, "DSC0001.jpg")

    # 3. 衍生 DNG 也修了：两个都修过时，RAW（.dng 属于 raw）优先于 JPEG
    assert c.put(f"/api/v1/edits/{fp_dng}", json={"expected_version": 0, "state": {"exp": 0.4}}).status_code == 200
    check_primary(f_dng, "DSC0001-已增强-降噪.dng")

    # 4. 主 RAW 也修了：同为已修 RAW，主文件优先于衍生文件
    assert c.put(f"/api/v1/edits/{fp_raw}", json={"expected_version": 0, "state": {"exp": 0.5}}).status_code == 200
    check_primary(f_raw, "DSC0001.arw")

    # 5. 清掉主 RAW 和衍生 DNG，再清掉 JPEG：回到主 RAW
    c.delete(f"/api/v1/edits/{fp_raw}?expected_version=1")
    check_primary(f_dng, "DSC0001-已增强-降噪.dng")
    c.delete(f"/api/v1/edits/{fp_dng}?expected_version=1")
    check_primary(f_jpg, "DSC0001.jpg")
    c.delete(f"/api/v1/edits/{fp_jpg}?expected_version=1")
    check_primary(f_raw, "DSC0001.arw")


def test_file_edit_returns_auto_recipe_when_active(library, tmp_path):
    for i, name in enumerate(("dark", "plain")):
        make_photo(library.root / f"{name}.jpg", seed=10 + i)
        (library.root / f"{name}.arw").write_bytes(f"raw {name}".encode() * 40)
    make_photo(library.root / "phone.jpg", seed=19)
    rawlab = make_program(tmp_path / "rawlab1", FAKE_RAWLAB.format(supported=1))
    with_config(library.store, rawlab=rawlab)
    library.index()
    settings.update(library.store, {"auto_adjust": True})

    time.sleep(0.02)
    ctx = Context(library.store, threading.Event())
    try:
        assert adjust.run(ctx, 100) == 2
    finally:
        ctx.close()

    with client_for(library.store) as c:
        f_dark_raw, _ = file_row(library, "dark.arw")
        f_dark_jpg, _ = file_row(library, "dark.jpg")
        f_plain_raw, _ = file_row(library, "plain.arw")
        f_phone, _ = file_row(library, "phone.jpg")
        pid_dark = library.id("dark.arw")

        # dark.arw 有自动修图（changed=1）且未保留原样 -> 返回原始 recipe
        got = c.get(f"/api/v1/files/{f_dark_raw}/edit").json()
        assert got["auto_recipe"] == {
            "schema_version": 24,
            "edits": {"exposure": {"mode": "preview", "ev": 0.45}, "tone": {"highlights": 0.2, "shadows": 0.33}},
        }
        # 伴随 JPEG、无需调整的 plain.arw、无 RAW 的 phone.jpg 均为 None
        assert c.get(f"/api/v1/files/{f_dark_jpg}/edit").json()["auto_recipe"] is None
        assert c.get(f"/api/v1/files/{f_plain_raw}/edit").json()["auto_recipe"] is None
        assert c.get(f"/api/v1/files/{f_phone}/edit").json()["auto_recipe"] is None

        # 勾选“保留原样”后 auto_recipe 变 None，取消后恢复
        assert c.patch(f"/api/v1/photos/{pid_dark}", json={"keep_original": True}).status_code == 200
        assert c.get(f"/api/v1/files/{f_dark_raw}/edit").json()["auto_recipe"] is None
        assert c.patch(f"/api/v1/photos/{pid_dark}", json={"keep_original": False}).status_code == 200
        assert c.get(f"/api/v1/files/{f_dark_raw}/edit").json()["auto_recipe"] is not None

        # 关闭全局自动修图开关后 auto_recipe 变 None，重新打开恢复
        assert c.patch("/api/v1/settings", json={"auto_adjust": False}).status_code == 200
        assert c.get(f"/api/v1/files/{f_dark_raw}/edit").json()["auto_recipe"] is None
        assert c.patch("/api/v1/settings", json={"auto_adjust": True}).status_code == 200
        assert c.get(f"/api/v1/files/{f_dark_raw}/edit").json()["auto_recipe"] is not None


def test_todo_album_setting_library_and_auto_clear_on_delete(env):
    c = env.client
    pid = env.id("solo.jpg")

    # 初始为空
    assert c.get("/api/v1/settings").json()["todo_album_id"] is None
    assert c.get("/api/v1/library").json()["todo_album_id"] is None

    # 非法类型 -> 400；不存在的相册 -> 404；自动相册 -> 409
    for bad in ("1", True, 0, -3):
        assert c.patch("/api/v1/settings", json={"todo_album_id": bad}).status_code == 400
    assert c.patch("/api/v1/settings", json={"todo_album_id": 99999}).status_code == 404
    auto = c.post("/api/v1/albums", json={"title": "自动", "filters": {"has_raw": True}}).json()
    assert c.patch("/api/v1/settings", json={"todo_album_id": auto["id"]}).status_code == 409

    # 创建普通相册并设为待修清单；设置和 /library 同步返回
    todo = c.post("/api/v1/albums", json={"title": "待修", "photo_ids": [pid]}).json()
    patched = c.patch("/api/v1/settings", json={"todo_album_id": todo["id"]})
    assert patched.status_code == 200 and patched.json()["todo_album_id"] == todo["id"]
    assert c.get("/api/v1/settings").json()["todo_album_id"] == todo["id"]
    assert c.get("/api/v1/library").json()["todo_album_id"] == todo["id"]

    # 星标互不影响
    assert c.get(f"/api/v1/photos/{pid}").json()["starred"] is False
    assert todo["id"] in c.get(f"/api/v1/photos/{pid}").json()["album_ids"]

    # 改名、设封面都和普通相册一样
    assert c.patch(f"/api/v1/albums/{todo['id']}", json={"title": "优先修图", "cover_photo_id": pid}).status_code == 200
    assert c.get("/api/v1/library").json()["todo_album_id"] == todo["id"]

    # 删除该相册后，todo_album_id 自动变空
    assert c.delete(f"/api/v1/albums/{todo['id']}").status_code == 204
    assert c.get("/api/v1/settings").json()["todo_album_id"] is None
    assert c.get("/api/v1/library").json()["todo_album_id"] is None

    # 手动传 null 清除不删除相册
    todo2 = c.post("/api/v1/albums", json={"title": "待修2"}).json()
    assert c.patch("/api/v1/settings", json={"todo_album_id": todo2["id"]}).status_code == 200
    assert c.patch("/api/v1/settings", json={"todo_album_id": None}).json()["todo_album_id"] is None
    assert c.get(f"/api/v1/albums/{todo2['id']}").status_code == 200
