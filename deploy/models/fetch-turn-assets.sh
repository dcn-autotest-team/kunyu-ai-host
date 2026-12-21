#!/usr/bin/env bash
# 下载句尾判定用到的两份资产到 KUNYU_MODELS_DIR 布局（新机器 / 需要网络）。
#   $1 = models 目录（默认 $KUNYU_MODELS_DIR 或 /srv/kunyu/models）
# 已有且校验通过的文件会跳过。可覆盖 HF_ENDPOINT（默认 https://hf-mirror.com）。
# 产出：
#   $DEST/smart-turn/smart-turn-v3.2-cpu.onnx
#   $DEST/jev/jev-tiny/…
#   $DEST/jev/sdk/qwen_audio_jev/…
set -euo pipefail
DEST="${1:-${KUNYU_MODELS_DIR:-/srv/kunyu/models}}"
export DEST
exec python3 - <<'PY'
import hashlib, json, os, shutil, tarfile, tempfile, urllib.request
from pathlib import Path

dest = Path(os.environ["DEST"])
hf = os.environ.get("HF_ENDPOINT", "https://hf-mirror.com").rstrip("/")
SMART_REPO = "pipecat-ai/smart-turn-v3"
SMART_FILE = "smart-turn-v3.2-cpu.onnx"
SMART_SHA = "2bb026316b14a660486a75b1733cd3fbab8c2fd0314dc9af7be49f8cca967e4f"
JEV_REPO = "FunAudioLLM/Qwen-Audio-3.1-Jev-Tiny"
JEV_REV = "63057b786f90c0faf5a98ffaa285e05c9bb76a5d"
JEV_PART_SHA = "72fbe9eac8c61e70bbb814a6cce835de8ce0e4f0a2b98d03f414bd2166f17560"


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch(url, out):
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".part")
    print("fetch", url, "->", out, flush=True)
    with urllib.request.urlopen(url, timeout=180) as resp, open(tmp, "wb") as fh:
        shutil.copyfileobj(resp, fh, 1 << 20)
    tmp.replace(out)


# 1) Smart Turn v3.2 ONNX（8.7MB）
smart = dest / "smart-turn" / SMART_FILE
if not (smart.is_file() and sha256(smart) == SMART_SHA):
    fetch(f"{hf}/{SMART_REPO}/resolve/main/{SMART_FILE}", smart)
    assert sha256(smart) == SMART_SHA, "smart-turn sha256 mismatch"
print("ok", smart)

# 2) Jev-Tiny checkpoint（按 HF API 文件表；1.73GB）
ckpt = dest / "jev" / "jev-tiny"
with urllib.request.urlopen(f"{hf}/api/models/{JEV_REPO}/revision/{JEV_REV}?blobs=true", timeout=60) as resp:
    info = json.load(resp)
for sib in info.get("siblings", []):
    name = sib["rfilename"]
    if not name.endswith((".json", ".txt", ".safetensors", ".npz", ".py", "LICENSE", "README.md")):
        continue
    out = ckpt / name
    if out.is_file() and (sib.get("size") in (None, out.stat().st_size)):
        continue
    fetch(f"{hf}/{JEV_REPO}/resolve/{JEV_REV}/{name}", out)
part = ckpt / "part-00001.safetensors"
assert part.is_file() and sha256(part) == JEV_PART_SHA, "jev part-00001.safetensors sha256 mismatch"
print("ok", ckpt)

# 3) Jev SDK 源码（GitHub main：src/qwen_audio_jev + third_party FunASR 前端）
sdk = dest / "jev" / "sdk"
if not (sdk / "qwen_audio_jev" / "hf" / "processing_jev.py").is_file():
    with tempfile.TemporaryDirectory() as td:
        tgz = Path(td) / "jev.tar.gz"
        fetch("https://codeload.github.com/QwenAudio/Qwen-Audio-Jev/tar.gz/refs/heads/main", tgz)
        try:
            with tarfile.open(tgz) as tf:
                tf.extractall(td, filter="data")
        except TypeError:
            with tarfile.open(tgz) as tf:
                tf.extractall(td)
        root = next(p for p in Path(td).iterdir() if p.is_dir())
        shutil.copytree(root / "src" / "qwen_audio_jev", sdk / "qwen_audio_jev")
        shutil.copytree(root / "third_party" / "runtime" / "FunASR" / "funasr",
                        sdk / "qwen_audio_jev" / "_vendor" / "funasr")
print("ok", sdk)
print("done ->", dest)
PY
