"""Full-desk live-ops polish (2026-12-24): PGM/PVW hierarchy, take reason, first screen."""
import time
import unittest

from tests import test_console_inline_agenda as fixture


@unittest.skipUnless(fixture.sync_playwright, "Playwright required")
class LiveopsUX(unittest.TestCase):
    setUpClass = classmethod(fixture.InlineAgenda.setUpClass.__func__)
    tearDownClass = classmethod(fixture.InlineAgenda.tearDownClass.__func__)
    stub = fixture.InlineAgenda.stub

    def setUp(self):
        fixture.InlineAgenda.setUp(self)
        self.page.set_viewport_size({"width": 1440, "height": 900})
        self.page.evaluate("document.documentElement.dataset.theme='light'")
        self.page.wait_for_timeout(300)

    def refresh(self, settle=250):
        self.page.evaluate("KunyuRehearsal.freshState()")
        self.page.wait_for_timeout(settle)

    def acquire(self):
        self.page.locator("#rbAcquire").click()
        self.wait_text("#rbLease", "已接管")
        self.page.wait_for_timeout(260)

    def wait_text(self, selector, needle, timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            text = self.page.locator(selector).first.inner_text()
            if needle in text:
                return text
            self.page.wait_for_timeout(80)
        self.fail(f"{selector} 未出现 {needle!r}，当前 {self.page.locator(selector).first.inner_text()!r}")

    def test_monitor_hierarchy_primary_controls_and_first_screen(self):
        page = self.page
        visuals = page.evaluate("""() => {
          const live = document.querySelector('.screens > section:has(.bar.live)');
          const pv = document.querySelector('.screens > section:has(.bar.pv)');
          const rgb = c => (c.match(/\\d+(\\.\\d+)?/g) || []).map(Number);
          const panic = document.querySelector('#panic');
          const pcs = getComputedStyle(panic);
          const picon = panic.querySelector('svg.panic-icon');
          const pic = document.querySelector('.screens .pic');
          const list = document.querySelector('.director-agenda [data-v=list]');
          return {
            onair: getComputedStyle(document.querySelector('#programMonitorName'), '::after').content,
            liveBorder: rgb(getComputedStyle(live).borderColor),
            pvBorder: rgb(getComputedStyle(pv).borderColor),
            panicIcon: picon ? picon.getBoundingClientRect().width : 0,
            panicBg: pcs.backgroundColor,
            picHeight: pic.getBoundingClientRect().height,
            rowHeight: document.querySelector('.director-agenda [data-v=list] button').getBoundingClientRect().height,
            listScroll: list.scrollHeight,
            listClient: list.clientHeight,
            sayBottom: document.querySelector('#say').getBoundingClientRect().bottom,
            viewport: innerHeight,
          };
        }""")
        self.assertEqual(visuals["onair"], '"ON AIR"')
        # PGM 红框 / PVW 绿框，且不是同一色。
        self.assertNotEqual(visuals["liveBorder"], visuals["pvBorder"])
        self.assertGreater(visuals["liveBorder"][0], visuals["liveBorder"][1])
        self.assertGreater(visuals["pvBorder"][1], visuals["pvBorder"][0])
        self.assertGreater(visuals["panicIcon"], 10)
        # 首屏：监看高度压缩、议程 12 项紧凑成 36px 行且完整可滚、
        # 「现场播报」在 1440×900 首屏内。
        self.assertLessEqual(visuals["picHeight"], 165)
        self.assertLessEqual(visuals["rowHeight"], 40)
        self.assertLessEqual(visuals["listScroll"], visuals["listClient"] + 1)
        self.assertLessEqual(visuals["sayBottom"], visuals["viewport"])

        self.acquire()
        interactive = page.evaluate("""() => {
          const b = document.querySelector('#say');
          const cs = getComputedStyle(b);
          return {disabled: b.disabled, bg: cs.backgroundColor, color: cs.color,
                  panicBg: getComputedStyle(document.querySelector('#panic')).backgroundColor};
        }""")
        self.assertFalse(interactive["disabled"])
        self.assertEqual(interactive["bg"], "rgb(215, 0, 27)")
        self.assertEqual(interactive["color"], "rgb(255, 255, 255)")
        self.assertNotEqual(interactive["panicBg"], "rgba(0, 0, 0, 0)")

    def test_take_reason_distinguishes_foreign_deck_from_identical(self):
        page = self.page
        self.acquire()
        self.state["program"] = {"scene": "avatar_live", "data": {}}
        self.state["preview"] = {"scene": "avatar_live", "data": {}}
        foreign = {"id": "deck-a", "title": "昇腾FAE工程师能力模型", "kind": "deck", "layout": "full",
                   "text": "昇腾FAE工程师能力模型", "page": 1, "pages": 5, "source": "slides",
                   "since": 1000, "rundown_id": "foreign-rundown-x", "cue_id": "cue-4"}
        self.state["graphic"] = {"preview": dict(foreign), "program": None}
        self.refresh()
        self.assertTrue(page.locator("#take").is_disabled())
        reason = page.locator("#takeReason").inner_text()
        self.assertEqual(reason, "待播文稿属于其他节目单，请重新送入待播")
        self.assertNotIn("待播与播出一致", reason)

        same = {k: v for k, v in foreign.items() if k not in ("rundown_id", "cue_id")}
        self.state["graphic"] = {"preview": dict(same), "program": dict(same)}
        self.refresh()
        self.assertTrue(page.locator("#take").is_disabled())
        self.assertEqual(page.locator("#takeReason").inner_text(), "待播与播出一致，无需再上屏")

    def test_countdown_tone_and_agenda_progress_bars(self):
        page = self.page
        def phase(remaining):
            return page.evaluate("""(remaining) => {
              KunyuDirectorPhase.observe({running: true, brain: {
                state: 'discussing', current: 0,
                agenda: [{title: '正式开场', minutes: 5}, {title: '领导致辞', minutes: 20}],
                item_started_at: 100, item_remaining_sec: remaining}});
              const el = document.querySelector('#directorPhaseClock [data-phase-time]');
              return {text: el.textContent, tone: el.dataset.tone || ''};
            }""", remaining)
        self.assertEqual(phase(30), {"text": "计划剩余 0:30", "tone": "warn"})
        self.assertEqual(phase(300), {"text": "计划剩余 5:00", "tone": ""})
        self.assertEqual(phase(0), {"text": "已到计划时间", "tone": "over"})
        self.assertEqual(phase(-10), {"text": "已超时 0:10", "tone": "over"})

        self.refresh()
        # 点选靠后的环节，让前四行都保持非选中态（选中行仍保留红色选择线）。
        self.page.locator(".director-agenda button[data-cue]").nth(5).click()
        self.page.wait_for_timeout(120)
        bars = page.evaluate("""() => [...document.querySelectorAll('.director-agenda [data-v=list] li')].slice(0,4)
          .map(li => ({tone: li.querySelector('.da-state')?.dataset.tone,
                       shadow: getComputedStyle(li.querySelector('button')).boxShadow}))""")
        self.assertEqual([b["tone"] for b in bars], ["done", "current", "next", "pending"])
        self.assertEqual(len({b["shadow"] for b in bars}), 4)

    def test_stage_hidden_badge_is_a_clickable_pill(self):
        page = self.page
        self.state["stage"] = dict(page="index.html", online=True, stale=False, last_seen_age_sec=0.25,
                                   applied_revision=1, viewport=dict(visible=False, width=1920, height=1080),
                                   output_local_muted=False)
        self.state["avatar"] = dict(conn="connected", desired="connected", stalled=False,
                                    video=dict(width=1920, height=1080, presented=True, last_frame_age_ms=60))
        self.refresh()
        self.wait_text("#stageHidden", "舞台页在后台")
        page.wait_for_timeout(150)
        style = page.evaluate("""() => {
          const el = document.querySelector('#stageHidden'), cs = getComputedStyle(el);
          return {display: cs.display, radius: cs.borderRadius, bg: cs.backgroundColor,
                  cursor: cs.cursor, title: el.title, tabIndex: el.tabIndex};
        }""")
        self.assertIn(style["display"], ("inline-flex", "flex"))
        self.assertEqual(style["radius"], "999px")
        self.assertNotEqual(style["bg"], "rgba(0, 0, 0, 0)")
        self.assertEqual(style["cursor"], "pointer")
        self.assertIn("切回大屏", style["title"])
        self.assertEqual(style["tabIndex"], 0)
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
