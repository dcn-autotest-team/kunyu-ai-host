/* Private homepage conversation. No show, host, meeting or audience-output commands. */
(() => {
  'use strict';
  const entry = document.getElementById('homeVoiceStart'), dlg = document.getElementById('homeVoiceChat');
  if (!entry || !dlg) return;
  const status = dlg.querySelector('[role=status]'), log = dlg.querySelector('[role=log]');
  const retry = dlg.querySelector('[data-retry]'), home = entry.parentElement;
  const interrupt = dlg.querySelector('[data-interrupt]');
  const q = new URLSearchParams(location.search), localUrl = path => new URL(path, location.href);
  // Explicit comparison only. Starting a private call authorizes the
  // first turn, never any of the following turns in the event demo.
  const turnDemo = q.get('voice_turn_demo') === '1';
  const nextTurn = dlg.querySelector('[data-next-turn]');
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
    cancelAnswer(s);
    s.reference = null; s.rendered.length = 0; s.pre = [];
    if (interrupt) interrupt.hidden = true;
    if (nextTurn) nextTurn.hidden = true;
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
    if (nextTurn) nextTurn.hidden = !turnDemo || key !== 'ready';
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
    if (turnDemo) s.captureFrom = s.ctx.currentTime;
    s.interruptSamples = 0; s.pre = []; s.frames = 0; s.quiet = 0; s.talking = false; s.pcm = null; s.pcmFill = 0;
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
  function cancelAnswer(s, continuing = false) {
    const turn = s.turn;
    if (!turn) return;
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
      if (turn.line) turn.line.appendData(marker);
      // Never teach the next turn that an unheard, queued sentence was spoken.
      s.history = [...turn.history, {role:'assistant', content:(turn.heard + marker).slice(0, 1000)}];
      handoff(s, '已打断，麦克风已暂停');
    }
  }
  function frame(s, data, at) {
    if (s !== session || document.hidden || (!s.turn && s.phase !== 'listen')) return;
    if (!eligible()) return sync();
    if (turnDemo) {
      if (s.turn) {
        // No VAD, pre-roll or ASR while thinking, playing, or between sentences.
        if (s.play) wings(speaker(s));
        return;
      }
      // A delayed worklet message may straddle the trusted capture boundary.
      // Keep only samples from the newly authorized turn, not queued echoes.
      if (!Number.isFinite(at)) return fail(s, '语音输入版本已更新，请刷新页面。');
      const stale = Math.ceil((s.captureFrom - at) * s.ctx.sampleRate);
      if (stale >= data.length) return;
      if (stale > 0) data.fill(0, 0, stale);
    }
    const rms = level(data), playbackRms = speaker(s);
    if (s.play) wings(playbackRms);
    else if (!s.turn) wings(rms);
    const tail = !s.turn && !s.talking && s.rendered.length > 0;
    const threshold = s.turn ? Math.min(.045, Math.max(.022, playbackRms * .30)) : .012;
    const voiced = rms > threshold;
    const reject = s.play && s.tapOnly ? 'echo' :
      !s.talking && rms > .012 && speakerMatch(s, data, rms);
    const pcm = new Int16Array(data.length);
    if (reject !== 'echo') {
      for (let i = 0; i < data.length; i++)
        pcm[i] = Math.round(Math.max(-1, Math.min(1, data[i])) * 32767);
    }
    if (reject) {
      // One uncertain frame may contain a word onset. Keep it locally only
      // until the next frame. Never carry a run of echo into a new ASR turn.
      s.interruptSamples = Math.max(0, s.interruptSamples - data.length);
      if (!s.interruptSamples) s.pre.length = 0;
      if (s.interruptSamples || (reject === 'mixed' && !s.tapOnly)) remember(s, pcm, 8);
      return;
    }
    if (s.turn || tail) {
      remember(s, pcm, 8);
      s.interruptSamples = voiced ? s.interruptSamples + pcm.length : 0;
      // A tap still stops immediately. A new, distinct voice may also start
      // during the short echo tail; this is not a fixed post-reply mute.
      if (s.interruptSamples < (s.turn ? 5120 : 3072)) return;
      if (s.turn) {
        const onset = s.pre;
        cancelAnswer(s, true);
        s.pre = onset;
      }
    } else if (!s.talking) {
      remember(s, pcm, 4);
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
      if (turnDemo) s.stream.getAudioTracks().forEach(t => { t.enabled = false; });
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
    s.tapOnly = s.aecOff || audio.sampleRate !== 16000 || audio.numberOfChannels > 2;
    phase(s, 'reply', turnDemo ? '正在回答，结束后点双翼说话' : s.tapOnly ? '鲲语正在回答，点按打断' : '鲲语正在回答，可直接插话', (audio.duration + 5) * 1000, '音频未能播放，麦克风已关闭。');
    if (!turn.line) turn.line = line('鲲语', '');
    turn.line.appendData(text);
    log.scrollTop = log.scrollHeight;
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
          phase(s, 'prepare', '正在准备语音…', 30000, '语音播放超时，麦克风已关闭。');
        }
        resolve();
      };
    });
    out.start();
    return ended;
  }
  async function answer(s, transcript) {
    if (!transcript) return handoff(s, '没听清，请再说一次');
    const user = {role:'user',content:transcript.slice(0,1000)};
    line('你', user.content);
    const turn = {abort:new AbortController(), history:[...s.history.slice(-6), user], heard:''};
    s.turn = turn; s.pre = []; s.talking = false; s.interruptSamples = 0;
    const active = () => session === s && s.turn === turn && eligible();
    phase(s, 'think', 'AI 正在想…', 35000, '对话模型超时，麦克风已关闭。');
    let playing = Promise.resolve();
    try {
      const response = await post(turn, 'api/home-chat/turn', {messages:turn.history});
      if (!active()) return;
      let length = 0;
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
      handoff(s, '回答完毕，麦克风已暂停');
    } catch (error) {
      // A failed speculative next sentence must not cut off good audio.
      // Explicit stop, role loss and interruption still settle this immediately.
      await playing;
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
  async function start(event) {
    if (turnDemo && !event?.isTrusted) return;
    if (session || !eligible()) return;
    retry.hidden = true; log.replaceChildren(); log.closest?.('details')?.removeAttribute('open');
    if (!dlg.open) dlg.showModal();
    const s = {abort:new AbortController(),history:[],rendered:[]}; session = s;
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
      if (turnDemo && (await access.json()).available !== true)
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
        s.ctx.audioWorklet.addModule(localUrl('assets/js/home-voice-input.js?v=20261213-clock1'))]);
      if (session !== s) return;
      if (!idle || !eligible()) throw Error('无法确认会议状态，麦克风已关闭。请重试。');
      s.source = s.ctx.createMediaStreamSource(stream);
      s.input = new AudioWorkletNode(s.ctx, 'home-voice-input', {processorOptions:{clock:turnDemo}});
      s.source.connect(s.input); const sink = s.ctx.createGain(); sink.gain.value = 0;
      s.input.connect(sink).connect(s.ctx.destination);
      s.input.port.onmessage = ({data}) => {
        try { frame(s, data.samples || data, data.at); }
        catch (_) { fail(s, '语音连接已断开。'); }
      };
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
