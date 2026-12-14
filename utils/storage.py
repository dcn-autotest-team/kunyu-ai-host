"""Service-owned storage. Only deployment configuration chooses a root."""
import os
from pathlib import Path


def _configured_dir(name: str) -> Path | None:
    raw = os.getenv(name, "").strip()
    if not raw:
        return None

    # Never create an explicitly configured mount: an offline disk or typo
    # must not silently put a new database/recording on the system volume.
    path = Path(raw)
    if not path.is_absolute():
        raise ValueError(f"{name} 必须为绝对目录")
    try:
        root = path.resolve(strict=True)
    except RuntimeError as exc:  # symlink loop on Python 3.10–3.12
        raise ValueError(f"{name} 目录链接无效") from exc
    if not root.is_dir():
        raise NotADirectoryError(f"{name} 不是可用目录")
    return root


def data_root(default="data") -> Path:
    """Preserve each legacy caller's fallback (including --data_path)."""
    return _configured_dir("KUNYU_DATA_ROOT") or Path(default)


def record_dir(*, create=False) -> Path:
    """Only a writer may create the implicit record/ child."""
    dedicated = _configured_dir("KUNYU_RECORD_DIR")
    if dedicated is not None:
        return dedicated
    configured = _configured_dir("KUNYU_DATA_ROOT")
    path = (configured or Path("data")) / "record"
    if create:
        # Only the original ./data path supports recursive creation.
        path.mkdir(parents=configured is None, exist_ok=True)
    try:
        return path.resolve(strict=True)
    except RuntimeError as exc:
        raise ValueError("录像目录链接无效") from exc
