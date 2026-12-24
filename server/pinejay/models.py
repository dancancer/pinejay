"""随用随下的模型文件：固定版本，下载后核对校验值，放在数据目录的 models 里；也可以自己把同名文件放进去。"""
import hashlib
import os
import threading
import urllib.error
import urllib.request
from http.client import HTTPException
from pathlib import Path
from typing import NamedTuple

# 第二个是国内能连上的镜像；内容都要核对校验值，从哪里下都一样
SOURCES = tuple(f"https://{host}/{{repo}}/resolve/{{revision}}/{{path}}" for host in ("huggingface.co", "hf-mirror.com"))
_lock = threading.Lock()


class ModelMissing(RuntimeError):
    """模型还没有、又下载不了：不算照片的错，过一会儿再试。"""


class ModelFile(NamedTuple):
    repo: str
    revision: str
    path: str      # 在来源仓库里的路径
    name: str      # 存到本地的文件名
    digest: str


def _good(path: Path, digest: str) -> bool:
    if not path.is_file():
        return False
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest() == digest


def present(cfg, files) -> bool:
    """只看文件在不在，不核对内容。"""
    return all((cfg.data_dir / "models" / f.name).is_file() for f in files)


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
                raise ModelMissing("模型还没有下载完，下次接着下")
            target.write(chunk)
        if left > 0:  # 传到一半断开时读取不会报错，留着已有的下次接着下
            raise OSError("连接中断")


def fetch(cfg, files, stopped=lambda: False) -> list[Path]:
    """返回各文件的位置，没有就下载。"""
    out, own = [], os.environ.get("PINEJAY_MODEL_URL")
    with _lock:
        for f in files:
            path = cfg.data_dir / "models" / f.name
            if not _good(path, f.digest):
                path.parent.mkdir(parents=True, exist_ok=True)
                part, problem = path.with_name(path.name + ".part"), None
                for source in (own,) if own else SOURCES:
                    try:
                        _download(source.format(repo=f.repo, revision=f.revision, path=f.path, name=f.name), part, stopped)
                    except (OSError, HTTPException) as exc:
                        problem = f"模型下载不了：{exc}"
                        continue
                    if _good(part, f.digest):
                        part.replace(path)
                        break
                    part.unlink(missing_ok=True)
                    problem = "模型下载不完整，稍后再试"
                else:
                    raise ModelMissing(problem)
            out.append(path)
    return out
