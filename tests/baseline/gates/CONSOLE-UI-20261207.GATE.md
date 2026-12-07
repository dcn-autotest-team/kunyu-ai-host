# Show Control Plane v1 Gate — CONSOLE-UI-20261207

- Status: **FAIL** (FAIL=1, SKIP=3, PASS=25)
- Started: 2026-12-07T12:39:09+00:00
- Finished: 2026-12-07T12:40:17+00:00
- Contract: `deploy/docs/SHOW-CONTROL-CONTRACT-20261206.md`
- Artifact JSON: `/root/kunyu-app/tests/baseline/gates/CONSOLE-UI-20261207.json`

## Summary

| Check | Status | Detail |
|---|---|---|
| unit tests | FAIL | failed: tests.test_index_client_experience (ERROR: test_only_visible_video_frame_updates_watchdog_clock (tests.test_index_client_experience.IndexBigscreenVideoSelectionTest)) |
| show state 10k random invariants | PASS | test_show_state passed and source contains 10,000 + random sequence coverage |
| stage DOM contract (index.html) | PASS | all 18 required DOM ids present |
| console static contract | PASS | console uses /api/show/* and has no /offer or RTCPeerConnection |
| isolated app /api/show/state | PASS | state shape and Cache-Control: no-store verified |
| contract endpoints preflight/audit | PASS | preflight endpoint returned status=NO-GO with 7 checks (NO-GO is expected in the media-less isolated app); audit returned 0 items |
| browser stage registration | PASS | stage online after 0.001s (show-agent loaded by page) |
| browser console stage online | PASS | console shows stage online |
| browser program preview/take DOM | PASS | preview_set + take applied qa_card on stage DOM |
| browser rollback | PASS | rollback -> avatar_live, stage DOM matched |
| browser panic/recover | PASS | panic -> holding/muted/captions off, recover -> avatar_live/unmuted/captions on; stage DOM matched |
| browser command ack/effect latency | PASS | ack p95=2.397ms (<= 250); effect p95=0.0ms (<= 1000) |
| browser stage close -> offline | PASS | stage went offline 0.001s after the page closed |
| console frame image update | PASS | console image updated after fake stage 5fps frames |
| browser page errors | PASS | no pageerror on stage/console pages |
| fault: duplicate command_id | PASS | second request with same command_id returned duplicate=true and did not re-execute |
| fault: stale expected_revision | PASS | stale expected_revision=0 returned 409 conflict with current state revision 1 |
| fault: second actor lease | PASS | second actor cannot acquire a held lease and gets 403 lease_required without a lease |
| fault: stage WS drop + reconnect full state | PASS | stage WS drop -> offline; reconnect -> full state sync (hello + API agree) |
| fault: stage offline degraded accept | PASS | program_set with stage offline is accepted, degraded=true, stage_online=false, revision advanced |
| fault: standby then stage close safe | PASS | holding/standby program survives stage close; revision stable; no panic side effect |
| fault: app restart restores state, clears lease | PASS | state restored across restart (revision=4, program=holding); lease cleared; stage reconnected |
| fault: token enforced | PASS | POST without token rejected; POST with token accepted; stage WS without token rejected |
| preview: fake stage 5fps frames -> /api/show/frame | PASS | fake stage sent 5 frames at 5fps; GET /api/show/frame returned JPEG with frame headers |
| audio: fake PCM -> monitor WS | PASS | fake stage PCM was relayed to the monitor WebSocket |
| control-plane command ack/effect latency | PASS | ack p95=2.539ms (<= 250); effect p95=0.0ms (<= 1000) |
| real media A/V (camera/mic/system audio) | SKIP | unmeasurable here: headless Chromium has no camera/mic/system-audio device and the isolated app starts no WebRTC/render pipeline; real devices were not exercised |
| real 90-minute rehearsal | SKIP | not run: the gate budget is <5 minutes and no real 90-minute meeting was executed; this must be done in the operator rehearsal |
| TTS/render hardware latency | SKIP | not run: the isolated show server mounts no TTS/render/ASR pipeline and no NPU/GPU service was touched; measured hardware latency is out of scope for this control-plane gate |

## Latency (actual measurements)

| Check | Status | Ack p50 / p95 | Effect p50 / p95 | Samples |
|---|---|---|---|---|
| browser command ack/effect latency | PASS | 2.017 / 2.397 ms | 0.0 / 0.0 ms | 100 / 100 |
| control-plane command ack/effect latency | PASS | 1.796 / 2.539 ms | 0.0 / 0.0 ms | 100 / 100 |

## SKIP reasons (explicit, not PASS)

- **real media A/V (camera/mic/system audio)**: unmeasurable here: headless Chromium has no camera/mic/system-audio device and the isolated app starts no WebRTC/render pipeline; real devices were not exercised
- **real 90-minute rehearsal**: not run: the gate budget is <5 minutes and no real 90-minute meeting was executed; this must be done in the operator rehearsal
- **TTS/render hardware latency**: not run: the isolated show server mounts no TTS/render/ASR pipeline and no NPU/GPU service was touched; measured hardware latency is out of scope for this control-plane gate

## Command evidence (unit tests)

| Module | Status | Ran | Skipped | Time (s) | Reason | Command |
|---|---|---|---|---|---|---|
| tests.test_show_state | PASS | 27 | 0 | 7.803 |  | `/root/kunyu-app/venv/bin/python -m unittest tests.test_show_state` |
| tests.test_show_routes | PASS | 21 | 0 | 3.595 |  | `/root/kunyu-app/venv/bin/python -m unittest tests.test_show_routes` |
| tests.test_show_control_gate | PASS | 47 | 0 | 0.095 |  | `/root/kunyu-app/venv/bin/python -m unittest tests.test_show_control_gate` |
| tests.test_control_routes | PASS | 11 | 0 | 0.464 |  | `/root/kunyu-app/venv/bin/python -m unittest tests.test_control_routes` |
| tests.test_index_client_experience | FAIL | 6 | 0 | 39.308 | ERROR: test_only_visible_video_frame_updates_watchdog_clock (tests.test_index_client_experience.IndexBigscreenVideoSelectionTest) | `/root/kunyu-app/venv/bin/python -m unittest tests.test_index_client_experience` |
| tests.test_host_webrtc_client | PASS | 3 | 0 | 4.953 |  | `/root/kunyu-app/venv/bin/python -m unittest tests.test_host_webrtc_client` |

### tests.test_show_state output tail

```text
Executing <Task pending name='Task-1' coro=<IsolatedAsyncioTestCase._asyncioLoopRunner() running at /usr/lib/python3.10/unittest/async_case.py:95> wait_for=<Future pending cb=[Task.task_wakeup()] created at /usr/lib/python3.10/asyncio/base_events.py:429> created at /usr/lib/python3.10/unittest/async_case.py:117> took 7.464 seconds
...........................
----------------------------------------------------------------------
Ran 27 tests in 7.604s

OK
```

### tests.test_show_routes output tail

```text
.Executing <Task pending name='Task-13' coro=<RequestHandler._handle_request() running at /usr/local/lib/python3.10/dist-packages/aiohttp/web_protocol.py:577> wait_for=<Future pending cb=[_chain_future.<locals>._call_check_cancel() at /usr/lib/python3.10/asyncio/futures.py:385, Task.task_wakeup()] created at /usr/lib/python3.10/asyncio/base_events.py:429> cb=[Task.task_wakeup()] created at /usr/local/lib/python3.10/dist-packages/aiohttp/web_protocol.py:684> took 0.149 seconds
....................
----------------------------------------------------------------------
Ran 21 tests in 3.368s

OK
```

### tests.test_show_control_gate output tail

```text
...............................................
----------------------------------------------------------------------
Ran 47 tests in 0.003s

OK
```

### tests.test_control_routes output tail

```text
...........
----------------------------------------------------------------------
Ran 11 tests in 0.267s

OK
```

### tests.test_index_client_experience output tail

```text
(\'manageDropdown\');\n    if (!dropdown || dropdown.hidden) return;\n    dropdown.hidden = true;\n    trigger.setAttribute(\'aria-expanded\', \'false\');\n    trigger.focus();\n});\ndocument.querySelectorAll(\'#manageDropdown a\').forEach((link) => {\n    link.addEventListener(\'click\', () => {\n        const trigger = document.getElementById(\'manageTrigger\');\n        const dropdown = document.getElementById(\'manageDropdown\');\n        if (!dropdown) return;\n        dropdown.hidden = true;\n        if (trigger) trigger.setAttribute(\'aria-expanded\', \'false\');\n    });\n});\n\ntickMonitorClock();\nsetInterval(tickMonitorClock, 30000);\n// 假在线看门狗：显示“直播中”但 10 秒没有新解码帧 → 自动重连\nsetInterval(() => {\n    if (document.hidden || manualDisconnect) return;\n    if (connState !== \'connected\' || !lastVideoFrameAt) return;\n    if (Date.now() - lastVideoFrameAt > 10000 && !stallReconnectPending) {\n        stallReconnectPending = true;\n        scheduleAutoReconnect(\'stalled\');\n    }\n}, 2000);\ninitCaptionUi();\nloadAvatarOptions();\nloadVoiceOptions();\nloadActionChoreo();\nstartStageSidebarPolling();\n(function bindConsoleMeta() {\n    const av = document.getElementById(\'offerAvatar\');\n    const voice = document.getElementById(\'offerRefAudio\');\n    if (av) av.addEventListener(\'change\', updateConsoleMeta);\n    if (voice) {\n        voice.addEventListener(\'change\', function () {\n            updateConsoleMeta();\n            try {\n                if (voice.value) localStorage.setItem(LS_HOST_VOICE, voice.value);\n                else localStorage.removeItem(LS_HOST_VOICE);\n            } catch (e) { /* 隐私模式 */ }\n        });\n    }\n    updateConsoleMeta();\n})();\n\n// 舞台页 URL 带了 control_token 时，把令牌带到编导台入口，免得再手动粘贴\n(function syncConsoleLinks() {\n    const q = new URLSearchParams(location.search);\n    let token = q.get(\'control_token\') || q.get(\'token\') || \'\';\n    if (!token) {\n        try { token = localStorage.getItem(\'kunyu_control_token_v1\') || \'\'; } catch (e) { /* 隐私模式 */ }\n    }\n    if (!token) return;\n    document.querySelectorAll(\'[data-console-link]\').forEach(function (link) {\n        try {\n            const url = new URL(link.getAttribute(\'href\'), location.href);\n            url.searchParams.set(\'token\', token);\n            link.href = url.pathname + url.search;\n        } catch (e) { /* ignore */ }\n    });\n})();\n\n</script>\n\n<script>\n(function () {\n    var q = new URLSearchParams(location.search);\n    var forced = q.get(\'show_control\');\n    var legacySrc = \'/assets/js/stage-control.js?v=20261206b\';\n    function load(src) {\n        var s = document.createElement(\'script\');\n        s.src = src;\n        s.async = false;\n        s.onerror = function () {\n            // v1 脚本缺失/损坏时不要留下没有控制桥的舞台页。\n            if (src.indexOf(\'show-agent\') >= 0) load(legacySrc);\n        };\n        document.body.appendChild(s);\n    }\n    var legacy = legacySrc;\n    var show = \'/assets/js/show-agent.js?v=20261207\';\n    if (forced === \'0\') return load(legacy);\n    if (forced === \'1\') return load(show);\n    // 自动探测：Show Control Plane 已部署就切 v1，否则保持 v0。\n    // 这样升级不需要和 8010 重启精确对齐，回滚用 ?show_control=0 即可。\n    var done = false;\n    function pick(src) { if (done) return; done = true; load(src); }\n    var timer = setTimeout(function () { pick(legacy); }, 1200);\n    var token = q.get(\'control_token\') || q.get(\'token\') || \'\';\n    try { token = token || localStorage.getItem(\'kunyu_control_token_v1\') || \'\'; } catch (e) { token = \'\'; }\n    fetch(\'/api/show/state\', {cache: \'no-store\', headers: token ? {\'X-Control-Token\': token} : {}}).then(function (r) {\n        clearTimeout(timer);\n        pick(r.ok ? show : legacy);\n    }).catch(function () {\n        clearTimeout(timer);\n        pick(legacy);\n    });\n})();\n</script>\n\n'

----------------------------------------------------------------------
Ran 6 tests in 39.210s

FAILED (failures=1, errors=1)
```

### tests.test_host_webrtc_client output tail

```text
127.0.0.1 - - [07/Dec/2026 12:40:01] "GET /host.html HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:01] "GET /assets/minutes-doc.css HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:01] "GET /assets/stage-sidebar.css?v=20261207g HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:01] "GET /assets/kutai-logo.png HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:01] "GET /assets/theme.js HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:01] "GET /assets/theme.css HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:01] "GET /assets/kutai-logo-white.png HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:01] "GET /assets/js/caption-text.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:01] "GET /vendor/markdown-it/15.0.3/markdown-it.umd.min.js HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:01] "GET /assets/js/stage-sidebar.js?v=20261207g HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:01] "GET /assets/minutes-doc.js HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:01] "GET /baseline/player.js HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:01] "GET /assets/js/voiceprint.js?v=20261205 HTTP/1.1" 200 -
.127.0.0.1 - - [07/Dec/2026 12:40:02] "GET /host.html HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:02] "GET /assets/theme.css HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:02] "GET /assets/minutes-doc.css HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:02] "GET /assets/stage-sidebar.css?v=20261207g HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:02] "GET /assets/theme.js HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:02] "GET /assets/kutai-logo.png HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:02] "GET /assets/kutai-logo-white.png HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:02] "GET /vendor/markdown-it/15.0.3/markdown-it.umd.min.js HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:02] "GET /assets/js/caption-text.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:02] "GET /assets/js/stage-sidebar.js?v=20261207g HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:02] "GET /assets/js/voiceprint.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:02] "GET /baseline/player.js HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:02] "GET /assets/minutes-doc.js HTTP/1.1" 200 -
.127.0.0.1 - - [07/Dec/2026 12:40:03] "GET /host.html HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:03] "GET /assets/minutes-doc.css HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:03] "GET /assets/stage-sidebar.css?v=20261207g HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:03] "GET /assets/theme.js HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:03] "GET /assets/theme.css HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:03] "GET /assets/kutai-logo.png HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:03] "GET /assets/kutai-logo-white.png HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:03] "GET /assets/js/caption-text.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:03] "GET /vendor/markdown-it/15.0.3/markdown-it.umd.min.js HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:03] "GET /assets/js/stage-sidebar.js?v=20261207g HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:03] "GET /assets/js/voiceprint.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:03] "GET /assets/minutes-doc.js HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 12:40:03] "GET /baseline/player.js HTTP/1.1" 200 -
.
----------------------------------------------------------------------
Ran 3 tests in 4.857s

OK
```

## Check evidence

- **unit tests** (`FAIL`): `{"required": ["tests.test_show_state", "tests.test_show_routes", "tests.test_show_control_gate", "tests.test_control_routes", "tests.test_index_client_experience", "tests.test_host_webrtc_client"], "missing_modules": [], "command": "/root/kunyu-app/venv/bin/python -m unittest tests.test_show_state /root/kunyu-app/venv/bin/python -m unittest tests.test_show_routes /root/kunyu-app/venv/bin/python -m unittest tests.test_show_control_gate /root/kunyu-app/venv/bin/python -m unittest tests.test_control_routes /root/kunyu-app/venv/bin/python -m unittest tests.test_index_client_experience /root/kunyu-app/venv/bin/python -m unittest tests.test_host_webrtc_client"}`
- **show state 10k random invariants** (`PASS`): `{"source": "/root/kunyu-app/tests/test_show_state.py", "has_10k_literal": true, "has_random": true, "module_status": "PASS", "module_ran": 27}`
- **stage DOM contract (index.html)** (`PASS`): `{"required_ids": 18}`
- **console static contract** (`PASS`): `{"show_wired": true, "uses_offer": false, "uses_rtcpeerconnection": false}`
- **isolated app /api/show/state** (`PASS`): `{"revision": 0, "program_scene": "avatar_live", "cache_control": "no-store", "port": 18031}`
- **contract endpoints preflight/audit** (`PASS`): `{"preflight_status": "NO-GO", "preflight_checks": 7, "audit_items": 0}`
- **browser stage registration** (`PASS`): `{"loaded_by": "page", "waited_s": 0.001, "state": {"revision": 0, "program_scene": "avatar_live", "stage_online": true, "stage_page": "index.html", "last_seen_age_sec": 1.0}}`
- **browser console stage online** (`PASS`): `{"console_wired": true}`
- **browser program preview/take DOM** (`PASS`): `{"steps": [{"step": "preview_set", "revision": 1}, {"step": "take", "revision": 2}, {"step": "rollback", "revision": 3}, {"step": "panic", "revision": 4}, {"step": "recover", "revision": 5}], "snapshot": {"guestStandby": false, "showBlackout": false, "showQaCard": true, "showLowerThird": false, "guestStandbyTitle": "请稍候", "guestStandbyText": "大会即将开始，感谢您的等待", "showQaQuestion": "Gate 预览问题", "showQaAsker": "Gate 验收"}}`
- **browser rollback** (`PASS`): `{"steps": [{"step": "preview_set", "revision": 1}, {"step": "take", "revision": 2}, {"step": "rollback", "revision": 3}, {"step": "panic", "revision": 4}, {"step": "recover", "revision": 5}], "snapshot": {"guestStandby": false, "showBlackout": false, "showQaCard": false, "showLowerThird": false, "guestStandbyTitle": "请稍候", "guestStandbyText": "大会即将开始，感谢您的等待", "showQaQuestion": "Gate 预览问题", "showQaAsker": "Gate 验收"}}`
- **browser panic/recover** (`PASS`): `{"steps": [{"step": "preview_set", "revision": 1}, {"step": "take", "revision": 2}, {"step": "rollback", "revision": 3}, {"step": "panic", "revision": 4}, {"step": "recover", "revision": 5}], "panic_snapshot": {"guestStandby": true, "showBlackout": false, "showQaCard": false, "showLowerThird": false, "guestStandbyTitle": "安全提示", "guestStandbyText": "节目暂时中断，请稍候", "showQaQuestion": "Gate 预览问题", "showQaAsker": "Gate 验收"}, "recover_snapshot": {"guestStandby": false, "showBlackout": false, "showQaCard": false, "showLowerThird": false, "guestStandbyTitle": "安全提示", "guestStandbyText": "节目暂时中断，请稍候", "showQaQuestion": "Gate 预览问题", "showQaAsker": "Gate 验收"}}`
- **browser command ack/effect latency** (`PASS`): `{"method": "browser", "commands": 100, "ack_samples": 100, "effect_samples": 100, "acked_count": 100, "failures": [], "final_revision": 105, "ack_limit_ms": 250.0, "effect_limit_ms": 1000.0}`
- **browser stage close -> offline** (`PASS`): `{"waited_s": 0.001, "last_state": {"revision": 105, "program_scene": "avatar_live", "stage_online": false, "stage_page": "index.html", "last_seen_age_sec": 0.01}, "console_online_after_close": false}`
- **console frame image update** (`PASS`): `{"before": [{"idx": 0, "id": "", "src": "http://127.0.0.1:18031/assets/kutai-logo-white.png", "naturalWidth": 2221, "naturalHeight": 223, "visible": true}, {"idx": 1, "id": "", "src": "http://127.0.0.1:18031/assets/kutai-logo.png", "naturalWidth": 1194, "naturalHeight": 435, "visible": false}, {"idx": 2, "id": "stageFrame", "src": "", "naturalWidth": 0, "naturalHeight": 0, "visible": false}, {"idx": 3, "id": "", "src": "http://127.0.0.1:18031/assets/kutai-logo-white.png", "naturalWidth": 2221, "naturalHeight": 223, "visible": false}, {"idx": 4, "id": "previewFrame", "src": "", "naturalWidth": 0, "naturalHeight": 0, "visible": false}, {"idx": 5, "id": "", "src": "http://127.0.0.1:18031/assets/kutai-logo-white.png", "naturalWidth": 2221, "naturalHeight": 223, "visible": false}], "after": [{"idx": 0, "id": "", "src": "http://127.0.0.1:18031/assets/kutai-logo-white.png", "naturalWidth": 2221, "naturalHeight": 223, "visible": true}, {"idx": 1, "id": "", "src": "http://127.0.0.1:18031/assets/kutai-logo.png", "naturalWidth": 1194, "naturalHeight": 435, "visible": false}, {"idx": 2, "id": "stageFrame", "src": "blob:http://127.0.0.1:18031/a464d654-3dd6-4f0a-8d80-c8d2449f125c", "naturalWidth`
- **browser page errors** (`PASS`): `{"opened": ["console.html", "index.html"]}`
- **fault: duplicate command_id** (`PASS`): `{"duplicate": true, "revision": 1, "first_ack": {"stage_online": true, "delivered": true, "acked": true, "effect_ms": 0, "error": null}}`
- **fault: stale expected_revision** (`PASS`): `{"status": 409, "current_revision": 1}`
- **fault: second actor lease** (`PASS`): `{"acquire_status": 409, "acquire_body": "{'code': 'lease_held', 'message': '租约已被 gate-fault 持有', 'data': {'revision': 1, 'state': {'revision': 1, 'updated_at': 1796647214679, 'mode': 'live', 'program': {'scene': 'avatar_live', 'data': {}, 'since': 1796647214568, 'prev': []}, 'preview': {'scene': 'qa_card', 'data': {'question': 'dup?', 'asker': 'gate'}}, 'captions': {'visible': True, 'mode': 'all', 'recent': []}, 'audio': {'muted': False}", "command_status": 403}`
- **fault: stage WS drop + reconnect full state** (`PASS`): `{"offline_after_s": 0.001, "online_after_s": 0.001, "revision": 1, "program_scene": "avatar_live", "hello_had_state": true}`
- **fault: stage offline degraded accept** (`PASS`): `{"revision": 2, "ack": {"stage_online": false, "delivered": false, "acked": false, "effect_ms": null, "error": null}}`
- **fault: standby then stage close safe** (`PASS`): `{"revision": 4, "waited_s": 0.001, "program_scene": "holding", "stage_online": false}`
- **fault: app restart restores state, clears lease** (`PASS`): `{"state_path": "/tmp/show-control-gate-tt0yw6sk/show_state_b.json", "revision": 4, "program_scene": "holding", "lease_after_restart": null, "stage_reconnected_s": 0.001}`
- **fault: token enforced** (`PASS`): `{"http_without_token": 401, "http_with_token": 200, "ws_without_token": {"type": "error", "message": "invalid control token"}}`
- **preview: fake stage 5fps frames -> /api/show/frame** (`PASS`): `{"bytes": 644, "content_type": "image/jpeg", "x_frame_width": "32", "x_frame_height": "18", "x_frame_ts": "1796647216225", "state_frame": {"available": true, "ts": 1796647216225, "age_sec": 0.4, "width": 32, "height": 18}}`
- **audio: fake PCM -> monitor WS** (`PASS`): `{"messages": [{"json_type": "audio", "bytes": 925}]}`
- **control-plane command ack/effect latency** (`PASS`): `{"method": "fake-stage", "commands": 100, "ack_samples": 100, "effect_samples": 100, "acked_count": 100, "failures": [], "final_revision": 104, "ack_limit_ms": 250.0, "effect_limit_ms": 1000.0, "note": "fake stage acks immediately; effect_ms is the stage-reported apply time, not browser rendering"}`

## Completion definition

- FAIL must be 0: **1**
- Every SKIP above carries an explicit reason and is not counted as PASS.
- Raw JSON, command lines and output tails are in the artifact JSON.
