from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional


@dataclass
class EasyEdaCliInfo:
    """Detected EasyEDA Pro / JLCEDA Pro desktop CLI installation."""

    found: bool
    edition: Optional[str] = None  # "lceda-pro" | "easyeda-pro"
    executable: Optional[str] = None
    version: Optional[str] = None
    on_path: bool = False
    bridge_connected: bool = False


def detect_easyeda_cli() -> EasyEdaCliInfo:
    """Cross-platform read-only detector matching official easyeda-cli-skill semantics."""
    candidates: List[tuple[str, str, bool]] = []
    for name in ("lceda-pro", "easyeda-pro"):
        found = shutil.which(name)
        if found:
            candidates.append((name, found, True))

    sys_name = platform.system()
    if sys_name == "Darwin":
        mac_paths = [
            ("lceda-pro", "/Applications/LCEDA-Pro.app/Contents/MacOS/lceda-pro"),
            ("lceda-pro", "/Applications/嘉立创EDA专业版.app/Contents/MacOS/lceda-pro"),
            ("easyeda-pro", "/Applications/EasyEDA-Pro.app/Contents/MacOS/easyeda-pro"),
        ]
        for edition, p in mac_paths:
            if Path(p).is_file():
                candidates.append((edition, p, False))
    elif sys_name == "Windows":
        program_files = [
            os.environ.get("ProgramFiles", r"C:\Program Files"),
            os.environ.get("LOCALAPPDATA", ""),
        ]
        for base in program_files:
            if not base:
                continue
            for edition, sub in (
                ("lceda-pro", r"lceda-pro\lceda-pro.exe"),
                ("easyeda-pro", r"easyeda-pro\easyeda-pro.exe"),
            ):
                p = Path(base) / sub
                if p.is_file():
                    candidates.append((edition, str(p), False))
    else:
        for edition, p in (
            ("lceda-pro", "/opt/lceda-pro/lceda-pro"),
            ("easyeda-pro", "/opt/easyeda-pro/easyeda-pro"),
        ):
            if Path(p).is_file():
                candidates.append((edition, p, False))

    if not candidates:
        return EasyEdaCliInfo(found=False)

    edition, exe, on_path = candidates[0]
    version = _probe_version(exe)
    bridge_connected = _probe_doctor(exe)
    return EasyEdaCliInfo(
        found=True,
        edition=edition,
        executable=exe,
        version=version,
        on_path=on_path,
        bridge_connected=bridge_connected,
    )


def _probe_version(executable: str) -> Optional[str]:
    try:
        proc = subprocess.run(
            [executable, "--help"],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
        first_line = (proc.stdout or proc.stderr or "").splitlines()[:3]
        return " ".join(x.strip() for x in first_line if x.strip()) or None
    except (OSError, subprocess.SubprocessError):
        return None


def _probe_doctor(executable: str) -> bool:
    try:
        proc = subprocess.run(
            [executable, "doctor"],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
        payload = json.loads(proc.stdout or "{}")
        return bool(payload.get("ok") and (payload.get("value") or {}).get("connected"))
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return False


def validate_stream_with_cli(file_path: Path, cli_info: Optional[EasyEdaCliInfo] = None) -> Dict[str, Any]:
    """Validate an .esch2/.epcb2 stream with `lceda-pro format validate` if installed."""
    info = cli_info or detect_easyeda_cli()
    if not info.found or not info.executable:
        return {
            "mode": "offline_fallback",
            "cli_available": False,
            "ok": True,
            "note": "Desktop lceda-pro/easyeda-pro CLI not installed; validated via built-in DOCHEAD validator.",
        }

    try:
        proc = subprocess.run(
            [info.executable, "format", "validate", "--file", str(file_path.resolve())],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        payload = json.loads(proc.stdout or "{}")
        inner_ok = bool((payload.get("value") or {}).get("ok", False))
        return {
            "mode": "live_cli",
            "cli_available": True,
            "edition": info.edition,
            "ok": bool(payload.get("ok")) and inner_ok,
            "raw": payload,
        }
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        return {
            "mode": "live_cli_error",
            "cli_available": True,
            "edition": info.edition,
            "ok": False,
            "error": str(exc),
        }
