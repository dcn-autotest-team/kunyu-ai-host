/**
 * 声纹库录入 / 管理（管理工作台 → 设置）
 *
 * 会议页（host.html）只负责实时识别与说话人标注；录入、列表、删除集中到
 * 管理工作台，避免会议进行中误操作。声纹保存在本机服务端
 * （/api/host/voiceprints），同一部署的会议页共享；旧版浏览器 IndexedDB
 * 记录会自动迁移到服务端。
 *
 * 依赖 /assets/js/voiceprint.js 的 CAM++ 引擎；录音/导入只在点击时懒加载模型。
 */
(function (root) {
    'use strict';

    var VP_RATE = 16000;
    var VP_MIN_SECONDS = 8;
    var VP_RECORD_SECONDS = 10;
    var VP_MAX_IMPORT_SECONDS = 15;
    var VP_MATCH_THRESHOLD = 0.62;
    var VP_COLORS = ['#2563EB', '#059669', '#B45309', '#7C3AED', '#0891B2', '#D7001B', '#4F46E5', '#BE185D'];
    var VP_DB_NAME = 'kunyu_voiceprints';
    var VP_DB_STORE = 'people';

    var _library = [];
    var _loaded = false;
    var _loadPromise = null;
    var _source = 'server';
    var _lastError = null;
    var _pendingEmbedding = null;
    var _recording = null;
    var _recordTimer = null;
    var _engineReady = false;
    var _enginePromise = null;
    var _db = null;

    function byId(id) { return document.getElementById(id); }

    function setHint(text) {
        var el = byId('vpManageHint');
        if (el) el.textContent = text;
    }

    function setStatus(text) {
        var el = byId('vpManageRecordStatus');
        if (el) el.textContent = text;
    }

    function setBadge(text, kind) {
        var el = byId('vpManageBadge');
        if (!el) return;
        el.textContent = text;
        el.className = 'settings-badge ' + (kind || 'is-muted');
    }

    function errorText(err) {
        return String((err && err.message) || err || '未知错误');
    }

    function normalizeRecord(row) {
        return {
            id: String((row && row.id) || ''),
            name: String((row && row.name) || ''),
            role: String((row && row.role) || ''),
            color: String((row && row.color) || ''),
            avatar: String((row && row.avatar) || (row && row.name || '?').slice(0, 1)),
            embedding: Float32Array.from((row && row.embedding) || []),
            sampleCount: Number((row && row.sampleCount) || 1),
        };
    }

    async function fetchJson(url, options) {
        var init = Object.assign({ cache: 'no-store' }, options || {});
        init.headers = Object.assign({ 'Content-Type': 'application/json' }, (options && options.headers) || {});
        var response = await fetch(url, init);
        var body = await response.json();
        if (!response.ok || body.code) {
            throw new Error(body.message || ('HTTP ' + response.status));
        }
        return body.data;
    }

    // ---- 旧版本地库：只用于迁移/服务不可用时兜底 ----
    function openDb() {
        if (_db) return Promise.resolve(_db);
        return new Promise(function (resolve, reject) {
            if (!root.indexedDB) return reject(new Error('浏览器不支持 IndexedDB'));
            var req = indexedDB.open(VP_DB_NAME, 1);
            req.onupgradeneeded = function () {
                var db = req.result;
                if (!db.objectStoreNames.contains(VP_DB_STORE)) {
                    db.createObjectStore(VP_DB_STORE, { keyPath: 'id' });
                }
            };
            req.onsuccess = function () { _db = req.result; resolve(_db); };
            req.onerror = function () { reject(req.error || new Error('IndexedDB 打开失败')); };
        });
    }

    function dbGetAll() {
        return openDb().then(function (db) {
            return new Promise(function (resolve, reject) {
                var tx = db.transaction(VP_DB_STORE, 'readonly');
                var req = tx.objectStore(VP_DB_STORE).getAll();
                req.onsuccess = function () { resolve(req.result || []); };
                req.onerror = function () { reject(req.error); };
            });
        });
    }

    function dbPut(record) {
        return openDb().then(function (db) {
            return new Promise(function (resolve, reject) {
                var tx = db.transaction(VP_DB_STORE, 'readwrite');
                tx.objectStore(VP_DB_STORE).put(record);
                tx.oncomplete = function () { resolve(); };
                tx.onerror = function () { reject(tx.error); };
            });
        });
    }

    function dbDelete(id) {
        return openDb().then(function (db) {
            return new Promise(function (resolve, reject) {
                var tx = db.transaction(VP_DB_STORE, 'readwrite');
                tx.objectStore(VP_DB_STORE).delete(id);
                tx.oncomplete = function () { resolve(); };
                tx.onerror = function () { reject(tx.error); };
            });
        });
    }

    // ---- 库加载 / 渲染 ----
    function loadLibrary(force) {
        if (_loadPromise && !force) return _loadPromise;
        if (force) _loadPromise = null;
        setBadge('读取中…', 'is-muted');
        setHint('正在读取声纹库…');
        _loadPromise = (async function () {
            var remote = null;
            _lastError = null;
            try {
                remote = await fetchJson('/api/host/voiceprints');
            } catch (err) {
                _lastError = err;
                console.warn('[voiceprint-manage] server library unavailable:', err);
            }
            var local = [];
            try { local = await dbGetAll(); } catch (err) { /* 无 IndexedDB 时继续 */ }
            if (Array.isArray(remote)) {
                _source = 'server';
                _library = remote.map(normalizeRecord)
                    .filter(function (x) { return x.id && x.name && x.embedding.length === 192; });
                // 旧版本只存了浏览器 IndexedDB：服务端可用时自动迁移，并清理本地副本。
                // 否则用户删除服务端记录后，本地旧副本会在下次打开页面时被重新 POST，形成“复活”。
                var seen = new Set(_library.map(function (p) { return p.id; }));
                for (var i = 0; i < local.length; i++) {
                    var row = local[i];
                    if (!row || !row.id) continue;
                    if (seen.has(String(row.id))) {
                        try { await dbDelete(row.id); } catch (err) {
                            console.warn('[voiceprint-manage] local duplicate cleanup failed:', err);
                        }
                        continue;
                    }
                    try {
                        var saved = await fetchJson('/api/host/voiceprints', {
                            method: 'POST', body: JSON.stringify(row),
                        });
                        if (saved) {
                            _library.push(normalizeRecord(saved));
                            seen.add(String(saved.id));
                            try { await dbDelete(row.id); } catch (err) {
                                console.warn('[voiceprint-manage] local migrated cleanup failed:', err);
                            }
                        }
                    } catch (err) {
                        console.warn('[voiceprint-manage] migrate local record failed:', err);
                    }
                }
            } else {
                _source = 'local';
                _library = local.map(normalizeRecord)
                    .filter(function (x) { return x.id && x.name && x.embedding.length === 192; });
            }
            _loaded = true;
            render();
            if (_source === 'server') {
                // 空库时由列表下方的空态卡片说明，避免和这里重复两遍。
                setHint(_library.length
                    ? '共 ' + _library.length + ' 个声纹（服务端共享）；录入或删除后，已打开的会议页刷新一次生效。'
                    : '');
            } else {
                setHint('声纹服务不可用：' + errorText(_lastError) +
                    '。当前显示本机缓存；保存会先写本机，服务恢复后自动迁移到服务端。');
            }
        })();
        return _loadPromise;
    }

    function render() {
        var list = byId('vpManageList');
        var empty = byId('vpManageEmpty');
        if (!list || !empty) return;
        list.textContent = '';
        if (_source === 'server') {
            setBadge((_library.length ? _library.length + ' 个' : '0 个'), _library.length ? 'is-ok' : 'is-muted');
        } else {
            setBadge(_library.length ? _library.length + ' 个 · 本机' : '不可用', 'is-warn');
        }
        empty.hidden = _library.length > 0;
        if (!_library.length) {
            empty.textContent = _source === 'local'
                ? '声纹服务不可用，当前没有本机缓存声纹；服务恢复后刷新即可。'
                : '还没有声纹。录入 10 秒清晰朗读后，会议中的发言会自动标注说话人。';
        }
        _library.forEach(function (person) {
            var row = document.createElement('div');
            row.className = 'vp-manage-person';

            var avatar = document.createElement('span');
            avatar.className = 'vp-manage-avatar';
            avatar.textContent = person.avatar;
            avatar.style.background = person.color || VP_COLORS[0];

            var main = document.createElement('div');
            main.className = 'vp-manage-person-main';
            var name = document.createElement('div');
            name.className = 'vp-manage-name';
            name.textContent = person.name;
            var role = document.createElement('div');
            role.className = 'vp-manage-role';
            role.textContent = person.role || '参会人';
            main.append(name, role);

            var del = document.createElement('button');
            del.type = 'button';
            del.className = 'vp-manage-del';
            del.textContent = '删除';
            del.setAttribute('aria-label', '删除' + person.name + '的声纹');
            del.onclick = function () { removePerson(person.id); };
            row.append(avatar, main, del);
            list.appendChild(row);
        });
    }

    function colorForNext() {
        return VP_COLORS[_library.length % VP_COLORS.length];
    }

    // ---- 声纹引擎 / 音频处理 ----
    function ensureEngine() {
        if (!root.KunyuVoiceprint) {
            setStatus('声纹引擎脚本未加载');
            return Promise.resolve(false);
        }
        if (_engineReady) return Promise.resolve(true);
        if (_enginePromise) return _enginePromise;
        setStatus('声纹引擎加载中（首次约 29MB）…');
        _enginePromise = root.KunyuVoiceprint.init().then(function () {
            _engineReady = true;
            return true;
        }).catch(function (err) {
            console.warn('[voiceprint-manage] engine init failed:', err);
            _enginePromise = null;
            setStatus('声纹引擎加载失败：' + errorText(err));
            return false;
        });
        return _enginePromise;
    }

    function resampleTo16k(input, inRate) {
        if (inRate === VP_RATE || input.length === 0) return input;
        var ratio = inRate / VP_RATE;
        var outLen = Math.floor(input.length / ratio);
        var out = new Float32Array(outLen);
        for (var i = 0; i < outLen; i++) {
            var pos = i * ratio, i0 = Math.floor(pos), frac = pos - i0;
            var a = input[i0] || 0, b = input[i0 + 1] !== undefined ? input[i0 + 1] : a;
            out[i] = a * (1 - frac) + b * frac;
        }
        return out;
    }

    function mergeChunks(chunks) {
        var total = 0;
        chunks.forEach(function (c) { total += c.length; });
        var out = new Float32Array(total);
        var off = 0;
        chunks.forEach(function (c) { out.set(c, off); off += c.length; });
        return out;
    }

    function processPcm(pcm, seconds, kind) {
        var label = kind || '录音';
        if (!pcm || seconds < VP_MIN_SECONDS) {
            setStatus(label + '太短（' + seconds.toFixed(1) + 's），至少 8 秒');
            return Promise.resolve();
        }
        setStatus('正在生成声纹…');
        return ensureEngine().then(function (ok) {
            if (!ok) return;
            return root.KunyuVoiceprint.extractAveragedEmbedding(pcm).then(function (embedding) {
                if (!embedding) {
                    setStatus('有效语音不足，请重录或换一段音频');
                    return;
                }
                _pendingEmbedding = embedding;
                setStatus('✓ 声纹已采集（' + seconds.toFixed(1) + 's），填写姓名并勾选同意后保存');
            });
        }).catch(function (err) {
            console.warn('[voiceprint-manage] embedding failed:', err);
            setStatus('声纹生成失败：' + errorText(err));
        });
    }

    function stopRecording(silent) {
        clearInterval(_recordTimer);
        _recordTimer = null;
        var rec = _recording;
        if (!rec) {
            var idleBtn = byId('vpManageRecordBtn');
            if (idleBtn) idleBtn.textContent = '开始录音 10 秒';
            return;
        }
        _recording = null;
        try { if (rec.node) rec.node.onaudioprocess = null; } catch (e) {}
        try { if (rec.node) rec.node.disconnect(); } catch (e) {}
        try { if (rec.mute) rec.mute.disconnect(); } catch (e) {}
        try { if (rec.stream) rec.stream.getTracks().forEach(function (t) { t.stop(); }); } catch (e) {}
        try { if (rec.ctx) rec.ctx.close(); } catch (e) {}
        var btn = byId('vpManageRecordBtn');
        if (btn) btn.textContent = '开始录音 10 秒';
        if (silent) return;
        var pcm = mergeChunks(rec.chunks);
        processPcm(pcm, pcm.length / VP_RATE, '录音');
    }

    function startRecording() {
        if (!root.isSecureContext || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
            setStatus('麦克风需要 https/localhost 安全环境');
            return;
        }
        _pendingEmbedding = null;
        setStatus('正在加载声纹引擎…');
        ensureEngine().then(function (ok) {
            if (!ok) return;
            return navigator.mediaDevices.getUserMedia({
                audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
                video: false,
            }).then(function (stream) {
                var AudioCtx = root.AudioContext || root.webkitAudioContext;
                var ctx = new AudioCtx();
                try { ctx.resume(); } catch (e) {}
                var src = ctx.createMediaStreamSource(stream);
                var node = ctx.createScriptProcessor(4096, 1, 1);
                var mute = ctx.createGain();
                mute.gain.value = 0;
                node.connect(mute);
                mute.connect(ctx.destination);
                src.connect(node);
                var rec = _recording = {
                    stream: stream, ctx: ctx, src: src, node: node, mute: mute,
                    chunks: [], startedAt: Date.now(),
                };
                node.onaudioprocess = function (ev) {
                    if (_recording !== rec) return;
                    rec.chunks.push(resampleTo16k(ev.inputBuffer.getChannelData(0), ctx.sampleRate));
                };
                var btn = byId('vpManageRecordBtn');
                if (btn) btn.textContent = '停止录音';
                var tick = function () {
                    if (_recording !== rec) return;
                    var elapsed = (Date.now() - rec.startedAt) / 1000;
                    var left = Math.max(0, VP_RECORD_SECONDS - elapsed);
                    setStatus('录音中… 剩余 ' + left.toFixed(1) + 's');
                };
                tick();
                _recordTimer = setInterval(function () {
                    tick();
                    if (_recording !== rec) return;
                    if ((Date.now() - rec.startedAt) / 1000 >= VP_RECORD_SECONDS) stopRecording(false);
                }, 250);
            });
        }).catch(function (err) {
            console.warn('[voiceprint-manage] mic failed:', err);
            setStatus('麦克风不可用：' + errorText(err) + '；可改用“从音频文件导入”');
        });
    }

    function toggleRecording() {
        if (_recording) {
            stopRecording(false);
            return;
        }
        startRecording();
    }

    function importFile(event) {
        var input = event && event.target;
        var file = input && input.files && input.files[0];
        if (!file) return;
        if (input) input.value = '';
        _pendingEmbedding = null;
        setStatus('正在读取音频…');
        ensureEngine().then(function (ok) {
            if (!ok) return;
            return file.arrayBuffer().then(function (buf) {
                var AudioCtx = root.AudioContext || root.webkitAudioContext;
                var ctx = new AudioCtx();
                return ctx.decodeAudioData(buf.slice(0)).then(function (audio) {
                    var pcm = resampleTo16k(audio.getChannelData(0), audio.sampleRate);
                    // 注册只用前 15 秒，避免几十秒文件拖慢预览/占内存
                    if (pcm.length > VP_RATE * VP_MAX_IMPORT_SECONDS) {
                        pcm = pcm.subarray(0, VP_RATE * VP_MAX_IMPORT_SECONDS);
                    }
                    try { ctx.close(); } catch (e) {}
                    return processPcm(pcm, pcm.length / VP_RATE, '音频');
                }).catch(function (err) {
                    try { ctx.close(); } catch (e) {}
                    setStatus('音频解码失败：' + errorText(err));
                });
            });
        }).catch(function (err) {
            setStatus('导入失败：' + errorText(err));
        });
    }

    // ---- 表单 / 保存 / 删除 ----
    function resetForm() {
        ['vpManageName', 'vpManageRole'].forEach(function (id) {
            var el = byId(id);
            if (el) el.value = '';
        });
        var consent = byId('vpManageConsent');
        if (consent) consent.checked = false;
        setStatus('等待录音');
        var btn = byId('vpManageRecordBtn');
        if (btn) btn.textContent = '开始录音 10 秒';
        var form = byId('vpManageForm');
        if (form) form.hidden = true;
    }

    function openForm() {
        var form = byId('vpManageForm');
        if (!form) return;
        stopRecording(true);
        _pendingEmbedding = null;
        resetForm();
        form.hidden = false;
        var name = byId('vpManageName');
        if (name) name.focus();
        if (form.scrollIntoView) {
            try { form.scrollIntoView({ behavior: 'smooth', block: 'nearest' }); } catch (e) {}
        }
    }

    function cancelForm() {
        stopRecording(true);
        _pendingEmbedding = null;
        resetForm();
    }

    async function save() {
        var nameEl = byId('vpManageName');
        var roleEl = byId('vpManageRole');
        var consent = byId('vpManageConsent');
        var name = (nameEl && nameEl.value || '').trim();
        var role = (roleEl && roleEl.value || '').trim();
        if (!name) { setStatus('请填写姓名'); return; }
        if (!consent || !consent.checked) { setStatus('请先勾选“已获得本人同意”'); return; }
        if (!_pendingEmbedding) { setStatus('请先录音或导入音频'); return; }
        if (_library.some(function (p) { return p.name === name; })) {
            if (!await root.confirmAction('添加同名声纹', '声纹库里已经有「' + name + '」，继续将新增一条记录。', '继续添加')) return;
        }
        var nearest = null, nearestScore = -1;
        _library.forEach(function (p) {
            var score = root.KunyuVoiceprint.cosineSimilarity(_pendingEmbedding, p.embedding);
            if (score > nearestScore) { nearestScore = score; nearest = p; }
        });
        if (nearest && nearestScore >= VP_MATCH_THRESHOLD) {
            var ok = await root.confirmAction('发现相似声纹', '这段声纹与已有“' + nearest.name + '”很像（余弦 ' +
                nearestScore.toFixed(2) + '）。\n\n可能是录音混入了他人声音或环境太吵。', '仍然保存');
            if (!ok) return;
        }
        var record = {
            id: 'vp_' + Date.now() + '_' + Math.random().toString(36).slice(2, 7),
            name: name,
            role: role,
            color: colorForNext(),
            avatar: name.slice(0, 1),
            embedding: Array.from(_pendingEmbedding),
            sampleCount: 1,
            createdAt: new Date().toISOString(),
        };
        setStatus('正在保存…');
        var saved = null;
        var serverError = null;
        try {
            saved = await fetchJson('/api/host/voiceprints', {
                method: 'POST', body: JSON.stringify(record),
            });
        } catch (err) {
            serverError = err;
            console.warn('[voiceprint-manage] server save failed, fallback IndexedDB:', err);
            try {
                await dbPut(record);
            } catch (dbErr) {
                console.warn('[voiceprint-manage] local save failed:', dbErr);
                setStatus('保存失败：' + errorText(dbErr));
                return;
            }
        }
        var finalRecord = saved
            ? normalizeRecord(saved)
            : { id: record.id, name: record.name, role: record.role, color: record.color,
                avatar: record.avatar, embedding: Float32Array.from(record.embedding), sampleCount: 1 };
        _library = _library.filter(function (p) { return p.id !== finalRecord.id; });
        _library.push(finalRecord);
        _pendingEmbedding = null;
        render();
        resetForm();
        setHint(serverError
            ? '已保存“' + name + '”到本机缓存（服务端不可用：' + errorText(serverError) + '）；恢复后自动迁移。'
            : '已保存“' + name + '”到服务端，会议页刷新一次即可使用。');
        setStatus('✓ 已保存');
    }

    async function removePerson(id) {
        var person = _library.find(function (p) { return p.id === id; });
        if (!person) return;
        if (!await root.confirmAction('删除声纹', '将从声纹库移除「' + person.name + '」的记录。', '删除声纹')) return;
        if (_source !== 'local') {
            try {
                await fetchJson('/api/host/voiceprints/' + encodeURIComponent(id), { method: 'DELETE' });
            } catch (err) {
                console.warn('[voiceprint-manage] server delete failed:', err);
                setHint('删除失败：' + errorText(err) + '；服务端记录仍然存在，请稍后重试。');
                return;
            }
        }
        // 服务端删除成功后再清本地旧副本；失败时不改动列表，避免“假删除”。
        try {
            await dbDelete(id);
        } catch (dbErr) {
            console.warn('[voiceprint-manage] local delete cleanup failed:', dbErr);
        }
        _library = _library.filter(function (p) { return p.id !== id; });
        render();
        setHint('已删除“' + person.name + '”。已打开的会议页刷新一次生效。');
    }

    root.KunyuVoiceprintEnroll = {
        load: function () { return loadLibrary(false); },
        refresh: function () { return loadLibrary(true); },
        openForm: openForm,
        cancelForm: cancelForm,
        toggleRecording: toggleRecording,
        importFile: importFile,
        save: save,
        remove: removePerson,
        state: function () {
            return {
                loaded: _loaded,
                count: _library.length,
                source: _source,
                pending: Boolean(_pendingEmbedding),
                recording: Boolean(_recording),
                engineReady: _engineReady,
            };
        },
    };
})(typeof globalThis !== 'undefined' ? globalThis : this);
