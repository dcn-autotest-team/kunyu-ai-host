"""前端接入 LAM 真人视频：优先播 mp4（有声音+嘴动），失败回落 SVG"""
HTML = "/root/host-svc/static/index.html"

s = open(HTML, encoding="utf-8").read()

if 'id="vid"' in s:
    print("已接入")
    raise SystemExit(0)

# ① 在 SVG 旁加 video 元素（同一容器，绝对定位覆盖）
old_svg = '<svg id="avatar" viewBox="0 0 300 300"'
new_block = '''<video id="vid" playsinline preload="auto"
           style="position:absolute;inset:0;width:100%;height:100%;object-fit:cover;
                  display:none;border-radius:14px"></video>
    <svg id="avatar" viewBox="0 0 300 300"'''
if old_svg in s:
    s = s.replace(old_svg, new_block, 1)
    print("① 已加 <video>")
else:
    print("!! 找不到 svg 锚点")

# ② speak() 改为优先走 /api/say_video
old_say = '''    $("status").textContent = "合成语音中…";
    await speak(j.text, {llm: j.llm_first_token_ms, asr: 0});'''

new_say = '''    $("status").textContent = "生成数字人视频…";
    await speakVideo(j.text, j.llm_first_token_ms);'''

if old_say in s:
    s = s.replace(old_say, new_say, 1)
    print("② 已切到 speakVideo")
else:
    print("!! 找不到 speak 调用点")

# ③ 新增 speakVideo 函数（放在 speak 之前）
func = '''
// ---------- 真人数字人：请求 mp4 播放 ----------
async function speakVideo(text, llmMs) {
  const t0 = performance.now();
  try {
    const r = await fetch(AV + "/api/say_video", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({text, phase, context: PHASE_CTX, history: chatHistory.slice(-8)})
    });
    if (!r.ok) throw new Error("HTTP " + r.status);
    const buf = await r.blob();
    if (buf.size < 5000) throw new Error("视频太小");

    const vid = $("vid"), svg = $("avatar");
    if (!vid._url) vid._url = null;
    if (vid._url) URL.revokeObjectURL(vid._url);
    vid._url = URL.createObjectURL(buf);
    vid.src = vid._url;
    vid.style.display = "block";
    svg.style.visibility = "hidden";

    const avMs = r.headers.get("X-Avatar-Gen-Ms") || "?";
    const audioSec = r.headers.get("X-Audio-Sec") || "?";
    $("m-tts").textContent = avMs + " ms";
    $("m-dur").textContent = audioSec + " s";
    $("m-total").textContent = Math.round(performance.now() - t0) + " ms";

    vid.onended = () => { vid.style.display = "none"; svg.style.visibility = "visible"; };
    await vid.play();
    $("m-llm").textContent = (llmMs || 0) + " ms";
    $("status").textContent = "说完了（真人视频）";
  } catch (e) {
    // 回落 SVG + 纯音频
    $("vid").style.display = "none";
    $("avatar").style.visibility = "visible";
    $("status").textContent = "视频不可用，回落卡通：" + e.message;
    await speak(text, {llm: llmMs, asr: 0});
  }
}

'''
anchor = "async function speak("
if anchor in s:
    s = s.replace(anchor, func + anchor, 1)
    print("③ 已加 speakVideo")
else:
    print("!! 找不到 speak 定义")

open(HTML, "w", encoding="utf-8").write(s)
print("完成")
