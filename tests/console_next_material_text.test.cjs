// Offline regressions for #915: console-next.html screen material text limit.
// Extracted from the real page: the textarea must use the same 6000 Unicode
// code-point budget as server/show_state.py MAX_GRAPHIC_TEXT, never UTF-16
// maxLength=2000, and must show a live counter + explicit truncation notice.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '..', 'web', 'console-next.html'), 'utf8');

function materialHarness({initial = null, lastSpeech = undefined} = {}) {
    const start = html.indexOf("const box=el('div','');box.className='material-text text-card';");
    const end = html.indexOf("const materialHead=el('div','');", start);
    assert.ok(start >= 0 && end > start, 'material limit slice missing');
    const made = {};
    function node(tag) {
        return {
            tag, value: '', id: '', textContent: '', hidden: false, dataset: {},
            attrs: {}, selectionStart: 0, selectionEnd: 0, cls: '',
            set className(v) { this.cls = v; },
            get className() { return this.cls; },
            setAttribute(k, v) { this.attrs[k] = v; },
            setSelectionRange(a, b) { this._sel = [a, b]; },
        };
    }
    const context = {
        el: tag => (made[tag] = node(tag)),
        initial,
        lastSpeech,
        Array,
        Math,
        Number,
        freeze: Object.freeze,
    };
    vm.createContext(context);
    vm.runInContext(
        html.slice(start, end)
        + '\nthis.api={box,area,materialCount,materialLimitHint,MATERIAL_MAX_TEXT,'
        + 'materialLength,materialClamp,enforceMaterialLimit,renderMaterialCount,showMaterialLimit};',
        context);
    return context.api;
}

test('material textarea aligns with backend 6000 code points and exposes counter/hint (#915)', () => {
    assert.doesNotMatch(html, /area\.maxLength\s*=\s*2000/);
    assert.match(html, /const MATERIAL_MAX_TEXT=6000;/);
    assert.match(html, /function materialLength\(value\)\{return Array\.from\(/);
    assert.match(html, /materialCount\.textContent=len\+' \/ '\+MATERIAL_MAX_TEXT;/);
    assert.match(html, /area\.addEventListener\('input',materialEdited\);/);
    assert.match(html, /area\.addEventListener\('compositionend',materialEdited\);/);
    assert.match(html, /资料超过 '\+MATERIAL_MAX_TEXT\+' 字，已保留前 '\+MATERIAL_MAX_TEXT\+' 字/);
    assert.match(html, /materialHead\.append\(el\('strong','屏幕资料（文字）'\),materialCount\)/);
});

test('material helpers count and clamp by Unicode code points without splitting pairs', () => {
    const h = materialHarness();
    assert.equal(h.MATERIAL_MAX_TEXT, 6000);
    assert.equal(h.materialLength(''), 0);
    assert.equal(h.materialLength('长'.repeat(2500)), 2500);
    assert.equal(h.materialLength('😀'.repeat(1500)), 1500);
    assert.equal(h.materialLength('😀中'.repeat(3000)), 6000);

    const zh2500 = '长'.repeat(2498) + '尾A';
    const c2500 = h.materialClamp(zh2500);
    assert.equal(c2500.trimmed, false);
    assert.equal(c2500.value, zh2500);

    const zh6000 = '文'.repeat(5998) + '尾B';
    const c6000 = h.materialClamp(zh6000);
    assert.equal(c6000.trimmed, false);
    assert.equal(c6000.value, zh6000);

    const zh6001 = h.materialClamp('文'.repeat(6001));
    assert.equal(zh6001.trimmed, true);
    assert.equal(zh6001.value, '文'.repeat(6000));
    assert.equal([...zh6001.value].length, 6000);

    const emoji1500 = '😀'.repeat(1499) + '尾';
    const cEmoji = h.materialClamp(emoji1500);
    assert.equal(cEmoji.trimmed, false);
    assert.equal(cEmoji.value, emoji1500);
    assert.equal(cEmoji.value.length, 2999); // UTF-16 units stay double

    const emoji6000 = h.materialClamp('😀'.repeat(6000));
    assert.equal(emoji6000.trimmed, false);
    assert.equal(emoji6000.value, '😀'.repeat(6000));
    assert.equal(emoji6000.value.length, 12000);

    const emoji6001 = h.materialClamp('😀'.repeat(6000) + 'X');
    assert.equal(emoji6001.trimmed, true);
    assert.equal(emoji6001.value, '😀'.repeat(6000));
    assert.equal([...emoji6001.value].length, 6000);
    assert.equal(emoji6001.value.length, 12000);
    assert.equal(emoji6001.value.isWellFormed(), true);

    const mixed = h.materialClamp('😀中'.repeat(3001));
    assert.equal(mixed.trimmed, true);
    assert.equal(mixed.value, '😀中'.repeat(3000));
    assert.equal([...mixed.value].length, 6000);
    assert.equal(mixed.value.isWellFormed(), true);
});

test('material enforcement keeps the caret in range and refreshes counter/hint', () => {
    const h = materialHarness();
    assert.equal(h.area.attrs['aria-label'], '屏幕资料文字');
    assert.equal(h.materialCount.textContent, '14 / 6000');
    assert.equal(h.materialCount.dataset.over, 'false');
    assert.equal(h.materialLimitHint.hidden, true);

    // 6001 Chinese with caret inside the kept prefix.
    h.area.value = '字'.repeat(6001);
    h.area.selectionStart = h.area.selectionEnd = 10;
    assert.equal(h.enforceMaterialLimit(), true);
    assert.equal(h.area.value, '字'.repeat(6000));
    assert.deepEqual(h.area._sel, [10, 10]);
    h.renderMaterialCount();
    assert.equal(h.materialCount.textContent, '6000 / 6000');
    assert.equal(h.materialCount.dataset.over, 'false');

    // 6001 emoji at the end: caret clamps to the UTF-16 end of 6000 emoji,
    // never in the middle of a surrogate pair.
    h.area.value = '😀'.repeat(6000) + 'X';
    h.area.selectionStart = h.area.selectionEnd = 12001;
    assert.equal(h.enforceMaterialLimit(), true);
    assert.equal(h.area.value, '😀'.repeat(6000));
    assert.equal(h.area.value.isWellFormed(), true);
    assert.deepEqual(h.area._sel, [12000, 12000]);

    // Over-limit counter state is still visible during IME composition, before clamping.
    h.area.value = '字'.repeat(6001);
    h.renderMaterialCount();
    assert.equal(h.materialCount.textContent, '6001 / 6000');
    assert.equal(h.materialCount.dataset.over, 'true');
    h.showMaterialLimit('资料超过 6000 字，已保留前 6000 字');
    assert.equal(h.materialLimitHint.hidden, false);
    assert.equal(h.materialLimitHint.attrs.role, 'status');
    h.showMaterialLimit('');
    assert.equal(h.materialLimitHint.hidden, true);
});

test('over-limit initial material text is clamped and reported on load', () => {
    const h = materialHarness({initial: {kind: 'material', text: '文'.repeat(6001)}});
    assert.equal(h.area.value, '文'.repeat(6000));
    assert.equal(h.materialCount.textContent, '6000 / 6000');
    assert.equal(h.materialLimitHint.hidden, false);
    assert.match(h.materialLimitHint.textContent, /超过 6000 字/);
});

test('stage sidebar normalization keeps a 6000-code-point emoji material well-formed', () => {
    const S = require('../web/assets/js/stage-sidebar.js');
    const emoji6000 = '😀'.repeat(6000);
    const normalized = S.normalizeText(emoji6000);
    assert.equal(normalized, emoji6000);
    assert.equal([...normalized].length, 6000);
    assert.equal(normalized.isWellFormed(), true);

    // MAX_TEXT 边界按码点：7999 个中文 + 1 个 emoji 完整保留（UTF-16 已超过 8000）；
    // 超出时只截到 8000 码点，不会留下半个代理对。
    const edge = '字'.repeat(7999) + '😀';
    assert.equal(edge.length, 8001);
    assert.equal(S.normalizeText(edge), edge);
    const over = '字'.repeat(7999) + '😀😀';
    const clamped = S.normalizeText(over);
    assert.equal([...clamped].length, S.MAX_TEXT);
    assert.equal(clamped, '字'.repeat(7999) + '😀');
    assert.equal(clamped.isWellFormed(), true);
});
