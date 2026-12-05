"""大会事件包与控制后端（完全附加式模块）。

对外入口：
- event_host.schema：kunyu.event_pack.v1 校验
- event_host.store：EVENT_PACK_DIR 下的文件存储
- event_host.control：实时状态 / 控制动作 / 健康检查
- event_host.routes：aiohttp /api/event/* 路由
"""
from event_host.schema import (  # noqa: F401  便于外部 from event_host import ...
    PackValidationError,
    SCHEMA_ID,
    validate_pack,
)

__all__ = ["SCHEMA_ID", "PackValidationError", "validate_pack"]
