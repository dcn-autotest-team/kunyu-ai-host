// Programme documents are references to converted pages, never upload bytes or external URLs.
'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const core = require('../web/assets/js/kickoff-core.js');
const cue = (id='01') => ({id,kind:'human',minutes:4,title:'分享',owner:'讲者',topic:'',
  content:'过场',backup:'',question:'',backupQuestion:''});
const deck = {id:'a'.repeat(32),title:'技术分享',pages:29,startPage:3};

test('old v1 plans retain their serialized shape; remove restores the exact original',() => {
  const old = cue(), text = JSON.stringify({schema:'kunyu-kickoff-plan/1',cues:[old]});
  assert.equal(core.exportPlan([old]),text);
  assert.deepEqual(core.importPlan(text),[old]);
  assert.equal(core.exportPlan([core.updateCue(core.updateCue(old,{deck}),{deck:null})]),text);
});

test('attachment survives create, export/import, editing and reorder by cue id (even equal titles)',() => {
  const src=[cue('first'),cue('second')];
  let s=core.create(src);
  const changed=core.reducer(s,{type:'edit',id:'second',patch:{deck}});
  assert.equal(changed.problem,''); s=changed;
  s=core.reducer(s,{type:'edit',id:'second',patch:{content:'调整串词'}});
  s=core.reducer(s,{type:'move',id:'second',direction:-1});
  const loaded=core.importPlan(core.exportPlan(s.cues));
  assert.deepEqual(loaded.map(x=>[x.id,x.deck]),[['second',deck],['first',undefined]]);
  assert.equal(src[1].deck,undefined);
  assert.notEqual(loaded[0].deck,deck);
});

test('upload response defaults to first page; replacing or removing touches only this cue',() => {
  const {startPage, ...returned}=deck;
  const a=core.updateCue(cue('one'),{deck:returned}),b=core.updateCue(cue('two'),{deck});
  assert.deepEqual(a.deck,{...returned,startPage:1});
  const s=core.reducer(core.create([a,b]),{type:'edit',id:'one',patch:{deck:null}});
  assert.equal(s.problem,''); assert.equal('deck' in s.cues[0],false);
  assert.deepEqual(s.cues[1].deck,deck);
});

test('malformed ids, ranges or external references reject instead of staging unusable materials',() => {
  for(const d of [[], {id:deck.id}, {...deck,id:'../a.jpg'}, {...deck,id:deck.id+'\n'},
    {...deck,pages:0}, {...deck,pages:51}, {...deck,pages:'3'}, {...deck,startPage:0},
    {...deck,startPage:30},{...deck,startPage:3.5},{...deck,title:''},
    {...deck,title:'a'.repeat(161)}, {...deck,url:'https://other.invalid/slides'},
    {...deck,id:'javascript:void(0)'}])
    assert.throws(()=>core.importPlan(JSON.stringify({schema:'kunyu-kickoff-plan/1',cues:[{...cue(),deck:d}]})));
  const s=core.create([cue()]);
  const invalid=core.reducer(s,{type:'edit',id:'01',patch:{deck:{...deck,startPage:51}}});
  assert.ok(invalid.problem); assert.equal(invalid.cues,s.cues);
});

test('references cannot bypass the plan-size limit; unavailable metadata is never a silent replacement',()=>{
  const many=Array.from({length:48},(_,i)=>({...cue(String(i)),content:'档'.repeat(300),
    deck:{...deck,title:'文'.repeat(160)}}));
  assert.throws(()=>core.exportPlan(many),/64 KiB/);
  const bound=core.updateCue(cue(),{deck});
  assert.throws(()=>core.updateCue(bound,{deck:{...deck,id:''}}));
  assert.deepEqual(bound.deck,deck);
});


test('title templates follow cue IDs, reset to exact v1, and do not replace deck references', () => {
  const base = [cue('a'), cue('b')];
  const first = core.updateCue(base[0], {titleStyle:'summit', deck});
  const second = core.updateCue(base[1], {titleStyle:'spotlight'});
  const state = core.reducer(core.create([first, second]), {type:'move',id:'b',direction:-1});
  const restored = core.importPlan(core.exportPlan(state.cues));
  assert.deepEqual(restored, [second,first]);
  const reset = core.updateCue(restored[1], {titleStyle:'', deck:null});
  assert.equal(core.exportPlan([reset]), core.exportPlan([base[0]]));
  assert.equal(core.titleStyleLabel(reset.titleStyle), '经典白');
});

test('title templates accept only enumerated keys, never markup, CSS or prototype names', () => {
  for (const titleStyle of ['classic','constructor','__proto__','<b>','url(https://x)',{},['spotlight'],false,null]) {
    const plan = JSON.stringify({schema:'kunyu-kickoff-plan/1', cues:[{...cue(),titleStyle}]});
    assert.throws(() => core.importPlan(plan), /标题卡模板/);
    assert.equal(core.titleStyleLabel(titleStyle), '经典白');
  }
});

test('per-cue voice is optional, validated, preserved, and absent from old plans', () => {
  const old = cue();
  assert.equal(core.exportPlan([old]), JSON.stringify({schema:'kunyu-kickoff-plan/1',cues:[old]}));
  const male = core.updateCue(old, {voice:'zh_xt_m_yunyang'});
  const exported = JSON.parse(core.exportPlan([male]));
  assert.equal(exported.cues[0].voice, 'zh_xt_m_yunyang');
  assert.equal(core.importPlan(core.exportPlan([male]))[0].voice, 'zh_xt_m_yunyang');
  const cleared = core.updateCue(male, {voice:''});
  assert.equal('voice' in cleared, false);
  assert.equal(core.exportPlan([cleared]), core.exportPlan([old]));
  for (const voice of ['bad voice','a'.repeat(65),'../x','default',{},3,['zh_xt_m_yunyang']])
    assert.throws(() => core.updateCue(old, {voice}), /环节音色/);
});
