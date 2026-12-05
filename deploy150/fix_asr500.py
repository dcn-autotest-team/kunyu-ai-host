"""修 ASR 500：三处
① 后端 to_16k_mono 加容错（blob 太短 / ffmpeg 失败 → 400 而非 500）
② 后端 /api/asr 包 try/except，返回结构化 JSON error
③ 前端：blob 太小先拦；fetch 非 JSON 不崩在 JSON.parse
另：host-svc 自己的 asr_rec 也强制 zh（此前是 auto）
"""
import re

APP = "/root/host-svc/app.py"
HTML = "/root/host-svc/static/index.html"

a = open(APP, encoding="utf-8").read()

# ① host-svc 的 asr_rec 强制语言
if 'ASR_LANG' not in a:
    a = a.replace(
        'ASR_DIR = ',
        'ASR_LANG = os.environ.get("ASR_LANG", "zh")\nASR_DIR = ', 1)
    a = a.replace(
        'num_threads=4, use_itn=True, language="auto")',
        'num_threads=4, use_itn=True, language=ASR_LANG)', 1)
    print("① asr_rec 已强制 zh")

# ② to_16k_mono 容错
old_fn = '''def to_16k_mono(raw: bytes):
    """任何格式 → 16k 单声道 float32（用 ffmpeg，避免引入 librosa）"""
    with tempfile.NamedTemporaryFile(suffix=".bin", delete=False) as f:
        f.write(raw)
        src = f.name
    dst = src + ".wav"
    try:
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", src,
                        "-ar", "16000", "-ac", "1", "-f", "wav", dst],
                       check=True, timeout=30)
        y, sr = sf.read(dst, dtype="float32")
        return y, sr
    finally:
        for p in (src, dst):
            try:
                os.unlink(p)'''

new_fn = '''def to_16k_mono(raw: bytes):
    """任何格式 → 16k 单声道 float32。
    失败一律抛 ValueError（由调用方转成 400），不再 500。
    """
    if not raw or len(raw) < 2000:
        raise ValueError(f"音频太短（{len(raw)} 字节），请按住 1 秒以上再说")

    # 先试直接当 wav/flac 解码（省一次 ffmpeg）
    try:
        y, sr = sf.read(io.BytesIO(raw), dtype="float32")
        if y.ndim > 1:
            y = y.mean(axis=1)
        if sr != 16000:
            import librosa
            y = librosa.resample(y, orig_sr=sr, target_sr=16000)
            sr = 16000
        if len(y) > sr * 0.1:
            return y, sr
    except Exception:
        pass

    with tempfile.NamedTemporaryFile(suffix=".bin", delete=False) as f:
        f.write(raw)
        src = f.name
    dst = src + ".wav"
    try:
        r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", src,
                            "-ar", "16000", "-ac", "1", "-f", "wav", dst],
                           capture_output=True, timeout=30)
        if r.returncode != 0:
            msg = (r.stderr or b"").decode("utf-8", "ignore")[:200]
            raise ValueError(f"音频解码失败（浏览器录音格式可能未写完）：{msg or 'ffmpeg 无输出'}")
        y, sr = sf.read(dst, dtype="float32")
        if y.ndim > 1:
            y = y.mean(axis=1)
        if len(y) < sr * 0.1:
            raise ValueError(f"音频只有 {len(y)/sr:.2f} 秒，太短")
        return y, sr
    finally:
        for p in (src, dst):
            try:
                os.unlink(p)
            except Exception:
                pass'''

if old_fn in a:
    a = a.replace(old_fn, new_fn, 1)
    print("② to_16k_mono 已加容错")
else:
    print("!! to_16k_mono 锚点未匹配")

# ③ /api/asr 包 try/except
old_ep = '''@app.post("/api/asr")
async def api_asr(file: UploadFile = File(...)):
    t0 = time.perf_counter()
    raw = await file.read()
    y, sr = to_16k_mono(raw)
    dur = round(len(y) / sr, 2)
    st = asr_rec.create_stream()
    st.accept_waveform(sr, y)
    asr_rec.decode_stream(st)
    ms = round((time.perf_counter() - t0) * 1000, 1)
    return {"text": st.result.text, "audio_sec": dur, "asr_ms": ms,
            "rtf": round(ms / 1000 / dur, 4) if dur else None}'''

new_ep = '''@app.post("/api/asr")
async def api_asr(file: UploadFile = File(...)):
    t0 = time.perf_counter()
    raw = await file.read()
    try:
        y, sr = to_16k_mono(raw)
    except ValueError as e:
        return JSONResponse({"error": str(e), "bytes": len(raw)}, status_code=400)
    except Exception as e:
        return JSONResponse({"error": f"音频处理异常：{type(e).__name__}: {e}"}, status_code=400)
    dur = round(len(y) / sr, 2)
    try:
        st = asr_rec.create_stream()
        st.accept_waveform(sr, y)
        asr_rec.decode_stream(st)
    except Exception as e:
        return JSONResponse({"error": f"识别失败：{type(e).__name__}: {e}"}, status_code=500)
    ms = round((time.perf_counter() - t0) * 1000, 1)
    return {"text": st.result.text, "audio_sec": dur, "asr_ms": ms,
            "rtf": round(ms / 1000 / dur, 4) if dur else None}'''

if old_ep in a:
    a = a.replace(old_ep, new_ep, 1)
    print("③ /api/asr 已包 try/except")
else:
    print("!! /api/asr 锚点未匹配")

open(APP, "w", encoding="utf-8").write(a)

# ④ 前端容错
s = open(HTML, encoding="utf-8").read()

old_rec = '''    const blob = new Blob(chunks, {type:"audio/webm"});
    const f = new FormData(); f.append("file", blob, "in.webm");
    try {
      const r = await fetch(AV + "/api/asr", {method:"POST", body:f});
      const j = await r.json();
      $("m-asr").textContent = j.asr_ms + " ms";'''

new_rec = '''    const blob = new Blob(chunks, {type:"audio/webm"});
    if (blob.size < 4000) {
      $("status").textContent = "没录到声音（" + blob.size + " 字节），请按住 1 秒以上再说";
      return;
    }
    const f = new FormData(); f.append("file", blob, "in.webm");
    try {
      const r = await fetch(AV + "/api/asr", {method:"POST", body:f});
      const txt = await r.text();
      let j;
      try { j = JSON.parse(txt); }
      catch { throw new Error("服务端返回非 JSON（" + r.status + "）：" + txt.slice(0, 100)); }
      if (!r.ok || j.error) throw new Error(j.error || ("HTTP " + r.status));
      if (!j.text) throw new Error("没听清，请再说一遍");
      $("m-asr").textContent = j.asr_ms + " ms";'''

if old_rec in s:
    s = s.replace(old_rec, new_rec, 1)
    print("④ 前端录音已加容错")
else:
    print("!! 前端录音锚点未匹配")

# ⑤ 前端「让它说」也加容错
old_say = '''    const r = await fetch(AV + "/api/host", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({text, phase, context: PHASE_CTX})
    });
    const j = await r.json();
    if (!j.text) { $("status").textContent = "模型没返回内容"; return; }'''

new_say = '''    const r = await fetch(AV + "/api/host", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({text, phase, context: PHASE_CTX})
    });
    const rt = await r.text();
    let j;
    try { j = JSON.parse(rt); }
    catch { throw new Error("服务端返回非 JSON（" + r.status + "）：" + rt.slice(0, 100)); }
    if (!j.text) { $("status").textContent = "模型没返回内容"; return; }'''

if old_say in s:
    s = s.replace(old_say, new_say, 1)
    print("⑤ 前端「让它说」已加容错")
else:
    print("!! 「让它说」锚点未匹配")

open(HTML, "w", encoding="utf-8").write(s)
print("完成")
