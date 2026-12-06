# Show Control Plane v1 Gate — show-control-final-20261206T103033Z

- Status: **PASS_WITH_SKIPS** (FAIL=0, SKIP=3, PASS=26)
- Started: 2026-12-06T10:30:33+00:00
- Finished: 2026-12-06T10:31:10+00:00
- Contract: `deploy/docs/SHOW-CONTROL-CONTRACT-20261206.md`
- Artifact JSON: `/root/kunyu-app/tests/baseline/gates/show-control-final-20261206T103033Z.json`

## Summary

| Check | Status | Detail |
|---|---|---|
| unit tests | PASS | 6 modules passed |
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
| browser command ack/effect latency | PASS | ack p95=2.571ms (<= 250); effect p95=0.0ms (<= 1000) |
| browser stage close -> offline | PASS | stage went offline 0.001s after the page closed |
| console frame image update | PASS | console image updated after fake stage 5fps frames |
| browser page errors | PASS | no pageerror on stage/console pages |
| fault: duplicate command_id | PASS | second request with same command_id returned duplicate=true and did not re-execute |
| fault: stale expected_revision | PASS | stale expected_revision=0 returned 409 conflict with current state revision 1 |
| fault: second actor lease | PASS | second actor cannot acquire a held lease and gets 403 lease_required without a lease |
| fault: stage WS drop + reconnect full state | PASS | stage WS drop -> offline; reconnect -> full state sync (hello + API agree) |
| fault: stage offline degraded accept | PASS | program command with stage offline is accepted, degraded=true, stage_online=false, revision advanced |
| fault: standby then stage close safe | PASS | holding/standby program survives stage close; revision stable; no panic side effect |
| fault: app restart restores state, clears lease | PASS | state restored across restart (revision=4, program=holding); lease cleared; stage reconnected |
| fault: token enforced | PASS | POST without token rejected; POST with token accepted; stage WS without token rejected |
| preview: fake stage 5fps frames -> /api/show/frame | PASS | fake stage sent 5 frames at 5fps; GET /api/show/frame returned JPEG with frame headers |
| audio: fake PCM -> monitor WS | PASS | fake stage PCM was relayed to the monitor WebSocket |
| control-plane command ack/effect latency | PASS | ack p95=2.424ms (<= 250); effect p95=0.0ms (<= 1000) |
| real media A/V (camera/mic/system audio) | SKIP | unmeasurable here: headless Chromium has no camera/mic/system-audio device and the isolated app starts no WebRTC/render pipeline; real devices were not exercised |
| real 90-minute rehearsal | SKIP | not run: the gate budget is <5 minutes and no real 90-minute meeting was executed; this must be done in the operator rehearsal |
| TTS/render hardware latency | SKIP | not run: the isolated show server mounts no TTS/render/ASR pipeline and no NPU/GPU service was touched; measured hardware latency is out of scope for this control-plane gate |

## Latency (actual measurements)

| Check | Status | Ack p50 / p95 | Effect p50 / p95 | Samples |
|---|---|---|---|---|
| browser command ack/effect latency | PASS | 1.714 / 2.571 ms | 0.0 / 0.0 ms | 100 / 100 |
| control-plane command ack/effect latency | PASS | 1.713 / 2.424 ms | 0.0 / 0.0 ms | 100 / 100 |

## SKIP reasons (explicit, not PASS)

- **real media A/V (camera/mic/system audio)**: unmeasurable here: headless Chromium has no camera/mic/system-audio device and the isolated app starts no WebRTC/render pipeline; real devices were not exercised
- **real 90-minute rehearsal**: not run: the gate budget is <5 minutes and no real 90-minute meeting was executed; this must be done in the operator rehearsal
- **TTS/render hardware latency**: not run: the isolated show server mounts no TTS/render/ASR pipeline and no NPU/GPU service was touched; measured hardware latency is out of scope for this control-plane gate

## Command evidence (unit tests)

| Module | Status | Ran | Skipped | Time (s) | Reason | Command |
|---|---|---|---|---|---|---|
| tests.test_show_state | PASS | 23 | 0 | 8.669 |  | `/root/kunyu-app/venv/bin/python -m unittest tests.test_show_state` |
| tests.test_show_routes | PASS | 20 | 0 | 3.486 |  | `/root/kunyu-app/venv/bin/python -m unittest tests.test_show_routes` |
| tests.test_show_control_gate | PASS | 47 | 0 | 0.092 |  | `/root/kunyu-app/venv/bin/python -m unittest tests.test_show_control_gate` |
| tests.test_control_routes | PASS | 11 | 0 | 0.446 |  | `/root/kunyu-app/venv/bin/python -m unittest tests.test_control_routes` |
| tests.test_index_client_experience | PASS | 3 | 0 | 7.801 |  | `/root/kunyu-app/venv/bin/python -m unittest tests.test_index_client_experience` |
| tests.test_host_webrtc_client | PASS | 3 | 0 | 4.42 |  | `/root/kunyu-app/venv/bin/python -m unittest tests.test_host_webrtc_client` |

### tests.test_show_state output tail

```text
Executing <Task pending name='Task-1' coro=<IsolatedAsyncioTestCase._asyncioLoopRunner() running at /usr/lib/python3.10/unittest/async_case.py:95> wait_for=<Future pending cb=[Task.task_wakeup()] created at /usr/lib/python3.10/asyncio/base_events.py:429> created at /usr/lib/python3.10/unittest/async_case.py:117> took 8.356 seconds
.......................
----------------------------------------------------------------------
Ran 23 tests in 8.485s

OK
```

### tests.test_show_routes output tail

```text
Executing <Task pending name='Task-10' coro=<RequestHandler._handle_request() running at /usr/local/lib/python3.10/dist-packages/aiohttp/web_protocol.py:577> wait_for=<Future pending cb=[_chain_future.<locals>._call_check_cancel() at /usr/lib/python3.10/asyncio/futures.py:385, Task.task_wakeup()] created at /usr/lib/python3.10/asyncio/base_events.py:429> cb=[Task.task_wakeup()] created at /usr/local/lib/python3.10/dist-packages/aiohttp/web_protocol.py:684> took 0.123 seconds
....................
----------------------------------------------------------------------
Ran 20 tests in 3.268s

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
Ran 11 tests in 0.262s

OK
```

### tests.test_index_client_experience output tail

```text
.127.0.0.1 - - [06/Dec/2026 10:30:46] "GET /index.html HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:46] "GET /assets/theme.js HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:46] "GET /assets/js/caption-text.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:46] "GET /assets/kutai-logo-white.png HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:46] "GET /assets/theme.css HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:46] code 404, message File not found
127.0.0.1 - - [06/Dec/2026 10:30:46] code 404, message File not found
127.0.0.1 - - [06/Dec/2026 10:30:46] "GET /api/host/voices HTTP/1.1" 404 -
127.0.0.1 - - [06/Dec/2026 10:30:46] "GET /api/admin/config HTTP/1.1" 404 -
127.0.0.1 - - [06/Dec/2026 10:30:46] code 404, message File not found
127.0.0.1 - - [06/Dec/2026 10:30:46] "GET /api/show/state HTTP/1.1" 404 -
127.0.0.1 - - [06/Dec/2026 10:30:47] "GET /assets/js/stage-control.js?v=20261206b HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:47] code 404, message File not found
127.0.0.1 - - [06/Dec/2026 10:30:47] "GET /api/control/ws?role=stage&page=index HTTP/1.1" 404 -
127.0.0.1 - - [06/Dec/2026 10:30:48] code 404, message File not found
127.0.0.1 - - [06/Dec/2026 10:30:48] "GET /api/control/ws?role=stage&page=index HTTP/1.1" 404 -
127.0.0.1 - - [06/Dec/2026 10:30:48] "GET /index.html HTTP/1.1" 304 -
127.0.0.1 - - [06/Dec/2026 10:30:48] code 404, message File not found
127.0.0.1 - - [06/Dec/2026 10:30:48] "GET /api/host/voices HTTP/1.1" 404 -
127.0.0.1 - - [06/Dec/2026 10:30:48] code 404, message File not found
127.0.0.1 - - [06/Dec/2026 10:30:48] code 404, message File not found
127.0.0.1 - - [06/Dec/2026 10:30:48] "GET /api/admin/config HTTP/1.1" 404 -
127.0.0.1 - - [06/Dec/2026 10:30:48] "GET /api/show/state HTTP/1.1" 404 -
127.0.0.1 - - [06/Dec/2026 10:30:48] code 404, message File not found
127.0.0.1 - - [06/Dec/2026 10:30:48] "GET /api/control/ws?role=stage&page=index HTTP/1.1" 404 -
.127.0.0.1 - - [06/Dec/2026 10:30:49] "GET /index.html HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:49] "GET /assets/js/caption-text.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:49] "GET /assets/kutai-logo-white.png HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:49] "GET /assets/theme.css HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:49] "GET /assets/theme.js HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:49] code 404, message File not found
127.0.0.1 - - [06/Dec/2026 10:30:49] code 404, message File not found
127.0.0.1 - - [06/Dec/2026 10:30:49] "GET /api/host/voices HTTP/1.1" 404 -
127.0.0.1 - - [06/Dec/2026 10:30:49] "GET /api/admin/config HTTP/1.1" 404 -
127.0.0.1 - - [06/Dec/2026 10:30:49] code 404, message File not found
127.0.0.1 - - [06/Dec/2026 10:30:49] "GET /api/show/state HTTP/1.1" 404 -
127.0.0.1 - - [06/Dec/2026 10:30:49] "GET /assets/js/stage-control.js?v=20261206b HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:49] code 404, message File not found
127.0.0.1 - - [06/Dec/2026 10:30:49] "GET /api/control/ws?role=stage&page=index HTTP/1.1" 404 -
127.0.0.1 - - [06/Dec/2026 10:30:50] code 404, message File not found
127.0.0.1 - - [06/Dec/2026 10:30:50] "GET /api/control/ws?role=stage&page=index HTTP/1.1" 404 -
127.0.0.1 - - [06/Dec/2026 10:30:52] code 404, message File not found
127.0.0.1 - - [06/Dec/2026 10:30:52] "GET /api/control/ws?role=stage&page=index HTTP/1.1" 404 -
.
----------------------------------------------------------------------
Ran 3 tests in 7.710s

OK
```

### tests.test_host_webrtc_client output tail

```text
127.0.0.1 - - [06/Dec/2026 10:30:54] "GET /host.html HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:54] "GET /assets/kutai-logo-white.png HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:54] "GET /assets/minutes-doc.css HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:54] "GET /assets/kutai-logo.png HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:54] "GET /assets/theme.js HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:54] "GET /assets/theme.css HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:54] "GET /assets/js/caption-text.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:54] "GET /assets/js/voiceprint.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:54] "GET /baseline/player.js HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:54] "GET /assets/minutes-doc.js HTTP/1.1" 200 -
.127.0.0.1 - - [06/Dec/2026 10:30:55] "GET /host.html HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:55] "GET /assets/theme.js HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:55] "GET /assets/kutai-logo.png HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:55] "GET /assets/minutes-doc.css HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:55] "GET /assets/theme.css HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:55] "GET /assets/kutai-logo-white.png HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:55] "GET /assets/js/caption-text.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:55] "GET /assets/js/voiceprint.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:55] "GET /assets/minutes-doc.js HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:55] "GET /baseline/player.js HTTP/1.1" 200 -
.127.0.0.1 - - [06/Dec/2026 10:30:56] "GET /host.html HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:56] "GET /assets/minutes-doc.css HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:56] "GET /assets/theme.js HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:56] "GET /assets/theme.css HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:56] "GET /assets/kutai-logo.png HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:56] "GET /assets/kutai-logo-white.png HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:56] "GET /assets/js/caption-text.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:56] "GET /assets/js/voiceprint.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:56] "GET /assets/minutes-doc.js HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:30:56] "GET /baseline/player.js HTTP/1.1" 200 -
.
----------------------------------------------------------------------
Ran 3 tests in 4.327s

OK
```

## Fault / browser evidence


## Completion definition

- FAIL must be 0: **0**
- Every SKIP above carries an explicit reason and is not counted as PASS.
- Raw JSON, command lines and output tails are in the artifact JSON.
