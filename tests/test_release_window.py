"""M3 release_window 单元测试：半开生效时间窗裁决与重叠冲突检测（TRAP-25）。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from herb_term_search.core.pharmacopoeia_store import PharmacopoeiaStore
from herb_term_search.release_window.contracts import RevisionWindow
from herb_term_search.release_window.service import ReleaseWindowService

SAMPLE_SCHEDULE = Path(__file__).resolve().parents[1] / "sample_data" / "revision_rollout_schedule.json"


class TestReleaseWindow(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = PharmacopoeiaStore(Path(self.tmp.name) / "window.sqlite3")
        self.service = ReleaseWindowService(store=self.store)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_half_open_boundary_exact_switch_zero_gap_zero_overlap_trap25(self) -> None:
        # TRAP-25: 相邻半开时间窗 [T0, T) 与 [T, T2) 在边界 T 无重叠、无空洞且精确切换到新版本
        self.service.load_schedule_file(SAMPLE_SCHEDULE)

        active_conflicts = self.service.check_overlaps(include_drafts=False)
        self.assertEqual(active_conflicts, [])

        pre_res = self.service.resolve_for_timestamp("2025-06-30T23:59:59Z")
        self.assertEqual(pre_res.status, "RESOLVED")
        self.assertEqual(pre_res.resolved_revision_id, "CP-2020-R1")

        boundary_res = self.service.resolve_for_timestamp("2025-07-01T00:00:00Z")
        self.assertEqual(boundary_res.status, "RESOLVED")
        self.assertEqual(boundary_res.resolved_revision_id, "CP-2025-R2")

    def test_overlap_conflict_detected_and_marked_trap25(self) -> None:
        # TRAP-25: 含时间重叠的草案版本被明确检出 OVERLAP_CONFLICT 并标记冲突
        self.service.load_schedule_file(SAMPLE_SCHEDULE)

        all_conflicts = self.service.check_overlaps(include_drafts=True)
        self.assertGreaterEqual(len(all_conflicts), 2)
        conflict_pairs = {(c.revision_a, c.revision_b) for c in all_conflicts}
        self.assertIn(("CP-2025-HOTFIX-CONFLICT", "CP-2025-R2"), conflict_pairs)

        res = self.service.resolve_for_timestamp("2025-07-10T00:00:00Z", include_drafts=True)
        self.assertEqual(res.status, "OVERLAP_CONFLICT")
        self.assertEqual(len(res.matched_revisions), 2)

    def test_invalid_reversed_window_raises_value_error(self) -> None:
        bad = RevisionWindow(
            revision_id="CP-BAD",
            title="反向时间窗",
            effective_from="2026-01-01T00:00:00Z",
            effective_to="2026-01-01T00:00:00Z",
            status="SCHEDULED",
        )
        with self.assertRaises(ValueError):
            self.service.register_revision(bad)

    def test_activate_revision_propagates_generation_and_invalidates_cache(self) -> None:
        self.service.load_schedule_file(SAMPLE_SCHEDULE)
        snap1 = self.store.get_state_snapshot()
        self.store.put_cache_entry("qhash1", snap1.active_revision_id, snap1.state_fingerprint, {"ok": True})

        report = self.service.activate_revision("CP-2025-R2")
        self.assertEqual(report.active_revision_id, "CP-2025-R2")
        self.assertGreater(report.generation_seq, snap1.generation_seq)
        self.assertEqual(report.invalidated_cache_rows, 1)
        self.assertEqual(self.service.get_active_revision_id(), "CP-2025-R2")

    def test_draft_revision_blocked_from_default_activation(self) -> None:
        self.service.load_schedule_file(SAMPLE_SCHEDULE)
        with self.assertRaises(ValueError):
            self.service.activate_revision("CP-2025-HOTFIX-CONFLICT")

    def test_timestamp_before_all_windows_returns_no_effective_revision(self) -> None:
        self.service.load_schedule_file(SAMPLE_SCHEDULE)
        res = self.service.resolve_for_timestamp("2019-01-01T00:00:00Z")
        self.assertEqual(res.status, "NO_EFFECTIVE_REVISION")
        self.assertIsNone(res.resolved_revision_id)


if __name__ == "__main__":
    unittest.main()
