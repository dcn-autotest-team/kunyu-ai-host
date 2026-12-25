#!/usr/bin/python3
"""引擎可达性检查：按“生效后端”探 ASR，并给出 LLM/TTS/渲染结果（#193/#233）。

server 侧的 `/api/admin/health/ready` 目前把 ASR 探针写死到 ``HOST_ASR_URL``
（默认 SenseVoice 18800），``HOST_ASR_BACKEND=qwen3`` 时探错了后端（#233）。
本模块先把“按后端选地址 + 标签”做成一处实现，server 的探针、预检和运维
脚本共用同一套规则；接线见 PR 的“需要协调”。

只读：不合成音频、不发聊天（``deep=True`` 才做一次最小模型调用）。

    python3 -m host.engine_health --json        # 在仓库根目录运行
    python3 -m host.engine_health --json --deep
"""
from __future__ import annotations

import argparse
import json
import os
import ssl
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

QWEN_ALIASES = ("qwen3", "qwen", "8001", "qwen3-asr")
SENSEVOICE_ALIASES = ("kuntai", "sensevoice", "18800", "")


def asr_backend() -> dict:
    """Resolve the backend actually selected by ``HOST_ASR_BACKEND``."""
    raw = (os.environ.get("HOST_ASR_BACKEND") or "").strip().lower()
    if raw in QWEN_ALIASES:
        url = (os.environ.get("HOST_QWEN_ASR_URL") or "http://127.0.0.1:8001").strip()
        return {"backend": "qwen3", "url": url,
                "path": "/v1/models", "eval": "models",
                "label": "Qwen3-ASR（生效后端 qwen3）"}
    url = (os.environ.get("HOST_ASR_URL") or "http://127.0.0.1:18800").strip()
    return {"backend": raw or "kuntai", "url": url,
            "path": "/healthz", "eval": "healthz",
            "label": f"SenseVoice（生效后端 {raw or 'kuntai'}）"}


def _targets(deep: bool = False) -> list[dict]:
    llm_url = (os.environ.get("MAGPIE_BASE_URL") or "http://127.0.0.1:18010/v1").strip()
    tts_url = (os.environ.get("TTS_SERVER") or "").strip()
    render_url = (os.environ.get("RENDER_URL") or "").strip()
    asr = asr_backend()
    specs = [{"id": "asr", "label": asr["label"], "url": asr["url"],
              "path": asr["path"], "eval": asr["eval"], "backend": asr["backend"]}]
    if tts_url:
        specs.append({"id": "tts", "label": "TTS 语音合成", "url": tts_url,
                      "path": "/v1/audio/voices", "eval": "voices"})
    specs.append({"id": "llm", "label": "LLM 大模型", "url": llm_url,
                  "path": "/models", "eval": "models"})
    if render_url:
        specs.append({"id": "render", "label": "数字人渲染", "url": render_url,
                      "path": "/health", "eval": "render"})
    return specs


def _join(base: str, path: str) -> str:
    return str(base or "").rstrip("/") + path


def _get_json(url: str, timeout: float = 2.0, opener=None) -> dict:
    opener = opener or urllib.request.urlopen
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    with opener(url, timeout=timeout, context=ctx) as resp:
        body = resp.read().decode("utf-8", "replace")
    return json.loads(body) if body.strip() else {}


def _eval(spec: dict, payload) -> tuple[bool, str]:
    if not isinstance(payload, dict):
        return False, "响应不是 JSON"
    kind = spec["eval"]
    if kind == "healthz":
        ok = payload.get("ok") is not False and payload.get("loaded") is not False
        detail = " / ".join(str(x) for x in (
            payload.get("model"), payload.get("device"),
            f"{payload.get('threads')} 线程" if payload.get("threads") else None,
        ) if x) or "健康检查通过"
        return ok, detail
    if kind == "models":
        data = payload.get("data")
        if not isinstance(data, list) or not data:
            return False, "模型列表为空"
        model = data[0] if isinstance(data[0], dict) else {}
        parts = [str(model.get("id") or "")]
        if model.get("max_model_len"):
            parts.append(f"上下文 {model.get('max_model_len')}")
        return True, " · ".join(p for p in parts if p)
    if kind == "voices":
        voices = payload.get("voices") or []
        uploaded = payload.get("uploaded_voices") or []
        voice_names = {v.get("name") if isinstance(v, dict) else str(v) for v in voices}
        uploaded_names = {v.get("name") if isinstance(v, dict) else str(v) for v in uploaded}
        if uploaded_names and uploaded_names.issubset(voice_names):
            preset_count = max(0, len(voices) - len(uploaded))
            if preset_count == 0 and len(voices) > 0:
                return True, f"共 {len(voices)} 个音色（含 {len(uploaded)} 个克隆）"
            return True, f"{preset_count} 个预设音色 · {len(uploaded)} 个克隆音色"
        return True, f"{len(voices)} 个预设音色 · {len(uploaded)} 个克隆音色"
    if kind == "render":
        return payload.get("ok") is not False, "渲染服务正常"
    return True, "ok"


def probe_one(spec: dict, *, timeout: float = 2.0, opener=None) -> dict:
    start = time.perf_counter()
    url = _join(spec["url"], spec["path"])
    item = {"id": spec["id"], "label": spec["label"], "url": url,
            "backend": spec.get("backend"), "ok": False,
            "latency_ms": None, "detail": ""}
    try:
        payload = _get_json(url, timeout=timeout, opener=opener)
        item["latency_ms"] = round((time.perf_counter() - start) * 1000, 1)
        item["ok"], item["detail"] = _eval(spec, payload)
    except Exception as exc:
        item["latency_ms"] = round((time.perf_counter() - start) * 1000, 1)
        item["detail"] = f"{type(exc).__name__}: {exc}"[:140]
    if item["id"] == "asr" and item["ok"]:
        item["detail"] = f"{item['detail']}（生效后端 {item['backend']}）"
    return item


def probe_engines(*, deep: bool = False, timeout: float = 2.0, opener=None) -> dict:
    specs = _targets(deep=deep)
    items = [probe_one(s, timeout=timeout, opener=opener) for s in specs]
    errors = [i["id"] for i in items if not i["ok"]]
    return {"ok": not errors, "checks": items, "errors": errors,
            "ts": int(time.time())}


def _chat_once(timeout: float = 8.0) -> tuple[bool, str]:
    """One smallest possible chat call; not used by preflight."""
    base = (os.environ.get("MAGPIE_BASE_URL") or "http://127.0.0.1:18010/v1").strip()
    model = (os.environ.get("HOST_LLM_MODEL") or "qwen4-35b").strip()
    body = json.dumps({"model": model, "max_tokens": 1,
                       "messages": [{"role": "user", "content": "hi"}]}).encode()
    req = urllib.request.Request(_join(base, "/chat/completions"), data=body,
                                 headers={"Content-Type": "application/json"})
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        return True, str((data.get("choices") or [{}])[0].get("finish_reason") or "ok")
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"[:120]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="引擎可达性（只读）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--deep", action="store_true", help="再做一次最小 LLM chat")
    ap.add_argument("--timeout", type=float, default=2.0)
    args = ap.parse_args(argv)
    data = probe_engines(deep=False, timeout=args.timeout)
    if args.deep:
        ok, detail = _chat_once()
        data["llm_chat"] = {"ok": ok, "detail": detail}
        data["ok"] = data["ok"] and ok
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(f"ok={data['ok']} errors={data['errors']}")
        for item in data["checks"]:
            print(f" - {item['id']:<6} {item['label']} ok={item['ok']} "
                  f"{item['latency_ms']}ms {item['detail']}")
    return 0 if data["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
