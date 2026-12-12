"""Isolated command contract. No renderer, licence, live channel or DB migration."""
import tempfile
import unittest
from pathlib import Path
from server.show_state import ShowState, ShowCommandError


class Delivery:
    def __init__(self, result=None):
        self.events, self.result = [], result
    def online(self):
        return True
    async def push_state(self, state):
        self.events.append(('state', state['revision']))
        return True
    async def send_command(self, action, args, revision):
        self.events.append((action, revision))
        return dict(stage_online=True, delivered=True, acked=True, result=self.result)


class Presenter(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = str(Path(self.temp.name) / 'show.json')
        self.state = ShowState(state_path=self.path, audit_path='')
        self.seq, self.lease = 0, ''
        self.lease = (await self.cmd('lease_acquire', {}))['lease_id']
    async def cmd(self, action, args, delivery=None, **opts):
        self.seq += 1
        msg = dict(command_id='c'+str(self.seq), action=action, actor='director', args=args,
                   lease_id=self.lease, expected_revision=self.state.snapshot()['revision'])
        msg.update(opts)
        return await self.state.execute(msg, deliver=delivery)
    async def send(self, name='a924-glide-b', **opts):
        return await self.cmd('presenter_set', dict(presenter=name, confirm=True), Delivery(dict(presenter=name,applied=True)),**opts)
    async def test_select_restore_preserves_show_and_media(self):
        before=self.state.snapshot()
        selected=await self.send()
        self.assertFalse(selected['degraded'])
        self.assertEqual(selected['state']['display']['presenter'],'a924-glide-b')
        reloaded=ShowState(state_path=self.path,audit_path='').snapshot()
        self.assertNotIn('presenter',reloaded['display'])  # restart has no confirmed meeting identity
        self.assertIsNone(reloaded['lease'])
        for key in ('program','audio','avatar','captions','graphic'): self.assertEqual(selected['state'][key],before[key])
        back=await self.send('native')
        self.assertFalse(back['degraded'])
        self.assertEqual(back['state']['display'], before['display'])
    async def test_protects_stage_and_never_silently_confirms(self):
        for args,opts in [
            (dict(presenter='http://evil.invalid',confirm=True),{}), (dict(presenter='native'),{}),
            (dict(presenter='native',confirm=True),dict(lease_id='wrong')),
            (dict(presenter='native',confirm=True),dict(expected_revision=152))]:
            with self.assertRaises(ShowCommandError):
                await self.cmd('presenter_set',args,Delivery(),**opts)
        with self.assertRaises(ShowCommandError):
            await self.cmd('presenter_set',dict(presenter='a924-glide-b',confirm=True))
        for value in (None, dict(applied=True,presenter='native'), dict(applied=False,presenter='a924-glide-b')):
            r=await self.cmd('presenter_set',dict(presenter='a924-glide-b',confirm=True),Delivery(value))
            self.assertTrue(r['degraded'])
            self.assertFalse(r['ack']['acked'])
        await self.cmd('panic',{})
        with self.assertRaises(ShowCommandError):await self.send()
    async def test_post_ack_supersession(self):
        d=Delivery(dict(presenter='a924-glide-b',applied=True))
        initial=d.send_command
        async def send_and_panic(*args):
            await self.cmd('panic',{})
            return await initial(*args)
        d.send_command=send_and_panic
        r=await self.cmd('presenter_set',dict(presenter='a924-glide-b',confirm=True),d)
        self.assertTrue(r['degraded'])
        self.assertEqual(self.state.snapshot()['program']['scene'],'holding')
