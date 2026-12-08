"""Exercise the host's real template link and the settings page, without live services."""
from html.parser import HTMLParser
import importlib.util
import os
from pathlib import Path
import unittest
from urllib.parse import urljoin, urlsplit

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / 'web'


class HostAvatarLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.targets = []

    def handle_starttag(self, name, attrs):
        a = dict(attrs)
        if name == 'a' and a.get('title', '').startswith('选择数字人形象'):
            self.targets.append(a['href'])


class TemplatesNavigation(unittest.TestCase):
    def test_host_template_picker_preserves_root_and_proxy_mount(self):
        path = ROOT / 'deploy/relay/kunyu_path_proxy.py'
        spec = importlib.util.spec_from_file_location('template_proxy_check', path)
        proxy = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(proxy)
        raw = (WEB / 'host.html').read_bytes()
        for prefix, body in [('', raw), ('/kunyu', proxy.rewrite_text(
                raw, '/kunyu', 'text/html', 'https://stage.test/kunyu'))]:
            with self.subTest(prefix=prefix):
                links = HostAvatarLinks()
                links.feed(body.decode())
                self.assertEqual(len(links.targets), 1)
                self.assertEqual(urljoin('https://stage.test' + prefix + '/host.html?x=1',
                                         links.targets[0]), 'https://stage.test' + prefix + '/templates.html')


class ProfileRefresh(unittest.TestCase):
    def test_disclosure_focus_and_busy_guard_survive_poll(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest('Playwright is not installed')
        with sync_playwright() as pw:
            binary = os.environ.get('KUNYU_TEST_CHROMIUM')
            if not binary and not Path(pw.chromium.executable_path).is_file():
                self.skipTest('Chromium is not installed')
            opts = {'executable_path': binary} if binary else {}
            browser = pw.chromium.launch(**opts)
            page = browser.new_page()
            active_host = {'running': False, 'brain': {'state': 'idle'}}
            profiles = {'active': 'stable', 'current': {'config': {'sample': 1}},
                        'profiles': [{'name': 'stable', 'config': {'sample': 1}},
                                     {'name': 'c2w', 'config': {'sample': 2}}]}

            def route(r):
                url = urlsplit(r.request.url)
                if url.hostname != 'stage.test' or r.request.method != 'GET':
                    return r.abort()
                if url.path.startswith('/api/'):
                    data = {'/api/host/status': active_host,
                            '/api/admin/profiles': profiles}.get(url.path, {})
                    return r.fulfill(json={'code': 0, 'data': data})
                f = WEB / url.path.lstrip('/')
                return r.fulfill(path=str(f)) if f.is_file() else r.fulfill(status=404)

            page.route('**/*', route)
            page.goto('http://stage.test/manage.html#settings')
            summary = page.locator('[data-profile="stable"] summary')
            details = page.locator('[data-profile="stable"] details')
            summary.click()
            summary.focus()
            page.evaluate('loadProfiles()')
            self.assertTrue(details.evaluate('el=>el.open'))
            self.assertTrue(summary.evaluate('el=>el===document.activeElement'))
            active_host.update(running=True, brain={'state': 'discussing'})
            page.evaluate('loadProfiles()')
            self.assertTrue(details.evaluate('el=>el.open'))
            self.assertTrue(summary.evaluate('el=>el===document.activeElement'))
            self.assertTrue(page.locator('[data-profile="c2w"] button').last.is_disabled())
            browser.close()
