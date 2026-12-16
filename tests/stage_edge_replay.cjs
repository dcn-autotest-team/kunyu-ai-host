// Tests the production handlers with a deterministic clock and sender. No live meeting.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const root = path.resolve(__dirname, '..');
const html = fs.readFileSync(path.join(root,'web/index.html'),'utf8');
const agent = fs.readFileSync(path.join(root,'web/assets/js/show-agent.js'),'utf8');
function between(s, a, b) {
    const i = s.indexOf(a), j = s.indexOf(b,i);
    assert.ok(i >= 0 && j > i, 'production handler boundaries: ' + a);
    return s.slice(i,j);
}
function setup(program = true, audio = null) {
    const timers = new Map(), calls = [], history = [], messages = [];
    let now = 1000, id = 0, observe;
    function later(fn, ms) { timers.set(++id, {at: now+ms,fn}); return id; }
    function advance(ms) {
        const end = now+ms;
        for (;;) {
            const first = [...timers].sort((a,b)=>a[1].at-b[1].at)[0];
            if (!first || first[1].at > end) break;
            timers.delete(first[0]); now=first[1].at; first[1].fn();
        }
        now=end;
    }
    const classes = new Set(), stage = {hidden:true};
    const body = {dataset:{},classList:{contains:v=>classes.has(v), add:v=>classes.add(v),
        remove:v=>classes.delete(v),toggle:(v,on)=>on?classes.add(v):classes.delete(v)}};
    const ctx = {URLSearchParams, Intl, console, KunyuCaption:require('../web/assets/js/caption-text'), location:{search: program?'?program_output=1':''},
        document:{body,readyState:'loading',getElementById:n=>n==='bigscreen'?stage:n==='audio'?audio:null,
            addEventListener(){},querySelectorAll:()=>[],querySelector:()=>null,fullscreenElement:null, documentElement:{}}, localStorage:{getItem:()=>null},
        sessionid:7, connectSeq:1, connState:'idle', _capDrawerOpen:false,
        setTimeout:later,clearTimeout:n=>timers.delete(n), performance:{now:()=>now},
        MutationObserver:class { constructor(fn){observe=fn} observe(){} },
        finishSubtitleReveal(){}, recordCaption:t=>history.push(t), renderSubtitle(){},
        renderBigscreenSubtitle(){}, statusNow(){}, captureFrame(){}, send:m=>messages.push(m),
        addEventListener(){}, kunyuAllowAutoBigscreen:()=>false, start:()=>calls.push('start'),
        stop:()=>calls.push('stop'), dispatchEvent(){}, CustomEvent:class {}};
    ctx.window=ctx; vm.createContext(ctx);
    const run = code=>vm.runInContext(code,ctx);
    // Inject only test seams within the original closure; command, caption, state and acknowledgements stay real.
    const seam = `send = m=>window.send(m); statusNow=()=>{}; captureFrame=()=>{};
        // PR#48 起 handleCommand 会校验来源 socket（旧 socket 不回 ack）；夹具没有真实
        // socket，这里默认沿用当前 st.ws，保证回执语义与生产一致。
        window.command=(m, ws)=>handleCommand(m, ws===undefined ? st.ws : ws);
        window.track=trackSubtitle; window.mode=applyCaptions; window.tally=()=>st.speaking;`;
    run(agent.replace('    // ─── 对外接口', seam + '\n    // ─── 对外接口'));
    run(between(html, 'let _capTimer =', 'function renderSubtitle()') +
        between(html,'function appendSubtitleCue(', '// ─── 屏幕资料侧栏') +
        between(html,'function displaySubtitle(', '// ─── 完整字幕抽屉'));
    run('reportCaptionEvent=(d,s,t)=>track(d,s,t);');
    return {ctx,run,classes,stage,calls,history,messages,advance,show:old=>observe([{oldValue:old}]),
            cmd:async(id,action,args={})=>{await ctx.command({id,action,args});return messages.find(m=>m.id===id);}};
}
test('latest stop wins; ordinary reconnect still starts once', async()=>{
    const f=setup(); await f.cmd('r','avatar_reconnect'); f.advance(100); await f.cmd('s','avatar_stop');
    f.advance(700); assert.deepEqual(f.calls,['stop','stop']);
    await f.cmd('r2','avatar_reconnect'); f.advance(700);
    assert.deepEqual(f.calls,['stop','stop','stop','start']);
});
test('explicit projection command opens the overlay before the stage connects; program output still needs native fullscreen',async()=>{
    // 2026-12-10 起：编导台显式 display_set 是现场指令，即使舞台还没连上节目也要把
    // 大屏层拉起来（否则操作员点了「舞台大屏」什么也看不到）。普通监视屏
    // （非 program_output）可 ack；正式节目输出仍需原生全屏，见下一条用例。
    const f=setup(false); const a=await f.cmd('d','display_set',{bigscreen:true});
    assert.equal(f.stage.hidden,false); assert.equal(a.ok,true); assert.equal(a.result.applied,true);
});
test('formal program without native fullscreen cannot claim a successful projection',async()=>{
    const f=setup(); f.ctx.kunyuAllowAutoBigscreen=()=>true;
    const b=await f.cmd('d','display_set',{bigscreen:true});
    assert.equal(f.stage.hidden,false); assert.equal(b.ok,false); assert.equal(b.result.applied,false);
});
test('guest final during host playout never cuts the host or changes host-only visibility',()=>{
    const f=setup(); f.ctx.mode({mode:'host_only',visible:true});
    f.run("displaySubtitle({status:'start',text:'主持',_remote_speech_id:7});displaySubtitle({from:'user',status:'end',text:'嘉宾'});");
    assert.deepEqual(f.history,['嘉宾']); assert.equal(f.ctx.tally(),true);
    assert.equal(f.run('_subBuf'),'主持'); assert.equal(f.classes.has('show-caption-user'),false);
    f.run("displaySubtitle({status:'end',text:'主持',_remote_speech_id:7})");
    assert.deepEqual(f.history,['嘉宾','主持']); assert.equal(f.ctx.tally(),false);
    assert.deepEqual(f.messages.filter(x=>x.type==='caption').map(x=>x.data.text),f.history);
});
test('re-enabling captions in multi-class projection never replays completed speech',()=>{
    const f=setup(); f.classes.add('bigscreen-on'); f.classes.add('directed-projection');
    f.run("displaySubtitle({status:'start',text:'结束',_remote_speech_id:8})");
    f.show('bigscreen-on directed-projection captions-off'); assert.equal(f.run('_subBuf'),'结束');
    f.run("displaySubtitle({status:'end',text:'结束',_remote_speech_id:8})");
    f.show('bigscreen-on directed-projection captions-off'); assert.equal(f.run('_subBuf'),'');
    assert.deepEqual(f.history,['结束']);
});

test('guest final does not turn an interrupted host into a completed sentence',()=>{
    const f=setup(); f.ctx.mode({mode:'host_only',visible:true});
    f.run("displaySubtitle({status:'start',text:'未播完',_remote_speech_id:71});displaySubtitle({from:'user',status:'final',text:'插话'});");
    f.run("displaySubtitle({status:'end',cancelled:true,text:'未播完',_remote_speech_id:71});displaySubtitle({status:'end',text:'未播完',_remote_speech_id:71})");
    assert.deepEqual(f.history,['插话']); assert.equal(f.ctx.tally(),false);
    assert.deepEqual(f.messages.filter(x=>x.type==='caption').map(x=>x.data.text),['插话']);
});
test('two successive reconnects complete only the latest request', async()=>{
    const f=setup(); await f.cmd('r','avatar_reconnect'); f.advance(100);
    await f.cmd('r2','avatar_reconnect'); f.advance(650); assert.deepEqual(f.calls,['stop','stop']);
    f.advance(50); assert.deepEqual(f.calls,['stop','stop','start']);
});
test('formal program waits for native activation before a successful acknowledgment',async()=>{
    const f=setup(); f.ctx.kunyuAllowAutoBigscreen=()=>true;
    f.ctx.enterBigScreen=async()=>{ f.stage.hidden=false; await Promise.resolve(); f.ctx.document.fullscreenElement=f.ctx.document.documentElement; };
    const a=await f.cmd('d','display_set',{bigscreen:true});
    assert.equal(a.ok,true); assert.equal(a.result.applied,true);
});

function overlapSurfaces() {
    const f=setup();
    const doc=f.ctx.document, captionAnnounce={textContent:''}; let css='';
    const get=doc.getElementById;
    doc.getElementById=id=>id==='captionAnnounce'?captionAnnounce:get(id);
    doc.createElement=()=>({}); doc.head={appendChild:el=>{css=el.textContent;}};
    f.run(between(agent,'function installStyles()', '    // ─── 对外接口')+';installStyles()');
    // Evaluate the installed display:none rules against the two simulated body
    // states; do not infer visibility from _subBuf or from speaking alone.
    const hidden=id=>css.split('}').some(block=>{
        const [selectors,decl]=block.split('{'); if (!/display:\s*none/.test(decl || '')) return false;
        return selectors.split(',').some(raw=>{
            const s=raw.trim(); if (!s.endsWith(' #'+id)) return false;
            const no=[...s.matchAll(/:not\(\.([\w-]+)\)/g)].map(x=>x[1]);
            const yes=[...s.replace(/:not\([^)]+\)/g,'').matchAll(/\.([\w-]+)/g)].map(x=>x[1]);
            return no.every(k=>!f.classes.has(k)) && yes.every(k=>f.classes.has(k));
        });
    });
    const project=on=>{
        f.ctx.document.fullscreenElement=on?doc.body:null; f.stage.hidden=!on;
        for (const c of ['bigscreen-on','directed-projection']) on?f.classes.add(c):f.classes.delete(c);
    };
    const host=id=>f.run(`displaySubtitle({status:'start',text:'主持的整句',_remote_speech_id:${id}})`);
    const guest=()=>f.run("displaySubtitle({from:'user',status:'final',text:'会场发言'})");
    const end=id=>f.run(`displaySubtitle({status:'end',text:'主持的整句',_remote_speech_id:${id}})`);
    return {f,hidden,project,host,guest,end,captionAnnounce};
}
test('after leaving projection, host-only hides the local guest turn without cancelling host playout',()=>{
    const {f,hidden,project,host,guest,end,captionAnnounce}=overlapSurfaces();
    project(true); f.ctx.mode({mode:'all',visible:true}); host(100);
    f.ctx.mode({mode:'all',visible:false}); project(false);
    f.ctx.mode({mode:'host_only',visible:true}); guest();
    assert.equal(hidden('videoCaption'),true,'the exited projection is a local monitor');
    assert.equal(f.ctx.tally(),true); assert.deepEqual(f.history,['会场发言']);
    assert.equal(captionAnnounce.textContent,''); end(100); end(100);
    assert.deepEqual(f.history,['会场发言','主持的整句']);
    assert.equal(captionAnnounce.textContent,'小泰：主持的整句'); assert.equal(f.ctx.tally(),false);
    assert.deepEqual(f.messages.filter(x=>x.type==='caption').map(x=>x.data.text),f.history);
    assert.equal(hidden('videoCaption'),false);
});
test('host caption survives guest final on program and immediate re-entry while local mask expires',()=>{
    const {f,hidden,project,host,guest,end}=overlapSurfaces();
    f.ctx.mode({mode:'host_only',visible:true}); project(true); host(101); guest();
    assert.equal(f.run('_subBuf'),'主持的整句'); assert.equal(hidden('bigscreenCaption'),false);
    project(false); assert.equal(hidden('videoCaption'),true);
    project(true); assert.equal(hidden('bigscreenCaption'),false);
    project(false); f.advance(4500); assert.equal(hidden('videoCaption'),false);
    assert.equal(f.ctx.tally(),true); assert.deepEqual(f.history,['会场发言']); end(101);
    assert.deepEqual(f.history,['会场发言','主持的整句']);
});


test('short word groups reveal before end, including long clauses without punctuation', () => {
    const audio = {srcObject:{},currentTime:0,paused:false,seeking:false,readyState:3};
    const f = setup(true, audio);
    const line = '今天我们先介绍整体项目进展然后来看技术平台的后续安排';
    f.ctx.displaySubtitle({status:'start',text:line,_remote_speech_id:99});
    const start = f.run('_subVisible');
    assert.ok(start >= 3 && start <= 7, 'only a short preview can show at start');
    for (let i=0; i<20; i++) { audio.currentTime += 0.12; f.advance(120); }
    const active = f.run('_subVisible');
    assert.ok(active > start && active < line.length, 'real playback advances before end');
    audio.paused = true;
    f.advance(1800);
    assert.equal(f.run('_subVisible'), active, 'wall time cannot reveal while paused');
    assert.equal(f.history.length, 0);
    f.ctx.displaySubtitle({status:'end',text:line,_remote_speech_id:99});
    assert.deepEqual(f.history, [line]);
});
test('playout groups preserve English words, decimals and the full original text', () => {
    const cap = require('../web/assets/js/caption-text');
    const line = '今天测试 latency 3.25 秒然后进入验证阶段';
    const stops = cap.revealStops(line);
    for (const word of ['latency', '3.25']) {
        const at = line.indexOf(word);
        assert.ok(stops.every(end => end <= at || end >= at+word.length));
    }
    assert.equal(stops.at(-1), line.length);
});

test('host monitor and big-screen path both advance without punctuation', () => {
    const html = fs.readFileSync(path.join(root,'web/host.html'),'utf8');
    const line = '今天我们先介绍整体项目进展然后来看技术平台的后续安排';
    const audio = {srcObject:{},currentTime:0,paused:false,seeking:false,readyState:3};
    let now=0, interval;
    const ctx = {
        KunyuCaption:require('../web/assets/js/caption-text'),
        performance:{now:()=>now}, document:{getElementById:()=>audio},
        renderStageCaption(){}, setInterval(cb){interval=cb;return 1;}, stopCaptionReveal(){},
        captionPlain:s=>s, CAPTION_REVEAL_MS:120, CAPTION_MAX_UNITS:20, CAPTION_MAX_LINES:2,
        _capBuf:line,_capPlayed:null,_capChunkRaw:'',_capChunkStart:0,_capVisible:0,_capRate:5,
        _capRevealTimer:null,_capStops:[],
    };
    vm.createContext(ctx);
    vm.runInContext(between(html,'function captionRevealTick()', 'function finishCaptionReveal()'),ctx);
    ctx.startCaptionReveal(line);
    const first=ctx._capVisible;
    assert.ok(first >= 3 && first <= 7);
    for (let i=0;i<20;i++) { now+=120; audio.currentTime+=0.12; interval(); }
    assert.ok(ctx._capVisible > first && ctx._capVisible < line.length);
});
