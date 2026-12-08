"""Behaviour tests for the stage sidebar parser (stage-sidebar.js).

The module uses the vendored markdown-it to decide what deserves the
big-screen sidebar and to produce render blocks.  It must also keep the
legacy forms the Chinese host model emits: full-width pipe tables without a
delimiter row, box diagrams, tab/column text, bullet glyphs and "1、" lists.
Runs the real JS module and the same vendor bundle the browser loads; skipped
when Node is absent.
"""
import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

MODULE = Path(__file__).resolve().parents[1] / "web" / "assets" / "js" / "stage-sidebar.js"
VENDOR = Path(__file__).resolve().parents[1] / "web" / "vendor" / "markdown-it" / "15.0.3"

NODE_CODE = r"""
const S = require(process.env.SIDEBAR_MODULE);
const TABLE = '| 项目 | 数量 | 占比 |\n| --- | ---: | :---: |\n| 联调 | 12 | 30% |\n| 验收 | 3 | 7% |';
const PROSE = '下一项议程是风险评审，大概十分钟。';
const BOX = '关键功能模块：\n┌──────────────┐\n│ AI会议主持人架构 │\n└──────────────┘';
const CODE = '结论：正常。\n```python\nprint("hi")\n```\n下一步看风险。';
const COLUMN = '项目\t状态\t负责人\n联调\t完成\t张三';
const MIXED = '答复如下：\n' + TABLE + '\n以上。';
const MARKDOWN = '## 联调验收安排\n\n' + TABLE + '\n\n> 依据：资料1\n\n'
  + '### 注意\n1. **周三前**完成申请\n2. `audit` 回归\n  - 子项\n\n'
  + '- 预算待确认\n\n---';
const INLINE = '**粗体**、`code`、[链接](https://example.com)、*斜体*、'
  + '~~删除~~、snake_case_name';
const FULLWIDE = '｜阶段｜时间｜\n｜---｜---｜\n｜联调｜周三｜';
const LEGACY = '| A | B |\n| **粗** | x |';
const ESCAPED = '| A | B |\n| --- | --- |\n| x \\| y | z |';
const RICH_TABLE = '| 项目 | 状态 |\n| :---: | --- |\n'
  + '| **接口联调** | `audit` 回归 |\n| [方案](https://example.com) | [坏链](javascript:evil) |';
const PURE_MD = '## 安排\n\n1. 第一\n2. 第二\n\n> 备注';
const INLINE_ONLY = '**结论**：周三完成，[资料](https://example.com)。';
const HTML_INPUT = '<script>alert(1)</script>\n\n<img src=x onerror=alert(1)>';
const HTML_INLINE = '<script>alert(1)</script>';
const INDENTED_FENCE = '  ```python\nprint(1)\n  ```';
const START_LIST = '3. 三\n4. 四';
const SINGLE_BULLET = '- 云服务：与AWS合作，';
const LONG_TABLE = '| 项目 | 状态 |\n| --- | --- |\n'
  + '| A | 1 |\n| B | 2 |\n| C | 3 |\n| D | 4 |\n| E | 5 |\n| F | 6 |\n| G | 7 |';
const TWO_BULLETS = '- 华为\n- AWS';
const THREE_BULLETS = '- 华为\n- 微软\n- AWS';
const HEADING_TWO = '## 品牌\n- 华为\n- AWS';
const LOG = [
  {t: 1, kind: 'host', text: '现在进入下一项。'},
  {t: 2, kind: 'answer', text: PROSE, citations: []},
  {t: 3, kind: 'answer', text: TABLE, citations: [{n: 1, title: '方案'}]},
];
function compact(blocks) {
  return blocks.map(function (b) {
    return {
      type: b.type,
      level: b.level,
      lang: b.lang,
      text: b.text,
      header: b.header,
      rows: b.rows,
      align: b.align,
      items: (b.items || []).map(function (i) {
        return {level: i.level, ordered: i.ordered, start: i.start, text: i.text};
      }),
      blocks: (b.blocks || []).map(function (x) { return x.type; }),
    };
  });
}
function inlineTypes(tokens) {
  return (tokens || []).map(function (t) { return t.type; });
}
console.log(JSON.stringify({
  version: S.version,
  markdownIt: S.MARKDOWN_IT_VERSION,
  pages: (function () {
    var pages = S.paginateBlocks(S.parseBlocks(LONG_TABLE),
      {maxRows: 3, maxBlocks: 4, maxListItems: 3});
    return {
      count: S.pageCount(S.parseBlocks(LONG_TABLE), {maxRows: 3}),
      pages: pages.map(function (page) {
        return page.map(function (b) {
          return {type: b.type, rows: (b.rows || []).length,
                  header: b.header || []};
        });
      }),
    };
  })(),
  structured: {
    table: S.isStructured(TABLE),
    prose: S.isStructured(PROSE),
    box: S.isStructured(BOX),
    code: S.isStructured(CODE),
    column: S.isStructured(COLUMN),
    markdown: S.isStructured(MARKDOWN),
    pureMd: S.isStructured(PURE_MD),
    inlineOnly: S.isStructured(INLINE_ONLY),
    html: S.isStructured(HTML_INPUT),
    indentedFence: S.isStructured(INDENTED_FENCE),
    singleBullet: S.isStructured(SINGLE_BULLET),
    twoBullets: S.isStructured(TWO_BULLETS),
    threeBullets: S.isStructured(THREE_BULLETS),
    headingTwo: S.isStructured(HEADING_TWO),
  },
  table: compact(S.parseBlocks(TABLE)),
  mixed: compact(S.parseBlocks(MIXED)),
  box: compact(S.parseBlocks(BOX)),
  code: compact(S.parseBlocks(CODE)),
  markdown: compact(S.parseBlocks(MARKDOWN)),
  fullwide: compact(S.parseBlocks(FULLWIDE)),
  legacy: compact(S.parseBlocks(LEGACY)),
  escaped: compact(S.parseBlocks(ESCAPED)),
  rich: compact(S.parseBlocks(RICH_TABLE)),
  pure: compact(S.parseBlocks(PURE_MD)),
  indentedFence: compact(S.parseBlocks(INDENTED_FENCE)),
  startList: compact(S.parseBlocks(START_LIST)),
  inline: inlineTypes(S.parseInline(INLINE)),
  inlineHrefs: S.parseInline(INLINE).map(function (t) {
    return t.type === 'link_open' ? t.attrGet('href') : null;
  }).filter(Boolean),
  unsafeLink: inlineTypes(S.parseInline('[点我](javascript:evil)')),
  image: S.parseInline('![alt](http://evil/x.png)').map(function (t) {
    return {type: t.type, content: t.content};
  }),
  htmlInline: inlineTypes(S.parseInline(HTML_INLINE)),
  labels: {
    table: S.kindLabel(S.parseBlocks(TABLE)),
    box: S.kindLabel(S.parseBlocks(BOX)),
    code: S.kindLabel(S.parseBlocks(CODE)),
    markdown: S.kindLabel(S.parseBlocks(MARKDOWN)),
  },
  safeUrl: {
    https: S.safeUrl('https://example.com/a'),
    mailto: S.safeUrl('mailto:a@b.c'),
    relative: S.safeUrl('/docs/a'),
    js: S.safeUrl('javascript:evil'),
    protocolRelative: S.safeUrl('//evil.example'),
  },
  pick: S.pickLatestAnswer(LOG),
  pickPlain: S.pickLatestAnswer([{t: 1, kind: 'host', text: 'x'},
                                 {t: 2, kind: 'answer', text: PROSE}]),
  pickManual: S.pickLatestAnswer([{t: 1, kind: 'answer', text: PROSE},
                                  {t: 2, kind: 'manual', text: TABLE}]),
  pickManualPlain: S.pickLatestAnswer([{t: 1, kind: 'answer', text: TABLE},
                                       {t: 2, kind: 'manual', text: PROSE}]),
}));
"""


@unittest.skipUnless(shutil.which("node"), "node not installed")
class StageSidebarJsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        env = dict(os.environ, SIDEBAR_MODULE=str(MODULE))
        proc = subprocess.run(
            ["node", "-e", NODE_CODE], env=env, capture_output=True, text=True,
            timeout=30,
        )
        if proc.returncode != 0:
            raise AssertionError(proc.stderr)
        cls.data = json.loads(proc.stdout)

    def test_vendored_markdown_it_is_present_and_used(self):
        self.assertTrue((VENDOR / "markdown-it.umd.min.js").is_file())
        self.assertTrue((VENDOR / "LICENSE").is_file())
        self.assertEqual(self.data["markdownIt"], "15.0.3")
        self.assertEqual(self.data["version"], "2.0.0")

    def test_structured_detection(self):
        flags = self.data["structured"]
        for key in ("table", "box", "code", "column", "markdown", "pureMd", "indentedFence"):
            self.assertTrue(flags[key], key)
        self.assertFalse(flags["prose"])
        self.assertFalse(flags["inlineOnly"])
        self.assertFalse(flags["html"])
        # 单条 TTS 分段/两条口语 bullet/单个标题不占屏。
        self.assertFalse(flags["singleBullet"])
        self.assertFalse(flags["twoBullets"])
        # 没有标题的纯 bullet 列表仍然算口播；带标题的文档才上屏。
        self.assertFalse(flags["threeBullets"])
        self.assertTrue(flags["headingTwo"])

    def test_markdown_table_is_parsed_with_alignment(self):
        blocks = self.data["table"]
        self.assertEqual([b["type"] for b in blocks], ["table"])
        block = blocks[0]
        self.assertEqual(block["header"], ["项目", "数量", "占比"])
        self.assertEqual(block["rows"], [["联调", "12", "30%"], ["验收", "3", "7%"]])
        self.assertEqual(block["align"], ["left", "right", "center"])

    def test_mixed_text_keeps_prose_and_table(self):
        blocks = self.data["mixed"]
        self.assertEqual([b["type"] for b in blocks], ["p", "table", "p"])
        self.assertEqual(blocks[0]["text"], "答复如下：")
        self.assertEqual(blocks[2]["text"], "以上。")

    def test_box_diagram_stays_monospace(self):
        blocks = self.data["box"]
        self.assertEqual([b["type"] for b in blocks], ["p", "pre"])
        self.assertEqual(blocks[1]["lang"], "diagram")
        self.assertIn("AI会议主持人架构", blocks[1]["text"])
        self.assertIn("┌", blocks[1]["text"])

    def test_code_fence_is_not_flattened(self):
        blocks = self.data["code"]
        self.assertEqual([b["type"] for b in blocks], ["p", "pre", "p"])
        self.assertEqual(blocks[1]["lang"], "python")
        self.assertIn("print", blocks[1]["text"])

    def test_indented_fence_is_accepted(self):
        blocks = self.data["indentedFence"]
        self.assertEqual([b["type"] for b in blocks], ["pre"])
        self.assertEqual(blocks[0]["lang"], "python")
        self.assertIn("print(1)", blocks[0]["text"])

    def test_markdown_headings_quotes_lists_and_rules(self):
        blocks = self.data["markdown"]
        self.assertEqual([b["type"] for b in blocks],
                         ["h", "table", "quote", "h", "list", "list", "hr"])
        self.assertEqual(blocks[0]["level"], 2)
        self.assertEqual(blocks[0]["text"], "联调验收安排")
        self.assertEqual(blocks[2]["text"], "依据：资料1")
        first = blocks[4]
        self.assertEqual([i["text"] for i in first["items"]],
                         ["**周三前**完成申请", "`audit` 回归", "子项"])
        self.assertEqual(first["items"][2]["level"], 1)
        self.assertFalse(first["items"][2]["ordered"])
        self.assertEqual(blocks[5]["items"][0]["text"], "预算待确认")

    def test_ordered_list_start_is_preserved(self):
        blocks = self.data["startList"]
        self.assertEqual([b["type"] for b in blocks], ["list"])
        self.assertEqual(blocks[0]["items"][0]["start"], 3)

    def test_pure_markdown_list_keeps_order_and_nesting(self):
        blocks = self.data["pure"]
        self.assertEqual([b["type"] for b in blocks], ["h", "list", "quote"])
        self.assertEqual(blocks[1]["items"][0]["start"], 1)
        self.assertEqual([i["text"] for i in blocks[1]["items"]], ["第一", "第二"])

    def test_fullwidth_pipe_table_is_still_a_table(self):
        blocks = self.data["fullwide"]
        self.assertEqual([b["type"] for b in blocks], ["table"])
        self.assertEqual(blocks[0]["header"], ["阶段", "时间"])
        self.assertEqual(blocks[0]["rows"], [["联调", "周三"]])

    def test_legacy_table_without_delimiter_and_escaped_pipe(self):
        legacy = self.data["legacy"]
        self.assertEqual([b["type"] for b in legacy], ["table"])
        self.assertEqual(legacy[0]["header"], ["A", "B"])
        self.assertEqual(legacy[0]["rows"], [["粗", "x"]])
        escaped = self.data["escaped"]
        self.assertEqual(escaped[0]["rows"], [["x | y", "z"]])

    def test_table_cells_keep_inline_structure(self):
        blocks = self.data["rich"]
        self.assertEqual(blocks[0]["rows"],
                         [["接口联调", "audit 回归"], ["方案", "[坏链](javascript:evil)"]])
        self.assertEqual(blocks[0]["align"], ["center", "left"])

    def test_inline_markdown_tokens(self):
        types = self.data["inline"]
        for expected in ("strong_open", "code_inline", "link_open",
                         "em_open", "s_open"):
            self.assertIn(expected, types)
        self.assertEqual(self.data["inlineHrefs"], ["https://example.com"])
        self.assertIn("text", types)

    def test_inline_link_scheme_and_image_are_sanitized(self):
        self.assertEqual(self.data["unsafeLink"], ["text"])
        self.assertEqual(self.data["image"], [{"type": "image", "content": "alt"}])
        self.assertEqual(self.data["htmlInline"], ["text"])
        self.assertEqual(self.data["safeUrl"], {
            "https": "https://example.com/a",
            "mailto": "mailto:a@b.c",
            "relative": "/docs/a",
            "js": "",
            "protocolRelative": "",
        })

    def test_kind_labels(self):
        labels = self.data["labels"]
        self.assertEqual(labels["table"], "表格")
        self.assertEqual(labels["box"], "图表")
        self.assertEqual(labels["code"], "代码")
        self.assertEqual(labels["markdown"], "表格")

    def test_table_paginates_with_header_repeated(self):
        pages = self.data["pages"]
        self.assertEqual(pages["count"], 3)
        self.assertEqual(len(pages["pages"]), 3)
        total_rows = 0
        for page in pages["pages"]:
            self.assertEqual(len(page), 1)
            self.assertEqual(page[0]["type"], "table")
            self.assertLessEqual(page[0]["rows"], 3)
            self.assertEqual(page[0]["header"], ["项目", "状态"])
            total_rows += page[0]["rows"]
        self.assertEqual(total_rows, 7)

    def test_pick_latest_answer(self):
        pick = self.data["pick"]
        self.assertIsNotNone(pick)
        self.assertTrue(pick["structured"])
        self.assertEqual(pick["entry"]["t"], 3)
        self.assertEqual(pick["entry"]["citations"][0]["title"], "方案")
        plain = self.data["pickPlain"]
        self.assertIsNotNone(plain)
        self.assertFalse(plain["structured"])

    def test_manual_structured_broadcast_can_preempt_but_plain_manual_cannot(self):
        manual = self.data["pickManual"]
        self.assertTrue(manual["structured"])
        self.assertEqual(manual["entry"]["kind"], "manual")
        keep = self.data["pickManualPlain"]
        self.assertIsNotNone(keep)
        self.assertEqual(keep["entry"]["kind"], "answer")
        self.assertTrue(keep["structured"])


if __name__ == "__main__":
    unittest.main()
