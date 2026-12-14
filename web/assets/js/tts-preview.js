// Preview responses can contain a login page or an upstream diagnostic, even on HTTP 200.
// Only fixed, localised text may reach the toast or inline status.
const ttsPreview = (() => {
    const zh = document.documentElement.lang.startsWith('zh');
    const text = (cn, en) => zh ? cn : en;

    async function readAudio(response, minBytes = 1) {
        if (!response.ok) throw Object.assign(new Error('Speech request failed'), { status: response.status });
        const type = response.headers.get('content-type') || '';
        if (/^(text\/|application\/(?:[\w.-]+\+)?(?:json|xml)\b)/i.test(type)) {
            throw new DOMException('Non-audio response', 'DataError');
        }
        const blob = await response.blob();
        if (blob.size < minBytes) throw new DOMException('Missing audio', 'DataError');
        return blob;
    }

    function message(error, playback = false) {
        const { name, status, code } = error || {};
        if (name === 'NotAllowedError') {
            return text('浏览器已拦截播放。请再点一次，仍无声请允许网站播放声音。',
                'Playback was blocked. Tap again, or allow sound for this site.');
        }
        if (name === 'TimeoutError' || (!playback && name === 'AbortError') || status === 408 || status === 504) {
            return text('语音请求超时，请稍后重试。', 'The voice request timed out. Try again shortly.');
        }
        if (status === 401 || status === 403) {
            return text('无法访问语音服务，请检查登录和权限后重试。', 'Check your sign-in and voice access, then retry.');
        }
        if (name === 'NetworkError' || (!playback && name === 'TypeError') || (playback && code === 2)) {
            return text('语音连接失败，请检查网络后重试。', 'Could not connect. Check your network and retry.');
        }
        if (name === 'DataError') {
            return text('未收到有效音频，请稍后重试。', 'No valid audio received. Try again shortly.');
        }
        if (name === 'NotSupportedError' || name === 'EncodingError' || (playback && [3, 4].includes(code))) {
            return text('音频无法解码，请重试或改用 WAV 格式。', 'Cannot decode this audio. Retry or use WAV.');
        }
        if (playback) return text('播放失败，请再次点击播放。', 'Playback failed. Tap play again.');
        return text('语音合成失败，请稍后重试或更换音色。', 'Speech synthesis failed. Retry or choose another voice.');
    }

    function notify(error, playback = false) {
        showToast('<i class="bi bi-x-circle me-1"></i>' + message(error, playback), 'error');
    }

    // Keep downloads available for valid formats that this browser cannot play.
    function loadPlayer(audio, url, format) {
        const pcm = format === 'pcm';
        audio.onloadedmetadata = pcm ? null : () => {
            showToast('<i class="bi bi-check-circle me-1"></i>' +
                text('语音合成成功！', 'Speech synthesized successfully!'), 'success');
        };
        audio.onerror = pcm ? null : () => notify(audio.error, true);
        if (pcm) {
            audio.removeAttribute('src');
            showToast(text('PCM 已生成，请下载后播放。', 'PCM is ready. Download it to play.'), 'info');
        } else {
            audio.src = url;
        }
        audio.load();
    }

    return { readAudio, message, notify, loadPlayer };
})();
