"""#906 编导台隔离回归：会议中模板锁 + receivePlan 守卫、一键调音/模板并发、大屏链接沿用、反代 API 路径。"""
import asyncio
import json
import mimetypes
import re
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import async_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
ORIGIN = "https://issue906.test"
BASE = ORIGIN + "/kunyu"
TID = "12345678-90ab-4cde-8f01-23456789abcd"
PLAN_TITLE = "隔离回归环节"


def base_state():
    return {
        "revision": 1, "lease": None,
        "stage": {"online": False, "stale": False, "page": "index.html",
                  "viewport": {"visible": True, "width": 1280, "height": 720},
                  "applied_revision": 1},
        "audio": {"muted": False},
        "captions": {"visible": True, "mode": "all"},
        "display": {"presenter": "a924-glide-b"},
        "program": {"scene": "avatar_live", "data": {}},
        "preview": {"scene": "avatar_live", "data": {}},
        "graphic": {"program": None, "preview": None},
        "avatar": {"desired": "disconnected", "conn": "idle", "sessionid": None, "video": {}},
        "meeting": {"running": False, "state": "idle", "meeting_key": "", "instance_id": None},
    }


class ConsoleFixture(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.state = base_state()
        self.session = None
        self.templates = []
        self.template_posts = 0
        self.template_post_started = asyncio.Event()
        self.template_post_release = asyncio.Event()
        self.activate_posts = 0
        self.activate_started = asyncio.Event()
        self.activate_release = asyncio.Event()
        self.api_requests = []
        self.page_errors = []
        self.extra = None
        self.pw = await async_playwright().start()
        self.addAsyncCleanup(self.pw.stop)
        self.browser = await self.pw.chromium.launch(args=["--no-sandbox"])
        self.addAsyncCleanup(self.browser.close)
        self.context = await self.browser.new_context(viewport={"width": 1440, "height": 900})
        self.addAsyncCleanup(self.context.close)
        self.page = await self.context.new_page()
        self.page.on("pageerror", lambda error: self.page_errors.append(str(error)))
        await self.page.route("**/*", self.handle)

    async def open_console(self, query="?rehearsal=1&remote=1&workspace=full"):
        await self.page.goto(BASE + "/console-next.html" + query, wait_until="domcontentloaded")
        await self.page.wait_for_function("() => window.KunyuRehearsal?.state?.revision >= 1")
        await self.page.wait_for_timeout(100)
        skip = self.page.locator("#directorConsentSkip")
        if await skip.is_visible():
            await skip.click()

    async def reply(self, route, data=None, status=200, **kwargs):
        if data is None:
            await route.fulfill(status=status, **kwargs)
        else:
            await route.fulfill(status=status, json={"code": 0, "data": data}, **kwargs)

    async def handle(self, route):
        request = route.request
        url = urlsplit(request.url)
        if f"{url.scheme}://{url.netloc}" != ORIGIN:
            return await route.abort()
        path = url.path
        rel = path[len("/kunyu/"):] if path.startswith("/kunyu/") else path.lstrip("/")
        if rel.startswith("api/"):
            self.api_requests.append((request.method, path))
            if self.extra:
                handled = await self.extra(route, request, rel)
                if handled:
                    return
            return await self.api(route, request, rel)
        if rel.startswith("assets/") or rel.endswith((".css", ".js", ".svg", ".png", ".webp", ".ico")) or rel == "console-next.html":
            if rel == "meeting-agenda.html":
                return await route.fulfill(content_type="text/html", body="<html><body></body></html>")
            target = (WEB / rel).resolve()
            if WEB in target.parents and target.is_file():
                mime = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
                return await route.fulfill(path=str(target), content_type=mime)
        if rel in ("favicon.ico", "meeting-agenda.html"):
            return await route.fulfill(status=404, body="")
        return await route.fulfill(status=404, body="")

    async def api(self, route, request, rel):
        method = request.method
        body = {}
        if method != "GET" and request.post_data:
            try:
                body = json.loads(request.post_data)
            except Exception:
                body = {}
        if rel == "api/show/state":
            return await self.reply(route, self.state)
        if rel == "api/show/command":
            action = body.get("action")
            if action in ("lease_acquire", "lease_takeover"):
                self.state["revision"] += 1
                self.state["lease"] = {"id": "lease-mine", "actor": body.get("actor", "actor"),
                    "control_run": "run-1", "expires_at": 9000000000000}
                return await self.reply(route, {"lease_id": "lease-mine", "state": self.state})
            self.state["revision"] += 1
            return await self.reply(route, {"state": self.state})
        if rel == "api/show/meeting-session":
            if method == "GET":
                return await self.reply(route, self.session)
            return await self.reply(route, {"status": "live"}, status=409)
        if rel == "api/show/stage-audio/preset":
            return await self.reply(route, {"prepared": True})
        if rel == "api/templates":
            if method == "GET":
                return await self.reply(route, {"templates": self.templates, "count": len(self.templates)})
            if method == "POST":
                self.template_posts += 1
                if self.template_posts == 1:
                    self.template_post_started.set()
                    await self.template_post_release.wait()
                record = {"id": "0f7c2a4e-8b1d-4c3e-9a2b-6d5e4f3a2b1c",
                          "name": body.get("name", ""),
                          "agenda": body.get("agenda", []), "created_at": "2026-12-24T00:00:00Z"}
                return await self.reply(route, record)
        if rel.startswith("api/templates/"):
            tid = rel.split("/", 2)[2]
            if method == "GET":
                return await self.reply(route, {
                    "id": tid, "name": "测试模板",
                    "agenda": [{"title": PLAN_TITLE, "minutes": 5, "goal": ""}],
                })
            return await self.reply(route, {"id": tid})
        if rel == "api/show/rehearsal-plan":
            return await route.fulfill(json={"plan": None, "version": 0})
        if rel == "api/programme":
            return await self.reply(route, {"voice": "zh_meet_m01", "default_voice": "zh_meet_m01"})
        if rel == "api/avatar":
            return await self.reply(route, {"avatars": [
                {"avatar_id": "tpl_meeting_room_man", "name": "会议室", "renderable": True, "in_use": True}
            ], "procedural_presenters": []})
        if rel == "api/avatar/activate" and method == "POST":
            self.activate_posts += 1
            if self.activate_posts == 1:
                self.activate_started.set()
                await self.activate_release.wait()
            return await self.reply(route, {"avatar_id": "tpl_meeting_room_man"})
        if rel == "api/host/voices":
            return await self.reply(route, {"voices": ["zh_meet_m01"], "default": "zh_meet_m01",
                                            "uploaded_voices": [], "display_names": {}})
        if rel == "api/host/status":
            return await self.reply(route, {"running": False, "brain": {"state": "idle"}})
        if rel == "api/show/preflight":
            return await self.reply(route, {"ok": True, "checks": []})
        if rel == "api/show/audit":
            return await self.reply(route, {"items": []})
        if rel == "api/show/frame":
            return await route.fulfill(status=204)
        if rel.startswith("api/show/decks/"):
            return await route.fulfill(status=404, body="")
        if rel == "api/admin/metrics":
            return await self.reply(route, {})
        if rel in ("api/host/minutes/list", "api/meeting/list"):
            return await self.reply(route, {"items": [], "meetings": [], "count": 0})
        return await self.reply(route, {})


class TemplateAndRestoreTests(ConsoleFixture):
    async def test_live_meeting_locks_templates_and_receive_plan_rejects_replacement(self):
        self.templates = [{"id": TID, "name": "测试模板", "item_count": 1, "duration_minutes": 5}]
        self.state["meeting"] = {"running": True, "state": "discussing", "meeting_key": "M1", "instance_id": "iid"}
        await self.open_console()
        await self.page.wait_for_function(
            "id => !!document.querySelector('#templatePick option[value=\"' + id + '\"]')", arg=TID)
        self.assertTrue(await self.page.locator("#applyTemplate").is_disabled())
        self.assertTrue(await self.page.locator("#copyLastMeeting").is_disabled())
        result = await self.page.evaluate("""() => {
            const before = core.exportPlan(cues);
            const replacement = core.exportPlan([{...cues[0], id: 'meeting-replace', title: '会议中替换'}]);
            let error = '';
            try { receivePlan(replacement, {accepted: true}); } catch (e) { error = e && e.message || String(e); }
            return {before, after: core.exportPlan(cues), error};
        }""")
        self.assertTrue(result["error"])
        self.assertEqual(result["after"], result["before"])
        # Even if the button is force-enabled, copyLastMeeting must early-return without reading or replacing.
        before_reads = [p for m, p in self.api_requests if "rehearsal-plan" in p]
        self.state["program"] = {"scene": "avatar_live", "data": {"rundown_id": "prev-plan"}}
        await self.page.evaluate("document.getElementById('reuseMore').open = true")
        await self.page.evaluate("""() => {
            const b = document.getElementById('copyLastMeeting');
            b.disabled = false;
            b.click();
        }""")
        await self.page.wait_for_timeout(150)
        after_reads = [p for m, p in self.api_requests if "rehearsal-plan" in p]
        self.assertEqual(after_reads, before_reads)
        self.assertEqual(await self.page.locator("dialog.ma-confirm[open]").count(), 0)
        self.assertIn("会议进行中", await self.page.locator("#templateStatus").inner_text())

    async def test_meeting_workspace_key_also_locks_template_buttons(self):
        self.templates = [{"id": TID, "name": "测试模板", "item_count": 1, "duration_minutes": 5}]
        self.session = {"meeting_key": "M1", "version": 1, "rundown_id": "R1", "status": "live",
                        "plan": None, "program": {}}
        await self.open_console()
        await self.page.wait_for_function("() => meetingWorkspaceKey === 'M1'")
        await self.page.wait_for_function(
            "id => !!document.querySelector('#templatePick option[value=\"' + id + '\"]')", arg=TID)
        await self.page.wait_for_timeout(200)
        self.assertTrue(await self.page.locator("#applyTemplate").is_disabled())
        self.assertTrue(await self.page.locator("#copyLastMeeting").is_disabled())
        result = await self.page.evaluate("""() => {
            const before = core.exportPlan(cues);
            const replacement = core.exportPlan([{...cues[0], id: 'workspace-replace', title: '绑定后替换'}]);
            let error = '';
            try { receivePlan(replacement, {accepted: true}); } catch (e) { error = e && e.message || String(e); }
            return {before, after: core.exportPlan(cues), error};
        }""")
        self.assertTrue(result["error"])
        self.assertEqual(result["after"], result["before"])

    async def test_restore_baseline_rechecks_writable_at_click(self):
        await self.open_console()
        await self.page.evaluate("KunyuRehearsal.acquire()")
        await self.page.wait_for_function("() => KunyuRehearsal.status().writable")
        await self.page.evaluate("document.querySelector('[data-open=\"check\"]').click()")
        button = self.page.locator("#diagView button", has_text="一键调音")
        await expect(button).to_be_enabled()
        await self.page.evaluate("KunyuRehearsal.forgetControl()")
        await button.click()
        await self.page.wait_for_timeout(200)
        self.assertEqual(self.activate_posts, 0)
        self.assertIn("接管", await self.page.locator("#message").inner_text())

    async def test_restore_baseline_does_not_run_concurrently(self):
        await self.open_console()
        await self.page.evaluate("KunyuRehearsal.acquire()")
        await self.page.wait_for_function("() => KunyuRehearsal.status().writable")
        await self.page.evaluate("document.querySelector('[data-open=\"check\"]').click()")
        button = self.page.locator("#diagView button", has_text="一键调音")
        await expect(button).to_be_enabled()
        await self.page.evaluate("""() => {
            const b = [...document.querySelectorAll('#diagView button')].find(x => x.textContent === '一键调音');
            b.click(); b.click();
        }""")
        await asyncio.wait_for(self.activate_started.wait(), 3)
        await self.page.wait_for_timeout(150)
        self.assertEqual(self.activate_posts, 1)
        self.activate_release.set()
        await self.page.wait_for_timeout(150)

    async def test_save_template_does_not_run_concurrently(self):
        await self.open_console()
        self.templates = []
        await self.page.evaluate("document.getElementById('reuseMore').open = true")
        await self.page.locator("#templateName").fill("并发模板")
        await self.page.evaluate("""() => {
            const b = document.getElementById('saveTemplate');
            b.click(); b.click();
        }""")
        await asyncio.wait_for(self.template_post_started.wait(), 3)
        await self.page.wait_for_timeout(150)
        self.assertEqual(self.template_posts, 1)
        self.template_post_release.set()
        await self.page.wait_for_timeout(150)

    async def test_stage_link_drops_stale_rundown_id_when_current_plan_is_empty(self):
        await self.open_console()
        await self.page.evaluate("KunyuRehearsal.acquire()")
        await self.page.wait_for_function("() => KunyuRehearsal.status().writable")
        link = self.page.locator("#rbStageOpen")
        await expect(link).to_be_visible()
        await self.page.evaluate("""() => {
            localStorage.removeItem('kunyu.last-rundown.v1');
            const link = document.getElementById('rbStageOpen');
            link.href = './index.html?show_control=1&rundown_id=stale-plan';
            window.__replaced = '';
            window.open = (url, name) => ({
                closed: false, opener: window, focus() {},
                location: {href: 'about:blank', origin: location.origin, pathname: '/kunyu/index.html',
                           replace(href) { window.__replaced = href; }},
                document: {body: {childElementCount: 0}},
            });
        }""")
        await link.click()
        replaced = await self.page.evaluate("() => window.__replaced")
        self.assertTrue(replaced.endswith("index.html") or "/kunyu/index.html" in replaced, replaced)
        self.assertNotIn("rundown_id=stale-plan", replaced)
        self.assertNotIn("rundown_id=", replaced)


class ConsolePathsStatic(unittest.TestCase):
    def test_console_rehearsal_and_next_use_relative_api_paths(self):
        for rel in ("web/assets/js/console-rehearsal.js", "web/console-next.html"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            found = re.findall(r"""["'`]/api/""", text)
            self.assertEqual(found, [], f"{rel} still mixes root-absolute /api paths")


if __name__ == "__main__":
    unittest.main()
