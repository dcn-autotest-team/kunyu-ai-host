"""The real isolated process can be killed and reaped even on repeated cancellation."""
import asyncio
import io
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from server import wav_rehearsal_routes as routes

TOKEN = "synthetic-worker-test-control"


class WavWorkerProcessTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="wav-worker-proof-")
        self.addCleanup(tmp.cleanup)
        self.marker = Path(tmp.name) / "worker-running"
        path = Path(__file__).resolve()
        self.models = routes.WavModels(path, path, path)
        self.processes = []
        original = routes._spawn_worker

        async def spawn():
            process = await original()
            self.processes.append(process)
            return process

        watcher = mock.patch.object(routes, "_spawn_worker", side_effect=spawn)
        watcher.start()
        self.addCleanup(watcher.stop)
        env = mock.patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": TOKEN})
        env.start()
        self.addCleanup(env.stop)

    def command(self, *, hangs):
        fixture = f"""
import os
import pathlib
import time
from server import wav_rehearsal_worker as entry
original = entry.process_request
def sample(source):
    assert not os.getenv("KUNYU_CONTROL_TOKEN")
    assert source.readline().endswith(b"\\n")
    assert source.read() == b"no real voice"
    pathlib.Path({str(self.marker)!r}).touch()
    if {hangs!r}:
        time.sleep(900)
    return {{"status": "unlabeled", "markdown": "合成转写", "total": 2, "labeled": 0}}
entry.process_request = sample
raise SystemExit(entry.main())
"""
        return (sys.executable, "-c", fixture)

    async def wait_until_running(self):
        for _ in range(300):
            if self.marker.is_file():
                return
            await asyncio.sleep(0.01)
        self.fail("the synthetic native worker never reached its fixture")

    def assert_reaped(self):
        self.assertTrue(self.processes)
        for process in self.processes:
            self.assertIsNotNone(process.returncode, f"worker {process.pid} survived")

    async def test_timeout_terminates_child_and_next_trial_finishes(self):
        with mock.patch.object(routes, "_worker_command", return_value=self.command(hangs=True)), \
                mock.patch.object(routes, "WORKER_SECONDS", 2):
            with self.assertRaises(routes.WorkerTimeout):
                await routes._run_worker(io.BytesIO(b"no real voice"), self.models,
                                         disconnected=lambda: False, meeting_live=lambda: False)
        self.assertTrue(self.marker.is_file())
        self.assert_reaped()
        with mock.patch.object(routes, "_worker_command", return_value=self.command(hangs=False)):
            next_report = await routes._run_worker(io.BytesIO(b"no real voice"), self.models,
                                                   disconnected=lambda: False, meeting_live=lambda: False)
        self.assertEqual(next_report["markdown"], "合成转写")
        self.assertEqual(len(self.processes), 2)
        self.assert_reaped()

    async def test_disconnect_while_native_call_is_hung_reaps_child(self):
        disconnected = asyncio.Event()
        with mock.patch.object(routes, "_worker_command", return_value=self.command(hangs=True)):
            task = asyncio.create_task(routes._run_worker(
                io.BytesIO(b"no real voice"), self.models, disconnected=disconnected.is_set,
                meeting_live=lambda: False,
            ))
            try:
                await self.wait_until_running()
                disconnected.set()
                with self.assertRaises(routes.WorkerDisconnected):
                    await asyncio.wait_for(task, timeout=3)
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
        self.assert_reaped()

    async def test_official_meeting_can_stop_hung_trial_without_waiting_on_job_lock(self):
        meeting_live = asyncio.Event()
        with mock.patch.object(routes, "_worker_command", return_value=self.command(hangs=True)):
            job = asyncio.create_task(routes._run_worker(
                io.BytesIO(b"no real voice"), self.models, disconnected=lambda: False,
                meeting_live=meeting_live.is_set,
            ))
            try:
                await self.wait_until_running()
                meeting_live.set()
                with self.assertRaises(routes.WorkerMeetingLive):
                    await asyncio.wait_for(job, timeout=3)
            finally:
                if not job.done():
                    job.cancel()
                    await asyncio.gather(job, return_exceptions=True)
        self.assert_reaped()

    async def test_double_cancel_holds_route_slot_and_stream_until_reap(self):
        slot = asyncio.Lock()
        request = SimpleNamespace(
            headers={"X-Control-Token": TOKEN, "Sec-Fetch-Site": "same-origin",
                     routes.CONSENT_HEADER: routes.CONSENT_VALUE},
            app={routes.LOCK: slot}, transport=SimpleNamespace(is_closing=lambda: False),
        )
        data = io.BytesIO(b"no real voice")
        entered, release = asyncio.Event(), asyncio.Event()
        retire = routes._retire_worker

        async def held_cleanup(*args):
            entered.set()
            await release.wait()
            await retire(*args)

        with mock.patch.object(routes, "_worker_command", return_value=self.command(hangs=True)), \
                mock.patch.object(routes, "_read_wav", return_value=data) as read, \
                mock.patch.object(routes, "_configured_models", return_value=self.models), \
                mock.patch.object(routes, "_retire_worker", side_effect=held_cleanup):
            task = asyncio.create_task(routes.upload(request, meeting_live=lambda: False))
            try:
                await self.wait_until_running()
                task.cancel()
                await asyncio.wait_for(entered.wait(), timeout=3)
                task.cancel()
                await asyncio.sleep(0)
                self.assertFalse(task.done())
                self.assertTrue(slot.locked())
                self.assertFalse(data.closed)
                later = await routes.upload(request, meeting_live=lambda: False)
                self.assertEqual(later.status, 409)
                read.assert_awaited_once()
            finally:
                release.set()
                if not task.done():
                    try:
                        await asyncio.wait_for(task, timeout=3)
                    except asyncio.CancelledError:
                        pass
        self.assertTrue(data.closed)
        self.assertFalse(slot.locked())
        self.assert_reaped()

    async def test_reject_large_reply_without_reading_output_or_leaving_process(self):
        fixture = """import sys
pipe = sys.stdout.buffer
pipe.write((2**24).to_bytes(4, "big"))
while True:
    pipe.write(b"x" * 65536)
    pipe.flush()
"""
        with mock.patch.object(routes, "_worker_command", return_value=(sys.executable, "-c", fixture)):
            with self.assertRaises(ValueError):
                await routes._run_worker(io.BytesIO(b"no real voice"), self.models,
                                         disconnected=lambda: False, meeting_live=lambda: False)
        self.assert_reaped()
