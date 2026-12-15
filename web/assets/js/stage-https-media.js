/* Same-origin stage receiver. The transport is not "live" until the existing
 * first-frame observer sees the current video on the visible stage element. */
(function () {
    'use strict';
    const mime = 'video/mp4; codecs="avc1.42C01F,mp4a.40.2"';
    function supported() {
        return !!(window.MediaSource && MediaSource.isTypeSupported(mime) &&
            HTMLMediaElement.prototype.captureStream);
    }
    function hasTurn(servers) {
        return Array.isArray(servers) && servers.some(server =>
            [].concat(server?.urls || []).some(url => /^turns?:/i.test(url)));
    }
    function open({ticket, onSession, onTrack, onEvent, onError}) {
        const media = new MediaSource();
        const url = URL.createObjectURL(media);
        const source = document.createElement('video');
        source.muted = true;
        source.playsInline = true;
        source.setAttribute('aria-hidden', 'true');
        source.style.cssText = 'position:fixed;left:-4px;top:0;width:2px;height:2px;pointer-events:none';
        document.body.appendChild(source);
        let ws = null, buffer = null, closed = false, queued = 0;
        let gotSession = false, mediaReady = false, socketOpened = false;
        const pending = [], lifetime = new AbortController(), tracks = new Set();
        // A slow first frame may interrupt an already-playing programme during a
        // strict resume. A deadline alone is never evidence of session ownership,
        // but a session the server already granted is: the page is attached to that
        // programme and only its first frame is late (renderer/encoder warm-up),
        // whichever attempt attached it. The caller owns the bound — attempt rate
        // window plus at most two first-frame probes — and still vetoes the retry on
        // a manual stop, a takeover or a changed programme.
        const timeout = setTimeout(() => fail('同源媒体通道未收到可解码的节目画面',
            gotSession), 15000);
        const link = {
            transport: 'https', connectionState: 'connecting',
            presented() { clearTimeout(timeout); link.connectionState = 'connected'; },
            // captureStream() can repeat the last picture while the MSE decoder
            // has no new input. Read only this link's non-dropped source frames.
            sourceFrames(video) {
                if (closed || source.paused || source.ended || source.readyState < 2 ||
                    !video?.srcObject?.getVideoTracks?.().some(t => tracks.has(t) && t.readyState === 'live')) return null;
                try {
                    const q = source.getVideoPlaybackQuality();
                    const n = q.totalVideoFrames - q.droppedVideoFrames;
                    return Number.isSafeInteger(n) && n > 0 ? n : null;
                } catch (_) { return null; }
            },
            close() {
                if (closed) return;
                closed = true;
                link.connectionState = 'closed';
                lifetime.abort();
                clearTimeout(timeout);
                if (ws) ws.close();
                pending.length = 0;
                tracks.forEach(track => track.stop());
                source.pause();
                source.removeAttribute('src');
                source.load();
                source.remove();
                URL.revokeObjectURL(url);
            },
        };
        function fail(reason, retryable = false) {
            if (!closed) {
                link.close();
                onError(reason, retryable);
            }
        }
        function drain() {
            if (closed || !buffer || buffer.updating) return;
            try {
                if (buffer.buffered.length && source.currentTime - buffer.buffered.start(0) > 8) {
                    buffer.remove(buffer.buffered.start(0), source.currentTime - 3);
                } else if (pending.length) {
                    const next = pending.shift();
                    queued -= next.byteLength;
                    buffer.appendBuffer(next);
                }
            } catch (_) { fail('浏览器无法继续解码同源节目流'); }
        }
        function submitTrack(track) {
            if (closed || tracks.has(track)) return;
            tracks.add(track);
            onTrack(track);
        }
        source.addEventListener('error', () => fail('浏览器解码同源节目流失败'));
        // Capture after metadata so both the video and the separate programme
        // audio can reuse the stage's original big-screen/audio-owner controls.
        source.addEventListener('loadedmetadata', () => {
            if (closed) return;
            try {
                const stream = source.captureStream();
                stream.addEventListener('addtrack', event => submitTrack(event.track));
                stream.getTracks().forEach(submitTrack);
                source.play().catch(() => fail('浏览器未允许节目视频播放'));
            } catch (_) { fail('浏览器不支持同源节目流播放'); }
        }, {once: true});
        media.addEventListener('sourceopen', () => {
            if (closed || mediaReady) return;
            mediaReady = true;
            try {
                buffer = media.addSourceBuffer(mime);
                buffer.addEventListener('updateend', drain);
                buffer.addEventListener('error', () => fail('同源节目分片不可解码'));
                drain();
            } catch (_) { fail('浏览器不支持节目音视频编码'); }
        }, {once: true});
        source.src = url;
        // Let callers install the generation guard before any callbacks.
        Promise.resolve().then(() => ticket(lifetime.signal)).then(value => {
            if (closed) return;
            const endpoint = new URL('/api/show/media', location.href);
            endpoint.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
            ws = new WebSocket(endpoint, ['kunyu-stage-v1', value]);
            ws.binaryType = 'arraybuffer';
            ws.onmessage = event => {
                if (closed) return;
                if (typeof event.data === 'string') {
                    try {
                        const msg = JSON.parse(event.data);
                        if (msg.session && !gotSession && msg.mime === mime) {
                            gotSession = true;
                            onSession(msg.session);
                        } else if (gotSession && typeof msg.event === 'string') {
                            onEvent(JSON.parse(msg.event));
                        }
                    } catch (_) { fail('无效的同源节目消息'); }
                } else if (gotSession) {
                    queued += event.data.byteLength;
                    if (queued > 4 * 1024 * 1024 || pending.length >= 64 ||
                        (buffer?.buffered.length && buffer.buffered.end(buffer.buffered.length - 1) - source.currentTime > 8)) {
                        // A transport burst is transient, not an ownership refusal.
                        // Only the caller may renew the ticket for this same SID;
                        // keep the queue bounds and never open a fresh programme.
                        fail('网络或解码速度跟不上当前节目，请重新连接', gotSession);
                        return;
                    }
                    pending.push(event.data);
                    drain();
                }
            };
            ws.onopen = () => { socketOpened = true; };
            // Browsers emit error before close. Classify the close code rather
            // than retrying a rejected upgrade (e.g. lost primary-stage rights).
            // After the server granted a session, an unexpected drop is the same
            // late-first-frame case as the deadline above; a deliberate close
            // (normal, going away, policy: programme/ownership changed) stays
            // terminal, and so does a drop that never got a session.
            const retryableClose = code => [1006, 1011, 1012, 1013].includes(code) ||
                (gotSession && code !== 1000 && code !== 1001 && code !== 1008);
            ws.onclose = event => fail(socketOpened ? '同源媒体通道已断开' : '同源媒体通道无法建立，请检查舞台权限或入口代理',
                socketOpened && retryableClose(event.code));
        }).catch(err => fail(err.message || '同源媒体通道连接失败', err.stageTransient === true));
        return link;
    }
    window.KunyuStageMedia = {supported, hasTurn, open};
}());
