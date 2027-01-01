"""给 AI 助手用的只读查询服务（MCP，streamable HTTP），与网页接口走同一套检索和同一道登录检查。"""
import json
import logging
from contextlib import asynccontextmanager
from typing import Literal

from mcp.server.mcpserver import Image, MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from . import embed, geo, preview, search, settings, vocab
from .api import Views
from .errors import ApiError

log = logging.getLogger(__name__)

Scene = Literal[tuple(vocab.SCENE)]
Lighting = Literal[tuple(vocab.LIGHTING)]
Trait = Literal[tuple(vocab.TRAITS)]
ColorMood = Literal[tuple(vocab.COLOR_MOOD)]
People = Literal[tuple(vocab.PEOPLE)]
TimeOfDay = Literal[tuple(vocab.TIME_OF_DAY)]
Weather = Literal[tuple(vocab.WEATHER)]
PlaceSource = Literal[geo.SOURCES]

INSTRUCTIONS = """用户的个人照片和视频库，只能查询，不能修改。
- 每条记录（id）可能是照片（可含 RAW、相机 JPEG 等）或视频（video 非空，video.duration 为时长秒数）。
- 描述和标签（description、scene、lighting、traits、aesthetic 等）由视觉模型看图得出，可能有误，选好后用 get_photo 看大图确认；没有开启视觉模型时这些都为空。
- 拍摄参数来自文件。taken.inferred 为 true 表示时间是推测或校正过的，taken.source 说明依据。
- place.source：gps 是文件自带；nearby 借用相近时间另一条记录的位置；model 是模型推测，可能只到省或国家，会有错；manual 是用户填写。没有地点表示不知道，不代表不在某地。
- 截图和证件单据默认收起，search_photos 默认不包含它们；找截图、病历、合同或小票时传 tucked="only" 或 "all"（传了 text 或 semantic 时也会包含）。
- 先用条件缩小范围，看返回的小样图（黄色编号就是 id），再用 get_photo 确认。"""


def build(store, indexer):
    views = Views(store, indexer, None)
    server = MCPServer(name="pinejay", instructions=INSTRUCTIONS)
    dump = lambda value: json.dumps(value, ensure_ascii=False)

    def respond(run, sheet: bool):
        try:
            result = run(store.conn)
        except ApiError as exc:
            return [dump({"error": {"code": exc.code, "message": exc.message}})]
        ids = [p["id"] for p in result["photos"]]
        for p in result["photos"]:
            del p["small_url"], p["thumb_url"], p["preview_url"], p["large_url"]
            if p.get("video"):
                p["video"] = {k: v for k, v in p["video"].items() if k not in ("parts", "original")}
        out = [dump(result)]
        if sheet and ids:
            out.append(Image(data=search.contact_sheet(store, ids), format="jpeg"))
        return out

    @server.tool(structured_output=False)
    def search_photos(
        text: str | None = None,
        semantic: str | None = None,
        exclude_text: str | None = None,
        scene: list[Scene] | None = None,
        lighting: list[Lighting] | None = None,
        traits: list[Trait] | None = None,
        color_mood: list[ColorMood] | None = None,
        people: list[People] | None = None,
        time_of_day: list[TimeOfDay] | None = None,
        weather: list[Weather] | None = None,
        hide_defects: bool | None = None,
        starred: bool | None = None,
        album_id: int | None = None,
        camera: str | None = None,
        lens: str | None = None,
        formats: list[str] | None = None,
        has_raw: bool | None = None,
        media: Literal["photo", "video"] | None = None,
        tucked: Literal["hide", "only", "all"] | None = None,
        place: str | None = None,
        place_source: list[PlaceSource] | None = None,
        iso_min: int | None = None,
        iso_max: int | None = None,
        focal_min: float | None = None,
        focal_max: float | None = None,
        aperture_max: float | None = None,
        shutter_min: float | None = None,
        shutter_max: float | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        added_since: str | None = None,
        min_aesthetic: int | None = None,
        sort: Literal["newest", "oldest", "added", "best"] = "newest",
        limit: int = 20,
        cursor: str | None = None,
        contact_sheet: bool = True,
    ):
        """检索照片，所有条件取交集。
        text：关键词，空格分隔，每个词都要出现在描述、标签、相机、镜头、目录、文件名或地点中。exclude_text：排除含这些词的。
        semantic：一句话描述想要的画面，按相似程度排序（需要用户开启该功能），给了它就忽略 sort；不够像的不返回，张数在 less_similar。
        scene/lighting/traits/color_mood：列表内每一项都要具备。people/time_of_day/weather/place_source：命中任一项即可。
        camera/lens：完整名称，见 library_overview；只记得一部分时写进 text。
        place：国家、省或市名，空格分隔需全部命中。focal_*：等效焦距 mm；shutter_*：秒；日期写 YYYY-MM-DD。
        tucked：截图和证件默认收起（hide），只看这些传 only，和照片一起查传 all（传了 text 或 semantic 时默认 all）。
        sort：newest/oldest 按拍摄时间，added 最近新增在前，best 美观分高的在前。
        limit 最多 60；翻页时把上次返回的 next_cursor 传给 cursor。"""
        given = {"q": text, "exclude": exclude_text, "scene": scene, "lighting": lighting, "traits": traits, "color_mood": color_mood,
                 "people": people, "time_of_day": time_of_day, "weather": weather, "hide_defects": hide_defects, "starred": starred,
                 "album_id": album_id, "camera": camera, "lens": lens, "formats": formats, "has_raw": has_raw, "media": media, "tucked": tucked, "place": place,
                 "place_source": place_source, "iso_min": iso_min, "iso_max": iso_max, "focal_min": focal_min, "focal_max": focal_max,
                 "aperture_max": aperture_max, "shutter_min": shutter_min, "shutter_max": shutter_max, "date_from": date_from,
                 "date_to": date_to, "added_since": added_since, "min_aesthetic": min_aesthetic}
        filters = {k: v for k, v in given.items() if v not in (None, "", [])}
        limit = max(1, min(limit, 60))
        if semantic:
            def ranked(conn):
                rank, enough = views.ranker(conn, semantic, None)
                return search.ranked_page(conn, filters, rank, cursor, limit, enough, pin=semantic)
            return respond(ranked, contact_sheet)
        return respond(lambda conn: search.page(conn, filters, sort, cursor, limit), contact_sheet)

    @server.tool(structured_output=False)
    def similar_photos(photo_id: int, limit: int = 20, contact_sheet: bool = True):
        """找与某张照片画面相似的照片（需要用户开启“用一句话找图”）。"""
        return respond(lambda conn: search.ranked_page(conn, {}, views.ranker(conn, None, photo_id)[0], None, max(1, min(limit, 60))),
                       contact_sheet)

    @server.tool(structured_output=False)
    def get_photo(photo_id: int, include_image: bool = True):
        """一张照片的完整信息：文件位置、拍摄参数、时间和地点的来源、描述与标签，并附预览大图。"""
        try:
            detail = search.detail(store.conn, photo_id)
            found = search.read_image(store, photo_id, "preview")
        except ApiError as exc:
            return [dump({"error": {"code": exc.code, "message": exc.message}})]
        out = [dump(detail)]
        if include_image and found is not None:
            mime, data = found
            out.append(Image(data=preview.to_jpeg(data) if mime != "image/jpeg" else data, format="jpeg"))
        return out

    @server.tool(structured_output=False)
    def library_overview():
        """照片库概况：总数、整理进度、相机、镜头、年份、地点、各标签的照片数。检索前先看这里。"""
        conn = store.conn
        return dump({"scan": indexer.status(), "semantic_search": settings.load(conn).semantic_enabled and embed.installed(),
                     **search.facets(conn)})

    # Host、Origin 和登录在 app.Gate 里已经统一检查过
    inner = server.streamable_http_app(streamable_http_path="/mcp", stateless_http=True, json_response=True,
                                       transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))

    class Endpoint:
        async def __call__(self, scope, receive, send):
            await inner(scope, receive, send)

    @asynccontextmanager
    async def lifespan():
        async with server.session_manager.run():
            yield

    return Endpoint(), lifespan
