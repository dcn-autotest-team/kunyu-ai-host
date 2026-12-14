"""客户版单场会后纪要页（web/after-meeting.html）回归。

两层：
- 静态断言：页面只依赖本地资源、不引 control-token / 流程条 / 历史目录 / 返回编导台、
  fetch 走 /api/public/minutes/<token>、错误态与打印/下载入口存在、
  会议资料（PPT）/ 录屏区只走同源 token 路由且无假链接。
- Playwright：aiohttp 静态 web + 假 /api/public/minutes/<token>（端口 18320，不连 8010），
  验证正常渲染、失效 token、缺 token、缺纪要、空 markdown、网络错误重试、
  打印媒体、移动窄屏、下载与复制链接、无外部请求/无存储写入；
  D3：错误/空态与加载中「复制本页链接」停用，只有正文就绪才可复制；
  B2b 增量：deck/recording 200/404/网络错、页图 token 作用域、打印隐藏视频/页图。
"""
import asyncio
import os
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
SHOTS = ROOT / "test-artifacts" / "product" / "shots"
PORT = int(os.environ.get("KUNYU_B2_PORT", "18320"))

try:
    from aiohttp import web
except Exception:  # pragma: no cover - aiohttp 是运行依赖
    web = None

try:
    from playwright.async_api import async_playwright, expect
except Exception:  # pragma: no cover
    async_playwright = None

GOOD_TOKEN = "good-token-20261211"

# B2b 媒体 fixture：同一套路由按 token 决定 deck/recording 的 200/404/503。
MEDIA_BOTH = "media-both-20261211"
MEDIA_NONE = "media-none-20261211"
DECK_ONLY = "deck-only-20261211"
REC_ONLY = "rec-only-20261211"
MEDIA_FLAKY = "media-flaky-20261211"
DECK_FOREIGN = "deck-foreign-20261211"
MEDIA_MINUTES = {GOOD_TOKEN, MEDIA_BOTH, MEDIA_NONE, DECK_ONLY, REC_ONLY, MEDIA_FLAKY, DECK_FOREIGN}

# C1 隐私回归：生产纪要必带内部「资料依据与缺口」（host/brain.py、host/minutes/summarizer.py），
# 客户页必须隐藏这一段；单独一个 token，避免改动既有 34 条用例的 fixture。
EVIDENCE_TOKEN = "evidence-minutes-20261211"

# R35：空纪要但 meeting 已知起止时间 → 头部保留真实范围；无时间 → 中性文案，不编造。
EMPTY_NO_TIME = "empty-minutes-no-time"
FLAKY_EMPTY = "flaky-empty-token"
NOT_FOUND_WITH_MEETING = "not-found-with-meeting"

# 1x1 PNG：页图存在性足够，避免测试依赖真实 PPT 资产。
PNG_1PX = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)
# 录制 mock 只需要可被 <video> 接受的 200 响应；播放正确性不在本页职责内。
FAKE_MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 24

MARKDOWN = """# 会议纪要 2026-12-11 13:07

## 议程
1. 项目进展（1分钟，done）
2. 联调风险（1分钟，done）
3. 行动确认（1分钟，done）

## 结论（decision）
- 本次会议确认权限与审计接口在周三前完成联调。｜依据：13:06:31 “我们确认由张伟跟进权限，周三完成验收。”

## 待办（action）
- 确认由张伟跟进权限，周三完成验收。｜负责人：张伟｜截止：周三｜依据：13:06:31 “我们确认由张伟跟进权限，周三完成验收。”

## 风险（risk）
- 权限与审计接口依赖第三方排期，存在延期风险。｜负责人：待确认

## 问题（issue）
- 未识别到

## 待确认（open_question）
- 下一项的预算由谁负责?｜负责人：待确认｜依据：13:04:29 “下一项的预算谁负责？”

## 分项摘要
- 第1项「项目进展」：待确认：下一项的预算由谁负责?

## 对话记录
- 13:04:23 后端接口已经完成了百分之八十，剩下的是权限和审计。
- 13:05:38 主持人，请问联调验收定在周几？
- 13:06:31 我们确认由张伟跟进权限，周三完成验收。

## 主持人动作
- 13:04:00 [opening] 各位好，我是本次会议的 AI 主持鲲语。今天有3项议程。
"""

# 生产纪要尾部固定追加的两段内部资料溯源（minutes-doc.js 会渲染成 .md-evidence）。
MARKDOWN_EVIDENCE = MARKDOWN + """
## 资料依据
- [资料1] 资料卡 › 资料卡：权限与审计接口联调记录
- [资料2] 资料卡 › 资料卡：第三方排期邮件

## 资料缺口（待补）
- 预算负责人确认
"""

MEETING = {
    "id": "hidden-meeting-id-not-for-client",
    "title": "产品联调周会",
    "started_at": "2026-12-11T13:04:00+08:00",
    "ended_at": "2026-12-11T13:07:00+08:00",
    "host": "李雷",
}


def _page_text(*parts):
    return "\n".join((WEB / name).read_text(encoding="utf-8") for name in parts)


class AfterMeetingStaticTest(unittest.TestCase):
    """不启动浏览器/服务也能跑的页面契约。"""

    def test_page_exists_and_loads_only_local_assets(self):
        html = (WEB / "after-meeting.html").read_text(encoding="utf-8")
        self.assertIn("/assets/js/after-meeting.js", html)
        self.assertIn("/assets/after-meeting.css", html)
        self.assertIn("/assets/minutes-doc.js", html)
        self.assertIsNone(re.search(r"https?://", html), "页面不得引用外部域（无 CDN/字体）")
        self.assertIn('name="referrer" content="no-referrer"', html)
        self.assertIn('name="robots"', html)

    def test_page_is_standalone_not_console_or_flow(self):
        html = (WEB / "after-meeting.html").read_text(encoding="utf-8")
        js = (WEB / "assets/js/after-meeting.js").read_text(encoding="utf-8")
        forbidden = [
            "control-token.js",
            "minutes/list",
            "/api/host/minutes",
            "meeting-flow",
            "返回编导台",
            "console-legacy",
            "console-next",
        ]
        for token in forbidden:
            with self.subTest(token=token):
                self.assertNotIn(token, html)
                self.assertNotIn(token, js)

    def test_fetch_contract_path(self):
        js = (WEB / "assets/js/after-meeting.js").read_text(encoding="utf-8")
        self.assertIn("'/api/public/minutes/'", js)
        self.assertIn("encodeURIComponent(TOKEN)", js)
        self.assertNotIn("/api/host/", js)
        # 双包络：页面契约 ok:true 与后端真实 {code:0,data}，错误码兼容顶层 code / error.code。
        self.assertIn("payload.ok === true || payload.code === 0", js)
        self.assertIn("typeof payload.code === 'string'", js)
        self.assertIn("payload.error.code", js)
        # R36：服务端 404 minutes_not_found 可在顶层带只读 meeting，页面兼容两种位置。
        self.assertIn("payload.meeting || (payload.data && payload.data.meeting)", js)
        self.assertIn("code === 'not_found'", js)
        self.assertIn("code === 'unconfigured'", js)

    def test_hidden_attribute_wins_over_display(self):
        css = (WEB / "assets/after-meeting.css").read_text(encoding="utf-8")
        self.assertRegex(css, r"\[hidden\]\s*\{\s*display:\s*none\s*!important;?\s\}")

    def test_media_contract_paths_and_copy(self):
        # B2b：PPT/录屏只走同源 token 路由；无文件只给空态文案，绝不造假链接。
        js = (WEB / "assets/js/after-meeting.js").read_text(encoding="utf-8")
        html = (WEB / "after-meeting.html").read_text(encoding="utf-8")
        self.assertIn("'/deck'", js)
        self.assertIn("'/recording'", js)
        self.assertIn("DECK_PATH + '/'", js, "页图必须限定在本 token 的 deck 前缀")
        self.assertIn("method: 'HEAD'", js)
        self.assertIn("'Range': 'bytes=0-0'", js, "HEAD 不被允许时退回 Range GET 探测")
        self.assertIn("本场未提供 PPT", js)
        self.assertIn("录屏待生成/待接入", js)
        self.assertIn("img.loading = 'lazy'", js)
        self.assertIn("target = '_blank'", js)
        self.assertIn("'noopener noreferrer'", js)
        self.assertIn("recDownload.download", js)
        self.assertIsNone(re.search(r"https?://", js), "媒体地址不得拼绝对外链")
        self.assertIn('id="amDeckSection"', html)
        self.assertIn('id="amDeckGrid"', html)
        self.assertIn('id="amRecSection"', html)
        self.assertIn('id="amRecVideo"', html)
        self.assertIn('controls preload="metadata" playsinline', html)
        self.assertNotIn("record_start", js)
        self.assertNotIn("record_stop", js)

    def test_media_css_print_and_mobile_rules(self):
        css = (WEB / "assets/after-meeting.css").read_text(encoding="utf-8")
        self.assertIn("repeat(4, minmax(0, 1fr))", css)
        self.assertIn("repeat(2, minmax(0, 1fr))", css, "移动端页图必须 2 列")
        self.assertRegex(
            css,
            r".am-media-retry,\s*\n\s*.am-deck-grid,\s*\n\s*.am-rec-body,\s*\n\s*.am-rec-video,\s*\n\s*.am-rec-download\s*\{\s*display:\s*none\s*!important;?\s*\}",
            "打印必须隐藏重试/页图网格/视频/下载",
        )
        self.assertIn(".am-rec-video", css)
        self.assertIn(".am-deck-item", css)
        self.assertIn(".am-media-print-note:not([hidden])", css)

    def test_error_states_and_exports_exist(self):
        js = (WEB / "assets/js/after-meeting.js").read_text(encoding="utf-8")
        html = (WEB / "after-meeting.html").read_text(encoding="utf-8")
        self.assertIn("这个链接不完整", js)
        self.assertIn("这个查看链接已过期", js)
        self.assertIn("这个查看链接已失效", js)
        self.assertIn("这场会议暂未开放查看", js)
        self.assertNotIn("缺少会议查看参数", js)
        self.assertIn("这场会议没有可查看的纪要", js)
        self.assertIn("minutes_not_found", js)
        self.assertIn("expired_token", js)
        self.assertIn("invalid_token", js)
        # D6：错误/空态把会议时间头部中性化，不允许停留在加载占位文案。
        # R35：空纪要若已拿到真实 meeting 起止时间，则保留该范围，不覆盖成“不可用”。
        self.assertIn("会议时间不可用", js)
        self.assertRegex(
            js,
            r"function showState[\s\S]*?when\.textContent\s*=\s*live\.whenRange\s*\|\|\s*WHEN_UNAVAILABLE",
        )
        self.assertRegex(js, r"var range = rangeText\(started, ended\);\s*live\.whenRange = range")
        self.assertRegex(js, r"function showLoading[\s\S]*?live\.whenRange = ''")
        self.assertIn("未提供会议链接", js)
        self.assertIn("window.print()", js)
        self.assertIn("text/markdown", js)
        self.assertIn("a.download", js)
        self.assertIn('id="amPrint"', html)
        self.assertIn('id="amDownload"', html)
        self.assertIn('id="amRetry"', html)

    def test_copy_button_gated_by_body_state(self):
        # D3：静态契约——只有 showReady 放行「复制本页链接」，错误/空态与加载中停用。
        # D4：HTML 初始态也必须带 disabled，避免渲染顺序下首帧出现可点击亮态。
        # 只取整段按钮开标签再查关键字，属性书写顺序变化不会误报。
        html = (WEB / "after-meeting.html").read_text(encoding="utf-8")
        js = (WEB / "assets/js/after-meeting.js").read_text(encoding="utf-8")
        copy_tags = re.findall(r'<button[^>]*id="amCopy"[^>]*>', html)
        self.assertEqual(len(copy_tags), 1, "#amCopy 按钮应当唯一")
        tokens = copy_tags[0].rstrip("/>").split()
        self.assertTrue(
            any(t == "disabled" or t.startswith("disabled=") for t in tokens),
            f"#amCopy 初始属性必须带 disabled（与 amPrint/amDownload 一致）：{tokens}",
        )
        self.assertRegex(js, r"function showState[\s\S]*?setCopyEnabled\(false\)")
        self.assertRegex(js, r"function showLoading[\s\S]*?setCopyEnabled\(false\)")
        self.assertRegex(js, r"function showReady[\s\S]*?setCopyEnabled\(true\)")
        self.assertIn("if (copyBtn.disabled || !live.loaded) return;", js,
                      "copyLink 自身也要拒绝未就绪状态")

    def test_no_unsafe_html_storage_or_console(self):
        js = (WEB / "assets/js/after-meeting.js").read_text(encoding="utf-8")
        for token in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "localStorage", "sessionStorage"):
            with self.subTest(token=token):
                self.assertNotIn(token, js)
        self.assertNotIn("console.", js)

    def test_print_and_mobile_rules(self):
        css = (WEB / "assets/after-meeting.css").read_text(encoding="utf-8")
        self.assertIn("@media print", css)
        self.assertIn("@media (max-width: 760px)", css)
        self.assertIn(".am-actions", css)
        self.assertIn("display: none !important", css)
        self.assertIn("--am-radius: 26px", css)
        self.assertIn("--am-blur: 16px", css)
        self.assertIn("backdrop-filter: blur(var(--am-blur))", css)
        self.assertIn("width: 16px", css)
        self.assertIn("height: 2px", css)

    def test_internal_evidence_section_is_hidden_from_clients(self):
        # C1 隐私：客户页不得显示「资料依据与缺口」（内部 KB 溯源/待补清单）。
        css = (WEB / "assets/after-meeting.css").read_text(encoding="utf-8")
        self.assertRegex(
            css,
            r"\.am-view\s+\.md-evidence\s*\{[^}]*display:\s*none\s*!important",
            "客户页必须有 .md-evidence 隐藏规则",
        )
        # 该规则是顶层规则，@media print 只强制 .am-view 容器显示，不得把内部段重新显示。
        self.assertNotRegex(
            css,
            r"\.md-evidence[^{}]*\{[^}]*display:\s*(block|flex|grid)\b",
            "不得有任何规则把 .md-evidence 重新显示（含打印视图）",
        )
        doc = (WEB / "assets/minutes-doc.js").read_text(encoding="utf-8")
        self.assertIn("md-section md-evidence", doc, "渲染器确实输出 md-evidence 段，选择器才会命中")


@unittest.skipIf(async_playwright is None, "Playwright is required for after-meeting page checks")
class AfterMeetingBrowserTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        SHOTS.mkdir(parents=True, exist_ok=True)
        self.flaky = {}
        self.app = self._build_app()
        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        try:
            self.site = web.TCPSite(self.runner, "127.0.0.1", PORT)
            await self.site.start()
        except OSError:
            # 端口被占时退回临时端口，断言仍按同一契约执行。
            self.site = web.TCPSite(self.runner, "127.0.0.1", 0)
            await self.site.start()
        self.addAsyncCleanup(self.runner.cleanup)
        sock = self.site._server.sockets[0]
        self.base = "http://127.0.0.1:%d" % sock.getsockname()[1]

        self.pw = await async_playwright().start()
        self.addAsyncCleanup(self.pw.stop)
        options = {}
        if os.getenv("KUNYU_TEST_CHROMIUM"):
            options["executable_path"] = os.environ["KUNYU_TEST_CHROMIUM"]
        self.browser = await self.pw.chromium.launch(headless=True, **options)
        self.addAsyncCleanup(self.browser.close)
        self.context = await self.browser.new_context(
            viewport={"width": 1440, "height": 900}, accept_downloads=True
        )
        await self.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=self.base)
        self.addAsyncCleanup(self.context.close)
        self.page = await self.context.new_page()
        self.page.set_default_timeout(8000)
        self.errors = []
        self.requests = []
        self.console = []
        self.page.on("pageerror", lambda err: self.errors.append(str(err)))
        self.page.on("request", lambda req: self.requests.append(req.url))
        self.page.on("console", lambda msg: self.console.append(msg.text))

    def _build_app(self):
        app = web.Application()

        async def public_minutes(request):
            token = request.match_info["token"]
            empty = {"ok": True, "data": {"meeting": dict(MEETING), "markdown": ""}}
            good = {"ok": True, "data": {"meeting": dict(MEETING), "markdown": MARKDOWN}}
            if token == EVIDENCE_TOKEN:
                # 带内部「资料依据与缺口」的纪要，专测客户页隐藏规则。
                return web.json_response(
                    {"ok": True, "data": {"meeting": dict(MEETING), "markdown": MARKDOWN_EVIDENCE}}
                )
            if token in MEDIA_MINUTES:
                return web.json_response(good)
            if token == "code-zero":
                # 后端真实成功包络（host_routes.public_minutes）：只有 code:0，没有 ok。
                return web.json_response({"code": 0, "data": {"meeting": dict(MEETING), "markdown": MARKDOWN}})
            if token == "empty-minutes":
                return web.json_response(empty)
            if token == EMPTY_NO_TIME:
                # 只有标题/主持人、没有起止时间：不得编造日期。
                return web.json_response(
                    {"ok": True, "data": {"meeting": {"title": "产品联调周会", "host": "李雷"}, "markdown": ""}}
                )
            if token == FLAKY_EMPTY:
                seen = self.flaky.get(token, 0) + 1
                self.flaky[token] = seen
                if seen == 1:
                    return web.json_response({"ok": False, "error": {"code": "upstream_unavailable"}}, status=503)
                return web.json_response(empty)
            if token == "expired-token":
                return web.json_response({"ok": False, "error": {"code": "expired_token"}}, status=410)
            if token == "invalid-token":
                return web.json_response({"ok": False, "error": {"code": "invalid_token"}}, status=401)
            if token == "unavailable-token":
                return web.json_response({"ok": False, "error": {"code": "share_unavailable"}}, status=403)
            if token == "db-down-token":
                # host_routes.public_minutes 读库异常：503 + code=unavailable。
                return web.json_response({"ok": False, "error": {"code": "unavailable"}}, status=503)
            if token == "no-minutes":
                return web.json_response({"ok": False, "error": {"code": "minutes_not_found"}}, status=404)
            if token == NOT_FOUND_WITH_MEETING:
                # 前瞻：404 错误体里带 meeting 时（服务端将来可这样给），空态也应显示已知时间。
                return web.json_response(
                    {"ok": False, "code": "minutes_not_found", "meeting": dict(MEETING)}, status=404
                )
            if token == "weird-title":
                weird = dict(MEETING, title='  产品/联调:周会*?"<>| 第二行\n')
                return web.json_response({"ok": True, "data": {"meeting": weird, "markdown": MARKDOWN}})
            if token == "flaky-token":
                seen = self.flaky.get(token, 0) + 1
                self.flaky[token] = seen
                if seen == 1:
                    return web.json_response({"ok": False, "error": {"code": "upstream_unavailable"}}, status=503)
                return web.json_response(good)
            return web.json_response({"ok": False, "error": {"code": "invalid_token"}}, status=404)

        app.router.add_get("/api/public/minutes/{token}", public_minutes)

        async def public_deck(request):
            token = request.match_info["token"]
            if token in (MEDIA_BOTH, DECK_ONLY):
                pages = 3
                return web.json_response({
                    "ok": True,
                    "code": 0,
                    "data": {
                        "deck": {"title": "产品联调周会演示稿", "pages": pages},
                        "pages": [
                            "/api/public/minutes/%s/deck/%d.jpg" % (token, i)
                            for i in range(1, pages + 1)
                        ],
                    },
                })
            if token == DECK_FOREIGN:
                # 服务端被污染/被替换时返回外部页图 → 页面必须丢弃，不能外链。
                return web.json_response({
                    "ok": True,
                    "data": {
                        "deck": {"title": "外部页图", "pages": 2},
                        "pages": ["https://evil.example/1.jpg", "//evil.example/2.jpg"],
                    },
                })
            if token == MEDIA_FLAKY:
                seen = self.flaky.get("deck", 0) + 1
                self.flaky["deck"] = seen
                if seen == 1:
                    return web.json_response({"ok": False, "code": "unavailable"}, status=503)
                return web.json_response({
                    "ok": True,
                    "data": {
                        "deck": {"title": "产品联调周会演示稿", "pages": 1},
                        "pages": ["/api/public/minutes/%s/deck/1.jpg" % token],
                    },
                })
            return web.json_response({"ok": False, "code": "deck_not_found"}, status=404)

        async def public_deck_page(request):
            # 页图本身也在 token 作用域内；测试只校验路径与存在性。
            return web.Response(body=PNG_1PX, content_type="image/png")

        async def public_recording(request):
            token = request.match_info["token"]
            if token in (MEDIA_BOTH, REC_ONLY):
                return web.Response(
                    body=FAKE_MP4,
                    content_type="video/mp4",
                    headers={"Accept-Ranges": "bytes"},
                )
            if token == MEDIA_FLAKY:
                seen = self.flaky.get("rec", 0) + 1
                self.flaky["rec"] = seen
                if seen == 1:
                    return web.json_response({"ok": False, "code": "unavailable"}, status=503)
                return web.Response(body=FAKE_MP4, content_type="video/mp4")
            return web.json_response({"ok": False, "code": "recording_not_found"}, status=404)

        app.router.add_get("/api/public/minutes/{token}/deck", public_deck)
        app.router.add_get("/api/public/minutes/{token}/deck/{page}", public_deck_page)
        app.router.add_get("/api/public/minutes/{token}/recording", public_recording)

        async def static(request):
            rel = request.match_info["path"]
            target = (WEB / rel).resolve()
            if not str(target).startswith(str(WEB.resolve())) or not target.is_file():
                return web.Response(status=404)
            return web.FileResponse(target)

        app.router.add_get("/{path:.*}", static)
        return app

    async def open(self, query):
        # 记录存储写入；control token 校验由静态断言覆盖，这里只确认页面不写任何键。
        await self.page.goto(self.base + "/after-meeting.html" + query)
        await self.page.wait_for_load_state("domcontentloaded")

    async def test_normal_renders_title_summary_and_transcript(self):
        await self.open("?t=" + GOOD_TOKEN)
        await expect(self.page.locator("#amTitle")).to_have_text("产品联调周会")
        await expect(self.page.locator("#amWhen")).to_contain_text("2026-12-11")
        # D6：就绪态仍展示正常日期范围（起–止），不能退化成占位/中性文案。
        await expect(self.page.locator("#amWhen")).to_contain_text(re.compile(r"\d{2}:\d{2}–\d{2}:\d{2}"))
        await expect(self.page.locator("#amWhen")).not_to_contain_text("正在读取")
        await expect(self.page.locator("#amHost")).to_have_text("主持人 · 李雷")
        await expect(self.page.locator("#amHost")).to_be_visible()
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amTabs")).to_be_visible()
        await expect(self.page.locator("#amPrint")).to_be_enabled()
        await expect(self.page.locator("#amDownload")).to_be_enabled()
        await expect(self.page.locator("#amCopy")).to_be_enabled()
        summary = self.page.locator("#amViewSummary")
        await expect(summary).to_be_visible()
        await expect(summary).to_contain_text("会议摘要")
        await expect(summary).to_contain_text("待办事项")
        await expect(summary).to_contain_text("确认由张伟跟进权限")
        self.assertNotIn(MEETING["id"], await self.page.content(), "页面不得暴露会议 id")
        await self.page.screenshot(path=str(SHOTS / "B2-01-normal.png"), full_page=True)

        await self.page.locator("#amTabTranscript").click()
        await expect(self.page.locator("#amViewSummary")).to_be_hidden()
        transcript = self.page.locator("#amViewTranscript")
        await expect(transcript).to_be_visible()
        await expect(transcript).to_contain_text("后端接口已经完成了百分之八十")
        await self.page.screenshot(path=str(SHOTS / "B2-02-transcript.png"), full_page=True)

    async def test_code_zero_backend_envelope_renders(self):
        # 真实后端 success body 是 {"code":0,"data":...}；页面必须兼容，不能进错误态。
        await self.open("?t=code-zero")
        await expect(self.page.locator("#amTitle")).to_have_text("产品联调周会")
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amViewSummary")).to_contain_text("会议摘要")
        self.assertEqual(self.errors, [])

    async def test_expired_and_invalid_tokens(self):
        for token, title, screenshot in (
                ("expired-token", "这个查看链接已过期", "B2-03-expired.png"),
                ("invalid-token", "这个查看链接已失效", None)):
            await self.open("?t=" + token)
            await expect(self.page.locator("#amStateTitle")).to_have_text(title)
            await expect(self.page.locator("#amTabs")).to_be_hidden()
            await expect(self.page.locator("#amRetry")).to_be_hidden()
            await expect(self.page.locator("#amPrint")).to_be_disabled()
            await expect(self.page.locator("#amDownload")).to_be_disabled()
            await expect(self.page.locator("#amCopy")).to_be_disabled()
            if screenshot:
                await self.page.screenshot(path=str(SHOTS / screenshot), full_page=True)

    async def test_share_unavailable_is_its_own_state(self):
        await self.open("?t=unavailable-token")
        await expect(self.page.locator("#amStateTitle")).to_have_text("这场会议暂未开放查看")
        await expect(self.page.locator("#amStateText")).to_contain_text("关闭了这场会议的分享")
        await expect(self.page.locator("#amRetry")).to_be_hidden()

    async def test_service_outage_is_not_read_as_share_closed(self):
        # 503 也可能来自读库失败（code=unavailable）：不能套「主办方关闭了分享」，
        # 否则客户会去联系主办方，而实际是服务暂时不可用、等一会就能看。
        await self.open("?t=db-down-token")
        await expect(self.page.locator("#amStateTitle")).to_have_text(
            "暂时无法查看这场会议的纪要，请稍后再试。")
        await expect(self.page.locator("#amStateText")).to_contain_text("纪要服务暂时不可用")
        await expect(self.page.locator("#amRetry")).to_be_visible()

    async def test_error_states_do_not_leave_meeting_time_loading(self):
        # D6：正文进入错误态后，会议时间头部必须中性化，不能停在“正在读取会议时间…”。
        for token, screenshot in (("invalid-token", "D6-invalid-token-header.png"), ("expired-token", None)):
            await self.open("?t=" + token)
            await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "error")
            await expect(self.page.locator("#amWhen")).to_have_text("会议时间不可用")
            await expect(self.page.locator("#amWhen")).not_to_contain_text("正在读取")
            if screenshot:
                await self.page.screenshot(path=str(SHOTS / screenshot), full_page=True)

    async def test_empty_states_do_not_leave_meeting_time_loading(self):
        # D6：服务端只说“没有纪要”（404 minutes_not_found，没有 meeting 数据）时，头部中性化。
        await self.open("?t=no-minutes")
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "empty")
        await expect(self.page.locator("#amWhen")).to_have_text("会议时间不可用")
        await expect(self.page.locator("#amWhen")).not_to_contain_text("正在读取")

    async def test_empty_minutes_keeps_known_meeting_range(self):
        # R35：空 markdown 但 applyMeeting 已拿到真实起止时间 → 客户仍能看到会议时间段。
        await self.open("?t=empty-minutes")
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "empty")
        await expect(self.page.locator("#amWhen")).to_contain_text("2026-12-11")
        await expect(self.page.locator("#amWhen")).to_contain_text(re.compile(r"\d{2}:\d{2}–\d{2}:\d{2}"))
        await expect(self.page.locator("#amWhen")).not_to_contain_text("会议时间不可用")
        await expect(self.page.locator("#amWhen")).not_to_contain_text("正在读取")
        # 正文仍是空纪要说明，复制链接保持停用。
        await expect(self.page.locator("#amStateTitle")).to_have_text("这场会议没有可查看的纪要")
        await expect(self.page.locator("#amCopy")).to_be_disabled()
        await self.page.screenshot(path=str(SHOTS / "R35-empty-known-range.png"), full_page=True)

    async def test_not_found_with_meeting_payload_keeps_known_range(self):
        # R36：404 minutes_not_found 带 meeting（同一有效 token）时，空态显示标题/主持人/时间。
        await self.open("?t=" + NOT_FOUND_WITH_MEETING)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "empty")
        await expect(self.page.locator("#amStateTitle")).to_have_text("这场会议没有可查看的纪要")
        await expect(self.page.locator("#amTitle")).to_have_text("产品联调周会")
        await expect(self.page.locator("#amHost")).to_have_text("主持人 · 李雷")
        await expect(self.page.locator("#amHost")).to_be_visible()
        await expect(self.page.locator("#amWhen")).to_contain_text("2026-12-11")
        await expect(self.page.locator("#amWhen")).not_to_contain_text("会议时间不可用")
        await expect(self.page.locator("#amWhen")).not_to_contain_text("正在读取")
        # 没有正文就不得放行下载/复制/打印。
        await expect(self.page.locator("#amCopy")).to_be_disabled()
        await expect(self.page.locator("#amDownload")).to_be_disabled()
        await self.page.screenshot(path=str(SHOTS / "R36-not-found-known-meeting.png"), full_page=True)

    async def test_empty_minutes_without_time_stays_neutral(self):
        # R35：没有真实 meeting 时间时只给中性文案，绝不编造日期。
        await self.open("?t=" + EMPTY_NO_TIME)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "empty")
        await expect(self.page.locator("#amWhen")).to_have_text("会议时间不可用")
        await expect(self.page.locator("#amWhen")).not_to_contain_text("2026")
        await expect(self.page.locator("#amWhen")).not_to_contain_text("正在读取")

    async def test_error_retry_into_empty_keeps_known_meeting_range(self):
        # R35 + D6：错误态先中性化；重试进入空纪要时头部恢复真实范围，而不是停在“不可用”。
        await self.open("?t=" + FLAKY_EMPTY)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "error")
        await expect(self.page.locator("#amWhen")).to_have_text("会议时间不可用")
        await self.page.locator("#amRetry").click()
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "empty")
        await expect(self.page.locator("#amWhen")).to_contain_text("2026-12-11")
        await expect(self.page.locator("#amWhen")).not_to_contain_text("会议时间不可用")

    async def test_network_error_keeps_meeting_time_neutral_then_recovers(self):
        # D6：网络错误（可重试）同样中性化；重试成功后头部恢复真实日期范围。
        await self.open("?t=flaky-token")
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "error")
        await expect(self.page.locator("#amWhen")).to_have_text("会议时间不可用")
        await self.page.locator("#amRetry").click()
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amWhen")).to_contain_text("2026-12-11")
        await expect(self.page.locator("#amWhen")).not_to_contain_text("正在读取")

    async def test_missing_token_is_incomplete_style(self):
        await self.open("")
        await expect(self.page.locator("#amStateTitle")).to_have_text("这个链接不完整")
        await expect(self.page.locator("#amStateText")).to_contain_text("这个链接不完整，请向会议主办方")
        await expect(self.page.locator("#amRetry")).to_be_hidden()
        # D6：缺参数分支保留自己的具体文案，不被通用的“会议时间不可用”覆盖。
        await expect(self.page.locator("#amWhen")).to_have_text("未提供会议链接")
        # D3：无 token 时复制链接也必须停用，否则会复制出一条打不开的地址。
        await expect(self.page.locator("#amCopy")).to_be_disabled()
        await self.page.screenshot(path=str(SHOTS / "D3-copy-disabled-no-token.png"), full_page=True)

    async def test_minutes_not_found(self):
        await self.open("?t=no-minutes")
        await expect(self.page.locator("#amStateTitle")).to_have_text("这场会议没有可查看的纪要")
        await expect(self.page.locator("#amPrint")).to_be_disabled()
        await expect(self.page.locator("#amCopy")).to_be_disabled()
        await self.page.screenshot(path=str(SHOTS / "B2-04-no-minutes.png"), full_page=True)

    async def test_empty_markdown_does_not_white_screen(self):
        await self.open("?t=empty-minutes")
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "empty")
        await expect(self.page.locator("#amStateTitle")).to_have_text("这场会议没有可查看的纪要")
        await expect(self.page.locator("#amSkeleton")).to_be_hidden()
        await expect(self.page.locator("#amCopy")).to_be_disabled()
        box = await self.page.locator(".am-card").bounding_box()
        self.assertIsNotNone(box)
        self.assertGreater(box["height"], 200, "空纪要时页面仍有可读状态区，不能白屏")

    async def test_network_error_retry_recovers(self):
        await self.open("?t=flaky-token")
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "error")
        await expect(self.page.locator("#amRetry")).to_be_visible()
        await expect(self.page.locator("#amCopy")).to_be_disabled()
        await self.page.locator("#amRetry").click()
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amTitle")).to_have_text("产品联调周会")
        await expect(self.page.locator("#amRetry")).to_be_hidden()
        await expect(self.page.locator("#amCopy")).to_be_enabled()

    async def test_print_media_hides_toolbar_and_shows_both_views(self):
        await self.open("?t=" + GOOD_TOKEN)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await self.page.emulate_media(media="print")
        await expect(self.page.locator("#amPrint")).to_be_hidden()
        await expect(self.page.locator("#amTabs")).to_be_hidden()
        await expect(self.page.locator("#amCopy")).to_be_hidden()
        await expect(self.page.locator("#amViewSummary")).to_be_visible()
        await expect(self.page.locator("#amViewTranscript")).to_be_visible()
        await expect(self.page.locator("#amViewTranscript")).to_contain_text("文字记录")
        await expect(self.page.locator("#amViewTranscript")).to_contain_text("后端接口已经完成了百分之八十")
        await self.page.screenshot(path=str(SHOTS / "B2-05-print.png"), full_page=True)
        await self.page.emulate_media(media="screen")

    async def test_internal_evidence_section_hidden_on_screen_and_print(self):
        # C1 隐私回归：真实生产纪要带「资料依据与缺口」，客户页屏幕/打印都不得显示。
        await self.open("?t=" + EVIDENCE_TOKEN)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        summary = self.page.locator("#amViewSummary")
        await expect(summary).to_contain_text("会议摘要")
        await expect(summary).to_contain_text("待办事项")
        await expect(summary).to_contain_text("确认由张伟跟进权限")
        evidence = self.page.locator("#amViewSummary .md-evidence")
        self.assertEqual(await evidence.count(), 1, "fixture 必须真实生成 .md-evidence 节点")
        await expect(evidence).to_be_hidden()
        self.assertEqual(
            "none", await evidence.evaluate("el => getComputedStyle(el).display"),
            "屏幕视图必须 display:none",
        )
        screen_text = await summary.inner_text()
        self.assertNotIn("资料依据与缺口", screen_text)
        self.assertNotIn("待补资料", screen_text)
        await self.page.screenshot(path=str(SHOTS / "C1-after-meeting-no-evidence.png"), full_page=True)

        # 文字记录仍正常（隐藏的是内部证据段，不影响转写）。
        await self.page.locator("#amTabTranscript").click()
        transcript = self.page.locator("#amViewTranscript")
        await expect(transcript).to_be_visible()
        await expect(transcript).to_contain_text("后端接口已经完成了百分之八十")
        self.assertEqual(await self.page.locator("#amViewTranscript .md-evidence").count(), 0)

        # 打印视图：两段全出，但内部证据段仍隐藏。
        await self.page.emulate_media(media="print")
        await expect(self.page.locator("#amViewSummary")).to_be_visible()
        await expect(self.page.locator("#amViewTranscript")).to_be_visible()
        await expect(evidence).to_be_hidden()
        self.assertEqual(
            "none", await evidence.evaluate("el => getComputedStyle(el).display"),
            "打印视图同样不得显示 .md-evidence",
        )
        print_text = await summary.inner_text()
        self.assertNotIn("资料依据与缺口", print_text)
        await self.page.screenshot(
            path=str(SHOTS / "C1-after-meeting-no-evidence-print.png"), full_page=True
        )
        await self.page.emulate_media(media="screen")
        self.assertEqual(self.errors, [])

    async def test_download_markdown_uses_blob_and_filename(self):
        await self.open("?t=" + GOOD_TOKEN)
        await expect(self.page.locator("#amDownload")).to_be_enabled()
        await self.page.evaluate(
            """() => {
                window.__amCapture = {};
                const original = URL.createObjectURL;
                URL.createObjectURL = function (blob) {
                    window.__amCapture.type = blob.type;
                    window.__amCapture.size = blob.size;
                    return original.call(URL, blob);
                };
                const click = HTMLAnchorElement.prototype.click;
                HTMLAnchorElement.prototype.click = function () {
                    window.__amCapture.name = this.download;
                    window.__amCapture.scheme = this.href.slice(0, 5);
                };
                window.__amRestore = () => { HTMLAnchorElement.prototype.click = click; };
            }"""
        )
        await self.page.locator("#amDownload").click()
        capture = await self.page.evaluate("() => window.__amCapture")
        await self.page.evaluate("() => window.__amRestore()")
        self.assertTrue(capture.get("name", "").endswith(".md"), capture)
        self.assertIn("text/markdown", capture.get("type", ""))
        self.assertGreater(capture.get("size", 0), 100)
        self.assertEqual(capture.get("scheme"), "blob:")

    async def test_copy_link_copies_current_url(self):
        await self.open("?t=" + GOOD_TOKEN)
        await self.page.bring_to_front()
        await self.page.locator("#amCopy").click()
        await expect(self.page.locator("#amCopy")).to_have_text("已复制链接")
        try:
            copied = await self.page.evaluate("() => navigator.clipboard.readText()")
        except Exception:
            return
        self.assertIn("after-meeting.html?t=" + GOOD_TOKEN, copied)

    async def test_copy_disabled_while_loading_then_enabled_on_ready(self):
        # D3：加载中也要停用，正文 ready 后才放行（用阻塞路由稳定观察 loading 态）。
        release = asyncio.Event()
        pattern = "**/api/public/minutes/%s" % GOOD_TOKEN

        async def hold(route):
            await release.wait()
            await route.continue_()

        await self.page.route(pattern, hold)
        await self.open("?t=" + GOOD_TOKEN)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "loading")
        await expect(self.page.locator("#amCopy")).to_be_disabled()
        release.set()
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amCopy")).to_be_enabled()

    async def test_disabled_copy_click_does_not_write_clipboard(self):
        # D3：错误态按钮即使被程序化点击，也不能复制坏链接、不能闪「已复制」。
        await self.open("")
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "error")
        await expect(self.page.locator("#amCopy")).to_be_disabled()
        copied = await self.page.evaluate(
            """async () => {
                try { await navigator.clipboard.writeText('SENTINEL-BEFORE'); } catch (err) {}
                document.getElementById('amCopy').click();
                try { return await navigator.clipboard.readText(); } catch (err) { return 'unreadable'; }
            }"""
        )
        self.assertIn(copied, ("SENTINEL-BEFORE", "unreadable"), "停用态点击不得改写剪贴板")
        await expect(self.page.locator("#amCopy")).to_have_text("复制本页链接")

    async def test_mobile_narrow_is_single_column(self):
        await self.page.set_viewport_size({"width": 390, "height": 844})
        await self.open("?t=" + GOOD_TOKEN)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        overflow = await self.page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
        self.assertLessEqual(overflow, 1, "窄屏不得横向溢出")
        tabs_width = await self.page.evaluate("() => document.getElementById('amTabs').getBoundingClientRect().width")
        card_width = await self.page.evaluate("() => Math.round(document.querySelector('.am-card').getBoundingClientRect().width)")
        self.assertGreater(tabs_width, card_width * 0.85, "窄屏 tab 占满可用宽度")
        await self.page.screenshot(path=str(SHOTS / "B2-06-mobile.png"), full_page=True)

    async def test_no_external_requests_no_console_token_no_page_errors(self):
        await self.open("?t=" + GOOD_TOKEN)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        external = [url for url in self.requests if not url.startswith(self.base)]
        self.assertEqual(external, [], "页面不得发起跨域请求")
        self.assertEqual([m for m in self.console if GOOD_TOKEN in m], [])
        self.assertEqual(self.errors, [])
        storage = await self.page.evaluate(
            "() => Object.keys({...localStorage, ...sessionStorage}).filter(k => k !== 'kunyu_theme')"
        )
        self.assertEqual(storage, [], "页面不得写业务/令牌类存储")

    async def test_body_has_no_control_token_reader(self):
        await self.open("?t=" + GOOD_TOKEN)
        has_reader = await self.page.evaluate(
            "() => typeof window.KunyuControlToken !== 'undefined' || typeof window.controlToken === 'function'"
        )
        self.assertFalse(has_reader, "客户版页面不加载 control-token.js")

    # ── B2b：会议资料（PPT）/ 会议录屏 ───────────────────────────
    async def test_media_both_renders_deck_and_recording(self):
        await self.open("?t=" + MEDIA_BOTH)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")

        deck = self.page.locator("#amDeckSection")
        await expect(deck).to_be_visible()
        await expect(deck).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amDeckHeading")).to_have_text("会议资料（PPT）")
        await expect(self.page.locator("#amDeckMeta")).to_have_text("产品联调周会演示稿 · 共 3 页")
        await expect(self.page.locator("#amDeckNote")).to_be_hidden()

        items = self.page.locator(".am-deck-item")
        self.assertEqual(await items.count(), 3)
        prefix = "/api/public/minutes/%s/deck/" % MEDIA_BOTH
        for i in range(3):
            href = await items.nth(i).get_attribute("href")
            self.assertTrue(href.startswith(prefix), href)
            self.assertEqual(await items.nth(i).get_attribute("target"), "_blank")
            self.assertIn("noopener", await items.nth(i).get_attribute("rel"))
            img = items.nth(i).locator("img")
            self.assertEqual(await img.get_attribute("src"), href)
            self.assertEqual(await img.get_attribute("loading"), "lazy")
            self.assertEqual(await img.get_attribute("alt"), "会议资料第 %d 页" % (i + 1))

        rec = self.page.locator("#amRecSection")
        await expect(rec).to_be_visible()
        await expect(rec).to_have_attribute("data-state", "ready")
        rec_url = "/api/public/minutes/%s/recording" % MEDIA_BOTH
        self.assertEqual(await self.page.locator("#amRecVideo").get_attribute("src"), rec_url)
        self.assertEqual(await self.page.locator("#amRecDownload").get_attribute("href"), rec_url)
        download_name = await self.page.locator("#amRecDownload").get_attribute("download")
        self.assertTrue(download_name.endswith(".mp4"), download_name)
        self.assertNotIn(MEDIA_BOTH, download_name, "下载文件名不得带 token")
        await expect(self.page.locator("#amRecBody")).to_be_visible()
        await expect(self.page.locator("#amDeckRetry")).to_be_hidden()
        await expect(self.page.locator("#amRecRetry")).to_be_hidden()
        await expect(self.page.locator("#amRecPrintNote")).to_be_hidden()

        # 页图请求只在同源 token 前缀下；不暴露内部 meeting id。
        page_requests = [u for u in self.requests if "/deck/" in u]
        for url in page_requests:
            self.assertTrue(url.startswith(self.base + prefix), url)
        self.assertNotIn(MEETING["id"], await self.page.content())
        external = [u for u in self.requests if not u.startswith(self.base)]
        self.assertEqual(external, [])
        self.assertEqual(self.errors, [])
        await self.page.screenshot(path=str(SHOTS / "B2b-01-media-1440.png"), full_page=True)

    async def test_deck_page_opens_in_new_tab(self):
        await self.open("?t=" + MEDIA_BOTH)
        await expect(self.page.locator("#amDeckSection")).to_have_attribute("data-state", "ready")
        async with self.page.expect_popup() as popup_info:
            await self.page.locator(".am-deck-item").first.click()
        popup = await popup_info.value
        await popup.wait_for_load_state("domcontentloaded")
        self.assertTrue(
            popup.url.startswith(self.base + "/api/public/minutes/%s/deck/1" % MEDIA_BOTH),
            popup.url,
        )
        await popup.close()

    async def test_recording_download_filename_has_no_token(self):
        await self.open("?t=" + MEDIA_BOTH)
        await expect(self.page.locator("#amRecSection")).to_have_attribute("data-state", "ready")
        async with self.page.expect_download() as download_info:
            await self.page.locator("#amRecDownload").click()
        download = await download_info.value
        name = download.suggested_filename
        self.assertTrue(name.endswith(".mp4"), name)
        self.assertNotIn(MEDIA_BOTH, name, "下载文件名不得带 token")

    async def test_media_absent_states_have_no_fake_links(self):
        await self.open("?t=" + MEDIA_NONE)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amDeckSection")).to_be_visible()
        await expect(self.page.locator("#amDeckSection")).to_have_attribute("data-state", "empty")
        await expect(self.page.locator("#amDeckNote")).to_have_text("本场未提供 PPT")
        await expect(self.page.locator("#amDeckHint")).to_contain_text("主办方没有为这场会议上传演示资料")
        self.assertEqual(await self.page.locator("#amDeckGrid img").count(), 0)
        await expect(self.page.locator("#amDeckGrid")).to_be_hidden()
        await expect(self.page.locator("#amDeckMeta")).to_be_hidden()
        await expect(self.page.locator("#amDeckRetry")).to_be_hidden()

        rec = self.page.locator("#amRecSection")
        await expect(rec).to_be_visible()
        await expect(rec).to_have_attribute("data-state", "empty")
        await expect(self.page.locator("#amRecNote")).to_have_text("录屏待生成/待接入")
        await expect(self.page.locator("#amRecHint")).to_contain_text("尚未生成或尚未接入")
        self.assertIsNone(await self.page.locator("#amRecVideo").get_attribute("src"))
        await expect(self.page.locator("#amRecBody")).to_be_hidden()
        await expect(self.page.locator("#amRecPrintNote")).to_be_hidden()
        await expect(self.page.locator("#amRecRetry")).to_be_hidden()
        self.assertEqual(await self.page.locator("a[href*='/recording']").count(), 0)
        self.assertEqual(await self.page.locator("a[href*='/deck/']").count(), 0)
        self.assertNotIn(MEETING["id"], await self.page.content())
        await self.page.screenshot(path=str(SHOTS / "B2b-02-none-1440.png"), full_page=True)

    async def test_media_sections_are_independent(self):
        await self.open("?t=" + DECK_ONLY)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amDeckSection")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amRecSection")).to_have_attribute("data-state", "empty")
        await expect(self.page.locator("#amRecNote")).to_have_text("录屏待生成/待接入")
        self.assertIsNone(await self.page.locator("#amRecVideo").get_attribute("src"))

        await self.open("?t=" + REC_ONLY)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amDeckSection")).to_have_attribute("data-state", "empty")
        await expect(self.page.locator("#amDeckNote")).to_have_text("本场未提供 PPT")
        await expect(self.page.locator("#amDeckGrid img")).to_be_hidden()
        await expect(self.page.locator("#amRecSection")).to_have_attribute("data-state", "ready")
        self.assertEqual(
            await self.page.locator("#amRecVideo").get_attribute("src"),
            "/api/public/minutes/%s/recording" % REC_ONLY,
        )

    async def test_media_server_error_retry_recovers(self):
        await self.open("?t=" + MEDIA_FLAKY)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amDeckSection")).to_have_attribute("data-state", "error")
        await expect(self.page.locator("#amDeckRetry")).to_be_visible()
        await expect(self.page.locator("#amRecSection")).to_have_attribute("data-state", "error")
        await expect(self.page.locator("#amRecRetry")).to_be_visible()
        # 单区重试不崩、且各恢复各的
        await self.page.locator("#amDeckRetry").click()
        await expect(self.page.locator("#amDeckSection")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amDeckRetry")).to_be_hidden()
        await self.page.locator("#amRecRetry").click()
        await expect(self.page.locator("#amRecSection")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amRecRetry")).to_be_hidden()
        self.assertEqual(self.errors, [])

    async def test_media_network_abort_is_recoverable(self):
        deck_pattern = "**/api/public/minutes/%s/deck" % MEDIA_BOTH
        rec_pattern = "**/api/public/minutes/%s/recording" % MEDIA_BOTH

        async def abort(route):
            await route.abort()

        await self.page.route(deck_pattern, abort)
        await self.page.route(rec_pattern, abort)
        await self.open("?t=" + MEDIA_BOTH)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amDeckSection")).to_have_attribute("data-state", "error")
        await expect(self.page.locator("#amRecSection")).to_have_attribute("data-state", "error")
        await expect(self.page.locator("#amDeckRetry")).to_be_visible()
        await expect(self.page.locator("#amRecRetry")).to_be_visible()
        self.assertEqual(self.errors, [], "网络中断不得抛页面异常")

        await self.page.unroute(deck_pattern)
        await self.page.unroute(rec_pattern)
        await self.page.locator("#amDeckRetry").click()
        await self.page.locator("#amRecRetry").click()
        await expect(self.page.locator("#amDeckSection")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amRecSection")).to_have_attribute("data-state", "ready")

    async def test_deck_page_urls_must_stay_token_scoped(self):
        await self.open("?t=" + DECK_FOREIGN)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amDeckSection")).to_have_attribute("data-state", "empty")
        await expect(self.page.locator("#amDeckNote")).to_have_text("本场未提供 PPT")
        self.assertEqual(await self.page.locator("#amDeckGrid img").count(), 0)
        self.assertNotIn("evil.example", await self.page.content())
        external = [u for u in self.requests if not u.startswith(self.base)]
        self.assertEqual(external, [], "外部页图不得被请求")

    async def test_print_keeps_media_summary_without_video_or_grid(self):
        await self.open("?t=" + MEDIA_BOTH)
        await expect(self.page.locator("#amDeckSection")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amRecSection")).to_have_attribute("data-state", "ready")
        await self.page.emulate_media(media="print")
        await expect(self.page.locator("#amDeckHeading")).to_be_visible()
        await expect(self.page.locator("#amDeckMeta")).to_be_visible()
        await expect(self.page.locator("#amDeckGrid")).to_be_hidden()
        await expect(self.page.locator("#amRecBody")).to_be_hidden()
        await expect(self.page.locator("#amRecPrintNote")).to_be_visible()
        await expect(self.page.locator("#amRecVideo")).to_be_hidden()
        await expect(self.page.locator("#amRecDownload")).to_be_hidden()
        await expect(self.page.locator("#amDeckRetry")).to_be_hidden()
        await expect(self.page.locator("#amRecRetry")).to_be_hidden()
        await expect(self.page.locator("#amViewSummary")).to_be_visible()
        await expect(self.page.locator("#amViewTranscript")).to_be_visible()
        await self.page.screenshot(path=str(SHOTS / "B2b-05-print.png"), full_page=True)
        await self.page.emulate_media(media="screen")

    async def test_media_mobile_two_columns_no_overflow(self):
        await self.page.set_viewport_size({"width": 390, "height": 844})
        await self.open("?t=" + MEDIA_BOTH)
        await expect(self.page.locator("#amDeckSection")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amRecSection")).to_have_attribute("data-state", "ready")
        columns = await self.page.evaluate(
            "() => getComputedStyle(document.getElementById('amDeckGrid')).gridTemplateColumns.split(' ').length"
        )
        self.assertEqual(columns, 2, "窄屏页图必须 2 列")
        overflow = await self.page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
        self.assertLessEqual(overflow, 1, "窄屏不得横向溢出")
        video_width = await self.page.evaluate(
            "() => Math.round(document.getElementById('amRecVideo').getBoundingClientRect().width)"
        )
        card_width = await self.page.evaluate(
            "() => Math.round(document.querySelector('.am-card').getBoundingClientRect().width)"
        )
        self.assertLessEqual(video_width, card_width)
        await self.page.screenshot(path=str(SHOTS / "B2b-03-media-390.png"), full_page=True)

    async def test_media_absent_mobile_has_no_overflow(self):
        await self.page.set_viewport_size({"width": 390, "height": 844})
        await self.open("?t=" + MEDIA_NONE)
        await expect(self.page.locator("#amDeckSection")).to_have_attribute("data-state", "empty")
        await expect(self.page.locator("#amRecSection")).to_have_attribute("data-state", "empty")
        overflow = await self.page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
        self.assertLessEqual(overflow, 1)
        await self.page.screenshot(path=str(SHOTS / "B2b-04-none-390.png"), full_page=True)


if __name__ == "__main__":
    unittest.main()
