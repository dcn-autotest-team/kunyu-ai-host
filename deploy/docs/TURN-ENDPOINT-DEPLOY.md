# 句尾判定部署：Smart Turn（默认开）+ Jev-Tiny 首页端点（可选）

2026-12-21 起，仓库里多了两件与「用户说完了没有」相关的资产。本文说明它们放在哪、怎么随一键部署一起上。

## 资产（都不进 git，放在 `KUNYU_MODELS_DIR`）

| 资产 | 放哪 | 大小 | 来源 |
|---|---|---|---|
| `smart-turn-v3.2-cpu.onnx` | `$KUNYU_MODELS_DIR/smart-turn/smart-turn-v3.2-cpu.onnx` | 8.7 MB（sha256 `2bb02631…967e4f`） | HF `pipecat-ai/smart-turn-v3`；或 pipecat-ai 1.17.0 wheel |
| Jev-Tiny 权重 | `$KUNYU_MODELS_DIR/jev/jev-tiny/` | 1.73 GB | HF `FunAudioLLM/Qwen-Audio-3.1-Jev-Tiny` @ `63057b78` |
| Jev SDK 源码 | `$KUNYU_MODELS_DIR/jev/sdk/qwen_audio_jev/` | 约 1 MB | GitHub `QwenAudio/Qwen-Audio-Jev` 0.6.2 + 内嵌 funasr |

从 150 现有目录导出（`export-current.sh` 已包含这三项）：

```bash
bash deploy/models/export-current.sh /srv/kunyu/models /srv/kunyu
```

新机器没有现成副本时（需要网络）：

```bash
bash deploy/models/fetch-turn-assets.sh /srv/kunyu/models
```

`deploy/models/manifest.json` 里对应三条：`smart-turn-v32`、`jev-tiny`、`jev-sdk`。

## Docker（一键）

`deploy/agent/deploy.sh bootstrap --profile full` 现在会自动带起 `kunyu-jev`：

- `deploy/docker/compose.yaml` 新增服务 `jev`（profile `full`/`jev`，镜像沿用 `VLLM_ASCEND_IMAGE`，NPU 由 `JEV_NPU` 指定，默认卡 3，端口 `JEV_PORT` 默认 18022）；
- `app` 服务自动加 `KUNYU_HOME_TURN_ENDPOINT_URL=http://127.0.0.1:18022/prob`，并把 `smart-turn` 模型挂到 `/app/models/smart-turn-v3.2-cpu.onnx`；
- app 基础镜像（vllm-omni v0.20.0）自带 `onnxruntime 1.26.0`，Smart Turn 不需要额外 wheel；
- `preflight` 对两个模型只出 `warn`（缺了各自 fail-open，不阻断其它服务）；`status` 多 `kunyu-jev` 与 `jev` 健康端点，`verify` 里 jev 不可用只提示 optional。

只想要会议那条链路、不想跑 jev 容器：不设置 `KUNYU_HOME_TURN_ENDPOINT_URL`（或 `--profile` 不含 `full`/`jev`），首页句尾判定关闭，行为与之前一致。

手动确认：

```bash
curl -s http://127.0.0.1:18022/health                     # {"ok": true, ...}
curl -s -X POST http://127.0.0.1:18022/prob -d '{"pcm":"<base64 16k s16>","rate":16000}'
# → {"prob": 0.87, "ms": 37.1}
```

## 150 现网（systemd + host 进程）

现网没走 compose，手动两步：

1. 起 jev 容器（命令见 `deploy/jev/turn_endpoint_server.py` 文件头；挂 `/root/jev-npu:/jev`、`/root/kunyu-app/deploy/jev:/app:ro`、`--port 18022`，卡 3）。
2. 给 `kunyu-app` 加 env：`KUNYU_HOME_TURN_ENDPOINT_URL=http://127.0.0.1:18022/prob`，然后 `systemctl restart kunyu-app`。

Smart Turn：仓库代码已默认开启。150 上还需要可 import 的 `onnxruntime` 和模型文件：

- 模型：`/root/kunyu-app/models/smart-turn-v3.2-cpu.onnx`；
- onnxruntime：`/root/kunyu-turn/deps`（1.23.2，`pip install --target`），通过 systemd drop-in
  `/etc/systemd/system/kunyu-app.service.d/smart-turn.conf` 的 `PYTHONPATH` 暴露。

缺任何一个时 `TurnDetector.is_complete` 返回 True（等同旧行为），不会报错。

## 开关与回滚

| 想要 | 操作 |
|---|---|
| 关 Smart Turn | `HOST_SMART_TURN=0`（false/off/no 亦可）后重启 `kunyu-app` |
| 关首页句尾判定 | 去掉 `KUNYU_HOME_TURN_ENDPOINT_URL`（或设为空）后重启 |
| 调阈值/次数/超时 | `KUNYU_HOME_TURN_ENDPOINT_THRESHOLD`（0.5）、`KUNYU_HOME_TURN_ENDPOINT_MAX_CONTINUES`（2）、`KUNYU_HOME_TURN_ENDPOINT_TIMEOUT`（0.8s） |
| 停 jev | `docker rm -f kunyu-jev`；app 侧 30 秒 backoff 后静默 fail-open |

## 注意

- Jev-Tiny 权重 CC BY-NC-SA 4.0（非商用）。
- 阈值 0.5 沿用 DuplexVoice 的 0.48 口径，尚未用首页中文对话语料标定。
