> **2026-12-07 更新**：生产已从 `wave_stage_man` v4 切到模板库（15:22 T16，16:47 用户切 T19）；当前以 `/api/avatar` 的 `renderable=true` 为准。本文保留为 wave 系列的部署/回滚历史，回滚到 v4 的路径仍有效。见 `DIGITAL-HUMAN-TEMPLATES-20261207.md` §6.1/§6.2。

# Production avatar switch — wave_stage_man（2026-12-06）

> 记录生产默认形象从 `a36` 切到 `wave_stage_man` 的实际变更、验证和回滚。
> 本次是用户直接要求的生产切换；§8 五道性能门禁**未完整重跑**，见文末缺口。

## 1. 变更

- 新形象包：`/root/musetalk-poc/code/data/avatars/wave_stage_man`
  - **v4 生产版：456 帧、1920×1080、18.2 秒照片级动作循环**
  - 来自用户提供的 `01-host_actions_photo.mp4` 全片；25fps、闭嘴、动作自然
  - 全身舞台构图，左右「神州数码 / KUNTAI 神州鲲泰」logo 完整
  - 脸检测 bbox 约 **117–124 × 124–162 px**；源是照片级，实际观感清楚
  - 源帧：`/root/kunyu-app/data/avatar_src/wave_stage_man_v4_idle_frames`
  - 旧版备份：
    - v3 照片级全身 1080p：`/root/kunyu-backups/avatar-wave-v3-20261207-062136/wave_stage_man`
    - v2 插画 1080p：`/root/kunyu-backups/avatar-wave-v2-20261206-102407/wave_stage_man`
    - 123 帧无缝往返包：`/root/kunyu-backups/avatar-wave-boomerang2-20261206-064250/wave_stage_man`
    - 21 帧自然包：`/root/kunyu-backups/avatar-wave-neutral21-20261206-023801/wave_stage_man`
    - 原挥手包：`/root/kunyu-backups/avatar-wave-package-20261206-015801/wave_stage_man`
  - 真实感上限/后续素材规格见 `deploy/docs/AVATAR-REALISM-20261206.md`
- render 18830（NPU6）：
  - `musetalk_api.py` 新增 `MUSETALK_AVATAR_ID`（默认 `a36`），不再硬编码形象路径
  - `/health` 新增 `avatar_id`
  - drop-in：`/etc/systemd/system/musetalk-render.service.d/avatar.conf`
    `Environment=MUSETALK_AVATAR_ID=wave_stage_man`
- app 8010：
  - `config.yaml`: `avatar_id: wave_stage_man`
  - `kunyu-app.service` ExecStart: `--avatar_id wave_stage_man`
  - `/root/kunyu-app/data/avatars/wave_stage_man` -> render 包软链
- 错配防护：
  - `app.py`：`remote_m150` 下显式选非默认 avatar 时回退当前默认
  - `server/avatar_routes.py`：`/api/avatar` 返回 `renderable`，远程单形象只标默认可渲染
  - `web/index.html`：形象下拉跳过 `renderable=false`
- 备份：`/root/kunyu-backups/avatar-wave-20261206-014325/`（含 ROLLBACK.md）

## 2. 验证（2026-12-06 01:45–01:48 UTC）

```text
18830 /health -> {"avatar_id":"wave_stage_man","frames":456,"load_sec":10.65,...}
8010 /api/host/status -> running=false, tts_error=null, render_error=null
8010 /api/avatar -> wave_stage_man renderable=true, a36 renderable=false
```

- 目标测试 14 个通过（`test_index_voice_select`、`test_index_client_experience`、`test_avatar_admin_api`）。
- 生产无头浏览器：
  - `host.html` 打开画面：1280×698，新男主持；无异常横幅。
  - `index.html`：Chat LLM 问“数字人适合哪些会议场景”，画面始终 wave_stage_man，
    18830 收到 `/render`，未切 a36；无 JS 控制台错误。
  - 自然待机版：3.2s 口播的关键帧手均保持放下；生产页面实测
    “各位好，我是鲲语…”期间不再抬手，只保留轻微身体/头部变化。
  - 接缝量化：21 帧版末帧→首帧人脸差异是相邻帧中位数的 17.3×（每 0.84s 跳一次）；
    123 帧往返版首尾同帧，接缝差异 0，循环约 4.92s。
  - v2：用户提供的 1080p 待机素材，脸约 180×240，286 帧/11.4s；
    3.2s 音频渲染 2.35s；隔离 app 8023 实测 1920×1080、25fps 正常，
    Chat LLM 问答链路无错误。
  - v3：照片级全身舞台 1080p，286 帧/11.4s；左右 logo 完整；
    隔离 app 8024 与生产 host.html 均实测 1920×1080/25fps、画面正常。
  - v4（当前生产）：照片级全身动作视频 1080p，456 帧/18.2s；
    含自然动作/挥手，左右 logo 完整；生产 host.html 实测 1920×1080/25fps 正常。
- 隔离测试实例 8021/18931 已停止，卡 7 已释放。

## 3. 已知缺口

- 未跑 §8 五道门禁（dry-run/unit/components/E2E-A/E2E-B）；只跑了上述定向测试和生产冒烟。
  原因是用户要求先同步生产，且现场环境不适合完整组件/E2E 独占测量。
- `meeting_host/cache/clips/a36` 仍是旧 a36 缓存；wave 默认下固定缓存无命中，会走实时渲染。
  后续应决定是否按 wave + 默认音色重建 cache，并补跑门禁。
- 本次直接改了 150 工作树的 3 个受管文件；尚未回源 Windows/git。
  下次 `sync-150.sh` 若不包含这些改动，会覆盖 `app.py`/`server/avatar_routes.py`/`web/index.html`。
