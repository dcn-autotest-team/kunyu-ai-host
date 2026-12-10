"""Private director data for an active meeting; nothing here controls the stage."""
import asyncio
import json
import sqlite3
import sys
from aiohttp import web
from utils.logger import logger

# Only actions capable of changing Program. Never persist a token, command or whole show snapshot.
PROGRAM = {'take','program_set','rollback','panic','recover','graphic_take','graphic_clear','graphic_page','deck_back'}


def live_context():
    # Do not initialize the host/audio stack just to ask whether a meeting exists.
    module = sys.modules.get('host.runner')
    runner = getattr(module, 'runner', None)
    brain = getattr(runner, 'brain', None)
    if brain is None or getattr(brain, 'state', None) not in getattr(module, 'LIVE_STATES', ()) :
        return None
    store = getattr(getattr(brain, 'minutes_engine', None), 'store', None)
    if not store or not store.meeting_key:
        return None
    return brain, store.db_path, store.meeting_key


async def capture_program(ctx, result):
    if not ctx or ctx != live_context() or result.get('duplicate'):
        return
    from host.minutes import director as db
    try:
        await asyncio.to_thread(db.write_program, ctx[1], ctx[2], result['state'])
    except db.Conflict:
        pass  # meeting ended before the write completed
    except Exception:
        # An already applied live operation must retain its original response.
        logger.exception('[SHOW] meeting program checkpoint unavailable')


async def capture_phase(previous):
    ctx = live_context()
    if not ctx:
        return None
    brain, path, key = ctx
    # No transcript, speech queue, microphone, session ID or lease leaves this process.
    with brain._lock:
        phase = dict(state=brain.state, current=brain.current, item_started_at=brain.item_started_at,
                     standby=bool(brain._standby))
    marker = (key, phase)
    if marker != previous:
        from host.minutes import director as db
        try:
            await asyncio.to_thread(db.write_phase, path, key, phase)
        except db.Conflict:
            return None
    return marker


def setup(app, *, authorized, configured, show_state):
    from server.show_routes import _no_store, _unauthorized
    def deny(req):
        # Unlike stage snapshots, an unpublished script is not an audience resource.
        if not configured():
            return _no_store({'code':'director_auth_required','message':'保存会议资料需配置编导控制令牌。'},403)
        if not authorized(req):
            return _unauthorized()
        return None

    async def endpoint(req):
        denied = deny(req)
        if denied is not None:
            return denied
        from host.minutes import director as db
        ctx = live_context()
        changed = {'code':'meeting_changed','message':'会议或节目单已变更，请刷新后再保存。'}
        if not ctx:
            return _no_store({'code':0,'data':None} if req.method=='GET' else changed,
                             200 if req.method=='GET' else 409)
        _, path, key = ctx
        try:
            if req.method == 'PUT':
                # Enforce a real bound even for chunked bodies (the app accepts large PPT uploads).
                raw = bytearray()
                async for chunk in req.content.iter_chunked(16384):
                    raw.extend(chunk)
                    if len(raw)>80000:
                        return _no_store({'code':'too_large','message':'节目单过大。'},413)
                payload = json.loads(raw)
                if not isinstance(payload,dict):
                    raise ValueError
                if payload.get('meeting_key') != key:
                    return _no_store(changed,409)
                state = show_state(req.app)
                def owns_lease():
                    lease = state.active_lease()
                    return bool(lease and isinstance(payload.get('lease_id'),str) and
                                lease.get('id') == payload['lease_id'] and
                                isinstance(payload.get('actor'),str) and lease.get('actor') == payload['actor'])
                if not owns_lease():
                    return _no_store({'code':'lease_required','message':'请先接管编导。'},403)
                version = payload.get('expected_version')
                if not db.integer(version,0,2**53-1) or not db.match(db.RUNDOWN,payload.get('rundown_id')):
                    raise ValueError
                serialized = db.clean_plan(payload.get('plan'))
                await asyncio.to_thread(db.save_plan,path,key,version,payload['rundown_id'],serialized,
                                        still_authorized=lambda: ctx == live_context() and owns_lease())
            data = await asyncio.to_thread(db.read,path,key)
            if ctx != live_context() or not data or data['status'] != 'live':
                return _no_store({'code':0,'data':None} if req.method=='GET' else changed,
                                 200 if req.method=='GET' else 409)
            return _no_store({'code':0,'data':data})
        except db.Conflict:
            return _no_store(changed,409)
        except (ValueError, RecursionError):
            return _no_store({'code':'invalid','message':'无法保存：节目单格式不正确。'},400)
        except (OSError, sqlite3.Error):
            logger.exception('[SHOW] meeting-session database unavailable')
            return _no_store({'code':'unavailable','message':'会议资料暂不可用，请重试。'},503)
    async def archive(req):
        denied = deny(req)
        if denied is not None:
            return denied
        from host.minutes import director as db
        from host.minutes.store import meeting_db_path
        key = req.match_info['key']
        # Use the same DB as the live store if installed with an explicit minutes root.
        ctx = live_context()
        path = ctx[1] if ctx else meeting_db_path()
        not_found = {'code':'not_found','message':'找不到指定会议的归档。'}
        try:
            if req.path.endswith('/minutes'):
                md = await asyncio.to_thread(db.archived_minutes, path, key)
                if md is not None:
                    return web.Response(text=md,content_type='text/markdown',headers={
                        'Cache-Control':'no-store','X-Content-Type-Options':'nosniff'})
            else:
                data = await asyncio.to_thread(db.read, path, key)
                if data and data['status'] == 'closed':
                    return _no_store({'code':0,'data':data})
            return _no_store(not_found,404)
        except (OSError, sqlite3.Error):
            logger.exception('[SHOW] meeting-session archive unavailable')
            return _no_store({'code':'unavailable','message':'会议资料暂不可用，请重试。'},503)

    app.router.add_get('/api/show/meeting-session/{key:[A-Za-z0-9_-]{1,96}}',archive,allow_head=False)
    app.router.add_get('/api/show/meeting-session/{key:[A-Za-z0-9_-]{1,96}}/minutes',archive,allow_head=False)
    app.router.add_get('/api/show/meeting-session',endpoint,allow_head=False)
    app.router.add_put('/api/show/meeting-session',endpoint)
