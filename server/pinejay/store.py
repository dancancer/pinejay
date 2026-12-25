"""两个数据库的结构和连接。

library.db：可以整个删掉重建的内容（文件清单、拍摄参数、预览登记、模型标注）。
user.db：用户自己的东西（照片文件夹、星标、相册、手动修正、设置、登录信息），要备份，不能丢。

每个连接都以 library.db 为主库，把 user.db 挂成 u，这样一条语句就能按星标或相册筛选。
"""
import io
import logging
import os
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime

from PIL import Image

from . import places

log = logging.getLogger(__name__)

LIBRARY_VERSION = 8
USER_VERSION = 4
PREVIEWS_VERSION = 1

PREVIEWS_SCHEMA = """
CREATE TABLE previews(          -- 三档预览图（原图与自动修图），可以整个重建，不进每日备份
  fingerprint TEXT NOT NULL,
  kind TEXT NOT NULL,           -- small / thumb / preview / adjusted-small / adjusted-thumb / adjusted
  mime TEXT NOT NULL,
  data BLOB NOT NULL,
  sha TEXT,                     -- 仅 preview 大图行记录旧规 1600 JPEG 校验值，供重建 library.db 沿用
  PRIMARY KEY(fingerprint, kind)
);
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

ADJUSTMENTS_V2 = """
CREATE TABLE adjustments(       -- 自动修图的结果，挂在 RAW 的内容上；changed=0 表示看过了、不需要调
  content_id INTEGER PRIMARY KEY,
  engine TEXT NOT NULL, created_at TEXT NOT NULL, changed INTEGER NOT NULL,
  width INTEGER, height INTEGER, recipe TEXT NOT NULL, notes TEXT NOT NULL
);
"""
ADJUSTMENTS = """
CREATE TABLE adjustments(       -- 自动修图的结果，挂在 RAW 的内容上；changed=0 表示看过了、不需要调
  content_id INTEGER PRIMARY KEY,
  engine TEXT NOT NULL, created_at TEXT NOT NULL, changed INTEGER NOT NULL,
  width INTEGER, height INTEGER, recipe TEXT NOT NULL, notes TEXT NOT NULL,
  color TEXT                    -- 调后画面的平均色，列表加载图片前先垫底
);
"""
FACES = """
CREATE TABLE faces(             -- 位置是占画面的比例；person_id 对应 user.db 的 people，空的是还没认出是谁
  id INTEGER PRIMARY KEY AUTOINCREMENT, content_id INTEGER NOT NULL,
  x REAL NOT NULL, y REAL NOT NULL, w REAL NOT NULL, h REAL NOT NULL, score REAL NOT NULL,
  vec BLOB NOT NULL, person_id INTEGER
);
CREATE INDEX faces_content ON faces(content_id);
CREATE INDEX faces_person ON faces(person_id);
CREATE TABLE face_scans(content_id INTEGER PRIMARY KEY, model TEXT NOT NULL);
"""
PEOPLE = """
CREATE TABLE people(            -- 没起名也没隐藏的只是自动分组，可以重算
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, hidden INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
);
CREATE TABLE person_faces(      -- 用户确认过的人有哪些脸；belongs=0 是用户说过“不是这个人”
  person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
  fingerprint TEXT NOT NULL, cx REAL NOT NULL, cy REAL NOT NULL, belongs INTEGER NOT NULL,
  PRIMARY KEY(person_id, fingerprint, cx, cy)
) WITHOUT ROWID;
"""
EMBEDDINGS = """
CREATE TABLE embeddings(        -- 换看图模型期间新旧两份都在；搜索用哪份记在 state 的 embed_model 里，见 embed
  content_id INTEGER NOT NULL, model TEXT NOT NULL, vec BLOB NOT NULL, PRIMARY KEY(content_id, model)
);
"""
# 从旧版本升上来要补的语句：键是升到的版本
COPIES = "CREATE INDEX photos_copies ON photos(copy_of) WHERE copy_of IS NOT NULL;\n"
SIMILAR = "CREATE INDEX photos_like ON photos(like_of) WHERE like_of IS NOT NULL;\n"
VIDEOS = """CREATE TABLE videos(            -- 视频技术参数，挂在内容上（原片和小副本都记），移动改名后不用重读
  content_id INTEGER PRIMARY KEY,
  duration_s REAL, width INTEGER, height INTEGER, fps REAL,
  codec TEXT, audio TEXT, hdr TEXT, log TEXT, bitrate INTEGER,
  playable INTEGER NOT NULL DEFAULT 0,
  apple_id TEXT
);
CREATE INDEX photos_video ON photos(taken_at, id) WHERE is_video=1;
"""
LIBRARY_UPGRADES = {2: ADJUSTMENTS_V2, 3: FACES, 4: "ALTER TABLE photos ADD COLUMN copy_of INTEGER;\n" + COPIES,
                    5: "".join(f"ALTER TABLE {x};\n" for x in ("contents ADD COLUMN look BLOB", "contents ADD COLUMN sharp REAL",
                                                                 "photos ADD COLUMN like_of INTEGER", "photos ADD COLUMN like_kind TEXT")) + SIMILAR,
                    6: "ALTER TABLE embeddings RENAME TO embeddings_5;" + EMBEDDINGS + "INSERT INTO embeddings SELECT content_id, model, vec FROM embeddings_5;\n"
                       "INSERT INTO state(key, value) SELECT 'embed_model', model FROM embeddings_5 LIMIT 1;\nDROP TABLE embeddings_5;\n",
                    7: "ALTER TABLE contents ADD COLUMN color TEXT;\nALTER TABLE adjustments ADD COLUMN color TEXT;\n",
                    8: "ALTER TABLE photos ADD COLUMN is_video INTEGER NOT NULL DEFAULT 0;\nALTER TABLE meta ADD COLUMN apple_id TEXT;\n" + VIDEOS}
USER_UPGRADES = {2: "ALTER TABLE marks ADD COLUMN keep_original INTEGER;", 3: PEOPLE, 4: "ALTER TABLE albums ADD COLUMN filters TEXT;"}

LIBRARY_SCHEMA = """
CREATE TABLE contents(          -- 一份文件内容；预览、标注和向量都挂在内容上，与文件放在哪、叫什么无关
  id INTEGER PRIMARY KEY,
  fingerprint TEXT NOT NULL UNIQUE,
  added_at TEXT NOT NULL,
  gone_at TEXT,                 -- 最近一次从某个位置消失，或又出现在别处的时间，见 userdata.relink
  width INTEGER, height INTEGER, preview_edge INTEGER, preview_source TEXT, preview_sha TEXT,
  color TEXT,                   -- 画面平均色（#rrggbb），图片没到前先显示它
  look BLOB, sharp REAL         -- 画面的样子和清晰度，见 similar；空的是还没算，长度为 0 是算不了
);
CREATE INDEX contents_sha ON contents(preview_sha);

CREATE TABLE photos(            -- 一张照片 = 同一目录下同名主干的一组文件（如 RAW + JPEG）
  id INTEGER PRIMARY KEY AUTOINCREMENT,  -- 编号不重复使用，免得旧网址、旧的对应关系指到别的照片上
  folder_id INTEGER NOT NULL, dir TEXT NOT NULL, stem TEXT NOT NULL,
  meta_file_id INTEGER, preview_file_id INTEGER,
  content_id INTEGER,           -- 预览所用文件的内容
  formats TEXT NOT NULL DEFAULT '', has_raw INTEGER NOT NULL DEFAULT 0,
  is_video INTEGER NOT NULL DEFAULT 0,
  added_at TEXT NOT NULL,
  taken_at TEXT NOT NULL,       -- 展示和排序用的时间；读到拍摄参数前先用文件日期
  taken_src TEXT NOT NULL,      -- camera / clock / zone / folder / file / manual
  description TEXT,             -- 用户改写的描述，优先于模型给出的
  copy_of INTEGER,              -- 与这张照片内容完全相同，平时只显示那张，见 copies
  like_of INTEGER, like_kind TEXT,  -- 归在哪张下面：burst 连拍的其余几张 / small 压缩过的小图，见 similar
  UNIQUE(folder_id, dir, stem)
);
CREATE INDEX photos_taken ON photos(taken_at, id);
CREATE INDEX photos_added ON photos(added_at, id);
CREATE INDEX photos_content ON photos(content_id);

CREATE TABLE files(
  id INTEGER PRIMARY KEY,
  folder_id INTEGER NOT NULL, rel_path TEXT NOT NULL,
  dir TEXT NOT NULL, name TEXT NOT NULL, ext TEXT NOT NULL, kind TEXT NOT NULL,
  size INTEGER NOT NULL, mtime REAL NOT NULL,
  content_id INTEGER, photo_id INTEGER, role TEXT,
  UNIQUE(folder_id, rel_path)
);
CREATE INDEX files_photo ON files(photo_id);
CREATE INDEX files_content ON files(content_id);

CREATE TABLE meta(
  photo_id INTEGER PRIMARY KEY, sig TEXT NOT NULL, reader TEXT NOT NULL,  -- exiftool / basic
  auto_at TEXT NOT NULL, auto_src TEXT NOT NULL,  -- 没有手动修正时应采用的时间
  camera_at TEXT, utc_at TEXT,                    -- 相机自己记的时间；换算出的世界时
  utc_offset TEXT, gps_time TEXT,
  make TEXT, model TEXT, lens TEXT,
  focal_mm REAL, focal35_mm REAL, fnumber REAL, exposure_s REAL, iso INTEGER, ev_comp REAL,
  width INTEGER, height INTEGER, orientation INTEGER,
  gps_lat REAL, gps_lon REAL, gps_alt REAL,
  sensor TEXT, picture_style TEXT, flash TEXT, white_balance TEXT, rating INTEGER,
  apple_id TEXT                 -- 实况照片的苹果编号：NULL 未读，空串表示没有
);

CREATE TABLE vision(
  content_id INTEGER PRIMARY KEY,
  model TEXT NOT NULL, prompt_ver TEXT NOT NULL, created_at TEXT NOT NULL,
  description TEXT, keywords TEXT, subjects TEXT, scene TEXT, people TEXT,
  faces_identifiable INTEGER, sensitive_text INTEGER, time_of_day TEXT, weather TEXT,
  lighting TEXT, color_mood TEXT, colors TEXT, traits TEXT, defects TEXT, aesthetic INTEGER,
  search_text TEXT, raw TEXT
);

CREATE TABLE places(            -- 由 geo.refresh 汇总；source：gps / nearby / model / manual
  photo_id INTEGER PRIMARY KEY, source TEXT NOT NULL,
  lat REAL, lon REAL, country TEXT, province TEXT, city TEXT,
  name_inferred INTEGER NOT NULL DEFAULT 0,
  ref TEXT,                     -- nearby：被借用的照片；model：判断的日期
  gap_s INTEGER
);
CREATE INDEX places_coords ON places(lat, lon);

CREATE TABLE texts(             -- 每张照片能被关键词搜到的全部文字，由 search.refresh_texts 汇总
  photo_id INTEGER PRIMARY KEY, text TEXT NOT NULL
);

CREATE TABLE geo_days(          -- 模型对某一天的判断：agreed 两组相符 / unsure 判断不出 / error 出错
  day TEXT PRIMARY KEY, status TEXT NOT NULL, shots INTEGER NOT NULL, attempts INTEGER NOT NULL,
  model TEXT NOT NULL, prompt_ver TEXT NOT NULL, created_at TEXT NOT NULL,
  country TEXT, province TEXT, city TEXT, lat REAL, lon REAL, raw TEXT
);

CREATE TABLE errors(
  photo_id INTEGER NOT NULL, stage TEXT NOT NULL, attempts INTEGER NOT NULL,
  message TEXT, updated_at TEXT, PRIMARY KEY(photo_id, stage)
);

CREATE TABLE folder_state(      -- online / offline / suspicious（少了一大半文件，等用户确认）
  folder_id INTEGER PRIMARY KEY, status TEXT NOT NULL, message TEXT, files INTEGER, scanned_at TEXT
);

CREATE TABLE state(key TEXT PRIMARY KEY, value TEXT);
""" + EMBEDDINGS + ADJUSTMENTS + FACES + COPIES + SIMILAR + VIDEOS

USER_SCHEMA = """
CREATE TABLE folders(
  id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
  exclude TEXT NOT NULL DEFAULT '[]', added_at TEXT NOT NULL,
  removed_at TEXT               -- 移除后保留记录：重新添加同一路径时沿用编号，原来的星标直接接回
);

CREATE TABLE marks(             -- 用户动过的照片：打过星、进过相册或改过信息
  id INTEGER PRIMARY KEY, created_at TEXT NOT NULL,
  starred_at TEXT, taken_at TEXT, place TEXT, description TEXT,
  keep_original INTEGER         -- 1：这张不用自动修图的结果
);
CREATE INDEX marks_starred ON marks(starred_at) WHERE starred_at IS NOT NULL;

CREATE TABLE mark_files(        -- 认出这张照片的依据：内容指纹，以及最后一次见到它的位置
  mark_id INTEGER NOT NULL REFERENCES marks(id) ON DELETE CASCADE,
  folder_id INTEGER NOT NULL, rel_path TEXT NOT NULL, fingerprint TEXT,
  PRIMARY KEY(mark_id, folder_id, rel_path)
);
CREATE INDEX mark_files_fp ON mark_files(fingerprint);

CREATE TABLE mark_history(      -- 这张照片以前的内容指纹：改过信息后又用备份还原时，凭它认回来
  mark_id INTEGER NOT NULL REFERENCES marks(id) ON DELETE CASCADE, fingerprint TEXT NOT NULL,
  PRIMARY KEY(mark_id, fingerprint)
) WITHOUT ROWID;

CREATE TABLE links(             -- 标记当前对应 library.db 里的哪张照片，由 userdata.relink 重算
  mark_id INTEGER PRIMARY KEY REFERENCES marks(id) ON DELETE CASCADE, photo_id INTEGER NOT NULL
);
CREATE INDEX links_photo ON links(photo_id);

CREATE TABLE albums(
  id INTEGER PRIMARY KEY, title TEXT NOT NULL, position INTEGER NOT NULL,
  cover_mark_id INTEGER REFERENCES marks(id) ON DELETE SET NULL,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  filters TEXT                  -- 自动相册：一组筛选条件（JSON），里面的照片随时按条件找，不记 album_items
);
CREATE TABLE album_items(
  album_id INTEGER NOT NULL REFERENCES albums(id) ON DELETE CASCADE,
  mark_id INTEGER NOT NULL REFERENCES marks(id) ON DELETE CASCADE,
  position INTEGER NOT NULL, added_at TEXT NOT NULL, PRIMARY KEY(album_id, mark_id)
);
CREATE INDEX album_items_mark ON album_items(mark_id);

CREATE TABLE sessions(          -- 只存令牌的摘要；name 非空的是给手机 App、AI 助手等长期使用的令牌
  id INTEGER PRIMARY KEY, digest TEXT NOT NULL UNIQUE, name TEXT,
  created_at TEXT NOT NULL, seen_at TEXT NOT NULL, expires_at TEXT
);
CREATE TABLE kv(key TEXT PRIMARY KEY, value TEXT);
""" + PEOPLE

# 某一步失败达到这个次数后不再自动重试，要用户在界面上点重试
MAX_ATTEMPTS = 3


class IncompatibleDatabase(RuntimeError):
    pass


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def join_tags(values) -> str | None:
    values = [v for v in values or [] if v]
    return "|" + "|".join(values) + "|" if values else None


def split_tags(value: str | None) -> list[str]:
    return [v for v in (value or "").split("|") if v]


def _prepare(path, schema: str, version: int, upgrades: dict[int, str]) -> None:
    conn = sqlite3.connect(path, timeout=30, isolation_level=None)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("BEGIN IMMEDIATE")
        found = conn.execute("PRAGMA user_version").fetchone()[0]
        if found == 0:
            for statement in _statements(schema):
                conn.execute(statement)
            conn.execute(f"PRAGMA user_version={version}")
        elif found < version:
            for step in range(found + 1, version + 1):
                for statement in _statements(upgrades[step]):
                    conn.execute(statement)
            conn.execute(f"PRAGMA user_version={version}")
        elif found > version:
            raise IncompatibleDatabase(f"{path.name} 是另一个版本的 Pinejay 建立的（版本 {found}，当前支持 {version}）")
        if path.name == "library.db":
            cols = {r[1] for r in conn.execute("PRAGMA table_info(meta)")}
            if "apple_id" not in cols:
                conn.execute("ALTER TABLE meta ADD COLUMN apple_id TEXT")
        conn.execute("COMMIT")
    finally:
        conn.close()
    os.chmod(path, 0o600)


def _statements(schema: str):
    # executescript 会先提交已有事务，这里逐条执行，建表中途失败才能整体退回
    pending = ""
    for line in schema.splitlines():
        pending += line + "\n"
        if sqlite3.complete_statement(pending):
            yield pending
            pending = ""


class Store:
    def __init__(self, cfg):
        self.cfg = cfg
        cfg.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        _prepare(cfg.library_db, LIBRARY_SCHEMA, LIBRARY_VERSION, LIBRARY_UPGRADES)
        _prepare(cfg.user_db, USER_SCHEMA, USER_VERSION, USER_UPGRADES)
        _prepare(cfg.previews_db, PREVIEWS_SCHEMA, PREVIEWS_VERSION, {})
        self._local = threading.local()
        # 时间和地点的推算要通读全库再写回；与手动修正同时进行时会用旧结果盖掉新的，用这把锁排队
        self.derive_lock = threading.RLock()
        self._bind()
        self._bind_previews()

    def _bind(self) -> None:
        """links 里存的是 library.db 的照片编号；library.db 换了新的一份时，旧编号全部作废。"""
        with self.tx() as c:
            c.execute("INSERT OR IGNORE INTO main.state(key, value) VALUES('library_id', ?)", (uuid.uuid4().hex,))
            library_id = c.execute("SELECT value FROM main.state WHERE key='library_id'").fetchone()[0]
            bound = c.execute("SELECT value FROM u.kv WHERE key='library_id'").fetchone()
            if bound is None or bound[0] != library_id:
                c.execute("DELETE FROM u.links")
                c.execute("INSERT OR REPLACE INTO u.kv(key, value) VALUES('library_id', ?)", (library_id,))

    def _bind_previews(self) -> None:
        """previews.db 每次新建带一个随机编号；两边对不上说明预览库是新的，把缺图的照片标回待生成。"""
        pconn = self.preview_conn
        pconn.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        cur = pconn.execute("SELECT value FROM meta WHERE key='id'")
        try:
            row = cur.fetchone()
        finally:
            cur.close()
        if row is None:
            pid = uuid.uuid4().hex
            pconn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('id', ?)", (pid,))
        else:
            pid = row[0]
        bound = self.conn.execute("SELECT value FROM main.state WHERE key='previews_id'").fetchone()
        if bound is not None and bound[0] == pid:
            return
        self._reconcile_missing_previews()
        with self.tx() as c:
            c.execute("INSERT OR REPLACE INTO main.state(key, value) VALUES('previews_id', ?)", (pid,))

    def _reconcile_missing_previews(self) -> None:
        """只在 previews.db 换新时跑一次：新库和旧文件都没有的标回待生成，保留自动修图配方，离线盘等连上再补。"""
        orig_rows = self.conn.execute("SELECT id, fingerprint FROM contents WHERE preview_edge IS NOT NULL").fetchall()
        adj_rows = self.conn.execute(
            "SELECT a.content_id, c.fingerprint FROM adjustments a JOIN contents c ON c.id=a.content_id WHERE a.changed=1 AND a.width IS NOT NULL"
        ).fetchall()
        if not orig_rows and not adj_rows:
            return
        pconn = self.preview_conn
        cur = pconn.execute("SELECT DISTINCT fingerprint FROM previews WHERE kind IN ('small','thumb','preview')")
        try:
            have_orig = {r[0] for r in cur}
        finally:
            cur.close()
        cur = pconn.execute("SELECT DISTINCT fingerprint FROM previews WHERE kind IN ('adjusted-small','adjusted-thumb','adjusted')")
        try:
            have_adj = {r[0] for r in cur}
        finally:
            cur.close()
        missing_orig = [
            (r["id"],) for r in orig_rows
            if r["fingerprint"] not in have_orig
            and not self.cfg.image_path(r["fingerprint"], "preview").is_file()
            and not self.cfg.image_path(r["fingerprint"], "thumb").is_file()
        ]
        missing_adj = [
            (r["content_id"],) for r in adj_rows
            if r["fingerprint"] not in have_adj
            and not self.cfg.image_path(r["fingerprint"], "adjusted").is_file()
            and not self.cfg.image_path(r["fingerprint"], "adjusted-thumb").is_file()
        ]
        if missing_orig or missing_adj:
            with self.tx() as c:
                if missing_orig:
                    c.executemany("UPDATE contents SET preview_edge=NULL, color=NULL WHERE id=?", missing_orig)
                if missing_adj:
                    c.executemany("UPDATE adjustments SET width=NULL, height=NULL, color=NULL WHERE content_id=?", missing_adj)

    @property
    def conn(self) -> sqlite3.Connection:
        """每个线程各用一个连接，读不互相等待。"""
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.cfg.library_db, timeout=30, isolation_level=None)
            conn.execute("ATTACH DATABASE ? AS u", (str(self.cfg.user_db),))
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA main.synchronous=NORMAL")
            conn.execute("PRAGMA u.synchronous=FULL")
            conn.execute("PRAGMA cache_size=-32000")
            conn.execute("PRAGMA journal_size_limit=16777216")
            conn.create_function("english_place", 3, places.english_text, deterministic=True)
            conn.row_factory = sqlite3.Row
            self._local.conn = conn
        return conn

    @contextmanager
    def tx(self):
        """写事务。同一线程内可以嵌套，由最外层提交。"""
        conn = self.conn
        if conn.in_transaction:
            yield conn
            return
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")

    @property
    def preview_conn(self) -> sqlite3.Connection:
        """单独连 previews.db，避免写大图时挡住 library.db 的查询；自动提交，读完一张立刻结束事务。"""
        conn = getattr(self._local, "preview_conn", None)
        if conn is None:
            conn = sqlite3.connect(self.cfg.previews_db, timeout=30, isolation_level=None)
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA cache_size=-16000")
            conn.execute("PRAGMA journal_size_limit=16777216")
            self._local.preview_conn = conn
        return conn

    def get_preview(self, fingerprint: str, kind: str) -> tuple[str, bytes] | None:
        cur = self.preview_conn.execute("SELECT mime, data FROM previews WHERE fingerprint=? AND kind=?", (fingerprint, kind))
        try:
            row = cur.fetchone()
        finally:
            cur.close()
        return (row[0], bytes(row[1])) if row else None

    def get_preview_meta(self, fingerprint: str, kind: str) -> tuple[str, bytes, str | None] | None:
        cur = self.preview_conn.execute("SELECT mime, data, sha FROM previews WHERE fingerprint=? AND kind=?", (fingerprint, kind))
        try:
            row = cur.fetchone()
        finally:
            cur.close()
        return (row[0], bytes(row[1]), row[2]) if row else None

    def _get_mime(self, fingerprint: str, kind: str) -> str | None:
        cur = self.preview_conn.execute("SELECT mime FROM previews WHERE fingerprint=? AND kind=?", (fingerprint, kind))
        try:
            row = cur.fetchone()
        finally:
            cur.close()
        return row[0] if row else None

    def preview_mime(self, fingerprint: str, kind: str) -> str | None:
        """只查预览是否存在及类型，不读图片字节、不解码，供 304 快速校验。"""
        if mime := self._get_mime(fingerprint, kind):
            return mime
        adjusted = kind.startswith("adjusted")
        large = "adjusted" if adjusted else "preview"
        if kind in ("small", "adjusted-small"):
            bigger = "adjusted-thumb" if adjusted else "thumb"
            if mime := self._get_mime(fingerprint, bigger):
                return mime
            if self.cfg.image_path(fingerprint, bigger).is_file():
                return "image/jpeg"
            if self._get_mime(fingerprint, large) or self.cfg.image_path(fingerprint, large).is_file():
                return "image/webp"
            return None
        if self.cfg.image_path(fingerprint, kind).is_file():
            return "image/jpeg"
        if kind in ("thumb", "adjusted-thumb"):
            if self._get_mime(fingerprint, large) or self.cfg.image_path(fingerprint, large).is_file():
                return "image/webp"
        return None

    @staticmethod
    def _resize_webp(data: bytes, edge: int) -> tuple[str, bytes] | None:
        try:
            with Image.open(io.BytesIO(data)) as im:
                im = im.convert("RGB")
                im.thumbnail((edge, edge), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                im.save(buf, "WEBP", quality=80, method=4)
                return ("image/webp", buf.getvalue())
        except Exception:
            return None

    def read_preview(self, fingerprint: str, kind: str) -> tuple[str, bytes] | None:
        """优先从 previews.db 读；旧图转换期间回退磁盘旧文件；缺小图但有大图时直接缩一张返回。"""
        if found := self.get_preview(fingerprint, kind):
            return found
        adjusted = kind.startswith("adjusted")
        large = "adjusted" if adjusted else "preview"
        if kind in ("small", "adjusted-small"):
            bigger = "adjusted-thumb" if adjusted else "thumb"
            if found := self.get_preview(fingerprint, bigger):
                return found
            path = self.cfg.image_path(fingerprint, bigger)
            try:
                if path.is_file():
                    return ("image/jpeg", path.read_bytes())
            except OSError:
                pass
            if fallback := self.read_preview(fingerprint, large):
                return self._resize_webp(fallback[1], self.cfg.small_edge)
            return None
        path = self.cfg.image_path(fingerprint, kind)
        try:
            if path.is_file():
                return ("image/jpeg", path.read_bytes())
        except OSError:
            pass
        if kind in ("thumb", "adjusted-thumb"):
            if fallback := self.read_preview(fingerprint, large):
                return self._resize_webp(fallback[1], self.cfg.thumb_edge)
        return None

    def has_previews(self, fingerprint: str, *kinds: str) -> bool:
        if not kinds:
            return True
        marks = ",".join("?" * len(kinds))
        cur = self.preview_conn.execute(
            f"SELECT COUNT(*) FROM previews WHERE fingerprint=? AND kind IN ({marks})", (fingerprint, *kinds))
        try:
            return cur.fetchone()[0] == len(kinds)
        finally:
            cur.close()

    def put_previews(self, items: list[tuple]) -> None:
        if not items:
            return
        rows = [item if len(item) == 5 else (*item, None) for item in items]
        conn = self.preview_conn
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.executemany("INSERT OR REPLACE INTO previews(fingerprint, kind, mime, data, sha) VALUES(?,?,?,?,?)", rows)
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")

    def close(self) -> None:
        for attr in ("conn", "preview_conn"):
            conn = getattr(self._local, attr, None)
            if conn is not None:
                conn.close()
                setattr(self._local, attr, None)


def record_error(conn, photo_id: int, stage: str, message: str) -> None:
    # 处理期间照片可能已随文件夹一起移除，不给不存在的照片留记录
    conn.execute(
        """INSERT INTO errors(photo_id, stage, attempts, message, updated_at)
           SELECT id, ?, 1, ?, ? FROM photos WHERE id=?
           ON CONFLICT(photo_id, stage) DO UPDATE SET attempts=attempts+1, message=excluded.message,
           updated_at=excluded.updated_at""",
        (stage, str(message)[:2000], datetime.now().astimezone().isoformat(), photo_id))


def clear_error(conn, photo_id: int, stage: str) -> None:
    conn.execute("DELETE FROM errors WHERE photo_id=? AND stage=?", (photo_id, stage))


def retryable(stage: str) -> str:
    """WHERE 子句：排除失败次数已满的，以及本轮（:since 之后）刚失败过的。"""
    return (f"NOT EXISTS (SELECT 1 FROM errors e WHERE e.photo_id=p.id AND e.stage='{stage}' "
            f"AND (e.attempts >= {MAX_ATTEMPTS} OR e.updated_at >= :since))")


# 只处理连得上的文件夹里的照片；d.path 是文件夹现在的位置
ONLINE = "JOIN u.folders d ON d.id=p.folder_id JOIN folder_state fs ON fs.folder_id=p.folder_id AND fs.status<>'offline'"
