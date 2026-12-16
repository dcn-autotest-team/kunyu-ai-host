"""彩排节目单服务端持久化的前端接线（P2 wiring）。

静态契约 + 隔离页面证据（AGENTS §14）。服务器用 ``scripts/rehearsal_server.py``
（无 Avatar 409 是预期），端口随机、状态目录与 ``KUNYU_REHEARSAL_ROOT`` 都在临时目录，
绝不碰 8010 生产实例。

六条页面证据：
1. agenda 改一项 → 等保存 → 刷新（保留 sessionStorage）→ 值仍在；
2. sessionStorage.clear() → 刷新 → 从服务端恢复同一 plan，banner 显示 vN；
3. 两个标签页：B 先保存 v1 后，A 用 v0 保存 → A 出现 409 提示条且不覆盖 B；
   提示条写明「谁保存、本机时间、对方改了哪几项」；此挂起状态下关页会被拦一次；
   点「保留本地」→ 先 GET 最新 version 再 PUT，服务端变为 A 的 v2；
4. 残留挂起裁决时关页有 beforeunload 拦截，裁决完成后不再拦；
5. A 空闲时收到 B 的保存广播 → 自动同步到 v2（无横幅、无需再写），不再互弹；
6. 两个窗口打出完全相同的改动 → 服务端幂等接受（200 + idempotent），B 不弹提示条、版本不涨；
7. 服务端路由 404 → 页面仍可本地排练，无阻塞报错。
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHOTS = ROOT / "test-artifacts" / "product" / "persist-p2-wiring"

try:
    from playwright.sync_api import sync_playwright, expect
except ImportError:  # pragma: no cover - Playwright 只在 150/本机开发环境有
    sync_playwright = None


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


class WiringStaticContract(unittest.TestCase):
    """接线契约：唯一网络层、三页引用、300ms debounce、409 分支、无版本历史。"""

    def test_client_module_is_the_only_network_layer(self):
        client = _read("web/assets/js/rehearsal-plan-client.js")
        for marker in (
            "DEBOUNCE_MS = 300",
            "/api/show/rehearsal-plan",
            "call('PUT'",
            "error.status === 409",
            "kunyu:rehearsal-plan-conflict",
            "showConflict",
            "overwrite",
            "kunyu_show_actor_v1",
            "kunyu_control_token_v1",
            "X-Control-Token",
            "BroadcastChannel",
            "onRemote",
            "beforeunload",
            "peek(",
        ):
            self.assertIn(marker, client)
        # 20261211 口径：只存当前一份，没有版本历史/多副本。
        for forbidden in ("versions", "history", "snapshot"):
            self.assertNotIn(forbidden, client.lower())

    def test_console_next_wires_save_restore_and_conflict(self):
        page = _read("web/console-next.html")
        self.assertIn("rehearsal-plan-client.js?v=20261216-tai-silver&amp;pair=1&amp;guide=1", page)
        self.assertIn("KunyuRehearsalPlan.save(rundownId", page)
        self.assertIn("await window.KunyuRehearsalPlan?.flush?.()", page)
        self.assertIn("KunyuRehearsalPlan.showConflict", page)
        self.assertIn("params.get('rundown')", page)
        # 权威顺序：会议 session 存在（live + 持租约）时只走 meeting-session，不双写。
        self.assertIn("rundownId&&!meetingWorkspaceKey", page)
        self.assertIn("serverRestore:true", page)

    def test_kickoff_app_wires_export_and_handoff(self):
        js = _read("web/assets/js/kickoff-app.js")
        self.assertIn("rehearsal-plan-client.js?v=20261216-tai-silver&pair=1", js)
        self.assertIn("saveRehearsalPlan", js)
        self.assertIn("flushThen", js)
        self.assertIn("meeting-agenda.html#handoff", js)
        self.assertIn("sessionStorage.setItem('kunyu.meeting-agenda.rundown'", js)
        self.assertIn("console.html?agenda=loaded#meetingAgenda", js)
        self.assertIn("showConflict", js)

    def test_agenda_page_wires_restore_save_and_conflict(self):
        js = _read("web/assets/js/meeting-agenda-page.js")
        self.assertIn("rehearsal-plan-client.js?v=20261216-tai-silver&pair=1", js)
        self.assertIn("saveAgendaPlan", js)
        self.assertIn("agendaMount", js)
        self.assertIn("showRestoreBanner", js)
        self.assertIn("KunyuRehearsalPlan.overwrite", js)
        self.assertIn("KunyuRehearsalPlan.showConflict", js)
        self.assertIn("console.html?agenda=loaded", js)

    def test_no_server_contract_was_forked(self):
        # 前端只读/写既有契约；不得在页面里另造持久化格式或第二套路由。
        for path in ("web/console-next.html", "web/assets/js/kickoff-app.js",
                     "web/assets/js/meeting-agenda-page.js"):
            text = _read(path)
            self.assertNotIn("rehearsal-plan/", text)
            self.assertNotIn("meeting_host/rehearsal", text)


@unittest.skipIf(sync_playwright is None, "Playwright is required for wiring evidence")
class WiringBrowserEvidence(unittest.TestCase):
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
                urllib.request.urlopen(cls.base + "/meeting-agenda.html", timeout=1).read()
                return
            except Exception:
                time.sleep(0.1)
        raise RuntimeError("rehearsal_server did not start")

    def _context(self):
        ctx = self.browser.new_context(viewport={"width": 1280, "height": 900})
        self.addCleanup(ctx.close)
        return ctx

    def _record(self, rundown):
        url = self.base + "/api/show/rehearsal-plan?rundown_id=" + urllib.parse.quote(rundown)
        with urllib.request.urlopen(url, timeout=5) as res:
            return json.loads(res.read().decode())

    def _wait_version(self, rundown, version, timeout=6):
        deadline = time.time() + timeout
        record = None
        while time.time() < deadline:
            record = self._record(rundown)
            if (record.get("version") or 0) >= version and record.get("plan"):
                return record
            time.sleep(0.1)
        self.fail("server never reached version %s (last=%r)" % (version, record))

    def _local_handoff(self, page, rundown, *, offline=False):
        # A named but missing plan must not fall back to the sample. Supply an
        # explicit local rundown, as the editor does, and bind both tabs to v0.
        page.goto(self.base + "/kickoff.html?edit=1&rundown=" + rundown)
        page.wait_for_function("window.KunyuRehearsalPlan && window.KunyuKickoffCore")
        if not offline:
            self.assertIsNone(page.evaluate("id => KunyuRehearsalPlan.load(id)", rundown))
        page.evaluate('''id => {
            sessionStorage.setItem("kunyu.meeting-agenda.rundown", id);
            sessionStorage.setItem("kunyu.meeting-agenda.incoming",
                KunyuKickoffCore.exportPlan(KunyuKickoffCore.create().cues));
        }''', rundown)
        page.goto(self.base + "/meeting-agenda.html?rundown=" + rundown + "#handoff")

    @staticmethod
    def _open_editor(page):
        page.get_by_role("button", name="编排议程").click()
        page.locator(".ma-editor").wait_for(state="visible")

    @staticmethod
    def _rename_first(page, name):
        page.locator('.ma-editor [data-v="name"]').fill(name)
        page.locator('.ma-editor [data-a="save"]').click()

    @staticmethod
    def _beforeunload(page):
        """触发一次 beforeunload 事件，读取是否被页面拦截（不真的关页）。"""
        return page.evaluate("""() => {
            const event = new Event('beforeunload', {cancelable: true});
            window.dispatchEvent(event);
            return {prevented: event.defaultPrevented, value: String(event.returnValue || '')};
        }""")

    def test_agenda_edit_persists_and_restores_without_session_storage(self):
        ctx = self._context()
        page = ctx.new_page()
        rundown = "plan-e2e-restore"
        self._local_handoff(page, rundown)
        expect(page.get_by_role("button", name="编排议程")).to_be_visible()
        self._open_editor(page)
        self._rename_first(page, "服务端持久化·开场")
        record = self._wait_version(rundown, 1)
        self.assertIn("服务端持久化·开场", json.dumps(record["plan"], ensure_ascii=False))
        page.locator(".ma-editor [data-a='close']").click()

        # 证据 1：保留 sessionStorage 刷新，值仍在（服务端保存的同一份）。
        page.goto(self.base + "/meeting-agenda.html?rundown=" + rundown)
        expect(page.locator(".ma-title")).to_have_text("服务端持久化·开场")
        expect(page.locator("[data-rehearsal-restore]")).to_contain_text("已恢复服务端彩排节目单")
        page.screenshot(path=str(SHOTS / "restore-session-kept.png"))

        # 证据 2：清空 sessionStorage 再刷新，仍从服务端恢复同一 plan，banner 显示 vN。
        page.evaluate("sessionStorage.clear()")
        page.reload()
        expect(page.locator(".ma-title")).to_have_text("服务端持久化·开场")
        banner = page.locator("[data-rehearsal-restore]")
        expect(banner).to_contain_text("已恢复服务端彩排节目单（v")
        self.assertIn("v%s" % (record["version"],), banner.inner_text())
        page.screenshot(path=str(SHOTS / "restore-after-clear.png"))

    def test_second_window_conflict_stops_and_keep_local_retries_once(self):
        rundown = "plan-e2e-conflict"
        # 同一浏览器上下文里的两个标签页：sessionStorage 仍各一份（所以能撞 409），
        # 但 BroadcastChannel 跨标签页可用（所以 B 覆盖后 A 能自动同步）。
        # 跨浏览器/跨机器没有广播，仍然靠 409 兜底。
        ctx = self._context()
        a = ctx.new_page()
        self._local_handoff(a, rundown)
        expect(a.get_by_role("button", name="编排议程")).to_be_visible()
        b = ctx.new_page()
        self._local_handoff(b, rundown)
        expect(b.get_by_role("button", name="编排议程")).to_be_visible()

        # 两个窗口都打开编辑弹窗：A 一直开着（收到 B 的广播时算「正在编辑」，不自动刷新，
        # 版本镜像停在 v0）；B 保存 v1 后关掉弹窗，回到干净状态（稍后才自动同步 A 的版本）。
        self._open_editor(a)
        self._open_editor(b)
        self._rename_first(b, "B 窗口的版本")
        record = self._wait_version(rundown, 1)
        self.assertIn("B 窗口的版本", json.dumps(record["plan"], ensure_ascii=False))
        b.locator(".ma-editor [data-a='close']").click()
        expect(b.locator(".ma-editor")).to_be_hidden()

        # A 的镜像仍是 v0，再保存就撞 409 —— 这正是需要人工裁决的场景。
        self._rename_first(a, "A 窗口的版本")
        banner = a.locator("#kunyuPlanConflict")
        expect(banner).to_be_visible(timeout=6000)
        expect(banner).to_contain_text("节目单已在其他窗口更新（服务端 v1")
        expect(banner.get_by_role("button", name="用服务端")).to_be_visible()
        expect(banner.get_by_role("button", name="保留本地")).to_be_visible()
        # 20261211：裁决前必须能看清「谁改的、什么时候、改了哪几项」。
        # 1) 保存者来自 409 的 updated_by（默认角色名）。2) 时间是本机时间，不显示 UTC 的 Z。
        # 3) 差异由客户端 GET 服务端当前版后按环节 id 比出（A 只改了一项标题）。
        expect(banner).to_contain_text("由「彩排操作员」保存")
        text = banner.inner_text()
        self.assertNotIn("Z", text)
        self.assertRegex(text, r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}")
        expect(banner).to_contain_text("对方版本：改动 1 项")
        a.screenshot(path=str(SHOTS / "conflict-409.png"))
        # 409 不覆盖：服务端仍是 B 的计划、v1。
        record = self._record(rundown)
        self.assertEqual(record["version"], 1)
        self.assertIn("B 窗口的版本", json.dumps(record["plan"], ensure_ascii=False))
        # 挂起在裁决上的窗口关页/刷新要弹确认（beforeunload 被拦截）。
        self.assertTrue(self._beforeunload(a)["prevented"])

        # 用户显式点「保留本地」：客户端先 GET v1，再 PUT v1 → v2。
        banner.get_by_role("button", name="保留本地").click()
        record = self._wait_version(rundown, 2)
        expect(banner).to_have_count(0)
        self.assertIn("A 窗口的版本", json.dumps(record["plan"], ensure_ascii=False))
        a.screenshot(path=str(SHOTS / "conflict-kept-local.png"))
        # 裁决完成后不再拦关页。
        self.assertFalse(self._beforeunload(a)["prevented"])

        # 广播收敛：B 没做任何操作，就换成了 A 的版本，且没有冲突横幅（不再互弹）。
        expect(b.locator(".ma-title")).to_have_text("A 窗口的版本", timeout=8000)
        self.assertEqual(b.locator("#kunyuPlanConflict").count(), 0)
        b.screenshot(path=str(SHOTS / "converged-after-remote-save.png"))

    def test_two_windows_identical_edit_is_idempotent_and_silent(self):
        """两个窗口打出完全相同的改动：服务端幂等接受，不弹冲突横幅、不涨版本。"""
        rundown = "plan-e2e-idempotent"
        ctx_a = self._context()
        a = ctx_a.new_page()
        ctx_b = self._context()
        b = ctx_b.new_page()
        self._local_handoff(a, rundown)
        self._local_handoff(b, rundown)
        expect(a.get_by_role("button", name="编排议程")).to_be_visible()
        expect(b.get_by_role("button", name="编排议程")).to_be_visible()

        self._open_editor(a)
        self._rename_first(a, "两窗同改一版")
        self._wait_version(rundown, 1)

        # B 还停在 v0，但内容与服务端当前版完全一致：这是「重复保存」而不是冲突。
        self._open_editor(b)
        self._rename_first(b, "两窗同改一版")
        b.wait_for_timeout(1500)  # 300ms 防抖 + PUT 往返
        self.assertEqual(b.locator("#kunyuPlanConflict").count(), 0)
        record = self._record(rundown)
        self.assertEqual(record["version"], 1)  # 幂等：没有第二次写盘
        self.assertIn("两窗同改一版", json.dumps(record["plan"], ensure_ascii=False))
        b.screenshot(path=str(SHOTS / "idempotent-same-content.png"))

    def test_server_404_keeps_local_rehearsal_working(self):
        ctx = self._context()
        ctx.route("**/api/show/rehearsal-plan*",
                  lambda route: route.fulfill(status=404, content_type="application/json",
                                              body='{"message":"not found"}'))
        page = ctx.new_page()
        rundown = "plan-e2e-offline"
        self._local_handoff(page, rundown, offline=True)
        expect(page.get_by_role("button", name="编排议程")).to_be_visible()
        self.assertFalse(page.locator("#kunyuPlanConflict").count())
        self._open_editor(page)
        self._rename_first(page, "离线也能排练")
        expect(page.locator(".ma-title")).to_have_text("离线也能排练")
        # 页面仍可交互：再打开一次编辑器，不应有阻塞弹窗/遮罩。
        page.locator(".ma-editor [data-a='close']").click()
        page.get_by_role("button", name="编排议程").click()
        expect(page.locator(".ma-editor")).to_be_visible()
        page.screenshot(path=str(SHOTS / "offline-404-local-rehearsal.png"))


if __name__ == "__main__":
    unittest.main()
