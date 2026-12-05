"""M3 词典换版生效时间窗服务门面。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from herb_term_search.core.pharmacopoeia_store import PharmacopoeiaStore, utc_now_iso
from herb_term_search.release_window.contracts import (
    RevisionActivationReport,
    RevisionOverlapConflict,
    RevisionWindow,
    WindowResolution,
)
from herb_term_search.release_window.window_scheduler import (
    HalfOpenWindowScheduler,
    format_iso_utc,
    intervals_overlap,
    validate_half_open_window,
)


class ReleaseWindowService:
    """持久化词典版本时间窗调度与激活世代切换服务。"""

    def __init__(self, store: PharmacopoeiaStore) -> None:
        self._store = store
        self._scheduler = HalfOpenWindowScheduler()

    def register_revision(self, window: RevisionWindow) -> list[RevisionOverlapConflict]:
        validate_half_open_window(window)
        now_iso = utc_now_iso()
        with self._store.transaction() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO dictionary_revisions(
                    revision_id, title, effective_from, effective_to,
                    status, is_active, conflict_flag, summary, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (
                    window.revision_id,
                    window.title,
                    window.effective_from,
                    window.effective_to,
                    window.status,
                    1 if window.is_active else 0,
                    window.summary,
                    now_iso,
                ),
            )
            if window.is_active:
                conn.execute(
                    "UPDATE dictionary_revisions SET is_active = 0 WHERE revision_id != ?",
                    (window.revision_id,),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO state_meta(meta_key, meta_value) VALUES ('active_revision_id', ?)",
                    (window.revision_id,),
                )
            all_windows = self._load_windows_in_conn(conn)
            conflicts = self._scheduler.detect_overlaps(all_windows, include_drafts=False)
            conflicted_ids = {
                rid
                for conflict in conflicts
                for rid in (conflict.revision_a, conflict.revision_b)
            }
            conn.execute("UPDATE dictionary_revisions SET conflict_flag = 0")
            for rid in conflicted_ids:
                conn.execute(
                    "UPDATE dictionary_revisions SET conflict_flag = 1 WHERE revision_id = ?",
                    (rid,),
                )
            self._store.bump_state_generation(conn)
        return conflicts

    def load_schedule_file(self, schedule_path: str | Path) -> dict[str, Any]:
        payload = json.loads(Path(schedule_path).read_text(encoding="utf-8"))
        registered: list[str] = []
        banned_registered = 0
        now_iso = utc_now_iso()

        for rev in payload.get("revisions", []):
            win = RevisionWindow(
                revision_id=rev["revision_id"],
                title=rev["title"],
                effective_from=rev["effective_from"],
                effective_to=rev.get("effective_to"),
                status=rev.get("status", "SCHEDULED"),
                is_active=(rev.get("status") == "ACTIVE"),
                summary=rev.get("summary", ""),
            )
            self.register_revision(win)
            registered.append(win.revision_id)

            new_bans = rev.get("new_banned_aliases", [])
            if new_bans:
                with self._store.transaction() as conn:
                    for ban in new_bans:
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO banned_aliases(
                                alias, reason, risk_level, notice_id,
                                suggested_canonical, introduced_in_revision, active, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, 1, ?)
                            """,
                            (
                                ban["alias"].strip(),
                                ban["reason"],
                                ban.get("risk_level", "HIGH"),
                                ban.get("notice_id", ""),
                                ban.get("suggested_canonical", ""),
                                ban.get("introduced_in_revision", win.revision_id),
                                now_iso,
                            ),
                        )
                        banned_registered += 1
                    self._store.bump_state_generation(conn)

        conflicts = self.check_overlaps(include_drafts=True)
        return {
            "registered_revisions": registered,
            "banned_notices_loaded": banned_registered,
            "draft_and_active_conflicts": [c.to_dict() for c in conflicts],
        }

    def _load_windows_in_conn(self, conn: Any) -> list[RevisionWindow]:
        rows = conn.execute(
            """
            SELECT revision_id, title, effective_from, effective_to,
                   status, is_active, conflict_flag, summary
            FROM dictionary_revisions
            ORDER BY effective_from ASC, revision_id ASC
            """
        ).fetchall()
        return [
            RevisionWindow(
                revision_id=row["revision_id"],
                title=row["title"],
                effective_from=row["effective_from"],
                effective_to=row["effective_to"],
                status=row["status"],
                is_active=bool(row["is_active"]),
                conflict_flag=bool(row["conflict_flag"]),
                summary=row["summary"],
            )
            for row in rows
        ]

    def list_revisions(self) -> list[RevisionWindow]:
        with self._store.transaction() as conn:
            return self._load_windows_in_conn(conn)

    def get_active_revision_id(self) -> str:
        return self._store.get_state_snapshot().active_revision_id

    def check_overlaps(self, include_drafts: bool = False) -> list[RevisionOverlapConflict]:
        return self._scheduler.detect_overlaps(self.list_revisions(), include_drafts=include_drafts)

    def get_revision_window(self, revision_id: str) -> RevisionWindow | None:
        """按版号取回已注册的时间窗；未注册返回 ``None``。"""
        for window in self.list_revisions():
            if window.revision_id == revision_id:
                return window
        return None

    def find_window_overlap(
        self,
        revision_a: str,
        revision_b: str,
        conflict_code: str = "OVERLAP_CONFLICT",
    ) -> RevisionOverlapConflict | None:
        """裁决两个已注册版本的半开时间窗是否重叠；重叠时返回结构化冲突，否则返回 ``None``。

        相邻半开区间（如 ``[..., T)`` 与 ``[T, ...)``）在边界 T 精确相接，
        不算重叠（TRAP-25）。任一版本未注册时返回 ``None``（由调用方按未知版本处理）。
        """
        windows = {w.revision_id: w for w in self.list_revisions()}
        window_a = windows.get(revision_a)
        window_b = windows.get(revision_b)
        if window_a is None or window_b is None:
            return None
        start_a, end_a = validate_half_open_window(window_a)
        start_b, end_b = validate_half_open_window(window_b)
        overlapped, overlap_start, overlap_end = intervals_overlap(
            start_a, end_a, start_b, end_b
        )
        if not overlapped or overlap_start is None:
            return None
        return RevisionOverlapConflict(
            revision_a=revision_a,
            revision_b=revision_b,
            overlap_start=format_iso_utc(overlap_start),
            overlap_end=format_iso_utc(overlap_end) if overlap_end is not None else None,
            conflict_code=conflict_code,
        )

    def resolve_for_timestamp(
        self,
        query_timestamp: str,
        include_drafts: bool = False,
    ) -> WindowResolution:
        return self._scheduler.resolve_at_timestamp(
            self.list_revisions(),
            query_timestamp=query_timestamp,
            include_drafts=include_drafts,
        )

    def activate_revision(
        self,
        revision_id: str,
        allow_draft: bool = False,
    ) -> RevisionActivationReport:
        windows = {w.revision_id: w for w in self.list_revisions()}
        if revision_id not in windows:
            raise KeyError(f"Unknown dictionary revision: {revision_id}")
        target = windows[revision_id]
        if target.status == "DRAFT" and not allow_draft:
            raise ValueError(f"Cannot activate DRAFT revision without allow_draft=True: {revision_id}")

        previous = self.get_active_revision_id()
        gen_seq, fingerprint, invalidated_rows = self._store.set_active_revision(revision_id)
        conflicts = tuple(self.check_overlaps(include_drafts=False))
        return RevisionActivationReport(
            previous_revision_id=previous,
            active_revision_id=revision_id,
            generation_seq=gen_seq,
            state_fingerprint=fingerprint,
            invalidated_cache_rows=invalidated_rows,
            overlap_conflicts=conflicts,
        )
