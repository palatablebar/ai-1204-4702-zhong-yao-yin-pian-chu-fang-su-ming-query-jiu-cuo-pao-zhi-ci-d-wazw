"""端到端集成测试：CLI 子命令、HTTP 路由分发、脏数据退化、跨模块换版传播与反朴素反例。"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from herb_term_search.cli import build_runtime, main as cli_main
from herb_term_search.server import dispatch_request

SAMPLE_DIR = Path(__file__).resolve().parents[1] / "sample_data"


class TestEndToEnd(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "e2e.sqlite3"
        self.runtime = build_runtime(db_path=self.db_path, sample_dir=SAMPLE_DIR)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_cli_demo_and_degraded_subcommands_execute_cleanly(self) -> None:
        buf_demo = io.StringIO()
        with redirect_stdout(buf_demo):
            rc_demo = cli_main(["--db-path", str(self.db_path), "--sample-dir", str(SAMPLE_DIR), "demo"])
        self.assertEqual(rc_demo, 0)
        demo_out = json.loads(buf_demo.getvalue())
        self.assertEqual(demo_out["command"], "demo")
        self.assertEqual(demo_out["revision_switch"]["after_switch"]["cache_status"], "INVALIDATED_RECOMPUTED")
        self.assertEqual(
            demo_out["revision_switch"]["after_switch"]["route_status"],
            "ROUTE_BLOCKED_BANNED_ALIAS",
        )

        buf_deg = io.StringIO()
        with redirect_stdout(buf_deg):
            rc_deg = cli_main(["--db-path", str(self.db_path), "--sample-dir", str(SAMPLE_DIR), "degraded"])
        self.assertEqual(rc_deg, 0)
        deg_out = json.loads(buf_deg.getvalue())
        self.assertEqual(deg_out["case_count"], 8)
        by_id = {c["case_id"]: c for c in deg_out["cases"]}
        self.assertEqual(by_id["DIRTY-01"]["stem_orig_text"], "黃耆")
        self.assertEqual(by_id["DIRTY-05"]["route_status"], "ROUTE_DEGRADED_NO_MATCH")
        self.assertEqual(by_id["DIRTY-06"]["route_status"], "ROUTE_DEGRADED_EMPTY_QUERY")

    def test_cli_query_switch_version_and_audit_subcommands(self) -> None:
        buf_sw = io.StringIO()
        with redirect_stdout(buf_sw):
            rc = cli_main(
                [
                    "--db-path",
                    str(self.db_path),
                    "--sample-dir",
                    str(SAMPLE_DIR),
                    "switch-version",
                    "--at",
                    "2025-07-01T00:00:00Z",
                ]
            )
        self.assertEqual(rc, 0)
        sw_out = json.loads(buf_sw.getvalue())
        self.assertEqual(sw_out["activation"]["active_revision_id"], "CP-2025-R2")

        buf_q = io.StringIO()
        with redirect_stdout(buf_q):
            rc = cli_main(
                [
                    "--db-path",
                    str(self.db_path),
                    "--sample-dir",
                    str(SAMPLE_DIR),
                    "query",
                    "--text",
                    "生附子 9g（先煎）",
                ]
            )
        self.assertEqual(rc, 0)
        q_out = json.loads(buf_q.getvalue())
        self.assertTrue(q_out["decision"]["intercepted"])

        buf_a = io.StringIO()
        with redirect_stdout(buf_a):
            rc = cli_main(
                [
                    "--db-path",
                    str(self.db_path),
                    "--sample-dir",
                    str(SAMPLE_DIR),
                    "audit",
                    "--intercepted-only",
                    "--reconcile",
                    "CP-2020-R1",
                    "CP-2025-R2",
                ]
            )
        self.assertEqual(rc, 0)
        a_out = json.loads(buf_a.getvalue())
        self.assertGreaterEqual(len(a_out["tickets"]), 1)
        self.assertGreaterEqual(a_out["reconciliation"]["newly_intercepted_count"], 3)

    def test_http_dispatch_healthz_routes_query_and_revision_propagation(self) -> None:
        code, health = dispatch_request(self.runtime, "GET", "/healthz")
        self.assertEqual(code, 200)
        self.assertEqual(health["status"], "ok")
        self.assertEqual(health["journal_mode"].lower(), "wal")

        code, routes = dispatch_request(self.runtime, "GET", "/routes")
        self.assertEqual(code, 200)
        paths = {r["path"] for r in routes["routes"]}
        self.assertIn("/api/query", paths)
        self.assertIn("/api/revisions/activate", paths)

        code, q1 = dispatch_request(
            self.runtime,
            "POST",
            "/api/query",
            json.dumps({"query": "木通 6g"}).encode("utf-8"),
        )
        self.assertEqual(code, 200)
        self.assertEqual(q1["decision"]["route_status"], "ROUTE_OK")

        code, act = dispatch_request(
            self.runtime,
            "POST",
            "/api/revisions/activate",
            json.dumps({"revision_id": "CP-2025-R2"}).encode("utf-8"),
        )
        self.assertEqual(code, 200)
        self.assertGreaterEqual(act["activation"]["invalidated_cache_rows"], 1)

        code, q2 = dispatch_request(
            self.runtime,
            "POST",
            "/api/query",
            json.dumps({"query": "木通 6g"}).encode("utf-8"),
        )
        self.assertEqual(code, 200)
        self.assertEqual(q2["decision"]["cache_status"], "INVALIDATED_RECOMPUTED")
        self.assertEqual(q2["decision"]["route_status"], "ROUTE_BLOCKED_BANNED_ALIAS")

    def test_http_banned_alias_post_propagates_to_query_and_audits(self) -> None:
        dispatch_request(
            self.runtime,
            "POST",
            "/api/query",
            json.dumps({"query": "于术 10g"}).encode("utf-8"),
        )
        code, ban_resp = dispatch_request(
            self.runtime,
            "POST",
            "/api/banned-aliases",
            json.dumps(
                {
                    "alias": "于术",
                    "reason": "抽检临时暂停俗名于术直接调剂",
                    "notice_id": "QA-HOLD-01",
                    "suggested_canonical": "白术",
                }
            ).encode("utf-8"),
        )
        self.assertEqual(code, 200)
        self.assertGreaterEqual(ban_resp["invalidated_cache_rows"], 1)

        code, q_after = dispatch_request(
            self.runtime,
            "POST",
            "/api/query",
            json.dumps({"query": "于术 10g"}).encode("utf-8"),
        )
        self.assertEqual(code, 200)
        self.assertTrue(q_after["decision"]["intercepted"])

        code, audits = dispatch_request(self.runtime, "GET", "/api/audits?intercepted_only=true")
        self.assertEqual(code, 200)
        self.assertGreaterEqual(len(audits["tickets"]), 1)

    def test_http_reconcile_and_error_handling(self) -> None:
        code, rec = dispatch_request(
            self.runtime,
            "POST",
            "/api/audits/reconcile",
            json.dumps(
                {
                    "from_revision": "CP-2020-R1",
                    "to_revision": "CP-2025-R2",
                    "queries": ["木通 6g", "蜜炙北芪 15g"],
                }
            ).encode("utf-8"),
        )
        self.assertEqual(code, 200)
        self.assertEqual(rec["reconciliation"]["newly_intercepted_count"], 1)

        code_400, _ = dispatch_request(self.runtime, "POST", "/api/query", b"{}")
        self.assertEqual(code_400, 400)
        code_404, _ = dispatch_request(self.runtime, "GET", "/api/nonexistent")
        self.assertEqual(code_404, 404)

    def test_anti_naive_counterexample_combined_traps(self) -> None:
        # 反朴素综合反例：同时含全角/零宽/异体字 + 禁用别名 + 换版缓存失效（TRAP-45 + TRAP-19 + TRAP-54）
        raw_ban = "\u3000關木通\u200b　６ｇ（先煎）"
        decision, ticket = self.runtime.audit.execute_and_audit(raw_ban)
        self.assertTrue(decision.intercepted)
        self.assertEqual(decision.route_status, "ROUTE_BLOCKED_BANNED_ALIAS")
        self.assertEqual(decision.stem_orig_text, "關木通")
        s_idx, e_idx = decision.stem_orig_span
        self.assertEqual(raw_ban[s_idx:e_idx], "關木通")
        assert ticket.intercept_order is not None
        self.assertEqual(ticket.intercept_order.offending_raw_slice, "關木通")


if __name__ == "__main__":
    unittest.main()
