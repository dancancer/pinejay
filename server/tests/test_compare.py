"""两个文件夹内容比较测试：大小过滤、指纹复用、三类结果、不可读文件、CSV、取消、同/包含目录拒绝与权限。"""
import contextlib
import csv
import io
import os
import shutil
import subprocess
import sys
import time

from pinejay import compare, content

from .conftest import make_photo


def _wait_done(client, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = client.get("/api/v1/folders/compare").json()
        if r["status"] in ("done", "cancelled", "error"):
            return r
        time.sleep(0.02)
    raise AssertionError("compare timed out")


def test_compare_by_content_reuses_library_fingerprints_and_exports_csv(library, client, tmp_path, monkeypatch):
    # 左边：照片库里的文件夹，含 4 张照片
    make_photo(library.root / "same/a.jpg", seed=1)
    make_photo(library.root / "moved/b.jpg", seed=2)
    make_photo(library.root / "only_l.jpg", seed=3, size=(300, 200))
    make_photo(library.root / "same_size_diff_l.jpg", seed=4)
    # 造两个大小相同但内容不同的文件（测试大小相同再比指纹）
    (library.root / "eq_size_a.jpg").write_bytes(b"\xff\xd8" + b"A" * 2048)
    (library.root / "formula_=evil.jpg").write_bytes(b"\xff\xd8" + b"F" * 1024)
    library.index()

    # 右边：模拟新硬盘目录
    right = tmp_path / "new_drive"
    (right / "same").mkdir(parents=True)
    (right / "elsewhere").mkdir(parents=True)
    shutil.copy2(library.root / "same/a.jpg", right / "same/a.jpg")
    shutil.copy2(library.root / "moved/b.jpg", right / "elsewhere/b_renamed.jpg")
    (right / "eq_size_b.jpg").write_bytes(b"\xff\xd8" + b"B" * 2048)  # 同大小不同内容
    make_photo(right / "only_r.jpg", seed=99, size=(120, 90))

    hashed_paths = []
    real_fp = content.fingerprint

    def spy_fp(p):
        hashed_paths.append(str(p))
        return real_fp(p)

    monkeypatch.setattr(content, "fingerprint", spy_fp)

    r = client.post("/api/v1/folders/compare", json={
        "left": {"folder_id": library.folder_id, "dir": ""},
        "right": {"path": str(right)},
    })
    assert r.status_code == 202
    done = _wait_done(client)
    assert done["status"] == "done"
    assert done["counts"] == {
        "left_total": 6,
        "right_total": 4,
        "only_left": 4,       # only_l, same_size_diff_l, eq_size_a, formula_=evil
        "only_right": 2,      # eq_size_b, only_r
        "same_path": 1,       # same/a.jpg
        "different_path": 1,  # moved/b.jpg <-> elsewhere/b_renamed.jpg
        "unreadable": 0,
    }
    # 左边命中同大小的 3 个文件（a.jpg, b.jpg, eq_size_a.jpg）必须直接复用库里指纹，不再读盘重算
    assert done["progress"]["reused"] == 3
    assert all(not p.startswith(str(library.root)) for p in hashed_paths)
    # 大小对不上的文件（only_l, same_size_diff_l, formula_=evil, only_r）也不能去算指纹
    assert not any(p.endswith("only_r.jpg") for p in hashed_paths)

    ol = client.get("/api/v1/folders/compare/items", params={"group": "only_left"}).json()
    assert {x["rel_path"] for x in ol["items"]} == {"only_l.jpg", "same_size_diff_l.jpg", "eq_size_a.jpg", "formula_=evil.jpg"}
    or_ = client.get("/api/v1/folders/compare/items", params={"group": "only_right"}).json()
    assert {x["rel_path"] for x in or_["items"]} == {"eq_size_b.jpg", "only_r.jpg"}

    # CSV 带 UTF-8 BOM，公式开头转义，不乱码
    csv_r = client.get("/api/v1/folders/compare/csv")
    assert csv_r.status_code == 200
    assert csv_r.content.startswith(b"\xef\xbb\xbf")
    rows = list(csv.reader(io.StringIO(csv_r.content.decode("utf-8-sig"))))
    assert rows[0][0] == "分类"
    paths_in_csv = [row[2] for row in rows[1:]]
    assert "'formula_=evil.jpg" not in paths_in_csv  # f 开头不加引号
    assert "only_l.jpg" in paths_in_csv
    # 测试真正以 = 开头的文件名被转义
    assert compare.excel_safe("=SUM(A1)") == "'=SUM(A1)"
    assert compare.excel_safe("+123") == "'+123"
    assert compare.excel_safe("-123") == "'-123"
    assert compare.excel_safe("@cmd") == "'@cmd"


def test_compare_subfolder_and_rejects_same_or_nested(library, client, tmp_path):
    make_photo(library.root / "sub/x.jpg", seed=1)
    make_photo(library.root / "other/y.jpg", seed=2)
    library.index()

    # 同一个文件夹
    r1 = client.post("/api/v1/folders/compare", json={
        "left": {"folder_id": library.folder_id, "dir": "sub"},
        "right": {"path": str(library.root / "sub")},
    })
    assert r1.status_code == 400 and r1.json()["error"]["code"] == "compare_same_folder"

    # 互相包含
    r2 = client.post("/api/v1/folders/compare", json={
        "left": {"folder_id": library.folder_id, "dir": ""},
        "right": {"folder_id": library.folder_id, "dir": "sub"},
    })
    assert r2.status_code == 400 and r2.json()["error"]["code"] == "compare_nested_folders"

    # 彼此独立的两个子文件夹可以正常比较
    r3 = client.post("/api/v1/folders/compare", json={
        "left": {"folder_id": library.folder_id, "dir": "sub"},
        "right": {"folder_id": library.folder_id, "dir": "other"},
    })
    assert r3.status_code == 202
    done = _wait_done(client)
    assert done["status"] == "done"
    assert done["counts"]["only_left"] == 1 and done["counts"]["only_right"] == 1


@contextlib.contextmanager
def _win_without_backup_priv():
    """管理员 SSH 会话默认启用 SeBackupPrivilege，会让 FindFirstFileW/os.scandir 绕过目录的 DENY ACL；测试期间临时关闭。"""
    import ctypes
    from ctypes import wintypes

    class LUID(ctypes.Structure):
        _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]

    class LUID_AND_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("Luid", LUID), ("Attributes", wintypes.DWORD)]

    class TOKEN_PRIVILEGES(ctypes.Structure):
        _fields_ = [("PrivilegeCount", wintypes.DWORD), ("Privileges", LUID_AND_ATTRIBUTES * 1)]

    k32, adv = ctypes.windll.kernel32, ctypes.windll.advapi32
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    adv.LookupPrivilegeValueW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.POINTER(LUID)]
    adv.AdjustTokenPrivileges.argtypes = [
        wintypes.HANDLE, wintypes.BOOL, ctypes.POINTER(TOKEN_PRIVILEGES),
        wintypes.DWORD, ctypes.POINTER(TOKEN_PRIVILEGES), ctypes.POINTER(wintypes.DWORD),
    ]
    token = wintypes.HANDLE()
    luid = LUID()
    if not adv.OpenProcessToken(k32.GetCurrentProcess(), 0x0028, ctypes.byref(token)):
        yield
        return
    prev, ret_len = TOKEN_PRIVILEGES(), wintypes.DWORD()
    try:
        if adv.LookupPrivilegeValueW(None, "SeBackupPrivilege", ctypes.byref(luid)):
            tp = TOKEN_PRIVILEGES(1, (LUID_AND_ATTRIBUTES * 1)(LUID_AND_ATTRIBUTES(luid, 0)))
            adv.AdjustTokenPrivileges(token, False, ctypes.byref(tp), ctypes.sizeof(prev), ctypes.byref(prev), ctypes.byref(ret_len))
        yield
    finally:
        if prev.PrivilegeCount:
            adv.AdjustTokenPrivileges(token, False, ctypes.byref(prev), 0, None, None)
        k32.CloseHandle(token)


def test_compare_lists_unreadable_separately_never_counts_as_present(library, client, tmp_path):
    left = tmp_path / "left_dir"
    right = tmp_path / "right_dir"
    left.mkdir()
    right.mkdir()
    payload = b"SAME-PAYLOAD-DATA" * 50
    (left / "a.jpg").write_bytes(payload)
    (right / "a.jpg").write_bytes(payload)
    bad_dir = right / "locked"
    bad_dir.mkdir()
    (bad_dir / "hidden.jpg").write_bytes(payload)

    locked = (right / "a.jpg", bad_dir)
    if sys.platform == "win32":
        # Windows 上 os.chmod(p, 0) 只设只读位、拦不住读取，改用 icacls 按通用 Everyone SID 拒绝读取数据/列目录（保留 READ_CONTROL 以便恢复）
        for p in locked:
            subprocess.run(["icacls", str(p), "/deny", "*S-1-1-0:(RD)"], check=True, stdout=subprocess.DEVNULL)
    else:
        for p in locked:
            os.chmod(p, 0)
    try:
        ctx = _win_without_backup_priv() if sys.platform == "win32" else contextlib.nullcontext()
        with ctx:
            r = client.post("/api/v1/folders/compare", json={"left": {"path": str(left)}, "right": {"path": str(right)}})
            assert r.status_code == 202
            done = _wait_done(client)
    finally:
        if sys.platform == "win32":
            for p in locked:
                subprocess.run(["icacls", str(p), "/remove:d", "*S-1-1-0"], check=False, stdout=subprocess.DEVNULL)
        else:
            os.chmod(right / "a.jpg", 0o644)
            os.chmod(bad_dir, 0o755)

    assert done["status"] == "done"
    # 右边 a.jpg 读不了，绝不能算成“两边都有”：左边的 a.jpg 必须算作右边没找到，且右边的 a.jpg 与 locked 出现在 unreadable
    assert done["counts"]["same_path"] == 0
    assert done["counts"]["only_left"] == 1
    assert done["counts"]["unreadable"] == 2
    bad = client.get("/api/v1/folders/compare/items", params={"group": "unreadable"}).json()["items"]
    assert {x["rel_path"] for x in bad} == {"a.jpg", "locked"}


def test_compare_cancel_and_single_job_guard(library, client, tmp_path, monkeypatch):
    left = tmp_path / "c_left"
    right = tmp_path / "c_right"
    left.mkdir()
    right.mkdir()
    for i in range(10):
        data = f"payload-{i:03d}".encode() * 100
        (left / f"{i}.jpg").write_bytes(data)
        (right / f"{i}.jpg").write_bytes(data)

    real_fp = content.fingerprint

    def slow_fp(p):
        time.sleep(0.05)
        return real_fp(p)

    monkeypatch.setattr(content, "fingerprint", slow_fp)
    r = client.post("/api/v1/folders/compare", json={"left": {"path": str(left)}, "right": {"path": str(right)}})
    assert r.status_code == 202

    # 正在跑时再开一个 -> 409
    r_busy = client.post("/api/v1/folders/compare", json={"left": {"path": str(left)}, "right": {"path": str(right)}})
    assert r_busy.status_code == 409

    # 取消后结束
    assert client.post("/api/v1/folders/compare/cancel", json={}).status_code == 200
    ended = _wait_done(client)
    assert ended["status"] == "cancelled"
