from __future__ import annotations

import html
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .connectivity import build_connectivity_graph
from .eprj3_parser import MIL_TO_MM, Eprj3Project
from .models import TrackSegment, ViaNode


def _esc(s: str) -> str:
    return html.escape(str(s), quote=True)


def render_pcb_svg(
    project: Eprj3Project,
    pcb_rel_path: str,
    title: str,
    subtitle: str = "",
    highlight_track_ids: Optional[Set[str]] = None,
    locked_nets: Optional[Set[str]] = None,
    neighbor_track_ids: Optional[Set[str]] = None,
    width_px: int = 960,
    height_px: int = 560,
    zoom_box_mil: Optional[Tuple[float, float, float, float]] = None,
) -> str:
    """Render a real EasyEDA Pro .epcb2 copper layout + ECO highlights as a crisp standalone SVG."""
    hl_tracks = highlight_track_ids or set()
    nb_tracks = neighbor_track_ids or set()
    lk_nets = locked_nets or set()

    tracks = [t for t in project.extract_tracks() if t.source_file == pcb_rel_path]
    vias = [v for v in project.extract_vias() if v.source_file == pcb_rel_path]
    graph = build_connectivity_graph(project)
    pads = [p for p in graph.pad_bindings if p.source_file == pcb_rel_path]

    if zoom_box_mil is not None:
        min_x, min_y, max_x, max_y = zoom_box_mil
    else:
        xs: List[float] = []
        ys: List[float] = []
        for t in tracks:
            xs.extend([t.start_x, t.end_x])
            ys.extend([t.start_y, t.end_y])
        for v in vias:
            xs.append(v.x)
            ys.append(v.y)
        for p in pads:
            xs.append(p.world_x_mil)
            ys.append(p.world_y_mil)
        if not xs or not ys:
            min_x, max_x, min_y, max_y = 0.0, 1000.0, 0.0, 1000.0
        else:
            min_x, max_x = min(xs), max(xs)
            min_y, max_y = min(ys), max(ys)
            pad_x = max((max_x - min_x) * 0.06, 20.0)
            pad_y = max((max_y - min_y) * 0.06, 20.0)
            min_x -= pad_x
            max_x += pad_x
            min_y -= pad_y
            max_y += pad_y

    header_h = 64
    footer_h = 36
    pad_px = 24
    draw_w = width_px - 2 * pad_px
    draw_h = height_px - header_h - footer_h - 2 * pad_px
    span_x = max(max_x - min_x, 1.0)
    span_y = max(max_y - min_y, 1.0)
    scale = min(draw_w / span_x, draw_h / span_y)
    off_x = pad_px + (draw_w - span_x * scale) / 2.0
    off_y = header_h + pad_px + (draw_h - span_y * scale) / 2.0

    def tx(x_mil: float) -> float:
        return round(off_x + (x_mil - min_x) * scale, 2)

    def ty(y_mil: float) -> float:
        # EasyEDA PCB y increases upward; SVG y increases downward
        return round(off_y + (max_y - y_mil) * scale, 2)

    def sw(width_mm: float) -> float:
        return round(max((width_mm / MIL_TO_MM) * scale, 1.2), 2)

    out: List[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width_px} {height_px}" width="{width_px}" height="{height_px}">',
        "<style>",
        "  .bg { fill: #0d1117; }",
        "  .panel { fill: #161b22; stroke: #30363d; stroke-width: 1; }",
        "  .title { fill: #f0f6fc; font: 700 18px -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; }",
        "  .sub { fill: #8b949e; font: 400 12px -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; }",
        "  .legend { fill: #c9d1d9; font: 500 11px -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; }",
        "  .tag { fill: #f0f6fc; font: 700 11px ui-monospace, SFMono-Regular, monospace; }",
        "</style>",
        f'<rect class="bg" x="0" y="0" width="{width_px}" height="{height_px}" rx="10"/>',
        f'<rect class="panel" x="12" y="{header_h}" width="{width_px - 24}" height="{height_px - header_h - footer_h}" rx="8"/>',
        f'<text class="title" x="20" y="28">{_esc(title)}</text>',
        f'<text class="sub" x="20" y="48">{_esc(subtitle)}</text>',
        f'<clipPath id="boardClip"><rect x="14" y="{header_h + 2}" width="{width_px - 28}" height="{height_px - header_h - footer_h - 4}" rx="6"/></clipPath>',
        '<g clip-path="url(#boardClip)">',
    ]

    # 1. Draw pads
    for p in pads:
        if not (min_x - 80 <= p.world_x_mil <= max_x + 80 and min_y - 80 <= p.world_y_mil <= max_y + 80):
            continue
        r_px = round(max((p.radius_mm / MIL_TO_MM) * scale, 2.0), 2)
        color = "#d29922" if p.layer_id == 12 else ("#58a6ff" if p.layer_id == 2 else "#f78166")
        out.append(
            f'<circle cx="{tx(p.world_x_mil)}" cy="{ty(p.world_y_mil)}" r="{r_px}" '
            f'fill="{color}" fill-opacity="0.38" stroke="{color}" stroke-width="0.8"/>'
        )

    # 2. Draw base copper tracks (bottom first, then top, then locked, then neighbors, then highlighted ECO targets)
    def _track_layer_color(tr: TrackSegment) -> Tuple[str, float]:
        if tr.record_id in hl_tracks or tr.scoped_id in hl_tracks:
            return ("#3fb950", 1.0)
        if tr.record_id in nb_tracks or tr.scoped_id in nb_tracks:
            return ("#ff7b72", 0.95)
        if tr.locked or tr.net_name in lk_nets:
            return ("#39c5cf", 0.95)
        if tr.layer_id == 1:
            return ("#e34c26", 0.58)
        if tr.layer_id == 2:
            return ("#3b82f6", 0.55)
        return ("#a371f7", 0.48)

    ordered_tracks = sorted(
        tracks,
        key=lambda t: (
            2 if (t.record_id in hl_tracks or t.scoped_id in hl_tracks) else (
                1 if (t.record_id in nb_tracks or t.scoped_id in nb_tracks or t.locked or t.net_name in lk_nets) else 0
            ),
            t.layer_id,
        ),
    )

    for tr in ordered_tracks:
        color, alpha = _track_layer_color(tr)
        is_hl = tr.record_id in hl_tracks or tr.scoped_id in hl_tracks
        stroke_w = max(sw(tr.width_mm), 3.2 if is_hl else 1.2)
        out.append(
            f'<line x1="{tx(tr.start_x)}" y1="{ty(tr.start_y)}" '
            f'x2="{tx(tr.end_x)}" y2="{ty(tr.end_y)}" '
            f'stroke="{color}" stroke-opacity="{alpha}" stroke-width="{stroke_w}" stroke-linecap="round"/>'
        )
        if is_hl:
            mx = round((tx(tr.start_x) + tx(tr.end_x)) / 2.0, 2)
            my = round((ty(tr.start_y) + ty(tr.end_y)) / 2.0, 2)
            out.append(
                f'<circle cx="{mx}" cy="{my}" r="14" fill="none" stroke="#3fb950" stroke-width="2" stroke-dasharray="4 3"/>'
            )
            out.append(
                f'<text class="tag" x="{mx + 18}" y="{my + 4}">{_esc(tr.record_id)} ({_esc(tr.net_name)} {tr.width_mm:.3f}mm)</text>'
            )

    # 3. Draw vias
    for v in vias:
        if not (min_x - 40 <= v.x <= max_x + 40 and min_y - 40 <= v.y <= max_y + 40):
            continue
        r_out = round(max((v.diameter_mm / 2.0 / MIL_TO_MM) * scale, 2.2), 2)
        r_in = round(max((v.hole_mm / 2.0 / MIL_TO_MM) * scale, 1.0), 2)
        out.append(f'<circle cx="{tx(v.x)}" cy="{ty(v.y)}" r="{r_out}" fill="#d29922" fill-opacity="0.85"/>')
        out.append(f'<circle cx="{tx(v.x)}" cy="{ty(v.y)}" r="{r_in}" fill="#0d1117"/>')

    out.append("</g>")

    # Footer legend
    ly = height_px - 14
    legend_items = [
        ("#e34c26", "Top Cu (L1)"),
        ("#3b82f6", "Bottom Cu (L2)"),
        ("#d29922", "Via / THT Pad"),
        ("#39c5cf", "Locked Net"),
        ("#3fb950", "ECO Modified Target"),
    ]
    lx = 20
    for col, label in legend_items:
        out.append(f'<circle cx="{lx}" cy="{ly - 4}" r="4.5" fill="{col}"/>')
        out.append(f'<text class="legend" x="{lx + 10}" y="{ly}">{_esc(label)}</text>')
        lx += 135
    out.append(
        f'<text class="sub" x="{width_px - 220}" y="{ly}">'
        f'Tracks: {len(tracks)} · Vias: {len(vias)} · Pads: {len(pads)}</text>'
    )
    out.append("</svg>\n")
    return "\n".join(out)


def render_self_repair_comparison_svg(
    initial_width_mm: float = 0.0711,
    round1_width_mm: float = 0.127,
    round1_clearance_mm: float = 0.0838,
    round2_width_mm: float = 0.112,
    round2_clearance_mm: float = 0.0913,
    neighbor_width_mm: float = 0.1016,
    pitch_mm: float = 0.1981,
    limit_mm: float = 0.090,
) -> str:
    """Render a 3-panel visual comparison of the Crowded-Neighbor Clearance Self-Repair Loop."""
    w, h = 980, 340
    panels = [
        (
            "Before ECO (DFM Violation)",
            f"SPI_CLK = {initial_width_mm:.4f}mm < {limit_mm:.3f}mm",
            "ERROR: JLC-DFM-TRACE-WIDTH",
            "#f85149",
            initial_width_mm,
            round(pitch_mm - (initial_width_mm + neighbor_width_mm) / 2.0, 4),
            "#f0883e",
        ),
        (
            "Round 1: Naive Widen → ROLLED_BACK",
            f"SPI_CLK = {round1_width_mm:.3f}mm | Clr = {round1_clearance_mm:.4f}mm < {limit_mm:.3f}mm",
            "BLOCKED: [CLEARANCE_REGRESSION] vs I2C_SDA",
            "#ff7b72",
            round1_width_mm,
            round1_clearance_mm,
            "#f85149",
        ),
        (
            "Round 2: Self-Repaired → APPLIED",
            f"SPI_CLK = {round2_width_mm:.3f}mm | Clr = {round2_clearance_mm:.4f}mm >= {limit_mm:.3f}mm",
            "PASS: 0 DFM · 0 Clearance · USB Locked OK",
            "#3fb950",
            round2_width_mm,
            round2_clearance_mm,
            "#3fb950",
        ),
    ]

    px_per_mm = 320.0
    out: List[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}">',
        "<style>",
        "  .bg { fill: #0d1117; }",
        "  .card { fill: #161b22; stroke: #30363d; stroke-width: 1.2; }",
        "  .h1 { fill: #f0f6fc; font: 700 17px -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; }",
        "  .sub { fill: #8b949e; font: 400 12px -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; }",
        "  .ctitle { fill: #f0f6fc; font: 700 13px -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; }",
        "  .mono { fill: #c9d1d9; font: 500 11px ui-monospace, SFMono-Regular, monospace; }",
        "  .badge { font: 700 11px ui-monospace, SFMono-Regular, monospace; }",
        "</style>",
        f'<rect class="bg" x="0" y="0" width="{w}" height="{h}" rx="10"/>',
        '<text class="h1" x="20" y="30">JLC-ECO-Agent Closed-Loop Self-Repair: Local Copper Clearance Geometry</text>',
        f'<text class="sub" x="20" y="49">JLCPCB 4L Standard Process (Min Width &amp; Clearance = {limit_mm:.3f}mm) · Center Pitch = {pitch_mm:.4f}mm · Neighbor I2C_SDA = {neighbor_width_mm:.4f}mm</text>',
    ]

    card_w = 304
    gap = 16
    start_x = 18
    top_y = 66
    card_h = 256

    for idx, (ctitle, metrics, status_txt, status_col, spi_w, clr_mm, spi_col) in enumerate(panels):
        cx = start_x + idx * (card_w + gap)
        out.append(f'<rect class="card" x="{cx}" y="{top_y}" width="{card_w}" height="{card_h}" rx="8"/>')
        out.append(f'<text class="ctitle" x="{cx + 14}" y="{top_y + 24}">{_esc(ctitle)}</text>')
        out.append(f'<text class="mono" x="{cx + 14}" y="{top_y + 43}">{_esc(metrics)}</text>')

        # Draw cross-section copper tracks (scaled to px_per_mm)
        y_spi = top_y + 115
        y_i2c = y_spi + pitch_mm * px_per_mm
        h_spi = spi_w * px_per_mm
        h_i2c = neighbor_width_mm * px_per_mm

        # Locked USB_DP reference strip at top
        out.append(f'<rect x="{cx + 22}" y="{top_y + 62}" width="{card_w - 44}" height="12" rx="3" fill="#39c5cf" fill-opacity="0.75"/>')
        out.append(f'<text class="mono" x="{cx + 28}" y="{top_y + 72}" fill="#0d1117">USB_DP (LOCKED 0.127mm)</text>')

        # SPI_CLK trace
        out.append(
            f'<rect x="{cx + 22}" y="{y_spi - h_spi / 2:.1f}" width="{card_w - 44}" height="{h_spi:.1f}" rx="4" '
            f'fill="{spi_col}" fill-opacity="0.88"/>'
        )
        out.append(f'<text class="mono" x="{cx + 28}" y="{y_spi + 4:.1f}">SPI_CLK ({spi_w:.3f}mm)</text>')

        # Clearance gap highlight bar
        gap_top = y_spi + h_spi / 2.0
        gap_bot = y_i2c - h_i2c / 2.0
        gap_h = max(gap_bot - gap_top, 2.0)
        gap_col = "#3fb950" if clr_mm >= limit_mm else "#f85149"
        out.append(
            f'<rect x="{cx + 110}" y="{gap_top:.1f}" width="84" height="{gap_h:.1f}" '
            f'fill="{gap_col}" fill-opacity="0.22" stroke="{gap_col}" stroke-dasharray="3 2"/>'
        )
        out.append(
            f'<text class="badge" x="{cx + 116}" y="{gap_top + gap_h / 2 + 4:.1f}" fill="{gap_col}">'
            f'clr {clr_mm:.4f}mm</text>'
        )

        # Adjacent I2C_SDA trace
        out.append(
            f'<rect x="{cx + 22}" y="{y_i2c - h_i2c / 2:.1f}" width="{card_w - 44}" height="{h_i2c:.1f}" rx="4" '
            f'fill="#58a6ff" fill-opacity="0.80"/>'
        )
        out.append(f'<text class="mono" x="{cx + 28}" y="{y_i2c + 4:.1f}">I2C_SDA ({neighbor_width_mm:.3f}mm)</text>')

        # Status badge at bottom
        out.append(
            f'<rect x="{cx + 14}" y="{top_y + card_h - 36}" width="{card_w - 28}" height="24" rx="5" '
            f'fill="{status_col}" fill-opacity="0.16" stroke="{status_col}"/>'
        )
        out.append(
            f'<text class="badge" x="{cx + 22}" y="{top_y + card_h - 20}" fill="{status_col}">{_esc(status_txt)}</text>'
        )

    out.append("</svg>\n")
    return "\n".join(out)
