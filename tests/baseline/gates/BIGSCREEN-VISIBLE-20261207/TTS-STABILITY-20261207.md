# TTS 共享 8002 稳定性复测（2026-12-07）

两次 6-rep（每 rep 5 条，共 30 次调用），同一 m01 / prebuffer 1.92 / IC12：

| run | first_audio p50 | prebuffer p50 | max_chunk_gap p90 | supply p50 |
|---|---:|---:|---:|---:|
| tts6  | 1.391s | 2.420s | 2.015s | 0.989 |
| tts6b | 1.317s | 2.376s | 1.961s | 0.964 |
| 门禁阈值 | 1.2505s | 2.2212s | 2.0734s | >=0.80 |

- `first_audio` / `prebuffer` 两次都高于门禁阈值；`max_chunk_gap` PASS。
- 同一时期官方 components 三轮：121844 PASS（TTS WARN）、135719 PASS（TTS WARN）、
  140003 FAIL（TTS first_audio/p90/prebuffer）；ASR/LLM/render 三路始终 PASS。
- 结论：**TTS 服务当前本身慢于 v0.2.0 基线**，不是客户端大屏修复引入；客户端
  修复不修改 TTS/预缓冲/阈值。要全门禁稳定需要专用 TTS 实例或经批准的基线变更，
  不能改松阈值。
