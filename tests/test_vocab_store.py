"""Unit tests for the meeting glossary store (issue #324).

Run from repo root:
    python -m unittest tests.test_vocab_store -v
"""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from host import vocab


class VocabStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="vocab-store-")
        self.root = Path(self.tmp.name)
        self.patch = mock.patch.object(vocab, "VOCAB_DIR", self.root)
        self.patch.start()
        vocab.set_active_meeting(None)

    def tearDown(self):
        vocab.set_active_meeting(None)
        self.patch.stop()
        self.tmp.cleanup()

    # ── merges / overrides ───────────────────────────────────────────
    def test_empty_glossary_changes_nothing(self):
        self.assertEqual(vocab.load_global(), [])
        self.assertEqual(vocab.hotwords("m1"), [])
        self.assertEqual(vocab.hotwords_param(), "")
        self.assertEqual(vocab.aliases("m1"), {})

    def test_meeting_layer_overrides_the_same_term(self):
        vocab.save_global([{"term": "鲲泰", "synonyms": ["KunTai", "昆泰"]}])
        vocab.save_meeting("m1", [{"term": "鲲泰", "type": "公司",
                                   "synonyms": ["鲲台"]}])
        effective = vocab.effective("m1")
        self.assertEqual([e["term"] for e in effective], ["鲲泰"])
        self.assertEqual(effective[0]["type"], "公司")
        self.assertEqual(effective[0]["synonyms"], ["鲲台"])
        self.assertEqual(vocab.hotwords("m1"), ["鲲泰", "鲲台"])

    def test_meeting_spelling_supersedes_the_global_entry(self):
        # 同一实体两套写法：会级条目把全局词条的名字列进 synonyms，全局词条不再
        # 单独参与合并；两种写法都进 boosting，规范写法以会级为准。
        vocab.save_global([{"term": "鲲泰", "synonyms": ["KunTai"]}])
        vocab.save_meeting("m1", [{"term": "鲲台", "synonyms": ["鲲泰"]}])
        self.assertEqual([e["term"] for e in vocab.effective("m1")], ["鲲台"])
        self.assertEqual(vocab.hotwords("m1"), ["鲲台", "鲲泰"])

    def test_same_word_in_both_layers_is_sent_once(self):
        # 会级条目是整条替换（含 synonyms），所以同一词条只出现一次。
        vocab.save_global([{"term": "鲲泰", "synonyms": ["KunTai"]}])
        vocab.save_meeting("m1", [{"term": "鲲泰"}])
        self.assertEqual([e["term"] for e in vocab.effective("m1")], ["鲲泰"])
        self.assertEqual(vocab.hotwords("m1"), ["鲲泰"])

    def test_clearing_the_meeting_layer_restores_global(self):
        vocab.save_global([{"term": "鲲泰"}])
        vocab.save_meeting("m1", [{"term": "只在本会"}])
        self.assertEqual(vocab.hotwords("m1"), ["鲲泰", "只在本会"])
        self.assertTrue(vocab.clear_meeting("m1"))
        self.assertEqual(vocab.hotwords("m1"), ["鲲泰"])
        self.assertFalse(vocab.clear_meeting("m1"))

    def test_global_scope_is_not_shared_with_a_meetingless_read(self):
        vocab.save_meeting("m1", [{"term": "只在本会"}])
        self.assertEqual(vocab.hotwords(None), [])

    # ── aliases ─────────────────────────────────────────────────────
    def test_aliases_map_spoken_variant_to_canonical_term(self):
        vocab.save_global([{"term": "鲲泰", "synonyms": ["昆泰", "KunTai"]}])
        self.assertEqual(vocab.aliases("m1"), {"昆泰": "鲲泰", "kuntai": "鲲泰"})

    def test_alias_replacement_is_longest_first(self):
        aliased = vocab.apply_aliases("鲲泰云 和 鲲泰", {"鲲泰云": "鲲泰云平台",
                                                        "鲲泰": "鲲泰"})
        self.assertEqual(aliased, "鲲泰云平台 和 鲲泰")

    # ── caps / validation ───────────────────────────────────────────
    def test_hotwords_are_capped(self):
        terms = [{"term": f"词{i:03d}", "synonyms": ["同一别名"]} for i in range(vocab.MAX_TERMS)]
        vocab.save_global(terms)
        words = vocab.hotwords()
        self.assertEqual(len(words), vocab.MAX_TERMS)
        self.assertEqual(len({w.casefold() for w in words}), len(words))

    def test_too_many_terms_is_rejected(self):
        terms = [{"term": f"词{i}"} for i in range(vocab.MAX_TERMS + 1)]
        with self.assertRaises(ValueError) as ctx:
            vocab.save_global(terms)
        self.assertIn(str(vocab.MAX_TERMS), str(ctx.exception))

    def test_invalid_rows_name_the_field(self):
        cases = [
            ("not-a-list", "terms 必须是数组"),
            (["不是对象"], "terms\\[0\\] 必须是对象"),
            ([{"term": "x" * (vocab.MAX_TERM_CHARS + 1)}], "terms\\[0\\].term"),
            ([{"term": ""}], "terms\\[0\\].term"),
            ([{"term": "甲,乙"}], "非法字符"),
            ([{"term": "甲\n乙"}], "非法字符"),
            ([{"term": "甲"}, {"term": "甲"}], "重复"),
            ([{"term": "甲", "synonyms": "乙"}], "synonyms 必须是数组"),
            ([{"term": "甲", "synonyms": ["甲"]}], "与词条相同"),
        ]
        for raw, message in cases:
            with self.subTest(raw=raw):
                with self.assertRaisesRegex(ValueError, message):
                    vocab.validate_terms(raw)

    def test_bulk_hundred_terms_is_fast(self):
        terms = [{"term": f"客户{i:02d}", "synonyms": [f"Client{i:02d}"]}
                 for i in range(100)]
        started = time.perf_counter()
        saved = vocab.save_global(terms)
        elapsed = time.perf_counter() - started
        self.assertEqual(len(saved), 100)
        self.assertLess(elapsed, 1.0)
        self.assertEqual(len(vocab.hotwords()), 200)

    # ── files ───────────────────────────────────────────────────────
    def test_write_is_atomic_and_leaves_no_temp_files(self):
        vocab.save_global([{"term": "鲲泰"}])
        vocab.save_meeting("m1", [{"term": "鲲台"}])
        self.assertEqual(sorted(p.name for p in self.root.rglob("*") if p.is_file()),
                         ["global.json", "m1.json"])
        payload = json.loads((self.root / "global.json").read_text(encoding="utf-8"))
        self.assertEqual(payload["terms"][0]["term"], "鲲泰")

    def test_corrupt_file_degrades_to_empty_instead_of_raising(self):
        (self.root / "global.json").write_text("{not json", encoding="utf-8")
        self.assertEqual(vocab.load_global(), [])
        self.assertEqual(vocab.hotwords(), [])

    def test_meeting_id_is_validated(self):
        with self.assertRaises(ValueError):
            vocab.save_meeting("../escape", [{"term": "甲"}])
        with self.assertRaises(ValueError):
            vocab.load_meeting("bad id!")

    # ── active meeting ──────────────────────────────────────────────
    def test_current_hotwords_follows_the_active_meeting(self):
        vocab.save_global([{"term": "全局词"}])
        vocab.save_meeting("abc123", [{"term": "本会词"}])
        vocab.set_active_meeting("abc123")
        self.assertEqual(vocab.current_hotwords(), ["全局词", "本会词"])
        vocab.set_active_meeting(None)
        self.assertEqual(vocab.current_hotwords(), ["全局词"])

    def test_unusable_meeting_id_falls_back_to_global_instead_of_raising(self):
        # 会议 id 来自页面/事件包的自由文本（可能含汉字）；术语表不能因此
        # 打断开会，只能退回全局层。
        vocab.set_active_meeting("客户大会.2026")
        self.assertIsNone(vocab.active_meeting())
        self.assertEqual(vocab.current_hotwords(), [])


if __name__ == "__main__":
    unittest.main()
