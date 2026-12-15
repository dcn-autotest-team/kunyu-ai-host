"""客户版单场会后纪要页（web/after-meeting.html）回归。

两层：
- 静态断言：页面只依赖本地资源、不引 control-token / 流程条 / 历史目录 / 返回编导台、
  fetch 走 /api/public/minutes/<token>、错误态与打印/下载入口存在、
  会议资料（PPT）/ 录屏区只走同源 token 路由且无假链接；
  会后语言切换优先公开 token 路由 ?lang=（#466），仅公开路由没处理 lang 时兜底
  /api/host/minutes?meeting_id=&lang=；简繁禁用。
- Playwright：aiohttp 静态 web + 假 /api/public/minutes/<token>（端口 18320，不连 8010），
  验证正常渲染、失效 token、缺 token、缺纪要、空 markdown、网络错误重试、
  打印媒体、移动窄屏、下载与复制链接、无外部请求/无存储写入；
  D3：错误/空态与加载中「复制本页链接」停用，只有正文就绪才可复制；
  B2b 增量：deck/recording 200/404/网络错、页图 token 作用域、打印隐藏视频/页图。
- #328 语言切片：默认中文（无 lang）、公开路由 EN/JA/KO 首译 loading 不阻塞、
  部分未译/不可用混排、400 回退、429 秒数提示、token 410/503 不兜底、
  公开路由忽略 lang 时才兜底 host、快速切换丢弃过期响应、390/1440 44px 无重叠；
  真实路由证据类需 `KUNYU_REAL_MINUTES_LANG=1`（本机 Magpie），默认跳过。
"""
import asyncio
import os
import re
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
SHOTS = ROOT / "test-artifacts" / "product" / "shots"
REAL_LANG_API = os.environ.get("KUNYU_REAL_MINUTES_LANG") == "1"
PORT = int(os.environ.get("KUNYU_B2_PORT", "18320"))

try:
    from aiohttp import web
except Exception:  # pragma: no cover - aiohttp 是运行依赖
    web = None

try:
    from playwright.async_api import async_playwright, expect
except Exception:  # pragma: no cover
    async_playwright = None

GOOD_TOKEN = "good-token-20261211"

# B2b 媒体 fixture：同一套路由按 token 决定 deck/recording 的 200/404/503。
MEDIA_BOTH = "media-both-20261211"
MEDIA_NONE = "media-none-20261211"
DECK_ONLY = "deck-only-20261211"
REC_ONLY = "rec-only-20261211"
MEDIA_FLAKY = "media-flaky-20261211"
DECK_FOREIGN = "deck-foreign-20261211"
MEDIA_MINUTES = {GOOD_TOKEN, MEDIA_BOTH, MEDIA_NONE, DECK_ONLY, REC_ONLY, MEDIA_FLAKY, DECK_FOREIGN}

# C1 隐私回归：生产纪要必带内部「资料依据与缺口」（host/brain.py、host/minutes/summarizer.py），
# 客户页必须隐藏这一段；单独一个 token，避免改动既有 34 条用例的 fixture。
EVIDENCE_TOKEN = "evidence-minutes-20261211"

# R35：空纪要但 meeting 已知起止时间 → 头部保留真实范围；无时间 → 中性文案，不编造。
EMPTY_NO_TIME = "empty-minutes-no-time"
FLAKY_EMPTY = "flaky-empty-token"
NOT_FOUND_WITH_MEETING = "not-found-with-meeting"

# 1x1 PNG：页图存在性足够，避免测试依赖真实 PPT 资产。
PNG_1PX = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)
# 录制 mock 只需要可被 <video> 接受的 200 响应；播放正确性不在本页职责内。
FAKE_MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 24

MARKDOWN = """# 会议纪要 2026-12-11 13:07

## 议程
1. 项目进展（1分钟，done）
2. 联调风险（1分钟，done）
3. 行动确认（1分钟，done）

## 结论（decision）
- 本次会议确认权限与审计接口在周三前完成联调。｜依据：13:06:31 “我们确认由张伟跟进权限，周三完成验收。”

## 待办（action）
- 确认由张伟跟进权限，周三完成验收。｜负责人：张伟｜截止：周三｜依据：13:06:31 “我们确认由张伟跟进权限，周三完成验收。”

## 风险（risk）
- 权限与审计接口依赖第三方排期，存在延期风险。｜负责人：待确认

## 问题（issue）
- 未识别到

## 待确认（open_question）
- 下一项的预算由谁负责?｜负责人：待确认｜依据：13:04:29 “下一项的预算谁负责？”

## 分项摘要
- 第1项「项目进展」：待确认：下一项的预算由谁负责?

## 对话记录
- 13:04:23 后端接口已经完成了百分之八十，剩下的是权限和审计。
- 13:05:38 主持人，请问联调验收定在周几？
- 13:06:31 我们确认由张伟跟进权限，周三完成验收。

## 主持人动作
- 13:04:00 [opening] 各位好，我是本次会议的 AI 主持鲲语。今天有3项议程。
"""

# 生产纪要尾部固定追加的两段内部资料溯源（minutes-doc.js 会渲染成 .md-evidence）。
MARKDOWN_EVIDENCE = MARKDOWN + """
## 资料依据
- [资料1] 资料卡 › 资料卡：权限与审计接口联调记录
- [资料2] 资料卡 › 资料卡：第三方排期邮件

## 资料缺口（待补）
- 预算负责人确认
"""

MEETING = {
    "id": "hidden-meeting-id-not-for-client",
    "title": "产品联调周会",
    "started_at": "2026-12-11T13:04:00+08:00",
    "ended_at": "2026-12-11T13:07:00+08:00",
    "host": "李雷",
}

# #328 后半：GET /api/host/minutes?meeting_id=&lang= 的真实响应形状。
# 译文按小节顺序与原文一一对应（10/11 为内部资料段），页面用原文小节映射继续隐藏。
MARKDOWN_EN = """# Meeting minutes 2026-12-11 13:07

## Agenda
1. Project progress (1 minute, done)
2. Integration risks (1 minute, done)
3. Action confirmation (1 minute, done)

## Conclusion (decision)
- This meeting confirms the permission and audit API integration will be finished by Wednesday. | Evidence: 13:06:31 "We confirm Zhang Wei follows up permissions and acceptance is done on Wednesday."

## Action items (action)
- Zhang Wei follows up permissions; acceptance done by Wednesday. | Owner: Zhang Wei | Due: Wednesday

## Risks (risk)
- The permission and audit API depends on a third-party schedule and may slip. | Owner: TBD

## Issues (issue)
- None identified

## Open questions (open_question)
- Who owns the next budget item? | Owner: TBD

## Section summary
- Item 1 "Project progress": open question on the next budget owner.

## Conversation transcript
- 13:04:23 The backend API is eighty percent complete; permissions and auditing remain.
- 13:05:38 Host, when is the integration acceptance?
- 13:06:31 We confirm Zhang Wei follows up permissions and acceptance is done on Wednesday.

## Host actions
- 13:04:00 [opening] Hello, I am Kunyu, your AI host. Today we have 3 agenda items.

## Source material
- [Source 1] KB card: permission and audit API integration record
- [Source 2] KB card: third-party schedule email

## Data gaps (to fill)
- Budget owner confirmation
"""

# 部分失败：成功的行照常是译文，失败的行保留中文原文 → data.md 是混合稿。
MARKDOWN_EN_PARTIAL = MARKDOWN_EN.replace(
    "This meeting confirms the permission and audit API integration will be finished by Wednesday.",
    "本次会议确认权限与审计接口在周三前完成联调。",
    1,
)

MARKDOWN_JA = """# 会議議事録 2026-12-11 13:07

## 議題
1. プロジェクト進捗（1分、完了）

## 結論（decision）
- 権限と監査の連携を水曜日までに完了することを確認した。

## アクション（action）
- 張偉が権限を担当し、水曜日に受け入れを完了する。

## リスク（risk）
- 第三者のスケジュール次第で遅延する可能性がある。

## 課題（issue）
- なし

## 未確認（open_question）
- 次の予算の担当者は誰か。

## 項目要約
- 第1項「プロジェクト進捗」：予算担当が未確認。

## 会話記録
- 13:04:23 バックエンドAPIは80%完了、残りは権限と監査です。
- 13:06:31 張偉が権限を担当し、水曜日に受け入れ完了です。

## ホストの動作
- 13:04:00 [opening] こんにちは、AIホストの鲲語です。

## 資料根拠
- [資料1] 権限と監査の連絡記録

## 資料の不足
- 予算担当の確認
"""

MARKDOWN_KO = """# 회의록 2026-12-11 13:07

## 안건
1. 프로젝트 진행 (1분, 완료)

## 결론 (decision)
- 권한 및 감사 연동을 수요일까지 완료하기로 확인했습니다.

## 할 일 (action)
- 장웨이가 권한을 담당하고 수요일에 검수를 완료합니다.

## 위험 (risk)
- 제3자 일정에 따라 지연될 수 있습니다.

## 문제 (issue)
- 없음

## 미확인 (open_question)
- 다음 예산 담당자는 누구입니까?

## 항목 요약
- 1번 항목: 예산 담당자 미확인.

## 대화 기록
- 13:04:23 백엔드 API는 80% 완료되었고 권한과 감사가 남았습니다.
- 13:06:31 장웨이가 권한을 담당하고 수요일에 검수를 완료합니다.

## 호스트 동작
- 13:04:00 [opening] 안녕하세요, AI 호스트 쿤위입니다.

## 자료 근거
- [자료1] 권한 및 감사 연동 기록

## 자료 부족
- 예산 담당자 확인
"""

TRANSLATED = {"en": MARKDOWN_EN, "ja": MARKDOWN_JA, "ko": MARKDOWN_KO}

# 语言切片 fixture：token / 内部 meeting id / 中文原文；PUBLIC_LANG 驱动 #466 公开 lang 路由。
LANG_SLOW_TOKEN = "lang-slow-20261215"
LANG_PARTIAL_TOKEN = "lang-partial-20261215"
LANG_UNAVAILABLE_TOKEN = "lang-unavailable-20261215"
LANG_REJECT_TOKEN = "lang-reject-20261215"
LANG_EVIDENCE_TOKEN = "lang-evidence-20261215"
LANG_EXPIRED_TOKEN = "lang-expired-20261215"
LANG_RATE_TOKEN = "lang-rate-20261215"
LANG_503_TOKEN = "lang-503-20261215"
FALLBACK_TOKEN = "lang-fallback-20261215"
FALLBACK_UNAUTH_TOKEN = "lang-fallback-unauth-20261215"
FALLBACK_404_TOKEN = "lang-fallback-404-20261215"
MEETING_PARTIAL = "partial-meeting-328"
MEETING_UNAVAILABLE = "unavailable-meeting-328"
MEETING_REJECT = "reject-meeting-328"
MEETING_SLOW = "slow-meeting-328"
MEETING_EVIDENCE = "evidence-meeting-328"
MEETING_EXPIRED = "expired-meeting-328"
MEETING_RATE = "rate-meeting-328"
MEETING_DOWN = "down-meeting-328"
MEETING_FALLBACK = "fallback-meeting-328"
MEETING_FALLBACK_UNAUTH = "fallback-unauth-meeting-328"
MEETING_FALLBACK_404 = "fallback-404-meeting-328"
# 默认（不带 lang）公开响应：token → (meeting id, 中文 Markdown)。
LANG_PUBLIC = {
    LANG_SLOW_TOKEN: (MEETING_SLOW, MARKDOWN),
    LANG_PARTIAL_TOKEN: (MEETING_PARTIAL, MARKDOWN),
    LANG_UNAVAILABLE_TOKEN: (MEETING_UNAVAILABLE, MARKDOWN),
    LANG_REJECT_TOKEN: (MEETING_REJECT, MARKDOWN),
    LANG_EVIDENCE_TOKEN: (MEETING_EVIDENCE, MARKDOWN_EVIDENCE),
    LANG_EXPIRED_TOKEN: (MEETING_EXPIRED, MARKDOWN),
    LANG_RATE_TOKEN: (MEETING_RATE, MARKDOWN),
    LANG_503_TOKEN: (MEETING_DOWN, MARKDOWN),
    FALLBACK_TOKEN: (MEETING_FALLBACK, MARKDOWN),
    FALLBACK_UNAUTH_TOKEN: (MEETING_FALLBACK_UNAUTH, MARKDOWN),
    FALLBACK_404_TOKEN: (MEETING_FALLBACK_404, MARKDOWN),
}
# #466 公开 token 路由 ?lang= 的 fixture：token → (meeting id, 模式, 中文原文)。
# 公开 lang 路由本身不存在（404 且无 JSON 体）同样兜底控制面。
# ignore_lang = 老部署忽略 lang 仍返回中文且无 data.lang，页面据此兜底控制面。
PUBLIC_LANG = {
    GOOD_TOKEN: (MEETING["id"], "normal", MARKDOWN),
    LANG_SLOW_TOKEN: (MEETING_SLOW, "slow", MARKDOWN),
    LANG_PARTIAL_TOKEN: (MEETING_PARTIAL, "partial", MARKDOWN),
    LANG_UNAVAILABLE_TOKEN: (MEETING_UNAVAILABLE, "unavailable", MARKDOWN),
    LANG_REJECT_TOKEN: (MEETING_REJECT, "reject", MARKDOWN),
    LANG_EVIDENCE_TOKEN: (MEETING_EVIDENCE, "normal", MARKDOWN_EVIDENCE),
    LANG_EXPIRED_TOKEN: (MEETING_EXPIRED, "expired", MARKDOWN),
    LANG_RATE_TOKEN: (MEETING_RATE, "rate", MARKDOWN),
    LANG_503_TOKEN: (MEETING_DOWN, "down", MARKDOWN),
    FALLBACK_TOKEN: (MEETING_FALLBACK, "ignore_lang", MARKDOWN),
    FALLBACK_UNAUTH_TOKEN: (MEETING_FALLBACK_UNAUTH, "ignore_lang", MARKDOWN),
    FALLBACK_404_TOKEN: (MEETING_FALLBACK_404, "route404", MARKDOWN),
}


def _page_text(*parts):
    return "\n".join((WEB / name).read_text(encoding="utf-8") for name in parts)


class AfterMeetingStaticTest(unittest.TestCase):
    """不启动浏览器/服务也能跑的页面契约。"""

    def test_page_exists_and_loads_only_local_assets(self):
        html = (WEB / "after-meeting.html").read_text(encoding="utf-8")
        self.assertIn("/assets/js/after-meeting.js", html)
        self.assertIn("/assets/after-meeting.css", html)
        self.assertIn("/assets/minutes-doc.js", html)
        self.assertIsNone(re.search(r"https?://", html), "页面不得引用外部域（无 CDN/字体）")
        self.assertIn('name="referrer" content="no-referrer"', html)
        self.assertIn('name="robots"', html)

    def test_page_is_standalone_not_console_or_flow(self):
        html = (WEB / "after-meeting.html").read_text(encoding="utf-8")
        js = (WEB / "assets/js/after-meeting.js").read_text(encoding="utf-8")
        forbidden = [
            "control-token.js",
            "minutes/list",
            "minutes/actions",
            "minutes/share",
            "meeting-flow",
            "返回编导台",
            "console-legacy",
            "console-next",
        ]
        for token in forbidden:
            with self.subTest(token=token):
                self.assertNotIn(token, html)
                self.assertNotIn(token, js)

    def test_fetch_contract_path(self):
        js = (WEB / "assets/js/after-meeting.js").read_text(encoding="utf-8")
        self.assertIn("'/api/public/minutes/'", js)
        self.assertIn("encodeURIComponent(TOKEN)", js)
        # #328/#466：默认中文走不带 lang 的公开 token 路由；切译文优先同一公开路由
        # ?lang=，只有公开路由没处理 lang 时才兜底 host minutes 契约。
        self.assertIn("encodeURIComponent(TOKEN) + '?lang='", js)
        self.assertIn("function publicLangOutcome", js)
        self.assertIn("function hostLangOutcome", js)
        self.assertIn("'/api/host/minutes'", js)
        self.assertEqual(js.count("'/api/host/minutes'"), 1, "只允许一个精确的译文端点")
        host_paths = set(re.findall(r"/api/host/[A-Za-z0-9/_-]+", js))
        self.assertEqual(host_paths, {"/api/host/minutes"}, "不得调用其它 host 接口")
        # 双包络：页面契约 ok:true 与后端真实 {code:0,data}，错误码兼容顶层 code / error.code。
        self.assertIn("payload.ok === true || payload.code === 0", js)
        self.assertIn("typeof payload.code === 'string'", js)
        self.assertIn("payload.error.code", js)
        # R36：服务端 404 minutes_not_found 可在顶层带只读 meeting，页面兼容两种位置。
        self.assertIn("payload.meeting || (payload.data && payload.data.meeting)", js)
        self.assertIn("code === 'not_found'", js)
        self.assertIn("code === 'unconfigured'", js)

    def test_language_selector_contract(self):
        html = (WEB / "after-meeting.html").read_text(encoding="utf-8")
        js = (WEB / "assets/js/after-meeting.js").read_text(encoding="utf-8")
        css = (WEB / "assets/after-meeting.css").read_text(encoding="utf-8")

        # 默认中文；en/ja/ko 可选；简繁必须 disabled 并明说不支持，页面里不存在可提交的路径。
        self.assertIn('id="amLangBar"', html)
        self.assertIn('id="amLang"', html)
        self.assertIn('id="amLangStatus"', html)
        self.assertRegex(html, r'<option value="zh" selected>中文</option>')
        for lang in ("en", "ja", "ko"):
            self.assertIn('<option value="%s">' % lang, html)
        for lang in ("zh-Hans", "zh-Hant"):
            tag = re.search(r'<option[^>]*value="%s"[^>]*>.*?</option>' % lang, html)
            self.assertIsNotNone(tag, lang)
            self.assertIn("disabled", tag.group(0))
            self.assertIn("暂不支持简繁转换", tag.group(0))

        # 切语言：公开路由带 lang，host 只做兜底；AbortController/seq 丢弃过期响应。
        self.assertIn("AbortController", js)
        self.assertIn("seq !== langReq.seq", js)
        self.assertIn("'?meeting_id='", js)
        self.assertIn("'&lang='", js)
        self.assertIn("translation_unavailable", js)
        self.assertIn("data.translated", js)
        self.assertIn("data.total", js)
        self.assertIn("data.translated < data.total", js, "部分失败（translated<total）也要提示")
        self.assertIn("正在翻译…", js)
        self.assertIn("部分段落未译", js)
        self.assertIn("暂不支持简繁转换", js)
        self.assertIn("COPY_TRANSLATE_UNAVAILABLE", js)
        self.assertIn("rate_limited", js)
        self.assertIn("retry_after_seconds", js)
        self.assertIn("COPY_RATE_LIMIT", js)
        self.assertIn("{ kind: 'fallback' }", js, "公开路由没处理 lang 才兜底 host")
        self.assertIn("fail(outcome.payload, outcome.status)", js,
                      "token 404/410/503 必须走既有公开错误，不得兜底")
        # 语言切换不得写存储、不得拼 HTML。
        for token in ("localStorage", "sessionStorage", "innerHTML", "console."):
            self.assertNotIn(token, js)

        # 44px 点击高度、移动端可换行、打印隐藏语言条。
        self.assertRegex(css, r"\.am-lang-select\s*\{[^}]*height:\s*44px", )
        self.assertRegex(css, r"@media \(max-width: 760px\)[\s\S]*?\.am-lang-select")
        self.assertRegex(css, r"\.am-top, \.am-actions, \.am-lang, \.am-tabs")

    def test_translated_view_keeps_internal_evidence_hidden(self):
        js = (WEB / "assets/js/after-meeting.js").read_text(encoding="utf-8")
        css = (WEB / "assets/after-meeting.css").read_text(encoding="utf-8")
        # 译文小节名被翻掉后不能再靠 .md-evidence 选择器，页面用原文小节顺序映射继续跳过。
        self.assertIn("function translationLayout", js)
        self.assertIn("layout.evidence[index]", js)
        self.assertIn("am-md-translated", js)
        self.assertIn(".am-md-translated", css)

    def test_hidden_attribute_wins_over_display(self):
        css = (WEB / "assets/after-meeting.css").read_text(encoding="utf-8")
        self.assertRegex(css, r"\[hidden\]\s*\{\s*display:\s*none\s*!important;?\s\}")

    def test_media_contract_paths_and_copy(self):
        # B2b：PPT/录屏只走同源 token 路由；无文件只给空态文案，绝不造假链接。
        js = (WEB / "assets/js/after-meeting.js").read_text(encoding="utf-8")
        html = (WEB / "after-meeting.html").read_text(encoding="utf-8")
        self.assertIn("'/deck'", js)
        self.assertIn("'/recording'", js)
        self.assertIn("DECK_PATH + '/'", js, "页图必须限定在本 token 的 deck 前缀")
        self.assertIn("method: 'HEAD'", js)
        self.assertIn("'Range': 'bytes=0-0'", js, "HEAD 不被允许时退回 Range GET 探测")
        self.assertIn("本场未提供 PPT", js)
        self.assertIn("录屏待生成/待接入", js)
        self.assertIn("img.loading = 'lazy'", js)
        self.assertIn("target = '_blank'", js)
        self.assertIn("'noopener noreferrer'", js)
        self.assertIn("recDownload.download", js)
        self.assertIsNone(re.search(r"https?://", js), "媒体地址不得拼绝对外链")
        self.assertIn('id="amDeckSection"', html)
        self.assertIn('id="amDeckGrid"', html)
        self.assertIn('id="amRecSection"', html)
        self.assertIn('id="amRecVideo"', html)
        self.assertIn('controls preload="metadata" playsinline', html)
        self.assertNotIn("record_start", js)
        self.assertNotIn("record_stop", js)

    def test_media_css_print_and_mobile_rules(self):
        css = (WEB / "assets/after-meeting.css").read_text(encoding="utf-8")
        self.assertIn("repeat(4, minmax(0, 1fr))", css)
        self.assertIn("repeat(2, minmax(0, 1fr))", css, "移动端页图必须 2 列")
        self.assertRegex(
            css,
            r".am-media-retry,\s*\n\s*.am-deck-grid,\s*\n\s*.am-rec-body,\s*\n\s*.am-rec-video,\s*\n\s*.am-rec-download\s*\{\s*display:\s*none\s*!important;?\s*\}",
            "打印必须隐藏重试/页图网格/视频/下载",
        )
        self.assertIn(".am-rec-video", css)
        self.assertIn(".am-deck-item", css)
        self.assertIn(".am-media-print-note:not([hidden])", css)

    def test_error_states_and_exports_exist(self):
        js = (WEB / "assets/js/after-meeting.js").read_text(encoding="utf-8")
        html = (WEB / "after-meeting.html").read_text(encoding="utf-8")
        self.assertIn("这个链接不完整", js)
        self.assertIn("这个查看链接已过期", js)
        self.assertIn("这个查看链接已失效", js)
        self.assertIn("这场会议暂未开放查看", js)
        self.assertNotIn("缺少会议查看参数", js)
        self.assertIn("这场会议没有可查看的纪要", js)
        self.assertIn("minutes_not_found", js)
        self.assertIn("expired_token", js)
        self.assertIn("invalid_token", js)
        # D6：错误/空态把会议时间头部中性化，不允许停留在加载占位文案。
        # R35：空纪要若已拿到真实 meeting 起止时间，则保留该范围，不覆盖成“不可用”。
        self.assertIn("会议时间不可用", js)
        self.assertRegex(
            js,
            r"function showState[\s\S]*?when\.textContent\s*=\s*live\.whenRange\s*\|\|\s*WHEN_UNAVAILABLE",
        )
        self.assertRegex(js, r"var range = rangeText\(started, ended\);\s*live\.whenRange = range")
        self.assertRegex(js, r"function showLoading[\s\S]*?live\.whenRange = ''")
        self.assertIn("未提供会议链接", js)
        self.assertIn("window.print()", js)
        self.assertIn("text/markdown", js)
        self.assertIn("a.download", js)
        self.assertIn('id="amPrint"', html)
        self.assertIn('id="amDownload"', html)
        self.assertIn('id="amRetry"', html)

    def test_copy_button_gated_by_body_state(self):
        # D3：静态契约——只有 showReady 放行「复制本页链接」，错误/空态与加载中停用。
        # D4：HTML 初始态也必须带 disabled，避免渲染顺序下首帧出现可点击亮态。
        # 只取整段按钮开标签再查关键字，属性书写顺序变化不会误报。
        html = (WEB / "after-meeting.html").read_text(encoding="utf-8")
        js = (WEB / "assets/js/after-meeting.js").read_text(encoding="utf-8")
        copy_tags = re.findall(r'<button[^>]*id="amCopy"[^>]*>', html)
        self.assertEqual(len(copy_tags), 1, "#amCopy 按钮应当唯一")
        tokens = copy_tags[0].rstrip("/>").split()
        self.assertTrue(
            any(t == "disabled" or t.startswith("disabled=") for t in tokens),
            f"#amCopy 初始属性必须带 disabled（与 amPrint/amDownload 一致）：{tokens}",
        )
        self.assertRegex(js, r"function showState[\s\S]*?setCopyEnabled\(false\)")
        self.assertRegex(js, r"function showLoading[\s\S]*?setCopyEnabled\(false\)")
        self.assertRegex(js, r"function showReady[\s\S]*?setCopyEnabled\(true\)")
        self.assertIn("if (copyBtn.disabled || !live.loaded) return;", js,
                      "copyLink 自身也要拒绝未就绪状态")

    def test_no_unsafe_html_storage_or_console(self):
        js = (WEB / "assets/js/after-meeting.js").read_text(encoding="utf-8")
        for token in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "localStorage", "sessionStorage"):
            with self.subTest(token=token):
                self.assertNotIn(token, js)
        self.assertNotIn("console.", js)

    def test_print_and_mobile_rules(self):
        css = (WEB / "assets/after-meeting.css").read_text(encoding="utf-8")
        self.assertIn("@media print", css)
        self.assertIn("@media (max-width: 760px)", css)
        self.assertIn(".am-actions", css)
        self.assertIn("display: none !important", css)
        self.assertIn("--am-radius: 26px", css)
        self.assertIn("--am-blur: 16px", css)
        self.assertIn("backdrop-filter: blur(var(--am-blur))", css)
        self.assertIn("width: 16px", css)
        self.assertIn("height: 2px", css)

    def test_internal_evidence_section_is_hidden_from_clients(self):
        # C1 隐私：客户页不得显示「资料依据与缺口」（内部 KB 溯源/待补清单）。
        css = (WEB / "assets/after-meeting.css").read_text(encoding="utf-8")
        self.assertRegex(
            css,
            r"\.am-view\s+\.md-evidence\s*\{[^}]*display:\s*none\s*!important",
            "客户页必须有 .md-evidence 隐藏规则",
        )
        # 该规则是顶层规则，@media print 只强制 .am-view 容器显示，不得把内部段重新显示。
        self.assertNotRegex(
            css,
            r"\.md-evidence[^{}]*\{[^}]*display:\s*(block|flex|grid)\b",
            "不得有任何规则把 .md-evidence 重新显示（含打印视图）",
        )
        doc = (WEB / "assets/minutes-doc.js").read_text(encoding="utf-8")
        self.assertIn("md-section md-evidence", doc, "渲染器确实输出 md-evidence 段，选择器才会命中")


@unittest.skipIf(async_playwright is None, "Playwright is required for after-meeting page checks")
class AfterMeetingBrowserTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        SHOTS.mkdir(parents=True, exist_ok=True)
        self.flaky = {}
        self.app = self._build_app()
        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        try:
            self.site = web.TCPSite(self.runner, "127.0.0.1", PORT)
            await self.site.start()
        except OSError:
            # 端口被占时退回临时端口，断言仍按同一契约执行。
            self.site = web.TCPSite(self.runner, "127.0.0.1", 0)
            await self.site.start()
        self.addAsyncCleanup(self.runner.cleanup)
        sock = self.site._server.sockets[0]
        self.base = "http://127.0.0.1:%d" % sock.getsockname()[1]

        self.pw = await async_playwright().start()
        self.addAsyncCleanup(self.pw.stop)
        options = {}
        if os.getenv("KUNYU_TEST_CHROMIUM"):
            options["executable_path"] = os.environ["KUNYU_TEST_CHROMIUM"]
        self.browser = await self.pw.chromium.launch(headless=True, **options)
        self.addAsyncCleanup(self.browser.close)
        self.context = await self.browser.new_context(
            viewport={"width": 1440, "height": 900}, accept_downloads=True
        )
        await self.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=self.base)
        self.addAsyncCleanup(self.context.close)
        self.page = await self.context.new_page()
        self.page.set_default_timeout(8000)
        self.errors = []
        self.requests = []
        self.console = []
        self.page.on("pageerror", lambda err: self.errors.append(str(err)))
        self.page.on("request", lambda req: self.requests.append(req.url))
        self.page.on("console", lambda msg: self.console.append(msg.text))

    def _build_app(self):
        app = web.Application()

        async def public_lang(token, lang):
            """#466 公开 token 路由 ?lang=：形状照真实中间件（data.md/markdown/lang）。"""
            meeting_id, mode, source = PUBLIC_LANG[token]
            if mode == "reject":
                # 合成 400：页面不允许发出 zh-Hans/Hant，这里用于覆盖 400 回退分支。
                return web.json_response(
                    {"code": "unsupported_lang", "message": "lang 只支持 en/ja/ko/zh",
                     "allowed": ["en", "ja", "ko", "zh"]},
                    status=400,
                )
            if lang not in ("zh", "en", "ja", "ko"):
                return web.json_response(
                    {"code": "unsupported_lang", "message": "lang 只支持 en/ja/ko/zh",
                     "allowed": ["en", "ja", "ko", "zh"]},
                    status=400,
                )
            if mode == "route404":
                # 公开 lang 路由本身不存在：404 且无 JSON 体（aiohttp 默认文本）。
                return web.Response(status=404, text="404: Not Found")
            if mode == "ignore_lang":
                # 老部署/中间件未启用：忽略 lang，仍返回中文且没有 data.lang。
                return web.json_response({"code": 0, "data": {
                    "meeting": dict(MEETING, id=meeting_id), "markdown": source}})
            if mode == "expired":
                return web.json_response({"ok": False, "code": "share_revoked",
                                          "error": {"code": "share_revoked"}}, status=410)
            if mode == "rate":
                return web.json_response({"ok": False, "code": "rate_limited",
                                          "message": "请求过于频繁，请稍后再试",
                                          "retry_after_seconds": 30,
                                          "error": {"code": "rate_limited",
                                                    "retry_after_seconds": 30}},
                                         status=429, headers={"Retry-After": "30"})
            if mode == "down":
                return web.json_response({"ok": False, "code": "unavailable",
                                          "error": {"code": "unavailable"}}, status=503)
            if mode == "slow":
                await asyncio.sleep(1.2 if lang == "en" else 0.12)
            if lang == "zh":
                return web.json_response({"code": 0, "data": {
                    "meeting": dict(MEETING, id=meeting_id), "markdown": source,
                    "md": source, "lang": "zh", "translation_unavailable": False,
                    "translated": 0, "total": 0, "truncated": False}})
            md = TRANSLATED.get(lang, MARKDOWN_EN)
            data = {
                "meeting": dict(MEETING, id=meeting_id), "markdown": md, "md": md,
                "lang": lang, "translation_unavailable": False,
                "translated": 9, "total": 9, "truncated": False,
            }
            if mode == "partial":
                data.update(markdown=MARKDOWN_EN_PARTIAL, md=MARKDOWN_EN_PARTIAL,
                            translated=8, total=33)
            elif mode == "unavailable":
                data.update(markdown=source, md=source, translation_unavailable=True,
                            translated=0, total=33)
            return web.json_response({"code": 0, "data": data})

        async def public_minutes(request):
            token = request.match_info["token"]
            lang = request.query.get("lang")
            if lang is not None and token in PUBLIC_LANG:
                return await public_lang(token, lang)
            if token in LANG_PUBLIC:
                meeting_id, markdown = LANG_PUBLIC[token]
                return web.json_response({
                    "code": 0,
                    "data": {
                        "meeting": dict(MEETING, id=meeting_id),
                        "markdown": markdown,
                    },
                })
            empty = {"ok": True, "data": {"meeting": dict(MEETING), "markdown": ""}}
            good = {"ok": True, "data": {"meeting": dict(MEETING), "markdown": MARKDOWN}}
            if token == EVIDENCE_TOKEN:
                # 带内部「资料依据与缺口」的纪要，专测客户页隐藏规则。
                return web.json_response(
                    {"ok": True, "data": {"meeting": dict(MEETING), "markdown": MARKDOWN_EVIDENCE}}
                )
            if token in MEDIA_MINUTES:
                return web.json_response(good)
            if token == "code-zero":
                # 后端真实成功包络（host_routes.public_minutes）：只有 code:0，没有 ok。
                return web.json_response({"code": 0, "data": {"meeting": dict(MEETING), "markdown": MARKDOWN}})
            if token == "empty-minutes":
                return web.json_response(empty)
            if token == EMPTY_NO_TIME:
                # 只有标题/主持人、没有起止时间：不得编造日期。
                return web.json_response(
                    {"ok": True, "data": {"meeting": {"title": "产品联调周会", "host": "李雷"}, "markdown": ""}}
                )
            if token == FLAKY_EMPTY:
                seen = self.flaky.get(token, 0) + 1
                self.flaky[token] = seen
                if seen == 1:
                    return web.json_response({"ok": False, "error": {"code": "upstream_unavailable"}}, status=503)
                return web.json_response(empty)
            if token == "expired-token":
                return web.json_response({"ok": False, "error": {"code": "expired_token"}}, status=410)
            if token == "invalid-token":
                return web.json_response({"ok": False, "error": {"code": "invalid_token"}}, status=401)
            if token == "unavailable-token":
                return web.json_response({"ok": False, "error": {"code": "share_unavailable"}}, status=403)
            if token == "db-down-token":
                # host_routes.public_minutes 读库异常：503 + code=unavailable。
                return web.json_response({"ok": False, "error": {"code": "unavailable"}}, status=503)
            if token == "no-minutes":
                return web.json_response({"ok": False, "error": {"code": "minutes_not_found"}}, status=404)
            if token == NOT_FOUND_WITH_MEETING:
                # 前瞻：404 错误体里带 meeting 时（服务端将来可这样给），空态也应显示已知时间。
                return web.json_response(
                    {"ok": False, "code": "minutes_not_found", "meeting": dict(MEETING)}, status=404
                )
            if token == "weird-title":
                weird = dict(MEETING, title='  产品/联调:周会*?"<>| 第二行\n')
                return web.json_response({"ok": True, "data": {"meeting": weird, "markdown": MARKDOWN}})
            if token == "flaky-token":
                seen = self.flaky.get(token, 0) + 1
                self.flaky[token] = seen
                if seen == 1:
                    return web.json_response({"ok": False, "error": {"code": "upstream_unavailable"}}, status=503)
                return web.json_response(good)
            return web.json_response({"ok": False, "error": {"code": "invalid_token"}}, status=404)

        app.router.add_get("/api/public/minutes/{token}", public_minutes)

        async def host_minutes_lang(request):
            """按 #457 契约返回 {code:0,data:{md,lang,...}}；仅测试用固定译文。"""
            lang = request.query.get("lang", "")
            meeting_id = request.query.get("meeting_id", "")
            if lang not in ("zh", "en", "ja", "ko") or meeting_id == MEETING_REJECT:
                return web.json_response(
                    {"code": "unsupported_lang", "message": "lang 只支持 en/ja/ko/zh",
                     "allowed": ["en", "ja", "ko", "zh"]},
                    status=400,
                )
            if meeting_id == MEETING_FALLBACK_UNAUTH:
                # 控制面兜底最典型的“安全但不可用”：没配令牌 → 401。
                return web.json_response({"ok": False, "code": "unauthorized"}, status=401)
            if meeting_id == MEETING_SLOW:
                await asyncio.sleep(1.2 if lang == "en" else 0.12)
            if lang == "zh":
                original = MARKDOWN_EVIDENCE if meeting_id == MEETING_EVIDENCE else MARKDOWN
                return web.json_response({"code": 0, "data": {
                    "md": original, "lang": "zh", "translation_unavailable": False,
                    "translated": 0, "total": 0, "truncated": False,
                }})
            md = TRANSLATED.get(lang, MARKDOWN_EN)
            data = {
                "md": md, "lang": lang, "translation_unavailable": False,
                "translated": 9, "total": 9, "truncated": False,
            }
            if meeting_id == MEETING_PARTIAL:
                data.update(md=MARKDOWN_EN_PARTIAL, translation_unavailable=False,
                            translated=8, total=33)
            elif meeting_id == MEETING_UNAVAILABLE:
                data.update(md=MARKDOWN, translation_unavailable=True,
                            translated=0, total=33)
            return web.json_response({"code": 0, "data": data})

        app.router.add_get("/api/host/minutes", host_minutes_lang)

        async def public_deck(request):
            token = request.match_info["token"]
            if token in (MEDIA_BOTH, DECK_ONLY):
                pages = 3
                return web.json_response({
                    "ok": True,
                    "code": 0,
                    "data": {
                        "deck": {"title": "产品联调周会演示稿", "pages": pages},
                        "pages": [
                            "/api/public/minutes/%s/deck/%d.jpg" % (token, i)
                            for i in range(1, pages + 1)
                        ],
                    },
                })
            if token == DECK_FOREIGN:
                # 服务端被污染/被替换时返回外部页图 → 页面必须丢弃，不能外链。
                return web.json_response({
                    "ok": True,
                    "data": {
                        "deck": {"title": "外部页图", "pages": 2},
                        "pages": ["https://evil.example/1.jpg", "//evil.example/2.jpg"],
                    },
                })
            if token == MEDIA_FLAKY:
                seen = self.flaky.get("deck", 0) + 1
                self.flaky["deck"] = seen
                if seen == 1:
                    return web.json_response({"ok": False, "code": "unavailable"}, status=503)
                return web.json_response({
                    "ok": True,
                    "data": {
                        "deck": {"title": "产品联调周会演示稿", "pages": 1},
                        "pages": ["/api/public/minutes/%s/deck/1.jpg" % token],
                    },
                })
            return web.json_response({"ok": False, "code": "deck_not_found"}, status=404)

        async def public_deck_page(request):
            # 页图本身也在 token 作用域内；测试只校验路径与存在性。
            return web.Response(body=PNG_1PX, content_type="image/png")

        async def public_recording(request):
            token = request.match_info["token"]
            if token in (MEDIA_BOTH, REC_ONLY):
                return web.Response(
                    body=FAKE_MP4,
                    content_type="video/mp4",
                    headers={"Accept-Ranges": "bytes"},
                )
            if token == MEDIA_FLAKY:
                seen = self.flaky.get("rec", 0) + 1
                self.flaky["rec"] = seen
                if seen == 1:
                    return web.json_response({"ok": False, "code": "unavailable"}, status=503)
                return web.Response(body=FAKE_MP4, content_type="video/mp4")
            return web.json_response({"ok": False, "code": "recording_not_found"}, status=404)

        app.router.add_get("/api/public/minutes/{token}/deck", public_deck)
        app.router.add_get("/api/public/minutes/{token}/deck/{page}", public_deck_page)
        app.router.add_get("/api/public/minutes/{token}/recording", public_recording)

        async def static(request):
            rel = request.match_info["path"]
            target = (WEB / rel).resolve()
            if not str(target).startswith(str(WEB.resolve())) or not target.is_file():
                return web.Response(status=404)
            return web.FileResponse(target)

        app.router.add_get("/{path:.*}", static)
        return app

    async def open(self, query):
        # 记录存储写入；control token 校验由静态断言覆盖，这里只确认页面不写任何键。
        await self.page.goto(self.base + "/after-meeting.html" + query)
        await self.page.wait_for_load_state("domcontentloaded")

    async def test_normal_renders_title_summary_and_transcript(self):
        await self.open("?t=" + GOOD_TOKEN)
        await expect(self.page.locator("#amTitle")).to_have_text("产品联调周会")
        await expect(self.page.locator("#amWhen")).to_contain_text("2026-12-11")
        # D6：就绪态仍展示正常日期范围（起–止），不能退化成占位/中性文案。
        await expect(self.page.locator("#amWhen")).to_contain_text(re.compile(r"\d{2}:\d{2}–\d{2}:\d{2}"))
        await expect(self.page.locator("#amWhen")).not_to_contain_text("正在读取")
        await expect(self.page.locator("#amHost")).to_have_text("主持人 · 李雷")
        await expect(self.page.locator("#amHost")).to_be_visible()
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amTabs")).to_be_visible()
        await expect(self.page.locator("#amPrint")).to_be_enabled()
        await expect(self.page.locator("#amDownload")).to_be_enabled()
        await expect(self.page.locator("#amCopy")).to_be_enabled()
        summary = self.page.locator("#amViewSummary")
        await expect(summary).to_be_visible()
        await expect(summary).to_contain_text("会议摘要")
        await expect(summary).to_contain_text("待办事项")
        await expect(summary).to_contain_text("确认由张伟跟进权限")
        self.assertNotIn(MEETING["id"], await self.page.content(), "页面不得暴露会议 id")
        await self.page.screenshot(path=str(SHOTS / "B2-01-normal.png"), full_page=True)

        await self.page.locator("#amTabTranscript").click()
        await expect(self.page.locator("#amViewSummary")).to_be_hidden()
        transcript = self.page.locator("#amViewTranscript")
        await expect(transcript).to_be_visible()
        await expect(transcript).to_contain_text("后端接口已经完成了百分之八十")
        await self.page.screenshot(path=str(SHOTS / "B2-02-transcript.png"), full_page=True)

    async def test_code_zero_backend_envelope_renders(self):
        # 真实后端 success body 是 {"code":0,"data":...}；页面必须兼容，不能进错误态。
        await self.open("?t=code-zero")
        await expect(self.page.locator("#amTitle")).to_have_text("产品联调周会")
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amViewSummary")).to_contain_text("会议摘要")
        self.assertEqual(self.errors, [])

    async def test_expired_and_invalid_tokens(self):
        for token, title, screenshot in (
                ("expired-token", "这个查看链接已过期", "B2-03-expired.png"),
                ("invalid-token", "这个查看链接已失效", None)):
            await self.open("?t=" + token)
            await expect(self.page.locator("#amStateTitle")).to_have_text(title)
            await expect(self.page.locator("#amTabs")).to_be_hidden()
            await expect(self.page.locator("#amRetry")).to_be_hidden()
            await expect(self.page.locator("#amPrint")).to_be_disabled()
            await expect(self.page.locator("#amDownload")).to_be_disabled()
            await expect(self.page.locator("#amCopy")).to_be_disabled()
            if screenshot:
                await self.page.screenshot(path=str(SHOTS / screenshot), full_page=True)

    async def test_share_unavailable_is_its_own_state(self):
        await self.open("?t=unavailable-token")
        await expect(self.page.locator("#amStateTitle")).to_have_text("这场会议暂未开放查看")
        await expect(self.page.locator("#amStateText")).to_contain_text("关闭了这场会议的分享")
        await expect(self.page.locator("#amRetry")).to_be_hidden()

    async def test_service_outage_is_not_read_as_share_closed(self):
        # 503 也可能来自读库失败（code=unavailable）：不能套「主办方关闭了分享」，
        # 否则客户会去联系主办方，而实际是服务暂时不可用、等一会就能看。
        await self.open("?t=db-down-token")
        await expect(self.page.locator("#amStateTitle")).to_have_text(
            "暂时无法查看这场会议的纪要，请稍后再试。")
        await expect(self.page.locator("#amStateText")).to_contain_text("纪要服务暂时不可用")
        await expect(self.page.locator("#amRetry")).to_be_visible()

    async def test_error_states_do_not_leave_meeting_time_loading(self):
        # D6：正文进入错误态后，会议时间头部必须中性化，不能停在“正在读取会议时间…”。
        for token, screenshot in (("invalid-token", "D6-invalid-token-header.png"), ("expired-token", None)):
            await self.open("?t=" + token)
            await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "error")
            await expect(self.page.locator("#amWhen")).to_have_text("会议时间不可用")
            await expect(self.page.locator("#amWhen")).not_to_contain_text("正在读取")
            if screenshot:
                await self.page.screenshot(path=str(SHOTS / screenshot), full_page=True)

    async def test_empty_states_do_not_leave_meeting_time_loading(self):
        # D6：服务端只说“没有纪要”（404 minutes_not_found，没有 meeting 数据）时，头部中性化。
        await self.open("?t=no-minutes")
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "empty")
        await expect(self.page.locator("#amWhen")).to_have_text("会议时间不可用")
        await expect(self.page.locator("#amWhen")).not_to_contain_text("正在读取")

    async def test_empty_minutes_keeps_known_meeting_range(self):
        # R35：空 markdown 但 applyMeeting 已拿到真实起止时间 → 客户仍能看到会议时间段。
        await self.open("?t=empty-minutes")
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "empty")
        await expect(self.page.locator("#amWhen")).to_contain_text("2026-12-11")
        await expect(self.page.locator("#amWhen")).to_contain_text(re.compile(r"\d{2}:\d{2}–\d{2}:\d{2}"))
        await expect(self.page.locator("#amWhen")).not_to_contain_text("会议时间不可用")
        await expect(self.page.locator("#amWhen")).not_to_contain_text("正在读取")
        # 正文仍是空纪要说明，复制链接保持停用。
        await expect(self.page.locator("#amStateTitle")).to_have_text("这场会议没有可查看的纪要")
        await expect(self.page.locator("#amCopy")).to_be_disabled()
        await self.page.screenshot(path=str(SHOTS / "R35-empty-known-range.png"), full_page=True)

    async def test_not_found_with_meeting_payload_keeps_known_range(self):
        # R36：404 minutes_not_found 带 meeting（同一有效 token）时，空态显示标题/主持人/时间。
        await self.open("?t=" + NOT_FOUND_WITH_MEETING)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "empty")
        await expect(self.page.locator("#amStateTitle")).to_have_text("这场会议没有可查看的纪要")
        await expect(self.page.locator("#amTitle")).to_have_text("产品联调周会")
        await expect(self.page.locator("#amHost")).to_have_text("主持人 · 李雷")
        await expect(self.page.locator("#amHost")).to_be_visible()
        await expect(self.page.locator("#amWhen")).to_contain_text("2026-12-11")
        await expect(self.page.locator("#amWhen")).not_to_contain_text("会议时间不可用")
        await expect(self.page.locator("#amWhen")).not_to_contain_text("正在读取")
        # 没有正文就不得放行下载/复制/打印。
        await expect(self.page.locator("#amCopy")).to_be_disabled()
        await expect(self.page.locator("#amDownload")).to_be_disabled()
        await self.page.screenshot(path=str(SHOTS / "R36-not-found-known-meeting.png"), full_page=True)

    async def test_empty_minutes_without_time_stays_neutral(self):
        # R35：没有真实 meeting 时间时只给中性文案，绝不编造日期。
        await self.open("?t=" + EMPTY_NO_TIME)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "empty")
        await expect(self.page.locator("#amWhen")).to_have_text("会议时间不可用")
        await expect(self.page.locator("#amWhen")).not_to_contain_text("2026")
        await expect(self.page.locator("#amWhen")).not_to_contain_text("正在读取")

    async def test_error_retry_into_empty_keeps_known_meeting_range(self):
        # R35 + D6：错误态先中性化；重试进入空纪要时头部恢复真实范围，而不是停在“不可用”。
        await self.open("?t=" + FLAKY_EMPTY)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "error")
        await expect(self.page.locator("#amWhen")).to_have_text("会议时间不可用")
        await self.page.locator("#amRetry").click()
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "empty")
        await expect(self.page.locator("#amWhen")).to_contain_text("2026-12-11")
        await expect(self.page.locator("#amWhen")).not_to_contain_text("会议时间不可用")

    async def test_network_error_keeps_meeting_time_neutral_then_recovers(self):
        # D6：网络错误（可重试）同样中性化；重试成功后头部恢复真实日期范围。
        await self.open("?t=flaky-token")
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "error")
        await expect(self.page.locator("#amWhen")).to_have_text("会议时间不可用")
        await self.page.locator("#amRetry").click()
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amWhen")).to_contain_text("2026-12-11")
        await expect(self.page.locator("#amWhen")).not_to_contain_text("正在读取")

    async def test_missing_token_is_incomplete_style(self):
        await self.open("")
        await expect(self.page.locator("#amStateTitle")).to_have_text("这个链接不完整")
        await expect(self.page.locator("#amStateText")).to_contain_text("这个链接不完整，请向会议主办方")
        await expect(self.page.locator("#amRetry")).to_be_hidden()
        # D6：缺参数分支保留自己的具体文案，不被通用的“会议时间不可用”覆盖。
        await expect(self.page.locator("#amWhen")).to_have_text("未提供会议链接")
        # D3：无 token 时复制链接也必须停用，否则会复制出一条打不开的地址。
        await expect(self.page.locator("#amCopy")).to_be_disabled()
        await self.page.screenshot(path=str(SHOTS / "D3-copy-disabled-no-token.png"), full_page=True)

    async def test_minutes_not_found(self):
        await self.open("?t=no-minutes")
        await expect(self.page.locator("#amStateTitle")).to_have_text("这场会议没有可查看的纪要")
        await expect(self.page.locator("#amPrint")).to_be_disabled()
        await expect(self.page.locator("#amCopy")).to_be_disabled()
        await self.page.screenshot(path=str(SHOTS / "B2-04-no-minutes.png"), full_page=True)

    async def test_empty_markdown_does_not_white_screen(self):
        await self.open("?t=empty-minutes")
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "empty")
        await expect(self.page.locator("#amStateTitle")).to_have_text("这场会议没有可查看的纪要")
        await expect(self.page.locator("#amSkeleton")).to_be_hidden()
        await expect(self.page.locator("#amCopy")).to_be_disabled()
        box = await self.page.locator(".am-card").bounding_box()
        self.assertIsNotNone(box)
        self.assertGreater(box["height"], 200, "空纪要时页面仍有可读状态区，不能白屏")

    async def test_network_error_retry_recovers(self):
        await self.open("?t=flaky-token")
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "error")
        await expect(self.page.locator("#amRetry")).to_be_visible()
        await expect(self.page.locator("#amCopy")).to_be_disabled()
        await self.page.locator("#amRetry").click()
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amTitle")).to_have_text("产品联调周会")
        await expect(self.page.locator("#amRetry")).to_be_hidden()
        await expect(self.page.locator("#amCopy")).to_be_enabled()

    async def test_print_media_hides_toolbar_and_shows_both_views(self):
        await self.open("?t=" + GOOD_TOKEN)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await self.page.emulate_media(media="print")
        await expect(self.page.locator("#amPrint")).to_be_hidden()
        await expect(self.page.locator("#amTabs")).to_be_hidden()
        await expect(self.page.locator("#amCopy")).to_be_hidden()
        await expect(self.page.locator("#amViewSummary")).to_be_visible()
        await expect(self.page.locator("#amViewTranscript")).to_be_visible()
        await expect(self.page.locator("#amViewTranscript")).to_contain_text("文字记录")
        await expect(self.page.locator("#amViewTranscript")).to_contain_text("后端接口已经完成了百分之八十")
        await self.page.screenshot(path=str(SHOTS / "B2-05-print.png"), full_page=True)
        await self.page.emulate_media(media="screen")

    async def test_internal_evidence_section_hidden_on_screen_and_print(self):
        # C1 隐私回归：真实生产纪要带「资料依据与缺口」，客户页屏幕/打印都不得显示。
        await self.open("?t=" + EVIDENCE_TOKEN)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        summary = self.page.locator("#amViewSummary")
        await expect(summary).to_contain_text("会议摘要")
        await expect(summary).to_contain_text("待办事项")
        await expect(summary).to_contain_text("确认由张伟跟进权限")
        evidence = self.page.locator("#amViewSummary .md-evidence")
        self.assertEqual(await evidence.count(), 1, "fixture 必须真实生成 .md-evidence 节点")
        await expect(evidence).to_be_hidden()
        self.assertEqual(
            "none", await evidence.evaluate("el => getComputedStyle(el).display"),
            "屏幕视图必须 display:none",
        )
        screen_text = await summary.inner_text()
        self.assertNotIn("资料依据与缺口", screen_text)
        self.assertNotIn("待补资料", screen_text)
        await self.page.screenshot(path=str(SHOTS / "C1-after-meeting-no-evidence.png"), full_page=True)

        # 文字记录仍正常（隐藏的是内部证据段，不影响转写）。
        await self.page.locator("#amTabTranscript").click()
        transcript = self.page.locator("#amViewTranscript")
        await expect(transcript).to_be_visible()
        await expect(transcript).to_contain_text("后端接口已经完成了百分之八十")
        self.assertEqual(await self.page.locator("#amViewTranscript .md-evidence").count(), 0)

        # 打印视图：两段全出，但内部证据段仍隐藏。
        await self.page.emulate_media(media="print")
        await expect(self.page.locator("#amViewSummary")).to_be_visible()
        await expect(self.page.locator("#amViewTranscript")).to_be_visible()
        await expect(evidence).to_be_hidden()
        self.assertEqual(
            "none", await evidence.evaluate("el => getComputedStyle(el).display"),
            "打印视图同样不得显示 .md-evidence",
        )
        print_text = await summary.inner_text()
        self.assertNotIn("资料依据与缺口", print_text)
        await self.page.screenshot(
            path=str(SHOTS / "C1-after-meeting-no-evidence-print.png"), full_page=True
        )
        await self.page.emulate_media(media="screen")
        self.assertEqual(self.errors, [])

    async def test_download_markdown_uses_blob_and_filename(self):
        await self.open("?t=" + GOOD_TOKEN)
        await expect(self.page.locator("#amDownload")).to_be_enabled()
        await self.page.evaluate(
            """() => {
                window.__amCapture = {};
                const original = URL.createObjectURL;
                URL.createObjectURL = function (blob) {
                    window.__amCapture.type = blob.type;
                    window.__amCapture.size = blob.size;
                    return original.call(URL, blob);
                };
                const click = HTMLAnchorElement.prototype.click;
                HTMLAnchorElement.prototype.click = function () {
                    window.__amCapture.name = this.download;
                    window.__amCapture.scheme = this.href.slice(0, 5);
                };
                window.__amRestore = () => { HTMLAnchorElement.prototype.click = click; };
            }"""
        )
        await self.page.locator("#amDownload").click()
        capture = await self.page.evaluate("() => window.__amCapture")
        await self.page.evaluate("() => window.__amRestore()")
        self.assertTrue(capture.get("name", "").endswith(".md"), capture)
        self.assertIn("text/markdown", capture.get("type", ""))
        self.assertGreater(capture.get("size", 0), 100)
        self.assertEqual(capture.get("scheme"), "blob:")

    async def test_copy_link_copies_current_url(self):
        await self.open("?t=" + GOOD_TOKEN)
        await self.page.bring_to_front()
        await self.page.locator("#amCopy").click()
        await expect(self.page.locator("#amCopy")).to_have_text("已复制链接")
        try:
            copied = await self.page.evaluate("() => navigator.clipboard.readText()")
        except Exception:
            return
        self.assertIn("after-meeting.html?t=" + GOOD_TOKEN, copied)

    async def test_copy_disabled_while_loading_then_enabled_on_ready(self):
        # D3：加载中也要停用，正文 ready 后才放行（用阻塞路由稳定观察 loading 态）。
        release = asyncio.Event()
        pattern = "**/api/public/minutes/%s" % GOOD_TOKEN

        async def hold(route):
            await release.wait()
            await route.continue_()

        await self.page.route(pattern, hold)
        await self.open("?t=" + GOOD_TOKEN)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "loading")
        await expect(self.page.locator("#amCopy")).to_be_disabled()
        release.set()
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amCopy")).to_be_enabled()

    async def test_disabled_copy_click_does_not_write_clipboard(self):
        # D3：错误态按钮即使被程序化点击，也不能复制坏链接、不能闪「已复制」。
        await self.open("")
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "error")
        await expect(self.page.locator("#amCopy")).to_be_disabled()
        copied = await self.page.evaluate(
            """async () => {
                try { await navigator.clipboard.writeText('SENTINEL-BEFORE'); } catch (err) {}
                document.getElementById('amCopy').click();
                try { return await navigator.clipboard.readText(); } catch (err) { return 'unreadable'; }
            }"""
        )
        self.assertIn(copied, ("SENTINEL-BEFORE", "unreadable"), "停用态点击不得改写剪贴板")
        await expect(self.page.locator("#amCopy")).to_have_text("复制本页链接")

    async def test_mobile_narrow_is_single_column(self):
        await self.page.set_viewport_size({"width": 390, "height": 844})
        await self.open("?t=" + GOOD_TOKEN)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        overflow = await self.page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
        self.assertLessEqual(overflow, 1, "窄屏不得横向溢出")
        tabs_width = await self.page.evaluate("() => document.getElementById('amTabs').getBoundingClientRect().width")
        card_width = await self.page.evaluate("() => Math.round(document.querySelector('.am-card').getBoundingClientRect().width)")
        self.assertGreater(tabs_width, card_width * 0.85, "窄屏 tab 占满可用宽度")
        await self.page.screenshot(path=str(SHOTS / "B2-06-mobile.png"), full_page=True)

    async def test_no_external_requests_no_console_token_no_page_errors(self):
        await self.open("?t=" + GOOD_TOKEN)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        external = [url for url in self.requests if not url.startswith(self.base)]
        self.assertEqual(external, [], "页面不得发起跨域请求")
        self.assertEqual([m for m in self.console if GOOD_TOKEN in m], [])
        self.assertEqual(self.errors, [])
        storage = await self.page.evaluate(
            "() => Object.keys({...localStorage, ...sessionStorage}).filter(k => k !== 'kunyu_theme')"
        )
        self.assertEqual(storage, [], "页面不得写业务/令牌类存储")

    async def test_body_has_no_control_token_reader(self):
        await self.open("?t=" + GOOD_TOKEN)
        has_reader = await self.page.evaluate(
            "() => typeof window.KunyuControlToken !== 'undefined' || typeof window.controlToken === 'function'"
        )
        self.assertFalse(has_reader, "客户版页面不加载 control-token.js")

    # ── B2b：会议资料（PPT）/ 会议录屏 ───────────────────────────
    async def test_media_both_renders_deck_and_recording(self):
        await self.open("?t=" + MEDIA_BOTH)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")

        deck = self.page.locator("#amDeckSection")
        await expect(deck).to_be_visible()
        await expect(deck).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amDeckHeading")).to_have_text("会议资料（PPT）")
        await expect(self.page.locator("#amDeckMeta")).to_have_text("产品联调周会演示稿 · 共 3 页")
        await expect(self.page.locator("#amDeckNote")).to_be_hidden()

        items = self.page.locator(".am-deck-item")
        self.assertEqual(await items.count(), 3)
        prefix = "/api/public/minutes/%s/deck/" % MEDIA_BOTH
        for i in range(3):
            href = await items.nth(i).get_attribute("href")
            self.assertTrue(href.startswith(prefix), href)
            self.assertEqual(await items.nth(i).get_attribute("target"), "_blank")
            self.assertIn("noopener", await items.nth(i).get_attribute("rel"))
            img = items.nth(i).locator("img")
            self.assertEqual(await img.get_attribute("src"), href)
            self.assertEqual(await img.get_attribute("loading"), "lazy")
            self.assertEqual(await img.get_attribute("alt"), "会议资料第 %d 页" % (i + 1))

        rec = self.page.locator("#amRecSection")
        await expect(rec).to_be_visible()
        await expect(rec).to_have_attribute("data-state", "ready")
        rec_url = "/api/public/minutes/%s/recording" % MEDIA_BOTH
        self.assertEqual(await self.page.locator("#amRecVideo").get_attribute("src"), rec_url)
        self.assertEqual(await self.page.locator("#amRecDownload").get_attribute("href"), rec_url)
        download_name = await self.page.locator("#amRecDownload").get_attribute("download")
        self.assertTrue(download_name.endswith(".mp4"), download_name)
        self.assertNotIn(MEDIA_BOTH, download_name, "下载文件名不得带 token")
        await expect(self.page.locator("#amRecBody")).to_be_visible()
        await expect(self.page.locator("#amDeckRetry")).to_be_hidden()
        await expect(self.page.locator("#amRecRetry")).to_be_hidden()
        await expect(self.page.locator("#amRecPrintNote")).to_be_hidden()

        # 页图请求只在同源 token 前缀下；不暴露内部 meeting id。
        page_requests = [u for u in self.requests if "/deck/" in u]
        for url in page_requests:
            self.assertTrue(url.startswith(self.base + prefix), url)
        self.assertNotIn(MEETING["id"], await self.page.content())
        external = [u for u in self.requests if not u.startswith(self.base)]
        self.assertEqual(external, [])
        self.assertEqual(self.errors, [])
        await self.page.screenshot(path=str(SHOTS / "B2b-01-media-1440.png"), full_page=True)

    async def test_deck_page_opens_in_new_tab(self):
        await self.open("?t=" + MEDIA_BOTH)
        await expect(self.page.locator("#amDeckSection")).to_have_attribute("data-state", "ready")
        async with self.page.expect_popup() as popup_info:
            await self.page.locator(".am-deck-item").first.click()
        popup = await popup_info.value
        await popup.wait_for_load_state("domcontentloaded")
        self.assertTrue(
            popup.url.startswith(self.base + "/api/public/minutes/%s/deck/1" % MEDIA_BOTH),
            popup.url,
        )
        await popup.close()

    async def test_recording_download_filename_has_no_token(self):
        await self.open("?t=" + MEDIA_BOTH)
        await expect(self.page.locator("#amRecSection")).to_have_attribute("data-state", "ready")
        async with self.page.expect_download() as download_info:
            await self.page.locator("#amRecDownload").click()
        download = await download_info.value
        name = download.suggested_filename
        self.assertTrue(name.endswith(".mp4"), name)
        self.assertNotIn(MEDIA_BOTH, name, "下载文件名不得带 token")

    async def test_media_absent_states_have_no_fake_links(self):
        await self.open("?t=" + MEDIA_NONE)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amDeckSection")).to_be_visible()
        await expect(self.page.locator("#amDeckSection")).to_have_attribute("data-state", "empty")
        await expect(self.page.locator("#amDeckNote")).to_have_text("本场未提供 PPT")
        await expect(self.page.locator("#amDeckHint")).to_contain_text("主办方没有为这场会议上传演示资料")
        self.assertEqual(await self.page.locator("#amDeckGrid img").count(), 0)
        await expect(self.page.locator("#amDeckGrid")).to_be_hidden()
        await expect(self.page.locator("#amDeckMeta")).to_be_hidden()
        await expect(self.page.locator("#amDeckRetry")).to_be_hidden()

        rec = self.page.locator("#amRecSection")
        await expect(rec).to_be_visible()
        await expect(rec).to_have_attribute("data-state", "empty")
        await expect(self.page.locator("#amRecNote")).to_have_text("录屏待生成/待接入")
        await expect(self.page.locator("#amRecHint")).to_contain_text("尚未生成或尚未接入")
        self.assertIsNone(await self.page.locator("#amRecVideo").get_attribute("src"))
        await expect(self.page.locator("#amRecBody")).to_be_hidden()
        await expect(self.page.locator("#amRecPrintNote")).to_be_hidden()
        await expect(self.page.locator("#amRecRetry")).to_be_hidden()
        self.assertEqual(await self.page.locator("a[href*='/recording']").count(), 0)
        self.assertEqual(await self.page.locator("a[href*='/deck/']").count(), 0)
        self.assertNotIn(MEETING["id"], await self.page.content())
        await self.page.screenshot(path=str(SHOTS / "B2b-02-none-1440.png"), full_page=True)

    async def test_media_sections_are_independent(self):
        await self.open("?t=" + DECK_ONLY)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amDeckSection")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amRecSection")).to_have_attribute("data-state", "empty")
        await expect(self.page.locator("#amRecNote")).to_have_text("录屏待生成/待接入")
        self.assertIsNone(await self.page.locator("#amRecVideo").get_attribute("src"))

        await self.open("?t=" + REC_ONLY)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amDeckSection")).to_have_attribute("data-state", "empty")
        await expect(self.page.locator("#amDeckNote")).to_have_text("本场未提供 PPT")
        await expect(self.page.locator("#amDeckGrid img")).to_be_hidden()
        await expect(self.page.locator("#amRecSection")).to_have_attribute("data-state", "ready")
        self.assertEqual(
            await self.page.locator("#amRecVideo").get_attribute("src"),
            "/api/public/minutes/%s/recording" % REC_ONLY,
        )

    async def test_media_server_error_retry_recovers(self):
        await self.open("?t=" + MEDIA_FLAKY)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amDeckSection")).to_have_attribute("data-state", "error")
        await expect(self.page.locator("#amDeckRetry")).to_be_visible()
        await expect(self.page.locator("#amRecSection")).to_have_attribute("data-state", "error")
        await expect(self.page.locator("#amRecRetry")).to_be_visible()
        # 单区重试不崩、且各恢复各的
        await self.page.locator("#amDeckRetry").click()
        await expect(self.page.locator("#amDeckSection")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amDeckRetry")).to_be_hidden()
        await self.page.locator("#amRecRetry").click()
        await expect(self.page.locator("#amRecSection")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amRecRetry")).to_be_hidden()
        self.assertEqual(self.errors, [])

    async def test_media_network_abort_is_recoverable(self):
        deck_pattern = "**/api/public/minutes/%s/deck" % MEDIA_BOTH
        rec_pattern = "**/api/public/minutes/%s/recording" % MEDIA_BOTH

        async def abort(route):
            await route.abort()

        await self.page.route(deck_pattern, abort)
        await self.page.route(rec_pattern, abort)
        await self.open("?t=" + MEDIA_BOTH)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amDeckSection")).to_have_attribute("data-state", "error")
        await expect(self.page.locator("#amRecSection")).to_have_attribute("data-state", "error")
        await expect(self.page.locator("#amDeckRetry")).to_be_visible()
        await expect(self.page.locator("#amRecRetry")).to_be_visible()
        self.assertEqual(self.errors, [], "网络中断不得抛页面异常")

        await self.page.unroute(deck_pattern)
        await self.page.unroute(rec_pattern)
        await self.page.locator("#amDeckRetry").click()
        await self.page.locator("#amRecRetry").click()
        await expect(self.page.locator("#amDeckSection")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amRecSection")).to_have_attribute("data-state", "ready")

    async def test_deck_page_urls_must_stay_token_scoped(self):
        await self.open("?t=" + DECK_FOREIGN)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amDeckSection")).to_have_attribute("data-state", "empty")
        await expect(self.page.locator("#amDeckNote")).to_have_text("本场未提供 PPT")
        self.assertEqual(await self.page.locator("#amDeckGrid img").count(), 0)
        self.assertNotIn("evil.example", await self.page.content())
        external = [u for u in self.requests if not u.startswith(self.base)]
        self.assertEqual(external, [], "外部页图不得被请求")

    async def test_print_keeps_media_summary_without_video_or_grid(self):
        await self.open("?t=" + MEDIA_BOTH)
        await expect(self.page.locator("#amDeckSection")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amRecSection")).to_have_attribute("data-state", "ready")
        await self.page.emulate_media(media="print")
        await expect(self.page.locator("#amDeckHeading")).to_be_visible()
        await expect(self.page.locator("#amDeckMeta")).to_be_visible()
        await expect(self.page.locator("#amDeckGrid")).to_be_hidden()
        await expect(self.page.locator("#amRecBody")).to_be_hidden()
        await expect(self.page.locator("#amRecPrintNote")).to_be_visible()
        await expect(self.page.locator("#amRecVideo")).to_be_hidden()
        await expect(self.page.locator("#amRecDownload")).to_be_hidden()
        await expect(self.page.locator("#amDeckRetry")).to_be_hidden()
        await expect(self.page.locator("#amRecRetry")).to_be_hidden()
        await expect(self.page.locator("#amViewSummary")).to_be_visible()
        await expect(self.page.locator("#amLangBar")).to_be_hidden()

        await expect(self.page.locator("#amViewTranscript")).to_be_visible()
        await self.page.screenshot(path=str(SHOTS / "B2b-05-print.png"), full_page=True)
        await self.page.emulate_media(media="screen")

    async def test_media_mobile_two_columns_no_overflow(self):
        await self.page.set_viewport_size({"width": 390, "height": 844})
        await self.open("?t=" + MEDIA_BOTH)
        await expect(self.page.locator("#amDeckSection")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amRecSection")).to_have_attribute("data-state", "ready")
        columns = await self.page.evaluate(
            "() => getComputedStyle(document.getElementById('amDeckGrid')).gridTemplateColumns.split(' ').length"
        )
        self.assertEqual(columns, 2, "窄屏页图必须 2 列")
        overflow = await self.page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
        self.assertLessEqual(overflow, 1, "窄屏不得横向溢出")
        video_width = await self.page.evaluate(
            "() => Math.round(document.getElementById('amRecVideo').getBoundingClientRect().width)"
        )
        card_width = await self.page.evaluate(
            "() => Math.round(document.querySelector('.am-card').getBoundingClientRect().width)"
        )
        self.assertLessEqual(video_width, card_width)
        await self.page.screenshot(path=str(SHOTS / "B2b-03-media-390.png"), full_page=True)

    async def test_media_absent_mobile_has_no_overflow(self):
        await self.page.set_viewport_size({"width": 390, "height": 844})
        await self.open("?t=" + MEDIA_NONE)
        await expect(self.page.locator("#amDeckSection")).to_have_attribute("data-state", "empty")
        await expect(self.page.locator("#amRecSection")).to_have_attribute("data-state", "empty")
        overflow = await self.page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
        self.assertLessEqual(overflow, 1)
        await self.page.screenshot(path=str(SHOTS / "B2b-04-none-390.png"), full_page=True)

    # ── #328 后半：语言切换 ────────────────────────────────────
    async def test_language_default_is_chinese_and_variants_disabled(self):
        await self.open("?t=" + GOOD_TOKEN)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        bar = self.page.locator("#amLangBar")
        await expect(bar).to_be_visible()
        await expect(self.page.locator("#amLang")).to_have_value("zh")
        self.assertEqual(await self.page.locator("#amLang option").count(), 6)
        disabled = await self.page.evaluate(
            "() => [...document.querySelectorAll('#amLang option')].filter(o => o.disabled).map(o => o.value)"
        )
        self.assertEqual(disabled, ["zh-Hans", "zh-Hant"])
        labels = await self.page.evaluate(
            "() => [...document.querySelectorAll('#amLang option')].filter(o => o.disabled).map(o => o.textContent)"
        )
        for label in labels:
            self.assertIn("暂不支持简繁转换", label)
        height = await self.page.evaluate(
            "() => document.getElementById('amLang').getBoundingClientRect().height"
        )
        self.assertGreaterEqual(height, 44, "语言选择器点击高度必须 ≥44")
        host_requests = [u for u in self.requests if "/api/host/minutes" in u]
        self.assertEqual(host_requests, [], "默认中文不得调用译文接口")
        public_lang = [u for u in self.requests if "/api/public/minutes/" in u and "lang=" in u]
        self.assertEqual(public_lang, [], "默认中文请求不得带 lang 参数（与旧报文一致）")
        await self.page.screenshot(path=str(SHOTS / "328-01-lang-zh.png"), full_page=True)

    async def test_language_switch_to_english_and_back(self):
        await self.open("?t=" + GOOD_TOKEN)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await self.page.select_option("#amLang", "en")
        await expect(self.page.locator("#amLang")).to_have_value("en")
        await expect(self.page.locator("#amLangStatus")).to_be_hidden()
        summary = self.page.locator("#amViewSummary")
        await expect(summary).to_contain_text("This meeting confirms")
        await expect(summary).to_contain_text("Agenda")
        await expect(summary).not_to_contain_text("本次会议确认")

        await self.page.locator("#amTabTranscript").click()
        transcript = self.page.locator("#amViewTranscript")
        await expect(transcript).to_be_visible()
        await expect(transcript).to_contain_text("Conversation transcript")
        await expect(transcript).to_contain_text("eighty percent complete")
        await expect(summary).to_be_hidden()

        await self.page.select_option("#amLang", "zh")
        # 当前 tab 仍是“文字记录”：切回中文应就地恢复中文转写。
        await expect(transcript).to_contain_text("后端接口已经完成了百分之八十")
        await expect(transcript).not_to_contain_text("eighty percent complete")
        await self.page.locator("#amTabSummary").click()
        await expect(summary).to_be_visible()
        await expect(summary).to_contain_text("会议摘要")
        await expect(summary).to_contain_text("本次会议确认")
        await expect(summary).not_to_contain_text("This meeting confirms")
        # #466：切译文优先公开 token 路由，不再调用控制面 host 端点。
        public_lang = [u for u in self.requests if "lang=en" in u]
        self.assertEqual(len(public_lang), 1, "切换英文只发一次公开 lang 请求")
        self.assertIn("/api/public/minutes/%s?lang=en" % GOOD_TOKEN, public_lang[0])
        host_requests = [u for u in self.requests if "/api/host/minutes" in u]
        self.assertEqual(host_requests, [], "公开路由可用时不得兜底控制面")
        self.assertEqual(len([u for u in self.requests if "lang=" in u]), 1,
                         "切回中文复用原文，不再请求译文")
        self.assertEqual(self.errors, [])
        await self.page.screenshot(path=str(SHOTS / "328-02-lang-en.png"), full_page=True)

    async def test_language_translation_loading_keeps_page_unblocked(self):
        await self.open("?t=" + LANG_SLOW_TOKEN)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await self.page.select_option("#amLang", "en")
        status = self.page.locator("#amLangStatus")
        await expect(status).to_be_visible()
        await expect(status).to_have_text("正在翻译…")
        await expect(self.page.locator("#amLang")).to_have_attribute("aria-busy", "true")
        await expect(self.page.locator("#amLang")).to_be_enabled()
        # 首译 1.2s：正文仍是可读的中文，不换骨架、不阻塞页面。
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amViewSummary")).to_contain_text("会议摘要")
        await self.page.screenshot(path=str(SHOTS / "328-03-lang-loading.png"), full_page=True)

        await expect(self.page.locator("#amViewSummary")).to_contain_text("This meeting confirms")
        await expect(status).to_be_hidden()
        await expect(self.page.locator("#amLang")).to_have_attribute("aria-busy", "false")
        self.assertEqual(self.errors, [])

    async def test_language_partial_failure_shows_one_notice_and_mixed_text(self):
        await self.open("?t=" + LANG_PARTIAL_TOKEN)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await self.page.select_option("#amLang", "en")
        status = self.page.locator("#amLangStatus")
        await expect(status).to_be_visible()
        await expect(status).to_have_text("部分段落未译（8/33 段）")
        self.assertEqual(await status.count(), 1, "只允许一条部分未译提示")
        summary = self.page.locator("#amViewSummary")
        await expect(summary).to_contain_text("Zhang Wei follows up permissions")
        await expect(summary).to_contain_text("本次会议确认")
        page_text = await self.page.locator("body").inner_text()
        for raw in ("timeout", "llm_error", "ConnectionError", "unsupported_lang"):
            self.assertNotIn(raw, page_text)
        await self.page.screenshot(path=str(SHOTS / "328-04-lang-partial.png"), full_page=True)

    async def test_language_unavailable_keeps_source_and_never_claims_full_translation(self):
        await self.open("?t=" + LANG_UNAVAILABLE_TOKEN)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await self.page.select_option("#amLang", "en")
        status = self.page.locator("#amLangStatus")
        await expect(status).to_have_text("部分段落未译（0/33 段）")
        summary = self.page.locator("#amViewSummary")
        await expect(summary).to_contain_text("本次会议确认")
        await expect(summary).not_to_contain_text("This meeting confirms")
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        page_text = await self.page.locator("body").inner_text()
        for raw in ("timeout", "llm_error", "ConnectionError", "网络异常"):
            self.assertNotIn(raw, page_text)
        await self.page.screenshot(path=str(SHOTS / "328-05-lang-unavailable.png"), full_page=True)

    async def test_language_400_unsupported_reverts_without_raw_error(self):
        await self.open("?t=" + LANG_REJECT_TOKEN)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await self.page.select_option("#amLang", "en")
        status = self.page.locator("#amLangStatus")
        await expect(status).to_have_text("暂不支持简繁转换")
        await expect(self.page.locator("#amLang")).to_have_value("zh")
        await expect(self.page.locator("#amViewSummary")).to_contain_text("会议摘要")
        page_text = await self.page.locator("body").inner_text()
        self.assertNotIn("unsupported_lang", page_text)
        self.assertNotIn("lang 只支持", page_text)
        self.assertNotIn("部分段落未译", page_text)
        await self.page.screenshot(path=str(SHOTS / "328-06-lang-unsupported.png"), full_page=True)

    async def test_rapid_language_switch_ignores_stale_response(self):
        await self.open("?t=" + LANG_SLOW_TOKEN)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await self.page.select_option("#amLang", "en")
        await expect(self.page.locator("#amLangStatus")).to_have_text("正在翻译…")
        await self.page.select_option("#amLang", "ja")
        await expect(self.page.locator("#amLang")).to_have_value("ja")
        summary = self.page.locator("#amViewSummary")
        await expect(summary).to_contain_text("権限と監査")
        await expect(summary).not_to_contain_text("This meeting confirms")
        await expect(self.page.locator("#amLangStatus")).to_be_hidden()
        await expect(self.page.locator("#amLang")).to_have_attribute("aria-busy", "false")
        self.assertEqual(self.errors, [])
        await self.page.screenshot(path=str(SHOTS / "328-07-lang-rapid-ja.png"), full_page=True)

    async def test_language_falls_back_to_host_only_when_public_ignores_lang(self):
        # 老部署的公开路由忽略 ?lang（200 中文且无 data.lang）：只有这种“没处理”才兜底
        # 控制面 host 端点，并与 #461 的既有行为一致。
        await self.open("?t=" + FALLBACK_TOKEN)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await self.page.select_option("#amLang", "en")
        await expect(self.page.locator("#amViewSummary")).to_contain_text("This meeting confirms")
        public_lang = [u for u in self.requests if "?lang=en" in u and "/api/public/minutes/" in u]
        host = [u for u in self.requests if "/api/host/minutes" in u]
        self.assertEqual(len(public_lang), 1, "先请求公开 token 路由")
        self.assertEqual(len(host), 1, "公开路由没处理 lang 才兜底 host 一次")
        self.assertIn("meeting_id=" + MEETING_FALLBACK, host[0])
        self.assertEqual(self.errors, [])
        await self.page.screenshot(path=str(SHOTS / "328-10-lang-fallback-host.png"), full_page=True)

    async def test_language_falls_back_when_public_lang_route_is_missing(self):
        # 老部署没有 lang 中间件、路径也不存在（404 文本体）：仍兜底一次 host。
        await self.open("?t=" + FALLBACK_404_TOKEN)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await self.page.select_option("#amLang", "en")
        await expect(self.page.locator("#amViewSummary")).to_contain_text("This meeting confirms")
        host = [u for u in self.requests if "/api/host/minutes" in u]
        self.assertEqual(len(host), 1, "公开 lang 路由缺失时兜底 host 一次")
        self.assertIn("meeting_id=" + MEETING_FALLBACK_404, host[0])
        self.assertEqual(self.errors, [])
        await self.page.screenshot(path=str(SHOTS / "328-15-lang-fallback-404.png"), full_page=True)

    async def test_language_public_token_error_shows_public_error_not_fallback(self):
        # 切语言时 token 已撤销（410）：必须展示既有公开错误态，不得兜底控制面。
        await self.open("?t=" + LANG_EXPIRED_TOKEN)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await self.page.select_option("#amLang", "en")
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "error")
        await expect(self.page.locator("#amStateTitle")).to_have_text("这个查看链接已过期")
        host = [u for u in self.requests if "/api/host/minutes" in u]
        self.assertEqual(host, [], "token 410 不得兜底控制面")
        page_text = await self.page.locator("body").inner_text()
        self.assertNotIn("share_revoked", page_text)
        await self.page.screenshot(path=str(SHOTS / "328-11-lang-expired.png"), full_page=True)

    async def test_language_public_503_is_public_error_not_fallback(self):
        # 服务端 503：沿用既有“暂时无法查看”错误态，不发控制面请求。
        await self.open("?t=" + LANG_503_TOKEN)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await self.page.select_option("#amLang", "en")
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "error")
        await expect(self.page.locator("#amStateTitle")).to_have_text(
            "暂时无法查看这场会议的纪要，请稍后再试。")
        host = [u for u in self.requests if "/api/host/minutes" in u]
        self.assertEqual(host, [], "503 不得兜底控制面")
        await self.page.screenshot(path=str(SHOTS / "328-12-lang-503.png"), full_page=True)

    async def test_language_rate_limit_notice_reverts_without_raw_json(self):
        # 429 rate_limited：回退到中文并给出秒数，页面不得出现 JSON/错误码。
        await self.open("?t=" + LANG_RATE_TOKEN)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await self.page.select_option("#amLang", "en")
        status = self.page.locator("#amLangStatus")
        await expect(status).to_have_text("请求过于频繁，请稍后再试（30 秒）")
        await expect(self.page.locator("#amLang")).to_have_value("zh")
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await expect(self.page.locator("#amViewSummary")).to_contain_text("会议摘要")
        page_text = await self.page.locator("body").inner_text()
        for raw in ("rate_limited", "retry_after_seconds", "429", "{"):
            self.assertNotIn(raw, page_text)
        await self.page.screenshot(path=str(SHOTS / "328-13-lang-429.png"), full_page=True)

    async def test_language_host_fallback_unauthorized_is_unavailable_not_error(self):
        # 兜底到控制面但没配令牌（401）：既有“译文暂不可用”，正文仍是可读中文。
        await self.open("?t=" + FALLBACK_UNAUTH_TOKEN)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await self.page.select_option("#amLang", "en")
        await expect(self.page.locator("#amLangStatus")).to_have_text("译文暂不可用")
        await expect(self.page.locator("#amLang")).to_have_value("zh")
        await expect(self.page.locator("#amViewSummary")).to_contain_text("会议摘要")
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await self.page.screenshot(path=str(SHOTS / "328-14-lang-fallback-401.png"), full_page=True)

    async def test_language_translated_view_keeps_internal_evidence_hidden(self):
        await self.open("?t=" + LANG_EVIDENCE_TOKEN)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await self.page.select_option("#amLang", "en")
        summary = self.page.locator("#amViewSummary")
        await expect(summary).to_contain_text("This meeting confirms")
        await expect(summary).to_contain_text("Agenda")
        page_text = await self.page.locator("body").inner_text()
        for hidden in ("Source material", "Data gaps", "资料依据", "资料缺口", "Budget owner confirmation"):
            self.assertNotIn(hidden, page_text)
        await self.page.locator("#amTabTranscript").click()
        await expect(self.page.locator("#amViewTranscript")).to_contain_text("Conversation transcript")
        transcript_text = await self.page.locator("#amViewTranscript").inner_text()
        for hidden in ("Source material", "Data gaps", "资料依据"):
            self.assertNotIn(hidden, transcript_text)
        await self.page.screenshot(path=str(SHOTS / "328-08-lang-evidence.png"), full_page=True)

    async def test_language_selector_layout_390_and_1440(self):
        for width, height in ((390, 844), (1440, 900)):
            await self.page.set_viewport_size({"width": width, "height": height})
            await self.open("?t=" + GOOD_TOKEN)
            await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
            metrics = await self.page.evaluate(
                """() => {
                    const bar = document.getElementById('amLangBar').getBoundingClientRect();
                    const select = document.getElementById('amLang').getBoundingClientRect();
                    const card = document.querySelector('.am-card').getBoundingClientRect();
                    const tabs = document.getElementById('amTabs').getBoundingClientRect();
                    return {bar, select, card, tabs,
                            overflow: document.documentElement.scrollWidth - window.innerWidth};
                }"""
            )
            self.assertLessEqual(metrics["overflow"], 1, "%d 宽不得横向溢出" % width)
            self.assertGreaterEqual(metrics["select"]["height"], 44, "选择器高度 ≥44")
            self.assertGreaterEqual(metrics["select"]["left"], metrics["card"]["left"] - 0.5)
            self.assertLessEqual(metrics["select"]["right"], metrics["card"]["right"] + 0.5)
            self.assertLessEqual(metrics["bar"]["bottom"], metrics["tabs"]["top"] + 0.5,
                                 "语言条不得盖住视图 tab")
            self.assertLessEqual(metrics["bar"]["bottom"], metrics["card"]["bottom"] + 0.5)
            await self.page.screenshot(
                path=str(SHOTS / ("328-09-lang-layout-%d.png" % width)), full_page=True
            )

    async def test_language_download_uses_current_language_filename(self):
        await self.open("?t=" + GOOD_TOKEN)
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")
        await self.page.select_option("#amLang", "en")
        await expect(self.page.locator("#amViewSummary")).to_contain_text("This meeting confirms")
        await self.page.evaluate(
            """() => {
                window.__amCapture = {};
                const click = HTMLAnchorElement.prototype.click;
                HTMLAnchorElement.prototype.click = function () {
                    window.__amCapture.name = this.download;
                };
                window.__amRestore = () => { HTMLAnchorElement.prototype.click = click; };
            }"""
        )
        await self.page.locator("#amDownload").click()
        name = await self.page.evaluate("() => window.__amCapture.name")
        await self.page.evaluate("() => window.__amRestore()")
        self.assertTrue(name.endswith("-en.md"), name)


REAL_MD_PARTIAL = MARKDOWN.replace(
    "- 本次会议确认权限与审计接口在周三前完成联调。｜依据：13:06:31 “我们确认由张伟跟进权限，周三完成验收。”",
    "- 本次会议确认权限与审计接口在周三前完成联调。｜依据：13:06:31 “我们确认由张伟跟进权限，周三完成验收。”\n"
    "- 这一条故意失败｜负责人：待确认",
)
REAL_MEETING_NORMAL = "real328-normal"
REAL_MEETING_PARTIAL = "real328-partial"
REAL_MEETING_FAIL = "real328-fail"


@unittest.skipUnless(
    REAL_LANG_API,
    "set KUNYU_REAL_MINUTES_LANG=1 to run against the real GET /api/public/minutes/{token}?lang= route + local Magpie",
)
@unittest.skipIf(async_playwright is None, "Playwright is required for after-meeting page checks")
class AfterMeetingLangRealApiTest(unittest.IsolatedAsyncioTestCase):
    """真实 #466 公开 token lang 路由 + 真实翻译引擎（本机 Magpie）的端到端证据。

    页面与 `_fetch_minutes` 都走真实 `/api/public/minutes/<token>?lang=`（中间件取自本仓
    `server/public_minutes_lang_routes.py`，临时 DB + 临时分享 key）；控制面 host 端点
    不参与。只有 partial/unavailable 由测试引擎按 meeting_id 触发，其他语言都真正调用
    `host.translate.Translator`。本类需显式环境变量，避免无 LLM 的 CI 误红。
    """

    async def asyncSetUp(self):
        from host import translate
        from host.minutes.store import connect, init_db
        from server import (
            host_routes, minutes_lang_routes, public_minutes_lang_routes, share_token)

        SHOTS.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(prefix="after-lang-real-")
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.db = root / "meetings.db"
        init_db(self.db)

        self._prev_env = {}
        for key, value in (
                ("MEETING_DB", str(self.db)),
                ("HOST_MINUTES_DIR", str(root / "minutes")),
                ("VOCAB_DIR", str(root / "vocab")),
                ("KUNYU_MINUTES_SHARE_KEY", "real-minutes-lang-test-key")):
            self._prev_env[key] = os.environ.get(key)
            os.environ[key] = value
            if key in ("HOST_MINUTES_DIR", "VOCAB_DIR"):
                Path(value).mkdir(parents=True, exist_ok=True)
        self._prev_minutes_dir = host_routes.MINUTES_DIR
        host_routes.MINUTES_DIR = Path(os.environ["HOST_MINUTES_DIR"])
        self.addCleanup(self._restore)

        self._seed(connect, REAL_MEETING_NORMAL, "产品联调周会", MARKDOWN)
        self._seed(connect, REAL_MEETING_PARTIAL, "产品联调周会·部分翻译", REAL_MD_PARTIAL)
        self._seed(connect, REAL_MEETING_FAIL, "产品联调周会·翻译降级", MARKDOWN)

        class EvidenceEngine:
            concurrency = 2

            def __init__(self, inner):
                self.inner = inner
                self.calls = 0

            def translate(self, text, lang, *, meeting_id=None, context=None, final=True):
                self.calls += 1
                if meeting_id == REAL_MEETING_FAIL or (
                        meeting_id == REAL_MEETING_PARTIAL and "这一条故意失败" in text):
                    return {
                        "original": text, "translation": "", "lang": lang,
                        "translation_unavailable": True, "cached": False,
                        "reason": "timeout",
                    }
                return self.inner.translate(
                    text, lang, meeting_id=meeting_id,
                    context=list(context or []), final=final)

        self.engine = EvidenceEngine(translate.Translator())
        self.tokens = {}
        for meeting_id in (REAL_MEETING_NORMAL, REAL_MEETING_PARTIAL, REAL_MEETING_FAIL):
            token = share_token.mint_share_token(meeting_id)
            self.assertIsNotNone(token, "临时分享 key 必须能签发 token")
            self.tokens[meeting_id] = token

        self.app = web.Application()
        host_routes.setup_host_routes(self.app)
        minutes_lang_routes.setup_minutes_lang_routes(self.app, engine=self.engine)
        # #466 真实公开 token 路由：页面切语言优先走这里，host 端点不再参与。
        public_minutes_lang_routes.setup_public_minutes_lang_routes(
            self.app, engine=self.engine)

        async def static(request):
            rel = request.match_info["path"]
            target = (WEB / rel).resolve()
            if not str(target).startswith(str(WEB.resolve())) or not target.is_file():
                return web.Response(status=404)
            return web.FileResponse(target)

        self.app.router.add_get("/{path:.*}", static)
        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        self.site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await self.site.start()
        self.addAsyncCleanup(self.runner.cleanup)
        sock = self.site._server.sockets[0]
        self.base = "http://127.0.0.1:%d" % sock.getsockname()[1]

        self.pw = await async_playwright().start()
        self.addAsyncCleanup(self.pw.stop)
        options = {}
        if os.getenv("KUNYU_TEST_CHROMIUM"):
            options["executable_path"] = os.environ["KUNYU_TEST_CHROMIUM"]
        self.browser = await self.pw.chromium.launch(headless=True, **options)
        self.addAsyncCleanup(self.browser.close)
        self.context = await self.browser.new_context(viewport={"width": 390, "height": 844})
        self.addAsyncCleanup(self.context.close)
        self.page = await self.context.new_page()
        self.page.set_default_timeout(60000)
        self.errors = []
        self.requests = []
        self.page.on("pageerror", lambda err: self.errors.append(str(err)))
        self.page.on("request", lambda req: self.requests.append(req.url))

    def _restore(self):
        from server import host_routes
        host_routes.MINUTES_DIR = self._prev_minutes_dir
        for key, value in self._prev_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _seed(self, connect, meeting_id, title, markdown):
        conn = connect(self.db)
        try:
            conn.execute(
                "INSERT INTO meetings (meeting_key, meeting_id, title, status, "
                "started_at, ended_at, updated_at) VALUES (?,?,?,?,?,?,?)",
                (meeting_id, meeting_id, title, "closed",
                 "2026-12-11T13:04:00+08:00", "2026-12-11T13:07:00+08:00",
                 "2026-12-11T13:07:00+08:00"))
            conn.execute(
                "INSERT INTO minutes_docs (meeting_key, md_name, markdown, generated_at) "
                "VALUES (?,?,?,?)",
                (meeting_id, meeting_id + ".md", markdown, "2026-12-11T13:07:00+08:00"))
        finally:
            conn.close()

    async def _open(self, meeting_id):
        await self.page.goto(
            self.base + "/after-meeting.html?t=" + self.tokens[meeting_id])
        await self.page.wait_for_load_state("domcontentloaded")
        await expect(self.page.locator("#amBody")).to_have_attribute("data-state", "ready")

    async def _fetch_minutes(self, meeting_id, lang):
        # #466：公开 token 路由 ?lang= 与默认中文同一路径，不读控制面令牌。
        url = "%s/api/public/minutes/%s?lang=%s" % (
            self.base, self.tokens[meeting_id], lang)
        return await self.page.evaluate(
            """async (url) => {
                const resp = await fetch(url, {cache: 'no-store'});
                let body = null;
                try { body = await resp.json(); } catch (err) {}
                return {status: resp.status, body};
            }""",
            url,
        )

    async def test_real_endpoint_en_390_and_ja_1440(self):
        await self.page.set_viewport_size({"width": 390, "height": 844})
        await self._open(REAL_MEETING_NORMAL)
        await self.page.select_option("#amLang", "en")
        await expect(self.page.locator("#amLangStatus")).to_have_text("正在翻译…")
        # 真引擎偶发单段失败属契约允许的降级（partial 提示），结束态只有这两种。
        await self.page.wait_for_function(
            """() => {
                const s = document.getElementById('amLangStatus');
                return s.hidden || /^部分段落未译/.test(s.textContent);
            }""", timeout=60000)
        summary = self.page.locator("#amViewSummary")
        await expect(summary).to_contain_text(re.compile(r"[A-Za-z]{3,}"))

        await self.page.screenshot(path=str(SHOTS / "328-real-390-en.png"), full_page=True)

        # 同一端点再取一次（缓存命中），核对真实 JSON 形状与 translated/total。
        en = await self._fetch_minutes(REAL_MEETING_NORMAL, "en")
        self.assertEqual(en["status"], 200)
        data = en["body"]["data"]
        self.assertEqual(data["lang"], "en")
        self.assertFalse(data["translation_unavailable"])
        self.assertGreater(data["translated"], 0)
        self.assertGreater(data["total"], 0)

        await self.page.set_viewport_size({"width": 1440, "height": 900})
        await self._open(REAL_MEETING_NORMAL)
        await self.page.select_option("#amLang", "ja")
        await expect(self.page.locator("#amLangStatus")).to_have_text("正在翻译…")
        await self.page.wait_for_function(
            """() => {
                const s = document.getElementById('amLangStatus');
                return s.hidden || /^部分段落未译/.test(s.textContent);
            }""", timeout=60000)
        await expect(summary).to_contain_text("権限")

        await self.page.screenshot(path=str(SHOTS / "328-real-1440-ja.png"), full_page=True)

        ko = await self._fetch_minutes(REAL_MEETING_NORMAL, "ko")
        self.assertEqual(ko["status"], 200)
        self.assertEqual(ko["body"]["data"]["lang"], "ko")
        self.assertGreater(ko["body"]["data"]["translated"], 0)
        self.assertRegex(ko["body"]["data"]["md"], r"[가-힣]")
        self.assertEqual(self.errors, [])
        external = [u for u in self.requests if not u.startswith(self.base)]
        self.assertEqual(external, [])
        # 真实 #466 路由证据：页面切语言全部打到公开 token 路径，控制面 host 零调用。
        public_lang = [u for u in self.requests
                       if "/api/public/minutes/" in u and "?lang=" in u]
        self.assertGreaterEqual(len(public_lang), 2, "EN/JA 各一次公开 lang 请求")
        self.assertEqual([u for u in self.requests if "/api/host/minutes" in u], [],
                         "公开路由可用时页面不得兜底控制面")

    async def test_real_endpoint_partial_and_unavailable_degrade_in_page(self):
        for width, height in ((390, 844), (1440, 900)):
            await self.page.set_viewport_size({"width": width, "height": height})
            await self._open(REAL_MEETING_PARTIAL)
            await self.page.select_option("#amLang", "en")
            status = self.page.locator("#amLangStatus")
            await expect(status).to_have_text(
                re.compile(r"^部分段落未译（\d+/\d+ 段）$"), timeout=60000)
            summary = self.page.locator("#amViewSummary")
            await expect(summary).to_contain_text("这一条故意失败", timeout=60000)
            await expect(summary).to_contain_text(re.compile(r"[A-Za-z]{3,}"), timeout=60000)
            await self.page.screenshot(
                path=str(SHOTS / ("328-real-partial-%d.png" % width)), full_page=True)

            await self._open(REAL_MEETING_FAIL)
            await self.page.select_option("#amLang", "en")
            status = self.page.locator("#amLangStatus")
            await expect(status).to_have_text(re.compile(r"部分段落未译（0/\d+ 段）"))
            summary = self.page.locator("#amViewSummary")
            await expect(summary).to_contain_text("本次会议确认")
            await expect(summary).not_to_contain_text("This meeting confirms")
            await expect(summary).not_to_contain_text("Meeting minutes")
            await self.page.screenshot(
                path=str(SHOTS / ("328-real-unavailable-%d.png" % width)), full_page=True)

        partial = await self._fetch_minutes(REAL_MEETING_PARTIAL, "en")
        pdata = partial["body"]["data"]
        self.assertGreater(pdata["translated"], 0)
        self.assertGreater(pdata["total"], pdata["translated"], "部分失败必须 translated<total")
        self.assertIn("这一条故意失败", pdata["md"])
        fail = await self._fetch_minutes(REAL_MEETING_FAIL, "en")
        self.assertTrue(fail["body"]["data"]["translation_unavailable"])
        self.assertEqual(fail["body"]["data"]["translated"], 0)
        page_text = await self.page.locator("body").inner_text()
        for raw in ("timeout", "llm_error", "ConnectionError"):
            self.assertNotIn(raw, page_text)
        self.assertEqual(self.errors, [])

    async def test_real_endpoint_zh_variants_are_400_and_zh_has_zero_translation(self):
        await self._open(REAL_MEETING_NORMAL)
        before = self.engine.calls
        for lang in ("zh-Hans", "zh-Hant"):
            result = await self._fetch_minutes(REAL_MEETING_NORMAL, lang)
            self.assertEqual(result["status"], 400, lang)
            body = result["body"]
            self.assertEqual(body["code"], "unsupported_lang", lang)
            self.assertEqual(body["allowed"], ["en", "ja", "ko", "zh"], lang)
        self.assertEqual(self.engine.calls, before, "400 必须在调用翻译引擎之前返回")

        zh = await self._fetch_minutes(REAL_MEETING_NORMAL, "zh")
        self.assertEqual(zh["status"], 200)
        self.assertEqual(zh["body"]["data"]["lang"], "zh")
        self.assertFalse(zh["body"]["data"]["translation_unavailable"])
        self.assertEqual(zh["body"]["data"]["md"], MARKDOWN)
        self.assertEqual(self.engine.calls, before, "zh 不得触发翻译")


if __name__ == "__main__":
    unittest.main()
