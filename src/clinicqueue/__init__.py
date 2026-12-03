"""社区康复理疗候补重排后端服务包。"""

from clinicqueue.db_store import ClinicWalLedger, resolve_cln_db_path
from clinicqueue.pipeline import TherapyQueuePipeline
from clinicqueue.seed_loader import load_cln_baseline_seed, load_cln_dirty_bundle

PACKAGE_NAME = "clinicqueue"
SERVICE_TITLE = "社区康复理疗候补重排"
DEFAULT_PORT = 18246
DEFAULT_ENDPOINT = "/api/v1/sessions"
METRIC_FIELD = "completion_rate"
METRIC_UNIT = "ratio"
ALT_METRIC_UNIT = "pct"
ZONE_FIELD = "therapist_group"
ARCHETYPE_MODE = "diversity"
RESULT_COLLECTION_KEY = "ranked_sessions"


def describe_cln_package() -> dict[str, object]:
    """返回服务包元信息，便于自检与路由清单核对。"""
    return {
        "package": PACKAGE_NAME,
        "title": SERVICE_TITLE,
        "port": DEFAULT_PORT,
        "endpoint": DEFAULT_ENDPOINT,
        "metric": METRIC_FIELD,
        "unit": METRIC_UNIT,
        "zone_field": ZONE_FIELD,
        "mode": ARCHETYPE_MODE,
    }


__all__ = [
    "ARCHETYPE_MODE",
    "DEFAULT_ENDPOINT",
    "DEFAULT_PORT",
    "METRIC_FIELD",
    "METRIC_UNIT",
    "PACKAGE_NAME",
    "RESULT_COLLECTION_KEY",
    "SERVICE_TITLE",
    "ZONE_FIELD",
    "ClinicWalLedger",
    "TherapyQueuePipeline",
    "describe_cln_package",
    "load_cln_baseline_seed",
    "load_cln_dirty_bundle",
    "resolve_cln_db_path",
]
