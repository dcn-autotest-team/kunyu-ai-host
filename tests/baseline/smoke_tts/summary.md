# 鲲语 150 性能基线

- 生成时间：2026-12-04T15:40:11+00:00
- 版本：`620b943bae3077838766cba00d7197860caeac7d-audiohotfix-ttshotfix`
- 主机/架构：kuntai / aarch64 / 5.15.0-25-generic
- 配置：ASR `http://127.0.0.1:18800`，TTS `http://127.0.0.1:8002`，LLM `http://127.0.0.1:18010/v1`，Render `http://127.0.0.1:18830`

## TTS（Qwen3-TTS 1.7B，8002）

| 指标 | 值 |
|---|---|
| 首字节 TTFB p50 | 1.07s |
| 首个音频样本 p50 | 1.07s |
| 预缓冲 2.5s 就绪 p50 | 3.50s |
| 整句合成完成 p50 | 7.99s |
| 供给比（音频秒/墙钟秒）p50 | 0.891x |
| 最大块间空档 p90 | 2.95s |

## 基线用途与复现

所有原始测量在 `tests/baseline/<run>/*.json`，媒体/日志在 `meeting_host/baseline/<run>/`。
复现：`venv/bin/python scripts/bench_baseline.py all --run <name>`。
优化时按上表逐项对比，禁止只报单句最快值；统一用 p50/p90 和同一测试集。

