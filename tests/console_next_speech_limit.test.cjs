// Offline regressions for #914: console-next #speech limit/counter follows the 4000-char contract.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '..', 'web', 'console-next.html'), 'utf8');

function speechLimitHarness() {
    const start = html.indexOf('const SPEECH_MAX=4000;');
    const end = html.indexOf('function showCueMaterial', start);
    assert.ok(start >= 0 && end > start, 'speech limit slice missing');
    const speech = {
        value: '', selectionStart: 0, selectionEnd: 0, _sel: null,
        setSelectionRange(a, b) { this._sel = [a, b]; },
    };
    const count = {textContent: '0 / 4000', dataset: {}};
    const error = {textContent: ''};
    const nodes = {speech, speechCount: count, speechError: error};
    const context = {$: id => nodes[id]};
    vm.createContext(context);
    vm.runInContext(
        html.slice(start, end)
        + '\nthis.SPEECH_MAX=SPEECH_MAX;this.speechLength=speechLength;'
        + 'this.speechClamp=speechClamp;this.syncSpeechLimit=syncSpeechLimit;',
        context);
    return {...context, speech, count, error};
}

test('#914 speech textarea has no UTF-16 maxlength and exposes visible count', () => {
    assert.doesNotMatch(html, /<textarea id="speech"[^>]*\bmaxlength\b/);
    assert.match(html, /id="speechCount"[^>]*>0 \/ 4000</);
    assert.match(html, /id="speech"[^>]*aria-describedby="speechCount speechError"/);
});

test('#914 speech length clamps by Unicode code points at 4000', () => {
    const h = speechLimitHarness();
    assert.equal(h.SPEECH_MAX, 4000);
    assert.equal(h.speechLength('😀'.repeat(161)), 161);
    assert.equal(h.speechLength('字'.repeat(4000)), 4000);
    assert.equal(h.speechLength(''), 0);

    const exactZh = h.speechClamp('讲'.repeat(4000));
    assert.equal(exactZh.trimmed, false);
    assert.equal(exactZh.value, '讲'.repeat(4000));

    const overZh = h.speechClamp('讲'.repeat(4001));
    assert.equal(overZh.trimmed, true);
    assert.equal(overZh.value, '讲'.repeat(4000));

    const exactEmoji = h.speechClamp('😀'.repeat(4000));
    assert.equal(exactEmoji.trimmed, false);
    assert.equal(exactEmoji.value, '😀'.repeat(4000));
    assert.equal(exactEmoji.value.length, 8000);

    const overEmoji = h.speechClamp('😀'.repeat(4001));
    assert.equal(overEmoji.trimmed, true);
    assert.equal(overEmoji.value, '😀'.repeat(4000));
    assert.equal([...overEmoji.value].length, 4000);
    assert.equal(overEmoji.value.length, 8000);
    assert.equal(overEmoji.value.isWellFormed(), true);

    const mixed = h.speechClamp('😀中'.repeat(2001));
    assert.equal(mixed.trimmed, true);
    assert.equal(mixed.value, '😀中'.repeat(2000));
    assert.equal([...mixed.value].length, 4000);
});

test('#914 syncSpeechLimit clamps edits, updates count and keeps loaded long text', () => {
    const h = speechLimitHarness();
    h.speech.value = '😀'.repeat(4000) + 'x';
    h.speech.selectionStart = h.speech.selectionEnd = 8001;
    assert.equal(h.syncSpeechLimit(true), true);
    assert.equal(h.speech.value, '😀'.repeat(4000));
    assert.equal(h.speech.value.isWellFormed(), true);
    assert.deepEqual(h.speech._sel, [8000, 8000]);
    assert.equal(h.count.textContent, '4000 / 4000');
    assert.equal(h.count.dataset.over, 'true');
    assert.match(h.error.textContent, /超出部分未保留/);

    h.speech.value = '字'.repeat(4001);
    h.speech.selectionStart = h.speech.selectionEnd = 10;
    assert.equal(h.syncSpeechLimit(true), true);
    assert.equal(h.speech.value, '字'.repeat(4000));
    assert.deepEqual(h.speech._sel, [10, 10]);
    assert.equal(h.count.textContent, '4000 / 4000');
    assert.match(h.error.textContent, /最多 4000/);

    h.speech.value = '新台词'.repeat(334);
    assert.equal(h.syncSpeechLimit(true), false);
    assert.equal(h.speech.value, '新台词'.repeat(334));
    assert.equal(h.count.textContent, '1002 / 4000');
    assert.equal(h.count.dataset.over, 'false');
    assert.equal(h.error.textContent, '');

    // Displaying an already-loaded overlong draft must not rewrite it until the operator edits.
    h.speech.value = '字'.repeat(4001);
    assert.equal(h.syncSpeechLimit(false), false);
    assert.equal(h.speech.value, '字'.repeat(4001));
    assert.equal(h.count.textContent, '4001 / 4000');
    assert.equal(h.count.dataset.over, 'true');
    assert.match(h.error.textContent, /当前 4001 字/);
});
