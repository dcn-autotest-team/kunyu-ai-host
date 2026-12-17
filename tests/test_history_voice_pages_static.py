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
        # #494：分类由服务端判定，空态要区分「该分类没有记录」与「筛选没命中」。
        self.assertIn("还没有「' + kindName + '」分类的会议", html)
        self.assertIn("「' + kindName + '」分类里没有匹配的会议", html)
        self.assertIn("共 ' + view.total + ' 场（筛选自 ", html)
        self.assertIn("listStateClear", html)
        self.assertIn("view.baseTotals[view.kind]", html)


class VoiceABRetiredTest(unittest.TestCase):
    def test_retired_voices_are_detected_against_current_library(self):
        html = text("web/voice_ab.html")
        self.assertIn("/api/host/voices", html)
        self.assertIn("function voiceRetired", html)
        self.assertIn("已退役，请重新生成样本", html)
        self.assertIn("ab-player${voiceRetired(side) ? ' is-retired' : ''}", html)
        self.assertIn("has('A') && has('B') && !retired", html)

    def test_generation_uses_authenticated_same_origin_refresh_and_readback(self):
        html = text("web/voice_ab.html")
        self.assertIn('id="generateBtn"', html)
        self.assertIn("const SAMPLES = '/api/tts/ab'", html)
        self.assertIn("requestData(SAMPLES + '/refresh',", html)
        self.assertIn("requestData(SAMPLES + '/refresh/'", html)
        self.assertIn("requestData(SAMPLES, {signal})", html)
        self.assertIn("mode: 'same-origin'", html)
        self.assertIn("redirect: 'error'", html)
        self.assertIn("X-Control-Token", html)
        # 由服务端沿用现有台词或填充默认六句；不再直连引擎、生成临时链接。
        self.assertIn("JSON.stringify({voice_a, voice_b})", html)
        self.assertIn("DEFAULT_SENTENCES", text("server/tts_ab_routes.py"))
        self.assertNotIn("kunyu-tts-base", html)
        self.assertNotIn("/v1/audio/speech", html)
        self.assertNotIn("URL.createObjectURL", html)
        self.assertIn("function audioSource", html)
        self.assertIn("生成失败", html)
        self.assertIn("可重试", html)


if __name__ == "__main__":
    unittest.main()
