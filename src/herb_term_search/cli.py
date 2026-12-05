"""命令行入口：支持 demo / degraded / switch-version / query / audit 五个子命令。"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from herb_term_search.conflict_resolver.service import ConflictResolverService
from herb_term_search.core.pharmacopoeia_store import PharmacopoeiaStore
from herb_term_search.dispense_audit.service import DispenseAuditService
from herb_term_search.dosage_parser.service import DosageParserService
from herb_term_search.fallback_router.service import FallbackRouterService
from herb_term_search.materia_dict.service import MateriaDictService
from herb_term_search.release_window.service import ReleaseWindowService
from herb_term_search.revision_replay import RevisionReplayService
from herb_term_search.script_cleaner.service import ScriptCleanerService


@dataclass
class EngineRuntime:
    store: PharmacopoeiaStore
    cleaner: ScriptCleanerService
    materia_dict: MateriaDictService
    release_window: ReleaseWindowService
    dosage_parser: DosageParserService
    conflict_resolver: ConflictResolverService
    router: FallbackRouterService
    audit: DispenseAuditService
    replay: RevisionReplayService
    sample_dir: Path
    config_path: Path


def default_project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def build_runtime(
    db_path: str | Path | None = None,
    sample_dir: str | Path | None = None,
    config_path: str | Path | None = None,
    auto_seed: bool = True,
) -> EngineRuntime:
    root = default_project_root()
    resolved_db = Path(
        db_path
        or os.environ.get("HERB_DB_PATH")
        or (root / "data" / "pharmacopoeia.sqlite3")
    )
    resolved_samples = Path(
        sample_dir
        or os.environ.get("HERB_SAMPLE_DIR")
        or (root / "sample_data")
    )
    resolved_config = Path(
        config_path
        or os.environ.get("HERB_CONFIG_PATH")
        or (root / "configs" / "dispense_rules.json")
    )

    beam_cfg = {"beam_width": 6, "max_steps": 4, "length_penalty_alpha": 0.7, "softmax_temperature": 1.0}
    routing_cfg = {"min_confidence": 0.35}
    if resolved_config.is_file():
        cfg = json.loads(resolved_config.read_text(encoding="utf-8"))
        beam_cfg.update(cfg.get("beam_search", {}))
        routing_cfg.update(cfg.get("routing_thresholds", {}))

    store = PharmacopoeiaStore(resolved_db)
    cleaner = ScriptCleanerService()
    materia_dict = MateriaDictService(store=store, cleaner=cleaner)
    release_window = ReleaseWindowService(store=store)
    dosage_parser = DosageParserService(
        cleaner=cleaner,
        materia_dict=materia_dict,
        beam_width=int(beam_cfg["beam_width"]),
        max_steps=int(beam_cfg["max_steps"]),
        length_penalty_alpha=float(beam_cfg["length_penalty_alpha"]),
    )
    conflict_resolver = ConflictResolverService(
        store=store,
        materia_dict=materia_dict,
        release_window=release_window,
    )
    router = FallbackRouterService(
        store=store,
        dosage_parser=dosage_parser,
        conflict_resolver=conflict_resolver,
        release_window=release_window,
        materia_dict=materia_dict,
        temperature=float(beam_cfg["softmax_temperature"]),
        min_confidence=float(routing_cfg["min_confidence"]),
    )
    audit = DispenseAuditService(
        store=store,
        router=router,
        release_window=release_window,
    )
    replay_service = RevisionReplayService(audit)

    runtime = EngineRuntime(
        store=store,
        cleaner=cleaner,
        materia_dict=materia_dict,
        release_window=release_window,
        dosage_parser=dosage_parser,
        conflict_resolver=conflict_resolver,
        router=router,
        audit=audit,
        replay=replay_service,
        sample_dir=resolved_samples,
        config_path=resolved_config,
    )
    if auto_seed and store.get_state_snapshot().entry_count == 0:
        seed_sample_state(runtime)
    return runtime


def seed_sample_state(runtime: EngineRuntime) -> dict[str, Any]:
    catalog_path = runtime.sample_dir / "pharmacopoeia_catalog.json"
    schedule_path = runtime.sample_dir / "revision_rollout_schedule.json"
    rules_path = runtime.sample_dir / "conflict_rules_pack.json"

    catalog_stats = runtime.materia_dict.load_catalog_file(catalog_path)
    schedule_stats = runtime.release_window.load_schedule_file(schedule_path)
    rules_loaded = runtime.conflict_resolver.load_rules_file(rules_path)
    runtime.release_window.activate_revision("CP-2020-R1")
    return {
        "catalog": catalog_stats,
        "schedule": schedule_stats,
        "rules_loaded": rules_loaded,
    }


def run_demo_command(runtime: EngineRuntime) -> dict[str, Any]:
    catalog = json.loads((runtime.sample_dir / "pharmacopoeia_catalog.json").read_text(encoding="utf-8"))
    schedule = json.loads((runtime.sample_dir / "revision_rollout_schedule.json").read_text(encoding="utf-8"))

    runtime.release_window.activate_revision("CP-2020-R1")
    prescriptions = catalog.get("sample_prescriptions", [])
    r1_results = []
    for text in prescriptions:
        decision, ticket = runtime.audit.execute_and_audit(text)
        r1_results.append(
            {
                "ticket_id": ticket.ticket_id,
                "raw_query": decision.raw_query,
                "canonical_herb": decision.selected_canonical,
                "processing_method": decision.selected_method,
                "dosage_grams": decision.dosage_grams,
                "route_status": decision.route_status,
                "cache_status": decision.cache_status,
            }
        )

    # 预热 CP-2020-R1 下“木通 6g”缓存，再换版到 CP-2025-R2 验证自动失效并拦截
    before_switch, _ = runtime.audit.execute_and_audit("木通 6g")
    switch_report = runtime.release_window.activate_revision("CP-2025-R2")
    after_switch, after_ticket = runtime.audit.execute_and_audit("木通 6g")

    reconcile_report = runtime.audit.reconcile_revisions(
        from_revision="CP-2020-R1",
        to_revision="CP-2025-R2",
        probe_queries=schedule.get("reconciliation_probe_queries", []),
    )

    return {
        "command": "demo",
        "r1_processed_count": len(r1_results),
        "r1_samples": r1_results[:5],
        "revision_switch": {
            "before_switch": {
                "query": before_switch.raw_query,
                "revision_id": before_switch.revision_id,
                "route_status": before_switch.route_status,
                "selected_canonical": before_switch.selected_canonical,
            },
            "activation_report": switch_report.to_dict(),
            "after_switch": {
                "query": after_switch.raw_query,
                "revision_id": after_switch.revision_id,
                "route_status": after_switch.route_status,
                "cache_status": after_switch.cache_status,
                "intercept_order_id": after_ticket.intercept_order.order_id if after_ticket.intercept_order else None,
            },
        },
        "reconciliation": reconcile_report.to_dict(),
        "audit_summary": runtime.audit.summary_stats(),
    }


def run_degraded_command(runtime: EngineRuntime) -> dict[str, Any]:
    degraded_path = runtime.sample_dir / "degraded_prescriptions.json"
    payload = json.loads(degraded_path.read_text(encoding="utf-8"))
    results = []
    for case in payload.get("cases", []):
        decision, ticket = runtime.audit.execute_and_audit(case["raw_query"], use_cache=False)
        gold = [case["expected_canonical"]] if case.get("expected_canonical") else []
        preds = [c.canonical_herb for c in decision.candidates]
        eval_metrics = runtime.router.evaluate_predictions(preds, gold)
        results.append(
            {
                "case_id": case["case_id"],
                "raw_query": case["raw_query"],
                "route_status": decision.route_status,
                "intercepted": decision.intercepted,
                "selected_canonical": decision.selected_canonical,
                "selected_method": decision.selected_method,
                "dosage_grams": decision.dosage_grams,
                "stem_orig_span": list(decision.stem_orig_span),
                "stem_orig_text": decision.stem_orig_text,
                "masked_transitions": list(decision.masked_transitions),
                "cycles_blocked": decision.cycles_blocked,
                "eval_metrics": eval_metrics.to_dict(),
                "ticket_id": ticket.ticket_id,
            }
        )
    return {
        "command": "degraded",
        "active_revision_id": runtime.release_window.get_active_revision_id(),
        "case_count": len(results),
        "cases": results,
    }


def run_switch_version_command(
    runtime: EngineRuntime,
    revision_id: str | None = None,
    at_timestamp: str | None = None,
) -> dict[str, Any]:
    if at_timestamp:
        resolution = runtime.release_window.resolve_for_timestamp(at_timestamp)
        if not resolution.resolved_revision_id:
            return {
                "command": "switch-version",
                "status": resolution.status,
                "resolution": resolution.to_dict(),
            }
        report = runtime.release_window.activate_revision(resolution.resolved_revision_id)
        return {
            "command": "switch-version",
            "status": "ACTIVATED_BY_TIMESTAMP",
            "resolution": resolution.to_dict(),
            "activation": report.to_dict(),
        }
    target = revision_id or "CP-2025-R2"
    report = runtime.release_window.activate_revision(target)
    return {
        "command": "switch-version",
        "status": "ACTIVATED",
        "activation": report.to_dict(),
    }


def run_query_command(runtime: EngineRuntime, text: str) -> dict[str, Any]:
    decision, ticket = runtime.audit.execute_and_audit(text)
    return {
        "command": "query",
        "decision": decision.to_dict(),
        "ticket": ticket.to_dict(),
    }


def run_audit_command(
    runtime: EngineRuntime,
    limit: int = 20,
    intercepted_only: bool = False,
    reconcile_pair: list[str] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "command": "audit",
        "summary": runtime.audit.summary_stats(),
        "tickets": [
            t.to_dict()
            for t in runtime.audit.list_audit_tickets(
                limit=limit,
                intercepted_only=intercepted_only,
            )
        ],
    }
    if reconcile_pair and len(reconcile_pair) == 2:
        schedule = json.loads(
            (runtime.sample_dir / "revision_rollout_schedule.json").read_text(encoding="utf-8")
        )
        rep = runtime.audit.reconcile_revisions(
            from_revision=reconcile_pair[0],
            to_revision=reconcile_pair[1],
            probe_queries=schedule.get("reconciliation_probe_queries", []),
        )
        out["reconciliation"] = rep.to_dict()
    return out


def run_replay_command(
    runtime: EngineRuntime,
    target_revision: str | None = None,
    ticket_ids: list[str] | None = None,
    limit: int = 500,
) -> dict[str, Any]:
    report = runtime.replay.replay_history(
        ticket_ids=ticket_ids or None,
        target_revision=target_revision,
        limit=limit,
    )
    return {"command": "replay", "replay": report.to_dict()}


def run_rejudge_command(
    runtime: EngineRuntime,
    target_revision: str | None = None,
    ticket_ids: list[str] | None = None,
    limit: int = 500,
) -> dict[str, Any]:
    report = runtime.replay.rejudge_old_tickets(
        target_revision=target_revision,
        ticket_ids=ticket_ids or None,
        limit=limit,
    )
    return {"command": "rejudge", "rejudge": report.to_dict()}


def run_promote_command(
    runtime: EngineRuntime,
    revision_id: str,
    ticket_ids: list[str] | None = None,
    queries: list[str] | None = None,
    limit: int = 500,
) -> dict[str, Any]:
    gate = runtime.replay.switch_with_replay(
        revision_id,
        ticket_ids=ticket_ids or None,
        replay_queries=queries or None,
        limit=limit,
    )
    return {"command": "promote", "gate": gate.to_dict()}


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="herb-term-search",
        description="中药饮片处方俗名查询纠错与炮制词典换版引擎 CLI",
    )
    parser.add_argument("--db-path", default=None, help="SQLite WAL 状态库路径")
    parser.add_argument("--sample-dir", default=None, help="样例数据目录路径")
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    subparsers.add_parser("demo", help="执行标准处方归一、词典换版与对账演示")
    subparsers.add_parser("degraded", help="执行脏数据、禁用别名与无命中退化处方验证")

    sw = subparsers.add_parser("switch-version", help="按版本号或时间戳切换激活炮制词典")
    sw.add_argument("--revision", default=None, help="目标词典版本号，如 CP-2025-R2")
    sw.add_argument("--at", dest="at_timestamp", default=None, help="UTC ISO8601 时间戳")

    qr = subparsers.add_parser("query", help="执行单条处方检索词归一并出具审计单")
    qr.add_argument("--text", required=True, help="原始饮片处方检索词")

    au = subparsers.add_parser("audit", help="查询审计记录、拦截单统计或跨版本对账")
    au.add_argument("--limit", type=int, default=20, help="返回最近审计单数量")
    au.add_argument("--intercepted-only", action="store_true", help="仅返回禁用别名拦截单")
    au.add_argument("--reconcile", nargs=2, metavar=("FROM_REV", "TO_REV"), default=None)

    rp = subparsers.add_parser("replay", help="回放历史审方单并做版本归因（历史审方参与回放）")
    rp.add_argument("--target", default=None, help="候选版本号；缺省按各单实际生效版本回放")
    rp.add_argument("--ticket", action="append", default=None, help="限定 ticket_id，可重复")
    rp.add_argument("--limit", type=int, default=500, help="最多回放单据数")

    rj = subparsers.add_parser("rejudge", help="规则更新后按单据状态重判历史旧单并写审方存证")
    rj.add_argument("--target", default=None, help="重判使用的目标版本，缺省为当前激活版本")
    rj.add_argument("--ticket", action="append", default=None, help="限定 ticket_id，可重复")
    rj.add_argument("--limit", type=int, default=500, help="最多重判单据数")

    pm = subparsers.add_parser("promote", help="带窗口重叠/回放归因护栏的候选版本换版")
    pm.add_argument("--revision", required=True, help="候选词典版本号")
    pm.add_argument("--ticket", action="append", default=None, help="纳入回放归因的 ticket_id，可重复")
    pm.add_argument("--query", action="append", default=None, help="候选版本探针处方，可重复")
    pm.add_argument("--limit", type=int, default=500, help="最多回放单据数")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    runtime = build_runtime(db_path=args.db_path, sample_dir=args.sample_dir)

    if args.subcommand == "demo":
        output = run_demo_command(runtime)
    elif args.subcommand == "degraded":
        output = run_degraded_command(runtime)
    elif args.subcommand == "switch-version":
        output = run_switch_version_command(
            runtime,
            revision_id=args.revision,
            at_timestamp=args.at_timestamp,
        )
    elif args.subcommand == "query":
        output = run_query_command(runtime, text=args.text)
    elif args.subcommand == "audit":
        output = run_audit_command(
            runtime,
            limit=args.limit,
            intercepted_only=args.intercepted_only,
            reconcile_pair=args.reconcile,
        )
    elif args.subcommand == "replay":
        output = run_replay_command(
            runtime,
            target_revision=args.target,
            ticket_ids=args.ticket,
            limit=args.limit,
        )
    elif args.subcommand == "rejudge":
        output = run_rejudge_command(
            runtime,
            target_revision=args.target,
            ticket_ids=args.ticket,
            limit=args.limit,
        )
    elif args.subcommand == "promote":
        output = run_promote_command(
            runtime,
            revision_id=args.revision,
            ticket_ids=args.ticket,
            queries=args.query,
            limit=args.limit,
        )
    else:
        parser.error(f"Unknown command: {args.subcommand}")
        return 2

    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
