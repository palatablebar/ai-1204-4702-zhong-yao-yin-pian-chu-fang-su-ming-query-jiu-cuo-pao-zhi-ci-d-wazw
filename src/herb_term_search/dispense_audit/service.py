"""M7 处方查询改写审计服务门面：审计留痕、拦截单、跨版本对账、历史回放归因、
单据状态驱动改判、审方存证与带阻断护栏的换版闸门。"""

from __future__ import annotations

import json
from typing import Any, Sequence

from herb_term_search.core.pharmacopoeia_store import PharmacopoeiaStore, utc_now_iso
from herb_term_search.dispense_audit.audit_ledger import DispenseAuditLedger
from herb_term_search.dispense_audit.contracts import (
    ALL_DOCUMENT_STATUSES,
    ATTRIBUTION_UNATTRIBUTABLE,
    BLOCK_ATTRIBUTION,
    BLOCK_OVERLAP,
    BLOCK_UNKNOWN_CANDIDATE,
    DOCUMENT_STATUS_TRANSITIONS,
    DOC_STATUS_AUDITED,
    EVIDENCE_GATE_BLOCKED,
    EVIDENCE_GATE_PASSED,
    EVIDENCE_REJUDGEMENT,
    EVIDENCE_REPLAY_ATTRIBUTION,
    EVIDENCE_STATUS_TRANSITION,
    POLICY_KEEP_ORIGINAL,
    POLICY_REJUDGE_APPLY,
    REJUDGE_STATE_ADVISORY,
    REJUDGE_STATE_APPLIED,
    REJUDGE_STATE_CONFIRMED,
    REJUDGE_STATE_KEPT,
    AuditEvidenceRecord,
    BannedAliasInterceptOrder,
    BlockingReason,
    DispenseAuditTicket,
    RejudgeItem,
    RejudgeReport,
    ReplayAttribution,
    ReplayReport,
    RevisionImpactReport,
    SwitchGateReport,
)
from herb_term_search.dispense_audit.replay_engine import (
    HistoricalReplayEngine,
    build_evidence_id,
    decide_rejudge_policy,
    verdict_changed,
)
from herb_term_search.fallback_router.contracts import RouteDecision
from herb_term_search.fallback_router.service import FallbackRouterService
from herb_term_search.release_window.service import ReleaseWindowService


class DispenseAuditService:
    """持久化处方检索审计单、禁用别名拦截单，并执行跨版本对账、回放与改判治理。"""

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
        self._replay_engine = HistoricalReplayEngine()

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
                    conflict_count, cache_status, document_status, rejudge_state,
                    current_verdict_json, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    ticket.document_status,
                    ticket.rejudge_state,
                    json.dumps(ticket.current_verdict, ensure_ascii=False) if ticket.current_verdict else None,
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

    def _ticket_from_payload_row(self, row: Any) -> DispenseAuditTicket:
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
        # 单据状态/改判状态/当前结论是 out-of-band 更新的可变字段：以数据库列为准，
        # payload 快照仅作为旧库（无新列）回退。
        row_keys = row.keys()
        current_verdict = None
        if "current_verdict_json" in row_keys and row["current_verdict_json"]:
            current_verdict = json.loads(row["current_verdict_json"])
        if current_verdict is None:
            current_verdict = data.get("current_verdict")
        if "document_status" in row_keys and row["document_status"]:
            document_status = str(row["document_status"])
        else:
            document_status = data.get("document_status") or DOC_STATUS_AUDITED
        if "rejudge_state" in row_keys and row["rejudge_state"]:
            rejudge_state = str(row["rejudge_state"])
        else:
            rejudge_state = data.get("rejudge_state") or "ORIGINAL"
        return DispenseAuditTicket(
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
            document_status=str(document_status or DOC_STATUS_AUDITED),
            rejudge_state=str(rejudge_state or "ORIGINAL"),
            current_verdict=current_verdict,
        )

    def _load_ticket_rows(
        self,
        limit: int = 500,
        intercepted_only: bool = False,
        revision_id: str | None = None,
        ticket_ids: Sequence[str] | None = None,
    ) -> list[Any]:
        clauses: list[str] = []
        params: list[Any] = []
        if intercepted_only:
            clauses.append("intercepted_flag = 1")
        if revision_id:
            clauses.append("revision_id = ?")
            params.append(revision_id)
        if ticket_ids:
            ids = [str(tid) for tid in ticket_ids if tid]
            if not ids:
                return []
            placeholders = ", ".join("?" for _ in ids)
            clauses.append(f"ticket_id IN ({placeholders})")
            params.extend(ids)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT payload_json, document_status, rejudge_state, current_verdict_json
            FROM dispense_audits
            {where_sql}
            ORDER BY rowid DESC
            LIMIT ?
        """
        params.append(int(limit))
        with self._store.transaction() as conn:
            return conn.execute(sql, tuple(params)).fetchall()

    def list_audit_tickets(
        self,
        limit: int = 50,
        intercepted_only: bool = False,
        revision_id: str | None = None,
    ) -> list[DispenseAuditTicket]:
        rows = self._load_ticket_rows(
            limit=limit,
            intercepted_only=intercepted_only,
            revision_id=revision_id,
        )
        return [self._ticket_from_payload_row(row) for row in rows]

    def get_ticket(self, ticket_id: str) -> DispenseAuditTicket:
        """按 ticket_id 取单；不存在抛 ``KeyError``。"""
        rows = self._load_ticket_rows(limit=1, ticket_ids=[ticket_id])
        if not rows:
            raise KeyError(f"Unknown audit ticket: {ticket_id}")
        return self._ticket_from_payload_row(rows[0])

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

    # ------------------------------------------------------------------
    # 审方存证（append-only evidence ledger）
    # ------------------------------------------------------------------

    def append_evidence(
        self,
        *,
        evidence_type: str,
        ticket_id: str = "",
        revision_id: str = "",
        candidate_revision_id: str = "",
        attribution_status: str = "",
        policy_decision: str = "",
        from_route_status: str = "",
        to_route_status: str = "",
        from_canonical: str = "",
        to_canonical: str = "",
        reason_code: str = "",
        reason_message: str = "",
        payload: dict[str, Any] | None = None,
        created_at: str | None = None,
    ) -> AuditEvidenceRecord:
        """追加一条不可变审方存证并落库，返回存证记录。"""
        ts = created_at or utc_now_iso()
        payload = payload or {}
        payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        evidence_id = build_evidence_id(
            ts, evidence_type, ticket_id, f"{revision_id}|{reason_code}|{payload_json}"
        )
        generation_seq = self._store.get_state_snapshot().generation_seq
        record = AuditEvidenceRecord(
            evidence_id=evidence_id,
            evidence_type=evidence_type,
            ticket_id=ticket_id,
            revision_id=revision_id,
            candidate_revision_id=candidate_revision_id,
            attribution_status=attribution_status,
            policy_decision=policy_decision,
            reason_code=reason_code,
            reason_message=reason_message,
            created_at=ts,
            generation_seq=generation_seq,
            payload=payload,
        )
        with self._store.transaction() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO audit_evidence(
                    evidence_id, ticket_id, evidence_type, revision_id,
                    candidate_revision_id, attribution_status, policy_decision,
                    from_route_status, to_route_status, from_canonical, to_canonical,
                    reason_code, reason_message, generation_seq, payload_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    evidence_id,
                    ticket_id,
                    evidence_type,
                    revision_id,
                    candidate_revision_id,
                    attribution_status,
                    policy_decision,
                    from_route_status,
                    to_route_status,
                    from_canonical,
                    to_canonical,
                    reason_code,
                    reason_message,
                    generation_seq,
                    payload_json,
                    ts,
                ),
            )
        return record

    def list_evidence(
        self,
        ticket_id: str | None = None,
        evidence_type: str | None = None,
        limit: int = 100,
    ) -> list[AuditEvidenceRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if ticket_id:
            clauses.append("ticket_id = ?")
            params.append(ticket_id)
        if evidence_type:
            clauses.append("evidence_type = ?")
            params.append(evidence_type)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT * FROM audit_evidence
            {where_sql}
            ORDER BY rowid DESC
            LIMIT ?
        """
        params.append(int(limit))
        with self._store.transaction() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        records: list[AuditEvidenceRecord] = []
        for row in rows:
            records.append(
                AuditEvidenceRecord(
                    evidence_id=row["evidence_id"],
                    evidence_type=row["evidence_type"],
                    ticket_id=row["ticket_id"],
                    revision_id=row["revision_id"],
                    candidate_revision_id=row["candidate_revision_id"],
                    attribution_status=row["attribution_status"],
                    policy_decision=row["policy_decision"],
                    reason_code=row["reason_code"],
                    reason_message=row["reason_message"],
                    created_at=row["created_at"],
                    generation_seq=int(row["generation_seq"]),
                    payload=json.loads(row["payload_json"]),
                )
            )
        return records

    # -- 常用命名别名（面向不同调用/测试习惯的薄封装，语义与主方法完全一致） ----

    def replay(
        self,
        ticket_ids: Sequence[str] | None = None,
        target_revision: str | None = None,
        limit: int = 500,
    ) -> ReplayReport:
        """``replay_historical_tickets`` 的短别名。"""
        return self.replay_historical_tickets(
            ticket_ids=ticket_ids, target_revision=target_revision, limit=limit
        )

    def replay_history(
        self,
        ticket_ids: Sequence[str] | None = None,
        target_revision: str | None = None,
        limit: int = 500,
    ) -> ReplayReport:
        """``replay_historical_tickets`` 的语义别名。"""
        return self.replay_historical_tickets(
            ticket_ids=ticket_ids, target_revision=target_revision, limit=limit
        )

    def replay_tickets(
        self,
        ticket_ids: Sequence[str] | None = None,
        target_revision: str | None = None,
        limit: int = 500,
    ) -> ReplayReport:
        """``replay_historical_tickets`` 的别名。"""
        return self.replay_historical_tickets(
            ticket_ids=ticket_ids, target_revision=target_revision, limit=limit
        )

    def rejudge(
        self,
        target_revision: str | None = None,
        ticket_ids: Sequence[str] | None = None,
        limit: int = 500,
    ) -> RejudgeReport:
        """``rejudge_historical_tickets`` 的短别名。"""
        return self.rejudge_historical_tickets(
            target_revision=target_revision, ticket_ids=ticket_ids, limit=limit
        )

    def rejudge_tickets(
        self,
        target_revision: str | None = None,
        ticket_ids: Sequence[str] | None = None,
        limit: int = 500,
    ) -> RejudgeReport:
        """``rejudge_historical_tickets`` 的别名。"""
        return self.rejudge_historical_tickets(
            target_revision=target_revision, ticket_ids=ticket_ids, limit=limit
        )

    def promote_revision(
        self,
        candidate_revision: str,
        ticket_ids: Sequence[str] | None = None,
        replay_queries: Sequence[str] | None = None,
        limit: int = 500,
    ) -> SwitchGateReport:
        """``guarded_activate_revision`` 的别名（候选版本推广换版）。"""
        return self.guarded_activate_revision(
            candidate_revision,
            ticket_ids=ticket_ids,
            replay_queries=replay_queries,
            limit=limit,
        )

    def switch_with_replay(
        self,
        candidate_revision: str,
        ticket_ids: Sequence[str] | None = None,
        replay_queries: Sequence[str] | None = None,
        limit: int = 500,
    ) -> SwitchGateReport:
        """``guarded_activate_revision`` 的语义别名。"""
        return self.guarded_activate_revision(
            candidate_revision,
            ticket_ids=ticket_ids,
            replay_queries=replay_queries,
            limit=limit,
        )

    def update_ticket_status(self, ticket_id: str, document_status: str, note: str = "") -> DispenseAuditTicket:
        """``set_ticket_document_status`` 的别名。"""
        return self.set_ticket_document_status(ticket_id, document_status, note=note)

    def mark_ticket_status(self, ticket_id: str, document_status: str, note: str = "") -> DispenseAuditTicket:
        """``set_ticket_document_status`` 的别名。"""
        return self.set_ticket_document_status(ticket_id, document_status, note=note)

    def record_evidence(self, **kwargs: Any) -> AuditEvidenceRecord:
        """``append_evidence`` 的别名。"""
        return self.append_evidence(**kwargs)

    # ------------------------------------------------------------------
    # 单据状态机
    # ------------------------------------------------------------------

    def set_ticket_document_status(
        self,
        ticket_id: str,
        new_status: str,
        note: str = "",
    ) -> DispenseAuditTicket:
        """流转审计单的单据状态并写入状态流转存证；非法流转抛 ``ValueError``。"""
        if new_status not in ALL_DOCUMENT_STATUSES:
            raise ValueError(
                f"Unknown document_status '{new_status}'. Allowed: {', '.join(ALL_DOCUMENT_STATUSES)}"
            )
        ticket = self.get_ticket(ticket_id)
        old_status = ticket.document_status or DOC_STATUS_AUDITED
        allowed = DOCUMENT_STATUS_TRANSITIONS.get(old_status, frozenset())
        if new_status != old_status and new_status not in allowed:
            raise ValueError(
                f"Illegal document status transition for {ticket_id}: "
                f"{old_status} -> {new_status} (allowed: {sorted(allowed)})"
            )

        ts = utc_now_iso()
        payload = ticket.to_dict()
        history = list(payload.get("status_transitions", []))
        history.append({"from": old_status, "to": new_status, "at": ts, "note": note})
        payload["document_status"] = new_status
        payload["status_transitions"] = history

        with self._store.transaction() as conn:
            conn.execute(
                "UPDATE dispense_audits SET document_status = ?, payload_json = ? WHERE ticket_id = ?",
                (new_status, json.dumps(payload, ensure_ascii=False), ticket_id),
            )
        evidence = self.append_evidence(
            evidence_type=EVIDENCE_STATUS_TRANSITION,
            ticket_id=ticket_id,
            revision_id=ticket.revision_id,
            reason_code="DOCUMENT_STATUS_TRANSITION",
            reason_message=f"{old_status} -> {new_status}" + (f"：{note}" if note else ""),
            payload={
                "ticket_id": ticket_id,
                "from_status": old_status,
                "to_status": new_status,
                "note": note,
                "raw_query": ticket.raw_query,
                "at": ts,
            },
            created_at=ts,
        )
        updated = self.get_ticket(ticket_id)
        # 存证编号挂到返回对象的 current_verdict 之外不影响契约；通过 payload 保留轨迹。
        _ = evidence
        return updated

    # ------------------------------------------------------------------
    # 历史审方回放与版本归因
    # ------------------------------------------------------------------

    def replay_historical_tickets(
        self,
        ticket_ids: Sequence[str] | None = None,
        target_revision: str | None = None,
        limit: int = 500,
        persist_evidence: bool = True,
    ) -> ReplayReport:
        """回放已落库的历史审方单并逐单做版本归因。

        - 不传 ``target_revision``：按每张单记录的实际生效版本（或单据时间窗
          裁决版本）重放，验证历史结论在其生效版本下的可复现性；
        - 传 ``target_revision``：以候选版本统一重放（候选影响评估），归因仍按
          历史单据自身的生效版本判定。

        回放一律绕过改写缓存（``use_cache=False``），避免陈旧缓存污染归因。
        """
        rows = self._load_ticket_rows(limit=limit, ticket_ids=ticket_ids)
        tickets = [self._ticket_from_payload_row(row) for row in rows]
        windows = self._release_window.list_revisions()
        known_ids = {w.revision_id for w in windows}
        generated_at = utc_now_iso()
        mode = "CANDIDATE_REVISION" if target_revision else "HISTORY_ATTRIBUTED"

        attributions: list[ReplayAttribution] = []
        unattributable_ids: list[str] = []
        changed_count = 0
        attributed_count = 0

        for ticket in tickets:
            as_of = self._release_window.resolve_for_timestamp(
                ticket.created_at, include_drafts=False
            )
            attribution = self._replay_engine.attribute_ticket(
                ticket=ticket,
                known_revision_ids=known_ids,
                as_of_resolution=as_of,
            )
            if attribution.status != ATTRIBUTION_UNATTRIBUTABLE:
                attributed_count += 1
            else:
                unattributable_ids.append(ticket.ticket_id)

            replay_rev = target_revision or attribution.attributed_revision_id or ticket.revision_id
            decision = self._router.route_query(
                ticket.raw_query,
                revision_override=replay_rev,
                use_cache=False,
            )
            matches_original = not verdict_changed(ticket, decision) and (
                decision.route_status == ticket.route_status
            )
            if not matches_original:
                changed_count += 1

            evidence_id = ""
            if persist_evidence:
                evidence = self.append_evidence(
                    evidence_type=EVIDENCE_REPLAY_ATTRIBUTION,
                    ticket_id=ticket.ticket_id,
                    revision_id=ticket.revision_id,
                    candidate_revision_id=target_revision or "",
                    attribution_status=attribution.status,
                    reason_code=attribution.reason_code,
                    reason_message=(
                        f"归因 {attribution.source} -> {attribution.attributed_revision_id or 'NONE'}"
                    ),
                    from_route_status=ticket.route_status,
                    to_route_status=decision.route_status,
                    from_canonical=ticket.canonical_herb or "",
                    to_canonical=decision.selected_canonical or "",
                    payload={
                        "attribution": {
                            "status": attribution.status,
                            "source": attribution.source,
                            "attributed_revision_id": attribution.attributed_revision_id,
                            "reason_code": attribution.reason_code,
                            "as_of_status": as_of.status,
                            "as_of_revision_id": as_of.resolved_revision_id,
                            "matched_revisions": list(as_of.matched_revisions),
                        },
                        "original": {
                            "route_status": ticket.route_status,
                            "revision_id": ticket.revision_id,
                            "canonical_herb": ticket.canonical_herb,
                            "processing_method": ticket.processing_method,
                            "intercepted": ticket.intercepted,
                        },
                        "replay": self._replay_engine.summarize_probe(decision),
                        "verdict_matches_original": matches_original,
                    },
                )
                evidence_id = evidence.evidence_id

            attributions.append(
                ReplayAttribution(
                    ticket_id=ticket.ticket_id,
                    raw_query=ticket.raw_query,
                    ticket_created_at=ticket.created_at,
                    recorded_revision_id=ticket.revision_id,
                    attributed_revision_id=attribution.attributed_revision_id,
                    attribution_source=attribution.source,
                    attribution_status=attribution.status,
                    as_of_status=as_of.status,
                    as_of_revision_id=as_of.resolved_revision_id,
                    matched_revisions=tuple(as_of.matched_revisions),
                    replay_revision_id=replay_rev,
                    replay_route_status=decision.route_status,
                    replay_canonical=decision.selected_canonical,
                    replay_method=decision.selected_method,
                    replay_intercepted=bool(decision.intercepted),
                    verdict_matches_original=matches_original,
                    reason_code=attribution.reason_code,
                    evidence_id=evidence_id,
                )
            )

        blocking_reasons: tuple[BlockingReason, ...] = ()
        if unattributable_ids:
            blocking_reasons = (
                BlockingReason(
                    code=BLOCK_ATTRIBUTION,
                    message=(
                        f"{len(unattributable_ids)} 张历史审方单无法归因到任何已注册生效版本，"
                        "回放归因不完整，禁止切换激活版本"
                    ),
                    details={
                        "unattributable_ticket_ids": unattributable_ids,
                        "total_tickets": len(tickets),
                    },
                ),
            )

        return ReplayReport(
            mode=mode,
            target_revision=target_revision,
            generated_at=generated_at,
            total_tickets=len(tickets),
            attributed_count=attributed_count,
            unattributable_count=len(unattributable_ids),
            changed_verdict_count=changed_count,
            attributions=tuple(attributions),
            blocking_reasons=blocking_reasons,
        )

    # ------------------------------------------------------------------
    # 规则更新后的旧单状态驱动重判
    # ------------------------------------------------------------------

    def rejudge_historical_tickets(
        self,
        target_revision: str | None = None,
        ticket_ids: Sequence[str] | None = None,
        limit: int = 500,
    ) -> RejudgeReport:
        """规则/版本更新后对历史旧单逐张重判。

        每张单先由单据状态裁决策略：可改判状态在结论变化时应用改判（更新
        ``rejudge_state`` 与 ``current_verdict``，原始审计行与 payload 保持
        不可变）；已进调剂/已完成/已有拦截单的单据保留原判，仅落影子重判存证；
        人工复核单只给建议。所有改判与归因写入 ``audit_evidence`` 审方存证。
        """
        target = target_revision or self._release_window.get_active_revision_id()
        rows = self._load_ticket_rows(limit=limit, ticket_ids=ticket_ids)
        tickets = [self._ticket_from_payload_row(row) for row in rows]
        windows = self._release_window.list_revisions()
        known_ids = {w.revision_id for w in windows}
        generated_at = utc_now_iso()

        items: list[RejudgeItem] = []
        evidence_ids: list[str] = []
        applied_count = kept_count = advisory_count = changed_count = 0

        for ticket in tickets:
            has_order = ticket.intercept_order is not None or bool(ticket.intercepted)
            policy = decide_rejudge_policy(ticket.document_status, has_order)

            as_of = self._release_window.resolve_for_timestamp(
                ticket.created_at, include_drafts=False
            )
            attribution = self._replay_engine.attribute_ticket(
                ticket=ticket,
                known_revision_ids=known_ids,
                as_of_resolution=as_of,
            )

            new_decision = self._router.route_query(
                ticket.raw_query,
                revision_override=target,
                use_cache=False,
            )
            changed = verdict_changed(ticket, new_decision)
            if changed:
                changed_count += 1

            applied = False
            if policy.policy == POLICY_REJUDGE_APPLY:
                if changed:
                    rejudge_state = REJUDGE_STATE_APPLIED
                    applied = True
                    with self._store.transaction() as conn:
                        conn.execute(
                            """
                            UPDATE dispense_audits
                            SET rejudge_state = ?, current_verdict_json = ?
                            WHERE ticket_id = ?
                            """,
                            (
                                rejudge_state,
                                json.dumps(new_decision.to_dict(), ensure_ascii=False),
                                ticket.ticket_id,
                            ),
                        )
                else:
                    rejudge_state = REJUDGE_STATE_CONFIRMED
                    with self._store.transaction() as conn:
                        conn.execute(
                            "UPDATE dispense_audits SET rejudge_state = ? WHERE ticket_id = ?",
                            (rejudge_state, ticket.ticket_id),
                        )
                applied_count += 1 if applied else 0
            elif policy.policy == "KEEP_ORIGINAL":
                rejudge_state = REJUDGE_STATE_KEPT
                kept_count += 1
                with self._store.transaction() as conn:
                    conn.execute(
                        "UPDATE dispense_audits SET rejudge_state = ? WHERE ticket_id = ?",
                        (rejudge_state, ticket.ticket_id),
                    )
            else:  # REJUDGE_ADVISORY
                rejudge_state = REJUDGE_STATE_ADVISORY
                advisory_count += 1
                with self._store.transaction() as conn:
                    conn.execute(
                        "UPDATE dispense_audits SET rejudge_state = ?, current_verdict_json = ? WHERE ticket_id = ?",
                        (
                            rejudge_state,
                            json.dumps(new_decision.to_dict(), ensure_ascii=False),
                            ticket.ticket_id,
                        ),
                    )

            evidence = self.append_evidence(
                evidence_type=EVIDENCE_REJUDGEMENT,
                ticket_id=ticket.ticket_id,
                revision_id=ticket.revision_id,
                candidate_revision_id=target,
                attribution_status=attribution.status,
                policy_decision=policy.policy,
                from_route_status=ticket.route_status,
                to_route_status=new_decision.route_status,
                from_canonical=ticket.canonical_herb or "",
                to_canonical=new_decision.selected_canonical or "",
                reason_code=policy.reason_code,
                reason_message=(
                    f"状态={policy.effective_status} 策略={policy.policy} "
                    f"变化={'是' if changed else '否'} 应用={'是' if applied else '否'}"
                ),
                payload={
                    "document_status": policy.effective_status,
                    "has_intercept_order": has_order,
                    "policy_decision": policy.policy,
                    "reason_code": policy.reason_code,
                    "applied": applied,
                    "changed": changed,
                    "rejudge_state": rejudge_state,
                    "attribution": {
                        "status": attribution.status,
                        "source": attribution.source,
                        "attributed_revision_id": attribution.attributed_revision_id,
                        "reason_code": attribution.reason_code,
                    },
                    "original": ticket.to_dict(),
                    "new_decision": new_decision.to_dict(),
                },
                created_at=generated_at,
            )
            evidence_ids.append(evidence.evidence_id)

            items.append(
                RejudgeItem(
                    ticket_id=ticket.ticket_id,
                    raw_query=ticket.raw_query,
                    document_status=policy.effective_status,
                    has_intercept_order=has_order,
                    policy_decision=policy.policy,
                    reason_code=policy.reason_code,
                    applied=applied,
                    changed=changed,
                    original_revision_id=ticket.revision_id,
                    original_route_status=ticket.route_status,
                    original_canonical=ticket.canonical_herb,
                    original_method=ticket.processing_method,
                    new_revision_id=target,
                    new_route_status=new_decision.route_status,
                    new_canonical=new_decision.selected_canonical,
                    new_method=new_decision.selected_method,
                    new_intercepted=bool(new_decision.intercepted),
                    winning_rule_id=new_decision.conflict_winning_rule,
                    attribution_status=attribution.status,
                    attributed_revision_id=attribution.attributed_revision_id,
                    evidence_id=evidence.evidence_id,
                )
            )

        return RejudgeReport(
            target_revision=target,
            generated_at=generated_at,
            total=len(items),
            applied_count=sum(1 for item in items if item.applied),
            kept_count=kept_count,
            advisory_count=advisory_count,
            changed_count=changed_count,
            items=tuple(items),
            evidence_ids=tuple(evidence_ids),
        )

    # ------------------------------------------------------------------
    # 带护栏的换版闸门：重叠 / 归因失败即阻断并保留上一版
    # ------------------------------------------------------------------

    def guarded_activate_revision(
        self,
        candidate_revision: str,
        *,
        ticket_ids: Sequence[str] | None = None,
        replay_queries: Sequence[str] | None = None,
        limit: int = 500,
    ) -> SwitchGateReport:
        """候选版本换版闸门。

        护栏（任一不满足即切换失败，激活版本保持上一版并返回结构化阻断原因）：

        1. 候选版本必须已注册；
        2. 候选版本时间窗与现行激活版本时间窗不得重叠（半开边界相接允许）；
        3. 历史审方回放必须全部可归因（无 ``UNATTRIBUTABLE`` 单据）。

        护栏通过后才调用底层 ``activate_revision`` —— 该入口只改激活版本指针并
        传播世代/缓存失效，不重写时间窗、不停用旧版数据。
        """
        candidate = str(candidate_revision)
        previous = self._release_window.get_active_revision_id()
        windows = self._release_window.list_revisions()
        window_map = {w.revision_id: w for w in windows}

        if candidate not in window_map:
            reason = BlockingReason(
                code=BLOCK_UNKNOWN_CANDIDATE,
                message=f"未知词典版本：{candidate}",
                details={"candidate_revision_id": candidate, "known": sorted(window_map)},
            )
            evidence = self.append_evidence(
                evidence_type=EVIDENCE_GATE_BLOCKED,
                candidate_revision_id=candidate,
                reason_code="UNKNOWN_CANDIDATE_REVISION",
                reason_message=reason.message,
                payload={"blocking_reasons": [reason.to_dict()]},
            )
            return SwitchGateReport(
                accepted=False,
                action="BLOCKED",
                previous_revision_id=previous,
                active_revision_id=previous,
                candidate_revision_id=candidate,
                blocking_reasons=(reason,),
                replay=None,
                evidence_id=evidence.evidence_id,
            )

        if candidate == previous:
            return SwitchGateReport(
                accepted=True,
                action="ALREADY_ACTIVE",
                previous_revision_id=previous,
                active_revision_id=previous,
                candidate_revision_id=candidate,
                blocking_reasons=(),
                replay=None,
                activation=None,
            )

        reasons: list[BlockingReason] = []

        overlap = self._release_window.find_window_overlap(previous, candidate)
        if overlap is not None:
            reasons.append(
                BlockingReason(
                    code=BLOCK_OVERLAP,
                    message=(
                        f"候选版本 {candidate} 与现行版本 {previous} 的生效时间窗重叠 "
                        f"[{overlap.overlap_start}, {overlap.overlap_end or '∞'})，"
                        "为避免同一时刻双版本生效，切换被阻断"
                    ),
                    details=overlap.to_dict(),
                )
            )

        replay_report = self.replay_historical_tickets(
            ticket_ids=ticket_ids,
            target_revision=None,
            limit=limit,
            persist_evidence=True,
        )
        reasons.extend(replay_report.blocking_reasons)

        probe_summaries: list[dict[str, Any]] = []
        for query in replay_queries or ():
            probe_decision = self._router.route_query(
                str(query), revision_override=candidate, use_cache=False
            )
            probe_summaries.append(self._replay_engine.summarize_probe(probe_decision))

        if reasons:
            evidence = self.append_evidence(
                evidence_type=EVIDENCE_GATE_BLOCKED,
                revision_id=previous,
                candidate_revision_id=candidate,
                reason_code="+".join(r.code for r in reasons),
                reason_message="；".join(r.message for r in reasons),
                payload={
                    "previous_revision_id": previous,
                    "blocking_reasons": [r.to_dict() for r in reasons],
                    "replay": replay_report.to_dict(),
                    "candidate_probes": probe_summaries,
                },
            )
            return SwitchGateReport(
                accepted=False,
                action="BLOCKED",
                previous_revision_id=previous,
                active_revision_id=previous,
                candidate_revision_id=candidate,
                blocking_reasons=tuple(reasons),
                replay=replay_report,
                evidence_id=evidence.evidence_id,
                candidate_probes=tuple(probe_summaries),
            )

        activation = self._release_window.activate_revision(candidate, allow_draft=True)
        evidence = self.append_evidence(
            evidence_type=EVIDENCE_GATE_PASSED,
            revision_id=activation.active_revision_id,
            candidate_revision_id=candidate,
            reason_code="GATE_CHECKS_PASSED",
            reason_message=(
                f"窗口无重叠且 {replay_report.total_tickets} 张历史审方全部可归因，"
                f"已激活 {candidate}（失效缓存 {activation.invalidated_cache_rows} 行）"
            ),
            payload={
                "activation": activation.to_dict(),
                "replay": replay_report.to_dict(),
                "candidate_probes": probe_summaries,
            },
        )
        return SwitchGateReport(
            accepted=True,
            action="ACTIVATED",
            previous_revision_id=activation.previous_revision_id,
            active_revision_id=activation.active_revision_id,
            candidate_revision_id=candidate,
            blocking_reasons=(),
            replay=replay_report,
            activation=activation,
            evidence_id=evidence.evidence_id,
            candidate_probes=tuple(probe_summaries),
        )
