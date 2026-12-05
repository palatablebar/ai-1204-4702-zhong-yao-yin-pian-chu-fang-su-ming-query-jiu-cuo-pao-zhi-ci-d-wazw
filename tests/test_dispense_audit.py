"""M7 dispense_audit 单元测试：处方改写审计留痕、禁用别名拦截单与换版影响对账。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from herb_term_search.conflict_resolver.service import ConflictResolverService
from herb_term_search.core.pharmacopoeia_store import PharmacopoeiaStore
from herb_term_search.dispense_audit.service import DispenseAuditService
from herb_term_search.dosage_parser.service import DosageParserService
from herb_term_search.fallback_router.service import FallbackRouterService
from herb_term_search.materia_dict.service import MateriaDictService
from herb_term_search.release_window.service import ReleaseWindowService
from herb_term_search.script_cleaner.service import ScriptCleanerService

SAMPLE_DIR = Path(__file__).resolve().parents[1] / "sample_data"


class TestDispenseAudit(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = PharmacopoeiaStore(Path(self.tmp.name) / "audit.sqlite3")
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
        self.audit = DispenseAuditService(
            store=self.store,
            router=self.router,
            release_window=self.window,
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_execute_and_audit_persists_normal_ticket(self) -> None:
        decision, ticket = self.audit.execute_and_audit("蜜炙黃耆 15g（先煎）")
        self.assertEqual(decision.route_status, "ROUTE_OK")
        self.assertFalse(ticket.intercepted)
        self.assertIsNone(ticket.intercept_order)
        self.assertEqual(ticket.canonical_herb, "黄芪")
        self.assertEqual(ticket.processing_method, "蜜炙")
        self.assertEqual(ticket.orig_slice, "黃耆")

        fetched = self.audit.list_audit_tickets(limit=10)
        self.assertEqual(len(fetched), 1)
        self.assertEqual(fetched[0].ticket_id, ticket.ticket_id)

    def test_banned_alias_generates_structured_interception_order_with_raw_slice(self) -> None:
        raw = "　廣防己　９克（包煎）"
        decision, ticket = self.audit.execute_and_audit(raw)
        self.assertTrue(decision.intercepted)
        self.assertTrue(ticket.intercepted)
        self.assertIsNotNone(ticket.intercept_order)
        assert ticket.intercept_order is not None
        self.assertEqual(ticket.intercept_order.offending_raw_slice, "廣防己")
        s_idx, e_idx = ticket.intercept_order.offending_orig_span
        self.assertEqual(raw[s_idx:e_idx], "廣防己")
        self.assertEqual(ticket.intercept_order.suggested_alternative, "防己")
        self.assertEqual(ticket.intercept_order.dispense_action, "REJECT_AND_RETURN_TO_PRESCRIBER")

    def test_revision_impact_reconciliation_captures_newly_intercepted_queries(self) -> None:
        schedule = json.loads((SAMPLE_DIR / "revision_rollout_schedule.json").read_text(encoding="utf-8"))
        probes = schedule["reconciliation_probe_queries"]
        report = self.audit.reconcile_revisions("CP-2020-R1", "CP-2025-R2", probes)

        self.assertEqual(report.total_probed, len(probes))
        self.assertGreaterEqual(report.newly_intercepted_count, 3)
        impact_by_q = {d.raw_query: d.impact_kind for d in report.deltas}
        self.assertEqual(impact_by_q["木通 6g"], "NEWLY_INTERCEPTED")
        self.assertEqual(impact_by_q["生附子 9g（先煎）"], "NEWLY_INTERCEPTED")
        self.assertEqual(impact_by_q["洋金花 3g"], "NEWLY_INTERCEPTED")
        self.assertEqual(impact_by_q["蜜炙黃耆 15g"], "UNCHANGED")

    def test_filter_intercepted_only_and_revision_id(self) -> None:
        self.audit.execute_and_audit("蜜炙黃耆 15g")
        self.audit.execute_and_audit("关木通 6g")
        self.window.activate_revision("CP-2025-R2")
        self.audit.execute_and_audit("木通 6g")

        all_intercepted = self.audit.list_audit_tickets(intercepted_only=True)
        self.assertEqual(len(all_intercepted), 2)

        r2_only = self.audit.list_audit_tickets(revision_id="CP-2025-R2")
        self.assertEqual(len(r2_only), 1)
        self.assertEqual(r2_only[0].raw_query, "木通 6g")

    def test_summary_stats_aggregates_per_revision_counts(self) -> None:
        self.audit.execute_and_audit("双花 12g")
        self.audit.execute_and_audit("关木通 6g")
        self.window.activate_revision("CP-2025-R2")
        self.audit.execute_and_audit("木通 6g")

        summary = self.audit.summary_stats()
        self.assertEqual(summary["active_revision_id"], "CP-2025-R2")
        self.assertEqual(summary["total_audits"], 3)
        self.assertEqual(summary["intercepted_audits"], 2)
        self.assertEqual(len(summary["by_revision"]), 2)

    def test_reconciliation_does_not_mutate_active_revision_or_pollute_cache(self) -> None:
        before_rev = self.window.get_active_revision_id()
        before_cache = self.router.cache_stats()
        self.audit.reconcile_revisions("CP-2020-R1", "CP-2025-R2", ["木通 6g", "双花 12g"])
        self.assertEqual(self.window.get_active_revision_id(), before_rev)
        self.assertEqual(self.router.cache_stats(), before_cache)


if __name__ == "__main__":
    unittest.main()
