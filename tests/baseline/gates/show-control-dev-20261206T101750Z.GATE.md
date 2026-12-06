# Show Control Plane v1 Gate — show-control-dev-20261206T101750Z

- Status: **FAIL** (FAIL=4, SKIP=4, PASS=20)
- Started: 2026-12-06T10:17:50+00:00
- Finished: 2026-12-06T10:20:50+00:00
- Contract: `deploy/docs/SHOW-CONTROL-CONTRACT-20261206.md`
- Artifact JSON: `/root/kunyu-app/tests/baseline/gates/show-control-dev-20261206T101750Z.json`

## Summary

| Check | Status | Detail |
|---|---|---|
| unit tests | FAIL | one or more required unit modules failed |
| show state 10k random invariants | SKIP | test_show_state status=FAIL |
| stage DOM contract (index.html) | PASS | all 18 required DOM ids present |
| console static contract | PASS | console uses /api/show/* and has no /offer or RTCPeerConnection |
| isolated app /api/show/state | PASS | state shape and Cache-Control: no-store verified |
| browser stage registration | PASS | stage online after 0.001s (show-agent loaded by page) |
| browser console stage online | PASS | console shows stage online |
| browser program preview/take DOM | PASS | preview_set + take applied qa_card on stage DOM |
| browser rollback | PASS | rollback -> avatar_live, stage DOM matched |
| browser panic/recover | PASS | panic -> holding/muted/captions off, recover -> avatar_live/unmuted/captions on; stage DOM matched |
| browser command ack/effect latency | PASS | ack p95=2.702ms (<= 250); effect p95=0.0ms (<= 1000) |
| browser stage close -> offline | PASS | stage went offline 0.001s after the page closed |
| console frame image update | PASS | console image updated after fake stage 5fps frames |
| browser page errors | PASS | no pageerror on stage/console pages |
| fault: duplicate command_id | PASS | second request with same command_id returned duplicate=true and did not re-execute |
| fault: stale expected_revision | PASS | stale expected_revision=0 returned 409 conflict with current state revision 1 |
| fault: second actor lease | FAIL | HTTP 409, expected 403 |
| fault: stage WS drop + reconnect full state | PASS | stage WS drop -> offline; reconnect -> full state sync (hello + API agree) |
| fault: stage offline degraded accept | PASS | program command with stage offline is accepted, degraded=true, stage_online=false, revision advanced |
| fault: standby then stage close safe | PASS | holding/standby program survives stage close; revision stable; no panic side effect |
| fault: app restart restores state, clears lease | PASS | state restored across restart (revision=4, program=holding); lease cleared; stage reconnected |
| fault: token enforced | FAIL | stage WS without token was accepted |
| preview: fake stage 5fps frames -> /api/show/frame | FAIL | ShowClient._headers() got an unexpected keyword argument 'raw' |
| audio: fake PCM -> monitor WS | PASS | fake stage PCM was relayed to the monitor WebSocket |
| control-plane command ack/effect latency | PASS | ack p95=2.438ms (<= 250); effect p95=0.0ms (<= 1000) |
| real media A/V (camera/mic/system audio) | SKIP | unmeasurable here: headless Chromium has no camera/mic/system-audio device and the isolated app starts no WebRTC/render pipeline; real devices were not exercised |
| real 90-minute rehearsal | SKIP | not run: the gate budget is <5 minutes and no real 90-minute meeting was executed; this must be done in the operator rehearsal |
| TTS/render hardware latency | SKIP | not run: the isolated show server mounts no TTS/render/ASR pipeline and no NPU/GPU service was touched; measured hardware latency is out of scope for this control-plane gate |

## Latency (actual measurements)

| Check | Status | Ack p50 / p95 | Effect p50 / p95 | Samples |
|---|---|---|---|---|
| browser command ack/effect latency | PASS | 1.84 / 2.702 ms | 0.0 / 0.0 ms | 100 / 100 |
| fault: stage offline degraded accept | PASS | None / None ms | None / None ms | None / None |
| control-plane command ack/effect latency | PASS | 1.694 / 2.438 ms | 0.0 / 0.0 ms | 100 / 100 |

## SKIP reasons (explicit, not PASS)

- **show state 10k random invariants**: test_show_state status=FAIL
- **real media A/V (camera/mic/system audio)**: unmeasurable here: headless Chromium has no camera/mic/system-audio device and the isolated app starts no WebRTC/render pipeline; real devices were not exercised
- **real 90-minute rehearsal**: not run: the gate budget is <5 minutes and no real 90-minute meeting was executed; this must be done in the operator rehearsal
- **TTS/render hardware latency**: not run: the isolated show server mounts no TTS/render/ASR pipeline and no NPU/GPU service was touched; measured hardware latency is out of scope for this control-plane gate

## Command evidence (unit tests)

| Module | Status | Ran | Skipped | Time (s) | Command |
|---|---|---|---|---|---|
| tests.test_show_state | FAIL | 23 | 0 | 8.632 | `/root/kunyu-app/venv/bin/python -m unittest tests.test_show_state` |
| tests.test_show_routes | SKIP | None | 0 | 0.0 | `/root/kunyu-app/venv/bin/python -m unittest tests.test_show_routes` |
| tests.test_show_control_gate | PASS | 40 | 0 | 0.092 | `/root/kunyu-app/venv/bin/python -m unittest tests.test_show_control_gate` |
| tests.test_control_routes | FAIL | 10 | 0 | 0.455 | `/root/kunyu-app/venv/bin/python -m unittest tests.test_control_routes` |
| tests.test_index_client_experience | FAIL | 6 | 0 | 155.269 | `/root/kunyu-app/venv/bin/python -m unittest tests.test_index_client_experience` |
| tests.test_host_webrtc_client | PASS | 3 | 0 | 4.457 | `/root/kunyu-app/venv/bin/python -m unittest tests.test_host_webrtc_client` |

### tests.test_show_state output tail

```text
._asyncioTestLoop.run_until_complete(fut)
  File "/usr/lib/python3.10/asyncio/base_events.py", line 649, in run_until_complete
    return future.result()
  File "/usr/lib/python3.10/unittest/async_case.py", line 101, in _asyncioLoopRunner
    ret = await awaitable
  File "/root/kunyu-app/tests/test_show_state.py", line 454, in test_persistence_limits_and_corrupt_file
    again = await self._cmd("audio_set", {"muted": True}, lease=lease2,
  File "/root/kunyu-app/tests/test_show_state.py", line 89, in _cmd
    return await state.execute(payload, deliver=deliver, executor=executor,
  File "/root/kunyu-app/server/show_state.py", line 861, in execute
    result = await self._execute_new(payload, command_id, action, actor,
  File "/root/kunyu-app/server/show_state.py", line 919, in _execute_new
    result = await self._run_command(payload, command_id, action, actor,
  File "/root/kunyu-app/server/show_state.py", line 966, in _run_command
    raise ShowCommandError("revision 已变化（当前 %d）" % self._revision,
server.show_state.ShowCommandError: revision 已变化（当前 2）

======================================================================
FAIL: test_10000_random_commands_invariants (tests.test_show_state.ShowStateTest)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "/usr/lib/python3.10/unittest/async_case.py", line 64, in _callTestMethod
    self._callMaybeAsync(method)
  File "/usr/lib/python3.10/unittest/async_case.py", line 87, in _callMaybeAsync
    return self._asyncioTestLoop.run_until_complete(fut)
  File "/usr/lib/python3.10/asyncio/base_events.py", line 649, in run_until_complete
    return future.result()
  File "/usr/lib/python3.10/unittest/async_case.py", line 101, in _asyncioLoopRunner
    ret = await awaitable
  File "/root/kunyu-app/tests/test_show_state.py", line 651, in test_10000_random_commands_invariants
    self.assertEqual(successes + duplicates + errors, 10000)
AssertionError: 18445 != 10000

======================================================================
FAIL: test_stage_status_and_frame_and_preflight (tests.test_show_state.ShowStateTest)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "/usr/lib/python3.10/unittest/async_case.py", line 64, in _callTestMethod
    self._callMaybeAsync(method)
  File "/usr/lib/python3.10/unittest/async_case.py", line 87, in _callMaybeAsync
    return self._asyncioTestLoop.run_until_complete(fut)
  File "/usr/lib/python3.10/asyncio/base_events.py", line 649, in run_until_complete
    return future.result()
  File "/usr/lib/python3.10/unittest/async_case.py", line 101, in _asyncioLoopRunner
    ret = await awaitable
  File "/root/kunyu-app/tests/test_show_state.py", line 464, in test_stage_status_and_frame_and_preflight
    self.assertTrue(self.state.stage_online(now))
AssertionError: False is not true

======================================================================
FAIL: test_stale_revision_conflict_includes_state (tests.test_show_state.ShowStateTest)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "/usr/lib/python3.10/unittest/async_case.py", line 64, in _callTestMethod
    self._callMaybeAsync(method)
  File "/usr/lib/python3.10/unittest/async_case.py", line 87, in _callMaybeAsync
    return self._asyncioTestLoop.run_until_complete(fut)
  File "/usr/lib/python3.10/asyncio/base_events.py", line 649, in run_until_complete
    return future.result()
  File "/usr/lib/python3.10/unittest/async_case.py", line 101, in _asyncioLoopRunner
    ret = await awaitable
  File "/root/kunyu-app/tests/test_show_state.py", line 178, in test_stale_revision_conflict_includes_state
    with self.assertRaises(ShowCommandError) as caught:
AssertionError: ShowCommandError not raised

----------------------------------------------------------------------
Ran 23 tests in 7.975s

FAILED (failures=3, errors=1)
```

### tests.test_show_control_gate output tail

```text
........................................
----------------------------------------------------------------------
Ran 40 tests in 0.003s

OK
```

### tests.test_control_routes output tail

```text
\');\n        if (actorInput) {\n            actorInput.value = actor;\n            actorInput.addEventListener(\'input\', () => {\n                actor = String(actorInput.value || \'\').trim();\n                if (actor) {\n                    try { localStorage.setItem(ACTOR_KEY, actor); } catch (e) { /* ignore */ }\n                } else {\n                    try { localStorage.removeItem(ACTOR_KEY); } catch (e) { /* ignore */ }\n                }\n                renderAll();\n            });\n            actorInput.addEventListener(\'keydown\', (event) => {\n                if (event.key === \'Enter\') {\n                    event.preventDefault();\n                    acquireLease();\n                }\n            });\n        }\n\n        const select = $(\'previewSceneSelect\');\n        if (select) {\n            select.addEventListener(\'change\', () => {\n                const scene = select.value;\n                const def = SCENES[scene] || SCENES.avatar_live;\n                setFormValues({});\n                renderFieldVisibility(scene);\n                formDirty = true;\n                updateFormHint();\n                renderProgramHint();\n            });\n        }\n        [\'pvTitle\', \'pvText\', \'pvQuestion\', \'pvAsker\', \'pvName\', \'pvNote\'].forEach((id) => {\n            const el = $(id);\n            if (el) {\n                el.addEventListener(\'input\', () => {\n                    formDirty = true;\n                    updateFormHint();\n                    renderProgramHint();\n                });\n            }\n        });\n\n        const monitorToggle = $(\'monitorToggle\');\n        if (monitorToggle) {\n            monitorToggle.addEventListener(\'change\', () => {\n                if (monitorToggle.checked) {\n                    if (!startMonitor()) monitorToggle.checked = false;\n                } else {\n                    stopMonitor(\'监听已关闭\');\n                }\n            });\n        }\n\n        window.addEventListener(\'pagehide\', releaseOnUnload);\n    }\n\n    // ── 轮询循环 ───────────────────────────────────────────\n    function clockTick() {\n        setText(\'clock\', fmtClock());\n        const own = ownLease();\n        if (own) {\n            const remain = Math.max(0, Math.floor((Number(own.expires_at) - Date.now()) / 1000));\n            setText(\'leaseStatusText\', \'编辑权有效 · 剩余 \' + remain + \'s\');\n        } else if (state && state.lease && state.lease.id) {\n            const active = leaseActive();\n            if (active) {\n                const remain = Math.max(0, Math.floor((Number(active.expires_at) - Date.now()) / 1000));\n                setText(\'leaseStatusText\', \'只读 · \' + (active.actor || \'他人\') + \' 持有编辑权 · 剩余 \' + remain + \'s\');\n            }\n        }\n    }\n\n    function startLoops() {\n        setText(\'clock\', fmtClock());\n        bind();\n        refreshState();\n        refreshPreflight();\n        refreshAudit();\n        frameTick();\n\n        setInterval(clockTick, 1000);\n        setInterval(() => {\n            if (document.visibilityState === \'hidden\') return;\n            refreshState();\n        }, 1500);\n        setInterval(() => {\n            if (document.visibilityState === \'hidden\') return;\n            refreshPreflight();\n            if (!showMissing) refreshAudit();\n        }, 5000);\n        setInterval(() => {\n            if (document.visibilityState === \'hidden\') return;\n            if (canWrite()) renewLease(true);\n        }, 8000);\n    }\n\n    startLoops();\n\n    window.addEventListener(\'unhandledrejection\', (event) => {\n        const err = event && event.reason;\n        if (err && err.message) {\n            // 保持页面稳定：轮询失败已在各自 catch 中处理，这里只防止控制台未处理拒绝。\n            event.preventDefault();\n        }\n    });\n})();\n</script>\n</body>\n</html>\n' : btnStandbyShow

----------------------------------------------------------------------
Ran 10 tests in 0.263s

FAILED (failures=1)
```

### tests.test_index_client_experience output tail

```text
s/playwright/_impl/channel_owner.py", line 352, in finish
    result = await zone.run_async(lambda: awaitable)
  File "/usr/local/lib/python3.10/dist-packages/playwright/_impl/utils/zones.py", line 58, in run_async
    return await func()
playwright._impl._errors.TimeoutError: Page.wait_for_function: Timeout 30000ms exceeded.

======================================================================
ERROR: test_received_end_prevents_resend (tests.test_index_client_experience.IndexResumeAfterReconnectTest)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "/root/kunyu-app/tests/test_index_client_experience.py", line 251, in test_received_end_prevents_resend
    self._connect_and_send(page, "这句已经说完了")
  File "/root/kunyu-app/tests/test_index_client_experience.py", line 194, in _connect_and_send
    page.wait_for_function(
  File "/usr/local/lib/python3.10/dist-packages/playwright/sync_api/_generated.py", line 21268, in wait_for_function
    self._sync(
  File "/usr/local/lib/python3.10/dist-packages/playwright/_impl/_sync_base.py", line 124, in _sync
    return task.result()
  File "/usr/local/lib/python3.10/dist-packages/playwright/_impl/page.py", line 1609, in wait_for_function
    return await self._main_frame.wait_for_function(
  File "/usr/local/lib/python3.10/dist-packages/playwright/_impl/frame.py", line 1209, in wait_for_function
    result = await self._channel.waitForFunction(
  File "/usr/local/lib/python3.10/dist-packages/playwright/_impl/channel_owner.py", line 398, in _mapped
    return mapper(await awaitable)
  File "/usr/local/lib/python3.10/dist-packages/playwright/_impl/channel_owner.py", line 387, in finish
    raise e from None
  File "/usr/local/lib/python3.10/dist-packages/playwright/_impl/channel_owner.py", line 352, in finish
    result = await zone.run_async(lambda: awaitable)
  File "/usr/local/lib/python3.10/dist-packages/playwright/_impl/utils/zones.py", line 58, in run_async
    return await func()
playwright._impl._errors.TimeoutError: Page.wait_for_function: Timeout 30000ms exceeded.

======================================================================
ERROR: test_switch_off_disables_resend (tests.test_index_client_experience.IndexResumeAfterReconnectTest)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "/root/kunyu-app/tests/test_index_client_experience.py", line 273, in test_switch_off_disables_resend
    self._connect_and_send(page, "开关关掉后不要补发")
  File "/root/kunyu-app/tests/test_index_client_experience.py", line 194, in _connect_and_send
    page.wait_for_function(
  File "/usr/local/lib/python3.10/dist-packages/playwright/sync_api/_generated.py", line 21268, in wait_for_function
    self._sync(
  File "/usr/local/lib/python3.10/dist-packages/playwright/_impl/_sync_base.py", line 124, in _sync
    return task.result()
  File "/usr/local/lib/python3.10/dist-packages/playwright/_impl/page.py", line 1609, in wait_for_function
    return await self._main_frame.wait_for_function(
  File "/usr/local/lib/python3.10/dist-packages/playwright/_impl/frame.py", line 1209, in wait_for_function
    result = await self._channel.waitForFunction(
  File "/usr/local/lib/python3.10/dist-packages/playwright/_impl/channel_owner.py", line 398, in _mapped
    return mapper(await awaitable)
  File "/usr/local/lib/python3.10/dist-packages/playwright/_impl/channel_owner.py", line 387, in finish
    raise e from None
  File "/usr/local/lib/python3.10/dist-packages/playwright/_impl/channel_owner.py", line 352, in finish
    result = await zone.run_async(lambda: awaitable)
  File "/usr/local/lib/python3.10/dist-packages/playwright/_impl/utils/zones.py", line 58, in run_async
    return await func()
playwright._impl._errors.TimeoutError: Page.wait_for_function: Timeout 30000ms exceeded.

----------------------------------------------------------------------
Ran 6 tests in 155.174s

FAILED (errors=5)
```

### tests.test_host_webrtc_client output tail

```text
127.0.0.1 - - [06/Dec/2026 10:20:35] "GET /host.html HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:20:35] "GET /assets/minutes-doc.css HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:20:35] "GET /assets/theme.js HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:20:35] "GET /assets/theme.css HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:20:35] "GET /assets/kutai-logo.png HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:20:35] "GET /assets/kutai-logo-white.png HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:20:35] "GET /assets/js/caption-text.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:20:35] "GET /assets/js/voiceprint.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:20:35] "GET /assets/minutes-doc.js HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:20:35] "GET /baseline/player.js HTTP/1.1" 200 -
.127.0.0.1 - - [06/Dec/2026 10:20:36] "GET /host.html HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:20:36] "GET /assets/minutes-doc.css HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:20:36] "GET /assets/theme.js HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:20:36] "GET /assets/theme.css HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:20:36] "GET /assets/kutai-logo.png HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:20:36] "GET /assets/kutai-logo-white.png HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:20:36] "GET /assets/js/caption-text.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:20:36] "GET /assets/js/voiceprint.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:20:36] "GET /assets/minutes-doc.js HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:20:36] "GET /baseline/player.js HTTP/1.1" 200 -
.127.0.0.1 - - [06/Dec/2026 10:20:37] "GET /host.html HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:20:37] "GET /assets/theme.css HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:20:37] "GET /assets/kutai-logo.png HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:20:37] "GET /assets/minutes-doc.css HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:20:37] "GET /assets/theme.js HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:20:37] "GET /assets/kutai-logo-white.png HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:20:37] "GET /assets/js/caption-text.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:20:37] "GET /assets/js/voiceprint.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:20:37] "GET /assets/minutes-doc.js HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:20:37] "GET /baseline/player.js HTTP/1.1" 200 -
.
----------------------------------------------------------------------
Ran 3 tests in 4.362s

OK
```

## Fault / browser evidence


## Completion definition

- FAIL must be 0: **4**
- Every SKIP above carries an explicit reason and is not counted as PASS.
- Raw JSON, command lines and output tails are in the artifact JSON.
