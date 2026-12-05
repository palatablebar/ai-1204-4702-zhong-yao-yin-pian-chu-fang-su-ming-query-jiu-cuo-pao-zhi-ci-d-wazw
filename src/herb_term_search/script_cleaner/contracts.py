"""M1 处方文本清洗模块契约定义。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class CharOffsetSpan:
    clean_start: int
    clean_end: int
    orig_start: int
    orig_end: int
    transform_kind: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "clean_start": self.clean_start,
            "clean_end": self.clean_end,
            "orig_start": self.orig_start,
            "orig_end": self.orig_end,
            "transform_kind": self.transform_kind,
        }


@dataclass(frozen=True)
class AnnotationSpan:
    text: str
    raw_text: str
    orig_start: int
    orig_end: int
    bracket_style: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "raw_text": self.raw_text,
            "orig_start": self.orig_start,
            "orig_end": self.orig_end,
            "bracket_style": self.bracket_style,
        }


@dataclass(frozen=True)
class OffsetSliceProof:
    clean_start: int
    clean_end: int
    clean_substring: str
    orig_start: int
    orig_end: int
    orig_substring: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "clean_start": self.clean_start,
            "clean_end": self.clean_end,
            "clean_substring": self.clean_substring,
            "orig_start": self.orig_start,
            "orig_end": self.orig_end,
            "orig_substring": self.orig_substring,
        }


@dataclass(frozen=True)
class CleanPrescriptionResult:
    raw_text: str
    normalized_full: str
    core_text: str
    full_offsets: tuple[CharOffsetSpan, ...] = field(default_factory=tuple)
    core_offsets: tuple[CharOffsetSpan, ...] = field(default_factory=tuple)
    annotations: tuple[AnnotationSpan, ...] = field(default_factory=tuple)
    removed_invisible_count: int = 0
    variant_replacements: int = 0
    fullwidth_conversions: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_text": self.raw_text,
            "normalized_full": self.normalized_full,
            "core_text": self.core_text,
            "annotations": [item.to_dict() for item in self.annotations],
            "removed_invisible_count": self.removed_invisible_count,
            "variant_replacements": self.variant_replacements,
            "fullwidth_conversions": self.fullwidth_conversions,
            "core_offset_count": len(self.core_offsets),
        }
