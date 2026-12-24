(() => {
    for (const button of document.querySelectorAll('[data-ai]')) {
        const field = document.getElementById(button.dataset.ai);
        if (!field || field.dataset.aiInline === '1') continue;
        const undo = document.querySelector('[data-undo="' + field.id + '"]');
        const error = document.getElementById(field.id + 'Error');
        const label = button.querySelector('span'), originalLabel = label?.textContent;
        let request, previous;
        function ready() {
            button.disabled = false;
            button.removeAttribute('aria-busy');
            if (label) label.textContent = originalLabel;
        }
        function clear() {
            request?.abort();
            request = null;
            ready();
            error.textContent = '';
            previous = null;
            undo.hidden = true;
        }
        field.addEventListener('input', clear);
        document.addEventListener('draft-context-change', clear);
        function write(text) {
            field.value = text;
            field.dispatchEvent(new Event('input', {bubbles:true}));
        }
        undo.onclick = () => {
            if (previous !== null) write(previous);
            field.focus();
        };
        button.onclick = async () => {
            if (request) return;
            const before = field.value, key = taskKey;
            const ticket = request = new AbortController();
            button.disabled = true;
            button.setAttribute('aria-busy', 'true');
            if (label) label.textContent = before.trim() ? '改写中…' : '生成中…';
            error.textContent = '';
            let message = 'AI 未响应，请重试。原稿未变。';
            const deadline = setTimeout(() => ticket.abort(), 35000);
            try {
                const headers = {'Content-Type':'application/json'};
                try {
                    const token = localStorage.getItem('kunyu_control_token_v1');
                    if (token) headers['X-Control-Token'] = token;
                } catch {}
                // No leading slash: works at the root and under the relay, even without JS rewriting.
                const response = await fetch(new URL('api/programme/copy-assist', location.href), {
                    method:'POST', headers, credentials:'same-origin', mode:'same-origin', redirect:'error',
                    signal:ticket.signal, body:JSON.stringify({field:field.id, mode:before.trim()?'polish':'generate',
                        cue:task, text:before, brief:'只写简洁正文，不加说明或 Markdown。'})});
                if (request !== ticket || key !== taskKey || field.value !== before) return;
                if (response.status !== 200) {
                    error.textContent = ({
                        401:'请先在编导台授权。原稿未变。',
                        403:'请从已授权的编导台入口重试。原稿未变。',
                        404:'AI 暂未启用，草稿未变。',
                        405:'AI 暂未启用，草稿未变。',
                        429:'AI 正忙，请稍后重试。原稿未变。'
                    })[response.status] || 'AI 暂不可用，请稍后重试。原稿未变。';
                    return;
                }
                message = '未收到有效文案，请重试。原稿未变。';
                if (response.headers.get('content-type')?.split(';')[0].trim().toLowerCase() !== 'application/json') {
                    error.textContent = message;
                    return;
                }
                const data = await response.json();
                if (request !== ticket || key !== taskKey || field.value !== before) return;
                if (ticket.signal.aborted) throw Error();
                const text = typeof data?.text === 'string' && Object.keys(data).length === 1 && data.text.trim();
                const limit = field.maxLength > 0 ? field.maxLength : 4000;
                if (!text || [...text].length > limit) {
                    error.textContent = message;
                    return;
                }
                if (text !== before) {
                    write(text);
                    previous = before;
                    undo.hidden = false;
                }
            } catch {
                if (request === ticket && key === taskKey && field.value === before) {
                    error.textContent = ticket.signal.aborted ? '等待超时，请重试。原稿未变。' : message;
                }
            } finally {
                clearTimeout(deadline);
                if (request === ticket) {
                    request = null;
                    ready();
                }
            }
        };
    }
})();
