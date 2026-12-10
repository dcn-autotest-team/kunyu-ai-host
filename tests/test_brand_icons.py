"""浏览器标签图标（favicon）一致性回归。

宽幅 wordmark（1194×435 的 ``kutai-logo.png``）被浏览器塞进 16px 方格里会压成
不可辨识的色块，是这次修掉的问题。本文件锁定：

1. 方形品牌图标资产齐全、尺寸正确（SVG / 16 / 32 / apple-touch / root ico）；
2. 每个 ``web`` 页面都声明 SVG + PNG + apple-touch-icon；
3. 页面不再把 ``kutai-logo.png`` 当标签图标；
4. 深/浅两套 ``theme-color`` 已声明，浏览器地址栏随主题走。
"""
import re
import struct
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "web" / "assets"
PAGES = sorted((ROOT / "web").rglob("*.html"))

ICON_SVG = '<link rel="icon" href="/assets/favicon.svg" type="image/svg+xml">'
ICON_32 = '<link rel="icon" href="/assets/favicon-32.png" sizes="32x32" type="image/png">'
ICON_16 = '<link rel="icon" href="/assets/favicon-16.png" sizes="16x16" type="image/png">'
TOUCH = 'rel="apple-touch-icon" href="/assets/apple-touch-icon.png"'
THEME_LIGHT = '<meta name="theme-color" media="(prefers-color-scheme: light)" content="#FAFAFA">'
THEME_DARK = '<meta name="theme-color" media="(prefers-color-scheme: dark)" content="#08090C">'
LEGACY = re.compile(r'<link rel="icon" href="(?:/)?assets/kutai-logo\.png">')


def png_size(path):
    """Read width/height from the PNG IHDR chunk without third-party libs."""
    data = path.read_bytes()[:24]
    assert data[:8] == b"\x89PNG\r\n\x1a\n", path
    assert data[12:16] == b"IHDR", path
    return struct.unpack(">II", data[16:24])


class BrandIconsTest(unittest.TestCase):
    def test_vector_and_png_assets_exist_at_square_sizes(self):
        svg = (ASSETS / "favicon.svg").read_text(encoding="utf-8")
        self.assertIn('viewBox="0 0 64 64"', svg)
        self.assertIn('rx="13"', svg)
        self.assertNotIn("kutai-logo", svg)
        self.assertEqual(png_size(ASSETS / "favicon-16.png"), (16, 16))
        self.assertEqual(png_size(ASSETS / "favicon-32.png"), (32, 32))
        self.assertEqual(png_size(ASSETS / "apple-touch-icon.png"), (180, 180))

    def test_root_ico_covers_legacy_requests(self):
        path = ROOT / "web" / "favicon.ico"
        data = path.read_bytes()
        reserved, kind, count = struct.unpack("<HHH", data[:6])
        self.assertEqual((reserved, kind), (0, 1), path)
        sizes = set()
        for index in range(count):
            entry = data[6 + 16 * index: 6 + 16 * (index + 1)]
            width, height = struct.unpack("<BB", entry[:2])
            sizes.add((width or 256, height or 256))
        self.assertIn((16, 16), sizes)
        self.assertIn((32, 32), sizes)

    def test_every_page_declares_the_same_square_icon_set(self):
        self.assertGreater(len(PAGES), 20)
        for path in PAGES:
            rel = path.relative_to(ROOT).as_posix()
            html = path.read_text(encoding="utf-8")
            self.assertIn(ICON_SVG, html, rel)
            self.assertIn(ICON_32, html, rel)
            self.assertIn(ICON_16, html, rel)
            self.assertIn(TOUCH, html, rel)
            self.assertIn(THEME_LIGHT, html, rel)
            self.assertIn(THEME_DARK, html, rel)
            self.assertEqual(html.count("favicon.svg"), 1, rel)
            self.assertIsNone(LEGACY.search(html), f"{rel} still uses the wide wordmark icon")

    def test_icon_tags_sit_inside_head_and_keep_charset_valid(self):
        for path in PAGES:
            rel = path.relative_to(ROOT).as_posix()
            html = path.read_text(encoding="utf-8")
            self.assertRegex(html, r'<meta charset="[Uu][Tt][Ff]-8">', rel)
            head_end = html.lower().find("</head>")
            icon_at = html.find(ICON_SVG)
            self.assertNotEqual(head_end, -1, rel)
            self.assertLess(icon_at, head_end, f"{rel} declares the icon outside <head>")


if __name__ == "__main__":
    unittest.main()
