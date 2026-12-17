# 开会准备 · 本机播放暂停后的恢复

基线 `adb902e78f20bf72a02bf9f2f941aaa0b5bff638`。仅修改同页播放器引导和隔离测试。以下为北京时间，未连接生产会议、物理扬声器或真实 RTC。截图无法区分暂停、无音轨、静音或其他播放页。

## 隔离页面复验

入口 `https://novice.test/kunyu/console-next.html?rehearsal=1&remote=1&output=local`。Playwright 拦截全部请求，真实编导页面，模拟已获授权、已保存节目单和舞台回执。点击「更多操作」→「结束彩排，准备开会」→「在本页打开画面」。等到「本机画面：已确认」和「试听本机声音」，隐藏画面内的开启声音控件，分别暂停音频、结束音轨，刷新状态，点击右侧主按钮，1.4 秒后读取状态。期望只有手动点击才恢复仍存活的原音轨，断轨不能放行，均不发开会或切换请求。

| 2026-12-18 Chromium 1366×768 | 暂停 | 音轨结束 |
| --- | --- | --- |
| 01:33:56、01:33:59、01:34:01 原版 | 3/3 点击「核对本机声音」后仍为「本机播放尚未就绪。请检查声音设置后再试。」且 play 调用 0 次 | 3/3 同一提示，无法判断音轨断开 |
| 01:35:08、01:35:11、01:35:14 修改后 | 3/3「继续播放声音」→「试听本机声音」，每次 play 调用 1 次 | 3/3「本机音轨已断开。若未恢复，请关闭本机屏后重新打开。」且 play 调用 0 次 |

01:38 原生 MediaStream 复验。使用浏览器 AudioContext 合成音轨和真实 audio.pause()，隐藏 btnAudio。以下是同一音轨的 currentTime 采样日志，音量不变，未重载，未开会。

```text
initial  0.30  paused=false  试听本机声音
before   0.31  paused=true   继续播放声音
frozen   0.31  paused=true   继续播放声音
after    0.61  paused=false  试听本机声音
later    1.24  paused=false  试听本机声音
loads=1  errors=[]  writes=[]  meeting=false
```

本地日志在 `test-artifacts/e2e/sound-1218/{baseline/result.jsonl,after/result.jsonl,native.json}`，截图包括 `native-before.png`、`native-after.png`。测试夹具单独统计进页预热，恢复声音不新增预热。播放进度只证明浏览器在播，不能认定会场可闻。

## 回归及限制

- `python -X utf8 -m unittest tests.test_director_guide.DirectorGuide.test_in_page_stage_requires_its_own_receipt_and_never_auto_opens tests.test_director_audience_opening` 在 Chromium 通过 10 项。前一项另在 Firefox 通过。覆盖 320×640、1366×768、播放被拒后重试、无效手势、按键期间更换音轨、其他输出页、音量为零、服务端静音、断轨恢复和独立观众页。
- `node --check web/assets/js/director-guide.js` 和 `git diff --check` 通过。
- 增测 `tests.test_director_guide.DirectorGuide.test_one_device_from_rehearsal_to_minutes_without_a_second_tab` 在原版与修改版均停在接管步骤。测试要求确认提示包含「本页」，实际为「授权后可操作大屏，当前播出不变。」尚未到本机开屏。未放宽断言。
- Windows `python -X utf8 scripts/optimization_gate.py --unit-only --baseline tests/baseline/20261208_t16_30fps` 两份独立工作树各 43 模块，6 FAIL、6 SKIP。失败模块相同，分别为 test_backend_validation、test_theme_static、optimization.test_optimization_gate、test_stage_sidebar_static、test_record_endpoint、test_agent_text_refs。跳过原因是依赖或服务缺失。原版报告 20261218_013704，修改版 20261218_013533。未修改阈值或基线。
- Linux 隔离树 `scripts/rules_gate.py` 改前改后输出相同，仅 auth 失败，报 server/rundown_start.py 第 408、409 行非字面量路由。未修改服务端。

仅供草稿评审。生产 HOLD 期间未合并、同步、重启或在现场试播。回退可撤销本提交。
