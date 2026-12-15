"""Isolated real-Chromium WAV trial browser check with synthetic audio and model stubs.

From a clean checkout with the production Python dependencies + Playwright:
  CHROMIUM_BIN=/optional/chromium python tests/verify_wav_trial_browser.py

No production addresses, recordings, downloads, model weights or audio services.
Uses actual host HTML/JS, API routing and /kunyu relay, and temporary SQLite.
Only the offline ASR/embedding and unrelated live runner are stubbed.
"""
import asyncio, contextlib, importlib.util, io, json, os, pathlib, sys, tempfile, threading, types, unittest.mock as mock, urllib.parse, wave
from aiohttp import web
from playwright.async_api import async_playwright, expect
import numpy as np
ROOT=pathlib.Path(os.environ.get("KUNYU_QA_ROOT") or pathlib.Path(__file__).resolve().parents[1]).resolve()
SRC=ROOT
CAND=ROOT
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
records=[]
class Stream:
    def accept_waveform(self, rate, pcm):
        assert rate==16000
        self.pcm=pcm
    def input_finished(self): pass
class ASR:
    def create_stream(self): return Stream()
    def decode_stream(self, s):
        records.append(len(s.pcm))
        s.result=types.SimpleNamespace(text="合成试跑转写，只保留本次实验。")
class Emb:
    def create_stream(self): return Stream()
    def is_ready(self, s): return bool(len(s.pcm))
    def compute(self, s): return np.eye(192,dtype=np.float32)[int(s.pcm.mean()<0)]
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
    fixtures=types.SimpleNamespace(ready=True,speaker=True)
    models=W.WavModels(CAND/"synthetic-asr",CAND/"synthetic-tokens",CAND/"synthetic-speaker")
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
            assert len(records)>0 and run_stub.runner.start.call_count==0
            assert lookup_markdown(meeting_id=MID)==original
            print("actual page+route", "prefix" if proxied else "root", "grouped with unknown" if speaker else "degraded transcript", response.status)
        finally: await c.close()
    async def unavailable(browser,auth=True,proxied=True):
        fixtures.ready=False;fixtures.speaker=False
        before=len(records)
        c,pg,url=await app_context(browser,auth,proxied)
        try:
            status=await open_panel(pg)
            assert status == (200 if auth else 401), status
            fh=pg.locator('#offlineWavFile')
            await expect(fh).to_be_disabled()
            await expect(pg.locator('#offlineWavNote')).to_be_visible()
            assert len(records)==before
            print("actual page+route", "missing models" if auth else "no control authorization",status)
        finally: await c.close()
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
        with mock.patch.object(WR,"_configured_models",side_effect=lambda:models if fixtures.ready else None),mock.patch.object(W,"_local_recognizer",side_effect=lambda _:ASR()),mock.patch.object(W,"_local_speaker_extractor",side_effect=lambda _:Emb() if fixtures.speaker else None):
            async with async_playwright() as pw:
                br=await pw.chromium.launch(executable_path=BROWSER,headless=True)
                try:
                    await grouped_case(br)
                    await grouped_case(br,True)
                    await grouped_case(br,True,False)
                    await unavailable(br,True,True)
                    await unavailable(br,False,False)
                    await unavailable(br,False,True)
                    await signed_share(br)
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
