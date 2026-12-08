#!/usr/bin/env python3
"""Qwen4-35B 标准化压测：TTFT / 解码速度 / 长上下文 / 并发吞吐（仅标准库）。"""
import json, os, statistics, sys, threading, time, urllib.request
from concurrent.futures import ThreadPoolExecutor

BASE = os.environ.get("BASE", "http://127.0.0.1:18010/v1")
MODEL = os.environ.get("MODEL", "qwen4-35b")
TAG = os.environ.get("TAG", "target")
NO_THINK = os.environ.get("NO_THINK", "1") == "1"
IGNORE_EOS = os.environ.get("IGNORE_EOS", "1") == "1"
OUT = os.environ.get("OUT", "/tmp/bench-result.json")

def mk_prompt(target_tokens):
    """用中文段落拼出接近目标 token 数的 prompt。"""
    para = ("这是一段用于压测的中文材料，内容涉及会议安排、项目排期、风险评估与责任人分工。"
            "我们需要在保证质量的前提下，评估模型在长上下文条件下的首字延迟与解码吞吐表现。")
    reps = max(1, target_tokens // 55)
    return ("以下是会议背景材料，请阅读后只用一句话回答最后的问题。\n"
            + (para + "\n") * reps
            + "\n问题：这次联调验收定在哪一天？请直接回答。")

def one_call(prompt, max_tokens, timeout=600):
    body = {
        "model": MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "temperature": 0.0,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if NO_THINK:
        body["chat_template_kwargs"] = {"enable_thinking": False}
    if IGNORE_EOS and max_tokens >= 64:
        body["ignore_eos"] = True
    req = urllib.request.Request(BASE + "/chat/completions",
                                 data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    ttft = None; chunks = 0; usage = {}
    with urllib.request.urlopen(req, timeout=timeout) as r:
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
            if ch:
                d = ch[0].get("delta") or {}
                if d.get("content") or d.get("reasoning_content"):
                    chunks += 1
                    if ttft is None:
                        ttft = time.perf_counter() - t0
    total = time.perf_counter() - t0
    pt = usage.get("prompt_tokens") or 0
    ct = usage.get("completion_tokens") or chunks
    dec = total - (ttft or 0)
    return {
        "ttft_s": ttft, "total_s": total, "prompt_tok": pt,
        "out_tok": ct, "decode_s": dec,
        "decode_tps": (ct / dec) if dec > 0 and ct else None,
    }

def stats(vals):
    vals = [v for v in vals if v is not None]
    if not vals:
        return None
    s = sorted(vals)
    return {
        "n": len(s), "min": s[0], "p50": statistics.median(s),
        "mean": statistics.fmean(s), "max": s[-1],
        "p95": s[min(len(s) - 1, int(round(0.95 * (len(s) - 1))) )],
    }

SCEN = [
    ("A_短问答",      30,    64,   1, 5),
    ("B_中段生成",   200,   256,   1, 3),
    ("C_长输出",      50,  1024,   1, 2),
    ("D_长输入4k",  4096,   128,   1, 2),
    ("E_长输入16k",16384,   128,   1, 2),
    ("F_并发4",      200,   128,   4, 2),
    ("G_并发8",      200,   128,   8, 2),
    ("H_长输入32k", 32768,   128,   1, 1),
]

results = {"tag": TAG, "base": BASE, "model": MODEL, "no_think": NO_THINK, "scenarios": {}}

# 预热（编译/cudagraph 捕获）
print(f"[{TAG}] 预热 ...", flush=True)
try:
    one_call("你好", 8)
except Exception as e:
    print(f"[{TAG}] 预热失败: {e}", flush=True)

for name, ptok, mtok, conc, rounds in SCEN:
    prompt = mk_prompt(ptok)
    rows = []
    for r in range(rounds):
        if conc == 1:
            try:
                rows.append(one_call(prompt, mtok))
            except Exception as e:
                rows.append({"error": str(e)})
        else:
            with ThreadPoolExecutor(max_workers=conc) as ex:
                futs = [ex.submit(one_call, prompt, mtok) for _ in range(conc)]
                for f in futs:
                    try:
                        rows.append(f.result())
                    except Exception as e:
                        rows.append({"error": str(e)})
    ok = [r for r in rows if "error" not in r]
    agg = {
        "ttft_s": stats([r["ttft_s"] for r in ok]),
        "decode_tps": stats([r["decode_tps"] for r in ok]),
        "total_s": stats([r["total_s"] for r in ok]),
        "prompt_tok": (ok[0]["prompt_tok"] if ok else None),
        "out_tok": (ok[0]["out_tok"] if ok else None),
        "errors": len(rows) - len(ok),
    }
    if conc > 1 and ok:
        wall = max(r["total_s"] for r in ok)
        agg["agg_out_tps"] = sum(r["out_tok"] for r in ok) / wall
        agg["concurrency"] = conc
        agg["per_request"] = [{k: (round(v, 3) if isinstance(v, float) else v)
                               for k, v in r.items()} for r in ok]
    results["scenarios"][name] = agg
    print(f"[{TAG}] {name}: ttft={agg['ttft_s'] and round(agg['ttft_s']['p50'],3)}s "
          f"decode={agg['decode_tps'] and round(agg['decode_tps']['p50'],2)} tok/s "
          f"out={agg['out_tok']} err={agg['errors']}", flush=True)

results["hbm"] = None
with open(OUT, "w", encoding="utf-8") as f:
    json.dump(results, f, ensure_ascii=False, indent=2)
print(f"[{TAG}] 结果写入 {OUT}", flush=True)
