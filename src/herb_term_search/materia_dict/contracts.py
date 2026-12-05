"""M2 药典正名词典与禁用别名表契约定义。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class MateriaEntry:
    herb_code: str
    canonical_name: str
    latin_name: str
    plant_part: str
    default_method: str
    allowed_methods: tuple[str, ...]
    min_grams: float
    max_grams: float
    toxic_raw: bool = False
    is_pharmacopoeia: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "herb_code": self.herb_code,
            "canonical_name": self.canonical_name,
            "latin_name": self.latin_name,
            "plant_part": self.plant_part,
            "default_method": self.default_method,
            "allowed_methods": list(self.allowed_methods),
            "min_grams": self.min_grams,
            "max_grams": self.max_grams,
            "toxic_raw": self.toxic_raw,
            "is_pharmacopoeia": self.is_pharmacopoeia,
        }


@dataclass(frozen=True)
class BannedAliasNotice:
    alias: str
    reason: str
    risk_level: str
    notice_id: str
    suggested_canonical: str
    introduced_in_revision: str
    active: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "alias": self.alias,
            "reason": self.reason,
            "risk_level": self.risk_level,
            "notice_id": self.notice_id,
            "suggested_canonical": self.suggested_canonical,
            "introduced_in_revision": self.introduced_in_revision,
            "active": self.active,
        }


@dataclass(frozen=True)
class AliasEquivalenceClass:
    representative: str
    herb_code: str
    members: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "representative": self.representative,
            "herb_code": self.herb_code,
            "members": list(self.members),
        }


@dataclass(frozen=True)
class TermLookupResult:
    query_term: str
    normalized_term: str
    found: bool
    canonical_name: str | None
    entry: MateriaEntry | None
    banned_notice: BannedAliasNotice | None
    equivalence_members: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_term": self.query_term,
            "normalized_term": self.normalized_term,
            "found": self.found,
            "canonical_name": self.canonical_name,
            "entry": self.entry.to_dict() if self.entry else None,
            "banned_notice": self.banned_notice.to_dict() if self.banned_notice else None,
            "equivalence_members": list(self.equivalence_members),
        }
