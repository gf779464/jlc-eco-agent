from __future__ import annotations

import argparse
import dataclasses
import json
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List

from .cli_bridge import detect_easyeda_cli
from .dfm_checker import run_dfm_scan
from .eco_engine import (
    execute_eco_plan,
    load_constraint_policy,
    render_eco_report_markdown,
    write_bom_csv,
)
from .eprj3_parser import load_eprj3_project
from .llm_adapter import SUPPORTED_VENDORS, generate_eco_plan


def _cmd_detect_cli(_args: argparse.Namespace) -> int:
    info = detect_easyeda_cli()
    print(json.dumps(dataclasses.asdict(info), ensure_ascii=False, indent=2))
    return 0


def _cmd_vendors(_args: argparse.Namespace) -> int:
    rows = [dataclasses.asdict(v) for v in SUPPORTED_VENDORS.values()]
    print(json.dumps(rows, ensure_ascii=False, indent=2))
    return 0


def _cmd_inspect(args: argparse.Namespace) -> int:
    proj = load_eprj3_project(Path(args.project))
    payload = {
        "project": proj.manifest.get("name"),
        "manifest": str(proj.manifest_path),
        "sch_files": list(proj.sch_files.keys()),
        "pcb_files": list(proj.pcb_files.keys()),
        "format_errors": proj.validate_format(),
        "components": [dataclasses.asdict(c) for c in proj.extract_components()],
        "tracks": [dataclasses.asdict(t) for t in proj.extract_tracks()],
        "vias": [dataclasses.asdict(v) for v in proj.extract_vias()],
        "nets": proj.extract_nets(),
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _cmd_dfm(args: argparse.Namespace) -> int:
    proj = load_eprj3_project(Path(args.project))
    policy = load_constraint_policy(Path(args.constraints) if args.constraints else None)
    violations = run_dfm_scan(proj, policy)
    payload = {
        "project": proj.manifest.get("name"),
        "pcb_layers": policy.pcb_layers,
        "jlcpcb_tier": policy.jlcpcb_tier,
        "error_count": sum(1 for v in violations if v.severity == "ERROR"),
        "warning_count": sum(1 for v in violations if v.severity == "WARNING"),
        "violations": [dataclasses.asdict(v) for v in violations],
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _cmd_eco(args: argparse.Namespace) -> int:
    src_dir = Path(args.project).resolve()
    policy = load_constraint_policy(Path(args.constraints) if args.constraints else None)
    request_text = (
        Path(args.request_file).read_text(encoding="utf-8").strip()
        if args.request_file
        else str(args.request or "").strip()
    )
    if not request_text:
        print("Error: specify --request or --request-file", file=sys.stderr)
        return 2

    target_dir = src_dir
    if args.output_dir:
        out = Path(args.output_dir).resolve()
        if out.exists():
            shutil.rmtree(out)
        shutil.copytree(src_dir, out)
        target_dir = out

    proj = load_eprj3_project(target_dir)
    plan = generate_eco_plan(
        proj,
        policy,
        request_text=request_text,
        vendor=args.vendor,
        model=args.model,
        base_url=args.base_url,
    )
    res = execute_eco_plan(target_dir, plan, policy, dry_run=args.dry_run)

    if args.report:
        report_path = Path(args.report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(render_eco_report_markdown(res), encoding="utf-8")
    if args.bom_csv:
        write_bom_csv(res.bom_rows, Path(args.bom_csv))

    out_payload = {
        "status": res.status,
        "vendor": res.plan.vendor,
        "model": res.plan.model,
        "operations_planned": len(res.plan.operations),
        "blocked_reasons": res.blocked_reasons,
        "dfm_errors_before": sum(1 for v in res.dfm_before if v.severity == "ERROR"),
        "dfm_errors_after": sum(1 for v in res.dfm_after if v.severity == "ERROR"),
        "semantic_diff": res.semantic_diff,
        "pre_snapshot_sha256": res.pre_snapshot_sha256,
        "post_snapshot_sha256": res.post_snapshot_sha256,
        "cli_validation": res.cli_validation,
    }
    print(json.dumps(out_payload, ensure_ascii=False, indent=2))
    return 0


def _cmd_verify_all(args: argparse.Namespace) -> int:
    examples_root = Path(args.examples_dir).resolve()
    cases = [
        ("case1_ldo_bom_eco", "APPLIED"),
        ("case2_jlcpcb_dfm_repair", "APPLIED"),
        ("case3_conflict_rollback", "REJECTED_SAFE"),
    ]
    summary: List[Dict[str, Any]] = []
    all_passed = True

    with tempfile.TemporaryDirectory(prefix="jlc_eco_verify_") as tmp:
        for case_name, expected_status in cases:
            src = examples_root / case_name
            work = Path(tmp) / case_name
            shutil.copytree(src, work)
            policy = load_constraint_policy(work / "constraints.json")
            request_text = (work / "request.txt").read_text(encoding="utf-8").strip()
            proj = load_eprj3_project(work)
            plan = generate_eco_plan(
                proj,
                policy,
                request_text=request_text,
                vendor=args.vendor,
                model=args.model,
            )
            res = execute_eco_plan(work, plan, policy, dry_run=False)
            passed = res.status == expected_status
            if case_name == "case2_jlcpcb_dfm_repair":
                err_before = sum(1 for v in res.dfm_before if v.severity == "ERROR")
                err_after = sum(1 for v in res.dfm_after if v.severity == "ERROR")
                passed = passed and err_before >= 3 and err_after == 0
            if case_name == "case3_conflict_rollback":
                passed = passed and res.pre_snapshot_sha256 == res.post_snapshot_sha256 and len(res.blocked_reasons) >= 2

            all_passed = all_passed and passed
            summary.append(
                {
                    "case": case_name,
                    "expected_status": expected_status,
                    "actual_status": res.status,
                    "passed": passed,
                    "dfm_errors_before": sum(1 for v in res.dfm_before if v.severity == "ERROR"),
                    "dfm_errors_after": sum(1 for v in res.dfm_after if v.severity == "ERROR"),
                    "diff_count": len(res.semantic_diff),
                    "blocked_count": len(res.blocked_reasons),
                    "sha_unchanged": res.pre_snapshot_sha256 == res.post_snapshot_sha256,
                }
            )

    print(
        json.dumps(
            {"vendor": args.vendor, "all_passed": all_passed, "cases": summary},
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if all_passed else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jlc-eco",
        description="JLC-ECO-Agent: Constraint-preserving closed-loop ECO & DFM repair agent for EasyEDA Pro (.eprj3)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_det = sub.add_parser("detect-cli", help="Detect local lceda-pro / easyeda-pro CLI installation")
    p_det.set_defaults(func=_cmd_detect_cli)

    p_ven = sub.add_parser("vendors", help="List supported LLM model vendors for multi-model benchmark")
    p_ven.set_defaults(func=_cmd_vendors)

    p_ins = sub.add_parser("inspect", help="Parse and inspect an EasyEDA Pro .eprj3 project")
    p_ins.add_argument("project", help="Path to .eprj3 project folder or .eprj3 manifest")
    p_ins.set_defaults(func=_cmd_inspect)

    p_dfm = sub.add_parser("dfm", help="Run JLCPCB DFM & BOM readiness scan on a .eprj3 project")
    p_dfm.add_argument("project", help="Path to .eprj3 project folder")
    p_dfm.add_argument("--constraints", help="Optional constraints.json file")
    p_dfm.set_defaults(func=_cmd_dfm)

    p_eco = sub.add_parser("eco", help="Plan, audit, and apply a safe ECO change on a .eprj3 project")
    p_eco.add_argument("project", help="Path to .eprj3 project folder")
    p_eco.add_argument("--request", help="Natural language ECO request")
    p_eco.add_argument("--request-file", help="Path to file containing ECO request")
    p_eco.add_argument("--constraints", help="Path to constraints.json")
    p_eco.add_argument("--output-dir", help="Copy project to output-dir before applying ECO (non-destructive)")
    p_eco.add_argument("--vendor", default="deterministic", help="LLM vendor id (default: deterministic)")
    p_eco.add_argument("--model", help="Override model name for the selected vendor")
    p_eco.add_argument("--base-url", help="Override OpenAI-compatible base URL")
    p_eco.add_argument("--dry-run", action="store_true", help="Simulate without writing modified files")
    p_eco.add_argument("--report", help="Write Markdown ECO report to path")
    p_eco.add_argument("--bom-csv", help="Write updated BOM CSV to path")
    p_eco.set_defaults(func=_cmd_eco)

    p_ver = sub.add_parser("verify-all", help="Run all 3 built-in reproducible benchmark cases")
    p_ver.add_argument("--examples-dir", default="examples", help="Path to examples directory")
    p_ver.add_argument("--vendor", default="deterministic", help="Vendor to benchmark")
    p_ver.add_argument("--model", help="Optional model name")
    p_ver.set_defaults(func=_cmd_verify_all)

    return parser


def main(argv: List[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
