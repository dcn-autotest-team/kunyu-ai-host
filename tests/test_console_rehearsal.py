"""新版编导页的隔离彩排：真实 Show Control 协议 + 浏览器，无外网、无真机。

覆盖三条链路：编辑/应用不动播出；上屏与安全静音在服务端与舞台端生效；
刷新后页面与服务器重新对齐。舞台用 WS 模拟器代替 index.html（只验证协议
下发与 ack，不验证观众端渲染，见 test_console_rehearsal_static_contract）。
"""
import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
import re

from aiohttp import web
from aiohttp.test_utils import TestServer

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server import deck_routes  # noqa: E402
from server.show_routes import setup_show_routes  # noqa: E402

TINY_JPEG = bytes.fromhex(
    "ffd8ffe000104a46494600010100000100010000ffdb0043000302020302020303030304030304050805050404050a070706080c0a0c0c0b0a0b0b0d0e12100d0e110e0b0b1016101113141515150c0f171816141812141514ffc0000b080001000101011100ffc4001f0000010501010101010100000000000000000102030405060708090a0bffc400b5100002010303020403050504040000017d01020300041105122131410613516107227114328191a1082342b1c11552d1f02433627282090a161718191a25262728292a3435363738393a434445464748494a535455565758595a636465666768696a737475767778797a838485868788898a92939495969798999aa2a3a4a5a6a7a8a9aab2b3b4b5b6b7b8b9bac2c3c4c5c6c7c8c9cad2d3d4d5d6d7d8d9dae1e2e3e4e5e6e7e8e9eaf1f2f3f4f5f6f7f8f9faffda0008010100003f00fbfeffd9"
)


class FakeAvatar:
    """只满足 say/interrupt/audio 三件事，不出画面。"""

    def __init__(self):
        self.spoken = []
        self.flushed = 0
        self.audio = []

    def put_msg_txt(self, text, datainfo=None):
        self.spoken.append(text)

    def flush_talk(self):
        self.flushed += 1

    def is_speaking(self):
        return False

    def put_audio_file(self, raw, datainfo=None):
        self.audio.append(raw)

    def capture_audio_context(self):
        return {"kind": "manual"}

try:
    from playwright.async_api import async_playwright, expect
except ImportError:  # pragma: no cover
    async_playwright = None

WEB = REPO_ROOT / "web"


class StaticContract(unittest.TestCase):
    """不启动浏览器也能守住的边界：默认仍是演示，只有彩排参数接真实协议。"""

    def test_demo_page_loads_control_client_but_stays_local_by_default(self):
        html = (WEB / "console-next.html").read_text(encoding="utf-8")
        self.assertIn('/assets/js/console-rehearsal.js', html)
        client = (WEB / "assets/js/console-rehearsal.js").read_text(encoding="utf-8")
        self.assertIn("query.get('rehearsal') === '1'", client)
        # 非本机实例必须显式 remote=1，防止在正式域名上误开真实写入。
        self.assertIn("query.get('remote') === '1'", client)
        self.assertIn("if(REHEARSAL)mountRehearsal();", html)
        # 页面主体脚本先于末尾的彩排脚本执行，只能用函数读取开关，不能直接引用常量。
        self.assertIn("rehearsalOn=()=>!!(window.KunyuRehearsal", html)
        self.assertIn("if(rehearsalOn())return rehearsalPreview(next);", html)
        # 没有彩排参数时仍走本地演示的模拟上屏。
        self.assertIn("if(rehearsalOn())rehearsalPreview(draft);else stageSource(draft)", html)

    def test_avatar_tile_follows_active_avatar_not_fixed_cover(self):
        html = (WEB / "console-next.html").read_text(encoding="utf-8")
        # 「数字人画面」小窗必须跟随节目实际启用的形象；固定成某张宣传图会让人误判上屏错了人。
        self.assertNotIn("t16-stage-cover.webp", html)
        self.assertIn("o.avatar||activeAvatar", html)
        self.assertIn("avatar.stage?", html)
        self.assertIn("loadActiveAvatar();", html)
        self.assertIn("choices.find(a=>a.inUse)", html)
        # 形象与音色先进入本地预览，只在明确 TAKE 时一起应用。
        self.assertIn("['preview',avatarDraft||pv]", html)
        self.assertIn("takeAvatarProfile(avatarDraft)", html)
        # 简化面板不能提供强制切换绕过会议保护。
        self.assertNotIn("强制切换（会中断画面）", html)
        self.assertIn("avatar_id:target.id,force:false", html)

    def test_voice_reminder_text_limit_uses_unicode_code_points(self):
        """#918: 提醒框不能挂 UTF-16 maxlength，计数/截断按 Unicode 码点与后端 320 对齐。"""
        html = (WEB / "console-next.html").read_text(encoding="utf-8")
        tag = re.search(r'<textarea id="stageAudioText"[^>]*>', html)
        self.assertIsNotNone(tag)
        self.assertNotIn("maxlength", tag.group(0))
        self.assertIn("function noticeLength(value){return Array.from(", html)
        self.assertIn("noticeCount.textContent=noticeLength(noticeText.value)", html)
        self.assertIn("enforceNoticeLimit();", html)

    def test_material_text_limit_matches_backend_6000_code_points(self):
        """#915: 屏幕资料文字不能挂 UTF-16 maxLength=2000；按 Unicode 码点对齐后端 6000 并显示计数。"""
        html = (WEB / "console-next.html").read_text(encoding="utf-8")
        self.assertNotIn("area.maxLength=2000", html)
        self.assertNotIn("maxLength=2000", html)
        self.assertIn("const MATERIAL_MAX_TEXT=6000;", html)
        self.assertIn("function materialLength(value){return Array.from(", html)
        self.assertIn("function materialClamp(value){", html)
        self.assertIn("materialCount.textContent=len+' / '+MATERIAL_MAX_TEXT;", html)
        self.assertIn("materialHead.append(el('strong','屏幕资料（文字）'),materialCount)", html)
        self.assertIn("area.addEventListener('input',materialEdited);", html)
        self.assertIn("area.addEventListener('compositionend',materialEdited);", html)
        self.assertIn("资料超过 '+MATERIAL_MAX_TEXT+' 字，已保留前 '+MATERIAL_MAX_TEXT+' 字", html)
        # 前端上限与后端 MAX_GRAPHIC_TEXT 保持同一口径。
        state = (REPO_ROOT / "server/show_state.py").read_text(encoding="utf-8")
        self.assertRegex(state, r"(?m)^MAX_GRAPHIC_TEXT\s*=\s*6000\s*$")
    def test_speech_text_limit_uses_code_points_and_4000_contract(self):
        """#914: 播报台词与节目单/后端 4000 字对齐，移除 UTF-16 maxlength，计数/截断按码点。"""
        html = (WEB / "console-next.html").read_text(encoding="utf-8")
        tag = re.search(r'<textarea id="speech"[^>]*>', html)
        self.assertIsNotNone(tag)
        self.assertNotIn("maxlength", tag.group(0))
        for marker in ('id="speechCount"', "const SPEECH_MAX=4000;",
                       "function speechLength(value){return Array.from(",
                       "function speechClamp(value)", "function syncSpeechLimit(enforce=false)",
                       "syncSpeechLimit(true);persistEditor();", "播报台词最多 4000 字"):
            self.assertIn(marker, html)
        core = (WEB / "assets/js/kickoff-core.js").read_text(encoding="utf-8")
        self.assertIn("[...value].length > max", core)
        director = (REPO_ROOT / "host/minutes/director.py").read_text(encoding="utf-8")
        self.assertNotIn("utf-16-le", director)
        self.assertIn("len(value) > limit", director)
        assist = (REPO_ROOT / "server/copy_assist.py").read_text(encoding="utf-8")
        self.assertIn('{"copy": 160, "speech": 4000}', assist)
        inline_ai = (WEB / "assets/js/director-inline-ai.js").read_text(encoding="utf-8")
        self.assertNotIn("Math.min(field.maxLength, 400)", inline_ai)
        self.assertIn("[...txt].length > limit", inline_ai)
        guide = (WEB / "assets/js/director-guide.js").read_text(encoding="utf-8")
        self.assertIn("[...txt].length>4000", guide)
        self.assertIn("const NEXT_TEXT_MAX=4000;", guide)
        self.assertNotIn('id="guideNextInput" rows="5" maxlength', guide)
        agenda_desk = (WEB / "assets/js/meeting-agenda-desk.js").read_text(encoding="utf-8")
        self.assertIn('<textarea data-v="content" rows="4"></textarea>', agenda_desk)
        kickoff_app = (WEB / "assets/js/kickoff-app.js").read_text(encoding="utf-8")
        self.assertIn("const fieldLimits = {title:120", kickoff_app)
        self.assertIn("if (k !== 'content' && k !== 'backup')", kickoff_app)

    def test_speak_fallback_requires_live_meeting_not_asr_running(self):
        html = (WEB / "console-next.html").read_text(encoding="utf-8")
        # 舞台页没声明会话时不能无条件退回 /api/host/speak：会议没开时
        # 只有英文 "host is not running"，操作员不知道要先做什么。
        self.assertIn("function meetingIsLive(data)", html)
        self.assertIn("['discussing','closing'].includes(brain.state)", html)
        self.assertIn("if(meetingIsLive(await meetingStatus()))return sayFallback(text);", html)
        self.assertIn("本次未发送。请先点顶部「打开大屏」", html)
        self.assertNotIn("请先在 host.html", html)
        # 会议状态卡和“会议中不能切形象”也按 brain.state 判断，不用 ASR 在听的 running。
        self.assertIn("const live=meetingIsLive(data);", html)
        self.assertIn("if(st&&st.data&&meetingIsLive(st.data))", html)
        self.assertNotIn("st.data.running", html)
        self.assertNotIn("data.running?", html)

    def test_long_press_mute_is_bound_to_panic_only(self):
        """产品决定 DEC-IMP-02：长按静音只绑 #panic，监视器/输出条不做长按。

        安全静音要防误触，播出监视器 #program 只承载画面、输出条 [data-output]
        只响应 click；给它们加长按会与点击语义冲突（长按松手仍会补一次 click）。
        这里用精确字符串锁住处理器归属，以后误把长按挂到别的控件会直接红。
        """
        html = (WEB / "console-next.html").read_text(encoding="utf-8")
        # 全页只有一处 pointerdown，且必须挂在安全静音按钮上。
        self.assertEqual(html.count("onpointerdown"), 1)
        self.assertEqual(html.count("pointerdown"), 1)
        self.assertIn("panicBtn.onpointerdown=panicStart;", html)
        # 长按的取消/键盘/失焦都只挂 panicBtn，避免别的控件截走手势。
        self.assertIn("for(const type of ['pointerup','pointerleave','pointercancel'])"
                      "panicBtn.addEventListener(type,panicCancel);", html)
        self.assertIn("panicBtn.addEventListener('keydown',event=>{"
                      "if(event.key===' '||event.key==='Enter')panicStart()});", html)
        self.assertIn("panicBtn.addEventListener('keyup',panicCancel);", html)
        self.assertIn("panicBtn.addEventListener('blur',panicCancel);", html)
        # 长按定时器只有 panic 这一处（900ms）。
        self.assertEqual(html.count("panicTimer=setTimeout("), 1)
        self.assertIn("},900);", html)
        # 监视器没有 click/pointerdown 处理器：单击 #program 不产生播控命令。
        self.assertIn('<div id="program" class="pic avatar">', html)
        for forbidden in ("$('program').onclick", "$('program').onpointerdown",
                          "program.onclick", "program.onpointerdown",
                          "program.addEventListener", "programTimer"):
            self.assertNotIn(forbidden, html)
        # 输出条只有 onclick（既有开关语义），没有按下/长按处理器。
        self.assertIn("for(const b of outputButtons)b.onclick=()=>{", html)
        for forbidden in ("b.onpointerdown", "b.addEventListener('pointerdown'",
                          "outputButtons.onpointerdown",
                          "[data-output]').addEventListener('pointerdown'"):
            self.assertNotIn(forbidden, html)

    def test_entry_uses_inline_controls_without_delayed_start(self):
        html=(WEB/'console-next.html').read_text(encoding='utf-8')
        self.assertIn('id="rbConnect"',html)
        self.assertIn('id="rbStageOpen"',html)
        self.assertNotIn('id="avatarPrompt"',html)
        self.assertNotIn('pendingAvatarConnect',html)
        self.assertIn('directorStageEntry(st,s)',html)
        self.assertIn("conn==='connected'&&s.avatar?.video?.presented===true",html)
        # 连接后舞台迟迟没出画：必须有显式的「重连画面」，且只在用户点击时发命令。
        self.assertIn('id="rbReconnect"',html)
        self.assertIn("KunyuRehearsal.command('avatar_reconnect',{})",html)
        self.assertIn('window.requestAvatarReconnect=requestAvatarReconnect',html)
        self.assertIn("$('rbReconnect').onclick=requestAvatarReconnect",html)
        self.assertIn("$('rbReconnect').hidden=!entry.reconnect",html)

    def test_stage_entry_keeps_focus_fallback_and_allows_zero_size_reconnect(self):
        html=(WEB/'console-next.html').read_text(encoding='utf-8')
        # 舞台在线但不可呈现（stale/后台/不是舞台页）时不能两个入口都消失。
        self.assertIn('(!stage.online||!primary||!visible)',html)
        self.assertIn('打开/聚焦舞台页',html)
        # 重连只看舞台是否在前台；零尺寸不再否决 avatar_reconnect（2026-12-11）。
        self.assertIn("&&stage.online&&!stage.stale&&['index','index.html'].includes(stage.page)&&visible",html)
        self.assertIn("hiddenChip.title=stage?.viewport?.visible===false?'大屏在后台，恢复可见后自动核对画面。':''",html)
        self.assertNotIn('舞台窗口尺寸为零，暂不能确认出画',html)
        # 媒体允许重连与已经出画是两件事，显示就绪需有真正的新帧。
        self.assertIn('const ready=directorFrameFresh(s);',html)
        self.assertIn("s.avatar?.video?.presented===true&&!s.avatar.stalled&&v.width>2&&v.height>2",html)
        self.assertIn('const visible=vp?.visible!==false;',html)
        # 大屏入口只保留页首一个，工具页只负责连接/重连。
        self.assertIn('connect.hidden=entry.open||(!entry.prepare&&!entry.reconnect)',html)
        self.assertIn("$('rbStageOpen').hidden=!!localScreen||!entry.open",html)
        self.assertIn("window.open('','kunyu-flow-stage')",html)
        self.assertIn('win.focus();event.preventDefault();',html)
        self.assertIn('if(entry.reconnect)return window.requestAvatarReconnect?.();',html)

    def test_rollback_history_excludes_safety_scenes(self):
        html = (WEB / "console-next.html").read_text(encoding="utf-8")
        self.assertIn("function rollbackTarget(state){", html)
        self.assertIn("if(scene==='blackout'||scene==='emergency_line')continue;", html)
        self.assertIn("if(scene==='holding'&&!entry.data?.cover_id)continue;", html)
        self.assertIn("return rollbackTarget(state)?'rollback':'';", html)
        legacy = (WEB / "assets/console.js").read_text(encoding="utf-8")
        self.assertIn("function rollbackPrev()", legacy)
        self.assertIn("if (entry.scene === 'holding' && !entry.data?.cover_id) continue;", legacy)

    def test_takeover_connects_avatar_automatically(self):
        html=(WEB/'console-next.html').read_text(encoding='utf-8')
        # 拿到控制权就自动写连接意图；舞台在线且没有在连媒体才发命令。
        self.assertIn('async function connectAvatarAfterTakeover()',html)
        self.assertIn("['connected','connecting','new','checking'].includes(a.conn)",html)
        self.assertIn("a.desired==='connected'?'avatar_reconnect':'avatar_start'",html)
        self.assertIn('await (other?KunyuRehearsal.takeover():KunyuRehearsal.acquire());',html)
        self.assertIn('if(!await connectAvatarAfterTakeover())note(\'已接管播控\',\'stage\');',html)
        # 进页授权（#directorConsentAllow）同样走统一接管后连接。
        self.assertIn('const grant=await KunyuRehearsal.acquire();',html)

    def test_phase_clock_and_page_turn_scripts_are_current(self):
        html=(WEB/'console-next.html').read_text(encoding='utf-8')
        # PR58 的会议进度条脚本必须挂回，否则 #directorPhaseClock 永远不更新。
        self.assertIn('<script src="assets/js/director-phase-clock.js?v=20261224-tone"></script>',html)
        self.assertIn('id="directorPhaseClock"',html)
        # 页面已调用 plannedProgramPage/turnProgramPage，旧缓存脚本会 TypeError。
        self.assertIn('/assets/js/console-rehearsal.js?v=20261211-lease-clock',html)
        self.assertNotIn('console-rehearsal.js?v=20261210-voice-notice',html)
        self.assertNotIn('console-rehearsal.js?v=20261210-page-turn',html)
        # 同目录脚本沿用相对路径（与 stage-cover-url.js 一致），兼容 /kunyu/ 旧路径代理。
        self.assertIn('<script src="assets/js/stage-cover-url.js?v=20261210-standby"></script>',html)

    def test_formal_entry_points_at_new_console_with_legacy_rollback(self):
        entry = (WEB / "console.html").read_text(encoding="utf-8")
        # 正式入口改成跳转：默认进入真实播控，不再落到旧界面。
        self.assertIn("location.replace('/console-next.html'", entry)
        self.assertIn("params.set('rehearsal','1')", entry)
        self.assertIn("console-legacy.html", entry)
        legacy = (WEB / "console-legacy.html").read_text(encoding="utf-8")
        self.assertIn("/assets/console.js", legacy)
        self.assertNotIn("console-rehearsal.js", legacy)

    def test_sources_merge_into_agenda_instead_of_a_rail_tab(self):
        html = (WEB / "console-next.html").read_text(encoding="utf-8")
        # 信号源不再占用左侧 rail：三个来源变成会议议程页底部的一行芯片。
        self.assertNotIn('data-tab="sources"', html)
        self.assertIn("const sourceDefs=", html)
        self.assertIn("el('strong','画面来源')", html)
        self.assertIn("pick.className='source-chip';pick.dataset.source=kind", html)
        self.assertNotIn("sources:'信号源'", html)
        # 深链 panel=host 仍落到数字人主持，guest/standby 直达对应来源。
        self.assertIn("else if(['host','avatar','guest','standby'].includes(panelParam))", html)
        self.assertIn("selectSource(panelParam==='host'?'avatar':panelParam)", html)

    def test_materials_tab_is_optional_and_named_by_mode(self):
        html = (WEB / "console-next.html").read_text(encoding="utf-8")
        # 讲者 PPT 不是必经：rail 与彩排页统一叫「资料和文档」，纯演示只放文稿库、标题写「演示文稿」。
        self.assertIn("rehearsalOn()?'资料和文档':'演示文稿'", html)
        self.assertIn('data-tab="materials" aria-label="资料和文档"', html)
        self.assertIn("演示文稿可选：本场不使用也可；需要时请导出 PDF", html)
        self.assertIn("root.append(optional,library)", html)
        # 演示文稿库不能默认折叠：测试会直接点 .deck-file。
        self.assertNotIn("doc-hub hidden", html)

    def test_meeting_session_403_is_throttled_and_prompts_once(self):
        client = (WEB / "assets/js/console-rehearsal.js").read_text(encoding="utf-8")
        # 服务端未配置令牌时只探一次（60s 后才重试），不再每 6s 打一发 403。
        self.assertIn("const AUTH_RETRY_MS = 60000;", client)
        self.assertIn("payload?.code === 'director_auth_required'", client)
        self.assertIn("Date.now() - authProbeAt < AUTH_RETRY_MS", client)
        # 页面给一次可见、可关闭的提示（不改 console-next.html，浮层由脚本注入）。
        self.assertIn("rehearsalAuthNotice", client)
        self.assertIn("需配置编导令牌", client)
        self.assertIn("authNoticeDismissed", client)
        # 只读取已有令牌，不把 URL/?token 写进 localStorage。
        self.assertNotIn("localStorage.setItem(TOKEN_KEY", client)


@unittest.skipIf(async_playwright is None, "Playwright is required for rehearsal checks")
class RehearsalAgainstRealState(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        # 彩排节目单服务端持久化必须隔离在临时目录，避免会话用例写进仓库的
        # meeting_host/rehearsal 后被同进程其它 ?rehearsal=1 用例自动恢复。
        original_rehearsal = os.environ.get("KUNYU_REHEARSAL_ROOT")
        os.environ["KUNYU_REHEARSAL_ROOT"] = str(root / "rehearsal")
        def restore_rehearsal_env():
            if original_rehearsal is None:
                os.environ.pop("KUNYU_REHEARSAL_ROOT", None)
            else:
                os.environ["KUNYU_REHEARSAL_ROOT"] = original_rehearsal
        self.addCleanup(restore_rehearsal_env)
        from server import deck_routes as _decks
        self._deck_root = root / "presentations"
        original = _decks.ROOT
        _decks.ROOT = self._deck_root
        self.addCleanup(setattr, _decks, "ROOT", original)
        # 本类没有 host 会议：会议结束清理器会在 2s 后撤下独立推屏的名牌/资料，
        # 和用例里的 take/panic 断言抢 revision。控制台协议测试期间停用它。
        from server import show_routes as _show
        self._watch_sec = _show.MEETING_WATCH_SEC
        _show.MEETING_WATCH_SEC = 3600
        self.addCleanup(setattr, _show, "MEETING_WATCH_SEC", self._watch_sec)
        self.deck_id = "a" * 32
        deck = self._deck_root / self.deck_id
        deck.mkdir(parents=True)
        # 服务端文稿库按 meta.json 回填标题；缺标题会让本地会话文稿被空标题覆盖。
        (deck / "meta.json").write_text(json.dumps({"pages": 2, "title": "季度回顾"}))
        for page in (1, 2):
            (deck / ("%d.jpg" % page)).write_bytes(TINY_JPEG)
        app = web.Application()
        self.show_state = setup_show_routes(
            app, state_path=str(root / "state.json"),
            audit_path=str(root / "audit.jsonl"))
        app.router.add_static("/", path=str(WEB))
        self.server = TestServer(app)
        await self.server.start_server()
        self.addAsyncCleanup(self.server.close)
        self.base = str(self.server.make_url("")).rstrip("/")
        self.lease = ""
        self.pushes = []
        self.commands = []
        self.stage_task = None

        pw = await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        options = {}
        if os.getenv("KUNYU_TEST_CHROMIUM"):
            options["executable_path"] = os.environ["KUNYU_TEST_CHROMIUM"]
        self.browser = await pw.chromium.launch(headless=True, **options)
        self.addAsyncCleanup(self.browser.close)
        self.context = await self.browser.new_context(viewport={"width": 1600, "height": 1000})
        self.addAsyncCleanup(self.context.close)
        self.page = await self.context.new_page()
        self.page.set_default_timeout(8000)
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))

    async def start_stage(self, sessionid="sid-rehearsal", conn="connected"):
        from server.session_manager import session_manager
        self.avatar = FakeAvatar()
        session_manager.add_session(sessionid, self.avatar)
        self.addCleanup(session_manager.remove_session, sessionid)
        from aiohttp import ClientSession
        self.http = ClientSession()
        self.addAsyncCleanup(self.http.close)
        self.stage_ws = await self.http.ws_connect(
            self.base + "/api/show/ws?role=stage&page=index",
            headers={"X-Kunyu-Stage": "1"})
        self.addAsyncCleanup(self.stage_ws.close)
        hello = await self.stage_ws.receive_json(timeout=3)
        self.assertEqual(hello["type"], "hello")
        await self.stage_ws.send_json({"type": "hello", "data": {
            "page": "index.html", "sessionid": sessionid, "conn": conn}})

        async def pump():
            async for msg in self.stage_ws:
                if msg.type.name != "TEXT":
                    continue
                payload = json.loads(msg.data)
                if payload.get("type") == "command":
                    self.commands.append(payload)
                    # PR#74 起「录制中」要舞台 ACK 回传实际效果；夹具按动作回真实效果。
                    if payload["action"] == "record_start":
                        effect = {"recording": True}
                    elif payload["action"] == "stage_audio_play":
                        # 独立音轨以“已经开始播放”的 ACK 为准，不能只回 applied。
                        effect = {"started": True}
                    elif payload["action"] == "stage_audio_stop":
                        effect = {"stopped": True}
                    else:
                        effect = {}
                    await self.stage_ws.send_json({
                        "type": "ack", "id": payload["id"], "ok": True,
                        # 服务端按 delivered/acked 判定 ACK 是否有效（degraded 会拒绝写
                        # recording 等“实际状态”），夹具必须给出与真实舞台一致的字段。
                        "delivered": True, "acked": True, "effect_ms": 3,
                        "result": {"applied": payload["action"], **effect},
                    })
                elif payload.get("type") == "state":
                    self.pushes.append(payload["data"])

        self.stage_task = asyncio.create_task(pump())
        self.addAsyncCleanup(self._stop_stage)

    async def _stop_stage(self):
        if self.stage_task and not self.stage_task.done():
            self.stage_task.cancel()
            try:
                await self.stage_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

    async def wait_push(self, check, label, timeout=5.0):
        """take/panic 走 revision 状态推送（不是 command+ack），断言前先等舞台收到。"""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while not any(check(p) for p in self.pushes):
            if loop.time() > deadline:
                self.fail("舞台端未收到 %s 状态推送" % label)
            await asyncio.sleep(0.05)

    async def state(self):
        resp = await self.http.get(self.base + "/api/show/state")
        return (await resp.json())["data"]

    async def wait_text(self, selector, needle, timeout=8.0):
        """CSP 禁止字符串 eval，wait_for_function 不可用；这里轮询可见文本。"""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            try:
                text = await self.page.locator(selector).first.inner_text()
            except Exception:  # noqa: BLE001
                text = ""
            if needle in (text or ""):
                return text
            if loop.time() > deadline:
                self.fail("等待 %s 出现 %r 超时，当前为 %r" % (selector, needle, text))
            await asyncio.sleep(0.1)

    async def wait_state(self, check, label, timeout=8.0):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while not check(await self.state()):
            if loop.time() > deadline:
                self.fail("等待状态 %s 超时" % label)
            await asyncio.sleep(0.05)

    async def wait_client_value(self, expression, expected, label, timeout=8.0):
        """等页面自己的状态跟上（服务器状态先到、客户端 render 可能晚一帧）。"""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while await self.page.evaluate(expression) != expected:
            if loop.time() > deadline:
                self.fail("等待页面状态 %s 超时" % label)
            await asyncio.sleep(0.05)

    async def wait_attr(self, selector, name, value, timeout=8.0):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while await self.page.locator(selector).get_attribute(name) != value:
            if loop.time() > deadline:
                self.fail("%s 的 %s 没变成 %r" % (selector, name, value))
            await asyncio.sleep(0.05)

    async def wait_enabled(self, selector, timeout=8.0):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            if not await self.page.locator(selector).is_disabled():
                return
            if loop.time() > deadline:
                self.fail("%s 一直不可用" % selector)
            await asyncio.sleep(0.1)

    async def shot(self, name):
        """DEC-IMP-02 证据截图：只有显式设置目录才写盘，普通单测不留垃圾。"""
        folder = os.getenv("KUNYU_IMP02_SHOTS")
        if not folder:
            return None
        path = Path(folder) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        await self.page.screenshot(path=str(path), full_page=True, animations="disabled")
        return path

    async def open_console(self):
        await self.page.goto(self.base + "/console-next.html?rehearsal=1")
        await self.wait_text("#rbLease", "未接管")
        await self.dismiss_takeover_prompt()

    async def open_session_console(self, session):
        await self.page.goto(self.base + "/console-next.html?rehearsal=1&session=" + session)
        await self.wait_text("#rbLease", "未接管")
        await self.dismiss_takeover_prompt()

    async def bind_program_cue(self, session, cue):
        """Put the stage on a confirmed programme cue for temporary-deck tests."""
        st = await self.state()
        lease, actor = st["lease"]["id"], st["lease"]["actor"]
        for command_id, action, args in (
                ("bind-cue-preview", "preview_set",
                 {"scene": "avatar_live", "data": {"rundown_id": session, "cue_id": cue}}),
                ("bind-cue-take", "take", {})):
            st = await self.state()
            resp = await self.http.post(self.base + "/api/show/command", json={
                "command_id": command_id, "actor": actor, "lease_id": lease,
                "expected_revision": st["revision"], "action": action, "args": args})
            self.assertEqual(resp.status, 200, await resp.text())
        await self.page.evaluate("KunyuRehearsal.refresh()")

    def add_deck_folder(self, deck_id, title, pages=2):
        folder = self._deck_root / deck_id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "meta.json").write_text(json.dumps({"pages": pages, "title": title}))
        for page in range(1, pages + 1):
            (folder / ("%d.jpg" % page)).write_bytes(TINY_JPEG)

    async def dismiss_takeover_prompt(self):
        self.assertEqual(await self.page.locator('dialog[open]').count(), 0)

    async def take_lease(self):
        await self.page.locator("#rbAcquire").click()
        await self.wait_text("#rbLease", "已接管")

    async def test_free_console_remains_read_only_until_operator_acquires(self):
        await self.start_stage()
        await self.open_console()
        self.assertTrue(await self.page.locator("#take").is_disabled())
        # #728：四个切播/安全按钮同一原因变灰时，title 与 aria 都要写原因，不能只有上屏解释。
        for control in ("#take", "#back", "#black", "#panic"):
            with self.subTest(control=control):
                self.assertTrue(await self.page.locator(control).is_disabled())
                self.assertIn("未接管播控", await self.page.locator(control).get_attribute("title"))
                self.assertEqual(await self.page.locator(control).get_attribute("aria-describedby"),
                                 "takeReason")
        self.assertIn("未接管播控", await self.page.locator("#takeReason").inner_text())
        self.assertIsNone((await self.state())["lease"])
        await self.take_lease()
        self.assertIsNotNone((await self.state())["lease"])
        for control in ("#back", "#black", "#panic"):
            with self.subTest(control=control):
                self.assertNotIn("未接管播控", await self.page.locator(control).get_attribute("title") or "")
                self.assertIsNone(await self.page.locator(control).get_attribute("aria-describedby"))
        self.assertEqual(await self.page.locator('dialog[open]').count(), 0)
        self.assertEqual(self.errors, [])

    async def test_occupied_console_does_not_prompt_on_entry(self):
        await self.start_stage()
        resp = await self.http.post(self.base + "/api/show/command", json={
            "command_id": "other-lease", "actor": "someone-else",
            "action": "lease_acquire", "args": {"ttl_sec": 60},
        })
        self.assertEqual(resp.status, 200)
        await self.page.goto(self.base + "/console-next.html?rehearsal=1")
        await self.wait_text("#rbLease", "别人在控制")
        # 已被别人占用：不主动弹窗，只在条上给「交接控制」，由操作员自己决定。
        self.assertEqual(await self.page.locator('dialog[open]').count(), 0)
        self.assertTrue(await self.page.locator("#take").is_disabled())
        # #728：别人持租时原因写「别人正在控制」，而不是沿用未接管的措辞。
        self.assertIn("别人正在控制", await self.page.locator("#back").get_attribute("title"))
        self.assertIn("别人正在控制", await self.page.locator("#black").get_attribute("title"))
        self.assertIn("别人正在控制", await self.page.locator("#panic").get_attribute("title"))
        self.assertEqual(await self.page.locator("#rbAcquire").inner_text(), "交接控制")
        self.assertEqual(self.errors, [])

    async def test_edit_does_not_change_program_and_take_delivers(self):
        await self.start_stage()
        await self.open_console()
        before = await self.state()
        # 1) 未接管时是只读：不能上屏。
        self.assertTrue(await self.page.locator("#take").is_disabled())
        await self.take_lease()
        # 接管后待播仍是空的：确认上屏保持不可用，避免点了没变化还以为坏了。
        self.assertTrue(await self.page.locator("#take").is_disabled())
        # 2) 编辑与「应用到待播」只改 preview，播出不动。
        await self.page.locator("#cuePictureSettings:not([open]) summary").click()
        await self.page.locator("#kind").select_option("card")
        await self.page.locator("#copy").fill("年度工作摘要")
        await self.page.locator("#apply").click()
        await self.wait_text("#preview", "年度工作摘要")
        await self.wait_enabled("#take")
        after_preview = await self.state()
        self.assertEqual(after_preview["program"], before["program"])
        self.assertEqual(after_preview["preview"]["scene"], "lower_third")
        self.assertEqual(after_preview["preview"]["data"]["name"], "年度工作摘要")

        # 3) 上屏：program 跟随 preview，舞台收到 take 并 ack。
        await self.page.locator("#take").click()
        await self.wait_text("#program", "年度工作摘要")
        taken = await self.state()
        self.assertEqual(taken["program"]["scene"], "lower_third")
        self.assertEqual(taken["program"]["data"]["name"], "年度工作摘要")
        await self.wait_push(lambda p: p["program"]["scene"] == "lower_third", "take")
        self.assertTrue(any(p["program"]["scene"] == "lower_third" for p in self.pushes))

        # 4) 安全静音：节目切 holding、音频静音，舞台收到推送且真实 mute。
        # 安全静音是长按 0.9s 才生效，单击不应改动节目。
        await self.page.locator("#panic").click()
        await asyncio.sleep(0.3)
        self.assertEqual((await self.state())["program"]["scene"], "lower_third")
        await self.page.locator("#panic").hover()
        await self.page.mouse.down()
        await asyncio.sleep(1.1)
        await self.page.mouse.up()
        await self.wait_text("#program", "直播暂停")
        safe = await self.state()
        self.assertEqual(safe["program"]["scene"], "holding")
        self.assertTrue(safe["audio"]["muted"])
        await self.wait_push(lambda p: p["program"]["scene"] == "holding" and p["audio"]["muted"],
                             "panic")

        # 5) 再点一次恢复直播，不留下本地假象。
        await self.page.locator("#panic").click()
        # 未指定真人时，恢复后的默认双翼须与可见标签、无障碍名一致。
        await self.wait_text("#programSource", "T·AI·小泰")
        await expect(self.page.locator("#program")).to_have_attribute("aria-label", "T·AI·小泰")
        recovered = await self.state()
        self.assertEqual(recovered["display"]["presenter"], "a924-glide-b")
        self.assertEqual(recovered["program"]["scene"], "avatar_live")
        self.assertFalse(recovered["audio"]["muted"])
        self.assertEqual(self.errors, [])

    async def test_rollback_after_panic_recover_restores_normal_scene_not_holding(self):
        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        await self.page.locator("#cuePictureSettings:not([open]) summary").click()
        await self.page.locator("#kind").select_option("card")
        await self.page.locator("#copy").fill("回切嘉宾")
        await self.page.locator("#apply").click()
        await self.wait_text("#preview", "回切嘉宾")
        await self.wait_enabled("#take")
        await self.page.locator("#take").click()
        await self.wait_text("#program", "回切嘉宾")
        await self.wait_state(lambda s: s["program"]["scene"] == "lower_third", "normal take")

        await self.page.locator("#panic").hover()
        await self.page.mouse.down()
        await asyncio.sleep(1.1)
        await self.page.mouse.up()
        await self.wait_text("#program", "直播暂停")
        safe = await self.state()
        self.assertEqual(safe["program"]["scene"], "holding")
        self.assertTrue(safe["audio"]["muted"])
        self.assertFalse(safe["captions"]["visible"])

        # 恢复动作走真实 ShowState；#873 未修前鼠标点「恢复直播」无效，
        # 这里与 issue 记录一致直接发 recover，回切仍由页面 #back 点击验证。
        await self.page.evaluate("KunyuRehearsal.command('recover',{})")
        await self.wait_state(lambda s: s["program"]["scene"] == "avatar_live", "recovered")
        recovered = await self.state()
        self.assertEqual(recovered["program"]["scene"], "avatar_live")
        self.assertFalse(recovered["audio"]["muted"])
        self.assertTrue(recovered["captions"]["visible"])
        prev = recovered["program"]["prev"]
        self.assertFalse(any(
            entry["scene"] in ("blackout", "emergency_line")
            or (entry["scene"] == "holding" and not entry["data"].get("cover_id"))
            for entry in prev))
        await self.wait_enabled("#back")
        self.assertIn("回切嘉宾", await self.page.locator("#back").get_attribute("title") or "")
        await self.page.locator("#back").click()
        await self.wait_state(lambda s: s["program"]["scene"] == "lower_third",
                              "rollback to normal scene")
        rolled = await self.state()
        self.assertEqual(rolled["program"]["data"]["name"], "回切嘉宾")
        self.assertFalse(rolled["audio"]["muted"])
        self.assertTrue(rolled["captions"]["visible"])
        await self.wait_text("#program", "回切嘉宾")
        self.assertNotIn("直播暂停", await self.page.locator("#program").inner_text())
        self.assertIn("回切嘉宾", await self.page.locator("#programSource").inner_text())
        self.assertEqual(self.errors, [])

    async def test_legacy_safety_history_disables_back_and_shortcut(self):
        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        with self.show_state._lock:
            self.show_state._program["prev"] = [
                {"scene": "holding", "data": {"title": "直播暂停",
                                              "text": "现场信号调整中，请稍候。"}, "since": 0},
                {"scene": "blackout", "data": {}, "since": 0},
            ]
        await self.page.evaluate("KunyuRehearsal.refresh()")
        await self.page.wait_for_function("document.getElementById('back').disabled")
        self.assertEqual(await self.page.locator("#back").get_attribute("title"),
                         "没有上一画面可回切")
        before = await self.state()
        stage_commands = len(self.commands)
        await self.page.keyboard.press("Alt+b")
        await asyncio.sleep(0.3)
        after = await self.state()
        self.assertEqual(after["revision"], before["revision"])
        self.assertEqual(after["program"], before["program"])
        self.assertEqual(len(self.commands), stage_commands)
        resp = await self.http.post(self.base + "/api/show/command", json={
            "command_id": "legacy-safety-rollback", "actor": "console-next-test",
            "action": "rollback", "args": {},
            "expected_revision": before["revision"], "lease_id": before["lease"]["id"],
        })
        self.assertEqual(resp.status, 400)
        self.assertEqual((await resp.json())["code"], "invalid")
        final = await self.state()
        self.assertEqual(final["revision"], before["revision"])
        self.assertEqual(final["program"], before["program"])
        self.assertEqual(self.errors, [])

    async def test_long_press_mute_is_panic_only(self):
        """DEC-IMP-02：监视器/输出条长按不触发静音，只有 #panic 长按 0.9s 生效。

        产品决定保留现状：播出监视器 #program 只承载画面，输出条 [data-output]
        只响应 click，二者不做长按；安全静音入口只有 #panic。断言用服务端
        revision/program/audio/captions 四个字段 + 舞台命令数，避免只看按钮外观。
        """
        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        # 接管会自动连形象，等连接命令发完再记基线，别把正常连接算进鼠标手势。
        await asyncio.sleep(0.6)
        before = await self.state()
        commands_before = len(self.commands)
        self.assertEqual(before["program"]["scene"], "avatar_live")
        self.assertFalse(before["audio"]["muted"])
        await self.shot("DEC-IMP02-01-before-program.png")

        async def long_press(selector, seconds=1.2, release_on_target=True):
            target = self.page.locator(selector)
            await target.hover()
            await self.page.mouse.down()
            await asyncio.sleep(seconds)
            if not release_on_target:
                # 输出条只响应 click：在原按钮上松手，浏览器会补一次 click
                # （这是既有开关语义，不是长按动作）。先移出再松手，隔离“按住”
                # 本身，证明按住 1.2s 不会注册/触发任何长按定时器。
                await self.page.mouse.move(12, 12)
            await self.page.mouse.up()

        def assert_no_control_change(label, now):
            self.assertEqual(now["revision"], before["revision"], label + " revision 变了")
            self.assertEqual(now["program"]["scene"], before["program"]["scene"],
                             label + " program.scene 变了")
            self.assertEqual(now["audio"]["muted"], before["audio"]["muted"],
                             label + " audio.muted 变了")
            self.assertEqual(now["captions"]["visible"], before["captions"]["visible"],
                             label + " captions.visible 变了")
            self.assertEqual(len(self.commands), commands_before,
                             label + " 产生了舞台命令")

        # 1) 单击播出监视器：不产生播控命令（监视器只是画面，没有 click/take 语义）。
        await self.page.locator("#program").click()
        await asyncio.sleep(0.3)
        assert_no_control_change("单击监视器", await self.state())

        # 2) 长按播出监视器 1.2s：没有长按处理器，节目/声音/字幕都不动。
        await long_press("#program")
        await asyncio.sleep(0.3)
        await self.shot("DEC-IMP02-02-after-program-longpress.png")
        assert_no_control_change("长按监视器", await self.state())

        # 3) 长按输出条「字幕」1.2s 后移出松手：不进入安全静音、不切字幕。
        await long_press('[data-output="字幕"]', release_on_target=False)
        await asyncio.sleep(0.3)
        await self.shot("DEC-IMP02-03-after-output-longpress.png")
        assert_no_control_change("长按输出条", await self.state())

        # 4) 对照：安全按钮长按 1.1s 仍生效（holding + 静音 + 字幕关）。
        await long_press("#panic", 1.1)
        await self.wait_text("#program", "直播暂停")
        safe = await self.state()
        self.assertEqual(safe["program"]["scene"], "holding")
        self.assertTrue(safe["audio"]["muted"])
        self.assertFalse(safe["captions"]["visible"])
        await self.wait_push(lambda p: p["program"]["scene"] == "holding" and p["audio"]["muted"],
                             "panic")
        await self.shot("DEC-IMP02-04-panic-longpress.png")
        # 5) 再点一次恢复，证明上面没留下本地假象。
        await self.page.locator("#panic").click()
        # 未指定真人时，恢复后的默认双翼须与可见标签、无障碍名一致。
        await self.wait_text("#programSource", "T·AI·小泰")
        await expect(self.page.locator("#program")).to_have_attribute("aria-label", "T·AI·小泰")
        recovered = await self.state()
        self.assertEqual(recovered["display"]["presenter"], "a924-glide-b")
        self.assertEqual(recovered["program"]["scene"], "avatar_live")
        self.assertFalse(recovered["audio"]["muted"])
        self.assertEqual(self.errors, [])

    async def test_panic_recovery_after_long_press_sends_single_recover(self):
        """#873：长按安全静音松手不恢复；下一次真实点击恢复且只发一次 recover。"""
        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        await asyncio.sleep(0.6)
        actions = []

        def record_command(request):
            if request.method != "POST" or not request.url.endswith("/api/show/command"):
                return
            try:
                actions.append(json.loads(request.post_data or "{}").get("action"))
            except ValueError:
                pass

        self.page.on("request", record_command)
        before = await self.state()
        self.assertEqual(before["program"]["scene"], "avatar_live")
        self.assertFalse(before["audio"]["muted"])

        # 长按 1.1s 进入安全画面；松手后浏览器可能补发点击，但绝不能误恢复。
        await self.page.locator("#panic").hover()
        await self.page.mouse.down()
        await asyncio.sleep(1.1)
        await self.page.mouse.up()
        await self.wait_text("#program", "直播暂停")
        await self.wait_push(lambda p: p["program"]["scene"] == "holding" and p["audio"]["muted"],
                             "panic")
        await asyncio.sleep(0.25)
        safe = await self.state()
        self.assertEqual(safe["program"]["scene"], "holding")
        self.assertTrue(safe["audio"]["muted"])
        self.assertNotIn("recover", actions)

        # 安全态按下不改文案、不进入长按态；松手一次就恢复，且只发一次 recover。
        btn = self.page.locator("#panic")
        self.assertEqual(await btn.inner_text(), "恢复直播")
        await btn.hover()
        await self.page.mouse.down()
        self.assertEqual(await btn.inner_text(), "恢复直播")
        self.assertNotIn("is-holding", await btn.get_attribute("class") or "")
        await self.page.mouse.up()
        await self.wait_text("#programSource", "T·AI·小泰")
        await self.wait_state(lambda s: s["program"]["scene"] == "avatar_live" and
                              not s["audio"]["muted"], "recover")
        await asyncio.sleep(0.25)
        self.assertEqual(actions.count("recover"), 1)
        self.assertEqual(self.errors, [])

    async def test_panic_recovery_keyboard_after_long_press_sends_single_recover(self):
        """#873：键盘长按静音松手不恢复；安全态短按一次恢复且只发一次 recover。"""
        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        await asyncio.sleep(0.6)
        actions = []

        def record_command(request):
            if request.method != "POST" or not request.url.endswith("/api/show/command"):
                return
            try:
                actions.append(json.loads(request.post_data or "{}").get("action"))
            except ValueError:
                pass

        self.page.on("request", record_command)
        btn = self.page.locator("#panic")
        await btn.focus()
        await self.page.keyboard.down("Space")
        await asyncio.sleep(0.2)
        self.assertIn("is-holding", await btn.get_attribute("class") or "")
        await asyncio.sleep(0.9)
        await self.page.keyboard.up("Space")
        await self.wait_text("#program", "直播暂停")
        await self.wait_push(lambda p: p["program"]["scene"] == "holding" and p["audio"]["muted"],
                             "panic")
        await asyncio.sleep(0.25)
        self.assertEqual((await self.state())["program"]["scene"], "holding")
        self.assertNotIn("recover", actions)

        await self.page.keyboard.press("Space")
        await self.wait_text("#programSource", "T·AI·小泰")
        await self.wait_state(lambda s: s["program"]["scene"] == "avatar_live" and
                              not s["audio"]["muted"], "recover")
        await asyncio.sleep(0.25)
        self.assertEqual(actions.count("recover"), 1)
        self.assertEqual(self.errors, [])

    async def test_panic_recovery_touch_long_press_and_tap_sends_single_recover(self):
        """#873：390px 触屏长按安全静音后轻触一次恢复，松手不误恢复、只发一次 recover。"""
        await self.start_stage()
        context = await self.browser.new_context(viewport={"width": 390, "height": 844},
                                                 has_touch=True)
        self.addAsyncCleanup(context.close)
        page = await context.new_page()
        page.set_default_timeout(8000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        old_page = self.page
        self.page = page
        try:
            await self.open_console()
            await self.take_lease()
            await asyncio.sleep(0.6)
            actions = []

            def record_command(request):
                if request.method != "POST" or not request.url.endswith("/api/show/command"):
                    return
                try:
                    actions.append(json.loads(request.post_data or "{}").get("action"))
                except ValueError:
                    pass

            page.on("request", record_command)
            cdp = await context.new_cdp_session(page)
            btn = page.locator("#panic")
            await btn.scroll_into_view_if_needed()
            box = await btn.bounding_box()
            x = box["x"] + box["width"] / 2
            y = box["y"] + box["height"] / 2
            await cdp.send("Input.dispatchTouchEvent", {
                "type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
            await asyncio.sleep(1.1)
            await cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
            await self.wait_text("#program", "直播暂停")
            await self.wait_push(lambda p: p["program"]["scene"] == "holding" and
                                 p["audio"]["muted"], "panic")
            await asyncio.sleep(0.25)
            self.assertEqual((await self.state())["program"]["scene"], "holding")
            self.assertNotIn("recover", actions)

            box = await btn.bounding_box()
            await page.touchscreen.tap(box["x"] + box["width"] / 2,
                                       box["y"] + box["height"] / 2)
            await self.wait_text("#programSource", "T·AI·小泰")
            await self.wait_state(lambda s: s["program"]["scene"] == "avatar_live" and
                                  not s["audio"]["muted"], "recover")
            await asyncio.sleep(0.25)
            self.assertEqual(actions.count("recover"), 1)
            self.assertEqual(errors, [])
        finally:
            self.page = old_page

    async def test_panic_recovery_pointer_up_without_click_sends_single_recover(self):
        """#873：安全态起手的下一次手势即便浏览器没补 click，也只发一次 recover。"""
        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        await asyncio.sleep(0.6)
        actions = []

        def record_command(request):
            if request.method != "POST" or not request.url.endswith("/api/show/command"):
                return
            try:
                actions.append(json.loads(request.post_data or "{}").get("action"))
            except ValueError:
                pass

        self.page.on("request", record_command)
        await self.page.locator("#panic").hover()
        await self.page.mouse.down()
        await asyncio.sleep(1.1)
        await self.page.mouse.up()
        await self.wait_text("#program", "直播暂停")
        await self.wait_push(lambda p: p["program"]["scene"] == "holding" and p["audio"]["muted"],
                             "panic")
        await asyncio.sleep(0.25)
        self.assertNotIn("recover", actions)

        # 只派发按下/松手、不产生 click：松手兜底必须恢复一次。
        btn = self.page.locator("#panic")
        await btn.dispatch_event("pointerdown", {"button": 0})
        await btn.dispatch_event("pointerup", {"button": 0})
        await self.wait_state(lambda s: s["program"]["scene"] == "avatar_live" and
                              not s["audio"]["muted"], "recover")
        await asyncio.sleep(0.25)
        self.assertEqual(actions.count("recover"), 1)
        self.assertEqual(self.errors, [])

    async def test_reload_resyncs_from_server_and_keeps_lease(self):
        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        await self.page.locator("#black").click()
        await self.wait_text("#program", "画面已关")
        self.assertEqual((await self.state())["program"]["scene"], "blackout")

        await self.page.reload()
        await self.wait_text("#rbLease", "已接管")
        await self.wait_text("#program", "画面已关")
        # 刷新不会把本地默认画面推回去。
        refreshed = await self.state()
        self.assertEqual(refreshed["program"]["scene"], "blackout")
        self.assertEqual(self.errors, [])

    async def test_released_lease_is_not_reclaimed_by_the_poll_loop(self):
        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        await self.page.locator("#rbRelease").click()
        await self.wait_text("#rbLease", "未接管")
        await self.wait_state(lambda s: s["lease"] is None, "lease released")
        # 刷新对账会补回「仍在控制」的租约，但不能把刚刚主动交还的控制权抢回来。
        await self.page.wait_for_timeout(3600)
        self.assertEqual((await self.page.locator("#rbLease").inner_text()).strip(), "未接管")
        self.assertIsNone((await self.state())["lease"])
        self.assertTrue(await self.page.locator("#rbAcquire").is_visible())
        self.assertEqual(self.errors, [])

    async def test_demo_without_param_never_writes_server(self):
        await self.start_stage()
        before = await self.state()
        await self.page.goto(self.base + "/console-next.html")
        self.assertEqual(await self.page.locator("#rbAcquire").count(), 0)
        await self.page.locator("#take").click()
        await self.wait_text("#program", "嘉宾对谈")
        after = await self.state()
        self.assertEqual(after["revision"], before["revision"])
        self.assertEqual(after["program"], before["program"])

    async def test_director_button_controls_real_separate_stage_without_stage_click(self):
        from aiohttp import ClientSession
        self.http = ClientSession()
        self.addAsyncCleanup(self.http.close)
        # Dedicated presentation browser with autoplay already permitted. An
        # untouched stage with restrictive policy is covered in the player suite.
        async with async_playwright() as pw:
            options = {'args': ['--autoplay-policy=no-user-gesture-required']}
            if os.getenv('KUNYU_TEST_CHROMIUM'): options['executable_path']=os.environ['KUNYU_TEST_CHROMIUM']
            browser = await pw.chromium.launch(**options)
            try:
                stage = await browser.new_page()
                await stage.add_init_script("""document.addEventListener('DOMContentLoaded',()=>{
                    const c=window.toneContext=new AudioContext(), d=c.createMediaStreamDestination();
                    const o=c.createOscillator();o.connect(d);o.start();
                    document.querySelector('#audio').srcObject=d.stream;
                    const v=document.querySelector('#video');v.volume=.38;
                    setTimeout(()=>{v.volume=0;v.muted=true},20);
                })""")
                await stage.goto(self.base+'/index.html?show_control=1')
                await self.wait_state(lambda s:s['stage'].get('output_local_muted') is True,'primary native zero')
                await self.open_console()
                await self.take_lease()
                button=self.page.locator('[data-output="舞台声音"]')
                await expect(button).to_have_attribute('aria-pressed','false')
                def audio_response(resp):
                    return resp.url.endswith('/api/show/command') and resp.request.post_data_json.get('action')=='audio_set'
                async with self.page.expect_response(audio_response) as pending: await button.click()
                restored=(await (await pending.value).json())['data']
                self.assertTrue(restored['ack']['acked'],restored)
                self.assertEqual(restored['stage_result']['output_reason'],'playing',restored)
                self.assertEqual(await stage.locator('#audio').evaluate('a=>[a.volume,a.muted,a.paused]'),[.38,False,False])
                await expect(button).to_have_attribute('aria-pressed','true')
                async with self.page.expect_response(audio_response) as pending: await button.click()
                muted=(await (await pending.value).json())['data']
                self.assertTrue(muted['stage_result']['muted'],muted)
                self.assertTrue(await stage.locator('#audio').evaluate('a=>a.muted'))
            finally:
                await browser.close()

    async def test_output_switches_write_real_state(self):
        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        audio = self.page.locator('[data-output="舞台声音"]')
        self.assertEqual(await audio.get_attribute("aria-pressed"), "true")
        await audio.click()
        await self.wait_state(lambda s: s["audio"]["muted"] is True, "audio muted")
        await self.wait_attr('[data-output="舞台声音"]', "aria-pressed", "false")

        captions = self.page.locator('[data-output="字幕"]')
        await captions.click()
        await self.wait_state(lambda s: s["captions"]["visible"] is False, "captions off")

        big = self.page.locator('[data-output="舞台大屏"]')
        await big.click()
        await self.wait_state(lambda s: s["display"]["bigscreen"] is True, "bigscreen")

        rec = self.page.locator('[data-output="录制"]')
        await rec.click()
        await self.wait_state(lambda s: s["avatar"]["recording"] is True, "recording")
        # PR#74 起 recording 由舞台 ACK 写回服务端快照，不再额外 fan-out 一条 state 推送；
        # 客户端侧以按钮 aria-pressed 跟随为准。
        await self.wait_attr('[data-output="录制"]', "aria-pressed", "true")
        self.assertEqual(self.errors, [])

    async def test_event_log_reads_real_audit(self):
        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        await self.page.locator("#black").click()
        await self.wait_text("#program", "画面已关")
        await self.page.locator('[data-open="check"]').click()
        await self.wait_text("#diagView", "切换节目")

    async def test_late_diagnostic_response_cannot_restart_hidden_polling(self):
        await self.open_console()
        page = self.page
        # Resolve the first audit read *after* leaving the panel. Accelerate only
        # this timer so we can exercise several refreshes without a 10 s sleep.
        await page.evaluate("""() => {
            const fetch = window.fetch, interval = window.setInterval;
            window.auditReads = 0;
            window.fetch = async (...args) => {
                if (String(args[0]).includes('/api/show/audit')) {
                    if (++window.auditReads === 1)
                        await new Promise(resolve => { window.releaseAudit = resolve; });
                    return Response.json({data: {items: []}});
                }
                return fetch(...args);
            };
            window.setInterval = (fn, ms, ...args) =>
                interval(fn, ms === 5000 ? 100 : ms, ...args);
        }""")
        await page.locator('[data-open="check"]').click()
        await page.locator('button.diag-back').click()
        await page.evaluate("window.releaseAudit()")
        await asyncio.sleep(.4)
        self.assertEqual(await page.evaluate("window.auditReads"), 1)
        await page.locator('[data-open="check"]').click()
        await self.wait_text("#diagView", "还没有播控操作")
        await asyncio.sleep(.4)
        self.assertGreaterEqual(await page.evaluate("window.auditReads"), 3)

    async def test_rail_still_switches_after_opening_diagnostics(self):
        """诊断页是覆盖层；切到别的工具时必须退出诊断页并恢复编导台骨架。"""
        # 裸地址默认重定向至简洁模式，左侧导航只在完整工作区展示。
        await self.page.goto(self.base + "/console-next.html?workspace=full")
        await self.page.locator('[data-open="check"]').click()
        await self.page.locator("#diagView").wait_for(state="visible")
        await self.page.locator('[data-tab="agenda"]').click()
        await self.page.locator("#diagView").wait_for(state="hidden")
        self.assertTrue(await self.page.locator("#studioLayout").is_visible())
        self.assertIn("会议议程", await self.page.locator("#list h2").inner_text())
        self.assertEqual(await self.page.locator('[data-tab="agenda"]').get_attribute("aria-pressed"), "true")
        self.assertEqual(await self.page.locator('[data-open="check"]').get_attribute("aria-pressed"), "false")
        # 信号源已并入会议议程：rail 不再单独列，画面来源在议程页内。
        self.assertEqual(await self.page.locator('[data-tab="sources"]').count(), 0)
        self.assertEqual(await self.page.locator('.source-chip').count(), 3)
        # 连续换页也要正常，不能只修好第一次。
        await self.page.locator('[data-tab="materials"]').click()
        self.assertIn("演示文稿", await self.page.locator("#list h2").inner_text())
        await self.page.locator('[data-tab="agenda"]').click()
        self.assertIn("会议议程", await self.page.locator("#list h2").inner_text())
        self.assertEqual(self.errors, [])

    async def test_avatar_connection_survives_console_lease_release(self):
        # conn=idle：舞台页在线但画面未连接。接管播控后由接管动作自动连上
        # （2026-12-11 用户要求），交还租约时不能反向断开。
        await self.start_stage(conn="idle")
        await self.open_console()
        await self.take_lease()
        await self.wait_state(lambda s: s["avatar"]["desired"] == "connected", "avatar connected")
        self.assertTrue(any(c["action"] == "avatar_start" for c in self.commands))
        self.assertEqual(await self.page.get_by_role("button", name="断开画面", exact=True).count(), 0)
        await self.page.locator("#rbRelease").click()
        await self.wait_state(lambda s: s.get("lease") is None, "lease released")
        self.assertFalse(any(c["action"] == "avatar_stop" for c in self.commands))
        self.assertEqual(self.errors, [])

    async def test_explicit_connect_stays_in_agenda(self):
        await self.start_stage(conn="idle")
        await self.open_console()
        await self.take_lease()
        # 接管即自动连接，不再需要手动点「连接数字人」。
        await self.wait_state(lambda s:s["avatar"]["desired"]=="connected","avatar start")
        self.assertTrue(any(c["action"]=="avatar_start" for c in self.commands))
        self.assertIn("会议议程",await self.page.locator("#list h2").inner_text())
        self.assertEqual(self.errors,[])

    async def test_zero_size_stage_still_auto_connects_after_takeover(self):
        # 舞台窗口尺寸为 0（虚拟屏/刚恢复的投屏窗口）不再否决连接：
        # 接管播控后仍要自动发出 avatar_start（2026-12-11 用户要求）。
        await self.start_stage(conn="idle")
        await self.stage_ws.send_json({"type": "status", "data": {
            "page": "index.html", "sessionid": "sid-rehearsal", "conn": "idle",
            "viewport": {"width": 0, "height": 0, "visible": True}}})
        await self.wait_state(
            lambda s: (s["stage"].get("viewport") or {}).get("width") == 0,
            "zero-size stage viewport")
        await self.open_console()
        await self.take_lease()
        await self.wait_state(lambda s: s["avatar"]["desired"] == "connected", "avatar connected")
        self.assertTrue(any(c["action"] == "avatar_start" for c in self.commands))
        self.assertEqual(self.errors, [])

    async def test_offline_setup_reuses_existing_projection_page_without_reload(self):
        await self.open_console()
        await self.take_lease()
        await self.page.evaluate("""() => {
            // Phase-relative ./api requests follow the page path; the fixture serves at root.
            history.replaceState(null,'','/console-next.html?rehearsal=1');
            window.__opened=[]; window.__reloadedStage=false;
            window.open=(url,name)=>{
                window.__opened.push([url,name]);
                return {closed:false,focus(){},location:{origin:location.origin,pathname:'/kunyu/index.html',
                    replace(){window.__reloadedStage=true;}}};
            }
        }""")
        link=self.page.locator("#rbStageOpen")
        self.assertTrue(await link.is_visible())
        await link.click()
        self.assertEqual(await self.page.evaluate("window.__opened"),[["","kunyu-flow-stage"]])
        self.assertFalse(await self.page.evaluate("window.__reloadedStage"))
        await self.start_stage(conn="idle")
        await self.page.evaluate("KunyuRehearsal.refresh()")
        self.assertFalse(await link.is_visible())
        self.assertFalse(any(c["action"]=="avatar_start" for c in self.commands))
        self.assertEqual(self.errors,[])

    async def test_material_text_preview_take_clear(self):
        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        await self.page.locator('[data-tab="materials"]').click()
        box = self.page.locator(".text-card").first
        await box.wait_for()
        await box.locator("textarea").fill("年度重点项目回顾")
        await box.locator("button", has_text="送入资料预览").click()
        await self.wait_state(lambda s: (s["graphic"].get("preview") or {}).get("text") == "年度重点项目回顾",
                              "graphic preview")
        # E2E-03：资料进待播后，左侧监视器必须显示资料正文，不能回落到场景画面。
        await self.wait_text("#preview", "年度重点项目回顾")
        await box.locator("button", has_text="资料上屏").click()
        await self.wait_state(lambda s: (s["graphic"].get("program") or {}).get("text") == "年度重点项目回顾",
                              "graphic program")
        await self.wait_text("#program", "年度重点项目回顾")
        await box.locator("button", has_text="撤下资料").click()
        await self.wait_state(lambda s: s["graphic"].get("program") is None, "graphic cleared")
        self.assertEqual(self.errors, [])

    async def test_material_text_accepts_2500_and_6000_code_points_without_truncation(self):
        """#915: 2500 字全文保留可预览/上屏；6000 码点可输入，6001 一致限制并提示；emoji 不拆代理对。"""
        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        await self.page.locator('[data-tab="materials"]').click()
        box = self.page.locator(".text-card").first
        await box.wait_for()
        ta = box.locator("textarea")
        count = box.locator("#materialCount")
        hint = box.locator("#materialLimitHint")
        self.assertIsNone(await ta.get_attribute("maxlength"))
        self.assertTrue(await count.is_visible())
        initial = await ta.input_value()
        await expect(count).to_have_text("%d / 6000" % len([*initial]))
        self.assertFalse(await hint.is_visible())

        # 1) 真实键盘粘贴 2500 字（原实现被 maxLength=2000 静默截断）。
        t2500 = "长" * 2498 + "尾A"
        await ta.click()
        await self.page.keyboard.press("Control+a")
        await self.page.keyboard.insert_text(t2500)
        await expect(ta).to_have_value(t2500)
        await expect(count).to_have_text("2500 / 6000")
        self.assertFalse(await hint.is_visible())
        await box.locator("button", has_text="送入资料预览").click()
        await self.wait_state(lambda s: (s["graphic"].get("preview") or {}).get("text") == t2500,
                              "2500 material preview")
        await self.wait_text(".text-card > small:last-child", "已在资料预览")
        await box.locator("button", has_text="资料上屏").click()
        await self.wait_state(lambda s: (s["graphic"].get("program") or {}).get("text") == t2500,
                              "2500 material program")
        await box.locator("button", has_text="撤下资料").click()
        await self.wait_state(lambda s: s["graphic"].get("program") is None,
                              "2500 material cleared")

        # 2) 6000 字正好到后端上限：全文保留、无截断提示、可预览。
        t6000 = "文" * 5998 + "尾B"
        await ta.fill(t6000)
        await expect(ta).to_have_value(t6000)
        await expect(count).to_have_text("6000 / 6000")
        self.assertFalse(await hint.is_visible())
        await box.locator("button", has_text="送入资料预览").click()
        await self.wait_state(lambda s: (s["graphic"].get("preview") or {}).get("text") == t6000,
                              "6000 material preview")

        # 3) 6001 字：一致限制到 6000 码点并明确提示，不静默截断。
        await ta.fill("文" * 6000 + "X")
        await expect(ta).to_have_value("文" * 6000)
        await expect(count).to_have_text("6000 / 6000")
        await expect(hint).to_be_visible()
        self.assertIn("超过 6000 字", await hint.inner_text())
        await box.locator("button", has_text="送入资料预览").click()
        await self.wait_state(lambda s: (s["graphic"].get("preview") or {}).get("text") == "文" * 6000,
                              "6001 clamped preview")

        # 4) 中文/emoji 按码点计数：1500 emoji（3000 UTF-16）完整保留；6001 emoji 截到 6000 不拆代理对。
        emoji1500 = "😀" * 1499 + "尾"
        await ta.fill(emoji1500)
        await expect(ta).to_have_value(emoji1500)
        await expect(count).to_have_text("1500 / 6000")
        self.assertTrue(await ta.evaluate("e => e.value.isWellFormed()"))
        self.assertFalse(await hint.is_visible())
        await ta.fill("😀" * 6000 + "X")
        await expect(ta).to_have_value("😀" * 6000)
        await expect(count).to_have_text("6000 / 6000")
        await expect(hint).to_be_visible()
        self.assertTrue(await ta.evaluate("e => e.value.isWellFormed()"))
        self.assertEqual(await ta.evaluate("e => e.value.length"), 12000)

        # 5) 回到 2500 字清除超限提示；空文本仍不可预览。
        await ta.fill(t2500)
        await expect(count).to_have_text("2500 / 6000")
        self.assertFalse(await hint.is_visible())
        await ta.fill("")
        await self.wait_text(".text-card > small:last-child", "先填写资料文字")
        await expect(count).to_have_text("0 / 6000")
        self.assertTrue(await box.locator("button", has_text="送入资料预览").is_disabled())
        self.assertEqual(self.errors, [])

    async def test_meeting_reset_does_not_leak_material_preview_to_next_session(self):
        """#936：上一场收尾后新 session 资料面板不能自动带入旧文本/可一键上屏。"""
        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        await self.page.locator('[data-tab="materials"]').click()
        box = self.page.locator(".text-card").first
        await box.wait_for()
        old_text = "【QA-A-资料】上一场资料"
        await box.locator("textarea").fill(old_text)
        await box.locator("button", has_text="送入资料预览").click()
        await self.wait_state(lambda s: (s["graphic"].get("preview") or {}).get("text") == old_text,
                              "old material preview")
        await box.locator("button", has_text="资料上屏").click()
        await self.wait_state(lambda s: (s["graphic"].get("program") or {}).get("text") == old_text,
                              "old material taken")
        await box.locator("button", has_text="撤下资料").click()
        await self.wait_state(lambda s: s["graphic"].get("program") is None, "old material cleared")

        # 会议结束清场：图形层 preview 一并清掉，随后新 session 重新打开编导台。
        await self.page.evaluate("KunyuRehearsal.release()")
        await self.wait_text("#rbLease", "未接管")
        self.assertTrue(self.show_state.reset_after_meeting())
        await self.wait_state(lambda s: s["graphic"].get("preview") is None, "preview reset")
        await self.open_console()
        await self.take_lease()
        await self.page.locator('[data-tab="materials"]').click()
        box = self.page.locator(".text-card").first
        await box.wait_for()
        await self.wait_text(".text-card > small:last-child", "请先送入资料预览")
        self.assertNotIn("QA-A-资料", await box.locator("textarea").input_value())
        self.assertNotIn("QA-A-资料", await self.page.locator("body").inner_text())
        take = box.locator("button", has_text="资料上屏")
        self.assertTrue(await take.is_disabled())
        # 新 session 自己的资料预览/上屏仍正常。
        await box.locator("textarea").fill("【QA-B-资料】新一场资料")
        await box.locator("button", has_text="送入资料预览").click()
        await self.wait_state(lambda s: (s["graphic"].get("preview") or {}).get("text") == "【QA-B-资料】新一场资料",
                              "new material preview")
        await self.wait_text(".text-card > small:last-child", "已在资料预览")
        await take.click()
        await self.wait_state(lambda s: (s["graphic"].get("program") or {}).get("text") == "【QA-B-资料】新一场资料",
                              "new material taken")
        self.assertEqual(self.errors, [])

    async def test_long_table_material_pages_all_rows(self):
        """长表格资料：预览/上屏带来一致的 pages/page_rows，编导台可翻完全部页。"""
        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        table = "### 年度战略重点跟踪表\n\n" \
                "| 序号 | 项目 | 负责人 | 关键里程碑 | 目标值 |\n" \
                "|---|---|---|---|---|\n" + "\n".join(
                    "| %d | 重点工程%d | 负责人%d | 里程碑事项%d | %d%% |"
                    % (i, i, i, i, 90 + i) for i in range(1, 13))
        for width, height, expected_pages, expected_rows in (
                (1440, 757, 5, 3), (390, 900, 3, 5)):
            with self.subTest(width=width, height=height):
                await self.page.set_viewport_size({"width": width, "height": height})
                if width <= 760 and not await self.page.evaluate(
                        "document.getElementById('rundownFold').open"):
                    await self.page.locator("#rundownFoldTitle").click()
                await self.page.locator('[data-tab="materials"]').click()
                box = self.page.locator(".text-card").first
                await box.wait_for()
                await box.locator("textarea").fill(table)
                await box.locator("button", has_text="送入资料预览").click()
                await self.wait_state(
                    lambda s: (s["graphic"].get("preview") or {}).get("text") == table,
                    "long material preview")
                preview = (await self.state())["graphic"]["preview"]
                self.assertEqual(preview["pages"], expected_pages)
                self.assertEqual(preview["page_rows"], expected_rows)
                self.assertEqual(preview["page"], 1)
                await box.locator("button", has_text="资料上屏").click()
                await self.wait_state(
                    lambda s: (s["graphic"].get("program") or {}).get("text") == table,
                    "long material program")
                program = (await self.state())["graphic"]["program"]
                self.assertEqual(program["pages"], expected_pages)
                self.assertEqual(program["page_rows"], expected_rows)
                await self.page.locator("#pgPages").wait_for(state="visible")
                await self.wait_text("#pgNum", "第 1 / %d 页" % expected_pages)
                await self.page.locator("#materialPages").wait_for(state="visible")
                await self.wait_text("#materialPageLabel", "第 1 / %d 页" % expected_pages)
                await self.wait_enabled("#pgNext")
                await self.wait_enabled("#materialNext")
                # 舞台侧同一套分页规则：跨页累计仍是 12 行，不因视口/页数丢行。
                row_counts = await self.page.evaluate(
                    """() => {
                        const g = KunyuRehearsal.state.graphic.program;
                        const lib = window.KunyuStageSidebar;
                        const pages = lib.paginateBlocks(lib.parseBlocks(g.text),
                            {maxRows: g.page_rows, maxBlocks: 4, maxListItems: g.page_rows});
                        return pages.map(page => page.reduce(
                            (n, block) => n + (block.rows ? block.rows.length : 0), 0));
                    }""")
                self.assertEqual(len(row_counts), expected_pages)
                self.assertEqual(sum(row_counts), 12)
                for page in range(2, expected_pages + 1):
                    await self.page.locator(
                        "#materialNext" if page == 2 else "#pgNext").click()
                    await self.wait_state(
                        lambda s, p=page: (s["graphic"].get("program") or {}).get("page") == p,
                        "long material page %d" % page)
                    await self.wait_text("#pgNum", "第 %d / %d 页" % (page, expected_pages))
                    await self.wait_text("#materialPageLabel", "第 %d / %d 页" % (page, expected_pages))
                self.assertTrue(await self.page.locator("#pgNext").is_disabled())
                self.assertTrue(await self.page.locator("#materialNext").is_disabled())
                self.assertTrue(await self.page.locator("#pgPrev").is_enabled())
                # 翻页不是重新预览：旧预览不能再次 TAKE（避免把页数/定位重置回第 1 页）。
                self.assertTrue(await self.page.locator("#take").is_disabled())
                await self.page.locator("#pgPrev").click()
                await self.wait_state(
                    lambda s: (s["graphic"].get("program") or {}).get("page") == expected_pages - 1,
                    "long material back one page")
                await self.wait_text("#pgNum", "第 %d / %d 页" % (expected_pages - 1, expected_pages))
                await box.locator("button", has_text="撤下资料").click()
                await self.wait_state(lambda s: s["graphic"].get("program") is None,
                                      "long material cleared")
        self.assertEqual(self.errors, [])

    async def test_kb_use_hit_repaints_status_and_monitor(self):
        """E2E-02：`用这段资料` 的命令成功回调必须重绘；input 事件那次 paint 读的是旧 state。"""
        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        found = {"status": "found", "text": "联调验收定在12月12日下午三点。",
                 "excerpt": "联调验收定在12月12日下午三点。",
                 "citation": {"title": "联调验收纪要", "section": "时间"}}
        mode = {"value": "found"}

        async def materials(route):
            if mode["value"] == "fail":
                await route.fulfill(status=500, content_type="application/json",
                                    body='{"code":500,"message":"检索服务故障"}')
            else:
                await route.fulfill(status=200, content_type="application/json",
                                    body=json.dumps({"code": 0, "data": found}, ensure_ascii=False))

        await self.page.route("**/api/show/materials**", materials)
        await self.page.locator('[data-tab="materials"]').click()
        search = self.page.locator(".kb-search").first
        await search.wait_for()
        await search.locator("input").fill("联调验收定在什么时候")
        await search.locator("button", has_text="检索").click()
        await self.wait_text(".kb-search small", "找到")
        await search.locator("button", has_text="用这段资料").click()
        await self.wait_state(
            lambda s: (s["graphic"].get("preview") or {}).get("text") == found["text"], "kb preview")
        await self.wait_text(".text-card > small:last-child", "已在资料预览")
        await self.wait_text("#preview", found["text"])
        # E2E-07：HTTP 500 不能把服务端 message 原样透给操作员。
        mode["value"] = "fail"
        await search.locator("button", has_text="检索").click()
        await self.wait_text(".kb-search small", "资料检索不可用")
        # E2E-08：文字为空时状态提示要盖住上一次“已在资料预览”。
        await self.page.locator(".text-card textarea").fill("")
        await self.wait_text(".text-card > small:last-child", "先填写资料文字")
        self.assertTrue(await self.page.locator(".text-card button", has_text="送入资料预览").is_disabled())
        self.assertEqual(self.errors, [])

    async def test_agenda_tab_opens_embedded_agenda(self):
        """E2E-09：点 rail「会议议程」后主视图是页内运行单，独立议程页不再自动展开。"""
        await self.open_console()
        await self.page.locator('[data-tab="agenda"]').click()
        board = self.page.locator(".director-agenda")
        await board.wait_for(state="visible")
        text = await board.inner_text()
        self.assertIn("正式开场", text)
        # 夹具没有会议服务：不可把「状态未知」误作可开会，也不能冒充能推进。
        link = board.locator('[data-v="hostlink"]')
        await expect(board.locator('[data-v="mode"]')).to_contain_text("会议状态不可用")
        await expect(link).to_be_hidden()
        await expect(board.locator('[data-a="advance"]')).to_be_disabled()
        # 当前端再次读到明确的会前状态，入口才应指向主持页。
        async def idle(route):
            await route.fulfill(json={"code": 0, "data": {"brain": {"state": "idle"}}})
        await self.page.route("**/api/host/status", idle)
        await self.open_console()
        await self.page.locator('[data-tab="agenda"]').click()
        await expect(board.locator('[data-v="mode"]')).to_contain_text("会议未开始")
        await expect(link).to_be_visible()
        self.assertEqual((await link.evaluate("a=>new URL(a.href).pathname")), "/host.html")
        advance = board.locator('[data-a="advance"]')
        await expect(advance).to_be_disabled()
        await expect(advance).to_be_hidden()
        self.assertIn("会议议程", await self.page.locator("#list h2").inner_text())
        # 独立议程工作区保留为显式入口（折叠），不重复展开同一份议程。
        self.assertFalse(await self.page.evaluate("document.querySelector('#meetingAgenda').open"))

    async def test_audit_marks_degraded_command_unconfirmed(self):
        """E2E-10：服务端 status=ok + degraded=true 不能标 ✓ 已完成。"""
        await self.open_console()
        await self.take_lease()
        await self.page.locator('[data-output="录制"]').click()
        await self.page.locator('[data-open="check"]').click()
        await self.wait_text("#diagView", "开始录制 · 未确认")
        mark = self.page.locator("#diagView .diag-log li").first.locator(".mark")
        self.assertEqual(await mark.inner_text(), "!")

    async def test_avatar_library_failure_updates_profile_hint(self):
        """E2E-11：形象库失败时 hint 不能停在「正在读取形象…」。"""
        await self.open_console()
        await self.take_lease()

        async def missing_avatars(route):
            await route.fulfill(status=404, content_type="application/json",
                                body='{"code":404,"message":"not found"}')

        await self.page.route("**/api/avatar", missing_avatars)
        await self.page.locator('[data-tab="agenda"]').click()
        await self.page.locator('[data-source="avatar"]').click()
        await self.wait_text("#avatarProfileHint", "没读到形象库")
        hint = await self.page.locator("#avatarProfileHint").inner_text()
        self.assertNotIn("正在读取形象", hint)
        self.assertNotIn("8010", hint)
        self.assertIn("重新加载形象", hint)

    async def test_main_take_also_takes_screen_material(self):
        """待播里的屏幕资料也算待播：主面板「确认上屏」必须把它一起上屏。

        回归：待播只有资料、场景仍是 avatar_live 时，旧的「确认上屏」只发
        take（节目场景换成同一个数字人画面），graphic.program 始终为空，
        大屏看起来就是“点了上屏但没上屏”。
        """
        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        await self.page.locator('[data-tab="materials"]').click()
        box = self.page.locator(".text-card").first
        await box.wait_for()
        await box.locator("textarea").fill("联调验收定在周三")
        await box.locator("button", has_text="送入资料预览").click()
        await self.wait_state(
            lambda s: (s["graphic"].get("preview") or {}).get("text") == "联调验收定在周三",
            "graphic preview")
        # 只点主面板的「确认上屏」，不用资料卡里的「资料上屏」。
        await self.page.locator("#take").click()
        await self.wait_state(
            lambda s: (s["graphic"].get("program") or {}).get("text") == "联调验收定在周三",
            "graphic program via main take")
        await self.wait_push(
            lambda p: (p["graphic"].get("program") or {}).get("text") == "联调验收定在周三",
            "graphic take")
        self.assertEqual(self.errors, [])

    async def test_say_without_stage_or_meeting_explains_how_to_start(self):
        await self.open_console()
        await self.take_lease()
        sent = []
        self.page.on("request", lambda req: sent.append(req.url) if req.method == "POST" and
                     req.url.endswith(("/api/show/command", "/api/show/stage-audio", "/api/host/speak")) else None)
        await self.page.locator("#speech").fill("联调验收定在周三。")
        await self.page.locator("#say").click()
        toast = await self.wait_text("#message", "打开大屏")
        self.assertIn("本次未发送", toast)
        self.assertNotIn("host is not running", toast)
        self.assertNotIn("host.html", toast)
        self.assertEqual(await self.page.locator("#speech").input_value(), "联调验收定在周三。")
        self.assertEqual(await self.page.locator("#rbStageOpen").get_attribute("href"), "./index.html")
        self.assertEqual(sent, [])
        self.assertEqual(self.errors, [])

    async def test_deck_preview_take_page_back_off(self):
        await self.start_stage()
        deck = {"id": self.deck_id, "title": "季度汇报", "pages": 2,
                "cueId": "demo-1", "cueTitle": "领导致辞", "speaker": "张三"}
        # iframe 是 sandbox 无源，init 脚本在子帧里读 sessionStorage 会抛错。
        await self.context.add_init_script(
            "try{sessionStorage.setItem('kunyu.presentation-library.v1', %s)}catch(e){}"
            % json.dumps(json.dumps([deck])))
        await self.open_console()
        await self.take_lease()
        await self.page.locator('[data-tab="materials"]').click()
        await self.page.locator(".deck-file").first.click()
        await self.wait_enabled("#apply")
        await self.page.locator("#apply").click()
        await self.wait_state(lambda s: (s["graphic"].get("preview") or {}).get("kind") == "deck",
                              "deck preview")
        await self.page.locator(".deck-card button", has_text="文稿上屏").click()
        await self.wait_state(lambda s: (s["graphic"].get("program") or {}).get("kind") == "deck",
                              "deck program")
        await self.page.locator(".deck-card button", has_text="下一页").click()
        await self.wait_state(lambda s: (s["graphic"].get("program") or {}).get("page") == 2,
                              "deck page 2")
        await self.page.locator(".deck-card button", has_text="回切上份").click()
        await self.page.locator(".deck-card button", has_text="撤下文稿").click()
        await self.wait_state(lambda s: s["graphic"].get("program") is None, "deck cleared")
        self.assertEqual(self.errors, [])

    async def test_materials_hub_groups_by_cue_and_relinks(self):
        """「资料」把本场文稿挂到节目单环节：分组、过滤、改归属。"""
        await self.start_stage()
        deck = {"id": self.deck_id, "title": "季度回顾", "pages": 2,
                "cueId": "demo-1", "cueTitle": "领导致辞", "speaker": "张三"}
        await self.context.add_init_script(
            "try{sessionStorage.setItem('kunyu.presentation-library.v1', %s)}catch(e){}"
            % json.dumps(json.dumps([deck])))
        await self.open_console()
        await self.take_lease()
        await self.page.locator('[data-tab="materials"]').click()
        await self.page.locator(".doc-summary").wait_for()
        self.assertEqual(await self.page.locator("#list h2").inner_text(), "资料和文档")
        summary = await self.page.locator(".doc-summary").inner_text()
        self.assertIn("1 份文档", summary)
        self.assertIn("1 个环节已关联", summary)

        groups = self.page.locator(".doc-group")
        self.assertIn("领导致辞", await groups.nth(1).locator("h3").inner_text())
        self.assertEqual(await groups.nth(1).locator(".deck-file").count(), 1)
        self.assertEqual(await groups.nth(2).locator(".deck-file").count(), 0)

        # 过滤只保留命中项，并给出无匹配提示；清空后恢复。
        await self.page.locator(".doc-filter").fill("季度")
        self.assertTrue(await groups.nth(0).is_hidden())
        self.assertTrue(await self.page.locator(".doc-filter-empty").is_hidden())
        await self.page.locator(".doc-filter").fill("不存在")
        await self.page.locator(".doc-filter-empty").wait_for(state="visible")
        await self.page.locator(".doc-filter").fill("")
        self.assertFalse(await groups.nth(1).is_hidden())

        # 改归属：从「领导致辞」挪到「年度战略发布」，并写回会话文档库。
        await groups.nth(1).locator(".deck-relink").select_option("demo-2")
        self.assertEqual(await groups.nth(1).locator(".deck-file").count(), 0)
        self.assertEqual(await groups.nth(2).locator(".deck-file").count(), 1)
        stored = await self.page.evaluate(
            "JSON.parse(sessionStorage.getItem('kunyu.presentation-library.v1'))")
        self.assertEqual(stored[0]["cueId"], "demo-2")
        self.assertEqual(stored[0]["cueTitle"], "年度战略发布")
        self.assertEqual(self.errors, [])

    async def test_screen_type_deck_takes_air_and_pages_from_console(self):
        """画面类型选「演示文稿」：按环节选页 → 待播 → 确认上屏 → 播出条翻页。"""
        await self.start_stage()
        deck = {"id": self.deck_id, "title": "年度战略发布", "pages": 2,
                "cueId": "demo-1", "cueTitle": "领导致辞", "speaker": "张三"}
        await self.context.add_init_script(
            "try{sessionStorage.setItem('kunyu.presentation-library.v1', %s)}catch(e){}"
            % json.dumps(json.dumps([deck])))
        await self.open_console()
        await self.take_lease()
        # 从折叠的画面设置里选 PPT。
        await self.page.locator("#cuePictureSettings:not([open]) summary").click()
        await self.page.locator("#kind").select_option("deck")
        await self.page.locator(".deck-card .deck-file").first.click()
        await self.wait_enabled("#apply")
        await self.page.locator("#apply").click()
        await self.wait_state(lambda s: (s["graphic"].get("preview") or {}).get("kind") == "deck",
                              "deck preview")
        # 确认上屏：待播是 PPT 时走 graphic_take，大屏按 graphic.program 显示同一页。
        await self.page.locator("#take").click()
        await self.wait_state(lambda s: (s["graphic"].get("program") or {}).get("kind") == "deck",
                              "deck program")
        # 确认上屏走 graphic_take：节目场景仍是数字人直播，PPT 只叠在图形层。
        self.assertEqual((await self.state())["program"]["scene"], "avatar_live")
        await self.page.locator("#pgPages").wait_for(state="visible")
        await self.wait_text("#pgNum", "1 / 2")
        # 后台翻页：播出条按钮直接改 program page，观众大屏跟随。
        await self.page.locator("#pgNext").click()
        await self.wait_state(lambda s: (s["graphic"].get("program") or {}).get("page") == 2,
                              "deck page 2")
        await self.wait_text("#pgNum", "2 / 2")
        await self.page.locator("#pgPrev").click()
        await self.wait_state(lambda s: (s["graphic"].get("program") or {}).get("page") == 1,
                              "deck page 1")
        await self.wait_text("#pgNum", "1 / 2")
        self.assertEqual(self.errors, [])

    async def test_say_on_full_deck_uses_independent_stage_audio(self):
        """整屏 PPT/资料盖住数字人时，播报走舞台独立音轨。

        数字人不在画面上时，say_text 的声音只随数字人媒体流的音轨出；舞台页被
        遮挡/后台时媒体会周期性重建，重建瞬间 #audio 没有音源，现场就会“已发送
        但没声”。独立音轨不依赖数字人会话，舞台在线就能播。
        """
        import io
        import wave
        from unittest.mock import AsyncMock, patch

        from server import programme_routes

        out = io.BytesIO()
        with wave.open(out, "wb") as w:
            w.setparams((1, 2, 16000, 0, "NONE", "none"))
            w.writeframes(b"\x05\x01" * 800)
        wav_bytes = out.getvalue()

        await self.start_stage()
        deck = {"id": self.deck_id, "title": "年度战略发布", "pages": 2,
                "cueId": "demo-1", "cueTitle": "领导致辞", "speaker": "张三"}
        await self.context.add_init_script(
            "try{sessionStorage.setItem('kunyu.presentation-library.v1', %s)}catch(e){}"
            % json.dumps(json.dumps([deck])))
        await self.open_console()
        await self.take_lease()
        await self.page.locator("#cuePictureSettings:not([open]) summary").click()
        await self.page.locator("#kind").select_option("deck")
        await self.page.locator(".deck-card .deck-file").first.click()
        await self.wait_enabled("#apply")
        await self.page.locator("#apply").click()
        await self.wait_state(lambda s: (s["graphic"].get("preview") or {}).get("kind") == "deck",
                              "deck preview")
        await self.page.locator("#take").click()
        await self.wait_state(lambda s: (s["graphic"].get("program") or {}).get("layout") == "full",
                              "deck program full")
        # 客户端状态比服务器轮询晚一拍：等页面自己也看到“整屏资料”再点播报。
        await self.wait_client_value(
            "KunyuRehearsal.state?.graphic?.program?.layout||''", "full",
            "client deck full")
        await self.page.locator(".da-editor #speech").wait_for()
        await self.page.locator("#speech").fill("联调验收定在周三。")
        with patch.object(programme_routes, "_synth_wav",
                          new=AsyncMock(return_value=(wav_bytes, "a.wav", "audio/wav"))):
            await self.page.locator("#say").click()
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 8
            while not any(c["action"] == "stage_audio_play" for c in self.commands):
                if loop.time() > deadline:
                    self.fail("整屏 PPT 上的播报没有走舞台独立音轨；toast=%r commands=%r"
                              % (await self.page.locator("#message").inner_text(),
                                 [c["action"] for c in self.commands]))
                await asyncio.sleep(0.05)
            await self.wait_text("#message", "舞台独立音轨")
        self.assertFalse(any(c["action"] == "say_text" for c in self.commands))
        self.assertEqual(self.errors, [])

    async def test_voice_reminder_dialog_end_to_end(self):
        """语音提醒弹窗：开→填→向大屏播音→停止，全程走真实 Show Control 协议。"""
        import io
        import wave
        from unittest.mock import AsyncMock, patch

        from server import programme_routes

        out = io.BytesIO()
        with wave.open(out, "wb") as w:
            w.setparams((1, 2, 16000, 0, "NONE", "none"))
            w.writeframes(b"\x05\x01" * 800)
        wav_bytes = out.getvalue()

        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        dialog = self.page.locator("#stageAudioDialog")
        await self.page.locator("#stageAudioNotice").click()
        await dialog.wait_for(state="visible")
        # 已接管、舞台在线：空内容时发送按钮必须禁用，提示行不报错。
        await expect(self.page.locator("#stageAudioSend")).to_be_disabled()
        await self.page.locator("#stageAudioPreset").click()
        await expect(self.page.locator("#stageAudioText")).to_have_value("还剩两分钟，请留意时间。")
        await expect(self.page.locator("#stageAudioCount")).to_contain_text("/ 320")
        await expect(self.page.locator("#stageAudioSend")).to_be_enabled()
        with patch.object(programme_routes, "_synth_wav",
                          new=AsyncMock(return_value=(wav_bytes, "a.wav", "audio/wav"))):
            await self.page.locator("#stageAudioSend").click()
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 8
            while not any(c["action"] == "stage_audio_play" for c in self.commands):
                if loop.time() > deadline:
                    self.fail("语音提醒没有下发 stage_audio_play；status=%r"
                              % (await self.page.locator("#stageAudioStatus").inner_text()))
                await asyncio.sleep(0.05)
            await self.wait_text("#stageAudioStatus", "大屏已开始播音")
            play = next(c for c in self.commands if c["action"] == "stage_audio_play")
            self.assertEqual(play["args"].get("text"), "还剩两分钟，请留意时间。")
        # 停止提醒：下发 stage_audio_stop，弹窗回报已停止。
        await self.page.locator("#stageAudioStop").click()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 8
        while not any(c["action"] == "stage_audio_stop" for c in self.commands):
            if loop.time() > deadline:
                self.fail("停止提醒没有下发 stage_audio_stop；status=%r"
                          % (await self.page.locator("#stageAudioStatus").inner_text()))
            await asyncio.sleep(0.05)
        await self.wait_text("#stageAudioStatus", "已停止语音提醒")
        # 全程没有借数字人会话播报，也没有清空/切换节目画面。
        self.assertEqual(self.avatar.spoken, [])
        self.assertFalse(any(c["action"] == "say_text" for c in self.commands))
        self.assertEqual(self.errors, [])

    async def test_voice_reminder_text_counts_unicode_code_points(self):
        """#918: 320 字按 Unicode 码点计数/截断；emoji 不再按 UTF-16 双倍计数。"""
        import io
        import wave
        from unittest.mock import AsyncMock, patch

        from server import programme_routes

        out = io.BytesIO()
        with wave.open(out, "wb") as w:
            w.setparams((1, 2, 16000, 0, "NONE", "none"))
            w.writeframes(b"\x05\x01" * 800)
        wav_bytes = out.getvalue()

        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        await self.page.locator("#stageAudioNotice").click()
        dialog = self.page.locator("#stageAudioDialog")
        await dialog.wait_for(state="visible")
        ta = self.page.locator("#stageAudioText")
        count = self.page.locator("#stageAudioCount")
        self.assertIsNone(await ta.get_attribute("maxlength"))

        async def snapshot():
            return await ta.evaluate("""t => {
              let well = null; try { well = t.value.isWellFormed(); } catch (_) {}
              return {len: t.value.length, cp: [...t.value].length, well};
            }""")

        # 161 个 emoji 必须完整保留并显示 161 / 320（旧实现会截成 160 个、显示 320 / 320）。
        await ta.click()
        await self.page.keyboard.press("Control+a")
        await self.page.keyboard.insert_text("😀" * 161)
        await expect(ta).to_have_value("😀" * 161)
        await expect(count).to_have_text("161 / 320")
        self.assertEqual((await snapshot())["cp"], 161)
        await expect(self.page.locator("#stageAudioSend")).to_be_enabled()

        # 320 个 emoji 可发送；后端 320 码点上限接受，舞台字幕拿到完整原文。
        with patch.object(programme_routes, "_synth_wav",
                          new=AsyncMock(return_value=(wav_bytes, "a.wav", "audio/wav"))):
            await ta.fill("😀" * 320)
            await expect(ta).to_have_value("😀" * 320)
            await expect(count).to_have_text("320 / 320")
            await self.page.locator("#stageAudioSend").click()
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 8
            while not any(c["action"] == "stage_audio_play" for c in self.commands):
                if loop.time() > deadline:
                    self.fail("320 个 emoji 提醒没有下发 stage_audio_play；status=%r"
                              % (await self.page.locator("#stageAudioStatus").inner_text()))
                await asyncio.sleep(0.05)
            await self.wait_text("#stageAudioStatus", "大屏已开始播音")
            play = next(c for c in self.commands if c["action"] == "stage_audio_play")
            self.assertEqual(play["args"].get("text"), "😀" * 320)
        await self.page.locator("#stageAudioStop").click()
        deadline = loop.time() + 8
        while not any(c["action"] == "stage_audio_stop" for c in self.commands):
            if loop.time() > deadline:
                self.fail("停止提醒没有下发 stage_audio_stop；status=%r"
                          % (await self.page.locator("#stageAudioStatus").inner_text()))
            await asyncio.sleep(0.05)
        await self.wait_text("#stageAudioStatus", "已停止语音提醒")

        # 321 个 emoji 被一致限制在 320 码点，且不拆开代理对。
        await ta.fill("😀" * 321)
        await expect(ta).to_have_value("😀" * 320)
        await expect(count).to_have_text("320 / 320")
        snap = await snapshot()
        self.assertEqual((snap["cp"], snap["len"], snap["well"]), (320, 640, True))
        await ta.click()
        await self.page.keyboard.press("Control+End")
        await self.page.keyboard.insert_text("😀")
        await expect(ta).to_have_value("😀" * 320)
        await expect(count).to_have_text("320 / 320")

        # 纯中文 320 / 321 与旧行为一致。
        await ta.fill("字" * 320)
        await expect(ta).to_have_value("字" * 320)
        await expect(count).to_have_text("320 / 320")
        await ta.click()
        await self.page.keyboard.press("Control+End")
        await self.page.keyboard.insert_text("多")
        await expect(ta).to_have_value("字" * 320)
        await expect(count).to_have_text("320 / 320")

        # 混合 emoji/中文：320 码点（480 UTF-16 单元）可用；322 码点安全截到 320。
        await ta.fill("😀中" * 160)
        await expect(ta).to_have_value("😀中" * 160)
        await expect(count).to_have_text("320 / 320")
        await ta.fill("😀中" * 161)
        await expect(ta).to_have_value("😀中" * 160)
        await expect(count).to_have_text("320 / 320")
        snap = await snapshot()
        self.assertEqual((snap["cp"], snap["len"], snap["well"]), (320, 480, True))
        self.assertEqual(self.errors, [])

    async def test_voice_reminder_quick_wav_cancels_warming_without_409(self):
        """#869：弹窗预热在途时改发 WAV，必须取消预热且不产生 409/控制台错误。"""
        import io
        import os
        import tempfile
        import wave
        from unittest.mock import patch

        from server import programme_routes, programme_state

        out = io.BytesIO()
        with wave.open(out, "wb") as w:
            w.setparams((1, 2, 16000, 0, "NONE", "none"))
            w.writeframes(b"\x05\x01" * 1600)
        wav_bytes = out.getvalue()
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        env = patch.dict(os.environ, {"TTS_SERVER": "http://127.0.0.1:1",
                                     "KUNYU_PROGRAMME_PATH": root.name + "/programme.json"})
        env.start()
        self.addCleanup(env.stop)
        programme_state.save("A", "fixture")

        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        preset_statuses, console_errors = [], []
        self.page.on("response", lambda r: preset_statuses.append(r.status)
                     if r.url.endswith("/api/show/stage-audio/preset") else None)
        self.page.on("console", lambda m: console_errors.append(m.text)
                     if m.type == "error" and "409" in m.text else None)
        entered = asyncio.Event()

        async def slow_synth(*args, **kwargs):
            entered.set()
            await asyncio.sleep(30)
            return wav_bytes, "a.wav", "audio/wav"

        with patch.object(programme_routes, "_synth_wav", new=slow_synth):
            await self.page.locator("#stageAudioNotice").click()
            await self.page.locator("#stageAudioDialog").wait_for(state="visible")
            await asyncio.wait_for(entered.wait(), 5)
            await self.page.locator("#stageAudioFile").set_input_files(
                files=[{"name": "reminder.wav", "mimeType": "audio/wav", "buffer": wav_bytes}])
            await self.page.locator("#stageAudioSend").click()
            await self.wait_text("#stageAudioStatus", "大屏已开始播音")
            play = next(c for c in self.commands if c["action"] == "stage_audio_play")
            self.assertNotIn("text", play["args"])
            # 播放期间状态刷新不得再次触发后台预热。
            for _ in range(3):
                await self.page.evaluate("window.__kunyuNoticeSync?.()")
            await self.page.locator("#stageAudioStop").click()
            await self.wait_text("#stageAudioStatus", "已停止语音提醒")
        self.assertNotIn(409, preset_statuses)
        self.assertEqual(console_errors, [])
        self.assertEqual(self.errors, [])

    async def test_preflight_and_meeting_cards_on_tools_page(self):
        await self.start_stage()
        await self.open_console()
        await self.page.locator('[data-open="check"]').click()
        await self.wait_text("#diagView", "上线预检")
        await self.wait_text("#diagView", "舞台页在线")
        await self.wait_text("#diagView", "打开会议主持")
        await self.wait_text("#diagView", "会议纪要")
        await self.wait_text("#diagView", "操作速查")
        await self.wait_text("#diagView", "呈现基线")
        self.assertEqual(self.errors, [])

    async def test_preflight_checklist_actions_retry_copy_and_narrow_layout(self):
        """#329：每项失败都能点开真实面板；全部重试保留上次结果并高亮变化项。"""
        from server.show_routes import SHOW_STATE
        await self.start_stage()
        await self.open_console()
        await self.page.locator('[data-open="check"]').click()
        await self.wait_text("#diagView", "上线预检")
        checks = self.page.locator(".diag-checks li")
        await expect(checks).to_have_count(8)
        avatar = self.page.locator('.diag-checks li[data-check="avatar"]')
        await expect(avatar).to_contain_text("（必需）")
        avatar_act = avatar.locator(".preflight-act")
        await expect(avatar_act).to_have_count(1)
        self.assertEqual(await avatar_act.get_attribute("href"),
                         "/console.html?panel=avatar&host_library=1")
        meeting = self.page.locator('.diag-checks li[data-check="meeting"]')
        self.assertEqual(await meeting.locator(".preflight-act").get_attribute("href"),
                         "/host.html")
        kb = self.page.locator('.diag-checks li[data-check="kb"]')
        self.assertEqual(await kb.locator(".preflight-act").get_attribute("href"),
                         "/console.html?panel=materials")
        # 通过项（舞台页在线）不显示修复动作。
        stage = self.page.locator('.diag-checks li[data-check="stage"]')
        await expect(stage).to_have_attribute("data-tone", "ok")
        await expect(stage.locator(".preflight-act")).to_have_count(0)
        # 舞台补报首帧后重试：2 秒内刷新并高亮变化行，保留上次结果。
        self.server.app[SHOW_STATE].update_stage_status({"sessionid": "sid-rehearsal",
            "conn": "connected", "video": {"presented": True, "width": 1080,
            "height": 1920, "decoded_frames": 3, "last_frame_age_ms": 20,
            "stalled": False}})
        retry = self.page.locator(".preflight-tools button", has_text="全部重试")
        started = asyncio.get_running_loop().time()
        await retry.click()
        await expect(avatar).to_have_class(re.compile("preflight-changed"))
        self.assertLess(asyncio.get_running_loop().time() - started, 2.0)
        self.assertIn("上次：✕", await avatar.get_attribute("title"))
        # 复制诊断清单：Markdown 含时间、逐项状态与说明。
        await self.page.evaluate("""Object.defineProperty(navigator,'clipboard',{
            value:{writeText:async text => {window.report = text}},configurable:true});""")
        await self.page.locator(".preflight-tools button", has_text="复制诊断清单").click()
        report = await self.page.evaluate("window.report")
        self.assertIn("## 上线预检", report)
        self.assertIn("- 时间：", report)
        self.assertIn("数字人画面（必需）", report)
        self.assertIn("尚未收到舞台缩略图", report)
        # 375 宽：预检卡不横向溢出，动作按钮不小于 32×32。
        await self.page.set_viewport_size({"width": 375, "height": 800})
        await self.page.wait_for_timeout(200)
        card = await self.page.locator(".diag-checks").evaluate_handle(
            "el => el.closest('.diag-card')")
        overflow = await card.evaluate("el => el.scrollWidth > el.clientWidth + 1")
        self.assertFalse(overflow)
        for action in await self.page.locator(".diag-checks .preflight-act").all():
            box = await action.bounding_box()
            self.assertGreaterEqual(box["width"], 32)
            self.assertGreaterEqual(box["height"], 32)
        self.assertEqual(self.errors, [])

    async def test_kickoff_agenda_is_imported(self):
        await self.start_stage()
        await self.open_console()
        # 默认节目单已是 kickoff 模板；这里用一条自定义环节验证「交接的运行单」能原样载入。
        plan = await self.page.evaluate("""() => {
            const base = KunyuKickoffCore.defaultProgramme.cues[0];
            return KunyuKickoffCore.exportPlan([{...base, id: 'cue-import', title: '主持人开场',
                minutes: 3, kind: 'fixed', content: '导入的运行单。'}]);
        }""")
        await self.page.evaluate("v => sessionStorage.setItem('kunyu.console.agenda', v)", plan)
        await self.page.evaluate("sessionStorage.removeItem('kunyu.demo.workspace')")
        await self.page.reload()
        await self.wait_text("#list", "主持人开场")
        self.assertEqual(self.errors, [])

    async def test_alt_shortcuts_take_and_back(self):
        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        await self.page.locator('[data-source="guest"]').click()
        await self.page.locator('.guest-form input').first.fill('快捷键嘉宾')
        await self.page.wait_for_timeout(300)
        await self.page.locator('#apply').click()
        await self.wait_state(lambda s: s["preview"]["data"].get("name") == "快捷键嘉宾", "preview")
        await self.wait_client_value("KunyuRehearsal.state?.preview?.data?.name", "快捷键嘉宾",
                                     "client preview")
        await self.wait_enabled("#take")
        await self.page.keyboard.press("Alt+t")
        await self.wait_state(lambda s: s["program"]["data"].get("name") == "快捷键嘉宾", "take shortcut")
        await self.wait_enabled("#back")
        await self.page.keyboard.press("Alt+b")
        await self.wait_state(lambda s: s["program"]["data"].get("name") != "快捷键嘉宾", "back shortcut")
        self.assertEqual(self.errors, [])

    async def test_actor_name_setting_is_used(self):
        await self.start_stage()
        await self.open_console()
        await self.page.locator('[data-open="check"]').click()
        await self.page.wait_for_timeout(2000)
        await self.page.get_by_label("编导名称").fill("验收编导甲")
        await self.page.locator("#diagView button", has_text="保存并重载").click()
        await self.page.wait_for_timeout(2500)
        await self.dismiss_takeover_prompt()
        await self.page.locator('#rbAcquire').click()
        await self.wait_text("#rbLease", "已接管")
        audit = (await (await self.page.request.get(self.base + "/api/show/audit?limit=3")).json())["data"]["items"]
        self.assertEqual(audit[0]["actor"], "验收编导甲")

    async def test_materials_search_card(self):
        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        await self.page.locator('[data-tab="materials"]').click()
        search = self.page.locator(".kb-search").first
        await search.wait_for()
        await search.locator("input").fill("联调验收定在什么时候")
        await search.locator("button", has_text="检索").click()
        await self.page.wait_for_timeout(1500)
        self.assertNotEqual("", (await search.locator("small").inner_text()).strip())
        self.assertEqual(self.errors, [])

    async def test_caption_scope_select_writes_mode(self):
        await self.start_stage()
        await self.open_console()
        await self.take_lease()
        await self.page.locator('[data-open="check"]').click()
        await self.page.wait_for_timeout(2000)
        select = self.page.get_by_label("字幕范围")
        await select.select_option("host_only")
        await self.wait_state(lambda s: s["captions"]["mode"] == "host_only", "caption mode")
        self.assertEqual(self.errors, [])

    async def test_lease_held_by_other_actor_keeps_console_read_only(self):
        await self.start_stage()
        await self.open_console()
        resp = await self.http.post(self.base + "/api/show/command", json={
            "command_id": "other-lease", "actor": "someone-else",
            "action": "lease_acquire", "args": {"ttl_sec": 60},
        })
        self.assertEqual(resp.status, 200)
        await self.page.locator("#rbAcquire").click()
        await self.wait_text("#rbLease", "别人在控制")
        self.assertTrue(await self.page.locator("#take").is_disabled())
        # 交接按钮回来：确认后能拿到控制权。
        self.assertEqual(await self.page.locator("#rbAcquire").inner_text(), "交接控制")
        await self.page.locator("#rbAcquire").click()
        await self.wait_text("#rbLease", "已接管")
        self.assertEqual((await self.state())["program"]["scene"], "avatar_live")

    async def test_meeting_session_403_backoff_and_one_dismissible_prompt(self):
        await self.start_stage()
        denied = {"n": 0}
        granted = {"n": 0}

        def on_response(resp):
            if "/api/show/meeting-session" not in resp.url:
                return
            if resp.status == 403:
                denied["n"] += 1
            elif resp.status == 200:
                granted["n"] += 1

        self.page.on("response", on_response)
        # 当前内网无令牌部署允许 GET；显式模拟旧网关的 director_auth_required，
        # 仍由真实页面执行请求、退避、提示与后补令牌恢复。
        async def deny(route):
            await route.fulfill(status=403, json={"code": "director_auth_required"})
        await self.page.route("**/api/show/meeting-session*", deny)
        await self.page.goto(self.base + "/console-next.html?rehearsal=1&remote=1")
        if await self.page.locator("#directorConsentSkip").is_visible():
            await self.page.locator("#directorConsentSkip").click()
        await self.wait_text("#rbLease", "未接管")
        notice = self.page.locator("#rehearsalAuthNotice")
        await notice.wait_for(state="visible")
        self.assertIn("编导令牌", await notice.inner_text())
        self.assertIs(await self.page.evaluate("KunyuRehearsal.authRequired"), True)
        # 再等过一个 6s 轮询窗：真请求仍是 1 次，其余被本地暂停吞掉。
        await self.page.wait_for_timeout(6500)
        self.assertEqual(denied["n"], 1)
        # 提示可关闭；同一轮 403 期间不再复发。
        await self.page.locator("#rehearsalAuthNotice button").click()
        self.assertTrue(await notice.is_hidden())

        # 令牌后补（另一标签页写 localStorage）：立即恢复读取，提示收起。
        async def allow(route):
            if await route.request.header_value("X-Control-Token") != "testtok":
                return await deny(route)
            await route.fulfill(status=200, json={"code": 0, "data": None})
        await self.page.route("**/api/show/meeting-session*", allow)
        await self.page.evaluate("""() => {
            localStorage.setItem('kunyu_control_token_v1', 'testtok');
            window.dispatchEvent(new StorageEvent('storage',
                {key: 'kunyu_control_token_v1', newValue: 'testtok'}));
        }""")
        await self.page.wait_for_timeout(300)
        self.assertIs(await self.page.evaluate("KunyuRehearsal.authRequired"), False)
        self.assertTrue(await notice.is_hidden())
        await self.page.evaluate("KunyuRehearsal.getMeetingSession()")
        self.assertGreaterEqual(granted["n"], 1)
        self.assertEqual(self.errors, [])

    async def test_unlinked_materials_deck_stages_as_temporary_insert_and_takes_once(self):
        """未关联环节的文稿：临时绑定当前确认的播出环节，不改资料归属，可上屏。"""
        session = "issue877-session"
        linked_id = "b" * 32
        self.add_deck_folder(linked_id, "已关联文稿")
        library = [
            {"id": self.deck_id, "title": "未关联文稿", "pages": 2, "speaker": "张三"},
            {"id": linked_id, "title": "已关联文稿", "pages": 2, "cueId": "cue-4",
             "cueTitle": "业务重点分享", "speaker": "李四", "rundownId": session},
        ]
        await self.context.add_init_script(
            "try{sessionStorage.setItem('kunyu.presentation-library.v1', %s)}catch(e){}"
            % json.dumps(json.dumps(library)))
        await self.start_stage()
        await self.open_session_console(session)
        await self.take_lease()
        await self.bind_program_cue(session, "cue-3")

        writes = []

        def on_request(req):
            if req.method == "POST" and req.url.endswith("/api/show/command"):
                try:
                    body = req.post_data_json
                except Exception:  # noqa: BLE001
                    body = None
                writes.append(body.get("action") if isinstance(body, dict) else None)
        self.page.on("request", on_request)

        await self.page.locator('[data-tab="materials"]').click()
        await self.page.locator(".doc-summary").wait_for()
        other = self.page.locator(".doc-group").filter(has_text="其他文档")
        await other.locator(".deck-file").first.click()
        await self.wait_enabled("#apply")
        await self.page.locator("#apply").click()
        await self.wait_state(lambda s: (s["graphic"].get("preview") or {}).get("kind") == "deck"
                              and (s["graphic"].get("preview") or {}).get("cue_id") == "cue-3",
                              "unlinked deck temp preview")
        snap = await self.state()
        preview = snap["graphic"]["preview"]
        self.assertEqual(preview["id"], self.deck_id)
        self.assertEqual(preview["rundown_id"], session)
        self.assertEqual(preview["cue_id"], "cue-3")
        self.assertTrue(preview.get("temporary_cue"))
        # Preview must not disturb Program or the program's confirmed cue.
        self.assertIsNone(snap["graphic"]["program"])
        self.assertEqual(snap["program"]["scene"], "avatar_live")
        self.assertEqual(snap["program"]["data"], {"rundown_id": session, "cue_id": "cue-3"})
        await self.wait_text("#apply", "已在待播")
        self.assertTrue(await self.page.locator("#apply").is_disabled())

        # Deck sheet TAKE: one graphic_take, program scene/binding untouched.
        deck_take = self.page.locator(".deck-card button", has_text="文稿上屏")
        await deck_take.wait_for()
        self.assertFalse(await deck_take.is_disabled())
        await deck_take.click()
        await self.wait_state(lambda s: (s["graphic"].get("program") or {}).get("id") == self.deck_id,
                              "unlinked deck program")
        snap = await self.state()
        self.assertEqual(snap["graphic"]["program"]["page"], 1)
        self.assertEqual(snap["graphic"]["program"]["cue_id"], "cue-3")
        self.assertTrue(snap["graphic"]["program"].get("temporary_cue"))
        self.assertEqual(snap["program"]["scene"], "avatar_live")
        self.assertEqual(snap["program"]["data"], {"rundown_id": session, "cue_id": "cue-3"})
        self.assertEqual(writes.count("graphic_take"), 1)

        # Page 2 through the deck sheet: still one graphic_take per click, no scene switch.
        picker = self.page.locator('#ops select[aria-label="预览页码"]')
        await picker.select_option("2")
        await self.wait_enabled("#apply")
        await self.page.locator("#apply").click()
        await self.wait_state(lambda s: (s["graphic"].get("preview") or {}).get("page") == 2,
                              "unlinked deck page 2 preview")
        await self.wait_enabled(".deck-card button:has-text(\"文稿上屏\")")
        await self.page.locator(".deck-card button", has_text="文稿上屏").click()
        await self.wait_state(lambda s: (s["graphic"].get("program") or {}).get("page") == 2,
                              "unlinked deck page 2 program")
        self.assertEqual(writes.count("graphic_take"), 2)
        snap = await self.state()
        self.assertEqual(snap["program"]["scene"], "avatar_live")
        self.assertEqual(snap["program"]["data"], {"rundown_id": session, "cue_id": "cue-3"})
        # Temporary binding never rewrites the document's own cue ownership.
        stored = await self.page.evaluate(
            "JSON.parse(sessionStorage.getItem('kunyu.presentation-library.v1'))")
        unlinked = next(d for d in stored if d["id"] == self.deck_id)
        self.assertNotIn("cueId", unlinked)

        # A genuinely linked document keeps its own cue-4 binding on preview/take.
        linked = self.page.locator(".doc-group").filter(has_text="业务重点分享")
        await linked.locator(".deck-file").first.click()
        await self.wait_enabled("#apply")
        await self.page.locator("#apply").click()
        await self.wait_state(lambda s: (s["graphic"].get("preview") or {}).get("id") == linked_id
                              and (s["graphic"].get("preview") or {}).get("cue_id") == "cue-4",
                              "linked deck preview")
        await self.wait_enabled("#take")
        await self.page.locator("#take").click()
        await self.wait_state(lambda s: (s["graphic"].get("program") or {}).get("id") == linked_id,
                              "linked deck program")
        snap = await self.state()
        self.assertEqual(snap["graphic"]["program"]["cue_id"], "cue-4")
        self.assertNotIn("temporary_cue", snap["graphic"]["program"])
        self.assertEqual(snap["program"]["data"], {"rundown_id": session, "cue_id": "cue-3"})
        self.assertEqual(writes.count("graphic_take"), 3)
        self.assertEqual(self.errors, [])

    async def test_unlinked_deck_without_confirmed_cue_prompts_to_link_first(self):
        """没有已确认的播出环节时，未关联文稿禁用上屏并明确要求先选归属环节。"""
        session = "issue877-no-cue"
        library = [{"id": self.deck_id, "title": "未关联文稿", "pages": 2, "speaker": "张三"}]
        await self.context.add_init_script(
            "try{sessionStorage.setItem('kunyu.presentation-library.v1', %s)}catch(e){}"
            % json.dumps(json.dumps(library)))
        await self.start_stage()
        await self.open_session_console(session)
        await self.take_lease()
        writes = []
        self.page.on("request", lambda req: writes.append(req.post_data_json.get("action"))
                     if req.method == "POST" and req.url.endswith("/api/show/command") else None)
        await self.page.locator('[data-tab="materials"]').click()
        await self.page.locator(".doc-summary").wait_for()
        other = self.page.locator(".doc-group").filter(has_text="其他文档")
        await other.locator(".deck-file").first.click()
        await self.wait_text("#applyHint", "未关联环节")
        self.assertIn("归属环节", await self.page.locator("#applyHint").inner_text())
        self.assertTrue(await self.page.locator("#apply").is_disabled())
        self.assertIn("未关联环节", await self.page.locator(".deck-card").inner_text())
        await self.page.wait_for_timeout(300)
        self.assertNotIn("graphic_preview", writes)
        self.assertIsNone((await self.state())["graphic"].get("preview"))

        # The explicit way out: choose an owning cue, then the same document stages.
        await other.locator(".deck-relink").select_option("cue-1")
        await self.wait_enabled("#apply")
        await self.page.locator("#apply").click()
        await self.wait_state(lambda s: (s["graphic"].get("preview") or {}).get("cue_id") == "cue-1",
                              "relinked deck preview")
        await self.wait_enabled('.deck-card button:has-text("文稿上屏")')
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
