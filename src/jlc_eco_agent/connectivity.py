from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

from .eprj3_parser import MIL_TO_MM, Eprj3Project, _safe_float, _safe_int


@dataclass(frozen=True)
class PadBinding:
    """Single PCB pad-to-net binding with resolved world geometry (in mil & mm)."""

    source_file: str
    comp_record_id: str
    designator: str
    pad_num: str
    pad_id: str
    net_name: str
    layer_id: int  # 1=Top, 2=Bottom, 12=Multi-Layer (THT)
    world_x_mil: float
    world_y_mil: float
    radius_mm: float


@dataclass
class ConnectivityGraph:
    """Cross-document connectivity graph extracted from .epcb2 PAD_NET + LINE + VIA + SCH."""

    pad_bindings: List[PadBinding] = field(default_factory=list)
    net_to_pads: Dict[str, List[PadBinding]] = field(default_factory=dict)
    net_to_tracks: Dict[str, List[str]] = field(default_factory=dict)
    net_to_vias: Dict[str, List[str]] = field(default_factory=dict)
    sch_designators: Set[str] = field(default_factory=set)
    pcb_designators: Dict[str, Set[str]] = field(default_factory=dict)  # rel_path -> designators

    def pad_signature_map(self) -> Dict[Tuple[str, str, str, str], str]:
        """Map (source_file, comp_record_id, designator, pad_num) -> net_name for invariant diffing."""
        return {
            (p.source_file, p.comp_record_id, p.designator, p.pad_num): p.net_name
            for p in self.pad_bindings
        }


def build_connectivity_graph(project: Eprj3Project) -> ConnectivityGraph:
    """Build hardware connectivity & world-space pad graph across SCH and PCB streams."""
    graph = ConnectivityGraph()

    for inst in project.extract_component_instances():
        if inst.source_file.endswith(".esch2"):
            graph.sch_designators.add(inst.designator)
        elif inst.source_file.endswith(".epcb2"):
            graph.pcb_designators.setdefault(inst.source_file, set()).add(inst.designator)

    for tr in project.extract_tracks():
        if tr.net_name:
            graph.net_to_tracks.setdefault(tr.net_name, []).append(tr.scoped_id)
    for via in project.extract_vias():
        if via.net_name:
            graph.net_to_vias.setdefault(via.net_name, []).append(via.scoped_id)

    for rel_path, stream in project.pcb_files.items():
        # Index embedded FOOTPRINT PADs by footprint_doc_uuid -> pad_num -> pad_inner
        fp_pads: Dict[str, Dict[str, Dict[str, Any]]] = {}
        for fp_doc in stream.primary_documents(("FOOTPRINT",)):
            pad_map: Dict[str, Dict[str, Any]] = {}
            for pad_rec in fp_doc.active_records_by_type("PAD").values():
                pinner = pad_rec.inner or {}
                pnum = str(pinner.get("num") or "")
                if pnum:
                    pad_map[pnum] = pinner
            fp_pads[fp_doc.doc_uuid] = pad_map

        for pcb_doc in stream.primary_documents(("PCB",)):
            # Map component_id -> (designator, footprint_uuid, x, y, angle, layer_id)
            child_attrs: Dict[str, Dict[str, str]] = {}
            for attr_rec in pcb_doc.active_records_by_type("ATTR").values():
                ainner = attr_rec.inner or {}
                pid = str(ainner.get("parentId") or "")
                k = str(ainner.get("key") or "")
                v = ainner.get("value")
                if pid and k and v is not None:
                    child_attrs.setdefault(pid, {})[k] = str(v)

            comp_meta: Dict[str, Dict[str, Any]] = {}
            for crec in pcb_doc.active_records_by_type("COMPONENT").values():
                cinner = crec.inner or {}
                cattrs = dict(cinner.get("attrs") or {})
                ch = child_attrs.get(crec.record_id, {})
                desig = str(ch.get("Designator") or cattrs.get("Designator") or crec.record_id).strip()
                fp_uuid = str(ch.get("Footprint") or cattrs.get("FootprintUUID") or "")
                comp_meta[crec.record_id] = {
                    "designator": desig,
                    "fp_uuid": fp_uuid,
                    "x": _safe_float(cinner.get("x"), 0.0),
                    "y": _safe_float(cinner.get("y"), 0.0),
                    "angle": _safe_float(cinner.get("angle"), 0.0),
                    "layer_id": _safe_int(cinner.get("layerId"), 1),
                }

            # Parse real PAD_NET records: id = '["PAD_NET", comp_id, pad_num, pad_id]'
            for pn_rec in pcb_doc.active_records_by_type("PAD_NET").values():
                rid = pn_rec.record_id
                try:
                    parts = json.loads(rid)
                except json.JSONDecodeError:
                    continue
                if not isinstance(parts, list) or len(parts) < 4 or parts[0] != "PAD_NET":
                    continue
                comp_id, pad_num, pad_id = str(parts[1]), str(parts[2]), str(parts[3])
                net_name = str((pn_rec.inner or {}).get("padNet") or "").strip()
                meta = comp_meta.get(comp_id)
                desig = meta["designator"] if meta else comp_id

                wx, wy, pad_layer, pad_radius_mm = _resolve_pad_world_geom(meta, pad_num, fp_pads)
                binding = PadBinding(
                    source_file=rel_path,
                    comp_record_id=comp_id,
                    designator=desig,
                    pad_num=pad_num,
                    pad_id=pad_id,
                    net_name=net_name,
                    layer_id=pad_layer,
                    world_x_mil=wx,
                    world_y_mil=wy,
                    radius_mm=pad_radius_mm,
                )
                graph.pad_bindings.append(binding)
                if net_name:
                    graph.net_to_pads.setdefault(net_name, []).append(binding)

    return graph


def _resolve_pad_world_geom(
    meta: Optional[Dict[str, Any]],
    pad_num: str,
    fp_pads: Dict[str, Dict[str, Dict[str, Any]]],
) -> Tuple[float, float, int, float]:
    if not meta:
        return (0.0, 0.0, 1, 0.25)
    cx, cy = float(meta["x"]), float(meta["y"])
    angle_deg = float(meta["angle"])
    comp_layer = int(meta["layer_id"])
    fp_uuid = str(meta["fp_uuid"])
    pinner = fp_pads.get(fp_uuid, {}).get(pad_num)
    if not pinner:
        return (cx, cy, comp_layer, 0.25)

    lx = _safe_float(pinner.get("centerX"), 0.0)
    ly = _safe_float(pinner.get("centerY"), 0.0)
    rad = math.radians(angle_deg)
    rx = lx * math.cos(rad) - ly * math.sin(rad)
    ry = lx * math.sin(rad) + ly * math.cos(rad)
    if comp_layer == 2:
        rx = -rx

    raw_layer = _safe_int(pinner.get("layerId"), 1)
    if raw_layer == 12:
        pad_layer = 12  # Multi-layer through-hole pad
    elif comp_layer == 2 and raw_layer == 1:
        pad_layer = 2
    elif comp_layer == 2 and raw_layer == 2:
        pad_layer = 1
    else:
        pad_layer = raw_layer

    def_pad = pinner.get("defaultPad") or {}
    pw = _safe_float(def_pad.get("width"), 20.0)
    ph = _safe_float(def_pad.get("height"), 20.0)
    radius_mm = round((max(pw, ph) / 2.0) * MIL_TO_MM, 4)
    return (round(cx + rx, 4), round(cy + ry, 4), pad_layer, max(radius_mm, 0.1))


def compare_connectivity(before: ConnectivityGraph, after: ConnectivityGraph) -> Dict[str, Any]:
    """Compare pre- and post-ECO connectivity invariants (PAD_NET bindings & net presence)."""
    sig_before = before.pad_signature_map()
    sig_after = after.pad_signature_map()

    removed_pads: List[Dict[str, Any]] = []
    added_pads: List[Dict[str, Any]] = []
    reassigned_pads: List[Dict[str, Any]] = []

    for key, net_b in sig_before.items():
        if key not in sig_after:
            removed_pads.append({"file": key[0], "designator": key[2], "pad": key[3], "net_before": net_b})
        elif sig_after[key] != net_b:
            reassigned_pads.append(
                {
                    "file": key[0],
                    "designator": key[2],
                    "pad": key[3],
                    "net_before": net_b,
                    "net_after": sig_after[key],
                }
            )
    for key, net_a in sig_after.items():
        if key not in sig_before:
            added_pads.append({"file": key[0], "designator": key[2], "pad": key[3], "net_after": net_a})

    nets_before = set(before.net_to_pads) | set(before.net_to_tracks) | set(before.net_to_vias)
    nets_after = set(after.net_to_pads) | set(after.net_to_tracks) | set(after.net_to_vias)

    preserved = (
        not removed_pads
        and not added_pads
        and not reassigned_pads
        and nets_before == nets_after
    )
    return {
        "preserved": preserved,
        "pad_bindings_before": len(sig_before),
        "pad_bindings_after": len(sig_after),
        "removed_pads": removed_pads,
        "added_pads": added_pads,
        "reassigned_pads": reassigned_pads,
        "removed_nets": sorted(nets_before - nets_after),
        "added_nets": sorted(nets_after - nets_before),
    }


def query_component_details(project: Eprj3Project, designator: str) -> Dict[str, Any]:
    """Query full cross-document component profile (SCH + PCB instances + PAD_NET pins)."""
    graph = build_connectivity_graph(project)
    instances = [c for c in project.extract_component_instances() if c.designator == designator]
    pads = [p for p in graph.pad_bindings if p.designator == designator]
    return {
        "designator": designator,
        "found": bool(instances or pads),
        "instances": [
            {
                "scoped_id": c.scoped_id,
                "source_file": c.source_file,
                "doc_uuid": c.doc_uuid,
                "value": c.value,
                "lcsc_part": c.lcsc_part,
                "footprint": c.footprint,
                "pin_count": c.pin_count,
                "locked": c.locked,
                "x_mil": c.x,
                "y_mil": c.y,
                "rated_current_ma": c.rated_current_ma,
                "required_current_ma": c.required_current_ma,
            }
            for c in instances
        ],
        "pad_nets": [
            {
                "source_file": p.source_file,
                "pad_num": p.pad_num,
                "net_name": p.net_name,
                "layer_id": p.layer_id,
            }
            for p in sorted(pads, key=lambda x: (x.source_file, x.pad_num))
        ],
    }


def query_net_details(project: Eprj3Project, net_name: str) -> Dict[str, Any]:
    """Query all pads, tracks, and vias belonging to a named net."""
    graph = build_connectivity_graph(project)
    pads = graph.net_to_pads.get(net_name, [])
    tracks = [t for t in project.extract_tracks() if t.net_name == net_name]
    vias = [v for v in project.extract_vias() if v.net_name == net_name]
    return {
        "net_name": net_name,
        "found": bool(pads or tracks or vias),
        "pad_count": len(pads),
        "pads": [
            {"source_file": p.source_file, "designator": p.designator, "pad_num": p.pad_num, "layer_id": p.layer_id}
            for p in pads
        ],
        "track_count": len(tracks),
        "tracks": [
            {"scoped_id": t.scoped_id, "layer_id": t.layer_id, "width_mm": t.width_mm, "locked": t.locked}
            for t in tracks
        ],
        "via_count": len(vias),
        "vias": [
            {
                "scoped_id": v.scoped_id,
                "hole_mm": v.hole_mm,
                "diameter_mm": v.diameter_mm,
                "locked": v.locked,
            }
            for v in vias
        ],
    }
