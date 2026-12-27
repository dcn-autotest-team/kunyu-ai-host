"""Voices are synthetic; verify the private call's controls using Chromium's own hit testing.
Run: CHROMIUM_EXECUTABLE=/path/to/chromium python tests/verify_home_voice_wings.py
"""
import unittest

try:
    from . import verify_home_voice_bargein as barge
except ImportError:  # direct execution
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

    async def test_audio_playback_not_microphone_drives_the_silver_halo(self):
        surface=self.dialog.locator('canvas[data-tai]')
        await surface.wait_for()
        still=await surface.evaluate('c=>c.toDataURL()')
        await self.page.evaluate('say(1,.10,.32)')
        await self.page.evaluate('new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))')
        self.assertEqual(await surface.evaluate('c=>c.toDataURL()'),still)
        await self.call.question()
        await self.call.phase('reply')
        # Deliver silence at the mic worklet while the fixture's real PCM
        # reaches the scheduled playback buffers. The local output alone is read.
        await self.page.evaluate('window.paintTick=setInterval(()=>quiet(),35)')
        try:
            await self.page.wait_for_function('idle=>document.querySelector(".hv-rig").toDataURL()!==idle',arg=still)
            await self.page.emulate_media(reduced_motion='reduce')
            await self.page.wait_for_function('idle=>document.querySelector(".hv-rig").toDataURL()===idle',arg=still)
        finally:
            await self.page.evaluate('clearInterval(paintTick)')
        self.assertEqual(await self.page.evaluate('tracks.length'),1)

    async def test_surface_draws_both_sides_and_releases_on_close(self):
        surface = self.page.locator('canvas.hv-rig[data-ready]')
        await surface.wait_for()
        self.assertEqual(await surface.get_attribute('data-layer'), 'assets')
        painted = await surface.evaluate("""el => {
          const w=el.width,h=el.height,p=el.getContext('2d').getImageData(0,0,w,h).data;
          let left=0,right=0,edge=0;
          for (let y=0;y<h;y++) for(let x=0;x<w;x++){
            if(Math.max(...p.subarray((w*y+x)*4,(w*y+x)*4+3))<90)continue;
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

    async def test_idle_and_missing_input_do_not_spin_the_canvas(self):
        canvas=self.dialog.locator('canvas[data-ready]')
        await canvas.wait_for()
        await canvas.evaluate("""c=>{
          const ctx=c.getContext('2d'), real=ctx.fillRect.bind(ctx);
          window.haloDraws=0;ctx.fillRect=(...a)=>{++haloDraws;real(...a)};
        }""")
        await self.page.wait_for_timeout(300)
        self.assertEqual(await self.page.evaluate('haloDraws'),0)
        await self.stop.click()
        await self.page.wait_for_function('document.querySelector(".hv-rig").width===1')
        n=await self.page.evaluate('haloDraws')
        await self.page.wait_for_timeout(300)
        self.assertEqual(await self.page.evaluate('haloDraws'),n)

    async def test_optional_visual_script_unavailable_does_not_break_call(self):
        await self.stop.click()
        await self.page.route('**/assets/js/home-voice-wings.js*', lambda r: r.abort())
        await self.page.reload()
        await self.page.locator('#homeVoiceStart').click()
        await self.call.phase('listen')
        self.assertFalse(await self.dialog.locator('canvas').is_visible())
        self.assertIn('a924-stage-poster.webp',await self.dialog.locator('.home-voice-wings').evaluate(
            'e=>getComputedStyle(e).backgroundImage'))
        await self.call.question()
        await self.call.phase('reply')
        await self.dialog.locator('[data-interrupt]').click()
        await self.call.phase('listen')
        self.assertTrue(await self.page.evaluate('!!framesOut[0].stopped'))

    async def test_reduced_motion_keeps_silver_at_rest(self):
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
