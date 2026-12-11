"""Pinned KUNYU control-plane lifecycle baseline. In a fresh process, run from repo root:
PYTHONPATH=. CHROMIUM_BIN=/path/to/chromium python tests/benchmark_meeting_lifecycle.py
No production inputs, credentials, model, capture, speech synthesis or audience screen.
The real routes, host, queue, minutes generator, registry, SQLite, stage WS, JPEG HTTP and
Chromium decode run; the synthetic stage client is not index.html. No WAN is permitted.
"""

# A probe must never mutate the environment, imports or cwd of a test runner.
if __name__ == '__main__':
    import asyncio
    import collections
    import json
    import os
    import resource
    import socket
    import sys
    import tempfile
    import time
    import types
    import uuid
    from contextlib import contextmanager
    from pathlib import Path

    ROOT = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(ROOT))
    TEMP = tempfile.TemporaryDirectory(prefix="kunyu-synthetic-show-")
    R = Path(TEMP.name)
    os.chdir(R)
    for key in list(os.environ):
        if key.startswith(("HOST_", "KUNYU_", "KB_", "MEETING_", "SENSETIME_", "MAGPIE_", "TTS_")):
            os.environ.pop(key)
    os.environ.update(MEETING_DB=str(R/"run.db"), HOST_MINUTES_DIR=str(R/"minutes"), KB_ENABLED="0",
                      HOST_MINUTES_LLM="0", HOST_STATE_RESUME="0", KUNYU_REHEARSAL_ROOT=str(R/"rehearsal"),
                      HOST_TRACE_DIR=str(R/"traces"), KUNYU_LOG_DIR=str(R/"logs"),
                      KUNYU_CONTROL_TOKEN="synthetic-control")
    # Capture is explicitly 'none'. Lightweight environments may not have the WAV decoder.
    try:
        import soundfile
    except ImportError:
        sys.modules["soundfile"] = types.ModuleType("soundfile")

    from aiohttp import web
    from aiohttp.test_utils import TestServer, TestClient
    from PIL import Image
    from playwright.async_api import async_playwright
    from unittest.mock import patch
    from host.brain import MeetingHost
    from host.runner import runner
    from server import deck_routes, host_routes, meeting_routes, show_routes
    from server.meeting_registry import MeetingRegistry
    from server.show_state import ShowState

    DECK = "ab" * 16
    LINE = "测试项目由主持人周三完成。"
    HEARD = "本次测试唯一结论是先完成一轮彩排。"
    PAGES = """<!doctype html><img id=stage><script>
    const sock = new WebSocket(location.origin.replace('http:','ws:')+'/api/show/ws?role=stage&page=index&visible=1&token=synthetic-control');
    window.draws=[];window.ready=false;const send=x=>sock.send(JSON.stringify(x));
    sock.onmessage = async e => {
     const m=JSON.parse(e.data);
     if (m.type==='hello'){window.ready=true;return;}
     if (m.type==='command'){send({type:'ack',id:m.id,ok:true});return;}
     if (m.type!=='state' || !m.confirm_output)return;
     const d=m.data.graphic.program;
     if (d?.kind==='deck'){
      const img=document.querySelector('img');img.src='/api/show/decks/'+d.id+'/'+d.page+'.jpg';
      await img.decode();
      const cvs=document.createElement('canvas');cvs.width=cvs.height=1;
      const c=cvs.getContext('2d');c.drawImage(img,0,0,1,1);
      const rgb=Array.from(c.getImageData(0,0,1,1).data);
      if (!(d.page===1?rgb[0]>200&&rgb[2]<30:rgb[2]>200&&rgb[0]<30))throw Error('wrong page color');
      window.draws.push({page:d.page,rgb:rgb.slice(0,3)});
     }
     send({type:'output_applied',revision:m.data.revision});
    };</script>"""
    def rss_mib(key="VmRSS"):
        with open("/proc/self/status") as f:
            return int(next(l for l in f if l.startswith(key+":")).split()[1])/1024
    class FakeRTC:
        # No actual avatar media or RTC peer. Endpoint still creates a real meeting ID.
        def __init__(self): self.sid = None
        def current_program_session(self): return self.sid
        async def ensure_program_session(self, sid): self.sid = sid
        async def close_program_session(self, sid): self.sid = None
        def notice_meeting_change(self, *_a, **_kw): pass

    async def main():
        deck_routes.ROOT=R/"decks"
        folder=deck_routes.ROOT/DECK; folder.mkdir(parents=True)
        for i,color in enumerate(("red","blue"),1):
            Image.new("RGB",(128,96),color).save(folder/f"{i}.jpg")
        (folder/"meta.json").write_text(json.dumps({"id":DECK,"title":"合成演示","pages":2,"created_at":"2026-01-01"}))
        requests=[]; phases={}; stage_calls=collections.Counter(); active="setup"; api_wall=[]
        @web.middleware
        async def meter(req, handler):
            meter_row={"phase":active,"method":req.method,"path":req.path}; requests.append(meter_row)
            started=time.perf_counter_ns()
            try: return await handler(req)
            finally: meter_row["server_ms"]=round((time.perf_counter_ns()-started)/1e6,3)
        app=web.Application(middlewares=[meter])
        state=show_routes.setup_show_routes(app,state=ShowState(str(R/"show.json"),str(R/"audit.jsonl")))
        rtc=FakeRTC(); app["rtc_manager"]=rtc
        meeting_routes.setup_meeting_routes(app,MeetingRegistry(root=R/"registry"),auto_live=False)
        host_routes.setup_host_routes(app)
        async def fixture(req):
            return web.Response(text=PAGES,content_type="text/html")
        app.router.add_get("/fixture-stage",fixture)
        @contextmanager
        def phase(key):
            nonlocal active
            active=key; req_count=len(requests); start=time.perf_counter_ns(); r0=rss_mib()
            cpu0=time.process_time_ns()
            try: yield
            finally:
                phases[key]={"wall_ms":round((time.perf_counter_ns()-start)/1e6,3),
                             "http":len(requests)-req_count,
                             "operator_http_ms":round(sum(x["ms"] for x in api_wall if x["phase"]==key),3),"python_cpu_ms":round((time.process_time_ns()-cpu0)/1e6,3),
                             "rss_start_mib":round(r0,3),"rss_end_mib":round(rss_mib(),3)}
                active="setup"
        def fake_media(_brain, path, _payload):
            if path not in ("/human","/interrupt_talk"):
                raise ValueError("unexpected media action")
            stage_calls[path]+=1
        connect0=socket.socket.connect
        def local_connect(sock, addr):
            if sock.family in (socket.AF_INET,socket.AF_INET6) and (addr[0] not in ("::1","127.0.0.1") or addr[1] != cli.make_url("/").port):
                raise OSError("fixture permits only its ephemeral loopback service")
            return connect0(sock,addr)
        async with TestClient(TestServer(app)) as cli,async_playwright() as pw:
            browser=await pw.chromium.launch(executable_path=os.environ.get("CHROMIUM_BIN"),args=["--no-sandbox"])
            try:
                pg=await browser.new_page()
                await pg.goto(str(cli.make_url("/fixture-stage")))
                await pg.wait_for_function("window.ready===true")
                headers={"X-Control-Token":"synthetic-control"}
                async def api(method, url, body=None, markdown=False):
                    start=time.perf_counter_ns()
                    async with cli.request(method,url,headers=headers,**({"json":body} if body is not None else {})) as resp:
                        text = await resp.text()
                        api_wall.append({"phase":active,"method":method,"ms":(time.perf_counter_ns()-start)/1e6})
                        assert resp.status==200,(method,url,resp.status,text[:500])
                        return text if markdown else json.loads(text)
                lease=None
                async def command(action, **args):
                    payload={"action":action,"actor":"bench","args":args,"command_id":uuid.uuid4().hex,
                             "lease_id":lease,"expected_revision":state.snapshot()["revision"]}
                    return (await api("POST","/api/show/command",payload))["data"]
                with patch.object(socket.socket,"connect",local_connect),patch.object(runner,"_session_exists",lambda sid:sid==rtc.sid), \
                     patch.object(MeetingHost,"_post",fake_media),patch.object(MeetingHost,"_wait_speaking_done",lambda *_:None):
                    base_rss=rss_mib()
                    with phase("programme_prepare_read"):
                        plan={"cues":[{"id":"s1","title":"开场","kind":"fixed","minutes":2,"content":"欢迎。"},
                                      {"id":"s2","title":"产品说明","kind":"fixed","minutes":5,"content":"进入演示。",
                                       "deck":{"id":DECK,"title":"合成演示","pages":2,"startPage":1}}]}
                        await api("PUT","/api/show/rehearsal-plan",{"rundown_id":"bench","actor":"bench",
                                  "meeting_key":"demo","version":0,"plan":plan})
                        loaded=(await api("GET","/api/show/rehearsal-plan?rundown_id=bench&meeting_key=demo"))["plan"]["plan"]
                        assert loaded==plan
                    with phase("prepare_start"):
                        await api("POST","/api/meeting/prepare",{"title":"合成彩排"})
                        payload=(await api("POST","/api/meeting/start",{"agenda":[dict(title=x["title"],minutes=x["minutes"],script=x["content"]) for x in loaded["cues"]],"capture":"none","event":{"opening":"欢迎。","closing":"散会。"}}))["data"]
                        sid=payload["instance_id"]
                        await asyncio.to_thread(runner.brain._say_queue.join)
                        assert runner.brain.state=="discussing" and runner.brain.minutes_engine is not None
                    with phase("take_control_advance"):
                        lease=(await command("lease_acquire"))["lease_id"]
                        nxt=(await api("POST","/api/host/advance",{}))["data"]
                        assert nxt["brain"]["current"]==1
                        await asyncio.to_thread(runner.brain._say_queue.join)
                    with phase("deck_preview_take_decode"):
                        await command("graphic_preview",graphic={"kind":"deck","id":DECK,"title":"合成演示","text":"版面","page":1})
                        take=await command("graphic_take")
                        assert take["ack"]["acked"] and (await pg.evaluate("draws.at(-1).page"))==1
                    with phase("deck_flip_decode"):
                        ack=await command("graphic_page",target="program",page=2)
                        assert ack["ack"]["acked"] and (await pg.evaluate("draws.at(-1).page"))==2
                    with phase("manual_speech_dispatch"):
                        await api("POST","/api/host/speak",{"kind":"manual","text":LINE})
                        await asyncio.to_thread(runner.brain._say_queue.join)
                        assert any(x["text"]==LINE for x in runner.brain.host_log)
                    with phase("synthetic_asr_final"):
                        await asyncio.to_thread(runner.brain.on_final,HEARD)
                        assert runner.brain.transcript[-1]["text"]==HEARD
                    with phase("end_write_minutes"):
                        end=(await api("POST","/api/host/end-with-stage",{"lease_id":lease,
                              "expected_revision":state.snapshot()["revision"],"expected_started_at":runner.started_at}))["data"]
                        assert end["host_ended"] and not end["stage"]["degraded"]
                    with phase("minutes_list_read"):
                        listing=await api("GET","/api/host/minutes/list")
                        doc=await api("GET","/api/host/minutes?meeting_id="+sid,markdown=True)
                        assert HEARD in doc and listing["data"]["items"]
                    print(json.dumps({"phases":phases,"setup_http":sum(x["phase"]=="setup" for x in requests),
                        "total_phase_ms":round(sum(v["wall_ms"] for v in phases.values()),3),
                        "http_total":len(requests),"peak_rss_mib":round(max(rss_mib("VmHWM"),resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024,rss_mib(),*(v["rss_end_mib"] for v in phases.values())),3),
                        "rss_before_mib":round(base_rss,3),"rss_after_mib":round(rss_mib(),3),"browser_rgb":await pg.evaluate("draws"),
                        "stub_media_calls":dict(stage_calls),"minutes_utf8_bytes":len(doc.encode()),
                        "power_supply_devices":[x.name for x in Path("/sys/class/power_supply").glob("*")],
                        "rapl_energy_files":[str(x) for x in Path("/sys/class/powercap").glob("*/energy_uj")]},
                        ensure_ascii=False))
            finally: await browser.close()

    try:
        asyncio.run(main())
    finally:
        TEMP.cleanup()

