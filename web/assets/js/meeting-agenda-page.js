(function () {
    'use strict';
    const ui = document.getElementById('meetingAgendaDesk');
    const status = document.getElementById('agendaAudioStatus');
    const audio = document.getElementById('agendaAudio');
    const audition = document.getElementById('agendaVoiceAudition');
    const avatarName = document.getElementById('agendaProgrammeAvatar');
    const voiceName = document.getElementById('agendaProgrammeVoice');
    const avatarImage = document.getElementById('agendaProgrammeImage');
    const avatarEmpty = document.getElementById('agendaProgrammeEmpty');
    const stage = document.getElementById('agendaProgrammeStage');
    const stageVideo = document.getElementById('agendaProgrammeVideo');
    const stageCaption = document.getElementById('agendaProgrammeCaption');
    const stageCaptionText = document.getElementById('agendaProgrammeCaptionText');
    const liveBar = document.getElementById('agendaLive');
    const liveState = document.getElementById('agendaLiveState');
    const liveConnect = document.getElementById('agendaLiveConnect');
    const liveRelease = document.getElementById('agendaLiveRelease');
    const liveFrame = document.getElementById('agendaLiveFrame');
    const meetingTitleNode = document.getElementById('agendaMeetingTitle');
    let active = null;
    let auditionCtl = null;
    let desk = null;
    /* 服务端彩排节目单：本页 HTML 不在本单白名单内，按需加载唯一网络层。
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
        catch (_) { /* 服务端同步失败不阻塞彩排 */ }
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
    const agendaMount = initialCues => ({ createController, initialCues, liveReady, loadTemplate,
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
    /* 独立页用 18830 渲出的 MP4 演数字人；内嵌编导台里主舞台已有一路
       数字人，彩排只出声，不再重复占用渲染卡。 */
    let videoBlocked = '';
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

    /* ── 播控：默认隔离彩排；只有显式 ?rehearsal=1&remote=1（或本机）才接真实舞台。
       租约单持有：接管后编导台自动只读，现场播报由本页发出。 ── */
    const live = window.KunyuRehearsal || null;
    let liveSig = '', liveChanging = false;
    const ask = (...args) => {
        if (window.KunyuMeetingAgendaDesk?.confirmAction) return KunyuMeetingAgendaDesk.confirmAction(...args);
        status.textContent = '确认窗口未加载，请刷新页面。';
        return false;
    };
    const liveWritable = () => !!(live && live.status && live.status().writable);
    const liveStageOnline = () => !!(live && live.status && live.status().stageOnline);
    const liveReady = () => !!(live && live.enabled && liveWritable() && liveStageOnline());

    function liveTarget() {
        const u = new URL(location.href);
        u.searchParams.set('rehearsal', '1');
        u.searchParams.set('remote', '1');
        return u.href;
    }

    /* 状态条只反映可见事实：未接播控 / 未接管 / 已接管（大屏在线/离线）。
       租约变化会触发编导台重绘，让「开始正式主持」按钮出现或收回。 */
    function refreshLiveBar() {
        if (!liveBar) return;
        if (embedded || !live) { liveBar.hidden = true; return; }
        liveBar.hidden = false;
        const requested = !!live.requested, enabled = !!live.enabled;
        const st = enabled ? live.status() : null;
        let text, tone = 'idle';
        if (!enabled) {
            text = requested ? '本机未开放播控' : '未接播控';
            tone = requested ? 'blocked' : 'idle';
        } else if (st && st.writable) {
            text = st.stageOnline ? '已接管 · 大屏在线' : '已接管 · 大屏离线';
            tone = st.stageOnline ? 'live' : 'warn';
        } else {
            const holder = st && st.lease && st.lease.actor;
            text = holder ? ('播控由 ' + holder + ' 持有') : '未接管播控';
        }
        liveState.textContent = text;
        liveBar.dataset.tone = tone;
        const writable = !!(enabled && st && st.writable);
        const blocked = !!(requested && !enabled);
        liveConnect.hidden = writable;
        liveConnect.textContent = '接管播控';
        liveConnect.disabled = liveChanging || blocked || writable;
        liveConnect.title = blocked ? '本机未开放播控，请从本机或带 remote=1 打开。' : '';
        liveRelease.hidden = !writable;
        liveRelease.disabled = liveChanging || !writable;
        const sig = [enabled, !!(st && st.writable), !!(st && st.stageOnline)].join('|');
        syncPresenter();
        if (sig !== liveSig) { liveSig = sig; desk?.refresh?.(); syncLiveFrame(); }
    }

    async function connectLive() {
        if (!live || liveChanging) {
            if (liveChanging) status.textContent = '正在处理播控操作，请稍候。';
            return;
        }
        if (!live.enabled) {
            const phase = desk?.getState?.().phase;
            if (['running', 'waiting', 'taken-over'].includes(phase)) {
                status.textContent = '先结束当前预览，再接管播控。';
                return;
            }
            if (desk?.hasUnsaved?.() && !await ask('接管播控？', '本页将重新加载，未保存的环节修改会丢失。', '继续接管')) return;
            location.assign(liveTarget());
            return;
        }
        if (liveWritable()) {
            status.textContent = '本页已接管播控，无需重复接管。';
            refreshLiveBar();
            return;
        }
        const lease = live.state?.lease?.id;
        if (!await ask('接管本场播控？', '现场播报将由本页发出，编导台将变为只读。', '接管播控')) return;
        // Polling continues behind a modal. Never take control from a different holder.
        if (liveChanging || liveWritable() || lease !== live.state?.lease?.id) {
            status.textContent = '播控状态已变化，请重新确认。';
            return;
        }
        liveChanging = liveConnect.disabled = true;
        status.textContent = '正在接管播控…';
        try {
            await live.takeover();
            status.textContent = '已接管播控。';
        } catch (err) {
            status.textContent = '接管失败：' + (err.message || '请确认舞台在线');
        } finally {
            liveChanging = false;
            refreshLiveBar();
        }
    }

    async function releaseLive() {
        if (!live || liveChanging) {
            if (liveChanging) status.textContent = '正在处理播控操作，请稍候。';
            return;
        }
        if (!liveWritable()) {
            status.textContent = '当前未接管播控，无需交还。';
            refreshLiveBar();
            return;
        }
        const phase = desk?.getState?.().phase;
        if (['running', 'waiting', 'taken-over'].includes(phase)) {
            status.textContent = '先结束本轮正式主持，再交还播控。';
            return;
        }
        const lease = live.status().leaseId;
        if (!await ask('交还播控？', '交还后本页只能查看，不能再向会场播报。', '交还播控')) return;
        if (liveChanging || !liveWritable() || lease !== live.status().leaseId ||
            ['running', 'waiting', 'taken-over'].includes(desk?.getState?.().phase)) {
            status.textContent = '播控状态已变化，请重新确认。';
            return;
        }
        liveChanging = liveRelease.disabled = true;
        status.textContent = '正在交还播控…';
        try {
            await live.release();
            status.textContent = '已交还播控。';
        } catch (err) {
            status.textContent = '交还未确认：' + (err.message || '请核对播控状态');
        } finally {
            liveChanging = false;
            refreshLiveBar();
        }
    }

    /* 接上播控后把舞台实时帧贴到节目形象位置：既能看到导播画面，
       也避免页面和真实播出脱节。没有新帧时保留上一帧，不闪回静态图。 */
    let liveFrameTimer = 0, liveFrameBusy = false, liveFrameTs = 0, liveFrameUrl = '';
    function dropLiveFrame() {
        liveFrame.hidden = true;
        if (liveFrameUrl) { try { URL.revokeObjectURL(liveFrameUrl); } catch (_) { /* 已释放 */ } liveFrameUrl = ''; }
        liveFrameTs = 0;
    }
    function syncLiveFrame() {
        const on = !stage.hasAttribute('data-local-preview') && !embedded &&
            !!live && live.enabled && liveStageOnline() && !document.hidden;
        if (on && !liveFrameTimer) {
            liveFrameTimer = setInterval(pollLiveFrame, 600);
            pollLiveFrame();
        } else if (!on && liveFrameTimer) {
            clearInterval(liveFrameTimer);
            liveFrameTimer = 0;
            dropLiveFrame();
        }
    }
    async function pollLiveFrame() {
        if (liveFrameBusy || document.hidden || !live || !live.enabled || !liveStageOnline()) return;
        const owner = liveFrameTimer;
        liveFrameBusy = true;
        try {
            const res = await fetch('/api/show/frame?ts=' + Date.now(),
                { cache: 'no-store', signal: AbortSignal.timeout(1500) });
            const ts = Number(res.headers.get('X-Frame-Ts') || 0);
            const fw = Number(res.headers.get('X-Frame-Width') || 0);
            const fh = Number(res.headers.get('X-Frame-Height') || 0);
            if (!res.ok || !ts || (fw && fw < 64) || (fh && fh < 64) || ts === liveFrameTs) return;
            const blob = await res.blob(), url = URL.createObjectURL(blob);
            const probe = new Image();
            probe.src = url;
            try { await probe.decode(); } catch (_) { URL.revokeObjectURL(url); return; }
            // A late reply must not cover a local preview or a newer stage connection.
            if (!owner || owner !== liveFrameTimer || document.hidden || !liveStageOnline()) {
                URL.revokeObjectURL(url);
                return;
            }
            const prev = liveFrameUrl;
            liveFrame.src = url;
            liveFrame.hidden = false;
            liveFrameUrl = url;
            liveFrameTs = ts;
            if (prev) setTimeout(() => { try { URL.revokeObjectURL(prev); } catch (_) { /* 已释放 */ } }, 1500);
        } catch (_) { /* 舞台离线/超时：保留上一帧 */ }
        finally { liveFrameBusy = false; }
    }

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
    /* 本场定稿只用于独立彩排。内嵌、播控和未定稿节目仍沿用节目设置。 */
    const programme = { voice: '', defaultVoice: '', voiceLabel: '', avatar: null, loaded: false, wings: false };
    const source = document.getElementById('agendaProgrammeSource');
    const originalSource = source?.textContent;
    const hostEdit = document.getElementById('agendaHostEdit');
    const mayChoose = () => !embedded && !live?.enabled && !pageMeetingKey && pageRundown &&
        !location.hash.startsWith('#plan=') && desk;
    const selectedHost = () => mayChoose() && window.KunyuRehearsalPlan?.hostFor?.(pageRundown);
    const readyToChoose = () => mayChoose() && !desk.hasUnsaved?.() && !auditionCtl &&
        ['idle','complete'].includes(desk.getState().phase);
    function hostContext() {
        if (!readyToChoose()) throw Error('请先保存修改。');
        return {id:pageRundown, plan:JSON.parse(KunyuKickoffCore.exportPlan(desk.getCues()))};
    }
    function syncPresenter() {
        if (!programme.loaded) return;
        const intended = embedded ? programme.embeddedPresenter :
            !pageMeetingKey && window.KunyuRehearsalPlan?.presenterFor?.(pageRundown);
        const wings = programme.supportsWings && (live?.enabled && live.state?.meeting?.running
            ? live.state.display?.presenter : intended || live?.state?.display?.presenter || 'a924-glide-b') === 'a924-glide-b';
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
        const name = document.querySelector('#agendaProgrammeCaption .agenda-caption-name');
        if (name) name.textContent = '小泰';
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
        if (audio.checked || (programme.wings && status.textContent.startsWith('默认静音'))) status.textContent = audioStatusText();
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

    /* 节目音色试演：按句切成小段，逐段请求 /api/tts/preview 再播放。
       仅提交节目单的编号与版本，实际音色由服务端按同一份定稿读取。 */
    function splitCue(text) {
        const max = 600;
        let rest = String(text || '').replace(/\s+/g, ' ').trim();
        const parts = [];
        while (rest.length > max) {
            let cut = -1;
            for (let i = max; i > max / 2; i--) {
                if ('。！？；，、'.indexOf(rest[i - 1]) >= 0) { cut = i; break; }
            }
            if (cut < 0) cut = max;
            parts.push(rest.slice(0, cut).trim());
            rest = rest.slice(cut).trim();
        }
        if (rest) parts.push(rest);
        return parts;
    }

    /* 数字人画面按 90 字左右切段：18830 渲一段约等于音频时长的 0.5–0.7 倍，
       段落太长会让首段等待过久；短段还能在播放当前段时预取下一段。 */
    function splitVideoCue(text) {
        const max = 90;
        let rest = String(text || '').replace(/\s+/g, ' ').trim();
        const parts = [];
        while (rest.length > max) {
            let cut = -1;
            for (let i = max; i > max / 2; i--) {
                if ('。！？；，、'.indexOf(rest[i - 1]) >= 0) { cut = i; break; }
            }
            if (cut < 0) cut = max;
            parts.push(rest.slice(0, cut).trim());
            rest = rest.slice(cut).trim();
        }
        if (rest) parts.push(rest);
        return parts;
    }

    function videoAllowed() {
        return !embedded && !videoBlocked && !programme.wings && !programme.still;
    }

    function previewRequest(text,signal) {
        const headers = { 'Content-Type':'application/json' };
        const body = {text};
        if (selectedHost() && !programme.profile) throw Error('请等待本场主持人载入后重试。');
        if (programme.profile) {
            if (JSON.stringify(selectedHost()) !== programme.pair) throw Error('本场主持人已更新，请重新载入。');
            body.rehearsal = {rundown_id:pageRundown,version:window.KunyuRehearsalPlan.versionOf(pageRundown)};
            const token = window.KunyuControlToken?.get?.();
            if (token) headers['X-Control-Token'] = token;
        }
        return {method:'POST',headers,body:JSON.stringify(body),signal,redirect:'error'};
    }

    async function fetchVideo(text, signal) {
        const res = await fetch('/api/agenda/video',previewRequest(text,signal));
        if (!res.ok) {
            let message = '数字人画面生成失败（HTTP ' + res.status + '）。';
            let code = '';
            try {
                const payload = await res.json();
                if (payload && payload.message) message = payload.message;
                if (payload && payload.code) code = String(payload.code);
            } catch (_) { /* 非 JSON 错误响应 */ }
            const err = new Error(message);
            err.status = res.status;
            err.code = code;
            throw err;
        }
        return res.blob();
    }

    /* 字幕按标点切句、按字数估时。MP4 的音轨就是数字人口型的来源，
       这里只负责把同一段文本按时序贴到画面上。 */
    function splitCaptions(text, max) {
        const clean = String(text || '').replace(/\s+/g, ' ').trim();
        if (!clean) return [];
        const sentences = clean.match(/[^。！？；!?;]+[。！？；!?;]?/g) || [clean];
        const chunks = [];
        for (const sentence of sentences) {
            let rest = sentence.trim();
            while (rest.length > max) {
                let cut = max;
                for (let i = max; i > max / 2; i--) {
                    if ('，、,：: '.indexOf(rest[i - 1]) >= 0) { cut = i; break; }
                }
                const piece = rest.slice(0, cut).trim();
                if (piece) chunks.push(piece);
                rest = rest.slice(cut).trim();
            }
            if (rest) chunks.push(rest);
        }
        return chunks;
    }

    function captionWeight(text) {
        return Math.max(1, String(text).replace(/[^\w\u4e00-\u9fff]/g, '').length);
    }

    function captionPlan(text, duration) {
        const chunks = splitCaptions(text, 26);
        if (!chunks.length) return null;
        const total = chunks.reduce((sum, chunk) => sum + captionWeight(chunk), 0);
        let acc = 0;
        const marks = chunks.map(chunk => {
            const start = duration * acc / total;
            acc += captionWeight(chunk);
            return start;
        });
        return { text, duration, chunks, marks };
    }

    function showCaption(text) {
        if (!text) { clearCaption(); return; }
        // The media clock may tick on every frame; don't invalidate layout for the same words.
        if (stageCaptionText.textContent !== text) stageCaptionText.textContent = text;
        if (stageCaption.hidden) {
            stageCaption.hidden = false;
        }
    }

    function clearCaption() {
        if (!stageCaption.hidden) stageCaption.hidden = true;
        if (stageCaptionText.textContent) stageCaptionText.textContent = '';
    }

    function restoreStageImage() {
        const hasImage = !!(avatarImage && avatarImage.getAttribute('src'));
        if (avatarImage) avatarImage.hidden = !hasImage;
        if (avatarEmpty) avatarEmpty.hidden = hasImage;
    }

    function showStageImage() {
        stage.classList.remove('is-speaking');
        stageVideo.hidden = true;
        restoreStageImage();
    }

    function showStageVideo() {
        stage.classList.add('is-speaking');
        stageVideo.hidden = false;
        if (avatarImage) avatarImage.hidden = true;
        if (avatarEmpty) avatarEmpty.hidden = true;
    }

    function resetStage() {
        try { stageVideo.pause(); } catch (_) { /* 未在播放 */ }
        if (stageVideo._agendaUrl) {
            try { URL.revokeObjectURL(stageVideo._agendaUrl); } catch (_) { /* 已释放 */ }
            stageVideo._agendaUrl = '';
            stageVideo.removeAttribute('src');
        }
        stageVideo.hidden = true;
        stage.classList.remove('is-speaking');
        restoreStageImage();
        clearCaption();
    }

    function updateCaption(el, text) {
        const duration = el.duration;
        if (!isFinite(duration) || duration <= 0) { showCaption(text); return; }
        let plan = el._agendaCaption;
        if (!plan || plan.text !== text || plan.duration !== duration) {
            plan = captionPlan(text, duration);
            el._agendaCaption = plan;
        }
        if (!plan) return;
        const t = el.currentTime || 0;
        let index = 0;
        while (index + 1 < plan.marks.length && t >= plan.marks[index + 1]) index++;
        showCaption(plan.chunks[index]);
    }

    // Drive the local presenter from actual clip playback, not caption visibility.
    function wingsPhase(phase, element, clip) {
        if (programme.wings) window.KunyuRehearsalWings?.phase?.(phase, element, clip);
    }
    function watchWings(el, blob) {
        if (!programme.wings) return () => {};
        const playing = () => wingsPhase('reply', el, blob);
        const waiting = () => wingsPhase('prepare');
        const pause = () => wingsPhase('idle');
        el.addEventListener('playing', playing);
        el.addEventListener('waiting', waiting);
        el.addEventListener('pause', pause);
        return () => {
            el.removeEventListener('playing', playing);
            el.removeEventListener('waiting', waiting);
            el.removeEventListener('pause', pause);
            wingsPhase('idle');
        };
    }
    function playMedia(el, blob, text, signal) {
        const showVideo = el === stageVideo;
        return new Promise((resolve, reject) => {
            const url = URL.createObjectURL(blob);
            const unwatch = watchWings(el, blob);
            let done = false, raf = 0;
            // A 200 response, an online stage and even an advancing audio clock are
            // not proof of a video frame. Keep the poster until this clip paints.
            let frameId = null, started = false, painted = false, blocked = false;
            let noFrame = false, deadline = 0;
            showStageImage();
            if (showVideo) {
                el.hidden = false;
                status.textContent = '正在准备彩排画面…';
            }
            function showPlayback() {
                if (done || !showVideo || !started) return;
                if (painted) showStageVideo();
                if (blocked) return;
                if (painted) {
                    status.textContent = audio.checked
                        ? '数字人正在串讲：' + (programme.avatar?.name || '节目形象') + ' · ' + voiceText()
                        : '静音彩排：勾选「按节目音色出声」可随时开启本机声音。';
                } else if (noFrame) {
                    status.textContent = audio.checked ? '暂无画面，继续播放音频和字幕。' : '暂无画面，继续字幕彩排。';
                }
            }
            const cleanup = () => {
                unwatch();
                if (raf) cancelAnimationFrame(raf);
                clearTimeout(deadline);
                if (frameId !== null) el.cancelVideoFrameCallback?.(frameId);
                el.onended = null;
                el.onerror = null;
                el.onloadedmetadata = null;
                audio.removeEventListener('change', syncSound);
                signal.removeEventListener('abort', abort);
                try { el.pause(); } catch (_) { /* 已停止 */ }
            };
            const finish = (error) => {
                if (done) return;
                done = true;
                const silentFailure = showVideo && error && !signal.aborted && !started &&
                    !el.currentTime && !el.played.length;
                cleanup();
                if (el === stageVideo) {
                    if (error) {
                        try { URL.revokeObjectURL(url); } catch (_) { /* 已释放 */ }
                        if (el._agendaUrl === url) {
                            el._agendaUrl = '';
                            el.removeAttribute('src');
                        }
                        if (silentFailure) {
                            error = Object.assign(new Error('数字人画面无法播放。'), {beforePlayback:true});
                        }
                    }
                } else {
                    URL.revokeObjectURL(url);
                }
                if (error) reject(error); else resolve();
            };
            const abort = () => finish(new Error('彩排已停止。'));
            const tick = () => {
                if (done) return;
                if (showVideo && !painted) {
                    if (!el.requestVideoFrameCallback && el.videoWidth && el.videoHeight &&
                            el.readyState >= 2 && el.currentTime > 0) {
                        painted = true;
                        showPlayback();
                    } else if (!noFrame && ((!el.videoWidth && el.currentTime > .12) || el.currentTime > 1.2)) {
                        noFrame = true;
                        showPlayback();
                    }
                }
                updateCaption(el, text);
                raf = requestAnimationFrame(tick);
            };
            el.onended = () => finish();
            el.onerror = () => finish(new Error(showVideo ? '数字人画面无法播放。' : '节目音色音频无法播放。'));
            el.onloadedmetadata = () => { el._agendaCaption = null; updateCaption(el, text); };
            signal.addEventListener('abort', abort, { once: true });
            if (signal.aborted) { abort(); return; }
            if (el === stageVideo && el._agendaUrl) {
                try { URL.revokeObjectURL(el._agendaUrl); } catch (_) { /* 已释放 */ }
            }
            if (el === stageVideo) el._agendaUrl = url;
            // 只在本段本机媒体上切换，不重置进度、不重新合成，也不发舞台指令。
            // 浏览器拦截时退回静音，允许用下一次主动勾选在同一段重试。
            let attempt = 0;
            async function syncSound() {
                if (done || signal.aborted || el.ended) return;
                const id = ++attempt;
                if (audio.checked) blocked = false;
                el.muted = !audio.checked;
                try {
                    await el.play();
                    if (done || id !== attempt) return;
                    clearTimeout(deadline);
                    started = true;
                    showPlayback();
                    if (!raf) tick();
                } catch (err) {
                    if (done || id !== attempt) return;
                    if (el.muted || err?.name !== 'NotAllowedError') { finish(err); return; }
                    audio.checked = false;
                    blocked = true;
                    status.textContent = '浏览器阻止了声音，已静音。重新勾选「按节目音色出声」可重试。';
                    syncSound();
                }
            }
            el.src = url;
            if (showVideo) {
                deadline = setTimeout(() => finish(new Error('彩排视频启动超时。')), 5000);
                frameId = el.requestVideoFrameCallback?.(() => {
                    if (done || signal.aborted || el._agendaUrl !== url || !el.videoWidth || !el.videoHeight) return;
                    painted = true;
                    showPlayback();
                }) ?? null;
            }
            audio.addEventListener('change', syncSound);
            syncSound();
        });
    }

    /* 没有数字人画面（会议进行中/渲染不可用）时，仍按串词节奏走字幕。
       静音彩排也不空转：字幕跟着节奏出现，方便校对串词长度。 */
    function playCaptionOnly(text, signal) {
        return new Promise((resolve, reject) => {
            showStageImage();
            // 纯字幕段没有可解除静音的媒体；不从头重播已走过的串词。
            const nextSound = () => {
                if (audio.checked) status.textContent = '本段只有字幕，将从下一段开始在本机出声。';
            };
            audio.addEventListener('change', nextSound);
            const duration = Math.min(24, Math.max(1.2, String(text).length * 0.17));
            const plan = captionPlan(text, duration);
            const startedAt = performance.now();
            let done = false, raf = 0;
            const finish = (error) => {
                if (done) return;
                done = true;
                if (raf) cancelAnimationFrame(raf);
                signal.removeEventListener('abort', abort);
                audio.removeEventListener('change', nextSound);
                clearCaption();
                if (error) reject(error); else resolve();
            };
            const abort = () => finish(new Error('彩排已停止。'));
            const tick = () => {
                if (done) return;
                const t = (performance.now() - startedAt) / 1000;
                if (plan) {
                    let index = 0;
                    while (index + 1 < plan.marks.length && t >= plan.marks[index + 1]) index++;
                    showCaption(plan.chunks[index]);
                } else {
                    showCaption(text);
                }
                if (t >= duration) { finish(); return; }
                raf = requestAnimationFrame(tick);
            };
            signal.addEventListener('abort', abort, { once: true });
            if (signal.aborted) { abort(); return; }
            tick();
        });
    }

    /* 先取数字人画面；会议进行中（409）或渲染不可用时退回节目音色音频，
       静音模式下退回字幕节奏。TTS 本身失败仍按原逻辑中止本轮。 */
    async function renderPart(text, signal) {
        if (videoAllowed()) {
            try {
                return { blob: await fetchVideo(text, signal), video: true };
            } catch (err) {
                if (signal.aborted) throw err;
                if (err.status === 404 || err.status === 409 || err.status === 503) {
                    videoBlocked = err.message || '数字人画面不可用';
                }
                status.textContent = (videoBlocked || ('数字人画面暂不可用：' + err.message))
                    + '；改用' + (audio.checked ? '节目音色音频' : '字幕') + '彩排。';
            }
        }
        // The procedural layer needs only local programme audio. A muted
        // rehearsal can still unmute mid-line, just like a normal video.
        if (programme.wings && !embedded) {
            try { return {blob:await synthesize(text, signal), video:false, wings:true}; }
            catch (err) { if (signal.aborted || audio.checked) throw err; }
        }
        if (!audio.checked) return { blob: null, video: false };
        return { blob: await synthesize(text, signal), video: false };
    }

    let ttsSeq = 0;
    const ttsPending = new Map();

    function requestTts(text, signal) {
        return new Promise((resolve, reject) => {
            if (window.parent === window) { reject(new Error('内嵌模式未连接编导台。')); return; }
            const requestId = 'agenda-tts-' + (++ttsSeq);
            let done = false;
            const finish = (error, blob) => {
                if (done) return;
                done = true;
                clearTimeout(timer);
                ttsPending.delete(requestId);
                signal.removeEventListener('abort', abort);
                if (error) reject(error); else resolve(blob);
            };
            const abort = () => {
                window.parent.postMessage({ type: 'kunyu-agenda-tts-cancel', requestId }, '*');
                finish(new Error('彩排已停止。'));
            };
            const timer = setTimeout(() => finish(new Error('节目音色合成超时。')), 90000);
            ttsPending.set(requestId, { finish });
            signal.addEventListener('abort', abort, { once: true });
            if (signal.aborted) { abort(); return; }
            window.parent.postMessage({ type: 'kunyu-agenda-tts', requestId, text }, '*');
        });
    }

    async function fetchTts(text, signal) {
        const res = await fetch('/api/tts/preview',previewRequest(text,signal));
        if (!res.ok) {
            let message = '节目音色合成失败（HTTP ' + res.status + '）。';
            try {
                const payload = await res.json();
                if (payload && payload.message) message = payload.message;
            } catch (_) { /* 非 JSON 错误响应 */ }
            throw new Error(message);
        }
        return res.blob();
    }

    function synthesize(text, signal) {
        return embedded ? requestTts(text, signal) : fetchTts(text, signal);
    }

    function playBlob(blob, signal) {
        return new Promise((resolve, reject) => {
            const url = URL.createObjectURL(blob);
            const el = new Audio(url);
            const unwatch = watchWings(el, blob);
            let done = false;
            const finish = (error) => {
                if (done) return;
                done = true;
                unwatch();
                el.onended = null;
                el.onerror = null;
                signal.removeEventListener('abort', abort);
                URL.revokeObjectURL(url);
                if (error) reject(error); else resolve();
            };
            const abort = () => {
                try { el.pause(); } catch (_) { /* 已停止 */ }
                finish(new Error('彩排已停止。'));
            };
            el.onended = () => finish(null);
            el.onerror = () => finish(new Error('节目音色音频无法播放。'));
            signal.addEventListener('abort', abort, { once: true });
            if (signal.aborted) { abort(); return; }
            el.play().catch(err => finish(err));
        });
    }

    function stopAudition() {
        if (!auditionCtl) return;
        auditionCtl.abort();
        auditionCtl = null;
        wingsPhase('idle');
        audition.textContent = '试听音色';
    }

    /* 音频模式只有这一句来源：勾选后按节目音色出声，否则只对口型。 */
    function audioStatusText() {
        return audio.checked
            ? '数字人将按节目音色出声：' + voiceText() + '（请戴耳机）。'
            : programme.still ? '默认静音：本场形象预览图和字幕。' : programme.wings ? '默认静音：双翼和字幕跟随串词。' : '默认静音：数字人口型与字幕照常。';
    }

    audio.addEventListener('change', () => {
        status.textContent = audioStatusText();
    });

    audition.addEventListener('click', async () => {
        if (auditionCtl) {
            stopAudition();
            status.textContent = '已停止试听。';
            return;
        }
        const ctl = new AbortController();
        auditionCtl = ctl;
        audition.textContent = '停止试听';
        status.textContent = '正在合成节目音色试听…';
        wingsPhase('prepare');
        try {
            const blob = await synthesize('大家好，我是今天的主持人，现在开始今天的会议。', ctl.signal);
            status.textContent = '正在播放节目音色：' + voiceText();
            await playBlob(blob, ctl.signal);
            if (auditionCtl === ctl) status.textContent = '试听完成：' + voiceText();
        } catch (err) {
            if (auditionCtl === ctl) {
                const message = err.message || '';
                status.textContent = /Failed to fetch|NetworkError|Load failed/i.test(message)
                    ? '试听未连接，请检查网络后再点「试听音色」。'
                    : '试听失败：' + (message || '节目音色不可用');
            }
        } finally {
            if (auditionCtl === ctl) {
                auditionCtl = null;
                wingsPhase('idle');
                audition.textContent = '试听音色';
            }
        }
    });

    async function fetchShowState(signal) {
        try {
            const res = await fetch('/api/show/state', { cache: 'no-store', ...(signal ? { signal } : {}) });
            if (!res.ok) return null;
            const json = await res.json();
            return (json && json.data) || null;
        } catch (_) { return null; }
    }
    async function fetchHostStatus(signal) {
        try {
            const res = await fetch('/api/host/status', { cache: 'no-store', ...(signal ? { signal } : {}) });
            if (!res.ok) return null;
            const json = await res.json();
            return (json && json.data) || null;
        } catch (_) { return null; }
    }
    /* 尾部超时只用于防挂死：回合越长给得越宽，不作为播完判据。 */
    function liveTailMs(text) {
        return Math.max(20000, Math.min(240000, String(text || '').length * 450 + 15000));
    }

    /* 正式主持的一句：先选通道，再等「同一句」在服务端被看到从说到不说。
       会议在开走 /api/host/speak（台词进纪要）；否则数字人可见时走 say_text。 */
    async function speakLive({ text, commandId, signal }) {
        if (!live || !live.enabled || !liveWritable()) throw new Error('请先接管播控。');
        const [show, host] = await Promise.all([fetchShowState(), fetchHostStatus()]);
        if (signal.aborted) throw new Error('正式主持已停止。');
        const channel = window.KunyuMeetingAgendaLive.channelFor(show, host);
        if (channel === 'none') {
            throw new Error('数字人不在画面上（整屏资料/待机/黑场），无法确认这段播完；请先回到数字人画面。');
        }
        const preview = text.length > 36 ? text.slice(0, 36) + '…' : text;
        status.textContent = (channel === 'host' ? '按会议主持通道播报：' : '通过舞台播报：') + preview;
        if (channel === 'host') {
            const readHost = waitSignal => fetchHostStatus(waitSignal)
                .then(data => data && data.brain ? data.brain.speaking : null);
            await window.KunyuMeetingAgendaLive.waitIdle(readHost, signal);
            await live.post('/api/host/speak', { text, kind: 'manual', interrupt: false });
            await window.KunyuMeetingAgendaLive.waitSpeaking(readHost, signal,
                { tailTimeoutMs: liveTailMs(text) });
        } else {
            const readShow = waitSignal => fetchShowState(waitSignal)
                .then(data => data && data.avatar ? data.avatar.speaking : null);
            await window.KunyuMeetingAgendaLive.waitIdle(readShow, signal);
            await live.command('say_text', { text, type: 'echo', interrupt: false });
            await window.KunyuMeetingAgendaLive.waitSpeaking(readShow, signal,
                { tailTimeoutMs: liveTailMs(text) });
        }
        if (signal.aborted) throw new Error('正式主持已停止。');
        return { completed: true, commandId };
    }

    async function stopLive({ commandId }) {
        let stopped = false;
        try {
            const host = await fetchHostStatus();
            if (host && host.brain && ['discussing', 'closing'].includes(host.brain.state)) {
                await live.post('/api/host/interrupt', {});
            } else {
                await live.command('interrupt', {});
            }
            stopped = true;
        } catch (_) { stopped = false; }
        return { stopped, commandId };
    }

    function createLiveController(onState) {
        const runner = KunyuMeetingAgenda.createRunner({
            guard: () => !document.hidden && liveReady(),
            speak: speakLive,
            stop: stopLive,
            autoAdvance: false,
            onState: (state) => {
                const phase = state.phase;
                if (phase === 'running') status.textContent = '正式主持：按议程真实播报，播完自动进入下一项。';
                else if (phase === 'waiting') status.textContent = '本环节由人掌控，结束后点「本环节结束，继续」。';
                else if (phase === 'taken-over') status.textContent = '正式主持已停：' + (state.reason || '请核实现场声音');
                else if (phase === 'complete') status.textContent = '本轮正式主持已结束。';
                if (['idle', 'complete', 'taken-over'].includes(phase)) resetStage();
                audio.disabled = ['running', 'waiting', 'taken-over'].includes(phase);
                audition.disabled = ['running', 'waiting', 'taken-over'].includes(phase);
                onState(state);
            }
        });
        active = runner;
        return runner;
    }

    function createController(mode, onState) {
        if (mode === 'live') return createLiveController(onState);
        const auto = mode === 'auto';
        if (mode !== 'rehearsal' && !auto) throw new Error('此工作区只支持隔离彩排。');
        // Freeze the authored programme at start. A completed/edited UI is not evidence
        // that these exact cues ran; finish() after a manual takeover also emits complete.
        const runCues = !embedded && desk ? desk.getCues() : null;
        const runPlan = runCues ? KunyuKickoffCore.exportPlan(runCues) : '';
        let pending = null;
        function speak({ text, signal, commandId }) {
            return new Promise((resolve, reject) => {
                let settled = false;
                const finish = (error) => {
                    if (settled) return;
                    settled = true;
                    signal.removeEventListener('abort', abort);
                    if (pending && pending.commandId === commandId) {
                        pending = null;
                        wingsPhase('idle');
                    }
                    if (error) resetStage();
                    else clearCaption();
                    if (error) reject(error); else resolve({ completed: true, commandId });
                };
                const abort = () => {
                    stopAudition();
                    resetStage();
                    finish(new Error('彩排已停止。'));
                };
                pending = { commandId, abort };
                signal.addEventListener('abort', abort, { once: true });
                if (signal.aborted) { abort(); return; }

                /* 每个环节重新尝试一次数字人画面：会议结束后无需刷新页面即可恢复。 */
                videoBlocked = '';
                const withVideo = videoAllowed();
                const parts = withVideo ? splitVideoCue(text) : splitCue(text);
                if (withVideo) {
                    status.textContent = '正在生成数字人画面（共 ' + parts.length + ' 段）…';
                } else if (videoBlocked) {
                    status.textContent = '数字人画面不可用：' + videoBlocked
                        + '；改用' + (audio.checked ? '节目音色音频' : '字幕') + '彩排。';
                } else {
                    status.textContent = audio.checked
                        ? '正在用节目音色试演：' + voiceText() + '。'
                        : '正在静音演练：字幕跟随串词节奏。';
                }

                (async () => {
                    /* 播放当前段时就把下一段交给 18830，避免逐段等待渲染空档。 */
                    let next = renderPart(parts[0], signal).catch(error => ({ error }));
                    for (let i = 0; i < parts.length; i++) {
                        wingsPhase('prepare');
                        const item = await next;
                        if (signal.aborted) throw new Error('彩排已停止。');
                        if (item.error) throw item.error;
                        next = i + 1 < parts.length
                            ? renderPart(parts[i + 1], signal).catch(error => ({ error }))
                            : null;
                        if (item.video) {
                            try {
                                await playMedia(stageVideo, item.blob, parts[i], signal);
                                continue;
                            } catch (err) {
                                // Never replay a partially spoken cue or a stopped rehearsal.
                                if (signal.aborted || !err.beforePlayback) throw err;
                                showStageImage();
                                status.textContent = audio.checked ? '视频未能播放，改用音频彩排。' : '视频未能播放，改用字幕彩排。';
                                item.blob = null;
                            }
                        }
                        // 静音时预取的无画面段没有音频，若已勾选则在开播前补取。
                        if (!item.blob && audio.checked) {
                            item.blob = await synthesize(parts[i], signal);
                            if (signal.aborted) throw new Error('彩排已停止。');
                        }
                        if (item.blob && (audio.checked || item.wings)) {
                            await playMedia(new Audio(), item.blob, parts[i], signal);
                        } else {
                            wingsPhase('idle');
                            await playCaptionOnly(parts[i], signal);
                        }
                    }
                })().then(() => finish(), err => {
                    if (!signal.aborted) {
                        status.textContent = '数字人彩排中断：' + (err.message || '画面或音频不可用');
                    }
                    finish(err);
                });
            });
        }
        function stop({ commandId }) {
            if (pending && pending.commandId === commandId) pending.abort();
            stopAudition();
            resetStage();
            status.textContent = '彩排已停，等待人工操作。';
            return { stopped: true, commandId };
        }
        const runner = KunyuMeetingAgenda.createRunner({
            guard: () => !document.hidden,
            speak, stop,
            autoAdvance: auto,
            onState: (state) => {
                const phase = state.phase;
                if (phase === 'complete' && runPlan && state.ledger.length === runCues.length &&
                    runCues.every((cue, i) => state.ledger[i].cueId === cue.id &&
                        state.ledger[i].status === (cue.minutes === 0 ? 'skipped' : 'completed'))) {
                    window.KunyuMeetingFlow?.markRehearsed?.(runPlan);
                }
                if (['idle', 'complete', 'taken-over'].includes(phase)) resetStage();
                // The rehearsal owns this preview only. Leave control, projection and
                // audience audio untouched; resume stage snapshots when it ends.
                const local = phase === 'running' || phase === 'waiting';
                if (local !== stage.hasAttribute('data-local-preview')) {
                    stage.toggleAttribute('data-local-preview', local);
                    syncLiveFrame();
                }
                if (phase === 'waiting') status.textContent = '本机彩排等待继续。';
                if (phase === 'complete') status.textContent = '本轮本机彩排已结束。';
                audio.disabled = phase === 'taken-over';
                audition.disabled = ['running', 'waiting', 'taken-over'].includes(phase);
                onState(state);
            }
        });
        active = runner;
        return runner;
    }

    function pause(why) {
        stopAudition();
        if (!active) return;
        const state = active.getState();
        if (['running', 'waiting'].includes(state.phase)) active.takeover(why);
    }
    document.addEventListener('visibilitychange', () => {
        if (document.hidden) pause('彩排窗口已切到后台。');
        else { refreshLiveBar(); syncLiveFrame(); }
    });
    window.addEventListener('pagehide', () => pause('彩排页面已关闭。'));

    if (embedded) window.addEventListener('message', event => {
        if (event.source !== window.parent || !event.data) return;
        const data = event.data;
        if (data.type === 'kunyu-agenda-theme') applyTheme(data.theme);
        if (data.type === 'kunyu-agenda-pause') pause('议程面板已折叠。');
        if (data.type === 'kunyu-agenda-programme') {
            if (data.ok === false) programmeFailed('未从编导台同步到节目设置（仍可静音彩排）');
            else applyProgramme(data.programme || data);
        }
        if (data.type === 'kunyu-agenda-tts-result') {
            const waiting = ttsPending.get(data.requestId);
            if (!waiting) return;
            if (data.ok) waiting.finish(null, new Blob([data.audio], { type: data.contentType || 'audio/wav' }));
            else waiting.finish(new Error(data.message || '节目音色合成失败。'));
        }
    });
    if (embedded) setTimeout(() => {
        if (!programme.loaded) programmeFailed('未从编导台同步到节目设置（仍可静音彩排）');
    }, 6000);
    else {
        loadProgramme();
        planClientReady.then(syncPresenter);
    }
    showMeetingTitle();
    planClientReady.then(showMeetingTitle);

    if (window.KunyuMeetingAgendaDesk && window.KunyuMeetingAgenda) {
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
                if (serverVersion) showRestoreBanner(serverVersion);
                if (mayChoose()) planClientReady.then(client => {
                    if(location.hash==='#handoff'&&planText&&client?.freshTai?.(pageRundown)){
                        void client.completeTaiHandoff?.(pageRundown,JSON.parse(planText))
                            ?.then(syncPresenter).catch(()=>{ /* offline draft remains usable */ });
                    }
                    syncPresenter();
                    window.KunyuRehearsalHost?.mount(hostEdit, {
                        context:hostContext,
                        saved() { syncPresenter(); status.textContent = '已保存到本场，可以试听或开始彩排。'; }
                    });
                });
                if (initialCues) status.textContent = '已载入 ' + initialCues.length + ' 个环节，尚未开始。';
            } catch (err) {
                const note = document.createElement('p');
                note.className = 'ma-note';
                note.setAttribute('role', 'alert');
                note.textContent = '节目单未载入，暂不能交接。' + err.message;
                const retry = document.createElement('button');
                retry.type = 'button';
                retry.className = 'agenda-live-btn';
                retry.textContent = '重新加载节目单';
                retry.onclick = () => location.reload();
                ui.replaceChildren(note, retry);
            }
        })();
    } else {
        ui.textContent = '议程组件未能加载，请刷新页面。';
    }

    /* 播控客户端只在显式启用时启动；未启用时状态条只给入口，不写任何真实节目。 */
    if (live && !embedded) {
        liveConnect?.addEventListener('click', connectLive);
        liveRelease?.addEventListener('click', releaseLive);
        if (live.enabled) live.start({ onState: refreshLiveBar, onStatus: refreshLiveBar });
        refreshLiveBar();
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
        if (!['idle', 'complete'].includes(desk.getState().phase)) { status.textContent = '先结束当前预览，再交接。'; return; }
        try {
            const cues = desk.getCues();
            if (!cues.length) { status.textContent = '议程为空，无法交接。'; return; }
            const plan = KunyuKickoffCore.exportPlan(cues);
            if (!await ask('交给正式编导台？', '将载入当前 ' + cues.length + ' 个环节，不会开始播报。', '载入节目单')) return;
            if (!desk || desk.hasUnsaved?.() || !['idle', 'complete'].includes(desk.getState().phase) ||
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
            if (window.KunyuMeetingFlow) window.KunyuMeetingFlow.markPlan('agenda');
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
                syncPresenter();
                showRestoreBanner(record.version || 0);
                status.textContent = '已载入服务端节目单（v' + (record.version || '?') + '），尚未开始。';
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
                queueMicrotask(syncPresenter); // Mirror updates after successful adoption.
                status.textContent = '已同步其他窗口的节目单（v' + (detail.version || '?') + '）。';
                return true;
            } catch (_) { return false; }
        });
    });

    /* 会议主线：下一步交给正式编导台；完成一轮彩排后记下“已彩排”供流程条显示。
       内嵌在编导台时不注册，父页已有自己的流程条与交接。 */
    if (!embedded && window.KunyuMeetingFlow) {
        window.KunyuMeetingFlow.onNext = handoffToDirector;
        window.KunyuMeetingFlow.planText = () => desk ? KunyuKickoffCore.exportPlan(desk.getCues()) : '';
    }
}());
