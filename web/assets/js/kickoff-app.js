/* Standalone, in-memory rehearsal UI. No timers, playback, network or storage. */
(() => {
  'use strict';

  function start() {
    const el = id => document.getElementById(id);
    const notice = el('notice');
    const core = globalThis.KunyuKickoffCore;
    if (!core) {
      if (notice) notice.textContent = '彩排台未加载成功，不能上屏。请重新打开本页。';
      return;
    }
    let state = core.create();
    const list = el('cue-list'), log = el('event-log'), form = el('edit-form');
    const take = el('take-button'), takeover = el('takeover-button'), reset = el('reset-button');
    const qa = el('qa-panel'), answer = el('qa-answer'), draft = el('qa-draft');
    const approve = el('qa-approve'), release = el('qa-release');
    const kinds = {fixed: '数字人主持', human: '嘉宾环节', break: '茶歇', qa: '受控问答', buffer: '机动'};
    const fields = ['title', 'minutes', 'owner', 'content', 'backup'];
    const inputs = Object.fromEntries(fields.map(key => [key, el('edit-' + key)]));
    const save = form.querySelector('button[type="submit"]');
    const cueNodes = new Map(), edits = new Map();
    let editorId = null, shownEditorId = null, lastLog, answerEdited = false;
    const original = (id) => state.cues.find(c => c.id === id);
    const mk = (tag, cls, value) => {
      const node = document.createElement(tag);
      if (cls) node.className = cls;
      if (value != null) node.textContent = value;
      return node;
    };
    const setText = (node, value) => {
      if (node.textContent !== value) node.textContent = value;
    };
    const say = (value) => setText(notice, value);
    const clock = minute => String(Math.floor(minute / 60)).padStart(2, '0') + ':' + String(minute % 60).padStart(2, '0');
    const readFields = () => Object.fromEntries(fields.map(k => [k, inputs[k].value]));
    const isDirty = (id) => {
      const edited = edits.get(id), saved = original(id);
      return !!(edited && saved && fields.some(k => String(saved[k]) !== edited[k]));
    };

    // Stable buttons and form controls retain keyboard focus and unsaved local edits.
    function drawList(rows) {
      for (const row of rows) {
        let n = cueNodes.get(row.id);
        if (!n) {
          const button = mk('button', 'cue-row'); button.type = 'button';
          button.dataset.cueId = row.id;
          const number = mk('span', 'cue-number', row.id), name = mk('span', 'cue-name');
          const time = mk('span', 'cue-time'), status = mk('span', 'cue-status');
          button.append(number, name, time, status);
          const editOnly = mk('button', 'cue-edit-only', '只编辑此环节');
          editOnly.type = 'button'; editOnly.dataset.cueEdit = row.id;
          const li = mk('li'); li.append(button, editOnly); list.append(li);
          n = {button, editOnly, name, time, status}; cueNodes.set(row.id, n);
        }
        const pre = row.id === state.previewId, on = row.id === state.programId;
        const time = clock(row.start) + '–' + clock(row.end);
        setText(n.name, row.title); setText(n.time, time + ' · ' + row.minutes + ' 分钟');
        const blocked = row.minutes === 0 ? '已跳过' :
          state.interruptedIds?.includes(row.id) ? '已中断' : '';
        n.button.disabled = !!blocked;
        n.editOnly.hidden = !blocked;
        n.editOnly.setAttribute('aria-label', '只编辑' + row.title + '，不预览');
        setText(n.status, blocked || (on ? '模拟上屏' : pre ? '待播' : ''));
        n.button.setAttribute('aria-pressed', String(pre));
        n.button.setAttribute('aria-label', row.id + ' ' + row.title + '，' + time +
          '，' + row.minutes + ' 分钟，' + (blocked || (on ? '当前模拟上屏' : pre ? '已预览' : '点选预览')));
        n.button.dataset.program = String(on);
      }
    }

    function monitor(id) {
      const panel = el(id);
      const kicker = mk('p', 'panel-kicker'), title = mk('h4', 'panel-title'), copy = mk('p', 'panel-copy');
      panel.replaceChildren(kicker, title, copy);
      return (label, heading, text) => {
        setText(kicker, label); setText(title, heading); setText(copy, text);
      };
    }
    const previewScreen = monitor('preview-panel');
    const programScreen = monitor('program-panel');
    const qaState = mk('p', 'qa-state');
    answer.closest('label').before(qaState);
    function renderControls() {
      const preview = original(state.previewId);
      const onQa = state.mode === 'program' && original(state.programId)?.kind === 'qa';
      const canAnswer = onQa && !state.qaUsed;
      const saved = !answerEdited && !!answer.value.trim() && answer.value === state.stagedAnswer;
      const verified = saved && answer.value === state.approvedAnswer;
      take.disabled = !preview || isDirty(state.previewId);
      takeover.disabled = state.mode === 'takeover' && !state.previewId;
      answer.disabled = !canAnswer;
      draft.disabled = !canAnswer || !answer.value.trim() || saved;
      approve.disabled = !canAnswer || !saved || verified;
      release.disabled = !canAnswer || !verified;
      save.disabled = !editorId || state.programId === editorId || !isDirty(editorId);
      let status = '先将受控问答环节模拟上屏，才可准备回答。';
      if (state.qaUsed) status = '本场回答名额已使用；不能再次发布。';
      else if (canAnswer) status = verified ? '回答已审核，等待导播手动发布。' :
        saved ? '草稿已保存，尚未审核。' :
        answer.value ? '有未保存的回答；当前文字不能发布。' : '等待输入回答。';
      setText(qaState, status);
    }

    function render() {
      const {rows, total} = core.layout(state.cues);
      const preview = rows.find(c => c.id === state.previewId), program = original(state.programId);
      drawList(rows);
      setText(el('total-duration'), total + ' 分钟');
      if (preview) previewScreen(kinds[preview.kind] + ' · ' + clock(preview.start) + '–' + clock(preview.end),
        preview.title, preview.content || '此环节没有预设主持词。');
      else previewScreen('待播预览', '尚未选定环节', '在节目单中点选环节，核对台本后再确认上屏。');
      if (state.mode === 'takeover') {
        programScreen('模拟已停止', '真人接管', '要恢复彩排，请重新选择一个环节预览，再确认上屏。');
      } else if (state.mode !== 'program' || !program) {
        programScreen('尚未上屏', '等待开场', '预览和编辑台本都不会影响这里。');
      } else if (program.kind === 'qa') {
        programScreen('模拟上屏 · 受控问答', program.title, state.releasedAnswer ||
          (state.qaUsed ? '本场问答已结束。' : '等待导演放行回答。'));
      } else {
        programScreen('模拟上屏 · ' + kinds[program.kind], program.title, program.content || '此环节无主持词。');
      }

      const cue = original(editorId);
      const locked = !cue || state.programId === editorId;
      for (const key of fields) {
        const input = inputs[key]; input.disabled = locked;
        if (shownEditorId !== editorId)
          input.value = cue ? (edits.get(editorId)?.[key] ?? String(cue[key])) : '';
      }
      shownEditorId = editorId;
      inputs.minutes.max = cue?.kind === 'qa' ? '2' : '180';
      renderControls();
      if (lastLog !== state.eventLog) {
        lastLog = state.eventLog;
        const events = state.eventLog.slice(-30).reverse().map(e =>
          mk('li', '', String(e.seq).padStart(2, '0') + ' · ' + e.message));
        if (!events.length) events.push(mk('li', '', '暂无记录。'));
        log.replaceChildren(...events);
      }
    }

    function act(action, onSuccess, message) {
      state = core.reducer(state, action);
      if (!state.problem && onSuccess) onSuccess();
      render();
      say(state.problem || message || state.eventLog.at(-1)?.message || '已重置彩排。');
    }
    list.addEventListener('click', event => {
      const editOnly = event.target.closest('button[data-cue-edit]');
      if (editOnly && !editOnly.hidden && list.contains(editOnly)) {
        editorId = editOnly.dataset.cueEdit;
        render(); say('只编辑此环节，不会预览或切换上屏。');
        inputs.title.focus();
        return;
      }
      const button = event.target.closest('button[data-cue-id]');
      if (!button || button.disabled || !list.contains(button)) return;
      const id = button.dataset.cueId;
      act({type: 'preview', id}, () => { editorId = id; },
        isDirty(id) ? '已预览上次保存的台本。此环节还有未保存的编辑，不能上屏。' : undefined);
    });
    form.addEventListener('input', () => {
      if (!editorId) return;
      edits.set(editorId, readFields());
      renderControls();
      if (isDirty(editorId)) say('修改尚未保存；不能将这份待播稿上屏。');
    });
    form.addEventListener('submit', e => {
      e.preventDefault();
      if (save.disabled || !form.reportValidity()) return;
      const patch = readFields(); patch.minutes = inputs.minutes.valueAsNumber;
      const result = patch.minutes === 0 ? '已保存。此环节为 0 分钟，已跳过，不可上屏。' :
        state.interruptedIds?.includes(editorId) ? '已保存。此环节已由真人接管，本轮仍不可上屏。' :
        '已保存，节目单时长已更新。请重新点选该环节预览，再确认上屏。';
      act({type: 'edit', id: editorId, patch}, () => { edits.delete(editorId); }, result);
    });
    take.addEventListener('click', () => {
      if (take.disabled) return;
      act({type: 'take'}, () => { editorId = null; answer.value = ''; answerEdited = false; });
    });
    takeover.addEventListener('click', () => act({type: 'takeover'}, () => {
      editorId = null; answer.value = ''; answerEdited = false;
    }));
    answer.addEventListener('input', () => {
      answerEdited = true; renderControls();
    });
    draft.addEventListener('click', () => {
      if (!draft.disabled) act({type: 'draft', answer: answer.value}, () => { answerEdited = false; });
    });
    approve.addEventListener('click', () => {
      if (!approve.disabled) act({type: 'approve'});
    });
    release.addEventListener('click', () => {
      if (!release.disabled) act({type: 'release'}, () => { answer.value = ''; answerEdited = false; });
    });
    reset.addEventListener('click', () => {
      if ((state.eventLog.length || edits.size) &&
          !window.confirm('重新开始这场彩排？已保存的节目单保留；操作记录、未保存编辑和问答状态会清空。')) return;
      act({type: 'reset'}, () => { edits.clear(); editorId = null; answer.value = ''; answerEdited = false; },
        '已重新开始彩排，已保存的节目单仍然保留。');
    });
    render();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start, {once: true});
  else start();
})();
