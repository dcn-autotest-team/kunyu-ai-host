# 数字人模板库：`01-30-.mp4` 拆分与构建（2026-12-07）

> 本文记录用户提供的 3m13s 模板合集如何拆成 30 个动作片段、归并为 10 个主播场景，并构建 9 个可用的 MuseTalk 形象包。
> 当前生产以 `GET /api/avatar` 中 `renderable=true` 为准；2026-12-07 15:22 UTC 首次从 `wave_stage_man` v4 切到 T16；16:47 用户切到 T19；17:02 切到 T04；2026-12-08 00:33 当前为 **T25 `tpl_warm_illustrated_woman`**（380 帧，插画）。T16/T13 为首选推荐；切换均需无会议窗口。

## 1. 源视频与拆分结果

- 源：`01-30-.mp4`，1280×720，25fps，4825 帧，193.0s，无音轨。
- 内容：烧录标签的模板合集，编号 01–30，每 3 个动作为一组（同一主播/场景），共 10 个主播场景。
- 拆分：按左下角标签文字变化定位边界，得到 30 个片段；除 10 号为 3.0s（75 帧）外，其余均为 3.8s（95 帧）。
- 清洗：用 `delogo` 去掉烧录标签；白棚（19–21）用逐列背景填充；暖光演播室（13–15）和暖色插画（25–27）重新裁成胸像（`crop=930:523:350:0`）后放大，既去掉标签又放大人脸。
- 文件：`data/avatar_src/templates/clips_720p/`（30 个 clean MP4，16:9，25fps，无音轨）。
- 索引：`data/avatar_src/templates/catalog.json`。

## 2. 10 个主播场景

| 模板 | 主播 / 场景 | 风格 | 动作片段 | 1080p 人脸（约） | MuseTalk 包 | 结论 |
|---|---|---|---|---|---|---|
| T01 | 品牌舞台男主持 | 照片级 | 01 待机 / 02 开场挥手 / 03 倾听 | 120×160 | `tpl_stage_man` | 与生产 v4 同场景；v4 原生 1080p/18.2s，保留 v4 |
| T04 | 品牌舞台插画男主持 | 插画 | 04 开场挥手 / 05 讲解 / 06 点头 | 124–131×186–194 | `tpl_stage_man_illustrated` | 插画风格，MuseTalk 可驱动，不是照片级 |
| T07 | 鲲泰蓝鲸吉祥物 | 3D 吉祥物 | 07 开场挥手 / 08 点头 / 09 讲解 | 人脸检测失败 | — | MuseTalk 不可用，仅保留视频模板 |
| T10 | 数据中心女主持 | 照片级 | 10 讲解 / 11 致谢 / 12 倾听 | 143–151×195–210 | `tpl_datacenter_woman` | 讲解片段 3.0s 接缝大；包用 12 倾听 3.8s |
| T13 | 暖光演播室女主持 | 照片级 | 13 待机 / 14 倾听 / 15 致谢 | 219–231×303–325 | `tpl_warm_studio_woman` | **首推**；胸像、人脸大、15.2s 待机循环 |
| T16 | 坐姿会议室男主持 | 照片级 | 16 待机 / 17 点头 / 18 倾听 | 217–230×294–312 | `tpl_meeting_room_man` | **首推**；会议室坐姿、最贴主持场景 |
| T19 | 白棚女主持 | 照片级 | 19 待机 / 20 倾听 / 21 致谢 | 115–122×156–168 | `tpl_white_studio_woman` | 白棚全身，人脸偏小 |
| T22 | 深蓝灯光舞台男主持 | 照片级 | 22 待机 / 23 点头 / 24 倾听 | 141–148×188–203 | `tpl_dark_stage_man` | 舞台质感好，人脸中等 |
| T25 | 暖色插画女主持 | 插画 | 25 待机 / 26 点头 / 27 倾听 | 267–303×319–354 | `tpl_warm_illustrated_woman` | 插画但人脸最大；MuseTalk 口型可用 |
| T28 | LED 演播厅男主持 | 照片级 | 28 待机 / 29 倾听 / 30 致谢 | 119–126×155–170 | `tpl_led_hall_man` | LED 背景，人脸偏小 |

> 说明：T13/T25 已裁成胸像；表中人脸尺寸是构建包后的实测 `coords.pkl` 范围。T04/T10 包分别使用 05 讲解、12 倾听（3.8s）。

## 3. 已构建的 9 个 MuseTalk 包

- 位置：`/root/musetalk-poc/code/data/avatars/tpl_*`；1080p；`full_imgs` 已转 JPG（渲染服务只加载 `*.jpg`）。
- 7 个待机场景使用 15.2s（380 帧）循环；T04/T10 使用 3.8s（95 帧）。
- 每个包都有 `coords.pkl`、`mask_coords.pkl`、`latents.pt`、`mask/`、`thumbnail.jpg`、`avatar_info.json`。

| 包 | 帧数 | 时长 | 人脸 w | 人脸 h | 循环接缝* | 备注 |
|---|---:|---:|---|---|---|---|
| `tpl_meeting_room_man` | 380 | 15.2s | 217–230 | 294–312 | 3.27 | 首推；接缝绝对差最小 |
| `tpl_warm_studio_woman` | 380 | 15.2s | 219–231 | 303–325 | 3.60 | 首推；演播室质感 |
| `tpl_warm_illustrated_woman` | 380 | 15.2s | 267–303 | 319–354 | 2.62 | 插画；口型实测可用 |
| `tpl_stage_man` | 380 | 15.2s | 120–122 | 160–163 | 3.49 | 与 v4 同场景；人脸偏小 |
| `tpl_datacenter_woman` | 95 | 3.8s | 143–151 | 195–210 | 3.72 | 3.8s 循环，接缝比为 15×，建议只做短答/动作 |
| `tpl_white_studio_woman` | 380 | 15.2s | 115–122 | 156–168 | 4.00 | 全身，人脸偏小 |
| `tpl_dark_stage_man` | 380 | 15.2s | 141–148 | 188–203 | 5.46 | 舞台灯光，接缝稍大 |
| `tpl_led_hall_man` | 380 | 15.2s | 119–126 | 155–170 | 5.05 | LED 背景，人脸偏小 |
| `tpl_stage_man_illustrated` | 95 | 3.8s | 124–131 | 186–194 | 5.67 | 插画；3.8s 循环 |

*循环接缝：末帧→首帧在脸部区域的平均灰度差（越低越好）。绝对差 3–5 属于轻微姿态差；3.8s 包的接缝比看起来高，是因为相邻帧变化太小，不代表必然可见，但循环频率高。

## 4. 渲染实测（隔离 18940 / NPU7）

- T16：380 帧加载 11.2s；2.64s 音频渲染 2.98s，输出 66 帧 1920×1080。
- T13：380 帧加载 9.5s；2.64s 音频渲染 2.97s，输出 66 帧 1920×1080。
- T25：380 帧加载 8.2s；2.64s 音频渲染 2.25s，输出 66 帧 1920×1080。
- 目视：T16/T13 面部细节、口型、眨眼明显优于 v4（v4 人脸约 120×160，T16/T13 约 220×300）；T25 插画口型可用。T10 的讲解/倾听在小脸上仍有 MuseTalk 常见的嘴部形变，不建议作为主默认。
- 隔离实例已停止，未改生产 18830。

## 5. 页面与预览

- 模板库页面：`https://192.168.41.150:8010/templates.html`（10 张卡片，含预览视频/海报，可直接「使用此模板」切换；切换接口 `POST /api/avatar/activate`）。
- 预览素材：`web/assets/templates/t01..t28.mp4/.jpg`（640×360，约 550KB 总计）。
- 总览图：`deploy/docs/template-overview-20261207.jpg`。

## 6. 切换约束与建议

1. **18830 一次只加载一个形象**；本页/本库不会自动切换生产。
2. 选定模板后，需在**无会议窗口**：
   - 备份当前 `wave_stage_man` 包；
   - 把目标包复制/链接到 `data/avatars` 对应路径；
   - 更新 `MUSETALK_AVATAR_ID` drop-in、`config.yaml` 的 `avatar_id`、`kunyu-app.service` 的 `--avatar_id`；
   - 重启 `musetalk-render` + `kunyu-app`；
   - 验证 `/health` 的 `frames`、`/api/host/status`、`host.html`。
3. 回滚：旧包在 `/root/kunyu-backups/avatar-wave-v3-20261207-062136/`、`/root/kunyu-backups/avatar-wave-v4-20261207-150025/`（当前生产 v4 的快照）等；按 `deploy/docs/AVATAR-WAVE-DEPLOY-20261206.md` 的路径恢复。
4. 已执行：**T16 坐姿会议室** 于 2026-12-07 15:22 UTC 切为生产；**T13 暖光演播室** 保留为备选首推；T01/v4 保留作品牌舞台回滚；T07 只做视频开场，不进 MuseTalk；T04/T25 仅在接受插画风格时使用。

## 6.1 生产切换记录（2026-12-07 15:22 UTC）

- 15:22 首次切换到 T16；16:47 用户切到 T19；17:02 用户最后切到 T04，说明自助切换链路已实际使用。以下为首次 T16 切换记录。
- 备份：`/root/kunyu-backups/avatar-switch-tpl16-20261207-152224/`（config.yaml、kunyu-app.service、avatar.conf、ROLLBACK.md）。
- 当前生产包快照：`/root/kunyu-backups/avatar-wave-v4-20261207-150025/wave_stage_man`。
- 变更：
  - `data/avatars/tpl_meeting_room_man` -> `/root/musetalk-poc/code/data/avatars/tpl_meeting_room_man`
  - `config.yaml`: `avatar_id: tpl_meeting_room_man`
  - `kunyu-app.service`: `--avatar_id tpl_meeting_room_man`
  - `musetalk-render.service.d/avatar.conf`: `MUSETALK_AVATAR_ID=tpl_meeting_room_man`
- 重启与验证：
  - `GET :18830/health` -> `avatar_id=tpl_meeting_room_man, frames=380, load_sec=8.95`
  - `/api/avatar` -> 只有 `tpl_meeting_room_man` `renderable=true`
  - `host.html` -> 1920×1080 / 25fps 实时画面，“画面已打开”
  - “仅播放（不听会）”实测：`aiState=speaking`，页面显示“鲲语正在说话”，字幕正常；TTS 与 render 均无错误
  - 测试会议已 stop，`running=false`
- 演示片段：`web/assets/templates/t16_live_demo.mp4`（全页面 5s）、`t16_live_demo_face.mp4`（画面区 5s，无音轨）
- 回滚：见 `/root/kunyu-backups/avatar-switch-tpl16-20261207-152224/ROLLBACK.md`，恢复 `wave_stage_man` v4 后 `/health` 应为 `frames=456`。

## 6.2 网页自助切换（2026-12-07）

- 页面：`https://192.168.41.150:8010/templates.html`
- 每张可上播的卡片有「使用此模板」；当前生产卡片显示绿色「当前生产」徽标和「当前使用」。
- 点击后前端调用 `POST /api/avatar/activate`（JSON `{"avatar_id": "tpl_..."}`），后端：
  1. 检查 `runner.status()`：`running=true` 或 brain state 不是 `idle/closed` 时返回 **409**，会议中绝不重启渲染；
  2. 备份 `config.yaml`、`kunyu-app.service`、`musetalk-render.service.d/avatar.conf` 到 `/root/kunyu-backups/avatar-switch-<ts>/`；
  3. 写入新 `avatar_id` / `MUSETALK_AVATAR_ID`，调用 render 的 `POST :18830/avatar` **热切换**（模型常驻，只换 latents/coords/frames/masks；LRU 缓存最近 3 个包）；
  4. 校验 `:18830/health` 的 `avatar_id` 与期望帧数（如 380）；热切换失败才回退 `systemctl restart musetalk-render`；
  5. 失败自动恢复旧配置并重启旧形象；成功后关闭空闲 WebRTC 会话、更新运行中的 `opt.avatar_id`，不重启 8010。
  6. 成功后立刻给已连接的舞台页下发 `avatar_reconnect`（Show Control WS 命令，不占编导租约、不改节目状态），舞台 700ms 后重建 WebRTC 会话，新形象在 1–3 秒内自动上屏；不需要再切标签页触发看门狗。编导台同时摘掉旧回传帧并显示「形象切换中」，收到新会话的新帧后自动恢复。
- 热切换实测：`POST /api/avatar/activate` 总耗时 **0.34–0.46 秒**（含 1.5s 上限的舞台重连 ack 等待；舞台离线时立即返回），`load_sec=0.0–0.09`（缓存命中）或 0.28–3.65s（首次冷加载 380 帧）；页面从点按钮到跳转 host 约 3 秒（含页面加载/跳转）。
- 只有首次 `musetalk-render` 启动要 8–9 秒加载模型；之后切形象不重启进程。
- 切换会关闭当前已打开的 WebRTC 画面（会议中会先被 409 拒绝）；成功后页面自动跳转 `host.html`，重新点「打开画面」即可。
- 会议门禁实测：playback-only 进行中调用 activate 返回 409 `会议进行中（state=discussing）`；会议结束后可切。
- 管理页 `/manage.html#avatars` 中，未加载的模板卡片按钮改为「模板库选择」，跳转本页，避免误以为可以热切。

## 6.3 主页/舞台页选择（2026-12-07）

- `index.html` 的「形象」下拉现在列出：当前生产 + 9 个 `tpl_*` + `wave_stage_man`（v4）；`renderable=false` 的模板标「切换约 18 秒」。
- 选择模板后点「开始连接」，前端先调用 `POST /api/avatar/activate` 完成切换，再建立 WebRTC；不会再把选中的 A 悄悄回退成默认。
- 未连接节目时不再自动进大屏：`show-agent.js` 读取 ShowState 的 `display.bigscreen`，但只有页面已连接/连接中/有可恢复会话才自动进入；否则先显示形象下拉和开始连接，避免空大屏盖住控件。
- 连接成功后仍按 ShowState 自动进大屏；按 Esc /「退出大屏」可回到控制页。
- 实测：T13 → 选 T16 → 开始连接，约 3s 完成切换+连接，实际画面为 T16；反向 T16 → T13 同样生效。
- 浏览器可能缓存旧 `index.html` / `show-agent.js`；升级后需要 `Ctrl+F5` 或带 `?v=20261207b` 强制刷新。

## 7. 已知限制

- 源视频是 720p；1080p 包是 Lanczos 放大，不是原生 1080p。T13/T25 胸像裁切后实际人脸更大，观感反而更好。
- 7 个待机包的 15.2s 是 4 个 3.8s 周期（源视频如此），动作会重复；但比 3.8s 循环更不容易看出接缝。
- T10 的 10 讲解片段 3.0s、接缝大，未作为包；包用 12 倾听。
- 吉祥物（T07）需要 Live2D/Spine/Rive 或 3D viseme，不是人脸模型；详见 `AVATAR-REALISM-20261206.md` §4.1。
- 受管代码/页面变更尚未回源 Windows/git；`web/templates.html` 与 `web/assets/templates/` 是新增文件，下次 `sync-150.sh` 前需提交，否则会被 150 工作树覆盖。
