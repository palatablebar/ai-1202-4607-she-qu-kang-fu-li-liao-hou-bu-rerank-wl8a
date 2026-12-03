"""实验分流：同一实验层内按分流主体做稳定、可复现的哈希分桶。"""

from __future__ import annotations

import hashlib
from typing import Tuple

from clinicqueue.experiment_lab.contracts import CLN_ARM_CONTROL, CLN_ARM_TREATMENT

#: 分桶盐值，避免与其它实验的哈希桶互相覆盖。
CLN_SPLIT_SALT = "clinicqueue:rehab-waitlist:exp-v1"
#: 桶总数（百分比粒度）。
CLN_BUCKET_TOTAL = 100


def cln_bucket_subject(layer: str, subject_id: str, salt: str = CLN_SPLIT_SALT) -> int:
    """返回 ``[0, 100)`` 的稳定桶号；同一 ``(layer, subject)`` 永远落同一桶。"""
    cln_key = f"{salt}|{(layer or '').strip()}|{(subject_id or '').strip()}"
    cln_digest = hashlib.sha256(cln_key.encode("utf-8")).hexdigest()
    return int(cln_digest[:12], 16) % CLN_BUCKET_TOTAL


def cln_assign_arm(layer: str, subject_id: str, traffic_pct: float) -> Tuple[str, int]:
    """按实验组流量比例分桶，返回 ``(arm, bucket)``。

    ``traffic_pct`` 为进入新排序（treatment）的百分比；边界采用左闭右开
    ``bucket < traffic_pct``，与业务时间窗的半开判定风格一致。
    """
    cln_pct = max(0.0, min(100.0, float(traffic_pct)))
    cln_bucket = cln_bucket_subject(layer, subject_id)
    if cln_bucket < cln_pct:
        return CLN_ARM_TREATMENT, cln_bucket
    return CLN_ARM_CONTROL, cln_bucket


def cln_anonymous_subject(query_text: str, user_id: str = "") -> str:
    """请求未携带分流主体时的稳定兜底主体（按用户优先，其次查询文本）。"""
    cln_uid = (user_id or "").strip()
    if cln_uid:
        return f"user:{cln_uid}"
    return f"query:{(query_text or '').strip()}"
