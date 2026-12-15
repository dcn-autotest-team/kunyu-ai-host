"""#446 试听页：真实 Chromium、控制面鉴权、刷新任务与落盘；只在本机生成静音 WAV。

CI 不安装数字人引擎。列表、节目设置与样本读取由轻量 HTTP 夹具提供，
写入/轮询用真实 tts_ab_routes，/kunyu/ 用真实路径中继；不连接生产。
"""
import asyncio
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import urlsplit

from aiohttp import web
from aiohttp.test_utils import TestServer

try:
    from playwright.async_api import async_playwright, expect
except ImportError:
    async_playwright = None

from deploy.relay.kunyu_path_proxy import Handler, ProxyConfig, ThreadingHTTPServer, _drop_upstream_connection
from server import tts_ab_routes as ab
from server.auth_middleware import control_auth_middleware
from tests.test_tts_ab_refresh import FakeTts

ROOT = Path(__file__).resolve().parents[1]
TOKEN = 'fixture-control-only'


@unittest.skipUnless(async_playwright, 'Playwright not installed')
class VoiceAbBrowser(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.file = self.folder / 'manifest.json'
        env = mock.patch.dict(os.environ, {
            'VOICE_AB_DIR': folder.name, 'KUNYU_CONTROL_TOKEN': TOKEN,
        })
        env.start()
        self.addCleanup(env.stop)
        self.tts = FakeTts()
        self.release = asyncio.Event()
        self.release.set()

        async def speech(request):
            await self.release.wait()
            return await self.tts.speech(request)

        engine = web.Application()
        engine.router.add_get('/v1/audio/voices', self.tts.list_voices)
        engine.router.add_post('/v1/audio/speech', speech)
        local = TestServer(engine)
        await local.start_server()
        self.addAsyncCleanup(local.close)

        self.posts, self.polls = [], []
        self.reads = 0
        self.read_error = False

        @web.middleware
        async def record(request, handler):
            if request.method == 'POST':
                self.posts.append((request.path, await request.json()))
            if '/refresh/' in request.path:
                self.polls.append(request.path)
            return await handler(request)

        async def catalogue(request):
            return web.json_response({'code': 0, 'data': {'voices': self.tts.voices}})

        async def programme(request):
            return web.json_response({'code': 0, 'data': {'voice': self.tts.voices[0]}})

        async def manifest(request):
            self.reads += 1
            if self.read_error:
                return web.Response(status=502, text='<html>private gateway message</html>')
            data = ab._read_manifest(self.folder) or {'voices': {}, 'sentences': [], 'missing': True}
            return web.json_response({'code': 0, 'data': data})

        async def audio(request):
            name = request.match_info['name']
            if name not in ab._manifest_files(ab._read_manifest(self.folder)):
                raise web.HTTPNotFound()
            return web.FileResponse(self.folder / name)

        app = web.Application(middlewares=[control_auth_middleware, record])
        os.environ['TTS_SERVER'] = str(local.make_url('/'))
        app.router.add_get('/api/host/voices', catalogue)
        app.router.add_get('/api/programme', programme)
        app.router.add_get('/api/tts/ab', manifest)
        app.router.add_get('/api/tts/ab/{name}', audio)
        ab.setup_tts_ab_routes(app)
        app.router.add_static('/', ROOT / 'web')
        self.server = TestServer(app)
        await self.server.start_server()
        self.addAsyncCleanup(self.server.close)
        self.addCleanup(self.release.set)
        pw = await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        self.browser = await pw.chromium.launch(executable_path=os.getenv('KUNYU_TEST_CHROMIUM'))
        self.addAsyncCleanup(self.browser.close)

    async def open_page(self, width=1366, *, proxy=False, authorized=True):
        url = str(self.server.make_url('/voice_ab.html'))
        if proxy:
            class LocalRelay(Handler):
                def log_message(self, *args):
                    pass

                def finish(self):
                    try:
                        super().finish()
                    finally:
                        _drop_upstream_connection('http', *self.config.app)

            LocalRelay.config = ProxyConfig('/kunyu', ('127.0.0.1', self.server.port),
                                            ('127.0.0.1', 9), '', '', 'http', 'http')
            relay = ThreadingHTTPServer(('127.0.0.1', 0), LocalRelay)
            self.addCleanup(relay.server_close)
            self.addAsyncCleanup(asyncio.to_thread, relay.shutdown)
            threading.Thread(target=relay.serve_forever, daemon=True).start()
            url = f'http://127.0.0.1:{relay.server_port}/kunyu/voice_ab.html'
        page = await self.browser.new_page(viewport={'width': width, 'height': 844})
        self.addAsyncCleanup(page.close)
        page.set_default_timeout(6000)
        if authorized:
            await page.add_init_script(f"localStorage.setItem('kunyu_control_token_v1', '{TOKEN}')")
        self.errors, self.urls = [], []
        page.on('pageerror', lambda e: self.errors.append(str(e)))
        page.on('request', lambda r: self.urls.append(r.url))
        await page.goto(url)
        self.button = page.locator('#generateBtn')
        self.status = page.locator('#generateStatus')
        if authorized:
            await expect(self.button).to_be_enabled()
        return page

    async def test_sync_reloads_disk_and_plays_authenticated_wavs(self):
        page = await self.open_page()
        await page.select_option('#voiceA', self.tts.voices[2])
        await page.select_option('#voiceB', self.tts.voices[1])
        await self.button.click()
        await expect(self.status).to_contain_text('已保存')
        self.assertEqual(self.posts, [('/api/tts/ab/refresh', {
            'voice_a': self.tts.voices[2], 'voice_b': self.tts.voices[1]})])
        self.assertEqual(self.polls, [])
        self.assertEqual(self.reads, 2)
        saved = json.loads(self.file.read_text(encoding='utf-8'))
        self.assertEqual(len(self.tts.calls), 12)
        self.assertEqual(await page.locator('audio').count(), 12)
        await page.reload()
        await expect(page.locator('#meta')).to_contain_text(saved['generated_at'])
        await expect(page.locator('#voiceA')).to_have_value(self.tts.voices[2])
        await expect(page.locator('#voiceB')).to_have_value(self.tts.voices[1])
        await page.click('#s0Pair')
        await expect(page.locator('#s0Status')).to_have_text('顺播完成')
        for side in 'AB':
            filename = saved['sentences'][0]['files'][side]
            self.assertIn('/api/tts/ab/' + filename, [urlsplit(u).path for u in self.urls])
        self.assertFalse(any('/v1/audio/' in u or TOKEN in u for u in self.urls))
        self.assertEqual(self.errors, [])

    async def test_mobile_relay_polls_resumes_without_resubmitting(self):
        self.file.write_text(json.dumps({
            'generated_at': '2020-01-01 00:00:00', 'voices': {},
            'sentences': [{'id': 'one', 'label': '开场', 'text': '保留自定义句。'}],
        }), encoding='utf-8')
        self.release.clear()
        page = await self.open_page(390, proxy=True)
        with mock.patch.object(ab, 'SYNC_DEADLINE_SEC', 0.02):
            await self.button.click()
            await expect(self.status).to_contain_text('后台生成')
            await expect(page.locator('#voiceA')).to_be_disabled()
            await expect(page.locator('#voiceB')).to_be_disabled()
            await page.get_by_role('button', name='停止等待').click()
            await expect(self.status).to_contain_text('已停止等待')
            await expect(page.locator('#meta')).to_contain_text('2020-01-01')
            await page.get_by_role('button', name='继续查看').click()
            self.release.set()
            await expect(self.status).to_contain_text('已保存')
        self.assertEqual(len(self.posts), 1)
        self.assertTrue(self.polls)
        self.assertEqual(len(set(self.polls)), 1)
        self.assertEqual(len(self.tts.calls), 2)
        await page.reload()
        saved = json.loads(self.file.read_text(encoding='utf-8'))
        await expect(page.locator('#meta')).to_contain_text(saved['generated_at'])
        await expect(page.locator('.ab-label')).to_have_text('开场')
        await expect(page.locator('.ab-text')).to_have_text('保留自定义句。')
        await page.click('#s0Pair')
        await expect(page.locator('#s0Status')).to_have_text('顺播完成')
        self.assertTrue(all('/kunyu/api/' in u for u in self.urls if '/api/' in u))
        self.assertFalse(any('/_tts/' in u or TOKEN in u for u in self.urls))
        self.assertTrue(await page.evaluate('document.documentElement.scrollWidth <= innerWidth'))
        self.assertEqual(self.errors, [])

    async def test_timeout_only_stops_waiting_and_can_resume(self):
        self.release.clear()
        page = await self.open_page(320)
        await page.clock.install()
        with mock.patch.object(ab, 'SYNC_DEADLINE_SEC', 0.02):
            await self.button.click()
            await expect(self.status).to_contain_text('后台生成')
            await page.clock.fast_forward(125_000)
            await expect(self.status).to_contain_text('等待超时')
            await page.get_by_role('button', name='继续查看').click()
            self.release.set()
            await expect(self.status).to_contain_text('已保存')
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(self.errors, [])

    async def test_failure_preserves_previous_and_ambiguous_readback_does_not_repost(self):
        page = await self.open_page(390)
        await page.select_option('#voiceB', self.tts.voices[0])
        await expect(self.button).to_be_disabled()
        await expect(self.status).to_contain_text('不同音色')
        await page.select_option('#voiceB', self.tts.voices[1])
        await self.button.click()
        await expect(self.status).to_contain_text('已保存')
        previous = self.file.read_bytes()
        self.tts.fail_after = len(self.tts.calls)
        await page.select_option('#voiceB', self.tts.voices[2])
        await self.button.click()
        await expect(self.status).to_contain_text('生成失败')
        self.assertEqual(self.file.read_bytes(), previous)
        await page.click('#s0Pair')
        await expect(page.locator('#s0Status')).to_have_text('顺播完成')
        self.tts.fail_after = None
        self.read_error = True
        await self.button.click()
        await expect(self.status).to_contain_text('未能确认')
        await expect(self.status).not_to_contain_text('已保存')
        self.assertNotIn('private gateway', await page.locator('body').inner_text())
        self.read_error = False
        await page.get_by_role('button', name='继续查看').click()
        await expect(self.status).to_contain_text('已保存')
        self.assertEqual(len(self.posts), 3)
        self.assertEqual(self.errors, [])

    async def test_another_page_replaces_the_shared_samples_before_retry(self):
        page = await self.open_page()
        self.read_error = True
        await self.button.click()
        await expect(self.status).to_contain_text('未能确认')
        self.read_error = False
        other = await self.open_page(390)
        await other.select_option('#voiceB', self.tts.voices[2])
        await self.button.click()
        await expect(self.status).to_contain_text('已保存')
        await page.get_by_role('button', name='继续查看').click()
        await expect(page.locator('#generateStatus')).to_contain_text('不一致')
        await expect(page.locator('#voiceB')).to_have_value(self.tts.voices[2])
        self.assertEqual(len(self.posts), 2)

    async def test_poll_gateway_error_resume_and_expired_task(self):
        self.release.clear()
        page = await self.open_page()
        with mock.patch.object(ab, 'SYNC_DEADLINE_SEC', 0.02):
            await page.route('**/refresh/*', lambda r: r.fulfill(status=502, body='gateway'), times=1)
            await self.button.click()
            await expect(self.status).to_contain_text('未能确认生成进度')
            async with page.expect_response(lambda r: '/refresh/' in r.url) as poll:
                await page.get_by_role('button', name='继续查看').click()
            self.assertEqual((await (await poll.value).json())['data']['status'], 'running')
            self.release.set()
            await expect(self.status).to_contain_text('已保存')
            self.assertEqual(len(self.posts), 1)
            self.release.clear()
            await self.button.click()
            await expect(self.status).to_contain_text('后台生成')
            await page.route('**/refresh/*', lambda r: r.fulfill(status=404, json={'code': 'not_found'}))
            self.release.set()
            await expect(self.status).to_contain_text('已过期')
            await expect(self.button).to_have_text('生成样本')
            self.assertEqual(len(self.posts), 2)
            self.assertEqual(self.errors, [])

    async def test_control_token_required(self):
        await self.open_page(390, proxy=True, authorized=False)
        await expect(self.status).to_contain_text('授权')
        await expect(self.button).to_be_disabled()
        self.assertEqual(self.posts, [])
        self.assertEqual(self.tts.calls, [])
        self.assertEqual(self.errors, [])
