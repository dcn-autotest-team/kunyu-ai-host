// Issue #890: degraded frame fallback must distinguish a slow first frame from a post-playback stall.
// Runs the actual functions sliced from web/index.html with a virtual clock and fake HTTP/Canvas.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const src = fs.readFileSync(path.join(__dirname, '..', 'web', 'index.html'), 'utf8');
const begin = src.indexOf('const FRAME_FALLBACK_DELAY_MS');
const finish = src.indexOf('// An off-air or collapsed surface cannot prove', begin);
assert.ok(begin >= 0 && finish > begin, 'frame fallback section not found');
const section = src.slice(begin, finish);
const settle = () => new Promise(r => setImmediate(r));

function harness({delay=400, statuses=[200], ts=101, decodeDelay=0, ignoreAbort=false, timestamps=false}={}) {
    let now=0, seq=0, paints=0, bitmapsClosed=0;
    const timers=new Map(), fetches=[], elements=new Map();
    function later(fn, ms, repeat=false) {
        const id=++seq; timers.set(id,{fn, ms, at:now+ms, repeat}); return id;
    }
    async function advance(ms) {
        const end=now+ms;
        for (let calls=0;;calls++) {
            await settle();
            if (calls>20000) throw Error('runaway timer');
            const next=[...timers].sort((a,b)=>a[1].at-b[1].at)[0];
            if (!next || next[1].at>end) break;
            const [id,t]=next; now=t.at;
            if (t.repeat) t.at+=t.ms; else timers.delete(id);
            t.fn();
        }
        now=end;
        await settle();
    }
    class Element {
        constructor() { this.style={}; this.children=[]; this.textContent=''; this.hidden=false; this.id=''; this.removed=false; }
        setAttribute(k,v) { this[k]=v; }
        appendChild(child) { this.children.push(child); child.parentElement=this; return child; }
        remove() { this.removed=true; if (this.parentElement) this.parentElement.children=this.parentElement.children.filter(c=>c!==this); }
    }
    class Canvas extends Element {
        constructor() { super(); this.className=''; this.width=0; this.height=0; }
        getContext() { return {drawImage: () => { paints++; }}; }
    }
    const body=new Element();
    const video=new Element(); video.id='video'; video.parentElement=new Element();
    function createElement(tag) { return tag==='canvas'?new Canvas():new Element(); }
    function getElementById(id) {
        if (id==='video') return video;
        if (id==='frameFallbackBadge') return body.children.find(c=>c.id==='frameFallbackBadge') || null;
        return elements.get(id) || null;
    }
    const document={getElementById, createElement, body, hidden:false};
    const delayFor=req => Array.isArray(delay) ? delay[Math.min(req, delay.length-1)] : (typeof delay==='function' ? delay(req) : delay);
    const statusFor=req => statuses[Math.min(req, statuses.length-1)];
    function makeResponse(status, tsValue) {
        return {ok:status>=200 && status<300, status,
            headers:{get:k=>k==='X-Frame-Ts'?String(tsValue):(k==='X-Frame-Source'?'live':null)},
            blob:async ()=>({})};
    }
    function fetchImpl(url, opts={}) {
        const req={url, at:now, signal:opts.signal||null, aborted:false, index:fetches.length};
        fetches.push(req);
        return new Promise((resolve, reject) => {
            let done=false;
            const id=later(() => {
                if (done) return; done=true;
                const value=timestamps ? now : ts;
                resolve(makeResponse(statusFor(req.index), value));
            }, delayFor(req.index));
            if (!req.signal) return;
            const onAbort=() => {
                req.aborted=true;
                if (ignoreAbort) return;
                if (done) return; done=true;
                clearTimeout(id);
                const err=Error('Aborted'); err.name='AbortError'; reject(err);
            };
            if (req.signal.aborted) onAbort();
            else req.signal.addEventListener('abort', onAbort, {once:true});
        });
    }
    function createImageBitmap() {
        return new Promise(resolve => later(() => resolve({
            width:32, height:18,
            close:() => { bitmapsClosed++; },
        }), decodeDelay));
    }
    class FakeAudioContext {
        constructor() { this.state='running'; this.sampleRate=48000; this.currentTime=0; this.destination={}; }
        resume() { return Promise.resolve(); }
        close() { this.state='closed'; }
    }
    class FakeWebSocket {
        constructor(url) { this.url=url; this.closed=false; }
        close() { this.closed=true; if (this.onclose) this.onclose(); }
    }
    const win={addEventListener(){}, AudioContext:FakeAudioContext,
        KunyuControlToken:{get:()=>''}};
    const ctx=vm.createContext({window:win, document,
        location:{protocol:'http:', host:'127.0.0.1:8010'},
        performance:{now:()=>now}, Date:{now:()=>now}, console,
        setTimeout:(fn,ms)=>later(fn,ms,false), setInterval:(fn,ms)=>later(fn,ms,true),
        clearTimeout:id=>timers.delete(id), clearInterval:id=>timers.delete(id),
        fetch:fetchImpl, createImageBitmap, Blob:class{}, ArrayBuffer,
        WebSocket:FakeWebSocket, AbortController, Number, Math, String, JSON});
    vm.runInContext("var displayMode=false; function viewerAudioSilent(){return false;}"
        + "function activeStageVideo() { return document.getElementById('video'); }\n"+section, ctx);
    return {
        fetches, advance,
        start(){ win.__kunyuFrameFallback.start(); },
        stop(){ win.__kunyuFrameFallback.stop(); },
        get active(){ return win.__kunyuFrameFallback.active; },
        get paints(){ return paints; },
        get bitmapsClosed(){ return bitmapsClosed; },
        get canvas(){ const c=video.parentElement.children.find(x=>x.className==='frame-fallback-canvas'); return c||null; },
        get badge(){ const b=getElementById('frameFallbackBadge'); return b ? b.textContent : ''; },
        get badgeHidden(){ const b=getElementById('frameFallbackBadge'); return b ? b.hidden : true; },
        evidence(){ return win.__kunyuLowbandEvidence(); },
        state(){ return vm.runInContext('({active:_frameFallback.active,lastFrameAt:_frameFallback.lastFrameAt,wsFrameAt:_frameFallback.wsFrameAt,inFlight:_frameFallback.inFlight,misses:_frameFallback.misses,gen:_frameFallback.pollGen,abort:!!_frameFallback.abort})', ctx); },
    };
}

test('400ms and 650ms HTTP 200 first frames both paint and keep fallback/audio active (#890)', async () => {
    for (const delay of [400, 650]) {
        const h=harness({delay});
        h.start();
        await h.advance(2000);
        assert.equal(h.active, true, `${delay}ms: fallback stays active`);
        assert.equal(h.paints, 1, `${delay}ms: first frame painted`);
        assert.equal(h.evidence().frame_at, delay, `${delay}ms: frame timestamp recorded`);
        assert.equal(h.evidence().audio_active, true, `${delay}ms: lowband audio kept`);
        assert.match(h.badge, /低带宽/);
        assert.doesNotMatch(h.badge, /没有舞台帧/);
        assert.ok(h.canvas, `${delay}ms: canvas remains attached`);
        assert.ok(h.fetches.length >= 2, `${delay}ms: polling continues`);
    }
});

test('a missing first frame is bounded (waits ~5s) and then cleans up and aborts the request', async () => {
    const h=harness({delay:10000});
    h.start();
    await h.advance(4500);
    assert.equal(h.active, true, 'still within bounded first-frame wait');
    assert.equal(h.paints, 0);
    assert.ok(h.canvas, 'canvas still present while waiting');
    await h.advance(1000);
    assert.equal(h.active, false, 'bounded first-frame wait expires');
    assert.equal(h.paints, 0);
    assert.equal(h.evidence().audio_active, false, 'audio stops with fallback');
    assert.equal(h.badgeHidden, false);
    assert.match(h.badge, /当前没有舞台帧/);
    assert.equal(h.canvas, null, 'canvas removed on timeout');
    assert.equal(h.fetches[0].aborted, true, 'in-flight first-frame fetch is aborted');
    assert.equal(h.state().inFlight, false);
    await h.advance(10000);
    assert.equal(h.paints, 0, 'late response never paints after timeout');
});

test('two real HTTP 404s still exit immediately with the no-stage-frame notice', async () => {
    const h=harness({delay:100, statuses:[404,404]});
    h.start();
    await h.advance(1500);
    assert.equal(h.fetches.length, 2);
    assert.equal(h.state().misses, 2);
    assert.equal(h.active, false);
    assert.equal(h.paints, 0);
    assert.match(h.badge, /当前没有舞台帧/);
    assert.equal(h.evidence().audio_active, false);
    assert.equal(h.canvas, null);
});

test('after playback starts, a 6s frame stall still disables the fallback', async () => {
    const h=harness({delay:400});
    h.start();
    await h.advance(1500);
    assert.equal(h.active, true);
    assert.equal(h.paints, 1);
    await h.advance(6000);
    assert.equal(h.active, false);
    assert.match(h.badge, /当前没有舞台帧/);
    assert.equal(h.evidence().audio_active, false);
});

test('stop cancels polling and a stale decode releases its bitmap without painting', async () => {
    const h=harness({delay:100, decodeDelay:1000});
    h.start();
    await h.advance(300);
    assert.equal(h.active, true);
    assert.equal(h.paints, 0, 'decode still in flight');
    h.stop();
    await h.advance(1500);
    assert.equal(h.active, false);
    assert.equal(h.paints, 0, 'stale bitmap never reaches canvas');
    assert.equal(h.bitmapsClosed, 1, 'stale bitmap is closed');
    assert.equal(h.badgeHidden, true, 'explicit stop hides the badge');
    assert.equal(h.canvas, null);
    assert.equal(h.fetches[0].aborted, true);
});

test('restart after timeout ignores an aborted late first response and paints the fresh one', async () => {
    const h=harness({delay:[7000,650], ignoreAbort:true});
    h.start();
    await h.advance(5500);
    assert.equal(h.active, false, 'first attempt times out');
    h.start();
    await h.advance(1000);
    assert.equal(h.active, true);
    assert.equal(h.paints, 1, 'fresh attempt paints');
    const paintsAt=h.paints;
    await h.advance(2000);
    assert.equal(h.paints, paintsAt, 'late stale response must not paint again');
});
