"""纯标准库 HTTP 诊断与处方检索改写 API 服务（ThreadingHTTPServer）。"""

from __future__ import annotations

import argparse
import json
import os
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from herb_term_search.cli import EngineRuntime, build_runtime
from herb_term_search.materia_dict.contracts import BannedAliasNotice

API_ROUTES: tuple[dict[str, str], ...] = (
    {"method": "GET", "path": "/healthz", "summary": "服务健康检查与 SQLite WAL 状态"},
    {"method": "GET", "path": "/routes", "summary": "列出全部可用 HTTP 路由"},
    {"method": "GET", "path": "/api/revisions", "summary": "查看炮制词典版本时间窗与重叠冲突"},
    {"method": "POST", "path": "/api/revisions/activate", "summary": "纯激活指针切换版本（只改激活版本，窗口重叠不阻断）并自动失效陈旧缓存"},
    {"method": "POST", "path": "/api/revisions/replay", "summary": "回放历史审方单并做版本归因（历史审方参与回放）"},
    {"method": "POST", "path": "/api/revisions/promote", "summary": "带窗口重叠/回放归因护栏的换版，失败保留上一版并返回阻断原因"},
    {"method": "POST", "path": "/api/query", "summary": "处方俗名清洗、束搜索归一、规则裁决并落库审计单"},
    {"method": "POST", "path": "/api/banned-aliases", "summary": "新增或更新禁用混淆别名通告并传播缓存失效"},
    {"method": "GET", "path": "/api/audits", "summary": "查询改写审计记录与禁用别名拦截单"},
    {"method": "GET", "path": "/api/audits/evidence", "summary": "查询回放归因/改判/状态流转/换版闸门审方存证"},
    {"method": "POST", "path": "/api/audits/reconcile", "summary": "执行双版本换版影响对账"},
    {"method": "POST", "path": "/api/audits/replay", "summary": "回放历史审方单并做版本归因（/api/revisions/replay 的审计域别名）"},
    {"method": "POST", "path": "/api/audits/rejudge", "summary": "规则更新后按单据状态裁决重判旧单，改判与归因写入审方存证"},
    {"method": "POST", "path": "/api/audits/status", "summary": "流转审计单单据状态（待调剂/调剂中/已完成/拦截/人工复核）"},
)


def _json_response(status_code: int, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return status_code, payload


def _parse_json_body(body_bytes: bytes) -> dict[str, Any]:
    if not body_bytes:
        return {}
    decoded = body_bytes.decode("utf-8").strip()
    if not decoded:
        return {}
    data = json.loads(decoded)
    if not isinstance(data, dict):
        raise ValueError("JSON body must be an object")
    return data


def dispatch_request(
    runtime: EngineRuntime,
    method: str,
    raw_path: str,
    body_bytes: bytes = b"",
) -> tuple[int, dict[str, Any]]:
    """无网络依赖的路由分发函数，既供 HTTPHandler 调用，也便于单测直接验证。"""
    parsed = urlparse(raw_path)
    path = parsed.path.rstrip("/") or "/"
    query_params = parse_qs(parsed.query)
    verb = method.upper()

    try:
        if verb == "GET" and path == "/healthz":
            snap = runtime.store.get_state_snapshot()
            return _json_response(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "journal_mode": runtime.store.get_journal_mode(),
                    "active_revision_id": snap.active_revision_id,
                    "generation_seq": snap.generation_seq,
                    "state_fingerprint": snap.state_fingerprint,
                    "entry_count": snap.entry_count,
                    "banned_alias_count": snap.banned_alias_count,
                },
            )

        if verb == "GET" and path == "/routes":
            return _json_response(HTTPStatus.OK, {"routes": list(API_ROUTES)})

        if verb == "GET" and path == "/api/revisions":
            include_drafts = query_params.get("include_drafts", ["false"])[0].lower() == "true"
            at_ts = query_params.get("at", [None])[0]
            revisions = [r.to_dict() for r in runtime.release_window.list_revisions()]
            conflicts = [
                c.to_dict()
                for c in runtime.release_window.check_overlaps(include_drafts=include_drafts)
            ]
            payload: dict[str, Any] = {
                "active_revision_id": runtime.release_window.get_active_revision_id(),
                "revisions": revisions,
                "overlap_conflicts": conflicts,
            }
            if at_ts:
                payload["timestamp_resolution"] = runtime.release_window.resolve_for_timestamp(
                    at_ts, include_drafts=include_drafts
                ).to_dict()
            return _json_response(HTTPStatus.OK, payload)

        if verb == "POST" and path == "/api/revisions/activate":
            body = _parse_json_body(body_bytes)
            at_ts = body.get("at")
            rev_id = body.get("revision_id")
            if at_ts and not rev_id:
                res = runtime.release_window.resolve_for_timestamp(str(at_ts))
                if not res.resolved_revision_id:
                    return _json_response(
                        HTTPStatus.CONFLICT,
                        {"error": "No effective revision at timestamp", "resolution": res.to_dict()},
                    )
                rev_id = res.resolved_revision_id
            if not rev_id:
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": "Missing revision_id or at"})
            report = runtime.release_window.activate_revision(
                str(rev_id),
                allow_draft=bool(body.get("allow_draft", False)),
            )
            return _json_response(HTTPStatus.OK, {"activation": report.to_dict()})

        if verb == "POST" and path in {"/api/revisions/replay", "/api/audits/replay"}:
            body = _parse_json_body(body_bytes)
            ticket_ids = body.get("ticket_ids") or body.get("ticket_id")
            if isinstance(ticket_ids, str):
                ticket_ids = [ticket_ids]
            report = runtime.audit.replay_historical_tickets(
                ticket_ids=[str(x) for x in ticket_ids] if isinstance(ticket_ids, list) else None,
                target_revision=str(body["target_revision"]) if body.get("target_revision") else None,
                limit=int(body.get("limit", 500)),
            )
            return _json_response(HTTPStatus.OK, {"replay": report.to_dict()})

        if verb == "POST" and path in {
            "/api/revisions/promote",
            "/api/revisions/switch-with-replay",
            "/api/revisions/guarded-activate",
        }:
            body = _parse_json_body(body_bytes)
            candidate = body.get("revision_id") or body.get("candidate_revision") or body.get("candidate")
            if not candidate:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "Missing field: revision_id (candidate revision)"},
                )
            ticket_ids = body.get("ticket_ids") or body.get("ticket_id")
            if isinstance(ticket_ids, str):
                ticket_ids = [ticket_ids]
            replay_queries = body.get("replay_queries") or body.get("queries")
            gate = runtime.audit.guarded_activate_revision(
                str(candidate),
                ticket_ids=[str(x) for x in ticket_ids] if isinstance(ticket_ids, list) else None,
                replay_queries=[str(q) for q in replay_queries] if isinstance(replay_queries, list) else None,
                limit=int(body.get("limit", 500)),
            )
            status_code = HTTPStatus.OK if gate.accepted else HTTPStatus.CONFLICT
            return _json_response(
                status_code,
                {
                    "ok": gate.accepted,
                    "accepted": gate.accepted,
                    "blocked": not gate.accepted,
                    "gate": gate.to_dict(),
                    "blocking_reasons": [r.to_dict() for r in gate.blocking_reasons],
                },
            )

        if verb == "POST" and path == "/api/query":
            body = _parse_json_body(body_bytes)
            raw_query = body.get("query")
            if raw_query is None:
                return _json_response(HTTPStatus.BAD_REQUEST, {"error": "Missing field: query"})
            use_cache = bool(body.get("use_cache", True))
            decision, ticket = runtime.audit.execute_and_audit(str(raw_query), use_cache=use_cache)
            return _json_response(
                HTTPStatus.OK,
                {"decision": decision.to_dict(), "ticket": ticket.to_dict()},
            )

        if verb == "POST" and path == "/api/banned-aliases":
            body = _parse_json_body(body_bytes)
            alias = str(body.get("alias", "")).strip()
            reason = str(body.get("reason", "")).strip()
            if not alias or not reason:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "Fields 'alias' and 'reason' are required"},
                )
            notice = BannedAliasNotice(
                alias=alias,
                reason=reason,
                risk_level=str(body.get("risk_level", "HIGH")),
                notice_id=str(body.get("notice_id", "MANUAL-NOTICE")),
                suggested_canonical=str(body.get("suggested_canonical", "")),
                introduced_in_revision=str(
                    body.get("introduced_in_revision", runtime.release_window.get_active_revision_id())
                ),
                active=bool(body.get("active", True)),
            )
            gen_seq, fingerprint, invalidated = runtime.materia_dict.upsert_banned_alias(notice)
            return _json_response(
                HTTPStatus.OK,
                {
                    "notice": notice.to_dict(),
                    "generation_seq": gen_seq,
                    "state_fingerprint": fingerprint,
                    "invalidated_cache_rows": invalidated,
                },
            )

        if verb == "GET" and path == "/api/audits":
            limit = int(query_params.get("limit", ["30"])[0])
            intercepted_only = query_params.get("intercepted_only", ["false"])[0].lower() == "true"
            rev_filter = query_params.get("revision_id", [None])[0]
            tickets = runtime.audit.list_audit_tickets(
                limit=limit,
                intercepted_only=intercepted_only,
                revision_id=rev_filter,
            )
            return _json_response(
                HTTPStatus.OK,
                {
                    "summary": runtime.audit.summary_stats(),
                    "tickets": [t.to_dict() for t in tickets],
                },
            )

        if verb == "POST" and path == "/api/audits/reconcile":
            body = _parse_json_body(body_bytes)
            from_rev = str(body.get("from_revision", "CP-2020-R1"))
            to_rev = str(body.get("to_revision", "CP-2025-R2"))
            queries = body.get("queries")
            if not isinstance(queries, list) or not queries:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "Field 'queries' must be a non-empty list of strings"},
                )
            report = runtime.audit.reconcile_revisions(
                from_revision=from_rev,
                to_revision=to_rev,
                probe_queries=[str(q) for q in queries],
            )
            return _json_response(HTTPStatus.OK, {"reconciliation": report.to_dict()})

        if verb == "GET" and path == "/api/audits/evidence":
            ticket_id = query_params.get("ticket_id", [None])[0]
            evidence_type = query_params.get("evidence_type", [None])[0]
            limit = int(query_params.get("limit", ["100"])[0])
            records = runtime.audit.list_evidence(
                ticket_id=ticket_id,
                evidence_type=evidence_type,
                limit=limit,
            )
            return _json_response(
                HTTPStatus.OK,
                {"evidence": [record.to_dict() for record in records], "count": len(records)},
            )

        if verb == "POST" and path == "/api/audits/rejudge":
            body = _parse_json_body(body_bytes)
            ticket_ids = body.get("ticket_ids") or body.get("ticket_id")
            if isinstance(ticket_ids, str):
                ticket_ids = [ticket_ids]
            report = runtime.audit.rejudge_historical_tickets(
                target_revision=str(body["target_revision"]) if body.get("target_revision") else None,
                ticket_ids=[str(x) for x in ticket_ids] if isinstance(ticket_ids, list) else None,
                limit=int(body.get("limit", 500)),
            )
            return _json_response(HTTPStatus.OK, {"rejudge": report.to_dict()})

        if verb == "POST" and path in {"/api/audits/status", "/api/audits/update-status"}:
            body = _parse_json_body(body_bytes)
            ticket_id = body.get("ticket_id")
            document_status = body.get("document_status") or body.get("status")
            if not ticket_id or not document_status:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "Fields 'ticket_id' and 'document_status' are required"},
                )
            ticket = runtime.audit.set_ticket_document_status(
                str(ticket_id),
                str(document_status),
                note=str(body.get("note", "")),
            )
            return _json_response(HTTPStatus.OK, {"ticket": ticket.to_dict()})

        return _json_response(HTTPStatus.NOT_FOUND, {"error": f"Route not found: {verb} {path}"})
    except KeyError as exc:
        return _json_response(HTTPStatus.NOT_FOUND, {"error": str(exc)})
    except (ValueError, json.JSONDecodeError) as exc:
        return _json_response(HTTPStatus.BAD_REQUEST, {"error": str(exc)})


def create_server(
    host: str,
    port: int,
    runtime: EngineRuntime,
) -> ThreadingHTTPServer:
    class HerbTermHandler(BaseHTTPRequestHandler):
        def _handle(self, method: str) -> None:
            length = int(self.headers.get("Content-Length", "0") or "0")
            body = self.rfile.read(length) if length > 0 else b""
            status, payload = dispatch_request(runtime, method, self.path, body)
            encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self) -> None:
            self._handle("GET")

        def do_POST(self) -> None:
            self._handle("POST")

        def log_message(self, format: str, *args: Any) -> None:
            return

    return ThreadingHTTPServer((host, port), HerbTermHandler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="中药饮片处方检索改写与词典换版 HTTP 服务")
    parser.add_argument("--host", default=os.environ.get("HERB_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("HERB_PORT", "8000")))
    parser.add_argument("--db-path", default=None)
    parser.add_argument("--sample-dir", default=None)
    args = parser.parse_args(argv)

    runtime = build_runtime(db_path=args.db_path, sample_dir=args.sample_dir)
    server = create_server(args.host, args.port, runtime)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
