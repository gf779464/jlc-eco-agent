from __future__ import annotations

import hashlib
import shutil
import tempfile
import unittest
from pathlib import Path

from jlc_eco_agent.eco_engine import execute_eco_plan
from jlc_eco_agent.eprj3_parser import load_eprj3_project
from jlc_eco_agent.models import ConstraintPolicy, EcoOperation, EcoPlan

REPO_ROOT = Path(__file__).resolve().parents[1]
RA6E2_DIR = REPO_ROOT / "tmp" / "benchmarks" / "RA6E2-eprj3"


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@unittest.skipUnless(
    (RA6E2_DIR / "RA6E2.eprj3").is_file(),
    "Official RA6E2 benchmark not cached. Run: python3 scripts/fetch_ra6e2_benchmark.py",
)
class TestOfficialRa6e2Regression(unittest.TestCase):
    """Permanent regression suite against EasyEDA's real multi-board RA6E2 .eprj3 project."""

    def test_multi_dochead_scoping_and_lossless_roundtrip_bytes(self) -> None:
        proj = load_eprj3_project(RA6E2_DIR)
        self.assertEqual(proj.validate_format(), [])

        # 1. SCH_PAGE and .ecfg must be recognized cleanly (not UNKNOWN / empty {})
        sch = proj.sch_files["sch/Schematic1/P1.esch2"]
        self.assertEqual(sch.doc_kind, "SCH_PAGE")
        doc_types = {d.doc_type for d in sch.documents}
        self.assertTrue({"SYMBOL", "DEVICE", "FOOTPRINT", "BLOB", "SCH_PAGE"}.issubset(doc_types))

        ecfg = proj.ecfg_files["sch/Schematic1/Schematic1.ecfg"]
        self.assertEqual(ecfg.doc_kind, "SCH")
        self.assertGreaterEqual(len(ecfg.documents), 1)

        # 2. Zero-edit round-trip must be 100% byte-for-byte identical on ALL files (incl. 2.23MB PCB1)
        for rel, stream in list(proj.sch_files.items()) + list(proj.pcb_files.items()) + list(proj.ecfg_files.items()):
            orig_bytes = (RA6E2_DIR / rel).read_bytes()
            rt_bytes = stream.serialize().encode("utf-8")
            self.assertEqual(
                len(rt_bytes),
                len(orig_bytes),
                f"Byte length mismatch on lossless round-trip for {rel}",
            )
            self.assertEqual(rt_bytes, orig_bytes, f"Byte content mismatch on lossless round-trip for {rel}")

    def test_real_r1_child_attr_writeback_produces_semantic_diff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "ra6e2"
            shutil.copytree(RA6E2_DIR, work)
            pcb1_sha = _file_sha256(work / "pcb/PCB1.epcb2")
            pcb1_1_sha = _file_sha256(work / "pcb/PCB1_1.epcb2")

            policy = ConstraintPolicy(pcb_layers=4, jlcpcb_tier="standard")
            plan = EcoPlan(
                request_text="Update R1 value and supplier part on Schematic1",
                vendor="test",
                model="test",
                operations=[
                    EcoOperation(
                        op_id="OP-R1",
                        action="update_attr",
                        target_ref="sch/Schematic1/P1.esch2::R1",
                        params={"value": "5.1k 1%", "lcsc_part": "C25905"},
                    )
                ],
            )
            res = execute_eco_plan(work, plan, policy, dry_run=False)

            self.assertEqual(res.status, "APPLIED")
            self.assertEqual(len(res.semantic_diff), 1)
            self.assertEqual(res.written_files, ["sch/Schematic1/P1.esch2"])
            # Untouched PCBs remain byte-for-byte identical
            self.assertEqual(pcb1_sha, _file_sha256(work / "pcb/PCB1.epcb2"))
            self.assertEqual(pcb1_1_sha, _file_sha256(work / "pcb/PCB1_1.epcb2"))

            reloaded = load_eprj3_project(work)
            r1_sch = next(
                c
                for c in reloaded.extract_component_instances()
                if c.designator == "R1" and c.source_file == "sch/Schematic1/P1.esch2"
            )
            self.assertEqual(r1_sch.value, "5.1k 1%")
            self.assertEqual(r1_sch.lcsc_part, "C25905")

    def test_duplicate_e1002_blocks_ambiguous_and_isolates_scoped_pcb1_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "ra6e2"
            shutil.copytree(RA6E2_DIR, work)
            policy = ConstraintPolicy(pcb_layers=4, jlcpcb_tier="standard")

            pcb1_sha_before = _file_sha256(work / "pcb/PCB1.epcb2")
            pcb1_1_sha_before = _file_sha256(work / "pcb/PCB1_1.epcb2")

            # 1. Bare `e1002` exists in BOTH PCB1.epcb2 and PCB1_1.epcb2 -> MUST be rejected as AMBIGUOUS
            ambiguous_plan = EcoPlan(
                request_text="Widen e1002 without board scope",
                vendor="test",
                model="test",
                operations=[
                    EcoOperation(
                        op_id="OP-AMB",
                        action="widen_track",
                        target_ref="e1002",
                        params={"width_mm": 0.2332},
                    )
                ],
            )
            res_amb = execute_eco_plan(work, ambiguous_plan, policy, dry_run=False)
            self.assertEqual(res_amb.status, "REJECTED_SAFE")
            self.assertTrue(any("[AMBIGUOUS_TARGET]" in r for r in res_amb.blocked_reasons))
            self.assertEqual(pcb1_sha_before, _file_sha256(work / "pcb/PCB1.epcb2"))
            self.assertEqual(pcb1_1_sha_before, _file_sha256(work / "pcb/PCB1_1.epcb2"))

            # 2. Scoped `pcb/PCB1.epcb2::e1002` widens ONLY PCB1.epcb2, leaving PCB1_1.epcb2 untouched
            scoped_plan = EcoPlan(
                request_text="Widen PCB1 e1002 to 0.2332mm",
                vendor="test",
                model="test",
                operations=[
                    EcoOperation(
                        op_id="OP-PCB1",
                        action="widen_track",
                        target_ref="pcb/PCB1.epcb2::e1002",
                        params={"width_mm": 0.2332},
                    )
                ],
            )
            res_scoped = execute_eco_plan(work, scoped_plan, policy, dry_run=False)
            self.assertEqual(res_scoped.status, "APPLIED")
            self.assertEqual(res_scoped.written_files, ["pcb/PCB1.epcb2"])
            self.assertNotEqual(pcb1_sha_before, _file_sha256(work / "pcb/PCB1.epcb2"))
            self.assertEqual(pcb1_1_sha_before, _file_sha256(work / "pcb/PCB1_1.epcb2"))

            reloaded = load_eprj3_project(work)
            tr_pcb1 = next(t for t in reloaded.extract_tracks() if t.scoped_id == "pcb/PCB1.epcb2::e1002")
            tr_pcb1_1 = next(t for t in reloaded.extract_tracks() if t.scoped_id == "pcb/PCB1_1.epcb2::e1002")
            self.assertAlmostEqual(tr_pcb1.width_mm, 0.2332, places=3)
            self.assertAlmostEqual(tr_pcb1_1.width_mm, 0.2540, places=3)

            # 3. Attempting to narrow PCB1_1's e1002 (0.2540 -> 0.2332) MUST be blocked
            shrink_plan = EcoPlan(
                request_text="Shrink PCB1_1 e1002",
                vendor="test",
                model="test",
                operations=[
                    EcoOperation(
                        op_id="OP-SHRINK",
                        action="widen_track",
                        target_ref="pcb/PCB1_1.epcb2::e1002",
                        params={"width_mm": 0.2332},
                    )
                ],
            )
            res_shrink = execute_eco_plan(work, shrink_plan, policy, dry_run=False)
            self.assertEqual(res_shrink.status, "REJECTED_SAFE")
            self.assertTrue(any("[TRACE_SHRINK_BLOCKED]" in r for r in res_shrink.blocked_reasons))


if __name__ == "__main__":
    unittest.main()
