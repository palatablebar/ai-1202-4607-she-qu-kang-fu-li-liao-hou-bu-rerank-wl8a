"""社区康复理疗候补重排标准库 ThreadingHTTPServer HTTP API 服务。"""

from __future__ import annotations

import json
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple

from clinicqueue.pipeline import (
    RehabSlotPipelineConflictError,
    RehabSlotPipelineStaleReceiptError,
    TherapyQueuePipeline,
)

CLN_ROUTES: Tuple[Dict[str, str], ...] = (
    {"method": "GET", "path": "/healthz", "summary": "服务健康检查与四维世代快照"},
    {"method": "GET", "path": "/routes", "summary": "列出全部已注册 HTTP 路由"},
    {"method": "GET", "path": "/api/v1/editions", "summary": "查询词典、目录、限制与遥测世代"},
    {"method": "GET", "path": "/api/v1/sessions", "summary": "按查询参数执行社区康复理疗候补重排"},
    {"method": "POST", "path": "/api/v1/sessions", "summary": "按 JSON 请求体执行社区康复理疗候补重排"},
    {"method": "GET", "path": "/api/v1/lexicon", "summary": "列出当前词典规则"},
    {"method": "POST", "path": "/api/v1/lexicon", "summary": "新增或更新词典规则并推进世代"},
    {"method": "GET", "path": "/api/v1/catalog", "summary": "列出在线主目录记录"},
    {"method": "POST", "path": "/api/v1/catalog/stage", "summary": "暂存目录变更批次并隔离坏行"},
    {"method": "POST", "path": "/api/v1/catalog/publish", "summary": "按乐观锁签发暂存批次"},
    {"method": "POST", "path": "/api/v1/catalog/restore", "summary": "按乐观锁回滚至历史目录世代"},
    {"method": "POST", "path": "/api/v1/restrictions", "summary": "设置或解除禁售/停权约束"},
    {"method": "POST", "path": "/api/v1/grants", "summary": "更新或撤销会话/文档访问授权"},
    {"method": "POST", "path": "/api/v1/telemetry", "summary": "写入双时点遥测或实验指标读数"},
    {"method": "GET", "path": "/api/v1/experiment", "summary": "查询实验分流配置与技师组熔断范围台账"},
    {"method": "POST", "path": "/api/v1/experiment/config", "summary": "更新实验分流比例与熔断阈值配置"},
    {"method": "POST", "path": "/api/v1/experiment/evaluate", "summary": "按查询时点重算分层熔断范围（迟到记录不触发）"},
    {"method": "POST", "path": "/api/v1/experiment/rollback", "summary": "全局停用指定排序策略（仅该策略旧回执失效）"},
    {"method": "POST", "path": "/api/v1/experiment/restore", "summary": "恢复被全局停用的排序策略"},
    {"method": "POST", "path": "/api/v1/breaker/trip", "summary": "手工触发全局保护熔断"},
    {"method": "POST", "path": "/api/v1/breaker/reset", "summary": "重置全局保护熔断开关"},
    {"method": "POST", "path": "/api/v1/breaker/scopes/trip", "summary": "手工熔断指定实验层+技师组范围"},
    {"method": "POST", "path": "/api/v1/breaker/scopes/reset", "summary": "复位技师组粒度熔断范围"},
    {"method": "GET", "path": "/api/v1/receipts/<receipt_id>", "summary": "核验历史回执是否仍与在线世代一致"},
    {"method": "POST", "path": "/api/v1/receipts/<receipt_id>/feedback", "summary": "提交绑定回执的业务反馈（陈旧回执返回 409）"},
)


class RehabSlotHttpServer(ThreadingHTTPServer):
    """持有社区康复理疗候补重排管道实例的多线程标准库 HTTP 服务器。"""

    allow_reuse_address = True

    def __init__(self, server_address: Tuple[str, int], pipeline: TherapyQueuePipeline) -> None:
        self.cln_pipeline = pipeline
        super().__init__(server_address, RehabSlotRequestHandler)


class RehabSlotRequestHandler(BaseHTTPRequestHandler):
    """处理社区康复理疗候补重排全部 JSON HTTP 请求并统一映射业务状态码。"""

    server_version = "clinicqueue-stdlib/1.0"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_cln_json(self, status: int, body: Dict[str, Any]) -> None:
        raw = json.dumps(body, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(int(status))
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("X-Service-Package", "clinicqueue")
        self.end_headers()
        self.wfile.write(raw)

    def _read_cln_body(self) -> Dict[str, Any]:
        raw_len = self.headers.get("Content-Length", "0").strip()
        try:
            size = int(raw_len)
        except ValueError as exc:
            raise ValueError("CLN_INVALID_CONTENT_LENGTH") from exc
        if size <= 0:
            return {}
        if size > 1_048_576:
            raise ValueError("CLN_PAYLOAD_TOO_LARGE")
        blob = self.rfile.read(size)
        try:
            parsed = json.loads(blob.decode("utf-8"))
        except Exception as exc:
            raise ValueError("CLN_INVALID_JSON") from exc
        if not isinstance(parsed, dict):
            raise ValueError("CLN_BODY_MUST_BE_OBJECT")
        return parsed

    @property
    def _pipe(self) -> TherapyQueuePipeline:
        return self.server.cln_pipeline  # type: ignore[attr-defined]

    def do_GET(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        route = parsed.path.rstrip("/") or "/"
        qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)

        if route == "/healthz":
            status = self._pipe.read_cln_status()
            status["status"] = "ok"
            self._send_cln_json(HTTPStatus.OK, status)
            return

        if route == "/routes":
            self._send_cln_json(
                HTTPStatus.OK,
                {"service": "clinicqueue", "routes": list(CLN_ROUTES)},
            )
            return

        if route == "/api/v1/editions":
            status = self._pipe.read_cln_status()
            self._send_cln_json(
                HTTPStatus.OK,
                {
                    "service": "clinicqueue",
                    "editions": status["editions"],
                    "active_schema": status["active_schema"],
                    "breaker_tripped": status["breaker_tripped"],
                },
            )
            return

        if route == "/api/v1/lexicon":
            self._send_cln_json(
                HTTPStatus.OK,
                {"rules": self._pipe.list_cln_lexicon_rules()},
            )
            return

        if route == "/api/v1/experiment":
            self._send_cln_json(HTTPStatus.OK, self._pipe.get_cln_experiment_status())
            return

        if route == "/api/v1/catalog":
            self._send_cln_json(
                HTTPStatus.OK,
                {"sessions": self._pipe.list_cln_catalog_items()},
            )
            return

        if route == "/api/v1/sessions":
            q_text = qs.get("q", qs.get("query", [""]))[0]
            at = qs.get("at", ["2026-12-02T10:00:00Z"])[0] or "2026-12-02T10:00:00Z"
            zone = qs.get("zone", qs.get("therapist_group", [""]))[0]
            user_id = qs.get("user_id", [""])[0] or None
            subject_id = qs.get("subject_id", [""])[0]
            layer = qs.get("layer", [""])[0]
            try:
                limit = max(1, min(20, int(qs.get("limit", ["5"])[0])))
            except ValueError:
                limit = 5
            result = self._pipe.execute_cln_query(
                query_text=q_text,
                at=at,
                zone=zone,
                limit=limit,
                user_id=user_id,
                subject_id=subject_id,
                layer=layer,
            )
            self._send_cln_json(HTTPStatus.OK, result)
            return

        if route.startswith("/api/v1/receipts/"):
            rid = urllib.parse.unquote(route[len("/api/v1/receipts/"):])
            if "/" not in rid and rid:
                chk = self._pipe.verify_cln_receipt(rid)
                code = HTTPStatus.OK if chk["valid"] else HTTPStatus.CONFLICT
                if chk["reason_code"] == "CLN_RECEIPT_NOT_FOUND":
                    code = HTTPStatus.NOT_FOUND
                self._send_cln_json(code, chk)
                return

        self._send_cln_json(
            HTTPStatus.NOT_FOUND,
            {"error": "CLN_ROUTE_NOT_FOUND", "path": route},
        )

    def do_POST(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        route = parsed.path.rstrip("/") or "/"
        try:
            body = self._read_cln_body()
        except ValueError as exc:
            self._send_cln_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        at = str(body.get("at", "2026-12-02T10:00:00Z"))
        try:
            if route == "/api/v1/sessions":
                hist_raw = body.get("history")
                hist_list: Optional[List[str]] = [str(x) for x in hist_raw] if isinstance(hist_raw, list) else None
                res = self._pipe.execute_cln_query(
                    query_text=str(body.get("query", body.get("text", ""))),
                    at=at,
                    zone=str(body.get("zone", body.get("therapist_group", ""))),
                    limit=max(1, min(20, int(body.get("limit", 5)))),
                    user_id=str(body["user_id"]) if body.get("user_id") else None,
                    subject_id=str(body.get("subject_id", "")),
                    layer=str(body.get("layer", "")),
                    history=hist_list,
                )
                self._send_cln_json(HTTPStatus.OK, res)
                return

            if route == "/api/v1/lexicon":
                res = self._pipe.upsert_cln_lexicon_rule(body, at=at)
                self._send_cln_json(HTTPStatus.OK, res)
                return

            if route == "/api/v1/catalog/stage":
                rows = body.get("rows", [])
                if not isinstance(rows, list):
                    raise ValueError("CLN_ROWS_MUST_BE_LIST")
                res = self._pipe.stage_cln_catalog_batch(
                    batch_id=str(body.get("batch_id", "")),
                    rows=rows,
                    at=at,
                )
                self._send_cln_json(HTTPStatus.OK, res)
                return

            if route == "/api/v1/catalog/publish":
                res = self._pipe.publish_cln_catalog_batch(
                    batch_id=str(body.get("batch_id", "")),
                    expected_generation=int(body.get("expected_generation", 0)),
                    at=at,
                )
                self._send_cln_json(HTTPStatus.OK, res)
                return

            if route == "/api/v1/catalog/restore":
                res = self._pipe.restore_cln_catalog_generation(
                    target_generation=int(body.get("target_generation", 0)),
                    expected_generation=int(body.get("expected_generation", 0)),
                    at=at,
                )
                self._send_cln_json(HTTPStatus.OK, res)
                return

            if route == "/api/v1/restrictions":
                res = self._pipe.set_cln_restriction(body, at=at)
                self._send_cln_json(HTTPStatus.OK, res)
                return

            if route == "/api/v1/grants":
                res = self._pipe.upsert_cln_grant(body, at=at)
                self._send_cln_json(HTTPStatus.OK, res)
                return

            if route == "/api/v1/telemetry":
                res = self._pipe.ingest_cln_telemetry(body, at=at)
                self._send_cln_json(HTTPStatus.OK, res)
                return

            if route == "/api/v1/experiment/config":
                res = self._pipe.save_cln_experiment_config(body, at=at)
                self._send_cln_json(HTTPStatus.OK, res)
                return

            if route == "/api/v1/experiment/evaluate":
                res = self._pipe.evaluate_cln_experiment(
                    at=str(body.get("at", at)),
                    layer=str(body.get("layer", "")),
                    persist=bool(body.get("persist", True)),
                )
                self._send_cln_json(HTTPStatus.OK, res)
                return

            if route == "/api/v1/experiment/rollback":
                res = self._pipe.rollback_cln_ranking_strategy(
                    strategy=str(body.get("strategy", "cln_diversity_mmr_v1")),
                    reason=str(body.get("reason", "CLN_MANUAL_STRATEGY_ROLLBACK")),
                    at=at,
                )
                self._send_cln_json(HTTPStatus.OK, res)
                return

            if route == "/api/v1/experiment/restore":
                res = self._pipe.restore_cln_ranking_strategy(
                    strategy=str(body.get("strategy", "cln_diversity_mmr_v1")),
                    at=at,
                )
                self._send_cln_json(HTTPStatus.OK, res)
                return

            if route == "/api/v1/breaker/trip":
                res = self._pipe.trip_cln_breaker(str(body.get("reason", "CLN_MANUAL_TRIP")), at=at)
                self._send_cln_json(HTTPStatus.OK, res)
                return

            if route == "/api/v1/breaker/reset":
                res = self._pipe.reset_cln_breaker(at=at)
                self._send_cln_json(HTTPStatus.OK, res)
                return

            if route == "/api/v1/breaker/scopes/trip":
                res = self._pipe.trip_cln_breaker_scope(
                    layer=str(body.get("layer", "")),
                    therapist_group=str(body.get("therapist_group", body.get("zone", ""))),
                    reason=str(body.get("reason", "CLN_MANUAL_SCOPE_TRIP")),
                    at=at,
                    exposures=int(body.get("exposures", 0)),
                    failures=int(body.get("failures", 0)),
                    failure_rate=float(body.get("failure_rate", 0.0)),
                )
                self._send_cln_json(HTTPStatus.OK, res)
                return

            if route == "/api/v1/breaker/scopes/reset":
                res = self._pipe.reset_cln_breaker_scopes(
                    at=at,
                    layer=str(body.get("layer", "")),
                    therapist_group=str(body.get("therapist_group", body.get("zone", ""))),
                )
                self._send_cln_json(HTTPStatus.OK, res)
                return

            if route.startswith("/api/v1/receipts/") and route.endswith("/feedback"):
                rid = urllib.parse.unquote(route[len("/api/v1/receipts/"):-len("/feedback")])
                res = self._pipe.submit_cln_feedback(
                    receipt_id=rid,
                    note=str(body.get("note", "verified")),
                    at=at,
                )
                self._send_cln_json(HTTPStatus.OK, res)
                return

            self._send_cln_json(
                HTTPStatus.NOT_FOUND,
                {"error": "CLN_ROUTE_NOT_FOUND", "path": route},
            )
        except RehabSlotPipelineConflictError as exc:
            self._send_cln_json(HTTPStatus.CONFLICT, {"error": str(exc), "conflict": True})
        except RehabSlotPipelineStaleReceiptError as exc:
            self._send_cln_json(
                HTTPStatus.CONFLICT,
                {
                    "error": "CLN_STALE_RECEIPT",
                    "check": exc.cln_check.serialize_cln_check(),
                },
            )
        except (ValueError, KeyError, TypeError) as exc:
            self._send_cln_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})


def create_cln_http_server(host: str, port: int, pipeline: TherapyQueuePipeline) -> RehabSlotHttpServer:
    """构造可立即 serve_forever 或由测试线程托管的 HTTP 服务器实例。"""
    return RehabSlotHttpServer((host, int(port)), pipeline)
