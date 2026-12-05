"""LAM 音频→真人视频（v2：用 remap 网格形变，已验证有效）
关键组合：
  ① 段内归一化（LAM 原始输出只有 0.005-0.06，不归一化等于不动）
  ② agent 已验证的 warp_mouth（cv2.remap 网格位移，上下唇反向推）
  ③ 嘴区按 Haar 框比例（不按放大后的 side）
"""
import io
import os
import subprocess
import tempfile
import time

import cv2
import librosa
import numpy as np
import onnxruntime as ort
import soundfile as sf

LAM = "/root/avatar-bench/lam-int8.onnx"
FACE = os.environ.get("LAM_FACE", "/root/avatar-bench/faces/lena.jpg")
FPS = 25
CASCADE = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"

# ARKit 52 blendshape 索引
IDX = {
    "jawOpen": 24,
    "mouthLowerDownL": 33, "mouthLowerDownR": 34,
    "mouthUpperUpL": 47, "mouthUpperUpR": 48,
    "mouthSmileL": 43, "mouthSmileR": 44,
    "mouthFunnel": 31, "mouthPucker": 37,
    "mouthShrugUpper": 42,
}

_sess = None
_face_img = None
_face_hb = None


def _load():
    global _sess, _face_img, _face_hb
    if _sess is None:
        so = ort.SessionOptions()
        so.intra_op_num_threads = 8
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        _sess = ort.InferenceSession(LAM, so, providers=["CPUExecutionProvider"])

    if _face_img is None:
        img = cv2.cvtColor(cv2.imread(FACE), cv2.COLOR_BGR2RGB)
        cas = cv2.CascadeClassifier(CASCADE)
        gray = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)
        faces = cas.detectMultiScale(gray, 1.1, 5, minSize=(80, 80))
        if len(faces) == 0:
            # 兜底：假定人脸在画面中上部
            H, W = img.shape[:2]
            s = int(min(H, W) * 0.62)
            faces = [(W // 2 - s // 2, int(H * 0.12), s, s)]
        x, y, w, h = max(faces, key=lambda f: f[2] * f[3])
        _face_img = img
        _face_hb = (int(x), int(y), int(w), int(h))


def _normalize_exprs(exprs: np.ndarray) -> np.ndarray:
    """段内归一化：每维按 min/max 拉到 0-1
    LAM 原始输出绝对值只有 0.005-0.06，直接 clip(0,1) 等于不动
    """
    lo = exprs.min(axis=0, keepdims=True)
    hi = exprs.max(axis=0, keepdims=True)
    span = hi - lo
    static = span <= 1e-4
    span = np.where(static, 1.0, span)
    out = (exprs - lo) / span
    out = np.where(static, 0.0, out)   # 静态维置 0，不产生形变
    return out.astype(np.float32)


def _exprs(y16, sr=16000):
    _load()
    name = _sess.get_inputs()[0].name
    win = sr * 2
    out = []
    for i in range(0, len(y16), win):
        seg = y16[i:i + win]
        if len(seg) < win:
            seg = np.pad(seg, (0, win - len(seg)))
        raw = _sess.run(None, {name: seg[None, :].astype(np.float32)})[0]
        out.append(np.asarray(raw, dtype=np.float32).reshape(-1, 52))
    return np.concatenate(out, axis=0)


def _warp_mouth(img, bs, box):
    """cv2.remap 局部网格形变：下唇下移 + 上唇上移 + 横向缩张"""
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    if w < 8 or h < 8:
        return img

    jaw = float(np.clip(bs[IDX["jawOpen"]], 0, 1))
    low = float(np.clip((bs[IDX["mouthLowerDownL"]] + bs[IDX["mouthLowerDownR"]]) / 2, 0, 1))
    upp = float(np.clip((bs[IDX["mouthUpperUpL"]] + bs[IDX["mouthUpperUpR"]]) / 2, 0, 1))
    smile = float(np.clip((bs[IDX["mouthSmileL"]] + bs[IDX["mouthSmileR"]]) / 2, 0, 1))
    funnel = float(np.clip(bs[IDX["mouthFunnel"]], 0, 1))
    pucker = float(np.clip(bs[IDX["mouthPucker"]], 0, 1))

    open_amt = 0.42 * jaw + 0.28 * low
    up_amt = 0.14 * upp + 0.06 * funnel
    narrow = 1.0 - 0.25 * pucker + 0.18 * smile

    xs, ys = np.meshgrid(np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32))
    cy = h / 2.0
    rel = (ys - cy) / max(cy, 1e-6)
    vert = np.where(rel >= 0, rel * open_amt * (h / 2), rel * up_amt * (h / 2))
    horiz = (xs - w / 2) * (narrow - 1.0)

    # 视觉增益：remap 的位移再放大 1.6×（归一化后 open_amt 峰值能到 1）
    map_x = xs + horiz * 1.6
    map_y = ys + vert * 1.6
    src_x = np.clip((map_x + x0).astype(np.float32), 0, img.shape[1] - 1)
    src_y = np.clip((map_y + y0).astype(np.float32), 0, img.shape[0] - 1)
    warped = cv2.remap(img, src_x, src_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)

    mask = np.zeros((h, w), np.float32)
    cv2.ellipse(mask, (w // 2, h // 2), (int(w * 0.60), int(h * 0.55)), 0, 0, 360, 1.0, -1)
    mask = cv2.GaussianBlur(mask, (0, 0), sigmaX=max(1.0, w / 8))[..., None]
    roi = img[y0:y1, x0:x1].astype(np.float32)
    blend = warped.astype(np.float32) * mask + roi * (1 - mask)
    out = img.copy()
    out[y0:y1, x0:x1] = blend.clip(0, 255).astype(np.uint8)
    return out


def _mouth_box():
    hx, hy, hw, hh = _face_hb
    return (hx + int(hw * 0.22), hy + int(hh * 0.60),
            hx + int(hw * 0.78), hy + int(hh * 0.94))


def make_avatar_video(audio_bytes: bytes):
    """音频 → 真人口型 mp4（H.264 + AAC）"""
    tmpd = tempfile.mkdtemp()
    a_in = os.path.join(tmpd, "in.bin")
    a_16k = os.path.join(tmpd, "a16.wav")
    v_raw = os.path.join(tmpd, "raw.mp4")
    v_mux = os.path.join(tmpd, "mux.mp4")

    with open(a_in, "wb") as f:
        f.write(audio_bytes)
    r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", a_in,
                        "-ar", "16000", "-ac", "1", "-f", "wav", a_16k],
                       capture_output=True, timeout=60)
    if r.returncode != 0:
        raise ValueError("音频转 16k 失败：" + (r.stderr or b"").decode("utf-8", "ignore")[:150])

    y16, sr = sf.read(a_16k, dtype="float32")
    if sr != 16000:
        y16 = librosa.resample(y16, orig_sr=sr, target_sr=16000)
        sr = 16000
    if len(y16) < sr * 0.2:
        raise ValueError(f"音频太短（{len(y16)/sr:.2f}s）")

    _load()
    dur = len(y16) / sr
    exprs = _normalize_exprs(_exprs(y16, sr))
    n_frames = max(1, int(dur * FPS))
    box = _mouth_box()
    img = _face_img
    H, W = img.shape[:2]

    t0 = time.perf_counter()
    wr = cv2.VideoWriter(v_raw, cv2.VideoWriter_fourcc(*"mp4v"), FPS, (W, H))
    per = max(1, len(exprs) // max(1, n_frames))
    for f in range(n_frames):
        idx = min(len(exprs) - 1, f * per)
        frame = _warp_mouth(img, exprs[idx], box)
        wr.write(cv2.cvtColor(frame, cv2.COLOR_RGB2BGR))
    wr.release()
    gen_ms = round((time.perf_counter() - t0) * 1000, 1)

    # H.264 + AAC（Chrome 只认这个）
    r2 = subprocess.run(["ffmpeg", "-y", "-loglevel", "error",
                         "-i", v_raw, "-i", a_16k,
                         "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "64k",
                         "-shortest", v_mux],
                        capture_output=True, timeout=90)
    src = v_mux if r2.returncode == 0 else v_raw
    with open(src, "rb") as f:
        mp4 = f.read()

    for p in (a_in, a_16k, v_raw, v_mux):
        try:
            os.unlink(p)
        except OSError:
            pass

    return mp4, {"audio_sec": round(dur, 2), "frames": n_frames, "fps": FPS,
                 "gen_ms": gen_ms, "expr_frames": len(exprs),
                 "mouth_box": list(box), "size_kb": round(len(mp4) / 1024, 1)}
