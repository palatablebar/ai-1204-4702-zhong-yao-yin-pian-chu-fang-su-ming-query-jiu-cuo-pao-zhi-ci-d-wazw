"""历史审方回放归因与单据状态驱动改判策略引擎。

本模块是 M7 的无状态裁决内核：
- :func:`decide_rejudge_policy` 按单据生命周期状态裁决“保留原判 / 自动重判 /
  仅建议”，已进调剂、已完成或已有拦截单的旧单一律由单据状态锁定，不做一刀切
  停版或改写；
- :meth:`HistoricalReplayEngine.attribute_ticket` 把历史审方单归因到具体生效
  版本（优先采用审方落库时记录的实际激活版本，其次按单据时间戳做半开窗裁决），
  无法归因时显式返回 ``UNATTRIBUTABLE``，供换版闸门失败闭环；
- 结论比对用于识别规则更新后旧结论是否发生变化。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any, Iterable

from herb_term_search.dispense_audit.contracts import (
    ATTRIBUTION_ATTRIBUTED_AS_OF,
    ATTRIBUTION_ATTRIBUTED_RECORDED,
    ATTRIBUTION_UNATTRIBUTABLE,
    DOC_STATUS_AUDITED,
    DOC_STATUS_INTERCEPTED,
    DOC_STATUS_IN_DISPENSING,
    DOC_STATUS_DISPENSED,
    DOC_STATUS_MANUAL_REVIEW,
    POLICY_KEEP_ORIGINAL,
    POLICY_REJUDGE_ADVISORY,
    POLICY_REJUDGE_APPLY,
    ALL_DOCUMENT_STATUSES,
    DispenseAuditTicket,
)
from herb_term_search.fallback_router.contracts import RouteDecision
from herb_term_search.release_window.contracts import WindowResolution


@dataclass(frozen=True)
class StatusPolicyDecision:
    """单据状态裁决结果。"""

    policy: str
    effective_status: str
    reason_code: str


def decide_rejudge_policy(
    document_status: str | None,
    has_intercept_order: bool,
) -> StatusPolicyDecision:
    """按单据状态裁决旧单重判策略。

    裁决原则（对应需求“保留原判还是重判由单据状态裁决，不一刀切停版或改写”）：

    - ``AUDITED`` / ``PENDING_DISPENSE``：审方结论尚未进入调剂执行，规则更新后
      允许重判，结论变化时应用改判（``REJUDGE_APPLY``）；
    - ``IN_DISPENSING`` / ``DISPENSED``：调剂链路已启动或已完成，业务结论必须
      保持稳定，只做影子重判并存证，保留原判（``KEEP_ORIGINAL``）；
    - ``INTERCEPTED``（含已有拦截单但状态字段缺失的历史单）：拦截单是已签发的
      安全处置凭证，不被批量重判自动撤销或改写（``KEEP_ORIGINAL``）；
    - ``MANUAL_REVIEW``：人工审方在途，重判结果仅作为建议存证
      （``REJUDGE_ADVISORY``）；
    - 未知状态：fail-safe 保留原判，避免误改写在途单据。
    """
    status = (document_status or DOC_STATUS_AUDITED).strip() or DOC_STATUS_AUDITED
    if status not in ALL_DOCUMENT_STATUSES:
        return StatusPolicyDecision(
            policy=POLICY_KEEP_ORIGINAL,
            effective_status=status,
            reason_code="UNKNOWN_DOCUMENT_STATUS_KEEP_ORIGINAL",
        )

    # 历史数据可能只有 intercepted_flag/拦截单而没有新状态列：有拦截单即按拦截锁定。
    if has_intercept_order and status == DOC_STATUS_AUDITED:
        status = DOC_STATUS_INTERCEPTED

    if status in (DOC_STATUS_IN_DISPENSING, DOC_STATUS_DISPENSED):
        return StatusPolicyDecision(
            policy=POLICY_KEEP_ORIGINAL,
            effective_status=status,
            reason_code=f"DOCUMENT_STATUS_{status}_LOCKED",
        )
    if status == DOC_STATUS_INTERCEPTED:
        return StatusPolicyDecision(
            policy=POLICY_KEEP_ORIGINAL,
            effective_status=status,
            reason_code="EXISTING_INTERCEPT_ORDER_LOCKED",
        )
    if status == DOC_STATUS_MANUAL_REVIEW:
        return StatusPolicyDecision(
            policy=POLICY_REJUDGE_ADVISORY,
            effective_status=status,
            reason_code="MANUAL_REVIEW_ADVISORY_ONLY",
        )
    return StatusPolicyDecision(
        policy=POLICY_REJUDGE_APPLY,
        effective_status=status,
        reason_code="AUDITED_ELIGIBLE_FOR_REJUDGE",
    )


def verdict_changed(ticket: DispenseAuditTicket, decision: RouteDecision) -> bool:
    """比较历史原判与按目标版本重放得到的新结论是否发生实质变化。"""
    return (
        decision.route_status != ticket.route_status
        or bool(decision.intercepted) != bool(ticket.intercepted)
        or decision.selected_canonical != ticket.canonical_herb
        or decision.selected_method != ticket.processing_method
    )


def build_evidence_id(created_at: str, evidence_type: str, ticket_id: str, seed_payload: str) -> str:
    """生成确定性的存证编号 ``EV-<12位hex>``。"""
    seed = f"{created_at}|{evidence_type}|{ticket_id}|{seed_payload}"
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12].upper()
    return f"EV-{digest}"


@dataclass(frozen=True)
class TicketAttribution:
    """归因判定的纯结果。"""

    status: str
    attributed_revision_id: str | None
    source: str
    reason_code: str = ""


class HistoricalReplayEngine:
    """历史审方回放归因内核（无状态，持久化与路由由服务门面编排）。"""

    def initial_document_status(self, decision: RouteDecision) -> str:
        """新审方单的初始单据状态：命中拦截即 INTERCEPTED，否则 AUDITED。"""
        return DOC_STATUS_INTERCEPTED if decision.intercepted else DOC_STATUS_AUDITED

    def attribute_ticket(
        self,
        ticket: DispenseAuditTicket,
        known_revision_ids: Iterable[str],
        as_of_resolution: WindowResolution | None,
    ) -> TicketAttribution:
        """把一张历史审方单归因到实际生效版本。

        归因优先级：
        1. 审方落库时记录的 ``revision_id`` 且该版本仍在版本表中——这是请求发生时
           实际生效的激活版本（换版入口只改激活指针，人工激活可以与时间窗日程独立）；
        2. 按单据 ``created_at`` 做半开时间窗裁决，且唯一解析到版本；
        3. 其余（记录版本已注销、时间戳无有效窗、窗口重叠无法唯一归因）一律
           ``UNATTRIBUTABLE``，由换版闸门阻断切换。
        """
        known = set(known_revision_ids)
        recorded = (ticket.revision_id or "").strip()
        if recorded and recorded in known:
            return TicketAttribution(
                status=ATTRIBUTION_ATTRIBUTED_RECORDED,
                attributed_revision_id=recorded,
                source="RECORDED_REVISION",
            )

        if as_of_resolution is not None:
            if as_of_resolution.status == "RESOLVED" and as_of_resolution.resolved_revision_id:
                return TicketAttribution(
                    status=ATTRIBUTION_ATTRIBUTED_AS_OF,
                    attributed_revision_id=as_of_resolution.resolved_revision_id,
                    source="AS_OF_WINDOW",
                )
            if as_of_resolution.status == "OVERLAP_CONFLICT":
                return TicketAttribution(
                    status=ATTRIBUTION_UNATTRIBUTABLE,
                    attributed_revision_id=None,
                    source="NONE",
                    reason_code="ATTRIBUTION_AMBIGUOUS_OVERLAP",
                )
            return TicketAttribution(
                status=ATTRIBUTION_UNATTRIBUTABLE,
                attributed_revision_id=None,
                source="NONE",
                reason_code="NO_EFFECTIVE_WINDOW_AT_TICKET_TIME",
            )

        return TicketAttribution(
            status=ATTRIBUTION_UNATTRIBUTABLE,
            attributed_revision_id=None,
            source="NONE",
            reason_code="REVISION_NOT_REGISTERED",
        )

    def summarize_probe(self, decision: RouteDecision) -> dict[str, Any]:
        """把一次候选版本回放的决策压缩为可存证的摘要。"""
        return {
            "raw_query": decision.raw_query,
            "revision_id": decision.revision_id,
            "route_status": decision.route_status,
            "intercepted": decision.intercepted,
            "selected_canonical": decision.selected_canonical,
            "selected_method": decision.selected_method,
            "blocked_notice_id": decision.blocked_notice_id,
            "conflict_winning_rule": decision.conflict_winning_rule,
            "confidence": round(decision.confidence, 6),
        }
