(() => {
    'use strict';
    const details = document.getElementById('offlineWavTrial');
    if (!details) return;
    const state = details.querySelector('summary span');
    const retry = document.getElementById('offlineWavRetry');
    const options = details.querySelector('template')?.content.firstElementChild;
    if (!options) { details.hidden = true; return; }
    const file = options.querySelector('#offlineWavFile');
    const run = options.querySelector('#offlineWavRun');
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
    function selectedFile() {
        const picked = file.files[0];
        return allowed && !busy && picked?.size > 0 && picked.size <= max ? picked : null;
    }
    function sync() {
        cancel.hidden = !busy;
        file.disabled = !allowed || busy;
        run.disabled = !selectedFile();
    }
    function unavailable(accessDenied = false) {
        allowed = false;
        file.value = '';
        options.remove();
        clearReport();
        state.textContent = '暂不能区分发言人';
        const next = accessDenied ? '请联系管理员确认访问权限。' :
            '请联系管理员确认是否已开通。普通试跑请点上方「用一段录音试一遍」。';
        message((busy ? '本次试跑未完成。' : '') + next);
    }
    async function reply(response) {
        const body = await response.json().catch(() => null);
        if (response.status === 401 || body?.code === 'unauthorized') return unavailable(true);
        if (response.status === 403 || ['restricted', 'local_unavailable'].includes(body?.code)) {
            return unavailable();
        }
        if (!response.ok || body?.code !== 0 || !body.data) {
            throw Object.assign(new Error(), { code: body?.code });
        }
        return body;
    }
    async function checkAvailability() {
        if (!details.open || pending || busy) return;
        pending = true;
        allowed = false;
        options.remove();
        retry.hidden = true;
        state.textContent = '发言人区分';
        message('正在检查能否区分发言人…');
        const check = new AbortController();
        const deadline = setTimeout(() => check.abort(), 9000);
        try {
            const response = await reply(await fetch(path, {
                cache: 'no-store', credentials: 'same-origin', signal: check.signal,
            }));
            if (!response) return;
            if (response.data.available === false) return unavailable();
            max = response.data.max_bytes;
            if (response.data.available !== true || !Number.isSafeInteger(max) || max <= 0) {
                throw new Error();
            }
            allowed = true;
            retry.after(options);
            state.textContent = '按发言人转写';
            message('');
        } catch {
            state.textContent = '检查未完成';
            message('暂时无法确认能否区分发言人，请检查网络后重试。');
            retry.hidden = false;
        } finally {
            clearTimeout(deadline);
            pending = false;
            sync();
        }
    }
    details.addEventListener('toggle', checkAvailability);
    retry.addEventListener('click', checkAvailability);
    file.addEventListener('change', () => {
        clearReport();
        const picked = file.files[0];
        if (picked && !picked.size) message('录音为空，请重新选择。');
        else if (picked && picked.size > max) message('请选择不超过 10 MB 的 WAV。');
        else message(picked ? '已选择录音，尚未上传。' : '');
        sync();
    });
    run.addEventListener('click', async () => {
        const picked = selectedFile();
        if (!picked) return;
        busy = true;
        sync();
        clearReport();
        message('正在上传并转写录音，不会开始会议…');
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
            if (!response) return;
            const markdown = response.data.markdown;
            if (typeof markdown !== 'string' || !markdown) {
                return message('没有生成试跑记录，请稍后再试。原会议没有改动。');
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
                // 不把网关错误、接口术语或浏览器异常直接显示给主持人。
                const hints = {
                    meeting_live: '正式会议已开始，请在会议结束后再试。',
                    busy: '正在处理另一份录音，请稍后再试。',
                    invalid_file: '无法读取录音，请重新选择 WAV 文件。',
                    invalid_wav: '请选择 16 kHz、单声道、16 位 PCM 的 WAV。',
                    too_large: '请选择不超过 10 MB 的 WAV。',
                    no_speech: '没有听到发言，请检查录音后再试。',
                    upload_timeout: '上传超时，请检查网络后重试。',
                    local_timeout: '转写超时，请选一段更短的录音重试。',
                };
                message(Object.hasOwn(hints, err.code) ? hints[err.code] : '试跑未完成，请稍后重试。');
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
    details.hidden = false;
})();
