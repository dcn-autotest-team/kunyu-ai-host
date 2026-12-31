"""编导台「会议议程」运行单：与 meeting-agenda.html 同视觉、只读、逐项推进正式会议。

已保存到本场的正式节目单：下一环节由持有租约的编导发起，以大屏回执为准。
"""
import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestServer

REPO_ROOT = Path(__file__).resolve().parents[1]
WEB = REPO_ROOT / "web"

try:
    from playwright.async_api import async_playwright
except ImportError:  # pragma: no cover
    async_playwright = None

AGENDA = [
    {"title": "正式开场", "minutes": 5}, {"title": "领导致辞", "minutes": 20},
    {"title": "年度战略发布", "minutes": 30}, {"title": "业务重点分享", "minutes": 25},
    {"title": "茶歇", "minutes": 10}, {"title": "重点项目与行动部署", "minutes": 25},
    {"title": "受控问答", "minutes": 2}, {"title": "执行计划与协同安排", "minutes": 25},
    {"title": "启动仪式", "minutes": 15}, {"title": "领导总结", "minutes": 15},
    {"title": "正式收尾", "minutes": 4}, {"title": "机动时间", "minutes": 4},
]


class StaticContract(unittest.TestCase):
    def test_console_loads_the_shared_agenda_board(self):
        html = (WEB / "console-next.html").read_text(encoding="utf-8")
        self.assertIn("assets/js/director-agenda-board.js", html)
        self.assertIn("/assets/meeting-agenda-desk.css", html)
        self.assertIn("/assets/director-agenda-board.css", html)
        self.assertIn("if(tab==='agenda')mountAgendaBoard(root);", html)
        # 旧的「准备」按钮行不再由编导台自己拼一份；运行单统一走 board。
        self.assertNotIn("button('准备'", html)
        self.assertIn("advance:body=>advanceRundown(body)", html)
        self.assertIn("async function advanceRundown(body)", html)
        self.assertIn("pendingGuarded", html)

    def test_board_is_read_only_and_advanced_only_with_lease(self):
        board = (WEB / "assets/js/director-agenda-board.js").read_text(encoding="utf-8")
        self.assertNotIn("<input", board)
        self.assertNotIn("<textarea", board)
        self.assertNotIn("contenteditable", board)
        self.assertIn("receipt.stage_confirmed!==true", board)
        # 推进必须同时满足「会议进行中」与「本页持有租约」，缺一不可。
        self.assertIn("advance.disabled = advancing || !write || !intent();", board)
        self.assertIn("const LIVE = ['discussing', 'closing'];", board)
        self.assertIn("live: !!(brain && LIVE.includes(brain.state))", board)

    def test_board_matches_agenda_workspace_structure(self):
        board = (WEB / "assets/js/director-agenda-board.js").read_text(encoding="utf-8")
        # 与 meeting-agenda.html 同一套骨架：环节列表 + 当前环节 + 串词 + 下一项。
        for part in ("ma-grid", "ma-listbox", "ma-main", "ma-kicker", "ma-title", "ma-line", "ma-next"):
            self.assertIn(part, board)

    def test_board_polls_fast_only_while_speaking_and_serial(self):
        board = (WEB / "assets/js/director-agenda-board.js").read_text(encoding="utf-8")
        # 播报中 300ms 串行只读轮询，闲时 2s，隐藏暂停；主按钮启用条件与 POST 不变。
        self.assertIn("const POLL_MS = 2000;", board)
        self.assertIn("const SPEAKING_POLL_MS = 300;", board)
        self.assertIn("function fastPolling()", board)
        self.assertIn("if (destroyed || document.hidden) return false;", board)
        self.assertIn("activePoll.then(next, next)", board)
        self.assertIn("queuedPoll", board)
        self.assertNotIn("setInterval(() => { if (!document.hidden) poll(); }", board)
        self.assertIn("ctx.lease_id", board)
        self.assertIn("snap.speaking", board)

    def test_show_agent_reports_speaking_edges_without_dropping_heartbeat(self):
        script = (WEB / "assets/js/show-agent.js").read_text(encoding="utf-8")
        self.assertIn("const STATUS_PACE_MS = 100;", script)
        self.assertIn("function statusChangeSoon()", script)
        self.assertIn("function setSpeaking(value)", script)
        self.assertIn("setSpeaking(true)", script)
        self.assertIn("setSpeaking(false)", script)
        # 保留 2s 心跳；播报状态不再等下一个心跳才上报。
        self.assertIn("setInterval(tickStatus, 2000)", script)
        self.assertNotIn("st.speaking = true;\n            updateUserCaptionVisibility", script)


@unittest.skipIf(async_playwright is None, "Playwright is required for agenda board checks")
class BoardAgainstMockedMeeting(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.current = 1
        self.advances = []
        self.session = None
        self.advance_fault = None

        async def host_status(request):
            data = {
                "running": True, "sessionid": "sid-demo", "agenda_editable": True,
                "brain": {"state": "discussing", "current": self.current, "speaking": False,
                          "agenda": [dict(a,id=f"item-{i}") for i,a in enumerate(AGENDA)],
                          "meeting_key":"meeting-test", "sessionid": "sid-demo"},
            }
            return web.json_response({"code": 0, "data": data},
                                     headers={"Cache-Control": "no-store"})

        async def host_advance(route):
            self.advances.append(route.request.post_data)
            if self.advance_fault == 409:
                await route.fulfill(status=409, json={"code":"rundown_changed",
                    "message":"大屏未确认画面，主持未推进；请核对大屏后重试。"})
                return
            self.current = min(len(AGENDA) - 1, self.current + 1)
            payload=json.loads(self.advances[-1]);response={**payload,"advanced":True,"stage_confirmed":True,
                "revision":payload["expected_revision"]+1}
            await route.fulfill(json={"code":0,"data":response})

        from server.show_routes import setup_show_routes
        app = web.Application()
        state = setup_show_routes(app, state_path=str(Path(self._tmp.name) / "state.json"),
                          audit_path=str(Path(self._tmp.name) / "audit.jsonl"))
        # The synthetic ACK above represents an online audience screen, not a host-only tab.
        state.set_stage_online(True, page="index.html")
        app.router.add_get("/api/host/status", host_status)
        app.router.add_static("/", path=str(WEB))
        self.server = TestServer(app)
        await self.server.start_server()
        self.addAsyncCleanup(self.server.close)
        self.base = str(self.server.make_url("")).rstrip("/")

        self.pw = await async_playwright().start()
        self.addAsyncCleanup(self.pw.stop)
        self.browser = await self.pw.chromium.launch(headless=True, executable_path=os.getenv("KUNYU_CHROMIUM") or None)
        self.addAsyncCleanup(self.browser.close)
        self.context = await self.browser.new_context(viewport={"width": 1600, "height": 1000})
        self.addAsyncCleanup(self.context.close)
        self.page = await self.context.new_page()
        self.page.set_default_timeout(8000)
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        await self.page.route("**/api/show/rundown/advance",host_advance)
        await self.page.route("**/api/show/meeting-session",lambda r:r.fulfill(json={"code":0,"data":self.session}))
        await self.page.goto(self.base + "/console-next.html?rehearsal=1&remote=1&workspace=full",
                             wait_until="domcontentloaded")
        plan=await self.page.evaluate("() => JSON.parse(core.exportPlan(core.defaultProgramme.cues.map((c,i)=>({...c,id:'item-'+i}))))")
        self.session={"status":"live","meeting_key":"meeting-test","rundown_id":"run-test","version":2,"plan":plan}
        await self.page.reload(wait_until="domcontentloaded")
        await self.page.locator("button[data-cue=item-1]").wait_for()
        if await self.page.locator("#directorConsentSkip").is_visible():
            await self.page.locator("#directorConsentSkip").click()
        await self.page.locator("button[data-cue=item-1]").click()
        await self.page.evaluate("() => agendaBoard.refresh()")


    async def board_text(self):
        return await self.page.locator(".director-agenda").inner_text()

    async def wait_board(self, needle, timeout=9.0):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while needle not in await self.board_text():
            if loop.time() > deadline:
                self.fail("运行单未出现 %r，当前为 %r" % (needle, await self.board_text()))
            await asyncio.sleep(0.15)

    async def test_locked_plan_shows_steps_and_advances_only_after_takeover(self):
        await self.wait_board("正式会议 · 进行中 · 未接管")
        rows = await self.page.evaluate(
            "() => [...document.querySelectorAll('.director-agenda [data-rundown-cue]')]"
            ".map(r => r.innerText.replace(/\\n/g, ' / '))")
        self.assertEqual(rows[0], "01 / 正式开场 / 已过")
        self.assertEqual(rows[1], "02 / 领导致辞 / 当前")
        self.assertEqual(rows[2], "03 / 年度战略发布 / 下一项")
        self.assertIn("待播", rows[3])
        # 运行单内容只读：当前环节串词直接可见，不需要先点「准备」。
        self.assertIn("接下来进入领导致辞环节。", await self.page.locator('[data-v="script"]').inner_text())
        # 未接管：按钮禁用并提示原因，不发任何推进请求。
        self.assertTrue(await self.page.locator('[data-a="advance"]').is_disabled())
        self.assertIn("先接管播控", await self.page.locator('[data-v="notice"]').inner_text())
        self.assertEqual(self.advances, [])

        await self.page.evaluate("() => KunyuRehearsal.acquire()")
        await self.wait_board("正式会议 · 进行中 · 已接管")
        advance = self.page.locator("[data-a=advance]")
        await advance.wait_for(state="visible")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 8
        while await advance.is_disabled():
            if loop.time() > deadline:
                self.fail("接管并绑定后「下一环节」仍不可用")
            await asyncio.sleep(0.1)

        await advance.click()
        await self.wait_board("当前 03 / 12")
        self.assertEqual(len(self.advances), 1)
        payload=json.loads(self.advances[0]);self.assertTrue(payload["lease_id"])
        self.assertIsInstance(payload["expected_revision"],int)
        self.assertEqual([payload[k] for k in ("meeting_key","rundown_id","plan_version","from_cue_id","to_cue_id")],
                         ["meeting-test","run-test",2,"item-1","item-2"])
        rows = await self.page.evaluate(
            "() => [...document.querySelectorAll('.director-agenda [data-rundown-cue]')]"
            ".map(r => r.innerText.replace(/\\n/g, ' / '))")
        self.assertEqual(rows[1], "02 / 领导致辞 / 已过")
        self.assertEqual(rows[2], "03 / 年度战略发布 / 当前")
        self.assertEqual(self.errors, [])

    async def test_explicit_409_shows_reason_and_clears_pending_check(self):
        await self.page.evaluate("() => KunyuRehearsal.acquire()")
        await self.wait_board("正式会议 · 进行中 · 已接管")
        advance = self.page.locator("[data-a=advance]")
        await advance.wait_for(state="visible")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 8
        while await advance.is_disabled():
            if loop.time() > deadline:
                self.fail("接管并绑定后「下一环节」仍不可用")
            await asyncio.sleep(0.1)
        self.advance_fault = 409
        await advance.click()
        await self.wait_board("大屏未确认画面，主持未推进；请核对大屏后重试。")
        # A definitive 409 never leaves the board stuck on a read-only check.
        self.assertEqual(await advance.inner_text(), "进入：年度战略发布")
        self.assertFalse(await advance.is_disabled())
        self.assertIsNone(await self.page.evaluate("sessionStorage.getItem('kunyu.rundown.check')"))
        self.advance_fault = None
        await advance.click()
        await self.wait_board("当前 03 / 12")
        self.assertEqual(len(self.advances), 2)
        self.assertEqual(self.errors, [])


@unittest.skipIf(async_playwright is None, "Playwright is required for agenda board checks")
class BoardPollingCadence(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.speaking = False
        self.current = 0
        self.delay = 0.0
        self.requests = []
        self.inflight = 0
        self.max_inflight = 0
        self.cues = [
            {"id": "a", "title": "正式开场", "minutes": 5, "kind": "fixed", "content": "开场"},
            {"id": "b", "title": "领导致辞", "minutes": 10, "kind": "fixed", "content": "致辞"},
            {"id": "c", "title": "正式收尾", "minutes": 5, "kind": "fixed", "content": "收尾"},
        ]

        async def host_status(request):
            self.requests.append(time.monotonic())
            self.inflight += 1
            self.max_inflight = max(self.max_inflight, self.inflight)
            try:
                if self.delay:
                    await asyncio.sleep(self.delay)
                data = {
                    "running": True, "sessionid": "sid-872",
                    "brain": {
                        "state": "discussing", "current": self.current,
                        "speaking": self.speaking, "muted": False,
                        "agenda": self.cues,
                        "meeting_key": "meeting-872", "sessionid": "sid-872",
                    },
                }
                return web.json_response({"code": 0, "data": data},
                                         headers={"Cache-Control": "no-store"})
            finally:
                self.inflight -= 1

        async def harness(request):
            return web.Response(text="""<!doctype html><html><body>
<div id="board"></div>
<script src="/assets/js/director-agenda-board.js"></script>
<script>
window.__calls = {advance: 0};
window.__writable = true;
window.__current = 0;
window.__cues = %s;
window.__ctx = {meeting_key: 'meeting-872', rundown_id: 'run-872', plan_version: 1,
  lease_id: 'lease-872', expected_revision: 3};
window.__board = KunyuDirectorAgendaBoard.mount(document.getElementById('board'), {
  getCues: () => window.__cues,
  getSelected: () => window.__cues[window.__current].id,
  canWrite: () => window.__writable,
  runContext: () => window.__ctx,
  planLabel: () => '本场运行单已锁定',
  advance: (body) => { window.__calls.advance += 1; return Promise.resolve(body); },
});
</script></body></html>""" % json.dumps(self.cues, ensure_ascii=False),
                              content_type="text/html")

        from server.show_routes import setup_show_routes
        app = web.Application()
        setup_show_routes(app, state_path=str(Path(self._tmp.name) / "state.json"),
                          audit_path=str(Path(self._tmp.name) / "audit.jsonl"))
        app.router.add_get("/api/host/status", host_status)
        app.router.add_get("/__harness", harness)
        app.router.add_static("/", path=str(WEB))
        self.server = TestServer(app)
        await self.server.start_server()
        self.addAsyncCleanup(self.server.close)
        self.base = str(self.server.make_url("")).rstrip("/")

        self.pw = await async_playwright().start()
        self.addAsyncCleanup(self.pw.stop)
        self.browser = await self.pw.chromium.launch(headless=True,
                                                     executable_path=os.getenv("KUNYU_CHROMIUM") or None)
        self.addAsyncCleanup(self.browser.close)
        self.context = await self.browser.new_context(viewport={"width": 1200, "height": 800})
        self.addAsyncCleanup(self.context.close)
        self.page = await self.context.new_page()
        self.page.set_default_timeout(8000)
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        await self.page.goto(self.base + "/__harness", wait_until="domcontentloaded")
        await self.page.wait_for_function("() => document.querySelector('[data-a=advance]')")

    async def _wait_requests(self, count, timeout=4.0):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while len(self.requests) < count:
            if loop.time() > deadline:
                self.fail("等待状态轮询超时：%r" % self.requests)
            await asyncio.sleep(0.02)

    async def test_speaking_uses_fast_serial_polling_and_hidden_pauses(self):
        await self._wait_requests(1)
        # 先确认闲时不是 300ms 高频轮询。
        start = len(self.requests)
        await asyncio.sleep(0.7)
        self.assertEqual(len(self.requests), start)

        self.speaking = True
        await self.page.evaluate("() => window.__board.refresh()")
        self.assertTrue(await self.page.locator('[data-a="advance"]').is_disabled())
        self.assertTrue(await self.page.evaluate("() => window.__board.guideView().speaking"))

        # 播报中：约 300ms 一个只读 GET。
        mark = len(self.requests)
        await asyncio.sleep(1.25)
        fast = len(self.requests) - mark
        self.assertGreaterEqual(fast, 3, "播报中应加密轮询，实际 %d 次" % fast)
        self.assertLessEqual(fast, 6, "播报中轮询不应变成无限高频，实际 %d 次" % fast)

        # speech_done 后按钮必须在一个快轮询周期左右恢复可点。
        before = time.monotonic()
        self.speaking = False
        await self.page.wait_for_function(
            "() => !document.querySelector('[data-a=advance]').disabled", timeout=1500)
        elapsed = time.monotonic() - before
        self.assertLess(elapsed, 1.2, "播报结束后主按钮恢复过慢：%.2fs" % elapsed)
        self.assertFalse(await self.page.evaluate("() => window.__board.guideView().speaking"))

        # 隐藏后暂停主动轮询，回到可见立即做一次权威核对并恢复。
        self.speaking = True
        await self.page.evaluate("() => window.__board.refresh()")
        await asyncio.sleep(0.15)
        await self.page.evaluate("""() => {
            Object.defineProperty(document, 'hidden', {configurable: true, get: () => true});
            document.dispatchEvent(new Event('visibilitychange'));
        }""")
        await asyncio.sleep(0.1)
        hidden_mark = len(self.requests)
        await asyncio.sleep(1.2)
        self.assertEqual(len(self.requests), hidden_mark, "隐藏期间不应继续轮询")

        await self.page.evaluate("""() => {
            Object.defineProperty(document, 'hidden', {configurable: true, get: () => false});
            document.dispatchEvent(new Event('visibilitychange'));
        }""")
        await self._wait_requests(hidden_mark + 1, timeout=1.0)
        self.assertEqual(self.max_inflight, 1)
        self.assertEqual(await self.page.evaluate("() => window.__calls.advance"), 0)
        self.assertEqual(self.errors, [])

    async def test_slow_http_keeps_one_request_in_flight(self):
        await self._wait_requests(1)
        self.delay = 0.65
        self.speaking = True
        await self.page.evaluate("() => window.__board.refresh()")
        await asyncio.sleep(2.4)
        self.assertEqual(self.max_inflight, 1, "慢 HTTP 下不应并发多个状态 GET")
        self.assertLessEqual(len(self.requests), 5)
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
