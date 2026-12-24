'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {createRunner} = require('../web/assets/js/meeting-agenda-runner.js');
const tick = () => new Promise(resolve => setImmediate(resolve));
const deferred = () => { let resolve, reject; const promise = new Promise((a,b) => { resolve=a; reject=b; }); return {promise,resolve,reject}; };
const cue = (id, kind='fixed', content='主持词 ' + id, minutes=5) => ({id,title:'环节 '+id,kind,minutes,content});
const completed = ({commandId}) => ({completed:true,commandId});
const stopped = ({commandId}) => ({stopped:true,commandId});
function setup(spec = {}) {
  const sent = [], stops = [], states = [];
  const r = createRunner({
    guard:spec.guard || (()=>true),
    speak:arg => {sent.push(arg); return (spec.speak || completed)(arg);},
    stop:arg => {stops.push(arg); return (spec.stop || stopped)(arg);},
    autoAdvance:!!spec.auto,
    onState:s => {states.push(s); if (spec.onState) spec.onState(s);}
  });
  return {r,sent,stops,states};
}

test('arm snapshots the authored programme; no effect on load, arm, duplicate start or fresh page', async () => {
  const {r,sent} = setup(), plan=[cue('open'),cue('skip','fixed','do not send',0),cue('close')];
  assert.equal(r.start(),false); assert.equal(r.getState().phase,'idle'); assert.ok(r.arm(plan));
  plan[0].content='mutated'; assert.equal(sent.length,0); assert.ok(r.start()); assert.equal(r.start(),false);
  await tick(); assert.deepEqual(sent.map(x=>x.text),['主持词 open','主持词 close']);
  assert.equal(new Set(sent.map(x=>x.commandId)).size,2);
  assert.equal(r.getState().phase,'complete'); assert.deepEqual(r.getState().ledger.map(x=>x.status),['completed','skipped','completed']);
  assert.equal(setup().r.getState().phase,'idle'); assert.equal(r.continue(),false);
});

test('human / break / controlled Q&A / buffer / empty fixed cue hold instead of timers or invented narration', async () => {
  const {r,sent}=setup(), plan=['human','break','qa','buffer','fixed'].map((k,i)=>cue('x'+i,k,k==='human'?'请嘉宾登台。':''));
  r.arm(plan);r.start();
  for (let i=0;i<plan.length;i++) {
    await tick(); assert.equal(r.getState().phase,'waiting'); assert.equal(r.getState().currentId,plan[i].id);
    await tick(); assert.equal(r.getState().index,i); assert.ok(r.continue()); assert.equal(r.continue(),false);
  }
  await tick();assert.equal(r.getState().phase,'complete');assert.deepEqual(sent.map(x=>x.text),['请嘉宾登台。']);
});

test('one-shot auto mode plays every segment through without operator confirmation', async () => {
  const {r,sent} = setup({auto:true});
  const plan=[cue('a'),cue('b','human','请嘉宾登台。'),cue('c','break',''),cue('d','qa',''),cue('e','buffer','机动时间，稍作调整。'),cue('f')];
  r.arm(plan); assert.ok(r.start());
  for (let i=0;i<20 && r.getState().phase!=='complete';i++) await tick();
  assert.equal(r.getState().phase,'complete');
  assert.equal(r.getState().index,plan.length);
  assert.deepEqual(sent.map(x=>x.text),['主持词 a','请嘉宾登台。','机动时间，稍作调整。','主持词 f']);
  assert.deepEqual(r.getState().ledger.map(x=>x.status),
    ['completed','completed','completed','completed','completed','completed']);
  assert.equal(r.continue(),false);
});

test('one-shot can be switched on at an existing manual hold', async () => {
  const {r,sent} = setup();
  const plan=[cue('a','human','请嘉宾登台。'),cue('b','break',''),cue('c')];
  r.arm(plan); assert.ok(r.start()); await tick();
  assert.equal(r.getState().phase,'waiting');
  assert.ok(r.playThrough());
  for (let i=0;i<20 && r.getState().phase!=='complete';i++) await tick();
  assert.equal(r.getState().phase,'complete');
  assert.deepEqual(sent.map(x=>x.text),['请嘉宾登台。','主持词 c']);
  assert.deepEqual(r.getState().ledger.map(x=>x.status),['completed','completed','completed']);
});

test('re-arming a reused runner after playThrough restores the configured manual holds', async () => {
  const {r,sent} = setup();
  r.arm([cue('a','human','请嘉宾登台。'),cue('b')]); assert.ok(r.start()); await tick();
  assert.equal(r.getState().phase,'waiting');
  assert.ok(r.playThrough());
  for (let i=0;i<20 && r.getState().phase!=='complete';i++) await tick();
  assert.equal(r.getState().phase,'complete');
  // A fresh programme must not inherit one-shot from the previous run.
  r.arm([cue('c','human','请下一位。'),cue('d')]); assert.ok(r.start()); await tick();
  assert.equal(r.getState().phase,'waiting');
  assert.equal(r.getState().currentId,'c');
  assert.deepEqual(sent.map(x=>x.text),['请嘉宾登台。','主持词 b','请下一位。']);
});

test('takeover aborts synchronously, requests one stop, ignores late completion, never replays the interrupted cue', async () => {
  const speech=deferred(), cancel=deferred();
  const {r,sent,stops}=setup({speak:x=>x.cue.id==='one'?speech.promise:completed(x),stop:()=>cancel.promise});
  r.arm([cue('one'),cue('two')]);r.start();await tick();
  assert.ok(r.takeover());assert.equal(sent[0].signal.aborted,true);assert.equal(stops.length,1);
  assert.equal(r.getState().phase,'taken-over');assert.equal(r.getState().ledger[0].status,'uncertain');
  assert.equal(r.takeover(),false);assert.equal(r.resumeNext(),false);assert.equal(r.finish(),false);
  speech.resolve(completed(sent[0]));await tick();assert.equal(sent.length,1);
  cancel.resolve(stopped(stops[0]));await tick();assert.equal(r.getState().stopState,'confirmed');assert.equal(sent.length,1);
  assert.ok(r.resumeNext());await tick();assert.deepEqual(sent.map(x=>x.cue.id),['one','two']);
  assert.equal(r.getState().phase,'complete');assert.equal(r.getState().ledger[0].status,'uncertain');
});

test('HTTP accepted, screen applied, wrong utterance or failure is uncertain; no automatic retry, stale stop no confirmation', async t => {
  for (const value of [{accepted:true},{applied:true},{completed:true,commandId:'different'},null,'reject']) {
    await t.test(String(value?.commandId || JSON.stringify(value)),async ()=>{
      const {r,sent,stops}=setup({speak:()=>value==='reject'?Promise.reject(Error()):value,stop:()=>({stopped:true,commandId:'unrelated'})});
      r.arm([cue('a'),cue('b')]);r.start();await tick();assert.equal(sent.length,1);assert.equal(stops.length,1);
      assert.equal(r.getState().phase,'taken-over');assert.equal(r.getState().stopState,'unconfirmed');assert.equal(r.resumeNext(),false);
      assert.ok(r.confirmStopped());assert.equal(sent.length,1);assert.ok(r.finish());assert.equal(r.getState().phase,'complete');
    });
  }
});

test('guard fails closed at start and before the next output even after an exact completion', async () => {
  let owns=false;
  const {r,sent}=setup({guard:()=>owns,speak:x=>{owns=false;return completed(x);}});
  r.arm([cue('a'),cue('b')]);assert.equal(r.start(),false);owns=true;r.start();await tick();
  assert.equal(r.getState().phase,'taken-over');assert.equal(r.getState().index,1);assert.equal(r.resumeNext(),false);
  owns=true;r.resumeNext();await tick();assert.deepEqual(sent.map(x=>x.cue.id),['a','b']);
});

test('observer can take over during pre-dispatch notification: no stray speech and no permanently stuck cue', async () => {
  let instance, once=true;
  const {r,sent,stops}=setup({onState:s=>{if(once&&s.ledger[0]?.status==='speaking'){once=false;instance.takeover();}}});
  instance=r;r.arm([cue('a')]);r.start();await tick();
  assert.equal(sent.length,0);assert.equal(stops.length,0);assert.equal(r.getState().ledger[0].status,'pending');
  assert.ok(r.resumeNext());await tick();assert.equal(sent.length,1);assert.equal(r.getState().phase,'complete');
});

test('takeover at a manual hold skips to following cue on explicit handback; no spurious stop', async () => {
  const {r,sent,stops}=setup(); r.arm([cue('speaker','human'),cue('close')]);r.start();await tick();
  r.takeover();assert.equal(r.continue(),false);assert.equal(stops.length,0);assert.equal(r.getState().ledger[0].status,'handed-over');
  assert.ok(r.resumeNext());await tick();assert.deepEqual(sent.map(x=>x.cue.id),['speaker','close']);
});

test('disarm or takeover before start sends nothing, and invalid replacement does not overwrite armed state',async ()=>{
  const {r,sent}=setup();
  assert.throws(()=>r.arm([cue('bad id!')]));assert.throws(()=>r.arm([cue('x'),cue('x')]));
  assert.throws(()=>r.arm([cue('zero','fixed','hello',0)])); assert.ok(r.arm([cue('ok')]));
  assert.equal(r.arm([cue('replace')]),false);assert.ok(r.takeover());assert.equal(r.getState().phase,'idle');
  assert.equal(r.start(),false);assert.equal(r.resumeNext(),false);await tick();assert.equal(sent.length,0);
});

test('operator confirmation while a stop hangs does not authorize old callbacks or resume on its own',async ()=>{
  const pending=deferred(), cancel=deferred();const {r,sent}=setup({speak:()=>pending.promise,stop:()=>cancel.promise});
  r.arm([cue('a')]);r.start();await tick();r.takeover();assert.ok(r.confirmStopped());assert.equal(r.getState().phase,'taken-over');
  r.finish();r.arm([cue('new')]);cancel.resolve({stopped:false});pending.resolve(completed(sent[0]));await tick();
  assert.equal(r.getState().phase,'armed');assert.equal(r.getState().currentId,'new');assert.equal(r.getState().stopState,'none');
  assert.equal(sent.length,1);assert.equal(r.getState().ledger[0].status,'pending');
});
