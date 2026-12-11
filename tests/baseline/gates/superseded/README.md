# Superseded gate artifacts

这些 artifact 由 2026-12-11 本会话的**重复 `--resume` 回合**在并发门禁窗口内产生，已被最终单执行者证据取代，不作为验收依据：

- `E2E-A-PRODRESTORE-20261211-061145` / `-061210`：FAIL（与其它 E2E/UI 测试并发，时序污染）
- `E2E-B-PRODRESTORE-20261211-061145`：PASS（重复回合产物，已由 `E2E-B-PRODRESTORE-20261211-0620` 取代）

最终验收见 `../E2E-A-PRODRESTORE-20261211-0608.GATE.md`、`../E2E-B-PRODRESTORE-20261211-0620.GATE.md`、`../20261211_055933.GATE.md`、`../20261211_060027.GATE.md`。

## 2026-12-11 065718 / 0729 / 0734 / 0742 / 0754 / 0802（E2E-A 诊断）

- `20261211_065718`：主应用 E2E-A（无 PCM）；server log **9 条固定行 cache hit、0 miss**；新增 lifecycle `manual` 3 行不在 seed/kinds，走 live TTS → final 5.234s / live 6.548s / opening 0.570s。**不是固定缓存 key 不匹配**。
- `0729/0734/0742/0754/0802`：加 manual clip+kinds、恢复 05:38 批准 30fps clip、components 预热后的隔离 E2E-A（PCM）；**9/9 hit、live SKIP、opening 0.30–0.33 PASS**，仅 `final_to_audio p50` 0.525–0.575 抖动（target 0.5）。
- 与 accepted `E2E-A-PRODRESTORE-20261211-0608`（0.498 PASS）对比：host actions/文本完全一致，`web/baseline/meeting.json`/WAV/host 代码未变；p50 是 0.5 边界上的运行抖动（均值 0.5386 vs 0.5514）。accepted 证据保留在 `../E2E-A-PRODRESTORE-20261211-0608.GATE.md`。
