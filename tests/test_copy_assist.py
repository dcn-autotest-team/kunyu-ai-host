"""/api/programme/copy-assist：只出草稿的文案助手。

覆盖：
- 未授权 / 跨站来源 / 请求体不合规一律拒绝，且不向上游发送草稿；
- 正常路径把「环节 + 原稿 + 要求」交给本机模型，去掉思考段后返回正文；
- 上游失败时返回 503，原文不变；
- 同一时间只处理一份草稿（429）；
- 未配置本机模型时拒绝外发。
"""
import asyncio
import json
import os
import unittest
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from server.copy_assist import setup_copy_assist


class FakeModel:
    """本机 LLM 替身：记录请求，按需返回正文或失败。"""

    def __init__(self):
        self.requests = []
        self.reply = "润色后的画面文案"
        self.status = 200
        self.delay = 0.0

    async def handler(self, request):
        self.requests.append(await request.json())
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.status != 200:
            return web.json_response({"error": "boom"}, status=self.status)
        return web.json_response(
            {"choices": [{"message": {"content": self.reply}}]})


def authorized(request):
    return request.headers.get("X-Control-Token") == "test-token"


class CopyAssistTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.model = FakeModel()
        upstream = web.Application()
        upstream.router.add_post("/v1/chat/completions", self.model.handler)
        self.upstream = TestServer(upstream)
        self.upstream_client = TestClient(self.upstream)
        await self.upstream_client.start_server()
        self.addAsyncCleanup(self.upstream_client.close)
        self.base = str(self.upstream_client.make_url("/v1")).rstrip("/")

        self.env = mock.patch.dict(os.environ, {"MAGPIE_BASE_URL": self.base}, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)

        app = web.Application()
        setup_copy_assist(app, authorized)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def post(self, body, headers=None, **kwargs):
        merged = {"X-Control-Token": "test-token", **(headers or {})}
        return await self.client.post("/api/programme/copy-assist", json=body, headers=merged, **kwargs)

    def body(self, **overrides):
        data = {"field": "copy", "mode": "polish", "text": "  年度工作摘要  ",
                "cue": "领导致辞", "brief": "三句话"}
        data.update(overrides)
        return data

    async def test_requires_token_and_sends_no_draft(self):
        resp = await self.client.post("/api/programme/copy-assist", json=self.body())
        self.assertEqual(resp.status, 401)
        self.assertEqual(self.model.requests, [])

    async def test_rejects_cross_origin_before_calling_the_model(self):
        resp = await self.post(self.body(), headers={"Origin": "https://evil.example"})
        self.assertEqual(resp.status, 403)
        self.assertEqual(self.model.requests, [])

    async def test_rejects_malformed_payload(self):
        for body in (self.body(field="title"), self.body(mode="rewrite"),
                     self.body(text="x" * 4001), self.body(text="   "),
                     {"field": "copy", "mode": "polish"}):
            with self.subTest(body=str(body)[:40]):
                resp = await self.post(body)
                self.assertEqual(resp.status, 400, await resp.text())
        self.assertEqual(self.model.requests, [])

    async def test_polish_returns_plain_text_and_keeps_the_draft_local(self):
        self.model.reply = "  <think>内部推理</think>年度工作摘要  "
        resp = await self.post(self.body())
        self.assertEqual(resp.status, 200, await resp.text())
        self.assertEqual((await resp.json())["text"], "年度工作摘要")
        sent = self.model.requests[0]
        self.assertEqual(sent["model"], os.getenv("HOST_LLM_MODEL", "qwen4-35b"))
        self.assertFalse(sent["chat_template_kwargs"]["enable_thinking"])
        self.assertIn("上限160字", sent["messages"][0]["content"])
        payload = json.loads(sent["messages"][1]["content"])
        self.assertEqual(payload, {"cue": "领导致辞", "brief": "三句话", "text": "  年度工作摘要  "})

    async def test_speech_field_uses_its_own_limit(self):
        resp = await self.post(self.body(field="speech", mode="generate"))
        self.assertEqual(resp.status, 200)
        self.assertIn("上限4000字", self.model.requests[0]["messages"][0]["content"])
        # 短打断输入仍可显式收窄到 400 字，不把长台词的空头承诺带给打断候选。
        resp = await self.post(self.body(field="speech", mode="generate", limit=400))
        self.assertEqual(resp.status, 200)
        self.assertIn("上限400字", self.model.requests[1]["messages"][0]["content"])
        resp = await self.post(self.body(field="speech", mode="generate", limit=4001))
        self.assertEqual(resp.status, 400)
        self.assertEqual(len(self.model.requests), 2)

    async def test_long_speech_uses_the_4000_character_contract(self):
        """#914: 播报台词与节目单一致按 4000 字（Unicode 码点）接收，4001 字拒绝。"""
        for text in ("讲" * 4000, "😀" * 4000):
            with self.subTest(kind=text[:1], cp=len(text)):
                self.model.requests.clear()
                resp = await self.post(self.body(field="speech", mode="polish", text=text))
                self.assertEqual(resp.status, 200, await resp.text())
                sent = self.model.requests[0]
                self.assertIn("上限4000字", sent["messages"][0]["content"])
                self.assertEqual(json.loads(sent["messages"][1]["content"])["text"], text)
        for text in ("讲" * 4001, "😀" * 4001):
            with self.subTest(kind=text[:1], cp=len(text)):
                resp = await self.post(self.body(field="speech", mode="polish", text=text))
                self.assertEqual(resp.status, 400, await resp.text())

    async def test_upstream_failure_keeps_the_draft_untouched(self):
        for status in (500, 200):
            with self.subTest(status=status):
                self.model.status = status
                if status == 200:
                    self.model.reply = "<think>只有思考</think>"
                resp = await self.post(self.body())
                self.assertEqual(resp.status, 503)
                self.assertEqual((await resp.json())["message"], "本机模型暂不可用，原稿未变。")

    async def test_one_draft_at_a_time(self):
        self.model.delay = 0.6
        first = asyncio.create_task(self.post(self.body()))
        await asyncio.sleep(0.15)
        second = await self.post(self.body())
        self.assertEqual(second.status, 429)
        self.assertEqual((await first).status, 200)
        self.assertEqual(len(self.model.requests), 1)

    async def test_refuses_remote_model_endpoint(self):
        os.environ["MAGPIE_BASE_URL"] = "https://api.example.com/v1"
        try:
            resp = await self.post(self.body())
        finally:
            os.environ["MAGPIE_BASE_URL"] = self.base
        self.assertEqual(resp.status, 503)
        self.assertEqual(self.model.requests, [])


if __name__ == "__main__":
    unittest.main()
