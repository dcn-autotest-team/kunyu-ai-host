"""Voices are synthetic; verify the private call's controls using Chromium's own hit testing.
Run: CHROMIUM_EXECUTABLE=/path/to/chromium python tests/verify_home_voice_wings.py
"""
import unittest

import verify_home_voice_bargein as barge


class WingInteraction(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.call = barge.VoiceCall()
        await self.call.asyncSetUp()
        self.addAsyncCleanup(self.call.asyncTearDown)
        self.page = self.call.page
        self.dialog = self.page.locator('#homeVoiceChat')
        self.stop = self.dialog.locator('[data-stop]')

    async def test_end_visible_on_rotation_and_small_screens(self):
        for w, h in ((320, 568), (390, 375), (480, 320), (568, 320), (390, 844), (1366, 768)):
            with self.subTest(viewport=(w, h)):
                await self.page.set_viewport_size({'width': w, 'height': h})
                box = await self.stop.bounding_box()
                self.assertLessEqual(box['y'] + box['height'], h)
                self.assertTrue(await self.dialog.evaluate(
                    'd => d.scrollWidth <= d.clientWidth && d.scrollHeight <= d.clientHeight'))

    async def test_wing_itself_interrupts_without_restarting_mic(self):
        before = await self.stop.bounding_box()
        await self.call.question()
        await self.call.phase('reply')
        self.assertEqual(await self.stop.bounding_box(), before)
        # Hit the centre of the graphical wings, NOT the labelled button underneath.
        wing = await self.dialog.locator('.home-voice-wings').bounding_box()
        await self.page.mouse.click(wing['x'] + wing['width']/2, wing['y'] + wing['height']/2)
        self.assertTrue(await self.page.evaluate('!!framesOut[0].stopped'))
        await self.call.phase('listen')
        self.assertEqual(await self.stop.bounding_box(), before)
        self.assertTrue(await self.page.evaluate(
            'tracks.length === 1 && tracks[0].readyState === "live"'))
        await self.stop.click()
        self.assertTrue(await self.page.evaluate('tracks[0].readyState === "ended"'))

    async def test_input_moves_crest_but_respects_reduced_motion(self):
        crest = self.dialog.locator('.hv-crest').first
        self.assertEqual(await crest.count(), 1)
        initial = await crest.evaluate('e => getComputedStyle(e).transform')
        await self.page.evaluate('say(1)')
        await self.page.wait_for_function(
            'start => getComputedStyle(document.querySelector(".hv-crest")).transform !== start', arg=initial)
        await self.page.emulate_media(reduced_motion='reduce')
        self.assertEqual(await crest.evaluate('e => getComputedStyle(e).transform'), 'none')
        self.assertEqual(await self.dialog.evaluate('d => d.getAnimations({subtree:true}).length'), 0)
        await self.page.evaluate('say(3);quiet()')
        await self.call.phase('reply')
        self.assertEqual(await self.dialog.evaluate('d => d.getAnimations({subtree:true}).length'), 0)
        self.assertTrue(await self.dialog.locator('[data-interrupt]').is_visible())

    async def test_surface_draws_both_sides_and_releases_on_close(self):
        surface = self.page.locator('canvas.hv-rig[data-ready]')
        await surface.wait_for()
        painted = await surface.evaluate("""el => {
          const w=el.width,h=el.height,p=el.getContext('2d').getImageData(0,0,w,h).data;
          let left=0,right=0,edge=0;
          for (let y=0;y<h;y++) for(let x=0;x<w;x++){
            if(p[(w*y+x)*4+3]<128)continue;
            if(x<w/2)left++;else right++;
            if(x===0||x===w-1||y===0||y===h-1)edge++;
          }
          return [left,right,edge];
        }""")
        self.assertGreater(min(painted[:2]), 1000)
        self.assertEqual(painted[2], 0)
        await self.stop.click()
        await self.page.wait_for_function(
            '() => document.querySelector(".hv-rig").width === 1')
        self.assertFalse(await surface.count())

    async def test_steady_frame_clock_through_phase_changes_and_stop_when_idle(self):
        await self.stop.click()
        await self.page.wait_for_function('() => document.querySelector(".hv-rig").width === 1')
        # Replay a 60 Hz presentation clock. Count actual meshes, not just rAF callbacks;
        # also catch the previous one-frame jump when the meter changes 0 -> 1.
        data = await self.dialog.evaluate("""async d => {
          const ctx=d.querySelector('canvas').getContext('2d');
          const raf=window.requestAnimationFrame, cancel=window.cancelAnimationFrame;
          const clear=ctx.clearRect, line=ctx.lineTo, ticks=new Map(), tips=[];
          let next=0;
          try {
            window.requestAnimationFrame=fn=>{ticks.set(++next,fn);return next};
            window.cancelAnimationFrame=id=>ticks.delete(id);
            ctx.clearRect=function(...args){tips.push(Infinity);return clear.apply(this,args)};
            ctx.lineTo=function(x,y){tips[tips.length-1]=Math.min(tips[tips.length-1],y);
                                     return line.call(this,x,y)};
            d.dataset.callPhase='listen';
            d.showModal();
            const start=performance.now();
            for(let n=0;n<225;n++){
              if(n===20)d.dataset.callPhase='think';
              if(n===42 || n===61)d.dataset.callPhase='reply';
              if(n===60)d.dataset.callPhase='prepare';
              if(n===50)d.style.setProperty('--voice-level','1');
              if(n===75){
                d.dataset.callPhase='listen';
                d.style.setProperty('--voice-level','0');
              }
              await Promise.resolve();
              const run=[...ticks.values()];ticks.clear();
              run.forEach(fn=>fn(start+n*1000/60));
            }
            return {tips,pending:ticks.size};
          } finally {
            d.close();
            ctx.clearRect=clear;ctx.lineTo=line;
            window.requestAnimationFrame=raf;
            window.cancelAnimationFrame=cancel;
          }
        }""")
        self.assertGreaterEqual(len(data['tips']), 120)
        self.assertLess(len(data['tips']), 190)
        self.assertEqual(data['pending'], 0)
        self.assertLess(max(abs(a-b) for a, b in zip(data['tips'], data['tips'][1:])), 3.5)

    async def test_optional_visual_script_unavailable_does_not_break_call(self):
        await self.stop.click()
        await self.page.route('**/assets/js/home-voice-wings.js*', lambda r: r.abort())
        await self.page.reload()
        await self.page.locator('#homeVoiceStart').click()
        await self.call.phase('listen')
        self.assertTrue(await self.dialog.locator('.hv-still').is_visible())
        await self.call.question()
        await self.call.phase('reply')
        await self.dialog.locator('[data-interrupt]').click()
        await self.call.phase('listen')
        self.assertTrue(await self.page.evaluate('!!framesOut[0].stopped'))

    async def test_reduced_motion_keeps_the_mesh_still_on_new_levels(self):
        await self.page.emulate_media(reduced_motion='reduce')
        canvas = self.page.locator('.hv-rig[data-ready]')
        await canvas.wait_for()
        await self.page.evaluate('new Promise(r => requestAnimationFrame(()=>requestAnimationFrame(r)))')
        initial = await canvas.evaluate("e => e.toDataURL()")
        await self.call.question()
        await self.call.phase('reply')
        await self.page.evaluate('say(1,.17)')
        await self.page.evaluate('new Promise(r => requestAnimationFrame(()=>requestAnimationFrame(r)))')
        self.assertTrue(await canvas.evaluate("(e,original)=>e.toDataURL()===original", initial))


if __name__ == '__main__':
    unittest.main()
