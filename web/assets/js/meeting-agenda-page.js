(function () {
    'use strict';
    const ui = document.getElementById('meetingAgendaDesk');
    const status = document.getElementById('agendaAudioStatus');
    const audio = document.getElementById('agendaAudio');
    const theme = document.getElementById('agendaTheme');
    let active = null;
    const embedded = new URLSearchParams(location.search).get('embedded') === '1' && window.parent !== window;
    if (embedded) document.body.classList.add('agenda-embedded');
    if (embedded) {
        /* 内嵌时把内容高度回传父页，让 iframe 自适应，避免内层滚动条。 */
        const reportHeight = () => {
            if (window.parent === window) return;
            const h = Math.max(document.body.scrollHeight, document.documentElement.scrollHeight);
            window.parent.postMessage({ type: 'kunyu-agenda-height', height: h }, '*');
        };
        window.addEventListener('load', reportHeight);
        if (window.ResizeObserver) new ResizeObserver(reportHeight).observe(document.body);
        reportHeight();
    }

    function applyTheme(value) {
        if (value !== 'dark' && value !== 'light') return;
        document.documentElement.dataset.theme = value;
        theme.textContent = value === 'dark' ? '切换浅色' : '切换深色';
    }
    theme.addEventListener('click', () => applyTheme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark'));
    const synth = window.speechSynthesis;
    function localVoice() {
        return synth?.getVoices().find(voice => voice.localService === true && /^zh(?:-|_|$)/i.test(voice.lang));
    }
    synth?.getVoices();
    audio.addEventListener('change', () => {
        status.textContent = audio.checked
            ? (localVoice() ? '已选择本机中文语音。' : '未找到本机中文语音，将静音演练。')
            : '默认静音，按串词模拟推进。';
    });

    function createController(mode, onState) {
        if (mode !== 'rehearsal') throw new Error('此工作区只支持隔离彩排。');
        const voice = audio.checked ? localVoice() : null;
        let pending = null;
        function speak({ text, signal, commandId }) {
            return new Promise((resolve, reject) => {
                if (signal.aborted) { reject(new Error('彩排已停止。')); return; }
                const synthesize = Boolean(voice && window.SpeechSynthesisUtterance);
                let timer = null;
                let utterance = null;
                const finish = (error) => {
                    signal.removeEventListener('abort', abort);
                    clearTimeout(timer);
                    if (pending?.commandId === commandId) pending = null;
                    if (utterance) { utterance.onend = null; utterance.onerror = null; }
                    if (error) reject(error);
                    else resolve({ completed: true, commandId });
                };
                const abort = () => {
                    finish(new Error('彩排已停止。'));
                    if (synthesize) synth.cancel();
                };
                pending = { commandId, abort };
                signal.addEventListener('abort', abort, { once: true });
                if (!synthesize) {
                    status.textContent = audio.checked ? '没有本机中文语音，正在静音演练。' : '正在静音演练。';
                    timer = setTimeout(() => finish(), Math.min(2200, Math.max(350, String(text).length * 40)));
                    return;
                }
                status.textContent = '正在播放本机中文语音。';
                utterance = new SpeechSynthesisUtterance(text);
                utterance.lang = voice.lang;
                utterance.voice = voice;
                utterance.onend = () => finish();
                utterance.onerror = () => finish(new Error('本机语音未完成，已停止自动串讲。'));
                timer = setTimeout(() => {
                    finish(new Error('未收到本机语音完成信号，已停止。'));
                    synth.cancel();
                }, Math.max(20000, String(text).length * 600));
                try { synth.speak(utterance); }
                catch (error) { finish(error); }
            });
        }
        function stop({ commandId }) {
            if (pending?.commandId === commandId) pending.abort();
            status.textContent = '本机彩排已停，等待人工操作。';
            return { stopped: true, commandId };
        }
        const runner = KunyuMeetingAgenda.createRunner({
            guard: () => !document.hidden,
            speak, stop,
            onState: (state) => {
                const phase = state.phase;
                audio.disabled = ['running', 'waiting', 'taken-over'].includes(phase);
                onState(state);
            }
        });
        active = runner;
        return runner;
    }

    function pause(why) {
        if (!active) return;
        const state = active.getState();
        if (['running', 'waiting'].includes(state.phase)) active.takeover(why);
    }
    document.addEventListener('visibilitychange', () => { if (document.hidden) pause('彩排窗口已切到后台。'); });
    window.addEventListener('pagehide', () => pause('彩排页面已关闭。'));
    if (embedded) window.addEventListener('message', event => {
        if (event.source !== window.parent || !event.data) return;
        if (event.data.type === 'kunyu-agenda-theme') applyTheme(event.data.theme);
        if (event.data.type === 'kunyu-agenda-pause') pause('议程面板已折叠。');
    });
    if (window.KunyuMeetingAgendaDesk && window.KunyuMeetingAgenda) {
        try {
            const fragment = embedded && location.hash.startsWith('#plan=') ? location.hash.slice(6) : '';
            const initialCues = fragment ? KunyuKickoffCore.importPlan(decodeURIComponent(fragment)) : undefined;
            KunyuMeetingAgendaDesk.mount(ui, { createController, initialCues });
            if (initialCues) status.textContent = '已载入 ' + initialCues.length + ' 个环节，尚未开始。';
        } catch (err) { ui.textContent = '无法载入议程：' + err.message; }
    } else {
        ui.textContent = '议程组件未能加载，请刷新页面。';
    }
}());
