"""收尾话术模板的唯一来源（#425）。

``MeetingHost._closing_line()``（host/brain.py）从这里取文案；固定台词缓存种子
（deploy/cache/seed_wave_*.json）是它的拷贝，由静态门
（tests/test_fixed_line_seed.py）钉住逐字一致：话术改了、种子没跟上时，
E2E-A 全缓存门禁就会 miss 掉收尾那一句（#425 的成因）。本模块只依赖标准库，
GitHub 静态门因此可以直接校验覆盖关系，不需要 TTS/渲染服务。

分支口径与 #251 一致，条数取本次纪要账本 ``minutes_engine.items``：

* ``with_conclusion`` —— 有结论/待办：逐条播报条数（动态，不可静态预热）
* ``risks_only`` —— 只有风险/问题：播报条数（动态，不可静态预热）
* ``no_items_with_transcript`` —— 有发言但没抽到结论/待办（静态）
* ``empty_meeting`` —— 整场没有发言（静态）
"""

from utils.presenter_identity import PRESENTER_NAME

CLOSING_HEAD = f"今天的会议到这里，我是{PRESENTER_NAME}，"

NO_ITEMS_WITH_TRANSCRIPT = (
    CLOSING_HEAD + "纪要里已记录讨论过程，没有识别到明确的结论或待办。散会。")
EMPTY_MEETING = (
    CLOSING_HEAD + "这一场没有发言记录，纪要里没有识别到结论或待办。散会。")

# 可静态预热：固定台词缓存种子必须包含这些原文（kind=closing），否则 E2E-A
# 的“全缓存”证据链必然缺一句。
STATIC_VARIANTS = {
    "no_items_with_transcript": NO_ITEMS_WITH_TRANSCRIPT,
    "empty_meeting": EMPTY_MEETING,
}

# 不可静态预热：条数来自本场纪要账本，随会议内容变化且无上限。门禁把它们
# 算作“设计上必然现场合成”，不要求命中固定缓存。
DYNAMIC_VARIANTS = {
    "with_conclusion": ("条数 = 本次纪要的 decision/action 计数（1 条、2 条……"
                        "无上限），随会议内容变化"),
    "risks_only": "条数 = 本次纪要里非结论/待办条目计数，随会议内容变化",
}

VARIANT_POLICY = {
    **{vid: {"seedable": True, "reason": "固定文案，与会议内容无关"}
       for vid in STATIC_VARIANTS},
    **{vid: {"seedable": False, "reason": why}
       for vid, why in DYNAMIC_VARIANTS.items()},
}


def closing_variant(counts_by_type, has_transcript):
    """返回 ``(variant_id, text)``；variant_id 必在 ``VARIANT_POLICY`` 里。

    ``counts_by_type`` 形如 ``{"decision": 2, "action": 1, "risk": 1}``，
    即纪要账本按 ``type`` 的计数；``has_transcript`` 表示本场是否有发言记录。
    """
    counts = counts_by_type or {}
    decisions = counts.get("decision", 0)
    actions = counts.get("action", 0)
    others = sum(v for k, v in counts.items()
                 if k not in ("decision", "action"))
    if decisions or actions:
        parts = []
        if decisions:
            parts.append(f"{decisions}条结论")
        if actions:
            parts.append(f"{actions}条待办")
        return ("with_conclusion",
                CLOSING_HEAD + "纪要里已经整理了" + "、".join(parts) + "。散会。")
    if others:
        return ("risks_only",
                CLOSING_HEAD + f"纪要里记录了 {others}条风险或问题，"
                "没有识别到结论或待办。散会。")
    if has_transcript:
        return "no_items_with_transcript", NO_ITEMS_WITH_TRANSCRIPT
    return "empty_meeting", EMPTY_MEETING


def closing_line(counts_by_type, has_transcript):
    """收尾那句要念的原文（与 ``MeetingHost._closing_line`` 逐字一致）。"""
    return closing_variant(counts_by_type, has_transcript)[1]
