from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Set

from .eprj3_parser import Eprj3Project
from .models import ConstraintPolicy, DfmViolation, EcoOperation


@dataclass(frozen=True)
class JlcpcbProcessSpec:
    """Real JLCPCB PCB manufacturing capability limits (in mm)."""

    min_trace_width_mm: float
    min_via_hole_mm: float
    min_via_diameter_mm: float
    min_annular_ring_mm: float


JLCPCB_SPECS: Dict[tuple[int, str], JlcpcbProcessSpec] = {
    (2, "standard"): JlcpcbProcessSpec(
        min_trace_width_mm=0.127,  # 5 mil
        min_via_hole_mm=0.30,
        min_via_diameter_mm=0.45,
        min_annular_ring_mm=0.075,
    ),
    (4, "standard"): JlcpcbProcessSpec(
        min_trace_width_mm=0.090,  # 3.5 mil
        min_via_hole_mm=0.20,
        min_via_diameter_mm=0.35,
        min_annular_ring_mm=0.075,
    ),
    (4, "advanced"): JlcpcbProcessSpec(
        min_trace_width_mm=0.090,
        min_via_hole_mm=0.15,
        min_via_diameter_mm=0.25,
        min_annular_ring_mm=0.050,
    ),
}


def get_process_spec(policy: ConstraintPolicy) -> JlcpcbProcessSpec:
    key = (policy.pcb_layers, policy.jlcpcb_tier)
    return JLCPCB_SPECS.get(key, JLCPCB_SPECS[(4, "standard")])


def run_dfm_scan(project: Eprj3Project, policy: ConstraintPolicy) -> List[DfmViolation]:
    """Scan .eprj3 schematic & PCB streams against JLCPCB process and BOM rules."""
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
                        f"Trace `{tr.record_id}` (net `{tr.net_name}`, layer {tr.layer_id}) "
                        f"width {tr.width_mm:.3f}mm < JLCPCB {policy.pcb_layers}L {policy.jlcpcb_tier} "
                        f"limit {spec.min_trace_width_mm:.3f}mm"
                    ),
                    actual_value=tr.width_mm,
                    required_value=spec.min_trace_width_mm,
                    auto_fixable=not is_locked,
                    locked=is_locked,
                )
            )

    # 3. Via drill & annular ring checks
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
                        f"Via `{via.record_id}` (net `{via.net_name}`) "
                        f"drill {via.hole_mm:.3f}mm < JLCPCB {policy.pcb_layers}L {policy.jlcpcb_tier} "
                        f"limit {spec.min_via_hole_mm:.3f}mm"
                    ),
                    actual_value=via.hole_mm,
                    required_value=spec.min_via_hole_mm,
                    auto_fixable=not is_locked,
                    locked=is_locked,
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
                        f"Via `{via.record_id}` (net `{via.net_name}`) "
                        f"annular ring {annular:.3f}mm < limit {spec.min_annular_ring_mm:.3f}mm"
                    ),
                    actual_value=annular,
                    required_value=spec.min_annular_ring_mm,
                    auto_fixable=not is_locked,
                    locked=is_locked,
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
                )
            )

    return violations


def audit_eco_safety(
    project: Eprj3Project,
    policy: ConstraintPolicy,
    operations: List[EcoOperation],
) -> List[str]:
    """Constraint Guard & Electrical Safety Gate: block destructive or locked ECO actions."""
    blocked: List[str] = []
    comps = {c.designator: c for c in project.extract_components()}
    tracks = {t.record_id: t for t in project.extract_tracks()}
    vias = {v.record_id: v for v in project.extract_vias()}
    locked_refs = set(policy.locked_designators) | {c.designator for c in comps.values() if c.locked}
    locked_nets = set(policy.locked_nets)
    power_rails = {p.upper() for p in policy.protect_power_rails}

    for op in operations:
        act = op.action
        ref = op.target_ref

        if act in {"move_component", "delete_component"} and ref in locked_refs:
            blocked.append(
                f"[CONSTRAINT_LOCK] Operation `{op.op_id}` ({act} `{ref}`) blocked: "
                f"component `{ref}` is locked by design constraint policy."
            )

        if act == "replace_component":
            if ref in locked_refs:
                blocked.append(
                    f"[CONSTRAINT_LOCK] Operation `{op.op_id}` (replace `{ref}`) blocked: "
                    f"component `{ref}` is locked."
                )
            existing = comps.get(ref)
            new_pins = int(op.params.get("pin_count", 0) or 0)
            if existing and existing.pin_count > 0 and new_pins > 0 and existing.pin_count != new_pins:
                if not op.params.get("pin_remap"):
                    blocked.append(
                        f"[PIN_MISMATCH] Operation `{op.op_id}` replaces `{ref}` "
                        f"({existing.pin_count}-pin) with {new_pins}-pin device without explicit pin_remap."
                    )

        if act == "delete_component":
            existing = comps.get(ref)
            if existing and existing.raw_attrs.get("CriticalDecoupling", "").lower() == "true":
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

        if act == "widen_track":
            tr = tracks.get(ref)
            if tr and (tr.locked or tr.net_name in locked_nets):
                blocked.append(
                    f"[NET_LOCK] Operation `{op.op_id}` modifies locked trace `{ref}` on net `{tr.net_name}`."
                )

        if act == "upgrade_via":
            via = vias.get(ref)
            if via and (via.locked or via.net_name in locked_nets):
                blocked.append(
                    f"[NET_LOCK] Operation `{op.op_id}` modifies locked via `{ref}` on net `{via.net_name}`."
                )

    return blocked
