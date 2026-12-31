"""#326 前端半截：纪要页待办执行表 + CSV/Markdown + 只读分享页。

真浏览器（Chromium）+ 本机 aiohttp 假外壳 + 临时 SQLite：
- `/api/host/minutes/actions` 走 `server.minutes_actions_routes` 真实现，
  所以 PATCH 是真的落库、GET/CSV 是真的读库；
- `/api/host/minutes` 与 `/api/public/minutes/<token>` 真读同一临时库的
  Markdown（后端 PATCH 会重写它），分享页刷新后能看到新值；
- 只起 127.0.0.1 临时端口，不连 8010/生产库。
"""
import asyncio
import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

try:
    from aiohttp import web
    from playwright.async_api import async_playwright, expect
except Exception as exc:  # pragma: no cover - 缺依赖时整模块跳过
    web = None
    async_playwright = expect = None

from host.minutes import summarizer
from host.minutes.store import (
    close_meeting, connect, lookup_markdown, touch_meeting,
)

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"

KEY = "20261215-090000-000001-structured"
MID = "host-weekly-326"
EMPTY_KEY = "20261215-100000-000002-structured"
EMPTY_MID = "host-empty-326"
GHOST_KEY = "20261215-110000-000003-structured"
GHOST_MID = "ghost-key-326"
GHOST_LIST_ID = "ghost-meeting-not-in-db"

MAIN_DOC = f"{KEY}.md"
EMPTY_DOC = f"{EMPTY_KEY}.md"
GHOST_DOC = f"{GHOST_KEY}.md"
SHARE_TOKEN = "share-326-token"

A_TEXT = "权限联调验收（周三前完成）"
B_TEXT = "预算负责人确认"
GHOST_TEXT = "幽灵会议的动作"

MEETING = {
    "title": "产品联调周会",
    "started_at": "2026-12-15T09:00:00+08:00",
    "ended_at": "2026-12-15T10:00:00+08:00",
    "host": "李雷",
}


def _item(item_id, text, kind="action", owner="待确认", due="", due_iso="",
          due_unparsed=False, status="open", evidence=None):
    return {
        "id": item_id,
        "type": kind,
        "text": text,
        "owner": owner,
        "due": due,
        "due_iso": due_iso,
        "due_unparsed": due_unparsed,
        "status": status,
        "agenda_index": 0,
        "agenda_title": "项目进展",
        "evidence": evidence or [],
        "dedup_key": f"{kind}|{owner}|{text}",
        "conflicts_with": [],
    }


def _doc(items, meeting_id=MID, generated="2026-12-15T10:00:05"):
    return {
        "version": 1,
        "meeting_id": meeting_id,
        "generated_at": generated,
        "meeting": {"title": "周会"},
        "agenda": [{"index": 0, "title": "项目进展"}],
        "items": items,
        "summaries": [],
        "counts": {"action": sum(1 for x in items if x["type"] == "action")},
        "turns": 0,
        "llm": {"calls": 0, "failures": 0, "budget_skipped": 0, "enabled": False},
        "fallback": False,
        "session_dir": "/tmp/session",
    }


def _markdown(doc):
    return summarizer.render_minutes(
        doc["meeting"], doc["agenda"], doc["items"], {}, {
            "structured": "ok", "turns": 0, "mode": "local",
            "llm_calls": 0, "llm_failures": 0,
        })


def _seed(db_path, key, meeting_id, items, doc_name, generated,
          started="2026-12-15T09:00:00", ended="2026-12-15T10:00:00"):
    doc = _doc(items, meeting_id, generated)
    touch_meeting(key, meeting_id, [{"title": "项目进展"}], "live", started,
                  str(db_path), f"/tmp/{key}")
    close_meeting(key, ended, title="周会", db_path=str(db_path))
    conn = connect(str(db_path))
    try:
        conn.execute(
            "INSERT INTO minutes_docs (meeting_key, doc_json, markdown, md_name, generated_at) "
            "VALUES (?,?,?,?,?) ON CONFLICT(meeting_key) DO UPDATE SET "
            "doc_json=excluded.doc_json, markdown=excluded.markdown, "
            "md_name=excluded.md_name, generated_at=excluded.generated_at",
            (key, json.dumps(doc, ensure_ascii=False), _markdown(doc),
             doc_name, generated),
        )
    finally:
        conn.close()
    return doc


def _baseline_doc(db_path, key, doc):
    conn = connect(str(db_path))
    try:
        conn.execute(
            "UPDATE minutes_docs SET doc_json=?, markdown=? WHERE meeting_key=?",
            (json.dumps(doc, ensure_ascii=False), _markdown(doc), key),
        )
    finally:
        conn.close()


@unittest.skipIf(web is None or async_playwright is None, "aiohttp/playwright 未安装")
class MinutesActionsBrowserTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "meetings.db")
        self.main_doc = _seed(
            self.db_path, KEY, MID,
            [_item("it_action_a", A_TEXT),
             _item("it_action_b", B_TEXT, due="周三", due_unparsed=True),
             _item("it_decision_1", "确认权限联调和审计一起验收", kind="decision")],
            MAIN_DOC, "2026-12-15T10:00:05")
        empty_items = [_item("it_decision_2", "只形成结论，没有待办", kind="decision")]
        self.empty_doc = _seed(
            self.db_path, EMPTY_KEY, EMPTY_MID, empty_items,
            EMPTY_DOC, "2026-12-15T10:10:05",
            started="2026-12-15T10:00:00", ended="2026-12-15T10:10:00")
        self.ghost_doc = _seed(
            self.db_path, GHOST_KEY, GHOST_MID,
            [_item("it_action_ghost", GHOST_TEXT)],
            GHOST_DOC, "2026-12-15T11:00:05",
            started="2026-12-15T10:45:00", ended="2026-12-15T11:00:00")
        _baseline_doc(self.db_path, KEY, self.main_doc)
        _baseline_doc(self.db_path, EMPTY_KEY, self.empty_doc)
        _baseline_doc(self.db_path, GHOST_KEY, self.ghost_doc)

        self.items = [
            self._list_item(MAIN_DOC, MID, "2026-12-15T10:00:05", latest=True),
            self._list_item(EMPTY_DOC, EMPTY_MID, "2026-12-15T10:10:05"),
            # 纪要文件能按 md_name 读出来，但 meeting_id 在库里不存在：
            # 真 GET /actions 会 404，验证前端不把它当崩溃。
            self._list_item(GHOST_DOC, GHOST_LIST_ID, "2026-12-15T11:00:05"),
        ]
        self.items[0]["meeting_key"] = KEY
        self.items[1]["meeting_key"] = EMPTY_KEY

        self.runner = web.AppRunner(self._build_app())
        await self.runner.setup()
        self.site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await self.site.start()
        self.addAsyncCleanup(self.runner.cleanup)
        sock = self.site._server.sockets[0]
        self.base = "http://127.0.0.1:%d" % sock.getsockname()[1]

        self.pw = await async_playwright().start()
        self.addAsyncCleanup(self.pw.stop)
        options = {}
        executable = os.getenv("KUNYU_TEST_CHROMIUM") or os.getenv("CHROMIUM_BIN")
        if executable:
            options["executable_path"] = executable
        self.browser = await self.pw.chromium.launch(headless=True, **options)
        self.addAsyncCleanup(self.browser.close)
        self.context = await self.browser.new_context(
            viewport={"width": 1440, "height": 900}, accept_downloads=True)
        await self.context.grant_permissions(
            ["clipboard-read", "clipboard-write"], origin=self.base)
        self.addAsyncCleanup(self.context.close)
        self.page = await self.context.new_page()
        self.page.set_default_timeout(10000)
        self.errors = []
        self.requests = []
        self.page.on("pageerror", lambda err: self.errors.append(str(err)))
        self.page.on("request", lambda req: self.requests.append((req.method, req.url)))

    async def asyncTearDown(self):
        self.tmp.cleanup()

    def _list_item(self, file_name, meeting_id, stamp, latest=False):
        when = datetime.fromisoformat(stamp)
        return {
            "meeting_id": meeting_id, "title": "周会", "status": "closed",
            "file": file_name, "mtime": when.timestamp(),
            "time": when.strftime("%m-%d %H:%M"), "date": when.strftime("%Y-%m-%d"),
            "clock": when.strftime("%H:%M"), "size": 1000, "duration_s": 3600,
            "agenda": ["项目进展"], "latest": latest,
        }

    def _build_app(self):
        app = web.Application()

        async def minutes_list(request):
            return web.json_response({"code": 0, "data": {"dir": self.tmp.name, "items": self.items}})

        async def minutes_doc(request):
            file_name = request.query.get("file")
            text = await asyncio.to_thread(
                lookup_markdown, md_name=file_name, db_path=self.db_path)
            if not text:
                return web.json_response(
                    {"code": "invalid", "message": "minutes not ready"}, status=404)
            return web.Response(text=text, content_type="text/markdown",
                                headers={"Cache-Control": "no-store"})

        async def speaker_labels(request):
            return web.json_response({"code": 0, "data": [
                {"meeting_id": MID, "turn_id": "t1", "speaker": {"name": "张伟"}},
                {"meeting_id": MID, "turn_id": "t2", "speaker": {"name": "李雷"}},
                {"meeting_id": MID, "turn_id": "t3", "speaker": {"name": "王芳"}},
            ]})

        async def public_minutes(request):
            token = request.match_info["token"]
            if token != SHARE_TOKEN:
                return web.json_response(
                    {"ok": False, "error": {"code": "invalid_token"}}, status=401)
            text = await asyncio.to_thread(
                lookup_markdown, meeting_id=MID, db_path=self.db_path)
            if not text:
                return web.json_response(
                    {"ok": False, "error": {"code": "minutes_not_found"}}, status=404)
            return web.json_response(
                {"ok": True, "data": {"meeting": dict(MEETING), "markdown": text}})

        async def status(request):
            return web.json_response({"code": 0, "data": {"running": False}})

        async def show_state(request):
            return web.json_response({"code": 0, "data": {
                "revision": 0, "meeting": {"running": False}, "lease": None}})

        async def static(request):
            rel = request.match_info["path"]
            target = (WEB / rel).resolve()
            if not str(target).startswith(str(WEB.resolve())) or not target.is_file():
                return web.Response(status=404)
            return web.FileResponse(target)

        from server.minutes_actions_routes import setup_minutes_actions_routes
        app.router.add_get("/api/host/minutes/list", minutes_list)
        app.router.add_get("/api/host/minutes", minutes_doc)
        app.router.add_get("/api/host/speaker-labels", speaker_labels)
        app.router.add_get("/api/host/status", status)
        app.router.add_get("/api/show/state", show_state)
        app.router.add_get("/api/public/minutes/{token}", public_minutes)
        setup_minutes_actions_routes(app, db_path=self.db_path)
        app.router.add_get("/{path:.*}", static)
        return app

    async def open_minutes(self, doc_name=MAIN_DOC, viewport=None):
        if viewport:
            await self.page.set_viewport_size(viewport)
        await self.page.goto(self.base + "/minutes.html?file=" + quote(doc_name))
        await expect(self.page.locator("#paperBody .md-doc")).to_be_visible()

    async def wait_actions_table(self):
        await expect(self.page.locator("#actionsPanel")).to_be_visible()
        await expect(self.page.locator("#actionsBody .act-table")).to_be_visible()

    def row(self, index):
        return self.page.locator('tr[data-index="%d"]' % index)

    async def api_actions(self):
        response = await self.page.request.get(
            self.base + "/api/host/minutes/actions?meeting_id=" + quote(MID))
        self.assertTrue(response.ok)
        return (await response.json())["data"]["actions"]

    async def patch_api(self, item_id, **fields):
        payload = {"meeting_id": MID, "meeting_key": KEY, "item_id": item_id, **fields}
        response = await self.page.request.patch(
            self.base + "/api/host/minutes/actions", data=payload)
        self.assertTrue(response.ok)
        return response

    async def test_owner_due_status_persist_after_reload(self):
        await self.open_minutes()
        await self.wait_actions_table()
        options = await self.row(0).locator("select.act-select").locator("option").all_inner_texts()
        for name in ("张伟", "李雷", "王芳"):
            self.assertIn(name, options, "负责人下拉必须来自本场发言人")

        await self.row(0).locator("select.act-select").select_option("张伟")
        await expect(self.row(0).locator(".act-save")).to_have_text("已保存")
        await self.row(0).locator("input.act-date").fill("2026-12-20")
        await expect(self.row(0).locator(".act-save")).to_have_text("已保存")
        await self.row(0).locator('input[type="checkbox"]').check()
        await expect(self.row(0).locator(".act-save")).to_have_text("已保存")
        await self.row(1).locator(".act-block").click()
        await expect(self.row(1).locator(".act-block")).to_have_attribute("aria-pressed", "true")
        await expect(self.row(1).locator(".act-save")).to_have_text("已保存")

        # 表格接管待办后，正文里不再重复一套只读卡片。
        self.assertEqual(await self.page.locator("#paperBody .md-todos").count(), 0)

        await self.page.reload()
        await self.wait_actions_table()
        await expect(self.row(0).locator("select.act-select")).to_have_value("张伟")
        await expect(self.row(0).locator("input.act-date")).to_have_value("2026-12-20")
        self.assertTrue(await self.row(0).locator('input[type="checkbox"]').is_checked())
        await expect(self.row(1).locator(".act-block")).to_have_attribute("aria-pressed", "true")
        actions = await self.api_actions()
        self.assertEqual(actions[0]["status"], "done")
        self.assertEqual(actions[0]["owner"], "张伟")
        self.assertEqual(actions[0]["due"], "2026-12-20")
        self.assertEqual(actions[1]["status"], "blocked")
        self.assertEqual(self.errors, [])

    async def test_csv_download_has_header_and_patched_row(self):
        await self.patch_api("it_action_a", owner="张伟", due="2026-12-20", status="done")
        await self.open_minutes()
        async with self.page.expect_download() as download_info:
            await self.page.locator("#actionsCsv").click()
        download = await download_info.value
        self.assertIn(MID, download.suggested_filename)
        path = await download.path()
        raw = Path(path).read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "CSV 需要 BOM")
        text = raw.decode("utf-8-sig")
        self.assertIn("\r\n", text, "CSV 行必须以 CRLF 结束")
        lines = text.split("\r\n")
        self.assertEqual(lines[0], "序号,待办,负责人,截止,状态")
        self.assertIn(A_TEXT, lines[1])
        self.assertIn("张伟", lines[1])
        self.assertIn("2026-12-20", lines[1])
        self.assertIn("已完成", lines[1])
        self.assertIn(B_TEXT, lines[2])
        self.assertEqual(self.errors, [])

    async def test_copy_as_markdown_checkbox_list_uses_clipboard(self):
        await self.patch_api("it_action_a", owner="张伟", due="2026-12-20", status="done")
        await self.patch_api("it_action_b", owner="李雷", status="blocked")
        await self.open_minutes()
        await self.wait_actions_table()
        await self.page.locator("#actionsCopy").click()
        await expect(self.page.locator("#copyToast")).to_contain_text("已复制待办清单")
        copied = await self.page.evaluate("() => navigator.clipboard.readText()")
        self.assertEqual(copied.splitlines(), [
            f"- [x] {A_TEXT}｜负责人：张伟｜截止：2026-12-20",
            f"- [ ] {B_TEXT}｜负责人：李雷｜截止：周三｜状态：阻塞",
        ])
        self.assertEqual(self.errors, [])

    async def test_empty_actions_explains_and_exports_header_only(self):
        await self.open_minutes(EMPTY_DOC)
        await expect(self.page.locator("#actionsPanel")).to_be_visible()
        await expect(self.page.locator("#actionsBody")).to_contain_text("本场没有识别到待办")
        await expect(self.page.locator("#actionsCopy")).to_be_disabled()
        self.assertEqual(await self.page.locator("#paperBody .md-todos").count(), 0)
        async with self.page.expect_download() as download_info:
            await self.page.locator("#actionsCsv").click()
        download = await download_info.value
        text = Path(await download.path()).read_bytes().decode("utf-8-sig")
        self.assertEqual(text, "序号,待办,负责人,截止,状态\r\n")
        self.assertEqual(self.errors, [])

    async def test_actions_404_keeps_document_readable(self):
        await self.open_minutes(GHOST_DOC)
        await expect(self.page.locator("#actionsPanel")).to_be_visible()
        await expect(self.page.locator("#actionsBody")).to_contain_text("接口返回 404")
        await expect(self.page.locator("#actionsCopy")).to_be_disabled()
        await expect(self.page.locator("#actionsCsv")).to_have_attribute("aria-disabled", "true")
        # 待办不可用时仍保留正文里的只读待办，避免信息直接消失。
        self.assertGreater(await self.page.locator("#paperBody .md-todos").count(), 0)
        self.assertEqual(self.errors, [])

    async def test_actions_500_shows_retry_and_recovers(self):
        async def fail_once(route):
            if route.request.method == "GET":
                await route.fulfill(
                    status=500, content_type="application/json",
                    body=json.dumps({"code": "internal", "message": "读取待办失败"}))
            else:
                await route.continue_()

        await self.page.route("**/api/host/minutes/actions**", fail_once)
        await self.open_minutes()
        await expect(self.page.locator("#actionsBody")).to_contain_text("读取待办失败")
        await expect(self.page.get_by_role("button", name="重试", exact=True)).to_be_visible()
        await self.page.unroute("**/api/host/minutes/actions**")
        await self.page.get_by_role("button", name="重试", exact=True).click()
        await self.wait_actions_table()
        self.assertEqual(self.errors, [])

    async def test_patch_400_shows_error_and_keeps_old_state(self):
        async def reject_patch(route):
            if route.request.method == "PATCH":
                await route.fulfill(
                    status=400, content_type="application/json",
                    body=json.dumps({"code": "invalid", "message": "due 不是有效日期"}))
            else:
                await route.continue_()

        await self.page.route("**/api/host/minutes/actions**", reject_patch)
        await self.open_minutes()
        await self.wait_actions_table()
        await self.row(0).locator('input[type="checkbox"]').check()
        await expect(self.row(0).locator(".act-save")).to_contain_text("due 不是有效日期")
        self.assertFalse(await self.row(0).locator('input[type="checkbox"]').is_checked(),
                         "保存失败不能留下乐观勾选")
        await self.page.unroute("**/api/host/minutes/actions**")
        await self.page.reload()
        await self.wait_actions_table()
        self.assertFalse(await self.row(0).locator('input[type="checkbox"]').is_checked())
        self.assertEqual(self.errors, [])

    async def test_custom_owner_is_capped_at_64_chars_before_patch(self):
        await self.open_minutes()
        await self.wait_actions_table()
        bodies = []

        async def capture(route):
            if route.request.method == "PATCH":
                bodies.append(route.request.post_data)
            await route.continue_()

        await self.page.route("**/api/host/minutes/actions**", capture)
        await self.row(0).locator("select.act-select").select_option("__custom__")
        custom = self.row(0).locator("input.act-custom")
        await expect(custom).to_be_visible()
        await custom.fill("张" * 80)
        self.assertEqual(len(await custom.input_value()), 64, "负责人输入受 maxLength 约束")
        await custom.press("Enter")
        await expect(self.row(0).locator(".act-save")).to_have_text("已保存")
        await self.page.unroute("**/api/host/minutes/actions**")
        payload = json.loads(bodies[0])
        self.assertEqual(len(payload["owner"]), 64)
        await expect(self.row(0).locator("select.act-select")).to_have_value("张" * 64)
        self.assertEqual(self.errors, [])

    async def test_mobile_390_cards_no_overflow_and_44px_controls(self):
        await self.open_minutes(viewport={"width": 390, "height": 844})
        await self.wait_actions_table()
        overflow = await self.page.evaluate(
            "() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth)"
            " - window.innerWidth")
        self.assertLessEqual(overflow, 1, "移动端不得横向溢出: %s" % overflow)
        self.assertEqual(await self.page.locator(".act-table thead").is_visible(), False)
        for selector in ("select.act-select", "input.act-date", ".act-block", "label.act-check"):
            box = await self.row(0).locator(selector).bounding_box()
            self.assertGreaterEqual(box["height"], 44, selector + " 高度需 ≥44")
        self.assertEqual(self.errors, [])

    async def test_share_page_readonly_shows_owner_status_after_patch(self):
        await self.patch_api("it_action_a", owner="张伟", due="2026-12-20", status="done")
        await self.patch_api("it_action_b", owner="李雷", status="blocked")
        before = len([r for r in self.requests if r[0] == "PATCH"])
        await self.page.goto(self.base + "/after-meeting.html?t=" + SHARE_TOKEN)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        body = self.page.locator("#amBody")
        await expect(body).to_contain_text("已完成")
        await expect(body).to_contain_text("阻塞")
        await expect(body).to_contain_text("责任人 张伟")
        await expect(body).to_contain_text("截止 2026-12-20")
        self.assertEqual(await body.locator("select, input, textarea").count(), 0,
                         "分享页不得出现可编辑控件")
        self.assertEqual(await body.locator("button:visible").count(), 0)
        after = len([r for r in self.requests if r[0] == "PATCH"])
        self.assertEqual(after, before, "分享页不得发 PATCH")
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
