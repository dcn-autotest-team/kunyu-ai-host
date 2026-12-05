"""Validate avatar IDs before using them as filesystem paths.

形象目录允许是 junction / 符号链接（现场的 a36 就指向 D:\\agent\\livetalking-demo 下的
真实素材目录），所以这里只检查 avatar_id 本身是不是干净的单段名字——不带 `../`、
不带路径分隔符，就不会逃出 root——不对链接本身做否定判断；目录还不存在时也不报错，
创建新形象的流程同样走这个函数。
"""
from pathlib import Path, PureWindowsPath


def avatar_directory(root, avatar_id):
    if (not isinstance(avatar_id, str) or not avatar_id
            or avatar_id in (".", "..") or avatar_id.endswith((".", " "))
            or any(ch in '<>:"/\\|?*' or ord(ch) < 32 for ch in avatar_id)
            or PureWindowsPath(avatar_id).is_reserved()):
        raise ValueError("invalid avatar_id")
    root = Path(root).resolve()
    return root / avatar_id
