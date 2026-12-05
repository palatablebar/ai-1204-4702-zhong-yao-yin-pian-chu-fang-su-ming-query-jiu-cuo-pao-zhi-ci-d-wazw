"""炮制词典半开生效时间窗 [effective_from, effective_to) 裁决与重叠检测引擎（TRAP-25）。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Iterable

from herb_term_search.core.revision_version import revision_sort_key
from herb_term_search.release_window.contracts import (
    RevisionOverlapConflict,
    RevisionWindow,
    WindowResolution,
)


def parse_iso_utc(timestamp: str) -> datetime:
    cleaned = timestamp.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def format_iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def validate_half_open_window(window: RevisionWindow) -> tuple[datetime, datetime | None]:
    start_dt = parse_iso_utc(window.effective_from)
    end_dt = parse_iso_utc(window.effective_to) if window.effective_to else None
    if end_dt is not None and end_dt <= start_dt:
        raise ValueError(
            f"Half-open window invalid for {window.revision_id}: "
            f"effective_to ({window.effective_to}) must be strictly greater than effective_from ({window.effective_from})"
        )
    return start_dt, end_dt


def timestamp_in_half_open(
    query_dt: datetime,
    start_dt: datetime,
    end_dt: datetime | None,
) -> bool:
    """严格半开区间判断：effective_from <= query_dt < effective_to。"""
    if query_dt < start_dt:
        return False
    if end_dt is not None and query_dt >= end_dt:
        return False
    return True


def intervals_overlap(
    start_a: datetime,
    end_a: datetime | None,
    start_b: datetime,
    end_b: datetime | None,
) -> tuple[bool, datetime | None, datetime | None]:
    """判断两个半开时间窗 [start_a, end_a) 与 [start_b, end_b) 是否重叠。"""
    a_before_b_end = end_b is None or start_a < end_b
    b_before_a_end = end_a is None or start_b < end_a
    if not (a_before_b_end and b_before_a_end):
        return False, None, None
    ov_start = max(start_a, start_b)
    if end_a is None and end_b is None:
        ov_end = None
    elif end_a is None:
        ov_end = end_b
    elif end_b is None:
        ov_end = end_a
    else:
        ov_end = min(end_a, end_b)
    return True, ov_start, ov_end


class HalfOpenWindowScheduler:
    """半开时间窗调度裁决器，支持重叠冲突检测与精确边界版本解析。"""

    def detect_overlaps(
        self,
        windows: Iterable[RevisionWindow],
        include_drafts: bool = False,
    ) -> list[RevisionOverlapConflict]:
        candidates = [
            w
            for w in windows
            if include_drafts or w.status not in {"DRAFT", "RETIRED", "CANCELLED"}
        ]
        parsed: list[tuple[RevisionWindow, datetime, datetime | None]] = []
        for win in sorted(
            candidates,
            key=lambda item: (parse_iso_utc(item.effective_from), revision_sort_key(item.revision_id)),
        ):
            s_dt, e_dt = validate_half_open_window(win)
            parsed.append((win, s_dt, e_dt))

        conflicts: list[RevisionOverlapConflict] = []
        for i in range(len(parsed)):
            win_a, sa, ea = parsed[i]
            for j in range(i + 1, len(parsed)):
                win_b, sb, eb = parsed[j]
                overlapped, ov_s, ov_e = intervals_overlap(sa, ea, sb, eb)
                if overlapped and ov_s is not None:
                    conflicts.append(
                        RevisionOverlapConflict(
                            revision_a=win_a.revision_id,
                            revision_b=win_b.revision_id,
                            overlap_start=format_iso_utc(ov_s),
                            overlap_end=format_iso_utc(ov_e) if ov_e is not None else None,
                            conflict_code="OVERLAP_CONFLICT",
                        )
                    )
        return conflicts

    def resolve_at_timestamp(
        self,
        windows: Iterable[RevisionWindow],
        query_timestamp: str,
        include_drafts: bool = False,
    ) -> WindowResolution:
        query_dt = parse_iso_utc(query_timestamp)
        eligible = [
            w
            for w in windows
            if include_drafts or w.status not in {"DRAFT", "RETIRED", "CANCELLED"}
        ]
        matched: list[RevisionWindow] = []
        for win in sorted(
            eligible,
            key=lambda item: (parse_iso_utc(item.effective_from), revision_sort_key(item.revision_id)),
        ):
            s_dt, e_dt = validate_half_open_window(win)
            if timestamp_in_half_open(query_dt, s_dt, e_dt):
                matched.append(win)

        if not matched:
            return WindowResolution(
                query_timestamp=format_iso_utc(query_dt),
                resolved_revision_id=None,
                status="NO_EFFECTIVE_REVISION",
                matched_revisions=(),
                conflicts=(),
            )

        if len(matched) == 1:
            return WindowResolution(
                query_timestamp=format_iso_utc(query_dt),
                resolved_revision_id=matched[0].revision_id,
                status="RESOLVED",
                matched_revisions=(matched[0].revision_id,),
                conflicts=(),
            )

        conflicts = tuple(self.detect_overlaps(matched, include_drafts=True))
        # 发生重叠冲突时，确定性选择最新生效起始时间、且语义版号更新的版本（R10 晚于 R2），
        # 同时标出 OVERLAP_CONFLICT。
        matched.sort(
            key=lambda item: (
                parse_iso_utc(item.effective_from),
                revision_sort_key(item.revision_id),
            ),
            reverse=True,
        )
        return WindowResolution(
            query_timestamp=format_iso_utc(query_dt),
            resolved_revision_id=matched[0].revision_id,
            status="OVERLAP_CONFLICT",
            matched_revisions=tuple(w.revision_id for w in matched),
            conflicts=conflicts,
        )
