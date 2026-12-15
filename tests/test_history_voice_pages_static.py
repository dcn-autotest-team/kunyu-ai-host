"""#212/#226 回归：历史页筛选空态；音色 A/B 退役检测。"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
def text(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


class HistoryFilterEmptyStateTest(unittest.TestCase):
    def test_empty_state_distinguishes_no_records_from_no_match(self):
        html = text("web/history.html")
        self.assertIn("没有匹配的会议", html)
        self.assertIn("当前筛选条件没有匹配的会议", html)
        self.assertIn("共 ' + view.total + ' 场（筛选自 ", html)
        self.assertIn("listStateClear", html)
        self.assertIn("view.baseTotal", html)


class VoiceABRetiredTest(unittest.TestCase):
    def test_retired_voices_are_detected_against_current_library(self):
        html = text("web/voice_ab.html")
        self.assertIn("/api/host/voices", html)
        self.assertIn("function voiceRetired", html)
        self.assertIn("已退役，请重新生成样本", html)
        self.assertIn("ab-player${voiceRetired(side) ? ' is-retired' : ''}", html)
        self.assertIn("has('A') && has('B') && !retired", html)

    def test_generation_entry_uses_same_origin_tts_endpoint(self):
        html = text("web/voice_ab.html")
        self.assertIn('id="generateBtn"', html)
        self.assertIn("meta[name=\"kunyu-tts-base\"]", html)
        self.assertIn("`${base}/v1/audio/speech`", html)
        self.assertIn("function audioSource", html)
        self.assertIn("DEFAULT_SENTENCES", html)
        self.assertIn("生成失败", html)
        self.assertIn("可重试", html)


if __name__ == "__main__":
    unittest.main()
