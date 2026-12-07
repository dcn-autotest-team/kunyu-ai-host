"""MuseTalk 渲染模块：与 host-svc 的 lam_api.make_avatar_video(audio_bytes) 同签名。
音频 bytes -> (mp4 bytes, stat{gen_ms, audio_sec, frames})。模型与形象首次调用时加载并常驻。
"""
import os, sys, io, time, pickle, glob, subprocess, tempfile, threading
import numpy as np, torch, cv2

ROOT = "/root/musetalk-poc"
sys.path.insert(0, ROOT + "/code")
os.chdir(ROOT + "/code")
import torch_npu
torch.npu.set_device("npu:0")
from avatars.musetalk.utils.utils import load_all_model
from avatars.musetalk.whisper.audio2feature import Audio2Feature
from avatars.musetalk.myutil import get_image_blending
import soundfile as sf

class InputError(ValueError):
    """Bad or unusable client audio; the HTTP layer maps it to 400."""


FPS = int(os.environ.get("MUSETALK_FPS", "25"))
SOURCE_FPS = int(os.environ.get("MUSETALK_SOURCE_FPS", "25"))
SPF = 16000 // FPS  # legacy nominal samples per output frame
BATCH = int(os.environ.get("MUSETALK_BATCH", "16"))
MAXSEC = 30
AVATAR_ID = os.environ.get("MUSETALK_AVATAR_ID", "wave_stage_man")
AVATAR_DIR = os.path.join("data/avatars", AVATAR_ID)
DEVICE = torch.device("npu:0")
_lock = threading.Lock()
_st = {}


def _offset_plan(total_samples, audio_offset_ms):
    """audio_offset_ms -> (offset_output_frames, offset_samples).

    Samples come from milliseconds (16 samples/ms), not a fixed 40 ms grid,
    so 30 fps output keeps audio and Whisper feature indices aligned.
    """
    if not audio_offset_ms:
        return 0, 0
    frames = int(round(float(audio_offset_ms) * FPS / 1000.0))
    frames = max(0, frames)
    samples = max(0, int(round(float(audio_offset_ms) * 16000.0 / 1000.0)))
    samples = min(samples, total_samples)
    return frames, samples

def _load_avatar():
    lat = torch.load(os.path.join(AVATAR_DIR, "latents.pt"), map_location="cpu")
    coords = pickle.load(open(os.path.join(AVATAR_DIR, "coords.pkl"), "rb"))
    mask_coords = pickle.load(open(os.path.join(AVATAR_DIR, "mask_coords.pkl"), "rb"))
    def imgs(pat):
        fs = sorted(glob.glob(pat), key=lambda x: int(os.path.splitext(os.path.basename(x))[0]))
        return [cv2.imread(f) for f in fs]
    frames = imgs(os.path.join(AVATAR_DIR, "full_imgs", "*.jpg"))
    masks = imgs(os.path.join(AVATAR_DIR, "mask", "*.png"))
    return lat, coords, mask_coords, frames, masks

def load():
    if _st:
        return _st
    t0 = time.time()
    vae, unet, pe = load_all_model(device=DEVICE)
    vae.vae = vae.vae.half().to(DEVICE)
    unet.model = unet.model.half().to(DEVICE)
    pe = pe.half().to(DEVICE)
    timesteps = torch.tensor([0], device=DEVICE)
    audio_proc = Audio2Feature(model_path="./models/whisper")
    lat, coords, mask_coords, frames, masks = _load_avatar()
    _st.update(vae=vae, unet=unet, pe=pe, timesteps=timesteps, audio=audio_proc,
               lat=lat, coords=coords, mask_coords=mask_coords, frames=frames,
               masks=masks, load_sec=round(time.time() - t0, 2))
    print("musetalk loaded in %.1fs, avatar frames=%d" % (_st["load_sec"], len(frames)), flush=True)
    return _st

def _features(audio_proc, wav):
    feats = []
    step = MAXSEC * 16000
    for s in range(0, len(wav), step):
        feats.append(audio_proc.audio2feat(wav[s:s + step]))
    return feats

def _feat_chunk(st, feats, idx):
    ci = idx // (MAXSEC * FPS)
    li = idx % (MAXSEC * FPS)
    sel, _ = st["audio"].get_sliced_feature(feature_array=feats[ci], vid_idx=li,
                                            audio_feat_length=[2, 2], fps=FPS)
    return sel.reshape(-1, 384)

def render(wav16, start_frame=0, audio_offset_ms=0):
    """wav16: float32 16k mono -> (list of BGR frames, dur).

    start_frame selects the material frame for output frame 0.
    audio_offset_ms uses the leading samples only as Whisper context; output
    starts at that 40 ms aligned offset.  Defaults preserve legacy behaviour.
    """
    st = load()
    total_wav = wav16
    offset_frames, offset_samples = _offset_plan(len(total_wav), audio_offset_ms)
    if offset_samples:
        wav16 = total_wav[offset_samples:]
    dur = len(wav16) / 16000.0
    nframes = max(1, int(round(dur * FPS)))
    feats = _features(st["audio"], total_wav)
    start_frame = int(start_frame) % len(st["frames"])
    out = []
    for s in range(0, nframes, BATCH):
        n = min(BATCH, nframes - s)
        af = np.stack([_feat_chunk(st, feats, offset_frames + s + i) for i in range(n)])
        af = torch.from_numpy(af).to(DEVICE, dtype=st["unet"].model.dtype)
        af = st["pe"](af)
        src_idx = [(start_frame + int((s + i) * SOURCE_FPS / FPS))
                   % len(st["lat"]) for i in range(n)]
        lb = torch.cat([st["lat"][idx] for idx in src_idx]).to(DEVICE, dtype=st["unet"].model.dtype)
        pred = st["unet"].model(lb, st["timesteps"], encoder_hidden_states=af).sample
        imgs = st["vae"].decode_latents(pred)
        for i in range(n):
            idx = src_idx[i]
            bbox = st["coords"][idx]
            x1, y1, x2, y2 = bbox
            res = cv2.resize(imgs[i].astype(np.uint8), (x2 - x1, y2 - y1))
            out.append(get_image_blending(st["frames"][idx].copy(), res, bbox,
                                          st["masks"][idx], st["mask_coords"][idx]))
    return out, dur


def make_avatar_video(audio_bytes: bytes, start_frame: int = 0, audio_offset_ms: int = 0):
    if not audio_bytes:
        raise InputError("empty audio")
    t0 = time.time()
    with tempfile.TemporaryDirectory(prefix="musetalk-render-") as tmpd:
        a_in = os.path.join(tmpd, "in.bin")
        a_16k = os.path.join(tmpd, "a16.wav")
        with open(a_in, "wb") as f:
            f.write(audio_bytes)
        try:
            r = subprocess.run(
                ["ffmpeg", "-y", "-loglevel", "error", "-i", a_in, "-ar", "16000",
                 "-ac", "1", "-f", "wav", a_16k],
                capture_output=True, timeout=60)
        except subprocess.TimeoutExpired as exc:
            raise InputError("audio conversion timed out") from exc
        except OSError as exc:
            raise InputError("ffmpeg is unavailable") from exc
        if r.returncode != 0:
            raise InputError("音频转 16k 失败：" + (r.stderr or b"").decode(
                "utf-8", "ignore")[:150])
        try:
            wav, sr = sf.read(a_16k, dtype="float32")
        except Exception as exc:  # noqa: BLE001
            raise InputError("decoded audio is unreadable") from exc
        if sr != 16000:
            raise InputError("采样率异常: %s" % sr)
        if len(wav) < 3200:
            raise InputError("音频太短（<0.2s）")
        _, offset_samples = _offset_plan(len(wav), audio_offset_ms)
        if len(wav) - offset_samples < 3200:
            raise InputError("audio_offset 后有效音频太短（<0.2s）")
        with _lock:
            frames, dur = render(wav, start_frame=start_frame,
                                 audio_offset_ms=audio_offset_ms)
        h, w = frames[0].shape[:2]
        out_path = os.path.join(tmpd, "out.mp4")
        a_src = a_16k
        if offset_samples:
            a_src = os.path.join(tmpd, "aout.wav")
            sf.write(a_src, wav[offset_samples:], 16000, subtype="PCM_16")
        p = subprocess.Popen(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo",
             "-pix_fmt", "bgr24", "-s", "%dx%d" % (w, h), "-r", str(FPS),
             "-i", "-", "-i", a_src, "-c:v", "libx264", "-preset", "veryfast",
             "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags", "+faststart",
             "-shortest", out_path],
            stdin=subprocess.PIPE)
        for f in frames:
            p.stdin.write(f.tobytes())
        p.stdin.close()
        if p.wait() != 0:
            raise RuntimeError("ffmpeg video encode failed")
        with open(out_path, "rb") as fh:
            mp4 = fh.read()
    stat = {"gen_ms": round((time.time() - t0) * 1000, 1),
            "audio_sec": round(dur, 3), "frames": len(frames),
            "start_frame": int(start_frame), "audio_offset_ms": int(audio_offset_ms)}
    return mp4, stat
