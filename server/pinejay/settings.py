"""用户能在界面里改的设置，存在 user.db。"""
import ipaddress
import json
from dataclasses import asdict, dataclass, field, fields
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import uploads
from .errors import ApiError

KEY = "settings"


@dataclass
class Settings:
    # 每隔多少分钟自动看一次有没有新照片，0 表示只手动
    scan_interval_minutes: int = 30
    # 家里的时区，如 Asia/Shanghai；空表示用这台机器的时区
    home_timezone: str = ""
    # local：相机的钟点就是当地时间；home：相机一直是家里的时间，外出时按手机照片换算
    camera_clock: str = "local"
    # 暂停看图（向量、描述、地点判断），不影响扫描和预览
    analysis_paused: bool = False
    # 有 RAW 的照片入库后，用 RawLab 调到合理的基础状态；原片不动，每张都能换回去
    auto_adjust: bool = False
    # 修图交给另一台机器上的服务，见 adjust_service.py；空表示用这台机器上的 RawLab
    adjust_url: str = ""
    adjust_key: str = ""
    # 找出照片里的脸并按人归组；全部在本机完成，开启后首次使用会下载约 39 MB 的模型
    people_enabled: bool = False
    # 连拍收成一叠、压缩过的小图归到原图下面
    group_similar: bool = True
    # 把截图和证件单据默认从照片墙收起来（文件夹、相册和搜索里照常出现）
    tuck_screenshots: bool = True
    # 用一句话找图、找相似；全部在本机完成，开启后首次使用会下载约 191 MB 的模型
    semantic_enabled: bool = False
    # standard：上面那个；accurate：找得更全更准，约 1.6 GB，能用 NVIDIA 显卡，见 embed.MODELS
    semantic_model: str = "standard"
    # 地图上的手绘地形。auto：没动过开关，有图块就画，没有也不下载；on：没有就下载，见 relief.py；off：不画
    map_relief: str = "auto"
    # 视觉模型：任何兼容 OpenAI 接口的服务
    vision_enabled: bool = False
    vision_base_url: str = ""
    vision_model: str = ""
    vision_api_key: str = ""
    vision_concurrency: int = 2
    vision_timeout: float = 300.0
    vision_extra_body: dict = field(default_factory=dict)
    # 模型不在本机或局域网时，要用户明确同意把照片发给它；记下同意的是哪个主机，换了主机要重新同意
    vision_upload_host: str = ""
    # 没有 GPS 的照片，让视觉模型按一天的画面推测地点
    guess_places: bool = False
    # 待修清单对应的普通相册编号；为空表示尚未指定或对应相册已被删除
    todo_album_id: int | None = None
    # 收件箱：从手机传来的照片存进哪个照片文件夹，见 uploads.py；为空表示没开，或那个文件夹已被移除
    inbox_folder_id: int | None = None
    # 提前生成 720p 小视频的文件夹：[{folder_id, dir}]，dir 为空表示整个照片文件夹；默认一个都不选，见 small.py
    small_video_dirs: list = field(default_factory=list)
    # 小视频最多占多少 GB，满了就停下
    small_video_limit_gb: int = 50
    small_video_paused: bool = False

    @property
    def vision_host(self) -> str:
        return (urlsplit(self.vision_base_url).hostname or "").lower()

    @property
    def vision_remote(self) -> bool:
        """照片会不会离开家里的网络。拿不准的一律按会。"""
        host = self.vision_host
        try:
            ip = ipaddress.ip_address(host)
            return not (ip.is_private or ip.is_loopback)
        except ValueError:
            # 不带点的名字（localhost、容器名、电脑名）只在家里的网络里有效
            return bool(host) and not ("." not in host or host.endswith((".local", ".lan", ".home.arpa", ".localhost")))

    @property
    def vision_ready(self) -> bool:
        return (self.vision_enabled and bool(self.vision_base_url and self.vision_model)
                and (not self.vision_remote or self.vision_upload_host == self.vision_host))


FIELDS = {f.name: f for f in fields(Settings)}


def load(conn) -> Settings:
    row = conn.execute("SELECT value FROM u.kv WHERE key=?", (KEY,)).fetchone()
    stored = json.loads(row[0]) if row else {}
    s = Settings(**{k: v for k, v in stored.items() if k in FIELDS})
    if s.todo_album_id is not None and not conn.execute(
            "SELECT 1 FROM u.albums WHERE id=? AND filters IS NULL", (s.todo_album_id,)).fetchone():
        s.todo_album_id = None
    if s.inbox_folder_id is not None and not conn.execute(
            "SELECT 1 FROM u.folders WHERE id=? AND removed_at IS NULL", (s.inbox_folder_id,)).fetchone():
        s.inbox_folder_id = None
    return s


def _bad(key: str, why: str) -> ApiError:
    return ApiError("invalid_setting", f"{key}：{why}", details={"setting": key})


def _validate(key: str, value):
    if key in ("todo_album_id", "inbox_folder_id"):
        if value is None:
            return None
        if type(value) is not int or not 0 < value < 2 ** 63:
            raise _bad(key, "应为相册编号或 null" if key == "todo_album_id" else "应为照片文件夹编号或 null")
        return value
    if key == "small_video_dirs":
        ok = isinstance(value, list) and len(value) <= 1000 and all(
            isinstance(v, dict) and set(v) == {"folder_id", "dir"} and type(v["folder_id"]) is int and isinstance(v["dir"], str) for v in value)
        if not ok:
            raise _bad(key, "应为 [{folder_id, dir}] 列表")
        return value
    kind = type(getattr(Settings(), key))
    if kind is float and isinstance(value, int) and not isinstance(value, bool):
        value = float(value)
    if type(value) is not kind:
        raise _bad(key, f"类型应为 {kind.__name__}")
    if kind is str:
        value = value.strip()
    limits = {"vision_concurrency": (1, 32), "vision_timeout": (5, 3600), "small_video_limit_gb": (1, 100000)}
    if key in limits and not limits[key][0] <= value <= limits[key][1]:
        raise _bad(key, f"应在 {limits[key][0]}~{limits[key][1]} 之间")
    if key == "scan_interval_minutes" and value and not 5 <= value <= 10080:
        raise _bad(key, "应为 0（关闭）或 5~10080")
    if key == "camera_clock" and value not in ("local", "home"):
        raise _bad(key, "应为 local 或 home")
    if key == "semantic_model" and value not in ("standard", "accurate"):
        raise _bad(key, "应为 standard 或 accurate")
    if key == "map_relief" and value not in ("auto", "on", "off"):
        raise _bad(key, "应为 auto、on 或 off")
    if key == "home_timezone" and value:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError, OSError):
            raise _bad(key, "不认识这个时区") from None
    if key in ("vision_base_url", "adjust_url"):
        urls = [u.rstrip("/") for u in (value.split() if key == "adjust_url" else [value]) if u]  # 修图服务可以填几台，用空格隔开
        if any(urlsplit(u).scheme not in ("http", "https") or not urlsplit(u).hostname for u in urls):
            raise _bad(key, "应以 http:// 或 https:// 开头")
        value = " ".join(dict.fromkeys(urls))
    return value


def with_adjust(s: Settings, changes: dict) -> Settings:
    """填上修图服务的地址和密钥。换了或加了地址又没给密钥时清空：原来的密钥是给别的机器的。"""
    hosts = lambda: {urlsplit(u).netloc for u in s.adjust_url.split()}
    old = hosts()
    for key in ("adjust_url", "adjust_key"):
        if key in changes:
            setattr(s, key, _validate(key, changes[key]))
    if hosts() != old and (not hosts() or hosts() - old) and "adjust_key" not in changes:
        s.adjust_key = ""
    return s


def update(store, changes: dict) -> Settings:
    """changes 里除了设置项，还可以带 vision_upload_consent=true，表示同意把照片发给当前填写的外部模型。"""
    changes = dict(changes)
    consent = changes.pop("vision_upload_consent", None)
    if unknown := set(changes) - (set(FIELDS) - {"vision_upload_host"}):
        raise ApiError("invalid_setting", f"没有这个设置项：{sorted(unknown)[0]}", details={"setting": sorted(unknown)[0]})
    if (inbox := _validate("inbox_folder_id", changes.get("inbox_folder_id"))) is not None:
        uploads.check_inbox(store.conn, inbox)  # 要碰磁盘，不能放在事务里
    with store.tx() as c:
        s = load(c)
        old_host = s.vision_host
        with_adjust(s, changes)
        for key, value in changes.items():
            setattr(s, key, _validate(key, value))
        if s.vision_host != old_host and "vision_api_key" not in changes:
            s.vision_api_key = ""  # 原来的 Key 是给另一个服务的，不能带到新地址去
        if consent is not None:
            s.vision_upload_host = s.vision_host if consent is True else ""
        if s.vision_enabled and not (s.vision_base_url and s.vision_model):
            raise _bad("vision_enabled", "要先填写模型服务地址和模型名")
        if s.vision_enabled and s.vision_remote and s.vision_upload_host != s.vision_host:
            raise ApiError("upload_consent_required", "这个模型不在你的本地网络里，启用后照片会发送给它，需要先确认", 409,
                           {"host": s.vision_host})
        if "todo_album_id" in changes and s.todo_album_id is not None:
            alb = c.execute("SELECT filters FROM u.albums WHERE id=?", (s.todo_album_id,)).fetchone()
            if alb is None:
                raise ApiError("not_found", "没有这个相册", 404, {"album_id": s.todo_album_id})
            if alb["filters"]:
                raise ApiError("conflict", "待修清单只能指定普通相册，不能选自动相册", 409, {"album_id": s.todo_album_id})
        c.execute("INSERT OR REPLACE INTO u.kv(key, value) VALUES(?,?)", (KEY, json.dumps(asdict(s), ensure_ascii=False)))
    return s


def public(s: Settings) -> dict:
    """给界面看的设置：不回传 API Key 原文。"""
    out = asdict(s)
    out["vision_api_key_set"] = bool(out.pop("vision_api_key"))
    out["adjust_key_set"] = bool(out.pop("adjust_key"))
    out.pop("vision_upload_host")
    out["vision_remote"] = s.vision_remote
    out["vision_upload_consent"] = bool(s.vision_host) and s.vision_upload_host == s.vision_host
    return out
