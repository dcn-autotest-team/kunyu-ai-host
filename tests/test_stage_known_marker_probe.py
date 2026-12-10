"""Isolated functional check: discriminate known rehearsal content from a healthy transport.
Not venue evidence. A black slide / static logo / audience's camera is deliberately not graded.
Only artificial test frames are sampled; no production change, downloads or screenshots.
"""
import unittest
try:
    from . import test_stage_presentation_surface as fixture
except ImportError:
    import test_stage_presentation_surface as fixture

class KnownMarker(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.Surface.setUpClass()
        cls.addClassCleanup(fixture.Surface.doClassCleanups)

    def setUp(self):
        self.surface = fixture.Surface('test_no_first_callback_is_not_a_frozen_frame')
        self.surface.setUp()
        self.addCleanup(self.surface.doCleanups)
        self.surface.video()

    def test_changing_expected_markers_reject_black_and_stale_video(self):
        rows = self.surface.page.evaluate("""async () => {
          const c=fixtureCanvas, ctx=c.getContext('2d'), v=document.querySelector('#video');
          const probe=document.createElement('canvas'); probe.width=32; probe.height=18;
          const pixels=probe.getContext('2d',{willReadFrequently:true});
          const track=v.srcObject.getVideoTracks()[0];clearInterval(paintTimer);
          // Exact producer schedule for this test ONLY (normal content is ungraded).
          const cases=[['red','red'],['green','green'],['red','black'],['red','green']];
          const rgb={red:[230,38,45],green:[35,190,66],black:[0,0,0]};
          let rows=[];
          for (const [expected,actual] of cases) {
            const draw=()=>{ctx.fillStyle='rgb('+rgb[actual].join(',')+')';ctx.fillRect(0,0,c.width,c.height);track.requestFrame?.();};
            draw(); const timer=setInterval(draw,32);
            try{
              // Let the compositor advance to the new marker, then inspect received pixels,
              // not the source canvas. Never rely on width or presented=true as the oracle.
              let start, end;
              for(let i=0;i<4;i++){
                const n=await Promise.race([new Promise(ok=>v.requestVideoFrameCallback((_,m)=>ok(m.presentedFrames))),
                                            new Promise((_,bad)=>setTimeout(()=>bad(Error('no receiver frame')),2500))]);
                if(i===0) start=n;end=n;
              }
              pixels.drawImage(v,0,0,probe.width,probe.height);
              const sample=Array.from(pixels.getImageData(16,9,1,1).data).slice(0,3);
              const match=rgb[expected].every((value,i)=>Math.abs(value-sample[i])<=18);
              rows.push({match,advanced:end>start,reported:ShowAgent.status().video.presented,actual,sample});
            } finally{clearInterval(timer);}
          }
          return rows;
        }""")
        self.assertEqual([r['match'] for r in rows],[True,True,False,False],rows)
        self.assertTrue(all(r['advanced'] and r['reported'] for r in rows), rows)

