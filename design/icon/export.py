"""把图标矢量图导出成网页和安装包用的各种尺寸。

用法：在 server/ 里运行 `uv run python ../design/icon/export.py [original|overlap|overlap-single] [--out 目录]`
original 是五片羽毛的原版；overlap-single 只有黄、青重叠处变白；overlap 在此之外蓝色之间也变浅。
不写就用 original。
--out 只导出到指定目录，不改项目里正在用的图标。
"""
import argparse
import re
from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OVERSAMPLE = 4


def shapes(name):
    """SVG 里只有一个底色矩形和若干条 M/C/Z 路径。"""
    svg = (HERE / f"{name}.svg").read_text(encoding="utf-8")
    out = []
    for color, d in re.findall(r'<path [^>]*fill="(#\w+)" d="([^"]+)"', svg):
        n = [float(v) for v in re.findall(r"-?[\d.]+", d)]
        pts = list(zip(n[::2], n[1::2]))
        line = [pts[0]]
        for i in range(1, len(pts), 3):
            a, b, c, e = line[-1], *pts[i:i + 3]
            for k in range(1, 33):
                t, u = k / 32, 1 - k / 32
                line.append(tuple(u**3 * a[j] + 3 * u * u * t * b[j] + 3 * u * t * t * c[j] + t**3 * e[j] for j in (0, 1)))
        out.append((color, line))
    return re.search(r'<rect [^>]*fill="(#\w+)"', svg)[1], out


def draw(name, size, body=1.0, radius=0.0, scale=1.0):
    """body：底色方块占画布的比例；radius：圆角占方块的比例；scale：图案再缩小多少。"""
    bg, items = shapes(name)
    big = size * OVERSAMPLE
    side = big * body
    left = (big - side) / 2
    art = Image.new("RGB", (big, big), bg)
    pen = ImageDraw.Draw(art)
    k = side / 1024 * scale
    for color, line in items:
        pen.polygon([(big / 2 + (x - 512) * k, big / 2 + (y - 512) * k) for x, y in line], fill=color)
    if radius or body < 1:
        mask = Image.new("L", (big, big), 0)
        ImageDraw.Draw(mask).rounded_rectangle((left, left, left + side - 1, left + side - 1), radius=side * radius, fill=255)
        art.putalpha(mask)
    return art.resize((size, size), Image.Resampling.LANCZOS)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("name", nargs="?", default="original", choices=["original", "overlap", "overlap-single"])
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    web = args.out or ROOT / "web/public"
    desktop = args.out or ROOT / "desktop/assets"
    web.mkdir(parents=True, exist_ok=True)
    for size in (64, 192, 256, 512):
        draw(args.name, size, radius=0.225).save(web / f"icon-{size}.png", optimize=True)
    # 系统会自己裁圆角或圆形，所以铺满；安卓只保证中间直径八成的圆不被裁掉
    draw(args.name, 180).save(web / "apple-touch-icon.png", optimize=True)
    draw(args.name, 512, scale=0.71).save(web / "icon-maskable-512.png", optimize=True)
    # macOS 图标的方块是 824，四周留白
    draw(args.name, 1024, body=824 / 1024, radius=0.225).save(desktop / "icon-mac.png", optimize=True)
    sizes = [16, 24, 32, 48, 64, 128, 256]
    ico = [draw(args.name, s, radius=0.225) for s in sizes]
    ico[-1].save(desktop / "icon.ico", sizes=[(s, s) for s in sizes], append_images=ico[:-1])


if __name__ == "__main__":
    main()
