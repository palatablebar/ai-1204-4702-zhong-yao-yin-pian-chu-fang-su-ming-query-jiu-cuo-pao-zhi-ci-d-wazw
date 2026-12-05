"""多规则显式优先级裁决与顺序无关冲突归因引擎（TRAP-19）。"""

from __future__ import annotations

from typing import Iterable

from herb_term_search.conflict_resolver.contracts import (
    ConflictAttribution,
    ConflictResolutionResult,
    DispenseConflictRule,
)

TIER_WEIGHTS: dict[str, int] = {
    "BANNED_ALIAS_BLOCK": 400,
    "TOXIC_PROCESSING_REQUIRED": 300,
    "REVISION_OVERRIDE_MAP": 200,
    "REGIONAL_ALIAS_MAP": 100,
    "DEFAULT_FALLBACK": 10,
}


def rule_matches_revision(revision_scope: str, active_revision_id: str) -> bool:
    if not revision_scope or revision_scope == "ALL":
        return True
    return revision_scope == active_revision_id


def compute_rule_specificity(rule: DispenseConflictRule) -> int:
    score = 10
    if rule.match_method:
        score += 10
    if rule.revision_scope and rule.revision_scope != "ALL":
        score += 5
    return score


def rule_sort_key(rule: DispenseConflictRule) -> tuple[int, int, int, str]:
    """完全确定性的全序排序键：输入顺序无论如何打乱，优胜规则与归因序列恒一致。"""
    tier_weight = TIER_WEIGHTS.get(rule.tier, 0)
    specificity = compute_rule_specificity(rule)
    return (-tier_weight, -int(rule.priority), -specificity, rule.rule_id)


def explain_override_reason(winner: DispenseConflictRule, loser: DispenseConflictRule) -> str:
    w_tier = TIER_WEIGHTS.get(winner.tier, 0)
    l_tier = TIER_WEIGHTS.get(loser.tier, 0)
    if w_tier != l_tier:
        return f"安全层级优先: {winner.tier}({w_tier}) > {loser.tier}({l_tier})"
    if winner.priority != loser.priority:
        return f"显式优先级更高: {winner.priority} > {loser.priority}"
    w_spec = compute_rule_specificity(winner)
    l_spec = compute_rule_specificity(loser)
    if w_spec != l_spec:
        return f"条件特异度更高: {w_spec} > {l_spec}"
    return f"同级确定性规则编号裁决: {winner.rule_id} < {loser.rule_id}"


class ExplicitPriorityArbiter:
    """多条俗名映射与炮制禁忌规则的顺序无关优先级裁决器。"""

    def arbitrate(
        self,
        rules: Iterable[DispenseConflictRule],
        query_terms: set[str],
        extracted_method: str,
        active_revision_id: str,
        notice_metadata: dict[str, tuple[str, str]] | None = None,
    ) -> ConflictResolutionResult:
        matched: list[DispenseConflictRule] = []
        for rule in rules:
            if not rule.enabled:
                continue
            if not rule_matches_revision(rule.revision_scope, active_revision_id):
                continue
            if rule.match_term not in query_terms:
                continue
            if rule.match_method and rule.match_method != extracted_method:
                continue
            matched.append(rule)

        if not matched:
            return ConflictResolutionResult(
                active_revision_id=active_revision_id,
                matched_rule_count=0,
                decision_action="PASS_THROUGH",
                winning_rule=None,
                target_canonical=None,
                target_method=None,
                attributions=(),
            )

        ordered = sorted(matched, key=rule_sort_key)
        winner = ordered[0]
        attributions: list[ConflictAttribution] = []
        for loser in ordered[1:]:
            attributions.append(
                ConflictAttribution(
                    overridden_rule_id=loser.rule_id,
                    overridden_tier=loser.tier,
                    overridden_action=loser.action,
                    winning_rule_id=winner.rule_id,
                    override_reason=explain_override_reason(winner, loser),
                )
            )

        blocked_notice_id = ""
        blocked_reason = ""
        suggested_alt = ""
        if winner.action == "BLOCK":
            blocked_reason = winner.reason
            if notice_metadata and winner.match_term in notice_metadata:
                blocked_notice_id, suggested_alt = notice_metadata[winner.match_term]
            else:
                blocked_notice_id = winner.rule_id
                suggested_alt = winner.target_canonical

        return ConflictResolutionResult(
            active_revision_id=active_revision_id,
            matched_rule_count=len(ordered),
            decision_action=winner.action,
            winning_rule=winner,
            target_canonical=winner.target_canonical or None,
            target_method=winner.target_method or None,
            blocked_notice_id=blocked_notice_id,
            blocked_reason=blocked_reason,
            suggested_alternative=suggested_alt,
            attributions=tuple(attributions),
        )
