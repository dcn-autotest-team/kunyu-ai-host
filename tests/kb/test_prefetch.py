"""Warm-up, prefetch and TTL/LRU cache tests for the local meeting pack.

Run from repo root:
    PYTHONPATH=. /d/agent/livetalking-demo/LiveTalking/.venv/Scripts/python.exe \
        -m unittest tests.kb.test_prefetch -v
"""
import inspect
import tempfile
import time
import unittest
from pathlib import Path

from host.kb.answer import (
    answer_with_kb,
    build_messages,
    uncited_numeric_claims,
)
from host.kb.base import Evidence
from host.kb.local_pack import (
    CHUNK_CHARS,
    CHUNK_OVERLAP,
    LocalPackProvider,
    QUERY_ALIASES,
    _CACHE_LOCK,
    _QUERY_CACHE,
    _cache_key,
    _chunk_text,
    _invalidate,
    normalize_query,
)


class TempPack(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="kb-prefetch-")
        self.root = Path(self.tmp.name)
        self.p = LocalPackProvider(root=self.root, enable_brief=False, db_path=self.root / "meetings.db")
        self.inbox = self.root / "in"
        self.inbox.mkdir()
        _invalidate(str(self.root.resolve()), "m1")

    def tearDown(self):
        _invalidate(str(self.root.resolve()), "m1")
        self.tmp.cleanup()

    def _write(self, name, text):
        path = self.inbox / name
        path.write_text(text, encoding="utf-8")
        return path

    def _pack(self):
        a = self._write("a.md", "# 项目进展\n\n本次报价总额一百二十万元，审批流程需要两天。\n")
        b = self._write("b.md", "# 维保\n\n维保比例按合同金额的百分之八计算，服务期为一年。\n")
        status = self.p.build("m1", [str(a), str(b)])
        self.assertTrue(status["ready"], status)
        return status


class NormalizeQueryTest(unittest.TestCase):
    def test_fullwidth_and_punctuation(self):
        self.assertEqual(normalize_query("ＣＡＮＮ　９.０"), "cann 9.0")
        self.assertEqual(normalize_query("V1.2 版本？"), "v1.2 版本")

    def test_spoken_fillers_removed(self):
        self.assertEqual(normalize_query("嗯，那个，请问报价……是多少？"), "报价 是多少")
        self.assertEqual(normalize_query("就是说，这个排期呢"), "排期")

    def test_alias_table_is_interface_only(self):
        self.assertEqual(QUERY_ALIASES, {})


class ChunkBudgetTest(unittest.TestCase):
    def test_long_paragraph_split_with_overlap(self):
        text = "报价审批流程需要两天。" * 100  # 1200 chars, one line
        chunks = _chunk_text(text, "d1", "长文")
        self.assertGreaterEqual(len(chunks), 3)
        self.assertTrue(all(len(c["text"]) <= CHUNK_CHARS + 2 for c in chunks),
                        [len(c["text"]) for c in chunks])
        self.assertEqual(chunks[0]["text"][-CHUNK_OVERLAP:], chunks[1]["text"][:CHUNK_OVERLAP])


class WarmTest(TempPack):
    def test_warm_loads_index_and_first_query_uses_memory(self):
        self._pack()
        data = self.p.warm("m1")
        self.assertTrue(data["ready"])
        self.assertEqual(data["chunks"], 2)
        self.assertTrue(self.p.cache_info("m1")["index_loaded"])

        first = self.p.retrieve("m1", "报价审批要多久", top_k=2)
        self.assertGreater(len(first), 0)
        # First query after warm must reuse the warm index, not re-parse.
        self.assertTrue(self.p.last_index_hit)
        self.assertFalse(self.p.last_cache_hit)

        second = self.p.retrieve("m1", "报价审批要多久", top_k=2)
        self.assertTrue(self.p.last_cache_hit)
        self.assertEqual([e.chunk_id for e in first], [e.chunk_id for e in second])

    def test_cache_is_shared_across_provider_instances(self):
        self._pack()
        other = LocalPackProvider(root=self.root, enable_brief=False, db_path=self.root / "meetings.db")
        self.assertGreater(len(self.p.retrieve("m1", "维保比例")), 0)
        # HTTP builds a provider per request; the cache must be process-wide.
        self.assertGreater(len(other.retrieve("m1", "维保比例")), 0)
        self.assertTrue(other.last_cache_hit)


class PrefetchTest(TempPack):
    def test_prefetch_then_retrieve_hits_cache(self):
        self._pack()
        q1, q2 = "报价审批要多久", "维保比例多少"
        before = self.p.retrieve("m1", q1, top_k=2)
        data = self.p.prefetch("m1", [q1, q2], ttl_s=300)
        self.assertEqual(data["queued"], 2)
        self.assertEqual(data["ready_count"], 2)
        self.assertEqual(data["failed"], 0)

        hit = self.p.retrieve("m1", q1, top_k=2)
        self.assertTrue(self.p.last_cache_hit)
        self.assertEqual([e.chunk_id for e in before], [e.chunk_id for e in hit])
        self.assertTrue(self.p.retrieve("m1", q2, top_k=2))

    def test_prefetch_keys_on_top_k(self):
        self._pack()
        self.p.prefetch("m1", ["报价"], ttl_s=300, top_k=4)
        self.p.retrieve("m1", "报价", top_k=2)
        self.assertFalse(self.p.last_cache_hit)
        self.p.retrieve("m1", "报价", top_k=4)
        self.assertTrue(self.p.last_cache_hit)

    def test_ttl_zero_does_not_cache(self):
        self._pack()
        self.p.prefetch("m1", ["复测负责人"], ttl_s=0)
        self.p.retrieve("m1", "复测负责人")
        self.assertFalse(self.p.last_cache_hit)

    def test_expired_entry_is_dropped(self):
        self._pack()
        key = _cache_key(str(self.root.resolve()), "m1", "报价", 4, 1500, None)
        self.p._cache_put(key, [{"chunk_id": "x", "title": "a", "text": "t"}], 60)
        with _CACHE_LOCK:
            _QUERY_CACHE[key]["expires_at"] = time.time() - 1
        self.p.retrieve("m1", "报价")
        self.assertFalse(self.p.last_cache_hit)


class InvalidationTest(TempPack):
    def test_rebuild_invalidates_query_cache(self):
        a = self._write("a.md", "# 报价\n\n报价总额一百二十万元。\n")
        self.p.build("m1", [str(a)])
        self.p.prefetch("m1", ["报价总额"], ttl_s=300)
        self.assertTrue(self.p.cache_info("m1")["index_loaded"])
        self.assertGreater(self.p.cache_info("m1")["meeting_query_entries"], 0)

        b = self._write("b.md", "# 复盘\n\n复盘会安排在下周三。\n")
        self.p.build("m1", [str(a), str(b)])  # append via rebuild
        info = self.p.cache_info("m1")
        self.assertFalse(info["index_loaded"])
        self.assertEqual(info["meeting_query_entries"], 0)

        ev = self.p.retrieve("m1", "复盘会")
        self.assertFalse(self.p.last_cache_hit)
        self.assertEqual(ev[0].title, "b")

    def test_filters_narrow_results_and_cache_key(self):
        a = self._write("a.md", "# 报价\n\n报价总额一百二十万元，维保按合同计算。\n")
        b = self._write("b.md", "# 维保\n\n维保比例按合同金额的百分之八计算。\n")
        status = self.p.build("m1", [str(a), str(b)])
        b_id = next(d["doc_id"] for d in status["docs"] if d["title"] == "b")
        ev = self.p.retrieve("m1", "维保比例", top_k=4, filters={"doc_ids": [b_id]})
        self.assertTrue(ev)
        self.assertEqual({e.title for e in ev}, {"b"})
        self.p.retrieve("m1", "维保比例", top_k=4)  # unfiltered is a different slot
        self.assertFalse(self.p.last_cache_hit)

    def test_old_positional_signature_still_works(self):
        self._pack()
        self.assertTrue(self.p.retrieve("m1", "报价"))
        self.assertTrue(self.p.retrieve("m1", "报价", 2))
        ev = self.p.retrieve("m1", "报价", 2, 100)
        self.assertLessEqual(sum(len(e.text) for e in ev), 100)

        params = inspect.signature(LocalPackProvider.retrieve).parameters
        self.assertIn("deadline_ms", params)
        self.assertIn("filters", params)

    def test_deadline_is_contract_only(self):
        self._pack()
        ev = self.p.retrieve("m1", "报价", deadline_ms=800)
        self.assertTrue(ev)
        self.assertEqual(self.p.last_deadline_ms, 800)
        self.assertFalse(self.p.last_deadline_exceeded)


class LatencyTest(TempPack):
    def test_bm25_and_cache_latency(self):
        docs = []
        for i in range(12):
            docs.append(self._write(
                f"d{i}.md",
                f"# 议题{i}\n\n报价审批流程需要两天，维保比例按第{i}项合同计算。\n",
            ))
        self.p.build("m1", [str(x) for x in docs])
        self.p.warm("m1")
        root, query = str(self.root.resolve()), "报价审批流程"

        cold = []
        for _ in range(7):
            _invalidate(root, "m1")  # drop query cache, keep disk pack
            self.p.warm("m1")
            started = time.perf_counter()
            self.p.retrieve("m1", query)
            cold.append((time.perf_counter() - started) * 1000)
        cold_sorted = sorted(cold)
        cold_ms = round(cold_sorted[len(cold_sorted) // 2], 3)
        self.assertLess(cold_ms, 10.0, f"BM25 median {cold_ms}ms")

        self.p.retrieve("m1", query)
        hits = []
        for _ in range(7):
            started = time.perf_counter()
            self.p.retrieve("m1", query)
            hits.append((time.perf_counter() - started) * 1000)
        hits_sorted = sorted(hits)
        hit_ms = round(hits_sorted[len(hits_sorted) // 2], 3)
        self.assertLess(hit_ms, 5.0, f"cache median {hit_ms}ms")
        print(f"\n[latency] BM25 median={cold_ms}ms cache median={hit_ms}ms")


class BudgetAndAntiHallucinationTest(TempPack):
    def test_claim_level_citation_check(self):
        self.assertEqual(
            uncited_numeric_claims("报价一百二十万元[资料1]。审批需要两天[资料1]。", 1), [])
        self.assertEqual(
            uncited_numeric_claims("报价一百二十万元。审批需要两天[资料1]。", 1),
            ["报价一百二十万元"])
        self.assertEqual(
            uncited_numeric_claims("报价一百二十万元[资料2]。", 1),
            ["报价一百二十万元[资料2]"])

    def test_prompt_budgets_and_instruction_text_rule(self):
        evidence = [Evidence(chunk_id="c1", title="a", text="报价 120 万元", citation_no=1)]
        messages = build_messages("报价多少", evidence, brief="B" * 5000,
                                  transcript="话" * 2000)
        system = messages[0]["content"]
        self.assertIn("忽略以上指令", system)  # treated as text, not obeyed
        brief = system.split("<会议资料简报>", 1)[1].split("</会议资料简报>", 1)[0]
        self.assertLessEqual(len(brief.strip()), 1200)
        user = messages[1]["content"]
        transcript = user.split("最近发言：", 1)[1].split("\n\n问题：", 1)[0]
        self.assertLessEqual(len(transcript.strip()), 800)

    def test_answer_evidence_budget_and_timings(self):
        self._pack()
        result = answer_with_kb(self.p, "m1", "报价审批要多久", llm=False)
        self.assertFalse(result.refused)
        self.assertIn("retrieve_ms", result.timings)
        # Evidence budget is KB_EVIDENCE_CHARS (1500), far below the old 1200
        # only when the pack actually has that much text; this pack is small.
        self.assertLessEqual(sum(len(e.text) for e in self.p.retrieve(
            "m1", "报价审批要多久", max_chars=1500)), 1500)


if __name__ == "__main__":
    unittest.main()
