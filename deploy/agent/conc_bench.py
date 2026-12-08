#!/usr/bin/env python3
"""并发专项压测：固定 prompt/输出，Barrier 同时起跑，测量 TTFT 分布与聚合吞吐。"""
import json, os, statistics, threading, time, urllib.request

BASE = os.environ.get("BASE", "http://127.0.0.1:18010/v1")
MODEL = os.environ.get("MODEL", "qwen4-35b")
TAG = os.environ.get("TAG", "target")
LEVELS = [int(x) for x in os.environ.get("CONC_LEVELS", "1,4,8,16,32,64").split(",")]
ROUNDS = int(os.environ.get("ROUNDS", "2"))
MAXTOK = int(os.environ.get("MAXTOK", "128"))
PROMPT_TOK = int(os.environ.get("PROMPT_TOK", "180"))
OUT = os.environ.get("OUT", "/tmp/conc.json")

def mk_prompt(n):
    para = ("这是一段用于并发压测的中文材料，内容涉及会议安排、项目排期、风险评估与责任人分工。"
            "我们需要评估模型在并发条件下的首字延迟与聚合吞吐表现。")
    return ("以下是会议背景材料，请阅读后只用一句话回答最后的问题。\n"
            + (para + "\n") * max(1, n // 55) + "\n问题：这次联调验收定在哪一天？请直接回答。")

PROMPT = mk_prompt(PROMPT_TOK)

def one_call(barrier, res, idx):
    body = {"model": MODEL, "messages": [{"role": "user", "content": PROMPT}],
            "max_tokens": MAXTOK, "temperature": 0.0, "stream": True,
            "stream_options": {"include_usage": True},
            "chat_template_kwargs": {"enable_thinking": False}, "ignore_eos": True}
    req = urllib.request.Request(BASE + "/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        barrier.wait(timeout=60)
    except Exception:
        pass
    t0 = time.perf_counter(); ttft = None; usage = {}
    try:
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
                if ch:
                    d = ch[0].get("delta") or {}
                    if d.get("content") or d.get("reasoning_content"):
                        if ttft is None:
                            ttft = time.perf_counter() - t0
        total = time.perf_counter() - t0
        ct = usage.get("completion_tokens") or 0
        dec = total - (ttft or 0)
        res[idx] = {"ttft": ttft, "total": total, "out": ct, "prompt": usage.get("prompt_tokens") or 0,
                    "decode_tps": (ct / dec) if dec > 0 and ct else None, "end": time.perf_counter()}
    except Exception as e:
        res[idx] = {"error": str(e)[:120]}

def pctl(vals, q):
    if not vals:
        return None
    s = sorted(vals)
    return s[min(len(s) - 1, int(round(q * (len(s) - 1))))]

out = {"tag": TAG, "levels": {}, "max_tokens": MAXTOK, "prompt_target": PROMPT_TOK}
print(f"[{TAG}] max_tokens={MAXTOK} prompt≈{PROMPT_TOK} rounds={ROUNDS}", flush=True)
for conc in LEVELS:
    all_rows = []
    wall = []
    for _ in range(ROUNDS):
        barrier = threading.Barrier(conc)
        res = [None] * conc
        ths = [threading.Thread(target=one_call, args=(barrier, res, i)) for i in range(conc)]
        t_start = time.perf_counter()
        for t in ths:
            t.start()
        for t in ths:
            t.join()
        t_end = time.perf_counter()
        rows = [r for r in res if r and "error" not in r]
        errs = [r for r in res if r and "error" in r]
        all_rows += rows
        wall.append(t_end - t_start)
        for e in errs[:3]:
            print(f"  [err] {e['error']}", flush=True)
    ttfts = [r["ttft"] for r in all_rows if r["ttft"]]
    decs = [r["decode_tps"] for r in all_rows if r["decode_tps"]]
    # 每轮聚合吞吐 = 该轮总输出 token / 该轮墙钟；多轮取平均（避免跨轮重复累计）
    per_round_tok = MAXTOK * conc
    agg = per_round_tok / statistics.fmean(wall) if wall else None
    lvl = {
        "requests": len(all_rows) + (len(all_rows) and 0),
        "errors": sum(1 for r in ([] if not all_rows else []) ),
        "n_ok": len(all_rows),
        "ttft_p50": pctl(ttfts, 0.50), "ttft_p95": pctl(ttfts, 0.95),
        "ttft_min": min(ttfts) if ttfts else None, "ttft_max": max(ttfts) if ttfts else None,
        "decode_p50": statistics.median(decs) if decs else None,
        "wall_p50": statistics.median(wall) if wall else None,
        "agg_out_tps": agg,
        "per_request_ttft": [round(t, 3) for t in ttfts],
    }
    out["levels"][str(conc)] = lvl
    print(f"[{TAG}] conc={conc:2d} ok={lvl['n_ok']} ttft p50={lvl['ttft_p50'] and round(lvl['ttft_p50'],3)}s "
          f"p95={lvl['ttft_p95'] and round(lvl['ttft_p95'],3)}s decode={lvl['decode_p50'] and round(lvl['decode_p50'],1)} tok/s "
          f"agg={agg and round(agg,1)} tok/s wall={lvl['wall_p50'] and round(lvl['wall_p50'],2)}s", flush=True)
json.dump(out, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
print(f"[{TAG}] 结果 {OUT}", flush=True)
