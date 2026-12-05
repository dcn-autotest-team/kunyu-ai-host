"""1.7B vs 0.6B 主持质量对比（同一批 6 场景，量化：字面合规 + 延迟）"""
import json
import re
import subprocess
import sys
import time
import urllib.request

sys.path.insert(0, "/root/llm-local-svc")
from host_prompts import build_prompt

CASES = [
    ("open", "三个议题各二十分钟"),
    ("transition", "第一个议题讲完了"),
    ("timekeep", "还有五分钟"),
    ("timekeep", "超时了十分钟"),
    ("invite", "请张总发言"),
    ("summary", "讨论了预算和排期"),
    ("close", "三个议题都过完了"),
]

# 判断"是否合规"的硬规则（可机器判定）
def check(text, scene, context):
    issues = []
    if len(text) > 45:
        issues.append("too_long")
    if re.search(r"（|）|\*|【|】|解释|作为AI|无法", text):
        issues.append("meta_or_paren")
    if not text.strip():
        issues.append("empty")
    # 点名场景必须出现人名/称呼
    if scene == "invite" and not re.search(r"张总|您|发言人|下一位|同事", text):
        issues.append("no_addressee")
    # 控时场景必须出现时间词
    if scene == "timekeep" and not re.search(r"分钟|时间|超时|收尾", text):
        issues.append("no_time_word")
    # 开场场景必须出现议题/开始
    if scene == "open" and not re.search(r"议题|开始|议程", text):
        issues.append("no_topic_word")
    return issues


def call(port, model, prompt, timeout=120):
    body = {"model": model, "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 90, "temperature": 0.3}
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/chat/completions",
                                 data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode())
    txt = d["choices"][0]["message"].get("content", "").strip()
    if "</think>" in txt:
        txt = txt.split("</think>")[-1].strip()
    return txt, round((time.perf_counter() - t0) * 1000, 1)


def bench(port, model, tag):
    rows, lat = [], []
    for scene, ctx in CASES:
        p = build_prompt(scene, ctx)
        try:
            txt, ms = call(port, model, p, timeout=180)
        except Exception as e:
            txt, ms = f"ERR {type(e).__name__}", 0
        issues = check(txt, scene, ctx)
        rows.append({"scene": scene, "context": ctx, "reply": txt,
                     "len": len(txt), "issues": issues, "ms": ms})
        lat.append(ms)
        mark = "OK" if not issues else ",".join(issues)
        print(f"  [{ms:>6.0f}ms] {scene:11s} {ctx:16s} → {txt[:44]:46s} {mark}")
    ok = sum(1 for r in rows if not r["issues"])
    avg = round(sum(lat) / len(lat), 1) if lat else 0
    print(f"  === {tag}: 合规 {ok}/{len(rows)}  平均 {avg}ms ===\n")
    return {"tag": tag, "model": model, "rows": rows,
            "compliance": f"{ok}/{len(rows)}", "avg_ms": avg}


if __name__ == "__main__":
    which = sys.argv[1] if len(sys.argv) > 1 else "0.6b"
    if which == "0.6b":
        port, model = 18900, "Qwen3-0.6B"
    elif which == "1.7b":
        port, model = 18901, "Qwen3-1.7B"
    else:
        raise SystemExit("usage: compare.py 0.6b|1.7b")
    res = bench(port, model, which)
    with open(f"/root/llm-local-svc/bench_{which}.json", "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=2)
    print("saved", f"/root/llm-local-svc/bench_{which}.json")
