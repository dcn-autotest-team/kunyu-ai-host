"""Regression checks on the actual inline voice A/B script. No network or audio device.

Run from the repo: python tests/test_voice_ab_playback.py -v
The subprocess uses Node's built-in test runner, not npm or a DOM dependency.
"""
from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]

CASES = r"""
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const html = fs.readFileSync('web/voice_ab.html', 'utf8');
const script = [...html.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script>/gi)].at(-1)[1];
const tick = () => new Promise(resolve => setImmediate(resolve));

class Element {
    constructor() {
        this.listeners = {}; this.textContent = ''; this.value = '';
        this.dataset = {}; this.disabled = false;
        this.classList = {toggle() {}};
    }
    addEventListener(name, cb) { (this.listeners[name] ||= []).push(cb); }
    setAttribute() {}
    emit(name) {
        this['on' + name]?.({target: this});
        for (const cb of this.listeners[name] || []) cb({target: this});
    }
}
class Media extends Element {
    constructor() { super(); this.paused = true; this.ended = false; this.hits = 0; this.currentTime = 0; }
    play() {
        this.hits++; this.paused = false; this.ended = false;
        if (this.nextPromise) return this.nextPromise;
        this.emit('play'); return Promise.resolve();
    }
    pause() { if (!this.paused) { this.paused = true; this.emit('pause'); } }
    finish() { this.paused = this.ended = true; this.emit('pause'); this.emit('ended'); }
}
async function open(files = [{A:'a.wav', B:'b.wav'}, {A:'c.wav', B:'d.wav'}]) {
    const elements = {}, names = [], win = new Element();
    const get = id => elements[id] || null;
    for (const id of ['meta','rows','toggleNames','generateStatus','voiceA','voiceB','generateBtn']) elements[id] = new Element();
    let markup = '';
    Object.defineProperty(elements.rows, 'innerHTML', {
        get: () => markup,
        set: src => {
            markup = src;
            for (const [, tag, id] of src.matchAll(/<(\w+)\s[^>]*?\bid="([^"]+)"[^>]*>/g))
                elements[id] = tag === 'audio' ? new Media() : new Element();
            for (const [,side] of src.matchAll(/class="ab-name" data-side="([AB])"/g)) {
                const el = new Element(); el.dataset = {side}; names.push(el);
            }
        }
    });
    const data = {voices:{A:'PRIVATE_VOICE_ONE', B:'PRIVATE_VOICE_TWO'},
        sentences:files.map((f,i)=>({label:'场景'+i,text:'测试文本',files:f}))};
    const voices = ['PRIVATE_VOICE_ONE', 'PRIVATE_VOICE_TWO'];
    const document = {getElementById:get, querySelectorAll:s=>s==='.ab-name'? names : []};
    const reply = payload => ({json: async () => payload});
    const fetch = async url => reply(String(url).includes('/api/host/voices')
        ? {code: 0, data: {voices}}
        : {code: 0, data});
    const env = vm.createContext({document, window:win, fetch});
    vm.runInContext(script, env); await tick();
    return {get, win, names, pair:i=>env.playPair('s'+i), markup:()=>markup};
}
test('switching rows stops the first row; its late end cannot launch B', async()=>{
    const h=await open(); h.pair(0);
    const stale=h.get('s0A').onended;
    h.pair(1); assert.equal(h.get('s0A').paused,true);
    stale?.(); h.get('s0A').finish();
    assert.equal(h.get('s0B').hits,0); assert.equal(h.get('s1A').paused,false);
});
test('play A then B once; show real playing state and restore the button at end', async()=>{
    const h=await open(); h.pair(0); await tick();
    assert.match(h.get('s0Status').textContent,/播放 A/);
    h.get('s0A').finish(); await tick(); h.get('s0A').emit('ended');
    assert.equal(h.get('s0B').hits,1); assert.match(h.get('s0Status').textContent,/播放 B/);
    h.get('s0B').finish(); assert.match(h.get('s0Status').textContent,/完成/);
    assert.equal(h.get('s0Pair').textContent,'A → B 顺序播放');
});
test('second click cancels, and replaying old A manually does not start B', async()=>{
    const h=await open(); h.pair(0); h.pair(0); assert.equal(h.get('s0A').paused,true);
    await h.get('s0A').play(); h.get('s0A').finish(); assert.equal(h.get('s0B').hits,0);
});
test('manual audio takes ownership; pausing A cancels the chain', async()=>{
    const h=await open(); h.pair(0); await h.get('s1B').play();
    assert.equal(h.get('s0A').paused,true); h.get('s0A').finish(); assert.equal(h.get('s0B').hits,0);
    h.pair(0); assert.equal(h.get('s1B').paused,true); h.get('s0A').pause();
    await h.get('s0A').play(); h.get('s0A').finish(); assert.equal(h.get('s0B').hits,0);
});
test('ignore old play rejection; identify the current failure without revealing voice names', async()=>{
    const h=await open(); let reject;
    h.get('s0A').nextPromise=new Promise((_,r)=>{reject=r;}); h.pair(0); h.pair(1);
    reject(new Error('interrupted')); await tick(); assert.match(h.get('s1Status').textContent,/播放 A/);
    h.get('s1B').nextPromise=Promise.reject(new Error('not allowed')); h.get('s1A').finish(); await tick();
    assert.match(h.get('s1Status').textContent,/B.*未能播放/); assert.doesNotMatch(h.get('s1Status').textContent,/PRIVATE/);
    assert.equal(h.get('s1Pair').textContent,'A → B 顺序播放');
});
test('pagehide cancels active audio and prevents later progression', async()=>{
    const h=await open(); h.pair(0); h.win.emit('pagehide');
    assert.equal(h.get('s0A').paused,true); h.get('s0A').finish(); assert.equal(h.get('s0B').hits,0);
});
test('missing B: no empty URL, clear reason and no pair playback; A remains usable', async()=>{
    const h=await open([{A:'a.wav'}]);
    assert.doesNotMatch(h.markup(),/src="\/api\/tts\/ab\/"/);
    assert.match(h.markup(),/<button[^>]*\bid="s0Pair"[^>]*\bdisabled\b/);
    assert.match(h.markup(),/未提供 B 音频/); h.pair(0); assert.equal(h.get('s0A').hits,0);
    await h.get('s0A').play(); assert.equal(h.get('s0A').paused,false);
});
test('blind labels still hide names and reveal them reversibly', async()=>{
    const h=await open(); assert.ok(h.names.length); assert.ok(h.names.every(x=>!x.textContent.includes('PRIVATE')));
    h.get('toggleNames').emit('click'); assert.ok(h.names.every(x=>x.textContent.includes('PRIVATE')));
    h.get('toggleNames').emit('click'); assert.ok(h.names.every(x=>!x.textContent.includes('PRIVATE')));
});
"""


@unittest.skipUnless(shutil.which("node"), "Node is required for the browser-script playback regression")
class VoiceABPlaybackTest(unittest.TestCase):
    def test_inline_playback_scenarios(self):
        result = subprocess.run(
            ["node", "-"], input=CASES, cwd=ROOT, capture_output=True,
            encoding="utf-8", timeout=20, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
