"""Switch/recovery may only succeed on the requested renderer identity and frame count."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from server import avatar_routes as routes


class AvatarSwitchConfirmationTest(unittest.IsolatedAsyncioTestCase):
    async def switch(self, responses):
        # Exercise the actual activate handler without touching systemd, GPU, or a room.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            old = "tpl_old"
            new = "tpl_new"
            target = base / "templates"
            for avatar, frames in ((old, 3), (new, 5)):
                (target / avatar).mkdir(parents=True)
                (target / avatar / "avatar_info.json").write_text(json.dumps({"frame_count": frames}))
            cfg, unit, drop = [base / key for key in ("config", "unit", "drop")]
            cfg.write_text("avatar_id: tpl_old\n")
            unit.write_text("ExecStart=run --avatar_id tpl_old\n")
            drop.write_text("[Service]\nEnvironment=MUSETALK_AVATAR_ID=tpl_old\n")
            opt = SimpleNamespace(model="remote_m150", avatar_id=old, render_url="http://unused")
            rtc = SimpleNamespace(shutdown=AsyncMock())
            req = SimpleNamespace(app={"opt": opt, "rtc_manager": rtc},
                                  json=AsyncMock(return_value={"avatar_id": new}))
            # Two polls per verification cycle; advance time entirely in memory.
            clock = SimpleNamespace(monotonic=Mock(side_effect=range(0, 500, 18)))
            aio = SimpleNamespace(to_thread=asyncio.to_thread, sleep=AsyncMock())
            runner = SimpleNamespace(runner=SimpleNamespace(status=lambda: {"running": False}))
            reconnect = AsyncMock(return_value={})
            health = AsyncMock(side_effect=responses)
            with patch.dict("sys.modules", {"host.runner": runner}), patch.multiple(
                routes, _APP_ROOT=base, _MUSETALK_AVATARS=target, _CONFIG_PATH=cfg,
                _APP_UNIT=unit, _RENDER_DROPIN=drop, _BACKUP_ROOT=base / "backup",
                _systemctl=Mock(), _render_hot_swap=AsyncMock(side_effect=RuntimeError("cold")),
                _render_health=health, _reconnect_stage_after_switch=reconnect,
                time=clock, asyncio=aio,
            ):
                result = await routes.activate_avatar(req)
            return (result.status, json.loads(result.text), opt.avatar_id, cfg.read_text(),
                    rtc.shutdown.await_count, reconnect.await_count)

    async def test_old_renderer_after_restart_is_not_success(self):
        stale = {"avatar_id": "tpl_old", "frames": 3}
        status, body, active, cfg, closed, reconnected = await self.switch([stale] * 4)
        self.assertEqual(status, 500)
        self.assertIn("已回滚到 tpl_old", body["msg"])
        self.assertEqual((active, cfg, closed, reconnected), ("tpl_old", "avatar_id: tpl_old\n", 0, 0))

    async def test_wrong_frame_count_and_unconfirmed_rollback(self):
        almost = {"avatar_id": "tpl_new", "frames": 3}
        wrong = {"avatar_id": "tpl_old", "frames": 5}
        status, body, active, cfg, closed, reconnected = await self.switch([almost, almost, wrong, wrong])
        self.assertEqual(status, 500)
        self.assertIn("回滚未确认", body["msg"])
        self.assertEqual((active, closed, reconnected), ("tpl_old", 0, 0))

    async def test_eventual_target_can_succeed(self):
        readings = [{"avatar_id": "tpl_old", "frames": 3}, {"avatar_id": "tpl_new", "frames": 5}]
        status, body, active, cfg, closed, reconnected = await self.switch(readings)
        self.assertEqual((status, body["data"]["avatar_id"], active, closed, reconnected),
                         (200, "tpl_new", "tpl_new", 1, 1))
