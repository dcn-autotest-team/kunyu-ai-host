"""加多轮对话记忆：
① 后端 /api/host 接收 history（最近若干轮），拼进 messages
② 前端维护 chatHistory，每次带上
③ 前端加一个「对话记录」折叠区，方便演示时看到上下文
"""
import re

APP = "/root/host-svc/app.py"
HTML = "/root/host-svc/static/index.html"

# ── ① 后端 ──
a = open(APP, encoding="utf-8").read()

if "history" in a and "chat_history" not in a:
    print("后端已支持 history，跳过")
else:
    old = '''    ctx = payload.get("context") or ""
    msgs = [{"role": "system", "content": HOST_SYSTEM},
            {"role": "system", "content": f"当前环节：{PHASE_DESC.get(phase, phase)}。{ctx}"}]'''
    new = '''    ctx = payload.get("context") or ""
    msgs = [{"role": "system", "content": HOST_SYSTEM},
            {"role": "system", "content": f"当前环节：{PHASE_DESC.get(phase, phase)}。{ctx}"}]

    # 多轮记忆：历史上最近 N 轮（前端传来，形如 [{role, content}]）
    hist = payload.get("history") or []
    if isinstance(hist, list):
        for h in hist[-10:]:
            if not isinstance(h, dict):
                continue
            role = h.get("role")
            content = (h.get("content") or "").strip()
            if role in ("user", "assistant") and content:
                msgs.append({"role": role, "content": content[:400]})'''
    if old in a:
        a = a.replace(old, new, 1)
        print("① 后端已加 history 拼接")
    else:
        print("!! 后端锚点未匹配")

open(APP, "w", encoding="utf-8").write(a)

# ── ② 前端 ──
s = open(HTML, encoding="utf-8").read()

if "chatHistory" in s:
    print("前端已有 chatHistory，跳过")
else:
    # 2a. 声明变量
    s = s.replace('let lastAuto = null;',
                  'let lastAuto = null;\nlet chatHistory = [];   // 多轮记忆，最近 8 条', 1)

    # 2b. ensure: 让它说 -> 带 history + 记录本轮
    old_say = '''    const r = await fetch(AV + "/api/host", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({text, phase, context: PHASE_CTX})
    });'''
    new_say = '''    const r = await fetch(AV + "/api/host", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({text, phase, context: PHASE_CTX, history: chatHistory.slice(-8)})
    });'''
    if old_say in s:
        s = s.replace(old_say, new_say, 1)
        print("② 前端让它说 已带 history")
    else:
        print("!! 让它说 锚点未匹配")

    # 2c. 记录：让它说的成功分支加 push
    old_after = '''    $("said").textContent = j.text;
    $("m-llm").textContent = j.llm_first_token_ms + " ms";'''
    new_after = '''    $("said").textContent = j.text;
    chatHistory.push({role: "user", content: text});
    chatHistory.push({role: "assistant", content: j.text});
    if (chatHistory.length > 8) chatHistory = chatHistory.slice(-8);
    $("m-llm").textContent = j.llm_first_token_ms + " ms";'''
    if old_after in s:
        s = s.replace(old_after, new_after, 1)
        print("② 前端让它说 已记录本轮")
    else:
        print("!! said 锚点未匹配")

open(HTML, "w", encoding="utf-8").write(s)
print("完成")
