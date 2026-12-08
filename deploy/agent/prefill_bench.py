#!/usr/bin/env python3
"""绕过前缀缓存的真实 prefill 测试：每次请求前缀随机不同。"""
import json, os, statistics, time, uuid, urllib.request
BASE = os.environ.get("BASE", "http://127.0.0.1:18010/v1")
MODEL = os.environ.get("MODEL", "qwen4-35b")
TAG = os.environ.get("TAG", "target")
SIZES = [4096, 16384, 32768]

def prompt_for(n):
    nonce = uuid.uuid4().hex
    para = ("前缀唯一标记%s。这是一段中文材料，用于测量冷启动 prefill 延迟，内容包含会议安排、"
            "项目排期、风险评估与责任人分工等要素。" % nonce)
    reps = max(1, n // 40)
    return "材料开始\n" + (para + "\n") * reps + "材料结束。请只回复两个字：收到。"

def call(p):
    body = {"model": MODEL, "messages": [{"role": "user", "content": p}],
            "max_tokens": 8, "temperature": 0.0, "stream": True,
            "stream_options": {"include_usage": True},
            "chat_template_kwargs": {"enable_thinking": False}, "ignore_eos": True}
    req = urllib.request.Request(BASE + "/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.perf_counter(); ttft = None; usage = {}
    with urllib.request.urlopen(req, timeout=900) as r:
        for line in r:
            line = line.decode("utf-8", "ignore").strip()
            if not line.startswith("data: "):
                continue
            payload = line[6:]
            if payload == "[DONE]":
                break
            try:
                obj = json.loads(payload)
            except Exception:
                continue
            if obj.get("usage"):
                usage = obj["usage"]
            ch = obj.get("choices") or []
            if ch and ((ch[0].get("delta") or {}).get("content") or (ch[0].get("delta") or {}).get("reasoning_content")):
                if ttft is None:
                    ttft = time.perf_counter() - t0
    total = time.perf_counter() - t0
    return usage.get("prompt_tokens") or 0, ttft, total

out = {"tag": TAG, "results": {}}
for n in SIZES:
    rows = []
    for _ in range(2):
        pt, ttft, total = call(prompt_for(n))
        rows.append((pt, ttft, total))
    ptoks = [r[0] for r in rows]
    ttfts = [r[1] for r in rows]
    prefill_tps = [r[0] / r[1] for r in rows if r[1]]
    out["results"][str(n)] = {
        "prompt_tokens": int(statistics.fmean(ptoks)),
        "ttft_s": [round(t, 3) for t in ttfts],
        "ttft_p50": round(statistics.median(ttfts), 3),
        "prefill_tok_s": round(statistics.fmean(prefill_tps), 1),
    }
    print(f"[{TAG}] ~{n} tok: 实际 prompt={int(statistics.fmean(ptoks))} "
          f"TTFT={out['results'][str(n)]['ttft_p50']}s prefill≈{out['results'][str(n)]['prefill_tok_s']} tok/s", flush=True)
json.dump(out, open(os.environ.get("OUT", "/tmp/prefill.json"), "w"), ensure_ascii=False, indent=2)
