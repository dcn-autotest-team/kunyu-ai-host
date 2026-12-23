"""Static checks for host.html caption/transcript changes.

These do not render a browser: they pin the DOM ids, ARIA attributes and the
incremental rendering / scroll / caption-slot rules agreed for this task.
"""
import re
import unittest
from pathlib import Path

HOST_HTML = Path(__file__).resolve().parents[1] / "web" / "host.html"


class CaptionStaticTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = HOST_HTML.read_text(encoding="utf-8")
        scripts = re.findall(r"<script[^>]*>(.*?)</script>", cls.html, re.S)
        cls.script = "\n".join(scripts)

    def test_caption_slot_ids_exist(self):
        for element_id in (
            "stageCaption", "captionFinal", "captionPartial",
            "aiState", "aiStateText", "transcript", "transcriptJump", "partialText",
        ):
            self.assertIn(f'id="{element_id}"', self.html, element_id)

    def test_caption_is_shared_between_normal_and_fullscreen(self):
        # 字幕坞是 #stage 的直接子节点，不再被 .stage-overlay（仅全屏）藏起来
        stage = self.html[self.html.index('id="stage"'):]
        dock = stage.index('class="stage-caption-dock"')
        overlay = stage.index('class="stage-overlay"')
        self.assertLess(dock, overlay)
        self.assertIn("#stage:fullscreen .stage-caption-dock", self.html)

    def test_fullscreen_caption_dock_above_overlay(self):
        # 全屏（含事件包模式）字幕坞的 z-index 必须高于 .stage-overlay，
        # 否则字幕会被 overlay 暗层/底栏压住而看不见。
        overlay = re.search(
            r"#stage\.is-pack-stage\s+\.stage-overlay\s*\{\s*z-index:\s*(\d+);",
            self.html,
        )
        self.assertIsNotNone(overlay)
        overlay_z = int(overlay.group(1))
        dock = re.search(
            r"#stage:fullscreen\s+\.stage-caption-dock\s*\{([^}]*)\}", self.html
        )
        self.assertIsNotNone(dock)
        dock_z = re.search(r"z-index:\s*(\d+);", dock.group(1))
        self.assertIsNotNone(dock_z)
        self.assertGreater(int(dock_z.group(1)), overlay_z)
        # 事件包全屏规则不得把 z-index 改回 overlay 之下（通常只调 bottom）
        pack_dock = re.search(
            r"#stage\.is-pack-stage:fullscreen\s+\.stage-caption-dock\s*\{([^}]*)\}",
            self.html,
        )
        self.assertIsNotNone(pack_dock)
        pack_z = re.search(r"z-index:\s*(\d+);", pack_dock.group(1))
        if pack_z:
            self.assertGreater(int(pack_z.group(1)), overlay_z)

    def test_bigscreen_enter_redraws_current_subtitle(self):
        # 进入大屏页立即重绘当前句：大屏字幕 8s 隐藏后不能等下一段 TTS 才恢复。
        index_html = (HOST_HTML.parent / "index.html").read_text(encoding="utf-8")
        match = re.search(
            r"async function enterBigScreen\(\)\s*\{(.*?)\n\}", index_html, re.S
        )
        self.assertIsNotNone(match)
        body = match.group(1)
        self.assertIn("finishSubtitleReveal();", body)
        self.assertIn("renderBigscreenSubtitle();", body)

    def test_caption_partial_is_aria_hidden(self):
        tag = re.search(r'<div class="caption-partial"[^>]*>', self.html)
        self.assertIsNotNone(tag)
        self.assertIn('aria-hidden="true"', tag.group(0))

    def test_caption_font_size_fixed_and_no_balance(self):
        self.assertIn("font-size: clamp(15px, 1.25vw, 19px)", self.html)
        self.assertIn("#stage:fullscreen .stage-caption { font-size: clamp(18px, 1.65vw, 30px); }",
                      self.html)
        self.assertNotIn("text-wrap: balance", self.html)
        # 旧的逐像素缩字逻辑和 class 不应再被调用
        self.assertNotIn("fitStageCaption(", self.html)
        self.assertNotIn("is-clamped", self.html)

    def test_transcript_is_incremental(self):
        self.assertIn("const TR_MAX_NODES = 200", self.script)
        self.assertIn("function renderTranscript(", self.script)
        self.assertIn("dataset.key", self.script)
        self.assertIn("function patchTranscriptNode(", self.script)
        # 转写行只写 textContent，不再逐行拼 innerHTML
        self.assertIn("node._body.textContent", self.script)
        self.assertNotIn("tr.innerHTML = ''", self.script)
        self.assertNotIn("tr.innerHTML = logEmpty(", self.script)
        # partial 只更新同一个尾巴节点
        self.assertIn("function transcriptPartialNode(", self.script)
        self.assertIn("p._body.textContent = _trPartialText", self.script)

    def test_transcript_keeps_full_count(self):
        self.assertIn("trCount.textContent = String((brain.transcript || []).length)", self.script)
        self.assertNotIn("String(transcript.length)", self.script)

    def test_scroll_respects_user(self):
        self.assertIn("function isNearBottom(", self.script)
        self.assertIn("< 72", self.script)
        self.assertIn("if (near) tr.scrollTop = tr.scrollHeight", self.script)
        self.assertIn("if (hlNear) hl.scrollTop = hl.scrollHeight", self.script)
        self.assertIn("function jumpTranscriptToLatest(", self.script)
        self.assertIn('id="transcriptJump"', self.html)
        self.assertIn("回到最新", self.html)

    def test_transcript_accessibility(self):
        tag = re.search(r'<div class="kt-log-box" id="transcript"[^>]*>', self.html)
        self.assertIsNotNone(tag)
        attrs = tag.group(0)
        self.assertIn('role="log"', attrs)
        self.assertIn('aria-live="polite"', attrs)
        self.assertIn('aria-relevant="additions"', attrs)
        self.assertNotIn('aria-live="assertive"', self.html)

    def test_user_channel_reaches_stage_caption(self):
        self.assertNotIn("d.from === 'user') return", self.script)
        self.assertIn("function captionSpeakerLabel(", self.script)
        self.assertIn("'会场'", self.script)
        self.assertIn("showStageCaption(latest.line.text, latest.speaker)", self.script)

    def test_caption_uses_plain_text_engine(self):
        # LLM 自由问答会把 Markdown 列表/标题/emoji 直接流进字幕。字幕必须
        # 走纯文本引擎（去掉 "-"、"#"、"**"、emoji），且不能把 Markdown
        # 渲染成 HTML 强调——那是聊天回复的样式，不是专业字幕。
        index_html = (HOST_HTML.parent / "index.html").read_text(encoding="utf-8")
        for name, html in (("host.html", self.html), ("index.html", index_html)):
            self.assertIn('/assets/js/caption-text.js', html, name)
            self.assertIn("KunyuCaption.wrap(", html, name)
        self.assertIn("function appendStageCaption(", self.script)
        self.assertIn("function appendSubtitleCue(", index_html)
        self.assertNotIn("captionMarkup", self.script)
        self.assertNotIn("captionMarkup", index_html)
        # 逐字跟读 + 分段结束补齐；避免整段一次性上屏领先语音
        self.assertIn("function finishCaptionReveal(", self.script)
        self.assertIn("function finishSubtitleReveal(", index_html)
        self.assertIn("CAPTION_REVEAL_MS", self.script)
        self.assertIn("SUB_REVEAL_MS", index_html)
        # 逐字动画不喂读屏，完整分句用独立的 aria-live 节点播报
        self.assertIn('id="captionAnnounce"', index_html)
        self.assertIn('id="vcLine" aria-live="off"', index_html)

    def test_ai_state_machine(self):
        tag = re.search(r'<div class="kt-ai-state" id="aiState"[^>]*>', self.html)
        self.assertIsNotNone(tag)
        self.assertIn('role="status"', tag.group(0))
        for state in ("listening", "thinking", "speaking", "interrupted", "paused", "closed"):
            self.assertIn(f"[data-state=\"{state}\"]", self.html, state)
        self.assertIn("function setAiState(", self.script)
        self.assertIn("400", self.script)
        self.assertIn("_interruptUntil = now + 1500", self.script)
        self.assertIn("<= 2) _interruptUntil", self.script)
        self.assertIn("300);", self.script)


if __name__ == "__main__":
    unittest.main()
