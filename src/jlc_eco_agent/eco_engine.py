from __future__ import annotations

import copy
import csv
import json
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from .cli_bridge import validate_stream_with_cli
from .dfm_checker import audit_eco_safety, run_dfm_scan
from .eprj3_parser import (
    MM_TO_MIL,
    EdaRecord,
    EdaStreamFile,
    Eprj3Project,
    compute_project_sha256,
    load_eprj3_project,
    restore_project_snapshot,
    snapshot_project,
)
from .models import (
    ComponentNode,
    ConstraintPolicy,
    EcoExecutionResult,
    EcoOperation,
    EcoPlan,
)


def load_constraint_policy(path: Optional[Path]) -> ConstraintPolicy:
    if path is None or not path.is_file():
        return ConstraintPolicy()
    raw = json.loads(path.read_text(encoding="utf-8"))
    return ConstraintPolicy(
        locked_designators=list(raw.get("locked_designators", [])),
        locked_nets=list(raw.get("locked_nets", [])),
        lock_board_outline=bool(raw.get("lock_board_outline", True)),
        protect_power_rails=list(raw.get("protect_power_rails", ["GND", "VCC_3V3", "VBUS_5V", "VDD"])),
        pcb_layers=int(raw.get("pcb_layers", 4)),
        jlcpcb_tier=str(raw.get("jlcpcb_tier", "standard")),
    )


def execute_eco_plan(
    project_dir: Path,
    plan: EcoPlan,
    policy: ConstraintPolicy,
    dry_run: bool = False,
) -> EcoExecutionResult:
    """Execute an EcoPlan atomically with pre-flight safety audit, DFM re-check, and rollback guard."""
    project_dir = Path(project_dir).resolve()
    project_before = load_eprj3_project(project_dir)
    dfm_before = run_dfm_scan(project_before, policy)
    pre_sha = compute_project_sha256(project_dir)

    # 1. Pre-flight Constraint Guard & Electrical Safety Gate
    blocked_reasons = audit_eco_safety(project_before, policy, plan.operations)
    if blocked_reasons:
        return EcoExecutionResult(
            status="REJECTED_SAFE",
            plan=plan,
            blocked_reasons=blocked_reasons,
            dfm_before=dfm_before,
            dfm_after=dfm_before,
            semantic_diff=[],
            bom_rows=_build_bom(project_before.extract_components()),
            pre_snapshot_sha256=pre_sha,
            post_snapshot_sha256=pre_sha,
        )

    with tempfile.TemporaryDirectory(prefix="jlc_eco_snap_") as tmp_dir:
        backup_dir = Path(tmp_dir) / "snapshot"
        snapshot_project(project_dir, backup_dir)

        try:
            working_project = load_eprj3_project(project_dir)
            semantic_diff = _apply_operations_in_memory(working_project, plan.operations)

            if not dry_run:
                _persist_project(working_project)

            project_after = working_project if dry_run else load_eprj3_project(project_dir)
            format_errors = project_after.validate_format()
            dfm_after = run_dfm_scan(project_after, policy)

            # Verify no new format errors or regressions were introduced
            if format_errors:
                if not dry_run:
                    restored_sha = restore_project_snapshot(backup_dir, project_dir)
                else:
                    restored_sha = pre_sha
                return EcoExecutionResult(
                    status="ROLLED_BACK",
                    plan=plan,
                    blocked_reasons=[f"[FORMAT_REGRESSION] {e}" for e in format_errors],
                    dfm_before=dfm_before,
                    dfm_after=dfm_before,
                    semantic_diff=[],
                    bom_rows=_build_bom(project_before.extract_components()),
                    pre_snapshot_sha256=pre_sha,
                    post_snapshot_sha256=restored_sha,
                )

            # Optional EasyEDA Pro CLI validation on first PCB/SCH file
            cli_val = None
            sample_streams = list(project_after.pcb_files.values()) + list(project_after.sch_files.values())
            if sample_streams:
                cli_val = validate_stream_with_cli(sample_streams[0].path)

            post_sha = pre_sha if dry_run else compute_project_sha256(project_dir)
            return EcoExecutionResult(
                status="APPLIED",
                plan=plan,
                blocked_reasons=[],
                dfm_before=dfm_before,
                dfm_after=dfm_after,
                semantic_diff=semantic_diff,
                bom_rows=_build_bom(project_after.extract_components()),
                pre_snapshot_sha256=pre_sha,
                post_snapshot_sha256=post_sha,
                cli_validation=cli_val,
            )
        except Exception as exc:
            if not dry_run:
                restored_sha = restore_project_snapshot(backup_dir, project_dir)
            else:
                restored_sha = pre_sha
            return EcoExecutionResult(
                status="ROLLED_BACK",
                plan=plan,
                blocked_reasons=[f"[UNEXPECTED_ERROR] {exc}"],
                dfm_before=dfm_before,
                dfm_after=dfm_before,
                semantic_diff=[],
                bom_rows=_build_bom(project_before.extract_components()),
                pre_snapshot_sha256=pre_sha,
                post_snapshot_sha256=restored_sha,
            )


def _apply_operations_in_memory(
    project: Eprj3Project,
    operations: List[EcoOperation],
) -> List[Dict[str, Any]]:
    """Append log-structured ticket updates to .esch2 / .epcb2 streams and build semantic diff."""
    diffs: List[Dict[str, Any]] = []

    for op in operations:
        if op.action in {"replace_component", "update_attr"}:
            changed_files: List[str] = []
            before_state: Dict[str, Any] = {}
            after_state: Dict[str, Any] = {}

            for rel, stream in list(project.sch_files.items()) + list(project.pcb_files.items()):
                for rec in stream.active_records_by_type("COMPONENT").values():
                    inner = copy.deepcopy(rec.inner or {})
                    attrs = dict(inner.get("attrs") or {})
                    desig = str(attrs.get("Designator") or attrs.get("Name") or "").strip()
                    if desig != op.target_ref:
                        continue

                    if not before_state:
                        before_state = {
                            "value": attrs.get("Value", ""),
                            "lcsc_part": attrs.get("Supplier Part", ""),
                            "footprint": attrs.get("Footprint", ""),
                        }

                    if "value" in op.params:
                        attrs["Value"] = str(op.params["value"])
                    if "device_name" in op.params:
                        attrs["DeviceName"] = json.dumps(
                            {"name": str(op.params["device_name"]), "source": "eco-agent", "uuid": rec.record_id},
                            ensure_ascii=False,
                        )
                    if "lcsc_part" in op.params:
                        attrs["Supplier Part"] = str(op.params["lcsc_part"])
                    if "footprint" in op.params:
                        attrs["Footprint"] = str(op.params["footprint"])
                    attrs["ECO_Note"] = f"Updated by JLC-ECO-Agent ({op.op_id})"
                    inner["attrs"] = attrs

                    _append_updated_record(stream, rec, inner)
                    changed_files.append(rel)
                    after_state = {
                        "value": attrs.get("Value", ""),
                        "lcsc_part": attrs.get("Supplier Part", ""),
                        "footprint": attrs.get("Footprint", ""),
                    }

            if changed_files:
                diffs.append(
                    {
                        "op_id": op.op_id,
                        "action": op.action,
                        "target": op.target_ref,
                        "files": changed_files,
                        "before": before_state,
                        "after": after_state,
                    }
                )

        elif op.action == "widen_track":
            new_width_mm = float(op.params["width_mm"])
            new_width_mil = round(new_width_mm * MM_TO_MIL, 4)
            for rel, stream in project.pcb_files.items():
                active_lines = stream.active_records_by_type("LINE")
                if op.target_ref not in active_lines:
                    continue
                rec = active_lines[op.target_ref]
                inner = copy.deepcopy(rec.inner or {})
                old_mil = float(inner.get("width", 0.0))
                inner["width"] = new_width_mil
                _append_updated_record(stream, rec, inner)
                diffs.append(
                    {
                        "op_id": op.op_id,
                        "action": op.action,
                        "target": op.target_ref,
                        "net": inner.get("netName", ""),
                        "files": [rel],
                        "before": {"width_mm": round(old_mil / MM_TO_MIL, 4)},
                        "after": {"width_mm": new_width_mm},
                    }
                )

        elif op.action == "upgrade_via":
            new_hole_mm = float(op.params["hole_mm"])
            new_dia_mm = float(op.params["diameter_mm"])
            new_hole_mil = round(new_hole_mm * MM_TO_MIL, 4)
            new_dia_mil = round(new_dia_mm * MM_TO_MIL, 4)
            for rel, stream in project.pcb_files.items():
                active_vias = stream.active_records_by_type("VIA")
                if op.target_ref not in active_vias:
                    continue
                rec = active_vias[op.target_ref]
                inner = copy.deepcopy(rec.inner or {})
                old_hole_mm = round(float(inner.get("holeDiameter", 0.0)) / MM_TO_MIL, 4)
                old_dia_mm = round(float(inner.get("viaDiameter", 0.0)) / MM_TO_MIL, 4)
                inner["holeDiameter"] = new_hole_mil
                inner["viaDiameter"] = new_dia_mil
                _append_updated_record(stream, rec, inner)
                diffs.append(
                    {
                        "op_id": op.op_id,
                        "action": op.action,
                        "target": op.target_ref,
                        "net": inner.get("netName", ""),
                        "files": [rel],
                        "before": {"hole_mm": old_hole_mm, "diameter_mm": old_dia_mm},
                        "after": {"hole_mm": new_hole_mm, "diameter_mm": new_dia_mm},
                    }
                )

    return diffs


def _append_updated_record(stream: EdaStreamFile, old_rec: EdaRecord, new_inner: Dict[str, Any]) -> None:
    new_outer = dict(old_rec.outer)
    new_outer["ticket"] = stream.next_ticket()
    stream.records.append(
        EdaRecord(
            line_no=len(stream.records) + 1,
            raw_line="",
            outer=new_outer,
            inner=new_inner,
        )
    )


def _persist_project(project: Eprj3Project) -> None:
    for stream in list(project.sch_files.values()) + list(project.pcb_files.values()):
        stream.path.write_bytes(stream.serialize().encode("utf-8"))


def _build_bom(components: List[ComponentNode]) -> List[Dict[str, Any]]:
    grouped: Dict[tuple[str, str, str], List[str]] = {}
    for c in components:
        key = (c.value, c.footprint, c.lcsc_part)
        grouped.setdefault(key, []).append(c.designator)
    rows: List[Dict[str, Any]] = []
    for (val, fp, sku), refs in sorted(grouped.items(), key=lambda kv: kv[1][0]):
        rows.append(
            {
                "Designators": ",".join(sorted(refs)),
                "Quantity": len(refs),
                "Value": val,
                "Footprint": fp,
                "LCSC_Part": sku,
            }
        )
    return rows


def write_bom_csv(bom_rows: List[Dict[str, Any]], output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = ["Designators", "Quantity", "Value", "Footprint", "LCSC_Part"]
    with output_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in bom_rows:
            writer.writerow(row)


def render_eco_report_markdown(result: EcoExecutionResult) -> str:
    lines: List[str] = [
        "# JLC-ECO-Agent 工程变更与约束验证报告（ECO Report）",
        "",
        f"- **执行状态**: `{result.status}`",
        f"- **模型厂商 / 版本**: `{result.plan.vendor}` / `{result.plan.model}`",
        f"- **改版需求**: {result.plan.request_text}",
        f"- **变更前工程 SHA-256**: `{result.pre_snapshot_sha256[:16]}...`",
        f"- **变更后工程 SHA-256**: `{result.post_snapshot_sha256[:16]}...`",
        f"- **DFM 错误数变化**: `{sum(1 for v in result.dfm_before if v.severity == 'ERROR')}` -> `{sum(1 for v in result.dfm_after if v.severity == 'ERROR')}`",
        "",
    ]
    if result.blocked_reasons:
        lines.append("## 安全门禁拦截 / 回滚记录")
        for r in result.blocked_reasons:
            lines.append(f"- {r}")
        lines.append("")

    if result.semantic_diff:
        lines.append("## 语义级工程变更明细（Semantic Hardware Diff）")
        lines.append("| 操作 ID | 动作 | 目标 | 变更前 | 变更后 | 影响文件 |")
        lines.append("|---|---|---|---|---|---|")
        for d in result.semantic_diff:
            lines.append(
                f"| `{d['op_id']}` | `{d['action']}` | `{d['target']}` | "
                f"`{json.dumps(d['before'], ensure_ascii=False)}` | "
                f"`{json.dumps(d['after'], ensure_ascii=False)}` | `{', '.join(d['files'])}` |"
            )
        lines.append("")

    lines.append("## 同步 BOM 清单")
    lines.append("| 位号 | 数量 | 型号/参数 | 封装 | 立创商城编号 |")
    lines.append("|---|---:|---|---|---|")
    for row in result.bom_rows:
        lines.append(
            f"| {row['Designators']} | {row['Quantity']} | {row['Value']} | {row['Footprint']} | {row['LCSC_Part'] or '缺失'} |"
        )
    lines.append("")
    return "\n".join(lines)
