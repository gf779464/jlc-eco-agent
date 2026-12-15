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
class EdaDocumentBlock:
    """Single DOCHEAD-scoped document inside a multi-document .esch2/.epcb2/.ecfg stream."""

    doc_type: str
    doc_uuid: str
    start_index: int
    end_index: int  # exclusive
    records: List[EdaRecord] = field(default_factory=list)

    def active_records_by_type(self, record_type: str) -> Dict[str, EdaRecord]:
        """Replay ticket stream within this document scope; tombstones delete only when ticket >= existing."""
        active: Dict[str, EdaRecord] = {}
        tombstone_tickets: Dict[str, int] = {}
        for rec in self.records:
            if rec.is_opaque or rec.record_type != record_type:
                continue
            rid = rec.record_id
            if not rid:
                continue
            if rec.is_tombstone:
                prev_t = tombstone_tickets.get(rid, -1)
                if rec.ticket >= prev_t:
                    tombstone_tickets[rid] = rec.ticket
                existing = active.get(rid)
                if existing is not None and rec.ticket >= existing.ticket:
                    active.pop(rid, None)
            else:
                dead_t = tombstone_tickets.get(rid, -1)
                if rec.ticket < dead_t:
                    continue
                prev = active.get(rid)
                if prev is None or rec.ticket >= prev.ticket:
                    active[rid] = rec
        return active


@dataclass
class EdaStreamFile:
    """Parsed EasyEDA Pro DOCHEAD record stream (.esch2 / .epcb2 / .epan2 / .ecfg)."""

    path: Path
    doc_kind: str  # Primary document kind: "SCH_PAGE" | "SCH" | "PCB" | "PANEL" | "UNKNOWN"
    records: List[EdaRecord] = field(default_factory=list)
    documents: List[EdaDocumentBlock] = field(default_factory=list)
    format_errors: List[str] = field(default_factory=list)
    format_warnings: List[str] = field(default_factory=list)
    trailing_newline: bool = True
    dirty: bool = False

    def primary_documents(self, doc_types: Tuple[str, ...]) -> List[EdaDocumentBlock]:
        return [d for d in self.documents if d.doc_type in doc_types]

    def active_records_by_type(
        self,
        record_type: str,
        doc_types: Optional[Tuple[str, ...]] = None,
    ) -> Dict[str, EdaRecord]:
        """Return active records scoped to matching DOCHEAD documents."""
        docs = self.documents if doc_types is None else self.primary_documents(doc_types)
        if len(docs) == 1:
            return docs[0].active_records_by_type(record_type)
        merged: Dict[str, EdaRecord] = {}
        for doc in docs:
            for rid, rec in doc.active_records_by_type(record_type).items():
                key = rid if len(docs) <= 1 else f"{doc.doc_uuid}::{rid}"
                merged[key] = rec
        return merged

    def next_ticket(self, doc_uuid: Optional[str] = None) -> int:
        if doc_uuid:
            for doc in self.documents:
                if doc.doc_uuid == doc_uuid:
                    return max((r.ticket for r in doc.records if not r.is_opaque), default=0) + 1
        return max((r.ticket for r in self.records if not r.is_opaque), default=0) + 1

    def append_record_to_doc(self, doc_uuid: str, new_rec: EdaRecord) -> None:
        """Append a record cleanly to the end of its owning DOCHEAD block."""
        target_doc: Optional[EdaDocumentBlock] = None
        for doc in self.documents:
            if doc.doc_uuid == doc_uuid:
                target_doc = doc
                break
        if target_doc is None and self.documents:
            target_doc = self.documents[-1]

        if target_doc is None:
            self.records.append(new_rec)
            self.dirty = True
            return

        insert_at = target_doc.end_index
        # Ensure previous line has trailing '|' delimiter if we append after an unterminated final line
        if insert_at > 0:
            prev = self.records[insert_at - 1]
            if prev.raw_line and not prev.raw_line.endswith("|"):
                prev.raw_line = prev.raw_line + "|"
        self.records.insert(insert_at, new_rec)
        target_doc.records.append(new_rec)
        target_doc.end_index += 1
        # Shift subsequent document indices
        for doc in self.documents:
            if doc is not target_doc and doc.start_index >= insert_at:
                doc.start_index += 1
                doc.end_index += 1
        self.dirty = True

    def serialize(self) -> str:
        """Losslessly serialize stream: untouched records emit exact raw_line bytes."""
        lines: List[str] = []
        for rec in self.records:
            if rec.raw_line:
                lines.append(rec.raw_line)
            else:
                outer_json = json.dumps(rec.outer, ensure_ascii=False, separators=(",", ":"))
                if rec.inner is None:
                    lines.append(f"{outer_json}|||")
                else:
                    inner_json = json.dumps(rec.inner, ensure_ascii=False, separators=(",", ":"))
                    lines.append(f"{outer_json}||{inner_json}|")
        body = "\n".join(lines)
        if lines and (self.trailing_newline or self.dirty):
            return body + "\n"
        return body


@dataclass
class Eprj3Project:
    """Loaded EasyEDA Pro .eprj3 folder project."""

    root_dir: Path
    manifest_path: Path
    manifest: Dict[str, Any]
    sch_files: Dict[str, EdaStreamFile] = field(default_factory=dict)
    pcb_files: Dict[str, EdaStreamFile] = field(default_factory=dict)
    ecfg_files: Dict[str, EdaStreamFile] = field(default_factory=dict)

    def _device_attr_map(self, stream: EdaStreamFile) -> Dict[str, Dict[str, Any]]:
        """Extract DEVICE library attributes indexed by DEVICE doc UUID."""
        dev_map: Dict[str, Dict[str, Any]] = {}
        for doc in stream.primary_documents(("DEVICE",)):
            attrs: Dict[str, Any] = {}
            for meta in doc.active_records_by_type("META").values():
                if meta.inner:
                    if meta.inner.get("title"):
                        attrs["DeviceTitle"] = str(meta.inner["title"])
            for attr_rec in doc.active_records_by_type("ATTR").values():
                inner = attr_rec.inner or {}
                k = str(inner.get("key") or "")
                v = inner.get("value")
                if k and v is not None and v != "":
                    attrs[k] = v
            dev_map[doc.doc_uuid] = attrs
        return dev_map

    def extract_component_instances(self) -> List[ComponentNode]:
        """Extract every component instance with file + document scope (no silent cross-file merging)."""
        instances: List[ComponentNode] = []
        ordered_files: List[Tuple[str, EdaStreamFile, Tuple[str, ...]]] = (
            [(rel, s, ("SCH_PAGE", "SCH")) for rel, s in self.sch_files.items()]
            + [(rel, s, ("PCB",)) for rel, s in self.pcb_files.items()]
        )

        for rel_path, stream, primary_types in ordered_files:
            dev_map = self._device_attr_map(stream)
            for doc in stream.primary_documents(primary_types):
                child_attrs: Dict[str, Dict[str, Any]] = {}
                for attr_rec in doc.active_records_by_type("ATTR").values():
                    inner = attr_rec.inner or {}
                    pid = str(inner.get("parentId") or "")
                    key = str(inner.get("key") or "")
                    val = inner.get("value")
                    if pid and key and val is not None:
                        child_attrs.setdefault(pid, {})[key] = val

                for rec in doc.active_records_by_type("COMPONENT").values():
                    inner = rec.inner or {}
                    comp_attrs = dict(inner.get("attrs") or {})
                    children = child_attrs.get(rec.record_id, {})

                    # Merge layered attributes: DEVICE defaults < COMPONENT.attrs < non-empty child ATTR
                    device_uuid = str(children.get("Device") or comp_attrs.get("Device") or "")
                    merged: Dict[str, Any] = {}
                    if device_uuid and device_uuid in dev_map:
                        merged.update(dev_map[device_uuid])
                    for k, v in comp_attrs.items():
                        if v is not None and v != "":
                            merged[k] = v
                    for k, v in children.items():
                        if v is not None and v != "":
                            merged[k] = v

                    device_name = _parse_device_name(merged.get("DeviceName", "")) or str(
                        merged.get("DeviceTitle", "")
                    )
                    designator = str(
                        merged.get("Designator")
                        or merged.get("Name")
                        or merged.get("RefDes")
                        or ""
                    ).strip()
                    if not designator or device_name.startswith("Drawing-Symbol"):
                        continue

                    lcsc_part = str(
                        merged.get("Supplier Part")
                        or merged.get("LCSC Part")
                        or merged.get("BOM_Supplier Part")
                        or ""
                    ).strip()
                    value = str(
                        merged.get("Value")
                        or merged.get("Manufacturer Part")
                        or device_name
                        or ""
                    ).strip()
                    footprint = str(
                        merged.get("Footprint")
                        or merged.get("Package")
                        or ""
                    ).strip()
                    pin_count = _safe_int(merged.get("PinCount") or merged.get("Pins"), 0)
                    rated_ma = _safe_opt_float(merged.get("RatedCurrent_mA") or merged.get("MaxCurrent_mA"))
                    req_ma = _safe_opt_float(merged.get("RequiredCurrent_mA") or merged.get("MinCurrent_mA"))

                    instances.append(
                        ComponentNode(
                            record_id=rec.record_id,
                            designator=designator,
                            device_name=device_name,
                            value=value,
                            lcsc_part=lcsc_part,
                            footprint=footprint,
                            x=_safe_float(inner.get("x"), 0.0),
                            y=_safe_float(inner.get("y"), 0.0),
                            angle=_safe_float(inner.get("angle", inner.get("rotation")), 0.0),
                            layer_id=_safe_int(inner.get("layerId"), 1),
                            locked=bool(inner.get("locked", False)),
                            pin_count=pin_count,
                            rated_current_ma=rated_ma,
                            required_current_ma=req_ma,
                            source_file=rel_path,
                            doc_uuid=doc.doc_uuid,
                            scoped_id=f"{rel_path}::{rec.record_id}",
                            raw_attrs=merged,
                        )
                    )
        return sorted(instances, key=lambda c: (c.designator, c.source_file, c.record_id))

    def extract_components(self) -> List[ComponentNode]:
        """Extract deduplicated component view by designator (preserving lock if locked on any side)."""
        by_ref: Dict[str, ComponentNode] = {}
        for inst in self.extract_component_instances():
            existing = by_ref.get(inst.designator)
            if existing is None:
                by_ref[inst.designator] = inst
            else:
                merged_attrs = dict(existing.raw_attrs)
                merged_attrs.update(inst.raw_attrs)
                by_ref[inst.designator] = ComponentNode(
                    record_id=inst.record_id,
                    designator=inst.designator,
                    device_name=inst.device_name or existing.device_name,
                    value=inst.value or existing.value,
                    lcsc_part=inst.lcsc_part or existing.lcsc_part,
                    footprint=inst.footprint or existing.footprint,
                    x=inst.x if inst.source_file.endswith(".epcb2") else existing.x,
                    y=inst.y if inst.source_file.endswith(".epcb2") else existing.y,
                    angle=inst.angle,
                    layer_id=inst.layer_id,
                    locked=existing.locked or inst.locked,
                    pin_count=inst.pin_count or existing.pin_count,
                    rated_current_ma=inst.rated_current_ma if inst.rated_current_ma is not None else existing.rated_current_ma,
                    required_current_ma=inst.required_current_ma if inst.required_current_ma is not None else existing.required_current_ma,
                    source_file=inst.source_file,
                    doc_uuid=inst.doc_uuid,
                    scoped_id=inst.scoped_id,
                    raw_attrs=merged_attrs,
                )
        return sorted(by_ref.values(), key=lambda c: c.designator)

    def extract_tracks(self) -> List[TrackSegment]:
        """Extract active PCB copper trace LINE records scoped strictly to PCB DOCHEADs."""
        tracks: List[TrackSegment] = []
        for rel_path, stream in self.pcb_files.items():
            for doc in stream.primary_documents(("PCB",)):
                for rec in doc.active_records_by_type("LINE").values():
                    inner = rec.inner or {}
                    layer_id = _safe_int(inner.get("layerId"), 0)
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
                            doc_uuid=doc.doc_uuid,
                            scoped_id=f"{rel_path}::{rec.record_id}",
                        )
                    )
        return sorted(tracks, key=lambda t: (t.source_file, t.record_id))

    def extract_vias(self) -> List[ViaNode]:
        """Extract active PCB VIA records scoped strictly to PCB DOCHEADs."""
        vias: List[ViaNode] = []
        for rel_path, stream in self.pcb_files.items():
            for doc in stream.primary_documents(("PCB",)):
                for rec in doc.active_records_by_type("VIA").values():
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
                            doc_uuid=doc.doc_uuid,
                            scoped_id=f"{rel_path}::{rec.record_id}",
                        )
                    )
        return sorted(vias, key=lambda v: (v.source_file, v.record_id))

    def extract_nets(self) -> List[str]:
        """Extract active net names across PCB DOCHEADs."""
        nets = set()
        for stream in self.pcb_files.values():
            for doc in stream.primary_documents(("PCB",)):
                for rec in doc.active_records_by_type("NET").values():
                    rid = rec.record_id
                    if rid.startswith('["NET",'):
                        try:
                            parsed = json.loads(rid)
                            if len(parsed) >= 2 and parsed[1]:
                                nets.add(str(parsed[1]))
                        except json.JSONDecodeError:
                            pass
                for rec in doc.active_records_by_type("LINE").values():
                    net = str((rec.inner or {}).get("netName") or "").strip()
                    if net:
                        nets.add(net)
                for rec in doc.active_records_by_type("VIA").values():
                    net = str((rec.inner or {}).get("netName") or "").strip()
                    if net:
                        nets.add(net)
        return sorted(nets)

    def extract_board_outline_signature(self) -> str:
        """Compute deterministic digest of PCB board outline geometry (layer 11 = BoardOutLine)."""
        h = hashlib.sha256()
        for rel_path, stream in sorted(self.pcb_files.items()):
            for doc in stream.primary_documents(("PCB",)):
                for rtype in ("POLY", "LINE", "ARC", "CIRCLE"):
                    for rid, rec in sorted(doc.active_records_by_type(rtype).items()):
                        inner = rec.inner or {}
                        if _safe_int(inner.get("layerId"), -1) == 11:
                            h.update(f"{rel_path}:{doc.doc_uuid}:{rtype}:{rid}:".encode("utf-8"))
                            h.update(json.dumps(inner, sort_keys=True, ensure_ascii=False).encode("utf-8"))
        return h.hexdigest()

    def validate_format(self) -> List[str]:
        """Validate .eprj3 manifest and all DOCHEAD record streams."""
        errors: List[str] = []
        if self.manifest.get("format") != "folder":
            errors.append("Manifest missing `format: 'folder'` field.")
        if not self.sch_files and not self.pcb_files:
            errors.append("Project contains neither .esch2 schematic nor .epcb2 PCB files.")
        all_streams = (
            list(self.sch_files.items())
            + list(self.pcb_files.items())
            + list(self.ecfg_files.items())
        )
        for rel, stream in all_streams:
            for err in stream.format_errors:
                errors.append(f"{rel}: {err}")
            if not stream.documents:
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


def _safe_opt_float(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def parse_stream_file(path: Path) -> EdaStreamFile:
    """Losslessly parse an EasyEDA Pro .esch2 / .epcb2 / .epan2 / .ecfg multi-DOCHEAD stream."""
    raw_bytes = path.read_bytes()
    format_errors: List[str] = []
    format_warnings: List[str] = []
    if b"\r\n" in raw_bytes:
        format_errors.append("CRLF line endings detected; EasyEDA Pro requires LF.")
    trailing_newline = raw_bytes.endswith(b"\n")
    text = raw_bytes.decode("utf-8")
    raw_lines = text.splitlines()
    total_lines = len(raw_lines)

    records: List[EdaRecord] = []
    documents: List[EdaDocumentBlock] = []
    current_doc: Optional[EdaDocumentBlock] = None
    doc_kind = "UNKNOWN"

    for idx, line in enumerate(raw_lines, start=1):
        if line == "":
            # Preserve blank line verbatim if present
            rec = EdaRecord(line_no=idx, raw_line="", outer=None, inner=None, is_opaque=True)
            records.append(rec)
            if current_doc is not None:
                current_doc.records.append(rec)
            continue

        has_pipe_end = line.endswith("|")
        is_last_line = idx == total_lines

        if "||" not in line:
            format_errors.append(f"Line {idx}: malformed record delimiter (missing `||`).")
            rec = EdaRecord(line_no=idx, raw_line=line, outer=None, inner=None, is_opaque=True)
            records.append(rec)
            if current_doc is not None:
                current_doc.records.append(rec)
            continue

        if not has_pipe_end:
            if is_last_line:
                # Official EasyEDA Pro 3.2 exports sometimes omit the final trailing '|' on EOF
                format_warnings.append(f"Line {idx}: trailing EOF record lacks terminal `|`; preserved verbatim.")
                outer_s, inner_s = line.split("||", 1)
            else:
                format_errors.append(f"Line {idx}: malformed record delimiter (expected trailing `|`).")
                rec = EdaRecord(line_no=idx, raw_line=line, outer=None, inner=None, is_opaque=True)
                records.append(rec)
                if current_doc is not None:
                    current_doc.records.append(rec)
                continue
        else:
            outer_s, rest = line.split("||", 1)
            inner_s = rest[:-1]

        try:
            outer = json.loads(outer_s)
        except json.JSONDecodeError as exc:
            format_errors.append(f"Line {idx}: invalid outer JSON ({exc}).")
            rec = EdaRecord(line_no=idx, raw_line=line, outer=None, inner=None, is_opaque=True)
            records.append(rec)
            if current_doc is not None:
                current_doc.records.append(rec)
            continue

        if inner_s == "":
            inner = None
        else:
            try:
                inner = json.loads(inner_s)
            except json.JSONDecodeError as exc:
                format_errors.append(f"Line {idx}: invalid inner JSON ({exc}).")
                rec = EdaRecord(line_no=idx, raw_line=line, outer=None, inner=None, is_opaque=True)
                records.append(rec)
                if current_doc is not None:
                    current_doc.records.append(rec)
                continue

        if str(outer.get("type", "")) == "DOCHEAD" and isinstance(inner, dict):
            if current_doc is not None:
                current_doc.end_index = len(records)
            d_type = str(inner.get("docType") or "UNKNOWN")
            d_uuid = str(inner.get("uuid") or f"doc_{len(documents)}")
            current_doc = EdaDocumentBlock(
                doc_type=d_type,
                doc_uuid=d_uuid,
                start_index=len(records),
                end_index=len(records),
                records=[],
            )
            documents.append(current_doc)
            if d_type in {"SCH_PAGE", "SCH", "PCB", "PANEL"}:
                doc_kind = d_type

        rec = EdaRecord(
            line_no=idx,
            raw_line=line,
            outer=outer,
            inner=inner,
            doc_type=current_doc.doc_type if current_doc else "",
            doc_uuid=current_doc.doc_uuid if current_doc else "",
            is_opaque=False,
        )
        records.append(rec)
        if current_doc is not None:
            current_doc.records.append(rec)

    if current_doc is not None:
        current_doc.end_index = len(records)

    return EdaStreamFile(
        path=path,
        doc_kind=doc_kind,
        records=records,
        documents=documents,
        format_errors=format_errors,
        format_warnings=format_warnings,
        trailing_newline=trailing_newline,
        dirty=False,
    )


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
    ecfg_files: Dict[str, EdaStreamFile] = {}

    for p in sorted(root.rglob("*.esch2")):
        rel = p.relative_to(root).as_posix()
        sch_files[rel] = parse_stream_file(p)
    for p in sorted(root.rglob("*.epcb2")):
        rel = p.relative_to(root).as_posix()
        pcb_files[rel] = parse_stream_file(p)
    for p in sorted(root.rglob("*.ecfg")):
        rel = p.relative_to(root).as_posix()
        ecfg_files[rel] = parse_stream_file(p)

    return Eprj3Project(
        root_dir=root,
        manifest_path=manifest_path,
        manifest=manifest,
        sch_files=sch_files,
        pcb_files=pcb_files,
        ecfg_files=ecfg_files,
    )


def compute_project_sha256(project_dir: Path) -> str:
    """Compute a deterministic SHA-256 digest of EVERY file in the project directory."""
    root = Path(project_dir).resolve()
    h = hashlib.sha256()
    files = sorted(p for p in root.rglob("*") if p.is_file() and p.name != ".DS_Store")
    for f in files:
        rel = f.relative_to(root).as_posix().encode("utf-8")
        h.update(rel + b"\x00")
        h.update(f.read_bytes() + b"\x00")
    return h.hexdigest()


def validate_safe_output_path(src_dir: Path, output_dir: Path) -> None:
    """Forbid output_dir overlapping src_dir (equal, ancestor, or descendant) to prevent data loss."""
    src = Path(src_dir).resolve()
    out = Path(output_dir).resolve()
    if out == src:
        raise ValueError(
            f"Unsafe --output-dir `{out}` equals source project directory `{src}`. "
            f"Use a distinct directory or pass --in-place explicitly."
        )
    if src in out.parents:
        raise ValueError(
            f"Unsafe --output-dir `{out}` is inside source project directory `{src}`."
        )
    if out in src.parents:
        raise ValueError(
            f"Unsafe --output-dir `{out}` is an ancestor of source project directory `{src}` "
            f"(deleting it would destroy the source project)."
        )


def snapshot_project(project_dir: Path, backup_dir: Path) -> str:
    """Create a complete pre-ECO backup snapshot and return its full-directory SHA-256 digest."""
    if backup_dir.exists():
        shutil.rmtree(backup_dir)
    shutil.copytree(project_dir, backup_dir)
    return compute_project_sha256(project_dir)


def restore_project_snapshot(backup_dir: Path, project_dir: Path) -> str:
    """Restore a project directory byte-for-byte from a backup snapshot safely."""
    project_dir = Path(project_dir).resolve()
    backup_dir = Path(backup_dir).resolve()
    staged_old = project_dir.parent / f".{project_dir.name}.rollback_old"
    if staged_old.exists():
        shutil.rmtree(staged_old)
    if project_dir.exists():
        project_dir.rename(staged_old)
    try:
        shutil.copytree(backup_dir, project_dir)
    except Exception:
        if not project_dir.exists() and staged_old.exists():
            staged_old.rename(project_dir)
        raise
    else:
        if staged_old.exists():
            shutil.rmtree(staged_old)
    return compute_project_sha256(project_dir)
