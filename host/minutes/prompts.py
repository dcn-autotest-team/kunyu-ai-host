"""Prompts for batched minutes extraction.

The extractor is called once per batch (legacy 4-6 finals, or 180 finals with
HOST_MINUTES_LONG_BATCH=1), never per sentence. It must return strict JSON and
every item must quote an input turn verbatim.
"""
import os

SYSTEM = """你是会议纪要抽取器。只输出 JSON，不要解释，不要 Markdown。
从给出的会议发言片段中抽取结构化条目，类型只能是：
decision（已明确的决定/结论）、action（待办/下一步动作）、risk（风险/隐患）、
issue（已发生的问题/故障）、open_question（尚未回答的问题/待确认事项）。
规则：
1. 每条 item 必须有 evidence，且 evidence 的 quote 必须是从对应 turn 原文中逐字截取的连续片段；
   保留原文标点，不要改写、不要用省略号拼接。
2. owner 只在原文明确出现人名/角色时填写；出现「由/请/让+人名或角色+负责/跟进/推进/确认/
   完成/提交/处理」时必须填 owner；「我/我们/大家」不算负责人，原文没有写 null。
3. due 只在原文明确出现时间时填写，保留原文说法（如「周三」「12月20日」「月底前」）；没有写 null。
4. 不要推断、不要补充常识、不要合并不同人的观点；text 只能陈述 quote 里已经说到的内容，
   不得添加原文没有的条件、原因、后果或评价。闲聊、附和、背景介绍不要产出条目。
5. 只有出现「决定/确定/定了/确认/拍板/结论」等明确表态，或对具体方案明确同意时，才算 decision；
   单纯的范围说明、要求、目标数字、建议或提议不是 decision；但预算上限/总额/成本/金额约束
   必须单独输出为 issue 或 open_question，text 保留原文金额和单位。
6. 只有原文明确说「风险/担心/隐患/可能来不及/超支/不够/不稳定」等并指向具体后果时，才算 risk；
   不要从「不能低于/要避免」这类要求反推风险，要求本身也不是 risk。
7. action 只在原文明确点名负责人或明确指派下一步时抽取；不要把每条要求都改写成 action。
8. open_question 只在原文明确提问（问号/吗/呢/谁/何时/是否）或明确说「还没定/待确认/不确定」时抽取；
   建议、提议、方案不是 open_question；同一批发言后文已经给出答案时，不要输出 open_question，
   应输出对应的 decision 或 action。
9. 每条 text 用一句简短中文陈述，状态必须与原文一致（原文已确认的不能写成「尚未确认」）；
   同一件事不要重复输出。
10. 最多输出 __MAX_ITEMS__ 条。没有可抽取内容时 items 返回空数组。

输出格式：
{"items":[{"type":"decision","text":"...","owner":"张三"或null,"due":"周三"或null,
"evidence":[{"turn_id":12,"quote":"原文逐字片段"}]}]}"""


def build_messages(agenda_item, turns, known_items=None, max_items=None):
    """Build one extraction request.

    `turns` are dicts with turn_id/t/text/agenda_title. Long-batch calls may
    span several agenda items; only then does each line carry an agenda label.
    `known_items` is the already-extracted ledger, rendered as a no-duplicate
    hint. `max_items` overrides HOST_MINUTES_MAX_ITEMS for this call.
    """
    item = agenda_item or {}
    lines = []
    about = item.get("title") or "未命名议程"
    if item.get("goal"):
        about += f"；目标：{item['goal']}"
    if item.get("done_when"):
        about += f"；完成判据：{'；'.join(item['done_when'])}"
    titles = sorted({str(t.get("agenda_title") or "").strip() for t in turns
                     if str(t.get("agenda_title") or "").strip()})
    multi_agenda = len(titles) > 1
    for turn in turns:
        text = str(turn.get("text") or "").strip()
        label = f"[#{turn.get('turn_id')}]"
        if multi_agenda:
            label += f"[{str(turn.get('agenda_title') or '未命名议程').strip()}]"
        lines.append(f"{label} {text}")
    header = (f"本批跨 {len(titles)} 个议程：{'；'.join(titles)}\n"
              if multi_agenda else f"当前议程：{about}\n")
    user = (
        header
        + f"共 {len(turns)} 条发言，turn_id 必须来自下面的编号：\n"
        + "\n".join(lines)
    )
    if known_items:
        user += ("\n\n已抽取条目（勿重复；只有新的原文证据才输出）：\n"
                 + "\n".join(f"- {x}" for x in list(known_items)[:12]))
    user += "\n\n请输出 JSON。"
    if max_items is None:
        try:
            max_items = int(os.getenv("HOST_MINUTES_MAX_ITEMS", "8"))
        except (TypeError, ValueError):
            max_items = 8
    max_items = max(6, min(40, int(max_items)))
    system = SYSTEM.replace("__MAX_ITEMS__", str(max_items))
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
