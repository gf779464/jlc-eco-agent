from __future__ import annotations

import copy
import dataclasses
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .dfm_checker import get_process_spec
from .eco_engine import execute_eco_plan
from .eprj3_parser import load_eprj3_project
from .llm_adapter import generate_eco_plan
from .models import ConstraintPolicy, EcoExecutionResult, EcoOperation, EcoPlan

# Hard safety blocks must NEVER be retried or circumvented
NON_RETRYABLE_TAGS = (
    "[CONSTRAINT_LOCK]",
    "[NET_LOCK]",
    "[ELECTRICAL_SAFETY]",
    "[POWER_RAIL_SHORT]",
    "[FOOTPRINT_MISMATCH]",
    "[PIN_MISMATCH]",
    "[ELECTRICAL_SPEC_INSUFFICIENT]",
    "[UNSUPPORTED_ACTION]",
)


@dataclass
class AgentAttemptRecord:
    """Auditable trace of one planning + validation round in the closed-loop ECO agent."""

    attempt: int
    status: str
    operations_count: int
    blocked_reasons: List[str] = field(default_factory=list)
    clearance_violations: List[Dict[str, Any]] = field(default_factory=list)
    semantic_diff: List[Dict[str, Any]] = field(default_factory=list)
    replan_note: str = ""


@dataclass
class AgentLoopResult:
    """Full auditable trace of the closed-loop self-repair ECO agent."""

    final_result: EcoExecutionResult
    attempts: List[AgentAttemptRecord] = field(default_factory=list)
    self_repaired: bool = False


def _is_recoverable_failure(res: EcoExecutionResult) -> bool:
    if res.status not in {"ROLLED_BACK", "REJECTED_SAFE"}:
        return False
    joined = "\n".join(res.blocked_reasons)
    if any(tag in joined for tag in NON_RETRYABLE_TAGS):
        return False
    # Geometric clearance regressions with explicit safe bounds are recoverable
    return bool(res.clearance_violations)


def _deterministic_replan_from_clearance(
    prev_plan: EcoPlan,
    res: EcoExecutionResult,
    policy: ConstraintPolicy,
) -> Optional[EcoPlan]:
    """Compute a minimum-perturbation feasible plan from local clearance violation evidence."""
    spec = get_process_spec(policy)
    tightest_bound: Dict[str, float] = {}
    for cv in res.clearance_violations:
        sid = str(cv.get("subject_scoped_id") or "")
        safe_sz = float(cv.get("max_safe_size_mm", 0.0))
        if sid:
            tightest_bound[sid] = min(tightest_bound.get(sid, safe_sz), safe_sz)

    if not tightest_bound:
        return None

    new_ops: List[EcoOperation] = []
    adjusted_any = False

    for op in prev_plan.operations:
        op_copy = copy.deepcopy(op)
        bound = tightest_bound.get(op_copy.target_ref)
        if bound is None:
            new_ops.append(op_copy)
            continue

        if op_copy.action == "widen_track":
            # Choose largest safe width with 0.002mm numerical safety margin above min_trace_width_mm
            candidate_w = math.floor((bound - 0.002) * 1000.0) / 1000.0
            if candidate_w + 1e-4 < spec.min_trace_width_mm:
                # No feasible width satisfies both trace width and clearance simultaneously
                return None
            op_copy.params["width_mm"] = round(candidate_w, 3)
            op_copy.rationale = (
                f"Self-repaired width to {candidate_w:.3f}mm (<= max_safe {bound:.3f}mm "
                f"and >= JLCPCB limit {spec.min_trace_width_mm:.3f}mm)."
            )
            adjusted_any = True
        elif op_copy.action == "upgrade_via":
            candidate_d = math.floor((bound - 0.002) * 1000.0) / 1000.0
            min_req_d = max(
                spec.min_via_diameter_mm,
                float(op_copy.params.get("hole_mm", spec.min_via_hole_mm)) + 2.0 * spec.min_annular_ring_mm,
            )
            if candidate_d + 1e-4 < min_req_d:
                return None
            op_copy.params["diameter_mm"] = round(candidate_d, 3)
            op_copy.rationale = (
                f"Self-repaired via outer diameter to {candidate_d:.3f}mm (<= max_safe {bound:.3f}mm)."
            )
            adjusted_any = True

        new_ops.append(op_copy)

    if not adjusted_any:
        return None

    return EcoPlan(
        request_text=prev_plan.request_text,
        vendor=prev_plan.vendor,
        model=prev_plan.model,
        operations=new_ops,
        summary=f"Self-repaired ECO plan respecting local copper clearance bounds ({len(new_ops)} op(s)).",
    )


def run_eco_agent_loop(
    project_dir: Path,
    policy: ConstraintPolicy,
    request_text: str,
    vendor: str = "deterministic",
    model: Optional[str] = None,
    base_url: Optional[str] = None,
    api_key: Optional[str] = None,
    dry_run: bool = False,
    max_retries: int = 2,
    initial_plan: Optional[EcoPlan] = None,
    cli_validator: Optional[Callable[[Path], Dict[str, Any]]] = None,
) -> AgentLoopResult:
    """Closed-loop ECO Agent: plan -> audit/execute -> observe geometric/DFM evidence -> self-repair retry."""
    project_dir = Path(project_dir).resolve()
    attempts: List[AgentAttemptRecord] = []

    proj = load_eprj3_project(project_dir)
    current_plan = initial_plan or generate_eco_plan(
        proj,
        policy,
        request_text=request_text,
        vendor=vendor,
        model=model,
        base_url=base_url,
        api_key=api_key,
    )

    last_result: Optional[EcoExecutionResult] = None
    for attempt_idx in range(1, max_retries + 2):
        res = execute_eco_plan(
            project_dir,
            current_plan,
            policy,
            dry_run=dry_run,
            cli_validator=cli_validator,
        )
        last_result = res
        rec = AgentAttemptRecord(
            attempt=attempt_idx,
            status=res.status,
            operations_count=len(current_plan.operations),
            blocked_reasons=list(res.blocked_reasons),
            clearance_violations=list(res.clearance_violations),
            semantic_diff=list(res.semantic_diff),
        )
        attempts.append(rec)

        if res.status in {"APPLIED", "NO_CHANGE"}:
            return AgentLoopResult(
                final_result=res,
                attempts=attempts,
                self_repaired=(res.status == "APPLIED" and attempt_idx > 1),
            )

        if attempt_idx > max_retries or not _is_recoverable_failure(res):
            break

        # Re-plan using exact geometric evidence from the failed attempt
        if vendor == "deterministic" or initial_plan is not None:
            next_plan = _deterministic_replan_from_clearance(current_plan, res, policy)
            if next_plan is None:
                rec.replan_note = "No feasible geometric solution satisfies both DFM minimum and neighbor clearance."
                break
            rec.replan_note = "Computed tightened geometric parameters from clearance evidence for retry."
            current_plan = next_plan
        else:
            feedback_prompt = (
                f"{request_text}\n\n"
                f"[PREVIOUS ATTEMPT #{attempt_idx} ROLLED BACK DUE TO LOCAL CLEARANCE EVIDENCE]\n"
                f"Errors:\n{json.dumps(res.clearance_violations, ensure_ascii=False, indent=2)}\n"
                f"Adjust ONLY the violating track width or via diameter to stay <= max_safe_size_mm "
                f"while remaining >= JLCPCB process minimums. Do not touch locked nets or components."
            )
            rec.replan_note = "Sent structured clearance failure evidence back to LLM vendor for self-repair."
            current_plan = generate_eco_plan(
                load_eprj3_project(project_dir),
                policy,
                request_text=feedback_prompt,
                vendor=vendor,
                model=model,
                base_url=base_url,
                api_key=api_key,
            )

    assert last_result is not None
    return AgentLoopResult(
        final_result=last_result,
        attempts=attempts,
        self_repaired=False,
    )


def serialize_agent_loop_result(loop_res: AgentLoopResult) -> Dict[str, Any]:
    r = loop_res.final_result
    return {
        "final_status": r.status,
        "self_repaired": loop_res.self_repaired,
        "attempt_count": len(loop_res.attempts),
        "attempts": [dataclasses.asdict(a) for a in loop_res.attempts],
        "vendor": r.plan.vendor,
        "model": r.plan.model,
        "written_files": r.written_files,
        "blocked_reasons": r.blocked_reasons,
        "clearance_violations": r.clearance_violations,
        "connectivity_diff": r.connectivity_diff,
        "dfm_errors_before": sum(1 for v in r.dfm_before if v.severity == "ERROR"),
        "dfm_errors_after": sum(1 for v in r.dfm_after if v.severity == "ERROR"),
        "semantic_diff": r.semantic_diff,
        "pre_snapshot_sha256": r.pre_snapshot_sha256,
        "post_snapshot_sha256": r.post_snapshot_sha256,
        "cli_validation": r.cli_validation,
    }
