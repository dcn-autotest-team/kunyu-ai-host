"""Stateless, operator-initiated voice conversation. Never dispatch to meeting outputs."""
import asyncio
import json
import os
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web


def setup_home_voice_chat(app, authorized):
    slot = asyncio.Semaphore(2)

    def result(status, **data):
        return web.json_response(data, status=status, headers={"Cache-Control": "no-store"})

    async def turn(request):
        # The /kunyu relay changes Host, but never fabricates browser fetch metadata.
        site = request.headers.get("Sec-Fetch-Site")
        origin = request.headers.get("Origin")
        if (request.headers.get("X-Kunyu-Voice-Chat") != "1" or origin == "null"
                or (site != "same-origin" if site else origin != f"{request.scheme}://{request.host}")):
            return result(403, message="请从本站首页开始对话。")
        if not authorized(request):
            return result(401, message="请先配置本机的控制令牌。")
        if (request.content_type != "application/json" or request.content_length is None
                or request.content_length > 24000):
            return result(400, message="本轮对话太长或格式不正确。")
        try:
            body = await request.json()
            msgs = body["messages"]
            if not isinstance(msgs, list) or len(msgs) not in (1, 3, 5, 7):
                raise ValueError
            clean = []
            for i, msg in enumerate(msgs):
                role = ("user", "assistant")[i % 2]
                if (not isinstance(msg, dict) or set(msg) != {"role", "content"}
                        or msg["role"] != role or not isinstance(msg["content"], str)
                        or not 1 <= len(msg["content"].strip()) <= 1000):
                    raise ValueError
                clean.append({"role": role, "content": msg["content"].strip()})
        except (ValueError, TypeError, KeyError, RecursionError):
            return result(400, message="本轮对话太长或格式不正确。")
        if slot.locked():
            return result(429, message="对话服务正忙，请稍后再试。")
        try:
            base = os.getenv("MAGPIE_BASE_URL", "http://127.0.0.1:18010/v1").rstrip("/")
            parts = urlsplit(base)
            if (parts.hostname not in ("localhost", "127.0.0.1", "::1")
                    or parts.scheme not in ("http", "https") or parts.username or parts.password
                    or parts.query or parts.fragment):
                raise ValueError
        except ValueError:
            return result(503, message="本机对话模型尚未配置。")
        payload = {"model": os.getenv("HOST_LLM_MODEL", "qwen4-35b"), "max_tokens": 450,
                   "chat_template_kwargs": {"enable_thinking": False},
                   "messages": [{"role": "system", "content":
                                 "你是鲲语语音助手。自然简短地回答，适合朗读。你不能控制会议。"}] + clean}
        key = os.getenv("MAGPIE_API_KEY")
        try:
            async with slot, aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as client:
                async with client.post(base + "/chat/completions", json=payload, allow_redirects=False,
                                       headers={"Authorization": "Bearer " + key} if key else {}) as res:
                    if res.status != 200:
                        raise ValueError
                    raw = bytearray()
                    async for chunk in res.content.iter_chunked(4096):
                        raw.extend(chunk)
                        if len(raw) > 65536:
                            raise ValueError
                    content = json.loads(raw)["choices"][0]["message"]["content"]
                    if not isinstance(content, str):
                        raise ValueError
                    content = content.split("</think>")[-1].strip()
                    if not content or "<think>" in content:
                        raise ValueError
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError, KeyError, IndexError):
            return result(503, message="对话模型暂时没有回应。")
        return result(200, text=content[:1000])

    app.router.add_post("/api/home-chat/turn", turn)
