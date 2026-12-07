# PLAYBACK-DEEP-SOAK-90-20261207 — 合成媒体播控长稳

> PASS 10 ｜ FAIL 0 ｜ WARN 0 ｜ SKIP 0
> 隔离 18059；真实 index.html tone + console 监看；周期命令/开关/重连；无 NPU。

| 检查 | 结果 | 证据 |
|---|---|---|
| 长稳实际时长 >= 目标 | **PASS** | elapsed=90.0min target=90.0min |
| 每分钟采样数量 | **PASS** | samples=90 |
| 监听绝大多数时间有效 | **PASS** | on_loops=2677/2677 |
| 舞台在线率 >=90%（含计划内重连窗口） | **PASS** | online=100.0% offline_minutes=[] |
| 舞台 monitorActive 有效率 >=85% | **PASS** | active=100.0% |
| 每分钟均有 PCM 上行（允许少量重连窗口） | **PASS** | zero_minutes=0/89 |
| 应用 RSS 增长有界（<200MB） | **PASS** | rss=42.5->56.4MB |
| 最后监看关闭 -> active=false + 舞台停 tap | **PASS** | server=False stage=False seq=12 |
| 最后监看关闭后 PCM 上行停止 | **PASS** | audio_calls=264045->264045 |
| 长稳期间无页面 JS 异常 | **PASS** | errors=[] |
