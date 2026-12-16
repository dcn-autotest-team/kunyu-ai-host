/**
 * 字幕文本引擎（host.html / index.html 共用）
 *
 * 字幕是“念出来的话”，不是 Markdown 文档：LLM 自由问答会返回标题、列表、
 * 分隔线、粗体标记、emoji，直接上屏会出现 "#"、"-"、"**" 和表情符号。
 * 这里统一转成纯文本，并按直播字幕习惯折成有限行（默认 2 行 × 24 字）。
 *
 * 文本处理不依赖 DOM；播放时钟只读传入的媒体元素。浏览器和 Node 共用。
 */
(function (root, factory) {
    if (typeof module === 'object' && module.exports) module.exports = factory();
    else root.KunyuCaption = factory();
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
    'use strict';

    // 行首/行尾禁则：这些标点不能出现在行首；开引号/括号不能留在行尾。
    var CLOSING = '，。！？；：、）》」』”’…—·';
    var OPENING = '（《「『“‘';
    var CJK_RE = /[\u2E80-\u9FFF\uF900-\uFAFF\uFE30-\uFE4F\uFF00-\uFF60\uFFE0-\uFFE6]/;
    var LATIN_RE = /[A-Za-z0-9]/;
    var WORD_RE = /[-_.%+/#@'’:&]/;

    // 去掉 Markdown/emoji/多余空白，只留下可朗读、可阅读的正文。
    function toPlain(text) {
        var s = String(text == null ? '' : text);
        s = s.replace(/[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]/g, '');
        // 图片/链接保留可见文本
        s = s.replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1');
        s = s.replace(/\[([^\]]+)\]\([^)]*\)/g, '$1');
        // 代码块整段丢弃（含未闭合的流式片段）；行内代码保留可见文本
        s = s.replace(/```[^\n]*\n?[\s\S]*?(?:\n```|$)/g, ' ');
        s = s.replace(/`([^`]+)`/g, '$1');
        s = s.replace(/~~([^~]+)~~/g, '$1');
        // 粗体/斜体标记
        s = s.replace(/\*\*([^*]+)\*\*/g, '$1');
        s = s.replace(/__([^_]+)__/g, '$1');
        s = s.replace(/\*/g, '');
        // 中文正文里的成对半角引号改成全角引号（字幕排版惯例）
        s = s.replace(/"([^"\n]{1,60})"/g, '“$1”');
        // 标题行保留文字并改为“标题：”，字幕里不能只剩裸标题
        s = s.replace(/(^|\n)[ \t]*#{1,6}[ \t]+([^\n]+)/g, function (m, lead, title) {
            title = title.replace(/[ \t]+$/, '');
            return lead + title + (/[，。！？；：、]$/.test(title) ? '' : '：');
        });
        // 标题 / 引用 / 列表 / 分隔线
        s = s.replace(/(^|\n)[ \t]*#{1,6}[ \t]*/g, '$1');
        s = s.replace(/(^|\n)[ \t]*>[ \t]*/g, '$1');
        s = s.replace(/(^|\n)[ \t]*(?:[-+•·][ \t]+|\d{1,3}(?:[.)][ \t]+|、[ \t]*))/g, '$1');
        s = s.replace(/(^|\n)[ \t]*(?:-{3,}|\*{3,}|_{3,})[ \t]*(?=\n|$)/g, '$1');
        // 逐字显示可能刚好停在列表/标题标记中间：行尾只剩标记也去掉
        s = s.replace(/(^|\n)[ \t]*(?:[-+*•·]|\d{1,3}[.)、]|#{1,6}|>)[ \t]*$/g, '$1');
        // 表格：分隔行丢弃，行首/行尾的 "|" 去掉，单元格之间用逗号
        s = s.replace(/(^|\n)[ \t]*\|[ \t]*(?:[-: ]+\|)+[ \t]*\n/g, '$1');
        s = s.replace(/(^|\n)[ \t]*\|/g, '$1');
        s = s.replace(/[ \t]*\|[ \t]*(?=\n|$)/g, '');
        s = s.replace(/[ \t]*\|[ \t]*/g, '，');
        // 流程图/ASCII 图：纯框线行丢弃，混合行去掉框线、保留节点文字。
        // 原文仍保留在 host_log/纪要里，这里只服务 lower-third 字幕。
        s = s.replace(/(^|\n)[ \t]*[\u2500-\u257F\u2580-\u259F\u2190-\u21FF\u25A0-\u25FF|+\-=_/\\<>^v•·]+[ \t]*(?=\n|$)/g, '$1');
        s = s.replace(/(^|\n)[ \t]*[\u2500-\u257F\u2580-\u259F\u2190-\u21FF\u25A0-\u25FF|]+[ \t]*/g, '$1');
        s = s.replace(/[ \t]*[\u2500-\u257F\u2580-\u259F\u2190-\u21FF\u25A0-\u25FF|]+[ \t]*(?=\n|$)/g, '');
        s = s.replace(/[\u2500-\u257F\u2580-\u259F\u2190-\u21FF\u25A0-\u25FF]/g, ' ');
        // 先把状态符号转成可读标签，不替主持人猜测后面的句子肯定或否定。
        s = s.replace(/[❌❎✖✗✘]\uFE0F?/gu, '叉号标记：')
             .replace(/[✅☑✔✓]\uFE0F?/gu, '勾号标记：');
        // 其余装饰性 emoji / 图形符号（含 ZWJ 组合、肤色、国旗、键帽）
        s = s.replace(/\p{Extended_Pictographic}\uFE0F?(?:\u200D\p{Extended_Pictographic}\uFE0F?)*/gu, '');
        s = s.replace(/\p{Emoji_Modifier}/gu, '');
        s = s.replace(/\p{Regional_Indicator}{2}/gu, '');
        s = s.replace(/[\uFE0F\u200D\u20E3]/g, '');
        // 空白归一：换行折成空格；中文整句换行改逗号，标点前后不留空格
        s = s.replace(/\r\n?/g, '\n');
        s = s.replace(/\u3000/g, ' ');
        s = s.replace(/[ \t]*\n[ \t]*/g, function (m, offset, full) {
            var before = full.slice(0, offset).replace(/[ \t]+$/, '');
            var after = full.slice(offset + m.length).replace(/^[ \t]+/, '');
            var prev = before.slice(-1);
            var next = after.slice(0, 1);
            if (!prev || !next) return '';
            if (/[，。！？；：、,.!?;:）】》]/.test(prev)) {
                return CJK_RE.test(next) ? '' : ' ';
            }
            if (CJK_RE.test(prev) && CJK_RE.test(next)) return '，';
            return ' ';
        });
        s = s.replace(/([\u3400-\u9fff])[ \t]+([\u3400-\u9fff])/g, '$1$2');
        s = s.replace(/([，。！？、；：])\s+([\u3400-\u9fff（《「『“‘])/g, '$1$2');
        s = s.replace(/[ \t]+([，。！？、；：”』）】》])/g, '$1');
        s = s.replace(/([（《「『“‘])[ \t]+/g, '$1');
        s = s.replace(/[ \t]{2,}/g, ' ');
        return s.trim();
    }

    // 把文本切成排版原子：中文逐字，英文/数字按词，标点单独。
    function atomize(s) {
        var atoms = [], i = 0, n = s.length;
        while (i < n) {
            var ch = s[i];
            if (ch === ' ') {
                while (i < n && s[i] === ' ') i++;
                atoms.push({ t: ' ', w: 0.35 });
                continue;
            }
            if (LATIN_RE.test(ch)) {
                var j = i + 1;
                while (j < n && (LATIN_RE.test(s[j]) || WORD_RE.test(s[j]))) j++;
                atoms.push({ t: s.slice(i, j), w: (j - i) * 0.56 });
                i = j;
                continue;
            }
            atoms.push({ t: ch, w: CJK_RE.test(ch) ? 1 : 0.7 });
            i++;
        }
        return atoms;
    }

    function charWidth(ch) {
        if (CJK_RE.test(ch)) return 1;
        if (ch === ' ') return 0.35;
        return 0.7;
    }

    function isClosing(atom) {
        return atom && atom.length === 1 && CLOSING.indexOf(atom) >= 0;
    }

    function tidyLines(lines) {
        var out = [], i, j;
        for (i = 0; i < lines.length; i++) {
            var line = lines[i];
            if (!line) continue;
            // 行首禁止标点：粘回上一行（换行时标点被拆开的情况）
            if (out.length && CLOSING.indexOf(line.charAt(0)) >= 0) {
                out[out.length - 1] += line;
                continue;
            }
            out.push(line);
        }
        // 行尾禁止开括号/开引号：挪到下一行开头
        for (j = 0; j < out.length - 1; j++) {
            var moved = '';
            while (out[j] && OPENING.indexOf(out[j].slice(-1)) >= 0) {
                moved = out[j].slice(-1) + moved;
                out[j] = out[j].slice(0, -1);
            }
            if (moved) out[j + 1] = moved + out[j + 1];
        }
        return out.map(function (line) { return line.trim(); }).filter(Boolean);
    }

    /**
     * 折行：优先在标点后断行，其次按宽度硬断；只保留最后 maxLines 行。
     * 返回 { text, lines, truncated }，text 用 \n 连接，可直接给 pre-line 渲染。
     */
    function wrap(text, maxUnits, maxLines) {
        var limit = Math.max(8, Number(maxUnits) || 24);
        var keep = Math.max(1, Number(maxLines) || 2);
        var plain = toPlain(text);
        var atoms = atomize(plain);
        var lines = [], cur = '', curW = 0;

        function flush() {
            var line = cur.trim();
            cur = '';
            curW = 0;
            if (line) lines.push(line);
        }

        for (var i = 0; i < atoms.length; i++) {
            var a = atoms[i];
            var closes = isClosing(a.t);
            if (curW + a.w > limit && cur && !closes) flush();
            cur += a.t;
            curW += a.w;
            // 标点后且已过半行：优先断行；连续标点（如“）。”）留在同一行
            if (closes && curW >= limit * 0.5) {
                var next = atoms[i + 1];
                if (next && !isClosing(next.t)) flush();
            }
        }
        flush();

        lines = tidyLines(lines);
        var truncated = false;
        if (lines.length > keep) {
            lines = lines.slice(-keep);
            truncated = true;
        }
        return {
            text: lines.join('\n'),
            lines: lines,
            truncated: truncated,
        };
    }

    // 判断一段文本是否以 Markdown 块级标记开头（标题/列表/引用/表格）。
    // 流式分段拼接后标记可能落在句中，需要用换行恢复成独立行再清洗。
    function startsBlock(text) {
        return /^[ \t]*(?:#{1,6}|[-*+•·][ \t]|\d{1,3}(?:[.)][ \t]+|、)|\||>)/.test(String(text == null ? '' : text));
    }

    var words = typeof Intl.Segmenter === 'function'
        ? new Intl.Segmenter('zh', {granularity: 'word'}) : null;
    var pause = /[，。！？；、,;!?\n]/u;

    function firstPhrase(text, units, lines) {
        var at = text.search(pause);
        var clause = at < 0 ? text : text.slice(0, at + 1);
        if (clause.length <= units || (clause.length <= 52 && !wrap(clause, units, lines).truncated
            && !wrap(clause, 24, 2).truncated)) return clause;
        // wrap 保留末尾；开口时应显示从头读得到的词，而不是整段的尾巴。
        if (!words) return '';
        var prefix = '';
        for (var entry of words.segment(clause)) {
            if (prefix.length + entry.segment.length > units) break;
            prefix += entry.segment;
        }
        return prefix.trimEnd();
    }

    function phraseEnd(text, shown, target) {
        for (var i = Math.min(text.length, target); i > shown; i--) {
            if (pause.test(text[i - 1])) return i;
        }
        return shown;
    }

    // 预先按词分成约 4 个字一组；标点可提前收尾，但长句不等标点。
    // 停止点使用原串偏移，切片不拆英文词、数字和代理对。
    function revealStops(text) {
        var parts = words ? Array.from(words.segment(text), function (entry) { return entry.segment; })
            : (text.match(/[A-Za-z0-9]+|[\s\S]/gu) || []);
        var stops = [], at = 0, start = 0, units = 0;
        parts.forEach(function (part, i) {
            at += part.length;
            units += Array.from(part.trim()).length;
            var next = parts[i + 1] || '';
            if (pause.test(part) || (units >= 4 && !/^[，。！？；、,;!?\n]/u.test(next))) {
                if (at > start) stops.push(at);
                start = at;
                units = 0;
            }
        });
        if (at > start) stops.push(at);
        return stops;
    }

    function revealThrough(stops, target, shown) {
        for (var i = 0; i < stops.length && stops[i] <= target; i++) {
            shown = Math.max(shown, stops[i]);
        }
        return shown;
    }

    // The programme can be upgraded while a legacy stage is still sending captions.
    // Normalize *only* its reserved speaker label. Never rewrite an utterance or a guest.
    var presenterName = '小泰';
    function isPresenter(value) {
        return value === presenterName || value === '鲲语'
            || value === 'host' || value === 'assistant' || value === 'tts';
    }
    function speakerName(value) {
        var name = String(value || '').trim();
        return !name || isPresenter(name) ? presenterName : name;
    }

    function isAudience(cue) {
        return !!cue && [cue.from, cue.source, cue.speaker].some(function (value) {
            return value === 'user' || value === 'guest' || value === '你' || value === '会场';
        });
    }

    // 只累加本段在同一媒体源上的播放进度。墙钟只能识别跳时，不能替音轨推进字幕。
    function playoutClock(media) {
        var source, position, sampledAt, played = 0;
        function elapsed() {
            var next = media && (media.srcObject || media.currentSrc);
            var pos = media && media.currentTime;
            var at = performance.now();
            var delta = pos - position;
            if (next && source === next && !media.paused && !media.seeking && media.readyState >= 2
                    && delta >= 0 && delta <= (at - sampledAt) / 1000 + 0.25) {
                played += delta;
            }
            source = next;
            position = pos;
            sampledAt = at;
            return played;
        }
        elapsed();
        return elapsed;
    }

    return {
        playoutClock: playoutClock,
        revealStops: revealStops,
        revealThrough: revealThrough,
        firstPhrase: firstPhrase,
        phraseEnd: phraseEnd,
        presenterName: presenterName,
        isPresenter: isPresenter,
        speakerName: speakerName,
        isAudience: isAudience,
        toPlain: toPlain,
        wrap: wrap,
        startsBlock: startsBlock,
        charWidth: charWidth,
    };
});
