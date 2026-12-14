"""录制相关的共享定义：错误、容器帧率、临时目录与只读查找。

单独放在这里，让 server/routes.py 与测试不必为了拿到 RecordingError 而 import
avatars/base_avatar.py（那里会拉起 torch / av / resampy 等重依赖）。
"""

import errno
import os
from pathlib import Path
import re
import shutil
import stat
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
