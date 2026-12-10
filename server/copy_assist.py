"""Draft-only writing assistant. No meeting, media or show-control dependencies."""
import asyncio
import json
import os
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web


def setup_copy_assist(app, authorized):
    slot = asyncio.Lock()

    async def assist(request):
        def reply(status, **body):
            return web.json_response(body, status=status, headers={"Cache-Control": "no-store"})

        origin = request.headers.get("Origin")
        if origin and origin != f"{request.scheme}://{request.host}":
            return reply(403, message="仅限编导台同源请求。")
        if not authorized(request):
            return reply(401, message="请先在正式编导台设置控制令牌。")
        if (request.content_type != "application/json" or request.content_length is None
                or request.content_length > 12000):
            return reply(400, message="需要小于 12 KB 的文案请求。")
        try:
            data = await request.json()
            field, mode = data["field"], data["mode"]
            limit = {"copy": 160, "speech": 400}[field]
            action = {"polish": "润色原稿，不改变其事实和原意", "generate": "按环节和要求重新拟稿"}[mode]
            for key, size in (("text",4000), ("cue",160), ("brief",300)):
                if not isinstance(data[key], str) or len(data[key]) > size:
                    raise ValueError
            if not (data["text"].strip() if mode == "polish" else (data["cue"]+data["brief"]).strip()):
                raise ValueError
        except (ValueError, TypeError, KeyError):
            return reply(400, message="请检查环节、原稿和生成要求。")
        if slot.locked():
            return reply(429, message="AI 正在处理另一份草稿，请稍后重试。")
        base = os.getenv("MAGPIE_BASE_URL", "http://127.0.0.1:18010/v1").rstrip("/")
        if urlsplit(base).hostname not in ("localhost", "127.0.0.1", "::1"):
            return reply(503, message="未配置本机文案模型，不会向外发送草稿。")
        role = "简明、适合投影阅读的画面文案" if field == "copy" else "自然、适合现场朗读的主持串词"
        prompt = f"{action}。撰写{role}，上限{limit}字。仅输出一版正文。不要虚构姓名、时间、数据。"
        payload = {"model": os.getenv("HOST_LLM_MODEL", "qwen4-35b"), "max_tokens": 640,
                   "chat_template_kwargs": {"enable_thinking": False},
                   "messages": [{"role":"system","content":prompt}, {"role":"user","content":json.dumps(
                       {k:data[k] for k in ("cue","brief","text")},ensure_ascii=False)}]}
        token = os.getenv("MAGPIE_API_KEY")
        try:
            async with slot, aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as client:
                async with client.post(base+"/chat/completions", json=payload, allow_redirects=False,
                                       headers={"Authorization":"Bearer "+token} if token else {}) as res:
                    if res.status != 200:
                        raise ValueError
                    content = (await res.json())["choices"][0]["message"]["content"]
                    if not isinstance(content, str):
                        raise ValueError
                    content = content.split("</think>")[-1].strip()
                    if not content or "<think>" in content:
                        raise ValueError
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError, KeyError, IndexError):
            return reply(503, message="本机模型暂不可用，原稿未变。")
        return reply(200, text=content)

    app.router.add_post("/api/programme/copy-assist", assist)
