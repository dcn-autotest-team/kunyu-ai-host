"""编导台「节目设置」回归：形象/音色从舞台页搬到播控台。

用本地静态服务器 + 内存桩验证：
- 打开「节目设置」能读到当前可渲染形象与节目音色；
- 保存时形象走 /api/avatar/activate，音色写 /api/programme；
- 会议中切形象被 409 拒绝时给出明确提示，且不误写音色。
"""
import copy
import threading
import time
import unittest
from base64 import b64decode
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
except Exception:  # pragma: no cover
    sync_playwright = None

WEB_DIR = Path(__file__).resolve().parents[1] / "web"
ACTOR = "director"
LEASE_ID = "lease-test"
# 1×1 PNG：舞台回传帧的最小合法替身。
PNG_1PX = b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFAAH/q842iQAAAABJRU5ErkJggg==")

AVATARS = [
    {"avatar_id": "tpl_warm_studio_woman", "name": "暖光演播室女主持（T13）",
     "status": "completed", "renderable": True},
    {"avatar_id": "tpl_meeting_room_man", "name": "坐姿会议室男主持（T16）",
     "status": "completed", "renderable": False},
    {"avatar_id": "broken", "name": "未完成形象", "status": "running", "renderable": False},
]

VOICES = {
    "voices": ["zh_meet_m01", "clone_1"],
    "uploaded_voices": [{"name": "clone_1", "ref_text": "参考文本"}],
    "display_names": {"clone_1": "克隆音色一"},
    "default": "zh_meet_m01",
}


def _state():
    now = int(time.time() * 1000)
    return {
        "revision": 0,
        "mode": "live",
        "program": {"scene": "avatar_live", "data": {}, "since": now, "prev": []},
        "preview": {"scene": "avatar_live", "data": {}},
        "captions": {"visible": True, "mode": "all", "recent": []},
        "audio": {"muted": False},
        "display": {"bigscreen": False},
        "graphic": {"preview": None, "program": None},
        "avatar": {"desired": "disconnected", "sessionid": None, "conn": "idle",
                   "speaking": False, "recording": False, "stalled": False,
                   "video": {"width": 0, "height": 0, "frames": 0,
                             "dropped": 0, "last_frame_age_ms": 0}},
        "meeting": {"running": False, "state": None, "item_title": None,
                    "remaining_sec": None},
        "stage": {"online": True, "connected": True, "stale": False,
                  "page": "index.html", "last_seen_age_sec": 1,
                  "frame": {"available": False, "ts": None, "age_sec": None,
                            "width": 0, "height": 0},
                  "monitor_active": False, "monitor_seq": 0,
                  "applied_revision": 0, "viewport": {"width": 1920, "height": 1080}},
        "lease": {"id": LEASE_ID, "actor": ACTOR, "expires_at": now + 300000,
                  "heartbeat_at": now, "ttl_sec": 300},
        "preflight": {"status": "NO-GO", "checks": []},
    }


@unittest.skipUnless(sync_playwright, "playwright 未安装")
class ConsoleProgrammeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._pw = sync_playwright().start()
        cls.browser = cls._pw.chromium.launch(args=["--no-sandbox"])
        handler = partial(SimpleHTTPRequestHandler, directory=str(WEB_DIR))
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = "http://127.0.0.1:%d/console-legacy.html" % cls.httpd.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls._pw.stop()
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def open_console(self, fake):
        page = self.browser.new_page(viewport={"width": 1600, "height": 1000})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))

        def route(route):
            url = route.request.url
            if "/api/show/state" in url:
                route.fulfill(json={"code": 0, "data": copy.deepcopy(fake["state"])})
            elif "/api/show/preflight" in url:
                route.fulfill(json={"code": 0, "data": {"status": "NO-GO", "checks": []}})
            elif "/api/show/audit" in url:
                route.fulfill(json={"code": 0, "data": {"items": []}})
            elif "/api/show/frame" in url:
                if fake.get("frame_png"):
                    route.fulfill(
                        status=200, body=fake["frame_png"],
                        headers={"Content-Type": "image/png",
                                 "X-Frame-Ts": str(fake.get("frame_ts") or 1),
                                 "X-Frame-Width": "853", "X-Frame-Height": "480"})
                else:
                    route.fulfill(status=404, json={"code": "notfound"})
            elif "/api/host/status" in url:
                route.fulfill(status=404, json={"code": "notfound"})
            elif "/api/host/last-chat" in url:
                route.fulfill(json={"code": 0, "data": {"text": "", "chars": 0}})
            elif url.endswith("/api/avatar/activate"):
                body = route.request.post_data_json
                fake["activate"].append(body)
                if fake.get("activate_status", 200) != 200:
                    route.fulfill(status=fake["activate_status"], json={
                        "code": fake["activate_status"],
                        "msg": "会议进行中（state=running），结束后再切换",
                    })
                    return
                for item in fake["avatars"]:
                    item["renderable"] = item["avatar_id"] == body.get("avatar_id")
                route.fulfill(json={"code": 0, "data": {"avatar_id": body.get("avatar_id")}})
            elif url.endswith("/api/avatar"):
                route.fulfill(json={"code": 0, "data": {"avatars": copy.deepcopy(fake["avatars"])}})
            elif url.endswith("/api/programme"):
                if route.request.method == "POST":
                    body = route.request.post_data_json
                    fake["programme_posts"].append(body)
                    fake["programme"]["voice"] = body.get("voice", "")
                    route.fulfill(json={"code": 0, "data": copy.deepcopy(fake["programme"])})
                else:
                    route.fulfill(json={"code": 0, "data": copy.deepcopy(fake["programme"])})
            elif url.endswith("/api/host/voices"):
                route.fulfill(json={"code": 0, "data": copy.deepcopy(VOICES)})
            else:
                route.fulfill(status=404, json={"code": "notfound"})

        page.add_init_script(
            """(() => {
                // 初始化脚本会注入到所有子框架；会议议程 iframe 是 sandbox 且无
                // allow-same-origin，访问 localStorage 会抛 SecurityError。
                try {
                    localStorage.setItem('kunyu_show_actor_v1', 'director');
                    localStorage.setItem('kunyu_show_lease_v1',
                        JSON.stringify({id: 'lease-test', actor: 'director', at: Date.now()}));
                } catch (e) { /* 无同源权限的子框架跳过 */ }
            })();"""
        )
        page.route("**/api/**", route)
        return page, errors

    def test_cannot_save_unloaded_voice_but_can_explicitly_restore_default(self):
        fake = {"state": _state(), "avatars": copy.deepcopy(AVATARS),
                "programme": {"voice": "clone_1", "default_voice": "zh_meet_m01"},
                "programme_posts": [], "activate": []}
        page, errors = self.open_console(fake)
        pending = []

        def delay_read(route):
            if route.request.method == "GET":
                pending.append(route)
            else:
                route.fallback()

        page.route("**/api/programme", delay_read)
        try:
            page.goto(self.base + "?actor=director", wait_until="domcontentloaded")
            with page.expect_request("**/api/programme"):
                page.click("#btnProgramme")
            save = page.locator("#btnProgrammeSave")
            self.assertTrue(save.is_disabled())
            pending.pop().fulfill(status=503, json={"code": "unavailable"})
            page.wait_for_function("document.getElementById('programmeStatus').textContent.includes('读取失败')")
            self.assertTrue(save.is_disabled())
            self.assertEqual(fake["programme_posts"], [])

            page.click("#drawerClose")
            page.unroute("**/api/programme", delay_read)
            page.click("#btnProgramme")
            page.wait_for_function("document.getElementById('programmeVoice').value === 'clone_1'")
            page.select_option("#programmeVoice", "")
            save.click()
            page.wait_for_function("document.getElementById('programmeStatus').textContent.includes('已恢复')")
            self.assertEqual(fake["programme_posts"], [{"voice": "", "actor": "director"}])
            self.assertEqual(fake["activate"], [])
            self.assertEqual(errors, [])
        finally:
            page.close()

    def test_reads_current_and_saves_avatar_and_voice(self):
        fake = {
            "state": _state(),
            "avatars": copy.deepcopy(AVATARS),
            "programme": {"voice": "zh_meet_m01", "default_voice": "zh_meet_m01",
                          "updated_at": 1, "updated_by": "director"},
            "programme_posts": [],
            "activate": [],
            "activate_status": 200,
        }
        page, errors = self.open_console(fake)
        try:
            page.goto(self.base + "?actor=director", wait_until="domcontentloaded")
            page.click("#btnProgramme")
            page.wait_for_function("!document.getElementById('consoleDrawer').hidden")
            page.wait_for_function(
                "document.getElementById('programmeAvatar').options.length === 2")
            # 只列 completed 且可切换的模板；当前渲染的是 T13。
            self.assertEqual(page.input_value("#programmeAvatar"), "tpl_warm_studio_woman")
            self.assertEqual(page.input_value("#programmeVoice"), "zh_meet_m01")
            self.assertIn("克隆音色一", page.inner_text("#programmeVoice"))

            page.select_option("#programmeAvatar", "tpl_meeting_room_man")
            page.select_option("#programmeVoice", "clone_1")
            page.click("#btnProgrammeSave")
            page.wait_for_function(
                "document.getElementById('programmeStatus').textContent.includes('已保存音色')")

            self.assertEqual(fake["activate"], [{"avatar_id": "tpl_meeting_room_man"}])
            self.assertEqual(fake["programme_posts"][-1]["voice"], "clone_1")
            self.assertEqual(fake["programme_posts"][-1]["actor"], "director")
            # 保存后回读：形象已切到 T16，音色保持 clone_1。
            page.wait_for_function(
                "document.getElementById('programmeAvatar').value === 'tpl_meeting_room_man'")
            self.assertEqual(errors, [])
        finally:
            page.close()

    def test_avatar_switch_drops_stale_frame_until_stage_reconnects(self):
        old_ts = 1000
        state = _state()
        state["stage"]["frame"] = {"available": True, "ts": old_ts, "age_sec": 0.4,
                                   "width": 853, "height": 480}
        state["avatar"]["conn"] = "connected"
        state["avatar"]["sessionid"] = "sid-old"
        fake = {
            "state": state,
            "avatars": copy.deepcopy(AVATARS),
            "programme": {"voice": "zh_meet_m01", "default_voice": "zh_meet_m01",
                          "updated_at": 1, "updated_by": "director"},
            "programme_posts": [],
            "activate": [],
            "activate_status": 200,
            "frame_png": PNG_1PX,
            "frame_ts": old_ts,
        }
        page, errors = self.open_console(fake)
        try:
            page.goto(self.base + "?actor=director", wait_until="domcontentloaded")
            page.click("#btnProgramme")
            page.wait_for_function(
                "document.getElementById('programmeAvatar').options.length === 2")
            # 切换前 PGM 已经在显示旧形象的回传帧。
            page.wait_for_function("!document.getElementById('stageFrame').hidden")
            page.select_option("#programmeAvatar", "tpl_meeting_room_man")
            page.click("#btnProgrammeSave")
            page.wait_for_function(
                "document.getElementById('programmeStatus').textContent.includes('画面重建中')")
            # 旧帧已摘掉：不会把上一张脸继续挂在 PGM 上。
            page.wait_for_function("document.getElementById('stageFrame').hidden")
            self.assertEqual(page.text_content("#previewEmptyTitle"), "形象切换中")
            # 舞台重建会话并回传新帧后，画面自动恢复，无需切标签页。
            fake["state"]["avatar"]["sessionid"] = "sid-new"
            fake["frame_ts"] = int(time.time() * 1000) + 5000
            page.wait_for_function(
                "!document.getElementById('stageFrame').hidden", timeout=10000)
            self.assertEqual(errors, [])
        finally:
            page.close()

    def test_avatar_switch_rejected_during_meeting(self):
        fake = {
            "state": _state(),
            "avatars": copy.deepcopy(AVATARS),
            "programme": {"voice": "zh_meet_m01", "default_voice": "zh_meet_m01",
                          "updated_at": 1, "updated_by": "director"},
            "programme_posts": [],
            "activate": [],
            "activate_status": 409,
        }
        page, errors = self.open_console(fake)
        try:
            page.goto(self.base + "?actor=director", wait_until="domcontentloaded")
            page.click("#btnProgramme")
            page.wait_for_function("!document.getElementById('consoleDrawer').hidden")
            page.wait_for_function(
                "document.getElementById('programmeAvatar').options.length === 2")
            page.select_option("#programmeAvatar", "tpl_meeting_room_man")
            page.click("#btnProgrammeSave")
            page.wait_for_function(
                "document.getElementById('programmeStatus').textContent.includes('被拒绝')")
            self.assertIn("会议进行中", page.inner_text("#programmeStatus"))
            # 形象失败时不继续写音色，避免“形象没换、声音先换”的半更新。
            self.assertEqual(fake["programme_posts"], [])
            self.assertEqual(errors, [])
        finally:
            page.close()


if __name__ == "__main__":
    unittest.main()
