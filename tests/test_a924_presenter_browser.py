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
<div id="videoFrame"><video muted autoplay id="video"></video><div id="ppt" hidden>资料</div><span id="caption">字幕的位置</span></div>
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
        self.assertIsNone(p.query_selector('.a924-programme-plane'))
        self.assertTrue(p.evaluate("ready() && copy()"))
        self.assertGreater(p.evaluate("monitor.getImageData(30,25,1,1).data[1]"),60)
        for change in ('age=null','age=6001','_remoteVideoStream=new MediaStream()',
                       "connState='disconnected'", "drivingState='idle'",
                       "document.querySelector('#video').style.visibility='hidden'",
                       "feed.getVideoTracks()[0].enabled=false"):
            p.evaluate(change)
            self.assertFalse(p.evaluate("ready() || copy()"),change)
            p.evaluate("""age=25;_remoteVideoStream=feed;connState='connected';drivingState='live';
                document.querySelector('#video').style.visibility='visible';feed.getVideoTracks()[0].enabled=true""")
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
          const y=Math.round(h*.745);
          const x0=Math.floor(w/2-400*k), x1=Math.ceil(w/2+400*k);
          const py0=Math.max(0,y-Math.round(40*k)), py1=Math.min(h,y+Math.round(40*k));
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
        stable=p.evaluate('img()')
        p.evaluate("signal('start',1,'会场发言人')");p.wait_for_timeout(210)
        self.assertEqual(stable,p.evaluate('img()'))
        p.evaluate("signal('queued',4)");p.wait_for_timeout(130);self.assertEqual(stable,p.evaluate('img()'))
        p.evaluate("signal('start',2)");p.wait_for_timeout(210)
        self.assertEqual(stable,p.evaluate('img()'));a=p.evaluate('img()')
        p.evaluate("signal('end',1)");p.wait_for_timeout(230);self.assertEqual(a,p.evaluate('img()'))
        self.assertEqual(p.locator('.a924-programme-plane').get_attribute('data-motion'),'speaking')
        p.evaluate("signal('end',2)");p.wait_for_function("document.querySelector('.a924-programme-plane').dataset.motion==='still'",timeout=8000);last=p.evaluate('img()');p.wait_for_timeout(220)
        self.assertEqual(last,p.evaluate('img()'))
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
        # Premium composition: female bow at (center+7.2%W, center-16%H), no tie below wordmark.
        female_bow = region_mean(.52, .30, .62, .38)
        female_tie = region_mean(.485, .58, .515, .66)
        female_top = region_mean(.45, .03, .55, .09)
        p.evaluate("KunyuRehearsalWings.theme({voice:'zh_xt_m_yunyang',theme:'male'})")
        p.wait_for_function("document.querySelector('#agendaProgrammeStage canvas').dataset.theme==='male'")
        self.assertEqual(canvas.get_attribute('data-voice'), 'zh_xt_m_yunyang')
        male = p.evaluate("document.querySelector('#agendaProgrammeStage canvas').toDataURL()")
        male_wing = wing_mean()
        male_bow = region_mean(.52, .30, .62, .38)
        male_tie = region_mean(.485, .58, .515, .66)
        male_top = region_mean(.45, .03, .55, .09)
        self.assertNotEqual(female, male)
        self.assertGreater(female_wing[2], female_wing[0])
        self.assertGreater(male_wing[0], male_wing[2])
        self.assertGreater(female_bow[0], 120)
        self.assertGreater(female_bow[0], female_tie[0] + 50)
        self.assertLess(male_bow[0], female_bow[0] - 40)
        self.assertGreater(male_tie[0], 120)
        self.assertGreater(male_tie[0], male_tie[2] + 30)
        self.assertGreater(male_tie[0], female_tie[0] + 50)
        self.assertGreater(female_top[2], female_top[0])
        self.assertGreater(male_top[0], male_top[2])
        # Reduced motion holds one static frame.
        still_a = p.evaluate("document.querySelector('#agendaProgrammeStage canvas').toDataURL()")
        p.wait_for_timeout(220)
        self.assertEqual(still_a, p.evaluate("document.querySelector('#agendaProgrammeStage canvas').toDataURL()"))
        self.assertEqual(canvas.get_attribute('data-motion'), 'still')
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
