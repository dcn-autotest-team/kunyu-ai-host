(function () {
    'use strict';
    const details = document.getElementById('meetingAgenda');
    if (!details) return;
    const frame = details.querySelector('iframe');
    if (new URLSearchParams(location.search).get('agenda') === 'handoff' && frame) {
        const notice = details.querySelector('.agenda-entry-body p');
        try {
            const plan = sessionStorage.getItem('kunyu.console.agenda');
            if (!plan) throw Error('本标签页没有待交接的节目单。');
            // Keep the offline child sandboxed. A fragment never travels in an HTTP request.
            frame.src = './meeting-agenda.html?embedded=1#plan=' + encodeURIComponent(plan);
            notice.textContent = '交接的运行单 · 仅供核对和彩排，不会自动开播。';
        } catch (err) { notice.textContent = '未载入交接节目单：' + err.message; }
        details.open = true;
    }
    function send(data) {
        // The frame has an opaque origin; the target window is the fixed sandboxed child.
        frame?.contentWindow?.postMessage(data, '*');
    }
    function syncTheme() {
        send({ type: 'kunyu-agenda-theme', theme: document.documentElement.dataset.theme });
    }
    function applyHeight(px) {
        if (!frame || typeof px !== 'number' || !isFinite(px)) return;
        frame.style.height = Math.max(320, Math.min(1200, Math.round(px))) + 'px';
    }

    /* 主持形象/音色只从编导台「节目设置」读一次，转发给沙箱子页：
       子页是无源 iframe，自己 fetch 同源接口会被 CORS 挡住。 */
    async function syncProgramme() {
        if (!frame) return;
        try {
            const [pRes, aRes] = await Promise.all([
                fetch('/api/programme', { cache: 'no-store' }),
                fetch('/api/avatar', { cache: 'no-store' })
            ]);
            if (!pRes.ok) throw Error('节目设置不可用');
            const pJson = await pRes.json();
            const aJson = aRes.ok ? await aRes.json() : null;
            const p = (pJson && pJson.code === 0 && pJson.data) ? pJson.data : {};
            const list = (aJson && aJson.data && Array.isArray(aJson.data.avatars)) ? aJson.data.avatars : [];
            const current = list.find(a => a && a.avatar_id && a.in_use)
                || list.find(a => a && a.avatar_id && a.renderable) || null;
            let avatar = null;
            if (current) {
                const base = '/api/avatar/' + encodeURIComponent(current.avatar_id);
                const image = current.stage ? base + '/stage'
                    : current.poster ? base + '/poster'
                    : current.thumbnail ? base + '/thumbnail' : '';
                avatar = { id: current.avatar_id, name: current.name || current.avatar_id, image };
            }
            const voice = String(p.voice || '').trim();
            const plan = new URL(frame.src, location.href).searchParams.get('planrev');
            const live = window.KunyuRehearsal?.state;
            const payload = {
                presenter: live?.meeting?.running ? live.display?.presenter :
                    window.KunyuRehearsalPlan?.presenterFor?.(plan) || live?.display?.presenter || 'a924-glide-b',
                supportsWings: aJson?.code === 0 && Array.isArray(aJson.data?.procedural_presenters) &&
                    aJson.data.procedural_presenters.some(p => p?.kind === 'procedural-stage' && p.id === 'a924-glide-b'),
                voice,
                default_voice: String(p.default_voice || '').trim(),
                voice_label: '',
                avatar
            };
            send({ type: 'kunyu-agenda-programme', ok: true, programme: payload });
            if (!voice) return;
            /* 音色中文名（用户克隆才有描述）单独补一次，不阻塞形象显示。 */
            const vRes = await fetch('/api/host/voices', { cache: 'no-store' });
            if (!vRes.ok) return;
            const vJson = await vRes.json();
            const names = (vJson && vJson.data && vJson.data.display_names) || {};
            if (names[voice]) {
                send({
                    type: 'kunyu-agenda-programme',
                    ok: true,
                    programme: Object.assign({}, payload, { voice_label: String(names[voice]) })
                });
            }
        } catch (_) {
            send({ type: 'kunyu-agenda-programme', ok: false });
        }
    }

    /* 子页不能直连 8010 的同源 TTS：由父页取音频，再把 ArrayBuffer 交回子页播放。
       合成音色仍由服务端按节目设置决定，这里是纯转发。 */
    const ttsAbort = new Map();
    async function forwardTts(data) {
        const requestId = data.requestId;
        if (!requestId || typeof data.text !== 'string') return;
        const ctl = new AbortController();
        ttsAbort.set(requestId, ctl);
        try {
            const res = await fetch('/api/tts/preview', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ text: data.text }),
                signal: ctl.signal
            });
            if (!res.ok) {
                let message = '节目音色合成失败（HTTP ' + res.status + '）。';
                try {
                    const payload = await res.json();
                    if (payload && payload.message) message = payload.message;
                } catch (_) { /* 非 JSON 错误响应 */ }
                throw Error(message);
            }
            const audio = await res.arrayBuffer();
            send({
                type: 'kunyu-agenda-tts-result',
                requestId,
                ok: true,
                audio,
                contentType: res.headers.get('Content-Type') || 'audio/wav'
            });
        } catch (err) {
            if (!ctl.signal.aborted) {
                send({ type: 'kunyu-agenda-tts-result', requestId, ok: false, message: err.message });
            }
        } finally {
            ttsAbort.delete(requestId);
        }
    }

    window.addEventListener('message', event => {
        if (!frame || event.source !== frame.contentWindow || !event.data) return;
        const data = event.data;
        if (data.type === 'kunyu-agenda-height') applyHeight(data.height);
        if (data.type === 'kunyu-agenda-tts') forwardTts(data);
        if (data.type === 'kunyu-agenda-tts-cancel') {
            const ctl = ttsAbort.get(data.requestId);
            if (ctl) ctl.abort();
            ttsAbort.delete(data.requestId);
        }
    });
    details.addEventListener('toggle', () => {
        if (details.open) { syncTheme(); syncProgramme(); }
        else send({ type: 'kunyu-agenda-pause' });
    });
    frame?.addEventListener('load', () => { syncTheme(); syncProgramme(); });
    new MutationObserver(syncTheme).observe(document.documentElement, {
        attributes: true, attributeFilter: ['data-theme']
    });
}());
