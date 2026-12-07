# Show Control Plane v1 Gate — PLAYBACK-GATE-MAIN-NOBROWSER-20261207

- Status: **PASS_WITH_SKIPS** (FAIL=0, SKIP=12, PASS=17)
- Started: 2026-12-07T00:44:00+00:00
- Finished: 2026-12-07T00:44:27+00:00
- Contract: `deploy/docs/SHOW-CONTROL-CONTRACT-20261206.md`
- Artifact JSON: `/root/kunyu-app/tests/baseline/gates/PLAYBACK-GATE-MAIN-NOBROWSER-20261207.json`

## Summary

| Check | Status | Detail |
|---|---|---|
| unit tests | PASS | 6 modules passed |
| show state 10k random invariants | PASS | test_show_state passed and source contains 10,000 + random sequence coverage |
| stage DOM contract (index.html) | PASS | all 18 required DOM ids present |
| console static contract | PASS | console uses /api/show/* and has no /offer or RTCPeerConnection |
| isolated app /api/show/state | PASS | state shape and Cache-Control: no-store verified |
| contract endpoints preflight/audit | PASS | preflight endpoint returned status=NO-GO with 7 checks (NO-GO is expected in the media-less isolated app); audit returned 0 items |
| browser stage registration | SKIP | disabled by --no-browser |
| browser console stage online | SKIP | disabled by --no-browser |
| browser program preview/take DOM | SKIP | disabled by --no-browser |
| browser panic/recover | SKIP | disabled by --no-browser |
| browser rollback | SKIP | disabled by --no-browser |
| browser command ack/effect latency | SKIP | disabled by --no-browser |
| browser stage close -> offline | SKIP | disabled by --no-browser |
| browser page errors | SKIP | disabled by --no-browser |
| console frame image update | SKIP | disabled by --no-browser |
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
| control-plane command ack/effect latency | PASS | ack p95=2.826ms (<= 250); effect p95=0.0ms (<= 1000) |
| real media A/V (camera/mic/system audio) | SKIP | unmeasurable here: headless Chromium has no camera/mic/system-audio device and the isolated app starts no WebRTC/render pipeline; real devices were not exercised |
| real 90-minute rehearsal | SKIP | not run: the gate budget is <5 minutes and no real 90-minute meeting was executed; this must be done in the operator rehearsal |
| TTS/render hardware latency | SKIP | not run: the isolated show server mounts no TTS/render/ASR pipeline and no NPU/GPU service was touched; measured hardware latency is out of scope for this control-plane gate |

## Latency (actual measurements)

| Check | Status | Ack p50 / p95 | Effect p50 / p95 | Samples |
|---|---|---|---|---|
| control-plane command ack/effect latency | PASS | 1.756 / 2.826 ms | 0.0 / 0.0 ms | 100 / 100 |

## SKIP reasons (explicit, not PASS)

- **browser stage registration**: disabled by --no-browser
- **browser console stage online**: disabled by --no-browser
- **browser program preview/take DOM**: disabled by --no-browser
- **browser panic/recover**: disabled by --no-browser
- **browser rollback**: disabled by --no-browser
- **browser command ack/effect latency**: disabled by --no-browser
- **browser stage close -> offline**: disabled by --no-browser
- **browser page errors**: disabled by --no-browser
- **console frame image update**: disabled by --no-browser
- **real media A/V (camera/mic/system audio)**: unmeasurable here: headless Chromium has no camera/mic/system-audio device and the isolated app starts no WebRTC/render pipeline; real devices were not exercised
- **real 90-minute rehearsal**: not run: the gate budget is <5 minutes and no real 90-minute meeting was executed; this must be done in the operator rehearsal
- **TTS/render hardware latency**: not run: the isolated show server mounts no TTS/render/ASR pipeline and no NPU/GPU service was touched; measured hardware latency is out of scope for this control-plane gate

## Command evidence (unit tests)

| Module | Status | Ran | Skipped | Time (s) | Reason | Command |
|---|---|---|---|---|---|---|
| tests.test_show_state | PASS | 24 | 0 | 7.778 |  | `/root/kunyu-app/venv/bin/python -m unittest tests.test_show_state` |
| tests.test_show_routes | PASS | 21 | 0 | 3.601 |  | `/root/kunyu-app/venv/bin/python -m unittest tests.test_show_routes` |
| tests.test_show_control_gate | PASS | 47 | 0 | 0.092 |  | `/root/kunyu-app/venv/bin/python -m unittest tests.test_show_control_gate` |
| tests.test_control_routes | PASS | 11 | 0 | 0.463 |  | `/root/kunyu-app/venv/bin/python -m unittest tests.test_control_routes` |
| tests.test_index_client_experience | PASS | 3 | 0 | 7.722 |  | `/root/kunyu-app/venv/bin/python -m unittest tests.test_index_client_experience` |
| tests.test_host_webrtc_client | PASS | 3 | 0 | 4.901 |  | `/root/kunyu-app/venv/bin/python -m unittest tests.test_host_webrtc_client` |

### tests.test_show_state output tail

```text
Executing <Task pending name='Task-1' coro=<IsolatedAsyncioTestCase._asyncioLoopRunner() running at /usr/lib/python3.10/unittest/async_case.py:95> wait_for=<Future pending cb=[Task.task_wakeup()] created at /usr/lib/python3.10/asyncio/base_events.py:429> created at /usr/lib/python3.10/unittest/async_case.py:117> took 7.449 seconds
........................
----------------------------------------------------------------------
Ran 24 tests in 7.583s

OK
```

### tests.test_show_routes output tail

```text
.Executing <Task pending name='Task-13' coro=<RequestHandler._handle_request() running at /usr/local/lib/python3.10/dist-packages/aiohttp/web_protocol.py:577> wait_for=<Future pending cb=[_chain_future.<locals>._call_check_cancel() at /usr/lib/python3.10/asyncio/futures.py:385, Task.task_wakeup()] created at /usr/lib/python3.10/asyncio/base_events.py:429> cb=[Task.task_wakeup()] created at /usr/local/lib/python3.10/dist-packages/aiohttp/web_protocol.py:684> took 0.137 seconds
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
Ran 11 tests in 0.266s

OK
```

### tests.test_index_client_experience output tail

```text
.127.0.0.1 - - [07/Dec/2026 00:44:12] "GET /index.html HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:12] "GET /assets/theme.css HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:12] "GET /assets/theme.js HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:12] "GET /assets/kutai-logo.png HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:12] "GET /assets/kutai-logo-white.png HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:12] "GET /assets/js/caption-text.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:12] code 404, message File not found
127.0.0.1 - - [07/Dec/2026 00:44:12] code 404, message File not found
127.0.0.1 - - [07/Dec/2026 00:44:12] "GET /api/host/voices HTTP/1.1" 404 -
127.0.0.1 - - [07/Dec/2026 00:44:12] "GET /api/admin/config HTTP/1.1" 404 -
127.0.0.1 - - [07/Dec/2026 00:44:12] code 404, message File not found
127.0.0.1 - - [07/Dec/2026 00:44:12] "GET /api/show/state HTTP/1.1" 404 -
127.0.0.1 - - [07/Dec/2026 00:44:12] "GET /assets/js/stage-control.js?v=20261206b HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:12] code 404, message File not found
127.0.0.1 - - [07/Dec/2026 00:44:12] "GET /api/control/ws?role=stage&page=index HTTP/1.1" 404 -
127.0.0.1 - - [07/Dec/2026 00:44:13] code 404, message File not found
127.0.0.1 - - [07/Dec/2026 00:44:13] "GET /api/control/ws?role=stage&page=index HTTP/1.1" 404 -
127.0.0.1 - - [07/Dec/2026 00:44:13] "GET /index.html HTTP/1.1" 304 -
127.0.0.1 - - [07/Dec/2026 00:44:13] code 404, message File not found
127.0.0.1 - - [07/Dec/2026 00:44:13] "GET /api/host/voices HTTP/1.1" 404 -
127.0.0.1 - - [07/Dec/2026 00:44:13] code 404, message File not found
127.0.0.1 - - [07/Dec/2026 00:44:13] "GET /api/admin/config HTTP/1.1" 404 -
127.0.0.1 - - [07/Dec/2026 00:44:13] code 404, message File not found
127.0.0.1 - - [07/Dec/2026 00:44:13] "GET /api/show/state HTTP/1.1" 404 -
127.0.0.1 - - [07/Dec/2026 00:44:13] code 404, message File not found
127.0.0.1 - - [07/Dec/2026 00:44:13] "GET /api/control/ws?role=stage&page=index HTTP/1.1" 404 -
.127.0.0.1 - - [07/Dec/2026 00:44:15] "GET /index.html HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:15] "GET /assets/theme.css HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:15] "GET /assets/kutai-logo.png HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:15] "GET /assets/kutai-logo-white.png HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:15] "GET /assets/theme.js HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:15] "GET /assets/js/caption-text.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:15] code 404, message File not found
127.0.0.1 - - [07/Dec/2026 00:44:15] code 404, message File not found
127.0.0.1 - - [07/Dec/2026 00:44:15] "GET /api/host/voices HTTP/1.1" 404 -
127.0.0.1 - - [07/Dec/2026 00:44:15] "GET /api/admin/config HTTP/1.1" 404 -
127.0.0.1 - - [07/Dec/2026 00:44:15] code 404, message File not found
127.0.0.1 - - [07/Dec/2026 00:44:15] "GET /api/show/state HTTP/1.1" 404 -
127.0.0.1 - - [07/Dec/2026 00:44:15] "GET /assets/js/stage-control.js?v=20261206b HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:15] code 404, message File not found
127.0.0.1 - - [07/Dec/2026 00:44:15] "GET /api/control/ws?role=stage&page=index HTTP/1.1" 404 -
127.0.0.1 - - [07/Dec/2026 00:44:16] code 404, message File not found
127.0.0.1 - - [07/Dec/2026 00:44:16] "GET /api/control/ws?role=stage&page=index HTTP/1.1" 404 -
127.0.0.1 - - [07/Dec/2026 00:44:18] code 404, message File not found
127.0.0.1 - - [07/Dec/2026 00:44:18] "GET /api/control/ws?role=stage&page=index HTTP/1.1" 404 -
.
----------------------------------------------------------------------
Ran 3 tests in 7.629s

OK
```

### tests.test_host_webrtc_client output tail

```text
127.0.0.1 - - [07/Dec/2026 00:44:20] "GET /host.html HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:20] "GET /assets/kutai-logo.png HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:20] "GET /assets/theme.css HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:20] "GET /assets/minutes-doc.css HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:20] "GET /assets/kutai-logo-white.png HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:20] "GET /assets/theme.js HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:20] "GET /assets/js/caption-text.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:20] "GET /assets/js/voiceprint.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:20] "GET /assets/minutes-doc.js HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:20] "GET /baseline/player.js HTTP/1.1" 200 -
.127.0.0.1 - - [07/Dec/2026 00:44:21] "GET /host.html HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:21] "GET /assets/theme.css HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:21] "GET /assets/minutes-doc.css HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:21] "GET /assets/theme.js HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:21] "GET /assets/kutai-logo-white.png HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:21] "GET /assets/kutai-logo.png HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:21] "GET /assets/js/caption-text.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:21] "GET /assets/js/voiceprint.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:21] "GET /assets/minutes-doc.js HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:21] "GET /baseline/player.js HTTP/1.1" 200 -
.127.0.0.1 - - [07/Dec/2026 00:44:22] "GET /host.html HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:22] "GET /assets/theme.js HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:22] "GET /assets/minutes-doc.css HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:22] "GET /assets/kutai-logo-white.png HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:22] "GET /assets/theme.css HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:22] "GET /assets/kutai-logo.png HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:22] "GET /assets/js/caption-text.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:22] "GET /assets/js/voiceprint.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:22] "GET /assets/minutes-doc.js HTTP/1.1" 200 -
127.0.0.1 - - [07/Dec/2026 00:44:22] "GET /baseline/player.js HTTP/1.1" 200 -
.
----------------------------------------------------------------------
Ran 3 tests in 4.807s

OK
```

## Check evidence

- **unit tests** (`PASS`): `{"required": ["tests.test_show_state", "tests.test_show_routes", "tests.test_show_control_gate", "tests.test_control_routes", "tests.test_index_client_experience", "tests.test_host_webrtc_client"], "missing_modules": [], "command": "/root/kunyu-app/venv/bin/python -m unittest tests.test_show_state /root/kunyu-app/venv/bin/python -m unittest tests.test_show_routes /root/kunyu-app/venv/bin/python -m unittest tests.test_show_control_gate /root/kunyu-app/venv/bin/python -m unittest tests.test_control_routes /root/kunyu-app/venv/bin/python -m unittest tests.test_index_client_experience /root/kunyu-app/venv/bin/python -m unittest tests.test_host_webrtc_client"}`
- **show state 10k random invariants** (`PASS`): `{"source": "/root/kunyu-app/tests/test_show_state.py", "has_10k_literal": true, "has_random": true, "module_status": "PASS", "module_ran": 24}`
- **stage DOM contract (index.html)** (`PASS`): `{"required_ids": 18}`
- **console static contract** (`PASS`): `{"show_wired": true, "uses_offer": false, "uses_rtcpeerconnection": false}`
- **isolated app /api/show/state** (`PASS`): `{"revision": 0, "program_scene": "avatar_live", "cache_control": "no-store", "port": 18031}`
- **contract endpoints preflight/audit** (`PASS`): `{"preflight_status": "NO-GO", "preflight_checks": 7, "audit_items": 0}`
- **fault: duplicate command_id** (`PASS`): `{"duplicate": true, "revision": 1, "first_ack": {"stage_online": true, "delivered": true, "acked": true, "effect_ms": 0, "error": null}}`
- **fault: stale expected_revision** (`PASS`): `{"status": 409, "current_revision": 1}`
- **fault: second actor lease** (`PASS`): `{"acquire_status": 409, "acquire_body": "{'code': 'lease_held', 'message': '租约已被 gate-fault 持有', 'data': {'revision': 1, 'state': {'revision': 1, 'updated_at': 1796604265434, 'mode': 'live', 'program': {'scene': 'avatar_live', 'data': {}, 'since': 1796604265261, 'prev': []}, 'preview': {'scene': 'qa_card', 'data': {'question': 'dup?', 'asker': 'gate'}}, 'captions': {'visible': True, 'mode': 'all', 'recent': []}, 'audio': {'muted': False}", "command_status": 403}`
- **fault: stage WS drop + reconnect full state** (`PASS`): `{"offline_after_s": 0.001, "online_after_s": 0.001, "revision": 1, "program_scene": "avatar_live", "hello_had_state": true}`
- **fault: stage offline degraded accept** (`PASS`): `{"revision": 2, "ack": {"stage_online": false, "delivered": false, "acked": false, "effect_ms": null, "error": null}}`
- **fault: standby then stage close safe** (`PASS`): `{"revision": 4, "waited_s": 0.001, "program_scene": "holding", "stage_online": false}`
- **fault: app restart restores state, clears lease** (`PASS`): `{"state_path": "/tmp/show-control-gate-u9hgqcc3/show_state_b.json", "revision": 4, "program_scene": "holding", "lease_after_restart": null, "stage_reconnected_s": 0.001}`
- **fault: token enforced** (`PASS`): `{"http_without_token": 401, "http_with_token": 200, "ws_without_token": {"type": "error", "message": "invalid control token"}}`
- **preview: fake stage 5fps frames -> /api/show/frame** (`PASS`): `{"bytes": 644, "content_type": "image/jpeg", "x_frame_width": "32", "x_frame_height": "18", "x_frame_ts": "1796604267012", "state_frame": {"available": true, "ts": 1796604267012, "age_sec": 0.4, "width": 32, "height": 18}}`
- **audio: fake PCM -> monitor WS** (`PASS`): `{"messages": [{"json_type": "audio", "bytes": 925}]}`
- **control-plane command ack/effect latency** (`PASS`): `{"method": "fake-stage", "commands": 100, "ack_samples": 100, "effect_samples": 100, "acked_count": 100, "failures": [], "final_revision": 104, "ack_limit_ms": 250.0, "effect_limit_ms": 1000.0, "note": "fake stage acks immediately; effect_ms is the stage-reported apply time, not browser rendering"}`

## Completion definition

- FAIL must be 0: **0**
- Every SKIP above carries an explicit reason and is not counted as PASS.
- Raw JSON, command lines and output tails are in the artifact JSON.
