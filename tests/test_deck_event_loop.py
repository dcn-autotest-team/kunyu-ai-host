"""A PPT import must leave the same event loop available to the live stage."""
import asyncio
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer

from server import deck_routes


class DeckIO(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.known = self.root / ('a' * 32)
        self.known.mkdir()
        (self.known / "1.jpg").write_bytes(b"existing-slide")
        self.tasks = []

        @web.middleware
        async def record(req, handler):
            if req.method == "POST":
                self.tasks.append(asyncio.current_task())
            return await handler(req)

        app = web.Application(middlewares=[record])
        deck_routes.setup_deck_routes(app, lambda _: True, self.root)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

        async def converted(job, _ext):
            # This suite tests the IO before/after conversion, not a converter.
            pages = [job / 'slide-1.jpg', job / 'slide-2.jpg']
            for i, page in enumerate(pages):
                page.write_bytes(bytes([i]))
            return pages
        stub = patch.object(deck_routes, 'convert', converted)
        stub.start()
        self.addCleanup(stub.stop)

    async def upload(self):
        data = FormData()
        data.add_field('file', b'%PDF-fixture', filename='slides.pdf')
        return await self.client.post('/api/show/decks', data=data)

    async def exercise_io(self, phase, cancel=False):
        # Block disk only, using synchronization rather than timing assertions.
        loop = asyncio.get_running_loop()
        entered, resume, finished = asyncio.Event(), threading.Event(), threading.Event()
        target = Path.glob if phase == 'scan' else deck_routes.shutil.copyfile
        def disk(*args, **kwargs):
            if not finished.is_set() and (phase != 'scan' or args[1] == '*/*.jpg'):
                loop.call_soon_threadsafe(entered.set)
                # Old buggy (on-loop) implementation cannot resume until this guard expires.
                resume.wait(0.6)
                finished.set()
            return target(*args, **kwargs)
        owner, attr = (Path, 'glob') if phase == 'scan' else (deck_routes.shutil, 'copyfile')
        with patch.object(owner, attr, disk):
            fetch = asyncio.create_task(self.upload())
            try:
                await asyncio.wait_for(entered.wait(), 2)
                if cancel:
                    self.tasks[0].cancel()
                    await asyncio.sleep(0)
                current = await self.client.get('/api/show/decks/' + self.known.name + '/1.jpg')
                self.assertEqual(await current.read(), b'existing-slide')
                self.assertFalse(finished.is_set(), 'stage page GET waited for upload disk I/O')
                self.assertEqual((await self.upload()).status, 429)
                self.assertEqual(list(self.root.glob('*/meta.json')), [])
            finally:
                resume.set()
                result, = await asyncio.gather(fetch, return_exceptions=True)
        if cancel:
            self.assertIsInstance(result, BaseException)
            self.assertFalse(list(self.root.glob('*/meta.json')))
            self.assertEqual((await self.upload()).status, 201)
        else:
            self.assertEqual(result.status, 201)
            deck = await result.json()
            self.assertEqual(deck['pages'], 2)
            page = await self.client.get(f"/api/show/decks/{deck['id']}/2.jpg")
            self.assertEqual(await page.read(), b'\x01')

    async def test_quota_scan_does_not_block_published_slide(self):
        await self.exercise_io('scan')

    async def test_page_copy_does_not_block_published_slide(self):
        await self.exercise_io('copy')

    async def test_cancelled_copy_holds_lock_then_discards_unpublished_files(self):
        await self.exercise_io('copy', cancel=True)

    async def test_full_library_keeps_507_and_existing_page(self):
        for i in range(200):
            p = self.root/f'{i:032x}'
            p.mkdir()
            (p/'meta.json').write_text('{}')
        self.assertEqual((await self.upload()).status, 507)
        self.assertEqual((self.known/'1.jpg').read_bytes(), b'existing-slide')
