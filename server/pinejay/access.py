"""访问权限与可见范围：主人、家人、分享链接三种身份全部从这里取答案。"""
import json
from dataclasses import dataclass
from typing import Literal

from .errors import ApiError

Role = Literal["owner", "family", "share"]
# 主人能逐项开放给家人的事。没列出来的（设置、扫描状态、分享、删相册……）只有主人能做
PERMISSIONS = ("upload", "download", "star", "albums", "info")


@dataclass(frozen=True)
class Access:
    role: Role
    can: frozenset[str] = frozenset()
    hidden_folders: frozenset[int] = frozenset()
    role_name: str | None = None
    share_id: int | None = None
    album_id: int | None = None
    allow_download: bool = True

    @property
    def is_owner(self) -> bool:
        return self.role == "owner"

    @property
    def is_family(self) -> bool:
        return self.role == "family"

    @property
    def is_share(self) -> bool:
        return self.role == "share"

    @property
    def see_paths(self) -> bool:
        return self.role == "owner"

    @property
    def has_hidden(self) -> bool:
        return bool(self.hidden_folders)

    def need(self, *any_of: str) -> None:
        """要有其中一项权限；一项都不写就是只有主人能做。"""
        if not (self.is_owner or self.can.intersection(any_of)):
            raise ApiError("forbidden", "主人没有开放这一项" if any_of else "没有权限进行这项操作", 403)

    def can_see_folder(self, folder_id: int) -> bool:
        return folder_id not in self.hidden_folders

    def need_photos(self, conn, photo_ids) -> None:
        """改之前用：有一张看不到就报错，和编号不存在时说的一模一样。主人都看得到，编号对不对由各处自己查。"""
        if self.is_owner:
            return
        f_sql, f_args = self.folder_clause("p")
        extra = f" AND {f_sql}" if f_sql else ""
        ids, seen = list(dict.fromkeys(photo_ids)), set()
        for i in range(0, len(ids), 900):
            chunk = ids[i:i + 900]
            seen.update(r[0] for r in conn.execute(f"SELECT p.id FROM photos p WHERE p.id IN ({','.join('?' * len(chunk))}){extra}", [*chunk, *f_args]))
        for pid in ids:
            if pid not in seen:
                raise ApiError("not_found", f"没有编号 {pid} 的照片", 404, {"photo_id": pid})

    def folder_clause(self, alias: str = "p") -> tuple[str, list[int]]:
        """返回限制文件夹可见性的 SQL 片段和参数；主人或没有隐藏文件夹时为空，不改动原有查询计划。"""
        if not self.hidden_folders:
            return "", []
        ids = sorted(self.hidden_folders)
        if len(ids) == 1:
            return f"{alias}.folder_id <> ?", ids
        return f"{alias}.folder_id NOT IN ({','.join('?' * len(ids))})", ids


OWNER = Access("owner", frozenset(PERMISSIONS))


def for_session(conn, session: dict | None) -> Access:
    """根据已验证的会话构造访问范围；缺失或未知身份一律拒绝。每次请求现读，主人改了马上生效。"""
    if not isinstance(session, dict):
        raise ApiError("not_authenticated", "请先登录", 401)
    role = session.get("role")
    if role == "owner":
        return OWNER
    if role == "family":
        row = conn.execute("""SELECT r.name,r.can FROM u.sessions s JOIN u.roles r ON r.id=s.role_id
                              WHERE s.digest=? AND s.role='family'""", (session.get("digest"),)).fetchone()
        if not row:
            raise ApiError("not_authenticated", "请先登录", 401)
        hidden = frozenset(r[0] for r in conn.execute("SELECT id FROM u.folders WHERE removed_at IS NULL AND family_hidden=1"))
        return Access("family", frozenset(json.loads(row["can"])).intersection(PERMISSIONS), hidden, row["name"])
    raise ApiError("forbidden", "没有权限进行这项操作", 403)


def for_share(conn, token: str) -> tuple[Access, object]:
    """根据分享链接构造只读访问范围，同时返回已校验的分享记录。"""
    from . import shares

    row = shares.resolve(conn, token)
    return Access("share", share_id=row["id"], album_id=row["album_id"], allow_download=bool(row["allow_download"])), row
