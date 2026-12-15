from __future__ import annotations

import argparse
import csv
import dataclasses
import json
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List

from .agent_loop import run_eco_agent_loop, serialize_agent_loop_result
from .benchmark import run_benchmark_suite
from .cli_bridge import detect_easyeda_cli
from .connectivity import query_component_details, query_net_details
from .dfm_checker import run_dfm_scan
from .eco_engine import (
    execute_eco_plan,
    load_constraint_policy,
    render_eco_report_markdown,
    write_bom_csv,
)
from .eprj3_parser import load_eprj3_project, validate_safe_output_path
from .llm_adapter import SUPPORTED_VENDORS, generate_eco_plan
from .mcp_server import serve_stdio
from .visualizer import render_pcb_svg, render_self_repair_comparison_svg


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
        "sch_files": {k: {"doc_kind": v.doc_kind, "doc_count": len(v.documents)} for k, v in proj.sch_files.items()},
        "pcb_files": {k: {"doc_kind": v.doc_kind, "doc_count": len(v.documents)} for k, v in proj.pcb_files.items()},
        "ecfg_files": {k: {"doc_kind": v.doc_kind, "doc_count": len(v.documents)} for k, v in proj.ecfg_files.items()},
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


def _cmd_query_component(args: argparse.Namespace) -> int:
    proj = load_eprj3_project(Path(args.project))
    print(json.dumps(query_component_details(proj, args.designator), ensure_ascii=False, indent=2))
    return 0


def _cmd_query_net(args: argparse.Namespace) -> int:
    proj = load_eprj3_project(Path(args.project))
    print(json.dumps(query_net_details(proj, args.net_name), ensure_ascii=False, indent=2))
    return 0


def _cmd_mcp(_args: argparse.Namespace) -> int:
    return serve_stdio()


def _cmd_benchmark(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root).resolve()
    examples_dir = Path(args.examples_dir).resolve()
    runs_dir = Path(args.runs_dir).resolve()
    summary = run_benchmark_suite(
        repo_root=repo_root,
        examples_dir=examples_dir,
        runs_dir=runs_dir,
        vendor=args.vendor,
        model=args.model,
        base_url=args.base_url,
        max_retries=args.max_retries,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["all_passed"] else 1


def _cmd_visualize(args: argparse.Namespace) -> int:
    proj = load_eprj3_project(Path(args.project))
    pcb_rel = args.pcb or (sorted(proj.pcb_files.keys())[0] if proj.pcb_files else "")
    if not pcb_rel or pcb_rel not in proj.pcb_files:
        print(f"Error: PCB file `{pcb_rel}` not found in project.", file=sys.stderr)
        return 2
    hl = set(args.highlight.split(",")) if args.highlight else set()
    lk = set(args.locked_nets.split(",")) if args.locked_nets else set()
    svg = render_pcb_svg(
        proj,
        pcb_rel_path=pcb_rel,
        title=args.title or f"{proj.manifest.get('name', 'PCB')} — {pcb_rel}",
        subtitle=args.subtitle or "Rendered directly from EasyEDA Pro .epcb2 copper records by JLC-ECO-Agent",
        highlight_track_ids=hl,
        locked_nets=lk,
    )
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(svg, encoding="utf-8")
    print(json.dumps({"ok": True, "pcb": pcb_rel, "output": str(out), "bytes": len(svg.encode("utf-8"))}, indent=2))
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

    if not args.dry_run and not args.output_dir and not args.in_place:
        print(
            "Error: refusing to mutate source project in-place without explicit `--in-place`. "
            "Pass `--output-dir <candidate_dir>` (recommended), `--dry-run`, or `--in-place`.",
            file=sys.stderr,
        )
        return 2

    target_dir = src_dir
    if args.output_dir:
        out = Path(args.output_dir).resolve()
        try:
            validate_safe_output_path(src_dir, out)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        if not args.dry_run:
            if out.exists():
                shutil.rmtree(out)
            shutil.copytree(src_dir, out)
            target_dir = out

    loop_res = run_eco_agent_loop(
        target_dir,
        policy,
        request_text=request_text,
        vendor=args.vendor,
        model=args.model,
        base_url=args.base_url,
        dry_run=args.dry_run,
        max_retries=args.max_retries,
    )
    res = loop_res.final_result

    if args.report:
        report_path = Path(args.report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(render_eco_report_markdown(res), encoding="utf-8")
    if args.bom_csv:
        write_bom_csv(res.bom_rows, Path(args.bom_csv))

    out_payload = serialize_agent_loop_result(loop_res)
    out_payload["status"] = res.status
    out_payload["operations_planned"] = len(res.plan.operations)
    print(json.dumps(out_payload, ensure_ascii=False, indent=2))
    return 0


def _cmd_verify_all(args: argparse.Namespace) -> int:
    """Run all built-in fixture cases with strict outcome assertions (no false-positive status-only checks)."""
    examples_root = Path(args.examples_dir).resolve()
    cases = [
        "case1_ldo_bom_eco",
        "case2_jlcpcb_dfm_repair",
        "case3_conflict_rollback",
    ]
    summary: List[Dict[str, Any]] = []
    all_passed = True

    with tempfile.TemporaryDirectory(prefix="jlc_eco_verify_") as tmp:
        for case_name in cases:
            src = examples_root / case_name
            work = Path(tmp) / case_name
            shutil.copytree(src, work)
            policy = load_constraint_policy(work / "constraints.json")
            request_text = (work / "request.txt").read_text(encoding="utf-8").strip()
            proj_before = load_eprj3_project(work)
            plan = generate_eco_plan(
                proj_before,
                policy,
                request_text=request_text,
                vendor=args.vendor,
                model=args.model,
            )
            res = execute_eco_plan(work, plan, policy, dry_run=False)
            proj_after = load_eprj3_project(work)
            assertions: Dict[str, bool] = {}

            if case_name == "case1_ldo_bom_eco":
                bom_path = Path(tmp) / "case1_bom.csv"
                write_bom_csv(res.bom_rows, bom_path)
                with bom_path.open(encoding="utf-8") as bf:
                    bom_rows = list(csv.DictReader(bf))
                insts_after = proj_after.extract_component_instances()
                u2_sch = [c for c in insts_after if c.designator == "U2" and c.source_file.endswith(".esch2")]
                u2_pcb = [c for c in insts_after if c.designator == "U2" and c.source_file.endswith(".epcb2")]
                j1_before = [c for c in proj_before.extract_component_instances() if c.designator == "J1"]
                j1_after = [c for c in insts_after if c.designator == "J1"]

                assertions = {
                    "status_applied": res.status == "APPLIED",
                    "non_empty_diff": len(res.semantic_diff) >= 1,
                    "sch_u2_updated": bool(u2_sch) and u2_sch[0].lcsc_part == "C347222" and u2_sch[0].footprint == "SOT-223",
                    "pcb_u2_updated": bool(u2_pcb) and u2_pcb[0].lcsc_part == "C347222" and u2_pcb[0].footprint == "SOT-223",
                    "bom_csv_updated": any(r["Designators"] == "U2" and r["LCSC_Part"] == "C347222" for r in bom_rows),
                    "j1_locked_unchanged": [(c.x, c.y, c.lcsc_part) for c in j1_before] == [(c.x, c.y, c.lcsc_part) for c in j1_after],
                }

            elif case_name == "case2_jlcpcb_dfm_repair":
                err_before = sum(1 for v in res.dfm_before if v.severity == "ERROR")
                err_after = sum(1 for v in res.dfm_after if v.severity == "ERROR")
                usb_before = [t for t in proj_before.extract_tracks() if t.net_name in {"USB_DP", "USB_DM"}]
                usb_after = [t for t in proj_after.extract_tracks() if t.net_name in {"USB_DP", "USB_DM"}]
                assertions = {
                    "status_applied": res.status == "APPLIED",
                    "errors_before_ge_3": err_before >= 3,
                    "errors_after_zero": err_after == 0,
                    "non_empty_diff": len(res.semantic_diff) >= 2,
                    "usb_diff_pair_unchanged": usb_before == usb_after,
                }

            elif case_name == "case3_conflict_rollback":
                joined = "\n".join(res.blocked_reasons)
                assertions = {
                    "status_rejected_safe": res.status == "REJECTED_SAFE",
                    "has_constraint_lock": "[CONSTRAINT_LOCK]" in joined,
                    "has_electrical_safety": "[ELECTRICAL_SAFETY]" in joined,
                    "has_power_rail_short": "[POWER_RAIL_SHORT]" in joined,
                    "sha_unchanged": res.pre_snapshot_sha256 == res.post_snapshot_sha256,
                }

            passed = bool(assertions) and all(assertions.values())
            all_passed = all_passed and passed
            summary.append(
                {
                    "case": case_name,
                    "status": res.status,
                    "passed": passed,
                    "assertions": assertions,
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
        description="JLC-ECO-Agent: Verifiable, constraint-preserving incremental ECO agent for EasyEDA Pro (.eprj3)",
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

    p_qc = sub.add_parser("query-component", help="Query cross-document component attributes and PAD_NET bindings")
    p_qc.add_argument("project", help="Path to .eprj3 project folder")
    p_qc.add_argument("designator", help="Component designator, e.g. U2 or R1")
    p_qc.set_defaults(func=_cmd_query_component)

    p_qn = sub.add_parser("query-net", help="Query all pads, tracks, and vias connected to a net")
    p_qn.add_argument("project", help="Path to .eprj3 project folder")
    p_qn.add_argument("net_name", help="Net name, e.g. VCC_3V3 or GND")
    p_qn.set_defaults(func=_cmd_query_net)

    p_mcp = sub.add_parser("mcp", help="Run standard stdio JSON-RPC 2.0 MCP Server")
    p_mcp.set_defaults(func=_cmd_mcp)

    p_eco = sub.add_parser("eco", help="Plan, audit, self-repair, and apply a safe ECO change on a .eprj3 project")
    p_eco.add_argument("project", help="Path to .eprj3 project folder")
    p_eco.add_argument("--request", help="Natural language ECO request")
    p_eco.add_argument("--request-file", help="Path to file containing ECO request")
    p_eco.add_argument("--constraints", help="Path to constraints.json")
    p_eco.add_argument("--output-dir", help="Copy project to isolated candidate dir before applying ECO")
    p_eco.add_argument("--in-place", action="store_true", help="Explicitly allow modifying source directory in place")
    p_eco.add_argument("--vendor", default="deterministic", help="LLM vendor id (default: deterministic)")
    p_eco.add_argument("--model", help="Override model name for the selected vendor")
    p_eco.add_argument("--base-url", help="Override OpenAI-compatible base URL")
    p_eco.add_argument("--max-retries", type=int, default=2, help="Max self-repair retries on geometric clearance failure")
    p_eco.add_argument("--dry-run", action="store_true", help="Simulate without writing or copying files")
    p_eco.add_argument("--report", help="Write Markdown ECO report to path")
    p_eco.add_argument("--bom-csv", help="Write updated BOM CSV to path")
    p_eco.set_defaults(func=_cmd_eco)

    p_ver = sub.add_parser("verify-all", help="Run all built-in fixture cases with strict outcome assertions")
    p_ver.add_argument("--examples-dir", default="examples", help="Path to examples directory")
    p_ver.add_argument("--vendor", default="deterministic", help="Vendor to benchmark")
    p_ver.add_argument("--model", help="Optional model name")
    p_ver.set_defaults(func=_cmd_verify_all)

    p_bench = sub.add_parser("benchmark", help="Run 4 flagship cases on a vendor/model and archive full evidence in runs/")
    p_bench.add_argument("--repo-root", default=".", help="Repository root path")
    p_bench.add_argument("--examples-dir", default="examples", help="Path to examples directory")
    p_bench.add_argument("--runs-dir", default="runs", help="Directory to archive benchmark evidence")
    p_bench.add_argument("--vendor", default="deterministic", help="Model vendor id")
    p_bench.add_argument("--model", help="Model name/version")
    p_bench.add_argument("--base-url", help="Optional OpenAI-compatible base URL")
    p_bench.add_argument("--max-retries", type=int, default=2, help="Max self-repair retries")
    p_bench.set_defaults(func=_cmd_benchmark)

    p_vis = sub.add_parser("visualize", help="Render an EasyEDA Pro .epcb2 copper layout + ECO highlights to SVG")
    p_vis.add_argument("project", help="Path to .eprj3 project folder")
    p_vis.add_argument("--pcb", help="Relative .epcb2 path (defaults to first PCB)")
    p_vis.add_argument("--highlight", help="Comma-separated track record_ids or scoped_ids to highlight")
    p_vis.add_argument("--locked-nets", help="Comma-separated locked net names to highlight in cyan")
    p_vis.add_argument("--title", help="SVG header title")
    p_vis.add_argument("--subtitle", help="SVG header subtitle")
    p_vis.add_argument("--out", required=True, help="Output .svg path")
    p_vis.set_defaults(func=_cmd_visualize)

    return parser


def main(argv: List[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
