"""Meeting-scoped director checkpoints. Never start a host, take a lease, or replay."""
import json
import re
from contextlib import closing, contextmanager
from .store import _db, connect

RUNDOWN = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}')
CUE = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,47}')
DECK = re.compile(r'[0-9a-f]{32}')
TEXT = dict(title=120, owner=80, topic=500, content=4000, backup=4000,
            question=500, backupQuestion=500)
SCENES = {'avatar_live', 'holding', 'emergency_line', 'blackout', 'qa_card', 'lower_third'}


class Conflict(Exception):
    pass


def integer(x, lo, hi):
    return type(x) is int and lo <= x <= hi


def compact(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def match(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def clean_plan(plan):
    """Match kickoff-core's exported (not internal editor) format; reject extra metadata."""
    if (not isinstance(plan, dict) or set(plan) != {'schema', 'cues'} or
            plan['schema'] != 'kunyu-kickoff-plan/1' or not isinstance(plan['cues'], list)
            or not 1 <= len(plan['cues']) <= 64):
        raise ValueError
    ids = set()
    qa = 0
    for cue in plan['cues']:
        if not isinstance(cue, dict) or set(cue) - ({'id','minutes','kind','deck','titleStyle','voice'} | TEXT.keys()):
            raise ValueError
        if (not match(CUE, cue.get('id')) or cue['id'] in ids or
                cue.get('kind') not in ('fixed','human','break','qa','buffer') or
                not integer(cue.get('minutes'), 0, 180)):
            raise ValueError
        ids.add(cue['id'])
        qa += cue['kind'] == 'qa'
        for key, limit in TEXT.items():
            value = cue.get(key, '' if key in ('topic','question','backupQuestion') else None)
            # Unicode code points, matching kickoff-core's [...value].length and the 4000 字 contract.
            if (not isinstance(value, str) or len(value) > limit or
                    (key == 'title' and not value.strip())):
                raise ValueError
        # The classic title card is the original wire format (no extra key).
        if 'titleStyle' in cue and cue['titleStyle'] not in ('spotlight', 'summit'):
            raise ValueError
        if 'voice' in cue and (not isinstance(cue['voice'], str)
                or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{1,63}', cue['voice'])
                or cue['voice'].lower() in {'default', 'none', 'null', 'vivian', 'auto'}):
            raise ValueError
        deck = cue.get('deck')
        if deck is not None and (not isinstance(deck,dict) or set(deck)-{'id','title','pages','startPage'}
                or not match(DECK,deck.get('id')) or not isinstance(deck.get('title'),str)
                or not deck['title'].strip() or len(deck['title']) > 160
                or re.search(r'[\x00-\x1f\x7f]', deck['title'])
                or not integer(deck.get('pages'),1,50)
                or not integer(deck.get('startPage',1),1,deck['pages'])):
            raise ValueError
    result = compact(plan)
    if qa > 1 or len(result.encode('utf-8')) > 65536:
        raise ValueError
    return result


def program_view(snapshot):
    program = snapshot.get('program') or {}
    scene = program.get('scene')
    result = {'scene': scene} if scene in SCENES else {}
    data = program.get('data') or {}
    graphic = (snapshot.get('graphic') or {}).get('program') or {}
    if graphic.get('kind') == 'deck' and match(DECK,graphic.get('id')):
        result['deck_id'] = graphic['id']
        page = graphic.get('page')
        if integer(page,1,50):
            result['page'] = page
        if graphic.get('layout') == 'full':
            data = graphic   # never bind an unbound full-screen deck to the obscured base cue
    if match(RUNDOWN,data.get('rundown_id')) and match(CUE,data.get('cue_id')):
        result.update(rundown_id=data['rundown_id'], cue_id=data['cue_id'])
    return result


@contextmanager
def transaction(path, key):
    with closing(connect(_db(path))) as con:
        con.execute('BEGIN IMMEDIATE')
        try:
            if not con.execute("SELECT 1 FROM meetings WHERE meeting_key=? AND status='live'",(key,)).fetchone():
                raise Conflict
            con.execute('INSERT OR IGNORE INTO meeting_director(meeting_key) VALUES (?)',(key,))
            yield con
            con.commit()
        except BaseException:
            con.rollback()
            raise


def read(path, key):
    with closing(connect(_db(path))) as con:
        row = con.execute("""SELECT m.status,m.ended_at,d.version,d.rundown_id,d.plan_json,
            d.program_json,d.phase_json, COALESCE(length(n.markdown)>0,0) AS minutes_ready
            FROM meetings m LEFT JOIN meeting_director d USING(meeting_key)
            LEFT JOIN minutes_docs n USING(meeting_key)
            WHERE m.meeting_key=?""",(key,)).fetchone()
    if not row:
        return None
    phase = json.loads(row['phase_json'] or 'null')
    if isinstance(phase, dict):
        phase.pop(_STEP, None)
        phase = phase or None
    return dict(meeting_key=key, version=row['version'] or 0, rundown_id=row['rundown_id'] or '',
                plan=json.loads(row['plan_json'] or 'null'), program=json.loads(row['program_json'] or 'null'),
                phase=phase, minutes_ref=key,
                status=row['status'], ended_at=row['ended_at'], minutes_ready=bool(row['minutes_ready']))


def archived_minutes(path, key):
    """Exact closed run only: never fall back to another meeting of this client."""
    with closing(connect(_db(path))) as con:
        row = con.execute("""SELECT d.markdown FROM minutes_docs d JOIN meetings m USING(meeting_key)
            WHERE m.meeting_key=? AND m.status='closed' AND length(d.markdown)>0""",(key,)).fetchone()
    return row['markdown'] if row else None


def save_plan(path, key, version, rundown, serialized, *, still_authorized):
    with transaction(path, key) as con:
        # Recheck *after* SQLite contention; an old tab must not change the successor's meeting.
        if not still_authorized():
            raise Conflict
        if not con.execute("""UPDATE meeting_director SET version=version+1,plan_json=?,rundown_id=?
            WHERE meeting_key=? AND version=?""",(serialized,rundown,key,version)).rowcount:
            raise Conflict


def write_program(path, key, snapshot):
    revision = snapshot.get('revision')
    if not integer(revision,0,2**53-1):
        return
    value = compact(program_view(snapshot))
    with transaction(path, key) as con:
        con.execute("""UPDATE meeting_director SET program_revision=?,program_json=?
            WHERE meeting_key=? AND program_revision<?""",(revision,value,key,revision))


# Keep the last director-issued cue claim inside the existing meeting row. This
# is not a replay queue: a crash after reservation must never trigger speech.
_STEP = '_rundown_step'


def _phase_row(con, key):
    row = con.execute("SELECT phase_json FROM meeting_director WHERE meeting_key=?", (key,)).fetchone()
    return json.loads(row[0] or '{}') if row else {}


def last_step(con, key):
    return _phase_row(con, key).get(_STEP)


def write_step(con, key, step, *, phase=None):
    phase = _phase_row(con, key) if phase is None else dict(phase)
    phase[_STEP] = step
    con.execute('UPDATE meeting_director SET phase_json=? WHERE meeting_key=?', (compact(phase), key))


def write_phase(path, key, phase):
    with transaction(path, key) as con:
        step = last_step(con, key)
        if step is not None:
            phase = dict(phase, **{_STEP: step})
        con.execute('UPDATE meeting_director SET phase_json=? WHERE meeting_key=?',(compact(phase),key))
