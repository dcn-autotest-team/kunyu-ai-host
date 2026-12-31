"""#334 会议主页：真实 Chromium + 临时 SQLite + 真 /api/host/minutes/actions。

- `/api/host/minutes/actions` 走 `server.minutes_actions_routes`，所以勾完成是
  真 PATCH、真落库、真重写纪要 Markdown；
- `/api/host/minutes/list` / `/api/meeting/list` 用固定记录喂页面（生产里前者来自
  SQLite、后者来自会议实例 JSON）；
- 只起 127.0.0.1 临时端口，不碰 8010/生产库。
"""
import asyncio
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

try:
    from aiohttp import web
    from playwright.async_api import async_playwright, expect
except Exception:  # pragma: no cover - 缺依赖时整模块跳过
    web = None
    async_playwright = expect = None

from host.minutes import summarizer
from host.minutes.store import (
    close_meeting, connect, lookup_markdown, touch_meeting,
)

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"

A_KEY = "20261215-090000-000001-home-a"
A_MID = "home-a-334"
A_DOC = A_KEY + ".md"
D_KEY = "20261208-090000-000002-home-d"
D_MID = "home-d-334"
D_DOC = D_KEY + ".md"

A_ACTION_OPEN = "确认下周评审时间"
A_ACTION_BLOCKED = "补齐权限联调材料"
A_ACTION_DISPUTED = "预算口径二选一"
D_ACTION_OPEN = "提交上季度复盘"
A_DECISIONS = ["确定评审在周三下午进行", "审计与权限联调一起验收", "预算按项目制拆分"]
D_DECISIONS = ["复盘材料统一收口", "下季度按季度评审"]


def _now():
    return datetime.now()


def _today_at(hour, minute=0):
    now = _now()
    return now.replace(hour=hour, minute=minute, second=0, microsecond=0)


def _ms(when):
    return int(when.timestamp() * 1000)


def _item(item_id, text, kind="action", owner="待确认", due="", due_iso="",
          status="open"):
    return {
        "id": item_id, "type": kind, "text": text, "owner": owner,
        "due": due, "due_iso": due_iso, "due_unparsed": False,
        "status": status, "agenda_index": 0, "agenda_title": "项目进展",
        "evidence": [], "dedup_key": f"{kind}|{owner}|{text}",
        "conflicts_with": [],
    }


def _doc(items, meeting_id, generated="2026-12-15T10:00:05"):
    return {
        "meeting": {"title_time": "2026-12-15 09:00", "meeting_id": meeting_id},
        "agenda": [{"title": "项目进展"}],
        "items": items,
        "summaries": [], "sections": {},
        "meta": {"structured": "ok", "turns": 0, "mode": "local",
                 "llm_calls": 0, "llm_failures": 0},
    }


def _markdown(doc):
    return summarizer.render_minutes(
        doc["meeting"], doc["agenda"], doc["items"], {}, {
            "structured": "ok", "turns": 0, "mode": "local",
            "llm_calls": 0, "llm_failures": 0,
        })


def _seed(db_path, key, meeting_id, items, doc_name, generated,
          started, ended):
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


def _list_item(file_name, meeting_id, title, mtime, latest=False):
    stamp = datetime.fromtimestamp(mtime)
    return {
        "meeting_id": meeting_id, "title": title, "status": "closed",
        "file": file_name, "mtime": mtime,
        "time": stamp.strftime("%m-%d %H:%M"),
        "date": stamp.strftime("%Y-%m-%d"), "clock": stamp.strftime("%H:%M"),
        "size": 1000, "duration_s": 3600, "agenda": ["项目进展"],
        "latest": latest,
    }


def _meeting(instance_id, state, starts_at, started_at=None, ended_at=None,
             title="周会"):
    return {
        "instance_id": instance_id, "event_id": None, "event": None,
        "host": "李雷", "program_session_id": instance_id, "state": state,
        "started_at": started_at, "starts_at": starts_at,
        "ended_at": ended_at, "agenda": [{"title": "项目进展"}], "title": title,
    }


@unittest.skipIf(web is None or async_playwright is None, "aiohttp/playwright 未安装")
class MeetingsHomeBrowserTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "meetings.db")
        now = _now()
        today0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
        a_ts = int((now - timedelta(minutes=40)).timestamp() * 1000)
        if a_ts < _ms(today0):
            a_ts = _ms(today0) + 5 * 60 * 1000

        self.a_doc = _seed(
            self.db_path, A_KEY, A_MID,
            [_item("it_a_open", A_ACTION_OPEN, owner="李雷", due="2026-12-18",
                   due_iso="2026-12-18"),
             _item("it_a_blocked", A_ACTION_BLOCKED, owner="张伟",
                   status="blocked"),
             _item("it_a_disputed", A_ACTION_DISPUTED, status="disputed",
                   owner="王芳"),
             _item("it_d1", A_DECISIONS[0], kind="decision"),
             _item("it_d2", A_DECISIONS[1], kind="decision"),
             _item("it_d3", A_DECISIONS[2], kind="decision")],
            A_DOC, "2026-12-15T10:00:05",
            started="2026-12-15T09:00:00", ended="2026-12-15T10:00:00")
        self.d_ts = _ms(today0 - timedelta(days=7))
        self.d_doc = _seed(
            self.db_path, D_KEY, D_MID,
            [_item("it_d_open", D_ACTION_OPEN, owner="李雷"),
             _item("it_dd1", D_DECISIONS[0], kind="decision"),
             _item("it_dd2", D_DECISIONS[1], kind="decision")],
            D_DOC, "2026-12-08T10:00:05",
            started="2026-12-08T09:00:00", ended="2026-12-08T10:00:00")

        self.meetings = [
            _meeting(A_MID, "closed", a_ts, started_at=a_ts,
                     ended_at=a_ts + 3600 * 1000, title="周会 A"),
            _meeting("home-b-334", "starting", _ms(_today_at(15)),
                     title="评审会 B"),
            _meeting("home-c-334", "closed", _ms(_today_at(16)),
                     started_at=_ms(_today_at(16)),
                     ended_at=_ms(_today_at(17)), title="复盘会 C"),
            _meeting(D_MID, "closed", self.d_ts, started_at=self.d_ts,
                     ended_at=self.d_ts + 3600 * 1000, title="周会 D"),
        ]
        self.items = [
            _list_item(A_DOC, A_MID, "周会 A", a_ts / 1000.0),
            _list_item(D_DOC, D_MID, "周会 D", self.d_ts / 1000.0),
        ]
        self.items[0]["meeting_key"] = A_KEY
        self.items[1]["meeting_key"] = D_KEY

        self.runner = web.AppRunner(self._build_app(self.meetings, self.items))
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
            viewport={"width": 1440, "height": 900})
        self.addAsyncCleanup(self.context.close)
        self.page = await self.context.new_page()
        self.page.set_default_timeout(10000)
        self.errors = []
        self.requests = []
        self.page.on("pageerror", lambda err: self.errors.append(str(err)))
        self.page.on("request", lambda req: self.requests.append(
            (req.method, req.url)))

    async def asyncTearDown(self):
        self.tmp.cleanup()

    def _build_app(self, meetings, minutes_items, fail=None):
        app = web.Application()
        fail = fail or {}

        async def meeting_list(request):
            if fail.get("meetings"):
                return web.json_response({"code": "internal", "message": "boom"},
                                        status=500)
            return web.json_response(
                {"code": 0, "data": {"meetings": meetings, "count": len(meetings)}})

        async def minutes_list(request):
            if fail.get("minutes"):
                return web.json_response({"code": "internal", "message": "boom"},
                                        status=500)
            return web.json_response(
                {"code": 0, "data": {"dir": self.tmp.name, "items": minutes_items}})

        async def minutes_doc(request):
            file_name = request.query.get("file")
            meeting_id = request.query.get("meeting_id")
            text = await asyncio.to_thread(
                lookup_markdown, md_name=file_name, meeting_id=meeting_id,
                db_path=self.db_path)
            if not text:
                return web.json_response(
                    {"code": "not_found", "message": "minutes not found"}, status=404)
            return web.Response(text=text, content_type="text/markdown",
                                headers={"Cache-Control": "no-store"})

        async def speaker_labels(request):
            return web.json_response({"code": 0, "data": [
                {"meeting_id": A_MID, "turn_id": "t1", "speaker": {"name": "李雷"}},
                {"meeting_id": A_MID, "turn_id": "t2", "speaker": {"name": "张伟"}},
                {"meeting_id": A_MID, "turn_id": "t3", "speaker": {"name": "王芳"}},
            ]})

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
        app.router.add_get("/api/meeting/list", meeting_list)
        app.router.add_get("/api/host/minutes/list", minutes_list)
        app.router.add_get("/api/host/minutes", minutes_doc)
        app.router.add_get("/api/host/speaker-labels", speaker_labels)
        app.router.add_get("/api/host/status", status)
        app.router.add_get("/api/show/state", show_state)
        setup_minutes_actions_routes(app, db_path=self.db_path)
        app.router.add_get("/{path:.*}", static)
        return app

    async def open_home(self, viewport=None):
        if viewport:
            await self.page.set_viewport_size(viewport)
        await self.page.goto(self.base + "/meetings.html")

    async def wait_ready(self):
        await expect(self.page.locator("#scheduleBody")).to_have_attribute(
            "data-state", "ready")
        await expect(self.page.locator("#actionsBody")).to_have_attribute(
            "data-state", "ready")
        await expect(self.page.locator("#recentBody")).to_have_attribute(
            "data-state", "ready")

    async def api_actions(self, mid):
        response = await self.page.request.get(
            self.base + "/api/host/minutes/actions?meeting_id=" + mid)
        self.assertTrue(response.ok)
        return (await response.json())["data"]["actions"]

    async def api_markdown(self, file_name):
        response = await self.page.request.get(
            self.base + "/api/host/minutes?file=" + file_name)
        self.assertTrue(response.ok)
        return await response.text()

    async def test_three_blocks_use_real_data_and_skeleton_first(self):
        async def delayed(request):
            await asyncio.sleep(0.4)
            await request.continue_()

        await self.page.route("**/api/meeting/list**", delayed)
        await self.open_home()
        await expect(self.page.locator("#scheduleBody .skeleton")).to_be_visible()
        self.assertEqual(
            await self.page.locator("#scheduleBody").get_attribute("data-state"),
            "loading")
        await self.wait_ready()
        await self.page.unroute("**/api/meeting/list**")

        nav = await self.page.evaluate(
            "() => performance.getEntriesByType('navigation')[0]")
        self.assertLess(nav["domContentLoadedEventEnd"], 1500,
                        "三块骨架必须在 1.5 秒内出现")

        # ① 排期：≤6、今天/本周、状态、主持页与纪要链接
        rows = self.page.locator("#scheduleBody .sched-row")
        count = await rows.count()
        self.assertGreater(count, 0)
        self.assertLessEqual(count, 6)
        self.assertIn("周会 A", await self.page.locator("#scheduleBody").inner_text())
        self.assertIn("评审会 B", await self.page.locator("#scheduleBody").inner_text())
        self.assertIn("未开始", await self.page.locator("#scheduleBody").inner_text())
        self.assertIn("已结束", await self.page.locator("#scheduleBody").inner_text())
        self.assertIn("有纪要", await self.page.locator("#scheduleBody").inner_text())
        self.assertEqual(
            await self.page.locator('#scheduleBody .sched-links a[href^="./host.html"]').count(),
            count, "每条排期都要能打开主持页")
        href = await self.page.locator(
            '#scheduleBody .sched-links a:has-text("查看纪要")').first.get_attribute("href")
        self.assertEqual(href, "./minutes.html?file=" + A_DOC)

        # ② 待办：跨会议聚合、负责人/截止/来源、回纪要
        actions_text = await self.page.locator("#actionsBody").inner_text()
        for needle in (A_ACTION_OPEN, A_ACTION_BLOCKED, A_ACTION_DISPUTED, D_ACTION_OPEN):
            self.assertIn(needle, actions_text)
        self.assertIn("李雷", actions_text)
        self.assertIn("2026-12-18", actions_text)
        self.assertIn("阻塞", actions_text)
        self.assertIn("有冲突", actions_text)
        self.assertEqual(await self.page.locator("#actionsBody .act-row").count(), 4)
        self.assertEqual(await self.page.locator(
            '#actionsBody .act-meta a[href="./minutes.html?file=' + D_DOC + '"]').count(), 1)
        disputed = self.page.locator(
            '#actionsBody .act-row[data-item="it_a_disputed"] input[type="checkbox"]')
        self.assertTrue(await disputed.is_disabled(), "有冲突待办只能回纪要人工核对")

        # ③ 最近三场：结论首句 + 有/无纪要（结论异步读取，必须轮询等到）
        for decision in A_DECISIONS + D_DECISIONS:
            await expect(self.page.locator("#recentBody")).to_contain_text(decision)
        recent_text = await self.page.locator("#recentBody").inner_text()
        self.assertIn("周会 A", recent_text)
        self.assertIn("复盘会 C", recent_text)
        self.assertIn("周会 D", recent_text)
        self.assertEqual(await self.page.locator("#recentBody .recent-item").count(), 3)
        self.assertIn("有纪要", recent_text)
        self.assertIn("无纪要", recent_text)
        self.assertEqual(self.errors, [])

    async def test_schedule_caps_at_six_and_names_the_rest(self):
        today0 = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        records = [
            _meeting("home-cap-%d-334" % i, "starting",
                     _ms(today0 + timedelta(minutes=30 * (i + 1))),
                     title="排期 %d" % (i + 1))
            for i in range(8)
        ]

        async def only(route):
            await route.fulfill(
                status=200, content_type="application/json",
                body=json.dumps({"code": 0, "data": {
                    "meetings": records, "count": len(records)}}))

        await self.page.route("**/api/meeting/list**", only)
        await self.open_home()
        await expect(self.page.locator("#scheduleBody")).to_have_attribute(
            "data-state", "ready")
        await expect(self.page.locator("#scheduleBody .sched-row")).to_have_count(6)
        self.assertEqual(await self.page.locator("#scheduleCount").inner_text(), "6 场")
        self.assertIn("还有 2 场",
                      await self.page.locator("#scheduleBody .note").inner_text())
        self.assertEqual(self.errors, [])

    async def test_patch_done_writes_back_to_minutes_and_home(self):
        await self.open_home()
        await self.wait_ready()
        checked = self.page.locator(
            '#actionsBody .act-row[data-item="it_a_open"] input[type="checkbox"]')
        await checked.check()
        await expect(self.page.locator("#homeToast")).to_contain_text("已完成")
        await expect(self.page.locator(
            '#actionsBody .act-row[data-item="it_a_open"]')).to_have_class(
            "act-row is-done")
        await expect(self.page.locator(
            '#actionsBody .act-row[data-item="it_a_open"]')).to_have_count(0)

        actions = await self.api_actions(A_MID)
        row = next(a for a in actions if a["item_id"] == "it_a_open")
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["owner"], "李雷")
        # 主页 PATCH 必须让原纪要的 Markdown 也变成已完成
        markdown = await self.api_markdown(A_DOC)
        self.assertIn(A_ACTION_OPEN, markdown)
        self.assertIn("状态：已完成", markdown)
        self.assertEqual(
            len([r for r in self.requests if r[0] == "PATCH"]), 1)

        # 原纪要页打开后，同一行显示已完成（主页与纪要一致）
        minutes = await self.context.new_page()
        minutes.set_default_timeout(10000)
        await minutes.goto(self.base + "/minutes.html?file=" + A_DOC)
        await expect(minutes.locator("#actionsBody .act-table")).to_be_visible()
        await expect(minutes.locator("#actionsBody")).to_contain_text("已完成")
        await expect(minutes.locator(
            '#actionsBody tr:has-text("' + A_ACTION_OPEN + '") input[type="checkbox"]'
        )).to_be_checked()
        await minutes.close()
        self.assertEqual(self.errors, [])

    async def test_home_reload_hides_done_action(self):
        await self.open_home()
        await self.wait_ready()
        await self.page.locator(
            '#actionsBody .act-row[data-item="it_d_open"] input[type="checkbox"]').check()
        await expect(self.page.locator(
            '#actionsBody .act-row[data-item="it_d_open"]')).to_have_count(0)
        await self.open_home()
        await self.wait_ready()
        self.assertEqual(await self.page.locator(
            '#actionsBody .act-row[data-item="it_d_open"]').count(), 0)
        self.assertEqual(await self.page.locator("#actionsBody .act-row").count(), 3)
        self.assertEqual(self.errors, [])

    async def test_patch_failure_reverts_checkbox(self):
        async def reject(route):
            if route.request.method == "PATCH":
                await route.fulfill(
                    status=500, content_type="application/json",
                    body=json.dumps({"code": "internal", "message": "更新待办失败"}))
            else:
                await route.continue_()

        await self.page.route("**/api/host/minutes/actions**", reject)
        await self.open_home()
        await self.wait_ready()
        box = self.page.locator(
            '#actionsBody .act-row[data-item="it_a_open"] input[type="checkbox"]')
        await box.check()
        await expect(self.page.locator("#homeToast")).to_contain_text("更新待办失败")
        self.assertFalse(await box.is_checked(), "保存失败不能留下乐观勾选")
        self.assertEqual(await self.page.locator(
            '#actionsBody .act-row[data-item="it_a_open"]').count(), 1)
        await self.page.unroute("**/api/host/minutes/actions**")
        self.assertEqual(self.errors, [])

    async def test_375_single_column_no_overflow_and_44px_targets(self):
        await self.open_home(viewport={"width": 375, "height": 812})
        await self.wait_ready()
        overflow = await self.page.evaluate(
            "() => Math.max(document.documentElement.scrollWidth,"
            " document.body.scrollWidth) - window.innerWidth")
        self.assertLessEqual(overflow, 1, "375 宽度不得横向溢出: %s" % overflow)

        cards = [self.page.locator("#scheduleCard"), self.page.locator("#actionsCard"),
                 self.page.locator("#recentCard")]
        boxes = [await card.bounding_box() for card in cards]
        for box in boxes:
            self.assertAlmostEqual(box["x"], boxes[0]["x"], delta=1, msg="单列应左对齐")
            self.assertAlmostEqual(box["width"], boxes[0]["width"], delta=1)
        self.assertLess(boxes[0]["y"] + boxes[0]["height"], boxes[1]["y"] + 1)
        self.assertLess(boxes[1]["y"] + boxes[1]["height"], boxes[2]["y"] + 1)

        selectors = [".bar .back", ".bar .btn", "#scheduleBody .sched-links .btn",
                     "#actionsBody .act-check", "#actionsBody .act-links .btn",
                     "#actionsBody .act-meta a", "#kunyuThemeToggle"]
        for selector in selectors:
            box = await self.page.locator(selector).first.bounding_box()
            self.assertGreaterEqual(box["width"], 44, selector + " 宽度需 ≥44")
            self.assertGreaterEqual(box["height"], 44, selector + " 高度需 ≥44")
        # 勾选：视觉仍 18px，命中区由 label 撑到 44。
        input_box = await self.page.locator(
            '#actionsBody .act-check input[type="checkbox"]').first.bounding_box()
        self.assertEqual((input_box["width"], input_box["height"]), (18, 18))
        self.assertEqual(self.errors, [])

    async def test_theme_default_dark_stored_light_and_toggle(self):
        await self.open_home(viewport={"width": 390, "height": 844})
        await self.wait_ready()

        def read_theme():
            return self.page.evaluate(
                "() => { const cs = getComputedStyle(document.body);"
                " const back = document.querySelector('.bar .back');"
                " const toggle = document.getElementById('kunyuThemeToggle');"
                " return {theme: document.documentElement.getAttribute('data-theme'),"
                " stored: localStorage.getItem('kunyu_theme'),"
                " bg: cs.backgroundColor, ink: cs.color,"
                " scheme: document.documentElement.style.colorScheme,"
                " backHref: back && back.getAttribute('href'),"
                " backPath: back && new URL(back.href, location.href).pathname,"
                " toggle: toggle && [toggle.offsetWidth, toggle.offsetHeight]}; }")

        fresh = await read_theme()
        self.assertEqual(fresh["theme"], "dark", "站点默认深色，会议主页不能再是白页")
        self.assertEqual(fresh["bg"], "rgb(8, 9, 12)")
        self.assertEqual(fresh["ink"], "rgb(232, 233, 236)")
        self.assertEqual(fresh["scheme"], "dark")
        self.assertEqual(fresh["backHref"], "./manage.html")
        self.assertEqual(fresh["backPath"], "/manage.html")
        self.assertEqual(fresh["toggle"], [44, 44], "主题切换按钮需 ≥44")
        self.assertIsNone(fresh["stored"])

        await self.page.evaluate("() => localStorage.setItem('kunyu_theme', 'light')")
        await self.page.reload()
        await self.wait_ready()
        stored = await read_theme()
        self.assertEqual(stored["theme"], "light", "必须尊重 kunyu_theme")
        self.assertEqual(stored["bg"], "rgb(250, 250, 250)")
        self.assertEqual(stored["ink"], "rgb(24, 24, 27)")
        self.assertEqual(stored["scheme"], "light")

        await self.page.locator("#kunyuThemeToggle").click()
        await self.page.wait_for_timeout(300)
        toggled = await read_theme()
        self.assertEqual(toggled["theme"], "dark")
        self.assertEqual(toggled["stored"], "dark", "切换结果写回全站 key")
        self.assertEqual(toggled["bg"], "rgb(8, 9, 12)")
        self.assertEqual(self.errors, [])

    async def test_390_and_1440_all_interactive_targets_are_at_least_44(self):
        probe = (
            "() => { const SEL = 'a[href], button, input:not([type=hidden]), select, textarea,"
            " summary, [role=button], [role=link], [role=checkbox], [role=switch]';"
            " const out = [];"
            " for (const el of document.querySelectorAll(SEL)) {"
            "   if (!el.getClientRects().length || el.closest('.sr-only')) continue;"
            "   const cs = getComputedStyle(el);"
            "   if (cs.visibility === 'hidden' || cs.display === 'none'"
            "       || parseFloat(cs.opacity) === 0) continue;"
            "   if ((el.type === 'checkbox' || el.type === 'radio') && el.closest('label')) {"
            "     const b = el.closest('label').getBoundingClientRect();"
            "     out.push({id: el.className || 'checkbox', w: b.width, h: b.height}); continue; }"
            "   const b = el.getBoundingClientRect();"
            "   if (b.width < 1 || b.height < 1) continue;"
            "   out.push({id: el.id || el.className || el.tagName, w: b.width, h: b.height});"
            " }"
            " return {small: out.filter(t => t.w < 44 || t.h < 44),"
            "   overflow: Math.max(0, document.documentElement.scrollWidth"
            "     - document.documentElement.clientWidth)}; }")
        for viewport in ({"width": 390, "height": 844}, {"width": 1440, "height": 900}):
            await self.open_home(viewport=viewport)
            await self.wait_ready()
            await self.page.wait_for_timeout(500)  # 主题/命令面板入口在 DOM 就绪后注入
            result = await self.page.evaluate(probe)
            self.assertEqual(result["small"], [],
                             "%s 有 <44 的可交互目标" % viewport)
            self.assertLessEqual(result["overflow"], 1)
        self.assertEqual(self.errors, [])

    async def test_tab_order_is_document_order(self):
        await self.open_home()
        await self.wait_ready()
        focusables = await self.page.evaluate(
            "() => Array.from(document.querySelectorAll('a[href], button, input:not([disabled])'))"
            " .filter(n => n.offsetParent !== null && !n.hasAttribute('aria-disabled'))"
            " .map(n => n.getAttribute('href') || n.getAttribute('aria-label') || n.textContent.trim())")
        self.assertGreater(len(focusables), 6)
        negative = await self.page.evaluate(
            "() => Array.from(document.querySelectorAll('[tabindex]'))"
            " .filter(n => Number(n.getAttribute('tabindex')) > 0).length")
        self.assertEqual(negative, 0)

        await self.page.reload()
        await self.wait_ready()
        walked = []
        await self.page.evaluate("() => document.body.focus()")
        for _ in range(min(len(focusables), 10)):
            await self.page.keyboard.press("Tab")
            walked.append(await self.page.evaluate(
                "() => { const n = document.activeElement;"
                " return n ? (n.getAttribute('href') || n.getAttribute('aria-label')"
                " || n.textContent.trim()) : ''; }"))
        self.assertEqual(walked, focusables[:len(walked)], "Tab 顺序必须是文档顺序")
        self.assertTrue(any(href.startswith("./host.html") for href in walked),
                        "Tab 顺序里必须包含主持页入口")
        self.assertEqual(self.errors, [])

    async def test_skeleton_visible_without_javascript(self):
        context = await self.browser.new_context(
            viewport={"width": 1440, "height": 900}, java_script_enabled=False)
        self.addAsyncCleanup(context.close)
        page = await context.new_page()
        await page.goto(self.base + "/meetings.html")
        self.assertEqual(await page.locator("body .skeleton").count(), 3)
        for body in ("scheduleBody", "actionsBody", "recentBody"):
            self.assertEqual(await page.locator("#%s" % body).get_attribute("data-state"),
                             "loading")
        self.assertEqual(await page.locator(".empty, .error").count(), 0)


@unittest.skipIf(web is None or async_playwright is None, "aiohttp/playwright 未安装")
class MeetingsHomeEmptyAndErrorTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "empty.db")
        self.runner = web.AppRunner(self._build_app())
        await self.runner.setup()
        self.site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await self.site.start()
        self.addAsyncCleanup(self.runner.cleanup)
        sock = self.site._server.sockets[0]
        self.base = "http://127.0.0.1:%d" % sock.getsockname()[1]

        self.pw = await async_playwright().start()
        self.addAsyncCleanup(self.pw.stop)
        self.browser = await self.pw.chromium.launch(headless=True)
        self.addAsyncCleanup(self.browser.close)
        self.context = await self.browser.new_context(
            viewport={"width": 1440, "height": 900})
        self.addAsyncCleanup(self.context.close)
        self.page = await self.context.new_page()
        self.page.set_default_timeout(10000)
        self.errors = []
        self.page.on("pageerror", lambda err: self.errors.append(str(err)))

    async def asyncTearDown(self):
        self.tmp.cleanup()

    def _build_app(self):
        app = web.Application()

        async def meeting_list(request):
            return web.json_response({"code": 0, "data": {"meetings": [], "count": 0}})

        async def minutes_list(request):
            return web.json_response(
                {"code": 0, "data": {"dir": self.tmp.name, "items": []}})

        async def static(request):
            rel = request.match_info["path"]
            target = (WEB / rel).resolve()
            if not str(target).startswith(str(WEB.resolve())) or not target.is_file():
                return web.Response(status=404)
            return web.FileResponse(target)

        from server.minutes_actions_routes import setup_minutes_actions_routes
        app.router.add_get("/api/meeting/list", meeting_list)
        app.router.add_get("/api/host/minutes/list", minutes_list)
        setup_minutes_actions_routes(app, db_path=self.db_path)
        app.router.add_get("/{path:.*}", static)
        return app

    async def test_three_empty_states_have_next_step_buttons(self):
        await self.page.goto(self.base + "/meetings.html")
        await expect(self.page.locator("#scheduleBody")).to_have_attribute(
            "data-state", "empty")
        await expect(self.page.locator("#actionsBody")).to_have_attribute(
            "data-state", "empty")
        await expect(self.page.locator("#recentBody")).to_have_attribute(
            "data-state", "empty")
        self.assertIn("今天和本周还没有排期",
                      await self.page.locator("#scheduleBody").inner_text())
        self.assertIn("没有未完成的待办",
                      await self.page.locator("#actionsBody").inner_text())
        self.assertIn("还没有可回顾的会议",
                      await self.page.locator("#recentBody").inner_text())
        self.assertEqual(
            await self.page.locator('#scheduleBody .empty a[href="./host.html"]').count(), 1)
        self.assertEqual(
            await self.page.locator('#actionsBody .empty a[href="./minutes.html"]').count(), 1)
        self.assertEqual(
            await self.page.locator('#recentBody .empty a[href="./host.html"]').count(), 1)
        for selector in ("#scheduleBody .empty .btn", "#actionsBody .empty .btn",
                         "#recentBody .empty .btn"):
            box = await self.page.locator(selector).bounding_box()
            self.assertGreaterEqual(box["height"], 32)
        self.assertEqual(self.errors, [])

    async def test_api_500_shows_retry_and_recovers(self):
        for pattern in ("**/api/meeting/list**", "**/api/host/minutes/list**"):
            await self.page.route(pattern, lambda route: route.fulfill(
                status=500, content_type="application/json",
                body=json.dumps({"code": "internal", "message": "boom"})))

        await self.page.goto(self.base + "/meetings.html")
        for body in ("scheduleBody", "actionsBody", "recentBody"):
            await expect(self.page.locator("#%s" % body)).to_have_attribute(
                "data-state", "error")
            await expect(self.page.locator("#%s .error-title" % body)).to_have_text("读取失败")
        self.assertTrue(await self.page.locator(".bar").is_visible(),
                        "接口 500 只降级卡片，页面壳不崩")
        self.assertEqual(self.errors, [])

        for pattern in ("**/api/meeting/list**", "**/api/host/minutes/list**"):
            await self.page.unroute(pattern)
        for body in ("scheduleBody", "actionsBody", "recentBody"):
            await self.page.locator("#%s .error button" % body).click()
        for body in ("scheduleBody", "actionsBody", "recentBody"):
            await expect(self.page.locator("#%s" % body)).to_have_attribute(
                "data-state", "empty")
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
