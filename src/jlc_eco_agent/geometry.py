from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from .connectivity import PadBinding, build_connectivity_graph
from .eprj3_parser import MIL_TO_MM, Eprj3Project
from .models import TrackSegment, ViaNode


@dataclass(frozen=True)
class ClearanceViolation:
    """Local copper-to-copper clearance regression caused by widening a trace or upgrading a via."""

    subject_scoped_id: str
    subject_net: str
    neighbor_type: str  # "LINE" | "VIA" | "PAD"
    neighbor_id: str
    neighbor_net: str
    layer_id: int
    clearance_before_mm: float
    clearance_after_mm: float
    required_clearance_mm: float
    max_safe_size_mm: float  # Max safe width (for trace) or outer diameter (for via)
    message: str


def _point_to_segment_dist(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    dx, dy = bx - ax, by - ay
    seg_len_sq = dx * dx + dy * dy
    if seg_len_sq <= 1e-12:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / seg_len_sq))
    proj_x = ax + t * dx
    proj_y = ay + t * dy
    return math.hypot(px - proj_x, py - proj_y)


def _orient(ax: float, ay: float, bx: float, by: float, cx: float, cy: float) -> float:
    return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)


def _on_segment(ax: float, ay: float, bx: float, by: float, px: float, py: float) -> bool:
    return (
        min(ax, bx) - 1e-9 <= px <= max(ax, bx) + 1e-9
        and min(ay, by) - 1e-9 <= py <= max(ay, by) + 1e-9
    )


def _segments_intersect(
    a1x: float, a1y: float, a2x: float, a2y: float,
    b1x: float, b1y: float, b2x: float, b2y: float,
) -> bool:
    o1 = _orient(a1x, a1y, a2x, a2y, b1x, b1y)
    o2 = _orient(a1x, a1y, a2x, a2y, b2x, b2y)
    o3 = _orient(b1x, b1y, b2x, b2y, a1x, a1y)
    o4 = _orient(b1x, b1y, b2x, b2y, a2x, a2y)
    if (o1 > 0) != (o2 > 0) and (o3 > 0) != (o4 > 0):
        return True
    if abs(o1) <= 1e-9 and _on_segment(a1x, a1y, a2x, a2y, b1x, b1y):
        return True
    if abs(o2) <= 1e-9 and _on_segment(a1x, a1y, a2x, a2y, b2x, b2y):
        return True
    if abs(o3) <= 1e-9 and _on_segment(b1x, b1y, b2x, b2y, a1x, a1y):
        return True
    if abs(o4) <= 1e-9 and _on_segment(b1x, b1y, b2x, b2y, a2x, a2y):
        return True
    return False


def segment_to_segment_dist_mm(t1: TrackSegment, t2: TrackSegment) -> float:
    """Centerline-to-centerline Euclidean distance between two PCB tracks in mm."""
    if _segments_intersect(
        t1.start_x, t1.start_y, t1.end_x, t1.end_y,
        t2.start_x, t2.start_y, t2.end_x, t2.end_y,
    ):
        return 0.0
    d_mil = min(
        _point_to_segment_dist(t1.start_x, t1.start_y, t2.start_x, t2.start_y, t2.end_x, t2.end_y),
        _point_to_segment_dist(t1.end_x, t1.end_y, t2.start_x, t2.start_y, t2.end_x, t2.end_y),
        _point_to_segment_dist(t2.start_x, t2.start_y, t1.start_x, t1.start_y, t1.end_x, t1.end_y),
        _point_to_segment_dist(t2.end_x, t2.end_y, t1.start_x, t1.start_y, t1.end_x, t1.end_y),
    )
    return d_mil * MIL_TO_MM


def point_to_track_dist_mm(px_mil: float, py_mil: float, tr: TrackSegment) -> float:
    return _point_to_segment_dist(px_mil, py_mil, tr.start_x, tr.start_y, tr.end_x, tr.end_y) * MIL_TO_MM


def _track_bbox_mm(tr: TrackSegment) -> Tuple[float, float, float, float]:
    pad = tr.width_mm / 2.0
    x1 = min(tr.start_x, tr.end_x) * MIL_TO_MM - pad
    x2 = max(tr.start_x, tr.end_x) * MIL_TO_MM + pad
    y1 = min(tr.start_y, tr.end_y) * MIL_TO_MM - pad
    y2 = max(tr.start_y, tr.end_y) * MIL_TO_MM + pad
    return (x1, y1, x2, y2)


def _bbox_close(b1: Tuple[float, float, float, float], b2: Tuple[float, float, float, float], margin: float) -> bool:
    return not (b1[2] + margin < b2[0] or b2[2] + margin < b1[0] or b1[3] + margin < b2[1] or b2[3] + margin < b1[1])


def check_local_clearance_regressions(
    project_before: Eprj3Project,
    project_after: Eprj3Project,
    mutated_track_ids: Sequence[str],
    mutated_via_ids: Sequence[str],
    min_clearance_mm: float,
) -> List[ClearanceViolation]:
    """Compute exact local copper clearance regressions around mutated tracks and vias."""
    if not mutated_track_ids and not mutated_via_ids:
        return []

    tracks_before = {t.scoped_id: t for t in project_before.extract_tracks()}
    tracks_after = {t.scoped_id: t for t in project_after.extract_tracks()}
    vias_before = {v.scoped_id: v for v in project_before.extract_vias()}
    vias_after = {v.scoped_id: v for v in project_after.extract_vias()}
    conn_after = build_connectivity_graph(project_after)

    # Index neighbors by source_file for fast local queries
    tracks_by_file: Dict[str, List[TrackSegment]] = {}
    for t in tracks_after.values():
        tracks_by_file.setdefault(t.source_file, []).append(t)
    vias_by_file: Dict[str, List[ViaNode]] = {}
    for v in vias_after.values():
        vias_by_file.setdefault(v.source_file, []).append(v)
    pads_by_file: Dict[str, List[PadBinding]] = {}
    for p in conn_after.pad_bindings:
        pads_by_file.setdefault(p.source_file, []).append(p)

    violations: List[ClearanceViolation] = []

    # 1. Check mutated tracks against foreign-net tracks, vias, and pads on the same PCB & layer
    for sid in mutated_track_ids:
        tb = tracks_before.get(sid)
        ta = tracks_after.get(sid)
        if not tb or not ta:
            continue
        search_margin = min_clearance_mm + 2.0
        bb_ta = _track_bbox_mm(ta)

        # Foreign tracks on same layer
        for nb in tracks_by_file.get(ta.source_file, []):
            if nb.scoped_id == ta.scoped_id or nb.layer_id != ta.layer_id:
                continue
            if not _is_foreign_net(ta.net_name, nb.net_name):
                continue
            if not _bbox_close(bb_ta, _track_bbox_mm(nb), search_margin):
                continue
            center_dist = segment_to_segment_dist_mm(ta, nb)
            nb_before = tracks_before.get(nb.scoped_id, nb)
            clr_before = round(center_dist - (tb.width_mm + nb_before.width_mm) / 2.0, 4)
            clr_after = round(center_dist - (ta.width_mm + nb.width_mm) / 2.0, 4)
            if clr_after + 1e-4 < min_clearance_mm and clr_after + 1e-4 < clr_before:
                max_safe_w = round(max(0.0, 2.0 * (center_dist - min_clearance_mm - nb.width_mm / 2.0)), 4)
                violations.append(
                    ClearanceViolation(
                        subject_scoped_id=ta.scoped_id,
                        subject_net=ta.net_name,
                        neighbor_type="LINE",
                        neighbor_id=nb.scoped_id,
                        neighbor_net=nb.net_name,
                        layer_id=ta.layer_id,
                        clearance_before_mm=clr_before,
                        clearance_after_mm=clr_after,
                        required_clearance_mm=min_clearance_mm,
                        max_safe_size_mm=max_safe_w,
                        message=(
                            f"Widening trace `{ta.scoped_id}` ({ta.net_name}) to {ta.width_mm:.3f}mm reduces "
                            f"clearance to foreign trace `{nb.scoped_id}` ({nb.net_name}) on layer {ta.layer_id} "
                            f"from {clr_before:.4f}mm to {clr_after:.4f}mm < {min_clearance_mm:.3f}mm "
                            f"(max safe width: {max_safe_w:.3f}mm)."
                        ),
                    )
                )

        # Foreign vias (through-hole spans all layers)
        for nbv in vias_by_file.get(ta.source_file, []):
            if not _is_foreign_net(ta.net_name, nbv.net_name):
                continue
            center_dist = point_to_track_dist_mm(nbv.x, nbv.y, ta)
            nbv_before = vias_before.get(nbv.scoped_id, nbv)
            clr_before = round(center_dist - (tb.width_mm / 2.0 + nbv_before.diameter_mm / 2.0), 4)
            clr_after = round(center_dist - (ta.width_mm / 2.0 + nbv.diameter_mm / 2.0), 4)
            if clr_after + 1e-4 < min_clearance_mm and clr_after + 1e-4 < clr_before:
                max_safe_w = round(max(0.0, 2.0 * (center_dist - min_clearance_mm - nbv.diameter_mm / 2.0)), 4)
                violations.append(
                    ClearanceViolation(
                        subject_scoped_id=ta.scoped_id,
                        subject_net=ta.net_name,
                        neighbor_type="VIA",
                        neighbor_id=nbv.scoped_id,
                        neighbor_net=nbv.net_name,
                        layer_id=ta.layer_id,
                        clearance_before_mm=clr_before,
                        clearance_after_mm=clr_after,
                        required_clearance_mm=min_clearance_mm,
                        max_safe_size_mm=max_safe_w,
                        message=(
                            f"Widening trace `{ta.scoped_id}` ({ta.net_name}) to {ta.width_mm:.3f}mm violates "
                            f"clearance to foreign via `{nbv.scoped_id}` ({nbv.net_name}): "
                            f"{clr_after:.4f}mm < {min_clearance_mm:.3f}mm (max safe width: {max_safe_w:.3f}mm)."
                        ),
                    )
                )

        # Foreign pads on same copper layer or multi-layer (12)
        for pad in pads_by_file.get(ta.source_file, []):
            if pad.layer_id != 12 and pad.layer_id != ta.layer_id:
                continue
            if not _is_foreign_net(ta.net_name, pad.net_name):
                continue
            center_dist = point_to_track_dist_mm(pad.world_x_mil, pad.world_y_mil, ta)
            clr_before = round(center_dist - (tb.width_mm / 2.0 + pad.radius_mm), 4)
            clr_after = round(center_dist - (ta.width_mm / 2.0 + pad.radius_mm), 4)
            if clr_after + 1e-4 < min_clearance_mm and clr_after + 1e-4 < clr_before:
                max_safe_w = round(max(0.0, 2.0 * (center_dist - min_clearance_mm - pad.radius_mm)), 4)
                violations.append(
                    ClearanceViolation(
                        subject_scoped_id=ta.scoped_id,
                        subject_net=ta.net_name,
                        neighbor_type="PAD",
                        neighbor_id=f"{pad.designator}.{pad.pad_num}",
                        neighbor_net=pad.net_name,
                        layer_id=ta.layer_id,
                        clearance_before_mm=clr_before,
                        clearance_after_mm=clr_after,
                        required_clearance_mm=min_clearance_mm,
                        max_safe_size_mm=max_safe_w,
                        message=(
                            f"Widening trace `{ta.scoped_id}` ({ta.net_name}) to {ta.width_mm:.3f}mm violates "
                            f"clearance to pad `{pad.designator}.{pad.pad_num}` ({pad.net_name}): "
                            f"{clr_after:.4f}mm < {min_clearance_mm:.3f}mm (max safe width: {max_safe_w:.3f}mm)."
                        ),
                    )
                )

    # 2. Check mutated vias against foreign tracks and foreign vias
    for sid in mutated_via_ids:
        vb = vias_before.get(sid)
        va = vias_after.get(sid)
        if not vb or not va:
            continue
        for nb in tracks_by_file.get(va.source_file, []):
            if not _is_foreign_net(va.net_name, nb.net_name):
                continue
            center_dist = point_to_track_dist_mm(va.x, va.y, nb)
            nb_before = tracks_before.get(nb.scoped_id, nb)
            clr_before = round(center_dist - (vb.diameter_mm / 2.0 + nb_before.width_mm / 2.0), 4)
            clr_after = round(center_dist - (va.diameter_mm / 2.0 + nb.width_mm / 2.0), 4)
            if clr_after + 1e-4 < min_clearance_mm and clr_after + 1e-4 < clr_before:
                max_safe_d = round(max(0.0, 2.0 * (center_dist - min_clearance_mm - nb.width_mm / 2.0)), 4)
                violations.append(
                    ClearanceViolation(
                        subject_scoped_id=va.scoped_id,
                        subject_net=va.net_name,
                        neighbor_type="LINE",
                        neighbor_id=nb.scoped_id,
                        neighbor_net=nb.net_name,
                        layer_id=nb.layer_id,
                        clearance_before_mm=clr_before,
                        clearance_after_mm=clr_after,
                        required_clearance_mm=min_clearance_mm,
                        max_safe_size_mm=max_safe_d,
                        message=(
                            f"Upgrading via `{va.scoped_id}` ({va.net_name}) diameter to {va.diameter_mm:.3f}mm "
                            f"violates clearance to foreign trace `{nb.scoped_id}` ({nb.net_name}): "
                            f"{clr_after:.4f}mm < {min_clearance_mm:.3f}mm (max safe via diameter: {max_safe_d:.3f}mm)."
                        ),
                    )
                )

        for nbv in vias_by_file.get(va.source_file, []):
            if nbv.scoped_id == va.scoped_id or not _is_foreign_net(va.net_name, nbv.net_name):
                continue
            center_dist = math.hypot(va.x - nbv.x, va.y - nbv.y) * MIL_TO_MM
            nbv_before = vias_before.get(nbv.scoped_id, nbv)
            clr_before = round(center_dist - (vb.diameter_mm + nbv_before.diameter_mm) / 2.0, 4)
            clr_after = round(center_dist - (va.diameter_mm + nbv.diameter_mm) / 2.0, 4)
            if clr_after + 1e-4 < min_clearance_mm and clr_after + 1e-4 < clr_before:
                max_safe_d = round(max(0.0, 2.0 * (center_dist - min_clearance_mm - nbv.diameter_mm / 2.0)), 4)
                violations.append(
                    ClearanceViolation(
                        subject_scoped_id=va.scoped_id,
                        subject_net=va.net_name,
                        neighbor_type="VIA",
                        neighbor_id=nbv.scoped_id,
                        neighbor_net=nbv.net_name,
                        layer_id=0,
                        clearance_before_mm=clr_before,
                        clearance_after_mm=clr_after,
                        required_clearance_mm=min_clearance_mm,
                        max_safe_size_mm=max_safe_d,
                        message=(
                            f"Upgrading via `{va.scoped_id}` ({va.net_name}) diameter to {va.diameter_mm:.3f}mm "
                            f"violates clearance to foreign via `{nbv.scoped_id}` ({nbv.net_name}): "
                            f"{clr_after:.4f}mm < {min_clearance_mm:.3f}mm (max safe via diameter: {max_safe_d:.3f}mm)."
                        ),
                    )
                )

    return violations


def _is_foreign_net(net_a: str, net_b: str) -> bool:
    a, b = net_a.strip(), net_b.strip()
    if not a and not b:
        return False
    return a != b
