"""M4 炮制工艺抽取与受控束搜索契约定义。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class DosageSpec:
    raw_expression: str
    quantity: float | None
    unit: str
    grams: float | None
    within_pharmacopoeia_range: bool | None = None
    range_note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_expression": self.raw_expression,
            "quantity": self.quantity,
            "unit": self.unit,
            "grams": self.grams,
            "within_pharmacopoeia_range": self.within_pharmacopoeia_range,
            "range_note": self.range_note,
        }


@dataclass(frozen=True)
class ParsedPrescriptionTerm:
    raw_query: str
    core_text: str
    extracted_method: str
    raw_method_tokens: tuple[str, ...]
    herb_stem: str
    dosage: DosageSpec | None
    decocting_notes: tuple[str, ...] = field(default_factory=tuple)
    repeated_prefix_collapsed: bool = False
    stem_orig_span: tuple[int, int] = (0, 0)
    stem_orig_text: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_query": self.raw_query,
            "core_text": self.core_text,
            "extracted_method": self.extracted_method,
            "raw_method_tokens": list(self.raw_method_tokens),
            "herb_stem": self.herb_stem,
            "dosage": self.dosage.to_dict() if self.dosage else None,
            "decocting_notes": list(self.decocting_notes),
            "repeated_prefix_collapsed": self.repeated_prefix_collapsed,
            "stem_orig_span": list(self.stem_orig_span),
            "stem_orig_text": self.stem_orig_text,
        }


@dataclass(frozen=True)
class BeamCandidate:
    canonical_herb: str
    herb_code: str
    processing_method: str
    matched_term: str
    raw_logit: float
    normalized_score: float
    length_penalty: float
    edit_distance: int
    transition_path: tuple[str, ...] = field(default_factory=tuple)
    method_corrected: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "canonical_herb": self.canonical_herb,
            "herb_code": self.herb_code,
            "processing_method": self.processing_method,
            "matched_term": self.matched_term,
            "raw_logit": round(self.raw_logit, 6),
            "normalized_score": round(self.normalized_score, 6),
            "length_penalty": round(self.length_penalty, 6),
            "edit_distance": self.edit_distance,
            "transition_path": list(self.transition_path),
            "method_corrected": self.method_corrected,
        }


@dataclass(frozen=True)
class BeamSearchResult:
    parsed: ParsedPrescriptionTerm
    candidates: tuple[BeamCandidate, ...] = field(default_factory=tuple)
    masked_transitions: tuple[str, ...] = field(default_factory=tuple)
    cycles_blocked: int = 0
    expanded_states: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "parsed": self.parsed.to_dict(),
            "candidates": [c.to_dict() for c in self.candidates],
            "masked_transitions": list(self.masked_transitions),
            "cycles_blocked": self.cycles_blocked,
            "expanded_states": self.expanded_states,
        }
