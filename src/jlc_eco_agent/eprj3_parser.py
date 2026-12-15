from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .models import ComponentNode, EdaRecord, TrackSegment, ViaNode

MIL_TO_MM = 0.0254
MM_TO_MIL = 1.0 / MIL_TO_MM


@dataclass
class EdaStreamFile:
    """Parsed EasyEDA Pro DOCHEAD record stream (.esch2 / .epcb2 / .epan2)."""

    path: Path
    doc_kind: str  # "SCH" | "PCB" | "PANEL" | "UNKNOWN"
    records: List[EdaRecord] = field(default_factory=list)
    format_errors: List[str] = field(default_factory=list)

    def active_records_by_type(self, record_type: str) -> Dict[str, EdaRecord]:
        """Replay log-structured ticket stream; tombstones (|||) delete prior records."""
        active: Dict[str, EdaRecord] = {}
        for rec in self.records:
            if rec.record_type != record_type:
                continue
            rid = rec.record_id
            if not rid:
                continue
            if rec.is_tombstone:
                active.pop(rid, None)
            else:
                prev = active.get(rid)
                if prev is None or rec.ticket >= prev.ticket:
                    active[rid] = rec
        return active

    def next_ticket(self) -> int:
        return max((r.ticket for r in self.records), default=0) + 1

    def serialize(self) -> str:
        """Serialize records strictly in EasyEDA Pro `{outer}||{inner}|` + LF format."""
        lines: List[str] = []
        for rec in self.records:
            outer_json = json.dumps(rec.outer, ensure_ascii=False, separators=(",", ":"))
            if rec.inner is None:
                lines.append(f"{outer_json}|||")
            else:
                inner_json = json.dumps(rec.inner, ensure_ascii=False, separators=(",", ":"))
                lines.append(f"{outer_json}||{inner_json}|")
        return "\n".join(lines) + ("\n" if lines else "")


@dataclass
class Eprj3Project:
    """Loaded EasyEDA Pro .eprj3 folder project."""

    root_dir: Path
    manifest_path: Path
    manifest: Dict[str, Any]
    sch_files: Dict[str, EdaStreamFile] = field(default_factory=dict)
    pcb_files: Dict[str, EdaStreamFile] = field(default_factory=dict)
    ecfg_files: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    def extract_components(self) -> List[ComponentNode]:
        """Extract unified component inventory across schematic and PCB files."""
        by_ref: Dict[str, ComponentNode] = {}
        ordered_files: List[Tuple[str, EdaStreamFile]] = (
            list(self.sch_files.items()) + list(self.pcb_files.items())
        )
        for rel_path, stream in ordered_files:
            # Build child ATTR lookup keyed by parentId for schematic/PCB attributes
            child_attrs: Dict[str, Dict[str, Any]] = {}
            for attr_rec in stream.active_records_by_type("ATTR").values():
                inner = attr_rec.inner or {}
                pid = str(inner.get("parentId") or "")
                key = str(inner.get("key") or "")
                if pid and key:
                    child_attrs.setdefault(pid, {})[key] = inner.get("value", "")

            for rec in stream.active_records_by_type("COMPONENT").values():
                inner = rec.inner or {}
                attrs = dict(inner.get("attrs") or {})
                attrs.update(child_attrs.get(rec.record_id, {}))

                device_name = _parse_device_name(attrs.get("DeviceName", ""))
                designator = str(
                    attrs.get("Designator")
                    or attrs.get("Name")
                    or attrs.get("RefDes")
                    or ""
                ).strip()
                # Skip drawing title-blocks without a real circuit designator
                if not designator or device_name.startswith("Drawing-Symbol"):
                    continue

                lcsc_part = str(
                    attrs.get("Supplier Part")
                    or attrs.get("LCSC Part")
                    or attrs.get("BOM_Supplier Part")
                    or ""
                ).strip()
                value = str(
                    attrs.get("Value")
                    or attrs.get("Manufacturer Part")
                    or device_name
                    or ""
                ).strip()
                footprint = str(
                    attrs.get("Footprint")
                    or attrs.get("Package")
                    or ""
                ).strip()
                pin_count = _safe_int(attrs.get("PinCount") or attrs.get("Pins"), 0)

                existing = by_ref.get(designator)
                node = ComponentNode(
                    record_id=rec.record_id,
                    designator=designator,
                    device_name=device_name or (existing.device_name if existing else ""),
                    value=value or (existing.value if existing else ""),
                    lcsc_part=lcsc_part or (existing.lcsc_part if existing else ""),
                    footprint=footprint or (existing.footprint if existing else ""),
                    x=_safe_float(inner.get("x"), existing.x if existing else 0.0),
                    y=_safe_float(inner.get("y"), existing.y if existing else 0.0),
                    angle=_safe_float(inner.get("angle", inner.get("rotation")), 0.0),
                    layer_id=_safe_int(inner.get("layerId"), 1),
                    locked=bool(inner.get("locked", False)) or (existing.locked if existing else False),
                    pin_count=pin_count or (existing.pin_count if existing else 0),
                    source_file=rel_path,
                    raw_attrs=attrs,
                )
                by_ref[designator] = node

        return sorted(by_ref.values(), key=lambda c: c.designator)

    def extract_tracks(self) -> List[TrackSegment]:
        """Extract active PCB copper trace LINE records (converted from mil to mm)."""
        tracks: List[TrackSegment] = []
        for rel_path, stream in self.pcb_files.items():
            for rec in stream.active_records_by_type("LINE").values():
                inner = rec.inner or {}
                layer_id = _safe_int(inner.get("layerId"), 0)
                # Copper layers in EasyEDA Pro: 1 (Top), 2 (Bottom), 15..46 (Inner layers)
                if layer_id not in {1, 2} and not (15 <= layer_id <= 46):
                    continue
                width_mil = _safe_float(inner.get("width"), 0.0)
                if width_mil <= 0:
                    continue
                tracks.append(
                    TrackSegment(
                        record_id=rec.record_id,
                        net_name=str(inner.get("netName") or ""),
                        layer_id=layer_id,
                        width_mm=round(width_mil * MIL_TO_MM, 4),
                        start_x=_safe_float(inner.get("startX"), 0.0),
                        start_y=_safe_float(inner.get("startY"), 0.0),
                        end_x=_safe_float(inner.get("endX"), 0.0),
                        end_y=_safe_float(inner.get("endY"), 0.0),
                        locked=bool(inner.get("locked", False)),
                        source_file=rel_path,
                    )
                )
        return sorted(tracks, key=lambda t: t.record_id)

    def extract_vias(self) -> List[ViaNode]:
        """Extract active PCB VIA records (converted from mil to mm)."""
        vias: List[ViaNode] = []
        for rel_path, stream in self.pcb_files.items():
            for rec in stream.active_records_by_type("VIA").values():
                inner = rec.inner or {}
                hole_mil = _safe_float(inner.get("holeDiameter"), 0.0)
                dia_mil = _safe_float(inner.get("viaDiameter"), 0.0)
                vias.append(
                    ViaNode(
                        record_id=rec.record_id,
                        net_name=str(inner.get("netName") or ""),
                        x=_safe_float(inner.get("centerX"), 0.0),
                        y=_safe_float(inner.get("centerY"), 0.0),
                        hole_mm=round(hole_mil * MIL_TO_MM, 4),
                        diameter_mm=round(dia_mil * MIL_TO_MM, 4),
                        locked=bool(inner.get("locked", False)),
                        source_file=rel_path,
                    )
                )
        return sorted(vias, key=lambda v: v.record_id)

    def extract_nets(self) -> List[str]:
        """Extract active net names across PCB NET/LINE/VIA records."""
        nets = set()
        for stream in self.pcb_files.values():
            for rec in stream.active_records_by_type("NET").values():
                rid = rec.record_id
                if rid.startswith('["NET",'):
                    try:
                        parsed = json.loads(rid)
                        if len(parsed) >= 2 and parsed[1]:
                            nets.add(str(parsed[1]))
                    except json.JSONDecodeError:
                        pass
            for rec in stream.active_records_by_type("LINE").values():
                net = str((rec.inner or {}).get("netName") or "").strip()
                if net:
                    nets.add(net)
            for rec in stream.active_records_by_type("VIA").values():
                net = str((rec.inner or {}).get("netName") or "").strip()
                if net:
                    nets.add(net)
        return sorted(nets)

    def validate_format(self) -> List[str]:
        """Validate .eprj3 manifest and all DOCHEAD record streams."""
        errors: List[str] = []
        if self.manifest.get("format") != "folder":
            errors.append("Manifest missing `format: 'folder'` field.")
        if not self.sch_files and not self.pcb_files:
            errors.append("Project contains neither .esch2 schematic nor .epcb2 PCB files.")
        for rel, stream in list(self.sch_files.items()) + list(self.pcb_files.items()):
            for err in stream.format_errors:
                errors.append(f"{rel}: {err}")
            has_dochead = any(r.record_type == "DOCHEAD" for r in stream.records)
            if not has_dochead:
                errors.append(f"{rel}: missing required DOCHEAD record.")
        return errors


def _parse_device_name(raw_val: Any) -> str:
    if isinstance(raw_val, dict):
        return str(raw_val.get("name", ""))
    if isinstance(raw_val, str):
        s = raw_val.strip()
        if s.startswith("{"):
            try:
                obj = json.loads(s)
                if isinstance(obj, dict):
                    return str(obj.get("name", s))
            except json.JSONDecodeError:
                pass
        return s
    return ""


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def parse_stream_file(path: Path) -> EdaStreamFile:
    """Parse an EasyEDA Pro .esch2 / .epcb2 / .epan2 file strictly."""
    raw_bytes = path.read_bytes()
    format_errors: List[str] = []
    if b"\r\n" in raw_bytes:
        format_errors.append("CRLF line endings detected; EasyEDA Pro requires LF.")
    text = raw_bytes.decode("utf-8")

    records: List[EdaRecord] = []
    doc_kind = "UNKNOWN"
    for idx, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        if "||" not in line or not line.endswith("|"):
            format_errors.append(f"Line {idx}: malformed record delimiter (expected `outer||inner|`).")
            continue
        outer_s, rest = line.split("||", 1)
        inner_s = rest[:-1]  # strip trailing '|'
        try:
            outer = json.loads(outer_s)
        except json.JSONDecodeError as exc:
            format_errors.append(f"Line {idx}: invalid outer JSON ({exc}).")
            continue
        if inner_s == "":
            inner = None
        else:
            try:
                inner = json.loads(inner_s)
            except json.JSONDecodeError as exc:
                format_errors.append(f"Line {idx}: invalid inner JSON ({exc}).")
                continue

        rec = EdaRecord(line_no=idx, raw_line=line, outer=outer, inner=inner)
        records.append(rec)
        if rec.record_type == "DOCHEAD" and rec.inner and rec.inner.get("docType") in {"SCH", "PCB", "PANEL"}:
            doc_kind = str(rec.inner["docType"])

    return EdaStreamFile(path=path, doc_kind=doc_kind, records=records, format_errors=format_errors)


def load_eprj3_project(project_dir: Path) -> Eprj3Project:
    """Load an EasyEDA Pro .eprj3 folder project from disk."""
    root = Path(project_dir).resolve()
    if root.is_file() and root.suffix == ".eprj3":
        manifest_path = root
        root = root.parent
    else:
        manifests = sorted(root.glob("*.eprj3"))
        if not manifests:
            raise FileNotFoundError(f"No .eprj3 manifest found in {root}")
        manifest_path = manifests[0]

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    sch_files: Dict[str, EdaStreamFile] = {}
    pcb_files: Dict[str, EdaStreamFile] = {}
    ecfg_files: Dict[str, Dict[str, Any]] = {}

    for p in sorted(root.rglob("*.esch2")):
        rel = p.relative_to(root).as_posix()
        sch_files[rel] = parse_stream_file(p)
    for p in sorted(root.rglob("*.epcb2")):
        rel = p.relative_to(root).as_posix()
        pcb_files[rel] = parse_stream_file(p)
    for p in sorted(root.rglob("*.ecfg")):
        rel = p.relative_to(root).as_posix()
        try:
            ecfg_files[rel] = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            ecfg_files[rel] = {}

    return Eprj3Project(
        root_dir=root,
        manifest_path=manifest_path,
        manifest=manifest,
        sch_files=sch_files,
        pcb_files=pcb_files,
        ecfg_files=ecfg_files,
    )


def compute_project_sha256(project_dir: Path) -> str:
    """Compute a deterministic SHA-256 digest of all .eprj3/.esch2/.epcb2/.ecfg files."""
    root = Path(project_dir).resolve()
    h = hashlib.sha256()
    exts = {".eprj3", ".esch2", ".epcb2", ".epan2", ".ecfg", ".evar"}
    files = sorted(p for p in root.rglob("*") if p.is_file() and p.suffix in exts)
    for f in files:
        rel = f.relative_to(root).as_posix().encode("utf-8")
        h.update(rel + b"\x00")
        h.update(f.read_bytes() + b"\x00")
    return h.hexdigest()


def snapshot_project(project_dir: Path, backup_dir: Path) -> str:
    """Create a complete pre-ECO backup snapshot and return its SHA-256 digest."""
    if backup_dir.exists():
        shutil.rmtree(backup_dir)
    shutil.copytree(project_dir, backup_dir)
    return compute_project_sha256(project_dir)


def restore_project_snapshot(backup_dir: Path, project_dir: Path) -> str:
    """Restore a project directory byte-for-byte from a backup snapshot."""
    if project_dir.exists():
        shutil.rmtree(project_dir)
    shutil.copytree(backup_dir, project_dir)
    return compute_project_sha256(project_dir)
