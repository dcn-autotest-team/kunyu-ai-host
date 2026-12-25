"""Generate the KUTAI browser icon set.

The wordmark (``assets/kutai-logo.png``) is 1194×435, so browsers squash it into
a 16px square tab slot and the result is an illegible smear. This script derives
a square brand mark from the same K glyph measured off that file and writes:

  web/assets/favicon.svg            vector source (Chrome/Edge/Firefox/Safari 12+)
  web/assets/favicon-16.png         legacy PNG fallback
  web/assets/favicon-32.png         legacy PNG fallback
  web/assets/apple-touch-icon.png   180×180, opaque (iOS adds its own rounding)
  web/favicon.ico                   root request fallback (16/32/48)

Run:  python3 scripts/generate_brand_icons.py
Then  python3 scripts/generate_brand_icons.py --check   (verifies files/pixels)
"""
from __future__ import annotations

import argparse
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "web" / "assets"

RED_TOP = (228, 23, 43)    # #E4172B
RED_BOTTOM = (193, 0, 23)  # #C10017
INK = (255, 255, 255)

# K glyph traced from web/assets/kutai-logo.png (alpha columns per row).
# Raw box: x 0..251, y 4..226.
K_STEM = [(0, 4), (66, 4), (66, 226), (0, 226)]
K_UPPER = [(147, 4), (226, 4), (155, 103), (79, 103)]
K_LOWER = [(79, 103), (155, 103), (251, 226), (172, 226)]
K_RECT = (0, 4, 251, 226)
K_HEIGHT_RATIO = 0.6875  # K height / tile side
TILE_RADIUS_RATIO = 0.203  # 13 / 64

SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" role="img" aria-label="神州鲲泰">
  <title>神州鲲泰 KUNTAI</title>
  <defs>
    <linearGradient id="brand-red" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#E4172B"/>
      <stop offset="1" stop-color="#C10017"/>
    </linearGradient>
  </defs>
  <rect width="64" height="64" rx="13" fill="url(#brand-red)"/>
  <g fill="#fff" transform="translate({tx:.2f} {ty:.2f}) scale({s:.4f})">
    <path d="{d}"/>
  </g>
</svg>
"""


def _k_path() -> str:
    def ring(points):
        return "M" + " ".join(f"{x} {y}" for x, y in points) + " Z"

    return " ".join(ring(p) for p in (K_STEM, K_UPPER, K_LOWER))


def _geometry(side: float) -> tuple[float, float, float]:
    k_height = side * K_HEIGHT_RATIO
    s = k_height / (K_RECT[3] - K_RECT[1])
    k_width = (K_RECT[2] - K_RECT[0]) * s
    tx = (side - k_width) / 2 - K_RECT[0] * s
    ty = (side - k_height) / 2 - K_RECT[1] * s
    return s, tx, ty


def svg_text() -> str:
    s, tx, ty = _geometry(64)
    return SVG.format(tx=tx, ty=ty, s=s, d=_k_path())


def _gradient(side: int) -> Image.Image:
    col = Image.new("RGB", (1, side))
    px = col.load()
    for y in range(side):
        t = y / max(side - 1, 1)
        px[0, y] = tuple(round(RED_TOP[i] + (RED_BOTTOM[i] - RED_TOP[i]) * t) for i in range(3))
    return col.resize((side, side))


def render(side: int, radius_ratio: float = TILE_RADIUS_RATIO, opaque: bool = False) -> Image.Image:
    scale = 8 if side <= 64 else 4
    big = side * scale
    tile = _gradient(big).convert("RGBA")
    mask = Image.new("L", (big, big), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, big, big), radius=0 if opaque else round(big * radius_ratio), fill=255
    )
    tile.putalpha(mask)

    s, tx, ty = _geometry(big)
    layer = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    pen = ImageDraw.Draw(layer)
    for poly in (K_STEM, K_UPPER, K_LOWER):
        pen.polygon([(x * s + tx, y * s + ty) for x, y in poly], fill=INK + (255,))

    out = Image.alpha_composite(tile, layer).resize((side, side), Image.LANCZOS)
    return out


def write_all() -> list[Path]:
    written = []
    ASSETS.mkdir(parents=True, exist_ok=True)
    for path, text in ((ASSETS / "favicon.svg", svg_text()),):
        path.write_text(text, encoding="utf-8")
        written.append(path)

    for name, side in (("favicon-16.png", 16), ("favicon-32.png", 32)):
        render(side).save(ASSETS / name)
        written.append(ASSETS / name)

    touch = render(180, radius_ratio=0, opaque=True).convert("RGB")
    touch.save(ASSETS / "apple-touch-icon.png")
    written.append(ASSETS / "apple-touch-icon.png")

    ico = render(48)
    ico.save(ROOT / "web" / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)])
    written.append(ROOT / "web" / "favicon.ico")
    return written


def check() -> int:
    problems = []
    expected = [
        ASSETS / "favicon.svg",
        ASSETS / "favicon-16.png",
        ASSETS / "favicon-32.png",
        ASSETS / "apple-touch-icon.png",
        ROOT / "web" / "favicon.ico",
    ]
    for path in expected:
        if not path.is_file():
            problems.append(f"missing {path.relative_to(ROOT)}")
    if not problems:
        for path, side in ((ASSETS / "favicon-16.png", 16), (ASSETS / "favicon-32.png", 32)):
            with Image.open(path) as im:
                if im.size != (side, side):
                    problems.append(f"{path.name} is {im.size}, expected {side}×{side}")
                if im.convert("RGBA").getpixel((side // 2, side // 2))[3] < 200:
                    problems.append(f"{path.name} centre pixel is transparent")
        with Image.open(ASSETS / "apple-touch-icon.png") as im:
            if im.size != (180, 180):
                problems.append(f"apple-touch-icon.png is {im.size}, expected 180×180")
            if im.mode != "RGB":
                problems.append("apple-touch-icon.png must be opaque RGB")
        with Image.open(ROOT / "web" / "favicon.ico") as im:
            if max(im.size) < 32:
                problems.append(f"favicon.ico largest frame is {im.size}")
    if problems:
        for line in problems:
            print("FAIL " + line)
        return 1
    print("OK brand icons")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    if args.check:
        return check()
    for path in write_all():
        print("wrote", path.relative_to(ROOT))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
