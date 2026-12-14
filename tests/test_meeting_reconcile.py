"""#261 登记记录孤儿对账：runner 没了但记录还 live 时必须能自动收盘。

复现背景：收尾阶段再点一次「推进」曾让 runner 停掉、brain 置 closed，而登记记录
停在 `live/ended_at=null`；此后 `/api/meeting/prepare|start` 永久 409，
`/api/host/close` 只回 400 `host is not running`，只能手改
`meeting_host/meetings/<instance_id>.json` 才能恢复。

这里用真实 `MeetingRegistry`（临时目录）钉住三种对账判据：
- runner 不存在 / 已 closed / 已换成另一场 → 记录是孤儿，必须收盘；
- runner 仍 discussing/closing 且是同一场 → 不能动；
- `starting` 是预约，本来就没有 runner，不能当孤儿。
"""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from server import meeting_reconcile
from server.meeting_registry import MeetingRegistry


class Brain:
    def __init__(self, state="closed", meeting_id=None, sessionid=None):
        self.state = state
        self.meeting_id = meeting_id
        self.sessionid = sessionid


class ReconcileTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.registry = MeetingRegistry(Path(tmp.name))

    def _live(self, instance_id="abc12345", **kwargs):
        self.registry.create(instance_id=instance_id, state="live",
                             agenda=[{"title": "议题", "minutes": 1}], **kwargs)
        return self.registry.get(instance_id)

    def _starting(self, instance_id="start1234"):
        self.registry.create(instance_id=instance_id, state="starting", starts_at=None,
                             agenda=[{"title": "议题", "minutes": 1}])
        return self.registry.get(instance_id)

    # ── 判据 ──────────────────────────────────────────────
    def test_stale_reason_matrix(self):
        record = {"instance_id": "abc12345", "state": "live"}
        # brain 为 None 不能证明 runner 已死：不判孤儿（交给启动对账）
        self.assertIsNone(meeting_reconcile.stale_reason(record, brain=None))
        self.assertIn("brain=closed",
                      meeting_reconcile.stale_reason(record, brain=Brain("closed", "abc12345")))
        self.assertIsNone(meeting_reconcile.stale_reason(
            record, brain=Brain("discussing", "abc12345")))
        self.assertIsNone(meeting_reconcile.stale_reason(
            record, brain=Brain("closing", "abc12345")))
        self.assertIn("另一场", meeting_reconcile.stale_reason(
            record, brain=Brain("discussing", "def67890")))
        # starting 不是孤儿；已 closed 也不用动
        self.assertIsNone(meeting_reconcile.stale_reason(
            {"instance_id": "abc12345", "state": "starting"}, brain=None))
        self.assertIsNone(meeting_reconcile.stale_reason(
            {"instance_id": "abc12345", "state": "closed"}, brain=None))

    # ── reconcile（close 前置 / prepare 闸门用）──────────
    def test_reconcile_does_not_close_without_runner_proof(self):
        # 保守：没有 brain 不收盘（避免误伤正在 start 的会），启动对账负责那种情况。
        self._live()
        self.assertIsNone(meeting_reconcile.reconcile(self.registry, brain=None))
        self.assertEqual(self.registry.active()["state"], "live")

    def test_reconcile_closes_record_when_runner_is_gone(self):
        self._live()
        closed = meeting_reconcile.reconcile(self.registry, brain=Brain("idle", "abc12345"))
        self.assertIsNotNone(closed)
        self.assertEqual(closed["state"], "closed")
        self.assertIsNotNone(closed["ended_at"])
        self.assertIn("brain=idle", closed["reconciled_reason"])
        self.assertIsNone(self.registry.active())

    def test_reconcile_closes_after_runner_went_closed(self):
        self._live()
        closed = meeting_reconcile.reconcile(self.registry,
                                             brain=Brain("closed", "abc12345"))
        self.assertIsNotNone(closed)
        self.assertIsNone(self.registry.active())

    def test_reconcile_keeps_live_meeting_untouched(self):
        self._live()
        self.assertIsNone(meeting_reconcile.reconcile(
            self.registry, brain=Brain("discussing", "abc12345")))
        self.assertEqual(self.registry.active()["state"], "live")

    def test_reconcile_ignores_prepared_meeting_without_runner(self):
        self._starting()
        self.assertIsNone(meeting_reconcile.reconcile(self.registry, brain=None))
        self.assertEqual(self.registry.active()["state"], "starting")

    def test_reconcile_is_idempotent(self):
        self._live()
        first = meeting_reconcile.reconcile(self.registry,
                                            brain=Brain("closed", "abc12345"))
        self.assertIsNotNone(first)
        self.assertIsNone(meeting_reconcile.reconcile(self.registry,
                                                      brain=Brain("closed", "abc12345")))
        self.assertIsNone(self.registry.active())

    def test_reconcile_takes_over_a_new_runner_meeting(self):
        # 旧记录 live + runner 已经是另一场：旧记录收盘，新场不受影响。
        self._live("abc12345")
        closed = meeting_reconcile.reconcile(
            self.registry, brain=Brain("discussing", "def67890"))
        self.assertIsNotNone(closed)
        self.assertEqual(closed["instance_id"], "abc12345")

    # ── 进程启动对账 ─────────────────────────────────────
    def test_startup_close_orphans_closes_live_but_keeps_starting(self):
        self._live("live0001")
        self._live("live0002")
        self._starting("starting01")
        closed = meeting_reconcile.close_orphans(self.registry)
        ids = {c["instance_id"] for c in closed}
        self.assertEqual(ids, {"live0001", "live0002"})
        for record in closed:
            self.assertEqual(record["state"], "closed")
            self.assertIsNotNone(record["ended_at"])
        remaining = self.registry.active()
        self.assertIsNotNone(remaining)
        self.assertEqual(remaining["state"], "starting")

    def test_startup_close_orphans_noop_when_clean(self):
        self.assertEqual(meeting_reconcile.close_orphans(self.registry), [])


if __name__ == "__main__":
    unittest.main()
