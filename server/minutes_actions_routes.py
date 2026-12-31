"""Action-item API for finished minutes (#326 / #390).

    GET   /api/host/minutes/actions?meeting_key=…          JSON rows (exact)
    GET   /api/host/minutes/actions?meeting_id=…[&file=…]  legacy read paths
    PATCH /api/host/minutes/actions                        requires meeting_key
    GET   /api/host/minutes/actions.csv?meeting_key=…      RFC4180 export

Writes are addressed only by exact `meeting_key` (#390): a shared `meeting_id`
never decides which meeting is edited. `GET` accepts `meeting_key` for exact
reads while keeping `meeting_id`/`file` for old callers. When both are sent,
the server rejects a mismatched pair with 409.

State lives in `minutes_docs.doc_json["actions_json"]` (see
`host/minutes/actions.py`); no new table and no new column.
"""
from __future__ import annotations

import asyncio
import logging
import re

from aiohttp import web

from host.minutes import actions as minute_actions

logger = logging.getLogger(__name__)

MINUTES_ACTIONS_DB = web.AppKey("minutes_actions_db", object)
_NO_STORE = {"Cache-Control": "no-store"}
_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,64}")


def _error(exc: minute_actions.ActionError) -> web.Response:
    return web.json_response(
        {"code": exc.code, "message": exc.message},
        status=exc.status, headers=_NO_STORE,
    )


def _db_path(request):
    path = request.app.get(MINUTES_ACTIONS_DB)
    return str(path) if path else None


def _query_meeting_id(request) -> str:
    return minute_actions.normalize_meeting_id(request.query.get("meeting_id"))


def _query_meeting_key(request):
    raw = request.query.get("meeting_key")
    if raw is None:
        return None
    return minute_actions.normalize_meeting_key(raw)


def _query_file(request):
    """Optional `file=`: absent keeps the legacy path, empty/invalid is 400."""
    return minute_actions.normalize_minutes_file(request.query.get("file"))


async def actions_list(request):
    """GET 待办列表：原文/负责人/截止/状态，供前端表格渲染。"""
    try:
        meeting_key = _query_meeting_key(request)
        if meeting_key is not None:
            raw_id = request.query.get("meeting_id")
            meeting_id = (minute_actions.normalize_meeting_id(raw_id)
                          if raw_id is not None and raw_id.strip() else "")
        else:
            meeting_id = _query_meeting_id(request)
        file_name = _query_file(request)
        meeting_key, rows = await asyncio.to_thread(
            minute_actions.load_actions, _db_path(request), meeting_id,
            file_name=file_name, meeting_key=meeting_key)
    except minute_actions.ActionError as exc:
        return _error(exc)
    except Exception:  # noqa: BLE001 - DB 异常统一 500，不泄露路径
        logger.exception("[MINUTES] actions list failed")
        return web.json_response(
            {"code": "internal", "message": "读取待办失败"},
            status=500, headers=_NO_STORE,
        )
    return web.json_response({"code": 0, "data": {
        "meeting_id": meeting_id, "meeting_key": meeting_key, "actions": rows,
    }}, headers=_NO_STORE)


async def actions_patch(request):
    """PATCH 待办：按 meeting_key + item_id/行号更新 owner/due/status。"""
    try:
        params = await request.json()
    except Exception:  # noqa: BLE001 - 非法 JSON 不进入业务
        return web.json_response(
            {"code": "invalid", "message": "invalid JSON"},
            status=400, headers=_NO_STORE,
        )
    if not isinstance(params, dict):
        return web.json_response(
            {"code": "invalid", "message": "请求体需为 JSON 对象"},
            status=400, headers=_NO_STORE,
        )
    try:
        meeting_key = minute_actions.normalize_meeting_key(params.get("meeting_key"))
        raw_id = params.get("meeting_id")
        meeting_id = (minute_actions.normalize_meeting_id(raw_id)
                      if raw_id is not None and str(raw_id).strip() else "")
        file_name = minute_actions.normalize_minutes_file(params.get("file"))
        item_id = params.get("item_id")
        if item_id is not None and (not isinstance(item_id, str) or not item_id):
            raise minute_actions.ActionError("invalid", "item_id 需为非空字符串", 400)
        index = params.get("index")
        if index is not None and (isinstance(index, bool) or not isinstance(index, int)):
            raise minute_actions.ActionError("invalid", "index 需为整数", 400)
        if item_id and index is not None:
            raise minute_actions.ActionError("invalid", "item_id 与 index 二选一", 400)
        if not item_id and index is None:
            raise minute_actions.ActionError("invalid", "需要 item_id 或 index", 400)
        fields = {key: params[key] for key in ("owner", "due", "status")
                  if key in params}
        result = await asyncio.to_thread(
            minute_actions.patch_action,
            _db_path(request), meeting_id, item_id, index, fields,
            file_name=file_name, meeting_key=meeting_key,
        )
    except minute_actions.ActionError as exc:
        return _error(exc)
    except Exception:  # noqa: BLE001 - DB 异常统一 500，不泄露路径
        logger.exception("[MINUTES] actions patch failed")
        return web.json_response(
            {"code": "internal", "message": "更新待办失败"},
            status=500, headers=_NO_STORE,
        )
    return web.json_response({"code": 0, "data": result}, headers=_NO_STORE)


async def actions_csv(request):
    """GET 待办 CSV：表头 + 每条一行；0 条待办时只返回表头。"""
    try:
        meeting_key = _query_meeting_key(request)
        if meeting_key is not None:
            raw_id = request.query.get("meeting_id")
            meeting_id = (minute_actions.normalize_meeting_id(raw_id)
                          if raw_id is not None and raw_id.strip() else "")
        else:
            meeting_id = _query_meeting_id(request)
        file_name = _query_file(request)
        meeting_key, rows = await asyncio.to_thread(
            minute_actions.load_actions, _db_path(request), meeting_id,
            file_name=file_name, meeting_key=meeting_key)
    except minute_actions.ActionError as exc:
        return _error(exc)
    except Exception:  # noqa: BLE001 - DB 异常统一 500，不泄露路径
        logger.exception("[MINUTES] actions csv failed")
        return web.json_response(
            {"code": "internal", "message": "导出待办失败"},
            status=500, headers=_NO_STORE,
        )
    body = minute_actions.render_actions_csv(rows)
    ident = meeting_id or (meeting_key or "")
    name = ident if _ID_RE.fullmatch(ident) else "minutes"
    return web.Response(
        text=body,
        content_type="text/csv",
        charset="utf-8",
        headers={
            **_NO_STORE,
            "Content-Disposition": f'attachment; filename="minutes-actions-{name}.csv"',
            "X-Kunyu-Export-Rows": str(len(rows)),
        },
    )


def setup_minutes_actions_routes(app: web.Application, *, db_path=None) -> None:
    """注册待办接口；``db_path`` 供测试/隔离实例指定临时库。"""
    app[MINUTES_ACTIONS_DB] = db_path
    app.router.add_route("GET", "/api/host/minutes/actions", actions_list)
    app.router.add_route("GET", "/api/host/minutes/actions.csv", actions_csv)
    app.router.add_route("PATCH", "/api/host/minutes/actions", actions_patch)
