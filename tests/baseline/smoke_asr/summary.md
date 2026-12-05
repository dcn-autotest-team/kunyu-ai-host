# 鲲语 150 性能基线

- 生成时间：2026-12-04T15:39:51+00:00
- 版本：`620b943bae3077838766cba00d7197860caeac7d-audiohotfix-ttshotfix`
- 主机/架构：kuntai / aarch64 / 5.15.0-25-generic
- 配置：ASR `http://127.0.0.1:18800`，TTS `http://127.0.0.1:8002`，LLM `http://127.0.0.1:18010/v1`，Render `http://127.0.0.1:18830`

## ASR（SenseVoice int8，18800）

| 指标 | 值 |
|---|---|
| 单次请求延迟 p50 / p90 | 0.08s / 0.11s |
| RTF（延迟/音频时长）p50 | 0.0261 |
| 吞吐（音频秒/墙钟秒） | 40.257x |
| CER（基线会议 15 段） | 0.0368 |
| VAD 600ms + 推理：说完→final | 0.73s |

## 基线用途与复现

所有原始测量在 `tests/baseline/<run>/*.json`，媒体/日志在 `meeting_host/baseline/<run>/`。
复现：`venv/bin/python scripts/bench_baseline.py all --run <name>`。
优化时按上表逐项对比，禁止只报单句最快值；统一用 p50/p90 和同一测试集。

