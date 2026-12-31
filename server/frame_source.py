"""服务端帧源兜底：舞台页没有回传帧时，给 ``GET /api/show/frame`` 一张 JPEG。

现场降级场景是手机单设备（5G 连不上 WebRTC、也没有别的舞台页在上报），
轮询 ``/api/show/frame`` 只能拿到 404，页面只能显示「低带宽模式不可用」。
渲染服务 18830 没有“取当前单帧”的能力（只有 ``/health`` 与 ``POST /render``；
一次 UNet 批次实测 0.37–0.48s，2fps 就要吃掉卡 6 的六到八成），所以这里
不做任何新的 NPU 推理，只取已经存在的画面：

1. ``live``  — 应用内渲染线程推送的画面（``WebRTCOutput.push_video_frame``
   旁路），节流 2–5fps，缩到 640×360 编码 JPEG（实测 ≈1.6ms/帧、≈15KB），
   只保留最新一帧。
2. ``still`` — 当前形象包的待机静帧（stage.jpg → poster.jpg → full_imgs 首帧），
   读出后缩图编码并按 (路径, mtime, 大小) 缓存；没有任何渲染会话时也能给出
   主持人长什么样。
3. ``stream`` — ``GET /api/show/frame/ws`` 以最高 30fps 推同一帧 JPEG；有 WS
   客户端时 live 旁路按 30fps 编码（单次编码、多客户端共用），没有客户端
   时回到 2–5fps 节流，不额外占用渲染线程。

舞台页回传的帧（``ShowState.frame()``）仍是第一优先，这里只在它缺失时兜底；
两个来源都拿不到时返回 None，由路由给出明确的 404，而不是 500。
"""
from __future__ import annotations

import io
import os
import time
from pathlib import Path
from typing import Optional, Tuple

import numpy as np
from PIL import Image

from server.avatar_paths import avatar_directory
from utils.logger import logger
from utils.storage import data_root

# 节流 2–5fps：低于 2fps 画面明显卡顿，高于 5fps 对低带宽手机没有意义。
FPS_MIN = 2.0
FPS_MAX = 5.0
DEFAULT_FPS = 3.0
# 640×360 q72 实测 14.7KB；1080p 原帧是 73KB，低带宽轮询不划算。
TARGET_SIZE = (640, 360)
JPEG_QUALITY = 72
# WS 推流：目标 30fps；只有至少一个 WS 客户端在线时才提高 live 编码率。
STREAM_FPS = 30.0
# 渲染会话停掉后，最后一帧只当作 5 秒内的“新画面”（与舞台帧新鲜度判据一致）。
LIVE_TTL_MS = 5000
STILL_NAMES = ("stage.jpg", "poster.jpg")
FRAME_NAMES = ("00000000.jpg", "00000000.png", "00000001.jpg", "00000001.png")

_CV2 = None
_CV2_TRIED = False


def _cv2():
    """cv2 编码 640×360 约 1.6ms（PIL 8.7ms），但不在启动路径上强行加载。"""
    global _CV2, _CV2_TRIED
    if not _CV2_TRIED:
        _CV2_TRIED = True
        try:
            import cv2 as _mod  # noqa: PLC0415 - 延迟加载，Windows 本机可能没装
        except Exception:  # noqa: BLE001
            _mod = None
        _CV2 = _mod
    return _CV2


def fallback_fps() -> float:
    """``SHOW_FRAME_FALLBACK_FPS`` 只能落在 2–5fps；坏值回默认值。"""
    raw = (os.getenv("SHOW_FRAME_FALLBACK_FPS") or "").strip()
    if not raw:
        return DEFAULT_FPS
    try:
        value = float(raw)
    except ValueError:
        logger.warning("[FRAME] ignore invalid SHOW_FRAME_FALLBACK_FPS=%r", raw)
        return DEFAULT_FPS
    return min(FPS_MAX, max(FPS_MIN, value))


def _check_frame(frame) -> np.ndarray:
    array = np.asarray(frame)
    if array.ndim != 3 or array.shape[0] < 2 or array.shape[1] < 2:
        raise ValueError("frame must be H×W×3")
    if array.shape[2] == 4:
        array = array[:, :, :3]
    if array.shape[2] != 3:
        raise ValueError("frame must be H×W×3")
    return array


def encode_bgr(frame, size: Tuple[int, int] = TARGET_SIZE,
               quality: int = JPEG_QUALITY) -> Tuple[bytes, Tuple[int, int]]:
    """BGR 帧 → (JPEG bytes, (w, h))。cv2 优先，Pillow 兜底。"""
    array = _check_frame(frame)
    width, height = int(size[0]), int(size[1])
    cv2 = _cv2()
    if cv2 is not None:
        small = cv2.resize(array, (width, height), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", small, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
        if not ok:
            raise ValueError("jpeg encode failed")
        return buf.tobytes(), (width, height)
    image = Image.fromarray(array[:, :, ::-1]).resize((width, height), Image.BILINEAR)
    out = io.BytesIO()
    image.save(out, "JPEG", quality=quality)
    return out.getvalue(), (width, height)


def normalize_jpeg(blob: bytes, size: Tuple[int, int] = TARGET_SIZE,
                   quality: int = JPEG_QUALITY) -> bytes:
    """任意尺寸 JPEG → 目标尺寸 JPEG；WS 推流对舞台帧只做这一步转码。"""
    width, height = int(size[0]), int(size[1])
    cv2 = _cv2()
    if cv2 is not None:
        image = cv2.imdecode(np.frombuffer(blob, dtype=np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            raise ValueError("unreadable jpeg")
        return encode_bgr(image, (width, height), quality)[0]
    with Image.open(io.BytesIO(blob)) as source:
        image = source.convert("RGB").resize((width, height), Image.BILINEAR)
    out = io.BytesIO()
    image.save(out, "JPEG", quality=quality)
    return out.getvalue()


def _encode_file(path: Path, size: Tuple[int, int],
                 quality: int) -> Tuple[bytes, Tuple[int, int]]:
    cv2 = _cv2()
    if cv2 is not None:
        image = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if image is None:
            raise ValueError("unreadable image: %s" % path)
        return encode_bgr(image, size, quality)
    with Image.open(path) as source:
        image = source.convert("RGB").resize((int(size[0]), int(size[1])), Image.BILINEAR)
    out = io.BytesIO()
    image.save(out, "JPEG", quality=quality)
    return out.getvalue(), (int(size[0]), int(size[1]))


def still_path(directory: Path) -> Optional[Path]:
    """形象包的待机静帧：优先 16:9 舞台图，其次竖版海报，最后首帧素材。"""
    for name in STILL_NAMES:
        path = directory / name
        if path.is_file():
            return path
    frames_dir = directory / "full_imgs"
    for name in FRAME_NAMES:
        path = frames_dir / name
        if path.is_file():
            return path
    return None


class StageFrameSource:
    """服务端帧源：渲染线程旁路写入 live，形象包读盘出 still。"""

    def __init__(self, fps: Optional[float] = None, size: Tuple[int, int] = TARGET_SIZE,
                 quality: int = JPEG_QUALITY, ttl_ms: int = LIVE_TTL_MS,
                 clock=time.monotonic):
        self.interval = 1.0 / (fps if fps else fallback_fps())
        self.size = (int(size[0]), int(size[1]))
        self.quality = int(quality)
        self.ttl_ms = int(ttl_ms)
        self.clock = clock
        # WS 推流期间提高 live 编码率；计数只在事件循环里增减。
        self.stream_interval = 1.0 / STREAM_FPS
        self.streaming = 0
        # (jpeg, ts_ms, (w, h))；单写者（渲染线程）赋值元组，读侧无需加锁。
        self._live: Optional[Tuple[bytes, int, Tuple[int, int]]] = None
        self._next_at = 0.0
        self._still: Optional[Tuple[bytes, int, Tuple[int, int]]] = None
        self._still_key = None
        self._still_ts: Optional[int] = None
        self._warned = False
        self.offers = 0
        self.encoded = 0

    def stream(self, on: bool) -> None:
        """WS 客户端接入/离开时提高或恢复 live 编码率。"""
        self.streaming = max(0, self.streaming + (1 if on else -1))
        if self.streaming:
            self._next_at = 0.0

    # ─── live：渲染线程热路径 ────────────────────────────────────────
    def observe(self, frame, now: Optional[float] = None) -> bool:
        """渲染线程每推一帧调一次；超频时只付一次时钟比较，不复制帧。"""
        now = self.clock() if now is None else now
        self.offers += 1
        if self.streaming:
            # 推流期间不吃 2–5fps 节流：渲染线程本来就按帧率推送，按时间
            # 窗口丢弃只会因相位抖动把 30fps 掉到 20fps 左右。发送侧仍按
            # 帧 ts 去重，所以不会因渲染抖动补发旧帧。
            self._next_at = now + self.stream_interval
        else:
            if now < self._next_at:
                return False
            self._next_at = now + self.interval
        try:
            jpeg, size = encode_bgr(frame, self.size, self.quality)
        except Exception:  # noqa: BLE001 - 旁路失败不能打断渲染/A-V 节奏
            if not self._warned:
                self._warned = True
                logger.warning("[FRAME] fallback encode failed; skip live frames",
                               exc_info=True)
            return False
        stamp = int(time.time() * 1000)
        if self._live is not None and stamp <= self._live[1]:
            stamp = self._live[1] + 1
        self._live = (jpeg, stamp, size)
        self.encoded += 1
        return True

    def live(self) -> Optional[Tuple[bytes, int, Tuple[int, int]]]:
        live = self._live
        if live is None or int(time.time() * 1000) - live[1] > self.ttl_ms:
            return None
        return live

    # ─── still：当前形象包 ───────────────────────────────────────────
    def still(self, avatar_id: str) -> Optional[Tuple[bytes, int, Tuple[int, int]]]:
        if not avatar_id:
            return None
        try:
            directory = avatar_directory(data_root() / "avatars", avatar_id)
        except ValueError:
            return None
        path = still_path(directory)
        if path is None:
            return None
        try:
            stat = path.stat()
        except OSError:
            return None
        key = (str(path), stat.st_mtime_ns, stat.st_size)
        if self._still is not None and self._still_key == key:
            return self._still
        try:
            jpeg, size = _encode_file(path, self.size, self.quality)
        except Exception:  # noqa: BLE001
            logger.warning("[FRAME] fallback still failed path=%s", path, exc_info=True)
            return None
        stamp = int(stat.st_mtime_ns // 1000000)
        if self._still_ts is not None and stamp <= self._still_ts:
            stamp = self._still_ts + 1
        self._still_ts = stamp
        self._still = (jpeg, stamp, size)
        self._still_key = key
        return self._still

    def fallback(self, avatar_id: str):
        """(jpeg, ts_ms, (w, h), kind)；kind 便于响应头和排障区分来源。"""
        live = self.live()
        if live is not None:
            return live[0], live[1], live[2], "live"
        still = self.still(avatar_id)
        if still is not None:
            return still[0], still[1], still[2], "avatar-still"
        return None


SOURCE = StageFrameSource()
