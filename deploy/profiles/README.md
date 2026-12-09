# 主持 Profile 切换（stable / c2w）

两套一键切换模板，避免临时出问题时手忙脚乱。只改 `config.yaml` / `.env` 中 profile 涉及的键；不动缓存、证书、数据和其他密钥。

## 两套 Profile

| profile | TTS | prebuffer | 渲染分片 | audio-first | continuity | 用途 |
|---|---|---|---:|---|---|---|
| `stable` | 8002 Qwen3-TTS + `zh_meet_m01` | 1.92 | 1.28 / 1.6 / 1.2 | **on** | **on** | 150 现网播放性能版（m01 + wave_stage_man v2，固定缓存 9 条） |
| `c2w` | 18817 code2wav hybrid 25:15 | 0.5 | 1.92 / 2.0 | on | off | 性能候选（可能口型滞后） |

`c2w` 需要 `kunyu-tts-c2w.service` 在卡 3 上运行；`stable` 切回后会自动停掉该服务，释放卡 3。

## 常用命令

```bash
# 看当前实际值 / 两套 profile 定义
scripts/switch-profile.sh --check
scripts/switch-profile.sh --status

# 首次切换前先把现场配置存成 current（精确回滚用）
scripts/switch-profile.sh --capture-current

# 只预览 diff，不写文件
scripts/switch-profile.sh --dry-run c2w
scripts/switch-profile.sh --dry-run stable

# 真正切换（会重启 8010；c2w 会先等 TTS 预热完成）
scripts/switch-profile.sh c2w
scripts/switch-profile.sh stable

# 只改文件，不重启（用于人工检查）
scripts/switch-profile.sh c2w --no-restart

# 回滚到某次切换前
scripts/switch-profile.sh --rollback /root/kunyu-backups/profile-switch/<时间戳>
```

切换前自动备份 `config.yaml`、`.env`、`.active_profile` 到
`/root/kunyu-backups/profile-switch/<时间戳>/`。重启后 `/api/host/status` 不健康会自动恢复备份并再次重启。

## c2w 服务安装

```bash
# 只安装 unit，不启动（推荐先这样）
sudo scripts/install-tts-c2w.sh

# 安装并启动（卡 3 预热约 3-5 分钟；会写 /tmp/kunyu-tts-c2w-ready）
sudo scripts/install-tts-c2w.sh --start

# 开机自启 = 长期占卡 3，慎用
sudo scripts/install-tts-c2w.sh --enable

# 卸载
sudo scripts/install-tts-c2w.sh --uninstall
```

`scripts/tts-c2w-run.sh` 会做卡 3 空闲检查、端口检查、health、voice seed、4 条 warmup；失败由 systemd 重启，`StartLimitBurst=3` 防止无限循环。

## 会议中硬禁用

- 后端 `POST /api/admin/profiles/switch`：真实切换前检查 `runner.status()`；会议 `discussing/closing` 或 `running=true` 时返回 **409**，不会启动任务。
- 设置页每 **3 秒** 同时拉 `/api/admin/profiles` 和 `/api/host/status`；会议中切换按钮变灰、显示“会议中禁止切换”，只保留只读预览。查询不到会议状态时按“无法确认”禁用（fail-closed），不会放行。
- CLI `switch-profile.sh` 真实切换/回滚前也检查 `/api/host/status`，会议中直接退出；`--force` 只给人工确认无会议后的维护场景，网页不会使用。
- c2w 预热可能几分钟：预热完成后、写配置前、写配置后重启前各再检查一次；一旦进入会议，脚本停止预热服务并还原备份，不会带着新配置重启。

## 已验证

- `switch-profile.sh --dry-run stable/c2w`：diff 只改目标键，保留 CRLF/注释。
- 临时 root 跑 `--no-restart c2w` / `stable` / `--rollback`：配置正确写入并还原。
- `install-tts-c2w.sh` 安装 unit（disabled/inactive，不占卡 3）。
- `systemctl start kunyu-tts-c2w`：171s ready，health 200，voice seed 成功；
  `systemctl stop`：容器删除、18817 释放、卡 3 `No process in device`。
- 正式 unit 入口 `KT_TRACE=0 + KT_STREAM=1`：40/40 请求，gap p50 1.12s / p90 1.14s，TTFB 0.772s。
- 会议门禁（临时 root/fake status/systemctl，不碰 8010）：初始 busy / 写前 busy / 写后 busy 均不改配置；写后 busy 会还原并删除 `.active_profile`；c2w 预热后 busy 会 stop 预热服务。坏 JSON/无 `running` 按“无法确认”拒绝。
- UI（Playwright + 假接口）：idle 可切；busy/unknown/API unknown 两种来源都禁用；会议开始后 3 秒内按钮自动变灰；无 JS 报错。

## 注意

- 8010 已于 2026-12-05 12:25 重启并加载后端 409 检查；设置页与 `switch-profile.sh` 的会议闸门同时生效。
- c2w/18817 已注册 `zh_meet_f03`（AISHELL-4 会议实录女声 03），持久 speaker 文件在 `/root/tts_c2w/home-prod/.cache/vllm-omni/speakers/`。
- 2026-12-05 13:39 稳定 profile 默认音色曾改为 `REF_FILE: zh_meet_f03`；2026-12-06 已切到 `zh_meet_m01`。旧默认 `zh_female_ref1` 已于 2026-12-09 删除（12-05 20:22 曾被重新注册；删除前备份 `/root/kunyu-backups/tts-voices-20261209/`）。配置备份：`/root/kunyu-backups/config-voice-change-20261205-133630/`、`/root/kunyu-backups/config-20261206-m02-to-m01.yaml`。
- 2026-12-05 13:45 `zh_meet_m03`（会议实录男声 03 · 浑厚）已从 8002 删除；现有会议实录女声 f01–f04、男声 m01/m02/m04 保留。重跑 8 音色 seed 会把它加回来。
- 2026-12-05 14:45 新增 8 个用户参考音色到 8002：`zh_f5_basic`、`zh_spark_dehua/lijing/luyu/mayun/nezha/yanglan/yuchengdong`；原始/裁剪音频和 manifest 在 `/root/kunyu-app/data/voice-seeds/user-spark-20261205/`；现默认 m01。
- 2026-12-06 按用户要求连续退役 `zh_meet_f03`（女声 03）、`zh_meet_f04`（女声 04）、`zh_meet_m02`（男声 02，原现网默认）、`zh_meet_m04`（男声 04）、`zh_test_low`（种子低音 · 对照用）；现网 `REF_FILE` 已切到 `zh_meet_m01`（男声 01 · 清朗，实测 1.19x）。参考音与元数据仍保留在 `data/voice-seeds/aishell/refs/` 与 `data/voice-seeds/legacy/`；`seed_voices_8002.py` / `seed_aishell_voices.py` 已把 f03/f04/m02/m04 列入 RETIRED，`seed_voices_8002.py` 另外列入 `zh_test_low`，重灌不会自动加回。配置备份：`/root/kunyu-backups/config-20261206-m02-to-m01.yaml`。**注意** `tests/baseline/20261205_qwen4_f03/tts.json` 仍以 f03 为参考音，跑 §8 门禁前需用 `seed_voices_8002.py --include-retired` 临时重灌 f03、跑完再 DELETE。
- 2026-12-06 音色展示名改为中文人格名（voice ID 不变）：`zh_fleurs_f01` 林清雅（清亮女声）、`zh_fleurs_f02` 沈温言（温润女声）、`zh_fleurs_m01` 陆明澈（清朗男声）、`zh_fleurs_m02` 陈沉舟（沉稳男声）、`zh_meet_f01` 苏清和（清亮女声）、`zh_meet_f02` 顾晴（明快女声）、`zh_meet_m01` 周明远（清朗男声，默认）。展示名来自 8002 的 `speaker_description`，`data/voice-seeds/` 与两个 seed 脚本已同步。
- 2026-12-06 克隆音色统一标注「内部测试·禁商用」：管理工作台 TTS 页常驻“内部测试音色使用限制”提示，克隆行加红色标签和“仅限内部测试，不可对外商业使用”，克隆创建页与“用于主持”确认也提示；主持页 / 开画面音色下拉对克隆音色加后缀和 tooltip。精选 / 会议音色不受影响。
- 2026-12-09 音色库收口为 16 个（15 现行种子 + `yanwh`）：`yanwh` 参考音已从 speaker embedding 还原到 `data/voice-seeds/user-clones/`，容器重建可自动恢复；`zh_female_ref1` 已删除。固定话术缓存按 avatar×voice，当前节目音色 `zh_fleurs_f02` 为 0 条，换音色前看 `deploy/docs/VOICE-CACHE-MATRIX-20261209.md`；`deploy.sh verify` 增加 `voice_library` 审计，`POST /api/programme` 拒绝未知音色。
- `stable` 精确对应当前 150 现网播放性能态：**m01 + wave_stage_man v2 + audio-first on / continuity on / 1.28-1.6-1.2s / prebuffer 1.92**；固定缓存 m01 9 条必须与该 profile 音色一致。
- `c2w` 为了首声也会打开 audio-first；切换前要接受口型滞后风险，且 c2w 用 f03/18817，与 stable 的 m01 缓存不通用。
- 如果线上当前是其他状态，先 `--capture-current`，需要精确回滚时用 `--rollback`。
- `c2w` 目前是**性能候选**：60 分钟组件长稳和 166s E2E 已过，但真实 60 分钟会议 + 多人抢话 + 五道门禁尚未完成。切换脚本可以做，但不等于验收通过。
- 切换会重启 8010；会议进行中不要执行。
- 卡 3 可能被其他压测占用；`tts-c2w-run.sh` 检测到 `proc-mem >= 1000MB` 会拒绝启动，切换脚本会中止，不会改 app 配置。
