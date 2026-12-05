"""LLM 降级路由：优先 magpie（质量好，需隧道），断线自动切本地 18900
用法：作为模块被 host_service 调用，或独立测
"""
import json
import time
import urllib.request

CANDIDATES = [
    # (name, base_url, model, timeout)
    ("magpie", "http://172.17.0.1:3425/v1/chat/completions", "group/local", 30),
    ("local", "http://127.0.0.1:18900/v1/chat/completions", "Qwen3-0.6B", 40),
]


def _call(base, model, prompt, timeout, max_tokens):
    body = {"model": model, "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens, "temperature": 0.3}
    req = urllib.request.Request(base, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode())
    dt = round((time.perf_counter() - t0) * 1000, 1)
    txt = d["choices"][0]["message"].get("content", "").strip()
    if "</think>" in txt:
        txt = txt.split("</think>")[-1].strip()
    return txt, dt


def host_reply(prompt, max_tokens=100, prefer="magpie"):
    order = CANDIDATES if prefer == "magpie" else list(reversed(CANDIDATES))
    errs = []
    for name, base, model, timeout in order:
        try:
            txt, dt = _call(base, model, prompt, timeout, max_tokens)
            if not txt:
                errs.append(f"{name}: empty content")
                continue
            return {"ok": True, "backend": name, "model": model,
                    "latency_ms": dt, "text": txt, "fell_back": errs}
        except Exception as e:
            errs.append(f"{name}: {type(e).__name__} {str(e)[:80]}")
    return {"ok": False, "backend": None, "latency_ms": None, "text": "",
            "fell_back": errs}


if __name__ == "__main__":
    cases = ["会议开始，三个议题各二十分钟", "有人跑题了，讲到下午茶", "还有五分钟，需要收尾"]
    for c in cases:
        p = ("你是一场会议的主持人。只输出主持人要说的一句话（不超过40字），不要解释。\n"
             f"当前：{c}\n你说：")
        r = host_reply(p)
        print(f"[{r.get('backend')} {r.get('latency_ms')}ms] {c} → {r['text'][:60]}")
        if r["fell_back"]:
            print("   fallback log:", r["fell_back"])
