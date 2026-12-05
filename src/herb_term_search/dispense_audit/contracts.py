"""M7 审计单与换版影响对账模块契约定义。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


# ---------------------------------------------------------------------------
# 单据生命周期状态（审方单 -> 调剂 -> 完成 / 拦截 / 人工复核）
# ---------------------------------------------------------------------------

DOC_STATUS_AUDITED = "AUDITED"
"""审方结论已出具，尚未进入调剂流程：规则更新后允许自动重判并应用改判。"""

DOC_STATUS_PENDING_DISPENSE = "PENDING_DISPENSE"
"""审方通过、等待调剂：与 AUDITED 同属可改判窗口。"""

DOC_STATUS_IN_DISPENSING = "IN_DISPENSING"
"""处方已进入调剂：操作链路已启动，重判只作影子评估，保留原判。"""

DOC_STATUS_DISPENSED = "DISPENSED"
"""调剂完成（终态）：任何规则更新都不得改写在途/已完成业务结论。"""

DOC_STATUS_INTERCEPTED = "INTERCEPTED"
"""已签发禁用别名拦截单、退回处方医师：安全拦截结论由单据状态锁定。"""

DOC_STATUS_MANUAL_REVIEW = "MANUAL_REVIEW"
"""已转人工审方：重判结果仅作存证建议，不自动覆盖人工流程。"""

ALL_DOCUMENT_STATUSES: tuple[str, ...] = (
    DOC_STATUS_AUDITED,
    DOC_STATUS_PENDING_DISPENSE,
    DOC_STATUS_IN_DISPENSING,
    DOC_STATUS_DISPENSED,
    DOC_STATUS_INTERCEPTED,
    DOC_STATUS_MANUAL_REVIEW,
)

# 合法状态流转（自流转视为幂等）。DISPENSED 为终态。
DOCUMENT_STATUS_TRANSITIONS: dict[str, frozenset[str]] = {
    DOC_STATUS_AUDITED: frozenset(
        {
            DOC_STATUS_AUDITED,
            DOC_STATUS_PENDING_DISPENSE,
            DOC_STATUS_IN_DISPENSING,
            DOC_STATUS_INTERCEPTED,
            DOC_STATUS_MANUAL_REVIEW,
            DOC_STATUS_DISPENSED,
        }
    ),
    DOC_STATUS_PENDING_DISPENSE: frozenset(
        {
            DOC_STATUS_PENDING_DISPENSE,
            DOC_STATUS_IN_DISPENSING,
            DOC_STATUS_INTERCEPTED,
            DOC_STATUS_MANUAL_REVIEW,
            DOC_STATUS_DISPENSED,
            DOC_STATUS_AUDITED,
        }
    ),
    DOC_STATUS_IN_DISPENSING: frozenset(
        {
            DOC_STATUS_IN_DISPENSING,
            DOC_STATUS_DISPENSED,
            DOC_STATUS_MANUAL_REVIEW,
            DOC_STATUS_AUDITED,
        }
    ),
    DOC_STATUS_INTERCEPTED: frozenset(
        {
            DOC_STATUS_INTERCEPTED,
            DOC_STATUS_AUDITED,
            DOC_STATUS_MANUAL_REVIEW,
            DOC_STATUS_PENDING_DISPENSE,
        }
    ),
    DOC_STATUS_MANUAL_REVIEW: frozenset(
        {
            DOC_STATUS_MANUAL_REVIEW,
            DOC_STATUS_AUDITED,
            DOC_STATUS_INTERCEPTED,
            DOC_STATUS_IN_DISPENSING,
            DOC_STATUS_DISPENSED,
            DOC_STATUS_PENDING_DISPENSE,
        }
    ),
    DOC_STATUS_DISPENSED: frozenset({DOC_STATUS_DISPENSED}),
}

# 重判策略裁决结果
POLICY_REJUDGE_APPLY = "REJUDGE_APPLY"
"""单据处于可改判状态：按新版本/新规则重判，结论变化时应用改判并留证。"""

POLICY_KEEP_ORIGINAL = "KEEP_ORIGINAL"
"""单据已进入调剂/已完成/已有拦截单等：由单据状态裁决保留原判，不做改写。"""

POLICY_REJUDGE_ADVISORY = "REJUDGE_ADVISORY"
"""人工审方中：执行影子重判并存证建议，但不自动覆盖当前结论。"""

# 重判落库状态
REJUDGE_STATE_ORIGINAL = "ORIGINAL"
REJUDGE_STATE_APPLIED = "REJUDGED_APPLIED"
REJUDGE_STATE_CONFIRMED = "REJUDGED_CONFIRMED"
REJUDGE_STATE_KEPT = "ORIGINAL_KEPT"
REJUDGE_STATE_ADVISORY = "REJUDGE_ADVISORY_ONLY"

# 回放归因状态
ATTRIBUTION_ATTRIBUTED_RECORDED = "ATTRIBUTED_RECORDED_REVISION"
ATTRIBUTION_ATTRIBUTED_AS_OF = "ATTRIBUTED_AS_OF_WINDOW"
ATTRIBUTION_UNATTRIBUTABLE = "UNATTRIBUTABLE"

# 存证类型
EVIDENCE_REPLAY_ATTRIBUTION = "REPLAY_ATTRIBUTION"
EVIDENCE_REJUDGEMENT = "REJUDGEMENT"
EVIDENCE_STATUS_TRANSITION = "TICKET_STATUS_TRANSITION"
EVIDENCE_GATE_PASSED = "SWITCH_GATE_PASSED"
EVIDENCE_GATE_BLOCKED = "SWITCH_GATE_BLOCKED"

# 换版闸门阻断原因码
BLOCK_OVERLAP = "CANDIDATE_WINDOW_OVERLAPS_ACTIVE"
BLOCK_ATTRIBUTION = "REPLAY_ATTRIBUTION_FAILED"
BLOCK_UNKNOWN_CANDIDATE = "UNKNOWN_CANDIDATE_REVISION"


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
    document_status: str = DOC_STATUS_AUDITED
    rejudge_state: str = REJUDGE_STATE_ORIGINAL
    current_verdict: dict[str, Any] | None = None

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
            "document_status": self.document_status,
            "rejudge_state": self.rejudge_state,
            "current_verdict": self.current_verdict,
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


@dataclass(frozen=True)
class BlockingReason:
    """换版闸门阻断原因（结构化、可机读、可回显）。"""

    code: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": self.details}


@dataclass(frozen=True)
class ReplayAttribution:
    """单张历史审方单的回放与版本归因结果。"""

    ticket_id: str
    raw_query: str
    ticket_created_at: str
    recorded_revision_id: str
    attributed_revision_id: str | None
    attribution_source: str
    attribution_status: str
    as_of_status: str
    as_of_revision_id: str | None
    matched_revisions: tuple[str, ...]
    replay_revision_id: str | None
    replay_route_status: str
    replay_canonical: str | None
    replay_method: str | None
    replay_intercepted: bool
    verdict_matches_original: bool
    reason_code: str = ""
    evidence_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticket_id": self.ticket_id,
            "raw_query": self.raw_query,
            "ticket_created_at": self.ticket_created_at,
            "recorded_revision_id": self.recorded_revision_id,
            "attributed_revision_id": self.attributed_revision_id,
            "attribution_source": self.attribution_source,
            "attribution_status": self.attribution_status,
            "as_of_status": self.as_of_status,
            "as_of_revision_id": self.as_of_revision_id,
            "matched_revisions": list(self.matched_revisions),
            "replay_revision_id": self.replay_revision_id,
            "replay_route_status": self.replay_route_status,
            "replay_canonical": self.replay_canonical,
            "replay_method": self.replay_method,
            "replay_intercepted": self.replay_intercepted,
            "verdict_matches_original": self.verdict_matches_original,
            "reason_code": self.reason_code,
            "evidence_id": self.evidence_id,
        }


@dataclass(frozen=True)
class ReplayReport:
    """历史审方回放与归因汇总。"""

    mode: str
    target_revision: str | None
    generated_at: str
    total_tickets: int
    attributed_count: int
    unattributable_count: int
    changed_verdict_count: int
    attributions: tuple[ReplayAttribution, ...] = field(default_factory=tuple)
    blocking_reasons: tuple[BlockingReason, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "target_revision": self.target_revision,
            "generated_at": self.generated_at,
            "total_tickets": self.total_tickets,
            "attributed_count": self.attributed_count,
            "unattributable_count": self.unattributable_count,
            "changed_verdict_count": self.changed_verdict_count,
            "attributions": [a.to_dict() for a in self.attributions],
            "blocking_reasons": [r.to_dict() for r in self.blocking_reasons],
        }


@dataclass(frozen=True)
class RejudgeItem:
    """单张旧单的状态裁决与重判结果。"""

    ticket_id: str
    raw_query: str
    document_status: str
    has_intercept_order: bool
    policy_decision: str
    reason_code: str
    applied: bool
    changed: bool
    original_revision_id: str
    original_route_status: str
    original_canonical: str | None
    original_method: str | None
    new_revision_id: str
    new_route_status: str
    new_canonical: str | None
    new_method: str | None
    new_intercepted: bool
    winning_rule_id: str
    attribution_status: str
    attributed_revision_id: str | None
    evidence_id: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticket_id": self.ticket_id,
            "raw_query": self.raw_query,
            "document_status": self.document_status,
            "has_intercept_order": self.has_intercept_order,
            "policy_decision": self.policy_decision,
            "reason_code": self.reason_code,
            "applied": self.applied,
            "changed": self.changed,
            "original_revision_id": self.original_revision_id,
            "original_route_status": self.original_route_status,
            "original_canonical": self.original_canonical,
            "original_method": self.original_method,
            "new_revision_id": self.new_revision_id,
            "new_route_status": self.new_route_status,
            "new_canonical": self.new_canonical,
            "new_method": self.new_method,
            "new_intercepted": self.new_intercepted,
            "winning_rule_id": self.winning_rule_id,
            "attribution_status": self.attribution_status,
            "attributed_revision_id": self.attributed_revision_id,
            "evidence_id": self.evidence_id,
        }


@dataclass(frozen=True)
class RejudgeReport:
    """规则更新后对历史旧单的状态驱动重判汇总。"""

    target_revision: str
    generated_at: str
    total: int
    applied_count: int
    kept_count: int
    advisory_count: int
    changed_count: int
    items: tuple[RejudgeItem, ...] = field(default_factory=tuple)
    evidence_ids: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "target_revision": self.target_revision,
            "generated_at": self.generated_at,
            "total": self.total,
            "applied_count": self.applied_count,
            "kept_count": self.kept_count,
            "advisory_count": self.advisory_count,
            "changed_count": self.changed_count,
            "items": [item.to_dict() for item in self.items],
            "evidence_ids": list(self.evidence_ids),
        }


@dataclass(frozen=True)
class SwitchGateReport:
    """带回放归因与窗口重叠护栏的换版结果。

    ``accepted=False`` 时激活版本保持为 ``previous_revision_id``，
    ``blocking_reasons`` 给出可回显的阻断原因；``accepted=True`` 时
    ``activation`` 为底层激活报告。
    """

    accepted: bool
    action: str
    previous_revision_id: str | None
    active_revision_id: str
    candidate_revision_id: str
    blocking_reasons: tuple[BlockingReason, ...] = field(default_factory=tuple)
    replay: ReplayReport | None = None
    activation: RevisionActivationReport | None = None
    evidence_id: str = ""
    candidate_probes: tuple[dict[str, Any], ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "accepted": self.accepted,
            "action": self.action,
            "previous_revision_id": self.previous_revision_id,
            "active_revision_id": self.active_revision_id,
            "candidate_revision_id": self.candidate_revision_id,
            "blocking_reasons": [r.to_dict() for r in self.blocking_reasons],
            "replay": self.replay.to_dict() if self.replay else None,
            "activation": self.activation.to_dict() if self.activation else None,
            "evidence_id": self.evidence_id,
            "candidate_probes": list(self.candidate_probes),
        }


@dataclass(frozen=True)
class AuditEvidenceRecord:
    """审方存证流水记录（回放归因 / 改判 / 状态流转 / 换版闸门）。"""

    evidence_id: str
    evidence_type: str
    ticket_id: str
    revision_id: str
    candidate_revision_id: str
    attribution_status: str
    policy_decision: str
    reason_code: str
    reason_message: str
    created_at: str
    generation_seq: int
    payload: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "evidence_id": self.evidence_id,
            "evidence_type": self.evidence_type,
            "ticket_id": self.ticket_id,
            "revision_id": self.revision_id,
            "candidate_revision_id": self.candidate_revision_id,
            "attribution_status": self.attribution_status,
            "policy_decision": self.policy_decision,
            "reason_code": self.reason_code,
            "reason_message": self.reason_message,
            "created_at": self.created_at,
            "generation_seq": self.generation_seq,
            "payload": self.payload,
        }
