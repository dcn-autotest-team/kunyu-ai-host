"""Program voice switching must actually rebuild a stale program session.

音色是 ``/offer`` 的会话参数：带 refaudio/节目设置去续接一个已存在的节目会话
时，服务端会保留旧会话音色。页面于是“连接成功、声音还是原来那个”。编导台
「节目设置」承诺“下一次打开/重连画面生效”，所以设置变了就必须重建节目。

但重建的判据只能是“建会话时的节目设置 vs 现在的节目设置”，不能拿会话实际
REF_FILE 去比：显式 refaudio 的会话（音频测试/外部集成）会被另一个页面反复
重建，形成抢会话的循环（2026-12-08 实测过）。
"""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription

from server import rtc_manager as rtc_module
from server import programme_state
from server.session_manager import SessionManager


class VoiceAvatar:
    """Minimal avatar exposing what RTCManager reads (opt.REF_FILE/programme_voice)."""

    def __init__(self, sessionid, voice, programme_voice):
        self.quit_event = None
        self.msgqueues = []
        self.opt = SimpleNamespace(sessionid=sessionid, REF_FILE=voice,
                                   programme_voice=programme_voice)

    def render(self, quit_event):
        self.quit_event = quit_event
        quit_event.wait()

    def flush_talk(self):
        pass

    def add_msgqueue(self, msgqueue):
        self.msgqueues.append(msgqueue)


class ProgramVoiceTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.sessions = object.__new__(SessionManager)
        self.sessions.__init__()

        def _build(sid, params):
            # 与 app.build_avatar_session 同口径：请求 refaudio 优先；同时记下
            # 建会话那一刻的节目设置（不是最终会话音色）。
            setting = programme_state.programme_voice() or "config-default"
            voice = str(params.get("refaudio") or "").strip() or setting
            return VoiceAvatar(sid, voice, programme_state.programme_voice()
                               or "config-default")

        self.sessions.init_builder(_build)
        patcher = patch.object(rtc_module, "session_manager", self.sessions)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.rtc = rtc_module.RTCManager(SimpleNamespace(stun="", REF_FILE="config-default"))
        active = patch.object(rtc_module.RTCManager, "_meeting_active_session",
                              lambda self: None)
        active.start()
        self.addCleanup(active.stop)
        self.addAsyncCleanup(self.rtc.shutdown)
        app = web.Application()
        app.router.add_post("/offer", self.rtc.handle_offer)
        self.http = TestClient(TestServer(app))
        await self.http.start_server()
        self.addAsyncCleanup(self.http.close)

    async def _offer(self, refaudio=None, viewer_id="v1", resume=None,
                     new_session=False):
        client = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self.addAsyncCleanup(client.close)
        client.addTransceiver("audio", direction="recvonly")
        client.addTransceiver("video", direction="recvonly")
        await client.setLocalDescription(await client.createOffer())
        body = {"sdp": client.localDescription.sdp, "type": "offer"}
        if viewer_id is not None:
            body["viewer_id"] = viewer_id
        if refaudio is not None:
            body["refaudio"] = refaudio
        if resume:
            body["resume"] = resume
        if new_session:
            body["new_session"] = True
        async with self.http.post("/offer", json=body) as resp:
            answer = await resp.json()
        await client.setRemoteDescription(
            RTCSessionDescription(sdp=answer["sdp"], type="answer"))
        return client, answer

    def _voices(self):
        return {sid: getattr(avatar.opt, "REF_FILE", "")
                for sid, avatar in self.sessions.sessions.items() if avatar}

    async def test_changed_program_voice_rebuilds_stale_session(self):
        with patch.object(programme_state, "programme_voice", return_value="voice_a"):
            _, first = await self._offer(refaudio="voice_a")
        sid_a = first["sessionid"]

        with patch.object(programme_state, "programme_voice", return_value="voice_b"):
            _, second = await self._offer(refaudio="voice_b", viewer_id="v2")
            sid_b = second["sessionid"]
            self.assertNotEqual(sid_a, sid_b, "stale session must be rebuilt")
            self.assertEqual(self._voices().get(sid_b), "voice_b")
            self.assertNotIn(sid_a, self.sessions.sessions)
            self.assertEqual(second.get("voice"), "voice_b")

            # 设置没再变：再次连接必须复用同一个节目，不能每次重建。
            _, third = await self._offer(refaudio="voice_b", viewer_id="v3")
            self.assertEqual(third["sessionid"], sid_b)

    async def test_resume_after_programme_change_rebuilds(self):
        # 同一个标签页刷新（带 resume）：设置变了也必须重建，不能续接旧音色。
        with patch.object(programme_state, "programme_voice", return_value="voice_a"):
            _, first = await self._offer(refaudio="voice_a")
        sid_a = first["sessionid"]
        with patch.object(programme_state, "programme_voice", return_value="voice_b"):
            _, second = await self._offer(refaudio=None, viewer_id="v1", resume=sid_a)
        self.assertNotEqual(second["sessionid"], sid_a)
        self.assertEqual(self._voices().get(second["sessionid"]), "voice_b")

    async def test_program_voice_applies_when_request_has_no_refaudio(self):
        # 舞台页不再自带音色：请求缺省时用编导台保存的节目音色。
        with patch.object(programme_state, "programme_voice", return_value="voice_b"):
            _, answer = await self._offer(refaudio=None)
        self.assertEqual(self._voices().get(answer["sessionid"]), "voice_b")

    async def test_explicit_session_voice_does_not_churn(self):
        # 设置未变时，带 refaudio 的会话（测试/外部集成）不能被别的页面反复
        # 重建：第二个不带 refaudio 的连接应直接加入它。
        with patch.object(programme_state, "programme_voice", return_value="voice_b"):
            _, first = await self._offer(refaudio="voice_a", viewer_id="v1")
            sid = first["sessionid"]
            self.assertEqual(self._voices().get(sid), "voice_a")
            _, second = await self._offer(refaudio=None, viewer_id="v2")
            self.assertEqual(second["sessionid"], sid, "must not rebuild unchanged setting")
            self.assertEqual(second.get("voice"), "voice_a")

    async def test_browser_new_session_without_refaudio_joins_current_programme(self):
        # 旧舞台页在“节目音色设置为空”时会把空串当成换声，每次重连都带
        # new_session 且不带 refaudio。浏览器重连不是重建请求，必须复用当前
        # 节目；不带 viewer_id 的基准工具仍保留显式新建语义。
        with patch.object(programme_state, "programme_voice", return_value=""):
            _, first = await self._offer(refaudio=None, viewer_id="v1")
            sid = first["sessionid"]
            _, reconnect = await self._offer(
                refaudio=None, viewer_id="v1", new_session=True)
            self.assertEqual(reconnect["sessionid"], sid)
            self.assertIn(sid, self.sessions.sessions)
            _, tool = await self._offer(
                refaudio=None, viewer_id=None, new_session=True)
            self.assertNotEqual(tool["sessionid"], sid)
