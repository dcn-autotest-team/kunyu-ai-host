/* Private homepage conversation. No show, host, meeting or audience-output commands. */
(() => {
  'use strict';
  const presenterName = window.KunyuCaption?.presenterName || '小泰';
  const entry = document.getElementById('homeVoiceStart'), dlg = document.getElementById('homeVoiceChat');
  if (!entry || !dlg) return;
  const status = dlg.querySelector('[role=status]'), log = dlg.querySelector('[role=log]');
  const caption = dlg.querySelector('[data-caption]');
  const composer = dlg.querySelector('[data-composer]');
  const textInput = dlg.querySelector('[data-text-input]');
  const sendBtn = dlg.querySelector('[data-send]');
  const countBadge = dlg.querySelector('[data-count]');
  const suggestionButtons = Array.from(dlg.querySelectorAll?.('[data-suggestions] button') || []);
  const retry = dlg.querySelector('[data-retry]'), stopBtn = dlg.querySelector('[data-stop]');
  const closeBtn = dlg.querySelector('[data-close]'), home = entry.parentElement;
  const retryClause = dlg.querySelector('[data-retry-tts-clause]');
  retryClause?.addEventListener('click', event => {
    const s = session;
    if (!event.isTrusted || !s?.retryClause || s.turn || !eligible()) return;
    const retryOne = s.retryClause;
    s.retryClause = null;
    syncControls();
    retryOne();
  });
  const diagnosticButton = dlg.querySelector('[data-copy-voice-diagnostic]');
  const diagnosticText = dlg.querySelector('[data-voice-diagnostic-text]');
  const diagnosticVersion = '20261218-home-voice-diag-v1';
  let voiceDiagnostic = null;
  function clearVoiceDiagnostic() {
    voiceDiagnostic = null;
    if (diagnosticButton) { diagnosticButton.hidden = true; diagnosticButton.textContent = '复制断流诊断'; }
    if (diagnosticText) { diagnosticText.hidden = true; diagnosticText.value = ''; }
  }
  diagnosticButton?.addEventListener('click', async event => {
    if (!event.isTrusted || !voiceDiagnostic) return;
    const record = voiceDiagnostic;
    if (!record.id) {
      const random = crypto.getRandomValues(new Uint8Array(8));
      record.id = Array.from(random, byte => byte.toString(16).padStart(2, '0')).join('');
    }
    const text = JSON.stringify(record);
    try {
      await navigator.clipboard.writeText(text);
      if (voiceDiagnostic === record) diagnosticButton.textContent = '已复制断流诊断';
    } catch (_) {
      if (voiceDiagnostic !== record || !diagnosticText) return;
      diagnosticText.value = text; diagnosticText.hidden = false;
      diagnosticText.focus(); diagnosticText.select();
      diagnosticButton.textContent = '请手动复制诊断';
    }
  });
  function setVoiceDiagnostic(observed, completedAudio) {
    if (!diagnosticButton || !observed) return;
    // Keep only the local browser's observation. No payloads, URLs or server identifiers.
    voiceDiagnostic = {version:diagnosticVersion, phase:observed.phase,
      lastEvent:observed.lastEvent, completedAudio};
    diagnosticButton.hidden = false;
  }
  const interrupt = dlg.querySelector('[data-interrupt]');
  const q = new URLSearchParams(location.search), localUrl = path => new URL(path, location.href);
  // Explicit comparison only. Starting a private call authorizes the
  // first turn, never any of the following turns in the event demo.
  const turnDemo = q.get('voice_turn_demo') === '1';
  const previewEarly = q.get('voice_prefetch_test') === '1';
  const nextTurn = dlg.querySelector('[data-next-turn]');
  let session = null, viewer = false, granted = false, meetingRunning = false, textSending = false;
  // 入口只在确认可用后才允许打开弹窗：未配置的设备显示禁用态，不弹死白框。
  let availability = 'checking', accessProbe = null, entryBusy = false, restoreFocus = false, noticeTimer = 0;
  const notice = document.getElementById('homeVoiceNotice');
  function stageOutputBlocked() {
    const body = document.body;
    if (!body) return false;
    const scene = body.dataset && body.dataset.showScene;
    if (scene && scene !== 'avatar_live') return true;
    if (body.classList?.contains?.('guest-standby-on')
        || body.classList?.contains?.('show-scene-emergency')
        || body.classList?.contains?.('stage-page')
        || body.classList?.contains?.('bigscreen-on')) return true;
    const blackout = document.getElementById('showBlackout');
    if (blackout && !blackout.hidden) {
      const style = typeof window.getComputedStyle === 'function'
        ? window.getComputedStyle(blackout) : null;
      if (!style || style.display !== 'none') return true;
    }
    return false;
  }
  function outputSilentNow() {
    const audioState = window.__kunyuViewerAudio;
    if (audioState?.silent === true || audioState?.localMuted === true) return true;
    try {
      if (typeof programAudioMuted === 'function' && programAudioMuted()) return true;
    } catch (_) { /* 无宿主音频函数时只依据事件与 DOM 状态 */ }
    try {
      const st = window.ShowAgent?.status?.();
      if (st?.server_muted === true) return true;
    } catch (_) { /* ignore */ }
    return false;
  }
  function privatePage() {
    // 普通可交互首页才允许私聊；投放/观众/display/主舞台、安全场景、
    // 待机/应急/黑场/静音状态一律视为输出面，不得开麦或本机外放。
    const displayModeOn = typeof displayMode !== 'undefined' && !!displayMode;
    return !document.fullscreenElement && !viewer && !displayModeOn
      && !window.ShowAgent?.isDisplay?.()
      && !stageOutputBlocked() && !outputSilentNow()
      && q.get('program_output') !== '1'
      && q.get('role') !== 'display' && q.get('role') !== 'viewer' && q.get('viewer') !== '1';
  }
  function eligible() { return !document.hidden && privatePage() && !meetingRunning; }
  function accessHeaders() {
    const headers = {'X-Kunyu-Voice-Chat':'1'};
    const token = window.KunyuControlToken?.get?.();
    if (token) headers['X-Control-Token'] = token;
    return headers;
  }
  function accessDenied(data) {
    return data?.reason === 'device_not_enabled'
      || (data && typeof data === 'object' && !('reason' in data)
        && data.message === '管理员尚未为这台设备开放语音对话。');
  }
  // A 403 from a relay or gateway is not proof that this device is disabled.
  // Only the documented home-chat denial may turn the entry into a disabled state.
  async function accessRequest() {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 8000);
    try {
      const response = await fetch(localUrl('api/home-chat/access'), {
        method:'GET', mode:'same-origin', credentials:'same-origin', redirect:'error',
        cache:'no-store', headers:accessHeaders(), signal:controller.signal,
      });
      const data = await response.json().catch(() => null);
      if (response.ok) return data?.available === true ? 'yes' : 'no';
      if (response.status === 403 && accessDenied(data)) return 'no';
      return 'unknown';
    } catch (_) {
      return 'unknown';
    } finally {
      clearTimeout(timer);
    }
  }
  function probeAccess() {
    if (!accessProbe) accessProbe = accessRequest().finally(() => { accessProbe = null; });
    return accessProbe;
  }
  function renderEntry() {
    const denied = availability === 'no';
    entry.disabled = denied || entryBusy;
    entry.textContent = entryBusy ? '正在连接…' : denied ? '语音对话暂未开通' : '和 AI 对话';
    entry.title = denied ? '这台设备暂时没有开通语音对话' : entryBusy ? '正在确认语音对话是否可用' : '';
    // 窄屏 CSS 依据状态把未开通态收成图标；文字仍是上面的完整文案。
    entry.dataset.state = denied ? 'denied' : entryBusy ? 'busy' : availability === 'yes' ? 'ready' : 'checking';
  }
  function notify(message) {
    if (!notice) return;
    notice.textContent = message;
    notice.hidden = false;
    clearTimeout(noticeTimer);
    noticeTimer = setTimeout(() => { notice.hidden = true; }, 4200);
  }
  async function probeAvailability() {
    if (document.hidden || !privatePage() || meetingRunning) return;
    entryBusy = true; renderEntry();
    try {
      const state = await probeAccess();
      if (state === 'no') availability = 'no';
      else if (availability !== 'no') availability = state;
    } finally {
      entryBusy = false; renderEntry();
    }
  }
  async function ensureAvailable() {
    if (availability === 'yes') return true;
    entryBusy = true; renderEntry();
    try {
      const state = await accessRequest();
      if (state === 'no') { availability = 'no'; notify('语音对话暂未开通。'); return false; }
      if (state !== 'yes') { notify('暂时无法确认对话权限，语音对话暂时不可用。'); return false; }
      availability = 'yes';
      return true;
    } finally {
      entryBusy = false; renderEntry();
    }
  }
  function syncComposer() {
    const busy = session && ['start', 'access', 'permission', 'audio', 'connect'].includes(session.phase);
    const locked = !eligible() || !!busy || textSending;
    if (sendBtn) sendBtn.disabled = locked || !String(textInput?.value || '').trim();
    for (const button of suggestionButtons) button.disabled = locked;
  }
  function syncControls() {
    const active = session !== null;
    if (stopBtn) stopBtn.disabled = !active;
    if (retryClause) retryClause.hidden = !session?.retryClause || !!session.turn;
    // Restart only exists as the recovery action after a failed attempt.
    if (retry) retry.disabled = !active && retry.hidden;
    syncComposer();
  }
  function updateTranscriptCount() {
    if (!countBadge) return;
    const n = log.children ? log.children.length : 0;
    countBadge.textContent = n ? String(n) : '';
    countBadge.hidden = !n;
  }
  // 会议进行中首页不提供私有对话入口：事实源 /api/host/status.running。
  // 只在带会议阶段浮层的真实首页/舞台页轮询；抽出的纯对话页没有会议上下文，
  // 不向 host/show 发请求，避免把私有对话页接进控制面。
  let statusRequest = null;
  function meetingPage() { return Boolean(document.getElementById('meetingPhaseOverlay')); }
  async function refreshMeeting(beforeMic = false) {
    if (!meetingPage()) return true;
    if (!privatePage() || (statusRequest && !beforeMic)) return false;
    // A click must not inherit an old in-flight poll's cached idle verdict.
    statusRequest?.abort();
    const request = statusRequest = new AbortController();
    const timeout = setTimeout(() => request.abort(), 3500);
    try {
      const response = await fetch(localUrl('api/host/status'), {cache:'no-store', credentials:'same-origin',
        mode:'same-origin', redirect:'error', signal:request.signal});
      if (!response.ok) return false;
      const body = await response.json();
      const running = body?.data?.running;
      if (request.signal.aborted || typeof running !== 'boolean' ||
          (body.code !== undefined && body.code !== 0)) return false;
      if (running !== meetingRunning) {
        meetingRunning = running;
        sync();
      }
      return !running;
    } catch (_) {
      // A failed poll keeps the last display state; it never authorizes a new mic.
      return false;
    } finally {
      clearTimeout(timeout);
      if (statusRequest === request) statusRequest = null;
    }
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
    clearCandidate(s);
    cancelAnswer(s);
    s.replyGain?.disconnect();
    s.reference = s.room = null; s.rendered.length = 0; s.pre = [];
    if (interrupt) interrupt.hidden = true;
    if (nextTurn) nextTurn.hidden = true;
    wings(0);
    clearTimeout(s.timer);
    clearTimeout(s.asrTimer);
    clearTimeout(s.stableTimer);
    s.abort.abort();
    s.stream?.getTracks().forEach(t => t.stop());
    if (s.input) { s.input.port.onmessage = null; s.input.port.close(); s.input.disconnect(); }
    s.source?.disconnect();
    if (s.ws) { s.ws.onclose = s.ws.onerror = s.ws.onmessage = null; s.ws.close(); }
    if (s.ctx && s.ctx.state !== 'closed') s.ctx.close().catch(() => {});
    s.history.length = 0;
    syncControls();
  }
  function focusEntry() {
    if (eligible() && !entry.hidden && !entry.disabled) entry.focus({preventScroll:true});
  }
  function close(returnFocus = false) {
    stop();
    clearVoiceDiagnostic();
    log.replaceChildren();
    updateTranscriptCount();
    if (textInput) textInput.value = '';
    if (caption) caption.textContent = '';
    delete dlg.dataset?.callPhase;
    if (dlg.open) { restoreFocus = returnFocus; dlg.close(); }
    else if (returnFocus) focusEntry();
    syncControls();
  }
  function sync() {
    const privateHere = privatePage();
    const allowed = privateHere && !meetingRunning;
    entry.hidden = !allowed || document.hidden;
    if (!allowed) { close(false); return; }
    if (privateHere && availability === 'checking') probeAvailability();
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
    retry.hidden = !!s.textOnly;
    syncControls();
  }
  function phase(s, key, label, deadline = 0, timeoutText = '') {
    clearTimeout(s.timer); s.phase = key; s.label = label;
    status.textContent = s.asrFailed ? '语音识别已暂停，回答继续播放'
      : s.recovering && s.turn ? '语音识别重连中，回答继续播放' : label;
    if (dlg.dataset) dlg.dataset.callPhase = key;
    if (interrupt) interrupt.hidden = !s.turn;
    if (nextTurn) nextTurn.hidden = !turnDemo || key !== 'ready';
    if (key !== 'reply') wings(0);
    syncControls();
    syncComposer();
    if (deadline) s.timer = setTimeout(() => fail(s, timeoutText), deadline);
  }
  const BAD_REPLY = '（回复格式异常）';
  // Provider relays can hand us a JSON envelope instead of its text. Unwrap a
  // bounded chain only; raw JSON must never reach the transcript or the TTS.
  function plainReply(value) {
    let text = typeof value === 'string' ? value.trim() : '';
    for (let depth = 0; depth < 4; depth++) {
      if (text.startsWith('"')) {
        let once;
        try { once = JSON.parse(text); } catch (_) { return text; }
        if (typeof once !== 'string') return text;
        text = once.trim();
        continue;
      }
      if (!text.startsWith('{')) return text;
      let item;
      try { item = JSON.parse(text); } catch (_) { return BAD_REPLY; }
      if (!item || typeof item !== 'object' || Array.isArray(item)) return text;
      const inner = typeof item.text === 'string' ? item.text
        : typeof item.content === 'string' ? item.content : null;
      if (inner === null) return text;
      text = inner.trim();
    }
    return text.startsWith('{') ? BAD_REPLY : text;
  }
  function statusBadge(label) {
    const tag = document.createElement('small');
    tag.className = 'home-voice-status';
    tag.dataset.status = label;
    tag.textContent = `（${label}）`;
    return tag;
  }
  function line(who, text) {
    const item = document.createElement('p'), speaker = document.createElement('b'), body = document.createElement('span');
    item.className = 'home-voice-line';
    item.dataset.role = who === '你' ? 'user' : 'assistant';
    speaker.className = 'home-voice-speaker'; speaker.textContent = who;
    body.className = 'home-voice-text'; body.textContent = text;
    item.append(speaker, body);
    const follow = log.scrollHeight - log.scrollTop - log.clientHeight < 32;
    log.append(item);
    while (log.children.length > 16) log.firstChild.remove();
    if (follow) log.scrollTop = log.scrollHeight;
    updateTranscriptCount();
    return {item, body};
  }
  function say(turn, text) {
    if (!turn.line) turn.line = line(presenterName, '');
    showCaption(presenterName, text);
    const follow = log.scrollHeight - log.scrollTop - log.clientHeight < 32;
    turn.line.body.append(text);
    if (follow) log.scrollTop = log.scrollHeight;
  }
  function showCaption(who, text) {
    if (!caption) return;
    caption.dataset.speaker = who;
    caption.toggleAttribute('data-long', [...text].length > 36);
    caption.textContent = text;
    caption.scrollTop = 0;
  }
  log.closest?.('details')?.addEventListener('toggle', () => { log.scrollTop = log.scrollHeight; });
  function mark(turn, label) {
    if (!turn.line) turn.line = line(presenterName, '');
    if (turn.line.mark === label) return;
    turn.line.mark = label;
    turn.line.item.append(statusBadge(label));
    log.scrollTop = log.scrollHeight;
  }
  function resetInput(s) {
    if (s.room) { s.room.votes.length = 0; s.room.support = s.room.linked = undefined; }
    s.listenAfter = s.ctx.currentTime;
    s.interruptSamples = 0; s.idleVoice = 0; s.pre = []; s.frames = 0; s.quiet = 0; s.talking = false; s.pcm = null; s.pcmFill = 0;
  }
  function listen(s) {
    resetInput(s);
    if (s.asrFailed) return fail(s, '语音识别未能恢复，请重新开始。');
    if (s.recovering) return phase(s, 'reconnect', '正在重新连接语音识别…');
    phase(s, 'listen', '正在听，请说话…');
  }
  // Event-demo fallback, not an acoustic classifier. One second of late
  // reflections plus two 64 ms capture blocks after the reported output path.
  // This is a bounded contract, NOT a claim that speaker echo has vanished.
  // Keep the boundary across a close/reopen on this page, but no mic data.
  let demoReadyAt = 0;
  function endOfPlayout(s) {
    if (!turnDemo) return;
    const latency = (s.ctx.outputLatency || 0) + (s.ctx.baseLatency || 0);
    const delay = Math.max(0, latency) + 1 + 2 * 1024 / 16000;
    demoReadyAt = performance.now() + 1000 * delay;
    s.audioReadyAt = s.ctx.currentTime + delay;
  }
  function afterPlayout(s, show) {
    if (session !== s || !eligible()) return;
    // On audio focus loss, wall time runs while the render clock freezes.
    // Neither clock alone can prove that the buffered output has drained.
    const wall = demoReadyAt - performance.now();
    const audio = s.audioReadyAt ? (s.audioReadyAt - s.ctx.currentTime) * 1000 : 0;
    const wait = Math.max(wall, audio);
    if (wait <= 0) return show();
    if (wall < -5000) return fail(s, '声音播放已暂停，麦克风已关闭。请重新开始。');
    if (s.phase !== 'drain') phase(s, 'drain', '麦克风已暂停，稍后可说话');
    // This timer can reveal a button only. It cannot start the microphone.
    s.timer = setTimeout(() => afterPlayout(s, show), Math.max(16, Math.ceil(wait)));
  }
  function handoff(s, label) {
    if (s.textOnly) return phase(s, 'idle', s.history.length ? '可以继续输入问题' : '请输入你的问题');
    if (s.candidate) return phase(s, 'recognize', s.candidate.waiting ? '正在识别…' : '正在听，请说话…');
    if (!turnDemo) return listen(s);
    // No mic data or voice detector can reopen the listener. Even a tap
    // to STOP the current reply never grants a new turn.
    s.stream.getAudioTracks().forEach(t => { t.enabled = false; });
    s.pre = []; s.talking = false; s.pcm = null;
    s.reference = null; s.rendered.length = 0;
    afterPlayout(s, () => phase(s, 'ready', label));
  }
  nextTurn?.addEventListener('click', async event => {
    const s = session;
    if (!turnDemo || !event.isTrusted || s?.phase !== 'ready' || !eligible()) return;
    phase(s, 'verify', '正在确认，请稍候…', 8000, '未能确认对话权限，麦克风已关闭。');
    try {
      // The track is still disabled at this point. Check current permission
      // and meeting role, never reuse an earlier poll or reopen on a timer.
      const access = await post(s, 'api/home-chat/access');
      if ((await access.json()).available !== true) throw Error();
      if (session !== s || !eligible()) return;
      if (!await refreshMeeting(true)) throw Error();
      if (session !== s || !eligible()) return;
      const track = s.stream.getAudioTracks()[0];
      if (track?.readyState !== 'live' || s.ctx.state !== 'running') throw Error();
      // The user has expressly taken the floor. Retain the first syllable,
      // and fence off all audio captured before this fresh authorization.
      track.enabled = true;
      listen(s);
    } catch (_) {
      fail(s, '暂时无法继续对话，麦克风已关闭。请重试。');
    }
  });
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
  // The browser's AEC is still the first line of defence. A handset can delay,
  // clip and colour the residual, so a single matching waveform is insufficient.
  // Compare short, gain-independent spectra on the 16 kHz Web Audio clock.
  const BLOCK = 512, TAIL = .768;
  const taper = Float32Array.from({length:BLOCK}, (_, i) => .5 - .5 * Math.cos(2*Math.PI*i/(BLOCK-1)));
  const bands = Float32Array.from({length:64}, (_, k) => 2 * Math.cos(2*Math.PI*(k+2)/BLOCK));
  function spectrum(data) {
    // Goertzel: 32 ms Hann windows, 62.5–2031 Hz. Keep no microphone history
    // beyond the existing onset buffer; never send fingerprints to the server.
    const bins = new Float32Array(bands.length);
    let total = 0;
    for (let b = 0; b < bands.length; b++) {
      const coeff = bands[b];
      let power = 0;
      for (let offset = 0; offset + BLOCK <= data.length; offset += BLOCK) {
        let x = 0, y = 0;
        for (let i = 0; i < BLOCK; i++) {
          const v = data[offset+i] * taper[i] + coeff*x - y;
          y = x; x = v;
        }
        power += x*x + y*y - coeff*x*y;
      }
      bins[b] = Math.sqrt(Math.max(0, power)); total += power;
    }
    if (total <= 1e-6) return null;
    const scale = 1 / Math.sqrt(total);
    for (let i = 0; i < bins.length; i++) bins[i] *= scale;
    return bins;
  }
  function speaker(s, finish = false) {
    if (s.room) { if (finish) s.reference = null; return 0; }
    const ref = s.reference, now = s.ctx.currentTime;
    const history = s.rendered;
    while (history.length && history[0].at < now - TAIL) history.shift();
    if (!history.length) {
      s.levels = s.votes = null; s.confidence = 0;
      s.gainStep = s.overlap = false; s.copies = 0;
    }
    if (!ref) return 0;
    const audio = ref.audio, rate = audio.sampleRate;
    const end = Math.min(audio.length, Math.max(0, Math.round((now - ref.start) * rate)));
    // Read only played samples, including on a stop. The view returned by
    // getChannelData before start() can be detached when the node starts.
    ref.offset = Math.max(ref.offset, end - 24 * BLOCK);
    while (ref.offset + BLOCK <= end || (finish && ref.offset < end)) {
      const size = Math.min(BLOCK, end - ref.offset);
      ref.rms = 0;
      for (let ch = 0; ch < Math.min(2, audio.numberOfChannels); ch++) {
        const block = new Float32Array(BLOCK);
        audio.copyFromChannel(block.subarray(0, size), ch, ref.offset);
        const rms = level(block);
        ref.rms = Math.max(ref.rms, rms);
        if (rms < .002) continue;
        const bins = spectrum(block);
        if (bins) history.push({bins, block, at:ref.start + (ref.offset + size)/rate});
      }
      ref.offset += size;
    }
    // Two channels x 24 blocks, plus partial blocks at sentence boundaries.
    if (history.length > 52) history.splice(0, history.length - 52);
    if (finish) s.reference = null;
    return ref.rms;
  }
  // On an abrupt level increase only, test the waveform near the likely lag
  // (±64 ms). First differences reduce false matches on a shared pitch.
  // 0 = no waveform match, 1 = ambiguous, 2 = strong copy.
  function alignedCopy(s, data, now, lag) {
    const buffer = new Float32Array(BLOCK * 6);
    const start = now - lag * .032 - .128;
    for (const item of s.rendered) {
      const p = Math.round((item.at - start) * 16000) - BLOCK;
      if (p >= buffer.length || p <= -BLOCK) continue;
      buffer.set(item.block.subarray(Math.max(0, -p), Math.min(BLOCK, buffer.length - p)), Math.max(0, p));
    }
    const mic = new Float32Array(data.length / 8);
    let x2 = 0;
    for (let i = 0; i < mic.length; i++) {
      mic[i] = data[8*i+1] - data[8*i];
      x2 += mic[i] * mic[i];
    }
    if (x2 < 1e-6) return 0;
    let matched = 0;
    for (let i = buffer.length-1; i >= 1; i--) buffer[i] -= buffer[i-1];
    for (let p = 0; p <= buffer.length - data.length; p++) {
      let dot = 0, y2 = 0;
      for (let i = 0; i < mic.length; i++) {
        const y = buffer[8*i + p + 1];
        dot += y * mic[i]; y2 += y*y;
      }
      if (y2 > 1e-6 && dot*dot > .57 * .57 * x2 * y2) return 2;
      if (y2 > 1e-6 && dot*dot > .42 * .42 * x2 * y2) matched = 1;
    }
    return matched;
  }
  function speakerMatch(s, data, rms) {
    if (!s.rendered.length) return s.play && !s.reference?.offset ? 'echo' : '';
    // A broadband transient on top of the speaker isn't sufficient evidence.
    let edges = 0;
    for (let i = 1; i < data.length; i++) edges += (data[i] - data[i-1]) ** 2;
    if (edges > .9 * rms * rms * data.length) {
      s.transient = s.ctx.currentTime;
      return 'mixed';
    }
    const bins = spectrum(data);
    if (!bins) return 'echo';
    // Prefer a lag that repeatedly explains the mic. Matching any single
    // earlier vowel would swallow users with the same pitch as the voice.
    const now = s.ctx.currentTime;
    let match = 0, aligned = 0, peakAt = 0;
    const votes = s.votes ??= new Float32Array(25);
    const center = votes.indexOf(Math.max(...votes));
    const calibrated = votes[center] >= 1.7;
    for (const item of s.rendered) {
      let score = 0;
      for (let b = 0; b < bins.length; b++) score += bins[b] * item.bins[b];
      const delay = Math.max(0, Math.round((now - item.at - .016) / .032));
      if (score > match) { match = score; peakAt = delay; }
      if (Math.abs(delay - center) <= 1) aligned = Math.max(aligned, score);
    }
    // Compare the part NOT explained by that lag to recent residuals.
    // Freeze the median on likely double talk; recalibrate if consecutive
    // tight matches rise in level together (e.g. the speaker volume changed).
    const levels = s.levels ??= [];
    const floor = levels.length ? levels.slice().sort((a,b) => a-b)[levels.length >> 1] : 0;
    const novelty = rms * Math.sqrt(Math.max(0, 1 - aligned * aligned));
    if (!s.interruptSamples) { s.overlap = false; s.copies = 0; s.clearVoice = false; }
    if (match <= .75) s.clearVoice = true;
    if (calibrated && (rms > 1.8 * floor || s.overlap) && match > .75) {
      const similar = alignedCopy(s, data, now, center);
      // A late vowel may win the lag vote. Double-check the local
      // speaker path (0–128ms) before calling a frame unexplained.
      if (!similar && (center < 5 || !alignedCopy(s, data, now, 2))) s.clearVoice = true;
      s.copies = similar === 2 ? s.copies + 1 : 0;
      // A change of volume is not a change of speaker. Once a 192 ms
      // candidate has formed, require at least one unexplained frame;
      // conversely don't let a single shared vowel wipe it out.
      const sustained = s.overlap && s.interruptSamples >= 3072;
      if (sustained ? !s.clearVoice : s.copies >= 2) {
        s.overlap = false;
        levels.splice(0, levels.length, rms);
        return 'echo';
      }
    } else s.copies = 0;
    // Never calibrate on the quiet opening consonants alone: require five
    // echo samples, or seven for the more permissive same-pitch exception.
    // A sudden, sustained rise compared with the calibrated residue can be a
    // different speaker with the same pitch. Never accept the level alone:
    // require a changed waveform and extra evidence after a gain step.
    // A broadband transient contaminates the level comparison for three
    // frames. Distinct speech and an established overlap are still allowed.
    const stable = s.overlap || now - (s.transient ?? -1) >= .192;
    const surge = levels.length >= 7 && calibrated && rms > 2 * floor && s.confidence > .92 && !s.copies &&
      edges < .075 * rms * rms * data.length &&
      (!s.gainStep || novelty > floor || aligned < s.confidence);
    if (stable && calibrated && levels.length >= 5 && s.play && rms > (s.overlap ? .90 : 1.4) * floor &&
        (novelty > (surge ? .55 : 1.75) * floor || (s.overlap && aligned < .9995))) {
      s.overlap = true;
      return '';
    }
    if (!s.interruptSamples && match > .86) {
      if (calibrated) s.confidence = s.confidence ? s.confidence * .7 + aligned * .3 : aligned;
      for (let i = 0; i < votes.length; i++)
        votes[i] = votes[i] * .86 + (Math.abs(peakAt - i) <= 1 ? 1 : 0);
    }
    const distinct = s.interruptSamples ? .97 : (levels.length < 3 ? .74 : .87);
    if (match < .62 || (match < distinct && rms > 1.4 * (floor || .045))) return '';
    const gainStep = calibrated && aligned > .90 && !s.interruptSamples && rms > 2 * floor;
    if (gainStep && s.gainStep) levels.length = 0;
    s.gainStep = gainStep;
    if (match >= .95 || (!s.interruptSamples && match > .86)) {
      levels.push(rms);
      if (levels.length > 9) levels.shift();
    }
    return match >= .97 && !(calibrated && rms > 1.6 * floor) ? 'echo' : 'mixed';
  }
  // The second input is what Web Audio actually rendered, not a scheduled WAV
  // or a wall-clock estimate. It never leaves the browser. Reduce just the
  // matching path to 4 kHz; ASR keeps the original 16 kHz microphone samples.
  const WINDOW = 256, DELAY = 6400; // 64 ms frames, up to 1.6 s of delayed output
  function rememberOutput(s, output) {
    const ref = s.room ??= {wave:new Float32Array(DELAY+WINDOW), power:new Float32Array(DELAY+1), x:0, y:0, left:0, count:0, votes:[], path:[]};
    const wave = ref.wave;
    wave.copyWithin(0, WINDOW);
    let power = 0;
    for (let j=0; j<WINDOW; j++) {
      let sum = 0;
      for (let i=4*j; i<4*j+4; i++) {
        const v = output[i];
        power += v*v;
        // Small speakers attenuate bass. A first-order high-pass followed
        // by a box average retains polarity and rejects DC before decimation.
        ref.y = v-ref.x + .9*ref.y;
        ref.x = v;
        sum += ref.y;
      }
      wave[DELAY+j] = sum/4;
    }
    ref.left = power > .002**2 * output.length ? wave.length : Math.max(0, ref.left-WINDOW);
    ref.count = Math.min(wave.length, ref.count+WINDOW);
    if (!ref.left) {
      ref.votes.length = ref.path.length = 0;
      ref.support = ref.linked = undefined;
    }
    return Math.sqrt(power/output.length);
  }
  // Fit a direct path and a reflection with independent polarity and gain.
  // Each lag is normalized by its own energy. Fit only this frame: double
  // talk cannot train a persistent filter to cancel the user on later turns.
  function echoFit(ref, data, center) {
    const x = ref.wave, y = new Float32Array(WINDOW);
    let total = 0;
    for (let j=0; j<WINDOW; j++) {
      const i = 4*j;
      y[j] = (data[i]+data[i+1]+data[i+2]+data[i+3])/4;
      total += y[j]*y[j];
    }
    if (total < 1e-6) return {share:1};
    const first = x.length-ref.count, energy=ref.power;
    let sum=0;
    for (let j=0; j<WINDOW; j++) sum += x[first+j]**2;
    for (let p=first; p<=DELAY; p++) {
      if (p>first) sum += x[p+WINDOW-1]**2 - x[p-1]**2;
      energy[p]=sum;
    }
    let explained=0, lag=0, peak=0, aligned=0, linked=false;
    for (let pass=0; pass<2; pass++) {
      let best=0, offset=0, gain=0;
      // Coarse-to-fine: find a likely delay in each 32 ms band first.
      // Only compare all 256 samples around that peak. Bounded work on UI.
      for (let a=first; a<=DELAY; a+=128) {
        const b=Math.min(DELAY,a+127);
        let top=0, near=a;
        for (let p=a; p<=b; p++) {
          if (energy[p]<1e-5) continue;
          let dot=0;
          for (let j=0; j<WINDOW; j+=4) dot+=x[p+j]*y[j]+x[p+j+2]*y[j+2];
          if (dot*dot>top*energy[p]) { near=p; top=dot*dot/energy[p]; }
        }
        if (!top) continue;
        for (let p=Math.max(first,near-2); p<=Math.min(DELAY,near+2); p++) {
          if (energy[p]<1e-5) continue;
          let dot=0;
          for (let j=0; j<WINDOW; j++) dot+=x[p+j]*y[j];
          if (!pass && Math.abs(((DELAY-p)>>7)-center)<=2 && dot*dot>aligned*energy[p])
            aligned=dot*dot/energy[p];
          if (dot*dot > best*energy[p]) {
            offset=p; gain=dot/energy[p]; best=dot*gain;
          }
        }
      }
      if (!pass) {
        lag=(DELAY-offset)>>7; // 32 ms bins at 4 kHz
        peak=Math.sqrt(best/total);
        // The output path can change abruptly (speaker, Bluetooth, AGC).
        // A close match at a new delay is still our own voice. Check the
        // fine structure at that SAME lag, not just a vowel of similar pitch.
        if (peak>.80) {
          let xy=0, xx=0, yy=0;
          for (let j=1; j<WINDOW; j++) {
            const a=x[offset+j]-x[offset+j-1], b=y[j]-y[j-1];
            xy+=a*b; xx+=a*a; yy+=b*b;
          }
          linked=xy*xy>.80**2*xx*yy;
        }
      }
      explained += best;
      if (explained > .52*total || !best) break;
      for (let j=0; j<WINDOW; j++) y[j] -= gain*x[offset+j];
    }
    return {share:Math.min(1, explained/total), lag, peak, linked, aligned:Math.sqrt(aligned/total)};
  }
  function newSpeaker(s, data, rms, voiced) {
    const {votes,path} = s.room;
    if (s.play && s.tapOnly) { votes.length=0; s.room.support=s.room.linked=undefined; s.pre.length=0; return false; }
    const median = key => path.map(x=>x[key]).sort((a,b)=>a-b)[path.length>>1];
    const center = median('lag');
    const {share,lag,peak,aligned,linked} = rms>.012 ? echoFit(s.room,data,center) : {share:1};
    // A vowel can match an unrelated part of the reply. Only on a stable
    // route compare the loud new signal to that route, not to a random lag.
    const stable = path.filter(x=>Math.abs(x.lag-center)<=2 && x.peak>.72).length>=6;
    // Compare the crest of the microphone waveform to prior echo. A
    // clipped speaker gain jump alone should not count as a new voice.
    let crest = 0;
    for (let i=0; i<data.length; i++) crest = Math.max(crest, Math.abs(data[i]));
    const loud = .65; // normalized mic peak; not a device volume setting
    const envelope = path.length>=(crest>=loud ? 4 : 5) && crest>Math.max(...path.map(x=>x.crest))*1.35;
    const different = stable && Math.abs(lag-center)>2 && aligned<.7 && share<.96 && rms>1.55*median('rms');
    const distinct = s.turn && (different || (envelope && rms>0.72*median('rms') && aligned<.83 && crest>2.2*rms));
    const residual = rms*Math.sqrt(Math.max(0, 1-(distinct ? aligned*aligned : share)));
    let edges = 0;
    for (let i=1; i<data.length; i++) edges += (data[i]-data[i-1])**2;
    const possible = voiced && residual > (s.turn ? .022 : .012) && edges<.9*rms*rms*data.length;
    // A well-cancelled device may never build a stable echo path.
    // An independent onset can trail off quickly. Don't require the user
    // to keep shouting through every syllable of an interjection.
    const rising = (rms>.09 && crest>.35) || (rms>.05 && crest>.16 &&
      votes.some(v=>v && v.share<.35 && v.crest>.24 && Math.abs(lag-v.lag)>3));
    const onset = s.turn && !stable && rising && share<.73
      && path.filter(x=>x.crest>.10).length<=1;
    const clear = onset || distinct || share<0.21 || (crest>rms*2.45 && share<0.33)
      || (crest>rms*3.4 && residual>0.065 && share<0.6);
    // When AEC leaves no measurable path a quiet vowel can be flat.
    // It may support, never initiate, a turn without a clear onset.
    let uncertain = share<(s.turn ? .43 : .47) && (crest>rms*2.1 || (s.turn && !path.length));
    // With no established return path, a vowel may accidentally resemble
    // a different part of the reply. Only support an unbroken four-frame
    // onset, with two clear frames, at a delay inconsistent with all four.
    if (!clear && !uncertain && s.turn && path.length<2 && share<.65 &&
        aligned*aligned<.20 && votes.length>=4) {
      const lead = votes.slice(-4);
      uncertain = lead.every(v=>v && v.share<.43 && Math.abs(v.lag-lag)>1)
        && lead.filter(v=>v.weight===2).length>=2;
    }
    // Two consecutive matches on a new route invalidate older weak
    // guesses. One coincidental match must not erase independent speech.
    if (linked && Math.abs(lag-s.room.linked)<=1 && Math.abs(lag-center)>2 &&
        votes.every(v=>!v || v.share>.5)) votes.length=0;
    s.room.linked=linked ? lag : undefined;
    const vote = !possible || linked ? 0 : clear ? 2 : uncertain ? 1 : 0;
    // Freeze adaptation on possible double talk. Retain only nine numeric
    // observations; never store mic audio as a playback reference.
    if (s.turn && !vote && !votes.slice(-2).some(Boolean) && share>.5 && peak>.45) {
      path.push({lag,peak,rms,crest});
      if (path.length>9) path.shift();
    }
    // Include the quiet gaps between candidate syllables. An echo path
    // can get louder even in those gaps, e.g. just after routing changes.
    // Keep only scalar evidence, never a second copy of microphone audio.
    const support = s.room.support ??= [];
    support.push({lag, share:peak ? share : 0, crest, vote});
    if (support.length>6) support.shift();
    votes.push(vote ? {weight:vote, lag, share, peak, rms, crest, tilt:Math.sqrt(edges/data.length)/rms} : null);
    if (votes.length>6) votes.shift();
    // Require evidence spanning five blocks during playback. Short words
    // just after a stop may start a new turn without a fixed mute interval.
    if (!vote || (s.turn && !votes.slice(0,-4).some(Boolean))) return false;
    const recent = votes.slice(s.turn ? -6 : -4).filter(Boolean);
    if (recent.length < (s.turn ? 3 : 2) || !recent.some(v=>v.weight===2)
        || recent.reduce((total,v)=>total+v.weight,0)<(s.turn ? 6 : 3)) return false;
    const max=Math.max(...recent.map(v=>v.crest)), previous=Math.max(0,...path.map(v=>v.crest));
    const quiet=Math.max(previous,...support.map(v=>v.vote ? 0 : v.crest));
    // A brief vowel may resemble playback. Don't extend the exception
    // to an entire run of quieter matches, especially at sentence joins.
    const vowel = s.turn && stable && (recent.length<=4 || max>=loud)
      && max>quiet*1.65 && recent.every(v=>v.tilt<.26);
    // Require sustained agreement with the rendered signal, not just a
    // single matched vowel. A close, distinct voice still takes priority.
    const coupled = support.every(v=>v.share>.26)
      && support.reduce((n,v)=>n+v.share,0)>.50*support.length;
    const fixed = support.some(a=>support.filter(v=>Math.abs(v.lag-a.lag)<=1 && v.share>.45).length>=3);
    // A clipped consonant at the start of a short answer can be poorly
    // matched. It cannot outweigh a sequence at the same speaker delay.
    const sharp = .65;
    if (!vowel && ((fixed && recent.every(v=>v.share>.45 || v.tilt>sharp))
        || (coupled && max<loud && recent.every(v=>v.share>.30)))) return false;
    // Reflections may outlive the last playback block. Where a return
    // path was measured, require a second clear block, not a mute timer.
    if (!s.turn && recent.length===2 && recent[0].tilt>sharp && recent[1].share>.4) return false;
    if (!s.turn && path.length>=5 && support.filter(v=>v.share>.38).length>=4
        && recent.filter(v=>v.weight===2).length<2) return false;
    if (!s.turn || recent.some(v=>v.share<.20)) return true;
    // Suspected speech freezes adaptation. Re-learn a doubled gain only
    // when the latest block and most of the energy match playback.
    // A single strong vowel, or similarity to the last transcript, is
    // not evidence that a person didn't interrupt.
    const strong = v => v.share>.65;
    if (path.length>=5 && max<1 && max>2*previous && strong(recent[recent.length-1]) &&
        recent.reduce((n,v)=>n+(v.share-.50)*v.rms*v.rms,0)>0) {
      const repeated = support.some(a=>strong(a) && a.crest*1.35>=max &&
        support.some(v=>v!==a && v.lag===a.lag && v.share>.43));
      const anchor = support.some(v=>!v.vote && strong(v) && v.crest*1.35>=max);
      const count = recent.filter(strong).length;
      // Uncompressed human speech can peak too. Require sustained
      // matching, or repeated compression at the current return delay.
      const compressed = recent.filter(v=>v.crest<=2.1*v.rms).length>=2;
      const plateau = support.filter(v=>Math.abs(v.crest-max)<.012).length>=3;
      const sustained = count>=3 && recent.every(v=>v.share>.43) && (max<loud || compressed || plateau);
      const clipped = max>=loud && compressed && (anchor || count>=2) &&
        support.slice(0,-1).some(v=>v.lag===lag && v.share>.43);
      if (repeated && (sustained || clipped)) {
        // Only learn output-dominant observations, once per block. Retire
        // weaker matches only with a separate non-voting echo anchor.
        const matched = recent.filter(v=>v.share>.50);
        s.room.path = Array.from(new Set([...path, ...matched])).slice(-9);
        if (recent.length>=5) {
          for (let i=0; i<votes.length; i++) {
            if (votes[i] && (strong(votes[i]) || (anchor && matched.includes(votes[i])))) votes[i]=null;
          }
        }
        return false;
      }
    }
    // A changing reflection can accumulate weak votes with almost fixed
    // level and spectral shape. Reject it before stopping audio, never
    // blacklist words: a real user may repeat the preceding sentence.
    const lags=recent.map(v=>v.lag), peaks=recent.map(v=>v.crest), tilt=recent.map(v=>v.tilt);
    const spread=Math.max(...lags)-Math.min(...lags);
    const rise=previous ? max/previous : 0;
    if (rise>2 && spread>4) return true;
    if (rise<1.35 && recent.every(v=>v.share>.5)) return false;
    const dynamics=max/Math.min(...peaks), variation=Math.max(...tilt)/Math.min(...tilt);
    return (dynamics>1.12 && (spread>10 || variation>1.62 || (stable && rise>1.3)))
      || (dynamics>1.5 && (rise>1.35 || variation>1.35));
  }
  function remember(s, pcm, limit) {
    s.pre.push(pcm);
    if (s.pre.length > limit) s.pre.splice(0, s.pre.length - limit);
  }
  function level(samples, from = 0, to = samples.length) {
    let energy = 0;
    for (let i = from; i < to; i++) energy += samples[i] * samples[i];
    return Math.sqrt(energy / Math.max(1, to - from));
  }
  function wings(rms) {
    dlg.style?.setProperty('--voice-level', Math.min(1, rms * 8).toFixed(2));
  }
  // A loud microphone is not proof of a new speaker. In particular the
  // no-reference interval (thinking or a gap in TTS) used to treat any five
  // loud blocks, even fan hiss or mains hum, as an irrevocable interruption.
  function voiceLike(data, rms, from = 0, to = data.length) {
    let edges = 0, bend = 0, prev = data[from+1] - data[from];
    for (let i = from + 2; i < to; i++) {
      const d = data[i] - data[i-1];
      edges += d*d; bend += (d-prev)**2; prev = d;
    }
    const power = rms*rms*(to-from);
    // Only reject a smooth, near-sinusoidal rumble, not a low-pitched voice
    // with consonants/harmonics. Broadband impulses alone have no vote.
    return edges < .9*power && (edges > .0028*power || bend > .008*edges);
  }
  // The worklet reports 1024 samples (64 ms). On an idle mic, require
  // 80 ms of speech-like audio within 128 ms before sending any ASR data.
  // Retain prerecord separately so this does not clip the first syllable.
  function idleOnset(s, data) {
    const block = 256, minimum = .012;
    let mask = s.idleVoice || 0, found = false;
    for (let from = 0; from + block <= data.length; from += block) {
      const to = from + block, rms = level(data, from, to);
      mask = ((mask << 1) | +(rms > minimum && voiceLike(data, rms, from, to))) & 255;
      let count = 0;
      for (let bits = mask; bits; bits &= bits - 1) count++;
      if (count >= 5) found = true;
    }
    s.idleVoice = mask;
    return found;
  }
  function connectAnswer(s, node) {
    if (!s.playbackId) {
      node.connect(s.ctx.destination);
      if (s.input) node.connect(s.input, 0, 1);
      return;
    }
    // Keep the output and acoustic reference on one stable bus. A candidate
    // may be our own echo. Only a confirmed interruption should affect sound.
    if (!s.replyGain) {
      const gain = s.replyGain = s.ctx.createGain();
      gain.connect(s.ctx.destination);
      if (s.input) gain.connect(s.input, 0, 1);
    }
    node.connect(s.replyGain);
  }
  function clearCandidate(s) {
    const c = s.candidate;
    if (!c) return;
    s.candidate = null;
    clearTimeout(c.timer);
    if (c.playback && !c.waiting && s === session) {
      // A tap while still speaking also closes this ASR segment. Its late
      // tagged final cannot be mistaken for a subsequent question.
      try { c.ws.send(JSON.stringify({is_speaking:false})); } catch (_) {}
    }
    resetInput(s);
  }
  function startCandidate(s, onset) {
    // Only negotiate this on the paired, ordinary home page. Legacy servers
    // do not tag ASR finals, so they cannot safely demultiplex a late result.
    const id = s.intentSeq = (s.intentSeq || 0) + 1;
    s.candidate = {turn:s.turn, id, ws:s.ws, onset, waiting:false,
      frames:onset.reduce((n, part) => n + part.length, 0), quiet:0};
    s.pre = [];
    // While awaiting SSE headers do not cancel the answer or bind its
    // successor to the previous ID. Hold at most one normal-sized utterance.
    if (!s.turn.pendingGate) openCandidate(s);
  }
  function openCandidate(s) {
    const c = s.candidate;
    if (!s.playbackId) return clearCandidate(s);
    c.playback = s.playbackId;
    c.ws.send(JSON.stringify({is_speaking:true, wav_name:'home-chat', mode:'2pass', itn:true,
      playback_id:c.playback, candidate_id:c.id, barge_candidate:true}));
    for (const part of c.onset) {
      if (!sendPcm(c, part)) return dismissCandidate(s);
    }
    c.onset = null;
    if (c.waiting) return submitCandidate(s);
  }
  function captureCandidate(s, data, rms) {
    const c = s.candidate;
    if (c.waiting) return;
    // Keep a new speaker's syllables but not an entire loudspeaker tail.
    // Otherwise the answer itself prevents this ASR utterance from ending.
    const fit = rms > .012 && s.room.left > 0 ? echoFit(s.room, data) : null;
    const echo = fit && (fit.linked || fit.share >= .65);
    const residual = rms * Math.sqrt(Math.max(0, 1 - (fit?.share || 0)));
    const speech = !echo && residual > .018 && voiceLike(data, rms);
    const pcm = new Int16Array(data.length);
    // Endpoint voting must not filter out unvoiced consonants or quiet speech.
    if (!echo) for (let i=0; i<data.length; i++)
      pcm[i] = Math.round(Math.max(-1, Math.min(1, data[i])) * 32767);
    if (c.onset) c.onset.push(pcm);
    else if (!sendPcm(c, pcm)) return dismissCandidate(s);
    c.frames += data.length;
    c.quiet = speech ? 0 : c.quiet + data.length;
    if (c.quiet < 8192 && c.frames < 16 * 16000) return;
    c.waiting = true;
    if (c.playback) submitCandidate(s);
  }
  function submitCandidate(s) {
    const c = s.candidate;
    sendPcm(c, new Int16Array(0), true);
    c.ws.send(JSON.stringify({is_speaking:false}));
    if (!s.turn) phase(s, 'recognize', '正在识别…');
    c.timer = setTimeout(() => {
      if (s === session && s.candidate === c) dismissCandidate(s);
    }, 30000);
  }
  function dismissCandidate(s) {
    clearCandidate(s);
    if (!s.turn) listen(s);
  }
  async function candidateResult(s, value) {
    const c = s.candidate;
    if (!c?.waiting || value.playback_id !== c.playback || value.candidate_id !== c.id ||
        s.playbackId !== c.playback || (s.turn && s.turn !== c.turn)) return;
    const text = typeof value.text === 'string' ? value.text.trim() : '';
    const compact = text.replace(/[\s\p{P}]/gu, '');
    if (value.error || value.suppressed || !compact || /^[嗯啊哦呃唔呀哈喔]{1,4}$/.test(compact))
      return dismissCandidate(s);
    clearCandidate(s);
    // The original answer can finish naturally while ASR is running. Never
    // retroactively mark it as cut off, nor cancel a later answer in its place.
    if (s.turn === c.turn) cancelAnswer(s, true);
    if (value.action === 'barge_in' || /^(停下|停一下|停下来|停止|打断|住口|别说了|停)$/.test(compact))
      return listen(s);
    await answer(s, text);
  }
  function cancelAnswer(s, continuing = false) {
    const turn = s.turn;
    if (!turn) return;
    clearCandidate(s);
    s.turn = null;  // invalidate callbacks before stopping any audio or network I/O
    if (s.play) {
      const out = s.play;
      s.play = null; out.onended = null;
      try { out.stop(); } catch (_) {}
      endOfPlayout(s);
      if (continuing) speaker(s, true);
      out.disconnect();
      turn.finish?.();
    }
    turn.abort.abort();
    if (continuing) {
      const marker = '（已打断）';
      if (turn.line) mark(turn, '已打断');
      // Never teach the next turn that an unheard, queued sentence was spoken.
      s.history = [...turn.history, {role:'assistant', content:[...turn.heard].slice(0, 2000-marker.length).join('') + marker}];
      handoff(s, '已打断，麦克风已暂停');
    }
  }
  function frame(s, data, output, at) {
    if (s !== session || document.hidden) return;
    if (!eligible()) return sync();
    // Keep both timelines aligned across recognition and sentence gaps.
    const playbackRms = output ? rememberOutput(s, output) : speaker(s);
    if (s.recovering || s.asrFailed || s.ws?.readyState > 1) {
      if (s.play) wings(playbackRms);
      return;
    }
    if ((!s.turn && !s.candidate && s.phase !== 'listen') || (Number.isFinite(at) && at+.064 <= s.listenAfter)) return;
    if (turnDemo) {
      if (s.turn) {
        // No VAD, pre-roll or ASR while thinking, playing, or between sentences.
        if (s.play) wings(playbackRms);
        return;
      }
      // A delayed worklet message may straddle the trusted capture boundary.
      // Keep only samples from the newly authorized turn, not queued echoes.
      if (!Number.isFinite(at)) return fail(s, '语音输入版本已更新，请刷新页面。');
      const stale = Math.ceil((s.listenAfter - at) * s.ctx.sampleRate);
      if (stale >= data.length) return;
      if (stale > 0) data.fill(0, 0, stale);
    }
    const rms = level(data);
    if (s.play) wings(playbackRms);
    else if (!s.turn) wings(rms);
    if (s.candidate) return captureCandidate(s, data, rms);
    const tail = !s.turn && !s.talking && s.rendered.length > 0;
    const threshold = s.turn ? Math.min(.045, Math.max(.022, playbackRms * .30)) : .012;
    const voiced = rms > threshold && (!s.turn || !output || voiceLike(data, rms));
    const protectedFrame = output && !s.talking && s.room.left > 0;
    const reject = !protectedFrame && (s.play && s.tapOnly ? 'echo' :
      !s.talking && rms > .012 && speakerMatch(s, data, rms));
    const pcm = new Int16Array(data.length);
    if (reject !== 'echo') {
      for (let i = 0; i < data.length; i++)
        pcm[i] = Math.round(Math.max(-1, Math.min(1, data[i])) * 32767);
    }
    if (reject) {
      s.idleVoice = 0;
      // One uncertain frame may contain a word onset. Keep it locally only
      // until the next frame. Never carry a run of echo into a new ASR turn.
      s.interruptSamples = Math.max(0, s.interruptSamples - data.length);
      if (!s.interruptSamples) s.pre.length = 0;
      if (s.interruptSamples || (reject === 'mixed' && !s.tapOnly)) remember(s, pcm, 8);
      return;
    }
    const normalIdle = !protectedFrame && !s.turn && !tail;
    if (!normalIdle) s.idleVoice = 0;
    if (protectedFrame) {
      // Keep the near-end onset through brief uncertain frames. Never send
      // the reference or a pre-roll longer than the existing eight frames.
      remember(s, pcm, 8);
      if (!newSpeaker(s, data, rms, voiced)) return;
      if (s.turn && (s.playbackId || s.turn.pendingGate)) {
        // Quiet lead-ins can precede the first positive vote by more than
        // one block. Preserve the original, bounded eight-block onset.
        return startCandidate(s, s.pre);
      }
      s.room.votes.length=0;
      if (s.turn) {
        const onset=s.pre;
        cancelAnswer(s,true);
        s.pre=onset;
      }
    } else if (s.turn || tail) {
      remember(s, pcm, 8);
      s.interruptSamples = voiced ? s.interruptSamples + pcm.length : 0;
      // A tap still stops immediately. A new, distinct voice may also start
      // during the short echo tail; this is not a fixed post-reply mute.
      if (s.interruptSamples < (s.turn ? 5120 : 3072)) return;
      if (s.turn && (s.playbackId || s.turn.pendingGate)) return startCandidate(s, s.pre);
      if (s.turn) {
        const onset = s.pre;
        cancelAnswer(s, true);
        s.pre = onset;
      }
    } else if (!s.talking) {
      // Two extra blocks preserve the old preroll while we confirm onset.
      remember(s, pcm, 6);
      if (!idleOnset(s, data)) return;
    }
    if (!s.talking) {
      // During or just after playback, keep the existing acoustic checks.
      if (!normalIdle && !voiced) return;
      s.talking = true;
      const config = {is_speaking:true, wav_name:'home-chat', mode:'2pass', itn:true};
      if (s.playbackId) Object.assign(config, {playback_id:s.playbackId, playback_finished:true});
      s.ws.send(JSON.stringify(config));
      for (const part of s.pre) {
        if (!sendPcm(s, part)) return fail(s, '语音连接过慢，麦克风已关闭。');
      }
      s.pre.length = 0;
    } else if (!sendPcm(s, pcm)) {
      return fail(s, '语音连接过慢，麦克风已关闭。');
    }
    s.frames += data.length; s.quiet = voiced ? 0 : s.quiet + data.length;
    // Match the paired worklet's interruption endpoint (8 x 64 ms). Legacy
    // inputs without an echo reference retain their longer silence window.
    if (s.quiet >= (s.room && !turnDemo ? 8192 : 11200) || s.frames >= 16 * 16000) {
      if (turnDemo) s.stream.getAudioTracks().forEach(t => { t.enabled = false; });
      phase(s, 'recognize', '正在识别…', 30000, '语音识别超时，麦克风已关闭。');
      sendPcm(s, new Int16Array(0), true);
      s.ws.send(JSON.stringify({is_speaking:false}));
    }
  }
  // The relay, the conversation endpoint and audio preview can each return
  // a 403. An HTTP status alone is not evidence that this device is disabled.
  async function requestError(path, response) {
    const tts = path === 'api/tts/preview';
    const access = path === 'api/home-chat/access';
    const service = tts ? '语音合成' : access ? '对话权限验证' : 'AI 回复';
    if (response.status === 401) return '登录状态未确认，请刷新页面后重试。';
    if (response.status === 429) return service + '繁忙，请稍后再试。';
    if (response.status === 403) {
      if (tts) return '本次语音合成未获授权，请稍后再试。';
      // Only match known codes (or exact replies from older servers).
      // Never surface raw gateway HTML, error details or arbitrary messages.
      const type = response.headers?.get('Content-Type') || '';
      if (/^application\/json(?:;|$)/i.test(type)) {
        const data = await response.json().catch(() => null);
        const legacy = data && typeof data === 'object' && !('reason' in data);
        if (data?.reason === 'home_entry_required' ||
            (legacy && data.message === '请从本站首页开始对话。'))
          return '请从本站首页重新进入对话。';
        if (data?.reason === 'device_not_enabled' ||
            (legacy && data.message === '管理员尚未为这台设备开放语音对话。'))
          return '语音对话暂未开通。';
      }
      return access ? '暂时无法确认对话权限，请稍后再试。' : '本次对话请求未获授权，请稍后再试。';
    }
    return service + '暂时不可用，请稍后再试。';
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
    if (!response.ok) throw Error(await requestError(path, response));
    return response;
  }
  function streamError(item) {
    if (item?.stage === 'incomplete')
      return Object.assign(Error('回答未说完，请重试。'), {incomplete:true});
    return Error(item?.stage === 'voice' ? '语音暂时不可用，请重试。' : '对话模型暂时没有回应。');
  }
  // One frame parser for live SSE and for a proxy that rewrites the content
  // type. Unknown events, heartbeats and partial data are skipped, never shown.
  function sseFrame(block, allowOpening) {
    const event = /^event: *(\S+)/m.exec(block)?.[1];
    if (!event) return null;
    if (event === 'done') return {event};
    if (event !== 'sentence' && event !== 'error'
        && !(allowOpening && ['synthesizing','opening','audio','audio-end'].includes(event)))
      return null;
    const data = block.split(/\r?\n/).filter(x => x.startsWith('data:'))
      .map(x => x.slice(5)).join('\n');
    let item;
    try { item = data.trim() ? JSON.parse(data) : null; }
    catch (_) { throw Error('回复格式异常，请重试。'); }
    if (event === 'error') return {event, item};
    if (!item || typeof item !== 'object') throw Error('没有收到有效回复。');
    return {event, item};
  }
  async function* sentences(response, allowOpening, source = '', onDone) {
    // A relay may rewrite Content-Type. Do not buffer a whole SSE turn in
    // response.text() or drop its inline audio. Only the legacy JSON object
    // waits for EOF; both SSE paths use the same limits and mandatory done.
    let format = /^text\/event-stream(?:;|$)/i.test(response.headers.get('Content-Type') || '') ? 'sse' : '';
    if (!response.body) throw Error('没有收到有效回复。');
    const reader = response.body.getReader();
    const utf8 = new TextDecoder();
    let pending = '', bytes = 0, packets = 0, clauses = 0, legacyBytes = 0;
    let lastEvent = 'none';
    const noteFault = (error, kind) => {
      if (source === 'reply' || source === 'tts')
        error.voiceDiagnostic = {phase:source + '.' + kind, lastEvent};
      return error;
    };
    try {
      while (true) {
        let packet;
        try { packet = await reader.read(); }
        catch (error) {
          // A failed read is distinct from an application error event, and
          // from user-abort/role-loss. No response contents in diagnostics.
          if (source && format === 'sse' && error.name === 'TypeError') {
            error.streamTransport = {source, clauses};
            if (source === 'reply' && clauses) error.mainReplyEndedEarly = true;
            noteFault(error, 'read-failed');
          }
          throw error;
        }
        const {value, done} = packet;
        if (done) {
          if (format !== 'json') {
            const error = Error('回答中途断开，请重试。');
            if (source && format === 'sse') {
              error.streamEof = {source, clauses};
              if (source === 'reply' && clauses) error.mainReplyEndedEarly = true;
              noteFault(error, 'early-eof');
            }
            throw error;
          }
          let legacy;
          try { legacy = JSON.parse(pending + utf8.decode()); }
          catch (_) { throw Error('回复格式异常，请重试。'); }
          const text = typeof legacy?.text === 'string' ? legacy.text : legacy?.content;
          if (typeof text !== 'string' || !text.trim()) throw Error('没有收到有效回复。');
          yield {event:'sentence', text};
          return;
        }
        // Count text and optional opening media separately. 64 KiB
        // remains the limit on response text, including heartbeats.
        if (value.length > 2 * 1024 * 1024) throw Error('语音数据无效。');
        pending += utf8.decode(value, {stream:true});
        if (!format && pending.trimStart()) format = pending.trimStart()[0] === '{' ? 'json' : 'sse';
        if (format !== 'sse') {
          if ((legacyBytes += value.length) > 65536) throw Error('回答内容过长，请重试。');
          continue;
        }
        const blocks = pending.split(/\r?\n\r?\n/);
        pending = blocks.pop();
        if (pending.length > 65536) throw Error('回答内容过长，请重试。');
        let verifiedPreviewTerminal = false;
        for (const block of blocks) {
          const name = /^event: *(\S+)/m.exec(block)?.[1];
          if (name === 'audio' && allowOpening) {
            if (++packets > 268 || block.length > 13000) throw Error('语音数据无效。');
          } else if ((bytes += new TextEncoder().encode(block).length + 2) > 65536)
            throw Error('回答内容过长，请重试。');
          const packet = sseFrame(block, allowOpening);
          if (!packet) continue;
          lastEvent = packet.event;
          if (packet.event === 'done') { onDone?.(); return; }
          if (packet.event === 'error') {
            const error = streamError(packet.item);
            if (source === 'tts' && packet.item?.stage === 'voice') error.previewVoiceError = true;
            throw noteFault(error, 'explicit-error');
          }
          if (['sentence','opening'].includes(packet.event) && ++clauses > 128)
            throw Error('回答内容过长，请重试。');
          if (source === 'tts' && packet.event === 'audio-end' &&
              packet.item.final_pcm === 'verified-v1') verifiedPreviewTerminal = true;
          yield {...packet.item, event:packet.event};
        }
        if (verifiedPreviewTerminal) return;
      }
    } finally {
      reader.cancel().catch(() => {});
      reader.releaseLock();
    }
  }
  function playSentence(s, turn, audio, text) {
    const out = s.ctx.createBufferSource();
    out.buffer = audio; connectAnswer(s, out);
    s.play = out;
    s.tapOnly = s.aecOff || audio.sampleRate !== 16000 || audio.numberOfChannels > 2;
    phase(s, 'reply', s.textOnly ? presenterName + '正在回答…'
      : turnDemo ? '正在回答，结束后点一下继续'
      : s.tapOnly ? presenterName + '正在回答，点按打断'
      : presenterName + '正在回答，可直接插话', (audio.duration + 5) * 1000, '音频未能播放，麦克风已关闭。');
    say(turn, text);
    s.reference = {audio, start:s.ctx.currentTime, offset:0, rms:0};
    const ended = new Promise(resolve => {
      turn.finish = resolve;
      out.onended = () => {
        if (s === session && s.turn === turn && s.play === out) {
          speaker(s, true);
          endOfPlayout(s);
          s.play = null;
          out.disconnect();
          turn.heard += text;
          turn.completedAudio++;
          phase(s, 'prepare', '正在准备语音…', 30000, '语音播放超时，麦克风已关闭。');
        }
        resolve();
      };
    });
    out.start();
    return ended;
  }
  // Local diagnostics only. No transcript, audio or session identifiers.
  function audioTiming(turn, kind, values) {
    if (typeof CustomEvent === 'function') dlg.dispatchEvent(new CustomEvent('kunyu-home-voice-timing', {
      detail:{kind, elapsedMs:Math.round(performance.now() - turn.startedAt), ...values}
    }));
  }
  // Estimate once per clause. Ignore quiet 20 ms windows and never amplify
  // noise. A single factor across all packets and channels preserves dynamics
  // and keeps the rendered microphone reference identical to the output.
  function clauseGain(turn, audio) {
    let sum = 0, count = 0;
    for (let c=0; c<audio.numberOfChannels; c++) {
      const samples = audio.getChannelData(c);
      const end = Math.min(samples.length, 9600);
      for (let i=0; i+320<=end; i+=320) {
        const rms = level(samples, i, i+320);
        if (rms > .015) { sum += rms*rms; count++; }
      }
    }
    if (!count) return null;
    const rms = Math.sqrt(sum/count);
    if (!turn.referenceLevel) turn.referenceLevel = rms;
    return rms > turn.referenceLevel * 1.4 ? Math.max(.5, turn.referenceLevel / rms) : 1;
  }
  // The normal worklet pairs these sources with the microphone *as
  // rendered*, including silence and cancellation. Never simulate the echo
  // reference from received (but possibly unplayed) network packets.
  function pairedPlayer(s, turn, text, channels, seconds, prior) {
    const rate = 16000, width = channels * 2;
    if (!s.room || ![1,2].includes(channels) || !Number.isFinite(seconds) ||
        seconds < 0 || seconds > 20) throw Error('语音格式无效。');
    // One clock and one stop handle across clause boundaries. Queue the
    // next audio sample-accurately, but don't show/remember unplayed text.
    const player = s.play || {
      next:0, nodes:new Set(), waiting:new Map(),
      stop() { for (const node of this.nodes) node.stop(); },
      disconnect() { for (const node of this.nodes) node.disconnect(); this.nodes.clear(); }
    };
    const pending = [];
    let queued = 0, total = 0, first = 0, initial = 0, left = 0;
    let started = false, complete = false, partial = false, finish, gain, flushTimer;
    const played = new Promise(resolve => { finish = resolve; });
    const active = () => session === s && s.turn === turn && eligible();
    function ended() {
      if (!complete || left || !active() || s.play !== player) return;
      // Audio processing and delivery of JS end events have different
      // clocks. A late callback must not reorder history or drop a clause.
      prior.then(() => {
        if (!active() || s.play !== player || !player.waiting.delete(finish)) return;
        if (!partial) { turn.heard += text; turn.completedAudio++; }
        if (!player.waiting.size) {
          endOfPlayout(s);
          s.play = null;
          phase(s, 'prepare', '正在准备语音…', 30000, '语音播放超时，麦克风已关闭。');
        }
        finish();
      });
    }
    function flush(pace, due = false) {
      if (!queued || !active()) return;
      const reserve = Math.max(0, player.next - s.ctx.currentTime);
      // Avoid mutating the audio graph every 150 ms when already ahead.
      // Always flush before the reserve runs out, even if the network stalls.
      // Schedule received PCM roughly one second ahead so an already-playing
      // stream can ride through a brief delay on the main thread.
      if (started && !complete && !due && reserve > .6 && queued < 1.2 * rate) {
        flushTimer ??= setTimeout(() => {
          try { flush(null, true); }
          catch (_) { if (active()) fail(s, '音频未能播放，麦克风已关闭。'); }
        }, Math.max(0, reserve - 1)*1000);
        return;
      }
      clearTimeout(flushTimer);
      flushTimer = null;
      if (!started) {
        // A follow-up can keep arriving while the preceding audio plays.
        // For an unbounded WAV use the enforced 20 s cap as the worst case.
        const elapsed = (performance.now() - first) / 1000;
        const arrival = (total - initial) / Math.max(1, elapsed * rate);
        const supply = Number.isFinite(pace) ? Math.min(arrival, pace) : arrival;
        const horizon = seconds || 20;
        const enough = elapsed >= .45 &&
          queued / rate + (reserve + horizon) * supply * (seconds ? .85 : .93) >= horizon + .2;
        const cushion = elapsed >= .06 && supply >= 1.5 ? .45 : .6;
        if (!complete && (queued < cushion * rate || (supply < 1.08 && !enough))) return;
      }
      const audio = s.ctx.createBuffer(channels, queued, rate);
      const samples = Array.from({length:channels}, (_, c) => audio.getChannelData(c));
      let at = 0;
      for (const raw of pending) {
        for (let i=0; i<raw.length; i+=2) {
          const v = raw.charCodeAt(i) | (raw.charCodeAt(i+1)<<8);
          samples[at % channels][Math.floor(at / channels)] = (v >= 32768 ? v-65536 : v) / 32768;
          at++;
        }
      }
      pending.length = queued = 0;
      schedule(audio);
    }
    function schedule(audio) {
      if (gain == null) gain = clauseGain(turn, audio);
      if (gain && gain < 1) {
        for (let c=0; c<channels; c++) {
          const samples = audio.getChannelData(c);
          for (let i=0; i<samples.length; i++) samples[i] *= gain;
        }
      }
      const node = s.ctx.createBufferSource();
      node.buffer = audio;
      connectAnswer(s, node);
      // The render thread can be several quanta ahead of the control clock.
      // Reserve four 128-frame blocks at 16 kHz only at the start of a turn,
      // not for each sentence or after a network underrun.
      const lead = !player.next && !turn.heard ? .032 : .008;
      const start = Math.max(player.next, s.ctx.currentTime + lead);
      node.onended = () => { node.disconnect(); player.nodes.delete(node); left--; ended(); };
      // A rejected start has no onended callback. Do not leave an unplayable
      // source in the queue or announce its text before start succeeds.
      try { node.start(start); }
      catch (error) { node.disconnect(); throw error; }
      player.next = start + audio.duration;
      const gap = turn.playUntil ? Math.max(0, start - turn.playUntil) : 0;
      turn.playUntil = player.next;
      if (!started || gap > 1/rate) audioTiming(turn, started ? 'underrun' : 'clause', {
        startMs:Math.round(performance.now() - turn.startedAt + 1000*(start - s.ctx.currentTime)),
        gapMs:Math.round(gap*1000), bufferMs:Math.round((player.next - s.ctx.currentTime)*1000)
      });
      // Updating an existing entry for later PCM packets preserves clause order.
      player.waiting.set(finish, {played, end:player.next});
      player.nodes.add(node);
      left++;
      if (!started) {
        started = true;
        s.play = player;
        s.tapOnly = s.aecOff || s.ctx.sampleRate !== rate;
        turn.finish = () => {
          clearTimeout(flushTimer);
          for (const resolve of player.waiting.keys()) resolve();
          player.waiting.clear();
        };
        prior.then(() => {
          if (!active() || s.play !== player) return;
          phase(s, 'reply', turnDemo ? '正在回答，结束后点一下继续'
            : s.tapOnly ? presenterName + '正在回答，点按打断' : presenterName + '正在回答，可直接插话',
            35000, '音频未能播放，麦克风已关闭。');
          say(turn, text);
        });
      }
    }
    return {
      wave(audio) {
        complete = true;
        schedule(audio);
        return played;
      },
      // Transport loss must not chop PCM already scheduled on the device.
      // Never flush an incomplete prebuffer or remember it as a full clause.
      // A deliberate stop still settles this wait and stops every source.
      drain() {
        clearTimeout(flushTimer);
        if (!started) return prior;
        complete = partial = true;
        ended();
        return played;
      },
      append(data, pace) {
        const raw = atob(data);
        if (!raw.length || raw.length % width || raw.length > 2400 * width ||
            (total += raw.length/width) > 20*rate) throw Error('语音数据无效。');
        if (!first) { first = performance.now(); initial = total; }
        queued += raw.length/width; pending.push(raw);
        flush(pace);
      },
      end() {
        if (!total) throw Error('没有收到有效语音。');
        if (seconds && Math.abs(total - Math.round(seconds * rate)) > 1)
          throw Error('语音中途断开，请重试。');
        complete = true;
        flush();
        ended();
        return played;
      }
    };
  }
  async function answer(s, transcript) {
    // Some recognizers return only punctuation for a noise burst.
    if (!/[^\s\p{P}]/u.test(transcript)) return handoff(s, '没听清，请再说一次');
    clearVoiceDiagnostic();
    s.retryClause = null;
    const user = {role:'user',content:transcript.slice(0,1000)};
    showCaption('你', user.content);
    line('你', user.content);
    const turn = {abort:new AbortController(), history:[...s.history.slice(-6), user], heard:'', completedAudio:0,
      startedAt:performance.now()};
    // Retain complete pairs and stay within the relay's UTF-8 request limit.
    while (turn.history.length > 1 && new TextEncoder().encode(JSON.stringify(turn.history)).length > 23700)
      turn.history.splice(0, 2);
    s.turn = turn;
    s.playbackId = null;
    resetInput(s);  // fence out worklet blocks captured before this answer
    const active = () => session === s && s.turn === turn && eligible();
    phase(s, 'think', 'AI 正在想…', 35000, '对话模型超时，麦克风已关闭。');
    let playing = Promise.resolve(), opening, followup;
    let scheduled = Promise.resolve(), voiceError;
    let mainDone = false, latestPreview = 0, failedPreview = null;
    let speculative = null, acceptedHint = false;
    const stream = !!s.room && !navigator.connection?.saveData;
    async function preview(reply, requestTurn=turn) {
      const requested = performance.now();
      const body = {text:reply};
      if (stream) body.home_audio = 'pcm-v1';
      const tts = await post(requestTurn, 'api/tts/preview', body);
      if (stream && /^text\/event-stream(?:;|$)/i.test(tts.headers.get('Content-Type') || '')) {
        audioTiming(turn, 'stream', {waitMs:Math.round(performance.now() - requested)});
        return {response:tts};
      }
      const wav = await tts.arrayBuffer();
      audioTiming(turn, 'wav', {waitMs:Math.round(performance.now() - requested)});
      if (active()) return s.ctx.decodeAudioData(wav);
    }
    function cancelSpeculative() {
      if (!speculative) return;
      speculative.controller.abort();
      speculative.reader?.return().catch(() => {});
      speculative.release();
      speculative = null;
    }
    function beginSpeculative(value) {
      if (!previewEarly || acceptedHint || !stream || typeof value !== 'string' || !active()) return;
      const reply = plainReply(value);
      if (!reply || reply === BAD_REPLY || [...reply].length > 64) return;
      acceptedHint = true;
      const controller = new AbortController();
      const source = turn.abort.signal;
      const cancel = () => controller.abort();
      source.addEventListener('abort', cancel, {once:true});
      // Only bound speculative header wait. Once a response exists, the
      // normal validated player owns it and its stream watchdog remains.
      const deadline = setTimeout(cancel, 3000);
      const release = () => {
        clearTimeout(deadline);
        source.removeEventListener('abort', cancel);
      };
      const ready = preview(reply, {...turn, abort:controller}).then(audio => ({audio}), error => ({error}))
        .finally(() => clearTimeout(deadline));
      const record = {reply, release, controller, reader:null, usable:null};
      speculative = record;
      // The pre-reader owns this one reader and at most three frames. It
      // stops on the first valid matching PCM block; no unbounded clone/tee.
      ready.then(async ({audio}) => {
        if (!audio?.response || controller.signal.aborted) return;
        const reader = record.reader = sentences(audio.response, true, 'tts');
        const prefix = [];
        let channels = 0, delivered = false;
        try {
          for (let i = 0; i < 3; i++) {
            const {value:part, done} = await reader.next();
            if (done || controller.signal.aborted) return;
            if (part.event === 'synthesizing' && !i) prefix.push(part);
            else if (part.event === 'opening' && !channels && part.text === reply &&
                     (part.channels === 1 || part.channels === 2) && part.seconds > 0 && part.seconds <= 20) {
              channels = part.channels; prefix.push(part);
            } else if (part.event === 'audio' && channels) {
              const bytes = atob(part.samples).length, width = channels * 2;
              if (bytes <= 0 || bytes % width || bytes > width * 2400) return;
              prefix.push(part);
              record.usable = {audio:{response:audio.response, events:(async function*() {
                try { yield* prefix; yield* reader; }
                finally { await reader.return(); }
              })()}};
              delivered = true;
              return;
            } else return;
          }
        } finally {
          if (!delivered) await reader.return();
        }
      }).catch(() => {});
    }
    async function schedulePreview(reply, ready) {
      const {audio, error} = await ready;
      if (!active()) return;
      if (error) throw error;
      if (audio.response) {
        // Only the ordered consumer writes PCM into the shared player. A
        // faster successor can receive headers but cannot overtake this one.
        if (s.play && !s.play.nodes) await playing;
        if (!active()) return;
        let ended = false, hasDeclaredDuration = false;
        try {
          for await (const part of (audio.events || sentences(audio.response, true, 'tts'))) {
            if (!active()) return;
            if (ended) throw Error('语音数据无效。');
            if (part.event === 'synthesizing' && !followup) continue;
            if (part.event === 'opening' && !followup && part.text === reply) {
              followup = pairedPlayer(s, turn, reply, part.channels, part.seconds, playing);
              hasDeclaredDuration = part.seconds > 0;
            } else if (part.event === 'audio' && followup) {
              followup.append(part.samples, part.pace);
            } else if (part.event === 'audio-end' && followup) {
              if (part.final_pcm === 'verified-v1' && !hasDeclaredDuration)
                throw Error('语音数据无效。');
              playing = followup.end();
              if (Number.isFinite(part.synthesis_ms)) {
                audioTiming(turn, 'synthesis', {durationMs:part.synthesis_ms});
              }
              followup = null;
              ended = true;
            } else throw Error('语音数据无效。');
          }
        } catch (error) {
          // A preview describes exactly one bounded clause. A valid audio-end
          // with the declared PCM duration already verified is authoritative
          // for that clause, even if only its trailing done frame is lost.
          // The model's full reply still requires its own explicit done.
          const fault = error.streamEof || error.streamTransport;
          if (!ended || !hasDeclaredDuration || fault?.source !== 'tts' || !active()) {
            // No opening/capture means no samples from this phrase could have played.
            if (active() && !ended && !followup && (fault?.source === 'tts' || error.previewVoiceError))
              error.previewUnheard = true;
            throw error;
          }
          audioTiming(turn, 'tts-trailer-missing', {source:'tts', transport:!!error.streamTransport});
        }
        if (!ended) throw Error('语音中途断开，请重试。');
        return;
      }
      if (s.room && (!s.play || s.play.nodes) && audio.sampleRate === 16000 &&
          audio.numberOfChannels <= 2 && audio.duration <= 20) {
        playing = pairedPlayer(s, turn, reply, audio.numberOfChannels, audio.duration, playing).wave(audio);
      } else {
        // Legacy unpaired worklets still need one explicit speaker reference.
        await playing;
        if (active()) playing = playSentence(s, turn, audio, reply);
      }
    }
    try {
      const request = {messages:turn.history, reply_mode:'continuous'};
      turn.pendingGate = !!s.room && !turnDemo;
      if (turn.pendingGate) request.playback_gate = 'v1';
      if (stream) { request.opening_audio = 'wav-v1'; if (previewEarly) request.preview_prefetch = 'v1'; }
      const response = await post(turn, 'api/home-chat/turn', request);
      if (!active()) return;
      const gate = request.playback_gate && response.headers.get('X-Kunyu-Playback-Id');
      if (gate && /^[0-9a-f]{32}$/.test(gate)) s.playbackId = gate;
      turn.pendingGate = false;
      if (s.candidate) openCandidate(s);
      let length = 0, inline = stream ? 2 : 0;
      for await (const {event, text, channels, seconds, samples, pace, prefetch_text} of sentences(response, stream, 'reply',
        () => { mainDone = true; })) {
        if (!active()) return;
        if (opening) {
          if (!inline && event === 'audio') beginSpeculative(prefetch_text);
          if (event === 'audio') opening.append(samples, pace);
          else if (event === 'audio-end') { playing = opening.end(); opening = null; }
          else throw Error('语音中途断开，请重试。');
          continue;
        }
        if (event === 'synthesizing' && inline) {
          if (!s.play) phase(s, 'prepare', '正在生成语音…', 30000, '语音播放超时，麦克风已关闭。');
          continue;
        }
        if (event && event !== 'sentence' && (event !== 'opening' || !inline))
          throw Error('语音数据无效。');
        if (typeof text !== 'string' || !text.trim() || (length += [...text].length) > 2000)
          throw Error('没有收到有效回复。');
        const reply = plainReply(text);
        if (!reply) throw Error('没有收到有效回复。');
        if (reply === BAD_REPLY) {
          mark(turn, '回复格式异常');
          throw Error('回复格式异常，请重试。');
        }
        if (!s.play && s.phase !== 'prepare') phase(s, 'prepare', '正在准备语音…', 30000, '语音播放超时，麦克风已关闭。');
        if (event === 'opening') {
          inline--;
          opening = pairedPlayer(s, turn, reply, channels, seconds, playing);
          continue;
        }
        inline = 0;
        // Only overlap synthesis once playback is underway. Reserve one slot
        // for the outstanding WAV and bound short phrases as well as seconds.
        const player = s.play;
        if (!player?.waiting || player.waiting.size >= 5 ||
            player.next - s.ctx.currentTime >= 12) await scheduled;
        if (!active()) return;
        if (voiceError) throw voiceError;
        while (player?.waiting?.size > 2) {
          const current = player.waiting.values().next().value;
          if (player.waiting.size < 6 && player.next - current.end < 12) break;
          await current.played;
          if (!active()) return;
        }
        // Start the next request before waiting for the previous one. Consume
        // even an early failure in sentence order, without delaying the first
        // playable WAV until the model sends another sentence or closes SSE.
        const match = speculative?.usable && speculative.reply === reply ? speculative : null;
        if (!match) cancelSpeculative();
        const ordinary = () => preview(reply).then(audio => ({audio}), error => ({error}));
        const ready = match ? Promise.resolve(match.usable) : ordinary();
        await scheduled;
        if (!active()) return;
        if (voiceError) throw voiceError;
        if (match) speculative = null; // Ordered consumer owns this exact preview now.
        const previewNumber = ++latestPreview;
        const consume = async () => {
          if (!match) return schedulePreview(reply, ready);
          const early = await ready;
          if (!early.error) {
            try { return await schedulePreview(reply, early); }
            catch (error) {
              if (!error.previewUnheard) throw error;
            }
          }
          // Normal request once, only for an authoritative sentence whose
          // speculative transport did not create a clip or queue samples.
          if (active() && !turn.abort.signal.aborted) {
            match.controller.abort();
            return schedulePreview(reply, ordinary());
          }
        };
        scheduled = consume().finally(() => match?.release()).catch(error => {
          voiceError = error;
          if (error.previewUnheard) failedPreview = {reply, previewNumber};
          turn.abort.abort(); // wake a pending SSE read and cancel any successor
        });
      }
      await scheduled;
      if (voiceError) throw voiceError;
      if (opening) throw Error('语音中途断开，请重试。');
      await playing;
      if (!active()) return;
      if (!turn.heard) throw Error('没有收到有效回复。');
      s.history = [...turn.history,{role:'assistant', content:turn.heard}];
      s.turn = null;
      handoff(s, '回答完毕，麦克风已暂停');
    } catch (error) {
      cancelSpeculative();
      // A failed speculative next sentence must not cut off good audio.
      // Explicit stop, role loss and interruption still settle this immediately.
      await scheduled;
      if (voiceError) error = voiceError;
      const partial = opening || followup;
      await (partial ? partial.drain() : playing);
      if (!active()) return;
      // A complete spoken clause is a safe handoff point after an explicit
      // incomplete reply or an early EOF on the main reply stream. A broken
      // audio stream, partial clause, and auth/network errors still fail closed.
      setVoiceDiagnostic(error.voiceDiagnostic, turn.completedAudio);
      const fault = error.streamEof || error.streamTransport;
      if (fault) audioTiming(turn, error.streamTransport ? 'stream-read-fault' : 'stream-eof',
        {...fault, heardCompleteClause: !!turn.heard, hasPartialAudio: !!partial});
      // Only the last sentence of a fully received main reply can be retried.
      // The failed preview must never have entered an audio clip at all.
      if (mainDone && retryClause && !turnDemo && !partial && turn.heard &&
          failedPreview?.previewNumber === latestPreview) {
        const {reply} = failedPreview;
        s.turn = null;
        s.retryClause = async () => {
          if (session !== s || s.turn || !eligible()) return;
          turn.abort = new AbortController();
          s.turn = turn;
          resetInput(s);
          phase(s, 'prepare', '正在重试这一句…', 30000, '这句语音仍未能播放，请重试对话。');
          try {
            await schedulePreview(reply, {audio:await preview(reply)});
            await playing;
            if (!active()) return;
            s.history = [...turn.history,{role:'assistant', content:turn.heard}];
            s.turn = null;
            handoff(s, '回答完毕，麦克风已暂停');
          } catch (_) {
            if (followup) await followup.drain();
            if (active()) fail(s, '这句语音仍未能播放，请重试对话。');
          }
        };
        handoff(s, '有一句没播出来，可以重试这一句');
        if (!s.candidate && !s.recovering) status.textContent = '有一句没播出来，可以重试这一句';
        return;
      }
      const endedEarly = error.mainReplyEndedEarly === true;
      if ((error.incomplete || endedEarly) && !partial && turn.heard) {
        mark(turn, '未说完');
        s.history = [...turn.history,{role:'assistant', content:turn.heard}];
        s.turn = null;
        handoff(s, '回答未说完，麦克风已暂停');
        if (!turnDemo && !s.candidate && !s.recovering) status.textContent =
          endedEarly ? '回答中途断开，可以说“继续”' : '回答未说完，可以说“继续”';
        return;
      }
      if (turn.line && !turn.line.mark) mark(turn, '未播完');
      fail(s, error.name === 'Error' ? error.message : '这一轮对话未能完成。');
    } finally {
      cancelSpeculative();
    }
  }
  function connectRecognition(s) {
    if (session !== s || !eligible()) return sync();
    const url = localUrl('api/asr?home_chat=1');
    url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const ws = s.ws = new WebSocket(url);
    const current = () => session === s && s.ws === ws;
    function lost(event) {
      if (!current()) return;
      s.ws = null;
      clearTimeout(s.asrTimer);
      clearTimeout(s.stableTimer);
      ws.onclose = ws.onerror = ws.onmessage = null;
      ws.close();
      if (!eligible()) return sync();
      if (!s.connected || turnDemo || event?.code === 1008 || event?.code >= 4000)
        return fail(s, '语音识别连接已断开。');
      // Never replay an interrupted utterance. Keep the answer, audio clock,
      // echo reference and conversation history independent of this socket.
      s.repeat ||= s.talking || s.phase === 'recognize';
      clearCandidate(s);
      resetInput(s);
      s.stream.getAudioTracks().forEach(t => { t.enabled = false; });
      const delay = [400, 1000, 2200][s.attempts++];
      if (!delay) {
        s.asrFailed = true;
        if (!s.turn) return fail(s, '语音识别未能恢复，请重新开始。');
        status.textContent = '语音识别已暂停，回答继续播放';
        return;
      }
      s.recovering = true;
      if (s.turn) status.textContent = '语音识别重连中，回答继续播放';
      else phase(s, 'reconnect', '正在重新连接语音识别…');
      s.asrTimer = setTimeout(() => connectRecognition(s), delay);
    }
    if (s.recovering) s.asrTimer = setTimeout(lost, 4500);
    ws.onclose = lost;
    ws.onopen = () => {
      if (!current()) return;
      if (!eligible()) return sync();
      clearTimeout(s.asrTimer);
      if (s.recovering) {
        s.recovering = false;
        resetInput(s);
        s.stream.getAudioTracks().forEach(t => { t.enabled = true; });
        s.stableTimer = setTimeout(() => { s.attempts = 0; }, 10000);
      }
      s.connected = true;
      if (s.turn) status.textContent = s.label;
      else {
        listen(s);
        if (s.repeat) status.textContent = '已重新连接，请再说一次';
      }
      s.repeat = false;
    };
    ws.onmessage = async event => {
      if (!current() || (!s.candidate && s.phase !== 'recognize')) return;
      try {
        let value;
        try { value = JSON.parse(event.data); }
        catch (error) {
          if (!s.candidate) throw error;
          return s.candidate.waiting && dismissCandidate(s);
        }
        if (value?.action === 'continue' && !s.candidate) {
          // 服务器觉得这一句可能还没说完：不结束、不转写；重置静音计数
          // 继续收音（同一段音频接着送，服务器保留已收到的缓冲区）。
          s.quiet = 0;
          phase(s, 'listen', '请继续说…');
          return;
        }
        if (!value?.is_final) return;
        if (value.candidate_id !== undefined || value.playback_id !== undefined)
          return await candidateResult(s, value);
        if (s.candidate) return s.candidate.waiting && dismissCandidate(s);
        if (value.error) throw Error('没有成功识别这段语音。');
        await answer(s, String(value.text || '').trim());
      } catch (_) { fail(s, '没有成功识别这段语音，请重新开始。'); }
    };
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
  async function sendText(raw) {
    const text = String(raw || '').trim();
    if (!text || turnDemo || !eligible()) return false;
    if (session) {
      const s = session;
      if (!s.ctx || ['start', 'access', 'permission', 'audio', 'connect'].includes(s.phase))
        return false;
      if (s.turn) cancelAnswer(s, true);
      if (session !== s || !eligible()) return false;
      retry.hidden = true;
      answer(s, text);
      return true;
    }
    const s = {abort:new AbortController(), history:[], rendered:[], attempts:0, textOnly:true};
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) throw Error('audio unavailable');
      s.ctx = new Ctx({sampleRate:16000});
      if (s.ctx.resume) await s.ctx.resume();
      if (!s.ctx || (s.ctx.state && s.ctx.state !== 'running')) throw Error('audio blocked');
    } catch (_) {
      if (dlg.dataset) dlg.dataset.callPhase = 'error';
      status.textContent = '无法播放语音，请检查浏览器声音设置后重试。';
      retry.hidden = false; retry.disabled = false;
      syncControls();
      return false;
    }
    clearVoiceDiagnostic();
    if (!dlg.open) dlg.showModal();
    session = s;
    if (caption) caption.textContent = '';
    retry.hidden = true;
    syncControls();
    phase(s, 'idle', '正在准备回答…');
    answer(s, text);
    return true;
  }
  async function submitComposer(event) {
    event?.preventDefault?.();
    if (textSending) return;
    const text = textInput?.value || '';
    if (!text.trim()) return;
    textSending = true;
    try {
      const sent = await sendText(text);
      if (sent && textInput) textInput.value = '';
    } finally {
      textSending = false;
      syncControls();
    }
  }
  composer?.addEventListener('submit', submitComposer);
  textInput?.addEventListener('input', syncComposer);
  for (const button of suggestionButtons) {
    button.addEventListener('click', event => {
      if (!event.isTrusted || turnDemo || textSending) return;
      textSending = true;
      Promise.resolve(sendText(button.textContent || '')).finally(() => {
        textSending = false;
        syncControls();
      });
    });
  }

  async function start(event) {
    if (turnDemo && !event?.isTrusted) return;
    if (session || !eligible() || entry.disabled || entryBusy) return;
    clearVoiceDiagnostic();
    retry.hidden = true;
    // Restart keeps the visible transcript only. Never re-submit the failed
    // question, or carry over its model history into the new session.
    if (!dlg.open) {
      if (!await ensureAvailable() || session || !eligible()) return;
      log.replaceChildren(); log.closest?.('details')?.removeAttribute('open');
      updateTranscriptCount();
      if (textInput) textInput.value = '';
      dlg.showModal();
      syncControls();
    }
    const s = {abort:new AbortController(),history:[],rendered:[],attempts:0}; session = s;
    if (caption) caption.textContent = '';
    syncControls();
    // A second tap or a fast close/reopen cannot skip output isolation.
    if (turnDemo && performance.now() < demoReadyAt) {
      afterPlayout(s, () => {
        stop();
        status.textContent = '现在可以重新开始对话';
        dlg.dataset.callPhase = 'idle';
        retry.hidden = false;
      });
      return;
    }
    phase(s, 'start', '请允许使用麦克风…', 30000, '未能开启麦克风，请检查授权后重试。');
    try {
      if (turnDemo && !nextTurn) throw Error('页面版本已更新，请刷新页面。');
      if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia || !window.AudioWorkletNode)
        throw Error('请使用支持麦克风的浏览器，通过 HTTPS 打开。');
      s.ctx = new AudioContext({sampleRate:16000});
      const unlocked = s.ctx.resume(); unlocked.catch(() => {});
      phase(s, 'access', '正在确认对话权限…', 8000, '无法连接对话服务。');
      const access = await post(s, 'api/home-chat/access');
      if ((await access.json().catch(() => null))?.available !== true)
        throw Error('暂时无法确认对话权限，麦克风未开启。');
      if (session !== s) return;
      if (!eligible()) { sync(); return; }
      const requestMic = async () => {
        if (meetingPage()) {
          phase(s, 'access', '正在确认会议状态…');
          if (!await refreshMeeting(true))
            throw Error('无法确认会议状态，麦克风未开启。请重试。');
          if (session !== s || !eligible()) throw Error('麦克风已关闭。返回后可重新开始。');
        }
        phase(s, 'permission', '请允许使用麦克风…', 30000, '未能开启麦克风，请检查授权后重试。');
        return navigator.mediaDevices.getUserMedia({video:false,audio:{channelCount:1,echoCancellation:true,noiseSuppression:true}});
      };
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
      s.stream = stream;
      // 'remote-only' covers WebRTC receivers, not our local WebAudio TTS.
      const aec = stream.getAudioTracks()[0]?.getSettings?.()?.echoCancellation;
      s.aecOff = aec === false || aec === 'remote-only';
      stream.getAudioTracks().forEach(t => t.onended = () => fail(s,'麦克风已断开。'));
      phase(s, 'audio', '正在开启语音…', 10000, '音频未能启动。请点「重新开始」再试。');
      if (s.ctx.state === 'running') await unlocked; else await s.ctx.resume();
      if (session !== s) return;
      if (s.ctx.state !== 'running') throw Error('音频未能启动。请点「重新开始」再试。');
      // The system permission sheet can outlive a meeting start. Recheck alongside
      // worklet setup, before attaching the stream or opening an ASR connection.
      const [idle] = await Promise.all([refreshMeeting(true),
        s.ctx.audioWorklet.addModule(localUrl('assets/js/home-voice-input.js?v=20261213-paired2'))]);
      if (session !== s) return;
      if (!idle || !eligible()) throw Error('无法确认会议状态，麦克风已关闭。请重试。');
      s.source = s.ctx.createMediaStreamSource(stream);
      s.input = new AudioWorkletNode(s.ctx, 'home-voice-input', {numberOfInputs:2, channelCount:2, channelCountMode:'clamped-max', processorOptions:{paired:true}});
      s.source.connect(s.input); const sink = s.ctx.createGain(); sink.gain.value = 0;
      s.input.connect(sink).connect(s.ctx.destination);
      s.input.port.onmessage = event => {try {frame(s,event.data.samples || event.data,event.data.output,event.data.at);} catch (_) {fail(s,'语音连接已断开。');}};
      phase(s, 'connect', '正在连接语音识别…', 10000, '语音识别未连接，麦克风已关闭。');
      connectRecognition(s);
    } catch (e) {
      const errors = {NotAllowedError:'未获得麦克风权限，可在地址栏允许后重试。',NotFoundError:'未找到麦克风。',NotReadableError:'麦克风正被占用。'};
      const reason = errors[e.name] || (e.name === 'Error' ? e.message : '未能开启语音对话。');
      if (reason === '语音对话暂未开通。') { availability = 'no'; renderEntry(); }
      fail(s, reason);
    }
  }
  entry.addEventListener('click', start); retry.addEventListener('click', start);
  interrupt?.addEventListener('click', () => {
    if (session?.turn && eligible()) cancelAnswer(session, true);
  });
  stopBtn?.addEventListener('click', () => close(true));
  closeBtn?.addEventListener('click', () => close(true));
  dlg.addEventListener('cancel', event => { event.preventDefault(); close(true); });
  dlg.addEventListener('close', () => {
    if (!dlg.open) stop();
    if (restoreFocus) { restoreFocus = false; focusEntry(); }
    syncControls();
  });
  window.addEventListener('pagehide', () => close(false));
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) refreshMeeting();
    sync();
  });
  document.addEventListener('fullscreenchange', sync);
  window.addEventListener('kunyu-stage-media-standby', () => { viewer = true; granted = false; sync(); });
  window.addEventListener('kunyu-stage-media-granted', () => { viewer = false; granted = true; refreshMeeting(); sync(); });
  window.addEventListener('kunyu-stage-home-restored', () => {
    if (!viewer || window.ShowAgent?.isDisplay?.() !== false) return;
    viewer = false;
    // 先重新确认会议状态；请求失败仍隐藏入口。点击时照常单独检查麦克风准入。
    meetingRunning = true;
    refreshMeeting(true);
    sync();
  });
  window.addEventListener('kunyu-show-meeting-state', event => {
    const detail = event && event.detail || {};
    if (typeof detail.running === 'boolean') meetingRunning = detail.running;
    sync();
  });
  window.addEventListener('kunyu-local-output-changed', sync);
  window.addEventListener('kunyu-output-silent-changed', sync);
  const observer = new MutationObserver(sync);
  observer.observe(document.body, {attributes:true,attributeFilter:['class','data-show-scene']});
  const overlay = document.getElementById('meetingPhaseOverlay');
  if (overlay) observer.observe(overlay, {attributes:true,attributeFilter:['hidden']});
  const blackout = document.getElementById('showBlackout');
  if (blackout) observer.observe(blackout, {attributes:true,attributeFilter:['hidden','style']});
  syncControls();
  sync();
  pollMeeting();
})();
