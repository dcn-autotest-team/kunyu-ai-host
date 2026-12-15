"""会后纪要分享 token（纯标准库，无 aiohttp/业务 import）。

用途
----
会后客户查看只需一条**只读、单场、可过期**的链接：
`GET /api/public/minutes/<token>`。token 是 bearer 凭证（谁拿到链接谁可读
这一场的纪要），因此必须自包含、不可猜、不可篡改、可过期，且绝不能用
控制面令牌（KUNYU_CONTROL_TOKEN / EVENT_CONTROL_TOKEN）当签名密钥——控制
令牌能改会议、打断、换音色，泄露面完全不同。

格式（v1，尽量短以便二维码扫描）
--------------------------------
    v1.<base64url(payload)>.<base64url(hmac_tag)>

    payload   = "<meeting_id>|<exp_ms>"，meeting_id 只允许 8-64 位
                [A-Za-z0-9_-]（与该 id 的生成方一致），exp_ms 为 Unix 毫秒。
    hmac_tag  = HMAC-SHA256(key, "v1.<payload_b64>") 的前 16 字节
                （128-bit 截断标签；token 长度可控，伪造概率仍可忽略）。
    base64url 编码不带 "=" 填充。签名校验只接受规范编码：16 字节 tag 的
    22 个字符里，末字符低 4 位是填充位，重编码不等于原文（被改过）一律
    拒绝，否则同一签名有多种写法，与「不可篡改」冲突（#248）。

密钥与轮换
----------
- 密钥只读环境变量 `KUNYU_MINUTES_SHARE_KEY`；未配置时 mint/parse 都返回
  None（调用方应回 503「分享链接未配置」），**绝不回退**到控制/事件令牌。
- 单条撤销由 `server/share_registry.py` 的分享注册表负责（#323）；轮换密钥
  （改值并重启）仍会让**所有旧链接立即失效**，作为全量紧急手段保留。
- token 里不含密钥，只含 meeting_id 与过期时间；服务端无需存储即可校验。
  注册表只存 token 的 SHA-256 用于撤销/访问统计，注册表丢失不影响验签。
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import logging
import os
import re
import time
from urllib.parse import urlsplit

logger = logging.getLogger("kunyu.share_token")

KEY_ENV = "KUNYU_MINUTES_SHARE_KEY"
TTL_ENV = "KUNYU_MINUTES_SHARE_TTL_SEC"
PUBLIC_BASE_ENV = "KUNYU_PUBLIC_BASE_URL"
# TTL 上限保持 7 天（#182；#323 协调方 2026-12-15 决定）：延长属对外安全
# 面变更，需产品负责人决策，不在代码里默认放宽。单条撤销只负责“撤回”，
# 不改变有效期上限。默认 24 小时；KUNYU_MINUTES_SHARE_TTL_SEC 与显式
# expires_days 预设（1/7 天）都封顶 7 天。
DEFAULT_TTL_SEC = 24 * 3600
MAX_TTL_SEC = 7 * 24 * 3600
EXPIRY_PRESETS_DAYS = (1, 7)
MEETING_ID_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")
_TAG_BYTES = 16  # 128-bit truncated HMAC tag
_TAG_B64_LEN = 22  # 16 字节 base64url 无填充长度：末字符 2 位有效 + 4 位填充

_warned_missing_key = False
TOKEN_VERSION = "v1"


def _key() -> str:
    return (os.getenv(KEY_ENV) or "").strip()


def configured() -> bool:
    """分享密钥是否已配置；路由用它决定 503 还是继续。"""
    return bool(_key())


def public_base(env=None) -> tuple[str | None, str | None]:
    """(公网前缀, 问题)；问题为 ``None`` / ``"missing"`` / ``"invalid"``。

    只认显式配置的 ``KUNYU_PUBLIC_BASE_URL``：绝不回退到请求 Host，也不借用
    ``KUNYU_HOME_CHAT_ENTRY_ORIGINS``（那是入口校验的配置，混用会造成隐性
    耦合）。从内网/回环签发时 ``request.scheme://request.host`` 会把
    127.0.0.1 发给客户，链接必然打不开；调用方拿到 None 时必须拒绝签发，
    而不是签一条坏链接（#253）。问题分类只给服务端日志与状态出口，不进
    终端用户错误体（#378）。
    """
    environ = os.environ if env is None else env
    raw = str(environ.get(PUBLIC_BASE_ENV) or "").strip()
    if not raw:
        return None, "missing"
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None, "invalid"
    # 只接受裸前缀：用户信息/查询/片段会原样拼进每条客户链接。
    if parts.username or parts.password or parts.query or parts.fragment:
        return None, "invalid"
    return raw.rstrip("/"), None


def public_base_url(env=None) -> str | None:
    """兼容入口：合法的公网前缀，或 None（未配置/非法，见 ``public_base``）。"""
    return public_base(env)[0]


_warned_base_problems: set[str] = set()


def warn_public_base_once(problem: str) -> None:
    """公网入口不可用的服务端告警（按问题类型去重；变量名只留在日志）。

    #378：面向用户的错误体不再带 ``KUNYU_PUBLIC_BASE_URL``，管理员从这条
    WARNING 看缺什么/配错什么。
    """
    tag = problem if problem in ("missing", "invalid") else "invalid"
    if tag in _warned_base_problems:
        return
    _warned_base_problems.add(tag)
    if tag == "missing":
        logger.warning(
            "%s 未配置：会后客户分享链接拒绝签发（不回退请求 Host/入口来源）",
            PUBLIC_BASE_ENV,
        )
    else:
        logger.warning(
            "%s 不是可用的公网前缀（需 http(s) 绝对地址，且不含用户信息/"
            "查询/片段）：拒绝签发分享链接", PUBLIC_BASE_ENV,
        )


def _ttl_sec(ttl_sec=None) -> int:
    value = 0
    if ttl_sec is not None:
        try:
            value = int(ttl_sec)
        except (TypeError, ValueError):
            value = 0
    if value <= 0:
        raw = (os.getenv(TTL_ENV) or "").strip()
        if raw:
            try:
                value = int(raw)
            except ValueError:
                logger.warning("%s=%r 不是正整数，使用默认 TTL", TTL_ENV, raw)
                value = 0
    if value <= 0:
        value = DEFAULT_TTL_SEC
    return min(value, MAX_TTL_SEC)


def _now_ms(now=None) -> int:
    return int(float(now if now is not None else time.time()) * 1000)


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64d(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def _tag(key: str, signed: str) -> bytes:
    mac = hmac.new(key.encode("utf-8"), signed.encode("ascii"), hashlib.sha256)
    return mac.digest()[:_TAG_BYTES]


def _warn_missing_key_once() -> None:
    global _warned_missing_key
    if not _warned_missing_key:
        _warned_missing_key = True
        logger.warning(
            "%s 未配置：会后分享 mint/parse 均不可用（不回退控制令牌）", KEY_ENV,
        )


def mint_share_token(meeting_id, *, now=None, ttl_sec=None) -> str | None:
    """签发单场只读 token；密钥缺失或 meeting_id 非法时返回 None。

    now 为 Unix 秒（测试可注入）；ttl_sec 默认 24 小时，可被
    KUNYU_MINUTES_SHARE_TTL_SEC 覆盖；两者都封顶 7 天（MAX_TTL_SEC）。
    返回形如 ``v1.<payload>.<tag>`` 的 ASCII 串，可直接拼进 URL。
    """
    meeting_id = str(meeting_id or "").strip()
    if not MEETING_ID_RE.fullmatch(meeting_id):
        return None
    key = _key()
    if not key:
        _warn_missing_key_once()
        return None
    exp_ms = _now_ms(now) + _ttl_sec(ttl_sec) * 1000
    payload = f"{meeting_id}|{exp_ms}".encode("utf-8")
    body = _b64e(payload)
    signed = f"{TOKEN_VERSION}.{body}"
    return f"{signed}.{_b64e(_tag(key, signed))}"


def parse_share_token(token, *, now=None) -> dict | None:
    """校验并解析 token；任何无效/过期/篡改/密钥缺失都返回 None。

    成功返回 ``{"meeting_id": str, "exp_ms": int}``，调用方不应从 token
    文本里自行拼接路径或 meeting id（只信这里的返回值）。
    """
    key = _key()
    if not key:
        _warn_missing_key_once()
        return None
    text = str(token or "").strip()
    parts = text.split(".")
    if len(parts) != 3 or parts[0] != TOKEN_VERSION:
        return None
    _, body, tag_b64 = parts
    # #248：base64url 解码不校验末字符低 4 位填充位，只比解码字节会接受同一
    # tag 的多种写法。先要求「重编码 == 原文」（规范形式），任何字符改动、
    # 标准字母表替代（+/）或多余填充都会在这里被拒。
    if len(tag_b64) != _TAG_B64_LEN:
        return None
    try:
        provided_tag = _b64d(tag_b64)
        payload = _b64d(body).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None
    canonical_tag = _b64e(provided_tag)
    if not hmac.compare_digest(canonical_tag, tag_b64):
        return None
    expected_tag = _tag(key, f"{TOKEN_VERSION}.{body}")
    if not hmac.compare_digest(provided_tag, expected_tag):
        return None
    try:
        meeting_id, exp_text = payload.rsplit("|", 1)
        exp_ms = int(exp_text)
    except (ValueError, TypeError):
        return None
    if not MEETING_ID_RE.fullmatch(meeting_id):
        return None
    if exp_ms <= _now_ms(now):
        return None
    return {"meeting_id": meeting_id, "exp_ms": exp_ms}
