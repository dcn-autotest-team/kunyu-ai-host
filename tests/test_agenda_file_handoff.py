"""Run the file and rehearsal handoff on an isolated static site."""
import io
import threading
import unittest
import zipfile
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import sync_playwright, expect


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class AgendaFileHandoff(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[1] / 'web'
        server = ThreadingHTTPServer(('127.0.0.1', 0), partial(Quiet, directory=root))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)
        cls.url = f'http://127.0.0.1:{server.server_port}/'
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(args=['--no-sandbox'])
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.p = self.browser.new_page()
        self.addCleanup(self.p.close)

    def test_avatar_voice_preview_and_take(self):
        p = self.p
        samples=[]
        p.on('request',lambda req:samples.append(req.url) if '/demo-voice-samples/' in req.url else None)
        p.route('**/api/avatar',lambda r:r.fulfill(json={'code':0,'data':{'avatars':[
            {'status':'completed','name':'主持人','avatar_id':'demo','renderable':True},
            {'status':'completed','name':'wave_stage_man_v3','avatar_id':'wave_stage_man_v3','renderable':False}]}}))
        p.route('**/api/host/voices',lambda r:r.fulfill(json={'code':0,'data':{
            'voices':['zh_fleurs_f02','custom'],'default':'zh_fleurs_f02','display_names':{'zh_fleurs_f02':'样音甲','custom':'音色乙'}}}))
        p.goto(self.url+'console-next.html')
        p.locator('[data-source="avatar"]').click()
        expect(p.locator('.host-identity')).to_contain_text('主持人')
        expect(p.locator('#hostLibrary')).to_be_hidden()
        expect(p.get_by_role('button',name='本机试听')).to_be_enabled()
        p.get_by_role('button',name='更换形象').click()
        legacy = p.get_by_role('button',name='品牌舞台男主持 历史版 V3')
        expect(legacy).to_be_visible()
        for width in (390, 768, 1440):
            p.set_viewport_size({'width':width,'height':900})
            self.assertTrue(p.locator('.host-profile').evaluate(
                'el => el.scrollWidth <= el.clientWidth && el.getBoundingClientRect().right <= innerWidth'))
        legacy.click()
        expect(p.locator('.host-identity')).to_contain_text('历史版 V3')
        expect(p.locator('#hostLibrary')).to_be_hidden()
        voice = p.get_by_label('主持音色')
        expect(voice).to_be_focused()
        self.assertEqual(samples,[])
        # 音色栏已改为手动试听（不再有「选中即试听」）：选中本身不取样音，点「本机试听」才播。
        voice.select_option(label='样音甲')
        self.assertEqual(samples, [])
        expect(p.get_by_role('button',name='本机试听')).to_be_enabled()
        with p.expect_response(lambda r: r.url.endswith('/zh_fleurs_f02.wav') and r.ok):
            p.get_by_role('button',name='本机试听').click()
        expect(p.get_by_role('button',name='停止试听')).to_be_visible()
        self.assertTrue(samples[-1].endswith('/zh_fleurs_f02.wav'))
        voice.select_option('custom')
        voice.select_option(label='样音甲')
        expect(p.get_by_role('button',name='本机试听')).to_be_enabled()
        p.get_by_role('button',name='本机试听').click()
        expect(p.get_by_role('button',name='停止试听')).to_be_visible()
        p.locator('#apply').click()
        # 形象与音色现显示在监视器标题行，不能再叠到画面字幕区。
        expect(p.locator('#previewSource')).to_be_visible()
        expect(p.locator('#previewSource')).to_contain_text('样音甲')
        expect(p.locator('#preview')).not_to_contain_text('样音甲')
        expect(p.locator('#programSource')).not_to_contain_text('样音甲')
        p.locator('#take').click()
        voice.select_option(label='音色乙')
        expect(p.get_by_role('button',name='本机试听')).to_be_disabled()
        p.locator('#apply').click()
        expect(p.locator('#take')).to_be_enabled()
        expect(p.locator('#programSource')).to_contain_text('样音甲')
        p.locator('#take').click()
        expect(p.locator('#programSource')).to_contain_text('音色乙')
        p.locator('#back').click()
        expect(p.locator('#programSource')).to_contain_text('样音甲')

    def test_all_packaged_voices_play_on_selection(self):
        p = self.p
        folder = Path(__file__).resolve().parents[1] / 'web/assets/demo-voice-samples'
        voices = sorted(f.stem for f in folder.glob('*.wav'))
        self.assertIn('zh_spark_dehua', voices)
        p.route('**/api/host/voices', lambda r:r.fulfill(json={'data':{
            'voices':voices,'default':'zh_meet_m01'}}))
        p.goto(self.url+'console-next.html?panel=host')
        selector = p.get_by_label('主持音色')
        # 等接口把本地兜底替换成正式选项；默认与保留节目音色是两个不同的意图。
        options = selector.locator('option')
        expect(options.first).to_contain_text('默认：zh_meet_m01')
        expect(options).to_have_count(len(voices)+2)
        self.assertEqual(options.evaluate_all('xs => xs.map(x => x.value)'),
                         ['', '__keep_programme_voice__', *voices])
        selector.select_option(label='保留当前节目音色')
        expect(p.get_by_role('button',name='本机试听')).to_be_disabled()
        for voice in voices:
            with self.subTest(voice=voice):
                selector.select_option(voice)
                with p.expect_response(lambda r, voice=voice: r.url.endswith('/'+voice+'.wav') and r.ok):
                    p.get_by_role('button',name='本机试听').click()
                expect(p.get_by_role('button',name='停止试听')).to_be_visible()
                p.get_by_role('button',name='停止试听').click()
        selector.select_option('')
        with p.expect_response(lambda r: r.url.endswith('/zh_meet_m01.wav') and r.ok):
            p.get_by_role('button',name='本机试听').click()
        expect(p.get_by_role('button',name='停止试听')).to_be_visible()

    def test_file_review(self):
        p = self.p
        p.goto(self.url+'kickoff.html')
        p.locator('#mode-edit').click()
        p.get_by_text('从已有节目单开始',exact=True).click()
        data = io.BytesIO()
        with zipfile.ZipFile(data, 'w', zipfile.ZIP_DEFLATED) as z:
            z.writestr('word/document.xml','<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:p><w:r><w:t>嘉宾对谈</w:t></w:r></w:p></w:document>')
        file = p.locator('#source-file')
        file.set_input_files(dict(name='plan.docx',mimeType='application/octet-stream',buffer=data.getvalue()))
        expect(p.locator('#source-lines')).to_have_value('嘉宾对谈')
        fontpath = Path('/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc')
        if not fontpath.exists():
            self.skipTest('Chinese test font not installed')
        im = Image.new('RGB',(580,120),'white')
        ImageDraw.Draw(im).text((20,10),'会议开场',font=ImageFont.truetype(str(fontpath),62),fill='black')
        png = io.BytesIO()
        im.save(png,'PNG')
        file.set_input_files(dict(name='agenda.png',mimeType='image/png',buffer=png.getvalue()))
        p.locator("dialog.ma-confirm[open] [data-a=yes]").click()
        p.wait_for_function("document.querySelector('#source-lines').value.replace(/\\s/g,'').includes('会议开场')",timeout=45000)
        expect(p.locator('#total-duration')).to_have_text('180 分钟')
        p.locator('#source-build').click()
        p.locator("dialog.ma-confirm[open] [data-a=yes]").click()
        expect(p.locator('#total-duration')).to_have_text('0 分钟')

    def test_preserve_and_desk_return(self):
        p = self.p
        p.goto(self.url+'console-next.html')
        if p.locator('#cuePictureSettings:not([open])').count():
            p.locator('#cuePictureSettings > summary').click()
        p.locator('#copy').fill('原名牌')
        # 旧的「编辑与彩排」弹窗按钮已并入议程窗格的「编辑节目单」（打开同一 #planDesk 弹窗）。
        p.get_by_role('button',name='编辑节目单').click()
        f = p.frame_locator('#deskFrame')
        # IMP-04：三页默认节目单统一到 kickoff 默认模板，第二项由旧演示「嘉宾对谈」
        # 变为模板 02「领导致辞」。
        expect(f.locator('#edit-title')).to_have_value('领导致辞')
        f.locator('#edit-minutes').fill('12')
        f.locator('#edit-form button[type=submit]').click()
        f.locator('#plan-handoff').click()
        expect(p.locator('#planDesk')).not_to_be_visible()
        # 把模板 02 从 20 分改为 12 分后，运行单总时长 180→172 分钟；当前选中行
        # 显示「预览」，所以用摘要总时长验证编辑已应用（director-agenda-board 渲染）。
        expect(p.locator('#list')).to_contain_text('172 分钟')
        expect(p.locator('#copy')).to_have_value('原名牌')
        p.reload()
        expect(p.locator('#copy')).to_have_value('原名牌')
        # 议程卡里的「交给正式编导台」按钮已移除：刷新即从本页草稿恢复运行单，
        # 不再经过 agenda=loaded 重载。
        # 把模板 02 从 20 分改为 12 分后，运行单总时长 180→172 分钟；当前选中行
        # 显示「预览」，所以用摘要总时长验证编辑已应用（director-agenda-board 渲染）。
        expect(p.locator('#list')).to_contain_text('172 分钟')
        # 议程运行单现由 director-agenda-board 渲染为 li[data-rundown-cue]；
        # 默认模板 12 项（原 3 条演示已删除，IMP-04）。
        expect(p.locator('#list [data-rundown-cue]')).to_have_count(12)
        self.assertFalse(p.get_by_role('button',name='交给正式编导台').count())

    def test_source_desk_direct_handoff(self):
        p = self.p
        p.goto(self.url+'kickoff.html')
        p.locator('#plan-handoff').click()
        p.locator("dialog.ma-confirm[open] [data-a=yes]").click()
        p.wait_for_function("!sessionStorage.getItem('kunyu.console.agenda')",timeout=10000)
        self.assertNotIn('agenda=loaded',p.url)
        expect(p.locator('#list')).to_contain_text('领导致辞')
        expect(p.locator('#list [data-rundown-cue]')).to_have_count(12)

    def test_agenda_handoff_opens_full_editor(self):
        p = self.p
        p.goto(self.url+'meeting-agenda.html')
        plan = p.evaluate("KunyuKickoffCore.exportPlan(KunyuKickoffCore.template)")
        p.evaluate("v => sessionStorage.setItem('kunyu.console.agenda', v)", plan)
        p.goto(self.url+'console-next.html?agenda=handoff&rehearsal=1&remote=1#meetingAgenda')
        # 交接单不再塞进编导台的小 iframe，而是直接进完整议程工作区编辑。
        p.wait_for_url(lambda url: 'meeting-agenda.html' in url)
        self.assertIn('#handoff',p.url)
        expect(p.locator('[data-v=summary]')).to_have_text('12 个环节 · 180 分钟')
        # 2026-12-11 去重：页头不再放「交给正式编导台」，交接只走流程条「下一步」。
        expect(p.locator('nav[data-meeting-flow] .kt-flow-next')).to_be_visible()
        p.locator('nav[data-meeting-flow] .kt-flow-next').click()
        p.get_by_role('dialog').get_by_role('button', name='载入节目单').click()
        p.wait_for_url('**/console-next.html**',timeout=10000)
        expect(p.locator('#list [data-rundown-cue]')).to_have_count(12)
        self.assertIsNone(p.evaluate("sessionStorage.getItem('kunyu.console.agenda')"))

    def test_agenda_editor_content_limit_4000_code_points(self):
        """#914: 议程编辑器与节目单一致 4000 码点，超限保留原文并明确提示。"""
        p = self.p
        p.goto(self.url+'meeting-agenda.html')
        p.get_by_role('button', name='编辑节目单').click()
        dialog = p.get_by_role('dialog', name='编排会议议程')
        content = dialog.get_by_label('主持串词')
        save = dialog.get_by_role('button', name='保存环节')
        self.assertIsNone(content.get_attribute('maxlength'))
        content.fill('😀' * 4000)
        self.assertEqual(content.input_value(), '😀' * 4000)
        save.click()
        expect(dialog.locator('[data-v=editorNote]')).to_have_text('本环节已更新。')
        content.fill('字' * 4001)
        self.assertEqual(content.input_value(), '字' * 4001)
        save.click()
        expect(dialog.locator('[data-v=editorNote]')).to_have_text('本环节台词不能超过 4000 字符。')
