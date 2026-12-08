#!/usr/bin/env python3
"""生成报告用品牌字标（神州鲲泰 · KUNTAI）。说明：这是排印字标（wordmark），
不是官方 LOGO 的复制件；如公司提供官方 PNG/SVG，替换本文件输出即可。"""
import os
from PIL import Image, ImageDraw, ImageFont

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "assets")
CJK_BOLD = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"
CJK_REG = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"

def draw_mark(d, cx, cy, r, ring, bar):
    """几何标记：同心环 + 三根上升条（算力/性能意象）。"""
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=ring, width=int(r * 0.10))
    bw, gap = int(r * 0.16), int(r * 0.13)
    heights = [int(r * 0.52), int(r * 0.86), int(r * 1.18)]
    total = 3 * bw + 2 * gap
    x0 = cx - total // 2
    base = cy + int(r * 0.52)
    for i, h in enumerate(heights):
        x = x0 + i * (bw + gap)
        d.rounded_rectangle([x, base - h, x + bw, base], radius=int(bw * 0.35), fill=bar)

def wordmark(dark):
    W, H = 1500, 360
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    if dark:      # 深色背景用
        ring, bar, cjk, latin, sub = (198, 161, 91, 255), (255, 255, 255, 255), (255, 255, 255, 255), (198, 161, 91, 255), (198, 161, 91, 210)
    else:         # 浅色背景用
        ring, bar, cjk, latin, sub = (198, 161, 91, 255), (31, 58, 100, 255), (31, 58, 100, 255), (198, 161, 91, 255), (120, 130, 145, 255)
    draw_mark(d, 150, H // 2 - 6, 116, ring, bar)
    f_cjk = ImageFont.truetype(CJK_BOLD, 132)
    f_lat = ImageFont.truetype(CJK_REG, 40)
    d.text((310, 46), "神州鲲泰", font=f_cjk, fill=cjk)
    # 拉丁字母加字距
    x = 312
    for ch in "KUNTAI":
        d.text((x, 208), ch, font=f_lat, fill=latin)
        x += f_lat.getlength(ch) + 12
    f_sub = ImageFont.truetype(CJK_REG, 30)
    d.text((x + 18, 216), "· 鲲语 AI 数字人", font=f_sub, fill=sub)
    return img

os.makedirs(OUT, exist_ok=True)
wordmark(True).save(os.path.join(OUT, "kuntai-logo-dark.png"))
wordmark(False).save(os.path.join(OUT, "kuntai-logo-light.png"))
print("logos ->", OUT)
