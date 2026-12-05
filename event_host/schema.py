"""事件包 schema 校验（kunyu.event_pack.v1）。

只做契约要求的强校验：schema/id/title/agenda 及议程项的 title/minutes/status。
其余字段（subtitle、venue、stage、operator、qa、timing、start_at_index 等）都是可选的，
缺失或形态异常不会导致拒绝；未知字段原样保留，方便后续扩展。

可选扩展字段只做轻量校验（存在且非 null 时生效，缺失/null 一律按默认值语义放行）：
- qa.collect 必须是 bool；
- qa.max_questions 必须是 1-500 的整数；
- timing.buffer_min 必须是 0-30 的整数；
- qa.submit_note / timing.timezone / agenda[].av_cue / agenda[].speaker_cue 为字符串，不强制。
"""
from __future__ import annotations

import copy
import re

SCHEMA_ID = "kunyu.event_pack.v1"

# 事件包 id 同时用作文件名，只允许安全字符，天然挡住 ../、绝对路径等穿越写法
PACK_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

AGENDA_STATUSES = ("pending", "active", "done", "skipped")
MIN_AGENDA_ITEMS = 1
MAX_AGENDA_ITEMS = 50
MIN_ITEM_MINUTES = 1
MAX_ITEM_MINUTES = 240
MIN_QA_QUESTIONS = 1
MAX_QA_QUESTIONS = 500
MIN_TIMING_BUFFER_MIN = 0
MAX_TIMING_BUFFER_MIN = 30


class PackValidationError(ValueError):
    """事件包不符合 schema。"""


def validate_name(name):
    """校验事件包 id / 文件名：只允许 [A-Za-z0-9_-]，长度 1-64。"""
    if not isinstance(name, str) or not PACK_ID_RE.fullmatch(name):
        raise PackValidationError(
            "invalid pack id: 只允许字母、数字、下划线和短横线，长度 1-64"
        )
    return name


def _require_text(value, where):
    if not isinstance(value, str) or not value.strip():
        raise PackValidationError(f"{where} 不能为空")
    return value


def _coerce_minutes(value, where):
    """minutes 允许 int、整数值 float 或纯数字字符串；bool 不接受。"""
    if isinstance(value, bool):
        raise PackValidationError(f"{where} 必须是 1-240 的整数")
    if isinstance(value, int):
        minutes = value
    elif isinstance(value, float):
        if not value.is_integer():
            raise PackValidationError(f"{where} 必须是整数分钟")
        minutes = int(value)
    elif isinstance(value, str):
        text = value.strip()
        if not re.fullmatch(r"[0-9]+", text):
            raise PackValidationError(f"{where} 必须是 1-240 的整数")
        minutes = int(text)
    else:
        raise PackValidationError(f"{where} 必须是 1-240 的整数")
    if not MIN_ITEM_MINUTES <= minutes <= MAX_ITEM_MINUTES:
        raise PackValidationError(
            f"{where} 必须在 {MIN_ITEM_MINUTES}-{MAX_ITEM_MINUTES} 分钟之间"
        )
    return minutes


def _optional_int(value, where, minimum, maximum):
    """可选整数字段：int、整数值 float、纯数字字符串；bool 不接受。"""
    if isinstance(value, bool):
        raise PackValidationError(f"{where} 必须是 {minimum}-{maximum} 的整数")
    if isinstance(value, int):
        number = value
    elif isinstance(value, float):
        if not value.is_integer():
            raise PackValidationError(f"{where} 必须是整数")
        number = int(value)
    elif isinstance(value, str):
        text = value.strip()
        if not re.fullmatch(r"[0-9]+", text):
            raise PackValidationError(f"{where} 必须是 {minimum}-{maximum} 的整数")
        number = int(text)
    else:
        raise PackValidationError(f"{where} 必须是 {minimum}-{maximum} 的整数")
    if not minimum <= number <= maximum:
        raise PackValidationError(
            f"{where} 必须在 {minimum}-{maximum} 之间"
        )
    return number


def _validate_extensions(pack):
    """校验可选扩展字段；只对“存在且非 null”的字段生效，缺失不补默认值。"""
    qa = pack.get("qa")
    if isinstance(qa, dict):
        if qa.get("collect") is not None and not isinstance(qa["collect"], bool):
            raise PackValidationError("qa.collect 必须是布尔值")
        if qa.get("max_questions") is not None:
            qa["max_questions"] = _optional_int(
                qa["max_questions"], "qa.max_questions",
                MIN_QA_QUESTIONS, MAX_QA_QUESTIONS,
            )

    timing = pack.get("timing")
    if isinstance(timing, dict):
        if timing.get("buffer_min") is not None:
            timing["buffer_min"] = _optional_int(
                timing["buffer_min"], "timing.buffer_min",
                MIN_TIMING_BUFFER_MIN, MAX_TIMING_BUFFER_MIN,
            )


def _validate_agenda_item(item, index):
    where = f"agenda[{index}]"
    if not isinstance(item, dict):
        raise PackValidationError(f"{where} 必须是对象")

    if "title" not in item:
        raise PackValidationError(f"{where}.title 不能为空")
    _require_text(item.get("title"), f"{where}.title")

    if "minutes" not in item:
        raise PackValidationError(f"{where}.minutes 必须是 1-240 的整数")
    minutes = _coerce_minutes(item.get("minutes"), f"{where}.minutes")

    status = item.get("status")
    if status is None:
        # status 缺失/为 null 时给默认值，不拒绝
        status = "pending"
    if status not in AGENDA_STATUSES:
        raise PackValidationError(
            f"{where}.status 必须是 {', '.join(AGENDA_STATUSES)} 之一"
        )

    # 就地规范化需要先写回；调用方拿到的是 deepcopy，不会污染入参
    item["minutes"] = minutes
    item["status"] = status


def validate_pack(pack):
    """校验事件包并返回规范化后的深拷贝；失败抛 PackValidationError。

    设计约定：
    - 不因可选字段缺失而拒绝（stage/operator/qa/timing/start_at_index 等全部可选）；
    - operator.allow_voice_close、根级 start_at_index 不做强校验，原样保留；
    - qa.collect / qa.max_questions / timing.buffer_min 仅在存在且非 null 时轻量校验；
    - 未知字段全部保留。
    """
    if not isinstance(pack, dict):
        raise PackValidationError("event pack 必须是 JSON 对象")

    # 深拷贝：保留未知字段，也避免在调用方对象上做归一化
    normalized = copy.deepcopy(pack)

    if normalized.get("schema") != SCHEMA_ID:
        raise PackValidationError(f"schema 必须是 {SCHEMA_ID}")

    pack_id = normalized.get("id")
    if not isinstance(pack_id, str) or not PACK_ID_RE.fullmatch(pack_id):
        raise PackValidationError(
            "id 只允许字母、数字、下划线和短横线，长度 1-64"
        )

    _require_text(normalized.get("title"), "title")

    agenda = normalized.get("agenda")
    if not isinstance(agenda, list):
        raise PackValidationError("agenda 必须是数组")
    if not MIN_AGENDA_ITEMS <= len(agenda) <= MAX_AGENDA_ITEMS:
        raise PackValidationError(
            f"agenda 必须有 {MIN_AGENDA_ITEMS}-{MAX_AGENDA_ITEMS} 项"
        )

    for index, item in enumerate(agenda):
        _validate_agenda_item(item, index)

    _validate_extensions(normalized)

    return normalized
