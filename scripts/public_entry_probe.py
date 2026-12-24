#!/usr/bin/env python3
"""公网入口探活：源站自环请求不得判失败（#256）。

从源站机器请求自己的公网入口时，frp/中转机链路的 hairpin 会在部分大页面
上表现为 0 字节、60 秒超时（curl 000）；同一页面从外部客户端与 LAN 直连
都正常。巡检/冒烟若把这种结果直接当「公网入口坏了」，会制造假告警并掩盖
真问题。

判定口径：
- 公网 URL 非空 2xx → PASS（退出码 0）；
- 公网失败/非 2xx/0 字节，但 ``--fallback-url``（内网直连、无 Basic Auth）
  非空 2xx → INCONCLUSIVE：只证明源站自环有问题，必须换外部节点复测，
  **不得判失败**（退出码 0）；
- 公网失败/非 2xx/0 字节且没有内网对照 → INCONCLUSIVE（退出码 0）：
  源站自环不可信，必须换外部节点复测；两边都失败 → FAIL（退出码 2）。

用法：
  python3 -I scripts/public_entry_probe.py \
      --url https://<public>/kunyu/console-next.html \
      --fallback-url https://192.168.41.150:8010/console-next.html \
      [--timeout 8] [--retries 2] [--auth-env KUNYU_PUBLIC_PROBE_AUTH] [--json]

公网入口套了 Basic Auth 时，用 ``--auth-env VAR`` 从环境变量读
``user:password``（不进 argv、不进输出）。没有凭据时 401 只算「本次未通过」，
不会被当成网络故障；JSON 如实记录 status/bytes，便于区分 000（hairpin）
与 401（认证失败）。URL 里的 userinfo 在输出中会被抹掉。

探针显式发送 ``User-Agent: KunyuPublicEntryProbe/1.0``（可用 ``--user-agent``
覆盖）：Cloudflare 会拦截默认的 ``Python-urllib`` UA，返回 HTTP 403 /
17 字节 ``error code: 1010``，导致正常入口也被误报成 403（#776）。

来源站运行时日志会打出 ``self-loop`` 标记，便于区分「自环不可信」与
「外部节点确认故障」。
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

PASS = "pass"
INCONCLUSIVE = "inconclusive"
FAIL = "fail"
SKIP = "skip"
EXIT_OK = 0
EXIT_FAIL = 2
# Cloudflare 会把默认的 Python-urllib UA 拦成 403（error code: 1010）。
DEFAULT_USER_AGENT = "KunyuPublicEntryProbe/1.0"


def _redact_url(url: str) -> str:
    """输出里去掉 userinfo：凭据不能进 journal/JSON。"""
    try:
        parts = urllib.parse.urlsplit(url)
        if not parts.username and not parts.password:
            return url
        host = parts.hostname or ""
        port = parts.port
    except ValueError:
        return "<invalid-url>"
    if port:
        host += f":{port}"
    return urllib.parse.urlunsplit((parts.scheme, host, parts.path, parts.query, ""))


def _auth_header(spec: str) -> str:
    return "Basic " + base64.b64encode(spec.encode("utf-8")).decode("ascii")


def _fetch(url: str, timeout: float, auth_header: str = "",
           user_agent: str = DEFAULT_USER_AGENT) -> dict:
    """单次 GET；网络错误折算 status=0，HTTP 错误保留真实状态码。"""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    headers = {"User-Agent": user_agent}
    if auth_header:
        headers["Authorization"] = auth_header
    request = urllib.request.Request(url, headers=headers)
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=ctx) as resp:
            body = resp.read()
            status = int(resp.status)
        error = ""
    except urllib.error.HTTPError as exc:  # 401/403/5xx：边缘/入口活着，如实记录
        status = int(exc.code)
        try:
            body = exc.read()
        except Exception:  # noqa: BLE001 - 读错误体失败不影响判定
            body = b""
        error = f"HTTP {status}"
    except Exception as exc:  # noqa: BLE001 - 超时/连接重置都按 000 处理
        message = f"{type(exc).__name__}: {exc}"
        safe = _redact_url(url)
        if safe != url:
            message = message.replace(url, safe)
        status, body, error = 0, b"", message
    return {
        "url": _redact_url(url),
        "status": status,
        "bytes": len(body),
        "error": error,
        "elapsed_ms": round((time.monotonic() - started) * 1000),
    }


def _ok(result: dict) -> bool:
    """非空 2xx 才算通过；0 字节的 200 同样不可信（#256 的 244 KB 页面）。"""
    return 200 <= int(result.get("status") or 0) < 300 and int(result.get("bytes") or 0) > 0


def probe(url: str, timeout: float = 8.0, retries: int = 3, target: str = "public",
          auth_header: str = "", user_agent: str = DEFAULT_USER_AGENT) -> dict:
    attempts = []
    for _ in range(max(1, int(retries))):
        attempt = _fetch(url, timeout, auth_header, user_agent)
        attempts.append(attempt)
        if _ok(attempt):
            break
    return {"target": target, "ok": _ok(attempts[-1]),
            "attempts": attempts, "final": attempts[-1]}


def _auth_note(public: dict) -> str:
    """401/403 是认证/授权问题；写进 reason，避免被当成 hairpin。"""
    status = int((public.get("final") or {}).get("status") or 0)
    if status in (401, 403):
        return f"公网入口返回 {status}（认证/授权问题，不是 hairpin）；"
    return ""


def classify(public: dict, fallback: dict | None = None) -> dict:
    """把公网/内网两次结果折算成 pass|inconclusive|fail。"""
    if public["ok"]:
        return {"verdict": PASS, "exit_code": EXIT_OK,
                "reason": "公网入口返回非空 2xx"}
    note = _auth_note(public)
    if fallback is not None and fallback["ok"]:
        if note:
            reason = note + "内网直连正常；不得判失败，必须换外部节点复测"
        else:
            reason = ("self-loop：公网请求失败/非 2xx/0 字节，但内网直连正常；"
                      "不得判失败，必须换外部节点复测")
        return {"verdict": INCONCLUSIVE, "exit_code": EXIT_OK, "reason": reason}
    if fallback is not None:
        if note:
            reason = note + "内网直连也非 2xx：先核对凭据与 fallback 地址"
        else:
            reason = "公网失败且内网直连也失败：入口确实不可用"
        return {"verdict": FAIL, "exit_code": EXIT_FAIL, "reason": reason}
    if note:
        reason = note + "没有内网直连对照；先核对凭据，再换外部节点复测"
    else:
        reason = ("源站自环不可信：公网请求失败/非 2xx/0 字节，且没有可用的"
                  "内网直连对照；不得判失败，必须换外部节点复测")
    return {"verdict": INCONCLUSIVE, "exit_code": EXIT_OK, "reason": reason}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", required=True,
                        help="待验证的公网入口 URL；空值 = SKIP（巡检未配置）")
    parser.add_argument("--fallback-url", default="",
                        help="同一页面的内网直连 URL（对照用；推荐必填）")
    parser.add_argument("--timeout", type=float, default=8.0, help="单次请求超时秒")
    parser.add_argument("--retries", type=int, default=3, help="最多尝试次数")
    parser.add_argument("--auth-env", default="", metavar="VAR",
                        help="从该环境变量读 user:password，仅用于 --url（不进 argv）")
    parser.add_argument("--user-agent", default=DEFAULT_USER_AGENT,
                        help="请求 User-Agent（默认避开 Cloudflare 1010 拦截）")
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    args = parser.parse_args(argv)

    if not args.url.strip():
        result = {"verdict": SKIP, "exit_code": EXIT_OK,
                  "reason": "未配置公网入口 URL（巡检 env / --url 为空），未做探测"}
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        else:
            print(f"SKIP: {result['reason']}")
        return EXIT_OK

    auth_header = ""
    if args.auth_env:
        spec = os.environ.get(args.auth_env, "")
        if spec and ":" not in spec:
            print(f"配置错误：环境变量 {args.auth_env} 必须是 user:password",
                  file=sys.stderr)
            return EXIT_FAIL
        if spec:
            auth_header = _auth_header(spec)

    public = probe(args.url, timeout=args.timeout, retries=args.retries,
                   auth_header=auth_header, user_agent=args.user_agent)
    fallback = probe(args.fallback_url, timeout=args.timeout, retries=args.retries,
                     target="fallback", user_agent=args.user_agent) if args.fallback_url else None
    verdict = classify(public, fallback)
    result = {**verdict, "public": public, "fallback": fallback}

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        for probe_result in (public, fallback):
            if probe_result is None:
                continue
            final = probe_result["final"]
            print(f"{probe_result['target']:8s} status={final['status']:3d} "
                  f"bytes={final['bytes']:8d} elapsed={final['elapsed_ms']}ms "
                  f"attempts={len(probe_result['attempts'])} "
                  f"ok={probe_result['ok']}")
            if final["error"]:
                print(f"         error={final['error']}")
        print(f"{verdict['verdict'].upper()}: {verdict['reason']}")
    return int(verdict["exit_code"])


if __name__ == "__main__":
    sys.exit(main())
