"""Unit tests for avatars/fixed_cache_prebuild.py (no app/network/GPU)."""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from avatars import fixed_cache_prebuild as prebuild_mod
from avatars.fixed_cache_store import SAMPLE_RATE, ClipStore, normalize_text
from tests.test_fixed_cache import _make_mp4


def _seed(items):
    return [{"kind": k, "text": t} for k, t in items]


def _fake_synth(text: str):
    return np.full(SAMPLE_RATE, 0.1, dtype=np.float32)


def _fake_render(audio):
    return _make_mp4(audio.size), 0.01


def _idle_guard(app_url, allow_unknown):
    return {"ok": True, "running": False, "state": "idle"}


def _live_guard(app_url, allow_unknown):
    raise SystemExit("refuse: meeting live")


class SourceLoadTest(unittest.TestCase):
    def test_seed_dedupes_normalized_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            seed = Path(tmp) / "seed.json"
            seed.write_text(json.dumps(_seed([
                ("opening", "各位好"),
                ("opening", " 各位好 "),
                ("closing", "散会"),
            ]), ensure_ascii=False), "utf-8")
            items = prebuild_mod.load_sources(source="seed", seed_file=str(seed))
            self.assertEqual([(i["kind"], i["text"]) for i in items],
                             [("opening", "各位好"), ("closing", "散会")])

    def test_baseline_skips_yield_and_interrupt(self):
        items = prebuild_mod.load_sources(
            source="baseline",
            baseline_file="tests/baseline/20261205_qwen4_f03/e2e.json")
        kinds = [i["kind"] for i in items]
        self.assertEqual(len(items), 9, kinds)
        self.assertNotIn("yield", kinds)
        self.assertNotIn("interrupt", kinds)

    def test_cache_source_filters_avatar_and_voice(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ClipStore(tmp)
            for text, voice in (("固定句一", "v1"), ("固定句二", "v2")):
                audio = np.zeros(SAMPLE_RATE, dtype=np.float32)
                store.write(kind="opening", text=text, avatar_id="a1",
                            voice=voice, audio16k=audio,
                            mp4_bytes=_make_mp4(audio.size), force=True)
            # A different avatar must not leak into the source list.
            store.write(kind="opening", text="别的形象", avatar_id="a2",
                        voice="v1", audio16k=np.zeros(SAMPLE_RATE, np.float32),
                        mp4_bytes=_make_mp4(SAMPLE_RATE), force=True)
            items = prebuild_mod.load_sources(
                source="cache", avatar_id="a1", source_dir=tmp, source_voice="v1")
            self.assertEqual([i["text"] for i in items], ["固定句一"])


class PrebuildTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = self.tmpdir.name
        self.cache = str(Path(self.root) / "cache")
        self.items = _seed([("opening", "各位好"), ("closing", "散会")])

    def tearDown(self):
        self.tmpdir.cleanup()

    def _run(self, **kwargs):
        params = dict(avatar_id="wave_stage_man", voice="yanwh",
                      items=self.items, cache_dir=self.cache,
                      synth_fn=_fake_synth, render_fn=_fake_render,
                      guard_fn=_idle_guard, prune=False)
        params.update(kwargs)
        return prebuild_mod.prebuild(**params)

    def test_builds_missing_and_skips_existing_idempotently(self):
        store = ClipStore(self.cache)
        audio = np.zeros(SAMPLE_RATE, dtype=np.float32)
        store.write(kind="opening", text="各位好", avatar_id="wave_stage_man",
                    voice="yanwh", audio16k=audio,
                    mp4_bytes=_make_mp4(audio.size), force=True)

        first = self._run()
        self.assertEqual(len(first["skipped"]), 1, first)
        self.assertEqual(len(first["built"]), 1, first)
        self.assertEqual(first["failed"], [])
        built = ClipStore(self.cache).lookup(
            kind="closing", text="散会", avatar_id="wave_stage_man",
            voice="yanwh", check_video=True)
        self.assertIsNotNone(built)
        self.assertEqual(built.meta.voice, "yanwh")

        second = self._run()
        self.assertEqual(len(second["skipped"]), 2, second)
        self.assertEqual(second["built"], [])

    def test_dry_run_does_not_synthesize_or_write(self):
        calls = []

        def synth(text):
            calls.append(text)
            return _fake_synth(text)

        result = self._run(dry_run=True, synth_fn=synth)
        self.assertEqual(result["built"], [])
        self.assertEqual(len(result["planned"]), 2, result)
        self.assertEqual(calls, [])
        self.assertFalse(Path(self.cache).exists())

    def test_refuses_live_meeting_before_building(self):
        with self.assertRaises(SystemExit):
            self._run(guard_fn=_live_guard)

    def test_guard_is_rechecked_for_each_line(self):
        calls = []

        def guard(app_url, allow_unknown):
            calls.append(allow_unknown)
            return {"ok": True}

        result = self._run(guard_fn=guard)
        # once before the batch + once before each line
        self.assertEqual(len(calls), 3, result)
        self.assertEqual(len(result["built"]), 2, result)

    def test_force_rebuilds_existing(self):
        store = ClipStore(self.cache)
        audio = np.zeros(SAMPLE_RATE, dtype=np.float32)
        store.write(kind="opening", text="各位好", avatar_id="wave_stage_man",
                    voice="yanwh", audio16k=audio,
                    mp4_bytes=_make_mp4(audio.size), force=True)
        result = self._run(force=True)
        self.assertEqual(len(result["built"]), 2, result)
        self.assertEqual(result["skipped"], [])

    def test_consecutive_failures_abort_batch(self):
        def bad_render(audio):
            raise RuntimeError("render down")

        result = self._run(render_fn=bad_render, max_failures=2)
        self.assertEqual(len(result["failed"]), 2, result)
        self.assertIn("aborted", result)

    def test_progress_callback_reports_every_item(self):
        events = []
        first = self._run(progress_fn=events.append)
        self.assertEqual([e["done"] for e in events], [1, 2], first)
        self.assertEqual([e["status"] for e in events], ["built", "built"], first)
        events.clear()
        self._run(progress_fn=events.append)
        self.assertEqual([e["status"] for e in events], ["skipped", "skipped"])

    def test_main_dry_run_json_and_exit_zero(self):
        seed = Path(self.root) / "seed.json"
        seed.write_text(json.dumps(_seed([("opening", "各位好")]),
                                   ensure_ascii=False), "utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = prebuild_mod.main([
                "--from", "seed", "--seed-file", str(seed),
                "--avatar", "wave_stage_man", "--voice", "yanwh",
                "--cache-dir", self.cache, "--no-idle-guard", "--dry-run",
            ])
        payload = json.loads(out.getvalue())
        self.assertEqual(rc, 0)
        self.assertEqual(len(payload["planned"]), 1, payload)
        self.assertEqual(payload["source_lines"], 1)
        self.assertFalse(Path(self.cache).exists())

    def test_audio_only_skips_render_and_writes_audio_clip(self):
        called = []

        def render(audio):
            called.append(True)
            raise AssertionError("audio-only build must not call render")

        result = self._run(audio_only=True, render_fn=render)
        self.assertEqual(called, [])
        self.assertEqual(len(result["built"]), 2, result)
        self.assertTrue(result["audio_only"])
        store = ClipStore(self.cache)
        clip = store.lookup(kind="opening", text="各位好",
                            avatar_id="wave_stage_man", voice="yanwh",
                            audio_only=True)
        self.assertIsNotNone(clip)
        self.assertTrue(clip.meta.audio_only)
        self.assertFalse(clip.video_path.exists())

    def test_audio_only_long_line_builds_segments_and_parent(self):
        text = ("第一句测试内容需要足够长才能触发句子级缓存拆分以免整句等待。"
                "第二句测试内容也需要足够长才能触发句子级缓存拆分并后台补齐。")
        result = self._run(items=_seed([("opening", text)]),
                           audio_only=True,
                           render_fn=lambda _: (_ for _ in ()).throw(
                               AssertionError("render called")))
        self.assertEqual(len(result["built"]), 1, result)
        self.assertEqual(result["built"][0]["audio_only"], True)
        store = ClipStore(self.cache)
        full = store.lookup(kind="opening", text=text,
                            avatar_id="wave_stage_man", voice="yanwh",
                            audio_only=True)
        self.assertIsNotNone(full)
        self.assertAlmostEqual(full.meta.audio_sec, 2.0, places=2)
        self.assertIsNotNone(store.lookup(
            kind="opening", text="第一句测试内容需要足够长才能触发句子级缓存拆分以免整句等待。",
            avatar_id="wave_stage_man", voice="yanwh",
            audio_only=True, segment=True))

if __name__ == "__main__":
    unittest.main()
