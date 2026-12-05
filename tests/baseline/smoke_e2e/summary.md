# 鲲语 150 性能基线

- 生成时间：2026-12-04T15:41:36+00:00
- 版本：`620b943bae3077838766cba00d7197860caeac7d-audiohotfix-ttshotfix`
- 主机/架构：kuntai / aarch64 / 5.15.0-25-generic
- 配置：ASR `http://127.0.0.1:18800`，TTS `http://127.0.0.1:8002`，LLM `http://127.0.0.1:18010/v1`，Render `http://127.0.0.1:18830`

## 端到端（166s 双人会议，真实 WebRTC）

| 指标 | 值 |
|---|---|
| 总运行时长 | 0.00s |
| 转写条数 / 主持动作 | None / None |
| ASR 说完→final p50 | 0.00s |
| ASR CER（匹配段） | None |
| 转写 final→主持动作入队 p50 | 0.00s |
| 动作入队→主持人首声 p50 | 0.00s |
| **用户说完→主持人首声 p50** | **0.00s** |
| 开场首声（feed→首个音频） | 0.00s |

## 基线用途与复现

所有原始测量在 `tests/baseline/<run>/*.json`，媒体/日志在 `meeting_host/baseline/<run>/`。
复现：`venv/bin/python scripts/bench_baseline.py all --run <name>`。
优化时按上表逐项对比，禁止只报单句最快值；统一用 p50/p90 和同一测试集。

