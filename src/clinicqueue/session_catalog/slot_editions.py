import json
from typing import Any, Dict, List, Sequence, Tuple

from clinicqueue.session_catalog.contracts import RehabSlotCatalogItem, RehabSlotRejectedRow

_CLN_EMPTY_SENTINELS = {"", "-", "n/a", "null", "none", "未知"}


def cln_validate_stage_rows(
    cln_raw_batch: Sequence[Dict[str, Any]],
) -> Tuple[List[RehabSlotCatalogItem], List[RehabSlotRejectedRow]]:
    cln_ok: List[RehabSlotCatalogItem] = []
    cln_bad: List[RehabSlotRejectedRow] = []
    cln_seen_keys = set()

    for cln_idx, cln_rec in enumerate(cln_raw_batch):
        if not isinstance(cln_rec, dict):
            cln_bad.append(RehabSlotRejectedRow(cln_idx, "", "CLN_MALFORMED_ROW", "session row must be dict"))
            continue
        cln_iid = str(cln_rec.get("slot_id", cln_rec.get("item_id", ""))).strip()
        cln_ttl = str(cln_rec.get("title", cln_rec.get("session_title", ""))).strip()
        cln_zn = str(cln_rec.get("therapist_group", cln_rec.get("zone", ""))).strip()
        cln_cd = str(cln_rec.get("spec_code", cln_rec.get("code", ""))).strip()

        if cln_iid.lower() in _CLN_EMPTY_SENTINELS:
            cln_bad.append(RehabSlotRejectedRow(cln_idx, cln_iid, "CLN_MISSING_ID", "missing slot_id"))
            continue
        if cln_iid in cln_seen_keys:
            cln_bad.append(RehabSlotRejectedRow(cln_idx, cln_iid, "CLN_DUPLICATE_BATCH_ID", "duplicate slot_id"))
            continue
        if cln_ttl.lower() in _CLN_EMPTY_SENTINELS or cln_zn.lower() in _CLN_EMPTY_SENTINELS or cln_cd.lower() in _CLN_EMPTY_SENTINELS:
            cln_bad.append(RehabSlotRejectedRow(cln_idx, cln_iid, "CLN_MISSING_REQUIRED_FIELD", "session title/zone/code missing"))
            continue

        cln_rtags = cln_rec.get("tags", [])
        if not isinstance(cln_rtags, list) or not [t for t in cln_rtags if str(t).strip()]:
            cln_bad.append(RehabSlotRejectedRow(cln_idx, cln_iid, "CLN_EMPTY_TAGS", "session tags empty"))
            continue
        cln_tags = tuple(str(t).strip() for t in cln_rtags if str(t).strip())

        try:
            cln_mv = float(cln_rec.get("completion_rate", cln_rec.get("base_metric", -1.0)))
            cln_sv = float(cln_rec.get("cln_base_score", cln_rec.get("base_score", -1.0)))
            cln_ep = max(1, int(cln_rec.get("exposure_pos", 1)))
        except (TypeError, ValueError):
            cln_bad.append(RehabSlotRejectedRow(cln_idx, cln_iid, "CLN_INVALID_NUMERIC", "invalid completion_rate or score"))
            continue

        if cln_mv < 0.0:
            cln_bad.append(RehabSlotRejectedRow(cln_idx, cln_iid, "CLN_NEGATIVE_METRIC", f"completion_rate {cln_mv} < 0"))
            continue
        if not (0.0 <= cln_sv <= 1.0):
            cln_bad.append(RehabSlotRejectedRow(cln_idx, cln_iid, "CLN_SCORE_OUT_OF_RANGE", f"cln_base_score {cln_sv} out of range"))
            continue

        cln_ws = str(cln_rec.get("window_start", "2026-01-01T00:00:00Z")).strip()
        cln_we = str(cln_rec.get("window_end", "2027-06-01T00:00:00Z")).strip()
        if cln_we <= cln_ws:
            cln_bad.append(RehabSlotRejectedRow(cln_idx, cln_iid, "CLN_INVALID_WINDOW", "cln_win_end <= cln_win_start"))
            continue

        cln_std_keys = {
            "slot_id", "item_id", "title", "session_title", "therapist_group", "zone",
            "spec_code", "code", "tags", "completion_rate", "base_metric",
            "cln_base_score", "base_score", "exposure_pos", "is_new",
            "window_start", "window_end", "extra_meta",
        }
        cln_meta = dict(cln_rec.get("extra_meta", {})) if isinstance(cln_rec.get("extra_meta"), dict) else {}
        for cln_mk, cln_mv2 in cln_rec.items():
            if cln_mk not in cln_std_keys:
                cln_meta[cln_mk] = cln_mv2

        cln_seen_keys.add(cln_iid)
        cln_ok.append(
            RehabSlotCatalogItem(
                slot_id=cln_iid,
                session_title=cln_ttl,
                therapist_group=cln_zn,
                session_code=cln_cd,
                cln_tags=cln_tags,
                completion_rate=cln_mv,
                cln_base_score=cln_sv,
                session_exp_pos=cln_ep,
                session_is_new=bool(cln_rec.get("is_new", False)),
                cln_win_start=cln_ws,
                cln_win_end=cln_we,
                cln_meta=cln_meta,
            )
        )
    return cln_ok, cln_bad


def cln_serialize_catalog(clinic_slots: Sequence[RehabSlotCatalogItem]) -> str:
    cln_ord = sorted(clinic_slots, key=lambda x: x.slot_id)
    return json.dumps([it.serialize_cln_item() for it in cln_ord], ensure_ascii=False, sort_keys=True)


def cln_deserialize_catalog(cln_blob: str) -> List[RehabSlotCatalogItem]:
    cln_raw = json.loads(cln_blob)
    cln_out: List[RehabSlotCatalogItem] = []
    for cln_e in cln_raw:
        cln_out.append(
            RehabSlotCatalogItem(
                slot_id=str(cln_e["slot_id"]),
                session_title=str(cln_e["title"]),
                therapist_group=str(cln_e["therapist_group"]),
                session_code=str(cln_e["spec_code"]),
                cln_tags=tuple(cln_e["tags"]),
                completion_rate=float(cln_e["completion_rate"]),
                cln_base_score=float(cln_e["cln_base_score"]),
                session_exp_pos=int(cln_e.get("exposure_pos", 1)),
                session_is_new=bool(cln_e.get("is_new", False)),
                cln_win_start=str(cln_e["window_start"]),
                cln_win_end=str(cln_e["window_end"]),
                cln_meta=dict(cln_e.get("extra_meta", {})),
            )
        )
    return cln_out
