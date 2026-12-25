"""Browser checks for the simple director at the real /kunyu/ entry.

Run: python -m unittest tests.test_director_guide
Repeat with KUNYU_DIRECTOR_BROWSER=firefox. Chromium mobile emulation and Firefox
narrow/touch viewports aren't hardware or venue tests. All requests are intercepted:
real page and path rewriting, synthetic ShowState, host, lease and stage receipts.
"""
import asyncio
import json
import mimetypes
import os
import re
import time
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import async_playwright, expect

from deploy.relay.kunyu_path_proxy import rewrite_text

WEB = Path(__file__).resolve().parents[1] / 'web'
ORIGIN = 'https://novice.test'
BASE = ORIGIN + '/kunyu'
DEFAULT_ENTRY = BASE + '/console-next.html?rehearsal=1&remote=1'
# Existing one-window/same-device regressions explicitly select that supported mode.
ENTRY = DEFAULT_ENTRY + '&output=local'
VIEWS = [(320, 640), (390, 844), (1366, 768)]
RUN, MEETING, LEASE = 'qa-program', 'qa-meeting', 'qa-lease'
ACTOR, CONTROL = 'qa-director', 'qa-control'
PLAN = {'schema': 'kunyu-kickoff-plan/1', 'cues': [
    dict(id=key, title=title, kind=kind, minutes=minutes, owner='', content=title + '串词',
         backup='', topic='', question='', backupQuestion='')
    for key, title, kind, minutes in [
        ('opening', '开场致辞', 'fixed', 5), ('reserve', '机动', 'buffer', 0),
        ('review', '季度回顾', 'human', 15), ('closing', '总结与闭幕', 'fixed', 5)]
]}
ACTIVE = [cue for cue in PLAN['cues'] if cue['minutes'] > 0]
ADVANCE = 'api/show/rundown/advance'
END = 'api/host/end-with-stage'
START = 'api/show/rundown/start'
BLOCK_MEDIA = """(() => {
  const block = key => function() { console.error('Forbidden: '+key); throw Error(key); };
  for(const k of ['getUserMedia','getDisplayMedia'])
    if(navigator.mediaDevices) navigator.mediaDevices[k] = block(k);
  for(const k of ['WebSocket','RTCPeerConnection','EventSource']) window[k] = block(k);
  navigator.sendBeacon = block('sendBeacon');
  if(window === top && navigator.serviceWorker) navigator.serviceWorker.register = block('serviceWorker');
})()"""


class Show:
    def __init__(self, owner='other', *, live=False, saved=False, fault=None, custom=None, rollback=False,
                 acquire_fault=None, render=None, takeover_fault=None, rotate_takeover_lease=False,
                 return_enabled=False, voice_reason=''):
        self.owner, self.live, self.saved, self.fault = owner, live, saved, fault
        self.render = render
        self.rollback = rollback
        self.acquire_fault = acquire_fault
        self.acquire_attempts = []
        self.takeover_fault = takeover_fault
        self.takeover_attempts = []
        self.rotate_takeover_lease = rotate_takeover_lease
        self.return_enabled = return_enabled
        self.lease_id, self.lease_seq = LEASE, 0
        self.done, self.index, self.rev, self.actor = False, 0, 17, ACTOR
        self.stage_online = self.output_muted = False
        self.errors, self.writes = [], []
        self.waiting, self.release = asyncio.Event(), asyncio.Event()
        self.opening, self.allow_opening = asyncio.Event(), asyncio.Event()
        self.attempt_reads, self.disconnected, self.changed = 0, False, False
        self.speaking=False
        self.tts_error=''
        self.speech=None
        self.recover_on_speak=False
        self.host_interrupts=[]
        self.host_speaks=[]
        self.warm_count=0
        self.warmed_lines = []
        self.voice_reason=voice_reason
        self.custom=custom
        self.plan_version=2
        self.plan_saves=[]
        self.plan_saved=asyncio.Event()
        self.host_timing={}
        self.metrics=None
        self.metrics_calls=[]

    def state(self):
        active = self.live and not self.done
        lease = None
        if self.owner:
            lease = dict(id=self.lease_id, actor=self.actor if self.owner == 'me' else 'other',
                         control_run=CONTROL, expires_at=int(time.time() * 1000) + 290000)
        running = dict(rundown_id=RUN, cue_id=ACTIVE[self.index]['id']) if active else {}
        scene = dict(scene='avatar_live', data=running)
        if self.rollback:
            scene['prev'] = [dict(scene='lower_third', data={'name': '上一画面'})]
        preview = dict(scene='lower_third', data={'name': '待播嘉宾'}) if self.fault == 'pending' else scene
        online = (active or self.fault in ('pending', 'healthy','start','start-timeout')) and not self.disconnected
        state = dict(
            revision=self.rev, lease=lease, program=scene, preview=preview,
            graphic=dict(program=None, preview=None), display=dict(presenter='a924-glide-b'),
            captions=dict(visible=True, mode='all'), audio=dict(muted=False),
            stage=dict(online=online or self.stage_online, page='index', stale=False, last_seen_age_sec=0,
                       output_local_muted=self.output_muted,
                       viewport=dict(visible=True, width=1920, height=1080), applied_revision=self.rev),
            meeting=dict(running=active, state='discussing' if active else 'closed' if self.done else 'idle',
                         instance_id='qa-instance', meeting_key=MEETING if self.live else '',
                         title='季度经营复盘' if self.done else None,
                         started_at=1700000000000 if self.done else None,
                         ended_at=1700002520000 if self.done else None),
            avatar=dict(desired='connected' if online else 'disconnected', conn='connected' if online else 'idle',
                        sessionid='qa-stage' if online else None,
                        video=dict(presented=online, width=1280, height=720, last_frame_age_ms=100)))
        if self.render is not None:
            state['render'] = dict(self.render)
        if self.speech is not None:
            state['speech'] = dict(self.speech)
        return state

    async def serve(self, route):
        request = route.request
        url = urlsplit(request.url)
        if (url.scheme, url.netloc) != ('https', 'novice.test') or not url.path.startswith('/kunyu/'):
            self.errors.append(('outside prefix', request.url))
            return await route.abort()
        key = url.path[len('/kunyu/'):]

        async def reply(data, status=200):
            headers = {'X-Kunyu-Server-Time-Ms': str(int(time.time() * 1000))}
            if self.return_enabled:
                headers['X-Kunyu-Return-Enabled'] = '1'
            await route.fulfill(status=status, json={'code': 0 if status == 200 else status, 'data': data},
                                headers=headers)

        if key == 'api/admin/metrics':
            self.metrics_calls.append(url.query or '')
            return await reply(self.metrics or dict(
                server=dict(hostname='kuntai', cpu=dict(percent=24), memory=dict(percent=58),
                            disk=dict(percent=93), npu=dict(cards=[])),
                links=[], meeting=dict(host=dict(last_text=''))))
        # Track speculative cache requests separately from meeting commands.
        if key == 'api/show/fixed-cache/line' and request.method == 'POST':
            self.warmed_lines.append(request.post_data_json)
            return await reply(dict(status='built'))
        if key == 'api/show/fixed-cache' and request.method == 'GET':
            return await reply(dict(state='ready'))
        if key == 'api/show/prewarm-agenda' and request.method == 'POST':
            self.warm_count += 1
            return await reply(dict(state='ready'))
        if key == 'api/show/rehearsal-plan' and request.method == 'PUT':
            body = request.post_data_json or {}
            self.writes.append(('PUT', key, ''))
            self.plan_saves.append(body)
            self.plan_version += 1
            if isinstance(body.get('plan'), dict): self.custom = body['plan']
            self.plan_saved.set()
            return await route.fulfill(json=dict(version=self.plan_version, updated_at='2026-12-22T00:00:00Z'))
        if request.method != 'GET':
            body = request.post_data_json or {}
            action = body.get('action', '')
            self.writes.append((request.method, key, action))
            if key == START and self.fault in ('start','start-timeout'):
                expected=dict(rundown_id=RUN,lease_id=self.lease_id,expected_revision=self.rev,plan_version=2,
                              capture='none',start_token='test-closed-path',actor=self.actor)
                if self.live or self.disconnected or self.owner!='me' or len(body.get('plan_sha256',''))!=64 or any(body.get(k)!=v for k,v in expected.items()):
                    self.errors.append(('start identity mismatch',body))
                    return await reply(None,409)
                self.opening.set()
                await asyncio.wait_for(self.allow_opening.wait(),8)
                if self.fault=='start-timeout':
                    return await reply(None,504)
                self.live=True
                self.rev+=1
                self.release.set()
                return await reply(dict(rundown_id=RUN,meeting_key=MEETING,instance_id='qa-instance',stage_confirmed=True,
                    plan_version=2,plan_sha256=body['plan_sha256']))
            if key == 'api/show/command' and action == 'lease_acquire' and not self.owner and self.acquire_fault:
                self.acquire_attempts.append(time.time())
                return await route.fulfill(status=self.acquire_fault,
                    json={'code': 'acquire_denied', 'message': '接管失败，请稍后重试'},
                    headers={'X-Kunyu-Server-Time-Ms': str(int(time.time() * 1000))})
            if key == 'api/show/command' and action == 'lease_acquire' and not self.owner:
                if self.fault == 'late':
                    self.waiting.set()
                    await asyncio.wait_for(self.release.wait(), 10)
                self.owner, self.actor = 'me', body['actor']
                self.rev += 1
                return await reply(dict(state=self.state(), lease_id=self.lease_id))
            if key == 'api/show/command' and action == 'lease_takeover':
                expected = (body.get('args') or {}).get('expected_lease_id')
                if self.takeover_fault:
                    self.takeover_attempts.append(time.time())
                    fault = self.takeover_fault
                    if fault == 'network':
                        return await route.abort()
                    status = fault if isinstance(fault, int) else 500
                    code = 'lease_held' if status == 409 else 'takeover_denied'
                    message = '另一位编导正在控制' if status == 409 else '接管失败，请稍后重试'
                    return await route.fulfill(status=status, json={'code': code, 'message': message},
                        headers={'X-Kunyu-Server-Time-Ms': str(int(time.time() * 1000))})
                if (expected == self.lease_id and not self.disconnected and
                        (self.owner == 'other' or self.rotate_takeover_lease)):
                    if self.rotate_takeover_lease:
                        self.lease_seq += 1
                        self.lease_id = '%s-%d' % (LEASE, self.lease_seq)
                    self.owner, self.actor = 'me', body['actor']
                    self.rev += 1
                    return await reply(dict(state=self.state(), lease_id=self.lease_id))
                self.errors.append(('takeover mismatch', body))
                return await reply(None, 409)
            if key == ADVANCE and self.live and self.owner == 'me':
                expected = dict(meeting_key=MEETING, rundown_id=RUN, lease_id=self.lease_id, plan_version=2,
                                expected_revision=self.rev, from_cue_id=ACTIVE[self.index]['id'],
                                to_cue_id=ACTIVE[self.index + 1]['id'])
                if body != expected:
                    self.errors.append(('advance identity mismatch', body, expected))
                    return await reply(None, 409)
                if self.fault == 'timeout':
                    return await reply(None, 504)
                if self.fault == 'committed-timeout':
                    self.index += 1
                    self.rev += 1
                    return await reply(None, 504)
                if self.fault == 'unconfirmed':
                    return await reply(dict(advanced=True, stage_confirmed=False))
                if not self.index:
                    self.waiting.set()
                    await asyncio.wait_for(self.release.wait(), 10)
                self.index += 1
                self.rev += 1
                return await reply(dict(**body, revision=self.rev, advanced=True, stage_confirmed=True))
            if key == END and self.live and self.owner == 'me':
                if body != dict(lease_id=self.lease_id, expected_revision=self.rev, expected_started_at=1010):
                    self.errors.append(('end identity mismatch', body))
                    return await reply(None, 409)
                self.done, self.owner = True, None
                self.rev += 1
                return await reply(dict(host_ended=True, stage=dict(ack={'acked': True}, degraded=False)))
            if key == 'api/host/interrupt':
                self.host_interrupts.append(body)
                return await reply({})
            if key == 'api/host/speak':
                self.host_speaks.append(body)
                if self.recover_on_speak:
                    self.tts_error = ''
                    self.speech = None
                    self.speaking = True
                return await reply({})
            self.errors.append(('unexpected write', key))
            return await reply(None, 403)
        if key == 'api/show/frame':
            return await route.fulfill(status=204)
        if key == 'api/show/rehearsal-plan' and self.saved:
            return await route.fulfill(json=dict(plan=dict(version=self.plan_version, rundown_id=RUN, meeting_key='', plan=self.custom or PLAN)))
        if key.startswith('api/show/decks/') and key.endswith('.jpg'):
            page = key.rsplit('/', 1)[-1].split('.')[0]
            color = {'1':'red','2':'blue','3':'green','4':'orange'}.get(page, 'gray')
            svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="160" height="90">'
                   '<rect width="160" height="90" fill="%s"/></svg>' % color)
            return await route.fulfill(status=200, content_type='image/svg+xml', body=svg)
        if key == START:
            headers=await request.all_headers()
            if headers.get('x-show-attempt')=='test-review':
                self.attempt_reads+=1
                return await reply(dict(state='changed' if self.changed else 'pending'))
            ready=(self.owner=='me' and not self.disconnected and self.fault in ('healthy','start','start-timeout')
                   and headers.get('x-show-lease')==self.lease_id and headers.get('x-show-actor')==self.actor)
            receiver=headers.get('x-show-opening-receiver')
            return await reply(dict(supported=True, ready=ready and not self.voice_reason,reason=self.voice_reason,expected_revision=self.rev,capture=['none'],
                start_token='test-closed-path',attempt_id='test-review',
                **({'opening_receiver':receiver} if receiver else {})))
        if key == 'index.html' and 'director_monitor=1' in (url.query or '') and 'role=viewer' in (url.query or ''):
            # Console live mirror: minimal same-origin viewer document; posts ready like the real monitor.
            html = ("<!doctype html><meta charset='utf-8'><body data-monitor-stub='1'>"
                    "<script>window.__directorMsgs=[];addEventListener('message',e=>{"
                    "if(e.origin===location.origin&&e.data&&e.data.source==='kunyu-director')window.__directorMsgs.push(e.data);});"
                    "parent.postMessage({source:'kunyu-monitor',type:'ready'},location.origin)</script></body>")
            return await route.fulfill(status=200, content_type='text/html; charset=utf-8', body=html)
        if key.startswith('api/'):
            state = self.state()
            meeting = state['meeting']
            session = dict(status='closed' if self.done else 'live', meeting_key=MEETING, version=2,
                           rundown_id=RUN, plan=PLAN, program=state['program']['data'])
            host = dict(running=meeting['running'], started_at=1010 if self.live else None,
                        tts_error=self.tts_error or None, tts_degraded=bool(self.tts_error),
                        brain=dict(state=meeting['state'], current=self.index, agenda=ACTIVE, speaking=self.speaking,
                                   meeting_key=meeting['meeting_key'],
                                   minutes_path='/test/qa-minutes.md' if self.done else '',
                                   **(self.host_timing if self.live else {})))
            data = {'api/show/state': state, 'api/show/meeting-session': session if self.live else None,
                    'api/host/status': host, 'api/avatar': {'avatars': []}, 'api/show/decks': {'decks': []},
                    'api/host/voices': {'voices':['zh_meet_f01'],'default':'zh_meet_f01'},
                    'api/programme': {'voice':'zh_meet_f01'},
                    'api/show/materials': {'items': [], 'materials': []},
                    'api/show/preflight': {'status': 'ready', 'checks': []},
                    'api/templates': {'templates': [], 'count': 0}}
            if key not in data:
                self.errors.append(('unmapped request', key))
                return await reply(None, 404)
            return await reply(data[key])
        path = (WEB / key).resolve()
        if WEB not in path.parents or not path.is_file() or (request.resource_type == 'document' and key != 'console-next.html'):
            self.errors.append(('unexpected navigation or missing asset', key))
            return await route.abort()
        mime = mimetypes.guess_type(key)[0] or 'application/octet-stream'
        body = path.read_bytes()
        if mime in ('text/html', 'text/javascript', 'application/javascript', 'text/css'):
            body = rewrite_text(body, '/kunyu', mime, BASE)
        await route.fulfill(content_type=mime, body=body)

    async def open(self, browser, size, *, full=False, entry=ENTRY):
        width, height = size
        options = dict(viewport=dict(width=width, height=height), has_touch=width < 660,
                       locale='zh-CN')
        if browser.browser_type.name == 'chromium':
            options['is_mobile'] = width < 660
        ctx = self.context = await browser.new_context(**options)
        ctx.set_default_timeout(5000)
        ctx.set_default_navigation_timeout(20000)
        await ctx.route('**/*', self.serve)
        await ctx.add_init_script(BLOCK_MEDIA)
        if self.saved:
            await ctx.add_init_script("if (window === top && location.hostname === 'novice.test') localStorage.setItem('kunyu.last-rundown.v1', " + json.dumps(RUN) + ")")
        if self.owner == 'me':
            # Emulate an existing control tab, not an implicit grant on a first visit.
            record = dict(kunyu_show_actor_v1=ACTOR,
                          kunyu_console_tab_control_v2=json.dumps(dict(id=LEASE, run=CONTROL, actor=ACTOR)))
            await ctx.add_init_script("""if (window === top && location.hostname === 'novice.test' && !sessionStorage.getItem('seeded')) {
              for (const [k,v] of Object.entries(%s)) sessionStorage.setItem(k,v);
              sessionStorage.setItem('seeded','1');
            }""" % json.dumps(record))
        page = self.page = await ctx.new_page()
        page.on('pageerror', lambda e: self.errors.append(str(e)))
        page.on('console', lambda m: self.errors.append(m.text) if m.text.startswith('Forbidden:') else None)
        await page.goto(entry + ('&workspace=full' if full else ''),
                        referer=BASE + '/console.html' if self.owner == 'me' else None)
        await self.settled()
        return page

    async def settled(self):
        # The real app forbids unsafe-eval. Await its own readiness event rather
        # than injecting a string predicate via wait_for_function.
        ready = await asyncio.wait_for(self.page.evaluate("""async () => {
          if (!window.KunyuDirectorMeetingReturn?.initialSettled)
            await new Promise(done => document.addEventListener('kunyu:meeting-session-ready', done, {once:true}));
          return window.KunyuDirectorMeetingReturn?.initialSettled && window.KunyuRehearsal?.state?.revision >= 17;
        }"""), 7)
        if not ready:
            raise AssertionError("Missing authoritative state after meeting-session-ready")

    async def click(self, selector, label=None):
        loc = self.page.locator(selector)
        if label:
            await expect(loc).to_contain_text(label)
        if self.page.viewport_size['width'] < 660:
            await loc.tap()
        else:
            await loc.click()

class AvatarConnectShow(Show):
    """Stage/avatar fixture for #935 takeover auto-connect (stage online or offline)."""

    def __init__(self, *args, stage_open=False, orphan=False, orphan_frames=0,
                 intent_lost=False, zero_frames=False, stage_mode=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.stage_open = stage_open
        self.orphan = orphan
        self.orphan_frames = orphan_frames
        self.intent_lost = intent_lost
        self.zero_frames = zero_frames
        self.stage_mode = stage_mode
        self.avatar_connected = False
        self.avatar_actions = []

    def state(self):
        s = super().state()
        s['stage']['online'] = bool(self.stage_open)
        s['stage']['applied_revision'] = s['revision']
        if self.stage_mode is not None:
            s['stage']['mode'] = self.stage_mode
        if self.avatar_connected:
            s['avatar'].update(desired='connected', conn='connected', sessionid='qa-stage')
            s['avatar']['video'] = dict(presented=True, width=1280, height=720,
                                        frames=12, last_frame_age_ms=100)
        elif self.orphan:
            s['avatar'].update(desired='disconnected', conn='connected', sessionid='qa-old')
            shown = self.orphan_frames > 0
            s['avatar']['video'] = dict(presented=shown, width=1280 if shown else 0,
                                        height=720 if shown else 0, frames=self.orphan_frames,
                                        last_frame_age_ms=100 if shown else 0)
        elif self.intent_lost:
            s['avatar'].update(desired='connected', conn='idle', sessionid=None)
            s['avatar']['video'] = dict(presented=False, width=0, height=0, frames=0,
                                        last_frame_age_ms=0)
        elif self.zero_frames:
            s['avatar'].update(desired='connected', conn='connected', sessionid='qa-stage')
            s['avatar']['video'] = dict(presented=True, width=1280, height=720, frames=0,
                                        last_frame_age_ms=100)
        else:
            s['avatar'].update(desired='disconnected', conn='idle', sessionid=None)
            s['avatar']['video'] = dict(presented=False, width=0, height=0, frames=0,
                                        last_frame_age_ms=0)
        return s

    async def serve(self, route):
        request = route.request
        url = urlsplit(request.url)
        key = url.path[len('/kunyu/'):] if url.path.startswith('/kunyu/') else ''
        if key == 'api/show/command' and request.method == 'POST':
            body = request.post_data_json or {}
            action = body.get('action', '')
            if action in ('avatar_start', 'avatar_reconnect'):
                self.writes.append(('POST', key, action))
                self.avatar_actions.append(dict(
                    action=action, args=body.get('args') or {},
                    lease_id=body.get('lease_id'), revision=body.get('expected_revision')))
                if (self.owner != 'me' or body.get('lease_id') != self.lease_id
                        or body.get('expected_revision') != self.rev):
                    self.errors.append(('bad avatar command', body))
                    return await route.fulfill(
                        status=409, json={'code': 409}, headers={
                            'X-Kunyu-Server-Time-Ms': str(int(time.time() * 1000))})
                self.avatar_connected = True
                self.rev += 1
                return await route.fulfill(json={'code': 0, 'data': {
                    'revision': self.rev, 'state': self.state(),
                    'ack': {'acked': True, 'delivered': True}}}, headers={
                        'X-Kunyu-Server-Time-Ms': str(int(time.time() * 1000))})
        return await super().serve(route)

# Keep audio-device outcomes deterministic in Firefox (including headless
# runners without a sound server). Only the guide's local sample is intercepted.
MOCK_SAMPLE = """() => {
  const play = HTMLMediaElement.prototype.play;
  window.sampleClips = [];
  HTMLMediaElement.prototype.play = function(...args) {
    if (!this.src.includes('/assets/demo-voice-samples/')) return play.apply(this, args);
    const clip = this;
    let progress = 0, ended = false;
    Object.defineProperty(clip, 'currentTime', { get: () => progress });
    Object.defineProperty(clip, 'ended', { get: () => ended });
    Object.defineProperty(clip, 'paused', { get: () => false });
    window.sampleClips.push({
      advance(at) { progress = at; clip.dispatchEvent(new Event('timeupdate')); },
      end() { ended = true; clip.dispatchEvent(new Event('ended')); },
      fail() { clip.dispatchEvent(new Event('error')); },
    });
    clip.dispatchEvent(new Event('playing'));
    return Promise.resolve();
  };
}"""


# Test double for the same-origin stage player (no hardware, no auto playback).
STAGE_PLAYER = """<audio id="audio"></audio><button id="btnAudio" hidden>开启声音</button><script>
  window.testTrack={readyState:'live',enabled:true,muted:false};
  window.playback={paused:false,stopped:false,clicks:0};
  const stream={getAudioTracks:()=>[window.testTrack]};
  Object.defineProperties(document.getElementById('audio'),{
    srcObject:{get:()=>stream},paused:{get:()=>playback.paused},
    readyState:{get:()=>4},currentTime:{get:()=>playback.stopped?0:performance.now()/1000}
  });
  document.getElementById('btnAudio').onclick=function(){
    playback.clicks++;playback.paused=false;this.hidden=true;
  };
</script>"""

# Same-origin audience receiver for the two-window opening/advance tests.
# Media is synthetic; receiver sound and opening_background evidence stay real.
AUDIENCE_STAGE = """<!doctype html><title>audience-stage</title><audio id="audio"></audio><video id="video"></video><script>
window.__pausedAudio=false;
const a=document.getElementById('audio'),v=document.getElementById('video');
window.__track={readyState:'live',enabled:true,muted:false};
const stream={getAudioTracks:()=>[window.__track]};
const t0=performance.now();
Object.defineProperties(a,{srcObject:{get:()=>stream},paused:{get:()=>window.__pausedAudio},ended:{get:()=>false},
  muted:{get:()=>false},volume:{get:()=>1},readyState:{get:()=>4},currentTime:{get:()=>(performance.now()-t0)/1000}});
a.play=()=>Promise.resolve();
Object.defineProperties(v,{srcObject:{value:{getVideoTracks:()=>[window.__track]}},paused:{get:()=>false},ended:{get:()=>false},
  readyState:{get:()=>4},videoWidth:{get:()=>1280},videoHeight:{get:()=>720}});
v.play=()=>Promise.resolve();
window.name='kunyu-flow-stage';
const state=()=>window.opener?.KunyuRehearsal?.state||{};
window.ShowAgent={status:()=>{const s=state();return {
  page:'index.html',role:'stage',viewer:false,accepted:true,transport:'ws',
  viewport:{visible:true,width:innerWidth,height:innerHeight},
  applied_revision:s.revision,conn:'connected',sessionid:'qa-stage',
  video:{presented:true,width:1280,height:720,last_frame_age_ms:100},
  muted:false,server_muted:false,output_local_muted:false
};}};
</script>"""

class DirectorGuide(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = os.getenv('KUNYU_DIRECTOR_BROWSER', 'chromium')
        self.assertIn(self.engine, ('chromium', 'firefox'))
        pw = await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        self.browser = await getattr(pw, self.engine).launch(
            executable_path=os.getenv('KUNYU_TEST_' + self.engine.upper()) or None)
        self.addAsyncCleanup(self.browser.close)

    async def wait_until(self, check, timeout=5):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while not await check():
            if loop.time() > deadline:
                self.fail('等待条件超时')
            await asyncio.sleep(0.05)

    async def wait_sync(self, check, timeout=5):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while not check():
            if loop.time() > deadline:
                self.fail('等待条件超时')
            await asyncio.sleep(0.05)

    async def matrix(self, check, *, full=False, sizes=VIEWS, **kwargs):
        async def run(size):
            show = Show(**kwargs)
            try:
                page = await show.open(self.browser, size, full=full)
                await check(show, page)
                self.assertEqual(show.errors, [])
                self.assertEqual(show.context.pages, [page])
                self.assertEqual(page.url, ENTRY + ('&workspace=full' if full else ''))
            finally:
                show.release.set();show.allow_opening.set()
                if hasattr(show, 'context'):
                    await show.context.close()
        # Keep Firefox touch and desktop pointer sessions in separate foreground
        # windows. The app intentionally stops playback on visibilitychange.
        if self.engine == 'firefox':
            for size in sizes:
                with self.subTest(browser=self.engine, size=size, **kwargs):
                    await run(size)
            return
        results = await asyncio.gather(*(run(size) for size in sizes), return_exceptions=True)
        for size, result in zip(sizes, results):
            with self.subTest(browser=self.engine, size=size, **kwargs):
                if isinstance(result, BaseException):
                    raise result

    async def test_rehearsal_plays_this_script_before_a_separate_advance(self):
        async def walk(show, page):
            requested = []
            async def preview(route):
                requested.append(route.request.post_data_json)
                # This fixture exercises real browser media decoding, not real TTS.
                await route.fulfill(content_type='audio/wav', body=(WEB/'assets/demo-voice-samples/zh_meet_f01.wav').read_bytes())
            await page.route('**/kunyu/api/tts/preview', preview)
            if self.engine=='firefox':
                # Headless Firefox workers have no audio sink. Only substitute
                # media progress here; Chromium must decode and play the WAV.
                await page.evaluate('''()=>{
                    HTMLMediaElement.prototype.play=async function(){
                        let finished=false;
                        Object.defineProperties(this,{
                            currentTime:{get:()=>0.5},paused:{get:()=>false},ended:{get:()=>finished}
                        });
                        this.dispatchEvent(new Event('timeupdate'));
                        window.finishClip=()=>{finished=true;this.dispatchEvent(new Event('ended'))};
                    };
                }''')
            await expect(page.locator('#guideScript')).to_have_text('开场致辞串词')
            await expect(page.locator('#guideScript')).to_be_visible()
            await expect(page.locator('#guideSurface canvas[data-tai]')).to_be_visible()
            await expect(page.locator('#guidePosition')).to_contain_text('01／03')
            await show.click('#guideNext','试听本段台词')
            await expect(page.locator('#guideVoiceState')).to_contain_text('本机播放中')
            await expect(page.locator('#guideNext')).to_have_text('停止试听')
            await expect(page.locator('#guideSkip')).to_be_hidden()
            if self.engine=='firefox':
                await page.evaluate('window.finishClip()')
            await expect(page.locator('#guideNext')).to_have_text('预览：季度回顾', timeout=18000)
            await expect(page.locator('#guideTitle')).to_have_text('开场致辞')
            await expect(page.locator('#guideVoiceState')).to_have_text('本机已播完')
            self.assertEqual(requested,[{'text':'开场致辞串词'}])
            await show.click('#guideReplay','重听')
            await expect(page.locator('#guideVoiceState')).to_contain_text('本机播放中')
            await show.click('#guideNext','停止试听')
            await expect(page.locator('#guideNext')).to_have_text('试听本段台词')
            await show.click('#guideSkip','跳过试听')
            await show.click('#guideNext','预览：季度回顾')
            await expect(page.locator('#guideCard')).to_have_text('季度回顾')
            await expect(page.locator('#guideScript')).to_have_text('季度回顾串词')
            await expect(page.locator('#guideNext')).to_have_text('试听本段台词')
            await show.click('#guideNext')
            await expect(page.locator('#guideVoiceState')).to_contain_text('本机播放中')
            self.assertEqual(requested[-1],{'text':'季度回顾串词'})
            await show.click('#guideNext','停止试听')
            self.assertEqual(show.writes,[])
        await self.matrix(walk,saved=True,sizes=[(390,844),(1366,768)])

    async def test_rehearsal_rejects_an_outdated_saved_voice_without_fallback(self):
        plan={**PLAN,'stage_presenter':'a924-glide-b',
              'stage_host':dict(avatar_id='a924-glide-b',voice='zh_meet_f01')}
        async def walk(show,page):
            calls=[]
            async def preview(route):
                calls.append(route.request.post_data_json)
                await route.fulfill(status=409,json={'error':'version mismatch'})
            await page.route('**/kunyu/api/tts/preview',preview)
            await show.click('#guideNext','试听本段台词')
            await expect(page.locator('#guideVoiceState')).to_contain_text('节目单已更新')
            await expect(page.locator('#guideNext')).to_have_text('重试试听')
            self.assertEqual(calls,[{'text':'开场致辞串词','rehearsal':dict(rundown_id=RUN,version=2)}])
            self.assertEqual(show.writes,[])
        await self.matrix(walk,saved=True,custom=plan,sizes=[(390,844)])

    async def test_stop_during_synthesis_cannot_play_late_audio_or_skip_a_cue(self):
        async def walk(show,page):
            async def preview(route):
                show.waiting.set()
                await show.release.wait()
                await route.fulfill(content_type='audio/wav',body=(WEB/'assets/demo-voice-samples/zh_meet_f01.wav').read_bytes())
            await page.route('**/kunyu/api/tts/preview',preview)
            await page.evaluate("()=>{window.attempted=0; HTMLMediaElement.prototype.play=async()=>{attempted++}}")
            await show.click('#guideNext','试听本段台词')
            await asyncio.wait_for(show.waiting.wait(),5)
            await show.click('#guideNext','停止试听')
            show.release.set()
            await page.evaluate("KunyuRehearsal.freshState()")
            await expect(page.locator('#guideNext')).to_have_text('试听本段台词')
            await expect(page.locator('#guidePosition')).to_contain_text('01／03')
            self.assertEqual(await page.evaluate('window.attempted'),0)
            self.assertEqual(show.writes,[])
        await self.matrix(walk,saved=True,sizes=[(320,640)])

    async def test_silent_wav_and_missing_art_do_not_masquerade_as_a_played_preview(self):
        import io, wave
        silent=io.BytesIO()
        with wave.open(silent,'wb') as wav:
            wav.setparams((1,2,16000,0,'NONE','not compressed'))
            wav.writeframes(bytes(40000))
        async def walk(show,page):
            async def zero(route):
                await route.fulfill(content_type='audio/wav',body=silent.getvalue())
            async def missing(route):
                await route.fulfill(status=404)
            await page.route('**/kunyu/api/tts/preview',zero)
            await page.route('**/assets/a924-*',missing)
            await page.reload()
            await show.settled()
            await expect(page.locator('#guideNext')).to_have_text('重试加载画面')
            await expect(page.locator('#guideAudioOnly')).to_be_visible()
            await expect(page.locator('#guideSkip')).to_be_hidden()
            await page.unroute('**/assets/a924-*',missing)
            await show.click('#guideNext','重试加载画面')
            await expect(page.locator('#guideArt')).to_be_visible()
            await show.click('#guideNext','试听本段台词')
            await expect(page.locator('#guideVoiceState')).to_contain_text('没有合成有效声音')
            await expect(page.locator('#guideNext')).to_have_text('重试试听')
            await expect(page.locator('#guidePosition')).to_contain_text('01／03')
            self.assertEqual(show.writes,[])
        await self.matrix(walk,saved=True,sizes=[(320,640),(1366,768)])

    async def test_painted_wings_are_valid_even_if_the_fallback_poster_is_missing(self):
        async def walk(show,page):
            async def missing(route):
                await route.fulfill(status=404)
            await page.route('**/assets/a924-stage-poster.webp*',missing)
            await page.reload()
            await show.settled()
            await expect(page.locator('#guideSurface canvas[data-tai]')).to_be_visible()
            await expect(page.locator('#guideArt')).to_be_hidden()
            await expect(page.locator('#guideNext')).to_have_text('试听本段台词')
            await expect(page.locator('#guideAudioOnly')).to_be_hidden()
            self.assertEqual(show.writes,[])
        await self.matrix(walk,saved=True,sizes=[(390,844)])

    async def test_missing_picture_requires_explicit_audio_only_and_resets_per_cue(self):
        deck=dict(id='a'*32,title='开场资料',startPage=2,pages=4)
        cues=[dict(ACTIVE[0],deck=deck),dict(ACTIVE[1],deck=deck,content=''),ACTIVE[2]]
        async def walk(show,page):
            calls=[]
            async def preview(route):
                calls.append(route.request.post_data_json)
                await route.fulfill(content_type='audio/wav',body=(WEB/'assets/demo-voice-samples/zh_meet_f01.wav').read_bytes())
            await page.route('**/kunyu/api/tts/preview',preview)
            await page.evaluate('''()=>{
                HTMLMediaElement.prototype.play=async function(){
                    Object.defineProperties(this,{currentTime:{get:()=>0.5},paused:{get:()=>false},ended:{get:()=>true}});
                    this.dispatchEvent(new Event('timeupdate'));
                    this.dispatchEvent(new Event('ended'));
                };
            }''')
            await expect(page.locator('#guideNext')).to_have_text('重试加载画面')
            self.assertEqual(calls,[])
            await show.click('#guideAudioOnly','仅听台词')
            await expect(page.locator('#guideVoiceState')).to_have_text('已跳过画面 · 本机已播完')
            await expect(page.locator('#guideImageRetry')).to_be_visible()
            await show.click('#guideNext','预览：季度回顾')
            await expect(page.locator('#guideNext')).to_have_text('重试加载画面')
            await show.click('#guideAudioOnly','跳过画面')
            await expect(page.locator('#guideVoiceState')).to_have_text('已跳过画面')
            await expect(page.locator('#guideNext')).to_have_text('预览：总结与闭幕')
            self.assertEqual(calls,[{'text':'开场致辞串词'}])
            self.assertEqual(show.writes,[])
        # Install the deck fixture before the first navigation as well.
        show=Show(saved=True,custom={**PLAN,'cues':cues})
        serve=show.serve
        async def routed(route):
            if route.request.url.endswith('/api/show/decks/'+'a'*32+'/2.jpg'):
                return await route.fulfill(status=404)
            return await serve(route)
        show.serve=routed
        try:
            page=await show.open(self.browser,(390,844))
            await walk(show,page)
            self.assertEqual(show.errors,[])
        finally:
            await show.context.close()

    async def test_failed_and_blocked_audio_cannot_advance_or_restart_itself(self):
        async def walk(show, page):
            calls = []
            async def preview(route):
                calls.append(route.request.post_data_json)
                if len(calls)==1:
                    return await route.fulfill(content_type='text/html',body='<h1>example</h1>')
                return await route.fulfill(content_type='audio/wav',body=(WEB/'assets/demo-voice-samples/zh_meet_f01.wav').read_bytes())
            await page.route('**/kunyu/api/tts/preview',preview)
            # Resolve play() without time updates. Neither resolution nor a
            # spurious "ended" event is sufficient to unlock the next cue.
            await page.evaluate("""() => {
              window.clips=[];
              HTMLMediaElement.prototype.play=function() {
                window.clips.push(this);
                if (clips.length===1) return Promise.reject(new DOMException('','NotAllowedError'));
                return Promise.resolve();
              };
            }""")
            primary,state=page.locator('#guideNext'),page.locator('#guideVoiceState')
            await show.click('#guideNext','试听本段台词')
            await expect(state).to_contain_text('未收到有效音频')
            await show.click('#guideNext','重试试听')
            await expect(state).to_contain_text('浏览器拦截')
            await show.click('#guideNext','播放本段台词')
            self.assertEqual(await page.evaluate('clips[0]===clips[1]'),True)
            await expect(primary).to_have_text('停止试听')
            await page.evaluate("clips[1].dispatchEvent(new Event('ended'))")
            await expect(primary).to_have_text('重试试听')
            await expect(state).to_contain_text('未确认本机播放')
            await expect(page.locator('#guidePosition')).to_contain_text('01／03')
            self.assertEqual(calls,[{'text':'开场致辞串词'}]*2)
            self.assertEqual(show.writes,[])
        await self.matrix(walk,saved=True,sizes=[(320,640),(1366,768)])

    async def test_live_missing_presented_avatar_frame_is_not_a_stage_receipt(self):
        async def walk(show, page):
            original=show.state
            def stale():
                s=original()
                s['avatar']['video']['last_frame_age_ms']=9500
                return s
            show.state=stale
            await page.evaluate("KunyuRehearsal.freshState()")
            await expect(page.locator('#guideStage')).to_contain_text('未确认')
            await show.click('#guideNext','核对主持人画面')
            await expect(page.locator('#guideTitle')).to_have_text('开场致辞')
            self.assertEqual(show.writes,[])
            await expect(page.locator('#guideSurface')).to_be_hidden()
            await expect(page.locator('#guideScript')).to_be_visible()
            for missing in ('viewport','sound'):
                def incomplete():
                    s=original()
                    if missing=='viewport':
                        s['stage']['viewport'].pop('width')
                    else:
                        s['stage']['output_local_muted']=None
                    return s
                show.state=incomplete
                await page.evaluate("KunyuRehearsal.freshState()")
                await show.click('#guideNext','刷新大屏状态' if missing=='viewport' else '刷新大屏声音状态')
                # 核对成功的结果必须替换“请稍候”占位；否则同一动作会永久卡在核对提示。
                await expect(page.locator('#guideStatus')).not_to_contain_text('正在核对状态')
                self.assertEqual(show.writes,[])
            show.state=original
            await page.evaluate("KunyuRehearsal.freshState()")
            await expect(page.locator('#guideNext')).to_have_text('下一步：季度回顾')
        await self.matrix(walk,owner='me',live=True)

    async def test_background_stage_voice_and_docs_roundtrip_keep_live_agenda(self):
        async def walk(show, page):
            original = show.state
            def background():
                s = original()
                s['stage']['viewport']['visible'] = False
                s['stage']['output_local_muted'] = False
                s['avatar']['video']['presented'] = False
                return s
            show.state = background
            show.release.set()
            await page.evaluate('KunyuRehearsal.freshState()')
            primary, voice = page.locator('#guideNext'), page.locator('#guideVoiceState')
            await expect(page.locator('#guideMode')).to_have_text('会议进行中')
            await expect(page.locator('#guideTitle')).to_have_text('开场致辞')
            await expect(page.locator('#guideSurfaceTag')).to_have_text('后台大屏 · 实况')
            # 后台大屏仍是已确认的会场播报端，不能同时显示“大屏已连接”和“声音未确认”。
            await expect(page.locator('#guideStage')).to_contain_text('大屏已连接')
            await expect(voice).to_have_text('会场未静音')
            await expect(primary).to_have_text('下一步：季度回顾')

            def incomplete():
                s = background()
                s['stage']['viewport'].pop('width')
                return s
            show.state = incomplete
            await page.evaluate('KunyuRehearsal.freshState()')
            await show.click('#guideNext', '刷新大屏状态')
            await expect(page.locator('#guideStatus')).not_to_contain_text('正在核对状态')
            show.state = background
            await page.evaluate('KunyuRehearsal.freshState()')
            await expect(primary).to_have_text('下一步：季度回顾')

            # 资料页借用议程容器；往返后必须重建运行单，不能退化成“核对当前环节”。
            await page.locator('[data-dg-nav="docs"]').click()
            await expect(page.locator('#dgDocsView')).to_be_visible()
            await page.locator('[data-dg-nav="stage"]').click()
            await expect(page.locator('#dgDocsView')).to_be_hidden()
            await expect(page.locator('#guideTitle')).to_have_text('开场致辞')
            await expect(page.locator('#guidePosition')).to_contain_text('01／03')
            await expect(primary).to_have_text('下一步：季度回顾')
            await expect(page.locator('#guideStatus')).not_to_contain_text('还没确认当前环节')
            self.assertEqual(await page.locator('.director-agenda').count(), 1)
            self.assertIn('进入：季度回顾',
                          await page.locator('#list [data-a=advance]').text_content())
            self.assertEqual(show.writes, [])
        await self.matrix(walk, saved=True, owner='me', live=True)

    async def test_live_stage_playout_holds_advance_without_claiming_completed_speech(self):
        async def check(show, page):
            primary, voice = page.locator('#guideNext'), page.locator('#guideVoiceState')
            original = show.state
            active, media_session = False, True
            def state():
                s = original()
                s['program']['scene'] = 'lower_third'
                s['avatar']['speaking'] = active
                # Global caption history is intentionally not cue-bound. This
                # fixture also serves it fresh after the next cue takes over.
                s['captions']['recent'] = [
                    dict(t=int(time.time() * 1000), text='开场最后一句', speaker='主持人')]
                if not media_session:
                    s['avatar'].update(conn='idle',sessionid=None)
                return s
            show.state = state
            show.release.set()
            async def sync():
                await page.evaluate('KunyuRehearsal.freshState()')
            await sync()
            await expect(primary).to_have_text('下一步：季度回顾')
            await expect(voice).to_have_text('会场未静音')
            await primary.focus()
            await page.keyboard.down('Space')
            # The host poll still says false while the current primary has
            # an even newer positive playout receipt.
            active = True
            await sync()
            await expect(primary).to_have_text('正在播报…')
            await expect(primary).to_be_disabled()
            await expect(voice).to_have_text('现场正在播报')
            await page.keyboard.up('Space')
            self.assertEqual(show.writes, [])
            # A sticky bit from the closed media session must not strand an
            # independently presented title card or masquerade as playback.
            media_session = False
            await sync()
            await expect(primary).to_have_text('下一步：季度回顾')
            await expect(voice).to_have_text('会场未静音')
            self.assertEqual(show.writes, [])
            media_session = True
            show.output_muted = True
            await sync()
            await expect(primary).not_to_have_text('下一步：季度回顾')
            await expect(voice).to_have_text('已静音')
            self.assertEqual(show.writes, [])
            active = False
            show.output_muted = False
            await sync()
            await expect(primary).to_have_text('下一步：季度回顾')
            await expect(voice).to_have_text('会场未静音')
            await show.click('#guideNext', '下一步：季度回顾')
            await expect(page.locator('#guideTitle')).to_have_text('季度回顾')
            await expect(page.locator('#guideScript')).to_have_text('季度回顾串词')
            await expect(page.locator('#guideCaption')).to_be_hidden()
            await expect(page.locator('#guideCaption')).to_be_empty()
            self.assertEqual(show.writes, [('POST',ADVANCE,'')])
        await self.matrix(check,saved=True,owner='me',live=True,sizes=[(390,844),(1366,768)])

    async def test_interrupt_dialog_refreshes_playout_state_on_open_and_submit(self):
        async def check(show, page):
            original = show.state
            def state():
                s = original()
                s['avatar']['speaking'] = show.speaking
                return s
            show.state = state
            show.release.set()
            await page.evaluate('KunyuRehearsal.freshState()')
            trigger = page.locator('#guideInterrupt')
            await expect(trigger).to_be_enabled()
            # Speech starts on the host before the operator opens the dialog;
            # the cached 2s snapshot still says idle.
            show.speaking = True
            await show.click('#guideInterrupt')
            dialog = page.locator('#guideInterruptDialog')
            await expect(dialog).to_be_visible()
            await expect(page.locator('#guideInterruptHint')).to_contain_text('当前正在播报', timeout=1500)
            await expect(page.locator('#guideInterruptDirect')).to_be_visible()
            await expect(page.locator('#guideInterruptConfirm')).to_have_text('打断并播报')
            await page.locator('#guideInterruptCancel').click()
            await expect(dialog).to_be_hidden()
            # Submit refreshes too: speech starts after the idle dialog opened.
            show.speaking = False
            await page.evaluate('KunyuRehearsal.freshState()')
            await show.click('#guideInterrupt')
            await expect(dialog).to_be_visible()
            await expect(page.locator('#guideInterruptHint')).to_contain_text('当前没有播报', timeout=1500)
            show.speaking = True
            await page.locator('#guideInterruptConfirm').click()
            await expect(dialog).to_be_hidden()
            await expect(page.locator('#message')).to_contain_text('已打断当前播报并发送新台词')
            self.assertEqual(show.host_interrupts, [{}])
            self.assertEqual(show.host_speaks, [{
                'text': '打断一下，这里需要补充说明。',
                'kind': 'manual', 'interrupt': True}])
            self.assertEqual(show.writes, [('POST', 'api/host/interrupt', ''),
                                           ('POST', 'api/host/speak', '')])
        await self.matrix(check, saved=True, owner='me', live=True, sizes=[(1366, 768)])

    async def test_desktop_keeps_next_to_card_and_mobile_keeps_thumb_action(self):
        async def check(show, page):
            await expect(page.locator('#guideMode')).to_have_text('演练中')
            await expect(page.locator('#guideStage')).to_be_hidden()
            await expect(page.locator('#directorGuide .primary:visible')).to_have_count(1)
            primary = page.locator('#guideNext')
            await show.click('#guideSkip','跳过试听')
            await expect(primary).to_have_text('预览：季度回顾')
            metrics = await primary.evaluate('''e=>{
              const card=e.closest('#directorGuide').querySelector('.dg-card').getBoundingClientRect(),
                head=e.closest('#directorGuide').querySelector('.dg-head').getBoundingClientRect(),
                t=e.getBoundingClientRect();
              return {position:getComputedStyle(e.parentNode).position, gap:t.top-card.bottom, cardTop:card.top,
                headBottom:head.bottom, inHead:!!e.closest('.dg-head'),
                hit:document.elementFromPoint(t.x+t.width/2,t.y+t.height/2)===e,
                width:innerWidth,height:innerHeight,top:t.top,bottom:t.bottom,
                buttonHeight:t.height,scrollWidth:document.documentElement.scrollWidth};
            }''')
            self.assertTrue(metrics['hit'])
            self.assertLessEqual(metrics['scrollWidth'], metrics['width'] + 1)
            self.assertGreaterEqual(metrics['buttonHeight'], 44)
            if page.viewport_size['width'] >= 900:
                self.assertEqual(metrics['position'], 'static')
                self.assertTrue(metrics['inHead'], metrics)
                self.assertLessEqual(metrics['headBottom'], metrics['cardTop'] + 1, metrics)
            else:
                self.assertEqual(metrics['position'], 'fixed')
                self.assertLessEqual(metrics['height']-metrics['bottom'], 28)
            await show.click('#guideNext', '预览：季度回顾')
            await expect(page.locator('#guideTitle')).to_have_text('季度回顾')
            self.assertEqual(show.writes, [])
        await self.matrix(check, owner='me', saved=True, fault='healthy',
                          sizes=[(1366,768),(1093,614),(320,640),(390,844)])

    async def test_one_device_from_rehearsal_to_minutes_without_a_second_tab(self):
        async def walk(show,page):
            # Exercise the real desk and one authoritative test stage. The
            # backend, WS and camera are isolated, not hardware acceptance.
            connected=False
            opens=[]
            initial=show.state
            def state():
                s=initial()
                if not connected:
                    s['avatar'].update(desired='disconnected',conn='idle',sessionid=None)
                    s['avatar']['video']['presented']=False
                return s
            show.state=state
            show.disconnected=True
            async def screen(route):
                opens.append(route.request.url)
                await route.fulfill(content_type='text/html',body="""<!doctype html>
                  <script>
                    window.ShowAgent={status(){
                      const s=parent.KunyuRehearsal.state;
                      return {page:'index.html',role:'stage',viewer:false,accepted:true,transport:'ws',
                        viewport:{visible:true,width:innerWidth,height:innerHeight},applied_revision:s.revision,
                        conn:s.avatar.conn,sessionid:s.avatar.sessionid,video:s.avatar.video,program_scene:s.program.scene,
                        muted:false,output_local_muted:false};
                    }};
                  </script><span>测试画面</span>"""+STAGE_PLAYER)
            async def command(route):
                nonlocal connected
                body=route.request.post_data_json or {}
                if body.get('action')!='avatar_start':
                    return await route.fallback()
                show.writes.append(('POST','api/show/command','avatar_start'))
                if connected or show.disconnected or show.owner!='me' or body.get('lease_id')!=LEASE or body.get('expected_revision')!=show.rev:
                    show.errors.append(('wrong connection request',body))
                    return await route.fulfill(status=409,json={'code':409})
                connected=True
                show.rev+=1
                await route.fulfill(json={'code':0,'data':{'state':state()}})
            await show.context.route('**/kunyu/index.html?show_control=1&director_screen=1',screen)
            await show.context.route('**/kunyu/api/show/command',command)
            await page.evaluate('KunyuRehearsal.freshState()')
            await expect(page.locator('#guideMode')).to_have_text('演练中')
            await expect(page.locator('#localStage')).to_have_count(0)
            await show.click('#guideDetailTitle')
            await show.click('#guideFinish')
            await expect(page.locator('#guideNext')).to_have_text('在本页打开画面')
            self.assertEqual(show.writes,[('POST','api/show/command','lease_acquire')])
            await show.click('#guideNext','在本页打开画面')
            await expect(page.frame_locator('#localStage').locator('span')).to_have_text('测试画面')
            await expect(page.locator('#guideNext')).to_have_text('刷新画面状态')
            show.disconnected=False
            await page.evaluate('KunyuRehearsal.freshState()')
            await expect(page.locator('#guideNext')).to_have_text('连接主持人画面')
            await expect(page.locator('#guideStage')).to_have_text('本机画面：未确认')
            self.assertEqual(show.writes,[('POST','api/show/command','lease_acquire')])
            for selector in ['#localStage','#guideTitle','#guideNext']:
                await expect(page.locator(selector)).to_be_in_viewport(ratio=1)
            await show.click('#guideNext','连接主持人画面')
            await expect(page.locator('#guideStage')).to_have_text('本机画面：已确认')
            await expect(page.locator('#guideNext')).to_have_text('试听本机声音')
            skip=page.locator('#guideOpeningSkip')
            await expect(skip).to_be_visible()
            await skip.focus()
            await page.keyboard.press('Enter')
            await expect(page.locator('#guideNext')).to_have_text('开始会议')
            await expect(page.locator('#guideNext')).to_be_focused()
            await expect(page.locator('dialog[open]')).to_have_count(0)
            self.assertEqual(show.writes,[('POST','api/show/command','lease_acquire'),('POST','api/show/command','avatar_start')])
            await show.click('#guideNext')
            self.assertFalse(show.live)
            show.allow_opening.set()
            await show.click('dialog[open] [data-a=yes]')
            for title,label in [('开场致辞','下一步：季度回顾'),('季度回顾','下一步：总结与闭幕'),('总结与闭幕','结束会议')]:
                await expect(page.locator('#guideTitle')).to_have_text(title,timeout=10000)
                await expect(page.locator('#localStage')).to_be_visible()
                await expect(page.locator('#guideScript')).to_have_text(title+'串词')
                # The server may acknowledge the agenda before the new
                # current-cue binding is available. Wait for its real action.
                await expect(page.locator('#guideNext')).to_have_text(label,timeout=10000)
                if label.startswith('下一步'):
                    await expect(page.locator('#guideVoiceState')).to_have_text('本机声音已就绪')
                await show.click('#guideNext',label)
            await show.click('dialog[open] [data-a=yes]')
            await expect(page.locator('#guideMinutes')).to_be_visible()
            self.assertEqual(len(opens),1)
            self.assertEqual(show.writes,[('POST','api/show/command','lease_acquire'),('POST','api/show/command','avatar_start'),
                ('POST',START,''),('POST',ADVANCE,''),('POST',ADVANCE,''),('POST',END,'')])
        await self.matrix(walk,owner=None,saved=True,fault='start')

    async def test_visible_standby_retries_only_the_idle_local_frame_without_commands(self):
        async def check(show,page):
            opened=[]
            show.disconnected=True
            baseline=show.state
            def state():
                s=baseline()
                s['stage']['online']=len(opened)==2
                s['avatar'].update(desired='disconnected',conn='idle',sessionid=None)
                s['avatar']['video']['presented']=False
                return s
            show.state=state
            async def local(route):
                opened.append(route.request.url)
                bridge='''<script>window.ShowAgent={status(){
                  const s=parent.KunyuRehearsal.state;
                  return {role:'stage',page:'index.html',accepted:true,transport:'ws',conn:'idle',
                    viewport:{visible:true,width:innerWidth,height:innerHeight},applied_revision:s.revision};
                }}</script>''' if len(opened)>1 else ''
                await route.fulfill(content_type='text/html; charset=utf-8',body='<h2>待机画面</h2>'+bridge)
            await show.context.route('**/kunyu/index.html?show_control=1&director_screen=1',local)
            await page.evaluate('KunyuRehearsal.freshState()')
            await show.click('#guideDetailTitle')
            await show.click('#guideFinish','结束彩排')
            await show.click('#guideNext','在本页打开画面')
            await expect(page.frame_locator('#localStage').locator('h2')).to_have_text('待机画面')
            primary=page.locator('#guideNext')
            await expect(primary).to_have_text('正在连接播控…')
            await expect(primary).to_be_disabled()
            await expect(primary).to_have_text('重连本机画面',timeout=8500)
            await expect(page.locator('#guideStatus')).to_contain_text('播控未连接')
            self.assertEqual(len(opened),1)
            self.assertEqual(show.writes,[])
            await show.click('#guideNext','重连本机画面')
            await expect(primary).to_have_text('连接主持人画面',timeout=8000)
            self.assertEqual(len(opened),2)
            self.assertEqual(show.writes,[])
            await expect(page.locator('dialog[open]')).to_have_count(0)
        await self.matrix(check,saved=True,owner='me',fault='healthy',sizes=[(390,844)])

    async def test_in_page_stage_requires_its_own_receipt_and_never_auto_opens(self):
        async def check(show,page):
            opened=[]
            async def screen(route):
                opened.append(route.request.url)
                # Only the remote media transport and device receipt are simulated.
                await route.fulfill(content_type='text/html',body="""<!doctype html>
                    <title>Isolated screen</title><script>
                    window.report={role:'viewer',viewer:true,accepted:true,transport:'ws',page:'index.html',
                        sessionid:'qa-stage',applied_revision:17,conn:'connected',muted:false,output_local_muted:false,
                        viewport:{visible:true,width:innerWidth,height:innerHeight},
                        video:{presented:true,width:1280,height:720,last_frame_age_ms:80}};
                    window.ShowAgent={status:()=>window.report};
                    </script>"""+STAGE_PLAYER)
            await show.context.route('**/kunyu/index.html?show_control=1&director_screen=1',screen)
            primary=page.locator('#guideNext')
            button=page.locator('#localStageButton')
            frame=page.locator('#localStage')
            await expect(button).to_be_hidden()
            show.disconnected=True
            await page.evaluate('KunyuRehearsal.freshState()')
            await show.click('#guideDetailTitle')
            await show.click('#guideFinish')
            await expect(primary).to_have_text('在本页打开画面')
            await expect(button).to_be_hidden()
            await show.click('#guideNext','在本页打开画面')
            await expect(frame).to_be_visible()
            await expect(page.frame_locator('#localStage').locator('title')).to_be_attached()
            await expect(primary).to_have_text('重连本机画面')
            self.assertEqual(len(opened),1)
            self.assertEqual(show.writes,[])
            show.disconnected=False
            async def update(change):
                await frame.evaluate('(f,patch)=>Object.assign(f.contentWindow.report,patch)',change)
                await page.evaluate('KunyuRehearsal.freshState()')
            signalling=re.compile(r'^(正在连接播控…|刷新播控状态)$')
            for invalid,label in [({},'刷新大屏状态'),(dict(role='stage',viewer=False,accepted=False),signalling),
                                  (dict(accepted=True,transport='poll'),signalling),
                                  (dict(transport='ws',sessionid='other'),'刷新画面状态'),
                                  (dict(sessionid='qa-stage',applied_revision=16),'刷新画面状态'),
                                  (dict(applied_revision=17,viewport=dict(visible=False,width=320,height=180)),'刷新画面状态'),
                                  (dict(viewport=dict(visible=True,width=320,height=180),video=dict(presented=False)),'刷新画面状态')]:
                await update(invalid)
                await expect(page.locator('#guideStage')).to_have_text('本机画面：未确认')
                await expect(primary).to_have_text(label)
                self.assertEqual(show.writes,[])
            await update(dict(video=dict(presented=True,width=1280,height=720,last_frame_age_ms=50),muted=True))
            await expect(primary).to_have_text('核对本机声音')
            # Neither a paused #audio with muted=false, a dead track nor an
            # unpaused but frozen media clock can unlock Start.
            await frame.evaluate('f=>{f.contentWindow.playback.stopped=true;f.contentWindow.testTrack.enabled=false}')
            await update(dict(muted=False))
            await expect(primary).to_have_text('核对本机声音')
            await frame.evaluate('f=>{f.contentWindow.testTrack.enabled=true}')
            await update({})
            await expect(primary).to_have_text('正在核对本机声音…')
            await frame.evaluate('''f=>{
              const w=f.contentWindow;
              w.playback.stopped=false;w.playback.paused=true;
              w.document.getElementById('btnAudio').hidden=false;
              w.__kunyuViewerAudio={owner:false,override:false};
            }''')
            await update({})
            await expect(primary).to_have_text('核对本机声音')
            await expect(page.locator('#guideStatus')).to_contain_text('其他页面')
            await frame.evaluate('f=>{f.contentWindow.__kunyuViewerAudio.owner=true}')
            await update({})
            await expect(primary).to_have_text('开启本机声音')
            self.assertEqual(await frame.evaluate('f=>f.contentWindow.playback.clicks'),0)
            await show.click('#guideNext','开启本机声音')
            self.assertEqual(await frame.evaluate('f=>f.contentWindow.playback.clicks'),1)
            self.assertEqual(show.writes,[])
            await expect(page.locator('#guideStage')).to_have_text('本机画面：已确认')
            await expect(primary).to_have_text('试听本机声音')
            # A browser may pause only the audio element without showing the
            # stage's autoplay button. Recovery is local and gesture-only.
            warm_count=show.warm_count
            await frame.evaluate('''f=>{
              const w=f.contentWindow,a=w.document.getElementById('audio');
              w.playback.paused=true;w.playback.plays=0;
              a.volume=0;
              a.play=async()=>{if(++w.playback.plays===1)throw Error('blocked');w.playback.paused=false;};
            }''')
            await update({})
            await expect(primary).to_have_text('核对本机声音')
            await expect(page.locator('#guideStatus')).to_contain_text('音量')
            await frame.evaluate("f=>f.contentDocument.getElementById('audio').volume=.4")
            await update(dict(server_muted=True))
            await expect(primary).to_have_text('核对本机声音')
            await update(dict(server_muted=False))
            await expect(primary).to_have_text('继续播放声音')
            await expect(primary).to_be_enabled()
            await primary.focus()
            await page.keyboard.down('Space')
            await frame.evaluate("f=>f.contentWindow.testTrack={readyState:'live',enabled:true,muted:false}")
            await page.keyboard.up('Space')
            await update({})
            await expect(primary).to_have_text('继续播放声音')
            await primary.evaluate('b=>b.click()')
            await expect(primary).to_have_text('继续播放声音')
            self.assertEqual(await frame.evaluate('f=>f.contentWindow.playback.plays'),0)
            await show.click('#guideNext','继续播放声音')
            await expect(page.locator('#guideStatus')).to_contain_text('声音未恢复')
            await show.click('#guideNext','继续播放声音')
            await expect(primary).to_have_text('试听本机声音')
            self.assertEqual(await frame.evaluate('f=>f.contentWindow.playback.plays'),2)
            await frame.evaluate("f=>f.contentWindow.testTrack.readyState='ended'")
            await update({})
            await expect(page.locator('#guideStatus')).to_contain_text('音轨已断开')
            await show.click('#guideNext','核对本机声音')
            self.assertEqual(await frame.evaluate('f=>f.contentWindow.playback.plays'),2)
            self.assertEqual(await frame.evaluate("f=>f.contentDocument.getElementById('audio').volume"),.4)
            self.assertEqual(show.warm_count,warm_count)
            self.assertEqual(show.writes,[])
            await frame.evaluate("f=>f.contentWindow.testTrack={readyState:'live',enabled:true,muted:false}")
            await update({})
            await expect(primary).to_have_text('试听本机声音')
            await page.evaluate(MOCK_SAMPLE)
            await show.click('#guideNext','试听本机声音')
            await expect(primary).to_have_text('停止本机试听')
            await expect(page.locator('#guideOpeningSkip')).to_be_hidden()
            await page.evaluate('sampleClips[0].end()')  # A bare ended event is not a trial.
            await expect(primary).to_have_text('重试本机试听')
            await expect(page.locator('#guideOpeningSkip')).to_be_visible()
            await show.click('#guideNext','重试本机试听')
            await page.evaluate("sampleClips[1].advance(0.23);sampleClips[1].end()")
            await expect(primary).to_contain_text('开始会议')
            await expect(page.locator('#guideOpeningSkip')).to_be_hidden()
            await expect(page.locator('dialog[open]')).to_have_count(0)
            self.assertEqual(show.writes,[])
            await expect(page.locator('#guideSurface')).to_be_hidden()
            # A local native pause is not a disconnect. Resume requires the
            # same stage, session and live video track, plus a fresh gesture.
            await frame.evaluate('''f=>{
              const w=f.contentWindow,v=w.document.createElement('video');
              w.document.body.append(v);v.id='video';
              w.clip={count:0,paused:true,enabled:false,readyState:'live',muted:false};
              Object.defineProperties(v,{
                srcObject:{value:{getVideoTracks:()=>[w.clip]}},paused:{get:()=>w.clip.paused},
                readyState:{value:4},videoWidth:{value:1280},videoHeight:{value:720}
              });
              v.play=async()=>{
                if(++w.clip.count===1)throw new Error('local playback blocked');
                w.clip.paused=w.report.video.paused=false;w.report.video.presented=true;
              };
            }''')
            await update(dict(video=dict(paused=True,presented=False,width=1280,height=720,last_frame_age_ms=None)))
            await expect(primary).to_have_text('刷新画面状态')
            await frame.evaluate('f=>f.contentWindow.clip.enabled=true')
            await update(dict(sessionid='other'))
            await expect(primary).to_have_text('刷新画面状态')
            await update(dict(sessionid='qa-stage'))
            await expect(primary).to_have_text('继续播放')
            self.assertEqual(await frame.evaluate('f=>f.contentWindow.clip.count'),0)
            await show.click('#guideNext','继续播放')
            await expect(page.locator('#guideStatus')).to_have_text('播放未恢复，请重试。')
            await show.click('#guideNext','继续播放')
            self.assertEqual(await frame.evaluate('f=>f.contentWindow.clip.count'),2)
            self.assertEqual(show.writes,[])
            await expect(primary).not_to_contain_text('开始会议')
            await update(dict(video=dict(paused=False,presented=True,width=1280,height=720,last_frame_age_ms=30)))
            await expect(primary).to_contain_text('开始会议')
            if not await page.locator('#guideAdvanced').is_visible():await show.click('#guideDetailTitle')
            for label in ['打开完整编导台','返回开会']:
                await show.click('#guideAdvanced',label)
                await expect(frame).to_be_visible()
                rect=await frame.bounding_box()
                self.assertGreater(rect['width'],200)
                self.assertAlmostEqual(rect['height'],rect['width']*9/16,delta=1)
            self.assertEqual(len(opened),1)
            await show.click('#guideNext','开始会议')
            await expect(page.locator('dialog[open]')).to_contain_text('本机')
            await show.click('dialog[open] [data-a=no]')
            await show.click('#localStageButton','关闭本机屏')
            await expect(frame).to_have_count(0)
            await expect(primary).not_to_contain_text('开始会议')
            show.disconnected=True
            await page.evaluate('KunyuRehearsal.freshState()')
            await expect(primary).to_have_text('在本页打开画面')
            self.assertEqual(show.writes,[])
        await self.matrix(check,saved=True,owner='me',fault='healthy',sizes=[(320,640),(1366,768)])

    async def test_open_screen_shows_waiting_then_verifies_the_current_picture(self):
        async def check(show, page):
            unacknowledged = True
            original = show.state
            def state():
                s = original()
                if unacknowledged:
                    s['stage']['applied_revision'] = s['revision'] - 1
                return s
            show.state = state
            show.disconnected = True
            opened = 0
            async def fake_stage(route):
                nonlocal opened
                opened += 1
                await route.fulfill(content_type='text/html; charset=utf-8',
                    body='<meta charset=utf-8><title>隔离观众屏占位</title>')
            await show.context.route('**/kunyu/index.html', fake_stage)
            await page.evaluate('KunyuRehearsal.freshState()')
            await show.click('#guideDetails summary')
            await show.click('#guideFinish', '结束彩排')
            await expect(page.locator('#guideStage')).to_have_text('观众画面：未确认')
            await expect(page.locator('#directorGuide :is(video,canvas,img):visible')).to_have_count(0)
            primary = page.locator('#guideNext')

            await expect(primary).to_have_text('在本页打开画面')
            await show.click('#guideDetailTitle')
            await page.evaluate('''()=>{window.realOpening=window.open;window.open=()=>null;}''')
            await show.click('#guideRemote','另开投屏窗口')
            await expect(page.locator('#guideStatus')).to_contain_text('允许弹窗')
            self.assertEqual(opened, 0)
            self.assertEqual(show.writes, [])
            await page.evaluate('''()=>{window.open=window.realOpening;}''')

            async with page.expect_popup() as notice:
                await show.click('#guideRemote','另开投屏窗口')
            popup = await notice.value
            await popup.wait_for_url(BASE+'/index.html')
            self.assertEqual(opened, 1)
            await expect(primary).to_have_text('核对大屏状态')
            await expect(page.locator('#guideStatus')).to_contain_text('画面还未确认')
            await expect(page.locator('#guideStage')).to_have_text('观众画面：未确认')
            await popup.close()
            await page.bring_to_front()

            show.disconnected = False
            await show.click('#guideNext','核对大屏状态')
            await expect(page.locator('#guideStage')).to_have_text('观众画面：未确认')
            await expect(primary).not_to_contain_text('开始会议')
            unacknowledged = False
            await page.evaluate('KunyuRehearsal.freshState()')
            await expect(page.locator('#guideStage')).to_have_text('观众画面：已确认')
            await expect(primary).to_have_text('开始会议')
            self.assertEqual(show.writes, [])
        await self.matrix(check, owner='me', saved=True, fault='healthy',
                          sizes=[(1366,768),(1093,614),(320,640),(390,844)])

    async def test_local_rehearsal_from_shared_entry(self):
        async def walk(show, page):
            await expect(page.locator('#guideMode')).to_contain_text('演练中')
            await expect(page.locator('#guideTitle')).to_have_text('正式开场')
            await expect(page.locator('#guideFollowing')).to_contain_text('领导致辞')
            await expect(page.locator('#rbStageOpen:visible,#rbAcquire:visible,#take:visible,dialog[open]')).to_have_count(0)
            await expect(page.locator('#directorGuide .primary:visible')).to_have_count(1)
            primary = page.locator('#guideNext')
            await expect(primary).to_have_text('试听示例台词')
            await expect(page.locator('#guideEdit')).to_be_visible()
            async def existing_editor(route):
                self.assertEqual(route.request.frame.parent_frame,page.main_frame)
                await route.fulfill(content_type='text/html',body='<title>编排本场会议</title>')
            await page.route('**/kickoff.html?desk=1&theme=*',existing_editor)
            await show.click('#guideEdit','准备本场节目单')
            await expect(page.locator('dialog[open] iframe')).to_be_visible()
            compact=page.viewport_size['width']<=700
            feedback=page.locator('#compactDeskStatus' if compact else '#planDeskHint')
            await expect(feedback).to_contain_text('先把示例改成本场内容' if compact else '示例模板')
            example=await page.evaluate('core.exportPlan(cues)')
            editor=page.frame_locator('#deskFrame').locator('body')
            if compact:
                await editor.evaluate("()=>parent.postMessage({type:'agenda:initialized'},location.origin)")
                await show.click('#saveCompactDesk','保存并返回')
            await editor.evaluate("(e,plan)=>parent.postMessage({type:'agenda:done',plan},location.origin)",example)
            await expect(feedback).to_contain_text('原样示例')
            self.assertEqual(show.writes,[])
            await page.keyboard.press('Escape')
            if compact:
                await show.click('dialog.ma-confirm[open] [data-a=yes]','放弃修改')
            await expect(page.locator('dialog[open]')).to_have_count(0)
            await self.preview_example(show,page)
            await expect(primary).to_have_text('试听本段台词')
            self.assertTrue(await primary.evaluate("""e => {
              const {left, top, width, height, bottom, right} = e.getBoundingClientRect();
              return left >= 0 && top >= 0 && height >= 44 && bottom <= innerHeight + 1 &&
                right <= innerWidth + 1 && document.documentElement.scrollWidth <= innerWidth + 1 &&
                document.elementFromPoint(left + width/2, top + height/2) === e;
            }"""))
            await show.click('#guideDetails summary')
            if self.engine == 'firefox':
                await page.evaluate(MOCK_SAMPLE)
            await show.click('#guideAudio', '试听样音')
            if self.engine == 'firefox':
                await page.evaluate('window.sampleClips[0].advance(0.25)')
            await expect(page.locator('#guideAudioState')).to_contain_text('仅本机播放')
            await show.click('#guideSkip','跳过试听')
            await show.click('#guideNext', '预览：')
            await expect(page.locator('#guideAudio')).to_have_text('试听样音')
            await expect(page.locator('#guideTitle')).to_have_text('领导致辞')
            await show.click('#guideDetails summary')
            await show.click('#guideBack')
            await expect(page.locator('#guideTitle')).to_have_text('正式开场')
            await show.click('#guideDetails summary')
            await show.click('#guideAdvanced', '打开完整编导台')
            await expect(page.locator('#rbAcquire')).to_be_visible()
            await show.click('#guideAdvanced', '返回彩排')
            await expect(primary).to_have_text('试听本段台词')
            self.assertEqual(show.writes, [])
        await self.matrix(walk)

    async def test_desk_entry_is_inside_more_and_reload_returns_to_simple_desk(self):
        for size in ((390, 844), (1366, 768)):
            show = Show(owner='')
            try:
                page = await show.open(self.browser, size)
                advanced = page.locator('#guideAdvanced')
                self.assertEqual(await page.locator('#guideDetails').evaluate('d=>d.open'), False)
                self.assertTrue(await advanced.evaluate('b=>!!b.closest("details")'))
                await expect(advanced).to_be_hidden()
                await show.click('#guideDetailTitle')
                await expect(advanced).to_have_text('打开完整编导台')
                await show.click('#guideAdvanced')
                await expect(page.locator('#studioLayout')).to_be_visible()
                await expect(page.locator('#rbLease')).to_have_text('已接管')
                self.assertIn(('POST', 'api/show/command', 'lease_acquire'), show.writes)
                await page.reload()
                await show.settled()
                self.assertEqual(await page.evaluate('document.body.dataset.guide||""'), 'local')
                await expect(page.locator('#directorGuide')).to_be_visible()
                await expect(page.locator('#studioLayout')).to_be_hidden()
                await expect(page.locator('#guideDetails')).to_have_js_property('open', False)
                await expect(page.locator('#guideAdvanced')).to_be_hidden()
                # 只有显式的 ?workspace=full 才直接进入专业台，刷新后仍是专业台。
                await page.goto(ENTRY + '&workspace=full')
                await show.settled()
                self.assertEqual(await page.evaluate('document.body.dataset.guide||""'), '')
                await expect(page.locator('#studioLayout')).to_be_visible()
                await expect(page.locator('#rbLease')).to_have_text(re.compile('已接管|别人在控制'))
                await page.reload()
                await show.settled()
                self.assertEqual(await page.evaluate('document.body.dataset.guide||""'), '')
                await expect(page.locator('#studioLayout')).to_be_visible()
                self.assertEqual(show.errors, [])
            finally:
                show.release.set(); show.allow_opening.set()
                if hasattr(show, 'context'):
                    await show.context.close()

    async def test_guide_entry_keeps_the_rundown_folded(self):
        # Reopened #656: 打开完整编导台 must not expand the rundown the reload folds.
        for size in ((390, 844), (1440, 900)):
            show = Show(owner='')
            try:
                page = await show.open(self.browser, size)

                async def layout():
                    return await page.evaluate("""() => ({
                      open: document.getElementById('rundownFold').open,
                      height: document.documentElement.scrollHeight})""")

                narrow = size[0] <= 760
                initial = await layout()
                self.assertEqual(initial['open'], not narrow, f'initial fold at {size}')
                await show.click('#guideDetailTitle')
                await show.click('#guideAdvanced', '打开完整编导台')
                await expect(page.locator('#studioLayout')).to_be_visible()
                await asyncio.sleep(0.2)
                entered = await layout()
                self.assertEqual(entered['open'], not narrow, f'guide entry fold at {size}')
                if narrow:
                    self.assertLessEqual(entered['height'], 1300, f'first screen at {size}')
                await page.reload()
                await show.settled()
                self.assertEqual(await page.evaluate('document.body.dataset.guide||""'), 'local')
                await show.click('#guideDetailTitle')
                await show.click('#guideAdvanced', '打开完整编导台')
                await expect(page.locator('#studioLayout')).to_be_visible()
                await asyncio.sleep(0.2)
                reloaded = await layout()
                self.assertEqual(reloaded['open'], entered['open'], f'reload fold at {size}')
                self.assertLessEqual(abs(reloaded['height'] - entered['height']), 2, f'entry equals reload at {size}')
                if narrow:
                    await page.locator('#rundownFoldTitle').click()
                    expanded = await layout()
                    self.assertTrue(expanded['open'])
                    self.assertGreater(expanded['height'], reloaded['height'])
                    await page.locator('#rundownFoldTitle').click()
                    self.assertFalse((await layout())['open'])
                self.assertEqual(show.errors, [])
            finally:
                show.release.set(); show.allow_opening.set()
                if hasattr(show, 'context'):
                    await show.context.close()

    async def preview_example(self,show,page):
        incoming=asyncio.Event()
        line=await page.locator('#guideScript').text_content()
        async def speech(route):
            self.assertEqual(route.request.post_data_json,dict(text=line))
            incoming.set()
            await show.release.wait()
            await route.fulfill(status=503)
        await page.route('**/kunyu/api/tts/preview',speech)
        await expect(page.locator('#directorGuide .primary:visible')).to_have_count(1)
        await show.click('#guideNext','试听示例台词')
        await asyncio.wait_for(incoming.wait(),5)
        await show.click('#guideNext','停止试听')
        show.release.set()

    async def test_sample_requires_media_progress_and_recovers_from_errors(self):
        async def check(show, page):
            await page.evaluate(MOCK_SAMPLE)
            await self.preview_example(show,page)
            await show.click('#guideDetails summary')
            audio, status = page.locator('#guideAudio'), page.locator('#guideAudioState')
            await show.click('#guideAudio', '试听样音')
            await expect(status).to_have_text('正在加载样音…')
            await page.evaluate('window.sampleClips[0].advance(0.016)')
            await expect(status).to_have_text('正在加载样音…')
            await page.evaluate('window.sampleClips[0].fail()')
            await expect(audio).to_have_text('重新试听')
            await expect(status).to_contain_text('样音未能播放')
            await expect(page.locator('#guideNext')).to_be_enabled()

            await show.click('#guideAudio', '重新试听')
            await expect(status).to_have_text('正在加载样音…')
            await page.evaluate('window.sampleClips[1].advance(0.25)')
            await expect(status).to_contain_text('仅本机播放')
            await page.evaluate('window.sampleClips[1].fail()')
            await expect(audio).to_have_text('重新试听')
            await expect(status).to_contain_text('样音未能播放')

            await show.click('#guideAudio', '重新试听')
            await page.evaluate('window.sampleClips[0].fail()')
            await expect(status).to_have_text('正在加载样音…')
            await expect(audio).to_have_text('重新试听', timeout=7000)
            await expect(status).to_contain_text('没有播放进度')
            await show.click('#guideSkip','跳过试听')
            await show.click('#guideNext', '预览：')
            await expect(page.locator('#guideAudio')).to_have_text('试听样音')
            await expect(page.locator('#guideTitle')).to_have_text('领导致辞')
            self.assertEqual(show.writes, [])
        await self.matrix(check)

    async def test_saved_plan_skip_zero_and_explicit_control_only(self):
        async def ready(show, page):
            await expect(page.locator('#guideTitle')).to_have_text('开场致辞')
            await expect(page.locator('#guideFollowing')).to_contain_text('季度回顾')
            await expect(page.locator('#guideMode')).to_have_text('演练中')
            await show.click('#guideSkip','跳过试听')
            await show.click('#guideNext', '预览：季度回顾')
            await expect(page.locator('#guideTitle')).to_have_text('季度回顾')
            await show.click('#guideSkip','跳过试听')
            await show.click('#guideNext', '预览：')
            await expect(page.locator('#guideTitle')).to_have_text('总结与闭幕')
            await show.click('#guideSkip','跳过试听')
            await show.click('#guideNext', '结束彩排')
            await expect(page.locator('#guideTitle')).to_have_text('开场致辞')
            await expect(page.locator('#guidePosition')).to_contain_text('开场环节')
            await expect(page.locator('#guideNext')).to_have_text('接管播控')
            await expect(page.locator('#guideStatus')).to_contain_text('另一位编导正在控制')
            self.assertEqual(show.writes, [])
            show.owner = None
            show.rev += 1
            await expect(page.locator('#guideNext')).to_have_text('在本页打开画面', timeout=7000)
            self.assertEqual(show.writes, [('POST', 'api/show/command', 'lease_acquire')])
            # A delayed stage must not spend the old permission during local rehearsal.
            await show.click('#guideDetails summary')
            await show.click('#guideRehearse', '返回本机彩排')
            await expect(page.locator('#guideMode')).to_contain_text('演练中')
            show.stage_online = True
            await page.evaluate("KunyuRehearsal.freshState()")
            await page.evaluate("KunyuRehearsal.freshState()")
            self.assertEqual(show.writes, [('POST', 'api/show/command', 'lease_acquire')])
        await self.matrix(ready, saved=True)

    async def test_saved_plan_starts_in_local_rehearsal_without_host_link(self):
        async def output(show, page):
            await expect(page.locator('#guideTitle')).to_have_text('开场致辞')
            await expect(page.locator('#guideMode')).to_have_text('演练中')
            await expect(page.locator('#guideNext')).to_have_text('试听本段台词')
            await show.click('#guideDetails summary')
            await show.click('#guideFinish', '结束彩排')
            await expect(page.locator('#guideMode')).to_have_text('开会准备')
            await expect(page.locator('#guideNext')).to_have_text('开始会议')
            await expect(page.locator('a[href*="host.html"]:visible')).to_have_count(0)
            await expect(page.locator('#guideAudio')).to_be_hidden()
            await expect(page.locator('#guideSurfaceTag')).to_have_text('计划画面 · 待切换')
            await expect(page.locator('#guideSurfaceTag')).to_be_visible()
            await expect(page.locator('#guideSurface')).to_be_visible()
            await expect(page.locator('#guideScript')).to_have_text('开场致辞串词')
            await expect(page.locator('#guideScript')).to_be_visible()
            self.assertTrue(await page.locator('#guideNext').evaluate('''e=>{
                const r=e.getBoundingClientRect();
                return r.bottom<=innerHeight+1 && (innerWidth>=900 ? !!e.closest('.dg-head') : r.bottom>=innerHeight-28);
            }'''))
            show.output_muted = True
            await page.evaluate("KunyuRehearsal.freshState()")
            await expect(page.locator('#guideNext')).to_have_text('刷新大屏声音状态')
            self.assertEqual(show.writes, [])
        await self.matrix(output, owner='me', saved=True, fault='healthy')

    async def test_ready_desk_shows_planned_picture_and_script_at_desktop_and_mobile(self):
        async def check(show, page):
            await show.click('#guideDetails summary')
            await show.click('#guideFinish', '结束彩排')
            await expect(page.locator('#guideMode')).to_have_text('开会准备')
            await expect(page.locator('#guideScript')).to_have_text('开场致辞串词')
            await expect(page.locator('#guideScript')).to_be_visible()
            await expect(page.locator('#guideSurface')).to_be_visible()
            await expect(page.locator('#guideSurfaceTag')).to_have_text('计划画面 · 待切换')
            await expect(page.locator('#guideSurfaceTag')).to_be_visible()
            width = page.viewport_size['width']
            await expect(page.locator('#guideArt')).to_be_visible()
            layout = await page.evaluate("""() => {
              const main = document.querySelector('#directorGuide .dg-main');
              const stage = document.querySelector('#directorGuide .dg-stage').getBoundingClientRect();
              const copy = document.querySelector('#directorGuide .dg-copy').getBoundingClientRect();
              const primary = document.querySelector('#guideNext').getBoundingClientRect();
              return {
                display: getComputedStyle(main).display,
                stageLeft: stage.left, stageTop: stage.top, stageWidth: stage.width,
                copyLeft: copy.left, copyTop: copy.top,
                primaryBottom: primary.bottom, primaryTop: primary.top,
                overflow: document.documentElement.scrollWidth - innerWidth,
                height: innerHeight
              };
            }""")
            if width >= 900:
                self.assertEqual(layout['display'], 'grid')
                self.assertLess(layout['stageLeft'], layout['copyLeft'])
                self.assertAlmostEqual(layout['stageTop'], layout['copyTop'], delta=2)
            else:
                self.assertEqual(layout['display'], 'block')
                self.assertLessEqual(layout['stageWidth'], width)
            self.assertLessEqual(layout['overflow'], 1, layout)
            self.assertGreaterEqual(layout['primaryTop'], 0, layout)
            self.assertLessEqual(layout['primaryBottom'], layout['height'] + 1, layout)
            self.assertEqual(show.writes, [])
        await self.matrix(check, owner='me', saved=True, fault='healthy',
                          sizes=[(390, 844), (1440, 900)])

    async def test_tts_service_unavailable_is_actionable_and_distinct_from_mismatch(self):
        async def check(show, page):
            primary = page.locator('#guideNext')
            status = page.locator('#guideStatus')
            # #922：音色库/TTS 不可达明确提示依赖故障与下一步，不误报主持设置。
            await expect(primary).to_have_text('重试核对开场')
            await expect(status).to_contain_text('语音合成（TTS）服务不可用')
            await expect(status).to_contain_text('8002')
            await expect(status).to_contain_text('服务监控')
            await expect(status).not_to_contain_text('检查主持设置')
            await expect(page.locator('#guideStage')).to_contain_text('观众画面：已确认')
            self.assertEqual(show.writes, [])
            # 真正的显式音色不一致仍走既有 host_changed 文案（#921 不回归）。
            show.voice_reason = 'host_changed'
            await show.click('#guideNext', '重试核对开场')
            await expect(primary).to_have_text('开始会议')
            await expect(primary).to_be_disabled()
            await expect(status).to_contain_text('形象或音色')
            self.assertEqual(show.writes, [])
            # TTS 恢复后重新核对，开场预检回到可开会。
            show.voice_reason = ''
            show.rev += 1
            await page.evaluate('KunyuRehearsal.freshState()')
            await expect(primary).to_have_text('开始会议', timeout=8000)
            await expect(primary).to_be_enabled()
            await expect(status).not_to_contain_text('语音合成（TTS）服务不可用')
            self.assertEqual(show.writes, [])
        await self.matrix(check, owner='me', saved=True, fault='healthy',
                          voice_reason='voice_service_unavailable',
                          sizes=[(390, 844), (1366, 768)])

    async def test_render_degraded_ready_requires_voice_only_and_recovers(self):
        degraded = {"ok": False, "degraded": True, "audio_only": True,
                    "error": "render failed: Connection refused", "probe_healthy": False}
        async def check(show, page):
            if await page.locator('#guideMode').inner_text() != '开会准备':
                await show.click('#guideDetails summary')
                await show.click('#guideFinish')
            await expect(page.locator('#guideMode')).to_have_text('开会准备')
            warning = page.locator('#guideRenderWarning')
            await expect(warning).to_be_visible()
            await expect(warning).to_contain_text('人物画面已降级为仅语音')
            await expect(warning).to_contain_text('请检查渲染服务后重试')
            await expect(page.locator('#guideStage')).to_have_text('人物画面：不可用（仅语音兜底）')
            await expect(page.locator('#guideNext')).to_have_text('仅语音继续')
            await expect(page.locator('#guideStatus')).to_contain_text('渲染服务不可用')
            await expect(page.locator('#guideStatus')).not_to_contain_text('语音合成')
            await expect(page.locator('#guideStatus')).not_to_contain_text('检查主持设置')
            await expect(page.locator('#guideNextHint')).to_contain_text('仅语音继续')
            self.assertEqual(show.writes, [])
            await show.click('#guideNext', '仅语音继续')
            dialog = page.locator('dialog[open]')
            await expect(dialog).to_contain_text('仅语音方式开会')
            await show.click('dialog[open] [data-a=no]')
            self.assertEqual(show.writes, [])
            # 渲染恢复后，提示消失、主按钮回到正常开始会议。
            show.render = None
            await page.evaluate('KunyuRehearsal.freshState()')
            await expect(warning).to_be_hidden()
            await expect(page.locator('#guideNext')).to_have_text('开始会议')
            await expect(page.locator('#guideStage')).to_contain_text('观众画面：')
            await expect(page.locator('#guideStage')).not_to_contain_text('不可用')
            await expect(page.locator('#guideStatus')).not_to_contain_text('渲染服务不可用')
        await self.matrix(check, owner='me', saved=True, fault='healthy', render=degraded,
                          sizes=[(390, 844), (1366, 768)])

    async def test_live_render_degraded_does_not_claim_on_air_picture(self):
        degraded = {"ok": False, "degraded": True, "audio_only": True,
                    "error": "render failed: Connection refused", "probe_healthy": False}
        async def check(show, page):
            show.release.set()
            await expect(page.locator('#guideMode')).to_have_text('会议进行中')
            warning = page.locator('#guideRenderWarning')
            await expect(warning).to_be_visible()
            await expect(warning).to_contain_text('人物画面已降级为仅语音')
            await expect(page.locator('#guideStage')).to_have_text('人物画面：不可用（仅语音兜底）')
            await expect(page.locator('#guideVoiceState')).to_contain_text('仅语音')
            await expect(page.locator('#guideSurfaceTag')).to_have_text('当前环节 · 仅语音（画面不可用）')
            body = await page.locator('#directorGuide').inner_text()
            self.assertNotIn('观众画面：已确认', body)
            self.assertNotIn('当前环节 · 已上屏', body)
            # 仅渲染降级才触发该提示；恢复后回到正常的已上屏文案。
            show.render = None
            await page.evaluate('KunyuRehearsal.freshState()')
            await expect(warning).to_be_hidden()
            await expect(page.locator('#guideStage')).to_have_text('观众画面：已确认')
            await expect(page.locator('#guideSurfaceTag')).to_have_text('当前环节 · 已上屏')
        await self.matrix(check, owner='me', saved=True, live=True, render=degraded,
                          sizes=[(1366, 768)])

    async def test_live_tts_failure_blocks_advance_and_retry_recovers(self):
        error = "开场音色不可用，本句未播。请检查音色后再播。"
        async def check(show, page):
            original = show.state
            def state():
                s = original()
                s['avatar']['speaking'] = show.speaking
                return s
            show.state = state
            show.release.set()
            await page.evaluate('KunyuRehearsal.freshState()')
            await expect(page.locator('#guideMode')).to_have_text('会议进行中')
            await expect(page.locator('#guideNext')).to_have_text('下一步：季度回顾')
            # 服务端已确认本句未播（500/开场音色不可用）：页面立即走失败路径。
            show.tts_error = error
            show.speech = dict(ok=False, degraded=True, error=error, silent=False)
            await page.evaluate('KunyuRehearsal.freshState()')
            warning = page.locator('#guideSpeechWarning')
            await expect(warning).to_be_visible(timeout=8000)
            await expect(warning).to_contain_text('语音合成失败，本句未播')
            await expect(warning).to_contain_text('当前现场无声')
            await expect(page.locator('#guideRenderWarning')).to_be_hidden()
            await expect(page.locator('#guideNext')).to_have_text('重试本句')
            await expect(page.locator('#guideSurfaceTag')).to_have_text('当前环节 · 语音失败（未播报）')
            await expect(page.locator('#guideVoiceState')).to_have_text('语音合成失败 · 当前无声')
            await expect(page.locator('#guideStage')).to_contain_text('语音异常')
            await expect(page.locator('#guideStatus')).to_contain_text('本句未播')
            await expect(page.locator('#guideSpeechContinue')).to_be_visible()
            await expect(page.locator('#guideSpeechRetry')).to_be_enabled()
            body = await page.locator('#directorGuide').inner_text()
            self.assertNotIn('当前环节 · 已上屏', body)
            self.assertNotIn('下一步：季度回顾', body)
            self.assertEqual(show.host_speaks, [])
            self.assertEqual(show.writes, [])
            # 重试本句：通过既有 /api/host/speak 重播当前环节台词，不切议程/画面。
            show.recover_on_speak = True
            await show.click('#guideNext', '重试本句')
            for _ in range(60):
                if show.host_speaks: break
                await asyncio.sleep(0.1)
            self.assertEqual(show.host_speaks[-1], {
                'text': '开场致辞串词', 'kind': 'manual', 'interrupt': True,
                'retry': True})
            await expect(warning).to_be_hidden(timeout=8000)
            await expect(page.locator('#guideNext')).to_contain_text('正在播报')
            show.speaking = False
            await expect(page.locator('#guideNext')).to_have_text('下一步：季度回顾', timeout=8000)
            await expect(page.locator('#guideVoiceState')).to_contain_text('会场未静音')
            await expect(page.locator('#guideStage')).not_to_contain_text('语音异常')
            await expect(page.locator('#guideSurfaceTag')).to_have_text('当前环节 · 已上屏')
            self.assertIn(('POST', 'api/host/speak', ''), show.writes)
        await self.matrix(check, owner='me', saved=True, live=True, sizes=[(1366, 768)])

    async def test_live_tts_silent_requires_confirmation_to_continue(self):
        error = "语音只输出了静音"
        async def check(show, page):
            show.release.set()
            await page.evaluate('KunyuRehearsal.freshState()')
            await expect(page.locator('#guideNext')).to_have_text('下一步：季度回顾')
            show.tts_error = error
            show.speech = dict(ok=False, degraded=True, error=error, silent=True)
            await page.evaluate('KunyuRehearsal.freshState()')
            warning = page.locator('#guideSpeechWarning')
            await expect(warning).to_be_visible(timeout=8000)
            await expect(warning).to_contain_text('语音只输出了静音，本句未播')
            await expect(page.locator('#guideNext')).to_have_text('重试本句')
            await expect(page.locator('#guideRenderWarning')).to_be_hidden()
            cont = page.locator('#guideSpeechContinue')
            await expect(cont).to_be_visible()
            await expect(cont).to_have_text('仍要继续下一项')
            # 取消继续：不写议程、不切环节，仍在失败提示与“重试本句”。
            await cont.click()
            dialog = page.locator('dialog[open]')
            await expect(dialog).to_contain_text('仍要继续下一项：季度回顾？')
            await expect(dialog).to_contain_text('不会补播本句')
            await show.click('dialog[open] [data-a=no]')
            self.assertEqual(show.writes, [])
            await expect(page.locator('#guideNext')).to_have_text('重试本句')
            # 显式确认后才允许继续；TTS 仍失败时下一项继续如实提示、不假装正常。
            await cont.click()
            await expect(dialog).to_contain_text('仍要继续下一项：季度回顾？')
            await show.click('dialog[open] [data-a=yes]')
            await expect(page.locator('#guideTitle')).to_have_text('季度回顾', timeout=8000)
            await expect(warning).to_be_visible()
            await expect(page.locator('#guideNext')).to_have_text('重试本句')
            self.assertEqual(show.writes, [('POST', ADVANCE, '')])
        await self.matrix(check, owner='me', saved=True, live=True, sizes=[(1366, 768)])

    async def test_rundown_list_previews_cues_without_stage_writes(self):
        async def check(show, page):
            rows = page.locator('#guideRundown button[data-guide-cue]')
            await expect(rows).to_have_count(3)
            await expect(rows.nth(0)).to_contain_text('01')
            await expect(rows.nth(0)).to_contain_text('开场致辞')
            await expect(rows.nth(0)).to_contain_text('5 分钟')
            await expect(rows.nth(1)).to_contain_text('02')
            await expect(rows.nth(1)).to_contain_text('季度回顾')
            await expect(rows.nth(1)).to_contain_text('15 分钟')
            await expect(rows.nth(2)).to_contain_text('03')
            await expect(rows.nth(2)).to_contain_text('总结与闭幕')
            await expect(rows.nth(2)).to_contain_text('5 分钟')
            await expect(rows.nth(0)).to_have_attribute('aria-current', 'step')
            await expect(page.locator('#directorGuide .primary:visible')).to_have_count(1)
            self.assertEqual(await page.locator('#directorGuide [role="tab"]:visible').count(), 0)

            # Local preview: clicking a cue previews it on the right and moves the highlight.
            await show.click('#guideRundown button[data-guide-cue="review"]')
            await expect(page.locator('#guideTitle')).to_have_text('季度回顾')
            await expect(page.locator('#guideScript')).to_have_text('季度回顾串词')
            await expect(rows.nth(1)).to_have_attribute('aria-current', 'step')
            await expect(rows.nth(0)).not_to_have_attribute('aria-current', 'step')
            await expect(rows.nth(0)).to_have_class(re.compile(r'\bis-done\b'))
            await expect(rows.nth(2)).to_have_class(re.compile(r'\bis-next\b'))
            await expect(page.locator('#guidePosition')).to_contain_text('02／03')
            self.assertEqual(show.writes, [])
            await expect(page.locator('#guideNext')).to_contain_text('试听本段台词')
            await show.click('#guideRundown button[data-guide-cue="closing"]')
            await expect(page.locator('#guideTitle')).to_have_text('总结与闭幕')
            await expect(page.locator('#guideScript')).to_have_text('总结与闭幕串词')
            await expect(rows.nth(2)).to_have_attribute('aria-current', 'step')

            layout = await page.evaluate("""() => {
              const list=document.querySelector('#directorGuide .dg-rundown').getBoundingClientRect();
              const content=document.querySelector('#directorGuide .dg-content').getBoundingClientRect();
              const strip=document.querySelector('#guideRundown');
              const card=document.querySelector('#directorGuide .dg-card').getBoundingClientRect();
              const primary=document.querySelector('#guideNext').getBoundingClientRect();
              return {listLeft:list.left,listRight:list.right,listTop:list.top,listBottom:list.bottom,
                contentLeft:content.left,contentTop:content.top,
                direction:getComputedStyle(strip).flexDirection,overflowX:getComputedStyle(strip).overflowX,
                cardLeft:card.left,cardRight:card.right,primaryTop:primary.top,primaryBottom:primary.bottom,
                width:innerWidth,height:innerHeight,overflow:document.documentElement.scrollWidth-innerWidth};
            }""")
            if page.viewport_size['width'] >= 900:
                self.assertLessEqual(layout['listRight'], layout['contentLeft'] + 1, layout)
                self.assertLess(layout['listLeft'], layout['contentLeft'], layout)
                self.assertEqual(layout['direction'], 'column')
            else:
                self.assertLessEqual(layout['listBottom'], layout['contentTop'] + 1, layout)
                self.assertEqual(layout['direction'], 'row')
                self.assertEqual(layout['overflowX'], 'auto')
                self.assertGreaterEqual(layout['listLeft'], layout['cardLeft'] - 1, layout)
                self.assertLessEqual(layout['listRight'], layout['cardRight'] + 1, layout)
            self.assertLessEqual(layout['overflow'], 1, layout)
            self.assertGreaterEqual(layout['primaryTop'], 0, layout)
            self.assertLessEqual(layout['primaryBottom'], layout['height'] + 1, layout)
            for theme in ('dark', 'light'):
                await page.evaluate("t => { document.documentElement.dataset.theme = t; }", theme)
                self.assertLessEqual(await page.evaluate('document.documentElement.scrollWidth - innerWidth'), 1)
            await page.evaluate("document.documentElement.dataset.theme = 'dark'")

            await show.click('#guideRundown button[data-guide-cue="opening"]')
            await expect(page.locator('#guideTitle')).to_have_text('开场致辞')
            # Ready mode: the list still previews privately, with no stage command or plan write.
            await show.click('#guideDetails summary')
            await show.click('#guideFinish', '结束彩排')
            await expect(page.locator('#guideMode')).to_have_text('开会准备')
            await show.click('#guideRundown button[data-guide-cue="review"]')
            await expect(page.locator('#guideTitle')).to_have_text('季度回顾')
            await expect(page.locator('#guideScript')).to_have_text('季度回顾串词')
            await expect(rows.nth(1)).to_have_attribute('aria-current', 'step')
            await expect(page.locator('#guidePosition')).to_contain_text('当前预览')
            await expect(page.locator('#guideSurface')).to_be_visible()
            await expect(page.locator('#directorGuide .primary:visible')).to_have_count(1)
            self.assertEqual(show.writes, [])
            self.assertEqual(show.plan_saves, [])
            for sel in ('#directorGuide #guideNext', '#guideDetails > summary'):
                await expect(page.locator(sel)).to_be_visible()
            await expect(page.locator('#guideInterrupt')).to_be_hidden()
            await expect(page.locator('#guideCaptions')).to_be_hidden()
            await expect(page.locator('#guideStageLink')).to_be_hidden()
        await self.matrix(check, owner='me', saved=True, fault='healthy',
                          sizes=[(390, 844), (1440, 900)])

    async def test_live_rundown_is_read_only_and_follows_current_cue(self):
        async def check(show, page):
            show.release.set()
            rows = page.locator('#guideRundown button[data-guide-cue]')
            await expect(rows).to_have_count(3)
            await expect(page.locator('#guideTitle')).to_have_text('开场致辞')
            await expect(rows.nth(0)).to_have_attribute('aria-current', 'step')
            await expect(rows.nth(0)).to_be_enabled()
            await expect(rows.nth(1)).to_be_disabled()
            await expect(rows.nth(2)).to_be_disabled()
            await page.evaluate("""() => {
              document.querySelector('#guideRundown button[data-guide-cue="review"]').click();
              document.querySelector('#guideRundown button[data-guide-cue="opening"]').click();
            }""")
            await expect(page.locator('#guideTitle')).to_have_text('开场致辞')
            await expect(rows.nth(0)).to_have_attribute('aria-current', 'step')
            self.assertEqual(show.writes, [])
            self.assertEqual(await page.locator('#directorGuide .primary:visible').count(), 1)
            self.assertLessEqual(await page.evaluate('document.documentElement.scrollWidth - innerWidth'), 1)

            await show.click('#guideNext', '下一步：季度回顾')
            await expect(page.locator('#guideTitle')).to_have_text('季度回顾')
            await expect(rows.nth(1)).to_have_attribute('aria-current', 'step')
            await expect(rows.nth(0)).to_have_class(re.compile(r'\bis-done\b'))
            await expect(rows.nth(1)).to_be_enabled()
            await expect(rows.nth(2)).to_be_disabled()
            self.assertEqual(show.writes, [('POST', ADVANCE, '')])
        await self.matrix(check, owner='me', saved=True, live=True,
                          sizes=[(390, 844), (1366, 768)])


    async def test_last_preview_requires_a_separate_click_to_finish_rehearsal(self):
        async def double_activate(show, page):
            primary = page.locator('#guideNext')
            await show.click('#guideSkip','跳过试听')
            await show.click('#guideNext', '预览：季度回顾')
            await show.click('#guideSkip','跳过试听')
            await expect(primary).to_have_text('预览：总结与闭幕')
            await expect(primary).to_be_enabled()
            box = await primary.bounding_box()
            x, y = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
            if page.viewport_size['width'] < 660:
                await page.touchscreen.tap(x, y)
                await page.touchscreen.tap(x, y)
            else:
                await page.mouse.dblclick(x, y, delay=20)
            await expect(page.locator('#guideTitle')).to_have_text('总结与闭幕')
            await expect(page.locator('#guideMode')).to_have_text('演练中')
            await expect(page.locator('#guidePosition')).to_contain_text('第 03／03 项')
            await expect(primary).to_have_text('结束彩排，准备开会')
            await expect(primary).to_be_enabled()
            self.assertEqual(show.writes, [])
            # Separate the deliberate next activation from the native double click.
            await page.wait_for_timeout(550)
            await primary.focus()
            await page.keyboard.press('Enter')
            await expect(page.locator('#guideMode')).to_have_text('开会准备')
            await expect(page.locator('#guideTitle')).to_have_text('开场致辞')
            await expect(page.locator('#guideTitle')).to_be_focused()
            self.assertEqual(show.writes, [])
        last_silent={**PLAN,'cues':[dict(c,content='') if c['id']=='closing' else c for c in PLAN['cues']]}
        await self.matrix(double_activate, owner='me', saved=True, fault='healthy',custom=last_silent)

    async def test_opening_preflight_never_requires_a_healthy_user_to_click_check(self):
        async def check(show,page):
            seen=asyncio.Event()
            reads=[]
            allow=asyncio.Event()
            async def inspect(route):
                req=route.request
                if req.method=='GET' and urlsplit(req.url).path.endswith('/'+START):
                    reads.append(req.url);seen.set()
                    if len(reads)==1:
                        await allow.wait()
                        return await route.fulfill(json={'code':0,'data':{'supported':True,'ready':False,'reason':'stage_unready'}})
                await route.fallback()
            await page.route('**/'+START+'*',inspect)
            await show.click('#guideDetails summary')
            await show.click('#guideFinish','结束彩排')
            try:
                await asyncio.wait_for(seen.wait(),4)
                primary=page.locator('#guideNext')
                await expect(primary).to_have_text('正在核对开场…')
                await expect(primary).to_be_disabled()
                self.assertEqual(show.writes,[])
                await expect(page.locator('dialog[open]')).to_have_count(0)
            finally:allow.set()
            await expect(primary).to_have_text('开始会议',timeout=6000)
            self.assertEqual(len(reads),2)
            await expect(page.locator('dialog[open]')).to_have_count(0)
            self.assertEqual(show.writes,[])
            await show.click('#guideNext','开始会议')
            await show.click('dialog[open] [data-a=no]')
            self.assertEqual(show.writes,[])
        await self.matrix(check,owner='me',saved=True,fault='healthy',sizes=[(390,844),(1366,768)])

    async def test_opening_preflight_reports_the_real_blocker_and_stops_retrying(self):
        async def check(show,page):
            mode=self._opening_problem
            reads=[]
            async def inspect(route):
                req=route.request
                if req.method=='GET' and urlsplit(req.url).path.endswith('/'+START):
                    reads.append(req.url)
                    if len(reads)<=2 and mode=='stage':
                        return await route.fulfill(json={'code':0,'data':{'supported':True,'ready':False,'reason':'stage_unready'}})
                    if len(reads)==1 and mode=='network':
                        return await route.abort()
                    if len(reads)==1 and mode=='unsupported':
                        return await route.fulfill(json={'code':0,'data':{'supported':False,'ready':False,'reason':'unsupported'}})
                    if len(reads)==1 and mode=='lease':
                        return await route.fulfill(status=403,body='internal address and service details')
                await route.fallback()
            await page.route('**/'+START+'*',inspect)
            primary=page.locator('#guideNext')
            await show.click('#guideDetails summary')
            await show.click('#guideFinish','结束彩排')
            label,copy,n={
                'stage':('重新核对画面','开场画面还没确认',2),
                'network':('重试核对开场','未收到开会服务回复',1),
                'unsupported':('重新核对开场','开会服务不可用',1),
                'lease':('核对编导权限','开会权限未确认',1)
            }[mode]
            await expect(primary).to_have_text(label)
            await expect(page.locator('#guideStatus')).to_contain_text(copy)
            await expect(page.locator('#guideStatus')).not_to_contain_text('internal')
            await expect(page.locator('#guideStage')).to_have_text('观众画面：已确认')
            for _ in range(3):
                await page.evaluate("KunyuRehearsal.freshState()")
            await page.wait_for_timeout(1350)
            self.assertEqual(len(reads),n)
            self.assertEqual(show.writes,[])
            await show.click('#guideNext',label)
            await expect(primary).to_have_text('开始会议')
            self.assertEqual(len(reads),n+1)
            await expect(page.locator('dialog[open]')).to_have_count(0)
            self.assertEqual(show.writes,[])
        for problem in ('stage','network','unsupported','lease'):
            self._opening_problem=problem
            await self.matrix(check,owner='me',saved=True,fault='healthy',sizes=[(390,844),(1366,768)])

    async def test_opening_check_explains_a_slow_read_before_recovering(self):
        async def check(show, page):
            reads=0
            hold=False
            state_seen,state_reply=asyncio.Event(),asyncio.Event()
            async def intercept(route):
                nonlocal reads
                req=route.request
                path=urlsplit(req.url).path
                if req.method=='GET' and path.endswith('/'+START):
                    reads+=1
                    if reads==1:
                        await route.fulfill(json={'code':0,'data':{'supported':True,'ready':False}})
                        return
                if req.method=='GET' and path.endswith('/api/show/state') and hold and not state_reply.is_set():
                    state_seen.set()
                    await state_reply.wait()
                await route.fallback()
            await page.route('**/api/show/**',intercept)
            primary, status=page.locator('#guideNext'),page.locator('#guideStatus')
            await show.click('#guideDetails summary')
            await show.click('#guideFinish','结束彩排')
            await expect(primary).to_have_text('重新核对开场')
            await expect(primary).to_be_enabled()
            hold=True
            started=time.monotonic()
            try:
                await show.click('#guideNext','重新核对开场')
                await asyncio.wait_for(state_seen.wait(),4)
                await expect(primary).to_have_text('正在核对现场…')
                await expect(primary).to_be_disabled()
                await expect(status).to_contain_text('仍在等大屏和本场会议状态')
                await asyncio.sleep(max(0,5.25-(time.monotonic()-started)))
                await expect(primary).to_have_text('正在核对现场…')
                await expect(page.locator('dialog[open]')).to_have_count(0)
                self.assertEqual(reads,1)
                self.assertEqual(show.writes,[])
            finally:
                state_reply.set()
            await expect(primary).to_have_text('开始会议',timeout=3500)
            self.assertEqual(reads,2)
            await show.click('#guideNext','开始会议')
            await expect(page.locator('dialog[open]')).to_contain_text('本次仅播报，不收音')
            await show.click('dialog[open] [data-a=no]')
            self.assertEqual(show.writes,[])
        await self.matrix(check, owner='me', saved=True, fault='healthy', sizes=[(320,640),(1366,768)])

    async def test_opening_check_deadline_disarms_only_the_old_readiness_attempt(self):
        async def check(show,page):
            reads,held=0,0
            hold=False
            seen=[asyncio.Event(),asyncio.Event()]
            replies=[asyncio.Event(),asyncio.Event()]
            async def intercept(route):
                nonlocal reads,held
                req=route.request
                path=urlsplit(req.url).path
                if req.method=='GET' and path.endswith('/'+START):
                    reads+=1
                    if reads==1:
                        await route.fulfill(json={'code':0,'data':{'supported':True,'ready':False}})
                        return
                if req.method=='GET' and path.endswith('/api/show/state') and hold and held<2:
                    number=held;held+=1
                    seen[number].set()
                    await replies[number].wait()
                await route.fallback()
            await page.route('**/api/show/**',intercept)
            primary,status=page.locator('#guideNext'),page.locator('#guideStatus')
            await show.click('#guideDetails summary')
            await show.click('#guideFinish','结束彩排')
            await expect(primary).to_have_text('重新核对开场')
            await expect(primary).to_be_enabled()
            hold=True
            # An ordinary status poll is already pending when the operator checks.
            await page.evaluate('()=>{void KunyuRehearsal.refresh().catch(()=>{});}')
            await asyncio.wait_for(seen[0].wait(),4)
            try:
                started=time.monotonic()
                await show.click('#guideNext','重新核对开场')
                await expect(primary).to_have_text('正在核对现场…')
                await asyncio.sleep(max(0,5.25-(time.monotonic()-started)))
                replies[0].set()
                await asyncio.wait_for(seen[1].wait(),3)
                await expect(primary).to_have_text('重试核对开场',timeout=6000)
                await expect(primary).to_be_enabled()
                await expect(status).to_contain_text('本次检查未及时收到回应')
                self.assertLess(time.monotonic()-started,10.5)
                self.assertEqual(reads,1)
                self.assertEqual(show.writes,[])

                # The dropped UI attempt does not cancel shared state work or
                # spend a fresh API ticket; only the new explicit retry may.
                await show.click('#guideNext','重试核对开场')
                show.rev+=1
                replies[1].set()
                await expect(primary).to_have_text('开始会议',timeout=4500)
                self.assertEqual(reads,2)
                await expect(page.locator('dialog[open]')).to_have_count(0)
                self.assertEqual(show.writes,[])
            finally:
                for reply in replies:reply.set()
        await self.matrix(check,owner='me',saved=True,fault='healthy',sizes=[(320,640),(1366,768)])

    async def test_professional_preview_returns_locally_and_edits_only_the_current_cue(self):
        async def check(show,page):
            show.release.set()
            primary=page.locator('#guideNext')
            await expect(primary).to_have_text('下一步：季度回顾')
            async def more():
                if not await page.locator('#guideDetails').evaluate('d=>d.open'):
                    await show.click('#guideDetailTitle')
            await more()
            await show.click('#guideAdvanced')
            await show.click('button[data-cue=review]')
            await show.click('#cueModify')
            scratch='季度回顾：留在本机的临时稿'
            await page.locator('#speech').fill(scratch)
            await show.click('#guideAdvanced')
            await expect(page.locator('#guideTitle')).to_have_text('开场致辞')
            await more()
            await expect(page.locator('#guideCueEdit')).to_be_hidden(timeout=1500)
            await show.click('#guideNext','回到当前：开场致辞')
            await expect(primary).to_have_text('下一步：季度回顾')
            await expect(primary).to_be_enabled()
            self.assertEqual(show.writes,[])
            await more()
            await show.click('#guideCueEdit')
            await expect(page.locator('#agendaCueTitle')).to_have_text('开场致辞')
            await expect(page.locator('#speech')).to_have_value('开场致辞串词')
            await page.locator('#speech').fill('未提交的开场稿')
            await show.click('#guideAdvanced')
            await more()
            await show.click('#guideCueEdit')
            await expect(page.locator('#speech')).to_have_value('未提交的开场稿')
            await show.click('button[data-cue=review]')
            await show.click('#cueModify','继续修改')
            await expect(page.locator('#speech')).to_have_value(scratch)
            self.assertEqual(show.writes,[])
            self.assertEqual(show.index,0)
        await self.matrix(check,saved=True,owner='me',live=True,sizes=[(390,844),(1366,768)])

    async def test_another_controller_moving_does_not_strand_or_advance_the_guide(self):
        async def check(show,page):
            show.release.set()
            primary=page.locator('#guideNext')
            await expect(primary).to_have_text('下一步：季度回顾')
            show.index=1
            show.rev+=1
            await page.evaluate('Promise.all([KunyuRehearsal.freshState(),agendaBoard.refresh()])')
            await expect(page.locator('#guideTitle')).to_have_text('季度回顾')
            await expect(primary).to_have_text('回到当前：季度回顾',timeout=1500)
            await primary.dblclick(delay=25)
            await expect(primary).to_have_text('下一步：总结与闭幕')
            await expect(primary).to_be_enabled()
            self.assertEqual(show.writes,[])
            await expect(page.locator('dialog[open]')).to_have_count(0)
            await show.click('#guideNext','下一步：总结与闭幕')
            await expect(primary).to_have_text('结束会议')
            self.assertEqual(show.writes,[('POST',ADVANCE,'')])
        await self.matrix(check,saved=True,owner='me',live=True,sizes=[(390,844),(1366,768)])

    async def test_realign_double_tap_cannot_end_a_meeting_or_reopen_a_black_screen(self):
        async def check(show,page):
            primary=page.locator('#guideNext')
            await expect(primary).to_have_text('下一步：季度回顾')
            original=show.state
            def blackout():
                state=original()
                state['program']['scene']='blackout'
                return state
            for index,after in [(1,'恢复大屏画面'),(2,'结束会议')]:
                show.state=blackout if index==1 else original
                show.index=index
                show.rev+=1
                await page.evaluate('Promise.all([KunyuRehearsal.freshState(),agendaBoard.refresh()])')
                await expect(primary).to_have_text('回到当前：'+ACTIVE[index]['title'])
                await primary.dblclick(delay=25)
                await expect(primary).to_have_text(after)
                await expect(primary).to_be_enabled()
                await expect(page.locator('dialog[open]')).to_have_count(0)
                self.assertEqual(show.writes,[])
        await self.matrix(check,saved=True,owner='me',live=True,sizes=[(390,844),(1366,768)])

    async def test_held_refresh_cannot_turn_into_a_live_advance(self):
        async def check(show,page):
            primary=page.locator('#guideNext')
            show.release.set()
            touch=page.viewport_size['width']<660 and self.engine=='chromium'
            cdp=await page.context.new_cdp_session(page) if touch else None
            for keyboard in (False,True):
                show.speaking=True
                await page.evaluate('agendaBoard.refresh()')
                await expect(primary).to_have_text('刷新当前环节')
                rect=await primary.bounding_box()
                x,y=rect['x']+rect['width']/2,rect['y']+rect['height']/2
                if keyboard:
                    await primary.focus()
                    await page.keyboard.down('Space')
                elif cdp:
                    await cdp.send('Input.dispatchTouchEvent',{'type':'touchStart','touchPoints':[dict(x=x,y=y)]})
                else:
                    await page.mouse.move(x,y)
                    await page.mouse.down()
                show.speaking=False
                await page.evaluate('agendaBoard.refresh()')
                await expect(primary).to_have_text('下一步：季度回顾')
                if keyboard:await page.keyboard.up('Space')
                elif cdp:await cdp.send('Input.dispatchTouchEvent',{'type':'touchEnd','touchPoints':[]})
                else:await page.mouse.up()
                await expect(page.locator('#guideStatus')).to_contain_text('环节状态已更新')
                await expect(page.locator('#guidePosition')).to_contain_text('01／03')
                self.assertEqual(show.writes,[])
            await show.click('#guideNext','下一步：季度回顾')
            await expect(page.locator('#guideTitle')).to_have_text('季度回顾')
            self.assertEqual(show.writes,[('POST',ADVANCE,'')])
        await self.matrix(check,saved=True,owner='me',live=True,sizes=[(390,844),(1366,768)])

    async def test_stale_check_press_cannot_open_a_new_start_dialog(self):
        async def check(show, page):
            from urllib.parse import urlsplit, parse_qs
            state_reads=0
            async def service(route):
                nonlocal state_reads
                url=urlsplit(route.request.url)
                if route.request.method=='GET' and url.path.endswith('/'+START):
                    state_reads+=1
                    if state_reads==1:
                        await route.fulfill(json={'code':0,'data':{'supported':True,'ready':False}})
                        return
                await route.fallback()
            await page.route('**/'+START+'*',service)
            await page.evaluate('''()=>{
              window.primaryPressEvents=[];
              for(const type of ['pointerdown','click']){
                document.addEventListener(type,e=>{
                  if(e.target.id==='guideNext')window.primaryPressEvents.push([type,e.isTrusted,e.target.textContent.trim()]);
                },true);
              }
            }''')
            await show.click('#guideDetails summary')
            await show.click('#guideFinish','结束彩排')
            primary=page.locator('#guideNext')
            await expect(primary).to_have_text('重新核对开场')
            await expect(primary).to_be_enabled()
            rect=await primary.bounding_box()
            x,y=rect['x']+rect['width']/2,rect['y']+rect['height']/2
            touch=page.viewport_size['width']<660 and self.engine=='chromium'
            cdp=await page.context.new_cdp_session(page) if touch else None
            if cdp:
                await cdp.send('Input.dispatchTouchEvent', {'type':'touchStart','touchPoints':[dict(x=x,y=y)]})
            else:
                await page.mouse.move(x,y)
                await page.mouse.down()
            show.rev+=1
            await page.evaluate('KunyuRehearsal.freshState()')
            await expect(primary).to_have_text('开始会议')
            await expect(primary).to_be_enabled()
            if cdp:
                await cdp.send('Input.dispatchTouchEvent', {'type':'touchEnd','touchPoints':[]})
            else:
                await page.mouse.up()
            await expect(page.locator('#guideStatus')).to_contain_text('请再点一次')
            self.assertEqual(await page.evaluate('window.primaryPressEvents.slice(-2)'),
                         [['pointerdown',True,'重新核对开场'],['click',True,'开始会议']])
            await expect(page.locator('dialog[open]')).to_have_count(0)
            self.assertEqual(show.writes, [])

            await show.click('#guideNext','开始会议')
            await expect(page.locator('dialog[open] h2')).to_have_text('开始会议：开场致辞？')
            await page.keyboard.press('Escape')
            await expect(primary).to_be_focused()
            await page.keyboard.press('Enter')
            await expect(page.locator('dialog[open] h2')).to_have_text('开始会议：开场致辞？')
            await show.click('dialog[open] [data-a=no]')
            await expect(primary).to_be_focused()
            self.assertEqual(show.writes, [])
        await self.matrix(check, owner='me', saved=True, fault='healthy', sizes=[(320,640),(1366,768)])

    async def test_opening_dialog_follows_keyboard_focus_without_starting_on_cancel(self):
        async def keyboard(show, page):
            primary=page.locator('#guideNext')
            no=page.locator('dialog[open] [data-a=no]')
            await show.click('#guideDetails summary')
            await show.click('#guideFinish', '结束彩排')
            await expect(primary).to_have_text('开始会议')
            await show.click('#guideNext')
            await expect(no).to_be_focused()
            await page.keyboard.press('Escape')
            await expect(page.locator('dialog[open]')).to_have_count(0)
            await expect(primary).to_be_focused()
            self.assertEqual(show.writes, [])

            await page.keyboard.press('Enter')
            await expect(no).to_be_focused()
            await show.click('dialog[open] [data-a=no]')
            await expect(primary).to_be_focused()
            self.assertEqual(show.writes, [])

            await page.keyboard.press('Enter')
            await show.click('dialog[open] [data-a=yes]')
            await asyncio.wait_for(show.opening.wait(), 7)
            show.allow_opening.set()
            await expect(primary).to_have_text('下一步：季度回顾', timeout=10000)
            await expect(page.locator('#guideTitle')).to_be_focused()
            await expect(page.locator('#guideInterrupt')).to_be_in_viewport()
            self.assertEqual(show.writes, [('POST', START, '')])
        await self.matrix(keyboard, owner='me', saved=True, fault='start')

    async def test_meeting_starts_then_advances_and_ends_on_same_desk(self):
        async def walk(show, page):
            primary=page.locator('#guideNext')
            await show.click('#guideSkip','跳过试听')
            await expect(primary).to_have_text('预览：季度回顾')
            await expect(page.locator('#guideMode')).to_have_text('演练中')
            await show.click('#guideNext', '预览：季度回顾')
            await show.click('#guideSkip','跳过试听')
            await show.click('#guideNext', '预览：总结与闭幕')
            show.disconnected=True
            await show.click('#guideSkip','跳过试听')
            await show.click('#guideNext', '结束彩排')
            await page.evaluate('KunyuRehearsal.freshState()')
            await expect(primary).to_have_text('在本页打开画面')
            show.disconnected=False
            await page.evaluate('KunyuRehearsal.freshState()')
            await expect(primary).to_have_text(re.compile('开始会议|重新核对开场'))
            # The healthy fixture responds to the auto-probe. Do not press a
            # transient button while it is turning into a real Start action.
            await expect(primary).to_be_enabled()
            if (await primary.text_content())=='重新核对开场':
                await primary.filter(has_text=re.compile('^重新核对开场$')).click()
            await expect(primary).to_have_text('开始会议')
            self.assertEqual(show.writes,[])
            await show.click('#guideNext')
            await expect(page.locator('dialog[open]')).to_contain_text('本次仅播报，不收音')
            await show.click('dialog[open] [data-a=no]')
            self.assertEqual(show.writes,[])

            await show.click('#guideNext')
            await show.click('dialog[open] [data-a=yes]')
            await asyncio.wait_for(show.opening.wait(),7)
            await expect(primary).to_be_disabled()
            box=await primary.bounding_box()
            await page.mouse.click(box['x']+box['width']/2,box['y']+box['height']/2)
            self.assertEqual(show.writes,[('POST',START,'')])
            show.allow_opening.set()
            await expect(page.locator('#guideMode')).to_have_text('会议进行中')
            await show.click('#guideNext','下一步：季度回顾')
            await show.click('#guideNext','下一步：总结与闭幕')
            await show.click('#guideNext','结束会议')
            await show.click('dialog[open] [data-a=yes]')
            await expect(page.locator('#guideMinutes')).to_be_visible()
            self.assertEqual(show.writes,[('POST',START,''),('POST',ADVANCE,''),('POST',ADVANCE,''),('POST',END,'')])
        await self.matrix(walk, owner='me',saved=True,fault='start')

    async def test_opening_voice_blockers_offer_only_read_or_settings_actions(self):
        async def blocked(show,page):
            show.voice_reason='voice_unverified'
            await show.click('#guideDetails summary')
            await show.click('#guideFinish','结束彩排')
            await expect(page.locator('#guideNext')).to_have_text('重查音色库')
            await expect(page.locator('#guideStatus')).to_contain_text('可先本机彩排')
            show.voice_reason='voice_restricted'
            await show.click('#guideNext','重查音色库')
            await expect(page.locator('#guideNext')).to_have_text('开始会议')
            await expect(page.locator('#guideNext')).to_be_disabled()
            await expect(page.locator('#guideStatus')).to_contain_text('不能用于正式会议')
            await expect(page.locator('#studioLayout')).to_be_hidden()
            await show.click('#guideDetailTitle')
            await expect(page.locator('#guideAdvanced')).to_have_text('打开完整编导台')
            await show.click('#guideAdvanced')
            await expect(page.locator('#studioLayout')).to_be_visible()
            self.assertEqual(show.writes,[])
            show.voice_reason='host_changed'
            await page.reload()
            await show.settled()
            await show.click('#guideDetails summary')
            await show.click('#guideFinish','结束彩排')
            await expect(page.locator('#guideNext')).to_have_text('开始会议')
            await expect(page.locator('#guideNext')).to_be_disabled()
            await expect(page.locator('#guideStatus')).to_contain_text('形象或音色')
            await expect(page.locator('#studioLayout')).to_be_hidden()
            self.assertEqual(show.writes,[])
        await self.matrix(blocked,owner='me',saved=True,fault='healthy')

    async def test_duplicate_and_long_titles_keep_the_current_position_and_controls(self):
        repeated='业务工作汇报'
        long='有关本年度经营情况和后续安排的讨论及计划确认'*5
        items=[dict(c,title=title,owner=owner) for c,title,owner in zip(ACTIVE,(repeated,repeated,long),('王同事','陈同事',''))]
        custom={**PLAN,'cues':items}
        async def walk(show,page):
            await expect(page.locator('#guidePosition')).to_contain_text('第 01／03 项')
            await expect(page.locator('#guideOwner')).to_have_text('王同事')
            await show.click('#guideSkip','跳过试听')
            await show.click('#guideNext','预览：业务工作汇报')
            await expect(page.locator('#guidePosition')).to_contain_text('第 02／03 项')
            await expect(page.locator('#guideOwner')).to_have_text('陈同事')
            await expect(page.locator('#guideFollowingName')).to_have_text(long)
            await page.locator('#guideNext').evaluate("e=>e.style.fontSize='26px'")
            await show.click('#guideSkip','跳过试听')
            footer=page.locator('#guideNext')
            await expect(footer).to_have_text('预览下一项')
            self.assertTrue(await footer.evaluate('''e=>{
              const r=e.getBoundingClientRect();return r.height<110&&r.bottom<=innerHeight&&
              e.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
            }'''))
            await show.click('#guideDetails summary')
            await expect(page.locator('#guideFullTitle')).to_contain_text(long)
            await show.click('#guideNext','预览下一项')
            await expect(page.locator('#guidePosition')).to_contain_text('第 03／03 项')
            self.assertEqual(show.writes,[])
        await self.matrix(walk,saved=True,custom=custom)

    async def test_changed_opening_receipt_requires_explicit_read_only_switch(self):
        async def walk(show,page):
            await show.click('#guideDetails summary')
            await show.click('#guideFinish','结束彩排')
            await show.click('#guideNext','开始会议')
            await show.click('dialog[open] [data-a=yes]')
            await asyncio.wait_for(show.opening.wait(),7)
            show.allow_opening.set()
            await expect(page.locator('#guideNext')).to_have_text('核对开会结果')
            show.changed=True
            show.live=True
            await show.click('#guideNext','核对开会结果')
            await expect(page.locator('#guideNext')).to_have_text('确认当前会议')
            await show.click('#guideNext','确认当前会议')
            await show.click('dialog[open] [data-a=no]')
            self.assertEqual(show.writes,[('POST',START,'')])
            await show.click('#guideNext','确认当前会议')
            await show.click('dialog[open] [data-a=yes]')
            await expect(page.locator('#guideNext')).to_have_text('下一步：季度回顾')
            self.assertEqual(show.writes,[('POST',START,'')])
        await self.matrix(walk,owner='me',saved=True,fault='start-timeout')

    async def test_lost_start_reply_keeps_only_read_only_receipt_after_reload(self):
        async def walk(show, page):
            await show.click('#guideDetails summary')
            await show.click('#guideFinish', '结束彩排')
            await show.click('#guideNext','开始会议')
            await show.click('dialog[open] [data-a=yes]')
            await asyncio.wait_for(show.opening.wait(),7)
            show.allow_opening.set()
            await expect(page.locator('#guideNext')).to_have_text('核对开会结果')
            await page.reload()
            await show.settled()
            await show.click('#guideNext','核对开会结果')
            self.assertEqual(show.writes,[('POST',START,'')])
            await expect(page.locator('#guideNext')).to_have_text('核对开会结果')
            self.assertGreaterEqual(show.attempt_reads,1)
            saved=await page.evaluate("sessionStorage.getItem('kunyu.simple-opening.v1')")
            self.assertIn('test-review',saved)
            self.assertNotIn('test-closed-path',saved)
        await self.matrix(walk, owner='me',saved=True,fault='start-timeout')

    async def test_unknown_opening_receipt_offers_safe_exit_without_reopening(self):
        async def walk(show, page):
            headers_seen = []
            async def unknown(route):
                request = route.request
                headers = await request.all_headers()
                if (request.method == 'GET' and
                        urlsplit(request.url).path.endswith('/' + START) and
                        headers.get('x-show-attempt')):
                    headers_seen.append(headers)
                    await route.fulfill(json={'code': 0, 'data': {'state': 'unknown'}})
                    return
                await route.fallback()
            await page.route('**/' + START + '*', unknown)
            await show.click('#guideNext', '开始会议')
            await show.click('dialog[open] [data-a=yes]')
            await asyncio.wait_for(show.opening.wait(), 7)
            show.allow_opening.set()
            primary = page.locator('#guideNext')
            await expect(primary).to_have_text('核对开会结果')
            await show.click('#guideNext', '核对开会结果')
            await expect(primary).to_have_text('确认当前会议')
            await expect(page.locator('#guideStatus')).to_contain_text('未找到这次开场的回执')
            self.assertEqual([h.get('x-show-attempt') for h in headers_seen], ['test-review'])
            self.assertTrue(headers_seen and all('x-show-start' not in h for h in headers_seen))
            await show.click('#guideNext', '确认当前会议')
            await expect(page.locator('dialog[open]')).to_contain_text('切到当前会议')
            await show.click('dialog[open] [data-a=no]')
            await expect(primary).to_have_text('确认当前会议')
            await show.click('#guideNext', '确认当前会议')
            await show.click('dialog[open] [data-a=yes]')
            await expect(primary).not_to_have_text('确认当前会议')
            await self.wait_until(lambda: page.evaluate(
                "sessionStorage.getItem('kunyu.simple-opening.v1') === null"))
            self.assertIsNone(await page.evaluate("sessionStorage.getItem('kunyu.simple-opening.v1')"))
            self.assertEqual(show.writes, [('POST', START, '')])
        await self.matrix(walk, owner='me', saved=True, fault='start-timeout', sizes=[(1366, 768)])

    async def test_opening_receipt_without_attempt_id_offers_safe_exit(self):
        show = Show(owner='me', saved=True, fault='healthy')
        try:
            page = await show.open(self.browser, (1366, 768))
            guard = dict(rundown_id=RUN, plan_sha256='a' * 64, plan_version=2, since=1)
            await page.evaluate(
                "g => sessionStorage.setItem('kunyu.simple-opening.v1', JSON.stringify(g))", guard)
            await page.reload()
            await show.settled()
            primary = page.locator('#guideNext')
            await expect(primary).to_have_text('核对开会结果')
            await show.click('#guideNext', '核对开会结果')
            await expect(primary).to_have_text('确认当前会议')
            await expect(page.locator('#guideStatus')).to_contain_text('缺少核对编号')
            await show.click('#guideNext', '确认当前会议')
            await show.click('dialog[open] [data-a=yes]')
            await expect(primary).not_to_have_text('确认当前会议')
            await self.wait_until(lambda: page.evaluate(
                "sessionStorage.getItem('kunyu.simple-opening.v1') === null"))
            self.assertIsNone(await page.evaluate("sessionStorage.getItem('kunyu.simple-opening.v1')"))
            self.assertEqual(show.writes, [])
            self.assertEqual(show.errors, [])
        finally:
            show.release.set(); show.allow_opening.set()
            if hasattr(show, 'context'):
                await show.context.close()

    async def test_opening_receipt_check_failure_reports_error_and_retries(self):
        async def walk(show, page):
            fail = True
            async def receipt(route):
                request = route.request
                headers = await request.all_headers()
                if (request.method == 'GET' and
                        urlsplit(request.url).path.endswith('/' + START) and
                        headers.get('x-show-attempt')):
                    if fail:
                        await route.fulfill(status=503, json={'code': 503})
                    else:
                        await route.fulfill(json={'code': 0, 'data': {'state': 'declined', 'reason': 'expired'}})
                    return
                await route.fallback()
            await page.route('**/' + START + '*', receipt)
            await show.click('#guideNext', '开始会议')
            await show.click('dialog[open] [data-a=yes]')
            await asyncio.wait_for(show.opening.wait(), 7)
            show.allow_opening.set()
            primary = page.locator('#guideNext')
            await expect(primary).to_have_text('核对开会结果')
            await show.click('#guideNext', '核对开会结果')
            await expect(primary).to_have_text('核对开会结果')
            await expect(primary).to_be_enabled()
            await expect(page.locator('#guideStatus')).to_contain_text('未能核对开会结果')
            self.assertIsNotNone(await page.evaluate("sessionStorage.getItem('kunyu.simple-opening.v1')"))
            fail = False
            await show.click('#guideNext', '核对开会结果')
            await expect(primary).not_to_have_text('核对开会结果')
            await self.wait_until(lambda: page.evaluate(
                "sessionStorage.getItem('kunyu.simple-opening.v1') === null"))
            self.assertIsNone(await page.evaluate("sessionStorage.getItem('kunyu.simple-opening.v1')"))
            await expect(page.locator('#guideStatus')).to_contain_text('还没开始')
            self.assertEqual(show.writes, [('POST', START, '')])
        await self.matrix(walk, owner='me', saved=True, fault='start-timeout', sizes=[(1366, 768)])

    async def test_confirmed_opening_missing_binding_retries_read_only_then_offers_exit(self):
        async def walk(show, page):
            await page.evaluate("""() => {
              window.__guideRefreshCount = 0;
              const api = window.KunyuDirectorMeetingReturn;
              if (api && typeof api.refresh === 'function') {
                const original = api.refresh;
                api.refresh = function(...args) {
                  window.__guideRefreshCount++;
                  return original.apply(this, args);
                };
              }
            }""")
            async def no_session(route):
                await route.fulfill(json={'code': 0, 'data': None})
            await page.route('**/api/show/meeting-session*', no_session)
            primary = page.locator('#guideNext')
            await expect(primary).to_have_text('开始会议')
            await show.click('#guideNext')
            await show.click('dialog[open] [data-a=yes]')
            await asyncio.wait_for(show.opening.wait(), 7)
            show.allow_opening.set()
            await expect(primary).to_have_text('正在同步本场会议…')
            await expect(primary).to_be_disabled()
            await asyncio.sleep(1)
            await page.evaluate('window.__guideRefreshCount = 0')
            await asyncio.sleep(1.5)
            self.assertGreater(await page.evaluate('window.__guideRefreshCount'), 0,
                               'opening guard did not retry a read-only refresh')
            await expect(primary).to_have_text('确认当前会议', timeout=7000)
            await expect(page.locator('#guideStatus')).to_contain_text('未能载入本场环节')
            await show.click('#guideNext', '确认当前会议')
            await expect(page.locator('dialog[open]')).to_contain_text('切到当前会议')
            await show.click('dialog[open] [data-a=yes]')
            await expect(primary).not_to_have_text('确认当前会议')
            await self.wait_until(lambda: page.evaluate(
                "sessionStorage.getItem('kunyu.simple-opening.v1') === null"))
            self.assertIsNone(await page.evaluate("sessionStorage.getItem('kunyu.simple-opening.v1')"))
            self.assertEqual(show.writes, [('POST', START, '')])
            self.assertEqual(show.errors, [])
        await self.matrix(walk, owner='me', saved=True, fault='start', sizes=[(1366, 768)])

    async def test_return_to_local_before_delayed_authorization(self):
        async def late(show, page):
            await expect(page.locator('#guideTitle')).to_have_text('开场致辞')
            await asyncio.wait_for(show.waiting.wait(), 5)
            await show.click('#guideDetails summary')
            await show.click('#guideFinish', '结束彩排')
            await expect(page.locator('#guideNext')).to_have_text('开始会议')
            await show.click('#guideDetails summary')
            await show.click('#guideRehearse', '返回本机彩排')
            await expect(page.locator('#guideMode')).to_contain_text('演练中')
            show.stage_online = True
            show.release.set()
            await page.evaluate('KunyuRehearsal.freshState()')
            await page.evaluate("KunyuRehearsal.freshState()")
            await page.evaluate("KunyuRehearsal.freshState()")
            await expect(page.locator('#guideMode')).to_contain_text('演练中')
            self.assertEqual(show.writes, [('POST', 'api/show/command', 'lease_acquire')])
        await self.matrix(late, owner=None, saved=True, fault='late')

    async def test_existing_lease_cannot_take_from_local_shortcut(self):
        async def shortcut(show, page):
            await expect(page.locator('#guideMode')).to_contain_text('演练中')
            await expect(page.locator('#take')).to_be_enabled()  # a real pending preview, not a disabled no-op
            await page.keyboard.press('Alt+t')
            await page.keyboard.press('Alt+b')
            await page.evaluate('KunyuRehearsal.freshState()')
            self.assertEqual(show.writes, [])
            await expect(page.locator('dialog[open]')).to_have_count(0)
        await self.matrix(shortcut, owner='me', fault='pending')

    async def test_professional_handoff_can_be_cancelled(self):
        async def cancel(show, page):
            await expect(page.locator('#rbStageOpen')).to_be_hidden()
            await show.click('#rbAcquire')
            await show.click('dialog[open] [data-a=no]')
            self.assertEqual(show.writes, [])
            await show.click('#rbAcquire')
            await expect(page.locator('dialog[open]')).to_contain_text('交接')
            show.rev += 1  # someone else changed the show during the confirmation
            await show.click('dialog[open] [data-a=yes]')
            await expect(page.locator('#message')).to_contain_text('未交接')
            self.assertEqual(show.writes, [])
        await self.matrix(cancel, full=True)

    async def test_live_next_ai_prewarms_rewrite_before_confirm(self):
        async def check(show, page):
            rewrite = '接下来请一起回顾本季度的工作。'
            await page.route('**/kunyu/api/programme/copy-assist',
                             lambda route: route.fulfill(json={'text': rewrite}))
            await show.click('#guideNext')
            await expect(page.locator('#guideNextInput')).to_have_value('季度回顾串词')
            async with page.expect_request(
                lambda req: req.url.endswith('/fixed-cache/line') and
                req.post_data_json == {'kind': 'advance', 'text': rewrite}, timeout=3000
            ):
                await show.click('[data-next-ai="talk"]')
                await expect(page.locator('#guideNextInput')).to_have_value(rewrite)
            await expect(page.locator('#guideNextDialog')).to_be_visible()
            self.assertEqual(show.writes, [])
            self.assertEqual(show.warmed_lines[0], {'kind': 'advance', 'text': '季度回顾串词'})

        await self.matrix(check, owner='me', live=True, saved=True, sizes=[(1366, 768)])

    async def test_live_next_input_and_ai_use_4000_code_point_limit(self):
        """#914: 下一步弹窗台词与 AI 改写同样按 4000 码点，不再停在 400 字。"""
        async def check(show, page):
            reply = {'text': '改' * 4001}
            await page.route('**/kunyu/api/programme/copy-assist',
                             lambda route: route.fulfill(json=reply))
            await show.click('#guideNext')
            ta = page.locator('#guideNextInput')
            await expect(ta).to_have_value('季度回顾串词')
            self.assertIsNone(await ta.get_attribute('maxlength'))
            await ta.fill('😀' * 4001)
            await expect(ta).to_have_value('😀' * 4000)
            await expect(page.locator('#guideNextStatus')).to_contain_text('最多 4000')
            await ta.fill('字' * 4000)
            await expect(ta).to_have_value('字' * 4000)
            await expect(page.locator('#guideNextStatus')).to_have_text('')
            await show.click('[data-next-ai="talk"]')
            await expect(page.locator('#guideNextAiStatus')).to_contain_text('过长')
            await expect(ta).to_have_value('字' * 4000)
            reply['text'] = '改' * 1000
            await show.click('[data-next-ai="talk"]')
            await expect(ta).to_have_value('改' * 1000)
            await expect(page.locator('#guideNextAiStatus')).to_contain_text('已生成改写')
            await page.locator('#guideNextCancel').click()
            self.assertEqual(show.writes, [])

        await self.matrix(check, owner='me', live=True, saved=True, sizes=[(1366, 768)])

    async def test_live_ack_double_click_finish_and_minutes(self):
        async def live(show, page):
            advance = finish = '#guideNext'
            await expect(page.locator('#guideTitle')).to_have_text('开场致辞')
            await show.click(advance, '下一步：季度回顾')
            await asyncio.wait_for(show.waiting.wait(), 5)
            button = page.locator(advance)
            await expect(button).to_be_disabled()
            await expect(button).to_contain_text('确认')
            box = await button.bounding_box()
            await page.mouse.click(box['x'] + box['width']/2, box['y'] + box['height']/2)
            self.assertEqual(show.index, 0)
            self.assertEqual(show.writes, [('POST', ADVANCE, '')])
            show.release.set()
            await show.click(advance, '总结与闭幕')
            await show.click(finish, '结束')
            await expect(page.locator('dialog[open] [data-a=no]')).to_be_focused()
            await page.keyboard.press('Escape')
            await expect(page.locator('dialog[open]')).to_have_count(0)
            await expect(button).to_be_focused()
            self.assertEqual(show.writes, [('POST', ADVANCE, '')] * 2)
            await page.keyboard.press('Enter')
            await show.click('dialog[open] [data-a=yes]')
            await expect(page.locator('a[href$="minutes.html?file=qa-minutes.md"]:visible')).to_have_count(1)
            await expect(page.locator('#directorPhaseClock')).to_be_hidden()
            self.assertEqual(show.writes, [('POST', ADVANCE, '')] * 2 + [('POST', END, '')])
        await self.matrix(live, owner='me', live=True)

    async def test_ended_page_summary_quick_actions_and_text_home(self):
        show=Show(owner='me', live=True, saved=True, fault='healthy')
        show.index=len(ACTIVE)-1
        try:
            page=await show.open(self.browser,(1440,900),entry=DEFAULT_ENTRY)
            await expect(page.locator('#guideMode')).to_have_text('会议进行中')
            await expect(page.locator('#guideNext')).to_have_text('结束会议')
            await show.click('#guideNext','结束会议')
            await show.click('dialog[open] [data-a=yes]')
            await expect(page.locator('#guideEndSummary')).to_be_visible()
            await expect(page.locator('#guideEndName')).to_have_text('季度经营复盘')
            await expect(page.locator('#guideEndRange')).to_contain_text('–')
            await expect(page.locator('#guideEndDuration')).to_have_text('42 分钟')
            await expect(page.locator('#guideEndAgenda')).to_have_text('3 项')
            await expect(page.locator('#guideEndStateText')).to_contain_text('本场纪要已生成')
            await expect(page.locator('#guideDetails')).to_be_hidden()
            await expect(page.locator('#guideCopyMinutes')).to_be_visible()
            await expect(page.locator('#guideAdvanced')).to_be_visible()
            self.assertTrue(await page.locator('#guideAdvanced').evaluate('b=>!!b.closest("#guideEndActions")'))
            await expect(page.locator('#guideHome')).to_be_visible()
            style=await page.evaluate("""() => {
              const home=document.querySelector('#guideHome'), homeStyle=getComputedStyle(home);
              const minutes=document.querySelector('#guideMinutes');
              return {border:homeStyle.borderTopWidth, bg:homeStyle.backgroundColor,
                homeW:home.getBoundingClientRect().width, minutesW:minutes.getBoundingClientRect().width};
            }""")
            self.assertEqual(style['border'],'0px')
            self.assertEqual(style['bg'],'rgba(0, 0, 0, 0)')
            self.assertLess(style['homeW'],style['minutesW'])
            await page.evaluate("""() => { window.__copied=''; Object.defineProperty(navigator,'clipboard',
              {value:{writeText:async t=>{window.__copied=t}},configurable:true}); }""")
            await page.locator('#guideCopyMinutes').click()
            self.assertIn('minutes.html?file=qa-minutes.md',
                          await page.evaluate('window.__copied'))
            await expect(page.locator('#guideCopyMinutes')).to_have_text('已复制链接')
            await page.set_viewport_size({'width':390,'height':844})
            await page.wait_for_timeout(200)
            mobile=await page.evaluate("""() => {
              const footer=getComputedStyle(document.querySelector('#directorGuide .dg-footer'));
              const home=document.querySelector('#guideHome').getBoundingClientRect();
              const minutes=document.querySelector('#guideMinutes').getBoundingClientRect();
              return {dir:footer.flexDirection, homeTop:home.top, minutesTop:minutes.top,
                overflow:document.documentElement.scrollWidth-innerWidth};
            }""")
            self.assertEqual(mobile['dir'],'column')
            self.assertGreater(mobile['homeTop'],mobile['minutesTop'])
            self.assertLessEqual(mobile['overflow'],1)
            self.assertEqual(show.errors,[])
        finally:
            show.release.set(); show.allow_opening.set()
            if hasattr(show,'context'): await show.context.close()

    async def test_no_replay_after_uncertain_ack_and_refresh(self):
        async def verify(show, page):
            advance = '#guideNext'
            await show.click(advance, '下一步：季度回顾')
            await expect(page.locator(advance)).to_contain_text('核对')
            await page.reload()
            await show.settled()
            await show.click(advance, '核对当前环节')
            await expect(page.locator('body')).to_contain_text('未重播')
            self.assertEqual(show.index, 0)
            self.assertEqual(show.writes, [('POST', ADVANCE, '')])
        for failure in ('timeout', 'unconfirmed'):
            await self.matrix(verify, owner='me', live=True, fault=failure)

    async def test_committed_lost_reply_shows_plain_read_only_feedback_with_screen_offline(self):
        async def verify(show, page):
            primary=page.locator('#guideNext')
            await show.click('#guideNext','下一步：季度回顾')
            await expect(primary).to_have_text('核对当前环节')
            self.assertEqual(show.index,1)
            show.disconnected=True
            await page.reload()
            await show.settled()
            await expect(page.locator('#guideTitle')).to_have_text('季度回顾')
            await show.click('#guideNext','核对当前环节')
            await expect(page.locator('#guideStatus')).to_contain_text('已核对：季度回顾，未重播。')
            await expect(primary).to_have_text('在本页打开画面')
            await expect(page.locator('#localStage')).to_have_count(0)
            self.assertEqual(show.writes,[('POST',ADVANCE,'')])
        await self.matrix(verify,saved=True,owner='me',live=True,fault='committed-timeout',sizes=[(320,640),(390,844),(1366,768)])

    async def open_demo(self, show, size=(1440, 900), seed=None):
        """Open the page without ?rehearsal: the banner is what starts the takeover."""
        width, height = size
        options = dict(viewport=dict(width=width, height=height), has_touch=width < 660, locale='zh-CN')
        if self.browser.browser_type.name == 'chromium':
            options['is_mobile'] = width < 660
        ctx = show.context = await self.browser.new_context(**options)
        ctx.set_default_timeout(5000)
        ctx.set_default_navigation_timeout(20000)
        await ctx.route('**/*', show.serve)
        await ctx.add_init_script(BLOCK_MEDIA)
        if seed:
            await ctx.add_init_script(seed)
        page = show.page = await ctx.new_page()
        page.on('pageerror', lambda e: show.errors.append(str(e)))
        page.on('console', lambda m: show.errors.append(m.text) if m.text.startswith('Forbidden:') else None)
        await page.goto(BASE + '/console-next.html', referer=BASE + '/console.html')
        return page

    async def test_guide_card_uses_only_the_shared_type_steps(self):
        # #681: the entry card is the desk's own 6-step scale, not a 15/17/18 family.
        probe = """() => {
          const px = v => parseFloat(v) || 0;
          const shown = el => {
            const r = el.getBoundingClientRect(), s = getComputedStyle(el);
            return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden' && px(s.opacity) > 0;
          };
          const card = document.querySelector('#directorGuide .dg-card');
          const buttons = [...document.querySelectorAll('#directorGuide button')].filter(shown)
            .map(b => ({id: b.id, size: px(getComputedStyle(b).fontSize), text: b.textContent.trim().slice(0, 10)}));
          const sizes = []; let node;
          const walker = document.createTreeWalker(card, NodeFilter.SHOW_TEXT);
          while ((node = walker.nextNode())) {
            const el = node.parentElement;
            if (!node.nodeValue.trim() || !el || !shown(el)) continue;
            sizes.push(px(getComputedStyle(el).fontSize));
          }
          return {buttons, sizes, title: px(getComputedStyle(document.querySelector('#guideTitle')).fontSize),
                  entry: px(getComputedStyle(document.querySelector('#guideAdvanced')).fontSize)};
        }"""
        async def verify(show, page, size):
            m = await page.evaluate(probe)
            self.assertTrue({'guideNext', 'guideEdit'}.issubset({b['id'] for b in m['buttons']}))
            self.assertLessEqual({b['size'] for b in m['buttons']}, {12.0, 12.5, 13.0}, m['buttons'])
            self.assertEqual(m['entry'], 13.0)
            self.assertEqual(m['title'], 24.0 if size[0] < 420 else 32.0)
            self.assertLessEqual(set(m['sizes']), {12.0, 12.5, 13.0, 14.0, 15.0, 20.0, 24.0, 32.0}, m['sizes'])
            await show.click('#guideDetailTitle')
            await expect(page.locator('#guideAdvanced')).to_have_text('打开完整编导台')
            await show.click('#guideAdvanced')
            await expect(page.locator('#guideAdvanced')).to_contain_text('返回')
            desk = await page.evaluate(probe)
            self.assertEqual(desk['entry'], 14.0)
        for size in ((390, 844), (1440, 900)):
            show = Show()
            try:
                page = await show.open(self.browser, size)
                await verify(show, page, size)
                self.assertEqual([e for e in show.errors if isinstance(e, str)], [])
            finally:
                show.release.set(); show.allow_opening.set()
                if hasattr(show, 'context'): await show.context.close()

    async def test_back_button_names_the_card_it_returns_to(self):
        # #683: "会议台" exists nowhere; the label must say where it really goes.
        for size in ((390, 844), (1440, 900)):
            show = Show()
            try:
                page = await show.open(self.browser, size)
                heading = (await page.locator('#guideMode').text_content()).strip()
                self.assertEqual(heading, '演练中')
                await expect(page.locator('#guideDetails')).to_have_js_property('open', False)
                await show.click('#guideDetailTitle')
                # #742：竖栏只放得下 4 个字，完整说法留在 aria-label，仍点名返回的那张卡。
                await show.click('#guideAdvanced')
                await expect(page.locator('#guideAdvanced')).to_have_text('返回彩排')
                self.assertEqual(await page.locator('#guideAdvanced').get_attribute('aria-label'), '返回' + heading)
                self.assertNotIn('会议台', await page.locator('body').inner_text())
                await show.click('#guideAdvanced')
                await expect(page.locator('#guideMode')).to_have_text(heading)
                await expect(page.locator('#guideAdvanced')).to_have_text('打开完整编导台')
            finally:
                show.release.set(); show.allow_opening.set()
                if hasattr(show, 'context'): await show.context.close()

    async def test_rail_guide_entry_matches_the_other_nav_items(self):
        # #742：第四项在 62px 竖栏里单行、12px，与前三项同图标、同一基线。
        show = Show()
        try:
            page = await show.open(self.browser, (1440, 900))
            if not await page.locator('#guideAdvanced').is_visible():
                await show.click('#guideDetailTitle')
            await show.click('#guideAdvanced')
            await expect(page.locator('#studioLayout')).to_be_visible()
            rail = await page.evaluate("""() => [...document.querySelectorAll('.rail button')].map(button => {
              const span = button.querySelector('span');
              const range = document.createRange(); range.selectNodeContents(span);
              const rect = button.getBoundingClientRect();
              const svg = button.querySelector('svg');
              return {id: button.id || button.dataset.tab || button.dataset.open, text: span.textContent,
                w: Math.round(rect.width), h: Math.round(rect.height),
                font: getComputedStyle(span).fontSize, lines: range.getClientRects().length,
                svg: !!svg && getComputedStyle(svg).display !== 'none'};
            })""")
            self.assertEqual([row['id'] for row in rail], ['agenda', 'materials', 'check', 'guideAdvanced'])
            self.assertEqual([row['text'] for row in rail], ['会议议程', '资料和文档', '工具与诊断', '返回彩排'])
            for row in rail:
                self.assertEqual((row['w'], row['h']), (62, 50), row)
                self.assertEqual((row['font'], row['lines'], row['svg']), ('12px', 1, True), row)
            self.assertEqual(await page.locator('#guideAdvanced').get_attribute('aria-label'), '返回演练中')
            self.assertEqual(show.writes, [])
        finally:
            show.release.set(); show.allow_opening.set()
            if hasattr(show, 'context'): await show.context.close()

    async def test_free_lease_acquires_automatically_on_simple_desk(self):
        for size in ((390, 844), (1440, 900)):
            show = Show(owner='', saved=True, fault='healthy')
            try:
                page = await show.open(self.browser, size, entry=DEFAULT_ENTRY)
                await expect(page.locator('#guideNext')).to_have_text('开始会议')
                await expect(page.locator('#guideNext')).to_be_enabled()
                await expect(page.locator('#guideStageLink')).to_be_visible()
                await expect(page.locator('#guideStageLink')).to_have_text('直播大屏')
                await expect(page.locator('#guideStageLink')).to_be_enabled()
                await expect(page.locator('#guideStageLink')).to_be_in_viewport()
                self.assertGreaterEqual(await page.locator('#guideStageLink').evaluate('b=>b.getBoundingClientRect().height'), 44)
                await expect(page.locator('#guideInterrupt')).to_be_hidden()
                await expect(page.locator('#guideCaptions')).to_be_hidden()
                await expect(page.locator('#guideDetails')).to_have_js_property('open', False)
                self.assertTrue(await page.locator('#guideAdvanced').evaluate('b=>!!b.closest("details")'))
                await expect(page.locator('#guideAdvanced')).to_be_hidden()
                self.assertTrue(await page.evaluate('KunyuRehearsal.status().writable'))
                self.assertEqual(show.writes, [('POST', 'api/show/command', 'lease_acquire')])
                self.assertEqual(show.errors, [])
            finally:
                show.release.set(); show.allow_opening.set()
                if hasattr(show, 'context'): await show.context.close()

    async def test_other_holder_requires_confirmed_takeover(self):
        for size in ((390, 844), (1440, 900)):
            show = Show(owner='other', saved=True, fault='healthy')
            try:
                page = await show.open(self.browser, size, entry=DEFAULT_ENTRY)
                primary = page.locator('#guideNext')
                await expect(primary).to_have_text('接管播控')
                await expect(page.locator('#guideStatus')).to_have_text('另一位编导正在控制')
                self.assertFalse(await page.evaluate('KunyuRehearsal.status().writable'))
                self.assertEqual(show.writes, [])
                # A single click only warns; cancel/Esc must not send anything.
                await show.click('#guideNext', '接管播控')
                dialog = page.locator('dialog.ma-confirm[open]')
                await expect(dialog).to_be_visible()
                await expect(dialog.locator('h2')).to_have_text('确认交接播控？')
                await expect(dialog.locator('p')).to_contain_text('另一位编导正在控制')
                await expect(dialog.locator('p')).to_contain_text('只读')
                await expect(dialog.locator('[data-a=yes]')).to_have_text('确认接管')
                await expect(dialog.locator('[data-a=no]')).to_have_text('取消')
                self.assertTrue(await dialog.locator('[data-a=no]').evaluate('b=>document.activeElement===b'))
                for selector in ('[data-a=no]', '[data-a=yes]'):
                    box = await dialog.locator(selector).bounding_box()
                    self.assertGreaterEqual(box['height'], 44, selector)
                    self.assertGreaterEqual(box['width'], 44, selector)
                await show.click('dialog.ma-confirm[open] [data-a=no]')
                await expect(page.locator('dialog[open]')).to_have_count(0)
                await expect(primary).to_have_text('接管播控')
                await expect(page.locator('#guideStatus')).to_have_text('另一位编导正在控制')
                self.assertFalse(await page.evaluate('KunyuRehearsal.status().writable'))
                self.assertEqual(show.lease_id, LEASE)
                self.assertEqual(show.writes, [])
                # Esc cancels too, without sending a request or changing the lease.
                await show.click('#guideNext', '接管播控')
                await expect(dialog).to_be_visible()
                await page.keyboard.press('Escape')
                await expect(page.locator('dialog[open]')).to_have_count(0)
                await expect(primary).to_have_text('接管播控')
                self.assertFalse(await page.evaluate('KunyuRehearsal.status().writable'))
                self.assertEqual(show.writes, [])
                # Only an explicit confirmation sends lease_takeover.
                await show.click('#guideNext', '接管播控')
                await expect(dialog).to_be_visible()
                await show.click('dialog.ma-confirm[open] [data-a=yes]')
                await expect(primary).to_have_text('开始会议')
                self.assertTrue(await page.evaluate('KunyuRehearsal.status().writable'))
                self.assertEqual(show.writes, [('POST', 'api/show/command', 'lease_takeover')])
                self.assertEqual(show.errors, [])
            finally:
                show.release.set(); show.allow_opening.set()
                if hasattr(show, 'context'): await show.context.close()

    async def test_takeover_confirmation_keyboard_focus_and_escape(self):
        show = Show(owner='other', saved=True, fault='healthy')
        try:
            page = await show.open(self.browser, (1440, 900), entry=DEFAULT_ENTRY)
            primary = page.locator('#guideNext')
            await expect(primary).to_have_text('接管播控')
            await primary.focus()
            await page.keyboard.press('Enter')
            dialog = page.locator('dialog.ma-confirm[open]')
            await expect(dialog).to_be_visible()
            await expect(dialog.locator('[data-a=no]')).to_be_focused()
            self.assertEqual(show.writes, [])
            await page.keyboard.press('Escape')
            await expect(page.locator('dialog[open]')).to_have_count(0)
            await expect(primary).to_be_focused()
            await expect(page.locator('#guideStatus')).to_have_text('另一位编导正在控制')
            self.assertEqual(show.writes, [])
            # Cancel is focused by default; Tab moves to confirm.
            await page.keyboard.press('Enter')
            await expect(dialog).to_be_visible()
            await page.keyboard.press('Tab')
            await expect(dialog.locator('[data-a=yes]')).to_be_focused()
            await page.keyboard.press('Enter')
            await expect(primary).to_have_text('开始会议')
            self.assertTrue(await page.evaluate('KunyuRehearsal.status().writable'))
            self.assertEqual(show.writes, [('POST', 'api/show/command', 'lease_takeover')])
            self.assertEqual(show.errors, [])
        finally:
            show.release.set(); show.allow_opening.set()
            if hasattr(show, 'context'): await show.context.close()

    async def test_failed_takeover_closes_dialog_and_can_retry(self):
        for fault, copy in ((500, '接管失败，请稍后重试'), (409, '另一位编导正在控制'), ('network', None)):
            with self.subTest(fault=fault):
                show = Show(owner='other', saved=True, fault='healthy', takeover_fault=fault)
                try:
                    page = await show.open(self.browser, (1366, 768), entry=DEFAULT_ENTRY)
                    primary = page.locator('#guideNext')
                    await expect(primary).to_have_text('接管播控')
                    await show.click('#guideNext', '接管播控')
                    await expect(page.locator('dialog.ma-confirm[open]')).to_be_visible()
                    await show.click('dialog.ma-confirm[open] [data-a=yes]')
                    await expect(page.locator('dialog[open]')).to_have_count(0)
                    await expect(primary).to_have_text('接管播控', timeout=6000)
                    await expect(primary).to_be_enabled()
                    if copy:
                        await expect(page.locator('#guideStatus')).to_contain_text(copy)
                    else:
                        await expect(page.locator('#guideStatus')).not_to_have_text('')
                    self.assertFalse(await page.evaluate('KunyuRehearsal.status().writable'))
                    self.assertEqual(len(show.takeover_attempts), 1)
                    show.takeover_fault = None
                    await show.click('#guideNext', '接管播控')
                    await expect(page.locator('dialog.ma-confirm[open]')).to_be_visible()
                    await show.click('dialog.ma-confirm[open] [data-a=yes]')
                    await expect(primary).to_have_text('开始会议')
                    self.assertTrue(await page.evaluate('KunyuRehearsal.status().writable'))
                    self.assertEqual([a for _, _, a in show.writes], ['lease_takeover', 'lease_takeover'])
                    self.assertEqual(show.errors, [])
                finally:
                    show.release.set(); show.allow_opening.set()
                    if hasattr(show, 'context'): await show.context.close()

    async def test_takeover_confirmation_aborts_when_holder_changes(self):
        show = Show(owner='other', saved=True, fault='healthy')
        try:
            page = await show.open(self.browser, (1366, 768), entry=DEFAULT_ENTRY)
            primary = page.locator('#guideNext')
            await expect(primary).to_have_text('接管播控')
            await show.click('#guideNext', '接管播控')
            await expect(page.locator('dialog.ma-confirm[open]')).to_be_visible()
            old = show.lease_id
            show.lease_id = old + '-new'
            await show.click('dialog.ma-confirm[open] [data-a=yes]')
            await expect(page.locator('dialog[open]')).to_have_count(0)
            await expect(page.locator('#guideStatus')).to_contain_text('播控已变化，未接管')
            await expect(primary).to_have_text('接管播控')
            self.assertFalse(await page.evaluate('KunyuRehearsal.status().writable'))
            self.assertEqual(show.writes, [])
            self.assertEqual(show.takeover_attempts, [])
            self.assertEqual(show.errors, [])
        finally:
            show.release.set(); show.allow_opening.set()
            if hasattr(show, 'context'): await show.context.close()

    async def test_takeover_auto_connects_online_unconnected_stage(self):
        show = AvatarConnectShow(owner='other', saved=True, stage_open=True)
        try:
            page = await show.open(self.browser, (1440, 900), entry=DEFAULT_ENTRY)
            primary = page.locator('#guideNext')
            await expect(primary).to_have_text('接管播控')
            await show.click('#guideNext', '接管播控')
            await expect(page.locator('dialog.ma-confirm[open]')).to_be_visible()
            await show.click('dialog.ma-confirm[open] [data-a=yes]')
            await expect(primary).to_have_text('开始会议')
            await self.wait_sync(lambda: len(show.avatar_actions) == 1)
            self.assertEqual(show.avatar_actions[0]['action'], 'avatar_start')
            self.assertEqual(show.avatar_actions[0]['args'], {})
            self.assertEqual(show.avatar_actions[0]['lease_id'], show.lease_id)
            await expect(page.locator('#guideStage')).to_have_text('观众画面：已确认')
            self.assertEqual(show.writes, [
                ('POST', 'api/show/command', 'lease_takeover'),
                ('POST', 'api/show/command', 'avatar_start')])
            self.assertTrue(await page.evaluate('KunyuRehearsal.state.avatar.desired') == 'connected')
            # 幂等：媒体已连后再次调用自动连接不会再发第二条命令。
            self.assertFalse(await page.evaluate('window.KunyuDirectorConnectAvatar()'))
            await asyncio.sleep(0.2)
            self.assertEqual(len(show.avatar_actions), 1)
            self.assertEqual(show.errors, [])
        finally:
            show.release.set(); show.allow_opening.set()
            if hasattr(show, 'context'):
                await show.context.close()

    async def test_takeover_does_not_claim_orphan_media_confirmed_or_restart_it(self):
        show = AvatarConnectShow(owner='other', saved=True, stage_open=True,
                                 orphan=True, orphan_frames=12)
        try:
            page = await show.open(self.browser, (1440, 900), entry=DEFAULT_ENTRY)
            primary = page.locator('#guideNext')
            await expect(primary).to_have_text('接管播控')
            # 无连接意图的旧媒体不能继续宣称“观众画面：已确认”（#935）。
            await expect(page.locator('#guideStage')).to_have_text('观众画面：未确认')
            await show.click('#guideNext', '接管播控')
            await expect(page.locator('dialog.ma-confirm[open]')).to_be_visible()
            await show.click('dialog.ma-confirm[open] [data-a=yes]')
            await expect(primary).to_have_text('开始会议')
            await asyncio.sleep(0.3)
            # 既有连接（conn=connected）不能因接管被重启；状态仍如实未确认。
            self.assertEqual(show.avatar_actions, [])
            self.assertEqual(show.writes, [('POST', 'api/show/command', 'lease_takeover')])
            await expect(page.locator('#guideStage')).to_have_text('观众画面：未确认')
            self.assertEqual(show.errors, [])
        finally:
            show.release.set(); show.allow_opening.set()
            if hasattr(show, 'context'):
                await show.context.close()

    async def test_takeover_aligns_lowband_orphan_media_without_restart(self):
        show = AvatarConnectShow(owner='other', saved=True, stage_open=True,
                                 orphan=True, orphan_frames=0, stage_mode='lowband')
        try:
            page = await show.open(self.browser, (1440, 900), entry=DEFAULT_ENTRY)
            primary = page.locator('#guideNext')
            await expect(primary).to_have_text('接管播控')
            await expect(page.locator('#guideStage')).to_have_text('观众画面：未确认')
            await show.click('#guideNext', '接管播控')
            await expect(page.locator('dialog.ma-confirm[open]')).to_be_visible()
            await show.click('dialog.ma-confirm[open] [data-a=yes]')
            await expect(primary).to_have_text('开始会议')
            await self.wait_sync(lambda: len(show.avatar_actions) == 1)
            self.assertEqual(show.avatar_actions[0]['action'], 'avatar_start')
            await expect(page.locator('#guideStage')).to_have_text('观众画面：已确认')
            self.assertEqual(show.writes, [
                ('POST', 'api/show/command', 'lease_takeover'),
                ('POST', 'api/show/command', 'avatar_start')])
            self.assertEqual(show.errors, [])
        finally:
            show.release.set(); show.allow_opening.set()
            if hasattr(show, 'context'):
                await show.context.close()

    async def test_zero_video_frames_are_not_confirmed_in_guide(self):
        show = AvatarConnectShow(owner='me', saved=True, stage_open=True, zero_frames=True)
        try:
            page = await show.open(self.browser, (1440, 900), entry=DEFAULT_ENTRY)
            await expect(page.locator('#guideStage')).to_have_text('观众画面：未确认')
            self.assertEqual(show.writes, [])
            self.assertEqual(show.avatar_actions, [])
            self.assertEqual(show.errors, [])
        finally:
            show.release.set(); show.allow_opening.set()
            if hasattr(show, 'context'):
                await show.context.close()

    async def test_takeover_reconnects_when_media_intent_connected_but_transport_lost(self):
        show = AvatarConnectShow(owner='other', saved=True, stage_open=True, intent_lost=True)
        try:
            page = await show.open(self.browser, (1440, 900), entry=DEFAULT_ENTRY)
            primary = page.locator('#guideNext')
            await expect(primary).to_have_text('接管播控')
            await show.click('#guideNext', '接管播控')
            await expect(page.locator('dialog.ma-confirm[open]')).to_be_visible()
            await show.click('dialog.ma-confirm[open] [data-a=yes]')
            await expect(primary).to_have_text('开始会议')
            await self.wait_sync(lambda: len(show.avatar_actions) == 1)
            self.assertEqual(show.avatar_actions[0]['action'], 'avatar_reconnect')
            self.assertEqual(show.avatar_actions[0]['args'], {})
            await expect(page.locator('#guideStage')).to_have_text('观众画面：已确认')
            self.assertEqual(show.writes, [
                ('POST', 'api/show/command', 'lease_takeover'),
                ('POST', 'api/show/command', 'avatar_reconnect')])
            self.assertEqual(show.errors, [])
        finally:
            show.release.set(); show.allow_opening.set()
            if hasattr(show, 'context'):
                await show.context.close()

    async def test_takeover_with_offline_stage_connects_when_stage_opens_later(self):
        show = AvatarConnectShow(owner='other', saved=True, stage_open=False)
        try:
            page = await show.open(self.browser, (1366, 768), entry=DEFAULT_ENTRY)
            primary = page.locator('#guideNext')
            await expect(primary).to_have_text('接管播控')
            await show.click('#guideNext', '接管播控')
            await expect(page.locator('dialog.ma-confirm[open]')).to_be_visible()
            await show.click('dialog.ma-confirm[open] [data-a=yes]')
            await expect(primary).to_have_text('开始会议')
            # 舞台离线时不能把 desired 写成连接中，也不应提前发 avatar_start。
            await asyncio.sleep(0.3)
            self.assertEqual(show.writes, [('POST', 'api/show/command', 'lease_takeover')])
            self.assertEqual(show.avatar_actions, [])
            show.stage_open = True
            await page.evaluate('KunyuRehearsal.freshState()')
            await page.evaluate('KunyuRehearsal.freshState()')
            await self.wait_sync(lambda: len(show.avatar_actions) == 1, 5)
            self.assertEqual(show.avatar_actions[0]['action'], 'avatar_start')
            await expect(page.locator('#guideStage')).to_have_text('观众画面：已确认')
            self.assertEqual(show.writes, [
                ('POST', 'api/show/command', 'lease_takeover'),
                ('POST', 'api/show/command', 'avatar_start')])
            self.assertEqual(show.errors, [])
        finally:
            show.release.set(); show.allow_opening.set()
            if hasattr(show, 'context'):
                await show.context.close()

    async def test_new_session_auto_acquire_connects_once_and_does_not_regress(self):
        show = AvatarConnectShow(owner='', saved=True, stage_open=True)
        try:
            page = await show.open(self.browser, (1366, 768), entry=DEFAULT_ENTRY)
            primary = page.locator('#guideNext')
            await expect(primary).to_have_text('开始会议')
            await self.wait_sync(lambda: len(show.avatar_actions) == 1, 5)
            self.assertEqual(show.avatar_actions[0]['action'], 'avatar_start')
            await expect(page.locator('#guideStage')).to_have_text('观众画面：已确认')
            await page.evaluate('KunyuRehearsal.freshState()')
            await page.evaluate('KunyuRehearsal.freshState()')
            await asyncio.sleep(0.2)
            self.assertEqual(show.writes, [
                ('POST', 'api/show/command', 'lease_acquire'),
                ('POST', 'api/show/command', 'avatar_start')])
            self.assertEqual(show.errors, [])
        finally:
            show.release.set(); show.allow_opening.set()
            if hasattr(show, 'context'):
                await show.context.close()

    async def test_same_actor_duplicated_tab_requires_confirmation_and_takes_over(self):
        show = Show(owner='', saved=True, fault='healthy', rotate_takeover_lease=True, return_enabled=True)
        other = None
        try:
            page = await show.open(self.browser, (1440, 900), entry=DEFAULT_ENTRY)
            primary = page.locator('#guideNext')
            await expect(primary).to_have_text('开始会议')
            self.assertTrue(await page.evaluate('KunyuRehearsal.status().writable'))
            self.assertEqual([a for _, _, a in show.writes], ['lease_acquire'])
            old_lease, old_actor = show.lease_id, show.actor
            stored = await page.evaluate("""() => ({
              actor: sessionStorage.getItem('kunyu_show_actor_v1') || '',
              lease: sessionStorage.getItem('kunyu_console_tab_control_v2') || '',
              hint: localStorage.getItem('kunyu_director_return_hint_v1:/kunyu/console-next.html') || '',
            })""")
            self.assertEqual(stored['actor'], old_actor)
            self.assertTrue(stored['lease'])
            self.assertTrue(stored['hint'])
            # Duplicating a tab copies sessionStorage; the old tab still holds the
            # per-actor lock, so the copy is read-only until explicit takeover.
            other = await show.context.new_page()
            other.on('pageerror', lambda error: show.errors.append(str(error)))
            await other.add_init_script("""(() => {
              if (window !== top || location.hostname !== 'novice.test' || sessionStorage.getItem('__dup')) return;
              sessionStorage.setItem('kunyu_show_actor_v1', %s);
              sessionStorage.setItem('kunyu_console_tab_control_v2', %s);
              sessionStorage.setItem('__dup', '1');
            })()""" % (json.dumps(stored['actor']), json.dumps(stored['lease'])))
            await other.goto(DEFAULT_ENTRY)
            second = other.locator('#guideNext')
            await expect(second).to_have_text('接管播控', timeout=8000)
            await expect(other.locator('#guideStatus')).to_have_text('另一位编导正在控制')
            self.assertFalse(await other.evaluate('KunyuRehearsal.status().writable'))
            await other.locator('#guideNext').click()
            await expect(other.locator('dialog.ma-confirm[open]')).to_be_visible()
            await other.locator('dialog.ma-confirm[open] [data-a=no]').click()
            await expect(other.locator('dialog[open]')).to_have_count(0)
            await expect(second).to_have_text('接管播控')
            self.assertFalse(await other.evaluate('KunyuRehearsal.status().writable'))
            self.assertEqual(show.lease_id, old_lease)
            self.assertEqual([a for _, _, a in show.writes], ['lease_acquire'])
            await other.locator('#guideNext').click()
            await expect(other.locator('dialog.ma-confirm[open]')).to_be_visible()
            await other.locator('dialog.ma-confirm[open] [data-a=yes]').click()
            await expect(second).to_have_text('开始会议')
            self.assertTrue(await other.evaluate('KunyuRehearsal.status().writable'))
            self.assertNotEqual(show.lease_id, old_lease)
            new_actor = await other.evaluate("sessionStorage.getItem('kunyu_show_actor_v1') || ''")
            self.assertNotEqual(new_actor, old_actor)
            self.assertEqual([a for _, _, a in show.writes], ['lease_acquire', 'lease_takeover'])
            # The original tab loses control when its next poll sees the new lease.
            await expect(primary).to_have_text('接管播控', timeout=6000)
            await expect(page.locator('#guideStatus')).to_have_text('另一位编导正在控制')
            self.assertFalse(await page.evaluate('KunyuRehearsal.status().writable'))
            self.assertEqual(show.errors, [])
        finally:
            if other is not None:
                try: await other.close()
                except Exception: pass
            try: await show.context.close()
            except Exception: pass

    async def test_simple_desk_advance_labels_begin_next_and_finish(self):
        show = Show(owner='me', saved=True, fault='healthy')
        try:
            page = await show.open(self.browser, (1366, 768), entry=DEFAULT_ENTRY)
            await expect(page.locator('#guideNext')).to_have_text('开始会议')
            show.live = True
            show.rev += 1
            await page.evaluate('Promise.all([KunyuRehearsal.freshState(),agendaBoard.refresh()])')
            await expect(page.locator('#guideTitle')).to_have_text('开场致辞')
            await expect(page.locator('#guideNext')).to_have_text('下一步：季度回顾')
            show.release.set()
            await show.click('#guideNext', '下一步：季度回顾')
            await expect(page.locator('#guideTitle')).to_have_text('季度回顾')
            await expect(page.locator('#guideNext')).to_have_text('下一步：总结与闭幕')
            await show.click('#guideNext', '下一步：总结与闭幕')
            await expect(page.locator('#guideTitle')).to_have_text('总结与闭幕')
            await expect(page.locator('#guideNext')).to_have_text('结束会议')
            await show.click('#guideNext', '结束会议')
            await expect(page.locator('dialog[open]')).to_contain_text('结束')
            await show.click('dialog[open] [data-a=no]')
            self.assertEqual(show.writes, [('POST', ADVANCE, ''), ('POST', ADVANCE, '')])
            self.assertEqual(show.errors, [])
        finally:
            show.release.set(); show.allow_opening.set()
            if hasattr(show, 'context'): await show.context.close()

    async def test_receiver_proof_failure_is_fixed_by_the_single_button(self):
        show = Show(owner='me', saved=True, fault='start')
        try:
            page = await show.open(self.browser, (1366, 768), entry=DEFAULT_ENTRY)
            await show.context.route('**/kunyu/index.html*',
                lambda route: route.fulfill(content_type='text/html', body=AUDIENCE_STAGE))
            await expect(page.locator('#guideNext')).to_have_text('开始会议')
            await expect(page.locator('#guideNext')).to_be_enabled()
            async with show.context.expect_page() as opened:
                await show.click('#guideNext', '开始会议')
            stage = await opened.value
            await stage.wait_for_load_state('domcontentloaded')
            await stage.bring_to_front()
            await asyncio.wait_for(show.opening.wait(), 10)
            show.allow_opening.set()
            await page.bring_to_front()
            await expect(page.locator('#guideNext')).to_have_text('下一步：季度回顾', timeout=10000)
            self.assertEqual(show.writes, [('POST', START, '')])
            await stage.evaluate('window.__pausedAudio=true')
            await page.evaluate('Promise.all([KunyuRehearsal.freshState(),agendaBoard.refresh()])')
            await expect(page.locator('#guideNext')).not_to_have_text('核对观众大屏')
            await expect(page.locator('#guideNext')).to_have_text('继续')
            await expect(page.locator('#guideStatus')).to_contain_text('大屏声音尚未播放')
            show.release.set()
            await show.click('#guideNext', '继续')
            await page.wait_for_timeout(250)
            await stage.evaluate('window.__pausedAudio=false')
            # Fixing the receipt restores the stage proof; it is never consent
            # to advance the cue without the explicit next-step confirmation.
            await expect(page.locator('#guideNext')).to_have_text('下一步：季度回顾', timeout=10000)
            await expect(page.locator('#guideTitle')).to_have_text('开场致辞')
            self.assertEqual(show.writes, [('POST', START, '')])
            await show.click('#guideNext', '下一步：季度回顾')
            await expect(page.locator('#guideNextDialog')).to_be_visible()
            await page.locator('#guideNextConfirm').click()
            await expect(page.locator('#guideTitle')).to_have_text('季度回顾', timeout=10000)
            await expect(page.locator('#guideNext')).to_have_text('下一步：总结与闭幕')
            self.assertEqual(show.writes, [('POST', START, ''), ('POST', ADVANCE, '')])
            await stage.close()
            await page.bring_to_front()
            await page.evaluate('Promise.all([KunyuRehearsal.freshState(),agendaBoard.refresh()])')
            await expect(page.locator('#guideNext')).to_have_text('重新打开大屏')
            await expect(page.locator('#guideStatus')).to_contain_text('大屏已关闭')
            async with show.context.expect_page() as reopened:
                await show.click('#guideNext', '重新打开大屏')
            stage2 = await reopened.value
            await stage2.wait_for_load_state('domcontentloaded')
            await page.bring_to_front()
            # Restoring the audience receipt must not silently advance the cue;
            # advancing stays an explicit next-step confirmation.
            await expect(page.locator('#guideTitle')).to_have_text('季度回顾', timeout=10000)
            await expect(page.locator('#guideNext')).to_have_text('下一步：总结与闭幕')
            self.assertEqual(show.writes, [('POST', START, ''), ('POST', ADVANCE, '')])
            await show.click('#guideNext', '下一步：总结与闭幕')
            await expect(page.locator('#guideNextDialog')).to_be_visible()
            await page.locator('#guideNextConfirm').click()
            await expect(page.locator('#guideTitle')).to_have_text('总结与闭幕', timeout=10000)
            await expect(page.locator('#guideNext')).to_have_text('结束会议')
            self.assertEqual(show.writes, [('POST', START, ''), ('POST', ADVANCE, ''), ('POST', ADVANCE, '')])
            self.assertEqual(show.errors, [])
        finally:
            show.release.set(); show.allow_opening.set()
            if hasattr(show, 'context'): await show.context.close()

    async def test_start_popup_blocked_keeps_the_same_single_button(self):
        show = Show(owner='me', saved=True, fault='healthy')
        try:
            page = await show.open(self.browser, (390, 844), entry=DEFAULT_ENTRY)
            primary = page.locator('#guideNext')
            await expect(primary).to_have_text('开始会议')
            await expect(primary).to_be_enabled()
            await page.evaluate('window.open=()=>null')
            await show.click('#guideNext', '开始会议')
            await expect(page.locator('#guideStatus')).to_contain_text('允许本站弹窗')
            await expect(primary).to_have_text('开始会议')
            await expect(primary).to_be_enabled()
            await expect(page.locator('dialog[open]')).to_have_count(0)
            self.assertEqual(show.writes, [])
            self.assertEqual(show.errors, [])
        finally:
            show.release.set(); show.allow_opening.set()
            if hasattr(show, 'context'): await show.context.close()

    async def test_demo_banner_takes_control_in_one_click(self):
        # #682: the banner promises control, so one click must end leased, not read-only.
        for size in ((390, 844), (1440, 900)):
            show = Show(owner='', rollback=True, fault='pending')
            try:
                page = await self.open_demo(show, size)
                link = page.locator('.rehearsal-bar a')
                self.assertIn('takeover=1', await link.get_attribute('href') or '')
                await link.click()
                await expect(page.locator('#rbLease')).to_have_text('已接管', timeout=8000)
                await expect(page.locator('#rbReadonly')).to_be_hidden()
                self.assertTrue(await page.evaluate('() => window.KunyuRehearsal.status().writable'))
                await expect(page.locator('#directorGuide')).to_be_visible()
                self.assertEqual(await page.evaluate('document.body.dataset.guide||""'), 'local')
                await page.locator('#guideDetails summary').click()
                await page.locator('#guideAdvanced').click()
                await expect(page.locator('#studioLayout')).to_be_visible()
                await expect(page.locator('#take')).to_be_enabled()
                for selector in ('#take', '#back', '#black', '#panic'):
                    self.assertFalse(await page.locator(selector).is_disabled(), selector)
                self.assertIn(('POST', 'api/show/command', 'lease_acquire'), show.writes)
                self.assertEqual([e for e in show.errors if isinstance(e, str)], [])
            finally:
                show.release.set(); show.allow_opening.set()
                if hasattr(show, 'context'): await show.context.close()

    async def test_demo_banner_says_why_it_kept_read_only(self):
        show = Show(owner='other', rollback=True)
        try:
            page = await self.open_demo(show)
            link = page.locator('.rehearsal-bar a')
            await link.click()
            await expect(page.locator('#rbLease')).to_have_text('别人在控制', timeout=8000)
            await expect(page.locator('#message')).to_contain_text('另一位编导正在控制')
            self.assertEqual(show.writes, [])
        finally:
            show.release.set(); show.allow_opening.set()
            if hasattr(show, 'context'): await show.context.close()

    async def test_deck_preview_pager_is_private_and_accessible_at_desktop_and_mobile(self):
        deck = dict(id='b' * 32, title='年度工作简报', startPage=2, pages=4)
        plan = {**PLAN, 'cues': [{**PLAN['cues'][0], 'deck': deck}, *PLAN['cues'][1:]]}

        async def check(show, page):
            width = page.viewport_size['width']
            pager = page.locator('#guideDeckPager')
            await expect(page.locator('#guideSurface')).to_be_visible()
            await expect(pager).to_be_visible()
            await expect(page.locator('#guideArt')).to_be_visible()
            await expect(page.locator('#guideArt')).to_have_attribute(
                'src', re.compile(r'/api/show/decks/b{32}/2\.jpg$'))
            await expect(page.locator('#guideDeckPage')).to_have_text('2 / 4')
            await expect(page.locator('#guideDeckPrev')).to_be_enabled()
            await expect(page.locator('#guideDeckNext')).to_be_enabled()
            await expect(page.locator('#directorGuide .primary:visible')).to_have_count(1)
            self.assertEqual(await page.locator('#directorGuide [role="tab"]:visible').count(), 0)

            await show.click('#guideDeckNext')
            await expect(page.locator('#guideDeckPage')).to_have_text('3 / 4')
            await expect(page.locator('#guideArt')).to_have_attribute(
                'src', re.compile(r'/api/show/decks/b{32}/3\.jpg$'))
            await expect(page.locator('#guideArt')).to_be_visible()
            await show.click('#guideDeckNext')
            await expect(page.locator('#guideDeckPage')).to_have_text('4 / 4')
            await expect(page.locator('#guideDeckNext')).to_be_disabled()
            await show.click('#guideDeckPrev')
            await expect(page.locator('#guideDeckPage')).to_have_text('3 / 4')
            await expect(page.locator('#guideDeckNext')).to_be_enabled()
            await show.click('#guideDeckPrev')
            await expect(page.locator('#guideDeckPage')).to_have_text('2 / 4')
            await show.click('#guideDeckPrev')
            await expect(page.locator('#guideDeckPage')).to_have_text('1 / 4')
            await expect(page.locator('#guideDeckPrev')).to_be_disabled()
            await show.click('#guideDeckNext')
            await show.click('#guideDeckNext')
            await expect(page.locator('#guideDeckPage')).to_have_text('3 / 4')

            layout = await page.evaluate("""() => {
              const surface = document.querySelector('#guideSurface').getBoundingClientRect();
              const pager = document.querySelector('#guideDeckPager').getBoundingClientRect();
              const prev = document.querySelector('#guideDeckPrev').getBoundingClientRect();
              const next = document.querySelector('#guideDeckNext').getBoundingClientRect();
              const primary = document.querySelector('#guideNext').getBoundingClientRect();
              return {
                surface: [surface.left, surface.top, surface.right, surface.bottom],
                pager: [pager.left, pager.top, pager.right, pager.bottom],
                prev: [prev.width, prev.height], next: [next.width, next.height],
                primaryTop: primary.top, primaryBottom: primary.bottom,
                height: innerHeight, overflow: document.documentElement.scrollWidth - innerWidth
              };
            }""")
            self.assertGreaterEqual(layout['prev'][0], 44, layout)
            self.assertGreaterEqual(layout['prev'][1], 44, layout)
            self.assertGreaterEqual(layout['next'][0], 44, layout)
            self.assertGreaterEqual(layout['next'][1], 44, layout)
            self.assertGreaterEqual(layout['pager'][0], layout['surface'][0] - 1, layout)
            self.assertLessEqual(layout['pager'][2], layout['surface'][2] + 1, layout)
            self.assertGreaterEqual(layout['pager'][1], layout['surface'][1] - 1, layout)
            self.assertLessEqual(layout['pager'][3], layout['surface'][3] + 1, layout)
            self.assertLessEqual(layout['overflow'], 1, layout)
            self.assertGreaterEqual(layout['primaryTop'], 0, layout)
            self.assertLessEqual(layout['primaryBottom'], layout['height'] + 1, layout)

            # Light and dark themes both keep the pager inside the 16:9 preview.
            for theme in ('dark', 'light'):
                await page.evaluate("t => { document.documentElement.dataset.theme = t; }", theme)
                await expect(pager).to_be_visible()
                self.assertLessEqual(await page.evaluate('document.documentElement.scrollWidth - innerWidth'), 1)

            # Ready mode keeps the same per-cue page and still never writes to the stage.
            await show.click('#guideDetails summary')
            await show.click('#guideFinish', '结束彩排')
            await expect(page.locator('#guideMode')).to_have_text('开会准备')
            await expect(page.locator('#guideSurfaceTag')).to_have_text('计划画面 · 待切换')
            await expect(page.locator('#guideDeckPage')).to_have_text('3 / 4')
            await show.click('#guideDeckNext')
            await expect(page.locator('#guideDeckPage')).to_have_text('4 / 4')
            await expect(page.locator('#guideDeckNext')).to_be_disabled()
            await show.click('#guideDeckPrev')
            await expect(page.locator('#guideDeckPage')).to_have_text('3 / 4')
            self.assertEqual(show.writes, [])
            self.assertGreaterEqual(width, 320)

        await self.matrix(check, owner='me', saved=True, fault='healthy', custom=plan,
                          sizes=[(390, 844), (1440, 900)])

    async def test_simple_desk_removes_inline_script_tools_but_keeps_full_desk_entry(self):
        async def check(show, page):
            for selector in ('#guideScriptTools', '#guideScriptEdit', '#guideScriptAi',
                             '#guideScriptReplay', '#guideScriptEditor', '#guideScriptAiPanel'):
                self.assertEqual(await page.locator(selector).count(), 0, selector)
            await expect(page.locator('#guideScriptTitle')).to_have_text('计划台词')
            await expect(page.locator('#guideScript')).to_be_visible()
            self.assertTrue((await page.locator('#guideScript').inner_text()).strip())
            await show.click('#guideDetails summary')
            await expect(page.locator('#guideEdit')).to_be_visible()
            await expect(page.locator('#guideAdvanced')).to_be_visible()
            await show.click('#guideAdvanced')
            await expect(page.locator('#studioLayout')).to_be_visible()
            await expect(page.locator('#speech')).to_have_count(1)
            self.assertEqual(await page.locator('#guideScriptAi').count(), 0)
            self.assertLessEqual(await page.evaluate('document.documentElement.scrollWidth - innerWidth'), 1)

        await self.matrix(check, owner='me', saved=True, fault='healthy',
                          sizes=[(390, 844), (1440, 900)])

    async def test_live_simple_desk_has_no_inline_script_controls_and_keeps_next_ai(self):
        async def check(show, page):
            show.release.set()
            await expect(page.locator('#guideTitle')).to_have_text('开场致辞')
            for selector in ('#guideScriptTools', '#guideScriptEdit', '#guideScriptAi',
                             '#guideScriptReplay', '#guideScriptEditor', '#guideScriptAiPanel'):
                self.assertEqual(await page.locator(selector).count(), 0, selector)
            await expect(page.locator('#guideScriptTitle')).to_have_text('计划台词')
            self.assertTrue((await page.locator('#guideScript').inner_text()).strip())
            await show.click('#guideNext', '下一步：季度回顾')
            await expect(page.locator('#guideNextDialog')).to_be_visible()
            await expect(page.locator('#guideNextInput')).to_have_value('季度回顾串词')
            await expect(page.locator('#guideNextAiStyles button').first).to_be_visible()
            await page.locator('#guideNextCancel').click()
            await expect(page.locator('#guideNextDialog')).to_be_hidden()
            self.assertEqual(show.writes, [])

        await self.matrix(check, owner='me', saved=True, live=True, fault='healthy',
                          sizes=[(390, 844), (1366, 768)])

    async def test_more_actions_shows_only_real_actions_and_ppt_material(self):
        deck = dict(id='c' * 32, title='年度工作简报', startPage=2, pages=4)
        plan = {**PLAN, 'cues': [{**PLAN['cues'][0], 'deck': deck}, *PLAN['cues'][1:]]}

        async def check(show, page):
            details = page.locator('#guideDetails')
            await show.click('#guideDetails summary')
            await expect(details).to_have_js_property('open', True)
            self.assertEqual(await page.locator('#guideDetailScript').count(), 0)
            material = page.locator('#guideMaterial')
            await expect(material).to_be_visible()
            await expect(material).to_have_text('PPT：年度工作简报 · 第 2 页')
            text = await details.inner_text()
            self.assertNotIn('数字人主持画面', text)
            self.assertNotIn('标题卡', text)
            await expect(page.locator('#guideEdit')).to_be_visible()
            await expect(page.locator('#guideAdvanced')).to_be_visible()
            # Ready: script stays in the main panel and is not repeated in 更多操作.
            await page.evaluate("document.getElementById('guideFinish').click()")
            await expect(page.locator('#guideMode')).to_have_text('开会准备')
            script = (await page.locator('#guideScript').inner_text()).strip()
            self.assertTrue(script)
            self.assertNotIn(script, await details.inner_text())
            # A non-deck cue shows no placeholder material line.
            await show.click('#guideRundown button[data-guide-cue="review"]')
            await expect(page.locator('#guideTitle')).to_have_text('季度回顾')
            await expect(material).to_be_hidden()
            self.assertNotIn('数字人主持画面', await details.inner_text())
            self.assertNotIn('标题卡', await details.inner_text())
            self.assertEqual(await page.locator('#directorGuide .primary:visible').count(), 1)
            self.assertLessEqual(await page.evaluate('document.documentElement.scrollWidth - innerWidth'), 1)

        await self.matrix(check, owner='me', saved=True, custom=plan, fault='healthy',
                          sizes=[(390, 844), (1440, 900)])

        async def live(show, page):
            show.release.set()
            details = page.locator('#guideDetails')
            await show.click('#guideDetails summary')
            await expect(details).to_have_js_property('open', True)
            self.assertEqual(await page.locator('#guideDetailScript').count(), 0)
            script = (await page.locator('#guideScript').inner_text()).strip()
            self.assertTrue(script)
            self.assertNotIn(script, await details.inner_text())
            await expect(page.locator('#guideMaterial')).to_be_hidden()
            self.assertNotIn('数字人主持画面', await details.inner_text())
            self.assertNotIn('标题卡', await details.inner_text())
            await expect(page.locator('#guideAdvanced')).to_be_visible()

        await self.matrix(live, owner='me', saved=True, live=True, fault='healthy',
                          sizes=[(390, 844), (1366, 768)])

    async def test_begin_audience_pauses_deadline_during_long_opening_prewarm(self):
        show = Show(owner='me', saved=True, fault='start')
        release = asyncio.Event()
        try:
            page = await show.open(self.browser, (1366, 768), entry=DEFAULT_ENTRY)
            await show.context.route('**/kunyu/index.html*',
                lambda route: route.fulfill(content_type='text/html', body=AUDIENCE_STAGE))
            started = asyncio.Event()
            async def slow_line(route):
                body = route.request.post_data_json or {}
                if body.get('kind') == 'opening' and '开场致辞串词' in body.get('text', ''):
                    started.set()
                    await release.wait()
                await route.fulfill(json={'code': 0, 'data': {'status': 'built'}})
            await show.context.route('**/kunyu/api/show/fixed-cache/line', slow_line)
            await page.evaluate("""() => {
              window.__clockOffset = 0;
              const perf = performance.now.bind(performance);
              performance.now = () => perf() + window.__clockOffset;
              const dateNow = Date.now.bind(Date);
              Date.now = () => dateNow() + window.__clockOffset;
              const nativeSetTimeout = window.setTimeout;
              window.setTimeout = function(fn, ms, ...args) {
                return nativeSetTimeout.call(this, fn, ms === 14000 ? 2000 : ms, ...args);
              };
              window.__advanceClock = ms => { window.__clockOffset += ms; };
            }""")
            await expect(page.locator('#guideNext')).to_have_text('开始会议')
            async with show.context.expect_page() as opened:
                await show.click('#guideNext', '开始会议')
            stage = await opened.value
            await stage.wait_for_load_state('domcontentloaded')
            await stage.bring_to_front()
            await asyncio.wait_for(started.wait(), 10)
            # Start is now inside await openingReady with the intent timer paused.
            await expect(page.locator('#guideStatus')).to_contain_text('正在准备开场语音', timeout=5000)
            # A 310-char opening prewarm can exceed the 14s receipt deadline.
            await page.evaluate('window.__advanceClock(16000)')
            await page.wait_for_timeout(2200)
            status = await page.locator('#guideStatus').inner_text()
            self.assertNotIn('未收到大屏回执', status)
            self.assertNotIn('本次未开会', status)
            self.assertEqual(status, '正在准备开场语音…')
            release.set()
            await asyncio.wait_for(show.opening.wait(), 10)
            await page.bring_to_front()
            show.allow_opening.set()
            await expect(page.locator('#guideMode')).to_have_text('会议进行中', timeout=10000)
            self.assertEqual(show.writes, [('POST', START, '')])
            self.assertEqual(show.errors, [])
        finally:
            release.set(); show.release.set(); show.allow_opening.set()
            if hasattr(show, 'context'):
                await show.context.close()

    async def test_failed_auto_acquire_backs_off_and_offers_clickable_takeover(self):
        for status in (403, 500):
            with self.subTest(status=status):
                show = Show(owner='', saved=True, fault='healthy', acquire_fault=status)
                try:
                    page = await show.open(self.browser, (1366, 768), entry=DEFAULT_ENTRY)
                    primary = page.locator('#guideNext')
                    await expect(primary).to_have_text('接管播控', timeout=6000)
                    await expect(primary).to_be_enabled()
                    await expect(page.locator('#guideStatus')).to_contain_text('接管失败')
                    first = len(show.acquire_attempts)
                    self.assertGreaterEqual(first, 1)
                    await page.wait_for_timeout(4200)
                    if status == 403:
                        self.assertEqual(len(show.acquire_attempts), first,
                                         '401/403 acquire kept hammering the server')
                    else:
                        self.assertLessEqual(len(show.acquire_attempts), first + 1,
                                             'transient acquire failure retried without backoff')
                    show.acquire_fault = None
                    await show.click('#guideNext', '接管播控')
                    await expect(primary).to_have_text('开始会议', timeout=6000)
                    self.assertTrue(await page.evaluate('KunyuRehearsal.status().writable'))
                finally:
                    show.release.set(); show.allow_opening.set()
                    if hasattr(show, 'context'):
                        await show.context.close()

    async def test_local_stage_open_prefers_tab_rundown_over_shared_last(self):
        show = Show(owner='me', saved=True, fault='healthy')
        try:
            page = await show.open(self.browser, (1366, 768), entry=ENTRY)
            show.disconnected = True
            await page.evaluate('KunyuRehearsal.freshState()')
            await page.locator('#guideDetailTitle').click()
            await expect(page.locator('#guideRemote')).to_be_visible()
            # Another tab switched the shared browser-wide "last rundown".
            await page.evaluate("localStorage.setItem('kunyu.last-rundown.v1','other-rundown')")
            async def placeholder(route):
                await route.fulfill(content_type='text/html; charset=utf-8',
                                    body='<title>isolated audience</title>')
            await show.context.route('**/kunyu/index.html*', placeholder)
            async with page.expect_popup() as opened:
                await show.click('#guideRemote', '另开投屏窗口')
            popup = await opened.value
            await popup.wait_for_url('**/index.html*')
            self.assertIn('rundown_id=' + RUN, popup.url)
            self.assertNotIn('other-rundown', popup.url)
            self.assertEqual(show.writes, [])
            self.assertEqual(show.errors, [])
        finally:
            show.release.set(); show.allow_opening.set()
            if hasattr(show, 'context'):
                await show.context.close()

    async def test_blocked_stage_popup_does_not_claim_stage_opened(self):
        show = Show(owner='me', saved=True, fault='healthy')
        try:
            page = await show.open(self.browser, (1366, 768), entry=ENTRY)
            show.disconnected = True
            await page.evaluate('KunyuRehearsal.freshState()')
            await page.locator('#guideDetailTitle').click()
            await expect(page.locator('#guideRemote')).to_be_visible()
            await page.evaluate('window.open=()=>null')
            await show.click('#guideRemote', '另开投屏窗口')
            await expect(page.locator('#guideNext')).to_have_text('在本页打开画面')
            await expect(page.locator('#guideStatus')).not_to_contain_text('大屏页已打开')
            await expect(page.locator('#guideScriptNotice')).to_contain_text('允许本站弹窗')
            self.assertEqual(show.writes, [])
            self.assertEqual(show.errors, [])
        finally:
            show.release.set(); show.allow_opening.set()
            if hasattr(show, 'context'):
                await show.context.close()

    async def test_safe_screen_during_audience_proof_reports_safe_reason(self):
        show = Show(owner='me', saved=True, fault='start')
        try:
            page = await show.open(self.browser, (1366, 768), entry=DEFAULT_ENTRY)
            await show.context.route('**/kunyu/index.html*',
                lambda route: route.fulfill(content_type='text/html', body=AUDIENCE_STAGE))
            await expect(page.locator('#guideNext')).to_have_text('开始会议')
            async with show.context.expect_page() as opened:
                await show.click('#guideNext', '开始会议')
            stage = await opened.value
            await stage.wait_for_load_state('domcontentloaded')
            await stage.bring_to_front()
            await asyncio.wait_for(show.opening.wait(), 10)
            show.allow_opening.set()
            await page.bring_to_front()
            await expect(page.locator('#guideNext')).to_have_text('下一步：季度回顾', timeout=10000)
            await stage.close()
            await page.bring_to_front()
            await page.evaluate('Promise.all([KunyuRehearsal.freshState(),agendaBoard.refresh()])')
            await expect(page.locator('#guideNext')).to_have_text('重新打开大屏')
            safe_trigger = asyncio.Event()
            original_state = show.state
            def safe_state():
                state = original_state()
                state['program'] = {'scene': 'holding', 'data': {}, 'since': state['revision'], 'prev': []}
                state['audio']['muted'] = True
                state['captions']['visible'] = False
                return state
            async def reopen_safe(route):
                show.state = safe_state
                safe_trigger.set()
                await route.fulfill(content_type='text/html', body=AUDIENCE_STAGE)
            await show.context.route('**/kunyu/index.html*', reopen_safe)
            async with show.context.expect_page() as reopened:
                await show.click('#guideNext', '重新打开大屏')
            stage2 = await reopened.value
            await asyncio.wait_for(safe_trigger.wait(), 8)
            await expect(page.locator('#guideStatus')).to_contain_text('已切安全画面，未切换环节', timeout=8000)
            self.assertNotIn('控制权或会议状态已改变', await page.locator('#guideStatus').inner_text())
            self.assertEqual(show.writes, [('POST', START, '')])
            self.assertEqual(show.errors, [])
        finally:
            show.release.set(); show.allow_opening.set()
            if hasattr(show, 'context'):
                await show.context.close()
