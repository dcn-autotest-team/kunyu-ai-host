/* Private writing desk. The only network operation here is draft generation.
   Adopting edits the existing textarea; it never cues, speaks or takes a scene. */
(() => {
    'use strict';
    function mount({root, field, context}) {
        if (!root || !field || typeof context !== 'function') throw Error('缺少台词编辑区域');
        if (root.__kunyuInlineAi) return root.__kunyuInlineAi;
        field.dataset.aiInline = '1';
        root.classList.add('inline-ai');
        root.innerHTML = `
            <div data-ai-choices>
                <button type="button" data-ai-action="polish"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="m10 5 1.7 5.3L17 12l-5.3 1.7L10 19l-1.7-5.3L3 12l5.3-1.7zM18 2l.9 2.6L21.5 5.5l-2.6.9L18 9l-.9-2.6-2.6-.9 2.6-.9z"/></svg>润色台词</button>
                <button type="button" data-ai-action="qa">问问题</button>
            </div>
            <div data-ai-progress hidden><span role="status" data-ai-loading></span>
                <button type="button" data-ai-action="stop">取消</button></div>
            <div data-ai-panel hidden>
                <label data-ai-question-box hidden>想问什么？
                    <input type="text" data-ai-question maxlength="180" placeholder="输入问题，或留空生成一组问答">
                </label>
                <label data-ai-result hidden><span data-ai-heading></span>
                    <textarea data-ai-suggestion rows="3"></textarea>
                </label>
                <span role="status" data-ai-status></span>
                <div data-ai-footer>
                    <button type="button" data-ai-action="cancel">取消</button>
                    <button type="button" data-ai-action="generate" hidden>生成问答</button>
                    <button type="button" data-ai-action="adopt" hidden>采用到台词</button>
                </div>
            </div>
            <div data-ai-saved hidden><span role="status">已更新台词</span>
                <button type="button" data-ai-action="undo">撤销</button></div>`;
        const el = key => root.querySelector('[data-ai-' + key + ']');
        const btn = key => root.querySelector('[data-ai-action="' + key + '"]');
        const panel = el('panel'), question = el('question'), result = el('result');
        const suggestion = el('suggestion'), status = el('status');
        const choices = el('choices'), progress = el('progress'), saved = el('saved');
        const max = () => field.maxLength > 0 ? field.maxLength : 4000;
        const getScope = () => {
            const cue = context();
            return cue && typeof cue.key === 'string' && cue.key && typeof cue.title === 'string'
                ? {key:cue.key, title:cue.title.slice(0,160)} : null;
        };
        let active = null, review = null, opened = null, undo = null;
        function current(source) {
            const cue = getScope();
            return !!source && !!cue && cue.key === source.key && cue.title === source.title && field.value === source.before;
        }
        function close() {
            active?.abort();
            active = review = opened = null;
            panel.hidden = progress.hidden = true;
            choices.hidden = false;
            el('question-box').hidden = result.hidden = true;
            btn('generate').hidden = btn('adopt').hidden = true;
            question.value = suggestion.value = status.textContent = el('loading').textContent = '';
            btn('cancel').textContent = '取消';
            btn('polish').disabled = !field.value.trim();
            root.removeAttribute('aria-busy');
            saved.hidden = !current(undo);
        }
        // The console announces a cue change immediately before replacing the field.
        function reset() {
            undo = null;
            close();
            queueMicrotask(() => { if (root.__kunyuInlineAi === controller) btn('polish').disabled = !field.value.trim(); });
        }
        function cancel() {
            const opener = opened?.type;
            close();
            if (opener) btn(opener).focus({preventScroll:true});
        }
        function questionLabel() {
            status.textContent = '';
            btn('generate').textContent = question.value.trim() ? '生成回答' : '生成问答';
        }
        function open(type) {
            const cue = getScope();
            if (!cue || opened || type === 'polish' && !field.value.trim()) return;
            opened = {...cue, before:field.value, type};
            choices.hidden = saved.hidden = true;
            if (type === 'polish') return generate();
            panel.hidden = el('question-box').hidden = btn('generate').hidden = false;
            questionLabel();
            question.focus();
        }
        // Do not steal focus if the operator moved on while waiting.
        function reveal(next) {
            const stop = btn('stop');
            if (document.activeElement !== stop) return;
            const rect = stop.getBoundingClientRect();
            if (rect.bottom <= 0 || rect.top >= innerHeight) return;
            next.focus({preventScroll:true});
            panel.scrollIntoView({block:'nearest'});
        }
        function fail(message) {
            panel.hidden = btn('generate').hidden = false;
            el('question-box').hidden = opened.type !== 'qa';
            btn('generate').textContent = '重试';
            status.textContent = message;
            reveal(btn('generate'));
        }
        async function generate() {
            if (!current(opened)) { reset(); return; }
            if (active || review) return;
            const source = opened, type = source.type;
            const req = active = new AbortController();
            const ask = question.value.trim().slice(0,180);
            const body = {field:'speech', mode:type === 'qa' ? 'generate':'polish', cue:source.title, text:source.before,
                brief:type === 'qa' ? '用本环节与原稿拟一组主持人可读的「问：」「答：」草稿。没有依据的事实不要猜，改为请嘉宾介绍。' +
                    (ask ? '提问或主题：' + ask : '') : '润色为自然、简短、可直接朗读的台词；保留原意、姓名、数字。不加说明。'};
            const limit = max();
            panel.hidden = el('question-box').hidden = btn('generate').hidden = true;
            status.textContent = '';
            el('loading').textContent = type === 'polish' ? '正在润色…' : (ask ? '正在拟答…' : '正在生成问答…');
            progress.hidden = false;
            root.setAttribute('aria-busy','true');
            btn('stop').focus({preventScroll:true});
            const deadline = setTimeout(() => req.abort(), 35000);
            try {
                const headers = {'Content-Type':'application/json'};
                try {
                    const token = localStorage.getItem('kunyu_control_token_v1');
                    if (token) headers['X-Control-Token'] = token;
                } catch {}
                // Relative to the console document, including its /kunyu/ reverse-proxy prefix.
                const resp = await fetch(new URL('api/programme/copy-assist', location.href), {method:'POST',
                    credentials:'same-origin', mode:'same-origin', redirect:'error', headers, signal:req.signal, body:JSON.stringify(body)});
                if (resp.status !== 200) {
                    if (resp.status === 401) throw Error('请先在编导台授权，原稿未变。');
                    if (resp.status === 403) throw Error('请从已授权的编导台入口重试。原稿未变。');
                    if (resp.status === 429) throw Error('AI 正忙，请稍后重试。');
                    throw Error('AI 暂不可用，原稿未变。');
                }
                if (resp.headers.get('content-type')?.split(';')[0].trim().toLowerCase() !== 'application/json') {
                    throw Error('未收到有效草稿，请重试。原稿未变。');
                }
                const data = await resp.json();
                const txt = typeof data?.text === 'string' && Object.keys(data).length === 1 && data.text.trim();
                if (!txt || [...txt].length > limit) throw Error('草稿为空或过长，请重试。');
                if (type === 'qa' && !/(?:问|提问|问题)\s*[:：]\s*\S[\s\S]*?(?:答|回答|答案)\s*[:：]\s*\S/.test(txt)) {
                    throw Error('未生成完整问答，请重试。');
                }
                if (active !== req) return;
                if (req.signal.aborted) throw Error();
                if (!current(source)) { reset(); return; }
                review = source;
                suggestion.value = txt;
                el('heading').textContent = type === 'polish' ? '润色建议' : '问答草稿';
                btn('cancel').textContent = '不用';
                panel.hidden = result.hidden = false;
                btn('adopt').hidden = false;
                validateSuggestion();
                reveal(btn('cancel'));
            } catch (err) {
                if (active !== req) return;
                if (!current(source)) { reset(); return; }
                // Never expose untrusted response bodies or browser exception details.
                const known = ['请先在编导台授权，原稿未变。','请从已授权的编导台入口重试。原稿未变。','AI 正忙，请稍后重试。',
                    'AI 暂不可用，原稿未变。','草稿为空或过长，请重试。','未生成完整问答，请重试。'];
                fail(req.signal.aborted ? '等待超时，请重试。原稿未变。' :
                    known.includes(err?.message) ? err.message : '未收到有效草稿，请重试。原稿未变。');
            } finally {
                clearTimeout(deadline);
                if (active === req) {
                    active = null;
                    progress.hidden = true;
                    root.removeAttribute('aria-busy');
                }
            }
        }
        btn('polish').onclick = () => open('polish');
        btn('qa').onclick = () => open('qa');
        btn('generate').onclick = generate;
        btn('cancel').onclick = btn('stop').onclick = cancel;
        question.oninput = questionLabel;
        // Native maxlength silently drops the end of a paste. Limit adoption, not local editing.
        function validateSuggestion() {
            const text = suggestion.value, limit = max();
            const message = [...text].length > limit ? '请缩短到 ' + limit + ' 个字符以内再采用。' :
                text.trim() ? '' : '请先填写台词。';
            if (status.textContent !== message) status.textContent = message;
            suggestion.setAttribute('aria-invalid', String(!!message));
            btn('adopt').disabled = !!message;
            return !message;
        }
        suggestion.oninput = validateSuggestion;
        function write(value) {
            field.value = value;
            field.dispatchEvent(new Event('input', {bubbles:true}));
        }
        btn('adopt').onclick = () => {
            if (!current(review)) { reset(); return; }
            if (!validateSuggestion()) return;
            const source = review, value = suggestion.value.trim();
            close();
            if (value === source.before) return;
            write(value);
            // The input event resets older undo records, including those in copy-assist.
            undo = {...source, before:value, original:source.before};
            saved.hidden = !current(undo);
            if (!saved.hidden) btn('undo').focus({preventScroll:true});
        };
        btn('undo').onclick = () => {
            if (!current(undo) || opened) return;
            write(undo.original);
            btn(btn('polish').disabled ? 'qa' : 'polish').focus({preventScroll:true});
        };
        function keydown(event) {
            if (!opened || event.isComposing || event.keyCode === 229) return;
            if (event.key === 'Escape') {
                event.preventDefault(); event.stopPropagation(); cancel();
            } else if (event.target === question && event.key === 'Enter') {
                event.preventDefault(); event.stopPropagation(); generate();
            }
        }
        root.addEventListener('keydown', keydown);
        field.addEventListener('input', reset);
        document.addEventListener('draft-context-change', reset);
        const controller = {reset, destroy() {
            reset();
            root.removeEventListener('keydown', keydown);
            field.removeEventListener('input', reset);
            document.removeEventListener('draft-context-change', reset);
            delete field.dataset.aiInline;
            root.replaceChildren();
            delete root.__kunyuInlineAi;
        }};
        root.__kunyuInlineAi = controller;
        reset();
        return controller;
    }
    window.KunyuInlineAI = Object.freeze({mount});
})();
