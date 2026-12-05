"""Meeting state snapshot / restart resume tests.

Runs entirely in a temporary HOST_STATE_DIR with fakes; no real ASR, TTS,
network service, systemd or production path is touched. The feature defaults
to off and all four required scenarios are covered here:
write+restore, corrupt file, closed/stale file, and flag off.
"""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from host.brain import MeetingHost, host_state_resume_enabled
from host.runner import HostRunner

STATE_ENV = {
    "HOST_STATE_RESUME": "1",
    "HOST_STATE_INTERVAL": "1.0",
    "HOST_STATE_MAX_BYTES": "262144",
    "HOST_STATE_MAX_AGE": "3600",
    "HOST_MINUTES_DISABLED": "1",
    "KB_ENABLED": "0",
    "HOST_FLOOR_V2": "0",
}


class FakeASR:
    connected = True
    error = None

    def send_pcm(self, pcm):
        pass

    def finish(self):
        pass

    def close(self):
        pass


class FakeSource:
    frames = 0
    last_rms = 0.0
    completed = False
    error = None

    def stop(self):
        pass


class StateTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name) / "host_state"
        env = dict(STATE_ENV, HOST_STATE_DIR=str(self.state_dir))
        self.env = patch.dict(os.environ, env, clear=False)
        self.env.start()
        self.hosts = []

    def tearDown(self):
        for host in self.hosts:
            try:
                host.release_speech_worker()
            except Exception:
                pass
        self.env.stop()
        self.tmp.cleanup()

    def make_host(self, sessionid="sid", agenda=None, meeting_id="m-state"):
        host = MeetingHost(
            sessionid,
            agenda or [{"title": "项目进展同步", "minutes": 5},
                      {"title": "风险确认", "minutes": 5},
                      {"title": "收尾", "minutes": 2}],
            meeting_id=meeting_id,
        )
        self.hosts.append(host)
        return host

    def path_for(self, meeting_id="m-state"):
        return self.state_dir / (meeting_id + ".json")


class SnapshotWriteRestoreTest(StateTestBase):
    def test_round_trip_restores_key_state(self):
        writer = self.make_host("old-sid")
        writer.state = "discussing"
        writer.current = 1
        writer.started_at = time.time() - 90
        writer.item_started_at = time.time() - 30
        writer.agenda[0]["status"] = "done"
        writer.agenda[1]["status"] = "active"
        writer.agenda[2]["status"] = "pending"
        writer.transcript.append({"t": 12.5, "text": "已经说过的内容"})
        writer.host_log.append({"t": 13.0, "kind": "advance",
                                "text": "接下来进入第二项：风险确认"})

        self.assertTrue(writer.snapshot_state())
        path = self.path_for()
        self.assertTrue(path.is_file())
        raw = json.loads(path.read_text(encoding="utf-8"))
        for key in ("sessionid", "agenda", "current", "transcript", "host_log",
                    "state", "meeting_id", "saved_at"):
            self.assertIn(key, raw)
        self.assertEqual(raw["meeting_id"], "m-state")
        self.assertEqual(raw["state"], "discussing")
        self.assertEqual(raw["transcript"][0]["text"], "已经说过的内容")
        # tmp+rename leaves no partial file behind.
        self.assertEqual(list(self.state_dir.glob("*.tmp")), [])

        reader = self.make_host("new-sid", agenda=[{"title": "临时议程", "minutes": 1}],
                                meeting_id="m-state")
        with self.assertLogs("utils.logger", level="INFO") as captured:
            self.assertTrue(reader.restore_from_snapshot())
        self.assertTrue(any("state restored" in line for line in captured.output))

        self.assertEqual(reader.state, "discussing")
        self.assertEqual(reader.sessionid, "new-sid")
        self.assertEqual(reader.current, 1)
        self.assertEqual(reader.agenda[1]["title"], "风险确认")
        self.assertEqual(reader.agenda[1]["status"], "active")
        self.assertEqual(reader.transcript[0]["text"], "已经说过的内容")
        self.assertTrue(any(x.get("kind") == "advance" for x in reader.host_log))
        self.assertTrue(any(x.get("kind") == "restore" for x in reader.host_log))

    def test_size_cap_trims_without_raising(self):
        with patch.dict(os.environ, {"HOST_STATE_MAX_BYTES": "4096"}):
            writer = self.make_host()
            writer.state = "discussing"
            writer.transcript = [{"t": i, "text": "长" * 500} for i in range(30)]
            writer.host_log = [{"t": i, "kind": "host", "text": "长" * 500}
                               for i in range(20)]
            self.assertTrue(writer.snapshot_state())
        path = self.path_for()
        self.assertLessEqual(path.stat().st_size, 4096)
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertLess(len(data["transcript"]), 30)
        self.assertEqual(list(self.state_dir.glob("*.tmp")), [])

    def test_impossible_size_budget_skips_write_quietly(self):
        with patch.dict(os.environ, {"HOST_STATE_MAX_BYTES": "32"}):
            writer = self.make_host()
            writer.state = "discussing"
            self.assertFalse(writer.snapshot_state())
        self.assertFalse(self.path_for().exists())

    def test_start_worker_writes_without_an_explicit_save(self):
        writer = self.make_host()
        writer.speak = lambda *args, **kwargs: None   # no TTS/network
        writer.start()
        deadline = time.time() + 3.0
        while time.time() < deadline and not self.path_for().exists():
            time.sleep(0.05)
        self.assertTrue(self.path_for().is_file())
        data = json.loads(self.path_for().read_text(encoding="utf-8"))
        self.assertEqual(data["state"], "discussing")
        self.assertEqual(data["meeting_id"], "m-state")


class CorruptSnapshotTest(StateTestBase):
    def test_invalid_json_falls_back_to_new_meeting(self):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.path_for().write_text("{not valid json", encoding="utf-8")
        reader = self.make_host()
        with self.assertLogs("utils.logger", level="INFO") as captured:
            self.assertFalse(reader.restore_from_snapshot())
        self.assertTrue(any("ignored" in line.lower() for line in captured.output))
        self.assertEqual(reader.state, "idle")
        self.assertEqual(reader.transcript, [])
        self.assertEqual(reader.agenda[0]["title"], "项目进展同步")

    def test_closed_snapshot_is_not_resumed(self):
        writer = self.make_host()
        writer.state = "closed"
        self.assertTrue(writer.snapshot_state())
        reader = self.make_host()
        self.assertFalse(reader.restore_from_snapshot())
        self.assertEqual(reader.state, "idle")

    def test_stale_snapshot_is_not_resumed(self):
        writer = self.make_host()
        writer.state = "discussing"
        self.assertTrue(writer.snapshot_state())
        path = self.path_for()
        data = json.loads(path.read_text(encoding="utf-8"))
        data["saved_at"] = time.time() - 120
        path.write_text(json.dumps(data), encoding="utf-8")
        with patch.dict(os.environ, {"HOST_STATE_MAX_AGE": "30"}):
            reader = self.make_host()
            self.assertFalse(reader.restore_from_snapshot())
        self.assertEqual(reader.state, "idle")

    def test_out_of_range_current_is_rejected(self):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.path_for().write_text(json.dumps({
            "version": 1,
            "meeting_id": "m-state",
            "state": "discussing",
            "current": 9,
            "agenda": [{"title": "a", "minutes": 1}],
            "transcript": [],
            "host_log": [],
            "saved_at": time.time(),
        }), encoding="utf-8")
        reader = self.make_host()
        with self.assertRaisesRegex(ValueError, "out of range"):
            reader.restore_from_snapshot()


class FeatureFlagOffTest(StateTestBase):
    def test_default_off_writes_nothing_and_restores_nothing(self):
        with patch.dict(os.environ, {"HOST_STATE_RESUME": "0", "HOST_STATE_DIR": str(self.state_dir)}):
            self.assertFalse(host_state_resume_enabled())
            writer = self.make_host()
            writer.state = "discussing"
            writer.transcript.append({"t": 1, "text": "不应落盘"})
            self.assertFalse(writer.snapshot_state())
            self.assertFalse(self.state_dir.exists())
            reader = self.make_host()
            self.assertFalse(reader.restore_from_snapshot())
            self.assertEqual(reader.state, "idle")


class RunnerRestoreTest(StateTestBase):
    def make_runner(self):
        runner = HostRunner()
        runner._session_exists = lambda sid: True

        def fake_input(mode, wav_path=None, device=None, defer_wav=False,
                       capture="server"):
            runner.mode = mode or "loopback"
            runner.asr = FakeASR()
            runner.source = FakeSource()
            runner.device = None

        runner._start_input = fake_input
        return runner

    def stop_runner(self, runner):
        if runner.brain:
            try:
                runner.brain.release_speech_worker()
            except Exception:
                pass
        runner.brain = None
        runner.asr = None
        runner.source = None

    def seed_snapshot(self, meeting_id="m-run"):
        writer = self.make_host("old-sid", meeting_id=meeting_id)
        writer.state = "discussing"
        writer.current = 1
        writer.agenda[0]["status"] = "done"
        writer.agenda[1]["status"] = "active"
        writer.transcript.append({"t": 1.0, "text": "崩溃前已经说过的内容"})
        self.assertTrue(writer.snapshot_state())
        return self.path_for(meeting_id)

    def test_runner_start_restores_same_meeting(self):
        self.seed_snapshot()
        runner = self.make_runner()
        try:
            with patch.object(MeetingHost, "speak", lambda *args, **kwargs: None):
                status = runner.start("new-sid", agenda=[{"title": "新议程", "minutes": 1}],
                                      mode="loopback", meeting_id="m-run")
            self.assertEqual(status["sessionid"], "new-sid")
            self.assertEqual(status["meeting_id"], "m-run")
            self.assertTrue(status["running"])
            self.assertEqual(runner.brain.state, "discussing")
            self.assertEqual(runner.brain.current, 1)
            self.assertEqual(runner.brain.transcript[0]["text"], "崩溃前已经说过的内容")
            self.assertNotEqual(runner.brain.agenda[1]["title"], "新议程")
        finally:
            self.stop_runner(runner)

    def test_corrupt_snapshot_falls_back_to_fresh_runner_meeting(self):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.path_for("m-run").write_text("broken", encoding="utf-8")
        runner = self.make_runner()
        try:
            with patch.object(MeetingHost, "speak", lambda *args, **kwargs: None):
                status = runner.start("new-sid", agenda=[{"title": "风险确认", "minutes": 5}],
                                      mode="loopback", meeting_id="m-run")
            self.assertEqual(status["sessionid"], "new-sid")
            self.assertEqual(runner.brain.state, "discussing")
            self.assertEqual(runner.brain.transcript, [])
        finally:
            self.stop_runner(runner)

    def test_new_only_run_neither_restores_nor_overwrites(self):
        path = self.seed_snapshot()
        before = path.read_text(encoding="utf-8")
        runner = self.make_runner()
        try:
            with patch.object(MeetingHost, "speak", lambda *args, **kwargs: None):
                runner.start("new-sid", agenda=[{"title": "试跑", "minutes": 1}],
                             mode="loopback", meeting_id="m-run", new_only=True)
            self.assertEqual(runner.brain.transcript, [])
            self.assertEqual(path.read_text(encoding="utf-8"), before)
        finally:
            self.stop_runner(runner)

    def test_flag_off_ignores_existing_snapshot(self):
        self.seed_snapshot()
        with patch.dict(os.environ, {"HOST_STATE_RESUME": "0"}):
            runner = self.make_runner()
            try:
                with patch.object(MeetingHost, "speak", lambda *args, **kwargs: None):
                    runner.start("new-sid", agenda=[{"title": "新会议", "minutes": 1}],
                                 mode="loopback", meeting_id="m-run")
                self.assertEqual(runner.brain.transcript, [])
                self.assertEqual(runner.brain.state, "discussing")
            finally:
                self.stop_runner(runner)


if __name__ == "__main__":
    unittest.main()
