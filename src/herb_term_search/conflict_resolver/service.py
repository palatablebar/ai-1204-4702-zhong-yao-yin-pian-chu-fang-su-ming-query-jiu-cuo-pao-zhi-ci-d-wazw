"""M5 冲突裁决服务门面：联合 SQLite 规则集与 M2/M3 当前版本禁用通告。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable

from herb_term_search.conflict_resolver.contracts import (
    ConflictResolutionResult,
    DispenseConflictRule,
)
from herb_term_search.conflict_resolver.priority_arbiter import ExplicitPriorityArbiter
from herb_term_search.core.pharmacopoeia_store import PharmacopoeiaStore
from herb_term_search.dosage_parser.contracts import ParsedPrescriptionTerm
from herb_term_search.materia_dict.service import MateriaDictService
from herb_term_search.release_window.service import ReleaseWindowService


class ConflictResolverService:
    """读取当前词典版本与禁用别名状态，对多规则冲突给出确定性裁决。"""

    def __init__(
        self,
        store: PharmacopoeiaStore,
        materia_dict: MateriaDictService,
        release_window: ReleaseWindowService,
    ) -> None:
        self._store = store
        self._materia_dict = materia_dict
        self._release_window = release_window
        self._arbiter = ExplicitPriorityArbiter()

    def load_rules_file(self, rules_path: str | Path) -> int:
        payload = json.loads(Path(rules_path).read_text(encoding="utf-8"))
        rules = payload.get("rules", [])
        count = 0
        with self._store.transaction() as conn:
            for item in rules:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO conflict_rules(
                        rule_id, tier, priority, match_term, match_method,
                        action, target_canonical, target_method,
                        revision_scope, reason, enabled
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                    """,
                    (
                        item["rule_id"],
                        item["tier"],
                        int(item["priority"]),
                        item["match_term"],
                        item.get("match_method", ""),
                        item["action"],
                        item.get("target_canonical", ""),
                        item.get("target_method", ""),
                        item.get("revision_scope", "ALL"),
                        item.get("reason", ""),
                    ),
                )
                count += 1
            self._store.bump_state_generation(conn)
        return count

    def upsert_rule(self, rule: DispenseConflictRule) -> tuple[int, str, int]:
        with self._store.transaction() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO conflict_rules(
                    rule_id, tier, priority, match_term, match_method,
                    action, target_canonical, target_method,
                    revision_scope, reason, enabled
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rule.rule_id,
                    rule.tier,
                    int(rule.priority),
                    rule.match_term,
                    rule.match_method,
                    rule.action,
                    rule.target_canonical,
                    rule.target_method,
                    rule.revision_scope,
                    rule.reason,
                    1 if rule.enabled else 0,
                ),
            )
            return self._store.bump_state_generation(conn)

    def list_rules(self) -> list[DispenseConflictRule]:
        with self._store.transaction() as conn:
            rows = conn.execute("SELECT * FROM conflict_rules ORDER BY rule_id ASC").fetchall()
        return [
            DispenseConflictRule(
                rule_id=row["rule_id"],
                tier=row["tier"],
                priority=int(row["priority"]),
                match_term=row["match_term"],
                match_method=row["match_method"],
                action=row["action"],
                target_canonical=row["target_canonical"],
                target_method=row["target_method"],
                revision_scope=row["revision_scope"],
                reason=row["reason"],
                enabled=bool(row["enabled"]),
            )
            for row in rows
        ]

    def resolve_for_parsed(
        self,
        parsed: ParsedPrescriptionTerm,
        candidate_canonicals: Iterable[str] = (),
        active_revision_id: str | None = None,
    ) -> ConflictResolutionResult:
        rev_id = active_revision_id or self._release_window.get_active_revision_id()
        all_rules = self.list_rules()
        active_bans = self._materia_dict.list_banned_aliases(active_revision=rev_id)

        notice_metadata: dict[str, tuple[str, str]] = {}
        for ban in active_bans:
            notice_metadata[ban.alias] = (ban.notice_id, ban.suggested_canonical)
            all_rules.append(
                DispenseConflictRule(
                    rule_id=f"DICT-BAN-{ban.notice_id or ban.alias}",
                    tier="BANNED_ALIAS_BLOCK",
                    priority=120,
                    match_term=ban.alias,
                    match_method="",
                    action="BLOCK",
                    target_canonical=ban.suggested_canonical,
                    target_method="",
                    revision_scope=rev_id,
                    reason=ban.reason,
                    enabled=True,
                )
            )

        query_terms: set[str] = set()
        if parsed.herb_stem:
            query_terms.add(parsed.herb_stem)
        if parsed.extracted_method and parsed.herb_stem:
            query_terms.add(f"{parsed.extracted_method}{parsed.herb_stem}")
        compact_core = parsed.core_text.replace(" ", "")
        if compact_core:
            query_terms.add(compact_core)
        for cand in candidate_canonicals:
            if cand:
                query_terms.add(cand)

        return self._arbiter.arbitrate(
            rules=all_rules,
            query_terms=query_terms,
            extracted_method=parsed.extracted_method,
            active_revision_id=rev_id,
            notice_metadata=notice_metadata,
        )

    def arbitrate_custom_rules(
        self,
        rules: Iterable[DispenseConflictRule],
        query_terms: set[str],
        extracted_method: str,
        active_revision_id: str,
    ) -> ConflictResolutionResult:
        return self._arbiter.arbitrate(
            rules=rules,
            query_terms=query_terms,
            extracted_method=extracted_method,
            active_revision_id=active_revision_id,
        )
