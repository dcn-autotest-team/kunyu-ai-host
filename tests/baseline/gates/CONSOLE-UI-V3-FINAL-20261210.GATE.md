# Show Control Plane v1 Gate — CONSOLE-UI-V3-FINAL-20261210

- Status: **PASS_WITH_SKIPS** (FAIL=0, SKIP=3, PASS=26)
- Started: 2026-12-10T07:33:19+00:00
- Finished: 2026-12-10T07:35:15+00:00
- Contract: `deploy/docs/SHOW-CONTROL-CONTRACT-20261206.md`
- Artifact JSON: `/root/kunyu-app/tests/baseline/gates/CONSOLE-UI-V3-FINAL-20261210.json`

## Summary

| Check | Status | Detail |
|---|---|---|
| unit tests | PASS | 10 modules passed |
| show state 10k random invariants | PASS | test_show_state passed and source contains 10,000 + random sequence coverage |
| stage DOM contract (index.html) | PASS | all 16 required DOM ids present |
| console static contract | PASS | programme selectors present; console uses /api/show/* and has no /offer or RTCPeerConnection |
| isolated app /api/show/state | PASS | state shape and Cache-Control: no-store verified |
| contract endpoints preflight/audit | PASS | preflight endpoint returned status=NO-GO with 7 checks (NO-GO is expected in the media-less isolated app); audit returned 0 items |
| browser stage registration | PASS | stage online after 0.001s (show-agent loaded by page) |
| browser console stage online | PASS | console shows stage online |
| browser program preview/take DOM | PASS | preview_set + take applied qa_card on stage DOM |
| browser rollback | PASS | rollback -> avatar_live, stage DOM matched |
| browser panic/recover | PASS | panic -> holding/muted/captions off, recover -> avatar_live/unmuted/captions on; stage DOM matched |
| browser command ack/effect latency | PASS | ack p95=2.253ms (<= 250); effect p95=0.0ms (<= 1000) |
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
| control-plane command ack/effect latency | PASS | ack p95=2.634ms (<= 250); effect p95=0.0ms (<= 1000) |
| real media A/V (camera/mic/system audio) | SKIP | unmeasurable here: headless Chromium has no camera/mic/system-audio device and the isolated app starts no WebRTC/render pipeline; real devices were not exercised |
| real 90-minute rehearsal | SKIP | not run: the gate budget is <5 minutes and no real 90-minute meeting was executed; this must be done in the operator rehearsal |
| TTS/render hardware latency | SKIP | not run: the isolated show server mounts no TTS/render/ASR pipeline and no NPU/GPU service was touched; measured hardware latency is out of scope for this control-plane gate |

## Latency (actual measurements)

| Check | Status | Ack p50 / p95 | Effect p50 / p95 | Samples |
|---|---|---|---|---|
| browser command ack/effect latency | PASS | 1.826 / 2.253 ms | 0.0 / 0.0 ms | 100 / 100 |
| control-plane command ack/effect latency | PASS | 1.792 / 2.634 ms | 0.0 / 0.0 ms | 100 / 100 |

## SKIP reasons (explicit, not PASS)

- **real media A/V (camera/mic/system audio)**: unmeasurable here: headless Chromium has no camera/mic/system-audio device and the isolated app starts no WebRTC/render pipeline; real devices were not exercised
- **real 90-minute rehearsal**: not run: the gate budget is <5 minutes and no real 90-minute meeting was executed; this must be done in the operator rehearsal
- **TTS/render hardware latency**: not run: the isolated show server mounts no TTS/render/ASR pipeline and no NPU/GPU service was touched; measured hardware latency is out of scope for this control-plane gate

## Command evidence (unit tests)

| Module | Status | Ran | Skipped | Time (s) | Reason | Command |
|---|---|---|---|---|---|---|
| tests.test_show_state | PASS | 31 | 0 | 7.872 |  | `/root/kunyu-app/venv/bin/python -m unittest tests.test_show_state` |
| tests.test_show_routes | PASS | 27 | 0 | 5.596 |  | `/root/kunyu-app/venv/bin/python -m unittest tests.test_show_routes` |
| tests.test_show_control_gate | PASS | 48 | 0 | 0.096 |  | `/root/kunyu-app/venv/bin/python -m unittest tests.test_show_control_gate` |
| tests.test_control_routes | PASS | 11 | 0 | 0.451 |  | `/root/kunyu-app/venv/bin/python -m unittest tests.test_control_routes` |
| tests.test_console_programme | PASS | 3 | 0 | 4.249 |  | `/root/kunyu-app/venv/bin/python -m unittest tests.test_console_programme` |
| tests.test_console_director | PASS | 8 | 0 | 14.703 |  | `/root/kunyu-app/venv/bin/python -m unittest tests.test_console_director` |
| tests.test_console_practice | PASS | 4 | 0 | 13.063 |  | `/root/kunyu-app/venv/bin/python -m unittest tests.test_console_practice` |
| tests.test_console_spotlight | PASS | 6 | 0 | 10.671 |  | `/root/kunyu-app/venv/bin/python -m unittest tests.test_console_spotlight` |
| tests.test_index_client_experience | PASS | 10 | 0 | 42.967 |  | `/root/kunyu-app/venv/bin/python -m unittest tests.test_index_client_experience` |
| tests.test_host_webrtc_client | PASS | 3 | 0 | 5.054 |  | `/root/kunyu-app/venv/bin/python -m unittest tests.test_host_webrtc_client` |

### tests.test_show_state output tail

```text
Executing <Task pending name='Task-1' coro=<IsolatedAsyncioTestCase._asyncioLoopRunner() running at /usr/lib/python3.10/unittest/async_case.py:95> wait_for=<Future pending cb=[Task.task_wakeup()] created at /usr/lib/python3.10/asyncio/base_events.py:429> created at /usr/lib/python3.10/unittest/async_case.py:117> took 7.547 seconds
...............................
----------------------------------------------------------------------
Ran 31 tests in 7.699s

OK
```

### tests.test_show_routes output tail

```text
.Executing <Task pending name='Task-13' coro=<RequestHandler._handle_request() running at /usr/local/lib/python3.10/dist-packages/aiohttp/web_protocol.py:577> wait_for=<Future pending cb=[_chain_future.<locals>._call_check_cancel() at /usr/lib/python3.10/asyncio/futures.py:385, Task.task_wakeup()] created at /usr/lib/python3.10/asyncio/base_events.py:429> cb=[Task.task_wakeup()] created at /usr/local/lib/python3.10/dist-packages/aiohttp/web_protocol.py:684> took 0.130 seconds
..........................
----------------------------------------------------------------------
Ran 27 tests in 5.377s

OK
```

### tests.test_show_control_gate output tail

```text
................................................
----------------------------------------------------------------------
Ran 48 tests in 0.006s

OK
```

### tests.test_control_routes output tail

```text
...........
----------------------------------------------------------------------
Ran 11 tests in 0.264s

OK
```

### tests.test_console_programme output tail

```text
0/Dec/2026 07:33:33] "GET /assets/theme.js HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:33] "GET /assets/kutai-logo-white.png HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:33] "GET /assets/kutai-logo.png HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:33] "GET /vendor/markdown-it/15.0.3/markdown-it.umd.min.js HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:33] "GET /assets/js/stage-sidebar.js?v=20261208c HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:33] "GET /assets/console-materials.js?v=20261209-materials-1 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:33] "GET /assets/console.js?v=20261210-decks2 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:33] "GET /assets/js/presentation-desk.js HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:33] "GET /assets/js/meeting-agenda-entry.js?v=handoff2 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:33] "GET /assets/ui-actions.svg?v=2 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:33] "GET /assets/ui-actions.svg HTTP/1.1" 200 -
.127.0.0.1 - - [10/Dec/2026 07:33:35] "GET /console.html?actor=director HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:35] "GET /assets/meeting-agenda-entry.css?v=1 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:35] "GET /assets/console.css?v=20261210-v3-skin-1 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:35] "GET /assets/theme.css HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:35] "GET /assets/deck-desk.css HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:35] "GET /assets/kutai-logo-white.png HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:35] "GET /assets/theme.js HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:35] "GET /assets/kutai-logo.png HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:35] "GET /vendor/markdown-it/15.0.3/markdown-it.umd.min.js HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:35] "GET /assets/js/stage-sidebar.js?v=20261208c HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:35] "GET /assets/console-materials.js?v=20261209-materials-1 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:35] "GET /assets/js/presentation-desk.js HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:35] "GET /assets/console.js?v=20261210-decks2 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:35] "GET /assets/js/meeting-agenda-entry.js?v=handoff2 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:35] "GET /assets/ui-actions.svg?v=2 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:35] "GET /assets/ui-actions.svg HTTP/1.1" 200 -
.127.0.0.1 - - [10/Dec/2026 07:33:36] "GET /console.html?actor=director HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:36] "GET /assets/theme.css HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:36] "GET /assets/console.css?v=20261210-v3-skin-1 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:36] "GET /assets/deck-desk.css HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:36] "GET /assets/theme.js HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:36] "GET /assets/meeting-agenda-entry.css?v=1 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:36] "GET /assets/kutai-logo-white.png HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:36] "GET /assets/kutai-logo.png HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:36] "GET /vendor/markdown-it/15.0.3/markdown-it.umd.min.js HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:36] "GET /assets/js/stage-sidebar.js?v=20261208c HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:36] "GET /assets/console-materials.js?v=20261209-materials-1 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:36] "GET /assets/js/presentation-desk.js HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:36] "GET /assets/console.js?v=20261210-decks2 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:36] "GET /assets/js/meeting-agenda-entry.js?v=handoff2 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:36] "GET /assets/ui-actions.svg?v=2 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:33:36] "GET /assets/ui-actions.svg HTTP/1.1" 200 -
.
----------------------------------------------------------------------
Ran 3 tests in 4.101s

OK
```

### tests.test_console_director output tail

```text
✔ reference is opt-in, never steals focus or sends commands, and retains workspace mode (7.380969ms)
✔ reference is usable without browser storage; emergency controls remain available (2.829802ms)
✔ editing B while preview A exists cannot TAKE A, including a direct activation (2.064122ms)
✔ slow preview reply never overwrites a newer edit; applying again enables the correct TAKE (5.792954ms)
✔ offline cannot TAKE; failed clear keeps drawer open; delayed ACK is not presented as applied (4.024516ms)
✔ graphic drawer and PGM tally require current stage receipt; distinguish offline, stale and obscured (2.178741ms)
ℹ tests 6
ℹ suites 0
ℹ pass 6
ℹ fail 0
ℹ cancelled 0
ℹ skipped 0
ℹ todo 0
ℹ duration_ms 78.955202

........
----------------------------------------------------------------------
Ran 8 tests in 14.552s

OK
```

### tests.test_console_practice output tail

```text
....
----------------------------------------------------------------------
Ran 4 tests in 12.904s

OK
```

### tests.test_console_spotlight output tail

```text
......
----------------------------------------------------------------------
Ran 6 tests in 10.521s

OK
```

### tests.test_index_client_experience output tail

```text
- - [10/Dec/2026 07:34:52] "GET /assets/templates/stage-covers/cover-1.webp HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:34:52] "GET /assets/templates/stage-covers/cover-3.webp HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:34:52] "GET /assets/templates/stage-covers/cover-2.webp HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:34:52] code 404, message File not found
127.0.0.1 - - [10/Dec/2026 07:34:52] "GET /api/show/state HTTP/1.1" 404 -
127.0.0.1 - - [10/Dec/2026 07:34:52] code 404, message File not found
127.0.0.1 - - [10/Dec/2026 07:34:52] "GET /api/stage/covers HTTP/1.1" 404 -
127.0.0.1 - - [10/Dec/2026 07:34:52] "GET /assets/js/stage-control.js?v=20261209-listen-1 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:34:52] code 404, message File not found
127.0.0.1 - - [10/Dec/2026 07:34:52] "GET /api/control/ws?role=stage&page=index HTTP/1.1" 404 -
127.0.0.1 - - [10/Dec/2026 07:34:53] code 404, message File not found
127.0.0.1 - - [10/Dec/2026 07:34:53] "GET /api/programme HTTP/1.1" 404 -
127.0.0.1 - - [10/Dec/2026 07:34:53] code 404, message File not found
127.0.0.1 - - [10/Dec/2026 07:34:53] "GET /api/admin/sessions HTTP/1.1" 404 -
127.0.0.1 - - [10/Dec/2026 07:34:53] code 404, message File not found
127.0.0.1 - - [10/Dec/2026 07:34:53] "GET /api/control/ws?role=stage&page=index HTTP/1.1" 404 -
.127.0.0.1 - - [10/Dec/2026 07:34:54] "GET /index.html HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:34:54] "GET /assets/theme.css?v=20261210-t1 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:34:54] "GET /assets/stage-sidebar.css?v=20261208c HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:34:54] "GET /assets/js/stage-cover-url.js HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:34:54] "GET /assets/kutai-logo.png HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:34:54] "GET /assets/theme.js?v=20261210-t1 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:34:54] "GET /assets/kutai-logo-white.png HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:34:54] "GET /assets/js/caption-text.js?v=20261209-captions-3 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:34:54] "GET /assets/js/stage-https-media.js?v=1 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:34:54] "GET /vendor/markdown-it/15.0.3/markdown-it.umd.min.js HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:34:54] "GET /assets/js/stage-sidebar.js?v=20261208c HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:34:54] "GET /assets/ui-actions.svg?v=2 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:34:54] "GET /assets/templates/stage-covers/cover-1.webp HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:34:54] "GET /assets/templates/stage-covers/cover-3.webp HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:34:54] "GET /assets/templates/stage-covers/cover-2.webp HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:34:54] code 404, message File not found
127.0.0.1 - - [10/Dec/2026 07:34:54] "GET /api/show/state HTTP/1.1" 404 -
127.0.0.1 - - [10/Dec/2026 07:34:54] code 404, message File not found
127.0.0.1 - - [10/Dec/2026 07:34:54] "GET /api/stage/covers HTTP/1.1" 404 -
127.0.0.1 - - [10/Dec/2026 07:34:54] "GET /assets/js/stage-control.js?v=20261209-listen-1 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:34:54] code 404, message File not found
127.0.0.1 - - [10/Dec/2026 07:34:54] "GET /api/control/ws?role=stage&page=index HTTP/1.1" 404 -
127.0.0.1 - - [10/Dec/2026 07:34:55] code 404, message File not found
127.0.0.1 - - [10/Dec/2026 07:34:55] "GET /api/programme HTTP/1.1" 404 -
127.0.0.1 - - [10/Dec/2026 07:34:55] code 404, message File not found
127.0.0.1 - - [10/Dec/2026 07:34:55] "GET /api/admin/sessions HTTP/1.1" 404 -
127.0.0.1 - - [10/Dec/2026 07:34:55] code 404, message File not found
127.0.0.1 - - [10/Dec/2026 07:34:55] "GET /api/control/ws?role=stage&page=index HTTP/1.1" 404 -
127.0.0.1 - - [10/Dec/2026 07:34:57] code 404, message File not found
127.0.0.1 - - [10/Dec/2026 07:34:57] "GET /api/control/ws?role=stage&page=index HTTP/1.1" 404 -
.
----------------------------------------------------------------------
Ran 10 tests in 42.877s

OK
```

### tests.test_host_webrtc_client output tail

```text
127.0.0.1 - - [10/Dec/2026 07:34:59] "GET /assets/theme.js HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:34:59] "GET /assets/kutai-logo-white.png HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:34:59] "GET /assets/js/caption-text.js?v=20261209-captions-3 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:34:59] "GET /vendor/markdown-it/15.0.3/markdown-it.umd.min.js HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:34:59] "GET /assets/js/stage-sidebar.js?v=20261208c HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:34:59] "GET /baseline/player.js HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:34:59] "GET /assets/minutes-doc.js HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:34:59] "GET /assets/ui-actions.svg HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:34:59] "GET /assets/js/voiceprint.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:34:59] "GET /assets/ui-actions.svg?v=2 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:34:59] "GET /assets/host-signal.svg HTTP/1.1" 200 -
.127.0.0.1 - - [10/Dec/2026 07:35:00] "GET /host.html HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:00] "GET /assets/theme.js HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:00] "GET /assets/minutes-doc.css HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:00] "GET /assets/theme.css HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:00] "GET /assets/stage-sidebar.css?v=20261208c HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:00] "GET /assets/host-studio.css HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:00] "GET /assets/kutai-logo.png HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:00] "GET /assets/kutai-logo-white.png HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:00] "GET /vendor/markdown-it/15.0.3/markdown-it.umd.min.js HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:00] "GET /assets/js/caption-text.js?v=20261209-captions-3 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:00] "GET /assets/js/stage-sidebar.js?v=20261208c HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:00] "GET /assets/minutes-doc.js HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:00] "GET /baseline/player.js HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:00] "GET /assets/js/voiceprint.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:00] "GET /assets/ui-actions.svg HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:00] "GET /assets/ui-actions.svg?v=2 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:00] "GET /assets/host-signal.svg HTTP/1.1" 200 -
.127.0.0.1 - - [10/Dec/2026 07:35:01] "GET /host.html HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:01] "GET /assets/minutes-doc.css HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:01] "GET /assets/theme.js HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:01] "GET /assets/theme.css HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:01] "GET /assets/stage-sidebar.css?v=20261208c HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:01] "GET /assets/kutai-logo.png HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:01] "GET /assets/host-studio.css HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:01] "GET /assets/kutai-logo-white.png HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:01] "GET /assets/js/caption-text.js?v=20261209-captions-3 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:01] "GET /vendor/markdown-it/15.0.3/markdown-it.umd.min.js HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:01] "GET /assets/js/stage-sidebar.js?v=20261208c HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:01] "GET /assets/js/voiceprint.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:01] "GET /assets/minutes-doc.js HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:01] "GET /assets/ui-actions.svg HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:01] "GET /baseline/player.js HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:01] "GET /assets/ui-actions.svg?v=2 HTTP/1.1" 200 -
127.0.0.1 - - [10/Dec/2026 07:35:01] "GET /assets/host-signal.svg HTTP/1.1" 200 -
.
----------------------------------------------------------------------
Ran 3 tests in 4.965s

OK
```

## Check evidence

- **unit tests** (`PASS`): `{"required": ["tests.test_show_state", "tests.test_show_routes", "tests.test_show_control_gate", "tests.test_control_routes", "tests.test_console_programme", "tests.test_console_director", "tests.test_console_practice", "tests.test_console_spotlight", "tests.test_index_client_experience", "tests.test_host_webrtc_client"], "missing_modules": [], "command": "/root/kunyu-app/venv/bin/python -m unittest tests.test_show_state /root/kunyu-app/venv/bin/python -m unittest tests.test_show_routes /root/kunyu-app/venv/bin/python -m unittest tests.test_show_control_gate /root/kunyu-app/venv/bin/python -m unittest tests.test_control_routes /root/kunyu-app/venv/bin/python -m unittest tests.test_console_programme /root/kunyu-app/venv/bin/python -m unittest tests.test_console_director /root/kunyu-app/venv/bin/python -m unittest tests.test_console_practice /root/kunyu-app/venv/bin/python -m unittest tests.test_console_spotlight /root/kunyu-app/venv/bin/python -m unittest tests.test_index_client_experience /root/kunyu-app/venv/bin/python -m unittest tests.test_host_webrtc_client"}`
- **show state 10k random invariants** (`PASS`): `{"source": "/root/kunyu-app/tests/test_show_state.py", "has_10k_literal": true, "has_random": true, "module_status": "PASS", "module_ran": 31}`
- **stage DOM contract (index.html)** (`PASS`): `{"required_ids": 16}`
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
- **console frame image update** (`PASS`): `{"before": [{"idx": 0, "id": "", "src": "http://127.0.0.1:18031/assets/kutai-logo-white.png", "naturalWidth": 2221, "naturalHeight": 223, "visible": true}, {"idx": 1, "id": "", "src": "http://127.0.0.1:18031/assets/kutai-logo.png", "naturalWidth": 1194, "naturalHeight": 435, "visible": false}, {"idx": 2, "id": "liveSlideMonitor", "src": "", "naturalWidth": 0, "naturalHeight": 0, "visible": false}, {"idx": 3, "id": "stageFrame", "src": "", "naturalWidth": 0, "naturalHeight": 0, "visible": false}, {"idx": 4, "id": "", "src": "http://127.0.0.1:18031/assets/kutai-logo-white.png", "naturalWidth": 2221, "naturalHeight": 223, "visible": false}, {"idx": 5, "id": "previewSlideMonitor", "src": "", "naturalWidth": 0, "naturalHeight": 0, "visible": false}, {"idx": 6, "id": "previewFrame", "src": "", "naturalWidth": 0, "naturalHeight": 0, "visible": false}, {"idx": 7, "id": "", "src": "http://127.0.0.1:18031/assets/kutai-logo-white.png", "naturalWidth": 2221, "naturalHeight": 223, "visible": false}], "after": [{"idx": 0, "id": "", "src": "http://127.0.0.1:18031/assets/kutai-logo-white.png", "naturalWidth": 2221, "naturalHeight": 223, "visible": true}, {"idx": 1, "id": "", "src": "http://127.0.0`
- **browser page errors** (`PASS`): `{"opened": ["console.html", "index.html"]}`
- **fault: duplicate command_id** (`PASS`): `{"duplicate": true, "revision": 1, "first_ack": {"stage_online": true, "delivered": true, "acked": true, "effect_ms": 0, "error": null}}`
- **fault: stale expected_revision** (`PASS`): `{"status": 409, "current_revision": 1}`
- **fault: second actor lease** (`PASS`): `{"acquire_status": 409, "acquire_body": "{'code': 'lease_held', 'message': '租约已被 gate-fault 持有', 'data': {'revision': 1, 'state': {'revision': 1, 'updated_at': 1796888112954, 'mode': 'live', 'program': {'scene': 'avatar_live', 'data': {}, 'since': 1796888112836, 'prev': []}, 'preview': {'scene': 'qa_card', 'data': {'question': 'dup?', 'asker': 'gate'}}, 'captions': {'visible': True, 'mode': 'all', 'recent': []}, 'audio': {'muted': False}", "command_status": 403}`
- **fault: stage WS drop + reconnect full state** (`PASS`): `{"offline_after_s": 0.001, "online_after_s": 0.001, "revision": 1, "program_scene": "avatar_live", "hello_had_state": true}`
- **fault: stage offline degraded accept** (`PASS`): `{"revision": 2, "ack": {"stage_online": false, "delivered": false, "acked": false, "effect_ms": null, "error": null}}`
- **fault: standby then stage close safe** (`PASS`): `{"revision": 4, "waited_s": 0.001, "program_scene": "holding", "stage_online": false}`
- **fault: app restart restores state, clears lease** (`PASS`): `{"state_path": "/tmp/show-control-gate-yqn6l7tw/show_state_b.json", "revision": 4, "program_scene": "holding", "lease_after_restart": null, "stage_reconnected_s": 0.001}`
- **fault: token enforced** (`PASS`): `{"http_without_token": 401, "http_with_token": 200, "ws_without_token": {"type": "error", "message": "invalid control token"}}`
- **preview: fake stage 5fps frames -> /api/show/frame** (`PASS`): `{"bytes": 644, "content_type": "image/jpeg", "x_frame_width": "32", "x_frame_height": "18", "x_frame_ts": "1796888114501", "state_frame": {"available": true, "ts": 1796888114501, "age_sec": 0.4, "width": 32, "height": 18}}`
- **audio: fake PCM -> monitor WS** (`PASS`): `{"messages": [{"json_type": "audio", "bytes": 925}]}`
- **control-plane command ack/effect latency** (`PASS`): `{"method": "fake-stage", "commands": 100, "ack_samples": 100, "effect_samples": 100, "acked_count": 100, "failures": [], "final_revision": 104, "ack_limit_ms": 250.0, "effect_limit_ms": 1000.0, "note": "fake stage acks immediately; effect_ms is the stage-reported apply time, not browser rendering"}`

## Completion definition

- FAIL must be 0: **0**
- Every SKIP above carries an explicit reason and is not counted as PASS.
- Raw JSON, command lines and output tails are in the artifact JSON.
