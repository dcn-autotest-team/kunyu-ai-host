"""#371 彩排台编排模式未保存环节的离开保护。

静态契约 + 真实 Chromium（390/1440）证据，服务器用 ``scripts/rehearsal_server.py``
（端口随机、状态目录在临时目录，不碰 8010 生产实例）。

覆盖：
1. 干净页面不拦（原生 beforeunload 未 preventDefault，导航无确认框）；
2. 保存后不拦（edits 已清空）；
3. 有未保存环节：原生 beforeunload 被拦；取消导航留在原页且改动还在；确认后离开；
4. 页面内链接：应用内确认框可键盘取消（Esc），确认后只弹一次（不再追加原生确认）；
5. 未保存改动刷新：确认后草稿仍按原行为恢复。
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHOTS = ROOT / "test-artifacts" / "product" / "kickoff-unsaved-371"

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:  # pragma: no cover - Playwright 只在 150/本机开发环境有
    sync_playwright = None


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


class LeaveGuardStaticContract(unittest.TestCase):
    def test_guard_covers_dirty_local_edits_only(self):
        js = _read("web/assets/js/kickoff-app.js")
        for marker in (
            "let leaving = false",
            "if (leaving || !edits.size) return;",
            "event.preventDefault();",
            "event.returnValue = unsavedLeaveText",
            "document.addEventListener('click'",
            "stopImmediatePropagation()",
            "KunyuDialog.ask('离开当前页面？'",
            "link.matches('.kt-flow-next,[data-next-key]')",
            "location.assign(url.href)",
        ):
            self.assertIn(marker, js)
        # 交接/保存路径必须放行，避免确认两次。
        self.assertEqual(js.count("leaving = true;"), 3)
        page = _read("web/kickoff.html")
        self.assertIn("kickoff-app.js?v=20261215-unsaved-guard", page)


@unittest.skipIf(sync_playwright is None, "Playwright is required for leave-guard evidence")
class LeaveGuardBrowserEvidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        base = Path(cls.tmp.name)
        cls.port = _free_port()
        env = dict(os.environ)
        env["KUNYU_REHEARSAL_ROOT"] = str(base / "plans")
        cls.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "scripts" / "rehearsal_server.py"),
             "--port", str(cls.port), "--no-tls", "--state-dir", str(base / "state")],
            cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
        cls.addClassCleanup(cls._stop_server)
        cls.base = "http://127.0.0.1:%d" % cls.port
        cls._wait_server()
        SHOTS.mkdir(parents=True, exist_ok=True)
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(args=["--no-sandbox"])
        cls.addClassCleanup(cls.browser.close)

    @classmethod
    def _stop_server(cls):
        proc = getattr(cls, "proc", None)
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()

    @classmethod
    def _wait_server(cls):
        deadline = time.time() + 15
        while time.time() < deadline:
            if cls.proc.poll() is not None:
                raise RuntimeError("rehearsal_server exited: %s" %
                                   (cls.proc.stderr.read().decode() if cls.proc.stderr else ""))
            try:
                urllib.request.urlopen(cls.base + "/kickoff.html", timeout=1).read()
                return
            except Exception:
                time.sleep(0.1)
        raise RuntimeError("rehearsal_server did not start")

    def _context(self, width: int):
        ctx = self.browser.new_context(
            viewport={"width": width, "height": 844 if width < 500 else 900})
        self.addCleanup(ctx.close)
        return ctx

    def _page(self, width: int, *, query="?edit=1"):
        ctx = self._context(width)
        page = ctx.new_page()
        page.goto(self.base + "/kickoff.html" + query)
        page.wait_for_function("window.KunyuKickoffCore && window.KunyuDialog")
        expect(page.locator("#edit-content")).to_be_enabled()
        return page

    @staticmethod
    def _beforeunload(page):
        return page.evaluate("""() => {
            const event = new Event('beforeunload', {cancelable: true});
            window.dispatchEvent(event);
            return {prevented: event.defaultPrevented};
        }""")

    @staticmethod
    def _track_dialogs(page, decision):
        seen = []

        def handler(dialog):
            seen.append({"type": dialog.type, "message": dialog.message})
            getattr(dialog, decision)()

        page.once("dialog", handler)
        return seen

    @staticmethod
    def _dirty(page, token):
        field = page.locator("#edit-content")
        value = field.input_value()
        field.fill(value + token)
        expect(page.locator("#notice")).to_contain_text("当前环节有未保存的修改")
        expect(page.locator("#edit-form button[type=submit]")).to_be_enabled()
        return field.input_value()

    @staticmethod
    def _dirty_marks(page):
        return page.evaluate("""() => ({
            notice: document.querySelector('#notice').textContent.trim(),
            saveDisabled: document.querySelector('#edit-form button[type=submit]').disabled,
            badge: document.querySelector('#local-draft-status')?.textContent.trim() || '',
            url: location.pathname,
        })""")

    def _navigate(self, page, target):
        try:
            page.evaluate("href => location.assign(href)", target)
        except Exception:
            # 确认离开后执行上下文会被销毁；最终用 URL 断言结果。
            pass
        page.wait_for_timeout(300)

    def _reload(self, page):
        try:
            page.evaluate("location.reload()")
        except Exception:
            # 确认离开后执行上下文会被销毁；随后等页面重新就绪。
            pass
        page.wait_for_timeout(300)

    def test_clean_page_does_not_warn(self):
        for width in (390, 1440):
            page = self._page(width)
            self.assertFalse(self._beforeunload(page)["prevented"])
            seen = self._track_dialogs(page, "accept")
            self._navigate(page, "/history.html")
            self.assertEqual(seen, [])
            self.assertTrue(page.url.endswith("/history.html"))

    def test_saved_edit_does_not_warn(self):
        for width in (390, 1440):
            page = self._page(width)
            self._dirty(page, " QA-371-已保存")
            page.locator("#edit-form button[type=submit]").click()
            expect(page.locator("#notice")).to_contain_text("已保存修改")
            expect(page.locator("#edit-form button[type=submit]")).to_be_disabled()
            self.assertFalse(self._beforeunload(page)["prevented"])
            seen = self._track_dialogs(page, "accept")
            self._navigate(page, "/history.html")
            self.assertEqual(seen, [])

    def test_dirty_edit_native_beforeunload_cancel_keeps_confirm_leaves(self):
        for width in (390, 1440):
            page = self._page(width)
            token = " QA-R11-未保存-390" if width == 390 else " QA-R11-未保存-1440"
            self._dirty(page, token)
            evidence = {"viewport": width, "before": self._dirty_marks(page)}

            native = self._beforeunload(page)
            evidence["beforeunloadPrevented"] = native["prevented"]
            self.assertTrue(native["prevented"])

            # 真实导航 + 取消：留在原页，改动仍在。
            seen = self._track_dialogs(page, "dismiss")
            self._navigate(page, "/history.html")
            evidence["cancelDialogs"] = seen
            evidence["afterCancel"] = self._dirty_marks(page)
            page.screenshot(path=str(SHOTS / f"{width}-dirty-cancel-keeps.png"), full_page=True)
            self.assertEqual(len(seen), 1)
            self.assertEqual(seen[0]["type"], "beforeunload")
            self.assertTrue(page.url.endswith("/kickoff.html?edit=1"))
            self.assertIn(token, page.locator("#edit-content").input_value())

            # 再导航 + 确认：离开完成。
            seen = self._track_dialogs(page, "accept")
            self._navigate(page, "/history.html")
            evidence["confirmDialogs"] = seen
            evidence["afterConfirmUrl"] = page.url
            page.wait_for_timeout(200)
            self.assertEqual(len(seen), 1)
            self.assertTrue(page.url.endswith("/history.html"))
            (SHOTS / f"{width}-native-guard.json").write_text(
                json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")

    def test_in_app_navigation_confirm_once_keyboard_and_cancel(self):
        for width in (390, 1440):
            page = self._page(width)
            token = f" QA-371-页内跳转-{width}"
            self._dirty(page, token)
            # 模拟现场脚本/侧栏注入的页内导航链接（同源、换页）。
            page.evaluate("""() => {
                const a = document.createElement('a');
                a.id = 'qa371-nav';
                a.href = '/history.html';
                a.textContent = '去历史页';
                a.style.cssText = 'position:fixed;top:8px;right:8px;z-index:9999;'
                    + 'padding:8px 12px;border-radius:8px;background:#fff;color:#111';
                document.body.append(a);
            }""")
            page.click("#qa371-nav")
            box = page.locator("dialog.ma-confirm")
            expect(box).to_be_visible()
            expect(box).to_contain_text("还有未保存的环节修改")
            # 键盘可达：Esc 取消，仍留在本页且改动还在。
            self.assertEqual(page.evaluate("document.activeElement.textContent.trim()"), "取消")
            page.screenshot(path=str(SHOTS / f"{width}-dirty-in-app-confirm.png"), full_page=True)
            page.keyboard.press("Escape")
            expect(box).to_be_hidden()
            self.assertIn(token, page.locator("#edit-content").input_value())
            self.assertTrue(page.url.endswith("/kickoff.html?edit=1"))

            # 确认离开：只弹应用内一次，导航过程中不再叠一次原生确认。
            native = self._track_dialogs(page, "dismiss")
            page.click("#qa371-nav")
            expect(box).to_be_visible()
            box.get_by_role("button", name="仍要离开").click()
            page.wait_for_timeout(400)
            self.assertEqual(native, [])
            self.assertTrue(page.url.endswith("/history.html"))
            (SHOTS / f"{width}-in-app-guard.json").write_text(json.dumps({
                "viewport": width,
                "dialogText": "还有未保存的环节修改",
                "cancelKeptUrl": "/kickoff.html?edit=1",
                "confirmUrl": page.url,
                "extraNativeDialogs": native,
            }, ensure_ascii=False, indent=2), encoding="utf-8")

    def test_reload_keeps_restore_draft_behavior(self):
        page = self._page(1440)
        token = " QA-371-刷新恢复"
        self._dirty(page, token)
        page.wait_for_timeout(500)  # 300ms 草稿防抖
        self.assertTrue(self._beforeunload(page)["prevented"])
        seen = self._track_dialogs(page, "accept")
        self._reload(page)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["type"], "beforeunload")
        page.wait_for_function("window.KunyuKickoffCore && window.KunyuDialog")
        expect(page.locator("#local-draft-status")).to_contain_text("本机草稿 · 刷新可恢复")
        self.assertIn(token, page.locator("#edit-content").input_value())
        # 恢复后的草稿仍然是「未保存」，重新拦截离开。
        self.assertTrue(self._beforeunload(page)["prevented"])
        page.screenshot(path=str(SHOTS / "1440-reload-draft-restored.png"), full_page=True)

    def test_handoff_path_confirms_once_without_native_prompt(self):
        page = self._page(1440)
        self._dirty(page, " QA-371-交接带走")
        native = self._track_dialogs(page, "dismiss")
        cta = page.locator(".kt-flow-next, #plan-to-agenda").first
        expect(cta).to_be_visible()
        cta.click()
        box = page.locator("dialog.ma-confirm")
        expect(box).to_be_visible()
        expect(box).to_contain_text("确认交接节目单")
        page.screenshot(path=str(SHOTS / "1440-handoff-confirm.png"), full_page=True)
        box.get_by_role("button", name="继续").click()
        page.wait_for_timeout(1200)  # flushThen 最多等 700ms
        self.assertEqual(native, [])
        self.assertTrue(page.url.endswith("/meeting-agenda.html#handoff"))


if __name__ == "__main__":
    unittest.main()
