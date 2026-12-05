/* Meeting-minutes renderer modelled on Feishu's 智能纪要 information architecture:
 * 会议摘要 -> 章节纪要 -> 待办事项（责任人/时间） -> 全文/主持过程.
 * Parses the Markdown written by host/brain.py; renders with DOM APIs (no raw HTML injection).
 */
(function () {
    const STATUS = {
        done: ["已完成", "is-done"],
        active: ["进行中", "is-active"],
        pending: ["待进行", "is-pending"],
        skipped: ["已跳过", "is-skipped"],
    };
    const KINDS = {
        opening: "开场", prompt: "追问", answer: "回答", advance: "推进",
        closing: "收尾", interrupt: "打断", agenda: "议程调整",
        manual: "手动", time_check: "报时",
    };
    const OWNER_BY_RE = /(?:由|让|请)\s*([\u4e00-\u9fa5]{2,3})(?=[，,。；;、\s]|负责|跟进|对接|推进|确认|完成|安排|处理|输出|提交|验收|排期)/;
    const OWNER_SURNAME_RE = /(?:^|[，,。；;、\s])([张王李刘陈杨赵黄周吴徐孙胡朱高林何郭马罗梁宋郑谢韩唐冯于董萧程曹袁邓许傅沈曾彭吕苏卢蒋蔡贾丁魏薛叶阎余潘杜戴夏钟汪田任姜范方石姚谭廖邹熊金陆郝孔白崔康毛邱秦江史顾侯邵孟龙万段雷钱汤尹黎易常武乔贺赖龚文])([\u4e00-\u9fa5]{1,2})(?=负责|跟进|对接|推进|确认|完成|安排|处理|输出|提交|验收|排期)/;
    const ACTION_RE = /(负责|跟进|对接|推进|确认|完成|安排|处理|输出|提交|验收|排期|待办|需要|记得)/;
    const DUE_RE = /(本周[一二三四五六日天]?|下周[一二三四五六日天]?|周[一二三四五六日天]|(\d{4}年)?\d{1,2}月\d{1,2}日|今天|明天|后天)/;
    const BAD_OWNERS = new Set(["我们", "你们", "他们", "大家", "这边", "那边", "现在", "这个", "那个", "可以", "需要"]);

    function el(tag, cls, text) {
        const node = document.createElement(tag);
        if (cls) node.className = cls;
        if (text !== undefined && text !== null) node.textContent = String(text);
        return node;
    }

    function badge(text, cls) {
        return el("span", "md-badge " + (cls || ""), text);
    }

    function timeToSeconds(t) {
        const p = String(t || "").split(":").map(Number);
        if (p.length !== 3 || p.some(n => Number.isNaN(n))) return -1;
        return p[0] * 3600 + p[1] * 60 + p[2];
    }

    function parseStructuredItem(line) {
        const body = line.replace(/^-\s+/, "").trim();
        if (!body || /^未识别/.test(body)) return null;
        const parts = body.split("｜").map(x => x.trim());
        const item = { text: parts[0] || "", owner: "", due: "", evidence: "" };
        parts.slice(1).forEach(p => {
            const m = p.match(/^(负责人|截止|依据)\s*[：:]\s*(.*)$/);
            if (!m) return;
            const val = m[2].trim();
            if (val === "" || val === "待确认") return;
            if (m[1] === "负责人") item.owner = val;
            else if (m[1] === "截止") item.due = val;
            else if (m[1] === "依据") item.evidence = val;
        });
        return item;
    }

    function parseMinutes(markdown) {
        const lines = String(markdown || "").replace(/\r\n/g, "\n").split("\n");
        const model = {
            title: "会议纪要", date: "", sessions: [],
            agenda: [], transcript: [], actions: [], conclusions: [], evidence: [], gaps: [],
            decisions: [], structuredTodos: [], risks: [], issues: [], openQuestions: [],
            hasStructured: false,
        };
        const sections = [];
        let current = null;
        lines.forEach(line => {
            if (line.startsWith("# ")) {
                const raw = line.slice(2).trim();
                const m = raw.match(/^(.*?)\s+(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})$/);
                if (m) { model.title = m[1] || model.title; model.date = m[2]; }
                else model.title = raw || model.title;
            } else if (line.startsWith("## ")) {
                current = { title: line.slice(3).trim(), lines: [] };
                sections.push(current);
            } else if (current) {
                current.lines.push(line.replace(/\s+$/, ""));
            }
        });
        model.sections = sections;

        sections.forEach(sec => {
            const body = sec.lines.filter(x => x.trim() !== "");
            if (/^议程/.test(sec.title)) {
                body.forEach(line => {
                    const m = line.match(/^(\d+)\.\s+(.+?)（(\d+)分钟，([^）]+)）$/);
                    if (!m) return;
                    const st = STATUS[m[4].trim()] || [m[4].trim(), "is-pending"];
                    model.agenda.push({ index: Number(m[1]), title: m[2], minutes: Number(m[3]), status: m[4].trim(), statusLabel: st[0], statusClass: st[1] });
                });
            } else if (/^对话记录/.test(sec.title)) {
                body.forEach(line => {
                    const m = line.match(/^-\s+(\d{1,2}:\d{2}:\d{2})\s+(.*)$/);
                    if (m) model.transcript.push({ time: m[1], text: m[2].trim(), seconds: timeToSeconds(m[1]) });
                });
            } else if (/^主持人动作/.test(sec.title)) {
                body.forEach(line => {
                    const m = line.match(/^-\s+(\d{1,2}:\d{2}:\d{2})\s+(.*)$/);
                    if (!m) return;
                    let text = m[2].trim();
                    let kind = "other";
                    const km = text.match(/^\[([^\]]+)\]\s*(.*)$/);
                    if (km) { kind = km[1]; text = km[2]; }
                    model.actions.push({ time: m[1], kind, text, seconds: timeToSeconds(m[1]) });
                });
            } else if (/^结论与待办/.test(sec.title)) {
                body.forEach(line => {
                    const m = line.match(/^-\s+(.*)$/);
                    if (m && !/未识别/.test(m[1])) model.conclusions.push(m[1].trim());
                });
            } else if (/^结论/.test(sec.title)) {
                model.hasStructured = true;
                body.forEach(line => {
                    const it = parseStructuredItem(line);
                    if (!it || !it.text) return;
                    model.decisions.push(it);
                    model.conclusions.push(it.text);
                });
            } else if (/^待办/.test(sec.title)) {
                model.hasStructured = true;
                body.forEach(line => {
                    const it = parseStructuredItem(line);
                    if (it && it.text) model.structuredTodos.push(it);
                });
            } else if (/^风险/.test(sec.title)) {
                model.hasStructured = true;
                body.forEach(line => {
                    const it = parseStructuredItem(line);
                    if (it && it.text) model.risks.push(it);
                });
            } else if (/^问题/.test(sec.title)) {
                model.hasStructured = true;
                body.forEach(line => {
                    const it = parseStructuredItem(line);
                    if (it && it.text) model.issues.push(it);
                });
            } else if (/^待确认/.test(sec.title)) {
                model.hasStructured = true;
                body.forEach(line => {
                    const it = parseStructuredItem(line);
                    if (it && it.text) model.openQuestions.push(it);
                });
            } else if (/^资料依据/.test(sec.title)) {
                body.forEach(line => {
                    const m = line.match(/^-\s+(.*)$/);
                    if (m && m[1].trim() !== "无") model.evidence.push(m[1].trim());
                });
            } else if (/^资料缺口/.test(sec.title)) {
                body.forEach(line => {
                    const m = line.match(/^-\s+(.*)$/);
                    if (m && m[1].trim() !== "无") model.gaps.push(m[1].trim());
                });
            }
        });
        return model;
    }

    function actionTime(kind) {
        const a = modelAction(kind);
        return a ? a.seconds : -1;
    }
    let currentModel = null;
    function modelAction(kind) {
        if (!currentModel) return null;
        return currentModel.actions.find(x => x.kind === kind) || null;
    }

    function durationText(model) {
        const first = model.actions.length ? model.actions[0].seconds : -1;
        const last = model.actions.length ? model.actions[model.actions.length - 1].seconds : -1;
        if (first < 0 || last < 0 || last < first) return "";
        const mins = Math.max(1, Math.round((last - first) / 60));
        return mins + " 分钟";
    }

    function chapterWindows(model) {
        const starts = [];
        const opening = model.actions.find(a => a.kind === "opening");
        if (opening) starts.push(opening.seconds);
        model.actions.filter(a => a.kind === "advance").forEach(a => starts.push(a.seconds));
        const closing = model.actions.find(a => a.kind === "closing");
        const end = closing ? closing.seconds : (model.actions.length ? model.actions[model.actions.length - 1].seconds : -1);
        return model.agenda.map((item, i) => {
            const start = i < starts.length ? starts[i] : -1;
            const next = i + 1 < starts.length ? starts[i + 1] : end;
            return { item, start, end: next };
        });
    }

    function fmtClock(seconds) {
        if (seconds < 0) return "";
        const h = Math.floor(seconds / 3600), m = Math.floor((seconds % 3600) / 60), s = seconds % 60;
        return [h, m, s].map(x => String(x).padStart(2, "0")).join(":");
    }

    function excerptFor(model, window) {
        if (window.start < 0) return "";
        const lines = model.transcript.filter(x => x.seconds >= window.start && x.seconds < (window.end > 0 ? window.end : Infinity));
        const useful = lines.filter(x => x.text.replace(/[^\w一-鿿]/g, "").length >= 4);
        if (!useful.length) return "";
        return useful.slice(0, 2).map(x => x.text).join("；");
    }

    function structuredChips(item) {
        const meta = el("div", "md-todo-meta");
        if (item.owner) meta.appendChild(el("span", "md-chip", "责任人 " + item.owner));
        if (item.due) meta.appendChild(el("span", "md-chip md-chip-due", "截止 " + item.due));
        if (item.evidence) meta.appendChild(el("span", "md-chip", "依据 " + item.evidence));
        if (!item.owner && !item.due) meta.appendChild(el("span", "md-chip", "待确认"));
        return meta;
    }

    function structuredItemRow(item, cls) {
        const row = el("div", "md-list-item " + (cls || ""));
        row.appendChild(el("span", "md-list-dot"));
        const main = el("div", "md-todo-main");
        main.appendChild(el("div", "md-list-text", item.text));
        main.appendChild(structuredChips(item));
        row.appendChild(main);
        return row;
    }

    function extractTodos(model) {
        const todos = [];
        model.transcript.forEach(line => {
            const text = line.text.trim();
            if (!ACTION_RE.test(text)) return;
            if (/[？?]$/.test(text)) return;
            let owner = "";
            const byMatch = text.match(OWNER_BY_RE);
            if (byMatch) owner = byMatch[1];
            if (!owner) {
                const surMatch = text.match(OWNER_SURNAME_RE);
                if (surMatch) owner = surMatch[1] + surMatch[2];
            }
            if (owner && BAD_OWNERS.has(owner)) owner = "";
            const dueMatch = text.match(DUE_RE);
            const due = dueMatch ? dueMatch[0] : "";
            if (!owner && !due) return;
            const key = text.replace(/\s+/g, "");
            if (todos.some(t => t.key === key)) return;
            todos.push({ text, owner, due, key });
        });
        return todos;
    }

    function summaryParagraph(model, todos) {
        const total = model.agenda.length;
        const done = model.agenda.filter(a => a.status === "done").length;
        const skipped = model.agenda.filter(a => a.status === "skipped").length;
        const topics = model.agenda.map(a => a.title).filter(Boolean).slice(0, 4).join("、");
        const parts = [];
        if (topics) parts.push(`本次会议围绕「${topics}」展开`);
        parts.push(`共记录 ${model.transcript.length} 条发言、${model.actions.length} 个主持动作`);
        if (total) parts.push(`${done}/${total} 项议程完成${skipped ? `，${skipped} 项跳过` : ""}`);
        if (model.conclusions.length) {
            const conclusions = model.conclusions.slice(0, 2).map(x => x.replace(/[。；;]+$/, "")).join("；");
            parts.push(`形成的结论：${conclusions}`);
        } else {
            parts.push("未识别到明确结论，建议人工复核");
        }
        if (model.risks.length) parts.push(`识别出 ${model.risks.length} 项风险`);
        if (model.openQuestions.length) parts.push(`${model.openQuestions.length} 个问题待确认`);
        if (todos.length) parts.push(`识别出 ${todos.length} 项待办，责任人与时间请在会前/会后人工确认`);
        return parts.join("；") + "。";
    }

    function hero(model, mode) {
        const wrap = el("header", "md-hero");
        const left = el("div", "md-hero-main");
        left.appendChild(el("div", "md-eyebrow", "KUNVOICE · AI MEETING NOTES"));
        left.appendChild(el("h1", "", model.title || "会议纪要"));
        const meta = el("div", "md-meta");
        if (model.date) meta.appendChild(el("span", "md-date", model.date));
        const dur = durationText(model);
        if (dur) meta.appendChild(el("span", "", dur));
        meta.appendChild(el("span", "", "AI 主持 · 鲲语"));
        meta.appendChild(el("span", "", "参会人：现场参会人（未分说话人）"));
        left.appendChild(meta);
        wrap.appendChild(left);
        const right = el("div", "md-hero-side");
        right.appendChild(el("span", "md-ai-pill", "AI 生成"));
        wrap.appendChild(right);
        return wrap;
    }

    function summaryView(model) {
        currentModel = model;
        const root = el("article", "md-doc");
        root.appendChild(hero(model));
        const structuredTodos = model.structuredTodos;
        const autoTodos = extractTodos(model);
        const todos = structuredTodos.length ? structuredTodos : autoTodos;
        const todosStructured = structuredTodos.length > 0;

        const summary = el("section", "md-summary");
        const sh = el("div", "md-summary-head");
        sh.appendChild(el("h2", "", "会议摘要"));
        sh.appendChild(el("span", "md-summary-note", "AI 生成 · 建议复核"));
        summary.appendChild(sh);
        summary.appendChild(el("p", "md-summary-text", summaryParagraph(model, todos)));
        const stats = el("div", "md-stats");
        const done = model.agenda.filter(a => a.status === "done").length;
        const statItems = [
            ["议程完成", done + " / " + model.agenda.length],
            ["发言记录", String(model.transcript.length)],
            ["主持动作", String(model.actions.length)],
            ["结论", String(model.decisions.length || model.conclusions.length)],
            ["风险", String(model.risks.length)],
            ["待办事项", String(todos.length)],
        ];
        statItems.forEach(([k, v]) => {
            const it = el("div", "md-stat");
            it.appendChild(el("div", "md-stat-value", v));
            it.appendChild(el("div", "md-stat-label", k));
            stats.appendChild(it);
        });
        summary.appendChild(stats);
        root.appendChild(summary);

        // 待办事项
        const todoSec = el("section", "md-section md-todos");
        const th = el("h2", "", "待办事项");
        th.appendChild(el("span", "md-section-note", todos.length ? todos.length + " 项 · " + (todosStructured ? "结构化抽取" : "自动提取") : "未识别到明确待办"));
        todoSec.appendChild(th);
        if (todos.length) {
            const list = el("div", "md-todo-list");
            todos.forEach(todo => {
                const item = el("div", "md-todo-item");
                item.appendChild(el("span", "md-todo-check"));
                const main = el("div", "md-todo-main");
                main.appendChild(el("div", "md-todo-text", todo.text));
                const meta = el("div", "md-todo-meta");
                if (todo.owner) meta.appendChild(el("span", "md-chip", "责任人 " + todo.owner));
                if (todo.due) meta.appendChild(el("span", "md-chip md-chip-due", "截止 " + todo.due));
                if (todo.evidence) meta.appendChild(el("span", "md-chip", "依据 " + todo.evidence));
                if (!todo.owner && !todo.due) meta.appendChild(el("span", "md-chip", "待确认"));
                main.appendChild(meta);
                item.appendChild(main);
                list.appendChild(item);
            });
            todoSec.appendChild(list);
            todoSec.appendChild(el("p", "md-note", todosStructured
                ? "待办来自结构化抽取，责任人与时间请复核。"
                : "待办由发言中的“负责/跟进/确认/完成”等语句自动提取，责任人与时间请复核。"));
        } else {
            todoSec.appendChild(el("p", "md-empty", "本场没有识别到明确待办；可在「文字记录」里查看原始发言。"));
        }
        root.appendChild(todoSec);

        // 结论、风险与待确认
        const groups = [
            ["结论", model.decisions],
            ["风险", model.risks],
            ["问题", model.issues],
            ["待确认", model.openQuestions],
        ].filter(([, items]) => items && items.length);
        if (groups.length) {
            const insightSec = el("section", "md-section md-insights");
            insightSec.appendChild(el("h2", "", "结论、风险与待确认"));
            groups.forEach(([label, items]) => {
                const g = el("div", "md-group");
                const gh = el("div", "md-chapter-head");
                gh.appendChild(el("span", "md-chapter-title", label));
                gh.appendChild(el("span", "md-section-note", items.length + " 项"));
                g.appendChild(gh);
                const l = el("div", "md-list");
                items.forEach(it => l.appendChild(structuredItemRow(it, "md-insight")));
                g.appendChild(l);
                insightSec.appendChild(g);
            });
            root.appendChild(insightSec);
        }

        // 章节纪要
        const chapters = chapterWindows(model);
        const chapterSec = el("section", "md-section");
        const ch = el("h2", "", "章节纪要");
        ch.appendChild(el("span", "md-section-note", model.agenda.length + " 项议程"));
        chapterSec.appendChild(ch);
        if (chapters.length) {
            const grid = el("div", "md-chapters");
            chapters.forEach(({ item, start, end }) => {
                const card = el("div", "md-chapter");
                const head = el("div", "md-chapter-head");
                head.appendChild(el("span", "md-chapter-index", String(item.index)));
                head.appendChild(el("span", "md-chapter-title", item.title));
                head.appendChild(badge(item.statusLabel, item.statusClass));
                card.appendChild(head);
                const meta = el("div", "md-chapter-meta");
                meta.appendChild(el("span", "", item.minutes + " 分钟"));
                if (start >= 0) meta.appendChild(el("span", "", "时间 " + fmtClock(start) + (end > 0 ? "–" + fmtClock(end) : "")));
                else meta.appendChild(el("span", "", "未进入本项"));
                card.appendChild(meta);
                const ex = excerptFor(model, { item, start, end });
                card.appendChild(el("p", ex ? "md-chapter-text" : "md-chapter-text is-empty", ex || "本项无发言记录"));
                grid.appendChild(card);
            });
            chapterSec.appendChild(grid);
        } else {
            chapterSec.appendChild(el("p", "md-empty", "（无议程）"));
        }
        root.appendChild(chapterSec);

        // 资料依据/缺口
        if (model.evidence.length || model.gaps.length) {
            const ev = el("section", "md-section md-evidence");
            ev.appendChild(el("h2", "", "资料依据与缺口"));
            if (model.evidence.length) {
                const l = el("div", "md-list");
                model.evidence.forEach(x => { const r = el("div", "md-list-item"); r.appendChild(el("span", "md-list-dot")); r.appendChild(el("span", "md-list-text", x)); l.appendChild(r); });
                ev.appendChild(l);
            }
            if (model.gaps.length) {
                ev.appendChild(el("p", "md-note", "待补资料：" + model.gaps.join("；")));
            }
            root.appendChild(ev);
        }

        root.appendChild(el("div", "md-foot", "AI 生成，建议人工复核 · 由鲲语 AI 主持自动整理"));
        return root;
    }

    function transcriptView(model) {
        currentModel = model;
        const root = el("article", "md-doc md-doc-transcript");
        const compact = el("header", "md-hero md-hero-compact");
        const left = el("div", "md-hero-main");
        left.appendChild(el("h1", "", "文字记录"));
        const meta = el("div", "md-meta");
        if (model.date) meta.appendChild(el("span", "md-date", model.date));
        meta.appendChild(el("span", "", model.transcript.length + " 条发言"));
        meta.appendChild(el("span", "", "AI 主持 · 鲲语"));
        left.appendChild(meta);
        compact.appendChild(left);
        root.appendChild(compact);
        const list = el("div", "md-transcript");
        if (!model.transcript.length) {
            root.appendChild(el("p", "md-empty", "本场没有记录到发言。"));
            return root;
        }
        model.transcript.forEach(line => {
            const row = el("div", "md-transcript-row");
            row.appendChild(el("span", "md-transcript-time", line.time));
            row.appendChild(el("span", "md-transcript-text", line.text));
            list.appendChild(row);
        });
        root.appendChild(list);
        root.appendChild(el("div", "md-foot", "逐字记录来自现场 ASR，可能存在识别误差"));
        return root;
    }

    function actionsView(model) {
        currentModel = model;
        const root = el("article", "md-doc md-doc-transcript");
        const compact = el("header", "md-hero md-hero-compact");
        const left = el("div", "md-hero-main");
        left.appendChild(el("h1", "", "主持过程"));
        const meta = el("div", "md-meta");
        if (model.date) meta.appendChild(el("span", "md-date", model.date));
        meta.appendChild(el("span", "", model.actions.length + " 个动作"));
        left.appendChild(meta);
        compact.appendChild(left);
        root.appendChild(compact);
        if (!model.actions.length) {
            root.appendChild(el("p", "md-empty", "主持人没有动作。"));
            return root;
        }
        const list = el("div", "md-transcript");
        model.actions.forEach(line => {
            const row = el("div", "md-transcript-row");
            row.appendChild(el("span", "md-transcript-time", line.time));
            row.appendChild(el("span", "md-kind is-" + line.kind, KINDS[line.kind] || line.kind));
            row.appendChild(el("span", "md-transcript-text", line.text));
            list.appendChild(row);
        });
        root.appendChild(list);
        root.appendChild(el("div", "md-foot", "主持过程用于现场排障，不等同于会议结论"));
        return root;
    }

    function renderMinutesMarkdown(markdown, options) {
        const model = parseMinutes(markdown);
        const view = (options && options.view) || "summary";
        if (view === "transcript") return transcriptView(model);
        if (view === "actions") return actionsView(model);
        return summaryView(model);
    }

    window.parseMinutesMarkdown = parseMinutes;
    window.renderMinutesMarkdown = renderMinutesMarkdown;
})();
