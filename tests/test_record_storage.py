"""Run in scratch directories only: old paths, external media, failure and rollback."""
import errno
import os
from pathlib import Path
import queue
import shutil
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from server import avatar_routes, routes, stage_cover_routes
from server.session_manager import session_manager
from utils.recording import RecordingError, find_recording, recording_workspace
from utils.storage import data_root

SID = "disk-test-176"


class _StallOutput:
    def __init__(self):
        self.video = []

    def push_video_frame(self, frame):
        self.video.append(frame)

    def queue_depths(self):
        return 0, 0


def _stall_avatar(width=64, height=48):
    """仅装配 audio-only idle/held 帧与录制所需字段的 RemoteMuseAvatar。"""
    from avatars.remote_m150_avatar import RemoteMuseAvatar

    avatar = object.__new__(RemoteMuseAvatar)
    avatar.opt = SimpleNamespace(sessionid=SID)
    avatar.sample_rate = 16000
    avatar.chunk = 320
    avatar.speaking = False
    avatar.recording = avatar._record_closed = False
    avatar._record_lock = threading.RLock()
    avatar._record_tmp = None
    avatar._record_video_pipe = avatar._record_audio_pipe = None
    avatar._record_write_failed = False
    avatar._record_started_at = avatar._record_stop_at = None
    avatar._record_audio_samples = 0
    avatar._record_last_frame = None
    avatar._record_video_queue = avatar._record_worker = None
    avatar.width = avatar.height = 0
    avatar.custom_audiotype = 0
    avatar.custom_img_cycle = {}
    avatar.custom_index = {}
    avatar._idle_frame = np.full((height, width, 3), 80, dtype=np.uint8)
    avatar._last_video_frame = None
    avatar._af_last_video_at = avatar._af_last_idle_at = avatar._af_next_push_at = 0.0
    avatar._video_queue = queue.Queue()
    avatar._af_pending_video = None
    avatar._active_generation = 0
    avatar._render_quit = None
    avatar._playback_lock = threading.Lock()
    avatar.output = _StallOutput()
    return avatar


def _avatar():
    from avatars.base_avatar import BaseAvatar

    avatar = object.__new__(BaseAvatar)
    avatar.opt = SimpleNamespace(sessionid=SID)
    avatar._record_lock = threading.RLock()
    avatar._record_closed = avatar.recording = False
    avatar._record_audio_pipe = avatar._record_video_pipe = None
    avatar._record_tmp = None
    avatar.width = avatar.height = 64
    return avatar


class RecordStorageTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(tmp.name)
        self.root = Path.cwd()
        self.disk = self.root / "数据盘"
        self.disk.mkdir()
        self.target = self.disk / f"{SID}.mp4"
        env = patch.dict(os.environ, KUNYU_DATA_ROOT="", KUNYU_RECORD_DIR="",
                         KUNYU_STAGE_COVERS_DIR="")
        env.start()
        self.addCleanup(env.stop)

    def test_default_read_never_creates_and_legacy_data_path_still_works(self):
        req = SimpleNamespace(app={"opt": SimpleNamespace(data_path="custom")})
        self.assertEqual(Path(avatar_routes._data_path(req)), Path("custom"))
        self.assertIsNone(find_recording(SID))
        self.assertFalse(Path("data").exists())
        with recording_workspace(SID) as tmp:
            self.assertEqual(Path(tmp).parent, self.root / "data" / "record")

    def test_shared_data_root_and_dedicated_override(self):
        os.environ["KUNYU_DATA_ROOT"] = str(self.disk)
        self.assertEqual(data_root(), self.disk)
        req = SimpleNamespace(app={})
        self.assertEqual(Path(avatar_routes._avatars_root(req)), self.disk / "avatars")
        self.assertEqual(stage_cover_routes._dir(), self.disk / "stage_covers")
        self.assertIsNone(find_recording(SID))
        self.assertFalse((self.disk / "record").exists())
        with recording_workspace(SID) as tmp:
            shared = Path(tmp).parent
            self.assertEqual(shared, self.disk / "record")
            (shared / self.target.name).write_bytes(b"existing")
        os.environ["KUNYU_RECORD_DIR"] = str(self.disk)
        self.assertIsNone(find_recording(SID))  # no second lookup on the old disk
        with recording_workspace(SID) as tmp:
            self.assertEqual(Path(tmp).parent, self.disk)
        os.environ.pop("KUNYU_RECORD_DIR")
        self.assertEqual(find_recording(SID).read_bytes(), b"existing")

    def test_remote_idle_frame_uses_same_root_as_managed_avatars(self):
        from avatars.remote_m150_avatar import RemoteMuseAvatar
        os.environ["KUNYU_DATA_ROOT"] = str(self.disk)
        frames = self.disk / "avatars" / "tpl_demo" / "full_imgs"
        frames.mkdir(parents=True)
        frame = frames / "1.jpg"
        frame.touch()
        with patch("cv2.imread", return_value="loaded") as read:
            self.assertEqual(RemoteMuseAvatar._load_idle_frame("tpl_demo"), "loaded")
            read.assert_called_once_with(str(frame))
        self.assertIsNone(RemoteMuseAvatar._load_idle_frame(""))

    def test_unavailable_mount_does_not_fall_back_or_create_it(self):
        missing = self.disk / "unmounted"
        for key in ("KUNYU_RECORD_DIR", "KUNYU_DATA_ROOT"):
            for bad in ("relative", str(missing)):
                with self.subTest(key=key, bad=bad), patch.dict(os.environ, {key: bad}):
                    self.assertIsNone(find_recording(SID))
                    with self.assertRaises(RecordingError) as caught:
                        recording_workspace(SID)
                    self.assertNotIn(str(self.disk), str(caught.exception))
        self.assertFalse(missing.exists())
        self.assertFalse(Path("data").exists())

    def test_directory_symlink_allowed_but_not_individual_file_links(self):
        link = self.root / "mount"
        link.symlink_to(self.disk, target_is_directory=True)
        os.environ["KUNYU_RECORD_DIR"] = str(link)
        self.target.touch()
        self.assertIsNone(find_recording(SID))
        self.target.write_bytes(b"movie")
        self.assertEqual(find_recording(SID), self.target)
        (self.disk / "other.mp4").symlink_to(self.target)
        for name in ("other", "/", "../x", "a\\b", "x:y", "x" * 65):
            self.assertIsNone(find_recording(name))
        with self.assertRaises(RecordingError):
            recording_workspace("../x")

    def _staged(self):
        avatar = _avatar()
        encoder = Mock()
        encoder.wait.return_value = 0
        with patch("subprocess.Popen", return_value=encoder):
            avatar.start_recording()
        tmp = Path(avatar._record_tmp.name)
        (tmp / "video.mp4").write_bytes(b"new video")
        return avatar, tmp

    def test_retargeted_directory_symlink_cannot_redirect_pending_rename(self):
        link = self.root / "link"
        link.symlink_to(self.disk, target_is_directory=True)
        os.environ["KUNYU_RECORD_DIR"] = str(link)
        avatar, tmp = self._staged()
        link.unlink()
        link.symlink_to(self.root, target_is_directory=True)
        avatar.stop_recording()
        self.assertEqual(self.target.read_bytes(), b"new video")
        self.assertFalse((self.root / self.target.name).exists())
        self.assertFalse(tmp.exists())

    def test_no_copy_on_replace_error_and_old_movie_survives(self):
        os.environ["KUNYU_RECORD_DIR"] = str(self.disk)
        self.target.write_bytes(b"old")
        for code in (errno.EXDEV, errno.ENOSPC, errno.EACCES):
            avatar, tmp = self._staged()
            err = OSError(code, "private", str(self.disk))
            with self.subTest(code=code), patch("os.replace", side_effect=err):
                with self.assertRaises(RecordingError) as caught:
                    avatar.stop_recording()
                self.assertNotIn(str(self.disk), str(caught.exception))
                self.assertEqual(self.target.read_bytes(), b"old")
                self.assertFalse(tmp.exists())
                self.assertFalse(avatar.recording)

    def test_encoder_pipe_failure_does_not_commit_a_short_file(self):
        os.environ["KUNYU_RECORD_DIR"] = str(self.disk)
        self.target.write_bytes(b"old")
        avatar, tmp = self._staged()
        avatar._record_video_pipe.stdin.closed = False
        avatar._record_video_pipe.stdin.write.side_effect = BrokenPipeError()
        avatar.record_video_data(Mock())
        with self.assertRaisesRegex(RecordingError, "写入中断"):
            avatar.stop_recording()
        self.assertEqual(self.target.read_bytes(), b"old")
        self.assertFalse(tmp.exists())

    def test_insufficient_mux_space_preserves_old_movie(self):
        os.environ["KUNYU_RECORD_DIR"] = str(self.disk)
        self.target.write_bytes(b"old")
        avatar, tmp = self._staged()
        (tmp / "audio.aac").write_bytes(b"new audio")
        with patch("shutil.disk_usage", return_value=SimpleNamespace(free=2)), \
                patch("subprocess.run") as mux, self.assertRaisesRegex(RecordingError, "空间不足"):
            avatar.stop_recording()
        mux.assert_not_called()
        self.assertEqual(self.target.read_bytes(), b"old")
        self.assertFalse(tmp.exists())

    def test_mux_failure_hides_paths_and_keeps_old_file(self):
        os.environ["KUNYU_RECORD_DIR"] = str(self.disk)
        self.target.write_bytes(b"old")
        avatar, tmp = self._staged()
        (tmp / "audio.aac").write_bytes(b"new audio")
        failure = subprocess.CalledProcessError(1, "ffmpeg", stderr=str(tmp))
        with patch("subprocess.run", side_effect=failure), self.assertRaises(RecordingError) as caught:
            avatar.stop_recording()
        self.assertNotIn(str(tmp), str(caught.exception))
        self.assertEqual(self.target.read_bytes(), b"old")
        self.assertFalse(tmp.exists())

    async def test_full_or_readonly_disk_returns_409_without_paths(self):
        os.environ["KUNYU_RECORD_DIR"] = str(self.disk)
        app = web.Application()
        app.router.add_post("/record", routes.record)
        avatar = _avatar()
        session_manager.add_session(SID, avatar)
        self.addCleanup(session_manager.remove_session, SID)
        async with TestClient(TestServer(app)) as client:
            for failure in (patch("shutil.disk_usage", return_value=SimpleNamespace(free=0)),
                            patch("tempfile.TemporaryDirectory", side_effect=PermissionError(str(self.disk)))):
                with failure:
                    res = await client.post("/record", json={"sessionid": SID, "type": "start_record"})
                    self.assertEqual(res.status, 409)
                    self.assertNotIn(str(self.disk), await res.text())
                    self.assertFalse(avatar.recording)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires ffmpeg and ffprobe")
    async def test_real_recording_download_head_and_range(self):
        import numpy as np
        from app import download_record

        os.environ["KUNYU_RECORD_DIR"] = str(self.disk)
        app = web.Application()
        app.router.add_post("/record", routes.record)
        app.router.add_get("/record/{sessionid}", download_record)
        avatar = _avatar()
        session_manager.add_session(SID, avatar)
        self.addCleanup(session_manager.remove_session, SID)
        self.addCleanup(avatar.close_recording)
        async with TestClient(TestServer(app)) as client:
            for audio in (True, False):
                start = await client.post("/record", json={"type": "start_record", "sessionid": SID})
                self.assertEqual((start.status, (await start.json())["code"]), (200, 0))
                scratch = Path(avatar._record_tmp.name)
                self.assertEqual(scratch.parent, self.disk)
                for n in range(10):
                    avatar.record_video_data(np.full((64, 64, 3), n, dtype=np.uint8))
                    if audio:
                        avatar.record_audio_data(np.full(640, 64, dtype=np.int16))
                end = await client.post("/record", json={"type": "end_record", "sessionid": SID})
                self.assertEqual((end.status, (await end.json())["code"]), (200, 0))
                self.assertFalse(scratch.exists())
                self.assertFalse(Path("data").exists())
                streams = subprocess.check_output([
                    "ffprobe", "-v", "error", "-show_entries", "stream=codec_type",
                    "-of", "csv=p=0", str(self.target),
                ], text=True, timeout=10).split()
                self.assertEqual(sorted(streams), ["audio", "video"] if audio else ["video"])
                url = f"/record/{SID}"
                head = await client.head(url)
                self.assertEqual((head.status, head.content_length), (200, self.target.stat().st_size))
                part = await client.get(url, headers={"Range": "bytes=0-7"})
                self.assertEqual((part.status, await part.read()), (206, self.target.read_bytes()[:8]))

    @unittest.skipUnless(shutil.which("ffprobe"), "requires ffprobe")
    async def test_audio_only_stall_frame_records_video_and_audio_duration(self):
        from app import download_record  # noqa: F401  (env already isolated)

        os.environ["KUNYU_RECORD_DIR"] = str(self.disk)
        app = web.Application()
        app.router.add_post("/record", routes.record)
        avatar = _stall_avatar(width=160, height=90)
        session_manager.add_session(SID, avatar)
        self.addCleanup(session_manager.remove_session, SID)
        self.addCleanup(avatar.close_recording)
        async with TestClient(TestServer(app)) as client:
            # 还没推过任何 idle/held 帧：仍是 409；错误会话仍是 404。
            before = await client.post("/record", json={"type": "start_record", "sessionid": SID})
            self.assertEqual(before.status, 409)
            self.assertIn("还没出帧", (await before.json())["msg"])
            wrong = await client.post("/record", json={"type": "start_record", "sessionid": "nope"})
            self.assertEqual(wrong.status, 404)

            self.assertTrue(avatar._push_stall_video_frame(now=time.perf_counter()))
            self.assertEqual((avatar.width, avatar.height), (160, 90))
            start = await client.post("/record", json={"type": "start_record", "sessionid": SID})
            self.assertEqual((start.status, (await start.json())["code"]), (200, 0))
            self.assertTrue(avatar.recording)

            # 0.4s 纯音频台词，期间只推送 idle/held 帧（音频缓存路径没有真实视频帧）。
            deadline = time.perf_counter() + 0.4
            while time.perf_counter() < deadline:
                avatar.record_audio_data(np.full(320, 1200, dtype=np.int16))
                avatar._push_stall_video_frame()
                time.sleep(0.02)
            # 0.3s 句间静音：画面继续，录像也应补齐，不出现明显时长偏差。
            gap_end = time.perf_counter() + 0.3
            while time.perf_counter() < gap_end:
                avatar._push_stall_video_frame()
                time.sleep(0.02)

            end = await client.post("/record", json={"type": "end_record", "sessionid": SID})
            self.assertEqual((end.status, (await end.json())["code"]), (200, 0))
            self.assertFalse(avatar.recording)
            self.assertTrue(self.target.exists())
            probe = subprocess.check_output([
                "ffprobe", "-v", "error", "-show_entries",
                "format=duration:stream=codec_type,duration", "-of", "json",
                str(self.target),
            ], text=True, timeout=10)
            import json
            info = json.loads(probe)
            streams = {s["codec_type"]: float(s["duration"]) for s in info["streams"]}
            self.assertEqual(set(streams), {"video", "audio"})
            self.assertGreaterEqual(streams["video"], 0.6)
            self.assertGreaterEqual(streams["audio"], 0.6)
            self.assertLess(abs(streams["video"] - streams["audio"]), 0.25)

    def test_recording_worker_does_not_block_caller_and_overflow_fails(self):
        os.environ["KUNYU_RECORD_DIR"] = str(self.disk)
        release = threading.Event()

        class BlockedEncoder:
            def __init__(self):
                self.stdin = SimpleNamespace(
                    closed=False, write=self.write, close=lambda: None)
                self.kill_called = False

            def write(self, data):
                release.wait(2.0)

            def wait(self, timeout=None):
                return 0

            def kill(self):
                self.kill_called = True
                release.set()

        encoder = BlockedEncoder()
        avatar = _avatar()
        with patch("subprocess.Popen", return_value=encoder):
            avatar.start_recording()
        started = time.perf_counter()
        for _ in range(40):
            avatar.record_video_data(np.full((64, 64, 3), 7, dtype=np.uint8))
        self.assertLess(time.perf_counter() - started, 0.5)
        release.set()
        with self.assertRaisesRegex(RecordingError, "写入中断"):
            avatar.stop_recording()
