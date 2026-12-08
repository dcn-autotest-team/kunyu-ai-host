'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = require.resolve('../../web/assets/js/kickoff-core.js');
const {template, create, reducer, layout} = require(source);
const act = (s, type, more) => reducer(s, {type, ...more});
const go = (s, id) => act(act(s, 'preview', {id}), 'take');
const change = (s, id, patch) => act(s, 'edit', {id, patch});
const qa = () => go(create(), '07');
const prepared = () => act(act(qa(), 'draft', {answer: '核准答复'}), 'approve');
function rejected(s, type, more) {
  const next = act(s, type, more);
  assert.ok(next.problem, type);
  assert.deepEqual({...next, problem: s.problem}, s, '拒绝不能改变任何节目、许可或日志');
}

test('浏览器脚本与 CommonJS 均导出四个入口，无 DOM、时钟、网络或存储依赖', () => {
  const context = vm.createContext({});
  vm.runInContext(fs.readFileSync(source, 'utf8'), context);
  assert.deepEqual(Object.keys(context.KunyuKickoffCore).sort(), ['create', 'layout', 'reducer', 'template']);
  assert.equal(context.KunyuKickoffCore.layout().total, 180);
});
test('12 段连续 180 分钟，05 茶歇10分，07 在 T+115 问答2分，12 机动4分', () => {
  const {rows, total} = layout(template);
  assert.equal(total, 180);
  assert.deepEqual(rows.map((r) => r.id), Array.from({length: 12}, (_, i) => String(i + 1).padStart(2, '0')));
  assert.deepEqual([rows[4].kind, rows[4].minutes], ['break', 10]);
  assert.deepEqual([rows[6].start, rows[6].end, rows[6].kind], [115, 117, 'qa']);
  assert.deepEqual([rows[11].kind, rows[11].minutes], ['buffer', 4]);
  assert.equal(rows.filter((r) => r.kind === 'qa').length, 1);
  for (const [i, row] of rows.entries()) {
    assert.equal(row.start, i ? rows[i - 1].end : 0);
    assert.equal(row.end, row.start + row.minutes);
  }
});
test('各场有独立的可编辑稿；模板不可原地改写', () => {
  const a = create(), b = create();
  assert.notEqual(a.cues, b.cues);
  assert.notEqual(a.cues[0], b.cues[0]);
  assert.ok(Object.isFrozen(template[0]));
  assert.deepEqual([a.mode, a.programId, a.previewId, a.qaUsed], ['idle', null, null, false]);
  const before = JSON.stringify(a);
  assert.equal(change(a, '01', {title: '新稿'}).cues[0].title, '新稿');
  assert.equal(JSON.stringify(a), before);
  assert.equal(template[0].title, '正式开场');
});
test('拒绝重复编号、多个问答、无穷时长、非数字时长、空表', () => {
  for (const cues of [[], [template[0], template[0]], [template[6], {...template[6], id: '13'}],
    [{...template[0], minutes: Infinity}], [{...template[0], minutes: '25'}]]) {
    assert.throws(() => create(cues), TypeError);
  }
});
test('预览不影响当前；显式 take 消耗预览；过快双击不能重复上屏', () => {
  const a = go(create(), '01');
  const b = act(a, 'preview', {id: '02'});
  assert.equal(b.programId, '01');
  assert.equal(b.previewId, '02');
  const c = act(b, 'take');
  assert.deepEqual([c.programId, c.previewId, c.mode], ['02', null, 'program']);
  rejected(c, 'take');
  rejected(c, 'preview', {id: '02'});
});
test('就绪稿编辑后不能误播旧稿；改其它段不撤销无关预览；重算相对时间', () => {
  const a = act(create(), 'preview', {id: '02'});
  const b = change(a, '01', {minutes: 7});
  assert.equal(b.previewId, '02');
  assert.equal(layout(b.cues).total, 182);
  assert.equal(layout(b.cues).rows[1].start, 7);
  const c = change(b, '02', {content: '人工核准的新开场'});
  assert.equal(c.previewId, null);
  rejected(c, 'take');
  assert.equal(go(c, '02').programId, '02');
});
test('正播禁止改稿；非法种类、字段污染、错字、越界时间等不可混入', () => {
  const s = go(create(), '01');
  rejected(s, 'edit', {id: '01', patch: {title: '替换正播'}});
  for (const patch of [{id: '99'}, {kind: 'qa'}, {title: ' '}, {owner: {}}, {minutes: -1},
    {minutes: NaN}, {minutes: '0'}, {minutes: 1.8}, {minutes: 181}, {content: 42},
    {backup: '', unexpected: true}, JSON.parse('{"__proto__":{"type":"qa"}}'), {}, null]) {
    rejected(s, 'edit', {id: '02', patch});
  }
  rejected(s, 'edit', {id: '07', patch: {minutes: 3}});
  rejected(s, 'edit', {id: '不存在', patch: {title: 'X'}});
  rejected(s, 'preview', {id: '03X'});
  rejected(s, 'next');
});
test('未上问答时禁止拟答/审答/放行；预览问答仍不能越权操作', () => {
  for (const s of [create(), act(create(), 'preview', {id: '07'}), go(create(), '01'), act(qa(), 'takeover')]) {
    for (const type of ['draft', 'approve', 'release']) rejected(s, type, {answer: '草稿'});
  }
});
test('问答必须按顺序；改一个字即撤销授权，恢复旧字同样须重审', () => {
  const a = qa(); rejected(a, 'release'); rejected(a, 'approve');
  rejected(a, 'draft', {answer: null});
  const blank = act(a, 'draft', {answer: '  \n'}); rejected(blank, 'approve');
  const b = act(a, 'draft', {answer: '版本甲'});
  assert.equal(b.releasedAnswer, '');
  rejected(b, 'release');
  const c = act(b, 'approve');
  assert.equal(c.releasedAnswer, '');
  const d = act(c, 'draft', {answer: '版本乙'});
  assert.equal(d.approvedAnswer, '');
  rejected(d, 'release');
  const e = act(d, 'draft', {answer: '版本甲'});
  rejected(e, 'release');
  assert.equal(act(act(e, 'approve'), 'release').releasedAnswer, '版本甲');
});
test('一次放行彻底消耗整场额度；离开并重新进入不能重复播或泄漏草稿', () => {
  const a = act(prepared(), 'release');
  assert.deepEqual([a.qaUsed, a.stagedAnswer, a.approvedAnswer, a.releasedAnswer], [true, '', '', '核准答复']);
  for (const type of ['draft', 'approve', 'release']) rejected(a, type, {answer: '试图再答'});
  assert.equal(a.eventLog.filter((e) => e.type === 'release').length, 1);
  assert.ok(!JSON.stringify(a.eventLog).includes('核准答复'));
  const b = go(a, '08');
  assert.deepEqual([b.qaUsed, b.releasedAnswer], [true, '']);
  rejected(go(b, '07'), 'release');
});
test('别的环节切入也撤销未使用的问答授权', () => {
  const s = go(go(prepared(), '08'), '07');
  assert.equal(s.approvedAnswer, '');
  rejected(s, 'release');
});
test('真人接管清空当前画面、待播、未审/已审/已放行的回答，恢复不能直接 take', () => {
  for (const old of [prepared(), act(prepared(), 'release')]) {
    const before = act(old, 'preview', {id: '08'});
    const cut = act(before, 'takeover');
    assert.deepEqual([cut.mode, cut.programId, cut.previewId, cut.stagedAnswer, cut.approvedAnswer, cut.releasedAnswer],
      ['takeover', null, null, '', '', '']);
    assert.equal(cut.qaUsed, before.qaUsed);
    rejected(cut, 'take'); rejected(cut, 'release');
    const next = act(cut, 'preview', {id: '08'});
    assert.deepEqual([next.mode, next.programId], ['takeover', null]);
    assert.equal(act(next, 'take').programId, '08');
    assert.equal(go(cut, '07').releasedAnswer, '');
  }
});
test('reset 开新一轮并保留编辑过的节目单，清空所有旧许可', () => {
  const edited = change(create(), '03', {title: '新节目名称'});
  const before = act(act(act(go(edited, '07'), 'draft', {answer: '上轮答案'}), 'approve'), 'release');
  const reset = act(before, 'reset');
  assert.deepEqual(reset, create(edited.cues));
  assert.equal(reset.cues[2].title, '新节目名称');
  rejected(reset, 'take'); rejected(go(reset, '07'), 'release');
});

test('0 分钟表示跳过，该段不可预览；问答取消时后续提前，不占时且无应答授权', () => {
  const s = change(act(create(), 'preview', {id: '07'}), '07', {minutes: 0});
  assert.equal(s.previewId, null);
  assert.equal(s.cues[6].minutes, 0);
  const plan = layout(s.cues);
  assert.deepEqual([plan.total, plan.rows[6].start, plan.rows[6].end, plan.rows[7].start], [178, 115, 115, 115]);
  rejected(s, 'preview', {id:'07'}); rejected(s, 'take'); rejected(s, 'release');
  assert.equal(go(s, '08').programId, '08');
  assert.equal(go(change(s, '07', {minutes: 2}), '07').programId, '07');
});

test('中断问答后旧段永久封锁到 reset，无论原答案是否已放行；不影响新段', () => {
  for (const old of [prepared(), act(prepared(), 'release')]) {
    const cut = act(old, 'takeover');
    assert.deepEqual(cut.interruptedIds, ['07']);
    rejected(cut, 'preview', {id: '07'}); rejected(cut, 'take'); rejected(cut, 'release');
    const next = go(cut, '08');
    assert.equal(next.programId, '08');
    rejected(next, 'preview', {id: '07'});
    const second = act(next, 'takeover');
    assert.deepEqual(second.interruptedIds, ['07', '08']);
    for (const id of ['07', '08']) rejected(second, 'preview', {id});
    assert.equal(go(second, '09').programId, '09');
    const reset = act(second, 'reset');
    assert.deepEqual(reset.interruptedIds, []);
    assert.equal(go(reset, '07').programId, '07');
  }
});
