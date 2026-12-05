"""patch host-svc app.py：修 LLM 模型为 group/local + 加本地兜底 + 强化主持 prompt"""
import re

P = "/root/host-svc/app.py"
s = open(P, encoding="utf-8").read()

# 1. 配置：非推理模型 + 兜底候选
s = re.sub(
    r'LLM_BASE\s*=\s*"[^"]+"\nLLM_MODEL\s*=\s*"[^"]+"',
    '''LLM_MAIN_BASE = "http://127.0.0.1:3425/v1"
LLM_MAIN_MODEL = "group/local"          # 非推理，实测 528ms；smart-split 会思考 1.4s
LLM_FALLBACK_BASE = "http://127.0.0.1:18900/v1"
LLM_FALLBACK_MODEL = "Qwen3-0.6B"        # 本地兜底，无隧道也能说话
LLM_BASE = LLM_MAIN_BASE
LLM_MODEL = LLM_MAIN_MODEL''',
    s)

# 2. LLM 调用：主用流式，失败或空则非流式兜底
old_call = '''    t0 = time.perf_counter()
    first_token = None
    out = []
    async with httpx.AsyncClient(timeout=60) as c:
        async with c.stream("POST", f"{LLM_BASE}/chat/completions",
                            json={"model": LLM_MODEL, "messages": msgs,
                                  "max_tokens": 200, "temperature": 0.4, "stream": True}) as r:
            async for line in r.aiter_lines():
                if not line.startswith("data:"):
                    continue
                d = line[5:].strip()
                if d == "[DONE]":
                    break
                try:
                    delta = json.loads(d)["choices"][0].get("delta", {}).get("content")
                    if delta:
                        if first_token is None:
                            first_token = round((time.perf_counter() - t0) * 1000, 1)
                        out.append(delta)
                except Exception:
                    continue
    return {"text": "".join(out).strip(), "llm_first_token_ms": first_token,
            "llm_total_ms": round((time.perf_counter() - t0) * 1000, 1), "phase": phase}'''

new_call = '''    async def _stream(base, model):
        t0 = time.perf_counter()
        first_token = None
        out = []
        async with httpx.AsyncClient(timeout=60) as c:
            async with c.stream("POST", f"{base}/chat/completions",
                                json={"model": model, "messages": msgs,
                                      "max_tokens": 200, "temperature": 0.4, "stream": True}) as r:
                r.raise_for_status()
                async for line in r.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    d = line[5:].strip()
                    if d == "[DONE]":
                        break
                    try:
                        delta = json.loads(d)["choices"][0].get("delta", {}).get("content")
                        if delta:
                            if first_token is None:
                                first_token = round((time.perf_counter() - t0) * 1000, 1)
                            out.append(delta)
                    except Exception:
                        continue
        return "".join(out).strip(), first_token, round((time.perf_counter() - t0) * 1000, 1)

    async def _plain(base, model):
        t0 = time.perf_counter()
        async with httpx.AsyncClient(timeout=60) as c:
            r = await c.post(f"{base}/chat/completions",
                             json={"model": model, "messages": msgs,
                                   "max_tokens": 200, "temperature": 0.4})
            r.raise_for_status()
            d = r.json()
        txt = d["choices"][0]["message"].get("content", "").strip()
        if "</think>" in txt:
            txt = txt.split("</think>")[-1].strip()
        return txt, round((time.perf_counter() - t0) * 1000, 1), round((time.perf_counter() - t0) * 1000, 1)

    errs = []
    txt, ft, total = "", None, None
    backend = "main"
    try:
        txt, ft, total = await _stream(LLM_MAIN_BASE, LLM_MAIN_MODEL)
    except Exception as e:
        errs.append(f"main: {type(e).__name__} {str(e)[:60]}")
    if not txt:
        backend = "fallback"
        try:
            txt, ft, total = await _plain(LLM_FALLBACK_BASE, LLM_FALLBACK_MODEL)
        except Exception as e:
            errs.append(f"fallback: {type(e).__name__} {str(e)[:60]}")
    return {"text": txt, "llm_first_token_ms": ft, "llm_total_ms": total,
            "phase": phase, "llm_backend": backend, "llm_errors": errs}'''

assert old_call in s, "LLM call block not found"
s = s.replace(old_call, new_call)

# 3. health 暴露双端点
s = s.replace('return {"ok": True, "asr": asr_rec is not None, "tts": tts is not None, "llm_base": LLM_BASE}',
              'return {"ok": True, "asr": asr_rec is not None, "tts": tts is not None,\n'
              '            "llm_main": f"{LLM_MAIN_BASE} {LLM_MAIN_MODEL}",\n'
              '            "llm_fallback": f"{LLM_FALLBACK_BASE} {LLM_FALLBACK_MODEL}"}')

open(P, "w", encoding="utf-8").write(s)
print("patched OK")
