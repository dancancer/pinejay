"""内容指纹：不看文件名和位置，只凭内容认出同一个文件。

整读几万个几十兆的 RAW 在 NAS 上要几天，所以大文件只取头、中、尾三段加文件大小。照片都是压缩过的数据，
大小和三段内容都相同而画面不同的情况可以忽略。文件被改写后（包括只改拍摄信息）指纹会变，由位置兜底，见 userdata。
"""
import hashlib
import logging
import os
from concurrent.futures import ThreadPoolExecutor

from .store import ONLINE, clear_error, now, record_error, retryable

log = logging.getLogger(__name__)

SEGMENT = 64 * 1024
WHOLE = 4 * SEGMENT


def fingerprint(path) -> str:
    h = hashlib.blake2b(digest_size=16)
    with open(path, "rb") as f:
        size = os.fstat(f.fileno()).st_size
        h.update(str(size).encode() + b":")
        if size <= WHOLE:
            h.update(f.read())
        else:
            for offset in (0, (size - SEGMENT) // 2, size - SEGMENT):
                f.seek(offset)
                h.update(f.read(SEGMENT))
    return h.hexdigest()


PENDING = f"""SELECT f.id, f.photo_id, d.path AS root, f.rel_path FROM files f JOIN photos p ON p.id=f.photo_id {ONLINE}
              WHERE f.content_id IS NULL AND {retryable('identify')}"""


def _try(path):
    try:
        return fingerprint(path), None
    except OSError as exc:
        return None, f"{type(exc).__name__}: {exc.strerror}"


def run(ctx, limit: int, media: str | None = None) -> int:
    """给还没有指纹的文件算指纹，返回处理的数量。"""
    conn = ctx.store.conn
    filt = " AND p.is_video=0" if media == "photo" else " AND p.is_video=1" if media == "video" else ""
    order = " ORDER BY p.is_video ASC, p.taken_at DESC, p.id DESC LIMIT :limit"
    todo = conn.execute(PENDING + filt + order, {"since": ctx.since, "limit": limit}).fetchall()
    if not todo:
        return 0
    # 时间几乎都花在等磁盘上，用线程即可
    with ThreadPoolExecutor(4) as ex:
        results = list(ex.map(lambda r: _try(os.path.join(r["root"], r["rel_path"])), todo))
    with ctx.store.tx() as c:
        photo_ids = set()
        for row, (fp, error) in zip(todo, results):
            if fp is None:
                record_error(c, row["photo_id"], "identify", error)
                continue
            c.execute("INSERT OR IGNORE INTO contents(fingerprint, added_at) VALUES(?,?)", (fp, now()))
            # 早就见过的内容出现在这里，是别的照片搬来或复制来的，不是原来那张被编辑。
            # 不算的有两种：只是文件时间变了；另一个照片文件夹的同一位置就是它，那是备份在同步
            c.execute("""UPDATE contents SET gone_at=? WHERE fingerprint=? AND id<=? AND id IS NOT (SELECT content_id FROM photos WHERE id=?)
                         AND NOT EXISTS (SELECT 1 FROM files o JOIN files f ON f.id=? WHERE o.content_id=contents.id AND o.rel_path=f.rel_path AND o.id<>f.id)""",
                      (now(), fp, ctx.known, row["photo_id"], row["id"]))
            c.execute("UPDATE files SET content_id=(SELECT id FROM contents WHERE fingerprint=?) WHERE id=?", (fp, row["id"]))
            clear_error(c, row["photo_id"], "identify")
            photo_ids.add(row["photo_id"])
        for pid in photo_ids:
            attach_content(c, pid)
    return len(todo)


def attach_content(c, photo_id: int) -> None:
    c.execute("""UPDATE photos SET content_id=COALESCE((SELECT content_id FROM files WHERE id=preview_file_id), content_id)
                 WHERE id=?""", (photo_id,))
    # 搬动过的照片不算“新增”：同样的内容以前见过，沿用当时的入库时间
    c.execute("""UPDATE photos SET added_at=MIN(added_at, (SELECT added_at FROM contents WHERE id=photos.content_id))
                 WHERE id=? AND content_id IS NOT NULL""", (photo_id,))
