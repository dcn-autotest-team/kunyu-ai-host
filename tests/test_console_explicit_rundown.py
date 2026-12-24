"""#794 显式节目单链接不能被上一场本地缓存覆盖。

真实 console-next 前端 + 隔离 aiohttp fixture（不连 150/生产/真实会议）。
覆盖 `rundown` / `rundown_id` / `session` 深链、旧 A 缓存、缺失/404/503/
身份不符/非法/重复/冲突参数、同页重试、live C 权威优先与跨场控台拒绝。
"""
import asyncio
import copy
import json
import os
import tempfile
import time
import unittest
from aiohttp import web

from tests.test_home_start_meeting import FakeBackend, build_app

try:
    from playwright.async_api import async_playwright, expect
except ImportError:  # pragma: no cover
    async_playwright = None
    expect = None


def cue(cid, title, content, minutes=5, kind='fixed'):
    return {'id': cid, 'title': title, 'kind': kind, 'minutes': minutes, 'owner': '',
            'content': content, 'backup': '', 'topic': '', 'question': '', 'backupQuestion': ''}


def plan(*cues):
    return {'schema': 'kunyu-kickoff-plan/1', 'cues': list(cues)}


PLAN_A = plan(cue('a-open', '会议A开场', '会议A台词'))
PLAN_B = plan(cue('b-open', '会议B开场', '会议B台词'), cue('b-next', '会议B总结', '会议B总结台词', 3))
PLAN_C = plan(cue('c-open', '会议C进行中开场', '会议C当前台词'), cue('c-next', '会议C下一项', '会议C下一项台词', 3))

BLOCK_MEDIA = """(() => {
  window.WebSocket = class extends EventTarget { constructor() { super(); } send() {} close() {} };
  if (navigator.mediaDevices) for (const k of ['getUserMedia','getDisplayMedia'])
    navigator.mediaDevices[k] = async () => { throw Error('no media'); };
  window.RTCPeerConnection = class { constructor() {} };
  HTMLMediaElement.prototype.play = function () { return Promise.resolve(); };
})()"""

OLD_CACHE_JS = """(plan) => {
  const raw = JSON.stringify(plan);
  const ws = {rundownId: 'A', plan: raw, drafts: [], selected: 'cue:a-open'};
  sessionStorage.setItem('kunyu.session.workspace.v1.A', JSON.stringify(ws));
  sessionStorage.setItem('kunyu.demo.workspace', JSON.stringify(ws));
  sessionStorage.setItem('kunyu.console.agenda', raw);
  sessionStorage.setItem('kunyu.demo.plan', raw);
  localStorage.setItem('kunyu.demo.workspace.v1', JSON.stringify(ws));
  localStorage.setItem('kunyu.last-rundown.v1', 'A');
  localStorage.setItem('kunyu.session.mirror.v1.A', JSON.stringify(ws));
}"""


@unittest.skipIf(async_playwright is None, 'Playwright is required')
class ExplicitRundownBrowser(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.backend = FakeBackend()
        self.seed('A', PLAN_A)
        self.seed('B', PLAN_B)
        self.plan_faults = {}
        self.plan_delays = {}
        self.plan_requests = []
        self.app = build_app(self.backend)

        @web.middleware
        async def faults(request, handler):
            if request.path == '/api/show/rehearsal-plan' and request.method == 'GET':
                rid = request.query.get('rundown_id', '')
                if rid:
                    self.plan_requests.append(rid)
                    delay = self.plan_delays.get(rid)
                    if delay:
                        await asyncio.sleep(delay)
                    action = self.plan_faults.get(rid)
                    if action == '404':
                        return web.json_response({'code': 'not_found', 'message': 'not found'}, status=404)
                    if action == '503':
                        return web.json_response({'code': 'unavailable', 'message': 'unavailable'}, status=503)
                    if action == 'wrong':
                        return web.json_response({'plan': {**PLAN_A, 'rundef_id': 'A', 'rundown_id': 'A'},
                                                  'version': 2})
                    if action == 'malformed':
                        return web.json_response({'plan': {'rundown_id': rid, 'version': 2, 'plan': 'not-a-plan'}})
            return await handler(request)

        self.app.middlewares.append(faults)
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

    def seed(self, rid, plan_value, version=2, meeting_key=''):
        self.backend.plans[rid] = {
            'rundown_id': rid, 'meeting_key': meeting_key, 'actor': 'seed', 'version': version,
            'plan': copy.deepcopy(plan_value), 'updated_at': '2026-12-23T00:00:00Z',
            'updated_by': 'seed',
        }
        return self.backend.plans[rid]

    def make_live(self, rid='C', plan_value=PLAN_C):
        self.seed(rid, plan_value, version=3, meeting_key='')
        self.backend.live = True
        self.backend.done = False
        self.backend.rundown_id = rid
        self.backend.meeting_key = 'meet-' + rid
        self.backend.instance_id = 'inst-' + rid
        self.backend.plan_version = 3
        self.backend.agenda = self.backend.start_agenda(plan_value)
        self.backend.current = 0
        self.backend.started_at = 1010
        self.backend.rev += 1

    def hold_lease(self, lease_id='old-lease', actor='old-actor'):
        self.backend.lease = {
            'id': lease_id, 'actor': actor, 'control_run': 'run-' + lease_id,
            'expires_at': int(time.time() * 1000) + 290000,
        }

    async def new_page(self, width=1440, height=900, cache=True):
        ctx = await self.browser.new_context(
            viewport={'width': width, 'height': height}, has_touch=width < 660, locale='zh-CN')
        self.addAsyncCleanup(ctx.close)
        await ctx.add_init_script(BLOCK_MEDIA)
        if cache:
            await ctx.add_init_script(
                "if (window === top) { sessionStorage.setItem('seeded-cache', '1'); }")
        page = await ctx.new_page()
        page.set_default_timeout(12000)
        self.errors = []
        page.on('pageerror', lambda error: self.errors.append(str(error)))
        return ctx, page

    async def open(self, page, query, width=1440):
        url = self.base + '/console-next.html?rehearsal=1&remote=1' + query
        await page.goto(url, wait_until='domcontentloaded')
        await expect(page.locator('#directorGuide')).to_be_visible()

    async def seed_old_cache(self, page, plan_value=PLAN_A, extra_js=''):
        await page.evaluate(OLD_CACHE_JS, plan_value)
        if extra_js:
            await page.evaluate(extra_js)

    def writes(self):
        return [(e['method'], e['path']) for e in self.backend.exchanges
                if e['method'] in ('PUT', 'POST') and
                (e['path'].startswith('/api/show/rehearsal-plan') or
                 e['path'].startswith('/api/show/meeting-session') or
                 e['path'].startswith('/api/show/rundown/start'))]

    def commands(self):
        return self.backend.commands

    def reset_backend(self):
        self.backend.__init__()
        self.plan_faults = {}
        self.plan_delays = {}
        self.plan_requests = []

    async def test_explicit_rundown_and_rundown_id_override_old_A_cache(self):
        for width in (1440, 390):
            for param in ('rundown', 'rundown_id'):
                with self.subTest(width=width, param=param):
                    self.reset_backend()
                    self.seed('A', PLAN_A)
                    self.seed('B', PLAN_B)
                    ctx, page = await self.new_page(width, 900)
                    # Seed A cache on the origin first.
                    await page.goto(self.base + '/index.html', wait_until='domcontentloaded')
                    await self.seed_old_cache(page)
                    await self.open(page, f'&{param}=B', width)
                    await expect(page.locator('#guideTitle')).to_have_text('会议B开场')
                    await expect(page.locator('#guideScript')).to_have_text('会议B台词')
                    body = await page.locator('#directorGuide').inner_text()
                    self.assertNotIn('会议A开场', body)
                    self.assertNotIn('会议A台词', body)
                    self.assertEqual(await page.locator('#guideMode').inner_text(), '开会准备')
                    # Explicit non-handoff read never PUTs or starts a meeting.
                    self.assertEqual(self.writes(), [])
                    self.assertEqual(self.backend.start_posts, [])
                    self.assertIn('B', self.plan_requests)
                    # Old A local plan and LAST pointer remain untouched.
                    state = await page.evaluate("""() => ({
                      demo: JSON.parse(localStorage.getItem('kunyu.demo.workspace.v1') || 'null'),
                      last: localStorage.getItem('kunyu.last-rundown.v1'),
                    })""")
                    self.assertEqual(state['demo']['rundownId'], 'A')
                    self.assertIn('会议A开场', state['demo']['plan'])
                    self.assertEqual(state['last'], 'A')
                    self.assertEqual(self.errors, [])
                    await ctx.close()

    async def test_missing_and_faulty_explicit_B_show_error_and_same_page_retry(self):
        cases = [('404', '404'), ('503', '503'), ('wrong', 'wrong'), ('malformed', 'malformed')]
        for label, fault in cases:
            with self.subTest(label=label):
                self.reset_backend()
                self.seed('A', PLAN_A)
                self.seed('B', PLAN_B)
                self.plan_faults['B'] = fault
                ctx, page = await self.new_page()
                await page.goto(self.base + '/index.html', wait_until='domcontentloaded')
                await self.seed_old_cache(page)
                await self.open(page, '&rundown_id=B')
                await expect(page.locator('#guideNext')).to_have_text('重新加载节目单')
                body = await page.locator('#directorGuide').inner_text()
                self.assertIn('指定节目单未加载', body)
                self.assertNotIn('会议A开场', body)
                self.assertNotIn('会议A台词', body)
                self.assertEqual(self.writes(), [])
                self.assertEqual(self.backend.start_posts, [])
                self.assertEqual([c for c in self.commands() if c.get('action') == 'lease_acquire'], [])
                self.assertEqual(await page.evaluate("localStorage.getItem('kunyu.last-rundown.v1')"), 'A')
                # Clear the fault and retry in place: same URL, B now loads.
                self.plan_faults.pop('B', None)
                self.seed('B', PLAN_B)
                url_before = page.url
                await page.locator('#guideNext').click()
                await expect(page.locator('#guideTitle')).to_have_text('会议B开场')
                self.assertEqual(page.url.split('#')[0], url_before.split('#')[0])
                self.assertEqual(self.errors, [])
                await ctx.close()
        # Missing record (200 plan:null) has the same explicit rejection + retry.
        with self.subTest(label='missing'):
            self.reset_backend()
            self.seed('A', PLAN_A)
            ctx, page = await self.new_page()
            await page.goto(self.base + '/index.html', wait_until='domcontentloaded')
            await self.seed_old_cache(page)
            await self.open(page, '&rundown=B')
            await expect(page.locator('#guideNext')).to_have_text('重新加载节目单')
            body = await page.locator('#directorGuide').inner_text()
            self.assertIn('指定节目单未加载', body)
            self.assertNotIn('会议A开场', body)
            self.assertEqual(self.writes(), [])
            self.assertEqual(self.backend.start_posts, [])
            self.assertEqual([c for c in self.commands() if c.get('action') == 'lease_acquire'], [])
            self.assertEqual(await page.evaluate("localStorage.getItem('kunyu.last-rundown.v1')"), 'A')
            # Add B on the server, retry same page.
            self.seed('B', PLAN_B)
            await page.locator('#guideNext').click()
            await expect(page.locator('#guideTitle')).to_have_text('会议B开场')
            self.assertEqual(self.writes(), [])
            self.assertEqual(self.errors, [])
            await ctx.close()

    async def test_network_failures_do_not_fallback_to_old_A_and_can_retry(self):
        for target in ('plan', 'authority'):
            with self.subTest(target=target):
                self.reset_backend()
                self.seed('A', PLAN_A)
                self.seed('B', PLAN_B)
                ctx, page = await self.new_page()
                await page.goto(self.base + '/index.html', wait_until='domcontentloaded')
                await self.seed_old_cache(page)
                pattern = ('**/api/show/rehearsal-plan?rundown_id=B*' if target == 'plan'
                           else '**/api/show/meeting-session*')

                async def abort(route):
                    await route.abort('failed')

                await page.route(pattern, abort)
                await self.open(page, '&rundown_id=B')
                await expect(page.locator('#guideNext')).to_have_text('重新加载节目单')
                body = await page.locator('#directorGuide').inner_text()
                self.assertIn('指定节目单未加载', body)
                self.assertNotIn('会议A开场', body)
                self.assertNotIn('会议A台词', body)
                self.assertEqual(self.writes(), [])
                self.assertEqual(self.backend.start_posts, [])
                self.assertEqual([c for c in self.commands() if c.get('action') == 'lease_acquire'], [])
                self.assertEqual(await page.evaluate("localStorage.getItem('kunyu.last-rundown.v1')"), 'A')
                await page.unroute(pattern, abort)
                await page.locator('#guideNext').click()
                await expect(page.locator('#guideTitle')).to_have_text('会议B开场')
                self.assertEqual(self.writes(), [])
                self.assertEqual(self.errors, [])
                await ctx.close()

    async def test_slow_explicit_B_stays_loading_and_live_C_wins_late_response(self):
        # Slow B load must not flash old A or a ready button while verifying.
        self.reset_backend()
        self.seed('A', PLAN_A)
        self.seed('B', PLAN_B)
        self.plan_delays['B'] = 1.2
        ctx, page = await self.new_page()
        await page.goto(self.base + '/index.html', wait_until='domcontentloaded')
        await self.seed_old_cache(page)
        await self.open(page, '&rundown_id=B')
        await expect(page.locator('#guideTitle')).to_have_text('正在加载指定节目单…')
        self.assertTrue(await page.locator('#guideNext').is_disabled())
        body = await page.locator('#directorGuide').inner_text()
        self.assertNotIn('会议A开场', body)
        self.assertNotIn('会议A台词', body)
        await expect(page.locator('#guideTitle')).to_have_text('会议B开场')
        await expect(page.locator('#guideNext')).to_be_enabled()
        self.assertEqual(self.writes(), [])
        self.assertEqual(self.errors, [])
        await ctx.close()
        # Live C authority wins even when the slow explicit-B response arrives later.
        self.reset_backend()
        self.seed('A', PLAN_A)
        self.seed('B', PLAN_B)
        self.make_live('C')
        self.plan_delays['B'] = 1.2
        ctx, page = await self.new_page()
        await page.goto(self.base + '/index.html', wait_until='domcontentloaded')
        await self.seed_old_cache(page)
        await self.open(page, '&rundown_id=B')
        await expect(page.locator('#guideTitle')).to_have_text('正在加载指定节目单…')
        await expect(page.locator('#guideTitle')).to_have_text('会议C进行中开场', timeout=5000)
        await expect(page.locator('#guideNext')).to_have_text('接管当前会议')
        body = await page.locator('#directorGuide').inner_text()
        self.assertNotIn('会议B开场', body)
        self.assertNotIn('会议A开场', body)
        self.assertEqual(self.writes(), [])
        self.assertEqual(self.backend.start_posts, [])
        self.assertEqual([c for c in self.commands() if c.get('action') == 'lease_acquire'], [])
        self.assertEqual(self.errors, [])
        await ctx.close()

    async def test_invalid_duplicate_and_conflicting_params_are_rejected(self):
        queries = [
            '&rundown_id=bad/id',
            '&rundown_id=',
            '&rundown_id=B&rundown_id=B',
            '&rundown=A&rundown_id=B',
            '&session=B&rundown_id=A',
        ]
        for query in queries:
            with self.subTest(query=query):
                self.reset_backend()
                self.seed('A', PLAN_A)
                self.seed('B', PLAN_B)
                ctx, page = await self.new_page()
                await page.goto(self.base + '/index.html', wait_until='domcontentloaded')
                await self.seed_old_cache(page)
                await self.open(page, query)
                await expect(page.locator('#guideNext')).to_have_text('重新加载节目单')
                body = await page.locator('#directorGuide').inner_text()
                self.assertIn('指定节目单未加载', body)
                self.assertNotIn('会议A开场', body)
                self.assertEqual(self.writes(), [])
                self.assertEqual(self.backend.start_posts, [])
                self.assertEqual([c for c in self.commands() if c.get('action') == 'lease_acquire'], [])
                self.assertEqual(self.errors, [])
                await ctx.close()

    async def test_live_C_authority_wins_without_auto_lease_or_writes(self):
        for width in (1440, 390):
            with self.subTest(width=width):
                self.reset_backend()
                self.seed('A', PLAN_A)
                self.seed('B', PLAN_B)
                self.make_live('C')
                ctx, page = await self.new_page(width, 900)
                await page.goto(self.base + '/index.html', wait_until='domcontentloaded')
                await self.seed_old_cache(page)
                await self.open(page, '&rundown_id=B', width)
                await expect(page.locator('#guideTitle')).to_have_text('会议C进行中开场')
                await expect(page.locator('#guideNext')).to_have_text('接管当前会议')
                body = await page.locator('#directorGuide').inner_text()
                self.assertNotIn('会议B开场', body)
                self.assertNotIn('会议A开场', body)
                self.assertEqual(self.writes(), [])
                self.assertEqual(self.backend.start_posts, [])
                self.assertEqual([c for c in self.commands() if c.get('action') == 'lease_acquire'], [])
                self.assertEqual(self.errors, [])
                await ctx.close()

    async def test_cross_session_old_writable_lease_cannot_send_commands(self):
        for width in (1440, 390):
            for query, lease_session in (('&rundown_id=B', 'C'), ('&session=B', 'B')):
                with self.subTest(width=width, query=query):
                    self.reset_backend()
                    self.seed('A', PLAN_A)
                    self.seed('B', PLAN_B)
                    self.make_live('C')
                    self.hold_lease()
                    ctx, page = await self.new_page(width, 900)
                    await ctx.add_init_script(f"""(() => {{
                      if (window !== top) return;
                      sessionStorage.setItem('kunyu_show_actor_v1', 'old-actor');
                      sessionStorage.setItem('kunyu_console_tab_control_v2', JSON.stringify(
                        {{id: 'old-lease', actor: 'old-actor', run: 'run-old-lease', session: {json.dumps(lease_session)}}}));
                      localStorage.setItem('kunyu.last-rundown.v1', 'A');
                    }})()""")
                    # Same-origin navigation lets the client try to restore the old lease.
                    await page.goto(self.base + '/index.html', wait_until='domcontentloaded')
                    await page.evaluate(
                        "url => location.assign(url)",
                        self.base + '/console-next.html?rehearsal=1&remote=1' + query)
                    await expect(page.locator('#guideTitle')).to_have_text('会议C进行中开场')
                    await expect(page.locator('#guideNext')).to_have_text('接管当前会议')
                    if query == '&session=B':
                        # The old B lease is actually restored and still writable,
                        # yet explicit live-conflict must keep show commands disabled.
                        await page.wait_for_function('KunyuRehearsal.status().writable === true', timeout=4000)
                    for selector in ('#guideCaptions', '#guideInterrupt', '#guideAdvanced'):
                        self.assertTrue(await page.locator(selector).is_disabled(), selector)
                    # Attempt clicks the way an operator might; nothing reaches the server.
                    await page.locator('#guideCaptions').dispatch_event('click')
                    await page.locator('#guideInterrupt').dispatch_event('click')
                    await page.locator('#guideAdvanced').dispatch_event('click')
                    await page.wait_for_timeout(400)
                    paths = [(e['method'], e['path']) for e in self.backend.exchanges
                             if e['method'] == 'POST']
                    self.assertNotIn('/api/host/speak', [p for _, p in paths])
                    self.assertNotIn('/api/host/interrupt', [p for _, p in paths])
                    self.assertEqual([c for c in self.commands() if c.get('action') in
                                      ('captions_set', 'say_text', 'lease_acquire')], [])
                    self.assertEqual(self.writes(), [])
                    self.assertEqual(self.errors, [])
                    await ctx.close()

    async def test_late_live_meeting_overrides_loaded_explicit_B(self):
        self.reset_backend()
        self.seed('A', PLAN_A)
        self.seed('B', PLAN_B)
        self.hold_lease('other-lease', 'someone-else')
        ctx, page = await self.new_page()
        await page.goto(self.base + '/index.html', wait_until='domcontentloaded')
        await self.seed_old_cache(page)
        await self.open(page, '&rundown_id=B')
        await expect(page.locator('#guideTitle')).to_have_text('会议B开场')
        # Another meeting starts after B was accepted: server authority wins and
        # the page must not acquire a lease or write B.
        self.make_live('C')
        await page.evaluate("KunyuDirectorMeetingReturn.refresh()")
        await expect(page.locator('#guideTitle')).to_have_text('会议C进行中开场')
        await expect(page.locator('#guideNext')).to_have_text('接管当前会议')
        self.assertEqual(self.writes(), [])
        self.assertEqual([c for c in self.commands() if c.get('action') == 'lease_acquire'], [])
        self.assertEqual(self.errors, [])
        await ctx.close()

    async def test_same_live_meeting_restores_old_lease_and_keeps_controls(self):
        self.reset_backend()
        self.seed('A', PLAN_A)
        self.make_live('C')
        self.hold_lease()
        ctx, page = await self.new_page()
        await ctx.add_init_script("""(() => {
          if (window !== top) return;
          sessionStorage.setItem('kunyu_show_actor_v1', 'old-actor');
          sessionStorage.setItem('kunyu_console_tab_control_v2', JSON.stringify(
            {id: 'old-lease', actor: 'old-actor', run: 'run-old-lease', session: 'C'}));
        })()""")
        await page.goto(self.base + '/index.html', wait_until='domcontentloaded')
        await page.evaluate(
            "url => location.assign(url)",
            self.base + '/console-next.html?rehearsal=1&remote=1&session=C')
        await expect(page.locator('#guideTitle')).to_have_text('会议C进行中开场')
        await expect(page.locator('#guideMode')).to_have_text('会议进行中')
        await expect(page.locator('#guideInterrupt')).to_be_enabled()
        self.assertFalse(await page.locator('#guideCaptions').is_disabled())
        self.assertEqual(await page.evaluate('KunyuRehearsal.status().writable'), True)
        self.assertEqual(self.errors, [])
        await ctx.close()

    async def test_scoped_mirror_restore_and_pending_draft_are_preserved(self):
        self.reset_backend()
        self.seed('A', PLAN_A)
        self.seed('B', PLAN_B)
        ctx, page = await self.new_page()
        await page.goto(self.base + '/index.html', wait_until='domcontentloaded')
        # B has only a localStorage mirror (simulates restored browser tab) plus
        # a pending local edit that is ahead of the server.
        pending_b = plan(cue('b-open', '会议B开场', '会议B待同步台词'), cue('b-next', '会议B总结', '会议B总结台词', 3))
        await page.evaluate("""([publicPlan, pendingPlan]) => {
          const canonical = p => KunyuKickoffCore.exportPlan(KunyuKickoffCore.importPlan(JSON.stringify(p)));
          const pending = canonical(pendingPlan);
          localStorage.setItem('kunyu.last-rundown.v1', 'A');
          localStorage.setItem('kunyu.demo.workspace.v1', JSON.stringify({
            rundownId: 'A', plan: canonical(publicPlan), drafts: []}));
          localStorage.setItem('kunyu.session.mirror.v1.B', JSON.stringify({
            rundownId: 'B', plan: pending, drafts: [], selected: 'cue:b-open'}));
          sessionStorage.setItem('kunyu.compact-sync.B', JSON.stringify({
            id: 'B', plan: pending, base: pending, version: 2, status: 'error'}));
        }""", [PLAN_A, pending_b])
        await self.open(page, '&rundown_id=B')
        await expect(page.locator('#guideScript')).to_have_text('会议B待同步台词')
        await expect(page.locator('#guideTitle')).to_have_text('会议B开场')
        self.assertEqual(await page.locator('#guideNext').inner_text(), '重试同步')
        self.assertEqual(self.writes(), [])
        self.assertEqual(self.errors, [])
        await ctx.close()

    async def test_default_no_id_and_handoff_paths_still_work(self):
        # No-ID entry retains server latest restore.
        self.reset_backend()
        self.seed('A', PLAN_A)
        self.seed('B', copy.deepcopy(PLAN_B))
        self.backend.plans['B']['updated_at'] = '2026-12-23T05:00:00Z'
        ctx, page = await self.new_page()
        await self.open(page, '')
        await expect(page.locator('#guideTitle')).to_have_text('会议B开场')
        self.assertEqual(self.errors, [])
        await ctx.close()
        # Explicit handoff still loads the handed plan and can save it once.
        self.reset_backend()
        self.seed('A', PLAN_A)
        self.seed('B', copy.deepcopy(PLAN_B))
        ctx, page = await self.new_page()
        await page.goto(self.base + '/index.html', wait_until='domcontentloaded')
        await page.evaluate("plan => sessionStorage.setItem('kunyu.console.agenda', JSON.stringify(plan))", PLAN_B)
        await self.open(page, '&agenda=loaded&rundown=B')
        await expect(page.locator('#guideTitle')).to_have_text('会议B开场')
        await expect(page.locator('#guideScript')).to_have_text('会议B台词')
        await page.wait_for_timeout(500)
        writes = [e for e in self.backend.exchanges if e['method'] == 'PUT' and
                  e['path'] == '/api/show/rehearsal-plan']
        self.assertLessEqual(len(writes), 1)
        self.assertEqual(self.errors, [])
        await ctx.close()


if __name__ == '__main__':
    unittest.main()
