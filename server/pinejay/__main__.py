"""命令行入口。"""
import argparse
import gc
import getpass
import json
import logging
import logging.handlers
import os
import secrets
import signal
import socket
import sys
import threading
import time
from pathlib import Path

from . import __version__, auth, config, folders, uploads, userdata
from .errors import ApiError
from .store import IncompatibleDatabase, Store

log = logging.getLogger("pinejay")

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
LOG_MAX_BYTES = 1 * 2 ** 20
LOG_BACKUP_COUNT = 2  # 连同正在写的 server.log 共保留 3 个文件


class _DesktopLogHandler(logging.handlers.RotatingFileHandler):
    """桌面版日志文件：写不进去（如硬盘已满）时静默跳过，且不让登录令牌落盘。"""

    def __init__(self, path: Path):
        super().__init__(path, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUP_COUNT, encoding="utf-8")
        self.secret: str | None = None

    def format(self, record) -> str:
        text = super().format(record)
        return text.replace(self.secret, "<redacted>") if self.secret and self.secret in text else text

    def handleError(self, record) -> None:
        if isinstance(sys.exc_info()[1], OSError):
            return
        super().handleError(record)


def _setup_desktop_log(cfg) -> _DesktopLogHandler | None:
    """桌面版把日志额外写进数据目录的 logs/server.log；建目录或打开失败时不拦启动。"""
    try:
        cfg.log_dir.mkdir(parents=True, exist_ok=True)
        handler = _DesktopLogHandler(cfg.log_dir / "server.log")
    except OSError:
        return None
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    logging.getLogger().addHandler(handler)
    return handler

DEFAULT_PORT = 8686
ADJUST_PORT = 8690
# 浏览器出于安全拒绝打开的端口（1024 以上的部分）。有的 Windows 会从这一段里随机分配
BLOCKED_PORTS = {1719, 1720, 1723, 2049, 3659, 4045, 4190, 5060, 5061, 6000, 6566, 6665, 6666, 6667, 6668, 6669, 6679, 6697, 10080}


def _lock(cfg):
    """同一个数据目录只能有一个 RawLab Photos 在写。文件由系统在进程结束时自动解锁，崩溃后不会留下死锁。"""
    cfg.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    f = open(cfg.data_dir / "pinejay.lock", "w")
    try:
        if sys.platform == "win32":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise SystemExit(f"已经有一个 RawLab Photos 在使用这个数据目录：{cfg.data_dir}") from None
    return f


def _own_stdin() -> int:
    """把标准输入（连着桌面外壳的管道）收为自用，子进程改接空设备。

    Windows 上一个线程正在等管道来数据时，别的进程启动时查看同一条管道会一直卡住，照片就永远处理不完。
    """
    own, null = os.dup(0), os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.close(null)
    return own


def _password_from_env() -> str | None:
    if path := os.environ.get("PINEJAY_PASSWORD_FILE"):
        return Path(path).read_text(encoding="utf-8").strip()
    return os.environ.get("PINEJAY_PASSWORD") or None


def access_mode(store, host: str, desktop: bool) -> str:
    """决定登录方式；不安全的组合直接拒绝启动。"""
    has_password = auth.stored_password(store.conn) is not None
    if desktop and not auth.is_loopback(host):
        raise SystemExit("桌面模式只能监听本机地址")
    if not auth.is_loopback(host) and not has_password:
        raise SystemExit("要让其他设备访问，必须先设置密码：运行 pinejay set-password，或设置环境变量 PINEJAY_PASSWORD")
    return "token" if desktop or not has_password else "password"


def _listen(host: str, port: int, *, retry: bool = False) -> socket.socket:
    """port 为 0 时由系统随机给一个；重启沿用旧端口时短等一下，防止系统尚未释放。"""
    def bind(number):
        sock = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM)
        if sys.platform != "win32":  # Windows 上这个选项会允许别的程序抢占同一端口
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, number))
        return sock

    deadline = time.monotonic() + (3.0 if retry else 0.0)
    while True:
        try:
            sock = bind(port)
            while not port and sock.getsockname()[1] in BLOCKED_PORTS:
                refused, sock = sock, bind(0)  # 旧的还占着，系统才会给别的
                refused.close()
            return sock
        except OSError as exc:
            if retry and time.monotonic() < deadline:
                time.sleep(0.05)
                continue
            raise SystemExit(f"无法监听 {host}:{port}：{exc.strerror}") from None


def _post_restore_sync(store) -> None:
    """恢复后开门前只做快的 relink、tidy 和恢复已确认的人物归属；耗时的 derive 留给后台首轮整理。出错只记日志，照常启动。"""
    from . import people

    for label, fn in (("重新对应星标和相册", userdata.relink), ("整理人物记录", people.tidy), ("恢复人物归属", people.restore_confirmed)):
        try:
            fn(store)
        except Exception:
            log.exception("恢复备份后%s失败，稍后由后台整理重试", label)


def serve(cfg, args) -> int:
    import uvicorn

    from . import app as web
    from .indexer import Indexer

    lock = _lock(cfg)
    log_handler = _setup_desktop_log(cfg) if args.desktop else None
    shell = _own_stdin() if args.desktop else None
    stopping = threading.Event()
    active_server: list = [None]

    def stop_server(*_):
        stopping.set()
        if srv := active_server[0]:
            srv.should_exit = True

    # uvicorn 停下后会把收到的信号再发一遍；这里记下停止意图，防止收到 Ctrl+C / docker stop 后又循环重启
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, stop_server)
    if shell is not None:
        # 外壳退出（包括崩溃）时标准输入会关闭，服务端跟着结束循环，不留在后台
        def watch():
            while os.read(shell, 4096):
                pass
            stop_server()
        threading.Thread(target=watch, daemon=True).start()

    host = args.host
    port = args.port
    shown = f"[{host}]" if ":" in host else host
    token: str | None = None
    announced = False
    last_restore: dict | None = None

    try:
        while not stopping.is_set():
            pending = userdata.apply_pending_restore(cfg)
            if pending is not None:
                last_restore = pending

            store = Store(cfg)
            if pending and pending["ok"]:
                _post_restore_sync(store)

            if not args.desktop and (given := _password_from_env()):
                current = auth.stored_password(store.conn)
                # 只在变了时重设：重设会让所有设备退出登录
                if current is None or not auth.verify_password(given, current):
                    auth.set_password(store, given)
            mode = access_mode(store, host, args.desktop)
            for path in filter(None, os.environ.get("PINEJAY_FOLDERS", "").split(os.pathsep)):
                # 首次启动时自动添加；用户在界面里移除过的不再加回来
                if str(Path(path).resolve()) not in {f["path"] for f in folders.rows(store.conn, include_removed=True)}:
                    folders.add(store, path)
            uploads.sweep(store.conn)

            if mode == "token" and token is None:
                token = secrets.token_urlsafe(32)
            elif mode != "token":
                token = None
            if log_handler is not None:
                log_handler.secret = token

            sock = _listen(host, port, retry=announced)
            port = sock.getsockname()[1]
            strict = {f"{h}:{port}" for h in (shown, "127.0.0.1", "localhost")} if token else None
            allowed = [h.strip() for h in os.environ.get("PINEJAY_ALLOWED_HOSTS", "").split(",") if h.strip()]
            indexer = Indexer(store)
            server = None

            def request_restart():
                if server is not None:
                    server.should_exit = True

            application = web.build(
                store, indexer, token, allowed, strict,
                last_restore=last_restore, request_restart=request_restart,
            )

            # 访问日志会把 /open?token=... 记下来，关掉
            server = uvicorn.Server(uvicorn.Config(application, log_config=None, access_log=False, server_header=False,
                                                   timeout_graceful_shutdown=3, proxy_headers=False))

            async def startup(sockets=None, original=server.startup):
                nonlocal announced
                await original(sockets=sockets)
                if not server.started:
                    return
                indexer.start()
                if announced:
                    return
                announced = True
                url = f"http://{shown}:{port}"
                if args.desktop:
                    # 桌面外壳从标准输出读这一行；令牌不放在命令行参数里，免得同机其他用户从进程列表看到
                    print(json.dumps({"event": "ready", "url": url, "token": token, "logs": str(cfg.log_dir)}), flush=True)
                elif token:
                    print(f"RawLab Photos 已启动，在这台电脑的浏览器里打开：{url}/open?token={token}", flush=True)
                else:
                    print(f"RawLab Photos 已启动：{url}", flush=True)

            server.startup = startup
            active_server[0] = server
            if stopping.is_set():
                sock.close()
                indexer.close()
                store.close()
                break
            server.run(sockets=[sock])
            active_server[0] = None
            # 有待恢复任务时多等后台一会儿（例如正在等看图模型回话），避免强退触发桌面版“意外停止”；平时正常退出保持 5 秒
            pending_next = not stopping.is_set() and userdata.has_pending_restore(cfg)
            clean = indexer.close(timeout=45 if pending_next else 5)
            store.close()
            gc.collect()
            if not clean:
                # 还有请求卡在等模型回复，数据都已逐条提交，直接退出；若有待办文件则留到下次打开继续恢复
                lock.close()
                logging.shutdown()
                sys.stdout.flush()
                os._exit(0)
            if stopping.is_set() or not pending_next:
                break
    finally:
        lock.close()
    return 0


def serve_adjust(cfg, args) -> int:
    import uvicorn

    from . import adjust_service

    application = adjust_service.build(cfg.rawlab, args.photos, os.environ.get("PINEJAY_ADJUST_KEY", ""), args.parallel)
    sock = _listen(args.host, args.port)
    print(f"修图服务已启动：{args.host}:{sock.getsockname()[1]}，最多同时修 {args.parallel} 张", flush=True)
    uvicorn.Server(uvicorn.Config(application, log_config=None, access_log=False, server_header=False,
                                  timeout_graceful_shutdown=3, proxy_headers=False)).run(sockets=[sock])
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="pinejay", description="RawLab Photos 照片管理服务端")
    ap.add_argument("--version", action="version", version=__version__)
    ap.add_argument("--data-dir", help="数据目录，默认按系统习惯存放，也可用环境变量 PINEJAY_DATA_DIR")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="启动服务")
    s.add_argument("--host", default=os.environ.get("PINEJAY_HOST", "127.0.0.1"), help="监听地址；非本机地址必须先设密码")
    s.add_argument("--port", type=int, help=f"端口，默认 {DEFAULT_PORT}；桌面模式默认随机")
    s.add_argument("--web-dir", help="界面文件所在目录，默认用仓库里的 web/dist")
    s.add_argument("--desktop", action="store_true", help="由桌面外壳启动：只监听本机，用随机令牌登录")
    j = sub.add_parser("adjust-service", help="启动修图服务，替别的机器上的 Pinejay 跑 RawLab；密钥用环境变量 PINEJAY_ADJUST_KEY 设置")
    j.add_argument("--photos", type=Path, action="append", required=True, help="照片目录，和 Pinejay 里添加的照片文件夹对应；有几个就写几次")
    j.add_argument("--host", default=os.environ.get("PINEJAY_HOST", "127.0.0.1"), help="监听地址")
    j.add_argument("--port", type=int, default=ADJUST_PORT, help=f"端口，默认 {ADJUST_PORT}")
    j.add_argument("--parallel", type=int, choices=range(1, 33), default=2, metavar="1~32", help="最多同时修几张，默认 2")
    sub.add_parser("set-password", help="设置登录密码（从终端或标准输入读取）")
    a = sub.add_parser("add-folder", help="添加照片文件夹")
    a.add_argument("path")
    sub.add_parser("scan", help="在前台完整整理一轮（服务没在运行时用）")
    sub.add_parser("backup", help="立即备份用户数据")
    r = sub.add_parser("restore", help="用备份恢复用户数据（先停止服务）")
    r.add_argument("file", type=Path)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format=LOG_FORMAT)
    # exifread 对每个没有拍摄信息的文件都会告警
    logging.getLogger("exifread").setLevel(logging.ERROR)
    cfg = config.load(args.data_dir, getattr(args, "web_dir", None), desktop=bool(getattr(args, "desktop", False)))
    try:
        if args.cmd == "serve":
            if args.port is None:
                args.port = 0 if args.desktop else int(os.environ.get("PINEJAY_PORT", DEFAULT_PORT))
            return serve(cfg, args)
        if args.cmd == "adjust-service":
            return serve_adjust(cfg, args)
        if args.cmd == "restore":
            lock = _lock(cfg)
            userdata.restore(cfg, args.file)
            lock.close()
            print("已恢复。下次启动时会重新对应照片。")
            return 0
        store = Store(cfg)
        if args.cmd == "set-password":
            if sys.stdin.isatty():
                password = getpass.getpass("新密码：")
                if password != getpass.getpass("再输一次："):
                    raise SystemExit("两次输入不一致")
            else:
                password = sys.stdin.readline().rstrip("\r\n")
            auth.set_password(store, password)
            print("密码已设置，已登录的设备需要重新登录。")
        elif args.cmd == "add-folder":
            print("已添加，编号", folders.add(store, args.path))
        elif args.cmd == "backup":
            print(userdata.backup(cfg))
        elif args.cmd == "scan":
            from .indexer import index_once
            lock, stop = _lock(cfg), threading.Event()
            for sig in (signal.SIGINT, signal.SIGTERM):
                signal.signal(sig, lambda *_: stop.set())
            print(json.dumps(index_once(store, stop=stop), ensure_ascii=False))
            lock.close()
    except (ApiError, IncompatibleDatabase, RuntimeError, OSError) as exc:
        raise SystemExit(str(exc)) from None
    return 0


if __name__ == "__main__":
    sys.exit(main())
