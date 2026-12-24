###############################################################################
#  Avatar 相关 API 路由 —— 形象生成任务 与 形象管理（avatars）
#
#  生成任务：/api/avatar/task*（触发各模型的 genavatar 生成形象数据）。
#  形象管理：SQLite 元数据 CRUD + 创建时触发生成任务 + 缩略图地址/图片服务。
###############################################################################

import asyncio
import ipaddress
import os
import json
import re
import socket
import subprocess
import time
import uuid
import shutil
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit

import aiohttp
from aiohttp import web

from server import admin_db, programme_routes, programme_state
from server.avatar_paths import avatar_directory
from server.avatar_posters import make_stage
from server.task_manager import task_manager
from utils.logger import logger
from utils.storage import data_root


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
        text=json.dumps({"code": code, "msg": str(msg), "message": str(msg)},
                        ensure_ascii=False),
    )


def _data_path(request):
    opt = request.app.get("opt")
    return str(data_root(getattr(opt, "data_path", "./data")))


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


def _validate_notify_url(raw):
    """Allow only public http(s) callback URLs (blocks loopback/private SSRF)."""
    if raw is None:
        return None
    value = str(raw).strip()
    if not value:
        return None
    if len(value) > 2048:
        raise ValueError("notifyurl is too long")
    parsed = urlsplit(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("notifyurl must be an http(s) URL")
    if parsed.username or parsed.password:
        raise ValueError("notifyurl must not contain credentials")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError as exc:
        raise ValueError("notifyurl has an invalid port") from exc
    try:
        infos = socket.getaddrinfo(parsed.hostname, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError("notifyurl host cannot be resolved") from exc
    if not infos:
        raise ValueError("notifyurl host cannot be resolved")
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            raise ValueError("notifyurl host is invalid") from None
        if (not ip.is_global or ip.is_private or ip.is_loopback
                or ip.is_link_local or ip.is_multicast or ip.is_unspecified
                or ip.is_reserved):
            raise ValueError("notifyurl must point to a public address")
    return value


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
    raw_video = params['video_path']
    if not isinstance(raw_video, str) or "\x00" in raw_video:
        raise ValueError("video_path is invalid")
    upload_root = os.path.realpath(os.path.join(data_path, "tmp"))
    candidate = raw_video if os.path.isabs(raw_video) else os.path.join(data_path, raw_video)
    resolved = os.path.realpath(candidate)
    if os.path.commonpath([upload_root, resolved]) != upload_root:
        raise ValueError("video_path must be inside the server upload directory")
    video_path = resolved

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
        "notify_url": _validate_notify_url(params.get('notifyurl')),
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
        return json_error("服务暂时不可用", status=500)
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


def _poster_rel_path(avatar_dir):
    """形象管理页用的 4:5 竖版展示图；没有时返回 None。"""
    rel = 'poster.jpg'
    return rel if os.path.isfile(os.path.join(avatar_dir, rel)) else None


def _stage_rel_path(avatar_dir):
    """编辑台用的 16:9 舞台展示图；没有时返回 None。"""
    rel = 'stage.jpg'
    return rel if os.path.isfile(os.path.join(avatar_dir, rel)) else None


async def list_avatars(request):
    """GET /api/avatar —— 返回全部形象元数据，thumbnail/poster 为图片接口的完整地址。"""
    try:
        _sync_avatars_from_disk(request)
        avatars_root = _avatars_root(request)
        origin = str(request.url.origin())
        avatars = admin_db.list_avatars()
        app_opt = request.app.get("opt")
        pinned_avatar = ""
        if getattr(app_opt, "model", "") == "remote_m150":
            pinned_avatar = str(getattr(app_opt, "avatar_id", "") or "")
        for item in avatars:
            avatar_id = item.get('avatar_id') or ''
            item["renderable"] = (not pinned_avatar or avatar_id == pinned_avatar)
            item["in_use"] = bool(pinned_avatar and avatar_id == pinned_avatar)
            avatar_dir = os.path.abspath(os.path.join(avatars_root, avatar_id))
            safe_id = quote(avatar_id, safe='')
            item['thumbnail'] = ''
            item['poster'] = ''
            item['stage'] = ''
            if not avatar_id or not avatar_dir.startswith(avatars_root + os.sep):
                continue
            if _thumbnail_rel_path(avatar_dir):
                item['thumbnail'] = f"{origin}/api/avatar/{safe_id}/thumbnail"
                # 首帧存在就能按需生成 16:9 舞台图；第一次请求时落盘，此后走缓存。
                stage_rel = _stage_rel_path(avatar_dir)
                version = int(os.path.getmtime(os.path.join(avatar_dir, stage_rel))) if stage_rel else 0
                query = f"?v={version}" if version else ""
                item['stage'] = f"{origin}/api/avatar/{safe_id}/stage{query}"
            poster_rel = _poster_rel_path(avatar_dir)
            if poster_rel:
                version = int(os.path.getmtime(os.path.join(avatar_dir, poster_rel)))
                item['poster'] = f"{origin}/api/avatar/{safe_id}/poster?v={version}"
        # Browser presenters are not trainable human templates, GPU IDs or upload jobs.
        return json_ok(data={"avatars": avatars, "procedural_presenters": [
            {"id": "a924-glide-b", "name": "T・AI · 小泰", "kind": "procedural-stage"}
        ]})
    except Exception as e:
        logger.exception("list_avatars error:")
        return json_error("服务暂时不可用", status=500)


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
        return json_error("服务暂时不可用", status=500)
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
        return json_error("服务暂时不可用", status=500)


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

        if avatar_dir.is_symlink():
            avatar_dir.unlink()
        elif avatar_dir.is_dir():
            shutil.rmtree(avatar_dir)
            logger.info(f"Avatar data deleted: {avatar_id}, path={avatar_dir}")

        admin_db.delete_avatar(avatar_id)
        return json_ok(data={"msg": f"Avatar {avatar_id} deleted"})
    except ValueError as e:
        return json_error(str(e), status=400)
    except Exception as e:
        logger.exception("delete_avatar error:")
        return json_error("服务暂时不可用", status=500)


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
        return json_error("服务暂时不可用", status=500)


async def get_avatar_poster(request):
    """GET /api/avatar/{avatar_id}/poster —— 4:5 竖版展示图；缺失时回退缩略图。"""
    try:
        avatar_id = request.match_info.get('avatar_id')
        avatar_dir = avatar_directory(_avatars_root(request), avatar_id)

        rel = _poster_rel_path(avatar_dir) or _thumbnail_rel_path(avatar_dir)
        if not rel:
            return json_error("Poster not found", code=404, status=404)

        return web.FileResponse(
            os.path.join(avatar_dir, rel),
            headers={'Cache-Control': 'public, max-age=86400'},
        )
    except ValueError as e:
        return json_error(str(e), status=400)
    except Exception as e:
        logger.exception("get_avatar_poster error:")
        return json_error("服务暂时不可用", status=500)


async def get_avatar_stage(request):
    """GET /api/avatar/{avatar_id}/stage —— 16:9 舞台展示图；缺失时按首帧生成。"""
    try:
        avatar_id = request.match_info.get('avatar_id')
        avatar_dir = avatar_directory(_avatars_root(request), avatar_id)

        rel = _stage_rel_path(avatar_dir)
        if not rel:
            try:
                # make_stage 是 PIL 1080p crop+resize+JPEG 落盘的重 CPU/IO 阻塞调用，
                # 不能直接在事件循环里跑，否则会卡住直播/会议的所有 API。
                await asyncio.to_thread(make_stage, avatar_dir)
            except Exception as e:
                logger.warning("stage generation failed for %s: %s", avatar_id, e)
            rel = _stage_rel_path(avatar_dir)
        # 生成失败时退到竖版海报/缩略图，至少不把待播小窗留空。
        rel = rel or _poster_rel_path(avatar_dir) or _thumbnail_rel_path(avatar_dir)
        if not rel:
            return json_error("Stage not found", code=404, status=404)

        return web.FileResponse(
            os.path.join(avatar_dir, rel),
            headers={'Cache-Control': 'public, max-age=86400'},
        )
    except ValueError as e:
        return json_error(str(e), status=400)
    except Exception as e:
        logger.exception("get_avatar_stage error:")
        return json_error("服务暂时不可用", status=500)


# ─── 路由注册 ──────────────────────────────────────────────────────────────

# ─── 模板在线切换 ────────────────────────────────────────────────────────
# 18830 渲染服务一次只加载一个 MuseTalk 形象；切换需要重启 musetalk-render。
# 这里只允许“无会议”时操作，并在失败时自动回滚配置和渲染服务。

_SWITCH_LOCK = asyncio.Lock()
_APP_ROOT = Path(__file__).resolve().parents[1]
_MUSETALK_AVATARS = Path("/root/musetalk-poc/code/data/avatars")
_CONFIG_PATH = _APP_ROOT / "config.yaml"
_APP_UNIT = Path("/etc/systemd/system/kunyu-app.service")
_RENDER_DROPIN = Path("/etc/systemd/system/musetalk-render.service.d/avatar.conf")
_BACKUP_ROOT = Path("/root/kunyu-backups")
_RENDER_SERVICE = "musetalk-render"


def _avatar_frames(avatar_id: str) -> int:
    try:
        info = json.loads((_MUSETALK_AVATARS / avatar_id / "avatar_info.json").read_text(encoding="utf-8"))
        count = int(info.get("frame_count") or 0)
        if count:
            return count
    except Exception:
        pass
    try:
        return len(list((_MUSETALK_AVATARS / avatar_id / "full_imgs").glob("*.jpg")))
    except Exception:
        return 0


def _ensure_avatar_link(avatar_id: str) -> None:
    target = _MUSETALK_AVATARS / avatar_id
    if not target.is_dir():
        raise ValueError(f"模板包不存在: {avatar_id}")
    link = data_root(_APP_ROOT / "data") / "avatars" / avatar_id
    if link.is_symlink():
        if link.resolve() != target.resolve():
            link.unlink()
            link.symlink_to(target)
    elif link.exists():
        if not link.is_dir():
            raise ValueError(f"形象路径不是目录: {link}")
    else:
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(target)


def _systemctl(*args: str) -> None:
    result = subprocess.run(["systemctl", *args], capture_output=True, text=True, timeout=60)
    if result.returncode != 0:
        raise RuntimeError(
            f"systemctl {' '.join(args)} failed: {(result.stderr or result.stdout).strip()[:240]}"
        )


async def _render_health(render_url: str):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3)) as session:
        async with session.get(render_url.rstrip("/") + "/health") as resp:
            return await resp.json(content_type=None)


async def _wait_render(render_url: str, avatar_id: str, frames: int, timeout: float = 50.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            data = await _render_health(render_url)
            if (data.get("avatar_id") == avatar_id
                    and (not frames or int(data.get("frames") or 0) == frames)):
                return data
        except Exception:
            pass
        await asyncio.sleep(1.0)
    # A reachable renderer on the old avatar is not a successful switch or rollback.
    return None


async def _render_hot_swap(render_url: str, avatar_id: str):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
        async with session.post(render_url.rstrip("/") + "/avatar",
                                json={"avatar_id": avatar_id}) as resp:
            data = await resp.json(content_type=None)
            if resp.status != 200 or not (data or {}).get("ok"):
                raise RuntimeError((data or {}).get("error") or f"HTTP {resp.status}")
            return data


async def _reconnect_stage_after_switch(app) -> dict:
    """形象切换后让舞台页立刻重建媒体会话；返回 stage ack 摘要。

    只在 Show Control 已注册舞台桥时生效（``?show_control=0`` 的旧链路没有
    桥，舞台页仍靠自己的断线/看门狗重连）。失败不影响切换结果。

    切换成功时服务端刚 ``rtc.shutdown()`` 关了所有 WebRTC（含舞台），舞台页
    必须重新建连，否则现场会一直停在旧形象/黑屏直到有人手动切回标签页。
    单次下发若因舞台页正忙/ack 超时被吞，画面就永远不刷新，因此这里做有限次
    重试（最多 3 次，1.5s→3s→6s 退避），ack 成功即停。
    """
    try:
        from server.show_routes import SHOW_STAGE, SHOW_STATE
    except Exception:  # pragma: no cover - 循环导入兜底
        return {}
    bridge = app.get(SHOW_STAGE)
    if bridge is None:
        return {}
    state = app.get(SHOW_STATE)
    if state is not None:
        try:
            snap = state.snapshot() or {}
        except Exception:  # noqa: BLE001
            snap = {}
        avatar = snap.get("avatar") or {}
        stage = snap.get("stage") or {}
        live = (avatar.get("desired") == "connected"
                or bool(stage.get("online") and avatar.get("sessionid")
                        and avatar.get("conn") in ("connected", "connecting")))
        # 没有媒体意图（或舞台离线）时，换形象/音色不应凭空拉起一路媒体。
        if not live:
            return {}
    last_error = ""
    delays = (1.5, 3.0, 6.0)
    for attempt, backoff in enumerate(delays, 1):
        try:
            result = await bridge.request_reconnect(reason="avatar_switch", timeout=backoff)
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)[:300]
            logger.warning("[AVATAR-SWITCH] 通知舞台重连失败（第 %d 次）：%s", attempt, exc)
        else:
            # ack 成功（舞台已回 reconnecting/connected）即可停止重试。
            if isinstance(result, dict) and not result.get("error"):
                return {**result, "attempt": attempt}
            last_error = str((result or {}).get("error") or "ack 未确认")[:300]
            logger.info("[AVATAR-SWITCH] 舞台重连未确认（第 %d 次）：%s", attempt, last_error)
        if attempt < len(delays):
            await asyncio.sleep(0.5)
    return {"error": last_error or "舞台重连未确认"}


def _active_voice_mismatch(app, effective_voice):
    """An earlier settings-only edit may already be saved but not audible yet."""
    rtc = app.get("rtc_manager")
    current = getattr(rtc, "_current_program_sid", None)
    if current is None:
        return False
    from server.session_manager import session_manager
    sid = current()
    session = session_manager.get_session(sid) if sid else None
    active_voice = getattr(getattr(session, "opt", None), "REF_FILE", None)
    return active_voice is not None and active_voice != effective_voice


def _asr_only_without_viewers(app, status):
    """A microphone may still be listening after closing; do not mistake it for a live show.

    Relax the legacy busy fence only with an explicit inactive host and positive
    evidence that no programme or pending viewer can be affected by a swap.
    Unknown/old backends keep the original conservative behavior.
    """
    if status.get("asr_connected") is not True or "brain" not in status:
        return False
    brain = status.get("brain")
    if brain is not None and (not isinstance(brain, dict) or brain.get("state") not in ("idle", "closed")):
        return False
    from server.show_routes import SHOW_STATE
    show, rtc = app.get(SHOW_STATE), app.get("rtc_manager")
    if show is None or not callable(getattr(rtc, "_current_program_sid", None)):
        return False
    try:
        avatar = show.snapshot()["avatar"]
        return (avatar.get("desired") == "disconnected"
                and avatar.get("conn") in ("idle", "disconnected", "closed")
                and getattr(rtc, "pcs", None) == set() and not rtc._current_program_sid())
    except Exception:
        return False


async def activate_avatar(request):
    """POST /api/avatar/activate {avatar_id} —— 无会议时切换模板并重启渲染。"""
    if _SWITCH_LOCK.locked():
        return json_error("另一个模板切换正在进行，请稍候", status=409)
    async with _SWITCH_LOCK, programme_routes.PROGRAMME_WRITE_LOCK:
        try:
            params = await request.json()
        except Exception:
            return json_error("invalid JSON", status=400)
        if not isinstance(params, dict):
            return json_error("expected a JSON object", status=400)
        avatar_id = str(params.get("avatar_id") or "").strip()
        if not avatar_id:
            return json_error("avatar_id is required", status=400)
        # Omitted voice retains the original API and settings. An explicit empty
        # string restores the configured default and is not "leave unchanged".
        has_voice = "voice" in params
        if has_voice:
            if not programme_routes._authorized(request):
                return json_error("invalid control token", status=401)
            if not isinstance(params["voice"], str):
                return json_error("voice must be a string", status=400)
            voice = params["voice"].strip()
            if params["voice"] and not voice:
                return json_error("voice cannot be whitespace", status=400)
            if len(voice) > programme_state.MAX_VOICE_LEN:
                return json_error("voice name too long", status=400)
        # 强制切换：会议中默认拒绝；操作员明确要求时放行，并记录被中断的会议信息。
        force = bool(params.get("force"))
        try:
            avatar_directory(data_root(_APP_ROOT / "data") / "avatars", avatar_id)
        except ValueError:
            return json_error("invalid avatar_id", status=400)
        if not (avatar_id == "wave_stage_man" or avatar_id.startswith("tpl_")):
            return json_error("只允许切换模板库形象或 wave_stage_man", status=400)

        app_opt = request.app.get("opt")
        if not app_opt or getattr(app_opt, "model", "") != "remote_m150":
            return json_error("当前服务不是 remote_m150，不能在线切换", status=400)

        try:
            from host.runner import runner
            status = await asyncio.to_thread(runner.status)
        except Exception:
            logger.exception("[AVATAR-SWITCH] 无法读取会议状态")
            return json_error("无法确认会议状态，已拒绝切换", status=503)
        brain = status.get("brain") or {}
        state = brain.get("state")
        capture_only = bool(status.get("running") and _asr_only_without_viewers(request.app, status))
        busy = bool(state not in (None, "idle", "closed") or (status.get("running") and not capture_only))
        if busy:
            if not force:
                return json_error(f"会议进行中（state={state}），结束后再切换", status=409)
            logger.warning(
                "[AVATAR-SWITCH] FORCE switch %s while running state=%s meeting=%s run=%s",
                avatar_id, state, brain.get("meeting_id"), brain.get("run_id"),
            )

        old = str(getattr(app_opt, "avatar_id", "") or "")
        if not old:
            return json_error("当前形象未知，已拒绝切换", status=500)
        voice_info = {}
        voice_changed = needs_rebind = False
        if has_voice:
            prior_voice = await asyncio.to_thread(programme_state.programme_voice)
            voice_changed = voice != prior_voice
            default_voice = str(getattr(app_opt, "REF_FILE", "") or "").strip()
            effective_voice = voice or default_voice
            # HOST_TTS_VOICE is an explicit per-utterance override in host.brain.
            # Do not claim the director's selection will be audible if it cannot be.
            fixed_voice = os.environ.get("HOST_TTS_VOICE", "").strip()
            if fixed_voice and effective_voice != fixed_voice:
                return json_error("服务器已固定主持音色，本次形象和音色均未切换", status=409)
            actor, actor_source = programme_routes._resolve_actor(request, params)
            if actor_source != "body":
                logger.warning("[AVATAR-SWITCH] actor missing; attributed to %s (%s)",
                               actor, actor_source)
            voice_info = {"voice": voice, "voice_changed": voice_changed}
            needs_rebind = (effective_voice != (prior_voice or default_voice)
                            or _active_voice_mismatch(request.app, effective_voice))
            # 配对切换可能立即重绑媒体，恢复默认时也得验证将要生效的音色。
            if voice or needs_rebind or avatar_id != old:
                try:
                    await programme_routes._checked_voice(request, effective_voice)
                except programme_routes.SynthError as exc:
                    return json_error(exc.message + " 本次形象和音色均未切换", status=exc.status)
        # A director lease is not a media lifecycle. While the stage is kept
        # connected, a face change must not restart the renderer (even across
        # outages); a voice-only edit only rebinds the media session.
        if avatar_id != old or voice_changed or needs_rebind:
            if capture_only:
                # Voice lookup may await I/O. A host/viewer could have started since entry.
                try:
                    now = await asyncio.to_thread(runner.status)
                except Exception:
                    return json_error("无法确认会议状态，已拒绝切换", status=503)
                if not _asr_only_without_viewers(request.app, now):
                    return json_error("会议或画面状态已变化，未切换形象和音色", status=409)
            from server.show_routes import SHOW_STATE
            show = request.app.get(SHOW_STATE)
            if show is not None:
                output = show.snapshot()
                media = output["avatar"]
                keeping = (media["desired"] == "connected"
                           or (output.get("stage", {}).get("online") and media.get("sessionid")
                               and media.get("conn") in ("connected", "connecting")))
                # 只换音色可以就地重绑媒体会话（下面 needs_rebind 会发
                # avatar_reconnect），不动形象/渲染进程，连接保留中也能生效；
                # 换形象要重启渲染，仍要求先结束会议。
                if keeping and avatar_id != old:
                    return json_error("数字人连接保留中，请先结束会议再切换形象", status=409)
        if avatar_id == old:
            if voice_changed:
                try:
                    await asyncio.to_thread(programme_state.save, voice, actor)
                except Exception:
                    logger.exception("[AVATAR-SWITCH] 保存音色失败")
                    return json_error("节目音色保存失败，形象和音色未切换", status=500)
            if needs_rebind:
                # TTS binds REF_FILE when creating the media session; persisting
                # the choice alone would leave the old voice playing indefinitely.
                voice_info["stage_reconnect"] = await _reconnect_stage_after_switch(request.app)
            return json_ok(data={"avatar_id": avatar_id, "changed": False,
                                 "forced": busy, "frames": _avatar_frames(avatar_id), **voice_info})
        try:
            _ensure_avatar_link(avatar_id)
        except ValueError as exc:
            return json_error(str(exc), status=400)

        frames = _avatar_frames(avatar_id)
        if not frames:
            return json_error(f"模板包没有可用帧: {avatar_id}", status=400)

        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        backup_dir = _BACKUP_ROOT / f"avatar-switch-{stamp}"
        if backup_dir.exists():
            backup_dir = _BACKUP_ROOT / f"avatar-switch-{stamp}-{int(time.time() * 1000) % 1000}"
        backup_dir.mkdir(parents=True, exist_ok=True)
        try:
            old_cfg = _CONFIG_PATH.read_bytes()
            old_unit = _APP_UNIT.read_bytes()
            old_dropin = _RENDER_DROPIN.read_bytes()
        except Exception as exc:
            return json_error(f"读取当前配置失败: {exc}", status=500)
        for path, data in ((_CONFIG_PATH, old_cfg), (_APP_UNIT, old_unit), (_RENDER_DROPIN, old_dropin)):
            (backup_dir / path.name).write_bytes(data)
        (backup_dir / "switch.json").write_text(
            json.dumps({"from": old, "to": avatar_id, "frames": frames,
                        "created_at": datetime.now(timezone.utc).isoformat()},
                       ensure_ascii=False, indent=2), encoding="utf-8")

        render_url = str(getattr(app_opt, "render_url", "http://127.0.0.1:18830"))
        old_frames = _avatar_frames(old)
        try:
            new_cfg, n_cfg = re.subn(
                rb"(?m)^avatar_id:\s*([^\r\n#]+)",
                b"avatar_id: " + avatar_id.encode("utf-8"), old_cfg,
            )
            if n_cfg != 1:
                raise RuntimeError("config.yaml 未找到唯一的 avatar_id")
            new_unit, n_unit = re.subn(
                rb"--avatar_id\s+([^\s]+)",
                b"--avatar_id " + avatar_id.encode("utf-8"), old_unit,
            )
            if n_unit < 1:
                raise RuntimeError("kunyu-app.service 未找到 --avatar_id")
            _CONFIG_PATH.write_bytes(new_cfg)
            _APP_UNIT.write_bytes(new_unit)
            _RENDER_DROPIN.write_bytes(
                ("[Service]\nEnvironment=MUSETALK_AVATAR_ID=%s\n" % avatar_id).encode("utf-8")
            )
            await asyncio.to_thread(_systemctl, "daemon-reload")
            load_sec = None
            try:
                # 首选热切换：只换 avatar 数据，模型常驻，通常 1–2 秒。
                swapped = await _render_hot_swap(render_url, avatar_id)
                if int(swapped.get("frames") or 0) != frames:
                    raise RuntimeError(
                        f"热切换帧数不一致: {swapped.get('frames')} != {frames}")
                load_sec = swapped.get("load_sec")
                health = await _render_health(render_url)
                if (not health or health.get("avatar_id") != avatar_id
                        or int(health.get("frames") or 0) != frames):
                    raise RuntimeError("热切换后 health 不一致")
            except Exception as hot_exc:
                logger.warning("[AVATAR-SWITCH] 热切换失败（%s），回退重启渲染服务", hot_exc)
                await asyncio.to_thread(_systemctl, "restart", _RENDER_SERVICE)
                health = await _wait_render(render_url, avatar_id, frames, timeout=50.0)
                if not health:
                    raise RuntimeError(f"渲染服务未在 50s 内加载 {avatar_id}（期望 {frames} 帧）")
                load_sec = health.get("load_sec")
            # Render was positively identified; commit the voice last. The save
            # itself atomically replaces the file. Failure rolls back the face.
            if voice_changed:
                await asyncio.to_thread(programme_state.save, voice, actor)
        except Exception as exc:
            logger.exception("[AVATAR-SWITCH] %s -> %s 失败，回滚", old, avatar_id)
            rolled_back = False
            try:
                _CONFIG_PATH.write_bytes(old_cfg)
                _APP_UNIT.write_bytes(old_unit)
                _RENDER_DROPIN.write_bytes(old_dropin)
                await asyncio.to_thread(_systemctl, "daemon-reload")
                await asyncio.to_thread(_systemctl, "restart", _RENDER_SERVICE)
                rolled_back = await _wait_render(render_url, old, old_frames, timeout=50.0) is not None
            except Exception:
                logger.exception("[AVATAR-SWITCH] 回滚失败")
            return json_error(
                f"切换失败（{exc}）；{'已回滚到 ' + old if rolled_back else '回滚未确认，请人工检查'}",
                status=500,
            )

        app_opt.avatar_id = avatar_id
        # 切换成功：关掉空闲页面遗留的 WebRTC 会话，避免旧页面占着单会话闸门。
        try:
            rtc = request.app.get("rtc_manager")
            if rtc is not None:
                await rtc.shutdown()
        except Exception:
            logger.exception("[AVATAR-SWITCH] 关闭旧 WebRTC 会话失败（不影响切换）")
        # 立刻让舞台页重建媒体会话：隐藏的舞台标签页要等用户切回来才会被
        # 看门狗发现，否则现场/编导台会一直停在旧形象上。
        reconnect = await _reconnect_stage_after_switch(request.app)
        stage_confirmed = not (isinstance(reconnect, dict) and reconnect.get("error"))
        logger.info("[AVATAR-SWITCH] %s -> %s ok frames=%s load_sec=%s stage=%s",
                    old, avatar_id, frames, load_sec, reconnect)
        payload = {
            "avatar_id": avatar_id,
            "changed": True,
            "forced": busy,
            "previous": old,
            "frames": frames,
            "load_sec": load_sec,
            "stage_reconnect": reconnect,
            **voice_info,
            "backup_dir": str(backup_dir),
        }
        if not stage_confirmed:
            # 切换本身成功（渲染已换成新形象），但没能让舞台页立刻重建画面：
            # 现场可能仍停在旧形象，直到舞台页自身重连。显式标记，避免运维
            # 以为“一切正常”。不影响切换结果，属可见性提示。
            payload["stage_reconnect_confirmed"] = False
            payload["warning"] = "形象已切换，但舞台页未确认重连；若现场画面未更新请手动刷新舞台页"
        else:
            payload["stage_reconnect_confirmed"] = True
        return json_ok(data=payload)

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
    app.router.add_post("/api/avatar/activate", activate_avatar)
    app.router.add_post("/api/avatar", create_avatar)
    app.router.add_put("/api/avatar/{avatar_id}", update_avatar)
    app.router.add_delete("/api/avatar/{avatar_id}", delete_avatar)
    app.router.add_get("/api/avatar/{avatar_id}/thumbnail", get_avatar_thumbnail)
    app.router.add_get("/api/avatar/{avatar_id}/poster", get_avatar_poster)
    app.router.add_get("/api/avatar/{avatar_id}/stage", get_avatar_stage)
