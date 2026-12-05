"""M7 审计单与换版影响对账模块契约定义。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class BannedAliasInterceptOrder:
    order_id: str
    ticket_id: str
    created_at: str
    raw_query: str
    offending_raw_slice: str
    offending_orig_span: tuple[int, int]
    revision_id: str
    notice_id: str
    reason: str
    suggested_alternative: str
    dispense_action: str = "REJECT_AND_RETURN_TO_PRESCRIBER"

    def to_dict(self) -> dict[str, Any]:
        return {
            "order_id": self.order_id,
            "ticket_id": self.ticket_id,
            "created_at": self.created_at,
            "raw_query": self.raw_query,
            "offending_raw_slice": self.offending_raw_slice,
            "offending_orig_span": list(self.offending_orig_span),
            "revision_id": self.revision_id,
            "notice_id": self.notice_id,
            "reason": self.reason,
            "suggested_alternative": self.suggested_alternative,
            "dispense_action": self.dispense_action,
        }


@dataclass(frozen=True)
class DispenseAuditTicket:
    ticket_id: str
    created_at: str
    raw_query: str
    cleaned_query: str
    orig_span: tuple[int, int]
    orig_slice: str
    canonical_herb: str | None
    processing_method: str | None
    dosage_grams: float | None
    route_status: str
    intercepted: bool
    revision_id: str
    state_fingerprint: str
    conflict_count: int
    cache_status: str
    intercept_order: BannedAliasInterceptOrder | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticket_id": self.ticket_id,
            "created_at": self.created_at,
            "raw_query": self.raw_query,
            "cleaned_query": self.cleaned_query,
            "orig_span": list(self.orig_span),
            "orig_slice": self.orig_slice,
            "canonical_herb": self.canonical_herb,
            "processing_method": self.processing_method,
            "dosage_grams": self.dosage_grams,
            "route_status": self.route_status,
            "intercepted": self.intercepted,
            "revision_id": self.revision_id,
            "state_fingerprint": self.state_fingerprint,
            "conflict_count": self.conflict_count,
            "cache_status": self.cache_status,
            "intercept_order": self.intercept_order.to_dict() if self.intercept_order else None,
        }


@dataclass(frozen=True)
class RevisionImpactDelta:
    raw_query: str
    from_status: str
    to_status: str
    from_canonical: str | None
    to_canonical: str | None
    from_method: str | None
    to_method: str | None
    impact_kind: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_query": self.raw_query,
            "from_status": self.from_status,
            "to_status": self.to_status,
            "from_canonical": self.from_canonical,
            "to_canonical": self.to_canonical,
            "from_method": self.from_method,
            "to_method": self.to_method,
            "impact_kind": self.impact_kind,
        }


@dataclass(frozen=True)
class RevisionImpactReport:
    from_revision: str
    to_revision: str
    total_probed: int
    newly_intercepted_count: int
    newly_released_count: int
    mapping_changed_count: int
    unchanged_count: int
    deltas: tuple[RevisionImpactDelta, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "from_revision": self.from_revision,
            "to_revision": self.to_revision,
            "total_probed": self.total_probed,
            "newly_intercepted_count": self.newly_intercepted_count,
            "newly_released_count": self.newly_released_count,
            "mapping_changed_count": self.mapping_changed_count,
            "unchanged_count": self.unchanged_count,
            "deltas": [d.to_dict() for d in self.deltas],
        }
