"""In-flight voice reminders: page turns are not speaker/meeting changes."""
import io
import sys
import threading
import unittest
import uuid
import wave
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from server.show_state import ShowCommandError, ShowState
from server.stage_audio import StageAudio


def clip():
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as writer:
        writer.setparams((1, 2, 16000, 0, 'NONE', 'none'))
        writer.writeframes(b'\x03\x01' * 800)
    return buf.getvalue(), '还剩两分钟。'


class ReminderPagingTest(unittest.IsolatedAsyncioTestCase):
    """Use the real state machine + reminder pipeline; replace only TTS and WS."""

    async def asyncSetUp(self):
        self.brain = SimpleNamespace(
            state='discussing', current=0, item_started_at=10.0,
            agenda=[{'id': 'speaker-A', 'speaker': '甲', 'title': '报告'},
                    {'id': 'speaker-B', 'speaker': '乙', 'title': '报告'}],
            _standby=False, _lock=threading.RLock(), run_id='annual:1',
            minutes_engine=SimpleNamespace(store=SimpleNamespace(
                db_path=':memory:', meeting_key='annual:1')))
        runner = SimpleNamespace(brain=self.brain, started_at=10.0)
        mod = SimpleNamespace(runner=runner, LIVE_STATES=('discussing', 'closing'))
        host = patch.dict(sys.modules, {'host.runner': mod})
        host.start()
        self.addCleanup(host.stop)
        # Same tick for all commands: wall-clock timestamps are not a TAKE fence.
        self.state = ShowState('', '', clock=lambda: 1800000000000)
        self.state.set_stage_online(True, page='index.html')
        self.ws = SimpleNamespace(closed=False, send_json=AsyncMock())
        self.plays = []

        async def send(action, args, revision, **kwargs):
            if action in ('stage_audio_play', 'stage_audio_commit'):
                self.plays.append((args.get('text'), revision))
            return {'acked': True, 'delivered': True, 'error': None,
                    'result': {'ready': True, 'started': True, 'stopped': True}}

        self.bridge = SimpleNamespace(
            state=self.state, stage_ws=self.ws, online=lambda: True,
            push_state=AsyncMock(return_value=True), send_command=send,
            push_confirmed_output=AsyncMock(return_value={
                'delivered': True, 'acked': True, 'error': None}))
        self.lane = self.bridge.stage_audio = StageAudio(self.bridge)
        self.lane.rotate(online=True)
        self.addAsyncCleanup(self.lane.cleanup, None)
        self.lease = (await self.command('lease_acquire'))['lease_id']
        await self.take('a', 'speaker-A')
        self.rev = self.state.snapshot()['revision']

    async def command(self, action, **args):
        return await self.state.execute({
            'action': action, 'actor': 'director', 'command_id': uuid.uuid4().hex,
            'lease_id': getattr(self, 'lease', ''),
            'expected_revision': self.state.snapshot()['revision'], 'args': args,
        }, deliver=self.bridge)

    async def take(self, first, cue):
        await self.command('graphic_preview', id=first * 32, kind='deck',
                           layout='full', title='报告', text='报告', page=3, pages=29,
                           source='slides', rundown_id='annual', cue_id=cue)
        await self.command('graphic_take')

    async def flip(self, page):
        await self.command('graphic_page', target='program', page=page)

    async def rejected(self, produce):
        with self.assertRaises(ShowCommandError):
            await self.lane.play(self.lease, self.rev, produce)
        self.assertEqual(self.plays, [])
        self.assertIsNone(self.lane.clip)

    async def test_same_speaker_turns_pages_during_synthesis(self):
        async def produce():
            await self.command('lease_renew')
            for page in (4, 5, 4):
                await self.flip(page)
            return clip()

        result = await self.lane.play(self.lease, self.rev, produce)
        current = self.state.snapshot()
        self.assertTrue(result['started'])
        self.assertEqual(current['graphic']['program']['page'], 4)
        self.assertEqual(self.plays, [('还剩两分钟。', current['revision'])])

    async def test_same_file_same_title_different_speaker(self):
        async def produce():
            await self.take('a', 'speaker-B')
            await self.flip(4)
            return clip()

        await self.rejected(produce)

    async def test_switch_away_then_back_is_not_just_a_turn(self):
        before = self.state.snapshot()['graphic']['program']

        async def produce():
            await self.take('b', 'speaker-B')
            await self.command('deck_back')
            self.assertEqual(before, self.state.snapshot()['graphic']['program'])
            await self.flip(4)
            return clip()

        await self.rejected(produce)

    async def test_host_advanced_independently_of_the_slide(self):
        async def produce():
            self.brain.current = 1
            self.brain.item_started_at = 20.0
            await self.flip(4)
            return clip()

        await self.rejected(produce)

    async def test_host_advanced_while_sending_lease_state(self):
        async def during_sync(_message):
            self.brain.current = 1
            self.brain.item_started_at = 20.0

        self.ws.send_json.side_effect = during_sync
        await self.rejected(AsyncMock(return_value=clip()))

    async def test_different_deck_while_sending_lease_state(self):
        async def during_sync(_message):
            await self.take('b', 'speaker-B')

        self.ws.send_json.side_effect = during_sync
        await self.rejected(AsyncMock(return_value=clip()))

    async def test_stale_admission_still_fails_even_after_just_one_page_turn(self):
        await self.flip(4)
        produce = AsyncMock(return_value=clip())
        await self.rejected(produce)
        produce.assert_not_awaited()

    async def test_panic_recovery_never_revives_old_reminder(self):
        async def produce():
            await self.flip(4)
            await self.command('panic')
            await self.command('recover')
            return clip()

        await self.rejected(produce)

    async def test_host_speaker_changed_without_another_cue_or_title(self):
        async def produce():
            # Editing an active agenda can replace the speaker in place.
            self.brain.agenda = [dict(self.brain.agenda[0], speaker='乙')]
            return clip()

        await self.rejected(produce)

    async def test_unbound_deck_cannot_prove_this_is_the_same_cue(self):
        await self.command('graphic_preview', id='c' * 32, kind='deck',
                           layout='full', title='报告', text='报告', page=3, pages=29)
        await self.command('graphic_take')
        self.rev = self.state.snapshot()['revision']

        async def produce():
            await self.flip(4)
            return clip()

        await self.rejected(produce)

    async def test_stopped_reminder_not_revived_by_further_page_changes(self):
        async def produce():
            await self.flip(4)
            await self.lane.stop(self.lease, self.state.snapshot()['revision'])
            await self.flip(5)
            return clip()

        await self.rejected(produce)

    async def test_lease_replacement_is_not_a_page_change(self):
        async def produce():
            await self.flip(4)
            await self.command('lease_takeover', expected_lease_id=self.lease)
            return clip()

        await self.rejected(produce)

    async def test_ready_is_not_start_and_cannot_cross_a_speaker_change(self):
        commands = []

        async def send(action, args, revision, **kwargs):
            commands.append(action)
            if action == 'stage_audio_prepare':
                self.brain.agenda[0]['speaker'] = '乙'
            return {'acked': True, 'result': {'ready': True, 'started': True}}

        self.bridge.send_command = send
        await self.rejected(AsyncMock(return_value=clip()))
        self.assertIn('stage_audio_prepare', commands)
        self.assertNotIn('stage_audio_commit', commands)

    async def test_missing_ready_fails_closed_even_if_old_stage_says_started(self):
        commands = []

        async def send(action, args, revision, **kwargs):
            commands.append(action)
            return {'acked': True, 'result': {'started': True}}

        self.bridge.send_command = send
        await self.rejected(AsyncMock(return_value=clip()))
        self.assertIn('stage_audio_prepare', commands)
        self.assertNotIn('stage_audio_commit', commands)

    async def test_busy_host_lock_does_not_guess_a_safe_page_turn(self):
        self.brain._lock = threading.Lock()

        async def produce():
            await self.flip(4)
            self.brain._lock.acquire()
            self.addCleanup(self.brain._lock.release)
            return clip()

        await self.rejected(produce)

    async def test_meeting_replacement_even_after_valid_renewal(self):
        self.state.update_meeting({'instance_id': 'old', 'running': True})
        async def produce():
            await self.command('lease_renew')
            await self.flip(4)
            self.state.update_meeting({'instance_id': 'new', 'running': True})
            return clip()

        await self.rejected(produce)
