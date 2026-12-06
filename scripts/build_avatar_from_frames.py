"""从视频帧目录生成 LiveTalking / MuseTalk V15 形象包。

用途：把一段主播视频（或已抽好的 PNG 帧）合成为 data/avatars/<id> 下的
full_imgs/、mask/、coords.pkl、mask_coords.pkl、latents.pt。

与上游 genavatar.py 的差异：
- 不经过 video2imgs（上游会在左上角叠加 LiveTalking 字样）；
- 不依赖 face-parsing 权重（本机没有 BiSeNet 权重），用 S3FD 检测框 +
  与现有 a36 单帧包一致的软胶囊遮罩；
- 帧目录里已是最终 25fps / 目标分辨率，不再二次缩放。

用法：
  .venv/Scripts/python.exe scripts/build_avatar_from_frames.py \
      --frames-dir data/avatar_src/host_frames --avatar-id host_v15
"""
import argparse
import glob
import json
import os
import pickle
import shutil
import sys

import cv2
import numpy as np
import torch
from PIL import Image, ImageDraw, ImageFilter
from tqdm import tqdm

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "avatars", "musetalk", "utils"))
sys.path.insert(0, ROOT)

from face_detection import FaceAlignment, LandmarksType  # noqa: E402
from avatars.musetalk.utils.blending import get_crop_box  # noqa: E402
from avatars.musetalk.utils.utils import load_all_model  # noqa: E402

# 与 a36_zimage 单帧包一致的遮罩比例（相对人脸检测框）
CAP_X0, CAP_X1 = 0.061, 0.939
CAP_Y0, CAP_Y1 = 0.637, 0.947
CAP_RADIUS_RATIO = 0.30
CROP_EXPAND = 1.5
BLUR_RATIO = 0.10


def list_frames(frames_dir):
    files = sorted(glob.glob(os.path.join(frames_dir, "*.[jpJP][pnPN]*[gG]")))
    if not files:
        raise SystemExit(f"帧目录里没有图片: {frames_dir}")
    return files


def detect_boxes(fa, frames):
    boxes = []
    last = None
    misses = 0
    for frame in tqdm(frames, desc="face detect"):
        dets = fa.get_detections_for_batch(np.asarray([frame]))
        det = dets[0] if dets else None
        if det is None:
            misses += 1
            boxes.append(last)
            continue
        # 多人时取面积最大的脸
        if isinstance(det, list) and det and isinstance(det[0], (list, tuple)):
            det = max(det, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))
        x1, y1, x2, y2 = [int(v) for v in det[:4]]
        last = (x1, y1, x2, y2)
        boxes.append(last)
    if boxes and boxes[0] is None:
        first = next((b for b in boxes if b is not None), None)
        if first is None:
            raise SystemExit("所有帧都没检测到人脸")
        boxes = [first if b is None else b for b in boxes]
    return boxes, misses


def make_capsule_mask(bbox, crop_box, crop_size):
    """按 a36 单帧包的几何比例生成软胶囊遮罩。"""
    x1, y1, x2, y2 = bbox
    xs, ys = crop_box[0], crop_box[1]
    w, h = x2 - x1, y2 - y1
    ax1 = x1 + CAP_X0 * w - xs
    ax2 = x1 + CAP_X1 * w - xs
    ay1 = y1 + CAP_Y0 * h - ys
    ay2 = y1 + CAP_Y1 * h - ys

    canvas = Image.new("L", (crop_size, crop_size), 0)
    draw = ImageDraw.Draw(canvas)
    radius = max(1, int(CAP_RADIUS_RATIO * (ay2 - ay1)))
    draw.rounded_rectangle([ax1, ay1, ax2, ay2], radius=radius, fill=255)
    arr = np.asarray(canvas)

    k = int(BLUR_RATIO * crop_size // 2 * 2) + 1
    return cv2.GaussianBlur(arr, (k, k), 0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames-dir", required=True)
    ap.add_argument("--avatar-id", required=True)
    ap.add_argument("--save-path", default=os.path.join(ROOT, "data", "avatars"))
    ap.add_argument("--extra-margin", type=int, default=10, help="V15 下巴额外边距")
    ap.add_argument("--bbox-shift", type=int, default=0, help="检测框整体上下偏移（正数向下）")
    ap.add_argument("--device", default="cuda" if torch.cuda.is_available() else "cpu")
    ap.add_argument(
        "--detect-device",
        default="cpu",
        help="S3FD 检测用 CPU，避免与 VAE/CUDA 上下文抢卡（检测很快）",
    )
    ap.add_argument("--max-frames", type=int, default=0)
    ap.add_argument("--detect-only", action="store_true")
    ap.add_argument(
        "--fixed-bbox",
        default="",
        help="手动头部框 x1,y1,x2,y2（用于非人类/吉祥物，跳过 S3FD）",
    )
    ap.add_argument("--source-note", default="")
    args = ap.parse_args()

    files = list_frames(args.frames_dir)
    if args.max_frames:
        files = files[: args.max_frames]
    frames = [cv2.imread(p) for p in files]
    if any(f is None for f in frames):
        raise SystemExit("有帧读取失败")
    height, width = frames[0].shape[:2]
    print(f"frames={len(frames)} size={width}x{height}")

    if args.fixed_bbox:
        try:
            x1, y1, x2, y2 = [int(v.strip()) for v in args.fixed_bbox.split(",")]
        except ValueError:
            raise SystemExit("--fixed-bbox 需要 x1,y1,x2,y2")
        if not (0 <= x1 < x2 <= width and 0 <= y1 < y2 <= height):
            raise SystemExit("--fixed-bbox 超出画面或坐标非法")
        boxes = [(x1, y1, x2, y2)] * len(frames)
        misses = 0
        print(f"fixed bbox={x1},{y1},{x2},{y2} w={x2-x1} h={y2-y1}")
    else:
        fa = FaceAlignment(LandmarksType._2D, flip_input=False, device=args.detect_device)
        boxes, misses = detect_boxes(fa, frames)
        widths = [b[2] - b[0] for b in boxes]
        heights = [b[3] - b[1] for b in boxes]
        print(
            f"detect misses={misses} bbox w={min(widths)}..{max(widths)} "
            f"h={min(heights)}..{max(heights)}"
        )
        if misses > max(3, len(frames) // 20):
            raise SystemExit(f"检测失败帧过多（{misses}/{len(frames)}），不适合做形象")
    if args.detect_only:
        return

    out_dir = os.path.abspath(os.path.join(args.save_path, args.avatar_id))
    if os.path.isdir(out_dir) and os.listdir(out_dir):
        raise SystemExit(f"目标形象目录已存在且非空，拒绝覆盖: {out_dir}")
    full_dir = os.path.join(out_dir, "full_imgs")
    mask_dir = os.path.join(out_dir, "mask")
    os.makedirs(full_dir, exist_ok=True)
    os.makedirs(mask_dir, exist_ok=True)

    coords = []
    mask_coords = []
    for idx, (frame, bbox) in enumerate(tqdm(list(zip(frames, boxes)), desc="masks")):
        shutil.copyfile(files[idx], os.path.join(full_dir, f"{idx:08d}.png"))
        x1, y1, x2, y2 = bbox
        if args.bbox_shift:
            y1 += args.bbox_shift
            y2 += args.bbox_shift
        x1, y1 = max(0, x1), max(0, y1)
        x2, y2 = min(width, x2), min(height, y2)
        y2 = min(height, y2 + args.extra_margin)
        coords.append((x1, y1, x2, y2))

        crop_box, s = get_crop_box([x1, y1, x2, y2], CROP_EXPAND)
        crop_size = 2 * s
        mask = make_capsule_mask((x1, y1, x2, y2), crop_box, crop_size)
        cv2.imwrite(os.path.join(mask_dir, f"{idx:08d}.png"), mask)
        mask_coords.append([int(v) for v in crop_box])

    with open(os.path.join(out_dir, "coords.pkl"), "wb") as f:
        pickle.dump(coords, f)
    with open(os.path.join(out_dir, "mask_coords.pkl"), "wb") as f:
        pickle.dump(mask_coords, f)

    device = torch.device(args.device)
    print("loading VAE ...")
    vae_local, _unet, _pe = load_all_model(device=device)
    vae_local.vae = vae_local.vae.half().to(device)
    latents = []
    for frame, (x1, y1, x2, y2) in tqdm(list(zip(frames, coords)), desc="latents"):
        crop = frame[y1:y2, x1:x2]
        resized = cv2.resize(crop, (256, 256), interpolation=cv2.INTER_LANCZOS4)
        latents.append(vae_local.get_latents_for_unet(resized))
    torch.save(latents, os.path.join(out_dir, "latents.pt"))

    info = {
        "avatar_id": args.avatar_id,
        "video_path": args.frames_dir,
        "bbox_shift": args.bbox_shift,
        "extra_margin": args.extra_margin,
        "frame_count": len(frames),
        "frame_size": [width, height],
        "source": args.source_note or "video frames",
        "mask": "capsule (a36 single-frame package geometry)",
    }
    for name in ("avator_info.json", "avatar_info.json"):
        with open(os.path.join(out_dir, name), "w", encoding="utf-8") as f:
            json.dump(info, f, ensure_ascii=False, indent=2)

    thumb_src = frames[0]
    h0, w0 = thumb_src.shape[:2]
    scale = min(256 / max(h0, w0), 1.0)
    thumb = cv2.resize(thumb_src, (int(w0 * scale), int(h0 * scale)), interpolation=cv2.INTER_AREA)
    cv2.imwrite(os.path.join(out_dir, "thumbnail.jpg"), thumb, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
    print(f"OK -> {out_dir}")


if __name__ == "__main__":
    main()
