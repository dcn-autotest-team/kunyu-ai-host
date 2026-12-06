# Show Control Plane v1 Gate — show-control-run2-20261206T102407Z

- Status: **FAIL** (FAIL=1, SKIP=3, PASS=25)
- Started: 2026-12-06T10:24:07+00:00
- Finished: 2026-12-06T10:26:18+00:00
- Contract: `deploy/docs/SHOW-CONTROL-CONTRACT-20261206.md`
- Artifact JSON: `/root/kunyu-app/tests/baseline/gates/show-control-run2-20261206T102407Z.json`

## Summary

| Check | Status | Detail |
|---|---|---|
| unit tests | FAIL | one or more required unit modules failed |
| show state 10k random invariants | PASS | test_show_state passed and source contains 10,000 + random sequence coverage |
| stage DOM contract (index.html) | PASS | all 18 required DOM ids present |
| console static contract | PASS | console uses /api/show/* and has no /offer or RTCPeerConnection |
| isolated app /api/show/state | PASS | state shape and Cache-Control: no-store verified |
| contract endpoints preflight/audit | PASS | preflight status=NO-GO with 7 checks; audit returned 0 items |
| browser stage registration | PASS | stage online after 0.001s (show-agent loaded by page) |
| browser console stage online | PASS | console shows stage online |
| browser program preview/take DOM | PASS | preview_set + take applied qa_card on stage DOM |
| browser rollback | PASS | rollback -> avatar_live, stage DOM matched |
| browser panic/recover | PASS | panic -> holding/muted/captions off, recover -> avatar_live/unmuted/captions on; stage DOM matched |
| browser command ack/effect latency | PASS | ack p95=2.244ms (<= 250); effect p95=0.0ms (<= 1000) |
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
| control-plane command ack/effect latency | PASS | ack p95=2.45ms (<= 250); effect p95=0.0ms (<= 1000) |
| real media A/V (camera/mic/system audio) | SKIP | unmeasurable here: headless Chromium has no camera/mic/system-audio device and the isolated app starts no WebRTC/render pipeline; real devices were not exercised |
| real 90-minute rehearsal | SKIP | not run: the gate budget is <5 minutes and no real 90-minute meeting was executed; this must be done in the operator rehearsal |
| TTS/render hardware latency | SKIP | not run: the isolated show server mounts no TTS/render/ASR pipeline and no NPU/GPU service was touched; measured hardware latency is out of scope for this control-plane gate |

## Latency (actual measurements)

| Check | Status | Ack p50 / p95 | Effect p50 / p95 | Samples |
|---|---|---|---|---|
| browser command ack/effect latency | PASS | 1.848 / 2.244 ms | 0.0 / 0.0 ms | 100 / 100 |
| fault: stage offline degraded accept | PASS | None / None ms | None / None ms | None / None |
| control-plane command ack/effect latency | PASS | 1.684 / 2.45 ms | 0.0 / 0.0 ms | 100 / 100 |

## SKIP reasons (explicit, not PASS)

- **real media A/V (camera/mic/system audio)**: unmeasurable here: headless Chromium has no camera/mic/system-audio device and the isolated app starts no WebRTC/render pipeline; real devices were not exercised
- **real 90-minute rehearsal**: not run: the gate budget is <5 minutes and no real 90-minute meeting was executed; this must be done in the operator rehearsal
- **TTS/render hardware latency**: not run: the isolated show server mounts no TTS/render/ASR pipeline and no NPU/GPU service was touched; measured hardware latency is out of scope for this control-plane gate

## Command evidence (unit tests)

| Module | Status | Ran | Skipped | Time (s) | Command |
|---|---|---|---|---|---|
| tests.test_show_state | PASS | 23 | 0 | 8.698 | `/root/kunyu-app/venv/bin/python -m unittest tests.test_show_state` |
| tests.test_show_routes | PASS | 20 | 0 | 3.548 | `/root/kunyu-app/venv/bin/python -m unittest tests.test_show_routes` |
| tests.test_show_control_gate | PASS | 40 | 0 | 0.113 | `/root/kunyu-app/venv/bin/python -m unittest tests.test_show_control_gate` |
| tests.test_control_routes | FAIL | 10 | 0 | 0.474 | `/root/kunyu-app/venv/bin/python -m unittest tests.test_control_routes` |
| tests.test_index_client_experience | FAIL | 6 | 0 | 100.917 | `/root/kunyu-app/venv/bin/python -m unittest tests.test_index_client_experience` |
| tests.test_host_webrtc_client | PASS | 3 | 0 | 4.969 | `/root/kunyu-app/venv/bin/python -m unittest tests.test_host_webrtc_client` |

### tests.test_show_state output tail

```text
Executing <Task pending name='Task-1' coro=<IsolatedAsyncioTestCase._asyncioLoopRunner() running at /usr/lib/python3.10/unittest/async_case.py:95> wait_for=<Future pending cb=[Task.task_wakeup()] created at /usr/lib/python3.10/asyncio/base_events.py:429> created at /usr/lib/python3.10/unittest/async_case.py:117> took 8.376 seconds
.......................
----------------------------------------------------------------------
Ran 23 tests in 8.504s

OK
```

### tests.test_show_routes output tail

```text
/root/kunyu-app/tests/test_show_routes.py:67: NotAppKeyWarning: It is recommended to use web.AppKey instances for keys.
https://docs.aiohttp.org/en/stable/web_advanced.html#application-s-config
  self.app["llm_response"] = lambda text, avatar, datainfo: self.llm_calls.append(
Executing <Task pending name='Task-10' coro=<RequestHandler._handle_request() running at /usr/local/lib/python3.10/dist-packages/aiohttp/web_protocol.py:577> wait_for=<Future pending cb=[_chain_future.<locals>._call_check_cancel() at /usr/lib/python3.10/asyncio/futures.py:385, Task.task_wakeup()] created at /usr/lib/python3.10/asyncio/base_events.py:429> cb=[Task.task_wakeup()] created at /usr/local/lib/python3.10/dist-packages/aiohttp/web_protocol.py:684> took 0.177 seconds
./root/kunyu-app/tests/test_show_routes.py:67: NotAppKeyWarning: It is recommended to use web.AppKey instances for keys.
https://docs.aiohttp.org/en/stable/web_advanced.html#application-s-config
  self.app["llm_response"] = lambda text, avatar, datainfo: self.llm_calls.append(
...................
----------------------------------------------------------------------
Ran 20 tests in 3.319s

OK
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
ges/playwright/_impl/channel_owner.py", line 352, in finish
    result = await zone.run_async(lambda: awaitable)
  File "/usr/local/lib/python3.10/dist-packages/playwright/_impl/utils/zones.py", line 58, in run_async
    return await func()
playwright._impl._errors.TimeoutError: Page.select_option: Timeout 30000ms exceeded.
Call log:
  - waiting for locator("#txtType")


======================================================================
ERROR: test_received_end_prevents_resend (tests.test_index_client_experience.IndexResumeAfterReconnectTest)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "/root/kunyu-app/tests/test_index_client_experience.py", line 251, in test_received_end_prevents_resend
    # 2.6s 后淡出
  File "/root/kunyu-app/tests/test_index_client_experience.py", line 199, in _connect_and_send
    page.wait_for_function(
  File "/usr/local/lib/python3.10/dist-packages/playwright/sync_api/_generated.py", line 20364, in select_option
    self._sync(
  File "/usr/local/lib/python3.10/dist-packages/playwright/_impl/_sync_base.py", line 124, in _sync
    return task.result()
  File "/usr/local/lib/python3.10/dist-packages/playwright/_impl/page.py", line 1465, in select_option
    return await self._main_frame.select_option(
  File "/usr/local/lib/python3.10/dist-packages/playwright/_impl/frame.py", line 1051, in select_option
    await self._channel.selectOption(
  File "/usr/local/lib/python3.10/dist-packages/playwright/_impl/channel_owner.py", line 398, in _mapped
    return mapper(await awaitable)
  File "/usr/local/lib/python3.10/dist-packages/playwright/_impl/channel_owner.py", line 387, in finish
    raise e from None
  File "/usr/local/lib/python3.10/dist-packages/playwright/_impl/channel_owner.py", line 352, in finish
    result = await zone.run_async(lambda: awaitable)
  File "/usr/local/lib/python3.10/dist-packages/playwright/_impl/utils/zones.py", line 58, in run_async
    return await func()
playwright._impl._errors.TimeoutError: Page.select_option: Timeout 30000ms exceeded.
Call log:
  - waiting for locator("#txtType")


======================================================================
ERROR: test_switch_off_disables_resend (tests.test_index_client_experience.IndexResumeAfterReconnectTest)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "/root/kunyu-app/tests/test_index_client_experience.py", line 273, in test_switch_off_disables_resend
  File "/root/kunyu-app/tests/test_index_client_experience.py", line 199, in _connect_and_send
    page.wait_for_function(
  File "/usr/local/lib/python3.10/dist-packages/playwright/sync_api/_generated.py", line 20364, in select_option
    self._sync(
  File "/usr/local/lib/python3.10/dist-packages/playwright/_impl/_sync_base.py", line 124, in _sync
    return task.result()
  File "/usr/local/lib/python3.10/dist-packages/playwright/_impl/page.py", line 1465, in select_option
    return await self._main_frame.select_option(
  File "/usr/local/lib/python3.10/dist-packages/playwright/_impl/frame.py", line 1051, in select_option
    await self._channel.selectOption(
  File "/usr/local/lib/python3.10/dist-packages/playwright/_impl/channel_owner.py", line 398, in _mapped
    return mapper(await awaitable)
  File "/usr/local/lib/python3.10/dist-packages/playwright/_impl/channel_owner.py", line 387, in finish
    raise e from None
  File "/usr/local/lib/python3.10/dist-packages/playwright/_impl/channel_owner.py", line 352, in finish
    result = await zone.run_async(lambda: awaitable)
  File "/usr/local/lib/python3.10/dist-packages/playwright/_impl/utils/zones.py", line 58, in run_async
    return await func()
playwright._impl._errors.TimeoutError: Page.select_option: Timeout 30000ms exceeded.
Call log:
  - waiting for locator("#txtType")


----------------------------------------------------------------------
Ran 6 tests in 100.824s

FAILED (errors=3)
```

### tests.test_host_webrtc_client output tail

```text
127.0.0.1 - - [06/Dec/2026 10:26:02] "GET /host.html HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:26:02] "GET /assets/kutai-logo-white.png HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:26:02] "GET /assets/minutes-doc.css HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:26:02] "GET /assets/kutai-logo.png HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:26:02] "GET /assets/theme.js HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:26:02] "GET /assets/theme.css HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:26:02] "GET /assets/js/caption-text.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:26:02] "GET /assets/js/voiceprint.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:26:02] "GET /assets/minutes-doc.js HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:26:02] "GET /baseline/player.js HTTP/1.1" 200 -
.127.0.0.1 - - [06/Dec/2026 10:26:03] "GET /host.html HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:26:03] "GET /assets/theme.js HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:26:03] "GET /assets/kutai-logo.png HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:26:03] "GET /assets/theme.css HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:26:03] "GET /assets/minutes-doc.css HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:26:03] "GET /assets/kutai-logo-white.png HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:26:03] "GET /assets/js/caption-text.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:26:03] "GET /assets/js/voiceprint.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:26:03] "GET /baseline/player.js HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:26:03] "GET /assets/minutes-doc.js HTTP/1.1" 200 -
.127.0.0.1 - - [06/Dec/2026 10:26:04] "GET /host.html HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:26:04] "GET /assets/theme.css HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:26:04] "GET /assets/kutai-logo.png HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:26:04] "GET /assets/kutai-logo-white.png HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:26:04] "GET /assets/minutes-doc.css HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:26:04] "GET /assets/theme.js HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:26:04] "GET /assets/js/caption-text.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:26:04] "GET /assets/js/voiceprint.js?v=20261205 HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:26:04] "GET /assets/minutes-doc.js HTTP/1.1" 200 -
127.0.0.1 - - [06/Dec/2026 10:26:04] "GET /baseline/player.js HTTP/1.1" 200 -
.
----------------------------------------------------------------------
Ran 3 tests in 4.877s

OK
```

## Fault / browser evidence


## Completion definition

- FAIL must be 0: **1**
- Every SKIP above carries an explicit reason and is not counted as PASS.
- Raw JSON, command lines and output tails are in the artifact JSON.
