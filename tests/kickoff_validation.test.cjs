'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const core = require('../web/assets/js/kickoff-core.js');

const WEB = path.join(__dirname, '..', 'web');
const schema = 'kunyu-kickoff-plan/1';
const plan = (cues) => JSON.stringify({schema, cues});
const base = () => ({...core.template[0]});

function rejects(create, message) {
  assert.throws(create, (error) =>
    error instanceof TypeError && error.message === message);
}

test('#917 空格/缺失标题给出可读中文提示，不暴露 title 字段名或误报超长', () => {
  for (const title of ['', '   ', '\u3000\u3000']) {
    rejects(() => core.importPlan(plan([{...base(), title}])), '环节名称不能为空（不能只有空格）。');
  }
  const missing = base();
  delete missing.title;
  rejects(() => core.importPlan(plan([missing])), '环节名称不能为空（不能只有空格）。');
  const state = core.create();
  const next = core.reducer(state, {type: 'edit', id: '01', patch: {title: '   '}});
  assert.equal(next.problem, '环节名称不能为空（不能只有空格）。');
  assert.deepEqual(next.cues, state.cues);
});

test('#917 超长与非文字字段使用中文字段名，不出现内部 key', () => {
  rejects(() => core.importPlan(plan([{...base(), title: '长'.repeat(121)}])),
    '环节名称不能超过 120 字符。');
  rejects(() => core.importPlan(plan([{...base(), owner: '人'.repeat(81)}])),
    '负责人不能超过 80 字符。');
  rejects(() => core.importPlan(plan([{...base(), content: '长'.repeat(4001)}])),
    '本环节台词不能超过 4000 字符。');
  rejects(() => core.importPlan(plan([{...base(), title: 12}])), '环节名称需为文字。');
  rejects(() => core.importPlan(plan([{...base(), topic: 12}])), '本环节要做什么需为文字。');
});

test('#914 台词 4000 字按 Unicode 码点计数，中文/emoji 边界一致', () => {
  for (const ch of ['讲', '😀']) {
    const exact = core.importPlan(plan([{...base(), content: ch.repeat(4000)}]));
    assert.equal(exact[0].content, ch.repeat(4000));
    assert.throws(() => core.updateCue(base(), {content: ch.repeat(4001)}),
      (error) => error instanceof TypeError && error.message === '本环节台词不能超过 4000 字符。');
  }
});

test('#917 非法时长与页面提示一致（0 与 180 边界仍合法）', () => {
  const message = '时长需在 0–180 分钟之间（整数）。';
  for (const minutes of [-1, 181, 1.5, '5', NaN, Infinity]) {
    rejects(() => core.importPlan(plan([{...base(), minutes}])), message);
  }
  const missing = base();
  delete missing.minutes;
  rejects(() => core.importPlan(plan([missing])), message);
  for (const minutes of [0, 1, 180]) {
    assert.equal(core.importPlan(plan([{...base(), minutes}]))[0].minutes, minutes);
  }
});

test('#917 只剩一项时删除给出原因', () => {
  const one = core.create([base()]);
  const next = core.reducer(one, {type: 'remove', id: '01'});
  assert.equal(next.problem, '节目单至少保留 1 个环节。');
  assert.equal(next.cues.length, 1);
});

test('#917 kickoff 页接入中文校验、aria-invalid 与删除禁用原因', () => {
  const app = fs.readFileSync(path.join(WEB, 'assets/js/kickoff-app.js'), 'utf8');
  for (const marker of [
    '环节名称不能为空（不能只有空格）。',
    '环节名称不能超过 ',
    '时长需在 0–180 分钟之间（整数）。',
    '节目单至少保留 1 个环节',
    'setCustomValidity',
    'aria-invalid',
    'aria-description',
    'inputs.title.reportValidity()',
    'inputs.minutes.reportValidity()',
  ]) assert.ok(app.includes(marker), marker);
  const html = fs.readFileSync(path.join(WEB, 'kickoff.html'), 'utf8');
  assert.match(html, /kickoff-core\.js\?v=[^"]*validation=20261224/);
  assert.match(html, /kickoff-app\.js\?v=[^"]*validation=20261224/);
  assert.match(html, /id="edit-form"[^>]*novalidate/);
  assert.match(html, /id="edit-minutes"[^>]*max="180"/);
});
