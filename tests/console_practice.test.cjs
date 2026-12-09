// Exercise the actual bindings, not a second implementation of the practice state machine.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), vm = require('node:vm'), path = require('node:path');
const web = path.join(__dirname, '../web');
const html = fs.readFileSync(path.join(web,'console.html'),'utf8');
const js = fs.readFileSync(path.join(web,'assets/console.js'),'utf8');
function mount() {
  const nodes = new Map(), commands = [], prefs = {}; let active;
  function node(id) {
    const handlers = {};
    return {id, dataset:{}, attrs:{}, hidden:false, disabled:false, value:'', textContent:'',
      addEventListener(type,fn){(handlers[type] ||= []).push(fn);}, setAttribute(k,v){this.attrs[k]=v;},
      focus(){active=this;}, matches(){return false;}, querySelectorAll(){return [];},
      fire(type,e={}){for(const fn of handlers[type]||[]) fn(e);}};
  }
  for (const m of html.matchAll(/<[^>]+\bid="([^"]+)"[^>]*>/g)) {
    const el=node(m[1]); el.hidden=/\shidden(?:\s|>)/.test(m[0]); nodes.set(el.id,el);
  }
  const $=id=>nodes.get(id), body=node('body'), win=node('window');
  const c={document:{body,getElementById:$,querySelectorAll(){return [];},get activeElement(){return active;}},
    window:win,location:{search:'?actor=ux-test'},URLSearchParams,
    localStorage:{getItem:k=>prefs[k]||'',setItem(k,v){prefs[k]=v;},removeItem(k){delete prefs[k];}},
    cmd(...a){commands.push(a);}, notices:[], session:{revision:9,stage:{connected:true,stale:false,applied_revision:9},
      program:{scene:'avatar_live'},preview:{scene:'holding',data:{title:'正式候场'}}}};
  vm.runInNewContext(js.replace('    startLoops();', () => `state=session;stateAt=Date.now();runShowCommand=cmd;canWrite=()=>true;showToast=msg=>notices.push(msg);
     bind(); globalThis.inspect=()=>JSON.stringify(state); globalThis.refreshTask=renderDirectorTask;`),c);
  return {$,c,commands,win,body,focus:()=>active};
}
const shift = () => ({key:'Enter',shiftKey:true,preventDefault(){this.defaultPrevented=true;},stopPropagation(){}});
const lesson = require('../web/assets/console-rehearsal.js');
test('editing, applying, requesting and receiving are distinct; the output waits for its receipt', () => {
  const s=lesson.create();
  s.selected='lower_third';
  s.drafts.lower_third.title='   ';
  assert.equal(lesson.apply(s),false);
  s.drafts.lower_third.title='  周舟  ';
  assert.equal(lesson.apply(s),true); assert.equal(s.preview.title,'周舟');
  s.drafts.lower_third.title='许青';
  assert.equal(s.preview.title,'周舟'); assert.ok(lesson.dirty(s));
  assert.equal(lesson.request(s,'take'),false); assert.equal(lesson.apply(s),true);
  assert.ok(lesson.request(s,'take')); assert.equal(s.program.scene,'avatar_live');
  assert.equal(lesson.request(s,'take'),false);
  lesson.acknowledge(s);
  assert.equal(s.program.title,'许青'); assert.ok(lesson.takeBlock(s));
  assert.ok(lesson.request(s,'rollback')); assert.equal(s.program.title,'许青');
  lesson.acknowledge(s); assert.equal(s.program.scene,'avatar_live'); assert.equal(s.complete,false,'wrong guest is not the brief');
  s.drafts.lower_third.title='林岚'; lesson.apply(s);
  lesson.request(s,'take'); lesson.acknowledge(s);
  lesson.request(s,'rollback'); lesson.acknowledge(s);
  assert.ok(s.complete); assert.equal(lesson.request(s,'take'),false);
});
test('independent brief is scored on the actual card, receipt and recovery, not an action count', () => {
  const s=lesson.create('break'); s.selected='holding';
  for(const title of ['错误标题','茶歇十分钟']){
    s.drafts.holding.title=title; lesson.apply(s);
    lesson.request(s,'take'); lesson.acknowledge(s);
    assert.equal(s.complete,false);
    lesson.request(s,'rollback'); lesson.acknowledge(s);
    assert.equal(s.complete,title==='茶歇十分钟');
  }
});
test('changing workspace mode retains the programme; only expert shortcut cuts',()=>{
  const {$,c,win,commands,body,focus}=mount(),live=c.inspect();
  $('directorMode').value='expert'; $('directorMode').fire('change');
  assert.equal(body.dataset.directorView,'expert');assert.ok($('normalTask').hidden);
  $('directorMode').value='normal';$('directorMode').fire('change');assert.ok(!$('normalTask').hidden);
  assert.equal(c.inspect(),live);assert.deepEqual(commands,[]);
  $('btnTake').disabled=false;win.fire('keydown',shift());assert.equal(focus(),$('btnTake'));assert.deepEqual(commands,[]);
  $('directorMode').value='expert';$('directorMode').fire('change');win.fire('keydown',shift());assert.equal(commands.length,1);
});
test('ordinary review distinguishes stale, waiting and exact receipt; no venue-proof claim',()=>{
  const {$,c}=mount(); c.refreshTask(); assert.match($('normalReceipt').textContent,/舞台已应用/);
  assert.match($('normalReceipt').textContent,/现场/);
  for(const [stale,ack,pattern] of [[true,9,/过期/],[false,8,/等待舞台确认/],[false,10,/等待舞台确认/],[false,'9',/等待舞台确认/]]) {
    c.session.stage.stale=stale;c.session.stage.applied_revision=ack;c.refreshTask();assert.match($('normalReceipt').textContent,pattern);
  }
});

test('ordinary TAKE cannot cut another cue arriving between pointer down and click or while stage is stale',()=>{
  const {$,c,commands}=mount(); $('btnTake').disabled=false;
  $('btnTake').fire('pointerdown'); c.session.preview.data.title='另一张卡';
  $('btnTake').fire('click'); assert.deepEqual(commands,[]); assert.match(c.notices.at(-1),/重新核对/);
  c.session.stage.stale=true; $('btnTake').fire('pointerdown'); $('btnTake').fire('click');
  assert.deepEqual(commands,[]); assert.match(c.notices.at(-1),/过期/);
  c.session.stage.stale=false; $('btnTake').fire('pointerdown'); $('btnTake').fire('click');
  assert.equal(commands.length,1); assert.equal(commands[0][0],'take');
});
