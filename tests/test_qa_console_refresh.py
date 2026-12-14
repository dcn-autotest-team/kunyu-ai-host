"""#236 问答台刷新态：成功/失败都复位、写「上次刷新」，不再常驻「正在刷新…」。

用静态断言钉住页面契约（浏览器 404 资源噪声会让 DOM 断言不稳定）：
1. 页面里不再出现常驻文案「正在刷新…」；
2. 刷新中只靠按钮 disabled + `is-busy`（spinner 由 CSS 画）；
3. `poll()` 的成功与失败分支都调用 `finishRefresh(...)` 复位；
4. 成功写「上次刷新 HH:MM:SS」，失败也能看出失败时间；
5. 连点刷新有 `state.refreshing` 守卫。
"""
import unittest
from pathlib import Path

PAGE = Path(__file__).resolve().parents[1] / "event_host" / "web" / "qa-console.html"


class QaConsoleRefreshStaticTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.page = PAGE.read_text(encoding="utf-8")

    def test_no_persistent_refreshing_copy(self):
        self.assertNotIn("正在刷新…", self.page,
                         "常驻「正在刷新…」文案必须消失，改为按钮态 + 新鲜度小字")

    def test_busy_is_button_state_not_copy(self):
        self.assertIn("function setRefreshBusy(", self.page)
        self.assertIn("el.refreshBtn.disabled = !!busy;", self.page)
        self.assertIn('classList.toggle("is-busy"', self.page)
        self.assertIn(".btn-act.is-busy::before", self.page,
                      "刷新中要有可见的 spinner 反馈")

    def test_success_and_failure_paths_reset(self):
        # 定义 1 次 + 成功 1 次 + 失败 1 次 + 渲染出错 1 次（手动无资料包也走失败分支）
        self.assertGreaterEqual(self.page.count("finishRefresh("), 4,
                                "成功/失败/渲染异常都要复位刷新态")

    def test_last_refresh_stamp_is_written(self):
        self.assertIn('id="lastRefresh"', self.page)
        self.assertIn('"上次刷新 " + clockText', self.page)
        self.assertIn('" 刷新失败"', self.page)

    def test_manual_click_is_guarded_and_marks_busy(self):
        self.assertIn("if (state.refreshing) {", self.page)
        self.assertIn("if (manual) {\n            setRefreshBusy(true);\n        }", self.page)


if __name__ == "__main__":
    unittest.main()
