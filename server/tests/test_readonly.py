"""原片目录零写入。两道检查：Python 层面拦截一切写操作；目录设为只读后完整流程仍能跑通。"""
import hashlib
import os
import sys

from pinejay import folders, userdata

from .conftest import make_photo, with_config

WATCH = {"root": None, "hits": []}
WRITES = {"os.remove", "os.rename", "os.mkdir", "os.rmdir", "os.link", "os.symlink", "os.truncate", "os.chmod", "os.chown",
          "os.utime", "os.setxattr", "shutil.move", "shutil.rmtree", "shutil.copyfile"}


def _audit(event, args):
    root = WATCH["root"]
    if root is None:
        return
    touches = lambda p: isinstance(p, (str, bytes)) and os.fsdecode(p).startswith(root)
    if event == "open":
        path, mode, flags = args
        if touches(path) and (flags or 0) & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
            WATCH["hits"].append((event, path))
    elif event in WRITES and any(touches(os.fspath(a)) if isinstance(a, os.PathLike) else touches(a) for a in args):
        WATCH["hits"].append((event, args))


sys.addaudithook(_audit)


def snapshot(root):
    out = {}
    for d, _, names in os.walk(root):
        for p in [d, *(os.path.join(d, n) for n in names)]:
            st = os.stat(p)
            digest = hashlib.sha256(open(p, "rb").read()).hexdigest() if os.path.isfile(p) else None
            out[p] = (st.st_mode, st.st_size, st.st_mtime_ns, digest)
    return out


def everything(library):
    library.index()
    pid = library.id("a/1.jpg")
    userdata.set_star(library.store, [pid], True)
    userdata.create_album(library.store, "x", [pid])
    for key, value in (("taken_at", "2000-01-01T00:00:00"), ("description", "改过"), ("place", '{"lat": 1.0, "lon": 1.0}')):
        userdata.set_field(library.store, pid, key, value)
    library.index()
    userdata.backup(library.store.cfg)
    folders.remove(library.store, library.folder_id)


def prepare(library):
    make_photo(library.root / "a/1.jpg", seed=1, gps=(10.0, 20.0))
    make_photo(library.root / "a/2.png", seed=2)
    (library.root / "a/broken.arw").write_bytes(b"not a raw file")
    (library.root / "a/-overwrite_original.jpg").write_bytes((library.root / "a/1.jpg").read_bytes())


def test_no_write_calls_reach_the_photo_folder(library):
    prepare(library)
    before = snapshot(library.root)
    WATCH.update(root=str(library.root), hits=[])
    try:
        everything(library)
        assert WATCH["hits"] == []
        # 确认拦截器真的有效
        (library.root / "probe").write_text("x")
        assert WATCH["hits"]
    finally:
        WATCH["root"] = None
    (library.root / "probe").unlink()
    os.utime(library.root, ns=(before[str(library.root)][2],) * 2)
    assert snapshot(library.root) == before


def test_full_run_works_on_a_read_only_folder(library):
    prepare(library)
    with_config(library.store, workers=1)
    before = snapshot(library.root)
    os.chmod(library.root / "a", 0o555)
    os.chmod(library.root, 0o555)
    try:
        everything(library)
    finally:
        for d in (library.root, library.root / "a"):
            os.chmod(d, before[str(d)][0])
    assert snapshot(library.root) == before
