"""Pure SQLite authorization contracts; no GPU, network, media, or installed optional deps."""
import concurrent.futures
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from server.director_resume_store import DirectorReturnStore


class DirectorReturnTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "meetings.db"
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE meetings(meeting_key TEXT PRIMARY KEY,status TEXT,ended_at TEXT)")
            db.executemany("INSERT INTO meetings VALUES (?,'live',NULL)", [("first",), ("next",)])
        self.now = 100000
        self.store = DirectorReturnStore(self.path, now_ms=lambda: self.now)
        self.ctx = dict(meeting_key="first", epoch="epoch1", actor="directorA")
        self.proof = self.bind("L1")

    def bind(self, lease, consent=True, **change):
        return self.store.after_new_owner(**{**self.ctx, **change}, lease_id=lease, consent=consent)

    def resume(self, old="L1", new="L1", proof=None, **change):
        return self.store.restore(**{**self.ctx, **change}, last_lease=old,
                                  next_lease=new, proof=self.proof if proof is None else proof)

    def db(self, sql, args=()):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(sql, args).fetchall()

    def test_refresh_same_owner_and_renewal_after_lease_timeout(self):
        self.assertTrue(self.resume())
        self.now += 300001
        self.assertTrue(self.resume(new="L2"))
        self.assertFalse(self.resume(old="L1", new="OLD"))
        self.assertTrue(self.resume(old="L2", new="L2"))

    def test_restart_of_store_reopens_existing_sqlite_only(self):
        self.store = DirectorReturnStore(self.path, now_ms=lambda: self.now)
        self.assertTrue(self.resume())
        self.assertFalse(self.resume(epoch="other-boot"))

    def test_fresh_sql_readers_never_observe_plaintext(self):
        self.assertRegex(self.proof, r"^[0-9a-f]{64}$")
        rows = self.db("SELECT * FROM director_return_grants")
        self.assertEqual(len(rows), 1)
        self.assertNotIn(self.proof, repr(rows))
        stored = rows[0][4]
        self.assertEqual(len(stored),32)
        self.assertNotEqual(bytes.fromhex(self.proof), stored)
        self.assertFalse(self.resume(proof=stored.hex()))

    def test_wrong_owner_lease_epoch_run_credential_all_deny(self):
        for bad in (dict(actor="directorB"),dict(epoch="epoch2"),dict(meeting_key="next"),
                    dict(old="lost"),dict(old=""),dict(proof="0"*64),dict(proof="invalid")):
            with self.subTest(bad=list(bad)):
                self.assertFalse(self.resume(**bad))
        self.assertTrue(self.resume())

    def test_cookie_age_is_bounded_even_if_an_old_lease_is_known(self):
        self.now += 24*3600*1000
        self.assertFalse(self.resume())

    def test_rotation_invalidates_old_owner_and_old_proof(self):
        new_proof = self.bind("L2", actor="directorB")
        self.assertIsNotNone(new_proof)
        self.assertNotEqual(self.proof, new_proof)
        self.assertFalse(self.resume())
        self.assertFalse(self.resume(old="L2",new="L2",actor="directorB"))
        self.assertTrue(self.resume(old="L2",new="L2",actor="directorB",proof=new_proof))

    def test_legacy_new_owner_without_consent_removes_prior_proof(self):
        self.assertIsNone(self.bind("L2",False,actor="directorB"))
        self.assertFalse(self.resume())
        self.assertEqual(self.db("SELECT count(*) FROM director_return_grants"),[(0,)])

    def test_no_reissuing_proof_for_duplicate_lease(self):
        self.assertIsNone(self.bind("L1"))
        self.assertTrue(self.resume())

    def test_release_and_delayed_old_release(self):
        self.store.released(meeting_key="first",epoch="epoch1",lease_id="other")
        self.assertTrue(self.resume())
        self.store.released(meeting_key="first",epoch="epoch1",lease_id="L1")
        self.assertFalse(self.resume())

    def test_close_clears_proof_even_if_someone_resets_db_status_later(self):
        self.db("UPDATE meetings SET status='closed',ended_at='2026-12-10' WHERE meeting_key='first'")
        self.assertEqual(self.db("SELECT count(*) FROM director_return_grants"),[(0,)])
        self.assertIsNone(self.bind("L3"))
        self.db("UPDATE meetings SET status='live',ended_at=NULL WHERE meeting_key='first'")
        self.assertFalse(self.resume())
        self.assertIsNone(self.bind("L3",meeting_key="missing"))

    def test_deletion_never_transfers_old_grant_to_recreated_row(self):
        self.db("DELETE FROM meetings WHERE meeting_key='first'")
        self.db("INSERT INTO meetings VALUES ('first','live',NULL)")
        self.assertFalse(self.resume())

    def test_simultaneous_expired_lease_restore_only_one_successor(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda new: self.resume(new=new), ["L2","L3"]))
        self.assertEqual(sum(results),1)
        self.assertFalse(self.resume())

    def test_missing_database_does_not_create_or_grant(self):
        missing = self.path.parent / "missing.db"
        with self.assertRaises(sqlite3.OperationalError):
            DirectorReturnStore(missing)
        self.assertFalse(missing.exists())


if __name__ == '__main__':
    unittest.main()
