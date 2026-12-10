"""大屏待机画面（上传的轮播海报）自身已带品牌标识。

外框的品牌标要保留；待机时只把外框 logo 与海报自带 logo 拉开距离，
避免左上角两个 logo 贴在一起。连接画面后恢复原间距。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "web/index.html"


class BigscreenStandbyChrome(unittest.TestCase):
    def test_standby_chrome_keeps_logo_and_adds_gap(self):
        html = INDEX.read_text(encoding="utf-8")
        self.assertIn(".bigscreen-stage.is-standby {", html)
        # 品牌标必须保留；只拉开外框 logo 与海报自带 logo 的间距。
        self.assertNotIn(".bigscreen-stage.is-standby .bigscreen-top img { display: none; }", html)
        self.assertIn(".bigscreen-stage.is-standby .bigscreen-top { margin-bottom:", html)
        # 顶部状态胶囊在浅色/深色下都要靠右。
        self.assertIn(".bigscreen-live {\n            margin-left: auto;", html)

    def test_standby_class_tracks_video_presence(self):
        html = INDEX.read_text(encoding="utf-8")
        self.assertIn("function setBigscreenStandby(on)", html)
        # 断开/待机时直接进待机；有了真实帧（watch.presented && usable()）才退出待机。
        self.assertIn("setBigscreenStandby(true);", html)
        self.assertIn("const ready = watch.presented && usable();", html)
        self.assertIn("setBigscreenStandby(!ready);", html)


if __name__ == "__main__":
    unittest.main()
