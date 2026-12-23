"""控制/管理面统一鉴权中间件。

背景（v0.2.0 安全评审 P0/P1，issues #177/#181/#182/#232）：应用监听
0.0.0.0（自签 HTTPS）。控制面原先只保护 `/api/host/` 与 `/api/admin/` 两个
前缀，KB 上传/重建、形象增删改、`/human`、RTC、`/v1/audio/*`、
`/api/show/*`、`/api/meeting/*`、`/api/history/*`、`/api/control/*` 都能在
配置令牌后继续被匿名调用。这里改成「默认拒绝 + 显式公开白名单」的单点约束。

令牌来源（任一命中即可）：
- `X-Control-Token` 请求头；
- `?token=` 查询参数（WebSocket / 浏览器把令牌放 URL 时用）；
- `kunyu_control_token_v1` Cookie。浏览器页面把 URL 里的令牌记进
  localStorage（`web/assets/js/control-token.js`）后，并不会给所有新保护的
  前缀补头；服务端在带令牌的请求上回写 HttpOnly + SameSite=Strict 的会话
  cookie，使同源页面请求（含 WebSocket 升级）天然携带凭据。这样不改前端
  就能在配置令牌后让页面继续工作。

两种模式：
1. 配置了 KUNYU_CONTROL_TOKEN / EVENT_CONTROL_TOKEN：所有非公开路径必须带
   令牌，否则 401。
2. 未配置令牌（150 内网演示现状）：**完全 no-op**，管理面行为与改动前一致；
   启动时只打一次醒目告警。默认安全姿态（生成令牌/拒绝无令牌监听）属于部署
   层决策，见 #177 待协调项。

公开白名单：
- `/api/public/*`：单场纪要分享（token 自证）与观众公共资源；
- `/api/admin/health/live|ready`：探针不泄露配置；
- `/api/event/*`：事件包有自己的 `X-Event-Token` 模型，避免双令牌；
- `/api/home-chat/*`：首页语音对话有自己的同源/CIDR/relay 校验；
- GET/HEAD `/api/stage/covers*`：观众待机轮播图只读；
- GET `/api/show/media`：WS 用一次性 media ticket 自证，无法带自定义头。
"""
from __future__ import annotations

import hmac
import os

from aiohttp import web

from utils.logger import logger

_warned_once = False


def warn_auth_posture() -> None:
    """启动时把鉴权姿态写进日志（#177：未配置令牌要显式可见，不能悄悄全开）。"""
    global _warned_once
    if _warned_once:
        return
    _warned_once = True
    if _env_token():
        logger.info("[AUTH] 控制令牌已配置：所有非公开接口要求令牌")
    else:
        logger.warning(
            "[AUTH] 未配置 KUNYU_CONTROL_TOKEN：控制面鉴权未启用（内网演示模式，"
            "行为不变）；生产入口应配置控制令牌以强制鉴权")


# 受保护前缀：保留 host/admin 两个字面量（rules_gate 会核对），`/api/` 覆盖
# 其余 API；`/v1/audio/` 是商汤 TTS/ASR 兼容网关。
PROTECTED_PREFIXES = ("/api/", "/api/host/", "/api/admin/", "/v1/audio/")
# 老 LiveTalking 接口：能直接驱动数字人说话/录音/收音频。
PROTECTED_EXACT = frozenset({
    "/human",
    "/humanaudio",
    "/interrupt_talk",
    "/set_audiotype",
    "/record",
    "/is_speaking",
    "/offer",
    "/whep",
    "/sse",
    "/api/asr",
})
PROTECTED_PATH_PREFIXES = ("/record/",)
# 配了令牌也放行的健康探针（rules_gate 要求这里只能放已注册的探针）。
OPEN_PATHS = frozenset({
    "/api/admin/health/live",
    "/api/admin/health/ready",
})
# 自证凭据的公开路径族。
PUBLIC_PREFIXES = (
    "/api/public/",
    "/api/admin/health/",
    "/api/event/",
    "/api/home-chat/",
)
# 观众只读资源：只放行 GET/HEAD。
PUBLIC_READ_PREFIXES = ("/api/stage/covers",)
# WS 用 Sec-WebSocket-Protocol 里的一次性 ticket 自证，无法带自定义头。
PUBLIC_WS_PATHS = frozenset({"/api/show/media"})

COOKIE_NAME = "kunyu_control_token_v1"
COOKIE_MAX_AGE_SEC = 24 * 3600


def _env_token() -> str:
    return (os.getenv("KUNYU_CONTROL_TOKEN") or os.getenv("EVENT_CONTROL_TOKEN") or "").strip()


def _request_token(request: web.Request) -> str:
    """优先取 X-Control-Token 头；其次 ?token=；再次服务端回写的会话 cookie。"""
    headers = getattr(request, "headers", None) or {}
    header = headers.get("X-Control-Token")
    if header:
        return header
    query = getattr(request, "query", None) or {}
    query_token = query.get("token", "")
    if query_token:
        return query_token
    cookies = getattr(request, "cookies", None) or {}
    return cookies.get(COOKIE_NAME, "") or ""


def token_matches(request: web.Request, configured: str) -> bool:
    if not configured:
        return True
    provided = _request_token(request)
    return bool(provided) and hmac.compare_digest(str(provided), configured)


def is_authorized(request: web.Request, ws: bool = False) -> bool:
    """Single control-token check shared by the middleware and route guards.

    Accepts the same three carriers everywhere: X-Control-Token header,
    ``?token=`` query (including WebSocket handshakes) and the HttpOnly cookie
    written back by :func:`control_auth_middleware`.
    """
    return token_matches(request, _env_token())


def _is_public_path(path: str, method: str) -> bool:
    if path in OPEN_PATHS:
        return True
    if any(path.startswith(p) for p in PUBLIC_PREFIXES):
        return True
    if path in PUBLIC_WS_PATHS:
        return True
    if method in {"GET", "HEAD"} and any(path.startswith(p) for p in PUBLIC_READ_PREFIXES):
        return True
    return False


def _is_protected_path(path: str, method: str) -> bool:
    if _is_public_path(path, method):
        return False
    if path in PROTECTED_EXACT:
        return True
    if path == "/api" or any(path.startswith(p) for p in PROTECTED_PREFIXES):
        return True
    return any(path.startswith(p) for p in PROTECTED_PATH_PREFIXES)


def _unauthorized(message: str) -> web.Response:
    return web.json_response(
        {"code": "unauthorized", "message": message},
        status=401,
        headers={"Cache-Control": "no-store"},
    )


def _remember_token(request: web.Request, response: web.StreamResponse, token: str) -> None:
    """校验通过的令牌回写成 HttpOnly 会话 cookie，供无法设置头的同源请求复用。"""
    if not token or request.cookies.get(COOKIE_NAME) == token:
        return
    if getattr(response, "prepared", False):
        return
    response.set_cookie(
        COOKIE_NAME, token,
        max_age=COOKIE_MAX_AGE_SEC, path="/", httponly=True,
        samesite="Strict", secure=bool(request.secure),
    )


@web.middleware
async def control_auth_middleware(request: web.Request, handler):
    # 未配置令牌 = 完全放行：150 内网演示的行为保持不变（#177 的安全默认值由
    # 部署层决定，不在代码里改成拒绝）。配置令牌后所有非公开路径强制校验。
    configured = _env_token()
    if not configured:
        return await handler(request)
    path, method = request.path, request.method
    # CORS 预检不携带凭据（浏览器规范如此），且跨源许可已由显式白名单收敛
    # （#180）；预检本身放行，否则配置令牌后白名单来源也永远拿不到预检结果。
    if method == "OPTIONS":
        return await handler(request)
    provided = _request_token(request)
    if _is_protected_path(path, method) and not (
            provided and hmac.compare_digest(str(provided), configured)):
        return _unauthorized("缺少或错误的控制令牌（X-Control-Token / ?token=）")
    response = await handler(request)
    if provided and hmac.compare_digest(str(provided), configured):
        _remember_token(request, response, str(provided))
    return response
