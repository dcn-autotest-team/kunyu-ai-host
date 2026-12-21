"""#458 回归：桌面档（1440）命中区 ≥44×44，移动档（390）不回退。

静态部分断言共享基线与各页 CSS 的存在；浏览器部分用本地静态服务器 + Playwright
在 1440x900（深/浅）与 390x844 下扫描真实命中区。静态服务器没有业务 API，
只忽略 404 资源噪声，页面脚本错误仍算失败。
"""
import re
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
HOST_WEB = ROOT / "event_host" / "web"
BASELINE = "web/assets/touch-baseline.css"

# 1440 断言 0 个 <24；除会议议程页的原生复选框（24×24，真实点击目标是 44px 的 label）
# 外，也断言 0 个 <44。
PAGES = (
    "index.html",
    "manage.html",
    "host.html",
    "console-next.html",
    "voice_ab.html",
    "minutes.html",
    "history.html",
    "kickoff.html",
    "meeting-agenda.html",
    "console-rehearsal.html",
    "studio-demo.html",
    "event/console.html",
)

# 390 上这些页面 #458 之后必须保持 0 个 <44（会议议程页的原生复选框除外）。
MOBILE_CLEAN = (
    "index.html",
    "manage.html",
    "host.html",
    "console-next.html",
    "voice_ab.html",
    "minutes.html",
    "history.html",
    "kickoff.html",
    "console-rehearsal.html",
    "studio-demo.html",
    "event/console.html",
)

CHECKBOX_EXCEPTION = ("meeting-agenda.html", "agendaAudio")
# #458 全站复扫（中文页 + event 现场工具页）：1440/390、深/浅两主题下，
# 任何可见可交互元素的真实矩形 min(w,h) 都必须 >=24（原生 checkbox/radio
# 允许保留视觉尺寸，但外层/关联 label 必须 >=44×44）。英文页另开 #493。
FULL_SCAN = (
    "index.html",
    "manage.html",
    "host.html",
    "console.html",
    "console-legacy.html",
    "console-next.html",
    "console-notion-demo.html",
    "console-rehearsal.html",
    "voice_ab.html",
    "minutes.html",
    "history.html",
    "kickoff.html",
    "meeting-agenda.html",
    "studio-demo.html",
    "avatars.html",
    "admin.html",
    "avatar.html",
    "after-meeting.html",
    "virtualcam.html",
    "motion-demo.html",
    "meetings.html",
    "templates.html",
    "docs.html",
    "tts/index.html",
    "tts/voice.html",
    "event/console.html",
    "event/rundown.html",
    "event/preflight.html",
    "event/recap.html",
    "event/qa-console.html",
    "event/soundcheck.html",
    "event/speaker-timer.html",
    "event/stage-preview.html",
    "event/editor.html",
    "event/backup.html",
    "event/qa.html",
)

HIT_PROBE = """
() => {
  // 展开 details：折叠状态的内容不算“可见”，但展开后必须同样达标。
  document.querySelectorAll('details').forEach(d => { d.open = true; });
  const items = [];
  document.querySelectorAll(
    'button, a[href], input:not([type="hidden"]), select, textarea, summary, ' +
    'audio[controls], [role="button"], [tabindex]:not([tabindex="-1"])'
  ).forEach(el => {
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    if (r.width <= 0 || r.height <= 0 || s.display === 'none' || s.visibility === 'hidden') return;
    if (el.checkVisibility && !el.checkVisibility({checkOpacity: false, checkVisibilityCSS: true})) return;
    let hitW = r.width, hitH = r.height;
    try {
      const after = getComputedStyle(el, '::after');
      if (after && after.content && after.content !== 'none') {
        const w = parseFloat(after.width), h = parseFloat(after.height);
        if (!isNaN(w) && w > hitW) hitW = w;
        if (!isNaN(h) && h > hitH) hitH = h;
      }
    } catch (e) {}
    let parentLabel = null;
    if (el.matches('input[type="checkbox"], input[type="radio"]')) {
      const lab = el.closest('label') || (el.id && document.querySelector(`label[for="${el.id}"]`));
      if (lab) { const lr = lab.getBoundingClientRect(); parentLabel = { w: lr.width, h: lr.height }; }
    }
    items.push({
      tag: el.tagName.toLowerCase(), id: el.id || '', cls: String(el.className || '').slice(0, 40),
      type: el.getAttribute('type') || '',
      w: Math.round(r.width * 10) / 10, h: Math.round(r.height * 10) / 10,
      hitW: Math.round(hitW * 10) / 10, hitH: Math.round(hitH * 10) / 10,
      label: (el.getAttribute('aria-label') || el.getAttribute('title') || el.textContent || '').trim().replace(/\\s+/g, ' ').slice(0, 24),
      parentLabel,
    });
  });
  return {
    items,
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}
"""
# 硬门槛复扫要包含 label[for]（它和控件同属指针目标）；严格 44 的旧断言只在
# 既有页面上跑，不改选择器，避免把各页标签的统一加高一次性拉进来。
HARD_PROBE = HIT_PROBE.replace("textarea, summary, '", "textarea, summary, label[for], '")

REAL_RECTS_PROBE = """
(sel) => {
  document.querySelectorAll('details').forEach(d => { d.open = true; });
  return [...document.querySelectorAll(sel)].filter(el => {
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    if (r.width <= 0 || r.height <= 0 || s.display === 'none' || s.visibility === 'hidden') return false;
    if (el.checkVisibility && !el.checkVisibility({checkOpacity: false, checkVisibilityCSS: true})) return false;
    return true;
  }).map(el => {
    const r = el.getBoundingClientRect();
    return {
      tag: el.tagName.toLowerCase(), id: el.id || '',
      w: Math.round(r.width * 10) / 10, h: Math.round(r.height * 10) / 10,
      label: (el.textContent || '').trim().replace(/\\s+/g, ' ').slice(0, 24),
    };
  });
}
"""

# #458 复检：avatar.html 的「返回形象管理」与「高级参数 (可选)」是 21px 高的
# 行内文字链接。命中盒用 padding-block 外扩到 45px，再用负外边距抵消；
# 这里同时量文字自身矩形，确认字号/位置与撤掉 .kt-touch-link 时一致。
AVATAR_LINKS_PROBE = """
() => {
  const back = Array.from(document.querySelectorAll('a'))
    .find(a => a.textContent.trim() === '返回形象管理');
  const adv = Array.from(document.querySelectorAll('a'))
    .find(a => a.textContent.includes('高级参数'));
  const box = el => {
    const b = el.getBoundingClientRect();
    return {x: b.x, y: b.y, w: b.width, h: b.height};
  };
  const textBox = el => {
    const range = document.createRange();
    const node = Array.from(el.childNodes).find(n => n.nodeType === 3 && n.textContent.trim());
    range.selectNodeContents(node || el);
    const b = range.getBoundingClientRect();
    return {x: b.x, y: b.y, w: b.width, h: b.height};
  };
  const snapshot = () => ({
    backBox: box(back), advBox: box(adv),
    backText: textBox(back), advText: textBox(adv),
    navH: document.querySelector('nav').offsetHeight,
    advRowH: adv.parentElement.offsetHeight,
    submit: box(document.getElementById('submitBtn')),
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  });
  const fixed = snapshot();
  back.classList.remove('kt-touch-link');
  adv.classList.remove('kt-touch-link');
  const plain = snapshot();
  back.classList.add('kt-touch-link');
  adv.classList.add('kt-touch-link');
  return {fixed, plain};
}
"""

# manage.html 的「版本历史（3）」只在 /api/avatar 有品牌舞台快照时才会渲染，
# 静态页看不到这条 <=24 的 summary。这里给出最小夹具（3 个归档版本 + 1 个在用形象）。
AVATAR_HISTORY_FIXTURE = {"code": 0, "data": {"avatars": [
    {"avatar_id": "wave_stage_man_v1", "name": "品牌舞台 T3", "status": "completed"},
    {"avatar_id": "wave_stage_man_v2", "name": "品牌舞台 T3", "status": "completed"},
    {"avatar_id": "wave_stage_man_v3", "name": "品牌舞台 T3", "status": "completed"},
    {"avatar_id": "wave_stage_man", "name": "品牌舞台", "status": "completed", "in_use": True},
]}}

# #458 复检：summary 命中盒用 padding-block 外扩后用负外边距抵消，
# 因此命中高度必须 >=44 而文字、卡片高度、展开后的行距与整页高度都不动。
MANAGE_HISTORY_PROBE = """
() => {
  const d = document.querySelector('.avatar-history');
  const s = d.querySelector('summary');
  const textBox = () => {
    const range = document.createRange();
    range.selectNodeContents(s);
    const b = range.getBoundingClientRect();
    return {x: b.x, y: b.y, w: b.width, h: b.height};
  };
  const snap = () => {
    const sb = s.getBoundingClientRect();
    const row = d.querySelector('.history-row');
    return {
      summary: {x: sb.x, y: sb.y, w: sb.width, h: sb.height},
      text: textBox(),
      detailsH: d.offsetHeight,
      rowTop: row ? row.getBoundingClientRect().top : null,
      paneTop: document.getElementById('pane-avatars').offsetTop,
      docH: document.documentElement.scrollHeight,
      fontSize: getComputedStyle(s).fontSize,
      lineHeight: getComputedStyle(s).lineHeight,
      label: s.textContent.trim(),
      open: d.open,
      overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    };
  };
  const fixed = snap();
  const prev = s.getAttribute('style');
  s.style.paddingBlock = '0px';
  s.style.marginBlock = '0px';
  const plain = snap();
  if (prev === null) s.removeAttribute('style'); else s.setAttribute('style', prev);
  return {fixed, plain};
}
"""

# 命中盒上沿（外扩出来的 13px 区域）在修复前落在卡片空白处，点不动。
MANAGE_HISTORY_EDGE_POINT = """
() => {
  const s = document.querySelector('.avatar-history summary');
  const r = s.getBoundingClientRect();
  return [r.x + r.width / 2, r.top + 4];
}
"""


def page_path(rel):
    if rel.startswith("event/"):
        return HOST_WEB / rel[len("event/"):]
    return WEB / rel


def text(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def css_no_comments(html):
    css = "\n".join(m.group(1) for m in re.finditer(r"<style[^>]*>(.*?)</style>", html, re.S))
    return re.sub(r"/\*.*?\*/", "", css, flags=re.S)


class DesktopTouchBaselineStaticTest(unittest.TestCase):
    def test_touched_pages_load_the_shared_baseline(self):
        for rel in PAGES:
            with self.subTest(page=rel):
                self.assertIn("/assets/touch-baseline.css", page_path(rel).read_text(encoding="utf-8"))

    def test_baseline_has_desktop_44px_layer(self):
        css = re.sub(r"/\*.*?\*/", "", text(BASELINE), flags=re.S)
        self.assertRegex(css, r"@media\s*\(min-width:\s*821px\)")
        # 页头/工具条上的共用控件 + 共享顶栏触发按钮
        self.assertIn("#kunyuCmdTrigger", css)
        self.assertIn("#kunyuThemeToggle", css)
        self.assertRegex(css, r"\.kt-page-link")
        self.assertRegex(css, r"\.hist-btn")
        self.assertRegex(css, r"\.quiet")
        self.assertIn("width: max(44px, 100%)", css)
        self.assertIn("height: max(44px, 100%)", css)

    def test_named_offenders_have_real_44px_hit_areas(self):
        # host：会议资料/上一场纪要里的文字按钮与来源按钮
        host = text("web/host.html")
        self.assertRegex(host, r"\.kt-link-btn\s*\{[^}]*padding:\s*13px 10px")
        self.assertRegex(host, r"\.kt-link-btn\s*\{[^}]*margin:\s*-13px -10px")
        brief = text("web/assets/host-brief.css")
        self.assertRegex(brief, r"@media\s*\(min-width:\s*821px\)[\s\S]{0,200}\.kt-brief-source\s*\{[^}]*padding-block:\s*13px")
        # manage：页脚「打开编导台」、设置页「站内接口与运维速查」
        manage = text("web/manage.html")
        self.assertRegex(manage, r"a\.ms-auto\s*\{[^}]*min-height:\s*44px")
        self.assertRegex(manage, r"\.settings-doc-links a\s*\{[^}]*min-height:\s*44px")
        self.assertIn('href="./docs.html"', manage)
        # console-next：说明行里的「打开完整工作区」
        self.assertIn(".kt-btn, .kt-link", text(BASELINE))
        # voice_ab：页头三个文字入口
        voice = text("web/voice_ab.html")
        self.assertRegex(voice, r"\.page-links a\s*\{[^}]*min-width:\s*44px[^}]*min-height:\s*44px")
        self.assertRegex(voice, r"\.page-links a\s*\{[^}]*padding-inline:\s*13px[^}]*margin-inline:\s*-13px")
        # minutes：目录空态「打开主持页」
        self.assertRegex(text("web/minutes.html"), r"\.rail-empty a\s*\{[^}]*padding-block:\s*14px")

    def test_form_controls_and_pager_reach_44_where_visual_growth_is_safe(self):
        # index：搜索框与轮播圆点
        index = text("web/index.html")
        self.assertRegex(index, r"#captionSearch\s*\{[^}]*height:\s*44px")
        self.assertRegex(index, r"\.cover-dot\s*\{[^}]*width:\s*44px[^}]*height:\s*44px")
        # console-next/console：模板名输入框
        self.assertRegex(text("web/console-next.html"), r"#templateName\s*\{[^}]*min-height:\s*44px")
        # voice_ab：下拉框与音频控件
        self.assertRegex(text("web/voice_ab.html"), r"\.ab-tools select, \.ab-player audio\s*\{[^}]*min-height:\s*44px")
        # history/minutes：筛选框
        self.assertRegex(text("web/history.html"), r"#qInput, #dateInput\s*\{[^}]*min-height:\s*44px")
        self.assertRegex(text("web/minutes.html"), r"\.rail-search input\s*\{[^}]*height:\s*44px")
        # host：议程标题（透明输入框加高后用负外边距抵消）
        self.assertRegex(text("web/host.html"), r"#agendaList \.kt-agenda-title\s*\{[^}]*height:\s*44px[^}]*margin-block:\s*-6px")

    def test_meeting_agenda_checkbox_uses_44px_label_target(self):
        css = text("web/assets/meeting-agenda-page.css")
        self.assertRegex(css, r"\.agenda-audio label\s*\{[^}]*min-height:\s*44px")
        self.assertRegex(css, r"\.agenda-audio input\s*\{[^}]*width:\s*24px[^}]*height:\s*24px")
        # 议程式按钮与列表行
        desk = text("web/assets/meeting-agenda-desk.css")
        self.assertRegex(desk, r"@media \(min-width: 821px\)[\s\S]{0,400}\.meeting-agenda button\s*\{[^}]*position:\s*relative")

    def test_avatar_text_links_use_scoped_44px_hit_area(self):
        # 复检只涉及 avatar.html 这两处；新增的类按页面作用域命名，不动共享组件
        avatar = text("web/avatar.html")
        self.assertRegex(avatar, r"\.kt-touch-link\s*\{[^}]*padding-block:\s*12px[^}]*margin-block:\s*-12px")
        self.assertRegex(avatar, r'class="[^"]*kt-touch-link[^"]*">返回形象管理</a>')
        self.assertRegex(avatar, r'class="[^"]*kt-touch-link[^"]*"\s+data-bs-toggle="collapse"')

    def test_manage_avatar_history_summary_uses_scoped_44px_hit_area(self):
        # 版本历史 summary 只在 manage.html 出现，按页面作用域加高，
        # 不动全站 summary/details 的通用规则（其它页仍有各自的行高）。
        css = css_no_comments(text("web/manage.html"))
        self.assertRegex(
            css,
            r"@media \(min-width: 821px\)\s*\{[\s\S]{0,200}"
            r"\.avatar-history > summary\s*\{[\s\S]{0,120}"
            r"padding-block:\s*13px;[\s\S]{0,60}margin-block:\s*-13px;",
        )
        # 只有这个作用域选择器吃到 13px 外扩，没有把其它页的 details/summary 一起拉高
        self.assertEqual(1, css.count(".avatar-history > summary"))
        self.assertEqual(1, css.count("padding-block: 13px;"))

    def test_reopened_offenders_have_scoped_real_44px_hit_boxes(self):
        next_css = css_no_comments(text("web/console-next.html"))
        self.assertRegex(
            next_css,
            r"\.template-bar > label, \.copy-head label[\s\S]{0,120}padding-block:\s*12px",
        )
        manage_css = css_no_comments(text("web/manage.html"))
        self.assertRegex(
            manage_css,
            r"#pane-tts \.form-label[\s\S]{0,160}padding-block:\s*12\.25px",
        )
        self.assertRegex(
            manage_css,
            r"#pane-tts \.tts-voice-toolbar a\.btn[\s\S]{0,200}padding-block:\s*13px !important",
        )
        self.assertRegex(
            css_no_comments(text("web/tts/voice.html")),
            r"\.form-label\[for\][\s\S]{0,120}padding-block:\s*11\.5px",
        )
        motion = css_no_comments(text("web/motion-demo.html"))
        self.assertRegex(
            motion, r"\.motion-demo \.utility > summary[\s\S]{0,60}padding-block:\s*14\.5px"
        )
        self.assertRegex(
            motion, r"\.motion-demo \.tab[\s\S]{0,60}padding-block:\s*11\.5px"
        )
        self.assertRegex(
            motion, r"\.motion-demo \.signal-button[\s\S]{0,200}padding-block:\s*13\.85px"
        )
        self.assertRegex(motion, r"\.motion-demo \.signal-button::before")
        self.assertRegex(
            css_no_comments(text("web/console-legacy.html")),
            r"body\.console \.monitor-switch[\s\S]{0,60}padding-block:\s*12\.5px",
        )
        self.assertRegex(
            css_no_comments(text("web/virtualcam.html")),
            r"#engineHint a[\s\S]{0,80}padding-block:\s*14px",
        )
        self.assertRegex(
            css_no_comments(text("web/console.html")),
            r"\.entry li a[\s\S]{0,80}padding-block:\s*12\.5px",
        )
        self.assertRegex(
            css_no_comments(text("event_host/web/rundown.html")),
            r"\.rd-details summary[\s\S]{0,110}min-height:\s*44px",
        )
        editor = css_no_comments(text("event_host/web/editor.html"))
        self.assertRegex(
            editor, r"\.ed-label\[for\][\s\S]{0,90}padding-block:\s*15px"
        )
        self.assertRegex(
            editor, r"\.ed-links a[\s\S]{0,90}padding-block:\s*14px"
        )
        self.assertRegex(
            css_no_comments(text("event_host/web/soundcheck.html")),
            r"\.head a, \.links a[\s\S]{0,80}padding-block:\s*14px",
        )
        self.assertRegex(
            css_no_comments(text("event_host/web/stage-preview.html")),
            r"\.pv-tool-status\[for\][\s\S]{0,80}padding-block:\s*14px",
        )



class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def handle_error(self, request, client_address):
        pass

    def copyfile(self, source, outputfile):
        try:
            super().copyfile(source, outputfile)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass

    def translate_path(self, path):
        rel = path.split("?", 1)[0].split("#", 1)[0].lstrip("/")
        if rel.startswith("event/"):
            return str(HOST_WEB / rel[len("event/"):])
        for cand in (WEB / rel, ROOT / rel):
            if cand.is_file():
                return str(cand)
        return str(WEB / rel)


class DesktopTouchBaselineBrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright  # noqa: F401
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest("playwright not installed") from exc
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler, directory=str(WEB)))
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = "http://127.0.0.1:%d" % cls.server.server_address[1]

        from playwright.sync_api import sync_playwright
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.server.shutdown()
        cls.server.server_close()

    def assert_small(self, page_name, probe, hard_only=False, real=False):
        offenders = []
        for item in probe["items"]:
            # #458：QA 用 getBoundingClientRect 判命中区，24 硬门槛必须看真实盒。
            # 原生 checkbox/radio 可以保留视觉尺寸，但外层/关联 label 必须 >=44×44。
            if item["tag"] == "input" and item["type"] in ("checkbox", "radio"):
                label = item.get("parentLabel")
                if label and label["w"] >= 44 and label["h"] >= 44:
                    continue
            width = item["w"] if real else item["hitW"]
            height = item["h"] if real else item["hitH"]
            if hard_only and width >= 24 and height >= 24:
                continue
            if width < 44 or height < 44:
                offenders.append(
                    f"{page_name} {item['tag']}#{item['id']}.{item['cls']} "
                    f"{item['w']}x{item['h']}->{width}x{height} {item['label']}"
                )
        self.assertEqual([], offenders)

    def test_1440_no_hard_small_targets_and_no_overflow(self):
        for page_name in PAGES:
            for theme in ("dark", "light"):
                with self.subTest(page=page_name, theme=theme):
                    context = self.browser.new_context(viewport={"width": 1440, "height": 900})
                    page = context.new_page()
                    page.set_default_timeout(10000)
                    errors = []
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    page.goto(self.base_url + "/" + page_name, wait_until="domcontentloaded")
                    page.evaluate(
                        "t => { localStorage.setItem('kunyu_theme', t);"
                        " document.documentElement.setAttribute('data-theme', t); }", theme)
                    page.wait_for_timeout(350)
                    probe = page.evaluate(HIT_PROBE)
                    try:
                        # 0 个 <24 —— 硬门槛
                        self.assert_small(page_name, probe, hard_only=True, real=True)
                        # 允许的原生复选框例外：24×24 命中盒 + 44px label
                        small = [
                            it for it in probe["items"]
                            if it["hitW"] < 44 or it["hitH"] < 44
                        ]
                        if page_name == CHECKBOX_EXCEPTION[0]:
                            small = [it for it in small if it["id"] != CHECKBOX_EXCEPTION[1]]
                            checkbox = next(
                                it for it in probe["items"] if it["id"] == CHECKBOX_EXCEPTION[1])
                            self.assertEqual((24, 24), (checkbox["hitW"], checkbox["hitH"]))
                        self.assertEqual([], [
                            f"{it['tag']}#{it['id']}.{it['cls']} {it['w']}x{it['h']}"
                            for it in small
                        ])
                        self.assertEqual(0, probe["overflow"])
                        self.assertEqual([], errors)
                    finally:
                        context.close()

    def test_390_keeps_no_hard_small_targets_and_no_overflow(self):
        for page_name in PAGES:
            with self.subTest(page=page_name):
                context = self.browser.new_context(viewport={"width": 390, "height": 844})
                page = context.new_page()
                page.set_default_timeout(10000)
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.goto(self.base_url + "/" + page_name, wait_until="domcontentloaded")
                page.wait_for_timeout(350)
                probe = page.evaluate(HIT_PROBE)
                try:
                    self.assert_small(page_name, probe, hard_only=True, real=True)
                    if page_name in MOBILE_CLEAN:
                        self.assert_small(page_name, probe)
                    self.assertEqual(0, probe["overflow"])
                    self.assertEqual([], errors)
                finally:
                    context.close()

    def test_minutes_and_workspace_links_have_real_44px_boxes_and_clickable_edges(self):
        # 纪要链接依赖上一场数据；工作区链接藏在折叠面板里。不能用 ::after 尺寸替代链接自身。
        def fixture(route):
            path = route.request.url.split("?", 1)[0]
            data = {}
            if path.endswith("/host/status"):
                data = {"running": False, "last_minutes_path": "sample.md"}
            elif path.endswith("/host/minutes/list"):
                data = {"items": [{"file": "sample.md"}]}
            elif path.endswith("/host/minutes"):
                route.fulfill(body="## 议程\n1. 上一场测试（5分钟，done）", content_type="text/plain; charset=utf-8")
                return
            route.fulfill(json={"code": 0, "data": data})

        for width, height in ((1440, 900), (390, 844)):
            for theme in ("dark", "light"):
                for name, label in (("host.html", "查看上一场纪要"), ("console-next.html", "打开完整工作区")):
                    with self.subTest(width=width, theme=theme, link=label), self.browser.new_context(
                        viewport={"width": width, "height": height}, has_touch=width == 390,
                    ) as context:
                        page = context.new_page()
                        page.set_default_timeout(10000)
                        page.route("**/api/**", fixture)
                        errors = []
                        page.on("pageerror", lambda e: errors.append(str(e)))
                        for bottom in (False, True):
                            page.goto(f"{self.base_url}/{name}?theme={theme}", wait_until="domcontentloaded")
                            if name == "console-next.html":
                                page.locator("#meetingAgenda > summary").click()
                            link = page.get_by_role("link", name=label, exact=True)
                            link.evaluate("a => a.scrollIntoView({block: 'center', behavior: 'instant'})")
                            link.click(trial=True)
                            box = link.bounding_box()
                            self.assertGreaterEqual(min(box["width"], box["height"]), 44)
                            self.assertEqual(theme, page.locator("html").get_attribute("data-theme"))
                            self.assertEqual(0, page.locator("html").evaluate("e => e.scrollWidth - e.clientWidth"))
                            if name == "console-next.html":
                                frame = page.locator("#meetingAgenda iframe").bounding_box()
                                self.assertLessEqual(box["y"] + box["height"], frame["y"] + 0.1)
                            x = box["x"] + box["width"] / 2
                            y = box["y"] + (box["height"] - 1 if bottom else 1)
                            click = page.touchscreen.tap if width == 390 else page.mouse.click
                            click(x, y)
                            if name == "host.html":
                                page.locator("#minutesMask.is-open .md-summary-text").filter(has_text="上一场测试").wait_for()
                                page.get_by_role("button", name="关闭会议纪要").click()
                                page.locator("#minutesMask.is-open").wait_for(state="detached")
                            else:
                                page.wait_for_url(self.base_url + "/meeting-agenda.html", wait_until="domcontentloaded")
                                page.locator("main.agenda-page .agenda-page-top a").wait_for()
                        self.assertEqual([], errors)

    def test_avatar_text_links_hit_44_at_1440_and_390_without_layout_shift(self):
        for width, height in ((1440, 900), (390, 844)):
            for theme in ("dark", "light"):
                with self.subTest(viewport=f"{width}x{height}", theme=theme):
                    context = self.browser.new_context(viewport={"width": width, "height": height})
                    page = context.new_page()
                    page.set_default_timeout(10000)
                    errors = []
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    page.goto(self.base_url + "/avatar.html", wait_until="domcontentloaded")
                    page.evaluate(
                        "t => { localStorage.setItem('kunyu_theme', t);"
                        " document.documentElement.setAttribute('data-theme', t); }", theme)
                    page.wait_for_timeout(350)
                    probe = page.evaluate(AVATAR_LINKS_PROBE)
                    try:
                        fixed, plain = probe["fixed"], probe["plain"]
                        for name in ("backBox", "advBox"):
                            self.assertGreaterEqual(fixed[name]["w"], 44, name)
                            self.assertGreaterEqual(fixed[name]["h"], 44, name)
                        # 视觉不动：文字自身矩形与撤掉 .kt-touch-link 后逐像素一致
                        self.assertEqual(plain["backText"], fixed["backText"])
                        self.assertEqual(plain["advText"], fixed["advText"])
                        # 排版不动：页头高度、高级参数行高、提交按钮位置不变
                        self.assertEqual(plain["navH"], fixed["navH"])
                        self.assertEqual(plain["advRowH"], fixed["advRowH"])
                        self.assertEqual(plain["submit"], fixed["submit"])
                        self.assertEqual(0, fixed["overflow"])
                        self.assertEqual([], errors)
                    finally:
                        context.close()

    def test_manage_avatar_history_summary_hits_44_without_layout_shift(self):
        # 「版本历史（3）」只在 /api/avatar 返回品牌舞台快照时才渲染，静态页量不到；
        # 这里注入夹具后再量 1440 与 390，并验证 summary 仍能开合。
        def serve_avatar_list(route):
            url = route.request.url.split("?")[0].split("#")[0]
            if url.endswith("/api/avatar"):
                route.fulfill(json=AVATAR_HISTORY_FIXTURE)
            else:
                route.continue_()

        for width, height in ((1440, 900), (390, 844)):
            for theme in ("dark", "light"):
                with self.subTest(viewport=f"{width}x{height}", theme=theme):
                    context = self.browser.new_context(viewport={"width": width, "height": height})
                    page = context.new_page()
                    page.set_default_timeout(10000)
                    errors = []
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    page.route("**/api/avatar*", serve_avatar_list)
                    page.goto(self.base_url + "/manage.html#avatars", wait_until="domcontentloaded")
                    page.evaluate(
                        "t => { localStorage.setItem('kunyu_theme', t);"
                        " document.documentElement.setAttribute('data-theme', t); }", theme)
                    page.wait_for_timeout(300)
                    page.evaluate("() => loadAvatars()")
                    page.wait_for_selector(".avatar-history summary", timeout=5000)
                    probe = page.evaluate(MANAGE_HISTORY_PROBE)
                    try:
                        fixed, plain = probe["fixed"], probe["plain"]
                        self.assertEqual("版本历史（3）", fixed["label"])
                        # 命中区：横向满行，纵向 >=44
                        self.assertGreaterEqual(fixed["summary"]["w"], 44)
                        self.assertGreaterEqual(fixed["summary"]["h"], 44)
                        # 视觉/排版不动：文字矩形、卡片高度、展开行顶、整页高度逐值相等
                        self.assertEqual(plain["text"], fixed["text"])
                        self.assertEqual(plain["detailsH"], fixed["detailsH"])
                        self.assertEqual(plain["rowTop"], fixed["rowTop"])
                        self.assertEqual(plain["paneTop"], fixed["paneTop"])
                        self.assertEqual(plain["docH"], fixed["docH"])
                        self.assertEqual(plain["fontSize"], fixed["fontSize"])
                        self.assertEqual(plain["lineHeight"], fixed["lineHeight"])
                        self.assertEqual(0, fixed["overflow"])
                        self.assertEqual(0, plain["overflow"])

                        # summary 仍是真实开合控件：点一次开、再点一次关
                        self.assertFalse(fixed["open"])
                        page.click(".avatar-history summary")
                        self.assertTrue(page.evaluate(
                            "() => document.querySelector('.avatar-history').open"))
                        page.click(".avatar-history summary")
                        self.assertFalse(page.evaluate(
                            "() => document.querySelector('.avatar-history').open"))
                        # 外扩命中区上沿（离顶部 4px）也要点得动 —— 修复前这里落在卡片空白
                        page.locator(".avatar-history summary").scroll_into_view_if_needed()
                        page.wait_for_timeout(100)
                        point = page.evaluate(MANAGE_HISTORY_EDGE_POINT)
                        page.mouse.click(*point)
                        self.assertTrue(page.evaluate(
                            "() => document.querySelector('.avatar-history').open"))
                        page.mouse.click(*point)
                        self.assertFalse(page.evaluate(
                            "() => document.querySelector('.avatar-history').open"))
                        self.assertEqual([], errors)
                    finally:
                        context.close()


    def test_full_scan_real_hard_targets_zero(self):
        for page_name in FULL_SCAN:
            for width, height in ((1440, 900), (390, 844)):
                for theme in ("dark", "light"):
                    with self.subTest(
                        page=page_name, viewport=f"{width}x{height}", theme=theme
                    ), self.browser.new_context(
                        viewport={"width": width, "height": height}
                    ) as context:
                        page = context.new_page()
                        page.set_default_timeout(15000)
                        errors = []
                        page.on("pageerror", lambda e: errors.append(str(e)))
                        page.goto(
                            self.base_url + "/" + page_name, wait_until="domcontentloaded"
                        )
                        page.evaluate(
                            "t => { localStorage.setItem('kunyu_theme', t);"
                            " document.documentElement.setAttribute('data-theme', t); }",
                            theme,
                        )
                        page.wait_for_timeout(350)
                        probe = page.evaluate(HARD_PROBE)
                        self.assert_small(page_name, probe, hard_only=True, real=True)
                        self.assertEqual(0, probe["overflow"])
                        self.assertEqual([], errors)

    def test_reopened_offenders_have_real_44px_hit_boxes(self):
        cases = (
            ("console-next.html", ".template-bar > label, .copy-head label"),
            ("manage.html#tts", "#pane-tts .form-label, #pane-tts .tts-voice-toolbar .btn"),
            ("tts/voice.html", 'label[for="serverUrl"]'),
            (
                "motion-demo.html",
                ".signal-button, .tab, .monitor-switch, .speech-options .check, .utility > summary",
            ),
            (
                "console-legacy.html",
                "#btnOpenMeeting, #btnOpenAudit, .monitor-switch, .utility > summary",
            ),
            ("event/rundown.html", ".rd-details summary"),
            ("event/editor.html", ".ed-label[for], .ed-links a"),
            ("event/soundcheck.html", ".head a, .links a"),
            ("event/stage-preview.html", '.pv-tool-status[for]'),
        )
        for width, height in ((1440, 900), (390, 844)):
            for page_name, selector in cases:
                with self.subTest(
                    viewport=f"{width}x{height}", page=page_name, selector=selector
                ), self.browser.new_context(
                    viewport={"width": width, "height": height}
                ) as context:
                    page = context.new_page()
                    page.set_default_timeout(10000)
                    errors = []
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    page.goto(self.base_url + "/" + page_name, wait_until="domcontentloaded")
                    page.evaluate(
                        "t => { localStorage.setItem('kunyu_theme', t);"
                        " document.documentElement.setAttribute('data-theme', t); }",
                        "dark",
                    )
                    page.wait_for_timeout(350)
                    rects = page.evaluate(REAL_RECTS_PROBE, selector)
                    self.assertTrue(rects, f"{page_name} {selector} 没有可见控件")
                    for item in rects:
                        self.assertGreaterEqual(item["h"], 44, item)
                        self.assertGreaterEqual(min(item["w"], item["h"]), 24, item)
                    self.assertEqual(
                        0,
                        page.evaluate(
                            "document.documentElement.scrollWidth"
                            " - document.documentElement.clientWidth"
                        ),
                    )
                    self.assertEqual([], errors)

    def test_offender_label_and_summary_edges_are_clickable(self):
        def click_top(selector):
            link = page.locator(selector).first
            link.scroll_into_view_if_needed()
            # 点在 44px 命中盒的上沿（外扩出来的 padding 区），而不是文字上
            link.click(position={"x": 4, "y": 2})

        context = self.browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        page.set_default_timeout(10000)
        try:
            # 模板/文案 label 的上沿（外扩出来的 12px）必须能把焦点交给输入框
            page.goto(self.base_url + "/console-next.html", wait_until="domcontentloaded")
            page.wait_for_timeout(300)
            page.locator("#reuseMore > summary").click()
            click_top('.template-bar > label[for="templateName"]')
            self.assertEqual("templateName", page.evaluate("document.activeElement.id"))
            page.evaluate("document.querySelectorAll('details').forEach(d => { d.open = true; })")
            click_top('.copy-head label[for="copy"]')
            self.assertEqual("copy", page.evaluate("document.activeElement.id"))

            page.goto(self.base_url + "/manage.html#tts", wait_until="domcontentloaded")
            page.wait_for_timeout(500)
            click_top('label[for="synthText"]')
            self.assertEqual("synthText", page.evaluate("document.activeElement.id"))

            # 运行单折叠头在上沿也要能开合
            page.goto(self.base_url + "/event/rundown.html", wait_until="domcontentloaded")
            page.wait_for_timeout(400)
            details = page.locator(".rd-details").first
            before = details.evaluate("d => d.open")
            click_top(".rd-details summary")
            self.assertNotEqual(before, details.evaluate("d => d.open"))

            page.goto(self.base_url + "/event/editor.html", wait_until="domcontentloaded")
            page.wait_for_timeout(300)
            click_top('label[for="packSelect"]')
            self.assertEqual("packSelect", page.evaluate("document.activeElement.id"))

            page.goto(self.base_url + "/event/stage-preview.html", wait_until="domcontentloaded")
            page.wait_for_timeout(300)
            click_top('.pv-tool-status[for="packInput"]')
            self.assertEqual("packInput", page.evaluate("document.activeElement.id"))

            # 分段 Tab 的 label 上沿也要能切换；监听开关的 label 要能勾选
            page.goto(self.base_url + "/motion-demo.html", wait_until="domcontentloaded")
            page.wait_for_timeout(300)
            click_top('label[for="tabPreflight"]')
            self.assertTrue(
                page.evaluate("document.getElementById('tabPreflight').checked")
            )
            click_top(".monitor-switch")
            self.assertTrue(
                page.evaluate("document.getElementById('demoMonitorToggle').checked")
            )

            # 离线提示里的「打开舞台页」是动态渲染的，单独把状态切出来量 + 试点击
            page.goto(self.base_url + "/virtualcam.html", wait_until="domcontentloaded")
            page.wait_for_timeout(300)
            page.evaluate("updateStatusIndicator('offline')")
            link = page.locator("#engineHint a")
            box = link.bounding_box()
            self.assertGreaterEqual(min(box["width"], box["height"]), 44)
            link.click(trial=True)

            # JS 被禁用时 console.html 的兜底入口同样是 44 实体盒
            plain = self.browser.new_context(
                viewport={"width": 1440, "height": 900}, java_script_enabled=False
            )
            plain_page = plain.new_page()
            plain_page.goto(self.base_url + "/console.html", wait_until="domcontentloaded")
            rects = plain_page.evaluate(REAL_RECTS_PROBE, ".entry li a")
            self.assertTrue(rects)
            for item in rects:
                self.assertGreaterEqual(item["h"], 44, item)
                self.assertGreaterEqual(min(item["w"], item["h"]), 24, item)
            plain.close()
        finally:
            context.close()

    def test_436_preflight_checklist_labels_are_44(self):
        context = self.browser.new_context(viewport={"width": 390, "height": 844})
        page = context.new_page()
        try:
            page.goto(self.base_url + "/event/preflight.html", wait_until="domcontentloaded")
            page.wait_for_timeout(400)
            rects = page.evaluate(
                "() => [...document.querySelectorAll('.pf-check label.tap-compact')]"
                ".map(e => { const r = e.getBoundingClientRect(); return {w:r.width, h:r.height}; })"
            )
            self.assertTrue(rects)
            for item in rects:
                self.assertGreaterEqual(min(item["w"], item["h"]), 44, item)
        finally:
            context.close()
if __name__ == "__main__":
    unittest.main()
