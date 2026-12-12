"""Regression tests for the optional conference extensions in host/brain.py.

Every case uses HOST_MINUTES_DISABLED=1 / KB_ENABLED=0 and replaces speak()
with a recorder, so no network, no TTS and no files are touched.
"""
import os
import queue
import time
import unittest
from unittest.mock import patch

from host.brain import MeetingHost


class EventBrainExtensionsTest(unittest.TestCase):
    def make_host(self, agenda=None, event=None, start_at=0):
        env = {
            "HOST_MINUTES_DISABLED": "1",
            "KB_ENABLED": "0",
            "HOST_FLOOR_V2": "0",
        }
        with patch.dict(os.environ, env, clear=False):
            host = MeetingHost(
                "test-session",
                agenda or [
                    {"title": "项目进展", "minutes": 5},
                    {"title": "风险确认", "minutes": 5},
                    {"title": "收尾", "minutes": 2},
                ],
                event=event,
                start_at=start_at,
            )
        host.state = "discussing"
        host.item_started_at = time.time()
        host.spoken = []
        host.speak = lambda text, kind="host", **kwargs: host.spoken.append((text, kind))
        host._post = lambda path, payload: None
        return host

    # ── legacy behavior ───────────────────────────────────────
    def test_legacy_opening_unchanged(self):
        host = self.make_host()
        host.start()
        self.assertEqual(len(host.spoken), 1)
        text, kind = host.spoken[0]
        self.assertEqual(kind, "opening")
        self.assertIn("今天有3项议程", text)
        self.assertIn("现在开始第一项", text)

    def test_legacy_advance_line_unchanged(self):
        host = self.make_host()
        host.start()
        host.advance()
        text, kind = host.spoken[-1]
        self.assertEqual(kind, "advance")
        self.assertIn("接下来进入第2项", text)
        self.assertNotIn("下面有请", text)

    def test_legacy_close_line_unchanged(self):
        host = self.make_host()
        host._finalize_close = lambda timeout=30: None
        host.close_meeting(wait=False)
        text, kind = host.spoken[-1]
        self.assertEqual(kind, "closing")
        self.assertIn("今天的会议到这里", text)

    # ── event pack: opening / closing / scripts ───────────────
    def test_event_opening_used(self):
        host = self.make_host(event={"opening": "这是大会定制开场白。"})
        host.start()
        self.assertEqual(host.spoken[0], ("这是大会定制开场白。", "opening"))

    def test_rundown_uses_first_active_script_only_on_fresh_start(self):
        event = {"rundown_id": "qa-show", "plan_sha256": "a" * 64}
        first = {"id": "cue2", "title": "开场", "minutes": 1, "type": "fixed", "script": "  现场开场词。  "}
        second = {"id": "cue3", "title": "发言", "minutes": 5, "script": "不是开场词。"}
        for pack, cue, offset, expected in [
            (event, first, 0, "现场开场词。"),
            (event, dict(first, type="human"), 0, "现场开场词。"),
            (dict(event, opening="大会定制开场。"), first, 0, "大会定制开场。"),
            ({}, first, 0, "今天有2项议程"),
            ({"rundown_id": "qa-show"}, first, 0, "今天有2项议程"),
            (event, dict(first, id=""), 0, "今天有2项议程"),
            (event, dict(first, script="  "), 0, "今天有2项议程"),
            (event, first, 1, "从第2项继续"),
        ]:
            with self.subTest(pack=pack, cue=cue, offset=offset), patch("threading.Thread.start"):
                host = self.make_host(agenda=[cue, second], event=pack, start_at=offset)
                host.start()
                self.assertEqual(len(host.spoken), 1)
                text, kind = host.spoken[0]
                self.assertEqual(kind, "opening")
                if expected.endswith("。"):
                    self.assertEqual(text, expected)
                else:
                    self.assertIn(expected, text)

    def test_event_closing_used(self):
        host = self.make_host(event={"closing": "这是大会定制收尾词。"})
        host._finalize_close = lambda timeout=30: None
        host.close_meeting(wait=False)
        self.assertEqual(host.spoken[-1], ("这是大会定制收尾词。", "closing"))

    def test_advance_uses_item_script(self):
        host = self.make_host(agenda=[
            {"title": "开场", "minutes": 1, "script": "开场脚本"},
            {"title": "主旨演讲", "minutes": 20, "script": "下面有请李娜博士。"},
        ])
        host.start()
        host.advance()
        self.assertEqual(host.spoken[-1], ("下面有请李娜博士。", "advance"))

    def test_advance_uses_speaker_when_no_script(self):
        host = self.make_host(agenda=[
            {"title": "开场", "minutes": 1},
            {"title": "主旨演讲", "minutes": 20,
             "speaker": "李娜", "speaker_title": "首席科学家"},
        ])
        host.start()
        host.advance()
        text, kind = host.spoken[-1]
        self.assertEqual(kind, "advance")
        self.assertIn("下面有请首席科学家 李娜", text)

    # ── start_at / jump / skip ───────────────────────────────
    def test_start_at_marks_previous_items_skipped(self):
        host = self.make_host(agenda=[
            {"title": "A", "minutes": 1},
            {"title": "B", "minutes": 1},
            {"title": "C", "minutes": 1},
        ], start_at=2)
        self.assertEqual(host.current, 2)
        self.assertEqual([x["status"] for x in host.agenda],
                         ["skipped", "skipped", "active"])
        host.start()
        text, _ = host.spoken[0]
        self.assertIn("从第3项继续", text)

    def test_start_at_clamps_to_last_item(self):
        host = self.make_host(agenda=[
            {"title": "A", "minutes": 1},
            {"title": "B", "minutes": 1},
        ], start_at=99)
        self.assertEqual(host.current, 1)
        self.assertEqual(host.agenda[1]["status"], "active")

    def test_jump_to_forward_marks_statuses_and_speaks_script(self):
        host = self.make_host(agenda=[
            {"title": "A", "minutes": 1, "script": "A词"},
            {"title": "B", "minutes": 1, "script": "B词"},
            {"title": "C", "minutes": 1, "script": "C词"},
        ])
        host.start()
        host.jump_to(2)
        self.assertEqual(host.current, 2)
        self.assertEqual([x["status"] for x in host.agenda],
                         ["done", "done", "active"])
        self.assertEqual(host.spoken[-1], ("C词", "advance"))

    def test_skip_current_marks_skipped_then_advances(self):
        host = self.make_host(agenda=[
            {"title": "A", "minutes": 1},
            {"title": "B", "minutes": 1},
        ])
        host.start()
        host.skip_current()
        self.assertEqual(host.current, 1)
        self.assertEqual(host.agenda[0]["status"], "skipped")
        self.assertEqual(host.agenda[1]["status"], "active")

    # ── mute / unmute / standby ──────────────────────────────
    def test_mute_drops_automatic_lines_but_allows_manual(self):
        host = self.make_host()
        # make_host replaces speak() with a recorder; this case needs the real
        # method to exercise the mute gate.
        host.speak = MeetingHost.speak.__get__(host, MeetingHost)
        # Replace the queue so the idle worker can't consume the test items.
        host._say_queue = queue.Queue()
        host._say_queue.put(("first", "answer", False, [], None))
        host._say_queue.put(("second", "prompt", False, [], None))
        result = host.mute()
        self.assertTrue(host._muted)
        self.assertEqual(result["drained"], 2)
        with patch.object(host._say_queue, "put") as put:
            host.speak("auto answer", kind="answer")
            put.assert_not_called()
            host.speak("manual line", kind="manual")
            put.assert_called_once()
        host.unmute()
        self.assertFalse(host._muted)

    def test_standby_records_but_ignores_voice_commands(self):
        host = self.make_host()
        host.set_standby(True)
        host.on_final("我们进入下一项")
        self.assertTrue(host._standby)
        self.assertEqual(host.current, 0)
        self.assertEqual(len(host.transcript), 1)
        self.assertEqual(host.spoken, [])

    def test_wake_word_and_allow_flags(self):
        host = self.make_host(event={"operator": {
            "wake_word_required": True,
            "allow_voice_advance": False,
        }})
        host.on_final("我们进入下一项")
        self.assertEqual(host.current, 0)
        host.on_final("鲲语，下一项")
        self.assertEqual(host.current, 0)
        host.event["operator"]["allow_voice_advance"] = True
        host.on_final("鲲语，下一项")
        self.assertEqual(host.current, 1)

    # ── Q&A policy ────────────────────────────────────────────
    def test_strict_qa_does_not_fall_back_to_common_sense(self):
        host = self.make_host(event={"qa": {"mode": "strict"}})
        text, citations = host._make_answer("今天天气怎么样")
        self.assertEqual(citations, [])
        self.assertIn("记下来", text)

    def test_faq_and_sensitive_topic(self):
        host = self.make_host(event={"qa": {
            "mode": "strict",
            "faq": [{"q": "几点开始", "a": "九点开始。"}],
            "sensitive_topics": ["价格"],
        }})
        self.assertEqual(host._make_answer("几点开始")[0], "九点开始。")
        text, _ = host._make_answer("价格是多少")
        self.assertIn("敏感", text)

    # ── update_agenda / status ───────────────────────────────
    def test_update_agenda_preserves_conference_fields(self):
        host = self.make_host(agenda=[{
            "title": "主旨演讲", "minutes": 20,
            "script": "下面有请李娜。", "speaker": "李娜",
            "speaker_title": "首席科学家", "cue": "灯光起",
        }])
        host.update_agenda([{"title": "主旨演讲", "minutes": 25}])
        item = host.agenda[0]
        self.assertEqual(item["minutes"], 25)
        self.assertEqual(item["script"], "下面有请李娜。")
        self.assertEqual(item["speaker"], "李娜")
        self.assertEqual(item["speaker_title"], "首席科学家")
        self.assertEqual(item["cue"], "灯光起")

    def test_draft_answer_returns_text_without_speaking(self):
        host = self.make_host(event={"qa": {
            "mode": "strict",
            "faq": [{"q": "几点开始", "a": "九点开始。"}],
        }})
        draft = host.draft_answer("几点开始")
        self.assertEqual(draft["text"], "九点开始。")
        self.assertEqual(host.spoken, [])
        self.assertEqual(host.host_log, [])

    def test_draft_answer_requires_running_meeting(self):
        host = self.make_host()
        host.state = "closed"
        with self.assertRaises(ValueError):
            host.draft_answer("几点开始")

    def test_status_exposes_console_fields(self):
        host = self.make_host(agenda=[
            {"title": "A", "minutes": 10},
            {"title": "B", "minutes": 5},
        ])
        host.start()
        host._muted = True
        host._standby = True
        status = host.status()
        self.assertTrue(status["muted"])
        self.assertTrue(status["standby"])
        self.assertEqual(status["next_title"], "B")
        self.assertEqual(status["next"]["title"], "B")
        self.assertIsNotNone(status["item_started_at"])
        self.assertIsInstance(status["item_remaining_sec"], int)

    def test_event_agenda_is_fallback_when_agenda_arg_missing(self):
        env = {"HOST_MINUTES_DISABLED": "1", "KB_ENABLED": "0", "HOST_FLOOR_V2": "0"}
        with patch.dict(os.environ, env, clear=False):
            host = MeetingHost("test-session", agenda=None, event={"agenda": [
                {"title": "大会开场", "minutes": 2, "script": "欢迎大家。"},
                {"title": "主旨演讲", "minutes": 20},
            ]})
        self.assertEqual([x["title"] for x in host.agenda], ["大会开场", "主旨演讲"])
        self.assertEqual(host.agenda[0]["script"], "欢迎大家。")

    def test_script_echo_is_not_a_voice_command(self):
        host = self.make_host(agenda=[
            {"title": "A", "minutes": 1, "script": "现在进入下一项"},
        ])
        host.state = "discussing"
        host.on_final("现在进入下一项")
        self.assertEqual(host.current, 0)
        self.assertEqual(len(host.transcript), 1)

    def test_jump_interrupts_current_speech(self):
        host = self.make_host(agenda=[
            {"title": "A", "minutes": 1},
            {"title": "B", "minutes": 1},
        ])
        host.start()
        host._speaking = True
        called = []
        host.interrupt = lambda: called.append(True)
        host.jump_to(1)
        self.assertEqual(called, [True])
        self.assertEqual(host.current, 1)

    def test_jump_blocks_immediate_voice_advance(self):
        host = self.make_host(agenda=[
            {"title": "A", "minutes": 1},
            {"title": "B", "minutes": 1},
            {"title": "C", "minutes": 1},
        ])
        host.start()
        host.jump_to(1)
        host.on_final("下一项")
        self.assertEqual(host.current, 1)

    def test_standby_stops_current_and_clears_queue(self):
        host = self.make_host()
        host._say_queue = queue.Queue()
        host._say_queue.put(("queued", "answer", False, [], None))
        host.set_standby(True)
        self.assertTrue(host._standby)
        self.assertEqual(host._say_queue.qsize(), 0)


if __name__ == "__main__":
    unittest.main()
