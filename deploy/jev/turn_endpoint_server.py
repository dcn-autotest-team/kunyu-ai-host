#!/usr/bin/env python3
"""首页语音对话的「说完了吗」端点服务 —— Jev-Tiny（容器内运行，NPU）。

POST /prob   body {"pcm": "<base64 int16-le mono 16k>", "rate": 16000}
             → {"prob": 0.123, "ms": 37.1}
GET  /health → {"ok": true, "model": "...", "device": "npu:0"}

推理只在 npu:0（容器内第一张卡）上做，串行（一把锁）。
调用方是 server/asr_server.py 的首页对话分支（KUNYU_HOME_TURN_ENDPOINT_URL），
不可达时那边会 fail-open（按原流程出 final）。

运行（在已拉到 150 的 nightly-main-openeuler 镜像里；只挂一张空卡）：

    docker run -d --name jev-turn --restart unless-stopped --privileged --network host \\
      --device=/dev/davinci3 --device=/dev/davinci_manager --device=/dev/devmm_svm --device=/dev/hisi_hdc \\
      -e ASCEND_RT_VISIBLE_DEVICES=3 -e PYTHONPATH=/jev/sdkroot/src -e HF_HUB_OFFLINE=1 \\
      -v /etc/ascend_install.info:/etc/ascend_install.info \\
      -v /usr/local/Ascend/driver:/usr/local/Ascend/driver:ro \\
      -v /usr/local/bin/npu-smi:/usr/local/bin/npu-smi -v /usr/local/dcmi:/usr/local/dcmi \\
      -v /root/jev-npu:/jev -v /root/kunyu-app/deploy/jev:/app:ro \\
      quay.nju.edu.cn/ascend/vllm-ascend:nightly-main-openeuler \\
      python /app/turn_endpoint_server.py --port 18022

环境：transformers 5.x、torch_npu、fla_npu（flash-linear-attention-npu-a2，镜像已装）。
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import os
import tempfile
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np

# 顺序有讲究：必须先 import torch / torch_npu，再 import transformers。
# 反了的话 transformers 5.x 的 AutoConfig 在 torch_npu 之后导不进来。
import torch
import torch_npu  # noqa: F401
from transformers import AutoModel

from qwen_audio_jev.hf import processing_jev
import qwen_audio_jev._vendor.funasr.utils.load_utils as _load_utils

QUESTION = "Has the speaker finished their current conversational turn by the end of this audio?"


def _read_wav(path, duration=None):
    """container 里没 ffmpeg：直接用 wave 读 16k 单声道 s16 WAV。"""
    with wave.open(path, "rb") as w:
        if w.getnchannels() != 1 or w.getframerate() != 16000 or w.getsampwidth() != 2:
            raise ValueError("expect 16 kHz mono int16 wav")
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
    if duration:
        pcm = pcm[: int(duration * 16000)]
    return torch.from_numpy(pcm)


_load_utils.load_audio = _read_wav
processing_jev.load_audio = _read_wav


def install_fast_gdn():
    """把 transformers 的 GDN 回退实现换成镜像里的 fla_npu AscendC kernel。

    实测（910B4）：163.8 ms → 37.0 ms，noul 逐位一致。没有 fla_npu 时跳过。
    """
    try:
        from fla_npu.ops.ascendc import chunk_gated_delta_rule_fwd as _ker
        import transformers.models.qwen3_5.modeling_qwen3_5 as q35
    except Exception:
        return False

    def _fast(query, key, value, g, beta, chunk_size=64, initial_state=None,
              output_final_state=False, use_qk_l2norm_in_kernel=False, **kw):
        out = _ker(query, key, value, g, beta,
                   use_qk_l2norm_in_kernel=True, layout="BSND")
        return out[0], None

    q35.torch_chunk_gated_delta_rule = _fast
    return True


def load_model(model_dir):
    proc = processing_jev.JevProcessor.from_pretrained(model_dir)
    model = AutoModel.from_pretrained(
        model_dir, trust_remote_code=True, dtype=torch.bfloat16
    ).to("npu:0").eval()
    model.requires_grad_(False)
    return proc, model


def move(value):
    if isinstance(value, torch.Tensor):
        return value.to("npu:0")
    if isinstance(value, list):
        return [move(item) for item in value]
    return value


def score(proc, model, pcm: bytes) -> float:
    """int16-le mono 16k PCM → 「说完了」概率。"""
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
        path = f.name
    try:
        with wave.open(path, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(pcm)
        batch = proc({"audio": [path], "task": "noul", "question": QUESTION})
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    inputs = {k: move(v) for k, v in batch.items()}
    with torch.no_grad(), torch.inference_mode():
        out = model(**inputs)
    torch.npu.synchronize()
    return float(torch.sigmoid(out.noul_logits.float().cpu().flatten()).item())


class State:
    proc = None
    model = None
    lock = threading.Lock()
    model_dir = ""


def make_handler(state):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # 静默访问日志，只留错误
            pass

        def _send(self, code, body):
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/health":
                self._send(200, {"ok": True, "model": state.model_dir, "device": "npu:0"})
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self):
            if self.path != "/prob":
                return self._send(404, {"error": "not found"})
            try:
                length = int(self.headers.get("Content-Length", "0") or 0)
                if not 0 < length <= 2 * 1024 * 1024:
                    raise ValueError("bad size")
                body = json.loads(self.rfile.read(length))
                if int(body.get("rate", 16000)) != 16000:
                    raise ValueError("rate")
                pcm = base64.b64decode(body["pcm"], validate=True)
                if len(pcm) < 320 or len(pcm) % 2:
                    raise ValueError("pcm")
            except Exception:
                return self._send(400, {"error": "bad request"})
            started = time.perf_counter()
            try:
                with state.lock:
                    prob = score(state.proc, state.model, pcm)
            except Exception:
                return self._send(500, {"error": "inference failed"})
            ms = round((time.perf_counter() - started) * 1000, 1)
            self._send(200, {"prob": prob, "ms": ms})

    return Handler


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="/jev/checkpoints/jev-tiny")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=18022)
    args = ap.parse_args()

    state = State()
    state.model_dir = args.model
    fast = install_fast_gdn()
    state.proc, state.model = load_model(args.model)
    print(f"[jev-turn] ready model={args.model} fast_gdn={fast} port={args.port}", flush=True)
    ThreadingHTTPServer((args.host, args.port), make_handler(state)).serve_forever()


if __name__ == "__main__":
    main()
