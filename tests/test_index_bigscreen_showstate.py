"""舞台页大屏（含大屏字幕）必须扛得住编导台状态对账。

回归背景：show-agent 把 /api/show/state 的 display.bigscreen 当绝对期望值。
舞台页本机点「大屏模式」后，enterBigScreen() 末尾的 StageControl.syncNow()
会立刻拉一次全量 state（display.bigscreen=false），applyBigscreen 随即把
刚打开的覆盖层收回去——现场看到的就是“全屏后字幕消失”。

规则：编导台没改 display.bigscreen 时，本页的手动选择优先；编导台真的切换
（state 值变化 / display_set 命令）时仍以编导台为准。
"""
import json
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


def _playwright_or_skip():
    try:
        import playwright.sync_api  # noqa: F401
    except Exception as exc:  # pragma: no cover
        raise unittest.SkipTest("playwright not installed") from exc


def _state(revision, bigscreen):
    return {
        "revision": revision,
        "mode": "live",
        "program": {"scene": "avatar_live", "data": {}},
        "captions": {"visible": True, "mode": "all"},
        "audio": {"muted": False},
        "display": {"bigscreen": bigscreen},
        "avatar": {"desired": "disconnected"},
        "stage": {"monitor_active": False, "monitor_seq": 0},
    }


class IndexBigscreenShowStateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _playwright_or_skip()
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            partial(SimpleHTTPRequestHandler, directory=str(WEB_DIR)),
        )
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = "http://127.0.0.1:%d/index.html?show_control=1" % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        from playwright.sync_api import sync_playwright

        self.pw = sync_playwright().start()
        self.browser = self.pw.chromium.launch(headless=True)
        self.state = _state(1, False)

    def tearDown(self):
        self.browser.close()
        self.pw.stop()

    # ── helpers ───────────────────────────────────────────────
    def _open(self, page=None):
        page = page or self.browser.new_page()
        page.route(
            "**/api/show/state",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({"code": 0, "data": self.state}, ensure_ascii=False),
            ),
        )
        page.goto(self.url)
        page.wait_for_load_state("domcontentloaded")
        page.wait_for_function("window.ShowAgent && typeof window.ShowAgent.status === 'function'")
        self._wait_applied(page)
        return page

    def _wait_applied(self, page, timeout=12.0):
        page.wait_for_function(
            "(rev) => window.ShowAgent.status().applied_revision === rev",
            arg=self.state["revision"],
            timeout=int(timeout * 1000),
        )

    def _push(self, page, **changes):
        """下发新的编导台 state（revision +1）。"""
        self.state = dict(self.state)
        self.state.update(changes)
        self.state["revision"] = self.state["revision"] + 1
        # 等后台轮询把新 revision 落地（WS 在本测试里不可用，3s 一次）。
        self._wait_applied(page, timeout=12.0)

    def _big(self, page):
        return page.evaluate(
            """() => {
              const stage = document.getElementById('bigscreen');
              const cap = document.getElementById('bigscreenCaption');
              return {
                hidden: stage.hidden,
                fullscreen: !!document.fullscreenElement,
                bodyOn: document.body.classList.contains('bigscreen-on'),
                capShow: getComputedStyle(cap).display !== 'none',
                capText: cap.textContent.replace(/\\s+/g, ''),
              };
            }"""
        )

    # ── cases ────────────────────────────────────────────────
    def test_busy_retries_notify_once_until_stage_is_accepted(self):
        page = self.browser.new_page()
        page.add_init_script("""window.sockets=[];
            window.WebSocket=class {
              static OPEN=1; static CONNECTING=0; readyState=0; bufferedAmount=0;
              constructor(){sockets.push(this)} send(){} close(){}
            };""")
        self._open(page)
        page.clock.install()
        page.evaluate("""() => {
          window.notices=[];
          const flash=window.flashMonitorNotice;
          window.flashMonitorNotice = t => {notices.push(t); flash(t)};
          window.openWire = () => {
            const w=sockets.at(-1); w.readyState=1; w.onopen(); return w;
          };
          window.busy = () => {
            const w=openWire();
            w.onmessage({data: JSON.stringify({type:'error', message:'另一个舞台页正在控制；本页进入待命'})});
            w.readyState=3; w.onclose({code:4008});
          };
        }""")
        for n in (1, 2):
            page.evaluate("busy()")
            page.clock.fast_forward(1100)
            self.assertEqual(page.evaluate("sockets.length"), n + 1, "standby must keep retrying")
        self.assertEqual(page.evaluate("notices.filter(t=>t.includes('待命')).length"), 1)
        page.evaluate("""state => {
          const w=openWire();
          w.onmessage({data:JSON.stringify({type:'hello', data:{state}})});
          w.onmessage({data:JSON.stringify({type:'error', message:'控制面测试错误'})});
          w.readyState=3; w.onclose({code:4009});
        }""", self.state)
        self.assertIn("控制面测试错误", page.evaluate("notices"))
        self.assertEqual(page.evaluate("notices.filter(t=>t.includes('待命')).length"), 2)

    def test_local_bigscreen_survives_state_sync_and_keeps_caption(self):
        page = self._open()
        try:
            # 先有一句字幕，进大屏时立刻重绘（8s 隐藏后也要能恢复）
            page.evaluate("showSubtitleCue('先把字幕显示出来', '鲲语')")
            page.evaluate("void enterBigScreen()")
            page.wait_for_timeout(600)
            # enterBigScreen() 末尾的 syncNow() 正是回归触发点
            snap = self._big(page)
            self.assertFalse(snap["hidden"], snap)
            self.assertTrue(snap["bodyOn"], snap)
            self.assertTrue(snap["capShow"], snap)
            self.assertIn("先把字幕显示出来", snap["capText"])

            # 大屏期间新的 TTS 分段必须继续上屏（起句按音频逐字推进，分段结束补齐整句）
            page.evaluate("displaySubtitle({status: 'start', text: '进入大屏之后的第二句'})")
            page.evaluate("finishSubtitleReveal()")
            page.wait_for_timeout(300)
            snap = self._big(page)
            self.assertFalse(snap["hidden"], snap)
            self.assertIn("进入大屏", snap["capText"])
            page.evaluate("displaySubtitle({status: 'end', text: '进入大屏之后的第二句'})")
            page.wait_for_timeout(300)
            snap = self._big(page)
            self.assertFalse(snap["hidden"], snap)
            self.assertIn("进入大屏之后的第二句", snap["capText"])

            # 编导台推送新 revision（字幕/节目状态更新）但 display.bigscreen 没变：
            # 页面不能自己退回去
            self._push(page, display={"bigscreen": False})
            self.assertFalse(self._big(page)["hidden"])

            # 再等一轮 3s 状态轮询，页面不能自己退回去
            page.wait_for_timeout(3600)
            snap = self._big(page)
            self.assertFalse(snap["hidden"], snap)

            # 大屏还开着时下一句仍要能上屏（大屏字幕 8s 自动消隐后要能恢复）
            page.evaluate("displaySubtitle({status: 'start', text: '第三句继续'})")
            page.evaluate("displaySubtitle({status: 'end', text: '第三句继续'})")
            page.wait_for_timeout(300)
            snap = self._big(page)
            self.assertTrue(snap["capShow"], snap)
            self.assertIn("第三句继续", snap["capText"])
        finally:
            page.close()

    def test_program_graphic_applies_through_show_agent(self):
        self.state["graphic"] = {
            "preview": None,
            "program": {
                "id": "g-1", "title": "联调验收", "kind": "material",
                "layout": "side", "page": 1, "pages": 1,
                "text": "| 项目 | 状态 |\n| --- | --- |\n| 联调 | 完成 |",
                "citations": [], "source": "console",
            },
        }
        page = self._open()
        try:
            page.wait_for_function(
                "!document.getElementById('stageSidebar').hidden", timeout=8000)
            classes = page.locator("#videoFrame").get_attribute("class") or ""
            self.assertIn("has-graphic", classes)
            self.assertIn("graphic-side", classes)
            self.assertIn("联调",
                          page.inner_text("#stageSidebar [data-ss-body]"))
            # 节目离开 avatar_live（holding/PANIC）时图形必须下屏
            self._push(page, program={"scene": "holding",
                                      "data": {"title": "技术暂停"}})
            page.wait_for_function(
                "document.getElementById('stageSidebar').hidden === true",
                timeout=8000)
            self.assertNotIn(
                "has-graphic", page.locator("#videoFrame").get_attribute("class") or "")
        finally:
            page.close()

    def test_stale_console_bigscreen_does_not_open_home(self):
        """#309：display.bigscreen 遗留 true，但无租约、舞台不可见时首页不待机。"""
        self.state = _state(1, True)
        self.state["lease"] = {"id": "expired-lease", "expires_at": 1}
        self.state["stage"] = {
            "monitor_active": False, "monitor_seq": 0, "online": False,
            "viewport": {"width": 1280, "height": 720, "visible": False},
        }
        page = self._open()
        try:
            self.assertTrue(self._big(page)["hidden"])
            self.assertNotIn("bigscreen-on", page.evaluate("document.body.className"))
        finally:
            page.close()

    def test_caption_drawer_starts_closed_and_empty_actions_hidden(self):
        """#308：首页默认不展开发言记录；空记录时复制/导出/清空整排收起。"""
        page = self._open()
        try:
            self.assertFalse(page.evaluate(
                "document.getElementById('captionDrawer').classList.contains('open')"))
            self.assertEqual(
                page.locator("#captionDrawer").get_attribute("aria-hidden"), "true")
            self.assertTrue(page.evaluate(
                "document.querySelector('#captionDrawer .cd-foot-actions').hidden"))
        finally:
            page.close()


    def test_console_transition_still_controls_bigscreen(self):
        page = self._open()
        try:
            page.evaluate("void enterBigScreen()")
            page.wait_for_timeout(600)
            self.assertFalse(self._big(page)["hidden"])

            # 编导台 state 切到 true：保持大屏（权威值与本页选择一致）
            self._push(page, display={"bigscreen": True})
            self.assertFalse(self._big(page)["hidden"])

            # 编导台 state 切回 false：必须收回大屏
            self._push(page, display={"bigscreen": False})
            self.assertTrue(self._big(page)["hidden"])
        finally:
            page.close()

    def test_local_exit_survives_console_holding_bigscreen_on(self):
        page = self._open()
        try:
            # 现场操作顺序：本页先开大屏，编导台的 display.bigscreen 随后变 true
            page.evaluate("void enterBigScreen()")
            page.wait_for_timeout(600)
            self.assertFalse(self._big(page)["hidden"])
            self._push(page, display={"bigscreen": True})
            self.assertFalse(self._big(page)["hidden"])

            page.evaluate("exitBigScreen()")
            page.wait_for_timeout(300)
            self.assertTrue(self._big(page)["hidden"])

            # 编导台值没变（仍 true），不能把本页刚关掉的大屏又拉回来
            page.wait_for_timeout(3600)
            self.assertTrue(self._big(page)["hidden"])
        finally:
            page.close()


if __name__ == "__main__":
    unittest.main()
