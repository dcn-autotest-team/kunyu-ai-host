/* Private writing desk. The only network operation here is draft generation.
   Adopting edits the existing textarea; it never cues, speaks or takes a scene. */
(() => {
    'use strict';
    function mount({root, field, context}) {
        if (!root || !field || typeof context !== 'function') throw Error('缺少台词编辑区域');
        if (root.__kunyuInlineAi) return root.__kunyuInlineAi;
        root.classList.add('inline-ai');
        root.innerHTML = '<button type="button" data-ai-action="toggle" aria-expanded="false">AI 润色 / 问答</button>' +
            '<div data-ai-panel hidden><div data-ai-choices>' +
            '<button type="button" data-ai-action="polish">润色台词</button> ' +
            '<button type="button" data-ai-action="qa">生成问答</button></div>' +
            '<div data-ai-question-box hidden><label>提问或主题（可选）<input type="text" data-ai-question maxlength="180" placeholder="如：这项计划会给客户带来什么变化？"></label>' +
            '<button type="button" data-ai-action="generate">生成草稿</button></div>' +
            '<div data-ai-result hidden><label>AI 草稿<textarea data-ai-suggestion rows="4"></textarea></label>' +
            '<button type="button" data-ai-action="adopt">采用草稿</button></div>' +
            '<span role="status" data-ai-status></span> <button type="button" data-ai-action="cancel">取消</button></div>';
        const el = key => root.querySelector('[data-ai-' + key + ']');
        const btn = key => root.querySelector('[data-ai-action="' + key + '"]');
        const panel = el('panel'), question = el('question'), result = el('result');
        const suggestion = el('suggestion'), status = el('status'), toggle = btn('toggle');
        const max = () => field.maxLength > 0 ? Math.min(field.maxLength, 400) : 400;
        const getScope = () => {
            const cue = context();
            return cue && typeof cue.key === 'string' && cue.key && typeof cue.title === 'string'
                ? {key:cue.key, title:cue.title.slice(0,160)} : null;
        };
        let active = null, review = null, opened = null;
        function current(source) {
            const cue = getScope();
            return !!source && !!cue && cue.key === source.key && cue.title === source.title && field.value === source.before;
        }
        function reset() {
            active?.abort();
            active = review = opened = null;
            toggle.setAttribute('aria-expanded','false');
            panel.hidden = true;
            el('choices').hidden = false;
            el('question-box').hidden = result.hidden = true;
            question.value = suggestion.value = status.textContent = '';
            root.removeAttribute('aria-busy');
        }
        function open() {
            const cue = getScope();
            if (!cue) return;
            opened = {...cue, before:field.value};
            panel.hidden = false;
            toggle.setAttribute('aria-expanded','true');
            btn('polish').disabled = !field.value.trim();
            (btn('polish').disabled ? btn('qa') : btn('polish')).focus();
        }
        function fail(message) {
            result.hidden = true;
            status.textContent = message;
            el('choices').hidden = false;
        }
        async function generate(type) {
            if (!current(opened)) { reset(); return; }
            if (active || type === 'polish' && !opened.before.trim()) return;
            const source = opened;
            const req = active = new AbortController();
            const ask = question.value.trim().slice(0,180);
            const body = {field:'speech', mode:type === 'qa' ? 'generate':'polish', cue:source.title, text:source.before,
                brief:type === 'qa' ? '用本环节与原稿拟一组主持人可读的「问：」「答：」草稿。没有依据的事实不要猜，改为请嘉宾介绍。' +
                    (ask ? '提问或主题：' + ask : '') : '润色为自然、简短、可直接朗读的台词；保留原意、姓名、数字。不加说明。'};
            const limit = max();
            el('choices').hidden = el('question-box').hidden = result.hidden = true;
            status.textContent = '正在生成…';
            root.setAttribute('aria-busy','true');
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
                if (!txt || txt.length > limit) throw Error('草稿为空或过长，请重试。');
                if (type === 'qa' && !/(?:问|提问|问题)\s*[:：]\s*\S[\s\S]*?(?:答|回答|答案)\s*[:：]\s*\S/.test(txt)) {
                    throw Error('未生成完整问答，请重试。');
                }
                if (active !== req) return;
                if (req.signal.aborted) throw Error();
                if (!current(source)) { reset(); return; }
                review = source;
                suggestion.maxLength = limit;
                suggestion.value = txt;
                result.hidden = btn('adopt').disabled = false;
                status.textContent = '';
                suggestion.focus();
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
                if (active === req) { active = null; root.removeAttribute('aria-busy'); }
            }
        }
        toggle.onclick = () => panel.hidden ? open() : reset();
        btn('cancel').onclick = () => { reset(); toggle.focus(); };
        btn('polish').onclick = () => generate('polish');
        btn('qa').onclick = () => {
            if (!current(opened)) { reset(); return; }
            el('choices').hidden = true;
            el('question-box').hidden = false;
            status.textContent = '';
            question.focus();
        };
        btn('generate').onclick = () => generate('qa');
        suggestion.oninput = () => { btn('adopt').disabled = !suggestion.value.trim() || suggestion.value.length > max(); };
        btn('adopt').onclick = () => {
            if (!current(review)) { reset(); return; }
            const value = suggestion.value.trim();
            if (!value || value.length > max()) return;
            reset();
            field.value = value;
            field.dispatchEvent(new Event('input', {bubbles:true}));
            field.focus();
        };
        function keydown(event) {
            if (event.key === 'Escape' && !panel.hidden) {
                event.preventDefault(); event.stopPropagation(); reset(); toggle.focus();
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
            root.replaceChildren();
            delete root.__kunyuInlineAi;
        }};
        root.__kunyuInlineAi = controller;
        return controller;
    }
    window.KunyuInlineAI = Object.freeze({mount});
})();
