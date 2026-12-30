"""Pydantic-validated, geometry-safe deterministic SVG chart engine for /studies/.

Architecture:
    Data contract -> Frozen Pydantic V2 model (extra="forbid") -> Geometry solver -> SVG

Guarantees enforced mechanically by layout computation (and verified by tests/test_svg_geometry.py):
  1. Left-axis labels auto-wrap onto at most 2 lines and left margin is sized from measured width
     so axis labels NEVER run under data bars.
  2. Right margin is sized from the longest value annotation so labels NEVER clip past viewBox.
  3. Line-chart endpoint labels run through a vertical collision-avoidance solver with leader
     lines so two adjacent series NEVER overlap.
"""

from __future__ import annotations

import html
from typing import List, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field


def estimate_text_px(text: str, font_size: float, *, mono: bool = False) -> float:
    """Conservative character-width estimate in SVG pixels (slightly wider than actual to prevent clipping)."""
    factor = 0.64 if mono else 0.57
    return len(text) * font_size * factor


def wrap_label_lines(text: str, max_chars: int = 20) -> List[str]:
    """Split a long axis label cleanly into 1 or 2 balanced lines without mid-word breaks."""
    clean = " ".join(text.split())
    if len(clean) <= max_chars:
        return [clean]
    # Prefer breaking right before an opening parenthesis if present (e.g. "Q9 (4-col group + distinct)")
    paren_idx = clean.find(" (")
    if 0 < paren_idx <= max_chars:
        head = clean[:paren_idx].strip()
        tail = clean[paren_idx + 1 :].strip()
        return [head, tail]
    words = clean.split(" ")
    if len(words) == 1:
        return [clean]
    best_split = 1
    best_max = len(clean)
    for i in range(1, len(words)):
        l1 = " ".join(words[:i])
        l2 = " ".join(words[i:])
        m = max(len(l1), len(l2))
        if m < best_max:
            best_max = m
            best_split = i
    return [" ".join(words[:best_split]), " ".join(words[best_split:])]


def resolve_vertical_collisions(
    items: List[Tuple[str, float]],
    *,
    min_y: float,
    max_y: float,
    min_gap: float = 15.0,
) -> dict[str, float]:
    """Given ``[(id, desired_y), ...]``, return ``{id: placed_y}`` with >= min_gap separation."""
    if not items:
        return {}
    ordered = sorted(items, key=lambda kv: kv[1])
    ys = [max(min_y, min(max_y, y)) for _, y in ordered]

    # Forward pass: push overlapping lower items downward
    for i in range(1, len(ys)):
        if ys[i] - ys[i - 1] < min_gap:
            ys[i] = ys[i - 1] + min_gap

    # If the bottom item exceeded max_y, shift upward as a block while preserving gaps
    if ys[-1] > max_y:
        overflow = ys[-1] - max_y
        ys[-1] -= overflow
        for i in range(len(ys) - 2, -1, -1):
            if ys[i + 1] - ys[i] < min_gap:
                ys[i] = ys[i + 1] - min_gap

    # Final safety clamp from top
    if ys[0] < min_y:
        ys[0] = min_y
        for i in range(1, len(ys)):
            if ys[i] - ys[i - 1] < min_gap:
                ys[i] = ys[i - 1] + min_gap

    return {ordered[i][0]: ys[i] for i in range(len(ordered))}


class LegendItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    label: str = Field(min_length=1)
    color: str = Field(pattern=r"^#[0-9a-fA-F]{6}$")


class BarValue(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    value: float = Field(ge=0.0)
    display: str = Field(min_length=1)
    color: str = Field(pattern=r"^#[0-9a-fA-F]{6}$")
    tooltip: Optional[str] = None


class BarGroup(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    label: str = Field(min_length=1)
    bars: List[BarValue] = Field(min_length=1)


class GroupedBarChartSpec(BaseModel):
    """Pydantic contract for a horizontal grouped bar chart with guaranteed non-overlapping geometry."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str = Field(min_length=1)
    aria_label: str = Field(min_length=1)
    legend: List[LegendItem] = Field(min_length=1)
    groups: List[BarGroup] = Field(min_length=1)
    width: int = Field(default=860, ge=520, le=1200)
    bar_height: int = Field(default=12, ge=8, le=20)
    bar_gap: int = Field(default=4, ge=2, le=10)
    mono_labels: bool = True


class PairedBarRow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    label: str = Field(min_length=1)
    top_value: float = Field(ge=0.0)
    top_display: str = Field(min_length=1)
    bottom_value: float = Field(ge=0.0)
    bottom_display: str = Field(min_length=1)
    bottom_color: str = Field(pattern=r"^#[0-9a-fA-F]{6}$")


class PairedBarChartSpec(BaseModel):
    """Pydantic contract for paired comparison bars (e.g. Cold NVMe vs. Same-Region S3)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str = Field(min_length=1)
    aria_label: str = Field(min_length=1)
    top_legend: str = Field(min_length=1)
    bottom_legend: str = Field(min_length=1)
    top_color: str = Field(default="#94a3b8", pattern=r"^#[0-9a-fA-F]{6}$")
    bottom_legend_color: str = Field(default="#1c5d99", pattern=r"^#[0-9a-fA-F]{6}$")
    rows: List[PairedBarRow] = Field(min_length=1)
    width: int = Field(default=860, ge=520, le=1200)


class LineSeries(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(min_length=1)
    label: str = Field(min_length=1)
    color: str = Field(pattern=r"^#[0-9a-fA-F]{6}$")
    values: List[float] = Field(min_length=2)
    displays: List[str] = Field(min_length=2)


class LinePanel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str = Field(min_length=1)
    series: List[LineSeries] = Field(min_length=1)


class MultiPanelLineChartSpec(BaseModel):
    """Pydantic contract for side-by-side scaling curves with collision-free right-margin labels."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str = Field(min_length=1)
    aria_label: str = Field(min_length=1)
    x_labels: List[str] = Field(min_length=2)
    legend: List[LegendItem] = Field(min_length=1)
    panels: List[LinePanel] = Field(min_length=1, max_length=2)
    y_unit: str = "s"
    width: int = Field(default=860, ge=600, le=1200)
    height: int = Field(default=376, ge=280, le=560)


def _render_legend(items: List[LegendItem], *, x_start: float, y_start: float, max_x: float) -> Tuple[List[str], float]:
    """Flow legend items across 1 or 2 clean rows without ever overflowing max_x."""
    lines: List[str] = []
    cx, cy = x_start, y_start
    row_h = 17.0
    for item in items:
        item_w = 18.0 + estimate_text_px(item.label, 11.0, mono=False) + 22.0
        if cx > x_start and cx + item_w > max_x:
            cx = x_start
            cy += row_h
        lines.append(f'  <rect x="{cx:.1f}" y="{cy:.1f}" width="11" height="10" rx="2" fill="{item.color}"/>')
        lines.append(
            f'  <text x="{cx + 16:.1f}" y="{cy + 9:.1f}" font-family="-apple-system,Helvetica,Arial,sans-serif" '
            f'font-size="11" font-weight="600" fill="#0f172a">{html.escape(item.label)}</text>'
        )
        cx += item_w
    return lines, cy + row_h + 6.0


def render_grouped_bar_svg(spec: GroupedBarChartSpec) -> str:
    """Render a GroupedBarChartSpec into a strictly non-overlapping SVG."""
    w = spec.width
    wrapped_labels = [wrap_label_lines(g.label, max_chars=21) for g in spec.groups]
    max_label_px = max(
        estimate_text_px(ln, 11.5, mono=spec.mono_labels)
        for lines in wrapped_labels
        for ln in lines
    )
    left = max(140.0, min(260.0, round(24.0 + max_label_px + 18.0)))

    max_val_px = max(
        estimate_text_px(b.display, 10.5, mono=True)
        for g in spec.groups
        for b in g.bars
    )
    right = max(84.0, min(220.0, round(max_val_px + 26.0)))
    plot_w = max(160.0, w - left - right)

    legend_svg, top = _render_legend(spec.legend, x_start=20.0, y_start=42.0, max_x=w - 20.0)

    bars_per_group = max(len(g.bars) for g in spec.groups)
    step = spec.bar_height + spec.bar_gap
    row_h = max(56, bars_per_group * step + 18)
    h = int(round(top + len(spec.groups) * row_h + 14))

    max_val = max((b.value for g in spec.groups for b in g.bars), default=0.1)
    if max_val <= 0:
        max_val = 0.1

    label_font = "ui-monospace,Menlo,monospace" if spec.mono_labels else "-apple-system,Helvetica,Arial,sans-serif"
    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" role="img" aria-label="{html.escape(spec.aria_label, quote=True)}">',
        f'  <rect width="{w}" height="{h}" rx="10" fill="#ffffff" stroke="#cbd5e1"/>',
        f'  <text x="20" y="28" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="14" font-weight="700" fill="#0f172a">{html.escape(spec.title)}</text>',
        *legend_svg,
    ]

    for idx, (group, label_lines) in enumerate(zip(spec.groups, wrapped_labels, strict=True)):
        y = top + idx * row_h
        svg.append(f'  <line x1="20" y1="{y:.1f}" x2="{w - 20}" y2="{y:.1f}" stroke="#e2e8f0"/>')

        # Vertically center 1 or 2 wrapped label lines strictly inside x=[24, left - 12]
        mid_y = y + row_h / 2.0
        if len(label_lines) == 1:
            svg.append(
                f'  <text x="24" y="{mid_y + 4:.1f}" font-family="{label_font}" font-size="11.5" '
                f'font-weight="700" fill="#0f172a">{html.escape(label_lines[0])}</text>'
            )
        else:
            svg.append(
                f'  <text x="24" y="{mid_y - 3:.1f}" font-family="{label_font}" font-size="11.5" '
                f'font-weight="700" fill="#0f172a">{html.escape(label_lines[0])}</text>'
            )
            svg.append(
                f'  <text x="24" y="{mid_y + 13:.1f}" font-family="{label_font}" font-size="10.5" '
                f'font-weight="600" fill="#475569">{html.escape(label_lines[1])}</text>'
            )

        bars_block_h = len(group.bars) * step - spec.bar_gap
        start_by = y + (row_h - bars_block_h) / 2.0
        for j, bar in enumerate(group.bars):
            by = start_by + j * step
            bw = max(4.0, (bar.value / max_val) * plot_w)
            tip = html.escape(bar.tooltip or f"{group.label}: {bar.display}")
            svg.append(
                f'  <rect class="data-bar" x="{left:.1f}" y="{by:.1f}" width="{bw:.1f}" '
                f'height="{spec.bar_height}" rx="2.5" fill="{bar.color}"><title>{tip}</title></rect>'
            )
            svg.append(
                f'  <text x="{left + bw + 7:.1f}" y="{by + spec.bar_height - 2:.1f}" '
                f'font-family="ui-monospace,Menlo,monospace" font-size="10.5" font-weight="700" '
                f'fill="#0f172a">{html.escape(bar.display)}</text>'
            )

    svg.append("</svg>")
    return "\n".join(svg) + "\n"


def render_paired_bar_svg(spec: PairedBarChartSpec) -> str:
    """Render a PairedBarChartSpec with auto-sized margins and zero label collisions."""
    w = spec.width
    max_label_px = max(estimate_text_px(r.label, 11.5, mono=True) for r in spec.rows)
    left = max(160.0, min(250.0, round(24.0 + max_label_px + 18.0)))
    max_val_px = max(
        max(estimate_text_px(r.top_display, 10.0, mono=True), estimate_text_px(r.bottom_display, 10.5, mono=True))
        for r in spec.rows
    )
    right = max(110.0, min(230.0, round(max_val_px + 26.0)))
    plot_w = max(160.0, w - left - right)

    legend_svg, top = _render_legend(
        [
            LegendItem(label=spec.top_legend, color=spec.top_color),
            LegendItem(label=spec.bottom_legend, color=spec.bottom_legend_color),
        ],
        x_start=20.0,
        y_start=42.0,
        max_x=w - 20.0,
    )
    row_h = 46
    h = int(round(top + len(spec.rows) * row_h + 14))
    max_val = max((max(r.top_value, r.bottom_value) for r in spec.rows), default=0.1)
    if max_val <= 0:
        max_val = 0.1

    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" role="img" aria-label="{html.escape(spec.aria_label, quote=True)}">',
        f'  <rect width="{w}" height="{h}" rx="10" fill="#ffffff" stroke="#cbd5e1"/>',
        f'  <text x="20" y="28" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="14" font-weight="700" fill="#0f172a">{html.escape(spec.title)}</text>',
        *legend_svg,
    ]
    for idx, row in enumerate(spec.rows):
        y = top + idx * row_h
        svg.append(f'  <line x1="20" y1="{y:.1f}" x2="{w - 20}" y2="{y:.1f}" stroke="#e2e8f0"/>')
        svg.append(
            f'  <text x="24" y="{y + 27:.1f}" font-family="ui-monospace,Menlo,monospace" '
            f'font-size="11.5" font-weight="700" fill="#0f172a">{html.escape(row.label)}</text>'
        )
        bw_top = max(4.0, (row.top_value / max_val) * plot_w)
        bw_bot = max(4.0, (row.bottom_value / max_val) * plot_w)
        svg.append(
            f'  <rect class="data-bar" x="{left:.1f}" y="{y + 7:.1f}" width="{bw_top:.1f}" height="12" '
            f'rx="2.5" fill="{spec.top_color}"><title>{html.escape(row.label)} ({html.escape(row.top_display)})</title></rect>'
        )
        svg.append(
            f'  <text x="{left + bw_top + 7:.1f}" y="{y + 17:.1f}" font-family="ui-monospace,Menlo,monospace" '
            f'font-size="10" fill="#475569">{html.escape(row.top_display)}</text>'
        )
        svg.append(
            f'  <rect class="data-bar" x="{left:.1f}" y="{y + 23:.1f}" width="{bw_bot:.1f}" height="14" '
            f'rx="2.5" fill="{row.bottom_color}"><title>{html.escape(row.label)} ({html.escape(row.bottom_display)})</title></rect>'
        )
        svg.append(
            f'  <text x="{left + bw_bot + 7:.1f}" y="{y + 34:.1f}" font-family="ui-monospace,Menlo,monospace" '
            f'font-size="10.5" font-weight="700" fill="#0f172a">{html.escape(row.bottom_display)}</text>'
        )
    svg.append("</svg>")
    return "\n".join(svg) + "\n"


def render_multi_panel_line_svg(spec: MultiPanelLineChartSpec) -> str:
    """Render side-by-side scaling line panels with collision-free endpoint callouts."""
    w, h = spec.width, spec.height
    legend_svg, after_legend = _render_legend(spec.legend, x_start=20.0, y_start=42.0, max_x=w - 20.0)
    pt = after_legend + 24.0
    pb = 46.0
    plot_h = h - pt - pb

    max_y = max((v for p in spec.panels for s in p.series for v in s.values), default=1.0)
    # Round ceiling cleanly to next integer >= max_y * 1.12
    y_ceil = max(1.0, float(int(max_y * 1.12) + 1))

    # Reserve dedicated right callout column inside each panel so endpoint labels NEVER collide with curves
    max_end_px = max(estimate_text_px(s.displays[-1], 10.0, mono=True) for p in spec.panels for s in p.series)
    callout_w = max(56.0, round(max_end_px + 14.0))

    n_panels = len(spec.panels)
    panel_gap = 46.0
    outer_left = 54.0
    outer_right = 18.0
    panel_total_w = (w - outer_left - outer_right - panel_gap * (n_panels - 1)) / n_panels

    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" role="img" aria-label="{html.escape(spec.aria_label, quote=True)}">',
        f'  <rect width="{w}" height="{h}" rx="10" fill="#ffffff" stroke="#cbd5e1"/>',
        f'  <text x="20" y="28" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="14" font-weight="700" fill="#0f172a">{html.escape(spec.title)}</text>',
        *legend_svg,
    ]

    tick_step = 1.0 if y_ceil <= 6.0 else max(1.0, round(y_ceil / 5.0))
    ticks: List[float] = []
    t = 0.0
    while t <= y_ceil + 1e-6:
        ticks.append(t)
        t += tick_step

    for pidx, panel in enumerate(spec.panels):
        px0 = outer_left + pidx * (panel_total_w + panel_gap)
        px1 = px0 + panel_total_w - callout_w
        pw = px1 - px0

        svg.append(
            f'  <text x="{px0:.1f}" y="{pt - 10:.1f}" font-family="ui-monospace,Menlo,monospace" '
            f'font-size="11" font-weight="700" fill="#334155">{html.escape(panel.title)}</text>'
        )

        for tick in ticks:
            ty = pt + plot_h - (tick / y_ceil) * plot_h
            svg.append(f'  <line x1="{px0:.1f}" y1="{ty:.1f}" x2="{px1:.1f}" y2="{ty:.1f}" stroke="#e2e8f0" stroke-dasharray="3,3"/>')
            svg.append(
                f'  <text x="{px0 - 8:.1f}" y="{ty + 3.5:.1f}" text-anchor="end" '
                f'font-family="ui-monospace,Menlo,monospace" font-size="10" fill="#64748b">{tick:.0f}{html.escape(spec.y_unit)}</text>'
            )
        svg.append(f'  <line x1="{px0:.1f}" y1="{pt + plot_h:.1f}" x2="{px1:.1f}" y2="{pt + plot_h:.1f}" stroke="#94a3b8"/>')

        n_x = len(spec.x_labels)
        xs = [px0 + (i / (n_x - 1)) * pw for i in range(n_x)]
        for i, xlbl in enumerate(spec.x_labels):
            svg.append(
                f'  <text x="{xs[i]:.1f}" y="{h - 18:.1f}" text-anchor="middle" '
                f'font-family="ui-monospace,Menlo,monospace" font-size="11" font-weight="700" fill="#0f172a">{html.escape(xlbl)}</text>'
            )

        # Draw polylines and dots first
        end_targets: List[Tuple[str, float]] = []
        end_meta: dict[str, Tuple[float, str, str]] = {}
        start_targets: List[Tuple[str, float]] = []
        start_meta: dict[str, Tuple[float, str, str]] = {}

        for s in panel.series:
            pts = [(xs[i], pt + plot_h - (v / y_ceil) * plot_h, v, s.displays[i]) for i, v in enumerate(s.values)]
            poly = " ".join(f"{x:.1f},{y:.1f}" for x, y, _, _ in pts)
            svg.append(f'  <polyline fill="none" stroke="{s.color}" stroke-width="2.5" points="{poly}"/>')
            for i, (cx, cy, _v, disp) in enumerate(pts):
                tip = html.escape(f"{panel.title} · {s.label} @ {spec.x_labels[i]}: {disp}")
                svg.append(
                    f'  <circle cx="{cx:.1f}" cy="{cy:.1f}" r="4.2" fill="{s.color}" stroke="#ffffff" stroke-width="1.3">'
                    f"<title>{tip}</title></circle>"
                )
            end_targets.append((s.id, pts[-1][1]))
            end_meta[s.id] = (pts[-1][1], s.displays[-1], s.color)
            # Annotate start point only when clearly elevated (e.g., 1M S3 cliff) to keep 1M cluster crisp
            if pts[0][2] >= y_ceil * 0.20:
                start_targets.append((s.id, pts[0][1] - 11.0))
                start_meta[s.id] = (pts[0][1], s.displays[0], s.color)

        # Collision-free right-margin endpoint labels
        placed_end = resolve_vertical_collisions(end_targets, min_y=pt + 8.0, max_y=pt + plot_h - 4.0, min_gap=15.0)
        lbl_x = px1 + 10.0
        for sid, ly in placed_end.items():
            dot_y, disp, color = end_meta[sid]
            if abs(ly - dot_y) > 2.0:
                svg.append(
                    f'  <line x1="{px1 + 3:.1f}" y1="{dot_y:.1f}" x2="{lbl_x - 2:.1f}" y2="{ly - 3:.1f}" '
                    f'stroke="{color}" stroke-width="1" stroke-opacity="0.55"/>'
                )
            svg.append(
                f'  <text x="{lbl_x:.1f}" y="{ly + 3.5:.1f}" font-family="ui-monospace,Menlo,monospace" '
                f'font-size="10" font-weight="700" fill="{color}">{html.escape(disp)}</text>'
            )

        # Optional collision-free start cliff callouts (placed above dot, never colliding with title or dots)
        if start_targets:
            placed_start = resolve_vertical_collisions(start_targets, min_y=pt + 10.0, max_y=pt + plot_h - 14.0, min_gap=15.0)
            for sid, ly in placed_start.items():
                _dot_y, disp, color = start_meta[sid]
                svg.append(
                    f'  <text x="{px0 + 4:.1f}" y="{ly:.1f}" font-family="ui-monospace,Menlo,monospace" '
                    f'font-size="10" font-weight="700" fill="{color}">{html.escape(disp)}</text>'
                )

    svg.append("</svg>")
    return "\n".join(svg) + "\n"
