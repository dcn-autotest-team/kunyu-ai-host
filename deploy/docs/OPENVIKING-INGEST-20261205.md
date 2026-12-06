# 鲲语 AI 会议主持 — OpenViking 归档知识

> 归档日期：2026-12-05。只保留跨任务可复用的硬事实、事故边界和踩坑结论。
> 不记录当前在线状态、临时数字、个人偏好；当前状态以 `AGENTS.md` 和 150 实际核查为准。
> 详细部署/运维见 `AGENTS.md`、`deploy/docs/RUNBOOK.md`、`deploy/docs/BASELINE-POLICY.md`。

## 1. 源码与部署边界

- **源码唯一真身在 Windows git 仓库**；150 的 `/root/kunyu-app` 是部署树，不是源码真身。
- 150 同步是“归档覆盖”，**排除** `config.yaml`、`.env`、`certs/`、`data/`、`meeting_host/`、`venv/`、`logs/`。
  - 后果：直接在 150 改代码，下一次 `sync-150.sh` 会覆盖；改 `config.yaml` 结构必须在 150 手工补键。
- 150 热修/验证过后，**先回源 Windows/git 再 sync**；回源前不要跑 `sync-150.sh`。
- 150 上卡 0–5 有 ASR/TTS/LLM，卡 6 是渲染，卡 7 有他人 TTS；不要擅自回收或切分。

## 2. 会议中的硬约束

- **会议进行中不重启 8010、不切 Profile、不打断 c2w 预热**；一次只允许一个写入者。
- 会议状态判定：`runner.status()` 的 `running=true` 或 brain state 为 `discussing/closing`。
  页面 `/api/host/status` 也必须 fail-closed：查询失败/字段缺失时按“无法确认”禁用，而不是放行。
- Profile 切换已有四层门禁：
  1. 设置页 3 秒轮询 + 状态不可用时禁用；
  2. 后端真实切换前检查，会议中返回 409；
  3. CLI 启动时、c2w 预热后、写配置前、写配置后、重启前各检查一次；
  4. 发现会议就停止本次启动的 c2w、还原备份、删除 `.active_profile`，不重启 8010。
  `--force` 只允许人工确认无会议后的维护场景；网页永远不使用。
- **c2w 预热需要几分钟**，这是最容易漏掉的竞态窗口；只在切换开始时检查一次是不够的。
- Shell 里禁止写 `meeting_busy; rc=$?` 这种裸调用：在 `set -e` 下，空闲状态返回 1 会让脚本静默退出。必须用 `if meeting_busy; then ... else rc=$?; fi` 捕获。

## 3. systemd 任务与 `--no-block`

- Profile 切换通过 `systemd-run` 拉起一次性 unit；后端 HTTP 请求不能同步等待几分钟的重启。
- **必须用 `systemd-run --no-block`**。否则对 `Type=oneshot` 的调用可能等 15 秒超时，后端误把任务标成 failed，进而允许第二个重复切换任务并启动多个 c2w 预热。
- 一次性 unit 被 TERM 终止时，它启动的 c2w systemd 服务不一定会自动停止；需要显式清理残留的 `kunyu-tts-c2w`，确认 18817 端口释放、卡 3 无进程。

## 4. 音色、默认值与缓存强耦合

- `config.yaml` 的 `REF_FILE` 是稳定 profile 的默认音色；host 页面空 voice 时使用它。
- 固定句缓存 key **包含 voice**；换默认音色后旧缓存不会命中。
  - 后果：开场/收尾/advance 等固定句会重新走实时 TTS；需要时在空闲窗口重建缓存。
  - 旧音色缓存不会被误播，但会占空间，可在确认后清理。
- 改默认音色至少要同时处理：`REF_FILE`、重启 8010、目标音色已注册、缓存/门禁口径、seed/启动脚本。只改配置或只删音色会造成“默认指向不存在的音色”。
- 受管音色变更属于 `AGENTS §8` 范围；换音色/换模型需要对应 A/B/签核与门禁证据，不能只凭一次试听。

## 5. 音色库的持久化与删除陷阱

- 8002 与 c2w/18817 是**两套独立音色库**：在 8002 加的音色不会自动出现在 c2w。
- c2w 的 speaker 文件在持久 home 卷：`/root/tts_c2w/home-prod/.cache/vllm-omni/speakers/`；容器重建若换 home 卷会丢。
- 8002 的生产容器没有把 speaker 缓存 bind 到同等级长期卷；容器删除重建可能丢上传音色，需用备份 manifest/refs 重灌。
- `seed_voices.sh`、`seed_aishell_voices.py` 等 seed 脚本是“幂等重灌”，**会把已删除的默认/会议音色重新加回来**。要永久删除某个音色，必须同时修改 seed 列表或加 blocklist。
- 新参考音频建议：
  - 16 kHz、单声道、PCM-16；裁到约 4–8 秒干净单人语音；
  - 先做能量 VAD，保留 0.1 秒边缘；峰值归一化即可，不要过度降噪；
  - `ref_text` 必须与裁剪后的音频对应；ASR 文本可能有同音错字，需人工校正；
  - 太长（15–24 秒）的参考会增加 TTS 负担，优先裁剪。
- 注册成功后至少做一次短句合成验证；HTTP 200 的“上传成功”不等于该音色一定能合成。

## 6. 浏览器音频与 WebRTC

- 浏览器采集麦克风/系统音频要求安全上下文：必须 HTTPS 或 localhost；`http://IP` 下 `navigator.mediaDevices` 不可用。
- 150 使用自签证书；首次需在浏览器信任。
- 电脑声音路径是 `getDisplayMedia`，共享屏幕时必须勾选“分享系统音频”；刷新页面后要重新共享。
- aiortc 依赖必须锁版本：`aiortc==1.15.0`、`av==17.1.0`、`pylibsrtp==1.0.0`、`aioice==0.10.2`、`cryptography==44.0.3`、`pyOpenSSL==25.0.0`。`cryptography 51` 会让 DTLS 卡在 connecting、0 帧。
- 服务端 `soundcard` 在 150 不可用是正常的；BS 端采集由浏览器/外挂采集器完成。

## 7. 门禁与发布口径

- 受管改动必须过五道门：dry-run → unit-only → components → E2E-A 全缓存 → E2E-B 缓存 miss；每次留 `tests/baseline/gates/<id>.GATE.md`，0 FAIL；SKIP 必须写原因。
- 环境被 live meeting、他人 NPU/VLLM 或门禁占用时，报告 blocker；**禁止**用推算值、单次最快值或模拟管线替代实测。
- 固定缓存命中时，依赖 render 日志的 `final_to_audio` 指标会漏计；这是已知盲区。修正必须走 `BASELINE-CHANGE-<date>.md`，不能私下放宽阈值。
- 演示冻结期间：不 sync、不重启 8002/8010、不开第二个页面、不跑回归。

## 8. 操作与多 agent 纪律

- **不要用真实 DELETE/POST 去“探测”接口是否存在**：一次探测就可能删除生产音色/创建任务。先读 API 文档、`OPTIONS` 或隔离实例验证。
- 多 agent 同时写同一棵树时，先看文件 mtime/`cmp`；发现他人未提交改动先保留，不覆盖。并发改动可能已被重启加载，必须逐项确认。
- 误删/误改后先恢复服务，再继续原任务；恢复动作本身也要验证合成/健康状态。
- 任何“已部署”不等于“已验收”；没有实际跑过的门禁、长稳、真实会议，不要写成结论。

## 9. 常用只读核查入口

```bash
ssh kuntai 'systemctl is-active kunyu-app; cat /root/kunyu-app/VERSION'
curl -k -sS https://192.168.41.150:8010/api/host/status
curl -k -sS https://192.168.41.150:8010/api/host/voices
curl -sS http://127.0.0.1:8002/v1/audio/voices
curl -sS http://127.0.0.1:18817/health   # c2w 启用时才有
npu-smi info
```

- 数据：`/root/kunyu-app/data/admin.db`、`meeting_host/minutes`、`meeting_host/kb`、`meeting_host/cache`。
- 配置/音色改动前先备份 `config.yaml`、`.env`、`.active_profile`；回滚要连同 seed/音色一起恢复，否则会出现默认指向不存在音色。

> 详细环境、原始测试数据和复现命令见 `OPENVIKING-QWEN4-TTS-EVIDENCE-20261205.md`。

## 10. LLM 服务冷启动与 TPOT（仅当云端 OpenViking 复用 Qwen4-35B-A3B / vLLM-Ascend）

- **`/health` 200 不等于可服务**。vLLM-Ascend 在第一个真实请求才惰性捕获图：
  c1 第一条约 **49s**、第一个 c4 批次 **5–12s**、c8 **8–62s**；p50 会把这些尖峰藏掉。
  压测/验收必须单独记录“第一条 c1”“第一个 c4/c8”，不能只看 p50。
- warmup 顺序必须 **大 batch → 小 batch**：c8 → c4 → c1。反过来先暖 c1、再暖
  c4/c8，会把 c1 稳态从 0.214s 推到 0.25–0.27s；按 c8→c4→c1 后 c1 为
  0.2228/0.2085/0.2150s，与控制组一致。warmup 用实际 chat template / 固定
  system prompt 前缀，不能只用极短 prompt。
- **同容器 `docker restart` 可复用编译缓存**（c1 实测 152s 到健康）；**跨
  `docker rm` 重建**要同时持久化 `/root/.cache` 和
  `/workspace/static_kernel_compile_outputs`，否则 static 图会重新编译。
  不能只挂 `/root/.cache`。
- TPOT = `(total_s - ttft_s) / (completion_tokens - 1)`；不要用“总耗时”冒充 TPOT。
  static kernel 是唯一实测能稳定降单并发 TPOT 的开关：c1 TPOT
  14.44/8.59/9.13ms → 13.03/7.78/8.29ms（约 −9%），TTFT 基本不变；但全量
  static 冷启动约 25 分钟，必须先预构建/持久化缓存。
- `max-num-seqs=1` 能把 TPOT 再降到 12.94/7.74/8.24ms，但会把并发请求排队，
  **不允许单并发的产品不要用**；maxseq8 支持 1/2/4/8 并发，c1 TPOT −8%～−9%，
  c4/c8 TPOT −2%～−5%，但 c1 TTFT +7.8%（0.2145→0.2313s）。
- 已排除、不要重复投入：`FULL_AND_PIECEWISE` c1 TTFT +26%～31%；
  关闭 `--async-scheduling` TTFT +31%；`cpu_offload=false` 放不下
  PLE 19.07GiB；CPU length sync 生产本来已跳过。截至 2026-12-05 的镜像版本，没有可安全
  cherry-pick 的上游 Qwen4 性能 PR；上游后续可能变化，需重新核对。

## 11. 评测隔离（任何云端 RAG/LLM 服务都适用）

- 缓存命中与 live miss 分开统计：全命中 p50 会掩盖 live 首句的 4–9s；
  至少输出“live 句首词 / PCM 首非零 / >50ms、>100ms 间隔 / supply ratio”。
- 不要与真实会议或其他 benchmark 共用 TTS/render/LLM；实测同一 8002 被并发
  benchmark 占用时，TTS 首包会从约 0.9s 抖到 1.5–4.0s，首声可到 9s。
- 任何“已通过”必须附 `<id>.GATE.md` 和原始证据；环境被占用时报告 blocker，
  不得用推算值或单次最快值补门禁。

## 12. 长会议/知识库批处理与多租户隔离（可复用模式）

- 纪要/知识抽取不要按每一轮发言调用 LLM；按议程项/时间段批量，实测
  84 次 → 2 次调用（42x），忙时 30.7s → 5.2s，质量 F1 0.91（逐条 0.77）。
- 固定 system prompt / schema / 资料前缀放在最前，动态内容放后面，借 prefix
  cache；12k 前缀预热后 TTFT 约 0.270–0.277s。缓存 key 必须包含活动/租户/
  音色等作用域，不能用全局“当前 session”状态回答错租户。
- 多活动/多租户读取要校验 pack/meeting/media 三种 ID：错场只返回不可用快照，
  写操作、问答播报、草稿一律拒绝；校验要放在控制锁内，不能先读全局 runner
  再补校验。

## 13. 已写入 OpenViking

- `viking://user/default/memories/entities/技术结论/鲲语_Qwen4_TTS_实测环境与调优证据_2026-12-05_.md`
- `viking://user/default/memories/entities/项目/鲲语运维硬知识_Profile门禁_TTS音色_缓存与门禁踩坑_2026-12-05_.md`
- `viking://user/default/memories/entities/技术结论/Qwen4_vLLM-Ascend_冷启动_TPOT_与长会议批处理结论_2026-12-05_.md`
- `viking://user/default/memories/events/2026/12/06/鲲语数字人视频生成规范_MiniMax_H3_2026-12-06.md`（2026-12-06，HTTP 200、`synced_ov=true`；本地副本 `deploy/docs/DIGITAL-HUMAN-VIDEO-PROMPT-MINIMAX-H3-20261206.md`）
- 三次写入均 HTTP 200、`synced_ov=true`（2026-12-05）。
