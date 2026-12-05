"""M3 词典换版时间窗模块契约定义。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class RevisionWindow:
    revision_id: str
    title: str
    effective_from: str
    effective_to: str | None
    status: str = "SCHEDULED"
    is_active: bool = False
    conflict_flag: bool = False
    summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "revision_id": self.revision_id,
            "title": self.title,
            "effective_from": self.effective_from,
            "effective_to": self.effective_to,
            "status": self.status,
            "is_active": self.is_active,
            "conflict_flag": self.conflict_flag,
            "summary": self.summary,
        }


@dataclass(frozen=True)
class RevisionOverlapConflict:
    revision_a: str
    revision_b: str
    overlap_start: str
    overlap_end: str | None
    conflict_code: str = "OVERLAP_CONFLICT"

    def to_dict(self) -> dict[str, Any]:
        return {
            "revision_a": self.revision_a,
            "revision_b": self.revision_b,
            "overlap_start": self.overlap_start,
            "overlap_end": self.overlap_end,
            "conflict_code": self.conflict_code,
        }


@dataclass(frozen=True)
class WindowResolution:
    query_timestamp: str
    resolved_revision_id: str | None
    status: str
    matched_revisions: tuple[str, ...] = field(default_factory=tuple)
    conflicts: tuple[RevisionOverlapConflict, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_timestamp": self.query_timestamp,
            "resolved_revision_id": self.resolved_revision_id,
            "status": self.status,
            "matched_revisions": list(self.matched_revisions),
            "conflicts": [c.to_dict() for c in self.conflicts],
        }


@dataclass(frozen=True)
class RevisionActivationReport:
    previous_revision_id: str
    active_revision_id: str
    generation_seq: int
    state_fingerprint: str
    invalidated_cache_rows: int
    overlap_conflicts: tuple[RevisionOverlapConflict, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "previous_revision_id": self.previous_revision_id,
            "active_revision_id": self.active_revision_id,
            "generation_seq": self.generation_seq,
            "state_fingerprint": self.state_fingerprint,
            "invalidated_cache_rows": self.invalidated_cache_rows,
            "overlap_conflicts": [c.to_dict() for c in self.overlap_conflicts],
        }
