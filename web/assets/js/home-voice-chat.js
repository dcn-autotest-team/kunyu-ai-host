/* Private homepage conversation. No show, host, meeting or audience-output commands. */
(() => {
  'use strict';
  const entry = document.getElementById('homeVoiceStart'), dlg = document.getElementById('homeVoiceChat');
  if (!entry || !dlg) return;
  const status = dlg.querySelector('[role=status]'), log = dlg.querySelector('[role=log]');
  const retry = dlg.querySelector('[data-retry]'), home = entry.parentElement;
  const q = new URLSearchParams(location.search), localUrl = path => new URL(path, location.href);
  let session = null, viewer = false, granted = false, meetingRunning = false;
  function privatePage() {
    // 入口只看“是不是普通可交互页面”：投放/观众/全屏/大屏态排除；普通首页与舞台控制页都显示。
    // 2026-12-11 起不再用 show_control / granted / mediaAvailable 作为额外门槛。
    return !document.fullscreenElement && !viewer && !window.ShowAgent?.isDisplay?.()
      && !document.body.classList.contains('bigscreen-on') && q.get('program_output') !== '1'
      && q.get('role') !== 'display' && q.get('role') !== 'viewer' && q.get('viewer') !== '1';
  }
  function eligible() { return !document.hidden && privatePage() && !meetingRunning; }
  // 会议进行中首页不提供私有对话入口：事实源 /api/host/status.running。
  // 只在带会议阶段浮层的真实首页/舞台页轮询；抽出的纯对话页没有会议上下文，
  // 不向 host/show 发请求，避免把私有对话页接进控制面。
  let statusBusy = false;
  function meetingPage() { return Boolean(document.getElementById('meetingPhaseOverlay')); }
  async function refreshMeeting() {
    if (statusBusy || !meetingPage() || !privatePage()) return;
    statusBusy = true;
    try {
      const response = await fetch(localUrl('api/host/status'), {cache:'no-store', credentials:'same-origin',
        mode:'same-origin', redirect:'error'});
      if (!response.ok) return;
      const body = await response.json();
      const running = !!(body && body.data && body.data.running);
      if (running === meetingRunning) return;
      meetingRunning = running;
      sync();
    } catch (_) {
      // 状态不可达时保留上一次判断：会议中宁可晚一点恢复入口，也不误开麦克风。
    } finally { statusBusy = false; }
  }
  function pollMeeting() {
    if (!meetingPage()) return;
    refreshMeeting();
    setTimeout(pollMeeting, 4000);
  }
  function stop() {
    const s = session;
    if (!s) return;
    session = null;
    clearTimeout(s.timer);
    s.abort.abort();
    s.stream?.getTracks().forEach(t => t.stop());
    if (s.input) { s.input.port.onmessage = null; s.input.port.close(); s.input.disconnect(); }
    s.source?.disconnect();
    if (s.play) { s.play.onended = null; try { s.play.stop(); } catch (_) {} }
    if (s.ws) { s.ws.onclose = s.ws.onerror = s.ws.onmessage = null; s.ws.close(); }
    if (s.ctx && s.ctx.state !== 'closed') s.ctx.close().catch(() => {});
    s.history.length = 0;
  }
  function close() { stop(); log.replaceChildren(); if (dlg.open) dlg.close(); delete dlg.dataset.callPhase; }
  function sync() {
    const privateHere = privatePage();
    const allowed = privateHere && !meetingRunning;
    entry.hidden = !allowed || document.hidden;
    if (!allowed) { close(); return; }
    if (document.hidden) {
      // An Android permission sheet may briefly hide this document. Keep the dialog,
      // not a recording: after setup, backgrounding always releases the microphone.
      if (session && session.phase !== 'permission')
        fail(session, '对话已暂停，麦克风已关闭。返回后可重新开始。');
      return;
    }
    const overlay = document.getElementById('meetingPhaseOverlay');
    const place = overlay && !overlay.hidden ? overlay.querySelector('.meeting-phase-card') : home;
    if (place && entry.parentElement !== place) place.prepend(entry);
  }
  function fail(s, reason) {
    if (session !== s) return;
    stop();
    dlg.dataset.callPhase = 'error';
    status.textContent = reason;
    retry.hidden = false;
  }
  function phase(s, key, label, deadline = 0, timeoutText = '') {
    clearTimeout(s.timer); s.phase = key; dlg.dataset.callPhase = key; status.textContent = label;
    if (deadline) s.timer = setTimeout(() => fail(s, timeoutText), deadline);
  }
  function line(who, text) {
    const item = document.createElement('p'), speaker = document.createElement('b');
    speaker.textContent = who; item.append(speaker, document.createTextNode(text)); log.append(item);
    while (log.children.length > 16) log.firstChild.remove();
    log.scrollTop = log.scrollHeight;
  }
  function listen(s) {
    s.pre = []; s.frames = 0; s.quiet = 0; s.talking = false; s.pcm = null; s.pcmFill = 0;
    phase(s, 'listen', '正在听，请说话…');
  }
  // 公网入口要过 Apache/haproxy 的 WS 隧道：每 20ms 一个 128 采样的 256B 小帧会被拖成
  // “一直听着但没有任何转写”。这里攒够 800 采样（1600B / 50ms）再发，局域网与公网都不受影响。
  const PCM_FRAME = 800;
  function sendPcm(s, pcm, force) {
    if (!s.pcm) { s.pcm = new Int16Array(PCM_FRAME); s.pcmFill = 0; }
    let off = 0;
    while (off < pcm.length) {
      const take = Math.min(pcm.length - off, PCM_FRAME - s.pcmFill);
      s.pcm.set(pcm.subarray(off, off + take), s.pcmFill);
      s.pcmFill += take; off += take;
      if (s.pcmFill < PCM_FRAME) continue;
      if (s.ws.bufferedAmount > 256 * 1024) return false;
      s.ws.send(s.pcm); s.pcm = new Int16Array(PCM_FRAME); s.pcmFill = 0;
    }
    if (force && s.pcmFill) {
      s.ws.send(s.pcm.slice(0, s.pcmFill)); s.pcm = new Int16Array(PCM_FRAME); s.pcmFill = 0;
    }
    return true;
  }
  function frame(s, data) {
    if (s !== session || document.hidden || s.phase !== 'listen' || performance.now() < s.ignoreUntil) return;
    // The worklet runs at the explicitly requested ASR rate (16 kHz).
    const pcm = new Int16Array(data.length); let energy = 0;
    for (let i = 0; i < data.length; i++) {
      energy += data[i] * data[i]; pcm[i] = Math.round(Math.max(-1, Math.min(1, data[i])) * 32767);
    }
    const voiced = Math.sqrt(energy / data.length) > 0.012;
    if (!s.talking) {
      s.pre.push(pcm); if (s.pre.length > 4) s.pre.shift(); // keep first consonants
      if (!voiced) return;
      s.talking = true;
      s.ws.send(JSON.stringify({is_speaking:true, wav_name:'home-chat', mode:'2pass', itn:true}));
      s.pre.forEach(part => sendPcm(s, part)); s.pre.length = 0;
    } else {
      if (!sendPcm(s, pcm)) return fail(s, '语音连接过慢，麦克风已关闭。');
    }
    s.frames += data.length; s.quiet = voiced ? 0 : s.quiet + data.length;
    if (s.quiet >= 11200 || s.frames >= 16 * 16000) {
      phase(s, 'recognize', '正在识别…', 30000, '语音识别超时，麦克风已关闭。');
      sendPcm(s, new Int16Array(0), true);
      s.ws.send(JSON.stringify({is_speaking:false}));
    }
  }
  async function post(s, path, body) {
    const headers = {'Content-Type':'application/json'};
    if (path.startsWith('api/home-chat/')) {
      headers['X-Kunyu-Voice-Chat'] = '1';
      const token = window.KunyuControlToken?.get?.(); if (token) headers['X-Control-Token'] = token;
    }
    const response = await fetch(localUrl(path), {method:body === undefined ? 'GET' : 'POST', mode:'same-origin', credentials:'same-origin',
      redirect:'error', cache:'no-store', headers, signal:s.abort.signal, body:JSON.stringify(body)});
    if (!response.ok) {
      const errors = {401:'请先配置本机的控制令牌。',403:'管理员尚未为这台设备开放语音对话。',429:'对话服务正忙，请稍后再试。'};
      throw Error(errors[response.status] || (path.endsWith('turn') ? '对话模型暂时没有回应。' : '语音播放服务暂不可用。'));
    }
    return response;
  }
  async function answer(s, transcript) {
    if (!transcript) return listen(s);
    const user = {role:'user',content:transcript.slice(0,1000)};
    line('你', user.content);
    phase(s, 'think', 'AI 正在想…', 35000, '对话模型超时，麦克风已关闭。');
    const history = [...s.history.slice(-6), user];
    const {text} = await (await post(s, 'api/home-chat/turn', {messages:history})).json();
    if (session !== s) return;
    if (typeof text !== 'string' || !text.trim()) throw Error('没有收到有效回复。');
    line('鲲语', text); s.history = [...history,{role:'assistant', content:text}];
    phase(s, 'prepare', '正在准备语音…', 30000, '语音播放超时，麦克风已关闭。');
    const wav = await (await post(s, 'api/tts/preview', {text})).arrayBuffer();
    if (session !== s) return;
    const audio = await s.ctx.decodeAudioData(wav); if (session !== s) return;
    const out = s.ctx.createBufferSource(); s.play = out; out.buffer = audio; out.connect(s.ctx.destination);
    phase(s, 'reply', '鲲语正在回答…', (audio.duration + 5) * 1000, '音频未能播放，麦克风已关闭。');
    out.onended = () => {
      out.disconnect(); if (session !== s) return;
      s.play = null; s.ignoreUntil = performance.now() + 320; listen(s);
    };
    out.start();
  }
  function returnedFromPrompt(s) {
    // A grant may arrive just before the OS returns focus. Never park a live track
    // behind the sheet. Only reacquire automatically on an immediate foreground return.
    return new Promise(resolve => {
      const deadline = Date.now() + 2500;
      const finish = ok => {
        clearTimeout(timer);
        document.removeEventListener('visibilitychange', changed);
        s.abort.signal.removeEventListener('abort', aborted);
        resolve(ok);
      };
      const changed = () => { if (!document.hidden) finish(eligible() && Date.now() <= deadline); };
      const aborted = () => finish(false);
      const timer = setTimeout(aborted, 2500);
      document.addEventListener('visibilitychange', changed);
      s.abort.signal.addEventListener('abort', aborted, {once:true});
      if (s.abort.signal.aborted) aborted(); else changed();
    });
  }
  async function start() {
    if (session || !eligible()) return;
    retry.hidden = true; log.replaceChildren(); log.closest('details')?.removeAttribute('open');
    if (!dlg.open) dlg.showModal();
    const s = {abort:new AbortController(),history:[],ignoreUntil:0}; session = s;
    phase(s, 'start', '请允许使用麦克风…', 30000, '未能开启麦克风，请检查授权后重试。');
    try {
      if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia || !window.AudioWorkletNode)
        throw Error('请使用支持麦克风的浏览器，通过 HTTPS 打开。');
      s.ctx = new AudioContext({sampleRate:16000});
      const unlocked = s.ctx.resume(); unlocked.catch(() => {});
      phase(s, 'access', '正在确认对话权限…', 8000, '无法连接对话服务。');
      await post(s, 'api/home-chat/access');
      if (session !== s) return;
      if (!eligible()) { sync(); return; }
      phase(s, 'permission', '请允许使用麦克风…', 30000, '未能开启麦克风，请检查授权后重试。');
      const requestMic = () => navigator.mediaDevices.getUserMedia({video:false,audio:{channelCount:1,echoCancellation:true,noiseSuppression:true}});
      let stream = await requestMic();
      if (session === s && privatePage() && document.hidden) {
        stream.getTracks().forEach(t => t.stop());
        if (!await returnedFromPrompt(s) || session !== s || !eligible())
          return fail(s, '麦克风已关闭。返回后可重新开始。');
        stream = await requestMic();
      }
      if (session !== s || !eligible()) {
        stream.getTracks().forEach(t => t.stop());
        if (session === s) {
          if (!privatePage()) close(); else fail(s, '麦克风已关闭。返回后可重新开始。');
        }
        return;
      }
      s.stream = stream; stream.getAudioTracks().forEach(t => t.onended = () => fail(s,'麦克风已断开。'));
      phase(s, 'audio', '正在开启语音…', 10000, '音频未能启动。请点「重新开始」再试。');
      if (s.ctx.state === 'running') await unlocked; else await s.ctx.resume();
      if (session !== s) return;
      if (s.ctx.state !== 'running') throw Error('音频未能启动。请点「重新开始」再试。');
      await s.ctx.audioWorklet.addModule(localUrl('assets/js/home-voice-input.js'));
      if (session !== s) return;
      s.source = s.ctx.createMediaStreamSource(stream);
      s.input = new AudioWorkletNode(s.ctx, 'home-voice-input');
      s.source.connect(s.input); const sink = s.ctx.createGain(); sink.gain.value = 0;
      s.input.connect(sink).connect(s.ctx.destination);
      s.input.port.onmessage = event => {try {frame(s,event.data);} catch (_) {fail(s,'语音连接已断开。');}};
      const url = localUrl('api/asr'); url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
      const ws = new WebSocket(url); s.ws = ws;
      phase(s, 'connect', '正在连接语音识别…', 10000, '语音识别未连接，麦克风已关闭。');
      ws.onopen = () => { if (s === session) listen(s); };
      ws.onerror = ws.onclose = () => fail(s,'语音识别连接已断开。');
      ws.onmessage = async event => {
        if (s !== session || s.phase !== 'recognize') return;
        try {
          const value = JSON.parse(event.data); if (!value.is_final) return;
          if (value.error) throw Error('没有成功识别这段语音。');
          await answer(s, String(value.text || '').trim());
        } catch (e) { fail(s, e.message || '这一轮对话未能完成。'); }
      };
    } catch (e) {
      const errors = {NotAllowedError:'未获得麦克风权限，可在地址栏允许后重试。',NotFoundError:'未找到麦克风。',NotReadableError:'麦克风正被占用。'};
      fail(s, errors[e.name] || (e.name === 'Error' ? e.message : '未能开启语音对话。'));
    }
  }
  entry.addEventListener('click', start); retry.addEventListener('click', start);
  dlg.querySelector('[data-stop]').addEventListener('click', close);
  dlg.addEventListener('cancel', close); dlg.addEventListener('close', () => {if (!dlg.open) stop();});
  window.addEventListener('pagehide', close);
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) refreshMeeting();
    sync();
  });
  document.addEventListener('fullscreenchange', sync);
  window.addEventListener('kunyu-stage-media-standby', () => { viewer = true; granted = false; sync(); });
  window.addEventListener('kunyu-stage-media-granted', () => { viewer = false; granted = true; refreshMeeting(); sync(); });
  const observer = new MutationObserver(sync);
  observer.observe(document.body, {attributes:true,attributeFilter:['class']});
  const overlay = document.getElementById('meetingPhaseOverlay');
  if (overlay) observer.observe(overlay, {attributes:true,attributeFilter:['hidden']});
  sync();
  pollMeeting();
})();
