"""会议生命周期：ShowState 阶段字段 + 观众开始/结束层（开始时间 / BGM）+ 流程条。

A. ShowState 单测：phase/starts_at/share_url 进 snapshot；旧字段缺省/局部更新不炸；
   reset_after_meeting 保留安全画面与结束卡数据。
B. 静态断言：overlay 唯一 id、开始时间文案、BGM 独立音轨与 `/api/public/bgm`、
   「点击开启声音」/「可由管理员替换」、无外链、流程条 starting chip。
C. 隔离 Playwright：aiohttp 静态 web + 可变 `/api/show/state`，固定端口 18223
   （占用时退回临时端口）；不连 8010、不启停 host。覆盖 starting 标题/开始时间/
   倒计时、BGM 404 静默、autoplay 被拒→按钮→手势播放、live 停止、closed 链接、
   安全画面优先、下一场/新实例清空重试。
"""
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
import sys

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server.show_state import ShowState

WEB = REPO_ROOT / "web"
SHOTS = REPO_ROOT / "test-artifacts" / "product" / "shots"
BGM_FILE = WEB / "assets" / "audio" / "bgm-placeholder.mp3"

try:
    from playwright.async_api import async_playwright, expect
except Exception:  # pragma: no cover - 未装 Playwright 时只跳过浏览器类
    async_playwright = None
    expect = None


def _state(**meeting):
    base = {
        "running": False, "state": None, "phase": None,
        "item_title": None, "remaining_sec": None,
        "instance_id": None, "event_id": None, "program_session_id": None,
        "started_at": None, "starts_at": None, "ended_at": None,
        "title": None, "share_url": None,
    }
    base.update(meeting)
    return {
        "revision": 1,
        "mode": "live",
        "program": {"scene": "avatar_live", "data": {}, "since": 1, "prev": []},
        "meeting": base,
        "stage": {"online": True, "connected": True, "stale": False},
        "lease": None,
        "graphic": {"program": None},
        "preview": {},
        "captions": {"visible": False, "mode": "all", "recent": []},
        "audio": {}, "avatar": {}, "display": {},
    }


class ShowStateLifecycleUnitTest(unittest.IsolatedAsyncioTestCase):
    """A：服务端事实源字段（纯内存，不联网、不写生产 state.json）。"""

    def setUp(self):
        self.state = ShowState(state_path="", audit_path="")
        self._seq = 0

    async def _cmd(self, action, args=None, *, lease=None, revision=None):
        self._seq += 1
        payload = {
            "command_id": "a3b-%d-%d" % (id(self), self._seq),
            "action": action,
            "actor": "director",
            "args": args or {},
        }
        if lease is not None:
            payload["lease_id"] = lease
        if revision is not None:
            payload["expected_revision"] = revision
        return await self.state.execute(payload)

    def test_snapshot_carries_phase_fields_and_partial_updates_keep_them(self):
        self.state.update_meeting({
            "running": False, "state": "starting", "phase": "starting",
            "instance_id": "meet_a3b_0001", "title": "2026 年度启动会",
            "starts_at": 1796967600000, "share_url": None,
        })
        meeting = self.state.snapshot()["meeting"]
        self.assertEqual(meeting["phase"], "starting")
        self.assertEqual(meeting["starts_at"], 1796967600000)
        self.assertEqual(meeting["title"], "2026 年度启动会")
        self.assertIsNone(meeting["share_url"])
        # 局部更新（只报 running/state）不能把阶段与预约时间冲掉。
        self.state.update_meeting({"running": True, "state": "discussing"})
        meeting = self.state.snapshot()["meeting"]
        self.assertEqual(meeting["phase"], "starting")
        self.assertEqual(meeting["starts_at"], 1796967600000)
        # 显式 None 才清阶段，并写入分享链接。
        self.state.update_meeting({
            "phase": None, "starts_at": None,
            "share_url": "https://example.test/after-meeting.html?t=v1.a.b",
        })
        meeting = self.state.snapshot()["meeting"]
        self.assertIsNone(meeting["phase"])
        self.assertIsNone(meeting["starts_at"])
        self.assertEqual(meeting["share_url"],
                         "https://example.test/after-meeting.html?t=v1.a.b")

    def test_defaults_and_unrelated_updates_are_safe(self):
        meeting = self.state.snapshot()["meeting"]
        for key in ("phase", "starts_at", "share_url", "title"):
            self.assertIn(key, meeting)
            self.assertIsNone(meeting[key])
        # 空字典 / 无关字段 / 坏 starts_at 都不能炸，也不改倒计时用的字段。
        self.state.update_meeting({})
        self.state.update_meeting({"unrelated": 1})
        self.state.update_meeting({"starts_at": "not-a-number", "phase": None})
        meeting = self.state.snapshot()["meeting"]
        self.assertIsNone(meeting["starts_at"])
        self.assertIsNone(meeting["phase"])

    async def test_reset_after_meeting_keeps_safety_scene_and_closed_card(self):
        lease = (await self._cmd("lease_acquire", {"ttl_sec": 15}))["lease_id"]
        await self._cmd("program_set", {"scene": "holding", "data": {}},
                        lease=lease, revision=0)
        self.state.update_meeting({
            "running": False, "state": "closed", "phase": None,
            "title": "客户交付会", "started_at": 1796967000000,
            "ended_at": 1796967600000,
            "share_url": "https://example.test/after-meeting.html?t=v1.token.sig",
        })
        self.state.reset_after_meeting()
        snap = self.state.snapshot()
        # 安全画面是操作者显式状态；结束卡所需数据不能被收尾清掉。
        self.assertEqual(snap["program"]["scene"], "holding")
        self.assertEqual(snap["meeting"]["state"], "closed")
        self.assertEqual(snap["meeting"]["title"], "客户交付会")
        self.assertEqual(snap["meeting"]["share_url"],
                         "https://example.test/after-meeting.html?t=v1.token.sig")


class IndexMeetingLifecycleStaticTest(unittest.TestCase):
    """B：页面/流程条静态契约（不启浏览器）。"""

    def setUp(self):
        self.text = (WEB / "index.html").read_text(encoding="utf-8")
        self.flow = (WEB / "assets" / "js" / "meeting-flow.js").read_text(encoding="utf-8")

    def test_overlay_ids_are_unique_and_start_time_exists(self):
        for element_id in ("meetingPhaseOverlay", "meetingPhaseStarts",
                           "meetingPhaseBgm", "meetingPhaseBgmAudio",
                           "meetingPhaseBgmPlay", "meetingPhaseBgmNote"):
            self.assertEqual(self.text.count('id="%s"' % element_id), 1,
                             "duplicate id: %s" % element_id)
        self.assertIn("开始时间", self.text)
        self.assertIn("starts <= Date.now()", self.text)
        self.assertIn("即将开始", self.text)

    def test_bgm_is_isolated_track_with_graceful_404(self):
        self.assertIn('<audio id="meetingPhaseBgmAudio" loop preload="auto"', self.text)
        self.assertEqual(self.text.count('id="audio"'), 1)
        self.assertIn("const BGM_SRC = '/api/public/bgm'", self.text)
        self.assertIn("BGM_VOLUME = 0.36", self.text)
        self.assertIn("点击开启声音", self.text)
        self.assertIn("背景音乐 · 可由管理员替换", self.text)
        self.assertIn("bgmAudio.addEventListener('error', bgmFail)", self.text)
        # 404/无配置：play() 被拒时若媒体自身 error 已置位或 NotSupportedError，静默撤控件。
        self.assertIn("bgmAudio.error", self.text)
        self.assertIn("NotSupportedError", self.text)
        # BGM 段不得复用节目主音轨的 enableAudio / #audio。
        bgm_block = self.text[self.text.index("const BGM_SRC"):self.text.index("function tick()")]
        self.assertNotIn("enableAudio", bgm_block)
        self.assertNotIn("getElementById('audio')", bgm_block)
        self.assertNotIn("http://", bgm_block)
        self.assertNotIn("https://", bgm_block)
        self.assertNotIn("cdn.", bgm_block.lower())

    def test_flow_chip_starting_is_read_only(self):
        self.assertIn("meetingPhase === 'starting'", self.flow)
        self.assertIn("setChip('stage', '即将开始'", self.flow)
        # 流程条只读：不出现开局/接管/推进调用。
        for forbidden in ("/api/meeting/start", "/api/host/advance",
                          "/api/show/command", "lease_acquire"):
            self.assertNotIn(forbidden, self.flow)


@unittest.skipIf(async_playwright is None, "Playwright is required for lifecycle checks")
class IndexMeetingLifecycleBrowserTest(unittest.IsolatedAsyncioTestCase):
    """C：隔离实例（静态 web + 可变 show state + 可选 BGM 路由），不连 8010。"""

    async def asyncSetUp(self):
        import os

        from aiohttp import web

        SHOTS.mkdir(parents=True, exist_ok=True)
        if BGM_FILE.is_file():
            self.bgm_bytes = BGM_FILE.read_bytes()
            self.bgm_content_type = "audio/mpeg"
        else:
            # 仓库本体不含 mp3 占位资产；隔离夹具用 0.5s 静音 WAV，
            # 让浏览器真实加载成功，而不是 404 后触发 bgmFail 掩盖场景。
            import io
            import wave
            buf = io.BytesIO()
            with wave.open(buf, "wb") as wav:
                wav.setnchannels(1); wav.setsampwidth(2); wav.setframerate(8000)
                wav.writeframes(b"\x00\x00" * 4000)
            self.bgm_bytes = buf.getvalue()
            self.bgm_content_type = "audio/wav"
        self.state = _state()
        self.bgm_available = False
        self.app = web.Application()
        self.app.router.add_get("/api/show/state", self._show_state)
        self.app.router.add_get("/api/host/status", self._host_status)
        self.app.router.add_get("/api/meeting/list", self._meeting_list)
        self.app.router.add_get("/api/public/bgm", self._bgm)
        self.app.router.add_get("/{path:.*}", self._static)
        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        # 任务要求固定 18223；被占用时退回临时端口并在报告注明。
        self.port_label = "18223"
        try:
            site = web.TCPSite(self.runner, "127.0.0.1", 18223)
            await site.start()
        except OSError:
            self.port_label = "ephemeral"
            site = web.TCPSite(self.runner, "127.0.0.1", 0)
            await site.start()
        self.base = "http://127.0.0.1:%d" % site._server.sockets[0].getsockname()[1]

        self.pw = await async_playwright().start()
        options = {}
        if os.getenv("KUNYU_TEST_CHROMIUM"):
            options["executable_path"] = os.environ["KUNYU_TEST_CHROMIUM"]
        # 允许自动播放，便于验证“实际播放后在 live 停止”；autoplay 被拒场景由 init script 显式 mock。
        self.browser = await self.pw.chromium.launch(
            headless=True, args=["--autoplay-policy=no-user-gesture-required"], **options)
        self.context = await self.browser.new_context(viewport={"width": 1440, "height": 900})
        self.page = await self.context.new_page()
        self.page.set_default_timeout(9000)
        self.errors = []
        self.page.on("pageerror", lambda err: self.errors.append(str(err)))

    async def asyncTearDown(self):
        await self.context.close()
        await self.browser.close()
        await self.pw.stop()
        await self.runner.cleanup()

    async def _show_state(self, request):
        from aiohttp import web
        return web.json_response({"code": 0, "data": self.state})

    async def _host_status(self, request):
        from aiohttp import web
        return web.json_response({"code": 0, "data": {"running": False}})

    async def _meeting_list(self, request):
        from aiohttp import web
        return web.json_response({"code": 0, "data": {"meetings": []}})

    async def _bgm(self, request):
        from aiohttp import web
        if not self.bgm_available or not self.bgm_bytes:
            return web.Response(status=404, text="bgm not configured")
        return web.Response(body=self.bgm_bytes, content_type=self.bgm_content_type,
                            headers={"Cache-Control": "no-store", "Accept-Ranges": "bytes"})

    async def _static(self, request):
        from aiohttp import web
        rel = request.match_info["path"]
        target = (WEB / rel).resolve()
        if not str(target).startswith(str(WEB.resolve())) or not target.is_file():
            return web.Response(status=404)
        return web.FileResponse(target)

    async def open(self):
        # 受控/观众舞台（非独立模式）才启用阶段层；Show Control 自己轮询 show state。
        await self.page.goto(self.base + "/index.html?show_control=1")
        await self.page.wait_for_load_state("domcontentloaded")

    async def _wait_overlay(self, visible=True):
        if visible:
            await expect(self.page.locator("#meetingPhaseOverlay")).to_be_visible()
        else:
            await expect(self.page.locator("#meetingPhaseOverlay")).to_be_hidden()

    async def test_starting_title_start_time_and_countdown(self):
        starts = int(time.time() * 1000) + 90_000
        self.state = _state(state="starting", phase="starting",
                            title="2026 年度启动会", instance_id="meet_a3b_0001",
                            starts_at=starts)
        await self.open()
        await self._wait_overlay(True)
        await expect(self.page.locator("#meetingPhaseKicker")).to_have_text("会议即将开始")
        await expect(self.page.locator("#meetingPhaseTitle")).to_have_text("2026 年度启动会")
        expected = await self.page.evaluate(
            """(ms) => { const d = new Date(ms);
                return '开始时间 ' + String(d.getHours()).padStart(2, '0')
                    + ':' + String(d.getMinutes()).padStart(2, '0'); }""", starts)
        await expect(self.page.locator("#meetingPhaseStarts")).to_have_text(expected)
        await expect(self.page.locator("#meetingPhaseCount")).to_contain_text("距开始")
        before = await self.page.locator("#meetingPhaseCount").text_content()
        await self.page.wait_for_timeout(1500)
        after = await self.page.locator("#meetingPhaseCount").text_content()
        self.assertNotEqual(before, after, "倒计时应每秒变化")
        await self.page.screenshot(path=str(SHOTS / "A3b-starting.png"))

        # starts_at 已过：开始时间行与倒计时都显示「即将开始」。
        self.state = _state(state="starting", phase="starting", title="已到点会议",
                            instance_id="meet_a3b_0002",
                            starts_at=int(time.time() * 1000) - 5000)
        await expect(self.page.locator("#meetingPhaseStarts")).to_have_text("即将开始")
        await expect(self.page.locator("#meetingPhaseCount")).to_have_text("即将开始")

        # 无 starts_at：开始时间行显示「即将开始」，不显示空倒计时。
        self.state = _state(state="starting", phase="starting", title="待排期会议",
                            instance_id="meet_a3b_0003", starts_at=None)
        await expect(self.page.locator("#meetingPhaseStarts")).to_have_text("即将开始")
        await expect(self.page.locator("#meetingPhaseCount")).to_be_hidden()
        self.assertEqual(self.errors, [])

    async def test_bgm_404_is_silent_and_countdown_still_runs(self):
        self.bgm_available = False
        starts = int(time.time() * 1000) + 60_000
        self.state = _state(state="starting", phase="starting", title="无 BGM 场",
                            instance_id="meet_a3b_0010", starts_at=starts)
        await self.open()
        await self._wait_overlay(True)
        # 给 404 错误事件留出触发时间：不显示“点击开启声音”，也不影响倒计时。
        await self.page.wait_for_timeout(1000)
        await expect(self.page.locator("#meetingPhaseBgm")).to_be_hidden()
        await expect(self.page.locator("#meetingPhaseBgmPlay")).to_be_hidden()
        await expect(self.page.locator("#meetingPhaseCount")).to_contain_text("距开始")
        bgm = await self.page.evaluate("""() => {
            const a = document.getElementById('meetingPhaseBgmAudio');
            return {paused: a.paused, error: a.error ? a.error.code : 0,
                    hasSrc: !!a.getAttribute('src')};
        }""")
        self.assertTrue(bgm["paused"], bgm)
        self.assertEqual(self.errors, [])

    async def test_autoplay_rejection_prompts_then_gesture_plays(self):
        await self.context.add_init_script("""
            (() => {
                const native = HTMLMediaElement.prototype.play;
                window.__a3bPlayCalls = 0;
                window.__a3bAllowPlay = false;
                HTMLMediaElement.prototype.play = function () {
                    if (this && this.id === 'meetingPhaseBgmAudio') {
                        window.__a3bPlayCalls += 1;
                        if (!window.__a3bAllowPlay) {
                            return Promise.reject(new DOMException('blocked', 'NotAllowedError'));
                        }
                        return Promise.resolve();
                    }
                    return native.apply(this, arguments);
                };
            })();
        """)
        self.bgm_available = True
        self.state = _state(state="starting", phase="starting", title="带 BGM 场",
                            instance_id="meet_a3b_0020",
                            starts_at=int(time.time() * 1000) + 60_000)
        await self.open()
        await self._wait_overlay(True)
        await expect(self.page.locator("#meetingPhaseBgmPlay")).to_be_visible()
        await expect(self.page.locator("#meetingPhaseBgmNote")).to_be_hidden()
        calls = await self.page.evaluate("window.__a3bPlayCalls")
        self.assertGreaterEqual(calls, 1, "被拒后应只尝试一次，不随轮询刷 play")
        await self.page.screenshot(path=str(SHOTS / "A3b-bgm-prompt.png"))

        # 用户手势：按钮点击 -> 再次 play，成功后按钮消失、显示替换说明。
        await self.page.evaluate("window.__a3bAllowPlay = true")
        await self.page.locator("#meetingPhaseBgmPlay").click()
        await expect(self.page.locator("#meetingPhaseBgmPlay")).to_be_hidden()
        await expect(self.page.locator("#meetingPhaseBgmNote")).to_be_visible()
        await expect(self.page.locator("#meetingPhaseBgmNote")).to_have_text("背景音乐 · 可由管理员替换")
        calls_after = await self.page.evaluate("window.__a3bPlayCalls")
        self.assertGreater(calls_after, calls)
        audio = await self.page.evaluate("""() => {
            const a = document.getElementById('meetingPhaseBgmAudio');
            return {muted: a.muted, volume: a.volume, src: a.getAttribute('src')};
        }""")
        self.assertFalse(audio["muted"], audio)
        self.assertAlmostEqual(audio["volume"], 0.36, places=2)
        self.assertTrue(audio["src"].endswith("/api/public/bgm"), audio)
        self.assertEqual(self.errors, [])

    async def test_live_stops_bgm_and_hides_overlay(self):
        await self.context.add_init_script("""
            (() => {
                const nativePlay = HTMLMediaElement.prototype.play;
                const nativePause = HTMLMediaElement.prototype.pause;
                window.__a3bPlayCalls = 0;
                window.__a3bPauseCalls = 0;
                HTMLMediaElement.prototype.play = function () {
                    if (this && this.id === 'meetingPhaseBgmAudio') {
                        window.__a3bPlayCalls += 1;
                        return Promise.resolve();
                    }
                    return nativePlay.apply(this, arguments);
                };
                HTMLMediaElement.prototype.pause = function () {
                    if (this && this.id === 'meetingPhaseBgmAudio') window.__a3bPauseCalls += 1;
                    return nativePause.apply(this, arguments);
                };
            })();
        """)
        self.bgm_available = True
        now = int(time.time() * 1000)
        self.state = _state(state="starting", phase="starting", title="准时开会",
                            instance_id="meet_a3b_0030", starts_at=now + 30_000)
        await self.open()
        await self._wait_overlay(True)
        await expect(self.page.locator("#meetingPhaseBgmNote")).to_be_visible()

        self.state = _state(state="discussing", running=True, phase=None,
                            title="准时开会", instance_id="meet_a3b_0030",
                            started_at=now)
        await self._wait_overlay(False)
        await self.page.wait_for_timeout(300)
        self.assertGreaterEqual(await self.page.evaluate("window.__a3bPauseCalls"), 1)
        bgm = await self.page.evaluate("""() => {
            const a = document.getElementById('meetingPhaseBgmAudio');
            return {paused: a.paused, currentTime: a.currentTime};
        }""")
        self.assertTrue(bgm["paused"], bgm)
        self.assertEqual(bgm["currentTime"], 0)
        self.assertEqual(self.errors, [])

    async def test_closed_shows_title_link_and_stops_bgm(self):
        now = int(time.time() * 1000)
        share = "https://meeting.example/after-meeting.html?t=v1.demo.token"
        self.bgm_available = False
        self.state = _state(state="closed", phase=None, title="2026 年度启动会",
                            instance_id="meet_a3b_0040", started_at=now - 3_600_000,
                            ended_at=now, share_url=share)
        await self.open()
        await self._wait_overlay(True)
        await expect(self.page.locator("#meetingPhaseKicker")).to_have_text("会议已结束")
        await expect(self.page.locator("#meetingPhaseTitle")).to_have_text("2026 年度启动会")
        await expect(self.page.locator("#meetingPhaseShare")).to_be_visible()
        await expect(self.page.locator("#meetingPhaseLink")).to_have_attribute("href", share)
        await expect(self.page.locator("#meetingPhaseBgm")).to_be_hidden()
        await self.page.screenshot(path=str(SHOTS / "A3b-closed.png"))
        self.assertEqual(self.errors, [])

    async def test_safety_scene_wins_and_bgm_never_starts(self):
        await self.context.add_init_script("""
            (() => {
                const native = HTMLMediaElement.prototype.play;
                window.__a3bPlayCalls = 0;
                HTMLMediaElement.prototype.play = function () {
                    if (this && this.id === 'meetingPhaseBgmAudio') {
                        window.__a3bPlayCalls += 1;
                        return Promise.resolve();
                    }
                    return native.apply(this, arguments);
                };
            })();
        """)
        self.bgm_available = True
        self.state = _state(state="starting", phase="starting", title="安全优先",
                            instance_id="meet_a3b_0050",
                            starts_at=int(time.time() * 1000) + 60_000)
        self.state["program"] = {"scene": "holding", "data": {}, "since": 1, "prev": []}
        await self.open()
        await self._wait_overlay(False)
        await self.page.wait_for_timeout(800)
        self.assertEqual(await self.page.evaluate("window.__a3bPlayCalls"), 0,
                         "安全画面优先时不应尝试播放 BGM")
        # 解除安全画面后开始层恢复（轮询重新应用）。
        self.state["program"] = {"scene": "avatar_live", "data": {}, "since": 2, "prev": []}
        await self._wait_overlay(True)
        await expect(self.page.locator("#meetingPhaseTitle")).to_have_text("安全优先")
        self.assertEqual(self.errors, [])

    async def test_next_instance_clears_error_and_retries_bgm(self):
        self.bgm_available = False
        self.state = _state(state="starting", phase="starting", title="第一场",
                            instance_id="meet_a3b_0060", starts_at=None)
        await self.open()
        await self._wait_overlay(True)
        await self.page.wait_for_timeout(1000)
        await expect(self.page.locator("#meetingPhaseBgm")).to_be_hidden()

        # 下一场：新实例 + BGM 可用；页面应在无手势时重新尝试（不沿用上一场 404 状态）。
        self.bgm_available = True
        await self.page.evaluate("""
            (() => {
                const native = HTMLMediaElement.prototype.play;
                window.__a3bPlayCalls = 0;
                HTMLMediaElement.prototype.play = function () {
                    if (this && this.id === 'meetingPhaseBgmAudio') {
                        window.__a3bPlayCalls += 1;
                        return Promise.resolve();
                    }
                    return native.apply(this, arguments);
                };
            })();
        """)
        self.state = _state(state="starting", phase="starting", title="第二场",
                            instance_id="meet_a3b_0061", starts_at=None)
        await expect(self.page.locator("#meetingPhaseTitle")).to_have_text("第二场")
        await self.page.wait_for_timeout(1600)
        self.assertGreaterEqual(await self.page.evaluate("window.__a3bPlayCalls"), 1)
        await expect(self.page.locator("#meetingPhaseBgmNote")).to_be_visible()
        audio = await self.page.evaluate("""() => {
            const a = document.getElementById('meetingPhaseBgmAudio');
            return {error: a.error ? a.error.code : 0, src: a.getAttribute('src')};
        }""")
        self.assertEqual(audio["error"], 0, audio)
        self.assertTrue(audio["src"].endswith("/api/public/bgm"), audio)
        self.assertEqual(self.errors, [])


    async def test_bgm_never_plays_on_display_or_projection_pages(self):
        """#901：display/观众/投放页不得播放会前 BGM，即使状态为 starting。"""
        await self.context.add_init_script("""
            (() => {
                const native = HTMLMediaElement.prototype.play;
                window.__issue901PlayCalls = 0;
                HTMLMediaElement.prototype.play = function () {
                    if (this && this.id === 'meetingPhaseBgmAudio') {
                        window.__issue901PlayCalls += 1;
                        return Promise.resolve();
                    }
                    return native.apply(this, arguments);
                };
            })();
        """)
        self.bgm_available = True
        self.state = _state(state="starting", phase="starting", title="静音安全",
                            instance_id="meet_901_display",
                            starts_at=int(time.time() * 1000) + 60_000)
        for query in ("?role=display&show_control=0", "?program_output=1&show_control=0"):
            with self.subTest(query=query):
                await self.page.goto(self.base + "/index.html" + query)
                await self.page.wait_for_load_state("domcontentloaded")
                await self.page.wait_for_timeout(1900)
                self.assertEqual(await self.page.evaluate("window.__issue901PlayCalls"), 0,
                                 "display/投放页不应尝试播放会前 BGM")
                bgm = await self.page.evaluate("""() => {
                    const a = document.getElementById('meetingPhaseBgmAudio');
                    return {paused: a.paused, muted: a.muted};
                }""")
                self.assertTrue(bgm["paused"], bgm)

    async def test_bgm_stops_on_program_mute_or_owner_loss_and_resumes_when_clear(self):
        """#901：节目静音/非音频归属页必须立即停 BGM；恢复后允许重新播放。"""
        await self.context.add_init_script("""
            (() => {
                const native = HTMLMediaElement.prototype.play;
                window.__a3bPlayCalls = 0;
                HTMLMediaElement.prototype.play = function () {
                    if (this && this.id === 'meetingPhaseBgmAudio') {
                        window.__a3bPlayCalls += 1;
                        return Promise.resolve();
                    }
                    return native.apply(this, arguments);
                };
            })();
        """)
        self.bgm_available = True
        self.state = _state(state="starting", phase="starting", title="BGM 安全",
                            instance_id="meet_901_bgm",
                            starts_at=int(time.time() * 1000) + 60_000)
        await self.open()
        await self._wait_overlay(True)
        await expect(self.page.locator("#meetingPhaseBgmNote")).to_be_visible()
        # 受控/观众舞台由 ShowAgent 作为静音事实源；用可变 server_muted 驱动节目静音。
        await self.page.wait_for_function(
            "window.ShowAgent && typeof ShowAgent.status === 'function'")
        await self.page.evaluate(
            """() => {
                const original = window.ShowAgent.status.bind(window.ShowAgent);
                window.__testServerMuted = false;
                window.ShowAgent.status = () => Object.assign(
                    {}, original(), {server_muted: window.__testServerMuted});
            }"""
        )
        initial_play = await self.page.evaluate("window.__a3bPlayCalls")

        await self.page.evaluate(
            "window.__testServerMuted = true; applyViewerAudio(true)")
        await expect(self.page.locator("#meetingPhaseBgm")).to_be_hidden()
        bgm = await self.page.evaluate("""() => {
            const a = document.getElementById('meetingPhaseBgmAudio');
            return {paused: a.paused, muted: a.muted};
        }""")
        self.assertTrue(bgm["paused"], bgm)
        self.assertTrue(bgm["muted"], bgm)
        await self.page.wait_for_timeout(1800)
        self.assertEqual(await self.page.evaluate("window.__a3bPlayCalls"), initial_play,
                         "节目静音期间轮询不能重新播放 BGM")

        await self.page.evaluate(
            "window.__testServerMuted = false; applyViewerAudio(false)")
        await expect(self.page.locator("#meetingPhaseBgmNote")).to_be_visible(timeout=4000)

        await self.page.evaluate("applyViewerState({audio_owner: false})")
        await expect(self.page.locator("#meetingPhaseBgm")).to_be_hidden()
        bgm = await self.page.evaluate("""() => {
            const a = document.getElementById('meetingPhaseBgmAudio');
            return {paused: a.paused, muted: a.muted};
        }""")
        self.assertTrue(bgm["paused"], bgm)
        self.assertTrue(bgm["muted"], bgm)

        # 用户明确本页静音：同样停止 BGM，并由本地输出事件同步。
        await self.page.evaluate("applyViewerState({audio_owner: true})")
        await expect(self.page.locator("#meetingPhaseBgmNote")).to_be_visible(timeout=4000)
        await self.page.evaluate("pageAudioMuted = true; applyViewerAudio()")
        await expect(self.page.locator("#meetingPhaseBgm")).to_be_hidden()
        bgm = await self.page.evaluate("""() => {
            const a = document.getElementById('meetingPhaseBgmAudio');
            return {paused: a.paused, muted: a.muted};
        }""")
        self.assertTrue(bgm["paused"], bgm)
        self.assertTrue(bgm["muted"], bgm)
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
