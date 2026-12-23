"""待机轮播图：观众只读，编导/管理侧可上传、排序与恢复默认。

封面图片存到部署数据目录（``data/stage_covers/``），清单 ``manifest.json`` 原子写入。
清单为空表示使用前端内置的三张默认封面，因此恢复默认不会删除已上传文件。
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import re
import uuid
from pathlib import Path

from aiohttp import web
from PIL import Image

from utils.logger import logger
from utils.storage import data_root

MAX_SLIDES = 6
MAX_BYTES = 8 * 1024 * 1024
MAX_SIDE = 1920
MAX_PIXELS = 24_000_000
_ID_RE = re.compile(r"^[0-9a-f]{32}\.webp$")
_BUILTINS = {f"builtin-{n}": f"/assets/templates/stage-covers/cover-{n}.webp" for n in (1, 2, 3)}
_URL_PREFIX = "/api/stage/covers/file/"


def _root() -> Path:
    return Path(__file__).resolve().parents[1]


def _dir() -> Path:
    override = (os.getenv("KUNYU_STAGE_COVERS_DIR") or "").strip()
    return Path(override) if override else data_root(_root() / "data") / "stage_covers"


def _manifest() -> Path:
    return _dir() / "manifest.json"


def _read_slides() -> list[str]:
    try:
        raw = json.loads(_manifest().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    slides = raw.get("slides") if isinstance(raw, dict) else None
    if not isinstance(slides, list):
        return []
    return [item for item in slides if isinstance(item, str) and (item in _BUILTINS or _ID_RE.fullmatch(item))]


def _write_slides(slides: list[str]) -> None:
    _dir().mkdir(parents=True, exist_ok=True)
    tmp = _manifest().with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"version": 1, "slides": slides}, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, _manifest())


def _payload() -> dict:
    # 清单里指向已删除文件的条目直接跳过，避免观众端取到 404 背景。
    slides = [name for name in _read_slides() if name in _BUILTINS or (_dir() / name).is_file()]
    return {
        "code": 0,
        "data": {
            "slides": [{"id": name, "url": _BUILTINS.get(name, _URL_PREFIX + name)} for name in slides],
            "max": MAX_SLIDES,
            "builtins": [{"id": key, "url": url} for key, url in _BUILTINS.items()],
        },
    }


def _json(payload: dict, status: int = 200) -> web.Response:
    return web.json_response(payload, status=status, headers={"Cache-Control": "no-store"})


def _authorized(request: web.Request) -> bool:
    from server.programme_routes import _authorized as authorized

    return authorized(request)


async def list_covers(request: web.Request) -> web.Response:
    return _json(_payload())


async def serve_cover(request: web.Request) -> web.StreamResponse:
    name = request.match_info.get("name", "")
    if not _ID_RE.match(name):
        raise web.HTTPNotFound()
    path = _dir() / name
    if not path.is_file():
        raise web.HTTPNotFound()
    body = path.read_bytes()
    return web.Response(body=body, content_type="image/webp",
                        headers={"Cache-Control": "public, max-age=604800, immutable"})


def _normalize(data: bytes) -> bytes:
    try:
        image = Image.open(io.BytesIO(data))
        width, height = image.size
        if width <= 0 or height <= 0 or width * height > MAX_PIXELS:
            raise ValueError("图片像素过大，请上传不超过 2400 万像素的画面")
        image.load()
    except ValueError:
        raise
    except Exception:  # noqa: BLE001 - 任何解码失败都按无效文件处理
        raise ValueError("图片无法解码，请上传 JPG、PNG 或 WebP")
    if width < 640 or height < 360:
        raise ValueError("图片太小，请上传至少 640×360 的画面")
    image = image.convert("RGB")
    if image.width > MAX_SIDE:
        image = image.resize((MAX_SIDE, round(image.height * MAX_SIDE / image.width)), Image.LANCZOS)
    buf = io.BytesIO()
    image.save(buf, "WEBP", quality=86, method=6)
    return buf.getvalue()


async def upload_cover(request: web.Request) -> web.Response:
    if not _authorized(request):
        return _json({"code": 1, "msg": "无权修改轮播图"}, 401)
    reader = await request.multipart()
    field = await reader.next()
    while field is not None and field.name != "file":
        field = await reader.next()
    if field is None:
        return _json({"code": 1, "msg": "没有收到图片文件"}, 400)
    chunks = bytearray()
    while True:
        chunk = await field.read_chunk(1024 * 1024)
        if not chunk:
            break
        chunks.extend(chunk)
        if len(chunks) > MAX_BYTES:
            return _json({"code": 1, "msg": "图片超过 8 MiB"}, 413)
    data = bytes(chunks)
    if not data:
        return _json({"code": 1, "msg": "图片是空文件"}, 400)
    try:
        normalized = await asyncio.get_running_loop().run_in_executor(None, _normalize, data)
    except ValueError as exc:
        return _json({"code": 1, "msg": str(exc)}, 400)
    _dir().mkdir(parents=True, exist_ok=True)
    name = uuid.uuid4().hex + ".webp"
    path = _dir() / name
    tmp = path.with_suffix(".part")
    tmp.write_bytes(normalized)
    os.replace(tmp, path)
    return _json({"code": 0, "data": {"slide": {"id": name, "url": _URL_PREFIX + name}}})


async def save_covers(request: web.Request) -> web.Response:
    if not _authorized(request):
        return _json({"code": 1, "msg": "无权修改轮播图"}, 401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _json({"code": 1, "msg": "请求不是合法 JSON"}, 400)
    slides = body.get("slides") if isinstance(body, dict) else None
    if not isinstance(slides, list) or any(not isinstance(item, str) or (item not in _BUILTINS and not _ID_RE.fullmatch(item)) for item in slides):
        return _json({"code": 1, "msg": "轮播图列表不合法"}, 400)
    if len(slides) > MAX_SLIDES:
        return _json({"code": 1, "msg": f"最多 {MAX_SLIDES} 张轮播图"}, 400)
    missing = [item for item in slides if item not in _BUILTINS and not (_dir() / item).is_file()]
    if missing:
        return _json({"code": 1, "msg": "有图片已不存在，请刷新后重试"}, 409)
    _write_slides(slides)
    return _json(_payload())


async def reset_covers(request: web.Request) -> web.Response:
    if not _authorized(request):
        return _json({"code": 1, "msg": "无权修改轮播图"}, 401)
    _write_slides([])
    return _json(_payload())


async def delete_cover(request: web.Request) -> web.Response:
    if not _authorized(request):
        return _json({"code": 1, "msg": "无权修改轮播图"}, 401)
    name = request.match_info.get("name", "")
    if not _ID_RE.match(name):
        return _json({"code": 1, "msg": "图片名不合法"}, 400)
    path = _dir() / name
    if path.is_file():
        path.unlink()
    _write_slides([item for item in _read_slides() if item != name])
    logger.info("[STAGE] 已删除待机轮播图 %s", name)
    return _json(_payload())


def setup_stage_cover_routes(app: web.Application) -> None:
    app.router.add_get("/api/stage/covers", list_covers)
    app.router.add_get("/api/stage/covers/file/{name}", serve_cover)
    app.router.add_post("/api/stage/covers/upload", upload_cover)
    app.router.add_post("/api/stage/covers", save_covers)
    app.router.add_post("/api/stage/covers/reset", reset_covers)
    app.router.add_delete("/api/stage/covers/{name}", delete_cover)
