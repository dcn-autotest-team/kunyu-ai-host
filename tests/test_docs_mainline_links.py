"""docs.html 必须把会议主线五步摆到接口表之前。

背景（PM 评审 R12）：全局菜单把 /docs.html 标成「使用文档」，
但页面只有接口/运维表；第一次上手的操作员点进来找不到“这场会怎么开”。
这里只用标准库解析静态 HTML，不启动服务器、不连浏览器。
"""
import re
import unittest
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "web" / "docs.html"

MAINLINE_ID = "meeting-mainline"
STEPS = [
    ("/kickoff.html", "①", "编排节目单"),
    ("/meeting-agenda.html", "②", "议程彩排"),
    ("/console.html", "③", "接管播控"),
    ("/index.html", "④", "开会大屏"),
    ("/minutes.html", "⑤", "会议纪要"),
]
SELF_CLOSING = {"br", "img", "meta", "link", "hr", "input", "use", "source"}
FLOW_STEP_RE = re.compile(
    r"\{key: '(\w+)', n: (\d), label: '([^']*)', short: '[^']*', href: '([^']*)'"
)


class _Section:
    def __init__(self, attrs):
        self.attrs = dict(attrs)
        self.text = []
        self.hrefs = []
        self.rows = 0
        self.cells = 0
        self.step_nos = 0
        self.step_paths = []


class _DocsParser(HTMLParser):
    """收集 section 级事实：文本、链接、行/单元格数、步骤标记。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.sections = []
        self.h1 = []
        self._section = None
        self._depth = 0          # 进入 section 后的标签深度
        self._in_h1 = False

    def handle_starttag(self, tag, attrs):
        if tag in SELF_CLOSING:
            self._mark_void(tag, attrs)
            return
        if tag == "section":
            self._section = _Section(attrs)
            self._depth = 1
        elif self._section is not None:
            self._depth += 1
            self._mark_void(tag, attrs)
        if tag == "h1":
            self._in_h1 = True

    def handle_startendtag(self, tag, attrs):
        self._mark_void(tag, attrs)

    def _mark_void(self, tag, attrs):
        if self._section is None:
            return
        a = dict(attrs)
        if tag == "a" and a.get("href"):
            self._section.hrefs.append(a["href"])
        elif tag == "tr":
            self._section.rows += 1
        elif tag == "td":
            self._section.cells += 1
        elif tag == "span" and "docs-step-no" in (a.get("class") or ""):
            self._section.step_nos += 1
        elif tag == "code" and "docs-step-path" in (a.get("class") or ""):
            self._section.step_paths.append(True)

    def handle_endtag(self, tag):
        if tag == "h1":
            self._in_h1 = False
        if self._section is None:
            return
        self._depth -= 1
        if self._depth == 0:
            self.sections.append(self._section)
            self._section = None

    def handle_data(self, data):
        if self._in_h1:
            self.h1.append(data)
        if self._section is not None:
            self._section.text.append(data)


class DocsMainlineLinksTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = DOCS.read_text(encoding="utf-8")
        parser = _DocsParser()
        parser.feed(cls.html)
        parser.close()
        cls.parser = parser
        cls.h1 = "".join(parser.h1)
        cls.section = next(
            (s for s in parser.sections if s.attrs.get("id") == MAINLINE_ID), None
        )

    def test_h1_keeps_api_ops_title(self):
        # index.html 菜单与 tests/test_settings_features.py 都依赖这个标题。
        self.assertIn("接口与运维速查", self.h1)

    def test_lead_points_to_mainline(self):
        hero = next(
            (s for s in self.parser.sections if "docs-hero" in (s.attrs.get("class") or "")),
            None,
        )
        self.assertIsNotNone(hero, "缺少 docs-hero")
        lead = "".join(hero.text)
        self.assertIn("接口与运维速查", lead)
        self.assertIn("会议怎么开", lead)
        self.assertIn("#" + MAINLINE_ID, hero.hrefs)

    def test_mainline_card_has_five_steps(self):
        self.assertIsNotNone(self.section, "缺少 #%s 卡片" % MAINLINE_ID)
        card = self.section
        text = re.sub(r"\s+", "", "".join(card.text))
        self.assertIn("主线五步", text)
        # 5 行 × 3 列（编号+页面 / 用途 / 下一步），表头另算。
        self.assertEqual(card.step_nos, 5, card.step_nos)
        self.assertEqual(len(card.step_paths), 5, card.step_paths)
        self.assertEqual(card.cells, 15, card.cells)
        self.assertEqual(len(card.hrefs), 5, card.hrefs)
        self.assertEqual(card.hrefs, [href for href, _m, _n in STEPS], card.hrefs)
        for _href, mark, name in STEPS:
            self.assertIn(mark + name, text, mark + name)

    def test_mainline_precedes_api_entry_card(self):
        # 五步卡必须在「常用页面入口」之前，否则就是“翻到最后才看到怎么开会”。
        mainline_at = self.html.index('id="%s"' % MAINLINE_ID)
        entries_at = self.html.index("常用页面入口")
        self.assertLess(mainline_at, entries_at)

    def test_mobile_and_dark_theme_guards(self):
        # 固定列宽 + 路径可断行，保证 390px 不横向溢出；深色主题有独立链接色。
        self.assertIn("table-layout: fixed", self.html)
        self.assertIn("overflow-wrap: anywhere", self.html)
        self.assertIn('html[data-theme="dark"] .docs-steps a', self.html)
        self.assertIn("@media (max-width: 767.98px)", self.html)

    def test_labels_track_flow_strip(self):
        # 文档里的五步必须和四页共用的流程条同名同页，改流程条就得同步改文档。
        flow = (ROOT / "web" / "assets" / "js" / "meeting-flow.js").read_text(encoding="utf-8")
        steps = FLOW_STEP_RE.findall(flow)
        self.assertEqual(len(steps), 5, steps)
        doc_hrefs = [h for h, _m, _n in STEPS]
        strip_hrefs = [href[1:] if href.startswith("./") else href
                       for _key, _n, _label, href in steps]
        self.assertEqual(strip_hrefs, doc_hrefs, strip_hrefs)
        card_text = _squash("".join(self.section.text))
        for _key, _n, label, _href in steps:
            self.assertIn(_squash(label), card_text, label)


def _squash(text):
    return re.sub(r"[\s·・]", "", text)


if __name__ == "__main__":
    unittest.main()
