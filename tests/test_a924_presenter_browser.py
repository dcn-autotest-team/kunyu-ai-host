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
        name=r.request.url[len(URL):]
        if not name: return r.fulfill(body=HTML,content_type='text/html; charset=utf-8')
        if name in ('assets/js/a924-stage-presenter.js','assets/js/a924-geometry.js'):
            return r.fulfill(path=ROOT/'web'/name,content_type='application/javascript; charset=utf-8')
        if name=='assets/kutai-logo-white.png':
            return r.fulfill(path=os.getenv('A924_FIXTURE_LOGO') or ROOT/'web'/name,content_type='image/png')
        raise AssertionError(name)
    def ready(self):
        self.pg.wait_for_function("KunyuStagePresenter.ready('a924-glide-b')",timeout=4000)
    def test_speech_material_and_return(self):
        p=self.pg;p.evaluate("apply()");self.ready();p.wait_for_function("document.querySelector('.a924-programme-plane').dataset.motion==='still'",timeout=8000);
        stable=p.evaluate('img()')
        p.evaluate("signal('start',1,'会场发言人')");p.wait_for_timeout(210)
        self.assertEqual(stable,p.evaluate('img()'))
        p.evaluate("signal('queued',4)");p.wait_for_timeout(130);self.assertEqual(stable,p.evaluate('img()'))
        p.evaluate("signal('start',2)");p.wait_for_timeout(210)
        self.assertNotEqual(stable,p.evaluate('img()'));a=p.evaluate('img()')
        p.evaluate("signal('end',1)");p.wait_for_timeout(230);self.assertNotEqual(a,p.evaluate('img()'))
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
        p.evaluate("s.graphic.program={kind:'deck',layout:'side'};apply()");self.assertIsNone(p.query_selector('.a924-programme-plane'))
        p.evaluate("s.graphic.program=null;s.program={scene:'lower_third',data:{note:'kunyu:title-card'}};apply()");self.assertIsNone(p.query_selector('.a924-programme-plane'))
        self.assertEqual(self.events,[])
