"""给浏览器放不动的视频提前生成 720p 小视频。

用户在文件夹页挑文件夹，后台一次做一个，放在数据目录的 small/ 下，按内容指纹命名：
同一份内容只做一次，挪位置、改名都不用重做，删了可以随时重做，不进每日备份。原视频文件夹一个字节都不写。
要不要做沿用 search._pick_playable：有相机小副本、原片本来就能直接放的都不做。
"""
import logging
import os
import shutil
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

from . import folders, search, settings, video
from .errors import ApiError
from .store import record_error

log = logging.getLogger(__name__)

STAGE = "small"
GB = 1024 ** 3
MIN_FREE = 5 * GB          # 数据目录所在的盘剩不到这么多就停
VIDEO_BPS = 4_000_000      # 画面码率封顶，估算空间也按它算（实际多半更小）
AUDIO_BPS = 128_000
LONG_EDGE = 1280
SAMPLE_S = 10              # 估算时间时实测这么长的一段
HW_TRIAL_S = 2


def root(cfg) -> Path:
    return cfg.data_dir / "small"


def root_of(conn) -> Path:
    """接口里只有数据库连接时，从 library.db 的位置找到数据目录。"""
    main = next(r[2] for r in conn.execute("PRAGMA database_list") if r[1] == "main")
    return Path(main).parent / "small"


def file_for(base: Path, fingerprint: str) -> Path:
    return base / fingerprint[:2] / f"{fingerprint}.mp4"


def ready(base: Path, fingerprint: str | None) -> Path | None:
    if not fingerprint:
        return None
    p = file_for(base, fingerprint)
    return p if p.is_file() else None


# ---------- 选了哪些文件夹 ----------

def covers(outer: dict, inner: dict) -> bool:
    """选了上级文件夹就包含下级。"""
    if outer["folder_id"] != inner["folder_id"]:
        return False
    return not outer["dir"] or inner["dir"] == outer["dir"] or inner["dir"].startswith(outer["dir"] + "/")


def _where(sel: list[dict]) -> tuple[str, list]:
    clauses, args = [], []
    for s in sel:
        if s["dir"]:
            clauses.append("(p.folder_id=? AND (p.dir=? OR substr(p.dir, 1, ?)=?))")
            args += [s["folder_id"], s["dir"], len(s["dir"]) + 1, s["dir"] + "/"]
        else:
            clauses.append("p.folder_id=?")
            args.append(s["folder_id"])
    return " OR ".join(clauses) or "0", args


def jobs(conn, sel: list[dict], photo_id: int | None = None) -> tuple[list[dict], int]:
    """选中范围里要生成的每一段视频（同一份内容只算一次），以及还没读出信息、暂时判断不了的视频数。"""
    where, args = _where(sel)
    if photo_id is not None:
        where, args = f"({where}) AND p.id=?", [*args, photo_id]
    rows = conn.execute(
        f"""SELECT p.id AS photo_id, p.folder_id, f.id AS file_id, f.rel_path, f.kind, f.role,
                   c.fingerprint, v.codec, v.duration_s, v.audio, v.playable, fs.status AS folder_status, d.path AS root
            FROM photos p JOIN files f ON f.photo_id=p.id AND f.kind IN ('video', 'proxy')
            JOIN u.folders d ON d.id=p.folder_id AND d.removed_at IS NULL
            LEFT JOIN folder_state fs ON fs.folder_id=p.folder_id
            LEFT JOIN contents c ON c.id=f.content_id LEFT JOIN videos v ON v.content_id=f.content_id
            WHERE p.is_video=1 AND ({where})
            ORDER BY p.folder_id, p.dir, p.stem, p.id, f.role<>'primary', f.rel_path""", args).fetchall()
    by_photo: dict[int, list] = {}
    for r in rows:
        by_photo.setdefault(r["photo_id"], []).append(r)
    out, seen, unread = [], set(), 0
    for group in by_photo.values():
        segments = [r for r in group if r["kind"] == "video"]
        proxies = [r for r in group if r["kind"] == "proxy"]
        if not segments or any(s["codec"] is None or s["fingerprint"] is None for s in segments):
            unread += bool(segments)
            continue
        for seg in segments:
            if search._pick_playable(seg, proxies, len(segments)) is not None or seg["fingerprint"] in seen:
                continue
            seen.add(seg["fingerprint"])
            out.append({k: seg[k] for k in ("photo_id", "folder_id", "file_id", "rel_path", "fingerprint", "duration_s", "audio", "folder_status", "root")})
    return out, unread


def _failed(conn) -> dict[int, str]:
    return {r[0]: r[1] for r in conn.execute("SELECT photo_id, message FROM errors WHERE stage=?", (STAGE,))}


def _est_bytes(job: dict) -> int:
    return int((job["duration_s"] or 0) * (VIDEO_BPS + (AUDIO_BPS if job["audio"] else 0)) / 8)


def used_bytes(base: Path) -> int:
    total = 0
    try:
        for d in base.iterdir():
            if d.is_dir() and d.name != "tmp":
                total += sum(f.stat().st_size for f in d.iterdir() if f.suffix == ".mp4")
    except OSError:
        pass
    return total


def _norm(conn, folder_id, raw_dir) -> dict:
    if type(folder_id) is not int or folder_id not in folders.paths(conn):
        raise ApiError("not_found", "没有这个照片文件夹", 404)
    if raw_dir is not None and not isinstance(raw_dir, str):
        raise search.bad("dir", "应为文件夹里面的相对路径")
    return {"folder_id": folder_id, "dir": search.norm_dir(raw_dir or "")}


def select(store, folder_id, raw_dir) -> None:
    target = _norm(store.conn, folder_id, raw_dir)
    sel = settings.load(store.conn).small_video_dirs
    if any(covers(s, target) for s in sel):
        return
    settings.update(store, {"small_video_dirs": [s for s in sel if not covers(target, s)] + [target]})


def unselect(store, folder_id, raw_dir) -> set[str]:
    """取消一个文件夹，删掉只属于它的小视频；返回删掉的内容指纹。"""
    target = _norm(store.conn, folder_id, raw_dir)
    sel = settings.load(store.conn).small_video_dirs
    if target not in sel:
        raise ApiError("not_found", "这个文件夹没有在生成小视频", 404)
    rest = [s for s in sel if s != target]
    keep = {j["fingerprint"] for j in jobs(store.conn, rest)[0]} if rest else set()
    gone = {j["fingerprint"] for j in jobs(store.conn, [target])[0]} - keep
    settings.update(store, {"small_video_dirs": rest})
    base = root(store.cfg)
    for fp in gone:
        file_for(base, fp).unlink(missing_ok=True)
    return gone


def clear(store) -> None:
    """全部删除：已生成的小视频和选过的文件夹都清掉。"""
    settings.update(store, {"small_video_dirs": []})
    base = root(store.cfg)
    if base.is_dir():
        for d in base.iterdir():
            if d.is_dir() and d.name != "tmp":
                shutil.rmtree(d, ignore_errors=True)


def overview(store, current: dict | None = None) -> dict:
    """设置页：全部已选的、进度、占用空间。"""
    conn, base = store.conn, root(store.cfg)
    s = settings.load(conn)
    names = {f["id"]: f["name"] for f in folders.rows(conn)}
    failed = _failed(conn)
    items = []
    for sel in s.small_video_dirs:
        if sel["folder_id"] not in names:
            continue  # 文件夹移除了；重新添加后接着做
        todo, unread = jobs(conn, [sel])
        made = [ready(base, j["fingerprint"]) for j in todo]
        items.append({
            **sel, "name": names[sel["folder_id"]],
            "total": len(todo), "done": sum(p is not None for p in made),
            "failed": sum(1 for j, p in zip(todo, made) if p is None and j["photo_id"] in failed),
            "unread": unread, "bytes": sum(p.stat().st_size for p in made if p is not None),
        })
    try:
        free = shutil.disk_usage(store.cfg.data_dir).free
    except OSError:
        free = None
    return {"available": _tools(store.cfg) is not None, "paused": s.small_video_paused, "limit_gb": s.small_video_limit_gb,
            "used_bytes": used_bytes(base), "free_bytes": free, "folder": str(base),
            "state": current or {"state": "idle"}, "folders": items}


def photo_state(store, photo_id: int, folder_id: int, photo_dir: str, current: dict | None) -> dict | None:
    """看大图时给主人看的一句话：可以生成 / 正在排队 / 正在生成 / 没能生成。"""
    conn = store.conn
    s = settings.load(conn)
    sel = s.small_video_dirs
    mine = jobs(conn, [{"folder_id": folder_id, "dir": ""}], photo_id)[0]
    if not mine:
        return None
    if msg := _failed(conn).get(photo_id):
        return {"state": "failed", "message": msg}
    if not any(covers(s, {"folder_id": folder_id, "dir": photo_dir}) for s in sel):
        return {"state": "none"}
    if current and current.get("state") == "working" and current.get("fingerprint") in {j["fingerprint"] for j in mine}:
        return {"state": "working"}
    return {"state": "paused" if s.small_video_paused else "queued"}


def estimate(store, folder_id, raw_dir, measure: bool = False, stop=lambda: False) -> dict:
    """选之前告诉用户：多少个、多长、大概多大、按这台机器的速度大概多久（测不了就是 null）。"""
    target = _norm(store.conn, folder_id, raw_dir)
    todo, unread = jobs(store.conn, [target])
    base, failed = root(store.cfg), _failed(store.conn)
    left = [j for j in todo if ready(base, j["fingerprint"]) is None and j["photo_id"] not in failed]
    seconds = sum(j["duration_s"] or 0 for j in left)
    out = {"videos": len(left), "done": len(todo) - len(left), "unread": unread, "duration": round(seconds, 1),
           "bytes": sum(_est_bytes(j) for j in left), "seconds": None,
           "selected": any(covers(s, target) for s in settings.load(store.conn).small_video_dirs)}
    if measure and left:
        speed = measure_speed(store, max(left, key=lambda j: j["duration_s"] or 0), stop)
        out["seconds"] = round(seconds / speed) if speed else None
    return out


# ---------- 转码 ----------

_hw: dict[str, str | None] = {}       # ffmpeg 路径 -> 试过能用的显卡编码器（None 表示用处理器）
_filters: dict[str, bool] = {}


def _tools(cfg) -> video.Tools | None:
    from . import scan
    return video.Tools(cfg.ffmpeg, cfg.ffprobe, "config", "ready", ()) if scan.has_ffmpeg(cfg) else None


def threads() -> int:
    # 处理器模式只用少量线程，看照片不能变卡
    return max(1, min(4, (os.cpu_count() or 2) // 4))


def _has_zscale(ffmpeg: str) -> bool:
    if ffmpeg not in _filters:
        try:
            out = subprocess.run([ffmpeg, "-hide_banner", "-filters"], capture_output=True, timeout=10).stdout
            _filters[ffmpeg] = b" zscale " in out and b" tonemap " in out
        except (OSError, subprocess.SubprocessError):
            _filters[ffmpeg] = False
    return _filters[ffmpeg]


def _hw_candidates(ffmpeg: str) -> list[str]:
    try:
        encoders = subprocess.run([ffmpeg, "-hide_banner", "-encoders"], capture_output=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    found = []
    if sys.platform == "darwin" and b"h264_videotoolbox" in encoders:
        found.append("videotoolbox")
    if b"h264_nvenc" in encoders and (shutil.which("nvidia-smi") or Path("/dev/nvidiactl").exists()):
        found.append("nvenc")
    if b"h264_vaapi" in encoders and Path("/dev/dri/renderD128").exists():
        found.append("vaapi")
    return found


def target_size(w: int, h: int) -> tuple[int, int]:
    """长边 1280，不放大，宽高取偶数。"""
    k = min(1.0, LONG_EDGE / max(w, h))
    return max(2, round(w * k / 2) * 2), max(2, round(h * k / 2) * 2)


def command(ffmpeg: str, src: Path, dst: str, info: dict, encoder: str, *, start: float | None = None,
            length: float | None = None, progress: Path | None = None) -> list[str]:
    n = str(threads())
    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-v", "error", "-y"]
    if encoder == "vaapi":
        cmd += ["-init_hw_device", "vaapi=va:/dev/dri/renderD128", "-filter_hw_device", "va", "-hwaccel", "vaapi", "-hwaccel_device", "va"]
    elif encoder == "videotoolbox":
        cmd += ["-hwaccel", "videotoolbox"]
    elif encoder == "nvenc":
        cmd += ["-hwaccel", "cuda"]
    else:
        cmd += ["-threads", n]
    if start:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(src)]
    if length:
        cmd += ["-t", f"{length:.3f}"]
    # 只要第一路画面和第一路声音：定位轨、元数据和章节都不带进去；旋转由 ffmpeg 解码时写正
    cmd += ["-map", "0:v:0", "-map", "0:a:0?", "-map_metadata", "-1", "-map_chapters", "-1", "-sn", "-dn"]
    w, h = target_size(info["width"], info["height"])
    vf = []
    if (w, h) != (info["width"], info["height"]):
        vf.append(f"scale={w}:{h}:flags=bicubic")
    hdr = info.get("is_hdr") and _has_zscale(ffmpeg)
    if hdr:
        vf += [video._hdr_filter(info), "scale=out_color_matrix=bt709:out_range=tv"]  # 和封面一样转成普通色彩
    if (info.get("fps") or 0) > 30.5:
        vf.append("fps=30")
    vf += ["format=nv12", "hwupload"] if encoder == "vaapi" else ["format=yuv420p"]
    cmd += ["-vf", ",".join(vf)]
    rate = ["-b:v", "3500k", "-maxrate", "4M", "-bufsize", "8M"]
    if encoder == "videotoolbox":
        cmd += ["-c:v", "h264_videotoolbox", "-profile:v", "high", *rate]
    elif encoder == "nvenc":
        cmd += ["-c:v", "h264_nvenc", "-preset", "p4", "-profile:v", "high", "-rc", "vbr", "-cq", "24", *rate]
    elif encoder == "vaapi":
        cmd += ["-c:v", "h264_vaapi", "-profile:v", "high", *rate]
    else:
        cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-maxrate", "4M", "-bufsize", "8M",
                "-profile:v", "high", "-threads", n]
    if hdr:
        cmd += ["-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv"]
    cmd += ["-c:a", "aac", "-b:a", "128k", "-ac", "2", "-movflags", "+faststart"]
    if progress:
        cmd += ["-progress", str(progress), "-nostats"]
    return cmd + ["-f", "mp4" if dst != "-" else "null", dst]


def _low_priority(cmd: list[str]) -> tuple[list[str], dict]:
    if sys.platform == "win32":
        return cmd, {"creationflags": subprocess.BELOW_NORMAL_PRIORITY_CLASS}
    # 不用 preexec_fn：服务是多线程的，fork 之后在子进程里跑 Python 有卡死的风险。nice 会直接换成 ffmpeg，进程号不变，照样能挂起
    return (["nice", "-n", "10", *cmd] if shutil.which("nice") else cmd), {}


def run(cmd: list[str], control, timeout: float, errlog: Path) -> None:
    """跑一次 ffmpeg。control() 返回 go / wait / stop：wait 时把进程挂起让路；不能挂起的系统（Windows）上低优先级跑完当前这一个，只有 stop 才杀掉。
    超时只算真正在跑的时间。"""
    cmd, options = _low_priority(cmd)
    with open(errlog, "wb") as err:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err, **options)
    can_suspend = hasattr(signal, "SIGSTOP")
    suspended, active, last = False, 0.0, time.monotonic()
    try:
        while proc.poll() is None:
            try:
                proc.wait(0.2)
                break
            except subprocess.TimeoutExpired:
                pass
            now = time.monotonic()
            active += 0 if suspended else now - last
            last = now
            want = control()
            if want == "stop":
                raise video.VideoError("stopped", "已暂停")
            if want == "wait" and can_suspend and not suspended:
                proc.send_signal(signal.SIGSTOP)
                suspended = True
            elif want == "go" and suspended:
                proc.send_signal(signal.SIGCONT)
                suspended = False
            if active > timeout:
                raise video.VideoError("timeout", f"生成超时（超过 {int(timeout)} 秒），文件可能有问题")
    finally:
        if proc.poll() is None:
            if suspended:
                proc.send_signal(signal.SIGCONT)
            proc.kill()
            proc.wait()
    if proc.returncode != 0:
        tail = errlog.read_bytes()[-400:].decode("utf-8", errors="replace").strip().splitlines()
        raise video.VideoError("corrupt", f"生成失败：{tail[-1] if tail else '文件可能坏了'}")


def pick_encoder(tools: video.Tools, src: Path, info: dict, tmp: Path) -> str:
    """有显卡能用就用：先拿这个视频试一小段，失败就退回处理器。试过的结果整个进程内沿用。"""
    if tools.ffmpeg not in _hw:
        _hw[tools.ffmpeg] = None
        for enc in _hw_candidates(tools.ffmpeg):
            try:
                run(command(tools.ffmpeg, src, "-", info, enc, length=HW_TRIAL_S), lambda: "go", 60, tmp / "trial.log")
                _hw[tools.ffmpeg] = enc
                break
            except video.VideoError as exc:
                reason = exc.message.replace(str(src), "<video>")
                log.warning("生成小视频试用显卡编码器 %s 失败，退回处理器：%s", enc, reason)
                continue
            finally:
                (tmp / "trial.log").unlink(missing_ok=True)
    return _hw[tools.ffmpeg] or "cpu"


def encode(tools: video.Tools, src: Path, dst: Path, info: dict, control, *, encoder: str | None = None,
           start: float | None = None, length: float | None = None, progress: Path | None = None) -> str:
    """生成到 dst（临时文件），返回实际用的编码器。显卡失败就用处理器再来一次。"""
    tmp = dst.parent
    enc = encoder or pick_encoder(tools, src, info, tmp)
    timeout = 300 + 30 * (length or info["duration"] or 0)
    errlog = dst.with_suffix(".log")
    try:
        for attempt in (enc, "cpu") if enc != "cpu" and encoder is None else (enc,):
            try:
                run(command(tools.ffmpeg, src, str(dst), info, attempt, start=start, length=length, progress=progress), control, timeout, errlog)
                return attempt
            except video.VideoError as exc:
                if exc.code in ("stopped", "timeout") or attempt == "cpu":
                    raise
        raise AssertionError("unreachable")
    finally:
        errlog.unlink(missing_ok=True)


def measure_speed(store, job: dict, stop=lambda: False) -> float | None:
    """用其中一个视频实测一小段，返回每秒能做几秒视频；测不了返回 None，不编。"""
    tools = _tools(store.cfg)
    if tools is None:
        return None
    src = Path(job["root"]) / job["rel_path"]
    tmp = root(store.cfg) / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    dst = tmp / f"sample-{uuid.uuid4().hex}.mp4"
    try:
        info = video.probe(src, tools=tools, timeout=30)
        length = min(SAMPLE_S, info["duration"])
        start = max(0.0, min(info["duration"] * 0.3, info["duration"] - length))
        began = time.monotonic()
        encode(tools, src, dst, info, lambda: "stop" if stop() else "go", start=start, length=length)
        return length / max(0.05, time.monotonic() - began)
    except (video.VideoError, OSError):
        return None
    finally:
        dst.unlink(missing_ok=True)


def _progress(path: Path, total: float) -> float | None:
    try:
        tail = path.read_bytes()[-600:].decode("ascii", errors="ignore")
    except OSError:
        return None
    for line in reversed(tail.splitlines()):
        if line.startswith("out_time_us=") and line[12:].strip().isdigit() and total:
            return min(1.0, int(line[12:]) / 1e6 / total)
    return None


def _clean_tmp(tmp: Path) -> None:
    """断电、退出时没做完的那个：临时文件删掉，重来。"""
    if not tmp.is_dir():
        return
    for p in tmp.iterdir():
        if p.name.startswith("job-") or (p.name.startswith("sample-") and time.time() - p.stat().st_mtime > 600):
            p.unlink(missing_ok=True)


def work(store, control, report=lambda **kw: None, *, encoder: str | None = None) -> str:
    """做一个。返回 done（做完或记下失败）、idle（没有要做的）、paused、busy（别的后台任务在忙）、
    full（到容量上限）、disk（磁盘不够）、offline（要做的都在没连上的文件夹里）、stopped、unavailable。"""
    s = settings.load(store.conn)
    if s.small_video_paused:
        return "paused"
    if not s.small_video_dirs:
        return "idle"
    tools = _tools(store.cfg)
    if tools is None:
        return "unavailable"
    base = root(store.cfg)
    tmp = base / "tmp"
    _clean_tmp(tmp)
    failed = _failed(store.conn)
    todo = [j for j in jobs(store.conn, s.small_video_dirs)[0] if j["photo_id"] not in failed and ready(base, j["fingerprint"]) is None]
    if not todo:
        return "idle"
    if control() == "wait":
        return "busy"
    job = next((j for j in todo if j["folder_status"] != "offline" and os.path.isdir(j["root"])), None)
    if job is None:
        return "offline"
    if shutil.disk_usage(store.cfg.data_dir).free < MIN_FREE:
        return "disk"
    if used_bytes(base) + _est_bytes(job) > s.small_video_limit_gb * GB:
        return "full"
    src = Path(job["root"]) / job["rel_path"]
    tmp.mkdir(parents=True, exist_ok=True)
    dst = tmp / f"job-{job['fingerprint']}.mp4"
    prog = dst.with_suffix(".progress")
    name = job["rel_path"].rsplit("/", 1)[-1]
    report(state="working", photo_id=job["photo_id"], fingerprint=job["fingerprint"], name=name, progress=0.0)
    checked = [time.monotonic(), None]

    def watch():
        # 生成途中也看着磁盘：快满了就停下
        if time.monotonic() - checked[0] > 5:
            checked[0] = time.monotonic()
            if shutil.disk_usage(store.cfg.data_dir).free < MIN_FREE:
                checked[1] = "disk"
                return "stop"
            report(state="working", photo_id=job["photo_id"], fingerprint=job["fingerprint"], name=name,
                   progress=_progress(prog, job["duration_s"] or 0) or 0.0)
        return control()

    try:
        info = video.probe(src, tools=tools, timeout=60)
        encode(tools, src, dst, info, watch, encoder=encoder, progress=prog)
        got = video.probe(dst, tools=tools, timeout=60)
        if abs(got["duration"] - info["duration"]) >= 1.0:
            raise video.VideoError("corrupt", f"生成的小视频只有 {got['duration']:.1f} 秒，原片 {info['duration']:.1f} 秒，原文件可能不完整")
        with open(dst, "rb+") as f:
            os.fsync(f.fileno())
        final = file_for(base, job["fingerprint"])
        final.parent.mkdir(parents=True, exist_ok=True)
        os.replace(dst, final)
        return "done"
    except video.VideoError as exc:
        if exc.code == "stopped":
            return checked[1] or "stopped"
        if exc.code == "not_found" and not os.path.isdir(job["root"]):
            return "offline"  # 生成途中文件夹断开了：等它连上
        with store.tx() as c:
            record_error(c, job["photo_id"], STAGE, exc.message)
        return "done"
    finally:
        dst.unlink(missing_ok=True)
        prog.unlink(missing_ok=True)
        report(state=None)
