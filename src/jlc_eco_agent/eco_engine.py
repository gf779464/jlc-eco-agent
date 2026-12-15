from __future__ import annotations

import copy
import csv
import dataclasses
import json
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .cli_bridge import validate_stream_with_cli
from .connectivity import build_connectivity_graph, compare_connectivity
from .dfm_checker import _resolve_target_file_and_id, audit_eco_safety, get_process_spec, run_dfm_scan
from .geometry import check_local_clearance_regressions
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
    DfmViolation,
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
        min_rail_current_ma={str(k): float(v) for k, v in (raw.get("min_rail_current_ma") or {}).items()},
        pcb_layers=int(raw.get("pcb_layers", 4)),
        jlcpcb_tier=str(raw.get("jlcpcb_tier", "standard")),
    )


def _dfm_error_signatures(violations: List[DfmViolation]) -> set[tuple[str, str, str]]:
    return {
        (v.rule_id, v.source_file, v.target_id)
        for v in violations
        if v.severity == "ERROR"
    }


def _protected_state_snapshot(project: Eprj3Project, policy: ConstraintPolicy) -> Dict[str, Any]:
    locked_refs = set(policy.locked_designators)
    locked_nets = set(policy.locked_nets)
    comp_states = {
        c.scoped_id: (c.designator, c.value, c.lcsc_part, c.footprint, c.x, c.y, c.angle)
        for c in project.extract_component_instances()
        if c.locked or c.designator in locked_refs
    }
    track_states = {
        t.scoped_id: (t.net_name, t.layer_id, t.width_mm, t.start_x, t.start_y, t.end_x, t.end_y)
        for t in project.extract_tracks()
        if t.locked or t.net_name in locked_nets
    }
    via_states = {
        v.scoped_id: (v.net_name, v.x, v.y, v.hole_mm, v.diameter_mm)
        for v in project.extract_vias()
        if v.locked or v.net_name in locked_nets
    }
    return {
        "components": comp_states,
        "tracks": track_states,
        "vias": via_states,
        "outline_sha256": project.extract_board_outline_signature() if policy.lock_board_outline else "",
    }


def execute_eco_plan(
    project_dir: Path,
    plan: EcoPlan,
    policy: ConstraintPolicy,
    dry_run: bool = False,
    cli_validator: Optional[Callable[[Path], Dict[str, Any]]] = None,
    post_write_hook: Optional[Callable[[Path], None]] = None,
) -> EcoExecutionResult:
    """Execute an EcoPlan atomically with strict safety gate, post-change invariants, and rollback guard."""
    project_dir = Path(project_dir).resolve()
    project_before = load_eprj3_project(project_dir)
    dfm_before = run_dfm_scan(project_before, policy)
    pre_sha = compute_project_sha256(project_dir)
    protected_before = _protected_state_snapshot(project_before, policy)

    # 0. Empty plans must NEVER return APPLIED
    if not plan.operations:
        return EcoExecutionResult(
            status="NO_CHANGE",
            plan=plan,
            blocked_reasons=[],
            dfm_before=dfm_before,
            dfm_after=dfm_before,
            semantic_diff=[],
            bom_rows=_build_bom(project_before.extract_components()),
            pre_snapshot_sha256=pre_sha,
            post_snapshot_sha256=pre_sha,
        )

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
            semantic_diff, op_misses = _apply_operations_in_memory(working_project, plan.operations)

            if op_misses or not semantic_diff:
                reasons = op_misses or ["[NO_EFFECTIVE_MUTATION] Plan produced zero semantic changes."]
                return EcoExecutionResult(
                    status="REJECTED_SAFE",
                    plan=plan,
                    blocked_reasons=reasons,
                    dfm_before=dfm_before,
                    dfm_after=dfm_before,
                    semantic_diff=[],
                    bom_rows=_build_bom(project_before.extract_components()),
                    pre_snapshot_sha256=pre_sha,
                    post_snapshot_sha256=pre_sha,
                )

            written_files: List[str] = []
            if not dry_run:
                written_files = _persist_dirty_files(working_project)
                if post_write_hook is not None:
                    post_write_hook(project_dir)

            project_after = working_project if dry_run else load_eprj3_project(project_dir)
            format_errors = project_after.validate_format()
            dfm_after = run_dfm_scan(project_after, policy)
            protected_after = _protected_state_snapshot(project_after, policy)

            rollback_reasons: List[str] = []
            for err in format_errors:
                rollback_reasons.append(f"[FORMAT_REGRESSION] {err}")

            # Check for any NEW DFM ERROR introduced by the ECO
            new_dfm_errors = _dfm_error_signatures(dfm_after) - _dfm_error_signatures(dfm_before)
            if new_dfm_errors:
                rollback_reasons.append(
                    f"[DFM_REGRESSION] Introduced {len(new_dfm_errors)} new DFM error(s): "
                    f"{sorted(new_dfm_errors)}"
                )

            # Verify locked components, locked nets, and board outline remained untouched
            if protected_after != protected_before:
                rollback_reasons.append(
                    "[PROTECTED_STATE_MUTATED] Locked component, locked net, or board outline changed."
                )

            # Check local copper-to-copper clearance regressions around mutated tracks & vias
            spec = get_process_spec(policy)
            mutated_tracks = [d["target"] for d in semantic_diff if d.get("action") == "widen_track"]
            mutated_vias = [d["target"] for d in semantic_diff if d.get("action") == "upgrade_via"]
            clr_viols = check_local_clearance_regressions(
                project_before,
                project_after,
                mutated_track_ids=mutated_tracks,
                mutated_via_ids=mutated_vias,
                min_clearance_mm=spec.min_clearance_mm,
            )
            clr_dicts = [dataclasses.asdict(v) for v in clr_viols]
            for cv in clr_viols:
                rollback_reasons.append(f"[CLEARANCE_REGRESSION] {cv.message}")

            # Check pre/post connectivity invariants (PAD_NET bindings & net presence)
            conn_diff = compare_connectivity(
                build_connectivity_graph(project_before),
                build_connectivity_graph(project_after),
            )
            if not conn_diff["preserved"]:
                rollback_reasons.append(
                    f"[CONNECTIVITY_REGRESSION] Unintended net/pad connectivity change detected: "
                    f"removed_pads={len(conn_diff['removed_pads'])}, "
                    f"reassigned_pads={len(conn_diff['reassigned_pads'])}, "
                    f"removed_nets={conn_diff['removed_nets']}"
                )

            # Validate ALL modified streams with EasyEDA Pro CLI (if available / injected)
            validator = cli_validator or validate_stream_with_cli
            cli_results: List[Dict[str, Any]] = []
            dirty_streams = _collect_dirty_streams(working_project)
            for rel, stream in dirty_streams:
                res_cli = validator(stream.path)
                res_cli["file"] = rel
                cli_results.append(res_cli)
                if not res_cli.get("ok", False):
                    rollback_reasons.append(
                        f"[CLI_VALIDATION_FAILED] `{rel}` failed validator ({res_cli.get('mode')}): "
                        f"{res_cli.get('error') or res_cli.get('raw')}"
                    )

            cli_summary = {
                "all_ok": all(r.get("ok", False) for r in cli_results),
                "checked_files": cli_results,
            }

            if rollback_reasons:
                restored_sha = (
                    restore_project_snapshot(backup_dir, project_dir) if not dry_run else pre_sha
                )
                return EcoExecutionResult(
                    status="ROLLED_BACK",
                    plan=plan,
                    blocked_reasons=rollback_reasons,
                    dfm_before=dfm_before,
                    dfm_after=dfm_before,
                    semantic_diff=[],
                    bom_rows=_build_bom(project_before.extract_components()),
                    pre_snapshot_sha256=pre_sha,
                    post_snapshot_sha256=restored_sha,
                    cli_validation=cli_summary,
                    written_files=[],
                    clearance_violations=clr_dicts,
                    connectivity_diff=conn_diff,
                )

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
                cli_validation=cli_summary,
                written_files=written_files,
                clearance_violations=[],
                connectivity_diff=conn_diff,
            )
        except Exception as exc:
            restored_sha = restore_project_snapshot(backup_dir, project_dir) if not dry_run else pre_sha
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
                written_files=[],
            )


def _apply_operations_in_memory(
    project: Eprj3Project,
    operations: List[EcoOperation],
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Append scoped log-structured ticket updates to .esch2 / .epcb2 streams and build semantic diff."""
    diffs: List[Dict[str, Any]] = []
    misses: List[str] = []

    for op in operations:
        target_file, ref = _resolve_target_file_and_id(op)

        if op.action in {"replace_component", "update_attr"}:
            changed_files: List[str] = []
            before_state: Dict[str, Any] = {}
            after_state: Dict[str, Any] = {}

            file_groups: List[Tuple[str, EdaStreamFile, Tuple[str, ...]]] = (
                [(rel, s, ("SCH_PAGE", "SCH")) for rel, s in project.sch_files.items()]
                + [(rel, s, ("PCB",)) for rel, s in project.pcb_files.items()]
            )

            for rel, stream, doc_types in file_groups:
                if target_file is not None and rel != target_file:
                    continue
                for doc in stream.primary_documents(doc_types):
                    # Index child ATTR records by (parentId, key) for real EasyEDA Pro SCH_PAGE writeback
                    child_by_parent: Dict[str, Dict[str, EdaRecord]] = {}
                    for attr_rec in doc.active_records_by_type("ATTR").values():
                        ainner = attr_rec.inner or {}
                        pid = str(ainner.get("parentId") or "")
                        akey = str(ainner.get("key") or "")
                        if pid and akey:
                            child_by_parent.setdefault(pid, {})[akey] = attr_rec

                    for rec in doc.active_records_by_type("COMPONENT").values():
                        inner = copy.deepcopy(rec.inner or {})
                        attrs = dict(inner.get("attrs") or {})
                        children = child_by_parent.get(rec.record_id, {})

                        desig_inline = str(attrs.get("Designator") or attrs.get("Name") or "").strip()
                        desig_child = str(
                            (children.get("Designator").inner or {}).get("value", "")
                            if "Designator" in children
                            else ""
                        ).strip()
                        desig = desig_child or desig_inline
                        if desig != ref:
                            continue

                        uses_child_attrs = bool(children) and not desig_inline

                        if not before_state:
                            before_state = {
                                "value": (
                                    (children["Value"].inner or {}).get("value", "")
                                    if "Value" in children and (children["Value"].inner or {}).get("value") is not None
                                    else attrs.get("Value", "")
                                ),
                                "lcsc_part": (
                                    (children["Supplier Part"].inner or {}).get("value", "")
                                    if "Supplier Part" in children and (children["Supplier Part"].inner or {}).get("value") is not None
                                    else attrs.get("Supplier Part", "")
                                ),
                                "footprint": (
                                    (children["Footprint"].inner or {}).get("value", "")
                                    if "Footprint" in children and (children["Footprint"].inner or {}).get("value") is not None
                                    else attrs.get("Footprint", "")
                                ),
                            }

                        field_updates: Dict[str, str] = {}
                        if "value" in op.params:
                            field_updates["Value"] = str(op.params["value"])
                        if "lcsc_part" in op.params:
                            field_updates["Supplier Part"] = str(op.params["lcsc_part"])
                        if "footprint" in op.params:
                            field_updates["Footprint"] = str(op.params["footprint"])
                        if "rated_current_ma" in op.params:
                            field_updates["RatedCurrent_mA"] = str(op.params["rated_current_ma"])
                        field_updates["ECO_Note"] = f"Updated by JLC-ECO-Agent ({op.op_id})"

                        if uses_child_attrs:
                            # Update existing child ATTR records or append new child ATTR records in this DOCHEAD
                            for akey, aval in field_updates.items():
                                if akey in children:
                                    old_attr = children[akey]
                                    new_inner = copy.deepcopy(old_attr.inner or {})
                                    new_inner["value"] = aval
                                    _append_updated_record(stream, old_attr, new_inner)
                                else:
                                    next_t = stream.next_ticket(doc.doc_uuid)
                                    new_id = f"eco_{rec.record_id}_{akey.lower().replace(' ', '_')}_{next_t}"
                                    new_outer = {"type": "ATTR", "ticket": next_t, "id": new_id}
                                    new_inner = {
                                        "groupId": "",
                                        "locked": False,
                                        "zIndex": 999,
                                        "parentId": rec.record_id,
                                        "key": akey,
                                        "value": aval,
                                        "keyVisible": False,
                                        "valueVisible": False,
                                        "x": None,
                                        "y": None,
                                    }
                                    stream.append_record_to_doc(
                                        doc.doc_uuid,
                                        EdaRecord(
                                            line_no=0,
                                            raw_line="",
                                            outer=new_outer,
                                            inner=new_inner,
                                            doc_type=doc.doc_type,
                                            doc_uuid=doc.doc_uuid,
                                        ),
                                    )
                        else:
                            for akey, aval in field_updates.items():
                                attrs[akey] = aval
                            if "device_name" in op.params:
                                attrs["DeviceName"] = json.dumps(
                                    {"name": str(op.params["device_name"]), "source": "eco-agent", "uuid": rec.record_id},
                                    ensure_ascii=False,
                                )
                            inner["attrs"] = attrs
                            _append_updated_record(stream, rec, inner)

                        changed_files.append(rel)
                        after_state = {
                            "value": field_updates.get("Value", before_state.get("value", "")),
                            "lcsc_part": field_updates.get("Supplier Part", before_state.get("lcsc_part", "")),
                            "footprint": field_updates.get("Footprint", before_state.get("footprint", "")),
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
            else:
                misses.append(f"[TARGET_NOT_HIT] Operation `{op.op_id}` matched zero records for `{op.target_ref}`.")

        elif op.action == "widen_track":
            new_width_mm = float(op.params["width_mm"])
            new_width_mil = round(new_width_mm * MM_TO_MIL, 4)
            hit = False
            for rel, stream in project.pcb_files.items():
                if target_file is not None and rel != target_file:
                    continue
                for doc in stream.primary_documents(("PCB",)):
                    active_lines = doc.active_records_by_type("LINE")
                    if ref not in active_lines:
                        continue
                    rec = active_lines[ref]
                    inner = copy.deepcopy(rec.inner or {})
                    old_mil = float(inner.get("width", 0.0))
                    inner["width"] = new_width_mil
                    _append_updated_record(stream, rec, inner)
                    hit = True
                    diffs.append(
                        {
                            "op_id": op.op_id,
                            "action": op.action,
                            "target": f"{rel}::{ref}",
                            "net": inner.get("netName", ""),
                            "files": [rel],
                            "before": {"width_mm": round(old_mil / MM_TO_MIL, 4)},
                            "after": {"width_mm": new_width_mm},
                        }
                    )
            if not hit:
                misses.append(f"[TARGET_NOT_HIT] Operation `{op.op_id}` matched zero traces for `{op.target_ref}`.")

        elif op.action == "upgrade_via":
            new_hole_mm = float(op.params["hole_mm"])
            new_dia_mm = float(op.params["diameter_mm"])
            new_hole_mil = round(new_hole_mm * MM_TO_MIL, 4)
            new_dia_mil = round(new_dia_mm * MM_TO_MIL, 4)
            hit = False
            for rel, stream in project.pcb_files.items():
                if target_file is not None and rel != target_file:
                    continue
                for doc in stream.primary_documents(("PCB",)):
                    active_vias = doc.active_records_by_type("VIA")
                    if ref not in active_vias:
                        continue
                    rec = active_vias[ref]
                    inner = copy.deepcopy(rec.inner or {})
                    old_hole_mm = round(float(inner.get("holeDiameter", 0.0)) / MM_TO_MIL, 4)
                    old_dia_mm = round(float(inner.get("viaDiameter", 0.0)) / MM_TO_MIL, 4)
                    inner["holeDiameter"] = new_hole_mil
                    inner["viaDiameter"] = new_dia_mil
                    _append_updated_record(stream, rec, inner)
                    hit = True
                    diffs.append(
                        {
                            "op_id": op.op_id,
                            "action": op.action,
                            "target": f"{rel}::{ref}",
                            "net": inner.get("netName", ""),
                            "files": [rel],
                            "before": {"hole_mm": old_hole_mm, "diameter_mm": old_dia_mm},
                            "after": {"hole_mm": new_hole_mm, "diameter_mm": new_dia_mm},
                        }
                    )
            if not hit:
                misses.append(f"[TARGET_NOT_HIT] Operation `{op.op_id}` matched zero vias for `{op.target_ref}`.")

    return diffs, misses


def _append_updated_record(stream: EdaStreamFile, old_rec: EdaRecord, new_inner: Dict[str, Any]) -> None:
    new_outer = dict(old_rec.outer or {})
    new_outer["ticket"] = stream.next_ticket(old_rec.doc_uuid)
    stream.append_record_to_doc(
        old_rec.doc_uuid,
        EdaRecord(
            line_no=0,
            raw_line="",
            outer=new_outer,
            inner=new_inner,
            doc_type=old_rec.doc_type,
            doc_uuid=old_rec.doc_uuid,
        ),
    )


def _collect_dirty_streams(project: Eprj3Project) -> List[Tuple[str, EdaStreamFile]]:
    return [
        (rel, s)
        for rel, s in list(project.sch_files.items()) + list(project.pcb_files.items())
        if s.dirty
    ]


def _persist_dirty_files(project: Eprj3Project) -> List[str]:
    """Persist ONLY modified streams, leaving all untouched files byte-for-byte intact."""
    written: List[str] = []
    for rel, stream in _collect_dirty_streams(project):
        stream.path.write_bytes(stream.serialize().encode("utf-8"))
        written.append(rel)
    return written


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
