/* 只读会议进度。主持游标 ≠ 编导选择、待播、上屏或本机彩排游标。 */
(function (root, build) {
    'use strict';
    const lib = build();
    if (typeof module === 'object' && module.exports) module.exports = lib;
    else {
        const panel = document.getElementById('directorPhaseClock');
        if (panel) root.KunyuDirectorPhase = lib.mount(panel, document, root);
    }
})(globalThis, function () {
    'use strict';
    const MAX_AGE = 16000; // existing flow poll: 10s, timeout: 5s
    const title = item => typeof item?.title === 'string' ? item.title.trim() : '';
    const duration = item => Number.isFinite(item?.minutes) && item.minutes > 0 ? '（计划 ' + item.minutes + ' 分钟）' : '';
    function clock(seconds) {
        const n = Math.abs(Math.trunc(seconds));
        return Math.floor(n / 60) + ':' + String(n % 60).padStart(2, '0');
    }
    // Retain only the current cursor and display values. Do not retain transcript or host logs.
    function snapshot(host) {
        if (!host || !Object.hasOwn(host, 'brain')) return {mode:'unknown'};
        const b = host.brain;
        if (b === null || b?.state === 'idle') return {mode:'idle'};
        if (b?.state === 'closing' || b?.state === 'closed') return {mode:b.state};
        if (b?.state !== 'discussing') return {mode:'unknown'};
        const i = b.current, agenda = b.agenda;
        if (!Array.isArray(agenda) || !Number.isInteger(i) || i < 0 || i >= agenda.length || !title(agenda[i])) {
            return {mode:'no-cursor'};
        }
        const item = agenda[i], next = agenda[i + 1];
        return {mode:'active', title:title(item), position:(i + 1) + '/' + agenda.length,
            next:next ? (title(next) || '待确认') + duration(next) : '',
            standby:b.standby === true,
            remaining:Number.isFinite(b.item_started_at) && b.item_started_at > 0 && Number.isInteger(b.item_remaining_sec)
                && Number.isFinite(item.minutes) && item.minutes > 0 ? b.item_remaining_sec : null};
    }
    function view(live, plan, snap, age = 0) {
        const idle = snap?.mode === 'idle';
        if (!live || (idle && age < MAX_AGE)) {
            // #703：孤立的「本机演示」标签删掉；同一件事只由顶栏状态条说一次。
            return ['会议未开始', plan.first ? '计划首项：' + plan.first : '', plan.next ? '随后：' + plan.next : '', ''];
        }
        if (!snap || age >= MAX_AGE || snap.mode === 'unknown') return ['会议进度待同步', '', '', ''];
        if (snap.mode === 'closed') return ['会议已结束', '', '', ''];
        if (snap.mode === 'closing') return ['会议收尾中', '', '', ''];
        if (snap.mode !== 'active') return ['会议进行中', '当前环节待确认', '', ''];
        const current = '当前 ' + snap.position + ' · ' + snap.title;
        const next = snap.next ? '下一项：' + snap.next : '最后一项';
        if (snap.standby) return ['人工接管',current,next,'待人工继续'];
        if (snap.remaining === null) return ['会议进行中',current,next,'剩余时间未确认'];
        const remaining = snap.remaining - Math.floor(Math.max(0, age) / 1000);
        return ['会议进行中',current,next,remaining > 0 ? '计划剩余 ' + clock(remaining)
            : remaining === 0 ? '已到计划时间' : '已超时 ' + clock(remaining)];
    }
    function mount(panel, doc, win) {
        const fields = ['mode','current','next','time'].map(k => panel.querySelector('[data-phase-' + k + ']'));
        let live = false, plan = {}, snap = null, at = 0;
        const now = () => win.performance.now();
        // 现场提醒：不足 1 分钟橙色闪烁，到点/超时红色闪烁；只改样式不改变计时文案。
        function timeTone(value) {
            if (!value) return '';
            if (/^已超时|^已到计划时间/.test(value)) return 'over';
            const m = /^计划剩余 (\d+):(\d+)$/.exec(value);
            return m && (Number(m[1]) * 60 + Number(m[2])) < 60 ? 'warn' : '';
        }
        function render() {
            if (doc.hidden) return;
            const values = view(live,plan,snap,now()-at);
            values.forEach((v,i) => {
                if (fields[i].textContent !== v) fields[i].textContent = v;
                if (fields[i].hidden !== !v) fields[i].hidden = !v;
            });
            const tone = timeTone(values[3]);
            if (tone) fields[3].dataset.tone = tone;
            else fields[3].removeAttribute('data-tone');
        }
        const timer = win.setInterval(render,1000);
        const clear = () => { snap = null; render(); };
        doc.addEventListener('visibilitychange',clear);
        win.addEventListener('pageshow',e => { if (e.persisted) clear(); });
        win.addEventListener('pagehide',e => { if (!e.persisted) win.clearInterval(timer); });
        return {
            setPlan(cues, remote) {
                live = !!remote;
                plan = {first:title(cues?.[0]) ? title(cues[0])+duration(cues[0]) : '',
                    next:title(cues?.[1]) ? title(cues[1])+duration(cues[1]) : ''};
                render();
            },
            observe(host) { snap = snapshot(host); at = now(); render(); }
        };
    }
    return {snapshot,view,mount};
});
