"""音色 A/B 样本刷新持久化（#446，承接 #372 页面修复）。

页面 ``web/voice_ab.html`` 的「生成样本」在浏览器里直接合成、只在本页有效；
本模块把同一对音色（voice_a / voice_b）的样本落成 ``GET /api/tts/ab`` 读的
那份 manifest + wav，刷新页面后样本仍可用、``generated_at`` 是本次生成时间。

契约（#446）：

- ``POST /api/tts/ab/refresh`` 入参 ``{voice_a, voice_b, sentences?}``；
  voices 必须在 8002 当前注册集合（读 ``/v1/audio/voices``，不硬编码）；
  ``sentences`` ≤6 句、每句 ≤200 字；
- 合成+落盘 ≤3 秒直接 200，超时转 202 + ``GET /api/tts/ab/refresh/{task_id}``
  轮询；两条路径完成后返回**同一个** ``result``
  （``voice_a / voice_b / generated_at / manifest``，manifest 就是
  ``GET /api/tts/ab`` 的 ``data``，页面只解析一次）；
- 合成只走现有 8002 ``/v1/audio/speech``，不碰 8002 容器/镜像/引擎文件；
- manifest 同目录 ``mkstemp`` + ``os.replace`` + ``0600``；音频先写临时目录，
  所有合成成功后才搬进样本目录，失败时旧 manifest 与旧音频都不动；
- 同一 voice 对同时只跑一个任务，重复请求合并到同一 task_id。

鉴权走 ``server/auth_middleware.py`` 的控制面中间件：配置令牌后与其它
``/api/*`` 一致要求令牌，未配置令牌时保持现状，这里不再加一层默认限制。
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import shutil
import tempfile
import threading
import time
import uuid
import wave
from pathlib import Path

import aiohttp
from aiohttp import web

# 音色集合与 /api/programme 共用同一读取（8002 /v1/audio/voices + uploaded_voices），
# 不在这里硬编码音色名。
from server.programme_routes import _known_voices
from tts.voice_guard import require_voice
from utils.logger import logger
from utils.presenter_identity import PRESENTER_NAME
from utils.storage import data_root

MAX_SENTENCES = 6
MAX_SENTENCE_CHARS = 200
#: 合成+落盘超过这个秒数就转 202 + 轮询（#446 契约默认 3 秒）。
SYNC_DEADLINE_SEC = float(os.getenv("TTS_AB_REFRESH_SYNC_SECONDS") or 3.0)
#: 完成任务在内存里保留多久供轮询（秒）。
TASK_TTL_SEC = 600.0
#: 内存任务表上限；超出后先丢最早的完成项。
TASK_LIMIT = 64
#: 单次 8002 合成超时；正常一句 1–3 秒，这里只防挂死。
TTS_TIMEOUT_SEC = 180.0

#: 与 deploy150/voice_ab/build_voice_ab.py 和页面 DEFAULT_SENTENCES 同文本：
#: 刷新样本的参数（WAV / 语速 1.0 / Base / Chinese）与既有样本一致，便于对比。
DEFAULT_SENTENCES = (
    ("opening", "开场",
     f"各位好，我是本次会议的 AI 主持{PRESENTER_NAME}。今天有3项议程：项目进展、联调风险、"
     "行动确认。现在开始第一项：项目进展，预计1分钟。"),
    ("advance", "议程推进", "项目进展先到这里。接下来进入第2项：联调风险，预计1分钟。"),
    ("prompt", "追问补充", "谢谢。关于项目进展，哪位还有补充？"),
    ("answer", "回答引用", "联调验收定在周三，张伟负责权限和审计，李娜负责验收记录。"),
    ("time_check", "时间提醒", "本项刚开始，预计需要1分钟。"),
    ("closing", "收尾",
     f"今天的会议到这里，我是{PRESENTER_NAME}，已经把结论和待办整理到纪要里。散会。"),
)
TTS_CONFIG = {"format": "wav", "speed": 1.0, "language": "Chinese", "task_type": "Base"}

REFRESH_SERVICE = web.AppKey("tts_ab_refresh", object)
#: 进程内唯一：manifest 是单文件，多个音色对同时提交时按顺序落盘，后写覆盖前写。
_COMMIT_LOCK = threading.Lock()


class TtsAbError(Exception):
    """可直接返回给页面的错误：稳定 code + 可选字段名 + 中文原因。"""

    def __init__(self, status: int, code: str, message: str, *,
                 field: str | None = None, data=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.field = field
        self.data = data


class _Task:
    def __init__(self, voice_a: str, voice_b: str, sentences: list[dict]):
        self.id = uuid.uuid4().hex
        self.pair = (voice_a, voice_b)
        self.voice_a = voice_a
        self.voice_b = voice_b
        self.sentences = sentences
        self.run: asyncio.Task | None = None
        self.result: dict | None = None
        self.error: TtsAbError | None = None
        self.elapsed_ms: int | None = None
        self.finished_at: float | None = None


class _RefreshService:
    """进程内任务表：同一音色对去重、轮询用同一 task_id。"""

    def __init__(self):
        self.tasks: dict[str, _Task] = {}
        self.pairs: dict[tuple[str, str], str] = {}
        self.lock = asyncio.Lock()


def _json(payload, status: int = 200) -> web.Response:
    return web.json_response(payload, status=status, headers={"Cache-Control": "no-store"})


def _error_response(error: TtsAbError, *, task_id: str | None = None) -> web.Response:
    payload = {"code": error.code, "message": error.message}
    if error.field:
        payload["field"] = error.field
    if error.data is not None:
        payload["data"] = error.data
    if task_id:
        payload["task_id"] = task_id
    return _json(payload, error.status)


def _service(request: web.Request) -> _RefreshService:
    service = request.app.get(REFRESH_SERVICE)
    if service is None:
        service = _RefreshService()
        request.app[REFRESH_SERVICE] = service
    return service


def _voice_ab_dir() -> Path:
    # 与 server/host_routes.py 的 VOICE_AB_DIR 同一表达式：页面读的就是这份 manifest。
    return Path(os.getenv("VOICE_AB_DIR") or data_root() / "voice_ab")


def _read_manifest(directory: Path) -> dict:
    try:
        data = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except Exception as exc:  # noqa: BLE001 - 旧 manifest 损坏按“没有样本”处理
        logger.warning("[TTS-AB] manifest read failed: %s", exc)
        return {}
    return data if isinstance(data, dict) else {}


def _manifest_files(manifest: dict) -> set[str]:
    names: set[str] = set()
    for sentence in manifest.get("sentences") or []:
        files = sentence.get("files") if isinstance(sentence, dict) else None
        if isinstance(files, dict):
            names.update(str(value) for value in files.values() if value)
    return names


def _default_sentences(directory: Path) -> list[dict]:
    """省略 sentences 时沿用现有样本的句子（自定义文本不丢），没有就回到固定六句。"""
    items = []
    for index, sentence in enumerate(_read_manifest(directory).get("sentences") or []):
        if not isinstance(sentence, dict) or not isinstance(sentence.get("text"), str):
            continue
        text = sentence["text"].strip()
        if not text:
            continue
        items.append({
            "id": str(sentence.get("id") or f"s{index + 1}"),
            "label": str(sentence.get("label") or ""),
            "text": text,
        })
    if not items:
        items = [{"id": sid, "label": label, "text": text}
                 for sid, label, text in DEFAULT_SENTENCES]
    return items[:MAX_SENTENCES]


def _voice_field(body: dict, field: str) -> str:
    value = body.get(field)
    if not isinstance(value, str):
        raise TtsAbError(400, "invalid_voice", f"{field} 必须是字符串", field=field)
    voice = value.strip()
    if not voice:
        raise TtsAbError(400, "invalid_voice", f"{field} 不能为空", field=field)
    try:
        require_voice(voice, source=field)
    except ValueError:
        raise TtsAbError(400, "invalid_voice",
                         f"{field} 不是可用音色（为空、占位值或长度非法）", field=field)
    return voice


def _sentences_field(body: dict, directory: Path) -> list[dict]:
    raw = body.get("sentences")
    if raw is None:
        return _default_sentences(directory)
    if not isinstance(raw, list):
        raise TtsAbError(400, "invalid_sentences", "sentences 必须是字符串数组",
                         field="sentences")
    if not raw:
        raise TtsAbError(400, "invalid_sentences", "sentences 至少需要 1 句",
                         field="sentences")
    if len(raw) > MAX_SENTENCES:
        raise TtsAbError(400, "too_many_sentences",
                         f"sentences 最多 {MAX_SENTENCES} 句（收到 {len(raw)} 句）",
                         field="sentences")
    items = []
    for index, value in enumerate(raw):
        field = f"sentences[{index}]"
        if not isinstance(value, str):
            raise TtsAbError(400, "invalid_sentences", f"{field} 必须是字符串",
                             field=field)
        text = value.strip()
        if not text:
            raise TtsAbError(400, "invalid_sentences", f"{field} 不能为空", field=field)
        if len(text) > MAX_SENTENCE_CHARS:
            raise TtsAbError(400, "sentence_too_long",
                             f"{field} 超过 {MAX_SENTENCE_CHARS} 字（{len(text)} 字）",
                             field=field)
        items.append({"id": f"s{index + 1}", "label": "", "text": text})
    return items


def _validate(body, directory: Path) -> tuple[str, str, list[dict]]:
    if not isinstance(body, dict):
        raise TtsAbError(400, "invalid_json", "请求体必须是 JSON 对象")
    voice_a = _voice_field(body, "voice_a")
    voice_b = _voice_field(body, "voice_b")
    if voice_a == voice_b:
        # 页面在本地也拦（#372 页面修复）：同一音色没有对比意义。
        raise TtsAbError(400, "same_voice",
                         "音色 A 与 B 相同，无法对比；请选择两个不同音色",
                         field="voice_b")
    sentences = _sentences_field(body, directory)
    return voice_a, voice_b, sentences


async def _check_known_voices(request: web.Request, voice_a: str, voice_b: str) -> None:
    known = await _known_voices(request)
    if known is None:
        raise TtsAbError(503, "voice_library_unavailable",
                         "音色库读取失败，请稍后重试")
    for field, voice in (("voice_a", voice_a), ("voice_b", voice_b)):
        if voice not in known:
            raise TtsAbError(400, "unknown_voice",
                             f"{field} 不在当前音色库（已退役或未注册）",
                             field=field, data={"voices": known})


def _tts_base(request: web.Request) -> str:
    opt = request.app.get("opt")
    return str(getattr(opt, "TTS_SERVER", "") or os.getenv("TTS_SERVER", "")).rstrip("/")


async def _synth_one(session: aiohttp.ClientSession, base: str, voice: str, text: str) -> bytes:
    payload = {"input": text, "voice": voice, **TTS_CONFIG}
    async with session.post(f"{base}/v1/audio/speech", json=payload) as resp:
        if resp.status != 200:
            detail = (await resp.text())[:200].replace("\n", " ")
            logger.warning("[TTS-AB] synth %s HTTP %s: %s", voice, resp.status, detail)
            raise TtsAbError(502, "tts_error",
                             f"音色 {voice} 合成失败（HTTP {resp.status}）")
        ctype = (resp.headers.get("Content-Type") or "").lower()
        audio = await resp.read()
    if "audio" not in ctype:
        raise TtsAbError(502, "tts_error",
                         f"音色 {voice} 返回的不是音频（{ctype or '空类型'}）")
    if len(audio) < 1000:
        raise TtsAbError(502, "tts_error",
                         f"音色 {voice} 返回的音频过小（{len(audio)} 字节）")
    return audio


def _wav_duration(audio: bytes):
    try:
        with wave.open(io.BytesIO(audio), "rb") as reader:
            return round(reader.getnframes() / reader.getframerate(), 2)
    except Exception:  # noqa: BLE001 - 非 wav 只影响展示用的时长
        return None


def _write_manifest_atomic(directory: Path, manifest: dict) -> None:
    """同目录 mkstemp + os.replace + 0600；任何失败都不动旧 manifest。"""
    fd, tmp = tempfile.mkstemp(prefix="manifest.", suffix=".tmp", dir=str(directory))
    try:
        os.chmod(tmp, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(manifest, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, directory / "manifest.json")
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _write_samples(directory: Path, sentences: list[dict], voice_a: str,
                   voice_b: str) -> dict:
    """把内存里的音频落盘并换 manifest；失败时旧 manifest/旧音频保持原样。"""
    directory.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix=".refresh-", dir=str(directory)))
    moved: list[str] = []
    try:
        built = []
        for item in sentences:
            files, durations = {}, {}
            for side in ("A", "B"):
                audio = item["audio"][side]
                # 内容寻址：同音频同名，换音频换名；旧 manifest 不会指向被覆盖的文件。
                name = f"{item['id']}-{side}-{hashlib.sha256(audio).hexdigest()[:12]}.wav"
                staged = tmp_dir / name
                staged.write_bytes(audio)
                os.chmod(staged, 0o600)
                files[side] = name
                durations[side] = _wav_duration(audio)
            built.append({"id": item["id"], "label": item["label"],
                          "text": item["text"], "files": files,
                          "durations": durations})
        manifest = {
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()),
            "config": dict(TTS_CONFIG),
            "voices": {"A": voice_a, "B": voice_b},
            "sentences": built,
        }
        with _COMMIT_LOCK:
            previous = _read_manifest(directory)
            for item in built:
                for name in item["files"].values():
                    target = directory / name
                    # 内容相同的重生成会命中旧 manifest 引用的同名文件：
                    # 回滚只能删本次新建的名字，不能删旧样本仍依赖的那个。
                    if not target.exists():
                        moved.append(name)
                    os.replace(tmp_dir / name, target)
            _write_manifest_atomic(directory, manifest)
            current = {name for item in built for name in item["files"].values()}
            for stale in _manifest_files(previous) - current:
                try:
                    (directory / stale).unlink()
                except OSError:
                    pass
        return manifest
    except BaseException:
        # 合成/落盘失败：撤掉刚搬进样本目录的新文件，旧 manifest 仍是权威。
        for name in moved:
            try:
                (directory / name).unlink()
            except OSError:
                pass
        raise
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


async def _execute(request: web.Request, service: _RefreshService, task: _Task) -> None:
    started = time.monotonic()
    try:
        base = _tts_base(request)
        if not base:
            raise TtsAbError(503, "tts_unavailable", "TTS_SERVER 未配置，无法合成样本")
        directory = _voice_ab_dir()
        timeout = aiohttp.ClientTimeout(total=TTS_TIMEOUT_SEC, sock_connect=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for item in task.sentences:
                item["audio"] = {}
                for side, voice in (("A", task.voice_a), ("B", task.voice_b)):
                    item["audio"][side] = await _synth_one(session, base, voice, item["text"])
        manifest = await asyncio.to_thread(
            _write_samples, directory, task.sentences, task.voice_a, task.voice_b)
        task.result = {
            "voice_a": task.voice_a,
            "voice_b": task.voice_b,
            "generated_at": manifest["generated_at"],
            "manifest": manifest,
        }
        logger.info("[TTS-AB] refreshed %s/%s %d sentences in %s ms",
                    task.voice_a, task.voice_b, len(manifest["sentences"]),
                    int((time.monotonic() - started) * 1000))
    except TtsAbError as exc:
        task.error = exc
    except asyncio.CancelledError:
        task.error = TtsAbError(503, "unavailable", "生成任务已中断，旧样本未改动")
        raise
    except Exception:  # noqa: BLE001 - 磁盘/网络意外都要保留旧样本并给可读错误
        logger.exception("[TTS-AB] refresh failed voices=%s/%s",
                         task.voice_a, task.voice_b)
        task.error = TtsAbError(500, "refresh_failed", "生成样本失败，已保留旧样本，可稍后重试")
    finally:
        task.elapsed_ms = int((time.monotonic() - started) * 1000)
        task.finished_at = time.monotonic()
        async with service.lock:
            if service.pairs.get(task.pair) == task.id:
                service.pairs.pop(task.pair, None)


def _prune(service: _RefreshService) -> None:
    now = time.monotonic()
    finished = [(task.finished_at or now, task_id)
                for task_id, task in service.tasks.items()
                if task.run is not None and task.run.done()]
    for finished_at, task_id in finished:
        if now - finished_at > TASK_TTL_SEC:
            service.tasks.pop(task_id, None)
    while len(service.tasks) > TASK_LIMIT and finished:
        _, task_id = min(finished)
        service.tasks.pop(task_id, None)
        finished = [entry for entry in finished if entry[1] != task_id]


async def _start_or_join(request: web.Request, service: _RefreshService, voice_a: str,
                         voice_b: str, sentences: list[dict]) -> _Task:
    pair = (voice_a, voice_b)
    async with service.lock:
        _prune(service)
        running_id = service.pairs.get(pair)
        running = service.tasks.get(running_id) if running_id else None
        if running is not None and running.run is not None and not running.run.done():
            logger.info("[TTS-AB] join running task %s for %s/%s", running.id, voice_a, voice_b)
            return running
        task = _Task(voice_a, voice_b, sentences)
        service.tasks[task.id] = task
        service.pairs[pair] = task.id
        task.run = asyncio.create_task(_execute(request, service, task))
        return task


def _payload(task: _Task) -> dict:
    status = "completed" if task.result is not None else "running"
    return {"task_id": task.id, "status": status,
            "result": task.result, "elapsed_ms": task.elapsed_ms}


async def refresh_post(request: web.Request) -> web.Response:
    """POST /api/tts/ab/refresh — 同步优先，超过 SYNC_DEADLINE_SEC 转 202。"""
    try:
        body = await request.json()
    except web.HTTPRequestEntityTooLarge:
        raise
    except ValueError:
        return _error_response(TtsAbError(400, "invalid_json", "请求体不是合法 JSON"))
    directory = _voice_ab_dir()
    try:
        voice_a, voice_b, sentences = _validate(body, directory)
        await _check_known_voices(request, voice_a, voice_b)
    except TtsAbError as exc:
        return _error_response(exc)

    task = await _start_or_join(request, _service(request), voice_a, voice_b, sentences)
    if task.result is None and task.error is None:
        try:
            # shield：请求断开/超时都不能取消正在落盘的生成任务。
            await asyncio.wait_for(asyncio.shield(task.run), timeout=SYNC_DEADLINE_SEC)
        except asyncio.TimeoutError:
            pass
    if task.error is not None:
        return _error_response(task.error, task_id=task.id)
    if task.result is None:
        if task.run is not None and not task.run.done():
            return _json({"code": 0, "data": _payload(task)}, 202)
        return _error_response(
            TtsAbError(500, "refresh_failed", "生成任务意外结束，旧样本未改动"),
            task_id=task.id)
    return _json({"code": 0, "data": _payload(task)})


async def refresh_poll(request: web.Request) -> web.Response:
    """GET /api/tts/ab/refresh/{task_id} — 与同步 200 同一 result 结构。"""
    task_id = request.match_info.get("task_id") or ""
    task = _service(request).tasks.get(task_id) if len(task_id) <= 64 else None
    if task is None:
        return _error_response(TtsAbError(404, "not_found", "任务不存在或已过期"))
    if task.error is not None:
        return _error_response(task.error, task_id=task.id)
    return _json({"code": 0, "data": _payload(task)})


def setup_tts_ab_routes(app: web.Application) -> None:
    app[REFRESH_SERVICE] = _RefreshService()
    app.router.add_post("/api/tts/ab/refresh", refresh_post)
    app.router.add_get("/api/tts/ab/refresh/{task_id}", refresh_poll)
