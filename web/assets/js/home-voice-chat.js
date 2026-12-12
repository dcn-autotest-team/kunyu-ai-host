/* Private homepage conversation. No show, host, meeting or audience-output commands. */
(() => {
  'use strict';
  const entry = document.getElementById('homeVoiceStart'), dlg = document.getElementById('homeVoiceChat');
  if (!entry || !dlg) return;
  const status = dlg.querySelector('[role=status]'), log = dlg.querySelector('[role=log]');
  const retry = dlg.querySelector('[data-retry]'), home = entry.parentElement;
  const interrupt = dlg.querySelector('[data-interrupt]');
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
    cancelAnswer(s);
    s.reference = null;
    if (interrupt) interrupt.hidden = true;
    wings(0);
    clearTimeout(s.timer);
    s.abort.abort();
    s.stream?.getTracks().forEach(t => t.stop());
    if (s.input) { s.input.port.onmessage = null; s.input.port.close(); s.input.disconnect(); }
    s.source?.disconnect();
    if (s.ws) { s.ws.onclose = s.ws.onerror = s.ws.onmessage = null; s.ws.close(); }
    if (s.ctx && s.ctx.state !== 'closed') s.ctx.close().catch(() => {});
    s.history.length = 0;
  }
  function close() { stop(); log.replaceChildren(); if (dlg.open) dlg.close(); delete dlg.dataset?.callPhase; }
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
    if (dlg.dataset) dlg.dataset.callPhase = 'error';
    status.textContent = reason;
    retry.hidden = false;
  }
  function phase(s, key, label, deadline = 0, timeoutText = '') {
    clearTimeout(s.timer); s.phase = key; status.textContent = label;
    if (dlg.dataset) dlg.dataset.callPhase = key;
    if (interrupt) interrupt.hidden = !s.turn;
    if (key !== 'reply') wings(0);
    if (deadline) s.timer = setTimeout(() => fail(s, timeoutText), deadline);
  }
  function line(who, text) {
    const item = document.createElement('p'), speaker = document.createElement('b');
    speaker.textContent = who; item.append(speaker, document.createTextNode(text)); log.append(item);
    while (log.children.length > 16) log.firstChild.remove();
    log.scrollTop = log.scrollHeight;
    return item.lastChild;
  }
  function listen(s) {
    s.interruptSamples = 0; s.pre = []; s.frames = 0; s.quiet = 0; s.talking = false; s.pcm = null; s.pcmFill = 0;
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
  // Use the actual buffer on the Web Audio clock, not the model's "reply ready"
  // signal, as the local speaker reference. Nothing here opens a second microphone.
  function speaker(s) {
    const ref = s.reference;
    if (!ref) return null;
    const end = Math.round((s.ctx.currentTime - ref.start) * ref.rate);
    if (end > ref.end + ref.rate * .32) {
      s.reference = null;
      return null;
    }
    return {samples:ref.samples, end:Math.min(ref.end, end), rate:ref.rate};
  }
  function level(samples, from = 0, to = samples.length) {
    let energy = 0;
    for (let i = from; i < to; i++) energy += samples[i] * samples[i];
    return Math.sqrt(energy / Math.max(1, to - from));
  }
  function wings(rms) {
    dlg.style?.setProperty('--voice-level', Math.min(1, rms * 8).toFixed(2));
  }
  // AEC is requested at capture. Suppress a strongly correlated residual copy
  // of our own sound across a short delay window as a second, local safeguard.
  // This is not acoustic source separation; a handset can still introduce echo.
  function playbackLeak(data, ref) {
    if (!ref || ref.rate !== 16000 || data.length < 128) return false;
    const stride = Math.max(1, Math.floor(data.length / 64));
    let x2 = 0;
    for (let i = 0; i < data.length; i += stride) x2 += data[i] * data[i];
    const from = Math.max(0, ref.end - data.length - 4800);
    for (let offset = ref.end - data.length; offset >= from; offset--) {
      let dot = 0, y2 = 0;
      for (let i = 0; i < data.length; i += stride) {
        const y = ref.samples[offset + i];
        y2 += y * y; dot += data[i] * y;
      }
      if (y2 > .0001 && dot * dot > .52 * x2 * y2) return true;
    }
    return false;
  }
  function cancelAnswer(s, continuing = false) {
    const turn = s.turn;
    if (!turn) return;
    s.turn = null;  // invalidate callbacks before stopping any audio or network I/O
    if (s.play) {
      const out = s.play;
      s.play = null; out.onended = null;
      if (s.reference) s.reference.end = speaker(s)?.end ?? 0;
      try { out.stop(); } catch (_) {}
      out.disconnect();
      turn.finish?.();
    }
    turn.abort.abort();
    if (continuing) {
      const marker = '（已打断）';
      if (turn.line) turn.line.appendData(marker);
      // Never teach the next turn that an unheard, queued sentence was spoken.
      s.history = [...turn.history, {role:'assistant', content:(turn.heard + marker).slice(0, 1000)}];
      listen(s);
    }
  }
  function frame(s, data) {
    if (s !== session || document.hidden || (!s.turn && s.phase !== 'listen')) return;
    if (!eligible()) return sync();
    const ref = speaker(s);
    const rms = level(data);
    const playbackRms = ref ? level(ref.samples, Math.max(0, ref.end - 1024), ref.end) : 0;
    if (s.play && ref) wings(playbackRms);
    else if (!s.turn) wings(rms);
    // Accumulate enough sustained speech to avoid stopping on a click, short
    // backchannel or a single noisy frame. Retain the onset, including consonants.
    const pcm = new Int16Array(data.length);
    for (let i = 0; i < data.length; i++)
      pcm[i] = Math.round(Math.max(-1, Math.min(1, data[i])) * 32767);
    // During an answer tolerate more residual noise as the local speaker gets louder.
    // Cap the threshold so clear nearby speech can still take over.
    const voiced = rms > (s.turn ? Math.min(.045, Math.max(.022, playbackRms * .30)) : .012);
    if (voiced && !s.talking && playbackLeak(data, ref)) {
      s.pre.length = 0; s.interruptSamples = 0;
      return;
    }
    if (s.turn) {
      s.pre.push(pcm); if (s.pre.length > 8) s.pre.shift();
      s.interruptSamples = voiced ? s.interruptSamples + pcm.length : 0;
      if (s.interruptSamples < 5120) return; // 320 ms at 16 kHz; the button remains immediate
      const onset = s.pre;
      cancelAnswer(s, true);
      s.pre = onset;
    } else if (!s.talking) {
      s.pre.push(pcm); if (s.pre.length > 4) s.pre.shift();
    }
    if (!s.talking) {
      if (!voiced) return;
      s.talking = true;
      s.ws.send(JSON.stringify({is_speaking:true, wav_name:'home-chat', mode:'2pass', itn:true}));
      for (const part of s.pre) {
        if (!sendPcm(s, part)) return fail(s, '语音连接过慢，麦克风已关闭。');
      }
      s.pre.length = 0;
    } else if (!sendPcm(s, pcm)) {
      return fail(s, '语音连接过慢，麦克风已关闭。');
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
    if (path === 'api/home-chat/turn') headers.Accept = 'text/event-stream';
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
  async function* sentences(response) {
    if (!/^text\/event-stream(?:;|$)/i.test(response.headers.get('Content-Type') || '')) {
      // Keep the old JSON service operational during a staggered rollout.
      const {text} = await response.json();
      yield text;
      return;
    }
    const reader = response.body.getReader();
    const utf8 = new TextDecoder();
    let pending = '', bytes = 0;
    try {
      while (true) {
        const {value, done} = await reader.read();
        if (done) throw Error('回答中途断开，请重试。');
        bytes += value.length;
        if (bytes > 65536) throw Error('回答内容过长，请重试。');
        pending += utf8.decode(value, {stream:true});
        const blocks = pending.split(/\r?\n\r?\n/);
        pending = blocks.pop();
        for (const block of blocks) {
          const event = /^event: *(\S+)/m.exec(block)?.[1];
          if (event === 'done') return;
          if (event === 'error') throw Error('对话模型暂时没有回应。');
          if (event !== 'sentence') continue; // ignore heartbeat comments
          const data = block.split(/\r?\n/).filter(x => x.startsWith('data:'))
            .map(x => x.slice(5)).join('\n');
          yield JSON.parse(data).text;
        }
      }
    } finally {
      reader.cancel().catch(() => {});
      reader.releaseLock();
    }
  }
  function playSentence(s, turn, audio, text) {
    const out = s.ctx.createBufferSource();
    out.buffer = audio; out.connect(s.ctx.destination);
    s.play = out;
    phase(s, 'reply', '鲲语正在回答，可直接插话', (audio.duration + 5) * 1000, '音频未能播放，麦克风已关闭。');
    if (!turn.line) turn.line = line('鲲语', '');
    turn.line.appendData(text);
    log.scrollTop = log.scrollHeight;
    s.reference = {samples:audio.getChannelData(0), start:s.ctx.currentTime,
      rate:audio.sampleRate, end:audio.length};
    const ended = new Promise(resolve => {
      turn.finish = resolve;
      out.onended = () => {
        if (s === session && s.turn === turn && s.play === out) {
          s.play = null;
          out.disconnect();
          turn.heard += text;
          phase(s, 'prepare', '正在准备语音…', 30000, '语音播放超时，麦克风已关闭。');
        }
        resolve();
      };
    });
    out.start();
    return ended;
  }
  async function answer(s, transcript) {
    if (!transcript) return listen(s);
    const user = {role:'user',content:transcript.slice(0,1000)};
    line('你', user.content);
    const turn = {abort:new AbortController(), history:[...s.history.slice(-6), user], heard:''};
    s.turn = turn; s.pre = []; s.talking = false; s.interruptSamples = 0;
    const active = () => session === s && s.turn === turn && eligible();
    phase(s, 'think', 'AI 正在想…', 35000, '对话模型超时，麦克风已关闭。');
    try {
      const response = await post(turn, 'api/home-chat/turn', {messages:turn.history});
      if (!active()) return;
      let playing = Promise.resolve(), length = 0;
      for await (const text of sentences(response)) {
        if (!active()) return;
        if (typeof text !== 'string' || !text.trim() || (length += [...text].length) > 1000)
          throw Error('没有收到有效回复。');
        if (!s.play) phase(s, 'prepare', '正在准备语音…', 30000, '语音播放超时，麦克风已关闭。');
        // Synthesize at most one complete WAV ahead; never decode partial WAV data.
        const tts = await post(turn, 'api/tts/preview', {text});
        if (!active()) return;
        const wav = await tts.arrayBuffer();
        if (!active()) return;
        const audio = await s.ctx.decodeAudioData(wav);
        if (!active()) return;
        await playing;
        if (!active()) return;
        playing = playSentence(s, turn, audio, text);
      }
      await playing;
      if (!active()) return;
      if (!turn.heard) throw Error('没有收到有效回复。');
      s.history = [...turn.history,{role:'assistant', content:turn.heard}];
      s.turn = null;
      listen(s);
    } catch (error) {
      if (session === s && s.turn === turn)
        fail(s, error.name === 'Error' ? error.message : '这一轮对话未能完成。');
    }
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
    retry.hidden = true; log.replaceChildren(); log.closest?.('details')?.removeAttribute('open');
    if (!dlg.open) dlg.showModal();
    const s = {abort:new AbortController(),history:[]}; session = s;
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
  interrupt?.addEventListener('click', () => {
    if (session?.turn && eligible()) cancelAnswer(session, true);
  });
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
