"""M6 fallback_router 单元测试：数值稳定打分、空集退化与换版缓存失效（TRAP-31、TRAP-43、TRAP-54）。"""

from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path

from herb_term_search.conflict_resolver.service import ConflictResolverService
from herb_term_search.core.pharmacopoeia_store import PharmacopoeiaStore
from herb_term_search.dosage_parser.service import DosageParserService
from herb_term_search.fallback_router.service import FallbackRouterService
from herb_term_search.materia_dict.contracts import BannedAliasNotice
from herb_term_search.materia_dict.service import MateriaDictService
from herb_term_search.release_window.service import ReleaseWindowService
from herb_term_search.script_cleaner.service import ScriptCleanerService

SAMPLE_DIR = Path(__file__).resolve().parents[1] / "sample_data"


class TestFallbackRouter(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = PharmacopoeiaStore(Path(self.tmp.name) / "router.sqlite3")
        self.cleaner = ScriptCleanerService()
        self.materia = MateriaDictService(store=self.store, cleaner=self.cleaner)
        self.materia.load_catalog_file(SAMPLE_DIR / "pharmacopoeia_catalog.json")
        self.window = ReleaseWindowService(store=self.store)
        self.window.load_schedule_file(SAMPLE_DIR / "revision_rollout_schedule.json")
        self.parser = DosageParserService(cleaner=self.cleaner, materia_dict=self.materia)
        self.resolver = ConflictResolverService(
            store=self.store,
            materia_dict=self.materia,
            release_window=self.window,
        )
        self.resolver.load_rules_file(SAMPLE_DIR / "conflict_rules_pack.json")
        self.window.activate_revision("CP-2020-R1")
        self.router = FallbackRouterService(
            store=self.store,
            dosage_parser=self.parser,
            conflict_resolver=self.resolver,
            release_window=self.window,
            materia_dict=self.materia,
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_extreme_logits_softmax_and_logsumexp_numerically_stable_trap31(self) -> None:
        # TRAP-31: 极端正负 Logits（±1e6、-1e5）下 Softmax 与 LogSumExp 无 NaN/Inf 且概率和为 1
        high_logits = [1e6, 1e6 - 1.0, -1e6]
        probs_high = self.router.compute_stable_softmax(high_logits)
        self.assertTrue(all(math.isfinite(p) for p in probs_high))
        self.assertAlmostEqual(sum(probs_high), 1.0, places=9)
        self.assertGreater(probs_high[0], 0.72)
        self.assertLess(probs_high[2], 1e-12)

        low_logits = [-1e5, -1e5 - 2.0, -1e5 - 5.0]
        probs_low = self.router.compute_stable_softmax(low_logits)
        self.assertTrue(all(math.isfinite(p) for p in probs_low))
        self.assertAlmostEqual(sum(probs_low), 1.0, places=9)

        lse = self.router.compute_stable_logsumexp(high_logits)
        self.assertTrue(math.isfinite(lse))
        self.assertAlmostEqual(lse, 1e6 + math.log(1.0 + math.exp(-1.0)), places=5)

        with self.assertRaises(ValueError):
            self.router.compute_stable_softmax([float("nan"), 1.0])

    def test_zero_candidate_and_empty_positive_safe_degradation_trap43(self) -> None:
        # TRAP-43: 无命中虚构处方与空正样本评测均不触发 0/0 崩溃，并返回显式状态码
        unknown_decision = self.router.route_query("火星七星草 10g")
        self.assertEqual(unknown_decision.route_status, "ROUTE_DEGRADED_NO_MATCH")
        self.assertIsNone(unknown_decision.selected_canonical)
        self.assertEqual(unknown_decision.confidence, 0.0)

        empty_decision = self.router.route_query("  （先煎）？！ ")
        self.assertEqual(empty_decision.route_status, "ROUTE_DEGRADED_EMPTY_QUERY")

        m_both = self.router.evaluate_predictions([], [])
        self.assertEqual(m_both.status, "EMPTY_BOTH")
        self.assertEqual(m_both.f1, 0.0)

        m_no_pos = self.router.evaluate_predictions(["黄芪"], [])
        self.assertEqual(m_no_pos.status, "NO_POSITIVES")
        self.assertEqual(m_no_pos.recall, 0.0)

        m_empty_pred = self.router.evaluate_predictions([], ["黄芪"])
        self.assertEqual(m_empty_pred.status, "EMPTY_PREDICTIONS")
        self.assertEqual(m_empty_pred.precision, 0.0)

    def test_revision_switch_invalidates_stale_rewrite_cache_trap54(self) -> None:
        # TRAP-54: CP-2020-R1 命中缓存后，切换至 CP-2025-R2 自动失效旧缓存并重算拦截
        first = self.router.route_query("木通 6g")
        self.assertEqual(first.cache_status, "CACHE_MISS")
        self.assertEqual(first.route_status, "ROUTE_OK")
        self.assertEqual(first.selected_canonical, "川木通")

        second = self.router.route_query("木通 6g")
        self.assertEqual(second.cache_status, "CACHE_HIT")
        self.assertEqual(second.selected_canonical, "川木通")

        switch_rep = self.window.activate_revision("CP-2025-R2")
        self.assertGreaterEqual(switch_rep.invalidated_cache_rows, 1)

        third = self.router.route_query("木通 6g")
        self.assertEqual(third.cache_status, "INVALIDATED_RECOMPUTED")
        self.assertEqual(third.route_status, "ROUTE_BLOCKED_BANNED_ALIAS")
        self.assertTrue(third.intercepted)

    def test_banned_alias_notice_update_invalidates_cache_without_revision_change_trap54(self) -> None:
        # TRAP-54: 同版本下新增禁用别名通告亦通过 SQLite 指纹传播自动失效旧缓存
        d1 = self.router.route_query("双花 12g")
        self.assertEqual(d1.route_status, "ROUTE_OK")
        self.assertEqual(d1.selected_canonical, "金银花")

        d2 = self.router.route_query("双花 12g")
        self.assertEqual(d2.cache_status, "CACHE_HIT")

        _, _, invalidated = self.materia.upsert_banned_alias(
            BannedAliasNotice(
                alias="双花",
                reason="临时院内管控：须写明药典正名金银花或山银花",
                risk_level="HIGH",
                notice_id="HOSP-TEMP-99",
                suggested_canonical="金银花",
                introduced_in_revision="CP-2020-R1",
            )
        )
        self.assertGreaterEqual(invalidated, 1)

        d3 = self.router.route_query("双花 12g")
        self.assertEqual(d3.cache_status, "INVALIDATED_RECOMPUTED")
        self.assertTrue(d3.intercepted)
        self.assertEqual(d3.blocked_notice_id, "HOSP-TEMP-99")

    def test_valid_predictions_metrics_calculation(self) -> None:
        metrics = self.router.evaluate_predictions(["白术", "黄芪"], ["黄芪"])
        self.assertEqual(metrics.status, "OK")
        self.assertAlmostEqual(metrics.precision, 0.5)
        self.assertAlmostEqual(metrics.recall, 1.0)
        self.assertAlmostEqual(metrics.mrr, 0.5)

    def test_cache_stats_tracks_valid_and_invalidated_counts(self) -> None:
        self.router.route_query("蜜炙北芪 15g")
        stats_before = self.router.cache_stats()
        self.assertEqual(stats_before["VALID"], 1)
        self.window.activate_revision("CP-2025-R2")
        stats_after = self.router.cache_stats()
        self.assertEqual(stats_after["INVALIDATED"], 1)


if __name__ == "__main__":
    unittest.main()
