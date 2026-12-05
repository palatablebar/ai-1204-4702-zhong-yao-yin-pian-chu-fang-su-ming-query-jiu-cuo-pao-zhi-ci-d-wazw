"""需求验收测试：换版入口语义、语义版号、历史审方回放归因、单据状态驱动改判、
重叠/归因护栏换版、审方存证与下游版本跟随，以及 HTTP/CLI 表面与旧库迁移。

这些测试对应任务陈述中的五条裁决：
1. 换版入口只改激活版本，窗口重叠也能切；
2. 版号按语义比较（R10 不早于 R2），历史审方必须参与回放；
3. 旧单改判由单据状态裁决（已进调剂/有拦截单保留原判，不一刀切）；
4. 候选与现行窗口重叠或回放无法归因时切换失败，保留上一版并返回阻断原因；
5. 规则更新后旧结论重判，改判与归因进审方存证，下游召回排序跟实际生效版本走。
"""

from __future__ import annotations

import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from herb_term_search.cli import build_runtime, main as cli_main
from herb_term_search.core.pharmacopoeia_store import PharmacopoeiaStore
from herb_term_search.core.revision_version import (
    compare_revision_ids,
    introduced_revision_applies,
    sort_revision_ids,
)
from herb_term_search.dispense_audit.contracts import (
    BLOCK_ATTRIBUTION,
    BLOCK_OVERLAP,
    DOC_STATUS_AUDITED,
    DOC_STATUS_DISPENSED,
    DOC_STATUS_IN_DISPENSING,
    DOC_STATUS_MANUAL_REVIEW,
    EVIDENCE_GATE_BLOCKED,
    EVIDENCE_GATE_PASSED,
    EVIDENCE_REJUDGEMENT,
    EVIDENCE_REPLAY_ATTRIBUTION,
    POLICY_KEEP_ORIGINAL,
    POLICY_REJUDGE_ADVISORY,
    POLICY_REJUDGE_APPLY,
    REJUDGE_STATE_APPLIED,
    REJUDGE_STATE_ADVISORY,
    REJUDGE_STATE_KEPT,
    DispenseAuditTicket,
)
from herb_term_search.materia_dict.contracts import BannedAliasNotice
from herb_term_search.release_window.contracts import RevisionWindow
from herb_term_search.release_window.service import ReleaseWindowService
from herb_term_search.server import dispatch_request
from herb_term_search.revision_replay import RevisionReplayService
from herb_term_search.revision_replay.service import RevisionReplayService as FacadeService

SAMPLE_DIR = Path(__file__).resolve().parents[1] / "sample_data"


def _insert_ghost_ticket(store: PharmacopoeiaStore) -> str:
    """直接插入一张归因不到任何已注册版本的历史审方单（时间戳早于所有窗口）。"""
    ghost = DispenseAuditTicket(
        ticket_id="AUD-GHOST-UNATTRIBUTABLE",
        created_at="2019-01-01T00:00:00Z",
        raw_query="幽灵草 1g",
        cleaned_query="幽灵草",
        orig_span=(0, 3),
        orig_slice="幽灵草",
        canonical_herb=None,
        processing_method=None,
        dosage_grams=1.0,
        route_status="ROUTE_DEGRADED_NO_MATCH",
        intercepted=False,
        revision_id="CP-GHOST-R9",
        state_fingerprint="ghost-fp",
        conflict_count=0,
        cache_status="CACHE_MISS",
    )
    with store.transaction() as conn:
        conn.execute(
            """
            INSERT INTO dispense_audits(
                ticket_id, created_at, raw_query, cleaned_query, orig_span_json,
                route_status, intercepted_flag, revision_id, state_fingerprint,
                conflict_count, cache_status, document_status, rejudge_state, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, 0, 'CACHE_MISS', 'AUDITED', 'ORIGINAL', ?)
            """,
            (
                ghost.ticket_id,
                ghost.created_at,
                ghost.raw_query,
                ghost.cleaned_query,
                "[]",
                ghost.route_status,
                ghost.revision_id,
                ghost.state_fingerprint,
                json.dumps(ghost.to_dict(), ensure_ascii=False),
            ),
        )
    return ghost.ticket_id


class TestSemanticRevisionVersioning(unittest.TestCase):
    def test_r10_is_not_earlier_than_r2_under_semantic_compare(self) -> None:
        # 文本字典序会得到 CP-2025-R10 < CP-2025-R2；语义比较必须反过来。
        self.assertGreater(compare_revision_ids("CP-2025-R10", "CP-2025-R2"), 0)
        self.assertLess(compare_revision_ids("CP-2025-R2", "CP-2025-R10"), 0)
        self.assertEqual(compare_revision_ids("CP-2025-R2", "CP-2025-R2"), 0)

        ordered = sort_revision_ids(["CP-2025-R2", "CP-2020-R1", "CP-2025-R10"])
        self.assertEqual(ordered, ["CP-2020-R1", "CP-2025-R2", "CP-2025-R10"])

        # 继承生效：R10 才引入的禁令在 R2 下不生效；R2 引入的禁令在 R10 下持续有效。
        self.assertFalse(introduced_revision_applies("CP-2025-R10", "CP-2025-R2"))
        self.assertTrue(introduced_revision_applies("CP-2025-R2", "CP-2025-R10"))
        self.assertTrue(introduced_revision_applies("ALL", "CP-2025-R2"))
        self.assertTrue(introduced_revision_applies("CP-2020-R1", "CP-2025-R10"))

    def test_scheduler_overlap_tiebreak_selects_r10_not_text_max_r2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = PharmacopoeiaStore(Path(tmp) / "ver.sqlite3")
            service = ReleaseWindowService(store=store)
            service.register_revision(
                RevisionWindow(
                    revision_id="CP-2025-R2",
                    title="R2",
                    effective_from="2025-07-01T00:00:00Z",
                    effective_to="2028-01-01T00:00:00Z",
                    status="SCHEDULED",
                )
            )
            service.register_revision(
                RevisionWindow(
                    revision_id="CP-2025-R10",
                    title="R10",
                    effective_from="2025-07-01T00:00:00Z",
                    effective_to="2027-01-01T00:00:00Z",
                    status="SCHEDULED",
                )
            )
            res = service.resolve_for_timestamp("2025-09-01T00:00:00Z", include_drafts=True)
            self.assertEqual(res.status, "OVERLAP_CONFLICT")
            self.assertEqual(set(res.matched_revisions), {"CP-2025-R2", "CP-2025-R10"})
            # 文本比较会错误选中 R2（"R2" > "R10"），语义排序必须选中 R10。
            self.assertEqual(res.resolved_revision_id, "CP-2025-R10")

    def test_banned_alias_r10_scoping_through_dictionary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = PharmacopoeiaStore(Path(tmp) / "dictver.sqlite3")
            from herb_term_search.materia_dict.service import MateriaDictService
            from herb_term_search.script_cleaner.service import ScriptCleanerService

            materia = MateriaDictService(store=store, cleaner=ScriptCleanerService())
            materia.upsert_banned_alias(
                BannedAliasNotice(
                    alias="R10新禁草",
                    reason="R10 新增混淆别名",
                    risk_level="CRITICAL",
                    notice_id="CP2025-R10-NOTICE-1",
                    suggested_canonical="",
                    introduced_in_revision="CP-2025-R10",
                )
            )
            self.assertIsNone(materia.lookup("R10新禁草", active_revision="CP-2025-R2").banned_notice)
            notice = materia.lookup("R10新禁草", active_revision="CP-2025-R10").banned_notice
            self.assertIsNotNone(notice)
            self.assertEqual(notice.notice_id, "CP2025-R10-NOTICE-1")


class TestSwitchEntryOnlyChangesActivePointer(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.runtime = build_runtime(
            db_path=Path(self.tmp.name) / "switch.sqlite3",
            sample_dir=SAMPLE_DIR,
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_plain_activate_allows_overlapping_draft_and_keeps_windows(self) -> None:
        before = {
            w.revision_id: (w.effective_from, w.effective_to, w.status)
            for w in self.runtime.release_window.list_revisions()
        }
        self.assertIn("CP-2025-HOTFIX-CONFLICT", before)

        code, body = dispatch_request(
            self.runtime,
            "POST",
            "/api/revisions/activate",
            json.dumps(
                {"revision_id": "CP-2025-HOTFIX-CONFLICT", "allow_draft": True}
            ).encode("utf-8"),
        )
        self.assertEqual(code, 200, body)
        activation = body["activation"]
        self.assertEqual(activation["active_revision_id"], "CP-2025-HOTFIX-CONFLICT")
        self.assertEqual(activation["previous_revision_id"], "CP-2020-R1")
        # 重叠被如实上报，但不阻断“只改激活版本”的入口。
        self.assertTrue(activation["overlap_conflicts"])
        self.assertEqual(
            self.runtime.release_window.get_active_revision_id(), "CP-2025-HOTFIX-CONFLICT"
        )

        # 时间窗日程数据原样保留：换版入口不改写任何窗口边界。
        after = {
            w.revision_id: (w.effective_from, w.effective_to, w.status)
            for w in self.runtime.release_window.list_revisions()
        }
        for rev_id, window in before.items():
            self.assertEqual(after[rev_id][0], window[0], f"effective_from changed for {rev_id}")
            self.assertEqual(after[rev_id][1], window[1], f"effective_to changed for {rev_id}")
        self.assertEqual(set(after), set(before))

    def test_adjacent_boundary_activate_r2_succeeds(self) -> None:
        report = self.runtime.release_window.activate_revision("CP-2025-R2")
        self.assertEqual(report.active_revision_id, "CP-2025-R2")
        self.assertEqual(report.previous_revision_id, "CP-2020-R1")
        # 相邻半开窗在 2025-07-01T00:00:00Z 精确相接，不算重叠。
        self.assertEqual(
            self.runtime.release_window.find_window_overlap("CP-2020-R1", "CP-2025-R2"),
            None,
        )


class TestHistoricalReplayAttribution(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.runtime = build_runtime(
            db_path=Path(self.tmp.name) / "replay.sqlite3",
            sample_dir=SAMPLE_DIR,
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_stored_historical_tickets_participate_in_replay_with_attribution_evidence(self) -> None:
        self.runtime.audit.execute_and_audit("蜜炙黃耆 15g（先煎）")
        self.runtime.audit.execute_and_audit("关木通 6g")
        self.runtime.audit.execute_and_audit("木通 6g")

        report = self.runtime.replay.replay_history()
        self.assertEqual(report.total_tickets, 3)
        self.assertEqual(report.attributed_count, 3)
        self.assertEqual(report.unattributable_count, 0)
        self.assertTrue(all(a.attribution_status.startswith("ATTRIBUTED") for a in report.attributions))
        # 历史单记录的实际生效版本就是 R1，回放结论与原判一致（同一版本可复现）。
        by_query = {a.raw_query: a for a in report.attributions}
        self.assertEqual(by_query["木通 6g"].attributed_revision_id, "CP-2020-R1")
        self.assertTrue(by_query["木通 6g"].verdict_matches_original)
        self.assertEqual(by_query["关木通 6g"].replay_route_status, "ROUTE_BLOCKED_BANNED_ALIAS")

        evidence = self.runtime.audit.list_evidence(evidence_type=EVIDENCE_REPLAY_ATTRIBUTION, limit=50)
        self.assertEqual(len(evidence), 3)
        self.assertTrue(all(e.evidence_id for e in evidence))

    def test_unattributable_replay_blocks_gate_and_keeps_previous_version(self) -> None:
        ghost_id = _insert_ghost_ticket(self.runtime.store)
        self.assertEqual(self.runtime.release_window.get_active_revision_id(), "CP-2020-R1")

        gate = self.runtime.audit.guarded_activate_revision("CP-2025-R2")
        self.assertFalse(gate.accepted)
        self.assertEqual(gate.action, "BLOCKED")
        codes = [r.code for r in gate.blocking_reasons]
        self.assertIn(BLOCK_ATTRIBUTION, codes)
        # 候选 R2 与现行 R1 窗口相邻无重叠，因此唯一阻断原因是回放无法归因。
        self.assertNotIn(BLOCK_OVERLAP, codes)
        self.assertEqual(gate.active_revision_id, "CP-2020-R1")
        self.assertEqual(
            self.runtime.release_window.get_active_revision_id(), "CP-2020-R1"
        )
        self.assertIn(ghost_id, gate.replay.blocking_reasons[0].details["unattributable_ticket_ids"])
        self.assertTrue(
            self.runtime.audit.list_evidence(evidence_type=EVIDENCE_GATE_BLOCKED)
        )

        code, body = dispatch_request(
            self.runtime,
            "POST",
            "/api/revisions/promote",
            json.dumps({"revision_id": "CP-2025-R2"}).encode("utf-8"),
        )
        self.assertEqual(code, 409)
        self.assertFalse(body["ok"])
        self.assertEqual(body["blocking_reasons"][0]["code"], BLOCK_ATTRIBUTION)


class TestGuardedSwitchOverlap(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.runtime = build_runtime(
            db_path=Path(self.tmp.name) / "gate.sqlite3",
            sample_dir=SAMPLE_DIR,
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_candidate_window_overlapping_active_blocks_and_returns_reason(self) -> None:
        # 候选 R10 窗口与现行 R1 窗口在 2025-06-01 ~ 2025-07-01 重叠。
        self.runtime.release_window.register_revision(
            RevisionWindow(
                revision_id="CP-2025-R10",
                title="R10 重叠候选",
                effective_from="2025-06-01T00:00:00Z",
                effective_to="2026-01-01T00:00:00Z",
                status="SCHEDULED",
            )
        )
        gate = self.runtime.replay.switch_with_replay("CP-2025-R10")
        self.assertFalse(gate.accepted)
        self.assertEqual(gate.action, "BLOCKED")
        reason = gate.blocking_reasons[0]
        self.assertEqual(reason.code, BLOCK_OVERLAP)
        self.assertEqual(reason.details["revision_a"], "CP-2020-R1")
        self.assertEqual(reason.details["revision_b"], "CP-2025-R10")
        self.assertIsNotNone(reason.details["overlap_start"])
        # 保留上一版，且没有生成激活报告。
        self.assertEqual(gate.active_revision_id, "CP-2020-R1")
        self.assertIsNone(gate.activation)
        self.assertEqual(
            self.runtime.release_window.get_active_revision_id(), "CP-2020-R1"
        )

    def test_overlap_against_current_r2_also_blocks_hotfix_draft(self) -> None:
        self.runtime.release_window.activate_revision("CP-2025-R2")
        # 种子数据中的 HOTFIX 草案窗口 [2025-06-15, 2025-08-01) 与现行 R2 重叠。
        gate = self.runtime.audit.guarded_activate_revision("CP-2025-HOTFIX-CONFLICT")
        self.assertFalse(gate.accepted)
        self.assertEqual([r.code for r in gate.blocking_reasons], [BLOCK_OVERLAP])
        self.assertEqual(gate.active_revision_id, "CP-2025-R2")

    def test_clean_history_adjacent_candidate_promotes_and_downstream_follows_effective_rev(self) -> None:
        self.runtime.audit.execute_and_audit("蜜炙黃耆 15g")  # R1 正常单，可归因

        gate = self.runtime.audit.guarded_activate_revision("CP-2025-R2")
        self.assertTrue(gate.accepted, gate.blocking_reasons)
        self.assertEqual(gate.action, "ACTIVATED")
        self.assertEqual(gate.previous_revision_id, "CP-2020-R1")
        self.assertEqual(gate.active_revision_id, "CP-2025-R2")
        self.assertEqual(gate.replay.attributed_count, 1)
        self.assertTrue(
            self.runtime.audit.list_evidence(evidence_type=EVIDENCE_GATE_PASSED)
        )

        # 下游召回/排序/拦截必须跟随实际生效版本 R2：R1 下放行的“木通”在 R2 被拦截。
        code, body = dispatch_request(
            self.runtime, "POST", "/api/query", json.dumps({"query": "木通 6g"}).encode()
        )
        self.assertEqual(code, 200)
        self.assertEqual(body["decision"]["revision_id"], "CP-2025-R2")
        self.assertEqual(body["decision"]["route_status"], "ROUTE_BLOCKED_BANNED_ALIAS")
        self.assertTrue(body["decision"]["intercepted"])
        self.assertEqual(body["ticket"]["intercept_order"]["notice_id"], "CP2025-NOTICE-018")

        code, ok = dispatch_request(
            self.runtime, "POST", "/api/query", json.dumps({"query": "蜜炙黃耆 15g"}).encode()
        )
        self.assertEqual(code, 200)
        self.assertEqual(ok["decision"]["route_status"], "ROUTE_OK")
        self.assertEqual(ok["decision"]["selected_canonical"], "黄芪")


class TestStatusDrivenRejudge(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.runtime = build_runtime(
            db_path=Path(self.tmp.name) / "rejudge.sqlite3",
            sample_dir=SAMPLE_DIR,
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _switch_to_r2(self) -> None:
        self.runtime.release_window.activate_revision("CP-2025-R2")

    def test_audited_changed_ticket_is_rejudged_applied_and_evidenced(self) -> None:
        _, ticket = self.runtime.audit.execute_and_audit("木通 6g")
        self.assertEqual(ticket.document_status, "AUDITED")
        self.assertEqual(ticket.route_status, "ROUTE_OK")  # R1 下木通归并川木通

        self._switch_to_r2()
        report = self.runtime.audit.rejudge_historical_tickets()
        self.assertEqual(report.total, 1)
        item = report.items[0]
        self.assertEqual(item.policy_decision, POLICY_REJUDGE_APPLY)
        self.assertTrue(item.changed)
        self.assertTrue(item.applied)
        self.assertEqual(item.new_route_status, "ROUTE_BLOCKED_BANNED_ALIAS")
        self.assertEqual(item.winning_rule_id, "DICT-BAN-CP2025-NOTICE-018")
        self.assertTrue(item.evidence_id)
        self.assertGreaterEqual(report.applied_count, 1)

        # 原始审计结论不可变；改判后的当前结论单独挂在 current_verdict 并留证。
        reloaded = self.runtime.audit.get_ticket(ticket.ticket_id)
        self.assertEqual(reloaded.route_status, "ROUTE_OK")
        self.assertEqual(reloaded.rejudge_state, REJUDGE_STATE_APPLIED)
        self.assertIsNotNone(reloaded.current_verdict)
        self.assertEqual(
            reloaded.current_verdict["route_status"], "ROUTE_BLOCKED_BANNED_ALIAS"
        )
        evidence = self.runtime.audit.list_evidence(
            ticket_id=ticket.ticket_id, evidence_type=EVIDENCE_REJUDGEMENT
        )
        self.assertEqual(len(evidence), 1)
        payload = evidence[0].payload
        self.assertEqual(payload["policy_decision"], POLICY_REJUDGE_APPLY)
        self.assertEqual(payload["new_decision"]["route_status"], "ROUTE_BLOCKED_BANNED_ALIAS")
        self.assertIn("attribution", payload)

    def test_ticket_already_in_dispensing_keeps_original_verdict(self) -> None:
        _, ticket = self.runtime.audit.execute_and_audit("木通 6g")
        self.runtime.audit.set_ticket_document_status(
            ticket.ticket_id, DOC_STATUS_IN_DISPENSING, note="药房已开始调剂"
        )
        self._switch_to_r2()

        report = self.runtime.replay.rejudge_old_tickets()
        item = report.items[0]
        self.assertEqual(item.policy_decision, POLICY_KEEP_ORIGINAL)
        self.assertEqual(item.reason_code, "DOCUMENT_STATUS_IN_DISPENSING_LOCKED")
        self.assertTrue(item.changed)  # 影子重判能看到新版本结论已变
        self.assertFalse(item.applied)  # 但单据状态裁决保留原判，不改写
        self.assertEqual(report.kept_count, 1)

        reloaded = self.runtime.audit.get_ticket(ticket.ticket_id)
        self.assertEqual(reloaded.document_status, DOC_STATUS_IN_DISPENSING)
        self.assertEqual(reloaded.rejudge_state, REJUDGE_STATE_KEPT)
        self.assertEqual(reloaded.route_status, "ROUTE_OK")
        self.assertIsNone(reloaded.current_verdict)
        # 状态流转本身也进存证。
        self.assertTrue(
            self.runtime.audit.list_evidence(
                ticket_id=ticket.ticket_id, evidence_type="TICKET_STATUS_TRANSITION"
            )
        )

    def test_ticket_with_intercept_order_is_locked_and_not_rewritten(self) -> None:
        _, ticket = self.runtime.audit.execute_and_audit("关木通 6g")
        self.assertTrue(ticket.intercepted)
        self.assertIsNotNone(ticket.intercept_order)
        self.assertEqual(ticket.document_status, "INTERCEPTED")

        self._switch_to_r2()
        report = self.runtime.audit.rejudge_historical_tickets()
        item = report.items[0]
        self.assertEqual(item.policy_decision, POLICY_KEEP_ORIGINAL)
        self.assertEqual(item.reason_code, "EXISTING_INTERCEPT_ORDER_LOCKED")
        self.assertFalse(item.applied)

        reloaded = self.runtime.audit.get_ticket(ticket.ticket_id)
        self.assertEqual(reloaded.rejudge_state, REJUDGE_STATE_KEPT)
        self.assertTrue(reloaded.intercepted)
        self.assertIsNotNone(reloaded.intercept_order)
        self.assertEqual(
            reloaded.intercept_order.order_id, ticket.intercept_order.order_id
        )

    def test_dispensed_is_terminal_and_illegal_transition_rejected(self) -> None:
        _, ticket = self.runtime.audit.execute_and_audit("双花 12g")
        self.runtime.audit.set_ticket_document_status(ticket.ticket_id, DOC_STATUS_DISPENSED)

        report = self.runtime.audit.rejudge_historical_tickets()
        self.assertEqual(report.items[0].policy_decision, POLICY_KEEP_ORIGINAL)
        self.assertEqual(
            report.items[0].reason_code, "DOCUMENT_STATUS_DISPENSED_LOCKED"
        )

        with self.assertRaises(ValueError):
            self.runtime.audit.set_ticket_document_status(ticket.ticket_id, "AUDITED")

        code, body = dispatch_request(
            self.runtime,
            "POST",
            "/api/audits/status",
            json.dumps({"ticket_id": ticket.ticket_id, "document_status": "AUDITED"}).encode(),
        )
        self.assertEqual(code, 400)
        self.assertIn("error", body)

    def test_manual_review_ticket_is_advisory_only(self) -> None:
        _, ticket = self.runtime.audit.execute_and_audit("木通 6g")
        self.runtime.audit.set_ticket_document_status(ticket.ticket_id, DOC_STATUS_MANUAL_REVIEW)
        self._switch_to_r2()

        report = self.runtime.audit.rejudge_historical_tickets()
        item = report.items[0]
        self.assertEqual(item.policy_decision, POLICY_REJUDGE_ADVISORY)
        self.assertFalse(item.applied)
        reloaded = self.runtime.audit.get_ticket(ticket.ticket_id)
        self.assertEqual(reloaded.rejudge_state, REJUDGE_STATE_ADVISORY)
        self.assertIsNotNone(reloaded.current_verdict)  # 影子结论留证供人工参考
        self.assertEqual(reloaded.route_status, "ROUTE_OK")  # 原单不被自动改写


class TestHttpAndCliSurface(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "surface.sqlite3"
        self.runtime = build_runtime(db_path=self.db_path, sample_dir=SAMPLE_DIR)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_routes_register_new_endpoints(self) -> None:
        code, routes = dispatch_request(self.runtime, "GET", "/routes")
        self.assertEqual(code, 200)
        paths = {r["path"] for r in routes["routes"]}
        for expected in (
            "/api/revisions/replay",
            "/api/revisions/promote",
            "/api/audits/replay",
            "/api/audits/rejudge",
            "/api/audits/status",
            "/api/audits/evidence",
        ):
            self.assertIn(expected, paths)

    def test_http_rejudge_status_and_evidence_flow(self) -> None:
        _, ticket = self.runtime.audit.execute_and_audit("木通 6g")
        dispatch_request(
            self.runtime, "POST", "/api/revisions/activate",
            json.dumps({"revision_id": "CP-2025-R2"}).encode(),
        )

        code, rj = dispatch_request(
            self.runtime, "POST", "/api/audits/rejudge", b"{}"
        )
        self.assertEqual(code, 200)
        self.assertEqual(rj["rejudge"]["applied_count"], 1)
        self.assertTrue(rj["rejudge"]["items"][0]["applied"])

        code, ev = dispatch_request(
            self.runtime, "GET", "/api/audits/evidence?evidence_type=REJUDGEMENT&limit=10"
        )
        self.assertEqual(code, 200)
        self.assertGreaterEqual(ev["count"], 1)

        code, st = dispatch_request(
            self.runtime,
            "POST",
            "/api/audits/status",
            json.dumps(
                {"ticket_id": ticket.ticket_id, "document_status": "IN_DISPENSING", "note": "HTTP"}
            ).encode(),
        )
        self.assertEqual(code, 200)
        self.assertEqual(st["ticket"]["document_status"], "IN_DISPENSING")

    def test_facade_package_delegates_to_audit_service(self) -> None:
        svc = RevisionReplayService(self.runtime.audit)
        self.assertIsInstance(svc, FacadeService)
        self.runtime.audit.execute_and_audit("双花 12g")
        report = svc.replay_history()
        self.assertEqual(report.total_tickets, 1)
        gate = svc.switch_with_replay("CP-2020-R1")  # 当前已是 R1（本测试未换版）
        self.assertTrue(gate.accepted)
        self.assertEqual(gate.action, "ALREADY_ACTIVE")

    def test_cli_replay_promote_and_blocked_promote(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(
                [
                    "--db-path", str(self.db_path),
                    "--sample-dir", str(SAMPLE_DIR),
                    "promote", "--revision", "CP-2025-R2",
                ]
            )
        self.assertEqual(rc, 0)
        out = json.loads(buf.getvalue())
        self.assertTrue(out["gate"]["accepted"])
        self.assertEqual(out["gate"]["action"], "ACTIVATED")

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(
                ["--db-path", str(self.db_path), "--sample-dir", str(SAMPLE_DIR), "replay"]
            )
        self.assertEqual(rc, 0)
        replay_out = json.loads(buf.getvalue())
        self.assertEqual(replay_out["replay"]["total_tickets"], 0)

        # 现行已是 R2，HOTFIX 草案窗口与 R2 重叠 -> 闸门阻断，CLI 仍正常输出报告。
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(
                [
                    "--db-path", str(self.db_path),
                    "--sample-dir", str(SAMPLE_DIR),
                    "promote", "--revision", "CP-2025-HOTFIX-CONFLICT",
                    "--query", "木通 6g",
                ]
            )
        self.assertEqual(rc, 0)
        blocked = json.loads(buf.getvalue())["gate"]
        self.assertFalse(blocked["accepted"])
        self.assertEqual(blocked["blocking_reasons"][0]["code"], BLOCK_OVERLAP)
        self.assertEqual(blocked["active_revision_id"], "CP-2025-R2")


class TestLegacySchemaMigration(unittest.TestCase):
    def test_old_dispense_audits_table_gets_status_columns_and_loads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            legacy_db = Path(tmp) / "legacy.sqlite3"
            conn = sqlite3.connect(str(legacy_db))
            conn.executescript(
                """
                CREATE TABLE dispense_audits (
                    ticket_id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    raw_query TEXT NOT NULL,
                    cleaned_query TEXT NOT NULL,
                    orig_span_json TEXT NOT NULL,
                    canonical_herb TEXT,
                    processing_method TEXT,
                    dosage_grams REAL,
                    route_status TEXT NOT NULL,
                    intercepted_flag INTEGER NOT NULL DEFAULT 0,
                    revision_id TEXT NOT NULL,
                    state_fingerprint TEXT NOT NULL,
                    conflict_count INTEGER NOT NULL DEFAULT 0,
                    cache_status TEXT NOT NULL DEFAULT 'CACHE_MISS',
                    payload_json TEXT NOT NULL
                );
                """
            )
            legacy_payload = {
                "ticket_id": "AUD-LEGACY-1",
                "created_at": "2025-03-01T00:00:00Z",
                "raw_query": "旧单 6g",
                "cleaned_query": "旧单",
                "orig_span": [0, 2],
                "orig_slice": "旧单",
                "canonical_herb": None,
                "processing_method": None,
                "dosage_grams": 6.0,
                "route_status": "ROUTE_OK",
                "intercepted": False,
                "revision_id": "CP-2020-R1",
                "state_fingerprint": "legacy-fp",
                "conflict_count": 0,
                "cache_status": "CACHE_MISS",
                "intercept_order": None,
            }
            conn.execute(
                """
                INSERT INTO dispense_audits(
                    ticket_id, created_at, raw_query, cleaned_query, orig_span_json,
                    route_status, revision_id, state_fingerprint, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "AUD-LEGACY-1",
                    "2025-03-01T00:00:00Z",
                    "旧单 6g",
                    "旧单",
                    "[0, 2]",
                    "ROUTE_OK",
                    "CP-2020-R1",
                    "legacy-fp",
                    json.dumps(legacy_payload, ensure_ascii=False),
                ),
            )
            conn.commit()
            conn.close()

            runtime = build_runtime(db_path=legacy_db, sample_dir=SAMPLE_DIR)
            # 直接通过服务装载验证迁移与回退默认状态。
            tickets = runtime.audit.list_audit_tickets(limit=50)
            legacy = [t for t in tickets if t.ticket_id == "AUD-LEGACY-1"]
            self.assertEqual(len(legacy), 1)
            self.assertEqual(legacy[0].document_status, DOC_STATUS_AUDITED)
            self.assertEqual(legacy[0].rejudge_state, "ORIGINAL")
            self.assertEqual(legacy[0].raw_query, "旧单 6g")
            # 存证表已建好且可查询。
            self.assertEqual(runtime.audit.list_evidence(), [])


if __name__ == "__main__":
    unittest.main()
