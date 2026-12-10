#!/usr/bin/env python3
"""Offline KUNYU deck readiness check. No HTTP, meeting, credentials or database.

python scripts/check_deck_runtime.py --prepare /tmp/kunyu-synthetic-decks    # development only
python scripts/check_deck_runtime.py --fixtures /tmp/kunyu-synthetic-decks  # service environment
Without arguments, generate the synthetic files and check locally in one step.
"""
import argparse
import asyncio
import shutil
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
COLORS = [(190, 25, 48), (28, 80, 180)]
FORMATS = ("pptx", "pdf")


def prepare(directory):
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from reportlab.pdfgen.canvas import Canvas
    # Do not overwrite anything already at the given destination.
    directory.mkdir(exist_ok=False)
    pres = Presentation()
    canvas = Canvas(str(directory / "probe.pdf"), pagesize=(600, 340), invariant=1)
    for rgb in COLORS:
        slide = pres.slides.add_slide(pres.slide_layouts[6])
        slide.background.fill.solid()
        slide.background.fill.fore_color.rgb = RGBColor(*rgb)
        canvas.setFillColorRGB(*(v / 255 for v in rgb))
        canvas.rect(0, 0, 600, 340, stroke=0, fill=1)
        canvas.showPage()
    pres.save(directory / "probe.pptx")
    canvas.save()


def page_color(path):
    with path.open("rb") as stream:
        if stream.read(2) != b"\xff\xd8":
            raise ValueError("output is not JPEG")
    try:
        from PIL import Image
    except ImportError:
        import cv2  # existing product dependency if the optional Pillow is absent
        image = cv2.imread(str(path))
        if image is None:
            raise ValueError("JPEG is unreadable")
        h, w = image.shape[:2]
        if min(w, h) < 64:
            raise ValueError("JPEG dimensions too small")
        return tuple(int(v) for v in image[h//2, w//2, ::-1])
    with Image.open(path) as image:
        image.load()
        if image.format != "JPEG" or min(image.size) < 64:
            raise ValueError("invalid JPEG format or dimensions")
        return image.convert("RGB").getpixel((image.width//2, image.height//2))


async def check(fixtures, convert):
    ok = True
    for ext in FORMATS:
        with TemporaryDirectory() as tmp:
            job = Path(tmp)
            try:
                shutil.copyfile(fixtures / ("probe." + ext), job / ("input." + ext))
                images = await convert(job, "." + ext)
                if len(images) != 2:
                    raise ValueError("expected exactly two pages")
                for img, expected in zip(images, COLORS):
                    actual = page_color(img)
                    if max(abs(a-b) for a, b in zip(actual, expected)) > 35:
                        raise ValueError("decoded page colour/order mismatch")
            except Exception as exc:
                # Inputs are fixed operator-generated fixtures; no customer filename or stdout.
                print(f"{ext}: FAIL ({type(exc).__name__}: {exc})", file=sys.stderr)
                ok = False
            else:
                print(f"{ext}: PASS (2 decoded JPEG pages in red/blue order)")
    return 0 if ok else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    opts = parser.add_mutually_exclusive_group()
    opts.add_argument("--prepare", type=Path, help="create synthetic files in a NEW directory, no conversion")
    opts.add_argument("--fixtures", type=Path, help="directory created with --prepare")
    args = parser.parse_args()
    if args.prepare:
        prepare(args.prepare)
        return 0
    from server.deck_routes import convert  # production function; no fallback outside bwrap
    with TemporaryDirectory() as tmp:
        if args.fixtures:
            fixtures = args.fixtures
        else:
            fixtures = Path(tmp) / "fixtures"
            prepare(fixtures)
        return asyncio.run(check(fixtures, convert))


if __name__ == "__main__":
    sys.exit(main())
