from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Set

from .eprj3_parser import Eprj3Project
from .models import ConstraintPolicy, DfmViolation, EcoOperation

SUPPORTED_ACTIONS: Set[str] = {
    "replace_component",
    "update_attr",
    "widen_track",
    "upgrade_via",
}

PROTECTED_ATTR_KEYS: Set[str] = {
    "value",
    "device_name",
    "lcsc_part",
    "footprint",
    "pin_count",
    "x",
    "y",
    "angle",
    "layer_id",
}


@dataclass(frozen=True)
class JlcpcbProcessSpec:
    """Conservative JLCPCB PCB process boundary profile (in mm, 1oz standard Cu baseline)."""

    min_trace_width_mm: float
    min_clearance_mm: float
    min_via_hole_mm: float
    min_via_diameter_mm: float
    min_annular_ring_mm: float


JLCPCB_SPECS: Dict[tuple[int, str], JlcpcbProcessSpec] = {
    (2, "standard"): JlcpcbProcessSpec(
        min_trace_width_mm=0.127,  # 5 mil
        min_clearance_mm=0.127,    # 5 mil
        min_via_hole_mm=0.30,
        min_via_diameter_mm=0.45,
        min_annular_ring_mm=0.075,
    ),
    (4, "standard"): JlcpcbProcessSpec(
        min_trace_width_mm=0.090,  # 3.5 mil
        min_clearance_mm=0.090,    # 3.5 mil
        min_via_hole_mm=0.20,
        min_via_diameter_mm=0.35,
        min_annular_ring_mm=0.075,
    ),
    (4, "advanced"): JlcpcbProcessSpec(
        min_trace_width_mm=0.090,
        min_clearance_mm=0.090,
        min_via_hole_mm=0.15,
        min_via_diameter_mm=0.25,
        min_annular_ring_mm=0.050,
    ),
}


def get_process_spec(policy: ConstraintPolicy) -> JlcpcbProcessSpec:
    key = (policy.pcb_layers, policy.jlcpcb_tier)
    if key not in JLCPCB_SPECS:
        supported = ", ".join(f"{l}L-{t}" for l, t in sorted(JLCPCB_SPECS))
        raise ValueError(
            f"Unsupported JLCPCB process profile `{policy.pcb_layers}L-{policy.jlcpcb_tier}`. "
            f"Supported profiles: {supported}"
        )
    return JLCPCB_SPECS[key]


def run_dfm_scan(project: Eprj3Project, policy: ConstraintPolicy) -> List[DfmViolation]:
    """Scan .eprj3 schematic & PCB streams against configured JLCPCB process and BOM rules."""
    spec = get_process_spec(policy)
    locked_nets: Set[str] = set(policy.locked_nets)
    violations: List[DfmViolation] = []

    # 1. Stream format integrity
    for err in project.validate_format():
        violations.append(
            DfmViolation(
                rule_id="FMT-001",
                severity="ERROR",
                target_type="FORMAT",
                target_id="stream",
                net_or_ref="project",
                message=err,
                auto_fixable=False,
            )
        )

    # 2. Copper trace width checks
    for tr in project.extract_tracks():
        is_locked = tr.locked or (tr.net_name in locked_nets)
        if tr.width_mm + 1e-4 < spec.min_trace_width_mm:
            violations.append(
                DfmViolation(
                    rule_id="JLC-DFM-TRACE-WIDTH",
                    severity="ERROR",
                    target_type="LINE",
                    target_id=tr.record_id,
                    net_or_ref=tr.net_name or "<unnamed>",
                    message=(
                        f"Trace `{tr.scoped_id}` (net `{tr.net_name}`, layer {tr.layer_id}) "
                        f"width {tr.width_mm:.3f}mm < {policy.pcb_layers}L {policy.jlcpcb_tier} "
                        f"limit {spec.min_trace_width_mm:.3f}mm"
                    ),
                    actual_value=tr.width_mm,
                    required_value=spec.min_trace_width_mm,
                    auto_fixable=not is_locked,
                    locked=is_locked,
                    source_file=tr.source_file,
                    scoped_id=tr.scoped_id,
                )
            )

    # 3. Via drill, outer diameter & annular ring checks
    for via in project.extract_vias():
        is_locked = via.locked or (via.net_name in locked_nets)
        if via.hole_mm + 1e-4 < spec.min_via_hole_mm:
            violations.append(
                DfmViolation(
                    rule_id="JLC-DFM-VIA-DRILL",
                    severity="ERROR",
                    target_type="VIA",
                    target_id=via.record_id,
                    net_or_ref=via.net_name or "<unnamed>",
                    message=(
                        f"Via `{via.scoped_id}` (net `{via.net_name}`) "
                        f"drill {via.hole_mm:.3f}mm < {policy.pcb_layers}L {policy.jlcpcb_tier} "
                        f"limit {spec.min_via_hole_mm:.3f}mm"
                    ),
                    actual_value=via.hole_mm,
                    required_value=spec.min_via_hole_mm,
                    auto_fixable=not is_locked,
                    locked=is_locked,
                    source_file=via.source_file,
                    scoped_id=via.scoped_id,
                )
            )
        if via.diameter_mm + 1e-4 < spec.min_via_diameter_mm:
            violations.append(
                DfmViolation(
                    rule_id="JLC-DFM-VIA-DIAMETER",
                    severity="ERROR",
                    target_type="VIA",
                    target_id=via.record_id,
                    net_or_ref=via.net_name or "<unnamed>",
                    message=(
                        f"Via `{via.scoped_id}` (net `{via.net_name}`) "
                        f"outer diameter {via.diameter_mm:.3f}mm < limit {spec.min_via_diameter_mm:.3f}mm"
                    ),
                    actual_value=via.diameter_mm,
                    required_value=spec.min_via_diameter_mm,
                    auto_fixable=not is_locked,
                    locked=is_locked,
                    source_file=via.source_file,
                    scoped_id=via.scoped_id,
                )
            )
        annular = round((via.diameter_mm - via.hole_mm) / 2.0, 4)
        if annular + 1e-4 < spec.min_annular_ring_mm:
            violations.append(
                DfmViolation(
                    rule_id="JLC-DFM-VIA-ANNULAR",
                    severity="ERROR",
                    target_type="VIA",
                    target_id=via.record_id,
                    net_or_ref=via.net_name or "<unnamed>",
                    message=(
                        f"Via `{via.scoped_id}` (net `{via.net_name}`) "
                        f"annular ring {annular:.3f}mm < limit {spec.min_annular_ring_mm:.3f}mm"
                    ),
                    actual_value=annular,
                    required_value=spec.min_annular_ring_mm,
                    auto_fixable=not is_locked,
                    locked=is_locked,
                    source_file=via.source_file,
                    scoped_id=via.scoped_id,
                )
            )

    # 4. BOM / LCSC SMT readiness check
    for comp in project.extract_components():
        if not comp.lcsc_part:
            violations.append(
                DfmViolation(
                    rule_id="JLC-BOM-MISSING-SKU",
                    severity="WARNING",
                    target_type="COMPONENT",
                    target_id=comp.record_id,
                    net_or_ref=comp.designator,
                    message=f"Component `{comp.designator}` ({comp.value}) missing LCSC Supplier Part number.",
                    auto_fixable=False,
                    source_file=comp.source_file,
                    scoped_id=comp.scoped_id,
                )
            )

    return violations


def _resolve_target_file_and_id(op: EcoOperation) -> tuple[str | None, str]:
    """Support scoped target references like `pcb/PCB1.epcb2::e1002` or explicit `op.target_file`."""
    if "::" in op.target_ref:
        file_part, raw_id = op.target_ref.split("::", 1)
        return (op.target_file or file_part), raw_id
    return op.target_file, op.target_ref


def audit_eco_safety(
    project: Eprj3Project,
    policy: ConstraintPolicy,
    operations: List[EcoOperation],
) -> List[str]:
    """Constraint Guard & Electrical Safety Gate: block destructive, locked, ambiguous, or unsupported ECO actions."""
    blocked: List[str] = []
    comps = {c.designator: c for c in project.extract_components()}
    comp_instances = project.extract_component_instances()
    tracks = project.extract_tracks()
    vias = project.extract_vias()
    locked_refs = set(policy.locked_designators) | {c.designator for c in comps.values() if c.locked}
    locked_nets = set(policy.locked_nets)
    power_rails = {p.upper() for p in policy.protect_power_rails}
    spec = get_process_spec(policy)

    for op in operations:
        act = op.action
        target_file, ref = _resolve_target_file_and_id(op)

        # 1. Explicit safety checks for dangerous actions (even before unsupported check so reasons are specific)
        if act in {"move_component", "delete_component"} and ref in locked_refs:
            blocked.append(
                f"[CONSTRAINT_LOCK] Operation `{op.op_id}` ({act} `{ref}`) blocked: "
                f"component `{ref}` is locked by design constraint policy."
            )

        if act == "delete_component":
            existing = comps.get(ref)
            if existing and str(existing.raw_attrs.get("CriticalDecoupling", "")).lower() == "true":
                blocked.append(
                    f"[ELECTRICAL_SAFETY] Operation `{op.op_id}` deletes critical power decoupling "
                    f"capacitor `{ref}` without replacement."
                )

        if act == "short_nets":
            net_a = str(op.params.get("net_a", "")).upper()
            net_b = str(op.params.get("net_b", "")).upper()
            if net_a != net_b and net_a in power_rails and net_b in power_rails:
                blocked.append(
                    f"[POWER_RAIL_SHORT] Operation `{op.op_id}` attempts to short distinct power rails "
                    f"`{net_a}` <-> `{net_b}` (catastrophic short-circuit risk)."
                )

        # 2. Reject any unsupported/unimplemented action cleanly (never silently no-op into APPLIED)
        if act not in SUPPORTED_ACTIONS:
            blocked.append(
                f"[UNSUPPORTED_ACTION] Operation `{op.op_id}` uses unsupported action `{act}` "
                f"(supported: {', '.join(sorted(SUPPORTED_ACTIONS))})."
            )
            continue

        # 3. Component replacement & attribute mutation audits
        if act in {"replace_component", "update_attr"}:
            matching_insts = [
                c
                for c in comp_instances
                if c.designator == ref and (target_file is None or c.source_file == target_file)
            ]
            if not matching_insts:
                blocked.append(
                    f"[TARGET_NOT_FOUND] Operation `{op.op_id}` target component `{op.target_ref}` not found."
                )
                continue

            if ref in locked_refs:
                if act == "replace_component" or any(k.lower() in PROTECTED_ATTR_KEYS for k in op.params):
                    blocked.append(
                        f"[CONSTRAINT_LOCK] Operation `{op.op_id}` ({act} `{ref}`) blocked: "
                        f"component `{ref}` is locked."
                    )

            existing = comps.get(ref)
            if act == "replace_component" and existing is not None:
                # Pin count compatibility
                new_pins = int(op.params.get("pin_count", 0) or 0)
                if existing.pin_count > 0 and new_pins > 0 and existing.pin_count != new_pins:
                    blocked.append(
                        f"[PIN_MISMATCH] Operation `{op.op_id}` replaces `{ref}` "
                        f"({existing.pin_count}-pin) with {new_pins}-pin device without verified pad/net remapping."
                    )

                # Footprint compatibility (changing physical package without pad/copper migration breaks PCB)
                new_fp = str(op.params.get("footprint") or "").strip()
                if existing.footprint and new_fp and existing.footprint.upper() != new_fp.upper():
                    blocked.append(
                        f"[FOOTPRINT_MISMATCH] Operation `{op.op_id}` attempts cross-package replacement "
                        f"on `{ref}` (`{existing.footprint}` -> `{new_fp}`) without physical footprint/pad migration."
                    )

                # Electrical current derating compatibility
                req_ma = existing.required_current_ma
                if req_ma is None and ref in policy.min_rail_current_ma:
                    req_ma = policy.min_rail_current_ma[ref]
                cand_ma = op.params.get("rated_current_ma")
                if req_ma is not None and cand_ma is not None:
                    try:
                        cand_val = float(cand_ma)
                        if cand_val + 1e-6 < float(req_ma):
                            blocked.append(
                                f"[ELECTRICAL_SPEC_INSUFFICIENT] Operation `{op.op_id}` candidate for `{ref}` "
                                f"rated at {cand_val:.0f}mA < required rail load {float(req_ma):.0f}mA."
                            )
                    except (TypeError, ValueError):
                        blocked.append(
                            f"[INVALID_PARAM] Operation `{op.op_id}` has invalid rated_current_ma `{cand_ma}`."
                        )

        # 4. Trace widening audit (strict ambiguity + lock + minimum process width)
        elif act == "widen_track":
            matches = [
                t
                for t in tracks
                if t.record_id == ref and (target_file is None or t.source_file == target_file)
            ]
            if not matches:
                blocked.append(
                    f"[TARGET_NOT_FOUND] Operation `{op.op_id}` trace `{op.target_ref}` not found."
                )
                continue
            if len(matches) > 1:
                files_str = ", ".join(m.source_file for m in matches)
                blocked.append(
                    f"[AMBIGUOUS_TARGET] Operation `{op.op_id}` trace `{ref}` matches {len(matches)} PCBs "
                    f"({files_str}). Disambiguate with `<rel_path>::{ref}` or `target_file`."
                )
                continue
            tr = matches[0]
            if tr.locked or tr.net_name in locked_nets:
                blocked.append(
                    f"[NET_LOCK] Operation `{op.op_id}` modifies locked trace `{tr.scoped_id}` on net `{tr.net_name}`."
                )
            try:
                new_w = float(op.params["width_mm"])
            except (KeyError, TypeError, ValueError):
                blocked.append(f"[INVALID_PARAM] Operation `{op.op_id}` missing numeric `width_mm`.")
                continue
            if new_w + 1e-4 < spec.min_trace_width_mm:
                blocked.append(
                    f"[DFM_PARAM_VIOLATION] Operation `{op.op_id}` sets trace `{tr.scoped_id}` width "
                    f"{new_w:.3f}mm < limit {spec.min_trace_width_mm:.3f}mm."
                )
            if new_w + 1e-4 < tr.width_mm:
                blocked.append(
                    f"[TRACE_SHRINK_BLOCKED] Operation `{op.op_id}` would narrow trace `{tr.scoped_id}` "
                    f"from {tr.width_mm:.4f}mm to {new_w:.4f}mm."
                )

        # 5. Via upgrade audit (strict ambiguity + lock + no shrinking + process limits)
        elif act == "upgrade_via":
            matches = [
                v
                for v in vias
                if v.record_id == ref and (target_file is None or v.source_file == target_file)
            ]
            if not matches:
                blocked.append(
                    f"[TARGET_NOT_FOUND] Operation `{op.op_id}` via `{op.target_ref}` not found."
                )
                continue
            if len(matches) > 1:
                files_str = ", ".join(m.source_file for m in matches)
                blocked.append(
                    f"[AMBIGUOUS_TARGET] Operation `{op.op_id}` via `{ref}` matches {len(matches)} PCBs "
                    f"({files_str}). Disambiguate with `<rel_path>::{ref}` or `target_file`."
                )
                continue
            via = matches[0]
            if via.locked or via.net_name in locked_nets:
                blocked.append(
                    f"[NET_LOCK] Operation `{op.op_id}` modifies locked via `{via.scoped_id}` on net `{via.net_name}`."
                )
            try:
                new_h = float(op.params["hole_mm"])
                new_d = float(op.params["diameter_mm"])
            except (KeyError, TypeError, ValueError):
                blocked.append(f"[INVALID_PARAM] Operation `{op.op_id}` missing numeric `hole_mm`/`diameter_mm`.")
                continue
            if new_h + 1e-4 < via.hole_mm or new_d + 1e-4 < via.diameter_mm:
                blocked.append(
                    f"[VIA_SHRINK_BLOCKED] Operation `{op.op_id}` would shrink via `{via.scoped_id}` "
                    f"({via.hole_mm:.3f}/{via.diameter_mm:.3f}mm -> {new_h:.3f}/{new_d:.3f}mm)."
                )
            annular = (new_d - new_h) / 2.0
            if (
                new_h + 1e-4 < spec.min_via_hole_mm
                or new_d + 1e-4 < spec.min_via_diameter_mm
                or annular + 1e-4 < spec.min_annular_ring_mm
            ):
                blocked.append(
                    f"[DFM_PARAM_VIOLATION] Operation `{op.op_id}` via `{via.scoped_id}` target "
                    f"{new_h:.3f}/{new_d:.3f}mm (annular {annular:.3f}mm) fails JLCPCB limits."
                )

    return blocked
