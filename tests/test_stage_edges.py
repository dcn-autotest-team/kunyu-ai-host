"""Offline regressions for the actual stage handlers. No NPU, media device or session."""
import ast
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


class StageEdgeControls(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node required for browser handler replay')
    def test_stage_controls(self):
        subprocess.run(['node', '--test', str(ROOT/'tests/stage_edge_replay.cjs')], check=True)


def method(path, class_name, method_name, params):
    # Run the production method rather than duplicating it. Isolate heavy optional
    # codecs and model imports: this test exercises admission/order, not encoding.
    tree = ast.parse((ROOT/path).read_text(encoding='utf-8'))
    cls = next(c for c in tree.body if isinstance(c, ast.ClassDef) and c.name == class_name)
    fn = next(f for f in cls.body if isinstance(f, ast.FunctionDef) and f.name == method_name)
    cls.body, cls.bases, cls.decorator_list = [fn], [], []
    exec(compile(ast.Module(body=[cls], type_ignores=[]), path, 'exec'), params)
    return getattr(params[class_name], method_name)


class StageVideoBackpressure(unittest.TestCase):
    def setUp(self):
        self.now = 24.0
        self.trace, self.recorded = [], []
        self.clock = SimpleNamespace(video_started=False, retire_at=float('inf'), shift=0)
        self.generation = 1
        self.q = queue.Queue(100)
        track = SimpleNamespace(readyState='live', _queue=self.q, _queue_generation=1, _queue_lock=threading.Lock())
        enqueue = method('server/webrtc.py','PlayerStreamTrack','enqueue',{'queue':queue})
        self.track = track
        track.enqueue = lambda frame: enqueue(track,frame)
        human = SimpleNamespace(_HumanPlayer__video=track)
        push = method('server/webrtc.py','HumanPlayer','push_video',{})
        human.push_video = lambda frame: push(human,frame)
        self.out = SimpleNamespace(_player=human)
        transport = method('streamout/webrtc.py','WebRTCOutput','push_video_frame',{
            'frame_source': SimpleNamespace(SOURCE=SimpleNamespace(observe=lambda frame: None))})
        self.out.push_video_frame = lambda frame: transport(self.out,frame)
        env = dict(time=SimpleNamespace(perf_counter=lambda:self.now), queue=queue,
                   trace=SimpleNamespace(event=lambda s,**kw:self.trace.append(s)),
                   AF_QUEUE_TARGET=2, AF_SLICE_WAIT=.005, VIDEO_STEP_SEC=1/30, VIDEO_QUEUE_LEAD=2/30)
        self.send = method('avatars/remote_m150_avatar.py','RemoteMuseAvatar','_af_push_due_video',env)
        self.avatar = SimpleNamespace(output=self.out, _af_pending_video=None, _af_trace_id='t',
            _af_turn_id='a',_af_video_marked=False,_af_video_started=False,_af_anchor_shift=0,
            _af_track_video_depth=self.q.qsize,_af_next_push_at=0,_current=lambda g:g==self.generation,
            _playback_lock=threading.Lock(),_video_queue=queue.Queue(),record_video_data=self.recorded.append)
        av = SimpleNamespace(VideoFrame=SimpleNamespace(from_ndarray=lambda frame,format:frame))
        mockav = patch.dict(sys.modules, {'av':av})
        mockav.start()
        self.addCleanup(mockav.stop)
        self.avatar._video_queue.put(('lip',1,self.now,self.clock))

    def tick(self):
        def wait(seconds):
            self.assertFalse(self.avatar._playback_lock.locked())
        self.send(self.avatar, SimpleNamespace(wait=wait))

    def fill(self):
        for _ in range(100):
            self.assertTrue(self.track.enqueue('old'))

    def test_queue_full_then_room(self):
        self.fill(); self.tick()
        self.assertFalse(self.clock.video_started)
        self.assertEqual(self.recorded, [])
        self.assertEqual(self.trace, [])
        self.q.get_nowait(); self.now += .010; self.tick()
        self.assertEqual(list(self.q.queue)[-1][0], 'lip')
        self.assertTrue(self.clock.video_started)
        self.assertEqual(self.recorded, ['lip'])
        self.assertEqual(self.trace, ['render_first_video'])

    def test_refused_then_segment_retired(self):
        self.fill(); self.tick()
        self.clock.retire_at = self.now
        self.q.get_nowait(); self.tick()
        self.assertFalse(self.clock.video_started)
        self.assertEqual(self.recorded, [])

    def test_refused_then_interrupted(self):
        self.fill(); self.tick(); self.generation += 1
        self.q.get_nowait(); self.tick()
        self.assertFalse(self.clock.video_started)
        self.assertEqual(self.trace, [])

    def test_no_player_is_not_admission(self):
        self.out._player=None; self.tick()
        self.assertFalse(self.clock.video_started)
        self.assertEqual(self.trace, [])

    def test_refused_item_past_next_picture_is_not_replayed(self):
        self.fill(); self.tick(); self.q.get_nowait()
        self.now += .05; self.tick()
        self.assertEqual(self.q.qsize(),99)
        self.assertEqual(self.recorded, [])

    def test_retry_deadline_expires_waiting_for_playback_lock(self):
        self.fill(); self.tick(); self.q.get_nowait()
        self.now += .010
        class DelayedLock:
            def __enter__(lock): self.now += .055
            def __exit__(lock, *_): pass
        self.avatar._playback_lock = DelayedLock()
        self.tick()
        self.assertEqual(self.q.qsize(), 99)
        self.assertEqual(self.trace, [])
        self.assertEqual(self.recorded, [])

    def test_uncongested_and_legacy_sink(self):
        self.tick()
        self.assertTrue(self.clock.video_started)
        self.assertEqual(self.trace,['render_first_video'])
        self.out.push_video_frame=lambda frame:None
        self.avatar._video_queue.put(('legacy',1,self.now,self.clock))
        self.tick()
        self.assertEqual(self.recorded,['lip','legacy'])
        self.assertEqual(self.trace,['render_first_video'])
