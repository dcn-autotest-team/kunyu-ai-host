"""前端批次回归：#239 #240 #241 #245 #940。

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
    """#940：WAV 试跑播完但服务端仍 discussing，页面不能假死。"""

    def test_wav_end_keeps_finish_entry_and_never_claims_closed(self):
        html = text("web/host.html")
        self.assertIn("wavEnded = data.mode === 'wav' && !!data.wav_completed && !data.running;", html)
        self.assertIn("liveMeeting = !!brain && brain.state !== 'closed';", html)
        self.assertIn("if (data.mode === 'wav' && data.wav_completed && !data.running) return '试跑录音已播完 · 可结束并出纪要';", html)
        self.assertNotIn("if (data.mode === 'wav' && data.wav_completed && !data.running) return '本场会议已结束';", html)
        # 试跑播完后只藏「开始听会/打断」，不能把「结束并出纪要」一起藏掉。
        self.assertIn("btnInterrupt.style.display = showLiveActions && !wavEnded ? '' : 'none';", html)
        self.assertIn("startHint.textContent = '试跑录音已播完；点「结束并出纪要」收尾并生成纪要。';", html)
        self.assertIn("setAiState('paused', '试跑播完')", html)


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
