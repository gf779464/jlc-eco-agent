from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from jlc_eco_agent.agent_loop import run_eco_agent_loop
from jlc_eco_agent.connectivity import (
    build_connectivity_graph,
    compare_connectivity,
    query_component_details,
    query_net_details,
)
from jlc_eco_agent.eco_engine import execute_eco_plan, load_constraint_policy
from jlc_eco_agent.eprj3_parser import compute_project_sha256, load_eprj3_project
from jlc_eco_agent.models import ConstraintPolicy, EcoOperation, EcoPlan

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLES_DIR = REPO_ROOT / "examples"
RA6E2_DIR = REPO_ROOT / "tmp" / "benchmarks" / "RA6E2-eprj3"


class TestTop3ClearanceAndTop4AgentLoop(unittest.TestCase):
    def test_crowded_neighbor_clearance_triggers_round1_rollback_and_round2_self_repair(self) -> None:
        """
        Killer Demo Scenario:
        - `tr_spi_clk` starts at 2.8 mil (0.0711mm < 0.090mm limit) at y = -1000.
        - Adjacent foreign-net `tr_i2c_sda` (4.0 mil = 0.1016mm) sits 7.8 mil (0.1981mm) away at y = -1007.8.
        - Round 1 widens `tr_spi_clk` to 0.127mm -> clearance drops to 0.0838mm (< 0.090mm) -> ROLLED_BACK!
        - Round 2 reads `max_safe_size_mm=0.1146mm`, tightens width to 0.112mm ->
          width >= 0.090mm AND clearance 0.0913mm >= 0.090mm -> APPLIED (self_repaired=True)!
        """
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "crowded_case2"
            shutil.copytree(EXAMPLES_DIR / "case2_jlcpcb_dfm_repair", work)
            pcb_path = work / "pcb/PCB1.epcb2"
            extra_line = (
                '{"type":"LINE","ticket":34,"id":"tr_i2c_sda"}||'
                '{"partitionId":"","groupId":0,"netName":"I2C_SDA","layerId":1,'
                '"startX":1500,"startY":-1007.8,"endX":1900,"endY":-1007.8,"width":4.0,"locked":false}|\n'
            )
            pcb_path.write_text(pcb_path.read_text(encoding="utf-8") + extra_line, encoding="utf-8")

            policy = load_constraint_policy(work / "constraints.json")
            req = (work / "request.txt").read_text(encoding="utf-8").strip()

            loop_res = run_eco_agent_loop(work, policy, request_text=req, vendor="deterministic", max_retries=2)

            self.assertTrue(loop_res.self_repaired)
            self.assertEqual(len(loop_res.attempts), 2)
            # Round 1 must have failed specifically due to local clearance regression against I2C_SDA
            self.assertEqual(loop_res.attempts[0].status, "ROLLED_BACK")
            self.assertTrue(any("[CLEARANCE_REGRESSION]" in r for r in loop_res.attempts[0].blocked_reasons))
            self.assertEqual(loop_res.attempts[0].clearance_violations[0]["neighbor_net"], "I2C_SDA")
            # Round 2 must succeed cleanly with 0 DFM errors and 0 clearance violations
            self.assertEqual(loop_res.attempts[1].status, "APPLIED")
            self.assertEqual(loop_res.final_result.status, "APPLIED")
            self.assertEqual(sum(1 for v in loop_res.final_result.dfm_after if v.severity == "ERROR"), 0)
            self.assertEqual(loop_res.final_result.clearance_violations, [])
            self.assertTrue(loop_res.final_result.connectivity_diff["preserved"])

            after = load_eprj3_project(work)
            spi_after = next(t for t in after.extract_tracks() if t.record_id == "tr_spi_clk")
            self.assertGreaterEqual(spi_after.width_mm, 0.090)
            self.assertLessEqual(spi_after.width_mm, 0.1146)

    def test_hard_safety_blocks_are_never_retried(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "case3"
            shutil.copytree(EXAMPLES_DIR / "case3_conflict_rollback", work)
            policy = load_constraint_policy(work / "constraints.json")
            req = (work / "request.txt").read_text(encoding="utf-8").strip()
            sha_before = compute_project_sha256(work)

            loop_res = run_eco_agent_loop(work, policy, request_text=req, vendor="deterministic", max_retries=2)
            self.assertFalse(loop_res.self_repaired)
            self.assertEqual(len(loop_res.attempts), 1)
            self.assertEqual(loop_res.final_result.status, "REJECTED_SAFE")
            self.assertEqual(sha_before, compute_project_sha256(work))

    @unittest.skipUnless(
        (RA6E2_DIR / "RA6E2.eprj3").is_file(),
        "Official RA6E2 benchmark not cached.",
    )
    def test_ra6e2_real_pad_net_connectivity_and_clearance_regression_gate(self) -> None:
        proj = load_eprj3_project(RA6E2_DIR)
        graph = build_connectivity_graph(proj)
        self.assertGreaterEqual(len(graph.pad_bindings), 300)  # 175+ per PCB across PCB1 & PCB1_1

        c1_info = query_component_details(proj, "C1")
        self.assertTrue(c1_info["found"])
        c1_nets = {p["net_name"] for p in c1_info["pad_nets"]}
        self.assertTrue({"+5V", "GND"}.issubset(c1_nets))

        v5_info = query_net_details(proj, "+5V")
        self.assertTrue(v5_info["found"])
        self.assertGreater(v5_info["pad_count"], 0)

        # Verify extreme widening on a real RA6E2 trace triggers local clearance rollback & preserves SHA-256
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "ra6e2_clr"
            shutil.copytree(RA6E2_DIR, work)
            sha_before = compute_project_sha256(work)
            policy = ConstraintPolicy(pcb_layers=4, jlcpcb_tier="standard")
            extreme_plan = EcoPlan(
                request_text="Over-widen PCB1 e1002 into neighboring copper",
                vendor="test",
                model="test",
                operations=[
                    EcoOperation(
                        op_id="OP-OVER",
                        action="widen_track",
                        target_ref="pcb/PCB1.epcb2::e1002",
                        params={"width_mm": 2.5},
                    )
                ],
            )
            res = execute_eco_plan(work, extreme_plan, policy, dry_run=False)
            self.assertEqual(res.status, "ROLLED_BACK")
            self.assertTrue(any("[CLEARANCE_REGRESSION]" in r for r in res.blocked_reasons))
            self.assertGreater(len(res.clearance_violations), 0)
            self.assertEqual(sha_before, compute_project_sha256(work))

        # Connectivity diff against itself is strictly preserved
        self.assertTrue(compare_connectivity(graph, graph)["preserved"])


class TestMcpStdioServer(unittest.TestCase):
    def test_mcp_stdio_jsonrpc_full_tool_lifecycle(self) -> None:
        """Spawn real stdio MCP server subprocess and exercise initialize, tools/list, and tool calls."""
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "mcp_case2_out"
            requests = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "inspect_project",
                        "arguments": {"project_dir": str(EXAMPLES_DIR / "case1_ldo_bom_eco")},
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "query_component",
                        "arguments": {"project_dir": str(EXAMPLES_DIR / "case1_ldo_bom_eco"), "designator": "U2"},
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {
                        "name": "apply_eco_loop",
                        "arguments": {
                            "project_dir": str(EXAMPLES_DIR / "case2_jlcpcb_dfm_repair"),
                            "output_dir": str(out_dir),
                            "constraints_file": str(EXAMPLES_DIR / "case2_jlcpcb_dfm_repair/constraints.json"),
                            "request": (EXAMPLES_DIR / "case2_jlcpcb_dfm_repair/request.txt").read_text(encoding="utf-8").strip(),
                        },
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "tools/call",
                    "params": {
                        "name": "validate_candidate",
                        "arguments": {
                            "project_dir": str(out_dir),
                            "constraints_file": str(EXAMPLES_DIR / "case2_jlcpcb_dfm_repair/constraints.json"),
                        },
                    },
                },
            ]
            stdin_payload = "\n".join(json.dumps(r, ensure_ascii=False) for r in requests) + "\n"
            env = dict(os.environ)
            env["PYTHONPATH"] = str(REPO_ROOT / "src")
            proc = subprocess.run(
                [sys.executable, "-m", "jlc_eco_agent.mcp_server"],
                input=stdin_payload,
                capture_output=True,
                text=True,
                env=env,
                timeout=20,
                check=True,
            )
            responses = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
            by_id = {r["id"]: r for r in responses}

            self.assertEqual(by_id[1]["result"]["serverInfo"]["name"], "jlc-eco-agent-mcp")
            tool_names = [t["name"] for t in by_id[2]["result"]["tools"]]
            self.assertEqual(
                tool_names,
                [
                    "inspect_project",
                    "query_component",
                    "query_net",
                    "scan_dfm",
                    "simulate_eco",
                    "apply_eco_loop",
                    "validate_candidate",
                ],
            )

            insp = json.loads(by_id[3]["result"]["content"][0]["text"])
            self.assertEqual(insp["project"], "sensor_node")
            self.assertEqual(insp["component_count"], 4)

            comp_u2 = json.loads(by_id[4]["result"]["content"][0]["text"])
            self.assertTrue(comp_u2["found"])
            self.assertEqual(comp_u2["instances"][0]["lcsc_part"], "C6186")

            eco_res = json.loads(by_id[5]["result"]["content"][0]["text"])
            self.assertEqual(eco_res["final_status"], "APPLIED")
            self.assertEqual(eco_res["dfm_errors_after"], 0)

            val_res = json.loads(by_id[6]["result"]["content"][0]["text"])
            self.assertTrue(val_res["format_ok"])
            self.assertEqual(val_res["dfm_error_count"], 0)


if __name__ == "__main__":
    unittest.main()
