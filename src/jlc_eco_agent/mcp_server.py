from __future__ import annotations

import dataclasses
import json
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List

from . import __version__
from .agent_loop import run_eco_agent_loop, serialize_agent_loop_result
from .cli_bridge import detect_easyeda_cli, validate_stream_with_cli
from .connectivity import build_connectivity_graph, query_component_details, query_net_details
from .dfm_checker import run_dfm_scan
from .eco_engine import load_constraint_policy
from .eprj3_parser import load_eprj3_project, validate_safe_output_path

PROTOCOL_VERSION = "2024-11-05"


MCP_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "inspect_project",
        "description": "Inspect an EasyEDA Pro .eprj3 project structure, DOCHEAD blocks, components, tracks, vias, and nets.",
        "inputSchema": {
            "type": "object",
            "properties": {"project_dir": {"type": "string", "description": "Path to .eprj3 folder"}},
            "required": ["project_dir"],
        },
    },
    {
        "name": "query_component",
        "description": "Query cross-document SCH/PCB component instances, attributes, lock status, and PAD_NET pin bindings.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_dir": {"type": "string"},
                "designator": {"type": "string", "description": "Component reference designator, e.g. U2 or R1"},
            },
            "required": ["project_dir", "designator"],
        },
    },
    {
        "name": "query_net",
        "description": "Query all connected pads, copper tracks, and vias belonging to a named PCB net.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_dir": {"type": "string"},
                "net_name": {"type": "string", "description": "Net name, e.g. VCC_3V3, GND, SPI_CLK"},
            },
            "required": ["project_dir", "net_name"],
        },
    },
    {
        "name": "scan_dfm",
        "description": "Scan a .eprj3 project against configured JLCPCB 2L/4L process rules and return scoped violations.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_dir": {"type": "string"},
                "constraints_file": {"type": "string"},
            },
            "required": ["project_dir"],
        },
    },
    {
        "name": "simulate_eco",
        "description": "Dry-run simulate a natural-language ECO request without modifying disk files, returning safety audit, clearance check, and semantic diff.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_dir": {"type": "string"},
                "request": {"type": "string"},
                "constraints_file": {"type": "string"},
                "vendor": {"type": "string", "default": "deterministic"},
                "model": {"type": "string"},
            },
            "required": ["project_dir", "request"],
        },
    },
    {
        "name": "apply_eco_loop",
        "description": "Execute closed-loop self-repair ECO into an isolated candidate output_dir with automatic clearance re-planning and SHA-256 rollback.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_dir": {"type": "string"},
                "output_dir": {"type": "string"},
                "request": {"type": "string"},
                "constraints_file": {"type": "string"},
                "vendor": {"type": "string", "default": "deterministic"},
                "model": {"type": "string"},
                "max_retries": {"type": "integer", "default": 2},
            },
            "required": ["project_dir", "output_dir", "request"],
        },
    },
    {
        "name": "validate_candidate",
        "description": "Independently validate a candidate .eprj3 project (DOCHEAD format, DFM rules, connectivity summary, and optional lceda-pro CLI).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_dir": {"type": "string"},
                "constraints_file": {"type": "string"},
            },
            "required": ["project_dir"],
        },
    },
]


def dispatch_tool_call(name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    """Execute one MCP tool call synchronously and return a JSON-serializable dict."""
    if name == "inspect_project":
        proj = load_eprj3_project(Path(arguments["project_dir"]))
        graph = build_connectivity_graph(proj)
        return {
            "project": proj.manifest.get("name"),
            "sch_files": {k: {"doc_kind": v.doc_kind, "docs": len(v.documents)} for k, v in proj.sch_files.items()},
            "pcb_files": {k: {"doc_kind": v.doc_kind, "docs": len(v.documents)} for k, v in proj.pcb_files.items()},
            "ecfg_files": {k: {"doc_kind": v.doc_kind, "docs": len(v.documents)} for k, v in proj.ecfg_files.items()},
            "component_count": len(proj.extract_components()),
            "track_count": len(proj.extract_tracks()),
            "via_count": len(proj.extract_vias()),
            "pad_net_count": len(graph.pad_bindings),
            "nets": proj.extract_nets(),
            "format_errors": proj.validate_format(),
        }

    if name == "query_component":
        proj = load_eprj3_project(Path(arguments["project_dir"]))
        return query_component_details(proj, str(arguments["designator"]))

    if name == "query_net":
        proj = load_eprj3_project(Path(arguments["project_dir"]))
        return query_net_details(proj, str(arguments["net_name"]))

    if name == "scan_dfm":
        proj = load_eprj3_project(Path(arguments["project_dir"]))
        policy = load_constraint_policy(Path(arguments["constraints_file"]) if arguments.get("constraints_file") else None)
        viols = run_dfm_scan(proj, policy)
        return {
            "project": proj.manifest.get("name"),
            "error_count": sum(1 for v in viols if v.severity == "ERROR"),
            "warning_count": sum(1 for v in viols if v.severity == "WARNING"),
            "violations": [dataclasses.asdict(v) for v in viols],
        }

    if name == "simulate_eco":
        proj_dir = Path(arguments["project_dir"]).resolve()
        policy = load_constraint_policy(Path(arguments["constraints_file"]) if arguments.get("constraints_file") else None)
        loop_res = run_eco_agent_loop(
            proj_dir,
            policy,
            request_text=str(arguments["request"]),
            vendor=str(arguments.get("vendor") or "deterministic"),
            model=arguments.get("model"),
            dry_run=True,
            max_retries=2,
        )
        return serialize_agent_loop_result(loop_res)

    if name == "apply_eco_loop":
        src_dir = Path(arguments["project_dir"]).resolve()
        out_dir = Path(arguments["output_dir"]).resolve()
        validate_safe_output_path(src_dir, out_dir)
        if out_dir.exists():
            shutil.rmtree(out_dir)
        shutil.copytree(src_dir, out_dir)
        policy = load_constraint_policy(Path(arguments["constraints_file"]) if arguments.get("constraints_file") else None)
        loop_res = run_eco_agent_loop(
            out_dir,
            policy,
            request_text=str(arguments["request"]),
            vendor=str(arguments.get("vendor") or "deterministic"),
            model=arguments.get("model"),
            dry_run=False,
            max_retries=int(arguments.get("max_retries", 2)),
        )
        return serialize_agent_loop_result(loop_res)

    if name == "validate_candidate":
        proj = load_eprj3_project(Path(arguments["project_dir"]))
        policy = load_constraint_policy(Path(arguments["constraints_file"]) if arguments.get("constraints_file") else None)
        fmt_errors = proj.validate_format()
        viols = run_dfm_scan(proj, policy)
        graph = build_connectivity_graph(proj)
        cli_info = detect_easyeda_cli()
        cli_checks = [
            {"file": rel, **validate_stream_with_cli(s.path, cli_info)}
            for rel, s in list(proj.pcb_files.items()) + list(proj.sch_files.items())
        ]
        return {
            "project": proj.manifest.get("name"),
            "format_ok": len(fmt_errors) == 0,
            "format_errors": fmt_errors,
            "dfm_error_count": sum(1 for v in viols if v.severity == "ERROR"),
            "dfm_warning_count": sum(1 for v in viols if v.severity == "WARNING"),
            "pad_net_bindings": len(graph.pad_bindings),
            "cli_detected": dataclasses.asdict(cli_info),
            "cli_checks": cli_checks,
        }

    raise ValueError(f"Unknown MCP tool: {name}")


def handle_jsonrpc_message(msg: Dict[str, Any]) -> Dict[str, Any] | None:
    """Process one JSON-RPC 2.0 MCP request and return the response dict (or None for notifications)."""
    req_id = msg.get("id")
    method = str(msg.get("method") or "")
    params = msg.get("params") or {}

    if method == "notifications/initialized":
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "jlc-eco-agent-mcp", "version": __version__},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOLS}}

    if method == "tools/call":
        tool_name = str(params.get("name") or "")
        tool_args = dict(params.get("arguments") or {})
        try:
            data = dispatch_tool_call(tool_name, tool_args)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps({"error": str(exc)}, ensure_ascii=False)}],
                    "isError": True,
                },
            }

    if req_id is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve_stdio() -> int:
    """Run MCP JSON-RPC 2.0 server over newline-delimited stdin/stdout."""
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            err_resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            sys.stdout.write(json.dumps(err_resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue

        resp = handle_jsonrpc_message(msg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(serve_stdio())
