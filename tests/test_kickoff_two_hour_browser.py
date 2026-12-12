"""Exercise the rehearsal handoff without touching the live stage."""
import json
import os
import unittest
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright, expect
except ImportError:
    sync_playwright = None

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipIf(sync_playwright is None, "Playwright is required")
class TwoHourAgenda(unittest.TestCase):
    def test_template_edit_export_and_director_import(self):
        with sync_playwright() as pw:
            exe = os.environ.get("KUNYU_TEST_CHROMIUM")
            browser = pw.chromium.launch(args=["--no-sandbox"], **({"executable_path": exe} if exe else {}))
            try:
                for width in (390, 1440):
                    with self.subTest(width=width):
                        ctx = browser.new_context(viewport={"width": width, "height": 900}, offline=True)
                        try:
                            errors, external = [], []
                            page = ctx.new_page()
                            page.on("pageerror", lambda err: errors.append(str(err)))
                            page.on("request", lambda req: external.append(req.method) if req.url.startswith(("http:", "https:", "ws:", "wss:")) else None)
                            page.on("websocket", lambda ws: external.append("WebSocket"))
                            page.goto((ROOT / "web/kickoff.html").as_uri())
                            expect(page.locator("#total-duration")).to_have_text("180 分钟")
                            page.get_by_role("button", name="编排节目单").click()
                            choices = page.get_by_role("combobox", name="节目单模板")
                            self.assertIn("年度启动会 · 120 分钟", choices.locator("option").all_text_contents())
                            choices.select_option(label="年度启动会 · 120 分钟")
                            # Displaying a choice must not apply it to the existing rundown.
                            expect(page.locator("#total-duration")).to_have_text("180 分钟")
                            page.get_by_role("button", name="使用这个模板").click()
                            page.locator("dialog.ma-confirm[open] [data-a=no]").click()
                            expect(page.locator("#total-duration")).to_have_text("180 分钟")
                            page.get_by_role("button", name="使用这个模板").click()
                            page.locator("dialog.ma-confirm[open] [data-a=yes]").click()
                            expect(page.locator("#total-duration")).to_have_text("120 分钟")
                            page.get_by_role("button", name="2，领导致辞", exact=False).click()
                            page.locator("#edit-title").fill("测试：议程确认")
                            page.locator("#edit-minutes").fill("13")
                            page.locator("#edit-form button[type=submit]").click()
                            expect(page.locator("#total-duration")).to_have_text("121 分钟")
                            page.get_by_text("节目单备份", exact=True).click()
                            with page.expect_download() as export:
                                page.get_by_role("button", name="导出备份").click()
                            payload = Path(export.value.path()).read_bytes()
                            plan = json.loads(payload)
                            self.assertEqual(sum(x["minutes"] for x in plan["cues"]),121)
                            self.assertEqual(len([x for x in plan["cues"] if x["kind"] == "qa"]),1)
                            page.reload()
                            expect(page.locator("#total-duration")).to_have_text("180 分钟")
                            page.locator("#plan-import").set_input_files({"name":"议程.json","mimeType":"application/json","buffer":payload})
                            page.locator("dialog.ma-confirm[open] [data-a=yes]").click()
                            expect(page.locator("#total-duration")).to_have_text("121 分钟")
                            expect(page.get_by_role("button", name="2，测试：议程确认", exact=False)).to_be_visible()
                            expect(page.locator("#take-button")).to_be_disabled()
                            expect(page.locator("#program-panel")).to_contain_text("等待开场")
                            self.assertEqual((errors, external), ([], []))
                        finally:
                            ctx.close()
            finally:
                browser.close()
