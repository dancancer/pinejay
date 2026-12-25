"""自动修图：把 RAW 交给 RawLab 的命令行程序，得到一份调整参数和调好的预览图。

原片只读。结果单独存放，原来的预览不覆盖，所以随时能换回原片；参数（recipe）留着，以后交给 RawLab 接着修。
"""
import io
import json
import logging
import os
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path

from PIL import Image

from . import preview
from .store import ONLINE, clear_error, now, record_error, retryable

log = logging.getLogger(__name__)

TIMEOUT = 180
PARALLEL = 2      # 引擎自己会用满多核，再多开反而拖慢这台电脑


@lru_cache(maxsize=4)
def engine(rawlab: str | None) -> str | None:
    """返回引擎标识；没装，或装的版本还不会自动调整时返回 None。"""
    if not rawlab:
        return None
    try:
        out = subprocess.run([rawlab, "--capabilities", "--json"], capture_output=True, timeout=20).stdout
        return "rawlab-auto-1" if "auto_adjust" in json.loads(out)["result"]["commands"] else None
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        log.warning("RawLab 命令行程序用不了：%s", exc)
        return None


def adjust(rawlab: str, path: str, edge: int) -> dict:
    """返回 {recipe, notes, changed, image}。引擎认不出或不支持这个文件时抛 RuntimeError。"""
    with tempfile.TemporaryDirectory(prefix="pinejay-") as tmp:
        out = Path(tmp) / "adjusted.png"
        p = subprocess.run([rawlab, "--auto-adjust", path, "--preview", str(out), "--long-edge", str(edge), "--json"],
                           capture_output=True, timeout=TIMEOUT)
        try:
            reply = json.loads(p.stdout)
        except ValueError:
            raise RuntimeError(p.stderr.decode(errors="replace")[-500:] or f"RawLab 退出码 {p.returncode}") from None
        if not reply.get("ok"):
            raise RuntimeError(str((reply.get("error") or {}).get("message") or "RawLab 没有处理成功"))
        result = reply["result"]
        with Image.open(out) as im:
            return {"recipe": result["recipe"], "notes": result["notes"], "changed": bool(result["changed"]), "image": im.convert("RGB")}


def _encode(cfg, im: Image.Image):
    size, color, _, blobs = preview.encode_tiers(im, cfg.small_edge, cfg.thumb_edge, cfg.preview_edge, adjusted=True)
    return size, color, blobs


# 参数文件优先选 RAW，所以 meta_file 就是要修的那一个；预览做好的才轮到，界面上先有图可看
PENDING = f"""SELECT p.id, d.path AS root, f.rel_path, c.id AS content_id, c.fingerprint
              FROM photos p JOIN files f ON f.id=p.meta_file_id JOIN contents c ON c.id=f.content_id
              JOIN contents shown ON shown.id=p.content_id {ONLINE}
              WHERE f.kind='raw' AND shown.preview_edge IS NOT NULL AND {retryable('adjust')}
                AND NOT EXISTS (SELECT 1 FROM adjustments a WHERE a.content_id=c.id AND a.engine=:engine AND (a.changed=0 OR a.width IS NOT NULL))
              GROUP BY c.id ORDER BY p.taken_at DESC, p.id DESC LIMIT :limit"""


def run(ctx, limit: int) -> int:
    cfg = ctx.cfg
    name = engine(cfg.rawlab)
    if name is None:
        return 0
    todo = ctx.store.conn.execute(PENDING, {"engine": name, "since": ctx.since, "limit": limit}).fetchall()

    def work(r):
        if ctx.stopped():
            return None
        try:
            out = adjust(cfg.rawlab, os.path.join(r["root"], r["rel_path"]), cfg.preview_edge)
            if out["changed"]:
                out["size"], out["color"], out["blobs"] = _encode(cfg, out.pop("image"))
            else:
                out.pop("image", None)
                out["size"], out["color"], out["blobs"] = (None, None), None, []
            return out
        except Exception as exc:
            return {"error": f"{type(exc).__name__}: {exc}"}

    done = 0
    with ThreadPoolExecutor(PARALLEL) as pool:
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
                c.execute("INSERT OR REPLACE INTO adjustments VALUES(?,?,?,?,?,?,?,?,?)",
                          (r["content_id"], name, now(), int(out["changed"]), *out["size"],
                           json.dumps(out["recipe"], ensure_ascii=False), json.dumps(out["notes"], ensure_ascii=False), out["color"]))
                clear_error(c, r["id"], "adjust")
    return done
