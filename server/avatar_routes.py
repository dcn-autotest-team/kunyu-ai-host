###############################################################################
#  Avatar 相关 API 路由 —— 形象生成任务 与 形象管理（avatars）
#
#  生成任务：/api/avatar/task*（触发各模型的 genavatar 生成形象数据）。
#  形象管理：SQLite 元数据 CRUD + 创建时触发生成任务 + 缩略图地址/图片服务。
###############################################################################

import asyncio
import os
import json
import re
import uuid
import shutil
from pathlib import Path
from urllib.parse import quote

from aiohttp import web

from server import admin_db
from server.avatar_paths import avatar_directory
from server.task_manager import task_manager
from utils.logger import logger


# ─── 通用工具 ──────────────────────────────────────────────────────────────

def json_ok(data=None):
    body = {"code": 0, "msg": "ok"}
    if data is not None:
        body["data"] = data
    return web.Response(
        content_type="application/json",
        text=json.dumps(body, ensure_ascii=False),
    )


def json_error(msg: str, code: int = -1, status: int = 200):
    return web.Response(
        status=status,
        content_type="application/json",
        text=json.dumps({"code": code, "msg": str(msg)}, ensure_ascii=False),
    )


def _data_path(request):
    opt = request.app.get("opt")
    return getattr(opt, 'data_path', './data') if opt else './data'


def _avatars_root(request):
    return os.path.abspath(os.path.join(_data_path(request), 'avatars'))


# ─── 形象生成任务 ──────────────────────────────────────────────────────────

async def save_uploaded_part(part, temp_dir):
    """把 multipart 文件字段落盘到临时目录，返回文件路径"""
    filename = os.path.basename(part.filename or 'upload')
    os.makedirs(temp_dir, exist_ok=True)
    suffix = Path(filename).suffix
    if not re.fullmatch(r"\.[A-Za-z0-9]{1,10}", suffix):
        suffix = ""
    path = Path(temp_dir) / f"{uuid.uuid4()}{suffix}"
    max_bytes = 100 * 1024**2
    try:
        with path.open("xb") as f:
            while chunk := await part.read_chunk():
                size = f.tell() + len(chunk)
                if size > max_bytes:
                    raise web.HTTPRequestEntityTooLarge(max_size=max_bytes, actual_size=size)
                f.write(chunk)
    except (Exception, asyncio.CancelledError):
        path.unlink(missing_ok=True)
        raise
    return path


async def read_task_params(request):
    """
    解析生成任务参数：支持 multipart 上传（video_file）或 JSON 请求体。
    返回参数字典，上传的视频已落盘为路径。
    """
    video_path = None
    if request.content_type == 'multipart/form-data':
        reader = await request.multipart()
        params = {}
        temp_dir = os.path.join(_data_path(request), "tmp")
        field_bytes = 0

        try:
            while (part := await reader.next()) is not None:
                if part.name == 'video_file':
                    if video_path is not None:
                        raise ValueError("only one video_file is allowed")
                    video_path = await save_uploaded_part(part, temp_dir)
                else:
                    raw = bytearray()
                    field_bytes += len(part.name or "") + 1
                    while chunk := await part.read_chunk():
                        field_bytes += len(chunk)
                        if field_bytes > 65536:
                            raise ValueError("avatar task fields are too large")
                        raw.extend(chunk)
                    if field_bytes > 65536 or part.headers.get("Content-Encoding"):
                        raise ValueError("invalid avatar task field")
                    value = part.decode(bytes(raw))
                    if len(value) > 65536:
                        raise ValueError("avatar task field is too large")
                    params[part.name] = value.decode(part.get_charset(default="utf-8"))
        except (Exception, asyncio.CancelledError):
            if video_path is not None:
                video_path.unlink(missing_ok=True)
            raise

        if video_path:
            params['video_path'] = str(video_path)
    else:
        params = await request.json()

    return params, video_path


def build_task_spec(request, params):
    """
    校验任务参数并构建 task_manager.add_task 所需的配置。
    返回 {model_type, avatar_id, task_params, task_id, notify_url}；参数非法时抛 ValueError。
    """
    if not isinstance(params, dict):
        raise ValueError("expected a JSON object")
    # multipart 表单里字段名可能是 model 或 model_type
    model_type = params.get('model') or params.get('model_type')
    avatar_id = params.get('avatar_id')

    if not model_type or not avatar_id:
        raise ValueError("model and avatar_id are required")
    if model_type not in ("musetalk", "wav2lip"):
        raise ValueError("unsupported avatar generation model")
    avatar_directory(_avatars_root(request), avatar_id)

    if not params.get('video_path'):
        raise ValueError("video_file or video_path is required")

    data_path = _data_path(request)

    video_path = params['video_path']
    if not os.path.isabs(video_path):
        video_path = os.path.join(data_path, video_path)

    task_params = {
        "video_path": video_path,
        "save_path": os.path.join(data_path, 'avatars'),
        "img_size": int(params.get('img_size', 256)),
        "nosmooth": params.get('nosmooth', 'false').lower() == 'true' if isinstance(params.get('nosmooth'), str) else params.get('nosmooth', False),
        "bbox_shift": int(params.get('bbox_shift', 0)),
        "extra_margin": int(params.get('extra_margin', 10)),
        "parsing_mode": params.get('parsing_mode', 'jaw'),
        "version": params.get('version', 'v15'),
        "face_det_batch_size": int(params.get('face_det_batch_size', 16)),
    }

    # Handle pads string "0 10 0 0"
    pads_str = params.get('pads', "0 10 0 0")
    if isinstance(pads_str, str):
        task_params['pads'] = [int(x) for x in pads_str.split()]
    else:
        task_params['pads'] = pads_str

    return {
        "model_type": model_type,
        "avatar_id": avatar_id,
        "task_params": task_params,
        "task_id": params.get('task_id'),
        "notify_url": params.get('notifyurl'),
    }


async def create_avatar_task(request):
    """
    POST /api/avatar/task
    Parameters: model, avatar_id, video_file (upload), video_path (local), ...
    """
    upload = None
    try:
        params, upload = await read_task_params(request)
        spec = build_task_spec(request, params)
        if upload is not None:
            spec['task_params']['uploaded_video_path'] = str(upload)

        task_id = task_manager.add_task(
            spec['model_type'], spec['avatar_id'], spec['task_params'],
            task_id=spec['task_id'], notify_url=spec['notify_url'],
        )
        upload = None
        return json_ok(data={"task_id": task_id})

    except ValueError as e:
        return json_error(str(e), status=400)
    except web.HTTPException:
        raise
    except Exception as e:
        logger.exception("create_avatar_task error:")
        return json_error(str(e))
    finally:
        if upload is not None:
            upload.unlink(missing_ok=True)


async def get_avatar_task_status(request):
    """
    GET /api/avatar/task/{task_id}
    """
    task_id = request.match_info.get('task_id')
    task = task_manager.get_task(task_id)
    if not task:
        return json_error("Task not found", code=404, status=404)

    return json_ok(data=task.to_dict())


async def list_avatar_tasks(request):
    """
    GET /api/avatar/tasks
    """
    tasks = task_manager.list_tasks()
    return json_ok(data={"tasks": tasks})


async def delete_avatar_task(request):
    """
    DELETE /api/avatar/task/{task_id}
    """
    task_id = request.match_info.get('task_id')
    success, msg = task_manager.delete_task(task_id)
    if not success:
        return json_error(msg)
    return json_ok(data={"msg": msg})


# ─── 形象管理 ──────────────────────────────────────────────────────────────

def _sync_avatars_from_disk(request):
    """把 data/avatars 下已存在但数据库没有记录的形象补登记为 completed。"""
    root = _avatars_root(request)
    if not os.path.isdir(root):
        return
    known = {a['avatar_id'] for a in admin_db.list_avatars()}
    # 通过 /avatar.html 等入口发起、仍在生成中的任务，按真实状态登记
    running = {}
    for t in task_manager.list_tasks():
        if t['status'] in ('pending', 'running'):
            running.setdefault(t['avatar_id'], t['status'])

    for name in os.listdir(root):
        if name.startswith('.') or name in known:
            continue
        if not os.path.isdir(os.path.join(root, name)):
            continue
        admin_db.upsert_avatar(name, name=name, status=running.get(name, 'completed'))
        logger.info("Registered existing avatar into admin db: %s", name)


def _thumbnail_rel_path(avatar_dir):
    """返回可用的缩略图相对路径：优先 thumbnail.jpg，回退首帧；都没有时返回 None。"""
    candidates = (
        'thumbnail.jpg',
        os.path.join('full_imgs', '00000000.png'),
        os.path.join('full_imgs', '00000000.jpg'),
        os.path.join('full_imgs', '00000001.jpg'),
    )
    for rel in candidates:
        if os.path.isfile(os.path.join(avatar_dir, rel)):
            return rel
    return None


def _avatar_available(avatar_dir):
    """A completed avatar is only usable when its data directory exists and is non-empty.

    Metadata can outlive the on-disk model data (manual cleanup, failed copy,
    moved volume). Surfacing that here keeps the UI from offering a broken
    avatar and keeps the API honest about what can actually be rendered.
    """
    try:
        if not os.path.isdir(avatar_dir):
            return False
        with os.scandir(avatar_dir) as entries:
            return any(True for _ in entries)
    except OSError:
        return False


async def list_avatars(request):
    """GET /api/avatar —— 返回全部形象元数据，thumbnail 为缩略图接口的完整地址。"""
    try:
        _sync_avatars_from_disk(request)
        avatars_root = _avatars_root(request)
        origin = str(request.url.origin())
        avatars = admin_db.list_avatars()
        for item in avatars:
            avatar_id = item.get('avatar_id') or ''
            avatar_dir = os.path.abspath(os.path.join(avatars_root, avatar_id))
            available = bool(
                avatar_id
                and avatar_dir.startswith(avatars_root + os.sep)
                and _avatar_available(avatar_dir)
            )
            item['available'] = available
            if item.get('status') == 'completed' and not available:
                item['status_note'] = '形象数据目录缺失，无法用于会议'
            if (available and _thumbnail_rel_path(avatar_dir)):
                item['thumbnail'] = (
                    f"{origin}/api/avatar/{quote(avatar_id, safe='')}/thumbnail"
                )
            else:
                item['thumbnail'] = ''
        return json_ok(data={"avatars": avatars})
    except Exception as e:
        logger.exception("list_avatars error:")
        return json_error(str(e))


async def create_avatar(request):
    """
    POST /api/avatar —— 新增形象元数据，并触发形象生成任务（等价于内部调用 create_avatar_task）。
    支持 multipart 上传视频（video_file 等）或 JSON；带视频时 status 置为 pending。
    """
    upload = None
    try:
        params, upload = await read_task_params(request)
        if not isinstance(params, dict):
            return json_error("expected a JSON object", status=400)
        avatar_id = params.get('avatar_id')
        avatar_directory(_avatars_root(request), avatar_id)

        model_type = params.get('model') or params.get('model_type') or ''
        task_id = None

        if params.get('video_path'):
            spec = build_task_spec(request, params)
            if upload is not None:
                spec['task_params']['uploaded_video_path'] = str(upload)
            task_id = task_manager.add_task(
                spec['model_type'], spec['avatar_id'], spec['task_params'],
                task_id=spec['task_id'], notify_url=spec['notify_url'],
                metadata={"name": params.get("name"), "description": params.get("description")},
            )
            upload = None
        else:
            admin_db.upsert_avatar(
                avatar_id,
                name=params.get('name'),
                description=params.get('description'),
                model_type=model_type,
            )

        return json_ok(data={"avatar_id": avatar_id, "task_id": task_id})
    except ValueError as e:
        return json_error(str(e), status=400)
    except web.HTTPException:
        raise
    except Exception as e:
        logger.exception("create_avatar error:")
        return json_error(str(e))
    finally:
        if upload is not None:
            upload.unlink(missing_ok=True)


async def update_avatar(request):
    """PUT /api/avatar/{avatar_id} —— 仅更新名称与描述。"""
    try:
        avatar_id = request.match_info.get('avatar_id')
        avatar_directory(_avatars_root(request), avatar_id)

        params = await request.json()
        admin_db.upsert_avatar(
            avatar_id,
            name=params.get('name'),
            description=params.get('description'),
        )
        return json_ok(data={"avatar_id": avatar_id})
    except ValueError as e:
        return json_error(str(e), status=400)
    except Exception as e:
        logger.exception("update_avatar error:")
        return json_error(str(e))


async def delete_avatar(request):
    """DELETE /api/avatar/{avatar_id} —— 删除元数据与 data/avatars/<id> 目录。"""
    try:
        avatar_id = request.match_info.get('avatar_id')
        if not avatar_id:
            return json_error("avatar_id is required", status=400)

        avatar_dir = avatar_directory(_avatars_root(request), avatar_id)
        if any(t["avatar_id"] == avatar_id and t["status"] in ("pending", "running")
               for t in task_manager.list_tasks()):
            return json_error("avatar generation is in progress", status=409)

        if os.path.isdir(avatar_dir):
            shutil.rmtree(avatar_dir)
            logger.info(f"Avatar data deleted: {avatar_id}, path={avatar_dir}")

        admin_db.delete_avatar(avatar_id)
        return json_ok(data={"msg": f"Avatar {avatar_id} deleted"})
    except ValueError as e:
        return json_error(str(e), status=400)
    except Exception as e:
        logger.exception("delete_avatar error:")
        return json_error(str(e))


async def get_avatar_thumbnail(request):
    """GET /api/avatar/{avatar_id}/thumbnail —— 返回缩略图，回退首帧。"""
    try:
        avatar_id = request.match_info.get('avatar_id')
        avatar_dir = avatar_directory(_avatars_root(request), avatar_id)

        rel = _thumbnail_rel_path(avatar_dir)
        if not rel:
            return json_error("Thumbnail not found", code=404, status=404)

        return web.FileResponse(
            os.path.join(avatar_dir, rel),
            headers={'Cache-Control': 'no-store'},
        )
    except ValueError as e:
        return json_error(str(e), status=400)
    except Exception as e:
        logger.exception("get_avatar_thumbnail error:")
        return json_error(str(e))


# ─── 路由注册 ──────────────────────────────────────────────────────────────

def _mark_stale_avatars_failed():
    """把上次进程遗留的 pending/running 记录标记为 failed。

    生成任务只存在于内存里的 task_manager，进程重启后任务线程已经消失；
    如果数据库还留着 pending/running，管理页会永远显示「生成中」且无法恢复。
    启动时执行一次即可，不参与请求路径，避免和新建任务并发。
    """
    try:
        active = {t['avatar_id'] for t in task_manager.list_tasks()
                  if t['status'] in ('pending', 'running')}
        stale = [a for a in admin_db.list_avatars()
                 if a.get('status') in ('pending', 'running')
                 and a.get('avatar_id') not in active]
        for item in stale:
            admin_db.update_avatar_status(item['avatar_id'], 'failed')
            logger.warning("Marked stale avatar task as failed after restart: %s",
                           item['avatar_id'])
        return len(stale)
    except Exception:
        logger.exception("Failed to reconcile stale avatar statuses:")
        return 0


def setup_avatar_routes(app):
    # 进程重启后内存任务已丢失，先把遗留状态收敛掉
    _mark_stale_avatars_failed()

    # 形象生成任务（字面路径先于 {avatar_id} 动态路径注册）
    app.router.add_post("/api/avatar/task", create_avatar_task)
    app.router.add_get("/api/avatar/task/{task_id}", get_avatar_task_status)
    app.router.add_delete("/api/avatar/task/{task_id}", delete_avatar_task)
    app.router.add_get("/api/avatar/tasks", list_avatar_tasks)

    # 形象管理
    app.router.add_get("/api/avatar", list_avatars)
    app.router.add_post("/api/avatar", create_avatar)
    app.router.add_put("/api/avatar/{avatar_id}", update_avatar)
    app.router.add_delete("/api/avatar/{avatar_id}", delete_avatar)
    app.router.add_get("/api/avatar/{avatar_id}/thumbnail", get_avatar_thumbnail)
