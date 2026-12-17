"""#333 pre-meeting brief: read-only route contract + control-token gate."""
import os
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from server.auth_middleware import control_auth_middleware
from server.kb_brief_routes import setup_kb_brief_routes

from host.kb.local_pack import LocalPackProvider
from host.kb.pack_db import upsert_pack


class FakeProvider:
    name = "local"

    def __init__(self, status=None, text="", error=None):
        self._status = status or {}
        self._text = text
        self._error = error
        self.calls = []

    def status(self, meeting_id):
        self.calls.append(("status", meeting_id))
        if self._error:
            raise self._error
        return dict(self._status)

    def brief(self, meeting_id):
        self.calls.append(("brief", meeting_id))
        if self._error:
            raise self._error
        return self._text


class BriefRouteTest(unittest.IsolatedAsyncioTestCase):
    async def make_client(self, provider, *, middleware=False, token=None):
        app = web.Application(middlewares=[control_auth_middleware] if middleware else None)
        setup_kb_brief_routes(app)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.provider = provider
        self.provider_patch = patch("server.kb_brief_routes.get_provider",
                                    return_value=provider)
        self.provider_patch.start()
        self.addCleanup(self.provider_patch.stop)
        self.env_patch = patch.dict(os.environ, {
            "KUNYU_CONTROL_TOKEN": token or "",
            "EVENT_CONTROL_TOKEN": "",
        })
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        return self.client

    async def get(self, path, **kwargs):
        response = await self.client.get(path, **kwargs)
        return response, await response.json()

    async def test_brief_with_content_and_sources(self):
        provider = FakeProvider(
            status={"brief_ready": True, "updated_at": 1796393000.5,
                    "docs": [{"doc_id": "d1", "title": "项目A", "filename": "a.md",
                              "status": "ready", "chunks": 3, "secret": "no"}]},
            text="# 会议资料简报\n## 项目A\n- 评审时间：2026-12-28 上午 9:30。\n",
        )
        await self.make_client(provider)
        response, body = await self.get("/api/kb/brief?meeting_id=meeting-1")
        self.assertEqual(response.status, 200, body)
        self.assertEqual(body["code"], 0)
        data = body["data"]
        self.assertEqual(data["meeting_id"], "meeting-1")
        self.assertTrue(data["brief_ready"])
        self.assertIn("2026-12-28", data["brief_md"])
        self.assertEqual(data["docs"], [{"doc_id": "d1", "title": "项目A",
                                         "filename": "a.md", "status": "ready", "chunks": 3}])
        self.assertEqual(data["updated_at"], 1796393000.5)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(provider.calls, [("status", "meeting-1"), ("brief", "meeting-1")])

    async def test_no_pack_is_200_with_empty_brief(self):
        provider = FakeProvider(status={}, text="")
        await self.make_client(provider)
        response, body = await self.get("/api/kb/brief?meeting_id=empty-meeting")
        self.assertEqual(response.status, 200, body)
        self.assertEqual(body["data"]["brief_ready"], False)
        self.assertEqual(body["data"]["brief_md"], "")
        self.assertEqual(body["data"]["docs"], [])

    async def test_missing_or_invalid_meeting_id_is_400(self):
        provider = FakeProvider(status={})
        await self.make_client(provider)
        for path in ("/api/kb/brief", "/api/kb/brief?meeting_id=",
                     "/api/kb/brief?meeting_id=bad/id"):
            response, body = await self.get(path)
            self.assertEqual(response.status, 400, (path, body))
            self.assertEqual(body["code"], "invalid")
        self.assertEqual(provider.calls, [])

    async def test_unknown_provider_is_400_with_field_and_allowed(self):
        provider = FakeProvider(status={})
        await self.make_client(provider)
        response, body = await self.get(
            "/api/kb/brief?meeting_id=meeting-5&provider=nope")
        self.assertEqual(response.status, 400, body)
        self.assertEqual(body["code"], "invalid")
        self.assertEqual(body["field"], "provider")
        self.assertEqual(body["allowed"], ["local", "openviking"])
        self.assertIn("nope", body["message"])
        self.assertEqual(provider.calls, [])

    async def test_empty_provider_is_400(self):
        provider = FakeProvider(status={})
        await self.make_client(provider)
        for value in ("", "%20", "%20%09"):
            response, body = await self.get(
                f"/api/kb/brief?meeting_id=meeting-5&provider={value}")
            self.assertEqual(response.status, 400, (value, body))
            self.assertEqual(body["field"], "provider")
            self.assertEqual(body["allowed"], ["local", "openviking"])
        self.assertEqual(provider.calls, [])

    async def test_valid_provider_name_is_trimmed_and_case_insensitive(self):
        provider = FakeProvider(status={"brief_ready": False})
        await self.make_client(provider)
        for value in ("local", "%20LOCAL%20", "Local"):
            response, body = await self.get(
                f"/api/kb/brief?meeting_id=meeting-5&provider={value}")
            self.assertEqual(response.status, 200, (value, body))
        self.assertEqual(provider.calls,
                         [("status", "meeting-5"), ("brief", "meeting-5")] * 3)

    async def test_absent_provider_keeps_default_behaviour(self):
        provider = FakeProvider(status={"brief_ready": False})
        await self.make_client(provider)
        response, body = await self.get("/api/kb/brief?meeting_id=meeting-5")
        self.assertEqual(response.status, 200, body)
        self.assertEqual(body["data"]["brief_ready"], False)
        self.assertEqual(provider.calls, [("status", "meeting-5"), ("brief", "meeting-5")])

    async def test_control_token_required_when_configured(self):
        provider = FakeProvider(status={"brief_ready": True},
                                text="# 会议资料简报\n- 负责人：张伟\n")
        await self.make_client(provider, middleware=True, token="s3cret")
        response, body = await self.get("/api/kb/brief?meeting_id=meeting-2")
        self.assertEqual(response.status, 401, body)
        self.assertEqual(body["code"], "unauthorized")
        response, body = await self.get("/api/kb/brief?meeting_id=meeting-2",
                                        headers={"X-Control-Token": "s3cret"})
        self.assertEqual(response.status, 200, body)
        response, body = await self.get("/api/kb/brief?meeting_id=meeting-2&token=s3cret")
        self.assertEqual(response.status, 200, body)

    async def test_handler_gate_survives_missing_middleware(self):
        provider = FakeProvider(status={"brief_ready": True}, text="x")
        await self.make_client(provider, middleware=False, token="s3cret")
        response, body = await self.get("/api/kb/brief?meeting_id=meeting-3")
        self.assertEqual(response.status, 401, body)
        response, body = await self.get("/api/kb/brief?meeting_id=meeting-3",
                                        headers={"X-Control-Token": "s3cret"})
        self.assertEqual(response.status, 200, body)

    async def test_read_error_is_500_without_leaking_details(self):
        provider = FakeProvider(error=RuntimeError(
            "sqlite private path /tmp/x KB_PROVIDER=nope ValueError Traceback"))
        await self.make_client(provider)
        with patch("server.kb_brief_routes.logger.exception") as log:
            response, body = await self.get("/api/kb/brief?meeting_id=meeting-4",
                                            headers={"X-Request-ID": "corr-385"})
        self.assertEqual(response.status, 500, body)
        self.assertEqual(body, {"code": "internal", "message": "资料简报暂时不可用"})
        for leak in ("sqlite", "Traceback", "KB_PROVIDER", "ValueError",
                     "RuntimeError", ".py", " /tmp"):
            self.assertNotIn(leak, str(body))
        self.assertEqual(response.headers["X-Request-ID"], "corr-385")
        log.assert_called_once()
        self.assertIn("meeting-4", str(log.call_args))
        self.assertIn("corr-385", str(log.call_args))

    async def test_real_local_pack_reads_brief_md_and_docs(self):
        with tempfile.TemporaryDirectory() as tmp:
            provider = LocalPackProvider(root=Path(tmp) / "kb", db_path=Path(tmp) / "meetings.db")
            upsert_pack(
                "meeting-real", provider.db_path,
                provider="local", status="ready", chunk_count=1,
                docs=[{"doc_id": "d1", "title": "项目A", "filename": "a.md",
                       "status": "ready", "chunks": 1}],
                brief_ready=True,
                brief_md="# 会议资料简报\n## 项目A\n- 评审时间：2026-12-28 上午 9:30。\n",
            )
            await self.make_client(provider)
            response, body = await self.get("/api/kb/brief?meeting_id=meeting-real")
            self.assertEqual(response.status, 200, body)
            data = body["data"]
            self.assertTrue(data["brief_ready"])
            self.assertIn("2026-12-28", data["brief_md"])
            self.assertEqual(data["docs"][0]["doc_id"], "d1")
