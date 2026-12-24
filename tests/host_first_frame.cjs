// Offline integration: run the host page's actual connect(), frame watcher, buttons and
// retry transitions. Only the peer, clock, DOM and server are fixtures (no LAN/VPN/GPU).
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '..', 'web', 'host.html'), 'utf8');
function section(a, b) {
    const i = source.indexOf(a), j = source.indexOf(b, i + a.length);
    assert.ok(i >= 0 && j > i, 'missing host fixture boundary: ' + a);
    return source.slice(i, j);
}
function harness(search = '', {gathering = false} = {}) {
    let now = 0, seq = 0, offers = 0, autoStarts = 0;
    const timers = new Map(), elements = new Map(), pcs = [], firstFrames = new Map();
    const log = [], offerTimes=[], offerBodies=[];
    let resolveInitial;
    const initialHostStatus=new Promise(resolve=>{resolveInitial=resolve;});
    function timer(fn, delay, repeat = false) {
        const id = ++seq; timers.set(id, {fn, delay, at: now+delay, repeat}); return id;
    }
    function advance(ms) {
        const end = now + ms; let steps = 0;
        for (;;) {
            const next = [...timers].sort((a,b)=>a[1].at-b[1].at)[0];
            if (!next || next[1].at > end) break;
            if (++steps > 10000) throw Error('timer loop');
            const [id, t] = next; now = t.at;
            if (t.repeat) t.at += t.delay; else timers.delete(id);
            t.fn();
        }
        now = end;
    }
    class Element extends EventTarget {
        constructor() { super(); this.style={}; this.dataset={}; this.innerHTML='';
            this.textContent=''; this.classList={add(){},remove(){},toggle(){}};
            this.videoWidth=0; this.videoHeight=0; this.readyState=0; }
        play() { return Promise.resolve(); }
        querySelector() { return null; }
        requestVideoFrameCallback(fn) {const id=++seq; firstFrames.set(id,fn); return id;}
        cancelVideoFrameCallback(id) {firstFrames.delete(id);}
    }
    function el(id) { if (!elements.has(id)) elements.set(id,new Element()); return elements.get(id); }
    // updateButtons locks the actual descendant controls while preparation is pending.
    const scheduleControls = ['startsIn5','startsIn10','startsIn15','startsAtNone','startsAtCustom'].map(el);
    el('prepareSchedule').querySelectorAll = selector => {
        assert.equal(selector, 'button, input');
        return scheduleControls;
    };
    class PC extends EventTarget {
        constructor() { super(); pcs.push(this); this.iceGatheringState=gathering?'gathering':'complete'; }
        addTransceiver() {}
        async createOffer() { return {sdp:'fixture'}; }
        async setLocalDescription(s) { this.localDescription=s; this.signalingState='have-local-offer'; }
        async setRemoteDescription() { this.signalingState='stable'; }
        close() { this.signalingState='closed'; }
    }
    class MediaStream {constructor(tracks) {this.tracks=tracks;}}
    const fixture = vm.createContext({
        initialHostStatus, URLSearchParams, window:{addEventListener(){},removeEventListener(){}}, location:{hostname:'127.0.0.1', search}, document:{getElementById:el},
        console:{info:(...a)=>log.push(a),error:console.error,warn(){}}, performance:{now:()=>now},
        setTimeout:timer, setInterval:(fn,ms)=>timer(fn,ms,true),
        clearTimeout:id=>timers.delete(id), clearInterval:id=>timers.delete(id),
        RTCPeerConnection:PC, RTCSessionDescription:class {}, MediaStream, AbortController,
        fetch:async (url, opts)=>{assert.equal(url,'/offer');const id=++offers;offerTimes.push(now);
            offerBodies.push(opts&&opts.body?JSON.parse(opts.body):null);
            return {json:async()=>({sessionid:'fixture-'+id,sdp:'answer'})};},
        startLoopback:()=>{autoStarts++;},
    });
    vm.runInContext(`
        let pc=null,dc=null,sessionid=null,connecting=false,starting=false,stopping=false;
        let liveMeeting=false,wavEnded=false,statusUnavailable=false,spectatorTab=false,pendingRebind=null,rebindFailed=false;
        let connectAbort=null,reconnectFailed=false,autoReconnectTried=false,_dcSeen=false;
        let viewerInstance=null,viewerAudioOwner=false,autoLoopbackNote=false;
        let meetingInstance='';
        const meetingInstanceShort=()=>'';
        const ONE_CLICK_MODE=true,referenceMode=false,APP_CAPTURE_MODE=true,AUTO_START_MODE=true,EVENT_PACK_ID='',lastStatusData={};
        const baselineMode=false,inputRunning=false, icon=()=>'';
        const attachCaptionChannel=()=>{},stageViewerId=()=>'',storedStageSession=()=>'';
        const rememberStageSession=()=>{},showAppliedVoice=()=>{},applyViewerAudio=()=>{};
        const startPolling=()=>{},refreshStatus=async()=>{},wasAttachedToMeeting=()=>false;
        const stopBrowserCapture=()=>{},clearStageCaptionNow=()=>{};
    `+section('const handoffParams =', 'async function getBoundShow()')
      +section('let preparing =', 'function prepareHintActive()')
      +section('let prepareStartsAtMs =', 'function startsAtInputValue(')
      +section("let stagePhase = 'idle';","function enableAudio()")
      +section('function updateButtons()', 'function wasAttachedToMeeting()')
      +section('    function maybeAutoStartMeeting()', '    // 自动打开画面；'),fixture);
    const run = code=>vm.runInContext(code,fixture);
    const track=(kind='video',streamless=false)=>{
        const evt = new Event('track'); evt.track={kind}; evt.streams=streamless?[]:[new MediaStream([evt.track])];
        pcs.at(-1).dispatchEvent(evt); return evt.track;
    };
    const frame=()=>{const v=el('video');v.readyState=2;v.videoWidth=48;v.videoHeight=32;
        if (typeof v.requestVideoFrameCallback==='function') { for(const fn of [...firstFrames.values()]) fn(); }
        else v.dispatchEvent(new Event('loadeddata'));};
    const boot = () => run(section('if (ONE_CLICK_MODE && APP_CAPTURE_MODE', '\nif (typeof restoreMeetingInstance'));
    return {el,run,track,frame,advance,pcs,firstFrames,log,boot,resolveInitial,offerTimes,offerBodies,get offers(){return offers;},get starts(){return autoStarts;}};
}
test('signaling success alone does not advertise or enable starting; the first frame enables both entry points immediately',async()=>{
    const h=harness(); await h.run('connect()');
    assert.equal(h.run('sessionid'),'fixture-1');
    for(const id of ['btnStart','btnStartTop','btnPlaybackOnly']) assert.equal(h.el(id).disabled,true,id);
    assert.doesNotMatch(h.el('startHint').textContent,/画面已连接/);
    h.track(); h.el('video').dispatchEvent(new Event('playing'));
    assert.notEqual(h.run('stagePhase'),'live');
    h.frame();
    for(const id of ['btnStart','btnStartTop','btnPlaybackOnly']) assert.equal(h.el(id).disabled,false,id);
    assert.equal(h.el('sessionBadgeText').textContent,'画面已连接');
    assert.match(h.el('startHint').textContent,/画面已连接/);
});
test('no track after a successful answer becomes explicitly retryable and a late frame recovers without a new offer',async()=>{
    const h=harness(); await h.run('connect()'); h.advance(26000);
    assert.match(h.el('videoStatusSub').textContent,/视频轨道/);
    assert.match(h.el('sessionBadgeText').textContent,/首帧/);
    assert.notEqual(h.el('videoStatusRetry').style.display,'none');
    assert.equal(h.el('btnStart').disabled,true);
    h.track(); assert.match(h.el('videoStatusSub').textContent,/解码/);
    h.frame(); h.advance(90000);
    assert.equal(h.offers,1); assert.equal(h.starts,0);
    assert.equal(h.el('sessionBadgeText').textContent,'画面已连接');
});
test('a standard streamless track is attached; metadata and zero-sized video do not unlock the host',async()=>{
    const h=harness(); const v=h.el('video'); v.requestVideoFrameCallback=undefined;
    await h.run('connect()'); const t=h.track('video',true);
    assert.equal(v.srcObject?.tracks[0],t);
    assert.deepEqual(h.el('audio').srcObject,undefined);
    const a=h.track('audio',true); assert.equal(h.el('audio').srcObject?.tracks[0],a);
    v.readyState=1;v.videoWidth=48;v.videoHeight=32;v.dispatchEvent(new Event('timeupdate'));
    assert.notEqual(h.run('stagePhase'),'live');
    v.readyState=2;v.videoHeight=0;v.dispatchEvent(new Event('playing'));assert.notEqual(h.run('stagePhase'),'live');
    h.advance(26000);assert.match(h.el('videoStatusSub').textContent,/解码/);
    h.frame();assert.equal(h.run('stagePhase'),'live');
});
test('disconnect and reconnect reject even an already queued callback for the previous stream',async()=>{
    const h=harness(); await h.run('connect()'); h.track();
    const late = [...h.firstFrames.values()][0]; assert.ok(late);
    h.run('disconnect()');assert.equal(h.firstFrames.size,0);
    h.advance(60000);assert.equal(h.run('stagePhase'),'idle');
    await h.run('connect()');h.track();
    Object.assign(h.el('video'),{readyState:2,videoWidth:48,videoHeight:32});
    late(); assert.notEqual(h.run('stagePhase'),'live');assert.equal(h.el('btnStart').disabled,true);
    h.frame();assert.equal(h.run('stagePhase'),'live');assert.equal(h.offers,2);
});
test('explicit unattended startup waits for both the status check and the frame; cancel discards pending intent',async()=>{
    const h=harness();await h.run('connect()');h.run('maybeAutoStartMeeting()');
    h.advance(1000);assert.equal(h.starts,0);h.run('disconnect()');
    await h.run('connect()');h.track();h.frame();h.advance(1000);assert.equal(h.starts,0);
    h.run('disconnect()');await h.run('connect()');h.run('maybeAutoStartMeeting()');
    h.track();h.frame();h.advance(1000);assert.equal(h.starts,1);
});
test('losing the picture does not hide or disable the active meeting stop control',async()=>{
    const h=harness();await h.run('connect()');h.run('liveMeeting=true;updateButtons()');
    h.advance(26000); assert.equal(h.el('btnStop').disabled,false);
    assert.notEqual(h.el('btnStop').style.display,'none');assert.equal(h.offers,1);
});
test('one-click starts on confirmed idle status, or the original 900ms fallback, whichever comes first (virtual clock)',async()=>{
    const settle=()=>new Promise(r=>setImmediate(r));
    const times=[];
    for (const latency of [50,100,600,1500]) {
        const h=harness();h.boot();h.advance(Math.min(latency,900));await settle();
        if (latency>900) { h.advance(latency-900); await settle(); }
        h.resolveInitial();await settle();if (latency<900) {h.advance(900-latency);await settle();}
        h.advance(2000);await settle();
        assert.equal(h.offers,1,'no duplicate on late status or timeout');
        times.push(h.offerTimes[0]);
    }
    assert.deepEqual(times,[50,100,600,900]);
});
test('one-click keeps 900ms fallback on status failure and never opens over a running meeting',async()=>{
    const h=harness();h.boot();h.advance(50);h.run('statusUnavailable=true');h.resolveInitial();
    await new Promise(r=>setImmediate(r));assert.equal(h.offers,0);
    h.advance(849);await new Promise(r=>setImmediate(r));assert.equal(h.offers,0);
    h.advance(1);await new Promise(r=>setImmediate(r));assert.equal(h.offers,1);
    const active=harness();active.run('liveMeeting=true');active.boot();active.resolveInitial();
    await new Promise(r=>setImmediate(r));active.advance(2000);await new Promise(r=>setImmediate(r));
    assert.equal(active.offers,0);assert.equal(active.starts,0);
});
test('prepare controls stay independent of first-frame admission and lock only while pending or unavailable', () => {
    const h = harness();
    const button = h.el('btnPrepareStart'), schedule = h.el('prepareSchedule');
    const controls = schedule.querySelectorAll('button, input');
    h.run('updateButtons()');
    assert.equal(button.disabled, false);
    assert.equal(h.el('btnStart').disabled, true);
    assert.ok(controls.every(el => el.disabled === false));
    h.run('preparing=true;updateButtons()');
    assert.equal(button.dataset.state, 'pending'); assert.equal(button.disabled, true);
    assert.ok(controls.every(el => el.disabled === true));
    h.run('preparing=false;prepareNotified=true;prepareStartsAtMs=Date.now()+60000;updateButtons()');
    assert.equal(button.dataset.state, 'ready'); assert.equal(button.disabled, false);
    assert.match(h.el('startHint').textContent, /将于.*开始/);
    assert.ok(controls.every(el => el.disabled === false));
    h.run('statusUnavailable=true;updateButtons()');
    assert.equal(button.disabled, true);
    assert.ok(controls.every(el => el.disabled === true));
    assert.equal(h.offers, 0); assert.equal(h.starts, 0);
});

test('a director link cannot autostart unattended or use an unverified plan, even after a first frame', async () => {
    const h=harness('?rundown_id=A&plan_sha256=bad');
    h.boot(); h.resolveInitial(); h.advance(2000); await new Promise(r=>setImmediate(r));
    assert.equal(h.offers,0); assert.equal(h.starts,0);
    await h.run('connect()'); h.track(); h.frame();
    for (const id of ['btnStart','btnStartTop','btnPlaybackOnly','btnPrepareStart']) assert.equal(h.el(id).disabled,true,id);
    h.run('boundShow={agenda:[]};updateButtons()'); assert.equal(h.el('btnStart').disabled,false);
    assert.equal(h.starts,0);
});

test('ICE gathering finishes on the first usable candidate and carries it into the offer SDP', async () => {
    const h = harness('', {gathering: true});
    h.run("location.hostname = 'stage.example'");
    const pending = h.run('connect()');
    await new Promise(r=>setImmediate(r));
    const peer = h.pcs[0];
    const sdp='v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=ice-ufrag:x\r\na=ice-pwd:y\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\na=ice-ufrag:x\r\na=ice-pwd:y\r\n';
    peer.localDescription={sdp};
    const mdns=new Event('icecandidate');
    mdns.candidate={candidate:'candidate:1 1 udp 100 1234-abcd.local 5000 typ host'};
    peer.dispatchEvent(mdns);
    h.advance(1000);
    assert.equal(h.offers,0);
    const relay=new Event('icecandidate');
    relay.candidate={candidate:'candidate:2 1 tcp 90 203.0.113.9 33829 typ relay raddr 0.0.0.0 rport 0 tcptype tcp'};
    peer.dispatchEvent(relay);
    await pending; await new Promise(r=>setImmediate(r));
    assert.equal(h.offers,1);
    assert.match(h.offerBodies[0].sdp,/a=candidate:2 1 tcp 90 203\.0\.113\.9 33829 typ relay/);
    assert.doesNotMatch(h.offerBodies[0].sdp,/1234-abcd\.local/);
});
