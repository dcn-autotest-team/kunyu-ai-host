'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const core = require('../../web/assets/js/kickoff-core.js');
const catalog = () => require('../../web/assets/js/kickoff-desk-programs.js')(core);

test('编导可以明确选用 120 分钟；原始 180 分钟、专题和空白模板不变', () => {
  const choices = catalog();
  assert.deepEqual(choices.map(x => x.id), ['annual-180', 'annual-120', 'meeting-90', 'blank']);
  assert.equal(choices[0],core.templates[0]); assert.equal(choices[2],core.templates[1]);
  const plan=choices[1].cues, {rows,total}=core.layout(plan);
  assert.equal(total,120); assert.equal(rows.at(-1).end,120);
  assert.equal(plan.filter(c=>c.kind==='qa' && c.minutes>0).length,1);
  assert.equal(core.layout(core.create().cues).total,180);
  assert.equal(plan.find(c=>c.kind==='break').minutes,10);
  assert.match(plan.find(c=>c.kind==='break').content,/十分钟/);
  const state=core.create(plan);
  assert.equal(state.programId,null); assert.equal(state.previewId,null);
  const updated=core.reducer(state,{type:'edit',id:'02',patch:{title:'模拟致辞',minutes:13}});
  assert.equal(core.layout(updated.cues).total,121);
  const imported=core.importPlan(core.exportPlan(updated.cues));
  assert.equal(imported.find(c=>c.id==='02').title,'模拟致辞'); assert.equal(core.layout(imported).total,121);
  assert.equal(core.layout(catalog()[1].cues).total,120);
  assert.equal(core.layout(core.templates[0].cues).total,180);
});
