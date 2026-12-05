"""SQLite WAL 持久化存储：管理饮片词典、换版时间窗、禁用别名、规则缓存与审计单。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class StateSnapshot:
    active_revision_id: str
    generation_seq: int
    state_fingerprint: str
    banned_alias_count: int
    rule_count: int
    entry_count: int


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS dictionary_revisions (
    revision_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    effective_from TEXT NOT NULL,
    effective_to TEXT,
    status TEXT NOT NULL DEFAULT 'SCHEDULED',
    is_active INTEGER NOT NULL DEFAULT 0,
    conflict_flag INTEGER NOT NULL DEFAULT 0,
    summary TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS materia_entries (
    herb_code TEXT PRIMARY KEY,
    canonical_name TEXT NOT NULL UNIQUE,
    latin_name TEXT NOT NULL DEFAULT '',
    plant_part TEXT NOT NULL DEFAULT 'root',
    default_method TEXT NOT NULL DEFAULT '生',
    allowed_methods_json TEXT NOT NULL DEFAULT '["生"]',
    min_grams REAL NOT NULL DEFAULT 3.0,
    max_grams REAL NOT NULL DEFAULT 15.0,
    toxic_raw INTEGER NOT NULL DEFAULT 0,
    is_pharmacopoeia INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS alias_edges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    term_a TEXT NOT NULL,
    term_b TEXT NOT NULL,
    source_tag TEXT NOT NULL DEFAULT 'catalog',
    created_at TEXT NOT NULL,
    UNIQUE(term_a, term_b)
);

CREATE TABLE IF NOT EXISTS banned_aliases (
    alias TEXT PRIMARY KEY,
    reason TEXT NOT NULL,
    risk_level TEXT NOT NULL DEFAULT 'CRITICAL',
    notice_id TEXT NOT NULL DEFAULT '',
    suggested_canonical TEXT NOT NULL DEFAULT '',
    introduced_in_revision TEXT NOT NULL DEFAULT 'ALL',
    active INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS conflict_rules (
    rule_id TEXT PRIMARY KEY,
    tier TEXT NOT NULL,
    priority INTEGER NOT NULL,
    match_term TEXT NOT NULL,
    match_method TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL,
    target_canonical TEXT NOT NULL DEFAULT '',
    target_method TEXT NOT NULL DEFAULT '',
    revision_scope TEXT NOT NULL DEFAULT 'ALL',
    reason TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS state_meta (
    meta_key TEXT PRIMARY KEY,
    meta_value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rewrite_cache (
    cache_key TEXT PRIMARY KEY,
    query_hash TEXT NOT NULL,
    revision_id TEXT NOT NULL,
    state_fingerprint TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'VALID',
    created_at TEXT NOT NULL,
    invalidated_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_rewrite_cache_query
    ON rewrite_cache(query_hash, status);

CREATE TABLE IF NOT EXISTS dispense_audits (
    ticket_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    raw_query TEXT NOT NULL,
    cleaned_query TEXT NOT NULL,
    orig_span_json TEXT NOT NULL,
    canonical_herb TEXT,
    processing_method TEXT,
    dosage_grams REAL,
    route_status TEXT NOT NULL,
    intercepted_flag INTEGER NOT NULL DEFAULT 0,
    revision_id TEXT NOT NULL,
    state_fingerprint TEXT NOT NULL,
    conflict_count INTEGER NOT NULL DEFAULT 0,
    cache_status TEXT NOT NULL DEFAULT 'CACHE_MISS',
    document_status TEXT NOT NULL DEFAULT 'AUDITED',
    rejudge_state TEXT NOT NULL DEFAULT 'ORIGINAL',
    current_verdict_json TEXT,
    payload_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_dispense_audits_rev
    ON dispense_audits(revision_id, intercepted_flag);

-- 注：单据状态索引在列迁移完成后创建（见 _init_db），以兼容旧库 ALTER 补列。

-- 审方存证：回放归因、状态流转、旧单改判与换版闸门的不可变证据流水（只追加）。
CREATE TABLE IF NOT EXISTS audit_evidence (
    evidence_id TEXT PRIMARY KEY,
    ticket_id TEXT NOT NULL DEFAULT '',
    evidence_type TEXT NOT NULL,
    revision_id TEXT NOT NULL DEFAULT '',
    candidate_revision_id TEXT NOT NULL DEFAULT '',
    attribution_status TEXT NOT NULL DEFAULT '',
    policy_decision TEXT NOT NULL DEFAULT '',
    from_route_status TEXT NOT NULL DEFAULT '',
    to_route_status TEXT NOT NULL DEFAULT '',
    from_canonical TEXT NOT NULL DEFAULT '',
    to_canonical TEXT NOT NULL DEFAULT '',
    reason_code TEXT NOT NULL DEFAULT '',
    reason_message TEXT NOT NULL DEFAULT '',
    generation_seq INTEGER NOT NULL DEFAULT 0,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audit_evidence_ticket
    ON audit_evidence(ticket_id, evidence_type);

CREATE INDEX IF NOT EXISTS idx_audit_evidence_type
    ON audit_evidence(evidence_type, created_at);
"""

# 旧版本数据库的增量列迁移（CREATE TABLE IF NOT EXISTS 不会为已存在的表补列）。
_DISPENSE_AUDIT_EXTRA_COLUMNS: tuple[tuple[str, str], ...] = (
    ("document_status", "TEXT NOT NULL DEFAULT 'AUDITED'"),
    ("rejudge_state", "TEXT NOT NULL DEFAULT 'ORIGINAL'"),
    ("current_verdict_json", "TEXT"),
)


class PharmacopoeiaStore:
    """线程安全的 SQLite WAL 状态仓库，支撑跨模块词典换版与缓存失效传播。"""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = self._connect()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _init_db(self) -> None:
        with self.transaction() as conn:
            conn.executescript(SCHEMA_SQL)
            self._migrate_dispense_audit_columns(conn)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_dispense_audits_doc_status "
                "ON dispense_audits(document_status)"
            )
            existing = conn.execute(
                "SELECT meta_value FROM state_meta WHERE meta_key = 'generation_seq'"
            ).fetchone()
            if existing is None:
                conn.execute(
                    "INSERT INTO state_meta(meta_key, meta_value) VALUES (?, ?)",
                    ("generation_seq", "1"),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO state_meta(meta_key, meta_value) VALUES (?, ?)",
                    ("active_revision_id", "CP-2020-R1"),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO state_meta(meta_key, meta_value) VALUES (?, ?)",
                    ("state_fingerprint", "init-gen-1"),
                )

    def _migrate_dispense_audit_columns(self, conn: sqlite3.Connection) -> None:
        """为旧库的 dispense_audits 补充单据状态/改判列（幂等）。"""
        present = {
            str(row["name"])
            for row in conn.execute("PRAGMA table_info(dispense_audits)").fetchall()
        }
        for column, declaration in _DISPENSE_AUDIT_EXTRA_COLUMNS:
            if column not in present:
                conn.execute(
                    f"ALTER TABLE dispense_audits ADD COLUMN {column} {declaration}"
                )

    def get_journal_mode(self) -> str:
        with self.transaction() as conn:
            row = conn.execute("PRAGMA journal_mode;").fetchone()
            return str(row[0]) if row else ""

    def compute_state_fingerprint(self, conn: sqlite3.Connection) -> str:
        rev_row = conn.execute(
            "SELECT meta_value FROM state_meta WHERE meta_key = 'active_revision_id'"
        ).fetchone()
        active_rev = str(rev_row["meta_value"]) if rev_row else "CP-2020-R1"
        banned_rows = conn.execute(
            """
            SELECT alias, risk_level, notice_id, introduced_in_revision, active
            FROM banned_aliases
            ORDER BY alias ASC
            """
        ).fetchall()
        rule_rows = conn.execute(
            """
            SELECT rule_id, tier, priority, match_term, match_method, action,
                   target_canonical, target_method, revision_scope, enabled
            FROM conflict_rules
            ORDER BY rule_id ASC
            """
        ).fetchall()
        alias_rows = conn.execute(
            "SELECT term_a, term_b FROM alias_edges ORDER BY term_a ASC, term_b ASC"
        ).fetchall()
        entry_rows = conn.execute(
            """
            SELECT herb_code, canonical_name, default_method, allowed_methods_json, toxic_raw
            FROM materia_entries
            ORDER BY herb_code ASC
            """
        ).fetchall()
        material = {
            "active_revision_id": active_rev,
            "banned": [dict(r) for r in banned_rows],
            "rules": [dict(r) for r in rule_rows],
            "aliases": [[r["term_a"], r["term_b"]] for r in alias_rows],
            "entries": [dict(r) for r in entry_rows],
        }
        digest = hashlib.sha256(
            json.dumps(material, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()[:24]
        return f"{active_rev}:{digest}"

    def bump_state_generation(self, conn: sqlite3.Connection) -> tuple[int, str, int]:
        seq_row = conn.execute(
            "SELECT meta_value FROM state_meta WHERE meta_key = 'generation_seq'"
        ).fetchone()
        next_seq = (int(seq_row["meta_value"]) if seq_row else 0) + 1
        fingerprint = self.compute_state_fingerprint(conn)
        conn.execute(
            "INSERT OR REPLACE INTO state_meta(meta_key, meta_value) VALUES ('generation_seq', ?)",
            (str(next_seq),),
        )
        conn.execute(
            "INSERT OR REPLACE INTO state_meta(meta_key, meta_value) VALUES ('state_fingerprint', ?)",
            (fingerprint,),
        )
        now_iso = utc_now_iso()
        cur = conn.execute(
            """
            UPDATE rewrite_cache
            SET status = 'INVALIDATED', invalidated_at = ?
            WHERE status = 'VALID' AND state_fingerprint != ?
            """,
            (now_iso, fingerprint),
        )
        return next_seq, fingerprint, cur.rowcount

    def get_state_snapshot(self) -> StateSnapshot:
        with self.transaction() as conn:
            meta = {
                row["meta_key"]: row["meta_value"]
                for row in conn.execute("SELECT meta_key, meta_value FROM state_meta").fetchall()
            }
            banned_cnt = conn.execute(
                "SELECT COUNT(*) AS cnt FROM banned_aliases WHERE active = 1"
            ).fetchone()["cnt"]
            rule_cnt = conn.execute(
                "SELECT COUNT(*) AS cnt FROM conflict_rules WHERE enabled = 1"
            ).fetchone()["cnt"]
            entry_cnt = conn.execute(
                "SELECT COUNT(*) AS cnt FROM materia_entries"
            ).fetchone()["cnt"]
            return StateSnapshot(
                active_revision_id=meta.get("active_revision_id", "CP-2020-R1"),
                generation_seq=int(meta.get("generation_seq", "1")),
                state_fingerprint=meta.get("state_fingerprint", "init-gen-1"),
                banned_alias_count=int(banned_cnt),
                rule_count=int(rule_cnt),
                entry_count=int(entry_cnt),
            )

    def set_active_revision(self, revision_id: str) -> tuple[int, str, int]:
        with self.transaction() as conn:
            conn.execute("UPDATE dictionary_revisions SET is_active = 0")
            conn.execute(
                """
                UPDATE dictionary_revisions
                SET is_active = 1, status = 'ACTIVE', updated_at = ?
                WHERE revision_id = ?
                """,
                (utc_now_iso(), revision_id),
            )
            conn.execute(
                "INSERT OR REPLACE INTO state_meta(meta_key, meta_value) VALUES ('active_revision_id', ?)",
                (revision_id,),
            )
            return self.bump_state_generation(conn)

    def get_cache_entry(self, query_hash: str, state_fingerprint: str) -> dict[str, Any] | None:
        cache_key = f"{query_hash}:{state_fingerprint}"
        with self.transaction() as conn:
            row = conn.execute(
                """
                SELECT payload_json, status
                FROM rewrite_cache
                WHERE cache_key = ? AND status = 'VALID'
                """,
                (cache_key,),
            ).fetchone()
            if row is None:
                return None
            return json.loads(row["payload_json"])

    def has_invalidated_cache(self, query_hash: str) -> bool:
        with self.transaction() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM rewrite_cache
                WHERE query_hash = ? AND status = 'INVALIDATED'
                """,
                (query_hash,),
            ).fetchone()
            return bool(row and row["cnt"] > 0)

    def put_cache_entry(
        self,
        query_hash: str,
        revision_id: str,
        state_fingerprint: str,
        payload: dict[str, Any],
    ) -> str:
        cache_key = f"{query_hash}:{state_fingerprint}"
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO rewrite_cache(
                    cache_key, query_hash, revision_id, state_fingerprint,
                    payload_json, status, created_at, invalidated_at
                ) VALUES (?, ?, ?, ?, ?, 'VALID', ?, NULL)
                """,
                (
                    cache_key,
                    query_hash,
                    revision_id,
                    state_fingerprint,
                    json.dumps(payload, ensure_ascii=False),
                    utc_now_iso(),
                ),
            )
        return cache_key

    def count_cache_rows(self) -> dict[str, int]:
        with self.transaction() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM rewrite_cache GROUP BY status"
            ).fetchall()
            counts = {"VALID": 0, "INVALIDATED": 0}
            for row in rows:
                counts[str(row["status"])] = int(row["cnt"])
            return counts
