from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from jlc_eco_agent.dfm_checker import run_dfm_scan
from jlc_eco_agent.eco_engine import execute_eco_plan, load_constraint_policy
from jlc_eco_agent.eprj3_parser import compute_project_sha256, load_eprj3_project
from jlc_eco_agent.llm_adapter import generate_eco_plan

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLES_DIR = REPO_ROOT / "examples"


class TestJlcEcoAgentCases(unittest.TestCase):
    def test_case1_ldo_bom_eco_preserves_locked_j1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "case1"
            shutil.copytree(EXAMPLES_DIR / "case1_ldo_bom_eco", work)
            policy = load_constraint_policy(work / "constraints.json")
            req = (work / "request.txt").read_text(encoding="utf-8").strip()

            before = load_eprj3_project(work)
            j1_before = next(c for c in before.extract_components() if c.designator == "J1")

            plan = generate_eco_plan(before, policy, req, vendor="deterministic")
            res = execute_eco_plan(work, plan, policy, dry_run=False)

            self.assertEqual(res.status, "APPLIED")
            self.assertEqual(len(res.blocked_reasons), 0)
            self.assertNotEqual(res.pre_snapshot_sha256, res.post_snapshot_sha256)

            after = load_eprj3_project(work)
            self.assertEqual(after.validate_format(), [])
            u2_after = next(c for c in after.extract_components() if c.designator == "U2")
            j1_after = next(c for c in after.extract_components() if c.designator == "J1")

            self.assertEqual(u2_after.value, "XC6206P332MR")
            self.assertEqual(u2_after.lcsc_part, "C5446")
            self.assertEqual(u2_after.footprint, "SOT-23-3")
            self.assertEqual((j1_before.x, j1_before.y), (j1_after.x, j1_after.y))

    def test_case2_jlcpcb_dfm_repair_fixes_all_unlocked_hazards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "case2"
            shutil.copytree(EXAMPLES_DIR / "case2_jlcpcb_dfm_repair", work)
            policy = load_constraint_policy(work / "constraints.json")
            req = (work / "request.txt").read_text(encoding="utf-8").strip()

            before = load_eprj3_project(work)
            err_before = [v for v in run_dfm_scan(before, policy) if v.severity == "ERROR"]
            self.assertEqual(len(err_before), 3)

            usb_dp_before = next(t for t in before.extract_tracks() if t.record_id == "tr_usb_dp")

            plan = generate_eco_plan(before, policy, req, vendor="deterministic")
            res = execute_eco_plan(work, plan, policy, dry_run=False)

            self.assertEqual(res.status, "APPLIED")
            self.assertEqual(sum(1 for v in res.dfm_after if v.severity == "ERROR"), 0)

            after = load_eprj3_project(work)
            usb_dp_after = next(t for t in after.extract_tracks() if t.record_id == "tr_usb_dp")
            spi_after = next(t for t in after.extract_tracks() if t.record_id == "tr_spi_clk")
            via_after = next(v for v in after.extract_vias() if v.record_id == "via_pwr_1")

            self.assertEqual(usb_dp_before.width_mm, usb_dp_after.width_mm)
            self.assertGreaterEqual(spi_after.width_mm, 0.090)
            self.assertGreaterEqual(via_after.hole_mm, 0.20)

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
            self.assertGreaterEqual(len(res.blocked_reasons), 3)
            self.assertTrue(any("CONSTRAINT_LOCK" in b for b in res.blocked_reasons))
            self.assertTrue(any("ELECTRICAL_SAFETY" in b for b in res.blocked_reasons))
            self.assertTrue(any("POWER_RAIL_SHORT" in b for b in res.blocked_reasons))
            self.assertEqual(sha_before, compute_project_sha256(work))


if __name__ == "__main__":
    unittest.main()
