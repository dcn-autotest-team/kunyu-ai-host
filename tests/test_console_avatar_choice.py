"""Real remote-rehearsal UI with isolated in-memory show and avatar API."""
import asyncio
import os
import unittest
from pathlib import Path

try:
    from playwright.async_api import async_playwright, expect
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
        self.preview_scene = 'holding'
        self.rev = 0
        self.sid = 'media1'
        self.video = {}
        self.presenter = 'native'
        self.stay_in_holding = False
        self.fail_take = False
        self.reads = 0
        self.fail_mode = False
        self.covered = False
        self.lost_output = False
        self.running = False
        self.start_video = None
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
        await self.page.goto("http://127.0.0.1/console-next.html?rehearsal=1&remote=1&workspace=full")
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
        return {"revision": self.rev, "meeting":{"running":self.running},
                "program": {"scene": self.stage_scene, "prev":[{"scene":"avatar_live"}] if self.history else [],
                            "data":{"cover_id":"builtin-1"} if self.covered and self.stage_scene=="holding" else {}}, "preview": {"scene": self.preview_scene},
                "audio": {"muted": self.safety}, "captions": {"visible": not self.safety},
                "graphic": {"program": {"id":"a"*32,"kind":"deck","page":1,"title":"演示"} if self.deck else None},
                "lease": {"actor": "tester", "id": "lease", "control_run": "fixture-run",
                          "expires_at": 9000000000000} if self.granted else None,
                "stage": {"online": True, **self.stage_telemetry},
                "display": {"presenter": self.presenter},
                "avatar": {"desired": self.desired, "conn": self.conn,
                           "sessionid": self.sid, "video": self.video}}

    async def route(self, r):
        from urllib.parse import urlparse
        path = urlparse(r.request.url).path
        if path == "/api/avatar":
            data = [{"avatar_id": key, "name": name, "in_use": key == self.active,
                     "status": "completed", "renderable": key == self.active}
                    for key, name in self.choices]
            await r.fulfill(json={"code": 0, "data": {"avatars": data, "procedural_presenters": [
                {"id": "a924-glide-b", "name": "鲲泰双翼", "kind": "procedural-stage"}]}})
        elif path == "/api/show/rehearsal-plan":
            if r.request.method == "GET":
                return await r.fulfill(json={"plan": None, "version": 0})
            return await r.fulfill(json={"version": r.request.post_data_json["version"] + 1})
        elif path == "/api/show/state":
            self.reads += 1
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
            action = r.request.post_data_json["action"]
            self.show_commands.append(action)
            if action == "take" and self.fail_take:
                self.fail_take = False
                return await r.fulfill(status=503, json={"code": -1, "message": "未受理"})
            if action == "avatar_start":
                self.desired, self.conn = "connected", "connected"
                if self.start_video is not None:
                    self.sid, self.video = "media2", self.start_video
                    self.stage_telemetry["applied_revision"] = self.rev + 1
            elif action == "lease_release":
                self.granted = False
            elif action == "preview_set":
                self.preview_scene = r.request.post_data_json["args"]["scene"]
                if self.covered:
                    self.stage_telemetry["applied_revision"] = self.rev + 1
            elif action == "take" and not self.stay_in_holding:
                self.stage_scene = self.preview_scene
            elif action == "graphic_clear":
                self.deck = False
            elif action == "presenter_set":
                self.assertIs(r.request.post_data_json["args"]["confirm"], True)
                if self.covered:
                    self.assertEqual(self.stage_scene, "holding")
                    self.assertIs(r.request.post_data_json["args"]["take_preview"], True)
                    self.assertEqual(r.request.post_data_json["args"]["sessionid"], self.sid)
                    self.stage_telemetry["applied_revision"] = self.rev + 1
                    if not self.fail_mode:
                        self.stage_scene = self.preview_scene
                else:
                    self.assertEqual(self.stage_scene, "avatar_live")
                if not self.fail_mode:
                    self.presenter = r.request.post_data_json["args"]["presenter"]
            if not action.startswith("lease_"):
                self.rev += 1
            ack = {} if action == "preview_set" else {"acked": True, "delivered": True}
            reply = {"degraded": False, "ack": ack, "revision": self.rev, "state": self.show_state()}
            if action == "presenter_set":
                if self.fail_mode or self.lost_output:
                    reply.update(degraded=True, ack={"acked": False})
                else:
                    reply["stage_result"] = {"applied": True, "presenter": self.presenter, "took_preview": self.covered}
            await r.fulfill(json={"code": 0, "data": reply})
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
        self.rev += 1
        await self.page.evaluate("KunyuRehearsal.refresh()")
        self.assertEqual(await self.voice.input_value(), "")
        self.assertFalse(await self.take.is_disabled())
        await self.take.click()
        await expect(self.take).to_have_text("核对状态")
        await expect(self.page.locator("#takeOutcome")).to_be_visible()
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
        self.start_video = {}
        await self.edit_before_connection()
        await self.page.evaluate("KunyuRehearsal.refresh()")
        await self.select("tpl_t22")
        await self.voice.select_option("zh_fleurs_f01")
        await self.take.click()
        await asyncio.wait_for(self.started.wait(), timeout=3)
        self.assertEqual(self.show_commands, ["avatar_start"])
        self.release.set()
        await expect(self.page.locator("#takeOutcome")).to_contain_text("正在准备数字人")
        await self.page.wait_for_timeout(500)
        self.assertEqual(self.show_commands, ["avatar_start", "preview_set", "avatar_start"])
        self.start_video.update(frames=12, width=640, height=360, presented=False)
        await self.page.locator("#message").filter(has_text="形象和音色已应用").wait_for()
        self.assertEqual(self.show_commands, ["avatar_start", "preview_set", "avatar_start", "take"])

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
        await expect(self.take).to_have_text("核对状态")
        await expect(self.page.locator("#takeOutcome")).to_be_visible()
        self.assertEqual(self.posts, [])
        self.assertEqual(self.show_commands, ["avatar_start", "graphic_clear"])

    async def load_wings(self):
        self.presenter = "a924-glide-b"
        self.stage_scene = "holding"
        # Restore the same versioned, unbound programme as the console handoff.
        await self.page.evaluate("""() => {
          KunyuRehearsalPlan.seedPresenter('wing-plan');
          sessionStorage.setItem('kunyu.demo.workspace', JSON.stringify({
            plan: KunyuKickoffCore.exportPlan(KunyuKickoffCore.template), drafts: [], rundownId: 'wing-plan'
          }));
        }""")
        await self.page.reload()
        await self.page.wait_for_function("() => KunyuRehearsal.status().writable")
        await self.page.locator('[data-source="avatar"]').click()
        await expect(self.page.locator("#previewSource")).to_contain_text("双翼")
        await self.page.evaluate("KunyuRehearsalPlan.flush()")
        await expect(self.take).to_be_enabled()

    async def test_wings_can_return_from_holding_without_changing_the_hidden_profile(self):
        await self.load_wings()
        await self.take.click()
        await expect(self.take).to_have_text("核对状态")
        self.stage_telemetry["applied_revision"] = self.rev
        self.video = dict(presented=True, frames=22, width=1280, height=720, last_frame_age_ms=0)
        await self.page.evaluate("KunyuRehearsal.freshState()")
        await expect(self.take).to_have_text("已上屏")
        self.assertEqual(self.show_commands, ["avatar_start", "preview_set", "take"])
        self.assertEqual(self.posts, [])

    async def test_failed_presenter_switch_only_retries_that_step_by_explicit_click(self):
        self.covered = True
        self.video = dict(presented=False, frames=22, width=1280, height=720, last_frame_age_ms=0)
        await self.load_wings()
        await self.page.locator('#stagePresenterChoice').select_option("native")
        await self.page.evaluate("KunyuRehearsalPlan.flush()")
        self.assertEqual(self.show_commands, ["avatar_start"])
        self.fail_mode = True
        await self.take.click()
        await expect(self.take).to_have_text("重试上屏")
        await expect(self.page.locator("#takeOutcome")).to_contain_text("已保留品牌待机")
        self.assertEqual(self.stage_scene, "holding")
        self.assertEqual(self.show_commands, ["avatar_start", "preview_set", "presenter_set"])
        self.fail_mode = False
        await self.take.click()
        await expect(self.take).to_have_text("核对状态")
        self.assertEqual(self.presenter, "native")
        self.stage_telemetry["applied_revision"] = self.rev
        self.video = dict(presented=True, frames=30, width=1280, height=720, last_frame_age_ms=0)
        await self.page.evaluate("KunyuRehearsal.freshState()")
        await expect(self.take).to_have_text("已上屏")
        self.assertEqual(self.show_commands, ["avatar_start", "preview_set", "presenter_set", "presenter_set"])
        self.assertEqual(self.posts, [])

    async def test_after_commit_missing_visible_receipt_only_rechecks_never_replays(self):
        self.covered = self.lost_output = True
        self.video = dict(presented=False, frames=22, width=1280, height=720, last_frame_age_ms=0)
        await self.load_wings()
        await self.page.locator('#stagePresenterChoice').select_option("native")
        await self.take.click()
        await expect(self.take).to_have_text("核对状态")
        self.assertEqual(self.stage_scene, "avatar_live")
        self.assertEqual(self.presenter, "native")
        self.assertEqual(self.show_commands, ["avatar_start", "preview_set", "presenter_set"])
        self.video.update(presented=True, frames=44)
        await self.take.click()
        await expect(self.take).to_have_text("核对状态")
        await expect(self.page.locator("#takeOutcome")).to_contain_text("未收到大屏回执，请查看现场画面")
        self.assertEqual(self.show_commands, ["avatar_start", "preview_set", "presenter_set"])

    async def test_started_meeting_blocks_covered_mode_change_before_side_effects(self):
        self.covered = True
        await self.load_wings()
        await self.page.locator('#stagePresenterChoice').select_option("native")
        await self.edit_before_connection()
        await self.select("tpl_t22")
        await self.voice.select_option("zh_fleurs_f01")
        await expect(self.take).to_have_text("确认上屏")
        self.running = True
        await self.page.evaluate("KunyuRehearsal.freshState()")
        if await self.take.is_enabled():
            await self.take.click()
            await expect(self.page.locator("#message")).to_contain_text("未切换")
        self.assertEqual(self.show_commands, ["avatar_start"])
        self.assertEqual(self.stage_scene, "holding")
        self.assertEqual(self.posts, [])

    async def test_holding_is_not_success_and_check_is_read_only(self):
        self.stage_scene = "holding"
        self.stay_in_holding = True
        await self.page.evaluate("KunyuRehearsal.freshState()")
        await self.take.click()
        await expect(self.take).to_have_text("核对状态")
        await expect(self.page.locator("#takeOutcome")).to_contain_text("仍是其他画面")
        await expect(self.page.locator("#previewSource")).to_contain_text("会议室")
        reads = self.reads
        await self.take.click()
        await expect(self.take).to_have_text("核对状态")
        self.assertGreater(self.reads, reads)
        self.assertEqual(self.show_commands, ["avatar_start", "preview_set", "take"])
        self.assertEqual(self.posts, [])

    async def test_need_new_presented_frame_from_current_primary_and_session(self):
        self.stage_scene = "holding"
        self.video = dict(presented=True, frames=20, width=1280, height=720, last_frame_age_ms=0)
        await self.page.evaluate("KunyuRehearsal.freshState()")
        await self.take.click()
        await expect(self.take).to_have_text("核对状态")
        self.stage_telemetry["applied_revision"] = self.rev
        await self.page.evaluate("KunyuRehearsal.freshState()")
        await expect(self.take).to_have_text("核对状态")  # frame from before click
        self.video["frames"] += 1
        self.sid = "other"
        await self.page.evaluate("KunyuRehearsal.freshState()")
        await expect(self.take).to_have_text("核对状态")
        self.sid = "media1"
        self.stage_telemetry["viewport"]["visible"] = False
        await self.page.evaluate("KunyuRehearsal.freshState()")
        await expect(self.take).to_have_text("核对状态")
        self.stage_telemetry["viewport"]["visible"] = True
        self.presenter = "a924-glide-b"
        await self.page.evaluate("KunyuRehearsal.freshState()")
        await expect(self.take).to_have_text("核对状态")
        self.presenter = "native"
        await self.page.evaluate("KunyuRehearsal.freshState()")
        await expect(self.take).to_have_text("已上屏")
        await expect(self.take).to_be_disabled()
        self.video["last_frame_age_ms"] = 6500
        await self.page.evaluate("KunyuRehearsal.freshState()")
        await expect(self.take).to_have_text("核对状态")
        await expect(self.page.locator("#message")).not_to_have_text("数字人已上屏")
        self.rev += 1
        self.stage_scene = "blackout"
        await self.page.evaluate("KunyuRehearsal.freshState()")
        await expect(self.take).to_be_disabled()
        await expect(self.take).not_to_have_text("已上屏")
        self.assertEqual(self.show_commands, ["avatar_start", "preview_set", "take"])

    async def test_delayed_presenter_report_preserves_intent_and_rechecks_without_writes(self):
        self.stage_scene = "holding"
        self.video = dict(presented=True, frames=20, width=1280, height=720, last_frame_age_ms=0)
        await self.page.evaluate("KunyuRehearsal.freshState()")
        await self.take.click()
        await expect(self.take).to_have_text("核对状态")
        self.presenter = "a924-glide-b"
        self.stage_telemetry["applied_revision"] = self.rev
        self.video["frames"] += 1
        await self.page.evaluate("KunyuRehearsal.freshState()")
        choice = self.page.locator("#stagePresenterChoice")
        await expect(choice).to_have_value("native")
        await expect(self.take).to_have_text("核对状态")
        await expect(self.page.get_by_role("button", name="确认切换", exact=True)).to_be_disabled()
        reads = self.reads
        await self.take.click()
        await expect(self.take).to_have_text("核对状态")
        self.assertGreater(self.reads, reads)
        self.assertEqual(self.show_commands, ["avatar_start", "preview_set", "take"])
        self.assertEqual(self.posts, [])
        self.presenter = "native"
        await self.page.evaluate("KunyuRehearsal.freshState()")
        await expect(self.take).to_have_text("已上屏")
        await expect(self.take).to_be_disabled()

    async def test_explicit_retry_after_uncommitted_take_keeps_preview(self):
        self.stage_scene = "holding"
        self.fail_take = True
        await self.page.evaluate("KunyuRehearsal.freshState()")
        await self.take.click()
        await expect(self.take).to_have_text("重试上屏")
        await expect(self.page.locator("#previewSource")).to_contain_text("会议室")
        self.assertEqual(self.show_commands, ["avatar_start", "preview_set", "take"])
        await self.take.click()
        await expect(self.take).to_have_text("核对状态")
        self.assertEqual(self.show_commands, ["avatar_start", "preview_set", "take", "take"])
        self.assertEqual(self.posts, [])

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
