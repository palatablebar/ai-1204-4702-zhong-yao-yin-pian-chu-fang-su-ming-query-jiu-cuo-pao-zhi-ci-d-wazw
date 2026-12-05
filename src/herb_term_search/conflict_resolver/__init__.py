"""M5 多条俗名映射/炮制禁忌规则显式优先级裁决与冲突归因模块。"""

from herb_term_search.conflict_resolver.contracts import (
    ConflictAttribution,
    ConflictResolutionResult,
    DispenseConflictRule,
)
from herb_term_search.conflict_resolver.service import ConflictResolverService

__all__ = [
    "ConflictAttribution",
    "ConflictResolutionResult",
    "ConflictResolverService",
    "DispenseConflictRule",
]
