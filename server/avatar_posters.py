"""形象展示图生成。

形象管理页的卡片是 4:5 竖版人像；直接用 16:9 首帧方裁会把人物裁成半身、还会放大糊掉。
这里按 MuseTalk 生成时记录的 coords.pkl / mask_coords.pkl 人脸框，从 1080p 首帧裁一张
带肩部的竖版人像，缩到 640x800 落盘为 poster.jpg。

编辑台的「数字人画面」小窗是 16:9，需要和舞台实际输出同构图；首帧缩成 1280x720 落盘为
stage.jpg，避免把竖版 poster 再裁成大头贴。

poster/stage 只用于展示；接口仍保留 thumbnail.jpg 作为回退，老页面不受影响。
"""

from __future__ import annotations

import os
import pickle

from PIL import Image

POSTER_NAME = "poster.jpg"
POSTER_SIZE = (640, 800)
POSTER_RATIO = POSTER_SIZE[0] / POSTER_SIZE[1]

STAGE_NAME = "stage.jpg"
STAGE_SIZE = (1280, 720)
STAGE_RATIO = STAGE_SIZE[0] / STAGE_SIZE[1]

_FRAME_NAMES = (
    "00000000.jpg",
    "00000000.png",
    "00000001.jpg",
    "00000001.png",
)

# 人脸框上方留多少头距、整体高度是人脸高的几倍（含肩胸）
_HEADROOM = 0.9
_HEIGHT_FACTOR = 3.0


def _first_existing(directory: str, names) -> str | None:
    for name in names:
        path = os.path.join(directory, name)
        if os.path.isfile(path):
            return path
    return None


def _first_box(path: str):
    """读取 coords.pkl / mask_coords.pkl 的首帧框，失败返回 None。"""
    try:
        with open(path, "rb") as f:
            boxes = pickle.load(f)
        first = boxes[0] if boxes else None
        if (isinstance(first, (list, tuple)) and len(first) >= 4
                and all(isinstance(v, (int, float)) for v in first[:4])
                and first[2] > first[0] and first[3] > first[1]):
            return [float(v) for v in first[:4]]
    except Exception:
        return None
    return None


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(value, high))


def poster_crop(frame_size, face):
    """按人脸框算出 4:5 竖版裁切区域，返回 (left, top, right, bottom)。"""
    width, height = frame_size
    if not face:
        crop_h = height
        crop_w = min(width, crop_h * POSTER_RATIO)
        return (
            (width - crop_w) / 2,
            0.0,
            (width + crop_w) / 2,
            crop_h,
        )

    x1, y1, x2, y2 = face
    face_h = max(1.0, y2 - y1)
    crop_h = min(float(height), face_h * _HEIGHT_FACTOR)
    crop_w = crop_h * POSTER_RATIO
    if crop_w > width:
        crop_w = float(width)
        crop_h = crop_w / POSTER_RATIO

    center_x = (x1 + x2) / 2
    left = _clamp(center_x - crop_w / 2, 0, width - crop_w)
    top = _clamp(y1 - face_h * _HEADROOM, 0, height - crop_h)
    return (left, top, left + crop_w, top + crop_h)


def make_poster(avatar_dir: str, force: bool = False, size=POSTER_SIZE) -> str | None:
    """为形象目录生成 poster.jpg，返回路径；没有可用首帧时返回 None。"""
    frames_dir = os.path.join(avatar_dir, "full_imgs")
    source = _first_existing(frames_dir, _FRAME_NAMES)
    if not source:
        return None

    poster_path = os.path.join(avatar_dir, POSTER_NAME)
    if not force and os.path.isfile(poster_path):
        if os.path.getmtime(poster_path) >= os.path.getmtime(source):
            return poster_path

    face = _first_box(os.path.join(avatar_dir, "coords.pkl"))
    if face is None:
        # mask 框比人脸框大（含头发），退而可用；再不行就按画面中心竖裁。
        face = _first_box(os.path.join(avatar_dir, "mask_coords.pkl"))

    try:
        with Image.open(source) as image:
            image = image.convert("RGB")
            crop = poster_crop(image.size, face)
            poster = image.crop(tuple(round(v) for v in crop)).resize(size, Image.LANCZOS)
            poster.save(poster_path, "JPEG", quality=88, optimize=True, progressive=True)
    except Exception:
        return None
    return poster_path


def stage_crop(frame_size):
    """按 16:9 居中裁切；源帧已是 16:9 时原样返回。"""
    width, height = frame_size
    if height <= 0 or width <= 0:
        return (0, 0, width, height)
    if width / height > STAGE_RATIO:
        new_w = min(width, round(height * STAGE_RATIO))
        left = (width - new_w) // 2
        return (left, 0, left + new_w, height)
    if width / height < STAGE_RATIO:
        new_h = min(height, round(width / STAGE_RATIO))
        top = (height - new_h) // 2
        return (0, top, width, top + new_h)
    return (0, 0, width, height)


def make_stage(avatar_dir: str, force: bool = False, size=STAGE_SIZE) -> str | None:
    """为形象目录生成 16:9 舞台展示图 stage.jpg，返回路径；没有可用首帧时返回 None。"""
    frames_dir = os.path.join(avatar_dir, "full_imgs")
    source = _first_existing(frames_dir, _FRAME_NAMES)
    if not source:
        return None

    stage_path = os.path.join(avatar_dir, STAGE_NAME)
    if not force and os.path.isfile(stage_path):
        if os.path.getmtime(stage_path) >= os.path.getmtime(source):
            return stage_path

    try:
        with Image.open(source) as image:
            image = image.convert("RGB")
            crop = stage_crop(image.size)
            stage = image.crop(crop).resize(size, Image.LANCZOS)
            stage.save(stage_path, "JPEG", quality=88, optimize=True, progressive=True)
    except Exception:
        return None
    return stage_path
