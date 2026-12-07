"""Reproduce the bigscreen video-selection/watchdog bug.

Serve a web root (old or fixed), use a fake RTCPeerConnection + a real 25fps
canvas stream, force the full-screen overlay, then stop #video's
requestVideoFrameCallback to simulate Chrome occlusion while #bigscreenVideo
keeps playing.  Record:

- ShowAgent.status().video.frames (the element read by stats/preview),
- the visible #bigscreenVideo playback quality,
- whether the stale #video triggers scheduleAutoReconnect.

Usage:
  venv/bin/python tests/tools/repro_bigscreen_video.py \
    --root /tmp/repro-old-web --label old --out /tmp/old.json
"""
import argparse, json, threading, time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from playwright.sync_api import sync_playwright

INIT = r"""
(() => {
  const RealResponse = window.Response;
  const realFetch = window.fetch.bind(window);
  let offerSeq = 0;
  window.__pcs = [];
  window.__stallCalls = 0;
  const json = (payload, headers) => new RealResponse(JSON.stringify(payload), {
    status: 200, headers: Object.assign({'Content-Type': 'application/json'}, headers || {}),
  });
  class FakeDC extends EventTarget {
    constructor(){ super(); this.label='chat'; }
    close(){}
  }
  class FakePC extends EventTarget {
    constructor(config){
      super(); this.config=config; this.signalingState='stable';
      this.iceGatheringState='complete'; this.connectionState='new';
      this.localDescription=null; window.__pcs.push(this);
    }
    addTransceiver(){}
    async createOffer(){ return {type:'offer', sdp:'v=0\r\no=fake 1 1 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n'}; }
    async setLocalDescription(d){ this.signalingState='have-local-offer'; this.localDescription=d; }
    async setRemoteDescription(d){ this.signalingState='stable'; this.remoteDescription=d; }
    createDataChannel(){ return new FakeDC(); }
    close(){ this.signalingState='closed'; this.connectionState='closed'; }
    setConnectionState(s){ this.connectionState=s; this.dispatchEvent(new Event('connectionstatechange')); }
    emitTrack(kind, stream){ const e=new Event('track'); e.track={kind}; e.streams=[stream]; this.dispatchEvent(e); }
  }
  window.RTCPeerConnection = FakePC;
  window.fetch = (url, opts) => {
    const target=String(url);
    if (target==='/offer') { const seq=offerSeq++; return Promise.resolve(json({type:'answer',sdp:'v=0 fake answer',sessionid:'sid-'+seq})); }
    if (target==='/human') return Promise.resolve(json({code:0,msg:'ok'}));
    if (target==='/api/host/status') return Promise.resolve(json({code:0,data:{brain:null,running:false}}));
    if (target==='/api/avatar') return Promise.resolve(json({code:0,data:{avatars:[]}}));
    if (target==='/api/host/voices') return Promise.resolve(json({code:0,data:{voices:[]}}));
    return realFetch(url, opts);
  };
  window.__makeStream = () => {
    const c=document.createElement('canvas'); c.width=640; c.height=360;
    const ctx=c.getContext('2d'); let n=0;
    const draw=()=>{ n++; ctx.fillStyle='hsl('+(n%360)+',80%,50%)'; ctx.fillRect(0,0,640,360); requestAnimationFrame(draw); };
    draw();
    return c.captureStream(25);
  };
})();
"""

def run(root, label, out, wait_s=13):
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(root)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    data = {'label': label, 'web_root': str(root)}
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True, args=['--autoplay-policy=no-user-gesture-required'])
        page = b.new_page(viewport={'width': 1600, 'height': 900}, ignore_https_errors=True)
        errs=[]; page.on('pageerror', lambda e: errs.append(str(e)))
        page.add_init_script(INIT)
        page.goto(base + '/index.html', wait_until='domcontentloaded', timeout=30000)
        page.wait_for_timeout(1200)
        # Load show-agent directly; the fake backend has no /api/show/state,
        # so its polling/state-apply cannot start/stop the media under test.
        page.add_script_tag(url=base + '/assets/js/show-agent.js?v=repro')
        page.wait_for_function("window.ShowAgent && typeof ShowAgent.status === 'function'")
        # wrap scheduleAutoReconnect to count (must be after index parsed)
        page.evaluate("""
          () => {
            const real = scheduleAutoReconnect;
            scheduleAutoReconnect = function(kind){ window.__stallCalls += 1; return real.apply(this, arguments); };
          }
        """)
        page.evaluate("start()")
        page.wait_for_timeout(500)
        # connect the page's current fake pc + feed a real 25fps canvas stream
        page.evaluate("""
          () => {
            const p = pc;
            p.setConnectionState('connected');
            const stream = __makeStream();
            window.__stream = stream;
            p.emitTrack('video', stream);
            p.emitTrack('audio', new MediaStream());
          }
        """)
        page.wait_for_timeout(1500)
        # force the full-screen overlay (headless fullscreen request may immediately exit)
        page.evaluate("""
          () => {
            const stage=document.getElementById('bigscreen');
            stage.hidden=false; document.body.classList.add('bigscreen-on');
            syncBigscreenVideo();
          }
        """)
        page.wait_for_timeout(800)
        # distinguish visible element from covered #video
        page.evaluate("""
          () => {
            const main=document.getElementById('video');
            const big=document.getElementById('bigscreenVideo');
            main.getVideoPlaybackQuality=()=>({totalVideoFrames:111,droppedVideoFrames:11});
            big.getVideoPlaybackQuality=()=>({totalVideoFrames:222,droppedVideoFrames:2});
          }
        """)
        data['before'] = page.evaluate("""
          () => ({
            conn: connState,
            bigscreen: document.getElementById('bigscreen').hidden === false,
            lastAgeMs: lastVideoFrameAt ? Date.now() - lastVideoFrameAt : null,
            stats: (window.ShowAgent ? ShowAgent.status().video : null),
            bigQuality: (() => { const q=document.getElementById('bigscreenVideo').getVideoPlaybackQuality(); return {frames:q.totalVideoFrames,dropped:q.droppedVideoFrames}; })(),
            pcCount: __pcs.length,
            stallCalls: __stallCalls,
          })
        """)
        # simulate the real occlusion: stop #video rVFC only; bigscreen keeps playing
        page.evaluate("""
          () => {
            const main=document.getElementById('video');
            main.requestVideoFrameCallback = () => 0;
          }
        """)
        page.wait_for_timeout(300)
        page.evaluate("lastVideoFrameAt = Date.now() - 11000")
        time.sleep(wait_s)
        data['after'] = page.evaluate("""
          () => ({
            lastAgeMs: lastVideoFrameAt ? Date.now() - lastVideoFrameAt : null,
            pcCount: __pcs.length,
            stallCalls: __stallCalls,
            stats: (window.ShowAgent ? ShowAgent.status().video : null),
            bigQuality: (() => { const q=document.getElementById('bigscreenVideo').getVideoPlaybackQuality(); return {frames:q.totalVideoFrames,dropped:q.droppedVideoFrames}; })(),
            hidden: document.getElementById('bigscreen').hidden,
          })
        """)
        data['errors'] = errs
        page.screenshot(path=str(Path(out).with_suffix('.png')))
        b.close()
    server.shutdown(); server.server_close()
    Path(out).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf-8')
    print(json.dumps(data, ensure_ascii=False, indent=1))

if __name__ == '__main__':
    ap=argparse.ArgumentParser()
    ap.add_argument('--root', required=True)
    ap.add_argument('--label', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--wait', type=float, default=13)
    a=ap.parse_args()
    run(Path(a.root), a.label, a.out, a.wait)
