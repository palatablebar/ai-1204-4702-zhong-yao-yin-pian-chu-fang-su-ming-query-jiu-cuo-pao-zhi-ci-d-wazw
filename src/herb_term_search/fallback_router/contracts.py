"""M6 候选打分、退化路由与缓存控制模块契约定义。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ScoredHerbCandidate:
    canonical_herb: str
    herb_code: str
    processing_method: str
    matched_term: str
    raw_logit: float
    normalized_score: float
    probability: float
    method_corrected: bool = False
    edit_distance: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "canonical_herb": self.canonical_herb,
            "herb_code": self.herb_code,
            "processing_method": self.processing_method,
            "matched_term": self.matched_term,
            "raw_logit": round(self.raw_logit, 6),
            "normalized_score": round(self.normalized_score, 6),
            "probability": round(self.probability, 8),
            "method_corrected": self.method_corrected,
            "edit_distance": self.edit_distance,
        }


@dataclass(frozen=True)
class RetrievalEvalMetrics:
    status: str
    precision: float
    recall: float
    f1: float
    mrr: float
    hit_count: int
    predicted_count: int
    positive_count: int
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "precision": round(self.precision, 6),
            "recall": round(self.recall, 6),
            "f1": round(self.f1, 6),
            "mrr": round(self.mrr, 6),
            "hit_count": self.hit_count,
            "predicted_count": self.predicted_count,
            "positive_count": self.positive_count,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class RouteDecision:
    raw_query: str
    cleaned_core: str
    stem_orig_span: tuple[int, int]
    stem_orig_text: str
    route_status: str
    intercepted: bool
    revision_id: str
    state_fingerprint: str
    cache_status: str
    selected_canonical: str | None
    selected_method: str | None
    dosage_grams: float | None
    dosage_note: str
    decocting_notes: tuple[str, ...] = field(default_factory=tuple)
    confidence: float = 0.0
    entropy: float = 0.0
    candidates: tuple[ScoredHerbCandidate, ...] = field(default_factory=tuple)
    blocked_notice_id: str = ""
    blocked_reason: str = ""
    suggested_alternative: str = ""
    conflict_count: int = 0
    conflict_winning_rule: str = ""
    masked_transitions: tuple[str, ...] = field(default_factory=tuple)
    cycles_blocked: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_query": self.raw_query,
            "cleaned_core": self.cleaned_core,
            "stem_orig_span": list(self.stem_orig_span),
            "stem_orig_text": self.stem_orig_text,
            "route_status": self.route_status,
            "intercepted": self.intercepted,
            "revision_id": self.revision_id,
            "state_fingerprint": self.state_fingerprint,
            "cache_status": self.cache_status,
            "selected_canonical": self.selected_canonical,
            "selected_method": self.selected_method,
            "dosage_grams": self.dosage_grams,
            "dosage_note": self.dosage_note,
            "decocting_notes": list(self.decocting_notes),
            "confidence": round(self.confidence, 6),
            "entropy": round(self.entropy, 6),
            "candidates": [c.to_dict() for c in self.candidates],
            "blocked_notice_id": self.blocked_notice_id,
            "blocked_reason": self.blocked_reason,
            "suggested_alternative": self.suggested_alternative,
            "conflict_count": self.conflict_count,
            "conflict_winning_rule": self.conflict_winning_rule,
            "masked_transitions": list(self.masked_transitions),
            "cycles_blocked": self.cycles_blocked,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any], cache_status_override: str | None = None) -> "RouteDecision":
        cands = tuple(
            ScoredHerbCandidate(
                canonical_herb=item["canonical_herb"],
                herb_code=item["herb_code"],
                processing_method=item["processing_method"],
                matched_term=item["matched_term"],
                raw_logit=float(item["raw_logit"]),
                normalized_score=float(item["normalized_score"]),
                probability=float(item["probability"]),
                method_corrected=bool(item.get("method_corrected", False)),
                edit_distance=int(item.get("edit_distance", 0)),
            )
            for item in data.get("candidates", [])
        )
        span_raw = data.get("stem_orig_span", [0, 0])
        return cls(
            raw_query=data["raw_query"],
            cleaned_core=data["cleaned_core"],
            stem_orig_span=(int(span_raw[0]), int(span_raw[1])),
            stem_orig_text=data.get("stem_orig_text", ""),
            route_status=data["route_status"],
            intercepted=bool(data["intercepted"]),
            revision_id=data["revision_id"],
            state_fingerprint=data["state_fingerprint"],
            cache_status=cache_status_override or data.get("cache_status", "CACHE_HIT"),
            selected_canonical=data.get("selected_canonical"),
            selected_method=data.get("selected_method"),
            dosage_grams=data.get("dosage_grams"),
            dosage_note=data.get("dosage_note", ""),
            decocting_notes=tuple(data.get("decocting_notes", [])),
            confidence=float(data.get("confidence", 0.0)),
            entropy=float(data.get("entropy", 0.0)),
            candidates=cands,
            blocked_notice_id=data.get("blocked_notice_id", ""),
            blocked_reason=data.get("blocked_reason", ""),
            suggested_alternative=data.get("suggested_alternative", ""),
            conflict_count=int(data.get("conflict_count", 0)),
            conflict_winning_rule=data.get("conflict_winning_rule", ""),
            masked_transitions=tuple(data.get("masked_transitions", [])),
            cycles_blocked=int(data.get("cycles_blocked", 0)),
        )
