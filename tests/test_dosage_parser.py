"""M4 dosage_parser 单元测试：炮制工艺克重联合抽取与受控束搜索（TRAP-49）。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from herb_term_search.core.pharmacopoeia_store import PharmacopoeiaStore
from herb_term_search.dosage_parser.service import DosageParserService
from herb_term_search.materia_dict.service import MateriaDictService
from herb_term_search.script_cleaner.service import ScriptCleanerService

SAMPLE_CATALOG = Path(__file__).resolve().parents[1] / "sample_data" / "pharmacopoeia_catalog.json"


class TestDosageParser(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = PharmacopoeiaStore(Path(self.tmp.name) / "parser.sqlite3")
        self.cleaner = ScriptCleanerService()
        self.materia = MateriaDictService(store=self.store, cleaner=self.cleaner)
        self.materia.load_catalog_file(SAMPLE_CATALOG)
        self.parser = DosageParserService(cleaner=self.cleaner, materia_dict=self.materia)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_joint_processing_dosage_and_decocting_extraction(self) -> None:
        res = self.parser.parse_and_expand("蜜炙黃耆 15g（先煎）")
        self.assertEqual(res.parsed.extracted_method, "蜜炙")
        self.assertEqual(res.parsed.herb_stem, "黄芪")
        self.assertIsNotNone(res.parsed.dosage)
        assert res.parsed.dosage is not None
        self.assertAlmostEqual(res.parsed.dosage.grams or 0.0, 15.0)
        self.assertTrue(res.parsed.dosage.within_pharmacopoeia_range)
        self.assertIn("先煎", res.parsed.decocting_notes)
        self.assertEqual(res.candidates[0].canonical_herb, "黄芪")
        self.assertEqual(res.candidates[0].processing_method, "蜜炙")

    def test_illegal_processing_transition_masked_for_leaf_herb_trap49(self) -> None:
        # TRAP-49: 叶类饮片薄荷施加矿物煅制工艺被硬掩码阻断，并受控纠偏至合法默认工艺
        res = self.parser.parse_and_expand("煅薄荷 6g")
        self.assertTrue(any("MASK_ILLEGAL_PART:薄荷" in m for m in res.masked_transitions))
        self.assertGreaterEqual(len(res.candidates), 1)
        self.assertEqual(res.candidates[0].canonical_herb, "薄荷")
        self.assertEqual(res.candidates[0].processing_method, "生")
        self.assertTrue(res.candidates[0].method_corrected)

    def test_repeated_prefix_and_edit_cycle_blocking_trap49(self) -> None:
        # TRAP-49: 重复炮制前缀“炒炒白朮”与双向形近字编辑环阻断，传统单位“3钱”精确折算
        res = self.parser.parse_and_expand("炒炒白朮 3钱")
        self.assertTrue(res.parsed.repeated_prefix_collapsed)
        self.assertGreaterEqual(res.cycles_blocked, 1)
        self.assertEqual(res.parsed.extracted_method, "炒")
        self.assertEqual(res.candidates[0].canonical_herb, "白术")
        assert res.parsed.dosage is not None
        self.assertAlmostEqual(res.parsed.dosage.grams or 0.0, 9.375, places=3)

    def test_confusable_typo_corrected_via_controlled_beam_search_trap49(self) -> None:
        # TRAP-49: 形近错字“黄奇”“白木”通过受控束搜索纠错并应用 Wu 长度归一化
        res = self.parser.parse_and_expand("蜜炙黄奇 18g")
        self.assertGreaterEqual(len(res.candidates), 1)
        self.assertEqual(res.candidates[0].canonical_herb, "黄芪")
        self.assertEqual(res.candidates[0].processing_method, "蜜炙")
        self.assertEqual(res.candidates[0].edit_distance, 1)
        self.assertGreater(res.candidates[0].length_penalty, 0.9)

    def test_length_penalty_monotonic_and_positive(self) -> None:
        lp2 = self.parser.compute_length_penalty(2)
        lp4 = self.parser.compute_length_penalty(4)
        lp6 = self.parser.compute_length_penalty(6)
        self.assertGreater(lp2, 0.0)
        self.assertLess(lp2, lp4)
        self.assertLess(lp4, lp6)

    def test_overdose_flagged_against_pharmacopoeia_bounds(self) -> None:
        res = self.parser.parse_and_expand("苏薄荷 25g")
        assert res.parsed.dosage is not None
        self.assertFalse(res.parsed.dosage.within_pharmacopoeia_range)
        self.assertIn("超出", res.parsed.dosage.range_note)


if __name__ == "__main__":
    unittest.main()
