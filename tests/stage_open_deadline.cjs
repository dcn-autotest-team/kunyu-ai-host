// Deterministic stage-page startup and media receiver replay. No network, GPU, or meeting.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), vm = require('node:vm'), path = require('node:path');
const html = fs.readFileSync(path.join(__dirname,'..','web','index.html'),'utf8');
function section(a,b) {
    const start=html.indexOf(a), end=html.indexOf(b,start+a.length);
    assert.ok(start!==-1 && end>start, a+' → '+b); return html.slice(start,end);
}
function deferred() {let resolve; const promise=new Promise(r=>resolve=r);return {promise,resolve};}
const settle = ()=>new Promise(r=>setImmediate(r));
function setup({resume='',voice='A',applied='A',delay={},block='',big=false,gathering=false,recovery=[],stageMedia=false,firstOffer=200}={}) {
    let now=0,seq=0,sid=resume,offers=0,readApplied=0,stuck=block;
    const emitted=[];const gate=deferred(), pcs=[], errors=[], requests=[], timers=new Map(), elements=new Map();
    const stageLinks=[];
    function later(fn,ms,repeat=false){const id=++seq;timers.set(id,{fn,ms,at:now+ms,repeat});return id;}
    async function advance(ms){
        const end=now+ms;let calls=0;await settle();
        for(;;){
            const next=[...timers].sort((a,b)=>a[1].at-b[1].at)[0];
            if(!next||next[1].at>end)break;
            if(++calls>20000)throw Error('runaway timer');
            const [id,t]=next;now=t.at;
            if(t.repeat)t.at+=t.ms;else timers.delete(id);
            t.fn();await settle();
        }
        now=end;
    }
    class ClassList {
        constructor(){this.values=new Set();}
        add(...v){v.forEach(k=>this.values.add(k));} remove(...v){v.forEach(k=>this.values.delete(k));}
        toggle(v,y){if(y)this.add(v);else this.remove(v);} contains(v){return this.values.has(v);}
    }
    class Element extends EventTarget {
        constructor(){super();this.style={};this.classList=new ClassList();this.callbacks=new Map();
            this.readyState=0;this.videoWidth=0;this.videoHeight=0;this.hidden=true;this.volume=1;this.paused=true;this.currentTime=0;}
        play(){return Promise.resolve();}
        requestVideoFrameCallback(fn){const id=++seq;this.callbacks.set(id,fn);return id;}
        cancelVideoFrameCallback(id){this.callbacks.delete(id);}
    }
    function el(id){if(!elements.has(id))elements.set(id,new Element());return elements.get(id);}
    el('bigscreen').hidden=!big;
    class Stream{constructor(tracks){this.tracks=tracks;}getVideoTracks(){return this.tracks.filter(t=>t.kind==='video');}}
    class PC extends EventTarget{
        constructor(){super();if(stuck==='peer')throw Error('peer fixture unsupported');pcs.push(this);this.signalingState='stable';this.iceGatheringState=gathering?'gathering':'complete';this.connectionState='new';}
        addTransceiver(){} createDataChannel(){if(stuck==='channel')throw Error('channel unavailable');const c=new EventTarget();c.close=()=>{};return c;}
        async createOffer(){if(stuck==='create') await gate.promise;return {type:'offer',sdp:'fixture'};}
        async setLocalDescription(d){this.localDescription=d;this.signalingState=stuck==='unstable'?'stable':'have-local-offer';}
        async setRemoteDescription(){if(stuck==='setRemote')await gate.promise;this.signalingState='stable';}
        close(){this.connectionState=this.signalingState='closed';}
    }
    const win={dispatchEvent(){},addEventListener(){}};
    if(stageMedia){
        win.KunyuStageMedia={supported:()=>true,hasTurn:()=>true,
            open(opt){stageLinks.push(opt);return {transport:'https',close(){}};}};
        win.ShowAgent={mediaAvailable:()=>true,supportsMediaResume:true,mediaTicket:async()=>'ticket'};
    }
    const ctx=vm.createContext({window:win,
        document:{body:el('body'),getElementById:el,hidden:false,addEventListener(){},querySelectorAll:()=>[],querySelector:()=>null},
        AbortController,location:{hostname:'127.0.0.1'},performance:{now:()=>now},Date:{now:()=>now},Event,
        RTCPeerConnection:PC, RTCSessionDescription:class{}, MediaStream:Stream,console:{warn(){},info(){},error(){},log(){}},
        setTimeout:later,setInterval:(fn,ms)=>later(fn,ms,true),clearTimeout:id=>timers.delete(id), clearInterval:id=>timers.delete(id),
        storedStageSession:()=>sid,rememberStageSession:s=>{if(s)sid=s;},forgetStageSession:()=>{sid='';},stageViewerId:()=>'viewer',
        showError:e=>errors.push(e),netErrText:e=>e.message,mediaNetworkHint:s=>s,
        setVideoEmpty:()=>{},clearSubtitles:()=>{},resetRecording:()=>{},setVideoMutedOnly:()=>{},applyViewerAudio:()=>{},
        holdVoiceForPausedPreview:()=>false,hideAudioHint:()=>{},showAudioHint:()=>{},flashMonitorNotice:()=>{},
        setBigscreenStandby:()=>{},
        syncBigscreenVideo:()=>{el('bigscreenVideo').srcObject=el('video').srcObject;},
        fetch:async(url,options={})=>{
            let key,payload;
            if(url==='/api/programme'){key='programme';payload={code:0,data:{voice}};}
            else if(url==='/api/admin/sessions'){key='applied';readApplied++;payload={code:0,data:{sessions:[{sessionid:resume,REF_FILE:applied}]}};}
            else {
                assert.ok(['/offer','/api/rtc/stage-resume'].includes(url)); key='offer';const n=++offers;
                const body=JSON.parse(options.body);
                const result=n===1?firstOffer:(recovery.shift()??200);
                emitted.push({url,body,at:now});
                if(result==='hang') await gate.promise;
                if(result==='network') throw new TypeError('network lost');
                if(typeof result==='number'&&result>=400) return {ok:false,status:result,json:async()=>({code:-1,msg:'fixture error'})};
                payload={code:0,sessionid:url==='/offer'?'sid-'+n:body.resume,sdp:'answer',voice};
            }
            const req={key,at:now,signal:options.signal,body:options.body&&JSON.parse(options.body)};
            requests.push(req);
            if(stuck===key)await gate.promise;
            if(delay[key])await new Promise(r=>later(r,delay[key]));
            return {ok:true,json:async()=>{if(stuck===key+'Body')await gate.promise;return payload;}};
        },
    });
    const run=x=>vm.runInContext(x,ctx);
    run(`let pc=null,dc=null,sessionid=null,connState='idle',appliedVoice='',viewerInstance=null,viewerAudioOwner=true;
        let _previewHeld=false,_audioPausedWithPicture=false,pageAudioMuted=false,viewerAudioOverride=false;
        function setSessionId(s){sessionid=s;rememberStageSession(s);}
        const startConnectTimer=()=>{},stopConnectTimer=()=>{},setConnectButtons=()=>{};`
        +section("let drivingState = 'idle';",'// ─── 节目音色')
        +section('function '+(html.includes('function renderStageMediaState()')?'renderStageMediaState':'updateStatus')+'(', '// 未连接时执行')
        +section('async function syncAppliedVoice(', 'function setSessionId(')
        +section('let connectSeq = 0;', 'function flashMonitorNotice(')
        +section('function showStageStandby()', 'function setVideoEmpty(')
        +section('function scheduleAutoReconnect(', 'function stop() {')
        +section('function stop() {','// ─── 画面内字幕'));
    function track(){
        const e=new Event('track');e.track={kind:'video'};e.streams=[];
        pcs.at(-1).dispatchEvent(e);return el('video').srcObject;
    }
    function frame(id='video',size=48){
        const e=el(id);e.readyState=2;e.videoWidth=size;e.videoHeight=size;
        for(const cb of [...e.callbacks.values()])cb();e.dispatchEvent(new Event('playing'));
    }
    return {run,el,pcs,gate,requests,emitted,errors,advance,track,frame,stageLinks,get offers(){return offers;},
        async start(){await run('start()');await settle();},unblock(){stuck='';gate.resolve();}};
}
test('hung programme lookup is bounded and cannot submit an offer later, even when its fetch ignores abort',async()=>{
    const h=setup({block:'programme'});await h.start();await h.advance(15100);
    assert.equal(h.run('drivingState'),'error');
    assert.match(h.el('videoStatusSub').textContent,/节目音色设置超时/);
    assert.equal(h.requests[0].signal.aborted,true);assert.equal(h.offers,0);
    h.unblock();await h.advance(180000);assert.equal(h.offers,0);
    await h.start();assert.equal(h.offers,1);assert.equal(h.run('sessionid'),'sid-1');
});
test('hung resume inspection never guesses a new voice or sends a replacement-session offer',async()=>{
    const h=setup({resume:'prev',block:'appliedBody',voice:'new',applied:'old'});
    await h.start();await h.advance(15100);
    assert.equal(h.offers,0);assert.equal(h.run('drivingState'),'error');
    h.unblock();await settle();assert.equal(h.offers,0);assert.equal(h.run('appliedVoice'),'');
});
for(const block of ['offer','offerBody','setRemote'])test('bounded '+block+' and no stale events after explicit retry',async()=>{
    const h=setup({block});await h.start();
    await h.advance(block==='setRemote'?15100:60100);
    assert.equal(h.run('drivingState'),'error');assert.equal(h.run('pc'),null);assert.equal(h.run('sessionid'),null);
    assert.notEqual(h.el('videoStatusRetry').style.display,'none');assert.equal(h.offers,1);
    const req=h.requests.find(r=>r.key==='offer');assert.equal(req.signal.aborted,true);
    h.unblock();await h.start();await h.advance(1000);
    assert.equal(h.offers,2);assert.equal(h.run('sessionid'),'sid-2');
});
test('no local warmup event or signaling-only response can stand in for actual remote video',async()=>{
    const h=setup();await h.start();h.frame('video',2);
    assert.notEqual(h.run('drivingState'),'live');
    h.pcs[0].connectionState='connected';h.pcs[0].dispatchEvent(new Event('connectionstatechange'));
    assert.notEqual(h.el('monitorLiveText').textContent,'直播中');
    await h.advance(25000);assert.match(h.el('videoStatusSub').textContent,/远端视频轨道/);
    assert.notEqual(h.el('videoStatusRetry').style.display,'none');
    h.track();assert.match(h.el('videoStatusSub').textContent,/等待可显示的首帧/);
    await h.advance(15000);assert.equal(h.run('visibleStageVideoStalled()'),false);
    const v=h.el('video');v.readyState=1;v.videoWidth=v.videoHeight=48;v.dispatchEvent(new Event('playing'));
    assert.notEqual(h.run('drivingState'),'live');h.frame();assert.equal(h.run('drivingState'),'live');
    assert.equal(h.el('monitorLiveText').textContent,'直播中');assert.equal(h.offers,1);
});
test('only a frame on the visible display for the current remote stream is accepted',async()=>{
    const h=setup({big:true});await h.start();h.track();h.frame('video');assert.notEqual(h.run('drivingState'),'live');
    const old=[...h.el('bigscreenVideo').callbacks.values()][0];assert.ok(old);
    h.run('stop()');await h.start();h.track();old();assert.notEqual(h.run('drivingState'),'live');
    h.frame('bigscreenVideo');assert.equal(h.run('drivingState'),'live');
});
test('stop aborts preflight without reporting a failure or dialing after cancel',async()=>{
    const h=setup({block:'programmeBody'});await h.start();h.run('stop()');
    h.unblock();await h.advance(90000);assert.equal(h.offers,0);
    assert.equal(h.run('drivingState'),'idle');assert.equal(h.errors.length,0);
});
test('independent voice reads overlap on resume; identical and changed voice keep their existing semantics',async()=>{
    for(const [programme,applied] of [['A','A'],['B','A']]){
        const h=setup({resume:'old',voice:programme,applied,delay:{programme:400,applied:600}});
        await h.start();await h.advance(1050);const req=h.requests.find(r=>r.key==='offer');
        assert.equal(req.at,600);assert.equal(req.body.refaudio,programme);assert.equal(req.body.role,'stage');
        if(programme===applied){assert.equal(req.body.resume,'old');assert.equal(req.body.new_session,undefined);}
        else{assert.equal(req.body.new_session,true);assert.equal(req.body.resume,undefined);}
    }
});
test('masked or empty admin sessions REF_FILE never forces a new programme session on resume',async()=>{
    for (const applied of ['***', '']) {
        const h=setup({resume:'old',voice:'A',applied});
        await h.start();await h.advance(1050);
        const req=h.requests.find(r=>r.key==='offer');
        assert.equal(req.body.resume,'old');
        assert.equal(req.body.new_session,undefined);
    }
});
test('an empty programme voice setting never rebuilds the programme on resume',async()=>{
    const h=setup({resume:'old',voice:'',applied:'zh_meet_m01'});
    await h.start();await h.advance(1050);
    const req=h.requests.find(r=>r.key==='offer');
    assert.equal(req.body.resume,'old');
    assert.equal(req.body.new_session,undefined);
    assert.equal(req.body.refaudio,undefined);
});
test('native peer and channel creation errors leave a retryable page without dialing',async()=>{
    for (const block of ['peer','channel']) {
        const h=setup({block});await h.start();
        assert.equal(h.run('drivingState'),'error');assert.equal(h.offers,0);
        assert.equal(h.run('pc'),null);assert.notEqual(h.el('videoStatusRetry').style.display,'none');
        h.unblock();await h.start();assert.equal(h.offers,1);
    }
});
test('a still-current peer with an impossible answer state is retryable, not an eternal spinner',async()=>{
    const h=setup({block:'unstable'});await h.start();await h.advance(90000);
    assert.equal(h.run('drivingState'),'error');assert.equal(h.offers,1);
    assert.notEqual(h.el('videoStatusRetry').style.display,'none');
});
test('a fresh first connection sends only programme read before its offer; keeps operator-set volume',async()=>{
    const h=setup();await h.start();
    assert.deepEqual(h.requests.slice(0,2).map(r=>r.key),['programme','offer']);
    assert.equal(h.requests[1].body.resume,undefined);assert.equal(h.requests[1].body.new_session,undefined);
    h.el('video').volume=.31;
    const event=new Event('track');event.track={kind:'audio'};event.streams=[{}];h.pcs[0].dispatchEvent(event);
    assert.equal(h.el('audio').volume,.31);
});

for (const lateRelay of [true, false]) {
    test(lateRelay ? 'offer includes relay gathered during the programme read'
                   : 'offer keeps host SDP when no later candidate arrives', async () => {
        const h = setup({block: 'programme', gathering: true});
        h.run("location.hostname = 'stage.example'");
        await h.start();
        const peer = h.pcs[0];
        const host = 'v=0\r\na=candidate:1 1 udp 100 192.0.2.1 5000 typ host\r\n';
        const relay = 'a=candidate:2 1 udp 90 192.0.2.2 6000 typ relay\r\n';
        peer.localDescription = {type: 'offer', sdp: host};
        await h.advance(5000);
        assert.deepEqual(h.requests.map(request => request.key), ['programme']);
        await h.advance(200);
        if (lateRelay) peer.localDescription = {type: 'offer', sdp: host + relay};
        h.unblock();
        await h.advance(0);
        const offers = h.requests.filter(request => request.key === 'offer');
        assert.equal(offers.length, 1);
        assert.equal(offers[0].at, 5200);
        assert.equal(offers[0].body.sdp, lateRelay ? host + relay : host);
    });
}
test('ICE gathering ends on the first usable candidate instead of waiting for every server', async () => {
    const h=setup({gathering:true});
    h.run("location.hostname = 'stage.example'");
    await h.start();
    const peer=h.pcs[0];
    const sdp='v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=ice-ufrag:x\r\na=ice-pwd:y\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\na=ice-ufrag:x\r\na=ice-pwd:y\r\n';
    peer.localDescription={type:'offer',sdp};
    const mdns=new Event('icecandidate');
    mdns.candidate={candidate:'candidate:1 1 udp 100 1234-abcd.local 5000 typ host'};
    peer.dispatchEvent(mdns);
    await h.advance(1000);
    assert.equal(h.requests.filter(r=>r.key==='offer').length,0);
    const relay=new Event('icecandidate');
    relay.candidate={candidate:'candidate:2 1 tcp 90 203.0.113.9 33829 typ relay raddr 0.0.0.0 rport 0 tcptype tcp'};
    peer.dispatchEvent(relay);
    await h.advance(0);
    const offer=h.requests.find(r=>r.key==='offer');
    assert.ok(offer && offer.at<3500, JSON.stringify(offer));
    assert.match(offer.body.sdp,/a=candidate:2 1 tcp 90 203\.0\.113\.9 33829 typ relay/);
    assert.doesNotMatch(offer.body.sdp,/1234-abcd\.local/);
});
test('ICE gathering with only mDNS candidates stops at the public hard cap (3.5s)', async () => {
    const h=setup({gathering:true});
    h.run("location.hostname = 'stage.example'");
    await h.start();
    const peer=h.pcs[0];
    const mdns=new Event('icecandidate');
    mdns.candidate={candidate:'candidate:1 1 udp 100 1234-abcd.local 5000 typ host'};
    peer.dispatchEvent(mdns);
    await h.advance(3499);
    assert.equal(h.requests.filter(r=>r.key==='offer').length,0);
    await h.advance(1);
    await h.advance(0);
    const offer=h.requests.find(r=>r.key==='offer');
    assert.ok(offer);
    assert.equal(offer.at,3500);
});
test('recoverable initial offer failure falls back to same-origin media instead of error', async () => {
    const h=setup({stageMedia:true,firstOffer:'network'});
    await h.start();
    await h.advance(0);
    assert.equal(h.stageLinks.length,1);
    assert.equal(h.run('drivingState'),'opening');
    assert.equal(h.run('pc && pc.transport'),'https');
    assert.equal(h.errors.length,0);
});
test('terminal refusal still stays on the error layer without switching media', async () => {
    for (const status of [403,404]) {
        const h=setup({stageMedia:true,firstOffer:status});
        await h.start();
        await h.advance(0);
        assert.equal(h.stageLinks.length,0, 'status '+status);
        assert.equal(h.run('drivingState'),'error', 'status '+status);
    }
});
test('failed peer before first live frame falls back to same-origin media when granted', async () => {
    const h=setup({stageMedia:true});
    await h.start();
    await h.advance(1000);
    assert.equal(h.run('sessionid'),'sid-1');
    h.run('_answerAppliedAt = null');
    const peer=h.pcs[0];
    peer.connectionState='failed';
    peer.dispatchEvent(new Event('connectionstatechange'));
    assert.equal(h.stageLinks.length,1);
    assert.equal(h.run('drivingState'),'opening');
    assert.equal(h.run('pc && pc.transport'),'https');
});

async function dropLive(h) {
    await h.start();
    const first = h.pcs[0]; first.connectionState='connected'; first.dispatchEvent(new Event('connectionstatechange'));
    h.track(); h.frame(); assert.equal(h.run('drivingState'),'live');
    first.connectionState='disconnected'; first.dispatchEvent(new Event('connectionstatechange'));
}
const stageRequests=h=>h.emitted;
for(const failure of [503,'network','hang'])test('same-programme auto-recovery after '+failure,async()=>{
    const h=setup({recovery:[failure,200]});await dropLive(h);await h.advance(100000);
    assert.deepEqual(stageRequests(h).map(r=>r.url),['/offer','/api/rtc/stage-resume','/api/rtc/stage-resume']);
    for(const r of stageRequests(h).slice(1)){assert.equal(r.body.resume,'sid-1');assert.equal(r.body.new_session,undefined);}
    assert.equal(h.run('sessionid'),'sid-1');
    if(failure==='hang'){h.unblock();await settle();assert.equal(h.run('sessionid'),'sid-1');}
});
for(const status of [403,404])test('strict recovery stops on '+status,async()=>{
    const h=setup({recovery:[status]});await dropLive(h);await h.advance(120000);
    assert.deepEqual(stageRequests(h).map(r=>r.url),['/offer','/api/rtc/stage-resume']);
    assert.equal(h.run('manualDisconnect'),true);
});
test('programme gone (409) rebuilds a fresh programme instead of sticking on manual retry',async()=>{
    // 现场：大屏静置/8010 重启后旧 sessionid 已不存在，续接 409。
    // 旧行为把它当终态 → 永久停在「连接已断开」等人工点重新连接。
    const h=setup({recovery:[409]});await dropLive(h);await h.advance(20000);
    assert.deepEqual(stageRequests(h).map(r=>r.url),['/offer','/api/rtc/stage-resume','/offer']);
    const fresh=stageRequests(h)[2];
    assert.equal(fresh.body.resume,undefined);assert.equal(fresh.body.new_session,undefined);
    assert.equal(fresh.body.role,'stage');
    assert.equal(h.run('sessionid'),'sid-3');
    assert.equal(h.run('manualDisconnect'),false);
    assert.equal(h.run('everConnected'),true);
});
test('a page that lost the stage seat does not rebuild a programme after 409',async()=>{
    const h=setup({recovery:[409]});await dropLive(h);
    h.run("window.ShowAgent = {mediaAvailable: () => false}");
    await h.advance(120000);
    assert.deepEqual(stageRequests(h).map(r=>r.url),['/offer','/api/rtc/stage-resume']);
    assert.equal(h.run('manualDisconnect'),false);
    assert.equal(h.el('body').classList.contains('audience-standby'),true);
    assert.equal(h.el('videoStatus').classList.contains('is-error'),false);
    assert.equal(h.el('videoStatusRetry').style.display,'none');
});
test('explicit end cancels a queued programme rebuild after 409',async()=>{
    const h=setup({recovery:[409]});await dropLive(h);await h.advance(3400);
    h.run('stop()');await h.advance(300000);
    assert.deepEqual(stageRequests(h).map(r=>r.url),['/offer','/api/rtc/stage-resume']);
    assert.equal(h.run('manualDisconnect'),true);
});
test('explicit end cancels a queued strict recovery',async()=>{
    const h=setup({recovery:[503,200]});await dropLive(h);await h.advance(4000);
    h.run('stop()');await h.advance(300000);
    assert.deepEqual(stageRequests(h).map(r=>r.url),['/offer','/api/rtc/stage-resume']);
});
test('extended outage probes sparsely then returns to the original programme',async()=>{
    const h=setup({recovery:[...Array(8).fill(503),200]});await dropLive(h);await h.advance(260000);
    assert.equal(stageRequests(h).length,10);
    const last=stageRequests(h).slice(-3);assert.equal(last[2].at-last[1].at,30000);
    assert.equal(h.run('sessionid'),'sid-1');
});
