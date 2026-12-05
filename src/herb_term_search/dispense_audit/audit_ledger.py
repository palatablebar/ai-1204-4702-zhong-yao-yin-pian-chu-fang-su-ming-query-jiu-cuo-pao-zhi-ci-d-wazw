"""审计单组装、禁用别名拦截单生成与词典换版影响对账引擎。"""

from __future__ import annotations

import hashlib
from typing import Sequence

from herb_term_search.core.pharmacopoeia_store import utc_now_iso
from herb_term_search.dispense_audit.contracts import (
    DOC_STATUS_AUDITED,
    DOC_STATUS_INTERCEPTED,
    BannedAliasInterceptOrder,
    DispenseAuditTicket,
    RevisionImpactDelta,
    RevisionImpactReport,
)
from herb_term_search.fallback_router.contracts import RouteDecision


class DispenseAuditLedger:
    """无状态审计工单构建器与跨版本对账比对引擎。"""

    def build_ticket(
        self,
        decision: RouteDecision,
        sequence_nonce: int,
        created_at: str | None = None,
        document_status: str | None = None,
    ) -> DispenseAuditTicket:
        ts = created_at or utc_now_iso()
        seed = f"{ts}|{sequence_nonce}|{decision.raw_query}|{decision.state_fingerprint}"
        digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12].upper()
        ticket_id = f"AUD-{decision.revision_id}-{digest}"

        intercept_order: BannedAliasInterceptOrder | None = None
        if decision.intercepted:
            offending_slice = decision.stem_orig_text
            if not offending_slice and decision.stem_orig_span[1] > decision.stem_orig_span[0]:
                s_idx, e_idx = decision.stem_orig_span
                offending_slice = decision.raw_query[s_idx:e_idx]
            intercept_order = BannedAliasInterceptOrder(
                order_id=f"BLK-{digest}",
                ticket_id=ticket_id,
                created_at=ts,
                raw_query=decision.raw_query,
                offending_raw_slice=offending_slice or decision.cleaned_core,
                offending_orig_span=decision.stem_orig_span,
                revision_id=decision.revision_id,
                notice_id=decision.blocked_notice_id or "DICT-POLICY",
                reason=decision.blocked_reason or "命中禁用混淆别名拦截表",
                suggested_alternative=decision.suggested_alternative,
            )

        if document_status is None:
            document_status = DOC_STATUS_INTERCEPTED if decision.intercepted else DOC_STATUS_AUDITED

        return DispenseAuditTicket(
            ticket_id=ticket_id,
            created_at=ts,
            raw_query=decision.raw_query,
            cleaned_query=decision.cleaned_core,
            orig_span=decision.stem_orig_span,
            orig_slice=decision.stem_orig_text,
            canonical_herb=decision.selected_canonical,
            processing_method=decision.selected_method,
            dosage_grams=decision.dosage_grams,
            route_status=decision.route_status,
            intercepted=decision.intercepted,
            revision_id=decision.revision_id,
            state_fingerprint=decision.state_fingerprint,
            conflict_count=decision.conflict_count,
            cache_status=decision.cache_status,
            intercept_order=intercept_order,
            document_status=document_status,
        )

    def classify_delta(
        self,
        before: RouteDecision,
        after: RouteDecision,
    ) -> RevisionImpactDelta:
        if not before.intercepted and after.intercepted:
            kind = "NEWLY_INTERCEPTED"
        elif before.intercepted and not after.intercepted:
            kind = "NEWLY_RELEASED"
        elif (
            before.selected_canonical != after.selected_canonical
            or before.selected_method != after.selected_method
            or before.route_status != after.route_status
        ):
            kind = "MAPPING_CHANGED"
        else:
            kind = "UNCHANGED"

        return RevisionImpactDelta(
            raw_query=before.raw_query,
            from_status=before.route_status,
            to_status=after.route_status,
            from_canonical=before.selected_canonical,
            to_canonical=after.selected_canonical,
            from_method=before.selected_method,
            to_method=after.selected_method,
            impact_kind=kind,
        )

    def summarize_reconciliation(
        self,
        from_revision: str,
        to_revision: str,
        pairs: Sequence[tuple[RouteDecision, RouteDecision]],
    ) -> RevisionImpactReport:
        deltas: list[RevisionImpactDelta] = []
        newly_intercepted = 0
        newly_released = 0
        mapping_changed = 0
        unchanged = 0

        for before, after in pairs:
            delta = self.classify_delta(before, after)
            deltas.append(delta)
            if delta.impact_kind == "NEWLY_INTERCEPTED":
                newly_intercepted += 1
            elif delta.impact_kind == "NEWLY_RELEASED":
                newly_released += 1
            elif delta.impact_kind == "MAPPING_CHANGED":
                mapping_changed += 1
            else:
                unchanged += 1

        return RevisionImpactReport(
            from_revision=from_revision,
            to_revision=to_revision,
            total_probed=len(deltas),
            newly_intercepted_count=newly_intercepted,
            newly_released_count=newly_released,
            mapping_changed_count=mapping_changed,
            unchanged_count=unchanged,
            deltas=tuple(deltas),
        )
