"""形象管理 API/存储层回归（server/avatar_routes.py、server/admin_db.py）。

用临时 SQLite + aiohttp TestServer，不触碰 data/admin.db。
"""
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from PIL import Image

from server import admin_db, avatar_routes

TINY_JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"


class AvatarAdminDbTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = str(Path(self._tmp.name) / "admin.db")
        self._prev_db = admin_db._db_path
        admin_db.init_db(self.db_path)

    def tearDown(self):
        admin_db._db_path = self._prev_db

    def test_crud_preserves_unset_fields(self):
        admin_db.upsert_avatar("a1", name="一", description="描述", model_type="musetalk")
        item = admin_db.list_avatars()[0]
        self.assertEqual((item["name"], item["description"], item["model_type"]),
                         ("一", "描述", "musetalk"))

        admin_db.upsert_avatar("a1", name="二")
        item = admin_db.list_avatars()[0]
        self.assertEqual(item["name"], "二")
        self.assertEqual(item["description"], "描述")
        self.assertEqual(item["model_type"], "musetalk")

        self.assertTrue(admin_db.update_avatar_status("a1", "failed"))
        self.assertEqual(admin_db.list_avatars()[0]["status"], "failed")
        self.assertFalse(admin_db.update_avatar_status("missing", "failed"))

        self.assertTrue(admin_db.delete_avatar("a1"))
        self.assertFalse(admin_db.delete_avatar("a1"))
        self.assertEqual(admin_db.list_avatars(), [])


class AvatarRoutesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.data = Path(self._tmp.name) / "data"
        self.avatars_root = self.data / "avatars"
        self.avatars_root.mkdir(parents=True)
        self.avatar_dir = self.avatars_root / "foo"
        self.avatar_dir.mkdir()
        (self.avatar_dir / "thumbnail.jpg").write_bytes(TINY_JPEG)
        (self.avatar_dir / "poster.jpg").write_bytes(TINY_JPEG)

        self._prev_db = admin_db._db_path
        admin_db.init_db(str(self.data / "admin.db"))

        self.app = web.Application()
        self.app["opt"] = SimpleNamespace(data_path=str(self.data))
        avatar_routes.setup_avatar_routes(self.app)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def asyncTearDown(self):
        admin_db._db_path = self._prev_db

    async def test_list_avatars_registers_disk_and_serves_thumbnail(self):
        resp = await self.client.get("/api/avatar")
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertEqual(data["code"], 0)
        items = data["data"]["avatars"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["avatar_id"], "foo")
        self.assertEqual(items[0]["status"], "completed")
        self.assertIn("/api/avatar/foo/thumbnail", items[0]["thumbnail"])
        self.assertIn("/api/avatar/foo/poster", items[0]["poster"])
        self.assertIn("/api/avatar/foo/stage", items[0]["stage"])

        thumb = await self.client.get("/api/avatar/foo/thumbnail")
        self.assertEqual(thumb.status, 200)
        self.assertEqual(thumb.content_type, "image/jpeg")
        self.assertEqual(await thumb.read(), TINY_JPEG)

        poster = await self.client.get("/api/avatar/foo/poster")
        self.assertEqual(poster.status, 200)
        self.assertEqual(poster.content_type, "image/jpeg")
        self.assertEqual(await poster.read(), TINY_JPEG)

        # 没有 full_imgs 时 stage 回退到海报，至少不给编辑台留空。
        stage = await self.client.get("/api/avatar/foo/stage")
        self.assertEqual(stage.status, 200)
        self.assertEqual(stage.content_type, "image/jpeg")
        self.assertEqual(await stage.read(), TINY_JPEG)

    async def test_stage_generates_wide_cover_from_first_frame(self):
        (self.avatar_dir / "full_imgs").mkdir()
        Image.new("RGB", (1920, 1080), (20, 30, 40)).save(
            self.avatar_dir / "full_imgs" / "00000000.jpg", quality=80)
        (self.avatar_dir / "stage.jpg").unlink(missing_ok=True)

        resp = await self.client.get("/api/avatar/foo/stage")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.content_type, "image/jpeg")
        with Image.open(io.BytesIO(await resp.read())) as image:
            self.assertEqual(image.size, (1280, 720))
        self.assertTrue((self.avatar_dir / "stage.jpg").is_file())

        data = await (await self.client.get("/api/avatar")).json()
        self.assertIn("/api/avatar/foo/stage", data["data"]["avatars"][0]["stage"])

    async def test_activate_force_bypasses_running_meeting(self):
        # 两个可切换的模板形象，各 1 帧
        for avatar_id in ("tpl_a", "tpl_b"):
            folder = self.avatars_root / avatar_id / "full_imgs"
            folder.mkdir(parents=True)
            Image.new("RGB", (320, 180), (20, 30, 40)).save(folder / "00000000.jpg")

        self.app["opt"].model = "remote_m150"
        self.app["opt"].avatar_id = "tpl_a"
        self.app["opt"].render_url = "http://render.test"

        config = self.data / "config.yaml"
        config.write_text("avatar_id: tpl_a\n", encoding="utf-8")
        unit = self.data / "kunyu-app.service"
        unit.write_text("ExecStart=/bin/true --avatar_id tpl_a\n", encoding="utf-8")
        dropin = self.data / "avatar.conf"
        dropin.write_text("[Service]\n", encoding="utf-8")
        backups = self.data / "backups"
        backups.mkdir()

        async def hot_swap(_url, _avatar_id):
            return {"frames": 1, "load_sec": 0.0}

        async def health(_url):
            return {"avatar_id": "tpl_b", "frames": 1}

        async def reconnect(_app):
            return {"stage_online": True, "delivered": True, "acked": True,
                    "effect_ms": 1, "error": None, "result": {"state": "reconnecting"}}

        class RunningRunner:
            def status(self):
                return {"running": True,
                        "brain": {"state": "discussing", "meeting_id": "m1"}}

        patches = [
            patch.object(avatar_routes, "_MUSETALK_AVATARS", self.avatars_root),
            patch.object(avatar_routes, "_CONFIG_PATH", config),
            patch.object(avatar_routes, "_APP_UNIT", unit),
            patch.object(avatar_routes, "_RENDER_DROPIN", dropin),
            patch.object(avatar_routes, "_BACKUP_ROOT", backups),
            patch.object(avatar_routes, "_ensure_avatar_link", lambda _aid: None),
            patch.object(avatar_routes, "_systemctl", lambda *a: None),
            patch.object(avatar_routes, "_render_hot_swap", hot_swap),
            patch.object(avatar_routes, "_render_health", health),
            patch.object(avatar_routes, "_reconnect_stage_after_switch", reconnect),
            patch("host.runner.runner", RunningRunner()),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

        # 会议中默认拒绝
        resp = await self.client.post("/api/avatar/activate", json={"avatar_id": "tpl_b"})
        self.assertEqual(resp.status, 409)
        self.assertIn("会议进行中", (await resp.json())["msg"])

        # 显式 force 放行，并回传 forced 标记
        resp = await self.client.post(
            "/api/avatar/activate", json={"avatar_id": "tpl_b", "force": True})
        self.assertEqual(resp.status, 200)
        data = (await resp.json())["data"]
        self.assertTrue(data["changed"])
        self.assertTrue(data["forced"])
        self.assertEqual(data["previous"], "tpl_a")

    async def test_poster_falls_back_to_thumbnail_when_missing(self):
        (self.avatar_dir / "poster.jpg").unlink()
        resp = await self.client.get("/api/avatar/foo/poster")
        self.assertEqual(resp.status, 200)
        self.assertEqual(await resp.read(), TINY_JPEG)

        data = await (await self.client.get("/api/avatar")).json()
        item = data["data"]["avatars"][0]
        self.assertEqual(item["poster"], "")
        self.assertIn("/api/avatar/foo/thumbnail", item["thumbnail"])

    async def test_delete_link_preserves_target_and_removes_metadata(self):
        for name, target in (("alias", self.avatar_dir), ("broken", self.data / "missing")):
            with self.subTest(name=name):
                link = self.avatars_root / name
                link.symlink_to(target, target_is_directory=True)
                admin_db.upsert_avatar(name, status="completed")
                resp = await self.client.delete(f"/api/avatar/{name}")
                self.assertEqual((await resp.json())["code"], 0)
                self.assertFalse(link.is_symlink())
                self.assertNotIn(name, [a["avatar_id"] for a in admin_db.list_avatars()])
        self.assertEqual((self.avatar_dir / "thumbnail.jpg").read_bytes(), TINY_JPEG)

    async def test_missing_task_status_is_http_404(self):
        resp = await self.client.get("/api/avatar/task/not-a-task")
        self.assertEqual(resp.status, 404)
        data = await resp.json()
        self.assertEqual(data["code"], 404)
        self.assertEqual(data["msg"], "Task not found")

    async def test_list_tasks_is_empty_without_jobs(self):
        resp = await self.client.get("/api/avatar/tasks")
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertEqual(data, {"code": 0, "msg": "ok", "data": {"tasks": []}})

    async def test_invalid_avatar_id_and_path_traversal_are_rejected(self):
        resp = await self.client.get("/api/avatar/%2E%2E/thumbnail")
        # aiohttp 可能直接归一化掉 ../ 返回 404；关键是不要返回图片
        self.assertIn(resp.status, (400, 404))
        self.assertNotEqual(resp.content_type, "image/jpeg")

        resp = await self.client.get("/api/avatar/CON/thumbnail")
        self.assertEqual(resp.status, 400)

    async def test_startup_reconciliation_marks_stale_pending_as_failed(self):
        admin_db.upsert_avatar("stale", status="pending")
        admin_db.upsert_avatar("done", status="completed")

        count = avatar_routes._mark_stale_avatars_failed()
        self.assertEqual(count, 1)
        statuses = {a["avatar_id"]: a["status"] for a in admin_db.list_avatars()}
        self.assertEqual(statuses["stale"], "failed")
        self.assertEqual(statuses["done"], "completed")

        # 有活跃任务时不能误伤（正常启动时 task_manager 为空，这里只防二次装配）
        admin_db.upsert_avatar("active", status="running")
        with patch.object(avatar_routes.task_manager, "list_tasks", return_value=[
            {"avatar_id": "active", "status": "running"},
        ]):
            self.assertEqual(avatar_routes._mark_stale_avatars_failed(), 0)
        statuses = {a["avatar_id"]: a["status"] for a in admin_db.list_avatars()}
        self.assertEqual(statuses["active"], "running")

        # setup_avatar_routes 在服务启动时也会执行同样的收敛
        admin_db.upsert_avatar("stale2", status="running")
        avatar_routes.setup_avatar_routes(web.Application())
        statuses = {a["avatar_id"]: a["status"] for a in admin_db.list_avatars()}
        self.assertEqual(statuses["stale2"], "failed")
        self.assertEqual(statuses["done"], "completed")


if __name__ == "__main__":
    unittest.main()
