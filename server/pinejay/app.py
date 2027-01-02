"""把接口、界面和 MCP 组装成一个应用，并在最外层统一把关：校验 Host 和 Origin、检查登录、加安全响应头。"""
import errno
import gzip
import ipaddress
import logging
import mimetypes
import re
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import api, auth, mcp_server, shares, uploads
from .errors import ApiError

log = logging.getLogger(__name__)

PLACEHOLDER = Path(__file__).with_name("placeholder")
mimetypes.add_type("image/webp", ".webp")  # 精简的系统里没有登记，不写会当成纯文本发出去
mimetypes.add_type("application/manifest+json", ".webmanifest")

# 不用登录就能访问的接口；界面本身的静态文件里没有照片数据，也不拦
PUBLIC = {("GET", "/api/v1/health"), ("GET", "/api/v1/session"), ("POST", "/api/v1/session")}
PROTECTED_PREFIXES = ("/api", "/mcp")
NO_COMPRESS = ("/api/v1/session", "/api/v1/password", "/api/v1/roles", "/api/v1/tokens", "/open")
MIN_GZIP = 500
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}
MAX_BODY = 4 * 2 ** 20
MAX_RENDER_BODY = 80 * 2 ** 20
_RENDER_UPLOAD_RE = re.compile(r"^/api/v1/edits/[^/]+/render$")
_SHARE_TOKEN_RE = re.compile(r"(/(?:api/v1/shared|s)/)[^/]+")


def _safe_log_path(path: str) -> str:
    return _SHARE_TOKEN_RE.sub(r"\1<redacted>", path)


def _is_render_upload(method: str, path: str) -> bool:
    return method == "PUT" and _RENDER_UPLOAD_RE.fullmatch(path) is not None


def _is_upload(method: str, path: str) -> bool:
    return method == "PUT" and path == "/api/v1/uploads"


class JsonGzip:
    """只压缩足够大的 JSON 列表与接口回复；不压缩图片（已压缩）和登录/令牌接口（防压缩侧信道）。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"].startswith(NO_COMPRESS):
            await self.app(scope, receive, send)
            return
        accepted = any(k.lower() == b"accept-encoding" and b"gzip" in v.lower() for k, v in scope.get("headers") or ())
        if not accepted:
            await self.app(scope, receive, send)
            return
        start, chunks, compress = None, [], False

        async def wrap(message):
            nonlocal start, compress
            if message["type"] == "http.response.start":
                headers = message.get("headers", [])
                ctype = next((v.lower() for k, v in headers if k.lower() == b"content-type"), b"")
                encoded = any(k.lower() == b"content-encoding" for k, _ in headers)
                if message["status"] == 200 and ctype.startswith(b"application/json") and not encoded:
                    start, compress = message, True
                    return
                await send(message)
                return
            if not compress:
                await send(message)
                return
            chunks.append(message.get("body", b""))
            if message.get("more_body"):
                return
            body = b"".join(chunks)
            headers = [(k, v) for k, v in start["headers"] if k.lower() != b"content-length"]
            if len(body) >= MIN_GZIP:
                body = gzip.compress(body, compresslevel=5)
                headers.append((b"content-encoding", b"gzip"))
                vary = [v for k, v in headers if k.lower() == b"vary"]
                if not any(b"accept-encoding" in v.lower() for v in vary):
                    headers = [(k, v) for k, v in headers if k.lower() != b"vary"]
                    joined = b", ".join([*vary, b"Accept-Encoding"]) if vary else b"Accept-Encoding"
                    headers.append((b"vary", joined))
            headers.append((b"content-length", str(len(body)).encode()))
            await send({**start, "headers": headers})
            await send({"type": "http.response.body", "body": body, "more_body": False})

        await self.app(scope, receive, wrap)

# 界面若要直接加载在线地图底图，在 img-src / connect-src 里加上底图域名。
# 默认只许连自己：底图请求会把正在看的地点告诉对方，要有意识地放开
CSP = ("default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; worker-src 'self' blob:; "
       "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
SECURITY_HEADERS = {
    b"content-security-policy": CSP.encode(), b"x-content-type-options": b"nosniff", b"x-frame-options": b"DENY",
    b"referrer-policy": b"no-referrer", b"cross-origin-resource-policy": b"same-origin", b"cross-origin-opener-policy": b"same-origin",
}


def split_host(value: str) -> str:
    """去掉端口，IPv6 去掉方括号。"""
    try:
        return (urlsplit(f"//{value}").hostname or "").lower()
    except ValueError:
        return ""


def _is_disk_full(exc: BaseException) -> bool:
    """识别直接或经 __cause__/__context__ 包装的硬盘写满异常。"""
    full_errnos = tuple(e for e in (errno.ENOSPC, getattr(errno, "EDQUOT", None)) if e is not None)
    stack: list[BaseException | None] = [exc]
    seen: set[int] = set()
    while stack:
        cur = stack.pop()
        if cur is None or id(cur) in seen:
            continue
        seen.add(id(cur))
        if isinstance(cur, sqlite3.OperationalError) and getattr(cur, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL:
            return True
        if isinstance(cur, OSError) and cur.errno in full_errnos:
            return True
        stack.append(cur.__cause__)
        stack.append(cur.__context__)
    return False


def error_response(exc: ApiError) -> JSONResponse:
    return JSONResponse({"error": {"code": exc.code, "message": exc.message, "details": exc.details}},
                        status_code=exc.status, headers={"Cache-Control": "no-store", **exc.headers})


class Gate:
    def __init__(self, app, checker: auth.Auth, hosts: set[str], strict_hosts: set[str] | None):
        """strict_hosts 非空时只认这几个“主机:端口”（只监听本机时用）；否则按 _known_host 判断。"""
        self.app, self.auth, self.hosts, self.strict = app, checker, {h.lower() for h in hosts}, strict_hosts

    def _known_host(self, value: str) -> bool:
        """防 DNS 重绑定：外面的网站可以把自己的域名解析到家里的地址，借访客的浏览器来访问，但 Host 仍是它的域名。

        直接用 IP、不带点的主机名、局域网专用后缀，都不可能是外面的域名；自己的域名要在 PINEJAY_ALLOWED_HOSTS 里写明。
        """
        if self.strict is not None:
            return value.lower() in self.strict
        host = split_host(value)
        try:
            ipaddress.ip_address(host)
            return True
        except ValueError:
            return bool(host) and ("." not in host or host.endswith((".local", ".lan", ".home.arpa", ".internal")) or host in self.hosts)

    def _check(self, request: Request) -> None:
        host = request.headers.getlist("host")
        if len(host) != 1 or not self._known_host(host[0]):
            raise ApiError("host_not_allowed", "这个访问地址不在允许范围内；使用自己的域名时，请把它加进 PINEJAY_ALLOWED_HOSTS", 421)
        path, method = request.scope["path"], request.method  # 与路由看的是同一个值
        origin, site = request.headers.get("origin"), request.headers.get("sec-fetch-site")
        if origin is not None and urlsplit(origin).netloc.lower() != host[0].lower():
            raise ApiError("cross_site_request", "拒绝来自其他网站的请求", 403)
        if not path.startswith(PROTECTED_PREFIXES):
            return
        if site not in (None, "same-origin", "none"):
            raise ApiError("cross_site_request", "拒绝来自其他网站的请求", 403)
        if method in UNSAFE:
            ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
            has_body = int(request.headers.get("content-length") or 0) or "transfer-encoding" in request.headers
            if _is_render_upload(method, path):
                if has_body and ctype not in ("image/jpeg", "application/json"):
                    raise ApiError("unsupported_media_type", "修好的图应以 image/jpeg 上传", 415)
                raw_len = request.headers.get("content-length")
                if raw_len and raw_len.isdigit() and int(raw_len) > MAX_RENDER_BODY:
                    raise ApiError("request_too_large", "修好的图不能超过 80 MB", 413)
            elif _is_upload(method, path):
                if has_body and ctype != "application/octet-stream":
                    raise ApiError("unsupported_media_type", "照片应以 application/octet-stream 上传", 415)
                if int(request.headers.get("content-length") or 0) > uploads.MAX_BYTES:
                    raise uploads.too_large()
            elif has_body and ctype != "application/json":
                # 网页表单能不经询问就跨站提交，但发不出这个类型
                raise ApiError("unsupported_media_type", "请求内容应为 application/json", 415)
        if (method, path) in PUBLIC:
            return
        if method in ("GET", "HEAD") and path.startswith("/api/v1/shared/"):
            return
        scheme, _, bearer = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() == "bearer":
            who = self.auth.check(bearer.strip())
        else:
            who = self.auth.check(request.cookies.get(auth.COOKIE))
            # Cookie 是浏览器自动带上的，要能证明请求出自本站页面；主动带令牌的程序不受此限
            if who and method in UNSAFE and origin is None and site is None:
                raise ApiError("cross_site_request", "请求缺少来源信息", 403)
        if who is None:
            raise ApiError("not_authenticated", "请先登录", 401)
        if path.startswith("/mcp") and who.get("role") != "owner":
            raise ApiError("forbidden", "没有权限进行这项操作", 403)
        request.state.session = who

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            if scope["type"] == "lifespan":
                await self.app(scope, receive, send)
            return  # 没有 WebSocket 接口，一律不接
        started = False
        size = 0
        uploading = _is_upload(scope["method"], scope["path"])
        max_body = uploads.MAX_BYTES if uploading else MAX_RENDER_BODY if _is_render_upload(scope["method"], scope["path"]) else MAX_BODY

        async def send_with_headers(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                present = {k.lower() for k, _ in message["headers"]}
                extra = [(k, v) for k, v in SECURITY_HEADERS.items() if k not in present]
                if scope["path"].startswith(PROTECTED_PREFIXES) and b"cache-control" not in present:
                    extra.append((b"cache-control", b"no-store"))
                if scope["path"].startswith(("/api/v1/shared/", "/s/")) and b"x-robots-tag" not in present:
                    extra.append((b"x-robots-tag", b"noindex, nofollow"))
                message = {**message, "headers": [*message["headers"], *extra]}
            await send(message)

        async def limited_receive():
            nonlocal size
            message = await receive()
            size += len(message.get("body", b""))
            if size > max_body and uploading:
                raise uploads.too_large()
            if size > max_body:
                raise ApiError("request_too_large", "修好的图不能超过 80 MB" if max_body == MAX_RENDER_BODY else "请求内容太大", 413)
            return message

        request = Request(scope, limited_receive)
        try:
            self._check(request)
            await self.app(scope, limited_receive, send_with_headers)
        except ApiError as exc:
            if started:
                raise
            await error_response(exc)(scope, receive, send_with_headers)


class Relief(StaticFiles):
    """地图的地形图块，见 Config.relief_dir。海上没有图块，回 404 就行。"""

    async def check_config(self):
        """原来的检查会在文件夹不存在时报错；这里没有图块很正常，放进来也不用重启。"""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "public, max-age=86400"
        return response


class WebApp(StaticFiles):
    """界面是单页应用：找不到的页面地址都交给 index.html；/s/ 统一交给 share.html 并在链接无效时返回 404。"""

    def __init__(self, *args, store=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.store = store

    def _share_valid(self, req_path: str) -> bool:
        if self.store is None:
            return True
        m = re.fullmatch(r"/s/([A-Za-z0-9_-]+)/?", req_path)
        if not m:
            return False
        try:
            shares.resolve(self.store.conn, m.group(1))
            return True
        except ApiError:
            return False

    async def get_response(self, path, scope):
        req_path = scope.get("path", "")
        is_share_route = req_path == "/s" or req_path.startswith("/s/")
        status_override = None
        try:
            response = await super().get_response(path, scope)
        except Exception as exc:
            if getattr(exc, "status_code", None) != 404:
                raise
            if is_share_route:
                try:
                    path = "share.html"
                    response = await super().get_response(path, scope)
                except Exception:
                    path = "index.html"
                    response = await super().get_response(path, scope)
                if not await run_in_threadpool(self._share_valid, req_path):
                    status_override = 404
            elif "." in path.rsplit("/", 1)[-1]:
                raise
            else:
                path = "index.html"
                response = await super().get_response(path, scope)
        if status_override is not None:
            response.status_code = status_override
        # 构建出来的 assets 文件名带内容摘要，可以一直缓存；其余每次都要核对
        fixed = path.replace("\\", "/").startswith("assets/")
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if fixed else "no-cache"
        return response


def build(store, indexer, token: str | None = None, allowed_hosts=(), strict_hosts: set[str] | None = None) -> Gate:
    checker = auth.Auth(store, token)
    mcp_app, mcp_lifespan = mcp_server.build(store, indexer)

    async def open_with_token(request: Request):
        """桌面外壳和“在浏览器里打开”用：换成 Cookie 后立即跳走，令牌不留在地址栏和历史里。"""
        given = request.query_params.get("token", "")
        if checker.mode != "token" or checker.check(given) is None:
            return Response("链接已失效，请重新打开 RawLab Photos", status_code=403, media_type="text/plain; charset=utf-8")
        response = RedirectResponse("/", status_code=303)
        api.set_cookie(response, given, secure=False)
        return response

    async def unexpected(request: Request, exc: Exception):
        if _is_disk_full(exc):
            log.warning("处理 %s %s 时硬盘已满", request.method, _safe_log_path(request.url.path))
            return error_response(ApiError("disk_full", "硬盘满了，这次没有存上。清出一些空间再试一次。", 507))
        log.exception("处理 %s %s 时出错", request.method, _safe_log_path(request.url.path), exc_info=exc)
        msg = "服务端出错了，请到“设置 -> 关于”打开日志" if store.cfg.desktop else "服务端出错了，详情见日志"
        return error_response(ApiError("internal_error", msg, 500))

    async def http_error(request: Request, exc):
        if exc.status_code == 404 and request.url.path.startswith("/api/v1/shared/"):
            return error_response(ApiError("not_found", shares.EXPIRED_MSG, 404))
        codes = {404: ("not_found", "没有这个地址"), 405: ("method_not_allowed", "这个地址不支持这种请求")}
        code, message = codes.get(exc.status_code, ("invalid_request", "请求不对"))
        return error_response(ApiError(code, message, exc.status_code))

    async def api_error(request: Request, exc: ApiError):
        return error_response(exc)

    @asynccontextmanager
    async def lifespan(app):
        async with mcp_lifespan():
            yield

    web = store.cfg.web_dir or PLACEHOLDER
    app = Starlette(routes=[
        Mount("/api/v1", routes=api.routes(store, indexer, checker)),
        Mount("/api", routes=[]),
        Route("/mcp", endpoint=mcp_app, methods=["GET", "POST", "DELETE"]),
        Route("/open", open_with_token, methods=["GET"]),
        Mount("/relief", app=Relief(directory=store.cfg.relief_dir, check_dir=False)),
        Mount("/", app=WebApp(directory=web, html=True, store=store)),
    ], middleware=[Middleware(JsonGzip)], exception_handlers={ApiError: api_error, HTTPException: http_error, Exception: unexpected}, lifespan=lifespan)
    return Gate(app, checker, set(allowed_hosts), strict_hosts)
