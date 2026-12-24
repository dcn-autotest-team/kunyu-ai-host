(function () {
    'use strict';
    const ui = document.getElementById('meetingAgendaDesk');
    const status = document.getElementById('agendaStatus');
    const avatarName = document.getElementById('agendaProgrammeAvatar');
    const voiceName = document.getElementById('agendaProgrammeVoice');
    const avatarImage = document.getElementById('agendaProgrammeImage');
    const avatarEmpty = document.getElementById('agendaProgrammeEmpty');
    const meetingTitleNode = document.getElementById('agendaMeetingTitle');
    let desk = null;
    /* 服务端节目单：本页 HTML 不在本单白名单内，按需加载唯一网络层。
       本地交接可独立使用；指定场次没有交接副本时须成功恢复才能继续。 */
    const planClientReady = (() => {
        if (globalThis.KunyuRehearsalPlan) return Promise.resolve(globalThis.KunyuRehearsalPlan);
        return new Promise(resolve => {
            const script = document.createElement('script');
            script.src = 'assets/js/rehearsal-plan-client.js?v=20261218-title-write-fallback&pair=1';
            script.defer = true;
            script.onload = () => resolve(globalThis.KunyuRehearsalPlan || null);
            script.onerror = () => resolve(null);
            document.head.append(script);
        });
    })();
    const planId = value => typeof value === 'string'
        && /^[A-Za-z0-9._:-]{1,64}$/.test(value) && value.replace(/\./g, '') !== '';
    const pageParams = new URLSearchParams(location.search);
    const pageRundown = (() => {
        const fromUrl = pageParams.get('rundown') || '';
        if (planId(fromUrl)) {
            try { sessionStorage.setItem('kunyu.rehearsal.rundown.v1', fromUrl); } catch (_) { /* ignore */ }
            return fromUrl;
        }
        try {
            const workspace = JSON.parse(sessionStorage.getItem('kunyu.demo.workspace') || 'null');
            if (planId(workspace?.rundownId)) return workspace.rundownId;
        } catch (_) { /* ignore */ }
        try { const saved = sessionStorage.getItem('kunyu.rehearsal.rundown.v1') || sessionStorage.getItem('kunyu.meeting-agenda.rundown') || ''; if (planId(saved)) return saved; } catch (_) { /* ignore */ }
        return '';
    })();
    let pageMeetingKey = '';
    try {
        pageMeetingKey = JSON.parse(sessionStorage.getItem('kunyu.demo.workspace') || 'null')?.meetingWorkspaceKey || '';
    } catch (_) { /* ignore */ }
    const rememberRundown = id => {
        if (!planId(id)) return;
        try { globalThis.KunyuRehearsalPlan?.remember?.(id); } catch (_) { /* ignore */ }
    };
    const saveAgendaPlan = cues => {
        if (embedded || !pageRundown || !cues || !globalThis.KunyuRehearsalPlan) return;
        try { globalThis.KunyuRehearsalPlan.save(pageRundown, pageMeetingKey || '', JSON.parse(KunyuKickoffCore.exportPlan(cues))); }
        catch (_) { /* 服务端同步失败不阻塞编辑 */ }
    };
    const flushThen = task => {
        let done = false;
        const run = () => { if (!done) { done = true; task(); } };
        try { Promise.resolve(globalThis.KunyuRehearsalPlan?.flush?.()).then(run, run); } catch (_) { run(); }
        setTimeout(run, 700); // 服务端不可达时不阻塞跳转
    };
    const templateError=status=>new Error(status===401||status===403
        ?'无权限读取我的模板，内置示例仍可使用。':'我的模板暂不可用，原节目单未更改。');
    async function loadTemplate(id=null){
        if(embedded){
            const bridge=new URLSearchParams(location.hash.slice(1)).get('template_bridge');
            if(!bridge)throw templateError();
            return new Promise((resolve,reject)=>{
                const {port1,port2}=new MessageChannel();
                const done=(result)=>{
                    clearTimeout(timer);port1.close();
                    if(result?.ok)resolve(result.data);else reject(templateError(result?.status));
                };
                const timer=setTimeout(()=>done(),6000);
                port1.onmessage=e=>done(e.data);
                window.parent.postMessage({type:'kunyu-agenda-template-read',bridge,id},'*',[port2]);
            });
        }
        const credential=window.KunyuControlToken?.get?.();
        const r=await fetch('./api/templates'+(id===null?'':'/'+id),{
            cache:'no-store',credentials:'same-origin',headers:credential?{'X-Control-Token':credential}:{}
        });
        const body=await r.json().catch(()=>null);
        if(!r.ok||body?.code!==0)throw templateError(r.status);
        return body.data;
    }
    const agendaMount = initialCues => ({ initialCues, loadTemplate,
        onPlanChange: () => {
            if (!embedded) window.KunyuMeetingFlow?.refreshPlan?.();
            // 组件保持无网络代码：plan 变更由页面 debounce 保存到服务端（内嵌编导台由父页负责）。
            if (desk) saveAgendaPlan(desk.getCues());
        }
    });
    const showRestoreBanner = version => {
        if (!ui) return;
        const old = ui.querySelector('[data-rehearsal-restore]');
        if (old) old.remove();
        const banner = document.createElement('p');
        banner.className = 'ma-note';
        banner.dataset.rehearsalRestore = 'server';
        banner.setAttribute('role', 'status');
        banner.textContent = '已恢复服务端节目单（v' + (Number(version) || '?') + '）';
        ui.prepend(banner);
    };
    const embedded = new URLSearchParams(location.search).get('embedded') === '1' && window.parent !== window;
    if (embedded) document.body.classList.add('agenda-embedded');
    if (embedded) {
        /* 内嵌时把内容高度回传父页，让 iframe 自适应，避免内层滚动条。 */
        const reportHeight = () => {
            if (window.parent === window) return;
            const h = Math.max(document.body.scrollHeight, document.documentElement.scrollHeight);
            window.parent.postMessage({ type: 'kunyu-agenda-height', height: h }, '*');
        };
        window.addEventListener('load', reportHeight);
        if (window.ResizeObserver) new ResizeObserver(reportHeight).observe(document.body);
        reportHeight();
    }

    const ask = (...args) => {
        if (window.KunyuMeetingAgendaDesk?.confirmAction) return KunyuMeetingAgendaDesk.confirmAction(...args);
        status.textContent = '确认窗口未加载，请刷新页面。';
        return false;
    };

    /* 独立页的主题由 theme.js 统一管理（localStorage 联动 + 图标）；内嵌时跟随父页消息，
       这里只同步页面配色，不写存储，避免子页反向覆盖父页选择。 */
    function applyTheme(value) {
        if (value !== 'dark' && value !== 'light') return;
        if (window.KunyuTheme) window.KunyuTheme.apply(value);
        else {
            document.documentElement.dataset.theme = value;
            document.documentElement.style.colorScheme = value;
        }
    }


    /* 会名随 rundown 身份：本机键优先；#926 起服务端记录也带可选的 title，换机/清缓存后
       由 rehearsal-plan-client 的镜像提供；换人换机不冒充同一场。
       #711：只认当前 rundown 自己的键；没有就不显示，绝不回退到上一场交接的标题或 kickoff 草稿桶。
       #715：localStorage 不可用（隐私/配额）时，读同标签页交接留下的 rundown 专属 sessionStorage 键；
       键里带 rundown id，因此另一场即使还有旧键也不会被借用。 */
    function showMeetingTitle() {
        if (!meetingTitleNode) return;
        let title = String(pageRundown ? globalThis.KunyuRehearsalPlan?.titleFor?.(pageRundown) || '' : '');
        if (!title && pageRundown) {
            try { title = String(sessionStorage.getItem('kunyu.meeting-agenda.title.v1.' + pageRundown) || ''); } catch (_) { /* ignore */ }
        }
        title = title.replace(/[\u0000-\u001f\u007f]/g, '').trim().slice(0, 48);
        meetingTitleNode.textContent = title ? '本场：' + title : '';
        meetingTitleNode.hidden = !title;
    }
    /* 本场定稿只用于节目形象/音色预览；内嵌和未定稿节目仍沿用节目设置。 */
    const programme = { voice: '', defaultVoice: '', voiceLabel: '', avatar: null, loaded: false, wings: false };
    const source = document.getElementById('agendaProgrammeSource');
    const originalSource = source?.textContent;
    const hostEdit = document.getElementById('agendaHostEdit');
    const mayChoose = () => !embedded && !pageMeetingKey && pageRundown &&
        !location.hash.startsWith('#plan=') && desk;
    const selectedHost = () => mayChoose() && window.KunyuRehearsalPlan?.hostFor?.(pageRundown);
    const readyToChoose = () => mayChoose() && !desk.hasUnsaved?.() &&
        ['idle','complete'].includes(desk.getState().phase);
    function hostContext() {
        if (!readyToChoose()) throw Error('请先保存修改。');
        return {id:pageRundown, plan:JSON.parse(KunyuKickoffCore.exportPlan(desk.getCues()))};
    }
    function syncPresenter() {
        if (!programme.loaded) return;
        const intended = embedded ? programme.embeddedPresenter :
            !pageMeetingKey && window.KunyuRehearsalPlan?.presenterFor?.(pageRundown);
        const wings = programme.supportsWings && (intended || 'a924-glide-b') === 'a924-glide-b';
        const pair = selectedHost();
        if (programme.wings === !!wings && programme.pair === (pair ? JSON.stringify(pair) : '')) return;
        programme.pair = pair ? JSON.stringify(pair) : '';
        programme.profile = pair || null;
        const chosen = pair && programme.choices?.find(a => a.id === pair.avatar_id);
        programme.still = !!(pair && !wings && pair.avatar_id !== programme.currentAvatar?.id);
        programme.avatar = pair && !wings ? chosen || null : programme.currentAvatar;
        programme.voice = pair?.voice || programme.currentVoice;
        programme.voiceLabel = programme.names?.[programme.voice] || (pair ? '' : programme.currentLabel);
        programme.wings = !!wings;
        window.KunyuRehearsalWings?.show(programme.wings);
        if (source) source.textContent = pair && !(wings || chosen) ? '本场形象已不可用，请重新选择' :
            programme.still ? '预览使用预览图和本场音色，正式上屏需确认' :
            pair || wings ? '本场预览 · 正式上屏需编导确认' : originalSource;
        renderProgramme();
    }

    /* 用户侧只读可读名称：音色 id、厂商前缀（如「Spark 音频」）和技术性括号都不进界面。 */
    const VENDOR_VOICE = /(音频|语音|科技|智能|Spark|TTS)/i;
    function readableVoice(label, id) {
        let text = String(label || '').replace(/[\u0000-\u001f\u007f]/g, '').trim();
        if (!text) return '';
        text = text.replace(/（([^）]*)）\s*$/, (whole, inner) =>
            /[一-龥]/.test(inner) || !/[A-Za-z0-9]/.test(inner) ? whole : '').trim();
        const parts = text.split('·').map(part => part.trim()).filter(Boolean);
        if (parts.length > 1 && VENDOR_VOICE.test(parts[0])) text = parts.slice(1).join(' · ');
        if (!text || (id && text === id)) return '';
        return text;
    }
    function voiceText() {
        const id = programme.voice || programme.defaultVoice || '';
        const label = readableVoice(programme.voiceLabel, id);
        const seed = programme.wings && window.KunyuRehearsalHost?.taiVoiceLabel?.(id);
        if (seed) return label || seed;
        if (label) return label;
        return id ? '节目音色' : '服务端默认音色';
    }

    function renderProgramme() {
        if (!programme.loaded) return;
        const avatar = programme.wings ? {name:'T·AI·小泰', image:'assets/a924-stage-poster.webp?v=20261216-tai-silver'} : programme.avatar;
        avatarName.textContent = avatar && avatar.name ? avatar.name : '节目未启用形象';
        voiceName.textContent = '音色：' + voiceText();
        if (avatar && avatar.image) {
            if (avatarImage.getAttribute('src') !== avatar.image) avatarImage.src = avatar.image;
            avatarImage.hidden = false;
            avatarEmpty.hidden = true;
        } else {
            avatarImage.hidden = true;
            avatarEmpty.hidden = false;
            avatarEmpty.textContent = programme.profile ? '暂无本场形象预览图' : '节目未启用形象';
        }
    }

    function applyProgramme(data) {
        data = data || {};
        programme.loaded = true;
        programme.voice = String(data.voice || '').trim();
        programme.defaultVoice = String(data.default_voice || '').trim();
        programme.voiceLabel = String(data.voice_label || '').trim();
        programme.avatar = data.avatar && typeof data.avatar === 'object' ? data.avatar : null;
        programme.supportsWings = data.supportsWings === true;
        programme.embeddedPresenter = data.presenter;
        programme.pair = null;
        programme.currentAvatar = programme.avatar;
        programme.currentVoice = programme.voice;
        programme.currentLabel = programme.voiceLabel;
        syncPresenter();
        renderProgramme();
    }

    function programmeFailed(message) {
        programme.loaded = true;
        programme.avatar = null;
        avatarName.textContent = '节目形象未同步';
        voiceName.textContent = '音色：未同步';
        avatarEmpty.hidden = false;
        avatarEmpty.textContent = message;
    }

    async function loadProgramme() {
        let payload = {};
        try {
            const [pRes, aRes] = await Promise.all([
                fetch('/api/programme', { cache: 'no-store' }),
                fetch('/api/avatar', { cache: 'no-store' })
            ]);
            const pJson = pRes.ok ? await pRes.json() : null;
            const aJson = aRes.ok ? await aRes.json() : null;
            if (!pJson) throw new Error('节目设置不可用');
            payload = (pJson.code === 0 && pJson.data) ? pJson.data : {};
            const list = (aJson && aJson.data && Array.isArray(aJson.data.avatars)) ? aJson.data.avatars : [];
            const current = list.find(a => a && a.avatar_id && a.in_use)
                || list.find(a => a && a.avatar_id && a.renderable) || null;
            programme.choices = list.filter(a => a?.avatar_id && (a === current || a.status === 'completed')).map(a => {
                const base = '/api/avatar/' + encodeURIComponent(a.avatar_id);
                const image = a.stage ? base + '/stage' : a.poster ? base + '/poster' : a.thumbnail ? base + '/thumbnail' : '';
                return {id:a.avatar_id, name:a.name || a.avatar_id, image};
            });
            const avatar = programme.choices.find(a => a.id === current?.avatar_id);
            applyProgramme({
                voice: payload.voice,
                default_voice: payload.default_voice,
                supportsWings: aJson?.code === 0 && Array.isArray(aJson.data?.procedural_presenters) &&
                    aJson.data.procedural_presenters.some(p => p?.kind === 'procedural-stage' && p.id === 'a924-glide-b'),
                avatar
            });
        } catch (_) {
            programmeFailed('读取节目设置失败');
            return;
        }
        /* 音色中文名（用户克隆才有描述）单独补一次，不阻塞形象显示。 */
        if (!programme.voice && !pageRundown) return;
        try {
            const vRes = await fetch('/api/host/voices', { cache: 'no-store' });
            if (!vRes.ok) return;
            const vJson = await vRes.json();
            const names = vJson && vJson.data && vJson.data.display_names;
            programme.names = names || {};
            if (names && names[programme.voice]) {
                programme.voiceLabel = String(names[programme.voice]);
                renderProgramme();
            }
        } catch (_) { /* 音色库不可达时保留音色 id */ }
    }

    if (embedded) window.addEventListener('message', event => {
        if (event.source !== window.parent || !event.data) return;
        const data = event.data;
        if (data.type === 'kunyu-agenda-theme') applyTheme(data.theme);
        if (data.type === 'kunyu-agenda-programme') {
            if (data.ok === false) programmeFailed('未从编导台同步到节目设置');
            else applyProgramme(data.programme || data);
        }
    });
    if (embedded) setTimeout(() => {
        if (!programme.loaded) programmeFailed('未从编导台同步到节目设置');
    }, 6000);
    else {
        loadProgramme();
        planClientReady.then(syncPresenter);
    }
    showMeetingTitle();
    planClientReady.then(showMeetingTitle);

    if (window.KunyuMeetingAgendaDesk) {
        (async () => {
            try {
                /* 交接单内嵌和独立打开都要能载入：编导台把交接单送到本页编辑。
                   #handoff 走一次性 sessionStorage（地址栏短）；内嵌沙箱拿不到同源存储，仍用 #plan=。 */
                let fragment = '';
                const requestedId = pageParams.get('rundown');
                if (!embedded && requestedId && !planId(requestedId)) throw Error('节目单编号无效。');
                let localMatches = !requestedId;
                if (!localMatches) {
                    try { localMatches = sessionStorage.getItem('kunyu.meeting-agenda.rundown') === requestedId; }
                    catch (_) { /* 无法核对归属时只读指定场次 */ }
                }
                if (location.hash === '#handoff' && localMatches) {
                    try {
                        fragment = sessionStorage.getItem('kunyu.meeting-agenda.incoming') || '';
                        /* 交接单只消费一次；留一份本标签页副本，刷新 #handoff 时还能恢复同一份运行单。 */
                        if (fragment) sessionStorage.setItem('kunyu.meeting-agenda.last-handoff', fragment);
                        else fragment = sessionStorage.getItem('kunyu.meeting-agenda.last-handoff') || '';
                        sessionStorage.removeItem('kunyu.meeting-agenda.incoming');
                    } catch (_) { fragment = ''; }
                } else if (location.hash.startsWith('#plan=')) {
                    fragment = new URLSearchParams(location.hash.slice(1)).get('plan') || '';
                } else if (pageParams.get('from') && localMatches) {
                    /* 流程条“上一步”从编导台回来：按本标签页的交接单恢复议程，不退回默认模板。 */
                    try {
                        fragment = sessionStorage.getItem('kunyu.console.agenda') ||
                            sessionStorage.getItem('kunyu.meeting-agenda.last-handoff') || '';
                    } catch (_) { fragment = ''; }
                }
                // #plan= 是地址栏里的编码串，其余来源（sessionStorage）都是原始 JSON，不能再解码一次。
                const planText = fragment;
                let initialCues = planText ? KunyuKickoffCore.importPlan(planText) : undefined;
                let serverVersion = 0;
                // 没有指定场次时才可用默认范例。指定场次恢复失败时不挂载编辑器，
                // 否则下一步和自动保存会把范例作为本场节目单交给编导台。
                if (!planText && pageRundown && !embedded) {
                    const client = await planClientReady;
                    if (!client) throw Error('节目单服务未加载。');
                    const record = await client.load(pageRundown, pageMeetingKey || '');
                    if (!record?.plan) throw Error('未找到本场节目单。');
                    if (record.rundown_id != null && record.rundown_id !== pageRundown) {
                        throw Error('收到的不是本场节目单。');
                    }
                    initialCues = KunyuKickoffCore.importPlan(JSON.stringify(record.plan));
                    serverVersion = Number(record.version) || 0;
                    syncPresenter();
                    rememberRundown(pageRundown);
                    showMeetingTitle();
                }
                desk = KunyuMeetingAgendaDesk.mount(ui, agendaMount(initialCues));
                window.KunyuMeetingFlow?.refreshPlan?.();
                if (serverVersion) showRestoreBanner(serverVersion);
                if (mayChoose()) planClientReady.then(client => {
                    if(location.hash==='#handoff'&&planText&&client?.freshTai?.(pageRundown)){
                        void client.completeTaiHandoff?.(pageRundown,JSON.parse(planText))
                            ?.then(syncPresenter).catch(()=>{ /* offline draft remains usable */ });
                    }
                    syncPresenter();
                    window.KunyuRehearsalHost?.mount(hostEdit, {
                        context:hostContext,
                        saved() { syncPresenter(); status.textContent = '已保存到本场。'; }
                    });
                });
                if (initialCues) status.textContent = '已载入 ' + initialCues.length + ' 个环节。';
            } catch (err) {
                const note = document.createElement('p');
                note.className = 'ma-note';
                note.setAttribute('role', 'alert');
                note.textContent = '节目单未载入，暂不能交接。' + err.message;
                const retry = document.createElement('button');
                retry.type = 'button';
                retry.className = 'agenda-action-btn';
                retry.textContent = '重新加载节目单';
                retry.onclick = () => location.reload();
                ui.replaceChildren(note, retry);
            }
        })();
    } else {
        ui.textContent = '议程组件未能加载，请刷新页面。';
    }

    /* 编导台把交接单送到本页编辑；改好后从这里带回编导台（只载入运行单，不启动播报）。
       唯一入口是流程条的「下一步」，页头不再放第二个同名按钮。 */
    async function handoffToDirector() {
        if (embedded) return;
        if (!desk) {
            ui.querySelector('button')?.focus();
            return;
        }
        if (desk.hasUnsaved?.()) { status.textContent = '请先在「编排议程」里保存当前环节，再交接。'; return; }
        try {
            const cues = desk.getCues();
            if (!cues.length) { status.textContent = '议程为空，无法交接。'; return; }
            const plan = KunyuKickoffCore.exportPlan(cues);
            if (!await ask('交给正式编导台？', '将载入当前 ' + cues.length + ' 个环节，不会开始播报。', '载入节目单')) return;
            if (!desk || desk.hasUnsaved?.() ||
                KunyuKickoffCore.exportPlan(desk.getCues()) !== plan) {
                status.textContent = '节目单或当前状态已变化，请重新确认。';
                return;
            }
            saveAgendaPlan(cues);
            if (selectedHost()) {
                const client = window.KunyuRehearsalPlan;
                if (!await client.verifyHost(pageRundown, JSON.parse(plan)) ||
                    !readyToChoose() || KunyuKickoffCore.exportPlan(desk.getCues()) !== plan) {
                    status.textContent = '节目单或主持人已变化，请核对后再交接。';
                    return;
                }
            }
            try { sessionStorage.setItem('kunyu.meeting-agenda.rundown', pageRundown); sessionStorage.setItem('kunyu.rehearsal.rundown.v1', pageRundown); } catch (_) { /* ignore */ }
            sessionStorage.setItem('kunyu.console.agenda', plan);
            sessionStorage.setItem('kunyu.meeting-agenda.last-handoff', plan);
            if (window.KunyuMeetingFlow) {
                window.KunyuMeetingFlow.markPlan('agenda');
                window.KunyuMeetingFlow.markHandoff?.(plan);
            }
            // 交接跳转前把挂起的保存送出去；rundown 走 sessionStorage，URL 形状保持不变。
            flushThen(() => location.assign('console.html?agenda=loaded#meetingAgenda'));
        } catch (err) {
            status.textContent = '交接未完成：' + (err.message || '无法生成节目单。');
        }
    }

    /* 409 不自动覆盖：用服务端 = 重新载入服务端当前一份；保留本地 = 先 GET 最新 version 再 PUT 一次。 */
    window.addEventListener('kunyu:rehearsal-plan-conflict', event => {
        const detail = event.detail || {};
        const id = planId(detail.rundownId) ? detail.rundownId : pageRundown;
        if (!id || embedded || !globalThis.KunyuRehearsalPlan) return;
        globalThis.KunyuRehearsalPlan.showConflict(detail, {
            useServer: async () => {
                const record = await globalThis.KunyuRehearsalPlan.load(id, pageMeetingKey || '');
                if (!record || !record.plan) throw Error('服务端没有可恢复的节目单');
                try { desk?.destroy?.(); } catch (_) { /* ignore */ }
                desk = null;
                const cues = KunyuKickoffCore.importPlan(JSON.stringify(record.plan));
                desk = KunyuMeetingAgendaDesk.mount(ui, agendaMount(cues));
                window.KunyuMeetingFlow?.refreshPlan?.();
                syncPresenter();
                showRestoreBanner(record.version || 0);
                status.textContent = '已载入服务端节目单（v' + (record.version || '?') + '）。';
            },
            keepLocal: async () => {
                if (!desk) throw Error('议程尚未载入');
                const result = await globalThis.KunyuRehearsalPlan.overwrite(id, pageMeetingKey || '',
                    JSON.parse(KunyuKickoffCore.exportPlan(desk.getCues())));
                syncPresenter();
                status.textContent = '已覆盖服务端节目单（v' + (result.version || '?') + '）。';
            },
        });
    });

    /* 另一窗口保存成功的广播（2026-12-11）：本页空闲就静默换成新版议程，不弹横幅。
       页面在编辑（.ma-editor 是 <dialog>）或议程没载入时返回 false，客户端只提示、不动版本镜像。 */
    planClientReady.then(client => {
        if (!client || typeof client.onRemote !== 'function') return;
        client.onRemote(detail => {
            if (embedded || !desk || !detail || !detail.plan || !pageRundown) return false;
            if (String(detail.rundownId || '') !== pageRundown) return false;
            if (document.querySelector('dialog[open]')) return false;
            try {
                try { desk?.destroy?.(); } catch (_) { /* ignore */ }
                desk = null;
                const cues = KunyuKickoffCore.importPlan(JSON.stringify(detail.plan));
                desk = KunyuMeetingAgendaDesk.mount(ui, agendaMount(cues));
                window.KunyuMeetingFlow?.refreshPlan?.();
                queueMicrotask(syncPresenter); // Mirror updates after successful adoption.
                status.textContent = '已同步其他窗口的节目单（v' + (detail.version || '?') + '）。';
                return true;
            } catch (_) { return false; }
        });
    });

    /* 会议主线：下一步交给正式编导台；交接时记下“已交接”供流程条显示。
       内嵌在编导台时不注册，父页已有自己的流程条与交接。 */
    if (!embedded && window.KunyuMeetingFlow) {
        window.KunyuMeetingFlow.onNext = handoffToDirector;
        window.KunyuMeetingFlow.planText = () => desk ? KunyuKickoffCore.exportPlan(desk.getCues()) : '';
        window.KunyuMeetingFlow.refreshPlan?.();
    }
}());
