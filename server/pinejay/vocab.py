"""视觉标注的固定词表、提示词和输出规范化。改动词表或提示词时同步提升 PROMPT_VER。"""
import json
import re

PROMPT_VER = "p1"

SCENE = ["人像", "合影", "儿童", "宠物", "野生动物", "风光", "山景", "海边", "城市街景", "建筑", "室内", "夜景",
         "美食", "静物", "微距", "花卉植物", "交通工具", "运动", "演出活动", "旅行", "天空云彩", "水景", "雪景",
         "航拍", "文档截图", "其他"]
PEOPLE = ["0", "1", "2-5", "6+"]
TIME_OF_DAY = ["白天", "日出日落", "蓝调时刻", "夜晚", "无法判断"]
WEATHER = ["晴", "多云", "阴", "雨", "雪", "雾霾", "室内", "无法判断"]
LIGHTING = ["顺光", "侧光", "逆光", "剪影", "柔光", "硬光", "混合光源", "室内人工光", "霓虹灯", "闪光灯", "暗光"]
COLOR_MOOD = ["暖调", "冷调", "中性", "高饱和", "低饱和", "黑白"]
TRAITS = ["大光比", "高光细节", "暗部细节", "天空渐变", "肤色", "混合色温", "高饱和色块", "细密重复纹理", "毛发细节",
          "植物叶片细节", "建筑直线", "水面反射", "金属玻璃反光", "星空", "灯光点光源", "浅景深虚化", "长曝光",
          "运动模糊", "雾气朦胧", "低对比", "文字标志"]
DEFECTS = ["失焦模糊", "抖动模糊", "严重过暗", "严重过曝", "画面倾斜", "误拍", "遮挡"]

VOCAB = {"scene": SCENE, "people": PEOPLE, "time_of_day": TIME_OF_DAY, "weather": WEATHER, "lighting": LIGHTING,
         "color_mood": COLOR_MOOD, "traits": TRAITS, "defects": DEFECTS}

# 模型常见的近义输出，映射回词表
SYNONYMS = {
    "城市": "城市街景", "街景": "城市街景", "街拍": "城市街景", "街道": "城市街景", "人物": "人像", "肖像": "人像",
    "集体照": "合影", "孩子": "儿童", "小孩": "儿童", "猫": "宠物", "狗": "宠物", "动物": "野生动物", "风景": "风光",
    "自然风光": "风光", "山": "山景", "海": "海边", "海滩": "海边", "沙滩": "海边", "花": "花卉植物", "植物": "花卉植物",
    "花卉": "花卉植物", "车": "交通工具", "汽车": "交通工具", "天空": "天空云彩", "云": "天空云彩", "湖": "水景",
    "河流": "水景", "演出": "演出活动", "活动": "演出活动", "截图": "文档截图", "文档": "文档截图",
    "日落": "日出日落", "日出": "日出日落", "黄金时刻": "日出日落", "傍晚": "日出日落", "夜间": "夜晚", "晚上": "夜晚",
    "阴天": "阴", "晴天": "晴", "雾": "雾霾", "人工光": "室内人工光", "灯光": "室内人工光", "低照度": "暗光",
    "弱光": "暗光", "散射光": "柔光", "漫射光": "柔光", "暖色调": "暖调", "冷色调": "冷调", "黑白照片": "黑白",
    "单色": "黑白", "背景虚化": "浅景深虚化", "虚化": "浅景深虚化", "重复纹理": "细密重复纹理", "纹理": "细密重复纹理",
    "倒影": "水面反射", "反光": "金属玻璃反光", "点光源": "灯光点光源", "直线": "建筑直线", "高光": "高光细节",
    "暗部": "暗部细节", "模糊": "失焦模糊", "失焦": "失焦模糊", "抖动": "抖动模糊", "过暗": "严重过暗",
    "欠曝": "严重过暗", "过曝": "严重过曝", "倾斜": "画面倾斜",
}

PROMPT = f"""你在给个人照片库做检索标注。仔细看图，只输出一个 JSON 对象，不要任何其他文字。
{{meta}}
字段要求：
- description：2~3 句中文，客观描述主体、环境、光线和氛围，不编造看不到的信息。
- keywords：5~12 个中文关键词（主体、物件、地点类型、动作、季节等）。
- subjects：画面主要主体，1~5 个中文名词。
- scene：从 {SCENE} 选 1~3 个。
- people：画面人数，取 {PEOPLE} 之一。
- faces_identifiable：是否有能认出是谁的人脸（true/false）。
- sensitive_text：是否有证件、车牌、屏幕上的个人信息等可读敏感内容（true/false）。
- time_of_day：从 {TIME_OF_DAY} 选 1 个。
- weather：从 {WEATHER} 选 1 个。天空灰白、远景发灰或朦胧时是“阴”或“雾霾”，不要默认“晴”；看不到天空又无法推断时选“无法判断”。
- lighting：从 {LIGHTING} 选 1~3 个，按下面顺序判断，不要默认“顺光、硬光”：
  1. 软硬（自然光场景必选其一）：主体或地面上有清晰、边缘锐利的影子才是“硬光”；阴天、薄雾、主体处在阴影里、影子模糊或看不到影子时是“柔光”。
  2. 方向（只在有明确主光方向时选）：光从相机身后照向主体是“顺光”；光从侧面来、主体一侧亮一侧暗是“侧光”；光源在主体后方朝向镜头是“逆光”；主体几乎只剩黑色轮廓时再加“剪影”。阴天的散射光不选方向。
  3. 人工光：室内灯光是“室内人工光”，彩色灯牌、霓虹是“霓虹灯”，正面平板、背景很暗的是“闪光灯”；自然光与灯光、或不同色温的灯同时照明时加“混合光源”。
  4. “暗光”只用于整体很暗的场景（夜晚、昏暗室内）；明亮的逆光和日落不算暗光。
- color_mood：从 {COLOR_MOOD} 选 1~2 个。
- colors：主要颜色，最多 3 个中文颜色名。
- traits：从 {TRAITS} 中选 0~4 个占画面主要面积、非常突出的特征；普通砖墙、地面、草地不算“细密重复纹理”，拿不准就不选。
- defects：明显问题，从 {DEFECTS} 选 0~3 个，没有就给空数组。
- aesthetic：1~5 整数，按构图、光线、主体吸引力打分，5 表示可以直接当作品展示。
keywords、subjects、scene、lighting、color_mood、colors、traits、defects 用 JSON 数组；people、faces_identifiable、sensitive_text、time_of_day、weather、aesthetic 直接给单个值，不要放进数组。"""

_SPLIT = re.compile(r"[,，、;；/|]\s*")


class ParseError(ValueError):
    pass


def build_prompt(meta_line: str | None) -> str:
    return PROMPT.replace("{meta}", f"已知拍摄信息（仅供参考）：{meta_line}" if meta_line else "")


def extract_json(text: str) -> dict:
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ParseError("输出中没有 JSON 对象")
    body = text[start:end + 1]
    obj, error = None, None
    for candidate in (body, _fix_trailing_commas(body), _fix_inner_quotes(_fix_trailing_commas(body))):
        try:
            obj = json.loads(candidate)
            break
        except json.JSONDecodeError as exc:
            error = exc
    if obj is None:
        raise ParseError(f"JSON 解析失败: {error}")
    if not isinstance(obj, dict):
        raise ParseError("输出不是 JSON 对象")
    return obj


_STRING_LINE = re.compile(r'^(\s*"[A-Za-z_]+"\s*:\s*")(.*)("\s*,?\s*)$')


def _fix_trailing_commas(body: str) -> str:
    return re.sub(r",\s*([}\]])", r"\1", body)


def _fix_inner_quotes(body: str) -> str:
    """描述里引用招牌文字时，模型会写出未转义的英文双引号；按行把字符串值内部的双引号换成中文引号。"""
    lines = []
    for line in body.split("\n"):
        m = _STRING_LINE.match(line)
        if m and '"' in m.group(2):
            inner = re.sub(r'(?<!\\)"', "”", m.group(2))
            line = m.group(1) + inner + m.group(3)
        lines.append(line)
    return "\n".join(lines)


def _as_list(v) -> list[str]:
    if v is None:
        return []
    if isinstance(v, str):
        v = _SPLIT.split(v)
    if not isinstance(v, list):
        v = [v]
    return [str(x).strip().strip("\"'[]") for x in v if str(x).strip()]


def _enum_list(v, allowed: list[str], limit: int) -> list[str]:
    out = []
    for item in _as_list(v):
        item = SYNONYMS.get(item, item)
        if item in allowed and item not in out:
            out.append(item)
    return out[:limit]


def _free_list(v, limit: int, max_len: int = 20) -> list[str]:
    out = []
    for item in _as_list(v):
        item = item[:max_len]
        if item and item not in out:
            out.append(item)
    return out[:limit]


def _scalar(v):
    """模型偶尔把单值字段包进数组（如 ["2-5"]、["true"]），取第一个元素。"""
    if isinstance(v, (list, tuple)):
        return v[0] if v else None
    return v


def _bool(v) -> bool | None:
    v = _scalar(v)
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    s = str(v).strip().lower()
    if s in ("true", "是", "yes", "1", "有"):
        return True
    if s in ("false", "否", "no", "0", "无", "没有"):
        return False
    return None


def _score(v) -> int | None:
    v = _scalar(v)
    try:
        n = int(round(float(str(v).strip())))
    except (TypeError, ValueError):
        return None
    return min(5, max(1, n))


def _people(v) -> str | None:
    v = _scalar(v)
    s = str(v).strip() if v is not None else ""
    if s in PEOPLE:
        return s
    m = re.match(r"\d+", s)
    if not m:
        return {"无": "0", "无人": "0", "多人": "2-5", "人群": "6+"}.get(s)
    n = int(m.group())
    return "0" if n == 0 else "1" if n == 1 else "2-5" if n <= 5 else "6+"


def normalize(obj: dict) -> dict:
    desc = str(obj.get("description") or "").strip()
    if not desc:
        raise ParseError("缺少 description")
    single = lambda key, allowed: (_enum_list(obj.get(key), allowed, 1) or [None])[0]
    out = {
        "description": desc[:500],
        "keywords": _free_list(obj.get("keywords"), 15),
        "subjects": _free_list(obj.get("subjects"), 6),
        "scene": _enum_list(obj.get("scene"), SCENE, 3),
        "people": _people(obj.get("people")),
        "faces_identifiable": _bool(obj.get("faces_identifiable")),
        "sensitive_text": _bool(obj.get("sensitive_text")),
        "time_of_day": single("time_of_day", TIME_OF_DAY),
        "weather": single("weather", WEATHER),
        "lighting": _enum_list(obj.get("lighting"), LIGHTING, 3),
        "color_mood": _enum_list(obj.get("color_mood"), COLOR_MOOD, 2),
        "colors": _free_list(obj.get("colors"), 3, 8),
        "traits": _enum_list(obj.get("traits"), TRAITS, 6),
        "defects": _enum_list(obj.get("defects"), DEFECTS, 3),
        "aesthetic": _score(obj.get("aesthetic")),
    }
    return out
