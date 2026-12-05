"""M5 conflict_resolver 单元测试：多规则显式优先级裁决与顺序无关归因（TRAP-19）。"""

from __future__ import annotations

import random
import tempfile
import unittest
from pathlib import Path

from herb_term_search.conflict_resolver.contracts import DispenseConflictRule
from herb_term_search.conflict_resolver.service import ConflictResolverService
from herb_term_search.core.pharmacopoeia_store import PharmacopoeiaStore
from herb_term_search.dosage_parser.contracts import ParsedPrescriptionTerm
from herb_term_search.materia_dict.service import MateriaDictService
from herb_term_search.release_window.service import ReleaseWindowService
from herb_term_search.script_cleaner.service import ScriptCleanerService

SAMPLE_DIR = Path(__file__).resolve().parents[1] / "sample_data"


class TestConflictResolver(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = PharmacopoeiaStore(Path(self.tmp.name) / "conflict.sqlite3")
        self.cleaner = ScriptCleanerService()
        self.materia = MateriaDictService(store=self.store, cleaner=self.cleaner)
        self.materia.load_catalog_file(SAMPLE_DIR / "pharmacopoeia_catalog.json")
        self.window = ReleaseWindowService(store=self.store)
        self.window.load_schedule_file(SAMPLE_DIR / "revision_rollout_schedule.json")
        self.resolver = ConflictResolverService(
            store=self.store,
            materia_dict=self.materia,
            release_window=self.window,
        )
        self.resolver.load_rules_file(SAMPLE_DIR / "conflict_rules_pack.json")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_rule_order_invariance_across_shuffled_permutations_trap19(self) -> None:
        # TRAP-19: 多条俗名映射与禁忌规则同时命中同一饮片时，打乱规则顺序裁决结果与归因链完全一致
        rules = [
            DispenseConflictRule("R-LOW", "REGIONAL_ALIAS_MAP", 90, "关木通", "", "REWRITE", "川木通", "生", "ALL", "地方俗名"),
            DispenseConflictRule("R-REV", "REVISION_OVERRIDE_MAP", 95, "关木通", "", "REWRITE", "木通", "生", "CP-2025-R2", "版本覆写"),
            DispenseConflictRule("R-BAN", "BANNED_ALIAS_BLOCK", 50, "关木通", "", "BLOCK", "", "", "ALL", "马兜铃酸禁用"),
            DispenseConflictRule("R-DEF", "DEFAULT_FALLBACK", 999, "关木通", "", "REWRITE", "通草", "生", "ALL", "默认兜底"),
        ]
        baseline = self.resolver.arbitrate_custom_rules(
            rules=rules,
            query_terms={"关木通"},
            extracted_method="",
            active_revision_id="CP-2025-R2",
        )
        self.assertEqual(baseline.decision_action, "BLOCK")
        self.assertIsNotNone(baseline.winning_rule)
        assert baseline.winning_rule is not None
        self.assertEqual(baseline.winning_rule.rule_id, "R-BAN")
        self.assertEqual(len(baseline.attributions), 3)

        rng = random.Random(191919)
        for _ in range(15):
            shuffled = list(rules)
            rng.shuffle(shuffled)
            res = self.resolver.arbitrate_custom_rules(
                rules=shuffled,
                query_terms={"关木通"},
                extracted_method="",
                active_revision_id="CP-2025-R2",
            )
            self.assertEqual(res, baseline)

    def test_specificity_breaks_tie_between_method_specific_and_generic_rules_trap19(self) -> None:
        # TRAP-19: 同优先级下，带明确炮制工艺的规则特异度高于无工艺规则
        parsed = ParsedPrescriptionTerm(
            raw_query="蜜炙北芪 15g",
            core_text="蜜炙北芪 15g",
            extracted_method="蜜炙",
            raw_method_tokens=("蜜炙",),
            herb_stem="北芪",
            dosage=None,
        )
        res = self.resolver.resolve_for_parsed(parsed, active_revision_id="CP-2020-R1")
        self.assertEqual(res.decision_action, "REWRITE")
        self.assertEqual(res.target_canonical, "黄芪")
        self.assertEqual(res.target_method, "蜜炙")
        self.assertGreaterEqual(len(res.attributions), 1)

    def test_revision_scoped_ban_overrides_legacy_regional_mapping_after_switch(self) -> None:
        parsed = ParsedPrescriptionTerm(
            raw_query="木通 6g",
            core_text="木通 6g",
            extracted_method="",
            raw_method_tokens=(),
            herb_stem="木通",
            dosage=None,
        )
        r1 = self.resolver.resolve_for_parsed(parsed, active_revision_id="CP-2020-R1")
        self.assertEqual(r1.decision_action, "REWRITE")
        self.assertEqual(r1.target_canonical, "川木通")

        r2 = self.resolver.resolve_for_parsed(parsed, active_revision_id="CP-2025-R2")
        self.assertEqual(r2.decision_action, "BLOCK")
        self.assertTrue(any(a.overridden_rule_id == "RULE-REG-009" for a in r2.attributions))

    def test_toxic_raw_processing_required_under_r1_and_blocked_under_r2(self) -> None:
        parsed = ParsedPrescriptionTerm(
            raw_query="生附子 9g",
            core_text="生附子 9g",
            extracted_method="生",
            raw_method_tokens=("生",),
            herb_stem="附子",
            dosage=None,
        )
        r1 = self.resolver.resolve_for_parsed(parsed, candidate_canonicals=["附子"], active_revision_id="CP-2020-R1")
        self.assertEqual(r1.decision_action, "REQUIRE_PROCESSING")
        self.assertEqual(r1.target_method, "制")

        r2 = self.resolver.resolve_for_parsed(parsed, candidate_canonicals=["附子"], active_revision_id="CP-2025-R2")
        self.assertEqual(r2.decision_action, "BLOCK")

    def test_unmatched_term_returns_pass_through(self) -> None:
        parsed = ParsedPrescriptionTerm(
            raw_query="火星草 5g",
            core_text="火星草 5g",
            extracted_method="",
            raw_method_tokens=(),
            herb_stem="火星草",
            dosage=None,
        )
        res = self.resolver.resolve_for_parsed(parsed, active_revision_id="CP-2020-R1")
        self.assertEqual(res.decision_action, "PASS_THROUGH")
        self.assertEqual(res.matched_rule_count, 0)

    def test_upsert_rule_bumps_store_generation(self) -> None:
        before = self.store.get_state_snapshot()
        gen, fp, _ = self.resolver.upsert_rule(
            DispenseConflictRule(
                rule_id="RULE-CUSTOM-01",
                tier="REVISION_OVERRIDE_MAP",
                priority=88,
                match_term="双花",
                match_method="",
                action="REWRITE",
                target_canonical="金银花",
                target_method="生",
                revision_scope="ALL",
                reason="自定义规则验证",
            )
        )
        self.assertGreater(gen, before.generation_seq)
        self.assertNotEqual(fp, before.state_fingerprint)


if __name__ == "__main__":
    unittest.main()
