"""随用随下的文件：固定版本，下载后核对校验值。模型放在数据目录的 models 里，也可以自己把同名文件放进去；地形见 relief.py。"""
import errno
import hashlib
import os
import shutil
import threading
import urllib.error
import urllib.request
from http.client import HTTPException
from pathlib import Path
from typing import NamedTuple

# 第二个是国内能连上的镜像；内容都要核对校验值，从哪里下都一样
SOURCES = tuple(f"https://{host}/{{repo}}/resolve/{{revision}}/{{path}}" for host in ("huggingface.co", "hf-mirror.com"))
SPARE = 250_000_000     # 存模型时至少给硬盘留这么多，数据库和小图还要写
_locks: dict[Path, threading.Lock] = {}


class ModelMissing(RuntimeError):
    """模型或地形还没有、又下载不了：不算照片的错，过一会儿再试。"""


class ModelFile(NamedTuple):
    repo: str
    revision: str
    path: str      # 在来源仓库里的路径
    name: str      # 存到本地的文件名
    digest: str


def lock(path: Path) -> threading.Lock:
    """每个文件各用一把锁：下载一个要很久，不能让用别的文件的人跟着等。"""
    return _locks.setdefault(path, threading.Lock())


def _good(path: Path, digest: str) -> bool:
    if not path.is_file():
        return False
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest() == digest


def present(cfg, files) -> bool:
    """只看文件在不在，不核对内容。"""
    return all((cfg.data_dir / "models" / f.name).is_file() for f in files)


def room(folder: Path, need: int, what: str = "模型") -> None:
    """放不下就不开始：硬盘写满以后，星标和设置也存不进去。"""
    free = shutil.disk_usage(folder).free
    if free < need + SPARE:
        raise ModelMissing(f"硬盘空间不够：存放{what}要有 {(need + SPARE) / 1e9:.1f} GB 空余，现在只有 {free / 1e9:.1f} GB")


def _download(url: str, part: Path, stopped) -> None:
    """接着上次没下完的部分继续；对方不支持续传就从头来。"""
    have = part.stat().st_size if part.is_file() else 0
    request = urllib.request.Request(url, headers={"Range": f"bytes={have}-"} if have else {})
    try:
        response = urllib.request.urlopen(request, timeout=60)
    except urllib.error.HTTPError as exc:
        if exc.code == 416:  # 已经下完整了，只是还没核对
            return
        raise
    with response as r, open(part, "ab" if r.status == 206 else "wb") as target:
        left = int(r.headers.get("Content-Length") or 0)
        while chunk := r.read(1 << 18):
            left -= len(chunk)
            if stopped():
                raise ModelMissing("还没有下载完，下次接着下")
            target.write(chunk)
        if left > 0:  # 传到一半断开时读取不会报错，留着已有的下次接着下
            raise OSError("连接中断")


def download(path: Path, urls, digest: str, stopped=lambda: False, what: str = "模型") -> None:
    """文件不在或内容不对就下载，几个地址依次试。what 是报错时对它的叫法。"""
    with lock(path):
        if _good(path, digest):
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        part, problem = path.with_name(path.name + ".part"), f"{what}下载不了"
        for url in urls:
            try:
                _download(url, part, stopped)
            except (OSError, HTTPException) as exc:
                if getattr(exc, "errno", None) in (errno.ENOSPC, errno.EDQUOT):
                    part.unlink(missing_ok=True)  # 不留着续传：占着空间，数据库也写不进去
                    raise ModelMissing(f"硬盘满了，{what}存不下") from None
                problem = f"{what}下载不了：{exc}"
                continue
            if _good(part, digest):
                part.replace(path)
                return
            part.unlink(missing_ok=True)
            problem = f"{what}下载不完整，稍后再试"
        raise ModelMissing(problem)


def fetch(cfg, files, stopped=lambda: False) -> list[Path]:
    """返回各文件的位置，没有就下载。"""
    out, own = [], os.environ.get("PINEJAY_MODEL_URL")
    for f in files:
        out.append(cfg.data_dir / "models" / f.name)
        download(out[-1], (source.format(repo=f.repo, revision=f.revision, path=f.path, name=f.name) for source in ((own,) if own else SOURCES)), f.digest, stopped)
    return out
