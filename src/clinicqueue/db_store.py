"""社区康复理疗候补重排 SQLite WAL 持久化存储层。"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Dict, Optional, Tuple

DEFAULT_CLN_DB_REL = Path("data/clinicqueue_ledger.sqlite3")
CLN_EDITION_SLOTS: Tuple[str, ...] = ("lexicon", "catalog", "restriction", "telemetry")


def resolve_cln_db_path(explicit_path: Optional[str] = None) -> Path:
    """按参数与环境变量 CLINICQUEUE_DB_PATH 解析 SQLite 数据库文件路径。"""
    raw_path = explicit_path or os.environ.get("CLINICQUEUE_DB_PATH", "").strip()
    if raw_path:
        return Path(raw_path).expanduser()
    return DEFAULT_CLN_DB_REL


def _build_cln_schema_statements() -> Tuple[str, ...]:
    """构造社区康复理疗候补重排所需的 9 张业务与版本台账表 DDL。"""
    return (
        """
        CREATE TABLE IF NOT EXISTS cln_edition_ledger (
            cln_domain_slot TEXT PRIMARY KEY,
            cln_generation INTEGER NOT NULL,
            cln_updated_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS cln_lexicon_rules (
            cln_rule_id TEXT PRIMARY KEY,
            cln_alias_src TEXT NOT NULL,
            cln_canon_dst TEXT NOT NULL,
            cln_rule_prio INTEGER NOT NULL,
            cln_equiv_grp TEXT NOT NULL,
            cln_eff_start TEXT NOT NULL,
            cln_eff_end TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS cln_active_sessions (
            slot_id TEXT PRIMARY KEY,
            session_title TEXT NOT NULL,
            therapist_group TEXT NOT NULL,
            session_code TEXT NOT NULL,
            session_tags_json TEXT NOT NULL,
            completion_rate REAL NOT NULL,
            cln_base_score REAL NOT NULL,
            session_exp_pos INTEGER NOT NULL,
            session_is_new INTEGER NOT NULL,
            cln_win_start TEXT NOT NULL,
            cln_win_end TEXT NOT NULL,
            session_meta_json TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS cln_staged_sessions (
            cln_batch_id TEXT NOT NULL,
            slot_id TEXT NOT NULL,
            cln_snapshot_json TEXT NOT NULL,
            cln_updated_at TEXT NOT NULL,
            PRIMARY KEY (cln_batch_id, slot_id)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS cln_catalog_snapshots (
            cln_generation INTEGER PRIMARY KEY,
            cln_source_action TEXT NOT NULL,
            cln_updated_at TEXT NOT NULL,
            cln_snapshot_json TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS cln_restriction_rules (
            slot_id TEXT NOT NULL,
            cln_block_reason TEXT NOT NULL,
            cln_win_start TEXT NOT NULL,
            cln_win_end TEXT NOT NULL,
            cln_is_blocked INTEGER NOT NULL,
            PRIMARY KEY (slot_id, cln_win_start)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS cln_telemetry_feed (
            slot_id TEXT NOT NULL,
            cln_obs_val REAL NOT NULL,
            cln_obs_unit TEXT NOT NULL,
            cln_schema_ver TEXT NOT NULL,
            cln_sampled_at TEXT NOT NULL,
            cln_arrived_at TEXT NOT NULL,
            cln_exp_arm TEXT NOT NULL,
            cln_arm_impr INTEGER NOT NULL,
            cln_arm_fail INTEGER NOT NULL,
            cln_layer TEXT NOT NULL DEFAULT ''
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS cln_issued_receipts (
            cln_receipt_id TEXT PRIMARY KEY,
            cln_issued_at TEXT NOT NULL,
            cln_query_text TEXT NOT NULL,
            cln_outcome_code TEXT NOT NULL,
            cln_editions_json TEXT NOT NULL,
            cln_edition_digest TEXT NOT NULL,
            cln_result_ids_json TEXT NOT NULL,
            cln_feedback_cnt INTEGER NOT NULL DEFAULT 0,
            cln_experiment_json TEXT NOT NULL DEFAULT '{}'
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS cln_runtime_state (
            cln_state_key TEXT PRIMARY KEY,
            cln_state_json TEXT NOT NULL,
            cln_updated_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_cln_tel_item ON cln_telemetry_feed (slot_id, cln_sampled_at)",
        "CREATE INDEX IF NOT EXISTS idx_cln_rest_item ON cln_restriction_rules (slot_id, cln_is_blocked)",
    )


class ClinicWalLedger:
    """管理社区康复理疗候补重排的 SQLite WAL 连接、表结构初始化与状态统计。"""

    def __init__(self, db_path: Path) -> None:
        self.cln_db_path = Path(db_path)
        self.cln_db_path.parent.mkdir(parents=True, exist_ok=True)
        self._cln_conn: sqlite3.Connection = sqlite3.connect(
            str(self.cln_db_path),
            check_same_thread=False,
            timeout=15.0,
        )
        self._cln_conn.execute("PRAGMA journal_mode=WAL")
        self._cln_conn.execute("PRAGMA synchronous=NORMAL")
        self._cln_conn.execute("PRAGMA foreign_keys=ON")
        self._cln_conn.execute("PRAGMA busy_timeout=5000")
        self.initialize_cln_schema()

    @property
    def connection(self) -> sqlite3.Connection:
        return self._cln_conn

    def initialize_cln_schema(self, init_at: str = "2026-12-01T00:00:00Z") -> None:
        with self._cln_conn:
            for ddl_sql in _build_cln_schema_statements():
                self._cln_conn.execute(ddl_sql)
            self._cln_ensure_column("cln_telemetry_feed", "cln_layer", "TEXT NOT NULL DEFAULT ''")
            self._cln_ensure_column("cln_issued_receipts", "cln_experiment_json", "TEXT NOT NULL DEFAULT '{}'")
            for slot_name in CLN_EDITION_SLOTS:
                self._cln_conn.execute(
                    "INSERT OR IGNORE INTO cln_edition_ledger (cln_domain_slot, cln_generation, cln_updated_at) VALUES (?, ?, ?)",
                    (slot_name, 1, init_at),
                )

    def _cln_ensure_column(self, table_name: str, column_name: str, column_decl: str) -> None:
        """对早期快照数据库做幂等加列迁移（SQLite 不支持 IF NOT EXISTS 加列）。"""
        cln_cols = self._cln_conn.execute(f"PRAGMA table_info({table_name})").fetchall()
        cln_existing = {str(row[1]) for row in cln_cols}
        if column_name not in cln_existing:
            self._cln_conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_decl}")

    def fetch_cln_counts(self) -> Dict[str, int]:
        """返回关键表当前记录数，用于健康检查与运维巡检。"""
        table_map = {
            "lexicon_rules": "cln_lexicon_rules",
            "sessions": "cln_active_sessions",
            "staged_rows": "cln_staged_sessions",
            "snapshots": "cln_catalog_snapshots",
            "restrictions": "cln_restriction_rules",
            "telemetry_points": "cln_telemetry_feed",
            "receipts": "cln_issued_receipts",
        }
        counts: Dict[str, int] = {}
        for label, tbl_name in table_map.items():
            row = self._cln_conn.execute(f"SELECT COUNT(1) FROM {tbl_name}").fetchone()
            counts[label] = int(row[0]) if row else 0
        return counts

    def read_cln_journal_mode(self) -> str:
        row = self._cln_conn.execute("PRAGMA journal_mode").fetchone()
        return str(row[0]).lower() if row else "unknown"

    def close(self) -> None:
        if self._cln_conn is not None:
            self._cln_conn.close()
