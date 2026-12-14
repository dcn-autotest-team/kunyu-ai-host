#!/usr/bin/env python3
"""公网入口探活：源站自环请求不得判失败（#256）。

从源站机器请求自己的公网入口时，frp/中转机链路的 hairpin 会在部分大页面
上表现为 0 字节、60 秒超时（curl 000）；同一页面从外部客户端与 LAN 直连
都正常。巡检/冒烟若把这种结果直接当「公网入口坏了」，会制造假告警并掩盖
真问题。

判定口径：
- 公网 URL 非空 2xx → PASS（退出码 0）；
- 公网失败/0 字节，但 ``--fallback-url``（内网直连）非空 2xx → INCONCLUSIVE：
  只证明源站自环有问题，必须换外部节点复测，**不得判失败**（退出码 0）；
- 公网失败/0 字节且没有内网对照 → INCONCLUSIVE（退出码 0）：源站自环
  不可信，必须换外部节点复测；两边都失败 → FAIL（退出码 2）。

用法：
  python3 -I scripts/public_entry_probe.py \
      --url https://<public>/kunyu/console-next.html \
      --fallback-url https://192.168.41.150:8010/console-next.html \
      [--timeout 8] [--retries 3] [--json]

来源站运行时日志会打出 ``self-loop`` 标记，便于区分「自环不可信」与
「外部节点确认故障」。
"""
from __future__ import annotations

import argparse
import json
import ssl
import sys
import time
import urllib.request

PASS = "pass"
INCONCLUSIVE = "inconclusive"
FAIL = "fail"
EXIT_OK = 0
EXIT_FAIL = 2


def _fetch(url: str, timeout: float) -> dict:
    """单次 GET；任何网络错误都折算成 status=0 + 0 字节，不抛异常。"""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    started = time.monotonic()
    try:
        with urllib.request.urlopen(url, timeout=timeout, context=ctx) as resp:
            body = resp.read()
            status = int(resp.status)
        error = ""
    except Exception as exc:  # noqa: BLE001 - 超时/连接重置都按 000 处理
        status, body, error = 0, b"", f"{type(exc).__name__}: {exc}"
    return {
        "url": url,
        "status": status,
        "bytes": len(body),
        "error": error,
        "elapsed_ms": round((time.monotonic() - started) * 1000),
    }


def _ok(result: dict) -> bool:
    """非空 2xx 才算通过；0 字节的 200 同样不可信（#256 的 244 KB 页面）。"""
    return 200 <= int(result.get("status") or 0) < 300 and int(result.get("bytes") or 0) > 0


def probe(url: str, timeout: float = 8.0, retries: int = 3, target: str = "public") -> dict:
    attempts = []
    for _ in range(max(1, int(retries))):
        attempt = _fetch(url, timeout)
        attempts.append(attempt)
        if _ok(attempt):
            break
    return {"target": target, "ok": _ok(attempts[-1]),
            "attempts": attempts, "final": attempts[-1]}


def classify(public: dict, fallback: dict | None = None) -> dict:
    """把公网/内网两次结果折算成 pass|inconclusive|fail。"""
    if public["ok"]:
        return {"verdict": PASS, "exit_code": EXIT_OK,
                "reason": "公网入口返回非空 2xx"}
    if fallback is not None and fallback["ok"]:
        return {
            "verdict": INCONCLUSIVE,
            "exit_code": EXIT_OK,
            "reason": ("self-loop：公网请求失败/0 字节，但内网直连正常；"
                       "不得判失败，必须换外部节点复测"),
        }
    if fallback is not None:
        return {"verdict": FAIL, "exit_code": EXIT_FAIL,
                "reason": "公网失败且内网直连也失败：入口确实不可用"}
    return {
        "verdict": INCONCLUSIVE,
        "exit_code": EXIT_OK,
        "reason": ("源站自环不可信：公网请求失败/0 字节，且没有可用的内网直连"
                   "对照；不得判失败，必须换外部节点复测"),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", required=True, help="待验证的公网入口 URL")
    parser.add_argument("--fallback-url", default="",
                        help="同一页面的内网直连 URL（对照用；推荐必填）")
    parser.add_argument("--timeout", type=float, default=8.0, help="单次请求超时秒")
    parser.add_argument("--retries", type=int, default=3, help="最多尝试次数")
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    args = parser.parse_args(argv)

    public = probe(args.url, timeout=args.timeout, retries=args.retries)
    fallback = probe(args.fallback_url, timeout=args.timeout, retries=args.retries,
                     target="fallback") if args.fallback_url else None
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
