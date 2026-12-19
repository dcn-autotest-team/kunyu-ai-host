"""会议模板持久化（#338）：只存「环节、时长、要点」，不碰会议与彩排存储。

存储 ``data/templates/<uuid4>.json``（``KUNYU_TEMPLATE_ROOT`` 可覆盖，测试用临时目录）。
一份记录形如 ``{id, name, agenda:[{title, minutes, goal}], created_at}``；id 只由服务端
生成 uuid4，客户端传入的 id 一律拒绝。#730 起同名模板可显式覆盖（保留 id 与创建时间）
或删除，不再靠再压一份同名记录。写入先用同目录临时文件（0o600）+ fsync +
``os.replace``，读者只会看到上一份完整记录或新完整记录。

本模块只依赖标准库（json/os/re/tempfile/time/uuid），不 import aiohttp 或 host/，
因此用例可以进 ``scripts/ci_static_modules.txt`` 的免服务静态门。
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
import uuid

DEFAULT_ROOT = "data/templates"
NAME_MAX = 60
AGENDA_MAX = 40
MAX_BYTES = 64 * 1024
# 服务端只接受自己生成的规范 uuid4（小写、8-4-4-4-12、版本位 4、变体位 8/9/a/b）。
ID_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z")


class TemplateError(Exception):
    """模板存储拒绝或读取失败的基类。"""


class TemplateInvalid(TemplateError):
    """请求内容/编号不合法，路由层映射为 400。"""


class TemplateNotFound(TemplateError):
    """编号格式合法但目录里没有这份模板，路由层映射为 404。"""


class TemplateCorrupt(TemplateError):
    """磁盘上的文件不是本模块写出的完整记录，属于服务端内部错误。"""


def _root(root=None) -> str:
    return os.fspath(root or os.environ.get("KUNYU_TEMPLATE_ROOT") or DEFAULT_ROOT)


def valid_template_id(value) -> bool:
    """严格 uuid4 格式；``../`` 之类不可能通过，路径拼接前必须先过这一关。"""
    return isinstance(value, str) and bool(ID_RE.fullmatch(value))


def _text(value, field, *, allow_empty=True) -> str:
    if not isinstance(value, str):
        raise TemplateInvalid(f"{field} 必须是字符串。")
    if not allow_empty and not value.strip():
        raise TemplateInvalid(f"{field} 不能为空。")
    return value


def _minutes(value, index: int):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise TemplateInvalid(f"agenda[{index}].minutes 必须是正整数或 null。")
    return value


def normalize_payload(payload) -> dict:
    """校验并返回 {name, agenda}；未知字段与客户端 id 都拒绝，不静默丢弃。"""
    if not isinstance(payload, dict):
        raise TemplateInvalid("请求体必须是 JSON 对象。")
    extra = set(payload) - {"name", "agenda"}
    if "id" in extra:
        raise TemplateInvalid("id 由服务端生成，不能由客户端指定。")
    if extra:
        raise TemplateInvalid("请求体只能包含 name 与 agenda。")
    name = _text(payload.get("name"), "name", allow_empty=False)
    if len(name) > NAME_MAX:
        raise TemplateInvalid(f"name 最多 {NAME_MAX} 个字符。")
    agenda = payload.get("agenda")
    if not isinstance(agenda, list):
        raise TemplateInvalid("agenda 必须是数组。")
    if len(agenda) > AGENDA_MAX:
        raise TemplateInvalid(f"agenda 最多 {AGENDA_MAX} 项。")
    clean = []
    for index, item in enumerate(agenda):
        if not isinstance(item, dict):
            raise TemplateInvalid(f"agenda[{index}] 必须是对象。")
        fields = set(item)
        if fields - {"title", "minutes", "goal"}:
            raise TemplateInvalid("agenda 项只能包含 title、minutes、goal。")
        if "title" not in item or "minutes" not in item or "goal" not in item:
            raise TemplateInvalid("agenda 项必须包含 title、minutes、goal。")
        clean.append({
            "title": _text(item.get("title"), f"agenda[{index}].title"),
            "minutes": _minutes(item.get("minutes"), index),
            "goal": _text(item.get("goal"), f"agenda[{index}].goal"),
        })
    return {"name": name, "agenda": clean}


def _record_bytes(record: dict) -> bytes:
    data = json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(data) > MAX_BYTES:
        raise TemplateInvalid(f"整份模板 JSON 最多 {MAX_BYTES} 字节。")
    return data


def _iso(clock) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock()))


def _summary(record: dict) -> dict:
    agenda = record.get("agenda") or []
    return {
        "id": record["id"],
        "name": record["name"],
        "item_count": len(agenda),
        "duration_minutes": sum(int(item.get("minutes") or 0) for item in agenda),
        "created_at": record.get("created_at") or "",
    }


class TemplateStore:
    def __init__(self, root=None, *, clock=None, max_bytes: int = MAX_BYTES):
        self.root = _root(root)
        self._clock = clock or time.time
        self._max_bytes = max_bytes

    def path_for(self, template_id: str) -> str:
        # id 必须先过 valid_template_id；再次确认 join 后仍在同一目录，防未来放宽格式。
        if not valid_template_id(template_id):
            raise TemplateInvalid("模板编号不合法。")
        root = os.path.abspath(self.root)
        target = os.path.abspath(os.path.join(root, template_id + ".json"))
        if os.path.dirname(target) != root:
            raise TemplateInvalid("模板编号不合法。")
        return target

    def _read(self, path: str) -> dict:
        try:
            with open(path, "rb") as handle:
                raw = handle.read(MAX_BYTES + 1)
        except FileNotFoundError:
            raise TemplateNotFound("模板不存在。")
        except OSError as exc:
            raise TemplateCorrupt("模板读取失败。") from exc
        if len(raw) > MAX_BYTES:
            raise TemplateCorrupt("模板文件超出上限。")
        try:
            record = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise TemplateCorrupt("模板文件不是合法 JSON。")
        if not isinstance(record, dict):
            raise TemplateCorrupt("模板记录格式错误。")
        template_id = os.path.basename(path)[:-len(".json")]
        if record.get("id") != template_id or not valid_template_id(template_id):
            raise TemplateCorrupt("模板记录编号不一致。")
        try:
            normalized = normalize_payload({"name": record.get("name"),
                                             "agenda": record.get("agenda")})
        except TemplateInvalid as exc:
            raise TemplateCorrupt(str(exc)) from None
        record = {"id": template_id, **normalized,
                  "created_at": record.get("created_at") or ""}
        return record

    def _write(self, record: dict, path: str) -> None:
        data = _record_bytes(record)
        if len(data) > self._max_bytes:
            raise TemplateInvalid(f"整份模板 JSON 最多 {self._max_bytes} 字节。")
        root = os.path.abspath(self.root)
        os.makedirs(root, mode=0o700, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=".tmp-", suffix=".json", dir=root)
        try:
            os.chmod(temp_name, 0o600)
            with os.fdopen(fd, "wb") as handle:
                fd = -1
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, path)
        except BaseException:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise

    def create(self, payload) -> dict:
        normalized = normalize_payload(payload)
        record = {"id": str(uuid.uuid4()), **normalized, "created_at": _iso(self._clock)}
        self._write(record, self.path_for(record["id"]))
        return record

    def replace(self, template_id: str, payload) -> dict:
        """整份覆盖同名模板：保留编号与第一次保存时间，只换 name/agenda。"""
        path = self.path_for(template_id)
        previous = self._read(path)
        normalized = normalize_payload(payload)
        record = {"id": template_id, **normalized,
                  "created_at": previous.get("created_at") or ""}
        self._write(record, path)
        return record

    def delete(self, template_id: str) -> None:
        try:
            os.unlink(self.path_for(template_id))
        except FileNotFoundError:
            raise TemplateNotFound("模板不存在。") from None
        except OSError as exc:
            raise TemplateCorrupt("模板删除失败。") from exc

    def list(self) -> list:
        root = os.path.abspath(self.root)
        try:
            names = sorted(os.listdir(root))
        except FileNotFoundError:
            return []
        except OSError:
            return []
        items = []
        for name in names:
            if not name.endswith(".json"):
                continue
            template_id = name[:-len(".json")]
            if not valid_template_id(template_id):
                continue
            try:
                record = self._read(os.path.join(root, name))
            except (TemplateNotFound, TemplateCorrupt):
                continue
            items.append(_summary(record))
        items.sort(key=lambda item: (item["created_at"], item["id"]), reverse=True)
        return items

    def get(self, template_id: str) -> dict:
        return self._read(self.path_for(template_id))
