"""Run-scoped director return proofs in the existing KUNYU minutes SQLite database.

This store authorizes ONLY restoring the same director, never media/PGM actions.
The integration supplies trusted current brain.meeting_key, process/control epoch,
and last actual ShowState lease (including expiry). None may come from the request.
A new browser profile or an absent last owner must fail closed.
"""
import hashlib
import hmac
import re
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path

_TTL_MS = 24 * 60 * 60 * 1000
_HEX = re.compile(r"[0-9a-f]{64}\Z")

_TABLE = """
CREATE TABLE IF NOT EXISTS director_return_grants (
    meeting_key TEXT PRIMARY KEY,
    epoch TEXT NOT NULL,
    actor TEXT NOT NULL,
    lease_id TEXT NOT NULL,
    proof_digest BLOB NOT NULL CHECK (length(proof_digest)=32),
    expires_ms INTEGER NOT NULL
)
"""
_CLOSE = """
CREATE TRIGGER IF NOT EXISTS director_return_on_close AFTER UPDATE OF status ON meetings
WHEN NEW.status <> 'live'
BEGIN DELETE FROM director_return_grants WHERE meeting_key=NEW.meeting_key; END
"""
_DELETE = """
CREATE TRIGGER IF NOT EXISTS director_return_on_delete AFTER DELETE ON meetings
BEGIN DELETE FROM director_return_grants WHERE meeting_key=OLD.meeting_key; END
"""


def _hash(proof):
    if not isinstance(proof, str) or not _HEX.fullmatch(proof):
        return None
    return hashlib.sha256(bytes.fromhex(proof)).digest()


def _label(s):
    return isinstance(s, str) and 0 < len(s) <= 255


class DirectorReturnStore:
    """Use on explicit ownership change and on verified return, not on every poll.

    Instantiate only after MinutesStore initialized the DB, never by trusting a
    browser-supplied path. Callers must not convert database errors into grants.
    """
    def __init__(self, db_path, *, now_ms=None, timeout=0.25):
        self._uri = Path(db_path).resolve().as_uri() + "?mode=rw"
        self._timeout = timeout
        self._clock = now_ms or (lambda: time.time_ns() // 1_000_000)
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(_TABLE)
            db.execute(_CLOSE)
            db.execute(_DELETE)

    def _connect(self):
        return sqlite3.connect(self._uri, uri=True, timeout=self._timeout)

    def after_new_owner(self, *, meeting_key, epoch, actor, lease_id, consent):
        """Called ONLY synchronously with an accepted, genuinely NEW lease.

        No retrofit of a visible id, renew, duplicate command or failed acquire.
        A legacy new owner (consent=False) also invalidates prior authority.
        Return raw random proof ONCE, privately (e.g., Secure HttpOnly cookie);
        never include it in commands, cached responses, public state or audit.
        """
        if not all(map(_label, (meeting_key, epoch, actor, lease_id))):
            return None
        now = self._clock()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT epoch,lease_id FROM director_return_grants WHERE meeting_key=?",
                             (meeting_key,)).fetchone()
            # A retry may not issue a replacement proof for a currently bound lease.
            if row == (epoch, lease_id):
                return None
            db.execute("DELETE FROM director_return_grants WHERE meeting_key=?", (meeting_key,))
            if consent is not True:
                return None
            proof = secrets.token_hex(32)
            changed = db.execute("""
                INSERT INTO director_return_grants
                SELECT meeting_key,?,?,?,?,? FROM meetings
                WHERE meeting_key=? AND status='live' AND ended_at IS NULL
            """, (epoch, actor, lease_id, _hash(proof), now + _TTL_MS, meeting_key)).rowcount
            return proof if changed == 1 else None

    def restore(self, *, meeting_key, epoch, actor, last_lease, next_lease, proof):
        """Atomic compare-and-swap; never creates a missing grant.

        last_lease and actor MUST describe the server-observed last owner, not
        supplied JSON/headers. If the current lease has expired, the caller
        supplies a fresh server-generated next_lease; for a still-active same
        owner it may supply the same id. Only install it after True, serialized
        with all ownership/end transitions, and do NOT emit media effects.
        """
        digest = _hash(proof)
        if digest is None or not all(map(_label, (meeting_key, epoch, actor, last_lease, next_lease))):
            return False
        now = self._clock()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT g.proof_digest FROM director_return_grants AS g
                JOIN meetings AS m USING(meeting_key)
                WHERE m.status='live' AND m.ended_at IS NULL AND g.meeting_key=?
                  AND g.epoch=? AND g.actor=? AND g.lease_id=? AND g.expires_ms>?
            """, (meeting_key, epoch, actor, last_lease, now)).fetchone()
            if not row or not hmac.compare_digest(row[0], digest):
                return False
            db.execute("UPDATE director_return_grants SET lease_id=?,expires_ms=? WHERE meeting_key=?",
                       (next_lease, now + _TTL_MS, meeting_key))
            return True

    def released(self, *, meeting_key, epoch, lease_id):
        """Only the exact released grant; a delayed old release cannot revoke a successor."""
        if not all(map(_label, (meeting_key, epoch, lease_id))):
            return
        with closing(self._connect()) as db, db:
            db.execute("DELETE FROM director_return_grants WHERE meeting_key=? AND epoch=? AND lease_id=?",
                       (meeting_key, epoch, lease_id))
