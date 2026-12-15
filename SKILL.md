---
name: jlc-eco-agent
description: >-
  Verifiable, constraint-preserving closed-loop Engineering Change Order (ECO)
  agent for EasyEDA Pro (.eprj3 / .esch2 / .epcb2 / .ecfg) projects.
  Provides multi-DOCHEAD lossless read/write, PAD_NET connectivity invariant checks,
  PCB local copper clearance regression detection, automatic clearance self-repair
  retries, SHA-256 rollback, and a 7-tool stdio MCP server.
---

# JLC-ECO-Agent Skill & MCP Integration

## 1. Register as a Standard stdio MCP Server (7 Tools)

```json
{
  "mcpServers": {
    "jlc-eco-agent": {
      "command": "python3",
      "args": ["-m", "jlc_eco_agent.mcp_server"],
      "env": {
        "PYTHONPATH": "<path-to-jlc-eco-agent>/src"
      }
    }
  }
}
```

Exposed MCP tools:
1. `inspect_project` — inspect `.eprj3` DOCHEAD structure, components, tracks, vias, and `PAD_NET` counts
2. `query_component` — cross-document SCH/PCB component profile and pin/pad net bindings
3. `query_net` — query all pads, copper tracks, and vias on a named net
4. `scan_dfm` — scan JLCPCB 2L/4L process boundaries with scoped object IDs (`rel_path::record_id`)
5. `simulate_eco` — non-destructive dry-run with safety gate, clearance check, and semantic diff
6. `apply_eco_loop` — closed-loop self-repair ECO into an isolated candidate `output_dir`
7. `validate_candidate` — independent DOCHEAD, DFM, connectivity, and optional `lceda-pro` CLI verification

## 2. Direct CLI Commands

```bash
PYTHONPATH=src python3 -m jlc_eco_agent.cli inspect <project_dir>
PYTHONPATH=src python3 -m jlc_eco_agent.cli query-component <project_dir> <designator>
PYTHONPATH=src python3 -m jlc_eco_agent.cli query-net <project_dir> <net_name>
PYTHONPATH=src python3 -m jlc_eco_agent.cli dfm <project_dir> --constraints <constraints.json>
PYTHONPATH=src python3 -m jlc_eco_agent.cli eco <project_dir> \
  --constraints <constraints.json> \
  --request "<ECO request>" \
  --output-dir tmp/eco_out \
  --max-retries 2 \
  --report tmp/eco_report.md \
  --bom-csv tmp/bom.csv
```
