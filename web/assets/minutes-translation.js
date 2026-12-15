// 主持人页专用：只有手动选语言才请求翻译。原始 Markdown 始终独立保存。
(function () {
    'use strict';

    const titles = { en: 'Minutes (EN)', ja: '議事録 (JA)', ko: '회의록 (KO)' };
    const byId = id => document.getElementById(id);

    // 译文中的标题、时间和分隔符也会翻译，不能再用中文结构化解析器筛选。
    // 只识别标题及列表的外观；正文、HTML、链接和模型输出均当作文本。
    function section(title, markdown, lang) {
        const box = document.createElement('section');
        if (lang) box.lang = lang;
        const heading = document.createElement('h2');
        heading.textContent = title;
        box.appendChild(heading);
        for (const line of markdown.split(/\r?\n/)) {
            if (!line.trim()) continue;
            const match = /^#{1,6}\s+(.+)$/.exec(line);
            const row = document.createElement(match ? 'h3' : 'p');
            row.textContent = match ? match[1] : line.replace(/^\s*[-*]\s+/, '• ');
            box.appendChild(row);
        }
        return box;
    }

    window.createMinutesTranslation = function ({ download, clearFeedback }) {
        const controls = byId('translationTools');
        const language = byId('minutesLanguage');
        const status = byId('translationStatus');
        const retry = byId('retryTranslation');
        const save = byId('saveTranslation');
        const body = byId('translationBody');
        let source = null;
        let pending = null;
        let output = null;

        function cancel() {
            if (pending) pending.abort();
            pending = null;
            body.removeAttribute('aria-busy');
        }

        function restore() {
            cancel();
            output = null;
            save.hidden = retry.hidden = true;
            status.textContent = '';
            body.querySelector('[lang]')?.remove();
        }

        function reset() {
            restore();
            source = null;
            language.value = '';
            controls.hidden = body.hidden = true;
            body.replaceChildren();
        }

        function show(active) {
            if (!active && pending) {
                restore();
                language.value = '';
            }
            controls.hidden = body.hidden = !active;
            if (!active || !source || body.childElementCount) return;
            body.appendChild(section('原文', source.markdown));
            language.disabled = !source.file;
            if (!source.file) status.textContent = '无法确定本场纪要，请从目录选择后再翻译。';
        }

        async function translate() {
            clearFeedback();
            restore();
            const lang = language.value;
            if (!source?.file || !Object.hasOwn(titles, lang)) return;
            const controller = new AbortController();
            pending = controller;
            status.textContent = '正在翻译全文，可以先看原文…';
            body.setAttribute('aria-busy', 'true');
            // 服务端每场至多 200 个单元，单次 3 秒、并发 2，不能套用普通 GET 短超时。
            const timeout = setTimeout(() => controller.abort(), 310000);
            try {
                const query = new URLSearchParams({ lang });
                if (source.meetingId && source.meetingId !== 'default') {
                    query.set('meeting_id', source.meetingId);
                }
                const response = await fetch(source.url + '&' + query, {
                    cache: 'no-store', mode: 'same-origin', signal: controller.signal
                });
                if (!response.ok) throw new Error();
                const result = await response.json();
                if (pending !== controller) return;
                const data = result?.data;
                if (result?.code !== 0 || data?.lang !== lang || data.file !== source.file ||
                    (query.has('meeting_id') && data.meeting_id !== source.meetingId) ||
                    typeof data.md !== 'string' || !data.md.trim() || data.md.trim() === source.markdown.trim() ||
                    !Number.isSafeInteger(data.translated) || !Number.isSafeInteger(data.total) ||
                    data.translated <= 0 || data.translated > data.total ||
                    typeof data.translation_unavailable !== 'boolean' || typeof data.truncated !== 'boolean') {
                    throw new Error();
                }
                const partial = data.truncated || data.translation_unavailable || data.translated < data.total;
                const title = titles[lang] + (partial ? ' · 部分译文' : '');
                body.prepend(section(title, data.md, lang));
                output = { title, text: data.md, lang, partial };
                status.textContent = partial
                    ? '部分译文 · 未翻译的内容已保留原文。'
                    : '译文在前，原文在后。';
                save.hidden = false;
                retry.hidden = !partial || data.truncated;
            } catch {
                if (pending !== controller) return;
                status.textContent = '译文暂不可用，原文已保留。';
                retry.hidden = false;
            } finally {
                clearTimeout(timeout);
                if (pending === controller) {
                    pending = null;
                    body.removeAttribute('aria-busy');
                }
            }
        }

        language.addEventListener('change', translate);
        retry.addEventListener('click', translate);
        save.addEventListener('click', () => {
            if (!source || !output) return;
            const text = output.title + '\n\n' + output.text + '\n\n原文\n\n' + source.markdown;
            const name = source.file.replace(/\.md$/i, '').replace(/[^\p{L}\p{N}._-]/gu, '_').slice(0, 60);
            const suffix = output.partial ? '-partial' : '';
            download(new Blob(['\uFEFF', text], { type: 'text/plain;charset=utf-8' }),
                (name || 'minutes') + '-' + output.lang + '-bilingual' + suffix + '.txt');
        });
        byId('bilingualTab').hidden = false;
        return {
            reset, show,
            setSource(doc) { source = doc; },
            copyLabel() {
                if (!output) return '原文';
                return output.partial ? '双语全文（部分译文）' : '双语全文';
            }
        };
    };
})();
