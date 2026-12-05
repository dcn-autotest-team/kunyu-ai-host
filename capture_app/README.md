# 鲲语外挂音频采集器（Windows 麦克风 + 系统回放）

这是一个独立的小程序，用于在 Windows 演示机上把「会场麦克风」和「会议软件正在播放的系统声音」
一起采集下来，在本机做回声消除（AEC）和语音活动检测（VAD），再通过现有的
`/api/host/audio` WebSocket 推 16 kHz 单声道 PCM16、100 ms 一帧给服务端。

页面使用方式：打开 `https://<服务器>:8010/host.html?capture=app`。该页面只负责数字人画面和会议
控制，不会请求浏览器麦克风，也不会请求屏幕共享，不会自己建立音频 WebSocket；音频完全由本程序负责。

> 设计边界：本程序不安装虚拟声卡驱动，不修改系统声音设置，不修改任何服务端配置。默认页面和默认
> `capture=server` 行为完全不变；`?capture=app` 和 `capture='app'` 都是显式开关。

## 1. 组成

```
capture_app/
  capture_app.py   设备枚举/采集/重采样/100ms 分帧/WS 客户端/tkinter UI/CLI
  aec.py           纯 numpy NLMS 回声消除 + 延迟估计 + 双讲保护 + 能量/过零率 VAD
  start.cmd        Windows 一键：创建/复用 .venv、安装 numpy soundcard websockets、启动 UI
  README.md        本文件（现场使用、验证清单、风险与回滚）
```

信号流：

```
默认麦克风 ─┐
            ├─ 48 kHz 采集 → 重采样 16k mono → 100ms 帧 → AEC（参考=loopback）→ VAD → PCM16
默认扬声器 ─┘                                                 │
   WASAPI loopback（会议软件/主持人 TTS 的回放）              └─ wss /api/host/audio?source=app
```

- 分帧固定为 1600 样本（100 ms，3200 字节），与服务端 `ClientAudioSource` 的重切帧逻辑一致。
- AEC 的参考信号是扬声器 loopback，误差信号是麦克风；NLMS 自适应滤波器长度默认 64 ms。
- 延迟估计使用 FFT 互相关（0–300 ms），自动对齐 loopback 与麦克风的采样延迟。
- 双讲保护：滤波器收敛后，若麦克风残余能量显著高于预测回声，则冻结该帧的自适应更新，
  避免把近端说话人当成回声学掉；AEC 输出保留近端语音。
- VAD：能量阈值（dBFS）+ 过零率上限；默认 `-35 dBFS / 0.45`，可在 UI 或 CLI 调整。
- 默认不按 VAD 截断音频（`--vad-gate` 才在静音时送 0），避免切掉语音起始；ASR 端仍按原逻辑处理。

## 2. Windows 现场使用

### 2.1 前置条件

- Windows 10/11，Python 3.9+（安装时勾选 `Add Python to PATH`）。
- 会议软件和人声都通过同一个**当前默认扬声器**播放；若会议软件输出到了别的设备，请在本程序里
  选择那个设备对应的 loopback。
- Windows 设置 → 隐私和安全性 → 麦克风 → 允许桌面应用访问麦克风。
- 不需要管理员权限；不需要安装 VB-Cable/虚拟声卡；不需要修改采样率/独占模式。
  如果会议软件占用了「独占模式」，请先在会议软件/声音控制面板里关闭独占。

### 2.2 一键启动（推荐）

1. 设置页点「一键下载并启动」，或解压 zip 后双击 `start-demo.cmd`。
2. 首次会创建 `.venv` 并执行 `pip install numpy soundcard websockets`；之后复用，不会重复安装。
3. 脚本自动打开 `https://<服务器>:8010/host.html?capture=app&oneclick=1&autostart=1` 并自动开始采集：
   - 默认用独立的 Edge/Chrome 演示配置（允许自动播放），页面会自动打开画面并**自动开始会议**，
     通常现场不需要任何点击；
   - 没有 Edge/Chrome 时退回默认浏览器；若声音被浏览器拦下，点一次「开启声音」即可；
   - 会议没开始时，采集器显示「等待会议开始（自动连接）」，会议一开始就自动接上，
     不需要严格按先后顺序操作。
4. 需要手动改设备/阈值时，双击 `start.cmd`（不带自动启动）再设置：
   - **服务器地址**：`https://192.168.41.150:8010`（或 `wss://.../api/host/audio`）。
   - **容忍自签名证书**：演示机访问 150 的自签证书时勾选；生产有正式证书时不要勾。
   - **麦克风**：默认麦克风，或选择会场实际使用的麦克风。
   - **系统回放（loopback）**：默认扬声器；会议软件输出到其他设备时选择对应设备。
   - **启用 AEC 回声消除**：默认勾选；只想采集麦克风时可取消（或命令行 `--no-aec`）。
   - **VAD 能量阈值**：默认 -35 dBFS；环境嘈杂可调到 -30，安静环境可调到 -45。
5. 手动方式点「开始采集」后，状态栏应依次显示「连接中」→「已连接」，电平条随声音跳动，
   `已送 N 帧` 每秒增加约 10。

### 2.3 与页面配合

1. 一键方式会自动打开页面；手动方式打开 `https://<服务器>:8010/host.html?capture=app`，点「打开画面」。
2. 一键方式会自动点「开始听会」；手动方式点「开始听会」。此时页面不会请求麦克风/共享；
   服务端以 `capture='app'` 建立会议并等待外挂接入。若自动开始时浏览器拦了声音，
   点一次「开启声音」即可。
3. 一键方式采集器已自动开始；手动 `start.cmd` 才需要点「开始采集」。页面出现
   「外挂采集：已连接 · 已收 N 帧 · 正在听会」。
4. 会议中若要临时中断采集，点本程序「停止」；页面显示「外挂采集未连接」，不会出现「恢复听会」
   按钮，重新点「开始采集」即可（服务端单会话保留，WS 断开时 `running` 自动复位）。
5. 结束会议仍在页面点「结束并出纪要」，流程与默认页面一致。

### 2.4 命令行 / 无界面（便于现场排查）

```bat
.venv\Scripts\python.exe capture_app.py --list-devices
.venv\Scripts\python.exe capture_app.py --no-ui ^
    --server https://192.168.41.150:8010 --insecure
.venv\Scripts\python.exe capture_app.py --no-ui --no-aec --mic "Microphone"
```

常用参数：

| 参数 | 含义 |
|---|---|
| `--server` | `https://host:8010`、`wss://host:8010` 或完整 `/api/host/audio` URL |
| `--mic` / `--loopback` | 设备名称或 id 的片段；缺省用系统默认 |
| `--no-aec` | 关闭 AEC，只采集麦克风（不需要 loopback） |
| `--vad-threshold-db` / `--vad-zcr-max` | VAD 能量阈值 / 过零率上限 |
| `--vad-gate` | 静音时送 0（默认不截断） |
| `--insecure` / `--tls-insecure` | 容忍自签名证书（仅演示/内网） |
| `--autostart` | 窗口打开后自动开始采集；会议未开始时等待并自动重连 |
| `--ca-file` | 自定义 CA 证书 |
| `--capture-rate` | 设备采集率，默认 48000，内部重采样到 16000 |
| `--filter-ms`, `--mu` | NLMS 滤波器长度/步长 |
| `--backoff-base`, `--backoff-max` | 断线指数退避（默认 1s 起、30s 封顶） |
| `--status-interval` | 命令行状态行间隔 |
| `--list-devices` | 打印 JSON 设备列表后退出 |
| `--no-ui` | 不打开 tkinter，使用状态行 |

环境变量（CLI 未给参数时使用）：`KUNYU_CAPTURE_SERVER`、`KUNYU_CAPTURE_MIC`、
`KUNYU_CAPTURE_LOOPBACK`、`KUNYU_CAPTURE_AEC`（0/1）、`KUNYU_CAPTURE_VAD_DB`、
`KUNYU_CAPTURE_ZCR_MAX`、`KUNYU_CAPTURE_VAD_GATE`、`KUNYU_CAPTURE_INSECURE`、
`KUNYU_CAPTURE_CA_FILE`、`KUNYU_CAPTURE_RATE`。

状态行示例：

```
[capture] state=connected frames=812 sent=812 rms=-27.4dB vad=on erle=17.8dB delay=42ms reconnects=0
```

- `frames`：本地生成的 100 ms 帧数；`sent`：成功发到 WS 的帧数（断线时队列丢弃最旧帧，
  两个数字会暂时有差距）。
- `vad=on/off`：最近一帧是否检出语音；`erle`：AEC 回声抑制量（越大越好）。
- `delay`：估计的 loopback→麦克风延迟；`reconnects`：断线重连次数。

### 2.5 无人值守 / 开机自启（可选）

适合专用演示机，登录 Windows 后全自动开始，不需要现场点击：

1. 把整个文件夹放到**固定目录**（例如 `C:\kunyu-capture`），不要留在临时下载目录。
2. 先双击 `start-demo.cmd` 手动跑通一次（确认依赖已装、画面和会议能起来）。
3. 双击 `安装开机自启.cmd`：会在“启动”文件夹和桌面创建「鲲语会议演示」快捷方式。
4. 下次登录该 Windows 用户后自动：打开演示浏览器 → 打开画面 → 开始会议 → 采集器自动连接。
5. 取消：删除“启动”文件夹和桌面上的「鲲语会议演示」快捷方式（Win+R 输入 `shell:startup` 可打开启动文件夹）。

注意：需要该用户已登录，若要“上电即开会”还需配置 Windows 自动登录；会议会在启动时自动开始，
因此只建议在专用演示机上启用。取消开机自启后，仍可双击桌面快捷方式手动启动。

## 3. 预期指标（Windows 真机）

| 指标 | 预期 | 说明 |
|---|---|---|
| 帧率 | ~10 帧/秒 | 每帧 1600 样本/3200 字节；`sent` 每秒 +10 |
| 启动连接 | < 3 s | TLS 握手 + WS 接入；自签证书勾选 `--insecure` |
| AEC ERLE | 10–25 dB（收敛 2–5 s 后） | 取决于扬声器音量、延迟、房间回声；`--no-aec` 为 0 |
| 延迟估计 | 0–300 ms | 超过 300 ms（部分蓝牙/虚拟设备）会估计失败，建议改用有线扬声器 |
| 双讲 | 近端语音保留 | 状态里 `double_talk_frames` 增加，但不应把近端说没 |
| VAD | 说话 on / 静音 off | 白噪声因过零率高通常被判静音 |
| CPU | 单核 < 10–20% | 纯 numpy NLMS，3 帧/秒 × 1024 taps |
| 断线 | 指数退避自动重连 | 1→2→4…30 s，重连后 `reconnects` 增加，页面自动恢复 `running` |

## 4. Windows 真机验证清单

以下项目**只能在 Windows 真机验证**（本机 Linux 开发环境没有 WASAPI，无法验证）：

1. **设备枚举**：`--list-devices` 能看到麦克风和至少一个 `isloopback=true` 的扬声器；
   默认扬声器 loopback 与实际会议软件输出设备一致。
2. **权限**：Windows 隐私设置允许桌面应用访问麦克风；首次采集能看到电平条变化；
   会议软件没有独占占用设备。
3. **loopback 内容**：播放一段会议软件/网页声音，电平条随之跳动；停止播放后电平归零。
4. **AEC 效果**：会议软件播放主持人 TTS 时，`erle` 在 2–5 s 内升到 10 dB 以上；
   对着麦克风说话时 `erle` 可暂时下降但不应长期为 0；关掉 AEC 后 `erle=0`。
5. **双讲**：播放 TTS 的同时说话，`vad=on` 且近端语音没有被完全消掉（可对比 `--no-aec`）。
6. **页面契约**：`?capture=app` 打开后浏览器不弹麦克风/共享权限；页面显示外挂采集状态；
   会议中不出现「恢复听会」；`source_frames` 每秒增加。
7. **断线重连**：停掉本程序再启动（或短暂拔网线），服务端 `running` 先 false 后 true，
   页面状态自动从「未连接」变「已连接」，不需要重新开会。
8. **接管/单会话**：只开一个外挂程序；第二个外挂连接会接管旧连接（旧连接被 4001 关闭），
   页面不会被第二个页面误连。
9. **自签证书**：不勾 `--insecure` 时应报证书错误；勾选后可连接（仅演示/内网）。
10. **采样率回退**：设备只支持 44.1 kHz 时程序自动降级重试，仍能出 16k 帧。

开发机（Linux/macOS）只能验证纯 numpy 的 AEC/VAD/重采样/分帧和本地 WS 重连；用
`sounddevice` 回退时可验证麦克风输入，但没有 loopback，AEC 会自动关闭。

## 5. 常见问题

| 现象 | 处理 |
|---|---|
| `未安装 soundcard` / 没有 loopback | `pip install soundcard`；确认默认播放设备已启用。不会自动装驱动。 |
| 没有麦克风 / 电平一直是 0 | Windows 隐私设置允许麦克风；检查设备是否被其他软件独占；在 UI 换设备。 |
| `外挂采集来源校验失败` | 必须使用本程序（自动带 `?source=app`）；不要用浏览器页手动连 `/api/host/audio`。 |
| 证书错误 | 演示/内网勾「容忍自签名证书」或 `--insecure`；正式环境用 CA 文件。 |
| 页面一直「未连接」 | 检查服务地址协议（https→wss）、端口 8010、会议是否已点「开始听会」。 |
| `erle` 长期 0 | 确认 loopback 选对、扬声器有声音、`--no-aec` 未开启；蓝牙延迟超 300 ms 时改用有线。 |
| 断线后帧数不涨 | 看状态行 `reconnects`；网络恢复后自动重连，不需要重开会议。 |

## 6. 风险与回滚

### 风险

- **AEC 质量依赖环境**：延迟 >300 ms、强非线性/削波、多个扬声器、Windows 音效增强都会降低 ERLE；
  收音前把系统音量调到不削波，尽量使用有线输出。
- **采集范围包含全部系统回放**：会议软件以外的提示音/音乐也会进入参考信号；建议演示时关闭无关声音。
- **设备时钟漂移**：长时间运行后麦克风与 loopback 采样时钟会缓慢漂移，延迟估计会周期性校正；
  极端情况下 ERLE 下降，重启采集器即可。
- **CPU/实时性**：NLMS 是纯 numpy 单线程；低配机器可减小 `--filter-ms` 或关闭 AEC。
- **隐私**：音频会实时上传到配置的服务器；只在可信内网使用，不要勾选 `--insecure` 到公网。
- **单会话语义**：与浏览器采集一样，同一会议只允许一个 WS 采集源；接管时旧连接会被关闭。

### 回滚

- **不改默认行为**：不带 `?capture=app` 的页面、不带 `capture='app'` 的 `/api/host/start`、
  默认 `capture=server` 的会议完全走原逻辑；回滚只需不使用外挂模式。
- **代码回滚**：删除 `capture_app/` 目录并撤销对 `host/runner.py`、`server/host_routes.py`、
  `web/host.html`、新增测试的补丁即可；没有数据库/配置结构变更，不需要数据迁移。
- **现场回滚**：关闭外挂程序，浏览器改回 `https://<服务器>:8010/host.html`（不带参数）即可；
  已开始的会议可在页面「结束并出纪要」收尾，服务端 `capture='app'` 的会话随会议结束释放。
- **证书/驱动**：本程序不安装驱动、不修改系统设置，停止后没有残留系统变更。

## 7. 开发自测（无需 Windows/声卡）

```bash
python -m unittest tests.test_capture_app_aec        # AEC/VAD/重采样/分帧（11 项）
python -m unittest tests.test_capture_app_server     # runner/routes/page/本地 WS/设备提示/环境变量（25 项）
```

`tests.test_capture_app_server` 使用本地临时 aiohttp 服务器和假 runner，不连接任何真实服务；
页面测试使用 playwright + 假 fetch/WS，验证 `?capture=app` 不请求麦克风/共享、不建 WS，
同时检查新基线的 `?event_pack=` 事件包/舞台逻辑仍在。AEC 测试用合成回声验证 ERLE 提升、
双讲保留近端语音、VAD 触发/静音/噪声区分。


## 没有麦克风的演示机

若电脑没有麦克风，程序会自动切换为“仅系统回放”模式：只采集会议软件/系统的播放声音并送入服务器，听会功能可用；**语音打断不可用**（没有近端人声来源）。也可显式运行：

```
start-cli.cmd --no-mic
```

状态栏/LED 显示麦克风为“（无麦克风 · 仅系统回放）”。若同时没有可用的默认扬声器 loopback，程序会明确报错并提示检查 Windows 播放设备。


## 启动顺序（推荐）

1. 一键启动（`start-demo.cmd` / 设置页「一键下载并启动」）会自动打开
   `https://192.168.41.150:8010/host.html?capture=app&oneclick=1&autostart=1`（本机回退用 `https://127.0.0.1:8010/...`）。
2. 页面会自动打开画面并自动开始会议；默认浏览器若拦下声音，点一次「开启声音」。
3. 采集器已自动开始采集。

手动方式仍是：打开页面 → 点「开始听会」→ 点采集器「开始采集」。顺序反了也没关系：
采集器会显示“等待会议开始（自动连接）”，会议一开始就自动接上；若被另一个采集器实例接管，
旧实例会显示原因并退出，不会两个实例互相抢连接。
