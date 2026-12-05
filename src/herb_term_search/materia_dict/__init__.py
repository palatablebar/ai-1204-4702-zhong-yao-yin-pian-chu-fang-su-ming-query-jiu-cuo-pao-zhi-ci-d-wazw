"""M2 药典正名与地方俗名等价类归并词典及禁用混淆别称表模块。"""

from herb_term_search.materia_dict.contracts import (
    AliasEquivalenceClass,
    BannedAliasNotice,
    MateriaEntry,
    TermLookupResult,
)
from herb_term_search.materia_dict.service import MateriaDictService

__all__ = [
    "AliasEquivalenceClass",
    "BannedAliasNotice",
    "MateriaDictService",
    "MateriaEntry",
    "TermLookupResult",
]
