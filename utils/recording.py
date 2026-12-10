"""录制相关的共享定义：异常类型与容器帧率。

单独放在这里，让 server/routes.py 与测试不必为了拿到 RecordingError 而 import
avatars/base_avatar.py（那里会拉起 torch / av / resampy 等重依赖）。
"""

import os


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
