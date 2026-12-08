(function (root, build) {
  'use strict';
  const api = build();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.KunyuKickoffCore = api;
}(globalThis, function () {
  'use strict';

  // Editable rehearsal copy. Times are relative minutes, not scheduled triggers.
  const template = Object.freeze([
    ['01', '正式开场', 5, 'fixed', '鲲语', '各位来宾、各位同事，大家好。欢迎来到神州数码年度启动会。', '各位好，欢迎来到今天的年度启动会。'],
    ['02', '领导致辞', 20, 'human', '致辞嘉宾（待填）', '接下来进入领导致辞环节。', '下面请致辞嘉宾上台。'],
    ['03', '年度战略发布', 30, 'human', '战略主讲人（待填）', '接下来，请主讲人为我们介绍年度战略。', '接下来是年度战略发布。'],
    ['04', '业务重点分享', 25, 'human', '业务主讲人（待填）', '下面进入业务重点分享。', '有请本环节的分享嘉宾。'],
    ['05', '茶歇', 10, 'break', '会务组', '现在进入十分钟茶歇，稍后我们继续。', '请大家稍事休息。'],
    ['06', '重点项目与行动部署', 25, 'human', '项目负责人（待填）', '欢迎回来，下面进入重点项目与行动部署环节。', '有请本环节主讲人。'],
    ['07', '受控问答', 2, 'qa', '导演审核 · 鲲语回答', '下面进入现场问答。', '谢谢提问，下面请现场主持人继续。'],
    ['08', '执行计划与协同安排', 25, 'human', '执行负责人（待填）', '下面请主讲人介绍执行计划与协同安排。', '现在进入执行计划环节。'],
    ['09', '启动仪式', 15, 'fixed', '鲲语与礼宾组', '接下来进入启动仪式，有请各位嘉宾。', '请各位嘉宾在工作人员引导下就位。'],
    ['10', '领导总结', 15, 'human', '总结嘉宾（待填）', '接下来，有请总结嘉宾。', '现在进入总结环节。'],
    ['11', '正式收尾', 4, 'fixed', '鲲语', '感谢各位来宾、各位同事的参与，本次年度启动会到此结束。', '感谢各位的参与，再见。'],
    ['12', '机动时间', 4, 'buffer', '导演', '', '']
  ].map(([id, title, minutes, kind, owner, content, backup]) =>
    Object.freeze({id, title, minutes, kind, owner, content, backup})));

  const kinds = new Set(['fixed', 'human', 'break', 'qa', 'buffer']);
  const fields = new Set(['title', 'minutes', 'owner', 'content', 'backup']);
  const emptyAnswers = Object.freeze({stagedAnswer: '', approvedAnswer: '', releasedAnswer: ''});
  const validMinutes = (minutes) => Number.isSafeInteger(minutes) && minutes >= 0 && minutes <= 180;
  function checkCue(cue) {
    if (!cue || typeof cue.id !== 'string' || !cue.id.trim() || !kinds.has(cue.kind) ||
        ![cue.title, cue.owner, cue.content, cue.backup].every((v) => typeof v === 'string') ||
        !cue.title.trim() || !validMinutes(cue.minutes) || (cue.kind === 'qa' && cue.minutes > 2))
      throw new TypeError('节目单格式不正确；时长应为 0–180 的整数，0 表示跳过；受控问答最多 2 分钟。');
  }
  function layout(cues = template) {
    if (!Array.isArray(cues) || !cues.length) throw new TypeError('节目单不能为空。');
    const ids = new Set();
    let total = 0, hasQa = false;
    const rows = cues.map((cue) => {
      checkCue(cue);
      if (ids.has(cue.id)) throw new TypeError('节目编号不能重复。');
      if (cue.kind === 'qa' && hasQa) throw new TypeError('每场只能有一个受控问答环节。');
      ids.add(cue.id);
      if (cue.kind === 'qa') hasQa = true;
      const start = total;
      total += cue.minutes;
      return {...cue, start, end: total};
    });
    return {rows, total};
  }
  function create(cues = template) {
    layout(cues);
    return {cues: cues.map((c) => ({...c})), previewId: null, programId: null, mode: 'idle',
      interruptedIds: [], qaUsed: false, ...emptyAnswers, eventLog: [], problem: ''};
  }
  const reject = (state, problem) => ({...state, problem});
  function step(state, patch, type, cueId, message) {
    const event = {seq: state.eventLog.length + 1, type, cueId, message};
    return {...state, ...patch, problem: '', eventLog: [...state.eventLog, event]};
  }
  function reducer(state, action) {
    const get = (id) => state.cues.find((c) => c.id === id);
    // Re-check at both preview and TAKE; no path may re-arm an interrupted cue this run.
    const disarmed = (cue) => cue.minutes === 0 ? '此环节为 0 分钟，本轮跳过。' :
      state.interruptedIds.includes(cue.id) ? '此环节已由真人接管，本轮不能再次上屏。' : '';
    const type = action && action.type;
    const program = get(state.programId);
    const activeQa = state.mode === 'program' && program && program.kind === 'qa';
    switch (type) {
      case 'preview': {
        const cue = get(action.id);
        if (!cue) return reject(state, '没有找到要预览的环节。');
        if (cue.id === state.programId) return reject(state, '这个环节已在台上。');
        const reason = disarmed(cue);
        if (reason) return reject(state, reason);
        return step(state, {previewId: cue.id}, type, cue.id, '已预览：' + cue.title);
      }
      case 'take': {
        const cue = get(state.previewId);
        if (!cue || cue.id === state.programId) return reject(state, '请先选择并预览要上屏的环节。');
        const reason = disarmed(cue);
        if (reason) return reject(state, reason);
        return step(state, {previewId: null, programId: cue.id, mode: 'program', ...emptyAnswers},
          type, cue.id, '彩排上屏：' + cue.title);
      }
      case 'edit': {
        const cue = get(action.id), patch = action.patch;
        if (!cue) return reject(state, '没有找到要修改的环节。');
        if (cue.id === state.programId) return reject(state, '当前台上的环节不能修改。');
        if (!patch || typeof patch !== 'object' || Array.isArray(patch) ||
            !Object.keys(patch).length || Object.keys(patch).some((key) => !fields.has(key)))
          return reject(state, '只允许修改标题、时长、负责人、定稿和备用稿。');
        const changed = {...cue, ...patch};
        try { checkCue(changed); } catch (error) { return reject(state, error.message); }
        return step(state, {cues: state.cues.map((c) => c.id === cue.id ? changed : c),
          previewId: state.previewId === cue.id ? null : state.previewId}, type, cue.id, '已修改：' + changed.title);
      }
      case 'draft':
      case 'approve':
      case 'release': {
        if (!activeQa) return reject(state, '请先将受控问答环节切到台上。');
        if (state.qaUsed) return reject(state, '本轮问答已经放行，不能再次作答。');
        if (type === 'draft') {
          if (typeof action.answer !== 'string') return reject(state, '回答草稿必须是文字。');
          return step(state, {stagedAnswer: action.answer, approvedAnswer: ''}, type, program.id, '已编辑问答草稿，需重新审核。');
        }
        if (!state.stagedAnswer.trim()) return reject(state, '请先填写回答草稿。');
        if (type === 'approve') return step(state, {approvedAnswer: state.stagedAnswer}, type, program.id, '回答已审核，尚未放行。');
        if (!state.approvedAnswer || state.approvedAnswer !== state.stagedAnswer)
          return reject(state, '只有本次审核过的回答可以放行。');
        return step(state, {qaUsed: true, releasedAnswer: state.approvedAnswer,
          stagedAnswer: '', approvedAnswer: ''}, type, program.id, '已放行一次回答。');
      }
      case 'takeover':
        return step(state, {previewId: null, programId: null, mode: 'takeover',
          interruptedIds: program && !state.interruptedIds.includes(program.id)
            ? [...state.interruptedIds, program.id] : state.interruptedIds, ...emptyAnswers},
          type, state.programId, '真人已接管，旧预览和回答授权已清空。');
      case 'reset':
        return create(state.cues);
      default:
        return reject(state, '未知彩排操作。');
    }
  }
  return Object.freeze({template, create, reducer, layout});
}));
