"""登录与令牌。

两种方式：
- token：没设密码时（桌面版），只能监听本机，每次启动生成一个随机令牌，由桌面外壳带着打开窗口。
- password：设了密码（NAS 版），登录后发会话。密码加盐后用 scrypt 保存，会话和长期令牌只存摘要。
"""
import hashlib
import hmac
import ipaddress
import json
import secrets
import threading
import time
from datetime import datetime, timedelta

from .access import PERMISSIONS
from .errors import ApiError
from .store import now

COOKIE = "pinejay_session"
SESSION_DAYS = 30
MIN_PASSWORD = 8

SCRYPT_LOG_N, SCRYPT_R, SCRYPT_P = 15, 8, 1
FREE_FAILURES = 5
MAX_LOCK = 15 * 60
RESET_AFTER = 60 * 60


def is_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _scrypt(password: str, salt: bytes, log_n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2 ** log_n, r=r, p=p, maxmem=256 * 2 ** 20, dklen=32)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"scrypt${SCRYPT_LOG_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${_scrypt(password, salt, SCRYPT_LOG_N, SCRYPT_R, SCRYPT_P).hex()}"


def verify_password(password: str, stored: str) -> bool:
    _, log_n, r, p, salt, digest = stored.split("$")
    return hmac.compare_digest(_scrypt(password, bytes.fromhex(salt), int(log_n), int(r), int(p)).hex(), digest)


def _digest(token: str) -> str:
    # 令牌本身是 256 位随机数，不怕穷举，普通摘要就够
    return hashlib.sha256(token.encode()).hexdigest()


def stored_password(conn) -> str | None:
    row = conn.execute("SELECT value FROM u.kv WHERE key='password'").fetchone()
    return row[0] if row else None


def _check_new_password(password) -> str:
    if not isinstance(password, str) or len(password) < MIN_PASSWORD:
        raise ApiError("weak_password", f"密码至少 {MIN_PASSWORD} 个字符", details={"min_length": MIN_PASSWORD})
    if len(password) > 1024:
        raise ApiError("invalid_request", "密码太长")
    return password


def _password_hash(conn, password, *, owner=False, role_id=None) -> str:
    password = _check_new_password(password)
    hashes = [r[0] for r in conn.execute("SELECT password FROM u.roles WHERE id IS NOT ?", (role_id,))]
    if not owner:
        hashes.append(stored_password(conn))
    if any([verify_password(password, h) for h in hashes]):
        raise ApiError("same_password", "请换一个密码，这个密码已经有人用了")
    return hash_password(password)


def set_password(store, password: str) -> None:
    """设置新主人密码，同时让所有已登录的浏览器退出、长期令牌作废。"""
    with store.tx() as c:
        hashed = _password_hash(c, password, owner=True)
        c.execute("INSERT OR REPLACE INTO u.kv(key, value) VALUES('password', ?)", (hashed,))
        c.execute("DELETE FROM u.sessions")


def roles(conn) -> list[dict]:
    return [dict(r, can=json.loads(r["can"])) for r in conn.execute("SELECT id,name,can,created_at FROM u.roles ORDER BY id")]


def save_role(store, data, role_id=None) -> dict:
    with store.tx() as c:
        old = c.execute("SELECT * FROM u.roles WHERE id=?", (role_id,)).fetchone()
        if role_id is not None and not old:
            raise ApiError("not_found", "没有这个角色", 404)
        if not old and c.execute("SELECT COUNT(*) FROM u.roles").fetchone()[0] >= 10:
            raise ApiError("role_limit", "最多可以建 10 个角色")
        name = data.get("name", old["name"] if old else None)
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 40:
            raise ApiError("invalid_role_name", "请填 1 到 40 个字的角色名字")
        name = name.strip()
        if c.execute("SELECT 1 FROM u.roles WHERE name=? AND id IS NOT ?", (name, role_id)).fetchone():
            raise ApiError("role_name_taken", "请换个名字，已经有同名的角色了", 409)
        can = data.get("can", json.loads(old["can"]) if old else ["upload", "download"])
        if not isinstance(can, list) or any(k not in PERMISSIONS for k in can):
            raise ApiError("invalid_request", "请检查勾选的权限")
        rights = json.dumps([k for k in PERMISSIONS if k in can])
        if not old:
            hashed = _password_hash(c, data.get("password"))
            role_id = c.execute("INSERT INTO u.roles(name,password,can,created_at) VALUES(?,?,?,?)",
                                (name, hashed, rights, now())).lastrowid
        else:
            c.execute("UPDATE u.roles SET name=?,can=? WHERE id=?", (name, rights, role_id))
            if data.get("password", "") != "":
                hashed = _password_hash(c, data["password"], role_id=role_id)
                c.execute("UPDATE u.roles SET password=? WHERE id=?", (hashed, role_id))
                c.execute("DELETE FROM u.sessions WHERE role_id=?", (role_id,))
        return next(r for r in roles(c) if r["id"] == role_id)


class Auth:
    def __init__(self, store, token: str | None):
        """token 非空时为令牌方式，否则为密码方式。"""
        self.store, self.token = store, token
        self._lock = threading.Lock()
        self._failures: dict[str, tuple[int, float]] = {}  # 来源 -> (连续失败次数, 上次输错或解锁时间)

    @property
    def mode(self) -> str:
        return "token" if self.token else "password"

    def check(self, token: str | None) -> dict | None:
        """令牌有效时返回 {"id", "name", "role"}。"""
        if not token:
            return None
        if self.token and hmac.compare_digest(token.encode(), self.token.encode()):
            return {"id": None, "name": None, "role": "owner"}
        row = self.store.conn.execute(
            """SELECT s.id, s.name, s.role, s.role_id, s.seen_at, s.expires_at
               FROM u.sessions s LEFT JOIN u.roles r ON r.id=s.role_id
               WHERE s.digest=? AND (s.role='owner' AND s.role_id IS NULL OR s.role='family' AND r.id IS NOT NULL)""",
            (_digest(token),),
        ).fetchone()
        if row is None:
            return None
        t = datetime.now().astimezone()
        if row["expires_at"] and datetime.fromisoformat(row["expires_at"]) < t:
            return None
        # 常用的浏览器不必每月重新登录；一小时最多写一次库
        if t - datetime.fromisoformat(row["seen_at"]) > timedelta(hours=1):
            expires = (t + timedelta(days=SESSION_DAYS)).isoformat(timespec="seconds") if row["expires_at"] else None
            with self.store.tx() as c:
                c.execute("UPDATE u.sessions SET seen_at=?, expires_at=? WHERE id=?", (now(), expires, row["id"]))
        return {"id": row["id"], "name": row["name"], "role": row["role"], "role_id": row["role_id"], "digest": _digest(token)}

    @staticmethod
    def _source(client: str) -> str:
        try:
            ip = ipaddress.ip_address(client)
        except ValueError:
            return client
        # 一台机器能随意换用同一 /64 里的 IPv6 地址，按整段算
        return str(ipaddress.ip_network(f"{ip}/64", strict=False)) if ip.version == 6 else str(ip)

    def verify(self, password, client: str, *, owner_only: bool = False) -> tuple[int | None, str]:
        """返回角色编号（主人为空）和核对过的散列。所有密码共用一套试错计数与锁定。"""
        if not isinstance(password, str) or len(password) > 1024:
            raise ApiError("invalid_request", "缺少密码")
        stored = stored_password(self.store.conn)
        if stored is None:
            raise ApiError("not_found", "当前不是密码登录", 404)
        source = self._source(client)
        # 逐个核对：同时发来的一批尝试不能都赶在计数之前通过，也不会一起占满内存
        with self._lock:
            now_m = time.monotonic()
            failures, until = self._failures.get(source, (0, 0.0))
            left = until - now_m
            if left > 0:
                raise ApiError("too_many_attempts", "试错次数太多，请稍后再试", 429, {"retry_after": int(left) + 1},
                               {"Retry-After": str(int(left) + 1)})
            if failures and now_m - until >= RESET_AFTER:
                self._failures.pop(source, None)
                failures = 0
            # 无论命中哪一个，都核对完所有密码。
            owner = verify_password(password, stored)
            matches = [(i, h) for i, h in self.store.conn.execute("SELECT id,password FROM u.roles") if verify_password(password, h)]
            if owner:
                self._failures.pop(source, None)
                return None, stored
            if matches and not owner_only:
                return matches[0]
            failures += 1
            now_m = time.monotonic()
            wait = min(MAX_LOCK, 30 * 2 ** min(failures - FREE_FAILURES, 10)) if failures >= FREE_FAILURES else 0
            if len(self._failures) > 10_000:
                self._failures = {k: v for k, v in self._failures.items() if now_m - v[1] < RESET_AFTER}
            self._failures[source] = (failures, now_m + wait)
        raise ApiError("wrong_password", "密码不对", 401)

    def login(self, password, client, device):
        role_id, checked = self.verify(password, client)
        with self.store.tx() as c:
            # 核对期间可能改了密码或删了角色，不能补发刚失效的会话。
            if role_id is None:
                valid = stored_password(c) == checked
            else:
                valid = c.execute("SELECT 1 FROM u.roles WHERE id=? AND password=?", (role_id, checked)).fetchone()
            if not valid:
                raise ApiError("wrong_password", "密码不对", 401)
            return "owner" if role_id is None else "family", self.issue(device, role_id)

    def issue(self, name: str | None = None, role_id: int | None = None) -> str:
        """发一个新令牌：name 为空是浏览器会话，会过期；非空是给 App 或 AI 助手的，用到撤销为止。"""
        role = "owner" if role_id is None else "family"
        if name is not None and role != "owner":
            raise ApiError("forbidden", "没有权限进行这项操作", 403)
        token = secrets.token_urlsafe(32)
        t = datetime.now().astimezone()
        expires = None if name else (t + timedelta(days=SESSION_DAYS)).isoformat(timespec="seconds")
        with self.store.tx() as c:
            c.execute("DELETE FROM u.sessions WHERE julianday(expires_at) < julianday('now')")
            c.execute("INSERT INTO u.sessions(digest, name, created_at, seen_at, expires_at, role, role_id) VALUES(?,?,?,?,?,?,?)",
                      (_digest(token), name, now(), now(), expires, role, role_id))
        return token

    def revoke(self, session_id: int) -> bool:
        with self.store.tx() as c:
            return c.execute("DELETE FROM u.sessions WHERE id=?", (session_id,)).rowcount > 0

    def tokens(self) -> list[dict]:
        return [dict(r) for r in self.store.conn.execute(
            "SELECT id, name, created_at, seen_at FROM u.sessions WHERE name IS NOT NULL AND role='owner' ORDER BY id")]
