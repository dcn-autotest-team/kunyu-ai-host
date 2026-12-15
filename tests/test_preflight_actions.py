"""#329：预检从展示板变成可执行清单（动作映射、逐条渲染、重试与复制）。"""
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from tests.test_show_kb_preflight import stage_ready
from tests.test_show_materials import HEADERS, MaterialsFixture

ROOT = Path(__file__).resolve().parents[1]
CORE_IDS = {"stage", "avatar", "frame", "lease", "audio", "captions", "meeting", "kb"}


def target_file(path):
    if path.startswith("/event/"):
        return ROOT / "event_host" / "web" / path[len("/event/"):]
    return ROOT / "web" / path.lstrip("/")


class ActionMapTest(unittest.TestCase):
    def test_core_checks_point_at_real_pages_and_panels(self):
        from server.show_routes import _PREFLIGHT_ACTIONS

        self.assertEqual(set(_PREFLIGHT_ACTIONS), CORE_IDS)
        for check_id, action in _PREFLIGHT_ACTIONS.items():
            self.assertEqual(action["kind"], "open", check_id)
            self.assertTrue(action["label"], check_id)
            parts = urlsplit(action["href"])
            self.assertTrue(target_file(parts.path).is_file(), action["href"])
            if parts.path.endswith(("console.html", "console-next.html")):
                panel = parse_qs(parts.query).get("panel", [None])[0]
                self.assertIn(panel, {None, "diag", "avatar", "materials"}, action["href"])

    def test_annotation_covers_known_engine_and_unknown_checks(self):
        from server.show_routes import (_PREFLIGHT_ACTION_ENGINE,
                                        _PREFLIGHT_ACTION_RETRY,
                                        _PREFLIGHT_ACTIONS,
                                        annotate_preflight_actions)

        checks = [
            {"id": "stage", "ok": False},
            {"id": "asr", "scope": "engine_link", "ok": False},
            {"id": "future-check", "ok": False},
            None,
        ]
        annotate_preflight_actions(checks)
        self.assertEqual(checks[0]["action"], _PREFLIGHT_ACTIONS["stage"])
        self.assertEqual(checks[1]["action"], _PREFLIGHT_ACTION_ENGINE)
        self.assertEqual(checks[2]["action"], _PREFLIGHT_ACTION_RETRY)
        self.assertIsNone(checks[3])
        # 返回的 action 是副本；改写一个检查项不能污染静态表。
        checks[0]["action"]["label"] = "changed"
        self.assertNotEqual(_PREFLIGHT_ACTIONS["stage"]["label"], "changed")


class PageContractTest(unittest.TestCase):
    def test_console_drawer_renders_actions_retry_copy_and_mobile_targets(self):
        html = (ROOT / "web/console-next.html").read_text(encoding="utf-8")
        for text in ("全部重试", "复制诊断清单", "preflight-act", "preflight-changed",
                     "还差 ", "项必需"):
            self.assertIn(text, html)
        self.assertIn("min-width:32px;min-height:32px", html)
        self.assertIn("if(!check.ok){", html)
        self.assertIn("preflightMarkdown", html)
        self.assertIn("copyDiagnosis", html)
        self.assertIn("else if(panelParam==='materials')", html)

    def test_event_page_renders_show_rows_with_actions(self):
        html = (ROOT / "event_host/web/preflight.html").read_text(encoding="utf-8")
        for text in ('id="showBody"', "全部重试", "复制诊断清单", "pf-row-act",
                     "is-changed", "还差 ", "项必需"):
            self.assertIn(text, html)
        self.assertIn("min-width: 44px; min-height: 44px", html)
        self.assertIn("level === 'pass' ? null : check.action", html)
        # 原有的 #238 结论仍由 /api/show/preflight 决定。
        self.assertIn("serverStatus !== 'GO'", html)


class PreflightHTTPActionsTest(MaterialsFixture):
    async def test_http_preflight_attaches_action_to_every_check(self):
        stage_ready(self.state)
        self.host = None
        response = await self.client.get("/api/show/preflight", headers=HEADERS)
        self.assertEqual(response.status, 200)
        data = (await response.json())["data"]
        self.assertEqual(data["status"], "GO")
        by_id = {}
        for item in data["checks"]:
            self.assertIn("action", item, item.get("id"))
            action = item["action"]
            self.assertIn(action["kind"], {"open", "retry"}, item.get("id"))
            self.assertTrue(action.get("label"), item.get("id"))
            by_id[item["id"]] = item
        for check_id in CORE_IDS:
            self.assertEqual(by_id[check_id]["action"]["kind"], "open")
            self.assertTrue(by_id[check_id]["action"]["href"])


try:
    from playwright.async_api import async_playwright, expect
except ImportError:  # pragma: no cover
    async_playwright = None


@unittest.skipUnless(async_playwright, "Playwright required for preflight checklist checks")
class EventPreflightActionsBrowser(unittest.IsolatedAsyncioTestCase):
    origin = "https://actions.invalid"

    async def asyncSetUp(self):
        self.pw = await async_playwright().start()
        self.addAsyncCleanup(self.pw.stop)
        self.browser = await self.pw.chromium.launch(headless=True)
        self.addAsyncCleanup(self.browser.close)

    async def open_page(self, show_payload, *, width=1440, fail_show=False):
        context = await self.browser.new_context(viewport={"width": width, "height": 900})
        self.addAsyncCleanup(context.close)
        page = await context.new_page()

        async def respond(route):
            url = urlsplit(route.request.url)
            if not route.request.url.startswith(self.origin + "/"):
                return await route.abort()
            if url.path == "/event/preflight.html":
                return await route.fulfill(path=ROOT / "event_host/web/preflight.html")
            if url.path == "/assets/js/control-token.js":
                return await route.fulfill(path=ROOT / "web/assets/js/control-token.js")
            if url.path in {"/host.html", "/index.html", "/console-next.html",
                            "/admin.html", "/event/stage-preview.html"}:
                return await route.fulfill(path=target_file(url.path))
            if not url.path.startswith("/api/"):
                return await route.abort()
            if url.path == "/api/show/preflight":
                if fail_show:
                    return await route.fulfill(status=500, json={"code": 1, "message": "boom"})
                data = show_payload
            else:
                data = {
                    "/api/event/packs": {"items": [{"id": "a", "title": "测试场次"}]},
                    "/api/event/preflight": {"pack": {"id": "a", "meeting_id": "m-a",
                                                      "title": "测试场次"}},
                    "/api/event/state": {"pack": {"id": "a", "meeting_id": "m-a"}},
                    "/api/event/health": {"checks": []},
                    "/api/kb/status": {"meeting_id": "m-a", "ready": True,
                                       "docs": [{"filename": "a.pdf"}]},
                }.get(url.path)
            await route.fulfill(json={"code": 0, "data": data})

        await context.route("**/*", respond)
        await page.add_init_script("""Object.defineProperty(navigator,'clipboard',{
            value:{writeText:async text => {window.report = text;}}});""")
        await page.goto(self.origin + "/event/preflight.html?pack=a")
        self.addAsyncCleanup(page.close)
        return page

    @staticmethod
    def check(check_id, ok, *, critical=False, detail="", state=None, action=None):
        item = {"id": check_id, "label": check_id.upper(), "ok": ok,
                "critical": critical, "detail": detail}
        if state is not None:
            item["state"] = state
        if action is not None:
            item["action"] = action
        return item

    async def test_failing_rows_each_offer_a_real_action(self):
        payload = {"status": "NO-GO", "checks": [
            self.check("stage", False, critical=True, detail="舞台页未连接",
                       action={"kind": "open", "label": "打开舞台页", "href": "/index.html"}),
            self.check("avatar", False, critical=True, detail="等待首帧",
                       action={"kind": "open", "label": "打开编导台接画面",
                               "href": "/console.html?panel=avatar&host_library=1"}),
            self.check("frame", False, detail="尚未收到舞台缩略图",
                       action={"kind": "open", "label": "打开舞台预览",
                               "href": "/event/stage-preview.html"}),
            self.check("lease", False, detail="无租约",
                       action={"kind": "open", "label": "打开编导台接管播控",
                               "href": "/console-next.html"}),
            self.check("audio", True, detail="未静音"),
            self.check("captions", True, detail="字幕可见"),
            self.check("meeting", False, detail="会议未启动",
                       action={"kind": "open", "label": "打开会议主持", "href": "/host.html"}),
            self.check("kb", False, detail="未选资料包", state="unselected",
                       action={"kind": "open", "label": "选择资料包",
                               "href": "/console.html?panel=materials"}),
        ]}
        page = await self.open_page(payload)
        body = page.locator("#showBody")
        await expect(body).to_contain_text("STAGE")
        # 6 个失败项都有可点动作；2 个通过项不出现修复动作。
        self.assertEqual(await body.locator(".pf-row-act").count(), 6)
        self.assertEqual(await body.locator(".pf-row.has-action").count(), 6)
        await expect(page.locator("#showNote")).to_contain_text("还差 2 项必需：STAGE、AVATAR")
        # 动作链接指向真实文件；不只是死字符串。
        hrefs = await body.locator("a.pf-row-act").evaluate_all(
            "nodes => nodes.map(n => n.getAttribute('href'))")
        for href in hrefs:
            self.assertTrue(target_file(urlsplit(href).path).is_file(), href)
        # 点开一个动作，确认真实页面能加载（route 回放同源文件）。
        async with page.expect_popup() as popup_info:
            await body.locator("a.pf-row-act[href='/host.html']").click()
        popup = await popup_info.value
        await popup.wait_for_load_state("domcontentloaded")
        self.assertIn("host.html", popup.url)
        await popup.close()
        # 复制诊断清单：Markdown 含时间、逐项状态和说明。
        await body.get_by_text("复制诊断清单").click()
        report = await page.evaluate("window.report")
        self.assertIn("## 上线预检", report)
        self.assertIn("- 时间：", report)
        self.assertIn("STAGE（必需）", report)
        self.assertIn("FAIL", report)
        self.assertIn("未选资料包", report)

    async def test_all_pass_hides_failure_actions(self):
        checks = [self.check(check_id, True, critical=check_id in {"stage", "avatar"},
                             detail="正常") for check_id in sorted(CORE_IDS)]
        page = await self.open_page({"status": "GO", "checks": checks})
        await expect(page.locator("#showNote")).to_contain_text("必需项已全部通过")
        await expect(page.locator("#showBody")).to_contain_text("MEETING")
        self.assertEqual(await page.locator("#showBody .pf-row-act").count(), 0)

    async def test_empty_and_failed_show_reads_do_not_crash(self):
        page = await self.open_page({"status": "GO", "checks": []})
        await expect(page.locator("#showBody")).to_contain_text("未返回检查项")
        page = await self.open_page(None, fail_show=True)
        await expect(page.locator("#showBody")).to_contain_text("上线预检不可用")
        await expect(page.locator("#errorBox")).to_be_visible()

    async def test_narrow_viewport_keeps_rows_inside_the_screen(self):
        payload = {"status": "NO-GO", "checks": [
            self.check("stage", False, critical=True, detail="舞台页未连接，正在等待重连",
                       action={"kind": "open", "label": "打开舞台页", "href": "/index.html"}),
            self.check("kb", False, detail="未选资料包，不会影响主持。", state="unselected",
                       action={"kind": "open", "label": "选择资料包",
                               "href": "/console.html?panel=materials"}),
        ]}
        page = await self.open_page(payload, width=375)
        await expect(page.locator("#showBody")).to_contain_text("STAGE")
        overflow = await page.evaluate(
            "() => document.documentElement.scrollWidth > document.documentElement.clientWidth")
        self.assertFalse(overflow)
        for action in await page.locator(".pf-row-act").all():
            box = await action.bounding_box()
            self.assertGreaterEqual(box["width"], 32)
            self.assertGreaterEqual(box["height"], 32)


if __name__ == "__main__":
    unittest.main()
