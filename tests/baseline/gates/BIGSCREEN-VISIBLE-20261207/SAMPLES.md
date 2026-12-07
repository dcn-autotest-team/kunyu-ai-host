# 样本量与重复性（2026-12-07）

> 结论先说：**初始 n=1 不够**。已补到下面的样本；客户端大屏修复稳定通过。
> 仍有一个独立于本修复的 TTS 服务漂移：30 次 TTS 调用的 first_audio p50
> 1.317–1.391s，高于门禁阈值 1.2505s；这不是客户端代码，但不能说“全门禁完美”。

## 1. 客户端大屏修复

| 测试 | 样本 | 结果 |
|---|---|---|
| `IndexBigscreenVideoSelectionTest` 最终代码（工作树） | **6 测试 × 3 次重复 = 18/18** | 每次约 36s，全 PASS |
| 同一测试对 **已提交 HEAD**（干净 worktree） | 6/6 | PASS；证明提交本身自洽 |
| 受控旧/新代码复现 | old + new 各 1 组 | old: pc 1→2/stall 1；new: pc 1→1/stall 0 |
| **真实大屏 10min soak**（8016 + 真实 TTS/MuseTalk + show state `bigscreen=true`） | **109 采样 / 604.5s / 6 段 live TTS / 100 次进出大屏 / 后台 12s** | max frame age **62ms**、max dropped **7**、fps p50 **24.4**、pc **1**、stall **0**、session stable、errors **0** |
| 早期 8min smoke（错误地未置 show state bigscreen，仅为普通舞台） | 85 采样 | max dropped 7、pc1/stall0；**不作为大屏证据** |
| 早期 2min smoke（同上，普通舞台） | 48 采样 | **不作为大屏证据**，已由 10min 真实大屏取代 |

真实大屏 soak 的 `samples[*].bigscreen` 和 `samples[*].browser.bigscreen` **全部为 true**；
`display_set` 命令 ack `delivered=true/acked=true`。

## 2. E2E-A（全缓存，隔离 8016）n=5

| 运行 | opening | final→audio p50 | 转写/动作 |
|---|---:|---:|---|
| 123237 | 0.228 | 0.185 | 15 / 9 |
| 134246 | 0.224 | 0.269 | 15 / 9 |
| 134617 | 0.213 | 0.263 | 15 / 9 |
| 144758 | 0.244 | 0.238 | 15 / 9 |
| 145108 | 0.216 | 0.242 | 15 / 9 |
| **n=5** | **0.213–0.244（med 0.224）** | **0.185–0.269（med 0.242）** | 5/5 15/9 |

目标 0.5s；5/5 PASS。

## 3. E2E-B（8 缓存 + 1 live，隔离 8017）n=5

| 运行 | opening | live miss final→audio | 转写/动作 |
|---|---:|---:|---|
| 123605 | 0.211 | 2.158 | 15 / 9 |
| 134953 | 0.228 | 2.113 | 15 / 9 |
| 135321 | 0.210 | 2.147 | 15 / 9 |
| 145418 | 0.219 | 2.250 | 15 / 9 |
| 145728 | 0.214 | 2.230 | 15 / 9 |
| **n=5** | **0.210–0.228（med 0.214）** | **2.113–2.250（med 2.158）** | 5/5 15/9 |

目标 3.2s；5/5 PASS。2.250 略高于 v0.2.0 baseline 2.239，但远低于 3.2 目标；
与 TTS 服务漂移一致，需要单独处理。

## 4. Components 与 TTS 服务漂移

- components gate：121844 PASS（TTS WARN）、135719 PASS（TTS WARN）、
  140003 **FAIL（仅 TTS）**。
- 6-rep TTS（30 次调用）复测两次：

| run | first_audio p50 | prebuffer p50 | max_chunk_gap p90 | 对比阈值 |
|---|---:|---:|---:|---|
| 20261207_tts6 | 1.391 | 2.420 | 2.015 | first/prebuffer **FAIL**；gap PASS |
| 20261207_tts6b | 1.317 | 2.376 | 1.961 | first/prebuffer **FAIL**；gap PASS |
| 门禁阈值 | 1.2505 | 2.2212 | 2.0734 | — |

结论：**TTS 共享 8002 当前比 v0.2.0 基线慢约 16–25%**，不是客户端修复引入的；
客户端修复不碰 TTS。要“接近完美”必须先解决这个独立服务/资源问题（专用 TTS 实例
或经批准的基线变更），不能改松阈值。

## 5. 仍未覆盖

- 真实 Windows Chrome 的窗口遮挡（headless 用停止 rVFC + 强制 `#bigscreen` 模拟）。
- 真实 Wi‑Fi/VPN 抖动、60min 会议、真实麦克风/系统音频。
- TTS 服务在长时间会议后的漂移根因（需要独立排查/专用实例）。
