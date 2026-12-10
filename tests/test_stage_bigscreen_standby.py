"""浅色/深色大屏待机：没有真实首帧时不能露出黑屏。"""
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright, expect

WEB = Path(__file__).resolve().parents[1] / 'web'


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class BigscreenStandby(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server = ThreadingHTTPServer(('127.0.0.1', 0), partial(Quiet, directory=WEB))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)
        cls.url = f'http://127.0.0.1:{server.server_port}/'
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(args=['--no-sandbox'])
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.p = self.browser.new_page(viewport={'width': 1440, 'height': 900})
        self.addCleanup(self.p.close)

    def enter(self, theme):
        page = self.p
        page.goto(self.url + 'index.html', wait_until='domcontentloaded')
        page.wait_for_timeout(500)
        if theme == 'light':
            page.evaluate("window.KunyuTheme.apply('light')")
            page.wait_for_timeout(250)
        page.locator('header .brand').click()
        page.wait_for_timeout(700)
        return page

    def state(self):
        return self.p.evaluate('''() => {
            const b = document.getElementById('bigscreen');
            const e = document.getElementById('bigscreenEmpty');
            const v = document.getElementById('bigscreenVideo');
            return {
                theme: document.documentElement.dataset.theme,
                bg: getComputedStyle(b).backgroundColor,
                standby: b.classList.contains('is-standby'),
                empty: getComputedStyle(e).display,
                emptyBg: getComputedStyle(e).backgroundColor,
                videoBg: getComputedStyle(v).backgroundColor,
                width: v.videoWidth,
                height: v.videoHeight,
                ready: v.readyState
            };
        }''' )

    def set_stream(self, width, height, color):
        self.p.evaluate('''([width, height, color]) => {
            const c = document.createElement('canvas');
            c.width = width; c.height = height;
            const ctx = c.getContext('2d');
            ctx.fillStyle = color; ctx.fillRect(0, 0, width, height);
            document.getElementById('video').srcObject = c.captureStream(10);
            document.getElementById('video').play().catch(() => {});
            syncBigscreenVideo();
        }''', [width, height, color])

    def test_light_standby_is_not_black(self):
        self.enter('light')
        state = self.state()
        self.assertEqual(state['theme'], 'light')
        self.assertEqual(state['bg'], 'rgb(255, 255, 255)')
        self.assertEqual(state['empty'], 'flex')
        self.assertTrue(state['standby'])
        self.assertEqual(state['emptyBg'], 'rgb(244, 244, 245)')

    def test_light_placeholder_frame_keeps_standby_poster(self):
        page = self.enter('light')
        self.set_stream(2, 2, '#000')
        page.wait_for_timeout(700)
        state = self.state()
        self.assertEqual(state['width'], 2)
        self.assertEqual(state['height'], 2)
        self.assertEqual(state['empty'], 'flex')
        self.assertTrue(state['standby'])
        self.assertEqual(state['bg'], 'rgb(255, 255, 255)')

    def test_light_real_frame_leaves_standby(self):
        page = self.enter('light')
        self.set_stream(320, 180, '#2a6')
        page.wait_for_timeout(700)
        state = self.state()
        self.assertGreater(state['width'], 2)
        self.assertEqual(state['empty'], 'none')
        self.assertFalse(state['standby'])
        self.assertEqual(state['bg'], 'rgb(255, 255, 255)')

    def test_bigscreen_logo_stays_one_wide_mark(self):
        for theme in ('light', 'dark'):
            with self.subTest(theme=theme):
                page = self.enter(theme)
                self.set_stream(320, 180, '#2a6')
                page.wait_for_timeout(600)
                logo = page.locator('#bigscreen .bigscreen-top img:visible')
                expect(logo).to_have_count(1)
                src = logo.get_attribute('src')
                if theme == 'light':
                    self.assertIn('kutai-logo-ink.png', src)
                else:
                    self.assertIn('kutai-logo-white.png', src)
                width = logo.evaluate('el => el.getBoundingClientRect().width')
                self.assertGreater(width, 200)

    def test_dark_standby_stays_dark(self):
        self.enter('dark')
        state = self.state()
        self.assertEqual(state['theme'], 'dark')
        self.assertEqual(state['bg'], 'rgb(8, 8, 10)')
        self.assertEqual(state['empty'], 'flex')
        self.assertTrue(state['standby'])


if __name__ == '__main__':
    unittest.main()
