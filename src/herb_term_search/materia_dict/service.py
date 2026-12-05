"""M2 药典正名与禁用别名词典服务门面。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from herb_term_search.core.pharmacopoeia_store import PharmacopoeiaStore, utc_now_iso
from herb_term_search.materia_dict.contracts import (
    AliasEquivalenceClass,
    BannedAliasNotice,
    MateriaEntry,
    TermLookupResult,
)
from herb_term_search.materia_dict.lexicon_index import (
    DeterministicAliasUnionFind,
    LexiconSearchIndex,
)
from herb_term_search.script_cleaner.service import ScriptCleanerService


class MateriaDictService:
    """持久化药典词典与地方俗名归并服务，写入变更自动传播版本指纹。"""

    def __init__(
        self,
        store: PharmacopoeiaStore,
        cleaner: ScriptCleanerService | None = None,
    ) -> None:
        self._store = store
        self._cleaner = cleaner or ScriptCleanerService()

    def load_catalog_file(self, catalog_path: str | Path) -> dict[str, int]:
        payload = json.loads(Path(catalog_path).read_text(encoding="utf-8"))
        entries = payload.get("entries", [])
        banned = payload.get("banned_aliases", [])
        inserted_entries = 0
        inserted_edges = 0
        inserted_banned = 0
        now_iso = utc_now_iso()

        with self._store.transaction() as conn:
            for item in entries:
                canonical = self._cleaner.normalize_term(item["canonical_name"])
                conn.execute(
                    """
                    INSERT OR REPLACE INTO materia_entries(
                        herb_code, canonical_name, latin_name, plant_part,
                        default_method, allowed_methods_json, min_grams, max_grams,
                        toxic_raw, is_pharmacopoeia
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                    """,
                    (
                        item["herb_code"],
                        canonical,
                        item.get("latin_name", ""),
                        item.get("plant_part", "root"),
                        item.get("default_method", "生"),
                        json.dumps(item.get("allowed_methods", ["生"]), ensure_ascii=False),
                        float(item.get("min_grams", 3.0)),
                        float(item.get("max_grams", 15.0)),
                        1 if item.get("toxic_raw", False) else 0,
                    ),
                )
                inserted_entries += 1
                for raw_alias in item.get("aliases", []):
                    norm_alias = self._cleaner.normalize_term(raw_alias)
                    if not norm_alias or norm_alias == canonical:
                        continue
                    a, b = sorted((canonical, norm_alias))
                    cur = conn.execute(
                        """
                        INSERT OR IGNORE INTO alias_edges(term_a, term_b, source_tag, created_at)
                        VALUES (?, ?, 'catalog', ?)
                        """,
                        (a, b, now_iso),
                    )
                    inserted_edges += cur.rowcount

            for ban in banned:
                norm_alias = self._cleaner.normalize_term(ban["alias"])
                conn.execute(
                    """
                    INSERT OR REPLACE INTO banned_aliases(
                        alias, reason, risk_level, notice_id,
                        suggested_canonical, introduced_in_revision, active, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 1, ?)
                    """,
                    (
                        norm_alias,
                        ban["reason"],
                        ban.get("risk_level", "CRITICAL"),
                        ban.get("notice_id", ""),
                        self._cleaner.normalize_term(ban.get("suggested_canonical", "")),
                        ban.get("introduced_in_revision", "ALL"),
                        now_iso,
                    ),
                )
                inserted_banned += 1

            self._store.bump_state_generation(conn)

        return {
            "entries": inserted_entries,
            "alias_edges": inserted_edges,
            "banned_aliases": inserted_banned,
        }

    def register_alias_pair(self, term_a: str, term_b: str, source_tag: str = "manual") -> str:
        norm_a = self._cleaner.normalize_term(term_a)
        norm_b = self._cleaner.normalize_term(term_b)
        if not norm_a or not norm_b:
            raise ValueError("Alias terms cannot be empty after normalization")
        left, right = sorted((norm_a, norm_b))
        with self._store.transaction() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO alias_edges(term_a, term_b, source_tag, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (left, right, source_tag, utc_now_iso()),
            )
            _, fingerprint, _ = self._store.bump_state_generation(conn)
        return fingerprint

    def upsert_banned_alias(self, notice: BannedAliasNotice) -> tuple[int, str, int]:
        norm_alias = self._cleaner.normalize_term(notice.alias)
        norm_suggested = self._cleaner.normalize_term(notice.suggested_canonical) if notice.suggested_canonical else ""
        with self._store.transaction() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO banned_aliases(
                    alias, reason, risk_level, notice_id,
                    suggested_canonical, introduced_in_revision, active, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    norm_alias,
                    notice.reason,
                    notice.risk_level,
                    notice.notice_id,
                    norm_suggested,
                    notice.introduced_in_revision,
                    1 if notice.active else 0,
                    utc_now_iso(),
                ),
            )
            return self._store.bump_state_generation(conn)

    def _build_index(self) -> LexiconSearchIndex:
        with self._store.transaction() as conn:
            entry_rows = conn.execute("SELECT * FROM materia_entries ORDER BY herb_code ASC").fetchall()
            edge_rows = conn.execute("SELECT term_a, term_b FROM alias_edges").fetchall()
            ban_rows = conn.execute("SELECT * FROM banned_aliases WHERE active = 1").fetchall()

        entries = [
            MateriaEntry(
                herb_code=row["herb_code"],
                canonical_name=row["canonical_name"],
                latin_name=row["latin_name"],
                plant_part=row["plant_part"],
                default_method=row["default_method"],
                allowed_methods=tuple(json.loads(row["allowed_methods_json"])),
                min_grams=float(row["min_grams"]),
                max_grams=float(row["max_grams"]),
                toxic_raw=bool(row["toxic_raw"]),
                is_pharmacopoeia=bool(row["is_pharmacopoeia"]),
            )
            for row in entry_rows
        ]
        edges = [(row["term_a"], row["term_b"]) for row in edge_rows]
        bans = [
            BannedAliasNotice(
                alias=row["alias"],
                reason=row["reason"],
                risk_level=row["risk_level"],
                notice_id=row["notice_id"],
                suggested_canonical=row["suggested_canonical"],
                introduced_in_revision=row["introduced_in_revision"],
                active=bool(row["active"]),
            )
            for row in ban_rows
        ]
        return LexiconSearchIndex(entries=entries, edges=edges, banned_notices=bans)

    def lookup(self, term: str, active_revision: str | None = None) -> TermLookupResult:
        rev = active_revision or self._store.get_state_snapshot().active_revision_id
        normalized = self._cleaner.normalize_term(term)
        index = self._build_index()
        banned = index.get_banned_notice(normalized, rev)
        canonical, entry, members = index.resolve_canonical(normalized)
        found = canonical is not None or banned is not None
        return TermLookupResult(
            query_term=term,
            normalized_term=normalized,
            found=found,
            canonical_name=canonical,
            entry=entry,
            banned_notice=banned,
            equivalence_members=members,
        )

    def list_entries(self) -> list[MateriaEntry]:
        return self._build_index().all_entries()

    def list_equivalence_classes(self) -> list[AliasEquivalenceClass]:
        return self._build_index().all_classes()

    def list_banned_aliases(self, active_revision: str | None = None) -> list[BannedAliasNotice]:
        rev = active_revision or self._store.get_state_snapshot().active_revision_id
        return self._build_index().active_banned_notices(rev)

    def list_known_terms(self) -> list[str]:
        return self._build_index().all_known_terms()

    def merge_aliases_in_memory(
        self,
        entries: list[MateriaEntry],
        alias_pairs: list[tuple[str, str]],
    ) -> list[AliasEquivalenceClass]:
        uf = DeterministicAliasUnionFind()
        for entry in entries:
            uf.register_entry(entry)
        for left, right in alias_pairs:
            uf.union(self._cleaner.normalize_term(left), self._cleaner.normalize_term(right))
        return uf.build_equivalence_classes()
