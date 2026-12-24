"""把画在洋红底上的插画（一格一个）去底、裁紧，排成地图用的整张图。

    uv run --project server python tools/map/art.py places.png 4 web/src/assets/map-places.webp
"""
import sys

import numpy as np
from PIL import Image

CELL = 224

source, columns, target = sys.argv[1], int(sys.argv[2]), sys.argv[3]
rgb = np.asarray(Image.open(source).convert("RGB"), dtype=np.float32)
r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
# 洋红有多浓就有多透明；边上混进来的洋红一并减掉。插画里本来没有洋红和紫色
pink = np.clip(np.minimum(r, b) - g, 0, 255) / 255
alpha = np.clip(1 - pink * 1.04, 0, 1)
alpha[pink < 0.12] = 1
solid = (rgb - (1 - alpha[..., None]) * np.array([255, 0, 255])) / np.maximum(alpha[..., None], 0.05)
art = Image.fromarray(np.dstack([np.clip(solid, 0, 255), alpha * 255]).round().astype(np.uint8), "RGBA")

step, rows = art.width / columns, round(art.height * columns / art.width)
sheet = Image.new("RGBA", (CELL * columns, CELL * rows))
for i in range(columns * rows):
    x, y = i % columns, i // columns
    one = art.crop((round(x * step), round(y * step), round((x + 1) * step), round((y + 1) * step)))
    one = one.crop(one.getchannel("A").point(lambda v: 255 * (v > 40)).getbbox())
    one.thumbnail((CELL - 8, CELL - 8), Image.Resampling.LANCZOS)
    sheet.alpha_composite(one, (x * CELL + (CELL - one.width) // 2, (y + 1) * CELL - 4 - one.height))  # 底边对齐，好立在城市上
sheet.save(target, quality=88, method=6)
print(target, sheet.size)
