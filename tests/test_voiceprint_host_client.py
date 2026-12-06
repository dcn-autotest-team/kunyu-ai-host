"""Host page uses the server voiceprint/label API (mocked HTTP)."""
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


class HostVoiceprintClientTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _playwright_or_skip()
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(WEB_DIR))
        )
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = "http://127.0.0.1:%d" % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_server_library_and_labels_are_used(self):
        from playwright.sync_api import sync_playwright

        record = {
            "id": "vp_1", "name": "张伟", "role": "产品", "color": "#2563EB",
            "avatar": "张", "embedding": [0.01] * 192,
            "sampleCount": 1, "createdAt": "2026-12-05T00:00:00",
            "updatedAt": "2026-12-05T00:00:00",
        }
        posted = []

        def handle(route):
            request = route.request
            url = request.url
            if "/api/host/status" in url:
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"code": 0, "data": {"running": False, "brain": None}}))
                return
            if "/api/host/voiceprints" in url and request.method == "GET":
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"code": 0, "data": [record]}))
                return
            if "/api/host/speaker-labels" in url and request.method == "GET":
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"code": 0, "data": []}))
                return
            if "/api/host/speaker-labels" in url and request.method == "POST":
                posted.append(json.loads(request.post_data or "{}"))
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"code": 0, "data": {"saved": 1}}))
                return
            route.fulfill(status=404, content_type="application/json",
                          body=json.dumps({"code": 404, "message": "not found"}))

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.route("**/api/host/**", handle)
            page.goto(self.base + "/host.html", wait_until="domcontentloaded")
            page.wait_for_function("_vpLoaded && _vpLibrary.length === 1", timeout=15000)
            self.assertEqual(page.evaluate("() => _vpLibrary[0].name"), "张伟")
            # 录入/管理已移到管理工作台设置页，会议页不再有抽屉入口
            self.assertIsNone(page.evaluate("() => document.getElementById('vpMask')"))
            self.assertIsNone(page.evaluate("() => document.getElementById('btnVoiceprints')"))

            # 服务端 turn 标签能回填到转写行
            page.evaluate("""() => {
                _vpTurnSpeakers.set('9', {id:'vp_1', name:'张伟', color:'#2563EB',
                                          matched:true, score:0.9, source:'voiceprint'});
                renderTranscript([{t: 1, text: 'hello', turn_id: '9'}], '');
                vpApplyTurnLabels();
            }""")
            page.wait_for_timeout(200)
            self.assertEqual(
                page.evaluate("() => document.querySelector('#transcript .kt-spk').textContent"),
                "张伟",
            )

            # 识别完成后按 meeting_key + turn_id 回写服务端
            page.evaluate("""() => vpFinalizeSpeaker(
                'k', {id:'vp_1', name:'张伟', color:'#2563EB', matched:true, score:0.91},
                {turnId:'9', dbKey:'mk-1', meetingId:'mid-1'})""")
            page.wait_for_function("() => true")
            page.wait_for_timeout(500)
            self.assertEqual(len(posted), 1, posted)
            self.assertEqual(posted[0]["meeting_key"], "mk-1")
            self.assertEqual(posted[0]["turn_id"], "9")
            self.assertEqual(posted[0]["speaker"]["name"], "张伟")
            browser.close()


if __name__ == "__main__":
    unittest.main()
