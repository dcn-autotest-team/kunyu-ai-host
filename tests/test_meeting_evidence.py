"""浏览器麦克风听会的证据校验：只测判定逻辑，不连服务。"""
import unittest
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.check_meeting_evidence import check

GOOD = """# 会议纪要

## 对话记录
- 18:01:13 鲲语，请问联调验收具体定在什么时候？

## 主持人动作
- 18:00:37 [opening] 开场
- 18:01:15 [answer] 记录里未提及具体时间。

## 纪要生成信息
- 结构化：ok；条目：1；原始发言：1 条
"""

NO_ANSWER = GOOD.replace('- 18:01:15 [answer] 记录里未提及具体时间。\n', '')

NO_TURNS = GOOD.replace('- 18:01:13 鲲语，请问联调验收具体定在什么时候？\n', '').replace(
    '原始发言：1 条', '原始发言：0 条')


class MeetingEvidenceTest(unittest.TestCase):
    def test_browser_meeting_with_answer_passes(self):
        report = check({'capture': 'browser', 'source_frames': 120}, GOOD)
        self.assertEqual(report['status'], 'PASS')
        self.assertTrue(all(c['ok'] for c in report['checks']))

    def test_server_capture_fails(self):
        report = check({'capture': 'server', 'source_frames': 120}, GOOD)
        self.assertEqual(report['status'], 'FAIL')
        self.assertFalse(report['checks'][0]['ok'])

    def test_no_answer_fails(self):
        report = check({'capture': 'browser', 'source_frames': 120}, NO_ANSWER)
        self.assertEqual(report['status'], 'FAIL')

    def test_no_transcript_fails(self):
        report = check({'capture': 'browser', 'source_frames': 120}, NO_TURNS)
        self.assertEqual(report['status'], 'FAIL')

    def test_no_frames_fails(self):
        report = check({'capture': 'browser', 'source_frames': 0}, GOOD)
        self.assertEqual(report['status'], 'FAIL')


if __name__ == '__main__':
    unittest.main()
