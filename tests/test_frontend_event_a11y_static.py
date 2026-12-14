"""前端批次回归：#239 #240 #241 #245。

纯文件断言，不启服务；行为部分由 PR 里的浏览器 before/after 证据覆盖。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def text(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


class StagePreviewFallbackTest(unittest.TestCase):
    """#239：错包名不能再因含 sample 子串而静默回退。"""

    def test_only_real_sample_ids_are_treated_as_sample(self):
        html = text("event_host/web/stage-preview.html")
        self.assertNotIn("r.indexOf('sample')", html)
        self.assertIn("SAMPLE_REFS = [DEFAULT_REF]", html)
        self.assertNotIn("'sample_conference', 'sample-conference'", html)
        self.assertIn("未能读取事件包 ", html)


class SpeakerTimerAgendaTest(unittest.TestCase):
    """#240：live.agenda 为空时用 pack.agenda，会前不再是「暂无议程」。"""

    def test_render_and_poll_fall_back_to_pack_agenda(self):
        html = text("event_host/web/speaker-timer.html")
        self.assertIn("Array.isArray(pack.agenda) ? pack.agenda : []", html)
        self.assertIn("'共 ' + total + ' 项 · 尚未开始'", html)
        self.assertIn("if (!item && !isRunning() && total) item = agenda[0];", html)
        self.assertIn(": (index >= 0 && agenda[index] ? agenda[index] : null);", html)


class HostWavEndedTest(unittest.TestCase):
    """#241：WAV 播完且 running=false 时不再判「会议进行中」。"""

    def test_wav_end_overrides_stale_discussing_state(self):
        html = text("web/host.html")
        self.assertIn("const wavEnded = data.mode === 'wav' && !!data.wav_completed && !data.running;", html)
        self.assertIn("liveMeeting = !!brain && brain.state !== 'closed' && !wavEnded;", html)
        self.assertIn("if (data.mode === 'wav' && data.wav_completed && !data.running) return '本场会议已结束';", html)


class DrawerFocusAndTabRingTest(unittest.TestCase):
    """#245：资料抽屉焦点进入并归还；Tab 焦点环实心可见。"""

    def test_drawer_moves_and_restores_focus(self):
        html = text("web/host.html")
        self.assertIn("let kbManageFocusReturn = null;", html)
        self.assertIn("kbManageFocusReturn = document.activeElement;", html)
        self.assertIn("mask.querySelector('[aria-label=\"关闭会议资料\"]')", html)
        self.assertIn("if (back && back.isConnected && typeof back.focus === 'function') back.focus();", html)

    def test_tab_focus_ring_is_solid_in_both_themes(self):
        html = text("web/manage.html")
        self.assertIn(".kt-tab:focus-visible { outline: 2px solid var(--red-ink, #B00016);", html)
        self.assertIn("outline: 2px solid var(--red-ink, #B00016) !important;", html)


if __name__ == "__main__":
    unittest.main()
