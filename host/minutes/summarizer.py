"""L2 rolling summaries and L3 Markdown rendering (deterministic, no LLM)."""
from datetime import datetime

from host.minutes.schema import TYPE_LABELS

TYPE_ORDER = ("decision", "action", "risk", "issue", "open_question")


def update_summaries(items, summaries=None, notes=None):
    """Recompute one rolling summary per agenda item from the current ledger."""
    out = dict(summaries or {})
    notes = notes or {}
    groups = {}
    for item in items:
        groups.setdefault(item.get("agenda_index", 0), []).append(item)
    for index, group in groups.items():
        key = str(index)
        title = next((x.get("agenda_title") for x in group if x.get("agenda_title")), "")
        counts = {kind: 0 for kind in TYPE_ORDER}
        lines = []
        for kind in TYPE_ORDER:
            for item in group:
                if item.get("type") != kind:
                    continue
                counts[kind] += 1
                if len(lines) >= 6:
                    continue
                label = TYPE_LABELS[kind]
                suffix = ""
                if item.get("owner") and item["owner"] != "待确认":
                    suffix += f"（{item['owner']}）"
                if item.get("due"):
                    suffix += f"（{item['due']}）"
                if item.get("status") == "disputed":
                    suffix += "（有冲突，待确认）"
                lines.append(f"{label}：{item.get('text')}{suffix}")
        summary = "；".join(lines) if lines else "暂未识别到结构化结论"
        note = notes.get(key) or notes.get(index) or ""
        if note:
            summary = f"{summary}。摘要：{note}"[:320]
        out[key] = {
            "agenda_index": index,
            "title": title,
            "summary": summary,
            "counts": counts,
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        }
    return out


def summary_lines(summaries, agenda=None):
    lines = []
    agenda = agenda or []
    order = []
    for item in agenda:
        order.append(item.get("title"))
    entries = sorted(summaries.values(), key=lambda x: x.get("agenda_index", 0))
    if not entries:
        return ["- 暂无分项摘要"]
    for entry in entries:
        title = entry.get("title") or "未命名议程"
        lines.append(f"- 第{int(entry.get('agenda_index', 0)) + 1}项「{title}」：{entry.get('summary')}")
    return lines


def item_lines(items, kind):
    out = []
    for item in items:
        if item.get("type") != kind:
            continue
        line = f"- {item.get('text')}"
        line += f"｜负责人：{item.get('owner') or '待确认'}"
        if item.get("due"):
            if item.get("due_unparsed"):
                line += f"｜截止：{item['due']}（原文未解析）"
            else:
                line += f"｜截止：{item['due']}"
        status = item.get("status")
        if status == "disputed":
            line += "｜状态：有冲突"
            if item.get("conflicts_with"):
                line += f"（conflicts_with: {', '.join(item['conflicts_with'])}）"
        elif status in ("done", "blocked"):
            # Operator state from #326; "open" keeps the rendered bytes unchanged.
            line += f"｜状态：{'已完成' if status == 'done' else '阻塞'}"
        evidence = item.get("evidence") or []
        if evidence:
            quotes = "；".join(f'{fmt_time(x.get("t"))} “{x.get("quote")}”' for x in evidence[:2])
            line += f"｜依据：{quotes}"
        out.append(line)
    return out


def fmt_time(value):
    try:
        return datetime.fromtimestamp(float(value)).strftime("%H:%M:%S")
    except (TypeError, ValueError, OSError):
        return "--:--:--"


def render_minutes(meeting, agenda, items, summaries, sections=None, meta=None):
    """Structured chapters first, then the legacy sections brain already had."""
    sections = sections or {}
    meta = meta or {}
    title_time = meeting.get("title_time") or datetime.now().strftime("%Y-%m-%d %H:%M")
    lines = [f"# 会议纪要 {title_time}", ""]
    lines += ["## 议程"]
    agenda_lines = sections.get("agenda_lines") or []
    lines += agenda_lines or ["- 无议程"]
    for kind in TYPE_ORDER:
        lines += ["", f"## {TYPE_LABELS[kind]}（{kind}）"]
        lines += item_lines(items, kind) or ["- 未识别到"]
    lines += ["", "## 分项摘要"]
    lines += summary_lines(summaries, agenda)
    lines += ["", "## 对话记录"]
    lines += sections.get("conversation_lines") or ["- 无"]
    lines += ["", "## 主持人动作"]
    lines += sections.get("host_action_lines") or ["- 无"]
    lines += ["", "## 资料依据"]
    lines += sections.get("citation_lines") or ["- 本场没有带资料依据的回答"]
    lines += ["", "## 资料缺口（待补）"]
    lines += sections.get("gap_lines") or ["- 无"]
    lines += ["", "## 纪要生成信息"]
    lines += [
        f"- 结构化：{meta.get('structured', 'ok')}；条目：{len(items)}；原始发言：{meta.get('turns', 0)} 条",
        f"- 抽取模式：{meta.get('mode', 'local')}；LLM 调用：{meta.get('llm_calls', 0)} 次；失败：{meta.get('llm_failures', 0)} 次",
    ]
    if meta.get("fallback"):
        lines.append("- 说明：LLM 抽取曾失败，已使用本地规则回退，建议人工复核。")
    if meta.get("wav_trial_speakers") == "grouped":
        lines.append("- 说话人：本次 WAV 试跑仅显示匿名分组；未标注的发言需人工确认，分组不决定负责人。")
    elif meta.get("wav_trial_speakers") in ("unlabeled", "speaker_unavailable"):
        lines.append("- 说话人：本次 WAV 试跑没有可用的说话人分组，仍保留逐段转写。")
    else:
        lines.append("- 说话人：本场 ASR 未区分说话人，owner 仅在原文点名时保留，否则标「待确认」。")
    return "\n".join(lines) + "\n"
