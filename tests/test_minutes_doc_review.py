"""Exercise the actual minutes reader, using only generated meeting text and Node's standard library."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

RENDERER = Path(__file__).resolve().parents[1] / "web" / "assets" / "minutes-doc.js"
DRIVER = r"""
const vm = require('node:vm');
class Element {
    constructor() { this.children = []; this.className = ''; this.textContent = ''; }
    appendChild(x) { this.children.push(x); return x; }
}
const window = {};
vm.runInNewContext(require('node:fs').readFileSync(process.argv[1], 'utf8'),
                   {window, document: {createElement: () => new Element()}});
const collect = (root, cls) => {
    const rows = [];
    const flatten = el => [el.textContent, ...el.children.map(flatten)].join(' ');
    function visit(el) {
        if (el.className.split(' ').includes(cls)) rows.push(flatten(el).trim());
        el.children.forEach(visit);
    }
    visit(root);
    return rows;
};
const input = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const view = window.renderMinutesMarkdown(input.markdown, {view: input.view});
console.log(JSON.stringify(Object.fromEntries(input.classes.map(c => [c, collect(view, c)]))));
"""


@unittest.skipUnless(shutil.which("node"), "Node is required for the minutes reader")
class MinutesReviewTest(unittest.TestCase):
    def render(self, markdown, classes, view="summary"):
        result = subprocess.run(
            ["node", "-e", DRIVER, str(RENDERER)],
            input=json.dumps({"markdown": markdown, "classes": classes, "view": view}),
            text=True, check=True, capture_output=True, timeout=15,
        )
        return json.loads(result.stdout)

    def test_structured_empty_does_not_synthesize_assignment_from_audience(self):
        md = "## 待办（action）\n- 未识别到\n## 对话记录\n- 09:00:00 不要让小林负责明天的签到。"
        got = self.render(md, ["md-todo-item", "md-stat"])
        self.assertEqual(got["md-todo-item"], [])
        self.assertIn("0 待办事项", got["md-stat"])

    def test_conflict_is_visible_but_not_concluded(self):
        md = ("## 结论（decision）\n- 调整日期｜负责人：待确认｜状态：有冲突（conflicts_with: D2）"
              "｜依据：10:02:01 “调整日期”\n- 保留会场｜负责人：待确认")
        got = self.render(md, ["md-summary-text", "md-insight", "md-stat"])
        summary = got["md-summary-text"][0]
        self.assertNotIn("调整日期", summary)
        self.assertIn("保留会场", summary)
        self.assertIn("1 项有冲突", summary)
        self.assertTrue(any("有冲突" in row and "10:02:01" in row for row in got["md-insight"]))
        self.assertIn("1 无冲突结论", got["md-stat"])

    def test_partial_task_fields_are_independently_unknown(self):
        md = ("## 待办（action）\n- 准备投影｜负责人：小陈｜依据：10:03:02 “准备投影”\n"
              "- 安排彩排｜负责人：待确认｜截止：周五｜状态：有冲突")
        tasks = self.render(md, ["md-todo-item"])["md-todo-item"]
        self.assertIn("责任人 小陈", tasks[0])
        self.assertIn("截止 待确认", tasks[0])
        self.assertIn("责任人 待确认", tasks[1])
        self.assertIn("截止 周五", tasks[1])
        self.assertIn("有冲突", tasks[1])

    def test_legacy_minutes_keep_quotes_without_inventing_task_or_decision(self):
        md = ("## 对话记录\n- 12:02:01 不要让小林负责明天的签到。\n"
              "## 结论与待办（待确认）\n- 签到暂缓，周五再议。")
        got = self.render(md, ["md-todo-item", "md-summary-text", "md-section"])
        self.assertEqual(got["md-todo-item"], [])
        self.assertNotIn("形成的结论", got["md-summary-text"][0])
        self.assertTrue(any("待复核" in sec and "签到暂缓，周五再议。" in sec for sec in got["md-section"]))

    def test_mentioned_name_is_not_attributed_and_duplicate_timestamps_remain(self):
        md = ("## 对话记录\n- 12:02:01 我不是小林。\n- 12:02:01 我来补充。")
        got = self.render(md, ["md-note", "md-transcript-time", "md-transcript-text"], "transcript")
        self.assertTrue(any("发言人待确认" in s for s in got["md-note"]))
        self.assertEqual(got["md-transcript-time"], ["12:02:01", "12:02:01"])
        self.assertEqual(got["md-transcript-text"], ["我不是小林。", "我来补充。"])

    def test_long_token_and_url_are_rendered_verbatim_for_css_wrapping(self):
        # #916：换行交给 CSS，渲染器不得截断/改写长串（复制与搜索仍拿全文）。
        token = "A" * 600
        url = "https://example.com/" + "a" * 300
        md = f"## 结论（decision）\n- 超长无空格文本 {token}\n- 参考链接 {url}\n- 正常结论"
        got = self.render(md, ["md-summary-text", "md-list-text"])
        summary = got["md-summary-text"][0]
        self.assertIn(token, summary)
        self.assertIn(url, summary)
        self.assertEqual(summary.count(token), 1)
        self.assertTrue(any("正常结论" in row for row in got["md-list-text"]))


if __name__ == "__main__":
    unittest.main()
