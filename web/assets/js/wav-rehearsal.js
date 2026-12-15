(() => {
    'use strict';
    const details = document.getElementById('offlineWavTrial');
    if (!details) return;
    const options = document.getElementById('offlineWavOptions');
    const file = document.getElementById('offlineWavFile');
    const run = document.getElementById('offlineWavRun');
    const note = document.getElementById('offlineWavNote');
    const result = document.getElementById('offlineWavResult');
    const download = document.getElementById('offlineWavDownload');
    const path = '/api/host/feed?mode=offline-speakers';
    const cancel = document.createElement('button');
    cancel.id = 'offlineWavCancel';
    cancel.type = 'button';
    cancel.className = 'kt-btn kt-btn-secondary';
    cancel.textContent = '停止等待';
    cancel.hidden = true;
    run.after(cancel);
    let active = null;
    cancel.addEventListener('click', () => { if (active) active.abort(); });
    let pending = false, allowed = false, busy = false, max = 0, reportUrl;

    function message(text) { note.textContent = text; }
    function clearReport() {
        result.hidden = true;
        result.textContent = '';
        download.hidden = true;
        download.removeAttribute('href');
        if (reportUrl) URL.revokeObjectURL(reportUrl);
        reportUrl = null;
    }
    function sync() {
        const picked = file.files[0];
        cancel.hidden = !busy;
        file.disabled = !allowed || busy;
        run.disabled = !allowed || busy || !picked || picked.size > max;
    }
    async function reply(response) {
        const body = await response.json().catch(() => null);
        if (!response.ok || !body || body.code !== 0 || !body.data) {
            throw new Error((body && body.message) || '本机试跑暂不可用，普通试跑不受影响。');
        }
        return body;
    }
    details.addEventListener('toggle', async () => {
        if (!details.open || pending || allowed) return;
        pending = true;
        message('正在检查本机离线模型…');
        const check = new AbortController();
        const deadline = setTimeout(() => check.abort(), 9000);
        try {
            const data = await reply(await fetch(path, {
                cache: 'no-store', credentials: 'same-origin', signal: check.signal,
            }));
            allowed = data.data.available === true;
            max = Number(data.data.max_bytes) || 0;
            options.hidden = !allowed;
            message(data.message || '');
        } catch (err) {
            message(err.name === 'AbortError' ?
                '未能确认本机模型。可收起后重试，普通试跑不受影响。' :
                (err.message || '本机试跑暂不可用，普通试跑不受影响。'));
        } finally {
            clearTimeout(deadline);
            pending = false;
            sync();
        }
    });
    file.addEventListener('change', () => {
        clearReport();
        const picked = file.files[0];
        if (picked && picked.size > max) message('请选择不超过 10 MB 的 WAV。');
        else if (picked) message('已选录音。确认有权处理后，再点「授权并试跑」。');
        sync();
    });
    run.addEventListener('click', async () => {
        const picked = file.files[0];
        if (!allowed || busy || !picked || picked.size > max) return;
        busy = true;
        sync();
        clearReport();
        message('正在本机转写并区分发言人，不会开始会议…');
        const body = new FormData();
        body.append('file', picked, 'offline-trial.wav');
        const request = new AbortController();
        active = request;
        let timedOut = false;
        const deadline = setTimeout(() => { timedOut = true; request.abort(); }, 180000);
        try {
            const response = await reply(await fetch(path, {
                method: 'POST',
                credentials: 'same-origin',
                cache: 'no-store',
                headers: { 'X-Kunyu-Wav-Trial': 'consent-v1' },
                signal: request.signal,
                body,
            }));
            const markdown = response.data.markdown;
            if (typeof markdown !== 'string' || !markdown) {
                throw new Error('没有生成试跑记录，原会议没有改动。');
            }
            result.textContent = markdown;
            result.hidden = false;
            reportUrl = URL.createObjectURL(new Blob([markdown], { type: 'text/markdown;charset=utf-8' }));
            download.href = reportUrl;
            download.hidden = false;
            message(response.message || '试跑记录已生成。');
        } catch (err) {
            if (err.name === 'AbortError') {
                message(timedOut ? '连接等待超时；原会议未改动。' : '已停止等待。若请求未能立即取消，后台会在试跑时限内结束。');
            } else {
                message(err.message || '本机试跑没有完成，仍可用普通试跑。');
            }
        } finally {
            clearTimeout(deadline);
            active = null;
            busy = false;
            sync();
        }
    });
    window.addEventListener('pagehide', () => { if (active) active.abort(); clearReport(); });
    sync();
})();
