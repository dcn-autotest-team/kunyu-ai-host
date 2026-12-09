// This panel can read evidence and fill local drafts, but cannot send show commands.
'use strict';
window.createMaterialDesk = function ({api, hasDraft, confirmReplace, useDraft}) {
    const $ = id => document.getElementById(id);
    const question = $('materialQuestion'), pack = $('materialPack'), status = $('materialStatus');
    const messages = {
        no_meeting: '还没有正在进行的会议或已准备的会议。请先在会议主持页准备本场资料。',
        unbound: '这场会议没有专属资料。请让主持人确认本场会议和资料是否对应。',
        building: '资料还在准备中。你可以继续其他操作，稍后再查。',
        empty: '这场会议还没有资料。请先在对应会议的主持页打开「会议资料」添加文件。',
        no_match: '没找到可以引用的原文。试试更具体的关键词，例如项目名或议程名称。',
        busy: '还有一条资料正在查询，请稍后再点「查找」。',
        timeout: '这次查找用时较长，已停止等待。可以稍后再查，不影响现场。',
        unavailable: '暂时读不到资料。请稍后重试，或让主持人检查本场资料。',
        changed: '会议已经变化。请重新读取当前会议，再查一次。',
    };
    let active = false, version = 0, phase = '', scope = '', result = null;

    function buttons() {
        $('btnMaterialFind').disabled = !scope || !!phase || !question.value.trim();
        $('btnMaterialSpeech').disabled = !result?.excerpt || !!phase;
        $('btnMaterialGraphic').disabled = !result || !!phase;
        $('materialForm').setAttribute('aria-busy', String(!!phase));
    }
    function clearResult() {
        result = null;
        $('materialResult').hidden = true;
        for (const id of ['materialExcerpt', 'materialSource', 'materialPassage']) $(id).textContent = '';
    }
    function request(search = false) {
        const params = new URLSearchParams();
        if (pack.value) params.set('pack', pack.value);
        if (search && scope) params.set('scope', scope);
        const path = '/api/show/materials' + (params.size ? '?' + params.toString() : '');
        return api(path, search ? {method: 'POST', timeout: 5000, headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({question: question.value.trim()})} : {timeout: 5000});
    }
    function trouble(err) {
        return err?.status === 401 ? '这台编导台还没有查看权限。请让现场负责人在「编导台设置」中授权后重试。'
            : err?.name === 'AbortError' ? messages.timeout : '没有连上资料服务。请检查连接后重试。';
    }
    function stale() {
        clearResult();
        scope = '';
        $('materialMeeting').textContent = '';
        status.textContent = messages.changed;
        $('btnMaterialRefresh').hidden = false;
    }
    async function readMeeting(resetPack) {
        const seq = ++version;
        phase = 'context'; scope = ''; clearResult();
        if (resetPack) { pack.value = ''; $('materialPackField').hidden = true; }
        $('materialMeeting').textContent = '';
        $('btnMaterialRefresh').hidden = true;
        status.textContent = '正在确认本场会议…'; buttons();
        try {
            const {data} = await request();
            if (seq !== version) return;
            if (data.status === 'active' && data.scope) {
                scope = data.scope;
                $('materialMeeting').textContent = (pack.value ? '会前准备：' : '当前会议：') + data.title;
                status.textContent = '输入问题或关键词，再点「查找」。';
            } else if (data.status === 'choose_pack') {
                pack.replaceChildren(new Option('请选择会议', ''));
                for (const item of data.packs) pack.add(new Option([item.title, item.date].filter(Boolean).join(' · '), item.id));
                $('materialPackField').hidden = false;
                status.textContent = '还未开始听会。按名称选一场会议就能查资料，不需要启动数字人。';
            } else {
                status.textContent = messages[data.status] || messages.unavailable;
                $('btnMaterialRefresh').hidden = false;
            }
        } catch (err) {
            if (seq === version) { status.textContent = trouble(err); $('btnMaterialRefresh').hidden = false; }
        } finally {
            if (seq === version) { phase = ''; buttons(); }
        }
    }
    async function search(event) {
        event.preventDefault();
        if (!active || !scope || phase || !question.value.trim()) return;
        const seq = ++version;
        clearResult(); phase = 'search'; buttons(); status.textContent = '正在资料里找原文…';
        try {
            const {data} = await request(true);
            if (seq !== version) return;
            if (['no_meeting', 'changed', 'choose_pack', 'unbound'].includes(data.status)) return stale();
            if (data.status !== 'found') { status.textContent = messages[data.status] || messages.unavailable; return; }
            if (data.scope !== scope) return stale();
            result = data;
            const cite = data.citation;
            $('materialSource').textContent = [cite.title, cite.page ? '第 ' + cite.page + ' 页' : '', cite.section].filter(Boolean).join(' · ');
            $('materialPassage').textContent = data.text;
            $('materialExcerpt').textContent = data.excerpt || '这段资料不宜直接朗读，请查看原文。';
            $('materialEvidence').open = !data.excerpt;
            $('materialResult').hidden = false;
            status.textContent = '找到相关原文。请先核对内容是否回答了你的问题。';
        } catch (err) {
            if (seq === version) status.textContent = trouble(err);
        } finally {
            if (seq === version) { phase = ''; buttons(); }
        }
    }
    async function prepare(kind) {
        if (!active || phase || !result || (kind === 'speech' && !result.excerpt)) return;
        const seq = ++version, hit = result;
        phase = 'draft'; buttons();
        try {
            if (hasDraft(kind, hit) && !await confirmReplace(kind)) return;
            if (seq !== version) return;
            // A lookup can stay on screen through a meeting change. Don't transfer
            // the old meeting's evidence into a fresh draft.
            const {data} = await request();
            if (seq !== version) return;
            if (['timeout', 'busy', 'unavailable'].includes(data.status)) {
                status.textContent = messages[data.status] + ' 草稿未改动。';
                return;
            }
            if (data.status !== 'active' || data.scope !== hit.scope) return stale();
            useDraft(kind, hit, question.value.trim());
        } catch (err) {
            if (seq === version) status.textContent = trouble(err);
        } finally {
            if (seq === version) { phase = ''; buttons(); }
        }
    }
    $('materialForm').addEventListener('submit', search);
    question.addEventListener('input', () => {
        if (phase !== 'context') {
            ++version; phase = ''; clearResult();
            if (scope) status.textContent = '输入问题或关键词，再点「查找」。';
        }
        buttons();
    });
    pack.addEventListener('change', () => readMeeting(!pack.value));
    $('btnMaterialRefresh').addEventListener('click', () => readMeeting(true));
    $('btnMaterialSpeech').addEventListener('click', () => prepare('speech'));
    $('btnMaterialGraphic').addEventListener('click', () => prepare('graphic'));
    return {
        open() { active = true; question.focus(); readMeeting(true); },
        leave() {
            if (!active) return;
            active = false; ++version; phase = ''; scope = ''; clearResult();
        },
    };
};
