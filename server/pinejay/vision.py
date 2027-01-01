"""让视觉模型看预览图，写出描述和标签。默认关闭；任何兼容 OpenAI 接口的服务都能用。"""
import base64
import io
import json
import logging
import ssl
import urllib.error
import urllib.request
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from PIL import Image

from . import settings, vocab
from .store import clear_error, join_tags, now, record_error, retryable

log = logging.getLogger(__name__)

SEND_EDGE = 1280  # 再大也不会看得更准，只是更慢


class ModelError(RuntimeError):
    """模型服务给不出可用的回答。reason 供界面说明原因。"""

    def __init__(self, message: str, reason: str = "rejected"):
        super().__init__(message)
        self.reason = reason


class ModelUnavailable(ModelError):
    """模型服务连不上、正忙或限流：不算照片的错，过一会儿再试。"""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # 照片只发给用户填写的地址，不跟着跳转去别处


def request(s, method: str, path: str, body: dict | None = None, timeout: float | None = None) -> dict:
    headers = {"Content-Type": "application/json"}
    if s.vision_api_key:
        headers["Authorization"] = f"Bearer {s.vision_api_key}"
    req = urllib.request.Request(f"{s.vision_base_url}{path}", method=method, headers=headers,
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=timeout or s.vision_timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as exc:
        detail = exc.read(2000).decode("utf-8", "replace")[:300]
        kind = ModelUnavailable if exc.code in (401, 403, 409, 429) or exc.code >= 500 else ModelError
        reason = "refused" if exc.code in (401, 403) else "not_found" if exc.code == 404 else "busy" if kind is ModelUnavailable else "rejected"
        raise kind(f"HTTP {exc.code}: {detail}", reason) from exc
    except (urllib.error.URLError, OSError) as exc:
        cause = getattr(exc, "reason", exc)
        reason = "certificate" if isinstance(cause, ssl.SSLCertVerificationError) else "timeout" if isinstance(cause, TimeoutError) else "no_answer"
        raise ModelUnavailable(str(exc), reason) from exc
    except ValueError as exc:  # 填成了网页之类的地址，回来的不是 JSON
        raise ModelError("回答的不是模型服务的格式", "not_found") from exc


def list_models(s) -> list[str]:
    data = request(s, "GET", "/models", timeout=15)
    found = data.get("data") if isinstance(data, dict) else None
    return [m["id"] for m in found or [] if isinstance(m, dict) and m.get("id")]


def try_out(s) -> None:
    """拿一张纯色小图试一次，确认这个模型在、并且能收图片。不用用户的照片。"""
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (90, 140, 200)).save(buf, "JPEG")
    picture = {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()}}
    try:
        chat(s, [{"role": "user", "content": [picture, {"type": "text", "text": "这是什么颜色？只回答颜色。"}]}], 0, 16)
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise ModelError("回答的不是模型服务的格式", "not_found") from exc


def image_part(source) -> dict:
    with Image.open(io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source) as im:
        im.thumbnail((SEND_EDGE, SEND_EDGE), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        im.convert("RGB").save(buf, "JPEG", quality=85)
    return {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()}}


def chat(s, messages: list, temperature: float, max_tokens: int) -> str:
    # 额外请求参数由用户填写（如关闭某些模型的思考），放在最后覆盖默认值
    body = {"model": s.vision_model, "temperature": temperature, "max_tokens": max_tokens, "messages": messages, **s.vision_extra_body}
    return request(s, "POST", "/chat/completions", body)["choices"][0]["message"].get("content") or ""


def meta_line(m) -> str | None:
    parts = []
    if m["taken_src"] in ("camera", "clock", "zone", "manual"):
        parts.append(m["taken_at"].replace("T", " ")[:16])
    if cam := " ".join(x for x in (m["make"], m["model"]) if x):
        parts.append(cam)
    if m["focal35_mm"]:
        parts.append(f"等效焦距 {m['focal35_mm']:.0f}mm")
    if m["fnumber"]:
        parts.append(f"f/{m['fnumber']:g}")
    if m["iso"]:
        parts.append(f"ISO {m['iso']}")
    return "，".join(parts) or None


STRICT_SYSTEM = "你是照片标注程序。直接输出一个 JSON 对象，不要输出思考过程、分析或任何解释文字。"
# 模型偶尔先写长段思考，把额度耗尽而没有输出 JSON；第二次带上严格的系统提示并放宽额度
ATTEMPTS = ((0.2, 1500, False), (0.3, 4096, True))


def annotate(s, image_path, meta) -> tuple[dict, str]:
    content = [image_part(image_path), {"type": "text", "text": vocab.build_prompt(meta_line(meta))}]
    last = None
    for temperature, max_tokens, strict in ATTEMPTS:
        messages = ([{"role": "system", "content": STRICT_SYSTEM}] if strict else []) + [{"role": "user", "content": content}]
        text = chat(s, messages, temperature, max_tokens)
        try:
            return vocab.normalize(vocab.extract_json(text)), text
        except vocab.ParseError as exc:
            last = exc
    raise last


LISTS = ("keywords", "subjects", "scene", "lighting", "color_mood", "colors", "traits", "defects")
SCALARS = ("description", "people", "faces_identifiable", "sensitive_text", "time_of_day", "weather", "aesthetic")


def save(c, content_id: int, v: dict, raw: str, model: str) -> None:
    words = [v["description"], *(x for k in LISTS if k != "defects" for x in v[k]), v["time_of_day"], v["weather"]]
    row = {"content_id": content_id, "model": model, "prompt_ver": vocab.PROMPT_VER, "created_at": now(), "raw": raw,
           "search_text": " ".join(w for w in words if w), **{k: v[k] for k in SCALARS}, **{k: join_tags(v[k]) for k in LISTS}}
    c.execute(f"INSERT OR REPLACE INTO vision({', '.join(row)}) VALUES({','.join('?' * len(row))})", list(row.values()))


# 没看过的优先于旧版提示词的结果
PENDING_WHERE = f"""FROM photos p JOIN contents c ON c.id=p.content_id LEFT JOIN meta m ON m.photo_id=p.id
              LEFT JOIN vision v ON v.content_id=c.id
              WHERE c.preview_edge IS NOT NULL AND (v.content_id IS NULL OR v.prompt_ver<>'{vocab.PROMPT_VER}')
                AND {retryable('vision')}"""


def pending_count(conn) -> int:
    return conn.execute(f"SELECT COUNT(DISTINCT c.id) {PENDING_WHERE}", {"since": "9"}).fetchone()[0]


def stopped(ctx, s) -> bool:
    """s 是开始时的设置。中途暂停、关掉、收回同意或换了服务的，剩下的照片不再发出去。"""
    latest = settings.load(ctx.store.conn)
    return (ctx.stopped() or latest.analysis_paused or not latest.vision_ready
            or (latest.vision_base_url, latest.vision_model) != (s.vision_base_url, s.vision_model))


def run(ctx, limit: int) -> int:
    """看一批照片。模型连不上时抛 ModelUnavailable，已看完的保留。"""
    conn, s = ctx.store.conn, settings.load(ctx.store.conn)
    if not s.vision_ready:
        return 0
    todo = conn.execute(f"""SELECT p.id, p.taken_at, p.taken_src, c.id AS content_id, c.fingerprint, m.make, m.model, m.focal35_mm,
                            m.fnumber, m.iso {PENDING_WHERE} GROUP BY c.id
                            ORDER BY v.content_id IS NOT NULL, p.taken_at DESC, p.id DESC LIMIT :limit""",
                        {"since": ctx.since, "limit": limit}).fetchall()
    unavailable, done, queue, updated_cids = None, 0, list(reversed(todo)), []
    try:
        with ThreadPoolExecutor(s.vision_concurrency) as ex:
            running = {}
            while running or (queue and not (unavailable or stopped(ctx, s))):
                while queue and len(running) < s.vision_concurrency and not (unavailable or stopped(ctx, s)):
                    r = queue.pop()
                    found = ctx.store.read_preview(r["fingerprint"], "preview")
                    if found is None:
                        with ctx.store.tx() as c:
                            record_error(c, r["id"], "vision", "找不到这张照片的预览图")
                        done += 1
                        continue
                    running[ex.submit(annotate, s, found[1], r)] = r
                finished, _ = wait(running, timeout=5, return_when=FIRST_COMPLETED)
                for fut in finished:
                    r = running.pop(fut)
                    exc = fut.exception()
                    if isinstance(exc, ModelUnavailable):
                        unavailable = exc
                        continue
                    with ctx.store.tx() as c:
                        if exc:
                            record_error(c, r["id"], "vision", f"{type(exc).__name__}: {exc}")
                        else:
                            save(c, r["content_id"], *fut.result(), s.vision_model)
                            clear_error(c, r["id"], "vision")
                            updated_cids.append(r["content_id"])
                    done += 1
    finally:
        if updated_cids:
            from . import tuck
            tuck.refresh(ctx.store, content_ids=updated_cids)
    if unavailable:
        raise unavailable
    return done
