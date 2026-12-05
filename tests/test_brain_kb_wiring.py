"""brain × KB warm/prefetch 接线测试：fake provider，不联网、不依赖 150。"""
import os
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from host.brain import MeetingHost

AGENDA = [
    {"title": "项目进展同步", "minutes": 5},
    {"title": "风险确认", "minutes": 5},
    {"title": "收尾", "minutes": 2},
]


class FakeKB:
    def __init__(self, block_warm=False, raise_warm=False, raise_prefetch=False):
        self.block_warm = block_warm
        self.raise_warm = raise_warm
        self.raise_prefetch = raise_prefetch
        self.warm_calls = []
        self.prefetch_calls = []
        self.warm_started = threading.Event()
        self.warm_release = threading.Event()
        self.warm_done = threading.Event()
        self.prefetch_done = threading.Event()

    def warm(self, meeting_id):
        self.warm_calls.append(meeting_id)
        self.warm_started.set()
        if self.block_warm:
            self.warm_release.wait(2.0)
        self.warm_done.set()
        if self.raise_warm:
            raise RuntimeError("fake warm failure")
        return {"ready": True, "chunks": 0}

    def prefetch(self, meeting_id, queries, ttl_s=300, **kwargs):
        self.prefetch_calls.append((meeting_id, list(queries), ttl_s))
        self.prefetch_done.set()
        if self.raise_prefetch:
            raise RuntimeError("fake prefetch failure")
        return {"ready": True, "queued": len(queries)}


class BrainKBWiringTest(unittest.TestCase):
    def make_host(self, kb=None):
        env = {
            "HOST_FLOOR_V2": "0",
            "HOST_MINUTES_DISABLED": "1",
            "KB_ENABLED": "0",
        }
        with patch.dict(os.environ, env, clear=False):
            host = MeetingHost("test-session", agenda=[dict(x) for x in AGENDA],
                               meeting_id="m-test")
        host.kb = kb
        host.spoken = []
        host.speak = lambda text, kind="host", interrupt=False, citations=None, turn=None: \
            host.spoken.append((kind, text))
        return host

    def test_warm_runs_in_background_and_start_is_not_blocked(self):
        kb = FakeKB(block_warm=True)
        host = self.make_host(kb)
        started = time.time()
        host.start()
        elapsed = time.time() - started
        self.assertLess(elapsed, 1.0)
        self.assertTrue(kb.warm_started.wait(1.0))
        # 开场白已经入队，不等待 warm
        self.assertTrue(host.spoken)
        self.assertFalse(kb.warm_done.is_set())
        kb.warm_release.set()
        self.assertTrue(kb.warm_done.wait(1.0))
        self.assertEqual(kb.warm_calls, ["m-test"])

    def test_warm_failure_is_silent(self):
        kb = FakeKB(raise_warm=True)
        host = self.make_host(kb)
        host.start()
        self.assertTrue(kb.warm_done.wait(1.0))
        self.assertIsNone(host.error)
        self.assertEqual(kb.warm_calls, ["m-test"])
        self.assertEqual(host.state, "discussing")

    def test_advance_prefetches_two_to_three_queries(self):
        kb = FakeKB()
        host = self.make_host(kb)
        host.state = "discussing"
        host.agenda[0]["status"] = "active"
        host.item_started_at = time.time()
        host.advance()
        self.assertTrue(kb.prefetch_done.wait(1.0))
        self.assertEqual(len(kb.prefetch_calls), 1)
        meeting_id, queries, ttl_s = kb.prefetch_calls[0]
        self.assertEqual(meeting_id, "m-test")
        self.assertEqual(ttl_s, 300)
        self.assertGreaterEqual(len(queries), 2)
        self.assertLessEqual(len(queries), 3)
        title = host.agenda[host.current]["title"]
        self.assertEqual(queries[0], title)
        self.assertIn(title + "关键数字 负责人 时间 风险", queries)

    def test_prefetch_failure_is_silent(self):
        kb = FakeKB(raise_prefetch=True)
        host = self.make_host(kb)
        host.state = "discussing"
        host.agenda[0]["status"] = "active"
        host.item_started_at = time.time()
        host.advance()
        self.assertTrue(kb.prefetch_done.wait(1.0))
        self.assertIsNone(host.error)
        self.assertEqual(host.state, "discussing")

    def test_no_kb_provider_does_not_crash(self):
        host = self.make_host(None)
        host.start()
        host.advance()
        self.assertEqual(host.state, "discussing")


if __name__ == "__main__":
    unittest.main()
