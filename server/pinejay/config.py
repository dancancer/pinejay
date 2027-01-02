"""启动时确定、运行中不变的配置。用户能在界面里改的设置见 settings.py。"""
import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path


def default_data_dir() -> Path:
    home = Path.home()
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "Pinejay"
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local") / "Pinejay"
    return Path(os.environ.get("XDG_DATA_HOME") or home / ".local" / "share") / "pinejay"


def _default_workers() -> int:
    # 留出余量，首次整理照片要跑很久，期间电脑还得能干别的
    return max(1, min(8, (os.cpu_count() or 2) // 2))


@dataclass(frozen=True)
class Config:
    data_dir: Path
    web_dir: Path | None = None
    exiftool: str | None = None
    ffmpeg: str | None = None
    ffprobe: str | None = None
    # RawLab 的命令行程序，自动修图用；没有时界面上不提供这个功能
    rawlab: str | None = None
    # 生成预览用的进程数；0 表示不开子进程，在当前线程里做（测试用）
    workers: int = field(default_factory=_default_workers)
    desktop: bool = False
    small_edge: int = 320
    thumb_edge: int = 480
    preview_edge: int = 1600
    backups_keep: int = 14

    @property
    def library_db(self) -> Path:
        return self.data_dir / "library.db"

    @property
    def user_db(self) -> Path:
        return self.data_dir / "user.db"

    @property
    def previews_db(self) -> Path:
        return self.data_dir / "previews.db"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def restore_pending(self) -> Path:
        """界面发起恢复时留下的待办文件；重启拿到锁后按它恢复，哪怕中途断电下次也会接着做。"""
        return self.data_dir / "restore.pending"

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def places_file(self) -> Path:
        """可选的行政区边界数据，用来把坐标换成地名，见 geo.py。"""
        return self.data_dir / "geo" / "places.geojson"

    @property
    def relief_dir(self) -> Path:
        """可选的手绘地形图块，light/ 和 dark/ 各一套，见 relief.py；没有时地图上只有平的底图。"""
        return self.data_dir / "relief"

    def relief_top(self) -> int:
        """地形画到了第几级，没有或者读不了都是 0。两种主题都有才算，免得换成深色时地形不见了。"""
        try:
            return min(max((int(p.name) for p in (self.relief_dir / theme).iterdir() if p.name.isdecimal()), default=0) for theme in ("light", "dark"))
        except OSError:
            return 0

    def image_path(self, fingerprint: str, size: str) -> Path:
        """预览按内容指纹存放：搬动、改名、重建 library.db 之后都能直接沿用，也不会张冠李戴。"""
        return self.data_dir / "previews" / fingerprint[:2] / f"{fingerprint}.{size}.jpg"

    def render_path(self, fingerprint: str, digest: str) -> Path:
        """RawLab 传上来的修图成片按原文件内容指纹与成片内容编号存放，属用户数据，不能跟着预览图清理。"""
        return self.data_dir / "renders" / fingerprint[:2] / f"{fingerprint}-{digest}.jpg"


def load(data_dir: str | None = None, web_dir: str | None = None, *, desktop: bool = False) -> Config:
    env = os.environ
    web = web_dir or env.get("PINEJAY_WEB_DIR")
    # 从源码运行时默认用仓库里构建好的界面
    web_path = Path(web) if web else Path(__file__).resolve().parents[2] / "web" / "dist"
    extra = {"workers": int(env["PINEJAY_WORKERS"])} if env.get("PINEJAY_WORKERS") else {}
    exiftool = shutil.which(env.get("PINEJAY_EXIFTOOL") or "exiftool")
    from . import video
    tools = video.find_tools(ffmpeg=env.get("PINEJAY_FFMPEG"), ffprobe=env.get("PINEJAY_FFPROBE"),
                             exiftool=exiftool, web_dir=web_path if (web_path / "index.html").is_file() else None)
    return Config(
        data_dir=Path(data_dir or env.get("PINEJAY_DATA_DIR") or default_data_dir()).expanduser().resolve(),
        web_dir=web_path if (web_path / "index.html").is_file() else None,
        exiftool=exiftool,
        ffmpeg=tools.ffmpeg,
        ffprobe=tools.ffprobe,
        rawlab=shutil.which(env.get("PINEJAY_RAWLAB") or "sony2fuji"),
        desktop=desktop,
        **extra)
