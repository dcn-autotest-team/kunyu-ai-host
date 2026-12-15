"""管理工作台（web/manage.html）浏览器回归。

覆盖：
- 三个 Tab 切换、形象卡片、TTS 连接测试、运行监控数据渲染；
- 非 completed 形象不能点「使用」；
- /api/avatar 或 /api/admin/* 失败时显示可见错误和重试入口，不再永久骨架屏；
- 新建形象弹框初始化、必填校验不会误发 POST；
- 七个管理页无重复 id、onclick 引用的函数都存在。

用本地静态服务器 + Playwright 路由模拟 GET，不接触 8010 上的真实数据。
"""
import array
import io
import json
import math
import re
import threading
import unittest
import wave
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

AVATARS = {
    "code": 0,
    "data": {"avatars": [
        {
            "avatar_id": "tpl_demo", "name": "模板候选（T22 模板）", "description": "",
            "model_type": "musetalk", "status": "completed", "thumbnail": "",
            "renderable": False,
            "created_at": "2026-12-04T10:00:00", "updated_at": "2026-12-04T10:00:00",
        },
        {
            "avatar_id": "tpl_live", "name": "当前渲染", "description": "",
            "model_type": "musetalk", "status": "completed", "thumbnail": "",
            "renderable": True,
            "created_at": "2026-12-04T09:00:00", "updated_at": "2026-12-04T09:00:00",
        },
        {
            "avatar_id": "x pending", "name": "待生成", "description": "生成中",
            "model_type": "musetalk", "status": "pending", "thumbnail": "",
            "created_at": "2026-12-04T08:00:00", "updated_at": "2026-12-04T08:00:00",
        },
    ]},
}

TASKS = {"code": 0, "data": {"tasks": []}}

CONFIG = {
    "code": 0,
    "data": {"config": {
        "model": "musetalk", "avatar_id": "a36", "tts": "omnitts",
        "REF_FILE": "zh_female_ref1", "listenport": 8010, "push_url": "",
    }},
}

SESSIONS = {
    "code": 0,
    "data": {"sessions": [{
        "sessionid": "sid-1", "speaking": False, "recording": False,
        "model": "musetalk", "avatar_id": "a36", "REF_FILE": "zh_female_ref1",
        "transport": "webrtc", "customopt": [],
    }]},
}

METRICS = {"code": 0, "data": {}}

HOST_STATUS = {
    "code": 0,
    "data": {
        "capture": "app", "mode": "mic", "running": True,
        "source_frames": 120, "sessionid": "sid-1",
        "brain": {"state": "discussing"},
    },
}

HOST_STATUS_IDLE = {
    "code": 0,
    "data": {
        "capture": "none", "mode": None, "running": False,
        "source_frames": 0, "sessionid": "",
        "brain": {"state": "closed"},
    },
}

VOICES = {
    "voices": ["voice_a", "voice_b", "v&'q"],
    "uploaded_voices": [{"name": "clone_1", "ref_text": "参考文本"}],
}

# /api/host/voices：服务端 config.yaml 的默认音色经它暴露给管理页（打「会议默认」标签）。
HOST_VOICES = {
    "code": 0,
    "data": {
        "voices": ["voice_a", "voice_b", "v&'q", "clone_1"],
        "uploaded_voices": [{"name": "clone_1", "ref_text": "参考文本"}],
        "default": "clone_1",
        "tts_server": "http://127.0.0.1:8002",
    },
}

MINUTES_MD = "# 测试纪要 2026-12-04 10:00\n\n## 议程\n1. 开场（1分钟，done）\n"


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def handle_error(self, request, client_address):
        # 浏览器关闭时在途请求会中断连接，避免刷屏 traceback
        pass


def json_route(payload, status=200):
    def handler(route):
        route.fulfill(
            status=status,
            content_type="application/json",
            body=json.dumps(payload, ensure_ascii=False),
        )
    return handler


def manage_html():
    return (WEB_DIR / "manage.html").read_text(encoding="utf-8")


def clone_sample_wav(seconds=4.0, sample_rate=16000, lead=0.5, trail=0.5):
    """4 秒样本：首尾各 0.5 秒静音，中间是持续人声频段的音调。"""
    total = int(seconds * sample_rate)
    tone_start = int(lead * sample_rate)
    tone_end = int((seconds - trail) * sample_rate)
    samples = array.array("h")
    for index in range(total):
        if tone_start <= index < tone_end:
            value = 0.25 * math.sin(2 * math.pi * 440.0 * index / sample_rate)
        else:
            value = 0.0
        samples.append(int(value * 32767))
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(samples.tobytes())
    return buffer.getvalue()


def text_error_route(status=500, body="boom"):
    def handler(route):
        route.fulfill(status=status, content_type="text/plain", body=body)
    return handler


class ManagePageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import playwright.sync_api  # noqa: F401
        except Exception as exc:  # pragma: no cover - 环境无 playwright 时跳过
            raise unittest.SkipTest("playwright not installed") from exc
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), partial(QuietHandler, directory=str(WEB_DIR))
        )
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = "http://127.0.0.1:%d" % cls.server.server_address[1]

        from playwright.sync_api import sync_playwright
        cls._pw = sync_playwright().start()
        cls.browser = cls._pw.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls._pw.stop()
        cls.server.shutdown()
        cls.server.server_close()

    def open_page(self, path, routes, host_voices=None, width=1440):
        context = self.browser.new_context(viewport={"width": width, "height": 900})
        page = context.new_page()
        errors = []
        console_errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
        # TTS 面板会用 /api/host/voices 标出会议默认音色；默认给假数据，保持测试不碰生产
        page.route("**/api/host/voices", json_route(host_voices or HOST_VOICES))
        for pattern, handler in routes:
            page.route(pattern, handler)
        page.goto(self.base_url + path, wait_until="load", timeout=20000)
        return context, page, errors, console_errors

    def manage_routes(self, avatars=None, config=None, sessions=None, minutes=None, voices=None):
        routes = [
            ("**/api/avatar", json_route(avatars or AVATARS)),
            ("**/api/avatar/activate", json_route({"code": 0, "data": {
                "avatar_id": "tpl_demo", "changed": True, "load_sec": 0.1}})),
            ("**/api/avatar/tasks", json_route(TASKS)),
            ("**/api/admin/config", json_route(config or CONFIG)),
            ("**/api/admin/sessions", json_route(sessions or SESSIONS)),
            ("**/api/admin/metrics/history*", json_route({"code": 0, "data": {"history": []}})),
            ("**/api/admin/metrics*", json_route(METRICS)),
            ("**/api/admin/profiles", json_route({"code": 0, "data": {"profiles": [], "active": None, "token": "test-token"}})),
            ("**/api/host/status", json_route(HOST_STATUS)),
            ("**/api/host/speaker-labels?*", json_route({"code": 0, "data": {"labels": {}}})),
            ("**/api/host/minutes/actions?*", json_route({"code": 0, "data": {"items": []}})),
            ("**/api/show/state", json_route({"code": 0, "data": {
                "revision": 0, "meeting": {"running": False}, "lease": None}})),
            ("**/v1/audio/voices", json_route(voices or VOICES)),
        ]
        routes.append(("**/api/host/minutes/list", json_route({"code": 0, "data": {
            "dir": "test/meetings.db",
            "items": [{
                "meeting_id": "m1", "title": "", "status": "closed",
                "file": "20261204-1000.md", "time": "12-04 10:00",
                "date": "2026-12-04", "clock": "10:00", "size": len(MINUTES_MD),
                "duration_s": 60, "agenda": ["议程"], "latest": True,
            }],
        }})))
        routes.append((re.compile(r".*/api/host/minutes(?:\?|$)"), minutes or (lambda route: route.fulfill(
            status=200, content_type="text/markdown", body=MINUTES_MD))))
        return routes

    def test_more_navigation_root_and_relay(self):
        from deploy.relay.kunyu_path_proxy import rewrite_text

        for prefix in ("", "/kunyu"):
            base = prefix + "/manage.html?source=demo"
            routes = self.manage_routes() + [
                ("**/api/stage/covers", json_route({"code": 0, "data": {"slides": [], "builtins": []}})),
                ("**/api/host/voiceprints", json_route({"code": 0, "data": []})),
            ]
            if prefix:
                html = rewrite_text(manage_html().encode(), prefix, "text/html", self.base_url + prefix)
                routes.extend([
                    ("**/kunyu/manage.html*", lambda r: r.fulfill(body=html, content_type="text/html")),
                    ("**/kunyu/assets/**", lambda r: r.continue_(url=r.request.url.replace("/kunyu/", "/", 1))),
                    ("**/kunyu/vendor/**", lambda r: r.continue_(url=r.request.url.replace("/kunyu/", "/", 1))),
                ])
            for width in (320, 390, 1366):
                with self.subTest(prefix=prefix, width=width):
                    context, page, errors, _ = self.open_page(base, routes, width=width)
                    try:
                        self.check_more_navigation(page, self.base_url + base)
                        self.assertEqual(errors, [])
                    finally:
                        context.close()

    def check_more_navigation(self, page, base):
        page.set_default_timeout(6000)
        more = page.locator("#manageMore")
        tools = page.locator("#manageTools")
        tabs = page.locator(".kt-tabs [role=tab]:visible")
        edits = []
        page.on("request", lambda r: edits.append(r.method) if r.method not in ("GET", "HEAD") else None)

        def active(name):
            page.locator("#pane-" + name).wait_for(state="visible")
            self.assertEqual(page.locator(".kt-pane:visible").count(), 1)
            self.assertEqual(page.locator(".kt-tab[aria-selected=true]").get_attribute("data-tab"), name)
            self.assertEqual(page.url, base + "#" + name)
            self.assertEqual(page.locator(".kt-tab[tabindex='0']:visible").count(), 1)

        def targets():
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"))
            rects = page.locator(".manage-sections button:visible").evaluate_all(
                "buttons => buttons.map(b => b.getBoundingClientRect().toJSON())")
            self.assertEqual(rects[0]["top"], rects[1]["top"])
            self.assertEqual(rects[0]["top"], rects[-1]["top"])
            for i, r in enumerate(rects):
                self.assertGreaterEqual(min(r["width"], r["height"]), 44)
                self.assertGreaterEqual(r["left"], 0)
                self.assertLessEqual(r["right"], page.viewport_size["width"])
                for other in rects[:i]:
                    self.assertFalse(r["left"] < other["right"] and r["right"] > other["left"]
                                     and r["top"] < other["bottom"] and r["bottom"] > other["top"])

        self.assertTrue(page.is_visible("#pane-avatars"))
        self.assertEqual(tabs.evaluate_all("t => t.map(b => b.dataset.tab)"), ["avatars", "tts"])
        self.assertEqual(more.get_attribute("aria-expanded"), "false")
        self.assertTrue(tools.is_hidden())
        targets()
        more.press("Enter")
        self.assertEqual(page.evaluate("document.activeElement.id"), "tab-admin")
        self.assertTrue(page.is_visible("#pane-avatars"))
        self.assertEqual(page.url, base)
        page.keyboard.press("Escape")
        self.assertEqual(page.evaluate("document.activeElement.id"), "manageMore")
        page.click("#tab-tts")
        active("tts")
        page.fill("#synthText", "保留这段试音稿")
        page.locator('.voice-row[data-name="voice_a"] button[title="选用此音色"]').click()
        more.click()
        self.assertEqual(more.get_attribute("aria-expanded"), "true")
        active("tts")
        targets()
        self.assertEqual(tabs.count(), 6)
        self.assertNotIn("待重构", tools.inner_text())
        self.assertTrue(tools.get_by_text("实验区", exact=True).is_visible())
        for name in ("admin", "stage", "settings", "experiment"):
            page.click("#tab-" + name)
            active(name)
        page.click("#tab-experiment")  # 重复选择不增加历史条目
        more.click()
        self.assertEqual(tabs.count(), 2)
        self.assertIn("实验区", more.inner_text())
        active("experiment")
        more.press("Enter")
        self.assertEqual(page.evaluate("document.activeElement.id"), "tab-experiment")
        page.keyboard.press("Escape")
        self.assertEqual(page.evaluate("document.activeElement.id"), "manageMore")
        self.assertTrue(tools.is_hidden())
        page.go_back()
        active("settings")
        self.assertTrue(tools.is_visible())
        page.go_forward()
        active("experiment")
        page.click("#tab-tts")
        active("tts")
        self.assertEqual(page.input_value("#synthText"), "保留这段试音稿")
        self.assertEqual(page.input_value("#synthVoice"), "voice_a")
        self.assertTrue(tools.is_hidden())
        page.go_back()
        active("experiment")
        page.go_forward()
        active("tts")
        self.assertEqual(page.evaluate("document.activeElement.id"), "tab-tts")
        page.go_back()
        active("experiment")
        page.reload()
        active("experiment")
        self.assertTrue(tools.is_visible())
        self.assertEqual(edits, [])

    def test_stage_cover_images_under_proxy_prefix(self):
        from deploy.relay.kunyu_path_proxy import rewrite_text

        prefix = "/kunyu"
        html = rewrite_text(manage_html().encode(), prefix, "text/html", self.base_url + prefix)
        default = {"id": "builtin-1", "url": "/assets/templates/stage-covers/cover-1.webp"}
        upload = {"id": "demo.webp", "url": "/api/stage/covers/file/demo.webp"}
        routes = self.manage_routes() + [
            ("**/kunyu/manage.html*", lambda r: r.fulfill(body=html, content_type="text/html")),
            ("**/kunyu/assets/**", lambda r: r.continue_(url=r.request.url.replace("/kunyu/", "/", 1))),
            ("**/kunyu/vendor/**", lambda r: r.continue_(url=r.request.url.replace("/kunyu/", "/", 1))),
            ("**/kunyu/api/stage/covers", json_route({"code": 0, "data": {
                "slides": [default, upload], "builtins": [default]}})),
            ("**/kunyu" + upload["url"], lambda r: r.fulfill(path=WEB_DIR / default["url"][1:])),
        ]
        context, page, _, _ = self.open_page("/kunyu/manage.html#stage", routes)
        self.addCleanup(context.close)
        for i, slide in enumerate([default, upload]):
            pick = page.locator(".cover-pick").nth(i)
            pick.click()
            for img in (pick.locator("img"), page.locator("#coverPreview")):
                self.assertEqual(img.evaluate("img => new URL(img.src).pathname"), prefix + slide["url"])
                img.evaluate("img => img.decode()")

    def test_stage_cover_preview_and_draft_publish(self):
        slide = {"id": "custom.webp", "url": "/assets/templates/stage-covers/cover-2.webp"}
        defaults = [{"id": f"builtin-{i}", "url": f"/assets/templates/stage-covers/cover-{i}.webp"} for i in (1, 2, 3)]
        catalog = {item["id"]: item for item in [*defaults, slide]}
        writes = []

        def covers(route):
            if route.request.method == "POST":
                writes.append(route.request.post_data_json["slides"])
            slides = [catalog[key] for key in writes[-1]] if writes else []
            route.fulfill(json={"code": 0, "data": {"slides": slides, "builtins": defaults}})

        routes = self.manage_routes() + [
            ("**/api/stage/covers", covers),
            ("**/api/stage/covers/upload", json_route({"code": 0, "data": {"slide": slide}})),
        ]
        context, page, errors, _ = self.open_page("/manage.html", routes)
        self.addCleanup(context.close)
        page.click("#manageMore")
        page.click("#tab-stage")
        page.locator(".cover-pick").nth(1).click()
        self.assertEqual(page.inner_text("#coverPage"), "2 / 3")
        self.assertTrue(page.locator("#stageCoverSave").is_disabled())
        page.locator("#stageCoverFile").set_input_files(WEB_DIR / "assets/templates/stage-covers/cover-2.webp")
        page.wait_for_selector("#coverDiscard:visible")
        self.assertEqual(page.inner_text("#coverCount"), "4 / 6")
        page.locator(".cover-pick").nth(1).click()
        page.click("#coverRemove")
        page.get_by_role("button", name="＋ 内置封面 2").click()
        page.locator(".cover-pick").nth(2).click()
        page.click("#coverEarlier")
        self.assertEqual(writes, [])
        page.click("#stageCoverSave")
        page.wait_for_selector("#coverDiscard", state="hidden")
        mixed = ["builtin-1", "custom.webp", "builtin-3", "builtin-2"]
        self.assertEqual(writes, [mixed])
        page.locator(".cover-pick").nth(0).click()
        page.click("#coverRemove")
        page.click("#coverUndo")
        self.assertTrue(page.locator("#stageCoverSave").is_disabled())
        page.click("#coverReset")
        page.click("#coverDiscard")
        self.assertEqual(page.inner_text("#coverCount"), "4 / 6")
        page.click("#coverReset")
        page.click("#stageCoverSave")
        page.wait_for_selector("#coverDiscard", state="hidden")
        self.assertEqual(writes, [mixed, []])
        self.assertFalse(errors)

    def test_stage_cover_icons_paint_without_external_sprite(self):
        defaults = [{"id": f"builtin-{i}", "url": f"/assets/templates/stage-covers/cover-{i}.webp"} for i in (1, 2, 3)]
        context, page, _, _ = self.open_page("/manage.html", self.manage_routes() + [
            ("**/assets/ui-actions.svg", lambda route: route.abort()),
            ("**/api/stage/covers", json_route({"code": 0, "data": {"slides": [], "builtins": defaults}})),
        ])
        self.addCleanup(context.close)
        page.click("#manageMore")
        page.click("#tab-stage")
        page.wait_for_selector(".cover-pick")
        page.locator(".cover-pick").nth(1).click()
        page.click("#coverRemove")
        for button in page.locator("#coverEditor .cover-icon-btn:visible").all():
            with self.subTest(button=button.get_attribute("aria-label")):
                icon = button.locator("svg")
                painted = button.screenshot()
                icon.evaluate("el => el.style.visibility = 'hidden'")
                self.assertNotEqual(painted, button.screenshot())
                icon.evaluate("el => el.style.visibility = ''")

    def test_stage_cover_batch_limit_and_partial_failure(self):
        defaults = [{"id": f"builtin-{i}", "url": f"/assets/templates/stage-covers/cover-{i}.webp"} for i in (1, 2, 3)]
        received = []

        def upload(route):
            name = next(name for name in [ch + ".png" for ch in "abcdef"] if name.encode() in route.request.post_data_buffer)
            received.append(name)
            if name == "b.png" and len(received) == 2:
                route.fulfill(status=400, json={"code": 1, "msg": "图片无法解码"})
            else:
                route.fulfill(json={"code": 0, "data": {"slide": {"id": name, "url": defaults[0]["url"]}}})

        context, page, errors, _ = self.open_page("/manage.html", self.manage_routes() + [
            ("**/api/stage/covers", json_route({"code": 0, "data": {"slides": [], "builtins": defaults}})),
            ("**/api/stage/covers/upload", upload),
        ])
        self.addCleanup(context.close)
        page.click("#manageMore")
        page.click("#tab-stage")
        page.wait_for_selector(".cover-pick")
        self.assertEqual(page.inner_text("#stageCoverStatus"), "")
        files = [{"name": name + ".png", "mimeType": "image/png", "buffer": b"fixture"} for name in "abcdef"]
        picker = page.locator("#stageCoverFile")
        picker.set_input_files(files)
        page.locator("#actionDialog[open]").wait_for()
        page.keyboard.press("Escape")
        self.assertEqual(received, [])
        page.get_by_text("已取消选图", exact=False).wait_for()
        picker.set_input_files(files[:3])
        page.get_by_text("已加入草稿 2/3 张。上传失败：b.png", exact=False).wait_for()
        self.assertEqual(received, ["a.png", "b.png", "c.png"])
        self.assertEqual(page.inner_text("#coverCount"), "5 / 6")
        picker.set_input_files(files)
        page.get_by_role("button", name="替换草稿").click()
        page.get_by_text("已加入草稿 6/6 张。", exact=False).wait_for()
        self.assertEqual(page.inner_text("#coverCount"), "6 / 6")
        self.assertEqual(page.inner_text("#stageCoverStatus"), "已加入草稿 6/6 张。")
        self.assertTrue(page.locator(".cover-tools #stageCoverSave").is_enabled())
        self.assertEqual(received[3:], [file["name"] for file in files])
        self.assertFalse(errors)

    def test_tabs_cards_tts_and_admin_render(self):
        context, page, page_errors, console_errors = self.open_page(
            "/manage.html", self.manage_routes())
        page.wait_for_selector("#avatarGrid .avatar-card", timeout=10000)
        self.assertIn("鲲泰双翼", page.locator("#avatarGrid").evaluate("n=>n.previousElementSibling.innerText"))
        self.assertEqual(page.locator("#avatarGrid .avatar-card").count(), 3)
        self.assertEqual(page.locator(".kt-tab").count(), 6)
        self.assertIn("舞台待机", page.locator("#tab-stage").inner_text())

        apply_btn = page.locator("#avatarGrid .avatar-card").nth(0).locator(
            "button", has_text="应用此模板")
        live_btn = page.locator("#avatarGrid .avatar-card").nth(1).locator(
            "button", has_text="当前真人模板")
        pending_btn = page.locator("#avatarGrid .avatar-card").nth(2).locator(
            "button[title='生成完成后才能使用']")
        self.assertEqual(page.locator("#avatarGrid .avatar-name").first.inner_text(), "模板候选")
        self.assertFalse(apply_btn.is_disabled())
        self.assertTrue(live_btn.is_disabled())
        self.assertTrue(pending_btn.is_disabled())

        # 模板卡片改为「应用此模板」→ POST /api/avatar/activate，成功后刷新列表
        posts = []
        page.on("request", lambda r: posts.append(r.post_data) if r.method == "POST" else None)
        apply_btn.click()
        self.assertIn("模板候选", page.inner_text("#actionDetail"))
        page.keyboard.press("Escape")
        self.assertFalse(any('"tpl_demo"' in (p or "") for p in posts))
        apply_btn.click()
        page.click("#actionAccept")
        page.wait_for_timeout(500)
        self.assertTrue(any('"tpl_demo"' in (p or "") for p in posts), posts)
        # 未完成形象即使被直接调用也不会打开
        page.evaluate("window.__opened=[]; window.open=function(u){window.__opened.push(u); return null;}; 0")
        page.evaluate("useAvatar('x%20pending')")
        self.assertEqual(page.evaluate("window.__opened"), [])

        # TTS Tab + 连接测试
        page.click("#tab-tts")
        page.wait_for_timeout(200)
        self.assertTrue(page.is_visible("#pane-tts"))
        self.assertEqual(page.evaluate("location.hash"), "#tts")
        page.locator("#pane-tts button", has_text="连接设置").click()
        page.locator("#pane-tts button", has_text="连接测试").click()
        page.wait_for_function(
            "document.getElementById('serverStatusText').textContent === '已连接'",
            timeout=5000,
        )
        self.assertEqual(page.locator(".voice-row").count(), 4)
        self.assertEqual(page.inner_text("#voiceCount").strip(), "4 个音色")
        self.assertTrue(page.locator("#voiceFilterSummary").is_hidden())

        # 带 &/引号的语音名也要能正确选中（onclick 参数已编码）
        special_row = page.locator(".voice-row", has_text="v&'q")
        special_row.locator("button[title='选用此音色']").click()
        self.assertEqual(page.input_value("#synthVoice"), "v&'q")

        # 搜索 / 筛选 / 选中摘要
        page.fill("#voiceSearch", "clone")
        self.assertEqual(page.locator(".voice-row:visible").count(), 1)
        page.fill("#voiceSearch", "")
        page.click('[data-filter="clone"]')
        self.assertEqual(page.locator(".voice-row:visible").count(), 1)
        page.locator(".voice-row:visible").first.locator("button[title='选用此音色']").click()
        self.assertIn("clone_1", page.inner_text("#selectedVoiceCard"))
        page.click('[data-filter="all"]')

        # 展开更多后进入管理后台
        page.click("#manageMore")
        page.click("#tab-admin")
        page.wait_for_function(
            "document.getElementById('sessionCount').textContent.trim() === '1'",
            timeout=5000,
        )
        self.assertIn("SID: sid-1", page.inner_text("#sessionsContainer"))

        # 设置 Tab：全局配置只读表（含版本/构建行）
        page.click("#tab-settings")
        page.wait_for_function(
            "document.querySelectorAll('#configTable tbody tr').length === 7",
            timeout=5000,
        )
        self.assertEqual(page.locator("#configTable tbody tr").count(), 7)
        self.assertIn("数字人模型", page.inner_text("#configTable"))
        self.assertIn("版本 / 构建", page.inner_text("#configTable"))

        self.assertEqual(page_errors, [])
        self.assertEqual(console_errors, [])
        context.close()

    def test_tts_voice_library_redesign(self):
        curated = {
            "voices": ["voice_a", "zh_fleurs_f01"],
            "uploaded_voices": [
                {"name": "zh_fleurs_f01", "consent": "consent_seed_fleurs_1",
                 "speaker_description": "林清雅 · 清亮女声", "ref_text": "起初，他被送往医院。"},
                {"name": "zh_meet_m01", "consent": "consent_seed_aishell_1",
                 "speaker_description": "周明远 · 清朗男声", "ref_text": "然后的话您可以对外租出去。"},
                {"name": "clone_x", "consent": "consent_user_1",
                 "speaker_description": "我的克隆女声"},
                # 同一批参考音共用描述前缀：名称必须取后半段，否则这一组全叫「Spark 音频」
                {"name": "zh_spark_nezha", "consent": "consent_user_spark_1",
                 "speaker_description": "Spark 音频 · 哪吒"},
                {"name": "zh_spark_mayun", "consent": "consent_user_spark_1",
                 "speaker_description": "Spark 音频 · 马云"},
                {"name": "zh_f5_basic", "consent": "consent_user_spark_1",
                 "speaker_description": "F5-TTS 基础参考 · 太乙真人"},
            ],
        }
        host_voices = {"code": 0, "data": {
            **curated, "default": "zh_meet_m01", "tts_server": "http://127.0.0.1:8002"}}
        programme_posts = []

        def _programme_route(route):
            if route.request.method == "POST":
                try:
                    programme_posts.append(json.loads(route.request.post_data or "{}"))
                except Exception:
                    programme_posts.append({})
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "code": 0, "data": {"version": 1, "voice": "zh_meet_m01",
                                    "updated_at": 0, "updated_by": "",
                                    "default_voice": "zh_meet_m01"}}))

        routes = self.manage_routes(voices=curated)
        routes.append(("**/api/programme", _programme_route))
        context, page, page_errors, console_errors = self.open_page(
            "/manage.html", routes, host_voices=host_voices)
        page.click("#tab-tts")
        page.wait_for_selector(".voice-row", timeout=10000)
        # /api/host/voices 回来后会重绘一次列表并打上默认标签
        page.wait_for_selector(".tts-tag.is-default", timeout=10000)

        self.assertEqual(page.locator(".voice-row").count(), 7)
        self.assertEqual(page.inner_text("#voiceCount").strip(), "7 个音色")
        self.assertEqual(page.locator('.voice-row[data-kind="curated"]').count(), 2)
        self.assertEqual(page.locator('.voice-row[data-kind="clone"]').count(), 4)
        self.assertFalse(page.locator(".voice-row .tts-tag.is-curated").count())

        # 会议默认音色来自 /api/host/voices 的 default（config.yaml REF_FILE）
        default_row = page.locator(".voice-row", has=page.locator(".tts-tag.is-default"))
        self.assertEqual(default_row.get_attribute("data-name"), "zh_meet_m01")
        self.assertEqual(page.locator(".tts-tag.is-default").first.inner_text(), "默认")
        page.locator("#pane-tts button", has_text="连接设置").click()
        hint = page.inner_text("#defaultVoiceHint")
        self.assertIn("会议默认音色", hint)
        self.assertIn("周明远", hint)
        self.assertIn("zh_meet_m01", hint)

        # 共享前缀 / 泛称前缀的描述：名称取后半段，前缀落到描述位
        self.assertEqual(page.locator('.voice-row[data-name="zh_spark_nezha"] .voice-label').inner_text(), "哪吒")
        self.assertEqual(page.locator('.voice-row[data-name="zh_spark_mayun"] .voice-label').inner_text(), "马云")
        self.assertEqual(page.locator('.voice-row[data-name="zh_f5_basic"] .voice-label').inner_text(), "太乙真人")
        self.assertIn("Spark 音频", page.locator('.voice-row[data-name="zh_spark_nezha"] .voice-desc').inner_text())
        self.assertEqual(page.locator('.voice-row[data-name="zh_fleurs_f01"] .voice-label').inner_text(), "林清雅")

        # 克隆音色必须带「内部测试·禁商用」标签；选中后详情卡显示使用限制
        self.assertEqual(page.locator(".tts-policy-banner").count(), 0)
        self.assertIn("不可用于对外商业演示", page.locator(".clone-policy-note").text_content())
        self.assertEqual(
            page.locator('.voice-row[data-name="clone_x"] .tts-tag.is-restricted').inner_text(),
            "内部测试·禁商用")
        page.locator('.voice-row[data-name="clone_x"] button[title="选用此音色"]').click()
        self.assertEqual(page.locator("#selectedVoiceCard .is-restricted").inner_text(), "内部测试·禁商用")

        filters = " ".join(page.inner_text("#voiceFilters").split())
        for chip in ("全部 7", "女声 2", "男声 1", "精选 3", "种子 0", "我的克隆 4"):
            self.assertIn(chip, filters)
        page.click('[data-filter="curated"]')
        # 精选筛选同时包含真实精选音色与服务端固定音色（voice_a）
        self.assertEqual(page.locator(".voice-row:visible").count(), 3)
        self.assertEqual(page.inner_text("#voiceFilterSummary"), "显示 3 / 7")
        page.click('[data-filter="clone"]')
        self.assertEqual(page.locator(".voice-row:visible").count(), 4)
        page.click('[data-filter="all"]')
        page.fill("#voiceSearch", "哪吒")
        self.assertEqual(page.locator(".voice-row:visible").count(), 1)
        page.fill("#voiceSearch", "")
        self.assertTrue(page.is_visible("#voiceSearch"))
        self.assertTrue(page.is_visible("#selectedVoiceCard"))

        # 「用于主持」现在统一写编导台「节目设置」（/api/programme），不再在
        # 浏览器里自存音色；取消确认时不写入。
        page.evaluate("window.__opened=[]; window.open=function(u){window.__opened.push(u); return null;}; 0")
        use_button = page.locator('#selectedVoiceCard button[title="设为主持音色并打开主持页"]')
        page.locator('.voice-row[data-name="zh_fleurs_f01"] button[title="选用此音色"]').click()
        use_button.click()
        page.wait_for_timeout(200)
        self.assertIn("当前默认「周明远」", page.inner_text("#actionDetail"))
        page.get_by_role("button", name="取消", exact=True).click()
        self.assertEqual(programme_posts, [])
        self.assertIsNone(page.evaluate("localStorage.getItem('kunyu_host_voice_v1')"))

        # 选的本身就是会议默认音色：不需要再确认，写入节目设置并打开主持页
        page.locator('.voice-row[data-name="zh_meet_m01"] button[title="选用此音色"]').click()
        use_button.click()
        page.wait_for_timeout(300)
        self.assertFalse(page.is_visible("#actionDialog"))
        self.assertEqual(programme_posts[-1].get("voice"), "zh_meet_m01", programme_posts)
        self.assertIn("/host.html", page.evaluate("window.__opened[0]"))
        self.assertIsNone(page.evaluate("localStorage.getItem('kunyu_host_voice_v1')"))

        # 不再提供独立「保存」按钮：连接成功后地址自动记住，刷新页面仍可用。
        self.assertEqual(page.locator(".tts-save-btn").count(), 0)
        page.locator("#btnCheckServer").click()
        page.wait_for_function("localStorage.getItem('tts_config') !== null", timeout=8000)
        saved = json.loads(page.evaluate("localStorage.getItem('tts_config')"))
        self.assertEqual(saved.get("serverUrl"), page.input_value("#serverUrl").strip())
        self.assertNotIn('bi-floppy', manage_html())
        self.assertIn("escapeHtml(uploadedName)", manage_html())
        self.assertEqual(page_errors, [])
        self.assertEqual(console_errors, [])
        context.close()

    def test_design_to_clone_and_narration(self):
        wav = clone_sample_wav()
        calls, uploads = [], []

        def speech(route):
            calls.append(route.request.post_data_json)
            route.fulfill(content_type="audio/wav", body=wav)

        def voices(route):
            if route.request.method == "POST":
                uploads.append(route.request.post_data_buffer)
                route.fulfill(json={"voice": {"name": "designed"}})
            else:
                route.fulfill(json={"voices": ["voice_a"], "uploaded_voices": []})

        routes = self.manage_routes() + [
            ("**/v1/audio/voices", voices), ("**/api/tts/design", speech),
            ("**/v1/audio/speech", speech), ("**/api/host/status", json_route(HOST_STATUS_IDLE)),
            ("**/api/tts/transcribe", json_route({"code": 0, "data": {"text": "你好，欢迎使用鲲语 AI 会议主持。"}})),
        ]
        ctx, page, errors, _ = self.open_page("/manage.html#tts", routes, width=390)
        self.addCleanup(ctx.close)
        page.set_default_timeout(8000)
        page.wait_for_selector(".voice-row")
        page.click("#openVoiceDesign")
        page.click("#designPresets button:first-child")
        prompt = page.input_value("#designPrompt")
        ref = "大家好，欢迎参加今天的会议。"
        page.fill("#designText", ref)
        page.click("#designForm [type=submit]")
        page.wait_for_selector("#designResults audio")
        self.assertEqual(calls, [{"description": prompt, "language": "Chinese", "text": ref}])
        page.fill("#designPrompt", "改动")
        page.click("#designResults .btn-link")
        self.assertEqual(page.input_value("#designPrompt"), prompt)
        page.locator("#designResults button").first.click()
        page.fill("#cloneName", "designed")
        page.wait_for_selector("#btnCloneGate:enabled")
        self.assertEqual(page.input_value("#cloneRefText"), ref)
        self.assertEqual(page.input_value("#cloneDescription"), prompt)
        page.click("#btnCloneGate")
        page.wait_for_function("document.getElementById('cloneGateStatus').innerText.includes('验收通过')")
        self.assertTrue(page.is_disabled("#btnUpload"))
        self.assertEqual(uploads, [])
        page.check("#cloneConsentCheck")
        page.click("#btnUpload")
        page.wait_for_selector("#cloneResult:not([hidden])")
        self.assertEqual(len(uploads), 1)
        self.assertIn(b"consent_v1_", uploads[0])
        self.assertIn(prompt.encode(), uploads[0])
        page.keyboard.press("Escape")
        page.click("#openNarration")
        page.select_option("#narrator", "voice_a")
        for script, seconds in [("第一段。\n第二段。", 8.45),
                                ("1\n00:00:01,000 --> 00:00:06,000\n第一句。", 6)]:
            page.fill("#narrationText", script)
            page.click("#narrationForm [type=submit]")
            with page.expect_download() as result:
                page.click("#narrationForm a:visible")
            with wave.open(str(result.value.path())) as audio:
                self.assertAlmostEqual(audio.getnframes()/audio.getframerate(), seconds, places=2)
        page.fill("#narrationText", "1\n00:00:00,000 --> 00:00:01,000\n太长。")
        page.click("#narrationForm [type=submit]")
        page.wait_for_function("document.querySelector('#narrationForm small').innerText.includes('超出字幕时间')")
        self.assertFalse(page.is_visible("#narrationForm a"))
        self.assertEqual(errors, [])

    def test_voice_clone_studio_upload_flow(self):
        wav = clone_sample_wav()
        created = {"done": False}
        upload_bodies = []

        def voices_handler(route):
            if route.request.method == "POST":
                created["done"] = True
                upload_bodies.append(route.request.post_data or "")
                route.fulfill(status=200, json={"voice": {"name": "my_sample"}})
                return
            payload = {
                "voices": ["voice_a"],
                "uploaded_voices": [{"name": "clone_1", "ref_text": "参考文本"}],
            }
            if created["done"]:
                payload["uploaded_voices"].append({
                    "name": "my_sample",
                    "ref_text": "大家好，欢迎参加今天的会议。",
                    "speaker_description": "测试克隆 · 女声",
                })
            route.fulfill(status=200, json=payload)

        def transcribe_handler(route):
            body = route.request.post_data or ""
            gate = "clone-gate.wav" in body
            text = ("你好，欢迎使用鲲语 AI 会议主持。" if gate
                    else "大家好，欢迎参加今天的会议。")
            route.fulfill(status=200, json={
                "code": 0,
                "data": {"text": text, "audio_sec": 4.0 if gate else 3.0, "infer_ms": 120},
            })

        def speech_handler(route):
            route.fulfill(status=200, content_type="audio/wav", body=wav)

        routes = self.manage_routes()
        routes.append(("**/v1/audio/voices", voices_handler))
        routes.append(("**/api/tts/transcribe", transcribe_handler))
        routes.append(("**/v1/audio/speech", speech_handler))
        # 克隆验收/创建要求会议空闲；本测试只验证页面流程，不碰生产
        routes.append(("**/api/host/status", json_route(HOST_STATUS_IDLE)))

        context, page, page_errors, console_errors = self.open_page("/manage.html", routes)
        page.click("#tab-tts")
        page.wait_for_selector(".voice-row", timeout=10000)
        page.locator("#pane-tts button", has_text="新建克隆音色").click()
        page.wait_for_selector("#cloneDialog[open]", timeout=5000)

        # 三步向导默认状态：未选样本时不能创建
        self.assertTrue(page.is_visible("#cloneStudio"))
        self.assertEqual(page.locator(".clone-stepper-item").count(), 3)
        self.assertFalse(page.is_visible("#cloneResult"))
        self.assertTrue(page.is_disabled("#btnUpload"))

        page.set_input_files("#cloneAudioFile", {
            "name": "my_sample.wav",
            "mimeType": "audio/wav",
            "buffer": wav,
        })
        page.wait_for_selector("#cloneSample:not([hidden])", timeout=10000)
        page.wait_for_function(
            "document.querySelectorAll('#cloneChecks .clone-check').length >= 4",
            timeout=10000,
        )
        page.wait_for_function(
            "document.getElementById('cloneTrimInfo').textContent.includes('裁剪')",
            timeout=10000,
        )
        # 自动识别参考文本 + 根据文件名推荐名称
        page.wait_for_function(
            "document.getElementById('cloneRefText').value.includes('会议')",
            timeout=10000,
        )
        self.assertEqual(page.input_value("#cloneName"), "my_sample")
        self.assertTrue(page.is_checked("#cloneTrimSilence"))
        page.fill("#cloneDescription", "测试克隆 · 女声")
        self.assertTrue(page.is_disabled("#btnUpload"))

        # 验收试听是硬性门槛；通过后仍要勾选授权才可创建
        page.wait_for_function(
            "!document.getElementById('btnCloneGate').disabled",
            timeout=10000,
        )
        page.click("#btnCloneGate")
        page.wait_for_function(
            "document.getElementById('cloneGateStatus').textContent.includes('验收通过')",
            timeout=20000,
        )

        # 授权是硬性门槛；验收 + 勾选后创建按钮可用
        page.check("#cloneConsentCheck", force=True)
        self.assertTrue(page.is_enabled("#btnUpload"))
        page.click("#btnUpload")

        page.wait_for_selector("#cloneResult:not([hidden])", timeout=15000)
        page.wait_for_function(
            "document.getElementById('cloneResultName').textContent.includes('my_sample')",
            timeout=5000,
        )
        page.wait_for_function(
            "!document.getElementById('clonePreviewStatus').textContent.includes('正在提取')",
            timeout=15000,
        )
        self.assertIn("试听", page.inner_text("#clonePreviewStatus"))
        self.assertTrue(page.is_hidden("#cloneStudio"))

        # 授权编号可审计；上传契约字段与裁剪后的 WAV 文件名正确
        self.assertTrue(page.is_visible("#cloneConsentAudit"))
        self.assertRegex(page.inner_text("#cloneConsentAuditValue"), r"^consent_v1_\d{14}_")
        self.assertEqual(len(upload_bodies), 1)
        body = upload_bodies[0]
        for field in ('name="audio_sample"', 'name="name"', 'name="consent"',
                      'name="ref_text"', 'name="speaker_description"'):
            self.assertIn(field, body)
        self.assertIn("my_sample-clone.wav", body)
        self.assertIn("consent_v1_", body)

        # 「再创建一个」回到空白向导
        page.click(".clone-success-reset")
        page.wait_for_selector("#cloneStudio:not([hidden])", timeout=5000)
        self.assertTrue(page.is_hidden("#cloneResult"))
        self.assertEqual(page.input_value("#cloneRefText"), "")
        self.assertEqual(page.input_value("#cloneName"), "")
        self.assertFalse(page.is_checked("#cloneConsentCheck"))
        self.assertEqual(page_errors, [])
        self.assertEqual(console_errors, [])
        context.close()

    def test_voice_clone_studio_validation_blocks_short_and_reserved(self):
        wav = clone_sample_wav(seconds=0.5, lead=0.05, trail=0.05)
        routes = self.manage_routes(voices={"voices": ["voice_a"], "uploaded_voices": []})
        routes.append(("**/api/tts/transcribe", lambda route: route.fulfill(status=200, json={
            "code": 0, "data": {"text": "你好。", "audio_sec": 0.4, "infer_ms": 80},
        })))
        routes.append(("**/api/host/status", json_route(HOST_STATUS_IDLE)))

        context, page, page_errors, console_errors = self.open_page("/manage.html", routes)
        page.click("#tab-tts")
        page.wait_for_selector(".voice-row", timeout=10000)
        page.locator("#pane-tts button", has_text="新建克隆音色").click()
        page.wait_for_selector("#cloneDialog[open]", timeout=5000)
        page.set_input_files("#cloneAudioFile", {
            "name": "too_short.wav",
            "mimeType": "audio/wav",
            "buffer": wav,
        })
        page.wait_for_selector("#cloneAnalysis:not([hidden])", timeout=10000)
        self.assertIn("需 1–10 秒", page.inner_text("#cloneChecks"))
        page.wait_for_function(
            "document.getElementById('cloneRefText').value.includes('你好')",
            timeout=10000,
        )
        page.check("#cloneConsentCheck", force=True)
        self.assertTrue(page.is_disabled("#btnUpload"))
        self.assertIn("1–10 秒", page.inner_text("#cloneSubmitHint"))

        # 预置 / 精选音色名称不能覆盖
        page.fill("#cloneName", "voice_a")
        page.wait_for_selector("#cloneNameError:not([hidden])", timeout=5000)
        self.assertIn("精选", page.inner_text("#cloneNameError"))
        self.assertTrue(page.is_disabled("#btnUpload"))
        self.assertEqual(page_errors, [])
        self.assertEqual(console_errors, [])
        context.close()

    def test_avatar_api_failure_shows_error_and_retry_recovers(self):
        context, page, page_errors, _ = self.open_page(
            "/manage.html", [("**/api/avatar", text_error_route(500))]
        )
        page.wait_for_selector("#avatarGrid .empty-state", timeout=5000)
        self.assertIn("形象列表加载失败", page.inner_text("#avatarGrid"))
        self.assertIn("HTTP 500", page.inner_text("#avatarGrid"))
        self.assertEqual(page.locator("#avatarGrid .skeleton").count(), 0)

        page.unroute("**/api/avatar")
        page.route("**/api/avatar", json_route(AVATARS))
        page.locator("#avatarGrid").get_by_role("button", name="重新加载").click()
        page.wait_for_selector("#avatarGrid .avatar-card", timeout=5000)
        self.assertIn("鲲泰双翼", page.locator("#avatarGrid").evaluate("n=>n.previousElementSibling.innerText"))
        self.assertEqual(page.locator("#avatarGrid .avatar-card").count(), 3)
        self.assertEqual(page_errors, [])
        context.close()

    def test_admin_api_failure_shows_error_and_retry_recovers(self):
        context, page, page_errors, _ = self.open_page(
            "/manage.html#admin",
            [
                ("**/api/admin/config", text_error_route(500)),
                ("**/api/admin/sessions", text_error_route(500)),
                ("**/api/admin/metrics*", json_route(METRICS)),
                ("**/api/host/status", json_route(HOST_STATUS)),
            ],
        )
        page.wait_for_function(
            "document.getElementById('sessionsContainer').innerText.includes('会话列表加载失败')",
            timeout=5000,
        )
        self.assertIn("会话列表加载失败", page.inner_text("#sessionsContainer"))

        page.click("#tab-settings")
        page.wait_for_function(
            "document.getElementById('configTable').innerText.includes('加载失败')",
            timeout=5000,
        )
        self.assertIn("加载失败", page.inner_text("#configTable"))
        self.assertEqual(page.locator("#configTable .skeleton").count(), 0)

        page.unroute("**/api/admin/config")
        page.unroute("**/api/admin/sessions")
        page.route("**/api/admin/config", json_route(CONFIG))
        page.route("**/api/admin/sessions", json_route(SESSIONS))
        page.locator("#configTable button", has_text="重试").click()
        page.wait_for_function(
            "document.querySelectorAll('#configTable tbody tr').length === 7",
            timeout=5000,
        )
        page.click("#tab-admin")
        page.locator("#sessionsContainer button", has_text="重试").click()
        page.wait_for_selector("#sessionsContainer .session-card", timeout=5000)
        self.assertEqual(page.inner_text("#sessionCount").strip(), "1")
        self.assertEqual(page_errors, [])
        context.close()

    def test_create_modal_defaults_and_empty_submit_does_not_post(self):
        context, page, page_errors, _ = self.open_page(
            "/manage.html", self.manage_routes())
        page.wait_for_selector("#avatarGrid .avatar-card", timeout=10000)

        posts = []
        page.on("request", lambda r: posts.append((r.method, r.url)) if r.method == "POST" else None)
        page.locator("#pane-avatars button", has_text="新建形象").click()
        page.wait_for_selector("#createModal.show", timeout=3000)
        self.assertEqual(page.input_value("#createImgSize"), "256")
        page.click("#createSubmit")
        page.wait_for_timeout(300)
        self.assertEqual(posts, [])
        self.assertFalse(page.is_visible("#createError"))
        self.assertEqual(page_errors, [])
        context.close()

    def test_all_managed_pages_have_no_duplicate_ids_or_missing_onclick_functions(self):
        pages = [
            "/manage.html",
            "/avatar.html",
            "/avatars.html",
            "/admin.html",
            "/tts/index.html",
            "/tts/voice.html",
            "/minutes.html",
        ]
        for path in pages:
            context, page, page_errors, console_errors = self.open_page(
                path, self.manage_routes())
            page.wait_for_timeout(1200)

            missing = page.evaluate(r"""
                () => {
                  const names = new Set();
                  document.querySelectorAll('[onclick]').forEach(el => {
                    const m = el.getAttribute('onclick').match(/^\s*([A-Za-z_$][\w$]*)\s*\(/);
                    if (m) names.add(m[1]);
                  });
                  return [...names].filter(n => typeof window[n] !== 'function');
                }
            """)
            dup_ids = page.evaluate(r"""
                () => {
                  const seen = {}, dup = [];
                  document.querySelectorAll('[id]').forEach(el => {
                    if (seen[el.id]) dup.push(el.id); else seen[el.id] = 1;
                  });
                  return [...new Set(dup)];
                }
            """)
            self.assertEqual(missing, [], path)
            self.assertEqual(dup_ids, [], path)
            self.assertEqual(page_errors, [], path)
            self.assertEqual(console_errors, [], path)
            context.close()


if __name__ == "__main__":
    unittest.main()
