# 数字人播放流畅度修复（2026-12-06）

> 目标：缩短“输入→数字人出声”的等待，去掉说话过程中的音频空洞/断档。
> 环境：150，`wave_stage_man` + `zh_meet_f03` + Qwen3-TTS(8002) + MuseTalk(18830)。
> 基线：`tests/baseline/20261205_qwen4_f03`。本文件记录 f03/2.5 预缓冲时期的代码修复与门禁证据。
>
> **2026-12-06 生产最终态**已切到 `zh_meet_m01` + `wave_stage_man` v2 + prebuffer 1.92 + v2 缓存；
> 用户可感知结果和一键部署见 `RELEASE-0.2.0-PLAYBACK-20261206.md` / `PERF-ROOTCAUSE-20261206.md`。
> 本文件的代码改动（预渲染重叠、deadline pacing、1.6s 后片、分句合并）仍是生产基础。

## 1. 实测到的三个独立问题

1. **首段口型渲染串行在首声后面**。一次自由问答：LLM 首块 0.27s，TTS 首包
   0.92s，TTS 在 3.70s 才按 2.5s 预缓冲交出首批音频，首段 2.08s 素材再渲染
   2.13s，首声被渲染整段推迟。TTS 的 2.5s 预缓冲本身不能降低：8002 首个
   音频块约 3.9s 到达，阈值被块边界支配（见 `TTS-TRIM-20261205.md` §4）。
2. **逐帧发帧时钟被转换开销吃掉**。旧 `_render_legacy_loop` 每帧推送后固定
   `wait(0.02)`，推送/队列开销让实际间隔略大于 20ms；接收端每句出现 2–10 个
   20ms 时间戳空洞，同时发送队列积压最多约 1.7s（听起来“越说越慢”）。
3. **2.4s 后片在第二片出现真实断档**。修好逐帧时钟后，播放不再有积压，
   第二片 PCM 要等 TTS 再产出约 0.4s 才切出，再串行渲染约 0.9s，超过首片
   1.92s 的播放余额，实测空洞 0.57 / 0.73 / 0.78s。把后片缩到 1.6s 后，
   第二片在首片播完前就绪，9 次复测 0 空洞。

## 2. 改动

- `tts/omnitts.py`：预缓冲期间回调 `prerender_tts_start`，只提前渲首段画面；
  音频仍按原 2.5s/句尾水位释放。预览失败只记日志，不影响整句/兜底。
- `avatars/remote_m150_avatar.py`
  - `prerender_tts_start` / `_discard_prepared_start`：预览结果与 TTS token
    绑定；打断、换句、兜底换波形、generation 变化时丢弃；同一 PCM 只消费
    一次，不重复播音。
  - `_cut_position(..., available=True)`：允许按当前已到 PCM 切出完整首片。
  - 首片对象保持同一身份（用 list 而不是新建 tuple），end 标记原地写入，
    预取结果按 `id(piece)` 只命中一次。
  - `_render_legacy_loop`：按帧长维护 deadline，转换/调度开销计入本帧 20ms；
    欠载后重开时钟，不补发过期帧。
  - 后片默认 2.4→1.6s、下限 2.0→1.2s（`REMOTE_RENDER_CHUNK_SEC` /
    `REMOTE_RENDER_CHUNK_MIN_SEC` 仍可覆盖）。
- `tests/test_remote_m150.py`：新增 5 个回归（预渲与缓冲重叠、取消后不串句、
  整句恰好落在首片时仍发 end、连续对话允许预览、发帧时钟含转换开销）。

## 3. 实测（同机、同形象/音色、未缓存输入）

### 3.1 aiortc 接收端，9 次（3 句 × 3 轮）

| 场景 | 原版 onset 中位 | 修复后（1.6s 片） | 20ms 空洞 |
|---|---:|---:|---|
| 短句 | 3.865s | **3.131s** | 2/2/3 → **0/0/0** |
| 长句 | 4.713s | **3.917s** | 8/10/9 → **0/0/0** |
| 自由问答 | 4.820s | **3.618s** | 5/4/5 → **0/0/0** |

- 2.4s 后片的修复中间版本：长句 3 次出现 0.57/0.73/0.78s 空洞；1.6s 后 0。
- 原版的长句“空洞”中有若干是发送端 starvation 后的时间戳跳变；修复后不再
  出现。

### 3.2 真实 Chromium（工作台页面，远端音轨播放时钟）

| 场景 | 原版 onset（2 轮） | 修复后 onset（2 轮，1.6s 片） | ≥150ms 静音 |
|---|---:|---:|---|
| 短句 | 3.897 / 3.846s | **3.187 / 3.153s** | 0 / 0 |
| 长句 | 4.842 / 4.997s | **4.050 / 3.975s** | 0 / 0 |
| 自由问答 | 4.282 / 4.213s | **3.637 / 3.590s** | 0 / 0 |

- 2.4s 配置的真实浏览器复测里，长句仍有 0.57s 空档；1.6s 配置 0。
- headless Chromium 无真实扬声器/麦克风；每帧回调约 100ms 的抖动是
  headless 合成器调度，不作为播放停顿证据。
- 工作台 `chat` 若把答案按逗号拆成多个 TTS 请求，第二分句需等自己的整段合成
  （短句约 1.7s）才出声，会形成约 1.2s 的**分句间**停顿。这是 TTS 串行
  合成问题，不是本次播放链路修复的范围；见 §5。

### 3.3 门禁

| 门 | 结果 | 证据 |
|---|---|---|
| dry-run | PASS | `tests/baseline/gates/PLAYBACK-20261206/dry-run.txt` |
| unit-only（最终代码） | PASS（22 modules） | `tests/baseline/gates/PLAYBACK-20261206/unit/20261206_032101.GATE.md` |
| components（asr/tts/llm/render） | PASS（TTS 1 WARN：duration +11.4%，PROPOSED 阈值内） | `tests/baseline/gates/PLAYBACK-20261206/components/20261206_025400.GATE.md` |
| E2E-A 全缓存 | PASS（9/9 命中；opening 0.212s；final→audio p50 0.278 / p90 0.606 / max 1.049；15 转写；4/4 动作） | `tests/baseline/gates/PLAYBACK-20261206/e2e-a/20261206_025736.GATE.md` |
| E2E-B miss（1.6s 片） | PASS（8/9 命中 + 1 live；p50 0.273；现场回答 4.817s；opening 0.227s） | `tests/baseline/gates/PLAYBACK-20261206/e2e-b/20261206_031509.GATE.md` |

接收端与浏览器逐例数据同在 `tests/baseline/gates/PLAYBACK-20261206/`：
`receiver-before.json` / `receiver-after-24.json` / `receiver-after-16.json`、
`browser-before.json` / `browser-after-16.json`。

## 4. 生产部署与生产烟测（2026-12-06 06:34 UTC）

已部署到 150 的 8010（备份 `/root/kunyu-backups/playback-20261206/`）：

- `.env`：`REMOTE_RENDER_CHUNK_SEC=1.6`、`REMOTE_RENDER_CHUNK_MIN_SEC=1.2`；
- `avatars/remote_m150_avatar.py`、`tts/omnitts.py` 更新；
- `meeting_host/cache/clips/wave_stage_man` 33 clips（f03 + wave）已复制；
- `kunyu-app.service` 重启一次，`NRestarts=0`，`/api/host/status` 200，
  `tts_error=null`、`render_error=null`、`render_audio_only=false`。

生产真实播放烟测（8010 `/offer` + `/human`，无页面占用）：

| 场景 | 首声 | >100ms 断音 | 20ms 时间戳缺口 |
|---|---:|---:|---:|
| 短句 | 3.212s（首次）/ 4.861s（TTS 慢时） | 0 | 0 |
| 长句 | 3.805s / 3.826s | 0 | 1–2 个 |
| 工作台问答（合并分句后） | 4.108s | **0** | 2 个 |

短句 4.861s 的这次是共享 8002 TTS 在另一头像构建（54 核 CPU）期间变慢所致；
同段直接 TTS 首包 6.807s、总 13.455s，构建结束后恢复 0.92s 首包。并发两次
TTS 请求首包 1.25/1.71s、总 6.2/6.8s（单条约 2.2s 音频）——共享 TTS 在并发时
明显退化。这是资源共租问题，不是播放链路回归。

### 4.1 工作台问答分句合并（第二阶段）

`llm.py` 原来在逗号处就切分并各发一次 TTS：短分句之间要等下一段整句合成，
实测出现约 1.2s 停顿。现改为：

- 句末（`。！？!?…` / 换行）一定切；
- 逗号/分号/冒号仅当当前片段 ≥16 字才切；
- 片段上限 60 字，避免长句无标点时无限等待。

实测生产问答“记录决策要点，明确责任分工，跟进执行落地”类答案合成一次，
4.108s 连续语音、**0 个 >100ms 断音**。句末之间的串行合成停顿仍在（受共享
TTS 并发退化限制，未做预合成）。

## 5. 部署要点（保留作回滚/换机参考）

本节保留用于换机/回滚核对；150 已按 1–4 完成（06:34 UTC）。

1. `.env` 必须显式写 `REMOTE_RENDER_CHUNK_SEC=1.6`、
   `REMOTE_RENDER_CHUNK_MIN_SEC=1.2`；150 曾在 `.env` 写 2.4，会覆盖代码默认值。
2. 代码：`avatars/remote_m150_avatar.py`、`tts/omnitts.py`、`llm.py`（+测试）。
3. 重启一次 `kunyu-app.service`；不需要重启 8002/18830/18010/18800。
   会议/页面进行中不要重启。
4. wave 缓存 33 clips 已复制到生产 cache（a36 保留）。
5. 回滚：`.env` 改回 2.4/2.0 并重启；代码 `git revert` 对应提交后再同步。

## 6. 未闭环

- 工作台句末之间的 TTS 串行停顿仍在：短分句合并已上线，但两个整句仍要等
  第二句完整合成；在共享 8002 上并发合成会退化（实测两条并发首包
  1.25/1.71s、总 6.2/6.8s），不能直接做“预合成下一句”，需要专用 TTS/副本。
- 共享 8002 在他人头像构建/基准时可从 0.9s 首包退化到 6.8s，短句请求 15s
  读超时后走兜底；这是资源共租问题。商业级需要专用 TTS 或优先级/配额。
- 真实 Windows 麦克风/系统音频、Wi‑Fi 网络抖动、60min 会议未测；本轮是
  loopback + headless 浏览器。
- `E2E-B` 的现场回答 4.87s 主要来自 TTS 首个 3.9s 音频块 + 主持决策；
  进一步降低需要 TTS 服务流式 code2wav（已做 pilot，见 §8）。

## 7. v2 头像（Codex）协调与缓存（2026-12-06 09:00 UTC）

Codex 的本轮研究落在本地：

- `deploy/docs/AVATAR-REALISM-20261206.md`：素材/模型上限诊断；v2 286 帧、
  1920×1080、11.4s 自然待机、人脸 240px；接缝 1.15。
- `deploy/docs/AVATAR-WAVE-DEPLOY-20261206.md`：v2 生产切换记录、旧包备份、
  未跑 §8 门禁的缺口说明。
- 另有 `app.py`（远程单形象回退）、`server/avatar_routes.py`（renderable）、
  `web/index.html`（STUN/5s ICE 超时/外网提示）未提交改动。已导出到
  `/root/kunyu-playback-V8uZLP/codex-v2/`（补丁 + 文档）；这些需在源仓库
  提交后再 `sync-150`，否则会被覆盖。

发现并修复的联动问题：18830 已是 v2（286 帧/1920×1080），但 06:34 复制的固定
话术缓存仍是旧 21 帧/1280×698，会在固定开场显示旧形象。处理：

- 旧缓存移到 `/root/kunyu-backups/playback-20261206/wave-cache-v1`（42MB）；
- 用 v2 渲染重建 33 条，全部 1920×1080（199s，单条 1.1–16.3s）；
- v2 全缓存 E2E-A：**PASS，9/9 命中，opening 0.236s，final→audio p50 0.300s /
  p90 0.640 / max 1.122，15 转写**。

v2 渲染组件门禁：

- `render.latency_p50` **1.8879 / 1.8985s**（两次 3 reps）vs 旧阈值 1.868s
  （baseline 1.6982 × 1.10），**FAIL +1.1–1.9%**；fps 25、帧数/时长/配对画质
  全部 PASS。
- 这是 1080p 头像换来的真实 +11.2–11.9% 渲染延迟，不是可忽略噪声。按
  §8 必须新建 `BASELINE-CHANGE` 或优化渲染到 ≤1.868s；**未擅自放宽阈值**。
  该 1.9s 是 4s 片段的组件值，仍 >2x 实时；1.6s 直播片渲染约 0.76–1.05s，
  预渲染下不进入首声关键路径；对用户首声的直接影响小于 TTS。

## 8. 专用 code2wav TTS 试点（NPU7/18817，已清理）

在 NPU7 用现成 `start_stream_18817.sh` 起专用 Qwen3-TTS（KT_STREAM=1，
ref-state cache），注册 f03，隔离 app 指向 18817；渲染使用 v2 18830。结果：

| 配置 | 首声 | 平滑性 |
|---|---:|---|
| P1.6 + F1.2/1.6 | 短句 2.42–2.49；长句 2.47–2.91；问答 2.89–3.22 | 长句 **3 个空洞/1.8–1.96s 丢音**；短句 1 次 240ms |
| P2.5 + F1.2/1.6 | 短句 2.625s | 长句 4.226s，仍有 1 个 **0.4s 断档**/2 个 20ms 洞 |

结论：

- 专用实例能消除共享 8002 的共租尖峰（本次 0.9→6.8s 的根因）；
- code2wav 对短句首声有效（2.4–2.6s），但 TTS 供给只有 ~1.0x，
  **长句在 1.6s 或 2.5s 预缓冲下都会欠载**，不能作为商业级平滑方案；
  这与历史 pilot 的“播放静音 22s/max3”一致。
- 试点容器/端口/NPU7 已释放；生产 8002/8010 未切换。

## 9. 下一阶段决策（需产品/资源确认）

1. **v2 渲染基线**：为 1080p 头像新建 `BASELINE-CHANGE-20261206-V2`
   （render p50 1.89，保留旧基线），或把渲染优化到 ≤1.868s；二选一后才能
   说 v2 过门禁。
2. **TTS 模型**：若坚持 <2.5s 首声 + 长句平滑，当前 Qwen3-TTS 供给不足。
   可选：Matcha（供给 26x，音色不同，需 A/B signoff + “依次→按顺序”
   CER 模板修复）或 ZipVoice（同音色 3x，音色相似 0.73、CER p90 8.4%）；
   都需 60min 长稳和用户试听。专用同款 Qwen3-TTS 只能解决共租尖峰，
   不能突破供给。
3. **生产现状**：8010 已跑播放修复 + 分句合并 + v2 缓存；TTS 仍 8002。
   在 v2 基线与 TTS 模型决定前，不建议再切 code2wav。

## 10. 与 Codex PERF-ROOTCAUSE 对齐（2026-12-06 10:05）

Codex 的 `deploy/docs/PERF-ROOTCAUSE-20261206.md` 已把三条用户症状拆开并直接改了生产：

- 首次连接：双端 STUN 等待 → LAN 无 STUN、ICE 600ms、服务端 `stun: ''`；
  生产 firstFrame p50 **268ms**（旧 3.96s）。
- 音色：生产默认从 f03 切到男声 m02 → 当前 `config.yaml` **m01**（09:32）；f03
  已从 8002 移除/retired；缓存 33 f03（旧 1280×698）+ m01 9 + m02 9（1920×1080）。
- 吐字：`AUDIO_FIRST=1`、`STARTUP_RESERVE=0.8`、`FIRST=1.28`、`CHUNK=1.6`、
  `prebuffer=1.28`；Codex 只验证了 cache-hit，live 未测。

我们的补齐（生产同代码/同配置/同 m01 缓存，隔离 8020，2026-12-06 09:48–09:56）：

| 项 | 结果 |
|---|---|
| E2E-A 全缓存 | PASS，9/9，opening 0.260s，final→audio p50 0.289 / p90 0.629 / max 1.118 |
| E2E-B 8 缓存+1 live | PASS，p50 0.285，**现场回答 3.553s**（旧 4.87/5.64） |
| live PCM 间隙 | 每条发言 max ≤20.2ms，**0 个 >80ms**（含现场回答；`live-e2e-b/pcm-gaps.json`） |
| v2 渲染基线 | 已批准并复跑 PASS（1.9066 ≤ 2.0884；`BASELINE-CHANGE-20261206-V2`） |

ZipVoice m01 同音色 pilot（CPU 18811，m01 参考）：

- TTFB p50 0.918s、供给 1.607x、c1 60 句 179.6s、CER mean 1.96% / p90 5.56%；
- **音色相似度对 Qwen m01 -0.020（不是同音色）**，时长比 0.678（语速快 25–33%）；
- 结论：不应切生产；60min 长稳不再跑（同音色/时长已不满足）。A/B：
  `/root/kunyu-playback-V8uZLP/zipvoice-ab-m01/`。

剩余：m01 的 TTS baseline/voice signoff（Codex 换音色未补 `BASELINE-CHANGE-VOICE-M01`）；
f03 旧 33 条缓存与 v2 头像不一致，建议移备份；Codex `PERF-FIX` 与我们的补丁回源
Windows 的合并顺序；生产 m01 的 60min/真实 Windows 未测。
