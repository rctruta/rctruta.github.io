"""Mechanical geometry verification gate for Pydantic-generated study SVGs.

Asserts zero text-vs-text collisions, zero label-vs-bar overlaps, zero viewBox
overflows, and strict Pydantic schema rejection on invalid chart specs.
"""

from __future__ import annotations

import unittest
import xml.etree.ElementTree as ET

from pydantic import ValidationError

from . import ROOT
from svg_charts import (
    BarGroup,
    BarValue,
    GroupedBarChartSpec,
    LegendItem,
    estimate_text_px,
    resolve_vertical_collisions,
)

SVG_NS = "{http://www.w3.org/2000/svg}"

# Charts rendered via tools/svg_charts.py (every new study chart goes through this gate)
MANAGED_SVGS = [
    ROOT / "studies" / "bluesky-row-group-scaling" / "figures" / "bluesky_rg_scaling.svg",
    ROOT / "studies" / "bluesky-row-group-scaling" / "figures" / "bluesky_rss_tax.svg",
    ROOT / "studies" / "clickbench-parquet-vs-lance" / "figures" / "clickbench_s3_rg_cliff.svg",
    ROOT / "studies" / "clickbench-parquet-vs-lance" / "figures" / "clickbench_q23_engine_gap.svg",
    ROOT / "studies" / "sqlbenchdag-manual" / "figures" / "sqlbenchdag_pipeline.svg",
    ROOT / "studies" / "sqlbenchdag-manual" / "figures" / "sqlbenchdag_capsule_contract.svg",
]


def _text_bbox(el: ET.Element) -> tuple[float, float, float, float, str]:
    text = (el.text or "").strip()
    x = float(el.attrib.get("x", "0"))
    y = float(el.attrib.get("y", "0"))
    fs = float(el.attrib.get("font-size", "11"))
    ff = el.attrib.get("font-family", "")
    mono = "mono" in ff.lower() or "menlo" in ff.lower()
    w = estimate_text_px(text, fs, mono=mono)
    anchor = el.attrib.get("text-anchor", "start")
    if anchor == "middle":
        x0, x1 = x - w / 2.0, x + w / 2.0
    elif anchor == "end":
        x0, x1 = x - w, x
    else:
        x0, x1 = x, x + w
    # SVG text baseline is at y; ascent ~0.82*fs, descent ~0.18*fs
    return (x0, y - fs * 0.82, x1, y + fs * 0.18, text)


def _boxes_overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float], pad: float = 0.0) -> bool:
    return not (a[2] + pad <= b[0] or b[2] + pad <= a[0] or a[3] + pad <= b[1] or b[3] + pad <= a[1])


class TestSvgChartEngineAndGeometry(unittest.TestCase):
    def test_pydantic_chart_spec_forbids_extra_fields_and_bad_colors(self) -> None:
        with self.assertRaises(ValidationError):
            GroupedBarChartSpec(
                title="Test",
                aria_label="Test",
                legend=[LegendItem(label="A", color="#1c5d99")],
                groups=[BarGroup(label="G1", bars=[BarValue(value=1.0, display="1.0 s", color="#1c5d99")])],
                bogus_field=True,
            )
        with self.assertRaises(ValidationError):
            LegendItem(label="Bad", color="red")

    def test_collision_solver_enforces_minimum_gap(self) -> None:
        placed = resolve_vertical_collisions(
            [("a", 120.0), ("b", 121.0), ("c", 122.0)],
            min_y=80.0,
            max_y=300.0,
            min_gap=15.0,
        )
        ys = sorted(placed.values())
        self.assertGreaterEqual(ys[1] - ys[0], 14.9)
        self.assertGreaterEqual(ys[2] - ys[1], 14.9)

    def test_all_managed_svgs_have_zero_collisions_and_zero_clipping(self) -> None:
        for svg_path in MANAGED_SVGS:
            self.assertTrue(svg_path.is_file(), f"Missing generated SVG: {svg_path}")
            tree = ET.parse(svg_path)  # noqa: S314 - parsing repo-generated static SVGs
            root = tree.getroot()
            vb = [float(v) for v in root.attrib["viewBox"].split()]
            vb_w, vb_h = vb[2], vb[3]

            texts = []
            for el in root.iter(f"{SVG_NS}text"):
                if (el.text or "").strip():
                    texts.append(_text_bbox(el))

            bars = []
            for el in root.iter(f"{SVG_NS}rect"):
                if el.attrib.get("class") == "data-bar":
                    rx = float(el.attrib["x"])
                    ry = float(el.attrib["y"])
                    rw = float(el.attrib["width"])
                    rh = float(el.attrib["height"])
                    bars.append((rx, ry, rx + rw, ry + rh))

            # 1. Zero viewBox clipping
            for x0, y0, x1, y1, txt in texts:
                self.assertGreaterEqual(x0, 0.0, f"{svg_path.name}: text {txt!r} clips left ({x0:.1f})")
                self.assertLessEqual(x1, vb_w + 1.0, f"{svg_path.name}: text {txt!r} clips right ({x1:.1f} > {vb_w})")
                self.assertGreaterEqual(y0, 0.0, f"{svg_path.name}: text {txt!r} clips top ({y0:.1f})")
                self.assertLessEqual(y1, vb_h + 1.0, f"{svg_path.name}: text {txt!r} clips bottom ({y1:.1f} > {vb_h})")

            # 2. Zero text-vs-text collisions
            for i in range(len(texts)):
                for j in range(i + 1, len(texts)):
                    a, b = texts[i], texts[j]
                    self.assertFalse(
                        _boxes_overlap(a[:4], b[:4]),
                        f"{svg_path.name}: overlapping labels {a[4]!r} ({a[:4]}) and {b[4]!r} ({b[:4]})",
                    )

            # 3. Zero text-vs-bar collisions
            for tx0, ty0, tx1, ty1, txt in texts:
                for bx0, by0, bx1, by1 in bars:
                    self.assertFalse(
                        _boxes_overlap((tx0, ty0, tx1, ty1), (bx0, by0, bx1, by1)),
                        f"{svg_path.name}: label {txt!r} ({tx0:.1f}..{tx1:.1f}) runs into bar ({bx0:.1f}..{bx1:.1f})",
                    )


if __name__ == "__main__":
    unittest.main()
