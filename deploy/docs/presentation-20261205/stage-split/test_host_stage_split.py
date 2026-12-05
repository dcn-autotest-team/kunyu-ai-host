"""Static guards for the opt-in split stage layout (?stage_layout=split)."""
import re
import unittest
from pathlib import Path

HOST = Path(__file__).resolve().parents[1] / "web" / "host.html"


class HostStageSplitStaticTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = HOST.read_text(encoding="utf-8")
        scripts = re.findall(r"<script[^>]*>(.*?)</script>", cls.html, re.S)
        cls.script = "\n".join(scripts)

    def test_query_param_is_opt_in(self):
        self.assertIn("stage_layout", self.script)
        self.assertIn("STAGE_LAYOUT", self.script)
        self.assertIn("STAGE_LAYOUT === 'split'", self.script)

    def test_class_only_toggled_from_param(self):
        # 默认 HTML 不能预先带 is-split-stage；只能由 JS 按 URL 参数加。
        self.assertNotIn('id="stage" class="kt-video-frame is-split-stage"', self.html)
        self.assertIn("classList.toggle('is-split-stage'", self.script)

    def test_split_css_exists_and_is_fullscreen_scoped(self):
        for token in (
            "#stage.is-split-stage:fullscreen #video",
            "#stage.is-split-stage:fullscreen .stage-lower",
            "#stage.is-split-stage:fullscreen .stage-caption-dock",
            "#stage.is-split-stage:fullscreen .stage-caption",
            "#stage.is-split-stage:fullscreen .stage-ai-frame",
            ".stage-ai-label",
            ".stage-ai-bug",
        ):
            self.assertIn(token, self.html, token)
        # 所有 split 规则必须带 :fullscreen，避免影响常态 640px 预览。
        split_lines = [ln for ln in self.html.splitlines() if "is-split-stage" in ln]
        self.assertTrue(split_lines)
        for ln in split_lines:
            if ln.strip().startswith("#stage.is-split-stage"):
                self.assertIn(":fullscreen", ln, ln)

    def test_ai_frame_is_hidden_by_default(self):
        self.assertIn(".stage-ai-frame { display: none; }", self.html)
        self.assertIn('<div class="stage-ai-frame"', self.html)

    def test_default_stage_markup_is_unchanged(self):
        self.assertIn('<div id="stage" class="kt-video-frame">', self.html)


if __name__ == "__main__":
    unittest.main()
