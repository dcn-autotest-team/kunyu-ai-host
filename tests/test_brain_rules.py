"""主持人的插话规则：没人点名时不报时，冷场提示不受普通发言重置。"""
import unittest
import threading
import time
from unittest.mock import Mock, patch
from pathlib import Path
from types import SimpleNamespace
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from host.brain import MeetingHost


class BrainRulesTest(unittest.TestCase):
    def _brain(self):
        brain = MeetingHost("sid", [{"title": "a", "minutes": 2}, {"title": "b", "minutes": 2}])
        brain.state = "discussing"   # finals are only accepted after the meeting starts
        brain.spoken = []
        brain.speak = lambda text, kind="host", interrupt=False, citations=None, turn=None: brain.spoken.append((kind, text))
        return brain

    def test_time_check_requires_host_name(self):
        brain = self._brain()
        brain.on_final("预几分钟。")
        self.assertEqual(brain.spoken, [])
        brain.on_final("鲲语，还剩几分钟？")
        self.assertEqual(brain.spoken[0][0], "time_check")

    def test_xiaotai_wake_and_handoff_preserve_legacy_words_and_transcript(self):
        from host.brain import ADDRESS, HANDOFF
        for name in ("小泰", "鲲语"):
            with self.subTest(name=name):
                brain = self._brain()
                utterance = name + "，还剩几分钟？"
                brain.on_final(utterance)
                self.assertEqual(brain.spoken[0][0], "time_check")
                self.assertEqual(brain.transcript[-1]["text"], utterance)
                self.assertIsNotNone(HANDOFF.fullmatch("交给" + name))
                self.assertIsNotNone(HANDOFF.fullmatch("请" + name + "继续主持"))
        self.assertIsNone(ADDRESS.match("小泰山的历史"))
        self.assertIsNone(HANDOFF.fullmatch("交给小泰山"))

    def test_kunyu_homophone_wake_words_reach_answer_branch(self):
        from host.brain import ADDRESS, HOST_NAMES
        from utils.presenter_identity import KUNYU_WAKE_ALIASES

        class InlineWorker:
            def submit(self, fn):
                fn()

        for alias in ("困宇", "困雨", "困语", "昆雨", "坤雨", "坤语", "鲲雨",
                      "昆宇", "会雨", "慧宇", "鲲语", "小泰"):
            with self.subTest(alias=alias):
                self.assertIn(alias, HOST_NAMES)
                utterance = alias + "，请问联调验收定在什么时候？"
                self.assertIsNotNone(ADDRESS.match(utterance))
                brain = self._brain()
                brain.speak = lambda text, kind="host", **kwargs: brain.spoken.append((kind, text))
                brain._make_answer = lambda question: ("联调验收定在周三下午三点。", [])
                with patch("host.brain.ANSWER_WORKER", InlineWorker()):
                    brain.on_final(utterance)
                self.assertEqual(brain.spoken, [("answer", "联调验收定在周三下午三点。")])

        for alias in ("困宇", "困雨", "困语", "昆雨", "坤雨", "坤语", "鲲雨"):
            self.assertIn(alias, KUNYU_WAKE_ALIASES)

        # Homophone aliases must stay whole-token wake words: ordinary speech
        # containing 困/雨/昆/宇 (or a longer word) must not wake the host.
        for utterance in ("我有点困了，雨也下得挺大。", "困雨伞放在门口。",
                          "困宇公司还没回复。", "昆玉河边的风很大。",
                          "小泰山的历史"):
            with self.subTest(utterance=utterance):
                self.assertIsNone(ADDRESS.match(utterance))

    def test_plain_speech_does_not_reset_prompt_count(self):
        brain = self._brain()
        brain.prompt_count = 2
        brain.on_final("大家继续讨论，我补充一点数据权限的事")
        self.assertEqual(brain.prompt_count, 2)

    def test_advance_resets_prompt_count_for_next_item(self):
        brain = self._brain()
        brain.state = "discussing"
        brain.prompt_count = 2
        brain.advance()
        self.assertEqual(brain.prompt_count, 0)

    def test_host_echo_is_ignored(self):
        brain = self._brain()
        brain.on_final("这一项还有什么补充吗？没有的话，我们进入下一项。")
        self.assertEqual(brain.transcript, [])
        self.assertEqual(brain.spoken, [])

    def test_status_exposes_store_meeting_key(self):
        brain = MeetingHost("sid")
        brain.minutes_engine = SimpleNamespace(
            store=SimpleNamespace(meeting_key="20261205-162500-structured"))
        self.assertEqual(
            brain.status()["meeting_key"], "20261205-162500-structured")
        self.assertEqual(
            brain._state_payload()["meeting_key"], "20261205-162500-structured")

    def test_final_before_start_does_not_close_or_answer(self):
        brain = MeetingHost("sid", [{"title": "a", "minutes": 2}])
        brain.minutes_engine = None
        brain.spoken = []
        brain.speak = lambda text, kind="host", interrupt=False, citations=None, turn=None: brain.spoken.append((kind, text))
        brain.on_final("鲲语，散会。")
        self.assertEqual(brain.state, "idle")
        self.assertEqual(brain.transcript, [])
        self.assertEqual(brain.spoken, [])
        self.assertFalse(brain.minutes_path)

    def test_host_echo_does_not_advance_agenda(self):
        brain = self._brain()
        brain.state = "discussing"
        brain.on_final("接下来进入第2项：项目进展同步。")
        self.assertEqual(brain.current, 0)

    def test_discussion_is_not_an_instruction(self):
        brain = self._brain()
        brain.state = "discussing"
        brain.item_started_at = time.time() - 600
        brain.close_meeting = Mock()
        for phrase in ("我们先不要散会。", "下一项的预算谁负责？", "今天的风险比较分散。",
                       "我们先停一下生产线。", "主持人这个岗位还剩几个人？", "我讲完了，下面请张老师说。"):
            brain.on_final(phrase)
        brain.close_meeting.assert_not_called()
        self.assertEqual((brain.spoken, brain.current), ([], 0))

    def test_stop_with_wo_prefix_is_not_mistaken_for_host_echo(self):
        brain = MeetingHost("sid", [{"title": "a", "minutes": 2}])
        brain.minutes_engine = None   # this test only checks the command branch
        brain.state = "discussing"
        brain._speaking = True
        brain._post = Mock()
        brain.on_final("鲲语，我先停一下。")
        self.assertEqual([x["text"] for x in brain.transcript], ["鲲语，我先停一下。"])
        self.assertFalse(brain._speaking)
        self.assertIn("interrupt", [x.get("kind") for x in brain.host_log])
        brain._post.assert_called_once()

    def test_handoff_after_timeout_mentions_next_topic(self):
        brain = self._brain()
        brain.state = "discussing"
        brain.item_started_at = time.time() - 600
        brain.on_final("以上是我的汇报。")
        self.assertEqual(brain.spoken[0][0], "prompt")
        self.assertIn("转到b", brain.spoken[0][1])
        self.assertEqual(brain.current, 0)

    def test_agenda_comes_from_meeting_state(self):
        brain = self._brain()
        brain.on_final("鲲语，请你先介绍一下今天的议程。")
        self.assertEqual(brain.spoken[0][0], "answer")
        self.assertIn("a、b", brain.spoken[0][1])

    def test_new_voice_cancels_handoff_before_playback(self):
        brain = MeetingHost("sid")
        brain.state = "discussing"
        brain._post = Mock()
        brain._wait_speaking_done = Mock()
        brain.on_final("我说完了。")
        brain.on_delta("我还想补充一点")  # ASR 给出 partial：真的有人接话
        brain._say_queue.join()
        brain._post.assert_not_called()

    def test_noise_frame_does_not_cancel_queued_handoff(self):
        # 帧级“有声”可能只是底噪或主持人自己的回放；让它作废待播台词，
        # 现场就是“界面在主持、却一句都没有声音”的静默答案。
        brain = MeetingHost("sid")
        brain.state = "discussing"
        brain._post = Mock()
        brain._wait_speaking_done = Mock()
        brain.on_final("我说完了。")
        brain.note_audio_activity()
        brain._say_queue.join()
        self.assertEqual(brain._post.call_count, 1)

    def test_slow_answer_does_not_block_listening_or_interrupt_next_speaker(self):
        brain = MeetingHost("sid")
        brain.state = "discussing"
        entered, release = threading.Event(), threading.Event()

        def delayed_answer(question):
            entered.set()
            release.wait(2)
            return "旧回答", []

        brain._make_answer = delayed_answer
        brain.speak = Mock()
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=1) as executor, patch("host.brain.ANSWER_WORKER", executor):
            brain.on_final("鲲语，目前最大的风险你怎么看？")
            self.assertTrue(entered.wait(2))
            brain.on_final("风险这块我来补充。")
            release.set()
        brain.speak.assert_not_called()

    def test_real_next_item_command_still_advances(self):
        brain = self._brain()
        brain.state = "discussing"
        brain.on_final("好，我们进入下一项。")
        self.assertEqual(brain.current, 1)


if __name__ == "__main__":
    unittest.main()
