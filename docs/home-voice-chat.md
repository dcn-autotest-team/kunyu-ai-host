# 首页语音对话

普通操作者在首页点 **和 AI 对话**。允许麦克风后，每次说完稍作停顿，听完回答可以继续说下一句。点 **结束对话** 释放麦克风。观众屏或节目投影不显示入口。聊天不会发会议播报指令，声音从当前设备的默认输出播放；在会场请使用耳机。

界面同时支持文字对话：底部输入框可直接打字（回车或点发送），空态提供快捷提问；麦克风未授权/被拒绝时仍可用文字继续，文字与语音共用同一多轮上下文和本机语音播放。回答流式逐句显示在字幕区，历史收在「本次对话」（气泡展示、带条数）；语音模式、文字模式都可在回答时点主持人画面或「点按打断」停止。

## 部署

- 浏览器需要受信的 HTTPS（本机 localhost 调试除外）、麦克风和 AudioWorklet。公网上的 `/kunyu/` 代理须支持 WebSocket。
- 识别复用 `/api/asr`，合成复用 `/api/tts/preview`；对话模型使用服务端现有的 `MAGPIE_BASE_URL`（仅回环）、`MAGPIE_API_KEY`、`HOST_LLM_MODEL`。没有连接真实服务时不会用假回答替代。
- 推荐配置既有的 `KUNYU_CONTROL_TOKEN` 或 `EVENT_CONTROL_TOKEN`，沿用工作台现有授权。未配令牌时，此**新增对话接口默认关闭**，不影响已有会议接口。不开麦即可得到未授权提示。
- 仅对真正封闭且已另有访问控制的内网，可显式配置 `KUNYU_HOME_CHAT_TRUSTED_CIDRS`（逗号分隔，例如一个已授权、固定操作端的私网 IP 加 `/32`）。按实际入站 TCP 对端核对，忽略客户端转发 IP；不接受公网范围或全网通配。配置需随应用生效。
- **反向代理会把多个用户折叠成同一个对端。** 不要仅因代理地址是内网或回环就放行它；应优先使用控制令牌。只有代理本身强制认证且确保无不受控入口时，才考虑显式允许该代理。
- 仅对话模型推理：每个应用进程并发 2、每分钟最多 50 次，同一 TCP 对端（IP）每分钟最多 20 次；最多 7 条上下文、24 KB 请求。流式回答首包 30 秒、读空闲 20 秒、单次总预算 120 秒（持续有数据的长答不会因 30 秒到达而截断）；非流式请求仍为 30 秒。代理后的用户可能共享限额。

- 不支持 Fetch Metadata 的老浏览器/内置 WebView（iOS Safari < 16.4、Chromium WebView < 76）不发 `Sec-Fetch-Site`。入口判定在这种情况下只接受 `Referer` 的 origin 精确命中 `KUNYU_HOME_CHAT_ENTRY_ORIGINS`（逗号分隔），未配置时取 `KUNYU_PUBLIC_BASE_URL` 的 origin；两者都空则回退关闭（403）。白名单只来自配置，不从请求 `Host` 推导：公网 `/kunyu` 路径中继会把 `Host` 改写成回环上游，`request.host` 永远不是浏览器文档的 origin。`Sec-Fetch-Site` 存在时只认 `same-origin`，`cross-site`/`same-site`/`none` 一律 403，不会退回 `Referer`。直连内网的老浏览器需把直连 origin（如 `http://192.168.41.150:8010`）一并列进白名单，否则仍按 fail closed 拒绝。

## 外网登录后直接使用（可选；不授予会议控制权）

仅适用于：**独享的操作员 Basic 账号、可信 HTTPS 外部域名，且路径中继和单进程会议应用在同一主机**。先确认该账号不发给观众，域名由受控的 TLS 网关提供；共享账号、任意对外开放的 HTTP 入口或一组多进程应用不使用此模式。不要把代理 IP 加入可信网段。未配置时仍按上面的原方案运行。

1. 管理员在服务器部署密钥管理器中生成 32 个随机字节（小写 64 位十六进制）作为 `KUNYU_HOME_CHAT_RELAY_KEY`，仅给会议应用进程和路径中继进程读取。不要复用域名口令或会议控制令牌，也不要放进 URL、命令行、前端代码或聊天记录。
2. 仅在路径中继进程设置 `KUNYU_HOME_CHAT_RELAY_OPERATOR` 为其现有**专属**登录用户名，并确认其密码非空。如中继的 HTTPS 域名已通过 `KUNYU_DECK_PUBLIC_ORIGIN` 固定，沿用原值；否则请先核实、设置正确的唯一域名，例如 `https://kunyu.yanwh.ggff.net`（不含 `/kunyu/`）。应用服务上游必须是明确的回环地址。不要改现有的本地直连/控制令牌策略。
3. 在非会议窗口更新两端版本、载入配置。从外网已登录的操作员浏览器点“和 AI 对话”：先验证权限通过，然后本机麦克风说两轮、耳机听两轮。另验内网直连仍按原授权，访客没有新增权限，投影屏没有私聊。要撤销，只需去掉中继上的语音操作员配置并重新载入服务；密钥可在两端轮换。
4. 登录密码不转发；仅对首页的权限检查和对话 POST 逐次签发 15 秒凭据，绑定方法、路径及请求体，并限一次；浏览器及会议控制路由不接收凭据。现有模型并发和限流仍生效。两端日志不要增加请求头/请求正文记录。此模式不替代部署验收。

## 句尾判定（可选，Jev-Tiny）

配置 `KUNYU_HOME_TURN_ENDPOINT_URL=http://127.0.0.1:18022/prob` 后，服务端每次收到
`is_speaking:false`、在转写前先问一次句尾判定服务（Jev-Tiny：到这段末尾，说话人这一轮
说完了吗）。概率低于 `KUNYU_HOME_TURN_ENDPOINT_THRESHOLD`（默认 0.5）时回
`{"is_final": false, "action": "continue"}`，浏览器重置静音计数继续收音，服务器保留
已收到的音频继续累积，最多 `KUNYU_HOME_TURN_ENDPOINT_MAX_CONTINUES`（默认 2）次，
之后按原流程出 final。未配置、超时（`KUNYU_HOME_TURN_ENDPOINT_TIMEOUT` 默认 0.8s）、
不可达或返回不合法一律按原流程出 final；判定失败后 30 秒内不再尝试。

服务实现见 `deploy/jev/turn_endpoint_server.py`（nightly 容器 + NPU，一次约 37ms）。
只对首页对话（`wav_name="home-chat"`）生效，会议主持的 `/api/asr` 不受影响；
打断候选（`barge_candidate`）不做判定。

## 验证范围

`python -m unittest discover -s tests -p test_home_voice_chat.py` 验证接口权限、来源、模型边界和限流；`python tests/verify_home_voice_browser.py` 使用本地替身和 Chromium 生成音频，覆盖多轮、结束、权限等待和投影隔离。可指定 `CHROMIUM_EXECUTABLE` 选择已安装的 Chromium。部署验收仍需在实际域名和内网分别用耳机 / 麦克风对话两轮，确认实际语音识别、回复和发声。
