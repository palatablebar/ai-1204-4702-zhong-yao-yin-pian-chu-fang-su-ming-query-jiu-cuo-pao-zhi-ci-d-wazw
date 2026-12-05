"""M5 规则冲突优先级裁决模块契约定义。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class DispenseConflictRule:
    rule_id: str
    tier: str
    priority: int
    match_term: str
    match_method: str
    action: str
    target_canonical: str
    target_method: str
    revision_scope: str = "ALL"
    reason: str = ""
    enabled: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "tier": self.tier,
            "priority": self.priority,
            "match_term": self.match_term,
            "match_method": self.match_method,
            "action": self.action,
            "target_canonical": self.target_canonical,
            "target_method": self.target_method,
            "revision_scope": self.revision_scope,
            "reason": self.reason,
            "enabled": self.enabled,
        }


@dataclass(frozen=True)
class ConflictAttribution:
    overridden_rule_id: str
    overridden_tier: str
    overridden_action: str
    winning_rule_id: str
    override_reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "overridden_rule_id": self.overridden_rule_id,
            "overridden_tier": self.overridden_tier,
            "overridden_action": self.overridden_action,
            "winning_rule_id": self.winning_rule_id,
            "override_reason": self.override_reason,
        }


@dataclass(frozen=True)
class ConflictResolutionResult:
    active_revision_id: str
    matched_rule_count: int
    decision_action: str
    winning_rule: DispenseConflictRule | None
    target_canonical: str | None
    target_method: str | None
    blocked_notice_id: str = ""
    blocked_reason: str = ""
    suggested_alternative: str = ""
    attributions: tuple[ConflictAttribution, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "active_revision_id": self.active_revision_id,
            "matched_rule_count": self.matched_rule_count,
            "decision_action": self.decision_action,
            "winning_rule": self.winning_rule.to_dict() if self.winning_rule else None,
            "target_canonical": self.target_canonical,
            "target_method": self.target_method,
            "blocked_notice_id": self.blocked_notice_id,
            "blocked_reason": self.blocked_reason,
            "suggested_alternative": self.suggested_alternative,
            "attributions": [a.to_dict() for a in self.attributions],
        }
