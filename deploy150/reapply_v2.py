"""精确重加两处（这次锚点用「if user:」行，缩进对齐函数体）
"""
APP = "/root/host-svc/app.py"
a = open(APP, encoding="utf-8").read()

# ═══ 1. 多轮记忆：插在 if user: 之前 ═══
if 'payload.get("history")' in a:
    print("记忆已存在")
else:
    anchor = "    if user:\n        msgs.append({\"role\": \"user\", \"content\": user})"
    if anchor not in a:
        print("!! 锚点未匹配，打印附近内容：")
        i = a.find("if user:")
        print(repr(a[max(0, i - 200):i + 200]))
    else:
        hist_block = (
            '    hist = payload.get("history") or []\n'
            '    if isinstance(hist, list):\n'
            '        for h in hist[-10:]:\n'
            '            if isinstance(h, dict):\n'
            '                r0 = h.get("role")\n'
            '                c0 = (h.get("content") or "").strip()\n'
            '                if r0 in ("user", "assistant") and c0:\n'
            '                    msgs.append({"role": r0, "content": c0[:400]})\n'
        )
        a = a.replace(anchor, hist_block + anchor, 1)
        print("记忆已插入（if user 之前）")

# ═══ 2. to_simplified ═══
if "to_simplified" not in a:
    route = '@app.post("/api/asr")'
    helper = (
        '_t2s = None\n\n\n'
        'def to_simplified(t: str) -> str:\n'
        '    global _t2s\n'
        '    if not t:\n'
        '        return t\n'
        '    if _t2s is None:\n'
        '        try:\n'
        '            import opencc\n'
        '            _t2s = opencc.OpenCC("t2s")\n'
        '        except Exception:\n'
        '            _t2s = False\n'
        '    if _t2s:\n'
        '        try:\n'
        '            return _t2s.convert(t)\n'
        '        except Exception:\n'
        '            return t\n'
        '    return t\n\n\n'
    )
    if route in a:
        a = a.replace(route, helper + route, 1)
        print("to_simplified 已插入")
    else:
        print("!! 找不到 /api/asr")

if 'to_simplified(st.result.text)' not in a and 'st.result.text' in a:
    a = a.replace('"text": st.result.text', '"text": to_simplified(st.result.text)')
    print("ASR 返回已过繁→简")

open(APP, "w", encoding="utf-8").write(a)

import ast
try:
    ast.parse(open(APP, encoding="utf-8").read())
    print("语法 OK")
except SyntaxError as e:
    print(f"!! 语法错误 line {e.lineno}: {e.text}")
    raise
print("完成")
