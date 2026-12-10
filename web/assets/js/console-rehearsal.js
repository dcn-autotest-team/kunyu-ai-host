/* 新版编导页的播控客户端：只实现 /api/show/* 协议，不碰界面。
 * 与 /assets/console.js 共用同一契约：租约 + 幂等命令 + expected_revision 校验。
 * 页面只有在 ?rehearsal=1 时才加载本脚本，默认仍是本地演示，不会写真实节目。
 */
(function () {
    'use strict';

    const TOKEN_KEY = 'kunyu_control_token_v1';
    const LEASE_KEY = 'kunyu_console_tab_control_v2';
    const ACTOR_KEY = 'kunyu_show_actor_v1';
    // 与 console.js 一致：租约要覆盖浏览器对后台页定时器的节流。
    const LEASE_TTL_SEC = 300;
    const RENEW_MS = 60000;
    const POLL_MS = 3000;

    const listeners = {state: null, status: null};
    let token = '';
    let actor = '';
    let leaseId = '', leaseRun = '', savedLease = null;
    let continuityPending = true, controlVersion = 0;
    let state = null;
    let lastError = '';
    let pending = false;
    let pollTimer = null;
    let renewTimer = null;
    let stateRequest = null;

    function readStore(get, key) {
        try {
            return get(key) || '';
        } catch (e) {
            return '';
        }
    }

    function writeStore(set, key, value) {
        try {
            if (value) set(key, value);
            else set(key, '');
        } catch (e) { /* ignore */ }
    }

    function newCommandId() {
        return window.crypto?.randomUUID?.() || ('cmd-' + Date.now().toString(36) + '-' +
            Math.random().toString(36).slice(2, 10));
    }

    function newActor() {
        return 'console-next-' + Math.random().toString(36).slice(2, 8);
    }

    async function api(path, options = {}) {
        const {timeout = 8000, headers = {}, ...opts} = options;
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), timeout);
        try {
            const response = await fetch(path, {
                cache: 'no-store', ...opts, signal: controller.signal,
                headers: token ? {...headers, 'X-Control-Token': token} : headers,
            });
            const payload = await response.json().catch(() => null);
            if (!response.ok || !payload || (payload.code && payload.code !== 0)) {
                const err = new Error(payload?.message || payload?.msg ||
                    '请求失败（HTTP ' + response.status + '）');
                err.status = response.status;
                err.code = payload?.code;
                throw err;
            }
            return payload;
        } finally {
            clearTimeout(timer);
        }
    }

    // An observed change away and back to the same file (deck_back) is a new
    // presentation context too. Page numbers do not participate in this key.
    let pageEpoch = 0, pagePlan = null;
    function pageKey(s) {
        const g = s?.graphic?.program, p = s?.program;
        return JSON.stringify([s?.lease?.id,p?.scene,p?.data?.rundown_id,p?.data?.cue_id,
            g?.kind,g?.id,g?.taken_at,g?.rundown_id,g?.cue_id]);
    }
    function setState(next) {
        if (!next || typeof next !== 'object') return;
        if (pageKey(next) !== pageKey(state)) { pageEpoch++; pagePlan = null; }
        state = next;
        const current = next.lease, remembered = savedLease || (leaseId ? {id:leaseId,run:leaseRun} : null);
        if (remembered) {
            const matches = current && current.id === remembered.id && current.actor === actor &&
                Number(current.expires_at) > Date.now() && (savedLease
                    ? !!remembered.run && remembered.run === current.control_run
                    : !remembered.run || remembered.run === current.control_run);
            if (!matches) forgetControl(false);
            else { leaseId = remembered.id; leaseRun = remembered.run; savedLease = null; }
        }
        continuityPending = false;
        try {
            listeners.state?.(state);
        } catch (e) {
            console.error('[rehearsal] state handler failed', e);
        }
    }

    function status() {
        // 过期租约只是历史展示：不能算「别人在控制」，否则本页永远接管不了。
        const raw = state?.lease || null;
        const lease = raw && Number(raw.expires_at || 0) > Date.now() ? raw : null;
        return {
            connected: !!state, continuityPending,
            revision: state?.revision ?? null,
            stageOnline: !!state?.stage?.online,
            stageStale: !!state?.stage?.stale,
            lease: lease,
            leaseId,
            // 只有自己持有租约且未过期才能写，与服务端校验保持一致。
            writable: !!leaseId && !!lease && lease.id === leaseId &&
                Number(lease.expires_at || 0) > Date.now(),
            lastError,
        };
    }

    function publish() {
        try {
            listeners.status?.(status());
        } catch (e) {
            console.error('[rehearsal] status handler failed', e);
        }
    }

    function fail(err) {
        lastError = err?.message || String(err);
        publish();
        return err;
    }

    async function refresh() {
        if (stateRequest) return stateRequest;
        stateRequest = (async () => {
            const expected = controlVersion;
            try {
                const payload = await api('/api/show/state');
                // A slow poll cannot undo a confirmed acquire, end or handback.
                if (expected !== controlVersion) return state;
                lastError = '';
                setState(payload.data);
                publish();
                return state;
            } catch (err) {
                throw fail(err);
            } finally {
                stateRequest = null;
            }
        })();
        return stateRequest;
    }

    function leaseFrom(saved) {
        if (!saved) return;
        try {
            const nav = performance.getEntriesByType?.('navigation')?.[0];
            // sessionStorage may be copied by window.open or tab duplication.
            // Restore only reload/history or a same-tab same-origin return.
            if (!nav || (nav.type !== 'reload' && nav.type !== 'back_forward' &&
                (window.opener || !document.referrer || new URL(document.referrer).origin !== location.origin))) {
                forgetControl(false); return;
            }
            const parsed = JSON.parse(saved);
            if (parsed?.id && parsed.run && parsed.actor === actor) savedLease = parsed;
        } catch (_) { forgetControl(false); }
    }

    function rememberLease(id, run = '') {
        leaseId = id || ''; leaseRun = run; savedLease = null;
        writeStore((k, v) => sessionStorage.setItem(k, v), LEASE_KEY,
            leaseId && run ? JSON.stringify({id:leaseId, actor, run}) : '');
    }
    function forgetControl(notify = true) {
        controlVersion++; rememberLease('');
        if (notify) publish();
    }

    // 命令串行化：上一条还在路上时排队，而不是直接拒绝（连点/快捷键很容易撞上）。
    let queue = Promise.resolve();
    function enqueue(run) {
        const next = queue.then(run, run);
        queue = next.catch(() => {});
        return next;
    }

    function command(action, args = {}, options = {}) {
        return enqueue(() => sendCommand(action, args, options));
    }

    // Resolve a relative button press only once earlier commands have settled.
    // It belongs to this lease and this particular TAKE, not the next speaker.
    function plannedProgramPage() {
        return pagePlan?.target ?? (Number(state?.graphic?.program?.page) || 1);
    }
    function turnProgramPage(step) {
        const ref = state?.graphic?.program, epoch = pageEpoch, lease = leaseId;
        if (!status().writable || ref?.kind !== 'deck' || ![1,-1].includes(step))
            return Promise.reject(new Error('请先接管并上屏文稿'));
        const clamp = n => Math.max(1, Math.min(Number(ref.pages) || 1, n));
        const plan = pagePlan || (pagePlan = {count:0,target:Number(ref.page)||1});
        plan.target = clamp(plan.target + step);
        plan.count++;
        return enqueue(async () => {
            try {
                if (!status().writable || leaseId !== lease || pageEpoch !== epoch)
                    throw new Error('播出文稿或控制权已变更');
                const current = Number(state.graphic.program.page) || 1;
                const page = clamp(current + step);
                if (page === current) return {page};
                const data = await sendCommand('graphic_page', {page, target:'program'});
                return {page, degraded:data.degraded};
            } catch (error) {
                if (pageEpoch === epoch) { pageEpoch++; pagePlan=null; }
                throw error;
            } finally {
                if (--plan.count === 0 && pagePlan === plan) pagePlan = null;
            }
        });
    }

    async function sendCommand(action, args = {}, options = {}) {
        if (pending) throw new Error('上一条命令还在路上');
        if (!state) throw new Error('尚未取到播控状态');
        const expected = controlVersion;
        pending = true;
        publish();
        try {
            const payload = await api('/api/show/command', {
                method: 'POST', headers: {'Content-Type': 'application/json'}, timeout: 12000,
                body: JSON.stringify({
                    command_id: newCommandId(),
                    actor,
                    action,
                    args,
                    lease_id: leaseId,
                    expected_revision: state.revision,
                }),
            });
            const data = payload.data || {};
            lastError = '';
            if (action === 'lease_acquire' || action === 'lease_takeover') {
                if (expected !== controlVersion) throw new Error('播控状态已变化，请重新确认');
                if (data.lease_id) { controlVersion++; rememberLease(data.lease_id, data.state?.lease?.control_run); }
            } else if (action === 'lease_release') {
                forgetControl(false);
            }
            if (data.state) setState(data.state);
            else refresh().catch(() => {});
            publish();
            return data;
        } catch (err) {
            fail(err);
            // 409 = 别人先改了或租约过期：重新取权威状态，避免继续拿旧 revision 重试。
            if (err.status === 409) refresh().catch(() => {});
            throw err;
        } finally {
            pending = false;
            publish();
        }
    }

    function acquire() {
        return command('lease_acquire', {ttl_sec: LEASE_TTL_SEC});
    }

    function release() {
        return command('lease_release', {});
    }

    // 交接：需要明确知道当前持有者租约 id，服务端据此拒绝被抢跑。
    function takeover() {
        const current = state?.lease?.id;
        if (!current) return acquire();
        return command('lease_takeover', {expected_lease_id: current, ttl_sec: LEASE_TTL_SEC});
    }

    // 节目级设置（形象/音色）不是 ShowState 命令，走各自接口；错误信息原样带回页面。
    async function post(path, body, {timeout = 60000} = {}) {
        const payload = await api(path, {
            method: 'POST', timeout,
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(body || {}),
        });
        return payload.data;
    }

    // 资料检索走私用查询，不需要租约；结果只进待播。
    async function materials(question, pack) {
        const query = pack ? '?pack=' + encodeURIComponent(pack) : '';
        const payload = await api('/api/show/materials' + query, {
            method: 'POST', timeout: 15000,
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({question}),
        });
        return payload.data;
    }

    // 语音上传走 multipart + 头部传租约/版本，和 console.js 同一契约。
    async function uploadAudio(file) {
        if (!state) throw new Error('尚未取到播控状态');
        if (!file) throw new Error('请先选择音频文件');
        const form = new FormData();
        form.append('file', file, file.name || 'audio');
        const payload = await api('/api/show/audio', {
            method: 'POST', timeout: 60000, body: form,
            headers: {
                'X-Show-Actor': actor,
                'X-Show-Lease': leaseId,
                'X-Show-Revision': String(state.revision),
                'X-Show-Command-Id': newCommandId(),
            },
        });
        if (payload.data?.state) setState(payload.data.state);
        else refresh().catch(() => {});
        publish();
        return payload.data;
    }

    // Independent programme audio: no digital-human session and no screen TAKE.
    async function stageAudio(input, {stop = false} = {}) {
        if (!status().writable || !state) throw new Error('请先接管播控');
        const headers = {
            'X-Show-Actor': actor,
            'X-Show-Lease': leaseId,
            'X-Show-Revision': String(state.revision),
            'X-Show-Command-Id': newCommandId(),
        };
        let body;
        if (input instanceof File) {
            body = new FormData();
            body.append('file', input, input.name);
        } else {
            headers['Content-Type'] = 'application/json';
            body = JSON.stringify(stop ? {} : {text: input});
        }
        const path = './api/show/stage-audio' + (stop ? '/stop' : '');
        try {
            const reply = await api(path, {method: 'POST', headers, body, timeout: stop ? 7000 : 45000});
            return reply.data;
        } finally {
            refresh().catch(() => {});
        }
    }

    function start(handlers = {}) {
        listeners.state = handlers.onState || null;
        listeners.status = handlers.onStatus || null;
        token = new URLSearchParams(location.search).get('token') ||
            readStore((k) => localStorage.getItem(k), TOKEN_KEY);
        actor = readStore((k) => sessionStorage.getItem(k), ACTOR_KEY) || newActor();
        writeStore((k, v) => sessionStorage.setItem(k, v), ACTOR_KEY, actor);
        leaseFrom(readStore((k) => sessionStorage.getItem(k), LEASE_KEY));
        refresh().catch(() => {});
        clearInterval(pollTimer);
        pollTimer = setInterval(() => { if (!document.hidden) refresh().catch(() => {}); }, POLL_MS);
        clearInterval(renewTimer);
        renewTimer = setInterval(() => {
            if (document.hidden || !status().writable || pending) return;
            command('lease_renew', {ttl_sec: LEASE_TTL_SEC}).catch(() => {});
        }, RENEW_MS);
        document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh().catch(() => {}); });
        window.addEventListener('online', () => refresh().catch(() => {}));
        // Navigation sends no release, acquisition or media command. A closed
        // controller still expires under the existing server TTL.
        return status();
    }

    function stop() {
        clearInterval(pollTimer);
        clearInterval(renewTimer);
        pollTimer = renewTimer = null;
    }

    // 只有本机隔离实例默认开放；局域网/生产域名必须显式加 remote=1，
    // 避免有人在 150 的正式页面上误开真实写入。
    const query = new URLSearchParams(location.search);
    const localHost = ['localhost', '127.0.0.1', '::1'].includes(location.hostname);

    const requested = query.get('rehearsal') === '1';
    const allowed = localHost || query.get('remote') === '1';

    window.KunyuRehearsal = {
        // requested 用来区分「没带参数」和「带了但被主机策略拦下」，页面据此提示。
        requested,
        blocked: requested && !allowed,
        enabled: requested && allowed,
        start, stop, refresh, acquire, takeover, release, forgetControl, command, turnProgramPage, plannedProgramPage, post, materials, uploadAudio, stageAudio, status,
        get state() {
            return state;
        },
    };
})();
