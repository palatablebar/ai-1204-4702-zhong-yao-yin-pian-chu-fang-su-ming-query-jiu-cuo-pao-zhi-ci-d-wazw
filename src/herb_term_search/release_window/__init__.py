"""M3 炮制词典换版生效半开时间窗裁决、重叠冲突标记与激活世代切换模块。"""

from herb_term_search.release_window.contracts import (
    RevisionActivationReport,
    RevisionOverlapConflict,
    RevisionWindow,
    WindowResolution,
)
from herb_term_search.release_window.service import ReleaseWindowService

__all__ = [
    "ReleaseWindowService",
    "RevisionActivationReport",
    "RevisionOverlapConflict",
    "RevisionWindow",
    "WindowResolution",
]
