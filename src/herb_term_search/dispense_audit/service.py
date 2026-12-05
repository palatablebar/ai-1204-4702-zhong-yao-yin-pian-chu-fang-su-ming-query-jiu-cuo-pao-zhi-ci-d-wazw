"""M7 处方查询改写审计与换版对账服务门面。"""

from __future__ import annotations

import json
from typing import Any, Sequence

from herb_term_search.core.pharmacopoeia_store import PharmacopoeiaStore
from herb_term_search.dispense_audit.audit_ledger import DispenseAuditLedger
from herb_term_search.dispense_audit.contracts import (
    BannedAliasInterceptOrder,
    DispenseAuditTicket,
    RevisionImpactReport,
)
from herb_term_search.fallback_router.contracts import RouteDecision
from herb_term_search.fallback_router.service import FallbackRouterService
from herb_term_search.release_window.service import ReleaseWindowService


class DispenseAuditService:
    """持久化处方检索审计单、禁用别名拦截单，并执行跨版本换版影响对账。"""

    def __init__(
        self,
        store: PharmacopoeiaStore,
        router: FallbackRouterService,
        release_window: ReleaseWindowService,
    ) -> None:
        self._store = store
        self._router = router
        self._release_window = release_window
        self._ledger = DispenseAuditLedger()

    def record_decision(self, decision: RouteDecision) -> DispenseAuditTicket:
        with self._store.transaction() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM dispense_audits").fetchone()
            nonce = int(row["cnt"]) + 1 if row else 1
            ticket = self._ledger.build_ticket(decision, sequence_nonce=nonce)
            conn.execute(
                """
                INSERT INTO dispense_audits(
                    ticket_id, created_at, raw_query, cleaned_query, orig_span_json,
                    canonical_herb, processing_method, dosage_grams, route_status,
                    intercepted_flag, revision_id, state_fingerprint,
                    conflict_count, cache_status, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ticket.ticket_id,
                    ticket.created_at,
                    ticket.raw_query,
                    ticket.cleaned_query,
                    json.dumps(list(ticket.orig_span)),
                    ticket.canonical_herb,
                    ticket.processing_method,
                    ticket.dosage_grams,
                    ticket.route_status,
                    1 if ticket.intercepted else 0,
                    ticket.revision_id,
                    ticket.state_fingerprint,
                    ticket.conflict_count,
                    ticket.cache_status,
                    json.dumps(ticket.to_dict(), ensure_ascii=False),
                ),
            )
        return ticket

    def execute_and_audit(
        self,
        raw_query: str,
        use_cache: bool = True,
    ) -> tuple[RouteDecision, DispenseAuditTicket]:
        decision = self._router.route_query(raw_query, use_cache=use_cache)
        ticket = self.record_decision(decision)
        return decision, ticket

    def reconcile_revisions(
        self,
        from_revision: str,
        to_revision: str,
        probe_queries: Sequence[str],
    ) -> RevisionImpactReport:
        pairs: list[tuple[RouteDecision, RouteDecision]] = []
        for query in probe_queries:
            before = self._router.route_query(
                query,
                revision_override=from_revision,
                use_cache=False,
            )
            after = self._router.route_query(
                query,
                revision_override=to_revision,
                use_cache=False,
            )
            pairs.append((before, after))
        return self._ledger.summarize_reconciliation(
            from_revision=from_revision,
            to_revision=to_revision,
            pairs=pairs,
        )

    def list_audit_tickets(
        self,
        limit: int = 50,
        intercepted_only: bool = False,
        revision_id: str | None = None,
    ) -> list[DispenseAuditTicket]:
        clauses: list[str] = []
        params: list[Any] = []
        if intercepted_only:
            clauses.append("intercepted_flag = 1")
        if revision_id:
            clauses.append("revision_id = ?")
            params.append(revision_id)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT payload_json
            FROM dispense_audits
            {where_sql}
            ORDER BY rowid DESC
            LIMIT ?
        """
        params.append(int(limit))
        with self._store.transaction() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        tickets: list[DispenseAuditTicket] = []
        for row in rows:
            data = json.loads(row["payload_json"])
            order_data = data.get("intercept_order")
            order_obj = (
                BannedAliasInterceptOrder(
                    order_id=order_data["order_id"],
                    ticket_id=order_data["ticket_id"],
                    created_at=order_data["created_at"],
                    raw_query=order_data["raw_query"],
                    offending_raw_slice=order_data["offending_raw_slice"],
                    offending_orig_span=(
                        int(order_data["offending_orig_span"][0]),
                        int(order_data["offending_orig_span"][1]),
                    ),
                    revision_id=order_data["revision_id"],
                    notice_id=order_data["notice_id"],
                    reason=order_data["reason"],
                    suggested_alternative=order_data["suggested_alternative"],
                    dispense_action=order_data["dispense_action"],
                )
                if order_data
                else None
            )
            span = data.get("orig_span", [0, 0])
            tickets.append(
                DispenseAuditTicket(
                    ticket_id=data["ticket_id"],
                    created_at=data["created_at"],
                    raw_query=data["raw_query"],
                    cleaned_query=data["cleaned_query"],
                    orig_span=(int(span[0]), int(span[1])),
                    orig_slice=data.get("orig_slice", ""),
                    canonical_herb=data.get("canonical_herb"),
                    processing_method=data.get("processing_method"),
                    dosage_grams=data.get("dosage_grams"),
                    route_status=data["route_status"],
                    intercepted=bool(data["intercepted"]),
                    revision_id=data["revision_id"],
                    state_fingerprint=data["state_fingerprint"],
                    conflict_count=int(data["conflict_count"]),
                    cache_status=data["cache_status"],
                    intercept_order=order_obj,
                )
            )
        return tickets

    def summary_stats(self) -> dict[str, Any]:
        with self._store.transaction() as conn:
            total = conn.execute("SELECT COUNT(*) AS cnt FROM dispense_audits").fetchone()["cnt"]
            intercepted = conn.execute(
                "SELECT COUNT(*) AS cnt FROM dispense_audits WHERE intercepted_flag = 1"
            ).fetchone()["cnt"]
            by_rev = conn.execute(
                """
                SELECT revision_id, COUNT(*) AS total_cnt,
                       SUM(intercepted_flag) AS intercepted_cnt
                FROM dispense_audits
                GROUP BY revision_id
                ORDER BY revision_id ASC
                """
            ).fetchall()
        return {
            "active_revision_id": self._release_window.get_active_revision_id(),
            "total_audits": int(total),
            "intercepted_audits": int(intercepted),
            "cache_rows": self._router.cache_stats(),
            "by_revision": [
                {
                    "revision_id": r["revision_id"],
                    "total": int(r["total_cnt"]),
                    "intercepted": int(r["intercepted_cnt"] or 0),
                }
                for r in by_rev
            ],
        }
