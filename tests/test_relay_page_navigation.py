"""Follow site navigation through direct and prefixed entry points, without starting a meeting.

Run from repo root: PYTHONPATH=. CHROMIUM_BIN=/path/to/chromium python tests/test_relay_page_navigation.py
Uses only loopback, the repository's web pages, the production relay, and synthetic Basic auth.
"""
import asyncio
import os
import threading
import unittest
from contextlib import contextmanager
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from deploy.relay.kunyu_path_proxy import Handler, ProxyConfig, rewrite_text

WEB = Path(__file__).resolve().parents[1] / "web"


@contextmanager
def serve(handler):
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join(timeout=2)


class Upstream(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=WEB, **kwargs)

    def log_message(self, *args):
        pass

    def copyfile(self, source, outputfile):
        try:
            super().copyfile(source, outputfile)
        except (ConnectionResetError, BrokenPipeError):
            pass  # Browser has closed this page or cancelled a subresource.


async def run():
    from playwright.async_api import async_playwright

    with serve(Upstream) as upstream:
        class Relay(Handler):
            config = ProxyConfig("/kunyu", ("127.0.0.1", upstream), ("127.0.0.1", 1),
                                 "fixture", "local", "http")

            def log_message(self, *args):
                pass

        with serve(Relay) as relay:
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(executable_path=os.environ.get("CHROMIUM_BIN"))
                errors = []
                try:
                    for port, prefix in ((upstream, ""), (relay, "/kunyu")):
                        origin = f"http://127.0.0.1:{port}"
                        async def verify(label, source, target, action="", enabled=True,
                                         query=None, fragment=None, handoff=False):
                            async with (await browser.new_context(
                                    java_script_enabled=enabled, reduced_motion="reduce",
                                    http_credentials={"username": "fixture", "password": "local"})) as ctx:
                                # No external requests, state changes, model work or meeting API calls.
                                async def local_only(route):
                                    u = urlsplit(route.request.url)
                                    if (u.netloc != urlsplit(origin).netloc or
                                            route.request.method != "GET" or
                                            "/api/" in u.path):
                                        return await route.abort()
                                    await route.continue_()
                                await ctx.route("**/*", local_only)
                                if handoff:
                                    await ctx.add_init_script(
                                        "if (location.pathname.endsWith('/console.html')) "
                                        "sessionStorage.setItem('kunyu.console.agenda', '{}');")
                                page = await ctx.new_page()
                                page.set_default_timeout(4000)
                                docs = []
                                ctx.on("response", lambda r: docs.append(
                                    (r.url, r.status)) if r.request.resource_type == "document" else None)
                                await page.goto(origin + prefix + "/" + source, wait_until="domcontentloaded" if action else "commit")
                                if action:
                                    if action == "diagnostics":
                                        await page.locator('[data-open="check"]').click()
                                        anchor = page.locator("#diagView a.diag-back")
                                    else:
                                        anchor = page.get_by_role("link", name=action)
                                    if await anchor.get_attribute("target") == "_blank":
                                        async with ctx.expect_page() as new:
                                            await anchor.click()
                                        page = await new.value
                                    else:
                                        await anchor.click()
                                await page.wait_for_url(lambda u: urlsplit(u).path.endswith("/" + target),
                                                        wait_until="domcontentloaded")
                                u = urlsplit(page.url)
                                status = next((n for url, n in reversed(docs)
                                               if urlsplit(url).path == u.path), None)
                                assert (u.path, status) == (prefix + "/" + target, 200), (u.path, status)
                                if query is not None:
                                    assert parse_qs(u.query) == query, u.query
                                if fragment is not None:
                                    assert u.fragment == fragment, u.fragment
                                print("PASS", prefix or "/", label, u.path, status, flush=True)
                        cases = [
                            ("english-templates", "index-en.html", "templates.html", "Avatar template library"),
                            ("docs-plan", "docs.html", "kickoff.html", "编排节目单", False),
                            ("docs-rehearsal", "docs.html", "meeting-agenda.html", "议程彩排", False),
                            ("minutes-history", "minutes.html", "history.html", "全部会议历史", False),
                            ("console-default", "console.html?probe=1#section", "console-next.html", "", True,
                             {"probe": ["1"], "rehearsal": ["1"], "remote": ["1"]}, "section"),
                            ("console-handoff", "console.html?agenda=handoff", "meeting-agenda.html", "", True,
                             {}, "handoff", True),
                            ("console-fallback", "console.html", "console-legacy.html", "旧版编导台", False),
                            ("demo-alias", "console-notion-demo.html?probe=1#section", "console-next.html", "", True,
                             {"probe": ["1"], "rehearsal": ["1"], "remote": ["1"]}, "section"),
                            ("demo-fallback", "console-notion-demo.html", "console-legacy.html", "旧版编导台", False),
                            ("diagnostic-legacy", "console-next.html", "console-legacy.html", "diagnostics"),
                        ]
                        for case in cases:
                            try:
                                await verify(*case)
                            except Exception as exc:
                                msg = f"{prefix or '/'} {case[0]}: {str(exc)}"
                                errors.append(msg)
                                print("FAIL", msg, flush=True)
                    assert not errors, errors
                finally:
                    await browser.close()


def rewritten(body):
    return rewrite_text(body, "/kunyu", "application/javascript", "https://example.test/kunyu")


class RelayPageNavigation(unittest.TestCase):
    def test_operational_page_literals(self):
        for page in (b"/console-next.html", b"/console-legacy.html", b"/kickoff.html",
                     b"/meeting-agenda.html", b"/history.html"):
            for quote in (b'"', b"'", bytes([96])):
                for suffix in (b"", b"?view=1#current", b"#handoff"):
                    raw = quote + page + suffix + quote
                    with self.subTest(raw=raw):
                        self.assertEqual(rewritten(raw), quote + b"/kunyu" + page + suffix + quote)
                        self.assertEqual(rewritten(rewritten(raw)), rewritten(raw))

    def test_do_not_retarget_other_mounts_or_external_links(self):
        for value in (b"'./kickoff.html'", b"'../kickoff.html'", b"'/kunyu/kickoff.html'",
                      b"'https://outside.invalid/kickoff.html'", b"'//outside.invalid/history.html'",
                      b"'/another/history.html'", b"'/history.html.bak'", b"'/history.html/attachment'",
                      b"'/history.htmlx'", b"'/not-a-real-page.html'", b"'/foo?next=/kickoff.html'"):
            with self.subTest(value=value):
                self.assertEqual(rewritten(value), value)


if __name__ == "__main__":
    asyncio.run(run())

