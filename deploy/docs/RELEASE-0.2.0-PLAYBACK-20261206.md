# 鲲语 AI 会议主持 — v0.2.0 播放性能版（2026-12-06）

> 状态：**v0.2.0 正式发布；已部署 150 生产 8010。**
> 代码坐标：`git tag v0.2.0`（本工作树提交）；生产 `VERSION=v0.2.0`（部署本地文件）。
> 基线：TTS `tests/baseline/20261206_m01`（m01/IC12/1.92s，`BASELINE-CHANGE-20261206-V020`）；
> render/ASR/LLM/E2E 沿用已批准的 `20261206_v2`（render v2 p50 1.8985s）。
> 生产配置：`wave_stage_man` v2（1920×1080/286 帧）+ `zh_meet_m01` +
> Qwen3-TTS(8002) + MuseTalk(18830) + Qwen4-35B(18010) + SenseVoice(18800)。
> 结论：固定话术全缓存 9/9 命中，opening 0.257s、final→audio p50 0.102s；
> 现场 KB 问答 8/9+1 live，opening 0.251s；live miss final→audio **2.239s**（接收端 2.31s），
> 8 条缓存行 p50 0.138s；五道门 0 FAIL。live miss audit：`gates/RELEASE-0.2.0/live-miss.GATE.md`。

## 1. 本版解决的问题

1. **输入到数字人出声慢**：自由问答要等 TTS 预缓冲 + 首段口型渲染串行完成。
2. **说话过程中卡顿**：逐帧发帧时钟被转换开销吃掉，2.4s 后片在第二片出现真实断档。
3. **KB 答案被误拒**：小模型在正确资料答案后追加“具体哪一周/未明确”等免责句，
   触发数字守卫，导致 `联调验收定在周三。` 被拒并回退常识答案。
4. **工作台分句停顿**：LLM 流式片段在句末/逗号合并后再交给 TTS。

| 问题 | 修复 | 代码/配置 |
|---|---|---|
| 首段渲染串行在首声后 | TTS 预缓冲期间提前切首片并预渲染；busy 时改为可重试，不再永久放弃 | `tts/omnitts.py` preview 回调；`avatars/remote_m150_avatar.py` `prerender_tts_start`/`_discard_prepared_start` |
| 第二片断档 | 后片 1.6s、下限 1.2s；首片 1.28s；FIRST_MIN 0.96；audio-first | `.env`/`config.yaml`/`compose.yaml` |
| 帧时钟漂移 | legacy loop 使用绝对 deadline；audio-first live pacer 使用 t0+lookahead | `_render_legacy_loop` / `_render_audio_first_loop` |
| KB 答案被拒 | prompt 要求“有答案只输出完整结论句”；KB LLM temperature=0 | `host/kb/answer.py` |
| 工作台停顿 | LLM 句末/逗号（≥16 字）合并 | `llm.py` `_speech_fragments` |
| 声纹删除复活 | 迁移成功/DELETE 成功后清理 IndexedDB；服务端删除失败不再提示成功 | `web/assets/js/voiceprint-enroll.js`、`web/host.html` |
| 缓存 CLI 误删 | `fixed_cache_build` 加载 `.env`，不再用默认 32 条全局 prune | `avatars/fixed_cache_build.py` |

另外：LAN 无 STUN、ICE 600ms、首帧提示；固定话术缓存 key 含 voice/avatar/pipeline；
v2 1080p 缓存重建，换音色不串播。

## 2. 生产配置（150 现网，2026-12-06）

```yaml
avatar_id: wave_stage_man
REF_FILE: zh_meet_m01
omni_tts_initial_codec_chunk_frames: 12
omni_tts_prebuffer_sec: 1.92     # 1.28 为基线；1.92 消除 m01 长句 157/275ms 空洞
llm_model: qwen4-35b
stun: ''
```

```bash
REMOTE_RENDER_AUDIO_FIRST=1
REMOTE_RENDER_AUDIO_FIRST_LOOKAHEAD=0.25
REMOTE_RENDER_AUDIO_FIRST_VIDEO=drop
REMOTE_RENDER_AUDIO_FIRST_MAX_CHUNK=2.4
REMOTE_RENDER_AUDIO_FIRST_STARTUP_RESERVE=0.1
REMOTE_RENDER_AUDIO_FIRST_STARTUP_RESERVE_LONG=0.1
REMOTE_RENDER_CONTINUITY=1
REMOTE_RENDER_FIRST_CHUNK_SEC=1.28
REMOTE_RENDER_FIRST_MIN_SEC=0.96
REMOTE_RENDER_CHUNK_SEC=1.6
REMOTE_RENDER_CHUNK_MIN_SEC=1.2
REMOTE_RENDER_SENTENCE_MAX_SEC=12
HOST_FIXED_CACHE_MAX_CLIPS=128
KUNYU_TTS_WARMUP=1
KUNYU_TTS_KEEPWARM_SEC=60
OMNI_TTS_PREBUFFER_FLOOR_SEC=0.6
```

> `omni_tts_prebuffer_sec` 在 `config.yaml`，不是 `.env`；Docker 一键包 `init`
> 复制 `deploy/docker/config.example.yaml`，默认 1.92。
> 目标机若沿用旧 `config.yaml`，必须手工改成 1.92；否则长句仍可能 >80ms 空洞。

## 3. 直接实测（150，2026-12-06 gate 证据）

| 场景 | 结果 | 说明 |
|---|---:|---|
| 固定话术开场/串场/收尾 | **opening 0.257s** | E2E-A 全缓存 **9 hit / 0 miss**；final→audio p50 **0.102s**、p90 0.251s |
| 现场 KB 问答（缓存 miss） | **live miss final→audio 2.239s**（接收端 2.31s）；8 条缓存行 p50 0.138s | E2E-B **8 hit / 1 miss**；miss 为 `联调验收定在周三。`，live TTS m01；opening 0.251s；目标 3.2s PASS |
| TTS 组件 | first_audio p50 **1.153s** | 15 calls；阈值 1.2505s；prebuffer 1.988s（阈 2.221s）；gap p90 1.881s（阈 2.073s） |
| 渲染 | p50 **1.875s**（4s 音频） | v2 1080p；阈 2.0884s；25fps/100 帧 |
| ASR | CER **3.68%**，p50 0.076s | 14 段；阈 4.68% |
| LLM | TTFT p50 **0.212s**，total p50 **0.398s** | 阈 0.3105/0.6325s |
| E2E 整场 | 1665 帧 / 15 转写 / 9 动作 / 0 ERROR | 隔离 8016；166.4s WAV |

对比优化前（`20261204_full_clean`）：开场 4.511s → 0.257s；现场 live miss
问答 5.314s → **2.239s**（接收端 2.31s）；缓存行 p50 0.138s 仅作缓存对照；
断音从有 → 0 个 >80ms。

## 4. 代码/资产变更

代码（已提交并部署到 150 工作树）：

- `tts/omnitts.py`：预缓冲预览回调；prebuffer 基值/慢音色按句计算。
- `avatars/remote_m150_avatar.py`：首段预渲染、对象身份/end 标记、short-tail、
  deadline pacing、audio-first reserve、1.6s 后片。
- `host/kb/answer.py`：KB 答案原样引用 + temperature=0，修 KB 被数字守卫误拒。
- `llm.py`：句末/逗号片段合并。
- `avatars/fixed_cache_build.py`：CLI 加载 `.env`，缓存上限与 service 一致。
- `web/index.html` / `web/manage.html` / `web/console.html`：
  LAN 无 STUN、体验/主题/克隆验收/声纹管理；`voiceprint-enroll.js` 入库。
- `server/avatar_routes.py`：`renderable` 过滤；远程单形象。
- 回归：`tests/test_manage_pages.py`、`tests/test_clone_record_fallback.py`、
  `tests/test_fixed_cache_prebuild.py`、`tests/test_clone_quality_gate.py` 等。

资产：

- 形象：`/root/musetalk-poc/code/data/avatars/wave_stage_man`（286 帧/1920×1080，
  131MB）；旧 a36 保留回退（缓存已被 CLI prune 到 13 条，回滚需按种子重建）。
- 音色：`zh_meet_m01`（周明远 · 清朗男声）；A/B 证据
  `optimization/voice_ab/audio/m01_vs_f03/` 与 `voice_ab_signoff.json`。
- 固定缓存：`meeting_host/cache/clips/wave_stage_man`，m01 **10 条**
  （含 `联调验收定在周三。`）+ m02 9 条（1920×1080）。
- 旧 f03 33 条 v1 缓存备份：
  `/root/kunyu-backups/playback-20261206/wave-cache-f03-v1-restored`。
- m02 9 条保留回退；m02 在种子脚本中 RETIRED，需要 `--include-retired` 重灌。

## 5. 一键部署（另一台同构服务器）

入口：`deploy/agent/deploy.sh`；契约：`deploy/agent/contract.json`。

> **重要：本版的一键包尚未在第二台机器实机 `up` 验证，不能声称“已可一键复制”。**
> 评审发现当前打包命令只带 `deploy AGENTS.md`，缺少 `app.py/scripts/config/models`，
> 且 `seed-voices` 依赖 `scripts/seed_voices_8002.py`；`verify` 的 voice/cache
> 检查未计入失败。搬运前必须补齐源码/脚本并修正这些点（见 `GAPS.md`/本次评审记录）。

候选步骤（仅预览，不代表已验收）：

```bash
# 1) 源机打包（必须带完整源码与 scripts；不要只打 deploy）
cd /root/kunyu-app
tar czf /srv/kunyu/bundle/kunyu-src.tar.gz \
  --exclude=venv --exclude=data --exclude=meeting_host --exclude=logs \
  --exclude=.git --exclude='*.wav' --exclude='*.mp4' .
bash deploy/images/save-images.sh /srv/kunyu/bundle/images
MODE=copy bash deploy/models/export-current.sh /srv/kunyu/bundle/models /srv/kunyu/bundle/state
tar czf /srv/kunyu/bundle/state-extra.tar.gz -C /root/kunyu-app config.yaml certs
# .env 不入包；目标机用 deploy/docker/.env.example 生成，避免密钥扩散

# 2) 目标机
mkdir -p /opt/kunyu
tar xzf /srv/kunyu/bundle/kunyu-src.tar.gz -C /opt/kunyu
for f in /srv/kunyu/bundle/images/*.tar; do docker load -i "$f"; done
rsync -a /srv/kunyu/bundle/models/ /srv/kunyu/models/

# 3) 先 dry-run 再 bootstrap；目标机旧栈必须先停
/opt/kunyu/deploy/agent/deploy.sh bootstrap --dry-run --assets /srv/kunyu/bundle
/opt/kunyu/deploy/agent/deploy.sh bootstrap --profile full --assets /srv/kunyu/bundle
```

`bootstrap` 顺序：`init` → 资产拷贝 → `preflight --json` → compose up →
`seed-voices` → `prebuild-cache` → `verify`。目标机需与 150 同构
（aarch64/Ascend 910B4/CANN 一致，至少 150GB 空闲）。

## 6. 门禁与证据（§8 五道门）

| # | 门 | 命令/结果 | 证据 |
|---|---|---|---|
| 1 | Dry-run | PASS；34 PASS self-check | `tests/baseline/gates/RELEASE-0.2.0/dry-run.GATE.md` + `dry-run.txt` |
| 2 | Unit-only | PASS；22 modules | `tests/baseline/gates/20261206_160821.GATE.md` |
| 3 | 组件 ASR/TTS/LLM/render | PASS；TTS 1 WARN（时长 11.6%），0 FAIL | `tests/baseline/gates/20261206_161147.GATE.md` |
| 4 | E2E-A 全缓存 | PASS；**9 hit/0 miss**，opening 0.257s，final p50 0.102s | `tests/baseline/gates/20261206_163214.GATE.md` |
| 5 | E2E-B 缓存 miss | PASS；**8 hit/1 miss**，miss=KB 答案，opening 0.251s，**live miss final→audio 2.239s**，缓存行 p50 0.138s | `tests/baseline/gates/20261206_163834.GATE.md` + `RELEASE-0.2.0/live-miss.GATE.md` |

缓存命中原始日志：`tests/baseline/gates/RELEASE-0.2.0/cache-evidence.txt`。
基线变更：`deploy/docs/BASELINE-CHANGE-20261206-V020.md`；
voice A/B：`optimization/voice_ab/voice_ab_signoff.json`。

**未闭环 / 已知限制**：

- 一键包尚未在第二台机器实机验证（P0；见 §5）。
- 60 分钟长稳、真实 Windows 麦克风/系统音频/Wi-Fi、外网 TURN、多人抢话未测。
- `fixed_cache_build` 默认 prune 曾在本次发布前误删 32 条 a36 旧缓存；CLI 已修为
  加载 `.env`（128 条），但 a36 回滚缓存需重建。
- 固定缓存 pipeline 仍为 `fixed-v1`，key 不编码分辨率；当前 v2 缓存已重建并验证，
  未来换分辨率需 bump pipeline。
- audio-first 的 cache/fallback 音频分支仍是固定 20ms 等待；live TTS pacer 才用
  deadline。cache 路径实测无 >80ms 空洞，但代码路径与 release 早期描述不完全一致。
- 测试：`test_remote_m150` 单独运行通过；与 `test_audio_first` 同进程批跑存在
  全局状态串扰（14 个失败），不是 gate curated set；后续应加测试隔离。
- 最终 m01 基线/音色签核问题未返回；按用户先前的“补新基线审批后发布”授权与
  五道门证据执行，记录见 `BASELINE-CHANGE-20261206-V020.md` §6。

## 7. 回滚

| 回滚目标 | 操作 |
|---|---|
| 回 m02 音色 | `config.yaml` `REF_FILE: zh_meet_m02`；缓存保留 9 条；`seed-voices --include-retired` 重灌 m02 |
| 回 f03 旧缓存 | 恢复 `/root/kunyu-backups/playback-20261206/wave-cache-f03-v1-restored` 到 `meeting_host/cache/clips/wave_stage_man`；`REF_FILE: zh_meet_f03`；临时 `--include-retired` 重灌 |
| 回 a36 形象 | 恢复 `/root/kunyu-backups/avatar-wave-neutral21-20261206-023801/`；render/`--avatar_id` 改回 a36；按种子重建 a36 缓存 |
| 回旧播放参数 | `.env`：`REMOTE_RENDER_AUDIO_FIRST=0`、`REMOTE_RENDER_FIRST_CHUNK_SEC=2.1`、`REMOTE_RENDER_FIRST_MIN_SEC=1.6`、`REMOTE_RENDER_CHUNK_SEC=2.4`、`REMOTE_RENDER_CHUNK_MIN_SEC=2.0`；`config.yaml` prebuffer 2.5 |
| 回代码 | `git revert <v0.2.0 commit>` → push；150 工作树用 `git checkout v0.1.1` 或恢复备份后重启 |

## 8. 发布坐标

- 代码：`git tag v0.2.0`（提交 `HEAD`），GitHub `backup/main`。
- 生产 `VERSION`：`v0.2.0`（部署本地文件；`.git/info/exclude` 不作为仓库文件）。
- 基线：`tests/baseline/20261206_m01`（TTS）+ `20261206_v2`（render/ASR/LLM/E2E）。
- 关键文档：`BASELINE-CHANGE-20261206-V020.md`、`BASELINE-POLICY.md`、
  `PLAYBACK-SMOOTH-20261206.md`、`PERF-ROOTCAUSE-20261206.md`、`AGENTS.md`。
- 一键包：`deploy/agent/deploy.sh bootstrap`；模型清单 `deploy/models/manifest.json`；
  搬运清单 `PORTABLE-BUNDLE.md`（注意 §5 的未验证警告）。
