# 编导台「查本场资料」隔离验收 · 2026-12-08

基于 `4fe9146d2b8b349638b8d294a17db0ac1bcd15cd` 的独立源码副本。测试使用临时 SQLite、两套答案不同的本场资料、独立 ShowState 和随机回环端口；不读取生产转写，不连 8010、回答模型、TTS 或渲染服务。

| 用例 | 实测判据 |
| --- | --- |
| 会中静默查询 | 不持租约也能查。问同一个验收日期，上午场查到「联调验收定在周三。」及「现场手册 / 验收安排」，不含下午场的周五；节目、图形、音频、数字人、版本、租约与命令审计不变。 |
| 会前与异常 | 未开始时按会议名称明确选择，不默认用最新一场、不创建样例；无资料、构建中、无匹配、共享默认场次各有独立结果。未授权请求返回 401。 |
| 遇慢仍可操作 | 故意卡住资料读取，控制状态 GET 在测试的 1 秒时限内成功。查询 3 秒停止等待；后台读取未退出时，新查询返回忙，不积压任务。 |
| 防误播、误切与串场 | 390×844 真实 Chromium：查询、填草稿均不发播控命令；取消替换保留旧稿。口播草稿默认照读、不打断。上屏草稿须显式预览，预览带出处，节目资料仍为空。换题不显示迟到的答案；转入草稿前发现换场则拦截。 |

复跑（仓库根目录）：

```sh
python -m unittest -v tests.test_show_materials tests.test_console_materials tests.test_console_graphic tests.test_console_director tests.test_console_stage_safety tests.test_show_routes
python -m unittest tests.test_event_pack tests.test_show_state
node --test tests/console_director.test.cjs tests/console_practice.test.cjs
```

结果：第一组 44 项 OK（含本次新增接口 6 项、窄屏实操 4 项），第二组 50 项 OK，Node 10 项通过；均无失败或跳过。两个前端脚本通过 `node --check`。

范围：仅验证编导查资料与显式转草稿；不修改自动主持回答、收音、口型或媒体实现。未运行生产会议的并发媒体实测和 §8 五道主链性能门禁；本记录不替代发布验收。

发布候选对齐 `798f5725b36397a7f2be5c0efa0700aa30922bd2`：在独立副本合并，解决 `console.html` 的脚本版本冲突；沿用现网普通模式快捷键提示，并先加载资料脚本再加载编导台脚本。对齐后 JS 语法、Python 语法、页面 ID/脚本引用和快捷键改动保留检查通过。上述 44/50/10 项是原补丁的实测；本次对齐未在生产机重跑浏览器/媒体回归，也未执行上线。

同期现场导航发布将基线更新到 `168e6dea3556ad7a777974fba0af22c1c7715a56`。候选已在该提交的独立副本复核：保留「启动会彩排」导航、新快捷键、现网舞台/字幕改动；资料查询代码与上一候选逐文件一致。通过 `git diff --cached --check`、JS 语法和合并后页面结构检查，不据此认定 8010 已上线。

发布复验（基于 `7d9156d1c3a52c72cc95f9a0f22a395e57ab83c8`）：保留新版节目字幕控件及其 CSS/JS，两个入口脚本均通过 `node --check`。在只开放回环的网络命名空间内跑实际资料接口、窄屏 Chromium、原有编导台/字幕、ShowState 和事件包用例，共 **102 项 OK**；另跑普通台/排练台 Node 回归 **10 项通过**。官方 T16/30fps `--dry-run` 通过；`--unit-only` 全部 31 个模块通过。前一份工作副本缺少历史单测固定输入 `tests/baseline/20261204_full_clean/tts.json`，首次报 FileNotFoundError；从部署机补齐原件后复跑，未改阈值或测试。

另起无外部网络的完整 `app.py` 实例，使用独立 SQLite、临时事件包与真实本地索引，在 HTTPS 验证 `/console.html`、资料脚本和 `GET /api/show/materials` 均返回 200。`POST /api/show/materials` 实际命中「联调验收定在周三。」并给出《验收安排》的出处。未发播控指令，未向生产 8010、ASR、TTS、渲染或 LLM 发送样本。

2026-12-09，基于 150 已发布首页 `02113b7` 复验：113 项 Python、10 项 Node 均通过。官方 T16/30fps 自检 34 PASS，unit-only PASS。首次干净克隆自检因缺少 150 独立保存的 quality/llm 门禁实现和参考文件失败；补齐原件后重跑，未改阈值。仅回环的完整 HTTPS 实例使用新生成的证书、私有事件包和 SQLite，实际查回「联调验收定在周三。」及出处，查询前后节目、图形、revision、租约不变。未接触生产会议资料或发出播控指令；此项记录不等于 8010 已上线。
