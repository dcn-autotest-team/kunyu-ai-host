"""TTS 降级/切兜底运行时事件与审计过滤回归测试。"""
import asyncio
import tempfile
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer
from aiohttp import web

from server import show_routes
from server.show_state import ShowState
from tts import status as tts_status


class TestTtsFallbackAudit(unittest.TestCase):
    def tearDown(self):
        tts_status.set_audit_sink(None)
        tts_status.mark_ok()

    def test_mark_fallback_persists_after_mark_ok_and_emits_audit(self):
        events = []
        tts_status.set_audit_sink(lambda action, **kw: events.append((action, kw)))

        entry = tts_status.mark_fallback(
            "tts_fallback",
            reason="8002 供给低于实时（0.58x）",
            primary="kuntai",
            fallback="sensetime",
            requested_voice="zh_xt_f_doubao",
            actual_voice="zh_female_lingling_uranus_bigtts",
        )
        # 后续兜底播报成功清空 tts_error，但 last_fallback 必须保留
        tts_status.mark_ok()
        self.assertIsNone(tts_status.last_error())
        saved = tts_status.last_fallback()
        self.assertIsNotNone(saved)
        self.assertEqual(saved["fallback"], "sensetime")
        self.assertEqual(saved["actual_voice"], "zh_female_lingling_uranus_bigtts")
        self.assertIn("zh_xt_f_doubao → zh_female_lingling_uranus_bigtts", entry["message"])

        self.assertEqual(len(events), 1)
        action, kw = events[0]
        self.assertEqual(action, "tts_fallback")
        self.assertTrue(kw["degraded"])
        self.assertEqual(kw["status"], "degraded")

    def test_show_state_record_runtime_event_and_exclude_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            audit_path = Path(tmp) / "audit.jsonl"
            state = ShowState(state_path="", audit_path=str(audit_path))
            state.record_runtime_event(
                "tts_degrade",
                message="8002 OmniTTS 不可用：0.58x",
                args={"primary": "omnitts", "fallback": "kuntai_chain"},
            )
            for _ in range(5):
                state._audit({
                    "command_id": "hb",
                    "actor": "console",
                    "action": "lease_renew",
                    "args": {},
                    "lease_id": "l1",
                    "status": "ok",
                    "duplicate": False,
                    "degraded": False,
                    "ack": {},
                })

            async def check():
                app = web.Application()
                app[show_routes.SHOW_STATE] = state
                app.router.add_get("/api/show/audit", show_routes.show_audit_get)
                async with TestClient(TestServer(app)) as client:
                    # 默认不过滤：仍返回 lease_renew（兼容旧契约）
                    r_all = await client.get("/api/show/audit?limit=5")
                    self.assertEqual(r_all.status, 200)
                    items_all = (await r_all.json())["data"]["items"]
                    self.assertEqual([i["action"] for i in items_all], ["lease_renew"] * 5)

                    # exclude=lease_renew：运行时降级事件不被心跳挤掉
                    r_filt = await client.get("/api/show/audit?limit=5&exclude=lease_renew")
                    self.assertEqual(r_filt.status, 200)
                    items_filt = (await r_filt.json())["data"]["items"]
                    self.assertEqual(len(items_filt), 1)
                    self.assertEqual(items_filt[0]["action"], "tts_degrade")
                    self.assertTrue(items_filt[0]["degraded"])
                    self.assertIn("0.58x", items_filt[0]["message"])

            asyncio.run(check())


if __name__ == "__main__":
    unittest.main()
