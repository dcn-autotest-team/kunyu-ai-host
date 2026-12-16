"""Director-only monitor: real local Chromium DOM, simulated show HTTP. No remote stage."""
import os
from pathlib import Path
import time
import unittest
from tests import test_console_inline_agenda as fixture


@unittest.skipUnless(fixture.sync_playwright, 'Playwright required')
class Monitor(unittest.TestCase):
    setUpClass = classmethod(fixture.InlineAgenda.setUpClass.__func__)
    tearDownClass = classmethod(fixture.InlineAgenda.tearDownClass.__func__)
    stub = fixture.InlineAgenda.stub

    def setUp(self):
        fixture.InlineAgenda.setUp(self)
        self.state.update(program=dict(scene='avatar_live',data={}),preview=dict(scene='avatar_live',data={}),
            stage=dict(page='index.html',online=True,stale=False,last_seen_age_sec=0.25,
                       applied_revision=1,viewport=dict(visible=True,width=1920,height=1080),output_local_muted=False),
            avatar=dict(conn='connected',desired='connected',stalled=False,
                        video=dict(width=1920,height=1080,presented=True,last_frame_age_ms=60)))
        self.hint=self.page.locator('#stageHidden')
        self.caption=self.page.locator('#program .prog-caption')
        self.stage=self.page.locator('#rbStageOpen')
        self.refresh()
        self.writes.clear()

    def refresh(self):
        self.page.evaluate("KunyuRehearsal.freshState()")

    def caption_on(self, text='下面进入业务重点分享。', age=0):
        self.state['captions']=dict(visible=True,mode='all',recent=[dict(speaker='鲲语',text=text,t=int(time.time()*1000)-age)])
        self.refresh()

    def shot(self,name):
        if os.getenv("MONITOR_SCREENSHOTS"):
            out=Path(os.environ["MONITOR_SCREENSHOTS"]);out.mkdir(exist_ok=True)
            self.page.locator('.screens').screenshot(path=out/(name+'.png'),animations='disabled')

    def check_layout(self):
        self.assertTrue(self.page.locator('.screens').evaluate("""screens=>[...screens.querySelectorAll('.bar,.monitor-actions,.output-strip,.pic,.monitor-source,.prog-caption')].every(el => el.scrollWidth<=el.clientWidth+1)"""))
        self.assertEqual(self.page.locator('[data-output]:visible').count(),4)
        self.assertFalse(self.errors)

    def test_clean_avatar_visuals_in_both_themes(self):
        for width in (320,390,601,1366):
            self.page.set_viewport_size(dict(width=width,height=900))
            for theme in ('light','dark'):
                with self.subTest(width=width,theme=theme):
                    self.page.evaluate('t=>document.documentElement.dataset.theme=t',theme)
                    self.caption_on()
                    self.shot(f'{width}-{theme}')
                    self.assertEqual(self.caption.inner_text(),'小泰：下面进入业务重点分享。')
                    self.assertEqual(self.page.locator('.pic.avatar > :is(b,span):visible').count(),0)
                    self.assertEqual(self.page.locator('.screens .bar .monitor-source:visible').all_inner_texts(),['T・AI · 小泰','T・AI · 小泰 · 预览'])
                    self.check_layout()
                    self.state['captions']['visible']=False
                    self.refresh()
                    self.assertFalse(self.caption.is_visible())
                    self.assertEqual(self.page.locator('.pic.avatar > :is(b,span):visible').count(),0)
        self.assertFalse(self.writes)

    def test_intentional_titles_are_separate_from_captions(self):
        for width in (320,390,768,1366):
            self.page.set_viewport_size(dict(width=width,height=900))
            for scene,data in [('lower_third',dict(name='张先生',title='业务负责人')),('lower_third',dict(name='年度战略发布',note='kunyu:title-card')),('qa_card',dict(question='本次经营战略聚焦在哪里？'))]:
                with self.subTest(width=width,data=data):
                    self.state['program']=dict(scene=scene,data=data)
                    self.caption_on('下面进入业务重点分享。请欢迎我们的业务负责人，介绍本年度的战略。')
                    self.shot(f'{width}-{data.get("name","qa")}')
                    self.assertTrue(self.page.locator('#program b').is_visible())
                    self.assertEqual(self.page.locator('#program b').inner_text(),data.get('name',data.get('question')))
                    if 'title' in data:
                        self.assertEqual(self.page.locator('#program span').inner_text(),data['title'])
                    self.assertTrue(self.caption.evaluate("""c=>{let rect=c.getBoundingClientRect(), parent=c.parentElement.getBoundingClientRect();return [...c.parentElement.querySelectorAll('span,b')].every(el=>el.getBoundingClientRect().bottom<=rect.top)&&rect.bottom<=parent.bottom+.5&&rect.height>0}"""))
                    self.check_layout()
        self.assertFalse(self.writes)

    def test_previous_meetings_caption_does_not_linger(self):
        self.caption_on(age=60000)
        self.assertFalse(self.caption.is_visible())
        self.caption_on(age=2800)
        self.assertTrue(self.caption.is_visible())
        self.caption.wait_for(state='hidden',timeout=1900)
        self.refresh()
        self.assertFalse(self.caption.is_visible())
        self.assertFalse(self.writes)

    def test_hidden_is_not_disconnected_and_no_duplicate_actions(self):
        self.page.set_viewport_size(dict(width=390,height=900))
        self.page.locator('#rbAcquire').click()
        self.page.locator('#rbRelease').wait_for(state='visible')
        self.writes.clear()
        self.assertFalse(self.hint.is_visible())
        self.state['stage']['viewport']['visible']=False
        self.state['avatar']['video']['presented']=False
        self.refresh()
        self.caption_on()
        self.shot('background')
        self.assertEqual(self.hint.inner_text(),'大屏待确认')
        self.assertTrue(self.stage.is_visible())
        self.assertEqual(self.stage.get_attribute('href'),'./index.html')
        self.assertFalse(self.page.locator('#rbReconnect').is_visible())
        self.assertFalse(self.page.locator('#rbConnect').is_visible())
        self.assertEqual(self.page.locator('[data-output="舞台声音"]').get_attribute('aria-pressed'),'true')
        self.state['stage']['output_local_muted']=True
        self.refresh()
        self.assertEqual(self.page.locator('[data-output="舞台声音"]').get_attribute('aria-pressed'),'false')
        self.state['stage']['viewport']['visible']=True
        self.state['avatar']['video']['presented']=True
        self.refresh()
        self.assertFalse(self.hint.is_visible())
        self.assertFalse(self.stage.is_visible())
        self.assertFalse(self.writes)
        self.assertFalse(self.errors)

    def test_no_credit_for_stale_mismatched_or_missing_proof(self):
        video=self.state['avatar']['video']
        stage=self.state['stage']
        self.assertFalse(self.hint.is_visible())
        for row,key,value in [(stage,'page','host.html'),(stage,'stale',True),(stage,'online',False),(stage,'last_seen_age_sec',9),
                              (video,'presented',False),(video,'last_frame_age_ms',None),(video,'last_frame_age_ms',7300),
                              (video,'height',0),(self.state['avatar'],'stalled',True),(stage,'applied_revision',0)]:
            with self.subTest(key=key,value=value):
                before=row[key]
                row[key]=value;self.refresh()
                try:
                    self.assertTrue(self.hint.is_visible(),key)
                finally:
                    row[key]=before;self.refresh()
                self.assertFalse(self.hint.is_visible())
        self.state['program']=dict(scene='holding',data=dict(title='会场待机'))
        video['presented']=False;self.refresh()
        self.assertFalse(self.hint.is_visible())
        self.assertFalse(self.writes)

    def test_local_demo_has_no_stage_prompts_or_remote_writes(self):
        self.state['stage'].update(stale=True,viewport=dict(visible=False))
        self.page.goto(self.origin+'/console-next.html',wait_until='domcontentloaded')
        self.assertFalse(self.page.evaluate('KunyuRehearsal.enabled'))
        self.assertFalse(self.page.locator('#rbConnect:visible,#rbReconnect:visible,#stageHidden:visible,#rbStageOpen:visible,#directorConsent[open]').count())
        self.assertTrue(self.page.locator('#meetingAgenda summary').is_visible())
        self.assertFalse(self.writes)
        self.assertFalse(self.errors)


if __name__ == '__main__': unittest.main()
