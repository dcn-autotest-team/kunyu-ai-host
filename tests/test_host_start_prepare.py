"""A2b: host.html 设定「观众可见的开始时间」（starts_at）+ 操作员显示名（host）。

静态部分只读 ``web/host.html``（不需要服务/浏览器），保护：
  1. 「准备开始」旁有紧凑控件：5/10/15 分钟快捷 + 自定义 ``datetime-local`` + 不定时；
  2. 点准备时才换算 ``starts_at``（快捷 = ``Date.now() + N*60*1000``、自定义 =
     浏览器本地时间；无效/过去时间只提示、不发请求）；
  3. ``prepare`` 与 ``startLoopback``/``startPlaybackOnly`` 的 body 都带 ``host``
     （操作员名为空则省略，不造「未记录」假名）；
  4. 成功文案「已准备 · 将于 HH:MM 开始（观众页显示倒计时）」/「已准备 · 即将开始」；
  5. 不改「开始听会」的媒体门槛（准备开始里没有 getUserMedia/awaitingPicture/start）。

浏览器部分：``127.0.0.1`` 上起 aiohttp 静态服务器（只读 ``web/`` + 状态桩），
``page.route`` 拦截 ``/api/meeting/prepare|list`` 与客户链接分享，验证点击→请求体→
文案→409/401/断网回退，并断言全程没有请求麦克风/屏幕共享权限。

Run:
    venv/bin/python -m unittest tests.test_host_start_prepare -v
"""
from __future__ import annotations

import json
import re
import time
import unittest
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

try:  # 浏览器用例在无 Playwright 的环境（GitHub 静态门）跳过
    from playwright.async_api import async_playwright, expect
except Exception:  # pragma: no cover - optional dependency
    async_playwright = None

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
HOST_HTML = WEB / "host.html"
SHOTS = ROOT / "test-artifacts" / "product" / "shots"


def html() -> str:
    return HOST_HTML.read_text(encoding="utf-8")


def slice_between(start: str, end: str) -> str:
    text = html()
    begin = text.index(start)
    stop = text.index(end, begin)
    return text[begin:stop]


def prepare_fn() -> str:
    return slice_between("async function prepareStart()", "async function startLoopback(")


class StartsAtStaticContract(unittest.TestCase):
    """静态契约：控件、请求体、文案、门槛。"""

    def test_schedule_is_in_other_start_options_before_notification(self):
        block = slice_between('id="hostStartOptions"', 'id="btnPrepareStart"')
        self.assertIn('id="prepareSchedule"', block, "开始时间控件应紧挨「准备开始」按钮区")
        self.assertIn('id="startsAtCustom"', block)
        self.assertIn('type="datetime-local"', block)
        for label in ("5 分钟后", "10 分钟后", "15 分钟后", "不定时"):
            self.assertIn(label, block)
        self.assertIn('role="group"', block)
        self.assertIn("aria-pressed", block)

    def test_quick_and_custom_are_compact_chips_not_primary_buttons(self):
        block = slice_between('id="prepareSchedule"', 'id="btnPrepareStart"')
        self.assertNotIn("kt-btn-primary", block, "开始时间控件不能盖过主按钮")
        self.assertNotIn("kt-btn-danger", block)
        self.assertIn("kt-schedule-chip", block)

    def test_quick_picks_compute_at_prepare_click(self):
        fn = prepare_fn()
        self.assertIn("resolveStartsAtMs()", fn)
        helper = slice_between("function resolveStartsAtMs()", "function syncPrepareSchedule()")
        self.assertIn("startsAtMinutes * 60 * 1000", helper, "快捷必须是 now + N 分钟")
        self.assertIn("getElementById('startsAtCustom')", helper, "自定义时间应从输入框读取")
        self.assertIn("Number.isFinite", helper)

    def test_prepare_body_carries_starts_at_and_host(self):
        fn = prepare_fn()
        self.assertRegex(fn, r"if\s*\(startsAt\)\s*\w+\.starts_at\s*=\s*startsAt")
        self.assertRegex(fn, r"hostName\s*\?\s*\{host:\s*hostName\}\s*:\s*\{\}")
        self.assertIn("await verifiedStartShow()", fn, "绑定节目单时保留交接校验")
        self.assertIn("meetingHostName()", fn)
        self.assertNotIn("title:", fn, "不擅自覆盖会议标题")

    def test_prepare_refuses_invalid_or_past_custom_time_without_request(self):
        fn = prepare_fn()
        self.assertIn("Number.isNaN(startsAt)", fn)
        self.assertIn("请选择一个有效的开始时间", fn)
        self.assertIn("开始时间已经过去", fn)
        # 两条分支都在 fetch 之前 return，保证无效时间不发请求。
        head = fn[: fn.index("fetch('/api/meeting/prepare'")]
        self.assertIn("Number.isNaN(startsAt)", head)
        self.assertIn("开始时间已经过去", head)

    def test_success_copy_contains_clock_and_countdown_hint(self):
        fn = prepare_fn()
        self.assertIn("（观众页显示倒计时）", fn)
        self.assertIn("'已准备 · 即将开始'", fn)
        self.assertIn("formatStartsAtClock", fn)
        self.assertIn("更新观众等候画面", fn)

    def test_start_bodies_carry_operator_host(self):
        loop = slice_between("async function startLoopback(", "async function startPlaybackOnly(")
        self.assertIn("host: meetingHostName() || undefined", loop,
                      "开始听会（/api/meeting/start）必须带操作员显示名")
        playback = slice_between("async function startPlaybackOnly()", "async function startTest(")
        self.assertIn("'/api/host/start'", playback)
        self.assertIn("host: meetingHostName() || undefined", playback,
                      "仅播放（/api/host/start）也必须带操作员显示名")

    def test_host_name_accepts_json_actor_key(self):
        fn = slice_between("function meetingHostName()", "// 多观众时声音只归一个页面")
        self.assertIn("kunyu_show_actor_v1", fn)
        self.assertIn("JSON.parse", fn, "键里存 JSON 时要解出显示名")
        for key in ("displayName", "actor", "name"):
            self.assertIn(key, fn)
        self.assertIn("slice(0, 120)", fn, "与服务端 host ≤120 对齐")

    def test_prepare_never_requests_media_or_starts_meeting(self):
        fn = prepare_fn()
        for token in ("getUserMedia", "getDisplayMedia", "startBrowserCapture",
                      "awaitingPicture", "/api/meeting/start"):
            self.assertNotIn(token, fn, f"准备开始不得触媒体/开局：{token}")

    def test_schedule_row_visibility_derived_from_prepare_state(self):
        block = slice_between("const btnPrepareStart = document.getElementById('btnPrepareStart')",
                              "if (!liveMeeting) spectatorTab = false;")
        self.assertIn("prepareSchedule", block)
        self.assertIn("showPrepare", block)
        self.assertIn("statusUnavailable", block)
        self.assertNotIn("canStartMeeting", block, "开始时间不能引入媒体门槛")

    def test_start_goes_through_meeting_start_with_media_gate(self):
        fn = slice_between("async function startLoopback(", "async function startPlaybackOnly(")
        self.assertIn("'/api/meeting/start'", fn)
        buttons = slice_between("function updateButtons()", "function trackLive(")
        self.assertRegex(buttons, r"btnStart\.disabled = !canStartMeeting")


class StartsAtBrowser(unittest.IsolatedAsyncioTestCase):
    """aiohttp 静态服 + page.route：页面点击证据（动态端口）。"""

    @classmethod
    def setUpClass(cls):
        if async_playwright is None:
            raise unittest.SkipTest("Playwright is required for the host starts_at checks")

    async def asyncSetUp(self):
        self.prepare_calls: list = []
        self.list_host = ""
        self.errors: list = []
        SHOTS.mkdir(parents=True, exist_ok=True)

        async def status(_request):
            return web.json_response({"code": 0, "data": {
                "running": False, "brain": None, "capture": "none",
                "sessionid": None, "last_minutes_path": None,
            }})

        async def api_fallback(_request):
            return web.json_response({"code": 0, "data": {}})

        app = web.Application()
        app.router.add_get("/api/host/status", status)
        app.router.add_route("*", "/api/{tail:.*}", api_fallback)
        app.router.add_static("/", path=str(WEB))
        self.server = TestServer(app, host="127.0.0.1")
        await self.server.start_server()
        self.addAsyncCleanup(self.server.close)
        self.base = f"http://127.0.0.1:{self.server.port}"

        self.pw = await async_playwright().start()
        self.addAsyncCleanup(self.pw.stop)
        self.browser = await self.pw.chromium.launch(headless=True)
        self.addAsyncCleanup(self.browser.close)
        self.page = await self.browser.new_page(viewport={"width": 1440, "height": 960})
        self.page.set_default_timeout(8000)
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        # 操作员显示名（编导台写入的键）+ 媒体权限探针：任何 get(Display|User)Media 都记一笔。
        await self.page.add_init_script("""(() => {
          try { sessionStorage.setItem('kunyu_show_actor_v1', '张三'); } catch (e) {}
          window.__mediaCalls = [];
          const md = navigator.mediaDevices;
          if (md) {
            for (const name of ['getUserMedia', 'getDisplayMedia']) {
              if (typeof md[name] === 'function') {
                md[name] = function () {
                  window.__mediaCalls.push(name);
                  return Promise.reject(new Error('media blocked in test'));
                };
              }
            }
          }
        })()""")

        self._prepare_route = None
        self._list_route = None

        async def prepare_handler(route):
            body = json.loads(route.request.post_data or "{}")
            self.prepare_calls.append(body)
            data = {"instance_id": "m-abc123", "phase": "starting",
                    "starts_at": body.get("starts_at"), "host": body.get("host")}
            await route.fulfill(status=200, content_type="application/json",
                                body=json.dumps({"code": 0, "data": data}))

        async def list_handler(route):
            self.list_host = self.prepare_calls[-1].get("host") if self.prepare_calls else ""
            payload = {"code": 0, "data": {"meetings": [{
                "instance_id": "m-abc123", "state": "starting",
                "host": self.list_host or None,
                "starts_at": self.prepare_calls[-1].get("starts_at") if self.prepare_calls else None,
            }], "count": 1}}
            await route.fulfill(status=200, content_type="application/json",
                                body=json.dumps(payload))

        async def share_handler(route):
            await route.fulfill(status=200, content_type="application/json",
                                body=json.dumps({"ok": True,
                                                 "data": {"share_url": "https://example.test/s/abc123"}}))

        self._prepare_route = prepare_handler
        self._list_route = list_handler
        await self.page.route("**/api/meeting/prepare", prepare_handler)
        await self.page.route("**/api/meeting/list", list_handler)
        await self.page.route("**/api/host/minutes/share?**", share_handler)

    async def asyncTearDown(self):
        self.assertEqual(self.errors, [], "页面不应有未捕获异常")
        self.assertEqual(await self.page.evaluate("window.__mediaCalls"), [])

    async def open_host(self):
        await self.page.goto(self.base + "/host.html", wait_until="domcontentloaded")
        await self.page.wait_for_function("booted && !statusUnavailable")
        await self.page.locator("#hostStartOptions > summary").click()
        await expect(self.page.locator("#prepareSchedule")).to_be_visible()
        await expect(self.page.locator("#btnPrepareStart")).to_be_enabled()

    async def wait_prepare_calls(self, count: int):
        # Wait for an observable response, not a fixed number of poll iterations.
        await expect(self.page.locator("#btnPrepareStart")).to_be_enabled()
        self.assertEqual(len(self.prepare_calls), count)

    async def wait_hint(self, text: str):
        await self.page.wait_for_function(
            "text => document.getElementById('startHint').textContent.includes(text)", arg=text)
        return await self.page.locator("#startHint").inner_text()

    async def wait_toast(self, text: str):
        await self.page.wait_for_function(
            "text => { const t = document.getElementById('ktToast');"
            " return t && t.textContent.includes(text); }", arg=text)
        return await self.page.locator("#ktToast").inner_text()

    async def test_quick_five_minutes_sends_future_starts_at_and_host(self):
        await self.open_host()
        self.assertTrue(await self.page.locator("#btnStart").is_disabled(), "无画面时开始听会仍禁用")
        await self.page.click("#startsIn5")
        value = await self.page.locator("#prepareScheduleValue").inner_text()
        self.assertIn("将于", value)
        self.assertRegex(value, r"将于 \d{2}:\d{2} 自动开场")

        now_ms = int(await self.page.evaluate("Date.now()"))
        await self.page.click("#btnPrepareStart")
        await self.wait_prepare_calls(1)
        body = self.prepare_calls[0]
        self.assertIsInstance(body.get("starts_at"), int, "快捷必须发 epoch 毫秒整数")
        delta = body["starts_at"] - now_ms
        self.assertGreaterEqual(delta, 295_000)
        self.assertLessEqual(delta, 305_000)
        self.assertEqual(body.get("host"), "张三")

        hint = await self.wait_hint("已准备 · 将于")
        self.assertIn("观众页显示倒计时", hint)
        clock = time.strftime("%H:%M", time.localtime(body["starts_at"] / 1000))
        self.assertIn(clock, hint)

        listing = await self.page.evaluate("() => fetch('/api/meeting/list').then(r => r.json())")
        self.assertEqual(listing["data"]["meetings"][0]["host"], "张三")
        self.assertEqual(listing["data"]["meetings"][0]["starts_at"], body["starts_at"])
        self.assertEqual(await self.page.evaluate("window.__mediaCalls"), [],
                         "准备开始不得请求麦克风/屏幕共享")
        await self.page.screenshot(path=str(SHOTS / "A2b-quick5.png"), full_page=True)

    async def test_no_time_prepare_says_soon_and_omits_starts_at(self):
        await self.open_host()
        value = await self.page.locator("#prepareScheduleValue").inner_text()
        self.assertEqual(value, "")
        await expect(self.page.locator("#startsAtNone")).to_have_attribute("aria-pressed", "true")
        await self.page.click("#btnPrepareStart")
        await self.wait_prepare_calls(1)
        body = self.prepare_calls[0]
        self.assertNotIn("starts_at", body, "不定时不得伪造开始时间")
        self.assertEqual(body, {"host": "张三"})
        hint = await self.wait_hint("已准备 · 即将开始")
        self.assertIn("已准备 · 即将开始", hint)
        toast = await self.wait_toast("观众端已进入「即将开始」")
        self.assertEqual(toast, "观众端已进入「即将开始」")
        await self.page.screenshot(path=str(SHOTS / "A2b-no-time.png"), full_page=True)

    async def test_custom_datetime_local_value_is_used_verbatim(self):
        await self.open_host()
        target = time.time() + 10 * 60
        stamp = time.strftime("%Y-%m-%dT%H:%M", time.localtime(target))
        await self.page.fill("#startsAtCustom", stamp)
        await self.page.locator("#startsAtCustom").blur()
        value = await self.page.locator("#prepareScheduleValue").inner_text()
        self.assertRegex(value, r"将于 \d{2}:\d{2} 自动开场")
        await self.page.click("#btnPrepareStart")
        await self.wait_prepare_calls(1)
        body = self.prepare_calls[0]
        expected_ms = int(time.mktime(time.strptime(stamp, "%Y-%m-%dT%H:%M")) * 1000)
        self.assertEqual(body.get("starts_at"), expected_ms, "自定义时间必须按本地时间换算 epoch ms")
        self.assertEqual(body.get("host"), "张三")
        await self.page.screenshot(path=str(SHOTS / "A2b-custom.png"), full_page=True)

    async def test_empty_custom_time_is_friendly_and_never_posts(self):
        await self.open_host()
        await self.page.click("#startsIn5")
        await self.page.locator("#startsAtCustom").clear()
        await self.page.locator("#startsAtCustom").blur()
        await expect(self.page.locator("#startsAtNone")).to_have_attribute("aria-pressed", "true")
        await expect(self.page.locator("#prepareScheduleValue")).to_be_empty()
        toast = await self.wait_toast("请选择一个有效的开始时间")
        self.assertIn("请选择一个有效的开始时间", toast)
        self.assertEqual(self.prepare_calls, [], "无效的自定义时间不得发 prepare")

    async def test_repeat_click_is_idempotent_and_repicks_time(self):
        await self.open_host()
        await self.page.click("#startsIn5")
        await self.page.click("#btnPrepareStart")
        await self.wait_prepare_calls(1)
        first = self.prepare_calls[0]
        await self.page.wait_for_function(
            "() => document.getElementById('btnPrepareStart').disabled === false")
        await self.page.click("#startsIn10")
        await self.page.click("#btnPrepareStart")
        await self.wait_prepare_calls(2)
        second = self.prepare_calls[1]
        self.assertEqual(second.get("host"), first.get("host"))
        self.assertGreater(second["starts_at"], first["starts_at"])
        self.assertGreaterEqual(second["starts_at"] - first["starts_at"], 300_000,
                                "改成 10 分钟后，starts_at 应比 5 分钟那次晚约 5 分钟")
        self.assertLessEqual(second["starts_at"] - first["starts_at"], 310_000)
        listing = await self.page.evaluate("() => fetch('/api/meeting/list').then(r => r.json())")
        self.assertEqual(listing["data"]["meetings"][0]["starts_at"], second["starts_at"],
                         "重复点准备应更新同一预约（同一 instance_id）")
        self.assertEqual(listing["data"]["meetings"][0]["instance_id"], "m-abc123")

    async def test_409_already_live_is_friendly(self):
        await self.open_host()

        async def conflict(route):
            self.prepare_calls.append(json.loads(route.request.post_data or "{}"))
            await route.fulfill(status=409, content_type="application/json",
                                body=json.dumps({"code": "invalid",
                                                 "message": "meeting already live: m-abc123"}))

        await self.page.unroute("**/api/meeting/prepare")
        await self.page.route("**/api/meeting/prepare", conflict)
        await self.page.click("#startsIn5")
        await self.page.click("#btnPrepareStart")
        await self.wait_prepare_calls(1)
        hint = await self.wait_hint("会议已经开始")
        self.assertIn("会议已经开始", hint)
        self.assertIn("开始听会", hint)
        self.assertIn("starts_at", self.prepare_calls[-1])
        await self.page.screenshot(path=str(SHOTS / "A2b-409.png"), full_page=True)

    async def test_401_is_friendly_and_keeps_panel(self):
        await self.open_host()

        async def denied(route):
            self.prepare_calls.append(json.loads(route.request.post_data or "{}"))
            await route.fulfill(status=401, content_type="application/json",
                                body=json.dumps({"code": "unauthorized", "message": "unauthorized"}))

        await self.page.unroute("**/api/meeting/prepare")
        await self.page.route("**/api/meeting/prepare", denied)
        await self.page.click("#btnPrepareStart")
        await self.wait_prepare_calls(1)
        toast = await self.wait_toast("没有操作权限")
        self.assertIn("没有操作权限", toast)
        self.assertEqual(await self.page.locator("#prepareSchedule").is_visible(), True)
        self.assertTrue(await self.page.locator("#btnStart").is_disabled())

    async def test_network_error_is_friendly(self):
        await self.open_host()

        async def broken(route):
            self.prepare_calls.append(json.loads(route.request.post_data or "{}"))
            await route.abort("failed")

        await self.page.unroute("**/api/meeting/prepare")
        await self.page.route("**/api/meeting/prepare", broken)
        await self.page.click("#startsIn15")
        await self.page.click("#btnPrepareStart")
        await self.wait_prepare_calls(1)
        toast = await self.wait_toast("准备开始失败")
        self.assertIn("准备开始失败", toast)
        self.assertEqual(await self.page.evaluate("window.__mediaCalls"), [])
        await self.page.screenshot(path=str(SHOTS / "A2b-network-error.png"), full_page=True)


class RealMeetingRouteContract(unittest.IsolatedAsyncioTestCase):
    """进程内真实 meeting 路由（临时 registry，auto_live 关）：host 页发的 body 真能落地。"""

    async def asyncSetUp(self):
        import tempfile

        from server.meeting_registry import MeetingRegistry
        from server.meeting_routes import setup_meeting_routes

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        app = web.Application()
        setup_meeting_routes(app, MeetingRegistry(self.tmp.name), auto_live=False)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def asyncTearDown(self):
        pass

    async def test_prepare_body_from_host_page_lands_in_list(self):
        starts_at = int(time.time() * 1000) + 5 * 60 * 1000
        resp = await self.client.post("/api/meeting/prepare",
                                      json={"host": "张三", "starts_at": starts_at})
        self.assertEqual(resp.status, 200)
        data = (await resp.json())["data"]
        self.assertEqual(data["phase"], "starting")
        self.assertEqual(data["starts_at"], starts_at)
        self.assertEqual(data["host"], "张三")

        listing = (await (await self.client.get("/api/meeting/list")).json())["data"]["meetings"]
        row = listing[0]
        self.assertEqual(row["instance_id"], data["instance_id"])
        self.assertEqual(row["state"], "starting")
        self.assertEqual(row["starts_at"], starts_at)
        self.assertEqual(row["host"], "张三")

        # 幂等：改成 10 分钟后仍是同一条预约，host 不丢。
        later = starts_at + 5 * 60 * 1000
        again = (await (await self.client.post("/api/meeting/prepare",
                                               json={"host": "张三", "starts_at": later})).json())["data"]
        self.assertEqual(again["instance_id"], data["instance_id"])
        rows = (await (await self.client.get("/api/meeting/list")).json())["data"]["meetings"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["starts_at"], later)

        # 「不定时」：不带 starts_at 再点一次 → 清掉预约时间，host 保留。
        cleared = (await (await self.client.post("/api/meeting/prepare",
                                                 json={"host": "张三"})).json())["data"]
        self.assertEqual(cleared["instance_id"], data["instance_id"])
        self.assertIsNone(cleared["starts_at"])

    async def test_prepare_too_far_past_is_400(self):
        past = int(time.time() * 1000) - 10 * 60 * 1000
        resp = await self.client.post("/api/meeting/prepare",
                                      json={"host": "张三", "starts_at": past})
        self.assertEqual(resp.status, 400)


if __name__ == "__main__":
    unittest.main()
