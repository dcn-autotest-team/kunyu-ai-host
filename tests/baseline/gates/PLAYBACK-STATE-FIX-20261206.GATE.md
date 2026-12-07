# PLAYBACK-STATE-FIX-20261206 — 播控状态机极限测试

> 时间：2026-12-06 23:58:43 ｜ PASS 205 ｜ FAIL 0 ｜ SKIP 0
> 隔离实例 127.0.0.1:18052；不触碰 8010 现网与 NPU 后端。

| 检查 | 结果 | 证据 |
|---|---|---|
| GET /api/show/state 200 + 全字段 | **PASS** | status=200 missing=[] |
| state Cache-Control: no-store | **PASS** | no-store |
| GET /api/show/preflight 200 JSON/no-store | **PASS** | status=200 |
| GET /api/show/audit?limit=1 200 JSON/no-store | **PASS** | status=200 |
| audit limit=0 收敛为 1 | **PASS** | [] |
| audit limit=9999 收敛为 500 | **PASS** | items=0 |
| audit limit=abc 回退 100 | **PASS** | status=200 |
| frame 未收到缩略图 -> 404 | **PASS** | status=404 |
| POST /api/show/state -> 405 | **PASS** | status=405 |
| GET /api/show/command -> 405 | **PASS** | status=405 |
| POST /api/show/preflight -> 405 | **PASS** | status=405 |
| 命令非法 JSON -> 400 invalid | **PASS** | status=400 body={'code': 'invalid', 'message': 'invalid JSON'} |
| 命令非对象 list -> 400 | **PASS** | status=400 body={'code': 'invalid', 'message': 'expected a JSON object'} |
| 命令非对象 str -> 400 | **PASS** | status=400 body={'code': 'invalid', 'message': 'expected a JSON object'} |
| 命令非对象 int -> 400 | **PASS** | status=400 body={'code': 'invalid', 'message': 'expected a JSON object'} |
| 命令非对象 NoneType -> 400 | **PASS** | status=400 body={'code': 'invalid', 'message': 'invalid JSON'} |
| lease_acquire 成功并返回 lease_id | **PASS** | lease-b34542503d254d02 |
| 缺 command_id -> 400 invalid | **PASS** | status=400 code=invalid |
| 空 command_id -> 400 invalid | **PASS** | status=400 code=invalid |
| command_id 非字符串 -> 400 invalid | **PASS** | status=400 code=invalid |
| command_id 65 字符 -> 400 invalid | **PASS** | status=400 code=invalid |
| 缺 action -> 400 invalid | **PASS** | status=400 code=invalid |
| 未知 action -> 400 invalid | **PASS** | status=400 code=invalid |
| 大小写变体 Say_Text -> 400 invalid | **PASS** | status=400 code=invalid |
| public 调 internal audio_upload -> 400 invalid | **PASS** | status=400 code=invalid |
| args 非对象 -> 400 invalid | **PASS** | status=400 code=invalid |
| 缺 expected_revision -> 400 invalid | **PASS** | status=400 code=invalid |
| expected_revision=null -> 400 invalid | **PASS** | status=400 code=invalid |
| expected_revision=true(bool) -> 400 invalid | **PASS** | status=400 code=invalid |
| expected_revision='1' -> 400 invalid | **PASS** | status=400 code=invalid |
| expected_revision=1.0 -> 400 invalid | **PASS** | status=400 code=invalid |
| command_id 63 字符可接受 | **PASS** | status=200 code=0 |
| command_id 64 字符可接受 | **PASS** | status=200 code=0 |
| command_id 首尾空白自动 trim | **PASS** | status=200 |
| 基线写命令成功（revision>0） | **PASS** | status=200 |
| 过期 expected_revision -> 409 conflict | **PASS** | status=409 body-code=conflict rev=1 |
| 超前 expected_revision -> 409 conflict | **PASS** | status=409 rev=1 |
| 无 lease 写命令 -> 403 lease_required | **PASS** | status=403 code=lease_required |
| 错误 lease_id 写命令 -> 403 lease_required | **PASS** | status=403 |
| 无租约 lease_renew -> 403 | **PASS** | status=403 code=lease_required |
| 无租约 lease_release -> 403 | **PASS** | status=403 code=lease_required |
| ttl_sec=0 -> 400 | **PASS** | status=400 code=invalid |
| ttl_sec=-1 -> 400 | **PASS** | status=400 code=invalid |
| ttl_sec=abc(回退默认15s) -> 200 | **PASS** | status=200 code=0 |
| ttl_sec=true(bool,回退默认15s) -> 200 | **PASS** | status=200 code=0 |
| ttl_sec=1e9(封顶300s) -> 200 | **PASS** | status=200 code=0 |
| ttl_sec=0.1s -> 200 | **PASS** | status=200 code=0 |
| ttl=0.1 获取成功 | **PASS** | status=200 |
| 过期租约仍在 snapshot.lease 但 active_lease 为空 | **PASS** | expires_at=1796601516339 |
| 过期后 lease_renew -> 403 | **PASS** | status=403 |
| 过期后 lease_release -> 403 | **PASS** | status=403 |
| 过期后新 actor 可获取 | **PASS** | status=200 |
| 租约被占 -> 第二 actor 409 lease_held | **PASS** | status=409 code=lease_held |
| 持有者带 lease_id 重新 acquire 可续期 | **PASS** | status=200 |
| 持有者 release -> 200 | **PASS** | status=200 |
| 释放后第二 actor 可获取 | **PASS** | status=200 |
| preview_set avatar_live 200 + revision+1 | **PASS** | status=200 rev=1->2 preview=avatar_live |
| preview_set holding 200 + revision+1 | **PASS** | status=200 rev=2->3 preview=holding |
| preview_set emergency_line 200 + revision+1 | **PASS** | status=200 rev=3->4 preview=emergency_line |
| preview_set blackout 200 + revision+1 | **PASS** | status=200 rev=4->5 preview=blackout |
| preview_set qa_card 200 + revision+1 | **PASS** | status=200 rev=5->6 preview=qa_card |
| preview_set lower_third 200 + revision+1 | **PASS** | status=200 rev=6->7 preview=lower_third |
| preview data 越界字段剔除/截断 | **PASS** | title=400 text=2000 keys=['title', 'text'] |
| preview data null/数字归一化 | **PASS** | {'title': '', 'text': '123'} |
| preview_set 非法 scene/data 'unknown' -> 400 | **PASS** | status=400 |
| preview_set 非法 scene/data '' -> 400 | **PASS** | status=400 |
| preview_set 非法 scene/data 'holding' -> 400 | **PASS** | status=400 |
| preview_set 非法 scene/data None -> 400 | **PASS** | status=400 |
| take 应用 preview 到 program | **PASS** | status=200 program=qa_card prev=1 |
| rollback 恢复上一节目 | **PASS** | status=200 program=avatar_live |
| prev 空时 rollback -> 400 | **PASS** | status=400 drained=0 |
| program_set avatar_live 无需 confirm -> 200 | **PASS** | status=200 |
| program_set holding 无需 confirm -> 200 | **PASS** | status=200 |
| program_set emergency_line 无需 confirm -> 200 | **PASS** | status=200 |
| program_set blackout 无需 confirm -> 200 | **PASS** | status=200 |
| program_set qa_card 缺 confirm -> 400 confirm_required | **PASS** | status=400 code=confirm_required |
| program_set qa_card confirm=True -> 200 | **PASS** | status=200 code=0 |
| program_set qa_card confirm=1 -> 200 | **PASS** | status=200 code=0 |
| program_set qa_card confirm='true' -> 400 | **PASS** | status=400 code=confirm_required |
| program_set qa_card confirm=False -> 400 | **PASS** | status=400 code=confirm_required |
| program_set qa_card confirm=0 -> 400 | **PASS** | status=400 code=confirm_required |
| program_set qa_card confirm=None -> 400 | **PASS** | status=400 code=confirm_required |
| program_set lower_third 缺 confirm -> 400 confirm_required | **PASS** | status=400 code=confirm_required |
| program_set lower_third confirm=True -> 200 | **PASS** | status=200 code=0 |
| program_set lower_third confirm=1 -> 200 | **PASS** | status=200 code=0 |
| program_set lower_third confirm='true' -> 400 | **PASS** | status=400 code=confirm_required |
| program_set lower_third confirm=False -> 400 | **PASS** | status=400 code=confirm_required |
| program_set lower_third confirm=0 -> 400 | **PASS** | status=400 code=confirm_required |
| program_set lower_third confirm=None -> 400 | **PASS** | status=400 code=confirm_required |
| 舞台在线 + avatar connected -> preflight GO | **PASS** | status=GO |
| panic 默认文案 + holding + 静音 + 字幕隐藏 | **PASS** | scene=holding audio={'muted': True} caps=False |
| panic 超长文案截断 | **PASS** | title=200 text=2000 |
| recover 恢复 avatar_live + 解除静音 + 字幕显示 | **PASS** | scene=avatar_live |
| captions visible=True -> 200 | **PASS** | status=200 |
| captions visible=False -> 200 | **PASS** | status=200 |
| captions visible=1 -> 200 | **PASS** | status=200 |
| captions visible=0 -> 200 | **PASS** | status=200 |
| captions visible='true' -> 400 | **PASS** | status=400 |
| captions visible=2 -> 400 | **PASS** | status=400 |
| captions visible=None -> 400 | **PASS** | status=400 |
| captions visible=[] -> 400 | **PASS** | status=400 |
| captions mode='all' -> 200 | **PASS** | status=200 |
| captions mode='host_only' -> 200 | **PASS** | status=200 |
| captions mode='off' -> 200 | **PASS** | status=200 |
| captions mode='ALL' -> 400 | **PASS** | status=400 |
| captions mode='' -> 400 | **PASS** | status=400 |
| captions mode=None -> 400 | **PASS** | status=400 |
| captions mode='bogus' -> 400 | **PASS** | status=400 |
| captions_set 空 args -> 400 | **PASS** | status=400 |
| audio_set muted=True -> 200 | **PASS** | status=200 |
| audio_set muted=False -> 200 | **PASS** | status=200 |
| audio_set muted=1 -> 200 | **PASS** | status=200 |
| audio_set muted=0 -> 200 | **PASS** | status=200 |
| audio_set muted='true' -> 400 | **PASS** | status=400 |
| audio_set muted=2 -> 400 | **PASS** | status=400 |
| audio_set muted=None -> 400 | **PASS** | status=400 |
| audio_set muted={} -> 400 | **PASS** | status=400 |
| display_set bigscreen=True -> 200 | **PASS** | status=200 |
| display_set bigscreen=False -> 200 | **PASS** | status=200 |
| display_set bigscreen=1 -> 200 | **PASS** | status=200 |
| display_set bigscreen=0 -> 200 | **PASS** | status=200 |
| display_set bigscreen='true' -> 400 | **PASS** | status=400 |
| display_set bigscreen=2 -> 400 | **PASS** | status=400 |
| display_set bigscreen=None -> 400 | **PASS** | status=400 |
| display_set bigscreen={} -> 400 | **PASS** | status=400 |
| avatar_start 200 + revision+1 | **PASS** | status=200 desired=connected recording=False |
| avatar_stop 200 + revision+1 | **PASS** | status=200 desired=disconnected recording=False |
| avatar_reconnect 200 + revision+1 | **PASS** | status=200 desired=connected recording=False |
| record_start 200 + revision+1 | **PASS** | status=200 desired=connected recording=True |
| record_stop 200 + revision+1 | **PASS** | status=200 desired=connected recording=False |
| captions_clear 清空 recent | **PASS** | status=200 recent=0 |
| 无舞台会话 say_text -> 409 unavailable | **PASS** | status=409 code=unavailable |
| 无舞台会话 interrupt -> 409 unavailable | **PASS** | status=409 |
| say_text len=0 -> 400 | **PASS** | status=400 code=invalid |
| say_text len=3 -> 400 | **PASS** | status=400 code=invalid |
| say_text len=None -> 400 | **PASS** | status=400 code=invalid |
| say_text len=3 -> 200 | **PASS** | status=200 code=0 |
| say_text len=6 -> 200 | **PASS** | status=200 code=0 |
| say_text len=6000 -> 200 | **PASS** | status=200 code=0 |
| say_text len=6001 -> 400 | **PASS** | status=400 code=invalid |
| say_text echo 调用 put_msg_txt（含数字转字符串） | **PASS** | messages=['123', '你好，鲲语。', '字字字字字字字字字字字字'] |
| say_text type='echo' -> 200 | **PASS** | status=200 code=0 |
| say_text type='chat' -> 200 | **PASS** | status=200 code=0 |
| say_text type='CHAT' -> 200 | **PASS** | status=200 code=0 |
| say_text type='bad' -> 400 | **PASS** | status=400 code=invalid |
| say_text type='' -> 200 | **PASS** | status=200 code=0 |
| say_text type=None -> 200 | **PASS** | status=200 code=0 |
| say_text chat 调度 llm_response | **PASS** | llm_calls=2 |
| say_text interrupt=True -> 200 | **PASS** | status=200 flushes=1 |
| say_text interrupt=1 -> 200 | **PASS** | status=200 flushes=1 |
| say_text interrupt='true' -> 400 | **PASS** | status=400 flushes=0 |
| say_text interrupt=2 -> 400 | **PASS** | status=400 flushes=0 |
| say_text interrupt=None -> 400 | **PASS** | status=400 flushes=0 |
| interrupt 调用 flush_talk | **PASS** | status=200 flushes=1 |
| audio 缺 revision header -> 400 | **PASS** | status=400 |
| audio revision 非整数 -> 400 | **PASS** | status=400 |
| audio 空文件 -> 400 | **PASS** | status=400 |
| audio command_id 65 字符 -> 400 | **PASS** | status=400 |
| audio 过期 revision -> 409 | **PASS** | status=409 |
| audio 错误 lease -> 403 | **PASS** | status=403 |
| audio 正常上传 -> 200 且入队 | **PASS** | status=200 audio=[{'bytes': 3244, 'datainfo': {'source': 'audit'}}] |
| audio 同 command_id 重放 -> duplicate=true 且不重复入队 | **PASS** | status=200 duplicate=True audio=1 |
| audio >50MB -> 400 | **PASS** | status=400 code=invalid |
| 第二舞台接管：state.page 更新为第二页 | **PASS** | page=audit-stage-2 |
| 旧舞台收到 4009 关闭 | **PASS** | msg-type=8 code=4009 extra=stage taken over |
| 接管时在途命令 ack 失败但控制面接受 | **PASS** | status=200 ack={'stage_online': False, 'delivered': True, 'acked': False, 'effect_ms': None, 'error': '舞台页被新页面接管'} |
| 舞台 2 秒不 ack：degraded + delivered + 超时错误 | **PASS** | status=200 elapsed=2.00s ack={'stage_online': True, 'delivered': True, 'acked': False, 'effect_ms': 2000, 'error': '舞台 2 秒内未确认'} |
| 舞台 ack ok=false -> acked/true + degraded + error | **PASS** | ack={'stage_online': True, 'delivered': True, 'acked': True, 'effect_ms': 999, 'error': 'fake stage failure'} |
| 舞台 ack effect_ms 非数字 -> 本地耗时兜底、result 非 dict 忽略 | **PASS** | ack={'stage_online': True, 'delivered': True, 'acked': True, 'effect_ms': 0, 'error': None} |
| 非法/未知 WS 消息被忽略且连接存活 | **PASS** | closed=False rev=48 |
| status 数值越界钳制 + 非法 sessionid 丢弃 | **PASS** | video={'width': 8192, 'height': 0, 'frames': 0, 'dropped': 99999999, 'last_frame_age_ms': 600000} applied=0 |
| 合法 JPEG 帧 -> /api/show/frame 200 | **PASS** | status=200 bytes=633 w=1920 |
| 非法/超大/空帧被拒绝，旧帧保留 | **PASS** | status=200 w=1920 |
| 合法 JPEG + 越界尺寸 -> w/h 归零 | **PASS** | status=200 w=0 h=0 |
| 200 条字幕洪峰 -> recent 上限 40 | **PASS** | recent=40 |
| WS 超过 1.5MB 消息 -> 连接被关闭 | **PASS** | type=8 close=1009 |
| role!=stage -> 先发 error 再 4400 | **PASS** | first={'type': 'error', 'message': 'only role=stage is accepted'} close=4400 |
| 舞台关闭 -> online=false | **PASS** | online=False |
| 舞台重连 -> online=true + hello 携带全量 state | **PASS** | online=True page=reconnected |
| 两个监看 WS -> monitor_active=true | **PASS** | monitor_active=True |
| 舞台 PCM 广播到两个监看端 | **PASS** | got=2 |
| 关闭一个监看仍 active | **PASS** | monitor_active=True |
| 关闭全部监看 -> monitor_active=false | **PASS** | monitor_active=False |
| 有 token 时无 header 写命令 -> 401 | **PASS** | status=401 |
| 错误 token -> 401 | **PASS** | status=401 |
| 正确 token -> 200 | **PASS** | status=200 |
| GET state 不受 token 限制（只读） | **PASS** | status=200 |
| 舞台 WS 无 token -> error + 4401 | **PASS** | first={'type': 'error', 'message': 'invalid control token'} close=4401 |
| 监看 WS 无 token -> error + 4401 | **PASS** | first={'type': 'error', 'message': 'invalid control token'} close=4401 |
| 10 并发同 command_id：全部 200、仅 1 次执行、revision+1 | **PASS** | statuses=[200, 200, 200, 200, 200, 200, 200, 200, 200, 200] dup_true=9 rev=49->50 |
| 20 并发同 revision：1 成功 / 19 conflict / revision+1 | **PASS** | ok=1 conflict=19 rev=50->51 |
| 10 并发 lease_acquire：1 成功 / 9 lease_held | **PASS** | ok=1 held=9 |
| 100 条顺序写命令 p95 < 250ms | **PASS** | p50=3.2ms p95=4.1ms max=7.3ms |
| state.json 已写入且 revision/program 一致 | **PASS** | file_rev=151 api_rev=151 scene=avatar_live |
| state.json 不含租约字段 | **PASS** | ['version', 'saved_at', 'revision', 'updated_at', 'mode', 'program', 'preview', 'captions', 'audio', 'display'] |
| 新 ShowState 恢复 revision/program/preview/captions | **PASS** | rev=151 scene=avatar_live |
| 重启后 lease 清空、avatar.desired=disconnected | **PASS** | lease=None desired=disconnected |
| 损坏 state truncated.json -> 默认值不崩溃 | **PASS** | rev=0 scene=avatar_live |
| 损坏 state array.json -> 默认值不崩溃 | **PASS** | rev=0 scene=avatar_live |
| 损坏 state empty.json -> 默认值不崩溃 | **PASS** | rev=0 scene=avatar_live |
| 损坏 state badtypes.json -> 默认值不崩溃 | **PASS** | rev=0 scene=avatar_live |
| state 写入失败时控制面仍工作（只告警） | **PASS** | lease=lease-0c90d29520e74529 |
| audit.jsonl 可解析且 API 返回最近记录 | **PASS** | lines=286 api=5 |
| 审计记录字段完整 | **PASS** | ['ack', 'action', 'actor', 'args', 'command_id', 'degraded', 'duplicate', 'lease_id', 'revision', 'status', 'ts'] |
| 重复命令写入 duplicate=true 审计 | **PASS** | dupes=10 |
