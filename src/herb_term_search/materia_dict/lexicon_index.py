"""顺序无关等价类归并并查集与药典代表元选取引擎（TRAP-22）。"""

from __future__ import annotations

from collections import defaultdict
from typing import Iterable

from herb_term_search.materia_dict.contracts import (
    AliasEquivalenceClass,
    BannedAliasNotice,
    MateriaEntry,
)


class DeterministicAliasUnionFind:
    """并查集归并饮片俗名等价类，按药典属性与编码确定唯一代表元（输入顺序无关）。"""

    def __init__(self) -> None:
        self._parent: dict[str, str] = {}
        self._entries: dict[str, MateriaEntry] = {}

    def _rank_key(self, term: str) -> tuple[int, str, str]:
        entry = self._entries.get(term)
        if entry is not None:
            flag = 0 if entry.is_pharmacopoeia else 1
            return (flag, entry.herb_code, entry.canonical_name)
        return (2, "~", term)

    def register_entry(self, entry: MateriaEntry) -> None:
        self._entries[entry.canonical_name] = entry
        self._ensure(entry.canonical_name)

    def _ensure(self, term: str) -> None:
        if term not in self._parent:
            self._parent[term] = term

    def find(self, term: str) -> str:
        self._ensure(term)
        root = term
        while self._parent[root] != root:
            root = self._parent[root]
        curr = term
        while self._parent[curr] != root:
            nxt = self._parent[curr]
            self._parent[curr] = root
            curr = nxt
        return root

    def union(self, term_a: str, term_b: str) -> str:
        if not term_a or not term_b:
            raise ValueError("Alias terms for equivalence union must be non-empty")
        root_a = self.find(term_a)
        root_b = self.find(term_b)
        if root_a == root_b:
            return root_a
        if self._rank_key(root_a) <= self._rank_key(root_b):
            self._parent[root_b] = root_a
            return root_a
        self._parent[root_a] = root_b
        return root_b

    def representative_of(self, term: str) -> str:
        if term not in self._parent:
            return term
        root = self.find(term)
        # 在同连通分量内重新按 _rank_key 取全局最优代表元，防止后注册 entry 影响归并结果
        members = [node for node in self._parent if self.find(node) == root]
        best = min(members, key=self._rank_key)
        for node in members:
            self._parent[node] = best
        return best

    def build_equivalence_classes(self) -> list[AliasEquivalenceClass]:
        groups: dict[str, list[str]] = defaultdict(list)
        for node in sorted(self._parent):
            groups[self.find(node)].append(node)
        classes: list[AliasEquivalenceClass] = []
        for members in groups.values():
            best = min(members, key=self._rank_key)
            for node in members:
                self._parent[node] = best
            entry = self._entries.get(best)
            classes.append(
                AliasEquivalenceClass(
                    representative=best,
                    herb_code=entry.herb_code if entry else "",
                    members=tuple(sorted(members)),
                )
            )
        classes.sort(key=lambda item: (item.herb_code or "~", item.representative))
        return classes


def revision_applies_to(introduced_in_revision: str, active_revision: str) -> bool:
    """判断禁用别名在指定词典版本下是否已生效。"""
    if not introduced_in_revision or introduced_in_revision == "ALL":
        return True
    if introduced_in_revision == active_revision:
        return True
    # 按版本年代号顺序判断继承生效（如 CP-2020-R1 发布的禁用规则在 CP-2025-R2 持续有效）
    return introduced_in_revision <= active_revision


class LexiconSearchIndex:
    """基于并查集代表元与禁用别称表的饮片内存检索索引。"""

    def __init__(
        self,
        entries: Iterable[MateriaEntry],
        edges: Iterable[tuple[str, str]],
        banned_notices: Iterable[BannedAliasNotice],
    ) -> None:
        self._uf = DeterministicAliasUnionFind()
        self._entries_by_name: dict[str, MateriaEntry] = {}
        for entry in entries:
            self._entries_by_name[entry.canonical_name] = entry
            self._uf.register_entry(entry)
        for term_a, term_b in edges:
            self._uf.union(term_a, term_b)
        self._classes = self._uf.build_equivalence_classes()
        self._member_to_class: dict[str, AliasEquivalenceClass] = {}
        for eq_cls in self._classes:
            for member in eq_cls.members:
                self._member_to_class[member] = eq_cls
        self._banned: dict[str, BannedAliasNotice] = {
            item.alias: item for item in banned_notices if item.active
        }

    def all_entries(self) -> list[MateriaEntry]:
        return sorted(self._entries_by_name.values(), key=lambda e: e.herb_code)

    def all_classes(self) -> list[AliasEquivalenceClass]:
        return list(self._classes)

    def all_known_terms(self) -> list[str]:
        return sorted(set(self._member_to_class.keys()) | set(self._banned.keys()))

    def get_banned_notice(self, term: str, active_revision: str) -> BannedAliasNotice | None:
        notice = self._banned.get(term)
        if notice is None:
            return None
        if not revision_applies_to(notice.introduced_in_revision, active_revision):
            return None
        return notice

    def active_banned_notices(self, active_revision: str) -> list[BannedAliasNotice]:
        return sorted(
            (
                notice
                for notice in self._banned.values()
                if revision_applies_to(notice.introduced_in_revision, active_revision)
            ),
            key=lambda item: item.alias,
        )

    def resolve_canonical(self, normalized_term: str) -> tuple[str | None, MateriaEntry | None, tuple[str, ...]]:
        eq_cls = self._member_to_class.get(normalized_term)
        if eq_cls is None:
            return None, None, ()
        rep = eq_cls.representative
        return rep, self._entries_by_name.get(rep), eq_cls.members
