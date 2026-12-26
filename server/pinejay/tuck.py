"""截图和证件单据的自动识别与统一可见条件。

自动判断与用户手动覆写（u.marks.tucked）汇总写到 library.db 的 photos.tucked，随时可按规则和 user.db 完整重算；
这样查询期只需判断单个整数列 p.tucked，7 万张规模下几乎零开销。所有主视图列表、总数、地图、旅行和人物共用这里的条件。
"""
import re

from . import copies, edits, settings
from .access import OWNER, Access
from .store import split_tags

# 4.8 万张真实图库核对过的严格规则，宁可漏收、不误藏真人照片
SCREENSHOT_NAME_RE = re.compile(r"截屏|截图|screenshot|screen shot|screenrecord", re.IGNORECASE)
PNG_RATIO = 1.6
READY_KEY = "tuck_ready"

# 有效收起条件（单点定义）：所有主视图共用，零子查询、零跨库关联
TUCKED = "p.tucked=1"


def expr(alias: str = "p") -> str:
    return TUCKED if alias == "p" else f"{alias}.tucked=1"


def enabled(conn) -> bool:
    return settings.load(conn).tuck_screenshots


def shown(conn, alias: str = "p") -> str:
    """主视图（照片墙、时间线、总数、地图、旅行、人物、筛选项）共用的可见照片条件。"""
    base = copies.SHOWN if alias == "p" else copies.SHOWN.replace("p.", f"{alias}.")
    if not enabled(conn):
        return base
    return f"({base} AND {alias}.tucked=0)"


def count(conn, access: Access = OWNER) -> int:
    """当前有效收起的照片张数（受设置开关和家人隐藏文件夹约束）。"""
    if not enabled(conn):
        return 0
    f_sql, f_args = access.folder_clause("p")
    extra = f" AND {f_sql}" if f_sql else ""
    return conn.execute(
        f"SELECT COUNT(*) FROM photos p WHERE {copies.SHOWN} AND {TUCKED}{extra}",
        f_args,
    ).fetchone()[0]


def classify(r) -> bool:
    """按严格规则自动判断单张照片是不是真截图或证件单据（不含星标/相册/说明/修图等保护）。"""
    if r["is_video"] or r["has_raw"]:
        return False
    # 1) 真截图：没有相机型号、光圈、快门、焦距，且文件名带截图词或是竖长的 PNG；横着的可能是全景拼接图或视频截的画面，电脑截图的文件名里本来就有截图词
    if r["has_meta"]:
        no_camera = (
            not (r["model"] or "").strip()
            and r["fnumber"] is None
            and r["exposure_s"] is None
            and r["focal_mm"] is None
            and r["focal35_mm"] is None
        )
        if no_camera:
            if SCREENSHOT_NAME_RE.search(r["stem"] or ""):
                return True
            fmts = (r["formats"] or "").split(",")
            w, h = r["w"], r["h"]
            if "png" in fmts and w and h and h >= w * PNG_RATIO:
                return True
    # 2) 证件和单据：看图模型同时满足四条（文档截图 + 敏感文字 + 无人 + 无可识别人脸）
    if r["has_vision"]:
        if (
            "文档截图" in split_tags(r["scene"])
            and r["sensitive_text"] == 1
            and str(r["people"]) == "0"
            and r["faces_identifiable"] == 0
        ):
            return True
    return False


_SELECT = """SELECT p.id, p.copy_of, p.tucked, p.is_video, p.has_raw, p.stem, p.formats, p.description,
                    m.photo_id IS NOT NULL AS has_meta, m.model, m.fnumber, m.exposure_s, m.focal_mm, m.focal35_mm,
                    COALESCE(c.width, CASE WHEN m.orientation>=5 THEN m.height ELSE m.width END) AS w,
                    COALESCE(c.height, CASE WHEN m.orientation>=5 THEN m.width ELSE m.height END) AS h,
                    v.content_id IS NOT NULL AS has_vision, v.scene, v.sensitive_text, v.people, v.faces_identifiable
             FROM photos p
             LEFT JOIN meta m ON m.photo_id=p.id
             LEFT JOIN contents c ON c.id=p.content_id
             LEFT JOIN vision v ON v.content_id=p.content_id"""


def refresh(store, *, content_ids: list[int] | None = None, photo_ids: list[int] | None = None,
            refresh_trips: bool = True, refresh_similar: bool = True) -> int:
    """统一入口：在 derive_lock 下重算有效收起标记，真有变化时顺带刷新受影响的连拍封面与旅行。全量算完记下 tuck_ready=1。"""
    with store.derive_lock:
        conn = store.conn
        rows = []
        full = content_ids is None and photo_ids is None
        if full:
            rows = conn.execute(_SELECT).fetchall()
        elif content_ids:
            uniq = list(dict.fromkeys(content_ids))
            for i in range(0, len(uniq), 900):
                chunk = uniq[i:i + 900]
                rows.extend(conn.execute(f"{_SELECT} WHERE p.content_id IN ({','.join('?' * len(chunk))})", chunk).fetchall())
        elif photo_ids:
            uniq = list(dict.fromkeys(photo_ids))
            for i in range(0, len(uniq), 900):
                chunk = uniq[i:i + 900]
                rows.extend(conn.execute(f"{_SELECT} WHERE p.id IN ({','.join('?' * len(chunk))})", chunk).fetchall())

        # 按单张和重复副本组（COALESCE(copy_of, id)）对齐用户标记，副本换主照片后不丢手动选择与保护
        manual_direct: dict[int, int] = {}
        manual_group: dict[int, int] = {}
        for pid, grp, val in conn.execute(
            """SELECT l.photo_id, COALESCE(p.copy_of, p.id), k.tucked
               FROM u.links l JOIN u.marks k ON k.id=l.mark_id JOIN photos p ON p.id=l.photo_id
               WHERE k.tucked IS NOT NULL ORDER BY k.id"""
        ):
            manual_direct[pid] = val
            manual_group[grp] = val
        starred = {r[0] for r in conn.execute(
            """SELECT COALESCE(p.copy_of, p.id) FROM u.links l
               JOIN u.marks k ON k.id=l.mark_id JOIN photos p ON p.id=l.photo_id
               WHERE k.starred_at IS NOT NULL"""
        )}
        in_album = {r[0] for r in conn.execute(
            """SELECT DISTINCT COALESCE(p.copy_of, p.id) FROM u.links l
               JOIN u.album_items i ON i.mark_id=l.mark_id JOIN photos p ON p.id=l.photo_id"""
        )}
        described = {r[0] for r in conn.execute(
            "SELECT COALESCE(copy_of, id) FROM photos WHERE description IS NOT NULL"
        )}
        edited = {r[0] for r in conn.execute(edits.EDITED_PHOTO_IDS_SQL)}

        changed = []
        for r in rows:
            pid = r["id"]
            grp = r["copy_of"] if r["copy_of"] is not None else pid
            if pid in manual_direct:
                want = bool(manual_direct[pid])
            elif grp in manual_group:
                want = bool(manual_group[grp])
            elif grp in starred or grp in in_album or pid in edited or grp in described:
                want = False
            else:
                want = classify(r)
            if want != bool(r["tucked"]):
                changed.append((int(want), pid))

        ready_row = conn.execute("SELECT value FROM main.state WHERE key=?", (READY_KEY,)).fetchone() if full else None
        need_mark = full and (ready_row is None or ready_row[0] != "1")
        if changed or need_mark:
            with store.tx() as c:
                if changed:
                    c.executemany("UPDATE photos SET tucked=? WHERE id=?", changed)
                if need_mark:
                    c.execute("INSERT OR REPLACE INTO main.state(key, value) VALUES(?, '1')", (READY_KEY,))
        if changed:
            if refresh_similar:
                changed_ids = [pid for _, pid in changed]
                in_burst = False
                for i in range(0, len(changed_ids), 900):
                    chunk = changed_ids[i:i + 900]
                    marks = ",".join("?" * len(chunk))
                    if conn.execute(
                        f"""SELECT 1 FROM photos p WHERE p.id IN ({marks})
                            AND (p.like_kind='burst' OR EXISTS (SELECT 1 FROM photos b WHERE b.like_of=p.id AND b.like_kind='burst'))
                            LIMIT 1""",
                        chunk,
                    ).fetchone() is not None:
                        in_burst = True
                        break
                if in_burst:
                    from . import similar
                    similar.refresh(store)
            if refresh_trips:
                from . import trips
                trips.refresh(store)
        return len(changed)


def pending(conn) -> bool:
    """升级到 v9 后是否尚未在后台跑过第一次全量自动识别。"""
    row = conn.execute("SELECT value FROM main.state WHERE key=?", (READY_KEY,)).fetchone()
    if row and row[0] == "1":
        return False
    return conn.execute("SELECT 1 FROM photos LIMIT 1").fetchone() is not None
