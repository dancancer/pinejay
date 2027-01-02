"""/api/v1 的全部接口。说明文档见 docs/api.md，改接口时一起改。"""
import hashlib
import json
import logging
import mimetypes
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote

from starlette.background import BackgroundTask
from starlette.datastructures import QueryParams
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect, Request
from starlette.responses import FileResponse, JSONResponse, MalformedRangeHeader, RangeNotSatisfiable, Response, StreamingResponse
from starlette.routing import Route

from . import __version__, access, adjust, auth, clock, compare, copies, edits, embed, export, folders, geo, highlights, memories, models, people, places, preview, relief, scan_report, search, settings, shares, small, trips, tuck, updates, uploads, userdata, vision
from .errors import ApiError
from .indexer import FILE_STEPS

log = logging.getLogger(__name__)

MAX_IDS = 10_000
BIG = ("preview", "large")  # 这两档存的是 AVIF，不认的浏览器临时转成 JPEG
MAX_DOWNLOAD = 500  # 编号都写在地址里，再多有的反向代理会嫌地址太长
# 改单张照片的每一项要有哪项权限；没列的只有主人能改
PHOTO_NEEDS = {"starred": "star", "taken_at": "info", "place": "info", "description": "info"}
# 找相似只先列最像的这么多张，其余靠“看看不太像的”展开。不同照片、不同模型、图库大小差别都很大，按分数划线不合适。
SIMILAR_TOP = 100


def set_cookie(response: Response, token: str, secure: bool) -> None:
    response.set_cookie(auth.COOKIE, token, max_age=auth.SESSION_DAYS * 86400, path="/", httponly=True, samesite="strict", secure=secure)


async def body(request: Request) -> dict:
    raw = await request.body()
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        raise ApiError("invalid_request", "请求内容不是合法的 JSON") from None
    if not isinstance(data, dict):
        raise ApiError("invalid_request", "请求内容应为 JSON 对象")
    return data


def only(data: dict, *allowed: str) -> dict:
    if unknown := set(data) - set(allowed):
        raise ApiError("invalid_request", f"没有这个字段：{sorted(unknown)[0]}", details={"field": sorted(unknown)[0]})
    return data


def integer(value, name: str) -> int:
    if type(value) is not int or not 0 < value < 2 ** 63:
        raise ApiError("invalid_request", f"{name} 应为正整数", details={"field": name})
    return value


def id_list(data: dict, name: str, required: bool = True) -> list[int]:
    ids = data.get(name)
    if ids is None and not required:
        return []
    if not isinstance(ids, list) or (required and not ids) or len(ids) > MAX_IDS:
        raise ApiError("invalid_request", f"{name} 应为编号列表，最多 {MAX_IDS} 个", details={"field": name})
    return [integer(i, name) for i in ids]


def boolean(data: dict, name: str) -> bool:
    if type(data.get(name)) is not bool:
        raise ApiError("invalid_request", f"{name} 应为 true 或 false", details={"field": name})
    return data[name]


def query_int(query, name: str, default: int) -> int:
    raw = query.get(name)
    if raw is None:
        return default
    if not re.fullmatch(r"-?\d{1,9}", raw):
        raise search.bad(name, "应为整数")
    return int(raw)


def query_zoom(query) -> float:
    """地图缩放可以是小数，合并挨得近的点要按屏幕上真实的大小算。"""
    raw = query.get("zoom")
    if raw is None:
        return 2.0
    if not re.fullmatch(r"-?\d{1,9}(\.\d{1,4})?", raw):
        raise search.bad("zoom", "应为数字")
    return float(raw)


class Views:
    def __init__(self, store, indexer, checker: auth.Auth, *, last_restore: dict | None = None, request_restart=None):
        self.store, self.indexer, self.auth = store, indexer, checker
        self.last_restore, self.request_restart = last_restore, request_restart
        self.comparer = compare.Comparer(store)
        self.vectors = embed.VectorIndex()
        self.inbox = uploads.Inbox(store)

    def _access(self, request) -> access.Access:
        return access.for_session(self.store.conn, getattr(request.state, "session", None))

    # ---------- 会话 ----------

    async def health(self, request):
        return JSONResponse({"status": "ok"})

    async def session(self, request):
        token = request.cookies.get(auth.COOKIE)
        scheme, _, bearer = request.headers.get("authorization", "").partition(" ")

        def load():
            who = self.auth.check(bearer if scheme.lower() == "bearer" else token)
            if not who:
                return None, None
            try:
                return who, access.for_session(self.store.conn, who)
            except ApiError:
                return None, None

        who, acc = await run_in_threadpool(load)
        return JSONResponse({"authenticated": who is not None, "mode": self.auth.mode, "role": who["role"] if who else None,
                             "can": [p for p in access.PERMISSIONS if acc and p in acc.can], **({"role_name": acc.role_name} if acc and acc.is_family else {})})

    async def login(self, request):
        data = only(await body(request), "password", "device")
        device = data.get("device")
        if device is not None:
            device = token_name(device)
        client = request.client.host if request.client else ""
        role, token = await run_in_threadpool(self.auth.login, data.get("password"), client, device)
        if device:
            return JSONResponse({"authenticated": True, "role": role, "token": token}, status_code=201)
        response = JSONResponse({"authenticated": True, "role": role})
        # 浏览器自己报的来源是 https，说明前面有加密的反向代理
        set_cookie(response, token, secure=request.headers.get("origin", "").startswith("https://"))
        return response

    async def logout(self, request):
        session_id = request.state.session["id"]
        if session_id is not None:
            await run_in_threadpool(self.auth.revoke, session_id)
        response = Response(status_code=204, headers={"Clear-Site-Data": '"cache"'})
        response.delete_cookie(auth.COOKIE, path="/", httponly=True, samesite="strict")
        return response

    async def change_password(self, request):
        data = only(await body(request), "current", "new")
        client = request.client.host if request.client else ""
        await run_in_threadpool(lambda: self.auth.verify(data.get("current"), client, owner_only=True))
        await run_in_threadpool(auth.set_password, self.store, data.get("new"))
        response = JSONResponse({"authenticated": True})
        set_cookie(response, await run_in_threadpool(self.auth.issue), secure=request.headers.get("origin", "").startswith("https://"))
        return response

    def list_roles(self, request):
        return {"roles": auth.roles(self.store.conn)}

    def save_role(self, request, data):
        role_id = request.path_params.get("id")
        return auth.save_role(self.store, only(data, "name", "password", "can"), role_id), 201 if role_id is None else 200

    def delete_role(self, request):
        rid = request.path_params["id"]
        with self.store.tx() as c:
            c.execute("DELETE FROM u.sessions WHERE role_id=?", (rid,))
            if not c.execute("DELETE FROM u.roles WHERE id=?", (rid,)).rowcount:
                raise ApiError("not_found", "没有这个角色", 404)

    def list_tokens(self, request):
        return {"tokens": self.auth.tokens()}

    def create_token(self, request, data):
        name = token_name(only(data, "name").get("name"))
        return {"name": name, "token": self.auth.issue(name)}, 201

    def delete_token(self, request):
        if not self.auth.revoke(request.path_params["id"]):
            raise ApiError("not_found", "没有这个令牌", 404)

    # ---------- 概况 ----------

    def library(self, request):
        conn, s, acc = self.store.conn, settings.load(self.store.conn), self._access(request)
        f_sql, f_args = acc.folder_clause("p")
        extra = f" AND {f_sql}" if f_sql else ""
        shown = tuck.shown(conn)
        photos, first, last = conn.execute(f"SELECT COUNT(*), MIN(taken_at), MAX(taken_at) FROM photos p WHERE {shown}{extra}", f_args).fetchone()
        videos = conn.execute(f"SELECT COUNT(*) FROM photos p WHERE p.is_video=1 AND {shown}{extra}", f_args).fetchone()[0]
        tucked_count = tuck.count(conn, access=acc)
        inbox = s.inbox_folder_id if "upload" in acc.can and s.inbox_folder_id and acc.can_see_folder(s.inbox_folder_id) else None  # 有编号就能上传
        copies_count = conn.execute("SELECT COUNT(*) FROM photos WHERE copy_of IS NOT NULL").fetchone()[0] if acc.is_owner else 0
        albums_count = conn.execute("SELECT COUNT(*) FROM u.albums").fetchone()[0] if acc.is_owner else len(userdata.albums(conn, access=acc))
        return {
            "version": __version__, "platform": sys.platform, "library_id": self.store.library_uuid(),
            "rawlab_connected": acc.is_owner and bool(conn.execute(
                "SELECT EXISTS(SELECT 1 FROM u.edits) OR EXISTS(SELECT 1 FROM u.sessions WHERE name LIKE 'RawLab%')"
            ).fetchone()[0]),
            "photos": photos, "videos": videos, "tucked": tucked_count, "first_taken_at": first, "last_taken_at": last,
            "copies": copies_count,
            "starred": search.count(conn, {"starred": True}, access=acc), "albums": albums_count,
            "todo_album_id": s.todo_album_id if acc.is_owner else None,
            "inbox_folder_id": inbox,
            "features": {
                "semantic_search": self._semantic_state(s, embed.usable(self.store.cfg, conn)), "vision": "ready" if s.vision_ready else "off",
                "people": "not_installed" if not people.installed() else "ready" if s.people_enabled else "off",
                "auto_adjust": "not_installed" if adjust.engine(self.store.cfg, s) is None else "ready" if s.auto_adjust else "off",
                "place_names": True, "metadata_reader": "exiftool" if self.store.cfg.exiftool else "basic"},
        }

    def _semantic_state(self, s, model) -> str:
        if not embed.installed():
            return "not_installed"
        # 模型由后台下载，不让搜索的人干等
        return "off" if not s.semantic_enabled else "ready" if model else "preparing"

    # ---------- 照片 ----------

    def photos(self, request):
        q, acc = request.query_params, self._access(request)
        special = ("sort", "cursor", "limit", "semantic", "similar_to", "loose", "include")
        f = search.parse_filters(_without(q, special))
        raw_inc = q.get("include")
        if raw_inc not in (None, "", "file"):
            raise search.bad("include", "只支持 file")
        include_file = raw_inc == "file" and acc.is_owner
        conn, cursor, limit = self.store.conn, q.get("cursor"), query_int(q, "limit", 100)
        if q.get("semantic") or q.get("similar_to"):
            if q.get("semantic") and q.get("similar_to"):
                raise search.bad("similar_to", "不能与 semantic 同时使用")
            similar = query_int(q, "similar_to", 0) if q.get("similar_to") else None
            rank, enough = self.ranker(conn, q.get("semantic"), similar, acc)
            return search.ranked_page(conn, f, rank, cursor, limit, enough, pin=q.get("semantic"), loose=q.get("loose") == "true", include_file=include_file, access=acc)
        return search.page(conn, f, q.get("sort") or "newest", cursor, limit, include_file=include_file, access=acc)

    def copies(self, request):
        q, conn = request.query_params, self.store.conn
        return copies.groups(conn, query_int(q, "offset", 0), query_int(q, "limit", 50), lambda ids: search._fetch(conn, ids))

    def ranker(self, conn, text: str | None, similar_to: int | None, acc: access.Access = access.OWNER):
        """返回 search.ranked_page 要的 rank 和 enough。一次请求从头到尾用同一个模型，换模型时才不会混。"""
        s, model = settings.load(conn), embed.usable(self.store.cfg, conn)
        state = self._semantic_state(s, model)
        if state == "ready" and similar_to is None:
            try:
                reader = embed.reader(self.store.cfg, model)
            except models.ModelMissing:  # 模型文件坏了，后台会重新下载
                state = "preparing"
        if state != "ready":
            raise ApiError("semantic_unavailable", "“用一句话找图”还在准备，请稍后再试" if state == "preparing" else "没有开启“用一句话找图”", 409, {"reason": state})
        if similar_to is not None:
            row = conn.execute("SELECT content_id, folder_id FROM photos WHERE id=?", (similar_to,)).fetchone()
            if row is None or not acc.can_see_folder(row["folder_id"]):
                raise ApiError("not_found", f"没有编号 {similar_to} 的照片", 404)
            query = self.vectors.vector(conn, model.name, row[0])
            if query is None:
                raise ApiError("photo_not_ready", "这张照片还没有处理完，请稍后再试", 409)
            return (lambda found: self.vectors.rank(conn, model.name, query, [x for x in found if x[0] != similar_to]),
                    lambda ranked: min(len(ranked), SIMILAR_TOP))
        query = reader.query(text)
        return lambda found: self.vectors.rank(conn, model.name, query, found), lambda ranked: embed.close_enough(model, ranked)

    def timeline(self, request):
        return search.timeline(self.store.conn, search.parse_filters(request.query_params), access=self._access(request))

    def highlights(self, request):
        q = request.query_params
        return highlights.highlights(self.store.conn, search.parse_filters(_without(q, ("by",))), q.get("by"), access=self._access(request))

    def memories(self, request):
        return memories.on_this_day(self.store.conn, request.query_params.get("date"), access=self._access(request))

    def facets(self, request):
        return search.facets(self.store.conn, access=self._access(request))

    def understand(self, request):
        q = request.query_params
        return search.understand(self.store.conn, q.get("q") or "", q.getlist("plain"), access=self._access(request))

    def map(self, request):
        q = request.query_params
        found = search.map_points(self.store.conn, search.parse_filters(_without(q, ("zoom", "view"))), query_zoom(q), q.get("view"), access=self._access(request))
        return found | {"relief": relief.top(self.store.cfg, settings.load(self.store.conn))}

    def places(self, request):
        q = (request.query_params.get("q") or "").strip()
        return {"places": places.suggest(self.store.conn, q, places.load(self.store.cfg.places_file), access=self._access(request))}

    def _detail(self, pid: int, **kw) -> dict:
        out = search.detail(self.store.conn, pid, **kw)
        if out["adjustment"] and adjust.can_export(self.store.cfg, settings.load(self.store.conn)):
            out["adjustment"]["download_edge"] = None
        return out

    def photo(self, request):
        out = self._detail(request.path_params["id"], access=self._access(request))
        vid = out.get("video")
        if self._access(request).is_owner and vid and vid["status"] == "ready" and not vid["playable"]:
            # 只给主人：这个视频能不能生成小视频、排队了没有
            vid["small"] = small.photo_state(self.store, out["id"], out["folder"]["id"], out["folder"]["dir"], self.indexer.small_status())
        return out

    def update_photo(self, request, data):
        pid, acc = request.path_params["id"], self._access(request)
        for key in only(data, "starred", "taken_at", "place", "description", "keep_original", "tucked"):
            if key in PHOTO_NEEDS:
                acc.need(PHOTO_NEEDS[key])
            else:
                acc.need()
        # 先把每一项都检查完再动手，不留下只改了一半的状态
        fields = {}
        if "taken_at" in data:
            fields["taken_at"] = _taken_at(data["taken_at"])
        if "place" in data:
            fields["place"] = _place(data["place"])
        if "description" in data:
            fields["description"] = _description(data["description"])
        for key in ("starred", "keep_original", "tucked"):
            if key in data:
                boolean(data, key)
        store = self.store
        with store.derive_lock:
            with store.tx() as c:
                row = c.execute("SELECT taken_at, taken_src, folder_id FROM photos WHERE id=?", (pid,)).fetchone()
                if row is None or not acc.can_see_folder(row["folder_id"]):
                    raise ApiError("not_found", f"没有编号 {pid} 的照片", 404, {"photo_id": pid})
                if "starred" in data:
                    userdata.set_star(store, [pid], data["starred"])
                if "keep_original" in data:
                    userdata.keep_original(store, pid, data["keep_original"])
                if "tucked" in data:
                    userdata.set_tuck(store, [pid], data["tucked"])
                for key, value in fields.items():
                    userdata.set_field(store, pid, key, value)
                if "taken_at" in fields:
                    _apply_taken_at(c, [(pid, fields["taken_at"])])
            if {"taken_at", "place"} & set(fields):
                geo.refresh(store, only=pid)
                search.refresh_vocab(store, places_only=True)
            search.refresh_texts(store, pid)
        return self._detail(pid, access=acc)

    def correct_photos(self, request, data):
        acc = self._access(request)
        acc.need("info")
        only(data, "photo_ids", "place", "skip_gps", "shift_s", "date", "reset", "before")

        # 先把请求格式和参数全部检查完再进事务，避免改一半
        if "before" in data:
            only(data, "before")
            mode = "before"
            before_items = _before_items(data["before"])
        else:
            uniq_ids = list(dict.fromkeys(id_list(data, "photo_ids")))
            modes = [k for k in ("place", "shift_s", "date", "reset") if k in data]
            if len(modes) != 1:
                raise ApiError("invalid_request", "place、shift_s、date、reset 必须且只能传其中一项")
            mode = modes[0]
            if mode != "place" and "skip_gps" in data:
                raise ApiError("invalid_request", "skip_gps 只能和 place 一起使用", details={"field": "skip_gps"})
            if mode == "place":
                if data["place"] is None:
                    raise ApiError("invalid_request", "place 不能为空，恢复自动地点请用 reset", details={"field": "place"})
                place_str = _place(data["place"])
                skip_gps = boolean(data, "skip_gps") if "skip_gps" in data else False
            elif mode == "shift_s":
                shift_s = data["shift_s"]
                if type(shift_s) is not int:
                    raise ApiError("invalid_request", "shift_s 应为整数", details={"field": "shift_s"})
                try:
                    delta = clock.timedelta(seconds=shift_s)
                except OverflowError:
                    raise ApiError("invalid_request", "调整后的时间超出有效年份范围", details={"field": "shift_s"}) from None
            elif mode == "date":
                target_ymd = _date_only(data["date"])
            elif mode == "reset":
                if not boolean(data, "reset"):
                    raise ApiError("invalid_request", "reset 应为 true", details={"field": "reset"})

        store = self.store
        geo_ids: list[int] = []
        touched_place = False
        with store.derive_lock:
            with store.tx() as c:
                if mode == "before":
                    target_ids = [item["photo_id"] for item in before_items]
                    acc.need_photos(c, target_ids)
                    found: set[int] = set()
                    for i in range(0, len(target_ids), 900):
                        chunk = target_ids[i:i + 900]
                        found.update(r[0] for r in c.execute(
                            f"SELECT DISTINCT photo_id FROM files WHERE photo_id IN ({','.join('?' * len(chunk))})", chunk))
                    for pid in target_ids:
                        if pid not in found:
                            raise ApiError("not_found", f"没有编号 {pid} 的照片", 404, {"photo_id": pid})

                    old_taken, old_place = _manual_values(c, target_ids)
                    before_out, need_marks = [], []
                    place_updates: list[tuple[str | None, int]] = []
                    taken_updates: list[tuple[int, str | None]] = []
                    for item in before_items:
                        pid = item["photo_id"]
                        entry: dict = {"photo_id": pid}
                        if "taken_at" in item:
                            entry["taken_at"] = old_taken.get(pid)
                            taken_updates.append((pid, item["taken_at"]))
                            if item["taken_at"] is not None:
                                need_marks.append(pid)
                        if "place" in item:
                            entry["place"] = json.loads(old_place[pid]) if pid in old_place else None
                            place_updates.append((item["place"], pid))
                            if item["place"] is not None:
                                need_marks.append(pid)
                            touched_place = True
                        before_out.append(entry)

                    if need_marks:
                        userdata.ensure_marks(store, c, need_marks)
                    if place_updates:
                        c.executemany("UPDATE u.marks SET place=? WHERE id IN (SELECT mark_id FROM u.links WHERE photo_id=?)", place_updates)
                    if taken_updates:
                        c.executemany("UPDATE u.marks SET taken_at=? WHERE id IN (SELECT mark_id FROM u.links WHERE photo_id=?)",
                                      [(at, pid) for pid, at in taken_updates])
                        _apply_taken_at(c, taken_updates)
                    geo_ids = target_ids
                    changed_count, skipped_count = len(before_items), 0
                else:
                    acc.need_photos(c, uniq_ids)
                    stack = userdata._stack_ids(c, uniq_ids)
                    # 展开连拍/副本后，家人看不到的文件夹里的照片不改也不返回
                    rows_by_id = {}
                    for i in range(0, len(stack), 900):
                        chunk = stack[i:i + 900]
                        for r in c.execute(
                            f"SELECT id, folder_id, taken_at, taken_src FROM photos WHERE id IN ({','.join('?' * len(chunk))})", chunk):
                            if acc.can_see_folder(r["folder_id"]):
                                rows_by_id[r["id"]] = r
                    visible = [pid for pid in stack if pid in rows_by_id]
                    old_taken, old_place = _manual_values(c, visible)

                    if mode == "place":
                        gps_ids: set[int] = set()
                        if skip_gps and visible:
                            for i in range(0, len(visible), 900):
                                chunk = visible[i:i + 900]
                                gps_ids.update(r[0] for r in c.execute(
                                    f"SELECT photo_id FROM places WHERE source='gps' AND photo_id IN ({','.join('?' * len(chunk))})", chunk))
                        targets = [pid for pid in visible if pid not in gps_ids]
                        before_out = [{"photo_id": pid, "place": json.loads(old_place[pid]) if pid in old_place else None} for pid in targets]
                        if targets:
                            userdata.ensure_marks(store, c, targets)
                            c.executemany("UPDATE u.marks SET place=? WHERE id IN (SELECT mark_id FROM u.links WHERE photo_id=?)",
                                          [(place_str, pid) for pid in targets])
                            geo_ids = targets
                            touched_place = True
                        changed_count = sum(1 for pid in uniq_ids if pid not in gps_ids)
                        skipped_count = sum(1 for pid in uniq_ids if pid in gps_ids)

                    elif mode == "shift_s":
                        if shift_s == 0:
                            before_out, changed_count, skipped_count = [], 0, 0
                        else:
                            # 先算完所有目标时间再写库，任一张超年份范围直接返回 400
                            taken_updates = []
                            for pid in visible:
                                try:
                                    cur = clock.datetime.fromisoformat(rows_by_id[pid]["taken_at"][:19])
                                    shifted = (cur + delta).isoformat()
                                except (OverflowError, ValueError):
                                    raise ApiError("invalid_request", "调整后的时间超出有效年份范围", details={"field": "shift_s"}) from None
                                taken_updates.append((pid, shifted))
                            before_out = [{"photo_id": pid, "taken_at": old_taken.get(pid)} for pid in visible]
                            if visible:
                                userdata.ensure_marks(store, c, visible)
                                c.executemany("UPDATE u.marks SET taken_at=? WHERE id IN (SELECT mark_id FROM u.links WHERE photo_id=?)",
                                              [(at, pid) for pid, at in taken_updates])
                                _apply_taken_at(c, taken_updates)
                                geo_ids = visible
                            changed_count, skipped_count = len(uniq_ids), 0

                    elif mode == "date":
                        y, mo, d = target_ymd
                        taken_updates = []
                        for pid in visible:
                            cur = clock.datetime.fromisoformat(rows_by_id[pid]["taken_at"][:19])
                            taken_updates.append((pid, clock.datetime(y, mo, d, cur.hour, cur.minute, cur.second).isoformat()))
                        before_out = [{"photo_id": pid, "taken_at": old_taken.get(pid)} for pid in visible]
                        if visible:
                            userdata.ensure_marks(store, c, visible)
                            c.executemany("UPDATE u.marks SET taken_at=? WHERE id IN (SELECT mark_id FROM u.links WHERE photo_id=?)",
                                          [(at, pid) for pid, at in taken_updates])
                            _apply_taken_at(c, taken_updates)
                            geo_ids = visible
                        changed_count, skipped_count = len(uniq_ids), 0

                    elif mode == "reset":
                        had_manual = [pid for pid in visible if pid in old_taken or pid in old_place]
                        had_set = set(had_manual)
                        before_out = [
                            {"photo_id": pid, "taken_at": old_taken.get(pid), "place": json.loads(old_place[pid]) if pid in old_place else None}
                            for pid in had_manual
                        ]
                        if had_manual:
                            c.executemany("UPDATE u.marks SET taken_at=NULL, place=NULL WHERE id IN (SELECT mark_id FROM u.links WHERE photo_id=?)",
                                          [(pid,) for pid in had_manual])
                            taken_resets = [(pid, None) for pid in had_manual if pid in old_taken or rows_by_id[pid]["taken_src"] == "manual"]
                            if taken_resets:
                                _apply_taken_at(c, taken_resets)
                            geo_ids = had_manual
                            touched_place = any(pid in old_place for pid in had_manual)
                        changed_count = sum(1 for pid in uniq_ids if pid in had_set)
                        if had_manual and changed_count == 0:
                            changed_count = min(len(uniq_ids), len(had_manual))
                        skipped_count = 0

            if geo_ids:
                geo_res = geo.refresh(store, only=geo_ids)
                if touched_place or geo_res["changed"]:
                    search.refresh_vocab(store, places_only=True)
        if geo_ids:
            self.indexer.trigger()  # 旅行、连拍和搜索词交给后台补算
        return {"changed": changed_count, "skipped": skipped_count, "before": before_out}

    def clock_scopes(self, request):
        return {"scopes": clock.scopes(self.store.conn, request.path_params["id"])}

    def fix_clock(self, request, data):
        pid, at = request.path_params["id"], _taken_at(only(data, "taken_at", "scope").get("taken_at"))
        if at is None:
            raise ApiError("invalid_request", "要写明这张照片的真实时间", details={"field": "taken_at"})
        clock.fix_from(self.store, pid, at, data.get("scope"))
        self.indexer.trigger()  # 地点和搜索文字随后更新
        return self._detail(pid)

    def star(self, request, data):
        ids, starred = id_list(only(data, "photo_ids", "starred"), "photo_ids"), boolean(data, "starred")
        self._access(request).need_photos(self.store.conn, ids)
        userdata.set_star(self.store, ids, starred)
        return {"photo_ids": ids, "starred": starred}

    def tuck(self, request, data):
        ids, tucked = id_list(only(data, "photo_ids", "tucked"), "photo_ids"), boolean(data, "tucked")
        userdata.set_tuck(self.store, ids, tucked)
        return {"photo_ids": ids, "tucked": tucked}

    # ---------- RawLab 编辑与文件指纹 ----------

    def get_edit(self, request):
        return edits.get(self.store.conn, request.path_params["id"])

    def put_edit(self, request, data):
        only(data, "expected_version", "expected_epoch", "state", "unknown_slices", "summary", "save_snapshot")
        fp = request.path_params["fingerprint"]
        was_active = edits.is_active(self.store.conn, fp)
        result, touched = edits.put(
            self.store, fp, data.get("expected_version"), data.get("state"),
            data.get("unknown_slices"), data.get("summary"), data.get("save_snapshot", False), data.get("expected_epoch"))
        for pid in touched:
            search.refresh_texts(self.store, pid)
        if not was_active and touched:
            self.indexer.refresh_similar()
        return result

    def delete_edit(self, request, data):
        only(data, "expected_version", "expected_epoch", "save_snapshot")
        q = request.query_params
        allowed_q = {"expected_version", "expected_epoch", "save_snapshot"}
        if unknown := set(q.keys()) - allowed_q:
            raise search.bad(sorted(unknown)[0], "没有这个参数")
        expected = data["expected_version"] if "expected_version" in data else (
            query_int(q, "expected_version", 0) if "expected_version" in q else None)
        expected_epoch = data["expected_epoch"] if "expected_epoch" in data else q.get("expected_epoch")
        if "save_snapshot" in data:
            save_snap = data["save_snapshot"]
        elif "save_snapshot" in q:
            raw_snap = q.get("save_snapshot", "").strip()
            if raw_snap not in ("true", "false", "1", "0"):
                raise search.bad("save_snapshot", "应为 true、false、1 或 0")
            save_snap = raw_snap in ("true", "1")
        else:
            save_snap = False
        fp = request.path_params["fingerprint"]
        was_active = edits.is_active(self.store.conn, fp)
        result, touched = edits.clear(self.store, fp, expected, save_snap, expected_epoch)
        for pid in touched:
            search.refresh_texts(self.store, pid)
        if was_active and touched:
            self.indexer.refresh_similar()
        return result

    def list_edit_snapshots(self, request):
        return {"snapshots": edits.list_snapshots(self.store.conn, request.path_params["fingerprint"])}

    def add_edit_snapshot(self, request, data):
        only(data, "version", "state", "unknown_slices", "summary")
        return edits.add_snapshot(
            self.store, request.path_params["fingerprint"], data.get("version"), data.get("state"),
            data.get("unknown_slices"), data.get("summary")), 201

    def get_edit_snapshot(self, request):
        return edits.get_snapshot(self.store.conn, request.path_params["fingerprint"], request.path_params["snapshot_id"])

    def edit_changes(self, request):
        q = request.query_params
        return edits.changes(self.store.conn, query_int(q, "after", 0), query_int(q, "limit", 100))

    def import_edits(self, request, data):
        only(data, "items")
        result, touched = edits.import_batch(self.store, data.get("items"))
        for pid in touched:
            search.refresh_texts(self.store, pid)
        if touched:
            self.indexer.refresh_similar()
        return result

    def lookup_files(self, request, data):
        only(data, "fingerprints", "on_disk")
        acc = self._access(request)
        on_disk = "on_disk" in data and boolean(data, "on_disk")
        if not acc.is_owner:  # 家人传照片之前查重用：只在看得到的里面找，只答有没有，不给编号和路径
            return {"matches": {fp: uploads.on_disk(self.store.conn, fp, acc) for fp in edits.lookup_keys(data.get("fingerprints"))}}
        found = edits.lookup_files(self.store.conn, data.get("fingerprints"))
        if on_disk:
            found["matches"] = {fp: m if m and uploads.on_disk(self.store.conn, fp) else [] for fp, m in found["matches"].items()}
        return found

    async def upload(self, request):
        q = request.query_params
        if unknown := set(q.keys()) - {"batch", "name", "modified"}:
            raise search.bad(sorted(unknown)[0], "没有这个参数")
        modified = q.get("modified")
        if modified is not None and not re.fullmatch(r"[0-9]{1,15}", modified):
            raise search.bad("modified", "应为毫秒时间戳")
        length = int(request.headers.get("content-length") or 0)
        up = await run_in_threadpool(lambda: self.inbox.begin(q.get("batch", ""), q.get("name", ""), int(modified or 0), length, self._access(request)))
        try:
            async for chunk in request.stream():
                if chunk:
                    await run_in_threadpool(up.write, chunk)
            return JSONResponse(await run_in_threadpool(up.finish, request.state.session))
        except ClientDisconnect:
            return Response(status_code=499)
        finally:
            await run_in_threadpool(up.discard)

    async def put_render(self, request):
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "image/jpeg":
            raise ApiError("unsupported_media_type", "修好的图应以 image/jpeg 上传", 415)
        q = request.query_params
        if unknown := set(q.keys()) - {"version", "full"}:
            raise search.bad(sorted(unknown)[0], "没有这个参数")
        if "version" not in q:
            raise search.bad("version", "缺少 version 参数")
        ver = query_int(q, "version", 0)
        if ver < 1:
            raise search.bad("version", "应为正整数")
        raw_full = q.get("full")
        if raw_full is None:
            full = True
        elif raw_full.strip().lower() in ("true", "1"):
            full = True
        elif raw_full.strip().lower() in ("false", "0"):
            full = False
        else:
            raise search.bad("full", "应为 true 或 false")
        fp = await run_in_threadpool(lambda: edits.check_render_target(self.store.conn, request.path_params["fingerprint"], ver))
        renders_root = self.store.cfg.data_dir / "renders"
        renders_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = tempfile.NamedTemporaryFile(dir=renders_root, prefix=f".{fp}.", suffix=".tmp", delete=False)
        tmp_path = Path(tmp.name)
        hasher, total = hashlib.sha256(), 0
        try:
            async for chunk in request.stream():
                if not chunk:
                    continue
                total += len(chunk)
                if total > edits.MAX_RENDER_BYTES:
                    raise ApiError("request_too_large", "修好的图不能超过 80 MB", 413)
                hasher.update(chunk)
                await run_in_threadpool(tmp.write, chunk)
            await run_in_threadpool(_sync_and_close, tmp)
            digest = hasher.hexdigest()[:16]
            result = await run_in_threadpool(edits.save_render, self.store, fp, ver, full, tmp_path, total, digest)
            return JSONResponse(result)
        except ClientDisconnect:
            return Response(status_code=499)
        finally:
            if not tmp.closed:
                tmp.close()
            tmp_path.unlink(missing_ok=True)

    def _serve_preview(self, request, pid: int, size: str, view: str | None, *, share_token: str | None = None):
        wants_avif = "image/avif" in request.headers.get("accept", "").lower()
        inm = {t.strip().removeprefix("W/") for t in request.headers.get("if-none-match", "").split(",") if t.strip()}

        def load():
            if share_token is not None:
                _, share = access.for_share(self.store.conn, share_token)
                if not shares.photo_in_album(self.store.conn, share, pid):
                    raise ApiError("not_found", shares.EXPIRED_MSG, 404)
                info = search.image_info(self.store.conn, pid, size, None)
            else:
                info = search.image_info(self.store.conn, pid, size, view, access=self._access(request))
            if info.fingerprint is None or info.kind is None:
                return info, None, None, False, False
            # 能回 304 的只查类型拼出 ETag，不读图片内容、不解码也不转码
            if inm:
                mime = self.store.preview_mime(info.fingerprint, info.kind)
                if mime is not None:
                    out_mime = "image/jpeg" if (size in BIG and mime == "image/avif" and not wants_avif) else mime
                    etag = f'"{info.version}-{size}-{out_mime.rsplit("/", 1)[-1]}"'
                    if etag in inm or "*" in inm:
                        return info, out_mime, None, True, False
            # 读完一张立刻结束 previews.db 的读取事务，再慢慢发给浏览器
            found = self.store.read_preview(info.fingerprint, info.kind)
            if found is not None:
                mime, data = found
                if size in BIG and mime == "image/avif" and not wants_avif:
                    return info, "image/jpeg", preview.to_jpeg(data), False, False
                return info, mime, data, False, False
            if size == "large":  # 还没做，或原图不够大：先给 1600 那档
                if info.kind != "edited-large":
                    self.store.forget_large(info.fingerprint, adjusted=info.adjusted)
                if (smaller := self.store.read_preview(info.fingerprint, info.kind.removesuffix("-large") if info.kind != "large" else "preview")) is None:
                    return info, None, None, False, False
                mime, data = smaller
                return (info, "image/jpeg", preview.to_jpeg(data), False, True) if mime == "image/avif" and not wants_avif else (info, mime, data, False, True)
            # 手动修图成片丢失时绝不清 user.db 或 renders/，先回退到自动修图或原图
            if info.edited:
                for fb_fp, fb_kind in (
                    *(([(info.raw_fingerprint, search._ADJUSTED_KIND[size])] if info.raw_fingerprint and info.raw_engine else [])),
                    *(([(info.orig_fingerprint, size)] if info.orig_fingerprint else [])),
                ):
                    fb = self.store.read_preview(fb_fp, fb_kind)
                    if fb is not None:
                        mime, data = fb
                        if size in BIG and mime == "image/avif" and not wants_avif:
                            return info, "image/jpeg", preview.to_jpeg(data), False, True
                        return info, mime, data, False, True
                self._forget_preview(info, adjusted_only=False)
                return info, None, None, False, False
            # 缺图处理：自动修图缺图时不删配方，标成要重做并先回退原图预览；离线盘什么标记都不动
            if info.adjusted:
                self._forget_preview(info, adjusted_only=True)
                if info.orig_fingerprint:
                    orig = self.store.read_preview(info.orig_fingerprint, size)
                    if orig is not None:
                        mime, data = orig
                        if size in BIG and mime == "image/avif" and not wants_avif:
                            return info, "image/jpeg", preview.to_jpeg(data), False, True
                        return info, mime, data, False, True
                self._forget_preview(info, adjusted_only=False)
                return info, None, None, False, False
            self._forget_preview(info, adjusted_only=False)
            return info, None, None, False, False

        async def run():
            info, mime, data, not_modified, fallback = await run_in_threadpool(load)
            if info.fingerprint is None:
                raise ApiError("photo_not_ready", "这张照片还没有处理完", 404)
            if not not_modified and (data is None or mime is None):
                raise ApiError("photo_not_ready", "这张照片的预览需要重新生成", 404)
            fmt = mime.rsplit("/", 1)[-1]
            etag = f'"{info.version}-{size}-{fmt}"'
            # 分享链接每次校验是否收回，不设长期 immutable 缓存；回退原图时同样不设
            fixed = share_token is None and not fallback and request.query_params.get("v") == info.version
            headers = {"Cache-Control": "private, max-age=31536000, immutable" if fixed else "private, no-cache"}
            if not fallback:
                headers["ETag"] = etag
            if size in BIG:
                headers["Vary"] = "Accept"
            if not_modified:
                return Response(status_code=304, headers=headers)
            return Response(data, media_type=mime, headers=headers)

        return run()

    def image(self, size: str):
        async def view(request):
            view_arg = request.query_params.get("view")
            if view_arg not in (None, "original", "adjusted", "edited"):
                raise search.bad("view", "应为 original、adjusted 或 edited")
            return await self._serve_preview(request, request.path_params["id"], size, view_arg)
        return view

    def _forget_preview(self, found: search.ImageInfo, *, adjusted_only: bool) -> None:
        if not found.online:
            return
        fp = found.fingerprint if adjusted_only else (found.orig_fingerprint if (found.adjusted or found.edited) else found.fingerprint)
        if fp and self.store.sync_preview_state(fp, adjusted=adjusted_only):
            if adjusted_only:
                self.indexer.insight.wake.set()
            else:
                self.indexer.trigger()

    def _serve_file(self, request, found: search.OriginalFile, media_type: str, headers: dict[str, str]):
        # RFC 9110 §13.2.2：If-None-Match 优先于 Range，命中直接回 304
        inm = [t.strip().removeprefix("W/") for t in request.headers.get("if-none-match", "").split(",")]
        if found.etag in inm or "*" in inm:
            return Response(status_code=304, headers=headers)
        if raw_range := request.headers.get("range"):
            try:
                FileResponse._parse_range_header(raw_range, found.stat.st_size)
            except MalformedRangeHeader:
                raise ApiError("invalid_request", "Range 请求头格式不对", 400) from None
            except RangeNotSatisfiable as exc:
                raise ApiError("invalid_request", "Range 请求范围超出文件大小", 416,
                               headers={"Content-Range": f"bytes */{exc.max_size}"}) from None
        return FileResponse(found.path, media_type=media_type, headers=headers, stat_result=found.stat)

    async def file_edited(self, request):
        path, name, st, etag = await run_in_threadpool(lambda: edits.render_file(self.store, request.path_params["id"], access=self._access(request)))
        headers = {
            "ETag": etag,
            "Cache-Control": "private, no-cache",
            "Content-Disposition": _attachment(name),
        }
        return self._serve_file(request, search.OriginalFile(path, name, st, etag), "image/jpeg", headers)

    async def photo_adjusted(self, request):
        pid, acc = request.path_params["id"], self._access(request)

        def make():
            raw, rel_path, fingerprint, recipe = search.adjusted_source(self.store.conn, pid, acc)
            name = f"{Path(raw.name).stem}-自动修图.jpg"
            if request.method == "HEAD":  # 只问能不能下，不值得真做一张
                return name, b""
            stored = self.store.read_preview(fingerprint, "adjusted")
            if stored is None:
                raise ApiError("not_ready", "这张照片没有自动修图的结果", 404, {"photo_id": pid})
            try:
                return name, adjust.download(self.store.cfg, settings.load(self.store.conn), str(raw.path), rel_path, fingerprint, recipe, stored[1])
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                log.warning("照片 %s 的自动修图没做出来：%s", pid, exc)
                raise ApiError("render_failed", "没能做出自动修图的全尺寸图，请稍后再试", 500) from exc

        name, data = await run_in_threadpool(make)
        headers = {"Cache-Control": "private, no-store", "Content-Disposition": _attachment(name)}
        return Response(data, media_type="image/jpeg", headers=headers)

    async def file_original(self, request):
        found = await run_in_threadpool(lambda: search.original_file(self.store.conn, request.path_params["id"], access=self._access(request)))
        headers = {
            "ETag": found.etag,
            "Cache-Control": "private, no-cache",
            "Content-Disposition": _attachment(found.name),
        }
        media_type = mimetypes.guess_type(found.name)[0] or "application/octet-stream"
        return self._serve_file(request, found, media_type, headers)

    async def photos_download(self, request):
        """几张照片的原文件打成一包。编号放在地址里，浏览器才能边下边存。"""
        raw = request.query_params.get("ids", "")
        ids = list(dict.fromkeys(int(x) for x in raw.split(","))) if re.fullmatch(r"\d{1,15}(,\d{1,15})*", raw) else []
        if not 1 <= len(ids) <= MAX_DOWNLOAD:
            raise ApiError("invalid_request", f"ids 应为逗号隔开的照片编号，最多 {MAX_DOWNLOAD} 张", details={"field": "ids", "max": MAX_DOWNLOAD})
        found, missing = await run_in_threadpool(lambda: search.original_files(self.store.conn, ids, self._access(request)))
        headers = {"Content-Disposition": _attachment(f"RawLab Photos {len(ids)} 张.zip"), "Cache-Control": "no-store"}
        if request.method == "HEAD":  # 只问能不能下
            return Response(headers=headers, media_type="application/zip")
        return StreamingResponse(export.originals_zip(found, missing), media_type="application/zip", headers=headers)

    async def photo_video(self, request):
        part = query_int(request.query_params, "part", 0)
        source = request.query_params.get("source") or None
        found, media_type = await run_in_threadpool(lambda: search.video_file(self.store.conn, request.path_params["id"], part, source, access=self._access(request)))
        headers = {"ETag": found.etag, "Cache-Control": "private, no-cache"}
        return self._serve_file(request, found, media_type, headers)

    # ---------- 分享相册 ----------

    def list_shares(self, request):
        q = request.query_params
        album_id = query_int(q, "album_id", 0) if "album_id" in q else None
        out = {"shares": shares.listing(self.store.conn, album_id)}
        if album_id is not None:
            out["hidden_photos"] = shares.hidden_count(self.store.conn, album_id)
            out["has_videos"] = shares.has_videos(self.store.conn, album_id)
        return out

    def create_share(self, request, data):
        only(data, "expires_days", "allow_download", "allow_video")
        expires_days = data["expires_days"] if "expires_days" in data else 7
        allow_download = data["allow_download"] if "allow_download" in data else False
        allow_video = data["allow_video"] if "allow_video" in data else False
        return shares.create(self.store, request.path_params["id"], expires_days, allow_download, allow_video), 201

    def delete_share(self, request):
        shares.revoke(self.store, request.path_params["id"])

    def shared_info(self, request):
        return shares.summary(self.store.conn, request.path_params["token"])

    def shared_photos(self, request):
        q = request.query_params
        return shares.page(self.store, request.path_params["token"], q.get("cursor"), query_int(q, "limit", 100))

    def shared_image(self, size: str):
        async def view(request):
            return await self._serve_preview(request, request.path_params["id"], size, None, share_token=request.path_params["token"])
        return view

    async def shared_video(self, request):
        part = query_int(request.query_params, "part", 0)
        source = request.query_params.get("source") or None
        token, pid = request.path_params["token"], request.path_params["id"]

        def load():
            _, share = access.for_share(self.store.conn, token)
            if not shares.photo_in_album(self.store.conn, share, pid):
                raise ApiError("not_found", shares.EXPIRED_MSG, 404)
            allow_dl = bool(share["allow_download"])
            allow_vid = bool(share["allow_video"]) or allow_dl
            if not allow_vid:
                raise ApiError("forbidden", "分享的人没有开放视频", 403)
            if source == "original" and not allow_dl:
                raise ApiError("forbidden", "这个分享没有开启下载原图", 403)
            return search.video_file(self.store.conn, pid, part, source)

        found, media_type = await run_in_threadpool(load)
        headers = {"ETag": found.etag, "Cache-Control": "private, no-cache"}
        return self._serve_file(request, found, media_type, headers)

    async def shared_file(self, request):
        token, fid = request.path_params["token"], request.path_params["id"]
        found, safe_name, media_type = await run_in_threadpool(lambda: shares.download_file(self.store, token, fid))
        headers = {
            "ETag": found.etag,
            "Cache-Control": "private, no-cache",
            "Content-Disposition": _attachment(safe_name),
        }
        return self._serve_file(request, found, media_type, headers)

    # ---------- 相册 ----------

    def trips(self, request):
        return {"trips": trips.listing(self.store.conn, access=self._access(request))}

    def albums(self, request):
        return {"albums": userdata.albums(self.store.conn, access=self._access(request))}

    def _album(self, album_id: int, acc: access.Access = access.OWNER, emptied: bool = False) -> dict:
        found = userdata.albums(self.store.conn, album_id, access=acc, emptied=emptied)
        if not found:
            raise ApiError("not_found", "没有这个相册", 404)
        return found[0]

    def _changing(self, request, photo_ids=()) -> tuple[int, access.Access]:
        """改相册之前：相册和照片都要看得到，看不到的和不存在的回同样的话。"""
        album_id, acc = request.path_params["id"], self._access(request)
        if not acc.is_owner:
            self._album(album_id, acc)
            acc.need_photos(self.store.conn, photo_ids)
        return album_id, acc

    def album(self, request):
        return self._album(request.path_params["id"], self._access(request))

    def create_album(self, request, data):
        only(data, "title", "photo_ids", "filters")
        filters, ids, acc = data.get("filters"), id_list(data, "photo_ids", required=False), self._access(request)
        if filters is not None:  # 与 GET /photos 的参数同名、同样检查
            if not isinstance(filters, dict):
                raise ApiError("invalid_request", "filters 应为一组筛选条件", details={"field": "filters"})
            text = lambda v: str(v).lower() if isinstance(v, bool) else str(v)
            filters = search.parse_filters(QueryParams([(k, text(x)) for k, v in filters.items() for x in (v if isinstance(v, list) else [v])]))
            found = search.count(self.store.conn, {"inside": filters}, access=acc)  # 条件有问题现在就报出来，并按自动相册展开口径计数
        if not acc.is_owner:
            # 家人看不到空相册：他们把一本相册里看得到的都移出后，它还在就是真空了，不在了就是里面还有藏着的，这样会说漏
            acc.need_photos(self.store.conn, ids)
            if filters is None and not ids:
                raise ApiError("invalid_request", "先选几张照片，再放进新相册", details={"field": "photo_ids"})
            if filters and not ids and "album_id" not in filters and not found:
                raise ApiError("invalid_request", "这些条件下还没有照片", details={"field": "filters"})
        return self._album(userdata.create_album(self.store, data.get("title"), ids, filters), acc), 201

    def update_album(self, request, data):
        if data.get("cover_photo_id") is not None:
            integer(data["cover_photo_id"], "cover_photo_id")
        album_id, acc = self._changing(request, [data["cover_photo_id"]] if data.get("cover_photo_id") is not None else [])
        if "description" in data:
            data["description"] = _description(data["description"])
        userdata.update_album(self.store, album_id, data, access=acc)
        return self._album(album_id, acc)

    def delete_album(self, request):
        userdata.delete_album(self.store, request.path_params["id"])

    def order_albums(self, request, data):
        userdata.order_albums(self.store, id_list(only(data, "album_ids"), "album_ids", required=False), access=self._access(request))
        return self.albums(request)

    def album_add(self, request, data):
        ids = id_list(only(data, "photo_ids"), "photo_ids")
        album_id, acc = self._changing(request, ids)
        added = userdata.add_to_album(self.store, album_id, ids)
        return dict(self._album(album_id, acc), added=added)

    def album_remove(self, request, data):
        ids = id_list(only(data, "photo_ids"), "photo_ids")
        album_id, acc = self._changing(request, ids)
        userdata.remove_from_album(self.store, album_id, ids)
        return self._album(album_id, acc, emptied=True)

    def album_move(self, request, data):
        only(data, "photo_ids", "before")
        ids, before = id_list(data, "photo_ids"), data.get("before")
        if before is not None:
            integer(before, "before")
        album_id, acc = self._changing(request, ids if before is None else [*ids, before])
        userdata.move_in_album(self.store, album_id, ids, before, access=acc)
        return self._album(album_id, acc)

    # ---------- 人物 ----------

    def people(self, request):
        return {"people": people.listing(self.store.conn, request.query_params.get("hidden") == "true", access=self._access(request))}

    def _person(self, person_id: int, acc: access.Access = access.OWNER) -> dict:
        found = people.listing(self.store.conn, only=person_id, access=acc)
        if not found:
            raise ApiError("not_found", "没有这个人物", 404)
        return found[0]

    def person(self, request):
        return self._person(request.path_params["id"], self._access(request))

    def person_together(self, request):
        raw = [v.strip() for v in request.query_params.getlist("with") if v.strip()]
        with_ids = []
        for v in raw:
            try:
                n = int(v)
            except ValueError:
                raise search.bad("with", "应为人物编号") from None
            if n <= 0 or n >= 2 ** 63:
                raise search.bad("with", "值超出范围")
            with_ids.append(n)
        return {"people": people.together(self.store.conn, request.path_params["id"], with_ids, access=self._access(request))}

    def update_person(self, request, data):
        acc = self._access(request)
        if "hidden" in only(data, "name", "hidden"):
            acc.need()
            boolean(data, "hidden")
        people.update(self.store, request.path_params["id"], data, access=acc)
        search.refresh_texts(self.store)
        return self._person(request.path_params["id"], acc)

    def merge_people(self, request, data):
        people.merge(self.store, request.path_params["id"], id_list(only(data, "person_ids"), "person_ids"))
        search.refresh_texts(self.store)
        return self._person(request.path_params["id"])

    def not_person(self, request, data):
        people.remove(self.store, request.path_params["id"], id_list(only(data, "photo_ids"), "photo_ids"))
        search.refresh_texts(self.store)
        return self._person(request.path_params["id"])

    async def person_face(self, request):
        pid = request.path_params["id"]
        inm = {t.strip().removeprefix("W/") for t in request.headers.get("if-none-match", "").split(",") if t.strip()}

        def load():
            acc = self._access(request)
            if inm:
                fid = people.face_id(self.store.conn, pid, access=acc)
                if fid is not None:
                    etag = f'"face-{pid}-{fid}"'
                    if etag in inm or "*" in inm:
                        return None, fid, True
            data, fid = people.face(self.store, pid, access=acc)
            return data, fid, False

        data, face_id, not_modified = await run_in_threadpool(load)
        etag = f'"face-{pid}-{face_id}"'
        fixed = request.query_params.get("v") == str(face_id)
        headers = {"ETag": etag, "Cache-Control": "private, max-age=31536000, immutable" if fixed else "private, no-cache"}
        if not_modified:
            return Response(status_code=304, headers=headers)
        return Response(data, media_type="image/jpeg", headers=headers)

    # ---------- 照片文件夹、扫描 ----------

    def folders(self, request):
        return {"folders": folders.listing(self.store.conn, access=self._access(request))}

    def _folder(self, folder_id: int) -> dict:
        return next(f for f in folders.listing(self.store.conn) if f["id"] == folder_id)

    def add_folder(self, request, data):
        only(data, "path", "name", "exclude")
        folder_id = folders.add(self.store, data.get("path"), data.get("name"), data.get("exclude") or [])
        self.indexer.trigger()
        return self._folder(folder_id), 201

    def update_folder(self, request, data):
        folders.update(self.store, request.path_params["id"], data)
        if set(data) - {"family_hidden"}:
            self.indexer.trigger()
        if "family_hidden" in data:
            copies.refresh(self.store)
            if changed_ids := geo.refresh(self.store)["ids"]:
                if len(changed_ids) <= 200:
                    for pid in changed_ids:
                        search.refresh_texts(self.store, pid)
                    search.refresh_vocab(self.store, places_only=True)
                else:
                    search.refresh_texts(self.store)
                trips.refresh(self.store)
            self.indexer.refresh_similar()
        return self._folder(request.path_params["id"])

    def check_folder(self, request, data):
        return folders.check_path(self.store, request.path_params["id"], only(data, "path").get("path"))

    def exclude_folder(self, request, data):
        folders.add_exclude(self.store, request.path_params["id"], only(data, "path").get("path"))
        self.indexer.trigger()
        return self._folder(request.path_params["id"])

    def remove_folder(self, request):
        if settings.load(self.store.conn).inbox_folder_id == request.path_params["id"]:
            settings.update(self.store, {"inbox_folder_id": None})  # 不清掉的话，重新添加这个文件夹时又会变回收件箱
        folders.remove(self.store, request.path_params["id"])
        search.refresh_vocab(self.store)

    def browse(self, request):
        return folders.browse(self.store, request.query_params.get("path"), request.query_params.get("parent") == "true")

    def folder_children(self, request):
        q = request.query_params
        return folders.children(self.store.conn, request.path_params["id"], q.get("dir") or "", q.get("media") or None, access=self._access(request))

    def compare_status(self, request):
        return self.comparer.status()

    def compare_start(self, request, data):
        only(data, "left", "right")
        return self.comparer.start(data.get("left"), data.get("right")), 202

    def compare_cancel(self, request, data):
        return self.comparer.cancel()

    def compare_items(self, request):
        q = request.query_params
        return self.comparer.items(q.get("group") or "", query_int(q, "offset", 0), query_int(q, "limit", 200))

    async def compare_csv(self, request):
        name, data = await run_in_threadpool(self.comparer.csv_bytes)
        return Response(data, media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": _attachment(name), "Cache-Control": "no-store"})

    def scan_status(self, request):
        return self.indexer.status()

    def start_scan(self, request, data):
        acc = self._access(request)
        if only(data, "accept_missing"):
            acc.need()  # 确认照片真的删了，只有主人能定
        self.indexer.trigger(id_list(data, "accept_missing", required=False))
        return self.indexer.status() if acc.is_owner else {}, 202  # 整理状态里有全库的张数和文件夹

    def stop_scan(self, request, data):
        self.indexer.halt()
        return self.indexer.status(), 202

    def scan_reports(self, request):
        return {"reports": scan_report.list_reports(self.store.conn)}

    def scan_report_detail(self, request):
        q = request.query_params
        return scan_report.get_report(
            self.store.conn,
            request.path_params["id"],
            change=q.get("change") or None,
            offset=query_int(q, "offset", 0),
            limit=query_int(q, "limit", 200),
        )

    def problems(self, request):
        rows = self.store.conn.execute(
            """SELECT e.photo_id, e.stage, e.attempts, e.message, e.updated_at, p.folder_id, f.rel_path FROM errors e
               JOIN photos p ON p.id=e.photo_id LEFT JOIN files f ON f.id=p.preview_file_id
               ORDER BY e.updated_at DESC, e.photo_id LIMIT ?""", (max(1, min(query_int(request.query_params, "limit", 100), 1000)),))
        total = self.store.conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0]
        return {"problems": [dict(r) for r in rows], "total": total}

    def retry(self, request, data):
        stage = only(data, "stage").get("stage")
        if stage is not None and stage not in (*(n for n, _ in FILE_STEPS), "large", "adjust", "people", "embed", "vision", small.STAGE):
            raise ApiError("invalid_request", "没有这个步骤", details={"field": "stage"})
        with self.store.tx() as c:
            n = c.execute("DELETE FROM errors WHERE ? IS NULL OR stage=?", (stage, stage)).rowcount
        self.indexer.trigger()
        return {"cleared": n}

    # ---------- 小视频 ----------

    def small_videos(self, request):
        return small.overview(self.store, self.indexer.small_status())

    def small_estimate(self, request):
        q = request.query_params
        measure = q.get("measure") == "true"
        return small.estimate(self.store, query_int(q, "folder_id", 0), q.get("dir") or "", measure, self.indexer.closing.is_set)

    def small_select(self, request, data):
        only(data, "folder_id", "dir")
        small.select(self.store, data.get("folder_id"), data.get("dir"))
        self.indexer.stop_small(set())
        return self.small_videos(request)

    def small_unselect(self, request, data):
        only(data, "folder_id", "dir")
        self.indexer.stop_small(small.unselect(self.store, data.get("folder_id"), data.get("dir")))
        return self.small_videos(request)

    def small_clear(self, request, data):
        self.indexer.stop_small()
        small.clear(self.store)
        return self.small_videos(request)

    # ---------- 设置 ----------

    def get_settings(self, request):
        return settings.public(settings.load(self.store.conn))

    def update_settings(self, request, data):
        s = settings.update(self.store, data)
        if "tuck_screenshots" in data:
            trips.refresh(self.store)
        self.indexer.settings_changed(data)
        return settings.public(s)

    def test_vision(self, request, data):
        s = settings.load(self.store.conn)
        if not s.vision_base_url:
            raise ApiError("invalid_setting", "还没有填写模型服务地址", details={"setting": "vision_base_url"})
        model = only(data, "model").get("model")
        if model is not None and not (isinstance(model, str) and model.strip()):
            raise ApiError("invalid_request", "model 应为模型名称", details={"field": "model"})
        try:
            if model:
                s.vision_model = model.strip()
                vision.try_out(s)
                return {"models": [s.vision_model]}
            return {"models": vision.list_models(s)}
        except vision.ModelError as exc:
            raise ApiError("model_unreachable", f"模型服务不能用：{exc}", 502, {"reason": exc.reason}) from exc

    def test_adjust(self, request, data):
        s = settings.with_adjust(settings.load(self.store.conn), only(data, "adjust_url", "adjust_key"))
        if not s.adjust_url:
            raise ApiError("invalid_setting", "还没有填写修图服务地址", details={"setting": "adjust_url"})
        try:
            return adjust.service_status(s)
        except adjust.Unavailable as exc:
            raise ApiError("adjust_unreachable", f"修图服务不能用：{exc}", 502, {"reason": exc.reason, "host": exc.host}) from exc

    def get_rules(self, request):
        return {"rules": clock.load_rules(self.store.conn)}

    def put_rules(self, request, data):
        rules = clock.save_rules(self.store, only(data, "rules").get("rules"))
        self.indexer.trigger()
        return {"rules": rules}

    def backups(self, request):
        return {
            "folder": str(self.store.cfg.backup_dir),
            "backups": [{"name": p.name, "size": p.stat().st_size} for p in reversed(userdata.backups(self.store.cfg))],
            "last_restore": self.last_restore,
        }

    def make_backup(self, request, data):
        return {"name": userdata.backup(self.store.cfg).name}, 201

    def restore_backup(self, request, data):
        name = only(data, "name").get("name")
        pending = userdata.queue_restore(self.store.cfg, name)
        bg = BackgroundTask(self.request_restart) if self.request_restart else None
        return JSONResponse(pending, status_code=202, background=bg)

    def check_updates(self, request, data):
        only(data)
        return updates.check()

    async def export_archive(self, request):
        return StreamingResponse(
            export.stream_zip(self.store),
            media_type="application/zip",
            headers={"Content-Disposition": _attachment(export.filename()), "Cache-Control": "no-store"},
        )


def token_name(value) -> str:
    name = value.strip() if isinstance(value, str) else ""
    if not 1 <= len(name) <= 100:
        raise ApiError("invalid_request", "名称应为 1~100 个字", details={"field": "name"})
    return name


def _apply_taken_at(c, updates: list[tuple[int, str | None]]) -> None:
    """把手动修改的拍摄时间同步到 photos 表；值为 None 时换回自动得出的时间。"""
    set_rows = [(at, pid) for pid, at in updates if at is not None]
    clear_rows = [(pid,) for pid, at in updates if at is None]
    if set_rows:
        c.executemany("UPDATE photos SET taken_at=?, taken_src='manual' WHERE id=?", set_rows)
    if clear_rows:
        # 撤销：换回自动得出的时间；还没读到拍摄参数的，稍后整理时会更新
        c.executemany("""UPDATE photos SET (taken_at, taken_src)=(SELECT COALESCE(MAX(auto_at), photos.taken_at), COALESCE(MAX(auto_src), 'file')
                         FROM meta WHERE photo_id=photos.id) WHERE id=? AND taken_src='manual'""", clear_rows)


def _date_only(value) -> tuple[int, int, int]:
    m = re.fullmatch(r"(\d{4})-(\d\d)-(\d\d)", value) if isinstance(value, str) else None
    try:
        d = clock.datetime(int(m[1]), int(m[2]), int(m[3]))
        return d.year, d.month, d.day
    except (TypeError, ValueError):
        raise ApiError("invalid_request", "date 应为日期，如 1998-07-01", details={"field": "date"}) from None


def _before_items(value) -> list[dict]:
    if not isinstance(value, list) or not value or len(value) > MAX_IDS * 5:
        raise ApiError("invalid_request", "before 应为非空列表", details={"field": "before"})
    out, seen = [], set()
    for item in value:
        if not isinstance(item, dict):
            raise ApiError("invalid_request", "before 里的每一项都应为对象", details={"field": "before"})
        only(item, "photo_id", "taken_at", "place")
        pid = integer(item.get("photo_id"), "photo_id")
        if pid in seen:
            raise ApiError("invalid_request", f"before 里有重复的照片编号：{pid}", details={"field": "before"})
        seen.add(pid)
        if "taken_at" not in item and "place" not in item:
            raise ApiError("invalid_request", "before 里的每一项至少要有 taken_at 或 place", details={"field": "before"})
        entry: dict = {"photo_id": pid}
        if "taken_at" in item:
            entry["taken_at"] = _taken_at(item["taken_at"])
        if "place" in item:
            entry["place"] = _place(item["place"])
        out.append(entry)
    return out


def _manual_values(c, ids: list[int]) -> tuple[dict[int, str], dict[int, str]]:
    """读取这批照片已有的手动时间和地点（只读目标编号，不扫全表）。"""
    taken, place = {}, {}
    for i in range(0, len(ids), 900):
        chunk = ids[i:i + 900]
        marks = ",".join("?" * len(chunk))
        for pid, t_val, p_val in c.execute(
            f"""SELECT l.photo_id, k.taken_at, k.place FROM u.marks k JOIN u.links l ON l.mark_id=k.id
                WHERE l.photo_id IN ({marks}) AND (k.taken_at IS NOT NULL OR k.place IS NOT NULL) ORDER BY k.id DESC""",
            chunk,
        ):
            if t_val is not None:
                taken[pid] = t_val
            if p_val is not None:
                place[pid] = p_val
    return taken, place


def _taken_at(value) -> str | None:
    if value is None:
        return None
    m = re.fullmatch(r"(\d{4})-(\d\d)-(\d\d)(?:T(\d\d):(\d\d)(?::(\d\d))?)?", value) if isinstance(value, str) else None
    try:
        return clock.datetime(*(int(x or 0) for x in m.groups())).isoformat()
    except (AttributeError, ValueError):
        raise ApiError("invalid_request", "taken_at 应为当地时间，如 2024-05-01T18:30:00", details={"field": "taken_at"}) from None


def _place(value) -> str | None:
    if value is None:
        return None
    bad = ApiError("invalid_request", "place 应包含 lat 和 lon，或 country / province / city", details={"field": "place"})
    if not isinstance(value, dict) or set(value) - {"lat", "lon", *geo.LEVELS}:
        raise bad
    out = {}
    for key in geo.LEVELS:
        if value.get(key) is not None:
            if not isinstance(value[key], str) or not 1 <= len(value[key].strip()) <= 100:
                raise bad
            out[key] = value[key].strip()
    lat, lon = value.get("lat"), value.get("lon")
    if (lat is None) != (lon is None):
        raise bad
    if lat is not None:
        if any(type(x) not in (int, float) for x in (lat, lon)) or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise bad
        out.update(lat=float(lat), lon=float(lon))
    if not out:
        raise bad
    return userdata.place_json(out)


def _description(value) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 5000:
        raise ApiError("invalid_request", "description 应为 5000 字以内的文字", details={"field": "description"})
    return value.strip() or None


def _sync_and_close(f) -> None:
    f.flush()
    os.fsync(f.fileno())
    f.close()


def _attachment(name: str) -> str:
    """生成下载响应头：非 ASCII 或特殊字符同时提供 ASCII 兜底和 UTF-8 文件名。"""
    clean = name.replace("\r", "").replace("\n", "")
    if re.fullmatch(r"[A-Za-z0-9._-]+", clean):
        return f'attachment; filename="{clean}"'
    stem, dot, ext = clean.rpartition(".")
    if not dot:
        stem, ext = clean, ""
    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("_") or "photo"
    safe_ext = re.sub(r"[^A-Za-z0-9]+", "", ext)
    fallback = f"{safe_stem}.{safe_ext}" if safe_ext else safe_stem
    return f'attachment; filename="{fallback}"; filename*=UTF-8\'\'{quote(clean, safe="-_.~")}'


def _without(query, names):
    from starlette.datastructures import QueryParams
    return QueryParams([(k, v) for k, v in query.multi_items() if k not in names])


def _language(request) -> None:
    """地名用哪种文字：看请求头里排第一的语言，没写按中文。只在这一次请求里有效。"""
    first = request.headers.get("accept-language", "").strip().lower()
    places.language.set("zh" if not first or first.startswith(("zh", "*")) else "en")


def routes(store, indexer, checker: auth.Auth, *, last_restore: dict | None = None, request_restart=None) -> list[Route]:
    v = Views(store, indexer, checker, last_restore=last_restore, request_restart=request_restart)

    def read(fn):
        async def endpoint(request):
            _language(request)
            return _reply(await run_in_threadpool(fn, request))
        return endpoint

    def write(fn):
        async def endpoint(request):
            data = await body(request)
            _language(request)
            return _reply(await run_in_threadpool(fn, request, data))
        return endpoint

    def public(endpoint):
        return ("public", endpoint)

    def family(endpoint, *needs):
        """家人也能用；needs 是要有的权限，有其中一项就放行（改什么要哪一项，接口里再细分）。"""
        return ("family", endpoint, needs)

    def guard(spec):
        level, endpoint, *rest = spec if isinstance(spec, tuple) else ("owner", spec)
        if level == "public":
            async def allow_public(request):
                return await endpoint(request)
            allow_public.access_level = "public"
            return allow_public
        if level == "family":
            needs = rest[0]

            async def allow_family(request):
                if getattr(request.state, "session", {}).get("role") not in ("owner", "family"):
                    raise ApiError("forbidden", "没有权限进行这项操作", 403)
                if needs:
                    (await run_in_threadpool(v._access, request)).need(*needs)
                try:
                    return await endpoint(request)
                except ApiError as exc:
                    if request.state.session["role"] != "owner":
                        exc.details.pop("path", None)  # 服务器上的完整路径只给主人看
                    raise
            allow_family.access_level, allow_family.needs = "family", needs
            return allow_family

        async def owner_only(request):
            if getattr(request.state, "session", {}).get("role") != "owner":
                raise ApiError("forbidden", "没有权限进行这项操作", 403)
            return await endpoint(request)

        owner_only.access_level = "owner"
        return owner_only

    def table(path, **methods):
        return [Route(path, guard(spec), methods=[m]) for m, spec in methods.items()]

    # 路由表：每个接口默认只允许主人（owner）；家人能用的必须显式标 family(...)，要主人开放才能用的再写上哪项权限，公开接口标 public(...)
    return [
        *table("/health", GET=public(v.health)),
        *table("/session", GET=public(v.session), POST=public(v.login), DELETE=family(v.logout)),
        *table("/password", PUT=v.change_password),
        *(table("/roles", GET=read(v.list_roles), POST=write(v.save_role)) +
          table("/roles/{id:int}", PATCH=write(v.save_role), DELETE=read(v.delete_role)) if checker.mode == "password" else []),
        *table("/tokens", GET=read(v.list_tokens), POST=write(v.create_token)),
        *table("/tokens/{id:int}", DELETE=read(v.delete_token)),
        *table("/library", GET=family(read(v.library))),
        *table("/photos", GET=family(read(v.photos))),
        *table("/photos/timeline", GET=family(read(v.timeline))),
        *table("/photos/highlights", GET=family(read(v.highlights))),
        *table("/photos/memories", GET=family(read(v.memories))),
        *table("/photos/facets", GET=family(read(v.facets))),
        *table("/photos/understand", GET=family(read(v.understand))),
        *table("/photos/map", GET=family(read(v.map))),
        *table("/places", GET=family(read(v.places), "info")),
        *table("/photos/download", GET=family(v.photos_download, "download")),
        *table("/photos/star", POST=family(write(v.star), "star")),
        *table("/photos/correct", POST=family(write(v.correct_photos), "info")),
        *table("/photos/tuck", POST=write(v.tuck)),
        *table("/photos/{id:int}", GET=family(read(v.photo)), PATCH=family(write(v.update_photo), "info", "star")),
        *table("/photos/{id:int}/clock", GET=read(v.clock_scopes), POST=write(v.fix_clock)),
        *table("/photos/{id:int}/small", GET=family(v.image("small"))),
        *table("/photos/{id:int}/thumb", GET=family(v.image("thumb"))),
        *table("/photos/{id:int}/preview", GET=family(v.image("preview"))),
        *table("/photos/{id:int}/large", GET=family(v.image("large"))),
        *table("/photos/{id:int}/video", GET=family(v.photo_video)),
        *table("/photos/{id:int}/adjusted", GET=family(v.photo_adjusted, "download")),
        *table("/files/{id:int}/original", GET=family(v.file_original, "download")),
        *table("/files/{id:int}/edited", GET=family(v.file_edited, "download")),
        *table("/files/lookup", POST=family(write(v.lookup_files), "upload")),
        *table("/uploads", PUT=family(v.upload, "upload")),
        *table("/files/{id:int}/edit", GET=read(v.get_edit)),
        *table("/edits/changes", GET=read(v.edit_changes)),
        *table("/edits/import", POST=write(v.import_edits)),
        *table("/edits/{fingerprint:str}", PUT=write(v.put_edit), DELETE=write(v.delete_edit)),
        *table("/edits/{fingerprint:str}/render", PUT=v.put_render),
        *table("/edits/{fingerprint:str}/snapshots", GET=read(v.list_edit_snapshots), POST=write(v.add_edit_snapshot)),
        *table("/edits/{fingerprint:str}/snapshots/{snapshot_id:int}", GET=read(v.get_edit_snapshot)),
        *table("/trips", GET=family(read(v.trips))),
        *table("/albums", GET=family(read(v.albums)), POST=family(write(v.create_album), "albums")),
        *table("/albums/order", PUT=family(write(v.order_albums), "albums")),
        *table("/albums/{id:int}", GET=family(read(v.album)), PATCH=family(write(v.update_album), "albums"), DELETE=read(v.delete_album)),
        *table("/albums/{id:int}/photos", POST=family(write(v.album_add), "albums")),
        *table("/albums/{id:int}/photos/remove", POST=family(write(v.album_remove), "albums")),
        *table("/albums/{id:int}/photos/move", POST=family(write(v.album_move), "albums")),
        *table("/albums/{id:int}/shares", POST=write(v.create_share)),
        *table("/shares", GET=read(v.list_shares)),
        *table("/shares/{id:int}", DELETE=read(v.delete_share)),
        *table("/shared/{token:str}", GET=public(read(v.shared_info))),
        *table("/shared/{token:str}/photos", GET=public(read(v.shared_photos))),
        *table("/shared/{token:str}/photos/{id:int}/small", GET=public(v.shared_image("small"))),
        *table("/shared/{token:str}/photos/{id:int}/thumb", GET=public(v.shared_image("thumb"))),
        *table("/shared/{token:str}/photos/{id:int}/preview", GET=public(v.shared_image("preview"))),
        *table("/shared/{token:str}/photos/{id:int}/video", GET=public(v.shared_video)),
        *table("/shared/{token:str}/files/{id:int}", GET=public(v.shared_file)),
        *table("/folders", GET=family(read(v.folders)), POST=write(v.add_folder)),
        *table("/folders/browse", GET=read(v.browse)),
        *table("/folders/compare", GET=read(v.compare_status), POST=write(v.compare_start)),
        *table("/folders/compare/cancel", POST=write(v.compare_cancel)),
        *table("/folders/compare/items", GET=read(v.compare_items)),
        *table("/folders/compare/csv", GET=v.compare_csv),
        *table("/folders/{id:int}", PATCH=write(v.update_folder), DELETE=read(v.remove_folder)),
        *table("/folders/{id:int}/children", GET=family(read(v.folder_children))),
        *table("/folders/{id:int}/check", POST=write(v.check_folder)),
        *table("/folders/{id:int}/exclude", POST=write(v.exclude_folder)),
        *table("/scan", GET=read(v.scan_status), POST=family(write(v.start_scan), "upload")),
        *table("/scan/stop", POST=write(v.stop_scan)),
        *table("/scan/reports", GET=read(v.scan_reports)),
        *table("/scan/reports/{id:int}", GET=read(v.scan_report_detail)),
        *table("/copies", GET=read(v.copies)),
        *table("/people", GET=family(read(v.people))),
        *table("/people/{id:int}", GET=family(read(v.person)), PATCH=family(write(v.update_person), "info")),
        *table("/people/{id:int}/together", GET=family(read(v.person_together))),
        *table("/people/{id:int}/merge", POST=write(v.merge_people)),
        *table("/people/{id:int}/remove", POST=write(v.not_person)),
        *table("/people/{id:int}/face", GET=family(v.person_face)),
        *table("/problems", GET=read(v.problems)),
        *table("/problems/retry", POST=write(v.retry)),
        *table("/small-videos", GET=read(v.small_videos)),
        *table("/small-videos/estimate", GET=read(v.small_estimate)),
        *table("/small-videos/folders", POST=write(v.small_select)),
        *table("/small-videos/folders/remove", POST=write(v.small_unselect)),
        *table("/small-videos/clear", POST=write(v.small_clear)),
        *table("/settings", GET=read(v.get_settings), PATCH=write(v.update_settings)),
        *table("/settings/vision/test", POST=write(v.test_vision)),
        *table("/settings/adjust/test", POST=write(v.test_adjust)),
        *table("/clock-rules", GET=read(v.get_rules), PUT=write(v.put_rules)),
        *table("/backups", GET=read(v.backups), POST=write(v.make_backup)),
        *table("/backups/restore", POST=write(v.restore_backup)),
        *table("/backups/export", GET=v.export_archive),
        *table("/updates/check", POST=write(v.check_updates)),
    ]


def _reply(result) -> Response:
    if isinstance(result, Response):
        return result
    if result is None:
        return Response(status_code=204)
    value, status = result if isinstance(result, tuple) else (result, 200)
    return JSONResponse(value, status_code=status)
