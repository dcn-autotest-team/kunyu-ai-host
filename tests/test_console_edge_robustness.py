"""演示前边角/鲁棒性回归：取消下一步不播报、AI 改写并发、离线误推进、晚到语音、入口竞态与字幕大档。"""
import asyncio
import json
import os
import itertools
import unittest
from pathlib import Path

from aiohttp import web
from tests.test_home_start_meeting import FakeBackend, build_app

try:
    from playwright.async_api import async_playwright, expect
except ImportError:  # pragma: no cover
    async_playwright = None
    expect = None

INIT = """(() => {
  window.WebSocket = class extends EventTarget { constructor() { super(); } send() {} close() {} };
  if (navigator.mediaDevices) for (const k of ['getUserMedia', 'getDisplayMedia'])
    navigator.mediaDevices[k] = async () => { throw Error('no media'); };
  window.RTCPeerConnection = class { constructor() {} };
  HTMLMediaElement.prototype.play = function () { return Promise.resolve(); };
})()"""


def cue(i, title, kind='human', content=None, minutes=5):
    return {'id': f'cue-{i}', 'title': title, 'kind': kind, 'minutes': minutes, 'owner': '',
            'content': title + '串词' if content is None else content, 'backup': '',
            'topic': '', 'question': '', 'backupQuestion': ''}


PLAN = [cue(1, '开场致辞', 'fixed', '开场致辞串词'),
        cue(2, '季度回顾'),
        cue(3, '总结与闭幕', 'fixed', '总结与闭幕串词')]


class Faults:
    def __init__(self):
        self.saves = []
        self.speaks = []
        self.interrupts = []
        self.prewarm_texts = []
        self.ai_text = 'AI 改写后的台词。'
        self.ai_status = 200
        self.copy_requests = []
        self.prewarm_gate = ''
        self.ai_gate = False
        self.save_gate = False
        self.save_mode = ''
        self.save_rival = '服务器另一编导版本'
        self.save_status = 0
        self.interrupt_gate = False
        self.state_mutator = None
        self.command_reply = None
        self.command_gate = ''
        self._events = {}

    def gate(self, name):
        started, release = asyncio.Event(), asyncio.Event()
        self._events[name] = (started, release)
        return started, release


def install_faults(app, backend, faults):
    @web.middleware
    async def middleware(request, handler):
        path = request.path
        if path == '/api/show/state' and request.method == 'GET' and faults.state_mutator:
            response = await handler(request)
            body = getattr(response, 'body', b'') or b''
            if isinstance(body, (bytes, bytearray)):
                body = bytes(body).decode('utf-8')
            data = json.loads(body)
            payload = data.get('data') if isinstance(data, dict) else None
            if isinstance(payload, dict):
                faults.state_mutator(payload)
            headers = {k: v for k, v in response.headers.items()
                       if k.lower() in ('cache-control', 'x-kunyu-server-time-ms')}
            return web.json_response(data, headers=headers)
        if path == '/api/show/meeting-session' and request.method == 'PUT':
            body = await request.json()
            faults.saves.append(body)
            if faults.save_status:
                return web.json_response({'code':'save_failed','message':'节目单保存失败，请重试。'},
                                         status=faults.save_status)
            if faults.save_gate:
                started, release = faults._events['save']
                started.set()
                await asyncio.wait_for(release.wait(), 10)
            lease = backend.lease_view()
            if (not backend.live or backend.done or not lease
                    or body.get('lease_id') != lease['id'] or body.get('actor') != lease.get('actor')):
                return web.json_response({'code': 'lease_required', 'message': '请先接管编导。'}, status=403)
            if (body.get('meeting_key') != backend.meeting_key
                    or body.get('rundown_id') != backend.rundown_id
                    or body.get('expected_version') != backend.plan_version):
                return web.json_response({'code': 'meeting_changed', 'message': '版本已变更'}, status=409)
            if faults.save_mode == 'conflict':
                rival = json.loads(json.dumps(backend.plans[backend.rundown_id]['plan']))
                rival['cues'][1]['content'] = faults.save_rival
                backend.plan_version += 1
                backend.plans[backend.rundown_id]['plan'] = rival
                backend.plans[backend.rundown_id]['version'] = backend.plan_version
                faults.save_mode = ''
                return web.json_response({'code': 'changed', 'message': '会议或节目单已变更，请刷新后再保存。'}, status=409)
            if faults.save_mode == 'timeout':
                faults.save_mode = ''
                return web.json_response({'code': 'unavailable', 'message': '保存服务暂不可用'}, status=504)
            backend.plan_version += 1
            backend.plans[backend.rundown_id]['plan'] = body['plan']
            backend.plans[backend.rundown_id]['version'] = backend.plan_version
            if faults.save_mode == 'commit_then_timeout':
                faults.save_mode = ''
                return web.json_response({'code': 'gateway_timeout', 'message': '保存响应丢失'}, status=504)
            return web.json_response({'code': 0, 'data': {
                'status': 'live', 'meeting_key': backend.meeting_key, 'version': backend.plan_version,
                'rundown_id': backend.rundown_id, 'plan': body['plan'],
                'program': backend.state()['program']['data']}}, headers={'Cache-Control': 'no-store'})
        if path == '/api/show/fixed-cache/line' and request.method == 'POST':
            body = await request.json()
            text = body.get('text', '')
            faults.prewarm_texts.append(text)
            if faults.prewarm_gate and faults.prewarm_gate in text:
                started, release = faults._events['prewarm']
                started.set()
                await asyncio.wait_for(release.wait(), 10)
            return web.json_response({'code': 0, 'data': {'status': 'built'}}, headers={'Cache-Control': 'no-store'})
        if path == '/api/programme/copy-assist' and request.method == 'POST':
            faults.copy_requests.append(await request.json())
            if faults.ai_gate:
                started, release = faults._events['ai']
                started.set()
                await asyncio.wait_for(release.wait(), 10)
            if faults.ai_status != 200:
                return web.json_response({'message': '本机模型暂不可用'}, status=faults.ai_status)
            return web.json_response({'text': faults.ai_text}, headers={'Cache-Control': 'no-store'})
        if path == '/api/host/interrupt' and request.method == 'POST':
            faults.interrupts.append(await request.json())
            if faults.interrupt_gate:
                started, release = faults._events['interrupt']
                started.set()
                await asyncio.wait_for(release.wait(), 10)
            return web.json_response({'code': 0, 'data': {}}, headers={'Cache-Control': 'no-store'})
        if path == '/api/host/speak' and request.method == 'POST':
            faults.speaks.append(await request.json())
            return web.json_response({'code': 0, 'data': {}}, headers={'Cache-Control': 'no-store'})
        if path == '/api/show/command' and request.method == 'POST':
            body = await request.json()
            response = await handler(request)
            action = body.get('action')
            gated = faults.command_gate and faults.command_gate == action
            if faults.command_reply or gated:
                payload = json.loads((response.body or b'{}').decode('utf-8'))
                if faults.command_reply:
                    faults.command_reply(action, payload, body)
                if gated:
                    started, release = faults._events['command']
                    started.set()
                    await asyncio.wait_for(release.wait(), 10)
                    faults.command_gate = ''
                headers = {k: v for k, v in response.headers.items()
                           if k.lower() in ('cache-control', 'x-kunyu-server-time-ms')}
                return web.json_response(payload, status=response.status, headers=headers)
            return response
        return await handler(request)
    app.middlewares.insert(0, middleware)


PREWARM_ABORT_PROBE = """() => {
  window.__prewarmCalls = [];
  const original = window.fetch;
  window.fetch = function(input, init) {
    const url = typeof input === 'string' ? input : (input && (input.url || input.href)) || '';
    if (url.includes('fixed-cache/line')) {
      const record = {body: init && init.body, aborted: false};
      try { init && init.signal && init.signal.addEventListener('abort', () => { record.aborted = true; }); } catch (_) {}
      window.__prewarmCalls.push(record);
    }
    return original.apply(this, arguments);
  };
}"""


@unittest.skipIf(async_playwright is None, 'Playwright is required')
class ConsoleEdgeRobustness(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.backend = FakeBackend()
        self.backend.seed_plan('demo-session', '旧会议环节')
        self.backend.plans['demo-session'].update(
            plan={'schema': 'kunyu-kickoff-plan/1', 'cues': [dict(c) for c in PLAN]}, version=2)
        self.faults = Faults()
        self.app = build_app(self.backend)
        install_faults(self.app, self.backend, self.faults)
        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, '127.0.0.1', 0)
        await site.start()
        self.addAsyncCleanup(self.runner.cleanup)
        self.base = f'http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}'
        self.pw = await async_playwright().start()
        self.addAsyncCleanup(self.pw.stop)
        self.browser = await self.pw.chromium.launch(
            headless=True, executable_path=os.getenv('KUNYU_CHROMIUM') or None)
        self.addAsyncCleanup(self.browser.close)

    async def context(self, width=1440, height=900):
        ctx = await self.browser.new_context(
            viewport={'width': width, 'height': height}, has_touch=width < 660, locale='zh-CN')
        self.addAsyncCleanup(ctx.close)
        await ctx.add_init_script(INIT)
        return ctx

    async def open_live(self, width=1440, height=900):
        ctx = await self.context(width, height)
        page = await ctx.new_page()
        page.set_default_timeout(12000)
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        await page.goto(self.base + '/console-next.html?rehearsal=1&remote=1&output=local&session=demo-session',
                        wait_until='domcontentloaded')
        await expect(page.locator('#directorGuide')).to_be_visible()
        primary = page.locator('#guideNext')
        await expect(primary).to_have_text('在本页打开画面', timeout=12000)
        await primary.click()
        await expect(page.locator('#localStage')).to_be_visible()
        await expect(primary).to_have_text('连接主持人画面', timeout=12000)
        await primary.click()
        await expect(primary).to_have_text('试听本机声音', timeout=12000)
        skip = page.locator('#guideOpeningSkip')
        await expect(skip).to_be_visible()
        await skip.click()
        await expect(primary).to_have_text('开始会议', timeout=12000)
        await expect(primary).to_be_enabled()
        await primary.click()
        await expect(page.locator('dialog[open]')).to_contain_text('开始会议：', timeout=6000)
        await page.locator('dialog[open] [data-a=yes]').click()
        await expect(page.locator('#guideMode')).to_have_text('会议进行中', timeout=15000)
        await expect(primary).to_contain_text('下一步：季度回顾', timeout=12000)
        return ctx, page, errors

    async def open_before_start(self, width=1440, height=900):
        ctx = await self.context(width, height)
        page = await ctx.new_page()
        page.set_default_timeout(12000)
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        await page.goto(self.base + '/console-next.html?rehearsal=1&remote=1&output=local&session=demo-session',
                        wait_until='domcontentloaded')
        await expect(page.locator('#directorGuide')).to_be_visible()
        primary = page.locator('#guideNext')
        await expect(primary).to_have_text('在本页打开画面', timeout=12000)
        await primary.click()
        await expect(page.locator('#localStage')).to_be_visible()
        await expect(primary).to_have_text('连接主持人画面', timeout=12000)
        await primary.click()
        await expect(primary).to_have_text('试听本机声音', timeout=12000)
        skip = page.locator('#guideOpeningSkip')
        await expect(skip).to_be_visible()
        await skip.click()
        await expect(primary).to_have_text('开始会议', timeout=12000)
        await expect(primary).to_be_enabled()
        return ctx, page, errors

    async def wait_until(self, check, timeout=6):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while not check():
            if loop.time() > deadline:
                self.fail('等待条件超时')
            await asyncio.sleep(0.05)
    async def set_stage_speaking(self, page, value):
        ok = await page.evaluate("""value => {
            const w = document.querySelector('#localStage')?.contentWindow;
            if (!w?.ShowAgent) return false;
            if (!w.__origShowStatus) w.__origShowStatus = w.ShowAgent.status;
            w.ShowAgent.status = () => ({...w.__origShowStatus(), speaking: value});
            return true;
        }""", value)
        self.assertTrue(ok, 'local stage iframe missing')

    async def open_next_dialog(self, page):
        await page.locator('#guideNext').click()
        await expect(page.locator('#guideNextDialog')).to_be_visible()

    async def test_cancel_during_prewarm_and_save_never_advances(self):
        ctx, page, errors = await self.open_live()
        self.faults.prewarm_gate = '季度回顾'
        started, release = self.faults.gate('prewarm')
        await self.open_next_dialog(page)
        await page.locator('#guideNextConfirm').click()
        await asyncio.wait_for(started.wait(), 8)
        self.assertEqual(await page.locator('#guideNextStatus').inner_text(), '正在准备本环节语音…')
        await page.locator('#guideNextCancel').click()
        release.set()
        await page.wait_for_timeout(700)
        self.assertEqual(self.backend.advance_posts, [])
        self.assertEqual(self.backend.current, 0)
        self.assertEqual(await page.locator('#guideTitle').inner_text(), '开场致辞')
        # 保存请求在途中按 Esc：已保存文本但不播报。
        self.faults.prewarm_gate = ''
        await self.open_next_dialog(page)
        await page.locator('#guideNextInput').fill('保存中取消的台词')
        self.faults.save_gate = True
        started, release = self.faults.gate('save')
        await page.locator('#guideNextConfirm').click()
        await asyncio.wait_for(started.wait(), 8)
        await page.keyboard.press('Escape')
        release.set()
        await page.wait_for_timeout(900)
        self.assertEqual(self.backend.advance_posts, [])
        self.assertEqual(self.backend.current, 0)
        self.assertEqual(self.backend.plans['demo-session']['plan']['cues'][1]['content'], '保存中取消的台词')
        self.assertFalse(await page.locator('#guideNextDialog').evaluate('d => d.open'))
        self.assertEqual(errors, [])

    async def test_prepare_save_preserves_conflict_draft_and_offers_recovery(self):
        ctx, page, errors = await self.open_live()
        self.faults.save_mode = 'conflict'
        result = await page.evaluate('''async () => {
          const api = window.KunyuDirectorMeetingReturn;
          api.edit();
          cues[1].content = '本页冲突定稿';
          const saved = await api.accepted();
          const ready = await api.prepareSave();
          return {
            saved, ready,
            local: cues[1].content,
            status: document.getElementById('meetingPlanStatus').textContent,
            discardVisible: !!document.getElementById('discardMeetingPlan')?.getClientRects().length,
            exportVisible: !!document.getElementById('exportMeetingPlanDraft')?.getClientRects().length,
          };
        }''')
        self.assertFalse(result['saved'])
        self.assertFalse(result['ready'], 'conflicting draft must not be silently discarded')
        self.assertEqual(result['local'], '本页冲突定稿')
        self.assertTrue(result['discardVisible'])
        self.assertTrue(result['exportVisible'])
        self.assertIn('核对', result['status'])
        await expect(page.locator('#list')).to_contain_text('本页冲突定稿', timeout=2500)
        await expect(page.locator('#list')).not_to_contain_text('服务器另一编导版本')
        await expect(page.locator('#saveMeetingPlan')).to_be_disabled()
        self.assertEqual(self.backend.plans['demo-session']['plan']['cues'][1]['content'], '服务器另一编导版本')
        async with page.expect_download() as pending:
            await page.locator('#exportMeetingPlanDraft').click()
        download = await pending.value
        self.assertEqual(download.suggested_filename, '本机节目单草稿.json')
        await page.locator('#discardMeetingPlan').click()
        await expect(page.locator('dialog[open]')).to_contain_text('放弃本地修改')
        await page.locator('dialog[open] [data-a=yes]').click()
        await expect(page.locator('#list')).to_contain_text('服务器另一编导版本', timeout=6000)
        self.assertEqual(await page.evaluate("cues[1].content"), '服务器另一编导版本')
        await expect(page.locator('#discardMeetingPlan')).to_be_hidden()
        self.assertEqual(errors, [])
        await ctx.close()

    async def test_prepare_save_keeps_unconfirmed_draft_and_confirms_exact_lost_ack(self):
        ctx, page, errors = await self.open_live()
        self.faults.save_mode = 'timeout'
        result = await page.evaluate('''async () => {
          const api = window.KunyuDirectorMeetingReturn;
          api.edit();
          cues[1].content = '未确认本地定稿';
          const saved = await api.accepted();
          const ready = await api.prepareSave();
          return {
            saved, ready, local: cues[1].content,
            discardVisible: !!document.getElementById('discardMeetingPlan')?.getClientRects().length,
          };
        }''')
        self.assertFalse(result['saved'])
        self.assertFalse(result['ready'])
        self.assertEqual(result['local'], '未确认本地定稿')
        self.assertTrue(result['discardVisible'])
        self.assertEqual(self.backend.plan_version, 2)
        await expect(page.locator('#list')).to_contain_text('未确认本地定稿', timeout=2500)
        # A lost acknowledgement that did land must be reconciled without a second PUT.
        await page.reload()
        await expect(page.locator('#directorGuide')).to_be_visible()
        await page.evaluate('''async () => {
          if (!window.KunyuDirectorMeetingReturn?.initialSettled)
            await new Promise(done => document.addEventListener('kunyu:meeting-session-ready', done, {once:true}));
          await window.KunyuDirectorMeetingReturn.refresh();
          if (!KunyuRehearsal.status().writable) await KunyuRehearsal.acquire();
        }''')
        await page.wait_for_function('KunyuRehearsal.status().writable === true')
        self.faults.save_mode = 'commit_then_timeout'
        reconciled = await page.evaluate('''async () => {
          const api = window.KunyuDirectorMeetingReturn;
          api.edit();
          cues[1].content = '响应丢失但已落库';
          const saved = await api.accepted();
          const ready = await api.prepareSave();
          return {saved, ready, local: cues[1].content};
        }''')
        self.assertFalse(reconciled['saved'])
        self.assertTrue(reconciled['ready'])
        self.assertEqual(reconciled['local'], '响应丢失但已落库')
        self.assertEqual(self.backend.plan_version, 3)
        self.assertEqual(sum(1 for body in self.faults.saves if body['plan']['cues'][1]['content'] == '响应丢失但已落库'), 1)
        self.assertEqual(errors, [])
        await ctx.close()

    async def test_confirm_next_prep_does_not_end_meeting_after_progress_moves_to_last(self):
        ctx, page, errors = await self.open_live()
        await self.open_next_dialog(page)
        self.backend.current = len(self.backend.agenda) - 1
        self.backend.rev += 1
        await page.evaluate("edit('总结与闭幕','fixed','cue:cue-3','总结与闭幕串词')")
        await page.evaluate('agendaBoard.refresh()')
        await expect(page.locator('#guideNextDialog')).to_be_visible()
        await page.locator('#guideNextConfirm').click()
        await expect(page.locator('dialog[open]')).to_have_count(0, timeout=3000)
        await expect(page.locator('#guideStatus')).to_contain_text('会议或环节已变化，未保存也未播报。')
        self.assertEqual(self.backend.end_posts, [])
        self.assertEqual(self.backend.current, len(self.backend.agenda) - 1)
        self.assertEqual(errors, [])
        await ctx.close()

    async def test_confirm_wait_for_slow_prewarm_is_bounded(self):
        ctx, page, errors = await self.open_live()
        self.faults.prewarm_gate = '季度回顾'
        started, release = self.faults.gate('prewarm')
        await self.open_next_dialog(page)
        await asyncio.wait_for(started.wait(), 8)
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        await page.locator('#guideNextConfirm').click()
        await self.wait_until(lambda: len(self.backend.advance_posts) == 1, timeout=7)
        elapsed = loop.time() - t0
        self.assertGreaterEqual(elapsed, 2.5, 'confirm returned before the 3s budget')
        self.assertLess(elapsed, 6.0, 'confirm waited for the slow prewarm')
        self.assertEqual(self.backend.current, 1)
        await expect(page.locator('#guideTitle')).to_have_text('季度回顾')
        release.set()
        self.faults.prewarm_gate = ''
        await page.wait_for_timeout(150)
        self.assertEqual(errors, [])
        await ctx.close()

    async def test_prewarm_identity_change_aborts_and_reissues_same_text(self):
        ctx, page, errors = await self.open_live()
        self.faults.prewarm_gate = '季度回顾'
        started, release = self.faults.gate('prewarm')
        await page.evaluate("""() => {
          window.__prewarmCalls = [];
          const original = window.fetch;
          window.fetch = function(input, init) {
            const url = typeof input === 'string' ? input : (input && (input.url || input.href)) || '';
            if (url.includes('fixed-cache/line')) {
              const record = {body: init && init.body, aborted: false};
              try {
                init && init.signal && init.signal.addEventListener(
                  'abort', () => { record.aborted = true; });
              } catch (_) {}
              window.__prewarmCalls.push(record);
            }
            return original.apply(this, arguments);
          };
        }""")
        await self.open_next_dialog(page)
        await asyncio.wait_for(started.wait(), 8)
        # 当前实际形象/音色切换到另一套身份；同一文本必须重新请求，不能复用旧 Promise。
        def next_host(payload):
            payload['display'].update(presenter='tpl_alt_host', voice='zh_alt_voice')
        self.faults.state_mutator = next_host
        await page.evaluate('KunyuRehearsal.freshState()')
        self.faults.prewarm_gate = ''
        before = self.faults.prewarm_texts.count('季度回顾串词')
        await page.locator('#guideNextConfirm').click()
        await self.wait_until(lambda: len(self.backend.advance_posts) == 1, timeout=7)
        self.assertEqual(self.faults.prewarm_texts.count('季度回顾串词'), before + 1)
        calls = await page.evaluate('window.__prewarmCalls')
        same = [c for c in calls if '季度回顾串词' in str(c.get('body') or '')]
        self.assertEqual(len(same), 2, same)
        self.assertTrue(same[0]['aborted'], 'stale identity prewarm was not aborted')
        release.set()
        await page.wait_for_timeout(150)
        self.assertEqual(errors, [])
        await ctx.close()

    async def test_ai_edit_offline_and_prewarm_cache_prune(self):
        ctx, page, errors = await self.open_live()
        await self.open_next_dialog(page)
        await self.wait_until(lambda: self.faults.prewarm_texts.count('季度回顾串词') > 0)
        before = self.faults.prewarm_texts.count('季度回顾串词')
        await page.locator('#guideNextCancel').click()
        await self.open_next_dialog(page)
        await self.wait_until(lambda: self.faults.prewarm_texts.count('季度回顾串词') > before)
        # AI 在途时用户继续输入：结果不覆盖用户文本。
        self.faults.ai_gate = True
        started, release = self.faults.gate('ai')
        await page.locator('#guideNextAiStyles button').first.click()
        await asyncio.wait_for(started.wait(), 8)
        await page.locator('#guideNextInput').fill('用户正在输入的新台词')
        release.set()
        await expect(page.locator('#guideNextAiStatus')).to_contain_text('未覆盖你的输入')
        self.assertEqual(await page.locator('#guideNextInput').input_value(), '用户正在输入的新台词')
        # 断网确认：弹窗保持并说明未播报，恢复后重试只推进一次。
        self.faults.ai_gate = False
        await ctx.set_offline(True)
        await page.locator('#guideNextConfirm').click()
        await expect(page.locator('#guideNextStatus')).to_contain_text('保存未确认')
        self.assertTrue(await page.locator('#guideNextDialog').evaluate('d => d.open'))
        self.assertEqual(self.backend.advance_posts, [])
        self.assertEqual(self.backend.plans['demo-session']['plan']['cues'][1]['content'], '季度回顾串词')
        await ctx.set_offline(False)
        await page.locator('#guideNextConfirm').click()
        await expect(page.locator('#guideNext')).to_contain_text('下一步：总结与闭幕', timeout=12000)
        self.assertEqual(len(self.backend.advance_posts), 1)
        self.assertEqual(self.backend.current, 1)
        self.assertEqual(self.backend.plans['demo-session']['plan']['cues'][1]['content'], '用户正在输入的新台词')
        self.assertEqual(errors, [])

    async def test_live_simple_desk_removes_inline_ai_but_keeps_next_dialog_ai(self):
        ctx, page, errors = await self.open_live()
        for selector in ('#guideScriptTools', '#guideScriptEdit', '#guideScriptAi',
                         '#guideScriptReplay', '#guideScriptEditor', '#guideScriptAiPanel'):
            self.assertEqual(await page.locator(selector).count(), 0, selector)
        await expect(page.locator('#guideScriptTitle')).to_have_text('计划台词')
        await expect(page.locator('#guideScript')).not_to_be_empty()
        await self.open_next_dialog(page)
        await expect(page.locator('#guideNextAiStyles button').first).to_be_visible()
        await page.locator('#guideNextCancel').click()
        await expect(page.locator('#guideNextDialog')).to_be_hidden()
        self.assertEqual(errors, [])

    async def test_stale_next_dialog_cannot_save_or_advance_a_new_meeting_with_same_template(self):
        ctx, page, errors = await self.open_live()
        await self.open_next_dialog(page)
        await page.locator('#guideNextInput').fill('旧会议改写台词')
        plan = self.backend.plans['demo-session']['plan']
        # 另一编导结束本场后以同一模板开新会议；本页仍持原租约且可写，旧弹窗还在。
        self.backend.meeting_key = 'demo-meeting-b'
        self.backend.instance_id = 'demo-instance-b'
        self.backend.plan_version = 2
        self.backend.agenda = self.backend.start_agenda(plan)
        self.backend.current = 0
        self.backend.rev += 1
        await page.evaluate("""Promise.all([
          KunyuRehearsal.freshState(),
          KunyuDirectorMeetingReturn.refresh(true),
          agendaBoard.refresh(),
        ])""")
        # The sync close may already retire the dialog; if it is still open the
        # old confirmation must still be rejected by identity revalidation.
        if await page.locator('#guideNextDialog').evaluate('d => d.open'):
            await page.locator('#guideNextConfirm').click()
        await page.wait_for_timeout(1200)
        self.assertEqual(
            (len(self.faults.saves), len(self.backend.advance_posts), self.backend.current),
            (0, 0, 0),
            f"saves={self.faults.saves} advance={self.backend.advance_posts}")
        self.assertEqual(self.backend.plans['demo-session']['plan']['cues'][1]['content'], '季度回顾串词')
        self.assertFalse(await page.locator('#guideNextDialog').evaluate('d => d.open'))
        self.assertEqual(errors, [])
        await ctx.close()

    async def test_stale_next_dialog_rechecks_meeting_identity_before_confirm(self):
        ctx, page, errors = await self.open_live()
        await self.open_next_dialog(page)
        await page.locator('#guideNextInput').fill('旧会议改写台词')
        # Meeting identity changes while the dialog is still open and sync has
        # not retired it yet; the old confirmation must not touch the new meeting.
        self.backend.instance_id = 'demo-instance-b'
        self.backend.rev += 1
        await page.evaluate('KunyuRehearsal.freshState()')
        self.assertTrue(await page.locator('#guideNextDialog').evaluate('d => d.open'))
        await page.locator('#guideNextConfirm').click()
        await page.wait_for_timeout(1200)
        self.assertEqual(
            (len(self.faults.saves), len(self.backend.advance_posts), self.backend.current),
            (0, 0, 0),
            f"saves={self.faults.saves} advance={self.backend.advance_posts}")
        self.assertEqual(self.backend.plans['demo-session']['plan']['cues'][1]['content'], '季度回顾串词')
        self.assertFalse(await page.locator('#guideNextDialog').evaluate('d => d.open'))
        await expect(page.locator('#guideStatus')).to_contain_text('会议或环节已变化')
        self.assertEqual(errors, [])
        await ctx.close()

    async def test_live_next_dialog_closes_when_meeting_ends(self):
        ctx, page, errors = await self.open_live()
        await self.open_next_dialog(page)
        self.backend.done = True
        self.backend.live = False
        await page.evaluate("""Promise.all([
          KunyuRehearsal.freshState(),
          agendaBoard.refresh(),
        ])""")
        await expect(page.locator('#guideNextDialog')).to_be_hidden()
        self.assertEqual(await page.locator('dialog[open]').count(), 0)
        self.assertEqual(errors, [])
        await ctx.close()

    async def test_live_next_dialog_closes_when_lease_is_lost(self):
        ctx, page, errors = await self.open_live()
        await self.open_next_dialog(page)
        self.backend.lease = {**self.backend.lease, 'id': 'other-lease', 'actor': 'other-actor'}
        await page.evaluate("""Promise.all([
          KunyuRehearsal.freshState(),
          agendaBoard.refresh(),
        ])""")
        await expect(page.locator('#guideNextDialog')).to_be_hidden()
        self.assertEqual(await page.locator('dialog[open]').count(), 0)
        self.assertEqual(errors, [])
        await ctx.close()

    async def test_home_start_dialog_races(self):
        ctx = await self.context()
        page = await ctx.new_page()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        await page.goto(self.base + '/index.html?theme=dark', wait_until='domcontentloaded')
        await page.wait_for_function("() => typeof window.startNewMeeting === 'function'")
        await page.evaluate("""() => {
          const orig = window.fetch.bind(window);
          window.__edges = {resume: [], close: [], use: false};
          window.fetch = (url, opts) => {
            const u = String(url), stack = String(new Error().stack || '');
            if (window.__edges.use && u.includes('/api/show/state')) {
              const key = stack.includes('loadResumeMeeting') ? 'resume'
                : stack.includes('closeActiveMeetingForNew') ? 'close' : '';
              if (key) {
                let resolve;
                const promise = new Promise(r => { resolve = r; });
                window.__edges[key].push({resolve});
                return promise;
              }
            }
            return orig(url, opts);
          };
          window.__answerState = (key, running) => {
            const item = window.__edges[key].shift();
            const payload = {code: 0, data: {meeting: {running, title: '测试会议', started_at: 1010,
              state: running ? 'discussing' : 'idle', meeting_key: running ? 'mk' : '',
              instance_id: running ? 'inst' : null}}};
            item.resolve({ok: true, status: 200, json: async () => payload});
          };
        }""")
        await page.evaluate('openStartDialog()')
        await expect(page.locator('#startChoiceNew')).to_be_visible()
        # A：快速关闭重开，第一次慢响应（running）不得覆盖第二次结果（not running）。
        await page.evaluate('window.__edges.use = true; openStartDialog()')
        await page.wait_for_function('window.__edges.resume.length === 1')
        await page.evaluate("document.getElementById('startMeetingDialog').close(); openStartDialog()")
        await page.wait_for_function('window.__edges.resume.length === 2')
        await page.evaluate("window.__edges.resume.pop().resolve({ok: true, status: 200, json: async () => ({code: 0, data: {meeting: {running: false, title: '测试会议', started_at: 1010, state: 'idle', meeting_key: '', instance_id: null}}})})")
        await page.wait_for_timeout(80)
        await page.evaluate("window.__answerState('resume', true)")
        await page.wait_for_timeout(120)
        self.assertEqual(await page.evaluate("""() => ({
          newHidden: document.getElementById('startChoiceNew').hidden,
          resumeHidden: document.getElementById('startResumeMeeting').hidden,
          liveNoteHidden: document.getElementById('startLiveNote').hidden,
          startDialogLive})"""), {'newHidden': False, 'resumeHidden': True,
                                  'liveNoteHidden': True, 'startDialogLive': False})
        # B：新建时发现 running，随后 /api/show/state 非 ok：不得放开新建。
        await page.evaluate("document.getElementById('startMeetingDialog').close(); window.__edges.use = false")
        await page.evaluate('openStartDialog()')
        await expect(page.locator('#startChoiceNew')).to_be_visible()
        await page.evaluate('window.__edges.use = true')
        await page.locator('#startChoiceNew').click()
        await page.wait_for_function('window.__edges.close.length === 1')
        await page.evaluate("window.__answerState('close', true)")
        await page.wait_for_function('window.__edges.resume.length >= 1')
        await page.evaluate("window.__edges.resume.shift().resolve({ok: false, status: 503, json: async () => ({})})")
        await page.wait_for_timeout(120)
        self.assertEqual(await page.evaluate("""() => ({
          newHidden: document.getElementById('startChoiceNew').hidden,
          liveNoteHidden: document.getElementById('startLiveNote').hidden,
          loadingHidden: document.getElementById('startLoadingNote').hidden,
          loadingText: document.getElementById('startLoadingNote').textContent,
          startDialogLive})"""), {'newHidden': True, 'liveNoteHidden': True,
                                  'loadingHidden': False, 'loadingText': '暂时无法确认会议状态，请稍后重试。',
                                  'startDialogLive': False})
        # C：新建时发现 running，但后续读到会议已结束：旧 liveNote 必须隐藏并恢复新建。
        await page.evaluate("document.getElementById('startMeetingDialog').close(); window.__edges.use = false")
        await page.evaluate('openStartDialog()')
        await expect(page.locator('#startChoiceNew')).to_be_visible()
        await page.evaluate('window.__edges.use = true')
        await page.locator('#startChoiceNew').click()
        await page.wait_for_function('window.__edges.close.length === 1')
        await page.evaluate("window.__answerState('close', true)")
        await page.wait_for_function('window.__edges.resume.length >= 1')
        await page.evaluate("window.__answerState('resume', false)")
        await page.wait_for_timeout(150)
        self.assertEqual(await page.evaluate("""() => ({
          newHidden: document.getElementById('startChoiceNew').hidden,
          liveNoteHidden: document.getElementById('startLiveNote').hidden,
          startDialogLive})"""), {'newHidden': False, 'liveNoteHidden': True, 'startDialogLive': False})
        self.assertEqual(errors, [])

    async def test_meeting_start_upgrades_short_lease_and_simple_desk_has_no_inline_edit(self):
        self.backend.honor_ttl = True
        ctx, page, errors = await self.open_live()
        acquires = [c for c in self.backend.commands if c.get('action') == 'lease_acquire']
        self.assertEqual(acquires[-1]['args'].get('ttl_sec'), 30)
        # 会前 30s 短租约在会议开始后必须立即升级为 300s，而不是等 60s 才续约。
        await self.wait_until(lambda: any(
            c.get('action') == 'lease_renew' and (c.get('args') or {}).get('ttl_sec') == 300
            for c in self.backend.commands), timeout=4)
        self.assertTrue(await page.evaluate('KunyuRehearsal.status().writable'))
        for selector in ('#guideScriptTools', '#guideScriptEdit', '#guideScriptAi', '#guideScriptReplay'):
            self.assertEqual(await page.locator(selector).count(), 0, selector)
        await expect(page.locator('#guideScriptTitle')).to_have_text('计划台词')
        await expect(page.locator('#guideScript')).not_to_be_empty()
        self.assertEqual(errors, [])
        await ctx.close()

    async def test_interrupt_idle_default_ai_and_no_direct_at_1440_and_390(self):
        default_line = '打断一下，这里需要补充说明。'
        for width, height in ((1440, 900), (390, 844)):
            self.backend.reset()
            self.backend.seed_plan('demo-session', '旧会议环节')
            self.backend.plans['demo-session'].update(
                plan={'schema': 'kunyu-kickoff-plan/1', 'cues': [dict(c) for c in PLAN]}, version=2)
            self.faults.speaks.clear()
            self.faults.interrupts.clear()
            self.faults.copy_requests.clear()
            self.faults.ai_status = 200
            self.faults.ai_gate = False
            self.faults.ai_text = '候选一\n2. 候选二\n3. 候选三\n4. 候选四'
            ctx, page, errors = await self.open_live(width, height)
            trigger = page.locator('#guideInterrupt')
            dialog = page.locator('#guideInterruptDialog')
            input_box = page.locator('#guideInterruptInput')
            presets = page.locator('#guideInterruptPresets [data-interrupt-preset]')
            direct = page.locator('#guideInterruptDirect')
            confirm = page.locator('#guideInterruptConfirm')
            status = page.locator('#guideInterruptStatus')
            ai = page.locator('#guideInterruptAi')
            ai_status = page.locator('#guideInterruptAiStatus')
            candidates = page.locator('#guideInterruptAiCandidates [data-interrupt-ai-candidate]')
            await expect(trigger).to_be_visible()
            await expect(trigger).to_have_text('打断播报')
            await expect(trigger).to_be_enabled()
            self.assertEqual(await page.locator('#guideSafety').count(), 0)
            self.assertEqual(await page.locator('#directorGuide #panic').count(), 0)
            self.assertEqual(await presets.count(), 4)

            # 未播报：默认台词可直接发送；不显示「直接打断」，按钮为「立即播报」。
            await trigger.click()
            await expect(dialog).to_be_visible()
            await expect(input_box).to_be_focused()
            await expect(input_box).to_have_value(default_line)
            await expect(direct).to_be_hidden()
            await expect(confirm).to_have_text('立即播报')
            await expect(page.locator('#guideInterruptHint')).to_contain_text('当前没有播报')
            await page.locator('#guideInterruptCancel').click()
            await expect(dialog).to_be_hidden()
            self.assertEqual(self.faults.interrupts, [])
            self.assertEqual(self.faults.speaks, [])
            self.assertEqual(self.faults.copy_requests, [])

            # 重新打开默认台词仍在；Esc 关闭且不发送。
            await trigger.click()
            await expect(input_box).to_have_value(default_line)
            await page.keyboard.press('Escape')
            await expect(dialog).to_be_hidden()
            self.assertEqual(self.faults.interrupts, [])
            self.assertEqual(self.faults.speaks, [])
            self.assertEqual(self.faults.copy_requests, [])

            # 空文本校验；AI 失败回退默认台词。
            await trigger.click()
            await input_box.fill('')
            await confirm.click()
            await expect(status).to_have_text('请先输入要播报的台词')
            self.assertEqual(self.faults.interrupts, [])
            self.assertEqual(self.faults.speaks, [])
            self.faults.ai_status = 503
            await ai.click()
            await expect(ai_status).to_contain_text('AI 生成失败')
            await expect(ai_status).to_contain_text('已保留默认打断台词')
            await expect(input_box).to_have_value(default_line)
            self.assertEqual(len(self.faults.copy_requests), 1)

            # AI 结合当前环节/下一项生成候选（最多 3 条），点选填入、可改、不自动发送。
            self.faults.ai_status = 200
            await ai.click()
            await expect(ai_status).to_contain_text('已生成 3 条候选')
            await expect(candidates).to_have_count(3)
            self.assertEqual(await candidates.all_inner_texts(), ['候选一', '候选二', '候选三'])
            request = self.faults.copy_requests[-1]
            self.assertEqual(request['field'], 'speech')
            self.assertEqual(request['mode'], 'generate')
            self.assertEqual(request['text'], '')
            self.assertIn('开场致辞', request['cue'])
            self.assertNotIn('打断', request['brief'])
            self.assertIn('当前会议没有正在播报', request['brief'])
            self.assertIn('开场或补充播报台词', request['brief'])
            self.assertIn('开场致辞', request['brief'])
            self.assertIn('开场致辞串词', request['brief'])
            self.assertIn('季度回顾', request['brief'])
            self.assertEqual(self.faults.interrupts, [])
            self.assertEqual(self.faults.speaks, [])
            await candidates.nth(1).click()
            await expect(input_box).to_have_value('候选二')
            self.assertEqual(self.faults.speaks, [])
            edited = '候选二（已改）'
            await input_box.fill(edited)
            await confirm.click()
            await expect(dialog).to_be_hidden()
            await self.wait_until(lambda: len(self.faults.speaks) == 1)
            self.assertEqual(self.faults.speaks[0], {
                'text': edited, 'kind': 'manual', 'interrupt': True})
            self.assertEqual(self.faults.interrupts, [])
            await expect(page.locator('#message')).to_contain_text('已发送新台词')

            # 释放租约后只读：入口禁用，程序化点击也不能打开或发送。
            await page.evaluate('KunyuRehearsal.release()')
            await expect(trigger).to_be_disabled(timeout=5000)
            await trigger.evaluate('b => b.click()')
            await expect(dialog).to_be_hidden()
            self.assertEqual(len(self.faults.speaks), 1)
            self.assertEqual(self.faults.interrupts, [])
            self.assertEqual(errors, [])
            await ctx.close()

    async def test_interrupt_speaking_direct_and_confirm_at_1440_and_390(self):
        default_line = '打断一下，这里需要补充说明。'
        for width, height in ((1440, 900), (390, 844)):
            self.backend.reset()
            self.backend.seed_plan('demo-session', '旧会议环节')
            self.backend.plans['demo-session'].update(
                plan={'schema': 'kunyu-kickoff-plan/1', 'cues': [dict(c) for c in PLAN]}, version=2)
            self.faults.speaks.clear()
            self.faults.interrupts.clear()
            self.faults.copy_requests.clear()
            self.faults.ai_status = 200
            self.faults.ai_gate = False
            self.faults.ai_text = '打断一下，我补充一点。'
            ctx, page, errors = await self.open_live(width, height)
            await self.set_stage_speaking(page, True)
            trigger = page.locator('#guideInterrupt')
            dialog = page.locator('#guideInterruptDialog')
            input_box = page.locator('#guideInterruptInput')
            presets = page.locator('#guideInterruptPresets [data-interrupt-preset]')
            direct = page.locator('#guideInterruptDirect')
            confirm = page.locator('#guideInterruptConfirm')
            status = page.locator('#guideInterruptStatus')
            await expect(trigger).to_be_visible()
            await expect(trigger).to_be_enabled()

            # 正在播报：同时显示直接打断与打断并播报。
            await trigger.click()
            await expect(dialog).to_be_visible()
            await expect(input_box).to_have_value(default_line)
            await expect(direct).to_be_visible()
            await expect(direct).to_have_text('直接打断')
            await expect(confirm).to_have_text('打断并播报')
            await expect(page.locator('#guideInterruptHint')).to_contain_text('当前正在播报')
            await page.locator('#guideInterruptAi').click()
            await expect(page.locator('#guideInterruptAiStatus')).to_contain_text('已生成候选')
            request = self.faults.copy_requests[-1]
            self.assertIn('当前会议主持人正在播报', request['brief'])
            self.assertIn('打断串词', request['brief'])
            self.assertNotIn('开场或补充播报台词', request['brief'])
            await page.locator('#guideInterruptCancel').click()
            await expect(dialog).to_be_hidden()
            self.assertEqual(self.faults.interrupts, [])
            self.assertEqual(self.faults.speaks, [])

            # Esc 关闭且不发送。
            await trigger.click()
            await expect(dialog).to_be_visible()
            await page.keyboard.press('Escape')
            await expect(dialog).to_be_hidden()
            self.assertEqual(self.faults.interrupts, [])
            self.assertEqual(self.faults.speaks, [])

            # 空文本：仅播报按钮报错；直接打断仍可用且只发 interrupt。
            await trigger.click()
            await input_box.fill('')
            await confirm.click()
            await expect(status).to_have_text('请先输入要播报的台词')
            self.assertEqual(self.faults.interrupts, [])
            self.assertEqual(self.faults.speaks, [])
            await expect(direct).to_be_enabled()
            await direct.click()
            await expect(dialog).to_be_hidden()
            await self.wait_until(lambda: len(self.faults.interrupts) == 1)
            self.assertEqual(self.faults.interrupts, [{}])
            self.assertEqual(self.faults.speaks, [])
            await expect(page.locator('#message')).to_contain_text('已打断当前播报')

            # 预设填入且可改，确认后才 interrupt + speak。
            await trigger.click()
            await expect(presets).to_have_count(4)
            await presets.nth(1).click()
            await expect(input_box).to_have_value('请稍等，我先确认一下。')
            self.assertEqual(len(self.faults.interrupts), 1)
            self.assertEqual(self.faults.speaks, [])
            edited = '请稍等，我先确认一下。补充内容。'
            await input_box.fill(edited)
            await confirm.click()
            await expect(dialog).to_be_hidden()
            await self.wait_until(lambda: len(self.faults.speaks) == 1)
            self.assertEqual(self.faults.interrupts, [{}, {}])
            self.assertEqual(self.faults.speaks[0], {
                'text': edited, 'kind': 'manual', 'interrupt': True})
            await expect(page.locator('#message')).to_contain_text('已打断当前播报并发送新台词')

            # 释放租约后只读：入口禁用，程序化点击也不能打开或发送。
            await page.evaluate('KunyuRehearsal.release()')
            await expect(trigger).to_be_disabled(timeout=5000)
            await trigger.evaluate('b => b.click()')
            await expect(dialog).to_be_hidden()
            self.assertEqual(len(self.faults.interrupts), 2)
            self.assertEqual(len(self.faults.speaks), 1)
            self.assertEqual(errors, [])
            await ctx.close()

    async def test_interrupt_cancel_or_cue_switch_blocks_second_speak(self):
        for width, height in ((1440, 900), (390, 844)):
            self.backend.reset()
            self.backend.seed_plan('demo-session', '旧会议环节')
            self.backend.plans['demo-session'].update(
                plan={'schema': 'kunyu-kickoff-plan/1',
                      'cues': [dict(c) for c in PLAN]}, version=2)
            self.faults.speaks.clear()
            self.faults.interrupts.clear()
            self.faults.copy_requests.clear()
            self.faults.ai_gate = False
            self.faults.interrupt_gate = False
            self.faults.ai_status = 200
            self.faults.ai_text = '晚到的 AI 打断候选'
            ctx, page, errors = await self.open_live(width, height)
            await self.set_stage_speaking(page, True)
            trigger = page.locator('#guideInterrupt')
            dialog = page.locator('#guideInterruptDialog')
            confirm = page.locator('#guideInterruptConfirm')

            # 第一段 interrupt 已发出、尚未发第二段 speak 时取消：不发送 speak。
            self.faults.interrupt_gate = True
            started, release = self.faults.gate('interrupt')
            await trigger.click()
            await expect(dialog).to_be_visible()
            await confirm.click()
            await asyncio.wait_for(started.wait(), 8)
            cancel = page.locator('#guideInterruptCancel')
            await expect(cancel).to_be_enabled()
            await expect(cancel).to_have_text('取消发送')
            await cancel.click()
            await expect(dialog).to_be_hidden()
            release.set()
            self.faults.interrupt_gate = False
            await page.wait_for_timeout(400)
            self.assertEqual(len(self.faults.interrupts), 1)
            self.assertEqual(self.faults.speaks, [])

            # AI 生成期间切换环节：迟到候选不再填入，也不可提交播报。
            self.faults.ai_gate = True
            started, release = self.faults.gate('ai')
            await trigger.click()
            await expect(dialog).to_be_visible()
            await page.locator('#guideInterruptAi').click()
            await asyncio.wait_for(started.wait(), 8)
            self.backend.current = 1
            self.backend.rev += 1
            await page.evaluate(
                'Promise.all([KunyuRehearsal.freshState(), agendaBoard?.refresh?.()])')
            await expect(dialog).to_be_hidden(timeout=6000)
            release.set()
            self.faults.ai_gate = False
            await page.wait_for_timeout(400)
            self.assertEqual(await page.locator(
                '#guideInterruptAiCandidates [data-interrupt-ai-candidate]').count(), 0)
            self.assertEqual(self.faults.speaks, [])

            # 第一段 interrupt 在途时切安全静音：第二次核对发现安全态，不发 speak。
            self.faults.speaks.clear()
            self.faults.interrupts.clear()
            await self.set_stage_speaking(page, True)
            await expect(trigger).to_be_enabled(timeout=6000)
            self.faults.interrupt_gate = True
            started, release = self.faults.gate('interrupt')
            await trigger.click()
            await expect(dialog).to_be_visible()
            await confirm.click()
            await asyncio.wait_for(started.wait(), 8)

            def safe_state(payload):
                payload['program'].update(scene='holding', data={})
                payload['audio']['muted'] = True
                payload['captions']['visible'] = False

            self.faults.state_mutator = safe_state
            release.set()
            self.faults.interrupt_gate = False
            await expect(dialog).to_be_hidden(timeout=6000)
            await page.wait_for_timeout(300)
            self.assertEqual(len(self.faults.interrupts), 1)
            self.assertEqual(self.faults.speaks, [])
            self.faults.state_mutator = None
            await page.evaluate('KunyuRehearsal.freshState()')
            await expect(trigger).to_be_enabled(timeout=6000)

            # 第一段 interrupt 在途时会话结束：第二次核对发现会议已结束，不发 speak。
            self.faults.speaks.clear()
            self.faults.interrupts.clear()
            self.faults.interrupt_gate = True
            started, release = self.faults.gate('interrupt')
            await trigger.click()
            await expect(dialog).to_be_visible()
            await confirm.click()
            await asyncio.wait_for(started.wait(), 8)

            def ended_state(payload):
                payload['meeting'].update(running=False, state='closed')

            self.faults.state_mutator = ended_state
            release.set()
            self.faults.interrupt_gate = False
            await expect(dialog).to_be_hidden(timeout=6000)
            await page.wait_for_timeout(300)
            self.assertEqual(len(self.faults.interrupts), 1)
            self.assertEqual(self.faults.speaks, [])
            self.faults.state_mutator = None
            await page.evaluate('KunyuRehearsal.freshState()')
            await expect(trigger).to_be_enabled(timeout=6000)

            # 第一段 interrupt 在途时失去租约：第二次核对不可写，不发 speak。
            self.faults.speaks.clear()
            self.faults.interrupts.clear()
            self.faults.interrupt_gate = True
            started, release = self.faults.gate('interrupt')
            await trigger.click()
            await expect(dialog).to_be_visible()
            await confirm.click()
            await asyncio.wait_for(started.wait(), 8)
            await page.evaluate('KunyuRehearsal.release()')
            release.set()
            self.faults.interrupt_gate = False
            await expect(dialog).to_be_hidden(timeout=6000)
            await page.wait_for_timeout(300)
            self.assertEqual(len(self.faults.interrupts), 1)
            self.assertEqual(self.faults.speaks, [])
            self.assertEqual(errors, [])
            await ctx.close()

    async def test_ai_rewrite_blocked_while_confirm_saving(self):
        ctx, page, errors = await self.open_live()
        await self.open_next_dialog(page)
        await page.locator('#guideNextInput').fill('用户编辑的台词')
        self.faults.save_gate = True
        started, release = self.faults.gate('save')
        try:
            await page.locator('#guideNextConfirm').click()
            await asyncio.wait_for(started.wait(), 8)
            ai_buttons = page.locator('#guideNextAiStyles button')
            self.assertEqual(await ai_buttons.count(), 8)
            for index in range(8):
                self.assertTrue(await ai_buttons.nth(index).is_disabled(),
                                'AI rewrite button %d stayed enabled while saving' % index)
            await ai_buttons.first.evaluate(
                "b => b.dispatchEvent(new MouseEvent('click', {bubbles:true}))")
            await page.wait_for_timeout(300)
            self.assertEqual(self.faults.copy_requests, [],
                             'AI rewrite ran concurrently with the save request')
            self.assertTrue(await page.locator('#guideNextConfirm').is_disabled(),
                            'AI rewrite re-enabled confirm while saving')
        finally:
            release.set()
            self.faults.save_gate = False
        await expect(page.locator('#guideNext')).to_contain_text('下一步：总结与闭幕', timeout=12000)
        self.assertEqual(errors, [])
        await ctx.close()

    async def test_escape_reopen_during_interrupt_keeps_busy_without_second_speak(self):
        ctx, page, errors = await self.open_live()
        await self.set_stage_speaking(page, True)
        trigger = page.locator('#guideInterrupt')
        dialog = page.locator('#guideInterruptDialog')
        confirm = page.locator('#guideInterruptConfirm')
        direct = page.locator('#guideInterruptDirect')
        self.faults.interrupt_gate = True
        started, release = self.faults.gate('interrupt')
        try:
            await trigger.click()
            await expect(dialog).to_be_visible()
            await confirm.click()
            await asyncio.wait_for(started.wait(), 8)
            await page.keyboard.press('Escape')
            await expect(dialog).to_be_hidden()
            await trigger.click()
            await expect(dialog).to_be_visible()
            self.assertTrue(await confirm.is_disabled(),
                            'reopening the interrupt dialog unlocked a concurrent submit')
            self.assertTrue(await direct.is_disabled(),
                            'reopening the interrupt dialog unlocked direct interrupt')
        finally:
            release.set()
            self.faults.interrupt_gate = False
        await page.wait_for_timeout(500)
        self.assertEqual(len(self.faults.interrupts), 1)
        self.assertEqual(self.faults.speaks, [])
        await expect(confirm).to_be_enabled(timeout=4000)
        self.assertTrue(await dialog.evaluate('d => d.open'))
        await page.locator('#guideInterruptCancel').click()
        await expect(dialog).to_be_hidden()
        self.assertEqual(errors, [])
        await ctx.close()

    async def test_interrupt_late_close_cannot_wipe_reopened_draft_at_1440_and_390(self):
        for width, height in ((1440, 900), (390, 844)):
            self.backend.reset()
            self.backend.seed_plan('demo-session', '旧会议环节')
            self.backend.plans['demo-session'].update(
                plan={'schema': 'kunyu-kickoff-plan/1', 'cues': [dict(c) for c in PLAN]}, version=2)
            self.faults.command_reply = None
            self.faults.command_gate = ''
            ctx, page, errors = await self.open_live(width, height)
            result = await page.evaluate("""async () => {
              const trigger=document.getElementById('guideInterrupt');
              const dialog=document.getElementById('guideInterruptDialog');
              const cancel=document.getElementById('guideInterruptCancel');
              const input=document.getElementById('guideInterruptInput');
              trigger.click();
              const firstOpen=dialog.open;
              cancel.click();
              trigger.click();
              input.value='新草稿保持';
              await new Promise(r=>setTimeout(r,80));
              const held={open:dialog.open,value:input.value};
              cancel.click();
              await new Promise(r=>setTimeout(r,80));
              return {firstOpen,held,closed:!dialog.open};
            }""")
            self.assertTrue(result['firstOpen'], width)
            self.assertTrue(result['held']['open'], width)
            self.assertEqual(result['held']['value'], '新草稿保持', width)
            self.assertTrue(result['closed'], width)
            self.assertEqual(errors, [])
            await ctx.close()

    async def test_quick_text_requires_real_stage_ack_at_1440_and_390(self):
        for width, height in ((1440, 900), (390, 844)):
            self.backend.reset()
            self.backend.seed_plan('demo-session', '旧会议环节')
            self.backend.plans['demo-session'].update(
                plan={'schema': 'kunyu-kickoff-plan/1', 'cues': [dict(c) for c in PLAN]}, version=2)
            self.faults.command_reply = None
            self.faults.command_gate = ''
            ctx, page, errors = await self.open_live(width, height)
            await page.locator('#dgDockGraphic').click()
            await page.locator('[data-dg-drawer-tab="text"]').click()
            await page.locator('#dgDrawerTextInput').fill('未确认测试文字')
            def unconfirmed(action, payload, body):
                if action == 'graphic_take':
                    payload['data']['degraded'] = True
                    payload['data']['ack'] = {'acked': False, 'delivered': True,
                                             'error': '主舞台未确认当前画面'}
            self.faults.command_reply = unconfirmed
            await page.locator('#dgDrawerTextPush').click()
            await expect(page.locator('#dgDrawerStatus')).to_contain_text('文字已提交，大屏未确认', timeout=8000)
            status = await page.locator('#dgDrawerStatus').inner_text()
            self.assertNotIn('文字已上屏', status, width)
            self.assertNotIn('资料已直接上屏', await page.locator('#guideSurface').inner_text(), width)
            takes = [c for c in self.backend.commands if c.get('action') == 'graphic_take']
            self.assertEqual(len(takes), 1, width)
            self.faults.command_reply = None
            await page.locator('#dgDrawerTextInput').fill('确认成功文字')
            await page.locator('#dgDrawerTextPush').click()
            await expect(page.locator('#dgDrawerStatus')).to_have_text('文字已上屏', timeout=8000)
            self.assertEqual(errors, [])
            await ctx.close()

    async def test_advance_waits_for_inflight_clear_and_uses_latest_revision(self):
        for width, height in ((1440, 900), (390, 844)):
            self.backend.reset()
            self.backend.seed_plan('demo-session', '旧会议环节')
            self.backend.plans['demo-session'].update(
                plan={'schema': 'kunyu-kickoff-plan/1', 'cues': [dict(c) for c in PLAN]}, version=2)
            self.faults.command_reply = None
            self.faults.command_gate = ''
            ctx, page, errors = await self.open_live(width, height)
            await page.locator('#dgDockGraphic').click()
            await page.locator('[data-dg-drawer-tab="text"]').click()
            await page.locator('#dgDrawerTextInput').fill('先上屏资料')
            await page.locator('#dgDrawerTextPush').click()
            await expect(page.locator('#dgDrawerStatus')).to_have_text('文字已上屏', timeout=8000)
            await page.locator('#dgDrawerClose').click()
            self.faults.command_gate = 'graphic_clear'
            started, release = self.faults.gate('command')
            await page.locator('#dgGraphicClear').click()
            await asyncio.wait_for(started.wait(), 8)
            await page.locator('#guideNext').click()
            await expect(page.locator('#guideNextDialog')).to_be_visible()
            await page.locator('#guideNextConfirm').click()
            await page.wait_for_timeout(400)
            self.assertEqual(self.backend.advance_posts, [], width)
            release.set()
            await self.wait_until(lambda: self.backend.current == 1, 8)
            self.assertEqual(len(self.backend.advance_posts), 1, width)
            posted = self.backend.advance_posts[0]
            self.assertEqual(posted['expected_revision'], self.backend.rev - 1, width)
            self.assertEqual(errors, [])
            await ctx.close()

    async def test_advance_does_not_fire_when_inflight_clear_fails(self):
        self.backend.reset()
        self.backend.seed_plan('demo-session', '旧会议环节')
        self.backend.plans['demo-session'].update(
            plan={'schema': 'kunyu-kickoff-plan/1', 'cues': [dict(c) for c in PLAN]}, version=2)
        ctx, page, errors = await self.open_live()
        await page.locator('#dgDockGraphic').click()
        await page.locator('[data-dg-drawer-tab="text"]').click()
        await page.locator('#dgDrawerTextInput').fill('先上屏资料')
        await page.locator('#dgDrawerTextPush').click()
        await expect(page.locator('#dgDrawerStatus')).to_have_text('文字已上屏', timeout=8000)
        await page.locator('#dgDrawerClose').click()
        def failed_clear(action, payload, body):
            if action == 'graphic_clear':
                payload['code'] = 'graphic_failed'
                payload['message'] = '撤下未确认'
        self.faults.command_reply = failed_clear
        self.faults.command_gate = 'graphic_clear'
        started, release = self.faults.gate('command')
        await page.locator('#dgGraphicClear').click()
        await asyncio.wait_for(started.wait(), 8)
        await page.locator('#guideNext').click()
        await expect(page.locator('#guideNextDialog')).to_be_visible()
        await page.locator('#guideNextConfirm').click()
        await page.wait_for_timeout(300)
        release.set()
        await page.wait_for_timeout(800)
        self.assertEqual(self.backend.advance_posts, [])
        self.assertEqual(self.backend.current, 0)
        self.assertIn('未推进', await page.locator('.director-agenda [data-v=notice]').inner_text())
        self.assertEqual(errors, [])
        await ctx.close()

    async def test_cancelled_start_aborts_opening_prewarm(self):
        ctx, page, errors = await self.open_before_start()
        await page.evaluate(PREWARM_ABORT_PROBE)
        self.faults.prewarm_gate = '开场致辞串词'
        started, release = self.faults.gate('prewarm')
        try:
            await page.locator('#guideNext').click()
            await expect(page.locator('dialog[open]')).to_contain_text('开始会议：')
            await asyncio.wait_for(started.wait(), 8)
            await page.locator('dialog[open] [data-a=no]').click()
            await expect(page.locator('dialog[open]')).to_have_count(0)
            await page.wait_for_timeout(400)
            calls = await page.evaluate('window.__prewarmCalls')
            opening = [c for c in calls if '开场致辞串词' in str(c.get('body') or '')]
            self.assertTrue(opening, 'opening prewarm was never requested')
            self.assertTrue(opening[-1]['aborted'],
                            'cancelling the start dialog left the opening prewarm running')
            self.assertEqual(self.backend.start_posts, [])
        finally:
            release.set()
            self.faults.prewarm_gate = ''
        self.assertEqual(errors, [])
        await ctx.close()

    async def test_failed_cue_save_aborts_advance_prewarm(self):
        ctx, page, errors = await self.open_live()
        await page.evaluate(PREWARM_ABORT_PROBE)
        self.faults.prewarm_gate = '季度回顾改稿'
        started, release = self.faults.gate('prewarm')
        try:
            await self.open_next_dialog(page)
            await page.locator('#guideNextInput').fill('季度回顾改稿')
            await asyncio.wait_for(started.wait(), 8)
            self.faults.save_status = 409
            await page.locator('#guideNextConfirm').click()
            await expect(page.locator('#guideNextStatus')).to_contain_text('保存未确认')
            await page.wait_for_timeout(400)
            calls = await page.evaluate('window.__prewarmCalls')
            advance = [c for c in calls if '季度回顾改稿' in str(c.get('body') or '')]
            self.assertTrue(advance and advance[-1]['aborted'],
                            'failed cue save left the advance prewarm running')
            self.assertEqual(self.backend.advance_posts, [])
        finally:
            release.set()
            self.faults.prewarm_gate = ''
            self.faults.save_status = 0
        self.assertEqual(errors, [])
        await ctx.close()

    async def test_caption_large_is_larger_and_inside_frame(self):
        self.backend.live = True
        self.backend.rundown_id = 'demo-session'
        self.backend.meeting_key = 'm'
        self.backend.instance_id = 'i'
        self.backend.started_at = 1010
        self.backend.agenda = self.backend.start_agenda(self.backend.plans['demo-session']['plan'])
        for width, height in ((390, 844), (1440, 900)):
            ctx = await self.context(width, height)
            page = await ctx.new_page()
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            await page.goto(self.base + '/index.html?show_control=1&rundown_id=demo-session',
                            wait_until='domcontentloaded')
            await page.wait_for_timeout(400)
            measured = {}
            for size in ('normal', 'large'):
                await page.evaluate("""size => {
                  const cap = document.getElementById('videoCaption');
                  cap.classList.remove('caption-size-small', 'caption-size-normal', 'caption-size-large');
                  cap.classList.add('caption-size-' + size);
                  document.getElementById('vcLine').innerHTML =
                    '<span class="vc-speaker">小泰</span><span class="vc-text">接下来，请主讲人为我们介绍年度战略，并说明各区域的执行计划。</span>';
                  cap.classList.add('show');
                  document.body.classList.remove('captions-off');
                }""", size)
                await page.wait_for_timeout(80)
                measured[size] = await page.evaluate("""() => {
                  const cap = document.getElementById('videoCaption'), line = document.getElementById('vcLine');
                  const frame = document.getElementById('videoFrame').getBoundingClientRect();
                  const box = line.getBoundingClientRect(), cr = cap.getBoundingClientRect();
                  return {font: parseFloat(getComputedStyle(line).fontSize),
                    inside: cr.bottom <= frame.bottom + 0.5 && cr.top >= frame.top - 0.5 &&
                      cr.left >= frame.left - 0.5 && cr.right <= frame.right + 0.5,
                    overflowX: document.documentElement.scrollWidth - innerWidth};
                }""")
            self.assertGreater(measured['large']['font'], measured['normal']['font'], width)
            self.assertTrue(measured['large']['inside'], width)
            self.assertLessEqual(measured['large']['overflowX'], 0, width)
            self.assertEqual(errors, [])
            await ctx.close()


if __name__ == '__main__':
    unittest.main()
