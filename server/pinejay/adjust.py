"""自动修图：把 RAW 交给 RawLab 的命令行程序，得到一份调整参数和调好的预览图。

原片只读。结果单独存放，原来的预览不覆盖，所以随时能换回原片；参数（recipe）留着，以后交给 RawLab 接着修。
设置里填了修图服务的地址时，RawLab 在另一台机器上跑，见 adjust_service.py；这边只发照片的位置，收参数和图。
"""
import base64
import io
import json
import logging
import os
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import numpy as np
from PIL import Image

from . import preview, settings
from .store import ONLINE, clear_error, now, record_error, retryable

log = logging.getLogger(__name__)

ENGINE = "rawlab-auto-1"  # RawLab 的自动调整改了规则就加一，已有的结果会重做
# 天空开阔的蓝调黄昏，RawLab 的规则会把天提得太淡，在它的结果上再压深一点。力度是盲选定的，只适用于 RawLab 第 5 版的滑杆
DUSK = "+dusk"    # 接在引擎名后面，表示这张按蓝调黄昏看过了
DUSK_VERSION = 5
# 同一份 RAW 挂在几张照片上时，有一张标了就算，不然几张各说各的会来回重做
# 写成 IN 让数据库先一次找齐，逐张去查的话几万张要跑几分钟
DUSK_LABEL = """c.id IN (SELECT raw.content_id FROM vision v JOIN photos q ON q.content_id=v.content_id JOIN files raw ON raw.id=q.meta_file_id
                         WHERE v.time_of_day='蓝调时刻' AND v.traits LIKE '%天空渐变%')"""
PICTURES = 2       # 出图的做法。修图服务和这边对不上时不收它的图
FULL_EDGE = 65535  # 命令行要求给出长边；比照片大就是原尺寸，不会放大
GRAINY_ISO = 2500  # 感光度算上提亮到这么高，噪点已经很多，出图不再锐化
TIMEOUT = 180
SERVICE_TIMEOUT = 600  # 服务那边可能在排队
PARALLEL = 2      # 引擎自己会用满多核，再多开反而拖慢这台电脑
_DOWNLOAD = threading.Lock()  # 同样的原因，下载用的全尺寸图一次只做一张
# 抄进下载图的拍摄信息。和 RawLab 导出的默认做法一样，不带定位和机身序列号
EXIF = ("Make", "Model", "LensModel", "DateTimeOriginal", "CreateDate", "OffsetTimeOriginal", "ExposureTime", "FNumber", "ISO",
        "ExposureCompensation", "FocalLength", "FocalLengthIn35mmFormat")


@lru_cache(maxsize=4)
def _commands(rawlab: str | None) -> frozenset[str]:
    """这个 RawLab 会做哪些事；没装或用不了时为空。"""
    if not rawlab:
        return frozenset()
    try:
        out = subprocess.run([rawlab, "--capabilities", "--json"], capture_output=True, timeout=20).stdout
        return frozenset(json.loads(out)["result"]["commands"])
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        log.warning("RawLab 命令行程序用不了：%s", exc)
        return frozenset()


class Unavailable(RuntimeError):
    """修图服务连不上、密钥不对或它读不到照片目录：不算照片的错，过一会儿再试。"""

    def __init__(self, message: str, reason: str):
        super().__init__(message)
        self.reason = reason
        self.host = None  # 填了几台时，是哪一台


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # 密钥只发给用户填写的地址


def _ask(s, url: str, path: str, body: dict | None = None, timeout: float = SERVICE_TIMEOUT) -> bytes:
    request = urllib.request.Request(f"{url}{path}", data=None if body is None else json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {s.adjust_key}"})
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as exc:
        try:
            said = json.loads(exc.read(4000))["error"]
            code, message = str(said["code"]), str(said["message"])
        except (ValueError, KeyError, TypeError):  # 填成了别的网站
            raise Unavailable(f"回答的不是修图服务的格式（HTTP {exc.code}）", "not_found") from exc
        if exc.code == 401 or exc.code >= 500:
            raise Unavailable(message, "refused" if exc.code == 401 else code) from exc
        raise RuntimeError(message) from exc
    except (urllib.error.URLError, OSError) as exc:
        cause = getattr(exc, "reason", exc)
        raise Unavailable(f"连不上修图服务：{cause}", "timeout" if isinstance(cause, TimeoutError) else "no_answer") from exc


def _status(s, url: str, timeout: float) -> int:
    """这台能同时修几张。"""
    try:
        said = json.loads(_ask(s, url, "/v1/status", timeout=timeout))
        if said.get("pictures") != PICTURES:
            raise Unavailable("修图服务和这边的版本不一样，要更新到同一版", "outdated")
        return max(1, min(32, int(said["parallel"])))
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise Unavailable("回答的不是修图服务的格式", "not_found") from exc


class _Services:
    """设置里填的几台修图服务。谁空就派给谁；断了的这一批不再派，手上那张转给别的。"""

    def __init__(self, s):
        self.s, self.lock, self.down = s, threading.Lock(), []
        urls = s.adjust_url.split()
        self.several = len(urls) > 1

        def ask(url):
            try:
                return _status(s, url, 5 if self.several else 15)  # 有一台关机时，别让其余的每批都干等
            except Unavailable as exc:
                self._lost(url, exc)
        with ThreadPoolExecutor(len(urls)) as pool:
            self.alive = {url: n for url, n in zip(urls, pool.map(ask, urls)) if n}
        self.busy = dict.fromkeys(self.alive, 0)

    def _lost(self, url: str, exc: Unavailable) -> None:
        if self.several:
            exc.host = urlsplit(url).netloc
            exc.args = (f"{exc.host} {exc}",)
        with self.lock:
            self.down.append(exc)

    def parallel(self) -> int:
        """一台都用不了时抛 Unavailable。"""
        if not self.alive:
            raise self.down[0]
        return sum(self.alive.values())

    def send(self, work):
        """work(地址) 做一张。"""
        while True:
            with self.lock:
                if not self.alive:
                    raise self.down[-1]
                url = min(self.alive, key=lambda u: (self.busy[u] + 1) / self.alive[u])
                self.busy[url] += 1
            try:
                return work(url)
            except Unavailable as exc:
                with self.lock:
                    first = self.alive.pop(url, None)
                if first:
                    self._lost(url, exc)
            finally:
                with self.lock:
                    self.busy[url] -= 1


def service_status(s) -> dict:
    """问一下填写的修图服务能不能用，返回 {parallel}；有一台不能用就抛 Unavailable。"""
    services = _Services(s)
    if services.down:
        raise services.down[0]
    return {"parallel": services.parallel()}


def engine(cfg, s) -> str | None:
    """返回引擎标识；没装，或装的版本还不会自动调整时返回 None。"""
    return ENGINE if s.adjust_url or "auto_adjust" in _commands(cfg.rawlab) else None


def can_export(cfg, s) -> bool:
    """能不能按存着的参数做出全尺寸图。"""
    return bool(s.adjust_url) or "export" in _commands(cfg.rawlab)


def _call(rawlab: str, *args: str) -> dict:
    p = subprocess.run([rawlab, *args, "--json"], capture_output=True, timeout=TIMEOUT)
    try:
        reply = json.loads(p.stdout)
    except ValueError:
        raise RuntimeError(p.stderr.decode(errors="replace")[-500:] or f"RawLab 退出码 {p.returncode}") from None
    if not reply.get("ok"):
        raise RuntimeError(str((reply.get("error") or {}).get("message") or "RawLab 没有处理成功"))
    return reply["result"]


def _job(recipe: dict, path: str, output: dict) -> str:
    # AI 降噪要显卡，命令行也不认参数里的这一项；去掉后用参数里的普通降噪
    return json.dumps({**{k: v for k, v in recipe.items() if k != "ai_denoise_mode"}, "input": {**(recipe.get("input") or {}), "path": path}, "output": output})


def _light(picture: Path) -> tuple[np.ndarray, np.ndarray]:
    """每一处的亮度（0～100）和冷暖（负数偏蓝），按人眼的感受算（CIELAB 的 L 和 b）。"""
    with Image.open(picture) as im:
        a = np.asarray(im.convert("RGB").resize((160, 160)), float) / 255
    a = np.where(a <= .04045, a / 12.92, ((a + .055) / 1.055) ** 2.4)
    y, z = (np.where(v > .008856, np.cbrt(v), 7.787 * v + 16 / 116) for v in (a @ [.2126, .7152, .0722], a @ [.0177, .1095, .8729]))
    return 116 * y - 16, 200 * (y - z)


def _open_blue_sky(picture: Path) -> bool:
    """标签说是蓝调黄昏还不够：天已经很暗、或只露出一小块时，再压就成了黑夜。"""
    light, warmth = _light(picture)
    return bool(((warmth < -6) & (light > 25)).mean() >= .2 and light[:len(light) // 3].mean() >= 30)


def _deepened(recipe: dict, black: float, shadows: float) -> dict:
    edits = recipe["edits"]
    exposure, tone, color = edits.get("exposure") or {}, dict(edits.get("tone") or {}), edits.get("color") or {}
    tone.pop("white_point", None)
    tone |= {"contrast": max(tone.get("contrast", 1), 1.17), "highlights": max(tone.get("highlights", 0), .35), "shadows": max(tone.get("shadows", 0), shadows), "black_point": black}
    return {**recipe, "edits": {**edits, "exposure": {**exposure, "ev": round(min(exposure.get("ev", 0), .3) - .15, 2)}, "tone": tone,
                                "color": {**color, "vibrance": max(color.get("vibrance", 0), .2)}}}


def _deepen(rawlab: str, path: str, recipe: dict, out: Path, edge: int) -> dict:
    """压深天空并重新出图，返回新参数。地面会变成一片死黑时，就少压黑场、多提阴影。"""
    crushed = lambda: float((_light(out)[0] < 3).mean())
    before, job = crushed(), out.with_name("recipe.json")
    for black, shadows in ((-.18, .15), (-.06, .25), (0, .35), (0, .5)):
        deeper = _deepened(recipe, black, shadows)
        job.write_text(_job(deeper, path, {"path": str(out), "format": "png"}), encoding="utf-8")
        _call(rawlab, "--recipe", str(job), "--preview", str(out), "--long-edge", str(edge))
        if crushed() - before <= .03:
            break
    return deeper


def _full(rawlab: str, path: str, recipe: dict, out: Path, quality: int) -> None:
    job = out.with_name("recipe.json")
    job.write_text(_job(recipe, path, {"path": str(out), "format": "jpeg", "jpeg_quality": quality, "size": {"mode": "native"}}), encoding="utf-8")
    _call(rawlab, "--recipe", str(job))


def _pictures(full: Path, recipe: dict, edges: tuple[int, int, int], iso: int | None) -> dict:
    """RawLab 缩小时只取平均，看着发肉；所以让它出整张，缩图和原片用同一套做法。"""
    lift = ((recipe.get("edits") or {}).get("exposure") or {}).get("ev") or 0
    with Image.open(full) as im:
        small, large_edge, blobs = preview.large_tier(im, edges[2], "adjusted-large", sharpen=(iso or 0) * 2 ** max(0, lift) < GRAINY_ISO)
    size, color, _, rest = preview.encode_tiers(small, *edges, adjusted=True)
    preview.release_memory()
    return {"size": size, "color": color, "large_edge": large_edge, "blobs": blobs + rest}


def adjust(rawlab: str, path: str, edges: tuple[int, int, int], dusk: bool = False, iso: int | None = None) -> dict:
    """返回 {recipe, notes, changed, size, color, large_edge, blobs}；edges 是前三档预览的边长，从小到大；dusk 表示标签说这张是蓝调黄昏。引擎认不出或不支持这个文件时抛 RuntimeError。"""
    with tempfile.TemporaryDirectory(prefix="pinejay-") as tmp:
        out = Path(tmp) / "adjusted.png"
        # 蓝调黄昏要反复试，先用小图判断，定了再出整张
        result = _call(rawlab, "--auto-adjust", path, "--preview", str(out), "--long-edge", str(edges[2] if dusk else FULL_EDGE))
        done = {"recipe": result["recipe"], "notes": result["notes"], "changed": bool(result["changed"]), "size": (None, None), "color": None, "large_edge": 0, "blobs": []}
        if dusk and (done["recipe"].get("processing") or {}).get("version") == DUSK_VERSION and _open_blue_sky(out):
            done["recipe"], done["changed"] = _deepen(rawlab, path, done["recipe"], out, edges[2]), True
            done["notes"] = [*done["notes"], {"field": "tone", "reason_code": "blue_dusk", "reason": "蓝调黄昏，天空压深一点"}]
        if done["changed"]:
            if dusk:
                _full(rawlab, path, done["recipe"], out := out.with_suffix(".jpg"), 97)
            done |= _pictures(out, done["recipe"], edges, iso)
        return done


def render(rawlab: str, path: str, edges: tuple[int, int, int], recipe: dict, iso: int | None = None) -> dict:
    """参数不变，只重新出图，返回 {size, color, large_edge, blobs}。"""
    with tempfile.TemporaryDirectory(prefix="pinejay-") as tmp:
        out = Path(tmp) / "adjusted.jpg"
        _full(rawlab, path, recipe, out, 97)
        return _pictures(out, recipe, edges, iso)


def _remote(s, url: str, r, edges: tuple[int, int, int]) -> dict:
    ask = {"path": r["rel_path"], "fingerprint": r["fingerprint"], "edges": edges, "iso": r["iso"]}
    if r["recipe"]:
        said = json.loads(_ask(s, url, "/v1/render", {**ask, "recipe": json.loads(r["recipe"])}))
    else:
        said = json.loads(_ask(s, url, "/v1/adjust", {**ask, "dusk": bool(r["dusk"])}))
        if isinstance(said["recipe"].get("input"), dict):
            said["recipe"]["input"]["path"] = os.path.join(r["root"], r["rel_path"])  # 那边的路径在这台机器上没有意义
    return {**said, "blobs": [(b["kind"], b["mime"], base64.b64decode(b["data"]), None) for b in said["blobs"]]}


def export(rawlab: str, path: str, recipe: dict) -> bytes:
    """按参数做出全尺寸 JPEG。"""
    with tempfile.TemporaryDirectory(prefix="pinejay-") as tmp:
        out = Path(tmp) / "adjusted.jpg"
        _full(rawlab, path, recipe, out, 95)
        return out.read_bytes()


def download(cfg, s, path: str, rel_path: str, fingerprint: str, recipe: dict, stored: bytes) -> bytes:
    """下载用的 JPEG：有 RawLab 就按存着的参数现做全尺寸，没有就用存着的那张。做完就删，不占数据目录。"""
    with _DOWNLOAD, tempfile.TemporaryDirectory(prefix="pinejay-") as tmp:
        out = Path(tmp) / "adjusted.jpg"
        if s.adjust_url:
            out.write_bytes(_Services(s).send(lambda url: _ask(s, url, "/v1/export", {"path": rel_path, "fingerprint": fingerprint, "recipe": recipe})))
        elif can_export(cfg, s):
            out.write_bytes(export(cfg.rawlab, path, recipe))
        else:
            out.write_bytes(preview.to_jpeg(stored, 92))
        if cfg.exiftool:  # 抄不成也照样给图
            subprocess.run([cfg.exiftool, "-q", "-overwrite_original", "-charset", "filename=utf8", "-tagsfromfile", path, *(f"-{k}" for k in EXIF), "-ColorSpace=sRGB", str(out)],
                           capture_output=True, timeout=60)
        return out.read_bytes()


# 参数文件优先选 RAW，所以 meta_file 就是要修的那一个；预览做好的才轮到，界面上先有图可看。
# 别处调好放进来的结果（引擎名不是 rawlab-auto-…）参数不重算，免得被这里的自动调整盖掉。
# 描述常常比修图晚做完，后来才标成蓝调黄昏的，引擎名对不上，会自动重做一次。
# recipe 不为空的是参数照旧、只差图：图丢了，或是以前的做法出的
CURRENT = f"(a.engine NOT LIKE 'rawlab-auto-%' OR a.engine=:engine || CASE WHEN {DUSK_LABEL} THEN '{DUSK}' ELSE '' END)"
PENDING = f"""SELECT p.id, d.path AS root, f.rel_path, c.id AS content_id, c.fingerprint, {DUSK_LABEL} AS dusk, m.iso, CASE WHEN {CURRENT} THEN a.recipe END AS recipe
              FROM photos p JOIN files f ON f.id=p.meta_file_id JOIN contents c ON c.id=f.content_id
              JOIN contents shown ON shown.id=p.content_id LEFT JOIN meta m ON m.photo_id=p.id LEFT JOIN adjustments a ON a.content_id=c.id {ONLINE}
              WHERE f.kind='raw' AND shown.preview_edge IS NOT NULL AND {retryable('adjust')}
                AND (a.content_id IS NULL OR NOT {CURRENT} OR a.changed=1 AND (a.width IS NULL OR a.large_edge IS NULL))
              GROUP BY c.id ORDER BY p.taken_at DESC, p.id DESC LIMIT :limit"""


def run(ctx, limit: int) -> int:
    cfg, s = ctx.cfg, settings.load(ctx.store.conn)
    name, edges = engine(cfg, s), (cfg.small_edge, cfg.thumb_edge, cfg.preview_edge)
    ctx.adjust_down = None
    if name is None:
        return 0
    if s.adjust_url:
        limit *= 4  # 那边同时修好几张，每批收尾都要等最慢的一张，批太小有四分之一的时间在空等
    todo = ctx.store.conn.execute(PENDING, {"engine": name, "since": ctx.since, "limit": limit}).fetchall()
    if not todo:
        return 0
    services = _Services(s) if s.adjust_url else None
    parallel = services.parallel() if services else PARALLEL

    def work(r):
        if ctx.stopped() or services and not services.alive:
            return None
        try:
            if services:
                return services.send(lambda url: _remote(s, url, r, edges))
            path = os.path.join(r["root"], r["rel_path"])
            return render(cfg.rawlab, path, edges, json.loads(r["recipe"]), r["iso"]) if r["recipe"] else adjust(cfg.rawlab, path, edges, bool(r["dusk"]), r["iso"])
        except Unavailable:
            return None
        except Exception as exc:
            return {"error": f"{type(exc).__name__}: {exc}"}

    done = 0
    with ThreadPoolExecutor(parallel) as pool:
        for r, out in zip(todo, pool.map(work, todo)):
            if out is None:
                continue
            done += 1
            if "error" in out:
                with ctx.store.tx() as c:
                    record_error(c, r["id"], "adjust", out["error"])
                continue
            if out["blobs"]:
                ctx.store.put_previews([(r["fingerprint"], kind, mime, data, sha) for kind, mime, data, sha in out["blobs"]])
                preview.cleanup_legacy_for(ctx.store, r["fingerprint"], adjusted=True)
            with ctx.store.tx() as c:
                if r["recipe"]:
                    c.execute("UPDATE adjustments SET width=?, height=?, color=?, large_edge=? WHERE content_id=?", (*out["size"], out["color"], out["large_edge"], r["content_id"]))
                else:
                    c.execute("""INSERT OR REPLACE INTO adjustments(content_id, engine, created_at, changed, width, height, recipe, notes, color, large_edge)
                                 VALUES(?,?,?,?,?,?,?,?,?,?)""",
                              (r["content_id"], name + DUSK * r["dusk"], now(), int(out["changed"]), *out["size"],
                               json.dumps(out["recipe"], ensure_ascii=False), json.dumps(out["notes"], ensure_ascii=False), out["color"], out["large_edge"]))
                clear_error(c, r["id"], "adjust")
    if services and services.down:
        if not done:  # 做成过几张就先算有进展，下一批再连不上时会停下来等
            raise services.down[0]
        ctx.adjust_down = str(services.down[0])
    return done
