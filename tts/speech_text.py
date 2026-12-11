"""Speech/caption normalisation for rich LLM answers.

Industry pattern: the visual channel keeps the rich original (host_log /
minutes); the audio channel gets a short, structure-aware plain-text
rendering.  Tables announce columns and the first row, diagrams keep their
labels as a short alt summary, code blocks are announced but never read, and
anything ambiguous falls back to a fixed sentence instead of reading symbols.

The module is deliberately deterministic: no extra LLM call on the live path.
"""
from __future__ import annotations

import re

FALLBACK_SPEECH = "这段内容不适合逐字朗读。"

_VISUAL_RANGES = "\u2500-\u257F\u2580-\u259F\u2800-\u28FF\u25A0-\u25FF"
_ARROW_RANGES = "\u2190-\u21FF"
_ART_EXTRA = re.escape("|+-=_/\\<>^v•·｜＋－＝＿")
_ART_LINE = re.compile(rf"(?m)^[ \t{_VISUAL_RANGES}{_ARROW_RANGES}{_ART_EXTRA}]+$")
_ART_EDGE = re.compile(rf"^[{_VISUAL_RANGES}|]+|[{_VISUAL_RANGES}|]+$")
_VISUAL_RE = re.compile(rf"[{_VISUAL_RANGES}]")
_ARROW_RE = re.compile(rf"[{_ARROW_RANGES}]")
_TABLE_ROW = re.compile(r"(?m)^\s*(?:>\s*)?[|｜].*[|｜]\s*$")
_TABLE_SEP = re.compile(r"(?m)^\s*(?:>\s*)?[|｜]?\s*:?-{3,}\s*([|｜]\s*:?-{3,}\s*)+[|｜]?\s*$")
_HR = re.compile(r"(?m)^(?:-{3,}|\*{3,}|_{3,})[ \t]*$")
_PARTIAL = re.compile(r"(?m)^(?:[-+*•·]|\d{1,3}[.)、]|#{1,6}|>)[ \t]*$")
_PARTIAL_MARKUP = re.compile(r"(?m)^[ \t]*(?:\*\*|__|`|\[|\]|\(|\))[ \t]*$")
_CODE_BLOCK = re.compile(r"(?ms)^[ \t]*(?:```|~~~)([^\n`~]*)\n(.*?)^[ \t]*(?:```|~~~)[ \t]*$")
_CODE_FENCE = re.compile(r"(?m)^[ \t]*(?:```|~~~)[^\n]*$")
_DIAGRAM_WORD = re.compile(
    r"(?im)^(?:graph|flowchart|sequenceDiagram|classDiagram|stateDiagram|erDiagram|"
    r"gantt|journey|digraph|participant|subgraph)\b")
_FLOW_ROW = re.compile(r"(?m)^(?:-->|->|=>|\u2193|\u2192)$")
_ASCII_FLOW = re.compile(r"-->|->>|->|=>|<-|<<-")
_DIAGRAM_WORD_TOKEN = re.compile(
    r"\b(?:graph|flowchart|sequenceDiagram|classDiagram|stateDiagram|"
    r"erDiagram|gantt|journey|digraph|participant|subgraph)\b", re.I)
_CODEISH = re.compile(
    r"(?m)^[ \t]*(?:print\s*\(|def |class |import |from |function |const |let |var |"
    r"SELECT |INSERT |UPDATE |DELETE |rm -rf|curl |git |"
    r"Traceback |File \"|\w+Error: )", re.I)
_MARKUP_ANY = re.compile(r"[#*`~|｜＃＊<>\[\]{}＄]|-->|->>|__|\$\$?")
# Prose that happens to contain C#/F#, numeric ranges or comparison operators:
# keep the meaning in speech instead of letting the fail-closed scrub delete it.
_C_SHARP = re.compile(r"\b([CF])\s*#")
_NUM_RANGE = re.compile(r"(\d+(?:\.\d+)?)\s*~\s*(\d+(?:\.\d+)?)")
_URL = re.compile(r"https?://[^\s，。；、）】]+")
_EMOJI_SHORTCODE = re.compile(r":[a-z0-9_+\-]+:")
_DATA_BLOB = re.compile(r"(?ms)^\s*(?:[\[{].*[\]}])\s*$")
_INDENTED_CODE = re.compile(r"(?m)^(?: {4}|\t)\S")
_YAMLISH = re.compile(r"(?m)^\s*(?:-\s+)?[A-Za-z_][\w-]*:\s+")
_CSVISH = re.compile(r"(?m)^(?:\S+,){2,}\S+$|^(?:\S+\t){2,}\S+$")
_KEYVALUE = re.compile(r"^(?P<label>[^：:\n|]{1,16})[：:]\s*(?P<value>\S.*)$")
_DIM_HEADERS = {"方面", "维度", "要素", "特点", "指标", "模块", "名称", "类别"}
# Tags start with a name; a pair of numeric comparisons is not one HTML tag.
_HTML_TAG = re.compile(r"</?[A-Za-z][A-Za-z0-9:-]*(?:[ \t]+[^<>\n]{0,200})?[ \t]*/?>")
_STATUS_MARK = re.compile(r"[❌❎✖✗✘✅☑✔✓]\ufe0f?")
_CROSS_MARKS = frozenset("❌❎✖✗✘")


def _name_status_mark(match: re.Match) -> str:
    # Name the mark, do not invert the following claim (which can be negated).
    return "叉号标记：" if match[0][0] in _CROSS_MARKS else "勾号标记："

_HTML_VISUAL = re.compile(r"<(?:svg|canvas|img|table|iframe|script|style|pre|code)\b", re.I)
_LATEX = re.compile(r"\$\$?[^$\n]+\$\$?")
_LATEX_PAREN = re.compile(r"\\\([^)]*\\\)|\\\[[^\]]*\\\]")
_LATEX_CMD = re.compile(r"\\[A-Za-z]+(?:\{[^{}]*\})*")
_HTML_ENTITY = re.compile(r"&(?:lt|gt|amp|quot|apos|nbsp|#\d+|#x[0-9a-fA-F]+);")
_EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D\u20E3]")
_BIDI_RE = re.compile("[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
_CONTROL_RE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_NODE_LABEL = re.compile(
    r'[A-Za-z0-9_]+\[([^\]]+)\]|[A-Za-z0-9_]+\(([^)]+)\)|[A-Za-z0-9_]+\{([^}]+)\}')

_LANG_NAMES = {
    "python": "Python", "py": "Python", "javascript": "JavaScript", "js": "JavaScript",
    "typescript": "TypeScript", "ts": "TypeScript", "bash": "Bash", "sh": "Shell",
    "shell": "Shell", "json": "JSON", "yaml": "YAML", "yml": "YAML", "html": "HTML",
    "css": "CSS", "sql": "SQL", "go": "Go", "java": "Java", "c": "C", "cpp": "C++",
}


def _has_keyvalue_block(text: str) -> bool:
    count = 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            count = 0
            continue
        if _KEYVALUE.match(line):
            count += 1
            if count >= 3:
                return True
        else:
            count = 0
    return False


def needs_normalization(text: str) -> bool:
    """True when the answer contains structure that must not be read raw."""
    if not text:
        return False
    return bool(_has_keyvalue_block(text) or
        _CODE_BLOCK.search(text) or _CODE_FENCE.search(text)
        or _DIAGRAM_WORD.search(text) or _FLOW_ROW.search(text)
        or _TABLE_ROW.search(text) or _TABLE_SEP.search(text)
        or _VISUAL_RE.search(text) or _ARROW_RE.search(text)
        or _ART_LINE.search(text) or _HTML_VISUAL.search(text)
        or _PARTIAL_MARKUP.search(text)
        or _HTML_TAG.search(text) or _LATEX.search(text)
        or _LATEX_PAREN.search(text) or _LATEX_CMD.search(text) or _HTML_ENTITY.search(text)
        or _PARTIAL.search(text) or _PARTIAL_MARKUP.search(text)
        or _MARKUP_ANY.search(text)
        or _DIAGRAM_WORD_TOKEN.search(text) or _CODEISH.search(text)
        or _URL.search(text) or _EMOJI_SHORTCODE.search(text)
        or _DATA_BLOB.search(text) or _INDENTED_CODE.search(text)
        or _YAMLISH.search(text) or _CSVISH.search(text)
        or _EMOJI_RE.search(text) or _STATUS_MARK.search(text) or _BIDI_RE.search(text)
        or _CONTROL_RE.search(text)
    )


# ── 中文语音里夹带的英文单词 ─────────────────────────────────────
# Qwen 系模型偶尔在中文句子中间插一个英文词（"中部是vast的高原"、
# "什么也不干，just 抬头看天"、"橙 red red 的柿子"）。中文 TTS 会把它读成
# 半截英文，听感像卡了一下。显示通道保留原文，送 TTS 的文本在确定性层删掉
# 这类噪声；大写缩写（AI/CPU）、含数字（x86/GPT-4）、常见术语（Python/
# Docker）和纯英文句子都不动。
# 连续的小写英文单词（"red red" 算一组），组内不拆分。
_LATIN_LOWER_RUN = re.compile(r"[a-z]{3,}(?:[ \u3000\t]+[a-z]{3,})*")
_LATIN_GLUE = set("._-/\\@#:")
_KNOWN_INSERTS = frozenset({"vast", "another", "just", "red red"})
_SPACE_RUN = re.compile(r"[ \u3000\t]+")


def _is_cjk(ch: str) -> bool:
    o = ord(ch)
    return 0x3400 <= o <= 0x4DBF or 0x4E00 <= o <= 0x9FFF or 0xF900 <= o <= 0xFAFF


def _neighbor_char(text: str, i: int, step: int) -> str:
    while 0 <= i < len(text) and text[i] in " \u3000\t":
        i += step
    return text[i] if 0 <= i < len(text) else ""


def _is_latin_alnum(ch: str) -> bool:
    return bool(ch) and ch.isascii() and ch.isalnum()


def sanitize_mixed_ascii(text: str) -> str:
    """Remove lowercase English words the model glued into Chinese speech.

    Conservative on purpose: only a plain lowercase run (>=3 letters per word,
    no digits/code punctuation, a known model insertion) that touches CJK and is not
    part of another Latin run is dropped.  Acronyms (AI/CPU), names (Kunpeng),
    code-ish tokens (`ls -l`, a->b, C#, e-mail) and English-only sentences
    survive.  Call this for the spoken text only: the caption/display keeps the
    original answer.
    """
    if not text:
        return text
    pieces = []
    last = 0
    dropped = False
    for match in _LATIN_LOWER_RUN.finditer(text):
        # Unknown terms may be names, commands or operational states. Keep them.
        if _SPACE_RUN.sub(" ", match.group(0)) not in _KNOWN_INSERTS:
            continue
        raw_prev = text[match.start() - 1] if match.start() > 0 else ""
        raw_next = text[match.end()] if match.end() < len(text) else ""
        if raw_prev in _LATIN_GLUE or raw_next in _LATIN_GLUE:
            continue
        prev_char = _neighbor_char(text, match.start() - 1, -1)
        next_char = _neighbor_char(text, match.end(), 1)
        # 属于另一段英文（"C sharp"、"red red" 之外的拉丁串）就不动。
        if _is_latin_alnum(prev_char) or _is_latin_alnum(next_char):
            continue
        if not ((prev_char and _is_cjk(prev_char)) or
                (next_char and _is_cjk(next_char))):
            continue
        start, end = match.start(), match.end()
        while start > 0 and text[start - 1] in " \u3000\t":
            start -= 1
        while end < len(text) and text[end] in " \u3000\t":
            end += 1
        pieces.append(text[last:start])
        last = end
        dropped = True
    if not dropped:
        return text
    pieces.append(text[last:])
    out = _SPACE_RUN.sub(" ", "".join(pieces))
    return re.sub(r" +([，。！？、；：,.!?;:])", r"\1", out)


def _clean_inline(s: str) -> str:
    s = _BIDI_RE.sub("", s)
    s = _STATUS_MARK.sub(_name_status_mark, s)
    s = _EMOJI_RE.sub("", s)
    s = _CONTROL_RE.sub("", s)
    s = s.replace("\u00a0", " ").replace("\u3000", " ")
    s = re.sub(r"</?(?:p|div|li|tr|td|th|br|hr)\b[^>]*>", " ", s, flags=re.I)
    s = re.sub(r"!\[([^\]]*)\]\([^)]*\)", "\\1", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", "\\1", s)
    s = re.sub(r"`([^`]+)`", "\\1", s)
    s = re.sub(r"~~([^~]+)~~", "\\1", s)
    s = re.sub(r"\*\*([^*]+)\*\*", "\\1", s)
    s = re.sub(r"__([^_]+)__", "\\1", s)
    s = re.sub(r"\*([^*]+)\*", "\\1", s)
    s = s.replace("**", "").replace("__", "").replace("*", "")
    s = re.sub(r"(?m)^[ \t]*(?:#{1,6}|>)[ \t]*", "", s)
    s = re.sub(r"(?m)^[ \t]*(?:[-+•·][ \t]+|\d{1,3}[.)、][ \t]+)", "", s)
    s = s.replace("｜", "|").replace("|", "，")
    s = _URL.sub(" 链接 ", s)
    s = _EMOJI_SHORTCODE.sub(" ", s)
    s = _VISUAL_RE.sub(" ", s)
    s = _ARROW_RE.sub(" ", s)
    s = _HTML_TAG.sub("", s)
    s = _LATEX.sub(" 公式 ", s)
    s = _LATEX_PAREN.sub(" 公式 ", s)
    s = _LATEX_CMD.sub(" 公式 ", s)
    s = _HTML_ENTITY.sub(" ", s)
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"[，]{2,}", "，", s)
    return s.strip("，；; ")


def _is_art_line(line: str) -> bool:
    s = line.strip()
    if not s or _PARTIAL.match(s) or _HR.match(s):
        return False
    if _VISUAL_RE.search(s) or _ARROW_RE.search(s):
        return True
    return bool(_ART_LINE.match(s)) and len(s) >= 2


def _is_diagramish(line: str) -> bool:
    # A single a->b in prose is not a diagram; two or more arrows are.
    return bool(_DIAGRAM_WORD.match(line) or _FLOW_ROW.match(line)
                or len(_ASCII_FLOW.findall(line)) >= 2)


def _is_label_like(line: str) -> bool:
    s = line.strip()
    if not s or _TABLE_ROW.match(s) or _TABLE_SEP.match(s) or _is_art_line(s):
        return False
    if not re.search(r"[A-Za-z0-9\u4e00-\u9fff]", s):
        return False
    return len(s) <= 40 and not re.search(r"[。！？!?]$", s)


def _table_rows(lines):
    rows = []
    for line in lines:
        if _TABLE_SEP.match(line):
            continue
        line = line.strip()
        if line.startswith(">"):
            line = line[1:].strip()
        line = line.replace("\\|", "，").replace("｜", "|")
        cells = [_clean_inline(c.strip()) for c in line.strip().strip("|").split("|")]
        cells = [c for c in cells if c]
        if cells:
            rows.append(cells)
    return rows


def _looks_like_table(lines, i: int) -> bool:
    s = lines[i].strip()
    if _TABLE_ROW.match(s) or _TABLE_SEP.match(s):
        return True
    if "|" not in s and "｜" not in s:
        return False
    for j in range(i, min(i + 3, len(lines))):
        if _TABLE_SEP.match(lines[j].strip()):
            return True
    return False


def _table_block_end(lines, i: int) -> int:
    j = i
    while j < len(lines) and (
            "|" in lines[j] or "｜" in lines[j] or _TABLE_SEP.match(lines[j].strip())):
        j += 1
    return j


def _summarize_keyvalue(lines, mode: str, lead: str = "") -> str:
    rows = []
    for line in lines:
        m = _KEYVALUE.match(line.strip())
        if not m:
            continue
        rows.append((_clean_inline(m.group("label").strip()), _clean_inline(m.group("value").strip())))
    rows = [(k, v) for k, v in rows if k and v]
    if not rows:
        return FALLBACK_SPEECH if mode == "speech" else ""
    lead_label = lead.rstrip("：:")
    prefix = (lead_label + "：") if lead_label else "要点："
    if mode == "caption":
        return prefix + "、".join(k for k, _ in rows[:3])
    parts = [f"{k}是{v}" if lead_label in ("关键特点", "特点", "要点") else f"{k}：{v}" for k, v in rows[:6]]
    return prefix + "；".join(parts) + "。详见侧栏。"


def _summarize_table(lines, mode: str, lead: str = "") -> str:
    rows = _table_rows(lines)
    if not rows:
        return FALLBACK_SPEECH if mode == "speech" else ""
    header, data = rows[0], rows[1:]
    head = "、".join(header[:4])
    if mode == "caption":
        if data and header[0] in _DIM_HEADERS:
            return (lead.rstrip("：:") + "：" if lead else "表格：") + "、".join(r[0] for r in data[:3])
        if data:
            return "表格：" + "、".join(header[:3]) + " · " + "，".join(data[0][:3])
        return "表格：" + head
    if not data:
        return f"表格列有{head}。详见侧栏。"
    if data and len(data) <= 5 and header[0] in _DIM_HEADERS and all(r[0] for r in data):
        parts = []
        lead_label = lead.rstrip("：:")
        for r in data:
            value = "，".join(r[1:]) or "—"
            parts.append(f"{r[0]}是{value}" if lead_label in ("关键特点", "特点", "要点") else f"{r[0]}：{value}")
        prefix = (lead_label + "：") if lead_label else "表格内容："
        return prefix + "；".join(parts) + "。详见侧栏。"
    if len(data) <= 2:
        first = "，".join(data[0][:4])
        return f"表格列有{head}；第一行是{first}。详见侧栏。"
    return f"表格列有{head}；共{len(data)}行。详见侧栏。"


def _labels_from_diagram(lines):
    labels = []
    title = ""
    for raw in lines:
        line = raw.strip()
        if not line or _PARTIAL.match(line) or _PARTIAL_MARKUP.match(line) or _HR.match(line) or _ART_LINE.match(line):
            continue
        if _CODE_FENCE.match(line):
            continue
        node_labels = []
        for m in _NODE_LABEL.finditer(line):
            val = next((g for g in m.groups() if g), "")
            val = _clean_inline(val.strip('"'))
            if val and val not in node_labels:
                node_labels.append(val)
        if node_labels:
            for val in node_labels:
                if val not in labels:
                    labels.append(val)
            continue
        if _DIAGRAM_WORD.match(line) or _FLOW_ROW.match(line) or _ASCII_FLOW.search(line):
            continue
        line = _ART_EDGE.sub("", line)
        line = _VISUAL_RE.sub(" ", line)
        line = _ARROW_RE.sub(" ", line)
        line = _clean_inline(line)
        line = re.sub(r"[ \t]+", " ", line).strip(" ，；")
        if not line or not re.search(r"[A-Za-z0-9\u4e00-\u9fff]", line):
            continue
        if line.endswith(("：", ":")) and not title and not labels:
            title = line.rstrip("：:")
            continue
        if line not in labels:
            labels.append(line)
    return title, labels


def _summarize_diagram(lines, mode: str) -> str:
    title, labels = _labels_from_diagram(lines)
    flow = any(_FLOW_ROW.match(x.strip()) or _ARROW_RE.search(x) for x in lines)
    if not labels:
        if title:
            return f"{title}，详见侧栏。" if mode == "speech" else title
        return FALLBACK_SPEECH if mode == "speech" else ""
    if len(labels) > 4 or any(len(x) > 40 for x in labels):
        return FALLBACK_SPEECH if mode == "speech" else "、".join(labels[:2])
    if mode == "caption":
        if title:
            return f"{title}：" + "、".join(labels[:3])
        if flow:
            return "流程：" + "、".join(labels[:3])
        return "、".join(labels[:3])
    if title:
        return f"{title}包括：" + "、".join(labels) + "。详见侧栏。"
    if flow:
        return "流程是：" + "，然后".join(labels) + "。详见侧栏。"
    return "结构包括：" + "、".join(labels) + "。详见侧栏。"


def _summarize_code(lang, content, mode: str) -> str:
    # 注意：info string 可能是 "{}"/"{ }" 这类只含括号的串——strip("{}") 后为空，
    # 直接 split()[0] 会 IndexError 打断整句播报。这里对空结果兜底为空串。
    _lang_tokens = (lang or "").strip().strip("{}").lower().split()
    lang = _lang_tokens[0] if _lang_tokens else ""
    if lang in ("mermaid", "dot", "graphviz", "plantuml"):
        labels = []
        for m in _NODE_LABEL.finditer(content):
            val = next((g for g in m.groups() if g), "")
            val = _clean_inline(val.strip('"'))
            if val and val not in labels:
                labels.append(val)
        if labels and len(labels) <= 4:
            if mode == "caption":
                return "流程：" + "、".join(labels)
            return "流程是：" + "，然后".join(labels) + "。详见侧栏。"
        return FALLBACK_SPEECH if mode == "speech" else "流程图见侧栏"
    if lang in ("svg", "html", "xml"):
        return FALLBACK_SPEECH if mode == "speech" else "图形见侧栏"
    if mode == "caption":
        return "代码见侧栏"
    name = _LANG_NAMES.get(lang, lang.upper() if len(lang) <= 4 else lang)
    return f"这里有一段 {name} 代码，详见侧栏。" if name else "这里有一段代码，详见侧栏。"


def _cluster(lines, start):
    n = len(lines)
    i = start
    while i > 0 and _is_label_like(lines[i - 1].strip()):
        i -= 1
    j = start
    while j < n and (_is_art_line(lines[j].strip()) or _is_label_like(lines[j].strip())):
        j += 1
    return i, j


def _summarize_prose(text: str, mode: str):
    lines = text.split("\n")
    out = []
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if not line or _HR.match(line) or _PARTIAL.match(line):
            i += 1
            continue
        if _HTML_VISUAL.search(line):
            if not re.search(r"<(?:script|style|pre|code)\b", line, re.I):
                text_part = _clean_inline(_HTML_TAG.sub("", line))
                if (text_part and re.search(r"[A-Za-z0-9\u4e00-\u9fff]", text_part)
                        and not _CODEISH.search(text_part)
                        and not _ASCII_FLOW.search(text_part)
                        and not _MARKUP_ANY.search(text_part)):
                    out.append(text_part)
            out.append(FALLBACK_SPEECH if mode == "speech" else "图形见侧栏")
            i += 1
            continue
        if _looks_like_table(lines, i):
            lead = ""
            if out and out[-1].endswith(("：", ":")) and len(out[-1]) <= 20:
                lead = out.pop()
            end = _table_block_end(lines, i)
            out.append(_summarize_table(lines[i:end], mode, lead))
            i = end
            continue
        if _KEYVALUE.match(line):
            end = i
            while end < len(lines) and _KEYVALUE.match(lines[end].strip()):
                end += 1
            if end - i >= 2:
                lead = ""
                if out and out[-1].endswith(("：", ":")) and len(out[-1]) <= 20:
                    lead = out.pop()
                out.append(_summarize_keyvalue(lines[i:end], mode, lead))
                i = end
                continue
        if _is_art_line(line):
            start, end = _cluster(lines, i)
            out.append(_summarize_diagram(lines[start:end], mode))
            i = end
            continue
        if _is_diagramish(line):
            end = i + 1
            while end < len(lines) and (_is_diagramish(lines[end].strip()) or _is_label_like(lines[end].strip())):
                end += 1
            out.append(_summarize_diagram(lines[i:end], mode))
            i = end
            continue
        if _is_label_like(line) and i + 1 < len(lines) and _is_art_line(lines[i + 1].strip()):
            start, end = _cluster(lines, i)
            out.append(_summarize_diagram(lines[start:end], mode))
            i = end
            continue
        if re.match(r"^(?: {4}|\t)\S", lines[i]):
            block = []
            while i < len(lines) and re.match(r"^(?: {4}|\t)\S", lines[i]):
                block.append(lines[i].strip())
                i += 1
            out.append(_summarize_code("", "\n".join(block), mode))
            continue
        if _YAMLISH.match(line) or _CSVISH.match(line):
            block = []
            while i < len(lines) and lines[i].strip() and (
                    _YAMLISH.match(lines[i].strip()) or _CSVISH.match(lines[i].strip())
                    or re.match(r"^(?: {2,}|\t|-)", lines[i])):
                block.append(lines[i].strip())
                i += 1
            out.append(_summarize_code("", "\n".join(block), mode))
            continue
        if _CODEISH.match(line):
            out.append(_summarize_code("", line, mode))
            i += 1
            continue
        cleaned = _clean_inline(line)
        if cleaned and re.search(r"[A-Za-z0-9\u4e00-\u9fff]", cleaned):
            out.append(cleaned)
        i += 1
    return out


def _scrub_output(s: str, mode: str) -> str:
    """Last line of defence: no drawing/markup token may survive."""
    s = _CONTROL_RE.sub("", s)
    s = _BIDI_RE.sub("", s)
    s = _EMOJI_RE.sub("", s)
    s = _HTML_TAG.sub("", s)
    s = _HTML_ENTITY.sub(" ", s)
    s = _LATEX.sub(" ", s)
    s = _LATEX_PAREN.sub(" ", s)
    s = re.sub(r"\\[A-Za-z]+(?:\{[^{}]*\})*", " ", s)
    s = _VISUAL_RE.sub(" ", s)
    s = _ARROW_RE.sub(" ", s)
    s = _ASCII_FLOW.sub("到", s)
    s = _C_SHARP.sub(lambda m: f"{m.group(1)} sharp", s)
    s = _NUM_RANGE.sub(r"\1到\2", s)
    s = s.replace("｜", "|").replace("|", "，").replace("#", "").replace("**", "").replace("__", "")
    s = s.replace("<=", "小于等于").replace(">=", "大于等于")
    s = s.replace("<", "小于").replace(">", "大于").replace("＃", "").replace("＊", "")
    s = _URL.sub(" 链接 ", s)
    s = _EMOJI_SHORTCODE.sub(" ", s)
    s = s.replace("```", "").replace("~~~", "").replace("`", "").replace("~", "")
    s = s.replace("$", "").replace("＄", "")
    s = s.replace("[", " ").replace("]", " ").replace("{", " ").replace("}", " ")
    s = _LATEX_CMD.sub(" ", s)
    s = _DIAGRAM_WORD_TOKEN.sub(" ", s)
    s = re.sub(r"-{3,}", " ", s)
    s = s.replace(">", " ")
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"[，]{2,}", "，", s)
    s = s.strip(" ，；;")
    if not s or not re.search(r"[A-Za-z0-9\u4e00-\u9fff]", s):
        return "" if mode == "caption" else FALLBACK_SPEECH
    if (_VISUAL_RE.search(s) or _ARROW_RE.search(s)
            or any(t in s for t in ("|", "```", "~~~", "**", "#", "$", "<"))):
        return "" if mode == "caption" else FALLBACK_SPEECH
    if mode == "speech":
        s = s.rstrip("。；;") + "。"
    return s


def normalize_speech(text: str, mode: str = "speech") -> str:
    """Return a speakable caption/tts string; never raw drawing characters."""
    if not text:
        return text
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if _DATA_BLOB.match(text.strip()) and not _CODE_BLOCK.search(text):
        return _summarize_code("json", text, mode)
    segments = []
    pos = 0
    for m in _CODE_BLOCK.finditer(text):
        before = text[pos:m.start()]
        if before:
            segments.extend(_summarize_prose(before, mode))
        segments.append(_summarize_code(m.group(1), m.group(2), mode))
        pos = m.end()
    tail = text[pos:]
    if tail:
        fence = _CODE_FENCE.search(tail)
        if fence:
            before = tail[:fence.start()]
            if before:
                segments.extend(_summarize_prose(before, mode))
            # unclosed/partial fence: everything after it is code, never read it
            segments.append(_summarize_code("", tail[fence.start():], mode))
        else:
            segments.extend(_summarize_prose(tail, mode))
    segments = [s for s in segments if s]
    if not segments:
        return "" if mode == "caption" else FALLBACK_SPEECH
    joiner = "；" if mode == "caption" else "。"
    out = joiner.join(s.strip("。；; ") for s in segments)
    if mode == "speech":
        out = out.rstrip("。") + "。"
    return _scrub_output(out, mode)
