/* 新版编导页的播控客户端：只实现 /api/show/* 协议，不碰界面。
 * 与 /assets/console.js 共用同一契约：租约 + 幂等命令 + expected_revision 校验。
 * 页面只有在 ?rehearsal=1 时才加载本脚本，默认仍是本地演示，不会写真实节目。
 */
(function () {
    'use strict';

    const TOKEN_KEY = 'kunyu_control_token_v1';
    const LEASE_KEY = 'kunyu_console_tab_control_v2';
    // Non-secret local hint. Authority comes from an HttpOnly proof plus server validation.
    const RETURN_KEY = 'kunyu_director_return_hint_v1:' + location.pathname;
    // Explicit homepage sessions and explicit programme links keep their own lease scope.
    const SESSION = (() => { try { return new URLSearchParams(location.search).get('session') || new URLSearchParams(location.search).get('rundown') || new URLSearchParams(location.search).get('rundown_id') || ''; } catch { return ''; } })();
    let lockOwner = '', unlock = null, nextReturnAt = 0, triedLease = '', returnPending = false;
    let ownTabQueue = Promise.resolve(), ownTabWait = null;
    function readHint() {
        try { return JSON.parse(localStorage.getItem(RETURN_KEY)) || null; } catch { return null; }
    }
    function dropLock() { if (unlock) unlock(); unlock = null; lockOwner = ''; }
    // 'ok' | 'held' | 'unavailable' | 'unsupported'. Keep "held by another
    // document" separate from a failed/cancelled lock request: the former can
    // happen when a duplicated tab inherited the same sessionStorage actor.
    function ownTabExclusive(who) {
        if (lockOwner === who && unlock) return Promise.resolve('ok');
        return new Promise(resolve => {
            navigator.locks.request(RETURN_KEY+':'+who, {ifAvailable:true}, lock => {
                if (!lock) { resolve('held'); return; }
                const previous = unlock;
                lockOwner = who;
                unlock = null;
                if (previous) previous();
                return new Promise(release => { unlock = release; resolve('ok'); });
            }).catch(() => resolve('unavailable'));
        });
    }
    function ownTab(who) {
        if (!who || !navigator.locks) return Promise.resolve('unsupported');
        if (lockOwner === who && unlock) return Promise.resolve('ok');
        if (ownTabWait && ownTabWait.who === who) return ownTabWait.promise;
        const wait = {who, promise: null};
        wait.promise = ownTabQueue.then(() => ownTabExclusive(who)).finally(() => {
            if (ownTabWait === wait) ownTabWait = null;
        });
        ownTabWait = wait;
        ownTabQueue = wait.promise.catch(() => {});
        return wait.promise;
    }
    function forgetHint(hint) {
        if (!hint) return;
        try {
            if (SESSION && hint.session !== SESSION) return;
            const current = readHint();
            if (current?.run === hint.run && current?.id === hint.id && current?.actor === hint.actor &&
                (!SESSION || current?.session === SESSION))
                localStorage.removeItem(RETURN_KEY);
        } catch { /* unavailable */ }
        if (lockOwner === hint.actor) dropLock();
    }
    function rememberHint(lease, live = false) {
        try {
            localStorage.setItem(RETURN_KEY, JSON.stringify({
                actor: lease.actor, id: lease.id, run: lease.control_run, session: SESSION,
                // Only a real server-side live proof may replace the same-tab lease
                // copy on a meeting refresh; a handback-only hint must keep it.
                live: live === true,
            }));
        } catch { /* usual same-tab behavior remains */ }
    }
    const ACTOR_KEY = 'kunyu_show_actor_v1';
    // 与 console.js 一致：会议中租约要覆盖浏览器对后台页定时器的节流。
    // 会议开始前用短租约，遗留标签页最多 30s 就释放播控。
    // 续约间隔必须明显小于各自 TTL；会议开始时立即把短租约升级成长租约。
    const LEASE_TTL_SEC = 300;
    const PRE_MEETING_LEASE_TTL_SEC = 30;
    const RENEW_MS = 60000;
    const PRE_MEETING_RENEW_MS = 10000;
    const RENEW_TICK_MS = 10000;
    const POLL_MS = 2000;

    const listeners = {state: null, status: null};
    let token = '';
    let actor = '';
    let leaseId = '', leaseRun = '', savedLease = null;
    let continuityPending = true, controlVersion = 0;
    let state = null;
    let lastError = '';
    let pending = false, safetyWrite = null;
    let pollTimer = null;
    let renewTimer = null;
    let departed = false;
    let lastRenewAt = 0;
    let stateRequest = null;

    // 编导令牌未配置时，服务端对 /api/show/meeting-session 回 403 director_auth_required。
    // 这是配置状态、不是故障：暂停该接口的轮询（60s 探一次），并在页面给一次可关闭的提示。
    const AUTH_RETRY_MS = 60000;
    let authRequired = false, authProbeAt = 0, authNotice = '';
    let authNoticeEl = null, authNoticeDismissed = false;

    function isDirectorAuthDenied(status, payload) {
        return status === 403 && payload?.code === 'director_auth_required';
    }

    // 浮层只在本页注入，无需改 console-next.html；样式沿用「极简磨砂」：
    // 深色玻璃 + 16px 模糊 + 发丝边 + 大软投影，红色只做一个 5px 状态点。
    function authNoticeElement() {
        if (authNoticeEl && authNoticeEl.isConnected) return authNoticeEl;
        const box = document.createElement('div');
        box.id = 'rehearsalAuthNotice';
        box.dataset.authNotice = 'director_auth_required';
        box.setAttribute('role', 'status');
        box.setAttribute('aria-live', 'polite');
        box.style.cssText = 'position:fixed;top:18px;left:50%;transform:translateX(-50%);z-index:2147482000;'
            + 'display:flex;align-items:center;gap:10px;max-width:min(560px,calc(100vw - 28px));'
            + 'padding:10px 10px 10px 14px;border-radius:16px;color:#f4f5f7;'
            + 'background:rgba(18,20,24,.72);backdrop-filter:blur(16px);-webkit-backdrop-filter:blur(16px);'
            + 'border:1px solid rgba(255,255,255,.14);box-shadow:0 18px 48px rgba(0,0,0,.42);'
            + 'font:13px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans SC",sans-serif';
        const dot = document.createElement('span');
        dot.style.cssText = 'flex:none;width:5px;height:5px;border-radius:50%;background:#d92d20';
        const text = document.createElement('span');
        text.style.cssText = 'flex:1;min-width:0';
        const title = document.createElement('span');
        title.style.cssText = 'display:block;font-weight:600';
        title.textContent = '需配置编导令牌';
        const detail = document.createElement('span');
        detail.style.cssText = 'display:block;color:#b9bdc6';
        detail.textContent = '本场会议节目单读取已暂停，补齐令牌后自动恢复';
        text.append(title, detail);
        const close = document.createElement('button');
        close.type = 'button';
        close.setAttribute('aria-label', '关闭编导令牌提示');
        close.textContent = '×';
        close.style.cssText = 'flex:none;width:24px;height:24px;border:0;border-radius:8px;'
            + 'background:transparent;color:#cfd3da;font:16px/1 sans-serif;cursor:pointer';
        close.onclick = () => { authNoticeDismissed = true; box.hidden = true; };
        box.append(dot, text, close);
        (document.body || document.documentElement).appendChild(box);
        authNoticeEl = box;
        return box;
    }

    function showAuthNotice() {
        authNoticeElement().hidden = authNoticeDismissed;
    }

    function hideAuthNotice() {
        if (authNoticeEl) authNoticeEl.hidden = true;
    }

    function noteAuthRequired(message) {
        authProbeAt = Date.now();
        if (authRequired) return;
        authRequired = true;
        authNotice = message || '服务端未配置编导控制令牌';
        console.info('[rehearsal] 本场节目单读取已暂停：' + authNotice +
            '（补齐令牌后自动恢复；KunyuRehearsal.authRequired === true）');
        showAuthNotice();
        publish();
    }

    function noteAuthGranted() {
        if (!authRequired) return;
        authRequired = false; authProbeAt = 0; authNotice = '';
        authNoticeDismissed = false;
        hideAuthNotice();
        console.info('[rehearsal] 已恢复本场节目单读取');
        publish();
    }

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

    const leaseDeadlines = new WeakMap();
    const tick = () => typeof performance.now === 'function' ? performance.now() : Date.now();
    function validLease(lease) {
        if (!lease) return false;
        const until = leaseDeadlines.get(lease);
        // No usable server timestamp; retain the legacy local-clock comparison.
        return until === undefined ? Number(lease.expires_at) > Date.now() : tick() < until;
    }
    async function api(path, options = {}) {
        const {timeout = 8000, headers = {}, controller = new AbortController(), ...opts} = options;
        const started = tick();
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
                if (isDirectorAuthDenied(response.status, payload)) {
                    noteAuthRequired(payload?.message);
                    err.authRequired = true;
                }
                throw err;
            }
            const snap = payload.data?.state || payload.data;
            const stamp = Number(response.headers?.get?.('X-Kunyu-Server-Time-Ms'));
            // Older app or gateway: HTTP Date is second precision; using its upper
            // bound loses at most 1s, never adds that second to perceived authority.
            const httpDate = Date.parse(response.headers?.get?.('Date') || '');
            const origin = Number.isSafeInteger(stamp) && stamp > 0 ? stamp : httpDate + 999;
            if (snap?.lease && Number.isSafeInteger(origin) && origin > 0) {
                // Anchor before the request to avoid extending authority by network/parse delay.
                const remaining = Number(snap.lease.expires_at) - origin;
                leaseDeadlines.set(snap.lease, started + Math.max(0, remaining));
            }
            if (snap?.lease && snap.preflight?.checks?.some(x => x.id === 'lease' && x.ok === false))
                leaseDeadlines.set(snap.lease, started);
            if (response.headers?.get?.('X-Kunyu-Return-Enabled') === '1') payload.directorReturnEnabled = true;
            if (response.headers?.get?.('X-Kunyu-Live-Return') === '1') payload.liveReturnEnabled = true;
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
                validLease(current) && (savedLease
                    ? !!remembered.run && remembered.run === current.control_run
                    : !remembered.run || remembered.run === current.control_run);
            if (!matches) forgetControl(false);
            else { leaseId = remembered.id; leaseRun = remembered.run; savedLease = null; }
        }
        continuityPending = false;
        // 会议开始/阶段切换后立即核对：会前 30s 短租约不能等 60s 的长间隔再续，
        // 否则租约在续约前过期，页面被动变只读，在途改词播报也会误报环节已变化。
        renewLease(true);
        try {
            listeners.state?.(state);
        } catch (e) {
            console.error('[rehearsal] state handler failed', e);
        }
    }

    function status() {
        // 过期租约只是历史展示：不能算「别人在控制」，否则本页永远接管不了。
        const raw = state?.lease || null;
        const lease = validLease(raw) ? raw : null;
        return {
            connected: !!state, continuityPending: continuityPending || returnPending,
            revision: state?.revision ?? null,
            stageOnline: !!state?.stage?.online,
            stageStale: !!state?.stage?.stale,
            lease: lease,
            leaseId,
            // 只有自己持有租约且未过期才能写，与服务端校验保持一致。
            writable: !!leaseId && !!lease && lease.id === leaseId &&
                validLease(lease),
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
                const payload = await api('./api/show/state');
                // A slow poll cannot undo a confirmed acquire, end or handback.
                if (expected !== controlVersion) return state;
                lastError = '';
                const next = await returningState(payload.data, expected);
                if (expected !== controlVersion) return state;
                // A delayed GET must not replace a newer manual action for the
                // same authority, especially an emergency blackout/mute.
                if (state?.lease?.id && next?.lease?.id === state.lease.id &&
                    next.lease.control_run === state.lease.control_run &&
                    Number.isSafeInteger(next.revision) && Number.isSafeInteger(state.revision) &&
                    next.revision < state.revision) return state;
                setState(next);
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

    async function returningState(snapshot, expected) {
        if (departed) return snapshot;
        const raw = snapshot?.lease, hint = readHint();
        // A committed return may replace an expired lease before its HTTP reply arrives.
        // The ID is a hint only. For the same run+actor ask the ORIGINAL private
        // proof endpoint; a new manual owner, even with the same label, fails there.
        if (!hint || (SESSION && hint.session !== SESSION)) {
            const nav = (() => {
                try { return performance.getEntriesByType?.('navigation')?.[0]?.type || ''; }
                catch { return ''; }
            })();
            if (!hint && !raw && (nav === 'reload' || nav === 'back_forward')
                    && !returnPending && tick() >= nextReturnAt) {
                nextReturnAt = tick() + 8000;
                try {
                    const reply = await api('./api/show/director-return', {method: 'POST',
                        headers: {'X-Kunyu-Director-Return': '1'}});
                    const result = reply.data, lease = result?.state?.lease;
                    if (expected === controlVersion && lease && result.actor
                            && lease.id === result.lease_id) {
                        actor = result.actor;
                        writeStore((k,v)=>sessionStorage.setItem(k,v), ACTOR_KEY, actor);
                        rememberLease(lease.id, lease.control_run);
                        rememberHint(lease, reply.liveReturnEnabled === true);
                        nextReturnAt = 0; returnPending = false;
                        return result.state;
                    }
                } catch (_) { /* no private proof: stay read-only */ }
            }
            returnPending = false;
            if (hint && (!SESSION || hint.session === SESSION)) forgetHint(hint);
            return snapshot;
        }
        if (raw && (hint.run !== raw.control_run || hint.actor !== raw.actor)) {
            returnPending = false; forgetHint(hint); return snapshot;
        }
        if (!raw) {
            const nav = (() => {
                try { return performance.getEntriesByType?.('navigation')?.[0]?.type || ''; }
                catch { return ''; }
            })();
            // A released lease may only be reclaimed by the same tab returning
            // (reload/history), never a brand-new tab after a real close.
            if (nav !== 'reload' && nav !== 'back_forward') { returnPending = false; return snapshot; }
        }
        // The same profile must not silently produce two writable consoles.
        if (await ownTab(hint.actor) !== 'ok') {
            returnPending = false;
            if (savedLease || leaseId) { savedLease=null; rememberLease(''); }
            return snapshot;
        }
        // A lock acquired here is only ours if this document really owns the
        // lease; otherwise a failed/stale private return must not strand it.
        const ownsHintedLease = () => !!(raw && hint.id === raw.id &&
            (leaseId === raw.id || savedLease?.id === raw.id) && actor === raw.actor && validLease(raw));
        const releaseUnbound = () => {
            if (lockOwner === hint.actor && !ownsHintedLease()) dropLock();
        };
        if (departed || expected !== controlVersion) {
            releaseUnbound();
            return snapshot;
        }
        if (ownsHintedLease()) {
            returnPending = false; return snapshot;
        }
        // Without a real live private proof (no-token installs or a pre-meeting
        // handback hint), the private endpoint would reject the request and make
        // the same tab lose control. Keep the authoritative local lease instead.
        if (raw && hint.live !== true) {
            returnPending = false;
            releaseUnbound();
            return snapshot;
        }
        returnPending = true;
        const tried = raw?.id || hint.id;
        if (tick() < nextReturnAt && triedLease === tried) { releaseUnbound(); return snapshot; }
        triedLease = tried; nextReturnAt = tick() + 8000;
        try {
            const reply = await api('./api/show/director-return', {method:'POST', headers:{'X-Kunyu-Director-Return':'1'}});
            const result=reply.data, lease=result?.state?.lease;
            if (expected !== controlVersion || !lease || result.actor !== hint.actor || lease.control_run !== hint.run ||
                lease.id !== result.lease_id) { releaseUnbound(); return snapshot; }
            actor=result.actor; writeStore((k,v)=>sessionStorage.setItem(k,v),ACTOR_KEY,actor);
            rememberLease(lease.id,lease.control_run);
            rememberHint(lease, hint.live === true || reply.liveReturnEnabled === true);
            nextReturnAt=0; returnPending=false;
            return result.state;
        } catch (e) {
            if (e.status === 403 || e.status === 401 || e.status === 404) { returnPending = false; forgetHint(hint); }
            releaseUnbound();
            return snapshot;
        }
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
            if (SESSION && parsed?.session !== SESSION) { forgetControl(false); return; }
            if (parsed?.id && parsed.run && parsed.actor === actor) savedLease = parsed;
        } catch (_) { forgetControl(false); }
    }

    function rememberLease(id, run = '') {
        if ((id || '') !== leaseId) clearPendingNotice();
        leaseId = id || ''; leaseRun = run; savedLease = null;
        writeStore((k, v) => sessionStorage.setItem(k, v), LEASE_KEY,
            leaseId && run ? JSON.stringify({id:leaseId, actor, run, session:SESSION}) : '');
    }
    function clearPendingNotice() {
        const notice = pendingNotice;
        pendingNotice = null;
        if (notice?.controller) {
            try { notice.controller.abort(); } catch (_) { /* already settled */ }
        }
    }

    function forgetControl(notify = true) {
        clearPendingNotice();
        if (notify) { returnPending = false; forgetHint(readHint()); }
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

    // A read started before a failed POST cannot tell us whether it committed.
    async function freshState() {
        if (stateRequest) await stateRequest.catch(() => {});
        return refresh();
    }

    // Guarded show commands are the only ones allowed to change revision.
    // An advance clicked while one is still in flight must wait for its real
    // state instead of posting the stale expected_revision (#982).
    let guardedDepth = 0, guardedFailures = 0;
    function pendingGuarded() { return guardedDepth > 0; }
    function guardedFailureCount() { return guardedFailures; }
    async function settled() {
        do {
            await queue.then(() => {}, () => {});
            if (guardedDepth > 0) await new Promise(resolve => setTimeout(resolve, 0));
        } while (guardedDepth > 0);
    }
    function command(action, args = {}, options = {}) {
        // Only a guarded black-out or long-press panic may race an on-air
        // command. Both POST the observed lease + revision. The server rejects
        // an obsolete request; never rebase a late safety gesture and replay it.
        const cut = action === 'panic' || action === 'program_set' && args.scene === 'blackout';
        if (cut && pending?.output && options.guard && status().writable) {
            if (safetyWrite) return Promise.reject(new Error('正在处理安全操作'));
            controlVersion++; // Retire the older output receipt and any earlier poll.
            safetyWrite = sendCommand(action, args, options, true).finally(() => { safetyWrite = null; });
            return safetyWrite;
        }
        const guarded = !!options.guard;
        if (guarded) guardedDepth++;
        const result = enqueue(() => sendCommand(action, args, options));
        if (guarded) {
            Promise.resolve(result).catch(() => { guardedFailures++; }).finally(() => {
                guardedDepth = Math.max(0, guardedDepth - 1);
            });
        }
        return result;
    }

    // Resolve a relative button press only once earlier commands have settled.
    // It belongs to this lease and this particular TAKE, not the next speaker.
    function plannedProgramPage() {
        return pagePlan?.target ?? (Number(state?.graphic?.program?.page) || 1);
    }
    function turnProgramPage(step) {
        const ref = state?.graphic?.program, epoch = pageEpoch, lease = leaseId;
        if (!status().writable || !['deck', 'material'].includes(ref?.kind) || ![1,-1].includes(step))
            return Promise.reject(new Error('请先接管并上屏文稿或资料'));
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
                const applied = data.state?.graphic?.program;
                if (!applied || applied.id !== ref.id || applied.kind !== ref.kind
                        || Number(applied.page) !== page)
                    throw new Error('翻页回执与目标页不一致');
                return {page, degraded:data.degraded};
            } catch (error) {
                if (pageEpoch === epoch) { pageEpoch++; pagePlan=null; }
                throw error;
            } finally {
                if (--plan.count === 0 && pagePlan === plan) pagePlan = null;
            }
        });
    }

    async function sendCommand(action, args = {}, options = {}, urgent = false) {
        if (!urgent && safetyWrite) await safetyWrite.catch(() => {});
        // Check the operator's snapshot at dispatch, not just at click. A
        // preview queued ahead of TAKE must never substitute itself for it.
        if (options.guard && !options.guard(state, status())) throw new Error('待播或播控已变化，请核对后再操作');
        if (pending && !urgent) throw new Error('上一条命令还在路上');
        if (!state) throw new Error('尚未取到播控状态');
        const expected = controlVersion;
        const id = newCommandId();
        // An on-air/output command can commit while its receipt is still
        // outstanding. Identify that single successor, never any later edit.
        const after = urgent && pending && pending.output && pending.lease === leaseId && pending.revision === state.revision
            ? {command_id: pending.id, revision: pending.revision + 1} : null;
        if (!urgent) pending = {id, lease: leaseId, revision: state.revision,
            output: !!options.guard && ['presenter_set','take','graphic_take','graphic_clear','avatar_start'].includes(action),
            covered: action === 'presenter_set' && args.take_preview === true};
        publish();
        try {
            const bindAction = ['lease_acquire','lease_takeover'].includes(action);
            let bind = bindAction ? await ownTab(actor) : '';
            if (departed || expected !== controlVersion) {
                if (bind === 'ok') dropLock();
                throw new Error('播控状态已变化，请重新确认');
            }
            if (bindAction && navigator.locks && bind === 'held') {
                // A duplicated tab/window inherits the same sessionStorage actor,
                // so the controlling tab holds our lock name. Explicit takeover
                // must not deadlock on that local hint: rotate this tab's actor,
                // then the server's lease_takeover issues a new lease id and the
                // old tab naturally becomes read-only.
                actor = newActor();
                writeStore((k, v) => sessionStorage.setItem(k, v), ACTOR_KEY, actor);
                bind = await ownTab(actor);
                if (departed || expected !== controlVersion) {
                    if (bind === 'ok') dropLock();
                    throw new Error('播控状态已变化，请重新确认');
                }
            }
            if (bindAction && navigator.locks && bind !== 'ok')
                throw new Error('无法取得本标签页播控锁，请刷新后重试');
            const payload = await api('./api/show/command', {
                method: 'POST', headers: {'Content-Type': 'application/json', ...(bind === 'ok' ? {'X-Kunyu-Director-Return':'1'} : {})}, timeout: 12000,
                body: JSON.stringify({
                    command_id: id,
                    ...(after ? {safety_after: after} : {}),
                    actor,
                    action,
                    args,
                    lease_id: leaseId,
                    expected_revision: state.revision,
                }),
            });
            const data = payload.data || {};
            lastError = '';
            if (options.guard) {
                if (expected !== controlVersion || !status().writable || !data.state ||
                        state.revision > data.state.revision) throw new Error('播控状态已变化，请重新核对');
                controlVersion++; // Discard any poll started before this receipt.
            }
            if (action === 'lease_acquire' || action === 'lease_takeover') {
                if (expected !== controlVersion) throw new Error('播控状态已变化，请重新确认');
                if (data.lease_id) { controlVersion++; rememberLease(data.lease_id, data.state?.lease?.control_run); }
                if (payload.directorReturnEnabled && data.state?.lease)
                    rememberHint(data.state.lease, payload.liveReturnEnabled === true);
                else if (bind === 'ok') dropLock();
                if (leaseId) lastRenewAt = Date.now();
            } else if (action === 'lease_renew') {
                // An older poll must not replace an acknowledged extension. A late
                // renewal response cannot resurrect a lease after local handback.
                if (expected !== controlVersion) return data;
                controlVersion++;
                lastRenewAt = Date.now();
            } else if (action === 'lease_release') {
                forgetHint(readHint()); forgetControl(false); dropLock();
            }
            if (data.state) setState(data.state);
            else refresh().catch(() => {});
            publish();
            return data;
        } catch (err) {
            if (options.guard && expected !== controlVersion) throw err;
            fail(err);
            // 409 = 别人先改了或租约过期：重新取权威状态，避免继续拿旧 revision 重试。
            if (err.status === 409) refresh().catch(() => {});
            throw err;
        } finally {
            if (!urgent) pending = false;
            publish();
        }
    }

    function meetingRunning() {
        return state?.meeting?.running === true;
    }

    function leaseTtlSec() {
        return meetingRunning() ? LEASE_TTL_SEC : PRE_MEETING_LEASE_TTL_SEC;
    }

    function leaseRemainingMs() {
        const lease = state?.lease;
        if (!lease) return null;
        const until = leaseDeadlines.get(lease);
        if (until !== undefined) return until - tick();
        const expires = Number(lease.expires_at);
        return Number.isFinite(expires) ? expires - Date.now() : null;
    }

    function renewDue(onlyShort) {
        const interval = meetingRunning() ? RENEW_MS : PRE_MEETING_RENEW_MS;
        if (!onlyShort && Date.now() - lastRenewAt >= interval) return true;
        const remaining = leaseRemainingMs();
        // 会前拿到的短租约只剩十几秒，开会后必须先升级 TTL，而不是干等 RENEW_MS。
        return remaining !== null && remaining <= leaseTtlSec() * 1000 - interval;
    }

    function currentPlan() {
        try {
            const plan = window.__kunyuStageTarget?.() ||
                new URLSearchParams(location.search).get('session') || '';
            return String(plan).trim().slice(0, 128);
        } catch (_) { return ''; }
    }
    function leaseArgs(extra = {}) {
        const plan = currentPlan();
        return plan ? { ...extra, rundown_id: plan } : { ...extra };
    }

    function renewLease(onlyShort = false) {
        // A background director still owns the room while a meeting is
        // running. Never acquire or resume here. Before a meeting starts
        // a hidden/forgotten tab must let its short lease expire instead
        // of blocking a new console forever. The server rejects expired
        // leases and any intervening handoff.
        if (departed || !status().writable || pending) return false;
        if (document.hidden && !meetingRunning()) return false;
        if (!renewDue(onlyShort)) return false;
        lastRenewAt = Date.now();
        command('lease_renew', leaseArgs({ttl_sec: leaseTtlSec()})).catch(() => {});
        return true;
    }

    function acquire() {
        return command('lease_acquire', leaseArgs({ttl_sec: leaseTtlSec()}));
    }

    function release() {
        return command('lease_release', {});
    }

    // 交接：需要明确知道当前持有者租约 id，服务端据此拒绝被抢跑。
    function takeover() {
        const current = state?.lease?.id;
        if (!current) return acquire();
        return command('lease_takeover', leaseArgs({expected_lease_id: current, ttl_sec: leaseTtlSec()}));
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

    async function getMeetingSession() {
        // 无令牌时不再每轮打 403：首次 403 后静默，60s 探一次，令牌补齐即恢复。
        if (authRequired && Date.now() - authProbeAt < AUTH_RETRY_MS) {
            const err = new Error('编导令牌未配置，已暂停读取本场节目单');
            err.status = 403;
            err.code = 'director_auth_required';
            err.authRequired = true;
            throw err;
        }
        const data = (await api('./api/show/meeting-session')).data;
        noteAuthGranted();
        return data;
    }
    async function saveMeetingPlan(meeting_key,expected_version,rundown_id,plan) {
        if (!status().writable) throw new Error('请先接管播控');
        return (await api('./api/show/meeting-session',{method:'PUT',
            headers:{'Content-Type':'application/json','X-Show-Actor':actor},
            body:JSON.stringify({meeting_key,expected_version,actor,lease_id:leaseId,rundown_id,plan})})).data;
    }
    // 资料检索走私用查询，不需要租约；结果只进待播。
    async function materials(question, pack) {
        const query = pack ? '?pack=' + encodeURIComponent(pack) : '';
        const payload = await api('./api/show/materials' + query, {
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
        const payload = await api('./api/show/audio', {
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
    let pendingNotice = null;
    async function prepareStageNotice(controller) {
        const st = status();
        if (!st.writable || !st.stageOnline || !state || state.audio?.muted || pendingNotice) return false;
        const lease = leaseId;
        // Server owns the single fixed phrase and voice. No playable ID is issued.
        const reply = await api('./api/show/stage-audio/preset', {
            method: 'POST', timeout: 35000,
            headers: {'X-Show-Lease':lease, 'X-Show-Revision':String(state.revision)},
            ...(controller ? {controller} : {}),
        });
        return reply.data?.prepared === true && status().writable && lease === leaseId;
    }

    async function stageAudio(input, {stop = false} = {}) {
        if (!status().writable || !state) throw new Error('请先接管播控');
        if (!stop && pendingNotice?.lease !== leaseId) clearPendingNotice();
        if (!stop && pendingNotice) throw new Error('上一条语音提醒还在路上，请等待确认或先停止');
        // A stop during upload/synthesis targets only that request, even when
        // the proxy forwards it first. Idle stop retains the legacy stage scope.
        let notice = stop ? pendingNotice : {
            id:'notice:' + newCommandId(), lease:leaseId, controller:new AbortController()
        };
        if (notice && notice.lease !== leaseId) {
            if (!stop) throw new Error('播控已交接，请核实大屏状态');
            // A lease handoff must not deadlock the fallback stage-wide stop.
            clearPendingNotice();
            notice = null;
        }
        const headers = {
            'X-Show-Actor': actor,
            'X-Show-Lease': leaseId,
            'X-Show-Revision': String(state.revision),
            'X-Show-Command-Id': notice?.id || newCommandId(),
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
        if (!stop) pendingNotice = notice;
        try {
            const reply = await api(path, {method: 'POST', headers, body, timeout: stop ? 7000 : 45000,
                controller:stop ? undefined : notice.controller});
            // Only a stage ACK is success; aborting fetch alone can't retract audio.
            if (stop && reply.data?.stopped === true) notice?.controller.abort();
            if (!status().writable || leaseId !== headers['X-Show-Lease'])
                throw new Error('播控权已变化，请先接管播控');
            return reply.data;
        } finally {
            if (pendingNotice === notice && (!stop || notice?.controller.signal.aborted)) pendingNotice = null;
            refresh().catch(() => {});
        }
    }

    function start(handlers = {}) {
        listeners.state = handlers.onState || null;
        listeners.status = handlers.onStatus || null;
        token = new URLSearchParams(location.search).get('token') ||
            readStore((k) => localStorage.getItem(k), TOKEN_KEY);
        if (token) noteAuthGranted();
        actor = readStore((k) => sessionStorage.getItem(k), ACTOR_KEY) || newActor();
        writeStore((k, v) => sessionStorage.setItem(k, v), ACTOR_KEY, actor);
        leaseFrom(readStore((k) => sessionStorage.getItem(k), LEASE_KEY));
        refresh().catch(() => {});
        // The director prepares one selected line on demand. Avoid competing batch jobs.
        clearInterval(pollTimer);
        pollTimer = setInterval(() => { if (!document.hidden) refresh().catch(() => {}); }, POLL_MS);
        clearInterval(renewTimer);
        renewTimer = setInterval(renewLease, RENEW_TICK_MS);
        document.addEventListener('visibilitychange', () => {
            if (document.hidden) return;
            // 回到前台后先取权威状态；仍持有可写租约就立即续约，不等下一个 tick。
            refresh().then(() => {
                if (document.hidden || !status().writable || pending) return;
                lastRenewAt = Date.now();
                command('lease_renew', leaseArgs({ttl_sec: leaseTtlSec()})).catch(() => {});
            }).catch(() => {});
        });
        window.addEventListener('pagehide', (event) => {
            departed = true;
            // bfcache restores the same page state: keep the lease, hint and lock.
            if (event?.persisted === true) return;
            try {
                const st = status(), live = state;
                const owns = st.writable && leaseId && live && Number.isSafeInteger(live.revision) && typeof fetch === 'function';
                const hint = readHint();
                const privateHint = owns && hint && hint.id === leaseId && hint.actor === actor &&
                    (!SESSION || hint.session === SESSION);
                if (owns) {
                    if (meetingRunning()) {
                        // Live meeting: keep the public lease. Drop the copyable
                        // local lease only when the server issued a real live
                        // proof; otherwise a reload must reuse the same-tab copy.
                        if (privateHint && hint.live === true) forgetControl(false);
                    } else if (privateHint && typeof fetch === 'function') {
                        // Pre-meeting close: release the public lease immediately and
                        // keep the HttpOnly handback proof for a same-tab reload.
                        const release = {
                            command_id: newCommandId(), actor, action: 'lease_release',
                            args: {unload: true},
                            lease_id: leaseId, expected_revision: live.revision,
                        };
                        forgetControl(false);
                        fetch('./api/show/director-unload', {
                            method: 'POST', keepalive: true, cache: 'no-store',
                            headers: {'Content-Type': 'application/json',
                                'X-Kunyu-Director-Return': '1',
                                ...(token ? {'X-Control-Token': token} : {})},
                            body: JSON.stringify(release),
                        }).catch(() => {});
                    } else if (typeof fetch === 'function') {
                        const release = {
                            command_id: newCommandId(), actor, action: 'lease_release',
                            args: {unload: true},
                            lease_id: leaseId, expected_revision: live.revision,
                        };
                        const headers = {'Content-Type': 'application/json',
                            'X-Kunyu-Director-Return': '1',
                            ...(token ? {'X-Control-Token': token} : {})};
                        forgetHint(hint); forgetControl(false);
                        fetch('./api/show/command', {
                            method: 'POST', keepalive: true, cache: 'no-store',
                            headers, body: JSON.stringify(release),
                        }).catch(() => {});
                    }
                }
            } catch (_) { /* pagehide must never throw */ }
            dropLock();
        });
        window.addEventListener('pageshow', () => { departed = false; refresh().catch(() => {}); });
        window.addEventListener('online', () => refresh().catch(() => {}));
        // Live meetings keep the lease for private continuation; a pre-meeting close
        // releases immediately, and a closed controller still expires under the server TTL.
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

    // 令牌后补（另一标签页写入 localStorage）立即生效并恢复读取；同页写入后刷新即可。
    window.addEventListener('storage', (event) => {
        if (event.key !== TOKEN_KEY && event.key !== null) return;
        const fresh = readStore((k) => localStorage.getItem(k), TOKEN_KEY);
        if (fresh === token) return;
        token = fresh;
        if (token) noteAuthGranted();
        try { document.dispatchEvent(new Event('kunyu:control-token-changed')); } catch (e) { /* ignore */ }
        if (state) refresh().catch(() => {});
    });

    window.KunyuRehearsal = {
        // requested 用来区分「没带参数」和「带了但被主机策略拦下」，页面据此提示。
        requested,
        blocked: requested && !allowed,
        enabled: requested && allowed,
        getMeetingSession, saveMeetingPlan,
        start, stop, refresh, freshState, acquire, takeover, release, forgetControl, command, turnProgramPage, plannedProgramPage, post, materials, uploadAudio, stageAudio, prepareStageNotice, status,
        pendingGuarded, guardedFailureCount, settled,
        openingActor: () => status().writable ? actor : '',
        get state() {
            return state;
        },
        // 只读：编导令牌缺失（服务端 403 director_auth_required）时页面可据此提示。
        get authRequired() {
            return authRequired;
        },
        get sessionAuthRequired() {
            return authRequired;
        },
        get authRequiredNotice() {
            return authNotice;
        },
    };
})();
