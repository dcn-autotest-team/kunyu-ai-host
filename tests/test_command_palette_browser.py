"""#322 全站命令面板（⌘K / Ctrl+K）真实 Chromium 回归。

覆盖：任意页入口（theme.js 共享注入）、打开耗时 <200ms、空输入最近 5 场会议
+ 4 个常用入口、会议 2 字搜索进前 3、↑↓/Tab/Enter 键盘路径、Esc 关闭并恢复焦点、
会议元信息（名称/日期/时长/是否有纪要）、内联动作（切主题、导出纪要、新建会议、
打开大屏）、390/375 全屏布局与 44px 触控目标、无结果与会议接口失败不崩。

界面外的接口全部用 route 伪造，不启动服务、不写仓库数据；截图落在
test-artifacts/command-palette/（不入库）。
"""
import json
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT / "web"
ARTIFACTS = ROOT / "test-artifacts" / "command-palette"

MEETINGS = [
    {
        "instance_id": "5f6a7b8c9d0e4f1a2b3c4d5e6f708192",
        "meeting_key": "20261210-100000-111111-structured",
        "title": "产品评审会", "started_at": "2026-12-10 10:00",
        "ended_at": "2026-12-10 10:41", "state": "closed",
        "duration_seconds": 2460, "has_minutes": True,
        "minutes_ref": "20261210-100000-111111-structured", "host": "",
    },
    {
        "instance_id": "6a7b8c9d0e1f4a2b3c4d5e6f70819203",
        "meeting_key": "20261211-140000-222222",
        "title": "客户沟通会", "started_at": "2026-12-11 14:00",
        "ended_at": "2026-12-11 14:32", "state": "closed",
        "duration_seconds": 1920, "has_minutes": True,
        "minutes_ref": "20261211-140000-222222", "host": "",
    },
    {
        "instance_id": "7b8c9d0e1f2a4b3c4d5e6f7081920304",
        "meeting_key": "20261212-090000-333333",
        "title": "评审流程讨论会", "started_at": "2026-12-12 09:00",
        "ended_at": "2026-12-12 09:25", "state": "closed",
        "duration_seconds": 1500, "has_minutes": True,
        "minutes_ref": "20261212-090000-333333", "host": "",
    },
    {
        "instance_id": "8c9d0e1f2a4b3c4d5e6f708192030405",
        "meeting_key": "20261212-103000-444444",
        "title": "评审标准对齐", "started_at": "2026-12-12 10:30",
        "ended_at": "2026-12-12 10:52", "state": "closed",
        "duration_seconds": 1320, "has_minutes": False,
        "minutes_ref": None, "host": "",
    },
    {
        "instance_id": "9d0e1f2a4b3c4d5e6f70819203040506",
        "meeting_key": "20261212-110000-555555",
        "title": "开场与议程说明", "started_at": "2026-12-12 11:00",
        "ended_at": "2026-12-12 11:05", "state": "closed",
        "duration_seconds": 300, "has_minutes": True,
        "minutes_ref": "20261212-110000-555555", "host": "",
    },
    {
        "instance_id": "0e1f2a4b3c4d5e6f7081920304050607",
        "meeting_key": "20261212-120000-666666",
        "title": "冒烟测试场次", "started_at": "2026-12-12 12:00",
        "ended_at": "2026-12-12 12:06", "state": "closed",
        "duration_seconds": 360, "has_minutes": True,
        "minutes_ref": "20261212-120000-666666", "host": "",
    },
    {
        "instance_id": "host-baseline-v1",
        "meeting_key": "host-baseline-20261212-1",
        "title": "未命名会议", "started_at": "2026-12-12 08:00",
        "ended_at": "2026-12-12 08:03", "state": "closed",
        "duration_seconds": 180, "has_minutes": False,
        "minutes_ref": None, "host": "",
    },
]

AVATARS = [
    {"avatar_id": "a36", "name": "会议主持形象", "status": "completed", "renderable": True},
    {"avatar_id": "wave_stage_man", "name": "舞台双翼形象", "status": "completed", "renderable": True},
]
VOICES = {
    "voices": ["zh_meet_m01", "zh_fleurs_f02"],
    "uploaded_voices": [{"name": "yanwh", "speaker_description": "克隆男声"}],
    "display_names": {"yanwh": "克隆男声"},
    "default": "zh_meet_m01",
}
MINUTES_MD = "# 产品评审会\n\n## 纪要\n- 确认评审范围\n- 下次评审时间待定\n"


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def handle_error(self, request, client_address):
        pass


class CommandPaletteBrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import playwright.sync_api  # noqa: F401
        except Exception as exc:  # pragma: no cover - 环境无 playwright 时跳过
            raise unittest.SkipTest("playwright not installed") from exc

        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), partial(QuietHandler, directory=str(WEB_DIR))
        )
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = "http://127.0.0.1:%d" % cls.server.server_address[1]

        from playwright.sync_api import sync_playwright
        cls._pw = sync_playwright().start()
        # headless_shell 会取消下载事件；用完整 Chromium 的新 headless（channel=chromium）
        # 才能在导出纪要用例里读到真实下载文件。机器只装了 headless_shell 时回退，
        # 下载内容断言会失败，其余用例不受影响。
        try:
            cls.browser = cls._pw.chromium.launch(headless=True, channel="chromium")
        except Exception:
            cls.browser = cls._pw.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls._pw.stop()
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.mode = "ok"
        self.errors = []
        self.console_errors = []

    # ── 路由 ───────────────────────────────────────────────
    def _meetings_route(self, route, parsed):
        if self.mode == "fail":
            route.fulfill(status=500, content_type="application/json",
                          body=json.dumps({"code": "internal", "message": "fixture failure"}))
            return
        qs = parse_qs(parsed.query)
        q = qs.get("q", [""])[0].strip()
        limit = int(qs.get("limit", ["50"])[0] or 50)
        selected = [row for row in MEETINGS if not q or q in row["title"]]
        route.fulfill(status=200, content_type="application/json", body=json.dumps({
            "meetings": selected[:limit], "total": len(selected),
            "limit": limit, "offset": 0,
            "host_recorded": False, "host_filter_applied": False,
            "filters": {"q": q, "date": "", "host": ""},
        }, ensure_ascii=False))

    def _minutes_list_route(self, route):
        rows = [m for m in MEETINGS if m["has_minutes"] and m["minutes_ref"]]
        items = [{
            "meeting_id": row["instance_id"], "title": row["title"],
            "status": row["state"], "file": row["minutes_ref"],
            "mtime": 1765000000, "time": "12-12 10:00", "date": "2026-12-12",
            "clock": "10:00", "size": 120,
            "duration_s": row["duration_seconds"], "agenda": [], "latest": index == 0,
        } for index, row in enumerate(rows)]
        route.fulfill(status=200, content_type="application/json", body=json.dumps(
            {"code": 0, "data": {"dir": "/tmp", "items": items}}, ensure_ascii=False))

    def _route(self, route):
        parsed = urlparse(route.request.url)
        path = parsed.path
        if path == "/api/history/meetings":
            return self._meetings_route(route, parsed)
        if path.startswith("/api/history/meetings/"):
            return route.fulfill(status=404, content_type="application/json",
                                 body=json.dumps({"code": "not_found", "message": "fixture"}))
        if path == "/api/avatar":
            return route.fulfill(status=200, content_type="application/json", body=json.dumps(
                {"code": 0, "data": {"avatars": AVATARS, "procedural_presenters": []}},
                ensure_ascii=False))
        if path == "/api/host/voices":
            return route.fulfill(status=200, content_type="application/json", body=json.dumps(
                {"code": 0, "data": VOICES}, ensure_ascii=False))
        if path == "/api/tts/ab":
            return route.fulfill(status=200, content_type="application/json", body=json.dumps(
                {"code": 0, "data": {"sentences": [], "voices": {}}}, ensure_ascii=False))
        if path == "/api/host/minutes/list":
            return self._minutes_list_route(route)
        if path == "/api/host/minutes":
            return route.fulfill(status=200, content_type="text/markdown; charset=utf-8",
                                 body=MINUTES_MD)
        return route.continue_()

    def open_page(self, path="/voice_ab.html", viewport=None):
        context = self.browser.new_context(
            viewport=viewport or {"width": 1440, "height": 900},
            accept_downloads=True,
        )
        page = context.new_page()
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        page.on("console", lambda message: self.console_errors.append(message.text)
                if message.type == "error" else None)
        page.route("**/*", self._route)
        page.goto(self.base_url + path, wait_until="load", timeout=20000)
        page.wait_for_selector(".kunyu-cmd-trigger", timeout=10000)
        return context, page

    # ── 断言辅助 ───────────────────────────────────────────
    @staticmethod
    def items(page):
        return page.locator("#kunyuCmdList .kunyu-cmd__item")

    @staticmethod
    def wait_items(page, count):
        page.wait_for_function(
            "count => document.querySelectorAll('#kunyuCmdList .kunyu-cmd__item').length === count",
            arg=count, timeout=10000)

    def shot(self, page, name):
        path = ARTIFACTS / name
        page.screenshot(path=str(path))
        return path

    @staticmethod
    def option(page, title):
        """按标题精确点选：页面入口的副标题里也会出现“导出纪要”等字样。"""
        return page.locator("#kunyuCmdList .kunyu-cmd__item").filter(
            has=page.locator(".kunyu-cmd__title", has_text=title)).first


    # ── 主路径：空输入、2 字搜索、键盘跳转 ─────────────────
    def test_desktop_empty_state_search_quality_and_keyboard_jump(self):
        context, page = self.open_page()
        try:
            self.assertEqual(page.locator("#kunyuCommandPalette").count(), 0)
            self.shot(page, "desktop-1440-before.png")

            elapsed = page.evaluate("KunyuCommandPalette.open()")
            self.assertLess(elapsed, 200, "面板首次打开 %.1fms，超过 200ms" % elapsed)
            page.locator("#kunyuCommandPalette").wait_for(state="visible")
            self.assertTrue(page.evaluate(
                "document.activeElement === document.querySelector('#kunyuCmdInput')"))
            self.wait_items(page, 13)  # 5 场最近会议 + 4 个常用入口 + 4 个快捷动作
            self.shot(page, "desktop-1440-empty.png")

            groups = page.locator("#kunyuCmdList .kunyu-cmd__group").all_inner_texts()
            self.assertEqual(groups, ["最近会议", "常用入口", "快捷动作"])
            meeting_items = page.locator("#kunyuCmdList .kunyu-cmd__badge").count()
            self.assertEqual(meeting_items, 5)
            body = page.inner_text("#kunyuCmdList")
            for title in ("冒烟测试场次", "开场与议程说明", "评审标准对齐", "评审流程讨论会", "未命名会议"):
                self.assertIn(title, body)
            self.assertNotIn("客户沟通会", body)  # 最近 5 场之外
            for common in ("会议纪要", "会议历史", "远程编导台", "管理工作台"):
                self.assertIn(common, body)
            for action in ("新建会议", "打开大屏", "导出纪要", "切换到浅色模式"):
                self.assertIn(action, body)

            page.keyboard.press("Escape")
            page.locator("#kunyuCommandPalette").wait_for(state="hidden")

            # 真实键盘路径：焦点在主题按钮时 Ctrl+K 打开，Esc 关闭后焦点回到按钮
            page.locator("#kunyuThemeToggle").focus()
            page.keyboard.press("Control+k")
            page.locator("#kunyuCommandPalette").wait_for(state="visible")
            self.assertTrue(page.evaluate(
                "document.activeElement === document.querySelector('#kunyuCmdInput')"))
            page.locator("#kunyuCmdInput").fill("评审")
            page.wait_for_function(
                "() => [...document.querySelectorAll('#kunyuCmdList [role=option]')]"
                ".slice(0,3).some(el => el.innerText.includes('产品评审会'))",
                timeout=10000)
            top3 = page.evaluate(
                "() => [...document.querySelectorAll('#kunyuCmdList [role=option]')]"
                ".slice(0,3).map(el => el.innerText)")
            self.assertTrue(any("产品评审会" in text for text in top3), top3)
            target = self.option(page, "产品评审会")
            target_text = target.inner_text()
            self.assertIn("2026-12-10 10:00", target_text)
            self.assertIn("41 分钟", target_text)
            self.assertIn("有纪要", target_text)

            first_id = page.evaluate("document.querySelector('#kunyuCmdInput').getAttribute('aria-activedescendant')")
            page.keyboard.press("ArrowDown")
            second_id = page.evaluate("document.querySelector('#kunyuCmdInput').getAttribute('aria-activedescendant')")
            self.assertNotEqual(first_id, second_id)
            page.keyboard.press("Tab")
            third_id = page.evaluate("document.querySelector('#kunyuCmdInput').getAttribute('aria-activedescendant')")
            self.assertNotEqual(second_id, third_id)
            page.keyboard.press("Shift+Tab")
            self.assertEqual(
                page.evaluate("document.querySelector('#kunyuCmdInput').getAttribute('aria-activedescendant')"),
                second_id)
            self.shot(page, "desktop-1440-search.png")

            page.locator("#kunyuCmdInput").fill("产品评")
            page.wait_for_function(
                "() => { const el = document.querySelector('#kunyuCmdList .kunyu-cmd__item.is-active');"
                "return el && el.innerText.includes('产品评审会'); }",
                timeout=10000)
            page.keyboard.press("Enter")
            page.wait_for_url("**/minutes.html?file=*", timeout=10000)
            self.assertIn("file=20261210-100000-111111-structured", page.url)
            self.assertEqual(self.errors, [])
        finally:
            context.close()

    # ── 反向：无结果、焦点恢复 ─────────────────────────────
    def test_no_results_escape_restores_focus_on_history_page(self):
        context, page = self.open_page(path="/history.html")
        try:
            page.locator("#rows .hist-row").first.wait_for(timeout=10000)
            page.locator("#kunyuThemeToggle").focus()
            page.keyboard.press("Control+k")
            page.locator("#kunyuCommandPalette").wait_for(state="visible")
            page.locator("#kunyuCmdInput").fill("绝不存在的会议zzz")
            page.locator("#kunyuCmdList .kunyu-cmd__empty").wait_for(timeout=10000)
            self.assertIn("没有找到", page.inner_text("#kunyuCmdList .kunyu-cmd__empty"))
            page.keyboard.press("Escape")
            page.locator("#kunyuCommandPalette").wait_for(state="hidden")
            self.assertEqual(page.evaluate("document.activeElement.id"), "kunyuThemeToggle")
            self.assertEqual(self.errors, [])
        finally:
            context.close()

    # ── 内联动作 ───────────────────────────────────────────
    def test_inline_actions_theme_export_and_big_screen(self):
        context, page = self.open_page()
        try:
            page.locator(".kunyu-cmd-trigger").click()
            page.locator("#kunyuCommandPalette").wait_for(state="visible")
            self.wait_items(page, 13)
            body = page.inner_text("#kunyuCmdList")
            for action in ("新建会议", "打开大屏", "导出纪要", "切换到浅色模式"):
                self.assertIn(action, body)

            self.option(page, "切换到浅色模式").click()
            page.locator("#kunyuCommandPalette").wait_for(state="hidden")
            self.assertEqual(page.locator("html").get_attribute("data-theme"), "light")

            page.locator(".kunyu-cmd-trigger").click()
            page.locator("#kunyuCommandPalette").wait_for(state="visible")
            self.wait_items(page, 13)
            with page.expect_download(timeout=10000) as download_info:
                self.option(page, "导出纪要").click()
            download = download_info.value
            self.assertTrue(download.suggested_filename.endswith(".md"))
            saved = Path(download.path()).read_text(encoding="utf-8")
            self.assertIn("产品评审会", saved)

            page.locator(".kunyu-cmd-trigger").click()
            page.locator("#kunyuCommandPalette").wait_for(state="visible")
            with context.expect_page(timeout=10000) as popup_info:
                self.option(page, "打开大屏").click()
            popup = popup_info.value
            popup.wait_for_url("**/index.html*", timeout=10000)
            self.assertIn("/index.html", popup.url)
            popup.close()
            page.locator(".kunyu-cmd-trigger").click()
            page.locator("#kunyuCommandPalette").wait_for(state="visible")
            with context.expect_page(timeout=10000) as kickoff_info:
                self.option(page, "新建会议").click()
            kickoff = kickoff_info.value
            kickoff.wait_for_url("**/kickoff.html?edit=1*", timeout=10000)
            kickoff.close()
            self.assertEqual(self.errors, [])
        finally:
            context.close()

    # ── 页面 / 功能搜索 ────────────────────────────────────
    def test_page_and_function_search(self):
        context, page = self.open_page()
        try:
            page.locator(".kunyu-cmd-trigger").click()
            page.locator("#kunyuCommandPalette").wait_for(state="visible")
            page.locator("#kunyuCmdInput").fill("纪要")
            page.wait_for_function(
                "() => [...document.querySelectorAll('#kunyuCmdList .kunyu-cmd__item')]"
                ".some(el => el.innerText.includes('会议纪要'))", timeout=10000)
            body = page.inner_text("#kunyuCmdList")
            self.assertIn("会议纪要", body)
            self.assertIn("会议历史", body)
            page.locator("#kunyuCmdInput").fill("大屏")
            page.wait_for_function(
                "() => [...document.querySelectorAll('#kunyuCmdList .kunyu-cmd__item')]"
                ".some(el => el.innerText.includes('首页 · 大屏'))", timeout=10000)
            self.assertIn("打开大屏", page.inner_text("#kunyuCmdList"))
            page.locator("#kunyuCmdInput").fill("主题")
            page.wait_for_function(
                "() => [...document.querySelectorAll('#kunyuCmdList .kunyu-cmd__item')]"
                ".some(el => el.innerText.includes('切换到浅色模式'))", timeout=10000)
            self.assertEqual(self.errors, [])
        finally:
            context.close()


    # ── 形象/音色搜索 ──────────────────────────────────────
    def test_avatar_and_voice_results(self):
        context, page = self.open_page()
        try:
            page.locator(".kunyu-cmd-trigger").click()
            page.locator("#kunyuCommandPalette").wait_for(state="visible")
            page.locator("#kunyuCmdInput").fill("会议主持形象")
            page.wait_for_function(
                "() => [...document.querySelectorAll('#kunyuCmdList .kunyu-cmd__item')]"
                ".some(el => el.innerText.includes('会议主持形象'))", timeout=10000)
            self.assertIn("会议主持形象", page.inner_text("#kunyuCmdList"))
            page.locator("#kunyuCmdInput").fill("zh_fleurs_f02")
            page.wait_for_function(
                "() => [...document.querySelectorAll('#kunyuCmdList .kunyu-cmd__item')]"
                ".some(el => el.innerText.includes('zh_fleurs_f02'))", timeout=10000)
            self.assertIn("zh_fleurs_f02", page.inner_text("#kunyuCmdList"))
            self.assertEqual(self.errors, [])
        finally:
            context.close()
    # ── 最近使用优先于单纯时间倒序 ─────────────────────────
    def test_recent_use_precedes_time_order(self):
        context, page = self.open_page()
        try:
            page.locator(".kunyu-cmd-trigger").click()
            page.locator("#kunyuCommandPalette").wait_for(state="visible")
            self.wait_items(page, 13)
            self.option(page, "评审流程讨论会").click()
            page.wait_for_url("**/minutes.html?file=20261212-090000-333333", timeout=10000)

            page.goto(self.base_url + "/voice_ab.html", wait_until="load", timeout=20000)
            page.wait_for_selector(".kunyu-cmd-trigger", timeout=10000)
            page.locator(".kunyu-cmd-trigger").click()
            page.locator("#kunyuCommandPalette").wait_for(state="visible")
            self.wait_items(page, 13)
            first_meeting = page.locator("#kunyuCmdList .kunyu-cmd__item").first.inner_text()
            self.assertIn("评审流程讨论会", first_meeting)
            self.assertIn("2026-12-12 09:00", first_meeting)
            self.assertEqual(self.errors, [])
        finally:
            context.close()


    # ── 边界：会议接口失败不崩，页面入口照常 ───────────────
    def test_meeting_api_failure_degrades_without_crash(self):
        self.mode = "fail"
        context, page = self.open_page()
        try:
            page.locator(".kunyu-cmd-trigger").click()
            page.locator("#kunyuCommandPalette").wait_for(state="visible")
            page.wait_for_function(
                "() => document.querySelector('#kunyuCmdNote').innerText.includes('会议数据暂不可用')",
                timeout=10000)
            self.assertIn("会议数据暂不可用", page.inner_text("#kunyuCmdNote"))
            body = page.inner_text("#kunyuCmdList")
            for common in ("会议纪要", "远程编导台", "会议历史", "管理工作台"):
                self.assertIn(common, body)
            self.assertIn("打开大屏", body)

            page.locator("#kunyuCmdInput").fill("评审")
            page.wait_for_function(
                "() => document.querySelector('#kunyuCmdNote').innerText.includes('会议检索暂不可用')",
                timeout=10000)
            self.assertIn("没有找到", page.inner_text("#kunyuCmdList"))
            page.keyboard.press("Escape")
            page.locator("#kunyuCommandPalette").wait_for(state="hidden")
            self.assertEqual(self.errors, [])
        finally:
            context.close()

    # ── 390/375 全屏布局与触控目标 ─────────────────────────
    def test_mobile_layout_390_and_375(self):
        for width, height, tag in ((390, 844, "390"), (375, 667, "375")):
            self.mode = "ok"
            context, page = self.open_page(viewport={"width": width, "height": height})
            try:
                self.shot(page, "mobile-%s-before.png" % tag)
                page.locator(".kunyu-cmd-trigger").click()
                page.locator("#kunyuCommandPalette").wait_for(state="visible")
                page.locator("#kunyuCmdList .kunyu-cmd__item").first.wait_for(timeout=10000)
                page.wait_for_timeout(250)  # 等 140ms 入场动画结束，量的是最终布局
                self.shot(page, "mobile-%s-empty.png" % tag)

                geom = page.evaluate("""() => {
                    const dialog = document.querySelector('.kunyu-cmd__dialog');
                    const box = dialog.getBoundingClientRect();
                    const close = document.querySelector('#kunyuCmdClose').getBoundingClientRect();
                    const items = [...document.querySelectorAll('#kunyuCmdList .kunyu-cmd__item')]
                        .map(el => el.getBoundingClientRect().height);
                    return {
                        width: box.width, height: box.height,
                        viewport: [innerWidth, innerHeight],
                        scrollWidth: document.documentElement.scrollWidth,
                        bodyScrollWidth: document.querySelector('#kunyuCmdList').scrollWidth,
                        close: [close.width, close.height], items,
                    };
                }""")
                self.assertEqual(geom["viewport"], [width, height])
                self.assertAlmostEqual(geom["width"], width, delta=0.6)
                self.assertAlmostEqual(geom["height"], height, delta=0.6)
                self.assertLessEqual(geom["scrollWidth"], width)
                self.assertLessEqual(geom["bodyScrollWidth"], width)
                self.assertGreaterEqual(geom["close"][0], 44)
                self.assertGreaterEqual(geom["close"][1], 44)
                self.assertTrue(geom["items"])
                for item_height in geom["items"]:
                    self.assertGreaterEqual(item_height, 44)
                page.locator("#kunyuCmdClose").click()
                page.locator("#kunyuCommandPalette").wait_for(state="hidden")
                self.assertEqual(self.errors, [])
            finally:
                context.close()


    def test_open_big_screen_on_index_does_not_reload_page(self):
        context = self.browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        page.route("**/api/**", lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"code": 0, "data": {"slides": [], "available": False}})))
        try:
            page.goto(self.base_url + "/index.html", wait_until="load", timeout=20000)
            page.wait_for_selector(".kunyu-cmd-trigger", timeout=10000)
            page.evaluate("window.__sameIndexDocument = 'kept'")
            page.locator(".kunyu-cmd-trigger").click()
            page.locator("#kunyuCommandPalette").wait_for(state="visible")
            self.option(page, "打开大屏").click()
            page.wait_for_timeout(500)
            self.assertEqual(page.evaluate("window.__sameIndexDocument || ''"), "kept")
            self.assertIn("/index.html", page.url)
            self.assertEqual(len(context.pages), 1)
        finally:
            context.close()

if __name__ == "__main__":
    unittest.main()
