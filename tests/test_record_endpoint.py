"""POST /record 失败契约：可读的 409，不再把堆栈丢给页面；容器帧率跟随渲染帧率。"""

import os
import unittest
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from server import routes
from server.session_manager import session_manager
from utils.recording import RecordingError, record_fps

SID = "sid-record"


class RecordingEndpointTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app = web.Application()
        app.router.add_post("/record", routes.record)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        session_manager.remove_session(SID)
        await self.client.close()

    def fake_session(self, start=None, stop=None):
        session = mock.Mock()
        session.start_recording.side_effect = start
        session.stop_recording.side_effect = stop
        session_manager.add_session(SID, session)
        return session

    async def post(self, payload):
        resp = await self.client.post("/record", json=payload)
        return resp.status, await resp.json()

    async def test_start_before_frames_is_conflict_with_actionable_text(self):
        # 画面没出帧时点录制：操作员要看到“等一下再点”，而不是 ValueError 堆栈。
        self.fake_session(start=RecordingError("数字人画面还没出帧，请等画面出现后再开始录制"))
        status, body = await self.post({"type": "start_record", "sessionid": SID})
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], -1)
        self.assertIn("还没出帧", body["msg"])

    async def test_stop_without_frames_says_segment_not_saved(self):
        self.fake_session(stop=RecordingError("录制期间没有采到画面，本段录像未保存"))
        status, body = await self.post({"type": "end_record", "sessionid": SID})
        self.assertEqual(status, 409)
        self.assertIn("本段录像未保存", body["msg"])

    async def test_successful_record_keeps_ok_contract(self):
        session = self.fake_session()
        status, body = await self.post({"type": "start_record", "sessionid": SID})
        self.assertEqual((status, body["code"]), (200, 0))
        session.start_recording.assert_called_once()
        status, body = await self.post({"type": "end_record", "sessionid": SID})
        self.assertEqual((status, body["code"]), (200, 0))
        session.stop_recording.assert_called_once()

    async def test_unknown_session_is_json_404(self):
        # #223 统一错误语义后，未知会话不再用 200 + code=-1 伪装成功。
        status, body = await self.post({"type": "start_record", "sessionid": "nope"})
        self.assertEqual((status, body["code"]), (404, -1))
        self.assertIn("session not found", body["msg"])


class RecordingFpsTest(unittest.TestCase):
    def test_fps_follows_render_env(self):
        # 30fps 出帧写进 25fps 容器会让回放快 20%，所以必须跟随 KUNYU_RENDER_FPS。
        with mock.patch.dict(os.environ, {"KUNYU_RENDER_FPS": "30"}):
            self.assertEqual(record_fps(), 30)
        with mock.patch.dict(os.environ, {"KUNYU_RENDER_FPS": "abc", "REMOTE_RENDER_FPS": "30"}):
            self.assertEqual(record_fps(), 25)  # 非法值回退历史默认，不猜
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(record_fps(), 25)


class RecordingGuardTest(unittest.TestCase):
    """真实守卫：BaseAvatar 在出帧前拒绝录制，异常类型是 RecordingError。"""

    def test_start_recording_without_frames_raises_recording_error(self):
        os.environ.setdefault("TORCH_DEVICE_BACKEND_AUTOLOAD", "0")
        from avatars.base_avatar import BaseAvatar

        avatar = object.__new__(BaseAvatar)  # 只验证守卫，不构造模型/线程
        avatar._record_closed = False
        avatar.recording = False
        avatar.width = 0
        avatar.height = 0
        with self.assertRaises(RecordingError) as caught:
            avatar._start_recording()
        self.assertIn("还没出帧", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
