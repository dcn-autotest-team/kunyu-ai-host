"""修三处：
① host-svc ASR 默认改回 SenseVoice（whisper 中文输出繁体、且慢 15 倍）
② SenseVoice 强制 zh（抗噪实测 +6–11 点）
③ 加繁→简归一化（whisper 备用时也不出繁体）
④ 顺手修 18800 的 import os（上次改动漏了，导致新进程起不来）
"""
import re

APP = "/root/host-svc/app.py"
ASRS = "/root/asr-service/server.py"

a = open(APP, encoding="utf-8").read()

# ① 默认后端改回 sensevoice
if 'os.environ.get("HOST_ASR", "whisper")' in a:
    a = a.replace('os.environ.get("HOST_ASR", "whisper")',
                  'os.environ.get("HOST_ASR", "sensevoice")', 1)
    print("① ASR 默认后端 → sensevoice")
else:
    print("① 已是 sensevoice 或未找到")

# ② SenseVoice 强制 zh
old = 'num_threads=4, use_itn=True, language="auto")'
if old in a:
    a = a.replace(old, 'num_threads=4, use_itn=True, language=ASR_LANG)', 1)
    print("② SenseVoice 强制 ASR_LANG")
else:
    print("② 已是强制语言或未找到")

# ③ 繁→简（在 /api/asr 返回前处理）
if "def to_simplified" not in a:
    helper = '''_t2s = None


def to_simplified(t: str) -> str:
    """繁体→简体（whisper 中文常出繁体；SenseVoice 一般不需）"""
    global _t2s
    if not t:
        return t
    if _t2s is None:
        try:
            import opencc
            _t2s = opencc.OpenCC("t2s")
        except Exception:
            _t2s = False
    if _t2s:
        try:
            return _t2s.convert(t)
        except Exception:
            return t
    return t


@app.post("/api/asr")'''
    a = a.replace('@app.post("/api/asr")', helper, 1)
    print("③ 已加 to_simplified")

if 'return {"text": st.result.text, "audio_sec": dur' in a:
    a = a.replace('return {"text": st.result.text, "audio_sec": dur',
                  'return {"text": to_simplified(st.result.text), "audio_sec": dur', 1)
    print("③ /api/asr 返回已过繁→简")
else:
    print("!! /api/asr 返回锚点未匹配")

open(APP, "w", encoding="utf-8").write(a)

# ④ 18800 补 import os
b = open(ASRS, encoding="utf-8").read()
if "import os" not in b.split("import numpy")[0]:
    b = b.replace("import io\n", "import io\nimport os\n", 1)
    print("④ asr-service 已补 import os")
else:
    print("④ asr-service 已有 import os")

open(ASRS, "w", encoding="utf-8").write(b)
print("完成")
