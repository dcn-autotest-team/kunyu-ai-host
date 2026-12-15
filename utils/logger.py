"""统一日志：写入公共日志目录，不再落在仓库工作区。

默认目录：
- Windows: D:/agent/logs/kunyu-ai-host（D:/agent 存在时），否则 %LOCALAPPDATA%/kunyu-ai-host/logs
- Linux: /var/log/kunyu-ai-host（/var/log 可写时），否则 $XDG_STATE_HOME/kunyu-ai-host/logs
- 环境变量 KUNYU_LOG_DIR 覆盖目录

单文件 10 MB 滚动，保留 5 份。
"""
import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path

SERVICE = "kunyu-ai-host"
LOG_NAME = "livetalking.log"


def resolve_log_dir() -> Path:
    env = os.environ.get("KUNYU_LOG_DIR", "").strip()
    if env:
        return Path(env).expanduser()
    if os.name == "nt":
        shared = Path("D:/agent/logs")
        if shared.parent.is_dir():
            return shared / SERVICE
        local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return local / SERVICE / "logs"
    if os.access("/var/log", os.W_OK):
        return Path("/var/log") / SERVICE
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return state / SERVICE / "logs"


LOG_DIR = resolve_log_dir()
LOG_FILE = LOG_DIR / LOG_NAME

logger = logging.getLogger(__name__)
logger.setLevel(logging.DEBUG)
formatter = logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s")
if os.environ.get("KUNYU_LOG_STDERR_ONLY") == "1":
    # Isolated workers must not create files; their caller owns diagnostics.
    fhandler = logging.StreamHandler()
else:
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        fhandler = RotatingFileHandler(LOG_FILE, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8")
    except OSError:
        fhandler = logging.StreamHandler()
fhandler.setFormatter(formatter)
fhandler.setLevel(logging.INFO)
logger.addHandler(fhandler)
