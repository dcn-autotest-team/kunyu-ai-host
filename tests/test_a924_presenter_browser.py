"""Local Chromium using actual geometry, an in-memory video track and accepted cue events.
Set KUNYU_CHROMIUM if the playwright-managed Chromium is unavailable.
"""
import base64
import os
import unittest
from pathlib import Path
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright=None

ROOT = Path(__file__).resolve().parents[1]
URL = 'https://kunyu.test/kunyu/'
HTML = """<!doctype html><meta charset="utf-8"><style>*{box-sizing:border-box}body{margin:0}#videoFrame,#bigscreen{position:relative;width:960px;height:540px}
video{width:100%;height:100%;display:block}#ppt{position:absolute;z-index:5;right:0;top:0;width:38%;height:100%;background:#ece5d1}
#caption{position:absolute;z-index:8;bottom:10px;left:20%;color:white;background:#111} [hidden]{display:none!important}</style>
<div id="videoFrame"><video muted autoplay id="video"></video><div id="videoEmpty" class="hide"></div><div id="ppt" hidden>资料</div><span id="caption">字幕的位置</span></div>
<div id="bigscreen" hidden><video muted autoplay id="bigscreenVideo"></video></div><script src="assets/js/a924-geometry.js"></script><script src="assets/js/a924-stage-presenter.js"></script>
<script>
window.s={program:{scene:'avatar_live',data:{}},graphic:{program:null},display:{presenter:'a924-glide-b'}};
window.apply=()=>KunyuStagePresenter.apply(s);
window.signal=(status,id,speaker='鲲语',text='现场主持')=>dispatchEvent(new CustomEvent('kunyu-stage-caption',{detail:{data:{status,_remote_speech_id:id},speaker,text}}));
window.img=()=>document.querySelector('.a924-programme-plane').toDataURL();
window.cap=new Set(); const c=document.createElement('canvas');c.width=640;c.height=360;const g=c.getContext('2d');
window.feed=c.captureStream(20);for(const v of document.querySelectorAll('video')){v.srcObject=feed; v.play()}
let i=0;setInterval(()=>{g.fillStyle='#196719';g.fillRect(0,0,640,360);g.fillStyle='white';g.fillText(++i,20,20)},50);
</script>"""
@unittest.skipUnless(sync_playwright,'Playwright not installed')
class LiveSurface(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.p=sync_playwright().start()
        cls.b=cls.p.chromium.launch(executable_path=os.getenv('KUNYU_CHROMIUM') or None,args=['--no-sandbox','--autoplay-policy=no-user-gesture-required'])
    @classmethod
    def tearDownClass(cls):
        cls.b.close();cls.p.stop()
    def setUp(self):
        self.pg=self.b.new_page(viewport={'width':1000,'height':600})
        self.addCleanup(self.pg.close)
        self.events=[]; self.pg.on('pageerror',lambda e:self.events.append(str(e)))
        self.pg.route(URL+'**',self.route)
        self.pg.goto(URL); self.pg.wait_for_function("document.querySelector('#video').readyState>=2")
    def route(self,r):
        name=r.request.url[len(URL):].split('?',1)[0]
        if not name: return r.fulfill(body=HTML,content_type='text/html; charset=utf-8')
        if name in ('assets/js/a924-stage-presenter.js','assets/js/a924-geometry.js'):
            return r.fulfill(path=ROOT/'web'/name,content_type='application/javascript; charset=utf-8')
        if name.startswith('assets/a924-theme/'):
            if getattr(self,'missing_theme',False) or name in getattr(self,'missing_theme_files',set()):
                return r.fulfill(status=404,body='')
            return r.fulfill(path=ROOT/'web'/name,content_type='image/png')
        if name=='assets/a924-kuntai.jpg':
            if getattr(self,'missing_art',False):return r.fulfill(status=404,body='')
            return r.fulfill(path=ROOT/'web'/name,content_type='image/jpeg')
        if name=='assets/a924-stage-poster.webp':
            if getattr(self,'missing_poster',False):return r.fulfill(status=404,body='')
            return r.fulfill(path=ROOT/'web'/name,content_type='image/webp')
        if name=='assets/kutai-logo-white.png':
            return r.fulfill(path=os.getenv('A924_FIXTURE_LOGO') or ROOT/'web'/name,content_type='image/png')
        raise AssertionError(name)
    def ready(self):
        self.pg.wait_for_function("KunyuStagePresenter.ready('a924-glide-b')",timeout=4000)
        self.pg.wait_for_selector('.a924-programme-plane[data-tai]',timeout=4000)

    def test_direct_programme_frame_confirms_and_feeds_the_director_monitor(self):
        p=self.pg
        p.evaluate("""() => {
            window._remoteVideoStream=feed;window.connState='connected';window.drivingState='live';
            window.age=25;window.stagePresentedFrameAgeMs=()=>window.age;
            window.ready=()=>KunyuStagePresenter.ready('a924-glide-b');
            window.monitor=document.createElement('canvas').getContext('2d');
            window.copy=()=>KunyuStagePresenter.copyFrame(monitor,64,36);
            apply();
        }""")
        # 默认小泰主题画布覆盖实时视频，同时确认逻辑仍消费现役视频流。
        self.assertIsNotNone(p.query_selector('.a924-programme-plane'))
        self.ready()
        self.assertTrue(p.evaluate("ready() && copy()"))
        rgb=p.evaluate("Array.from(monitor.getImageData(30,25,1,1).data)")
        self.assertLess(rgb[1],60)
        for change in ('age=null','age=6001','_remoteVideoStream=new MediaStream()',
                       "connState='disconnected'", "drivingState='idle'",
                       "document.querySelector('#video').style.visibility='hidden'"):
            p.evaluate(change)
            self.assertFalse(p.evaluate("ready() || copy()"),change)
            p.evaluate("""age=25;_remoteVideoStream=feed;connState='connected';drivingState='live';
                document.querySelector('#video').style.visibility='visible'""")
        p.evaluate("feed.getVideoTracks()[0].enabled=false")
        self.assertFalse(p.evaluate("ready() || copy()"))
        p.evaluate("feed.getVideoTracks()[0].enabled=true")
        p.evaluate("document.querySelector('#video').pause()")
        self.assertFalse(p.evaluate("ready() || copy()"))
        self.assertFalse(self.events)

    def test_halo_envelope_settles_on_elapsed_time(self):
        p=self.pg
        for n in (13,32,132):
            value=p.evaluate('''n=>{
                const step=KunyuA924Geometry.motion();
                const start=step('reply',1,.13);
                let shot;
                for(let i=0;i<n;i++)shot=step('listen',0,1.0/n);
                return [start.level>.7,shot.kind,shot.moving,shot.level];
            }''',n)
            self.assertEqual(value,[True,'still',False,0])
        self.assertFalse(self.events)

    def test_brand_load_failure_keeps_the_selected_static_poster(self):
        self.missing_art=self.missing_theme=True
        p=self.pg;p.emulate_media(reduced_motion='reduce')
        with p.expect_response("**/a924-kuntai.jpg*") as image:
            p.evaluate("apply()")
        self.assertEqual(image.value.status,404)
        self.ready()
        self.assertTrue(p.locator('canvas[data-tai][data-still-fallback]').is_visible())
        self.assertTrue(p.evaluate("img().length>3000"))
        self.assertFalse(self.events)

    def test_both_art_assets_missing_do_not_mask_the_video_or_ack(self):
        self.missing_art=self.missing_poster=self.missing_theme=True
        p=self.pg
        with p.expect_response("**/a924-stage-poster.webp*") as image:
            p.evaluate("apply()")
        self.assertEqual(image.value.status,404)
        self.assertFalse(p.evaluate("KunyuStagePresenter.ready('a924-glide-b')"))
        self.assertFalse(p.locator('.a924-programme-plane').is_visible())
        self.assertTrue(p.evaluate("document.querySelector('#video').srcObject===feed"))
        self.assertFalse(self.events)

    def test_rehearsal_voice_energy_comes_from_the_existing_clip(self):
        # The Firefox/Safari path gets the already-delivered PCM, no external
        # audio service, separate media stream, decoder, microphone or replay.
        import io, math, wave
        from array import array
        buf=io.BytesIO()
        with wave.open(buf,'wb') as wav:
            wav.setparams((1,2,16000,0,'NONE','not compressed'))
            wav.writeframes(array('h',(int(16000*math.sin(i*.17)) for i in range(16000*8))).tobytes())
        p=self.pg
        html='''<!DOCTYPE html><meta charset="utf-8">
            <button>开始彩排</button><audio></audio>
            <div id="agendaProgrammeStage" style="position:relative;width:960px;height:540px"></div>
            <script src="assets/js/a924-geometry.js"></script>
            <script data-rehearsal-preview src="assets/js/a924-stage-presenter.js"></script>
            <script>
              window.MediaStreamTrackProcessor=undefined;
              window.extras=0;window.playStarts=0;
              window.AudioContext=class{constructor(){extras++;throw Error('audio graph')}};
              navigator.mediaDevices.getUserMedia=()=>{extras++;throw Error('microphone')};
              window.a=document.querySelector('audio');
              a.captureStream=()=>{extras++;throw Error('extra feed')};
              const clip=new Blob([Uint8Array.from(atob('CLIP'),c=>c.charCodeAt(0))],{type:'audio/wav'});
              a.src=URL.createObjectURL(clip);a.loop=true;
              a.onplaying=()=>{playStarts++;KunyuRehearsalWings.phase('reply',a,clip)};
              a.onpause=()=>KunyuRehearsalWings.phase('idle');
              document.querySelector('button').onclick=()=>{a.volume=.06;a.play()};
              KunyuRehearsalWings.show(true);
              const wavePeak=c=>{
          const w=c.width,h=c.height,k=Math.min(w/1920,h/1080);
          const y=Math.round(h*(746/1080));
          const x0=Math.floor(w/2-400*k), x1=Math.ceil(w/2+400*k);
          const py0=Math.max(0,y-Math.round(22*k)), py1=Math.min(h,y+Math.round(22*k));
          const px=c.getContext('2d').getImageData(x0,py0,x1-x0,Math.max(1,py1-py0)).data;
          let peak=0;
          for(let i=0;i<px.length;i+=4)peak=Math.max(peak,px[i+1]);
          return peak;
        };
              window.light=()=>wavePeak(document.querySelector('canvas'));
            </script>'''.replace('CLIP',base64.b64encode(buf.getvalue()).decode('ascii'))
        p.route(URL+'rehearse',lambda r:r.fulfill(body=html,content_type='text/html; charset=utf-8'))
        p.goto(URL+'rehearse')
        p.wait_for_selector('canvas[data-tai][data-motion=still]')
        p.wait_for_function("document.querySelector('canvas').dataset.layer==='assets'")
        quiet=p.evaluate('window.light()')
        self.assertGreater(quiet,30)
        self.assertLess(quiet,140)
        p.get_by_role('button',name='开始彩排').click()
        p.wait_for_function('a.currentTime>.4 && window.light()>=85',timeout=5000)
        low=p.evaluate('window.light()')
        p.evaluate('a.volume=1')
        p.wait_for_function('window.light()>180',timeout=4000)
        self.assertGreater(p.evaluate('window.light()'),low+30)
        p.evaluate('a.muted=true')
        p.wait_for_function('window.light()<140',timeout=3000)
        p.evaluate('a.muted=false')
        p.wait_for_function('window.light()>180',timeout=3000)
        p.emulate_media(reduced_motion='reduce')
        p.wait_for_selector('canvas[data-motion=still]')
        self.assertLess(p.evaluate('window.light()'),140)
        p.emulate_media(reduced_motion='no-preference')
        p.wait_for_function('window.light()>180',timeout=3000)
        p.evaluate('a.pause()')
        p.wait_for_selector('canvas[data-motion=still]')
        self.assertLess(p.evaluate('window.light()'),140)
        self.assertEqual(p.evaluate('[playStarts,extras]'),[1,0])
        self.assertFalse(self.events)

    def test_speech_material_and_return(self):
        p=self.pg;p.evaluate("apply()");self.ready();p.wait_for_function("document.querySelector('.a924-programme-plane').dataset.motion==='still'",timeout=8000);
        motion=lambda: p.locator('.a924-programme-plane').get_attribute('data-motion')
        p.evaluate("signal('start',1,'会场发言人')");p.wait_for_timeout(210)
        self.assertEqual(motion(),'still')
        p.evaluate("signal('queued',4)");p.wait_for_timeout(130);self.assertEqual(motion(),'still')
        p.evaluate("signal('start',2)");p.wait_for_timeout(210)
        self.assertEqual(motion(),'speaking')
        p.evaluate("signal('end',1)");p.wait_for_timeout(230);self.assertEqual(motion(),'speaking')
        p.evaluate("signal('end',2)");p.wait_for_function("document.querySelector('.a924-programme-plane').dataset.motion==='still'",timeout=8000)
        p.wait_for_timeout(220);self.assertEqual(motion(),'still')
        p.evaluate("document.querySelector('#video').style.width='62%';document.querySelector('#ppt').hidden=false;s.graphic.program={kind:'material',layout:'side'};apply()")
        self.ready();self.assertAlmostEqual(p.locator('.a924-programme-plane').bounding_box()['width'],595.2,delta=1)
        self.assertTrue(p.evaluate("document.elementFromPoint(860,160).id==='ppt'"))
        self.assertTrue(p.evaluate("!!document.querySelector('#caption').getClientRects().length"))
        p.evaluate("s.program.scene='holding';apply()");self.assertIsNone(p.query_selector('.a924-programme-plane'))
        p.evaluate("s.program.scene='avatar_live';apply()");self.ready()
        p.evaluate("s.display.presenter='native';apply()");self.assertTrue(p.evaluate("KunyuStagePresenter.ready('native')&&document.querySelector('#video').srcObject===feed"))
        self.assertEqual(self.events,[])
    def test_track_end_and_replacement_never_publish_an_old_speaking_frame(self):
        p=self.pg
        p.evaluate("apply()")
        self.ready()
        p.evaluate("signal('start',77)")
        p.wait_for_function("document.querySelector('.a924-programme-plane').dataset.motion==='speaking'")
        p.evaluate("document.querySelector('#bigscreen').hidden=false")
        self.ready()
        p.wait_for_function("document.querySelector('#bigscreenVideo + canvas')?.dataset.motion==='speaking'")
        p.evaluate('window.nextFeed=feed.clone();feed.getVideoTracks()[0].stop()')
        self.assertFalse(p.evaluate("KunyuStagePresenter.ready('a924-glide-b')"))
        self.assertFalse(p.evaluate("KunyuStagePresenter.copyFrame(document.createElement('canvas').getContext('2d'),32,24)"))
        p.wait_for_function("!document.querySelector('.a924-programme-plane')",timeout=3000)
        p.evaluate("async()=>{for(const v of document.querySelectorAll('video')){v.srcObject=nextFeed;await v.play()}}")
        self.ready()
        self.assertEqual(p.locator('.a924-programme-plane').get_attribute('data-motion'),'still')
        self.assertEqual(self.events,[])
    def test_reconnect_never_exposes_the_raw_host_before_xiaotai_is_painted(self):
        p=self.pg
        p.evaluate("apply()")
        self.ready()
        # A reconnect drops the old receiver and hides the standby cover as soon
        # as the new stream presents a frame. Freeze animation frames to model the
        # gap before the next rAF: the opaque Xiaotai plane must already be drawn.
        p.evaluate("window.requestAnimationFrame=()=>0")
        p.evaluate("""() => {
            window.nextFeed=feed.clone();feed.getVideoTracks()[0].stop();
            document.getElementById('videoEmpty').classList.remove('hide');
            const v=document.getElementById('video');
            v.srcObject=null;v.dispatchEvent(new Event('emptied'));
        }""")
        p.wait_for_function("!document.querySelector('.a924-programme-plane')",timeout=3000,polling=50)
        p.evaluate("""async () => {
            const v=document.getElementById('video');
            v.srcObject=nextFeed;
            await v.play();
            await new Promise(r=>setTimeout(r,30));
        }""")
        self.assertIsNone(p.query_selector('.a924-programme-plane'))
        p.evaluate("document.getElementById('videoEmpty').classList.add('hide')")
        p.wait_for_function("!!document.querySelector('.a924-programme-plane')",timeout=3000,polling=50)
        state=p.evaluate("""() => {
            const c=document.querySelector('.a924-programme-plane');
            return {painted:c.hasAttribute('data-tai'),
                    visibility:getComputedStyle(c).visibility,
                    ready:KunyuStagePresenter.ready('a924-glide-b')};
        }""")
        self.assertEqual(state,{'painted':True,'visibility':'visible','ready':True})
        self.assertFalse(self.events)

    def test_video_fade_in_never_exposes_the_raw_host_under_xiaotai(self):
        p=self.pg
        p.evaluate("""() => {
            const st=document.createElement('style');
            st.textContent='#video{transition:opacity .5s ease}';
            document.head.appendChild(st);
            const v=document.getElementById('video');
            v.style.transition='none';v.style.opacity='0';
            getComputedStyle(v).opacity;
        }""")
        p.wait_for_timeout(20)
        p.evaluate("""() => {
            const v=document.getElementById('video');
            document.getElementById('videoFrame').classList.add('is-live');
            v.style.transition='';v.style.opacity='';
        }""")
        p.wait_for_timeout(60)
        self.assertLess(p.evaluate("+getComputedStyle(document.getElementById('video')).opacity"), .9)
        p.evaluate("apply()")
        p.wait_for_function("document.querySelector('.a924-programme-plane')?.hasAttribute('data-tai')",timeout=250)
        self.assertEqual(p.evaluate("getComputedStyle(document.querySelector('.a924-programme-plane')).visibility"),'visible')
        self.assertFalse(self.events)

    def test_cover_fullscreen_reduced_motion_and_poster(self):
        p=self.pg;p.emulate_media(reduced_motion='reduce');p.evaluate("apply()");self.ready();still=p.evaluate('img()')
        p.evaluate("signal('start',0)");p.wait_for_timeout(250);self.assertEqual(still,p.evaluate('img()'))
        if os.getenv('A924_SAVE_POSTER'):
            from PIL import Image
            from io import BytesIO
            poster=Image.open(BytesIO(base64.b64decode(still.split(',')[1])));poster.thumbnail((640,360));poster.save(os.environ['A924_SAVE_POSTER'],quality=91)
        p.evaluate("document.querySelector('#bigscreen').hidden=false");self.ready()
        self.assertTrue(p.evaluate("document.querySelector('.a924-programme-plane').parentElement.id==='bigscreen'"))
        p.evaluate("s.program.scene='blackout';apply()")
        self.assertIsNone(p.query_selector('.a924-programme-plane'))
        self.assertFalse(p.evaluate("KunyuStagePresenter.ready('a924-glide-b')"))
        p.evaluate("s.program.scene='avatar_live';apply()");self.ready()
        p.evaluate("s.graphic.program={kind:'material',layout:'full'};apply()")
        self.assertIsNone(p.query_selector('.a924-programme-plane'))
        p.evaluate("s.graphic.program=null;apply()");self.ready()
        p.evaluate("s.graphic.program={kind:'deck',layout:'side'};apply()");self.assertIsNone(p.query_selector('.a924-programme-plane'))
        p.evaluate("s.graphic.program=null;s.program={scene:'lower_third',data:{note:'kunyu:title-card'}};apply()");self.assertIsNone(p.query_selector('.a924-programme-plane'))
        self.assertEqual(self.events,[])
    def test_voice_theme_preview_switches_between_female_bow_and_male_gold_tie(self):
        p = self.pg
        html = '''<!DOCTYPE html><meta charset="utf-8"><style>
          body{margin:0}#agendaProgrammeStage{position:relative;width:960px;height:540px}
        </style><div id="agendaProgrammeStage"></div>
        <script src="assets/js/a924-geometry.js"></script>
        <script data-rehearsal-preview src="assets/js/a924-stage-presenter.js"></script>'''
        p.route(URL + 'theme', lambda r: r.fulfill(body=html, content_type='text/html; charset=utf-8'))
        p.goto(URL + 'theme')
        p.emulate_media(reduced_motion='reduce')
        p.evaluate("KunyuRehearsalWings.theme({voice:'zh_xt_f_doubao',theme:'female'});"
                   "KunyuRehearsalWings.show(true)")
        p.wait_for_selector('#agendaProgrammeStage canvas[data-tai]', timeout=4000)
        p.wait_for_function("document.querySelector('#agendaProgrammeStage canvas').dataset.theme==='female'")
        p.wait_for_function("document.querySelector('#agendaProgrammeStage canvas').dataset.layer==='assets'")
        canvas = p.locator('#agendaProgrammeStage canvas')
        self.assertEqual(canvas.get_attribute('data-voice'), 'zh_xt_f_doubao')
        female = p.evaluate("document.querySelector('#agendaProgrammeStage canvas').toDataURL()")

        def wing_mean():
            return p.evaluate("""() => {
              const c=document.querySelector('#agendaProgrammeStage canvas'),x=c.getContext('2d');
              const d=x.getImageData(Math.floor(c.width*.18),Math.floor(c.height*.39),
                                     Math.floor(c.width*.16),Math.floor(c.height*.11)).data;
              let r=0,g=0,b=0,n=0; for(let i=0;i<d.length;i+=4){r+=d[i];g+=d[i+1];b+=d[i+2];n++}
              return [r/n,g/n,b/n];
            }""")

        def region_mean(x0, y0, x1, y1):
            return p.evaluate("""([x0,y0,x1,y1]) => {
              const c=document.querySelector('#agendaProgrammeStage canvas'),x=c.getContext('2d');
              const d=x.getImageData(Math.floor(c.width*x0),Math.floor(c.height*y0),
                                     Math.max(1,Math.floor(c.width*(x1-x0))),
                                     Math.max(1,Math.floor(c.height*(y1-y0)))).data;
              let r=0,g=0,b=0,n=0; for(let i=0;i<d.length;i+=4){r+=d[i];g+=d[i+1];b+=d[i+2];n++}
              return [r/n,g/n,b/n];
            }""", [x0, y0, x1, y1])

        female_wing = wing_mean()
        # Restrained composition: female bow centred directly above the wordmark.
        female_center = region_mean(.46, .40, .54, .49)
        female_top = region_mean(.45, .03, .55, .09)
        female_corner = region_mean(.55, .30, .60, .36)
        p.evaluate("KunyuRehearsalWings.theme({voice:'zh_xt_m_yunyang',theme:'male'})")
        p.wait_for_function("document.querySelector('#agendaProgrammeStage canvas').dataset.theme==='male'")
        self.assertEqual(canvas.get_attribute('data-voice'), 'zh_xt_m_yunyang')
        male = p.evaluate("document.querySelector('#agendaProgrammeStage canvas').toDataURL()")
        male_wing = wing_mean()
        male_center = region_mean(.46, .575, .54, .65)
        male_top = region_mean(.45, .03, .55, .09)
        male_corner = region_mean(.55, .30, .60, .36)
        self.assertNotEqual(female, male)
        # Soft pearl wings keep only a faint cool/warm tint, never harsh saturation.
        self.assertGreater(female_wing[2], female_wing[0])
        self.assertGreater(male_wing[0], male_wing[2])
        self.assertLess(max(female_wing), 120)
        self.assertLess(max(male_wing), 120)
        # Female bow is cool pearl above the mark; male tie is champagne gold below it.
        self.assertGreater(female_center[2], female_center[0])
        self.assertGreater(male_center[0], male_center[2] + 5)
        self.assertGreater(female_center[0], male_center[0] + 25)
        self.assertLess(female_corner[0], 30)
        self.assertLess(male_corner[0], 30)
        # Near-black background, not a saturated tinted wash.
        self.assertLess(female_top[0], 26)
        self.assertLess(male_top[0], 26)
        # Reduced motion holds one static frame.
        still_a = p.evaluate("document.querySelector('#agendaProgrammeStage canvas').toDataURL()")
        p.wait_for_timeout(220)
        self.assertEqual(still_a, p.evaluate("document.querySelector('#agendaProgrammeStage canvas').toDataURL()"))
        self.assertEqual(canvas.get_attribute('data-motion'), 'still')
        self.assertFalse(self.events)

    def test_wing_packets_follow_alpha_and_effects_stay_restrained(self):
        p = self.pg
        result = p.evaluate("""async () => {
          const load = src => new Promise((ok, fail) => {
            const img = new Image(); img.onload = () => ok(img); img.onerror = fail;
            img.src = src + '?asset_theme=20261222&motion_fx=20261222';
          });
          const [fw, fb, mw, mt, wm] = await Promise.all([
            load('assets/a924-theme/female-wings.png'), load('assets/a924-theme/female-bow.png'),
            load('assets/a924-theme/male-wings.png'), load('assets/a924-theme/male-tie.png'),
            load('assets/a924-theme/kuntai-wordmark.png')]);
          const G = KunyuA924Geometry;
          const assets = {'female-wings': fw, 'female-bow': fb, 'male-wings': mw, 'male-tie': mt, wordmark: wm};
          const geoF = G.wingGeometry(fw), geoM = G.wingGeometry(mw);
          const alphaSampler = img => {
            const cv = document.createElement('canvas'); cv.width = img.naturalWidth; cv.height = img.naturalHeight;
            const x = cv.getContext('2d'); x.drawImage(img, 0, 0);
            return (px, py) => x.getImageData(Math.min(cv.width - 1, Math.round(px * cv.width)),
              Math.min(cv.height - 1, Math.round(py * cv.height)), 1, 1).data[3];
          };
          const aF = alphaSampler(fw), aM = alphaSampler(mw);
          const alphaHits = (geo, sample) => [0.2, 0.4, 0.6, 0.8, 1].map(u => {
            const pt = G.sampleCurve(geo.centerline, u); return sample(pt[0], pt[1]);
          });
          const mk = () => { const c = document.createElement('canvas'); c.width = 960; c.height = 540; return [c, c.getContext('2d')]; };
          const frame = (o = {}) => { const [c, x] = mk(); const ok = G.draw(x, null,
            Object.assign({width: 960, height: 540, theme: 'female', assets, rms: .5, time: 1.6}, o));
            return [c, x, ok]; };
          const [fa, xa] = frame({time: 1.6}); const [fbt] = frame({time: 3.6});
          const [s1, sx1] = frame({time: 1.6, reducedMotion: true}); const [s2] = frame({time: 3.6, reducedMotion: true});
          const mean = (ctx, x0, y0, x1, y1) => {
            const d = ctx.getImageData(Math.floor(x0 * 960), Math.floor(y0 * 540),
              Math.max(1, Math.floor((x1 - x0) * 960)), Math.max(1, Math.floor((y1 - y0) * 540))).data;
            let s = 0; for (let i = 0; i < d.length; i += 4) s += d[i] + d[i+1] + d[i+2];
            return s / (d.length / 4 * 3);
          };
          const sy = G.spectrumY('female', fb);
          const [q, qx] = frame({time: 2.0, rms: 0}); const [l, lx] = frame({time: 2.0, rms: 1});
          const specBand = ctx => mean(ctx, .42, (sy - 12) / 1080, .58, (sy + 12) / 1080);
          const [r1, rx1] = frame({time: 1.8, rms: .2});
          const [r0, rx0] = frame({time: 1.8, rms: .2, reducedMotion: true});
          const barsQ = G.spectrumBars(2.0, 0, false), barsL = G.spectrumBars(2.0, 1, false);
          const bandsInput = [.95, .85, .65, .45, .30, .18, .08];
          const barsB = G.spectrumBars(2.0, .8, false, bandsInput);
          const barsB2 = G.spectrumBars(2.0, .8, false, [.15, .12, .10, .08, .06, .05, .04]);
          const liveFrame = frame({time: 2.0, rms: .8, bands: bandsInput});
          const bandsTest = {
            center: barsB[20].h, lowCenter: barsB2[20].h,
            first: barsB[0].h, last: barsB[barsB.length - 1].h,
            liveOk: !!liveFrame[2]
          };
          const bars = {
            n: barsL.length,
            minH: Math.min(...barsL.map(b => b.h)), maxH: Math.max(...barsL.map(b => b.h)),
            minOp: Math.min(...barsL.map(b => b.opacity)), maxOp: Math.max(...barsL.map(b => b.opacity)),
            sumQuiet: barsQ.reduce((s, b) => s + b.h, 0), sumLoud: barsL.reduce((s, b) => s + b.h, 0),
            span: barsL[barsL.length - 1].x - barsL[0].x
          };
          return {
            curve: [geoF.L.centerline.length, geoF.L.edge.length, geoM.R.centerline.length, geoM.R.edge.length],
            monotonic: geoF.L.centerline[0][0] > geoF.L.centerline[63][0] && geoF.R.centerline[0][0] < geoF.R.centerline[63][0],
            alphaHitsF: alphaHits(geoF.L, aF), alphaHitsM: alphaHits(geoM.R, aM),
            sampleEnds: [G.sampleCurve(geoF.L.centerline, 0), G.sampleCurve(geoF.L.centerline, 1)],
            firstLast: [geoF.L.centerline[0], geoF.L.centerline[63]],
            layoutF: G.accessoryLayout('female', fb), layoutM: G.accessoryLayout('male', mt), sy,
            animDiff: fa.toDataURL() !== fbt.toDataURL(), stillSame: s1.toDataURL() === s2.toDataURL(),
            spectrumQuiet: specBand(qx), spectrumLoud: specBand(lx), bars, bandsTest,
            ringBand: mean(rx1, .45, .67, .55, .70), ringStillBand: mean(rx0, .45, .67, .55, .70),
            ok: [xa, sx1]
          };
        }""")
        self.assertEqual(result['curve'], [64, 64, 64, 64])
        self.assertTrue(result['monotonic'])
        self.assertTrue(all(a >= 32 for a in result['alphaHitsF']), result['alphaHitsF'])
        self.assertTrue(all(a >= 32 for a in result['alphaHitsM']), result['alphaHitsM'])
        for i in (0, 1):
            self.assertAlmostEqual(result['sampleEnds'][i][0], result['firstLast'][i][0], places=6)
            self.assertAlmostEqual(result['sampleEnds'][i][1], result['firstLast'][i][1], places=6)
        lf, lm = result['layoutF'], result['layoutM']
        # Female bow centred above the mark (~76px high); male tie below (~186px high).
        self.assertEqual(lf['cx'], 960)
        self.assertEqual(lm['cx'], 960)
        self.assertGreaterEqual(lf['h'], 70)
        self.assertLessEqual(lf['h'], 80)
        self.assertLessEqual(lf['w'], 1920 * .15)
        self.assertLess(lf['top'], 460)
        self.assertLess(lf['top'] + lf['h'], 540)
        self.assertGreaterEqual(lm['h'], 175)
        self.assertLessEqual(lm['h'], 195)
        self.assertLessEqual(lm['w'], 1920 * .04)
        self.assertGreater(lm['top'], 542)
        # Spectrum sits below the accessory, clear of wordmark/wings/bow/tie.
        self.assertTrue(result['animDiff'])
        self.assertTrue(result['stillSame'])
        # Spectrum row: 41 rounded bars, 5px wide, ~29px max; fallback sine
        # spread keeps rms visible when no real band data is available.
        bars = result['bars']
        self.assertEqual(bars['n'], 41)
        self.assertGreaterEqual(bars['minH'], 1.5)
        self.assertGreaterEqual(bars['maxH'], 26)
        self.assertLessEqual(bars['maxH'], 32)
        self.assertGreaterEqual(bars['minOp'], .27)
        self.assertGreaterEqual(bars['maxOp'], .85)
        self.assertLessEqual(bars['maxOp'], .97)
        self.assertGreater(bars['sumLoud'], bars['sumQuiet'] * 1.3)
        self.assertAlmostEqual(bars['span'], (41-1)*12, delta=1)
        self.assertGreater(result['sy'] - bars['maxH'] / 2, lf['top'] + lf['h'] + 8)
        self.assertLess(result['sy'] + bars['maxH'] / 2, 830)
        self.assertGreater(result['spectrumLoud'], result['spectrumQuiet'] + 1)
        self.assertLess(result['spectrumLoud'] - result['spectrumQuiet'], 40)
        # Real 7-band input: centre tall, ends collapse to dots, quiet bands
        # visibly shrink the centre; the draw path accepts the bands option.
        bt = result['bandsTest']
        self.assertTrue(bt['liveOk'])
        self.assertGreater(bt['center'], 22)
        self.assertLessEqual(bt['first'], 5)
        self.assertLessEqual(bt['last'], 5)
        self.assertLess(bt['lowCenter'], bt['center'] - 4)
        # Rings are drawn but capped to a faint additive lift.
        ring = result['ringBand'] - result['ringStillBand']
        self.assertGreater(ring, 0.2)
        self.assertLess(ring, 9)
        self.assertFalse(self.events)

    def test_preview_animates_and_holds_static_reduced_motion_at_1440_and_390(self):
        p = self.pg
        for width, height in ((1440, 900), (390, 844)):
            p.set_viewport_size({'width': width, 'height': height})
            html = '''<!DOCTYPE html><meta charset="utf-8"><style>
              html,body{margin:0;background:#000}
              #agendaProgrammeStage{position:relative;width:100%;max-width:960px;aspect-ratio:16/9}
            </style><div id="agendaProgrammeStage"></div>
            <script src="assets/js/a924-geometry.js"></script>
            <script data-rehearsal-preview src="assets/js/a924-stage-presenter.js"></script>'''
            p.route(URL + 'vp-' + str(width),
                    (lambda body: lambda r: r.fulfill(body=body, content_type='text/html; charset=utf-8'))(html))
            p.goto(URL + 'vp-' + str(width))
            p.emulate_media(reduced_motion='no-preference')
            p.evaluate("KunyuRehearsalWings.theme({voice:'zh_xt_f_doubao',theme:'female'});"
                       "KunyuRehearsalWings.show(true)")
            p.wait_for_selector('#agendaProgrammeStage canvas[data-tai]', timeout=4000)
            p.wait_for_function("document.querySelector('#agendaProgrammeStage canvas').dataset.layer==='assets'")
            a = p.evaluate("document.querySelector('#agendaProgrammeStage canvas').toDataURL()")
            p.wait_for_timeout(200)
            b = p.evaluate("document.querySelector('#agendaProgrammeStage canvas').toDataURL()")
            # 2026-12-26 空闲 rAF 收口后，无播放/无语音能量的预览保持静止，不再空转呼吸动画。
            self.assertEqual(a, b, 'idle preview should stay static at %d' % width)
            p.evaluate("KunyuRehearsalWings.theme({voice:'zh_xt_m_yunyang',theme:'male'})")
            p.wait_for_function("document.querySelector('#agendaProgrammeStage canvas').dataset.theme==='male'")
            male = p.evaluate("document.querySelector('#agendaProgrammeStage canvas').toDataURL()")
            self.assertNotEqual(a, male)
            box = p.locator('#agendaProgrammeStage canvas').bounding_box()
            self.assertGreater(box['width'], 0)
            self.assertLessEqual(box['width'], 961)
            p.emulate_media(reduced_motion='reduce')
            p.wait_for_timeout(160)
            p.wait_for_selector('#agendaProgrammeStage canvas[data-motion=still]', timeout=4000)
            s1 = p.evaluate("document.querySelector('#agendaProgrammeStage canvas').toDataURL()")
            p.wait_for_timeout(250)
            self.assertEqual(s1, p.evaluate("document.querySelector('#agendaProgrammeStage canvas').toDataURL()"),
                             'reduced motion must hold one static frame at %d' % width)
            p.emulate_media(reduced_motion='no-preference')
            p.wait_for_timeout(250)
            self.assertNotEqual(s1, p.evaluate("document.querySelector('#agendaProgrammeStage canvas').toDataURL()"),
                              'motion preference restored should resume animation')
            p.evaluate("KunyuRehearsalWings.show(false)")
        self.assertFalse(self.events)
    def _preview(self, path, theme='female', voice='zh_xt_f_doubao'):
        p = self.pg
        html = '''<!DOCTYPE html><meta charset="utf-8"><style>
          body{margin:0}#agendaProgrammeStage{position:relative;width:960px;height:540px}
        </style><div id="agendaProgrammeStage"></div>
        <script src="assets/js/a924-geometry.js"></script>
        <script data-rehearsal-preview src="assets/js/a924-stage-presenter.js"></script>'''
        p.route(URL + path, lambda r: r.fulfill(body=html, content_type='text/html; charset=utf-8'))
        p.goto(URL + path)
        p.emulate_media(reduced_motion='reduce')
        p.evaluate("([theme,voice]) => {KunyuRehearsalWings.theme({voice,theme});KunyuRehearsalWings.show(true)}",
                   [theme, voice])
        return p

    def test_theme_asset_failure_falls_back_to_vector_art(self):
        self.missing_theme = True
        p = self._preview('fallback-theme')
        p.wait_for_selector('#agendaProgrammeStage canvas[data-tai]', timeout=5000)
        p.wait_for_function("document.querySelector('#agendaProgrammeStage canvas').dataset.layer==='vector'")
        canvas = p.locator('#agendaProgrammeStage canvas')
        self.assertIsNone(canvas.get_attribute('data-still-fallback'))
        self.assertGreater(p.evaluate("document.querySelector('#agendaProgrammeStage canvas').toDataURL().length"), 3000)
        self.assertFalse(self.events)

    def test_missing_main_art_still_uses_premium_theme_assets(self):
        self.missing_art = True
        p = self._preview('assets-only')
        p.wait_for_selector('#agendaProgrammeStage canvas[data-tai]', timeout=5000)
        p.wait_for_function("document.querySelector('#agendaProgrammeStage canvas').dataset.layer==='assets'")
        self.assertTrue(p.evaluate("document.querySelector('#agendaProgrammeStage canvas').dataset.theme==='female'"))
        self.assertFalse(self.events)

    def test_geometry_asset_layer_requires_theme_wings_and_accessory(self):
        p = self.pg
        result = p.evaluate("""async () => {
          const load = src => new Promise((ok, fail) => {
            const img = new Image(); img.onload = () => ok(img); img.onerror = fail;
            img.src = src + '?asset_theme=20261222';
          });
          const [fw, fb, mw, mt, wm] = await Promise.all([
            load('assets/a924-theme/female-wings.png'), load('assets/a924-theme/female-bow.png'),
            load('assets/a924-theme/male-wings.png'), load('assets/a924-theme/male-tie.png'),
            load('assets/a924-theme/kuntai-wordmark.png')]);
          const c = document.createElement('canvas'); c.width = 640; c.height = 360;
          const x = c.getContext('2d');
          const assets = {'female-wings': fw, 'female-bow': fb, 'male-wings': mw, 'male-tie': mt, wordmark: wm};
          const okFemale = KunyuA924Geometry.draw(x, null, {width: 640, height: 360, theme: 'female', reducedMotion: true, assets});
          const female = c.toDataURL();
          const okMale = KunyuA924Geometry.draw(x, null, {width: 640, height: 360, theme: 'male', reducedMotion: true, assets});
          const male = c.toDataURL();
          return {okFemale, okMale, different: female !== male,
            fallback: KunyuA924Geometry.draw(x, null, {width: 640, height: 360, theme: 'female', reducedMotion: true,
              assets: {'female-wings': fw, wordmark: wm}})};
        }""")
        self.assertTrue(result['okFemale'])
        self.assertTrue(result['okMale'])
        self.assertTrue(result['different'])
        self.assertFalse(result['fallback'])
        self.assertFalse(self.events)

    def test_stage_canvas_renders_at_device_resolution_up_to_2560x1440(self):
        # 大屏/高分屏：画布按物理像素渲染（上限 2560×1440），避免 1080p 画布被放大发虚。
        ctx = self.b.new_context(viewport={'width': 2100, 'height': 900}, device_scale_factor=1.25)
        self.addCleanup(ctx.close)
        pg = ctx.new_page()
        events = []
        pg.on('pageerror', lambda e: events.append(str(e)))
        pg.route(URL + '**', self.route)
        pg.goto(URL)
        pg.wait_for_function("document.querySelector('#video').readyState>=2")
        pg.add_style_tag(content="#videoFrame{width:2048px!important;height:695px!important}")
        pg.evaluate("apply()")
        pg.wait_for_function("document.querySelector('.a924-programme-plane')?.width===2560")
        self.assertEqual(pg.evaluate("(()=>{const c=document.querySelector('.a924-programme-plane');return [c.width,c.height]})()"),
                         [2560, 869])
        pg.add_style_tag(content="#videoFrame{width:3840px!important;height:2160px!important}")
        pg.wait_for_function("document.querySelector('.a924-programme-plane')?.width===2560&&document.querySelector('.a924-programme-plane')?.height===1440")
        self.assertEqual(pg.evaluate("(()=>{const c=document.querySelector('.a924-programme-plane');return [c.width,c.height]})()"),
                         [2560, 1440])
        self.assertFalse(events)
