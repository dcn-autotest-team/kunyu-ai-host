"""Isolated real-browser WAV trial check using the native subprocess protocol.

From a clean checkout with the production Python dependencies + Playwright:
  CHROMIUM_BIN=/optional/chromium python tests/verify_wav_trial_browser.py

No production addresses, recordings, downloads, model weights or audio services.
Uses actual host HTML/JS, API routing and /kunyu relay, and temporary SQLite.
Only offline ASR/embedding in the child and unrelated live runner are stubbed.
"""
import asyncio, contextlib, importlib.util, io, json, os, pathlib, re, sys, tempfile, threading, types, unittest.mock as mock, urllib.parse, wave
from aiohttp import web
from playwright.async_api import async_playwright, expect
import numpy as np
ROOT=pathlib.Path(os.environ.get("KUNYU_QA_ROOT") or pathlib.Path(__file__).resolve().parents[1]).resolve()
SRC=ROOT
CAND=ROOT
ENGINE=os.environ.get("KUNYU_QA_BROWSER","chromium")
BROWSER=os.environ.get("CHROMIUM_BIN")
TOKEN="isolated-330-control-string"; SECRET="isolated-330-signing-only"
BASIC=("syntheticOperator","not-a-real-password")
MID="synthetic-330-before-meeting"
TITLE="合成旧场纪要保留"
TEXT="旧版资料不改，人工负责人仍是合成小王。"
MODE="offline-speakers"
def load_as(name,path):
    spec=importlib.util.spec_from_file_location(name,str(path))
    module=importlib.util.module_from_spec(spec)
    sys.modules[name]=module
    spec.loader.exec_module(module)
    return module
def synth():
    signal=(np.arange(38400,dtype=np.int32)%160-80)*70+12000
    signal=signal.astype("<i2")
    silent=np.zeros(9600,dtype="<i2")
    seq=np.concatenate([silent,signal,silent,-signal,silent,signal,silent,-signal,silent,np.concatenate([signal[:19200],-signal[:19200]]),silent])
    out=io.BytesIO()
    with wave.open(out,"wb") as w:
        w.setparams((1,2,16000,0,"NONE","not compressed"));w.writeframes(seq.tobytes())
    return out.getvalue()
WAV=synth()
WORKER_BOOT="import os, pathlib, runpy, sys, types, numpy as np\nsys.path.insert(0,SRC)\nimport host, server, host.minutes\nhost.__path__.insert(0,str(pathlib.Path(CAND)/\"host\"))\nhost.minutes.__path__.insert(0,str(pathlib.Path(CAND)/\"host/minutes\"))\nserver.__path__.insert(0,str(pathlib.Path(CAND)/\"server\"))\nimport utils.logger\ndef marker(name):\n    with open(MARKER,\"a\",encoding=\"utf-8\") as fp:\n        fp.write(name+\"\\n\")\nclass Stream:\n    def accept_waveform(self, rate, pcm):\n        assert rate==16000\n        self.pcm=pcm\n    def input_finished(self): pass\nclass Recognizer:\n    def create_stream(self): return Stream()\n    def decode_stream(self,s):\n        s.result=types.SimpleNamespace(text=\"合成试跑转写，只保留本次实验。\")\nclass Emb:\n    dim=192\n    def __init__(self,config): pass\n    def create_stream(self): return Stream()\n    def is_ready(self,s): return bool(len(s.pcm))\n    def compute(self,s): return np.eye(192,dtype=np.float32)[int(s.pcm.mean()<0)]\ndef asr_factory(**kwargs):\n    marker(\"fake ASR initialized\")\n    return Recognizer()\ndef emb_config(**kwargs):\n    marker(\"fake embedding initialization attempted\")\n    if not SPEAKER:raise RuntimeError(\"synthetic embedding failure\")\n    return types.SimpleNamespace(validate=lambda:True)\nsys.modules[\"sherpa_onnx\"]=types.SimpleNamespace(\n   OfflineRecognizer=types.SimpleNamespace(from_sense_voice=asr_factory),\n   SpeakerEmbeddingExtractorConfig=emb_config, SpeakerEmbeddingExtractor=Emb)\nrunpy.run_module(\"server.wav_rehearsal_worker\",run_name=\"__main__\")\n"
async def main(tmp):
    global refs
    p=pathlib.Path(tmp)
    os.environ.update(KUNYU_CONTROL_TOKEN=TOKEN, KUNYU_MINUTES_SHARE_KEY=SECRET, KUNYU_PUBLIC_BASE_URL="http://127.0.0.1", KUNYU_DATA_ROOT=str(p/"data"), MEETING_DB=str(p/"meetings.db"), HOST_TMP_DIR=str(p/"audio"), HOST_TRACE_DIR=str(p/"trace"), KUNYU_LOG_DIR=str(p/"logs"), HOST_MINUTES_DIR=str(p/"minutes"), HOST_MINUTES_LLM="0")
    pathlib.Path(p/"minutes").mkdir()
    pathlib.Path(p/"data").mkdir()
    sys.path.insert(0,str(SRC))
    import host
    host.__path__.insert(0,str(CAND/"host"))
    import host.minutes
    host.minutes.__path__.insert(0,str(CAND/"host/minutes"))
    import server
    server.__path__.insert(0,str(CAND/"server"))
    # Isolate the live runner; any legacy media attempt would fail and is counted.
    run_stub=types.ModuleType("host.runner")
    run_stub.MINUTES_DIR=p/"minutes";run_stub.LIVE_STATES={"discussing","speaking"}
    run_stub.runner=types.SimpleNamespace(brain=None,capture="browser",status=lambda:{"running":False}, start=mock.Mock(side_effect=AssertionError("no live runner")))
    run_stub.devices=lambda: []
    sys.modules["host.runner"]=run_stub
    probe=types.ModuleType("host.tts_probe")
    async def unavailable_probe(*a,**kw): raise AssertionError("no synthesis probe during this test")
    probe.probe_tts=unavailable_probe
    sys.modules["host.tts_probe"]=probe
    from server import host_routes as R, wav_rehearsal_routes as WR, share_token, auth_middleware
    from host.minutes import wav_rehearsal as W
    from host.minutes.store import init_db, connect, lookup_markdown
    from deploy.relay import kunyu_path_proxy as relay
    db=str(p/"meetings.db")
    init_db(db)
    def seed(mid, key, text):
        with contextlib.closing(connect(db)) as conn:
            stamp="2026-12-15T21:00:00"
            conn.execute("INSERT INTO meetings(meeting_key,meeting_id,title,status,started_at,ended_at,updated_at) VALUES(?,?,?,'closed',?,?,?)",(key,mid,TITLE,stamp,stamp,stamp))
            conn.execute("INSERT INTO minutes_docs(meeting_key,doc_json,markdown,md_name,generated_at) VALUES(?,?,?,?,?)",(key,json.dumps({"meeting_id":mid}),"# "+TITLE+"\n\n## 对话记录\n- 09:00:10 "+text+"\n",key+".md",stamp))
    seed(MID,"synthetic-sealed-01",TEXT)
    seed("synthetic-other-330","synthetic-sealed-02","只出现在另一场")
    original=lookup_markdown(meeting_id=MID)
    key=share_token.mint_share_token(MID)
    calls=[]
    @web.middleware
    async def scope(req,handler):
        calls.append((req.method,req.path,req.query.get("mode"),req.headers.get("X-Control-Token")==TOKEN))
        return await handler(req)
    app=web.Application(middlewares=[scope,auth_middleware.control_auth_middleware])
    R.setup_host_routes(app)
    async def static(req):
        rel=req.match_info["file"]
        if rel.startswith("api/"):return web.json_response({"code":0,"data":{}})
        if not rel or pathlib.PurePosixPath(rel).is_absolute() or '..' in pathlib.PurePosixPath(rel).parts:
            return web.Response(status=404)
        for source in (CAND,SRC):
            target=source/"web"/rel
            if target.is_file(): return web.FileResponse(target)
        return web.Response(status=404)
    app.router.add_route("GET","/{file:.*}",static)
    ar=web.AppRunner(app);await ar.setup()
    site=web.TCPSite(ar,host="127.0.0.1",port=0);await site.start()
    port=site._server.sockets[0].getsockname()[1]
    direct=f"http://127.0.0.1:{port}"
    class Handler(relay.Handler):
        def log_message(*a): pass
    prox=relay.ThreadingHTTPServer(("127.0.0.1",0), Handler)
    prox.daemon_threads=True
    public=f"http://127.0.0.1:{prox.server_address[1]}"
    Handler.config=relay.ProxyConfig("/kunyu",("127.0.0.1",port),("127.0.0.1",port),*BASIC,"http","http",deck_public_origin=public)
    th=threading.Thread(target=prox.serve_forever,daemon=True);th.start()
    fixtures=types.SimpleNamespace(ready=True,speaker=True,hang=False)
    fixture_model=p/"synthetic-model-placeholder"
    fixture_model.write_text("Only a test sentinel. No model weights.",encoding="utf-8")
    marker=p/"model-attempts.txt"
    models=W.WavModels(fixture_model,fixture_model,fixture_model)
    procs=[]
    tags=[]
    orig_spawn=asyncio.create_subprocess_exec
    def job_command():
        if fixtures.hang:
            code="# QA_WAV_TRIAL_CHILD\nimport sys,time\nsys.stdin.buffer.read()\ntime.sleep(30)"
        else:
            code="# QA_WAV_TRIAL_CHILD\n"+f"SRC={str(SRC)!r};CAND={str(CAND)!r};MARKER={str(marker)!r};SPEAKER={fixtures.speaker!r}\n"+WORKER_BOOT
        return (sys.executable,"-B","-c",code)
    async def spy_spawn(*argv,**kw):
        proc=await orig_spawn(*argv,**kw)
        if any(isinstance(x,str) and x.startswith("# QA_WAV_TRIAL_CHILD") for x in argv):
            procs.append(proc)
            tags.append("hung" if fixtures.hang else "model-fixture")
        return proc
    def attempts():
        return marker.read_text(encoding="utf-8").splitlines() if marker.exists() else []
    async def valid_url(route):
        if urllib.parse.urlsplit(route.request.url).netloc not in {urllib.parse.urlsplit(direct).netloc,urllib.parse.urlsplit(public).netloc}:
            return await route.abort()
        return await route.continue_()
    async def app_context(browser,with_token,proxied):
        opt={"viewport":{"width":390 if proxied else 1280,"height":852},"service_workers":"block"}
        if proxied:opt["http_credentials"]={"username":BASIC[0],"password":BASIC[1]}
        c=await browser.new_context(**opt)
        await c.route("**/*", valid_url)
        pg=await c.new_page()
        pg.set_default_timeout(6000)
        url=(public+"/kunyu" if proxied else direct)
        await pg.goto(url+"/host.html"+("?token="+TOKEN if with_token else ""), wait_until="domcontentloaded")
        return c,pg,url
    async def open_panel(pg):
        panel=pg.locator('#offlineWavTrial')
        await expect(panel).to_be_attached()
        if not await panel.is_visible():
            for label in ('收音设置','收音','音频设置'):
                b=pg.get_by_text(label,exact=True).first
                if await b.is_visible():
                    await b.click()
                    if await panel.is_visible():break
        await expect(panel).to_be_visible()
        summary=panel.locator("summary").first
        if await summary.count() and await summary.is_visible():
            opened=await panel.evaluate("n=>!!n.open")
            if not opened:
                async with pg.expect_response(lambda r:r.request.method=="GET" and "mode="+MODE in r.url) as rs:
                    await summary.click()
                return (await rs.value).status
        label=pg.get_by_text('从录音试跑分节',exact=True)
        if await label.count():
            async with pg.expect_response(lambda r:r.request.method=="GET" and "mode="+MODE in r.url) as rs:
                await label.first.click()
            return (await rs.value).status
        return None
    async def grouped_case(browser,proxied=False,speaker=True):
        fixtures.ready=True;fixtures.speaker=speaker
        c,pg,url=await app_context(browser,True,proxied)
        try:
            await open_panel(pg)
            fh=pg.locator('#offlineWavFile')
            await expect(fh).to_be_enabled()
            await fh.set_input_files({"name":"synthetic-fixture.wav","mimeType":"audio/wav","buffer":WAV})
            ok=pg.locator('#offlineWavRun')
            await expect(ok).to_be_enabled()
            async with pg.expect_response(lambda r:r.request.method=="POST" and "mode="+MODE in r.url) as r:
                await ok.click()
            response=await r.value
            assert response.status==200,(response.status,await response.text())
            result=pg.locator("#offlineWavResult")
            await expect(result).to_contain_text("合成试跑转写")
            txt=await result.inner_text()
            if speaker:
                assert "发言人 A" in txt and "发言人 B" in txt and "未标注" in txt,txt
            else:
                assert "发言人 A：" not in txt and "发言人 B：" not in txt and ("未区分说话人" in txt or "保留逐段转写" in txt),txt
            assert "负责人：发言人" not in txt,txt
            if proxied:
                assert await result.evaluate("e=>e.scrollWidth <= e.clientWidth + 1")
            if speaker:
                link=pg.locator("#offlineWavDownload")
                async with pg.expect_download() as dl:
                    await link.click()
                content=pathlib.Path(await (await dl.value).path()).read_text(encoding="utf-8")
                assert content.strip()==txt.strip()
            assert attempts() and run_stub.runner.start.call_count==0
            assert lookup_markdown(meeting_id=MID)==original
            print("actual page+route", "prefix" if proxied else "root", "grouped with unknown" if speaker else "degraded transcript", response.status)
        finally: await c.close()
    async def unavailable(browser,auth=True,proxied=True):
        fixtures.ready=False;fixtures.speaker=False
        before=len(attempts())
        c,pg,url=await app_context(browser,auth,proxied)
        try:
            status=await open_panel(pg)
            await expect(pg.locator('#offlineWavNote')).to_contain_text("管理员")
            await expect(pg.locator('#offlineWavOptions,#offlineWavFile,#offlineWavRun')).to_have_count(0)
            assert len(attempts())==before
            print("actual page+route", "missing models" if auth else "no control authorization",status)
        finally: await c.close()
    async def exceptions(browser):
        async def pick(pg,data):
            f=pg.locator("#offlineWavFile")
            await expect(f).to_be_enabled()
            await f.set_input_files({"name":"isolated-test.wav","mimeType":"audio/wav","buffer":data})
        def post(r):
            return r.request.method=="POST" and "mode="+MODE in r.url
        fixtures.ready=True; fixtures.speaker=True
        c,pg,url=await app_context(browser,True,False)
        try:
            await open_panel(pg)
            previous=attempts()
            await pick(pg,b"ordinary invalid WAV test fixture")
            async with pg.expect_response(post) as bad:
                await pg.locator("#offlineWavRun").click()
            badr=await bad.value
            assert badr.status==400 and (await badr.json())["code"]=="invalid_wav",await badr.text()
            assert attempts()==previous
            await expect(pg.locator("#offlineWavResult")).to_be_hidden()
            print("real worker protocol refuses invalid WAV before either model factory")
            await pick(pg,WAV)
            fixtures.hang=True
            at=len(procs)
            with mock.patch.object(WR,"WORKER_SECONDS",0.7):
                async with pg.expect_response(post) as timed:
                    await pg.locator("#offlineWavRun").click()
                rr=await timed.value
                err=await rr.text()
                assert rr.status in (408,503,504),err
                assert "超时" in (await rr.json())["message"],err
            assert len(procs)==at+1 and procs[-1].returncode is not None
            await expect(pg.locator("#offlineWavResult")).to_be_hidden()
            await expect(pg.locator("#offlineWavNote")).to_contain_text("超时")
            fixtures.hang=False
            async with pg.expect_response(post) as retry:
                await pg.locator("#offlineWavRun").click()
            assert (await retry.value).ok
            await expect(pg.locator("#offlineWavResult")).to_contain_text("发言人 A")
            print("real child deadline produced retryable browser message, child exited and retry succeeded")
            fixtures.hang=True
            at=len(procs)
            cancel=pg.locator("#offlineWavCancel")
            await pg.locator("#offlineWavRun").click()
            for _ in range(100):
                if len(procs)>at:break
                await asyncio.sleep(.02)
            assert len(procs)==at+1,"missing cancellation test worker"
            await expect(cancel).to_be_visible()
            await cancel.click()
            await expect(pg.locator("#offlineWavResult")).to_be_hidden()
            await expect(pg.locator("#offlineWavNote")).to_contain_text(re.compile("取消|停止等待"))
            await asyncio.wait_for(procs[-1].wait(), 6)
            assert procs[-1].returncode is not None
            fixtures.hang=False
            async with pg.expect_response(post) as resumed:
                await pg.locator("#offlineWavRun").click()
            assert (await resumed.value).ok
            print("user clicked Cancel: browser dropped old result, real child exited and new request succeeded")
        finally:
            fixtures.hang=False
            await c.close()
    async def availability_retry(browser):
        fixtures.ready=True
        c,pg,url=await app_context(browser,True,True)
        seen=0
        release = asyncio.Event()
        async def delayed_first_check(route):
            nonlocal seen
            if route.request.method=="GET":
                seen+=1
                if seen==1:
                    await release.wait()
            with contextlib.suppress(Exception):
                await route.continue_()
        try:
            await pg.route(re.compile(r"/api/host/feed\?mode=offline-speakers$"),delayed_first_check)
            # Exercise the real 9 s deadline; do not also shorten the successful retry.
            panel=pg.locator("#offlineWavTrial")
            if not await panel.is_visible():
                for label in ("收音设置","收音","音频设置"):
                    b=pg.get_by_text(label,exact=True).first
                    if await b.is_visible():
                        await b.click()
                        if await panel.is_visible(): break
            summary=panel.locator("summary").first
            await summary.click()
            note=pg.locator("#offlineWavNote")
            await expect(note).to_contain_text("请检查网络后重试", timeout=13000)
            release.set()
            await expect(pg.locator("#offlineWavFile")).to_have_count(0)
            await summary.click()
            await pg.wait_for_function("!document.getElementById('offlineWavTrial').open")
            await summary.click()
            await expect(pg.locator("#offlineWavFile")).to_be_enabled()
            assert seen>=2
            print("proxied readiness GET deadline explained failure; reopened panel recovered")
        finally:
            release.set()
            await c.close()

    async def official_meeting_preempts(browser):
        fixtures.ready=True; fixtures.speaker=True
        c,pg,url=await app_context(browser,True,True)
        try:
            await open_panel(pg)
            f=pg.locator("#offlineWavFile")
            await expect(f).to_be_enabled()
            await f.set_input_files({"name":"isolated-test.wav","mimeType":"audio/wav","buffer":WAV})
            at=len(procs)
            fixtures.hang=True
            async with pg.expect_response(lambda r:r.request.method=="POST" and "mode="+MODE in r.url) as result:
                await pg.locator("#offlineWavRun").click()
                for _ in range(100):
                    if len(procs)>at:break
                    await asyncio.sleep(.02)
                assert len(procs)==at+1 and procs[-1].returncode is None
                # Simulate state only; never call any meeting start action.
                run_stub.runner.brain=types.SimpleNamespace(state="discussing")
            r=await result.value
            data=await r.json()
            assert r.status==409 and data["code"]=="meeting_live",data
            assert procs[-1].returncode is not None
            await expect(pg.locator("#offlineWavNote")).to_contain_text("正式会议已开始")
            await expect(pg.locator("#offlineWavResult")).to_be_hidden()
            assert run_stub.runner.start.call_count==0
            print("simulated official state change preempted offline child over /kunyu; no live action")
        finally:
            run_stub.runner.brain=None
            fixtures.hang=False
            await c.close()
    async def signed_share(browser):
        c=await browser.new_context(viewport={"width":390,"height":852},service_workers="block")
        await c.route("**/*",valid_url)
        pg=await c.new_page()
        purl=public+"/kunyu"
        try:
            good=purl+"/after-meeting.html?t="+key
            async with pg.expect_response(lambda r:"/api/public/minutes/" in r.url and not r.url.endswith("/recording") and not "/deck" in r.url) as expect_response:
                await pg.goto(good,wait_until="domcontentloaded")
            r=await expect_response.value
            assert r.ok,await r.text()
            data=(await r.json())["data"]
            assert TEXT in data["markdown"] and "只出现在另一场" not in data["markdown"], data
            await pg.get_by_role("tab",name="文字记录").click()
            await expect(pg.get_by_text(TEXT,exact=False).first).to_be_visible()
            assert "合成试跑转写" not in await pg.locator('body').inner_text()
            assert "只出现在另一场" not in await pg.locator('body').inner_text()
            no=await c.request.get(purl+"/api/public/minutes/synthetic-token-invalid")
            assert no.status==404,no.status
            assert TEXT not in (await no.text())
            print("real signed read-only public share unchanged; invalid token 404")
        finally: await c.close()
    try:
        with mock.patch.object(WR,"_configured_models",side_effect=lambda:models if fixtures.ready else None),mock.patch.object(WR,"_worker_command",side_effect=job_command),mock.patch.object(asyncio,"create_subprocess_exec",side_effect=spy_spawn):
            async with async_playwright() as pw:
                br=await getattr(pw,ENGINE).launch(executable_path=BROWSER,headless=True)
                try:
                    await grouped_case(br)
                    await grouped_case(br,True)
                    await grouped_case(br,True,False)
                    await unavailable(br,True,True)
                    await unavailable(br,False,False)
                    await unavailable(br,False,True)
                    await signed_share(br)
                    await exceptions(br)
                    await availability_retry(br)
                    await official_meeting_preempts(br)
                finally: await br.close()
        print("original persistent minutes verified unchanged and live runner calls:",run_stub.runner.start.call_count)
    finally:
        await asyncio.to_thread(prox.shutdown);prox.server_close(); await ar.cleanup()
if __name__ == "__main__":
    for key in list(os.environ):
        if key.startswith(("KUNYU_", "HOST_", "EVENT_", "VOICE_", "HF_")):
            del os.environ[key]
    with tempfile.TemporaryDirectory(prefix="kunyu330-independent-local-") as tmp:
        asyncio.run(main(tmp))
