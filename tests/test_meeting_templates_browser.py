"""#338 会议模板与复用：真实 Chromium（390/1440）+ 真实 aiohttp 路由/存储。

流程证据：
1. 编导台「另存为模板」→ 彩排台下拉出现「我的模板」（环节数/总时长）→
   用模板新建，逐项标题/时长/要点一致；
2. 「沿用上一场」只复制环节/时长/要点，不带上一场待办/结论；
3. 空 agenda 允许但页面空态；无令牌、name>60、41 项、>64KB 均被拒。
"""
import asyncio
import json
import mimetypes
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import unquote, urlsplit

from aiohttp import web

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server import template_store  # noqa: E402
from server.auth_middleware import control_auth_middleware  # noqa: E402
from server.template_routes import setup_template_routes  # noqa: E402

try:
    from playwright.sync_api import sync_playwright, expect
except ImportError:  # pragma: no cover
    sync_playwright = None

WEB = REPO_ROOT / "web"
TOKEN = "tpl-browser-token"
PREV_RUNDOWN = "prev-plan-20261214"
# 上一场节目单刻意带上台词、待办、结论字段：沿用只允许拿标题/时长/要点。
PREV_PLAN = {
    "schema": "kunyu-kickoff-plan/1",
    "cues": [
        {"id": "prev-1", "title": "上届开场", "minutes": 5, "kind": "fixed",
         "topic": "回顾上次会议", "content": "上一场台词：欢迎回来",
         "backup": "上一场备用串词", "question": "上一场问题",
         "backupQuestion": "上一场备用问题", "owner": "张三",
         "actions": ["上一场待办A"], "conclusion": "上一场结论A"},
        {"id": "prev-2", "title": "上届议题", "minutes": 30, "kind": "human",
         "topic": "确认两项决策", "content": "上一场议题台词",
         "actions": ["上一场待办B"], "conclusion": "上一场结论B"},
        {"id": "prev-3", "title": "上届问答", "minutes": 7, "kind": "qa",
         "topic": "收集问题", "question": "上一场问答", "content": "上一场问答串词"},
    ],
}


class TemplateServer:
    """在后台线程跑真实 aiohttp：模板 API + 原有彩排 GET + 静态页面。"""

    def __init__(self, root: Path):
        self.root = root
        self.loop = asyncio.new_event_loop()
        self.started = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.port = 0
        self.runner = None
        self.store = template_store.TemplateStore(root)

    def start(self):
        self.thread.start()
        if not self.started.wait(15):
            raise RuntimeError("模板测试服务器启动超时")

    def _run(self):
        asyncio.set_event_loop(self.loop)

        async def rehearsal_plan(request):
            rundown = request.query.get("rundown_id", "")
            if rundown != PREV_RUNDOWN:
                return web.json_response({"plan": None, "version": 0})
            return web.json_response({
                "plan": {"rundown_id": rundown, "meeting_key": "", "version": 7,
                         "updated_at": "2026-12-14T02:00:00Z", "plan": PREV_PLAN,
                         "actions": [{"text": "上一场待办A"}],
                         "conclusions": ["上一场结论A"]},
                "version": 7,
            })

        async def api_stub(request):
            return web.json_response({"code": 0, "data": {}})

        async def static_file(request):
            rel = unquote(request.match_info.get("tail", ""))
            base = WEB.resolve()
            target = (base / rel).resolve()
            if target == base or (base not in target.parents) or not target.is_file():
                raise web.HTTPNotFound()
            content_type, _ = mimetypes.guess_type(target.name)
            return web.FileResponse(target, headers={"Content-Type": content_type}
                                    if content_type else None)

        app = web.Application()
        app.middlewares.append(control_auth_middleware)
        setup_template_routes(app, self.store)
        app.router.add_get("/api/show/rehearsal-plan", rehearsal_plan)
        app.router.add_route("*", "/api/{tail:.*}", api_stub)
        app.router.add_get("/{tail:.*}", static_file)
        self.runner = web.AppRunner(app, access_log=None)
        self.loop.run_until_complete(self.runner.setup())
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        self.loop.run_until_complete(site.start())
        self.port = site._server.sockets[0].getsockname()[1]  # noqa: SLF001
        self.started.set()
        self.loop.run_forever()

    def stop(self):
        if self.runner is None:
            return

        async def cleanup():
            await self.runner.cleanup()

        future = asyncio.run_coroutine_threadsafe(cleanup(), self.loop)
        future.result(10)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)


@unittest.skipIf(sync_playwright is None, "Playwright is required")
class MeetingTemplatesBrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name) / "templates"
        cls.env = mock.patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": TOKEN}, clear=False)
        cls.env.start()
        cls.server = TemplateServer(cls.root)
        cls.server.start()
        cls.pw = sync_playwright().start()
        executable = os.environ.get("KUNYU_TEST_CHROMIUM")
        options = {"executable_path": executable} if executable else {}
        cls.browser = cls.pw.chromium.launch(args=["--no-sandbox"], **options)
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.addClassCleanup(cls.env.stop)
        cls.addClassCleanup(cls.server.stop)
        cls.addClassCleanup(cls.pw.stop)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        for path in self.root.glob("*.json") if self.root.exists() else []:
            path.unlink()
        self.contexts = []
        self.console_errors = []

    def tearDown(self):
        for context in self.contexts:
            context.close()
        self.assertEqual(self.console_errors, [])

    def page(self, width, path, token=True):
        context = self.browser.new_context(viewport={"width": width, "height": 900})
        self.contexts.append(context)
        page = context.new_page()
        page.on("pageerror", lambda error: self.console_errors.append(str(error)))
        url = f"http://127.0.0.1:{self.server.port}/{path}"
        if token:
            url += "?token=" + TOKEN
        page.goto(url)
        return page

    def store_items(self):
        return self.server.store.list()

    def newest_id(self, before):
        return (set(item["id"] for item in self.store_items()) - before).pop()


    def open_template_bar(self, page):
        # #702 起手机档把「模板与沿用」默认收成标题；这里按用户路径展开再操作。
        if not page.locator("#reuseMore").evaluate("el => el.open"):
            page.locator("#reuseMore summary").click()
        expect(page.locator("#templateName")).to_be_visible()

    def test_save_template_then_create_meeting_from_dropdown(self):
        for width in (390, 1440):
            with self.subTest(width=width):
                # 每个宽度都从空模板库开始，免得上一个宽度的同名模板触发 #730 覆盖确认。
                for path in self.root.glob("*.json"):
                    path.unlink()
                page = self.page(width, "console-next.html")
                before = set(item["id"] for item in self.store_items())
                self.open_template_bar(page)
                page.locator("#templateName").fill("季度经营复盘")
                page.locator("#saveTemplate").click()
                expect(page.locator("#templateStatus")).to_contain_text("已保存为模板")
                expect(page.locator("#templateStatus")).to_contain_text("12 环节 / 180 分钟")
                template_id = self.newest_id(before)
                record = self.server.store.get(template_id)
                self.assertEqual(len(record["agenda"]), 12)
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), width)

                desk = self.page(width, "kickoff.html")
                group = desk.locator('#template-select optgroup[label="我的模板"]')
                expect(group).to_have_count(1)
                option = group.locator('option[value="' + template_id + '"]')
                expect(option).to_have_count(1)
                expect(option).to_have_text("季度经营复盘 · 12 环节 / 180 分钟")

                desk.locator("#mode-edit").click()
                desk.locator("#template-select").select_option(template_id)
                desk.locator("#template-apply").click()
                desk.locator("dialog.ma-confirm[open] [data-a=yes]").click()
                expect(desk.locator("#total-duration")).to_have_text("180 分钟")
                expect(desk.locator('[data-cue-id]')).to_have_count(12)
                for index, item in enumerate(record["agenda"], start=1):
                    desk.locator(f'[data-cue-id="tpl-{index}"]').click()
                    expect(desk.locator("#edit-title")).to_have_value(item["title"])
                    expect(desk.locator("#edit-minutes")).to_have_value(str(item["minutes"]))
                    expect(desk.locator("#edit-topic")).to_have_value(item["goal"])
                expect(desk.locator('#template-select optgroup[label="最近使用"]')).to_have_count(1)
                self.assertLessEqual(desk.evaluate("document.documentElement.scrollWidth"), width)

    def test_copy_last_meeting_keeps_only_structure(self):
        for width in (390, 1440):
            with self.subTest(width=width):
                page = self.page(width, "console-next.html")
                page.evaluate("localStorage.setItem('kunyu.last-rundown.v1', %s)" % json.dumps(PREV_RUNDOWN))
                self.open_template_bar(page)
                page.locator("#copyLastMeeting").click()
                page.locator("dialog.ma-confirm[open] [data-a=yes]").click()
                expect(page.locator("#rundownSummary")).to_contain_text("本场节目单 · 3 项 / 42 分钟")

                copied = page.evaluate(
                    "() => JSON.parse(core.exportPlan(cues)).cues.map(cue => ({"
                    "title: cue.title, minutes: cue.minutes, topic: cue.topic, kind: cue.kind,"
                    "content: cue.content, backup: cue.backup, question: cue.question,"
                    "backupQuestion: cue.backupQuestion}))")
                self.assertEqual([item["title"] for item in copied],
                                 [cue["title"] for cue in PREV_PLAN["cues"]])
                self.assertEqual([item["minutes"] for item in copied],
                                 [cue["minutes"] for cue in PREV_PLAN["cues"]])
                self.assertEqual([item["topic"] for item in copied],
                                 [cue["topic"] for cue in PREV_PLAN["cues"]])
                self.assertEqual([item["kind"] for item in copied],
                                 [cue["kind"] for cue in PREV_PLAN["cues"]])
                for item in copied:
                    self.assertEqual((item["content"], item["backup"], item["question"],
                                      item["backupQuestion"]), ("", "", "", ""))
                body = page.locator("body").inner_text()
                for secret in ("上一场待办A", "上一场待办B", "上一场结论A", "上一场结论B",
                               "上一场台词", "上一场问答"):
                    self.assertNotIn(secret, body)
                expect(page.locator("#templateStatus")).to_contain_text("待办与结论未复制")
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), width)


    def test_duplicate_save_asks_then_overwrite_or_rename_and_delete(self):
        for width in (390, 1440):
            with self.subTest(width=width):
                page = self.page(width, "console-next.html")
                self.open_template_bar(page)
                name = "季度经营复盘"
                page.locator("#templateName").fill(name)
                page.locator("#saveTemplate").click()
                expect(page.locator("#templateStatus")).to_contain_text("已保存为模板")
                first = self.store_items()[0]
                expect(page.locator('#templatePick option[value="' + first["id"] + '"]')).to_have_count(1)

                # 同名再存：先问「覆盖 / 改名」，选择改名时不得新增第二份。
                page.locator("#saveTemplate").click()
                dialog = page.locator("dialog.ma-confirm[open]")
                expect(dialog).to_contain_text("已有同名模板「" + name + "」")
                expect(dialog).to_contain_text("覆盖同名模板")
                dialog.locator("[data-a=no]").click()
                expect(page.locator("#templateStatus")).to_contain_text("名字重复")
                self.assertEqual(len(self.store_items()), 1)
                self.assertEqual(page.locator("#templatePick").input_value(), first["id"])
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), width)

                # 选择覆盖：仍是同一份记录，内容换成当前节目单，不产生同名副本。
                page.evaluate("() => { cues[0].title = '改后开场'; }")
                page.locator("#saveTemplate").click()
                dialog = page.locator("dialog.ma-confirm[open]")
                dialog.locator("[data-a=yes]").click()
                expect(page.locator("#templateStatus")).to_contain_text("已覆盖模板")
                items = self.store_items()
                self.assertEqual(len(items), 1)
                record = self.server.store.get(first["id"])
                self.assertEqual(record["created_at"], first["created_at"])
                self.assertEqual(record["agenda"][0]["title"], "改后开场")

                # 删除要确认；取消保留，确认后从下拉与磁盘一起消失。
                page.locator("#deleteTemplate").click()
                dialog = page.locator("dialog.ma-confirm[open]")
                expect(dialog).to_contain_text("删除模板「" + name + "」")
                dialog.locator("[data-a=no]").click()
                expect(page.locator("#templateStatus")).to_contain_text("已保留模板")
                self.assertEqual(len(self.store_items()), 1)

                page.locator("#deleteTemplate").click()
                page.locator("dialog.ma-confirm[open] [data-a=yes]").click()
                expect(page.locator("#templateStatus")).to_contain_text("已删除模板")
                expect(page.locator("#templatePick option[value=\"" + first["id"] + "\"]")).to_have_count(0)
                self.assertEqual(self.store_items(), [])
                page.reload()
                expect(page.locator("#templatePick")).to_be_disabled()
                expect(page.locator("#deleteTemplate")).to_be_disabled()
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), width)

    def test_template_5xx_is_plain_and_retries_once(self):
        # #743：5xx 不把 HTTP 码端给编导；中性文案，2 秒后自动重试一次，模板条宽度不动。
        for width in (1440, 390):
            with self.subTest(width=width):
                page = self.page(width, "console-next.html")
                self.open_template_bar(page)
                posts = {"n": 0}

                def serve(route):
                    request = route.request
                    if request.method == "POST":
                        posts["n"] += 1
                        if posts["n"] == 1:
                            route.fulfill(status=502, content_type="text/html", body="<html>bad gateway</html>")
                            return
                        route.fulfill(json={"code": 0, "data": {
                            "id": "0f7c2a4e-8b1d-4c3e-9a2b-6d5e4f3a2b1c", "name": "季度经营复盘",
                            "agenda": [{"title": "开场", "minutes": 5, "goal": ""}],
                            "created_at": "2026-12-20T00:00:00Z"}})
                        return
                    route.fulfill(json={"code": 0, "data": {"templates": [], "count": 0}})

                page.route("**/api/templates**", serve)
                before = page.locator("#reuseMore").bounding_box()["width"]
                page.locator("#templateName").fill("季度经营复盘")
                page.locator("#saveTemplate").click()
                status = page.locator("#templateStatus")
                expect(status).to_contain_text("模板库暂时没有响应")
                self.assertEqual(status.get_attribute("data-tone"), "")
                text = status.inner_text()
                self.assertNotIn("HTTP", text)
                self.assertNotIn("502", text)
                expect(status).to_contain_text("已保存为模板", timeout=6000)
                self.assertEqual(posts["n"], 2)
                self.assertLessEqual(abs(page.locator("#reuseMore").bounding_box()["width"] - before), 1)

    def test_template_5xx_offers_retry_without_growing_the_bar(self):
        # #743：一直失败时留一个 44px 的「重试」，文案中性，宽度不变。
        for width in (1440, 390):
            with self.subTest(width=width):
                page = self.page(width, "console-next.html")
                self.open_template_bar(page)

                def serve(route):
                    if route.request.method == "POST":
                        route.fulfill(status=500, content_type="text/html", body="<html>oops</html>")
                        return
                    route.fulfill(json={"code": 0, "data": {"templates": [], "count": 0}})

                page.route("**/api/templates**", serve)
                before = page.locator("#reuseMore").bounding_box()["width"]
                page.locator("#templateName").fill("季度经营复盘")
                page.locator("#saveTemplate").click()
                status = page.locator("#templateStatus")
                expect(status).to_contain_text("模板库暂时没有响应")
                retry = page.locator("#templateRetry")
                expect(retry).to_be_visible(timeout=6000)
                self.assertEqual(status.get_attribute("data-tone"), "")
                text = status.inner_text()
                self.assertNotIn("HTTP", text)
                self.assertNotIn("500", text)
                box = retry.bounding_box()
                self.assertGreaterEqual(box["width"], 44)
                self.assertGreaterEqual(box["height"], 44)
                retry.click()
                expect(status).to_contain_text("模板库暂时没有响应")
                expect(retry).to_be_visible()
                self.assertLessEqual(abs(page.locator("#reuseMore").bounding_box()["width"] - before), 1)

    def test_duplicate_names_are_disambiguated_in_dropdown(self):
        page = self.page(1440, "console-next.html")
        headers = {"Content-Type": "application/json", "X-Control-Token": TOKEN}

        def post(agenda):
            return page.evaluate(
                """async ({headers, agenda}) => {
                    const response = await fetch('/api/templates', {
                      method: 'POST', headers,
                      body: JSON.stringify({name: '同名模板', agenda})
                    });
                    return (await response.json()).data;
                }""",
                {"headers": headers, "agenda": agenda})

        first = post([{"title": "第一份", "minutes": 5, "goal": ""}])
        second = post([{"title": "第二份", "minutes": 8, "goal": ""}, {"title": "收尾", "minutes": 2, "goal": ""}])
        # 连环节摘要也一样的第三份：标签仍要靠日期/编号彼此不同，不能出现两个一样的选项。
        third = post([{"title": "第一份", "minutes": 5, "goal": ""}])
        page.reload()
        labels = page.locator("#templatePick option").all_inner_texts()
        self.assertEqual(len(labels), 3)
        self.assertEqual(len(set(labels)), 3, labels)
        for label in labels:
            self.assertTrue(label.startswith("同名模板 · "), label)
        expect(page.locator('#templatePick option[value="' + first["id"] + '"]')).to_have_count(1)
        expect(page.locator('#templatePick option[value="' + second["id"] + '"]')).to_have_count(1)
        expect(page.locator('#templatePick option[value="' + third["id"] + '"]')).to_have_count(1)

    def test_reverse_cases_empty_agenda_limits_and_no_token(self):
        page = self.page(1440, "kickoff.html")
        headers = {"Content-Type": "application/json", "X-Control-Token": TOKEN}

        def post(payload):
            return page.evaluate(
                """async ({headers, payload}) => {
                    const response = await fetch('/api/templates', {
                      method: 'POST', headers, body: JSON.stringify(payload)
                    });
                    return {status: response.status, body: await response.json()};
                }""",
                {"headers": headers, "payload": payload})

        empty = post({"name": "空模板", "agenda": []})
        self.assertEqual(empty["status"], 200)
        page.reload()
        expect(page.locator('#template-select option[value="' + empty["body"]["data"]["id"] + '"]')).to_have_text(
            "空模板 · 0 环节 / 0 分钟")

        too_long = post({"name": "字" * 61, "agenda": []})
        self.assertEqual(too_long["status"], 400)
        too_many = post({"name": "超量", "agenda": [
            {"title": f"环节 {index}", "minutes": 5, "goal": ""} for index in range(41)]})
        self.assertEqual(too_many["status"], 400)
        big = post({"name": "过大", "agenda": [{"title": "a", "minutes": 5, "goal": "字" * 70000}]})
        self.assertEqual(big["status"], 400)

        page.locator("#mode-edit").click()
        page.locator("#template-select").select_option(empty["body"]["data"]["id"])
        page.locator("#template-apply").click()
        expect(page.locator("#notice")).to_contain_text("还没有环节")
        expect(page.locator("#total-duration")).to_have_text("180 分钟")

        anonymous = self.page(390, "kickoff.html", token=False)
        expect(anonymous.locator("#notice")).to_contain_text("我的模板需要控制令牌")
        expect(anonymous.locator('#template-select optgroup[label="内置示例"] option')).to_have_count(4)


if __name__ == "__main__":
    unittest.main()
