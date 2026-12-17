"""#425：固定台词种子必须覆盖 ``_closing_line`` 的全部静态分支。

E2E-A 全缓存门禁只比对 kind 序列，收尾那句 miss 一次就把“全缓存”证据链
打断（`final_to_audio_p50` 也被现场合成拖过 0.5s）。收尾话术按纪要产出分四支
（host/closing_lines.py）：两支是固定文案，必须出现在每个音色种子
``deploy/cache/seed_wave_*.json``；另两支带本场条数，设计上无法静态预热。

这个用例遍历分支矩阵：任何新增分支没在 ``VARIANT_POLICY`` 登记、或种子里漏了
一条固定分支，都会红。纯 stdlib + 本仓模块，进 GitHub 静态门。
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from host.closing_lines import STATIC_VARIANTS, VARIANT_POLICY, closing_variant

ROOT = Path(__file__).resolve().parents[1]
SEED_GLOB = "seed_wave_*.json"  # 每个音色一份固定台词种子


def _closing_texts(path: Path) -> set[str]:
    """种子里的 closing 原文，按缓存 key 同样的空白归一化比较。"""
    raw = json.loads(path.read_text("utf-8"))
    return {" ".join((it.get("text") or "").split())
            for it in raw
            if str(it.get("kind") or "") == "closing"}


class ClosingSeedCoverageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        seeds_dir = ROOT / "deploy" / "cache"
        cls.seeds = {p.name: _closing_texts(p)
                     for p in sorted(seeds_dir.glob(SEED_GLOB))}

    def test_seed_files_present(self):
        self.assertTrue(self.seeds,
                        f"deploy/cache 下没有 {SEED_GLOB}")

    def _branch_matrix(self):
        """枚举 ``closing_variant`` 的所有分支：条数 0..2 × 是否空会。

        覆盖“有结论/只有待办/风险独占/固定两版”；新加分支会产出未登记的
        variant_id，被 ``test_every_branch_is_declared`` 抓住。
        """
        seen = {}
        for decisions in range(3):
            for actions in range(3):
                for risks in range(3):
                    for transcript in (False, True):
                        vid, text = closing_variant(
                            {"decision": decisions, "action": actions,
                             "risk": risks}, transcript)
                        seen.setdefault(vid, text)
        return seen

    def test_every_branch_is_declared(self):
        seen = self._branch_matrix()
        self.assertEqual(sorted(set(seen) - set(VARIANT_POLICY)), [],
                         "收尾分支没在 host/closing_lines.py 的 VARIANT_POLICY 登记")
        self.assertEqual(sorted(set(VARIANT_POLICY) - set(seen)), [],
                         "VARIANT_POLICY 里有走不到的死分支（矩阵没覆盖到）")

    def test_every_static_branch_is_in_every_seed(self):
        seen = self._branch_matrix()
        static = {vid: text for vid, text in seen.items()
                  if VARIANT_POLICY[vid]["seedable"]}
        self.assertEqual(sorted(static), sorted(STATIC_VARIANTS))
        for vid, text in static.items():
            self.assertEqual(text, STATIC_VARIANTS[vid], vid)
            for name, seeded in self.seeds.items():
                with self.subTest(seed=name, variant=vid):
                    self.assertIn(
                        text, seeded,
                        f"{name} 缺 {vid}（#425：这句会现场合成，E2E-A 必然 miss）")

    def test_dynamic_branches_are_declared_not_seeded(self):
        """带条数的分支随会议内容变化，种子不该假装覆盖它。"""
        seen = self._branch_matrix()
        dynamic = {vid: text for vid, text in seen.items()
                   if not VARIANT_POLICY[vid]["seedable"]}
        self.assertTrue(dynamic, "至少要有两条依赖条数的分支")
        for vid, text in dynamic.items():
            self.assertTrue(VARIANT_POLICY[vid]["reason"], f"{vid} 缺理由")
            for name, seeded in self.seeds.items():
                with self.subTest(seed=name, variant=vid):
                    self.assertNotIn(
                        " ".join(text.split()), seeded,
                        f"{name} 不应为动态分支 {vid} 预置条数文案")


if __name__ == "__main__":
    unittest.main()
