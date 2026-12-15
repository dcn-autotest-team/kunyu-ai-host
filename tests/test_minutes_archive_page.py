"""#340/#345 纪要页：归档包下载入口 + minutes_not_found 空态。

真 Chromium + 本机 aiohttp 假外壳：归档 200 用真 zip 字节与真
Content-Disposition，404 用后端同样的 `{"code":"not_found"}`；
纪要 404 用 #399 的 `minutes_not_found` 语义，200 仍返回 markdown。
"""
import asyncio
import io
import os
import unittest
import zipfile
from pathlib import Path
from urllib.parse import quote, urlsplit

try:
    from aiohttp import web
    from playwright.async_api import async_playwright, expect
except Exception:  # pragma: no cover - 缺依赖时整个浏览器模块跳过
    web = None
    async_playwright = expect = None

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"

GOOD_FILE = "20261215-090000-000001.md"
GOOD_MID = "host-archive-340"
BAD_FILE = "20261215-100000-000002.md"
BAD_MID = "host-no-archive-340"
BUSY_MID = "host-archive-busy-340"

MARKDOWN = "# 产品联调周会\n\n## 结论\n- 权限联调通过\n"
ARCHIVE_NAME = "2026-12-15_产品联调周会.zip"
ASCII_NAME = "2026-12-15_product-weekly.zip"


def _item(file_name, meeting_id, clock, latest=False):
    return {
        "meeting_id": meeting_id, "title": "产品联调周会", "status": "closed",
        "file": file_name, "mtime": 1765764000, "time": "12-15 " + clock,
        "date": "2026-12-15", "clock": clock, "size": 1000, "duration_s": 3600,
        "agenda": ["项目进展"], "latest": latest,
    }


ITEMS = [
    _item(GOOD_FILE, GOOD_MID, "09:00", latest=True),
    _item(BAD_FILE, BAD_MID, "10:00"),
]


def _archive_bytes():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("README.txt", "缺件：minutes.pdf（服务端没有 pandoc）\n")
        bundle.writestr("minutes.md", MARKDOWN)
        bundle.writestr("todos.csv", "序号,待办,负责人,截止,状态\n")
    return buffer.getvalue()


@unittest.skipIf(web is None or async_playwright is None, "aiohttp/playwright 未安装")
class MinutesArchivePageTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # mode: normal | no_minutes | no_list | busy
        self.mode = "normal"
        self.errors = []
        self.downloads = []
        self.requests = []
        self.runner = web.AppRunner(self._build_app())
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.addAsyncCleanup(self.runner.cleanup)
        sock = site._server.sockets[0]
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
        self.addAsyncCleanup(self.context.close)
        self.page = await self.context.new_page()
        self.page.set_default_timeout(10000)
        self.page.on("pageerror", lambda err: self.errors.append(str(err)))
        self.page.on("download", lambda download: self.downloads.append(download))
        self.page.on("request", lambda req: self.requests.append((req.method, req.url)))

    def _build_app(self):
        app = web.Application()

        async def minutes_list(request):
            if self.mode == "no_list":
                return web.json_response({"code": "unavailable"}, status=503)
            items = [] if self.mode == "no_minutes" else ITEMS
            return web.json_response({"code": 0, "data": {"items": items}})

        async def minutes_doc(request):
            file_name = request.query.get("file")
            if file_name is not None:
                if file_name in (GOOD_FILE, BAD_FILE):
                    return web.Response(text=MARKDOWN, content_type="text/markdown")
                return web.json_response(
                    {"code": "not_found", "message": "minutes not ready"}, status=404)
            if self.mode == "no_minutes":
                return web.json_response(
                    {"code": "minutes_not_found", "message": "还没有已生成纪要的会议"},
                    status=404)
            return web.Response(text=MARKDOWN, content_type="text/markdown", headers={
                "X-Minutes-Meeting-Id": GOOD_MID,
                "X-Minutes-File": GOOD_FILE,
            })

        async def archive(request):
            meeting_id = request.query.get("meeting_id")
            if meeting_id == GOOD_MID and self.mode == "busy":
                return web.json_response(
                    {"code": "busy", "message": "正在生成另一个归档包"}, status=429)
            if meeting_id == GOOD_MID:
                if self.mode == "slow":
                    await asyncio.sleep(0.4)
                headers = {"Content-Type": "application/zip",
                           "X-Archive-Missing-Items": "1"}
                if self.mode == "plain_disposition":
                    headers["Content-Disposition"] = (
                        'attachment; filename="%s"' % ASCII_NAME)
                elif self.mode != "no_disposition":
                    headers["Content-Disposition"] = (
                        'attachment; filename="%s"; '
                        "filename*=UTF-8''%s" % (ASCII_NAME, quote(ARCHIVE_NAME, safe="")))
                return web.Response(body=_archive_bytes(), headers=headers)
            if meeting_id == BAD_MID:
                return web.json_response(
                    {"code": "not_found", "message": "找不到这场会议的归档来源"}, status=404)
            return web.json_response({"code": "invalid", "message": "invalid"}, status=400)

        async def speaker_labels(request):
            return web.json_response({"code": 0, "data": []})

        async def actions(request):
            return web.json_response({"code": "not_found", "message": "no actions"}, status=404)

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

        app.router.add_get("/api/host/minutes/list", minutes_list)
        app.router.add_get("/api/host/minutes", minutes_doc)
        app.router.add_get("/api/host/minutes/archive", archive)
        app.router.add_get("/api/host/speaker-labels", speaker_labels)
        app.router.add_get("/api/host/minutes/actions", actions)
        app.router.add_get("/api/host/status", status)
        app.router.add_get("/api/show/state", show_state)
        app.router.add_get("/{path:.*}", static)
        return app

    async def open_file(self, file_name, viewport=None):
        if viewport:
            await self.page.set_viewport_size(viewport)
        await self.page.goto(self.base + "/minutes.html?file=" + quote(file_name))
        await expect(self.page.locator("#paperBody .md-doc")).to_be_visible()
        await expect(self.page.locator("#downloadArchive")).to_be_enabled()

    async def test_archive_200_downloads_zip_with_header_filename(self):
        self.mode = "normal"
        await self.open_file(GOOD_FILE)
        before = len(self.downloads)
        async with self.page.expect_download() as info:
            await self.page.locator("#downloadArchive").click()
        download = await info.value
        self.assertEqual(download.suggested_filename, ARCHIVE_NAME,
                         "文件名应取 Content-Disposition 的 filename*")
        self.assertEqual(len(self.downloads), before + 1)
        archive_request = [url for method, url in self.requests
                           if urlsplit(url).path == "/api/host/minutes/archive"]
        self.assertEqual(len(archive_request), 1)
        self.assertIn("meeting_id=" + GOOD_MID, archive_request[0], "必须带当前这场会的 meeting_id")
        await expect(self.page.locator("#copyToast")).to_contain_text("README.txt")
        with zipfile.ZipFile(await download.path()) as bundle:
            names = bundle.namelist()
        self.assertIn("README.txt", names)
        self.assertIn("minutes.md", names)
        self.assertIn("todos.csv", names)
        await expect(self.page.locator("#downloadArchive")).to_be_enabled()
        await expect(self.page.locator("#archiveState")).to_be_hidden()
        self.assertEqual(self.errors, [])

    async def test_archive_404_shows_no_archive_empty_state_without_losing_document(self):
        self.mode = "normal"
        await self.open_file(BAD_FILE)
        before = len(self.downloads)
        await self.page.locator("#downloadArchive").click()
        await expect(self.page.locator("#archiveState")).to_be_visible()
        await expect(self.page.locator("#archiveStateTitle")).to_have_text("本场没有可下载的归档")
        await expect(self.page.locator("#archiveStateNote")).to_contain_text("纪要正文仍可正常阅读")
        self.assertEqual(len(self.downloads), before, "404 不得触发下载")
        await expect(self.page.locator("#paperBody .md-doc")).to_be_visible()
        await expect(self.page.locator("#downloadArchive")).to_be_enabled()
        self.assertEqual(self.errors, [])


    async def test_archive_plain_filename_is_used(self):
        self.mode = "plain_disposition"
        await self.open_file(GOOD_FILE)
        async with self.page.expect_download() as info:
            await self.page.locator("#downloadArchive").click()
        self.assertEqual((await info.value).suggested_filename, ASCII_NAME)
        self.assertEqual(self.errors, [])

    async def test_archive_without_disposition_falls_back_to_meeting_name(self):
        self.mode = "no_disposition"
        await self.open_file(GOOD_FILE)
        async with self.page.expect_download() as info:
            await self.page.locator("#downloadArchive").click()
        self.assertEqual((await info.value).suggested_filename,
                         "kunyu-archive-%s.zip" % GOOD_MID)
        self.assertEqual(self.errors, [])

    async def test_minutes_404_minutes_not_found_is_empty_state(self):
        self.mode = "no_minutes"
        await self.page.goto(self.base + "/minutes.html")
        await expect(self.page.locator("#paperBody .empty")).to_be_visible()
        await expect(self.page.locator("#paperBody .empty h3")).to_have_text("本场还没有纪要")
        await expect(self.page.locator("#archiveState")).to_be_hidden()
        await expect(self.page.locator("#downloadArchive")).to_be_disabled()
        # 必须是缺省请求（无 file 参数）才触发 #399 的 minutes_not_found。
        bare = [url for method, url in self.requests
                if urlsplit(url).path == "/api/host/minutes" and not urlsplit(url).query]
        self.assertEqual(len(bare), 1, "无纪要时应请求缺省 /api/host/minutes")
        self.assertEqual(await self.page.locator("#copyToast.is-visible").count(), 0,
                         "空态不得冒错误 toast")
        self.assertEqual(self.errors, [])

    async def test_other_minutes_404_stays_an_error_not_empty_state(self):
        self.mode = "normal"
        await self.page.goto(self.base + "/minutes.html?file=missing.md")
        await expect(self.page.locator("#paperBody .empty h3")).to_have_text("这份纪要读取失败")
        self.assertNotIn("本场还没有纪要", await self.page.locator("#paperBody").inner_text())
        self.assertEqual(self.errors, [])

    async def test_minutes_200_keeps_normal_document_and_enables_archive(self):
        self.mode = "normal"
        await self.open_file(GOOD_FILE)
        await expect(self.page.locator("#paperBody .md-doc")).to_contain_text("权限联调通过")
        self.assertIn("会议纪要", await self.page.title())
        await expect(self.page.locator("#downloadArchive")).to_be_enabled()
        self.assertEqual(self.errors, [])

    async def test_latest_document_uses_response_meeting_id_when_list_is_down(self):
        self.mode = "no_list"
        await self.page.goto(self.base + "/minutes.html")
        await expect(self.page.locator("#paperBody .md-doc")).to_be_visible()
        await expect(self.page.locator("#downloadArchive")).to_be_enabled()
        archive_request = [url for method, url in self.requests
                           if urlsplit(url).path == "/api/host/minutes/archive"]
        self.assertEqual(archive_request, [], "未点击前不得请求归档")
        self.assertEqual(self.errors, [])

    async def test_archive_429_is_actionable_and_restores_button(self):
        self.mode = "busy"
        await self.open_file(GOOD_FILE)
        await self.page.locator("#downloadArchive").click()
        await expect(self.page.locator("#copyToast")).to_contain_text("稍后重试")
        await expect(self.page.locator("#downloadArchive")).to_be_enabled()
        self.assertEqual(await self.page.locator("#downloadArchiveLabel").inner_text(), "下载归档包")
        self.assertEqual(self.errors, [])

    async def test_archive_network_failure_is_actionable(self):
        self.mode = "normal"
        await self.open_file(GOOD_FILE)

        async def abort(route):
            await route.abort()

        await self.page.route("**/api/host/minutes/archive**", abort)
        await self.page.locator("#downloadArchive").click()
        await expect(self.page.locator("#copyToast")).to_contain_text("检查网络")
        await expect(self.page.locator("#downloadArchive")).to_be_enabled()
        await self.page.unroute("**/api/host/minutes/archive**", abort)
        self.assertEqual(self.errors, [])

    async def test_button_is_disabled_while_archive_is_building(self):
        self.mode = "slow"
        await self.open_file(GOOD_FILE)
        button = self.page.locator("#downloadArchive")
        async with self.page.expect_download() as info:
            await button.click()
            await expect(button).to_be_disabled()
            await expect(self.page.locator("#downloadArchiveLabel")).to_have_text("正在打包…")
            await expect(button).to_have_attribute("aria-busy", "true")
        self.assertEqual((await info.value).suggested_filename, ARCHIVE_NAME)
        await expect(self.page.locator("#downloadArchiveLabel")).to_have_text("下载归档包")
        self.assertEqual(self.errors, [])

    async def test_mobile_390_archive_control_is_usable(self):
        self.mode = "normal"
        await self.open_file(GOOD_FILE, viewport={"width": 390, "height": 844})
        button = self.page.locator("#downloadArchive")
        overflow = await self.page.evaluate(
            "() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth)"
            " - window.innerWidth")
        self.assertLessEqual(overflow, 1, "移动端不得横向溢出: %s" % overflow)
        box = await button.bounding_box()
        self.assertGreaterEqual(box["height"], 44, "移动端下载归档包按钮高度需 ≥44")
        async with self.page.expect_download() as info:
            await button.click()
        self.assertEqual((await info.value).suggested_filename, ARCHIVE_NAME)
        self.assertEqual(self.errors, [])


class MinutesArchiveStaticTest(unittest.TestCase):
    """页面契约：按钮、缺省 id、404 空态与缺件提示字面量。"""

    def setUp(self):
        self.html = (WEB / "minutes.html").read_text(encoding="utf-8")

    def test_archive_button_and_endpoint_contract(self):
        self.assertIn('id="downloadArchive"', self.html)
        self.assertIn("下载归档包", self.html)
        self.assertIn("'/api/host/minutes/archive?meeting_id=' + encodeURIComponent(meetingId)",
                      self.html)
        self.assertIn("archiveButton.disabled = archiveBusy || !archiveMeetingId", self.html)
        self.assertIn("'正在打包…'", self.html)
        self.assertIn("kunyu-archive-", self.html)
        self.assertIn("Content-Disposition", self.html)
        self.assertIn("filename\\*", self.html)
        self.assertIn("X-Archive-Missing-Items", self.html)
        self.assertIn("缺件项已写在包内 README.txt", self.html)

    def test_404_semantics_are_distinct(self):
        self.assertIn("本场没有可下载的归档", self.html)
        self.assertIn("本场还没有纪要", self.html)
        self.assertIn("'minutes_not_found'", self.html)
        self.assertIn("response.status === 404", self.html)
        self.assertNotIn("throw new Error('本场还没有纪要", self.html,
                         "空态不能用异常路径实现")


if __name__ == "__main__":
    unittest.main()
