/* ══ #343 手机端会中控制条 + 底部发言记录抽屉（主持页）══════════════
   纯前端：复用现有 /api/host/{advance,interrupt,stop} 与 status 轮询状态，
   不维护第二份会议状态。桌面宽度不启用底栏，原「会议记录」卡留在右栏。 */
(function () {
    'use strict';

    const MQ = window.matchMedia('(max-width: 820px)');
    const bar = document.getElementById('hostMobileBar');
    const statusBtn = document.getElementById('hostMobileStatus');
    const stateEl = document.getElementById('hostMobileState');
    const cueEl = document.getElementById('hostMobileCue');
    const feedbackEl = document.getElementById('hostMobileFeedback');
    const interruptBtn = document.getElementById('hostMobileInterrupt');
    const advanceBtn = document.getElementById('hostMobileAdvance');
    const endBtn = document.getElementById('hostMobileEnd');
    const drawer = document.getElementById('hostMobileDrawer');
    const drawerBody = document.getElementById('hostMobileDrawerBody');
    const drawerClose = document.getElementById('hostMobileDrawerClose');
    const drawerGrip = document.getElementById('hostMobileDrawerGrip');
    const drawerCaption = document.getElementById('hostMobileCaption');
    if (!bar || !statusBtn || !stateEl || !cueEl || !drawer || !drawerBody) return;

    let latestData = {};
    let latestBrain = null;
    let barVisible = false;
    let advancePending = false;
    let interruptPending = false;
    let feedbackTimer = null;
    let feedback = { text: '', until: 0, error: false };
    let interruptHoldUntil = 0;
    let drawerOpen = false;
    let drawerReturnFocus = null;

    // 原「会议记录」卡（含发言记录/主持日志与计数）整卡搬进抽屉，避免复制一份列表状态。
    const recordCard = document.getElementById('transcript')?.closest('.kt-card') || null;
    const recordHome = recordCard ? { parent: recordCard.parentNode, next: recordCard.nextSibling } : null;

    function hhmmss(seconds) {
        const s = Math.max(0, Math.floor(Number(seconds) || 0));
        const h = Math.floor(s / 3600);
        const m = Math.floor((s % 3600) / 60);
        const ss = String(s % 60).padStart(2, '0');
        return h ? (h + ':' + String(m).padStart(2, '0') + ':' + ss) : (String(m).padStart(2, '0') + ':' + ss);
    }

    function elapsedText(data, brain) {
        const started = Number((brain && brain.started_at) || (data && data.started_at) || 0);
        if (!started) return '';
        return hhmmss(Date.now() / 1000 - started);
    }

    function stateText() {
        const now = Date.now();
        if (now < interruptHoldUntil) return '已打断，等待续播';
        const data = latestData || {};
        const brain = latestBrain;
        let label = '正在听会';
        if (brain && brain.state === 'closing') label = '正在收尾';
        else if (!data.running) label = '听会中断';
        else if (data.capture === 'none') label = '仅播放';
        else if (brain && brain.speaking) label = '正在播报';
        const elapsed = elapsedText(data, brain);
        return elapsed ? (label + ' · ' + elapsed) : label;
    }

    function currentCue(brain) {
        const b = brain || latestBrain;
        if (!b) return '会议进行中';
        if (b.state === 'closed') return '本场会议已结束';
        const agenda = Array.isArray(b.agenda) ? b.agenda : [];
        const index = Number(b.current);
        if (Number.isFinite(index) && index >= 0 && index < agenda.length) {
            const item = agenda[index] || {};
            return '第 ' + (index + 1) + '/' + agenda.length + ' 项 · ' + (item.title || '未命名议程');
        }
        if (b.state === 'discussing') return '议程已结束';
        return '会议进行中';
    }

    function render() {
        const text = stateText();
        stateEl.textContent = text;
        stateEl.classList.toggle('is-live', !!(latestData && latestData.running));
        cueEl.textContent = currentCue();
        const label = '打开发言记录：' + text + '，' + cueEl.textContent;
        statusBtn.setAttribute('aria-label', label);
        statusBtn.setAttribute('aria-expanded', drawerOpen ? 'true' : 'false');
        if (feedbackTimer && Date.now() >= feedback.until) {
            clearTimeout(feedbackTimer);
            feedbackTimer = null;
            hideFeedback();
        }
    }

    function showFeedback(text, ms, error) {
        if (!feedbackEl) return;
        feedback = { text: text, until: Date.now() + ms, error: !!error };
        feedbackEl.textContent = text;
        feedbackEl.hidden = false;
        feedbackEl.classList.toggle('is-error', !!error);
        requestAnimationFrame(function () { feedbackEl.classList.add('is-visible'); });
        clearTimeout(feedbackTimer);
        feedbackTimer = setTimeout(hideFeedback, ms);
        render();
    }

    function hideFeedback() {
        if (!feedbackEl) return;
        feedbackEl.classList.remove('is-visible');
        feedbackEl.hidden = true;
        feedback = { text: '', until: 0, error: false };
    }

    function setBarVisible(visible) {
        const show = !!visible && MQ.matches;
        if (show === barVisible) {
            // 状态仍要刷新（轮询每秒更新文案）。
            if (show) render();
            return;
        }
        barVisible = show;
        bar.hidden = !show;
        document.body.classList.toggle('has-mobile-bar', show);
        if (!show) closeDrawer(false);
        placeRecordCard();
        if (show) render();
    }

    function sync(data, brain) {
        latestData = data || {};
        latestBrain = brain || null;
        const live = !!latestData.running && !!latestBrain && latestBrain.state !== 'closed';
        setBarVisible(live);
    }

    // ── 抽屉：底部半屏，底边停在操作条上方；可按钮关闭、可下滑关闭 ──
    function updateDrawerCaption() {
        if (!drawerCaption) return;
        const finalEl = document.getElementById('captionFinal');
        const partialEl = document.getElementById('captionPartial');
        const finalText = finalEl ? finalEl.textContent.trim() : '';
        const partialText = partialEl ? partialEl.textContent.trim() : '';
        const text = [finalText, partialText].filter(Boolean).join(' ');
        drawerCaption.textContent = text || '暂无发言字幕';
    }

    function openDrawer() {
        if (!MQ.matches || drawerOpen) return;
        drawerOpen = true;
        drawerReturnFocus = document.activeElement;
        drawer.classList.add('is-open');
        drawer.setAttribute('aria-hidden', 'false');
        statusBtn.setAttribute('aria-expanded', 'true');
        updateDrawerCaption();
        if (drawerClose) requestAnimationFrame(function () { try { drawerClose.focus({ preventScroll: true }); } catch (e) {} });
    }

    function closeDrawer(restoreFocus) {
        if (!drawerOpen) return;
        drawerOpen = false;
        drawer.classList.remove('is-open', 'is-dragging');
        drawer.setAttribute('aria-hidden', 'true');
        statusBtn.setAttribute('aria-expanded', 'false');
        const panel = drawer.querySelector('.host-mobile-drawer-panel');
        if (panel) { panel.style.transform = ''; panel.style.transition = ''; }
        if (restoreFocus !== false) {
            const target = (drawerReturnFocus && drawerReturnFocus.focus) ? drawerReturnFocus : statusBtn;
            try { target.focus({ preventScroll: true }); } catch (e) {}
        }
        drawerReturnFocus = null;
    }

    function placeRecordCard() {
        if (!recordCard) return;
        if (MQ.matches && barVisible) {
            recordCard.classList.add('host-mobile-records');
            if (recordCard.parentNode !== drawerBody) drawerBody.appendChild(recordCard);
        } else {
            recordCard.classList.remove('host-mobile-records');
            if (recordHome && recordHome.parent && recordCard.parentNode !== recordHome.parent) {
                recordHome.parent.insertBefore(recordCard, recordHome.next);
            }
        }
    }

    if (recordCard) {
        const stageCaption = document.getElementById('stageCaption');
        if (stageCaption && window.MutationObserver) {
            new MutationObserver(updateDrawerCaption).observe(stageCaption, {
                childList: true, subtree: true, characterData: true,
            });
        }
    }

    statusBtn.addEventListener('click', function () {
        if (drawerOpen) closeDrawer();
        else openDrawer();
    });
    if (drawerClose) drawerClose.addEventListener('click', function () { closeDrawer(); });
    const backdrop = drawer.querySelector('.host-mobile-drawer-backdrop');
    if (backdrop) backdrop.addEventListener('click', function () { closeDrawer(); });
    document.addEventListener('keydown', function (e) {
        if (e.key === 'Escape' && drawerOpen) {
            e.preventDefault();
            closeDrawer();
        }
    });

    // 下滑关闭：拖把手向下超过 72px 即关闭，否则弹回。
    let drag = null;
    if (drawerGrip) {
        const panel = drawer.querySelector('.host-mobile-drawer-panel');
        drawerGrip.addEventListener('pointerdown', function (e) {
            if (!drawerOpen) return;
            if (e.pointerType === 'mouse' && e.button !== 0) return;
            if (!panel) return;
            drag = { id: e.pointerId, y: e.clientY, dy: 0 };
            drawer.classList.add('is-dragging');
            try { drawerGrip.setPointerCapture(e.pointerId); } catch (err) {}
            e.preventDefault();
        });
        drawerGrip.addEventListener('pointermove', function (e) {
            if (!drag || e.pointerId !== drag.id || !panel) return;
            drag.dy = Math.max(0, e.clientY - drag.y);
            panel.style.transform = 'translateY(' + drag.dy + 'px)';
        });
        const finish = function (commit) {
            if (!drag || !panel) return;
            const dy = drag.dy;
            drag = null;
            drawer.classList.remove('is-dragging');
            if (commit && dy > 72) closeDrawer();
            else panel.style.transform = '';
        };
        drawerGrip.addEventListener('pointerup', function () { finish(true); });
        drawerGrip.addEventListener('pointercancel', function () { finish(false); });
    }

    function setBusy(btn, busy, busyText) {
        if (!btn) return;
        btn.disabled = busy;
        const label = btn.querySelector('.hmb-btn-label');
        if (!label) return;
        if (!btn.dataset.label) btn.dataset.label = label.textContent;
        label.textContent = busy ? busyText : btn.dataset.label;
    }

    async function advanceFromBar() {
        if (advancePending) return;
        if (!latestData || !latestData.running) {
            showFeedback('会议未在听会，无法推进', 3200, true);
            return;
        }
        advancePending = true;
        setBusy(advanceBtn, true, '推进中');
        try {
            const resp = await fetch('/api/host/advance', { method: 'POST' });
            let payload = {};
            try { payload = await resp.json(); } catch (e) {}
            if (!resp.ok || payload.code !== 0) throw new Error(payload.message || 'advance failed');
            if (payload.data) {
                if (typeof window.renderStatus === 'function') window.renderStatus(payload.data);
                else sync(payload.data, payload.data.brain || null);
            }
            const brain = (payload.data && payload.data.brain) || latestBrain;
            const agenda = (brain && brain.agenda) || [];
            const index = Number(brain && brain.current);
            const title = (Number.isFinite(index) && agenda[index] && agenda[index].title) || '下一项';
            showFeedback('已推进：' + title, 3200);
        } catch (e) {
            showFeedback(e && e.message && e.message !== 'advance failed' ? e.message : '没推进成功，请再点一次', 4000, true);
        } finally {
            advancePending = false;
            setBusy(advanceBtn, false);
        }
    }

    async function interruptFromBar() {
        if (interruptPending) return;
        interruptPending = true;
        setBusy(interruptBtn, true, '打断中');
        try {
            const resp = await fetch('/api/host/interrupt', { method: 'POST' });
            if (!resp.ok) throw new Error('interrupt failed');
            interruptHoldUntil = Date.now() + 3000;
            showFeedback('已打断，等待续播', 3400);
        } catch (e) {
            showFeedback('没打断成功，请再点一次', 4000, true);
        } finally {
            interruptPending = false;
            setBusy(interruptBtn, false);
            render();
        }
    }

    function endFromBar() {
        if (typeof window.stopHost === 'function') window.stopHost();
        else if (typeof window.openStopConfirm === 'function') window.openStopConfirm();
    }

    if (interruptBtn) interruptBtn.addEventListener('click', interruptFromBar);
    if (advanceBtn) advanceBtn.addEventListener('click', advanceFromBar);
    if (endBtn) endBtn.addEventListener('click', endFromBar);

    MQ.addEventListener('change', function () {
        if (!MQ.matches) closeDrawer(false);
        sync(latestData, latestBrain);
        placeRecordCard();
    });

    // 首屏状态可能已由页内 refreshStatus 写入；加载完成后再同步一次。
    placeRecordCard();
    try {
        if (typeof lastStatusData !== 'undefined') sync(lastStatusData || {}, lastBrain || null);
    } catch (e) {}

    window.KunyuHostMobile = {
        sync: sync,
        openDrawer: openDrawer,
        closeDrawer: closeDrawer,
        isDrawerOpen: function () { return drawerOpen; },
        isMobile: function () { return MQ.matches; },
    };
})();
