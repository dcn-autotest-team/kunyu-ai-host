(() => {
    for (const button of document.querySelectorAll('[data-ai]')) {
        const field = document.getElementById(button.dataset.ai);
        const undo = document.querySelector('[data-undo="' + field.id + '"]');
        const error = document.getElementById(field.id + 'Error');
        let request, previous;
        function clear() {
            request?.abort();
            request = null;
            button.disabled = false;
            button.removeAttribute('aria-busy');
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
            const before = field.value, key = taskKey;
            const ticket = request = new AbortController();
            button.disabled = true;
            button.setAttribute('aria-busy', 'true');
            error.textContent = '';
            try {
                const headers = {'Content-Type':'application/json'};
                try {
                    const token = localStorage.getItem('kunyu_control_token_v1');
                    if (token) headers['X-Control-Token'] = token;
                } catch {}
                const response = await fetch('/api/programme/copy-assist', {method:'POST', headers,
                    signal:ticket.signal, body:JSON.stringify({field:field.id, mode:before.trim()?'polish':'generate',
                        cue:task, text:before, brief:'只写简洁正文，不加说明或 Markdown。'})});
                if ([404,405].includes(response.status)) throw Error('AI 暂未启用，草稿未变。');
                const data = await response.json();
                if (!response.ok) throw Error(data.message || '未能完成，草稿未变。');
                const text = typeof data.text === 'string' && data.text.trim();
                if (!text || text.length > field.maxLength) throw Error('返回文案为空或过长，草稿未变。');
                if (request !== ticket || key !== taskKey || field.value !== before) return;
                if (text !== before) {
                    write(text);
                    previous = before;
                    undo.hidden = false;
                }
            } catch (err) {
                if (request === ticket) error.textContent = err.message;
            } finally {
                if (request === ticket) {
                    request = null;
                    button.disabled = false;
                    button.removeAttribute('aria-busy');
                }
            }
        };
    }
})();
