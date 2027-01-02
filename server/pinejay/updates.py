"""手动检查新版本：只在主人点击按钮时询问 GitHub Releases，不带任何可识别用户的信息。"""
import http.client
import json
import re
import urllib.error
import urllib.request

import pinejay

from .errors import ApiError

RELEASES_URL = "https://api.github.com/repos/dancancer/rawlab-photos/releases"
RELEASES_PAGE = "https://github.com/dancancer/rawlab-photos/releases"
TIMEOUT = 10
MAX_BYTES = 1 * 1024 * 1024
# 只发通用程序名，不附带版本号、操作系统、Python 版本或图库编号
USER_AGENT = "RawLab-Photos"

_TAG_RE = re.compile(r"^v([0-9]+)\.([0-9]+)\.([0-9]+)$")
_VER_RE = re.compile(r"^v?([0-9]+)\.([0-9]+)\.([0-9]+)$")


def _parse_version(value: str) -> tuple[int, int, int]:
    m = _VER_RE.fullmatch(value.strip())
    if not m:
        raise ValueError(f"invalid version: {value!r}")
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def _parse_tag(tag: object) -> tuple[tuple[int, int, int], str] | None:
    if not isinstance(tag, str):
        return None
    m = _TAG_RE.fullmatch(tag)
    if not m:
        return None
    ver = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    return ver, f"{ver[0]}.{ver[1]}.{ver[2]}"


def _unreachable() -> ApiError:
    return ApiError("update_check_failed", "连不上 GitHub，请过一会儿再试", 502)


def check(current: str | None = None) -> dict:
    """检查是否有更新的正式版。所有网络、超时、限流和格式异常都统一返回 502。"""
    cur = pinejay.__version__ if current is None else current
    cur_ver = _parse_version(cur)
    req = urllib.request.Request(
        RELEASES_URL,
        headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            raw = resp.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("response too large")
        items = json.loads(raw.decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, http.client.HTTPException, OSError, UnicodeDecodeError, ValueError) as exc:
        raise _unreachable() from exc

    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise _unreachable()

    best: tuple[tuple[int, int, int], str, str] | None = None
    for item in items:
        if item.get("draft") or item.get("prerelease"):
            continue
        parsed = _parse_tag(item.get("tag_name"))
        if parsed is None:
            continue
        ver, ver_str = parsed
        if best is None or ver > best[0]:
            best = (ver, ver_str, item["tag_name"])

    if best is None:
        return {"current": cur, "status": "no_releases", "latest": None, "url": None}
    best_ver, best_str, best_tag = best
    status = "update_available" if best_ver > cur_ver else "up_to_date"
    # 链接由本端按固定模板拼接，不信任响应里的 html_url
    return {
        "current": cur,
        "status": status,
        "latest": best_str,
        "url": f"{RELEASES_PAGE}/tag/{best_tag}",
    }
