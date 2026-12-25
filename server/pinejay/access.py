"""访问权限与可见范围：主人、家人、分享链接三种身份全部从这里取答案。"""
from dataclasses import dataclass
from typing import Literal

Role = Literal["owner", "family", "share"]


@dataclass(frozen=True)
class Access:
    role: Role
    hidden_folders: frozenset[int] = frozenset()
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
    def can_write(self) -> bool:
        return self.role == "owner"

    @property
    def see_paths(self) -> bool:
        return self.role == "owner"

    @property
    def has_hidden(self) -> bool:
        return bool(self.hidden_folders)

    def can_see_folder(self, folder_id: int) -> bool:
        return folder_id not in self.hidden_folders

    def folder_clause(self, alias: str = "p") -> tuple[str, list[int]]:
        """返回限制文件夹可见性的 SQL 片段和参数；主人或没有隐藏文件夹时为空，不改动原有查询计划。"""
        if not self.hidden_folders:
            return "", []
        ids = sorted(self.hidden_folders)
        if len(ids) == 1:
            return f"{alias}.folder_id <> ?", ids
        return f"{alias}.folder_id NOT IN ({','.join('?' * len(ids))})", ids


OWNER = Access("owner")


def for_session(conn, session: dict | None) -> Access:
    """根据已验证的会话构造访问范围；主人直接返回常量，不多查一次库。"""
    if session is None or session.get("role", "owner") == "owner":
        return OWNER
    hidden = frozenset(r[0] for r in conn.execute("SELECT id FROM u.folders WHERE removed_at IS NULL AND family_hidden=1"))
    return Access("family", hidden_folders=hidden)


def for_share(conn, token: str) -> tuple[Access, object]:
    """根据分享链接构造只读访问范围，同时返回已校验的分享记录。"""
    from . import shares

    row = shares.resolve(conn, token)
    return Access("share", share_id=row["id"], album_id=row["album_id"], allow_download=bool(row["allow_download"])), row
