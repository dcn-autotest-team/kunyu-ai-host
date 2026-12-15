"""Glossary synonyms as KB query aliases (issue #324).

Run from repo root:
    python -m unittest tests.kb.test_vocab_aliases -v
"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from host import vocab
from host.kb.answer import answer_with_kb
from host.kb.local_pack import LocalPackProvider, invalidate_query_cache


class VocabAliasTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="kb-vocab-")
        self.root = Path(self.tmp.name)
        self.p = LocalPackProvider(root=self.root, enable_brief=False,
                                   db_path=self.root / "meetings.db")
        self.inbox = self.root / "in"
        self.inbox.mkdir()
        self.vocab_patch = mock.patch.object(vocab, "VOCAB_DIR", self.root / "vocab")
        self.vocab_patch.start()
        vocab.set_active_meeting(None)
        invalidate_query_cache(None)

    def tearDown(self):
        invalidate_query_cache(None)
        vocab.set_active_meeting(None)
        self.vocab_patch.stop()
        self.tmp.cleanup()

    def _build(self, meeting_id):
        path = self.inbox / f"{meeting_id}.md"
        path.write_text("# 客户\n\n鲲泰是本项目的最终客户，负责年度维保验收。\n", encoding="utf-8")
        status = self.p.build(meeting_id, [str(path)])
        self.assertTrue(status["ready"], status)

    def test_homophone_query_only_hits_after_the_synonym_is_configured(self):
        self._build("m1")
        self.assertEqual(self.p.retrieve("m1", "昆泰是谁", top_k=2), [])

        vocab.save_meeting("m1", [{"term": "鲲泰", "synonyms": ["昆泰"]}])
        invalidate_query_cache("m1")
        hits = self.p.retrieve("m1", "昆泰是谁", top_k=2)
        self.assertTrue(hits)
        self.assertIn("鲲泰", hits[0].text)

    def test_cached_answer_from_before_the_edit_is_dropped(self):
        self._build("m1")
        stale = self.p.retrieve("m1", "昆泰是谁", top_k=2)
        self.assertEqual(stale, [])
        vocab.save_meeting("m1", [{"term": "鲲泰", "synonyms": ["昆泰"]}])
        # 没有失效就会命中旧缓存（TTL 300s）；这里显式验证失效函数的作用。
        dropped = invalidate_query_cache("m1")
        self.assertEqual(dropped, 1)
        self.assertTrue(self.p.retrieve("m1", "昆泰是谁", top_k=2))

    def test_global_terms_apply_but_meeting_override_is_scoped(self):
        for meeting_id in ("m1", "m2"):
            self._build(meeting_id)
        vocab.save_global([{"term": "鲲泰", "synonyms": ["鲲台"]}])
        self.assertTrue(self.p.retrieve("m1", "鲲台是谁", top_k=2))
        self.assertTrue(self.p.retrieve("m2", "鲲台是谁", top_k=2))

        vocab.save_meeting("m1", [{"term": "客户", "synonyms": ["鲲泰"]}])
        invalidate_query_cache("m1")
        # m1 now maps 鲲泰 -> 客户; m2 still maps 鲲泰 -> 鲲泰 from the global layer.
        self.assertIn("客户", self.p.retrieve("m1", "鲲泰是谁", top_k=2)[0].text)
        self.assertIn("鲲泰", self.p.retrieve("m2", "鲲泰是谁", top_k=2)[0].text)

    def test_empty_query_after_aliasing_still_returns_nothing(self):
        self._build("m1")
        self.assertEqual(self.p.retrieve("m1", "是什么", top_k=2), [])

    def test_ask_gate_expands_the_synonym_before_citing(self):
        """#416: /api/kb/ask went through the gate with the unexpanded variant."""
        self._build("m1")
        before = answer_with_kb(self.p, "m1", "昆泰是谁", llm=False)
        self.assertTrue(before.refused)
        self.assertEqual(before.error, "no_evidence")

        vocab.save_meeting("m1", [{"term": "鲲泰", "synonyms": ["昆泰"]}])
        invalidate_query_cache("m1")
        after = answer_with_kb(self.p, "m1", "昆泰是谁", llm=False)
        self.assertFalse(after.refused)
        self.assertTrue(after.citations)
        self.assertIn("鲲泰", after.text)

    def test_ask_without_glossary_still_refuses_the_spoken_variant(self):
        """An empty glossary must keep the pre-#324 behaviour: no alias, no hit."""
        self._build("m1")
        result = answer_with_kb(self.p, "m1", "昆泰是谁", llm=False)
        self.assertTrue(result.refused)
        self.assertEqual(result.error, "no_evidence")
        self.assertEqual(result.citations, [])

    def test_another_terms_alias_does_not_rescue_an_unrelated_question(self):
        """The expansion must feed the gate, not blanket-match every sentence."""
        self._build("m1")
        vocab.save_meeting("m1", [{"term": "鲲泰", "synonyms": ["昆泰"]}])
        invalidate_query_cache("m1")
        self.assertIn("鲲泰", answer_with_kb(self.p, "m1", "昆泰是谁", llm=False).text)
        unrelated = answer_with_kb(self.p, "m1", "预算总额是多少", llm=False)
        self.assertTrue(unrelated.refused)
        self.assertEqual(unrelated.error, "no_evidence")


if __name__ == "__main__":
    unittest.main()
