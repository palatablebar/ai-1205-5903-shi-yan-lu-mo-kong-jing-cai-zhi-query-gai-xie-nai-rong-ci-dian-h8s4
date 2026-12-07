"""Command-line interface for demo, degraded edge cases, query rewrite, and hot release."""

from __future__ import annotations

import argparse
import copy
import json
import tempfile
from pathlib import Path
from typing import Any

from membrane_filter_query.core import load_json_file
from membrane_filter_query.server import FilterPipelineRuntime, resolve_project_dirs


def run_demo() -> dict[str, Any]:
    """Execute end-to-end sample lab queries plus hot-release and rollback demonstration."""
    config_dir, sample_dir, _ = resolve_project_dirs()
    lab_queries = load_json_file(sample_dir / "lab_queries.json")

    with tempfile.TemporaryDirectory(prefix="filter_demo_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        runtime = FilterPipelineRuntime(
            db_path=tmp_path / "demo.db",
            config_dir=config_dir,
            sample_dir=sample_dir,
            manifest_dir=tmp_path,
        )
        initial_state = runtime.release_service.get_active_state()
        query_outputs = []
        for item in lab_queries:
            res = runtime.process_query(item["query"], top_k=3)
            query_outputs.append(
                {
                    "query_id": item["query_id"],
                    "raw_query": item["query"],
                    "normalized_polymers": res["compatibility"]["normalized_polymers"],
                    "has_swell_hazard": res["swell_inhibition"]["inhibition_sheet"]["has_hazard"],
                    "safe_replacements": res["swell_inhibition"]["inhibition_sheet"]["safe_replacements"],
                    "top_sku": res["ranking"]["ranked_skus"][0]["sku_id"]
                    if res["ranking"]["ranked_skus"]
                    else None,
                    "config_hash": res["config_hash"],
                }
            )

        # Hot release v2 adding a new acetic-anhydride swell guard rule and alias cycle
        v2_payload = copy.deepcopy(runtime.defaults_cfg)
        v2_payload["solvent_aliases"]["ACETIC_ANHYDRIDE"] = ["乙酸酐", "醋酐", "ac2o"]
        v2_payload["solvent_alias_edges"].extend([["乙酸酐", "醋酐"], ["醋酐", "乙酸酐"]])
        v2_payload["swell_block_rules"].append(
            {
                "rule_id": "SWL-NYLON-ANHYDRIDE",
                "polymer": "NYLON66",
                "solvents": ["ACETIC_ANHYDRIDE"],
                "severity": "DEGRADE",
                "swell_ratio": 3.1,
                "extractable_ppm": 410.0,
                "replacement": "PTFE",
                "reason": "尼龙66在乙酸酐中发生酰化脆断",
            }
        )
        release_receipt = runtime.release_service.release(
            version="dict-2026.12.05-v2",
            payload=v2_payload,
            expected_revision=initial_state.active_revision,
            author="cli_demo",
            changelog="add acetic anhydride swell rule",
        )
        hashes_after_release = runtime.release_service.inspect_module_hashes()
        rollback_receipt = runtime.release_service.rollback(
            target_version=initial_state.active_version,
            expected_revision=release_receipt.active_revision,
        )
        export_info = runtime.trail_service.export_snapshot(tmp_path / "trail_snapshot.json")

        return {
            "mode": "demo",
            "initial_version": initial_state.active_version,
            "initial_hash": initial_state.config_hash,
            "queries_processed": len(query_outputs),
            "query_summaries": query_outputs,
            "hot_release": release_receipt.to_dict(),
            "hashes_after_release": hashes_after_release,
            "rollback": rollback_receipt.to_dict(),
            "trail_exported_count": export_info.exported_count,
        }


def run_degraded() -> dict[str, Any]:
    """Execute dirty/OOD/boundary edge cases from sample_data/dirty_filter_inputs.json."""
    config_dir, sample_dir, _ = resolve_project_dirs()
    dirty_cases = load_json_file(sample_dir / "dirty_filter_inputs.json")

    with tempfile.TemporaryDirectory(prefix="filter_degraded_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        runtime = FilterPipelineRuntime(
            db_path=tmp_path / "degraded.db",
            config_dir=config_dir,
            sample_dir=sample_dir,
            manifest_dir=tmp_path,
        )
        outcomes = []
        for case in dirty_cases:
            res = runtime.process_query(case["query"], top_k=3)
            outcomes.append(
                {
                    "case_id": case["case_id"],
                    "expected_behavior": case["expected_behavior"],
                    "is_ood": res["ranking"]["is_ood"],
                    "ood_reason": res["ranking"]["ood_reason"],
                    "blocked_transitions": res["rewrites"]["blocked_transitions"],
                    "swell_hazard": res["swell_inhibition"]["inhibition_sheet"]["has_hazard"],
                    "unknown_solvent": res["compatibility"]["has_unknown_solvent"],
                    "span_count": len(res["tokens"]["spans"]),
                }
            )
        return {
            "mode": "degraded",
            "cases_evaluated": len(outcomes),
            "outcomes": outcomes,
        }


def build_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser with domain subcommands."""
    parser = argparse.ArgumentParser(
        prog="membrane-filter-query",
        description="Membrane filter query rewriting and hot-swappable dictionary CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("demo", help="Run normal lab queries and hot-release/rollback verification")
    sub.add_parser("degraded", help="Run dirty, OOD, and sterile boundary degraded edge cases")

    rw = sub.add_parser("rewrite-query", help="Rewrite a single laboratory filter query")
    rw.add_argument("--query", required=True, help="Raw laboratory filter search string")
    rw.add_argument("--top-k", type=int, default=5, help="Maximum ranked membrane SKUs")
    rw.add_argument("--db-path", default=None, help="Optional SQLite WAL database path")

    hr = sub.add_parser("hot-release", help="Publish or roll back a compatibility dictionary")
    hr.add_argument("--db-path", default=None, help="SQLite WAL database path")
    hr.add_argument("--version", required=True, help="Target dictionary version")
    hr.add_argument("--payload-file", default=None, help="JSON payload file for publish")
    hr.add_argument("--expected-revision", type=int, default=None, help="CAS expected revision")
    hr.add_argument("--rollback", action="store_true", help="Roll back to --version instead of publishing")
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "demo":
        print(json.dumps(run_demo(), ensure_ascii=False, indent=2))
        return 0

    if args.command == "degraded":
        print(json.dumps(run_degraded(), ensure_ascii=False, indent=2))
        return 0

    config_dir, sample_dir, default_db = resolve_project_dirs()
    if args.command == "rewrite-query":
        db_path = Path(args.db_path) if args.db_path else default_db
        runtime = FilterPipelineRuntime(db_path=db_path, config_dir=config_dir, sample_dir=sample_dir)
        out = runtime.process_query(args.query, top_k=args.top_k)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    if args.command == "hot-release":
        db_path = Path(args.db_path) if args.db_path else default_db
        runtime = FilterPipelineRuntime(db_path=db_path, config_dir=config_dir, sample_dir=sample_dir)
        if args.rollback:
            receipt = runtime.release_service.rollback(
                target_version=args.version,
                expected_revision=args.expected_revision,
            )
        else:
            if not args.payload_file:
                parser.error("--payload-file is required unless --rollback is set")
            payload = load_json_file(args.payload_file)
            receipt = runtime.release_service.release(
                version=args.version,
                payload=payload,
                expected_revision=args.expected_revision,
            )
        print(json.dumps(receipt.to_dict(), ensure_ascii=False, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
