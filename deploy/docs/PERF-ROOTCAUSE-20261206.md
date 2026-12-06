# 鲲语 AI 主持端到端性能根因报告（2026-12-06）

> 范围：150 生产 8010（WebRTC + 主持链路）、TTS 8002、渲染 18830、ASR 18800、LLM 18010；隔离 A/B 8016 + TTS 18817；隔离浏览器 8021。
> 目标：解释用户反馈的“数字人首次连接慢、吐字慢、响应慢”，给出可测量基线、根因、修复清单和门禁计划。
> 状态（2026-12-06）：P0 修复已应用到 150 生产 8010（`config.yaml`/`.env`/代码/缓存已更新，服务重启一次）。首次连接、m01 cache-hit 8026（0.231s/34.4ms/0 >80ms）、m01 生产 replay（9/9）、p192 final live run2（7 cache+2 live，0 >80ms）均已实测。结论：首次连接/固定句缓存/live onset/PCM gap 达标；live feed→first audible 3.276s 与 live Q&A ASR→audio ~4.0s 未达原 <2.5/<3.2 目标；60min/真实麦克风/完整 §8 门禁仍未验证。
> 约束：本文只写证据与结论，不修改代码/生产。已实测的“修复后”数值标注来源；未验证项只保留在“剩余风险”。

## 0. 口径与证据分级

本文严格区分四类数据，避免把不同环境的数字混在一起：

| 标记 | 环境 | 用途 | 注意 |
|---|---|---|---|
| `[生产]` | 150 `8010` + `8002` + `18830` | 用户实际链路 | 日志无毫秒时间戳，按行序/会话块关联 |
| `[隔离A/B]` | `/tmp/kunyu-e2e-ab-79r2V7aJ`，`8016` + `18817` | 控制变量 A/B（a–f） | 代码是带 startup-reserve/bridge 的实验快照；18817 不是生产 8002 |
| `[隔离浏览器]` | `/tmp/perf-e2e/baseline`，`8021` + `8002` | 首次连接/浏览器首帧 | 标注 `baseline-yanwh-coTenancy`，受并发 TTS 探针污染，只作方向性证据 |
| `[直测]` | 8002/18817 顺序 TTS bench | 音色供给能力 | 区分 clean 顺序测量与并发/共租测量 |

两个关键定义：

- **TTS `first sound`**：`OmniTTS` 把首批 PCM 写进 avatar/render 队列的时刻，不等于扬声器可闻时刻。legacy 路径（`REMOTE_RENDER_AUDIO_FIRST=0`）还要等首片渲染/解码；audio-first 路径则受 pacer 的 startup reserve 影响。本文把 receiver 收到的第一个语音事件 start 称为 **first audible**，把 `OmniTTS first sound` 单独标注。
- **PCM gap**：receiver 在一条已闭合发言（speech event start→end）内，相邻 PCM 帧接收间隔的最大值；统计 `>80ms` 的样本数和“含 >80ms 间隙的发言条数”。它不是严格意义的声学静音，但可作为欠载/断档证据。

---

## 1. 结论先行

### 1.1 根因排序（按对用户三类症状的贡献）

| # | 根因 | 症状 | 严重度 | 置信度 | 一句话证据 |
|---|---|---|---|---|---|
| R1 | **首次连接在客户端硬等 ICE 最多 5s，服务端 aiortc 又因 STUN 再等 0.5–5s，音色列表再等最多 1.2s** | 首次连接慢 | P0（已修复） | 高 | 旧 `host.html:2354` 5s 定时器；浏览器 `iceMs` p50 3833ms/max 5016ms；同一 aiortc 配置无 STUN 0.0s、带 `stun.miwifi.com` 实测 5.0s；`/offer` 日志 0.54/1.54/3.54/3.72/5.02s；修复后生产 `/offer` 0.02–0.03s、m01 浏览器 firstFrame 252.6/435.6ms（上一轮 263.4/395） |
| R2（修复前） | **修复前生产实际选用的 `yanwh` 音色本身慢：first chunk 1.52–1.57s、供给 0.71–0.87x 实时（短句 0.71–0.79，长样本约 0.87）**；叠加 `prebuffer_sec=2.5` 与 1.92s 块粒度，凑满缓冲要 4.65–5.79s | 吐字慢/首音慢 | P0（已修复；live 首音待） | 高 | clean 顺序直测：yanwh 5s 短句用 6.6–6.8s（约 0.74–0.76x），长样本 13.2s 音频用 15.2s（约 0.87x）；生产 yanwh 会话 `first sound` 4.65/5.79s；修复后默认 m01 1.19x；m02 1.05–1.24x 为早前候选，f03 1.13x 为历史 |
| R3（修复前） | **缓存音色不匹配：33 条 wave 固定句全是 `zh_meet_f03`，浏览器会话用 `yanwh`，固定句全部 miss，退回实时 TTS；修复后 51 条（33 f03+9 m02+9 m01）且 m01 baseline 9/9 hit** | 开场/推进/收尾慢 | P0（已修复） | 高 | `ClipStore.lookup(f03)=True`、`lookup(yanwh)=False`；缓存 key 含 voice；生产日志历史共 80 次 hit（含 a36/ref1 与 f03），yanwh 会话 0 hit |
| R4（修复前） | **修复前生产是 legacy 音视频同队列（`AUDIO_FIRST=0`），首片 2.1s 素材渲染约 0.78–1.06s，TTS 队列首声之后还要叠加首片渲染/解码才可闻**；且生产 `tts/omnitts.py` 的 prerender 调用在预缓冲阈值之后，与 PLAYBACK 修复版相反。**修复后 `AUDIO_FIRST=1`，该 prerender-order 路径被绕过，不再是剩余阻塞；`stun: ''` 已应用。** | 首音慢、口型/声音不同步 | P0（已修复） | 高（代码） / 中（贡献量） | 生产 `first sound` 4.65–5.79s（修复前）；首片 render 中位 0.83s；PLAYBACK 快照先 prerender 再 flush，生产文件后 prerender 且 mtime 02:46，早于 06:34 部署记录；修复后 audio-first 路径不调用该 prerender |
| R5（修复前） | **修复前生产 audio-first 关闭（legacy 同队列）；A/B 基线还是 2.4s 后片且无 startup bridge**，TTS 供给不足时句内欠载；A/B c/e 9 条发言中 8 个 `>80ms` 间隙，f（1.28 首片 + 0.64 bridge + 2.0 后片 + 0.8 reserve）为 0。**修复后生产已开 audio-first + 1.92/1.6/1.2 + reserve 0.8；m01 cache 8026 与 p192 final live run2 均 0 个 >80ms；live Q&A ASR→audio 4.037s 未达 <3.2。** | 吐字断档/越说越慢 | P1（cache-hit 已修复；live 待验证） | 高 | A/B receiver：a 2 个、b 8 个、c 8 个、d 1 个、e 8 个、f 0 个 `>80ms` gap；f max gap 34.3ms；8026 cache max 34.4ms/0 >80ms；p192 final live 0 >80ms；live Q&A 4.037s 未达 |
| R6 | **问答链路 LLM 非流式（`max_tokens=64`，等整句完成才发 TTS）**，ASR final→主持句 0.5–1.0s；再叠加 TTS/渲染 | 响应慢 | P1 | 中 | A/B f 真实问答：ASR final→host line 0.985s，→audio 3.154s；QA20 20 条 p50 2.64s；生产/隔离 yanwh `posted→audio` p50 5.64s（污染数据） |
| R7 | **共享 8002 并发/共租退化**：8002 对并发请求排队/串行（测量负责人说明），他人头像构建/探针可把 first chunk 从 0.9s 拉到 5.85–6.8s，15s 读超时后走兜底 | 偶发极慢、首音 10s+ | P1 | 中高 | `/tmp/perf-e2e/baseline` 标注 `coTenancy`，first chunk max 5.85s、first sound max 14.65s；PLAYBACK 文档记录构建期 first chunk 6.807s、并发 1.25/1.71s |
| R8 | **形象真实感上限**：v2 素材 1920×1080/286 帧，但仍是风格化插画，脸 bbox 180–188×231–243px，MuseTalk 内部 256 处理，输出 1920×1080 | 观感“不像真人” | P2 | 高 | `AVATAR-REALISM-20261206.md`、`AVATAR-WAVE-DEPLOY-20261206.md`、cache meta width/height |

### 1.2 一句话结论

- **首次连接慢不是 WebRTC 本身慢，而是两端都在为“可能的外网 NAT”等 STUN**；局域网根本不需要 STUN，外网对称 NAT 又必须 TURN，旧 STUN 是“对内网无收益、对外网不解决问题”的双重等待。**修复已应用：LAN 默认无 STUN、ICE 上限 600ms、服务端 `stun: ''`；生产 m01 firstFrame p50 252.6ms（run 252.6–263.4）/max 435.6ms，约为修复前的 1/15，目标 <=1.5s 已达成。**
- **吐字慢的第一贡献不是渲染，而是音色 + 预缓冲水位**：修复前生产实际用 `yanwh`，它只有 0.71–0.87x 实时；`prebuffer=2.5s` 要等 1.92s 块边界，实际凑到 3.92s 音频时已经过了 4.65–5.79s。
- **缓存本来可以把开场降到 0.212s，但修复前 33 条缓存全是 f03，实际会话用 yanwh，全部 miss；修复后 51 条、m01 baseline 9/9 hit**。
- **A/B profile f 已证明“1.28 首片 + 0.64 bridge + 2.0 后片 + audio-first + 0.8 reserve”可做到 first audible 2.31s、9 条发言 0 个 >80ms gap**；但它用的是 18817 和实验代码快照，不能直接等同生产 8002；修复已按 m01/缓存/1.92/audio-first 上线，live-path 与完整门禁仍待补。

### 1.3 最终达标判定（2026-12-06，m01 + prebuffer 1.92）

| 目标 | 最终实测 | 判定 |
|---|---|---|
| 首次连接 firstFrame | 生产 8010 最终 run 435.6/252.6/252.1ms；p50 252.6（run 间 252.6–263.4）、max 435.6ms | **达标**（<1.5s） |
| 固定句缓存 | 9/9 hit；first audible 0.231s；cached posted→audio p50 0.056/max 0.062 | **达标**（<0.5s） |
| live opening first sound | 2.297s（<2.5s） | **达标**（onset） |
| live opening feed→first audible | 3.276s（baseline 5.64–5.9s，约 1.8x 改善） | **未达**（原 <2.5s 目标） |
| live answer first sound | 2.193s（<2.5s） | **达标**（onset） |
| live Q&A ASR final→audible | cache lines p50 0.259s；live answer max **4.037s**（baseline ~5.6–6s） | **未达**（原 <3.2s p95 目标；~4.0s） |
| PCM >80ms gap（最终 clean run） | 7 cache + 2 live，**0** 个 >80ms；max gap 30.2ms | **达标**（0） |
| live 30 字 answer 1.28 → 1.92 | 1.28 下 2 个 157/275ms；1.92 下 **0** | **已修复** |
| 形象真实感 | 仍为风格化插画（1920×1080/286 帧） | **未达**专业真人级（素材/模型上限） |

结论：**首次连接、固定句缓存、live onset、PCM 0 gap 达标；live opening 端到端 3.28s 和 live Q&A ASR→audio ~4.0s 仍未达原 <2.5/<3.2 目标**。这两项是“已明显改善但未达标”，不能写成全面达标。

---

## 2. 用户症状 → 根因 → 证据

| 用户症状 | 直接根因 | 证据（精确路径/行） | 备注 |
|---|---|---|---|
| “首次连接要等很久” | 客户端 ICE 5s + 服务端 STUN 0.5–5s + 音色列表 1.2s | `web/host.html:2282-2288`（两个 STUN）、`:2354`（5000ms）、`:2367`（1200ms）；`server/rtc_manager.py:104-106`（服务端也挂 STUN）、`:131-132`（setLocalDescription）；浏览器 `iceMs` p50 3833/max 5016；`/offer` 3.54/3.72/5.02s | 局域网 host candidate 不需要 STUN |
| “数字人半天不张嘴/首音慢” | yanwh 0.71–0.79x + prebuffer 2.5/1.92s 块 + 首片 render | 生产 yanwh `first sound` 4.65/5.79s；`OmniTTS buffer flush: audio=2.64s, waited=4.65s`、`3.92s, waited=5.79s`；首片 render 1.05–1.06s；clean 直测 yanwh 1.52–1.57s first chunk | `first sound` 是 TTS 队列时刻，实际可闻还要加渲染/解码 |
| “说话中间断、越说越慢”（修复前） | legacy 同队列 + 2.4s 后片/无 bridge；TTS 供给不足 | A/B c/e 9 条发言 8 个 >80ms gap，max 1494/537ms；f 0 gap；生产/隔离 yanwh `pcm_gaps_over_80ms_total=7`（污染） | f 的 bridge 0.64 是唯一 0 gap 组合 |
| “问一句要等很久才回答” | ASR 判停（未埋点）+ LLM 非流式 64 tokens + TTS + 首片渲染 | A/B f 真实问答：final→line 0.985s、→TTS 2.349s、→audio 3.154s；QA20 p50 2.635s；生产 yanwh `posted→audio` p50 5.64s（污染） | ASR final 之后才计时，不含 VAD 判停 |
| “开场/推进句慢，但有时又很快” | 固定句缓存命中与否 | 生产日志历史 80 次 cache hit（a36/ref1 与 f03），yanwh 0 hit；33 条 wave 全 f03；`lookup(f03)=True, lookup(yanwh)=False`；cache hit 开场 E2E 0.212s | 换音色必须重建 cache |
| “数字人不像真人” | 素材/模型上限 | v2 1920×1080/286 帧、脸 180–240px、仍为风格化插画；输出 1920×1080 | 不是延迟问题 |

---

## 3. 端到端时延预算

### 3.1 首次连接（页面加载 → 首帧视频）

`[隔离浏览器]` `/tmp/perf-e2e/baseline/browser/browser_summary.json`，8021 + 8002，voice=yanwh，3 次：

| 阶段 | 实测 | 说明 |
|---|---:|---|
| 页面 goto | 122.8ms | `page_load_goto_ms` |
| navigation responseEnd | 13.6ms | `responseEnd` |
| DOMContentLoaded / load | 96.3 / 120.1ms | `page_load_navigation` |
| ICE gathered | p50 **3833.1ms**，max **5015.9ms**，min 252.2ms | `iceMs.values=[252.2, 5015.9, 3833.1]`；min 证明 LAN 可 0.25s |
| `/offer`（从点击起算） | p50 3870ms，max 5554ms，min 290.7ms | 含 ICE；服务端日志另计 |
| track 可用 | p50 3872.9ms，max 5557.5ms | `trackMs` |
| readyState≥2 | p50 3976.7ms，max 5649.8ms | `ready2Ms` |
| **firstFrame** | **p50 3963.0ms，max 5645.6ms，min 392.9ms** | `firstFrameMs` |
| 服务端 `/offer` 日志 | 典型 0.01–0.03s；异常 0.54/1.54/3.54/3.72/5.02s | [生产] `app.log`；6 次 ≥3.5s |
| 音色等待 | 硬上限 1200ms | `host.html:2367`；音色已加载时通常 0 |
| **最坏合计（估算）** | 5.0s ICE + 1.2s voice + 5.0s server ≈ **11.2s** | 仅当两端 STUN 都卡；不是实测单次总和 |
| **生产修复后（8010，m01，Playwright 3 次）** | ICE 约135–165ms；offer 约165–194ms；firstFrame **435.6/252.6/252.1ms（p50 252.6ms，max 435.6ms；上一轮 p50 263.4）** | `[生产/修复后]` `/tmp/perf-prod/browser/prod_browser_m01.json`；stale `yanwh` 已迁移 `zh_meet_m01`；早前 m02 候选 run 为 ICE 133/135/145、firstFrame 365/262/268 |

结论：修复前**首帧 p50 约 3.96s、max 5.65s**，直接原因是 ICE 的 3.8–5.0s 等待；服务端 `/offer` 在生产日志还能再叠加 3.5–5.0s。页面本身只有约 0.12s，不是瓶颈。

修复后（m01）：ICE 135–165ms、offer 165–194ms、firstFrame 263–395ms；**p50 263.4ms、max 395ms，约为修复前的 1/15，局域网目标 <=1.5s 已达成**。外网仍需 TURN 单独验证。

### 3.2 开场首音（feed/开场句 → 可闻）

| 路径 | 实测 first audible | TTS first sound | 备注 |
|---|---:|---:|---|
| 缓存命中（E2E-A，9/9 hit） | **0.212s** | 不适用 | `[隔离/缓存]` PLAYBACK gate；1.6s 后片 |
| 生产 yanwh（用户复现窗口） | 未单独埋点；`posted→webrtc audio` p50 **5.64s**、max 14.65s | 5.41–5.79s，p50 5.64s | `[隔离浏览器/污染]` `/tmp/perf-e2e/baseline`；`coTenancy` |
| 生产 f03/spark 会话日志 | 未单独埋点 | f03 3.49–3.60s；spark 1.85–4.09s | `[生产]` app.log 尾部 f03/spark 会话 |
| A/B a（legacy，prebuffer 2.5，first 2.1，18817） | **5.53s** | 4.06s | `[隔离A/B]` a/result.json；2 个 >80ms gap |
| A/B f（audio-first，prebuffer 1.28，first 1.28，bridge 0.64，18817） | **2.31s** | 1.46s | `[隔离A/B]` f/result.json；0 个 >80ms gap（隔离，不等于生产） |
| **生产修复后 m01 baseline（9/9 cache hit）** | **0.231s（8026）** | 不适用（缓存路径） | `[生产/修复后]` m01 166s replay 9/9；8026 cache run2 9/9、first audible 0.231s；m02 8023 0.14s 仅历史候选 |

说明：A/B a 的 `TTS first sound=4.06s` 与 first audible 5.53s 的 1.47s 差值，主要是首片 render/解码；f 的 0.85s 差值主要是 startup reserve 0.8 + pacer lookahead。

目标：实时开场 **<2.5s**；缓存命中 **<0.5s**。修复后 m01 9/9 固定句命中、cache-hit first audible 0.231s 已确认；live opening first sound 2.297s（onset 达标）、feed→first audible 3.276s（未达 <2.5）。

### 3.3 用户提问（ASR final → 可闻）

A/B f 的 3 条 answer 中，普通主持回应 2 条、真实问答 1 条；QA20 是 20 条问答的独立回放：

| 阶段 | A/B f 普通 answer（n=2） | A/B f 真实问答 l6 | QA20（n=20） | 说明 |
|---|---:|---:|---:|---|
| ASR final → host line | 0.003s | **0.985s** | p50 0.504s，max 1.18s | 问答要等 LLM/KB；普通回应是预决策 |
| host line → TTS first sound | 1.60–1.63s | 1.364s | 1.97s（2.479-0.507） | 含首包 + 预缓冲 |
| TTS first sound → WebRTC audio | 0.803/0.805s | 0.805s | 0.156s | f 有 0.8 reserve；QA20 是 0.15 reserve |
| audio → first video | 0.029s | 0.029s | 1.027s | f 首片已预渲染；QA20 audio-first 丢迟到视频 |
| **ASR final → first audible** | **2.43s** | **3.15s** | **p50 2.64s，min 2.46，max 3.29** | f 的 3 条中位 2.43s |
| `[生产/污染] posted→audio` | — | — | p50 **5.64s**，max 14.65s | yanwh + 8002 共租；只作方向性 |

生产 yanwh 的 +5s 不是单点：LLM 0.3–1.0s、yanwh first chunk 1.5–1.7s、prebuffer 凑 1.92/3.92s 块 4.6–5.8s、首片 render 0.8–1.1s。**其中最大项是 yanwh 供给 + prebuffer 水位**，不是 LLM。

目标：问答 p50 **<2.5s**、p95 **<3.2s**（从 ASR final 起算，不含 VAD 判停）。生产 p192 final run2（8028）已测 live Q&A：first sound 2.193s、ASR→audio max 4.037s、PCM 0 gap；**ASR→audio 未达 <3.2**，不能写成 Q&A 达标。

### 3.4 每句渲染

| 指标 | 生产 app.log（n=3018 chunks） | 隔离 perf-e2e（污染，n=54） | 说明 |
|---|---:|---:|---|
| render 中位 | **0.82s** | 0.78s | 单片 render |
| p90 | 0.95s | 1.06s |  |
| p99 | 1.07s | — |  |
| max | 2.44s | 3.79s | 偶发尖峰 |
| first chunk render 中位 | 0.83s | — | 1086 个 first chunk |
| first chunk render max | 2.44s | — | 渲染服务冷启动/排队 |

结论：**单片 render 不是主要瓶颈**（p90 0.95s），主要瓶颈是“首片被排在首声之后”和“后片供给不足”。1.6s 后片在 PLAYBACK 修复后已把 9 次复测的空洞从 2–10 个降到 0；生产 `.env` 已是 1.6/1.2。生产修复后的 166s replay baseline 全部命中缓存，不触发 live render；p192 live run2 的 render p50 0.93s/p90 1.00s（n=25 chunks），gap 0。

### 3.5 基线 vs 目标 vs 修复后（汇总）

| 指标 | 修复前（实测） | 目标 | 修复后（最终 m01 + p192） |
|---|---:|---:|---:|
| 首次连接首帧 | p50 3.96s / max 5.65s（隔离浏览器，污染）；最坏估算 11.2s | LAN <1.5s | **m01 p50 252.6ms（run 252.6–263.4）/ max 435.6ms；已达成（8010 Playwright 3 次）** |
| 开场实时首音（live） | yanwh p50 5.64s / max 14.65s（污染）；f03 log 3.49–3.60s；spark 1.85–4.09s | first sound <2.5s | **first sound 2.297s：onset 达标；feed→first audible 3.276s：原 <2.5s 未达** |
| 开场缓存命中 | 0.212s（9/9 hit，修复前 f03 E2E） | <0.5s | **0.231s（8026 m01，9/9 hit）；已达成** |
| 问答 live | yanwh posted→audio p50 5.64s（污染，含渲染后）；f 2.43s；QA20 2.64s | first sound <2.5s / ASR→audio p95 <3.2s | **first sound 2.193s 达标；ASR→audio max 4.037s 未达 <3.2** |
| PCM >80ms gap（m01 cache-hit） | A/B a 2、b 8、c 8、d 1、e 8、f 0；perf-e2e yanwh 7（污染） | 0 | **0；max 34.4ms（8026，9/9）** |
| PCM >80ms gap（live p192） | 1.28 下 30 字 2 个 157/275ms | 0 | **0（8028 final：7 cache+2 live；max 30.2ms）；1.28 的 2 gap 已修复** |
| 单片 render（live p192） | p50 0.82s / p90 0.95s | p95 <1.1s | **p50 0.93s / p90 1.00s / max 1.05s（p192 log，n=25 chunks）** |

### 3.6 生产修复后实测（2026-12-06）

> 本节只列已由生产/独立测试验证的项。最终 m01 生产 replay 9/9 cache hit、audio 49.18s、minutes 1477、errors null 已验证；m01 cache-hit 8026 run2 已测 first audible 0.231s、max gap 34.4ms、0 >80ms。早前 m02 8023 cache-hit 0.14s/28.8ms 仅作历史候选。p192 final run2（8028）：7 cache + 2 live，0 个 >80ms gap；opening/answer first sound 2.297/2.193s；feed→first audible 3.276s；live Q&A ASR→audio ~4.0s（未达 <3.2 目标）。

#### 3.6.1 已应用的生产配置

| 位置 | 修复后值 | 验证 |
|---|---|---|
| `config.yaml` | `REF_FILE: zh_meet_m01`、`omni_tts_prebuffer_sec: 1.92`（live gap 后由 1.28 上调）、`stun: ''` | 文件实测；服务 active |
| `.env` | `REMOTE_RENDER_AUDIO_FIRST=1`、`...STARTUP_RESERVE=0.8`、`FIRST_CHUNK_SEC=1.28`、`FIRST_MIN_SEC=1.28`、`CHUNK_SEC=1.6`、`CHUNK_MIN_SEC=1.2`、`MAX_CLIPS=128` | 文件实测 |
| 代码 | `audio_first.py` startup reserve；`remote_m150_avatar.py` pacer reserve；`omnitts.py` 慢音色 prebuffer clamp；`host.html`/`index.html` LAN 无 STUN、600ms ICE 上限、saved-voice 迁移；缓存 prebuild 脚本/测试 | 代码行见 10.2；patch sha256 见 3.6.4 |
| 缓存 | 33 f03 + 9 m02 + 9 m01 = **51 条 wave clips**；m01 为最终 baseline（opening 10.64s/266f、answer 5.68/5.84/6.0s、prompt 2.88s、advance 5.28/4.88s、time_check 2.24s、closing 5.84s） | `meta.json` 计数：33 f03 + 9 m02 + 9 m01；`/tmp/perf-cache/build_m01.log` |

#### 3.6.2 首次连接（8010，Playwright，stale localStorage=yanwh）

| 指标 | 3 次实测 | p50 / max | 修复前 |
|---|---:|---:|---:|
| 语音迁移 | 3/3 迁移 `yanwh -> zh_meet_m01` | — | 修复前保持 yanwh；m02 为早前候选 |
| ICE complete | 约 135–165ms（最终 run 与上一轮同序） | — | ICE p50 3833ms / max 5016ms |
| offer answered | 约 165–194ms（最终 run 与上一轮同序） | — | offer p50 3870ms / max 5554ms（含 ICE） |
| first frame / ready（1.92 restart 后最终 run） | **435.6 / 252.6 / 252.1ms** | **252.6 / 435.6ms** | firstFrame p50 3963ms / max 5646ms（上一轮 p50 263.4） |

结论：生产 8010（m01，1.92 restart 后）**firstFrame p50 252.6ms（run 间 252.6–263.4）、max 435.6ms，约 15x 改善；LAN 目标 <=1.5s 已达成**。证据：`/tmp/perf-prod/browser/prod_browser_m01.json` 与最终 browser run；早前 m02 候选 run 仅作历史。

8023 隔离复测（早前 m02 候选、production cache，3 次；仅历史，最终 m01 见 8028）：

| 指标 | 8023 实测 | p50 / max |
|---|---:|---:|
| ICE complete | 135 / 136 / 140ms（p50 135.6，max 140） | 135.6 / 140ms |
| offer answered | 166 / 167 / 168ms（p50 166.8，max 168.4） | 166.8 / 168.4ms |
| firstFrame | 265.7 / 279.2 / 279.7ms | 279.2 / 279.7ms |
| playing | 235.2ms p50 | 235.2ms |
| 错误 | 0 | — |
| 分辨率 | 1920×1080 | — |

#### 3.6.3 生产 8010 166s replay（m01，缓存路径）

| 项 | 实测 |
|---|---|
| session | `ce72ad73-73c6-4a25-8f76-68a10fa9f0b3` |
| 时长 | 166s（full replay） |
| 固定句 cache hit | **9/9**（opening、answer、prompt、advance、time_check、closing 全命中） |
| transcript | 15 |
| 纪要 | 1477（runner 统计；UTF-8 文件 3133 字节） |
| 输出音频 | 49.18s |
| 错误 | `tts_error=null`、`render_error=null`、`render_audio_only=false`；无异常 |
| 证据 | `/tmp/perf-prod/receiver-m01/result.json`、`/tmp/perf-prod/runner-m01.log`、`/tmp/perf-e2e/postfix/app.log` |

m01 cache-hit 复测（8026 fresh，9/9 hits；缓存路径不受 prebuffer 值影响）：

| 项 | 实测 |
|---|---|
| cache hit | **9/9 / 0 live** |
| feed→first audible | **0.231s** |
| cached posted→audio start | **p50 0.056s，max 0.062s（n=9）** |
| PCM max gap | **34.4ms** |
| >80ms PCM gap | **0** |
| 输出音频 | 49.18s |
| transcript | 15 |
| 错误 | no errors |

m01 cache-hit run1（8/9，1 条 live 9 字回答）：live first sound 1.68s、live line 0 gap；随后一条 cached advance 出现 330.9ms gap，归因于并发 8025 测试/CPU。8026 run2 clean（0 >80ms）确认该 gap 非系统性问题。证据：`/tmp/perf-e2e/postfix/m01/summary_postfix-m01-cache-on.md`、`summary_postfix-m01-cache-on-9of9.md`。

m01 live/cache-miss 预演（prebuffer 1.28，随后已上调 1.92）：

| 场景 | 实测 |
|---|---|
| live opening miss（cache 副本移除 opening） | first chunk 0.96s；flush 1.28s at 1.74s；first sound 1.74s；feed→first audible **2.61–2.71s**；opening PCM gap **0** |
| live 30 字 answer | first sound 1.50s；audio start 2.31s；audio 6.96s；**2 个 PCM gap 157/275ms**（summary max 295.4ms） |
| 结论 | 1.28s jitter buffer 小于 TTS chunk-delivery stall；生产已改 `omni_tts_prebuffer_sec=1.92` 并重启 8010；**8028 final run2 已返回：opening/answer first sound 2.297/2.193s、0 gaps**；Q&A ASR→audio 4.037s 未达 <3.2 |

> 8028 final run2 已返回：7 cache+2 live 均 0 个 >80ms。1.28 的 opening 0 gap 与 30 字回答 2 gap 是同一 prebuffer 下的不同样本；1.92 修复了后者。

p192 final live/cache-miss run2（8028，prebuffer 1.92；opening + 30 字 answer 各移除一条缓存）：

| 项 | 实测 |
|---|---|
| cache hit / live | **7 / 2** |
| feed→first audible | **3.276s** |
| cached posted→audio start | p50 **0.054s**，max **0.056s（n=7）** |
| live posted→first sound | p50 **2.193s**，max **2.297s（n=2）** |
| opening live | first sound **2.297s**，audio start 3.102s，**0 gap** |
| 30 字 live answer | first sound **2.193s**，audio start 2.998s，**0 gap** |
| PCM >80ms gap | **0**（7 cache + 2 live；max gap 30.2ms） |
| ASR final→audible | cache lines p50 0.259s；live answer **max 4.037s**（含 LLM/决策 + 2.998s audio start） |
| transcript / errors | 15 / tts-render-asr null |

结论：**1.28 下 30 字 answer 的 157/275ms gap 在 1.92 下变为 0**；live opening/answer first sound 分别为 2.30/2.19s（<2.5s onset 达标）。但 feed→first audible 3.276s 未达原 <2.5s，live Q&A ASR→audio ~4.0s 未达原 <3.2s p95；这是“改善但未全面达标”。

早前 m02 候选的 8023 cache-hit 复测（历史，不代表最终 m01）：feed→first audible 0.14s、每条 cached line audio start 0.05–0.07s、PCM max gap 28.8ms、0 个 >80ms、audio 53.96s、transcript 15、errors null、minutes complete。

注意：0 gap 已由 m01 cache-hit 8026 run2 和 **p192 final run2（7 cache + 2 live）**确认；m02 的 0.14s/28.8ms 仍为历史候选。1.28 的 live 30 字 answer 157/275ms gap 在 1.92 下变为 0，可确认修复；但 live Q&A ASR→audio ~4.0s 未达 <3.2 目标。

#### 3.6.4 测试/门禁/补丁

| 项 | 结果 |
|---|---|
| targeted tests | 125 OK（fixer 报告） |
| curated unit tests | 217 OK，skip=1（fixer 报告） |
| optimization_gate dry-run | PASS：34 项 self-check，0 FAIL |
| 补丁 | `/root/kunyu-perf-fix/PERF-FIX.patch`，sha256 `b1ab5fea7a519cfb983ed995da119bdfa844e78f28a696e055e099ad45903df4` |
| 未报告 | §8 的 unit-only/components/E2E-A/E2E-B 四道门尚未在本轮报告中给出；**不能声称五道门全部通过** |

#### 3.6.5 音色切换理由（最终 m01）

- `zh_meet_m01` 为男声，是最终生产默认；5 句平均 ASR CER **2.61%**（n=5，样本小），与 m02/f03/yanwh 相同（音色替换未牺牲可懂度）。
- 供给：m01 **1.19x**、first chunk **~0.91s**；yanwh **0.71–0.79x**（短句；长样本约 0.87x）、first chunk 1.52–1.57s。m02 为早前候选（1.05–1.24x、0.89–0.92s），已随 m02/f03/f04 从生产音色库退休。
- 浏览器 stale localStorage `yanwh` 已一次性迁移到 m01；`f03/f04/m02/m04` 遗留选择也迁移到 m01（`host.html:1793-1795`）。

---

## 4. 首次连接分析

### 4.1 代码路径（客户端）

修复前 `web/host.html` 的连接顺序：

1. `new RTCPeerConnection` 时挂 `defaultIceServers`，硬编码两个 STUN：`stun.miwifi.com:3478`、`stun.chat.bilibili.com:3478`（旧 `host.html:2282-2288`）。
2. `createOffer` / `setLocalDescription` 后，等 `iceGatheringState === 'complete'`；同时设 5000ms 硬定时器（旧 `:2354`）。STUN 不可达时不会永久挂住，但要等满 5s。
3. 打印 `[host] ICE gathered after ...`（旧 `:2364`）。
4. `await waitForHostVoices(1200)`（旧 `:2367`）：音色库没加载完时最多再等 1.2s。
5. 才 POST `/offer`。

修复后（已应用）：

1. `isPrivateLanHost(location.hostname)` 为真时 `defaultIceServers=[]`；外网仍保留两个 STUN，可用 `window.KUNYU_ICE_SERVERS` 覆盖为 TURN（`host.html:2371-2377`、`index.html:2041-2047`）。
2. LAN `iceGatherMaxMs()` 返回 **600ms**；公网仍 5000ms（`host.html:2349-2352`、`index.html:1927-1930`）。
3. `waitForHostVoices(250)`；saved voice 已知时跳过等待（`host.html:2465-2468`）。
4. 生产 8010 最终 m01（1.92 restart）实测 ICE 约135–165ms、offer 约165–194ms、firstFrame 435.6/252.6/252.1ms；早前 m02 8023 实测 ICE p50 135.6ms、offer p50 166.8ms、firstFrame p50 279.2ms（历史候选）。

### 4.2 服务端也在等 STUN

`server/rtc_manager.py:104-106` 把 `config.yaml` 的 `stun` 传给 aiortc；`:131-132` 的 `createAnswer` + `setLocalDescription` 会触发 ICE gathering。

**根因 #1 的精确机制（修正）**：aiortc `rtcpeerconnection.py:858-859` 在 `setLocalDescription` 中执行 `# gather candidates` + `await self.__gather()`；`__gather()`（`:1105-1107`）对每个 ICE transport `await gatherer.gather()`。因此**服务端 `setLocalDescription` 会等 ICE gather 完成**；旧 `stun: stun.miwifi.com` 的 STUN 超时/重试会直接变成 `/offer` 的 0.5–5s 停顿。设 `stun: ''` 后生产 `/offer` 实测 0.02–0.03s。这不是“WebRTC 本身慢”，是服务端 STUN 等待。

我们用与生产相同的 aiortc 版本做了隔离测试（`/tmp/kunyu-analysis/ice_aiortc.py`）：

| 配置 | setRemoteDescription | createAnswer | setLocalDescription | 结果 |
|---|---:|---:|---:|---|
| 无 STUN | 0.0s | 0.0s | 0.0s | 立即完成 |
| `stun:stun.miwifi.com:3478` | 0.0s | 0.0s | **5.0s**（第 2 次） | 与生产 `/offer` 3.54/3.72/5.02s 同量级 |
| 生产修复后 `stun: ''` | — | — | — | `/offer` 0.02–0.03s；浏览器 m01 ICE 135–165ms |

生产 `/offer` 分布（`app.log`，共 108 次）：0.01–0.03s 共 79 次；0.05–0.08s 10 次；0.24–1.72s 13 次；**3.54/3.72/5.02s 共 6 次**。这说明服务端 STUN 不是理论风险，是实际发生过的 3.5–5s 停顿。

### 4.3 为什么局域网不需要 STUN

- 同一局域网/同一网段，浏览器和服务端都能拿到 **host candidate**（内网 IP:端口），直接连通即可；STUN 只用于发现 NAT 反射地址，对 LAN 没有收益。
- 当前默认还包含一个从 150 不可达的 `stun.chat.bilibili.com`。STUN 探测（`/tmp/kunyu-analysis/stun_probe.py`）结果：
  - `stun.miwifi.com` 有 binding response，RTT 190.8ms；
  - `stun.chat.bilibili.com` 1.5s 超时；
  - `stun.l.google.com` 1.5s 超时。
- 只要有一个 STUN 不回，ICE gathering 就可能拖到 5s 上限；浏览器 `iceMs` 的 252ms/3833ms/5016ms 三次正是“有时快、有时等满”的表现。

### 4.4 外网/NAT 的边界

`config.yaml:35-37` 已记录：服务端 NAT 为对称型，STUN 只增加直连机会，真正跨公网仍需要 TURN；2026-12-06 实测 NAT 映射端口随目的地址变化。因此：

- **不能简单把 STUN 全删了就宣布外网可用**；外网需要 TURN（或继续走现有 frp/SSH 路径代理，但 WebRTC 媒体仍要单独验证）。
- 正确做法是“按访问场景分 profile”：LAN 默认 `iceServers=[]`、`stun: ''`；外网显式 `window.KUNYU_ICE_SERVERS=[{urls:'turn:...'}]` 和 `config.yaml stun` 配 TURN。
- 现有 `window.KUNYU_ICE_SERVERS` 覆盖钩子（`host.html:2286-2288`）已经存在，可直接注入 TURN，不需要改默认代码。

### 4.5 首次连接结论

首次连接慢的 **P0 根因是双端 STUN 等待**：客户端最多 5s，服务端最多 5s，音色列表最多 1.2s。页面加载只有 0.12s，不是问题。**该修复已应用到生产：LAN 默认 `iceServers=[]`、ICE 上限 600ms、`waitForHostVoices(250)`、服务端 `stun: ''`；生产 m01 firstFrame p50 263ms/max 395ms，目标已达成。** 剩余事项：

1. ~~浏览器默认 ICE 改为空（LAN）~~ 已应用；当前 LAN 600ms 上限、250ms 音色等待；
2. ~~服务端 LAN profile `stun: ''`~~ 已应用；
3. ~~`waitForHostVoices` 改为“已加载则不等待”~~ 已应用（250ms 上限，saved voice 已知时 0 等待）；
4. 外网单独用 TURN，不把 STUN 当 TURN 用（仍未部署/未验证）。

---

## 5. 吐字/首音分析

### 5.1 音色供给是第一解释变量

2026-12-06 clean 顺序直测（无并发探针，8002，同一文本集）给出。生产最终默认 `zh_meet_m01`；m02 是早前候选、已从生产音色库退休；下表保留 yanwh 作为修复前基线。

| 音色 | first chunk | 供给（音频秒/墙钟秒） | 备注 |
|---|---:|---:|---|
| `yanwh` | **1.52–1.57s** | **0.71–0.79x**（5s 短句 6.6–6.8s 墙钟；长样本 13.2s 音频用 15.2s，约 0.87x） | 修复前生产实际选用；已迁移到 m01 |
| `zh_meet_f03` | 0.92–1.19s | **1.13x** | 历史缓存音色；33 条 f03 clip 保留；已从生产音色库退休 |
| `zh_meet_m01` | — | **1.19x** | 快男声候选 |
| `zh_meet_m02` | **0.89–0.92s** | **1.05–1.24x** | 早前候选；已从生产音色库退休；9 条 m02 clip 保留 |
| `zh_meet_m01` | **~0.91s** | **1.19x** | **最终生产默认**；男声；5 句 CER 2.61% 与 m02/f03/yanwh 相同 |
| `lele` | — | **0.92x** | 仍偏慢 |

生产日志按会话音色分组也一致：

| 音色 | 会话数/首声样本 | TTS first chunk p50 | TTS first sound p50 | max |
|---|---:|---:|---:|---:|
| `yanwh` | 54 个首声 | **1.63s** | **5.23s** | 8.49s |
| `zh_meet_f03` | 122 个首声 | 0.96s | 3.65s | 10.58s |
| `zh_meet_spark_yuchengdong` | 42 个首声 | 1.21s | 3.61s | 4.09s |

这不是“TTS 整体慢”，而是 **yanwh 这个音色在 8002 上只有 0.71–0.79x 实时**。它一旦被浏览器 localStorage 选中，就会一直用下去；缓存又是 f03，双重慢。修复后生产默认 m01（1.19x），并且 `omnitts.py` 对慢音色（yanwh/lele）保留 2.5s 预缓冲 clamp，避免用户强选时欠载。

### 5.2 prebuffer 2.5s 与 1.92s 块粒度

`tts/omnitts.py:557` 把 `prebuffer_sec` 换成 16k 样本阈值；`:596-598` 只有“当前累计 buffered_samples ≥ 阈值”才 flush。实际 TTS HTTP 流按块到达，块不是 20ms，而是 0.64s/1.92s/3.92s 级：

- 直测 8002 时间线（`/tmp/prod_iccf8/bench.json`，voice=ref1，block 结构相同）：`[0.92s, 0.64s]`、`[1.409s, 1.28s]`、`[1.876s, 1.92s]`、`[3.318s, 3.92s]`——音频累计是 0.64/1.28/1.92/3.92，墙钟是 0.92/1.409/1.876/3.318。
- 2026-12-06 clean 直测（8002）：medium 5.84s 音频用 4.89s（1.19x）；long 11.9s 音频用 9.69s（1.23x）。`/tmp/prod_iccf8/bench.json` 的 long 样本 11.84s 用 9.08s（1.30x），与上表 f03 1.13x 同一量级但更高。
- 生产 yanwh 日志：`buffer flush: audio=2.64s, waited=4.65s (prebuffer)`、`audio=3.92s, waited=5.79s (prebuffer)`，以及同日另一段的 `audio=3.92s, waited=5.39s`（24971/25007）。2.64s 音频用 4.65s，供给约 0.57x；3.92s 用 5.79s，约 0.68x。**这就是用户看到的 4.65–5.79s 首音**。
- 生产 f03/spark 日志：`audio=3.92s, waited=3.63–3.68s`，供给约 1.07–1.08x，首音 3.6s 左右。同一 prebuffer 配置，音色不同，首音差 1.5–2s。
- 修复后：`config.yaml` 预缓冲 **1.92s**（1.28 在 live 30 字 answer 出现 157/275ms gap 后上调）；p192 opening live（8028）flush 1.92 at 2.06s、first sound 2.06–2.30s、opening 0 gap。`omnitts.py:75-80` 对慢音色 `yanwh/lele` 把 1.92 夹回 2.5s（`SLOW_VOICE_PREBUFFER_SEC`），m01/m02 不夹；因此“1.28 只对快音色生效”，不会把 yanwh 长句直接打欠载。

所以“prebuffer 2.5s”不是固定 2.5s 墙钟：它等的是 **2.5s 音频**；当音色只有 0.7x 时，2.5s 音频要 3.5s 以上，再叠加块边界（下一块可能直接到 3.92s）就变成 4.6–5.8s。

`PLAYBACK-SMOOTH-20261206.md` §1 曾写“2.5s 预缓冲本身不能降低：8002 首个音频块约 3.9s 到达”。这句话需要按当前配置修正：直测显示 **0.64s 块在 0.92s 到达、1.28s 累计在 1.409s 到达**；首个“3.92s 音频”是累计块，不是首块。当前 `omni_tts_initial_codec_chunk_frames: 8` 下，prebuffer 1.28 在 f 上实测 1.46s 就 flush，说明“不能降低”不是普遍结论，至少在 m02/f03 上可以降低；yanwh 则因为供给太慢，降到 1.28 仍会很快耗尽。

### 5.3 1.28 在 8002 上是否安全、在 18817 上为什么不安全

- 8002 的 clean 供给：f03 1.13x、m01 1.19x、m02 1.05–1.24x；18817 的 f03 供给约 **1.04x**（`/tmp/kunyu-f03-delivery-20261206/bench_f03_delivery_candidate.json`，medium 4.48–5.28s 音频用 4.32–5.05s）。
- 1.28s 首片播放期间，下一片 2.0s 音频需要 `2.0 / supply` 秒 TTS + `render` 秒；18817 在 1.04x 时约 `1.92 + 0.78 = 2.70s`，远大于 1.28s，必然欠载。A/B e（1.28 + 2.0，无 bridge）9 条发言 8 个 >80ms gap、max 536.7ms，就是这个账。
- 8002 在 1.19x 时约 `1.68 + 0.82 = 2.50s`，仍大于 1.28s；但 8002 的首包/块更早，且 2.5s prebuffer 下首片通常不是 1.28，实际余量不同。**不能只凭供给比推断“1.28 安全”**；必须用 8002 + 目标音色实测 gap。
- 真正让 f 做到 0 gap 的是 **bridge 0.64**：首片 1.28 后不等 2.0s 整片，先切 0.64s 送渲，使第二片在首片播完前就绪；随后 2.0s 稳态片靠预取接上。没有 bridge 的 e 就失败。因此“1.28 安全”依赖 bridge + reserve + 2.0 分片，不是单独一个 prebuffer 数字。
- **生产实际配置不是 f 的 2.0s，而是更保守的 1.6/1.2 后片**（`.env:CHUNK_SEC=1.6`、`CHUNK_MIN=1.2`），首片 1.28、reserve 0.8、audio-first 1；m01 cache-hit 8026 已测 0 个 >80ms gap、max 34.4ms。
- **1.28 对 live 30 字 answer 仍不够**：m01 live 30 字回答在 1.28 下出现 2 个 PCM gap（157/275ms，summary max 295.4ms）；原因是 1.28s jitter buffer 小于 TTS chunk-delivery stall。生产已改 `omni_tts_prebuffer_sec=1.92` 并重启 8010。p192 final run2（8028）中 opening + 30 字 answer 均 0 gap，1.28 的 2 个 gap 已修复；但 live Q&A ASR→audio ~4.0s 仍高于 <3.2 目标。

### 5.4 首片渲染与 audio-first

修复前生产 `.env`（基线）：

```text
REMOTE_RENDER_AUDIO_FIRST=0
REMOTE_RENDER_FIRST_CHUNK_SEC=2.1
REMOTE_RENDER_CHUNK_SEC=1.6
REMOTE_RENDER_CHUNK_MIN_SEC=1.2
```

修复后生产 `.env`（已应用）：

```text
REMOTE_RENDER_AUDIO_FIRST=1
REMOTE_RENDER_AUDIO_FIRST_STARTUP_RESERVE=0.8
REMOTE_RENDER_FIRST_CHUNK_SEC=1.28
REMOTE_RENDER_FIRST_MIN_SEC=1.28
REMOTE_RENDER_CHUNK_SEC=1.6
REMOTE_RENDER_CHUNK_MIN_SEC=1.2
```

- 修复前 `AUDIO_FIRST=0` 意味着音频和视频走同一个 legacy 队列：首片 2.1s 素材要先完成渲染才能把音视频一起推进 WebRTC；预取/prerender 可以在预缓冲期间提前做，但生产 prerender 顺序旧，可能被 flush 抢跑。生产首片 render 中位 0.83s、p90 0.92s；首声 4.65–5.79s 是 TTS 队列时刻，实际可闻还要加首片渲染/解码。
- 修复后 `AUDIO_FIRST=1` + reserve 0.8：PCM 先由 pacer 按实时推进，首片渲染在 reserve 窗口内完成；但 `video=drop` 会丢迟到帧，p192 final run2 已 0 gap；口型风险仍需 60min/真实视频 lag 检查。
- `AUDIO_FIRST=1` 的 f 路径把 PCM 先交给 pacer，`reserve=0.8` 秒后才开始出声，给首片渲染留时间；实测 first audible 2.31s、0 gap。但 `drop` 策略会丢掉迟到视频帧，口型可能滞后；PLAYBACK 文档记录过 render 0.9–1.7s 时“声音快、口型慢/僵”，所以之前才关掉。
- **生产已包含 PLAYBACK 的 prerender 和 1.6s 后片修复**，不要把“没有 prerender”当根因；但存在一个部署漂移：`tts/omnitts.py` 生产版在 `buffered_samples >= prebuffer_samples` 之后才调用 `prerender_tts_start`（当前 `tts/omnitts.py:637-660`），PLAYBACK 快照版把 prerender 放在阈值判断之前。修复前 legacy 路径下，“同一块既触发 flush 又本可触发 prerender”时生产会先 flush，首片预渲染被错过。修复后 audio-first 路径下 `prerender_tts_start` 因 `AUDIO_FIRST` 提前返回，不再承担首片预渲染；该顺序问题不阻塞当前路径，但回源 Windows/git 时应与 PLAYBACK 版对齐。

### 5.5 缓存路径

`avatars/fixed_cache_store.py:51-70` 的 key 包含 `kind + normalized text + avatar_id + voice + tts_engine + pipeline`；`fixed_cache_player.py:80-96` 的 `_voice_for` 优先取每条消息的 `tts.ref_file`，否则用构造时的 `self.voice`。`remote_m150_avatar.py:195-200` 构造 `CachedClipPlayer` 时传的是 `opt.REF_FILE`；`app.py:67/78` 在 `/offer` 收到 `refaudio` 后把 `opt.REF_FILE` 改成浏览器选的音色。因此：

- 修复前：浏览器选 `yanwh` → session `REF_FILE=yanwh` → cache player voice=yanwh → 33 条 f03 clip 全部 miss。
- 直接验证：`ClipStore.lookup(kind='opening', text=<f03 opening text>, avatar_id='wave_stage_man', voice='zh_meet_f03')` 返回 True；同文本 `voice='yanwh'` 返回 False。
- 修复后当前缓存 **51 条 wave clip**：33 条 f03 + 9 条 m02（早前候选）+ 9 条 m01 baseline。生产 m01 166s replay 固定句 **9/9 hit**。
- 生产日志历史共 80 次 `cache hit`（zh_female_ref1 62、zh_meet_f03 9、zh_test_low 9）和 75 次 `cache miss`；修复前 yanwh 会话 0 hit。缓存机制本身有效，问题在音色不匹配。

修复前 f03 缓存命中开场 E2E 实测 **0.212s**（PLAYBACK E2E-A，9/9 hit）；修复后 m01 生产 replay 9/9 hit；8026 cache first audible 0.231s；m02 0.14s 仅历史候选。让缓存音色和实际会话音色一致，是“开场慢”的最低成本解法。

### 5.6 吐字/首音结论

1. **已应用**：生产最终默认 `zh_meet_m01`；m02 为早前候选、已退休；yanwh/lele 保留为慢速可选，`omnitts.py` 对它们把 1.92 夹回 2.5s，避免强选时长句欠载。
2. **已应用**：生产 `omni_tts_prebuffer_sec=1.92`（1.28 在 live 回答出现 gap 后上调）；m01 cache-hit first audible 0.231s 已验证（m02 历史 0.14s）；p192 live first sound 2.297/2.193s、0 gap，但 live Q&A ASR→audio 4.037s 未达 <3.2。
3. **已应用**：`AUDIO_FIRST=1`、`STARTUP_RESERVE=0.8`、`FIRST_CHUNK=1.28`、后片 1.6/1.2；m01 cache-hit run2 0 个 >80ms（max 34.4ms）；p192 final run2（7 cache+2 live）0 个 >80ms；1.28 的 live 30 字 answer 2 个 gap 在 1.92 下变为 0，但 Q&A ASR→audio ~4.0s 未达 <3.2。
4. **部分应用**：缓存 51 条（33 f03 + 9 m02 + 9 m01）；m01 baseline 9/9 hit，非 baseline 文本仍会走 live TTS。

---

## 6. 响应分析

### 6.1 ASR 判停

- 主持链路 `HOST_ASR_BACKEND=kuntai`、`HOST_ASR_URL=127.0.0.1:18800`（`.env:4-5`）。
- ASR final 由 `host/brain.py:923` 记录 `trace.event("asr_final")`；**ASR 服务内部的 VAD 判停时间没有进 trace**，所以本文所有“ASR final→”都不含用户停口到 final 的这段时间。
- host 侧轮询/沉降参数：`HOST_TURN_GAP=0.2`、`HOST_SETTLE_SECONDS=0.5`、`HOST_POLL_INTERVAL=0.2`、`HOST_END_CONFIRM_POLLS=1`（`.env:10-13`）。这些是“主持播放结束”判定，不是 ASR 判停；不要混用。

### 6.2 LLM

- 问答路径 `host/brain.py:1741` 使用 `max_tokens=64`、`temperature=0`、`stop=["。","\n"]`，**非流式**：等完整一句返回后才进 TTS。
- 生产日志 LLM `Time to first chunk` 0.26–0.28s，但 `Time to last chunk` 0.39–4.62s（长 prompt/长答案）；问答短句通常 0.4–1.0s。
- A/B f 真实问答 l6：ASR final→host line **0.985s**；QA20 20 条 p50 0.504s、max 1.18s。LLM 不是 5s 的主因，但在 2.4s 目标里占 0.5–1.0s，值得优化。
- 可选的优化是流式 LLM + 按句/子句喂 TTS，但这会引入“分句间串行 TTS 停顿”（PLAYBACK 文档 §4.1 已记录过 1.2s 停顿），不能直接上；需要单独 A/B。

### 6.3 TTS/渲染

- yanwh first chunk 1.52–1.57s，prebuffer 2.5 凑到 3.92s 音频要 4.65–5.79s；这是响应链里最大的一段。
- m01 first chunk ~0.91s，供给 1.19x；修复后生产 prebuffer 1.92（m01，1.28 live gap 后上调）；p192 live opening/answer first sound 2.297/2.193s、0 gap；feed→first audible 3.276s、live Q&A ASR→audio 4.037s 未达目标；m02 1.05–1.24 为历史候选。
- 首片 render 0.83s 中位；legacy 路径把音频和视频绑在同一渲染片上，audio-first 路径把首片渲染藏在 reserve 0.8 里。f 证明 audio-first 能把 final→audio 压到 2.43s（普通）/3.15s（真实问答）。
- 生产/隔离 yanwh `posted→webrtc audio` p50 5.64s、max 14.65s（`baseline-yanwh-coTenancy`，污染）；这与用户“+5s”一致，但含共租污染，不能当 clean 基线。

### 6.4 响应结论

响应慢的排序（修复前）是：**yanwh TTS 供给（1.5–5.8s） > prebuffer/首片（1–4s） > LLM（0.5–1s） > render（0.8s） > ASR final 后决策（~0）**。只优化 LLM 或只调 prebuffer 都不会解决用户观感；修复已先换 m01、缓存对齐，再启用 1.28/audio-first；1.28 在 live 30 字回答出现 157/275ms gap 后上调到 1.92。

---

## 7. 质量

### 7.1 PCM 间隙/欠载（A/B 隔离，18817）

| Profile | 参数（prebuffer / audio-first / first / steady / bridge / reserve） | 含 >80ms 间隙的发言 | >80ms 间隙总数 | max gap |
|---|---|---:|---:|---:|
| a | 2.5 / 0 / 2.1 / 2.4-2.0 / 0 / 0 | 2/9 | 2 | 484.7ms |
| b | 1.92 / 1 / 1.92 / 2.4-2.0 / 0 / 0.15 | 8/9 | 8 | 1973.7ms |
| c | 1.28 / 1 / 1.28 / 2.4-2.0 / 0 / 0.8 | 7/9 | 8 | 1494.1ms |
| d | 1.92 / 1 / 1.92 / 2.0-2.0 / 0 / 0.15 | 1/9 | 1 | 320.9ms |
| e | 1.28 / 1 / 1.28 / 2.0-2.0 / 0 / 0.8 | 8/9 | 8 | 536.7ms |
| f | 1.28 / 1 / 1.28 / 2.0-2.0 / **0.64** / 0.8 | **0/9** | **0** | **34.3ms** |

说明：a 是 legacy 路径，间隙样本少但首音 5.53s；b/c/e 的 2.4s 后片在 audio-first 下欠载；d 的 2.0s 后片只差 1 条；f 的 bridge 0.64 把第二片提前，0 间隙。该表是 18817 隔离结果，不是生产 8002；生产 yanwh 的隔离 E2E 仍有 7 个 >80ms gap（污染数据），方向一致。**修复后 m01 cache 8026 max gap 34.4ms/0 >80ms；p192 final live run2 7 cache+2 live 也是 0 >80ms。m02 8023 的 28.8ms 仅历史。**

### 7.2 缓存音色错配

- 修复前：33 条 `wave_stage_man` clip 全部 `zh_meet_f03`；实际浏览器会话 `yanwh`。`lookup(f03)=True` / `lookup(yanwh)=False`，所有固定句 miss。
- 这不是缓存损坏，而是 key 设计正确的表现：voice 变了一定 miss；要让缓存生效，必须“默认音色 = 缓存音色”，或“换音色就重建缓存”。
- 修复后：缓存 **51 条**（33 f03 + 9 m02 + 9 m01）；生产 8010 m01 baseline **9/9 hit**；8026 cache run2 first audible 0.231s、max gap 34.4ms、0 >80ms；m02 8023 历史 0.14s/28.8ms 仅作候选。非 baseline 文本仍会 miss 到 live TTS。
- 缓存重建成本约 3 分钟/33 条（09:00–09:03 观测）；必须避开会议和他人构建。

### 7.3 形象 v2 与真实感

- 生产 `wave_stage_man` v2：1920×1080、286 帧、约 11.4s 自然待机；脸 bbox 180–188×231–243px；首尾接缝 1.15（旧 21 帧版 39.85）。
- 输出/缓存画面 1920×1080；MuseTalk 内部 256×256 人脸，源脸仍要放大；素材是风格化插画，不是真人/高写实。
- 因此“数字人不像真人”是素材+模型上限，不是本次延迟修复能解决的；要照片级必须换写实源素材或模型（`AVATAR-REALISM-20261206.md` §4）。

---

## 8. 修复清单

> 原则：先做“低风险、直接消除等待”的 P0，再做“需要代码/门禁”的 P1。所有改动先本地提交，再走 `scripts/sync-150.sh`；生产变更一次一个执行者，不在会议中重启。

### 8.1 P0-1：音色切换 m01 + localStorage 迁移 + 缓存重建（已应用/已验证）

| 项 | 已应用内容 |
|---|---|
| 配置 | `config.yaml:21` 已改为 `REF_FILE: zh_meet_m01`（最终）；`HOST_TTS_VOICE` 留空，避免逐句覆盖 |
| 代码 | `host.html:1788-1810` 增加 `migrateSavedHostVoice`：`yanwh`/`f03`/`f04`/`m02`/`m04` 遗留 localStorage 迁移到 m01；`index.html` 同步 LAN/voice 逻辑；UI 标记慢速音色 |
| 缓存 | 33 条 f03 + 9 条 m02（早前候选）+ 9 条 m01 baseline = **51 条**；生产 m01 baseline 9/9 hit |
| 已验证 | 生产 8010 浏览器 stale `yanwh` 3/3 迁移 m01；firstFrame p50 252.6ms（run 252.6–263.4）/max 435.6ms；m01 166s replay 9/9 cache hit、audio 49.18s、minutes 1477、errors null；8026 cache run2 9/9、first audible 0.231s、max gap 34.4ms、0 >80ms |
| 质量 | m01 男声（最终）；5 句平均 ASR CER **2.61%**，与 m02/f03/yanwh 相同；供给 1.19x、first chunk ~0.91s（yanwh 0.71–0.79x） |
| 风险 | 非 baseline 文本仍走 live TTS；m01 live 30 字 answer 在 1.28 下 2 个 gap，1.92 下 0；live Q&A ASR→audio ~4.0s 仍高于 <3.2 目标；慢音色 yanwh/lele 被 clamp 到 2.5s prebuffer |
| 回滚 | `REF_FILE` 保持 m01（最终可用）；f03/m02/f04 已从生产音色库退休，回退旧音色需恢复 voice seed，不能只改 config；恢复 cache 备份；重启 8010 |
| 门禁 | 125 targeted + 217 curated（skip=1）OK，dry-run PASS；**最终的 BASELINE-CHANGE/voice_ab signoff 与完整 §8 五道门未在本轮报告中给出，需补齐/确认** |

### 8.2 P0-2：首次连接去 STUN（LAN profile，已应用/已验证）

| 项 | 已应用内容 |
|---|---|
| 客户端 | `host.html:2371-2377` / `index.html:2041-2047`：LAN 默认 `defaultIceServers=[]`，外网保留 STUN/可注入 TURN；`host.html:2349-2352` LAN ICE 上限 **600ms**；`:2465-2468` `waitForHostVoices(250)`，saved voice 已知时 0 等待 |
| 服务端 | `config.yaml:37` 已改为 `stun: ''`；外网部署需单独 TURN profile，不能把 STUN 当 TURN |
| 已验证 | 生产 8010（m01，1.92 restart）：ICE 约135–165ms、offer 约165–194ms、firstFrame **435.6/252.6/252.1ms**（p50 252.6，max 435.6；上一轮 p50 263.4）；服务器 `/offer` 0.02–0.03s |
| 风险 | 外网/跨网段无 TURN 会连不上；企业网络可能屏蔽 UDP；需要按 host 名/查询参数分 profile |
| 回滚 | 恢复默认 STUN/5000ms/1200ms 等待；`config.yaml stun` 恢复；重启 8010 |
| 门禁 | 浏览器 3 次首帧 + `/offer` 日志已验证；外网 TURN 仍未部署/未验证 |

### 8.3 P0-3：audio-first/startup reserve/slow-voice clamp（已应用/已复测；Q&A 未达标）

| 项 | 已应用内容 |
|---|---|
| 代码 | `audio_first.py:39/53-54` startup reserve；`remote_m150_avatar.py:101/760/776` pacer reserve；`omnitts.py:75-80/190-200/426-438` 慢音色 prebuffer clamp；`omnitts.py:637-660` prerender 顺序仍旧，但 audio-first 下 `prerender_tts_start` 提前返回、不会成为阻塞 |
| 配置 | `.env`：`REMOTE_RENDER_AUDIO_FIRST=1`、`...STARTUP_RESERVE=0.8`、`FIRST_CHUNK_SEC=1.28`、`FIRST_MIN_SEC=1.28`、`CHUNK_SEC=1.6`、`CHUNK_MIN_SEC=1.2`；`config.yaml` `omni_tts_prebuffer_sec: 1.92` |
| 已验证 | m01 cache-hit 8026 run2：9/9、first audible 0.231s、cached posted→audio p50 0.056/max 0.062、max gap 34.4ms、0 >80ms；p192 final run2（8028）：7 cache + 2 live，0 >80ms，opening/answer first sound 2.297/2.193s，feed→first audible 3.276s，ASR→audio max 4.037s；生产 replay 9/9/49.18s/1477 |
| 未达标 | live feed→first audible 3.276s（原 <2.5）；live Q&A ASR→audio max 4.037s（原 <3.2）；PCM gap 已 0 |
| 风险 | `AUDIO_FIRST_VIDEO=drop` 会丢迟到视频帧，口型可能滞后；1.28 jitter buffer 对 live chunk-delivery stall 不足，已改 1.92；8028 p192 live 已 0 gap，但 60min/真实麦克风仍未测 |
| 回滚 | `.env` 恢复 `AUDIO_FIRST=0`、`FIRST=2.1`、`CHUNK=1.6/1.2`、`prebuffer=2.5`；`git revert` 对应代码；重启 8010 |
| 门禁 | 125 targeted + 217 curated（skip=1）OK，dry-run PASS（34 checks/0 FAIL）；**unit-only/components/E2E-A/E2E-B 四道门未在本轮报告；不能声称五道门全过** |

### 8.4 P1：LLM/响应与观测

| 项 | 内容 | 预期 | 风险 |
|---|---|---|---|
| LLM 流式/分句 | 问答流式 LLM，按句末/≥16 字子句喂 TTS；不要按逗号切 | 0.5–1.0s → 0.3–0.5s（估计） | 分句间串行 TTS 可能 1.2s 停顿；需单独 A/B |
| 首连接埋点 | `host.html` 把 `iceMs/offerMs/trackMs/firstFrameMs/voicesMs` 写入 `/api/host/webrtc-stats` 或 trace；服务端 `/offer` 分阶段日志 | 可验收 | 低 |
| TTS 共租隔离 | 8002 串行；为演示准备专用 TTS/配额；会议中不跑构建/探针 | 避免 6.8s first chunk/15s 超时 | 资源 |
| 18817 | first chunk 0.76–0.77s，但 total 4.32–5.05s（1.04x），不如 8002 的 f03/m01/m02 1.05–1.30x；不要直接切 | 仅作 pilot | 独立服务/门禁 |

### 8.5 不建议现在做的事

- **不要把 prebuffer 降到 1.28 以下**：m01 live 30 字回答在 1.28 下实测 2 个 157/275ms gap；生产已改 1.92。yanwh/lele 仍由 `omnitts.py` clamp 到 2.5。
- **不要只删 STUN 就宣布外网可用**：对称 NAT 需要 TURN；LAN 与外网要分 profile。
- **不要用 18817 f 的 2.31s/0 gap 直接写生产 live 指标**：f 是实验快照 + 18817 + bridge；m02 8023 cache-hit 的历史 0.14s/0 gap 也不代表最终 m01；m01 p192 final 已 0 gap，但 live Q&A ASR→audio 4.037s 未达 <3.2。
- **不要用污染 E2E 的 5.64/14.65s 当 clean 基线**：那是 `baseline-yanwh-coTenancy`，含并发探针；clean 用顺序直测表。

---

## 9. 未验证/剩余风险

1. **长句 + 1.92 prebuffer**：m01 1.19x，但 1.28 已在 live 30 字回答出现 157/275ms gap；1.92 仍需 60s+ 长句/多句回放验证，f 的 0 gap 是 18817 1.04x + bridge，不能直接证明 8002 m01 长句 0 gap。
2. **外网 NAT/TURN**：STUN 不能解决对称 NAT；TURN 未部署/未实测；frp/SSH 路径代理是 HTTP，不是媒体中继。
3. **真实麦克风/系统音频**：现有证据是 WAV 回放 + 无头浏览器；真实 Windows 麦克风、系统音频、Wi‑Fi 抖动未测。
4. **60 分钟会议**：缓存/内存/渲染队列长稳未在新配置下复测；此前 256s 长稳结论不能外推到 60min。
5. **audio-first 口型**：`drop` 策略会丢迟到帧；f 的 `render_first_video - audio_start` 只有 0.029s，但生产 render 0.9–1.7s 时可能恶化；必须做视频 lag 门禁。
6. **代码快照差异**：profile f 用了 `/tmp/kunyu-e2e-ab-79r2V7aJ/app` 的实验代码（startup reserve + bridge 0.64）；生产已应用 startup reserve，但没有 bridge 0.64，后片用 1.6/1.2。因此不能把 f 的 0 gap 直接等同于生产。
7. **生产 prerender 顺序漂移（已非阻塞）**：`tts/omnitts.py` 生产版仍把 prerender 放在阈值之后，但修复后 `AUDIO_FIRST=1` 使 `prerender_tts_start` 提前返回，该路径被绕过；回源 Windows/git 时再与 PLAYBACK 版对齐即可，不作为当前剩余风险。
8. **缓存重建与音色变更耦合**：当前 51 条（33 f03+9 m02+9 m01），m01 仅 baseline 9 条；若用户又选 yanwh/f03/m02，仍会 miss/被迁移；非 baseline 文本仍走 live TTS。
9. **E2E 数据污染**：`/tmp/perf-e2e/baseline` 标注 `coTenancy`；A/B 18817 也可能受共享 CPU 影响。修复后必须用 clean 顺序直测 + 独占 E2E 复测。
10. **live Q&A 仍未达 <3.2 目标**：p192 final run2（8028）0 个 >80ms gap，opening/answer first sound 2.297/2.193s，但 feed→first audible 3.276s、live Q&A ASR→audio max 4.037s；1.28 的 157/275ms gap 已由 1.92 修复。60min/真实麦克风仍未测。
11. **完整门禁缺口**：只报告 dry-run PASS、125 targeted、217 curated；§8 unit-only/components/E2E-A/E2E-B 四道门未在本轮给出，发布前必须补齐。
12. **m01 CER 样本仅 5 句**：2.61% 不能外推到全量文本/口音；需要更大样本复测。

---

## 10. 证据索引（精确路径/命令）

### 10.1 生产日志/配置

- `/root/kunyu-app/logs/app.log`
  - `/offer` 延迟：`grep -nE "offer sessionid=.*negotiated in" logs/app.log`；关键行 24030（3.54）、24108（3.72）、24487（3.72）、25181（0.54）、25246（0.54）、25315（3.54）、25485（5.02）、26212（3.72）。
  - yanwh 首音：`grep -nE "first sound: \+4\.65|first sound: \+5\.79" logs/app.log` → 24872（4.65）、25026（5.79）；另有 24971/25007（5.39）；上下文 24850-24878、24960-25035。
  - prebuffer：`grep -nE "buffer flush" logs/app.log`；典型 `audio=2.64s, waited=4.65s`、`audio=3.92s, waited=5.79s`、f03 `audio=3.92s, waited=3.63–3.68s`。
  - cache：`grep -nE "cache (hit|miss)" logs/app.log`；hit 示例 11055-11198（历史会话，voice 见同块 `OmniTTS init`）；miss 示例 21106-21320。
  - render：`grep -nE "\[RemoteM150\] chunk audio=.*render=" logs/app.log`；统计方法：解析上述行的 `render=` 列（median/p90/p99/max）。
  - LLM：`grep -nE "llm Time" logs/app.log`；示例 24116-24123、24495-24577、25492-25608。
- `/root/kunyu-app/config.yaml`（修复后实际值）
  - `:21 REF_FILE: zh_meet_m01`（最终）；`:23 TTS_SERVER 8002`；`:26 initial_codec_chunk_frames: 8`；`:27 prebuffer 1.92`；`:37 stun: ''`。
  - 修复前基线：`:21 f03`、`:27 2.5`、`:37 stun: stun.miwifi.com:3478`（历史证据，见旧日志/旧 config 记录）。
- `/root/kunyu-app/.env`（修复后实际值）
  - `:19 HOST_FIXED_CACHE_MAX_CLIPS=128`；`:24 REMOTE_RENDER_AUDIO_FIRST=1`；`:25 LOOKAHEAD=0.25`；`:26 VIDEO=drop`；`:27 MAX_CHUNK=2.4`；`:28 STARTUP_RESERVE=0.8`；`:49 FIRST_CHUNK=1.28`；`:50 FIRST_MIN=1.28`；`:51 CHUNK=1.6`；`:52 CHUNK_MIN=1.2`；`:10-13` host poll/settle。

### 10.2 浏览器/服务端代码

- `/root/kunyu-app/web/host.html`
  - `:1785 LS_HOST_VOICE`；`:1788-1810` 慢音色常量/`migrateSavedHostVoice`；`:1814-1905 loadHostVoices`；`:1911 waitForHostVoices`；`:2349-2352 iceGatherMaxMs（LAN 600ms）`；`:2371-2377 defaultIceServers（LAN []）`；`:2461 ICE console`；`:2465-2468 waitForHostVoices(250)`。
- `/root/kunyu-app/web/index.html`
  - `:1927-1930 iceGatherMaxMs（LAN 600ms）`；`:2041-2047 defaultIceServers（LAN []）`。
- `/root/kunyu-app/server/rtc_manager.py`
  - `:104-106` STUN 配置；`:125 setRemoteDescription`；`:131-132 createAnswer/setLocalDescription`；`:218 negotiated 日志`。
- aiortc（venv 源码）
  - `rtcpeerconnection.py:858-859` `# gather candidates` / `await self.__gather()`；`:1105-1107 __gather()` 中 `await gatherer.gather()`。
- `/root/kunyu-app/tts/omnitts.py`
  - `:75-80 SLOW_VOICES/SLOW_VOICE_PREBUFFER_SEC`；`:190-200` 预缓冲 floor/慢音色 clamp；`:426-438 _effective_prebuffer`；`:637-660` prerender 顺序（audio-first 下提前返回）；`:605-618 flush 日志`。
- `/root/kunyu-app/avatars/audio_first.py`
  - `:39 startup_reserve_sec`；`:53-54` env 解析。
- `/root/kunyu-app/avatars/remote_m150_avatar.py`
  - `:101 AUDIO_FIRST_STARTUP_RESERVE`；`:760/776` pacer 首片 reserve；`:33 FIRST_CHUNK_SEC`；`:36 CHUNK_SEC`；`:43 PREFETCH`；`:324-360 prerender_tts_start`；`:741-870 audio-first pacer`；`:1065-1150 audio-first chunk 逻辑`。
- `/root/kunyu-app/avatars/fixed_cache_store.py`
  - `:51-70 clip_key（含 voice）`；`:159-180 lookup`。
- `/root/kunyu-app/avatars/fixed_cache_player.py`
  - `:80-96 _voice_for / lookup`。
- `/root/kunyu-app/app.py`
  - `:67 refaudio`；`:78 opt_this.REF_FILE = ref_audio`。
- `/root/kunyu-app/host/brain.py`
  - `:923 asr_final trace`；`:1133-1138 kind/tts payload`；`:1741 max_tokens=64`。

### 10.3 A/B sweep（隔离 8016/18817）

目录：`/tmp/kunyu-e2e-ab-79r2V7aJ`

- 参数脚本：`run.sh`（a/b）、`run-c.sh`、`run-d.sh`、`run-e.sh`、`run-f.sh`、`run-qa20.sh`、`run-f20.sh`。
- 结果：`a/receiver/result.json`、`b/...`、`c/...`、`d/...`、`e/...`、`f/...`、`qa20/...`。
- trace：`<profile>/traces/host-baseline-v1_*.jsonl`。
- 日志：`<profile>/app.log`。
- 复算：
  ```bash
  python3 -I /tmp/kunyu-analysis/profile_table.py
  python3 -I /tmp/kunyu-analysis/stages.py
  python3 -I /tmp/kunyu-analysis/analyze.py
  ```
- profile f 代码快照：`/tmp/kunyu-e2e-ab-79r2V7aJ/app/avatars/remote_m150_avatar.py`（`STARTUP_RESERVE` 103/689/705；`STARTUP_BRIDGE` 见 diff）与 `/tmp/kunyu-e2e-ab-79r2V7aJ/app/avatars/audio_first.py`（`:50-51`）。
- profile f 关键指标：`f/receiver/result.json`；trace l6 为真实问答：`host_line_queued 0.985s`、`tts_first_sound 2.349s`、`webrtc_audio_start 3.154s`、`render_first_video 3.183s`。

### 10.4 首次连接/浏览器证据

- `/tmp/perf-e2e/baseline/browser/browser_summary.json`
  - `page_load_goto_ms=122.8`；`iceMs={p50:3833.1,max:5015.9,min:252.2}`；`offerMs p50 3870/max 5554`；`firstFrameMs p50 3963.0/max 5645.6/min 392.9`。
- `/tmp/perf-e2e/baseline/browser/browser_runs.json`
  - 3 次 run 的 `iceMs/offerMs/trackMs/firstFrameMs/voice=yanwh`。
- `/tmp/perf-e2e/baseline/summary_baseline-yanwh-coTenancy.json` + `.md`
  - 标注 `coTenancy`；`tts_first_sound p50 5.642/max 14.655`；`tts_first_chunk p50 1.69/max 5.85`；`pcm_gaps_over_80ms_total=7`；`asr_final_to_line p50 0.003/max 1.014`。
- `/tmp/perf-prod/browser/prod_browser_m01.json`（生产 8010 最终 m01，1.92 restart 后：firstFrame 435.6/252.6/252.1；ICE/offer 与上一轮同序 165/135/143、194/165/170；voice 迁移 m01）；`prod_browser.json` 为早前 m02 候选（133/135/145、168/163/171、365.2/261.8/268.3）
- 8023 修复后浏览器（E2E agent 报告）：ICE p50 135.6/max 140；offer p50 166.8/max 168.4；firstFrame p50 279.2/max 279.7/min 265.7；playing p50 235.2；0 errors；1920×1080（证据文件待 8023 汇总落盘）
- `/tmp/kunyu-analysis/ice_aiortc.py`（无 STUN 0.0s vs STUN 5.0s）
- `/tmp/kunyu-analysis/stun_probe.py`（miwifi 190.8ms；bilibili/google timeout）
- 生产 HTTPS 页面/接口（本机回环，仅参考）：`curl -k -w` 测得 host.html total 0.008s、voices 0.007s、status 0.007s。

### 10.5 TTS 直测/供给

- `/tmp/prod_iccf8/bench.json`：8002，prebuffer 2.5 时间线 0.64/1.28/1.92/3.92；`prebuffer_ready` p50 4.869（受块边界）。
- `/tmp/tts_smoke2/bench.json`：8002 clean-ish，long 11.84s 音频 9.08s、supply 1.304。
- `/tmp/kunyu-f03-delivery-20261206/bench_f03_delivery_candidate.json`：18817，ttfb 0.756–0.769，medium 4.48–5.28s 音频 4.32–5.05s，supply 1.036–1.048。
- `/tmp/kunyu-f03-delivery-20261206/bench_f03_delivery_iccf_ab.json`：18817 对照。
- clean 顺序音色供给（2026-12-06，测量负责人提供）：yanwh 1.52–1.57s（短句 0.71–0.79x，长样本约 0.87x）；f03 1.13x；m01 1.19x；m02 0.89–0.92s/1.05–1.24x；lele 0.92x。该组数据未落盘为单独 JSON，引用时按“clean 直测”标注，不得与污染 E2E 混用。

### 10.6 缓存/形象/门禁

- 缓存元数据：`/root/kunyu-app/meeting_host/cache/clips/wave_stage_man/*/meta.json`（**51 条**：33 f03 + 9 m02 + 9 m01；m01 为最终 baseline；m02 为早前候选）。
- 缓存 lookup 证明：
  ```bash
  cd /root/kunyu-app && venv/bin/python - <<'PY'
  import json,glob
  from avatars.fixed_cache_store import ClipStore
  store=ClipStore('meeting_host/cache')
  for p in glob.glob('meeting_host/cache/clips/wave_stage_man/**/meta.json',recursive=True):
      m=json.load(open(p))
      if m['kind']=='opening':
          print(m['voice'], 'f03', bool(store.lookup(kind='opening',text=m['text'],avatar_id='wave_stage_man',voice='zh_meet_f03')), 'm01', bool(store.lookup(kind='opening',text=m['text'],avatar_id='wave_stage_man',voice='zh_meet_m01')), 'm02', bool(store.lookup(kind='opening',text=m['text'],avatar_id='wave_stage_man',voice='zh_meet_m02')), 'yanwh', bool(store.lookup(kind='opening',text=m['text'],avatar_id='wave_stage_man',voice='yanwh')))
  PY
  ```
- 缓存构建 CLI：`venv/bin/python -m avatars.fixed_cache_build --kind ... --voice ... --avatar wave_stage_man --tts`（`avatars/fixed_cache_build.py:1-22`）。
- PLAYBACK 文档/gate：`/root/kunyu-playback-V8uZLP/src/deploy/docs/PLAYBACK-SMOOTH-20261206.md`；gate 证据 `/root/kunyu-playback-V8uZLP/src/tests/baseline/gates/PLAYBACK-20261206/`（E2E-A opening 0.212s、final→audio p50 0.278；E2E-B opening 0.227s、p50 0.273）。
- 形象：`deploy/docs/AVATAR-REALISM-20261206.md`、`deploy/docs/AVATAR-WAVE-DEPLOY-20261206.md`；v2 1920×1080/286 帧、脸 180–240px、输出/缓存 1920×1080。
- 生产/快照差异：`diff -u /root/kunyu-playback-V8uZLP/src/tts/omnitts.py /root/kunyu-app/tts/omnitts.py`（prerender 顺序）；修复前生产 `tts/omnitts.py` mtime 2026-12-06 02:46（早于 PLAYBACK 文档的 06:34），修复后 mtime 09:14（本轮 patch 已应用）。

### 10.7 生产修复后证据（2026-12-06）

- `/tmp/perf-prod/browser/prod_browser_m01.json`：生产 8010 最终 m01 Playwright 3 次（1.92 restart 后）；`first_frame_ms=435.6/252.6/252.1`；console ICE/offer 与上一轮同序 165/135/143、194/165/170；voice 迁移 m01。`prod_browser.json` 为早前 m02 候选。
- `/tmp/perf-prod/receiver-m01/result.json`：生产 8010 m01 166s replay；`session=ce72ad73-73c6-4a25-8f76-68a10fa9f0b3`；audio 49.18s；errors null；render_audio_only false。
- `/tmp/perf-prod/runner-m01.log`：transcript 15、host actions 10、minutes 1477（runner 统计）、cache hit 9/9。
- `/tmp/perf-e2e/postfix/app.log`：修复后 session `m01`、`audio-first on lookahead=0.25s`、`/offer 0.02–0.03s`。
- `/root/kunyu-perf-fix/PERF-FIX.patch`：sha256 `b1ab5fea7a519cfb983ed995da119bdfa844e78f28a696e055e099ad45903df4`。
- `/tmp/perf-e2e/postfix/m01/summary_postfix-m01-cache-on-9of9.md`：8026 m01 cache run2，9/9 hit，feed→first audible 0.231s，cached posted→audio p50 0.056/max 0.062，max gap 34.4ms，0 >80ms。
- `/tmp/perf-e2e/postfix/m01/summary_postfix-m01-cache-on.md`：run1 8/9，live 9 字 answer first sound 1.678s、live line 0 gap；一条 cached advance 330.9ms gap 归因并发 8025。
- `/tmp/perf-e2e/postfix/m01/summary_postfix-m01-cache-miss-opening.md`：1.28 live opening miss first sound 1.744s、feed→first audible 2.707s、opening 0 gap；live 30 字 answer 2 个 gap（max 295.4ms）。
- 当前生产 `config.yaml` 已改 `omni_tts_prebuffer_sec: 1.92`（09:57）并重启；8028 final live run2 已 0 gap。
- 早前 m02 8023 cache-hit（历史候选）：feed→first audible 0.14s；每条 cached line audio start 0.05–0.07s；PCM max gap 28.8ms；0 个 >80ms；audio 53.96s；transcript 15；errors null；minutes complete。最终 m01 cache-hit 8026 已测 0.231s/34.4ms/0 >80ms；p192 final live run2 已测 0 >80ms、first sound 2.297/2.193s、feed→first audible 3.276s、ASR→audio max 4.037s（未达 <3.2）。

### 10.8 复现命令汇总

```bash
# 生产关键日志
grep -nE "offer sessionid=.*negotiated in|first sound|buffer flush|cache (hit|miss)|chunk audio=" \
  /root/kunyu-app/logs/app.log

# A/B profile 指标
python3 -I /tmp/kunyu-analysis/profile_table.py
python3 -I /tmp/kunyu-analysis/stages.py

# 首次连接 aiortc/STUN 隔离
cd /root/kunyu-app && venv/bin/python /tmp/kunyu-analysis/ice_aiortc.py
python3 -I /tmp/kunyu-analysis/stun_probe.py

# 生产状态/版本（只读）
curl -k -sS https://127.0.0.1:8010/api/host/status
cat /root/kunyu-app/VERSION
systemctl is-active kunyu-app
```

---

## 附：修复后复测（m01 + prebuffer 1.92，已回填）

> 说明：首次连接、m01 cache-hit 8026、m01 生产 replay、p192 final live run2（opening + 30 字 answer）均已回填。m02/8023 的 0.14s/28.8ms 仅作早前候选记录。60min/真实麦克风/完整 §8 门禁仍未验证。
> 复测必须用 clean 顺序 TTS（无并发探针）+ 独占 8010/18830 + 真实 Chromium；记录命令、时间、session、voice。

| 指标 | 修复前（本文实测/污染标注） | 目标 | 修复后（最终 m01 + p192） | 证据文件 |
|---|---:|---:|---:|---|
| 首次连接 firstFrame p50 | 3.96s（隔离浏览器，污染） | LAN <1.5s | **252.6ms（run 252.6–263.4）；达标** | `/tmp/perf-prod/browser/prod_browser_m01.json` |
| 首次连接 firstFrame max | 5.65s（隔离浏览器，污染） | LAN <2.0s | **435.6ms；达标** | 同上 |
| 服务端 `/offer` p50/max | 0.01–0.03s / 5.02s | <0.1s / <0.5s | **0.02–0.03s；达标** | `/tmp/perf-e2e/postfix/app.log` |
| 浏览器 offer answered（含 ICE） | p50 3870ms / max 5554ms | <0.3s | **约165–194ms；达标** | `/tmp/perf-prod/browser/prod_browser_m01.json` |
| 开场 live first sound（p192） | yanwh 5.64s（污染） | <2.5s | **2.297s；达标** | `/tmp/perf-e2e/postfix/m01-p192/summary_p192-opening-answer-live-run2.md` |
| 开场 live feed→first audible（p192） | yanwh 5.64–5.9s | <2.5s | **3.276s；未达**（first sound 2.30s 达标） | 同上 |
| 开场 cache-hit first audible（m01） | 0.212s（修复前 f03 E2E） | <0.5s | **0.231s（8026，9/9）；达标** | `/tmp/perf-e2e/postfix/m01/summary_postfix-m01-cache-on-9of9.md` |
| live answer first sound（p192） | f 2.43s/QA20 2.64s（隔离） | <2.5s | **2.193s；达标** | `summary_p192-opening-answer-live-run2.md` |
| live Q&A ASR→audio max（p192） | yanwh ~5.6–6s | p95 <3.2s | **4.037s；未达** | 同上 |
| >80ms PCM gap（m01 cache-hit） | A/B a 2/b 8/c 8/d 1/e 8/f 0；yanwh 7（污染） | 0 | **0；max 34.4ms（8026，9/9）；达标** | `summary_postfix-m01-cache-on-9of9.md` |
| >80ms PCM gap（live p192） | 1.28 下 30 字 2 个 157/275ms | 0 | **0（8028 final：7 cache+2 live；max 30.2ms）；达标** | `summary_p192-opening-answer-live-run2.md` |
| 含 >80ms gap 的发言数（m01 cache-hit） | f 0/9；yanwh 3/8（污染） | 0 | **0/9；达标** | `summary_postfix-m01-cache-on-9of9.md` |
| 含 >80ms gap 的发言数（live p192） | 1.28 下 2 条有 gap | 0 | **0/2 live、0/7 cache；达标** | `summary_p192-opening-answer-live-run2.md` |
| render 单片 p50/p90（live p192） | 0.82/0.95s | p95 <1.1s | **p50 0.93s / p90 1.00s / max 1.05s（n=25 chunks）；达标** | `/tmp/perf-e2e/postfix/m01-p192/app.log` |
| 首片 render（live p192） | 0.83s 中位 | <0.9s | **0.83s 中位（0.77–0.83）；达标** | 同上 |
| 音色供给（m01） | 1.19x | ≥1.05x | **1.19x；达标** | clean 顺序直测 |
| 缓存命中率（m01 baseline） | 0/33（yanwh） | 9/9 baseline | **9/9（生产 8010 / 8026）；达标** | `/tmp/perf-prod/runner-m01.log`、8026 summary |
| 首次连接视频分辨率/帧率 | 1920×1080（隔离浏览器首帧） | 保持 | **1920×1080；达标** | `prod_browser_m01.json` |
| 输出音频/转写/错误 | — | 完整 | **49.18s / 15 / tts-render-asr null；minutes 1477（生产 m01）** | `/tmp/perf-prod/receiver-m01/result.json`、`runner-m01.log` |

**达标判定**：首次连接、固定句缓存、live first sound、PCM 0 gap 达标；**live opening feed→first audible 3.276s 与 live Q&A ASR→audio 4.037s 未达原 <2.5/<3.2 目标**，只能写“改善但未达标”。m02/8023 的 0.14s/28.8ms 仅作早前候选历史，不是最终 m01。

回填时至少附：

```bash
# 1) 生产版本/服务
cat /root/kunyu-app/VERSION
systemctl is-active kunyu-app musetalk-render
curl -k -sS https://127.0.0.1:8010/api/host/status

# 2) 首次连接浏览器
# 使用 /tmp/perf-e2e/baseline/browser 同款 Chromium 脚本，记录 iceMs/offerMs/firstFrameMs
# 3) 开场/问答
# 使用 tests/tools/run_host_scenario.py --pcm-timing，保存 result.json + traces
# 4) TTS clean 顺序
# 同一文本集、无并发，记录 first_chunk/supply_ratio
# 5) 门禁
python3 scripts/optimization_gate.py --dry-run --baseline tests/baseline/20261205_qwen4_f03
python3 scripts/optimization_gate.py --unit-only --baseline tests/baseline/20261205_qwen4_f03
python3 scripts/optimization_gate.py --components asr,tts,llm,render --baseline tests/baseline/20261205_qwen4_f03
python3 scripts/optimization_gate.py --e2e --target-final-audio 0.5 --target-opening-audio 0.5 --baseline tests/baseline/20261205_qwen4_f03
python3 scripts/optimization_gate.py --e2e --target-final-audio 3.2 --target-opening-audio 0.5 --baseline tests/baseline/20261205_qwen4_f03
```

> 注（10:18 现场变化）：另一会话的缓存清理移除了 33 条 f03；最终 wave 缓存为 **18 条 = 9 m01 baseline + 9 m02 历史**。m01 9/9 hit 仍成立；m02/f03 不是最终可用音色。报告前文“51 条”为复测当时快照，以本条为最终现状。

---

## 11. 最终收口（2026-12-06 13:00 UTC，IC16 + p1.28 + reserve 0.9/0.75）

> 本节覆盖此前 p1.92/IC8 的复测值；最终生产配置以本节为准。

### 11.1 最终配置

- `REF_FILE: zh_meet_m01`；`omni_tts_prebuffer_sec: 1.28`；`omni_tts_initial_codec_chunk_frames: 16`
- `REMOTE_RENDER_AUDIO_FIRST=1`；`STARTUP_RESERVE=0.9`（短回答）/`0.75`（opening/advance 等长句）；首片 1.28s；后片 1.6/1.2；`HOST_TURN_GAP=0.05`；`stun: ''`
- app 在无真实页面时执行 TTS 预热，每次合成结束后等待 4 秒。`/offer` 设置取消标记，在途请求读取后续 HTTP 块时检查标记。`KUNYU_TTS_WARMUP=0` 可关闭此循环。
- 缓存：`wave_stage_man` 9 条 m01 baseline（当前另有 9 条 m02 历史；f03 33 条已被另一会话清理）。

### 11.2 最终实测

| 指标 | 实测 | 说明 |
|---|---:|---|
| 生产浏览器 firstFrame p50/max | **276.6/390.0ms**（3 次 390.0/276.6/259.2） | 最终 8010，voice=m01；ICE/offer 仍 0.13–0.21s |
| 生产 166s replay | **9/9 cache hit**，audio 49.18s，minutes 1477，转写 15，tts/render/asr error null | 最终配置 |
| live Q&A ASR final→first audio | **2.61–2.66s**（t4/t10/t13，IC16+p1.28+reserve0.9） | <3.2 目标达成；PCM gap 0 |
| live 30 字 answer first sound | **1.28–1.44s**（IC16 首块 1.28s） | 预热/热态；audio start ≈2.2s |
| live opening（预热热态） | feed→first audible **2.09–2.25s**，first sound 1.29–1.44s，0 gap | 热态样本达标 |
| live opening（冷态/预热未命中） | **2.5–4.4s**（受 TTS 首块抖动/并发影响） | 未稳定 <2.5；标准开场走缓存 0.249s |
| cache opening（gate E2E-A/B） | **0.249/0.251s**；final→audio p50 0.489/0.131s | 达标 |
| PCM >80ms gap（最终 clean） | **0**；cache max 34.4ms；live IC16 0 gap | 质量达标 |

### 11.3 §8 门禁状态更正

§8 仍以 `tests/baseline/20261205_qwen4_f03` 为准。Dry-run 与单测通过，TTS 首个音频块、TTS 块间隔和渲染延迟三项组件检查失败。两次 E2E 试跑使用了未经批准的候选基线，实际命中 8/9 与 7/9，且后一场移除的是议程回答。两场均使用缓存开场。详情见 [GATE.md](../../tests/baseline/gates/PERF-20261206/GATE.md)。

### 11.4 当轮验收

- 首次连接、固定句缓存和该轮 live 问答样本达到各自延迟目标。现场问答的 p95 与长时间稳定性仍缺足量样本。
- 冷缓存 live 开场超过 2.5 秒。此前预热、TTS 服务内排队和首块生成尚未逐句对齐，具体贡献以随后分段实测为准。
- 完整发布门禁、60 分钟长稳、真实 Windows 麦克风和系统音频、外网 TURN 仍未通过验收。

## 12. 冷缓存开场逐请求对齐（2026-12-06 13:11–13:18 UTC）

隔离应用只监听 `127.0.0.1:8017`，复制缓存并从 `HOST_FIXED_CACHE_KINDS` 移除 `opening`。13 次均用新 WebRTC 会话、相同 62 字开场和真实 `/api/host/feed`。输入是 2 秒静音 WAV，用于隔离开场。每次均观察到带开场 trace ID 的真实 TTS HTTP 请求。TTS 继续使用共享 8002、`zh_meet_m01`、IC16 和 1.28 秒预缓冲，首句播放保留 0.75 秒。隔离应用关闭模型预热。服务 8002 自 12 月 5 日已运行，其两个现网预热循环仍在工作，本节覆盖新会话和新应用进程的开场。

应用与接收端使用同机 `CLOCK_MONOTONIC` 对齐。下表的可闻时间取第一个超过满幅 0.005 的解码 PCM 帧的返回时刻。帧内样本偏移另存，范围 1–20 毫秒。`PCM 间隔` 统计开口后相邻接收帧间隔超过 80 毫秒的次数。各组 `aligned.json` 含逐块字节、时刻、RTP 时间戳及原始 trace 文件名。

| 样本 | Feed→可闻帧（秒） | TTS 请求→首 PCM（秒） | 首 PCM→本地解码（秒） | PCM 间隔 >80 ms |
|---|---:|---:|---:|---:|
| 现网参数 1，新进程首场 | 2.923 | 1.301 | 0.718 | 1 |
| 现网参数 2 | 3.659 | 2.759 | 0.011 | 3 |
| 现网参数 3 | 2.253 | 1.352 | 0.011 | 3 |
| 现网参数 4 | 2.279 | 1.378 | 0.011 | 2 |
| 现网参数 5 | 3.939 | 3.039 | 0.013 | 0 |
| 现网参数 6 | 2.595 | 1.657 | 0.011 | 1 |
| 现网参数 7 | 2.300 | 1.399 | 0.015 | 2 |
| 现网参数 8 | 2.688 | 1.775 | 0.011 | 2 |
| 新进程首场，单独计时重采样 | 3.010 | 1.389 | 0.719 | 1 |
| 本地重采样预热 1 | 3.396 | 2.436 | 0.018 | 0 |
| 本地重采样预热 2 | 2.197 | 1.296 | 0.012 | 2 |
| 本地重采样预热 3 | 2.821 | 1.918 | 0.013 | 2 |
| 本地重采样预热 4 | 3.294 | 2.391 | 0.015 | 2 |

### 首声延迟落在哪一段

1. 在新进程首场的重复试验里，首块数据在请求后 1.389 秒到达，解码到可入缓冲花了 719.44 毫秒，其中 `resampy.resample(24000→16000)` 占 718.93 毫秒。启动时用同形状零 PCM 单独预热花 694 毫秒，后续 4 场首块重采样降至 11.72–17.68 毫秒。预热调用只在本地运行。
2. 应用侧重采样稳定后，主要波动出现在 8002 的响应头到首个音频块之间。HTTP 响应头在 6.65–8.83 毫秒内返回，首个 `RIFF` 头和首块 61,440 字节 PCM（24kHz、16-bit 单声道共 1.28 秒）要到请求后 1.296–3.039 秒才到。两场在 TTS 首块阶段已分别耗费 2.759 和 3.039 秒。它们的本地解码仅 11–13 毫秒。
3. 首块足够填满 1.28 秒水位，从重采样完成到音频 pacer 最多约 7 毫秒。pacer→WebRTC 发送轨是稳定的 0.751–0.757 秒，发送轨→接收端可闻帧为 0.104–0.141 秒。首片渲染 HTTP 用时 0.780–0.817 秒，与该保留期并行。应用侧首张说话画面推送落后音轨起点 76–141 毫秒。这个差值是发送侧测量。
4. 根据应用预热日志的结束时间和请求耗时回推，首块等待超过 1.6 秒的 7 场均和 8010 或 8015 的预热请求重叠。两场最慢样本中，两套应用的预热均已在途。该观测支持共享负载造成延迟波动。8002 的日志能按 UTC 秒和开场文本匹配后台请求 ID，缺少逐请求队列出入和模型阶段时刻，故排队与合成各自的贡献仍未拆开。

### 句内音频连续性

共 21 次超过 80 毫秒的接收间隔，出现在 11/13 场。21 次都在新 TTS PCM 块到达后的 22.59–26.88 毫秒恢复接收。最差一场在 feed 后 5.379 秒收到最后一帧，下一块 PCM 在 8.710 秒到达，接收端于 8.735 秒恢复，帧间隔 3.356 秒。状态接口的 TTS/渲染错误均为空，单凭健康检查会漏掉这种供给欠载。

### 验收现状和复现

现网参数 8 场中 5 场超过 2.5 秒，可闻首帧中位数 2.641 秒，最慢 3.939 秒。仅预热本地重采样消除了约 0.7 秒的新进程首块开销，4 场对照仍有 3 场超过目标，且有断档。按本次发送和接收耗时，留给已预热链路的 TTS 首块预算约 1.6 秒。共享 8002 的首块等待和后续供给仍制约验收。正式判定沿用 [§8 门禁复核](../../tests/baseline/gates/PERF-20261206/GATE.md)。

- 原始逐帧接收与逐块 TTS 时刻。[现网参数](../evidence/perf-20261206/live-opening-trace/current/aligned.json) · [新进程对照](../evidence/perf-20261206/live-opening-trace/cold-resampler/aligned.json) · [预热本地重采样](../evidence/perf-20261206/live-opening-trace/warmed-resampler/aligned.json) · [后台请求关联](../evidence/perf-20261206/live-opening-trace/backend-correlation.json)
- 使用隔离目录启动脚本 `serve <dir>`，依次执行 `receive <dir> --count 8` 和 `summarize <dir>`。新进程对照以 `serve <dir> --warm-resampler` 启动，保持 IC16 和 0.75 秒保留期。[采集脚本](../../tests/tools/perf_e2e_20261206/trace_live_opening.py)

## 13. 独立 TTS 预热并发对照（2026-12-06 13:30–13:55 UTC）

> 本节回应用户要求的独立 TTS 对照。结论：**单请求（不跑周期预热）8/8 达标；周期预热并发 0/8 达标。** 周期预热会与开场首句争用同一 TTS 队列/算力，应当停掉；本地重采样只预热一次，不占服务端。

### 13.1 独立 TTS 与口径

- 容器使用与现网相同的本地镜像 `quay.io/ascend/vllm-omni@sha256:eecb…ffed1`，卡 3 测试空位，`127.0.0.1:18818`，同一模型 `/work/weights/Qwen3-TTS-12Hz-1.7B-Base`。
- 只导入 `zh_meet_m01`：AISHELL 种子 `rs20_S_001-M`，4.085s、16k mono，sha256 `261c4d…c9a7`；没有导入用户音色。
- 服务端 stock `qwen3_tts.yaml` 与现网一致（sha256 `02445c…d8471`：steady 25 帧、left context 72）。应用请求固定 `initial_codec_chunk_frames=16`、`prebuffer=1.28`、`reserve=0.75`。
- 应用与接收端都是本机进程，使用同一 `CLOCK_MONOTONIC`；`/human` 与接收端在同一主机，故无跨机时钟误差。每次都是真实 WebRTC、新的 session、真实 `/api/host/feed`（2s 静音 WAV），`opening` 从 `HOST_FIXED_CACHE_KINDS` 中移除，并在 trace 中确认存在真实 TTS 请求。
- 负载组按 `single,periodic,periodic,single` 交错 4 轮，共 16 场；`periodic` 在 `/feed` 前启动两条周期预热（4s、8s 周期，各自“完成再睡”），并在开场请求提交时确认两条都已在途。采集结束后确认无残留预热。

### 13.2 结果（16 场，独立 TTS）

| 条件 | 场数 | 首声 p50 | 首声 min/max | 首块 TTS p50 | PCM >80ms 间隙 | 最大帧间隔 | 达标 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 单请求 | 8 | **2.286s** | 2.245 / 2.363s | 1.357s | **0** | 29.8ms | **8/8** |
| 周期预热并发（2 条） | 8 | **3.273s** | 3.131 / 11.982s | 2.349s | **23** | 1078.7ms | **0/8** |

- 并发组扣除首个 11.98s 极值后，其余 7 场仍为 3.13–4.31s，20 个 >80ms 间隙；不是单次抖动。
- 23 个接收端间隙中 22 个在下一块 TTS 音频到达后 23–27ms 恢复；首块等待从 1.3s 量级被预热并发推高到 2.2–11.1s，说明预热请求直接占用了首句的 TTS 容量。`16/16` 场均可按 UTC 秒和文本匹配到 8002 之外的独立后端请求 ID。
- 质量：全部 `tts_error/render_error/render_audio_only/asr_error=null`；全部 16 场同一开场文本和同一 m01 音色。

### 13.3 现网验证：停掉周期预热后

现网 8010、8015 都改为 `KUNYU_TTS_WARMUP=0`，并在 app 启动时只做一次 **本地** `resampy` 24k→16k 零 PCM 预热（0.67s，不发 TTS 请求）。隔离 app 仍从 `HOST_FIXED_CACHE_KINDS` 移除 opening，直接使用现网 8002（没有应用侧预热）。8 场冷开场：

| 指标 | 结果 |
|---|---:|
| feed→首个可闻 PCM | p50 **2.245s**，min 2.187s，max **2.378s** |
| >2.5s 场数 | **0/8** |
| PCM >80ms 间隙 | **0** |
| 最大 PCM 帧间隔 | **27.74ms** |
| 首块 TTS | 1.27–1.34s |

**根因闭环**：冷开场超 2.5s 不是 8002 模型本身不可达，而是应用侧周期预热与首句并发争用；停掉周期预热、把本地重采样一次性预热后，现网 0 预热冷开场 8/8 在 2.38s 内且 0 断档。

### 13.4 证据

- [独立 TTS 对照](/root/kunyu-app/deploy/evidence/perf-20261206/isolated-tts-warmup-ab/comparison.json)、[逐场 PCM](/root/kunyu-app/deploy/evidence/perf-20261206/isolated-tts-warmup-ab/aligned.json)、[音色/镜像](/root/kunyu-app/deploy/evidence/perf-20261206/isolated-tts-warmup-ab/tts-ready.json)、[原始 trace](/root/kunyu-app/deploy/evidence/perf-20261206/isolated-tts-warmup-ab/traces/)。
- [现网无预热 8 场](/root/kunyu-app/deploy/evidence/perf-20261206/prod-no-warm-opening/aligned.json)、[原始 trace](/root/kunyu-app/deploy/evidence/perf-20261206/prod-no-warm-opening/traces/)、[采集脚本](/root/kunyu-app/tests/tools/perf_e2e_20261206/trace_live_opening.py)。

### 13.5 边界

- §8 发布门禁仍按 `tests/baseline/20261205_qwen4_f03` 判定，TTS `first_audio_p50`、`max_chunk_gap_p90` 和 render `latency_p50` 仍失败；新基线 `20261206_wave_m01` 未获用户批准，不能当作 PASS。见 [GATE.md](/root/kunyu-app/tests/baseline/gates/PERF-20261206/GATE.md)。
- 独立 TTS 验证使用 stock 25 帧 steady、没有跨机时钟误差；现网 8002 的并发仍可能与其它实际负载冲突。当前产品已停掉两套 app 的周期预热，但 8002 是共享服务，60 分钟真实会议、外网 TURN、真实 Windows 麦克风仍需验证。
