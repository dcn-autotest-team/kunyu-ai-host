/**
 * 舞台资料侧栏（index.html 大屏 / host.html 全屏共用）
 *
 * 数字人只念 speech-first 改写后的口播摘要；表格、框图、代码这类
 * “读不出来”的原稿必须在大屏侧栏完整可见。本模块把宿主页传入的
 * display 原文交给本地打包的 markdown-it 解析，再把 token 转成
 * 语义化 DOM。纯函数部分可在 Node 测试中直接 require。
 *
 * 数据来源有两路（由页面负责）：
 *   1) /api/host/status 的 brain.host_log：主持听会链路，answer 条目
 *      的 text 是 speech_first_text() 保留的 display 原文；
 *   2) WebRTC DataChannel 的 _display_text：仅编导台“整段 echo”的原始
 *      文本（kind=manual / _display_full）。主持链路的 TTS 分段是念出来的
 *      句子，不是 display 原稿，不能进资料层。
 *
 * 安全边界：markdown-it 关闭原始 HTML 与自动链接；DOM 只用
 * createElement/textContent 构建；链接协议在写入 href 前再次校验；
 * 图片只显示 alt 文本，不发起网络加载。
 */
(function (root, factory) {
    if (typeof module === 'object' && module.exports) module.exports = factory();
    else root.KunyuStageSidebar = factory();
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
    'use strict';

    var MAX_TEXT = 8000;
    var MAX_BLOCKS = 24;
    var MAX_ROWS = 80;
    var MAX_LIST_ITEMS = 80;
    var MARKDOWN_IT_VERSION = '15.0.3';
    var MARKDOWN_IT_PATH = '../../vendor/markdown-it/15.0.3/markdown-it.umd.min.js';

    var BOX_RE = /[\u2500-\u257F\u2580-\u259F\u25A0-\u25FF\u2800-\u28FF]/;
    var ARROW_RE = /[→←↑↓↔↕▲▼◀▶]/g;
    var TABLE_SEP_RE = /^:?-+:?$/;
    var QUOTE_RE = /^[ \t]*>[ \t]?(.*)$/;

    function textOf(value) {
        return String(value == null ? '' : value);
    }

    // ─── markdown-it 加载与配置 ────────────────────────────────
    function loadMarkdownIt() {
        if (typeof markdownit === 'function') return markdownit;
        if (typeof globalThis !== 'undefined' && typeof globalThis.markdownit === 'function') {
            return globalThis.markdownit;
        }
        // Node 测试：与浏览器使用同一份 vendor 文件，避免测试/生产两套解析器。
        if (typeof module === 'object' && module.exports && typeof require === 'function') {
            try {
                return require(MARKDOWN_IT_PATH);
            } catch (e) { /* 部署缺文件时退化为纯文本侧栏 */ }
        }
        return null;
    }

    function safeUrl(value) {
        var url = textOf(value).trim();
        if (!url) return '';
        if (/^(?:https?:|mailto:)/i.test(url)) return url;
        if (/^\/(?![/\\])/.test(url)) return url;
        return '';
    }

    var md = null;
    try {
        var mdFactory = loadMarkdownIt();
        if (mdFactory) {
            md = mdFactory({
                html: false,        // 原始 HTML 按文字显示，绝不执行
                linkify: false,     // 不做自动链接，避免误识别和内网地址
                breaks: false,
                typographer: false,
            });
            // 显式链接也走同一套协议白名单；不安全的链接退化为纯文本。
            md.validateLink = function (url) { return !!safeUrl(url); };
        }
    } catch (e) { md = null; }

    // ─── 源文本规范化（中文 LLM 兼容 + 旧格式） ────────────────
    function normalizeText(value) {
        var src = textOf(value)
            .replace(/\r\n?/g, '\n')
            .replace(/\u200b/g, '');
        // 按 Unicode 码点截断：后端 6000 码点的资料可能含多字节 emoji，
        // 按 UTF-16 码元 slice 会丢正文或拆开代理对。
        var chars = Array.from(src);
        return chars.length > MAX_TEXT ? chars.slice(0, MAX_TEXT).join('') : src;
    }

    // 中文模型常见：全角表格竖线、•/· 列表、1、编号、#标题。
    // 只在行首/表格行上转换，避免改坏正文里的单个符号。
    function preprocessLine(line) {
        var out = line;
        if ((out.match(/\uFF5C/g) || []).length >= 2) out = out.replace(/\uFF5C/g, '|');
        out = out
            .replace(/^([ \t]*)\u2022([ \t]+)/, '$1-$2')
            .replace(/^([ \t]*)\u00b7([ \t]+)/, '$1-$2')
            .replace(/^([ \t]*)(\d{1,3})、([ \t]*)/, '$1$2. ')
            .replace(/^([ \t]{0,3}#{1,6})([\u3400-\u4dbf\u4e00-\u9fff])/, '$1 $2');
        return out;
    }

    function normalizedSource(value) {
        var src = normalizeText(value);
        var lines = src.split('\n');
        var fence = null;
        for (var i = 0; i < lines.length; i += 1) {
            var trimmed = lines[i].trim();
            var marker = /^(`{3,}|~{3,})/.exec(trimmed);
            if (fence) {
                if (marker && marker[1].charAt(0) === fence.charAt(0)
                        && marker[1].length >= fence.length) fence = null;
                continue; // 代码围栏内保持原样
            }
            if (marker) {
                fence = marker[1];
                continue;
            }
            lines[i] = preprocessLine(lines[i]);
        }
        return lines.join('\n');
    }

    // 一次解析同时服务“是否值得进侧栏”和“怎么渲染”，避免轮询重复解析。
    var _memoSrc = null;
    var _memo = null;
    function parseSource(value) {
        var src = normalizedSource(value);
        if (src === _memoSrc && _memo) return _memo;
        var tokens = [];
        if (md) {
            try { tokens = md.parse(src, {}); } catch (e) { tokens = []; }
        }
        _memoSrc = src;
        _memo = { src: src, lines: src.split('\n'), tokens: tokens };
        return _memo;
    }

    // ─── 旧格式判定（表格缺分隔行 / 框线图 / 多空格分栏） ───────
    function asciiPipes(value) {
        return textOf(value).replace(/\uFF5C/g, '|');
    }

    function pipeCount(line) {
        return (asciiPipes(line).match(/\|/g) || []).length;
    }

    function isRow(line) {
        var t = asciiPipes(line).trim();
        if (!t) return false;
        if (t.charAt(0) === '|' || t.charAt(t.length - 1) === '|') return true;
        return pipeCount(t) >= 1;
    }

    // 尊重 \| 转义；行首/行尾未转义的竖线不产生空单元格。
    function splitRow(line) {
        var t = asciiPipes(line).trim();
        var cells = [];
        var buf = '';
        var i = 0;
        for (i = 0; i < t.length; i += 1) {
            var ch = t.charAt(i);
            if (ch === '\\' && t.charAt(i + 1) === '|') {
                buf += '|';
                i += 1;
                continue;
            }
            if (ch === '|') {
                cells.push(buf);
                buf = '';
                continue;
            }
            buf += ch;
        }
        cells.push(buf);
        if (t.charAt(0) === '|' && cells.length) cells.shift();
        if (cells.length && t.charAt(t.length - 1) === '|'
                && t.charAt(t.length - 2) !== '\\' && !cells[cells.length - 1].trim()) {
            cells.pop();
        }
        return cells.map(function (cell) { return cell.trim(); });
    }

    function isSeparatorRow(line) {
        var cells = splitRow(line).map(function (cell) {
            return cell.replace(/\s+/g, '');
        });
        if (!cells.length) return false;
        return cells.every(function (cell) { return TABLE_SEP_RE.test(cell); });
    }

    function looksNumeric(cell) {
        var t = textOf(cell).replace(/[¥￥$€£%％,，\s]/g, '');
        return !!t && /^[-+]?(\d+(?:\.\d+)?|\.\d+)(?:ms|s|秒|分钟|小时|天|万|亿|k|K|M|G|次|人|台|项|条|%)?$/.test(t);
    }

    function alignOf(separatorCells, rows, index) {
        var sep = separatorCells[index] || '';
        var stripped = sep.replace(/\s+/g, '');
        if (stripped.charAt(0) === ':' && stripped.charAt(stripped.length - 1) === ':') return 'center';
        if (stripped.charAt(stripped.length - 1) === ':') return 'right';
        if (stripped.charAt(0) === ':') return 'left';
        var cells = rows.map(function (row) { return row[index] || ''; });
        if (cells.length && cells.every(looksNumeric)) return 'right';
        return 'left';
    }

    function isDiagramLine(line) {
        if (!line || !line.trim()) return false;
        if (BOX_RE.test(line)) return true;
        var arrows = (line.match(ARROW_RE) || []).length;
        if (arrows >= 2) return true;
        // 少量 ASCII 图（+--+ / | | / +--+）也走等宽块，避免逐字拆散。
        var art = (line.match(/[+\-=|\/\\<>^]/g) || []).length;
        return art >= 6 && line.trim().length >= 8;
    }

    function isColumnLine(line) {
        var raw = textOf(line);
        if (!raw.trim()) return false;
        if (raw.split('\t').length >= 3) return true;
        return (raw.match(/[^\s]\s{2,}[^\s]/g) || []).length >= 2;
    }

    function legacyTableStart(lines, index) {
        var line = lines[index];
        var next = lines[index + 1];
        if (next === undefined) return false;
        return isRow(line) && isRow(next) && pipeCount(line) >= 2 && pipeCount(next) >= 2;
    }

    function hasColumnRun(lines, index) {
        return isColumnLine(lines[index]) && index + 1 < lines.length
            && isColumnLine(lines[index + 1]);
    }

    function hasLegacyStructure(lines) {
        for (var i = 0; i < lines.length; i += 1) {
            if (legacyTableStart(lines, i)) return true;
            if (isDiagramLine(lines[i])) return true;
            if (hasColumnRun(lines, i)) return true;
        }
        return false;
    }

    // ─── token 文本投影 ───────────────────────────────────────
    function plainFromTokens(tokens) {
        var out = '';
        (tokens || []).forEach(function (token) {
            if (!token) return;
            if (token.type === 'text' || token.type === 'code_inline'
                    || token.type === 'html_inline') {
                out += textOf(token.content);
            } else if (token.type === 'image') {
                out += textOf(token.content);
            } else if (token.type === 'softbreak' || token.type === 'hardbreak') {
                out += ' ';
            }
        });
        return out.trim();
    }

    function tokensForInline(text) {
        if (!md) return [];
        try {
            var tokens = md.parseInline(textOf(text), {});
            return tokens.length && tokens[0].children ? tokens[0].children : [];
        } catch (e) { return []; }
    }

    function blockPlainText(block) {
        if (!block) return '';
        if (block.type === 'table') {
            return (block.header || []).concat(block.rows || []).map(function (row) {
                return Array.isArray(row) ? row.join(' ') : '';
            }).join(' ');
        }
        if (block.type === 'list') {
            return (block.items || []).map(function (item) { return item.text || ''; }).join(' ');
        }
        if (block.type === 'quote') {
            return (block.blocks || []).map(blockPlainText).join(' ');
        }
        return textOf(block.text);
    }

    // ─── 旧格式 → 块描述 ──────────────────────────────────────
    function cellOf(rawText) {
        var raw = textOf(rawText);
        var tokens = tokensForInline(raw);
        return { text: plainFromTokens(tokens) || raw, tokens: tokens };
    }

    function legacyTable(rowLines) {
        var rowsRaw = rowLines.map(splitRow);
        var sepIndex = -1;
        for (var s = 0; s < rowsRaw.length; s += 1) {
            if (isSeparatorRow(rowLines[s])) { sepIndex = s; break; }
        }
        var sepCells = sepIndex >= 0 ? rowsRaw[sepIndex] : [];
        var dataRows = rowsRaw.filter(function (_, idx) { return idx !== sepIndex; });
        var headerCells = (dataRows.shift() || []).map(cellOf);
        var bodyCells = dataRows.slice(0, MAX_ROWS).map(function (row) {
            return row.map(cellOf);
        });
        var align = [];
        var plainRows = bodyCells.map(function (row) {
            return row.map(function (cell) { return cell.text; });
        });
        for (var i = 0; i < headerCells.length; i += 1) {
            align.push(alignOf(sepCells, plainRows, i));
        }
        return {
            type: 'table',
            header: headerCells.map(function (cell) { return cell.text; }),
            rows: bodyCells.map(function (row) {
                return row.map(function (cell) { return cell.text; });
            }),
            headerInline: headerCells.map(function (cell) { return cell.tokens; }),
            rowsInline: bodyCells.map(function (row) {
                return row.map(function (cell) { return cell.tokens; });
            }),
            align: align,
        };
    }

    // 段落里可能混有“旧表格 / 框线图 / 分栏文本”；按行拆回独立块。
    function addParagraphBlocks(blocks, lines, inlineToken) {
        var rawLines = Array.isArray(lines) && lines.length
            ? lines : (inlineToken && inlineToken.content
                ? [inlineToken.content] : []);
        if (!rawLines.length) return;

        var special = hasLegacyStructure(rawLines);
        if (!special) {
            blocks.push({
                type: 'p',
                text: rawLines.join('\n'),
                inline: (inlineToken && inlineToken.children) || tokensForInline(rawLines.join('\n')),
            });
            return;
        }

        var prose = [];
        var i = 0;
        function flushProse() {
            var text = prose.join('\n').trim();
            prose = [];
            if (!text) return;
            blocks.push({ type: 'p', text: text, inline: tokensForInline(text) });
        }

        while (i < rawLines.length) {
            if (!rawLines[i].trim()) { flushProse(); i += 1; continue; }

            if (legacyTableStart(rawLines, i)) {
                flushProse();
                var tableLines = [];
                while (i < rawLines.length && isRow(rawLines[i])
                        && pipeCount(rawLines[i]) >= 2) {
                    tableLines.push(rawLines[i]);
                    i += 1;
                }
                if (tableLines.length >= 2) blocks.push(legacyTable(tableLines));
                continue;
            }

            if (isDiagramLine(rawLines[i])) {
                flushProse();
                var diagram = [];
                while (i < rawLines.length && isDiagramLine(rawLines[i])) {
                    diagram.push(rawLines[i]);
                    i += 1;
                }
                blocks.push({ type: 'pre', lang: 'diagram', text: diagram.join('\n') });
                continue;
            }

            if (hasColumnRun(rawLines, i)) {
                flushProse();
                var columns = [];
                while (i < rawLines.length && isColumnLine(rawLines[i])) {
                    columns.push(rawLines[i]);
                    i += 1;
                }
                blocks.push({ type: 'pre', lang: 'columns', text: columns.join('\n') });
                continue;
            }

            prose.push(rawLines[i]);
            i += 1;
        }
        flushProse();
    }

    // ─── markdown-it token → 块描述 ────────────────────────────
    function attrOf(token, name) {
        return token && typeof token.attrGet === 'function' ? token.attrGet(name) : null;
    }

    function convertTable(tokens, start, srcLines) {
        var header = [];
        var rows = [];
        var headerInline = [];
        var rowsInline = [];
        var inHead = false;
        var rowCells = null;
        var rowTokens = null;
        var rowHasPipe = false;
        var extras = [];
        var j = start + 1;

        while (j < tokens.length && tokens[j].type !== 'table_close') {
            var token = tokens[j];
            if (token.type === 'thead_open') inHead = true;
            else if (token.type === 'thead_close') inHead = false;
            else if (token.type === 'tr_open') {
                rowCells = [];
                rowTokens = [];
                rowHasPipe = !!(token.map && srcLines
                    && pipeCount(srcLines[token.map[0]]) > 0);
            }
            else if (token.type === 'th_open' || token.type === 'td_open') {
                var inline = tokens[j + 1];
                var children = (inline && inline.type === 'inline')
                    ? (inline.children || []) : [];
                if (!rowCells) { rowCells = []; rowTokens = []; }
                rowCells.push(plainFromTokens(children));
                rowTokens.push(children);
                j += 2;
                continue;
            } else if (token.type === 'tr_close') {
                if (inHead && !header.length) {
                    header = rowCells || [];
                    headerInline = rowTokens || [];
                } else if (rowCells && rowHasPipe) {
                    rows.push(rowCells);
                    rowsInline.push(rowTokens);
                } else if (rowCells && rowCells.some(function (cell) { return cell.trim(); })) {
                    // GFM 允许无竖线的行继续算表格行；旧行为是正文，
                    // 否则“表格后紧跟一句话”会被吞进单元格。
                    extras.push({ cells: rowCells, tokens: rowTokens });
                }
            }
            j += 1;
        }

        if (!header.length && rows.length) {
            header = rows.shift();
            headerInline = rowsInline.shift();
        }

        var map = tokens[start].map;
        var sepCells = [];
        if (map && srcLines) {
            var sepLine = srcLines[map[0] + 1];
            if (sepLine !== undefined && isSeparatorRow(sepLine)) sepCells = splitRow(sepLine);
        }
        var plainRows = rows.slice(0, MAX_ROWS).map(function (row) { return row.slice(); });
        var align = [];
        for (var c = 0; c < header.length; c += 1) {
            align.push(alignOf(sepCells, plainRows, c));
        }

        return {
            block: {
                type: 'table',
                header: header,
                rows: plainRows,
                headerInline: headerInline,
                rowsInline: rowsInline.slice(0, MAX_ROWS),
                align: align,
            },
            extras: extras.map(function (row) {
                return {
                    type: 'p',
                    text: (row.cells || []).filter(function (cell) {
                        return cell.trim();
                    }).join('\n'),
                    inline: (row.tokens || []).length ? row.tokens[0] : [],
                };
            }),
            next: j + 1,
        };
    }

    function collectListItems(tokens, i, level, ordered, start, items, srcLines) {
        var closeType = ordered ? 'ordered_list_close' : 'bullet_list_close';
        var ordinal = start;
        while (i < tokens.length && tokens[i].type !== closeType) {
            var token = tokens[i];
            if (token.type !== 'list_item_open') { i += 1; continue; }

            var itemMap = token.map;
            var itemIndent = 0;
            if (itemMap && srcLines) {
                var indentMatch = /^[ \t]*/.exec(srcLines[itemMap[0]] || '');
                itemIndent = indentMatch
                    ? indentMatch[0].replace(/\t/g, '    ').length : 0;
            }
            var item = {
                level: level,
                ordered: ordered,
                start: start,
                ordinal: ordinal,
                indent: itemIndent,
                text: '',
                inline: [],
            };
            ordinal += 1;
            if (items.length < MAX_LIST_ITEMS) items.push(item);
            i += 1;

            while (i < tokens.length && tokens[i].type !== 'list_item_close') {
                var child = tokens[i];
                if (child.type === 'paragraph_open') {
                    var inline = tokens[i + 1];
                    if (inline && inline.type === 'inline') {
                        if (item.text) {
                            item.text += '\n';
                            item.inline.push({ type: 'text', content: '\n' });
                        }
                        item.text += inline.content;
                        item.inline = item.inline.concat(inline.children || []);
                    }
                    i += 3;
                    continue;
                }
                if (child.type === 'bullet_list_open' || child.type === 'ordered_list_open') {
                    var subOrdered = child.type === 'ordered_list_open';
                    var subStart = parseInt(attrOf(child, 'start') || '1', 10) || 1;
                    i = collectListItems(tokens, i + 1, level + 1, subOrdered, subStart, items, srcLines);
                    continue;
                }
                if (child.type === 'fence' || child.type === 'code_block') {
                    if (item.text) item.text += '\n';
                    item.text += child.content;
                    i += 1;
                    continue;
                }
                i += 1;
            }
            i += 1; // list_item_close
        }
        return i + 1;
    }

    function convertList(tokens, start, srcLines) {
        var ordered = tokens[start].type === 'ordered_list_open';
        var listStart = parseInt(attrOf(tokens[start], 'start') || '1', 10) || 1;
        var items = [];
        var next = collectListItems(tokens, start + 1, 0, ordered, listStart, items, srcLines);
        return {
            block: { type: 'list', ordered: ordered, start: listStart, items: items },
            next: next,
        };
    }

    function convertBlockquote(tokens, start, srcLines) {
        var depth = 0;
        var j = start;
        while (j < tokens.length) {
            if (tokens[j].type === 'blockquote_open') depth += 1;
            else if (tokens[j].type === 'blockquote_close') {
                depth -= 1;
                if (!depth) break;
            }
            j += 1;
        }
        var inner = tokens.slice(start + 1, j);
        var strippedLines = srcLines.map(function (line) {
            var match = QUOTE_RE.exec(line);
            return match ? match[1] : line;
        });
        var blocks = convertTokens(inner, strippedLines);
        return {
            block: {
                type: 'quote',
                blocks: blocks,
                text: blocks.map(blockPlainText).join('\n').trim(),
            },
            next: j + 1,
        };
    }

    function convertTokens(tokens, srcLines) {
        var blocks = [];
        var i = 0;
        while (i < tokens.length && blocks.length < MAX_BLOCKS) {
            var token = tokens[i];
            if (token.type === 'heading_open') {
                var headingInline = tokens[i + 1];
                blocks.push({
                    type: 'h',
                    level: parseInt(textOf(token.tag).replace(/[^\d]/g, ''), 10) || 2,
                    text: headingInline ? textOf(headingInline.content) : '',
                    inline: headingInline ? (headingInline.children || []) : [],
                });
                i += 3;
                continue;
            }
            if (token.type === 'paragraph_open') {
                var inline = tokens[i + 1];
                var map = token.map || (inline && inline.map);
                var lines = map && srcLines ? srcLines.slice(map[0], map[1]) : [];
                addParagraphBlocks(blocks, lines, inline);
                i += 3;
                continue;
            }
            if (token.type === 'fence' || token.type === 'code_block') {
                blocks.push({
                    type: 'pre',
                    lang: textOf(token.info).trim(),
                    text: textOf(token.content).replace(/\n$/, ''),
                });
                i += 1;
                continue;
            }
            if (token.type === 'hr') {
                blocks.push({ type: 'hr' });
                i += 1;
                continue;
            }
            if (token.type === 'table_open') {
                var table = convertTable(tokens, i, srcLines);
                blocks.push(table.block);
                (table.extras || []).forEach(function (extra) { blocks.push(extra); });
                i = table.next;
                continue;
            }
            if (token.type === 'bullet_list_open' || token.type === 'ordered_list_open') {
                var list = convertList(tokens, i, srcLines);
                var startMap = token.map;
                var indentMatch = startMap && srcLines
                    ? /^[ \t]*/.exec(srcLines[startMap[0]]) : null;
                var indent = indentMatch
                    ? indentMatch[0].replace(/\t/g, '    ').length : 0;
                var prev = blocks.length ? blocks[blocks.length - 1] : null;
                if (prev && prev.type === 'list' && startMap
                        && prev.mapEnd === startMap[0]
                        && indent > (prev.indent || 0)) {
                    // markdown-it 对“2 空格缩进”的 ordered 子项会另起一个
                    // 顶层列表；把缩进的前导项并回上一项，未缩进的剩余项
                    //（比如空行后的新列表）仍然保持为独立块。
                    var nested = [];
                    var rest = [];
                    list.block.items.forEach(function (item) {
                        if (!rest.length && (Number(item.indent) || 0) > (prev.indent || 0)) {
                            nested.push(item);
                        } else {
                            rest.push(item);
                        }
                    });
                    if (nested.length) {
                        var base = 0;
                        prev.items.forEach(function (item) {
                            base = Math.max(base, Number(item.level) || 0);
                        });
                        base += 1;
                        nested.forEach(function (item) {
                            item.level = Math.min(3, (Number(item.level) || 0) + base);
                        });
                        prev.items = prev.items.concat(nested);
                        prev.mapEnd = token.map ? token.map[1] : prev.mapEnd;
                    }
                    if (rest.length) {
                        list.block.items = rest;
                        list.block.indent = indent;
                        list.block.mapStart = startMap ? startMap[0] : null;
                        list.block.mapEnd = token.map ? token.map[1] : null;
                        blocks.push(list.block);
                    }
                    i = list.next;
                    continue;
                }
                list.block.indent = indent;
                list.block.mapStart = startMap ? startMap[0] : null;
                list.block.mapEnd = token.map ? token.map[1] : null;
                blocks.push(list.block);
                i = list.next;
                continue;
            }
            if (token.type === 'blockquote_open') {
                var quote = convertBlockquote(tokens, i, srcLines);
                blocks.push(quote.block);
                i = quote.next;
                continue;
            }
            i += 1;
        }
        return blocks;
    }

    // ─── 公开的解析 API ───────────────────────────────────────
    function parseBlocks(value) {
        var parsed = parseSource(value);
        if (!parsed.src.trim()) return [];
        if (!md) {
            return [{ type: 'p', text: parsed.src, inline: [] }];
        }
        return convertTokens(parsed.tokens, parsed.lines).slice(0, MAX_BLOCKS);
    }

    function parseInline(value) {
        return tokensForInline(value);
    }

    /**
     * True = 值得放进侧栏的 Markdown 原文。
     * 与 host/speech_first.py 的判定方向一致：表格、框图、代码，以及
     * 标题/列表/引用这类需要排版才能读懂的块级结构。只有行内粗体、
     * 链接的普通短句不会占屏。
     */
    function isStructured(value) {
        var parsed = parseSource(value);
        if (!parsed.src.trim()) return false;
        if (hasLegacyStructure(parsed.lines)) return true;
        var tokens = parsed.tokens;
        var headings = 0;
        var listItems = 0;
        var quotes = 0;
        for (var i = 0; i < tokens.length; i += 1) {
            var type = tokens[i].type;
            // 表格/代码/框图这类“念不出来”的内容立即上屏。
            if (type === 'table_open' || type === 'fence' || type === 'code_block') {
                return true;
            }
            if (type === 'heading_open') headings += 1;
            else if (type === 'list_item_open') listItems += 1;
            else if (type === 'blockquote_open') quotes += 1;
        }
        // 纯 Markdown 文档的上屏门槛：没有标题的 bullet 列表是能念出来的
        // 口播，不是屏幕资料；带标题的文档至少要有两段结构才值得占屏。
        if (headings >= 2) return true;
        if (headings >= 1 && listItems >= 2) return true;
        if (headings >= 1 && quotes >= 1 && listItems >= 1) return true;
        return false;
    }

    function pickItem(item) {
        var text = textOf(item.text);
        var kind = textOf(item.kind);
        return {
            entry: item,
            text: text,
            sig: kind + '|' + textOf(item.t) + '|' + text,
            structured: isStructured(text),
        };
    }

    /**
     * 从 host_log 取当前应显示的原文。
     *
     * answer 决定“是否收起上一张表”（新 answer 若是纯文本就隐藏旧表）；
     * manual 只有在自己是结构化内容（操作者手动播报表格）且比最新 answer
     * 更新时才抢占，避免普通口播把仍有效的答疑表格关掉。
     */
    function pickLatestAnswer(hostLog) {
        var log = Array.isArray(hostLog) ? hostLog : [];
        var latestAnswer = null;
        var latestManual = null;
        for (var i = log.length - 1; i >= 0 && (!latestAnswer || !latestManual); i -= 1) {
            var item = log[i];
            if (!item || typeof item !== 'object') continue;
            var kind = textOf(item.kind);
            if (kind === 'answer' && !latestAnswer && textOf(item.text)) latestAnswer = item;
            else if (kind === 'manual' && !latestManual && textOf(item.text)) latestManual = item;
        }
        if (latestManual) {
            var manual = pickItem(latestManual);
            var answerTime = latestAnswer ? Number(latestAnswer.t) || 0 : -1;
            var manualTime = Number(latestManual.t) || 0;
            if (manual.structured && (answerTime < 0 || manualTime >= answerTime)) return manual;
        }
        return latestAnswer ? pickItem(latestAnswer) : null;
    }

    function kindLabel(blocks) {
        var list = Array.isArray(blocks) ? blocks : [];
        for (var i = 0; i < list.length; i += 1) {
            if (list[i] && list[i].type === 'table') return '表格';
        }
        for (var j = 0; j < list.length; j += 1) {
            if (list[j] && list[j].type === 'pre') {
                var lang = textOf(list[j].lang);
                if (/mermaid|plantuml|graphviz/i.test(lang)) return '图表';
                if (/diagram|columns/i.test(lang)) return '图表';
                return '代码';
            }
        }
        return '资料';
    }

    // ─── 行内 token → DOM（白名单，不执行 HTML） ───────────────
    function sidebarEl(tag, className, text) {
        var node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined && text !== null) node.textContent = String(text);
        return node;
    }

    function renderInlineTokens(parent, tokens) {
        var stack = [parent];
        (tokens || []).forEach(function (token) {
            if (!token) return;
            var top = stack[stack.length - 1];
            switch (token.type) {
                case 'text':
                    top.appendChild(document.createTextNode(textOf(token.content)));
                    break;
                case 'softbreak':
                    top.appendChild(document.createTextNode('\n'));
                    break;
                case 'hardbreak':
                    top.appendChild(document.createElement('br'));
                    break;
                case 'code_inline':
                    top.appendChild(sidebarEl('code', 'ss-code', textOf(token.content)));
                    break;
                case 'html_inline':
                    top.appendChild(document.createTextNode(textOf(token.content)));
                    break;
                case 'image':
                    // 只显示 alt；不创建 <img>，避免侧栏触发外部请求。
                    top.appendChild(document.createTextNode(textOf(token.content)));
                    break;
                case 'strong_open':
                    var strong = document.createElement('strong');
                    top.appendChild(strong);
                    stack.push(strong);
                    break;
                case 'em_open':
                    var em = document.createElement('em');
                    top.appendChild(em);
                    stack.push(em);
                    break;
                case 'del_open':
                case 's_open':
                    var del = sidebarEl('del', 'ss-del');
                    top.appendChild(del);
                    stack.push(del);
                    break;
                case 'link_open':
                    var href = safeUrl(attrOf(token, 'href'));
                    if (href) {
                        var link = sidebarEl('a', 'ss-link');
                        link.href = href;
                        link.target = '_blank';
                        link.rel = 'noopener noreferrer';
                        top.appendChild(link);
                        stack.push(link);
                    } else {
                        stack.push(top);
                    }
                    break;
                case 'strong_close':
                case 'em_close':
                case 'del_close':
                case 's_close':
                case 'link_close':
                    if (stack.length > 1) stack.pop();
                    break;
                default:
                    if (token.content) top.appendChild(document.createTextNode(textOf(token.content)));
            }
        });
        return parent;
    }

    function renderCell(node, text, tokens) {
        if (tokens && tokens.length) renderInlineTokens(node, tokens);
        else node.textContent = textOf(text);
        return node;
    }

    function alignClass(align) {
        if (align === 'right') return 'is-num';
        if (align === 'center') return 'is-center';
        return '';
    }

    function itemOrdinal(item, fallback) {
        var n = Number(item && item.ordinal);
        if (!isFinite(n) || n <= 0) n = Number(item && item.start);
        if (!isFinite(n) || n <= 0) n = Number(fallback);
        return isFinite(n) && n > 0 ? n : 1;
    }

    function renderList(block) {
        var items = block.items || [];
        var rootSeed = items[0];
        for (var s = 0; s < items.length; s += 1) {
            if ((Number(items[s].level) || 0) === 0) { rootSeed = items[s]; break; }
        }
        var rootTag = (rootSeed && rootSeed.ordered) ? 'ol' : 'ul';
        var root = sidebarEl(rootTag, 'ss-list ss-' + rootTag);
        var stack = [{ level: 0, node: root, started: false }];
        items.forEach(function (item) {
            var level = Math.max(0, Math.min(3, Number(item.level) || 0));
            while (stack.length > 1 && level < stack[stack.length - 1].level) stack.pop();
            var top = stack[stack.length - 1];
            while (top.level < level) {
                var parentLi = top.node.lastElementChild;
                var holder;
                if (parentLi && parentLi.tagName === 'LI') {
                    holder = parentLi;
                } else {
                    // 分页从嵌套子项开头时没有上一页的父 li；用无编号容器占位，
                    // 保留子列表缩进，同时不占用父 <ol> 的序号。
                    holder = document.createElement('div');
                    holder.className = 'ss-continuation';
                    top.node.appendChild(holder);
                }
                var tag = item.ordered ? 'ol' : 'ul';
                var sub = sidebarEl(tag, 'ss-list ss-' + tag);
                holder.appendChild(sub);
                top = { level: top.level + 1, node: sub, started: false };
                stack.push(top);
            }
            if (top.node.tagName === 'OL' && !top.started) {
                var startNumber = itemOrdinal(item, block.start || 1);
                if (startNumber !== 1) top.node.start = String(startNumber);
            }
            top.started = true;
            var li = sidebarEl('li', 'ss-li');
            if (item.inline && item.inline.length) renderInlineTokens(li, item.inline);
            else li.textContent = textOf(item.text);
            top.node.appendChild(li);
        });
        return root;
    }

    function renderBlocksInto(parent, blocks) {
        (blocks || []).forEach(function (block) {
            var node = renderBlock(block);
            if (node) parent.appendChild(node);
        });
        return parent;
    }

    function renderBlock(block) {
        if (!block) return null;

        if (block.type === 'table') {
            var wrap = sidebarEl('div', 'ss-table-wrap');
            var table = sidebarEl('table', 'ss-table');
            var thead = sidebarEl('thead');
            var headRow = sidebarEl('tr');
            (block.header || []).forEach(function (cell, idx) {
                var th = sidebarEl('th', alignClass((block.align || [])[idx]));
                th.scope = 'col';
                renderCell(th, cell, (block.headerInline || [])[idx]);
                headRow.appendChild(th);
            });
            thead.appendChild(headRow);
            table.appendChild(thead);
            var tbody = sidebarEl('tbody');
            (block.rows || []).forEach(function (row, rowIdx) {
                var tr = sidebarEl('tr');
                (row || []).forEach(function (cell, idx) {
                    var td = sidebarEl('td', alignClass((block.align || [])[idx]));
                    renderCell(td, cell, ((block.rowsInline || [])[rowIdx] || [])[idx]);
                    tr.appendChild(td);
                });
                tbody.appendChild(tr);
            });
            table.appendChild(tbody);
            wrap.appendChild(table);
            return wrap;
        }

        if (block.type === 'pre') return sidebarEl('pre', 'ss-pre', block.text);

        if (block.type === 'h') {
            var level = Math.max(1, Math.min(6, Number(block.level) || 2));
            var heading = document.createElement('h' + level);
            heading.className = 'ss-h ss-h' + level;
            if (block.inline && block.inline.length) renderInlineTokens(heading, block.inline);
            else heading.textContent = textOf(block.text);
            return heading;
        }

        if (block.type === 'quote') {
            var quote = sidebarEl('blockquote', 'ss-quote');
            if (block.blocks && block.blocks.length) renderBlocksInto(quote, block.blocks);
            else quote.textContent = textOf(block.text);
            return quote;
        }

        if (block.type === 'list') return renderList(block);

        if (block.type === 'hr') return sidebarEl('hr', 'ss-hr');

        var paragraph = sidebarEl('p', 'ss-p');
        if (block.inline && block.inline.length) renderInlineTokens(paragraph, block.inline);
        else paragraph.textContent = textOf(block.text);
        return paragraph;
    }

    // 资料切换时逐块淡入/上移（最多 10 块，40ms 递进），避免整块内容瞬间替换。
    // 块级内容在前、表格在后时仍然是“先看到标题、再看到表格行”的阅读顺序。
    // 尊重减少动态偏好；动画失败也不影响内容。
    function animateContentIn(node) {
        if (!node || typeof node.animate !== 'function') return;
        if (window.matchMedia
                && window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
        var kids = Array.prototype.slice.call(node.children, 0, 10);
        if (!kids.length) {
            try {
                node.animate([
                    {opacity: .32, transform: 'translateY(6px)'},
                    {opacity: 1, transform: 'none'},
                ], {duration: 260, easing: 'cubic-bezier(.22,.61,.36,1)'});
            } catch (e) { /* 动画失败不影响内容 */ }
            return;
        }
        kids.forEach(function (kid, i) {
            try {
                kid.animate([
                    {opacity: .18, transform: 'translateY(10px)'},
                    {opacity: 1, transform: 'none'},
                ], {
                    duration: 320,
                    delay: Math.min(i * 40, 300),
                    easing: 'cubic-bezier(.22,.61,.36,1)',
                    fill: 'backwards',
                });
            } catch (e) { /* 动画失败不影响内容 */ }
        });
    }

    // 新资料上屏时给头部底线打一道红光（CSS 里 is-updating 负责），
    // 让观众/编导知道“这块内容是刚刚换上去的”；连点/连续事件只保留最后一拍。
    function flashUpdate(root) {
        if (!root || !root.classList) return;
        root.classList.remove('is-updating');
        if (root._ssUpdateTimer) {
            clearTimeout(root._ssUpdateTimer);
            root._ssUpdateTimer = null;
        }
        void root.offsetWidth;
        root.classList.add('is-updating');
        root._ssUpdateTimer = setTimeout(function () {
            root.classList.remove('is-updating');
            root._ssUpdateTimer = null;
        }, 820);
    }

    /**
     * 把块描述切成“一屏能读完”的页：表格按行拆、列表按项拆，表头每页重复。
     * 编导台与舞台页共用同一份规则，页码才会一致；默认 6 行 / 4 块。
     */
    function paginateBlocks(blocks, options) {
        var opts = options || {};
        var maxRows = Math.max(1, Number(opts.maxRows) || 6);
        var maxBlocks = Math.max(1, Number(opts.maxBlocks) || 4);
        var maxListItems = Math.max(1, Number(opts.maxListItems) || 6);
        var pages = [];
        var current = [];
        var rows = 0;
        var count = 0;

        function flush() {
            if (current.length) {
                pages.push(current);
                current = [];
                rows = 0;
                count = 0;
            }
        }

        function pushBlock(block, blockRows) {
            blockRows = Math.max(1, Number(blockRows) || 1);
            if (current.length
                    && (count >= maxBlocks || rows + blockRows > maxRows)) {
                flush();
            }
            current.push(block);
            rows += blockRows;
            count += 1;
            if (rows >= maxRows || count >= maxBlocks) flush();
        }

        function blockRowWeight(block) {
            if (!block) return 1;
            if (block.type === 'table') return Math.max(1, (block.rows || []).length);
            if (block.type === 'list') return Math.max(1, (block.items || []).length);
            if (block.type === 'quote' && block.blocks && block.blocks.length) {
                var total = 0;
                block.blocks.forEach(function (child) { total += blockRowWeight(child); });
                return Math.max(1, total);
            }
            return 1;
        }

        function listChunkStart(chunk, block) {
            if (!chunk || !chunk.length) return block.start || 1;
            var firstRoot = null;
            for (var j = 0; j < chunk.length; j += 1) {
                if ((Number(chunk[j].level) || 0) === 0) { firstRoot = chunk[j]; break; }
            }
            if (block.ordered && firstRoot) return itemOrdinal(firstRoot, block.start || 1);
            if (chunk[0].ordered) return itemOrdinal(chunk[0], block.start || 1);
            return block.start || 1;
        }

        (blocks || []).forEach(function (block) {
            if (!block) return;
            if (block.type === 'table') {
                var rowsData = block.rows || [];
                var header = block.header || [];
                var headerInline = block.headerInline || [];
                var rowsInline = block.rowsInline || [];
                if (!rowsData.length) {
                    pushBlock(block, 1);
                    return;
                }
                var start = 0;
                while (start < rowsData.length) {
                    if (current.length && (count >= maxBlocks || rows >= maxRows)) {
                        flush();
                    }
                    var remaining = (current.length ? maxRows - rows : maxRows);
                    if (remaining <= 0) { flush(); continue; }
                    var take = Math.min(remaining, rowsData.length - start);
                    var pageRows = rowsData.slice(start, start + take);
                    var pageInline = rowsInline.slice(start, start + take);
                    current.push({
                        type: 'table',
                        header: header,
                        rows: pageRows,
                        headerInline: headerInline,
                        rowsInline: pageInline,
                        align: block.align || [],
                    });
                    rows += take;
                    count += 1;
                    start += take;
                    if (rows >= maxRows || count >= maxBlocks) flush();
                }
                return;
            }
            if (block.type === 'list') {
                var items = block.items || [];
                var itemStart = 0;
                if (!items.length) {
                    pushBlock(block, 1);
                    return;
                }
                while (itemStart < items.length) {
                    if (current.length && (count >= maxBlocks || rows >= maxRows)) {
                        flush();
                    }
                    var rowRoom = (current.length ? maxRows - rows : maxRows);
                    if (rowRoom <= 0) { flush(); continue; }
                    var takeItems = Math.min(maxListItems, items.length - itemStart,
                                             rowRoom);
                    if (takeItems <= 0) takeItems = Math.min(maxListItems,
                                                             items.length - itemStart);
                    var chunk = items.slice(itemStart, itemStart + takeItems);
                    current.push({
                        type: 'list',
                        ordered: block.ordered,
                        start: listChunkStart(chunk, block),
                        items: chunk,
                    });
                    rows += chunk.length;
                    count += 1;
                    itemStart += takeItems;
                    if (rows >= maxRows || count >= maxBlocks) flush();
                }
                return;
            }
            if (block.type === 'quote' && block.blocks && block.blocks.length) {
                // 引用里如果还嵌着表格，递归分页后按顺序排放。
                var nested = paginateBlocks(block.blocks, opts);
                nested.forEach(function (page) {
                    var weight = 0;
                    page.forEach(function (child) { weight += blockRowWeight(child); });
                    pushBlock({type: 'quote', blocks: page,
                               text: blockPlainText({type: 'quote', blocks: page})},
                              Math.max(1, weight));
                });
                return;
            }
            pushBlock(block, 1);
        });
        flush();
        return pages;
    }

    function pageCount(blocks, options) {
        return Math.max(1, paginateBlocks(blocks, options).length);
    }

    function parseGraphicPages(value, options) {
        return paginateBlocks(parseBlocks(value), options);
    }

    /**
     * 把 parseBlocks() 的结果填进一个侧栏容器。
     * 容器需包含 [data-ss-kind] / [data-ss-body] / [data-ss-cites]。
     */
    function renderInto(root, blocks, kind, citations, options) {
        if (!root) return false;
        var kindEl = root.querySelector('[data-ss-kind]');
        var body = root.querySelector('[data-ss-body]');
        var cites = root.querySelector('[data-ss-cites]');
        if (!body) return false;
        if (kindEl) kindEl.textContent = kind || '资料';
        body.replaceChildren();
        renderBlocksInto(body, blocks);
        body.scrollTop = 0;  // 新内容从顶部读起；同内容重复事件已在页面层去重
        // silent：同一份资料只翻页时不再闪红/重播逐块进场，翻页应该像翻页。
        if (!options || !options.silent) {
            animateContentIn(body);
            flashUpdate(root);
        }
        var hint = root.querySelector('[data-ss-scroll-hint]');
        if (hint) {
            var updateHint = function () {
                hint.hidden = (body.scrollHeight - body.clientHeight) <= 2;
            };
            if (!hint._ssBound) {
                hint._ssBound = true;
                hint.addEventListener('click', function () {
                    var reduce = window.matchMedia
                        && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
                    body.scrollBy({
                        top: Math.max(80, body.clientHeight * .8),
                        behavior: reduce ? 'auto' : 'smooth',
                    });
                });
            }
            // 资料层可能先在隐藏的大屏/窗口 DOM 里渲染；ResizeObserver 在
            // 它真正可见、尺寸变化时重新判断是否显示“继续滚动”提示。
            if (window.ResizeObserver) {
                if (!body._ssResizeObserver) {
                    body._ssResizeObserver = new window.ResizeObserver(updateHint);
                    body._ssResizeObserver.observe(body);
                }
            }
            requestAnimationFrame(updateHint);
        }
        if (!cites) return true;
        cites.replaceChildren();
        var list = Array.isArray(citations) ? citations : [];
        list.slice(0, 6).forEach(function (citation, idx) {
            if (!citation || typeof citation !== 'object') return;
            var title = textOf(citation.title || '资料');
            var section = citation.section ? ' › ' + textOf(citation.section) : '';
            var page = citation.page ? ' · 第' + textOf(citation.page) + '页' : '';
            cites.appendChild(sidebarEl('span', '', '[' + (citation.n || idx + 1) + '] ' + title + section + page));
        });
        cites.hidden = !list.length;
        return true;
    }

    return {
        version: '2.0.0',
        MAX_TEXT: MAX_TEXT,
        MARKDOWN_IT_VERSION: MARKDOWN_IT_VERSION,
        normalizeText: normalizeText,
        isStructured: isStructured,
        parseBlocks: parseBlocks,
        paginateBlocks: paginateBlocks,
        pageCount: pageCount,
        parseGraphicPages: parseGraphicPages,
        parseInline: parseInline,
        pickLatestAnswer: pickLatestAnswer,
        kindLabel: kindLabel,
        renderInto: renderInto,
        safeUrl: safeUrl,
    };
});
