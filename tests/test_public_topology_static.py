"""#288 回归：公网页面不暴露内网地址与上游建人调试参数。"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"


def text(name):
    return (WEB / name).read_text(encoding="utf-8")


class ManageTopologyTest(unittest.TestCase):
    def test_no_intranet_address_in_manage(self):
        html = text("manage.html")
        self.assertNotIn("192.168.", html)
        self.assertIn("请输入语音引擎地址或同源路径", html)
        self.assertIn("window.location.hostname", html)
        self.assertNotIn("'192.168.41.150'", html)

    def test_capture_script_does_not_guess_intranet_origin(self):
        html = text("manage.html")
        self.assertIn("if (!origin) {", html)
        self.assertIn("请在管理台网站中打开实验区", html)


class AvatarParamsTest(unittest.TestCase):
    def test_upstream_debug_params_are_not_public(self):
        for page in ("avatar.html", "avatar-en.html"):
            html = text(page)
            with self.subTest(page=page):
                for param in ("bbox_shift", "pads", "face_det_batch_size"):
                    self.assertNotIn('name="%s"' % param, html)
                self.assertIn('name="img_size"', html)


if __name__ == "__main__":
    unittest.main()
