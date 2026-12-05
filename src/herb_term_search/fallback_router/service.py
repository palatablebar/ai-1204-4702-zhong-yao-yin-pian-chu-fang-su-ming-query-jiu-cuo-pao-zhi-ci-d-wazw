"""M6 数值稳定候选路由与 SQLite 版本感知缓存失效控制服务（TRAP-54）。"""

from __future__ import annotations

import hashlib
from typing import Sequence

from herb_term_search.conflict_resolver.service import ConflictResolverService
from herb_term_search.core.pharmacopoeia_store import PharmacopoeiaStore
from herb_term_search.dosage_parser.contracts import BeamCandidate
from herb_term_search.dosage_parser.service import DosageParserService
from herb_term_search.fallback_router.contracts import (
    RetrievalEvalMetrics,
    RouteDecision,
)
from herb_term_search.fallback_router.scoring_router import (
    StableCandidateScorer,
    evaluate_retrieval_metrics,
    stable_logsumexp,
    stable_softmax,
)
from herb_term_search.materia_dict.service import MateriaDictService
from herb_term_search.release_window.service import ReleaseWindowService


def hash_query_key(raw_query: str) -> str:
    return hashlib.sha256(raw_query.strip().encode("utf-8")).hexdigest()[:24]


class FallbackRouterService:
    """整合抽取、冲突裁决、数值稳定打分、退化路由与词典换版缓存失效重算。"""

    def __init__(
        self,
        store: PharmacopoeiaStore,
        dosage_parser: DosageParserService,
        conflict_resolver: ConflictResolverService,
        release_window: ReleaseWindowService,
        materia_dict: MateriaDictService,
        temperature: float = 1.0,
        min_confidence: float = 0.35,
    ) -> None:
        self._store = store
        self._dosage_parser = dosage_parser
        self._conflict_resolver = conflict_resolver
        self._release_window = release_window
        self._materia_dict = materia_dict
        self._scorer = StableCandidateScorer(
            temperature=temperature,
            min_confidence=min_confidence,
        )

    def route_query(
        self,
        raw_query: str,
        revision_override: str | None = None,
        use_cache: bool = True,
    ) -> RouteDecision:
        snapshot = self._store.get_state_snapshot()
        active_rev = revision_override or snapshot.active_revision_id
        fingerprint = (
            snapshot.state_fingerprint
            if revision_override is None
            else f"PREVIEW:{revision_override}:{snapshot.generation_seq}"
        )
        can_cache = use_cache and revision_override is None
        q_hash = hash_query_key(raw_query)

        if can_cache:
            cached_payload = self._store.get_cache_entry(q_hash, fingerprint)
            if cached_payload is not None:
                return RouteDecision.from_dict(cached_payload, cache_status_override="CACHE_HIT")

        had_stale = can_cache and self._store.has_invalidated_cache(q_hash)
        cache_status = "INVALIDATED_RECOMPUTED" if had_stale else ("CACHE_MISS" if can_cache else "PREVIEW_BYPASS")

        beam_res = self._dosage_parser.parse_and_expand(raw_query)
        parsed = beam_res.parsed
        cand_canonicals = [c.canonical_herb for c in beam_res.candidates]

        conflict_res = self._conflict_resolver.resolve_for_parsed(
            parsed=parsed,
            candidate_canonicals=cand_canonicals,
            active_revision_id=active_rev,
        )

        dosage_grams = parsed.dosage.grams if parsed.dosage else None
        dosage_note = parsed.dosage.range_note if parsed.dosage else ""

        # 1) 禁用别名高优拦截
        if conflict_res.decision_action == "BLOCK":
            decision = RouteDecision(
                raw_query=raw_query,
                cleaned_core=parsed.core_text,
                stem_orig_span=parsed.stem_orig_span,
                stem_orig_text=parsed.stem_orig_text,
                route_status="ROUTE_BLOCKED_BANNED_ALIAS",
                intercepted=True,
                revision_id=active_rev,
                state_fingerprint=fingerprint,
                cache_status=cache_status,
                selected_canonical=None,
                selected_method=None,
                dosage_grams=dosage_grams,
                dosage_note=dosage_note,
                decocting_notes=parsed.decocting_notes,
                confidence=1.0,
                entropy=0.0,
                candidates=(),
                blocked_notice_id=conflict_res.blocked_notice_id,
                blocked_reason=conflict_res.blocked_reason,
                suggested_alternative=conflict_res.suggested_alternative,
                conflict_count=conflict_res.matched_rule_count,
                conflict_winning_rule=conflict_res.winning_rule.rule_id if conflict_res.winning_rule else "",
                masked_transitions=beam_res.masked_transitions,
                cycles_blocked=beam_res.cycles_blocked,
            )
            if can_cache:
                self._store.put_cache_entry(q_hash, active_rev, fingerprint, decision.to_dict())
            return decision

        # 2) 冲突规则改写/强制炮制注入候选列表
        effective_candidates: list[BeamCandidate] = list(beam_res.candidates)
        if conflict_res.decision_action in {"REWRITE", "REQUIRE_PROCESSING"} and conflict_res.target_canonical:
            lookup = self._materia_dict.lookup(conflict_res.target_canonical, active_revision=active_rev)
            herb_code = lookup.entry.herb_code if lookup.entry else "RULE"
            target_method = conflict_res.target_method or (lookup.entry.default_method if lookup.entry else "生")
            injected = BeamCandidate(
                canonical_herb=conflict_res.target_canonical,
                herb_code=herb_code,
                processing_method=target_method,
                matched_term=parsed.herb_stem or conflict_res.target_canonical,
                raw_logit=8.5,
                normalized_score=8.5,
                length_penalty=1.0,
                edit_distance=0,
                transition_path=(f"RULE:{conflict_res.winning_rule.rule_id if conflict_res.winning_rule else 'OVERRIDE'}",),
                method_corrected=(conflict_res.decision_action == "REQUIRE_PROCESSING"),
            )
            filtered = [
                c
                for c in effective_candidates
                if not (c.canonical_herb == injected.canonical_herb and c.processing_method == injected.processing_method)
            ]
            effective_candidates = [injected] + filtered

        scored, top_conf, entropy = self._scorer.score_candidates(effective_candidates)
        route_status = self._scorer.classify_route_status(
            core_text=parsed.core_text,
            scored=scored,
            top_confidence=top_conf,
        )

        selected_canonical = scored[0].canonical_herb if scored and route_status == "ROUTE_OK" else None
        selected_method = scored[0].processing_method if scored and route_status == "ROUTE_OK" else None

        decision = RouteDecision(
            raw_query=raw_query,
            cleaned_core=parsed.core_text,
            stem_orig_span=parsed.stem_orig_span,
            stem_orig_text=parsed.stem_orig_text,
            route_status=route_status,
            intercepted=False,
            revision_id=active_rev,
            state_fingerprint=fingerprint,
            cache_status=cache_status,
            selected_canonical=selected_canonical,
            selected_method=selected_method,
            dosage_grams=dosage_grams,
            dosage_note=dosage_note,
            decocting_notes=parsed.decocting_notes,
            confidence=top_conf,
            entropy=entropy,
            candidates=scored,
            conflict_count=conflict_res.matched_rule_count,
            conflict_winning_rule=conflict_res.winning_rule.rule_id if conflict_res.winning_rule else "",
            masked_transitions=beam_res.masked_transitions,
            cycles_blocked=beam_res.cycles_blocked,
        )

        if can_cache:
            self._store.put_cache_entry(q_hash, active_rev, fingerprint, decision.to_dict())
        return decision

    def compute_stable_softmax(self, logits: Sequence[float], temperature: float = 1.0) -> list[float]:
        return stable_softmax(logits, temperature=temperature)

    def compute_stable_logsumexp(self, logits: Sequence[float]) -> float:
        return stable_logsumexp(logits)

    def evaluate_predictions(
        self,
        predicted_canonicals: Sequence[str],
        gold_positives: Sequence[str],
    ) -> RetrievalEvalMetrics:
        return evaluate_retrieval_metrics(predicted_canonicals, gold_positives)

    def cache_stats(self) -> dict[str, int]:
        return self._store.count_cache_rows()
