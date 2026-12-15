---
name: jlc-eco-agent
description: >-
  Constraint-preserving, closed-loop Engineering Change Order (ECO) & JLCPCB DFM
  auto-repair agent for EasyEDA Pro (.eprj3 / .esch2 / .epcb2) projects.
  Supports direct .eprj3 record-stream parsing/patching, locked designator/net
  safety guards, power-rail short interception, automatic SHA-256 rollback, and
  live lceda-pro/easyeda-pro CLI validation.
---

# JLC-ECO-Agent Skill

Use this skill when revising an existing EasyEDA Pro (`.eprj3`) hardware project,
diagnosing/fixing JLCPCB DFM violations, auditing BOM/LCSC part replacements, or
enforcing locked mechanical/electrical design constraints during AI-driven ECO.

## Workflow

1. Detect installed desktop CLI (optional live validation):
   ```bash
   PYTHONPATH=src python3 -m jlc_eco_agent.cli detect-cli
   ```
2. Inspect `.eprj3` schematic & PCB topology:
   ```bash
   PYTHONPATH=src python3 -m jlc_eco_agent.cli inspect <project_dir>
   ```
3. Run JLCPCB 2L/4L DFM scan:
   ```bash
   PYTHONPATH=src python3 -m jlc_eco_agent.cli dfm <project_dir> --constraints <constraints.json>
   ```
4. Execute safe closed-loop ECO into a non-destructive output directory:
   ```bash
   PYTHONPATH=src python3 -m jlc_eco_agent.cli eco <project_dir> \
     --constraints <constraints.json> \
     --request "<natural language ECO request>" \
     --output-dir tmp/eco_out \
     --report tmp/eco_report.md \
     --bom-csv tmp/bom.csv
   ```
5. Verify all 3 benchmark cases (normal ECO, DFM auto-repair, conflict interception & rollback):
   ```bash
   PYTHONPATH=src python3 -m jlc_eco_agent.cli verify-all --examples-dir examples
   ```
