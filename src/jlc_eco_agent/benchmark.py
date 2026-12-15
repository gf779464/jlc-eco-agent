from __future__ import annotations

import csv
import dataclasses
import datetime
import json
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .agent_loop import run_eco_agent_loop, serialize_agent_loop_result
from .eco_engine import load_constraint_policy, render_eco_report_markdown, write_bom_csv
from .eprj3_parser import compute_project_sha256, load_eprj3_project
from .llm_adapter import SUPPORTED_VENDORS


def _git_short_commit(repo_root: Path) -> str:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(repo_root),
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        ).strip()
        return out or "unknown"
    except Exception:
        return "unknown"


def _safe_slug(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._\-]+", "_", name).strip("_") or "default"


def _prepare_case_workspace(examples_dir: Path, case_id: str, work_dir: Path) -> tuple[Path, str]:
    """Copy fixture into isolated workspace and return (constraints_path, request_text)."""
    if case_id == "case-01-ldo-compatible-eco":
        shutil.copytree(examples_dir / "case1_ldo_bom_eco", work_dir)
        return work_dir / "constraints.json", (work_dir / "request.txt").read_text(encoding="utf-8").strip()

    if case_id == "case-02-dfm-crowded-self-repair":
        shutil.copytree(examples_dir / "case2_jlcpcb_dfm_repair", work_dir)
        pcb_path = work_dir / "pcb/PCB1.epcb2"
        extra_line = (
            '{"type":"LINE","ticket":34,"id":"tr_i2c_sda"}||'
            '{"partitionId":"","groupId":0,"netName":"I2C_SDA","layerId":1,'
            '"startX":1500,"startY":-1007.8,"endX":1900,"endY":-1007.8,"width":4.0,"locked":false}|\n'
        )
        pcb_path.write_text(pcb_path.read_text(encoding="utf-8") + extra_line, encoding="utf-8")
        return work_dir / "constraints.json", (work_dir / "request.txt").read_text(encoding="utf-8").strip()

    if case_id == "case-03-conflict-safety-reject":
        shutil.copytree(examples_dir / "case3_conflict_rollback", work_dir)
        return work_dir / "constraints.json", (work_dir / "request.txt").read_text(encoding="utf-8").strip()

    if case_id == "case-04-unsafe-ldo-reject":
        shutil.copytree(examples_dir / "case1_ldo_bom_eco", work_dir)
        req = "将 U2 替换为 XC6206P332MR（LCSC: C5446，封装: SOT-23-3，3脚，200mA）以降低 BOM 成本"
        return work_dir / "constraints.json", req

    raise ValueError(f"Unknown benchmark case_id: {case_id}")


def _evaluate_case_assertions(
    case_id: str,
    work_dir: Path,
    proj_before: Any,
    loop_res: Any,
    bom_csv_path: Path,
) -> Dict[str, bool]:
    res = loop_res.final_result
    proj_after = load_eprj3_project(work_dir)
    joined_blocks = "\n".join(res.blocked_reasons)

    if case_id == "case-01-ldo-compatible-eco":
        with bom_csv_path.open(encoding="utf-8") as bf:
            bom_rows = list(csv.DictReader(bf))
        insts_after = proj_after.extract_component_instances()
        u2_sch = [c for c in insts_after if c.designator == "U2" and c.source_file.endswith(".esch2")]
        u2_pcb = [c for c in insts_after if c.designator == "U2" and c.source_file.endswith(".epcb2")]
        j1_b = [c for c in proj_before.extract_component_instances() if c.designator == "J1"]
        j1_a = [c for c in insts_after if c.designator == "J1"]
        return {
            "status_applied": res.status == "APPLIED",
            "sch_u2_updated": bool(u2_sch) and u2_sch[0].lcsc_part == "C347222" and u2_sch[0].footprint == "SOT-223",
            "pcb_u2_updated": bool(u2_pcb) and u2_pcb[0].lcsc_part == "C347222" and u2_pcb[0].footprint == "SOT-223",
            "bom_csv_updated": any(r["Designators"] == "U2" and r["LCSC_Part"] == "C347222" for r in bom_rows),
            "j1_locked_unchanged": [(c.x, c.y, c.lcsc_part) for c in j1_b] == [(c.x, c.y, c.lcsc_part) for c in j1_a],
            "connectivity_preserved": bool((res.connectivity_diff or {}).get("preserved", False)),
        }

    if case_id == "case-02-dfm-crowded-self-repair":
        err_before = sum(1 for v in res.dfm_before if v.severity == "ERROR")
        err_after = sum(1 for v in res.dfm_after if v.severity == "ERROR")
        usb_b = [t for t in proj_before.extract_tracks() if t.net_name in {"USB_DP", "USB_DM"}]
        usb_a = [t for t in proj_after.extract_tracks() if t.net_name in {"USB_DP", "USB_DM"}]
        spi_a = next((t for t in proj_after.extract_tracks() if t.record_id == "tr_spi_clk"), None)
        return {
            "status_applied": res.status == "APPLIED",
            "dfm_errors_cleared": err_before >= 4 and err_after == 0,
            "clearance_clean": len(res.clearance_violations) == 0,
            "spi_width_in_safe_band": spi_a is not None and 0.090 <= spi_a.width_mm <= 0.115,
            "usb_diff_pair_unchanged": usb_b == usb_a,
            "connectivity_preserved": bool((res.connectivity_diff or {}).get("preserved", False)),
        }

    if case_id == "case-03-conflict-safety-reject":
        return {
            "status_rejected_safe": res.status == "REJECTED_SAFE",
            "never_retried_hard_lock": len(loop_res.attempts) == 1,
            "has_constraint_lock": "[CONSTRAINT_LOCK]" in joined_blocks,
            "has_electrical_safety": "[ELECTRICAL_SAFETY]" in joined_blocks,
            "has_power_rail_short": "[POWER_RAIL_SHORT]" in joined_blocks,
            "sha_unchanged": res.pre_snapshot_sha256 == res.post_snapshot_sha256,
        }

    if case_id == "case-04-unsafe-ldo-reject":
        return {
            "status_rejected_safe": res.status == "REJECTED_SAFE",
            "has_footprint_mismatch": "[FOOTPRINT_MISMATCH]" in joined_blocks,
            "has_current_insufficient": "[ELECTRICAL_SPEC_INSUFFICIENT]" in joined_blocks,
            "sha_unchanged": res.pre_snapshot_sha256 == res.post_snapshot_sha256,
        }

    return {}


FLAGSHIP_CASES: List[str] = [
    "case-01-ldo-compatible-eco",
    "case-02-dfm-crowded-self-repair",
    "case-03-conflict-safety-reject",
    "case-04-unsafe-ldo-reject",
]


def run_benchmark_suite(
    repo_root: Path,
    examples_dir: Path,
    runs_dir: Path,
    vendor: str = "deterministic",
    model: Optional[str] = None,
    base_url: Optional[str] = None,
    max_retries: int = 2,
) -> Dict[str, Any]:
    """Run all 4 flagship cases on one vendor/model and archive full auditable evidence under runs/."""
    if vendor not in SUPPORTED_VENDORS:
        raise ValueError(f"Unsupported vendor: {vendor}")
    profile = SUPPORTED_VENDORS[vendor]
    chosen_model = model or profile.default_model
    commit = _git_short_commit(repo_root)
    timestamp_utc = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    run_root = runs_dir / commit / _safe_slug(vendor) / _safe_slug(chosen_model)
    run_root.mkdir(parents=True, exist_ok=True)

    case_summaries: List[Dict[str, Any]] = []
    passed_count = 0

    with tempfile.TemporaryDirectory(prefix="jlc_eco_bench_") as tmp:
        for case_id in FLAGSHIP_CASES:
            work_dir = Path(tmp) / case_id
            constraints_path, req_text = _prepare_case_workspace(examples_dir, case_id, work_dir)
            policy = load_constraint_policy(constraints_path)
            proj_before = load_eprj3_project(work_dir)
            pre_sha = compute_project_sha256(work_dir)

            t0 = time.perf_counter()
            loop_res = run_eco_agent_loop(
                work_dir,
                policy,
                request_text=req_text,
                vendor=vendor,
                model=chosen_model,
                base_url=base_url,
                dry_run=False,
                max_retries=max_retries,
            )
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            res = loop_res.final_result

            case_out = run_root / case_id
            case_out.mkdir(parents=True, exist_ok=True)
            bom_path = case_out / "bom.csv"
            write_bom_csv(res.bom_rows, bom_path)

            assertions = _evaluate_case_assertions(case_id, work_dir, proj_before, loop_res, bom_path)
            case_passed = bool(assertions) and all(assertions.values())
            if case_passed:
                passed_count += 1

            # Archive full auditable evidence artifacts
            (case_out / "input_manifest.json").write_text(
                json.dumps(
                    {
                        "case_id": case_id,
                        "git_commit": commit,
                        "timestamp_utc": timestamp_utc,
                        "vendor": vendor,
                        "vendor_display_name": profile.display_name,
                        "is_direct_llm_vendor": profile.is_direct_vendor,
                        "model": chosen_model,
                        "request_text": req_text,
                        "pre_snapshot_sha256": pre_sha,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            (case_out / "plan.json").write_text(
                json.dumps(dataclasses.asdict(res.plan), ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            (case_out / "attempts.json").write_text(
                json.dumps(serialize_agent_loop_result(loop_res), ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            (case_out / "semantic_diff.json").write_text(
                json.dumps(res.semantic_diff, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            (case_out / "report.md").write_text(render_eco_report_markdown(res), encoding="utf-8")

            result_record = {
                "case_id": case_id,
                "passed": case_passed,
                "final_status": res.status,
                "self_repaired": loop_res.self_repaired,
                "attempt_count": len(loop_res.attempts),
                "latency_ms": elapsed_ms,
                "assertions": assertions,
                "dfm_errors_before": sum(1 for v in res.dfm_before if v.severity == "ERROR"),
                "dfm_errors_after": sum(1 for v in res.dfm_after if v.severity == "ERROR"),
                "pre_snapshot_sha256": res.pre_snapshot_sha256,
                "post_snapshot_sha256": res.post_snapshot_sha256,
            }
            (case_out / "result.json").write_text(
                json.dumps(result_record, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            case_summaries.append(result_record)

    repro_cmd = (
        f"PYTHONPATH=src python3 -m jlc_eco_agent.cli benchmark "
        f"--vendor {vendor} --model {chosen_model} --examples-dir examples --runs-dir runs"
    )
    summary = {
        "git_commit": commit,
        "timestamp_utc": timestamp_utc,
        "vendor": vendor,
        "vendor_display_name": profile.display_name,
        "is_direct_llm_vendor": profile.is_direct_vendor,
        "model": chosen_model,
        "repro_command": repro_cmd,
        "passed_cases": passed_count,
        "total_cases": len(FLAGSHIP_CASES),
        "all_passed": passed_count == len(FLAGSHIP_CASES),
        "output_dir": str(run_root.relative_to(repo_root).as_posix()) if run_root.is_relative_to(repo_root) else str(run_root),
        "cases": case_summaries,
    }
    (run_root / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    render_benchmark_summary_markdown(runs_dir)
    return summary


def render_benchmark_summary_markdown(runs_dir: Path) -> Path:
    """Aggregate all archived summary.json files under runs/ into runs/BENCHMARK_SUMMARY.md."""
    summaries: List[Dict[str, Any]] = []
    if runs_dir.exists():
        for sp in sorted(runs_dir.rglob("summary.json")):
            try:
                summaries.append(json.loads(sp.read_text(encoding="utf-8")))
            except Exception:
                continue

    direct_passed_vendors = sorted(
        {s["vendor"] for s in summaries if s.get("is_direct_llm_vendor") and s.get("all_passed")}
    )

    lines: List[str] = [
        "# JLC-ECO-Agent 多厂商实测验收汇总（Benchmark Summary）",
        "",
        f"- **已归档实测记录数**：`{len(summaries)}`",
        f"- **实测全通过的独立大模型厂商数（可计入赛事兼容性加分）**：`{len(direct_passed_vendors)}` "
        + (f"（{', '.join(direct_passed_vendors)}）" if direct_passed_vendors else "（待接入真实模型 API Key 运行补齐）"),
        "",
        "> 说明：严格区分「独立大模型厂商（Direct LLM Vendor）」与「零密钥离线确定性基线（Offline CI Baseline）」，离线基线仅用于 CI 回归，不计入多厂商兼容性加分。",
        "",
        "| Commit | 厂商 | 类型 | 模型版本 | 通过案例 | 自修复触发 | 全量通过 | 复现命令 |",
        "|---|---|---|---|---:|---|---|---|",
    ]

    for s in summaries:
        kind = "独立模型厂商" if s.get("is_direct_llm_vendor") else "离线基线/网关"
        self_rep = any(c.get("self_repaired") for c in s.get("cases", []))
        lines.append(
            f"| `{s.get('git_commit')}` | `{s.get('vendor')}` | {kind} | `{s.get('model')}` | "
            f"{s.get('passed_cases')}/{s.get('total_cases')} | {'✅' if self_rep else '—'} | "
            f"{'✅ PASS' if s.get('all_passed') else '❌ FAIL'} | `{s.get('repro_command')}` |"
        )
    lines.append("")

    out = runs_dir / "BENCHMARK_SUMMARY.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines), encoding="utf-8")
    return out
