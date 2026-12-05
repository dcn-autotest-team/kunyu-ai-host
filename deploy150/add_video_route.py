"""把 LAM 真人视频接进 host-svc：
新增 /api/say_video：文本 → LLM + TTS + LAM → 一次返回 mp4
前端优先用它（真人脸），失败回落 SVG 口型
"""
APP = "/root/host-svc/app.py"

a = open(APP, encoding="utf-8").read()

if "/api/say_video" in a:
    print("已存在 /api/say_video")
    raise SystemExit(0)

# 1) 顶部 import LAM
if "from lam_api import make_avatar_video" not in a:
    a = a.replace("import sherpa_onnx\n", "import sherpa_onnx\n", 1)
    # 在 tts 初始化函数后插入 import（放到文件级更稳）
    a = a.replace(
        "app = FastAPI(title=\"Meeting Host Digital Human\")",
        "try:\n    from lam_api import make_avatar_video\n    HAS_LAM = True\nexcept Exception:\n    HAS_LAM = False\n\n\napp = FastAPI(title=\"Meeting Host Digital Human\")",
        1)
    print("已加 LAM import")

# 2) 新增 /api/say_video 路由（放在 /api/tts 之前）
route = '''@app.post("/api/say_video")
async def api_say_video(payload: dict):
    """文本 → 主持词 → TTS → LAM 真人视频（mp4）
    失败时返回 JSON error，前端回落 SVG
    """
    if not HAS_LAM:
        return JSONResponse({"error": "LAM 未安装"}, status_code=503)

    raw_text = (payload.get("text") or "").strip()
    if not raw_text:
        return JSONResponse({"error": "empty text"}, status_code=400)

    # 复用 /api/host 的主持生成
    host = api_host(payload)
    if isinstance(host, JSONResponse):
        return host
    text = host.get("text") or raw_text

    # 合成音频（复用正常化 + TTS）
    norm = norm_text(text)
    try:
        audio = tts.generate(norm, sid=0, speed=float(payload.get("speed", 1.0)))
    except Exception as e:
        return JSONResponse({"error": f"TTS 失败：{e}"}, status_code=500)

    buf = io.BytesIO()
    sf.write(buf, audio.samples, audio.sample_rate, format="WAV")
    wav = buf.getvalue()

    try:
        mp4, stat = make_avatar_video(wav)
    except Exception as e:
        return JSONResponse({"error": f"LAM 渲染失败：{type(e).__name__}: {e}"}, status_code=500)

    return Response(content=mp4, media_type="video/mp4", headers={
        "X-Host-Text": text[:120],
        "X-LLM-First-Ms": str(host.get("llm_first_token_ms") or 0),
        "X-Avatar-Gen-Ms": str(stat["gen_ms"]),
        "X-Audio-Sec": str(stat["audio_sec"]),
        "X-Video-Frames": str(stat["frames"]),
    })


'''
anchor = '@app.post("/api/tts")'
if anchor in a:
    a = a.replace(anchor, route + anchor, 1)
    print("已加 /api/say_video")
else:
    print("!! 找不到 /api/tts 锚点")

open(APP, "w", encoding="utf-8").write(a)

import ast
ast.parse(open(APP, encoding="utf-8").read())
print("语法 OK")
