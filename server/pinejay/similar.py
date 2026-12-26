"""把看起来一样的照片归到一起：连拍收成一叠，聊天软件压缩过的小图归到原图下面。

和 copies 一样，只记在 library.db 里，不碰任何文件；看文件夹时照样全部列出，用户动过的（星标、相册、改过信息）也照常显示。
判断的松紧用 7 万张真实照片定的：同一台相机 3 秒内拍的，画面差异不超过 SAME_SCENE 时几乎都是同一个场面，隔很久还这么像的
几乎没有；没有相机信息又和某张原图只差 SAME_PICTURE 以内的 72 张全部是压缩过的同一张。
"""
import io
from datetime import datetime

import numpy as np
from PIL import Image

from . import copies, edits, settings, video
from .access import OWNER, Access

BURST_GAP = 3        # 秒；相机记的时间只到秒
BURST_MIN = 3        # 两张太常见（多按一次保险），不收
SAME_SCENE = 22      # 128 位里有多少位不同
SAME_PICTURE = 10
SAME_SHAPE = 0.03    # 长宽比相差的比例
NEARBY = 100         # 延时摄影一叠能有上千张，看哪张就只给前后各这么多
PLAIN = 16           # 明暗走向几乎一边倒的是纯色或渐变画面，互相都像，不拿来认压缩图


def look(im: Image.Image) -> tuple[bytes, float]:
    """画面的样子（128 位：横向、纵向相邻两格谁更亮）和清晰度。缩放、压缩、调亮暗都基本不变。"""
    gray = im.convert("L")
    small = gray.resize((16, 16), Image.Resampling.BOX)
    across = np.asarray(small.resize((9, 8), Image.Resampling.BOX), dtype=np.int16)
    down = np.asarray(small.resize((8, 9), Image.Resampling.BOX), dtype=np.int16)
    bits = np.concatenate([(np.diff(across, axis=1) > 0).ravel(), (np.diff(down, axis=0) > 0).ravel()])
    g = np.asarray(gray, dtype=np.float32)
    edges = 4 * g[1:-1, 1:-1] - g[:-2, 1:-1] - g[2:, 1:-1] - g[1:-1, :-2] - g[1:-1, 2:]
    return np.packbits(bits).tobytes(), float(edges.var()) if edges.size else 0.0


def examine(task: dict) -> dict:
    """子进程里执行，不碰数据库。"""
    try:
        with Image.open(io.BytesIO(task["data"])) as im:
            return dict(zip(("look", "sharp"), look(im)))
    except Exception:
        return {"look": b"", "sharp": 0.0}  # 小图坏了：不参与比较，也不反复重试


def run(ctx, limit: int, media: str | None = None) -> int:
    if media == "video":
        return 0
    todo = ctx.store.conn.execute(
        """SELECT c.id, c.fingerprint FROM contents c
           WHERE c.look IS NULL AND c.preview_edge IS NOT NULL
             AND EXISTS (SELECT 1 FROM photos p WHERE p.content_id=c.id AND p.is_video=0)
           LIMIT ?""", (limit,)).fetchall()
    tasks, found = [], []
    for r in todo:
        img = ctx.store.read_preview(r["fingerprint"], "thumb")
        if img is None:
            found.append((b"", 0.0, r["id"]))
        else:
            tasks.append({"id": r["id"], "data": img[1]})
    found += [(r["look"], r["sharp"], t["id"]) for t, r in ctx.pool.map(examine, tasks, stop=ctx.stopped) if "look" in r]
    with ctx.store.tx() as c:
        c.executemany("UPDATE contents SET look=?, sharp=? WHERE id=?", found)
    return len(found)


def _bursts(rows) -> dict[int, int]:
    """同一台相机、同一个文件夹里接连拍下的相似照片：其余的归到最清楚的那张。"""
    shots = sorted((r for r in rows if r["camera_at"] and r["model"]),
                   key=lambda r: (r["folder_id"], r["dir"], r["model"], r["camera_at"], r["stem"]))
    out, group, last = {}, [], None

    def close():
        if len(group) >= BURST_MIN:
            best = max(group, key=lambda r: (not r["tucked"], r["marked"], r["sharp"], -r["id"]))["id"]
            out.update({r["id"]: best for r in group if r["id"] != best})

    for r in shots:
        now = (r["folder_id"], r["dir"], r["model"]), datetime.fromisoformat(r["camera_at"]).timestamp(), int.from_bytes(r["look"])
        if last is None or now[0] != last[0] or now[1] - last[1] > BURST_GAP or (now[2] ^ last[2]).bit_count() > SAME_SCENE:
            close()
            group = []
        group.append(r)
        last = now
    close()
    return out


def _small_ones(rows) -> dict[int, int]:
    """没有相机信息、像素更少，而画面和某张原图一样的：聊天软件压缩过，或从别处另存的。"""
    looks = lambda some: np.frombuffer(b"".join(r["look"] for r in some), dtype=np.uint64).reshape(-1, 2)
    small = [r for r in rows if not r["model"] and r["width"] and PLAIN <= int.from_bytes(r["look"]).bit_count() <= 128 - PLAIN]
    whole = sorted((r for r in rows if r["model"] and r["width"]), key=lambda r: (bool(r["family_hidden"]), r["id"]))
    if not small or not whole:
        return {}
    A, B, out = looks(small), looks(whole), {}
    shape = np.log(np.array([r["width"] / r["height"] for r in whole]))
    pixels = np.array([r["pixels"] for r in whole])
    hidden_whole = np.array([bool(r["family_hidden"]) for r in whole])
    for i in range(0, len(small), 256):
        part = small[i:i + 256]
        far = np.bitwise_count(A[i:i + 256, None, 0] ^ B[None, :, 0]) + np.bitwise_count(A[i:i + 256, None, 1] ^ B[None, :, 1])
        small_visible = np.array([[not r["family_hidden"]] for r in part])
        fits = (
            (np.abs(np.log([[r["width"] / r["height"]] for r in part]) - shape) < SAME_SHAPE)
            & (np.array([[r["pixels"]] for r in part]) < pixels)
            & ~(small_visible & hidden_whole[None, :])
        )
        far = np.where(fits, far, 255)
        for r, j, d in zip(part, far.argmin(1), far.min(1)):
            if d <= SAME_PICTURE:
                out[r["id"]] = whole[j]["id"]
    return out


def _epoch(text: str | None) -> float | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(text[:19]).timestamp()
    except ValueError:
        return None


def _live_photos(conn, before: dict[int, tuple[int, str]]) -> dict[int, int]:
    """确认同目录同名 HEIC/JPG 与 MOV 是不是实况照片：只查数据库，绝不打开原文件。"""
    pairs = conn.execute(
        """SELECT COALESCE(p.copy_of, p.id) AS target_id, v.id AS mov_id, pm.apple_id AS photo_cid,
                  COALESCE(pm.camera_at, p.taken_at) AS p_time, COALESCE(vm.camera_at, v.taken_at) AS v_time,
                  vd.content_id AS video_probed, vd.duration_s, vd.apple_id AS video_cid
           FROM photos v
           JOIN photos p ON p.folder_id=v.folder_id AND p.dir=v.dir AND p.is_video=0
                        AND lower(v.stem) = p.stem || '.mov'
           LEFT JOIN meta pm ON pm.photo_id=p.id
           LEFT JOIN meta vm ON vm.photo_id=v.id
           LEFT JOIN videos vd ON vd.content_id=v.content_id
           WHERE v.is_video=1 AND v.copy_of IS NULL
             AND EXISTS (SELECT 1 FROM files f WHERE f.photo_id=p.id AND f.ext IN ('heic','heif','hif','jpg','jpeg'))""").fetchall()
    out: dict[int, int] = {}
    for r in pairs:
        mov_id, target_id = r["mov_id"], r["target_id"]
        # 照片已读出苹果实况编号而 MOV 还没完成视频探测时，先按实况收起来；读出来不是一对再自动放出来
        if r["photo_cid"] and r["video_probed"] is None:
            out[mov_id] = target_id
            continue
        # 旧库照片还没补读苹果编号前，不乱猜，已有记录保持不变
        if r["photo_cid"] is None and r["video_cid"]:
            if before.get(mov_id) == (target_id, "live"):
                out[mov_id] = target_id
            continue
        if video.is_live_photo_pair(
            photo_cid=r["photo_cid"] or None, video_cid=r["video_cid"] or None, video_duration=r["duration_s"],
            photo_time=_epoch(r["p_time"]), video_time=_epoch(r["v_time"]),
        ):
            out[mov_id] = target_id
    return out


def refresh(store) -> None:
    """重新归拢，只写有变化的。要在 copies.refresh 之后。"""
    conn, found = store.conn, {}
    before = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT id, like_of, like_kind FROM photos WHERE like_of IS NOT NULL")}
    rows = conn.execute(
        f"""SELECT p.id, p.folder_id, p.dir, p.stem, p.tucked, m.camera_at, COALESCE(m.make,'')||COALESCE(m.model,'') AS model, c.look, c.sharp, c.width, c.height,
                  COALESCE(m.width*m.height, c.width*c.height) AS pixels,
                  COALESCE(d.family_hidden, 0) AS family_hidden,
                  (EXISTS(SELECT 1 FROM u.links l WHERE l.photo_id=p.id) OR p.id IN ({edits.EDITED_PHOTO_IDS_SQL})) AS marked
           FROM photos p JOIN contents c ON c.id=p.content_id LEFT JOIN meta m ON m.photo_id=p.id LEFT JOIN u.folders d ON d.id=p.folder_id
           WHERE p.copy_of IS NULL AND p.is_video=0 AND length(c.look)=16""").fetchall()
    if settings.load(conn).group_similar:
        found = {i: (main, "burst") for i, main in _bursts(rows).items()} | {i: (main, "small") for i, main in _small_ones(rows).items()}
    found |= {mov_id: (photo_id, "live") for mov_id, photo_id in _live_photos(conn, before).items()}
    changed = [(*found.get(i, (None, None)), i) for i in found.keys() | before.keys() if found.get(i) != before.get(i)]
    if changed:
        with store.tx() as c:
            c.executemany("UPDATE photos SET like_of=?, like_kind=? WHERE id=?", changed)


def of(conn, photo_id: int, fetch, access: Access = OWNER) -> dict:
    """和这张归在一起的：burst 是这一叠里前后相邻的连拍（含自己，按时间），small 是压缩过的那些放在哪。"""
    r = conn.execute("SELECT like_of, like_kind FROM photos WHERE id=?", (photo_id,)).fetchone()
    main = r["like_of"] if r["like_kind"] == "burst" else photo_id
    f_sql, f_args = access.folder_clause("p")
    extra = f" AND {f_sql}" if f_sql else ""
    ids = [x[0] for x in conn.execute(
        f"SELECT p.id FROM photos p WHERE (p.id=? OR (p.like_of=? AND p.like_kind='burst')){extra} ORDER BY p.taken_at, p.id",
        [main, main, *f_args])]
    if len(ids) == 1:
        ids = []
    at = ids.index(photo_id) if ids and photo_id in ids else 0
    start = max(0, at - NEARBY)
    burst = sorted(fetch(conn, ids[start:at + NEARBY + 1]), key=lambda p: (p["taken"]["at"], p["id"])) if ids else []
    small = [x[0] for x in conn.execute("SELECT id FROM photos WHERE like_of=? AND like_kind='small' ORDER BY id LIMIT 500", (photo_id,))] if access.is_owner else []
    return {"burst": burst, "burst_start": start, "burst_total": len(ids), "burst_cover": main if ids else None,
            "small": list(copies.places(conn, small).values()) if small else []}
