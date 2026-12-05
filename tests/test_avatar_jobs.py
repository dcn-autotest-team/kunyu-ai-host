"""Validate avatar generation admission and upload ownership."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer

from server import avatar_routes
from server.avatar_paths import avatar_directory
from server.task_manager import TaskManager


class AvatarJobTest(unittest.IsolatedAsyncioTestCase):
    async def test_rejected_upload_is_removed_and_accepted_upload_belongs_to_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = web.Application()
            app.router.add_post("/avatar/task", avatar_routes.create_avatar_task)
            async with TestClient(TestServer(app)) as client:
                with (patch.object(avatar_routes, "_data_path", return_value=tmp),
                      patch.object(avatar_routes.task_manager, "add_task", return_value="task") as add):
                    for model, expected in (("unsupported", 400), ("wav2lip", 200)):
                        form = FormData()
                        form.add_field("avatar_id", "新形象")
                        form.add_field("model", model)
                        form.add_field("video_file", b"video", filename="video.mp4")
                        response = await client.post("/avatar/task", data=form)
                        self.assertEqual(response.status, expected, await response.text())
                        if expected == 400:
                            self.assertEqual(list((Path(tmp) / "tmp").iterdir()), [])
                    params = add.call_args.args[2]
                    self.assertEqual(Path(params["uploaded_video_path"]).read_bytes(), b"video")

    def test_avatar_id_is_a_single_cross_platform_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(avatar_directory(tmp, "会议主持").name, "会议主持")
            for invalid in (None, ".", "CON", "with/slash", "trailing."):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    avatar_directory(tmp, invalid)

    def test_deleted_job_cannot_claim_reused_task_id(self):
        manager = TaskManager()
        self.addCleanup(manager.executor.shutdown)
        with (patch.object(manager.executor, "submit") as submit,
              patch.object(manager, "_sync_avatar_status") as sync):
            manager.add_task("wav2lip", "a", {}, task_id="job")
            old_job = submit.call_args.args[1]
            with self.assertRaises(ValueError):
                manager.add_task("wav2lip", "b", {}, task_id="job")
            self.assertTrue(manager.delete_task("job")[0])
            manager.add_task("wav2lip", "b", {}, task_id="job")
            manager._run_task(old_job)
            self.assertEqual(manager.get_task("job").status, "pending")
            sync.assert_called_once_with("a", "failed")
