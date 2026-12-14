// Shared by the two standalone voice managers. No product token or TTS credentials here.
const voiceEngine = (() => {
    'use strict';
    const input = document.getElementById('serverUrl');
    const note = document.getElementById('voiceConnectionNote');
    const zh = document.documentElement.lang.startsWith('zh');
    const msg = (cn, en) => zh ? cn : en;
    const mount = new URL('../', location.href).pathname;
    const local = location.hostname ? 'http://' + location.hostname + ':8002' : '';
    let connected = '', probeId = 0;

    // Accept only an explicit HTTP(S) URL or a root-relative path. Do not pass
    // credentials, query parameters or fragments on to another operation.
    function parse(raw) {
        const text = typeof raw === 'string' ? raw.trim() : '';
        if (!/^(?:https?:\/\/[^/]|\/(?!\/))/i.test(text) || /[\s\\?#]/.test(text)) return null;
        try {
            const url = new URL(text, location.origin);
            if (!/^https?:$/.test(url.protocol) || url.username || url.password) return null;
            return url;
        } catch (_) { return null; }
    }

    function getBaseUrl() {
        const url = parse(input.value);
        return url ? url.href.replace(/\/+$/, '') : '';
    }

    function reset(message) {
        connected = '';
        setServerStatus(false);
        note.textContent = message;
        document.getElementById('btnUpload').disabled = true;
        document.getElementById('btnSynthesize').disabled = true;
        document.getElementById('voiceListContainer').textContent = message;
        document.getElementById('voiceCount').textContent = msg('0 个语音', '0 voices');
        populateVoiceSelect({});
    }

    function loadConfig() {
        const injected = document.querySelector('meta[name="kunyu-tts-base"]');
        const relay = parse(injected ? injected.content : mount + '_tts');
        if (injected || mount !== '/') {
            // The relay owns this mount. Never inherit a LAN address, an old
            // adapter or a cross-origin URL from a bookmark or shared storage.
            input.value = relay && relay.origin === location.origin &&
                relay.pathname.replace(/\/+$/, '') === mount + '_tts' ? mount + '_tts' : '';
        } else {
            let saved;
            try { saved = JSON.parse(localStorage.getItem('tts_config'))?.serverUrl; }
            catch (_) { /* Private browsing or a damaged legacy setting. */ }
            const url = parse(saved);
            const oldAdapter = url && url.pathname === '/' &&
                (url.origin === location.origin || (url.hostname === location.hostname && url.port === '8010'));
            input.value = url && !oldAdapter && url.port !== '8091' ? saved.trim() : local;
        }
        input.addEventListener('input', () => {
            ++probeId;
            reset(msg('地址已更改，请重新连接。', 'Address changed. Test the connection again.'));
        });
    }

    function saveConfig() {
        if (mount !== '/' || document.querySelector('meta[name="kunyu-tts-base"]')) {
            note.textContent = msg('此入口使用独立地址，不会覆盖本机配置。', 'This relay does not change your local settings.');
            return;
        }
        if (!connected || connected !== getBaseUrl()) {
            note.textContent = msg('连接成功后才能保存地址。', 'Test the connection before saving.');
            return;
        }
        try {
            localStorage.setItem('tts_config', JSON.stringify({serverUrl: input.value.trim()}));
            note.textContent = msg('配置已保存到本机。', 'Configuration saved locally.');
        } catch (_) {
            note.textContent = msg('浏览器未允许保存配置。', 'Storage is unavailable in this browser.');
        }
    }

    function ttsFetch(url, opts = {}) {
        // An empty/edited address must never turn a write into a site-root request.
        if (!connected || connected !== getBaseUrl() || !url.startsWith(connected + '/v1/audio/')) {
            throw new Error(msg('请先连接音色服务。', 'Connect to the voice service first.'));
        }
        return request(url, opts);
    }

    function request(url, opts = {}) {
        const signal = window.AbortSignal?.timeout?.(30000);
        return fetch(url, {...opts, signal, redirect: 'error', cache: 'no-store'});
    }

    function validCatalogue(data) {
        const names = data?.voices, records = data?.uploaded_voices;
        const name = value => typeof value === 'string' && value.trim();
        return !data?.error && data?.success !== false &&
            (Array.isArray(names) || Array.isArray(records)) &&
            (names == null || (Array.isArray(names) && names.every(name))) &&
            (records == null || (Array.isArray(records) && records.every(item => name(item?.name))));
    }

    function failure(err, base) {
        const status = err.status;
        if (status === 401 || status === 403) {
            return msg('无权访问音色服务，请重新登录后重试。', 'Access denied. Sign in and retry.') + ' (HTTP ' + status + ')';
        }
        if (status) return msg('音色服务不可用，请检查地址或稍后重试。', 'Voice service unavailable. Check the address or retry.') + ' (HTTP ' + status + ')';
        if (err.name === 'TimeoutError') return msg('连接超时，请稍后重试。', 'Connection timed out. Retry later.');
        if (err instanceof TypeError && location.protocol === 'https:' && base.startsWith('http:')) {
            return msg('无法连接，浏览器可能拦截了 HTTP 请求。请使用 HTTPS 音色服务或同源代理。',
                'The browser may have blocked HTTP. Use an HTTPS voice service or a same-origin relay.');
        }
        return msg('未获取到有效音色列表，请检查服务地址后重试。', 'No valid voice list. Check the service address and retry.');
    }

    async function probe(silent) {
        const base = getBaseUrl();
        const id = ++probeId;
        const current = () => id === probeId && base === getBaseUrl();
        if (!base) {
            reset(msg('请输入有效的音色服务地址。', 'Enter a valid voice service address.'));
            return;
        }
        if (silent && base !== local && new URL(base).origin !== location.origin) {
            reset(msg('请确认保存的服务器地址，再点「连接测试」。', 'Confirm the saved address and test the connection.'));
            return;
        }
        const loading = msg('正在连接音色服务…', 'Connecting to voice service…');
        if (connected !== base) reset(loading);
        if (!silent) showSpinner(loading);
        try {
            const resp = await request(base + '/v1/audio/voices');
            if (!resp.ok) throw Object.assign(new Error(), {status: resp.status});
            const data = await resp.json();
            if (!current()) return;
            if (!validCatalogue(data)) throw new Error();
            renderVoiceList(data);
            populateVoiceSelect(data);
            connected = base;
            setServerStatus(true);
            document.getElementById('btnUpload').disabled = false;
            document.getElementById('btnSynthesize').disabled = false;
            note.textContent = msg('已连接 · ', 'Connected · ') + document.getElementById('voiceCount').textContent;
        } catch (err) {
            if (current()) reset(failure(err, base));
        } finally {
            if (!silent) hideSpinner();
        }
    }

    return {loadConfig, saveConfig, getBaseUrl, ttsFetch,
        ready: () => !!connected && connected === getBaseUrl(),
        checkServerOnInit: () => probe(true), checkServer: () => probe(false), refreshVoices: () => probe(false)};
})();
