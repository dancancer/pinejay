"""修图服务：装在性能更好的机器上，替松鸦跑 RawLab。`pinejay adjust-service` 启动。

松鸦发来的只有照片在照片文件夹里的位置和内容指纹，这里从自己挂载的照片目录读原片，核对指纹后再修，
参数和图随回复发回去，这边不留。没有数据库，也不需要松鸦的数据目录；照片目录只读挂载即可。
"""
import base64
import json
import logging
import secrets
import subprocess
import threading
from pathlib import Path

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from . import adjust
from .content import fingerprint
from .errors import ApiError
from .scan import RAW_EXT

log = logging.getLogger(__name__)

MAX_BODY = 2 ** 20
MIN_KEY = 16


def find(roots: list[Path], rel_path, wanted) -> Path:
    """在几个照片目录里找指纹对得上的那个文件。文件夹在两台机器上挂在哪里可以不一样。"""
    rel = Path(rel_path) if isinstance(rel_path, str) else Path("/")
    if rel.is_absolute() or rel.suffix[1:].lower() not in RAW_EXT:
        raise ApiError("invalid_request", "path 应为照片文件夹里一个 RAW 文件的相对路径")
    seen = readable = False
    for root in roots:
        try:
            readable = readable or any(root.iterdir())
            path = (root / rel).resolve(strict=True)
            if not path.is_relative_to(root):
                continue
            seen = True
            if fingerprint(path) == wanted:
                return path
        except OSError:
            continue
    if not readable:  # 网络盘掉线时整个目录是空的，不能算成照片丢了
        raise ApiError("photos_unavailable", "修图服务读不到照片目录", 503)
    if seen:
        raise ApiError("photo_changed", "修图服务读到的文件和图库里的不是同一份", 409)
    raise ApiError("photo_not_found", "修图服务的照片目录里没有这个文件", 404)


def _fail(exc: ApiError) -> Response:
    return JSONResponse({"error": {"code": exc.code, "message": exc.message}}, status_code=exc.status)


def build(rawlab: str | None, roots: list[Path], key: str, parallel: int) -> Starlette:
    if len(key) < MIN_KEY:
        raise RuntimeError(f"修图服务的密钥至少要 {MIN_KEY} 个字符，用环境变量 PINEJAY_ADJUST_KEY 设置")
    if not {"auto_adjust", "export"} <= adjust._commands(rawlab):
        raise RuntimeError("找不到能自动修图的 RawLab 命令行程序，用环境变量 PINEJAY_RAWLAB 指定")
    roots = [Path(r).resolve() for r in roots]
    slots = threading.BoundedSemaphore(parallel)

    def recipe_of(data: dict) -> dict:
        if not isinstance(data.get("recipe"), dict):
            raise ApiError("invalid_request", "recipe 应为修图参数")
        return data["recipe"]

    def pictures(data: dict, work) -> Response:
        edges, iso = data.get("edges"), data.get("iso")
        if not (isinstance(edges, list) and len(edges) == 3 and all(type(e) is int and 64 <= e <= 4096 for e in edges)):
            raise ApiError("invalid_request", "edges 应为三个边长")
        if not (iso is None or type(iso) is int and 0 <= iso <= 10 ** 8):
            raise ApiError("invalid_request", "iso 应为感光度")
        path = find(roots, data.get("path"), data.get("fingerprint"))
        with slots:
            done = work(str(path), tuple(edges), iso)
        return JSONResponse({**done, "blobs": [{"kind": k, "mime": m, "data": base64.b64encode(b).decode()} for k, m, b, _ in done["blobs"]]})

    def make(data: dict) -> Response:
        return pictures(data, lambda path, edges, iso: adjust.adjust(rawlab, path, edges, data.get("dusk") is True, iso))

    def render(data: dict) -> Response:
        recipe = recipe_of(data)
        return pictures(data, lambda path, edges, iso: adjust.render(rawlab, path, edges, recipe, iso))

    def export(data: dict) -> Response:
        recipe = recipe_of(data)
        path = find(roots, data.get("path"), data.get("fingerprint"))
        with slots:
            return Response(adjust.export(rawlab, str(path), recipe), media_type="image/jpeg")

    def guarded(work):
        async def handle(request: Request) -> Response:
            given = request.headers.get("authorization", "").removeprefix("Bearer ")
            if not secrets.compare_digest(given.encode(), key.encode()):
                return _fail(ApiError("unauthorized", "密钥不对", 401))
            try:
                if request.method == "GET":
                    return JSONResponse(work())
                body = b""
                async for part in request.stream():
                    body += part
                    if len(body) > MAX_BODY:
                        raise ApiError("invalid_request", "请求太大", 413)
                try:
                    data = json.loads(body)
                except ValueError:
                    data = None
                if not isinstance(data, dict):
                    raise ApiError("invalid_request", "请求内容应为 JSON 对象")
                return await run_in_threadpool(work, data)
            except ApiError as exc:
                return _fail(exc)
            except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
                log.warning("没修成：%s", exc)
                return _fail(ApiError("adjust_failed", str(exc)[:500], 422))
        return handle

    return Starlette(routes=[
        Route("/v1/status", guarded(lambda: {"parallel": parallel, "pictures": adjust.PICTURES}), methods=["GET"]),
        Route("/v1/adjust", guarded(make), methods=["POST"]),
        Route("/v1/render", guarded(render), methods=["POST"]),
        Route("/v1/export", guarded(export), methods=["POST"]),
    ])
