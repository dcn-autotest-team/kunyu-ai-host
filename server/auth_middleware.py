"""控制/管理面统一鉴权中间件。

背景（v0.2.0 安全评审 P0/P1）：应用监听 0.0.0.0（自签 HTTPS），而
`/api/host/*`（驱动会议主持、打断、换音色、声纹）与 `/api/admin/*`
（读全量配置、会话、指标、画像切换）此前全部无鉴权——内网任意主机都能
调用/读走。这里用一个中间件*单点*统一约束，而不是逐个 handler 打补丁。

令牌模型与 server/show_routes._authorized 完全一致，保持向后兼容：
- 未配置 KUNYU_CONTROL_TOKEN / EVENT_CONTROL_TOKEN 时**直接放行**（no-op），
  150 现网「无令牌」部署行为完全不变；
- 配置了令牌时，`/api/host/` 与 `/api/admin/` 下除白名单外的请求必须带
  `X-Control-Token` 头或 `?token=` 查询参数（WebSocket / 浏览器把令牌放 URL
  时可用查询参数），否则返回 401。

白名单（配了令牌也放行）：`/api/admin/health/live`、`/api/admin/health/ready`
——存活/就绪探针不泄露配置，且被 systemd/探针周期调用，不应要求令牌。
"""
from __future__ import annotations

import hmac
import os
from typing import Iterable, Optional

from aiohttp import web

# 受保护前缀：命中即需鉴权（令牌未配置时整体 no-op）。
PROTECTED_PREFIXES = ("/api/host/", "/api/admin/")
# 配了令牌也放行的健康探针。
OPEN_PATHS = frozenset({
    "/api/admin/health/live",
    "/api/admin/health/ready",
})


def _env_token() -> str:
    return (os.getenv("KUNYU_CONTROL_TOKEN") or os.getenv("EVENT_CONTROL_TOKEN") or "").strip()


def _request_token(request: web.Request) -> str:
    """优先取 X-Control-Token 头；浏览器/WS 场景允许 ?token= 查询参数。"""
    header = request.headers.get("X-Control-Token")
    if header:
        return header
    return request.query.get("token", "") or ""


def _is_protected(path: str, prefixes: Iterable[str], open_paths: Iterable[str]) -> bool:
    if path in open_paths:
        return False
    return any(path.startswith(p) for p in prefixes)


@web.middleware
async def control_auth_middleware(request: web.Request, handler):
    token = _env_token()
    if not token:
        # 没有配置令牌：保持既有开放行为（150 现状）。
        return await handler(request)
    if not _is_protected(request.path, PROTECTED_PREFIXES, OPEN_PATHS):
        return await handler(request)
    provided = _request_token(request)
    if provided and hmac.compare_digest(str(provided), token):
        return await handler(request)
    return web.json_response(
        {"code": -1, "msg": "unauthorized: 缺少或错误的控制令牌（X-Control-Token / ?token=）"},
        status=401,
        headers={"Cache-Control": "no-store"},
    )
