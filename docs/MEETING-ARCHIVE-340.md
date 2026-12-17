# 会议归档包（#340）

一场会一个 zip：`GET /api/host/minutes/archive?meeting_id=<id>`。服务端在临时
目录生成包，再分块写回 `StreamResponse`；临时目录在响应结束（含客户端断开）
后删除。

## 请求与响应

- 鉴权：走 `server/auth_middleware.py` 的统一中间件（`/api/host/*` 受保护）；
  未配置控制令牌的内网演示保持 no-op。
- `meeting_id`：非空、≤200 字符，不含 `/`、`\`、`..`、控制字符；非法 400
  `{"code":"invalid"}`。
- `default`（含仅空白包裹）明确拒绝：400 `{"code":"meeting_id_default"}`。
  这是早期客户端的缺省值，被线上 8278 场会共用（#427）；归档不猜「哪一场」，直接挑一场
  只会把另一场会的纪要交给调用方。调用方要传真实 `meeting_id`（纪要接口返回的
  `X-Minutes-Meeting-Id` 就是）。
- 会议不存在：404 `{"code":"not_found"}`。
- 正在生成另一个包：429 `{"code":"busy"}`（单实例串行打包）。
- 正常：200，`Content-Type: application/zip`，
  `Content-Length`、`Content-Disposition`（`filename` ASCII 兜底 +
  `filename*=UTF-8''…`）。
- `X-Archive-Meeting-Id`：包里实际服务的 `meeting_id`（取自会议行，不回显请求参数），
  调用方可据此核对「拿到的是不是自己要的那场会」。
- `X-Archive-Missing-Items`：缺失项个数（语义见下节），方便页面提示。缺失项
  只算「本应存在但缺失」；能力不支持（如服务器无 PDF 引擎）不算缺失。

## 包内清单

| 路径 | 来源 |
| --- | --- |
| `meta.json` | meeting_id（实际服务的场次，非请求参数）、标题（#380：库标题优先，注册表补空）、started_at/ended_at、状态、导出时间、manifest |
| `minutes.md` | `minutes_docs.markdown` |
| `minutes.pdf` | 由 minutes.md 渲染；需服务端同时具备 pandoc 与 PDF 引擎（pdflatex / xelatex / wkhtmltopdf / weasyprint / chromium 之一）。每次归档请求探测：引擎缺失时本包不列此项、不算缺失；引擎存在但渲染失败时进缺件，客户向文案，内部报错只进日志 |
| `todos.csv` | #326 `actions_json` 的有效待办，RFC4180；0 条待办只有表头 |
| `materials/*.jpg` | 本场 `meeting_director` 绑定的 deck 页图（服务端只留存渲染页图） |
| `recording.mp4` | 注册表 `program_session_id` 对应的录屏文件；打包前校验有效性（#478），无效文件按缺件处理 |
| `README.txt` | 逐项「存在/缺失 + 客户向原因」，缺件不阻断下载；不含工具链内部信息 |

## 录屏内容核验（#478）

- 归档时在工作线程中用本机 `ffprobe` / `ffmpeg` 核验 MP4：只允许本地文件、
  单线程、排除封面图、**总共 5 秒**。先快速检查首个视频流开头；有流却未解出
  展示帧时，用剩余预算读到第一个可展示帧（无重编码剪辑可能从更早的关键帧预卷）。
  不把文件大小、时长下限或固定包数作为有效性的判据。
- 首段可解码不保证整片无损。README 显示字节数及已知时长；元数据没给时长，
  不猜测。只有无视频流且容器明确报告零时长，才写「0 秒」。
- 空壳、无视频、不可读，或工具不可用/超时：只跳过本次包里的录屏，仍返回 200。
  `manifest` 的 `recording.mp4` 记为 `missing`，与 README 原因及缺件数一致。
  无法核验不等于录制失败，下次归档会重新核验。不改源文件、会议记录或独立下载接口。

## 缺失项语义与客户可见文本（#426）

- `X-Archive-Missing-Items` 只统计「本应存在但缺失」：本场绑定了演示文稿但
  页图读不到、录屏未完成、纪要没生成等。**能力不支持不算缺失**：服务器没有
  PDF 引擎时不产出 `minutes.pdf`，也不出现在 manifest / README / 计数里，以后
  装好引擎会自动恢复出 PDF（每次请求重新探测，不缓存）。
- 引擎存在但渲染失败：仍按缺件列出，但 README / `meta.json` 只写客户向文案
  （「PDF 版纪要本次未能生成，包内已提供 Markdown 版」），不出现工具名、路径
  或英文报错；内部原因只写服务端日志 `archive_pdf_render_failed`，带
  `meeting_id` 前缀，不进 zip、不进响应头。
- 客户可见文本（README.txt / meta.json）禁止出现 `pandoc`、`pdflatex`、
  `xelatex`、`wkhtmltopdf`、`weasyprint`、`/usr/share`、`plan_json`、
  `program_json` 等内部字样；`tests/test_meeting_archive.py` 逐条断言（计数为 0）。
- `meta.json.manifest` 结构不变：仍是 `path/status/bytes/reason`；只是
  `minutes.pdf` 在能力缺失时不再占一条；`recording.mp4` 无效时与 README 同一条缺件。

会议只有记录、没有纪要时仍返回 200；`minutes.md`、`todos.csv` 进缺件
（没有纪要就不列 `minutes.pdf`）。
会议只在注册表里（库里没有行）也算存在：meta 取注册表的标题/状态/起止时间，
其余进缺件。数据库与注册表都没有才 404。

## 录屏有效性（#478，主闸无法核验时的结构兜底）

- 主闸是上面的可解码帧核验（#482）：`ffprobe` / `ffmpeg` 能解出展示帧即视为有效，
  **`mvhd` 时长=0 但可解码的剪辑也照常进包**；主闸通过就直接按 `present` 交付，
  结构闸不再加码。
- 只有主闸无法核验（工具缺失、超时、输出异常）时，才用纯 stdlib 结构核验兜底：
  1. **容器结构可解析时以时长与流为准**：`utils.recording.probe_mp4` 读 box 树
     （`ftyp` → `moov` → `mvhd` 时长 + `trak/mdia/hdlr` handler），判据是
     「时长 > 0s 且有音/视频流」。有效但短的录制（1–2 s、单流、30–60 KiB 甚至更小）
     照常交付，不因文件小而误伤。fragmented MP4 的 `mvhd` 时长可为 0，按「有流」放行。
  2. **字节下限 64 KiB 只作结构无法解析时的兜底**：非 BMFF、缺 `moov` 或头部损坏
     且 <64 KiB → 结构不合格。线上正常样例 31 秒约 5.5 MB（≈1.4 Mbps），64 KiB
     只相当于其 0.04 秒；MP4 容器头（ftyp/moov）通常 <10 KB，兜底不会误伤可解析录制。
  3. **ffprobe 仅作可选补充**：结构无法解析且 ≥64 KiB 时，若环境有 `ffprobe`
     才调用；缺失、超时、非零退出都不报错，回退到「字节下限 + 容器头探测」。
- 兜底时结构明确不合格（含 0 秒无流、262 B 壳、结构坏且过小）→ 按缺件处理：
  不进 manifest 的「存在」列表、不写进 zip；README 与 `meta.json` 写客户向原因
  「本场录屏未正常生成」，并计入 `X-Archive-Missing-Items`。内部原因码与探测细节
  只写服务端日志 `[ARCHIVE] archive_recording_invalid`（带 `meeting_id` 前缀），
  不进包、不进响应头。结构正常但工具不可用时保留主闸原因，不把「无法核验」写成录制失败。
- 正常录屏照旧进包；manifest 的 `bytes` 取打包时的实际文件大小，README 同步显示
  主闸给出的已知时长。

## 文件名与安全

- 下载名：`YYYY-MM-DD_<会议名>.zip`；标题为空用 `会议归档`。
- zip 内路径：相对路径、`/` 分隔；去掉 `../`、绝对路径、Windows 非法字符
  `<>:"/\\|?*`、控制字符；保留中文（UTF-8 flag）；Windows 保留设备名
  （CON/PRN/AUX/NUL/COM1–9/LPT1–9）前缀 `_`；路径段限长；重名在扩展名前
  加 `-2/-3…`。
- 只接受普通文件；符号链接、空文件不进入包。

## 页面调用清单（页面 owner 接入）

```js
const resp = await fetch(
  `/api/host/minutes/archive?meeting_id=${encodeURIComponent(meetingId)}`,
  { headers: { "X-Control-Token": token } }   // 配置令牌的部署
);
if (!resp.ok) {
  const err = await resp.json();              // 400/404/429/500 都是 JSON
  // err.code: invalid | meeting_id_default | not_found | busy | internal
} else {
  const blob = await resp.blob();
  const name = (resp.headers.get("Content-Disposition") || "")
    .match(/filename="([^"]+)"/)?.[1] || "meeting-archive.zip";
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob); a.download = name; a.click();
  URL.revokeObjectURL(a.href);
}
const missing = Number(resp.headers.get("X-Archive-Missing-Items") || 0);
```

入口按钮由页面 owner 放置（本任务不改 `web/`）。
