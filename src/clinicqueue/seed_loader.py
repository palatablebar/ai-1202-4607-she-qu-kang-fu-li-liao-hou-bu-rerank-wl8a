"""社区康复理疗候补重排基线样例数据与脏场景数据装载器。"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, Optional

DEFAULT_CLN_SEED_REL = Path("sample_data/baseline_seed.json")
DEFAULT_CLN_DIRTY_REL = Path("sample_data/dirty_scenario.json")


def locate_cln_asset(rel_path: Path) -> Path:
    """从当前工作目录或包上级目录定位样例 JSON 文件。"""
    if rel_path.is_file():
        return rel_path
    pkg_root = Path(__file__).resolve().parents[2]
    candidate = pkg_root / rel_path
    if candidate.is_file():
        return candidate
    raise FileNotFoundError(f"CLN_ASSET_NOT_FOUND:{rel_path}")


def load_cln_dirty_bundle(path: Optional[Path] = None) -> Dict[str, Any]:
    """读取脏数据演练包（含脏查询、零结果查询与含坏行的暂存批次）。"""
    target = Path(path) if path is not None else locate_cln_asset(DEFAULT_CLN_DIRTY_REL)
    return json.loads(target.read_text(encoding="utf-8"))


def _seed_cln_is_populated(conn: sqlite3.Connection) -> bool:
    row = conn.execute("SELECT COUNT(1) FROM cln_active_sessions").fetchone()
    return bool(row and int(row[0]) > 0)


def load_cln_baseline_seed(
    conn: sqlite3.Connection,
    seed_path: Optional[Path] = None,
    force: bool = False,
) -> Dict[str, Any]:
    """幂等装载社区康复理疗候补重排基线词典、主目录、限制项、授权与遥测读数。"""
    if _seed_cln_is_populated(conn) and not force:
        cat_cnt = int(conn.execute("SELECT COUNT(1) FROM cln_active_sessions").fetchone()[0])
        return {"seeded": False, "reason": "already_populated", "sessions_count": cat_cnt}

    target = Path(seed_path) if seed_path is not None else locate_cln_asset(DEFAULT_CLN_SEED_REL)
    payload = json.loads(target.read_text(encoding="utf-8"))
    init_at = str(payload.get("seeded_at", "2026-12-01T00:00:00Z"))

    with conn:
        if force:
            for tbl in (
                "cln_lexicon_rules",
                "cln_active_sessions",
                "cln_staged_sessions",
                "cln_catalog_snapshots",
                "cln_restriction_rules",
                "cln_telemetry_feed",
                "cln_issued_receipts",
                "cln_runtime_state",
            ):
                conn.execute(f"DELETE FROM {tbl}")
            for slot in ("lexicon", "catalog", "restriction", "telemetry"):
                conn.execute(
                    "INSERT OR REPLACE INTO cln_edition_ledger (cln_domain_slot, cln_generation, cln_updated_at) VALUES (?, ?, ?)",
                    (slot, 1, init_at),
                )

        for rule in payload.get("lexicon", []):
            conn.execute(
                "INSERT OR REPLACE INTO cln_lexicon_rules "
                "(cln_rule_id, cln_alias_src, cln_canon_dst, cln_rule_prio, cln_equiv_grp, cln_eff_start, cln_eff_end) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    str(rule["rule_id"]),
                    str(rule["source"]),
                    str(rule["canonical"]),
                    int(rule.get("priority", 10)),
                    str(rule.get("equiv_group", "")),
                    str(rule.get("eff_start", "2026-01-01T00:00:00Z")),
                    str(rule.get("eff_end", "2027-01-01T00:00:00Z")),
                ),
            )

        snapshot_items = []
        for row in payload.get("items", []):
            extra = dict(row.get("extra_meta", {}))
            tags = list(row.get("tags", []))
            conn.execute(
                "INSERT OR REPLACE INTO cln_active_sessions "
                "(slot_id, session_title, therapist_group, session_code, session_tags_json, completion_rate, "
                "cln_base_score, session_exp_pos, session_is_new, cln_win_start, cln_win_end, session_meta_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    str(row["item_id"]),
                    str(row["title"]),
                    str(row["zone"]),
                    str(row["code"]),
                    json.dumps(tags, ensure_ascii=False),
                    float(row["base_metric"]),
                    float(row["base_score"]),
                    int(row.get("exposure_pos", 1)),
                    1 if row.get("is_new", False) else 0,
                    str(row.get("window_start", "2026-01-01T00:00:00Z")),
                    str(row.get("window_end", "2027-06-01T00:00:00Z")),
                    json.dumps(extra, ensure_ascii=False),
                ),
            )
            snapshot_items.append(
                {
                    "slot_id": str(row["item_id"]),
                    "title": str(row["title"]),
                    "therapist_group": str(row["zone"]),
                    "spec_code": str(row["code"]),
                    "tags": tags,
                    "completion_rate": float(row["base_metric"]),
                    "cln_base_score": float(row["base_score"]),
                    "exposure_pos": int(row.get("exposure_pos", 1)),
                    "is_new": bool(row.get("is_new", False)),
                    "window_start": str(row.get("window_start", "2026-01-01T00:00:00Z")),
                    "window_end": str(row.get("window_end", "2027-06-01T00:00:00Z")),
                    "extra_meta": extra,
                }
            )

        conn.execute(
            "INSERT OR REPLACE INTO cln_catalog_snapshots (cln_generation, cln_source_action, cln_updated_at, cln_snapshot_json) "
            "VALUES (?, ?, ?, ?)",
            (1, "seed_baseline", init_at, json.dumps(snapshot_items, ensure_ascii=False)),
        )

        for rest in payload.get("restrictions", []):
            conn.execute(
                "INSERT OR REPLACE INTO cln_restriction_rules "
                "(slot_id, cln_block_reason, cln_win_start, cln_win_end, cln_is_blocked) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    str(rest["item_id"]),
                    str(rest.get("reason", "CLN_HOLD")),
                    str(rest.get("win_start", "2026-01-01T00:00:00Z")),
                    str(rest.get("win_end", "2027-01-01T00:00:00Z")),
                    1 if rest.get("suspended", True) else 0,
                ),
            )

        for grant in payload.get("grants", []):
            uid = str(grant["user_id"]).strip()
            if uid:
                conn.execute(
                    "INSERT OR REPLACE INTO cln_runtime_state (cln_state_key, cln_state_json, cln_updated_at) "
                    "VALUES (?, ?, ?)",
                    (f"cln_grant:{uid}", json.dumps(grant, ensure_ascii=False), init_at),
                )

        for pt in payload.get("telemetry", []):
            conn.execute(
                "INSERT INTO cln_telemetry_feed "
                "(slot_id, cln_obs_val, cln_obs_unit, cln_schema_ver, cln_sampled_at, cln_arrived_at, "
                "cln_exp_arm, cln_arm_impr, cln_arm_fail, cln_layer) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    str(pt["item_id"]),
                    float(pt["value"]),
                    str(pt.get("unit", "ratio")),
                    str(pt.get("schema_ver", "v2")),
                    str(pt.get("sampled_at", init_at)),
                    str(pt.get("ingested_at", init_at)),
                    str(pt.get("arm", "")),
                    int(pt.get("exposures", 0)),
                    int(pt.get("failures", 0)),
                    str(pt.get("layer", "")),
                ),
            )

        conn.execute(
            "INSERT OR REPLACE INTO cln_runtime_state (cln_state_key, cln_state_json, cln_updated_at) VALUES (?, ?, ?)",
            ("cln_telemetry_schema", "v2", init_at),
        )

    return {
        "seeded": True,
        "lexicon_count": len(payload.get("lexicon", [])),
        "sessions_count": len(payload.get("items", [])),
        "restriction_count": len(payload.get("restrictions", [])),
        "telemetry_count": len(payload.get("telemetry", [])),
        "grant_count": len(payload.get("grants", [])),
    }
