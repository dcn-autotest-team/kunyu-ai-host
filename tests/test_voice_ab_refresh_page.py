"""#446 页面接线回归：voice_ab.html 的「生成样本」走 POST /api/tts/ab/refresh。

覆盖：同步 200 应用 manifest、202 + 1 秒轮询进度、400 code/field 中文提示且不动旧样本、
502 带 task_id 且保留旧样本、提交中重复点击不重复 POST（复用任务）、任务中换音色不打断、
401 提示填控制令牌、轮询 404 给出重生成指引。免服务、免浏览器：Node 内跑页面脚本。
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
const flush = async (turns = 12) => { for (let i = 0; i < turns; i++) await new Promise(setImmediate); };

const VOICES = ['zh_meet_m01', 'zh_meet_m02', 'zh_fleurs_f02'];
const oldManifest = () => ({
    generated_at: '2026-12-14 09:00:00',
    config: {format: 'wav', speed: 1.0, language: 'Chinese', task_type: 'Base'},
    voices: {A: 'zh_meet_m01', B: 'zh_fleurs_f02'},
    sentences: [
        {id: 's1', label: '开场', text: '旧的测试句一。', files: {A: 'old-a1.wav', B: 'old-b1.wav'}, durations: {A: 1, B: 1}},
        {id: 's2', label: '收尾', text: '旧的测试句二。', files: {A: 'old-a2.wav', B: 'old-b2.wav'}, durations: {A: 1, B: 1}},
    ],
});
const newManifest = () => ({
    generated_at: '2026-12-15 17:02:11',
    config: {format: 'wav', speed: 1.0, language: 'Chinese', task_type: 'Base'},
    voices: {A: 'zh_meet_m01', B: 'zh_fleurs_f02'},
    sentences: [
        {id: 'n1', label: '第一句', text: '新的测试句一。', files: {A: 'new-a1.wav', B: 'new-b1.wav'}, durations: {A: 1, B: 1}},
    ],
});
const completed = (taskId = 'task-1') => {
    const manifest = newManifest();
    return {
        code: 0,
        data: {task_id: taskId, status: 'completed', elapsed_ms: 2100,
            result: {voice_a: manifest.voices.A, voice_b: manifest.voices.B,
                generated_at: manifest.generated_at, manifest}},
    };
};
const running = (taskId = 'task-1') => ({code: 0, data: {task_id: taskId, status: 'running', result: null, elapsed_ms: null}});
const reply = (status, payload) => ({ok: status >= 200 && status < 300, status, json: async () => payload});

class Element {
    constructor() {
        this.listeners = {}; this.textContent = ''; this.value = '';
        this.dataset = {}; this.disabled = false; this.attrs = {};
        this.classList = {toggle() {}};
    }
    addEventListener(name, cb) { (this.listeners[name] ||= []).push(cb); }
    setAttribute(name, value) { this.attrs[name] = String(value); }
    emit(name) {
        this['on' + name]?.({target: this});
        for (const cb of this.listeners[name] || []) cb({target: this});
    }
}
class Media extends Element {
    constructor() { super(); this.paused = true; this.ended = false; this.currentTime = 0; }
    play() { this.paused = false; this.emit('play'); return Promise.resolve(); }
    pause() { if (!this.paused) { this.paused = true; this.emit('pause'); } }
}

async function open(handler) {
    const elements = {
        meta: new Element(), rows: new Element(), toggleNames: new Element(),
        generateStatus: new Element(), generateBtn: new Element(),
        voiceA: new Element(), voiceB: new Element(),
    };
    let rowsHtml = '', metaHtml = '';
    const names = [];
    Object.defineProperty(elements.rows, 'innerHTML', {
        get: () => rowsHtml,
        set: src => {
            rowsHtml = src;
            names.length = 0;
            for (const [, tag, id] of src.matchAll(/<(\w+)\s[^>]*?\bid="([^"]+)"[^>]*>/g))
                elements[id] = tag === 'audio' ? new Media() : new Element();
            for (const [, side] of src.matchAll(/class="ab-name" data-side="([AB])"/g)) {
                const el = new Element(); el.dataset = {side}; names.push(el);
            }
        },
    });
    Object.defineProperty(elements.meta, 'innerHTML', {
        get: () => metaHtml,
        set: src => { metaHtml = src; },
    });
    const document = {
        getElementById: id => elements[id] || null,
        querySelectorAll: sel => sel === '.ab-name' ? names : [],
    };
    const timers = new Map();
    let timerSeq = 0;
    const calls = [];
    const manifest = oldManifest();
    const fetch = (url, init = {}) => {
        const target = String(url);
        if (target === '/api/tts/ab') return Promise.resolve(reply(200, {code: 0, data: manifest}));
        if (target === '/api/host/voices') return Promise.resolve(reply(200, {code: 0, data: {voices: VOICES}}));
        if (target === '/api/programme') return Promise.resolve(reply(200, {code: 0, data: {}}));
        calls.push({url: target, method: init.method || 'GET', body: init.body});
        return Promise.resolve(handler(target, init));
    };
    const env = vm.createContext({
        document, window: new Element(), fetch, console,
        setTimeout: fn => { const id = ++timerSeq; timers.set(id, fn); return id; },
        clearTimeout: id => { timers.delete(id); },
    });
    vm.runInContext(script, env);
    await flush();
    return {
        get: id => elements[id], calls, meta: () => metaHtml, rows: () => rowsHtml,
        click: () => elements.generateBtn.emit('click'),
        select: (id, value) => { elements[id].value = value; elements[id].emit('change'); },
        runTimer: async () => {
            const first = timers.entries().next();
            if (first.done) return false;
            const [id, fn] = first.value;
            timers.delete(id);
            fn();
            await flush();
            return true;
        },
    };
}

test('同步 200：应用新 manifest、generated_at，清退役标记并恢复按钮', async () => {
    const h = await open(async () => reply(200, completed('t1')));
    h.click();
    await flush();
    assert.equal(h.calls.length, 1);
    assert.equal(h.calls[0].method, 'POST');
    assert.deepEqual(JSON.parse(h.calls[0].body), {
        voice_a: 'zh_meet_m01', voice_b: 'zh_fleurs_f02',
        sentences: ['旧的测试句一。', '旧的测试句二。'],
    });
    const status = h.get('generateStatus').textContent;
    assert.match(status, /已生成 1 句 × 2 音色/);
    assert.match(status, /2026-12-15 17:02:11/);
    assert.match(h.meta(), /2026-12-15 17:02:11/);
    assert.match(h.rows(), /new-a1\.wav/);
    assert.doesNotMatch(h.meta(), /已退役/);
    assert.equal(h.get('generateBtn').disabled, false);
    assert.equal(h.get('generateBtn').attrs['aria-busy'], 'false');
    assert.equal(h.get('generateBtn').textContent, '生成样本');
});

test('202：每秒轮询显示进度，完成后与同步 200 同样应用结果', async () => {
    let polls = 0;
    const h = await open(async target => {
        if (target === '/api/tts/ab/refresh') return reply(202, running('p1'));
        polls += 1;
        return reply(200, polls === 1 ? running('p1') : completed('p1'));
    });
    h.click();
    await flush();
    assert.equal(h.calls.length, 1);
    assert.match(h.get('generateStatus').textContent, /已提交 2 句 × 2 音色/);
    assert.equal(await h.runTimer(), true);
    assert.equal(h.calls.length, 2);
    assert.match(h.get('generateStatus').textContent, /已等待 1 秒/);
    assert.equal(await h.runTimer(), true);
    assert.equal(h.calls.length, 3);
    assert.equal(polls, 2);
    assert.match(h.get('generateStatus').textContent, /已生成 1 句 × 2 音色/);
    assert.match(h.rows(), /new-a1\.wav/);
    assert.equal(h.get('generateBtn').disabled, false);
});

test('400：code + field 翻成中文，不展示原始 JSON，旧样本不动', async () => {
    const h = await open(async () => reply(400, {
        code: 'unknown_voice', field: 'voice_a', message: 'voice_a 不在当前音色库（已退役或未注册）',
    }));
    h.click();
    await flush();
    const status = h.get('generateStatus').textContent;
    assert.match(status, /生成失败：音色 A：/);
    assert.match(status, /不在当前音色库/);
    assert.doesNotMatch(status, /[{}"]/);
    assert.doesNotMatch(status, /unknown_voice/);
    assert.match(h.rows(), /old-a1\.wav/);
    assert.equal(h.get('generateBtn').disabled, false);
});

test('同音色在页面本地拦下，不发请求', async () => {
    const h = await open(async () => { throw new Error('同音色不应发请求'); });
    h.select('voiceB', 'zh_meet_m01');
    await flush(2);
    assert.equal(h.get('generateBtn').disabled, true);
    assert.match(h.get('generateStatus').textContent, /音色 A 与 B 相同/);
    h.click();
    await flush();
    assert.equal(h.calls.length, 0);
    assert.equal(h.get('generateBtn').attrs['aria-busy'], 'false');
});

test('502：带 task_id 与后端原因，保留旧 manifest 与音频', async () => {
    const h = await open(async () => reply(502, {
        code: 'tts_error', message: '8002 合成失败：HTTP 500', task_id: 'deadbeefcafe',
    }));
    h.click();
    await flush();
    const status = h.get('generateStatus').textContent;
    assert.match(status, /8002 合成失败/);
    assert.match(status, /任务号 deadbeefcafe/);
    assert.match(h.meta(), /2026-12-14 09:00:00/);
    assert.match(h.rows(), /old-a1\.wav/);
    assert.doesNotMatch(h.rows(), /new-a1\.wav/);
    assert.equal(h.get('generateBtn').disabled, false);
});

test('提交中重复点击复用同一任务，按钮保持忙碌', async () => {
    let release;
    const pending = new Promise(resolve => { release = resolve; });
    const h = await open(async () => pending);
    h.click();
    await flush(2);
    assert.equal(h.calls.length, 1);
    assert.equal(h.get('generateBtn').disabled, true);
    assert.equal(h.get('generateBtn').textContent, '生成中…');
    assert.equal(h.get('generateBtn').attrs['aria-busy'], 'true');
    h.click();
    await flush(2);
    assert.equal(h.calls.length, 1);
    assert.match(h.get('generateStatus').textContent, /已复用同一任务/);
    release(reply(200, completed('t9')));
    await flush();
    assert.match(h.get('generateStatus').textContent, /已生成 1 句 × 2 音色/);
    assert.equal(h.get('generateBtn').disabled, false);
    assert.equal(h.get('generateBtn').textContent, '生成样本');
});

test('任务中换音色不打断、不排队，完成后提示当前选择未生成', async () => {
    let release;
    const pending = new Promise(resolve => { release = resolve; });
    const h = await open(async () => pending);
    h.click();
    await flush(2);
    h.select('voiceB', 'zh_meet_m02');
    await flush(2);
    assert.equal(h.calls.length, 1);
    assert.equal(h.get('generateBtn').disabled, true);
    assert.match(h.get('generateStatus').textContent, /不会打断当前任务/);
    release(reply(200, completed('t2')));
    await flush();
    assert.match(h.get('generateStatus').textContent, /已生成/);
    assert.match(h.get('generateStatus').textContent, /当前选择 zh_meet_m01 \/ zh_meet_m02 尚未生成/);
});

test('401：提示填入控制令牌后重试', async () => {
    const h = await open(async () => reply(401, {
        code: 'unauthorized', message: '缺少或错误的控制令牌（X-Control-Token / ?token=）',
    }));
    h.click();
    await flush();
    const status = h.get('generateStatus').textContent;
    assert.match(status, /需要控制令牌/);
    assert.match(status, /填入控制令牌/);
    assert.equal(h.get('generateBtn').disabled, false);
});

test('轮询 404：任务过期后提示重新生成并恢复按钮', async () => {
    const h = await open(async target => target === '/api/tts/ab/refresh'
        ? reply(202, running('gone'))
        : reply(404, {code: 'not_found', message: '任务不存在或已过期'}));
    h.click();
    await flush();
    assert.equal(await h.runTimer(), true);
    assert.match(h.get('generateStatus').textContent, /生成任务已过期/);
    assert.equal(h.get('generateBtn').disabled, false);
});

"""


@unittest.skipUnless(shutil.which("node"), "Node is required for the browser-script regression")
class VoiceABRefreshPageTest(unittest.TestCase):
    def test_inline_refresh_scenarios(self):
        result = subprocess.run(
            ["node", "-"], input=CASES, cwd=ROOT, capture_output=True,
            encoding="utf-8", timeout=30, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
