"""Real remote-rehearsal UI with isolated in-memory show and avatar API."""
import asyncio
import os
import unittest
from pathlib import Path

try:
    from playwright.async_api import async_playwright
except ImportError:  # optional browser suite
    async_playwright = None


@unittest.skipUnless(async_playwright, "playwright 未安装")
class AvatarChoiceTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pw = await async_playwright().start()
        self.browser = await self.pw.chromium.launch(
            executable_path=os.environ.get("CHROMIUM_EXECUTABLE") or None,
            args=["--no-sandbox"])
        self.page = await self.browser.new_page(viewport={"width": 1500, "height": 1000})
        self.root = Path(__file__).resolve().parents[1] / "web"
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.posts = []
        self.reject = False
        self.mismatch = False
        self.show_commands = []
        self.granted = False
        self.stage_scene = 'avatar_live'
        self.stage_telemetry = dict(page="index.html", viewport=dict(visible=True, width=960, height=540),
                                    applied_revision=1, last_seen_age_sec=0)
        self.desired = 'disconnected'
        self.conn = 'idle'
        self.safety = False
        self.deck = False
        self.history = False
        self.rebind = False
        self.manual_ends=[]
        self.end_failure=False
        self.choices = [("tpl_t16", "会议室"), ("tpl_t22", "深蓝主持"),
                        ("tpl_t23", "另一形象"), ("custom", "自定义")]
        self.active = "tpl_t16"
        await self.page.route("**/*", self.route)
        self.page_errors = []
        self.page.on("pageerror", lambda error: self.page_errors.append(str(error)))
        # 内嵌的议程页有独立沙箱，不向它注入编导身份。
        await self.page.add_init_script(
            "if (self === top) sessionStorage.setItem('kunyu_show_actor_v1','tester')")
        await self.page.goto("http://127.0.0.1/console-next.html?rehearsal=1&remote=1")
        self.page.set_default_timeout(4000)
        await self.page.locator('#directorConsentAllow').click()
        # 等首次连接指令的回执到达，再进入可编辑场景，不把取得租约当作媒体就绪。
        await self.page.wait_for_function(
            "() => KunyuRehearsal.status().writable && KunyuRehearsal.state.avatar.desired === 'connected'")
        await self.page.locator('[data-source="avatar"]').click()
        await self.page.get_by_text("会议室", exact=True).first.wait_for()
        self.take = self.page.locator("#take")
        self.voice = self.page.locator("#draftHostVoice")
        await self.voice.locator('option[value="zh_fleurs_f01"]').wait_for(state="attached")

    async def asyncTearDown(self):
        self.release.set()
        await self.browser.close()
        await self.pw.stop()
        self.assertEqual(self.page_errors, [])

    def show_state(self):
        return {"revision": 1,
                "program": {"scene": self.stage_scene, "prev":[{"scene":"avatar_live"}] if self.history else []}, "preview": {"scene": "avatar_live"},
                "audio": {"muted": self.safety}, "captions": {"visible": not self.safety},
                "graphic": {"program": {"id":"a"*32,"kind":"deck","page":1,"title":"演示"} if self.deck else None},
                "lease": {"actor": "tester", "id": "lease", "control_run": "fixture-run",
                          "expires_at": 9000000000000} if self.granted else None,
                "stage": {"online": True, **self.stage_telemetry},
                "avatar": {"desired": self.desired, "conn": self.conn}}

    async def route(self, r):
        from urllib.parse import urlparse
        path = urlparse(r.request.url).path
        if path == "/api/avatar":
            data = [{"avatar_id": key, "name": name, "in_use": key == self.active,
                     "status": "completed", "renderable": key == self.active}
                    for key, name in self.choices]
            await r.fulfill(json={"code": 0, "data": {"avatars": data}})
        elif path == "/api/show/state":
            await r.fulfill(json={"code": 0, "data": self.show_state()})

        elif path == "/api/host/status":
            await r.fulfill(json={"code":0,"data":{"started_at":1234.5,"brain":{"state":"discussing"}}})
        elif path == "/api/host/end-with-stage":
            self.manual_ends.append(r.request.post_data_json)
            if self.end_failure:
                await r.fulfill(status=409,json={"code":-1,"message":"会议或修订号已变化"})
            else:
                self.desired, self.conn = "disconnected", "idle"
                await r.fulfill(json={"code":0,"data":{"host_ended":True,"stage":{"degraded":False,"ack":{"acked":True}}}})
        elif path == "/api/host/voices":
            await r.fulfill(json={"code": 0, "data": {"voices": ["zh_fleurs_f01", "zh_meet_m01"], "default":"zh_meet_m01"}})
        elif path == "/api/show/command":
            if r.request.post_data_json["action"] == "lease_acquire":
                self.granted = True
                await r.fulfill(json={"code":0, "data":{"lease_id":"lease","state":self.show_state()}})
                return
            self.show_commands.append(r.request.post_data_json["action"])
            if self.show_commands[-1] == "avatar_start":
                self.desired, self.conn = "connected", "connected"
            elif self.show_commands[-1] == "lease_release":
                self.granted = False
            await r.fulfill(json={"code":0, "data":{"degraded":False, "state":self.show_state()}})
        elif path == "/api/avatar/activate":
            body = r.request.post_data_json
            self.posts.append(body)
            self.started.set()
            await self.release.wait()
            if self.reject:
                await r.fulfill(status=409, json={"code": -1, "msg": "会议进行中，请结束后再切换"})
            else:
                self.active = body["avatar_id"]
                data={"avatar_id": self.active, "changed": True, "voice": ("wrong" if self.mismatch else body.get("voice"))}
                if self.rebind:
                    data.update(voice_changed=False, stage_reconnect={"delivered":True, "acked":True})
                await r.fulfill(json={"code": 0, "data": data})
        elif (self.root / path.lstrip("/")).is_file():
            await r.fulfill(path=self.root / path.lstrip("/"))
        else:
            await r.fulfill(status=404, body="Not found")

    async def select(self, key):
        # 形象库开关按钮的可访问名带装饰性箭头（CSS ::after "⌄"），按角色精确匹配会失配，改用结构定位。
        await self.page.locator(".host-choices > button").first.click()
        await self.page.locator('#hostLibrary [data-id="%s"]' % key).click()

    async def edit_before_connection(self):
        # 接管后页面会自动连数字人（2026-12-11）；这些用例验证的是“尚未连接”
        # 时的形象/音色草稿，回到 disconnected 再选，避免被连接保留门禁挡住。
        self.desired, self.conn = "disconnected", "idle"
        await self.page.evaluate("KunyuRehearsal.refresh()")

    async def test_selection_previews_without_changing_stage(self):
        await self.edit_before_connection()
        await self.select("tpl_t22")
        self.assertTrue(await self.take.is_disabled())
        self.assertTrue(await self.page.locator("#apply").is_hidden())
        self.assertEqual(await self.page.get_by_role("button", name="启用此形象", exact=True).count(), 0)
        self.assertIn("换形象时请选择音色", await self.page.locator("#avatarProfileHint").inner_text())
        await self.voice.select_option("zh_fleurs_f01")
        self.assertFalse(await self.take.is_disabled())
        # The name belongs in the monitor header, never over the presenter or captions.
        self.assertTrue(await self.page.locator("#previewSource").is_visible())
        self.assertIn("深蓝主持", await self.page.locator("#previewSource").inner_text())
        self.assertFalse(await self.page.locator("#preview span").is_visible())
        self.assertEqual(self.posts, [])
        # 接管时已经自动发过一次 avatar_start。
        self.assertEqual(self.show_commands, ["avatar_start"])

    async def test_take_binds_exact_face_and_voice_even_if_draft_changes(self):
        await self.edit_before_connection()
        await self.select("tpl_t22")
        await self.voice.select_option("zh_fleurs_f01")
        await self.take.click()
        await asyncio.wait_for(self.started.wait(), timeout=3)
        await self.select("tpl_t23")
        self.release.set()
        await self.page.locator("#message").filter(has_text="形象和音色已应用").wait_for()
        self.assertEqual(self.posts, [{"avatar_id": "tpl_t22", "voice":"zh_fleurs_f01", "force": False}])
        self.assertEqual(self.active, "tpl_t22")
        # The name belongs in the monitor header, never over the presenter or captions.
        self.assertTrue(await self.page.locator("#previewSource").is_visible())
        self.assertIn("另一形象", await self.page.locator("#previewSource").inner_text())
        self.assertFalse(await self.page.locator("#preview span").is_visible())
        self.assertTrue(await self.take.is_disabled())


    async def test_keep_programme_voice_is_a_real_choice_not_a_disabled_placeholder(self):
        self.release.set()
        await self.edit_before_connection()
        await self.select("tpl_t22")
        self.assertTrue(await self.take.is_disabled())
        await self.voice.select_option(label="保留当前节目音色")
        self.assertFalse(await self.take.is_disabled())
        self.assertEqual(self.posts, [])
        await self.take.click()
        await self.page.locator("#message").filter(has_text="保留节目音色").wait_for()
        self.assertEqual(self.posts, [{"avatar_id":"tpl_t22", "force":False}])
        self.assertEqual(self.active, "tpl_t22")
        self.assertNotIn("结束会议",await self.page.locator("#message").inner_text())

    async def test_preview_only_never_offers_take(self):
        await self.select("custom")
        await self.voice.select_option("zh_fleurs_f01")
        self.assertTrue(await self.take.is_disabled())
        self.assertEqual(self.posts, [])

    async def test_meeting_rejection_does_not_force_or_change_scene(self):
        self.reject = True
        self.release.set()
        await self.edit_before_connection()
        await self.select("tpl_t22")
        await self.voice.select_option("zh_fleurs_f01")
        await self.take.click()
        await self.page.locator("#message").filter(has_text="会议进行中").wait_for()
        self.assertEqual(self.posts, [{"avatar_id": "tpl_t22", "voice":"zh_fleurs_f01", "force": False}])
        self.assertEqual(self.active, "tpl_t16")
        self.assertEqual(self.show_commands, ["avatar_start"])

    async def test_voice_only_is_applied_before_start(self):
        self.release.set()
        await self.voice.select_option("zh_fleurs_f01")
        await self.take.click()
        await self.page.locator("#message").filter(has_text="已应用所选音色").wait_for()
        self.assertEqual(self.posts, [{"avatar_id": "tpl_t16", "voice":"zh_fleurs_f01", "force": False}])
        self.assertEqual(self.show_commands, ["avatar_start"])

    async def test_completed_profile_can_return_after_ppt_without_resubmitting_its_voice(self):
        self.release.set()
        await self.edit_before_connection()
        await self.select("tpl_t22")
        await self.voice.select_option("zh_fleurs_f01")
        await self.take.click()
        await self.page.locator("#message").filter(has_text="形象和音色已应用").wait_for()
        self.deck = True
        await self.page.evaluate("KunyuRehearsal.refresh()")
        self.assertEqual(await self.voice.input_value(), "")
        self.assertFalse(await self.take.is_disabled())
        await self.take.click()
        await self.page.locator("#message").filter(has_text="数字人节目已切换").wait_for()
        self.assertEqual(len(self.posts),1)
        # 接管自动连一次 + 首次上屏连一次；第二次只撤 PPT，不再重连。
        self.assertEqual(self.show_commands, ["avatar_start","avatar_start","graphic_clear"])

    async def test_mismatched_voice_confirmation_never_reports_success(self):
        self.mismatch = True
        self.release.set()
        await self.edit_before_connection()
        await self.select("tpl_t22")
        await self.voice.select_option("zh_fleurs_f01")
        await self.take.click()
        await self.page.locator("#message").filter(has_text="未收到形象和音色的确认").wait_for()
        self.assertEqual(self.show_commands, ["avatar_start"])

    async def test_reacquire_does_not_restart_connected_avatar(self):
        await self.page.locator("#rbRelease").click()
        await self.page.locator("#message").filter(has_text="已交还控制").wait_for()
        # 意图和媒体回报可以不同步。即使意图已变为 disconnected，现有连接也不应被重启。
        self.desired = "disconnected"
        self.assertEqual(self.conn, "connected")
        await self.page.locator("#rbAcquire").click()
        await self.page.locator("#message").filter(has_text="已接管播控").wait_for()
        self.assertTrue(await self.page.evaluate("KunyuRehearsal.status().writable"))
        self.assertEqual(self.show_commands, ["avatar_start", "lease_release"])
        self.assertEqual(self.posts, [])

    async def test_desired_connection_does_not_claim_picture(self):
        self.stage_telemetry = {}
        self.desired="connected"
        await self.page.evaluate("KunyuRehearsal.refresh()")
        indicator=self.page.locator(".avatar-link small")
        # No current primary report: do not credit connection or assume rendering started.
        self.assertEqual(await indicator.inner_text(),"大屏待确认")
        self.stage_telemetry=dict(page="index.html",viewport=dict(visible=True,width=960,height=540),
                                  applied_revision=1,last_seen_age_sec=0)
        await self.page.evaluate("KunyuRehearsal.refresh()")
        status=await indicator.inner_text()
        # avatar.desired=connected 只表示“已请求连接”；没有 video.presented 时必须仍提示等待出画。
        self.assertIn("等待大屏出画", status)
        self.assertNotEqual(status, "画面已连接")

    async def test_activation_confirmation_precedes_switch_from_title(self):
        self.stage_scene = "lower_third"
        await self.edit_before_connection()
        await self.page.evaluate("KunyuRehearsal.refresh()")
        await self.select("tpl_t22")
        await self.voice.select_option("zh_fleurs_f01")
        await self.take.click()
        await asyncio.wait_for(self.started.wait(), timeout=3)
        self.assertEqual(self.show_commands, ["avatar_start"])
        self.release.set()
        await self.page.locator("#message").filter(has_text="形象和音色已应用").wait_for()
        self.assertEqual(self.show_commands, ["avatar_start", "preview_set", "take", "avatar_start"])

    async def test_safety_hold_during_activation_prevents_take(self):
        self.stage_scene = "lower_third"
        await self.edit_before_connection()
        await self.page.evaluate("KunyuRehearsal.refresh()")
        await self.select("tpl_t22")
        await self.voice.select_option("zh_fleurs_f01")
        await self.take.click()
        await asyncio.wait_for(self.started.wait(), timeout=3)
        self.stage_scene = "holding"
        self.safety = True
        await self.page.evaluate("KunyuRehearsal.refresh()")
        self.release.set()
        await self.page.locator("#message").filter(has_text="安全状态已变化").wait_for()
        self.assertEqual(self.show_commands, ["avatar_start"])

    async def test_avatar_take_removes_current_ppt_without_restarting_same_profile(self):
        self.deck = True
        self.desired = "connected"
        await self.page.evaluate("KunyuRehearsal.refresh()")
        await self.take.click()
        await self.page.locator("#message").filter(has_text="数字人节目已切换").wait_for()
        self.assertEqual(self.posts, [])
        self.assertEqual(self.show_commands, ["avatar_start", "graphic_clear"])

    async def test_saved_voice_rebind_reports_rebuilding_stage_sound(self):
        self.rebind = True
        self.release.set()
        await self.voice.select_option("zh_fleurs_f01")
        await self.take.click()
        await self.page.locator("#message").filter(has_text="音色已应用").wait_for()

    async def test_live_connection_blocks_face_switch_before_network_call(self):
        self.desired = "connected"
        await self.page.evaluate("KunyuRehearsal.refresh()")
        await self.select("tpl_t22")
        await self.voice.select_option("zh_fleurs_f01")
        self.assertTrue(await self.take.is_disabled())
        self.assertIn("结束会议后再换形象", await self.page.locator("#avatarProfileHint").inner_text())
        self.assertEqual(self.posts, [])
        self.assertEqual(self.show_commands, ["avatar_start"])

    async def test_live_connection_applies_voice_only_with_stage_rebind(self):
        # 首次上屏把数字人连上后再换主持音色：不能因为“连接保留中”被挡住，
        # 服务端只重绑媒体会话（avatar_reconnect），形象/画面不动。
        self.desired = "connected"
        self.rebind = True
        self.deck = True   # 音色切换不得撤下正在播的 PPT
        self.release.set()
        await self.page.evaluate("KunyuRehearsal.refresh()")
        await self.voice.select_option("zh_fleurs_f01")
        self.assertFalse(await self.take.is_disabled())
        await self.take.click()
        await self.page.locator("#message").filter(has_text="音色已应用").wait_for()
        self.assertEqual(self.posts, [{"avatar_id": "tpl_t16", "voice": "zh_fleurs_f01", "force": False}])
        self.assertEqual(self.active, "tpl_t16")
        # 只重绑声音：没有 preview/take，也没有 graphic_clear。
        self.assertEqual(self.show_commands, ["avatar_start"])

    async def test_manual_end_sends_fenced_request_only_once(self):
        self.desired="connected"
        await self.page.evaluate("KunyuRehearsal.refresh()")
        await self.page.locator("#rbEnd").click()
        await self.page.locator("dialog.ma-confirm[open] [data-a=yes]").click()
        await self.page.locator("#message").filter(has_text="会议已结束，数字人已断开").wait_for()
        self.assertEqual(self.manual_ends,[{"lease_id":"lease","expected_revision":1,"expected_started_at":1234.5}])
        self.assertEqual(self.show_commands, ["avatar_start"])

    async def test_end_conflict_does_not_retry_or_stop_a_different_meeting(self):
        self.desired="connected"
        self.end_failure=True
        await self.page.evaluate("KunyuRehearsal.refresh()")
        await self.page.locator("#rbEnd").click()
        await self.page.locator("dialog.ma-confirm[open] [data-a=yes]").click()
        await self.page.locator("#message").filter(has_text="结束未确认").wait_for()
        self.assertEqual(len(self.manual_ends),1)
        self.assertEqual(self.show_commands, ["avatar_start"])
        self.assertEqual(self.desired,"connected")

    async def test_safety_hold_keeps_rollback_and_blackout_from_replacing_it(self):
        self.stage_scene="holding"
        self.safety=True
        self.history=True
        await self.page.evaluate("KunyuRehearsal.refresh()")
        self.assertTrue(await self.page.locator("#back").is_disabled())
        self.assertTrue(await self.page.locator("#black").is_disabled())
        self.assertTrue(await self.page.locator('[data-output="舞台声音"]').is_disabled())
        self.assertTrue(await self.page.locator('[data-output="字幕"]').is_disabled())
        await self.page.keyboard.press("Alt+b")
        self.assertEqual(self.show_commands, ["avatar_start"])
