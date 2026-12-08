"""Semantic assertions at the synthesis queue and the stage's first-caption layout."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace

from tts.base_tts import BaseTTS, caption_text

ROOT = Path(__file__).resolve().parents[1]


def submit(raw):
    tts = BaseTTS(SimpleNamespace(fps=25), None)
    tts.put_msg_txt(raw)
    (spoken, meta), _generation = tts.msgqueue.get_nowait()
    assert meta["_display_text"] == raw
    return spoken, caption_text(spoken, meta)


class SpeechMeaningTest(unittest.TestCase):
    def test_status_labels_keep_their_direction_without_guessing_policy(self):
        for text, first, second in [
            ("❌ 支持退款，✅ 支持换货。", "叉号", "勾号"),
            ("✅ 不通过，❌ 尚未决定。", "勾号", "叉号"),
        ]:
            with self.subTest(text=text):
                for actual in submit(text):
                    a, b = actual.split("，")
                    self.assertIn(first, a)
                    self.assertIn(second, b)
                    self.assertIn("支持退款" if "退款" in text else "不通过", a)
                    self.assertIn("支持换货" if "换货" in text else "尚未决定", b)

    def test_numeric_comparisons_survive_tag_stripping_in_both_channels(self):
        for raw, low, high in [
            ("验收门槛：延迟 < 80 ms 且吞吐 > 200 QPS。", "小于80ms", "大于200QPS"),
            ("<b>门槛</b>：P99<=80ms，吞吐>=200QPS。", "小于等于80ms", "大于等于200QPS"),
        ]:
            with self.subTest(raw=raw):
                for actual in submit(raw):
                    compact = actual.replace(" ", "")
                    self.assertIn(low, compact)
                    self.assertIn(high, compact)
                    self.assertNotIn("<", actual)
                    self.assertNotIn(">", actual)

    def test_plain_words_are_not_deleted_from_speech(self):
        for raw in ("三小时内支持 on 和 off。", "请勿更改 prod 环境。", "请保留 rollback 选项。"):
            with self.subTest(raw=raw):
                self.assertEqual(submit(raw), (raw, raw))

    def test_complete_numeric_answers_are_not_partial_list_markers(self):
        for raw in ("503", "0", "42"):
            with self.subTest(raw=raw):
                self.assertEqual(submit(raw), (raw, raw))

    def test_unreadable_content_does_not_claim_a_sidecard_went_live(self):
        spoken, _ = submit("👩🏽‍💻")
        self.assertTrue(spoken)
        self.assertNotIn("侧栏", spoken)


@unittest.skipUnless(shutil.which("node"), "node is required for stage layout")
class StageMeaningTest(unittest.TestCase):
    def test_stage_normalizer_keeps_digits_and_status(self):
        code = """
            const C=require('./web/assets/js/caption-text');
            console.log(JSON.stringify(['503','42','结论。\\n1.','❌ 支持退款，✅ 支持换货。']
                .map(s=>C.toPlain(s))));
        """
        a, b, partial, status = self.js(code)
        self.assertEqual([a, b, partial], ["503", "42", "结论。"])
        self.assertIn("叉号", status.split("，")[0])
        self.assertIn("勾号", status.split("，")[1])

    def test_first_cue_is_a_prefix_in_both_stage_layouts(self):
        # Exercise the stage helper and real wrapping engine, not a simulated
        # words-per-second clock. The audio path supplies only start / end.
        code = """
            const fs=require('node:fs'),vm=require('node:vm');
            const C=require('./web/assets/js/caption-text');
            const html=fs.readFileSync('./web/index.html','utf8');
            const script=html.match(/const captionWords =[\\s\\S]*?function firstCaptionPhrase\\(text\\)[\\s\\S]*?\\n\\}/)[0];
            const first=vm.runInNewContext(script+'\\nfirstCaptionPhrase',
                {Intl,KunyuCaption:C,SUB_MAX_UNITS:20,SUB_MAX_LINES:2});
            const neg='不允许销售团队在尚未收到本项目书面审批并完成最后一轮价格复核之前直接向合作伙伴正式公布下一年度的销售指标';
            const cases=[neg.slice(0,40),neg.slice(0,41),neg.slice(0,48),neg.slice(0,49),neg,neg+neg];
            console.log(JSON.stringify(cases.flatMap(raw=>[20,24].map(width=>{
                const layout=C.wrap(first(raw),width,2);
                return [raw,layout.text.replace(/\\n/g,''),layout.truncated];
            }))));
        """
        for raw, shown, truncated in self.js(code):
            with self.subTest(length=len(raw), shown=shown):
                self.assertFalse(truncated, "a rolling tail was shown at audio start")
                self.assertTrue(shown.startswith("不允许") and raw.startswith(shown))

    def js(self, code):
        return json.loads(subprocess.check_output(["node", "-e", code], cwd=ROOT, text=True))


if __name__ == "__main__":
    unittest.main()
