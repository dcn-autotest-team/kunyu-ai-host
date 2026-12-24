(function (root, build) {
  'use strict';
  const api = build();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.KunyuMeetingAgenda = api;
}(globalThis, function () {
  'use strict';

  // No transport or persistence here. Only an adapter that observed the SAME
  // utterance finishing may return completed:true. "Accepted"/"applied" is not enough.
  function createRunner({guard, speak, stop, onState = () => {}, autoAdvance = false} = {}) {
    if ([guard, speak, stop, onState].some(fn => typeof fn !== 'function')) {
      throw new TypeError('议程运行器缺少控制或播报接口。');
    }
    let phase = 'idle', cues = [], ledger = [], index = 0, runId = null, epoch = 0;
    let active = null, reason = '', stopState = 'none', resumeIndex = null, auto = autoAdvance === true;
    const allowed = () => { try { return guard() === true; } catch (_) { return false; } };
    const validStop = () => stopState === 'none' || stopState === 'confirmed';
    const getState = () => ({
      phase, runId, index, currentId: cues[index]?.id ?? null, currentCue: cues[index] || null,
      ledger: ledger.map(row => ({...row})), reason, stopState,
      canResume: phase === 'taken-over' && validStop()
    });
    const emit = () => onState(getState());
    const pendingRun = (e) => phase === 'running' && e === epoch;
    const schedule = () => { const e = epoch; Promise.resolve().then(() => pump(e)); };
    function arm(source) {
      if (phase !== 'idle' && phase !== 'complete') return false;
      if (!Array.isArray(source) || source.length < 1 || source.length > 64) {
        throw new TypeError('议程须有 1 至 64 个环节。');
      }
      const ids = new Set(), types = ['fixed', 'human', 'break', 'qa', 'buffer'];
      const plan = source.map(c => {
        if (!c || typeof c.id !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$/.test(c.id) ||
            ids.has(c.id) || !types.includes(c.kind) || !Number.isInteger(c.minutes) ||
            c.minutes < 0 || c.minutes > 180 || typeof c.title !== 'string' || !c.title.trim() ||
            [...c.title].length > 120 || typeof c.content !== 'string' || [...c.content].length > 4000) {
          throw new TypeError('议程编号、类型、时长或串词无效。');
        }
        ids.add(c.id);
        return Object.freeze({id:c.id, title:c.title, kind:c.kind, minutes:c.minutes,
          owner:typeof c.owner === 'string' ? c.owner : '', content:c.content});
      });
      if (!plan.some(c => c.minutes > 0)) throw new TypeError('请至少启用一个环节。');
      const id = globalThis.crypto?.randomUUID?.() ?? (
        globalThis.crypto?.getRandomValues ? Array.from(globalThis.crypto.getRandomValues(new Uint8Array(16)),
          n => n.toString(16).padStart(2, '0')).join('') : null
      );
      if (!id) throw new Error('当前环境不能生成独立运行编号。');
      cues = plan; runId = id; epoch++; phase = 'armed'; index = 0;
      auto = autoAdvance === true;
      reason = ''; active = null; stopState = 'none'; resumeIndex = null;
      ledger = cues.map(c => ({cueId:c.id, status:'pending', commandId:null}));
      emit(); return true;
    }
    function disarm() {
      if (phase !== 'armed') return false;
      epoch++; phase = 'idle'; cues = []; ledger = []; runId = null; index = 0; emit(); return true;
    }
    function start() {
      if (phase !== 'armed' || !allowed()) return false;
      phase = 'running'; epoch++; emit(); schedule(); return true;
    }
    function takeover(message = '真人接管') {
      if (phase === 'armed') return disarm();
      if (phase !== 'running' && phase !== 'waiting') return false;
      const e = ++epoch, op = active, dispatched = op && op.sent;
      resumeIndex = index + (dispatched || phase === 'waiting' ? 1 : 0);
      if (dispatched) ledger[index].status = 'uncertain';
      else if (phase === 'waiting') ledger[index].status = 'handed-over';
      else if (op) { ledger[index].status = 'pending'; ledger[index].commandId = null; }
      active = null; phase = 'taken-over'; reason = String(message);
      stopState = dispatched ? 'pending' : 'none';
      // Invalidate before abort, adapter.stop or observers: all may call back synchronously.
      if (op) op.controller.abort();
      if (dispatched) {
        let response;
        try { response = stop({runId, commandId:op.id, reason}); }
        catch (_) { response = null; }
        Promise.resolve(response).then(result => settleStop(e, op, result), () => settleStop(e, op, null));
      }
      emit(); return true;
    }
    function settleStop(e, op, result) {
      if (e !== epoch || phase !== 'taken-over' || stopState !== 'pending') return;
      stopState = result?.stopped === true && result.commandId === op.id ? 'confirmed' : 'unconfirmed';
      emit();
    }
    function confirmStopped() {
      // Explicit human verification of physical silence, never called by a timer.
      if (phase !== 'taken-over' || !['pending','unconfirmed'].includes(stopState)) return false;
      stopState = 'confirmed'; emit(); return true;
    }
    function resumeNext() {
      if (phase !== 'taken-over' || !validStop() || !allowed()) return false;
      phase = 'running'; index = resumeIndex; resumeIndex = null; stopState = 'none'; reason = '';
      epoch++; emit(); schedule(); return true;
    }
    function finish() {
      if (phase !== 'taken-over' || !validStop()) return false;
      epoch++; phase = 'complete'; index = cues.length; resumeIndex = null; emit(); return true;
    }
    function proceed() {
      if (phase !== 'waiting' || !allowed()) return false;
      ledger[index].status = 'completed'; index++; phase = 'running'; reason = ''; emit(); schedule(); return true;
    }
    function playThrough() {
      // Switch a waiting run to one-shot: accept the current hold and auto-advance the rest.
      if (phase !== 'waiting' || !allowed()) return false;
      auto = true;
      ledger[index].status = 'completed'; index++; phase = 'running'; reason = ''; emit(); schedule(); return true;
    }
    async function pump(e) {
      if (!pendingRun(e) || active) return;
      while (index < cues.length && cues[index].minutes === 0) {
        ledger[index].status = 'skipped'; index++;
      }
      if (index >= cues.length) { phase = 'complete'; emit(); return; }
      if (!allowed()) { takeover('控制权或连接已失效。'); return; }
      const cue = cues[index], row = ledger[index], text = cue.content.trim();
      if (row.status !== 'pending') { takeover('本环节已处理，请人工核对。'); return; }
      if (text) {
        const op = {id:'agenda-' + runId + '-' + index, sent:false, controller:new AbortController()};
        active = op; row.commandId = op.id; row.status = 'speaking';
        emit();
        if (!pendingRun(e) || active !== op) return;
        if (!allowed()) { row.status = 'pending'; row.commandId = null; takeover('控制权或连接已失效。'); return; }
        op.sent = true;
        let receipt;
        try { receipt = await speak({cue, text, commandId:op.id, signal:op.controller.signal, runId}); }
        catch (_) { if (pendingRun(e) && active === op) takeover('播报中断，结果待核对。'); return; }
        if (!pendingRun(e) || active !== op) return;
        if (receipt?.completed !== true || receipt.commandId !== op.id) {
          takeover('没有对应的播报完成回执。'); return;
        }
        active = null;
      }
      if (cue.kind !== 'fixed' || !text) {
        if (auto) {
          // Explicit one-shot rehearsal mode: finish the segment without an operator
          // acknowledgement and move on. Empty segments are passed over, not invented.
          row.status = 'completed'; index++; reason = ''; emit(); schedule(); return;
        }
        row.status = 'waiting'; phase = 'waiting';
        reason = text ? '等待编导确认本环节结束。' : '本环节无串词，等待人工确认。';
        emit(); return;
      }
      row.status = 'completed'; index++; reason = ''; emit(); schedule();
    }
    return Object.freeze({arm, disarm, start, takeover, confirmStopped, resumeNext, finish,
      continue:proceed, playThrough, getState});
  }
  return Object.freeze({createRunner});
}));
