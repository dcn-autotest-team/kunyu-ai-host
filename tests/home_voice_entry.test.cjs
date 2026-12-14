// Service-free CI: execute the real entry module without npm packages.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');
const script = readFileSync(join(__dirname, '../web/assets/js/home-voice-chat.js'), 'utf8');

function fixture(search, fetch) {
  function elem() {
    return Object.assign(new EventTarget(), {
      replaceChildren() {}, hidden:false, open:false, showModal() {this.open=true;},
      close() {this.open=false;this.dispatchEvent(new Event('close'));},
    });
  }
  const e=elem(), dialog=elem(), status=elem(), log=elem(), retry=elem(), stop=elem();
  const doc=elem(), window=elem(); e.parentElement=elem(); doc.body=elem();
  doc.body.classList={contains:()=>false}; doc.hidden=false;
  doc.getElementById=k=>({homeVoiceStart:e,homeVoiceChat:dialog})[k];
  dialog.querySelector=k=>({'[role=status]':status,'[role=log]':log,'[data-retry]':retry,'[data-stop]':stop})[k];
  let mic=0; const navigator={mediaDevices:{getUserMedia(){mic++; throw Error('unexpected mic');}}};
  Object.assign(window,{isSecureContext:true,AudioWorkletNode:class {}});
  const location=new URL('https://example.test/kunyu/index.html'+search);
  vm.runInNewContext(script,{document:doc,window,navigator,location,fetch,URL,URLSearchParams,
    AbortController,setTimeout,clearTimeout,Event,MutationObserver:class{observe(){}},
    AudioContext:class {resume(){return Promise.resolve();} close(){return Promise.resolve();}},
  });
  return {e,dialog,window,status,stop,mic:()=>mic};
}

test('audience and program projection never request the mic, even on a synthetic click', ()=>{
  for(const search of ['?program_output=1&show_control=0','?role=viewer&show_control=0']) {
    const f=fixture(search,()=>assert.fail('should not fetch')); assert.equal(f.e.hidden,true);
    f.e.dispatchEvent(new Event('click'));assert.equal(f.mic(),0);assert.equal(f.dialog.open,false);
  }
});
test('plain homepage and stage-control page both show the entry', ()=>{
  const plain = fixture('', ()=>assert.fail('should not fetch'));
  assert.equal(plain.e.hidden, false);
  const stage = fixture('?show_control=1', ()=>assert.fail('should not fetch'));
  assert.equal(stage.e.hidden, false);
});
test('private prefix access is checked before microphone permission',async ()=>{
  const calls=[];
  const f=fixture('?show_control=0',async (url,opts)=>{calls.push([url.pathname,opts.method]);return {ok:false,status:403};});
  assert.equal(f.e.hidden,false);assert.equal(f.mic(),0);
  f.e.dispatchEvent(new Event('click'));await new Promise(setImmediate);
  assert.deepEqual(calls,[['/kunyu/api/home-chat/access','GET']]);assert.equal(f.mic(),0);
  assert.match(f.status.textContent,/无法确认对话权限/);
  assert.doesNotMatch(f.status.textContent,/本机未开通|管理员尚未/);
});
test('only a recognized home-chat response can attribute a device denial', async ()=>{
  for (const [response, message] of [
    [Response.json({reason:'device_not_enabled'}, {status:403}), /本机未开通/],
    [Response.json({reason:'home_entry_required'}, {status:403}), /入口验证失败/],
    [Response.json({message:'请从本站首页开始对话。'}, {status:403}), /入口验证失败/],
    [Response.json({message:'管理员尚未为这台设备开放语音对话。'}, {status:403}), /本机未开通/],
    [Response.json({reason:'unknown',message:'管理员尚未为这台设备开放语音对话。'}, {status:403}), /无法确认/],
    [new Response('gateway detail',{status:403}), /无法确认/],
    [new Response('gateway detail',{status:403,headers:{'Content-Type':'application/json'}}), /无法确认/],
    [new Response('gateway detail',{status:401}), /登录状态未确认/],
    [new Response('gateway detail',{status:429}), /繁忙/],
    [new Response('gateway detail',{status:503}), /暂时不可用/],
    [new Response('<html>gateway detail</html>'), /暂时无法确认/],
    [Response.json({available:false}), /暂时无法确认/],
  ]) {
    const f=fixture('',async ()=>response);
    f.e.dispatchEvent(new Event('click')); await new Promise(setImmediate);
    assert.match(f.status.textContent,message); assert.doesNotMatch(f.status.textContent,/gateway detail/);
    assert.equal(f.mic(),0);
  }
});
test('closing during access check fences late replies without mic permission',async ()=>{
  let finish;const f=fixture('?show_control=0',()=>new Promise(r=>{finish=r;}));
  f.e.dispatchEvent(new Event('click'));f.stop.dispatchEvent(new Event('click'));
  finish({ok:true});await new Promise(setImmediate);assert.equal(f.mic(),0);assert.equal(f.dialog.open,false);
});
