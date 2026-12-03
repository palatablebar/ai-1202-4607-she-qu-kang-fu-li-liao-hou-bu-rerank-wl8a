"""M8 实验分流与分层熔断集成测试。

覆盖任务契约的每一条边界：
- 实验层内按主体确定性哈希分流，原入口（/api/v1/sessions 与 CLI rerank-sessions）取排班；
- 同一实验层按 ``(layer, therapist_group)`` 粒度评估失败率，最小样本量门槛区分
  “已超限”与“样本还少”，既不把停试范围收窄到单槽位，也不整层停试切断对照流量；
- 晚于查询时刻到达的记录不触发熔断（含到达边界）；
- 熔断范围内的新排班改用基线重排，健康/样本不足技师组仍保留新排序对照；
- 回执核验遇到排序回退时，只判绑定停用策略的旧回执失效，基线回执仍有效；
- 熔断台账与回执策略绑定在重启后可回读。
"""

from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any, Dict, Tuple

from clinicqueue.cli import run_cln_cli
from clinicqueue.db_store import ClinicWalLedger
from clinicqueue.experiment_lab.contracts import (
    CLN_STRATEGY_BASELINE,
    CLN_STRATEGY_DIVERSITY,
)
from clinicqueue.experiment_lab.guardrail import cln_aggregate_scope_report
from clinicqueue.experiment_lab.service import RehabExperimentService
from clinicqueue.experiment_lab.splitter import cln_assign_arm, cln_bucket_subject
from clinicqueue.http_app import create_cln_http_server
from clinicqueue.pipeline import TherapyQueuePipeline
from clinicqueue.seed_loader import load_cln_baseline_seed
from clinicqueue.attendance_signals.service import RehabSlotTelemetryService
from clinicqueue.attendance_signals.noshow_feed import cln_compute_srm_guardrail

QUERY = "肩周松解空档 康复"
LAYER = "exp_layer"
T0 = "2026-12-02T10:00:00Z"        # 早于异常记录到达
T_ARR_ZHANG = "2026-12-02T10:30:00Z"
T_EVAL = "2026-12-02T11:00:00Z"    # 张/林记录已到达
T_ARR_ZHOU_LATE = "2026-12-02T12:00:00Z"
T_LATE = "2026-12-02T13:00:00Z"
ZHANG = "张技师组"
LIN = "林技师组"
ZHOU = "周技师组"
CHEN = "陈技师组"


def cln_metric(
    slot_id: str,
    *,
    arm: str = "treatment",
    layer: str = LAYER,
    exposures: int = 10,
    failures: int = 0,
    sampled_at: str = "2026-12-02T10:20:00Z",
    ingested_at: str = "2026-12-02T10:30:00Z",
    value: float = 0.9,
) -> Dict[str, Any]:
    return {
        "slot_id": slot_id,
        "value": value,
        "unit": "ratio",
        "schema_ver": "v2",
        "sampled_at": sampled_at,
        "ingested_at": ingested_at,
        "arm": arm,
        "layer": layer,
        "exposures": exposures,
        "failures": failures,
    }


class TestExperimentSplitter(unittest.TestCase):
    def test_bucket_stable_and_in_range(self) -> None:
        b1 = cln_bucket_subject(LAYER, "subject-xyz")
        b2 = cln_bucket_subject(LAYER, "subject-xyz")
        self.assertEqual(b1, b2)
        self.assertGreaterEqual(b1, 0)
        self.assertLess(b1, 100)
        # 空主体也有稳定桶号（匿名兜底）。
        self.assertEqual(cln_bucket_subject(LAYER, ""), cln_bucket_subject(LAYER, ""))

    def test_traffic_boundaries_are_half_open(self) -> None:
        for subject in ("s1", "s2", "s3", "anything"):
            arm_zero, _ = cln_assign_arm(LAYER, subject, 0.0)
            arm_full, bucket = cln_assign_arm(LAYER, subject, 100.0)
            self.assertEqual(arm_zero, "control")
            self.assertEqual(arm_full, "treatment")
            self.assertLess(bucket, 100)

    def test_traffic_ratio_routing_is_deterministic(self) -> None:
        first = [cln_assign_arm(LAYER, f"subj-{i}", 50.0)[0] for i in range(40)]
        second = [cln_assign_arm(LAYER, f"subj-{i}", 50.0)[0] for i in range(40)]
        self.assertEqual(first, second)
        self.assertIn("treatment", first)
        self.assertIn("control", first)


class TestScopedGuardrail(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = ClinicWalLedger(Path(self._tmp.name) / "clinicqueue.sqlite3")
        load_cln_baseline_seed(self.store.connection)
        self.tel = RehabSlotTelemetryService(self.store.connection)
        self.exp = RehabExperimentService(self.store.connection)
        from clinicqueue.session_catalog.service import RehabSlotCatalogService

        self.cat = RehabSlotCatalogService(self.store.connection)
        self.items = self.cat.list_cln_items()

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def _report(self, at: str = T_EVAL, layer: str = LAYER, persist: bool = False):
        return self.exp.evaluate_cln_report(at=at, layer=layer, persist=persist)

    def test_breach_threshold_and_min_sample_gate(self) -> None:
        """张组 50 曝光 20 失败（40%）超限熔断；林组 2 曝光 1 失败样本不足不熔断。"""
        self.tel.ingest_cln_point(cln_metric("CLN-701", exposures=50, failures=20), T_ARR_ZHANG)
        self.tel.ingest_cln_point(
            cln_metric("CLN-703", exposures=2, failures=1, sampled_at="2026-12-02T10:25:00Z",
                       ingested_at="2026-12-02T10:31:00Z"),
            "2026-12-02T10:31:00Z",
        )
        report = self._report()
        scopes = {s.cln_therapist_group: s for s in report.cln_scopes}
        zhang = scopes[ZHANG]
        self.assertEqual(zhang.cln_status, "tripped")
        self.assertEqual(zhang.cln_reason, "CLN_FAILURE_RATE_LIMIT_BREACH")
        self.assertEqual(zhang.cln_treatment_exposures, 50)
        self.assertEqual(zhang.cln_treatment_failures, 20)
        self.assertAlmostEqual(zhang.cln_failure_rate, 0.4, places=6)
        lin = scopes[LIN]
        self.assertEqual(lin.cln_status, "insufficient_sample")
        self.assertEqual(lin.cln_reason, "CLN_SCOPE_INSUFFICIENT_SAMPLE")
        # 零样本技师组同样建范围行，保证层内全部组可观测。
        self.assertEqual(scopes[CHEN].cln_status, "insufficient_sample")
        self.assertEqual(report.cln_tripped_scopes[0].cln_scope_key, f"{LAYER}\x1f{ZHANG}")
        self.assertEqual(len(report.cln_tripped_scopes), 1)

    def test_late_arriving_records_do_not_trigger(self) -> None:
        """晚于查询时刻到达的周组高失败记录在 11:00 评估时被排除，13:00 才熔断。"""
        self.tel.ingest_cln_point(
            cln_metric("CLN-704", exposures=40, failures=30,
                       sampled_at="2026-12-02T10:35:00Z", ingested_at=T_ARR_ZHOU_LATE),
            "2026-12-02T12:05:00Z",
        )
        early = self._report(at=T_EVAL)
        zhou_early = {s.cln_therapist_group: s for s in early.cln_scopes}[ZHOU]
        self.assertNotEqual(zhou_early.cln_status, "tripped")
        self.assertEqual(zhou_early.cln_late_excluded, 1)
        # 全局迟到计数包含本用例的周组记录与基线种子中 18:02 才到达的 CLN-701 读数。
        self.assertEqual(early.cln_late_records_excluded, 2)

        late = self._report(at=T_LATE)
        zhou_late = {s.cln_therapist_group: s for s in late.cln_scopes}[ZHOU]
        self.assertEqual(zhou_late.cln_status, "tripped")
        self.assertAlmostEqual(zhou_late.cln_failure_rate, 0.75, places=6)

    def test_arrival_boundary_is_inclusive(self) -> None:
        """到达时刻恰好等于查询时刻（左闭右闭的到达窗）参与评估。"""
        self.tel.ingest_cln_point(
            cln_metric("CLN-706", exposures=20, failures=20,
                       sampled_at="2026-12-02T10:50:00Z", ingested_at=T_EVAL),
            T_EVAL,
        )
        at_before = self._report(at="2026-12-02T10:59:59Z")
        chen_before = {s.cln_therapist_group: s for s in at_before.cln_scopes}[CHEN]
        self.assertNotEqual(chen_before.cln_status, "tripped")
        at_boundary = self._report(at=T_EVAL)
        chen = {s.cln_therapist_group: s for s in at_boundary.cln_scopes}[CHEN]
        self.assertEqual(chen.cln_status, "tripped")

    def test_other_layer_records_are_isolated(self) -> None:
        self.tel.ingest_cln_point(cln_metric("CLN-701", layer="other_layer", exposures=50, failures=40), T_ARR_ZHANG)
        report = self._report(layer=LAYER)
        zhang = {s.cln_therapist_group: s for s in report.cln_scopes}[ZHANG]
        self.assertNotEqual(zhang.cln_status, "tripped")
        # 复合臂标签 "layer/treatment" 也能解析层前缀。
        readings = self.tel.list_cln_points()
        report2 = cln_aggregate_scope_report(readings, self.items, T_EVAL, cln_layer="other_layer")
        other = {s.cln_therapist_group: s for s in report2.cln_scopes}[ZHANG]
        self.assertEqual(other.cln_status, "tripped")

    def test_srm_guardrail_detects_skew_and_failure(self) -> None:
        self.tel.ingest_cln_point(cln_metric("CLN-701", arm="treatment", exposures=90, failures=0), T_EVAL)
        self.tel.ingest_cln_point(cln_metric("CLN-702", arm="control", exposures=10, failures=0), T_EVAL)
        summary = cln_compute_srm_guardrail(self.tel.list_cln_points(), T_EVAL)
        self.assertTrue(summary.cln_breached)
        self.assertIn("CLN_SRM_TRAFFIC_SKEW", summary.cln_breach_msg)

    def test_srm_guardrail_ignores_late_records(self) -> None:
        self.tel.ingest_cln_point(
            cln_metric("CLN-701", exposures=100, failures=100, ingested_at=T_ARR_ZHOU_LATE),
            "2026-12-02T12:05:00Z",
        )
        summary = cln_compute_srm_guardrail(self.tel.list_cln_points(), T_EVAL)
        self.assertFalse(summary.cln_breached)
        self.assertEqual(summary.cln_trt_n, 0)


class TestExperimentRoutingAndReceipts(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "clinicqueue.sqlite3"
        self.store = ClinicWalLedger(self.db_path)
        load_cln_baseline_seed(self.store.connection)
        self.pipe = TherapyQueuePipeline(self.store)
        self.pipe.save_cln_experiment_config(
            {"traffic_pct": 100, "failure_rate_limit": 0.10, "min_exposures": 10}, T0
        )

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def _query(self, *, at: str = T_EVAL, zone: str = "", layer: str = LAYER,
               subject: str = "subject-1", query: str = QUERY, limit: int = 5) -> Dict[str, Any]:
        return self.pipe.execute_cln_query(
            query, at=at, zone=zone, layer=layer, subject_id=subject, limit=limit
        )

    def _ingest_zhang_breach(self) -> None:
        self.pipe.ingest_cln_telemetry(
            cln_metric("CLN-701", exposures=50, failures=20), T_ARR_ZHANG
        )

    def test_treatment_traffic_uses_diversity_strategy(self) -> None:
        qr = self._query(at=T0, zone=LIN, subject="lin-healthy")
        self.assertEqual(qr["experiment_arm"], "treatment")
        self.assertEqual(qr["ranking_strategy"], CLN_STRATEGY_DIVERSITY)
        self.assertFalse(qr["breaker_tripped"])
        self.assertTrue(qr["ranked_sessions"])
        self.assertTrue(all(e["ranking_strategy"] == CLN_STRATEGY_DIVERSITY for e in qr["ranked_sessions"]))
        self.assertEqual(qr["receipt"]["ranking_strategy"], CLN_STRATEGY_DIVERSITY)
        chk = self.pipe.verify_cln_receipt(qr["receipt"]["receipt_id"])
        self.assertTrue(chk["valid"], chk)

    def test_tripped_group_new_schedules_use_baseline_rerank(self) -> None:
        self._ingest_zhang_breach()
        before = self._query(at=T0, zone=ZHANG, subject="zhang-1")
        self.assertEqual(before["ranking_strategy"], CLN_STRATEGY_DIVERSITY)
        before_order = [e["slot_id"] for e in before["ranked_sessions"]]

        qr = self._query(at=T_EVAL, zone=ZHANG, subject="zhang-1")
        self.assertTrue(qr["breaker_tripped"])
        self.assertEqual(qr["experiment_arm"], "control")
        self.assertEqual(qr["ranking_strategy"], CLN_STRATEGY_BASELINE)
        self.assertIn(f"{LAYER}\x1f{ZHANG}", qr["breaker_reason"])
        for entry in qr["ranked_sessions"]:
            self.assertEqual(entry["ranking_strategy"], CLN_STRATEGY_BASELINE)
            self.assertTrue(entry["decision_reason"].startswith("CLN_BASELINE"))
        baseline_order = [e["slot_id"] for e in qr["ranked_sessions"]]
        # 基线顺序由召回 RRF/目录基础分/曝光位次决定，与多样性 MMR 顺序可观测不同。
        self.assertEqual(baseline_order, ["CLN-702", "CLN-701"])
        self.assertNotEqual(before_order, baseline_order)
        # 回退后当场签发的基线回执本身有效。
        chk = self.pipe.verify_cln_receipt(qr["receipt"]["receipt_id"])
        self.assertTrue(chk["valid"], chk)

    def test_sparse_group_keeps_new_vs_old_comparison_traffic(self) -> None:
        """林组样本不足不熔断：仍走新排序，整层没有被停试。"""
        self.pipe.ingest_cln_telemetry(
            cln_metric("CLN-703", exposures=2, failures=1,
                       sampled_at="2026-12-02T10:25:00Z", ingested_at="2026-12-02T10:31:00Z"),
            "2026-12-02T10:31:00Z",
        )
        qr = self._query(at=T_EVAL, zone=LIN, subject="lin-sparse")
        self.assertFalse(qr["breaker_tripped"])
        self.assertEqual(qr["experiment_arm"], "treatment")
        self.assertEqual(qr["ranking_strategy"], CLN_STRATEGY_DIVERSITY)
        report = qr["experiment"]["scope_report"]
        lin = next(s for s in report["scopes"] if s["therapist_group"] == LIN)
        self.assertEqual(lin["status"], "insufficient_sample")

    def test_late_record_does_not_trip_query_time_breaker(self) -> None:
        self.pipe.ingest_cln_telemetry(
            cln_metric("CLN-704", exposures=40, failures=30,
                       sampled_at="2026-12-02T10:35:00Z", ingested_at=T_ARR_ZHOU_LATE),
            "2026-12-02T12:05:00Z",
        )
        early = self._query(at=T_EVAL, zone=ZHOU, subject="zhou-early")
        self.assertFalse(early["breaker_tripped"])
        self.assertEqual(early["ranking_strategy"], CLN_STRATEGY_DIVERSITY)
        late = self._query(at=T_LATE, zone=ZHOU, subject="zhou-late")
        self.assertTrue(late["breaker_tripped"])
        self.assertEqual(late["ranking_strategy"], CLN_STRATEGY_BASELINE)

    def test_mixed_layer_query_routes_each_group_by_scope(self) -> None:
        """无 zone 的跨组排班：仅熔断组的条目回退基线，其它组保留多样性排序。"""
        self._ingest_zhang_breach()
        qr = self._query(at=T_EVAL, zone="", subject="mixed-1", limit=5)
        self.assertTrue(qr["breaker_tripped"])
        strategy_by_group = {}
        for entry in qr["ranked_sessions"]:
            strategy_by_group.setdefault(entry["therapist_group"], set()).add(entry["ranking_strategy"])
        self.assertEqual(strategy_by_group[ZHANG], {CLN_STRATEGY_BASELINE})
        self.assertEqual(strategy_by_group[LIN], {CLN_STRATEGY_DIVERSITY})
        self.assertEqual(strategy_by_group[ZHOU], {CLN_STRATEGY_DIVERSITY})
        self.assertIn(f"{LAYER}\x1f{ZHANG}", qr["experiment"]["affected_scopes"])
        self.assertEqual(qr["experiment"]["group_strategy"][ZHANG], CLN_STRATEGY_BASELINE)
        self.assertEqual(qr["experiment"]["group_strategy"][LIN], CLN_STRATEGY_DIVERSITY)
        ids = [e["slot_id"] for e in qr["ranked_sessions"]]
        self.assertEqual(len(ids), len(set(ids)))

    def test_old_treatment_receipt_invalid_but_baseline_receipt_valid(self) -> None:
        """排序回退后核验：只判停用策略的旧回执失效；基线（control）旧回执不受影响。"""
        self._ingest_zhang_breach()
        # 异常记录 10:30 才到达；10:00 的查询看不到它，签发新策略旧回执。
        q_treat = self._query(at=T0, zone=ZHANG, subject="zhang-old")
        rid_treat = q_treat["receipt"]["receipt_id"]
        self.assertEqual(q_treat["receipt"]["ranking_strategy"], CLN_STRATEGY_DIVERSITY)
        self.assertTrue(self.pipe.verify_cln_receipt(rid_treat)["valid"])

        # 对照臂（基线）回执同样在回退前签发。
        self.pipe.save_cln_experiment_config({"traffic_pct": 0}, T0)
        q_ctrl = self._query(at=T0, zone=ZHANG, subject="zhang-ctrl")
        rid_ctrl = q_ctrl["receipt"]["receipt_id"]
        self.assertEqual(q_ctrl["receipt"]["ranking_strategy"], CLN_STRATEGY_BASELINE)
        self.assertTrue(self.pipe.verify_cln_receipt(rid_ctrl)["valid"])
        self.pipe.save_cln_experiment_config({"traffic_pct": 100}, T0)

        # 11:00 评估使张组范围熔断并持久化（不推进四维世代）。
        gen_tel_before = self.pipe.cln_telemetry.current_cln_tel_gen()
        evaluated = self.pipe.evaluate_cln_experiment(at=T_EVAL, layer=LAYER)
        self.assertEqual(evaluated["report"]["tripped_scopes"], [f"{LAYER}\x1f{ZHANG}"])
        self.assertEqual(self.pipe.cln_telemetry.current_cln_tel_gen(), gen_tel_before)

        chk_treat = self.pipe.verify_cln_receipt(rid_treat)
        self.assertFalse(chk_treat["valid"])
        self.assertEqual(chk_treat["reason_code"], "CLN_STRATEGY_DISABLED")
        self.assertEqual(chk_treat["detail"]["level"], "scope")
        self.assertEqual(chk_treat["detail"]["therapist_group"], ZHANG)

        chk_ctrl = self.pipe.verify_cln_receipt(rid_ctrl)
        self.assertTrue(chk_ctrl["valid"], chk_ctrl)
        self.assertEqual(chk_ctrl["reason_code"], "CLN_RECEIPT_VALID")

        # 对停用策略旧回执提交反馈同样被拦截为陈旧回执。
        from clinicqueue.booking_voucher.service import RehabSlotStaleReceiptError

        with self.assertRaises(RehabSlotStaleReceiptError):
            self.pipe.submit_cln_feedback(rid_treat, "should-be-rejected", T_EVAL)
        fb = self.pipe.submit_cln_feedback(rid_ctrl, "baseline-confirmed", T_EVAL)
        self.assertTrue(fb["accepted"])

    def test_global_strategy_rollback_only_kills_disabled_strategy_receipts(self) -> None:
        """整策略回退开关：多样性回执失效，基线回执有效；恢复后新查询重回实验。"""
        q_treat = self._query(at=T0, zone=LIN, layer="layer_global", subject="g1")
        rid_treat = q_treat["receipt"]["receipt_id"]
        self.pipe.save_cln_experiment_config({"traffic_pct": 0}, T0)
        q_ctrl = self._query(at=T0, zone=LIN, layer="layer_global", subject="g2")
        rid_ctrl = q_ctrl["receipt"]["receipt_id"]
        self.pipe.save_cln_experiment_config({"traffic_pct": 100}, T0)

        self.pipe.rollback_cln_ranking_strategy(CLN_STRATEGY_DIVERSITY, "emergency-rollback", T_EVAL)
        chk_treat = self.pipe.verify_cln_receipt(rid_treat)
        self.assertFalse(chk_treat["valid"])
        self.assertEqual(chk_treat["reason_code"], "CLN_STRATEGY_DISABLED")
        self.assertEqual(chk_treat["detail"]["level"], "strategy")
        self.assertTrue(self.pipe.verify_cln_receipt(rid_ctrl)["valid"])

        # 回退期间新查询即使命中 treatment 分桶也改用基线。
        q_fallback = self._query(at=T_EVAL, zone=LIN, layer="layer_global", subject="g3")
        self.assertTrue(q_fallback["breaker_tripped"])
        self.assertEqual(q_fallback["ranking_strategy"], CLN_STRATEGY_BASELINE)

        self.pipe.restore_cln_ranking_strategy(CLN_STRATEGY_DIVERSITY, T_LATE)
        q_restored = self._query(at=T_LATE, zone=LIN, layer="layer_global", subject="g4")
        self.assertFalse(q_restored["breaker_tripped"])
        self.assertEqual(q_restored["ranking_strategy"], CLN_STRATEGY_DIVERSITY)

    def test_edition_drift_still_blocked_before_strategy_check(self) -> None:
        qr = self._query(at=T0, zone=LIN, subject="edition-1")
        rid = qr["receipt"]["receipt_id"]
        self.pipe.upsert_cln_lexicon_rule(
            {
                "rule_id": "L-EXP-MUT",
                "source": "实验联动变更词",
                "canonical": "实验联动规范词",
                "priority": 11,
                "equiv_group": "exp-mut",
                "eff_start": "2026-01-01T00:00:00Z",
                "eff_end": "2027-01-01T00:00:00Z",
            },
            T_EVAL,
        )
        chk = self.pipe.verify_cln_receipt(rid)
        self.assertFalse(chk["valid"])
        self.assertEqual(chk["reason_code"], "CLN_STALE_EDITION_MISMATCH")
        self.assertIn("lexicon", chk["mismatched_slots"])

    def test_breaker_state_and_receipt_verdict_survive_reopen(self) -> None:
        self._ingest_zhang_breach()
        q_old = self._query(at=T0, zone=ZHANG, subject="persist-1")
        rid = q_old["receipt"]["receipt_id"]
        self.pipe.evaluate_cln_experiment(at=T_EVAL, layer=LAYER)

        # 原连接保持打开（WAL 支持多连接），另开连接模拟服务重启后回读。
        reopened = ClinicWalLedger(self.db_path)
        try:
            pipe2 = TherapyQueuePipeline(reopened)
            status = pipe2.get_cln_experiment_status()
            self.assertEqual(status["breaker"]["tripped_count"], 1)
            self.assertIn(f"{LAYER}\x1f{ZHANG}", status["breaker"]["scopes"])
            chk = pipe2.verify_cln_receipt(rid)
            self.assertFalse(chk["valid"])
            self.assertEqual(chk["reason_code"], "CLN_STRATEGY_DISABLED")
        finally:
            reopened.close()


class TestExperimentHttpApi(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "clinicqueue_http.sqlite3"
        self.store = ClinicWalLedger(self.db_path)
        load_cln_baseline_seed(self.store.connection)
        self.pipe = TherapyQueuePipeline(self.store)
        self.server = create_cln_http_server("127.0.0.1", 0, self.pipe)
        self.port = int(self.server.server_address[1])
        self._thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=2.0)
        self.store.close()
        self._tmp.cleanup()

    def _http(self, method: str, path: str, body: Dict[str, Any] | None = None) -> Tuple[int, Dict[str, Any]]:
        url = f"http://127.0.0.1:{self.port}{path}"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                return int(resp.status), json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return int(err.code), json.loads(err.read().decode("utf-8"))

    def test_http_split_breaker_receipt_flow(self) -> None:
        st, cfg = self._http("POST", "/api/v1/experiment/config", {
            "traffic_pct": 100, "failure_rate_limit": 0.1, "min_exposures": 10, "at": T0,
        })
        self.assertEqual(st, 200, cfg)
        self.assertEqual(cfg["traffic_pct"], 100.0)

        st, tel = self._http("POST", "/api/v1/telemetry", {
            "slot_id": "CLN-701", "value": 0.2, "unit": "ratio", "schema_ver": "v2",
            "sampled_at": "2026-12-02T10:20:00Z", "ingested_at": T_ARR_ZHANG,
            "arm": "treatment", "layer": LAYER, "exposures": 50, "failures": 20, "at": T_ARR_ZHANG,
        })
        self.assertEqual(st, 200, tel)

        # 原入口取排班：查询时刻早于记录到达 -> 新排序分流照常。
        st, qr = self._http("POST", "/api/v1/sessions", {
            "query": QUERY, "at": T0, "zone": ZHANG, "layer": LAYER, "subject_id": "http-s1",
        })
        self.assertEqual(st, 200, qr)
        self.assertEqual(qr["experiment_arm"], "treatment")
        self.assertEqual(qr["ranking_strategy"], CLN_STRATEGY_DIVERSITY)
        rid = qr["receipt"]["receipt_id"]

        st, chk = self._http("GET", f"/api/v1/receipts/{rid}")
        self.assertEqual(st, 200, chk)
        self.assertTrue(chk["valid"])

        # 到评估时刻重算熔断 -> 旧回执核验 409 且原因是策略停用。
        st, ev = self._http("POST", "/api/v1/experiment/evaluate", {"at": T_EVAL, "layer": LAYER})
        self.assertEqual(st, 200, ev)
        self.assertEqual(ev["report"]["tripped_scopes"], [f"{LAYER}\x1f{ZHANG}"])

        st, chk2 = self._http("GET", f"/api/v1/receipts/{rid}")
        self.assertEqual(st, 409)
        self.assertFalse(chk2["valid"])
        self.assertEqual(chk2["reason_code"], "CLN_STRATEGY_DISABLED")

        # 熔断范围内的新排班经同一原入口改用基线重排。
        st, qr2 = self._http("POST", "/api/v1/sessions", {
            "query": QUERY, "at": T_EVAL, "zone": ZHANG, "layer": LAYER, "subject_id": "http-s1",
        })
        self.assertEqual(st, 200, qr2)
        self.assertTrue(qr2["breaker_tripped"])
        self.assertEqual(qr2["experiment_arm"], "control")
        self.assertEqual(qr2["ranking_strategy"], CLN_STRATEGY_BASELINE)

        st, exp_status = self._http("GET", "/api/v1/experiment")
        self.assertEqual(st, 200)
        self.assertEqual(exp_status["breaker"]["tripped_count"], 1)

        st, routes = self._http("GET", "/routes")
        self.assertEqual(st, 200)
        paths = {r["path"] for r in routes["routes"]}
        self.assertIn("/api/v1/experiment/evaluate", paths)
        self.assertIn("/api/v1/breaker/scopes/reset", paths)


class TestExperimentCli(unittest.TestCase):
    def test_cli_experiment_status_evaluate_and_query(self) -> None:
        cli_db = str(Path(self._tmp_name()) / "cli_experiment.sqlite3")

        def _run(argv):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = run_cln_cli(["--db", cli_db, *argv])
            return rc, json.loads(buf.getvalue())

        rc, init = _run(["init-db"])
        self.assertEqual(rc, 0, init)

        rc, status = _run(["experiment-status"])
        self.assertEqual(rc, 0, status)
        self.assertIn("config", status)
        self.assertIn("breaker", status)

        # 直接用管道写入异常指标，再走 CLI 评估。
        store = ClinicWalLedger(Path(cli_db))
        try:
            load_cln_baseline_seed(store.connection)
            pipe = TherapyQueuePipeline(store)
            pipe.save_cln_experiment_config({"traffic_pct": 100, "min_exposures": 10}, T0)
            pipe.ingest_cln_telemetry(
                cln_metric("CLN-701", exposures=50, failures=20), T_ARR_ZHANG
            )
        finally:
            store.close()

        rc, ev = _run(["experiment-evaluate", "--at", T_EVAL, "--layer", LAYER])
        self.assertEqual(rc, 0, ev)
        self.assertIn(f"{LAYER}\x1f{ZHANG}", ev["report"]["tripped_scopes"])

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc_q = run_cln_cli([
                "--db", cli_db, "rerank-sessions", "--query", QUERY,
                "--at", T_EVAL, "--zone", ZHANG, "--layer", LAYER, "--subject-id", "cli-s1",
            ])
        self.assertEqual(rc_q, 0)
        qr = json.loads(buf.getvalue())
        self.assertTrue(qr["breaker_tripped"])
        self.assertEqual(qr["ranking_strategy"], CLN_STRATEGY_BASELINE)
        self.assertTrue(qr["receipt"]["receipt_id"])

    @staticmethod
    def _tmp_name() -> str:
        import tempfile as _tf

        return _tf.mkdtemp(prefix="clinicqueue-cli-exp-")


if __name__ == "__main__":
    unittest.main()
