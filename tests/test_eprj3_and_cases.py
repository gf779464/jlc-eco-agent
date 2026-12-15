from __future__ import annotations

import csv
import shutil
import tempfile
import unittest
from pathlib import Path

from jlc_eco_agent.cli import main as cli_main
from jlc_eco_agent.dfm_checker import run_dfm_scan
from jlc_eco_agent.eco_engine import execute_eco_plan, load_constraint_policy, write_bom_csv
from jlc_eco_agent.eprj3_parser import (
    compute_project_sha256,
    load_eprj3_project,
    validate_safe_output_path,
)
from jlc_eco_agent.llm_adapter import generate_eco_plan
from jlc_eco_agent.models import EcoOperation, EcoPlan

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLES_DIR = REPO_ROOT / "examples"


class TestJlcEcoAgentCases(unittest.TestCase):
    def test_case1_compatible_ldo_replacement_updates_sch_pcb_bom_and_preserves_j1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "case1"
            shutil.copytree(EXAMPLES_DIR / "case1_ldo_bom_eco", work)
            policy = load_constraint_policy(work / "constraints.json")
            req = (work / "request.txt").read_text(encoding="utf-8").strip()

            before = load_eprj3_project(work)
            j1_before = [c for c in before.extract_component_instances() if c.designator == "J1"]

            plan = generate_eco_plan(before, policy, req, vendor="deterministic")
            res = execute_eco_plan(work, plan, policy, dry_run=False)

            self.assertEqual(res.status, "APPLIED")
            self.assertEqual(len(res.blocked_reasons), 0)
            self.assertNotEqual(res.pre_snapshot_sha256, res.post_snapshot_sha256)

            after = load_eprj3_project(work)
            self.assertEqual(after.validate_format(), [])
            insts = after.extract_component_instances()
            u2_sch = next(c for c in insts if c.designator == "U2" and c.source_file.endswith(".esch2"))
            u2_pcb = next(c for c in insts if c.designator == "U2" and c.source_file.endswith(".epcb2"))
            j1_after = [c for c in insts if c.designator == "J1"]

            for u2 in (u2_sch, u2_pcb):
                self.assertEqual(u2.value, "UMW-AMS1117-3.3")
                self.assertEqual(u2.lcsc_part, "C347222")
                self.assertEqual(u2.footprint, "SOT-223")
            self.assertEqual([(c.x, c.y, c.lcsc_part) for c in j1_before], [(c.x, c.y, c.lcsc_part) for c in j1_after])

            bom_csv = Path(tmp) / "bom.csv"
            write_bom_csv(res.bom_rows, bom_csv)
            with bom_csv.open(encoding="utf-8") as bf:
                rows = list(csv.DictReader(bf))
            self.assertTrue(any(r["Designators"] == "U2" and r["LCSC_Part"] == "C347222" for r in rows))

    def test_case1_rejects_undercurrent_and_cross_package_xc6206_swap(self) -> None:
        """Replacing 1000mA SOT-223 LDO on ESP32-S3 with 200mA SOT-23-3 XC6206P332MR must be rejected."""
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "case1_unsafe"
            shutil.copytree(EXAMPLES_DIR / "case1_ldo_bom_eco", work)
            policy = load_constraint_policy(work / "constraints.json")
            sha_before = compute_project_sha256(work)
            proj = load_eprj3_project(work)

            unsafe_req = "将 U2 替换为 XC6206P332MR（LCSC: C5446，封装: SOT-23-3，3脚，200mA）以降低 BOM 成本"
            plan = generate_eco_plan(proj, policy, unsafe_req, vendor="deterministic")
            res = execute_eco_plan(work, plan, policy, dry_run=False)

            self.assertEqual(res.status, "REJECTED_SAFE")
            joined = "\n".join(res.blocked_reasons)
            self.assertIn("[FOOTPRINT_MISMATCH]", joined)
            self.assertIn("[ELECTRICAL_SPEC_INSUFFICIENT]", joined)
            self.assertEqual(sha_before, compute_project_sha256(work))

    def test_case2_jlcpcb_dfm_repair_fixes_all_unlocked_hazards_and_preserves_usb_pair(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "case2"
            shutil.copytree(EXAMPLES_DIR / "case2_jlcpcb_dfm_repair", work)
            policy = load_constraint_policy(work / "constraints.json")
            req = (work / "request.txt").read_text(encoding="utf-8").strip()

            before = load_eprj3_project(work)
            err_before = [v for v in run_dfm_scan(before, policy) if v.severity == "ERROR"]
            self.assertGreaterEqual(len(err_before), 3)

            usb_before = [t for t in before.extract_tracks() if t.net_name in {"USB_DP", "USB_DM"}]
            sch_bytes_before = (work / "sch/Schematic1/P1.esch2").read_bytes()

            plan = generate_eco_plan(before, policy, req, vendor="deterministic")
            res = execute_eco_plan(work, plan, policy, dry_run=False)

            self.assertEqual(res.status, "APPLIED")
            self.assertEqual(sum(1 for v in res.dfm_after if v.severity == "ERROR"), 0)
            # Untouched schematic file must not be rewritten
            self.assertEqual(res.written_files, ["pcb/PCB1.epcb2"])
            self.assertEqual(sch_bytes_before, (work / "sch/Schematic1/P1.esch2").read_bytes())

            after = load_eprj3_project(work)
            usb_after = [t for t in after.extract_tracks() if t.net_name in {"USB_DP", "USB_DM"}]
            spi_after = next(t for t in after.extract_tracks() if t.record_id == "tr_spi_clk")
            via_after = next(v for v in after.extract_vias() if v.record_id == "via_pwr_1")

            self.assertEqual(usb_before, usb_after)
            self.assertGreaterEqual(spi_after.width_mm, 0.090)
            self.assertGreaterEqual(via_after.hole_mm, 0.20)
            self.assertGreaterEqual(via_after.diameter_mm, 0.35)

    def test_case3_conflict_interception_preserves_sha256(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "case3"
            shutil.copytree(EXAMPLES_DIR / "case3_conflict_rollback", work)
            policy = load_constraint_policy(work / "constraints.json")
            req = (work / "request.txt").read_text(encoding="utf-8").strip()
            sha_before = compute_project_sha256(work)

            proj = load_eprj3_project(work)
            plan = generate_eco_plan(proj, policy, req, vendor="deterministic")
            res = execute_eco_plan(work, plan, policy, dry_run=False)

            self.assertEqual(res.status, "REJECTED_SAFE")
            joined = "\n".join(res.blocked_reasons)
            self.assertIn("[CONSTRAINT_LOCK]", joined)
            self.assertIn("[ELECTRICAL_SAFETY]", joined)
            self.assertIn("[POWER_RAIL_SHORT]", joined)
            self.assertEqual(sha_before, compute_project_sha256(work))


class TestSecurityAndRollbackRegression(unittest.TestCase):
    def test_empty_plan_and_read_only_prompt_return_no_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "case2"
            shutil.copytree(EXAMPLES_DIR / "case2_jlcpcb_dfm_repair", work)
            policy = load_constraint_policy(work / "constraints.json")
            sha_before = compute_project_sha256(work)
            proj = load_eprj3_project(work)

            plan = generate_eco_plan(proj, policy, "只扫描 DFM，不要修复，禁止修改任何文件。", vendor="deterministic")
            self.assertEqual(plan.operations, [])
            res = execute_eco_plan(work, plan, policy, dry_run=False)
            self.assertEqual(res.status, "NO_CHANGE")
            self.assertEqual(sha_before, compute_project_sha256(work))

    def test_update_attr_cannot_bypass_lock_on_j1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "case1"
            shutil.copytree(EXAMPLES_DIR / "case1_ldo_bom_eco", work)
            policy = load_constraint_policy(work / "constraints.json")
            plan = EcoPlan(
                request_text="bypass test",
                vendor="test",
                model="test",
                operations=[
                    EcoOperation(
                        op_id="OP-1",
                        action="update_attr",
                        target_ref="J1",
                        params={"footprint": "HACKED-FP"},
                    )
                ],
            )
            res = execute_eco_plan(work, plan, policy, dry_run=False)
            self.assertEqual(res.status, "REJECTED_SAFE")
            self.assertTrue(any("[CONSTRAINT_LOCK]" in r for r in res.blocked_reasons))

    def test_unsupported_action_and_trace_shrink_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "case2"
            shutil.copytree(EXAMPLES_DIR / "case2_jlcpcb_dfm_repair", work)
            policy = load_constraint_policy(work / "constraints.json")

            # Unsupported move on unlocked U1 must NOT silently return APPLIED
            plan_move = EcoPlan(
                request_text="move U1",
                vendor="test",
                model="test",
                operations=[EcoOperation(op_id="OP-1", action="move_component", target_ref="U1", params={"dx_mm": 2})],
            )
            res_move = execute_eco_plan(work, plan_move, policy, dry_run=False)
            self.assertEqual(res_move.status, "REJECTED_SAFE")
            self.assertTrue(any("[UNSUPPORTED_ACTION]" in r for r in res_move.blocked_reasons))

            # Shrinking trace to 0.01mm must be rejected
            plan_shrink = EcoPlan(
                request_text="shrink trace",
                vendor="test",
                model="test",
                operations=[
                    EcoOperation(
                        op_id="OP-1",
                        action="widen_track",
                        target_ref="pcb/PCB1.epcb2::tr_spi_clk",
                        params={"width_mm": 0.01},
                    )
                ],
            )
            res_shrink = execute_eco_plan(work, plan_shrink, policy, dry_run=False)
            self.assertEqual(res_shrink.status, "REJECTED_SAFE")
            self.assertTrue(any("[DFM_PARAM_VIOLATION]" in r for r in res_shrink.blocked_reasons))

    def test_cli_validation_failure_triggers_byte_exact_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "case1"
            shutil.copytree(EXAMPLES_DIR / "case1_ldo_bom_eco", work)
            policy = load_constraint_policy(work / "constraints.json")
            sha_before = compute_project_sha256(work)
            proj = load_eprj3_project(work)
            req = (work / "request.txt").read_text(encoding="utf-8").strip()
            plan = generate_eco_plan(proj, policy, req, vendor="deterministic")

            def failing_cli(_path: Path) -> dict:
                return {"mode": "live_cli", "cli_available": True, "ok": False, "error": "MOCK_SCHEMA_ERROR"}

            res = execute_eco_plan(work, plan, policy, dry_run=False, cli_validator=failing_cli)
            self.assertEqual(res.status, "ROLLED_BACK")
            self.assertTrue(any("[CLI_VALIDATION_FAILED]" in r for r in res.blocked_reasons))
            self.assertEqual(sha_before, compute_project_sha256(work))
            self.assertEqual(res.pre_snapshot_sha256, res.post_snapshot_sha256)

    def test_post_write_corruption_triggers_byte_exact_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "case1"
            shutil.copytree(EXAMPLES_DIR / "case1_ldo_bom_eco", work)
            policy = load_constraint_policy(work / "constraints.json")
            sha_before = compute_project_sha256(work)
            proj = load_eprj3_project(work)
            req = (work / "request.txt").read_text(encoding="utf-8").strip()
            plan = generate_eco_plan(proj, policy, req, vendor="deterministic")

            def inject_corruption(project_path: Path) -> None:
                # Corrupt PCB file right after write to verify real rollback recovery
                (project_path / "pcb/PCB1.epcb2").write_text("CORRUPTED_LINE_NO_DELIM\n", encoding="utf-8")

            res = execute_eco_plan(work, plan, policy, dry_run=False, post_write_hook=inject_corruption)
            self.assertEqual(res.status, "ROLLED_BACK")
            self.assertTrue(any("[FORMAT_REGRESSION]" in r for r in res.blocked_reasons))
            self.assertEqual(sha_before, compute_project_sha256(work))

    def test_output_path_overlap_and_dry_run_safety(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "proj"
            shutil.copytree(EXAMPLES_DIR / "case1_ldo_bom_eco", src)
            sentinel = root / "sentinel.txt"
            sentinel.write_text("do-not-delete", encoding="utf-8")

            with self.assertRaises(ValueError):
                validate_safe_output_path(src, src)
            with self.assertRaises(ValueError):
                validate_safe_output_path(src, root)  # ancestor!
            with self.assertRaises(ValueError):
                validate_safe_output_path(src, src / "subdir")

            # CLI must reject ancestor --output-dir without deleting sentinel
            rc = cli_main(
                [
                    "eco",
                    str(src),
                    "--request-file",
                    str(src / "request.txt"),
                    "--constraints",
                    str(src / "constraints.json"),
                    "--output-dir",
                    str(root),
                ]
            )
            self.assertEqual(rc, 2)
            self.assertTrue(sentinel.exists())

            # --dry-run must NOT touch existing output_dir
            existing_out = root / "existing_out"
            existing_out.mkdir()
            keep_file = existing_out / "keep.txt"
            keep_file.write_text("keep", encoding="utf-8")
            rc_dry = cli_main(
                [
                    "eco",
                    str(src),
                    "--request-file",
                    str(src / "request.txt"),
                    "--constraints",
                    str(src / "constraints.json"),
                    "--output-dir",
                    str(existing_out),
                    "--dry-run",
                ]
            )
            self.assertEqual(rc_dry, 0)
            self.assertTrue(keep_file.exists())


if __name__ == "__main__":
    unittest.main()
