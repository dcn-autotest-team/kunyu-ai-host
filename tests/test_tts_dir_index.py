"""`/tts`、`/tts/` 目录入口：有 index 跳转页就 301 到它，没 index 的目录仍 403。

issue #386：`/tts`、`/tts/` 返回裸 `403: Forbidden`，而 `/tts/index.html` 是 200。
"""
from pathlib import Path
import tempfile
import unittest

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from server.static_dir_routes import index_location, setup_static_dir_routes

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
INDEX_BODY = (WEB / "tts" / "index.html").read_bytes()


def build_app(web_root):
    """按生产顺序建 app：目录入口先登记，最后才是根静态资源。"""
    app = web.Application()
    setup_static_dir_routes(app, web_root=web_root)
    app.router.add_static("/", path=str(web_root))
    return app


class TtsDirEntryTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = TestClient(TestServer(build_app(WEB)))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def test_both_forms_redirect_to_the_directory_index(self):
        for path in ("/tts", "/tts/"):
            with self.subTest(path=path):
                resp = await self.client.get(path, allow_redirects=False)
                self.assertEqual(resp.status, 301)
                self.assertEqual(resp.headers["Location"], "/tts/index.html")

    async def test_redirected_index_is_served_unchanged(self):
        resp = await self.client.get("/tts", allow_redirects=False)
        followed = await self.client.get(resp.headers["Location"], allow_redirects=False)
        self.assertEqual(followed.status, 200)
        self.assertTrue(followed.headers["Content-Type"].startswith("text/html"))
        self.assertEqual(await followed.read(), INDEX_BODY)

    async def test_directory_without_index_stays_forbidden(self):
        # /assets 有文件但没有 index：不放行目录、也不给目录列表。
        resp = await self.client.get("/assets", allow_redirects=False)
        self.assertEqual(resp.status, 403)
        self.assertEqual((await resp.text()).strip(), "403: Forbidden")

    async def test_traversal_out_of_the_web_root_is_not_200(self):
        for path in ("/tts/%2e%2e/server/routes.py", "/tts/../server/routes.py"):
            with self.subTest(path=path):
                resp = await self.client.get(path, allow_redirects=False)
                self.assertIn(resp.status, (400, 404))
                self.assertNotIn("import", await resp.text())

    async def test_head_gets_the_same_redirect(self):
        resp = await self.client.head("/tts/", allow_redirects=False)
        self.assertEqual(resp.status, 301)
        self.assertEqual(resp.headers["Location"], "/tts/index.html")


class IndexLocationTest(unittest.TestCase):
    def test_location_is_derived_from_the_request_path(self):
        # 反向代理保留前缀时也成立：不写死根路径。
        for request_path, expected in (
            ("/tts", "/tts/index.html"),
            ("/tts/", "/tts/index.html"),
            ("/kunyu/tts", "/kunyu/tts/index.html"),
            ("/kunyu/tts/", "/kunyu/tts/index.html"),
        ):
            with self.subTest(request_path=request_path):
                self.assertEqual(index_location(request_path), expected)


class StaticDirRegistrationTest(unittest.IsolatedAsyncioTestCase):
    async def test_missing_index_is_not_registered_and_stays_403(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tts").mkdir()
            (root / "tts" / "voice.html").write_text("voice", encoding="utf-8")
            app = web.Application()
            registered = setup_static_dir_routes(app, web_root=root)
            app.router.add_static("/", path=str(root))
            self.assertEqual(registered, [])
            client = TestClient(TestServer(app))
            await client.start_server()
            try:
                resp = await client.get("/tts", allow_redirects=False)
                self.assertEqual(resp.status, 403)
            finally:
                await client.close()


if __name__ == "__main__":
    unittest.main()
