// Fast, offline controller regression. No browser, server or microphone is opened.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const root = path.join(__dirname, '..', 'web');
const html = fs.readFileSync(path.join(root, 'console.html'), 'utf8');
const js = fs.readFileSync(path.join(root, 'assets/console.js'), 'utf8');
function mount(prefs = {}, blocked = false) {
    let active, pending, closes = 0, flashes = 0;
    const calls = [], nodes = new Map();
    function node(id) {
        const handlers = new Map();
        return {id, value: '', dataset: {}, hidden: false, disabled: false, attrs: {},
            focus() { active = this; }, querySelectorAll() { return []; },
            addEventListener(type, fn) { handlers.set(type, [...handlers.get(type) || [], fn]); },
            setAttribute(k, v) { this.attrs[k] = v; },
            fire(type, e = {}) { for (const fn of handlers.get(type) || []) fn(e); }};
    }
    for (const tag of html.matchAll(/<[^>]+\bid="([^"]+)"[^>]*>/g)) {
        const el = node(tag[1]); el.hidden = /\shidden(?:\s|>)/.test(tag[0]);
        nodes.set(el.id, el);
    }
    const $ = id => nodes.get(id);
    const diagnostics = Array.from(html.matchAll(/<[^>]+\sdata-director-diagnostic\b[^>]*>/g), m => node(m[0]));
    const screen = {getElementById: $, querySelectorAll: s => s === '[data-director-diagnostic]' ? diagnostics : [], get activeElement() { return active; }};
    const localStorage = {
        getItem(k) { if (blocked) throw Error('disabled'); return prefs[k] || ''; },
        setItem(k, v) { if (blocked) throw Error('disabled'); prefs[k] = v; },
        removeItem(k) { delete prefs[k]; }
    };
    const ctx = {document: screen, window: node('window'), location: {search:'?actor=fixture'}, URLSearchParams, localStorage,
        note() {}, onFlash() { flashes++; }, onClose() { closes++; },
        // Emulate only the show-command boundary so delayed/failing replies are deterministic.
        issue(a, b) { calls.push([a, b]); return new Promise(resolve => {pending = resolve;}); }};
    const boot = `runShowCommand = issue; showToast = note; closeDrawer = onClose; flashTake = onFlash;
        canWrite = () => true;
        state = {program:{scene:'avatar_live'}, graphic:{preview:{id:'a', text:'A', layout:'side', page:1, pages:1}}, stage:{connected:true}};
        stateAt = Date.now();
        globalThis.api = {renderGraphic, graphicTake, graphicPreview, graphicClear, describeResult,
          setPreview(x){state.graphic.preview=x}, setGraphicProgram(x,scene='avatar_live'){state.graphic.program=x;state.program={scene}},setStale(x){state.stage.stale=x}, setOnline(x){state.stage.connected=x}, synced(rev, applied){state.revision=rev;state.stage.applied_revision=applied;return programSynced()}};
        bind();`;
    assert.ok(js.includes('    startLoops();'));
    vm.runInNewContext(js.replace('    startLoops();', () => boot), ctx);
    return {$, diagnostics, calls, api:ctx.api, prefs, active:()=>active, closes:()=>closes, flashes:()=>flashes,
        resolve: async v => {pending(v); await new Promise(setImmediate);}};
}

test('first visit: five reading steps, ordinary diagnostics only; no show command; skip/reopen/restore', () => {
    const a = mount(), { $, calls } = a;
    assert.equal($('directorMode').value, 'normal');
    assert.equal($('directorGuide').hidden, false);
    assert.equal(a.diagnostics.length, 2);
    assert.ok(a.diagnostics.every(n => n.hidden));
    assert.equal(a.active(), undefined, 'first visit must not steal focus');
    assert.ok($('directorGuidePrev').disabled);
    const key = {key:'Enter',shiftKey:true,preventDefault(){this.prevented=true},stopPropagation(){this.stopped=true}};
    $('directorDesk').fire('keydown', key);
    assert.ok(key.prevented && key.stopped);
    for(let i=1;i<5;i++) $('directorGuideNext').fire('click');
    assert.match($('directorGuideStep').textContent, /5 \/ 5/);
    $('directorGuideNext').fire('click');
    assert.equal($('directorGuide').hidden, true);
    assert.equal(a.active(), $('directorGuideToggle'));
    const b = mount(a.prefs); assert.ok(b.$('directorGuide').hidden);
    b.$('directorGuideToggle').fire('click'); assert.match(b.$('directorGuideStep').textContent, /1 \/ 5/);
    $('directorMode').value='expert'; $('directorMode').fire('change');
    assert.ok(a.diagnostics.every(n => !n.hidden));
    assert.equal(mount(a.prefs).$('directorMode').value, 'expert');
    assert.deepEqual(calls, []); assert.deepEqual(b.calls, []);
});
test('no browser storage or corrupt preference: guide works, danger controls never inside diagnostics', () => {
    const a = mount({kunyu_console_view_v1:'other'}, true);
    assert.equal(a.$('directorMode').value, 'normal');
    a.$('directorGuideNext').fire('click'); a.$('directorGuidePrev').fire('click');
    assert.equal(a.active(), a.$('directorGuideNext'));
    a.$('directorMode').value='expert'; a.$('directorMode').fire('change');
    assert.deepEqual(a.calls, []);
    for (const name of ['btnTake','btnPanic','btnRecover','btnRollback','btnFtb','leaseStatus','programSync']) assert.ok(a.$(name));
    assert.match(a.diagnostics[0].id,/trace-strip/); assert.match(a.diagnostics[1].id,/system-panel/);
});
test('editing B while preview A exists cannot TAKE A, including a direct activation', () => {
    const a=mount(); a.api.renderGraphic(); assert.equal(a.$('btnGraphicTake').disabled,false);
    a.$('graphicText').value='B'; a.$('graphicText').fire('input');
    assert.ok(a.$('btnGraphicTake').disabled);
    a.api.graphicTake(); assert.deepEqual(a.calls, []);
});
test('slow preview reply never overwrites a newer edit; applying again enables the correct TAKE', async () => {
    const a=mount(); a.api.renderGraphic();
    const edit = text => {a.$('graphicText').value=text; a.$('graphicText').fire('input');};
    edit('B'); a.api.graphicPreview(); edit('C');
    a.api.setPreview({id:'b', page:1, text:'B'}); await a.resolve({revision:1});
    assert.equal(a.$('graphicText').value,'C'); assert.ok(a.$('btnGraphicTake').disabled);
    a.api.graphicPreview(); a.api.setPreview({id:'c', page:1, text:'C'});
    await a.resolve({revision:2}); assert.equal(a.$('btnGraphicTake').disabled,false);
    a.api.graphicTake(); await a.resolve({revision:3});
    assert.deepEqual(a.calls.map(x=>x[0]),['graphic_preview','graphic_preview','graphic_take']);
    assert.equal(a.flashes(),0,'HTTP success alone must not flash on-air');
});
test('offline cannot TAKE; failed clear keeps drawer open; delayed ACK is not presented as applied', async () => {
    const a=mount(); a.api.setOnline(false); a.api.renderGraphic(); assert.ok(a.$('btnGraphicTake').disabled);
    a.api.graphicTake(); assert.deepEqual(a.calls, []);
    a.api.graphicClear(); await a.resolve(null); assert.equal(a.closes(),0);
    const r=a.api.describeResult('take',{revision:6,state:{stage:{applied_revision:5}},ack:{delivered:true}},Date.now());
    assert.match(r.text,/等待舞台应用/);
    a.api.setOnline(true);
    for (const [requested, applied] of [[6, 5], [6, 7], [undefined, 5], [6, '6'], [-1, -1]]) {
        assert.equal(a.api.synced(requested, applied), false);
        const res=a.api.describeResult('take',{revision:requested,state:{stage:{applied_revision:applied}},ack:{delivered:true}},Date.now());
        assert.match(res.text,/等待舞台应用/);
    }
    assert.equal(a.api.synced(6,6), true);
});

test('graphic drawer and PGM tally require current stage receipt; distinguish offline, stale and obscured', () => {
    const a = mount(), status = a.$('graphicStatus'), source = a.$('btnGraphicSource');
    const pgm = {id:'b',title:'议程',page:2,pages:4};
    a.api.setGraphicProgram(pgm);
    // The independently edited PVW is page 1/9. Never pair its page with the PGM title.
    a.api.setPreview({id:'c',title:'资料 C',page:1,pages:9});
    for (const [online,stale,applied,pattern] of [
        [true,false,5,/等待舞台确认/], [true,false,7,/等待舞台确认/],
        [false,false,6,/舞台离线/], [true,true,6,/状态过期/],
        [true,false,null,/等待舞台确认/]
    ]) {
        a.api.setOnline(online); a.api.setStale(stale); a.api.synced(6,applied); a.api.renderGraphic();
        assert.match(status.textContent, pattern);
        assert.notEqual(status.dataset.tone, 'ok');
        assert.equal(source.dataset.program, 'false');
    }
    a.api.setStale(false); a.api.setOnline(true); a.api.synced(6,6); a.api.renderGraphic();
    assert.match(status.textContent, /舞台已应用.*议程.*2\/4/);
    assert.equal(status.dataset.tone, 'ok'); assert.equal(source.dataset.program, 'true');
    a.api.setGraphicProgram(pgm,'holding'); a.api.renderGraphic();
    assert.match(status.textContent, /当前场景不显示图形/);
    assert.equal(status.dataset.tone,'warn'); assert.equal(source.dataset.program, 'false');
    assert.equal(a.$('graphicPageLabel').textContent, 'PVW 1 / 9');
    assert.deepEqual(a.calls, []);
});
