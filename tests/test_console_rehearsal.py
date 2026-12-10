"""新版编导页的隔离彩排：真实 Show Control 协议 + 浏览器，无外网、无真机。

覆盖三条链路：编辑/应用不动播出；上屏与安全静音在服务端与舞台端生效；
刷新后页面与服务器重新对齐。舞台用 WS 模拟器代替 index.html（只验证协议
下发与 ack，不验证观众端渲染，见 test_console_rehearsal_static_contract）。
"""
import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestServer

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server import deck_routes  # noqa: E402
from server.show_routes import setup_show_routes  # noqa: E402

TINY_JPEG = bytes.fromhex(
    "ffd8ffe000104a46494600010100000100010000ffdb0043000302020302020303030304030304050805050404050a070706080c0a0c0c0b0a0b0b0d0e12100d0e110e0b0b1016101113141515150c0f171816141812141514ffc0000b080001000101011100ffc4001f0000010501010101010100000000000000000102030405060708090a0bffc400b5100002010303020403050504040000017d01020300041105122131410613516107227114328191a1082342b1c11552d1f02433627282090a161718191a25262728292a3435363738393a434445464748494a535455565758595a636465666768696a737475767778797a838485868788898a92939495969798999aa2a3a4a5a6a7a8a9aab2b3b4b5b6b7b8b9bac2c3c4c5c6c7c8c9cad2d3d4d5d6d7d8d9dae1e2e3e4e5e6e7e8e9eaf1f2f3f4f5f6f7f8f9faffda0008010100003f00fbfeffd9"
)


class FakeAvatar:
    """只满足 say/interrupt/audio 三件事，不出画面。"""

    def __init__(self):
        self.spoken = []
        self.flushed = 0
        self.audio = []

    def put_msg_txt(self, text, datainfo=None):
        self.spoken.append(text)

    def flush_talk(self):
        self.flushed += 1

    def is_speaking(self):
        return False

    def put_audio_file(self, raw, datainfo=None):
        self.audio.append(raw)

    def capture_audio_context(self):
        return {"kind": "manual"}

try:
    from playwright.async_api import async_playwright
except ImportError:  # pragma: no cover
    async_playwright = None

WEB = REPO_ROOT / "web"


class StaticContract(unittest.TestCase):
    """不启动浏览器也能守住的边界：默认仍是演示，只有彩排参数接真实协议。"""

    def test_demo_page_loads_control_client_but_stays_local_by_default(self):
        html = (WEB / "console-next.html").read_text(encoding="utf-8")
        self.assertIn('/assets/js/console-rehearsal.js', html)
        client = (WEB / "assets/js/console-rehearsal.js").read_text(encoding="utf-8")
        self.assertIn("query.get('rehearsal') === '1'", client)
        # 非本机实例必须显式 remote=1，防止在正式域名上误开真实写入。
        self.assertIn("query.get('remote') === '1'", client)
        self.assertIn("if(REHEARSAL)mountRehearsal();", html)
        # 页面主体脚本先于末尾的彩排脚本执行，只能用函数读取开关，不能直接引用常量。
        self.assertIn("rehearsalOn=()=>!!(window.KunyuRehearsal", html)
        self.assertIn("if(rehearsalOn())return rehearsalPreview(next);", html)
        # 没有彩排参数时仍走本地演示的模拟上屏。
        self.assertIn("if(rehearsalOn())rehearsalPreview(draft);else stageSource(draft)", html)

    def test_avatar_tile_follows_active_avatar_not_fixed_cover(self):
        html = (WEB / "console-next.html").read_text(encoding="utf-8")
        # 「数字人画面」小窗必须跟随节目实际启用的形象；固定成某张宣传图会让人误判上屏错了人。
        self.assertNotIn("t16-stage-cover.webp", html)
        self.assertIn("o.avatar||activeAvatar", html)
        self.assertIn("avatar.stage?", html)
        self.assertIn("loadActiveAvatar();", html)
        self.assertIn("choices.find(a=>a.inUse)", html)
        # 形象与音色先进入本地预览，只在明确 TAKE 时一起应用。
        self.assertIn("['preview',avatarDraft||pv]", html)
        self.assertIn("takeAvatarProfile(avatarDraft)", html)
        # 简化面板不能提供强制切换绕过会议保护。
        self.assertNotIn("强制切换（会中断画面）", html)
        self.assertIn("avatar_id:target.id,force:false", html)

    def test_speak_fallback_requires_live_meeting_not_asr_running(self):
        html = (WEB / "console-next.html").read_text(encoding="utf-8")
        # 舞台页没声明会话时不能无条件退回 /api/host/speak：会议没开时
        # 只有英文 "host is not running"，操作员不知道要先做什么。
        self.assertIn("function meetingIsLive(data)", html)
        self.assertIn("['discussing','closing'].includes(brain.state)", html)
        self.assertIn("if(meetingIsLive(await meetingStatus()))return sayFallback(text);", html)
        self.assertIn("舞台页未连接，会议也未开始", html)
        self.assertIn("会议未开始或已结束：请先在 host.html 开始会议", html)
        # 会议状态卡和“会议中不能切形象”也按 brain.state 判断，不用 ASR 在听的 running。
        self.assertIn("const live=meetingIsLive(data);", html)
        self.assertIn("if(st&&st.data&&meetingIsLive(st.data))", html)
        self.assertNotIn("st.data.running", html)
        self.assertNotIn("data.running?", html)

    def test_entry_checks_avatar_after_takeover(self):
        html = (WEB / "console-next.html").read_text(encoding="utf-8")
        # 接管后第二步：数字人没连上要问；舞台页在线直接连，离线则打开舞台页。
        self.assertIn('id="avatarPrompt"', html)
        self.assertIn("maybeAskAvatar(KunyuRehearsal.status());", html)
        self.assertIn("showAvatarPrompt();", html)
        self.assertIn("requestAvatarConnect();", html)
        self.assertIn("openStageWindow();", html)
        self.assertIn("kunyu-flow-stage", html)
        # 舞台页上线后自动补 avatar_start，不能要求人再点一次。
        self.assertIn("maybeFinishPendingAvatar();", html)
        self.assertIn("pendingAvatarConnect", html)
        # 面板状态按真实链路刷新，不能再只看 desired。
        self.assertIn("try{paintAvatarLink?.()}catch(_){}", html)
        self.assertIn("!s.stage?.online?'舞台页未连接'", html)
        self.assertIn("conn==='connected'&&s.avatar?.video?.presented===true", html)
        self.assertIn("status.textContent=ready?'画面已连接'", html)

    def test_formal_entry_points_at_new_console_with_legacy_rollback(self):
        entry = (WEB / "console.html").read_text(encoding="utf-8")
        # 正式入口改成跳转：默认进入真实播控，不再落到旧界面。
        self.assertIn("location.replace('/console-next.html'", entry)
        self.assertIn("params.set('rehearsal','1')", entry)
        self.assertIn("console-legacy.html", entry)
        legacy = (WEB / "console-legacy.html").read_text(encoding="utf-8")
        self.assertIn("/assets/console.js", legacy)
        self.assertNotIn("console-rehearsal.js", legacy)


@unittest.skipIf(async_playwright is None, "Playwright is required for rehearsal checks")
class RehearsalAgainstRealState(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        from server import deck_routes as _decks
        self._deck_root = root / "presentations"
        original = _decks.ROOT
        _decks.ROOT = self._deck_root
        self.addCleanup(setattr, _decks, "ROOT", original)
        # 本类没有 host 会议：会议结束清理器会在 2s 后撤下独立推屏的名牌/资料，
        # 和用例里的 take/panic 断言抢 revision。控制台协议测试期间停用它。
        from server import show_routes as _show
        self._watch_sec = _show.MEETING_WATCH_SEC
        _show.MEETING_WATCH_SEC = 3600
        self.addCleanup(setattr, _show, "MEETING_WATCH_SEC", self._watch_sec)
        self.deck_id = "a" * 32
        deck = self._deck_root / self.deck_id
        deck.mkdir(parents=True)
        (deck / "meta.json").write_text(json.dumps({"pages": 2}))
        for page in (1, 2):
            (deck / ("%d.jpg" % page)).write_bytes(TINY_JPEG)
        app = web.Application()
        setup_show_routes(app, state_path=str(root / "state.json"),
                          audit_path=str(root / "audit.jsonl"))
        app.router.add_static("/", path=str(WEB))
        self.server = TestServer(app)
        await self.server.start_server()
        self.addAsyncCleanup(self.server.close)
        self.base = str(self.server.make_url("")).rstrip("/")
        self.lease = ""
        self.pushes = []
        self.commands = []
        self.stage_task = None

        pw = await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        options = {}
        if os.getenv("KUNYU_TEST_CHROMIUM"):
            options["executable_path"] = os.environ["KUNYU_TEST_CHROMIUM"]
        self.browser = await pw.chromium.launch(headless=True, **options)
        self.addAsyncCleanup(self.browser.close)
        self.context = await self.browser.new_context(viewport={"width": 1600, "height": 1000})
        self.addAsyncCleanup(self.context.close)
        self.page = await self.context.new_page()
        self.page.set_default_timeout(8000)
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))

    async def start_stage(self, sessionid="sid-rehearsal", conn="connected"):
        from server.session_manager import session_manager
        self.avatar = FakeAvatar()
        session_manager.add_session(sessionid, self.avatar)
        self.addCleanup(session_manager.remove_session, sessionid)
        from aiohttp import ClientSession
        self.http = ClientSession()
        self.addAsyncCleanup(self.http.close)
        self.stage_ws = await self.http.ws_connect(self.base + "/api/show/ws?role=stage&page=index")
        hello = await self.stage_ws.receive_json(timeout=3)
        self.assertEqual(hello["type"], "hello")
        await self.stage_ws.send_json({"type": "hello", "data": {
            "page": "index.html", "sessionid": sessionid, "conn": conn}})

        async def pump():
            async for msg in self.stage_ws:
                if msg.type.name != "TEXT":
                    continue
                payload = json.loads(msg.data)
                if payload.get("type") == "command":
                    self.commands.append(payload)
                    await self.stage_ws.send_json({
                        "type": "ack", "id": payload["id"], "ok": True,
                        "result": {"applied": payload["action"]},
                    })
                elif payload.get("type") == "state":
                    self.pushes.append(payload["data"])

        self.stage_task = asyncio.create_task(pump())
        self.addAsyncCleanup(self._stop_stage)

    async def _stop_stage(self):
        if self.stage_task and not self.stage_task.done():
            self.stage_task.cancel()
            try:
                await self.stage_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

    async def wait_push(self, check, label, timeout=5.0):
        """take/panic 走 revision 状态推送（不是 command+ack），断言前先等舞台收到。"""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while not any(check(p) for p in self.pushes):
            if loop.time() > deadline:
                self.fail("舞台端未收到 %s 状态推送" % label)
            await asyncio.sleep(0.05)

    async def state(self):
        resp = await self.http.get(self.base + "/api/show/state")
        return (await resp.json())["data"]

    async def wait_text(self, selector, needle, timeout=8.0):
        """CSP 禁止字符串 eval，wait_for_function 不可用；这里轮询可见文本。"""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            try:
                text = await self.page.locator(selector).first.inner_text()
            except Exception:  # noqa: BLE001
                text = ""
            if needle in (text or ""):
                return text
            if loop.time() > deadline:
                self.fail("等待 %s 出现 %r 超时，当前为 %r" % (selector, needle, text))
            await asyncio.sleep(0.1)

    async def wait_state(self, check, label, timeout=8.0):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while not check(await self.state()):
            if loop.time() > deadline:
                self.fail("等待状态 %s 超时" % label)
            await asyncio.sleep(0.05)

    async def wait_client_value(self, expression, expected, label, timeout=8.0):
        """等页面自己的状态跟上（服务器状态先到、客户端 render 可能晚一帧）。"""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while await self.page.evaluate(expression) != expected:
            if loop.time() > deadline:
                self.fail("等待页面状态 %s 超时" % label)
            await asyncio.sleep(0.05)

    async def wait_attr(self, selector, name, value, timeout=8.0):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while await self.page.locator(selector).get_attribute(name) != value:
            if loop.time() > deadline:
                self.fail("%s 的 %s 没变成 %r" % (selector, name, value))
            await asyncio.sleep(0.05)

    async def wait_enabled(self, selector, timeout=8.0):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            if not await self.page.locator(selector).is_disabled():
                return
            if loop.time() > deadline:
                self.fail("%s 一直不可用" % selector)
            await asyncio.sleep(0.1)

    async def open_console(self):
        await self.page.goto(self.base + "/console-next.html?rehearsal=1")
        await self.wait_text("#rbLease", "未接管")
        # 进页时播控空闲会主动问一次「是否接管并占用」；这些用例走按钮接管，先选只读。
        await self.dismiss_takeover_prompt()

    async def dismiss_takeover_prompt(self):
        await self.page.locator("#takeoverPrompt").wait_for(state="visible")
        await self.page.locator("#takeoverCancel").click()

    async def take_lease(self):
        await self.page.locator("#rbAcquire").click()
        await self.wait_text("#rbLease", "已接管")

    async def test_free_console_asks_to_take_over_on_entry(self):
        await self.start_stage()
        await self.page.goto(self.base + "/console-next.html?rehearsal=1")
        prompt = self.page.locator("#takeoverPrompt")
        await prompt.wait_for(state="visible")
        self.assertIn("接管并占用播控", await prompt.inner_text())
        self.assertTrue(await self.page.locator("#take").is_disabled())
        await self.page.locator("#takeoverConfirm").click()
        await self.wait_text("#rbLease", "已接管")
        self.assertIsNotNone((await self.state())["lease"])
        self.assertTrue(await self.page.locator("#takeoverPrompt").is_hidden())
        self.assertEqual(self.errors, [])

    async def test_occupied_console_does_not_prompt_on_entry(self):
        await self.start_stage()
        resp = await self.http.post(self.base + "/api/show/command", json={
            "command_id": "other-lease", "actor": "someone-else",
            "action": "lease_acquire", "args": {"ttl_sec": 60},
        })
        self.assertEqual(resp.status, 200)
        await self.page.goto(self.base + "/console-next.html?rehearsal=1")
        await self.wait_text("#rbLease", "别人在控制")
        # 已被别人占用：不主动弹窗，只在条上给「交接控制」，由操作员自己决定。
        self.assertTrue(await self.page.locator("#takeoverPrompt").is_hidden())
        self.assertTrue(await self.page.locator("#take").is_disabled())
        self.assertEqual(await self.page.locator("#rbAcquire").inner_text(), "交接控制")
        self.assertEqual(self.errors, [])

    async def test_edit_does_not_change_program_and_take_delivers(self):
        await self.start_stage()
        await self.open_console()
        before = await self.state()
        # 1) 未接管时是只读：不能上屏。
        self.assertTrue(await self.page.locator("#take").is_disabled())
        await self.take_lease()
        await self.wait_enabled("#take")
        # 2) 编辑与「应用到待播」只改 preview，播出不动。
        await self.page.locator("#copy").fill("年度工作摘要")
        await self.page.locator("#copy").dispatch_event("input")
        await self.page.locator("#apply").click()
        await self.wait_text("#preview", "年度工作摘要")
        after_preview = await self.state()
        self.assertEqual(after_preview["program"], before["program"])
        self.assertEqual(after_preview["preview"]["scene"], "lower_third")
        self.assertEqual(after_preview["preview"]["data"]["name"], "年度工作摘要")

        # 3) 上屏：program 跟随 preview，舞台收到 take 并 ack。
        await self.page.locator("#take").click()
        await self.wait_text("#program", "年度工作摘要")
        taken = await self.state()
        self.assertEqual(taken["program"]["scene"], "lower_third")
        self.assertEqual(taken["program"]["data"]["name"], "年度工作摘要")
        await self.wait_push(lambda p: p["program"]["scene"] == "lower_third", "take")
        self.assertTrue(any(p["program"]["scene"] == "lower_third" for p in self.pushes))

        # 4) 安全静音：节目切 holding、音频静音，舞台收到推送且真实 mute。
        # 安全静音是长按 0.9s 才生效，单击不应改动节目。
        await self.page.locator("#panic").click()
        await asyncio.sleep(0.3)
        self.assertEqual((await self.state())["program"]["scene"], "lower_third")
        await self.page.locator("#panic").hover()
        await self.page.mouse.down()
        await asyncio.sleep(1.1)
        await self.page.mouse.up()
        await self.wait_text("#program", "直播暂停")
        safe = await self.state()
        self.assertEqual(safe["program"]["scene"], "holding")
        self.assertTrue(safe["audio"]["muted"])
        await self.wait_push(lambda p: p["program"]["scene"] == "holding" and p["audio"]["muted"],
                             "panic")

        # 5) 再点一次恢复直播，不留下本地假象。
        await self.page.locator("#panic").click()
        await self.wait_text("#program", "数字人主持")
        recovered = await self.state()
        self.assertEqual(recovered["program"]["scene"], "avatar_live")
        self.assertFalse(recovered["audio"]["muted"])
        self.assertEqual(self.errors, [])

    async def test_reload_resyncs_from_server_and_keeps_lease(self):
        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        await self.page.locator("#black").click()
        await self.wait_text("#program", "画面已关")
        self.assertEqual((await self.state())["program"]["scene"], "blackout")

        await self.page.reload()
        await self.wait_text("#rbLease", "已接管")
        await self.wait_text("#program", "画面已关")
        # 刷新不会把本地默认画面推回去。
        refreshed = await self.state()
        self.assertEqual(refreshed["program"]["scene"], "blackout")
        self.assertEqual(self.errors, [])

    async def test_released_lease_is_not_reclaimed_by_the_poll_loop(self):
        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        await self.page.locator("#rbRelease").click()
        await self.wait_text("#rbLease", "未接管")
        await self.wait_state(lambda s: s["lease"] is None, "lease released")
        # 刷新对账会补回「仍在控制」的租约，但不能把刚刚主动交还的控制权抢回来。
        await self.page.wait_for_timeout(3600)
        self.assertEqual((await self.page.locator("#rbLease").inner_text()).strip(), "未接管")
        self.assertIsNone((await self.state())["lease"])
        self.assertTrue(await self.page.locator("#rbAcquire").is_visible())
        self.assertEqual(self.errors, [])

    async def test_demo_without_param_never_writes_server(self):
        await self.start_stage()
        before = await self.state()
        await self.page.goto(self.base + "/console-next.html")
        self.assertEqual(await self.page.locator("#rbAcquire").count(), 0)
        await self.page.locator("#take").click()
        await self.wait_text("#program", "嘉宾对谈")
        after = await self.state()
        self.assertEqual(after["revision"], before["revision"])
        self.assertEqual(after["program"], before["program"])

    async def test_output_switches_write_real_state(self):
        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        audio = self.page.locator('[data-output="舞台声音"]')
        self.assertEqual(await audio.get_attribute("aria-pressed"), "true")
        await audio.click()
        await self.wait_state(lambda s: s["audio"]["muted"] is True, "audio muted")
        await self.wait_attr('[data-output="舞台声音"]', "aria-pressed", "false")

        captions = self.page.locator('[data-output="字幕"]')
        await captions.click()
        await self.wait_state(lambda s: s["captions"]["visible"] is False, "captions off")

        big = self.page.locator('[data-output="舞台大屏"]')
        await big.click()
        await self.wait_state(lambda s: s["display"]["bigscreen"] is True, "bigscreen")

        rec = self.page.locator('[data-output="录制"]')
        await rec.click()
        await self.wait_state(lambda s: s["avatar"]["recording"] is True, "recording")
        await self.wait_push(lambda p: p["avatar"]["recording"] is True, "record_start")
        self.assertEqual(self.errors, [])

    async def test_event_log_reads_real_audit(self):
        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        await self.page.locator("#black").click()
        await self.wait_text("#program", "画面已关")
        await self.page.locator('[data-open="check"]').click()
        await self.wait_text("#diagView", "切换节目")

    async def test_rail_still_switches_after_opening_diagnostics(self):
        """诊断页是覆盖层；切到别的工具时必须退出诊断页并恢复编导台骨架。"""
        await self.page.goto(self.base + "/console-next.html")
        await self.page.locator('[data-open="check"]').click()
        await self.page.locator("#diagView").wait_for(state="visible")
        await self.page.locator('[data-tab="sources"]').click()
        await self.page.locator("#diagView").wait_for(state="hidden")
        self.assertTrue(await self.page.locator("#studioLayout").is_visible())
        self.assertEqual(await self.page.locator("#list h2").inner_text(), "信号源")
        self.assertEqual(await self.page.locator('[data-tab="sources"]').get_attribute("aria-pressed"), "true")
        self.assertEqual(await self.page.locator('[data-open="check"]').get_attribute("aria-pressed"), "false")
        # 连续换页也要正常，不能只修好第一次。
        await self.page.locator('[data-tab="agenda"]').click()
        self.assertIn("会议议程", await self.page.locator("#list h2").inner_text())
        self.assertEqual(self.errors, [])

    async def test_avatar_connection_survives_console_lease_release(self):
        # conn=idle：舞台页在线但画面未连接，连接按钮才可用（conn=connected 时按真实链路应禁用）。
        await self.start_stage(conn="idle")
        await self.open_console()
        await self.take_lease()
        # 接管后进页第二步会问「数字人画面还没连接」；这条用例走面板按钮，先选稍后。
        await self.page.locator("#avatarLater").click()
        await self.page.locator('[data-tab="sources"]').click()
        await self.page.locator("#rbAcquire").wait_for(state="hidden")
        await self.page.locator(".avatar-link").wait_for()
        await self.page.locator(".avatar-link button", has_text="连接画面").click()
        await self.wait_state(lambda s: s["avatar"]["desired"] == "connected", "avatar connected")
        self.assertEqual(await self.page.get_by_role("button", name="断开画面", exact=True).count(), 0)
        await self.page.locator("#rbRelease").click()
        await self.wait_state(lambda s: s.get("lease") is None, "lease released")
        self.assertTrue(any(c["action"] == "avatar_start" for c in self.commands))
        self.assertFalse(any(c["action"] == "avatar_stop" for c in self.commands))
        self.assertEqual(self.errors, [])

    async def test_takeover_then_asks_to_connect_avatar(self):
        """接管后若舞台在线但数字人没连上，追问一次；确认即发 avatar_start 并跳到数字人面板。"""
        await self.start_stage(conn="idle")
        await self.page.goto(self.base + "/console-next.html?rehearsal=1")
        await self.page.locator("#takeoverPrompt").wait_for(state="visible")
        await self.page.locator("#takeoverConfirm").click()
        await self.wait_text("#rbLease", "已接管")
        prompt = self.page.locator("#avatarPrompt")
        await prompt.wait_for(state="visible")
        self.assertIn("数字人画面还没连接", await prompt.inner_text())
        self.assertTrue(await self.page.locator("#avatarConfirm").is_visible())
        self.assertFalse(await self.page.locator("#avatarOpenStage").is_visible())
        await self.page.locator("#avatarConfirm").click()
        await self.wait_state(lambda s: s["avatar"]["desired"] == "connected", "avatar start")
        self.assertTrue(any(c["action"] == "avatar_start" for c in self.commands))
        self.assertTrue(await prompt.is_hidden())
        # 确认后自动跳到「信号源 → 数字人主持」，右侧出现连接条。
        self.assertEqual(await self.page.locator("#list h2").inner_text(), "信号源")
        await self.page.locator(".avatar-link").wait_for()
        self.assertIn("正在连接画面", await self.page.locator(".avatar-link small").inner_text())
        self.assertEqual(self.errors, [])

    async def test_takeover_without_stage_offers_to_open_stage_page(self):
        """舞台页没开时控制台发不了 avatar_start：改问是否打开舞台页，舞台一上线再自动补连接。"""
        await self.page.goto(self.base + "/console-next.html?rehearsal=1")
        await self.page.locator("#takeoverPrompt").wait_for(state="visible")
        await self.page.evaluate(
            """() => {
                history.replaceState(null, '', '/kunyu/console-next.html?rehearsal=1');
                window.__opened = [];
                window.__reloadedStage = false;
                window.open = (url, name) => {
                    window.__opened.push([url || '', name || '']);
                    return {closed: false, focus(){}, location: {pathname: '/kunyu/index.html',
                        replace(){window.__reloadedStage = true;}}};
                };
            }"""
        )
        await self.page.locator("#takeoverConfirm").click()
        await self.wait_text("#rbLease", "已接管")
        prompt = self.page.locator("#avatarPrompt")
        await prompt.wait_for(state="visible")
        self.assertIn("舞台页还没打开", await prompt.inner_text())
        self.assertTrue(await self.page.locator("#avatarOpenStage").is_visible())
        self.assertFalse(await self.page.locator("#avatarConfirm").is_visible())
        await self.page.locator("#avatarOpenStage").click()
        opened = await self.page.evaluate("window.__opened")
        self.assertTrue(any(name == "kunyu-flow-stage" for url, name in opened))
        self.assertFalse(await self.page.evaluate("window.__reloadedStage"))
        self.assertFalse(any(c["action"] == "avatar_start" for c in self.commands))

        # 舞台页上线后，控制台自动补一条 avatar_start（不需要人再点一次）。
        await self.start_stage(conn="idle")
        await self.wait_state(lambda s: s["avatar"]["desired"] == "connected", "auto avatar start")
        self.assertTrue(any(c["action"] == "avatar_start" for c in self.commands))
        self.assertEqual(self.errors, [])

    async def test_material_text_preview_take_clear(self):
        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        await self.page.locator('[data-tab="materials"]').click()
        box = self.page.locator(".text-card").first
        await box.wait_for()
        await box.locator("textarea").fill("年度重点项目回顾")
        await box.locator("button", has_text="送入资料预览").click()
        await self.wait_state(lambda s: (s["graphic"].get("preview") or {}).get("text") == "年度重点项目回顾",
                              "graphic preview")
        await box.locator("button", has_text="资料上屏").click()
        await self.wait_state(lambda s: (s["graphic"].get("program") or {}).get("text") == "年度重点项目回顾",
                              "graphic program")
        await box.locator("button", has_text="撤下资料").click()
        await self.wait_state(lambda s: s["graphic"].get("program") is None, "graphic cleared")
        self.assertEqual(self.errors, [])

    async def test_main_take_also_takes_screen_material(self):
        """待播里的屏幕资料也算待播：主面板「确认上屏」必须把它一起上屏。

        回归：待播只有资料、场景仍是 avatar_live 时，旧的「确认上屏」只发
        take（节目场景换成同一个数字人画面），graphic.program 始终为空，
        大屏看起来就是“点了上屏但没上屏”。
        """
        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        await self.page.locator('[data-tab="materials"]').click()
        box = self.page.locator(".text-card").first
        await box.wait_for()
        await box.locator("textarea").fill("联调验收定在周三")
        await box.locator("button", has_text="送入资料预览").click()
        await self.wait_state(
            lambda s: (s["graphic"].get("preview") or {}).get("text") == "联调验收定在周三",
            "graphic preview")
        # 只点主面板的「确认上屏」，不用资料卡里的「资料上屏」。
        await self.page.locator("#take").click()
        await self.wait_state(
            lambda s: (s["graphic"].get("program") or {}).get("text") == "联调验收定在周三",
            "graphic program via main take")
        await self.wait_push(
            lambda p: (p["graphic"].get("program") or {}).get("text") == "联调验收定在周三",
            "graphic take")
        self.assertEqual(self.errors, [])

    async def test_say_interrupt_and_audio_upload(self):
        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        await self.page.locator('[data-editor="voice"]').click()
        await self.page.locator("#speech").fill("联调验收定在周三。")
        await self.page.locator("#say").click()
        while not self.avatar.spoken:
            await asyncio.sleep(0.05)
        self.assertEqual(self.avatar.spoken[-1], "联调验收定在周三。")

        await self.page.locator("#standby").click()
        while not self.avatar.flushed:
            await asyncio.sleep(0.05)

        await self.page.locator('input[type="file"]').last.set_input_files({
            "name": "line.wav", "mimeType": "audio/wav",
            "buffer": b"RIFF0000WAVEfmt " + b"\x00" * 64,
        })
        while not self.avatar.audio:
            await asyncio.sleep(0.05)
        self.assertEqual(self.errors, [])

    async def test_say_without_stage_or_meeting_explains_how_to_start(self):
        # 不接舞台、也没开会：发送播报不能把英文 "host is not running" 丢给操作员，
        # 要直接说清先打开舞台页/开始会议。
        await self.open_console()
        await self.take_lease()
        # 没有舞台页时接管后会先问是否打开舞台页；这条用例只验证播报提示，先跳过。
        await self.page.locator("#avatarLater").click()
        await self.page.locator('[data-editor="voice"]').click()
        await self.page.locator("#speech").fill("联调验收定在周三。")
        await self.page.locator("#say").click()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 5
        toast = ""
        while loop.time() < deadline:
            toast = await self.page.locator("#message").inner_text()
            if "舞台页未连接" in toast:
                break
            await asyncio.sleep(0.05)
        self.assertIn("舞台页未连接", toast)
        self.assertNotIn("host is not running", toast)
        self.assertEqual(self.errors, [])

    async def test_deck_preview_take_page_back_off(self):
        await self.start_stage()
        deck = {"id": self.deck_id, "title": "季度汇报", "pages": 2,
                "cueId": "demo-1", "cueTitle": "嘉宾对谈", "speaker": "张三"}
        # iframe 是 sandbox 无源，init 脚本在子帧里读 sessionStorage 会抛错。
        await self.context.add_init_script(
            "try{sessionStorage.setItem('kunyu.presentation-library.v1', %s)}catch(e){}"
            % json.dumps(json.dumps([deck])))
        await self.open_console()
        await self.take_lease()
        await self.page.locator('[data-tab="materials"]').click()
        await self.page.locator(".deck-file").first.click()
        await self.wait_enabled("#apply")
        await self.page.locator("#apply").click()
        await self.wait_state(lambda s: (s["graphic"].get("preview") or {}).get("kind") == "deck",
                              "deck preview")
        await self.page.locator(".deck-card button", has_text="文稿上屏").click()
        await self.wait_state(lambda s: (s["graphic"].get("program") or {}).get("kind") == "deck",
                              "deck program")
        await self.page.locator(".deck-card button", has_text="下一页").click()
        await self.wait_state(lambda s: (s["graphic"].get("program") or {}).get("page") == 2,
                              "deck page 2")
        await self.page.locator(".deck-card button", has_text="回切上份").click()
        await self.page.locator(".deck-card button", has_text="撤下文稿").click()
        await self.wait_state(lambda s: s["graphic"].get("program") is None, "deck cleared")
        self.assertEqual(self.errors, [])

    async def test_screen_type_deck_takes_air_and_pages_from_console(self):
        """画面类型选「演示文稿」：按环节选页 → 待播 → 确认上屏 → 播出条翻页。"""
        await self.start_stage()
        deck = {"id": self.deck_id, "title": "年度战略发布", "pages": 2,
                "cueId": "demo-1", "cueTitle": "嘉宾对谈", "speaker": "张三"}
        await self.context.add_init_script(
            "try{sessionStorage.setItem('kunyu.presentation-library.v1', %s)}catch(e){}"
            % json.dumps(json.dumps([deck])))
        await self.open_console()
        await self.take_lease()
        # 当前编辑的就是「嘉宾对谈」(demo-1)，直接在画面类型里选 PPT。
        await self.page.locator("#kind").select_option("deck")
        await self.page.locator(".deck-card .deck-file").first.click()
        await self.wait_enabled("#apply")
        await self.page.locator("#apply").click()
        await self.wait_state(lambda s: (s["graphic"].get("preview") or {}).get("kind") == "deck",
                              "deck preview")
        # 确认上屏：待播是 PPT 时走 graphic_take，大屏按 graphic.program 显示同一页。
        await self.page.locator("#take").click()
        await self.wait_state(lambda s: (s["graphic"].get("program") or {}).get("kind") == "deck",
                              "deck program")
        # 确认上屏走 graphic_take：节目场景仍是数字人直播，PPT 只叠在图形层。
        self.assertEqual((await self.state())["program"]["scene"], "avatar_live")
        await self.page.locator("#pgPages").wait_for(state="visible")
        await self.wait_text("#pgNum", "1 / 2")
        # 后台翻页：播出条按钮直接改 program page，观众大屏跟随。
        await self.page.locator("#pgNext").click()
        await self.wait_state(lambda s: (s["graphic"].get("program") or {}).get("page") == 2,
                              "deck page 2")
        await self.wait_text("#pgNum", "2 / 2")
        await self.page.locator("#pgPrev").click()
        await self.wait_state(lambda s: (s["graphic"].get("program") or {}).get("page") == 1,
                              "deck page 1")
        await self.wait_text("#pgNum", "1 / 2")
        self.assertEqual(self.errors, [])

    async def test_preflight_and_meeting_cards_on_tools_page(self):
        await self.start_stage()
        await self.open_console()
        await self.page.locator('[data-open="check"]').click()
        await self.wait_text("#diagView", "上线预检")
        await self.wait_text("#diagView", "舞台页在线")
        await self.wait_text("#diagView", "打开会议主持")
        await self.wait_text("#diagView", "会议纪要")
        await self.wait_text("#diagView", "操作速查")
        await self.wait_text("#diagView", "呈现基线")
        self.assertEqual(self.errors, [])

    async def test_kickoff_agenda_is_imported(self):
        await self.start_stage()
        await self.open_console()
        plan = await self.page.evaluate("KunyuKickoffCore.exportPlan(cues)")
        await self.page.evaluate("v => sessionStorage.setItem('kunyu.console.agenda', v)", plan)
        await self.page.evaluate("sessionStorage.removeItem('kunyu.demo.workspace')")
        await self.page.reload()
        await self.wait_text("#list", "主持人开场")
        self.assertEqual(self.errors, [])

    async def test_alt_shortcuts_take_and_back(self):
        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        await self.page.locator('[data-tab="sources"]').click()
        await self.page.locator('[data-source="guest"]').click()
        await self.page.locator('.guest-form input').first.fill('快捷键嘉宾')
        await self.page.wait_for_timeout(300)
        await self.page.locator('#apply').click()
        await self.wait_state(lambda s: s["preview"]["data"].get("name") == "快捷键嘉宾", "preview")
        await self.wait_client_value("KunyuRehearsal.state?.preview?.data?.name", "快捷键嘉宾",
                                     "client preview")
        await self.wait_enabled("#take")
        await self.page.keyboard.press("Alt+t")
        await self.wait_state(lambda s: s["program"]["data"].get("name") == "快捷键嘉宾", "take shortcut")
        await self.page.keyboard.press("Alt+b")
        await self.wait_state(lambda s: s["program"]["data"].get("name") != "快捷键嘉宾", "back shortcut")
        self.assertEqual(self.errors, [])

    async def test_actor_name_setting_is_used(self):
        await self.start_stage()
        await self.open_console()
        await self.page.locator('[data-open="check"]').click()
        await self.page.wait_for_timeout(2000)
        await self.page.get_by_label("编导名称").fill("验收编导甲")
        await self.page.locator("#diagView button", has_text="保存并重载").click()
        await self.page.wait_for_timeout(2500)
        await self.dismiss_takeover_prompt()
        await self.page.locator('#rbAcquire').click()
        await self.wait_text("#rbLease", "已接管")
        audit = (await (await self.page.request.get(self.base + "/api/show/audit?limit=3")).json())["data"]["items"]
        self.assertEqual(audit[0]["actor"], "验收编导甲")

    async def test_materials_search_card(self):
        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        await self.page.locator('[data-tab="materials"]').click()
        search = self.page.locator(".kb-search").first
        await search.wait_for()
        await search.locator("input").fill("联调验收定在什么时候")
        await search.locator("button", has_text="检索").click()
        await self.page.wait_for_timeout(1500)
        self.assertNotEqual("", (await search.locator("small").inner_text()).strip())
        self.assertEqual(self.errors, [])

    async def test_caption_scope_select_writes_mode(self):
        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        await self.page.locator('[data-open="check"]').click()
        await self.page.wait_for_timeout(2000)
        select = self.page.get_by_label("字幕范围")
        await select.select_option("host_only")
        await self.wait_state(lambda s: s["captions"]["mode"] == "host_only", "caption mode")
        self.assertEqual(self.errors, [])

    async def test_lease_held_by_other_actor_keeps_console_read_only(self):
        await self.start_stage()
        await self.open_console()
        resp = await self.http.post(self.base + "/api/show/command", json={
            "command_id": "other-lease", "actor": "someone-else",
            "action": "lease_acquire", "args": {"ttl_sec": 60},
        })
        self.assertEqual(resp.status, 200)
        await self.page.locator("#rbAcquire").click()
        await self.wait_text("#rbLease", "别人在控制")
        self.assertTrue(await self.page.locator("#take").is_disabled())
        # 交接按钮回来：确认后能拿到控制权。
        self.assertEqual(await self.page.locator("#rbAcquire").inner_text(), "交接控制")
        await self.page.locator("#rbAcquire").click()
        await self.wait_text("#rbLease", "已接管")
        self.assertEqual((await self.state())["program"]["scene"], "avatar_live")


if __name__ == "__main__":
    unittest.main()
