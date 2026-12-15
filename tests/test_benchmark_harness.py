from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from jlc_eco_agent.benchmark import run_benchmark_suite

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLES_DIR = REPO_ROOT / "examples"


class TestBenchmarkHarness(unittest.TestCase):
    def test_deterministic_benchmark_archives_all_4_flagship_cases_and_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runs_dir = Path(tmp) / "runs"
            summary = run_benchmark_suite(
                repo_root=REPO_ROOT,
                examples_dir=EXAMPLES_DIR,
                runs_dir=runs_dir,
                vendor="deterministic",
            )
            self.assertTrue(summary["all_passed"])
            self.assertEqual(summary["passed_cases"], 4)
            self.assertEqual(summary["total_cases"], 4)
            self.assertFalse(summary["is_direct_llm_vendor"])

            # Verify crowded self-repair flagship case actually self-repaired on attempt 2
            c2 = next(c for c in summary["cases"] if c["case_id"] == "case-02-dfm-crowded-self-repair")
            self.assertTrue(c2["passed"])
            self.assertTrue(c2["self_repaired"])
            self.assertEqual(c2["attempt_count"], 2)

            summary_md = runs_dir / "BENCHMARK_SUMMARY.md"
            self.assertTrue(summary_md.is_file())
            md_text = summary_md.read_text(encoding="utf-8")
            self.assertIn("BENCHMARK" if False else "多厂商实测验收汇总", md_text)
            self.assertIn("离线基线/网关", md_text)

            # Verify every case wrote all 6 required audit files
            run_sub = runs_dir / summary["git_commit"] / "deterministic" / "rule-baseline-v0.2"
            for cid in (
                "case-01-ldo-compatible-eco",
                "case-02-dfm-crowded-self-repair",
                "case-03-conflict-safety-reject",
                "case-04-unsafe-ldo-reject",
            ):
                for fname in ("input_manifest.json", "plan.json", "attempts.json", "semantic_diff.json", "report.md", "result.json", "bom.csv"):
                    self.assertTrue((run_sub / cid / fname).is_file(), f"Missing {cid}/{fname}")
                rec = json.loads((run_sub / cid / "result.json").read_text(encoding="utf-8"))
                self.assertTrue(rec["passed"])


if __name__ == "__main__":
    unittest.main()
