"""分句流式：首句生成完就返回，不等整段
后端：/api/say_parts（NDJSON 流，每行一个 mp4 的 base64）
前端：speakParts（流式读 + 顺序播放队列），失败自动回落 speakVideo → speak
旧接口 /api/say_video 完全不动，作为兜底
"""
import ast

APP = "/root/host-svc/app.py"
HTML = "/root/host-svc/static/index.html"

# ══════════════ 后端 ══════════════
a = open(APP, encoding="utf-8").read()

if "/api/say_parts" in a:
    print("后端已有 /api/say_parts，跳过")
else:
    route = '''def split_sentences(text: str, max_chars: int = 42) -> list[str]:
    """按标点切句，合并过短片段，保证每段 <= max_chars"""
    import re as _re
    raw = _re.split(r"[。！？；\\n]+", text)
    out, buf = [], ""
    for seg in raw:
        seg = seg.strip(" ，,、").strip()
        if not seg:
            continue
        if len(buf) + len(seg) <= max_chars and buf:
            buf = buf + "，" + seg
        elif len(seg) <= max_chars:
            if buf:
                out.append(buf)
            buf = seg
        else:
            # 单句过长：按逗号再切
            for sub in _re.split(r"[，,]", seg):
                sub = sub.strip()
                if not sub:
                    continue
                if len(buf) + len(sub) <= max_chars and buf:
                    buf = buf + "，" + sub
                else:
                    if buf:
                        out.append(buf)
                    buf = sub
    if buf:
        out.append(buf)
    return out or [text[:max_chars]]


@app.post("/api/say_parts")
async def api_say_parts(payload: dict):
    """流式：每生成一句就推一个 mp4（NDJSON，一行一个）
    首句延迟 ≈ LLM + TTS + 视频(短句) ≈ 1.2s，不等整段
    """
    if not HAS_LAM:
        return JSONResponse({"error": "LAM 未安装"}, status_code=503)

    t_start = time.perf_counter()

    # 1) 主持词（复用 /api/host）
    host = await api_host(payload)
    if isinstance(host, JSONResponse):
        return host
    text = (host.get("text") or payload.get("text") or "").strip()
    if not text:
        return JSONResponse({"error": "empty text"}, status_code=400)

    parts = split_sentences(text)
    llm_ms = host.get("llm_first_token_ms") or 0

    async def gen():
        import asyncio as _aio
        head = {"type": "meta", "text": text, "parts": len(parts),
                "llm_first_ms": llm_ms,
                "backend": host.get("llm_backend")}
        yield (json.dumps(head, ensure_ascii=False) + "\\n").encode("utf-8")

        for i, seg in enumerate(parts):
            t0 = time.perf_counter()
            try:
                # TTS
                norm = norm_text(seg)
                audio = tts.generate(norm, sid=0, speed=float(payload.get("speed", 1.0)))
                buf = io.BytesIO()
                sf.write(buf, audio.samples, audio.sample_rate, format="WAV")
                wav = buf.getvalue()
                # 视频（CPU 密集，丢线程池，避免阻塞事件循环）
                mp4, stat = await _aio.to_thread(make_avatar_video, wav)
            except Exception as e:
                yield (json.dumps({"type": "error", "index": i,
                                   "error": f"{type(e).__name__}: {e}"},
                                  ensure_ascii=False) + "\\n").encode("utf-8")
                continue

            item = {
                "type": "part",
                "index": i,
                "text": seg,
                "audio_sec": stat["audio_sec"],
                "gen_ms": round((time.perf_counter() - t0) * 1000, 1),
                "since_start_ms": round((time.perf_counter() - t_start) * 1000, 1),
                "mp4_b64": __import__("base64").b64encode(mp4).decode("ascii"),
            }
            yield (json.dumps(item, ensure_ascii=False) + "\\n").encode("utf-8")

        yield (json.dumps({"type": "done",
                           "total_ms": round((time.perf_counter() - t_start) * 1000, 1)},
                          ensure_ascii=False) + "\\n").encode("utf-8")
        await _aio.sleep(0.1)

    return StreamingResponse(gen(), media_type="application/x-ndjson",
                             headers={"X-Text-B64": __import__("base64")
                                      .b64encode(text[:200].encode()).decode("ascii"),
                                      "Cache-Control": "no-store"})


@app.post("/api/say_video")'''
    anchor = '@app.post("/api/say_video")'
    assert anchor in a, "找不到 /api/say_video 锚点"
    a = a.replace(anchor, route, 1)
    print("后端：已加 /api/say_parts（NDJSON 流式）")

open(APP, "w", encoding="utf-8").write(a)
ast.parse(open(APP, encoding="utf-8").read())
print("后端语法 OK")


# ══════════════ 前端 ══════════════
s = open(HTML, encoding="utf-8").read()

if "speakParts" in s:
    print("前端已有 speakParts，跳过")
else:
    func = '''
// ---------- 分句流式：首句先播，后台继续生成 ----------
let playQueue = [], playing = false, curAudio = null;

async function playNext() {
  if (playing || playQueue.length === 0) return;
  playing = true;
  const item = playQueue.shift();
  const vid = $("vid"), svg = $("avatar");
  try {
    if (vid._url) URL.revokeObjectURL(vid._url);
    vid._url = URL.createObjectURL(item.blob);
    vid.src = vid._url;
    vid.style.display = "block";
    svg.style.visibility = "hidden";
    $("said").textContent = item.text;
    await new Promise((res) => {
      vid.onended = () => res();
      vid.play().catch(() => res());
    });
  } catch (e) {
    console.warn("play fail", e);
  }
  playing = false;
  if (playQueue.length === 0) {
    vid.style.display = "none";
    svg.style.visibility = "visible";
  } else {
    playNext();
  }
}

async function speakParts(text, llmMs) {
  const t0 = performance.now();
  playQueue = []; playing = false;
  let firstAt = null, nParts = 0;
  try {
    const r = await fetch(AV + "/api/say_parts", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({text, phase, context: PHASE_CTX, history: chatHistory.slice(-8)})
    });
    if (!r.ok || !r.body) throw new Error("HTTP " + r.status);

    const reader = r.body.getReader();
    const dec = new TextDecoder();
    let buf = "", totalText = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      const lines = buf.split("\\n");
      buf = lines.pop();
      for (const line of lines) {
        if (!line.trim()) continue;
        let m;
        try { m = JSON.parse(line); } catch { continue; }

        if (m.type === "meta") {
          totalText = m.text;
          chatHistory.push({role: "user", content: text});
          chatHistory.push({role: "assistant", content: m.text});
          if (chatHistory.length > 8) chatHistory = chatHistory.slice(-8);
          $("m-llm").textContent = (m.llm_first_ms || 0) + " ms";
          $("status").textContent = "首句生成中…";
        } else if (m.type === "part" && m.mp4_b64) {
          nParts++;
          const bytes = Uint8Array.from(atob(m.mp4_b64), c => c.charCodeAt(0));
          const blob = new Blob([bytes], {type: "video/mp4"});
          if (firstAt === null) {
            firstAt = performance.now() - t0;
            $("m-total").textContent = Math.round(firstAt) + " ms";
            $("status").textContent = "说完了（分句流式）";
          }
          playQueue.push({blob, text: m.text, gen_ms: m.gen_ms});
          if (!playing) playNext();
          $("m-tts").textContent = (m.gen_ms || 0) + " ms";
          $("m-dur").textContent = (m.audio_sec || 0) + " s";
        } else if (m.type === "done") {
          $("status").textContent = `说完了（${nParts} 句，首句 ${Math.round(firstAt || 0)} ms）`;
        } else if (m.type === "error") {
          console.warn("part error", m.error);
        }
      }
    }
    if (nParts === 0) throw new Error("没有可用片段");
  } catch (e) {
    $("status").textContent = "分句失败，回落整段：" + e.message;
    await speakVideo(text, llmMs);
  }
}

'''
    anchor = "async function speakVideo("
    assert anchor in s, "找不到 speakVideo 定义"
    s = s.replace(anchor, func + anchor, 1)
    print("前端：已加 speakParts + 播放队列")

    # 调用点改：优先 speakParts
    old_call = '    $("status").textContent = "生成数字人视频…";\n    await speakVideo(j.text, j.llm_first_token_ms);'
    new_call = '    $("status").textContent = "生成数字人视频…";\n    await speakParts(j.text, j.llm_first_token_ms);'
    if old_call in s:
        s = s.replace(old_call, new_call, 1)
        print("前端：调用点已切到 speakParts")
    else:
        print("!! 调用点锚点未匹配")

open(HTML, "w", encoding="utf-8").write(s)
print("完成")
