"""彩排节目单服务端持久化（P2）：只恢复计划，不产生任何演出效果。

存储 ``meeting_host/rehearsal/<rundown_id>.json``（``KUNYU_REHEARSAL_ROOT`` 可覆盖，
测试用临时目录）。记录结构 ``{rundown_id, meeting_key, actor, version, plan,
updated_at, updated_by}``，并可带可选的顶层 ``title``（会议名称，供主页已保存节目单
列表显示；不与 plan 摘要/plan_sha256 混在一起）；``meeting_key`` 为空表示纯彩排，
客户端给了 event/instance 关联键时 GET 只返回同键记录，避免跨会议串台。列表摘要会
合并标题与节目单内容都相同的重复交接副本（保留最新），但同标题不同内容仍分别列出。

写入：同目录临时文件 + fsync + ``os.replace``（0o600），同一 rundown 的
「读版本-比较-写」由 ``asyncio.Lock`` 串行化；并发版本冲突返回 409。
版本号由客户端乐观并发控制：PUT 带「它已知的版本」（首次 0），服务端当前为 N 时
``version == N`` 才写入 N+1。**不保留任何版本历史**：每个 rundown_id 只有当前一份 JSON，
PUT 覆盖同一个文件（无历史附件、无审计库）；version 只是防止两个标签页互相覆盖的计数。
同一会议、同一份内容的重发（双窗口 ``pagehide`` 兜底、重复点击）不算冲突：按幂等接受，
返回当前版本且不写盘（``idempotent: true``），避免把「两边打出同样的改动」误报成冲突。

与 minutes 库完全无关：本模块不 import host/minutes，也不写会议纪要。
日志只打 rundown_id/version/actor 长度/字节数，绝不打印 plan 内容（可能含会议机密）。

401/``Cache-Control: no-store`` 的响应格式与 ``server/show_routes.py`` 的
``_unauthorized``/``_no_store`` 保持一致，但这里自带实现，保持本模块可独立单测。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from aiohttp import web

from utils.logger import logger

ROUNDOWN_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,64}\Z")
MAX_RUNDOWN_ID_LEN = 64
MAX_ACTOR_LEN = 64
MAX_MEETING_KEY_LEN = 128
MAX_TITLE_LEN = 80
MAX_PLAN_BYTES = 512 * 1024
DEFAULT_ROOT = "meeting_host/rehearsal"
ROUTE = "/api/show/rehearsal-plan"


class PlanError(Exception):
    """Base for store-level refusals the HTTP layer maps to a status code."""


class PlanConflict(PlanError):
    """The client's base version is stale; nothing was written."""

    def __init__(self, current: Optional[Dict[str, Any]]):
        self.current = current or {}
        self.current_version = int(self.current.get("version") or 0)
        super().__init__("节目单已被更新")


class PlanCorrupt(PlanError):
    """On-disk record exists but is not a record this module wrote."""


def _default_root() -> Path:
    return Path(os.environ.get("KUNYU_REHEARSAL_ROOT") or DEFAULT_ROOT)


def valid_rundown_id(value: Any) -> bool:
    """Non-empty, <=64 chars, safe filename charset; rejects dot-only ids."""
    return (isinstance(value, str)
            and bool(ROUNDOWN_ID_RE.fullmatch(value))
            and value.strip(".") != "")


def valid_meeting_key(value: Any) -> bool:
    """Empty (pure rehearsal) or a printable token <=128 chars: no spaces/controls."""
    if not isinstance(value, str) or len(value) > MAX_MEETING_KEY_LEN:
        return False
    return all(ch.isprintable() and not ch.isspace() for ch in value)


def valid_actor(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    actor = value.strip()
    return 0 < len(actor) <= MAX_ACTOR_LEN and all(ch.isprintable() for ch in actor)


def clean_title(value: Any) -> Optional[str]:
    """Optional display title for the saved plan list; None means not provided."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("title must be text")
    title = value.strip()
    if len(title) > MAX_TITLE_LEN or any(not ch.isprintable() for ch in title):
        raise ValueError("title is too long or not printable")
    return title


def _plan_fingerprint(plan: Any) -> str:
    """Stable content fingerprint for collapsing repeated handoff copies."""
    if not isinstance(plan, dict):
        return ""
    portable = {key: value for key, value in plan.items()
                if key not in ("stage_host", "stage_presenter")}
    try:
        raw = json.dumps(portable, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":"))
    except (TypeError, ValueError):
        raw = repr(portable)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _iso(clock) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock()))


def _same_plan(left: Any, right: Any) -> bool:
    """Canonical JSON equality: key order and formatting never count as a change."""
    def canon(value: Any) -> Optional[str]:
        try:
            return json.dumps(value, sort_keys=True, ensure_ascii=False,
                              separators=(",", ":"))
        except (TypeError, ValueError):
            return None
    a, b = canon(left), canon(right)
    return a is not None and a == b


class RehearsalPlanStore:
    """One instance per app; the asyncio.Lock protects read-compare-write per store.

    Blocking IO runs in a worker thread. os.replace makes every reader see either
    the previous complete record or the new complete record, never a half file.
    """

    def __init__(self, root=None, *, clock=None, max_bytes: int = MAX_PLAN_BYTES):
        self.root = Path(root) if root else _default_root()
        self._clock = clock or time.time
        self._max_bytes = max_bytes
        self._lock = asyncio.Lock()

    def path_for(self, rundown_id: str) -> Path:
        # rundown_id was validated by the caller; the join stays inside root
        # because the charset excludes "/", "\\" and NUL.
        return self.root / (rundown_id + ".json")

    def _load_sync(self, rundown_id: str) -> Optional[Dict[str, Any]]:
        path = self.path_for(rundown_id)
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        try:
            record = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            raise PlanCorrupt(rundown_id) from None
        version = record.get("version") if isinstance(record, dict) else None
        if (not isinstance(record, dict)
                or not isinstance(record.get("plan"), dict)
                or not isinstance(version, int) or isinstance(version, bool)
                or version < 1
                or record.get("rundown_id") != rundown_id):
            # Never adopt a file this module did not write; a silent null would
            # let the next PUT v0 overwrite the only copy of a damaged record.
            raise PlanCorrupt(rundown_id)
        return record

    def _write_sync(self, rundown_id: str, record: Dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(record, ensure_ascii=False, indent=2).encode("utf-8")
        path = self.path_for(rundown_id)
        fd, tmp_name = tempfile.mkstemp(prefix=rundown_id + ".", suffix=".tmp",
                                        dir=str(self.root))
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp_name, 0o600)
            os.replace(tmp_name, path)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    async def load(self, rundown_id: str,
                   meeting_key: Optional[str] = None) -> Optional[Dict[str, Any]]:
        async with self._lock:
            record = await asyncio.to_thread(self._load_sync, rundown_id)
        if record is None:
            return None
        if meeting_key is not None and record.get("meeting_key") != meeting_key:
            return None
        return record

    def _latest_sync(self) -> Optional[Dict[str, Any]]:
        """最新保存的一份节目单（按 updated_at，再按文件 mtime）。损坏文件跳过。"""
        try:
            paths = list(self.root.glob("*.json"))
        except OSError:
            return None
        best: Optional[Dict[str, Any]] = None
        best_key = None
        for path in paths:
            rid = path.stem
            if not valid_rundown_id(rid):
                continue
            try:
                record = self._load_sync(rid)
                mtime = path.stat().st_mtime
            except (PlanCorrupt, OSError):
                continue
            if not isinstance(record, dict):
                continue
            key = (str(record.get("updated_at") or ""), float(mtime))
            if best_key is None or key > best_key:
                best, best_key = record, key
        return best

    async def latest(self) -> Optional[Dict[str, Any]]:
        async with self._lock:
            return await asyncio.to_thread(self._latest_sync)

    def _list_sync(self, limit: int = 20) -> List[Dict[str, Any]]:
        """最近保存的节目单摘要（不含完整 plan），供主页开会前选择。损坏文件跳过。"""
        try:
            paths = list(self.root.glob("*.json"))
        except OSError:
            return []
        items: List[tuple] = []
        for path in paths:
            rid = path.stem
            if not valid_rundown_id(rid) or rid.startswith("mtg-"):
                continue
            try:
                record = self._load_sync(rid)
                mtime = path.stat().st_mtime
            except (PlanCorrupt, OSError):
                continue
            if not isinstance(record, dict):
                continue
            plan = record.get("plan") if isinstance(record.get("plan"), dict) else {}
            cues = plan.get("cues") if isinstance(plan.get("cues"), list) else []
            notes = plan.get("notes") if isinstance(plan.get("notes"), dict) else {}
            first = cues[0] if cues and isinstance(cues[0], dict) else {}
            saved_title = str(record.get("title") or "").strip()[:MAX_TITLE_LEN]
            notes_title = str(notes.get("title") or notes.get("theme") or "").strip()[:MAX_TITLE_LEN]
            title = saved_title or notes_title or str(first.get("title") or "").strip()[:80]
            items.append((
                (str(record.get("updated_at") or ""), float(mtime)),
                _plan_fingerprint(plan),
                {
                    "rundown_id": rid,
                    "version": record.get("version"),
                    "updated_at": record.get("updated_at"),
                    "meeting_key": record.get("meeting_key") or "",
                    "title": title,
                    "has_title": bool(saved_title),
                    "cue_count": len(cues),
                    "first_cue": str(first.get("title") or "").strip()[:80],
                },
            ))
        items.sort(key=lambda item: item[0], reverse=True)
        # 同一会议内容的重复交接（新标签页/重新打开 kickoff 常生成新 rundown id）
        # 只保留最新一条：必须有可信身份（服务端标题或同 meeting_key）且内容相同；
        # 旧记录没有服务端标题，会名只存在本机，不能仅凭模板内容判重复。
        selected = []
        seen = set()
        limit_n = max(1, min(int(limit or 20), 50))
        for _, fingerprint, entry in items:
            if entry.get("has_title") or entry.get("meeting_key"):
                key = (str(entry.get("meeting_key") or ""), entry["title"], fingerprint)
            else:
                key = ("rundown", entry["rundown_id"])
            if key in seen:
                continue
            seen.add(key)
            selected.append(entry)
            if len(selected) >= limit_n:
                break
        return selected

    async def list_recent(self, limit: int = 20) -> List[Dict[str, Any]]:
        async with self._lock:
            return await asyncio.to_thread(self._list_sync, limit)

    async def save(self, *, rundown_id: str, meeting_key: str, actor: str,
                   version: int, plan: Dict[str, Any],
                   title: Optional[str] = None) -> Dict[str, Any]:
        """CAS on version; returns the new record or raises PlanConflict/PlanCorrupt."""
        async with self._lock:
            current = await asyncio.to_thread(self._load_sync, rundown_id)
            existing_title = str(current.get("title") or "") if current else ""
            next_title = existing_title if title is None else title
            next_version = (int(current.get("version") or 0) + 1) if current else 1
            if version != (current.get("version") if current else 0):
                # 同一会议、同一份内容的重发（双窗口 pagehide 兜底、重复点击）不是冲突：
                # 没有任何信息会丢，按幂等接受，返回服务端当前版本且不写盘。
                if (current
                        and str(current.get("meeting_key") or "") == str(meeting_key or "")
                        and _same_plan(current.get("plan"), plan)
                        and existing_title == next_title):
                    return {**current, "idempotent": True}
                raise PlanConflict(current)
            record = {
                "rundown_id": rundown_id,
                "meeting_key": meeting_key,
                "actor": actor,
                "version": next_version,
                "plan": plan,
                "updated_at": _iso(self._clock),
                "updated_by": actor,
            }
            if next_title:
                record["title"] = next_title
            await asyncio.to_thread(self._write_sync, rundown_id, record)
        return record


def _no_store(payload: Dict[str, Any], status: int = 200,
              headers: Optional[Dict[str, str]] = None) -> web.Response:
    merged = {"Cache-Control": "no-store"}
    if headers:
        merged.update(headers)
    return web.json_response(payload, status=status, headers=merged)


def _unauthorized() -> web.Response:
    return _no_store({"code": "unauthorized", "message": "invalid control token"}, 401)


def _bad_request(message: str) -> web.Response:
    return _no_store({"code": "rehearsal_plan_invalid", "message": message}, 400)


def _corrupt() -> web.Response:
    # Explicit 500 rather than a null empty state: an operator must look at the
    # file, and no client may treat a damaged record as "no plan yet".
    return _no_store({"code": "rehearsal_plan_corrupt",
                      "message": "节目单存储文件损坏，请检查 meeting_host/rehearsal/。"}, 500)


def _unavailable() -> web.Response:
    return _no_store({"code": "rehearsal_plan_unavailable",
                      "message": "节目单存储暂不可用，请重试。"}, 503)


def _plan_bytes(plan: Dict[str, Any]) -> Optional[int]:
    try:
        return len(json.dumps(plan, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    except (TypeError, ValueError):
        return None


# Reuse this installation's exact store and authorization check for isolated
# programme-voice previews. No new route and no live meeting lookup.
REHEARSAL_READER = web.AppKey("rehearsal_reader", tuple)


def setup_rehearsal_plan_routes(app: web.Application, authorized, *,
                                root=None, clock=None) -> RehearsalPlanStore:
    """Register GET/PUT on ``/api/show/rehearsal-plan`` (plus explicit 405 guards).

    ``authorized`` has the ``show_routes._authorized(request)`` signature; an
    unconfigured token installation yields a no-op allow (same as other routes).
    """
    store = RehearsalPlanStore(root, clock=clock)
    app[REHEARSAL_READER] = (store, authorized)

    async def get_plan(request: web.Request) -> web.Response:
        if not authorized(request):
            return _unauthorized()
        rundown_id = request.query.get("rundown_id", "")
        if not rundown_id and request.query.get("list") in ("1", "true"):
            try:
                plans = await store.list_recent(20)
            except OSError:
                logger.warning("[REHEARSAL] plan list read failed", exc_info=True)
                return _unavailable()
            return _no_store({"plans": plans})
        if not rundown_id and request.query.get("latest") in ("1", "true"):
            try:
                record = await store.latest()
            except OSError:
                logger.warning("[REHEARSAL] latest plan read failed", exc_info=True)
                return _unavailable()
            if record is None:
                return _no_store({"plan": None, "version": 0})
            logger.info("[REHEARSAL] latest plan read rundown=%s version=%s",
                        record.get("rundown_id"), record.get("version"))
            return _no_store({"plan": record, "version": record["version"]})
        if not valid_rundown_id(rundown_id):
            return _bad_request("rundown_id 缺失或不合法（1-64 位字母数字 ._: -）。")
        meeting_key = request.query.get("meeting_key")
        if meeting_key is not None and not valid_meeting_key(meeting_key):
            return _bad_request("meeting_key 不合法（不超过 128 个非空白字符）。")
        try:
            record = await store.load(rundown_id, meeting_key)
        except PlanCorrupt:
            logger.warning("[REHEARSAL] plan corrupt rundown=%s", rundown_id)
            return _corrupt()
        except OSError:
            logger.warning("[REHEARSAL] plan read failed rundown=%s", rundown_id, exc_info=True)
            return _unavailable()
        if record is None:
            return _no_store({"plan": None, "version": 0})
        logger.info("[REHEARSAL] plan read rundown=%s version=%s meeting_key=%s",
                    rundown_id, record.get("version"),
                    "set" if record.get("meeting_key") else "empty")
        return _no_store({"plan": record, "version": record["version"]})

    async def put_plan(request: web.Request) -> web.Response:
        if not authorized(request):
            return _unauthorized()
        try:
            body = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
            return _bad_request("请求体必须是 JSON 对象。")
        if not isinstance(body, dict):
            return _bad_request("请求体必须是 JSON 对象。")

        rundown_id = body.get("rundown_id")
        if not valid_rundown_id(rundown_id):
            return _bad_request("rundown_id 缺失或不合法（1-64 位字母数字 ._: -）。")

        meeting_key = body.get("meeting_key")
        if meeting_key is None:
            meeting_key = ""
        if not valid_meeting_key(meeting_key):
            return _bad_request("meeting_key 不合法（不超过 128 个非空白字符）。")

        try:
            title = clean_title(body.get("title")) if "title" in body else None
        except ValueError:
            return _bad_request("title 必须是不超过 80 个字符的可打印文本。")

        actor = body.get("actor")
        if not valid_actor(actor):
            return _bad_request("actor 缺失或超过 64 个字符。")
        actor = actor.strip()

        version = body.get("version")
        if not isinstance(version, int) or isinstance(version, bool) or version < 0:
            return _bad_request("version 必须是非负整数。")

        plan = body.get("plan")
        if not isinstance(plan, dict):
            return _bad_request("plan 必须是 JSON 对象。")
        size = _plan_bytes(plan)
        if size is None:
            return _bad_request("plan 无法序列化。")
        if size > MAX_PLAN_BYTES:
            return _bad_request("节目单过大（最大 512 KB）。")

        try:
            record = await store.save(rundown_id=rundown_id, meeting_key=meeting_key,
                                      actor=actor, version=version, plan=plan, title=title)
        except PlanConflict as conflict:
            current = conflict.current
            logger.info("[REHEARSAL] plan conflict rundown=%s client=%s current=%s",
                        rundown_id, version, conflict.current_version)
            return _no_store({"message": "节目单已被更新",
                              "code": "rehearsal_plan_conflict",
                              "current_version": conflict.current_version,
                              "updated_at": current.get("updated_at"),
                              "updated_by": current.get("updated_by") or current.get("actor") or "",
                              "meeting_key": current.get("meeting_key") or ""}, 409)
        except PlanCorrupt:
            logger.warning("[REHEARSAL] plan corrupt rundown=%s", rundown_id)
            return _corrupt()
        except OSError:
            logger.warning("[REHEARSAL] plan write failed rundown=%s", rundown_id, exc_info=True)
            return _unavailable()

        if record.get("idempotent"):
            # 同内容重发：没有写盘，版本不变。页面按 200 处理，不弹冲突横幅。
            logger.info("[REHEARSAL] plan unchanged rundown=%s client=%s current=%s",
                        rundown_id, version, record["version"])
            return _no_store({"version": record["version"],
                              "updated_at": record["updated_at"],
                              "idempotent": True})

        logger.info("[REHEARSAL] plan saved rundown=%s version=%s actor_len=%s bytes=%s",
                    rundown_id, record["version"], len(actor), size)
        return _no_store({"version": record["version"], "updated_at": record["updated_at"]})

    async def method_not_allowed(request: web.Request) -> web.Response:
        # aiohttp root static("/") is a prefix resource: an exact-path-only GET/PUT
        # resource does not stop it, so POST/DELETE would fall through to static.
        # Registering explicit guards keeps 405 (not 404) and a truthful Allow.
        return _no_store({"message": "节目单接口只支持 GET 与 PUT。"}, 405,
                         {"Allow": "GET, PUT"})

    app.router.add_get("/api/show/rehearsal-plan", get_plan)
    app.router.add_put("/api/show/rehearsal-plan", put_plan)
    app.router.add_post("/api/show/rehearsal-plan", method_not_allowed)
    app.router.add_patch("/api/show/rehearsal-plan", method_not_allowed)
    app.router.add_delete("/api/show/rehearsal-plan", method_not_allowed)
    return store
