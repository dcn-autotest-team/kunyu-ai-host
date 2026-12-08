"""Avatar filming help on the real management page; no service, camera, or upload."""
from html.parser import HTMLParser
from pathlib import Path
import re
import shutil
import subprocess
import unittest
from urllib.parse import urljoin

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "web" / "manage.html").read_text(encoding="utf-8")


class Elements(HTMLParser):
    def __init__(self):
        super().__init__()
        self.by_id = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "id" in attrs:
            self.by_id.setdefault(attrs["id"], []).append((tag, attrs))


class CaptureGuideTests(unittest.TestCase):
    def test_both_real_entry_points_and_one_shared_guide(self):
        page = Elements()
        page.feed(HTML)
        for key in ("avatarGuideButton", "avatarGuidePanel", "avatarGuideContent",
                    "avatarGuideInForm", "avatarLocalPreview", "avatarUploadRules"):
            self.assertEqual(len(page.by_id.get(key, [])), 1, key)
        button = page.by_id["avatarGuideButton"][0][1]
        self.assertEqual(button["aria-controls"], "avatarGuidePanel")
        self.assertEqual(button["aria-expanded"], "false")
        pane = HTML.split('id="pane-avatars"', 1)[1].split("</section>", 1)[0]
        self.assertIn('id="avatarGuideButton"', pane)
        form = HTML.split('<form id="createForm">', 1)[1].split("</form>", 1)[0]
        self.assertIn('id="avatarGuideInForm"', form)
        self.assertIn('aria-describedby="avatarUploadRules"', form)
        self.assertIn('name="video_file"', form)
        self.assertNotIn("autoplay", form)

    def test_clear_advice_submission_boundaries_and_manual_acceptance(self):
        template = re.search(r'<template id="avatarGuideContent">(.*?)</template>', HTML, re.S)
        self.assertIsNotNone(template, "Missing reusable shooting guide")
        text = template.group(1)
        for term in ("拍摄建议", "正对镜头", "下巴", "嘴", "一镜到底", "闭口", "上传前", "生成后", "隔离彩排"):
            self.assertIn(term, text)
        self.assertNotIn("1080", text)
        self.assertIn("100 MiB", HTML.split('id="avatarUploadRules"', 1)[1].split("</p>", 1)[0])
        self.assertIn("uploadFormData('/api/avatar', fd", HTML)
        preview = re.search(r'<video\b[^>]*\bid="avatarLocalPreview"[^>]*>', HTML)
        self.assertIsNotNone(preview, "Missing local-only original preview")
        self.assertNotRegex(preview.group(), r"\b(src|autoplay)\b")
        for attr in ("controls", "playsinline", "muted", "hidden"):
            self.assertIn(attr, preview.group())

    def test_real_illustration_is_optional_and_resolves_under_both_mounts(self):
        source = re.search(r'<template id="avatarGuideContent">(.*?)</template>', HTML, re.S)
        self.assertIsNotNone(source)
        illustration = re.search(r'<img[^>]*src="([^"]+)"[^>]*>', source.group(1))
        self.assertIsNotNone(illustration)
        src = illustration.group(1)
        self.assertIn('loading="lazy"', illustration.group(0))
        self.assertIn("非数字人输出效果", source.group(1))
        for prefix in ("/", "/kunyu/"):
            self.assertEqual(urljoin(prefix + "manage.html", src), prefix + "assets/avatar-guide-framing.webp")
        path = ROOT / "web" / src
        content = path.read_bytes()
        self.assertEqual(content[:4], b"RIFF")
        self.assertEqual(content[8:12], b"WEBP")

    def test_on_demand_film_has_no_eager_source_and_is_not_creation_input(self):
        guide = re.search(r'<template id="avatarGuideContent">(.*?)</template>', HTML, re.S).group(1)
        film = re.search(r'<video[^>]*class="avatar-guide-film"[^>]*>(.*?)</video>', guide, re.S)
        self.assertIsNotNone(film)
        self.assertNotRegex(film.group(), r'\b(src|poster|autoplay)\s*=|<source\b')
        self.assertNotIn("autoplay", film.group())
        self.assertIn('preload="none"', film.group())
        self.assertIn("无声", film.group())
        self.assertIn('type="button" aria-expanded="false">观看 15 秒示范', guide)
        self.assertEqual(HTML.count("assets/avatar-guide-demo-15s.mp4"), 1)
        for prefix in ("/", "/kunyu/"):
            self.assertEqual(urljoin(prefix + "manage.html", "assets/avatar-guide-demo-15s.mp4"),
                             prefix + "assets/avatar-guide-demo-15s.mp4")
        movie = (ROOT / "web/assets/avatar-guide-demo-15s.mp4").read_bytes()
        self.assertEqual(movie[4:8], b"ftyp")

    @unittest.skipUnless(shutil.which("node"), "Node is required to exercise the page's event handlers")
    def test_local_guide_events_without_network(self):
        result = subprocess.run(["node", "-"], input=EVENTS, cwd=ROOT, text=True,
                                capture_output=True, timeout=15, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


EVENTS = r"""
const test=require('node:test'), assert=require('node:assert/strict'), fs=require('node:fs'), vm=require('node:vm');
const html=fs.readFileSync('web/manage.html','utf8');
const start=html.indexOf('function bindAvatarCaptureGuide()'), end=html.indexOf('        bindAvatarCaptureGuide();',start);
assert.ok(start>=0 && end>start, 'Missing management-page capture guide entry point');
const source=html.slice(start,end)+'\nbindAvatarCaptureGuide();';
class El {
    constructor(){this.e={};this.attrs={};this.textContent='';this.children=[];}
    addEventListener(name,fn){(this.e[name]??=[]).push(fn);}
    emit(name,event={}){for(const fn of this.e[name]||[]) fn(event);}
    setAttribute(k,v){this.attrs[k]=v;}
    setCustomValidity(v){this.validationMessage=v;}
    removeAttribute(k){delete this[k];}
    appendChild(v){this.children.push(v);}
    get firstElementChild(){return this.children[0];}
    pause(){this.pauses=(this.pauses||0)+1;}
    load(){this.loads=(this.loads||0)+1;}
}
function boot(){
    const ids='avatarGuideContent avatarGuideButton avatarGuidePanel avatarGuideInForm createAvatarVideo avatarLocalPreview avatarPreviewHint createForm createModal'.split(' ');
    const t=Object.fromEntries(ids.map(id=>[id,new El()]));
    const doc={getElementById:id=>t[id]}, win=new El(), revoked=[], created=[];
    const url={createObjectURL:f=>{created.push(f);return 'blob:local/'+created.length}, revokeObjectURL:u=>revoked.push(u)};
    const nested=new El(); t.avatarGuideInForm.querySelector=()=>nested;
    function filmParts(target){
        const toggle=new El(),film=new El(),note=new El();film.hidden=true;note.textContent='无声示意';
        const selectors={'.avatar-guide-film-toggle':toggle,'.avatar-guide-film':film,'.avatar-guide-film-note':note};
        target.querySelector=name=>selectors[name];return {toggle,film,note};
    }
    const pageFilm=filmParts(t.avatarGuidePanel), modalFilm=filmParts(nested);
    t.avatarGuidePanel.hidden=t.avatarLocalPreview.hidden=true;
    t.avatarGuideContent.content={cloneNode:()=>new El()};
    t.avatarPreviewHint.textContent='initial';
    // No fetch/XHR/FormData in the VM: guide/preview must never submit or start a job.
    vm.runInNewContext(source,{document:doc,window:win,URL:url});
    const select=(size)=>{t.createAvatarVideo.files=size==null?[]:[{size}];t.createAvatarVideo.emit('change');};
    return {t,win,created,revoked,nested,url,select,pageFilm,modalFilm};
}
test('both guide controls lazily reveal the same content and do not duplicate on reopen',()=>{
    const {t,nested}=boot();const p=t.avatarGuidePanel,b=t.avatarGuideButton,d=t.avatarGuideInForm;
    assert.equal(p.children.length,0); b.emit('click');assert.equal(b.attrs['aria-expanded'],'true');assert.equal(p.hidden,false);
    b.emit('click');assert.equal(b.attrs['aria-expanded'],'false');b.emit('click');assert.equal(p.children.length,1);
    d.open=true;d.emit('toggle');d.open=false;d.emit('toggle');d.open=true;d.emit('toggle');assert.equal(nested.children.length,1);
});
test('tutorial is inert until clicked, does not autoplay, and closes cleanly between entrances',()=>{
    const {t,pageFilm:p,modalFilm:m,select,created}=boot(); const trigger=t.avatarGuideButton,d=t.avatarGuideInForm;
    assert.equal(p.film.src,undefined);trigger.emit('click');assert.equal(p.film.src,undefined);
    d.open=true;d.emit('toggle');assert.equal(m.film.src,undefined);
    p.toggle.emit('click');assert.equal(p.film.src,'assets/avatar-guide-demo-15s.mp4');
    assert.equal(p.film.hidden,false);assert.equal(p.toggle.attrs['aria-controls'],p.film.id);
    assert.notEqual(m.toggle.attrs['aria-controls'],p.film.id);assert.equal(p.toggle.attrs['aria-expanded'],'true');
    m.toggle.emit('click');assert.equal(p.film.src,undefined);assert.equal(p.film.hidden,true);
    assert.equal(m.film.src,'assets/avatar-guide-demo-15s.mp4');assert.equal(t.avatarLocalPreview.src,undefined);
    assert.equal(created.length,0);m.film.error={};m.film.emit('error');assert.match(m.note.textContent,/图文/);
    d.open=false;d.emit('toggle');assert.equal(m.film.src,undefined);assert.equal(m.toggle.attrs['aria-expanded'],'false');
    select(20);assert.match(t.avatarLocalPreview.src,/^blob:/);assert.equal(m.film.src,undefined);
});
test('exact per-file cap is allowed, oversize or clearing releases the previous clip',()=>{
    const {t,created,revoked,select}=boot();const v=t.avatarLocalPreview,limit=100*1024*1024;
    select(limit);assert.equal(v.hidden,false);assert.match(v.src,/^blob:/);assert.equal(created.length,1);
    select(limit+1);assert.equal(v.hidden,true);assert.equal(v.src,undefined);assert.equal(created.length,1);
    assert.match(t.avatarPreviewHint.textContent,/100 MiB/);assert.match(t.createAvatarVideo.validationMessage,/100 MiB/);assert.deepEqual(revoked,['blob:local/1']);
    select(256);assert.equal(t.createAvatarVideo.validationMessage,'');select(null);assert.deepEqual(revoked,['blob:local/1','blob:local/2']);assert.equal(v.hidden,true);
});
test('switch/reset/close/pagehide stop the preview and every object URL is revoked exactly once',()=>{
    const {t,win,revoked,select}=boot();const v=t.avatarLocalPreview;
    select(1);select(2);t.createForm.emit('reset');select(3);t.createModal.emit('hide.bs.modal');select(4);win.emit('pagehide');
    t.createModal.emit('hide.bs.modal'); assert.equal(v.pauses,4);assert.equal(v.loads,4);assert.equal(v.hidden,true);
    assert.deepEqual(revoked,['blob:local/1','blob:local/2','blob:local/3','blob:local/4']);assert.equal(t.avatarPreviewHint.textContent,'initial');
});
test('restoring a cached page keeps the chosen local clip paused and usable',()=>{
    const {t,win,revoked,select}=boot(); select(3);const v=t.avatarLocalPreview, src=v.src;
    win.emit('pagehide',{persisted:true});assert.equal(v.src,src);assert.equal(v.hidden,false);
    assert.deepEqual(revoked,[]);assert.equal(v.pauses,1);
});
test('unsupported media / browser failure is local, not a fake generation result; never autoplays',()=>{
    const {t,url,select}=boot();select(32);const v=t.avatarLocalPreview;
    v.error={};v.emit('error');assert.match(t.avatarPreviewHint.textContent,/不是生成结果/);
    t.createForm.emit('reset');v.emit('error');assert.equal(t.avatarPreviewHint.textContent,'initial');
    url.createObjectURL=()=>{throw Error('not available')};select(7);assert.match(t.avatarPreviewHint.textContent,/本机播放器/);
    assert.equal(v.hidden,true);
});
"""

if __name__ == "__main__":
    unittest.main()
