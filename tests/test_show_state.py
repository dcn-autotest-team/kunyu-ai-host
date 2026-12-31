"""ShowState 权威状态机单元测试（纯内存/临时文件，不联网）。"""
import asyncio
import base64
import json
import random
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server.show_state import (
    CAPTION_MODES,
    MAX_COMMAND_ID,
    MAX_PREV,
    MAX_RESULTS,
    SCENES,
    ShowCommandError,
    ShowState,
)


class FakeDeliver:
    """最小 deliver 桩：记录 state 推送与 command，不碰网络。

    ``result`` 模拟舞台 ACK 里回传的实际效果（例如 record_start 的
    ``{"recording": true}``）；为 None 时表示舞台只确认收到、没报效果。
    """

    def __init__(self, online=True, ack=True, push_delay=0.0, result=None):
        self._online = online
        self._ack = ack
        self._push_delay = push_delay
        self._result = result
        self.pushed = []
        self.commands = []

    def online(self):
        return self._online

    async def push_state(self, state):
        if self._push_delay:
            await asyncio.sleep(self._push_delay)
        self.pushed.append(state)
        return True

    async def send_command(self, action, args, revision):
        self.commands.append({"action": action, "args": dict(args), "revision": revision})
        if not self._ack:
            return {"stage_online": True, "delivered": True, "acked": False,
                    "effect_ms": 50, "error": "timeout"}
        reply = {"stage_online": True, "delivered": True, "acked": True,
                 "effect_ms": 3, "error": None}
        if self._result is not None:
            reply["result"] = dict(self._result)
        return reply


class ShowStateTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmpdir = Path(self._tmp.name)
        self.state = ShowState(state_path="", audit_path="")
        self._seq = 0

    def tearDown(self):
        self._tmp.cleanup()

    async def _cmd(self, action, args=None, *, lease=None, revision=None,
                   actor="director", cid=None, state=None, deliver=None,
                   executor=None, now_ms=None, expect_error=None):
        state = state or self.state
        self._seq += 1
        payload = {
            "command_id": cid or ("c-%d-%d" % (id(state), self._seq)),
            "action": action,
            "actor": actor,
            "args": args or {},
        }
        if lease is not None:
            payload["lease_id"] = lease
        if revision is not None:
            payload["expected_revision"] = revision
        if expect_error is not None:
            with self.assertRaises(ShowCommandError) as caught:
                await state.execute(payload, deliver=deliver, executor=executor,
                                    now_ms=now_ms)
            self.assertEqual(caught.exception.status, expect_error[0])
            self.assertEqual(caught.exception.code, expect_error[1])
            return caught.exception
        return await state.execute(payload, deliver=deliver, executor=executor,
                                   now_ms=now_ms)

    async def _acquire(self, *, ttl=15, actor="director", now_ms=None,
                       state=None) -> str:
        result = await self._cmd("lease_acquire", {"ttl_sec": ttl}, actor=actor,
                                 state=state, now_ms=now_ms)
        return result["lease_id"]

    # ─── 默认值与租约 ──────────────────────────────────────────────
    async def test_defaults_lock_no_auto_media(self):
        snap = self.state.snapshot()
        self.assertEqual(snap["revision"], 0)
        self.assertEqual(snap["mode"], "live")
        self.assertEqual(snap["program"]["scene"], "avatar_live")
        self.assertEqual(snap["program"]["prev"], [])
        self.assertEqual(snap["preview"]["scene"], "avatar_live")
        self.assertEqual(snap["avatar"]["desired"], "disconnected")
        self.assertFalse(snap["audio"]["muted"])
        self.assertTrue(snap["captions"]["visible"])
        self.assertEqual(snap["captions"]["mode"], "all")
        self.assertFalse(snap["display"]["bigscreen"])
        self.assertIsNone(snap["lease"])
        self.assertFalse(snap["stage"]["online"])
        self.assertEqual(snap["preflight"]["status"], "NO-GO")

    async def test_blackout_receipt_expires_on_exit_and_stage_replacement(self):
        lease = await self._acquire()
        await self._cmd("program_set", {"scene": "blackout"}, lease=lease, revision=0)
        revision = self.state.snapshot()["revision"]
        for clear in ("exit", "disconnect", "replace"):
            with self.subTest(clear=clear):
                self.state.update_stage_status({"applied_revision": revision})
                self.state.update_stage_status({"conn": "idle"})
                self.assertEqual(self.state.snapshot()["stage"]["applied_revision"], revision)
                if clear == "exit":
                    self.state.update_stage_status({"applied_revision": None})
                else:
                    self.state.set_stage_online(clear == "replace")
                snapshot = self.state.snapshot()
                self.assertIsNone(snapshot["stage"]["applied_revision"])
                self.assertEqual(snapshot["revision"], revision)
                self.assertEqual(snapshot["program"]["scene"], "blackout")

    async def test_monitor_seq_is_independent_of_revision(self):
        snap = self.state.snapshot(now_ms=10_000)
        self.assertFalse(snap["stage"]["monitor_active"])
        self.assertEqual(snap["stage"]["monitor_seq"], 0)
        self.assertEqual(snap["revision"], 0)

        self.assertTrue(self.state.set_monitor_active(True, now_ms=10_010))
        snap = self.state.snapshot(now_ms=10_010)
        self.assertTrue(snap["stage"]["monitor_active"])
        self.assertEqual(snap["stage"]["monitor_seq"], 1)
        self.assertEqual(snap["revision"], 0)  # 监听不改变节目 revision

        # second monitor joins: no transition, no new seq
        self.assertFalse(self.state.set_monitor_active(True, now_ms=10_020))
        self.assertEqual(self.state.snapshot(now_ms=10_020)["stage"]["monitor_seq"], 1)

        # last monitor leaves: publish off with a newer sequence
        self.assertTrue(self.state.set_monitor_active(False, now_ms=10_030))
        snap = self.state.snapshot(now_ms=10_030)
        self.assertFalse(snap["stage"]["monitor_active"])
        self.assertEqual(snap["stage"]["monitor_seq"], 2)
        self.assertEqual(snap["revision"], 0)

    async def test_lease_required_acquire_renew_release(self):
        await self._cmd("preview_set", {"scene": "qa_card", "data": {}},
                        revision=0, expect_error=(403, "lease_required"))
        lease = await self._acquire(ttl=5, now_ms=10_000)
        snap = self.state.snapshot(now_ms=10_000)
        self.assertEqual(snap["lease"]["id"], lease)
        self.assertEqual(snap["lease"]["actor"], "director")

        renewed = await self._cmd("lease_renew", {"ttl_sec": 30}, lease=lease,
                                  now_ms=12_000)
        self.assertEqual(renewed["lease_id"], lease)
        self.assertGreater(
            self.state.snapshot(now_ms=12_000)["lease"]["expires_at"], 12_000 + 29_000)

        # 另一个 actor 不能抢租约
        await self._cmd("lease_acquire", {"ttl_sec": 5}, actor="other",
                        now_ms=13_000, expect_error=(409, "lease_held"))
        # 释放后原 lease 立即失效
        await self._cmd("lease_release", lease=lease, now_ms=14_000)
        self.assertIsNone(self.state.snapshot(now_ms=14_000)["lease"])
        await self._cmd("preview_set", {"scene": "qa_card", "data": {}},
                        lease=lease, revision=0, now_ms=14_100,
                        expect_error=(403, "lease_required"))
        # 释放后可以重新申请
        lease2 = await self._acquire(now_ms=15_000)
        self.assertNotEqual(lease, lease2)

    async def test_lease_expiry_blocks_and_can_reacquire(self):
        lease = await self._acquire(ttl=1.0, now_ms=1_000)
        # 过期前可用
        await self._cmd("audio_set", {"muted": True}, lease=lease, revision=0,
                        now_ms=1_500)
        # 过期后续租/操作都 403
        await self._cmd("lease_renew", {}, lease=lease, now_ms=2_100,
                        expect_error=(403, "lease_required"))
        await self._cmd("audio_set", {"muted": False}, lease=lease, revision=1,
                        now_ms=2_100, expect_error=(403, "lease_required"))
        self.assertIsNone(self.state.active_lease(now_ms=2_100))
        self.assertEqual(self.state.snapshot(now_ms=2_100)["lease"]["id"], lease)
        error = await self._cmd("lease_takeover", {"expected_lease_id": lease},
                                now_ms=2_100, expect_error=(409, "lease_changed"))
        self.assertEqual(error.data["state"], self.state.snapshot(now_ms=2_100))
        lease2 = await self._acquire(ttl=5, now_ms=2_200)
        self.assertNotEqual(lease, lease2)

    async def test_lease_takeover_handoff(self):
        old_lease = await self._acquire(actor="director", now_ms=10_000)
        before = await self._cmd("program_set", {"scene": "holding", "data": {"title": "待机"}},
                                 lease=old_lease, revision=0, now_ms=10_100)
        result = await self._cmd("lease_takeover", {"expected_lease_id": old_lease, "ttl_sec": 25},
                                 actor="relief", now_ms=11_000)
        new_lease = result["lease_id"]
        self.assertNotEqual(new_lease, old_lease)
        lease_view = result["state"]["lease"]
        self.assertEqual({k: lease_view[k] for k in
                          ("id", "actor", "expires_at", "heartbeat_at")},
                         {"id": new_lease, "actor": "relief",
                          "expires_at": 36_000, "heartbeat_at": 11_000})
        # control_run 是每次运行轮换的校验标签（不可预测），只要求存在且为字符串。
        self.assertIsInstance(lease_view.get("control_run"), str)
        self.assertEqual(result["revision"], before["revision"])
        self.assertEqual(result["state"]["program"], before["state"]["program"])
        self.assertEqual(result["previous_actor"], "director")
        audit = self.state.audit_items(limit=1)[0]
        self.assertEqual((audit["action"], audit["status"]), ("lease_takeover", "ok"))
        self.assertEqual((audit["actor"], audit["previous_actor"]), ("relief", "director"))

        for action, args, revision in (
            ("audio_set", {"muted": True}, before["revision"]),
            ("lease_renew", {}, None),
            ("lease_release", {}, None),
        ):
            with self.subTest(action=action):
                await self._cmd(action, args, lease=old_lease, revision=revision,
                                now_ms=12_000, expect_error=(403, "lease_required"))
        accepted = await self._cmd("audio_set", {"muted": True}, lease=new_lease,
                                   revision=before["revision"], now_ms=12_000)
        self.assertTrue(accepted["state"]["audio"]["muted"])

    async def test_lease_takeover_rejects_stale_confirmation_after_same_name_handoff(self):
        lease = await self._acquire(now_ms=10_000)
        args = {"expected_lease_id": lease}
        handoff = await self._cmd("lease_takeover", args, now_ms=11_000)
        current = handoff["state"]["lease"]
        self.assertNotEqual(current["id"], lease)
        self.assertEqual(current["actor"], "director")
        self.assertEqual(current["expires_at"], 26_000)

        error = await self._cmd("lease_takeover", args, actor="other",
                                now_ms=12_000, expect_error=(409, "lease_changed"))
        self.assertEqual(error.data["state"]["lease"], current)
        internal = self.state.active_lease(now_ms=12_000)
        strip = lambda view: {k: v for k, v in view.items() if k != "control_run"}
        self.assertEqual(strip(internal), strip(current))

    async def test_lease_takeover_requires_expected_lease_id(self):
        lease = await self._acquire()
        await self._cmd("lease_takeover", lease=lease, expect_error=(400, "invalid"))
        self.assertEqual(self.state.active_lease()["id"], lease)

    # ─── revision / 幂等 ───────────────────────────────────────────
    async def test_idempotency_returns_first_result(self):
        lease = await self._acquire()
        first = await self._cmd("preview_set", {"scene": "qa_card",
                                                "data": {"question": "Q?"}},
                                lease=lease, revision=0, cid="fixed-id")
        self.assertEqual(first["revision"], 1)
        self.assertFalse(first["duplicate"])
        # 正常网络重试（租约有效、revision 仍为结果版本）返回首次结果。
        replay = await self._cmd("preview_set", {"scene": "qa_card",
                                                 "data": {"question": "Q?"}},
                                 lease=lease, revision=0, cid="fixed-id")
        self.assertTrue(replay["duplicate"])
        self.assertEqual(replay["revision"], 1)
        self.assertEqual(self.state.snapshot()["revision"], 1)
        self.assertEqual(replay["state"]["preview"]["scene"], "qa_card")
        # #933: 租约释放后旧 command_id 不能再返回 200 duplicate 假成功。
        await self._cmd("lease_release", lease=lease)
        await self._cmd("preview_set", {"scene": "qa_card",
                                        "data": {"question": "Q?"}},
                        lease=lease, revision=0, cid="fixed-id",
                        expect_error=(403, "lease_required"))
        self.assertEqual(self.state.snapshot()["revision"], 1)

    async def test_stale_revision_conflict_includes_state(self):
        lease = await self._acquire()
        await self._cmd("preview_set", {"scene": "qa_card", "data": {}},
                        lease=lease, revision=0)
        await self._cmd("take", lease=lease, revision=0,
                        expect_error=(409, "conflict"))
        # expect_error helper 已断言；这里检查当前 state 仍可读
        snap = self.state.snapshot()
        self.assertEqual(snap["revision"], 1)

    async def test_missing_expected_revision(self):
        lease = await self._acquire()
        await self._cmd("take", lease=lease, revision=None,
                        expect_error=(400, "invalid"))

    async def test_command_id_validation(self):
        with self.assertRaises(ShowCommandError) as caught:
            await self.state.execute({"command_id": "", "action": "lease_acquire"})
        self.assertEqual(caught.exception.status, 400)
        with self.assertRaises(ShowCommandError):
            await self.state.execute({"command_id": "x" * (MAX_COMMAND_ID + 1),
                                      "action": "lease_acquire"})
        with self.assertRaises(ShowCommandError):
            await self.state.execute({"command_id": "ok", "action": "reboot"})

    async def test_inflight_duplicate_coalesces(self):
        lease = await self._acquire()
        deliver = FakeDeliver(push_delay=0.05)
        payload = {
            "command_id": "same-id", "action": "preview_set",
            "expected_revision": 0, "lease_id": lease, "actor": "director",
            "args": {"scene": "qa_card", "data": {"question": "Q"}},
        }
        first, second = await asyncio.gather(
            self.state.execute(payload, deliver=deliver),
            self.state.execute(dict(payload), deliver=deliver),
        )
        self.assertEqual(self.state.snapshot()["revision"], 1)
        self.assertFalse(first["duplicate"])
        self.assertTrue(second["duplicate"])
        self.assertEqual(len(deliver.pushed), 1)

    async def test_cancelled_duplicate_waiter_does_not_break_primary(self):
        lease = await self._acquire()
        entered, release = asyncio.Event(), asyncio.Event()

        class GatedDeliver(FakeDeliver):
            async def push_state(self, state):
                entered.set()
                await release.wait()
                self.pushed.append(state)
                return True

        deliver = GatedDeliver()
        payload = {
            "command_id": "cancel-waiter-895", "action": "preview_set",
            "expected_revision": 0, "lease_id": lease, "actor": "director",
            "args": {"scene": "qa_card", "data": {"question": "Q"}},
        }
        primary = asyncio.create_task(self.state.execute(payload, deliver=deliver))
        await asyncio.wait_for(entered.wait(), 1)
        waiter = asyncio.create_task(self.state.execute(dict(payload), deliver=deliver))
        await asyncio.sleep(0.01)
        waiter.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiter
        release.set()
        first = await asyncio.wait_for(primary, 1)
        self.assertEqual(first["revision"], 1)
        self.assertFalse(first["duplicate"])
        self.assertEqual(self.state.snapshot()["revision"], 1)
        self.assertEqual(len(deliver.pushed), 1)
        # 原命令已记住结果：同键重试返回 duplicate=true，且不产生第二次推送。
        retry = await self.state.execute(dict(payload), deliver=deliver)
        self.assertTrue(retry["duplicate"])
        self.assertEqual(retry["revision"], 1)
        self.assertEqual(len(deliver.pushed), 1)

    async def test_cancelled_duplicate_waiter_leaves_other_waiters_intact(self):
        lease = await self._acquire()
        entered, release = asyncio.Event(), asyncio.Event()

        class GatedDeliver(FakeDeliver):
            async def push_state(self, state):
                entered.set()
                await release.wait()
                self.pushed.append(state)
                return True

        deliver = GatedDeliver()
        payload = {
            "command_id": "cancel-one-waiter-895", "action": "take",
            "expected_revision": 0, "lease_id": lease, "actor": "director",
            "args": {},
        }
        primary = asyncio.create_task(self.state.execute(payload, deliver=deliver))
        await asyncio.wait_for(entered.wait(), 1)
        cancelled = asyncio.create_task(self.state.execute(dict(payload), deliver=deliver))
        survivor = asyncio.create_task(self.state.execute(dict(payload), deliver=deliver))
        await asyncio.sleep(0.01)
        cancelled.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await cancelled
        release.set()
        first, second = await asyncio.wait_for(
            asyncio.gather(primary, survivor), 1)
        self.assertFalse(first["duplicate"])
        self.assertTrue(second["duplicate"])
        self.assertEqual(first["revision"], 1)
        self.assertEqual(second["revision"], 1)
        self.assertEqual(self.state.snapshot()["revision"], 1)
        self.assertEqual(len(deliver.pushed), 1)

    async def test_duplicate_waiter_cancellation_leaves_primary_error_path(self):
        lease = await self._acquire()
        entered, release = asyncio.Event(), asyncio.Event()

        async def failing_executor(action, args):
            entered.set()
            await release.wait()
            raise RuntimeError("effect failed")

        payload = {
            "command_id": "failing-primary-895", "action": "say_text",
            "expected_revision": 0, "lease_id": lease, "actor": "director",
            "args": {"text": "hello", "type": "echo"},
        }
        primary = asyncio.create_task(self.state.execute(
            payload, deliver=FakeDeliver(), executor=failing_executor))
        await asyncio.wait_for(entered.wait(), 1)
        waiter = asyncio.create_task(self.state.execute(
            dict(payload), deliver=FakeDeliver(), executor=failing_executor))
        await asyncio.sleep(0.01)
        waiter.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiter
        release.set()
        with self.assertRaises(ShowCommandError) as caught:
            await asyncio.wait_for(primary, 1)
        self.assertEqual(caught.exception.status, 503)
        # 失败结果不入幂等缓存：重试会重新执行而非假装 duplicate。
        calls = []

        async def ok_executor(action, args):
            calls.append(action)
            return {"ok": True}

        retry = await self.state.execute(
            dict(payload), deliver=FakeDeliver(), executor=ok_executor)
        self.assertFalse(retry["duplicate"])
        self.assertEqual(calls, ["say_text"])

    async def test_duplicate_command_id_requires_matching_request_fingerprint(self):
        lease = await self._acquire()
        first = await self._cmd("preview_set",
                                {"scene": "qa_card", "data": {"question": "Q"}},
                                lease=lease, revision=0, cid="fp-1")
        self.assertFalse(first["duplicate"])
        # 参数键顺序不同但语义相同：规范化指纹命中 duplicate。
        replay = await self._cmd("preview_set",
                                 {"data": {"question": "Q"}, "scene": "qa_card"},
                                 lease=lease, revision=0, cid="fp-1")
        self.assertTrue(replay["duplicate"])
        # 同 command_id 换了 action / actor / lease / internal 都必须拒绝，
        # 不能跳过租约校验返回原结果（尤其不能泄漏原 lease_id）。
        await self._cmd("take", lease=lease, revision=1, cid="fp-1",
                        expect_error=(409, "command_id_reused"))
        await self._cmd("preview_set",
                        {"scene": "qa_card", "data": {"question": "Q"}},
                        lease=lease, revision=1, cid="fp-1", actor="other",
                        expect_error=(409, "command_id_reused"))
        await self._cmd("preview_set",
                        {"scene": "qa_card", "data": {"question": "Q"}},
                        lease="not-the-lease", revision=1, cid="fp-1",
                        expect_error=(409, "command_id_reused"))
        with self.assertRaises(ShowCommandError) as caught:
            await self.state.execute({
                "command_id": "fp-1", "action": "preview_set", "actor": "director",
                "lease_id": lease, "expected_revision": 1,
                "args": {"scene": "qa_card", "data": {"question": "Q"}},
            }, internal=True)
        self.assertEqual((caught.exception.status, caught.exception.code),
                         (409, "command_id_reused"))
        self.assertEqual(self.state.snapshot()["revision"], 1)

    async def test_cached_lease_command_id_cannot_be_replayed_as_other_action(self):
        acquired = await self.state.execute({
            "command_id": "acq-leak", "action": "lease_acquire",
            "actor": "director", "args": {},
        })
        self.assertTrue(acquired["lease_id"])
        with self.assertRaises(ShowCommandError) as caught:
            await self.state.execute({
                "command_id": "acq-leak", "action": "preview_set",
                "actor": "director", "expected_revision": 0,
                "args": {"scene": "qa_card", "data": {}},
            })
        self.assertEqual((caught.exception.status, caught.exception.code),
                         (409, "command_id_reused"))
        self.assertIsNone(caught.exception.data)
        self.assertEqual(self.state.snapshot()["revision"], 0)

    async def test_internal_action_command_id_rejected_for_public_callers(self):
        lease = await self._acquire()
        first = await self.state.execute({
            "command_id": "internal-1", "action": "audio_upload", "actor": "director",
            "lease_id": lease, "expected_revision": 0, "args": {"bytes": 1},
        }, internal=True, executor=lambda action, args: {"queued": True})
        self.assertFalse(first["duplicate"])
        with self.assertRaises(ShowCommandError) as caught:
            await self.state.execute({
                "command_id": "internal-1", "action": "audio_upload", "actor": "director",
                "lease_id": lease, "expected_revision": 0, "args": {"bytes": 1},
            })
        self.assertEqual((caught.exception.status, caught.exception.code),
                         (400, "invalid"))

    async def test_inflight_command_id_mismatch_is_rejected_without_waiting(self):
        lease = await self._acquire()
        deliver = FakeDeliver(push_delay=0.15)
        payload = {
            "command_id": "inflight-fp", "action": "preview_set",
            "expected_revision": 0, "lease_id": lease, "actor": "director",
            "args": {"scene": "qa_card", "data": {"question": "Q"}},
        }
        first = asyncio.create_task(self.state.execute(payload, deliver=deliver))
        for _ in range(100):
            if "inflight-fp" in self.state._inflight:
                break
            await asyncio.sleep(0.005)
        self.assertIn("inflight-fp", self.state._inflight)
        for change in ({"action": "take"},
                       {"args": {"scene": "qa_card", "data": {"question": "OTHER"}}},
                       {"expected_revision": 1}):
            changed = dict(payload, **change)
            started = asyncio.get_running_loop().time()
            with self.assertRaises(ShowCommandError) as caught:
                await self.state.execute(changed, deliver=deliver)
            elapsed = asyncio.get_running_loop().time() - started
            self.assertEqual((caught.exception.status, caught.exception.code),
                             (409, "command_id_reused"), change)
            self.assertLess(elapsed, 0.1)
        result = await first
        self.assertFalse(result["duplicate"])
        self.assertEqual(self.state.snapshot()["revision"], 1)

    async def test_replay_of_superseded_panic_is_rejected_without_false_success(self):
        lease = await self._acquire()
        payload = {"command_id": "panic-old", "action": "panic",
                   "actor": "director", "lease_id": lease,
                   "expected_revision": 0, "args": {"title": "技术调整"}}
        panic = await self.state.execute(dict(payload))
        self.assertEqual(panic["revision"], 1)
        self.assertTrue(panic["state"]["audio"]["muted"])
        # 仍是当前 revision 的同参重试：真正的网络重试返回 duplicate。
        retry = await self.state.execute(dict(payload))
        self.assertTrue(retry["duplicate"])
        self.assertEqual(retry["revision"], 1)
        recover = await self._cmd("recover", {}, lease=lease, revision=1)
        self.assertEqual(recover["revision"], 2)
        # #933: recover 后重放旧 panic 必须拒绝，不能 200 duplicate 却未静音。
        with self.assertRaises(ShowCommandError) as caught:
            await self.state.execute(dict(payload))
        self.assertEqual((caught.exception.status, caught.exception.code),
                         (409, "conflict"))
        self.assertEqual(caught.exception.data["revision"], 2)
        snap = self.state.snapshot()
        self.assertEqual(snap["revision"], 2)
        self.assertEqual(snap["program"]["scene"], "avatar_live")
        self.assertFalse(snap["audio"]["muted"])
        self.assertTrue(snap["captions"]["visible"])
        audit = self.state.audit_items(limit=1)[0]
        self.assertEqual((audit["action"], audit["status"], audit["code"],
                          audit["duplicate"], audit["revision"]),
                         ("panic", "error", "conflict", False, 2))
        # 同 command_id 改参数同样被拒。
        with self.assertRaises(ShowCommandError) as changed:
            await self.state.execute(dict(payload, args={"title": "changed"}))
        self.assertEqual((changed.exception.status, changed.exception.code),
                         (409, "command_id_reused"))
        # 新 command_id 的 panic 仍正常切回安全静音。
        again = await self._cmd("panic", {}, lease=lease, revision=2,
                                cid="panic-new")
        self.assertEqual(again["state"]["program"]["scene"], "holding")
        self.assertTrue(again["state"]["audio"]["muted"])

    async def test_expired_lease_replay_is_rejected_and_changed_args_cannot_duplicate(self):
        lease = await self._acquire(ttl=0.2, now_ms=10_000)
        first = await self._cmd("captions_set", {"visible": False, "mode": "all"},
                                lease=lease, revision=0, cid="cap-exp",
                                now_ms=10_000)
        self.assertEqual(first["revision"], 1)
        # 租约过期后新 command_id 被拒（对照）。
        await self._cmd("captions_set", {"visible": True, "mode": "all"},
                        lease=lease, revision=1, cid="cap-fresh",
                        now_ms=11_000, expect_error=(403, "lease_required"))
        # 旧 command_id 改参数：不得返回 duplicate。
        await self._cmd("captions_set", {"visible": True, "mode": "all"},
                        lease=lease, revision=0, cid="cap-exp",
                        now_ms=11_000, expect_error=(409, "command_id_reused"))
        # 旧 command_id 原参数：过期租约同样 403。
        error = await self._cmd("captions_set", {"visible": False, "mode": "all"},
                                lease=lease, revision=0, cid="cap-exp",
                                now_ms=11_000, expect_error=(403, "lease_required"))
        self.assertEqual(error.data["revision"], 1)
        snap = self.state.snapshot(11_000)
        self.assertEqual(snap["revision"], 1)
        self.assertFalse(snap["captions"]["visible"])
        audits = [item for item in self.state.audit_items(limit=4)
                  if item.get("command_id") == "cap-exp"]
        self.assertEqual([(a["status"], a.get("code"), a["duplicate"])
                          for a in audits],
                         [("error", "lease_required", False),
                          ("error", "command_id_reused", False),
                          ("ok", None, False)])

    async def test_lease_command_replay_requires_matching_active_lease(self):
        acquire_payload = {"command_id": "acq-replay", "action": "lease_acquire",
                           "actor": "director", "args": {"ttl_sec": 15}}
        acquired = await self.state.execute(acquire_payload, now_ms=10_000)
        lease1 = acquired["lease_id"]
        replay = await self.state.execute(acquire_payload, now_ms=10_000)
        self.assertTrue(replay["duplicate"])
        self.assertEqual(replay["lease_id"], lease1)
        await self._cmd("captions_set", {"visible": False, "mode": "all"},
                        lease=lease1, revision=0, cid="cap-take", now_ms=10_000)
        takeover = await self.state.execute({
            "command_id": "tk-replay", "action": "lease_takeover",
            "actor": "other",
            "args": {"expected_lease_id": lease1, "ttl_sec": 15},
        }, now_ms=10_000)
        lease2 = takeover["lease_id"]
        self.assertNotEqual(lease1, lease2)
        # 租约被接管后：旧 acquire 重放 409，旧普通命令重放 403。
        with self.assertRaises(ShowCommandError) as caught:
            await self.state.execute(acquire_payload, now_ms=10_000)
        self.assertEqual((caught.exception.status, caught.exception.code),
                         (409, "conflict"))
        await self._cmd("captions_set", {"visible": False, "mode": "all"},
                        lease=lease1, revision=0, cid="cap-take", now_ms=10_000,
                        expect_error=(403, "lease_required"))
        release_payload = {"command_id": "rel-replay", "action": "lease_release",
                           "actor": "other", "lease_id": lease2, "args": {}}
        released = await self.state.execute(release_payload, now_ms=10_000)
        self.assertFalse(released["duplicate"])
        retry = await self.state.execute(release_payload, now_ms=10_000)
        self.assertTrue(retry["duplicate"])
        await self._acquire(actor="third", now_ms=10_000)
        with self.assertRaises(ShowCommandError) as stale_release:
            await self.state.execute(release_payload, now_ms=10_000)
        self.assertEqual((stale_release.exception.status, stale_release.exception.code),
                         (403, "lease_required"))

    async def test_cancelled_inflight_waiter_does_not_break_original(self):
        lease = await self._acquire()
        deliver = FakeDeliver(push_delay=0.15)
        payload = {
            "command_id": "inflight-wait", "action": "preview_set",
            "expected_revision": 0, "lease_id": lease, "actor": "director",
            "args": {"scene": "qa_card", "data": {"question": "Q"}},
        }
        first = asyncio.create_task(self.state.execute(payload, deliver=deliver))
        for _ in range(100):
            if "inflight-wait" in self.state._inflight:
                break
            await asyncio.sleep(0.005)
        waiter = asyncio.create_task(self.state.execute(dict(payload), deliver=deliver))
        await asyncio.sleep(0.02)
        waiter.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiter
        result = await first
        self.assertFalse(result["duplicate"])
        self.assertEqual(self.state.snapshot()["revision"], 1)
        replay = await self.state.execute(dict(payload), deliver=deliver)
        self.assertTrue(replay["duplicate"])

    async def test_say_text_blocked_while_muted_even_cached(self):
        lease = await self._acquire()
        calls = []

        def executor(action, args):
            calls.append(action)
            return {"queued": True}

        first = await self._cmd("say_text", {"text": "开始播报"}, lease=lease,
                                revision=0, cid="say-1", executor=executor)
        self.assertEqual(calls, ["say_text"])
        self.assertFalse(first["duplicate"])
        await self._cmd("audio_set", {"muted": True}, lease=lease, revision=0)
        await self._cmd("say_text", {"text": "开始播报"}, lease=lease,
                        revision=1, cid="say-1", executor=executor,
                        expect_error=(409, "safety_hold"))
        await self._cmd("say_text", {"text": "静音时的新播报"}, lease=lease,
                        revision=1, cid="say-2", executor=executor,
                        expect_error=(409, "safety_hold"))
        self.assertEqual(calls, ["say_text"])

    async def test_panic_invokes_best_effort_speech_flush(self):
        lease = await self._acquire()
        calls = []

        async def executor(action, args):
            calls.append((action, dict(args)))
            return {}

        result = await self._cmd("panic", {"title": "技术调整"}, lease=lease,
                                 revision=0, executor=executor)
        self.assertEqual(result["state"]["program"]["scene"], "holding")
        self.assertTrue(result["state"]["audio"]["muted"])
        self.assertEqual(calls, [("panic", {})])

    # ─── Program / Preview / Take / Rollback / Panic ───────────────
    async def test_take_rollback_stack(self):
        lease = await self._acquire()
        await self._cmd("preview_set", {"scene": "qa_card",
                                        "data": {"question": "第一个问题"}},
                        lease=lease, revision=0)
        take1 = await self._cmd("take", lease=lease, revision=1)
        self.assertEqual(take1["state"]["program"]["scene"], "qa_card")
        self.assertEqual(len(take1["state"]["program"]["prev"]), 1)
        self.assertEqual(take1["state"]["program"]["prev"][0]["scene"], "avatar_live")

        await self._cmd("preview_set", {"scene": "lower_third",
                                        "data": {"name": "嘉宾 A", "title": "教授"}},
                        lease=lease, revision=2)
        await self._cmd("take", lease=lease, revision=3)
        self.assertEqual(self.state.snapshot()["program"]["scene"], "lower_third")
        self.assertEqual(len(self.state.snapshot()["program"]["prev"]), 2)

        rolled = await self._cmd("rollback", lease=lease, revision=4)
        self.assertEqual(rolled["state"]["program"]["scene"], "qa_card")
        self.assertEqual(rolled["state"]["program"]["data"]["question"], "第一个问题")
        rolled2 = await self._cmd("rollback", lease=lease, revision=5)
        self.assertEqual(rolled2["state"]["program"]["scene"], "avatar_live")
        await self._cmd("rollback", lease=lease, revision=6,
                        expect_error=(400, "invalid"))

    async def test_program_set_requires_confirm_for_audience_cards(self):
        lease = await self._acquire()
        await self._cmd("program_set", {"scene": "qa_card",
                                        "data": {"question": "Q"}},
                        lease=lease, revision=0,
                        expect_error=(400, "confirm_required"))
        confirmed = await self._cmd("program_set", {"scene": "qa_card",
                                                    "data": {"question": "Q"},
                                                    "confirm": True},
                                    lease=lease, revision=0)
        self.assertEqual(confirmed["state"]["program"]["scene"], "qa_card")
        # 安全场景直接切换
        safe = await self._cmd("program_set", {"scene": "holding",
                                               "data": {"title": "待机"}},
                               lease=lease, revision=1)
        self.assertEqual(safe["state"]["program"]["scene"], "holding")

    async def test_panic_is_atomic_and_recover(self):
        lease = await self._acquire()
        await self._cmd("preview_set", {"scene": "qa_card", "data": {"question": "Q"}},
                        lease=lease, revision=0)
        await self._cmd("take", lease=lease, revision=1)
        await self._cmd("display_set", {"bigscreen": True}, lease=lease, revision=2)
        await self._cmd("captions_set", {"mode": "off"}, lease=lease, revision=3)
        before = self.state.snapshot()
        panic = await self._cmd("panic", {"title": "技术调整", "text": "请稍候"},
                                lease=lease, revision=4)
        self.assertEqual(panic["revision"], 5)
        self.assertEqual(panic["state"]["program"]["scene"], "holding")
        self.assertEqual(panic["state"]["program"]["data"]["title"], "技术调整")
        self.assertEqual(panic["state"]["program"]["data"]["text"], "请稍候")
        self.assertTrue(panic["state"]["audio"]["muted"])
        self.assertFalse(panic["state"]["captions"]["visible"])
        # panic 不改变大屏状态，也不停止媒体（desired 保持默认）
        self.assertTrue(panic["state"]["display"]["bigscreen"])
        self.assertEqual(panic["state"]["avatar"]["desired"], "disconnected")

        recover = await self._cmd("recover", lease=lease, revision=5)
        self.assertEqual(recover["state"]["program"]["scene"], "avatar_live")
        self.assertFalse(recover["state"]["audio"]["muted"])
        self.assertTrue(recover["state"]["captions"]["visible"])
        self.assertEqual(recover["state"]["captions"]["mode"], "all")
        self.assertEqual(recover["revision"], 6)
        self.assertGreaterEqual(len(recover["state"]["program"]["prev"]),
                                len(before["program"]["prev"]))

        await self._cmd("captions_set", {"visible": False, "mode": "host_only"},
                        lease=lease, revision=6)
        host_only = await self._cmd("recover", lease=lease, revision=7)
        self.assertTrue(host_only["state"]["captions"]["visible"])
        self.assertEqual(host_only["state"]["captions"]["mode"], "host_only")

    async def test_panic_hold_blocks_captions_audio_and_speech_until_recover(self):
        lease = await self._acquire()
        panic = await self._cmd("panic", {"title": "直播暂停",
                                          "text": "现场信号调整中，请稍候。"},
                                lease=lease, revision=0)
        rev = panic["revision"]
        self.assertEqual(panic["state"]["program"]["scene"], "holding")
        self.assertTrue(panic["state"]["audio"]["muted"])
        self.assertFalse(panic["state"]["captions"]["visible"])

        # #932: captions_set 打开字幕 -> audio_set 解除静音曾能把安全不变量反写。
        await self._cmd("captions_set", {"visible": True, "mode": "all"},
                        lease=lease, revision=rev,
                        expect_error=(409, "safety_hold"))
        snap = self.state.snapshot()
        self.assertEqual(snap["revision"], rev)
        self.assertEqual(snap["program"]["scene"], "holding")
        self.assertTrue(snap["audio"]["muted"])
        self.assertFalse(snap["captions"]["visible"])
        audit = self.state.audit_items(limit=1)[0]
        self.assertEqual((audit["action"], audit["status"], audit["code"], audit["revision"]),
                         ("captions_set", "error", "safety_hold", rev))

        await self._cmd("audio_set", {"muted": False}, lease=lease, revision=rev,
                        expect_error=(409, "safety_hold"))
        snap = self.state.snapshot()
        self.assertEqual(snap["revision"], rev)
        self.assertTrue(snap["audio"]["muted"])
        self.assertFalse(snap["captions"]["visible"])
        audit = self.state.audit_items(limit=1)[0]
        self.assertEqual((audit["action"], audit["status"], audit["code"], audit["revision"]),
                         ("audio_set", "error", "safety_hold", rev))

        calls = []

        def executor(action, args):
            calls.append((action, dict(args)))
            return {"queued": True}

        await self._cmd("say_text", {"text": "安全静音中播报测试", "type": "echo"},
                        lease=lease, revision=rev, executor=executor,
                        expect_error=(409, "safety_hold"))
        self.assertEqual(calls, [])
        with self.assertRaises(ShowCommandError) as caught:
            await self.state.execute({
                "command_id": "hold-upload", "action": "audio_upload",
                "actor": "director", "lease_id": lease, "expected_revision": rev,
                "args": {"bytes": 1},
            }, internal=True, executor=executor)
        self.assertEqual((caught.exception.status, caught.exception.code),
                         (409, "safety_hold"))
        self.assertEqual(calls, [])
        snap = self.state.snapshot()
        self.assertEqual(snap["revision"], rev)
        self.assertTrue(snap["audio"]["muted"])
        self.assertFalse(snap["captions"]["visible"])

        # 恢复直播后字幕/声音命令恢复正常；再次 panic 仍重新锁住。
        recovered = await self._cmd("recover", lease=lease, revision=rev)
        self.assertEqual(recovered["revision"], rev + 1)
        self.assertEqual(recovered["state"]["program"]["scene"], "avatar_live")
        self.assertFalse(recovered["state"]["audio"]["muted"])
        self.assertTrue(recovered["state"]["captions"]["visible"])
        await self._cmd("captions_set", {"visible": False, "mode": "host_only"},
                        lease=lease, revision=rev + 1)
        await self._cmd("audio_set", {"muted": True}, lease=lease, revision=rev + 2)
        await self._cmd("audio_set", {"muted": False}, lease=lease, revision=rev + 3)
        again = await self._cmd("panic", {}, lease=lease, revision=rev + 4)
        await self._cmd("captions_set", {"visible": True, "mode": "all"},
                        lease=lease, revision=again["revision"],
                        expect_error=(409, "safety_hold"))
        await self._cmd("audio_set", {"muted": False}, lease=lease,
                        revision=again["revision"],
                        expect_error=(409, "safety_hold"))
        final = await self._cmd("recover", lease=lease, revision=again["revision"])
        self.assertEqual(final["state"]["program"]["scene"], "avatar_live")
        self.assertFalse(final["state"]["audio"]["muted"])
        self.assertTrue(final["state"]["captions"]["visible"])

    async def test_holding_unmute_blocked_even_if_captions_state_is_dirty(self):
        """#932: unmute gate must not depend on captions.visible being false."""
        lease = await self._acquire()
        panic = await self._cmd("panic", {}, lease=lease, revision=0)
        rev = panic["revision"]
        with self.state._lock:
            self.state._captions["visible"] = True  # simulate a legacy/bypass write
        await self._cmd("audio_set", {"muted": False}, lease=lease, revision=rev,
                        expect_error=(409, "safety_hold"))
        snap = self.state.snapshot()
        self.assertEqual(snap["revision"], rev)
        self.assertEqual(snap["program"]["scene"], "holding")
        self.assertTrue(snap["audio"]["muted"])
        self.assertTrue(snap["captions"]["visible"])

    async def test_brand_cover_holding_and_blackout_keep_audio_caption_controls(self):
        lease = await self._acquire()
        await self._cmd("program_set", {"scene": "holding",
                                        "data": {"title": "品牌待机",
                                                 "cover_id": "builtin-1"}},
                        lease=lease, revision=0)
        await self._cmd("captions_set", {"visible": False, "mode": "host_only"},
                        lease=lease, revision=1)
        await self._cmd("captions_set", {"visible": True, "mode": "all"},
                        lease=lease, revision=2)
        await self._cmd("audio_set", {"muted": True}, lease=lease, revision=3)
        await self._cmd("audio_set", {"muted": False}, lease=lease, revision=4)
        # 黑场只关画面、声音不变，不等于安全静音，不应锁死声音/字幕开关。
        await self._cmd("program_set", {"scene": "blackout",
                                        "data": {"note": "换场"}},
                        lease=lease, revision=5)
        await self._cmd("audio_set", {"muted": True}, lease=lease, revision=6)
        await self._cmd("audio_set", {"muted": False}, lease=lease, revision=7)
        await self._cmd("captions_set", {"visible": False, "mode": "off"},
                        lease=lease, revision=8)
        await self._cmd("captions_set", {"visible": True, "mode": "all"},
                        lease=lease, revision=9)
        self.assertEqual(self.state.snapshot()["revision"], 10)

    async def test_panic_default_copy(self):
        lease = await self._acquire()
        panic = await self._cmd("panic", lease=lease, revision=0)
        self.assertEqual(panic["state"]["program"]["scene"], "holding")
        self.assertTrue(panic["state"]["program"]["data"]["title"])
        self.assertTrue(panic["state"]["program"]["data"]["text"])

    async def test_panic_recover_never_pushes_safety_into_rollback_history(self):
        lease = await self._acquire()
        await self._cmd("preview_set", {"scene": "lower_third",
                                        "data": {"name": "回切嘉宾", "title": "教授"}},
                        lease=lease, revision=0)
        await self._cmd("take", lease=lease, revision=1)
        await self._cmd("panic", {"title": "直播暂停", "text": "现场信号调整中，请稍候。"},
                        lease=lease, revision=2)
        recovered = await self._cmd("recover", lease=lease, revision=3)
        self.assertEqual(recovered["state"]["program"]["scene"], "avatar_live")
        self.assertFalse(recovered["state"]["audio"]["muted"])
        self.assertTrue(recovered["state"]["captions"]["visible"])
        prev = recovered["state"]["program"]["prev"]
        self.assertFalse(any(
            entry["scene"] in ("blackout", "emergency_line")
            or (entry["scene"] == "holding" and not entry["data"].get("cover_id"))
            for entry in prev))

        rolled = await self._cmd("rollback", lease=lease, revision=4)
        self.assertEqual(rolled["state"]["program"]["scene"], "lower_third")
        self.assertEqual(rolled["state"]["program"]["data"]["name"], "回切嘉宾")
        self.assertFalse(rolled["state"]["audio"]["muted"])
        self.assertTrue(rolled["state"]["captions"]["visible"])
        # 再点一次回切回到最初的 avatar_live，仍然不会出现 holding。
        again = await self._cmd("rollback", lease=lease, revision=5)
        self.assertEqual(again["state"]["program"]["scene"], "avatar_live")
        self.assertFalse(again["state"]["audio"]["muted"])
        self.assertTrue(again["state"]["captions"]["visible"])

    async def test_rollback_skips_legacy_safety_entries_and_restores_cover_target(self):
        lease = await self._acquire()
        await self._cmd("preview_set", {"scene": "lower_third",
                                        "data": {"name": "上一画面"}},
                        lease=lease, revision=0)
        await self._cmd("take", lease=lease, revision=1)
        await self._cmd("preview_set", {"scene": "holding",
                                        "data": {"title": "品牌待机", "cover_id": "builtin-1"}},
                        lease=lease, revision=2)
        await self._cmd("take", lease=lease, revision=3)
        await self._cmd("preview_set", {"scene": "lower_third",
                                        "data": {"name": "当前画面"}},
                        lease=lease, revision=4)
        await self._cmd("take", lease=lease, revision=5)
        # 模拟旧版持久化下来的安全历史，全部排在正常历史之后。
        self.state._program["prev"].extend([
            {"scene": "holding", "data": {"title": "直播暂停"}, "since": 0},
            {"scene": "emergency_line", "data": {}, "since": 0},
            {"scene": "blackout", "data": {}, "since": 0},
        ])
        rolled = await self._cmd("rollback", lease=lease, revision=6)
        self.assertEqual(rolled["state"]["program"]["scene"], "holding")
        self.assertEqual(rolled["state"]["program"]["data"]["cover_id"], "builtin-1")
        self.assertEqual([entry["scene"] for entry in rolled["state"]["program"]["prev"]],
                         ["avatar_live", "lower_third"])
        self.assertFalse(rolled["state"]["audio"]["muted"])
        self.assertTrue(rolled["state"]["captions"]["visible"])

    async def test_rollback_rejects_when_only_safety_history_remains(self):
        lease = await self._acquire()
        self.state._program["prev"] = [
            {"scene": "holding", "data": {"title": "直播暂停"}, "since": 0},
            {"scene": "emergency_line", "data": {}, "since": 0},
            {"scene": "blackout", "data": {}, "since": 0},
        ]
        before = self.state.snapshot()
        await self._cmd("rollback", lease=lease, revision=before["revision"],
                        expect_error=(400, "invalid"))
        after = self.state.snapshot()
        self.assertEqual(after["revision"], before["revision"])
        self.assertEqual(after["program"], before["program"])

    async def test_restore_filters_safety_history_but_keeps_standby_cover(self):
        state_path = self.tmpdir / "show-safety-history.json"
        state_path.write_text(json.dumps({
            "version": 1,
            "revision": 7,
            "program": {
                "scene": "avatar_live",
                "data": {},
                "since": 1,
                "prev": [
                    {"scene": "lower_third", "data": {"name": "正常"}, "since": 1},
                    {"scene": "holding", "data": {"title": "直播暂停"}, "since": 2},
                    {"scene": "holding", "data": {"title": "品牌待机", "cover_id": "builtin-1"},
                     "since": 3},
                    {"scene": "blackout", "data": {}, "since": 4},
                    {"scene": "emergency_line", "data": {}, "since": 5},
                ],
            },
        }), encoding="utf-8")
        restored = ShowState(state_path=str(state_path), audit_path="")
        prev = restored.snapshot()["program"]["prev"]
        self.assertEqual([entry["scene"] for entry in prev], ["lower_third", "holding"])
        self.assertEqual(prev[1]["data"]["cover_id"], "builtin-1")

    # ─── captions / audio / display / avatar ──────────────────────
    async def test_explicit_audio_restore_uses_validated_lease_and_fresh_stage_evidence(self):
        lease=await self._acquire()
        self.state.update_stage_status({"output_local_muted":True})
        self.assertTrue(self.state.snapshot()["stage"]["output_local_muted"])
        d=FakeDeliver(result={"local_muted":False,"audio_ready":False,"output_reason":"no_track"})
        out=await self._cmd("audio_set",{"muted":False,"restore_stage_output":True,"lease_id":"ignore-me"},
                            lease=lease,revision=0,deliver=d)
        self.assertEqual(d.commands[-1]["args"]["lease_id"],lease)
        self.assertFalse(out["state"]["stage"]["output_local_muted"])
        self.state.set_stage_online(False)
        self.assertIsNone(self.state.snapshot()["stage"]["output_local_muted"])
        self.state.update_stage_hello({})
        self.assertIsNone(self.state.snapshot()["stage"]["output_local_muted"])
        panic=await self._cmd("panic",lease=lease,revision=1,deliver=d)
        self.assertTrue(panic["state"]["audio"]["muted"])
        with self.assertRaises(ShowCommandError) as err:
            await self._cmd("audio_set",{"muted":False,"restore_stage_output":True},lease=lease,revision=2,deliver=d)
        self.assertEqual(err.exception.code,"safety_hold")
        self.assertTrue(self.state.snapshot()["audio"]["muted"])

    async def test_stage_bigscreen_is_reported_and_reset_per_stage_page(self):
        self.state.update_stage_hello({"page": "index.html"})
        self.assertIsNone(self.state.snapshot()["stage"]["bigscreen"])
        self.state.update_stage_status({"bigscreen": True})
        self.assertIs(self.state.snapshot()["stage"]["bigscreen"], True)
        self.state.update_stage_hello({"page": "index.html"})
        self.assertIsNone(self.state.snapshot()["stage"]["bigscreen"])
        self.state.update_stage_status({"bigscreen": False})
        self.assertIs(self.state.snapshot()["stage"]["bigscreen"], False)
        self.state.set_stage_online(False)
        self.assertIsNone(self.state.snapshot()["stage"]["bigscreen"])

    async def test_live_caption_current_is_tracked_and_cleared_per_meeting(self):
        self.assertIsNone(self.state.snapshot()["captions"]["current"])
        self.state.update_meeting({"running": True, "state": "discussing",
                                   "instance_id": "cap-inst", "program_session_id": "cap-prog"})
        self.assertTrue(self.state.set_caption_live({
            "active": True, "text": "舞台正在显示的字幕", "speaker": "鲲语",
            "from_user": False, "meeting_instance": "cap-inst", "seq": 1,
        }))
        current = self.state.snapshot()["captions"]["current"]
        self.assertEqual(current["text"], "舞台正在显示的字幕")
        self.assertEqual(current["speaker"], "小泰")
        self.assertFalse(current["from_user"])
        self.assertEqual(self.state.snapshot()["revision"], 0)
        # 重复同一句不反复改动；旧场次迟到字幕被拒绝。
        self.assertFalse(self.state.set_caption_live({
            "active": True, "text": "舞台正在显示的字幕", "speaker": "鲲语", "meeting_instance": "cap-inst",
        }))
        self.assertFalse(self.state.set_caption_live({
            "active": True, "text": "旧场字幕", "speaker": "小泰", "meeting_instance": "old-inst",
        }))
        self.assertEqual(self.state.snapshot()["captions"]["current"]["text"], "舞台正在显示的字幕")
        self.assertTrue(self.state.set_caption_live({"active": False, "meeting_instance": "cap-inst"}))
        self.assertIsNone(self.state.snapshot()["captions"]["current"])
        # 会议收尾/换场也清除当前字幕，避免跨场残留。
        self.assertTrue(self.state.set_caption_live({
            "active": True, "text": "第二句", "speaker": "小泰", "meeting_instance": "cap-inst",
        }))
        self.state.update_meeting({"running": False, "state": "closed", "instance_id": "cap-inst"})
        self.assertIsNone(self.state.snapshot()["captions"]["current"])

    async def test_stage_status_reports_projection_changes_only(self):
        self.state.update_stage_hello({"page": "index.html"})
        self.state.update_stage_status({"applied_revision": 7, "bigscreen": False,
                                        "viewport": {"visible": True, "width": 1920, "height": 1080},
                                        "video": {"frames": 10, "dropped": 0}})
        # 同样的投影字段、仅帧计数器变化：不需要广播给只读预览。
        self.assertFalse(self.state.update_stage_status({
            "applied_revision": 7, "bigscreen": False,
            "viewport": {"visible": True, "width": 1920, "height": 1080},
            "video": {"frames": 99, "dropped": 1, "last_frame_age_ms": 5},
        }))
        self.assertTrue(self.state.update_stage_status({"bigscreen": True}))
        self.assertTrue(self.state.update_stage_status({"viewport": {"visible": False,
                                                                     "width": 1920, "height": 1080}}))

    async def test_captions_set_rejection_is_atomic(self):
        lease = await self._acquire()
        before = self.state.snapshot()
        await self._cmd("captions_set", {"visible": False, "mode": "bogus"},
                        lease=lease, revision=0, expect_error=(400, "invalid"))
        after = self.state.snapshot()
        self.assertEqual(after["captions"], before["captions"])
        self.assertEqual(after["revision"], 0)
        self.assertEqual(self.state.audit_items(limit=1)[0]["status"], "error")
        # A bad visible value must not leak a valid mode either.
        await self._cmd("captions_set", {"visible": "yes", "mode": "off"},
                        lease=lease, revision=0, expect_error=(400, "invalid"))
        after = self.state.snapshot()
        self.assertEqual(after["captions"], before["captions"])
        self.assertEqual(after["revision"], 0)
        ok = await self._cmd("captions_set", {"visible": False, "mode": "host_only"},
                             lease=lease, revision=0)
        self.assertEqual(ok["revision"], 1)
        self.assertFalse(ok["state"]["captions"]["visible"])
        self.assertEqual(ok["state"]["captions"]["mode"], "host_only")

    async def test_captions_audio_display_and_avatar_commands(self):
        lease = await self._acquire()
        r = await self._cmd("captions_set", {"visible": False, "mode": "host_only"},
                            lease=lease, revision=0)
        self.assertFalse(r["state"]["captions"]["visible"])
        self.assertEqual(r["state"]["captions"]["mode"], "host_only")
        await self._cmd("captions_set", {"mode": "off"}, lease=lease, revision=1)
        await self._cmd("audio_set", {"muted": True}, lease=lease, revision=2)
        self.assertTrue(self.state.snapshot()["audio"]["muted"])
        await self._cmd("display_set", {"bigscreen": True}, lease=lease, revision=3)
        self.assertTrue(self.state.snapshot()["display"]["bigscreen"])

        await self._cmd("avatar_start", lease=lease, revision=4)
        self.assertEqual(self.state.snapshot()["avatar"]["desired"], "connected")
        await self._cmd("avatar_stop", lease=lease, revision=5)
        self.assertEqual(self.state.snapshot()["avatar"]["desired"], "disconnected")
        await self._cmd("avatar_reconnect", lease=lease, revision=6)
        self.assertEqual(self.state.snapshot()["avatar"]["desired"], "connected")
        # 录制状态不再由期望值冒充：没有舞台效果回执时保持未录制，
        # 真实值由 test_record_state_follows_stage_ack 覆盖。
        await self._cmd("record_start", lease=lease, revision=7)
        self.assertFalse(self.state.snapshot()["avatar"]["recording"])
        await self._cmd("record_stop", lease=lease, revision=8)
        self.assertFalse(self.state.snapshot()["avatar"]["recording"])
        await self._cmd("captions_clear", lease=lease, revision=9)

    async def test_restore_avatar_intent_writes_back_desired_and_audits(self):
        self.assertEqual(self.state.snapshot()["avatar"]["desired"], "disconnected")
        self.assertTrue(self.state.restore_avatar_intent(reason="stage-media-recover"))
        snap = self.state.snapshot()
        self.assertEqual(snap["avatar"]["desired"], "connected")
        self.assertEqual(snap["revision"], 1)
        audit = self.state.audit_items(limit=1)[0]
        self.assertEqual(audit["action"], "avatar_start")
        self.assertEqual(audit["actor"], "system")
        self.assertEqual(audit["args"], {"recover": "stage-media-recover"})
        self.assertEqual(audit["status"], "ok")
        # 已有连接意图时不重复 bump / 审计。
        self.assertFalse(self.state.restore_avatar_intent(reason="stage-media-recover"))
        self.assertEqual(self.state.snapshot()["revision"], 1)
        self.assertEqual(len(self.state.audit_items(limit=5)), 1)

    async def test_record_state_follows_stage_ack(self):
        """录制状态以舞台 ACK 回传的实际值为准，命令本身不改写。"""
        lease = await self._acquire()
        # 1) 舞台只确认收到、没报效果：保持未录制。
        r = await self._cmd("record_start", lease=lease, revision=0,
                            deliver=FakeDeliver(online=True, ack=True))
        self.assertFalse(r["state"]["avatar"]["recording"])
        self.assertTrue(r["ack"]["acked"])
        # 2) 舞台确认已开录 → 跟随。
        r = await self._cmd("record_start", lease=lease, revision=1,
                            deliver=FakeDeliver(online=True, ack=True,
                                                result={"recording": True}))
        self.assertTrue(r["state"]["avatar"]["recording"])
        self.assertEqual(r.get("stage_result"), {"recording": True})
        # 3) 舞台确认已停止 → 跟随。
        r = await self._cmd("record_stop", lease=lease, revision=2,
                            deliver=FakeDeliver(online=True, ack=True,
                                                result={"recording": False}))
        self.assertFalse(r["state"]["avatar"]["recording"])
        # 4) 回执与命令相反（如数字人未连接）：不改写已确认的状态。
        r = await self._cmd("record_start", lease=lease, revision=3,
                            deliver=FakeDeliver(online=True, ack=True,
                                                result={"recording": False}))
        self.assertFalse(r["state"]["avatar"]["recording"])

    async def test_graphic_preview_take_page_and_clear(self):
        lease = await self._acquire()
        table = "| 项目 | 状态 |\\n| --- | --- |\\n| 联调 | 完成 |\\n| 验收 | 周三 |"
        preview = await self._cmd("graphic_preview", {
            "text": table, "title": "联调验收", "layout": "side",
            "citations": [{"n": 1, "title": "联调方案", "section": "验收计划",
                           "page": "3"}],
            "pages": 2,
        }, lease=lease, revision=0)
        self.assertEqual(preview["revision"], 1)
        g = preview["state"]["graphic"]["preview"]
        self.assertEqual(g["title"], "联调验收")
        self.assertEqual(g["layout"], "side")
        self.assertEqual(g["pages"], 2)
        self.assertEqual(g["citations"][0]["n"], 1)
        self.assertIsNone(preview["state"]["graphic"]["program"])

        taken = await self._cmd("graphic_take", lease=lease, revision=1)
        self.assertEqual(taken["revision"], 2)
        program = taken["state"]["graphic"]["program"]
        self.assertEqual(program["text"], table)
        self.assertIsNotNone(program.get("taken_at"))

        paged = await self._cmd("graphic_page", {"page": 2, "target": "program"},
                                lease=lease, revision=2)
        self.assertEqual(paged["state"]["graphic"]["program"]["page"], 2)
        # 越界页收敛到最后一页，不报错，也不额外 bump revision
        clamped = await self._cmd("graphic_page", {"page": 99, "target": "program"},
                                  lease=lease, revision=3)
        self.assertEqual(clamped["state"]["graphic"]["program"]["page"], 2)
        self.assertEqual(clamped["revision"], 3)

        cleared = await self._cmd("graphic_clear", {"target": "all"},
                                  lease=lease, revision=3)
        self.assertIsNone(cleared["state"]["graphic"]["program"])
        self.assertIsNone(cleared["state"]["graphic"]["preview"])
        self.assertEqual(cleared["revision"], 4)

        # 没有预览不能上屏
        await self._cmd("graphic_take", lease=lease, revision=4,
                        expect_error=(400, "invalid"))

    async def test_graphic_text_limit_counts_unicode_code_points(self):
        """#915: 后端 6000 上限按 Python 码点计数，emoji 不按 UTF-16 双倍计算。"""
        lease = await self._acquire()
        emoji = "😀" * 6000
        preview = await self._cmd("graphic_preview", {"text": emoji},
                                  lease=lease, revision=0)
        self.assertEqual(preview["state"]["graphic"]["preview"]["text"], emoji)
        self.assertEqual(len(preview["state"]["graphic"]["preview"]["text"]), 6000)
        await self._cmd("graphic_preview", {"text": "😀" * 6001}, lease=lease,
                        revision=1, expect_error=(400, "invalid"))
        mixed = "中😀" * 3000
        ok = await self._cmd("graphic_preview", {"text": mixed}, lease=lease, revision=1)
        self.assertEqual(ok["state"]["graphic"]["preview"]["text"], mixed)
        await self._cmd("graphic_preview", {"text": mixed + "x"}, lease=lease,
                        revision=2, expect_error=(400, "invalid"))

    async def test_graphic_validation_limits_and_panic_clears(self):
        lease = await self._acquire()
        await self._cmd("graphic_preview", {"text": ""}, lease=lease, revision=0,
                        expect_error=(400, "invalid"))
        await self._cmd("graphic_preview", {"text": "x" * 6001}, lease=lease,
                        revision=0, expect_error=(400, "invalid"))
        await self._cmd("graphic_page", {"page": 1}, lease=lease, revision=0,
                        expect_error=(400, "invalid"))
        bad_target = await self._cmd("graphic_clear", {"target": "nope"},
                                     lease=lease, revision=0,
                                     expect_error=(400, "invalid"))
        self.assertIn("target", bad_target.message)

        await self._cmd("graphic_preview", {"text": "| a | b |\\n| --- | --- |\\n| 1 | 2 |",
                                             "layout": "full"}, lease=lease, revision=0)
        await self._cmd("graphic_take", lease=lease, revision=1)
        self.assertTrue(self.state.snapshot()["graphic"]["program"])
        panic = await self._cmd("panic", lease=lease, revision=2)
        self.assertIsNone(panic["state"]["graphic"]["program"])

    async def test_graphic_page_preview_target_and_persist(self):
        path = self.tmpdir / "state-graphic.json"
        state = ShowState(state_path=str(path), audit_path="")
        lease = await self._acquire(state=state)
        await self._cmd("graphic_preview", {"text": "| a | b |\\n| --- | --- |\\n| 1 | 2 |",
                                             "pages": 3, "page": 1},
                        lease=lease, revision=0, state=state)
        paged = await self._cmd("graphic_page", {"page": 2, "target": "preview"},
                                lease=lease, revision=1, state=state)
        self.assertEqual(paged["state"]["graphic"]["preview"]["page"], 2)
        await self._cmd("graphic_take", lease=lease, revision=2, state=state)
        restored = ShowState(state_path=str(path), audit_path="")
        snap = restored.snapshot()
        self.assertEqual(snap["graphic"]["program"]["page"], 2)
        self.assertEqual(snap["graphic"]["program"]["pages"], 3)
        self.assertEqual(snap["graphic"]["program"]["layout"], "side")

    async def test_graphic_material_infers_pages_and_freezes_page_rows(self):
        """长表格资料：服务端按统一分页规则写 pages/page_rows，翻页可到最后一行。"""
        lease = await self._acquire()
        rows = "\n".join("| %d | 重点工程%d | 负责人%d |" % (i, i, i)
                          for i in range(1, 13))
        table = "| 序号 | 项目 | 负责人 |\n| --- | --- | --- |\n" + rows
        preview = await self._cmd("graphic_preview", {"text": table},
                                  lease=lease, revision=0)
        graphic = preview["state"]["graphic"]["preview"]
        # 未知舞台视口按最保守 3 行/页；12 行数据恰好 4 页（旧实现写死 1 页）。
        self.assertEqual(graphic["pages"], 4)
        self.assertEqual(graphic["page_rows"], 3)
        self.assertEqual(graphic["page"], 1)

        taken = await self._cmd("graphic_take", lease=lease, revision=1)
        self.assertEqual(taken["state"]["graphic"]["program"]["pages"], 4)
        paged = await self._cmd("graphic_page", {"page": 4, "target": "program"},
                                lease=lease, revision=2)
        self.assertEqual(paged["state"]["graphic"]["program"]["page"], 4)
        self.assertEqual(paged["state"]["graphic"]["program"]["pages"], 4)

        # 同一份标题+表格资料在 5 行/页下为 3 页；page_rows 随预览冻结，
        # 舞台再按视口重算也不会丢掉第 4 页的行。
        heading_table = "### 年度战略重点跟踪表\n\n" + table
        frozen = await self._cmd("graphic_preview", {
            "text": heading_table, "page_rows": 5, "page": 1,
        }, lease=lease, revision=3)
        g = frozen["state"]["graphic"]["preview"]
        self.assertEqual(g["pages"], 3)
        self.assertEqual(g["page_rows"], 5)

    async def test_reset_after_meeting_clears_material_and_name_card(self):
        # 会议收尾后不能把上一场的名牌/屏幕资料留给下一场或刷新后的大屏。
        lease = await self._acquire()
        table = "| 项目 | 状态 |\\n| --- | --- |\\n| 联调 | 完成 |"
        await self._cmd("graphic_preview", {"text": table, "title": "联调验收"},
                        lease=lease, revision=0)
        await self._cmd("graphic_take", lease=lease, revision=1)
        await self._cmd("program_set", {"scene": "lower_third",
                                         "data": {"name": "正式开场"}, "confirm": True},
                        lease=lease, revision=2)
        snap = self.state.snapshot()
        self.assertEqual(snap["program"]["scene"], "lower_third")
        self.assertIsNotNone(snap["graphic"]["program"])

        self.assertTrue(self.state.reset_after_meeting())
        snap = self.state.snapshot()
        self.assertEqual(snap["program"]["scene"], "avatar_live")
        self.assertEqual(snap["program"]["prev"], [])
        self.assertIsNone(snap["graphic"]["program"])
        # 待播资料预览也是上一场的工作稿，随会议收尾清掉，避免下一场
        # 资料面板自动回填旧文本并一键上屏（#936）。
        self.assertIsNone(snap["graphic"]["preview"])

        # 幂等：已经收干净时不再 bump revision / 写盘。
        before = self.state.snapshot()["revision"]
        self.assertFalse(self.state.reset_after_meeting())
        self.assertEqual(self.state.snapshot()["revision"], before)

        # 安全画面是操作者显式状态，收尾清理不能把它恢复成直播；
        # 只清掉回滚栈，避免会后“回切”把上一场画面带回来。
        revision = self.state.snapshot()["revision"]
        await self._cmd("panic", lease=lease, revision=revision)
        self.state.reset_after_meeting()
        snap = self.state.snapshot()
        self.assertEqual(snap["program"]["scene"], "holding")
        self.assertEqual(snap["program"]["prev"], [])

    async def test_reset_clears_preview_cross_meeting_without_breaking_same_session_flow(self):
        path = self.tmpdir / "state-preview-isolation.json"
        state = ShowState(state_path=str(path), audit_path="")
        lease = await self._acquire(state=state)
        await self._cmd("graphic_preview", {"text": "A 场资料：茶歇", "title": "茶歇"},
                        lease=lease, revision=0, state=state)
        # 同场刷新/重启：待播预告仍从 state.json 恢复，并可正常上屏。
        restored = ShowState(state_path=str(path), audit_path="")
        self.assertEqual(restored.snapshot()["graphic"]["preview"]["text"],
                         "A 场资料：茶歇")

        # 会议 A 收尾：待播预告随图形层一起清，异常退出重启也不复活。
        self.assertTrue(restored.reset_after_meeting())
        self.assertIsNone(restored.snapshot()["graphic"]["preview"])
        self.assertEqual(ShowState(state_path=str(path), audit_path="").snapshot()
                         ["graphic"]["preview"], None)
        self.assertFalse(restored.reset_after_meeting())

        # 新会议 B：不能一键播出上一场预览；重新预览/上屏仍正常。
        restored.update_meeting({"instance_id": "B", "running": True,
                                  "state": "discussing", "started_at": 2000})
        lease_b = await self._acquire(actor="b", state=restored)
        revision = restored.snapshot()["revision"]
        await self._cmd("graphic_take", lease=lease_b, revision=revision,
                        state=restored, expect_error=(400, "invalid"))
        staged = await self._cmd("graphic_preview", {"text": "B 场资料：开场"},
                                 lease=lease_b, revision=revision, state=restored)
        taken = await self._cmd("graphic_take", lease=lease_b,
                                revision=staged["revision"], state=restored)
        self.assertEqual(taken["state"]["graphic"]["program"]["text"], "B 场资料：开场")

    async def test_delayed_old_meeting_reset_keeps_new_meeting_preview(self):
        state = self.state
        state.update_meeting({"instance_id": "A", "running": True,
                              "state": "discussing", "started_at": 1000})
        lease = await self._acquire()
        await self._cmd("graphic_preview", {"text": "A 场资料"}, lease=lease, revision=0)
        self.assertTrue(state.reset_after_meeting(meeting_instance="A"))
        self.assertIsNone(state.snapshot()["graphic"]["preview"])

        state.update_meeting({"instance_id": "B", "running": True,
                              "state": "discussing", "started_at": 2000})
        revision = state.snapshot()["revision"]
        staged = await self._cmd("graphic_preview", {"text": "B 场资料"},
                                 lease=lease, revision=revision)
        # A 场迟到的 watcher 清场不能删掉 B 已经送好的待播资料。
        self.assertFalse(state.reset_after_meeting(meeting_instance="A"))
        self.assertEqual(state.snapshot()["graphic"]["preview"]["text"], "B 场资料")
        self.assertEqual(state.snapshot()["graphic"]["preview"]["id"],
                         staged["state"]["graphic"]["preview"]["id"])

    async def test_validation_errors(self):
        lease = await self._acquire()
        await self._cmd("preview_set", {"scene": "unknown", "data": {}},
                        lease=lease, revision=0, expect_error=(400, "invalid"))
        await self._cmd("preview_set", {"scene": "qa_card", "data": []},
                        lease=lease, revision=0, expect_error=(400, "invalid"))
        await self._cmd("captions_set", {"mode": "nope"}, lease=lease, revision=0,
                        expect_error=(400, "invalid"))
        await self._cmd("audio_set", {"muted": "yes"}, lease=lease, revision=0,
                        expect_error=(400, "invalid"))
        await self._cmd("say_text", {"text": ""}, lease=lease, revision=0,
                        expect_error=(400, "invalid"))
        await self._cmd("say_text", {"text": "hi", "type": "bad"}, lease=lease,
                        revision=0, expect_error=(400, "invalid"))

    # ─── 舞台下发 / 降级 ──────────────────────────────────────────
    async def test_stage_offline_program_action_degrades_but_advances(self):
        lease = await self._acquire()
        r = await self._cmd("program_set", {"scene": "holding", "data": {}},
                            lease=lease, revision=0)
        self.assertEqual(r["revision"], 1)
        self.assertTrue(r["degraded"])
        self.assertFalse(r["ack"]["stage_online"])
        self.assertFalse(r["ack"]["delivered"])

    async def test_fake_stage_state_push_and_command_ack(self):
        lease = await self._acquire()
        deliver = FakeDeliver(online=True, ack=True)
        r = await self._cmd("preview_set", {"scene": "qa_card", "data": {"question": "Q"}},
                            lease=lease, revision=0, deliver=deliver)
        self.assertEqual(len(deliver.pushed), 1)
        self.assertEqual(deliver.pushed[0]["revision"], 1)
        self.assertFalse(r["degraded"])
        self.assertTrue(r["ack"]["delivered"])
        self.assertTrue(r["ack"]["acked"])

        r2 = await self._cmd("avatar_start", lease=lease, revision=1, deliver=deliver)
        self.assertEqual(deliver.commands[-1]["action"], "avatar_start")
        self.assertEqual(deliver.commands[-1]["revision"], 2)
        self.assertEqual(len(deliver.pushed), 2)
        self.assertFalse(r2["degraded"])
        self.assertTrue(r2["ack"]["acked"])

    async def test_stage_ack_timeout_degrades_without_rollback(self):
        lease = await self._acquire()
        deliver = FakeDeliver(online=True, ack=False)
        r = await self._cmd("record_start", lease=lease, revision=0, deliver=deliver)
        self.assertEqual(r["revision"], 1)
        self.assertTrue(r["degraded"])
        self.assertTrue(r["ack"]["delivered"])
        self.assertFalse(r["ack"]["acked"])
        # ACK 超时说明舞台没确认，不能把“期望开录”写成实际录制状态。
        self.assertFalse(self.state.snapshot()["avatar"]["recording"])

    # ─── 审计 / 持久化 / 舞台上报 ─────────────────────────────────
    async def test_audit_jsonl_and_items(self):
        audit = self.tmpdir / "audit.jsonl"
        self.state = ShowState(state_path="", audit_path=str(audit))
        lease = await self._acquire()
        await self._cmd("audio_set", {"muted": True}, lease=lease, revision=0)
        await self._cmd("preview_set", {"scene": "bad", "data": {}}, lease=lease,
                        revision=1, expect_error=(400, "invalid"))
        lines = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines()]
        self.assertGreaterEqual(len(lines), 3)
        actions = [item["action"] for item in lines]
        self.assertIn("lease_acquire", actions)
        self.assertIn("audio_set", actions)
        self.assertIn("preview_set", actions)
        self.assertEqual(lines[-1]["status"], "error")
        self.assertEqual(lines[-1]["code"], "invalid")
        items = self.state.audit_items(limit=2)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["ts"] >= items[1]["ts"], True)

    async def test_persistence_round_trip(self):
        state_path = self.tmpdir / "state.json"
        audit_path = self.tmpdir / "audit.jsonl"
        state = ShowState(state_path=str(state_path), audit_path=str(audit_path))
        lease = await self._acquire(state=state)
        await self._cmd("preview_set", {"scene": "qa_card",
                                        "data": {"question": "重启后还在吗"}},
                        lease=lease, revision=0, state=state)
        await self._cmd("take", lease=lease, revision=1, state=state)
        await self._cmd("avatar_start", lease=lease, revision=2, state=state)
        await self._cmd("audio_set", {"muted": True}, lease=lease, revision=3, state=state)
        await self._cmd("captions_set", {"visible": False, "mode": "off"},
                        lease=lease, revision=4, state=state)
        await self._cmd("display_set", {"bigscreen": True}, lease=lease, revision=5,
                        state=state)
        before = state.snapshot()
        self.assertTrue(state_path.exists())
        raw = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(raw["revision"], before["revision"])

        restarted = ShowState(state_path=str(state_path), audit_path=str(audit_path))
        after = restarted.snapshot()
        self.assertEqual(after["revision"], before["revision"])
        self.assertEqual(after["program"]["scene"], "qa_card")
        self.assertEqual(after["program"]["data"]["question"], "重启后还在吗")
        self.assertEqual(len(after["program"]["prev"]), len(before["program"]["prev"]))
        self.assertEqual(after["audio"]["muted"], True)
        self.assertEqual(after["captions"]["visible"], False)
        self.assertEqual(after["captions"]["mode"], "off")
        self.assertEqual(after["display"]["bigscreen"], True)
        # 媒体意图不跨重启：重启后必须回到 disconnected，避免自动拉起 WebRTC
        self.assertEqual(after["avatar"]["desired"], "disconnected")
        # 租约必须清空，旧 lease_id 不能继续用
        self.assertIsNone(after["lease"])
        await self._cmd("take", lease=lease, revision=after["revision"],
                        state=restarted, expect_error=(403, "lease_required"))
        # 重新申请租约后，用恢复的 revision 继续
        lease2 = await self._acquire(state=restarted)
        rolled = await self._cmd("rollback", lease=lease2,
                                 revision=after["revision"], state=restarted)
        self.assertEqual(rolled["revision"], after["revision"] + 1)
        self.assertEqual(rolled["state"]["program"]["scene"], "avatar_live")

    async def test_persistence_limits_and_corrupt_file(self):
        state_path = self.tmpdir / "state.json"
        state_path.write_text("{not json", encoding="utf-8")
        state = ShowState(state_path=str(state_path), audit_path="")
        self.assertEqual(state.snapshot()["revision"], 0)  # 坏文件不阻塞启动
        lease = await self._acquire(state=state)
        await self._cmd("preview_set", {"scene": "qa_card", "data": {}},
                        lease=lease, revision=0, state=state)
        raw = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(raw["revision"], 1)
        self.assertEqual(raw["preview"]["scene"], "qa_card")
        self.assertNotIn("lease", raw)
        # 幂等结果只在内存，重启后同一 command_id 视为新命令（已知边界）
        await self._cmd("audio_set", {"muted": True}, lease=lease, revision=1,
                        state=state, cid="mem-only")
        restarted = ShowState(state_path=str(state_path), audit_path="")
        lease2 = await self._acquire(state=restarted)
        restarted_rev = restarted.snapshot()["revision"]
        again = await self._cmd("audio_set", {"muted": True}, lease=lease2,
                                revision=restarted_rev, state=restarted, cid="mem-only")
        self.assertFalse(again["duplicate"])
        self.assertEqual(again["revision"], restarted_rev + 1)

    async def test_stage_status_and_frame_and_preflight(self):
        now = 1796550000000
        self.state.update_stage_hello({"page": "index.html", "sessionid": "sid-stage",
                                       "conn": "idle", "viewport": {"width": 1920}},
                                      page="index", now_ms=now)
        self.assertTrue(self.state.stage_online(now))
        self.assertEqual(self.state.stage_session_id(), "sid-stage")
        self.assertEqual(self.state.snapshot(now)["stage"]["page"], "index.html")

        self.state.update_stage_status({"sessionid": "sid-stage", "conn": "connected",
                                        "video": {"decoded_frames": 12, "presented": False}}, now_ms=now)
        self.assertEqual(self.state.preflight(now)["status"], "NO-GO")
        self.state.update_stage_status({"sessionid": "sid-stage", "conn": "connected",
                                        "speaking": True, "recording": False,
                                        "video": {"width": 1080, "height": 1920, "presented": True,
                                                  "decoded_frames": 12,
                                                  "dropped_frames": 1,
                                                  "last_frame_age_ms": 40,
                                                  "stalled": False},
                                        "applied_revision": 3}, now_ms=now + 100)
        snap = self.state.snapshot(now + 100)
        self.assertEqual(snap["avatar"]["conn"], "connected")
        self.assertTrue(snap["avatar"]["speaking"])
        self.assertEqual(snap["avatar"]["video"]["frames"], 12)
        self.assertEqual(snap["stage"]["applied_revision"], 3)

        # status 每 2s 也带 viewport：舞台页切到后台必须在下一次 status 就反映出来，
        # 否则编导台会一直贴黑帧（只有 hello 更新时，暂停提示会晚到或永远不来）。
        self.state.update_stage_status(
            {"page": "index.html", "conn": "connected",
             "video": {"width": 1080, "height": 1920, "presented": True, "decoded_frames": 12},
             "viewport": {"width": 1920, "height": 1080, "dpr": 1, "visible": False}},
            now_ms=now + 200)
        self.assertFalse(self.state.snapshot(now + 200)["stage"]["viewport"]["visible"])
        self.state.update_stage_status(
            {"page": "index.html", "conn": "connected",
             "video": {"width": 1080, "height": 1920, "presented": True, "decoded_frames": 12},
             "viewport": {"width": 1920, "height": 1080, "dpr": 1, "visible": True}},
            now_ms=now + 300)
        self.assertTrue(self.state.snapshot(now + 300)["stage"]["viewport"]["visible"])

        raw = b"\xff\xd8\xff\xe0" + b"fake" * 40
        import base64
        ok = self.state.set_frame({"jpeg": base64.b64encode(raw).decode("ascii"),
                                   "w": 480, "h": 270, "ts": now + 50}, now_ms=now + 100)
        self.assertTrue(ok)
        frame = self.state.frame()
        self.assertEqual(frame[0], raw)
        self.assertEqual(frame[2], (480, 270))
        snap = self.state.snapshot(now + 100)
        self.assertTrue(snap["stage"]["frame"]["available"])
        self.assertLess(snap["stage"]["frame"]["age_sec"], 1)

        self.state.update_meeting({"running": True, "state": "live",
                                   "item_title": "开场"})
        preflight = self.state.preflight(now + 100)
        ids = {item["id"]: item["ok"] for item in preflight["checks"]}
        self.assertTrue(ids["stage"])
        self.assertTrue(ids["avatar"])
        self.assertTrue(ids["frame"])
        self.assertEqual(preflight["status"], "GO")

        self.state.set_stage_online(False, now_ms=now + 200)
        self.assertFalse(self.state.stage_online(now + 200))
        # 控制面断开（热回滚）不改变已连接的媒体状态
        self.assertEqual(self.state.snapshot(now + 200)["avatar"]["conn"], "connected")
        self.assertEqual(self.state.preflight(now + 200)["status"], "NO-GO")

    async def test_preflight_avatar_accepts_fresh_frame_during_media_rebind(self):
        # E2E-23：媒体重绑窗口内 video.presented 短暂为 False，但舞台仍在持续
        # 出帧；avatar 检查不应与 frame 检查（刚有帧）自相矛盾。
        now = 1796550000000
        self.state.update_stage_hello({"page": "index.html", "sessionid": "sid-rebind",
                                       "conn": "idle", "viewport": {"width": 1920}},
                                      page="index", now_ms=now)
        self.state.update_stage_status({"sessionid": "sid-rebind", "conn": "connected",
                                        "video": {"width": 1080, "height": 1920,
                                                  "presented": False, "stalled": False,
                                                  "decoded_frames": 9}}, now_ms=now)
        import base64
        raw = b"\xff\xd8\xff\xe0" + b"rebind" * 20
        self.assertTrue(self.state.set_frame(
            {"jpeg": base64.b64encode(raw).decode("ascii"), "w": 480, "h": 270,
             "ts": now + 50}, now_ms=now + 50))
        self.state.update_meeting({"running": True, "state": "live"})
        self.assertFalse(self.state.snapshot(now + 100)["avatar"]["video"]["presented"])

        preflight = self.state.preflight(now + 100)
        by_id = {item["id"]: item for item in preflight["checks"]}
        self.assertTrue(by_id["stage"]["ok"])
        self.assertTrue(by_id["frame"]["ok"])
        self.assertTrue(by_id["avatar"]["ok"])
        self.assertIn("按舞台帧判定", by_id["avatar"]["detail"])
        self.assertEqual(preflight["status"], "GO")

        # 帧过期（>5s）后不再兜底：avatar 回到「等待舞台首帧」，保持原失败语义。
        expired = self.state.preflight(now + 6000)
        expired_by_id = {item["id"]: item for item in expired["checks"]}
        self.assertTrue(expired_by_id["stage"]["ok"])
        self.assertFalse(expired_by_id["frame"]["ok"])
        self.assertFalse(expired_by_id["avatar"]["ok"])
        self.assertIn("等待舞台首帧", expired_by_id["avatar"]["detail"])
        self.assertEqual(expired["status"], "NO-GO")

    async def test_preflight_render_degraded_overrides_idle_frames_and_recovers(self):
        """#924：渲染不可达/audio-only 时，待机帧不能把「数字人画面」判成 OK。"""
        now = 1796550000000
        self.state.update_stage_hello({"page": "index.html", "sessionid": "sid-render",
                                       "conn": "idle", "viewport": {"width": 1920,
                                                                    "height": 1080}},
                                      page="index", now_ms=now)
        self.state.update_stage_status(
            {"sessionid": "sid-render", "conn": "connected",
             "video": {"width": 1080, "height": 1920, "presented": True,
                       "decoded_frames": 12, "last_frame_age_ms": 40,
                       "stalled": False}}, now_ms=now)
        self.state.update_meeting({"running": True, "state": "live"}, now_ms=now)
        healthy = self.state.preflight(now)
        self.assertEqual(healthy["status"], "GO")
        self.assertTrue(healthy["render"]["ok"])
        self.assertFalse(healthy["render"]["degraded"])

        self.state.render_health_provider = lambda: {
            "degraded": True, "audio_only": True,
            "error": "render failed: Connection refused", "probe_healthy": False,
        }
        degraded = self.state.preflight(now)
        by_id = {item["id"]: item for item in degraded["checks"]}
        self.assertTrue(by_id["stage"]["ok"])
        self.assertFalse(by_id["avatar"]["ok"])
        self.assertIn("仅语音兜底，人物画面不可用", by_id["avatar"]["detail"])
        self.assertIn("render failed: Connection refused", by_id["avatar"]["detail"])
        self.assertEqual(degraded["status"], "NO-GO")
        self.assertEqual(degraded["render"], {
            "ok": False, "degraded": True, "audio_only": True,
            "error": "render failed: Connection refused", "probe_healthy": False,
        })
        snap = self.state.snapshot(now)
        self.assertEqual(snap["render"], degraded["render"])
        self.assertEqual(snap["preflight"]["render"], degraded["render"])

        # 仅探活失败、尚未说话（audio_only=false）也明确提示渲染服务不可达。
        self.state.render_health_provider = lambda: {
            "probe_healthy": False, "error": "Cannot connect to host 127.0.0.1:19944"}
        probe_down = self.state.preflight(now)
        probe_avatar = {item["id"]: item for item in probe_down["checks"]}["avatar"]
        self.assertFalse(probe_avatar["ok"])
        self.assertIn("渲染服务不可达，人物画面不可用", probe_avatar["detail"])
        self.assertNotIn("仅语音兜底", probe_avatar["detail"])
        self.assertTrue(probe_down["render"]["degraded"])
        self.assertFalse(probe_down["render"]["audio_only"])

        # 渲染恢复后回到 GO；坏掉的 provider 不能让预检直接崩。
        self.state.render_health_provider = None
        recovered = self.state.preflight(now)
        recovered_avatar = {item["id"]: item for item in recovered["checks"]}["avatar"]
        self.assertEqual(recovered["status"], "GO")
        self.assertTrue(recovered_avatar["ok"])
        self.assertEqual(recovered_avatar["detail"], "节目画面已呈现")
        self.assertFalse(recovered["render"]["degraded"])

        # 坏掉的 provider 不能让预检直接崩。
        self.state.render_health_provider = lambda: (_ for _ in ()).throw(RuntimeError("broken"))
        self.assertEqual(self.state.preflight(now)["status"], "GO")

    # ─── E2E-23 预检矛盾诊断日志（只读埋点，不改判定） ───────────────
    def _rebind_window(self, now, *, presented, conn="connected",
                       frame_age_ms=0):
        """模拟一次舞台会话上报 + 缩略图上传（媒体重绑窗口的可控替身）。"""
        self.state.update_stage_hello(
            {"page": "index.html", "sessionid": "sid-rebind", "conn": conn,
             "viewport": {"width": 1920}}, page="index", now_ms=now)
        self.state.update_stage_status(
            {"sessionid": "sid-rebind", "conn": conn,
             "video": {"width": 1080, "height": 1920, "presented": presented,
                       "stalled": False, "decoded_frames": 9}},
            now_ms=now)
        raw = b"\xff\xd8\xff\xe0" + b"rebind" * 20
        self.assertTrue(self.state.set_frame(
            {"jpeg": base64.b64encode(raw).decode("ascii"), "w": 480, "h": 270,
             "ts": now - frame_age_ms}, now_ms=now))

    @staticmethod
    def _rendered_logs(mock_info):
        return [call.args[0] % call.args[1:] for call in mock_info.call_args_list]

    async def test_preflight_mismatch_log_is_throttled_to_60s(self):
        # 重绑窗口（presented=false + 新鲜帧）每次轮询都满足触发条件，但同一
        # ShowState 实例 60s 内只留一条日志；跨过 60s 才记第二条。
        now = 1796550000000
        with patch("server.show_state.logger.info") as info:
            self._rebind_window(now, presented=False)
            preflight = self.state.preflight(now)
            by_id = {item["id"]: item for item in preflight["checks"]}
            self.assertTrue(by_id["avatar"]["ok"])
            self.assertTrue(by_id["frame"]["ok"])
            self.assertEqual(preflight["status"], "GO")
            self.assertEqual(info.call_count, 1)
            first = self._rendered_logs(info)[0]
            self.assertIn("presented_age_ms=-1", first)  # 从未见过 presented=true
            self.assertIn("frame_age_ms=0 ", first)

            # +30s：仍是重绑窗口，但被 60s 节流挡住。
            self._rebind_window(now + 30_000, presented=False)
            self.state.preflight(now + 30_000)
            self.assertEqual(info.call_count, 1)

            # +61s：跨过节流窗口，第二次留痕。
            self._rebind_window(now + 61_000, presented=False)
            self.state.preflight(now + 61_000)
            self.assertEqual(info.call_count, 2)

    async def test_preflight_mismatch_log_for_stale_frame_after_presented(self):
        # presented=true 但缩略图 >5s：avatar_ok=true / frame_ok=false，判据矛盾。
        now = 1796550000000
        with patch("server.show_state.logger.info") as info:
            self._rebind_window(now, presented=True)
            preflight = self.state.preflight(now + 6000)
            by_id = {item["id"]: item for item in preflight["checks"]}
            self.assertTrue(by_id["avatar"]["ok"])
            self.assertFalse(by_id["frame"]["ok"])
            self.assertEqual(preflight["status"], "GO")  # frame 非 critical
            self.assertEqual(info.call_count, 1)
            line = self._rendered_logs(info)[0]
            self.assertIn("avatar_ok=True frame_ok=False", line)
            self.assertIn("presented_age_ms=6000", line)
            self.assertIn("frame_age_ms=6000", line)

    async def test_preflight_presented_age_tracks_latest_status_ack(self):
        # presented 持续为 true 时，舞台每 2s status 都会重报 ACK；presented_age_ms
        # 必须反映“最近一次 true 距今”，而不是首次呈现时间（否则会误读成 ACK 停止）。
        now = 1796550000000
        with patch("server.show_state.logger.info") as info:
            self._rebind_window(now, presented=True)  # 首次 true + 新鲜帧
            self.assertEqual(self.state.preflight(now)["status"], "GO")
            self.assertEqual(info.call_count, 0)

            # 两次 2s status ACK（只看心跳，不刷新缩略图）。
            for offset in (2000, 4000):
                self.state.update_stage_status(
                    {"sessionid": "sid-rebind", "conn": "connected",
                     "video": {"width": 1080, "height": 1920, "presented": True,
                               "stalled": False, "decoded_frames": 9}},
                    now_ms=now + offset)

            preflight = self.state.preflight(now + 6000)  # 缩略图已 6s 旧
            by_id = {item["id"]: item for item in preflight["checks"]}
            self.assertTrue(by_id["avatar"]["ok"])
            self.assertFalse(by_id["frame"]["ok"])
            self.assertEqual(info.call_count, 1)
            line = self._rendered_logs(info)[0]
            # 最近一次 true 是 now+4000 → (now+6000)-(now+4000)=2000，不是 6000。
            self.assertIn("presented_age_ms=2000", line)
            self.assertIn("frame_age_ms=6000", line)

    async def test_preflight_mismatch_log_revision_and_fields(self):
        # 字段严格齐全，revision 必须是当前权威 revision（不是陈旧快照）。
        now = 1796550000000
        self._rebind_window(now, presented=False)
        self.state._bump(now)  # 模拟一次控制面变更，revision 1
        with patch("server.show_state.logger.info") as info:
            self.state.preflight(now)
            self.assertEqual(info.call_count, 1)
            call = info.call_args_list[0]
            self.assertEqual(
                call.args[0],
                "[PREFLIGHT] mismatch avatar_ok=%s frame_ok=%s presented_age_ms=%s "
                "frame_age_ms=%s media_connected=%s stage_online=%s revision=%s")
            self.assertEqual(call.args[1:], (True, True, -1, 0, True, True, 1))
            line = self._rendered_logs(info)[0]
            self.assertEqual(call.args[-1], self.state.snapshot(now)["revision"])
            self.assertIn("revision=1", line)
            self.assertIn("media_connected=True", line)
            self.assertIn("stage_online=True", line)

    async def test_preflight_healthy_picture_does_not_log(self):
        # 正常呈现 + 新鲜帧：没有矛盾，不产生诊断日志（避免刷日志）。
        now = 1796550000000
        with patch("server.show_state.logger.info") as info:
            self._rebind_window(now, presented=True)
            self.assertEqual(self.state.preflight(now)["status"], "GO")
            self.assertEqual(self.state.preflight(now + 1000)["status"], "GO")
            self.assertEqual(info.call_count, 0)

    async def test_stage_connected_stays_online_when_heartbeat_is_throttled(self):
        # 浏览器会把被遮挡/后台的舞台页定时器压到约 1 次/分钟；心跳变旧
        # 不能把 stage.online 判成离线（编导台只需要降级成“画面暂停”）。
        now = 1796550000000
        self.state.update_stage_hello({"page": "index.html", "sessionid": "sid-stage"},
                                      page="index", now_ms=now)
        stale_at = now + 20 * 1000
        snap = self.state.snapshot(stale_at)
        self.assertTrue(snap["stage"]["online"])
        self.assertTrue(snap["stage"]["connected"])
        self.assertTrue(snap["stage"]["stale"])
        self.assertGreater(snap["stage"]["last_seen_age_sec"], 12)

        fresh = self.state.snapshot(now + 1000)
        self.assertTrue(fresh["stage"]["online"])
        self.assertFalse(fresh["stage"]["stale"])

        self.state.set_stage_online(False, now_ms=stale_at + 1)
        self.assertFalse(self.state.snapshot(stale_at + 1)["stage"]["online"])
        self.assertFalse(self.state.snapshot(stale_at + 1)["stage"]["connected"])

    async def test_caption_dedupe_and_clear(self):
        now = 1_000_000
        self.state.add_caption({"speaker": "鲲语", "text": "大家好", "t": now, "final": True})
        self.state.add_caption({"speaker": "鲲语", "text": "大家好", "t": now + 1000,
                                "final": True})
        self.assertEqual(len(self.state.recent_captions()), 1)
        self.state.add_caption({"speaker": "鲲语", "text": "第二句", "t": now + 6000})
        self.assertEqual(len(self.state.recent_captions()), 2)
        lease = await self._acquire()
        await self._cmd("captions_clear", lease=lease, revision=0)
        self.assertEqual(self.state.recent_captions(), [])

    # ─── 10,000 条随机命令序列 + 不变量 ────────────────────────────
    async def test_10000_random_commands_invariants(self):
        rng = random.Random(20261206)
        state = ShowState(state_path="", audit_path="")
        lease = None
        revision = 0
        last_cid = None
        successes = 0
        duplicates = 0
        errors = 0
        ids = []
        base = 1796550000000

        def assert_invariants(where):
            snap = state.snapshot(base)
            self.assertIsInstance(snap["revision"], int)
            self.assertGreaterEqual(snap["revision"], revision,
                                    "revision moved backwards at %s" % where)
            self.assertIn(snap["program"]["scene"], SCENES, where)
            self.assertIsInstance(snap["program"]["data"], dict)
            self.assertLessEqual(len(snap["program"]["prev"]), MAX_PREV)
            for entry in snap["program"]["prev"]:
                self.assertIn(entry["scene"], SCENES, where)
            self.assertIn(snap["preview"]["scene"], SCENES, where)
            self.assertIsInstance(snap["captions"]["visible"], bool)
            self.assertIn(snap["captions"]["mode"], CAPTION_MODES)
            self.assertIsInstance(snap["audio"]["muted"], bool)
            self.assertIsInstance(snap["display"]["bigscreen"], bool)
            self.assertIn(snap["avatar"]["desired"], ("connected", "disconnected"))
            if snap["lease"] is not None:
                self.assertGreater(snap["lease"]["expires_at"],
                                   snap["lease"]["heartbeat_at"] - 1, where)
            self.assertLessEqual(len(state._results), MAX_RESULTS)

        program_scenes = ["holding", "emergency_line", "blackout", "qa_card",
                          "lower_third", "avatar_live"]
        mutations = ["preview_set", "take", "program_set", "rollback", "panic",
                     "recover", "captions_set", "audio_set", "display_set",
                     "avatar_start", "avatar_stop", "avatar_reconnect",
                     "record_start", "record_stop", "captions_clear",
                     "say_text", "interrupt", "lease_renew", "lease_release",
                     "lease_acquire"]

        for i in range(10000):
            action = rng.choice(mutations)
            args = {}
            # 租约可能已过期/释放：先对齐到当前有效租约，再决定是否重新申请。
            active = state.active_lease(base + i * 10)
            if active is not None:
                lease = active["id"]
            if action == "preview_set":
                args = {"scene": rng.choice(program_scenes),
                        "data": {"question": "q%d" % i, "name": "n%d" % i}}
            elif action == "program_set":
                args = {"scene": rng.choice(program_scenes), "confirm": True}
            elif action == "panic":
                args = {"title": "T%d" % i, "text": "S%d" % i}
            elif action == "captions_set":
                args = {"visible": rng.choice([True, False]),
                        "mode": rng.choice(list(CAPTION_MODES))}
            elif action == "audio_set":
                args = {"muted": rng.choice([True, False])}
            elif action == "display_set":
                args = {"bigscreen": rng.choice([True, False])}
            elif action == "say_text":
                args = {"text": "台词 %d" % i, "type": rng.choice(["echo", "chat"])}
            elif action == "lease_acquire":
                args = {"ttl_sec": rng.choice([0.1, 1, 5, 15])}
            elif action == "lease_renew":
                args = {"ttl_sec": rng.choice([1, 5, 15])}

            # 5% 复用上一条 command_id 验证幂等；其余用新 id
            if last_cid is not None and rng.random() < 0.05:
                cid = last_cid
            else:
                cid = "r-%05d-%s" % (i, uuid_hex(rng))
                last_cid = cid
                ids.append(cid)
            if len(ids) > 600:
                del ids[:100]

            payload = {"command_id": cid, "action": action, "actor": "rand",
                       "args": args}
            if action not in ("lease_acquire", "lease_renew", "lease_release"):
                payload["expected_revision"] = revision
                if lease is None:
                    # 随机动作没有租约时先申请一个
                    try:
                        acquired = await state.execute({
                            "command_id": "r-lease-%d" % i,
                            "action": "lease_acquire", "actor": "rand",
                            "args": {"ttl_sec": 15},
                        }, now_ms=base + i * 10)
                        lease = acquired["lease_id"]
                    except ShowCommandError:
                        lease = None
                payload["lease_id"] = lease

            prev_revision = state.snapshot(base + i * 10)["revision"]
            try:
                result = await state.execute(payload, now_ms=base + i * 10,
                                             executor=lambda a, x: {"sessionid": "s"})
            except ShowCommandError as exc:
                errors += 1
                self.assertIn(exc.status, (400, 403, 409), "unexpected status")
                revision = state.snapshot(base + i * 10)["revision"]
                if exc.code == "lease_required":
                    active = state.active_lease(base + i * 10)
                    lease = active["id"] if active else None
                assert_invariants("error-i=%d action=%s" % (i, action))
                continue

            current = state.snapshot(base + i * 10)["revision"]
            if action == "lease_acquire":
                lease = result.get("lease_id") or lease
            if result.get("duplicate"):
                duplicates += 1
                self.assertEqual(current, prev_revision,
                                 "duplicate must not bump revision")
            else:
                successes += 1
                if action not in ("lease_acquire", "lease_renew", "lease_release",
                                  "say_text", "interrupt"):
                    self.assertEqual(current, prev_revision + 1,
                                     "mutating action should bump exactly once")
                else:
                    self.assertEqual(current, prev_revision,
                                     "non-mutating action must not bump")
            for key in ("revision", "state", "duplicate", "degraded", "ack"):
                self.assertIn(key, result)
            self.assertEqual(result["revision"], result["state"]["revision"])
            revision = current
            assert_invariants("ok-i=%d action=%s" % (i, action))

        # 0 不变量违反由 assert_invariants 保证；这里只做总量核对
        self.assertEqual(successes + duplicates + errors, 10000)
        self.assertGreater(successes, 5000)

    async def test_async_prepare_revalidates_revision_before_mutating(self):
        lease = await self._acquire()
        gate = asyncio.Event()

        async def delayed(payload, action):
            await gate.wait()

        first = asyncio.create_task(self.state.execute({
            "actor": "director", "action": "preview_set", "lease_id": lease,
            "expected_revision": 0, "command_id": "slow-a",
            "args": {"scene": "holding", "data": {"title": "A"}},
        }, prepare=delayed))
        await asyncio.sleep(0)
        second = await self.state.execute({
            "actor": "director", "action": "preview_set", "lease_id": lease,
            "expected_revision": 0, "command_id": "fast-b",
            "args": {"scene": "holding", "data": {"title": "B"}},
        })
        self.assertEqual(second["revision"], 1)
        gate.set()
        with self.assertRaises(ShowCommandError) as caught:
            await first
        self.assertEqual(caught.exception.status, 409)
        snap = self.state.snapshot()
        self.assertEqual(snap["preview"]["data"]["title"], "B")
        self.assertEqual(snap["revision"], 1)


class AuditPersistenceTest(unittest.TestCase):
    """#349：审计重启不再归零；查询内存/文件混合且降级可见。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmpdir = Path(self._tmp.name)
        self.audit = self.tmpdir / "audit.jsonl"

    def _write_rows(self, count, *, base_ts=1_000, broken=()):
        rows = [{"ts": base_ts + i, "revision": i, "action": "lease_renew",
                 "actor": "tester", "command_id": "cmd-%04d" % i,
                 "status": "ok", "duplicate": False} for i in range(count)]
        lines = [json.dumps(row, ensure_ascii=False) for row in rows]
        for index in broken:
            lines[index] = '{"ts": 10, "action": "broken"'
        self.audit.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
        return rows

    def test_restart_restores_recent_records_newest_first(self):
        self._write_rows(620)
        state = ShowState(state_path="", audit_path=str(self.audit))
        items = state.audit_items(limit=3)
        self.assertEqual([item["ts"] for item in items], [1_619, 1_618, 1_617])
        full = state.audit_items(limit=500)
        self.assertEqual(len(full), 500)
        self.assertEqual(full[-1]["ts"], 1_120)
        # 内存窗口（500 条）以外仍从文件补齐，且不标注降级
        page = state.audit_page(limit=120, before=1_120)
        self.assertNotIn("degraded", page)
        self.assertEqual([item["ts"] for item in page["items"]],
                         list(range(1_119, 999, -1)))

    def test_new_writes_land_in_memory_and_file_after_restore(self):
        self._write_rows(600)
        state = ShowState(state_path="", audit_path=str(self.audit))
        state._audit({"action": "audio_set", "actor": "director",
                      "command_id": "live-1", "status": "ok"})
        items = state.audit_items(limit=2)
        self.assertEqual(items[0]["command_id"], "live-1")
        self.assertEqual(items[1]["ts"], 1_599)
        lines = self.audit.read_text(encoding="utf-8").splitlines()
        self.assertEqual(json.loads(lines[-1])["command_id"], "live-1")

    def test_tail_reader_skips_broken_and_truncated_lines_without_rewriting(self):
        self._write_rows(10, broken=(4,))
        with self.audit.open("ab") as handle:
            handle.write(b'{"ts": 2000, "action": "half')  # 崩溃留下的半行
        before_bytes = self.audit.read_bytes()
        state = ShowState(state_path="", audit_path=str(self.audit))
        page = state.audit_page(limit=50)
        self.assertEqual(len(page["items"]), 9)
        self.assertTrue(page["degraded"])
        self.assertIn("malformed_lines", page["degraded_reason"])
        self.assertEqual(page["source"], "memory")
        self.assertEqual(self.audit.read_bytes(), before_bytes)

    def test_missing_audit_file_is_not_degraded_but_warns_once(self):
        with self.assertLogs("utils.logger", level="WARNING") as logs:
            state = ShowState(state_path="", audit_path=str(self.tmpdir / "absent.jsonl"))
            page = state.audit_page(limit=10)
            second = state.audit_page(limit=10)
        self.assertEqual(page["items"], [])
        self.assertNotIn("degraded", page)
        self.assertEqual(second["items"], [])
        self.assertEqual(len(logs.output), 1, logs.output)
        self.assertIn("文件不存在，按尚未产生审计处理", logs.output[0])
        self.assertIn("absent.jsonl", logs.output[0])

    def test_unreadable_audit_path_is_degraded_not_normal_empty(self):
        self.audit.mkdir()  # 路径是目录：open() 抛 IsADirectoryError
        state = ShowState(state_path="", audit_path=str(self.audit))
        page = state.audit_page(limit=10)
        self.assertEqual(page["items"], [])
        self.assertTrue(page["degraded"])
        self.assertEqual(page["degraded_reason"], "audit_read_failed")
        self.assertEqual(page["source"], "memory")

    def test_concurrent_appends_keep_one_whole_json_per_line(self):
        state = ShowState(state_path="", audit_path=str(self.audit))
        threads, per_thread = 8, 25

        def writer(index):
            for seq in range(per_thread):
                state._audit({"action": "lease_renew",
                              "actor": "t%d" % index,
                              "command_id": "c-%d-%d" % (index, seq),
                              "status": "ok"})

        workers = [threading.Thread(target=writer, args=(i,))
                   for i in range(threads)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
        lines = self.audit.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), threads * per_thread)
        parsed = [json.loads(line) for line in lines]
        self.assertEqual(len({row["command_id"] for row in parsed}),
                         threads * per_thread)


def uuid_hex(rng):
    return "".join(rng.choice("0123456789abcdef") for _ in range(8))


if __name__ == "__main__":
    unittest.main()
