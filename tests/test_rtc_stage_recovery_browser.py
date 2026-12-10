"""Real Chromium/loopback RTP first frames on both sides of a simulated transport interruption; no GPU or venue."""
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(os.environ.get("KUNYU_TEST_ROOT", Path(__file__).resolve().parents[1]))

SOURCE = r"""
(() => {
  const network = window.fetch.bind(window), nativeTimer = window.setTimeout.bind(window);
  window.stageRequests = []; window.senders = [];
  window.setTimeout = (fn, ms, ...args) => nativeTimer(fn, window.stageDrop && [3000,6000,12000].includes(ms) ? 160 : ms, ...args);
  window.fetch = async function(url, opts) {
    const path = new URL(url,location.href).pathname;
    if (!['/offer','/api/rtc/stage-resume'].includes(path)) {
      if(path.startsWith('/api/')) return Response.json({code:0,data:{}});
      return network(url,opts);
    }
    const body = JSON.parse(opts.body);
    stageRequests.push({path,sid:body.resume||null,newSession:!!body.new_session});
    const idx = stageRequests.length;
    if (idx === 2) return Response.json({msg:'brief fixture interruption'}, {status:503});
    const sender = new RTCPeerConnection({iceServers:window.KUNYU_ICE_SERVERS || []}); senders.push(sender);
    const canvas = document.createElement('canvas');canvas.width=128;canvas.height=72;
    const ctx=canvas.getContext('2d');const stream=canvas.captureStream(15);
    function paint(){ctx.fillStyle=idx===1?'rgb(230,10,5)':'rgb(0,220,10)';ctx.fillRect(0,0,128,72);
      ctx.fillStyle='white';ctx.fillRect(Date.now()%10,0,1,1);}
    paint();setInterval(paint,60);
    await sender.setRemoteDescription({type:'offer',sdp:body.sdp});
    sender.addTrack(stream.getVideoTracks()[0],stream);
    await sender.setLocalDescription(await sender.createAnswer());
    if(sender.iceGatheringState!=='complete') await new Promise(resolve=>{const end=()=>{if(sender.iceGatheringState==='complete')resolve();};sender.addEventListener('icegatheringstatechange',end);end();});
    return Response.json({...sender.localDescription.toJSON(),sessionid:'stage-a',voice:'',audio_owner:true});
  };
  window.stageColour=() => {const v=document.querySelector('#video');
    if(!v||v.readyState<2||v.videoWidth!==128)return '';
    const c=document.createElement('canvas');c.width=2;c.height=2;const x=c.getContext('2d');
    x.drawImage(v,0,0,2,2);const [r,g]=x.getImageData(1,1,1,1).data;return r>g+70?'red':g>r+70?'green':'';};
})();
"""


class LoopbackStageRecovery(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # No public STUN/TURN or remote services: the optional local relay is
        # useful on restricted CI/browser hosts that expose no host candidates.
        cls.turn_port = os.getenv("KUNYU_LOCAL_TURN_PORT")
        turn = os.getenv("KUNYU_TEST_TURN_BIN") or shutil.which("turnserver")
        if not cls.turn_port and turn:
            temp = tempfile.TemporaryDirectory()
            cls.addClassCleanup(temp.cleanup)
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            proc = subprocess.Popen([turn, "-n", "--no-cli", "--no-tls", "--no-dtls", "--no-udp",
                "--no-tcp-relay", "--listening-ip=127.0.0.1", "--relay-ip=127.0.0.1",
                "--listening-port=" + str(port), "--allow-loopback-peers",
                "--denied-peer-ip=0.0.0.0-255.255.255.255", "--allowed-peer-ip=127.0.0.1",
                "--denied-peer-ip=::-ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff", "--relay-threads=1",
                "--lt-cred-mech", "--realm=local.test", "--user=fixture:local-only",
                "--pidfile=" + temp.name+"/turn.pid", "--userdb="+temp.name+"/turn.db",
                "--log-file=stdout"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            def cleanup():
                proc.terminate()
                proc.wait(timeout=5)
            cls.addClassCleanup(cleanup)
            for _ in range(60):
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=.1):
                        break
                except OSError:
                    time.sleep(.05)
            else:
                raise RuntimeError("local TURN fixture failed to listen")
            cls.turn_port = str(port)

    def test_after_one_temporary_gateway_failure_the_audience_video_presents_again(self):
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_BIN"), args=["--allow-loopback-in-peer-connection","--disable-features=WebRtcHideLocalIpsWithMdns","--use-fake-device-for-media-stream","--use-fake-ui-for-media-stream","--autoplay-policy=no-user-gesture-required"])
            try:
                page = browser.new_page()
                def serve(route):
                    if re.match(r"^http://127\.0\.0\.1/index\.html",route.request.url):
                        route.fulfill(body=(ROOT/"web/index.html").read_text(),content_type="text/html")
                    else:
                        route.fulfill(body="",content_type="text/css" if ".css" in route.request.url else "text/javascript")
                page.route("**/*",serve)
                ice = ""
                if self.turn_port:
                    ice = "window.KUNYU_ICE_SERVERS=[{urls:'turn:127.0.0.1:"+str(int(self.turn_port))+"?transport=tcp', username:'fixture', credential:'local-only'}];"
                page.add_init_script(ice+SOURCE)
                page.goto("http://127.0.0.1/index.html")
                page.evaluate("start()")
                page.wait_for_function("drivingState==='live' && stageColour()==='red'", timeout=8000)
                page.evaluate("""() => { window.stageDrop=true; const peer=pc;
                  Object.defineProperty(peer,'connectionState',{configurable:true,value:'disconnected'});
                  peer.dispatchEvent(new Event('connectionstatechange')); }""")
                page.wait_for_function("drivingState==='live' && stageColour()==='green'",timeout=8000)
                self.assertEqual(page.evaluate("stageRequests"),[
                    {"path":"/offer","sid":None,"newSession":False},
                    {"path":"/api/rtc/stage-resume","sid":"stage-a","newSession":False},
                    {"path":"/api/rtc/stage-resume","sid":"stage-a","newSession":False}])
            finally:
                browser.close()
