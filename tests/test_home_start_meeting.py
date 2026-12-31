"""主页「开始会议」到编导台开会/结束闭环，以及每场会议独立 session。

- 静态契约：主页入口、会话存储键、返回主页与租约/回执隔离。
- 浏览器（Playwright，隔离 aiohttp 实例）：旧会议残留不进入新会议；刷新恢复当前；
  两个标签页同一场一致；主页 → 开会准备 → 开始 → 下一步 → 结束 → 回主页 → 再开新会。
  服务端会议/播控接口是测试替身，静态页和真实浏览器。不连接 150 或生产库。
"""
import asyncio
import json
import mimetypes
import os
import re
import tempfile
import time
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, parse_qs

from aiohttp import web

REPO_ROOT = Path(__file__).resolve().parents[1]
WEB = REPO_ROOT / "web"

try:
    from playwright.async_api import async_playwright, expect
except ImportError:  # pragma: no cover
    async_playwright = None
    expect = None

SESSION_STORE = "kunyu.session.workspace.v1."
OLD_KEYS = {
    "kunyu.demo.workspace": json.dumps({"rundownId": "old-a", "plan": json.dumps({"schema": "kunyu-kickoff-plan/1", "cues": []}), "drafts": []}),
    "kunyu.console.agenda": json.dumps({"schema": "kunyu-kickoff-plan/1", "cues": [{"id": "old", "title": "旧会议环节"}]}),
    "kunyu.demo.plan": json.dumps({"schema": "kunyu-kickoff-plan/1", "cues": [{"id": "old", "title": "旧会议环节"}]}),
    "kunyu.simple-opening.v1": json.dumps({"rundown_id": "old-a", "plan_sha256": "0" * 64, "plan_version": 1, "attempt_id": "old-attempt"}),
    "kunyu.rundown.check": json.dumps({"meeting_key": "old-meeting", "rundown_id": "old-a", "plan_version": 1, "from_cue_id": "old", "to_cue_id": "old2", "expected_revision": 1}),
    "kunyu_console_tab_control_v2": json.dumps({"id": "old-lease", "actor": "old-actor", "run": "old-run"}),
}

STAGE_LOCAL = """<!doctype html><html><body>
<audio id="audio"></audio><video id="video"></video>
<script>
window.__kunyuViewerAudio={owner:true,localMuted:false,avatarOwnerMuted:false};
const audio=document.getElementById('audio'), video=document.getElementById('video');
window.__track={readyState:'live',enabled:true,muted:false};
const stream={getAudioTracks:()=>[window.__track],getVideoTracks:()=>[window.__track]};
const started=performance.now();
Object.defineProperties(audio,{srcObject:{get:()=>stream},paused:{get:()=>false},ended:{get:()=>false},
  muted:{get:()=>false},volume:{get:()=>1},readyState:{get:()=>4},
  currentTime:{get:()=>(performance.now()-started)/1000}});
Object.defineProperties(video,{srcObject:{get:()=>stream},paused:{get:()=>false},ended:{get:()=>false},
  readyState:{get:()=>4},videoWidth:{get:()=>1280},videoHeight:{get:()=>720}});
const state=()=>parent.KunyuRehearsal?.state||{};
window.ShowAgent={status:()=>{const s=state();return {
  page:'index.html',role:'stage',viewer:false,accepted:true,transport:'ws',
  viewport:{visible:true,width:window.innerWidth||640,height:window.innerHeight||360},
  applied_revision:s.revision,conn:s.avatar?.conn||'connected',sessionid:s.avatar?.sessionid||'sid-local',
  video:{presented:true,width:1280,height:720,last_frame_age_ms:0},
  program_scene:s.program?.scene||'avatar_live',speaking:false,
  muted:false,server_muted:false,output_local_muted:false
};}};
fetch('/__test/local-stage-ready',{method:'POST'}).catch(()=>{});
</script></body></html>"""


def plan_hash(plan):
    # Mirrors host-rundown.js canonical JSON digest for the test server only when needed.
    import hashlib
    def canon(value):
        if isinstance(value, list):
            return '[' + ','.join(canon(v) for v in value) + ']'
        if isinstance(value, dict):
            return '{' + ','.join(json.dumps(k) + ':' + canon(value[k]) for k in sorted(value)) + '}'
        return json.dumps(value, ensure_ascii=False)
    return hashlib.sha256(canon(plan).encode('utf-8')).hexdigest()


class FakeBackend:
    def __init__(self):
        self.plans = {}
        self.rev = 10
        self.lease = None
        self.lease_seq = 0
        self.honor_ttl = False
        self.live = False
        self.done = False
        self.agenda = []
        self.current = 0
        self.meeting_key = ''
        self.instance_id = ''
        self.started_at = None
        self.ended_at = None
        self.archives = {}
        self.rundown_id = ''
        self.plan_version = 0
        self.avatar_connected = False
        self.stage_online = False
        self.graphic_program = None
        self.graphic_preview = None
        self.commands = []
        self.start_posts = []
        self.advance_posts = []
        self.end_posts = []
        self.paths = []
        self.tokens = {}
        self.token_seq = 0
        self.exchanges = []

    def reset(self):
        self.__init__()
        self.seed_plan('old-a', '旧会议环节')

    def now_ms(self):
        return int(time.time() * 1000)

    def lease_ttl_ms(self, body):
        if not self.honor_ttl:
            return 300000
        raw = (body.get('args') or {}).get('ttl_sec')
        try:
            ttl = float(raw)
        except (TypeError, ValueError):
            ttl = 300
        return max(100, min(300000, int(ttl * 1000)))

    def lease_view(self):
        if not self.lease:
            return None
        if self.lease.get('expires_at', 0) < self.now_ms():
            self.lease = None
            return None
        return dict(self.lease)

    def state(self):
        lease = self.lease_view()
        active = self.live and not self.done
        cue_id = ''
        if active and self.agenda and 0 <= self.current < len(self.agenda):
            cue_id = self.agenda[self.current].get('id', '')
        program = {'scene': 'avatar_live',
                   'data': {'rundown_id': self.rundown_id, 'cue_id': cue_id} if active else {},
                   'since': self.rev, 'prev': []}
        avatar_online = self.avatar_connected
        return {
            'revision': self.rev,
            'lease': lease,
            'program': program,
            'preview': {'scene': 'avatar_live', 'data': {}},
            'graphic': {'program': self.graphic_program, 'preview': self.graphic_preview},
            'display': {'presenter': 'a924-glide-b', 'voice': 'zh_meet_f01', 'bigscreen': False},
            'captions': {'visible': True, 'mode': 'all'},
            'audio': {'muted': False},
            'stage': {
                'online': self.stage_online,
                'connected': self.stage_online,
                'page': 'index.html',
                'stale': False,
                'last_seen_age_sec': 0,
                'output_local_muted': False,
                'viewport': {'visible': True, 'width': 640, 'height': 360},
                'applied_revision': self.rev,
                'mode': 'webrtc',
            },
            'meeting': {
                'running': active,
                'state': 'discussing' if active else 'closed' if self.done else 'idle',
                'instance_id': self.instance_id or None,
                'meeting_key': self.meeting_key if (active or self.done) else '',
                'event_id': self.meeting_key if (active or self.done) else None,
                'started_at': self.started_at,
                'ended_at': self.ended_at,
                'title': '新会议',
                'mode': 'live' if active else 'idle',
            },
            'avatar': {
                'desired': 'connected' if avatar_online else 'disconnected',
                'conn': 'connected' if avatar_online else 'idle',
                'sessionid': 'sid-local' if avatar_online else None,
                'stalled': False,
                'speaking': False,
                'video': {'presented': True, 'width': 1280, 'height': 720,
                          'last_frame_age_ms': 0} if avatar_online else
                         {'presented': False, 'width': 0, 'height': 0, 'last_frame_age_ms': 0},
            },
        }

    def host(self):
        if self.live and not self.done:
            state, current = 'discussing', self.current
        elif self.done:
            state, current = 'closed', self.current
        else:
            state, current = 'idle', 0
        brain = {'state': state, 'current': current, 'speaking': False, 'muted': False, 'standby': False,
                 'meeting_key': self.meeting_key if (self.live or self.done) else '',
                 'agenda': list(self.agenda) if (self.live or self.done) else [],
                 'minutes_path': '/test/minutes.md' if self.done else ''}
        return {'running': self.live, 'started_at': self.started_at, 'mode': 'live' if self.live else 'idle',
                'sessionid': 'sid-local' if self.live else None, 'brain': brain}

    def seed_plan(self, rundown_id, title='旧会议环节', version=2):
        plan = {'schema': 'kunyu-kickoff-plan/1', 'cues': [{
            'id': 'old-cue', 'title': title, 'kind': 'fixed', 'minutes': 5, 'owner': '',
            'content': '旧会议串词', 'backup': '', 'topic': '', 'question': '', 'backupQuestion': ''}]}
        record = {'rundown_id': rundown_id, 'meeting_key': '', 'actor': 'old-actor',
                  'version': version, 'plan': plan, 'updated_at': '2026-12-23T00:00:00Z',
                  'updated_by': 'old-actor'}
        self.plans[rundown_id] = record
        return record

    def start_agenda(self, plan):
        active = [c for c in plan.get('cues', []) if int(c.get('minutes') or 0) > 0]
        return [{'id': c['id'], 'title': c['title'], 'minutes': c['minutes'],
                 'type': c.get('kind', 'human'), 'owner': c.get('owner', ''),
                 'speaker': c.get('owner', ''), 'script': c.get('content', ''),
                 'voice': c.get('voice', '')} for c in active]


def build_app(backend):
    @web.middleware
    async def capture(request, handler):
        watched = request.path.startswith('/api/')
        raw = ''
        if watched and request.method in ('POST', 'PUT'):
            try:
                raw = (await request.read()).decode('utf-8', 'replace')
            except Exception:
                raw = ''
        response = await handler(request)
        if watched:
            payload = ''
            body = getattr(response, 'body', None)
            if body is not None:
                try:
                    payload = bytes(body).decode('utf-8', 'replace')
                except Exception:
                    payload = ''
            backend.exchanges.append({
                'method': request.method, 'path': request.path,
                'query': dict(request.query), 'request': raw,
                'status': response.status, 'response': payload,
            })
        return response
    app = web.Application(middlewares=[capture])

    def ok(data):
        return web.json_response({'code': 0, 'data': data},
                                 headers={'X-Kunyu-Server-Time-Ms': str(backend.now_ms()),
                                          'Cache-Control': 'no-store'})

    async def show_state(request):
        return ok(backend.state())

    async def show_command(request):
        body = await request.json()
        backend.commands.append(body)
        action = body.get('action')
        if action == 'lease_acquire':
            if not backend.lease_view():
                backend.lease_seq += 1
                backend.lease = {'id': f'lease-{backend.lease_seq}', 'actor': body.get('actor') or 'director',
                                 'control_run': f'run-{backend.lease_seq}',
                                 'expires_at': backend.now_ms() + backend.lease_ttl_ms(body)}
                backend.rev += 1
            elif backend.lease.get('actor') == (body.get('actor') or 'director'):
                backend.lease['expires_at'] = backend.now_ms() + backend.lease_ttl_ms(body)
            data = {'state': backend.state(), 'lease_id': backend.lease['id'],
                    'degraded': False, 'ack': {'acked': True}}
            return ok(data)
        if action in ('lease_renew', 'lease_release'):
            if action == 'lease_release':
                backend.lease = None
            elif backend.lease:
                backend.lease['expires_at'] = backend.now_ms() + backend.lease_ttl_ms(body)
            data = {'state': backend.state(), 'lease_id': backend.lease['id'] if backend.lease else '',
                    'degraded': False, 'ack': {'acked': True}}
            return ok(data)
        if action == 'avatar_start':
            backend.avatar_connected = True
            backend.rev += 1
            data = {'state': backend.state(), 'lease_id': backend.lease['id'] if backend.lease else '',
                    'degraded': False, 'ack': {'acked': True, 'delivered': True}}
            return ok(data)
        if action == 'graphic_preview':
            args = body.get('args') or {}
            backend.graphic_preview = {k: args.get(k) for k in
                ('id', 'kind', 'title', 'text', 'layout', 'page', 'pages', 'rudown_id') if args.get(k) is not None}
            backend.graphic_preview.setdefault('id', 'graphic-preview')
            backend.rev += 1
            return ok({'state': backend.state(), 'lease_id': backend.lease['id'] if backend.lease else '',
                       'degraded': False, 'ack': {'acked': True, 'delivered': True}})
        if action == 'graphic_take':
            backend.graphic_program = backend.graphic_preview
            backend.rev += 1
            return ok({'state': backend.state(), 'lease_id': backend.lease['id'] if backend.lease else '',
                       'degraded': False, 'ack': {'acked': True, 'delivered': True}})
        if action == 'graphic_clear':
            backend.graphic_program = None
            backend.rev += 1
            return ok({'state': backend.state(), 'lease_id': backend.lease['id'] if backend.lease else '',
                       'degraded': False, 'ack': {'acked': True, 'delivered': True}})
        backend.rev += 1
        return ok({'state': backend.state(), 'lease_id': backend.lease['id'] if backend.lease else '',
                   'degraded': False, 'ack': {'acked': True, 'delivered': True}})

    async def host_status(request):
        return ok(backend.host())

    async def host_end(request):
        body = await request.json()
        backend.end_posts.append(body)
        lease = backend.lease_view()
        if not backend.live or not lease or body.get('lease_id') != lease['id'] or body.get('expected_revision') != backend.rev:
            return web.json_response({'code': 'changed', 'message': 'changed'}, status=409)
        backend.live = False
        backend.done = True
        backend.ended_at = backend.now_ms()
        record = backend.plans.get(backend.rundown_id) or {}
        backend.archives[backend.meeting_key] = {
            'status': 'closed', 'meeting_key': backend.meeting_key,
            'rundown_id': backend.rundown_id, 'plan': record.get('plan'),
        }
        backend.rev += 1
        backend.lease = None
        return ok({'host_ended': True, 'stage': {'ack': {'acked': True}, 'degraded': False}})

    async def rehearsal_plan(request):
        if request.method == 'GET':
            q = request.query
            if q.get('list') in ('1', 'true'):
                plans = []
                for rid, rec in backend.plans.items():
                    if str(rid).startswith('mtg-'):
                        continue
                    plan = rec.get('plan') if isinstance(rec.get('plan'), dict) else {}
                    cues = plan.get('cues') or []
                    first = cues[0].get('title') if cues and isinstance(cues[0], dict) else ''
                    saved_title = str(rec.get('title') or '').strip()[:80]
                    title = saved_title or first or ''
                    portable = {key: value for key, value in plan.items()
                                if key not in ('stage_host', 'stage_presenter')}
                    fingerprint = json.dumps(portable, sort_keys=True, ensure_ascii=False,
                                             separators=(',', ':'))
                    meeting_key = str(rec.get('meeting_key') or '')
                    has_title = bool(saved_title)
                    key = ((meeting_key, title, fingerprint) if (has_title or meeting_key)
                           else ('rundown', rid))
                    plans.append({'rundown_id': rid, 'title': title, 'has_title': has_title,
                                  'first_cue': first or '', 'cue_count': len(cues),
                                  'updated_at': rec.get('updated_at') or '',
                                  '_key': key})
                plans.sort(key=lambda x: x.get('updated_at') or '', reverse=True)
                deduped, seen = [], set()
                for item in plans:
                    key = item.pop('_key')
                    if key in seen:
                        continue
                    seen.add(key)
                    deduped.append(item)
                return web.json_response({'plans': deduped}, headers={'Cache-Control': 'no-store'})
            if q.get('latest') in ('1', 'true'):
                record = max(backend.plans.values(), key=lambda r: (r.get('updated_at') or '', r['version']), default=None)
                return web.json_response({'plan': record, 'version': record['version'] if record else 0},
                                         headers={'Cache-Control': 'no-store'})
            rid = q.get('rundown_id', '')
            record = backend.plans.get(rid)
            if q.get('meeting_key') is not None and record and record.get('meeting_key') != q.get('meeting_key'):
                record = None
            return web.json_response({'plan': record, 'version': record['version'] if record else 0},
                                     headers={'Cache-Control': 'no-store'})
        body = await request.json()
        rid = body.get('rundown_id')
        current = backend.plans.get(rid)
        version = body.get('version')
        existing_title = str(current.get('title') or '') if current else ''
        incoming_title = body.get('title') if 'title' in body else None
        next_title = existing_title if incoming_title is None else str(incoming_title).strip()[:80]
        if current and version != current['version']:
            if (str(current.get('meeting_key') or '') == str(body.get('meeting_key') or '')
                    and current.get('plan') == body.get('plan')
                    and existing_title == next_title):
                return web.json_response({'version': current['version'], 'updated_at': current.get('updated_at'),
                                          'idempotent': True}, headers={'Cache-Control': 'no-store'})
            return web.json_response({'message': '节目单已被更新', 'code': 'rehearsal_plan_conflict',
                                      'current_version': current['version'],
                                      'updated_at': current.get('updated_at'),
                                      'updated_by': current.get('updated_by') or '',
                                      'meeting_key': current.get('meeting_key') or ''},
                                     status=409, headers={'Cache-Control': 'no-store'})
        next_version = (current['version'] + 1) if current else 1
        stamp = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        record = {'rundown_id': rid, 'meeting_key': str(body.get('meeting_key') or ''),
                  'actor': body.get('actor') or 'director', 'version': next_version,
                  'plan': body.get('plan'), 'updated_at': stamp, 'updated_by': body.get('actor') or 'director'}
        if next_title:
            record['title'] = next_title
        backend.plans[rid] = record
        return web.json_response({'version': next_version, 'updated_at': stamp},
                                 headers={'Cache-Control': 'no-store'})

    async def meeting_session_archive(request):
        key = request.match_info.get('key', '')
        record = backend.archives.get(key)
        if record is not None:
            return ok(record)
        return web.json_response({'code': 'not_found', 'message': '找不到指定会议的归档。'}, status=404)

    async def meeting_session(request):
        if request.method == 'GET':
            if not backend.live or backend.done:
                return ok(None)
            record = backend.plans.get(backend.rundown_id)
            if not record:
                return ok(None)
            return ok({'status': 'live', 'meeting_key': backend.meeting_key,
                       'version': backend.plan_version, 'rundown_id': backend.rundown_id,
                       'plan': record['plan'], 'program': backend.state()['program']['data']})
        return web.json_response({'code': 'changed', 'message': '会议或节目单已变更，请刷新后再保存。'}, status=409)

    async def rundown_start(request):
        if request.method == 'GET':
            if 'X-Show-Attempt' in request.headers or 'X-Show-Start' in request.headers:
                return ok({'state': 'pending'})
            q = request.query
            rid = q.get('rundown_id', '')
            record = backend.plans.get(rid)
            if not record or record.get('meeting_key') != '' or backend.live:
                return ok({'supported': True, 'ready': False, 'reason': 'plan_changed'})
            backend.token_seq += 1
            token = f'tok-{backend.token_seq}'
            attempt = f'att-{backend.token_seq}'
            backend.tokens[token] = rid
            return ok({'supported': True, 'ready': True, 'expected_revision': backend.rev,
                       'capture': ['none'], 'start_token': token, 'attempt_id': attempt,
                       'plan_version': record['version']})
        body = await request.json()
        backend.start_posts.append(body)
        rid = body.get('rundown_id', '')
        record = backend.plans.get(rid)
        if not record or backend.live or body.get('start_token') not in backend.tokens:
            return web.json_response({'code': 'changed', 'message': '开场条件已变化，请先核对。'}, status=409)
        backend.tokens.pop(body.get('start_token'), None)
        backend.rundown_id = rid
        backend.plan_version = record['version']
        backend.agenda = backend.start_agenda(record['plan'])
        backend.current = 0
        backend.meeting_key = 'meet-' + uuid.uuid4().hex[:16]
        backend.instance_id = uuid.uuid4().hex
        backend.started_at = backend.now_ms()
        backend.ended_at = None
        backend.live = True
        backend.done = False
        return ok({'rundown_id': rid, 'meeting_key': backend.meeting_key,
                   'instance_id': backend.instance_id, 'stage_confirmed': True,
                   'started': True, 'state': 'started', 'plan_version': record['version'],
                   'plan_sha256': body.get('plan_sha256')})

    async def rundown_advance(request):
        body = await request.json()
        backend.advance_posts.append(body)
        if not backend.live or body.get('meeting_key') != backend.meeting_key:
            return web.json_response({'code': 'rundown_changed', 'message': '会议或节目单已变化。'}, status=409)
        if body.get('expected_revision') != backend.rev:
            return web.json_response({'code': 'rundown_changed', 'message': '节目版本已变化。'}, status=409)
        if body.get('from_cue_id') != backend.agenda[backend.current]['id'] or \
                body.get('to_cue_id') != backend.agenda[backend.current + 1]['id']:
            return web.json_response({'code': 'rundown_changed', 'message': '只能推进到下一项。'}, status=409)
        backend.current += 1
        backend.rev += 1
        return ok({**body, 'meeting_key': backend.meeting_key, 'rundown_id': backend.rundown_id,
                   'revision': backend.rev, 'stage_confirmed': True, 'advanced': True})

    async def local_stage_ready(request):
        backend.stage_online = True
        backend.rev += 1
        return web.Response(status=204)

    async def generic(request):
        path = request.path
        backend.paths.append((request.method, path, request.query_string))
        if path == '/api/avatar':
            return ok({'avatars': []})
        if path == '/api/programme':
            return ok({'voice': 'zh_meet_f01', 'default_voice': 'zh_meet_f01'})
        if path == '/api/host/voices':
            return ok({'voices': ['zh_meet_f01'], 'default': 'zh_meet_f01', 'uploaded_voices': [],
                       'display_names': {}})
        if path == '/api/templates':
            return ok({'templates': [], 'count': 0})
        if path == '/api/show/fixed-cache':
            return ok({'state': 'ready'})
        if path == '/api/show/prewarm-agenda':
            return ok({'state': 'ready'})
        if path == '/api/show/preflight':
            return ok({'ok': True, 'checks': []})
        if path == '/api/show/audit':
            return ok({'items': []})
        if path == '/api/show/frame':
            return web.Response(status=204)
        if path == '/api/host/minutes/list':
            return ok({'items': []})
        if path == '/api/host/webrtc-stats':
            return ok({})
        if path == '/api/show/verify-graphic-output':
            return ok({})
        if path == '/api/stage/covers':
            return web.json_response({'data': {'slides': []}})
        if path == '/api/show/decks':
            return ok({'decks': []})
        if path == '/api/show/materials':
            return ok({'materials': []})
        if path == '/api/host/speak' or path == '/api/host/interrupt':
            return web.json_response({'code': 'unavailable', 'message': 'unavailable'}, status=409)
        return web.json_response({'code': 'not_found', 'message': 'not found'}, status=404)

    app.router.add_get('/api/show/state', show_state)
    app.router.add_post('/api/show/command', show_command)
    app.router.add_get('/api/host/status', host_status)
    app.router.add_post('/api/host/end-with-stage', host_end)
    app.router.add_get('/api/show/rehearsal-plan', rehearsal_plan)
    app.router.add_put('/api/show/rehearsal-plan', rehearsal_plan)
    app.router.add_get('/api/show/meeting-session', meeting_session)
    app.router.add_put('/api/show/meeting-session', meeting_session)
    app.router.add_get('/api/show/meeting-session/{key:.+}', meeting_session_archive)
    app.router.add_get('/api/show/rundown/start', rundown_start)
    app.router.add_post('/api/show/rundown/start', rundown_start)
    app.router.add_post('/api/show/rundown/advance', rundown_advance)
    app.router.add_post('/__test/local-stage-ready', local_stage_ready)

    async def static_file(request):
        path = request.path
        if path == '/':
            path = '/index.html'
        rel = path.lstrip('/')
        if rel.startswith('api/'):
            return await generic(request)
        if rel == 'index.html' and request.query.get('director_screen') == '1':
            return web.Response(text=STAGE_LOCAL, content_type='text/html')
        if rel.startswith('__test/'):
            return web.Response(status=404)
        file = (WEB / rel).resolve()
        if not str(file).startswith(str(WEB.resolve())) or not file.is_file():
            return web.Response(status=404, text='not found')
        mime = mimetypes.guess_type(str(file))[0] or 'application/octet-stream'
        return web.FileResponse(file, headers={'Content-Type': mime + ('; charset=utf-8' if mime.startswith('text/') or mime in ('application/javascript', 'application/json') else '')})

    app.router.add_route('*', '/{path:.*}', static_file)
    return app


class StaticContract(unittest.TestCase):
    def setUp(self):
        self.index = (WEB / 'index.html').read_text(encoding='utf-8')
        self.console = (WEB / 'console-next.html').read_text(encoding='utf-8')
        self.guide = (WEB / 'assets/js/director-guide.js').read_text(encoding='utf-8')
        self.client = (WEB / 'assets/js/meeting-session.js').read_text(encoding='utf-8')

    def test_homepage_has_prominent_start_meeting_entry(self):
        self.assertIn('id="homeStartMeetingTop"', self.index)
        self.assertIn('class="home-start-btn" onclick="openStartDialog()">开始会议', self.index)
        self.assertIn('id="startMeetingDialog"', self.index)
        self.assertIn('id="startChoiceNew" onclick="startNewMeeting()"', self.index)
        self.assertIn('assets/js/meeting-session.js', self.index)
        self.assertIn('assets/js/kickoff-core.js', self.index)
        self.assertIn('assets/js/meeting-session.js', self.console)

    def test_mainline_resume_and_saved_plan_title_wiring(self):
        # kickoff/agenda 主线交接后的草稿用 last-rundown 找回；已保存节目单展示服务端会名。
        for needle in ('mainlineDraftTrail', 'readMainlinePlanRecord', "'/api/show/rehearsal-plan?rundown_id='",
                       'has_title === true', 'localRundownTitle',
                       'beginNewMeeting(record.plan, record.title || localRundownTitle(rundownId))'):
            self.assertIn(needle, self.index, needle)
        self.assertIn('markStarted', (WEB / 'assets/js/director-guide.js').read_text(encoding='utf-8'))
        plan_client = (WEB / 'assets/js/rehearsal-plan-client.js').read_text(encoding='utf-8')
        self.assertIn('title: titleForSend', plan_client)
        self.assertIn("title: cleanTitle(record.title || '')", plan_client)

    def test_session_state_is_scoped_by_rundown_id(self):
        for needle in ('kunyu.session.workspace.v1.', 'kunyu.session.mirror.v1.',
                       'kunyu.session.workspace.v1.', 'kunyu_console_tab_control_v2',
                       'session: id', 'localOutput'):
            self.assertIn(needle, self.client, needle)
        self.assertIn('kunyu.session.workspace.v1.', self.console)
        self.assertIn('explicitSessionId', self.console)
        self.assertIn('!sessionScoped', self.console)

    def test_receipts_and_lease_do_not_cross_sessions(self):
        self.assertIn('saved.rundown_id===rundownId', self.guide)
        self.assertIn('id="guideHome"', self.guide)
        self.assertIn('show(\'guideHome\',mode===\'ended\')', self.guide)
        lease = (WEB / 'assets/js/console-rehearsal.js').read_text(encoding='utf-8')
        self.assertIn("new URLSearchParams(location.search).get('session')", lease)
        self.assertIn('hint.session !== SESSION', lease)
        self.assertIn('parsed?.session !== SESSION', lease)

    def test_resume_keeps_local_output_and_simple_desk_has_no_inline_script_entry(self):
        self.assertEqual(self.index.count('+ consoleOutputSuffix()'), 3)
        self.assertIn('id="startPreparedSection"', self.index)
        self.assertNotIn('guideScriptEdit', self.guide)
        self.assertNotIn('guideScriptAi', self.guide)
        self.assertNotIn('editingScript', self.guide)
        self.assertIn('id="guideNextAiStyles"', self.guide)
        self.assertIn('const workspace=readSessionWorkspace(explicitSessionId);', self.console)


@unittest.skipIf(async_playwright is None, "Playwright is required")
class HomeStartMeetingBrowser(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.backend = FakeBackend()
        self.backend.seed_plan('old-a', '旧会议环节')
        self.app = build_app(self.backend)
        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, '127.0.0.1', 0)
        await site.start()
        self.addAsyncCleanup(self.runner.cleanup)
        port = site._server.sockets[0].getsockname()[1]
        self.base = f'http://127.0.0.1:{port}'
        self.pw = await async_playwright().start()
        self.addAsyncCleanup(self.pw.stop)
        self.browser = await self.pw.chromium.launch(
            headless=True, executable_path=os.getenv('KUNYU_CHROMIUM') or None)
        self.addAsyncCleanup(self.browser.close)

    async def new_context(self, width=1440, height=900):
        ctx = await self.browser.new_context(viewport={'width': width, 'height': height},
                                             has_touch=width < 660, locale='zh-CN')
        self.addAsyncCleanup(ctx.close)
        await ctx.add_init_script("""(() => {
          window.WebSocket = class extends EventTarget { constructor() { super(); } send() {} close() {} };
          if (navigator.mediaDevices) for (const k of ['getUserMedia','getDisplayMedia'])
            navigator.mediaDevices[k] = async () => { throw Error('no media'); };
          window.RTCPeerConnection = class { constructor() {} };
          const play = HTMLMediaElement.prototype.play;
          HTMLMediaElement.prototype.play = function() { return Promise.resolve(); };
        })()""")
        return ctx

    async def open_home(self, ctx, width=1440):
        page = await ctx.new_page()
        page.set_default_timeout(10000)
        self.errors = []
        page.on('pageerror', lambda e: self.errors.append(str(e)))
        await page.goto(self.base + '/index.html?theme=dark', wait_until='domcontentloaded')
        await page.wait_for_function("() => typeof window.startNewMeeting === 'function'")
        if width <= 640:
            await expect(page.locator('nav.home-steps .home-start-btn')).to_be_visible()
        else:
            await expect(page.locator('#homeStartMeetingTop')).to_be_visible()
        return page

    async def click_start(self, page, width=1440):
        if width <= 640:
            await page.locator('nav.home-steps .home-start-btn').click()
        else:
            await page.locator('#homeStartMeetingTop').click()
        await expect(page.locator('#startMeetingDialog')).to_be_visible()
        await page.locator('#startChoiceNew').click()
        await page.wait_for_url(lambda url: '/console-next.html' in url and 'session=' in url)

    async def wait_console(self, page):
        await expect(page.locator('#directorGuide')).to_be_visible()
        await expect(page.locator('#guideMode')).to_have_text('开会准备')

    async def ready_local_stage(self, page):
        primary = page.locator('#guideNext')
        await expect(primary).to_have_text('在本页打开画面', timeout=12000)
        await primary.click()
        await expect(page.locator('#localStage')).to_be_visible(timeout=12000)
        await expect(primary).to_have_text('连接主持人画面', timeout=12000)
        await primary.click()
        await expect(primary).to_have_text('试听本机声音', timeout=12000)
        skip = page.locator('#guideOpeningSkip')
        await expect(skip).to_be_visible()
        await skip.click()
        await expect(primary).to_have_text('开始会议', timeout=12000)

    async def edit_script_via_plan_desk(self, page, text):
        if not await page.locator('#guideDetails').evaluate('d => d.open'):
            await page.locator('#guideDetails summary').click()
        await page.locator('#guideEdit').click()
        frame = page.frame_locator('#deskFrame')
        row = frame.locator('button.cue-row').first
        await row.wait_for()
        await row.click()
        await frame.locator('#edit-content').fill(text)
        await frame.get_by_role('button', name='保存环节修改').click()
        await frame.get_by_role('button', name='保存并返回编导台').click()
        await expect(page.locator('#planDesk')).to_be_hidden()
        await expect(page.locator('#guideScript')).to_have_text(text)

    async def shot(self, page, name):
        root = os.getenv('KUNYU_HOME_START_SHOTS')
        if not root:
            return
        path = Path(root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        await page.screenshot(path=str(path), full_page=False)

    def dump_exchanges(self, width):
        root = os.getenv('KUNYU_HOME_START_EVIDENCE')
        if not root:
            return
        keys = ('/api/show/rehearsal-plan', '/api/show/rundown/start',
                '/api/show/rundown/advance', '/api/host/end-with-stage',
                '/api/show/meeting-session', '/api/show/command')
        rows = [row for row in self.backend.exchanges if row['path'] in keys]
        path = Path(root) / f'exchanges-{width}.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding='utf-8')

    async def test_home_start_ignores_old_meeting_and_restores_current_session(self):
        ctx = await self.new_context(1440, 900)
        page = await self.open_home(ctx, 1440)
        # Old A leftovers in this tab/browser and on the server.
        await page.evaluate("""(keys) => {
          for (const [k, v] of Object.entries(keys)) sessionStorage.setItem(k, v);
          localStorage.setItem('kunyu.last-rundown.v1', 'old-a');
          localStorage.setItem('kunyu.demo.workspace.v1', JSON.stringify({
            rundownId: 'old-a', plan: JSON.stringify({schema:'kunyu-kickoff-plan/1', cues:[{id:'old', title:'旧会议环节'}]}), drafts: []
          }));
          localStorage.setItem('kunyu_director_return_hint_v1:/console-next.html',
            JSON.stringify({actor: 'old-actor', id: 'old-lease', run: 'old-run'}));
        }""", OLD_KEYS)
        await self.click_start(page, 1440)
        await self.wait_console(page)
        url = page.url
        query = parse_qs(urlsplit(url).query)
        session_b = query.get('session', [''])[0]
        self.assertTrue(re.match(r'^mtg-[a-z0-9]+-[a-z0-9]+$', session_b), session_b)
        self.assertNotIn('new=', url)
        self.assertNotEqual(session_b, 'old-a')
        # Fresh template, not A's plan or stale cue.
        await expect(page.locator('#guideTitle')).to_contain_text('正式开场')
        self.assertNotIn('旧会议环节', await page.locator('#directorGuide').inner_text())
        # Old per-tab one-shot receipts and lease were cleared; workspace is scoped to B.
        state = await page.evaluate("""(sid) => ({
          legacy: ['kunyu.console.agenda','kunyu.demo.plan','kunyu.demo.workspace','kunyu.simple-opening.v1','kunyu.rundown.check']
            .filter(k => sessionStorage.getItem(k) !== null),
          lease: JSON.parse(sessionStorage.getItem('kunyu_console_tab_control_v2') || 'null'),
          scoped: JSON.parse(sessionStorage.getItem('kunyu.session.workspace.v1.' + sid) || 'null'),
          mirror: JSON.parse(localStorage.getItem('kunyu.session.mirror.v1.' + sid) || 'null'),
          hint: localStorage.getItem('kunyu_director_return_hint_v1:/console-next.html')
        })""", session_b)
        self.assertEqual(state['legacy'], [])
        if state['lease']:
            self.assertEqual(state['lease'].get('session'), session_b)
            self.assertNotEqual(state['lease'].get('id'), 'old-lease')
        self.assertEqual(state['scoped']['rundownId'], session_b)
        self.assertEqual(state['mirror']['rundownId'], session_b)
        self.assertNotIn('旧会议环节', state['scoped']['plan'])
        # No old lease was restored; the server saw a new lease acquire, never director-return.
        self.assertFalse(any(c.get('action') == 'director-return' for c in self.backend.commands))
        self.assertNotEqual(self.backend.lease['id'] if self.backend.lease else '', 'old-lease')
        # Wait for the new session plan to be persisted under B (v1), never A.
        for _ in range(100):
            if session_b in self.backend.plans and self.backend.plans[session_b]['version'] >= 1:
                break
            await asyncio.sleep(0.05)
        else:
            self.fail('new session plan was not persisted')
        self.assertEqual(self.backend.plans[session_b]['meeting_key'], '')
        rec = self.backend.plans[session_b]
        self.assertNotIn('旧会议环节', json.dumps(rec['plan'], ensure_ascii=False))
        self.assertIn('old-a', self.backend.plans)  # seeded old record remains untouched in its own namespace
        self.assertIn(session_b, self.backend.plans)

        # Edit this session's script in the plan desk, then refresh: same session, script and cue kept.
        await self.edit_script_via_plan_desk(page, 'B 会议专属台词')
        for _ in range(100):
            if session_b in self.backend.plans and 'B 会议专属台词' in json.dumps(self.backend.plans[session_b]['plan'], ensure_ascii=False):
                break
            await asyncio.sleep(0.05)
        else:
            self.fail('edited plan was not saved')
        await page.reload(wait_until='domcontentloaded')
        await self.wait_console(page)
        self.assertIn('session=' + session_b, page.url)
        await expect(page.locator('#guideScript')).to_have_text('B 会议专属台词')
        self.assertEqual(await page.locator('#guideMode').text_content(), '开会准备')

        # Second tab of the same meeting loads the same session/plan and follows saves.
        tab2 = await ctx.new_page()
        tab2.set_default_timeout(10000)
        await tab2.goto(page.url, wait_until='domcontentloaded')
        await self.wait_console(tab2)
        await expect(tab2.locator('#guideScript')).to_have_text('B 会议专属台词')
        self.assertIn('session=' + session_b, tab2.url)
        # A save in one tab is reflected in the other tab of the same meeting.
        await self.edit_script_via_plan_desk(page, 'B 会议同步台词')
        await expect(tab2.locator('#guideScript')).to_have_text('B 会议同步台词', timeout=10000)
        for _ in range(100):
            if 'B 会议同步台词' in json.dumps(self.backend.plans[session_b]['plan'], ensure_ascii=False):
                break
            await asyncio.sleep(0.05)
        else:
            self.fail('second-tab edit was not saved')
        # Previewing another cue survives a refresh within this same session.
        await page.locator('#guideRundown button[data-guide-cue="cue-2"]').click()
        await expect(page.locator('#guideTitle')).to_have_text('领导致辞')
        await page.reload(wait_until='domcontentloaded')
        await self.wait_console(page)
        await expect(page.locator('#guideTitle')).to_have_text('领导致辞')
        self.assertIn('session=' + session_b, page.url)
        await page.locator('#guideRundown button[data-guide-cue="cue-1"]').click()
        await expect(page.locator('#guideScript')).to_have_text('B 会议同步台词')
        # A different session opened simultaneously in another tab stays separate.
        ctx2 = await self.new_context(1440, 900)
        other = await self.open_home(ctx2, 1440)
        await self.click_start(other, 1440)
        await self.wait_console(other)
        session_c = parse_qs(urlsplit(other.url).query).get('session', [''])[0]
        self.assertNotIn(session_c, ('old-a', session_b))
        self.assertNotIn('B 会议同步', await other.locator('#directorGuide').inner_text())
        # The first tab keeps its own session and plan.
        self.assertIn('session=' + session_b, page.url)
        await expect(page.locator('#guideScript')).to_have_text('B 会议同步台词')
        self.assertEqual(self.errors, [])

    async def test_full_roundtrip_home_to_meeting_end_and_new_session(self):
        for width, height in ((1440, 900), (390, 844)):
            with self.subTest(width=width):
                self.backend.reset()
                ctx = await self.new_context(width, height)
                page = await self.open_home(ctx, width)
                await self.shot(page, f'01-home-{width}.png')
                await self.click_start(page, width)
                await self.wait_console(page)
                await self.shot(page, f'02-console-ready-{width}.png')
                session_b = parse_qs(urlsplit(page.url).query).get('session', [''])[0]
                # Edit first cue in the plan desk so a later meeting would visibly differ if state leaked.
                await self.edit_script_via_plan_desk(page, 'B 会议专属台词')
                await self.ready_local_stage(page)
                primary = page.locator('#guideNext')
                await primary.click()
                await expect(page.locator('dialog[open]')).to_contain_text('开始会议：')
                await page.locator('dialog[open] [data-a=yes]').click()
                await expect(page.locator('#guideMode')).to_have_text('会议进行中', timeout=15000)
                await self.shot(page, f'03-console-live-{width}.png')
                # Advance to the last cue, then end.
                for _ in range(40):
                    if await primary.is_enabled():
                        label = (await primary.text_content() or '').strip()
                        if label == '结束会议':
                            break
                        if label.startswith('下一步：'):
                            await primary.click()
                            await asyncio.sleep(0.35)
                            continue
                    await asyncio.sleep(0.25)
                else:
                    self.fail('did not reach the last cue: ' + (await primary.text_content() or ''))
                self.assertEqual((await primary.text_content() or '').strip(), '结束会议')
                await primary.click()
                await expect(page.locator('dialog[open]')).to_contain_text('结束本场会议')
                await page.locator('dialog[open] [data-a=yes]').click()
                await expect(page.locator('#guideHome')).to_be_visible(timeout=15000)
                await expect(page.locator('#guideMinutes')).to_be_visible()
                await self.shot(page, f'04-console-ended-{width}.png')
                self.assertTrue(self.backend.done)
                self.assertTrue(self.backend.start_posts)
                self.assertTrue(self.backend.advance_posts)
                self.assertTrue(self.backend.end_posts)
                self.assertEqual(self.backend.start_posts[0]['rundown_id'], session_b)
                self.assertEqual(self.backend.start_posts[0]['capture'], 'none')
                self.assertTrue(any(u['rundown_id'] == session_b for u in [self.backend.plans[session_b]]))
                # Return home: the just-ended session must not be offered as a resumable draft.
                await page.locator('#guideHome').click()
                await page.wait_for_url(lambda url: url.endswith('/index.html') or '/index.html?' in url)
                home_start = page.locator('nav.home-steps .home-start-btn') if width <= 640 else page.locator('#homeStartMeetingTop')
                await expect(home_start).to_be_visible()
                await home_start.click()
                await expect(page.locator('#startMeetingDialog')).to_be_visible()
                await expect(page.locator('#startResumeBtn')).to_be_hidden()
                await expect(page.locator('#startChoiceNew')).to_be_visible()
                dialog_text = await page.locator('#startMeetingDialog').inner_text()
                self.assertNotIn('继续上次编导台', dialog_text)
                self.assertNotIn('继续上次的准备', dialog_text)
                await page.wait_for_function("""(sid) =>
                  localStorage.getItem('kunyu.session.last.v1') === null &&
                  localStorage.getItem('kunyu.session.mirror.v1.' + sid) === null""", session_b)
                markers = await page.evaluate("""(sid) => ({
                  last: localStorage.getItem('kunyu.session.last.v1'),
                  mirror: localStorage.getItem('kunyu.session.mirror.v1.' + sid),
                  workspace: sessionStorage.getItem('kunyu.session.workspace.v1.' + sid),
                  started: localStorage.getItem('kunyu.session.started.v1')
                })""", session_b)
                self.assertIsNone(markers['last'])
                self.assertIsNone(markers['mirror'])
                self.assertIsNone(markers['workspace'])
                self.assertIsNone(markers['started'])
                await self.shot(page, f'05-home-ended-{width}.png')
                await page.locator('#startChoiceNew').click()
                await page.wait_for_url(lambda url: '/console-next.html' in url and 'session=' in url)
                await self.wait_console(page)
                await self.shot(page, f'06-console-new-{width}.png')
                session_c = parse_qs(urlsplit(page.url).query).get('session', [''])[0]
                self.assertNotIn(session_c, ('old-a', session_b))
                text = await page.locator('#guideScript').text_content()
                self.assertNotEqual(text, 'B 会议专属台词')
                self.assertIn('欢迎', text)
                # Session C persists its own record; B's record untouched.
                for _ in range(100):
                    if session_c in self.backend.plans:
                        break
                    await asyncio.sleep(0.05)
                else:
                    self.fail('new session C was not persisted')
                self.assertNotEqual(self.backend.plans[session_c]['plan'], self.backend.plans[session_b]['plan'])
                self.dump_exchanges(width)
                self.assertEqual(self.errors, [])
                await ctx.close()


    def old_plan(self, title):
        return {'schema': 'kunyu-kickoff-plan/1', 'cues': [{
            'id': 'cue-old', 'title': title, 'kind': 'fixed', 'minutes': 5, 'owner': '',
            'content': '旧草稿串词', 'backup': '', 'topic': '', 'question': '', 'backupQuestion': ''}]}

    def session_id_at(self, created_ms, suffix='olddraft'):
        digits = '0123456789abcdefghijklmnopqrstuvwxyz'
        n, out = int(created_ms), ''
        while n:
            n, rem = divmod(n, 36)
            out = digits[rem] + out
        return f'mtg-{out or "0"}-{suffix}'

    async def seed_last_draft(self, page, rundown_id, plan, meeting_key=''):
        await page.evaluate("""(seed) => {
          const snap = {plan: JSON.stringify(seed.plan), drafts: [], selected: '',
                        rundownId: seed.id, meetingWorkspaceKey: seed.meetingKey || ''};
          localStorage.setItem('kunyu.session.last.v1', seed.id);
          localStorage.setItem('kunyu.session.mirror.v1.' + seed.id, JSON.stringify(snap));
          sessionStorage.setItem('kunyu.session.workspace.v1.' + seed.id, JSON.stringify(snap));
        }""", {'id': rundown_id, 'plan': plan, 'meetingKey': meeting_key})

    async def test_ended_meeting_draft_is_not_resumed_and_new_draft_stays_recoverable(self):
        ctx = await self.new_context(1440, 900)
        ended_at = int(time.time() * 1000) - 5000
        created = ended_at - 60000
        old_id = self.session_id_at(created)
        plan = self.old_plan('旧场台词不回放')
        self.backend.live = False
        self.backend.done = True
        self.backend.started_at = created + 1000
        self.backend.ended_at = ended_at
        self.backend.meeting_key = 'meet-ended-old'
        self.backend.instance_id = 'inst-ended-old'
        self.backend.rundown_id = old_id
        self.backend.plans[old_id] = {'rundown_id': old_id, 'meeting_key': 'meet-ended-old',
                                      'actor': 'old', 'version': 2, 'plan': plan,
                                      'updated_at': '2026-12-24T00:00:00Z', 'updated_by': 'old'}
        self.backend.archives['meet-ended-old'] = {'status': 'closed', 'meeting_key': 'meet-ended-old',
                                                   'rundown_id': old_id, 'plan': plan}
        page = await self.open_home(ctx, 1440)
        await self.seed_last_draft(page, old_id, plan, 'meet-ended-old')
        await page.reload(wait_until='domcontentloaded')
        await page.wait_for_function("() => typeof window.startNewMeeting === 'function'")
        await expect(page.locator('#homeStartMeetingTop')).to_be_visible()
        await page.locator('#homeStartMeetingTop').click()
        await expect(page.locator('#startMeetingDialog')).to_be_visible()
        await expect(page.locator('#startResumeBtn')).to_be_hidden()
        await expect(page.locator('#startChoiceNew')).to_be_visible()
        self.assertNotIn('继续上次编导台', await page.locator('#startMeetingDialog').inner_text())
        await page.wait_for_function("() => localStorage.getItem('kunyu.session.last.v1') === null")
        state = await page.evaluate("""(id) => ({
          last: localStorage.getItem('kunyu.session.last.v1'),
          mirror: localStorage.getItem('kunyu.session.mirror.v1.' + id),
          workspace: sessionStorage.getItem('kunyu.session.workspace.v1.' + id)
        })""", old_id)
        self.assertEqual(state, {'last': None, 'mirror': None, 'workspace': None})
        await self.shot(page, 'ended-home-dialog-1440.png')
        # 新建会议进入全新 session，不继承刚结束场次的草稿或台词。
        await page.locator('#startChoiceNew').click()
        await page.wait_for_url(lambda url: '/console-next.html' in url and 'session=' in url)
        await self.wait_console(page)
        new_id = parse_qs(urlsplit(page.url).query).get('session', [''])[0]
        self.assertNotEqual(new_id, old_id)
        self.assertNotIn('旧场台词不回放', await page.locator('#directorGuide').inner_text())
        await expect(page.locator('#guideTitle')).to_contain_text('正式开场')
        # 误关这个真正未开始的新草稿后，仍可从主页恢复同一 session。
        await page.close()
        home = await self.open_home(ctx, 1440)
        await home.locator('#homeStartMeetingTop').click()
        await expect(home.locator('#startResumeBtn')).to_be_visible()
        await expect(home.locator('#startResumeBtn')).to_contain_text('继续上次编导台')
        hint = await home.locator('#startResumeHint').inner_text()
        self.assertIn('未开始的草稿', hint)
        self.assertNotIn('旧场台词不回放', hint)
        await self.shot(home, 'recovery-draft-dialog-1440.png')
        await home.locator('#startResumeBtn').click()
        await home.wait_for_url(lambda url: '/console-next.html' in url and 'session=' in url)
        await self.wait_console(home)
        self.assertIn('session=' + new_id, home.url)
        self.assertNotIn('旧场台词不回放', await home.locator('#directorGuide').inner_text())
        self.assertEqual(self.errors, [])
        await ctx.close()

    async def test_other_meeting_end_preserves_unstarted_draft_and_unsynced_lines(self):
        # #888：另一场 B 结束后，未开过的 A 草稿和未同步台词不能被时间推断清掉。
        ctx = await self.new_context(1440, 900)
        ended_at = int(time.time() * 1000) - 5000
        created = ended_at - 60000
        draft_a = self.session_id_at(created, 'drafta')
        plan_a = self.old_plan('未同步台词A')
        plan_a['cues'][0]['content'] = '未同步台词A'
        plan_b = self.old_plan('另一场B')
        self.backend.live = False
        self.backend.done = True
        self.backend.started_at = created + 1000
        self.backend.ended_at = ended_at
        self.backend.meeting_key = 'meet-other-B'
        self.backend.instance_id = 'inst-other-B'
        self.backend.rundown_id = 'rundown-other-B'
        self.backend.plans['rundown-other-B'] = {
            'rundown_id': 'rundown-other-B', 'meeting_key': 'meet-other-B',
            'actor': 'b', 'version': 2, 'plan': plan_b,
            'updated_at': '2026-12-24T00:00:00Z', 'updated_by': 'b'}
        self.backend.archives['meet-other-B'] = {
            'status': 'closed', 'meeting_key': 'meet-other-B',
            'rundown_id': 'rundown-other-B', 'plan': plan_b}
        page = await self.open_home(ctx, 1440)
        await self.seed_last_draft(page, draft_a, plan_a)
        await page.evaluate("""(id) => {
          const raw = JSON.parse(sessionStorage.getItem('kunyu.session.workspace.v1.' + id));
          raw.drafts = [['cue:cue-old', '未同步台词A']];
          sessionStorage.setItem('kunyu.session.workspace.v1.' + id, JSON.stringify(raw));
          const mirror = JSON.parse(localStorage.getItem('kunyu.session.mirror.v1.' + id));
          mirror.drafts = [['cue:cue-old', '未同步台词A']];
          localStorage.setItem('kunyu.session.mirror.v1.' + id, JSON.stringify(mirror));
        }""", draft_a)
        await page.reload(wait_until='domcontentloaded')
        await page.wait_for_function("() => typeof window.startNewMeeting === 'function'")
        await page.locator('#homeStartMeetingTop').click()
        await expect(page.locator('#startMeetingDialog')).to_be_visible()
        await expect(page.locator('#startResumeBtn')).to_be_visible()
        await expect(page.locator('#startResumeBtn')).to_contain_text('继续上次编导台')
        hint = await page.locator('#startResumeHint').inner_text()
        self.assertIn('未开始的草稿', hint)
        keys = await page.evaluate("""(id) => ({
          last: localStorage.getItem('kunyu.session.last.v1'),
          mirror: localStorage.getItem('kunyu.session.mirror.v1.' + id),
          workspace: sessionStorage.getItem('kunyu.session.workspace.v1.' + id)
        })""", draft_a)
        self.assertEqual(keys['last'], draft_a)
        self.assertIsNotNone(keys['mirror'])
        self.assertIsNotNone(keys['workspace'])
        await page.locator('#startResumeBtn').click()
        await page.wait_for_url(lambda url: '/console-next.html' in url and 'session=' + draft_a in url)
        await self.wait_console(page)
        await expect(page.locator('#guideScript')).to_contain_text('未同步台词A')
        self.assertEqual(self.errors, [])
        await ctx.close()

    async def test_same_meeting_archive_clears_draft_despite_clock_skew(self):
        # #888：同一场身份由服务端归档 rundown_id 确认，不依赖创建/结束时间先后。
        ctx = await self.new_context(1440, 900)
        now = int(time.time() * 1000)
        ended_at = now - 120000
        created = now - 60000  # 晚于 ended_at：时钟偏差下旧时间推断会漏清
        same_id = self.session_id_at(created, 'skewed')
        plan = self.old_plan('同场时钟偏差')
        self.backend.live = False
        self.backend.done = True
        self.backend.started_at = ended_at - 60000
        self.backend.ended_at = ended_at
        self.backend.meeting_key = 'meet-skewed'
        self.backend.instance_id = 'inst-skewed'
        self.backend.rundown_id = same_id
        self.backend.archives['meet-skewed'] = {
            'status': 'closed', 'meeting_key': 'meet-skewed',
            'rundown_id': same_id, 'plan': plan}
        page = await self.open_home(ctx, 1440)
        await self.seed_last_draft(page, same_id, plan)
        await page.reload(wait_until='domcontentloaded')
        await page.wait_for_function("() => typeof window.startNewMeeting === 'function'")
        await page.locator('#homeStartMeetingTop').click()
        await expect(page.locator('#startResumeBtn')).to_be_hidden()
        await page.wait_for_function("() => localStorage.getItem('kunyu.session.last.v1') === null")
        self.assertEqual(await page.evaluate("""(id) => ({
          last: localStorage.getItem('kunyu.session.last.v1'),
          mirror: localStorage.getItem('kunyu.session.mirror.v1.' + id),
          workspace: sessionStorage.getItem('kunyu.session.workspace.v1.' + id)
        })""", same_id), {'last': None, 'mirror': None, 'workspace': None})
        self.assertEqual(self.errors, [])
        await ctx.close()

    async def test_unknown_or_failed_archive_never_guesses_draft_ended(self):
        # #888：归档 404/不匹配/失败时没有权威同场证据，必须保留未开始草稿。
        ctx = await self.new_context(1440, 900)
        ended_at = int(time.time() * 1000) - 5000
        created = ended_at - 60000
        draft_a = self.session_id_at(created, 'unknowna')
        plan = self.old_plan('未知归档保留')
        self.backend.live = False
        self.backend.done = True
        self.backend.started_at = created + 1000
        self.backend.ended_at = ended_at
        self.backend.meeting_key = 'meet-no-archive'
        self.backend.instance_id = 'inst-no-archive'
        self.backend.rundown_id = 'rundown-other'
        # 1) 纯 404：当前结束会议没有归档
        page = await self.open_home(ctx, 1440)
        await self.seed_last_draft(page, draft_a, plan)
        await page.reload(wait_until='domcontentloaded')
        await page.wait_for_function("() => typeof window.startNewMeeting === 'function'")
        await page.locator('#homeStartMeetingTop').click()
        await expect(page.locator('#startResumeBtn')).to_be_visible()
        self.assertEqual(await page.evaluate("(id) => localStorage.getItem('kunyu.session.last.v1') === id", draft_a), True)
        # 2) 归档存在但缺少/错配 rundown_id：仍不能当作 A 结束
        self.backend.archives['meet-no-archive'] = {
            'status': 'closed', 'meeting_key': 'meet-no-archive', 'plan': plan}
        await page.reload(wait_until='domcontentloaded')
        await page.wait_for_function("() => typeof window.startNewMeeting === 'function'")
        await page.locator('#homeStartMeetingTop').click()
        await expect(page.locator('#startResumeBtn')).to_be_visible()
        self.assertEqual(await page.evaluate("(id) => localStorage.getItem('kunyu.session.last.v1') === id", draft_a), True)
        # 3) 归档网络失败：同样保留
        await page.route('**/api/show/meeting-session/*', lambda route: route.abort())
        await page.reload(wait_until='domcontentloaded')
        await page.wait_for_function("() => typeof window.startNewMeeting === 'function'")
        await page.locator('#homeStartMeetingTop').click()
        await expect(page.locator('#startResumeBtn')).to_be_visible()
        self.assertEqual(await page.evaluate("(id) => localStorage.getItem('kunyu.session.last.v1') === id", draft_a), True)
        self.assertEqual(self.errors, [])
        await ctx.close()

    async def test_old_stage_url_for_other_draft_does_not_mark_or_clear_it(self):
        # #888：旧舞台 URL 自称 rundown_id=A，实际会议 B 进行中/已结束；
        # 只有服务端权威 B 可进 started，B 结束不得清 A。
        ended_at = int(time.time() * 1000) - 5000
        created = ended_at - 60000
        draft_a = self.session_id_at(created, 'stagea')
        plan_a = self.old_plan('旧舞台A草稿')
        plan_b = self.old_plan('当前会议B')
        self.backend.live = True
        self.backend.done = False
        self.backend.agenda = self.backend.start_agenda(plan_b)
        self.backend.current = 0
        self.backend.started_at = created + 1000
        self.backend.ended_at = None
        self.backend.meeting_key = 'meet-live-B'
        self.backend.instance_id = 'inst-live-B'
        self.backend.rundown_id = 'rundown-live-B'
        self.backend.plans['rundown-live-B'] = {
            'rundown_id': 'rundown-live-B', 'meeting_key': 'meet-live-B',
            'actor': 'b', 'version': 2, 'plan': plan_b,
            'updated_at': '2026-12-24T00:00:00Z', 'updated_by': 'b'}
        # 草稿 A 先存在于本机；A 创建时间早于 B，模拟会被旧逻辑误清。
        ctx = await self.new_context(1440, 900)
        page = await ctx.new_page()
        page.set_default_timeout(12000)
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        url = self.base + '/index.html?show_control=1&rundown_id=' + draft_a
        await page.goto(url, wait_until='domcontentloaded')
        await page.wait_for_function("""(id) => {
          const started = JSON.parse(localStorage.getItem('kunyu.session.started.v1') || '[]');
          return started.includes('rundown-live-B') && !started.includes(id);
        }""", arg=draft_a)
        await self.seed_last_draft(page, draft_a, plan_a)
        # B 结束：关闭状态也从同一 URL 读到，绝不能借 URL 的 A 清 A。
        self.backend.live = False
        self.backend.done = True
        self.backend.ended_at = ended_at
        self.backend.archives['meet-live-B'] = {
            'status': 'closed', 'meeting_key': 'meet-live-B',
            'rundown_id': 'rundown-live-B', 'plan': plan_b}
        await page.reload(wait_until='domcontentloaded')
        await page.wait_for_function("""(id) => {
          const started = JSON.parse(localStorage.getItem('kunyu.session.started.v1') || '[]');
          return !started.includes(id);
        }""", arg=draft_a)
        # 留出异步归档校验时间，确认 A 仍完整保留。
        await asyncio.sleep(0.3)
        keys = await page.evaluate("""(id) => ({
          last: localStorage.getItem('kunyu.session.last.v1'),
          mirror: localStorage.getItem('kunyu.session.mirror.v1.' + id),
          workspace: sessionStorage.getItem('kunyu.session.workspace.v1.' + id)
        })""", draft_a)
        self.assertEqual(keys['last'], draft_a)
        self.assertIsNotNone(keys['mirror'])
        self.assertIsNotNone(keys['workspace'])
        self.assertEqual(errors, [])
        await ctx.close()

    async def test_mirror_meeting_key_and_started_marker_hide_stale_drafts(self):
        # 归档仍绑定在 meeting_key 上前提下，即使 session id 不含时间也会被识别为已结束。
        ctx = await self.new_context(390, 844)
        page = await self.open_home(ctx, 390)
        plan = self.old_plan('归档旧场')
        self.backend.archives['meet-archive-only'] = {'status': 'closed', 'meeting_key': 'meet-archive-only',
                                                      'rundown_id': 'draft-legacy', 'plan': plan}
        await self.seed_last_draft(page, 'draft-legacy', plan, 'meet-archive-only')
        await page.reload(wait_until='domcontentloaded')
        await page.wait_for_function("() => typeof window.startNewMeeting === 'function'")
        start = page.locator('nav.home-steps .home-start-btn')
        await expect(start).to_be_visible()
        await start.click()
        await expect(page.locator('#startMeetingDialog')).to_be_visible()
        await expect(page.locator('#startResumeBtn')).to_be_hidden()
        await page.wait_for_function("() => localStorage.getItem('kunyu.session.last.v1') === null")
        self.assertIsNone(await page.evaluate("() => localStorage.getItem('kunyu.session.last.v1')"))

        # ShowState 回落 idle 时，本机记过的「已开过」session 也不能再当草稿恢复。
        ctx2 = await self.new_context(1440, 900)
        page2 = await self.open_home(ctx2, 1440)
        created = int(time.time() * 1000) - 30000
        started_id = self.session_id_at(created, 'started')
        await self.seed_last_draft(page2, started_id, plan)
        await page2.evaluate("""(id) => localStorage.setItem('kunyu.session.started.v1', JSON.stringify([id]))""", started_id)
        await page2.reload(wait_until='domcontentloaded')
        await page2.wait_for_function("() => typeof window.startNewMeeting === 'function'")
        await page2.locator('#homeStartMeetingTop').click()
        await expect(page2.locator('#startMeetingDialog')).to_be_visible()
        await expect(page2.locator('#startResumeBtn')).to_be_hidden()
        await page2.wait_for_function("() => localStorage.getItem('kunyu.session.last.v1') === null")
        self.assertEqual(await page2.evaluate("""(id) => ({
          last: localStorage.getItem('kunyu.session.last.v1'),
          mirror: localStorage.getItem('kunyu.session.mirror.v1.' + id),
          started: localStorage.getItem('kunyu.session.started.v1')
        })""", started_id), {'last': None, 'mirror': None, 'started': None})
        self.assertEqual(self.errors, [])

    async def test_ended_stage_url_new_meeting_dialog_has_no_stale_resume(self):
        ended_at = int(time.time() * 1000) - 5000
        created = ended_at - 60000
        old_id = self.session_id_at(created, 'stageold')
        plan = self.old_plan('末尾旧场')
        self.backend.live = False
        self.backend.done = True
        self.backend.started_at = created + 1000
        self.backend.ended_at = ended_at
        self.backend.meeting_key = 'meet-stage-old'
        self.backend.instance_id = 'inst-stage-old'
        self.backend.rundown_id = old_id
        self.backend.plans[old_id] = {'rundown_id': old_id, 'meeting_key': 'meet-stage-old',
                                      'actor': 'old', 'version': 2, 'plan': plan,
                                      'updated_at': '2026-12-24T00:00:00Z', 'updated_by': 'old'}
        self.backend.archives['meet-stage-old'] = {'status': 'closed', 'meeting_key': 'meet-stage-old',
                                                   'rundown_id': old_id, 'plan': plan}
        for width, height in ((1440, 900), (390, 844)):
            with self.subTest(width=width):
                ctx = await self.new_context(width, height)
                page = await ctx.new_page()
                page.set_default_timeout(12000)
                errors = []
                page.on('pageerror', lambda e: errors.append(str(e)))
                url = self.base + '/index.html?show_control=1&rundown_id=' + old_id + '&theme=dark'
                await page.goto(url, wait_until='domcontentloaded')
                await self.seed_last_draft(page, old_id, plan, 'meet-stage-old')
                await page.reload(wait_until='domcontentloaded')
                await expect(page.locator('#meetingPhaseOverlay')).to_be_visible()
                await expect(page.locator('#meetingPhaseNew')).to_be_visible()
                await page.wait_for_function("() => localStorage.getItem('kunyu.session.last.v1') === null")
                await self.shot(page, f'ended-stage-overlay-{width}.png')
                await page.locator('#meetingPhaseNew').click()
                await expect(page.locator('#startMeetingDialog')).to_be_visible()
                await expect(page.locator('#startResumeBtn')).to_be_hidden()
                await expect(page.locator('#startChoiceNew')).to_be_visible()
                self.assertNotIn('继续上次编导台', await page.locator('#startMeetingDialog').inner_text())
                await self.shot(page, f'ended-stage-dialog-{width}.png')
                self.assertEqual(await page.evaluate("""(id) => ({
                  last: localStorage.getItem('kunyu.session.last.v1'),
                  mirror: localStorage.getItem('kunyu.session.mirror.v1.' + id),
                  workspace: sessionStorage.getItem('kunyu.session.workspace.v1.' + id)
                })""", old_id), {'last': None, 'mirror': None, 'workspace': None})
                self.assertEqual(errors, [])
                await ctx.close()




    async def test_start_dialog_hides_empty_prepared_section_and_resume_keeps_local_output(self):
        ctx = await self.new_context(1440, 900)
        page = await self.open_home(ctx, 1440)
        await page.locator('#homeStartMeetingTop').click()
        await expect(page.locator('#startMeetingDialog')).to_be_visible()
        await expect(page.locator('#startPreparedSection')).to_be_hidden()
        self.assertNotIn('暂无已保存的节目单', await page.locator('#startMeetingDialog').inner_text())
        await page.locator('#startChoiceNew').click()
        await page.wait_for_url(lambda url: '/console-next.html' in url and 'session=' in url)
        await self.wait_console(page)
        session_b = parse_qs(urlsplit(page.url).query).get('session', [''])[0]
        self.assertNotIn('output=local', page.url)
        await page.close()
        home = await self.open_home(ctx, 1440)
        await home.locator('#homeStartMeetingTop').click()
        await expect(home.locator('#startResumeBtn')).to_be_visible()
        await expect(home.locator('#startResumeBtn')).to_contain_text('继续上次编导台')
        await home.locator('#startResumeBtn').click()
        await home.wait_for_url(lambda url: '/console-next.html' in url and 'session=' in url)
        await self.wait_console(home)
        self.assertIn('session=' + session_b, home.url)
        self.assertNotIn('output=local', home.url)
        self.assertEqual(self.errors, [])

    async def test_simple_desk_start_has_no_inline_script_entry(self):
        ctx = await self.new_context(1440, 900)
        page = await self.open_home(ctx, 1440)
        await self.click_start(page, 1440)
        await self.wait_console(page)
        for selector in ('#guideScriptTools', '#guideScriptEdit', '#guideScriptAi', '#guideScriptEditor'):
            self.assertEqual(await page.locator(selector).count(), 0, selector)
        await expect(page.locator('#guideScriptTitle')).to_have_text('计划台词')
        await expect(page.locator('#guideScript')).not_to_be_empty()
        await page.locator('#guideDetails summary').click()
        await expect(page.locator('#guideEdit')).to_be_visible()
        await expect(page.locator('#guideAdvanced')).to_be_visible()
        self.assertEqual(self.errors, [])


    async def test_mainline_handoff_resume_and_meeting_title_in_saved_list(self):
        # #926/#930：kickoff 主线交接后关页 → 首页「继续上次编导台」恢复同一 rundown；
        # 已保存节目单显示会议名；重复交接同一内容不新增占位条目。
        self.backend.plans.clear()
        ctx = await self.new_context(1440, 900)
        errors = []

        def watch(page):
            page.set_default_timeout(12000)
            page.on('pageerror', lambda error: errors.append(str(error)))
            return page

        async def handoff_mainline(expect_title='年度启动会'):
            page = watch(await ctx.new_page())
            await page.goto(self.base + '/kickoff.html', wait_until='domcontentloaded')
            await page.wait_for_function("() => window.KunyuKickoffCore && document.getElementById('plan-title')")
            await page.locator('#plan-title').fill(expect_title)
            await page.wait_for_timeout(400)
            await page.locator('.kt-flow-next').click()
            await expect(page.locator('dialog.ma-confirm')).to_be_visible()
            await page.locator('dialog.ma-confirm [data-a=yes]').click()
            await page.wait_for_url('**/meeting-agenda.html*', timeout=15000)
            await expect(page.locator('#agendaMeetingTitle')).to_have_text('本场：' + expect_title)
            await page.locator('.kt-flow-next').click()
            await expect(page.locator('dialog.ma-confirm')).to_be_visible()
            await page.locator('dialog.ma-confirm [data-a=yes]').click()
            await page.wait_for_url(lambda url: '/console-next.html' in url, timeout=15000)
            await self.wait_console(page)
            rid = await page.evaluate("() => localStorage.getItem('kunyu.last-rundown.v1')")
            self.assertTrue(rid)
            return page, rid

        async def open_home_dialog():
            home = watch(await ctx.new_page())
            await home.goto(self.base + '/index.html', wait_until='domcontentloaded')
            await home.wait_for_function("() => typeof window.startNewMeeting === 'function'")
            await home.locator('#homeStartMeetingTop').click()
            await expect(home.locator('#startMeetingDialog')).to_be_visible()
            return home

        page, rid = await handoff_mainline('年度启动会')
        await expect(page.locator('#guideTitle')).to_contain_text('正式开场')
        self.assertIsNone(await page.evaluate("() => localStorage.getItem('kunyu.session.last.v1')"))
        await page.close()

        home = await open_home_dialog()
        await expect(home.locator('#startResumeBtn')).to_be_visible()
        await expect(home.locator('#startResumeBtn')).to_contain_text('继续上次编导台')
        self.assertIn('年度启动会', await home.locator('#startResumeHint').inner_text())
        await expect(home.locator('#startPlanList .start-plan-row strong')).to_have_text('年度启动会')
        row_meta = await home.locator('#startPlanList .start-plan-row small').inner_text()
        self.assertIn('12 个环节', row_meta)
        await home.locator('#startResumeBtn').click()
        await home.wait_for_url(lambda url: '/console-next.html' in url and 'rundown=' + rid in url)
        await self.wait_console(home)
        await expect(home.locator('#guideTitle')).to_contain_text('正式开场')
        self.assertIn('rundown=' + rid, home.url)
        await home.close()

        # 重复交接同一场（新标签页重新打开 kickoff，同样标题/模板）：列表仍只一条，不占满 8 条。
        page2, rid2 = await handoff_mainline('年度启动会')
        self.assertNotEqual(rid, rid2)
        await page2.close()
        home2 = await open_home_dialog()
        await expect(home2.locator('#startPlanList .start-plan-row')).to_have_count(1)
        await expect(home2.locator('#startPlanList .start-plan-row strong')).to_have_text('年度启动会')
        self.assertIn('年度启动会', await home2.locator('#startResumeHint').inner_text())
        # 点击已保存节目单进入新 session 时，会名随本机键带到新场次。
        await home2.locator('#startPlanList .start-plan-row').first.click()
        await home2.wait_for_url(lambda url: '/console-next.html' in url and 'session=' in url)
        await self.wait_console(home2)
        new_sid = parse_qs(urlsplit(home2.url).query).get('session', [''])[0]
        self.assertTrue(new_sid.startswith('mtg-'))
        self.assertEqual(await home2.evaluate("(sid) => localStorage.getItem('kunyu.rundown-title.v1.' + sid)", new_sid),
                         '年度启动会')
        self.assertEqual(errors, [])

    async def test_legacy_saved_plan_uses_local_title_and_carries_on_choose(self):
        # #930：升级前的旧节目单记录没有服务端 title；同浏览器本机仍留着该 rundown 的会名键时，
        # 列表应显示会名而不是退回「首项」，选择后新场次也要带出会名；服务端显式 title 仍优先。
        legacy = self.backend.seed_plan('legacy-local-930', '正式开场')
        legacy['updated_at'] = '2026-12-24T02:00:00Z'
        unnamed = self.backend.seed_plan('legacy-unnamed-930', '旧场首项')
        unnamed['updated_at'] = '2026-12-24T01:00:00Z'
        named = self.backend.seed_plan('server-title-930', '正式开场')
        named['title'] = '服务端会名'
        named['updated_at'] = '2026-12-24T03:00:00Z'
        ctx = await self.new_context(1440, 900)
        page = await self.open_home(ctx, 1440)
        await page.evaluate("""() => {
          localStorage.setItem('kunyu.rundown-title.v1.legacy-local-930', '旧场恢复会名');
          localStorage.setItem('kunyu.rundown-title.v1.server-title-930', '本机旧名');
        }""")
        await page.reload(wait_until='domcontentloaded')
        await page.wait_for_function("() => typeof window.startNewMeeting === 'function'")
        await page.locator('#homeStartMeetingTop').click()
        await expect(page.locator('#startMeetingDialog')).to_be_visible()
        rows = page.locator('#startPlanList .start-plan-row')
        await expect(rows).to_have_count(4)  # old-a + 3 seeded
        await expect(rows.filter(has_text='旧场恢复会名')).to_have_count(1)
        await expect(rows.filter(has_text='服务端会名')).to_have_count(1)
        await expect(rows.filter(has_text='本机旧名')).to_have_count(0)
        # 既无服务端 title 也无本机会名键时仍退回「首项」兜底。
        await expect(rows.filter(has_text='首项「旧场首项」')).to_have_count(1)
        local_row = rows.filter(has_text='旧场恢复会名')
        local_meta = await local_row.locator('small').inner_text()
        self.assertIn('1 个环节', local_meta)
        self.assertNotIn('首项', local_meta)
        await local_row.click()
        await page.wait_for_url(lambda url: '/console-next.html' in url and 'session=' in url)
        await self.wait_console(page)
        sid = parse_qs(urlsplit(page.url).query).get('session', [''])[0]
        self.assertTrue(sid.startswith('mtg-'))
        self.assertEqual(await page.evaluate(
            "(sid) => localStorage.getItem('kunyu.rundown-title.v1.' + sid)", sid), '旧场恢复会名')
        self.assertEqual(await page.evaluate(
            "(sid) => window.KunyuRehearsalPlan?.titleFor?.(sid) || ''", sid), '旧场恢复会名')
        self.assertEqual(self.errors, [])

    async def test_prepared_plan_selection_loads_selected_plan_not_default(self):
        record = self.backend.seed_plan('prep-1', '季度经营会', version=3)
        record['plan']['cues'].append({
            'id': 'cue-2', 'title': '业务复盘', 'kind': 'human', 'minutes': 10, 'owner': '',
            'content': '业务复盘串词', 'backup': '', 'topic': '', 'question': '', 'backupQuestion': ''})
        record['updated_at'] = '2026-12-23T06:00:00Z'
        ctx = await self.new_context(1440, 900)
        page = await self.open_home(ctx, 1440)
        await page.locator('#homeStartMeetingTop').click()
        await expect(page.locator('#startPreparedSection')).to_be_visible()
        await page.locator('#startPlanList .start-plan-row').filter(has_text='季度经营会').click()
        await page.wait_for_url(lambda url: '/console-next.html' in url and 'session=' in url)
        await self.wait_console(page)
        await expect(page.locator('#guideTitle')).to_have_text('季度经营会')
        await expect(page.locator('#guideRundown button')).to_have_count(2)
        self.assertIn('旧会议串词', await page.locator('#guideScript').text_content())
        self.assertEqual(self.errors, [])


    async def test_newer_mainline_draft_beats_older_homepage_session(self):
        from datetime import datetime, timezone
        ctx = await self.new_context(390, 844)
        page = await self.open_home(ctx, 390)
        a_id = await page.evaluate("""() => {
            const started = window.KunyuMeetingSession.startNew(
                {sessionStorage, localStorage},
                {core: window.KunyuKickoffCore, now: Date.now() - 5000});
            return started.id;
        }""")
        self.assertTrue(a_id.startswith('mtg-'))
        record = self.backend.seed_plan('mainline-b-954', '现场运营月会')
        record['updated_at'] = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        record['title'] = '现场运营月会'
        await page.evaluate("""(id) => {
            localStorage.setItem('kunyu.last-rundown.v1', id);
            localStorage.setItem('kunyu.rundown-title.v1.' + id, '现场运营月会');
        }""", 'mainline-b-954')
        await page.reload(wait_until='domcontentloaded')
        await page.wait_for_function("() => typeof window.startNewMeeting === 'function'")
        await page.locator('nav.home-steps .home-start-btn').click()
        await expect(page.locator('#startResumeBtn')).to_be_visible()
        await expect(page.locator('#startResumeHint')).to_contain_text('现场运营月会')
        # Keeping the older homepage draft too: only the chosen one opens.
        self.assertTrue(await page.evaluate(
            "(id) => !!localStorage.getItem('kunyu.session.mirror.v1.' + id)", a_id))
        await page.locator('#startResumeBtn').click()
        await page.wait_for_url(lambda url: '/console-next.html' in url and 'rundown=mainline-b-954' in url)
        await self.wait_console(page)
        self.assertEqual(self.errors, [])

    async def test_older_mainline_draft_keeps_newer_homepage_session(self):
        ctx = await self.new_context(390, 844)
        page = await self.open_home(ctx, 390)
        a_id = await page.evaluate("""() => {
            const started = window.KunyuMeetingSession.startNew(
                {sessionStorage, localStorage},
                {core: window.KunyuKickoffCore, now: Date.now()});
            return started.id;
        }""")
        record = self.backend.seed_plan('mainline-old-954', '旧主线草稿')
        record['updated_at'] = '2026-01-01T00:00:00Z'
        await page.evaluate("""(id) => {
            localStorage.setItem('kunyu.last-rundown.v1', id);
        }""", 'mainline-old-954')
        await page.reload(wait_until='domcontentloaded')
        await page.wait_for_function("() => typeof window.startNewMeeting === 'function'")
        await page.locator('nav.home-steps .home-start-btn').click()
        await expect(page.locator('#startResumeBtn')).to_be_visible()
        await page.locator('#startResumeBtn').click()
        await page.wait_for_url(lambda url: '/console-next.html' in url and 'session=' + a_id in url)
        await self.wait_console(page)
        self.assertEqual(self.errors, [])

    async def test_same_template_legacy_plans_keep_both_local_titles(self):
        first = self.backend.seed_plan('legacy-fin-948', '正式开场')
        first['updated_at'] = '2026-12-24T02:00:00Z'
        second = self.backend.seed_plan('legacy-buy-948', '正式开场')
        second['updated_at'] = '2026-12-24T03:00:00Z'
        ctx = await self.new_context(1440, 900)
        page = await self.open_home(ctx, 1440)
        await page.evaluate("""() => {
          localStorage.setItem('kunyu.rundown-title.v1.legacy-fin-948', '财务月会');
          localStorage.setItem('kunyu.rundown-title.v1.legacy-buy-948', '采购月会');
        }""")
        await page.reload(wait_until='domcontentloaded')
        await page.wait_for_function("() => typeof window.startNewMeeting === 'function'")
        await page.locator('#homeStartMeetingTop').click()
        await expect(page.locator('#startMeetingDialog')).to_be_visible()
        rows = page.locator('#startPlanList .start-plan-row')
        await expect(rows.filter(has_text='财务月会')).to_have_count(1)
        await expect(rows.filter(has_text='采购月会')).to_have_count(1)
        await rows.filter(has_text='财务月会').click()
        await page.wait_for_url(lambda url: '/console-next.html' in url and 'session=' in url)
        await self.wait_console(page)
        sid = parse_qs(urlsplit(page.url).query).get('session', [''])[0]
        self.assertTrue(sid.startswith('mtg-'))
        self.assertEqual(await page.evaluate(
            "(sid) => localStorage.getItem('kunyu.rundown-title.v1.' + sid)", sid), '财务月会')
        self.assertEqual(self.errors, [])

if __name__ == '__main__':
    unittest.main()
