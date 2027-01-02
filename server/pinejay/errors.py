import errno
import sqlite3


class ApiError(Exception):
    """能直接告诉用户的错误。code 固定不变，界面按它翻译；message 是中文的兜底说明。"""

    def __init__(self, code: str, message: str, status: int = 400, details: dict | None = None, headers: dict | None = None):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status
        self.details, self.headers = details or {}, headers or {}


def is_disk_full(exc: BaseException) -> bool:
    """识别直接或经 __cause__/__context__ 包装的硬盘写满异常。"""
    full_errnos = tuple(e for e in (errno.ENOSPC, getattr(errno, "EDQUOT", None)) if e is not None)
    stack: list[BaseException | None] = [exc]
    seen: set[int] = set()
    while stack:
        cur = stack.pop()
        if cur is None or id(cur) in seen:
            continue
        seen.add(id(cur))
        # 整库复制（backup）出错时，有的版本只给文字、不带错误码
        if isinstance(cur, sqlite3.OperationalError) and (getattr(cur, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL or "disk is full" in str(cur)):
            return True
        if isinstance(cur, OSError) and cur.errno in full_errnos:
            return True
        stack.append(cur.__cause__)
        stack.append(cur.__context__)
    return False
