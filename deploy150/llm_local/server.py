"""本地 LLM 服务（150 自给自足，摆脱 SSH 反向隧道）
Qwen3-0.6B on CPU/NPU + FastAPI，OpenAI 兼容 /v1/chat/completions
端口 18900（回环）
"""
import json
import os
import time
from contextlib import asynccontextmanager

import torch
from fastapi import FastAPI
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel
from transformers import AutoModelForCausalLM, AutoTokenizer

MODEL_DIR = "/root/llm-local/Qwen3-0.6B"

_state = {}


def pick_device():
    try:
        import torch_npu  # noqa
        if torch.npu.is_available():
            return "npu:0"
    except Exception:
        pass
    return "cpu"


@asynccontextmanager
async def lifespan(app: FastAPI):
    dev = pick_device()
    tok = AutoTokenizer.from_pretrained(MODEL_DIR, trust_remote_code=True)
    mdl = AutoModelForCausalLM.from_pretrained(
        MODEL_DIR, torch_dtype=torch.bfloat16 if "npu" in dev else torch.float32,
        trust_remote_code=True).to(dev).eval()
    _state.update(tok=tok, model=mdl, dev=dev)
    print(f"[llm-local] loaded on {dev}", flush=True)
    yield
    _state.clear()


app = FastAPI(lifespan=lifespan)


class Msg(BaseModel):
    role: str
    content: str


class ChatReq(BaseModel):
    model: str | None = None
    messages: list[Msg]
    max_tokens: int = 200
    temperature: float = 0.3
    stream: bool = False


def _gen(prompt, max_tokens, temperature):
    tok, mdl, dev = _state["tok"], _state["model"], _state["dev"]
    msgs = [{"role": "user", "content": prompt}]
    # Qwen3 默认开 thinking，会吃掉 2 秒且输出 <think> 标签；用 /no_think 关闭
    text = tok.apply_chat_template(msgs, tokenize=False, add_generation_prompt=True,
                                    enable_thinking=False)
    ids = tok(text, return_tensors="pt").to(dev)
    with torch.no_grad():
        out = mdl.generate(**ids, max_new_tokens=max_tokens,
                           do_sample=temperature > 0, temperature=max(temperature, 1e-5),
                           pad_token_id=tok.eos_token_id)
    gen = out[0][ids["input_ids"].shape[1]:]
    txt = tok.decode(gen, skip_special_tokens=True).strip()
    # 剥离可能残留的 think 标签（两种形态：完整 <think>…</think>，或只有一个 </think>）
    if "</think>" in txt:
        txt = txt.split("</think>")[-1].strip()
    elif "<think>" in txt:
        txt = txt.replace("<think>", "").strip()
    return txt


@app.get("/healthz")
def healthz():
    return {"ok": True, "model": "Qwen3-0.6B", "device": _state.get("dev")}


@app.post("/v1/chat/completions")
def chat(req: ChatReq):
    prompt = "\n".join(f"{m.role}: {m.content}" for m in req.messages)
    t0 = time.perf_counter()
    text = _gen(prompt, req.max_tokens, req.temperature)
    dt = round((time.perf_counter() - t0) * 1000, 1)
    if "npu" in _state.get("dev", ""):
        try:
            torch.npu.synchronize()
        except Exception:
            pass
    return JSONResponse({
        "id": "local", "object": "chat.completion", "created": int(time.time()),
        "model": "Qwen3-0.6B",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": text},
                      "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        "local_latency_ms": dt,
    })


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=18900, log_level="warning")
