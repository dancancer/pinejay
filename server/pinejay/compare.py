"""比较两个文件夹的内容差异（只读、后台运行、一次一个、结果仅放内存）。

策略：先按文件大小筛选，大小在另一边根本不存在的直接判为缺；大小对得上的再取内容指纹
（复用 library.db 里大小和修改时间未变的已有指纹，其余用 content.fingerprint 抽查头中尾）。
读不了的目录或文件单独列出，绝不悄悄算成“有”。
"""
import csv
import io
import os
import stat
import threading
import uuid
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from . import content, folders, scan
from .errors import ApiError
from .store import now

HASH_CHUNK = 64
CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def excel_safe(value: str) -> str:
    """防止表格内容以公式字符开头在 Excel 里被执行。"""
    if value and value[0] in CSV_FORMULA_PREFIXES:
        return "'" + value
    return value


def _resolve_side(store, spec) -> dict:
    if not isinstance(spec, dict):
        raise ApiError("invalid_request", "请分别选择左边和右边的文件夹")
    has_folder = spec.get("folder_id") is not None
    has_path = spec.get("path") is not None
    if has_folder == has_path:
        raise ApiError("invalid_request", "每一边需要指定照片库文件夹或完整路径")
    if has_folder:
        fid = spec.get("folder_id")
        if type(fid) is not int or fid <= 0:
            raise ApiError("invalid_request", "folder_id 应为正整数")
        row = next((f for f in folders.rows(store.conn) if f["id"] == fid), None)
        if row is None:
            raise ApiError("not_found", "没有这个照片文件夹", 404)
        base = Path(row["path"]).resolve()
        raw_dir = spec.get("dir") or ""
        if not isinstance(raw_dir, str) or "\x00" in raw_dir:
            raise ApiError("invalid_request", "子文件夹路径不对")
        rel = raw_dir.replace("\\", "/").strip("/")
        parts = [p for p in rel.split("/") if p]
        if any(p in (".", "..") for p in parts):
            raise ApiError("invalid_request", "子文件夹路径不能越出所选文件夹")
        target = (base / "/".join(parts)).resolve() if parts else base
        if target != base and not target.is_relative_to(base):
            raise ApiError("invalid_request", "子文件夹路径不能越出所选文件夹")
        if not target.is_dir():
            raise ApiError("folder_not_found", "找不到这个文件夹", details={"path": str(target)})
        label = f"{row['name']}/{rel}" if rel else row["name"]
        return {"path": target, "label": label, "folder_id": fid, "dir": "/".join(parts)}
    raw = spec.get("path")
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
        raise ApiError("invalid_request", "缺少文件夹路径")
    p = Path(raw).expanduser()
    if not p.is_absolute():
        raise ApiError("invalid_request", "文件夹路径要写完整路径")
    target = p.resolve()
    if not target.is_dir():
        raise ApiError("folder_not_found", "找不到这个文件夹", details={"path": str(target)})
    return {"path": target, "label": target.name or str(target), "folder_id": None, "dir": ""}


def _check_readable_dir(path: Path) -> None:
    try:
        with os.scandir(path):
            pass
    except OSError as exc:
        raise ApiError("folder_not_found", f"打不开这个文件夹：{exc.strerror or exc}", details={"path": str(path)}) from exc


def _walk_all(root: Path, side: str, cancel: threading.Event, on_tick) -> tuple[list[tuple[str, int, float]], list[dict]]:
    """只读遍历目录内所有非隐藏普通文件（跳过 . / @ / # 开头，不跟随软链接）。"""
    found: list[tuple[str, int, float]] = []
    unreadable: list[dict] = []
    stack = [""]
    non_root = getattr(os, "geteuid", lambda: 1)() != 0
    while stack:
        if cancel.is_set():
            return found, unreadable
        cur = stack.pop()
        prefix = cur + "/" if cur else ""
        try:
            with os.scandir(root / cur) as it:
                entries = list(it)
        except OSError as exc:
            unreadable.append({"side": side, "rel_path": cur or ".", "reason": exc.strerror or str(exc)})
            continue
        for e in entries:
            if e.name.startswith(scan.SKIP_PREFIXES):
                continue
            rel = prefix + e.name
            try:
                if e.is_dir(follow_symlinks=False):
                    stack.append(rel)
                elif e.is_file(follow_symlinks=False):
                    st = e.stat(follow_symlinks=False)
                    # POSIX 下无任何读权限位的文件直接标为读不了，即使大小唯一也不漏报
                    if non_root and (stat.S_IMODE(st.st_mode) & 0o444) == 0:
                        unreadable.append({"side": side, "rel_path": rel, "reason": "没有读取权限"})
                        continue
                    found.append((rel, st.st_size, st.st_mtime))
            except OSError as exc:
                unreadable.append({"side": side, "rel_path": rel, "reason": exc.strerror or str(exc)})
        on_tick(len(found))
    return found, unreadable


def _load_fp_cache(conn, side_root: Path) -> dict[str, tuple[int, float, str]]:
    """复用 library.db 里已有内容指纹：匹配与 side_root 存在包含关系的照片文件夹。"""
    cache: dict[str, tuple[int, float, str]] = {}
    for f in folders.rows(conn):
        froot = Path(f["path"]).resolve()
        if side_root == froot or side_root.is_relative_to(froot):
            sub = "" if side_root == froot else side_root.relative_to(froot).as_posix() + "/"
            rows = conn.execute(
                """SELECT fi.rel_path, fi.size, fi.mtime, c.fingerprint
                   FROM files fi JOIN contents c ON c.id=fi.content_id
                   WHERE fi.folder_id=? AND fi.content_id IS NOT NULL""",
                (f["id"],),
            )
            plen = len(sub)
            for r in rows:
                rel = r["rel_path"]
                if not sub:
                    cache[rel] = (r["size"], r["mtime"], r["fingerprint"])
                elif rel.startswith(sub):
                    cache[rel[plen:]] = (r["size"], r["mtime"], r["fingerprint"])
        elif froot.is_relative_to(side_root):
            prefix = froot.relative_to(side_root).as_posix() + "/"
            rows = conn.execute(
                """SELECT fi.rel_path, fi.size, fi.mtime, c.fingerprint
                   FROM files fi JOIN contents c ON c.id=fi.content_id
                   WHERE fi.folder_id=? AND fi.content_id IS NOT NULL""",
                (f["id"],),
            )
            for r in rows:
                cache[prefix + r["rel_path"]] = (r["size"], r["mtime"], r["fingerprint"])
    return cache


def _try_fingerprint(path: Path) -> tuple[str | None, str | None]:
    try:
        return content.fingerprint(path), None
    except OSError as exc:
        return None, exc.strerror or str(exc)


@dataclass
class CompareJob:
    id: str
    left: dict
    right: dict
    started_at: str
    status: str = "running"  # running / done / cancelled / error
    stage: str = "walking"   # walking / comparing / done
    finished_at: str | None = None
    error: str | None = None
    scanned_left: int = 0
    scanned_right: int = 0
    hash_done: int = 0
    hash_total: int = 0
    reused: int = 0
    counts: dict = field(default_factory=lambda: {
        "left_total": 0, "right_total": 0, "only_left": 0, "only_right": 0,
        "same_path": 0, "different_path": 0, "unreadable": 0,
    })
    only_left: list[dict] = field(default_factory=list)
    only_right: list[dict] = field(default_factory=list)
    unreadable: list[dict] = field(default_factory=list)
    cancel: threading.Event = field(default_factory=threading.Event, repr=False)


class Comparer:
    """后台文件夹比较器：同一时间只跑一个任务，结果只留在内存里。"""

    def __init__(self, store):
        self.store = store
        self._lock = threading.Lock()
        self._job: CompareJob | None = None

    def start(self, left_spec, right_spec) -> dict:
        left = _resolve_side(self.store, left_spec)
        right = _resolve_side(self.store, right_spec)
        lp, rp = left["path"], right["path"]
        if lp == rp:
            raise ApiError("compare_same_folder", "两边选的是同一个文件夹，请选两个不同的文件夹", 400)
        if lp in rp.parents or rp in lp.parents:
            raise ApiError("compare_nested_folders", "两个文件夹互相包含，不能这样比较，请选彼此独立的文件夹", 400)
        _check_readable_dir(lp)
        _check_readable_dir(rp)

        with self._lock:
            if self._job and self._job.status == "running":
                raise ApiError("compare_busy", "已经有一项文件夹比较正在进行，请先等它完成或取消", 409)
            job = CompareJob(
                id=uuid.uuid4().hex[:12],
                left={"path": str(lp), "label": left["label"], "folder_id": left["folder_id"], "dir": left["dir"]},
                right={"path": str(rp), "label": right["label"], "folder_id": right["folder_id"], "dir": right["dir"]},
                started_at=now(),
            )
            self._job = job

        threading.Thread(target=self._run, args=(job, lp, rp), name="pinejay-compare", daemon=True).start()
        return self.status()

    def cancel(self) -> dict:
        with self._lock:
            job = self._job
            if job and job.status == "running":
                job.cancel.set()
        return self.status()

    def status(self) -> dict:
        with self._lock:
            job = self._job
            if job is None:
                return {"status": "idle"}
            return {
                "id": job.id,
                "status": job.status,
                "stage": job.stage,
                "left": job.left,
                "right": job.right,
                "started_at": job.started_at,
                "finished_at": job.finished_at,
                "error": job.error,
                "progress": {
                    "scanned_left": job.scanned_left,
                    "scanned_right": job.scanned_right,
                    "hash_done": job.hash_done,
                    "hash_total": job.hash_total,
                    "reused": job.reused,
                },
                "counts": dict(job.counts),
            }

    def items(self, group: str, offset: int = 0, limit: int = 200) -> dict:
        if group not in ("only_left", "only_right", "unreadable"):
            raise ApiError("invalid_request", "group 应为 only_left、only_right 或 unreadable", details={"field": "group"})
        offset = max(0, offset)
        limit = max(1, min(limit, 5000))
        with self._lock:
            job = self._job
            if job is None or job.status != "done":
                raise ApiError("not_found", "还没有完成的比较结果", 404)
            rows = getattr(job, group)
            return {"id": job.id, "group": group, "total": len(rows), "items": rows[offset:offset + limit]}

    def csv_bytes(self) -> tuple[str, bytes]:
        with self._lock:
            job = self._job
            if job is None or job.status != "done":
                raise ApiError("not_found", "还没有完成的比较结果", 404)
            only_left = list(job.only_left)
            only_right = list(job.only_right)
            unreadable = list(job.unreadable)
            left_label, right_label = job.left["label"], job.right["label"]
            counts = dict(job.counts)

        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["分类", "所在文件夹", "相对路径", "大小(字节)", "说明"])
        for it in only_left:
            writer.writerow([
                "右边没找到",
                excel_safe(left_label),
                excel_safe(it["rel_path"]),
                it["size"],
                "",
            ])
        for it in only_right:
            writer.writerow([
                "左边没找到",
                excel_safe(right_label),
                excel_safe(it["rel_path"]),
                it["size"],
                "",
            ])
        for it in unreadable:
            writer.writerow([
                "读不了",
                excel_safe(left_label if it["side"] == "left" else right_label),
                excel_safe(it["rel_path"]),
                "",
                excel_safe(it["reason"]),
            ])
        if counts["different_path"]:
            writer.writerow(["两边都有但位置不同", "", "", "", f"共 {counts['different_path']} 个文件（按大小与头中尾内容抽查比较，非逐字节）"])
        # UTF-8 BOM，确保 Excel 打开中文不乱码
        data = ("\ufeff" + buf.getvalue()).encode("utf-8")
        return "folder-compare.csv", data

    def _run(self, job: CompareJob, left_root: Path, right_root: Path) -> None:
        try:
            def tick_left(n: int) -> None:
                with self._lock:
                    job.scanned_left = n

            def tick_right(n: int) -> None:
                with self._lock:
                    job.scanned_right = n

            left_files, left_bad = _walk_all(left_root, "left", job.cancel, tick_left)
            if job.cancel.is_set():
                self._finish_cancelled(job)
                return
            right_files, right_bad = _walk_all(right_root, "right", job.cancel, tick_right)
            if job.cancel.is_set():
                self._finish_cancelled(job)
                return

            left_by_size: dict[int, list[tuple[str, int, float]]] = defaultdict(list)
            right_by_size: dict[int, list[tuple[str, int, float]]] = defaultdict(list)
            for item in left_files:
                left_by_size[item[1]].append(item)
            for item in right_files:
                right_by_size[item[1]].append(item)

            common_sizes = left_by_size.keys() & right_by_size.keys()
            only_left: list[dict] = []
            only_right: list[dict] = []
            unreadable: list[dict] = [*left_bad, *right_bad]

            # 大小在另一边对不上的直接判为缺，不用读盘算指纹
            for sz, items in left_by_size.items():
                if sz not in common_sizes:
                    for rel, size, _mt in items:
                        only_left.append({"rel_path": rel, "size": size})
            for sz, items in right_by_size.items():
                if sz not in common_sizes:
                    for rel, size, _mt in items:
                        only_right.append({"rel_path": rel, "size": size})

            left_candidates = [it for sz in common_sizes for it in left_by_size[sz]]
            right_candidates = [it for sz in common_sizes for it in right_by_size[sz]]
            total_hash = len(left_candidates) + len(right_candidates)

            with self._lock:
                job.stage = "comparing"
                job.scanned_left = len(left_files)
                job.scanned_right = len(right_files)
                job.hash_total = total_hash

            left_cache = _load_fp_cache(self.store.conn, left_root) if left_candidates else {}
            right_cache = _load_fp_cache(self.store.conn, right_root) if right_candidates else {}

            def resolve_fps(side: str, root: Path, candidates: list[tuple[str, int, float]], cache: dict) -> list[tuple[str, int, str]]:
                resolved: list[tuple[str, int, str]] = []
                to_read: list[tuple[str, int]] = []
                reused_n = 0
                for rel, size, mtime in candidates:
                    hit = cache.get(rel)
                    if hit is not None and hit[0] == size and abs(hit[1] - mtime) <= 0.001:
                        resolved.append((rel, size, hit[2]))
                        reused_n += 1
                    else:
                        to_read.append((rel, size))
                if reused_n:
                    with self._lock:
                        job.reused += reused_n
                        job.hash_done += reused_n
                if not to_read or job.cancel.is_set():
                    return resolved
                with ThreadPoolExecutor(4) as ex:
                    for i in range(0, len(to_read), HASH_CHUNK):
                        if job.cancel.is_set():
                            return resolved
                        chunk = to_read[i:i + HASH_CHUNK]
                        results = list(ex.map(lambda item: _try_fingerprint(root / item[0]), chunk))
                        for (rel, size), (fp, err) in zip(chunk, results):
                            if fp is None:
                                unreadable.append({"side": side, "rel_path": rel, "reason": err or "无法读取"})
                            else:
                                resolved.append((rel, size, fp))
                        with self._lock:
                            job.hash_done += len(chunk)
                return resolved

            left_hashed = resolve_fps("left", left_root, left_candidates, left_cache)
            if job.cancel.is_set():
                self._finish_cancelled(job)
                return
            right_hashed = resolve_fps("right", right_root, right_candidates, right_cache)
            if job.cancel.is_set():
                self._finish_cancelled(job)
                return

            right_rels_by_fp: dict[str, set[str]] = defaultdict(set)
            for rel, _sz, fp in right_hashed:
                right_rels_by_fp[fp].add(rel)
            left_fps = {fp for _rel, _sz, fp in left_hashed}

            same_path = 0
            different_path = 0
            for rel, size, fp in left_hashed:
                r_rels = right_rels_by_fp.get(fp)
                if not r_rels:
                    only_left.append({"rel_path": rel, "size": size})
                elif rel in r_rels:
                    same_path += 1
                else:
                    different_path += 1

            for rel, size, fp in right_hashed:
                if fp not in left_fps:
                    only_right.append({"rel_path": rel, "size": size})

            only_left.sort(key=lambda x: x["rel_path"].casefold())
            only_right.sort(key=lambda x: x["rel_path"].casefold())
            unreadable.sort(key=lambda x: (x["side"], x["rel_path"].casefold()))

            with self._lock:
                job.only_left = only_left
                job.only_right = only_right
                job.unreadable = unreadable
                job.counts = {
                    "left_total": len(left_files),
                    "right_total": len(right_files),
                    "only_left": len(only_left),
                    "only_right": len(only_right),
                    "same_path": same_path,
                    "different_path": different_path,
                    "unreadable": len(unreadable),
                }
                job.stage = "done"
                job.status = "done"
                job.finished_at = now()
        except Exception as exc:
            with self._lock:
                job.status = "error"
                job.error = str(exc)
                job.finished_at = now()
        finally:
            self.store.close()

    def _finish_cancelled(self, job: CompareJob) -> None:
        with self._lock:
            job.status = "cancelled"
            job.finished_at = now()
