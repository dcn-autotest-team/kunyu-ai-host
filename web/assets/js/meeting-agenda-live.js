/* Agenda live adapter: turn an authored cue into a real stage utterance and
 * only report completion after the SAME utterance was observed finishing.
 *
 * Kept dependency-free (no fetch, no DOM, no timers besides setTimeout) so the
 * channel choice and the finish observer can be unit-tested with node.
 */
(function (root, build) {
  'use strict';
  const api = build();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.KunyuMeetingAgendaLive = api;
}(globalThis, function () {
  'use strict';

  const LIVE_STATES = ['discussing', 'closing'];
  const AVATAR_SCENES = ['avatar_live', 'lower_third'];

  // Where a cue can actually be spoken:
  //   host      — a meeting is running, so manual lines go through the meeting
  //               host channel (they are also kept in the minutes).
  //   say_text  — no meeting, but the digital human is on screen, so show
  //               control speaks it and keeps the lip sync.
  //   none      — the avatar is covered (full-screen material / standby / black),
  //               so there is no utterance we can watch finish.
  function channelFor(show, host) {
    const brain = host && host.brain;
    if (brain && LIVE_STATES.indexOf(brain.state) >= 0) return 'host';
    const st = show || {};
    const avatar = st.avatar || {};
    const graphic = st.graphic && st.graphic.program;
    const scene = (st.program && st.program.scene) || '';
    const covered = (!!graphic && graphic.layout === 'full') ||
      (!!scene && AVATAR_SCENES.indexOf(scene) < 0);
    if (!avatar.sessionid || avatar.desired !== 'connected' || covered) return 'none';
    return 'say_text';
  }

  function waitUntil(read, signal, accept, timeoutMs, intervalMs) {
    return new Promise((resolve, reject) => {
      let done = false, timer = 0;
      const finish = (error, value) => {
        if (done) return;
        done = true;
        if (timer) clearTimeout(timer);
        if (signal) signal.removeEventListener('abort', abort);
        if (error) reject(error); else resolve(value);
      };
      const abort = () => finish(new Error('正式主持已停止。'));
      if (signal && signal.aborted) { abort(); return; }
      if (signal) signal.addEventListener('abort', abort, { once: true });
      const deadline = Date.now() + Math.max(1, timeoutMs);
      const tick = async () => {
        if (done) return;
        let value = null;
        try { value = await read(); } catch (_) { value = null; }
        if (done) return;
        if (accept(value)) { finish(null, value); return; }
        if (Date.now() >= deadline) { finish(new Error('等待播报回执超时。')); return; }
        timer = setTimeout(tick, Math.max(1, intervalMs));
      };
      tick();
    });
  }

  /* Wait for silence BEFORE sending, so the true→false we later observe cannot
   * belong to the previous cue (or to the meeting host's own line). */
  async function waitIdle(read, signal, opts) {
    const o = Object.assign({ timeoutMs: 30000, intervalMs: 500 }, opts || {});
    await waitUntil(read, signal, value => value === false, o.timeoutMs, o.intervalMs);
    return true;
  }

  /* Observe a whole utterance: first wait for the line to start (true), then
   * for it to end (false). */
  async function waitSpeaking(read, signal, opts) {
    const o = Object.assign({
      startTimeoutMs: 9000,
      tailTimeoutMs: 60000,
      intervalMs: 500
    }, opts || {});
    await waitUntil(read, signal, value => value === true, o.startTimeoutMs, o.intervalMs);
    await waitUntil(read, signal, value => value === false, o.tailTimeoutMs, o.intervalMs);
    return true;
  }

  return Object.freeze({ channelFor, waitIdle, waitSpeaking, LIVE_STATES });
}));
