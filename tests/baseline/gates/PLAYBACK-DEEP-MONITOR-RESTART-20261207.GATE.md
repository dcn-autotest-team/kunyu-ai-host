# PLAYBACK-DEEP-MONITOR-RESTART-20261207 — 真实舞台 + 双编导监看同步

> PASS 18 ｜ FAIL 0 ｜ WARN 0 ｜ SKIP 0
> 隔离 18058；真实 index.html/show-agent + 两个 console.html；已知 tone 由 WebAudio tap 上行。

| 检查 | 结果 | 证据 |
|---|---|---|
| PANIC -> 舞台 #audio 实际静音 | **PASS** | muted=True |
| RECOVER -> 舞台 #audio 实际恢复 | **PASS** | muted=False |
| 第一个编导台开监听 -> monitor_active=true | **PASS** | state=True console=True seq=1 |
| 同 revision 推送被真实 show-agent 应用（开） | **PASS** | stage=True revision=2 seq=1 |
| 监听开关不改变节目 revision | **PASS** | rev=2->2 |
| 第二个编导台开监听 -> 仍 active，seq 不重复 | **PASS** | active=True seq=1 console2=True |
| 关闭一个编导台 -> 仍 active，seq 不变 | **PASS** | active=True seq=1 |
| 舞台页断开 -> 编导监听仍 active（订阅独立于舞台） | **PASS** | online=False active=True |
| 舞台重连后仍应用监听状态（hello 全量） | **PASS** | stage=True server=True seq=1 |
| 舞台重连后编导台继续收到 PCM | **PASS** | console2 monitor status 已接收 |
| 最后一个编导台关闭 -> active=false + seq+1 | **PASS** | active=False seq=2 |
| 同 revision 关闭被真实 show-agent 应用（停 tap） | **PASS** | stage=False revision=2 seq=2 |
| 最后监看关闭后舞台停止上行 PCM（tone 仍在播） | **PASS** | audio_calls=150->150；舞台 WS 在线=True |
| 快速重新开监听 -> active/seq+1 且舞台恢复 tap | **PASS** | active=True seq=3 stage=True console=True |
| 服务端重启后 show-agent 重新基线 monitor_seq | **PASS** | server_active=True stage=True seq=1 |
| 服务端重启后编导监听自动恢复并收到 PCM | **PASS** | console monitor 已接收 |
| 舞台页无 JS 异常 | **PASS** | [] |
| 编导台页无 JS 异常 | **PASS** | c1=[] c2=[] |
