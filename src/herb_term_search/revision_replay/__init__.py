"""M8 版本换版回放与旧单改判治理包。"""

from herb_term_search.dispense_audit.replay_engine import (
    HistoricalReplayEngine,
    StatusPolicyDecision,
    decide_rejudge_policy,
    verdict_changed,
)
from herb_term_search.revision_replay.service import RevisionReplayService

# 常见命名别名，便于不同调用习惯导入。
ReplayService = RevisionReplayService
RevisionReplayEngine = HistoricalReplayEngine

__all__ = [
    "RevisionReplayService",
    "ReplayService",
    "HistoricalReplayEngine",
    "RevisionReplayEngine",
    "StatusPolicyDecision",
    "decide_rejudge_policy",
    "verdict_changed",
]
