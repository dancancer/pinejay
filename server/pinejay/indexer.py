"""后台整理照片。

整理照片分两条线并行：
- files：扫描 → 指纹 → 星标对应 → 拍摄参数 → 预览。按批交替进行、新照片优先，第一次整理几万张时也能马上开始浏览。
- insight：自动修图 → 图像向量 → 视觉模型描述 → 地点。可能要跑几天，单独一条线，不耽误发现新照片。
地图的地形另用一个线程下载，和照片无关，暂停分析时也照样下。
"""
import logging
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from . import adjust, clock, content, copies, edits, embed, folders, geo, meta, models, people, places, preview, relief, scan, scan_report, search, similar, settings, small, trips, tuck, userdata, vision
from .store import now
from .vision import ModelUnavailable

log = logging.getLogger(__name__)

BATCH = 200
INSIGHT_BATCH = 32
EMBED_BATCH = 2000     # 一次取这么多张来排队，实际看多少由 embed.ROUND 限时
PEOPLE_BATCH = 64
LARGE_BATCH = 64       # 给原片补 4K 预览，每批这么多张
ADJUST_BATCH = 16      # 一张要一两秒，批小一点，别的步骤不用久等
MIGRATE_BATCH = 64     # 后台把旧 JPEG 转进 previews.db，每批转这么多张
VIDEO_BATCH_SECONDS = 20.0  # 两轮扫描之间每次最多做这么多秒的视频，做完立刻检查是否要扫新照片
VIDEO_IDENTIFY_BATCH = 64
VIDEO_STEP_BATCH = 20
DERIVE_EVERY = 60      # 整理期间每隔这么多秒统一校正一次时间和地点
MODEL_RETRY = 120      # 模型连不上时，过这么多秒再试
RELIEF_EVERY = 600     # 每隔这么多秒看一次缺不缺地形：上次没下成的再试，被删掉的重新下
DISK_LOW_BYTES = 1 * 2 ** 30  # 数据目录剩余不到 1 GB 时暂停后台写入，留空间给用户操作
DISK_CHECK_EVERY = 60  # 空间不够时每隔这么多秒复查一次，清出空间后自动接着做
SMALL_WAIT = {"done": 0, "busy": 5, "stopped": 1}  # 生成小视频的各种结果之后等多久再看；其余（没活、满了、没连上）等 60 秒或被叫醒


class Context:
    """各步骤共用的东西。since 是本轮开始时间，本轮失败过的照片不在同一轮里反复重试。"""

    def __init__(self, store, stop: threading.Event, device: dict | None = None, *, since: str | None = None):
        self.store, self.cfg, self._stop = store, store.cfg, stop
        self.looker, self.device = None, {} if device is None else device  # 看图用的模型，和它现在跑在哪上面
        self.since = since or datetime.now().astimezone().isoformat()
        self.known = store.conn.execute("SELECT COALESCE(MAX(id), 0) FROM contents").fetchone()[0]  # 编号不超过它的内容，这一轮之前就见过
        self.reader = meta.Reader(store.cfg.exiftool)
        self.pool = preview.Pool(store.cfg.workers)
        self._finder = None
        self.need_files = False
        self.adjust_down = None  # 几台修图服务里有断了的，其余照常在修

    def stopped(self) -> bool:
        return self._stop.is_set()

    def face_finder(self) -> people.Finder:
        if self._finder is None:
            self._finder = people.Finder(models.fetch(self.cfg, people.FILES, self.stopped))
        return self._finder

    def close(self) -> None:
        self.reader.close()
        self.pool.close()


def derive(store) -> None:
    """重新校正时间、确定地点、更新搜索文字。手动修正撤销后也用它恢复自动结果。"""
    edits.sync_locations(store)
    edits.rebuild_missing_renders(store)
    copies.refresh(store, refresh_tuck=False)
    tuck.refresh(store, refresh_trips=False, refresh_similar=False)
    similar.refresh(store)
    clock.run(store)
    geo.refresh(store)
    search.refresh_texts(store)
    trips.refresh(store)


FILE_STEPS = (("identify", content.run), ("meta", meta.run), ("preview", preview.run), ("similar", similar.run))


def index_once(store, accept_missing=(), stop: threading.Event | None = None, report=lambda **kw: None, *,
               include_videos: bool = True) -> dict:
    """跑一轮 files 线。命令行和测试默认把照片和视频都做完；后台循环传 include_videos=False，扫描加照片做完即结束一轮，视频留到两轮之间分批做。"""
    ctx = Context(store, stop or threading.Event())
    result = {"folders": {}, "stopped": False}
    try:
        # user.db 刚从备份恢复、library.db 刚重建时，先按位置把星标接上，不用等整轮做完
        userdata.relink(store)
        people.tidy(store)
        changed = False
        for f in folders.rows(store.conn):
            if ctx.stopped():
                break
            report(stage="scan", folder_id=f["id"])
            r = scan.run(store, f, accept_missing=f["id"] in accept_missing)
            result["folders"][f["id"]] = r
            changed |= bool(r["added"] or r["changed"] or r["removed"])
        if changed:
            userdata.relink(store)
        derived_at, worked = time.monotonic(), changed
        # 每一轮先把照片全部做完，再做视频，不让耗时的视频拖慢照片出现
        for media in (("photo", "video") if include_videos else ("photo",)):
            phase_worked = False
            while not ctx.stopped():
                n = 0
                for name, step in FILE_STEPS:
                    if ctx.stopped():
                        break
                    report(stage=name)
                    n += step(ctx, BATCH, media=media)
                if not n:
                    break
                worked = phase_worked = True
                if time.monotonic() - derived_at > DERIVE_EVERY:
                    userdata.relink(store)
                    derive(store)
                    derived_at = time.monotonic()
            if media == "photo" and phase_worked and not ctx.stopped():
                userdata.relink(store)
                derive(store)
                derived_at = time.monotonic()
        if not ctx.stopped():
            report(stage="finish")
            if worked:
                userdata.relink(store)
            # 改了时区设置或时钟规则时没有文件变化，也要重算；没有可改的几乎不花时间
            derive(store)
            scan_report.finalize_if_ready(store, ctx.since)
        elif worked:
            # 扫描中途被停止时，已经读出参数的照片也要算完收起标记
            tuck.refresh(store)
        result["stopped"] = ctx.stopped()
    finally:
        ctx.close()
    return result


def index_video_batch(store, stop: threading.Event, report=lambda **kw: None, *,
                      budget: float | None = None, yield_check=None, since: str | None = None) -> int:
    """两轮扫描之间处理一小批视频（总限时约 budget 秒），做完就交还控制权给扫描。"""
    if not scan.has_ffmpeg(store.cfg):
        return 0
    ctx = Context(store, stop, since=since)
    paused = lambda: ctx.stopped() or bool(yield_check and yield_check())
    limit_s = VIDEO_BATCH_SECONDS if budget is None else budget
    deadline = time.monotonic() + limit_s
    done = 0
    try:
        if not paused():
            report(stage="identify")
            done += content.run(ctx, VIDEO_IDENTIFY_BATCH, media="video")
        if not paused() and time.monotonic() < deadline:
            report(stage="meta")
            # 给元数据和封面共分 20 秒，避免单批先跑完 20 秒元数据又跑 20 秒封面
            meta_deadline = min(deadline, time.monotonic() + min(limit_s, max(0.5, limit_s * 0.5)))
            done += meta.run(ctx, VIDEO_STEP_BATCH, media="video", deadline=meta_deadline, yield_check=yield_check)
        if not paused() and time.monotonic() < deadline:
            report(stage="preview")
            done += preview.run(ctx, VIDEO_STEP_BATCH, media="video", deadline=deadline, yield_check=yield_check)
        if done and not paused():
            userdata.relink(store)
            derive(store)
        if not paused():
            scan_report.finalize_if_ready(store, ctx.since)
        return done
    finally:
        ctx.close()


class Lane:
    """一个后台线程，等到有事或到点就做一轮。"""

    def __init__(self, name: str, body):
        self.wake, self.stop = threading.Event(), threading.Event()
        self.thread = threading.Thread(target=body, name=name, daemon=True)


class Indexer:
    def __init__(self, store):
        self.store = store
        self.closing = threading.Event()
        self.files = Lane("pinejay-files", self._files_loop)
        self.insight = Lane("pinejay-insight", self._insight_loop)
        self.relief = Lane("pinejay-relief", self._relief_loop)
        self.small = Lane("pinejay-small", self._small_loop)
        self._small: dict = {"state": "idle"}  # 小视频现在在做哪个，或者为什么停着
        self._lock = threading.Lock()
        self._state = {"files": {"stage": None}, "video": {"stage": None}, "insight": {"stage": None}}
        self._accept: set[int] = set()
        self._last_at: datetime | None = None
        self._last: dict | None = None
        self._waiting: str | None = None   # 模型连不上的原因
        self._problems: dict[str, str] = {}  # 哪一步因为模型还没下载好而停着
        self._relief_problem: str | None = None  # 地形下载不了的原因
        self._relief_busy = False          # 正在下载地形，或者马上就要开始
        self._device: dict = {}            # 最近一次看图用的是显卡还是处理器，见 embed.Looker
        self._counts: tuple | None = None
        self._backup_retry_at = 0.0
        self._scan_due = threading.Event()
        self._similar_due = threading.Event()

    def start(self) -> None:
        self._scan_due.set()
        self.files.wake.set()
        self.files.thread.start()
        self.insight.thread.start()
        self.relief.thread.start()
        self.small.thread.start()
        threading.Thread(target=self._guard, args=(lambda: places.warmup(self.store.cfg.places_file),),
                         name="pinejay-places", daemon=True).start()

    def close(self, timeout: float = 5) -> bool:
        """返回是否都停干净了；等模型回复的请求可能还卡着，由调用方决定是否强行退出。"""
        self.closing.set()
        lanes = (self.files, self.insight, self.relief, self.small)
        for lane in lanes:
            lane.stop.set()
            lane.wake.set()
        deadline = time.monotonic() + timeout
        for lane in lanes:
            if lane.thread.is_alive():
                lane.thread.join(max(0.0, deadline - time.monotonic()))
        return not any(lane.thread.is_alive() for lane in lanes)

    # ---------- 给接口用 ----------

    def trigger(self, accept_missing=()) -> None:
        with self._lock:
            self._accept |= set(accept_missing)
        self._scan_due.set()
        self.files.stop.clear()
        self.files.wake.set()

    def refresh_similar(self) -> None:
        """只在编辑从无到有或从有到无时交给后台重算连拍封面，不扫磁盘也不拖慢接口。"""
        self._similar_due.set()
        self.files.wake.set()

    def halt(self) -> None:
        """停下这一轮；已处理的保留，下次从剩下的继续。"""
        self.files.wake.clear()
        self.files.stop.set()

    def settings_changed(self, keys) -> None:
        self._waiting = None
        self._counts = None
        if {"home_timezone", "camera_clock", "scan_interval_minutes", "group_similar"} & set(keys):
            self._scan_due.set()
            self.files.wake.set()  # 重算时间和归拢；扫描没有变化时很快
        if "map_relief" in keys:
            self._relief_problem, self._relief_busy = None, True
            self.relief.stop.set()  # 正在下载时先停下，按新的设置重来；下了一半的留着接着下
            self.relief.wake.set()
        if {"small_video_paused", "small_video_limit_gb", "small_video_dirs"} & set(keys):
            if "small_video_paused" in keys:
                self.small.stop.set()  # 暂停要马上停下；没做完的那个以后重来
            self.small.wake.set()
        self.insight.wake.set()

    def _due(self, minutes: int) -> datetime | None:
        return self._last_at + timedelta(minutes=minutes) if minutes and self._last_at else None

    def _report(self, lane: str, **kw) -> None:
        with self._lock:
            started = self._state[lane].get("started_at") or now()
            self._state[lane] = {"started_at": started, **kw} if kw.get("stage") else {"stage": None}

    def _disk_low(self) -> bool:
        """数据目录剩余空间不到 1 GB 时返回 True；读不到时不误拦。"""
        try:
            return shutil.disk_usage(self.store.cfg.data_dir).free < DISK_LOW_BYTES
        except OSError:
            return False

    def _wait_if_disk_low(self, lane: Lane) -> bool:
        """空间不足时暂停当前后台线程并定时复查，清出空间后自动继续。"""
        if not self._disk_low():
            return False
        lane.wake.clear()
        if self.closing.is_set():
            return True
        lane.wake.wait(DISK_CHECK_EVERY)
        return True

    def _backup_if_due(self) -> None:
        """每日备份照常执行；硬盘真写满时只记一行告警，隔一小时或空间恢复后再试。"""
        if time.monotonic() < self._backup_retry_at:
            return
        try:
            userdata.backup_if_due(self.store.cfg)
            self._backup_retry_at = 0.0
        except Exception as exc:
            log.warning("自动备份用户数据失败：%s", exc)
            self._backup_retry_at = time.monotonic() + 3600

    def status(self) -> dict:
        conn = self.store.conn
        with self._lock:
            files, vid, insight, last, waiting = (
                dict(self._state["files"]), dict(self._state["video"]), dict(self._state["insight"]), self._last, self._waiting
            )
        s, device, looking = settings.load(conn), dict(self._device), insight["stage"] == "embed"
        due, model = self._due(s.scan_interval_minutes), embed.MODELS[s.semantic_model]
        top, wanted = relief.top(self.store.cfg, s), s.map_relief == "on"
        return {
            "running": files["stage"] is not None, "stage": files["stage"], "folder_id": files.get("folder_id"),
            "started_at": files.get("started_at"), "last_finished": last,
            "next_scan_at": due.isoformat(timespec="seconds") if due else None,
            "disk_low": self._disk_low(),
            "video": {"running": vid["stage"] is not None, "stage": vid["stage"], "started_at": vid.get("started_at")},
            "progress": self._progress(conn, s),
            "insight": {"running": insight["stage"] is not None, "stage": insight["stage"], "paused": s.analysis_paused, "waiting_for_model": waiting,
                        "people_problem": self._problems.get("people"), "semantic_problem": None if looking else self._problems.get("embed"),  # 正在重试或已经好了，就不再说上次的问题
                        "preview_problem": self._problems.get("preview_migrate") or self._problems.get("large"), "adjust_problem": self._problems.get("adjust") if s.auto_adjust and s.adjust_url else None,
                        "semantic_download": embed.downloading(self.store.cfg, model) if looking else None,
                        "semantic_device": device if device.pop("model", None) == model.name else None},
            "relief": {"top": top, "download": relief.progress(self.store.cfg) if wanted and not top and self._relief_busy else None,
                       "problem": self._relief_problem if wanted else None},
        }

    def _progress(self, conn, s) -> dict:
        # 通读全库要几十毫秒，界面又会不停轮询，结果留两秒
        cached = self._counts
        if cached and time.monotonic() - cached[0] < 2:
            return cached[1]
        total, identified, ready, large = conn.execute(
            """SELECT COUNT(*), COALESCE(SUM(p.content_id IS NOT NULL),0), COALESCE(SUM(c.preview_edge IS NOT NULL),0), COALESCE(SUM(c.large_edge IS NOT NULL OR p.is_video),0)
               FROM photos p LEFT JOIN contents c ON c.id=p.content_id""").fetchone()
        with_meta = conn.execute("SELECT COUNT(*) FROM meta").fetchone()[0]
        failed = dict(conn.execute("SELECT stage, COUNT(*) FROM errors GROUP BY stage").fetchall())
        seen = lambda table, *model: conn.execute(f"SELECT COUNT(*) FROM photos p JOIN {table} t ON t.content_id=p.content_id{' AND t.model=?' * len(model)}", model).fetchone()[0]
        raws, adjusted = conn.execute("""SELECT COUNT(DISTINCT f.content_id), COUNT(DISTINCT a.content_id) FROM photos p JOIN files f ON f.id=p.meta_file_id
                                         LEFT JOIN adjustments a ON a.content_id=f.content_id AND (a.changed=0 OR a.width IS NOT NULL AND a.large_edge IS NOT NULL) WHERE f.kind='raw'""").fetchone() if s.auto_adjust else (0, 0)
        step = lambda name, done, enabled=True: {"done": done, "total": total, "failed": failed.get(name, 0), "enabled": enabled}
        out = {"photos": total, "identify": step("identify", identified), "meta": step("meta", with_meta), "preview": step("preview", ready),
               "embed": step("embed", seen("embeddings", embed.MODELS[s.semantic_model].name), s.semantic_enabled and embed.installed()),
               "vision": step("vision", seen("vision"), s.vision_ready),
               "people": step("people", seen("face_scans"), s.people_enabled),
               "adjust": {"done": adjusted, "total": raws, "failed": failed.get("adjust", 0), "enabled": s.auto_adjust},
               "large": step("large", large),
               "small": {"failed": failed.get(small.STAGE, 0)}}  # 没能生成的小视频也进“问题”列表
        self._counts = (time.monotonic(), out)
        return out

    # ---------- 后台循环 ----------

    def _files_loop(self) -> None:
        while not self.closing.is_set():
            self._backup_if_due()
            if self._wait_if_disk_low(self.files):
                if not self._disk_low():
                    self._backup_retry_at = 0.0
                continue
            if self._guard(lambda: tuck.pending(self.store.conn), False):
                self._guard(lambda: tuck.refresh(self.store))
            minutes = self._guard(lambda: settings.load(self.store.conn).scan_interval_minutes, 30)
            due = self._due(minutes)
            left = (due - datetime.now().astimezone()).total_seconds() if due else 3600
            # 备份每天一次；最多隔一小时醒来看看，电脑睡眠跨天也不会漏
            if self._scan_due.is_set() or self._similar_due.is_set():
                triggered = True
            else:
                triggered = self.files.wake.wait(max(0.1, min(3600, left)))
            if self.closing.is_set():
                return
            self._backup_if_due()
            if self._wait_if_disk_low(self.files):
                if not self._disk_low():
                    self._backup_retry_at = 0.0
                continue
            need_scan = self._scan_due.is_set() or (due is not None and datetime.now().astimezone() >= due)
            if not need_scan:
                if self._similar_due.is_set():
                    self.files.wake.clear()
                    self._similar_due.clear()
                    self._guard(self._run_similar_refresh)
                    continue
                if not triggered:
                    continue
                self.files.wake.clear()
                continue
            self.files.wake.clear()
            self._scan_due.clear()
            self._similar_due.clear()
            self.files.stop.clear()
            if self.closing.is_set():
                return
            with self._lock:
                accept, self._accept = self._accept, set()

            def report_files(**kw):
                self._report("files", **kw)
                if self._disk_low():
                    self._scan_due.set()
                    self.files.stop.set()

            result = self._guard(lambda: index_once(self.store, accept, self.files.stop, report_files, include_videos=False))
            self._report("files", stage=None)
            self._last_at = datetime.now().astimezone()
            self._last = {"at": now(), "ok": result is not None, "stopped": bool(result and result["stopped"]),
                          **{k: sum(f[k] for f in result["folders"].values()) if result else 0 for k in ("added", "changed", "removed")}}
            self._counts = None
            self.insight.wake.set()
            # 扫描加照片做完就算一轮（running 变为 False）；剩下的视频在两轮之间每批 20 秒慢慢做，状态记在 video 字段里；
            # 中途有新的扫描请求立即跳出执行扫描，有连拍重算请求就地插进来做完再接着补剩下的视频
            video_since = datetime.now().astimezone().isoformat()
            while not self.closing.is_set() and not self.files.stop.is_set():
                if self._disk_low():
                    self._scan_due.set()
                    break
                minutes = self._guard(lambda: settings.load(self.store.conn).scan_interval_minutes, 30)
                due = self._due(minutes)
                if self._scan_due.is_set() or (due is not None and datetime.now().astimezone() >= due):
                    break
                if self._similar_due.is_set():
                    self._similar_due.clear()
                    if not self._scan_due.is_set():
                        self.files.wake.clear()
                    self._report("video", stage=None)
                    self._guard(self._run_similar_refresh)
                    continue
                if self.files.wake.is_set():
                    self.files.wake.clear()
                    continue
                did = self._guard(
                    lambda: index_video_batch(
                        self.store, self.files.stop,
                        lambda **kw: self._report("video", **kw),
                        yield_check=lambda: self._scan_due.is_set() or self._similar_due.is_set() or self.files.wake.is_set(),
                        since=video_since,
                    ),
                    0,
                )
                self._counts = None
                if did:
                    self.insight.wake.set()
                if self._scan_due.is_set():
                    break
                if self._similar_due.is_set():
                    continue
                if not did:
                    break
            self._report("video", stage=None)
            self.small.wake.set()  # 扫出了新视频，选中的文件夹里的自动排队

    # ---------- 小视频 ----------

    def small_status(self) -> dict:
        with self._lock:
            return dict(self._small)

    def stop_small(self, fingerprints=None) -> None:
        """正在做的那个被删或取消了就停下；fingerprints 为 None 表示不管做哪个都停。"""
        with self._lock:
            fp = self._small.get("fingerprint")
        if fingerprints is None or fp in fingerprints:
            self.small.stop.set()
        self.small.wake.set()

    def _others_busy(self) -> bool:
        # 扫描、预览、读视频信息和看图模型有活时让路
        with self._lock:
            return any(self._state[k]["stage"] is not None for k in ("files", "video", "insight"))

    def _small_control(self) -> str:
        if self.closing.is_set() or self.small.stop.is_set():
            return "stop"
        return "wait" if self._others_busy() else "go"

    def _small_report(self, **kw) -> None:
        with self._lock:
            if kw.get("state"):
                self._small = {**kw, "started_at": self._small.get("started_at") if self._small.get("fingerprint") == kw.get("fingerprint") else now()}

    def _small_loop(self) -> None:
        while not self.closing.is_set():
            if self._wait_if_disk_low(self.small):
                continue
            self.small.wake.clear()
            self.small.stop.clear()
            result = self._guard(lambda: small.work(self.store, self._small_control, self._small_report), "error")
            with self._lock:
                self._small = {"state": result if result != "done" else "idle"}
            if result != "done":
                self.small.wake.wait(SMALL_WAIT.get(result, 60))

    def _insight_loop(self) -> None:
        ctx = None
        while not self.closing.is_set():
            if self._wait_if_disk_low(self.insight):
                ctx = None
                continue
            if ctx is None:
                ctx = self._guard(lambda: Context(self.store, self.insight.stop, self._device))
            busy = ctx is not None and self._guard(lambda: self._insight_round(ctx), 0)
            self._report("insight", stage=None)
            if not busy:
                ctx = None  # 一轮做完，下一轮重新计失败次数，也把模型占的内存还回去
                self.insight.wake.wait(MODEL_RETRY)
                self.insight.wake.clear()

    def _insight_round(self, ctx) -> int:
        s = settings.load(self.store.conn)
        if s.analysis_paused:
            return 0
        if not s.semantic_enabled:
            ctx.looker = None
        n = local = told = 0
        for name, step, size in (("preview_migrate", lambda c, lim: preview.migrate(c, lim, budget=preview.MIGRATE_ROUND), MIGRATE_BATCH), ("adjust", self._adjust, ADJUST_BATCH), ("large", preview.run_large, LARGE_BATCH), ("people", people.run, PEOPLE_BATCH), ("embed", embed.run, EMBED_BATCH), ("vision", vision.run, max(INSIGHT_BATCH, s.vision_concurrency * 8)), ("geo", geo.run, 1)):
            if ctx.stopped() or self._disk_low():
                return 0
            if name == "preview_migrate" and not preview.migration_pending(self.store):
                self._problems.pop(name, None)
                continue
            if (name == "adjust" and not s.auto_adjust) or (name == "people" and not s.people_enabled):
                continue
            if (name == "embed" and not s.semantic_enabled) or (name in ("vision", "geo") and not s.vision_ready):
                continue
            self._report("insight", stage=name)
            try:
                did = step(ctx, size)
                n += did
                if name == "preview_migrate" and ctx.need_files:
                    ctx.need_files = False
                    self._scan_due.set()
                    self.files.wake.set()
                if name in ("preview_migrate", "adjust", "large", "people", "embed"):
                    local += did
                if name in ("people", "vision", "geo"):
                    told += did
                self._problems.pop(name, None)
                if name == "adjust" and ctx.adjust_down:
                    self._problems[name] = ctx.adjust_down
                if name == "vision":
                    self._waiting = None
            except (models.ModelMissing, adjust.Unavailable) as exc:
                self._problems[name] = str(exc)
            except ModelUnavailable as exc:
                self._waiting = str(exc)[:300]
                return local  # 模型连不上不耽误本机能做的
        if told:  # 地点、搜索文字和旅行要通读全库；看画面和修图不影响它们，不必跟着重算
            geo.refresh(self.store)
            search.refresh_texts(self.store)
            trips.refresh(self.store)
        return n

    def _adjust(self, ctx, limit: int) -> int:
        """修图交给别的机器时，这边的处理器闲着，同时给原片补 4K 预览；这一批修完就停手。"""
        if not settings.load(self.store.conn).adjust_url:
            return adjust.run(ctx, limit)
        finished = threading.Event()

        def meanwhile() -> int:
            made = 0
            try:
                while not finished.is_set() and (did := preview.run_large(ctx, LARGE_BATCH, finished.is_set)):
                    made += did
            except models.ModelMissing:  # 硬盘不够：轮到补 4K 那一步时再说
                pass
            return made

        with ThreadPoolExecutor(1) as side:
            other = side.submit(meanwhile)
            try:
                done = adjust.run(ctx, limit)
            finally:
                finished.set()
        return done + other.result()

    def _relief_loop(self) -> None:
        while not self.closing.is_set():
            if self._wait_if_disk_low(self.relief):
                continue
            # 先清掉再读设置：读过之后才改的，会再把它们设上
            self.relief.wake.clear()
            self.relief.stop.clear()
            if self.closing.is_set():
                return
            problem = None
            if self._guard(lambda: settings.load(self.store.conn).map_relief) == "on":
                self._relief_problem, self._relief_busy = None, True
                err_msg = "下载地形时出错了，请到“设置 -> 关于”打开日志" if self.store.cfg.desktop else "下载地形时出错了，详情见日志"
                problem = self._guard(self._fetch_relief, err_msg)
            self._relief_problem, self._relief_busy = problem, False
            self.relief.wake.wait(RELIEF_EVERY)

    def _fetch_relief(self) -> str | None:
        """返回没成功的原因。"""
        stopped = lambda: self.closing.is_set() or self.relief.stop.is_set()
        try:
            relief.fetch(self.store.cfg, stopped)
        except models.ModelMissing as exc:
            return None if stopped() else str(exc)

    def _run_similar_refresh(self) -> None:
        with self.store.derive_lock:
            copies.refresh(self.store, refresh_tuck=False)
            tuck.refresh(self.store, refresh_similar=False)
            similar.refresh(self.store)

    @staticmethod
    def _guard(fn, default=None):
        """后台线程不能因为一次意外就停掉，记日志后继续。"""
        try:
            return fn()
        except Exception:
            log.exception("后台整理出错")
            return default
