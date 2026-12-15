// #333 pre-meeting brief: pure assembly + static wiring (no browser/server).
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const brief = require('../web/assets/js/host-brief.js');

const ROOT = path.join(__dirname, '..');
const HOST = fs.readFileSync(path.join(ROOT, 'web', 'host.html'), 'utf8');
const JS = fs.readFileSync(path.join(ROOT, 'web', 'assets', 'js', 'host-brief.js'), 'utf8');

test('brief facts are verbatim, sourced, capped at five and skip coverage gaps', () => {
    const markdown = [
        '# 会议资料简报',
        '',
        '## 项目A',
        '- 评审时间：2026-12-28 上午 9:30。',
        '- 项目负责人：张伟。',
        '- 维保比例是 12%。',
        '- 这是一句没有数字和人名的话。',
        '- 评审时间：2026-12-28 上午 9:30。',
        '',
        '## 项目B',
        '- 预算 320 万元，分两期支付。',
        '- 交付日期 2027-01-15。',
        '- 版本 V2.3 已冻结。',
        '',
        '## 未覆盖问题',
        '- 预算审批人未提供。',
    ].join('\n');
    const parsed = brief.parseBriefMarkdown(markdown, {limit: 5});
    assert.equal(parsed.items.length, 5);
    assert.equal(parsed.empty, false);
    assert.equal(parsed.items[0].source, '项目A');
    assert.match(parsed.items[0].text, /2026-12-28/);
    assert.equal(new Set(parsed.items.map(x => x.text)).size, parsed.items.length);
    assert.ok(parsed.items.every(x => !/未提供/.test(x.text)));
    assert.ok(parsed.items.every(x => x.source));
});

test('fewer than three facts is returned honestly, not padded', () => {
    const parsed = brief.parseBriefMarkdown('## 资料\n- 预算 30 万元。\n');
    assert.equal(parsed.items.length, 1);
    assert.equal(parsed.items[0].source, '资料');
});

test('a brief without digits, dates or names yields an empty state', () => {
    const parsed = brief.parseBriefMarkdown('## 资料\n- 今天天气不错。\n- 大家继续努力。\n');
    assert.equal(parsed.items.length, 0);
    assert.equal(parsed.empty, true);
});

test('prior meeting never reuses the meeting open in this tab', () => {
    const items = [
        {file: 'current.md', meeting_id: 'current', mtime: 200},
        {file: 'old.md', meeting_id: 'old', mtime: 100},
        {file: 'older.md', meeting_id: 'older', mtime: 50},
    ];
    assert.equal(brief.pickPriorMeeting(items, ['current']), items[1]);
    assert.equal(brief.pickPriorMeeting(items, ['current', 'old']), items[2]);
    assert.equal(brief.pickPriorMeeting([], ['current']), null);
    assert.equal(brief.pickPriorMeeting([items[0]], ['current']), null);
});

test('opening line uses only real conclusion/action/agenda text', () => {
    assert.equal(
        brief.buildOpeningLine({date: '2026-12-14', conclusion: '联调验收定在周三', action: '确认预算'}),
        '上次（2026-12-14）定了「联调验收定在周三」；本场先确认预算。');
    assert.equal(
        brief.buildOpeningLine({date: '2026-12-14', conclusion: '联调验收定在周三', agendaTitle: '项目复盘'}),
        '上次（2026-12-14）定了「联调验收定在周三」；本场先确认「项目复盘」的目标。');
    assert.equal(
        brief.buildOpeningLine({action: '补齐验收材料'}),
        '上场还有待办：补齐验收材料；本场先确认进度和责任人。');
    assert.equal(
        brief.buildOpeningLine({agendaTitle: '开场致辞'}),
        '本场从「开场致辞」开始，先确认目标和到会人。');
    assert.equal(brief.buildOpeningLine({}),
        '先确认本场目标和到会人，再进入议程。');
});

test('agenda points come from goal, notes, done_when, then cue', () => {
    const rows = brief.normalizeAgenda([
        {title: '开场', minutes: 2, goal: '介绍来宾'},
        {title: '评审', minutes: 30, notes: '逐项过风险'},
        {title: '收尾', minutes: 5, done_when: ['确认待办', '约定下次时间']},
        '自由讨论',
    ]);
    assert.equal(rows.length, 4);
    assert.equal(rows[0].points, '介绍来宾');
    assert.equal(rows[1].points, '逐项过风险');
    assert.equal(rows[2].points, '确认待办；约定下次时间');
    assert.equal(rows[3].title, '自由讨论');
    assert.ok(rows.every(x => x.minutes >= 1));
});

test('done actions are excluded and blocked/disputed stay visible', () => {
    const rows = brief.openActions([
        {text: 'a', status: 'done'},
        {text: 'b', status: 'blocked'},
        {text: 'c', status: 'disputed'},
        {text: 'd', status: 'open'},
        {text: 'e'},
    ]);
    assert.deepEqual(rows.map(x => x.text), ['b', 'c', 'd']);
    assert.equal(brief.openActionCount([
        {text: 'a', status: 'done'}, {text: 'b', status: 'blocked'},
        {text: 'c'}, {text: 'd'}, {text: 'e'},
    ]), 4);
    assert.equal(brief.statusLabel('blocked'), '阻塞');
    assert.equal(brief.statusLabel('disputed'), '有冲突');
});

test('host page mounts all four blocks and the reopen control', () => {
    for (const id of [
        'hostBrief', 'briefPrior', 'briefAgenda', 'briefFacts', 'briefOpening',
        'briefConclusions', 'briefActions', 'briefAgendaList', 'briefFactsList',
        'briefOpeningText', 'briefCopyOpening', 'briefCollapse', 'briefReopen',
        'briefReopenText',
    ]) {
        assert.match(HOST, new RegExp(`id="${id}"`));
    }
    for (const copy of ['上场承接', '本场议程', '关键数字/人名', '建议开场']) {
        assert.ok(HOST.includes(copy), copy);
    }
    assert.match(HOST, /\/assets\/js\/host-brief\.js/);
    assert.match(HOST, /\/assets\/host-brief\.css/);
    assert.match(HOST, /KunyuHostBrief\.tick\(hostBriefContext\(\)\)/);
    assert.match(HOST, /KunyuHostBrief\.collapseOnEsc\(\)/);
    assert.match(JS, /\/api\/kb\/brief\?meeting_id=/);
});

test('brief refresh reuses the status poll and never adds an interval', () => {
    assert.doesNotMatch(JS, /setInterval\s*\(/);
    assert.match(JS, /REFRESH_MS = 30 \* 60 \* 1000/);
    assert.match(HOST, /setInterval\(refreshStatus, 1000\)/);
});
