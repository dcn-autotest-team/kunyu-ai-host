/* ============================================================
 * 鲲语 · 全站命令面板（⌘K / Ctrl+K）
 * - 任意页面一个入口：键盘快捷键 + 顶栏放大镜按钮
 * - 空输入：最近 5 场会议 + 4 个常用入口 + 4 个快捷动作
 * - 输入即搜：会议（历史接口，含纪要徽标）、页面/功能、形象、音色
 * - 全书键盘：↑↓ / Tab 选择、Enter 打开、Esc 关闭并把焦点还给触发点
 * - 只读现有接口（/api/history/meetings、/api/avatar、/api/host/voices、
 *   /api/host/minutes），不新增服务端接口；接口失败时页面入口照常可用。
 * ============================================================ */
(function () {
    'use strict';

    if (window.KunyuCommandPalette || window.self !== window.top) return;

    var RECENT_KEY = 'kunyu_cmd_recent_v1';
    var TOKEN_KEY = 'kunyu_control_token_v1';
    var QUERY_MAX = 80;
    var IS_MAC = /Mac|iPhone|iPad/.test(navigator.platform || '');
    var MEETING_LIMIT = 60;
    var SEARCH_LIMIT = 200;

    var ICONS = {
        search: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="m20 20-4.2-4.2"/></svg>',
        close: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg>',
        meeting: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4.5" width="18" height="16" rx="3"/><path d="M7.5 3v3M16.5 3v3M3 9h18"/><path d="M8 13h2.5M8 16.5h5"/></svg>',
        page: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 3h9l4 4v14H6z"/><path d="M14 3v5h5"/><path d="M9.5 12h6M9.5 16h4"/></svg>',
        avatar: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="8" r="4"/><path d="M4.5 21a7.5 7.5 0 0 1 15 0"/></svg>',
        voice: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 10v4h4l5 4V6l-5 4H4z"/><path d="M16 9.5a4 4 0 0 1 0 5"/><path d="M18.5 7a7.5 7.5 0 0 1 0 10"/></svg>',
        action: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M13 2 4.5 13.5H11L9.8 22l9.2-12H12z" fill="currentColor" fill-opacity=".12"/></svg>'
    };

    /* 本地静态页面注册表：页面标题 + 同义词，避免每个页面各自维护入口。 */
    var PAGES = [
        { id: 'page:index', title: '首页 · 大屏', url: '/index.html', subtitle: '数字人舞台与观众画面',
          keywords: ['首页', '大屏', '舞台', '观众', '画面', '数字人', 'screen', 'stage', 'index'] },
        { id: 'page:agenda', title: '编辑议程', url: '/meeting-agenda.html', subtitle: '编辑议程与串词，完成后交给正式编导台',
          keywords: ['议程', '流程', '串讲', '编辑', '交接', 'agenda'] },
        { id: 'page:kickoff', title: '编排节目单', url: '/kickoff.html?edit=1', subtitle: '准备文稿、台词与节目',
          keywords: ['节目单', '编排', '文稿', '台词', '新建会议', 'kickoff'] },
        { id: 'page:console', title: '远程编导台', url: '/console.html', subtitle: '接管播控与现场导演', common: true,
          keywords: ['编导台', '播控', '控制台', '接管', '导演', 'console'] },
        { id: 'page:host', title: '会议主持', url: '/host.html', subtitle: '听会、答疑与结束会议',
          keywords: ['主持', '听会', '答疑', '收音', 'host'] },
        { id: 'page:minutes', title: '会议纪要', url: '/minutes.html', subtitle: '阅读、复制与导出纪要', common: true,
          keywords: ['纪要', '记录', '摘要', '文字记录', '导出', 'minutes'] },
        { id: 'page:history', title: '会议历史', url: '/history.html', subtitle: '全部会议与纪要目录', common: true,
          keywords: ['历史', '全部会议', '会议记录', '纪要目录', 'history'] },
        { id: 'page:avatars', title: '形象库', url: '/avatars.html', subtitle: '数字人形象与状态',
          keywords: ['形象', '数字人', '头像', 'avatar'] },
        { id: 'page:templates', title: '数字人模板', url: '/templates.html', subtitle: '形象模板库与启用',
          keywords: ['模板', '形象库', '启用', 'template'] },
        { id: 'page:manage', title: '管理工作台', url: '/manage.html', subtitle: '形象、音色、监控与设置', common: true,
          keywords: ['管理', '工作台', '监控', '设置', 'manage'] },
        { id: 'page:tts', title: '音色库', url: '/manage.html#tts', subtitle: '主持音色与克隆音色',
          keywords: ['音色', '声音', '语音', '声纹', 'tts', 'voice'] },
        { id: 'page:docs', title: '使用文档', url: '/docs.html', subtitle: '接口与运维速查',
          keywords: ['文档', '帮助', '手册', '接口', 'docs'] },
        { id: 'page:preflight', title: '会前预检', url: '/event/preflight.html', subtitle: '开播前检查现场链路',
          keywords: ['预检', '检查', '开播', 'preflight'] },
        { id: 'page:rundown', title: '运行单', url: '/event/rundown.html', subtitle: '现场执行流程',
          keywords: ['运行单', '执行', '流程', 'rundown'] },
        { id: 'page:recap', title: '会后复盘', url: '/event/recap.html', subtitle: '会议数据与行动项',
          keywords: ['复盘', '会后', '数据', '行动项', 'recap'] },
        { id: 'page:admin', title: '管理后台', url: '/admin.html', subtitle: '系统管理与账号配置',
          keywords: ['后台', '管理员', '账号', 'admin'] },
        { id: 'page:virtualcam', title: '虚拟相机', url: '/virtualcam.html', subtitle: '虚拟摄像头输出',
          keywords: ['虚拟相机', '摄像头', 'virtualcam'] },
        { id: 'page:voice-ab', title: '音色对比', url: '/voice_ab.html', subtitle: 'A/B 试听音色样本',
          keywords: ['音色试听', '对比', 'ab', 'voice'] },
        { id: 'page:motion', title: '动作演示', url: '/motion-demo.html', subtitle: '数字人动作效果',
          keywords: ['动作', '演示', 'motion'] },
        { id: 'page:studio', title: '演播室演示', url: '/studio-demo.html', subtitle: '演播室风格画面',
          keywords: ['演播室', '演示', 'studio'] },
        { id: 'page:after', title: '会后纪要页', url: '/after-meeting.html', subtitle: '会后客户查看视图',
          keywords: ['会后', '客户查看', 'after meeting'] }
    ];

    var ACTION_DEFS = [
        { id: 'action:new-meeting', title: '新建会议', subtitle: '从编排节目单开始',
          keywords: ['新建', '创建', '开会', '会议', 'kickoff', 'new'], run: openNewMeeting },
        { id: 'action:big-screen', title: '打开大屏', subtitle: '舞台画面 · 已在用则切回该窗口',
          keywords: ['大屏', '舞台', '观众', '全屏', 'screen', 'stage'], run: openBigScreen },
        { id: 'action:export-minutes', title: '导出纪要', subtitle: '最近一场 · 下载 Markdown',
          keywords: ['导出', '纪要', '下载', '保存', 'markdown', 'export'], run: exportLatestMinutes },
        { id: 'action:toggle-theme', title: '切换主题', subtitle: '深色 / 浅色一键切换',
          keywords: ['主题', '深色', '浅色', '暗色', '明亮', 'theme'], run: toggleThemeAction, themeTitle: true }
    ];

    var state = {
        built: false,
        open: false,
        previousFocus: null,
        query: '',
        active: 0,
        recent: {},
        flat: [],
        meetings: [],
        meetingsLoaded: false,
        meetingsLoading: false,
        meetingsError: '',
        meetingPromise: null,
        avatars: [],
        voices: [],
        assetsPromise: null,
        search: { q: '', loading: false, error: '', items: null, seq: 0 },
        searchTimer: 0,
        searchCache: Object.create(null),
        composing: false
    };

    var panel = null;
    var input = null;
    var bodyEl = null;
    var noteEl = null;
    var toastEl = null;
    var toastTimer = 0;

    /* ---------- 通用 ---------- */
    function now() {
        return (window.performance && performance.now) ? performance.now() : Date.now();
    }

    function fold(value) {
        return String(value == null ? '' : value).toLowerCase().replace(/\s+/g, ' ').trim();
    }

    function apiData(payload) {
        return (payload && payload.data) ? payload.data : payload;
    }

    function readToken() {
        try {
            var params = new URLSearchParams(window.location.search);
            var fromUrl = (params.get('token') || params.get('control_token') || '').trim();
            if (fromUrl) return fromUrl;
            return (localStorage.getItem(TOKEN_KEY) || '').trim();
        } catch (e) {
            return '';
        }
    }

    function authHeaders(accept) {
        var headers = { Accept: accept || 'application/json' };
        var token = readToken();
        if (token) headers['X-Control-Token'] = token;
        return headers;
    }

    function api(url) {
        return fetch(url, { headers: authHeaders('application/json'), credentials: 'same-origin', cache: 'no-store' })
            .then(function (resp) {
                if (!resp.ok) throw new Error('HTTP ' + resp.status);
                return resp.json();
            });
    }

    function apiText(url) {
        return fetch(url, { headers: authHeaders('text/markdown, text/plain;q=0.9'), credentials: 'same-origin', cache: 'no-store' })
            .then(function (resp) {
                if (!resp.ok) throw new Error('HTTP ' + resp.status);
                return resp.text();
            });
    }

    function currentTheme() {
        if (window.KunyuTheme && typeof window.KunyuTheme.get === 'function') {
            try { return window.KunyuTheme.get(); } catch (e) { /* 回退 DOM */ }
        }
        return document.documentElement.getAttribute('data-theme') === 'light' ? 'light' : 'dark';
    }

    /* ---------- 最近使用 ---------- */
    function readRecent() {
        try {
            var raw = localStorage.getItem(RECENT_KEY);
            var parsed = raw ? JSON.parse(raw) : {};
            return parsed && typeof parsed === 'object' ? parsed : {};
        } catch (e) {
            return {};
        }
    }

    function lastUsed(item) {
        var value = state.recent[item.id];
        return typeof value === 'number' ? value : 0;
    }

    function remember(item) {
        if (!item || !item.id) return;
        try {
            var map = state.recent;
            map[item.id] = Date.now();
            var keys = Object.keys(map);
            if (keys.length > 40) {
                keys.sort(function (a, b) { return map[a] - map[b]; });
                while (keys.length > 40) delete map[keys.shift()];
            }
            state.recent = map;
            localStorage.setItem(RECENT_KEY, JSON.stringify(map));
        } catch (e) { /* 隐私模式/配额满：排序退化为时间倒序 */ }
    }

    /* ---------- 搜索评分 ---------- */
    function matchScore(text, query, weight) {
        var value = fold(text);
        query = fold(query);
        if (!value || !query) return 0;
        var at = value.indexOf(query);
        if (at < 0) return 0;
        var score = weight;
        if (value === query) score += 100;
        else if (at === 0) score += 60;
        else score += Math.max(0, 30 - at);
        if (value.length <= query.length + 6) score += 12;
        return score;
    }

    function scoreItem(item, query) {
        var best = matchScore(item.title, query, 100);
        if (item.keywords) {
            for (var i = 0; i < item.keywords.length; i++) {
                best = Math.max(best, matchScore(item.keywords[i], query, 70));
            }
        }
        if (item.subtitle) best = Math.max(best, matchScore(item.subtitle, query, 35));
        return best;
    }

    function filterItems(items, query) {
        return items.map(function (item) {
            return { item: item, score: scoreItem(item, query) };
        }).filter(function (entry) {
            return entry.score > 0;
        }).sort(function (a, b) {
            if (b.score !== a.score) return b.score - a.score;
            return lastUsed(b.item) - lastUsed(a.item);
        }).map(function (entry) {
            return entry.item;
        });
    }

    /* ---------- 会议 ---------- */
    function parseTime(value) {
        var text = String(value || '').replace('T', ' ').trim().slice(0, 19);
        if (!text) return 0;
        var parsed = Date.parse(text.replace(' ', 'T'));
        return Number.isFinite(parsed) ? parsed : 0;
    }

    function dateText(value) {
        var text = String(value || '').replace('T', ' ').trim();
        return text ? text.slice(0, 16) : '';
    }

    function durationText(seconds) {
        var value = Number(seconds) || 0;
        if (value <= 0) return '时长未记录';
        var mins = Math.round(value / 60);
        if (mins < 1) return '不足 1 分钟';
        if (mins < 60) return mins + ' 分钟';
        var hours = Math.floor(mins / 60);
        var rest = mins % 60;
        return hours + ' 小时' + (rest ? ' ' + rest + ' 分' : '');
    }

    function normalizeMeetings(list) {
        var out = [];
        (list || []).forEach(function (row) {
            if (!row) return;
            var key = String(row.meeting_key || row.instance_id || '').trim();
            if (!key) return;
            var hasMinutes = !!row.has_minutes;
            var ref = String(row.minutes_ref || '').trim();
            var title = String(row.title || '').trim() || '未命名会议';
            var url = (hasMinutes && ref)
                ? '/minutes.html?file=' + encodeURIComponent(ref)
                : '/history.html?id=' + encodeURIComponent(String(row.instance_id || key));
            out.push({
                id: 'meeting:' + key,
                kind: 'meeting',
                title: title,
                subtitle: '',
                meta: [dateText(row.started_at), durationText(row.duration_seconds)].filter(Boolean).join(' · '),
                badge: hasMinutes
                    ? { text: '有纪要', tone: 'ok' }
                    : { text: '无纪要', tone: 'muted' },
                keywords: ['会议', '纪要', '历史', title, String(row.host || ''), String(row.state || '')],
                url: url,
                hasMinutes: hasMinutes,
                minutesRef: ref,
                startedAt: String(row.started_at || ''),
                time: parseTime(row.started_at)
            });
        });
        return out;
    }

    function sortByTime(a, b) {
        return b.time - a.time;
    }

    function sortEmptyMeetings(a, b) {
        var ra = lastUsed(a);
        var rb = lastUsed(b);
        if (ra !== rb) return rb - ra;
        return b.time - a.time;
    }

    function ensureMeetings() {
        if (state.meetingPromise) return state.meetingPromise;
        state.meetingsLoading = true;
        if (state.open) render();
        var promise = api('/api/history/meetings?limit=' + MEETING_LIMIT).then(function (payload) {
            var rows = (payload && payload.meetings) ? payload.meetings : (Array.isArray(payload) ? payload : []);
            state.meetings = normalizeMeetings(rows);
            state.meetingsLoaded = true;
            state.meetingsError = '';
            state.meetingsLoading = false;
            if (state.open) render();
            return state.meetings;
        }).catch(function (err) {
            state.meetingsLoading = false;
            state.meetingsError = String((err && err.message) || err || 'error');
            state.meetingPromise = null;
            if (state.open) render();
            throw err;
        });
        state.meetingPromise = promise;
        return promise;
    }

    function ensureAssets() {
        if (state.assetsPromise) return state.assetsPromise;
        var avatars = api('/api/avatar').then(function (payload) {
            var data = apiData(payload) || {};
            var rows = Array.isArray(data.avatars) ? data.avatars : [];
            state.avatars = rows.filter(function (row) {
                return row && String(row.name || '').trim();
            }).map(function (row) {
                var name = String(row.name || '').trim();
                var ready = String(row.status || '') === 'completed';
                return {
                    id: 'avatar:' + String(row.avatar_id || name),
                    kind: 'avatar',
                    title: name,
                    subtitle: ready ? '数字人形象 · 已就绪' : '数字人形象',
                    meta: ready ? '数字人形象 · 已就绪' : '数字人形象',
                    keywords: ['形象', '数字人', 'avatar', name, String(row.avatar_id || ''), String(row.description || '')],
                    url: '/avatars.html'
                };
            });
        }).catch(function () {
            state.avatars = [];
        });
        var voices = api('/api/host/voices').then(function (payload) {
            var data = apiData(payload) || {};
            var names = Array.isArray(data.voices) ? data.voices : [];
            var display = data.display_names && typeof data.display_names === 'object' ? data.display_names : {};
            state.voices = names.filter(function (name) {
                return String(name || '').trim();
            }).map(function (name) {
                var key = String(name).trim();
                var label = String(display[key] || '').trim();
                return {
                    id: 'voice:' + key,
                    kind: 'voice',
                    title: label ? key + ' · ' + label : key,
                    subtitle: '主持音色',
                    meta: '主持音色',
                    keywords: ['音色', '声音', '语音', 'voice', key, label],
                    url: '/manage.html#tts'
                };
            });
        }).catch(function () {
            state.voices = [];
        });
        state.assetsPromise = Promise.all([avatars, voices]).then(function () {
            if (state.open) render();
        });
        return state.assetsPromise;
    }

    /* ---------- 搜索请求 ---------- */
    function clearSearch() {
        window.clearTimeout(state.searchTimer);
        state.search = { q: '', loading: false, error: '', items: null, seq: 0 };
    }

    function requestMeetings(query, seq) {
        api('/api/history/meetings?q=' + encodeURIComponent(query) + '&limit=' + SEARCH_LIMIT)
            .then(function (payload) {
                if (state.search.q !== query || state.search.seq !== seq) return;
                var rows = (payload && payload.meetings) ? payload.meetings : [];
                var items = normalizeMeetings(rows);
                items.forEach(function (item) { item.serverHit = true; });
                var keys = Object.keys(state.searchCache);
                if (keys.length > 30) {
                    delete state.searchCache[keys[0]];
                }
                state.searchCache[query] = items;
                state.search = { q: query, loading: false, error: '', items: items, seq: seq };
                if (state.open) render();
            })
            .catch(function () {
                if (state.search.q !== query || state.search.seq !== seq) return;
                state.search = { q: query, loading: false, error: 'search', items: null, seq: seq };
                if (state.open) render();
            });
    }

    function scheduleMeetingSearch() {
        var query = state.query;
        if (!query) {
            clearSearch();
            render();
            return;
        }
        if (state.composing) return;
        var cached = state.searchCache[query];
        var seq = state.search.seq + 1;
        if (cached) {
            state.search = { q: query, loading: false, error: '', items: cached, seq: seq };
            render();
            return;
        }
        state.search = { q: query, loading: true, error: '', items: null, seq: seq };
        render();
        window.clearTimeout(state.searchTimer);
        state.searchTimer = window.setTimeout(function () {
            requestMeetings(query, seq);
        }, 140);
    }

    function meetingMatchScore(item, query) {
        var score = matchScore(item.title, query, 100);
        if (item.keywords) {
            for (var i = 0; i < item.keywords.length; i++) {
                score = Math.max(score, matchScore(item.keywords[i], query, 60));
            }
        }
        if (item.serverHit && score <= 0) score = 20;
        return score;
    }

    function searchMeetings(query) {
        var merged = [];
        var seen = Object.create(null);
        var push = function (item) {
            if (!item || seen[item.id]) return;
            seen[item.id] = true;
            merged.push(item);
        };
        (state.search.items || []).forEach(push);
        state.meetings.forEach(function (item) {
            if (matchScore(item.title, query, 100) > 0) push(item);
        });
        return merged.map(function (item) {
            return { item: item, score: meetingMatchScore(item, query) };
        }).filter(function (entry) {
            return entry.score > 0;
        }).sort(function (a, b) {
            if (b.score !== a.score) return b.score - a.score;
            var recent = lastUsed(b.item) - lastUsed(a.item);
            if (recent) return recent;
            return b.item.time - a.item.time;
        }).map(function (entry) {
            return entry.item;
        });
    }

    /* ---------- 动作 ---------- */
    function actionItems() {
        return ACTION_DEFS.map(function (def) {
            var title = def.themeTitle
                ? (currentTheme() === 'dark' ? '切换到浅色模式' : '切换到深色模式')
                : def.title;
            return {
                id: def.id,
                kind: 'action',
                title: title,
                subtitle: def.subtitle,
                meta: '',
                keywords: def.keywords,
                run: def.run
            };
        });
    }

    function openNewMeeting() {
        var win = window.open('/kickoff.html?edit=1', '_blank');
        if (!win) window.location.assign('/kickoff.html?edit=1');
    }

    function openBigScreen() {
        // An index page already occupies kunyu-flow-stage; window.open(url, name)
        // reloaded it (dropping show_control/rundown_id) and flashed the standby
        // cover. Focus it in place; only a brand-new window may be navigated.
        try {
            if (location.pathname.split('/').pop() === 'index.html') {
                try { window.focus(); } catch (e) { /* ignore */ }
                return;
            }
        } catch (e) { /* fall through */ }
        var win = null;
        try { win = window.open('', 'kunyu-flow-stage'); } catch (e) { win = null; }
        if (!win || win.closed) { window.location.assign('/index.html'); return; }
        try {
            if (String(win.location.href || '') !== 'about:blank') {
                try { win.focus(); } catch (e) { /* ignore */ }
                return;
            }
            win.location.replace('/index.html');
        } catch (e) {
            window.location.assign('/index.html');
        }
    }

    function latestMinutesMeeting() {
        return state.meetings.filter(function (item) {
            return item.hasMinutes && item.minutesRef;
        }).sort(sortByTime)[0] || null;
    }

    function exportLatestMinutes() {
        close();
        ensureMeetings().then(function () {
            var target = latestMinutesMeeting();
            if (!target) {
                toast('暂无可导出的纪要', true);
                return;
            }
            return apiText('/api/host/minutes?file=' + encodeURIComponent(target.minutesRef))
                .then(function (text) {
                    var name = target.minutesRef.replace(/[\\/:*?"<>|]+/g, '-') + '.md';
                    var blob = new Blob([text], { type: 'text/markdown;charset=utf-8' });
                    var url = URL.createObjectURL(blob);
                    var link = document.createElement('a');
                    link.href = url;
                    link.download = name;
                    link.rel = 'noopener';
                    document.body.appendChild(link);
                    link.click();
                    window.setTimeout(function () {
                        URL.revokeObjectURL(url);
                        if (link.parentNode) link.parentNode.removeChild(link);
                    }, 10000);
                    toast('已导出纪要 · ' + target.title);
                });
        }).catch(function () {
            toast('导出失败：纪要接口暂不可用', true);
        });
    }

    function toggleThemeAction() {
        if (window.KunyuTheme && typeof window.KunyuTheme.toggle === 'function') {
            try {
                window.KunyuTheme.toggle();
                return;
            } catch (e) { /* 回退 */ }
        }
        var root = document.documentElement;
        root.setAttribute('data-theme', currentTheme() === 'dark' ? 'light' : 'dark');
    }

    function toast(message, bad) {
        try {
            if (!toastEl) {
                toastEl = document.createElement('div');
                toastEl.id = 'kunyuCmdToast';
                toastEl.className = 'kunyu-cmd-toast';
                toastEl.setAttribute('role', 'status');
                toastEl.setAttribute('aria-live', 'polite');
                document.body.appendChild(toastEl);
            }
            toastEl.textContent = message;
            toastEl.hidden = false;
            toastEl.classList.toggle('is-bad', !!bad);
            window.clearTimeout(toastTimer);
            toastTimer = window.setTimeout(function () {
                if (toastEl) toastEl.hidden = true;
            }, 3000);
        } catch (e) { /* 提示失败不影响主流程 */ }
    }

    /* ---------- 渲染 ---------- */
    function emptySections() {
        var recent = state.meetings.slice().sort(sortEmptyMeetings).slice(0, 5);
        var common = PAGES.filter(function (page) { return !!page.common; }).slice(0, 4);
        return [
            { label: '最近会议', items: recent },
            { label: '常用入口', items: common },
            { label: '快捷动作', items: actionItems() }
        ];
    }

    function querySections() {
        var query = state.query;
        return [
            { label: '会议', items: searchMeetings(query).slice(0, 6) },
            { label: '页面与功能', items: filterItems(PAGES, query).slice(0, 6) },
            { label: '形象', items: filterItems(state.avatars, query).slice(0, 4) },
            { label: '音色', items: filterItems(state.voices, query).slice(0, 4) },
            { label: '快捷动作', items: filterItems(actionItems(), query).slice(0, 4) }
        ];
    }

    function statusMessage(sections) {
        if (state.query) {
            var localMeetings = sections && sections[0] ? sections[0].items.length : 0;
            if (state.search.loading && !localMeetings) return { text: '正在检索会议…', tone: 'info' };
            if (state.search.error) return { text: '会议检索暂不可用，页面与动作仍可直接使用', tone: 'warn' };
            return null;
        }
        if (state.meetingsLoading) return { text: '正在载入最近会议…', tone: 'info' };
        if (state.meetingsError) return { text: '会议数据暂不可用，可直接使用页面入口与快捷动作', tone: 'warn' };
        return null;
    }

    function emptyBlock() {
        var box = document.createElement('div');
        box.className = 'kunyu-cmd__empty';
        box.setAttribute('role', 'status');
        var title = document.createElement('strong');
        var desc = document.createElement('span');
        if (state.query) {
            title.textContent = '没有找到「' + state.query + '」';
            desc.textContent = '试试会议标题、页面名、形象或音色；也可以输入“主题”“大屏”“纪要”。';
        } else {
            title.textContent = '暂无最近会议';
            desc.textContent = '可以直接使用页面入口与快捷动作。';
        }
        box.appendChild(title);
        box.appendChild(desc);
        return box;
    }

    function itemNode(item, index) {
        var node = document.createElement('button');
        node.type = 'button';
        node.className = 'kunyu-cmd__item';
        node.id = 'kunyuCmdOpt-' + index;
        node.setAttribute('role', 'option');
        node.setAttribute('aria-selected', 'false');
        node.setAttribute('data-index', String(index));

        var icon = document.createElement('span');
        icon.className = 'kunyu-cmd__icon';
        icon.innerHTML = ICONS[item.kind] || ICONS.page;
        node.appendChild(icon);

        var main = document.createElement('span');
        main.className = 'kunyu-cmd__main';
        var title = document.createElement('span');
        title.className = 'kunyu-cmd__title';
        title.textContent = item.title;
        main.appendChild(title);
        if (item.meta || item.subtitle) {
            var meta = document.createElement('span');
            meta.className = 'kunyu-cmd__meta';
            meta.textContent = item.meta || item.subtitle;
            main.appendChild(meta);
        }
        node.appendChild(main);

        if (item.badge) {
            var badge = document.createElement('span');
            badge.className = 'kunyu-cmd__badge is-' + (item.badge.tone || 'muted');
            badge.textContent = item.badge.text;
            node.appendChild(badge);
        }
        var enter = document.createElement('span');
        enter.className = 'kunyu-cmd__enter';
        enter.textContent = '↵';
        node.appendChild(enter);

        node.addEventListener('click', function () {
            execute(item);
        });
        node.addEventListener('mousemove', function () {
            if (state.open) setActive(index, false);
        });
        return node;
    }

    function render() {
        if (!state.open || !bodyEl) return;
        var sections = state.query ? querySections() : emptySections();
        var flat = [];
        sections.forEach(function (section) {
            section.items.forEach(function (item) { flat.push(item); });
        });
        state.flat = flat;

        bodyEl.replaceChildren();
        var note = statusMessage(sections);
        if (note) {
            noteEl.textContent = note.text;
            noteEl.className = 'kunyu-cmd__note is-' + note.tone;
            noteEl.hidden = false;
        } else {
            noteEl.hidden = true;
            noteEl.textContent = '';
        }

        var index = 0;
        sections.forEach(function (section) {
            if (!section.items.length) return;
            var head = document.createElement('div');
            head.className = 'kunyu-cmd__group';
            head.textContent = section.label;
            bodyEl.appendChild(head);
            section.items.forEach(function (item) {
                bodyEl.appendChild(itemNode(item, index));
                index += 1;
            });
        });
        if (!flat.length) bodyEl.appendChild(emptyBlock());

        if (state.active >= flat.length) state.active = flat.length - 1;
        if (state.active < 0) state.active = 0;
        setActive(flat.length ? state.active : -1, true);
    }

    function setActive(index, scroll) {
        var nodes = bodyEl ? bodyEl.querySelectorAll('.kunyu-cmd__item') : [];
        for (var i = 0; i < nodes.length; i++) {
            var on = i === index;
            nodes[i].classList.toggle('is-active', on);
            nodes[i].setAttribute('aria-selected', on ? 'true' : 'false');
        }
        state.active = index;
        if (index >= 0 && nodes[index]) {
            input.setAttribute('aria-activedescendant', nodes[index].id);
            if (scroll !== false && nodes[index].scrollIntoView) {
                nodes[index].scrollIntoView({ block: 'nearest' });
            }
        } else {
            input.removeAttribute('aria-activedescendant');
        }
    }

    function execute(item) {
        if (!item) return;
        remember(item);
        close();
        try {
            if (typeof item.run === 'function') item.run(item);
            else if (item.url) window.location.assign(item.url);
        } catch (e) {
            toast('操作失败：' + ((e && e.message) || e), true);
        }
    }

    /* ---------- 构建 ---------- */
    function ensureBuilt() {
        if (state.built && panel) return;
        panel = document.createElement('div');
        panel.id = 'kunyuCommandPalette';
        panel.className = 'kunyu-cmd';
        panel.hidden = true;
        panel.innerHTML =
            '<div class="kunyu-cmd__backdrop" data-cmd-close="1"></div>' +
            '<div class="kunyu-cmd__dialog" role="dialog" aria-modal="true" aria-label="命令面板">' +
                '<div class="kunyu-cmd__search">' +
                    '<span class="kunyu-cmd__search-icon">' + ICONS.search + '</span>' +
                    '<input id="kunyuCmdInput" class="kunyu-cmd__input" type="text" role="combobox" ' +
                        'aria-expanded="false" aria-controls="kunyuCmdList" aria-autocomplete="list" ' +
                        'aria-label="搜索会议、页面、形象与音色" ' +
                        'placeholder="搜索会议、页面、形象、音色…" autocomplete="off" spellcheck="false">' +
                    '<span class="kunyu-cmd__esc">Esc</span>' +
                    '<button type="button" id="kunyuCmdClose" class="kunyu-cmd__close" data-cmd-close="1" aria-label="关闭命令面板">' + ICONS.close + '</button>' +
                '</div>' +
                '<div class="kunyu-cmd__note" id="kunyuCmdNote" role="status" hidden></div>' +
                '<div class="kunyu-cmd__body" id="kunyuCmdList" role="listbox" aria-label="搜索结果"></div>' +
                '<div class="kunyu-cmd__foot"><span>↑↓ 选择 · Enter 打开 · Tab 切换</span><span class="kunyu-cmd__kbd">⌘K / Ctrl+K</span></div>' +
            '</div>';
        document.body.appendChild(panel);

        input = panel.querySelector('#kunyuCmdInput');
        bodyEl = panel.querySelector('#kunyuCmdList');
        noteEl = panel.querySelector('#kunyuCmdNote');

        panel.addEventListener('click', function (event) {
            var closeEl = event.target && event.target.closest ? event.target.closest('[data-cmd-close]') : null;
            if (closeEl) {
                close();
                return;
            }
            if (event.target && event.target.id === 'kunyuCmdClose') close();
        });
        input.addEventListener('input', onQueryInput);
        input.addEventListener('compositionstart', function () { state.composing = true; });
        input.addEventListener('compositionend', function () {
            state.composing = false;
            onQueryInput();
        });
        state.built = true;
    }

    function onQueryInput() {
        if (!input || state.composing) return;
        var query = input.value.trim().slice(0, QUERY_MAX);
        if (query === state.query) return;
        state.query = query;
        state.active = 0;
        if (!query) {
            clearSearch();
            render();
            return;
        }
        scheduleMeetingSearch();
    }

    /* ---------- 开关 ---------- */
    function open() {
        var started = now();
        ensureBuilt();
        if (state.open) {
            try { input.focus({ preventScroll: true }); } catch (e) { input.focus(); }
            return 0;
        }
        state.previousFocus = document.activeElement && document.activeElement !== document.body
            ? document.activeElement
            : null;
        state.query = '';
        state.recent = readRecent();
        state.active = 0;
        clearSearch();
        input.value = '';
        input.setAttribute('aria-expanded', 'true');
        state.open = true;
        panel.hidden = false;
        document.documentElement.classList.add('kunyu-cmd-open');
        render();
        try { input.focus({ preventScroll: true }); } catch (e) { input.focus(); }
        ensureMeetings().catch(function () { /* 状态由 meetingsError 呈现 */ });
        ensureAssets();
        return Math.round((now() - started) * 10) / 10;
    }

    function close() {
        if (!state.open) return;
        state.open = false;
        state.composing = false;
        if (panel) panel.hidden = true;
        document.documentElement.classList.remove('kunyu-cmd-open');
        if (input) {
            input.setAttribute('aria-expanded', 'false');
            input.removeAttribute('aria-activedescendant');
        }
        var previous = state.previousFocus;
        state.previousFocus = null;
        if (previous && typeof previous.focus === 'function' && document.contains(previous)) {
            try { previous.focus({ preventScroll: true }); } catch (e) { previous.focus(); }
        }
    }

    function toggle() {
        if (state.open) close();
        else open();
    }

    /* ---------- 键盘 ---------- */
    function onKeydown(event) {
        var key = String(event.key || '');
        var lower = key.toLowerCase();
        if ((event.ctrlKey || event.metaKey) && !event.altKey && lower === 'k') {
            event.preventDefault();
            event.stopPropagation();
            toggle();
            return;
        }
        if (!state.open) return;
        if (key === 'Escape') {
            event.preventDefault();
            event.stopPropagation();
            close();
            return;
        }
        if (key === 'ArrowDown' || key === 'ArrowUp') {
            event.preventDefault();
            event.stopPropagation();
            if (!state.flat.length) return;
            var direction = key === 'ArrowDown' ? 1 : -1;
            var next = state.active + direction;
            if (next < 0) next = state.flat.length - 1;
            else if (next >= state.flat.length) next = 0;
            setActive(next);
            return;
        }
        if (key === 'Tab' && !event.ctrlKey && !event.metaKey && !event.altKey) {
            event.preventDefault();
            event.stopPropagation();
            if (!state.flat.length) return;
            var step = event.shiftKey ? -1 : 1;
            var target = state.active + step;
            if (target < 0) target = state.flat.length - 1;
            else if (target >= state.flat.length) target = 0;
            setActive(target);
            return;
        }
        if (key === 'Enter' && !event.isComposing) {
            if (event.target && event.target.id === 'kunyuCmdClose') return;
            event.preventDefault();
            event.stopPropagation();
            var item = state.flat[state.active];
            if (item) execute(item);
        }
    }

    function onFocusIn(event) {
        if (!state.open || !panel) return;
        if (event.target && panel.contains(event.target)) return;
        try { input.focus({ preventScroll: true }); } catch (e) { input.focus(); }
    }

    /* ---------- 入口按钮 ---------- */
    function mountTrigger() {
        if (document.getElementById('kunyuCmdTrigger')) return;
        var button = document.createElement('button');
        button.type = 'button';
        button.id = 'kunyuCmdTrigger';
        button.className = 'kunyu-cmd-trigger';
        button.innerHTML = ICONS.search +
            '<span class="kunyu-cmd-trigger__label">搜索</span>' +
            '<kbd class="kunyu-cmd-trigger__kbd">' + (IS_MAC ? '⌘K' : 'Ctrl K') + '</kbd>';
        button.setAttribute('aria-label', '打开命令面板（Ctrl+K 或 ⌘K）');
        button.title = '搜索会议、页面、形象与音色（Ctrl+K / ⌘K）';
        button.addEventListener('click', function (event) {
            event.preventDefault();
            open();
        });

        var themeButton = document.getElementById('kunyuThemeToggle');
        if (themeButton && themeButton.parentNode) {
            if (themeButton.classList.contains('is-floating')) button.classList.add('is-floating');
            themeButton.parentNode.insertBefore(button, themeButton);
            return;
        }
        var header = document.querySelector('header');
        if (header) {
            header.appendChild(button);
            return;
        }
        button.classList.add('is-floating');
        document.body.appendChild(button);
    }

    function init() {
        mountTrigger();
        document.addEventListener('keydown', onKeydown, true);
        document.addEventListener('focusin', onFocusIn, true);
    }

    window.KunyuCommandPalette = {
        open: open,
        close: close,
        toggle: toggle
    };

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
