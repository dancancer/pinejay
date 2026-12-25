"""地图上的手绘地形：在设置里打开后下载一包画好的图块，解开放进数据目录的 relief。图块由 painted-atlas 画。"""
import errno
import os
import re
import shutil
import tarfile
from contextlib import suppress
from pathlib import Path

from . import models

URL = "https://github.com/dancancer/painted-atlas/releases/download/relief-v1/relief-0-5.tar"
# 后两个是别人办的镜像站，国内连不上 GitHub 时用；内容都要核对校验值，从哪里下都一样
SOURCES = (URL, f"https://gh-proxy.com/{URL}", f"https://ghproxy.net/{URL}")
DIGEST = "2242c894e4247c09e4ec7996928341d022393a179d4a32515f438eb6995f815f"
SIZE = 56_940_544  # 界面和文档里写的大小要跟着改
TILE = re.compile(r"(light|dark)/\d{1,2}/\d{1,7}/\d{1,7}\.webp")


def top(cfg, s) -> int:
    """地图上该画到第几级，0 是不画。"""
    return 0 if s.map_relief == "off" else cfg.relief_top()


def _pack(cfg) -> Path:
    return cfg.data_dir / "relief.tar"


def _tidy(cfg) -> None:
    """地形已经有了，图块包就没用了。删不掉也能用，下次再删。"""
    pack = _pack(cfg)
    for path in (pack, pack.with_name(pack.name + ".part")):
        with suppress(OSError):
            path.unlink(missing_ok=True)


def progress(cfg) -> dict:
    """下载到哪了，单位是字节。"""
    pack = _pack(cfg)
    for path in (pack, pack.with_name(pack.name + ".part")):
        with suppress(OSError):
            return {"done": path.stat().st_size, "total": SIZE}
    return {"done": 0, "total": SIZE}


def fetch(cfg, stopped=lambda: False) -> None:
    """没有地形时下载一份。已经有的不动，可能是用户自己画的，比下载的更细。"""
    if cfg.relief_top():
        _tidy(cfg)
        return
    try:
        cfg.relief_dir.rmdir()  # 空文件夹可以直接换掉
    except FileNotFoundError:
        pass
    except OSError:
        raise models.ModelMissing("先移走或删掉数据目录里的 relief 文件夹，再下载地形：里面的地形不完整，浅色和深色要都有") from None
    pack, own = _pack(cfg), os.environ.get("PINEJAY_RELIEF_URL")
    models.room(cfg.data_dir, 2 * SIZE - progress(cfg)["done"], "地形")  # 解开时图块包还在，要两份的地方
    models.download(pack, (own,) if own else SOURCES, DIGEST, stopped, "地形")
    _unpack(pack, cfg.relief_dir, stopped)
    _tidy(cfg)


def _unpack(pack: Path, folder: Path, stopped) -> None:
    """先解到旁边，全部好了再换名：有没有地形只看文件夹，解到一半的不能算。"""
    new = folder.with_name("relief.new")
    try:
        shutil.rmtree(new, ignore_errors=True)  # 上次没解完的
        with tarfile.open(pack) as tar:
            for member in tar:
                if stopped():
                    raise models.ModelMissing("地形还没有解开，下次接着来")
                if member.isfile() and TILE.fullmatch(member.name):  # 别的文件和路径一律不要
                    path = new / member.name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with open(path, "wb") as f:
                        f.write(tar.extractfile(member).read())
                        f.flush()
                        os.fsync(f.fileno())  # 换名后就当是好的，断电也不能留下残缺的
        new.rename(folder)
    except (OSError, tarfile.TarError) as exc:
        shutil.rmtree(new, ignore_errors=True)
        if getattr(exc, "errno", None) in (errno.ENOSPC, errno.EDQUOT):
            pack.unlink(missing_ok=True)  # 把地方让出来，不然星标和设置也存不进去
            raise models.ModelMissing("硬盘满了，地形存不下") from None
        raise models.ModelMissing(f"地形解不开：{exc}") from None
