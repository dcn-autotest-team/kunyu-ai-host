"""Chromium clicks on the actual reminder markup/client with delayed HTTP receipts."""
import os
import unittest
from pathlib import Path

from playwright.sync_api import sync_playwright

WEB = Path(__file__).resolve().parents[1] / "web"
HTML = (WEB / "console-next.html").read_text(encoding="utf-8")
OPEN = HTML.split('<button type="button" id="stageAudioNotice"', 1)[1].split("</button>", 1)[0]
DIALOG = HTML.split('<dialog id="stageAudioDialog"', 1)[1].split("</dialog>", 1)[0]
HANDLERS = HTML[HTML.index(" const noticeDialog="):HTML.index(" const outputButtons=", HTML.index(" const noticeDialog="))]
ERRORS = HTML[HTML.index("function stageAudioErrorText("):HTML.index("const outputButtons=", HTML.index("function stageAudioErrorText("))]


class NoticeStop(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH") or None)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        p = self.p = self.browser.new_page(viewport={"width": 390, "height": 844})
        self.addCleanup(p.close)
        p.set_default_timeout(2000)
        p.route("**/*", lambda route: route.fulfill(content_type="text/html", body=(
            '<button type="button" id="stageAudioNotice"' + OPEN + '</button>'
            '<dialog id="stageAudioDialog"' + DIALOG + '</dialog>')))
        p.goto("https://kunyu.test/kunyu/console-next.html?rehearsal=1&remote=1")
        p.add_script_tag(path=str(WEB / "assets/js/console-rehearsal.js"))
        p.evaluate("""async () => {
          window.requests = []; window.notes = []; window.fills = [];
          window.live = {stage:{online:true},revision:9,audio:{muted:false},
            graphic:{program:{kind:"deck",id:"ppt",page:7}}};
          const reply = data => new Response(JSON.stringify({code:0,data}));
          window.fetch = async (url, opts) => {
            if (url === "/api/show/state") return reply(live);
            if (url === "/api/show/command" && JSON.parse(opts.body).action === "lease_acquire") {
              live.lease = {id:"mine", actor:JSON.parse(opts.body).actor,expires_at:Date.now()+60000};
              return reply({lease_id:"mine",state:live});
            }
            if (url === "./api/show/stage-audio/preset") {
              return new Promise(resolve => fills.push({headers:opts.headers, method:opts.method,
                body:!!opts.body, complete: data => resolve(reply(data))}));
            }
            return new Promise(resolve => requests.push({url, signal:opts.signal, id:opts.headers["X-Show-Command-Id"],
              complete: data => resolve(reply(data))}));
          };
          KunyuRehearsal.start({onStatus:()=>window.__kunyuNoticeSync?.()});
          KunyuRehearsal.stop(); await KunyuRehearsal.refresh(); await KunyuRehearsal.acquire();
        }""")
        p.add_script_tag(content="""const $=id=>document.getElementById(id), rehearsalOn=()=>true,
                  note=text=>notes.push(text);
        """ + ERRORS + HANDLERS)
        p.click("#stageAudioNotice")
        p.click("#stageAudioPreset")

    def test_preset_is_not_playback_and_late_prepare_cannot_overwrite_edits(self):
        p = self.p
        p.click("#stageAudioPreset")
        self.assertEqual(p.evaluate("fills.length"), 1)
        self.assertTrue(p.evaluate("""fills[0].headers['X-Show-Lease']==='mine' &&
            fills[0].headers['X-Show-Revision']==='9' && fills[0].method==='POST' && !fills[0].body"""))
        self.assertIn("尚未播出", p.inner_text("#stageAudioStatus"))
        p.fill("#stageAudioText", "改成这一句")
        p.evaluate("fills[0].complete({prepared:true})")
        self.assertEqual(p.input_value("#stageAudioText"), "改成这一句")
        self.assertEqual(p.inner_text("#stageAudioStatus"), "")
        self.assertEqual(p.evaluate("requests.length"), 0)

    def test_prepared_is_not_started_and_no_late_fill_over_stop(self):
        p = self.p
        p.click("#stageAudioSend")
        p.evaluate("fills[0].complete({prepared:true})")
        self.assertIn("等待大屏确认", p.inner_text("#stageAudioStatus"))
        self.assertEqual(p.evaluate("notes"), [])
        p.evaluate("requests[0].complete({queued:true})")
        p.wait_for_function("!document.getElementById('stageAudioSend').disabled")
        self.assertIn("未收到", p.inner_text("#stageAudioStatus"))
        self.assertEqual(p.evaluate("notes"), [])

    def test_fill_blocked_after_control_loss_and_old_fill_not_shown(self):
        p = self.p
        p.evaluate("KunyuRehearsal.forgetControl()")
        p.evaluate("fills[0].complete({prepared:true})")
        p.click("#stageAudioPreset")
        self.assertIn("接管", p.inner_text("#stageAudioStatus"))
        self.assertEqual(p.evaluate("[fills.length,requests.length]"), [1,0])

    def test_cancel_during_send_ignores_late_ack_and_double_click(self):
        p = self.p
        p.dblclick("#stageAudioSend")
        self.assertTrue(p.is_enabled("#stageAudioStop"))
        self.assertTrue(p.is_disabled("#stageAudioSend"))
        p.click("#stageAudioClose")
        p.click("#stageAudioNotice")
        p.dblclick("#stageAudioStop")
        self.assertTrue(p.is_disabled("#stageAudioStop"))
        self.assertTrue(p.is_disabled("#stageAudioSend"))
        self.assertEqual(p.evaluate("requests.map(r=>r.url)"),
                         ["./api/show/stage-audio", "./api/show/stage-audio/stop"])
        self.assertTrue(p.evaluate("requests[0].id.startsWith('notice:') && requests[1].id===requests[0].id"))
        p.evaluate("requests[1].complete({stopped:true})")
        p.wait_for_function("notes.length===1")
        p.evaluate("fills[0].complete({prepared:true}); requests[0].complete({started:true})")
        p.wait_for_timeout(30)
        self.assertEqual(p.evaluate("notes"), ["已停止语音提醒"])
        self.assertEqual(p.inner_text("#stageAudioStatus"), "已停止语音提醒")
        self.assertEqual(p.evaluate("KunyuRehearsal.state.graphic.program.page"), 7)
        self.assertTrue(p.evaluate("requests[0].signal.aborted"))
        self.assertTrue(p.is_enabled("#stageAudioSend"))

    def test_lease_loss_blocks_click_and_suppresses_old_success(self):
        p = self.p
        p.click("#stageAudioSend")
        p.evaluate("KunyuRehearsal.forgetControl()")
        self.assertTrue(p.is_disabled("#stageAudioStop"))
        p.evaluate("requests[0].complete({started:true})")
        p.wait_for_timeout(30)
        self.assertEqual(p.evaluate("notes"), [])
        self.assertIn("接管", p.inner_text("#stageAudioStatus"))
        self.assertTrue(p.is_disabled("#stageAudioSend"))

    def test_read_only_stop_is_disabled_and_stale_event_is_ignored(self):
        p = self.p
        p.evaluate("KunyuRehearsal.forgetControl()")
        self.assertTrue(p.is_disabled("#stageAudioStop"))
        p.evaluate("document.getElementById('stageAudioStop').onclick()")
        self.assertEqual(p.evaluate("requests.length"), 0)

    def test_stop_still_available_when_muted_but_needs_strict_ack(self):
        p = self.p
        p.evaluate("live.audio.muted=true; KunyuRehearsal.refresh()")
        self.assertTrue(p.is_disabled("#stageAudioSend"))
        self.assertTrue(p.is_enabled("#stageAudioStop"))
        p.click("#stageAudioStop")
        p.evaluate("requests[0].complete({queued:true})")
        p.wait_for_function("document.getElementById('stageAudioStatus').textContent.includes('停止未确认')")
        self.assertEqual(p.evaluate("notes"), [])
        p.evaluate("live.stage.online=false; KunyuRehearsal.refresh()")
        self.assertTrue(p.is_disabled("#stageAudioStop"))


if __name__ == "__main__":
    unittest.main()
