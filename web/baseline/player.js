// The same PCM recording goes to the real host input and to the observer's speakers.
if (baselineMode) {
    const el = id => document.getElementById(id);
    // 专用页才创建卡片，不把测试链接或占位放入普通主持页。
    const panel = document.createElement('article');
    panel.id = 'baselinePanel';
    panel.className = 'kt-card';
    panel.style.padding = '16px';
    panel.innerHTML = `
        <div class="kt-card-title">双人会议回归 · 现场对照</div>
        <a class="kt-btn kt-btn-secondary" id="baselineExit" href="/host.html">退出测试，返回主持页</a>
        <p id="baselineState" role="status">正在准备回归场景…</p>
        <p id="baselineCue"></p>
        <button class="kt-btn kt-btn-primary" type="button" id="baselinePlay" hidden>开启声音并开始</button>
        <a class="kt-btn kt-btn-secondary" id="baselineMinutes" href="/api/host/minutes" target="_blank" hidden>查看本轮纪要</a>
        <audio id="guestTrack" preload="none"></audio>
        <a class="kt-link" id="baselineCompare" href="?baseline=reference" hidden>看已录制的基线</a>
        <details open><summary>逐项对照 · 预期与实测</summary><ol id="baselineChecks"></ol></details>
        <p id="baselinePrevious" class="kt-hint"></p>
    `;
    document.querySelector('.kt-col-side').prepend(panel);
    const state = el('baselineState'), cue = el('baselineCue');
    const button = el('baselinePlay'), guests = el('guestTrack');
    const ownerKey = 'kunyu-baseline-session';
    const meeting = kbMeetingId(), savedKey = 'kunyu-baseline-v1-last';
    let spec, rows, boundSession, resuming = false, complete = false, busy = false, audioBlocked = false;
    const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
    function action(label, callback) {
        button.textContent = label;
        button.hidden = false;
        button.onclick = callback;
    }
    async function json(url, options) {
        const response = await fetch(url, options);
        const body = await response.json();
        if (!response.ok || (body.code !== undefined && body.code !== 0))
            throw new Error(body.message || body.msg || response.statusText);
        return body.data ?? body;
    }
    function retry(error) {
        state.textContent = '未能开始 · ' + error.message;
        action('重试本轮', () => location.reload());
    }
    function showChecks() {
        rows = [{title:'小泰开场', expect:'看到数字人开口，听到本场三项议程。'}, ...spec.segments];
        el('baselineChecks').replaceChildren(...rows.map(step => {
            const li = document.createElement('li');
            const heading = document.createElement('span');
            heading.textContent = step.title;
            const expected = document.createElement('small');
            expected.textContent = '预期 · ' + step.expect;
            const actual = document.createElement('small');
            actual.textContent = '等待';
            li.append(heading, expected, actual);
            step.li = li; step.actual = actual;
            return li;
        }));
        try {
            const last = JSON.parse(localStorage.getItem(savedKey));
            if (last) el('baselinePrevious').textContent = '上轮 ' + last.date + ' · ' + last.summary +
                (last.missed.length ? ' · 待复核：' + last.missed.join('、') : '');
        } catch {}
    }
    function check(step, log, transcript, brain, index) {
        if (!index) return log.some(x => x.kind === 'opening');
        if (!transcript.some(x => x.text.includes(step.anchor))) return false;
        if (step.action === 'quiet') return log.length === 0;
        if (step.action === 'citation') return log.some(x => x.kind === 'answer' && x.citations?.length && /周三|星期三/.test(x.text));
        if (step.action === 'closing') return log.some(x => x.kind === 'closing') && brain.minutes_path &&
            brain.agenda.every(x => x.status === 'done');
        if (step.action === 'advance') {
            const number = spec.segments.slice(0, index).filter(s => s.action === 'advance').length;
            return log.some(x => x.kind === 'advance' && x.text.includes(spec.agenda[number].title));
        }
        if (step.action === 'answer') return log.some(x => x.kind === 'answer' && spec.agenda.every(a => x.text.includes(a.title)));
        return log.some(x => x.kind === step.action);
    }
    function observe(data) {
        if (!spec || !boundSession || data.sessionid !== boundSession || data.meeting_id !== meeting || complete) return;
        const brain = data.brain, origin = data.wav_started_at, clock = (data.source_frames || 0) / 10;
        if (!brain) return;
        if (data.source_error || data.asr_error && !data.asr_connected) {
            state.textContent = '输入异常 · ' + (data.source_error || data.asr_error);
        } else state.textContent = origin ? '现场回归 · ' + Math.floor(clock) + ' / ' + Math.ceil(spec.duration) + ' 秒' : '小泰正在开场，开场结束后两位参会者加入。';
        if (origin && !data.wav_completed && !audioBlocked) {
            if (Math.abs(guests.currentTime - clock) > 0.65) guests.currentTime = clock;
            if (guests.paused) guests.play().catch(() => {
                audioBlocked = true;
                action('恢复参会者声音', async () => { await guests.play(); audioBlocked = false; button.hidden = true; });
            });
        }
        if (data.wav_completed) guests.pause();
        const done = data.wav_completed && !brain.speaking;
        const missed = [];
        rows.forEach((step,i) => {
            const start = i ? step.start : -Infinity, end = rows[i+1]?.start ?? Infinity;
            const inWindow = event => !origin ? !i : event.t >= origin + start && event.t < origin + end;
            const log = (brain.host_log || []).filter(inWindow);
            const transcript = (brain.transcript || []).filter(inWindow);
            const active = clock >= start && clock < end;
            step.li.classList.toggle('current', active && !done);
            if (active) cue.textContent = !i ? '小泰 · 开场并介绍议程' : clock <= step.end ? step.speaker + ' · ' + step.text : '观察 · ' + step.expect;
            const finished = clock >= end || done;
            const pass = check(step,log,transcript,brain,i);
            if (finished && !pass) missed.push(step.title);
            if (finished || active) {
                const evidence = [...transcript.map(x => '听到“' + x.text + '”'), ...log.map(x => '小泰 ' + x.text)];
                step.actual.textContent = (finished ? pass ? '符合' : '待复核' : '进行中') +
                    (evidence.length ? ' · ' + evidence.join(' / ') : ' · 尚无记录');
            }
        });
        if (done) {
            sessionStorage.removeItem(ownerKey);
            complete = true;
            const summary = (rows.length - missed.length) + ' / ' + rows.length + ' 项符合';
            state.textContent = '本轮结束 · ' + summary;
            cue.textContent = missed.length ? '待复核：' + missed.join('、') : '所有检查点均有对应记录。';
            el('baselineMinutes').hidden = !brain.minutes_path;
            try { localStorage.setItem(savedKey, JSON.stringify({summary,missed,date:new Date().toLocaleString()})); } catch {}
            if (brain.state === 'closed') action('再跑一轮', () => location.reload());
            else action('结束本轮并重试', async () => { await stopHost(); location.reload(); });
        }
    }
    async function begin() {
        if (busy) return;
        busy = true; button.hidden = true;
        try {
            // Unlock both audio elements while the start click still has browser activation.
            await Promise.all([el('audio').play(), guests.play()]);
            guests.pause(); guests.currentTime = 0;
        } catch {
            guests.pause();
            busy = false;
            state.textContent = '画面已连接，点击即可从第一句开始听。';
            action('开启声音并开始', begin);
            return;
        }
        try {
            state.textContent = '正在装入双人录音和固定议程…';
            if (resuming) {
                await json('/api/host/rebind', {method:'POST',headers:{'Content-Type':'application/json'},
                    body:JSON.stringify({sessionid})});
                boundSession = sessionid;
                sessionStorage.setItem(ownerKey, sessionid);
                await refreshStatus();
                return;
            }
            const response = await fetch('/baseline/meeting.wav');
            if (!response.ok) throw new Error('双人录音不可用');
            const form = new FormData();
            form.append('file', await response.blob(), 'meeting.wav');
            form.append('sessionid',sessionid);
            form.append('meeting_id',meeting);
            form.append('agenda',JSON.stringify(spec.agenda));
            const data = await json('/api/host/feed',{method:'POST',body:form});
            boundSession = data.sessionid;
            sessionStorage.setItem(ownerKey, boundSession);
            observe(data);
        } catch (error) { retry(error); }
        finally { busy = false; }
    }
    async function init() {
        spec = await json('/baseline/meeting.json');
        showChecks();
        if (referenceMode) {
            const ref = await json('/baseline/local/result.json');
            const stage = el('video');
            document.querySelectorAll('.kt-col-side > article, .kt-col-main > article').forEach(card => {
                if (card !== panel && !card.contains(stage)) card.style.display = 'none';
            });
            document.querySelector('.kt-video-actions').style.display = 'none';
            el('videoEmpty').style.display = 'none';
            el('videoStatus').style.display = 'none';
            el('stage').classList.add('is-live');
            stage.controls = true; stage.muted = false;
            stage.src = '/baseline/local/reference.mp4';
            state.textContent = '实测回放 · ' + ref.summary;
            rows.forEach((row,i) => { row.actual.textContent = ref.checks[i].split('\n').slice(2).join(' '); });
            stage.ontimeupdate = () => {
                const clock = stage.currentTime - ref.guestOffset;
                const index = rows.findLastIndex((row,i) => !i || row.start <= clock);
                rows.forEach((r,i) => r.li.classList.toggle('current', i === index));
                const current = rows[index];
                cue.textContent = index ? clock <= current.end ? current.speaker + ' · ' + current.text : current.expect : '小泰 · 开场并介绍本场议程';
            };
            const link = el('baselineCompare');
            link.hidden = false; link.href = '?baseline=1'; link.textContent = '用当前代码再跑一轮';
            el('baselineMinutes').hidden = false;
            el('baselineMinutes').href = '/baseline/local/minutes.md';
            await stage.play().catch(() => {
                stage.muted = true; stage.play().catch(() => {});
                action('从开场有声播放', () => { stage.currentTime=0; stage.muted=false; stage.play(); button.hidden=true; });
            });
            return;
        }
        fetch('/baseline/local/result.json',{method:'HEAD'}).then(r => { if (r.ok) el('baselineCompare').hidden=false; }).catch(()=>{});
        const data = await json('/api/host/status');
        const active = ['discussing','closing'].includes(data.brain?.state);
        resuming = active && data.meeting_id === meeting && data.sessionid === sessionStorage.getItem(ownerKey);
        if (active && !resuming) {
            state.textContent = '已有会议进行中。结束该场会议后即可开始新的基线。';
            action('重新检查', () => location.reload());
            return;
        }
        state.textContent = '正在连接小泰画面…';
        guests.src = '/baseline/meeting.wav'; guests.preload = 'auto';
        await connect(true);
        if (!sessionid) throw new Error('数字人连接失败，请检查渲染服务');
        const statusUrl = '/api/kb/status?meeting_id=' + encodeURIComponent(meeting);
        let kb = await json(statusUrl);
        if (!kb.ready) {
            if (!kb.building) await json('/api/kb/manual',{method:'POST',headers:{'Content-Type':'application/json'},
                body:JSON.stringify({meeting_id:meeting,text:spec.material})});
            for (let n=0; n<60 && !kb.ready; n++) { await delay(500); kb = await json(statusUrl); }
            if (!kb.ready) throw new Error('基线资料卡未就绪');
        }
        await begin();
    }
    window.hostBaseline = {observe};
    init().catch(retry);
}
