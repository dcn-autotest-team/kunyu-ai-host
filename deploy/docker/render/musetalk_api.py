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

FPS = 25
BATCH = int(os.environ.get("MUSETALK_BATCH", "16"))
MAXSEC = 30
AVATAR_ID = os.environ.get("MUSETALK_AVATAR_ID", "wave_stage_man")
AVATAR_DIR = os.path.join("data/avatars", AVATAR_ID)
DEVICE = torch.device("npu:0")
_lock = threading.Lock()
_st = {}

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

def render(wav16):
    """wav16: float32 16k mono -> (list of BGR frames, dur)"""
    st = load()
    dur = len(wav16) / 16000.0
    nframes = max(1, int(dur * FPS))
    feats = _features(st["audio"], wav16)
    out = []
    for s in range(0, nframes, BATCH):
        n = min(BATCH, nframes - s)
        af = np.stack([_feat_chunk(st, feats, s + i) for i in range(n)])
        af = torch.from_numpy(af).to(DEVICE, dtype=st["unet"].model.dtype)
        af = st["pe"](af)
        lb = torch.cat([st["lat"][(s + i) % len(st["lat"])] for i in range(n)]).to(DEVICE, dtype=st["unet"].model.dtype)
        pred = st["unet"].model(lb, st["timesteps"], encoder_hidden_states=af).sample
        imgs = st["vae"].decode_latents(pred)
        for i in range(n):
            idx = (s + i) % len(st["frames"])
            bbox = st["coords"][idx]
            x1, y1, x2, y2 = bbox
            res = cv2.resize(imgs[i].astype(np.uint8), (x2 - x1, y2 - y1))
            out.append(get_image_blending(st["frames"][idx].copy(), res, bbox,
                                          st["masks"][idx], st["mask_coords"][idx]))
    return out, dur

def make_avatar_video(audio_bytes: bytes):
    t0 = time.time()
    tmpd = tempfile.mkdtemp()
    a_in = os.path.join(tmpd, "in.bin")
    a_16k = os.path.join(tmpd, "a16.wav")
    with open(a_in, "wb") as f:
        f.write(audio_bytes)
    r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", a_in, "-ar", "16000", "-ac", "1", "-f", "wav", a_16k],
                       capture_output=True, timeout=60)
    if r.returncode != 0:
        raise ValueError("音频转 16k 失败：" + (r.stderr or b"").decode("utf-8", "ignore")[:150])
    wav, sr = sf.read(a_16k, dtype="float32")
    if sr != 16000:
        raise ValueError("采样率异常: %s" % sr)
    if len(wav) < 3200:
        raise ValueError("音频太短（<0.2s）")
    with _lock:
        frames, dur = render(wav)
    h, w = frames[0].shape[:2]
    out_path = os.path.join(tmpd, "out.mp4")
    p = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgr24",
                          "-s", "%dx%d" % (w, h), "-r", str(FPS), "-i", "-", "-i", a_16k,
                          "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                          "-c:a", "aac", "-movflags", "+faststart", "-shortest", out_path],
                         stdin=subprocess.PIPE)
    for f in frames:
        p.stdin.write(f.tobytes())
    p.stdin.close()
    p.wait()
    mp4 = open(out_path, "rb").read()
    stat = {"gen_ms": round((time.time() - t0) * 1000, 1), "audio_sec": round(dur, 3), "frames": len(frames)}
    return mp4, stat
