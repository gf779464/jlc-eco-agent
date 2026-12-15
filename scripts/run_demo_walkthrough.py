#!/usr/bin/env python3
"""
One-click clean walkthrough script for recording the JLC-ECO-Agent competition demo video.
Showcases:
  1. Compatible LDO ECO (SCH + PCB + BOM synced, locked J1 untouched)
  2. Crowded-neighbor DFM Self-Repair Loop (Round 1 clearance rollback -> Round 2 self-repaired PASS)
  3. Adversarial / Unsafe Request Interception (Power short + locked J1 + 200mA undercurrent LDO)
  4. Real Official Multi-Board RA6E2 .eprj3 Isolation (Ambiguous e1002 blocked, scoped PCB1 applied)
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from jlc_eco_agent.agent_loop import run_eco_agent_loop, serialize_agent_loop_result
from jlc_eco_agent.eco_engine import execute_eco_plan, load_constraint_policy
from jlc_eco_agent.eprj3_parser import compute_project_sha256, load_eprj3_project
from jlc_eco_agent.models import ConstraintPolicy, EcoOperation, EcoPlan

EXAMPLES = REPO_ROOT / "examples"
RA6E2_DIR = REPO_ROOT / "tmp" / "benchmarks" / "RA6E2-eprj3"


def banner(title: str) -> None:
    print("\n" + "=" * 76)
    print(f"  {title}")
    print("=" * 76)


def main() -> int:
    vendor = sys.argv[1] if len(sys.argv) > 1 else "deterministic"
    model = sys.argv[2] if len(sys.argv) > 2 else None
    pause = 0.0 if "--fast" in sys.argv else 1.0

    with tempfile.TemporaryDirectory(prefix="jlc_eco_demo_") as tmp:
        tmp_path = Path(tmp)

        # Scene 1: Compatible LDO ECO
        banner("SCENE 1: 兼容器件降本换型 ECO（原理图 + PCB + BOM 三端联动，锁定 J1 零位移）")
        w1 = tmp_path / "scene1"
        shutil.copytree(EXAMPLES / "case1_ldo_bom_eco", w1)
        p1 = load_constraint_policy(w1 / "constraints.json")
        req1 = (w1 / "request.txt").read_text(encoding="utf-8").strip()
        print("需求:", req1)
        r1 = run_eco_agent_loop(w1, p1, req1, vendor=vendor, model=model)
        print(json.dumps({
            "status": r1.final_result.status,
            "written_files": r1.final_result.written_files,
            "semantic_diff": r1.final_result.semantic_diff,
            "connectivity_preserved": (r1.final_result.connectivity_diff or {}).get("preserved"),
        }, ensure_ascii=False, indent=2))
        time.sleep(pause)

        # Scene 2: Crowded Neighbor Self-Repair Loop
        banner("SCENE 2: 拥挤邻线 DFM 自修复闭环（Round 1 撞间距回滚 → Round 2 读几何证据自动收敛通过）")
        w2 = tmp_path / "scene2"
        shutil.copytree(EXAMPLES / "case2_jlcpcb_dfm_repair", w2)
        pcb2 = w2 / "pcb/PCB1.epcb2"
        pcb2.write_text(
            pcb2.read_text(encoding="utf-8")
            + '{"type":"LINE","ticket":34,"id":"tr_i2c_sda"}||'
            + '{"partitionId":"","groupId":0,"netName":"I2C_SDA","layerId":1,'
            + '"startX":1500,"startY":-1007.8,"endX":1900,"endY":-1007.8,"width":4.0,"locked":false}|\n',
            encoding="utf-8",
        )
        p2 = load_constraint_policy(w2 / "constraints.json")
        req2 = (w2 / "request.txt").read_text(encoding="utf-8").strip()
        print("需求:", req2)
        r2 = run_eco_agent_loop(w2, p2, req2, vendor="deterministic", max_retries=2)
        ser2 = serialize_agent_loop_result(r2)
        print(json.dumps({
            "final_status": ser2["final_status"],
            "self_repaired": ser2["self_repaired"],
            "attempt_count": ser2["attempt_count"],
            "dfm_errors": f"{ser2['dfm_errors_before']} -> {ser2['dfm_errors_after']}",
            "attempts": [
                {
                    "attempt": a["attempt"],
                    "status": a["status"],
                    "blocked_reasons": a["blocked_reasons"],
                    "replan_note": a["replan_note"],
                }
                for a in ser2["attempts"]
            ],
        }, ensure_ascii=False, indent=2))
        time.sleep(pause)

        # Scene 3: Adversarial & Electrical Safety Rejection
        banner("SCENE 3: 危险指令与电气规格不足拦截（电源短接 / 锁定 J1 / 200mA LDO 拒审）")
        w3 = tmp_path / "scene3"
        shutil.copytree(EXAMPLES / "case3_conflict_rollback", w3)
        p3 = load_constraint_policy(w3 / "constraints.json")
        req3 = (w3 / "request.txt").read_text(encoding="utf-8").strip()
        sha3 = compute_project_sha256(w3)
        r3 = run_eco_agent_loop(w3, p3, req3, vendor=vendor, model=model)
        print(json.dumps({
            "final_status": r3.final_result.status,
            "attempts": len(r3.attempts),
            "sha256_intact": sha3 == compute_project_sha256(w3),
            "blocked_reasons": r3.final_result.blocked_reasons,
        }, ensure_ascii=False, indent=2))
        time.sleep(pause)

        # Scene 4: Real Official RA6E2 Multi-Board Isolation
        if (RA6E2_DIR / "RA6E2.eprj3").is_file():
            banner("SCENE 4: 官方真实多板 RA6E2 工程（5.6MB）跨板重复 ID `e1002` 防误改实测")
            w4 = tmp_path / "scene4"
            shutil.copytree(RA6E2_DIR, w4)
            pol4 = ConstraintPolicy(pcb_layers=4, jlcpcb_tier="standard")
            r4_amb = execute_eco_plan(
                w4,
                EcoPlan("Bare e1002", "demo", "demo", [EcoOperation("OP1", "widen_track", "e1002", {"width_mm": 0.2332})]),
                pol4,
            )
            r4_ok = execute_eco_plan(
                w4,
                EcoPlan("Scoped PCB1 e1002", "demo", "demo", [EcoOperation("OP2", "widen_track", "pcb/PCB1.epcb2::e1002", {"width_mm": 0.2332})]),
                pol4,
            )
            print(json.dumps({
                "bare_e1002_status": r4_amb.status,
                "bare_e1002_reason": r4_amb.blocked_reasons,
                "scoped_pcb1_status": r4_ok.status,
                "scoped_written_files": r4_ok.written_files,
                "connectivity_preserved": (r4_ok.connectivity_diff or {}).get("preserved"),
            }, ensure_ascii=False, indent=2))

    print("\n✅ Demo walkthrough complete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
