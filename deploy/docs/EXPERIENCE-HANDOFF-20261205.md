# 体验优化合并归档 / 踩坑记录（2026-12-05）

> 归档时间：2026-12-05 03:47 UTC。范围：主页/主持页 UI、设置页、字幕、浏览器采集、外挂采集器、首声/渲染连续性。
> 入口仍是 `AGENTS.md`；未完成项见 `TODO-20261205.md`；性能/ASR 门禁风险见 `HANDOFF-20261205.md`、`GAPS.md`。
> 本文件记录“已经合入什么、怎么验证、哪些坑不能再踩”，不要把静态测试当真实会议验收。

> **2026-12-05 03:50 勘误（外挂采集部分）**：本文第 1 节的下载包 sha256 `cec53d30…` 与第 2 节“服务端 fatal 拒绝后停止重连”已被后续改动取代。当前包为 `8280ee95…`；采集器在会议未开始时改为“等待并自动重连”，并新增 `--autostart`、`oneclick=1`、`autostart=1`、开机自启。外挂采集以 `HANDOFF-20261205-ONECLICK-CAPTURE.md` 和 `PITFALLS.md` P16–P19 为准。

## 1. 当前现网状态

| 项 | 实测值 |
|---|---|
| 8010 `/api/host/status` | HTTP 200；`running=false`；`tts_backend=omnitts`；`error=null`；`source_error=null` |
| 根 `VERSION` / `web/VERSION` | 两者均为 `620b943bae3077838766cba00d7197860caeac7d-audiohotfix-ttshotfix-improvements-prefetch` |
| 8010 `/VERSION` | 与上相同（静态文件修改，未重启服务） |
| 18830 `/health` | `ok=true`；`load_sec=22.82`；`frames=840`；`fps=25`；`api=2`；`caps=[start_frame,audio_offset_ms]` |
| `.env` 渲染连续性 | `REMOTE_RENDER_CONTINUITY=1` |
| 首声预取 | 默认开启；`REMOTE_RENDER_PREFETCH` 可设 0 关闭 |
| 默认关闭 | `HOST_STATE_RESUME`、`BARGEIN_ENABLE`（停顿探针） |
| 下载包 | `kunyu-capture-app-20261204.zip` 33,032 bytes；sha256 `8280ee952650bd1877ddeca8930c992b9d73d6a6a0522941068277d460255566`（03:50 更新） |
| 一键脚本 | `/assets/downloads/kunyu-capture-oneclick.cmd?v=7`，运行时注入当前页面 origin |

## 2. 已合入范围

- 主页 `index.html`：品牌化演播台、待机画面、字幕叠在视频上、断线自动重连、REC 计时、帧看门狗。
- 主持页 `host.html`：浏览器采集先启动采集再 `/start` 再连 WS；`sessionid` 失效自动恢复；字幕 Markdown 显示；`capture=app` 外挂模式；事件包舞台样式。
- 设置页 `manage.html`：4 个分区、3 套主题（明亮专业默认 / 深色演播 / 品牌红极简）、主题本地记忆、监控失败空态、超长 JSON 折叠。
- 字幕/TTS：送 TTS 前清 Markdown，屏幕字幕保留原文；字幕改为画面下方 lower-third，不放在侧栏聊天气泡。
- 采集器 `capture_app/`：无麦克风时仅系统声音回退、`--no-mic`、会议未开始时等待并自动重连（不再“fatal 后停止”）、4001 接管时旧实例退出、`--autostart`/`oneclick=1`/`autostart=1` 无人值守模式、tkinter/Tcl 失败自动转 CLI、Windows CRLF 脚本、一键包 origin 注入。
- 渲染链路：首声预取、渲染连续性、`start_frame`/`audio_offset_ms` 能力协商；风险项默认关闭。
- 静态/单元回归：26 项相关测试通过（页面、设置、主题、采集器回退、拒绝重连）：

```bash
cd /root/kunyu-app
TORCH_DEVICE_BACKEND_AUTOLOAD=0 /root/kunyu-app/venv/bin/python -m unittest \
  tests.test_manage_pages tests.test_settings_features tests.test_manage_theme \
  tests.test_manage_settings_ui tests.test_capture_app_loopback \
  tests.test_capture_app_ws_reject
# Ran 26 tests ... OK
```

全量 `unittest discover` 曾启动，但发现另一会话正在跑 `optimization_gate`，为避免污染其性能数据已主动中止；全量结果不算通过，列入 TODO。

## 3. 下载包一致性（2026-12-05 03:50 更新）

- 后台卡片、测试常量、zip 实际 sha256 三者一致：`8280ee95...255566`。
- zip 内文件与当前源码逐文件一致：
  - `capture_app.py` sha256 `72f1c838d14133aa...`
  - `start.cmd` sha256 `d454c3f9bec4e202...`
  - `README.md` sha256 `f1f52dd45869fa51...`
  - `诊断.cmd` sha256 `8d45fffd701e5438...`
- 最终归档（不改旧补丁）：
  - `/root/kunyu-improvements-20261204/kunyu-capture-app-20261204-FINAL.zip`
  - `/root/kunyu-improvements-20261204/kunyu-capture-oneclick-FINAL.cmd`
  - 清单已追加最终状态：`/root/kunyu-improvements-20261204/MANIFEST.txt`

## 4. 排查过的坑（按现象 → 根因 → 处理）

1. **浏览器点“允许”后 `Could not start audio source`**
   - 根因：页面在 `/start` 之前就建立音频 WS，服务端会话未就绪直接拒绝；以及 `getDisplayMedia` 未勾选共享音频。
   - 处理：严格按“拿流 → `/start` 成功 → 连 WS 推流”；提示必须勾选“分享系统音频”；150 必须走 HTTPS。

2. **主页数字人黑屏，但视频轨已连上**
   - 根因：进入直播态时只移除了 CSS 类，没有清空 `video-empty` 覆盖层。
   - 处理：`markStageLive()` 同时 `setVideoEmpty('')`；刷新/重连后同样清理。

3. **重启后 `sessionid not found; connect the web page first`**
   - 根因：服务重启后页面仍用旧 `sessionid`，且页面没有重新协商。
   - 处理：`/start` 失败识别该错误后重新 `/start` 并重建 PC/WS；主页对 live 掉线增加自动重连和帧看门狗（有帧就不再重连）。

4. **数字人念稿结巴、重复、最后无声**
   - 根因之一：LLM/稿件里的 Markdown `**` 被送进 Qwen3-TTS，相邻音节打结；实测同一句 7.0s 变 9.5s。
   - 处理：`clean_tts_text()` 只清不影响发音的标记再合成；字幕用 `_display_text` 保留原 Markdown 供页面加粗。
   - 另：TTS 单句异常必须捕获，不能让合成线程退出，否则整场永久失声。

5. **字幕难看/位置不对**
   - 根因：字幕渲染在右侧聊天区，金色胶囊样式，和发布会画面不搭。
   - 处理：改为叠在视频画面的 lower-third，白色高对比、底部留 18px；`**` 转 `<strong>`，不是把符号直接显示。

6. **设置页很乱、下载按钮文字看不见**
   - 根因：下载用了 `<a>`，继承了与背景同色的文字；功能项混在长页面里。
   - 处理：改成明确按钮；功能拆为演示工具/运行环境/收音与打断/维护提示；主题三选并 localStorage 记忆；修重复 `</section>` 与 390px 标签换行。

7. **监控接口失败后页面一直显示骨架**
   - 根因：`fetch` 失败分支没有清空容器。
   - 处理：每个容器写“加载失败 + 重试”空态，并清掉 skeleton。

8. **后台被超长 customopt 原始 JSON 撑长**
   - 处理：包进 `<details class="session-json">`，`pre` 最大高度 160，保留换行；不再整页拉长。

9. **笔记本没有麦克风，采集器点开始就报找不到麦克风**
   - 处理：`CaptureConfig.no_mic` + 设备解析回退到仅 loopback；没有麦克风也能采系统声音；CLI `--no-mic`；README 写明“无麦用浏览器电脑声音”是零安装路径。

10. **采集器不停重连**
    - 根因：服务端 fatal 拒绝（JSON `code != 0`）时客户端当成可重试网络错误，无限退避。
    - 处理：解析服务端 JSON，fatal 后置 worker error、通知 UI、停止重试并显示原因/操作说明；有专项测试。

11. **Windows 解压后脚本“没法打开某个文件”**
    - 根因：`.cmd` 被写成 LF，Windows 批处理解析异常；以及机器 Tcl/Tk 损坏导致 GUI 启动失败。
    - 处理：所有 `.cmd` 转 CRLF；tkinter 初始化失败自动降级 CLI，另给 `诊断.cmd` 输出环境信息。

12. **`web/VERSION` 与根 `VERSION` 不一致**
    - 根因：首声预取合入后只改了根 VERSION，`web/VERSION` 漏更新；`test_settings_features` 静态断言抓到。
    - 处理：复制根 VERSION 到 `web/VERSION`；26 项回归转 OK。**以后任何版本号变更必须同时改两处并跑该测试。**

13. **多会话并行改动互相覆盖**
    - 事实：2026-12-05 02:46–03:13 另一会话更新了 `start.cmd`、oneclick（origin 注入、`?v=5`）、zip、部分测试；与本会话改动交错。
    - 处理：只改确实缺失的 `web/VERSION`，保留对方 origin 注入设计；用 mtime + 内容/哈希核对，不整文件回滚。合并前先查 `stat`，不要拿旧补丁覆盖新文件。

14. **全量回归与性能门禁争抢**
    - 现象：全量 unittest 启动后 CPU 占用高；同时另一会话正在跑 `optimization_gate`。
    - 处理：主动终止全量回归，避免污染门禁延迟数据。**有 live meeting 或 optimization_gate 时，不跑重回归/不开第二个页面。**

## 5. 明确未合入/未启用（不是遗漏）

- `07 AEC 诊断探针`：仅调试用途，不随产品上线。
- `REMOTE_RENDER_CONTEXT_MS=200`：需要真机听感确认，暂不启用。
- `HOST_STATE_RESUME`：会议状态持久化默认关闭，避免改变现网恢复行为。
- 停顿探针打断 `BARGEIN_ENABLE=0`：默认关闭；浏览器 AEC 能力有限，真实双讲仍需验收。
- Qwen ASR 仍是可选后端，生产 `HOST_ASR_BACKEND=kuntai`，无自动 fallback 前不要切默认。

## 6. 关键约束

- 150 是生产，单页面闸门：不要开两个标签页。
- 代码改动先回源 Windows/git，再 sync；否则 `sync-150.sh` 会覆盖 150 工作树（含 ASR 修复和本文件）。
- 涉及 `host/`、`avatars/`、TTS/LLM/render/host 配置的改动走 `AGENTS.md` §8 五道门禁，必须留 `GATE.md`。
- 演示/会议进行中不重启 8010/8002/18010/18830，不跑回归。
