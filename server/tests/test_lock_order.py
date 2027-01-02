"""核对全系统锁顺序（先 derive_lock 再 store.tx()，且 derive_lock 与 render_lock 不嵌套）与并发无死锁。"""
import io
import threading
import time
import traceback

import pytest
from PIL import Image

from pinejay import edits, folders, userdata

from .conftest import client_for, make_photo


class _TrackedLock:
    """包装 RLock：记录本线程持有深度，在进入锁时触发校验回调。"""

    def __init__(self, on_acquire):
        self._lock = threading.RLock()
        self._local = threading.local()
        self._on_acquire = on_acquire

    @property
    def depth(self) -> int:
        return getattr(self._local, "depth", 0)

    def acquire(self, blocking: bool = True, timeout: float = -1):
        self._on_acquire(self.depth)
        ok = self._lock.acquire(blocking, timeout)
        if ok:
            self._local.depth = self.depth + 1
        return ok

    def release(self):
        self._local.depth = max(0, self.depth - 1)
        self._lock.release()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.release()


def _install_lock_guard(store) -> list[str]:
    """把 derive_lock 和 render_lock 换成带记录的锁，返回违规记录列表。"""
    violations: list[str] = []
    label = {"op": ""}

    def on_derive(depth: int):
        if depth == 0:
            conn = getattr(store._local, "conn", None)
            if conn is not None and conn.in_transaction:
                violations.append(f"[{label['op']}] 事务未提交且未持 derive_lock 时请求 derive_lock\n{''.join(traceback.format_stack(limit=8))}")
            if store.render_lock.depth > 0:
                violations.append(f"[{label['op']}] 持有 render_lock 时请求 derive_lock\n{''.join(traceback.format_stack(limit=8))}")

    def on_render(depth: int):
        if depth == 0:
            conn = getattr(store._local, "conn", None)
            if conn is not None and conn.in_transaction:
                violations.append(f"[{label['op']}] 事务未提交且未持 render_lock 时请求 render_lock\n{''.join(traceback.format_stack(limit=8))}")
            if store.derive_lock.depth > 0:
                violations.append(f"[{label['op']}] 持有 derive_lock 时请求 render_lock\n{''.join(traceback.format_stack(limit=8))}")

    store.derive_lock = _TrackedLock(on_derive)
    store.render_lock = _TrackedLock(on_render)
    store._guard_label = label
    return violations


def _jpeg_bytes(color=(180, 90, 40), size=(320, 240)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "JPEG", quality=90)
    return buf.getvalue()


def _make_screenshot(path, color=(40, 80, 120)):
    """无相机 EXIF 且文件名带截图词的 PNG，会自动收起。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (300, 600), color).save(path)
    return path


def _tucked(store, pid: int) -> int:
    return store.conn.execute("SELECT tucked FROM photos WHERE id=?", (pid,)).fetchone()[0]


def _fp_of(store, pid: int) -> str:
    return store.conn.execute(
        "SELECT c.fingerprint FROM files f JOIN contents c ON c.id=f.content_id WHERE f.photo_id=?", (pid,)
    ).fetchone()[0]


def test_all_write_apis_respect_lock_order_and_behavior(library, tmp_path):
    """把会改数据的接口都走一遍：绝不在未提交事务且未持锁时请求 derive_lock，也不嵌套 render_lock。"""
    # 相机照片（同日两张，便于测改相机时间）+ 两张会自动收起的截图 + 第二个可删除的文件夹
    make_photo(library.root / "cam1.jpg", seed=1, taken="2024-06-01T10:00:00")
    make_photo(library.root / "cam2.jpg", seed=2, taken="2024-06-01T11:00:00")
    _make_screenshot(library.root / "Screenshot_1.png", (40, 80, 120))
    _make_screenshot(library.root / "Screenshot_2.png", (120, 80, 40))
    extra_dir = tmp_path / "extra_folder"
    extra_dir.mkdir()
    make_photo(extra_dir / "extra.jpg", seed=3, taken="2024-06-02T10:00:00")
    extra_fid = folders.add(library.store, str(extra_dir))
    library.index()

    store = library.store
    cam1 = library.id("cam1.jpg")
    shot1 = library.id("Screenshot_1.png")
    shot2 = library.id("Screenshot_2.png")
    fp1 = _fp_of(store, shot1)
    fp2 = _fp_of(store, shot2)
    assert _tucked(store, shot1) == 1 and _tucked(store, shot2) == 1

    violations = _install_lock_guard(store)

    def check(op: str, fn):
        store._guard_label["op"] = op
        res = fn()
        assert not violations, f"锁顺序违规：\n" + "\n".join(violations)
        return res

    with client_for(store) as c:
        # 1. 建相册带照片：放进去的截图照样放出来
        r = check("create_album", lambda: c.post("/api/v1/albums", json={"title": "截图标本", "photo_ids": [shot1]}))
        assert r.status_code == 201
        album_id = r.json()["id"]
        assert _tucked(store, shot1) == 0

        # 中途出错时整个退回：不留空相册
        before_albums = store.conn.execute("SELECT COUNT(*) FROM u.albums").fetchone()[0]
        r = check("create_album_rollback", lambda: c.post("/api/v1/albums", json={"title": "失败相册", "photo_ids": [cam1, 999999]}))
        assert r.status_code == 404
        assert store.conn.execute("SELECT COUNT(*) FROM u.albums").fetchone()[0] == before_albums

        # 2. 加照片到相册
        r = check("album_add", lambda: c.post(f"/api/v1/albums/{album_id}/photos", json={"photo_ids": [shot2]}))
        assert r.status_code == 200 and _tucked(store, shot2) == 0

        # 3. 从相册移出照片：截图恢复收起
        r = check("album_remove", lambda: c.post(f"/api/v1/albums/{album_id}/photos/remove", json={"photo_ids": [shot1]}))
        assert r.status_code == 200 and _tucked(store, shot1) == 1

        # 4. 删相册：里面原本被放出的截图恢复收起
        r = check("delete_album", lambda: c.delete(f"/api/v1/albums/{album_id}"))
        assert r.status_code == 204 and _tucked(store, shot2) == 1

        # 5. 星标（加星 + 取消星标）
        assert check("star_on", lambda: c.post("/api/v1/photos/star", json={"photo_ids": [shot1], "starred": True})).status_code == 200
        assert _tucked(store, shot1) == 0
        assert check("star_off", lambda: c.post("/api/v1/photos/star", json={"photo_ids": [shot1], "starred": False})).status_code == 200
        assert _tucked(store, shot1) == 1

        # 6. 改信息（说明、时间、地点、星标、keep_original、收起）
        r = check("update_photo", lambda: c.patch(f"/api/v1/photos/{cam1}", json={
            "description": "测试说明",
            "taken_at": "2024-06-01T12:00:00",
            "place": {"country": "中国", "city": "杭州"},
            "starred": True,
            "keep_original": True,
        }))
        assert r.status_code == 200
        assert check("update_photo_reset", lambda: c.patch(f"/api/v1/photos/{cam1}", json={"taken_at": None, "description": None, "starred": False})).status_code == 200

        # 6b. 批量改地点和时间及撤销
        r = check("correct_place", lambda: c.post("/api/v1/photos/correct", json={
            "photo_ids": [cam1], "place": {"country": "中国", "city": "杭州"}, "skip_gps": True,
        }))
        assert r.status_code == 200
        assert check("correct_undo", lambda: c.post("/api/v1/photos/correct", json={"before": r.json()["before"]})).status_code == 200
        r = check("correct_shift", lambda: c.post("/api/v1/photos/correct", json={"photo_ids": [cam1], "shift_s": 3600}))
        assert r.status_code == 200
        assert check("correct_reset", lambda: c.post("/api/v1/photos/correct", json={"photo_ids": [cam1], "reset": True})).status_code == 200

        # 7. 收起与放回
        assert check("tuck_off", lambda: c.post("/api/v1/photos/tuck", json={"photo_ids": [shot1], "tucked": False})).status_code == 200
        assert _tucked(store, shot1) == 0
        assert check("tuck_on", lambda: c.post("/api/v1/photos/tuck", json={"photo_ids": [shot1], "tucked": True})).status_code == 200
        assert _tucked(store, shot1) == 1

        # 8. 存编辑：对截图存编辑会放出（先恢复自动收起状态：对 shot2 测编辑链路）
        r = check("put_edit", lambda: c.put(f"/api/v1/edits/{fp2}", json={
            "expected_version": 0, "state": {"exp": 0.4},
            "summary": {"look": "Warm", "monochrome": False, "hdr": False, "local_adjustments": False},
        }))
        assert r.status_code == 200 and _tucked(store, shot2) == 0

        # 9. 传成品图
        jpg = _jpeg_bytes()
        r = check("put_render", lambda: c.put(
            f"/api/v1/edits/{fp2}/render?version=1&full=true",
            content=jpg, headers={"Content-Type": "image/jpeg"},
        ))
        assert r.status_code == 200
        render_digest = r.json()["digest"]
        assert store.cfg.render_path(fp2, render_digest).is_file()

        # 清编辑中途出错（版本冲突）时整个退回：成片记录和文件都在，截图仍放出
        r = check("clear_edit_conflict", lambda: c.delete(f"/api/v1/edits/{fp2}?expected_version=99"))
        assert r.status_code == 409
        assert store.conn.execute("SELECT 1 FROM u.renders WHERE fingerprint=?", (fp2,)).fetchone() is not None
        assert store.cfg.render_path(fp2, render_digest).is_file()
        assert _tucked(store, shot2) == 0

        # 10. 清编辑：收起状态重算，成片记录与磁盘文件一并清理
        r = check("clear_edit", lambda: c.delete(f"/api/v1/edits/{fp2}?expected_version=1"))
        assert r.status_code == 200
        assert _tucked(store, shot2) == 1
        assert store.conn.execute("SELECT 1 FROM u.renders WHERE fingerprint=?", (fp2,)).fetchone() is None
        assert not store.cfg.render_path(fp2, render_digest).exists()

        # 11. 导入编辑（对尚未有编辑记录的 cam1 导入）
        fp_cam1 = _fp_of(store, cam1)
        r = check("import_edits", lambda: c.post("/api/v1/edits/import", json={
            "items": [{"fingerprint": fp_cam1, "state": {"exp": 0.2}}],
        }))
        assert r.status_code == 200 and len(r.json()["imported"]) == 1

        # 12. 改相机时间
        r = check("fix_clock", lambda: c.post(f"/api/v1/photos/{cam1}/clock", json={
            "taken_at": "2024-06-01T14:00:00", "scope": "day",
        }))
        assert r.status_code == 200

        # 13. 删文件夹
        r = check("remove_folder", lambda: c.delete(f"/api/v1/folders/{extra_fid}"))
        assert r.status_code == 204

    assert not violations


def _run_concurrent_with_derive_lock(store, action, *, check_elapsed: bool = True):
    """线程 A 拿着 derive_lock 准备开事务，线程 B 同时执行 action；旧写法下必互锁耗尽 busy_timeout。"""
    a_has_lock = threading.Event()
    b_entered_tx = threading.Event()
    errors: list[tuple[str, Exception]] = []

    real_tx = store.tx

    def tracked_tx():
        cm = real_tx()

        class _Wrap:
            def __enter__(self):
                c = cm.__enter__()
                if threading.current_thread().name == "worker-b":
                    b_entered_tx.set()
                return c

            def __exit__(self, et, ev, tb):
                return cm.__exit__(et, ev, tb)

        return _Wrap()

    store.tx = tracked_tx
    try:
        def thread_a():
            try:
                store.conn.execute("PRAGMA busy_timeout = 800")
                with store.derive_lock:
                    a_has_lock.set()
                    b_entered_tx.wait(timeout=0.5)
                    with store.tx() as c:
                        c.execute("INSERT OR REPLACE INTO main.state(key, value) VALUES('lock_test', '1')")
            except Exception as exc:
                errors.append(("a", exc))

        def thread_b():
            try:
                store.conn.execute("PRAGMA busy_timeout = 800")
                assert a_has_lock.wait(timeout=1.0)
                action()
            except Exception as exc:
                errors.append(("b", exc))

        t0 = time.monotonic()
        ta = threading.Thread(target=thread_a, name="worker-a")
        tb = threading.Thread(target=thread_b, name="worker-b")
        ta.start()
        tb.start()
        ta.join(timeout=5)
        tb.join(timeout=5)
        elapsed = time.monotonic() - t0
    finally:
        store.tx = real_tx

    assert not ta.is_alive() and not tb.is_alive(), "并发线程卡死未退出"
    assert not errors, f"并发出错：{errors!r}"
    if check_elapsed:
        assert elapsed < 0.7, f"并发耗时过长（疑似锁序反转等待）：{elapsed:.2f}s"


def test_concurrent_derive_lock_and_create_album_or_clear_edit(library):
    """一个线程拿着 derive_lock 准备开事务，另一个线程建相册或清编辑，不会死锁或报错。"""
    _make_screenshot(library.root / "Screenshot_a.png", (50, 90, 130))
    _make_screenshot(library.root / "Screenshot_b.png", (130, 90, 50))
    library.index()
    store = library.store
    shot_a = library.id("Screenshot_a.png")
    shot_b = library.id("Screenshot_b.png")
    fp_b = _fp_of(store, shot_b)
    edits.put(store, fp_b, 0, {"exp": 0.3})
    assert _tucked(store, shot_a) == 1 and _tucked(store, shot_b) == 0

    created = {}
    _run_concurrent_with_derive_lock(
        store,
        lambda: created.__setitem__("id", userdata.create_album(store, "并发相册", [shot_a])),
        check_elapsed=False,
    )
    assert created.get("id") and _tucked(store, shot_a) == 0

    _run_concurrent_with_derive_lock(store, lambda: edits.clear(store, fp_b, 1), check_elapsed=False)
    assert _tucked(store, shot_b) == 1


@pytest.mark.timing
def test_concurrent_derive_lock_finishes_within_700ms(library):
    """同上，额外核对并发耗时卡在 0.7 秒内（防止锁序反转等待）。"""
    _make_screenshot(library.root / "Screenshot_a.png", (50, 90, 130))
    _make_screenshot(library.root / "Screenshot_b.png", (130, 90, 50))
    library.index()
    store = library.store
    shot_a = library.id("Screenshot_a.png")
    shot_b = library.id("Screenshot_b.png")
    fp_b = _fp_of(store, shot_b)
    edits.put(store, fp_b, 0, {"exp": 0.3})

    _run_concurrent_with_derive_lock(
        store,
        lambda: userdata.create_album(store, "并发相册", [shot_a]),
        check_elapsed=True,
    )
    _run_concurrent_with_derive_lock(store, lambda: edits.clear(store, fp_b, 1), check_elapsed=True)
