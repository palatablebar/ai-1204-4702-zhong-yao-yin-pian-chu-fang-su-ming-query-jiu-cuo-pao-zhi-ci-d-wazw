"""M8 版本换版回放与旧单改判治理门面实现。

该服务是跨 M3（换版时间窗）/ M6（路由排序）/ M7（审计存证）的编排入口，
对外提供需求语言中的统一能力：

- :meth:`RevisionReplayService.replay_history`：历史审方参与回放并逐单归因；
- :meth:`RevisionReplayService.rejudge_old_tickets`：规则更新后按单据状态重判；
- :meth:`RevisionReplayService.switch_with_replay`：带重叠/归因护栏的换版；
- :meth:`RevisionReplayService.update_document_status`：单据状态流转；
- :meth:`RevisionReplayService.list_evidence`：审方存证查询。

实现全部复用 ``dispense_audit.DispenseAuditService``，不重复持久化逻辑。
"""

from __future__ import annotations

from typing import Sequence

from herb_term_search.dispense_audit.contracts import (
    AuditEvidenceRecord,
    DispenseAuditTicket,
    RejudgeReport,
    ReplayReport,
    SwitchGateReport,
)
from herb_term_search.dispense_audit.service import DispenseAuditService

__all__ = ["RevisionReplayService"]


class RevisionReplayService:
    """换版回放、归因、状态驱动改判与闸门切换的统一服务门面。

    构造兼容两种接线方式：

    - 传入已装配好的 :class:`DispenseAuditService`（推荐，与 ``EngineRuntime`` 一致）；
    - 或按 ``(store, router, release_window)`` 三件套直接构造。
    """

    def __init__(self, audit_or_store: DispenseAuditService | object, router: object = None, release_window: object = None) -> None:
        if isinstance(audit_or_store, DispenseAuditService):
            self._audit = audit_or_store
        else:
            self._audit = DispenseAuditService(
                store=audit_or_store,  # type: ignore[arg-type]
                router=router,  # type: ignore[arg-type]
                release_window=release_window,  # type: ignore[arg-type]
            )

    @property
    def audit(self) -> DispenseAuditService:
        return self._audit

    def replay_history(
        self,
        ticket_ids: Sequence[str] | None = None,
        target_revision: str | None = None,
        limit: int = 500,
    ) -> ReplayReport:
        """回放历史审方单并返回版本归因报告（历史审方必须参与回放）。"""
        return self._audit.replay_historical_tickets(
            ticket_ids=ticket_ids,
            target_revision=target_revision,
            limit=limit,
        )

    def replay(self, *args: object, **kwargs: object) -> ReplayReport:
        """``replay_history`` 的简短别名。"""
        return self._audit.replay_historical_tickets(*args, **kwargs)  # type: ignore[arg-type]

    def rejudge_old_tickets(
        self,
        target_revision: str | None = None,
        ticket_ids: Sequence[str] | None = None,
        limit: int = 500,
    ) -> RejudgeReport:
        """规则更新后重判旧结论；保留/重判由单据状态裁决，改判与归因入存证。"""
        return self._audit.rejudge_historical_tickets(
            target_revision=target_revision,
            ticket_ids=ticket_ids,
            limit=limit,
        )

    def rejudge(self, *args: object, **kwargs: object) -> RejudgeReport:
        """``rejudge_old_tickets`` 的简短别名。"""
        return self._audit.rejudge_historical_tickets(*args, **kwargs)  # type: ignore[arg-type]

    def switch_with_replay(
        self,
        candidate_revision: str,
        ticket_ids: Sequence[str] | None = None,
        replay_queries: Sequence[str] | None = None,
        limit: int = 500,
    ) -> SwitchGateReport:
        """带护栏的换版：窗口重叠或回放无法归因时失败并保留上一版。"""
        return self._audit.guarded_activate_revision(
            candidate_revision,
            ticket_ids=ticket_ids,
            replay_queries=replay_queries,
            limit=limit,
        )

    def guarded_activate(
        self,
        candidate_revision: str,
        ticket_ids: Sequence[str] | None = None,
        replay_queries: Sequence[str] | None = None,
        limit: int = 500,
    ) -> SwitchGateReport:
        """``switch_with_replay`` 的别名。"""
        return self.switch_with_replay(
            candidate_revision,
            ticket_ids=ticket_ids,
            replay_queries=replay_queries,
            limit=limit,
        )

    def update_document_status(
        self,
        ticket_id: str,
        document_status: str,
        note: str = "",
    ) -> DispenseAuditTicket:
        """流转单据状态（如标记已进调剂 / 已完成 / 拦截）并写入存证。"""
        return self._audit.set_ticket_document_status(ticket_id, document_status, note=note)

    def set_ticket_status(
        self,
        ticket_id: str,
        document_status: str,
        note: str = "",
    ) -> DispenseAuditTicket:
        """``update_document_status`` 的别名。"""
        return self.update_document_status(ticket_id, document_status, note=note)

    def list_evidence(
        self,
        ticket_id: str | None = None,
        evidence_type: str | None = None,
        limit: int = 100,
    ) -> list[AuditEvidenceRecord]:
        """查询审方存证流水。"""
        return self._audit.list_evidence(
            ticket_id=ticket_id,
            evidence_type=evidence_type,
            limit=limit,
        )
