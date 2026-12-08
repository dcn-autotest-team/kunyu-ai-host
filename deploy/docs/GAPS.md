# 部署/运维缺口清单（2026-12-05）

> **2026-12-05 16:25：已整合到 `TODO-MASTER-20261205.md`（唯一执行清单）；本文件保留为来源记录。**
> 这是“上线前还缺什么”的核对表，不是宣传页。P0 未闭环前，不要对客户承诺“一键 Docker 已验证”。

## 已有（本包新增）

- [x] `deploy/agent/deploy.sh` 统一入口：preflight/init/up/down/status/verify/logs/backup/rollback/seed-voices
- [x] `deploy/agent/contract.json`：Agent 可解析的命令/JSON/退出码/端口/服务
- [x] `deploy/docker/compose.yaml`：app/asr/render/tts/llm；profiles `full/core/tts/llm`；host network；NPU 卡映射
- [x] `deploy/docker/app|asr|render/Dockerfile`
- [x] `deploy/models/manifest.json` + `export-current.sh`
- [x] `deploy/images/images.lock` + `save-images.sh`
- [x] `deploy/docs/AGENT-DEPLOY.md`、`RUNBOOK.md`、`MODEL-IMAGE-MANIFEST.md`
- [x] `preflight` 在 150 实跑：模型/证书/镜像检查通过；compose v5.8.1 已装，仅旧栈端口 warn
- [x] `verify` 在 150 实跑：app/asr/render/tts/llm 全部 200
- [x] `docker compose` v5.8.1 安装；`docker compose config` 通过
- [x] YAML/JSON 语法校验通过

## P0（上线前一键部署必须闭环）

1. **Compose 已离线打包；app+asr 已蓝绿 `up`，全栈 `full` 未跑**  
   包内自带 Compose v5.8.1 aarch64 二进制，`install-compose.sh` 不再现场下载。`compose.rehearsal.yaml` 已在 18001/18000 用生产 tag 拉起 app+asr，healthy；正式 `full`（含 render/tts/llm 容器）仍需蓝绿机或停旧栈窗口。
2. **app/asr/render 镜像已构建，全部走离线 wheelhouse**  
   `kunyu-app:demo` 25.5GB、`kunyu-asr:demo` 24.4GB、`kunyu-render:demo` 25GB；Dockerfile 用 `--no-index --find-links=/wheels`，不现场访问 PyPI。ASR 首次因 `opentelemetry-api 1.46` 与 FastAPI telemetry 冲突，已 pin `1.45.3` 重建。生产 tag 在 18001/18000 healthy，browser 采集 E2E 512 帧/max gap 32ms。
3. **render 容器已在卡 7 蓝绿实跑；现网卡 6 未切换**  
   `kunyu-render:demo` 在 `/dev/davinci7`、18930 实跑：load 10.8s；首次 `/render` 34.7s（CANN 编译），warm 10.56s→3.2s；app+asr+render 三容器 E2E 504 帧/max gap 46ms。必须挂可写 `kernel_meta`，否则 500。正式 full 仍需避免与现网卡 6 冲突（蓝绿 `RENDER_NPU=7`）。
4. **全栈 `up` 未执行；app+asr 蓝绿预演已执行**  
   150 端口/NPU 被现网占用，不能同时跑。已在 18001/18000 用 `compose.rehearsal.yaml` 拉起 app+asr（host render/TTS/LLM），healthy 且 E2E 通过；正式 `full` 仍需蓝绿机或停旧栈窗口。
5. **模型 bundle 未打包成可搬走产物**  
   `export-current.sh` 默认 copy 9GB；150 本机已生成 bundle 并通过 preflight，但尚未在**另一台目标机**做过 rsync + preflight 全绿。LLM 170GB 需单独搬运/挂载。
6. **音色 seed**  
   TTS 容器重建/新机后需要 `seed-voices`；参考音 `ref_1.wav` 与 `ref_text` 必须一字不差。尚未在新容器验证。
7. **旧栈切换脚本**  
   §5 列了手工停旧栈命令，但没有自动化“备份→停旧→up→verify→失败回滚”的编排；需要人工确认，不能盲目一键。
8. **ASR 18s 修复未跑性能门禁（P0，2026-12-05）**  
   `host/kuntai_asr.py` 已部署到 8010，但没有按 `BASELINE-POLICY.md`/`AGENTS.md` §8 跑五道门、没有 `tests/baseline/gates/<id>.GATE.md`；同步/发布前必须补跑，不能拿 30s 烟测替代。
9. **ASR 修复未回源 Windows/git（P0）**  
   改动只在 150 工作树；`sync-150.sh` 会覆盖。先回源提交，再考虑 sync；详见 `HANDOFF-20261205.md`。

## P1（稳定交付）

- [ ] 镜像离线包校验：`save-images.sh` → `docker load` → digest 对比；57GB+ 传输时间/RTO 未测。
- [ ] 证书自动化：`init` 自签；生产域名证书/续期未做。
- [ ] 监控/告警：只有 healthcheck 和日志；没有 Prometheus/告警/自动重启策略验证。
- [ ] **收音准确率/长稳未闭环**：2026-12-05 做了 256s 合成 WAV 长稳、AISHELL-4 30s 片段 CER、18s 重叠修复（已部署 8010，30s 生产烟测 CER 30.25%）和 Qwen3 可选后端（未启用）；但真实 Windows 麦克风/系统音频、多人抢话、60 分钟以上未测。QwenASR 无自动 fallback。详见 `ASR-ACCURACY-LONGRUN.md`。
- [ ] 数据备份：`backup` 只 tar 状态；没有定时/异机备份/恢复演练。
- [ ] 版本管理：根/web `VERSION` 均为 `620b943...-improvements-prefetch`（2026-12-05 03:47 已对齐），但仍不是 git HEAD；本包文件/文档未回源仓库。体验侧未完成项见 `TODO-20261205.md`。
- [ ] CI：没有 Docker build/pytest/compose config 的自动门禁。
- [ ] 模型许可：MuseTalk/SenseVoice/Qwen 权重对外交付需复核许可证。
- [ ] 安全：`.env`、证书、SENSETIME key 的权限/轮换；容器 privileged 是 NPU 必需，需接受风险。
- [ ] 多机/多卡：当前只按 150 卡 2/4/5/6 映射；其他卡号需改 `.env` 并预检。

## 验收门（Agent 必须按顺序）

```bash
./deploy/agent/deploy.sh preflight --json     # missing=[]/warnings 仅端口
./deploy/agent/deploy.sh up
./deploy/agent/deploy.sh verify               # 5 个 200
./deploy/agent/deploy.sh seed-voices
# 真实浏览器：打开画面→仅播放→开场→手动一句→结束→纪要
```

任一项失败：不要对客户说“已上线”，按 `RUNBOOK.md` 回滚。

## 2026-12-08 发布前追加（话音同步）

- [x] A/V 丢帧：`.env` `REMOTE_RENDER_AUDIO_FIRST_VIDEO` 由 `drop` 改为 `delay`
  （备份在 `/root/kunyu-backups/`）；隔离实测 0 丢帧、30fps、元素偏移
  28.0–30.8ms/漂移 0；部署后 frame media offset p50 -20.3ms/p95_abs
  38.9ms。门禁 `tests/tools/av_sync_gate.py`，
  artifact `tests/baseline/gates/AVSYNC-RELEASE-FINAL-20261208.GATE.md`、
  `AVSYNC-POSTDEPLOY3-20261208.GATE.md`。
- [x] T16 固定缓存缺失：已重建 `tpl_meeting_room_man` 10 条 30fps/m01 clip，
  E2E-A 由 miss 转 PASS；E2E-B live miss 2.329s/3.2s PASS。
- [x] **render 30fps/T16 基线已批准并迁移（2026-12-08）**：旧基线
  `20261206_m01` 是 `wave_stage_man` 25fps；新官方基线
  `tests/baseline/20261208_t16_30fps/` 为 T16 30fps 实测（p50 2.176s/120
  帧，单帧 18.1ms 快于旧 19.0ms），旧基线保留回滚。AGENTS §8 与
  `scripts/release_agent.py` 默认值已更新；详见
  `BASELINE-CHANGE-20261208-RENDER-30FPS.md`。
- [x] **提交/推送/部署（2026-12-08）**：release commit 已 push 到 `backup`
  的 `main`；150 本机按 `sync-150.sh` 同款步骤执行 `git archive HEAD`
  （排除 `.env/config/data/meeting_host/...`）+ 写 VERSION + 重启 + 健康
  检查。`.env` 的 `delay` 与 T16 缓存保留。备注：本沙箱 `ssh kuntai`
  公钥被拒且脚本为 CRLF，原脚本无法直接运行。
- 备注：E2E-B 隔离实例必须用 8016–8020，`run_host_scenario.py --pcm-timing`
  只认这个 allow-list；否则 rc=2。
