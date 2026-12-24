(function (root, build) {
  'use strict';
  const api = build();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.KunyuKickoffCore = api;
}(globalThis, function () {
  'use strict';

  // Editable rehearsal copy. Times are relative minutes, not scheduled triggers.
  const template = Object.freeze([
    ['01', '正式开场', 5, 'fixed', '小泰', '各位来宾、各位同事，大家好。欢迎来到神州数码年度启动会。', '各位好，欢迎来到今天的年度启动会。'],
    ['02', '领导致辞', 20, 'human', '致辞嘉宾（待填）', '接下来进入领导致辞环节。', '下面请致辞嘉宾上台。'],
    ['03', '年度战略发布', 30, 'human', '战略主讲人（待填）', '接下来，请主讲人为我们介绍年度战略。', '接下来是年度战略发布。'],
    ['04', '业务重点分享', 25, 'human', '业务主讲人（待填）', '下面进入业务重点分享。', '有请本环节的分享嘉宾。'],
    ['05', '茶歇', 10, 'break', '会务组', '现在进入十分钟茶歇，稍后我们继续。', '请大家稍事休息。'],
    ['06', '重点项目与行动部署', 25, 'human', '项目负责人（待填）', '欢迎回来，下面进入重点项目与行动部署环节。', '有请本环节主讲人。'],
    ['07', '受控问答', 2, 'qa', '导演审核 · 小泰回答', '下面进入现场问答。', '谢谢提问，下面请现场主持人继续。'],
    ['08', '执行计划与协同安排', 25, 'human', '执行负责人（待填）', '下面请主讲人介绍执行计划与协同安排。', '现在进入执行计划环节。'],
    ['09', '启动仪式', 15, 'fixed', '小泰与礼宾组', '接下来进入启动仪式，有请各位嘉宾。', '请各位嘉宾在工作人员引导下就位。'],
    ['10', '领导总结', 15, 'human', '总结嘉宾（待填）', '接下来，有请总结嘉宾。', '现在进入总结环节。'],
    ['11', '正式收尾', 4, 'fixed', '小泰', '感谢各位来宾、各位同事的参与，本次年度启动会到此结束。', '感谢各位的参与，再见。'],
    ['12', '机动时间', 4, 'buffer', '导演', '', '']
  ].map(([id, title, minutes, kind, owner, content, backup]) =>
    Object.freeze({id, title, minutes, kind, owner, content, backup, topic:'',
      question:kind === 'qa' ? '启动会结束后，各团队第一件需要确认的事是什么？' : '',
      backupQuestion:kind === 'qa' ? '会后从哪里能查看正式安排和行动清单？' : ''})));

  const meeting90 = Object.freeze([
    ['01', '开场与议程', 5, 'fixed'], ['02', '核心议题', 35, 'human'],
    ['03', '专题讨论', 25, 'human'], ['04', '行动确认', 20, 'human'], ['05', '总结收尾', 5, 'fixed']
  ].map(([id,title,minutes,kind]) => Object.freeze({id,title,minutes,kind,owner:'',topic:'',
    content:'',backup:'',question:'',backupQuestion:''})));
  const newCue = (id) => ({id,title:'待命名环节',minutes:5,kind:'human',owner:'',
    topic:'',content:'',backup:'',question:'',backupQuestion:''});
  const templates = Object.freeze([
    Object.freeze({id:'annual-180',label:'年度启动会 · 180 分钟',cues:template}),
    Object.freeze({id:'meeting-90',label:'专题会议 · 90 分钟',cues:meeting90}),
    Object.freeze({id:'blank',label:'从空白开始',cues:Object.freeze([Object.freeze(newCue('01'))])})
  ]);
  // Single source for every page's untouched default rundown: console-next's example,
  // kickoff's template start and meeting-agenda's default all derive from this frozen preset.
  const defaultProgramme = templates[0];

  const kinds = new Set(['fixed', 'human', 'break', 'qa', 'buffer']);
  const limits = Object.freeze({title:120, owner:80, topic:500, content:4000, backup:4000, question:500, backupQuestion:500});
  const labels = Object.freeze({title:'环节名称', owner:'负责人', topic:'本环节要做什么', content:'本环节台词',
    backup:'备用串词', question:'正式问题', backupQuestion:'备用问题'});
  const optional = new Set(['topic', 'question', 'backupQuestion']);
  const titleStyles = Object.freeze({'':'经典白',spotlight:'聚光黑',summit:'峰会红'});
  function titleStyleLabel(style) {
    return typeof style === 'string' && own(titleStyles,style) ? titleStyles[style] : titleStyles[''];
  }
  const fields = new Set(['kind', 'minutes', 'deck', 'titleStyle', 'voice', ...Object.keys(limits)]);
  const schema = 'kunyu-kickoff-plan/1', maxBytes = 64 * 1024, maxCues = 64;
  const emptyAnswers = Object.freeze({stagedAnswer: '', approvedAnswer: '', releasedAnswer: ''});
  const own = (obj,k) => Object.prototype.hasOwnProperty.call(obj,k);
  // Only a local converted asset reference travels with the plan. Never store files or URLs.
  function cleanDeck(value) {
    if (!value || typeof value !== 'object' || Array.isArray(value) ||
        Object.keys(value).some(key => !['id','title','pages','startPage'].includes(key)) ||
        !own(value,'id') || typeof value.id !== 'string' || value.id.length !== 32 ||
        !/^[0-9a-f]{32}$/.test(value.id) || !own(value,'title') ||
        typeof value.title !== 'string' || !value.title.trim() ||
        value.title.length > 320 || [...value.title].length > 160 || /[\u0000-\u001f\u007f]/.test(value.title) ||
        !own(value,'pages') || !Number.isSafeInteger(value.pages) ||
        value.pages < 1 || value.pages > 50)
      throw new TypeError('文稿信息无效，请重新选择 PPT 或 PDF。');
    const startPage = own(value,'startPage') ? value.startPage : 1;
    if (!Number.isSafeInteger(startPage) || startPage < 1 || startPage > value.pages)
      throw new TypeError('文稿起始页不在有效页数内。');
    return {id:value.id, title:value.title, pages:value.pages, startPage};
  }
  function cleanCue(cue) {
    if (!cue || typeof cue !== 'object' || Array.isArray(cue) || !own(cue,'id') ||
        typeof cue.id !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$/.test(cue.id))
      throw new TypeError('节目编号须为不超过 48 位的字母、数字、连字符或下划线，并由字母或数字开头。');
    if (!own(cue,'kind') || !kinds.has(cue.kind)) throw new TypeError('未知的环节类型。');
    if (!own(cue,'minutes') || !Number.isSafeInteger(cue.minutes) || cue.minutes < 0 || cue.minutes > 180)
      throw new TypeError('时长需在 0–180 分钟之间（整数）。');
    const clean = {id:cue.id,kind:cue.kind,minutes:cue.minutes};
    for (const [key,max] of Object.entries(limits)) {
      const value = own(cue,key) ? cue[key] : optional.has(key) ? '' : undefined;
      if (key === 'title' && (value == null || (typeof value === 'string' && !value.trim())))
        throw new TypeError('环节名称不能为空（不能只有空格）。');
      if (typeof value !== 'string') throw new TypeError(labels[key] + '需为文字。');
      // Count Unicode code points so emoji/增补字符与中文一样按 1 个字计，且与后端 Python len 对齐。
      if ([...value].length > max) throw new TypeError(labels[key] + '不能超过 ' + max + ' 字符。');
      clean[key] = value;
    }
    if (own(cue,'deck') && cue.deck !== null) clean.deck = cleanDeck(cue.deck);
    // A deck or presenter takes precedence. Keep the style for switching back,
    // but leave existing plans and the classic default byte-for-byte untouched.
    if (own(cue,'titleStyle') && cue.titleStyle !== '') {
      if (typeof cue.titleStyle !== 'string' || !own(titleStyles,cue.titleStyle))
        throw new TypeError('未知的标题卡模板，请重新选择。');
      clean.titleStyle = cue.titleStyle;
    }
    // Optional per-cue host voice (e.g. an award cue using the male voice).
    // Empty/absent stays omitted so existing plans export byte-for-byte unchanged.
    if (own(cue,'voice') && cue.voice !== '' && cue.voice != null) {
      if (typeof cue.voice !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9_.-]{1,63}$/.test(cue.voice) ||
          /^(default|none|null|vivian|auto)$/i.test(cue.voice))
        throw new TypeError('环节音色不合要求，请重新选择。');
      clean.voice = cue.voice;
    }
    return clean;
  }
  // Returns a new cue; a null deck explicitly removes the reference without deleting shared pages.
  function updateCue(cue, patch) {
    if (!patch || typeof patch !== 'object' || Array.isArray(patch) ||
        !Object.keys(patch).length || Object.keys(patch).some(key => !fields.has(key)))
      throw new TypeError('修改中包含未知字段。');
    return cleanCue({...cue, ...patch});
  }
  // Count UTF-8 bytes, including supplementary characters. No TextEncoder dependency in thin browser hosts.
  function fits(text) {
    if (text.length > maxBytes) return false;
    let bytes = 0;
    for (const ch of text) {
      const n = ch.codePointAt(0);
      bytes += n < 128 ? 1 : n < 2048 ? 2 : n < 65536 ? 3 : 4;
      if (bytes > maxBytes) return false;
    }
    return true;
  }
  function cleanPlan(cues) {
    if (!Array.isArray(cues) || !cues.length || cues.length > maxCues)
      throw new TypeError('节目单应含 1–64 个环节。');
    const ids = new Set(), clean = [];
    let hasQa = false;
    for (const input of cues) {
      const cue = cleanCue(input);
      if (ids.has(cue.id)) throw new TypeError('节目编号不能重复。');
      if (cue.kind === 'qa' && hasQa) throw new TypeError('每场只能有一个受控问答环节。');
      ids.add(cue.id);
      if (cue.kind === 'qa') hasQa = true;
      clean.push(cue);
    }
    return clean;
  }
  function packed(cues) {
    const text = JSON.stringify({schema,cues});
    if (!fits(text)) throw new TypeError('节目单超过 64 KiB，请缩短长稿或拆分节目单。');
    return text;
  }
  function forHandoff(cues) {
    const clean = cleanPlan(cues);
    packed(clean); // Every accepted edit must remain exportable.
    return clean;
  }
  function exportPlan(cues) { return packed(cleanPlan(cues)); }
  function importPlan(text) {
    if (typeof text !== 'string' || !fits(text)) throw new TypeError('请提供不超过 64 KiB 的节目单 JSON 文件。');
    let value;
    try { value = JSON.parse(text); } catch (_) { throw new TypeError('节目单 JSON 损坏，原计划未更改。'); }
    if (!value || typeof value !== 'object' || Array.isArray(value) || value.schema !== schema)
      throw new TypeError('无法识别的节目单格式或版本。');
    return forHandoff(value.cues);
  }
  function layout(cues = template) {
    let total = 0;
    const rows = cleanPlan(cues).map((cue) => {
      const start = total;
      total += cue.minutes;
      return {...cue, start, end: total};
    });
    return {rows, total};
  }
  function create(cues = template) {
    return {cues: forHandoff(cues), previewId: null, programId: null, mode: 'idle',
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
          return reject(state, '修改中包含未知字段。');
        if (state.mode === 'program' && own(patch,'kind') && patch.kind !== cue.kind)
          return reject(state, '模拟上屏期间不能改动环节类型。');
        let changed, cues;
        try {
          changed = updateCue(cue, patch);
          cues = forHandoff(state.cues.map((c) => c.id === cue.id ? changed : c));
        }
        catch (error) { return reject(state, error.message); }
        return step(state, {cues, previewId: state.previewId === cue.id ? null : state.previewId},
          type, cue.id, '已修改：' + changed.title);
      }
      case 'add':
      case 'remove':
      case 'move':
      case 'loadPlan': {
        if (state.mode === 'program') return reject(state, '正在模拟上屏，请先结束当前彩排或真人接管再调整节目单。');
        let cues = state.cues.slice(), id = action.id || null, message;
        const index = cues.findIndex((c) => c.id === id);
        if (type === 'add') {
          if (cues.length >= maxCues) return reject(state, '节目单最多 64 个环节。');
          let at = cues.length;
          if (action.afterId !== undefined && action.afterId !== null) {
            at = cues.findIndex((c) => c.id === action.afterId) + 1;
            if (at === 0) return reject(state, '没有找到插入位置。');
          }
          let n = 1;
          do { id = 'cue-' + n++; } while (get(id) || state.interruptedIds.includes(id));
          cues.splice(at, 0, newCue(id)); message = '已增加环节。';
        } else if (type === 'loadPlan') {
          cues = action.cues; id = null; message = '已载入节目单，尚未上屏。';
        } else {
          if (index === -1) return reject(state, '没有找到要调整的环节。');
          if (type === 'remove') {
            if (cues.length === 1) return reject(state, '节目单至少保留 1 个环节。');
            cues.splice(index,1); message = '已删除环节。';
          } else {
            const delta = action.direction;
            if ((delta !== -1 && delta !== 1) || index + delta < 0 || index + delta >= cues.length)
              return reject(state, '无法继续向这个方向移动。');
            [cues[index],cues[index+delta]] = [cues[index+delta],cues[index]]; message = '已调整环节顺序。';
          }
        }
        try { cues = forHandoff(cues); } catch (error) { return reject(state, error.message); }
        return step(state, {cues, previewId:null, ...emptyAnswers}, type, id, message);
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
  return Object.freeze({template, templates, defaultProgramme, titleStyles, titleStyleLabel, create, reducer, updateCue, layout, exportPlan, importPlan});
}));
