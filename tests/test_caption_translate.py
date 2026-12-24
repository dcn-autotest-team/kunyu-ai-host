"""Unit tests for incremental bilingual-caption translation (#328).

Run from repo root:
    python -m unittest tests.test_caption_translate -v
"""
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import requests

from host import translate, vocab


class FakeClock:
    def __init__(self, now=1000.0):
        self.now = float(now)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += float(seconds)


class FakeLLM:
    def __init__(self, replies=None):
        self.calls = []
        self.replies = list(replies or [])

    def __call__(self, messages, timeout):
        self.calls.append(list(messages))
        if not self.replies:
            return "Kunyu is the host of this meeting."
        return self.replies.pop(0)


class FailLLM:
    def __init__(self, exc=None, fail_times=None):
        self.calls = 0
        self.exc = exc
        self.remaining = fail_times

    def __call__(self, messages, timeout):
        self.calls += 1
        if self.remaining is None or self.remaining > 0:
            if self.remaining is not None:
                self.remaining -= 1
            raise self.exc or RuntimeError("llm unavailable")
        return "Kunyu is the host of this meeting."


class CaptionTranslateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="caption-translate-")
        self.patch = mock.patch.object(vocab, "VOCAB_DIR", Path(self.tmp.name))
        self.patch.start()
        vocab.set_active_meeting(None)
        vocab.save_global([
            {"term": "鲲语", "translations": {"en": "Kunyu"}},
        ])
        self.clock = FakeClock()

    def tearDown(self):
        vocab.set_active_meeting(None)
        self.patch.stop()
        self.tmp.cleanup()

    def _engine(self, llm=None, **kwargs):
        kwargs.setdefault("clock", self.clock)
        kwargs.setdefault("llm", llm or FakeLLM())
        return translate.Translator(**kwargs)

    # ── happy path + glossary ───────────────────────────────────────
    def test_term_line_carries_locked_rendering_and_uses_it(self):
        llm = FakeLLM(["Kunyu is the host of this meeting."])
        engine = self._engine(llm)
        result = engine.translate("鲲语是本次会议的主持人。", "en", meeting_id="m1")
        self.assertFalse(result["translation_unavailable"])
        self.assertIn("Kunyu", result["translation"])
        self.assertTrue(result["terms_enforced"])
        self.assertEqual(result["terms"][0]["translation"], "Kunyu")
        # 提示词真实带上了锁定译法，不是只做展示。
        prompt = llm.calls[0][1]["content"]
        self.assertIn("must_translate_as", prompt)
        self.assertIn("Kunyu", prompt)

    def test_term_mismatch_is_visible_not_silent(self):
        llm = FakeLLM(["The host welcomes everyone.", "The host welcomes everyone."])
        engine = self._engine(llm)
        result = engine.translate("鲲语欢迎大家。", "en", meeting_id="m1")
        self.assertFalse(result["translation_unavailable"])
        self.assertFalse(result["terms_enforced"])
        self.assertEqual(result["reason"], "term_not_enforced")
        self.assertEqual(len(llm.calls), 2)  # one strict retry, then report the fact

    # ── cache / vocabulary version ─────────────────────────────────
    def test_same_line_twice_hits_cache_with_zero_time(self):
        llm = FakeLLM(["Kunyu is the host."])
        engine = self._engine(llm)
        first = engine.translate("鲲语是主持人。", "en", meeting_id="m1")
        second = engine.translate("鲲语是主持人。", "en", meeting_id="m1")
        self.assertFalse(first["cached"])
        self.assertTrue(second["cached"])
        self.assertEqual(second["elapsed_ms"], 0.0)
        self.assertEqual(len(llm.calls), 1)
        self.assertEqual(engine.circuit_status()["cache"]["hits"], 1)

    def test_whitespace_normalization_makes_the_same_cache_key(self):
        llm = FakeLLM(["Kunyu is the host."])
        engine = self._engine(llm)
        engine.translate("鲲语  是主持人。", "en", meeting_id="m1")
        result = engine.translate(" 鲲语 是主持人。 ", "en", meeting_id="m1")
        self.assertTrue(result["cached"])
        self.assertEqual(len(llm.calls), 1)

    def test_vocabulary_change_invalidates_the_cache(self):
        llm = FakeLLM(["Kunyu is the host.", "Kunyu is the host."])
        engine = self._engine(llm)
        engine.translate("鲲语是主持人。", "en", meeting_id="m1")
        vocab.save_global([
            {"term": "鲲语", "translations": {"en": "Kunyu"}},
            {"term": "昇腾", "translations": {"en": "Ascend"}},
        ])
        second = engine.translate("鲲语是主持人。", "en", meeting_id="m1")
        self.assertFalse(second["cached"])
        self.assertEqual(len(llm.calls), 2)
        self.assertNotEqual(second["vocab_version"], "")

    def test_different_language_does_not_reuse_the_cache(self):
        llm = FakeLLM(["Kunyu is the host.", "Kunyu wa host desu."])
        engine = self._engine(llm)
        engine.translate("鲲语是主持人。", "en", meeting_id="m1")
        result = engine.translate("鲲语是主持人。", "ja", meeting_id="m1")
        self.assertFalse(result["cached"])
        self.assertEqual(result["lang"], "ja")
        self.assertEqual(len(llm.calls), 2)

    # ── degradation / partial / caps ───────────────────────────────
    def test_llm_failure_keeps_original_without_raising(self):
        engine = self._engine(FailLLM(requests.Timeout("slow")))
        result = engine.translate("鲲语是主持人。", "en", meeting_id="m1")
        self.assertTrue(result["translation_unavailable"])
        self.assertEqual(result["translation"], "")
        self.assertEqual(result["original"], "鲲语是主持人。")
        self.assertEqual(result["reason"], "timeout")
        status = engine.circuit_status()
        self.assertEqual(status["state"], "closed")
        self.assertEqual(status["failures"], 1)

    def test_one_bad_line_does_not_block_the_next(self):
        llm = FailLLM(fail_times=1)
        engine = self._engine(llm)
        bad = engine.translate("第一句。", "en", meeting_id="m1")
        good = engine.translate("鲲语是主持人。", "en", meeting_id="m1")
        self.assertTrue(bad["translation_unavailable"])
        self.assertFalse(good["translation_unavailable"])
        self.assertIn("Kunyu", good["translation"])

    def test_failure_is_not_cached_and_retry_reaches_llm(self):
        llm = FailLLM(fail_times=1)
        engine = self._engine(llm)
        first = engine.translate("鲲语是主持人。", "en", meeting_id="m1")
        self.assertTrue(first["translation_unavailable"])
        retry = engine.translate("鲲语是主持人。", "en", meeting_id="m1")
        self.assertFalse(retry["translation_unavailable"])
        self.assertFalse(retry["cached"])
        self.assertIn("Kunyu", retry["translation"])
        self.assertEqual(llm.calls, 2)

    def test_partial_is_never_sent_to_the_model(self):
        llm = FakeLLM()
        engine = self._engine(llm)
        result = engine.translate("鲲语是", "en", meeting_id="m1", final=False)
        self.assertTrue(result["translation_unavailable"])
        self.assertEqual(result["reason"], "partial_skipped")
        self.assertEqual(llm.calls, [])

    def test_per_meeting_cap_stops_calls_and_is_counted(self):
        llm = FakeLLM(["First.", "Second."])
        engine = self._engine(llm, max_per_meeting=2)
        engine.translate("第一句。", "en", meeting_id="m1")
        engine.translate("第二句。", "en", meeting_id="m1")
        third = engine.translate("第三句。", "en", meeting_id="m1")
        self.assertTrue(third["translation_unavailable"])
        self.assertEqual(third["reason"], "meeting_cap")
        self.assertEqual(len(llm.calls), 2)
        self.assertEqual(engine.circuit_status()["capped_meetings"], 1)
        # Another meeting keeps its own budget.
        other = engine.translate("另一场第一句。", "en", meeting_id="m2")
        self.assertFalse(other["translation_unavailable"])

    def test_invalid_language_is_rejected(self):
        with self.assertRaises(translate.InvalidLanguage):
            translate.canonical_lang("xx")
        with self.assertRaises(translate.InvalidLanguage):
            translate.Translator().translate("你好", "xx")

    def test_language_aliases_normalize(self):
        self.assertEqual(translate.canonical_lang("zh-CN"), "zh-Hans")
        self.assertEqual(translate.canonical_lang("zh_TW"), "zh-Hant")
        self.assertEqual(translate.canonical_lang("EN"), "en")

    # ── breaker ─────────────────────────────────────────────────────
    def test_three_failures_open_circuit_and_fourth_sends_nothing(self):
        llm = FailLLM()
        engine = self._engine(llm, failure_threshold=3, cooldown=60.0)
        for i in range(3):
            result = engine.translate("第%d句。" % i, "en", meeting_id="m1")
            self.assertTrue(result["translation_unavailable"])
        status = engine.circuit_status()
        self.assertEqual(status["state"], "open")
        self.assertEqual(status["failures"], 3)
        self.assertEqual(status["opened_at"], self.clock.now)
        fourth = engine.translate("第4句。", "en", meeting_id="m1")
        self.assertEqual(fourth["reason"], "circuit_open")
        self.assertEqual(llm.calls, 3)

    def test_after_cooldown_a_probe_is_attempted_then_closed(self):
        llm = FailLLM(fail_times=3)
        engine = self._engine(llm, failure_threshold=3, cooldown=60.0)
        for i in range(3):
            engine.translate("第%d句。" % i, "en", meeting_id="m1")
        engine.translate("被熔断的一句。", "en", meeting_id="m1")
        self.assertEqual(llm.calls, 3)
        self.clock.advance(61)
        probe = engine.translate("恢复探测句。", "en", meeting_id="m1")
        self.assertEqual(llm.calls, 4)  # the probe really hit the endpoint
        self.assertFalse(probe["translation_unavailable"])
        self.assertEqual(engine.circuit_status()["state"], "closed")

    def test_failed_probe_reopens_the_circuit_for_another_cooldown(self):
        llm = FailLLM()
        engine = self._engine(llm, failure_threshold=3, cooldown=60.0)
        for i in range(3):
            engine.translate("第%d句。" % i, "en", meeting_id="m1")
        self.clock.advance(61)
        engine.translate("探测失败句。", "en", meeting_id="m1")
        self.assertEqual(engine.circuit_status()["state"], "open")
        self.assertEqual(engine.circuit_status()["opened_at"], self.clock.now)
        self.clock.advance(30)
        blocked = engine.translate("冷却中。", "en", meeting_id="m1")
        self.assertEqual(blocked["reason"], "circuit_open")

    def test_disabled_switch_returns_original(self):
        engine = self._engine(enabled=False)
        result = engine.translate("鲲语是主持人。", "en", meeting_id="m1")
        self.assertTrue(result["translation_unavailable"])
        self.assertEqual(result["reason"], "translation_disabled")
        self.assertEqual(engine.circuit_status()["state"], "disabled")
        self.assertEqual(engine.circuit_status()["requests"], 0)

    def test_empty_text_is_rejected(self):
        with self.assertRaises(ValueError):
            translate.Translator().translate("   ", "en")

    # ── in-flight generations / cache invalidation ──────────────────
    def test_failed_generation_waiter_does_not_read_later_retry_cache(self):
        release_failure = threading.Event()
        waiter_entered = threading.Event()
        allow_waiter = threading.Event()
        calls = []

        def llm(messages, timeout):
            calls.append(1)
            if len(calls) == 1:
                release_failure.wait(2)
                raise TimeoutError("slow timeout")
            return "Kunyu is the host."

        engine = self._engine(llm=llm, timeout=1.0)

        class ControlledEvent:
            def __init__(self):
                self._set = threading.Event()

            def set(self):
                self._set.set()

            def wait(self, timeout=None):
                waiter_entered.set()
                self._set.wait(timeout)
                allow_waiter.wait(timeout)
                return True

        class ControlledFlight(translate._Flight):
            __slots__ = ("controlled",)

            def __init__(self, generation):
                super().__init__(generation)
                self.controlled = ControlledEvent()
                self.event = self.controlled

        leader_result = {}
        waiter_result = {}

        def run_leader():
            leader_result.update(
                engine.translate("鲲语是主持人。", "en", meeting_id="m1"))

        def run_waiter():
            waiter_result.update(
                engine.translate("鲲语是主持人。", "en", meeting_id="m1"))

        with mock.patch.object(translate, "_Flight", ControlledFlight):
            leader = threading.Thread(target=run_leader)
            leader.start()
            deadline = time.time() + 2
            while not calls and time.time() < deadline:
                time.sleep(0.01)
            self.assertTrue(calls)
            waiter = threading.Thread(target=run_waiter)
            waiter.start()
            self.assertTrue(waiter_entered.wait(2))
            release_failure.set()
            leader.join(2)
            self.assertFalse(leader.is_alive())
            # Second-generation retry succeeds while the old waiter is held.
            retry = engine.translate("鲲语是主持人。", "en", meeting_id="m1")
            self.assertFalse(retry["translation_unavailable"])
            self.assertFalse(retry["cached"])
            allow_waiter.set()
            waiter.join(2)
            self.assertFalse(waiter.is_alive())

        self.assertTrue(leader_result["translation_unavailable"])
        self.assertTrue(waiter_result["translation_unavailable"])
        self.assertFalse(waiter_result["cached"])
        self.assertEqual(len(calls), 2)

    def test_clear_cache_detaches_in_flight_flight_and_stale_result(self):
        started = threading.Event()
        release = threading.Event()
        calls = []

        def llm(messages, timeout):
            calls.append(1)
            if len(calls) == 1:
                started.set()
                release.wait(2)
                return "Old generation."
            return "New generation."

        engine = self._engine(llm=llm, timeout=1.0)
        first = {}

        def run_first():
            first.update(
                engine.translate("主持人很专业。", "en", meeting_id="m1"))

        thread = threading.Thread(target=run_first)
        thread.start()
        self.assertTrue(started.wait(2))
        engine.clear_cache()
        # A caller after clear must not join the old-generation flight.
        second = engine.translate("主持人很专业。", "en", meeting_id="m1")
        self.assertFalse(second["translation_unavailable"])
        self.assertFalse(second["cached"])
        self.assertIn("New generation", second["translation"])
        release.set()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        # The old generation must not overwrite the post-clear cache entry.
        cached = engine.peek_cached("主持人很专业。", "en", meeting_id="m1")
        self.assertIsNotNone(cached)
        self.assertIn("New generation", cached["translation"])
        self.assertEqual(len(calls), 2)
        self.assertEqual(
            engine.peek_cached_batch(["主持人很专业。"], "en", meeting_id="m1")[0]
            ["translation"], "New generation.")

    def test_peek_cached_batch_returns_all_or_none(self):
        llm = FakeLLM(["First.", "Second."])
        engine = self._engine(llm)
        self.assertIsNone(
            engine.peek_cached_batch(["第一句。", "第二句。"], "en", meeting_id="m1"))
        engine.translate("第一句。", "en", meeting_id="m1")
        self.assertIsNone(
            engine.peek_cached_batch(["第一句。", "第二句。"], "en", meeting_id="m1"))
        engine.translate("第二句。", "en", meeting_id="m1")
        batch = engine.peek_cached_batch(
            ["第一句。", "第二句。"], "en", meeting_id="m1")
        self.assertEqual([item["translation"] for item in batch],
                         ["First.", "Second."])
        self.assertTrue(all(item["cached"] for item in batch))
        self.assertEqual(len(llm.calls), 2)


if __name__ == "__main__":
    unittest.main()
