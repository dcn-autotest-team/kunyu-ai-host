"""录制相关的共享定义：错误、容器帧率、临时目录与只读查找。

单独放在这里，让 server/routes.py 与测试不必为了拿到 RecordingError 而 import
avatars/base_avatar.py（那里会拉起 torch / av / resampy 等重依赖）。
"""

import errno
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile

from utils.storage import record_dir


class RecordingError(RuntimeError):
    """录制失败：启动条件不满足或编码/合流失败。

    消息面向操作员（会原样回显到页面），写清“为什么失败、要不要重来”，
    不要带堆栈或内部临时路径。
    """


def record_fps() -> int:
    """录制容器的帧率必须与渲染出帧一致。

    历史实现固定 25fps：30fps 出帧写进 25fps 容器会让回放快 20%，口型对不上声。
    """
    raw = os.getenv("KUNYU_RENDER_FPS", os.getenv("REMOTE_RENDER_FPS", "25"))
    try:
        fps = int(str(raw).strip())
    except (TypeError, ValueError):
        return 25
    return fps if 1 <= fps <= 60 else 25


def recording_name(sessionid) -> str:
    # Same single segment accepted by RTC/WHEP; the share route additionally
    # verifies the meeting token and registry before it ever gets here.
    if sessionid is None or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", str(sessionid)):
        raise RecordingError("录制会话无效，请重新连接画面")
    return f"{sessionid}.mp4"


def find_recording(sessionid) -> Path | None:
    """Read-only, no legacy fallback, and never follow a per-file symlink."""
    try:
        name = recording_name(sessionid)
        path = record_dir() / name
        info = path.lstat()
        if stat.S_ISREG(info.st_mode) and info.st_size > 0:
            return path
    except (RecordingError, OSError, ValueError):
        pass
    return None


def recording_io_error(exc: OSError) -> RecordingError:
    if exc.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)):
        return RecordingError("录像盘空间不足，本段录像未保存，请联系管理员")
    return RecordingError("录像目录不可用，本段录像未保存，请检查挂载和写入权限")


def check_recording_space(root, required=1):
    if shutil.disk_usage(root).free < required:
        raise RecordingError("录像盘空间不足，本段录像未保存，请联系管理员")


def recording_workspace(sessionid) -> tempfile.TemporaryDirectory:
    """Pin an absolute target for this recording, even if a link is retargeted."""
    recording_name(sessionid)
    try:
        root = record_dir(create=True)
        check_recording_space(root)
        return tempfile.TemporaryDirectory(prefix=".record-", dir=root)
    except OSError as exc:
        raise recording_io_error(exc) from exc
    except ValueError as exc:
        raise RecordingError("录像目录配置无效，请检查路径和挂载") from exc



# ── 录屏有效性（#478：0 秒 / 无流的壳文件不是「存在的录屏」） ──────────────
#
# 归档包面向客户，不能把只有容器头的壳文件标成「[存在] recording.mp4」。判据
# 按可用性组合：字节下限始终可判；MP4 由 stdlib 读 box 树拿时长与音/视频流；
# 容器读出不确定时（非 BMFF、fragmented）才可选调用 ffprobe，找不到也不报错。

RECORDING_MIN_BYTES = 64 * 1024
_PROBE_TIMEOUT = 10
_STREAM_HANDLERS = {b"vide": "video", b"soun": "audio"}


def _box(fh, offset, end):
    """读一个 box 头 → (type, content_start, box_end)；截断/越界返回 None。"""
    fh.seek(offset)
    head = fh.read(8)
    if len(head) != 8:
        return None
    size = int.from_bytes(head[:4], "big")
    kind = head[4:]
    header = 8
    if size == 1:
        ext = fh.read(8)
        if len(ext) != 8:
            return None
        size = int.from_bytes(ext, "big")
        header = 16
    elif size == 0:
        size = end - offset
    if size < header or offset + size > end:
        return None
    return kind, offset + header, offset + size


def _boxes(fh, start, end):
    """同层 box 列表；任何一步读不出完整 box 头都算容器损坏（None）。"""
    out = []
    offset = start
    while offset < end:
        box = _box(fh, offset, end)
        if box is None:
            return None
        out.append(box)
        offset = box[2]
    return out


def _mvhd_duration(fh, start, end):
    """moov/mvhd 的时长（秒）；版本/字段不完整返回 None。"""
    fh.seek(start)
    head = fh.read(min(end - start, 32))
    if head and head[0] == 1 and len(head) >= 32:
        timescale = int.from_bytes(head[20:24], "big")
        duration = int.from_bytes(head[24:32], "big")
    elif len(head) >= 20:
        timescale = int.from_bytes(head[12:16], "big")
        duration = int.from_bytes(head[16:20], "big")
    else:
        return None
    if not timescale:
        return None
    return duration / timescale


def _trak_streams(fh, boxes):
    """trak → mdia → hdlr 的 handler type：video / audio。"""
    out = set()
    for kind, start, end in boxes:
        if kind != b"mdia":
            continue
        for inner in _boxes(fh, start, end) or ():
            if inner[0] != b"hdlr":
                continue
            fh.seek(inner[1])
            head = fh.read(12)
            if len(head) == 12 and head[8:12] in _STREAM_HANDLERS:
                out.add(_STREAM_HANDLERS[head[8:12]])
    return out


def probe_mp4(path):
    """读 MP4 box 树：None=不是 BMFF；否则 {moov, duration, streams, fragmented}。"""
    try:
        with open(path, "rb") as fh:
            end = os.fstat(fh.fileno()).st_size
            top = _boxes(fh, 0, end)
            if not top or top[0][0] not in (b"ftyp", b"styp"):
                return None
            moov = next((box for box in top if box[0] == b"moov"), None)
            fragmented = any(box[0] == b"moof" for box in top)
            streams, duration = set(), None
            if moov is not None:
                for kind, start, stop in _boxes(fh, moov[1], moov[2]) or ():
                    if kind == b"mvhd":
                        duration = _mvhd_duration(fh, start, stop)
                    elif kind == b"trak":
                        streams |= _trak_streams(fh, _boxes(fh, start, stop) or ())
            return {"moov": moov is not None, "duration": duration,
                    "streams": streams, "fragmented": fragmented}
    except (OSError, ValueError):
        return None


def _ffprobe_probe(path):
    """可选补充探测 → (时长秒, {video/audio})；ffprobe 缺失或失败返回 None。"""
    exe = shutil.which("ffprobe")
    if not exe:
        return None
    try:
        proc = subprocess.run(
            [exe, "-v", "error", "-show_entries",
             "format=duration:stream=codec_type", "-of", "json", str(path)],
            capture_output=True, text=True, timeout=_PROBE_TIMEOUT,
        )
        if proc.returncode != 0:
            return None
        data = json.loads(proc.stdout or "{}")
        duration = float((data.get("format") or {}).get("duration"))
        streams = {item.get("codec_type") for item in data.get("streams") or ()
                   if item.get("codec_type") in ("video", "audio")}
    except (TypeError, ValueError, AttributeError, OSError,
            subprocess.SubprocessError):
        return None
    return duration, streams


def recording_problem(path):
    """None=可交付；否则 (内部原因码, 内部细节)。

    原因码/细节只进服务端日志；README/meta 用调用方给的客户向中文原因，不带
    工具名、路径或英文报错（#426 口径）。
    """
    try:
        size = os.stat(path).st_size
    except OSError as exc:
        return "unreadable", f"stat failed: {type(exc).__name__}: {exc}"
    probe = probe_mp4(path)
    if probe is not None and probe["moov"]:
        # 结构可解析：时长与流是权威判据，字节下限不参与（有效但短的录屏照常交付）。
        if not probe["streams"]:
            return "no_stream", f"moov has no video/audio trak (size={size}B)"
        duration = probe["duration"]
        if duration is not None and duration <= 0:
            if not probe["fragmented"]:
                return "zero_duration", f"mvhd duration={duration:.6f}s"
        elif duration is None and not probe["fragmented"]:
            # 非 fragmented 的正常 MP4 一定有 mvhd 时长；读不到就是容器损坏。
            return "no_duration", f"mvhd duration unreadable (size={size}B)"
        return None
    # 结构无法解析（非 BMFF / 缺 moov）才用字节下限兜底，ffprobe 仍是可选补充。
    if size < RECORDING_MIN_BYTES:
        return "too_small", f"size={size}B < {RECORDING_MIN_BYTES}B"
    fallback = _ffprobe_probe(path)
    if (fallback is not None and fallback[0] is not None
            and fallback[0] > 0 and fallback[1]):
        return None
    if probe is not None:
        return "no_moov", f"moov missing (size={size}B, fragmented={probe['fragmented']})"
    return "unknown_container", f"not a recognized MP4 box tree (size={size}B)"
