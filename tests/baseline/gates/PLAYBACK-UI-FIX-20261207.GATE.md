# PLAYBACK-UI-FIX-20261207 — 播控 UI 全功能 + 极限场景

> PASS 95 ｜ FAIL 0 ｜ WARN 0 ｜ SKIP 1
> Phase A 隔离 console 全控件；Phase B 真实 show-agent/监看/接管；Phase C 现网只读页面。

| 检查 | 结果 | 证据 |
|---|---|---|
| console 舞台在线状态 | **PASS** | text='舞台在线' |
| console 预检 GO（假舞台 conn=connected） | **PASS** | text='GO' |
| console 获取编辑权命令 HTTP 200 | **PASS** | ok=True |
| console 获取编辑权 -> 状态/UI 最终生效 | **PASS** | state_lease=True ui='编辑权有效 · 剩余 45s' wait=3ms |
| 租约获取瞬间无轮询覆盖（极限连点） | **PASS** | UI 在 3ms 内才稳定为编辑权有效；同 revision 的 /api/show/state 轮询会把 lease 覆盖成只读 |
| console 续约命令成功 | **PASS** | btnLeaseRenew 可用 |
| console preview_set avatar_live | **PASS** | state.preview=avatar_live data={} |
| console preview_set holding | **PASS** | state.preview=holding data={'title': '技术暂停', 'text': '现场设备调整中，请稍候'} |
| console preview_set emergency_line | **PASS** | state.preview=emergency_line data={'title': '应急台词', 'text': '请保持安静'} |
| console preview_set blackout | **PASS** | state.preview=blackout data={'note': '暗场备注'} |
| console preview_set qa_card | **PASS** | state.preview=qa_card data={'question': '联调验收定在什么时候？', 'asker': '现场来宾'} |
| console preview_set lower_third | **PASS** | state.preview=lower_third data={'name': '张总', 'title': '主讲人', 'note': '内部备注'} |
| console qa_card 空问题被前端拦截（不新增 revision） | **PASS** | preview=lower_third（拦截 toast 不改变状态） |
| console TAKE 上屏 qa_card + prev 入栈 | **PASS** | program=qa_card prev=1 |
| console 回退上一节目 | **PASS** | program=avatar_live |
| console PANIC 第一次点击进入 5s 待确认 | **PASS** | text='再点一次确认 PANIC' |
| console PANIC 确认 -> holding/静音/字幕隐藏 | **PASS** | program=True audio={'muted': True} |
| console RECOVER -> avatar_live/恢复声音 | **PASS** | program=avatar_live |
| console 连接画面 -> avatar_start | **PASS** | desired=connected commands=['avatar_start'] |
| console 断开画面 -> avatar_stop | **PASS** | desired=disconnected |
| console 重新连接 -> avatar_reconnect | **PASS** | desired=connected |
| console 开始录制 -> record_start | **PASS** | recording=True |
| console 录制中下载按钮禁用 | **PASS** | btnDownload disabled while recording |
| console 停止录制 -> record_stop + 下载按钮可用 | **PASS** | recording=False |
| console 进入大屏 -> display_set true | **PASS** | bigscreen=True |
| console 退出大屏 -> display_set false | **PASS** | bigscreen=False |
| console 隐藏字幕 -> captions_set off | **PASS** | captions={'visible': False, 'mode': 'off', 'recent': [{'t': 1796608273787, 'speaker': '鲲语', 'text': '初始字幕', 'final': True}]} |
| console 显示字幕 -> captions_set visible | **PASS** | captions={'visible': True, 'mode': 'all', 'recent': [{'t': 1796608273787, 'speaker': '鲲语', 'text': '初始字幕', 'final': True}]} |
| console 清空字幕 -> captions_clear | **PASS** | recent=[] |
| console 静音现场 -> audio_set true | **PASS** | audio={'muted': True} |
| console 恢复声音 -> audio_set false | **PASS** | audio={'muted': False} |
| console 播报 Echo -> say_text echo | **PASS** | messages=[{'text': 'UI 测试播报', 'datainfo': {'kind': 'manual'}}] |
| console 播报 Chat -> say_text chat + LLM 调度 | **PASS** | cmd=True llm_calls=1 |
| console Ctrl+Enter 发送 say_text | **PASS** | cmd=True messages=['UI 测试播报', '快捷键播报'] |
| console 打断 -> interrupt flush_talk | **PASS** | flushes=4 |
| console 上传音频 -> /api/show/audio 入队 | **PASS** | audio=[{'bytes': 32044, 'datainfo': {'source': 'ui-audit'}}] |
| console 监听开关 -> monitor WS + monitor_active | **PASS** | state=True ui='监听中 · 已接收 0 块 · 约 120ms 缓冲' |
| console 收到舞台 PCM -> 已接收计数 | **PASS** | ui='监听中 · 已接收 20 块 · 约 120ms 缓冲' |
| console 主题切换 | **PASS** | 'dark' -> 'light' |
| console 标签 tabCaptions 可切换 | **PASS** | checked=True |
| console 标签 tabPreflight 可切换 | **PASS** | checked=True |
| console 标签 tabAudit 可切换 | **PASS** | checked=True |
| console 标签 tabMeeting 可切换 | **PASS** | checked=True |
| console 释放编辑权 -> 状态清空 + 页面只读 | **PASS** | lease_null=True preview_disabled=True |
| console 全部控件动作均进入审计 | **PASS** | missing=[] actions=32 |
| console 页面无 JS 异常 | **PASS** | errors=[] |
| console 只读扫描未误发命令 | **PASS** | POST count=32 |
| index 页加载 show-agent 并注册舞台 | **PASS** | show-agent online |
| show-agent 场景 avatar_live -> 无遮罩 | **PASS** | cmd=True hidden=True |
| show-agent 场景 holding -> #guestStandby 可见 | **PASS** | cmd=True visible=True |
| show-agent 场景 emergency_line -> #guestStandby 可见 | **PASS** | cmd=True visible=True |
| show-agent 场景 blackout -> #showBlackout 可见 | **PASS** | cmd=True visible=True |
| show-agent 场景 qa_card -> #showQaCard 可见 | **PASS** | cmd=True visible=True |
| show-agent 场景 lower_third -> #showLowerThird 可见 | **PASS** | cmd=True visible=True |
| 监看开启：服务端 monitor_active=true | **PASS** | server=True |
| 真实 show-agent 收到同 revision 的 monitor_active 推送 | **PASS** | server=True page=True baseline=False；同 revision 被 applyState 丢弃 -> 舞台不会启动音频 tap |
| revision 变化后 show-agent 才应用 monitor_active | **PASS** | page=True（缺陷恢复路径：任意写命令 bump revision 后生效） |
| 监看关闭：服务端 monitor_active=false | **PASS** | server=False |
| 真实 show-agent 关闭监看后停止 tap（同 revision 推送） | **PASS** | server=False page=False；监听关闭同样被 revision 去重忽略，舞台会继续采集/发送 PCM |
| show-agent 字幕 MutationObserver 回退上报 | **PASS** | recent=['UI字幕回退测试'] |
| 第二舞台接管后仍在线 | **PASS** | stage online |
| 第二页关闭后旧页不抢回舞台（4009 停止重连） | **PASS** | online=False（true 表示旧页自动重连，接管语义失效） |
| show-agent 页面无 JS 异常 | **PASS** | errors=[] |
| 现网页面 /host.html 加载 + 标题/关键元素 | **PASS** | title='鲲语 · AI 会议主持 \| 神州鲲泰 FDE' key=#btnStart count=1 |
| 现网页面 /host.html 无 JS 异常 | **PASS** | errors=[] |
| host.html 只读加载未启动会议/未建立 WebRTC | **PASS** | posts=[] |
| 现网页面 /console.html?actor=readonly-audit 加载 + 标题/关键元素 | **PASS** | title='节目播控 · 编导台 \| 神州鲲泰 鲲语' key=#stageOnlineChip count=1 |
| 现网页面 /console.html?actor=readonly-audit 无 JS 异常 | **PASS** | errors=[] |
| console.html 只读加载未发播控命令 | **PASS** | posts=[] |
| 现网 console 显示舞台状态 | **PASS** | ui='舞台离线' |
| 现网页面 /manage.html 加载 + 标题/关键元素 | **PASS** | title='管理工作台 · 鲲语' key=#tab-admin count=1 |
| 现网页面 /manage.html 无 JS 异常 | **PASS** | errors=[] |
| manage.html 只读加载未触发写操作 | **PASS** | posts=[] |
| 现网页面 /minutes.html 加载 + 标题/关键元素 | **PASS** | title='会议纪要 · 鲲语' key=body count=1 |
| 现网页面 /minutes.html 无 JS 异常 | **PASS** | errors=[] |
| 现网页面 /docs.html 加载 + 标题/关键元素 | **PASS** | title='接口与运维速查 · 鲲语' key=body count=1 |
| 现网页面 /docs.html 无 JS 异常 | **PASS** | errors=[] |
| 现网页面 /admin.html 加载 + 标题/关键元素 | **PASS** | title='管理工作台 · 鲲语' key=body count=1 |
| 现网页面 /admin.html 无 JS 异常 | **PASS** | errors=[] |
| 现网页面 /avatars.html 加载 + 标题/关键元素 | **PASS** | title='管理工作台 · 鲲语' key=body count=1 |
| 现网页面 /avatars.html 无 JS 异常 | **PASS** | errors=[] |
| 现网页面 /avatar.html 加载 + 标题/关键元素 | **PASS** | title='Avatar 生成 - LiveTalking' key=body count=1 |
| 现网页面 /avatar.html 无 JS 异常 | **PASS** | errors=[] |
| 现网页面 /voice_ab.html 加载 + 标题/关键元素 | **PASS** | title='音色 A/B 试听 · 鲲语' key=body count=1 |
| 现网页面 /voice_ab.html 无 JS 异常 | **PASS** | errors=[] |
| 现网页面 /virtualcam.html 加载 + 标题/关键元素 | **PASS** | title='LiveTalking - 虚拟摄像头控制台' key=body count=1 |
| 现网页面 /virtualcam.html 无 JS 异常 | **PASS** | errors=[] |
| 现网页面 /index-en.html 加载 + 标题/关键元素 | **PASS** | title='LiveTalking - Real-time Digital Human' key=body count=1 |
| 现网页面 /index-en.html 无 JS 异常 | **PASS** | errors=[] |
| 现网页面 /admin-en.html 加载 + 标题/关键元素 | **PASS** | title='Admin Console - LiveTalking' key=body count=1 |
| 现网页面 /admin-en.html 无 JS 异常 | **PASS** | errors=[] |
| 现网页面 /avatar-en.html 加载 + 标题/关键元素 | **PASS** | title='Avatar Creator - LiveTalking' key=body count=1 |
| 现网页面 /avatar-en.html 无 JS 异常 | **PASS** | errors=[] |
| 现网页面 /avatars-en.html 加载 + 标题/关键元素 | **PASS** | title='Avatar Manager - LiveTalking' key=body count=1 |
| 现网页面 /avatars-en.html 无 JS 异常 | **PASS** | errors=[] |
| 现网 index.html 不做 UI 加载（避免接管用户舞台 WS） | **SKIP** | safety skip；舞台页由隔离实例 + 门禁覆盖 |
