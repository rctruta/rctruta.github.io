"""Build static interactive empirical study pages declaratively from data/studies/*.yaml and sealed CSVs."""

from __future__ import annotations

import csv
import hashlib
import html
import json
import os
import pathlib
import sys
from typing import Any

from jinja2 import Environment, FileSystemLoader

ROOT = pathlib.Path(__file__).resolve().parent.parent
TOOLS_DIR = ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from benchplot_schema import (  # noqa: E402
    BenchPlotCatalog,
    BenchPlotCube,
    CatalogEntry,
    ContextNote,
    CubeMeta,
    CubeRecord,
    DimensionSpec,
    MetricPoint,
    MetricSpec,
    SeriesSpec,
)
from config_loader import load_config  # noqa: E402
from contracts import ContractError, parse_yaml, read_document, schema_validate  # noqa: E402
from page import AUTHOR, SITE_IMAGE, SITE_URL, render_template, slug as slugify, when as fmt_month_year  # noqa: E402
from svg_charts import (  # noqa: E402
    BarGroup,
    BarValue,
    GroupedBarChartSpec,
    LegendItem,
    LinePanel,
    LineSeries,
    MultiPanelLineChartSpec,
    PairedBarChartSpec,
    PairedBarRow,
    render_grouped_bar_svg,
    render_multi_panel_line_svg,
    render_paired_bar_svg,
)

DATA_STUDIES_DIR = ROOT / "data" / "studies"
STUDIES_DIR = ROOT / "studies"
TEMPLATES_DIR = ROOT / "templates"

VARIANT_QUERIES = ["q1", "q2", "q3", "q4", "q5", "q6", "q7"]
VARIANT_QUERY_TITLES = {
    "q1": "Event counts by Bluesky collection (envelope field)",
    "q2": "Distinct users per collection for commit/create (COUNT DISTINCT cliff)",
    "q3": "Top 10 users by post count (filtered equality + group by)",
    "q4": "Hourly event histogram (timestamp arithmetic on envelope)",
    "q5": "Likes per target collection (deep nested field)",
    "q6": "Top reposted accounts (nested subject + high cardinality)",
    "q7": "Distinct likers per post (mixed COUNT DISTINCT + nested path)",
}
CODEC_ORDER = ["snappy", "zstd3", "uncompressed"]
RG_ORDER = ["rg16k", "rg64k", "rg128k", "rg256k", "rg1m"]
SHRED_ORDER = ["unshredded", "envelope", "sparse"]
QUACK_SCALES = ["tiny", "small", "medium", "large"]
QUACK_SCALE_LABELS = {"tiny": "1K", "small": "100K", "medium": "1M", "large": "10M"}
QUACK_SELECTIVITIES = [
    ("q_0_1_percent", "0.1%"),
    ("q_1_percent", "1%"),
    ("q_5_percent", "5%"),
    ("q_10_percent", "10%"),
    ("q_20_percent", "20%"),
    ("q_filler", "63.9% (filler)"),
]


def _safe_under(base_dir: pathlib.Path, rel_path: str) -> pathlib.Path:
    """Resolve rel_path strictly under base_dir using CodeQL-recognized realpath containment."""
    base_real = os.path.realpath(str(base_dir))
    target_real = os.path.realpath(os.path.join(base_real, rel_path))
    if not target_real.startswith(base_real + os.sep):
        raise ContractError(f"Path {rel_path!r} escapes {base_dir}")
    target = pathlib.Path(target_real)
    if not target.is_file():
        raise ContractError(f"Missing bundled study file: {target}")
    return target


def _safe_study_asset(study_dir: pathlib.Path, rel_src: str) -> pathlib.Path:
    """Resolve a study-relative asset (e.g. figures/... or ../../assets/...) strictly under repo ROOT."""
    root_real = os.path.realpath(str(ROOT))
    target_real = os.path.realpath(os.path.join(os.path.realpath(str(study_dir)), rel_src))
    if not target_real.startswith(root_real + os.sep):
        raise ContractError(f"Asset {rel_src!r} escapes repository root")
    target = pathlib.Path(target_real)
    if not target.is_file():
        raise ContractError(f"Missing study figure asset: {rel_src!r} (resolved {target})")
    return target


def _extract_query(asset: str) -> str:
    """Extract normalized query identifier from sqlbenchdag Asset name."""
    marker = "_benchmark_"
    if marker in asset:
        return asset.split(marker, 1)[1].lower()
    return asset.rsplit("_", 1)[-1].lower()


def _fmt_sec(val: float) -> str:
    if val < 1.0:
        return f"{val * 1000:.1f} ms"
    return f"{val:.2f} s"


def _fmt_value(val: float, fmt: str) -> str:
    if fmt == "sec":
        return _fmt_sec(val)
    if fmt == "ms":
        return f"{val * 1000:.1f} ms"
    if fmt == "raw_ms2":
        return f"{val:.2f} ms"
    if fmt == "sec3":
        return f"{val:.3f} s"
    if fmt == "mult":
        return f"{val:.2f}×"
    if fmt == "mult1":
        return f"{val:.1f}×"
    if fmt == "mult0":
        return f"{val:.0f}×"
    if fmt == "mib":
        return f"{val / (1024 * 1024):.1f} MiB"
    if fmt == "mib_raw":
        return f"{val:,.1f} MiB"
    if fmt == "mb":
        return f"{val / 1_000_000:.2f} MB"
    if fmt == "mb_raw":
        return f"{val:,.0f} MB"
    if fmt == "kib":
        return f"{val / 1024:.1f} KiB"
    if fmt == "int":
        return f"{int(round(val)):,}"
    if fmt == "pct1":
        return f"{val:.1f}%"
    raise ContractError(f"Unsupported metric format {fmt!r}")


def _load_capsule_rows(csv_path: pathlib.Path) -> list[dict[str, str]]:
    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        r["_query"] = _extract_query(r.get("Asset", ""))
    return rows


def _select_cell(
    capsule_rows: dict[str, list[dict[str, str]]],
    sel: dict[str, Any],
    query_override: str | None = None,
) -> float:
    cid = sel["capsule"]
    rows = capsule_rows.get(cid)
    if rows is None:
        raise ContractError(f"Metric references undeclared capsule {cid!r}")
    want_part = sel.get("partition")
    want_eng = sel.get("engine")
    want_q = query_override if query_override is not None else sel.get("query")
    col = sel["column"]

    matches = []
    for row in rows:
        if want_part is not None and row.get("Partition") != want_part:
            continue
        if want_eng is not None and row.get("Engine") != want_eng:
            continue
        if want_q is not None and row.get("_query") != want_q.lower():
            continue
        matches.append(row)

    if len(matches) != 1:
        raise ContractError(
            f"Expected exactly 1 row for capsule={cid} partition={want_part} engine={want_eng} query={want_q}, found {len(matches)}"
        )
    return float(matches[0][col])


def _select_meta(capsule_meta: dict[str, dict[str, Any]], cid: str, dotted_path: str) -> float:
    node: Any = capsule_meta.get(cid)
    if node is None:
        raise ContractError(f"Metadata metric references undeclared capsule {cid!r}")
    for key in dotted_path.split("."):
        if isinstance(node, list):
            try:
                idx = int(key)
            except ValueError as exc:
                raise ContractError(f"Expected integer index for list path segment {key!r} in {dotted_path!r}") from exc
            node = node[idx]
        elif isinstance(node, dict) and key in node:
            node = node[key]
        else:
            raise ContractError(f"Missing metadata path {dotted_path!r} in capsule {cid!r}")
    return float(node)


def _compute_metrics(
    spec: dict[str, Any],
    capsule_rows: dict[str, list[dict[str, str]]],
    capsule_meta: dict[str, dict[str, Any]] | None = None,
) -> dict[str, str]:
    metrics: dict[str, str] = {}
    meta_map = capsule_meta or {}
    for m in spec.get("metrics", []):
        mid = m["id"]
        kind = m["kind"]
        fmt = m["format"]
        if kind == "cell":
            val = _select_cell(capsule_rows, m["cell"])
            metrics[mid] = _fmt_value(val, fmt)
        elif kind == "ratio":
            num = _select_cell(capsule_rows, m["numerator"])
            den = _select_cell(capsule_rows, m["denominator"])
            metrics[mid] = _fmt_value(num / den, fmt)
        elif kind == "ratio_range":
            ratios = [
                _select_cell(capsule_rows, m["numerator"], query_override=q)
                / _select_cell(capsule_rows, m["denominator"], query_override=q)
                for q in m["queries"]
            ]
            agg = m.get("agg", "range")
            if agg == "min":
                metrics[mid] = _fmt_value(min(ratios), fmt)
            elif agg == "max":
                metrics[mid] = _fmt_value(max(ratios), fmt)
            elif agg == "mean":
                metrics[mid] = _fmt_value(sum(ratios) / len(ratios), fmt)
            else:
                metrics[mid] = f"{_fmt_value(min(ratios), fmt)}–{_fmt_value(max(ratios), fmt)}"
        elif kind == "cell_range":
            vals = [_select_cell(capsule_rows, m["cell"], query_override=q) for q in m["queries"]]
            metrics[mid] = f"{_fmt_value(min(vals), fmt)}–{_fmt_value(max(vals), fmt)}"
        elif kind == "row_count":
            cid = m["capsule"]
            metrics[mid] = _fmt_value(float(len(capsule_rows[cid])), fmt)
        elif kind == "meta":
            cid = m["capsule"]
            val = _select_meta(meta_map, cid, m["meta_path"])
            metrics[mid] = _fmt_value(val, fmt)
        else:
            raise ContractError(f"Unsupported metric kind {kind!r} on {mid!r}")
    return metrics


def _interp(template: str, metrics: dict[str, str], source: str) -> str:
    try:
        return template.format_map(metrics)
    except KeyError as exc:
        raise ContractError(f"{source}: unknown metric placeholder {exc}") from exc


# ---------------------------------------------------------------------------
# Deterministic SVG Generators (compiled directly from bundled sealed CSVs)
# ---------------------------------------------------------------------------


def _svg_shredding_diagram(capsule_rows: dict[str, list[dict[str, str]]]) -> str:
    q2_u = _select_cell(
        capsule_rows,
        {"capsule": "014fb8f6", "partition": "snappy_rg64k_unshredded", "engine": "dfv", "query": "q2", "column": "Duration"},
    )
    q2_s = _select_cell(
        capsule_rows,
        {"capsule": "014fb8f6", "partition": "snappy_rg64k_sparse", "engine": "dfv", "query": "q2", "column": "Duration"},
    )
    ratios = [
        _select_cell(
            capsule_rows,
            {"capsule": "014fb8f6", "partition": "snappy_rg64k_unshredded", "engine": "dfv", "query": q, "column": "Duration"},
        )
        / _select_cell(
            capsule_rows,
            {"capsule": "014fb8f6", "partition": "snappy_rg64k_sparse", "engine": "dfv", "query": q, "column": "Duration"},
        )
        for q in VARIANT_QUERIES
    ]
    q2_mult = q2_u / q2_s
    sp_range = f"{min(ratios):.1f}×–{max(ratios):.1f}×"
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 860 270" role="img" aria-label="Parquet Variant layout: unshredded binary blob versus shredded typed_value subcolumns">
  <rect width="860" height="270" rx="10" fill="#f8f9f5" stroke="#cbd5e1"/>
  <text x="24" y="34" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="15" font-weight="700" fill="#0f172a">How Parquet Variant Shredding Changes What Each Engine Must Read</text>

  <rect x="24" y="54" width="248" height="192" rx="8" fill="#ffffff" stroke="#94a3b8" stroke-width="1.5"/>
  <text x="38" y="78" font-family="ui-monospace,Menlo,monospace" font-size="12" font-weight="700" fill="#b45309">1. UNSHREDDED VARIANT</text>
  <rect x="38" y="92" width="220" height="44" rx="6" fill="#fef3c7" stroke="#f59e0b"/>
  <text x="48" y="111" font-family="ui-monospace,Menlo,monospace" font-size="12" font-weight="700" fill="#0f172a">data.metadata + data.value</text>
  <text x="48" y="127" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11.5" fill="#1e293b">100% opaque binary blob (all fields)</text>
  <text x="38" y="160" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="12.5" font-weight="700" fill="#0f172a">Every query must:</text>
  <text x="38" y="180" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="12" fill="#1e293b">• Read &amp; decompress full payload</text>
  <text x="38" y="199" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="12" fill="#1e293b">• Walk binary Variant per row</text>
  <text x="38" y="226" font-family="ui-monospace,Menlo,monospace" font-size="12" font-weight="700" fill="#b45309">dfv Q2: {_fmt_sec(q2_u)}</text>

  <line x1="278" y1="150" x2="314" y2="150" stroke="#1c5d99" stroke-width="2.5"/>
  <polygon points="314,144 326,150 314,156" fill="#1c5d99"/>

  <rect x="332" y="54" width="268" height="192" rx="8" fill="#ffffff" stroke="#047857" stroke-width="1.5"/>
  <text x="346" y="78" font-family="ui-monospace,Menlo,monospace" font-size="12" font-weight="700" fill="#047857">2. SHREDDED (6-FIELD SPARSE)</text>
  <rect x="346" y="92" width="240" height="28" rx="5" fill="#e7f6ef" stroke="#10b981"/>
  <text x="356" y="110" font-family="ui-monospace,Menlo,monospace" font-size="11.5" font-weight="700" fill="#0f172a">typed_value.kind / did / time_us</text>
  <rect x="346" y="126" width="240" height="28" rx="5" fill="#e7f6ef" stroke="#10b981"/>
  <text x="356" y="144" font-family="ui-monospace,Menlo,monospace" font-size="11.5" font-weight="700" fill="#0f172a">typed_value.commit.{{coll,op,text}}</text>
  <rect x="346" y="160" width="240" height="28" rx="5" fill="#f0f4f8" stroke="#94a3b8"/>
  <text x="356" y="178" font-family="ui-monospace,Menlo,monospace" font-size="11.5" fill="#1e293b">residual binary value (rare fields)</text>
  <text x="346" y="210" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="12" fill="#1e293b">Hot fields sit in native Parquet</text>
  <text x="346" y="228" font-family="ui-monospace,Menlo,monospace" font-size="12" font-weight="700" fill="#047857">dfv Q2: {_fmt_sec(q2_s)} ({q2_mult:.1f}× faster)</text>

  <line x1="606" y1="150" x2="636" y2="150" stroke="#1c5d99" stroke-width="2.5"/>
  <polygon points="636,144 648,150 636,156" fill="#1c5d99"/>

  <rect x="654" y="54" width="182" height="192" rx="8" fill="#ffffff" stroke="#1c5d99" stroke-width="1.5"/>
  <text x="668" y="78" font-family="ui-monospace,Menlo,monospace" font-size="12" font-weight="700" fill="#1c5d99">3. READER REALITY</text>
  <rect x="666" y="92" width="158" height="62" rx="6" fill="#e6f0fa" stroke="#1c5d99"/>
  <text x="674" y="111" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="12" font-weight="700" fill="#0f172a">DataFusion (dfv)</text>
  <text x="674" y="128" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11.5" fill="#1e293b">Pushes field reads into</text>
  <text x="674" y="144" font-family="ui-monospace,Menlo,monospace" font-size="11.5" font-weight="700" fill="#047857">typed_value → {sp_range}</text>
  <rect x="666" y="166" width="158" height="68" rx="6" fill="#fef3c7" stroke="#d97706"/>
  <text x="674" y="185" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="12" font-weight="700" fill="#0f172a">DuckDB 2.0 Parquet</text>
  <text x="674" y="202" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11.5" fill="#1e293b">Unpruned scan ignores</text>
  <text x="674" y="218" font-family="ui-monospace,Menlo,monospace" font-size="11.5" font-weight="700" fill="#b45309">typed_value → 0× gain</text>
</svg>
"""


def _svg_variant_read_comparison(capsule_rows: dict[str, list[dict[str, str]]]) -> str:
    partition = "snappy_rg64k_sparse"
    w, left, right = 860, 74, 120
    plot_w = w - left - right
    row_h, top = 68, 64
    h = top + len(VARIANT_QUERIES) * row_h + 32

    vals: dict[str, tuple[float, float, float]] = {}
    max_val = 0.1
    for q in VARIANT_QUERIES:
        dfv = _select_cell(capsule_rows, {"capsule": "014fb8f6", "partition": partition, "engine": "dfv", "query": q, "column": "Duration"})
        d20 = _select_cell(capsule_rows, {"capsule": "014fb8f6", "partition": partition, "engine": "duckdb_2_0", "query": q, "column": "Duration"})
        nat = _select_cell(capsule_rows, {"capsule": "75e5b5b8", "partition": "snappy_rg64k_unshredded", "engine": "duckdb_2_0", "query": q, "column": "Duration"})
        vals[q] = (dfv, d20, nat)
        max_val = max(max_val, dfv, d20, nat)

    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" role="img" '
        'aria-label="Cross-engine read latency across Q1 to Q7">',
        f'  <rect width="{w}" height="{h}" rx="10" fill="#ffffff" stroke="#cbd5e1"/>',
        '  <text x="20" y="28" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="14.5" font-weight="700" fill="#0f172a">'
        f"Cross-Engine Read Latency ({html.escape(partition)}, 1M Bluesky rows, mean of 3 reps)</text>",
        '  <rect x="20" y="40" width="12" height="12" rx="2" fill="#1c5d99"/>',
        '  <text x="38" y="50" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="12" font-weight="600" fill="#0f172a">DataFusion (dfv sparse)</text>',
        '  <rect x="205" y="40" width="12" height="12" rx="2" fill="#b45309"/>',
        '  <text x="223" y="50" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="12" font-weight="600" fill="#0f172a">DuckDB 2.0 (external Parquet)</text>',
        '  <rect x="425" y="40" width="12" height="12" rx="2" fill="#047857"/>',
        '  <text x="443" y="50" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="12" font-weight="600" fill="#0f172a">DuckDB 2.0 (native .duckdb — 23.9s ingest)</text>',
    ]
    for idx, q in enumerate(VARIANT_QUERIES):
        y = top + idx * row_h
        dfv, d20, nat = vals[q]
        lines.append(f'  <line x1="20" y1="{y}" x2="{w - 20}" y2="{y}" stroke="#e2e8f0"/>')
        lines.append(f'  <text x="24" y="{y + 38}" font-family="ui-monospace,Menlo,monospace" font-size="13.5" font-weight="700" fill="#0f172a">{q.upper()}</text>')
        for dur, color, bar_y in ((dfv, "#1c5d99", y + 10), (d20, "#b45309", y + 28), (nat, "#047857", y + 46)):
            bw = max(4.0, (dur / max_val) * plot_w)
            lines.append(f'  <rect x="{left}" y="{bar_y}" width="{bw:.1f}" height="13" rx="3" fill="{color}"/>')
            lines.append(
                f'  <text x="{left + bw + 8:.1f}" y="{bar_y + 11}" font-family="ui-monospace,Menlo,monospace" '
                f'font-size="11.5" font-weight="700" fill="#0f172a">{_fmt_sec(dur)}</text>'
            )
    lines.append("</svg>")
    return "\n".join(lines) + "\n"


def _svg_variant_write_frontier(capsule_rows: dict[str, list[dict[str, str]]]) -> str:
    rows = []
    for r in capsule_rows["5dd448c0"]:
        codec, rg, shred = r["Partition"].split("_", 2)
        rows.append(
            {
                "partition": r["Partition"],
                "codec": codec,
                "row_group": rg,
                "shredding": shred,
                "duration": float(r["Duration"]),
                "min_dur": float(r["Duration_Min"]),
                "max_dur": float(r["Duration_Max"]),
                "size_mib": int(r["Output_Bytes"]) / (1024 * 1024),
                "peak_rss": float(r["Peak_RSS_MB"]),
            }
        )
    w, h = 860, 400
    pl, pr, pt, pb = 74, 30, 86, 52
    pw, ph = w - pl - pr, h - pt - pb
    min_x, max_x = 90.0, 375.0
    max_y = max(2.35, max(r["duration"] for r in rows) * 1.09)
    colors = {"sparse": "#047857", "envelope": "#b45309", "unshredded": "#64748b"}

    def sx(mib: float) -> float:
        return pl + ((mib - min_x) / (max_x - min_x)) * pw

    def sy(sec: float) -> float:
        return pt + ph - (sec / max_y) * ph

    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" role="img" '
        'aria-label="18-cell Parquet Variant write frontier">',
        f'  <rect width="{w}" height="{h}" rx="10" fill="#ffffff" stroke="#cbd5e1"/>',
        '  <text x="24" y="28" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="14.5" font-weight="700" fill="#0f172a">'
        "18-Cell Quiet-Host Write Frontier (Capsule 5dd448c0 · Lower-Left = Smaller &amp; Faster)</text>",
    ]

    # Row 2 legend (separate row below title — zero overlap)
    lx = 28
    for shred in ("sparse", "envelope", "unshredded"):
        col = colors[shred]
        lines.append(f'  <circle cx="{lx}" cy="52" r="5.5" fill="{col}"/>')
        lines.append(
            f'  <text x="{lx + 11}" y="56" font-family="-apple-system,Helvetica,Arial,sans-serif" '
            f'font-size="12" font-weight="700" fill="#0f172a">{shred}</text>'
        )
        lx += 96 if shred != "unshredded" else 112
    lines.append(f'  <line x1="{lx}" y1="44" x2="{lx}" y2="60" stroke="#cbd5e1" stroke-width="1.5"/>')
    lx += 20
    lines.append(f'  <circle cx="{lx}" cy="52" r="5.5" fill="#e2e8f0" stroke="#0f172a" stroke-width="1.8"/>')
    lines.append(
        f'  <text x="{lx + 12}" y="56" font-family="ui-monospace,Menlo,monospace" font-size="11.5" font-weight="700" fill="#0f172a">rg256k (circle)</text>'
    )
    lx += 134
    lines.append(f'  <rect x="{lx - 5}" y="47" width="10" height="10" rx="2" fill="#e2e8f0" stroke="#0f172a" stroke-width="1.6"/>')
    lines.append(
        f'  <text x="{lx + 12}" y="56" font-family="ui-monospace,Menlo,monospace" font-size="11.5" font-weight="700" fill="#0f172a">rg64k (square)</text>'
    )

    # Subtle codec cluster bands along the X-axis
    bands = [
        ("zstd(3)", 104.0, 126.0, "#e6f0fa"),
        ("snappy", 174.0, 197.0, "#f0f4f8"),
        ("uncompressed", 295.0, 363.0, "#f8fafc"),
    ]
    for label, b0, b1, fill in bands:
        bx0, bx1 = sx(b0), sx(b1)
        lines.append(f'  <rect x="{bx0:.1f}" y="{pt}" width="{bx1 - bx0:.1f}" height="{ph}" fill="{fill}" opacity="0.75"/>')
        lines.append(
            f'  <text x="{(bx0 + bx1) / 2:.1f}" y="{pt - 7}" text-anchor="middle" '
            f'font-family="ui-monospace,Menlo,monospace" font-size="11" font-weight="700" fill="#334155">{label}</text>'
        )

    # Grid & axes
    for tick_mb in (100, 150, 200, 250, 300, 350):
        x = sx(float(tick_mb))
        lines.append(f'  <line x1="{x:.1f}" y1="{pt}" x2="{x:.1f}" y2="{pt + ph}" stroke="#e2e8f0"/>')
        lines.append(
            f'  <text x="{x:.1f}" y="{pt + ph + 18}" text-anchor="middle" font-family="ui-monospace,Menlo,monospace" font-size="11" fill="#0f172a">{tick_mb}</text>'
        )
    for tick_s in (0.0, 0.5, 1.0, 1.5, 2.0):
        y = sy(tick_s)
        lines.append(f'  <line x1="{pl}" y1="{y:.1f}" x2="{pl + pw}" y2="{y:.1f}" stroke="#e2e8f0"/>')
        lines.append(
            f'  <text x="{pl - 10}" y="{y + 4:.1f}" text-anchor="end" font-family="ui-monospace,Menlo,monospace" font-size="11" fill="#0f172a">{tick_s:.1f}s</text>'
        )
    lines.append(f'  <line x1="{pl}" y1="{pt + ph}" x2="{pl + pw}" y2="{pt + ph}" stroke="#0f172a" stroke-width="1.5"/>')
    lines.append(f'  <line x1="{pl}" y1="{pt}" x2="{pl}" y2="{pt + ph}" stroke="#0f172a" stroke-width="1.5"/>')
    lines.append(
        f'  <text x="{pl + pw / 2:.1f}" y="{h - 12}" text-anchor="middle" font-family="-apple-system,Helvetica,Arial,sans-serif" '
        'font-size="12.5" font-weight="700" fill="#0f172a">Output Parquet Size (MiB)</text>'
    )
    lines.append(
        f'  <text x="20" y="{pt + ph / 2:.1f}" text-anchor="middle" transform="rotate(-90 20 {pt + ph / 2:.1f})" '
        'font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="12.5" font-weight="700" fill="#0f172a">Write Duration (s)</text>'
    )

    # Three non-overlapping leader-line callouts routed strictly into empty inter-cluster channels
    by_part = {r["partition"]: r for r in rows}
    if "zstd3_rg256k_envelope" in by_part:
        r = by_part["zstd3_rg256k_envelope"]
        px, py = sx(r["size_mib"]), sy(r["duration"])
        lines.append(f'  <line x1="{px + 7:.1f}" y1="{py:.1f}" x2="210" y2="{py:.1f}" stroke="#b45309" stroke-dasharray="3,3" stroke-width="1.2"/>')
        lines.append(
            f'  <text x="215" y="{py + 4:.1f}" font-family="ui-monospace,Menlo,monospace" font-size="11" font-weight="700" fill="#b45309">'
            f'zstd3 rg256k envelope ({r["duration"]:.2f}s, {r["size_mib"]:.1f} MiB)</text>'
        )
    if "zstd3_rg256k_sparse" in by_part:
        r = by_part["zstd3_rg256k_sparse"]
        px, py = sx(r["size_mib"]), sy(r["duration"])
        lines.append(f'  <polyline fill="none" stroke="#047857" stroke-width="1.4" points="{px:.1f},{py - 8:.1f} {px:.1f},134 210,134"/>')
        lines.append(
            f'  <text x="215" y="138" font-family="ui-monospace,Menlo,monospace" font-size="11" font-weight="700" fill="#047857">'
            f'★ zstd3 rg256k sparse ({r["duration"]:.2f}s, {r["size_mib"]:.1f} MiB · best)</text>'
        )
    if "uncompressed_rg256k_unshredded" in by_part:
        r = by_part["uncompressed_rg256k_unshredded"]
        px, py = sx(r["size_mib"]), sy(r["duration"])
        lines.append(f'  <line x1="{px - 8:.1f}" y1="{py:.1f}" x2="610" y2="{py:.1f}" stroke="#64748b" stroke-dasharray="3,3" stroke-width="1.2"/>')
        lines.append(
            f'  <text x="604" y="{py + 4:.1f}" text-anchor="end" font-family="ui-monospace,Menlo,monospace" font-size="11" font-weight="700" fill="#334155">'
            f'uncompressed rg256k unshredded ({r["duration"]:.2f}s, {r["size_mib"]:.1f} MiB)</text>'
        )

    # Interactive data points (draw winning sparse point last so it sits on top)
    ordered = sorted(rows, key=lambda r: r["partition"] == "zstd3_rg256k_sparse")
    for row in ordered:
        x = sx(row["size_mib"])
        y = sy(row["duration"])
        col = colors[row["shredding"]]
        is_best = row["partition"] == "zstd3_rg256k_sparse"
        active_cls = "scatter-pt is-active" if is_best else "scatter-pt"
        attrs = (
            f'class="{active_cls}" tabindex="0" role="button" '
            f'data-partition="{html.escape(row["partition"], quote=True)}" '
            f'data-codec="{html.escape(row["codec"], quote=True)}" '
            f'data-rg="{html.escape(row["row_group"], quote=True)}" '
            f'data-shred="{html.escape(row["shredding"], quote=True)}" '
            f'data-dur="{row["duration"]:.3f} s" '
            f'data-range="{row["min_dur"]:.3f}–{row["max_dur"]:.3f} s" '
            f'data-mib="{row["size_mib"]:.1f} MiB" '
            f'data-rss="{row["peak_rss"]:.1f} MB" '
            f'aria-label="{html.escape(row["partition"], quote=True)}: {row["duration"]:.3f} s, {row["size_mib"]:.1f} MiB, Peak RSS {row["peak_rss"]:.1f} MB"'
        )
        title = (
            f'<title>{html.escape(row["partition"])}: {row["duration"]:.3f}s '
            f'({row["min_dur"]:.3f}–{row["max_dur"]:.3f}s), {row["size_mib"]:.1f} MiB, Peak RSS {row["peak_rss"]:.1f} MB</title>'
        )
        if row["row_group"] == "rg256k":
            radius = 8 if is_best else 6.5
            lines.append(
                f'  <circle {attrs} cx="{x:.1f}" cy="{y:.1f}" r="{radius}" fill="{col}" stroke="#0f172a" stroke-width="1.8">{title}</circle>'
            )
        else:
            side = 11.0
            lines.append(
                f'  <rect {attrs} x="{x - side / 2:.1f}" y="{y - side / 2:.1f}" width="{side:.1f}" height="{side:.1f}" '
                f'rx="2" fill="{col}" stroke="#0f172a" stroke-width="1.4">{title}</rect>'
            )
    lines.append("</svg>")
    return "\n".join(lines) + "\n"


def _svg_variant_rg_ucurve(capsule_rows: dict[str, list[dict[str, str]]]) -> str:
    rgs = [
        ("rg16k", "16K (64 RGs)"),
        ("rg64k", "64K (16 RGs)"),
        ("rg128k", "128K (8 RGs)"),
        ("rg256k", "256K (4 RGs)"),
        ("rg1m", "1M (1 RG)"),
    ]
    series_cfg = [
        ("q2", "dfv Q2 (COUNT DISTINCT)", "#b45309"),
        ("q3", "dfv Q3 (Filter + Top-10)", "#1c5d99"),
        ("q1", "dfv Q1 (Collection counts)", "#047857"),
    ]
    series_data: dict[str, list[float]] = {}
    max_ms = 100.0
    for q, _, _ in series_cfg:
        pts = []
        for rg, _ in rgs:
            dur = _select_cell(
                capsule_rows,
                {"capsule": "d60c474a", "partition": f"zstd3_{rg}_sparse", "engine": "dfv", "query": q, "column": "Duration"},
            )
            ms = dur * 1000.0
            pts.append(ms)
            max_ms = max(max_ms, ms)
        series_data[q] = pts

    w, h = 860, 320
    pl, pr, pt, pb = 74, 34, 58, 56
    pw, ph = w - pl - pr, h - pt - pb
    y_max = max_ms * 1.15
    xs = [pl + (i / (len(rgs) - 1)) * pw for i in range(len(rgs))]

    x_starve = xs[2]
    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" role="img" '
        'aria-label="Row-group U-curve read sweep from rg16k to rg1m across 8 cores">',
        f'  <rect width="{w}" height="{h}" rx="10" fill="#ffffff" stroke="#cbd5e1"/>',
        '  <text x="24" y="28" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="14.5" font-weight="700" fill="#0f172a">'
        "Row-Group Parallelism Cliff on 8 Cores (Capsule d60c474a · zstd3 + sparse · 1M Bluesky rows)</text>",
        f'  <rect x="{x_starve:.1f}" y="{pt}" width="{pl + pw - x_starve:.1f}" height="{ph}" fill="#fef3c7" opacity="0.55"/>',
        f'  <line x1="{x_starve:.1f}" y1="{pt}" x2="{x_starve:.1f}" y2="{pt + ph}" stroke="#d97706" stroke-dasharray="5,4" stroke-width="1.5"/>',
        f'  <text x="{x_starve + 10:.1f}" y="{pt + 18}" font-family="ui-monospace,Menlo,monospace" font-size="11" font-weight="700" fill="#b45309">&lt; 8 row groups → cores idle</text>',
        f'  <line x1="{pl}" y1="{pt + ph}" x2="{pl + pw}" y2="{pt + ph}" stroke="#0f172a" stroke-width="1.5"/>',
        f'  <line x1="{pl}" y1="{pt}" x2="{pl}" y2="{pt + ph}" stroke="#0f172a" stroke-width="1.5"/>',
        f'  <text x="20" y="{pt + ph / 2:.1f}" text-anchor="middle" transform="rotate(-90 20 {pt + ph / 2:.1f})" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="12.5" font-weight="700" fill="#0f172a">dfv Latency (ms)</text>',
    ]
    for tick in (0, 200, 400, 600):
        if tick <= y_max:
            y = pt + ph - (tick / y_max) * ph
            lines.append(f'  <line x1="{pl}" y1="{y:.1f}" x2="{pl + pw}" y2="{y:.1f}" stroke="#e2e8f0"/>')
            lines.append(f'  <text x="{pl - 10}" y="{y + 4:.1f}" text-anchor="end" font-family="ui-monospace,Menlo,monospace" font-size="11" fill="#0f172a">{tick} ms</text>')

    for idx, (_, label) in enumerate(rgs):
        x = xs[idx]
        lines.append(f'  <text x="{x:.1f}" y="{pt + ph + 20}" text-anchor="middle" font-family="ui-monospace,Menlo,monospace" font-size="11" font-weight="700" fill="#0f172a">{html.escape(label)}</text>')

    lx = 24
    for _q, lbl, col in series_cfg:
        lines.append(f'  <rect x="{lx}" y="38" width="14" height="4" rx="2" fill="{col}"/>')
        lines.append(f'  <text x="{lx + 20}" y="44" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="12" font-weight="600" fill="#0f172a">{html.escape(lbl)}</text>')
        lx += 220

    for q, _, col in series_cfg:
        pts = series_data[q]
        coords = [(xs[i], pt + ph - (pts[i] / y_max) * ph) for i in range(len(rgs))]
        poly = " ".join(f"{x:.1f},{y:.1f}" for x, y in coords)
        lines.append(f'  <polyline fill="none" stroke="{col}" stroke-width="2.6" points="{poly}"/>')
        for i, (x, y) in enumerate(coords):
            lines.append(f'  <circle cx="{x:.1f}" cy="{y:.1f}" r="4.5" fill="{col}" stroke="#ffffff" stroke-width="1.5"/>')
            if i in (1, 4) and q == "q2":
                lines.append(f'  <text x="{x - 6:.1f}" y="{y - 10:.1f}" text-anchor="end" font-family="ui-monospace,Menlo,monospace" font-size="11" font-weight="700" fill="{col}">{pts[i]:.0f} ms</text>')
    lines.append("</svg>")
    return "\n".join(lines) + "\n"


def _svg_quack_thread_probe(capsule_rows: dict[str, list[dict[str, str]]]) -> str:
    threads = [1, 2, 4, 8]
    inproc = [
        _select_cell(capsule_rows, {"capsule": "25b0e134", "partition": f"{t}_large", "engine": "duckdb", "column": "Duration"}) * 1000.0
        for t in threads
    ]
    pushdown = [
        _select_cell(capsule_rows, {"capsule": "25b0e134", "partition": f"{t}_large", "engine": "quack_pushdown", "column": "Duration"}) * 1000.0
        for t in threads
    ]
    w, h = 860, 310
    pl, pr, pt, pb = 74, 40, 56, 54
    pw, ph = w - pl - pr, h - pt - pb
    y_max = max(max(inproc), max(pushdown)) * 1.15
    xs = [pl + (i / (len(threads) - 1)) * pw for i in range(len(threads))]

    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" role="img" '
        'aria-label="Thread-scaling probe: in-process DuckDB vs Quack pushdown at 10M rows">',
        f'  <rect width="{w}" height="{h}" rx="10" fill="#ffffff" stroke="#cbd5e1"/>',
        '  <text x="24" y="28" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="14.5" font-weight="700" fill="#0f172a">'
        "Thread-Scaling Probe at 10M Rows (Capsule 25b0e134 · Mean of 5 Cold-Cache Reps)</text>",
        '  <rect x="24" y="38" width="14" height="4" rx="2" fill="#047857"/>',
        '  <text x="44" y="44" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="12" font-weight="600" fill="#0f172a">DuckDB 1.5.3 (in-process, scales with threads)</text>',
        '  <rect x="350" y="38" width="14" height="4" rx="2" fill="#1c5d99"/>',
        '  <text x="370" y="44" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="12" font-weight="600" fill="#0f172a">Quack pushdown (flat — server thread cap)</text>',
        f'  <line x1="{pl}" y1="{pt + ph}" x2="{pl + pw}" y2="{pt + ph}" stroke="#0f172a" stroke-width="1.5"/>',
        f'  <line x1="{pl}" y1="{pt}" x2="{pl}" y2="{pt + ph}" stroke="#0f172a" stroke-width="1.5"/>',
        f'  <text x="20" y="{pt + ph / 2:.1f}" text-anchor="middle" transform="rotate(-90 20 {pt + ph / 2:.1f})" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="12.5" font-weight="700" fill="#0f172a">Latency (ms)</text>',
    ]
    for tick in (0, 100, 200, 300, 400):
        if tick <= y_max:
            y = pt + ph - (tick / y_max) * ph
            lines.append(f'  <line x1="{pl}" y1="{y:.1f}" x2="{pl + pw}" y2="{y:.1f}" stroke="#e2e8f0"/>')
            lines.append(f'  <text x="{pl - 10}" y="{y + 4:.1f}" text-anchor="end" font-family="ui-monospace,Menlo,monospace" font-size="11" fill="#0f172a">{tick} ms</text>')

    for idx, t in enumerate(threads):
        lines.append(f'  <text x="{xs[idx]:.1f}" y="{pt + ph + 20}" text-anchor="middle" font-family="ui-monospace,Menlo,monospace" font-size="11.5" font-weight="700" fill="#0f172a">{t} thread{"s" if t > 1 else ""}</text>')

    for vals, other, col in ((inproc, pushdown, "#047857"), (pushdown, inproc, "#1c5d99")):
        coords = [(xs[i], pt + ph - (vals[i] / y_max) * ph) for i in range(len(threads))]
        poly = " ".join(f"{x:.1f},{y:.1f}" for x, y in coords)
        lines.append(f'  <polyline fill="none" stroke="{col}" stroke-width="2.8" points="{poly}"/>')
        for i, (x, y) in enumerate(coords):
            lines.append(f'  <circle cx="{x:.1f}" cy="{y:.1f}" r="5" fill="{col}" stroke="#ffffff" stroke-width="1.5"/>')
            anchor = "start" if i == 0 else ("end" if i == len(threads) - 1 else "middle")
            dx = 8 if i == 0 else (-8 if i == len(threads) - 1 else 0)
            offset_y = -12 if vals[i] >= other[i] else 19
            lines.append(f'  <text x="{x + dx:.1f}" y="{y + offset_y:.1f}" text-anchor="{anchor}" font-family="ui-monospace,Menlo,monospace" font-size="11" font-weight="700" fill="{col}">{vals[i]:.1f} ms</text>')
    lines.append("</svg>")
    return "\n".join(lines) + "\n"


def _svg_contribeross_graph_schema() -> str:
    return """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 860 346" role="img" aria-label="contribeross single portable Relate .rl graph schema across 10 node labels">
  <rect width="860" height="346" rx="10" fill="#f8f9f5" stroke="#cbd5e1"/>
  <text x="24" y="30" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="14.5" font-weight="700" fill="#0f172a">Single Portable .rl Graph Schema (contribeross v0.3.9 · 10 Node Labels · Embedded Relate)</text>
  <text x="24" y="49" font-family="ui-monospace,Menlo,monospace" font-size="11.5" fill="#334155">Zero database server · Zero Docker · Zero external API keys required for querying</text>

  <rect x="24" y="66" width="248" height="256" rx="8" fill="#ffffff" stroke="#1c5d99" stroke-width="1.5"/>
  <text x="38" y="90" font-family="ui-monospace,Menlo,monospace" font-size="12" font-weight="700" fill="#1c5d99">1. GOVERNANCE &amp; PEOPLE</text>
  <rect x="38" y="102" width="220" height="34" rx="5" fill="#e6f0fa" stroke="#1c5d99"/>
  <text x="48" y="123" font-family="ui-monospace,Menlo,monospace" font-size="11.5" font-weight="700" fill="#0f172a">:Person (login, assoc)</text>
  <rect x="38" y="144" width="220" height="34" rx="5" fill="#e6f0fa" stroke="#1c5d99"/>
  <text x="48" y="165" font-family="ui-monospace,Menlo,monospace" font-size="11.5" font-weight="700" fill="#0f172a">:Repo (freshness, stars)</text>
  <rect x="38" y="186" width="220" height="34" rx="5" fill="#f0f4f8" stroke="#94a3b8"/>
  <text x="48" y="207" font-family="ui-monospace,Menlo,monospace" font-size="11.5" font-weight="700" fill="#0f172a">:Artifact (PyPI/npm/MCP)</text>
  <text x="38" y="244" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11.5" font-weight="700" fill="#0f172a">Key edges:</text>
  <text x="38" y="264" font-family="ui-monospace,Menlo,monospace" font-size="11" fill="#1e293b">[:GOVERNS] · [:OWNS_PATH]</text>
  <text x="38" y="282" font-family="ui-monospace,Menlo,monospace" font-size="11" fill="#1e293b">[:AUTHORED] · [:REVIEWED]</text>
  <text x="38" y="300" font-family="ui-monospace,Menlo,monospace" font-size="11" fill="#1e293b">[:SHIPS] · [:CONTRIBUTED_TO]</text>

  <line x1="276" y1="194" x2="298" y2="194" stroke="#1c5d99" stroke-width="2.2"/>
  <polygon points="298,188 308,194 298,200" fill="#1c5d99"/>

  <rect x="312" y="66" width="248" height="256" rx="8" fill="#ffffff" stroke="#047857" stroke-width="1.5"/>
  <text x="326" y="90" font-family="ui-monospace,Menlo,monospace" font-size="12" font-weight="700" fill="#047857">2. GITHUB ACTIVITY</text>
  <rect x="326" y="102" width="220" height="34" rx="5" fill="#e7f6ef" stroke="#047857"/>
  <text x="336" y="123" font-family="ui-monospace,Menlo,monospace" font-size="11.5" font-weight="700" fill="#0f172a">:Issue (author, claims)</text>
  <rect x="326" y="144" width="220" height="34" rx="5" fill="#e7f6ef" stroke="#047857"/>
  <text x="336" y="165" font-family="ui-monospace,Menlo,monospace" font-size="11.5" font-weight="700" fill="#0f172a">:PullRequest (author, draft)</text>
  <rect x="326" y="186" width="220" height="34" rx="5" fill="#f0f4f8" stroke="#94a3b8"/>
  <text x="336" y="207" font-family="ui-monospace,Menlo,monospace" font-size="11.5" font-weight="700" fill="#0f172a">:ExternalRef (cross-repo)</text>
  <text x="326" y="244" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11.5" font-weight="700" fill="#0f172a">Key edges:</text>
  <text x="326" y="264" font-family="ui-monospace,Menlo,monospace" font-size="11" fill="#1e293b">[:CLOSES] · [:MENTIONS]</text>
  <text x="326" y="282" font-family="ui-monospace,Menlo,monospace" font-size="11" fill="#1e293b">[:PART_OF] · [:CROSS_REF]</text>
  <text x="326" y="300" font-family="ui-monospace,Menlo,monospace" font-size="11" fill="#1e293b">[:PARTIALLY_ADDRESSED_BY]</text>

  <line x1="564" y1="194" x2="586" y2="194" stroke="#047857" stroke-width="2.2"/>
  <polygon points="586,188 596,194 586,200" fill="#047857"/>

  <rect x="600" y="66" width="236" height="256" rx="8" fill="#ffffff" stroke="#b45309" stroke-width="1.5"/>
  <text x="614" y="90" font-family="ui-monospace,Menlo,monospace" font-size="12" font-weight="700" fill="#b45309">3. CODE, CI &amp; SECURITY</text>
  <rect x="614" y="102" width="208" height="30" rx="5" fill="#fef3c7" stroke="#d97706"/>
  <text x="624" y="121" font-family="ui-monospace,Menlo,monospace" font-size="11.5" font-weight="700" fill="#0f172a">:File + :Directory</text>
  <rect x="614" y="140" width="208" height="30" rx="5" fill="#fef3c7" stroke="#d97706"/>
  <text x="624" y="159" font-family="ui-monospace,Menlo,monospace" font-size="11.5" font-weight="700" fill="#0f172a">:Workflow (CI jobs)</text>
  <rect x="614" y="178" width="208" height="30" rx="5" fill="#f0f4f8" stroke="#94a3b8"/>
  <text x="624" y="197" font-family="ui-monospace,Menlo,monospace" font-size="11.5" font-weight="700" fill="#0f172a">:SecurityFinding (SARIF)</text>
  <text x="614" y="236" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11.5" font-weight="700" fill="#0f172a">Key edges:</text>
  <text x="614" y="256" font-family="ui-monospace,Menlo,monospace" font-size="11" fill="#1e293b">[:TOUCHES {hunks}]</text>
  <text x="614" y="274" font-family="ui-monospace,Menlo,monospace" font-size="11" fill="#1e293b">[:REFERENCES] · [:TESTS]</text>
  <text x="614" y="292" font-family="ui-monospace,Menlo,monospace" font-size="11" fill="#1e293b">[:CALLS_FILE] · [:FOUND_IN]</text>
  <text x="614" y="310" font-family="ui-monospace,Menlo,monospace" font-size="11" fill="#1e293b">[:CO_CHANGED_WITH]</text>
</svg>
"""


def _svg_contribeross_surfaces() -> str:
    return """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 860 326" role="img" aria-label="One portable .rl file feeding CLI, Web UI, GitHub Marketplace Action, and 14-tool FastMCP server">
  <rect width="860" height="326" rx="10" fill="#f8f9f5" stroke="#cbd5e1"/>
  <text x="24" y="30" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="14.5" font-weight="700" fill="#0f172a">One Portable .rl Snapshot Feeding Four Read-Only Surfaces</text>

  <rect x="24" y="56" width="224" height="246" rx="8" fill="#ffffff" stroke="#94a3b8" stroke-width="1.5"/>
  <text x="38" y="80" font-family="ui-monospace,Menlo,monospace" font-size="11.5" font-weight="700" fill="#334155">INGESTION INPUTS</text>
  <rect x="38" y="94" width="196" height="36" rx="5" fill="#f0f4f8" stroke="#cbd5e1"/>
  <text x="48" y="116" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11.5" font-weight="600" fill="#0f172a">GitHub Issues, PRs &amp; Timelines</text>
  <rect x="38" y="138" width="196" height="36" rx="5" fill="#f0f4f8" stroke="#cbd5e1"/>
  <text x="48" y="160" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11.5" font-weight="600" fill="#0f172a">Local Git AST &amp; Co-Changes</text>
  <rect x="38" y="182" width="196" height="36" rx="5" fill="#f0f4f8" stroke="#cbd5e1"/>
  <text x="48" y="204" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11" font-weight="600" fill="#0f172a">GOVERNANCE.md &amp; CODEOWNERS</text>
  <rect x="38" y="226" width="196" height="36" rx="5" fill="#f0f4f8" stroke="#cbd5e1"/>
  <text x="48" y="248" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11.5" font-weight="600" fill="#0f172a">ai-sec-gate / SARIF Overlay</text>
  <text x="38" y="286" font-family="ui-monospace,Menlo,monospace" font-size="10.5" fill="#475569">Delta --refresh supported</text>

  <line x1="252" y1="179" x2="282" y2="179" stroke="#1c5d99" stroke-width="2.4"/>
  <polygon points="282,173 294,179 282,185" fill="#1c5d99"/>

  <rect x="298" y="92" width="176" height="174" rx="10" fill="#0f172a" stroke="#047857" stroke-width="2"/>
  <text x="386" y="126" text-anchor="middle" font-family="ui-monospace,Menlo,monospace" font-size="14" font-weight="700" fill="#34d399">repo.rl</text>
  <text x="386" y="150" text-anchor="middle" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="12" font-weight="700" fill="#f8fafc">Embedded Relate</text>
  <line x1="316" y1="166" x2="456" y2="166" stroke="#334155"/>
  <text x="386" y="188" text-anchor="middle" font-family="ui-monospace,Menlo,monospace" font-size="11" fill="#cbd5e1">Read-Only Cypher</text>
  <text x="386" y="208" text-anchor="middle" font-family="ui-monospace,Menlo,monospace" font-size="11" fill="#cbd5e1">Freshness Watermark</text>
  <text x="386" y="228" text-anchor="middle" font-family="ui-monospace,Menlo,monospace" font-size="11" fill="#fde68a">Untrusted-Text</text>
  <text x="386" y="244" text-anchor="middle" font-family="ui-monospace,Menlo,monospace" font-size="11" fill="#fde68a">Sanitizer Boundary</text>

  <line x1="478" y1="130" x2="514" y2="82" stroke="#047857" stroke-width="2"/>
  <line x1="478" y1="162" x2="514" y2="146" stroke="#047857" stroke-width="2"/>
  <line x1="478" y1="196" x2="514" y2="210" stroke="#047857" stroke-width="2"/>
  <line x1="478" y1="228" x2="514" y2="274" stroke="#047857" stroke-width="2"/>

  <rect x="518" y="56" width="318" height="52" rx="7" fill="#ffffff" stroke="#1c5d99" stroke-width="1.5"/>
  <text x="532" y="77" font-family="ui-monospace,Menlo,monospace" font-size="12" font-weight="700" fill="#1c5d99">1. Terminal CLI (17 commands)</text>
  <text x="532" y="96" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11.5" fill="#1e293b">uvx contribeross check / contributor / graph-audit</text>

  <rect x="518" y="120" width="318" height="52" rx="7" fill="#ffffff" stroke="#047857" stroke-width="1.5"/>
  <text x="532" y="141" font-family="ui-monospace,Menlo,monospace" font-size="12" font-weight="700" fill="#047857">2. Interactive Web UI &amp; Portfolio SVG</text>
  <text x="532" y="160" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11.5" fill="#1e293b">Zero-CDN loopback explorer + static HTML export</text>

  <rect x="518" y="184" width="318" height="52" rx="7" fill="#ffffff" stroke="#b45309" stroke-width="1.5"/>
  <text x="532" y="205" font-family="ui-monospace,Menlo,monospace" font-size="12" font-weight="700" fill="#b45309">3. GitHub Marketplace Action &amp; CI</text>
  <text x="532" y="224" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11.5" fill="#1e293b">pr-check · morning-digest · graph-audit (SHA-pinned)</text>

  <rect x="518" y="248" width="318" height="54" rx="7" fill="#ffffff" stroke="#4f46e5" stroke-width="1.5"/>
  <text x="532" y="269" font-family="ui-monospace,Menlo,monospace" font-size="12" font-weight="700" fill="#4f46e5">4. 14-Tool FastMCP Server (Read-Only)</text>
  <text x="532" y="288" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11.5" fill="#1e293b">uvx contribeross mcp + sanitized Markdown handoff</text>
</svg>
"""


def _svg_contribeross_dag_audit(capsule_rows: dict[str, list[dict[str, str]]]) -> str:
    audit_ms = _select_cell(capsule_rows, {"capsule": "c039a1b2", "partition": "graph_audit_dag", "engine": "relate_embedded", "column": "Duration"}) * 1000.0
    hot_ms = _select_cell(capsule_rows, {"capsule": "c039a1b2", "partition": "repo_hotspots", "engine": "relate_embedded", "column": "Duration"}) * 1000.0
    fuzz_ms = _select_cell(capsule_rows, {"capsule": "c039a1b2", "partition": "contributor_fuzz_batch", "engine": "relate_embedded", "column": "Duration"}) * 1000.0
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 860 288" role="img" aria-label="Graph algorithms in contribeross: Tarjan SCC cycles, orphan dead-code scripts, and issue-author provenance">
  <rect width="860" height="288" rx="10" fill="#f8f9f5" stroke="#cbd5e1"/>
  <text x="24" y="30" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="14.5" font-weight="700" fill="#0f172a">Graph Audits Flat GitHub Search Cannot Express (Measured on Embedded Relate v0.3.9)</text>

  <rect x="24" y="50" width="258" height="214" rx="8" fill="#ffffff" stroke="#b45309" stroke-width="1.5"/>
  <text x="38" y="74" font-family="ui-monospace,Menlo,monospace" font-size="11.5" font-weight="700" fill="#b45309">1. TARJAN SCC CYCLES</text>
  <rect x="44" y="92" width="218" height="28" rx="5" fill="#fef3c7" stroke="#d97706"/>
  <text x="153" y="110" text-anchor="middle" font-family="ui-monospace,Menlo,monospace" font-size="11.5" font-weight="700" fill="#0f172a">src/parser.py</text>
  <line x1="153" y1="120" x2="153" y2="136" stroke="#b45309" stroke-width="1.8"/>
  <rect x="44" y="136" width="218" height="28" rx="5" fill="#fef3c7" stroke="#d97706"/>
  <text x="153" y="154" text-anchor="middle" font-family="ui-monospace,Menlo,monospace" font-size="11.5" font-weight="700" fill="#0f172a">src/planner.py</text>
  <line x1="153" y1="164" x2="153" y2="180" stroke="#b45309" stroke-width="1.8"/>
  <rect x="44" y="180" width="218" height="28" rx="5" fill="#fef3c7" stroke="#d97706"/>
  <text x="153" y="198" text-anchor="middle" font-family="ui-monospace,Menlo,monospace" font-size="11.5" font-weight="700" fill="#0f172a">src/optimizer.py ↺ parser</text>
  <text x="38" y="232" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11.5" fill="#1e293b">O(V+E) cycle + BFS shortest loop</text>
  <text x="38" y="250" font-family="ui-monospace,Menlo,monospace" font-size="11.5" font-weight="700" fill="#b45309">Measured: {audit_ms:.2f} ms (c039a1b2)</text>

  <rect x="301" y="50" width="258" height="214" rx="8" fill="#ffffff" stroke="#1c5d99" stroke-width="1.5"/>
  <text x="315" y="74" font-family="ui-monospace,Menlo,monospace" font-size="11.5" font-weight="700" fill="#1c5d99">2. ORPHAN &amp; HIDDEN ROLES</text>
  <rect x="317" y="92" width="226" height="44" rx="5" fill="#e6f0fa" stroke="#1c5d99"/>
  <text x="327" y="111" font-family="ui-monospace,Menlo,monospace" font-size="11" font-weight="700" fill="#0f172a">ci.yml → test_parser.py</text>
  <text x="327" y="128" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11" fill="#1e293b">Reachable from active CI DAG</text>
  <rect x="317" y="148" width="226" height="54" rx="5" fill="#fef3c7" stroke="#d97706"/>
  <text x="327" y="167" font-family="ui-monospace,Menlo,monospace" font-size="11" font-weight="700" fill="#b45309">scripts/orphan_release.py</text>
  <text x="327" y="184" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11" fill="#1e293b">0 Workflow &amp; 0 import refs (SKIP)</text>
  <text x="315" y="232" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11.5" fill="#1e293b">+ hidden GOVERNANCE.md roles</text>
  <text x="315" y="250" font-family="ui-monospace,Menlo,monospace" font-size="11.5" font-weight="700" fill="#1c5d99">Measured: {hot_ms:.2f} ms (c039a1b2)</text>

  <rect x="578" y="50" width="258" height="214" rx="8" fill="#ffffff" stroke="#047857" stroke-width="1.5"/>
  <text x="592" y="74" font-family="ui-monospace,Menlo,monospace" font-size="11.5" font-weight="700" fill="#047857">3. ISSUE-AUTHOR BATCHES</text>
  <rect x="594" y="92" width="226" height="44" rx="5" fill="#e7f6ef" stroke="#047857"/>
  <text x="604" y="111" font-family="ui-monospace,Menlo,monospace" font-size="11" font-weight="700" fill="#0f172a">(:Person)-[:AUTHORED]→(:Issue)</text>
  <text x="604" y="128" font-family="ui-monospace,Menlo,monospace" font-size="10.5" fill="#047857">+ indexed i.author (v0.3.9)</text>
  <rect x="594" y="148" width="226" height="54" rx="5" fill="#f0f4f8" stroke="#94a3b8"/>
  <text x="604" y="167" font-family="ui-monospace,Menlo,monospace" font-size="11" font-weight="700" fill="#0f172a">Issue-only fuzzing cohort</text>
  <text x="604" y="184" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11" fill="#1e293b">5 open issues · 0 PRs surfaced</text>
  <text x="592" y="232" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11.5" fill="#1e293b">CLI table, JSON, handoff &amp; MCP</text>
  <text x="592" y="250" font-family="ui-monospace,Menlo,monospace" font-size="11.5" font-weight="700" fill="#047857">Measured: {fuzz_ms:.2f} ms (c039a1b2)</text>
</svg>
"""


def _primary_capsule_id(capsule_rows: dict[str, list[dict[str, str]]]) -> str:
    if not capsule_rows:
        raise ContractError("No capsules loaded for SVG generation")
    return next(iter(capsule_rows))


def _resolve_part_key(
    capsule_rows: dict[str, list[dict[str, str]]],
    cid: str,
    arm: str,
    scale: str,
    layout: str,
) -> str:
    """Support both native sqlbenchdag ({arm}_{layout}_{scale}) and legacy ({arm}_{scale}_{layout}) keys."""
    existing = {r.get("Partition", "") for r in capsule_rows.get(cid, [])}
    candidates = [f"{arm}_{layout}_{scale}", f"{arm}_{scale}_{layout}"]
    if layout == "lance_v2":
        candidates.append(f"{arm}_rg1m_{scale}")
    for cand in candidates:
        if cand in existing:
            return cand
    raise ContractError(f"Partition not found in capsule {cid} for ({arm}, {scale}, {layout})")


def _s3_rtt_label(capsule_meta: dict[str, dict[str, Any]] | None, cid: str) -> str:
    meta = (capsule_meta or {}).get(cid, {})
    rtt = (meta.get("s3_head_rtt_ms") or {}).get("median_ms")
    if rtt is None:
        rtt = (meta.get("s3_info") or {}).get("warm_head_rtt_median_ms")
    if rtt is not None:
        return f"Same-Region AWS S3 ({float(rtt):.2f} ms RTT)"
    return "Same-Region AWS S3"


def _svg_bluesky_rg_scaling(
    capsule_rows: dict[str, list[dict[str, str]]],
    capsule_meta: dict[str, dict[str, Any]] | None = None,
) -> str:
    cid = _primary_capsule_id(capsule_rows)
    scales = ["1m", "4m", "8m", "16m"]
    rgs = [
        ("rg64k", "rg64k (245 RGs @ 16M)", "#1c5d99"),
        ("rg256k", "rg256k (62 RGs @ 16M)", "#047857"),
        ("rg1m", "rg1m (16 RGs @ 16M)", "#b45309"),
    ]
    panels = []
    for arm, ptitle in (("nvme_cold", "Cold Local NVMe (drop_caches=3)"), ("s3_same_region", _s3_rtt_label(capsule_meta, cid))):
        series = []
        for rg, label, color in rgs:
            vals = [
                _select_cell(
                    capsule_rows,
                    {
                        "capsule": cid,
                        "partition": _resolve_part_key(capsule_rows, cid, arm, sc, rg),
                        "engine": "dfv",
                        "query": "q1",
                        "column": "Duration",
                    },
                )
                for sc in scales
            ]
            series.append(LineSeries(id=rg, label=label, color=color, values=vals, displays=[_fmt_sec(v) for v in vals]))
        panels.append(LinePanel(title=ptitle, series=series))

    spec = MultiPanelLineChartSpec(
        title=f"Bluesky 1M→16M Scaling (dfv Q1 · Cold ABBA Median · {cid})",
        aria_label="Bluesky dfv Q1 scaling from 1M to 16M rows across rg64k, rg256k, and rg1m on cold NVMe and same-region S3",
        x_labels=[s.upper() for s in scales],
        legend=[LegendItem(label=lbl, color=col) for _, lbl, col in rgs],
        panels=panels,
        y_unit="s",
    )
    return render_multi_panel_line_svg(spec)


def _svg_bluesky_rss_tax(
    capsule_rows: dict[str, list[dict[str, str]]],
    capsule_meta: dict[str, dict[str, Any]] | None = None,
) -> str:
    cid = _primary_capsule_id(capsule_rows)
    has_q2 = any(r.get("_query") == "q2" for r in capsule_rows.get(cid, []))
    if has_q2:
        rows_spec = [
            ("DuckDB 2.0 · NVMe Cold (Q1)", "nvme_cold", "duckdb_2_0", "q1"),
            ("DuckDB 2.0 · Same-Region S3 (Q1)", "s3_same_region", "duckdb_2_0", "q1"),
            ("DuckDB 2.0 · NVMe Cold (Q2)", "nvme_cold", "duckdb_2_0", "q2"),
            ("DuckDB 2.0 · Same-Region S3 (Q2)", "s3_same_region", "duckdb_2_0", "q2"),
            ("dfv · NVMe Cold (Q2 · wait4*)", "nvme_cold", "dfv", "q2"),
        ]
    else:
        rows_spec = [
            ("dfv · NVMe Cold (Q1)", "nvme_cold", "dfv", "q1"),
            ("dfv · Same-Region S3 (Q1)", "s3_same_region", "dfv", "q1"),
            ("dfv · NVMe Cold (Q4)", "nvme_cold", "dfv", "q4"),
            ("DuckDB 2.0 · NVMe Cold (Q1)", "nvme_cold", "duckdb_2_0", "q1"),
            ("DuckDB 2.0 · Same-Region S3 (Q1)", "s3_same_region", "duckdb_2_0", "q1"),
        ]
    groups = []
    for label, arm, eng, q in rows_spec:
        r64 = _select_cell(capsule_rows, {"capsule": cid, "partition": _resolve_part_key(capsule_rows, cid, arm, "16m", "rg64k"), "engine": eng, "query": q, "column": "Peak_RSS_MB"})
        r256 = _select_cell(capsule_rows, {"capsule": cid, "partition": _resolve_part_key(capsule_rows, cid, arm, "16m", "rg256k"), "engine": eng, "query": q, "column": "Peak_RSS_MB"})
        r1m = _select_cell(capsule_rows, {"capsule": cid, "partition": _resolve_part_key(capsule_rows, cid, arm, "16m", "rg1m"), "engine": eng, "query": q, "column": "Peak_RSS_MB"})
        groups.append(
            BarGroup(
                label=label,
                bars=[
                    BarValue(value=r64, display=f"{r64:,.0f} MB", color="#1c5d99", tooltip=f"{label} · rg64k: {r64:,.0f} MB"),
                    BarValue(value=r256, display=f"{r256:,.0f} MB", color="#047857", tooltip=f"{label} · rg256k: {r256:,.0f} MB"),
                    BarValue(value=r1m, display=f"{r1m:,.0f} MB", color="#b45309", tooltip=f"{label} · rg1m: {r1m:,.0f} MB"),
                ],
            )
        )

    spec = GroupedBarChartSpec(
        title=f"Hidden Memory Tax at 16M Rows: Peak RSS Across Row-Group Sizes & S3 ({cid})",
        aria_label="Peak RSS memory tax at 16M rows across rg64k, rg256k, and rg1m for DuckDB 2.0 and dfv",
        legend=[
            LegendItem(label="rg64k (245 RGs)", color="#1c5d99"),
            LegendItem(label="rg256k (62 RGs)", color="#047857"),
            LegendItem(label="rg1m (16 RGs)", color="#b45309"),
        ],
        groups=groups,
        bar_height=11,
        bar_gap=4,
        mono_labels=False,
    )
    return render_grouped_bar_svg(spec)


def _svg_clickbench_s3_rg_cliff(
    capsule_rows: dict[str, list[dict[str, str]]],
    capsule_meta: dict[str, dict[str, Any]] | None = None,
) -> str:
    cid = _primary_capsule_id(capsule_rows)
    queries = [
        ("q1", "Q1 (1-col filter)"),
        ("q9", "Q9 (4-col group + distinct)"),
        ("q19", "Q19 (UserID lookup)"),
        ("q20", "Q20 (URL LIKE scan)"),
    ]
    series = [
        ("DataFusion 56 · rg64k (245 RGs)", "rg64k", "datafusion", "#dc2626"),
        ("DataFusion 56 · rg1m (16 RGs)", "rg1m", "datafusion", "#1c5d99"),
        ("DuckDB 2.0 · rg1m (same Parquet)", "rg1m", "duckdb_2_0", "#047857"),
        ("Lance 15 · v2.2 (16 frags)", "lance_v2", "lance", "#b45309"),
    ]
    groups = []
    cliffs: list[float] = []
    for qid, qlabel in queries:
        vals = [
            _select_cell(
                capsule_rows,
                {
                    "capsule": cid,
                    "partition": _resolve_part_key(capsule_rows, cid, "s3_same_region", "16m", layout),
                    "engine": eng,
                    "query": qid,
                    "column": "Duration",
                },
            )
            for _, layout, eng, _ in series
        ]
        cliffs.append(vals[0] / vals[1])
        bars = []
        for j, (slabel, _, _, color) in enumerate(series):
            extra = f" ({vals[0] / vals[1]:.2f}× vs rg64k)" if j == 1 else ""
            disp = f"{_fmt_sec(vals[j])}{extra}"
            bars.append(BarValue(value=vals[j], display=disp, color=color, tooltip=f"{qlabel} · {slabel}: {disp}"))
        groups.append(BarGroup(label=qlabel, bars=bars))

    spec = GroupedBarChartSpec(
        title=f"ClickBench 16M on Same-Region S3: {min(cliffs):.1f}×–{max(cliffs):.1f}× Parquet Footer Cliff vs. Lance v2.2 ({cid})",
        aria_label="ClickBench 16M same-region S3 latency showing Parquet rg64k vs rg1m cliff against DuckDB 2.0 and Lance v2.2",
        legend=[LegendItem(label=lbl, color=col) for lbl, _, _, col in series],
        groups=groups,
        bar_height=12,
        bar_gap=4,
        mono_labels=True,
    )
    return render_grouped_bar_svg(spec)


def _svg_clickbench_q23_engine_gap(
    capsule_rows: dict[str, list[dict[str, str]]],
    capsule_meta: dict[str, dict[str, Any]] | None = None,
) -> str:
    cid = _primary_capsule_id(capsule_rows)
    lanes = [
        ("DuckDB 2.0 · rg256k", "duckdb_2_0", "rg256k", "#047857"),
        ("DuckDB 2.0 · rg64k", "duckdb_2_0", "rg64k", "#059669"),
        ("DuckDB 2.0 · rg1m", "duckdb_2_0", "rg1m", "#10b981"),
        ("DataFusion 56 · rg64k", "datafusion", "rg64k", "#1c5d99"),
        ("Lance 15 · v2.2", "lance", "lance_v2", "#b45309"),
        ("DataFusion 56 · rg256k", "datafusion", "rg256k", "#2563eb"),
        ("DataFusion 56 · rg1m", "datafusion", "rg1m", "#dc2626"),
    ]
    rows = []
    for label, eng, layout, color in lanes:
        nv_part = _resolve_part_key(capsule_rows, cid, "nvme_cold", "16m", layout)
        s3_part = _resolve_part_key(capsule_rows, cid, "s3_same_region", "16m", layout)
        nv = _select_cell(capsule_rows, {"capsule": cid, "partition": nv_part, "engine": eng, "query": "q23", "column": "Duration"})
        s3 = _select_cell(capsule_rows, {"capsule": cid, "partition": s3_part, "engine": eng, "query": "q23", "column": "Duration"})
        rss = _select_cell(capsule_rows, {"capsule": cid, "partition": s3_part, "engine": eng, "query": "q23", "column": "Peak_RSS_MB"})
        rows.append(
            PairedBarRow(
                label=label,
                top_value=nv,
                top_display=f"{_fmt_sec(nv)} NVMe",
                bottom_value=s3,
                bottom_display=f"{_fmt_sec(s3)} S3 · {rss:,.0f} MB",
                bottom_color=color,
            )
        )

    spec = PairedBarChartSpec(
        title=f"Q23 (SELECT * All 105 Cols + LIKE + Top-10) at 16M Rows: NVMe Cold vs. S3 ({cid})",
        aria_label="ClickBench 16M Q23 SELECT * 105-column latency across all 7 engine and layout lanes on cold NVMe and same-region S3",
        top_legend="Cold NVMe (top bar)",
        bottom_legend="Same-Region S3 + VmHWM Peak RSS (bottom bar)",
        rows=rows,
    )
    return render_paired_bar_svg(spec)


def _svg_sqlbenchdag_pipeline(
    capsule_rows: dict[str, list[dict[str, str]]],
    capsule_meta: dict[str, dict[str, Any]] | None = None,
) -> str:
    inv = ((capsule_meta or {}).get("a40d01f1") or {}).get("inventory") or {}
    caps = int(inv.get("published_capsules", 23))
    engs = int(inv.get("registered_engines", 14))
    suites = int(inv.get("sql_suites", 20))
    mcps = int(inv.get("mcp_tools", 16))
    runs = int(inv.get("flagship_cloud_runs", 2736))
    plans = int(inv.get("flagship_explain_plans", 912))
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 860 392" role="img" aria-label="sqlbenchdag contract-to-page data modeling pipeline from YAML contract to benchplot and compiled study pages">
  <rect width="860" height="392" rx="10" fill="#f8f9f5" stroke="#cbd5e1"/>
  <text x="24" y="28" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="14.5" font-weight="700" fill="#0f172a">Contract-to-Page Data Modeling Pipeline (sqlbenchdag v0.4.0 → benchplot → Static Study)</text>
  <text x="24" y="47" font-family="ui-monospace,Menlo,monospace" font-size="11" fill="#334155">One content-addressed pipeline — zero ad-hoc scripts, zero hand-typed numbers</text>

  <rect x="24" y="66" width="250" height="130" rx="8" fill="#ffffff" stroke="#1c5d99" stroke-width="1.5"/>
  <text x="36" y="88" font-family="ui-monospace,Menlo,monospace" font-size="11" font-weight="700" fill="#1c5d99">01 · YAML CONTRACT</text>
  <text x="36" y="112" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11" fill="#0f172a">Declarative experiment.yaml</text>
  <text x="36" y="130" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11" fill="#1e293b">Cartesian matrix × SQL suite</text>
  <text x="36" y="148" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11" fill="#1e293b">Tier, cache &amp; layout assertions</text>
  <text x="36" y="176" font-family="ui-monospace,Menlo,monospace" font-size="10.5" font-weight="700" fill="#1c5d99">{engs} engines · {suites} suites</text>

  <line x1="274" y1="131" x2="294" y2="131" stroke="#1c5d99" stroke-width="2.2"/>
  <polygon points="294,125 304,131 294,137" fill="#1c5d99"/>

  <rect x="305" y="66" width="250" height="130" rx="8" fill="#ffffff" stroke="#4f46e5" stroke-width="1.5"/>
  <text x="317" y="88" font-family="ui-monospace,Menlo,monospace" font-size="11" font-weight="700" fill="#4f46e5">02 · CONTENT-ADDRESSED ID</text>
  <text x="317" y="112" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11" fill="#0f172a">SHA-256 fingerprint over:</text>
  <text x="317" y="130" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11" fill="#1e293b">YAML (excl. meta) + norm SQL</text>
  <text x="317" y="148" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11" fill="#1e293b">+ AST-normalized runner .py</text>
  <text x="317" y="176" font-family="ui-monospace,Menlo,monospace" font-size="10.5" font-weight="700" fill="#4f46e5">Change method → new 8-hex ID</text>

  <line x1="555" y1="131" x2="575" y2="131" stroke="#4f46e5" stroke-width="2.2"/>
  <polygon points="575,125 585,131 575,137" fill="#4f46e5"/>

  <rect x="586" y="66" width="250" height="130" rx="8" fill="#ffffff" stroke="#047857" stroke-width="1.5"/>
  <text x="598" y="88" font-family="ui-monospace,Menlo,monospace" font-size="11" font-weight="700" fill="#047857">03 · DAGSTER MATRIX ENGINE</text>
  <text x="598" y="112" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11" fill="#0f172a">Isolated uv workers / Docker</text>
  <text x="598" y="130" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11" fill="#1e293b">Cold drop_caches=3 + ABBA</text>
  <text x="598" y="148" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11" fill="#1e293b">Local NVMe &amp; live AWS S3</text>
  <text x="598" y="176" font-family="ui-monospace,Menlo,monospace" font-size="10.5" font-weight="700" fill="#047857">VmHWM RSS + init_seconds</text>

  <polyline fill="none" stroke="#64748b" stroke-width="2" points="711,196 711,211 149,211 149,220"/>
  <polygon points="143,218 149,226 155,218" fill="#64748b"/>

  <rect x="24" y="226" width="250" height="130" rx="8" fill="#ffffff" stroke="#b45309" stroke-width="1.5"/>
  <text x="36" y="248" font-family="ui-monospace,Menlo,monospace" font-size="11" font-weight="700" fill="#b45309">04 · FAIL-CLOSED GATES</text>
  <text x="36" y="272" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11" fill="#0f172a">Host Quietness (CPU/Load/RAM)</text>
  <text x="36" y="290" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11" fill="#1e293b">Cross-engine SHA-256 parity</text>
  <text x="36" y="308" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11" fill="#1e293b">Pilot anomaly + EXPLAIN audit</text>
  <text x="36" y="336" font-family="ui-monospace,Menlo,monospace" font-size="10.5" font-weight="700" fill="#b45309">0 DNFs · 0 parity mismatches</text>

  <line x1="274" y1="291" x2="294" y2="291" stroke="#b45309" stroke-width="2.2"/>
  <polygon points="294,285 304,291 294,297" fill="#b45309"/>

  <rect x="305" y="226" width="250" height="130" rx="8" fill="#ffffff" stroke="#0f172a" stroke-width="1.6"/>
  <text x="317" y="248" font-family="ui-monospace,Menlo,monospace" font-size="11" font-weight="700" fill="#0f172a">05 · SEALED CAPSULE</text>
  <text x="317" y="272" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11" fill="#0f172a">12 canonical files per run ID</text>
  <text x="317" y="290" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11" fill="#1e293b">CSV, raw_runs, explain/, cube</text>
  <text x="317" y="308" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11" fill="#1e293b">Cross-OS SHA-256 seal (+ OTS)</text>
  <text x="317" y="336" font-family="ui-monospace,Menlo,monospace" font-size="10.5" font-weight="700" fill="#047857">{caps} published capsules</text>

  <line x1="555" y1="291" x2="575" y2="291" stroke="#0f172a" stroke-width="2.2"/>
  <polygon points="575,285 585,291 575,297" fill="#0f172a"/>

  <rect x="586" y="226" width="250" height="130" rx="8" fill="#ffffff" stroke="#1c5d99" stroke-width="1.5"/>
  <text x="598" y="248" font-family="ui-monospace,Menlo,monospace" font-size="11" font-weight="700" fill="#1c5d99">06 · COMPILED OUTPUTS</text>
  <text x="598" y="272" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11" fill="#0f172a">benchplot Web Component</text>
  <text x="598" y="290" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11" fill="#1e293b">sqlbench-mcp ({mcps} agent tools)</text>
  <text x="598" y="308" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11" fill="#1e293b">build_studies.py static HTML</text>
  <text x="598" y="336" font-family="ui-monospace,Menlo,monospace" font-size="10.5" font-weight="700" fill="#1c5d99">Parity-tested at build time</text>

  <text x="24" y="378" font-family="ui-monospace,Menlo,monospace" font-size="10.5" fill="#475569">Flagship EC2/S3 proof (04495d5c + 81c8db87): {runs:,} cold ABBA runs · {plans} verbatim EXPLAIN ANALYZE plans · 0 DNFs</text>
</svg>
"""


def _svg_sqlbenchdag_capsule_contract(
    capsule_rows: dict[str, list[dict[str, str]]],
    capsule_meta: dict[str, dict[str, Any]] | None = None,
) -> str:
    v03 = _select_cell(
        capsule_rows,
        {"capsule": "a40d01f1", "partition": "verify_capsule_04495d5c", "engine": "sqlbenchdag_v0_4_0", "column": "Duration"},
    ) * 1000.0
    v04 = _select_cell(
        capsule_rows,
        {"capsule": "a40d01f1", "partition": "verify_capsule_81c8db87", "engine": "sqlbenchdag_v0_4_0", "column": "Duration"},
    ) * 1000.0
    inv = ((capsule_meta or {}).get("a40d01f1") or {}).get("inventory") or {}
    mcps = int(inv.get("mcp_tools", 16))
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 860 356" role="img" aria-label="Tamper-evident sqlbenchdag capsule directory schema feeding four zero-trust consumers">
  <rect width="860" height="356" rx="10" fill="#f8f9f5" stroke="#cbd5e1"/>
  <text x="24" y="28" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="14.5" font-weight="700" fill="#0f172a">Tamper-Evident Capsule Contract &amp; Four Zero-Trust Consumers (sqlbenchdag v0.4.0)</text>
  <text x="24" y="47" font-family="ui-monospace,Menlo,monospace" font-size="11" fill="#334155">12 canonical files per sealed capsule — verified offline without cloning the repo</text>

  <rect x="24" y="66" width="270" height="266" rx="8" fill="#ffffff" stroke="#94a3b8" stroke-width="1.5"/>
  <text x="36" y="88" font-family="ui-monospace,Menlo,monospace" font-size="11" font-weight="700" fill="#334155">CAPSULE (results/&lt;8-hex&gt;/)</text>

  <rect x="36" y="102" width="246" height="64" rx="6" fill="#e6f0fa" stroke="#1c5d99"/>
  <text x="46" y="119" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11" font-weight="700" fill="#1c5d99">1. Data &amp; Matrix</text>
  <text x="46" y="137" font-family="ui-monospace,Menlo,monospace" font-size="10.5" fill="#0f172a">&lt;id&gt;.csv · raw_runs.csv</text>
  <text x="46" y="154" font-family="ui-monospace,Menlo,monospace" font-size="10.5" fill="#1e293b">fragments/ · data_stats/</text>

  <rect x="36" y="176" width="246" height="64" rx="6" fill="#e7f6ef" stroke="#047857"/>
  <text x="46" y="193" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11" font-weight="700" fill="#047857">2. Provenance &amp; Plans</text>
  <text x="46" y="211" font-family="ui-monospace,Menlo,monospace" font-size="10.5" fill="#0f172a">experiment_config.yaml</text>
  <text x="46" y="228" font-family="ui-monospace,Menlo,monospace" font-size="10.5" fill="#1e293b">metadata · queries/ · explain/</text>

  <rect x="36" y="250" width="246" height="68" rx="6" fill="#fef3c7" stroke="#d97706"/>
  <text x="46" y="267" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11" font-weight="700" fill="#b45309">3. Seals &amp; Exports</text>
  <text x="46" y="285" font-family="ui-monospace,Menlo,monospace" font-size="10.5" fill="#0f172a">integrity.seal (+ .ots)</text>
  <text x="46" y="302" font-family="ui-monospace,Menlo,monospace" font-size="10.5" fill="#1e293b">cube.json · README · .html</text>

  <line x1="296" y1="199" x2="316" y2="199" stroke="#047857" stroke-width="2.2"/>
  <polygon points="316,193 326,199 316,205" fill="#047857"/>

  <rect x="328" y="102" width="164" height="194" rx="10" fill="#0f172a" stroke="#047857" stroke-width="2"/>
  <text x="410" y="132" text-anchor="middle" font-family="ui-monospace,Menlo,monospace" font-size="12.5" font-weight="700" fill="#34d399">integrity.seal</text>
  <text x="410" y="154" text-anchor="middle" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11.5" font-weight="700" fill="#f8fafc">SHA-256 Digest</text>
  <line x1="346" y1="168" x2="474" y2="168" stroke="#334155"/>
  <text x="410" y="190" text-anchor="middle" font-family="ui-monospace,Menlo,monospace" font-size="10.5" fill="#cbd5e1">Sorted POSIX Paths</text>
  <text x="410" y="210" text-anchor="middle" font-family="ui-monospace,Menlo,monospace" font-size="10.5" fill="#cbd5e1">All Capsule Bytes</text>
  <text x="410" y="230" text-anchor="middle" font-family="ui-monospace,Menlo,monospace" font-size="10.5" fill="#cbd5e1">Cross-OS Canonical</text>
  <text x="410" y="256" text-anchor="middle" font-family="ui-monospace,Menlo,monospace" font-size="10.5" fill="#fde68a">Optional Bitcoin</text>
  <text x="410" y="276" text-anchor="middle" font-family="ui-monospace,Menlo,monospace" font-size="10.5" fill="#fde68a">OpenTimestamps</text>

  <line x1="494" y1="142" x2="526" y2="94" stroke="#1c5d99" stroke-width="2"/>
  <line x1="494" y1="176" x2="526" y2="162" stroke="#047857" stroke-width="2"/>
  <line x1="494" y1="212" x2="526" y2="230" stroke="#4f46e5" stroke-width="2"/>
  <line x1="494" y1="246" x2="526" y2="298" stroke="#b45309" stroke-width="2"/>

  <rect x="528" y="66" width="308" height="56" rx="7" fill="#ffffff" stroke="#1c5d99" stroke-width="1.5"/>
  <text x="542" y="87" font-family="ui-monospace,Menlo,monospace" font-size="11.5" font-weight="700" fill="#1c5d99">1. Offline CLI (uvx verify)</text>
  <text x="542" y="107" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11" fill="#1e293b">Zero-clone check ({v03:.1f} ms / {v04:.1f} ms)</text>

  <rect x="528" y="134" width="308" height="56" rx="7" fill="#ffffff" stroke="#047857" stroke-width="1.5"/>
  <text x="542" y="155" font-family="ui-monospace,Menlo,monospace" font-size="11.5" font-weight="700" fill="#047857">2. benchplot Web Component</text>
  <text x="542" y="175" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11" fill="#1e293b">Slices cube.json · SVG/CSV &amp; Explorer</text>

  <rect x="528" y="202" width="308" height="56" rx="7" fill="#ffffff" stroke="#4f46e5" stroke-width="1.5"/>
  <text x="542" y="223" font-family="ui-monospace,Menlo,monospace" font-size="11.5" font-weight="700" fill="#4f46e5">3. sqlbench-mcp ({mcps} Tools)</text>
  <text x="542" y="243" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11" fill="#1e293b">15 in-process ASGI read + 1 API submit</text>

  <rect x="528" y="270" width="308" height="56" rx="7" fill="#ffffff" stroke="#b45309" stroke-width="1.5"/>
  <text x="542" y="291" font-family="ui-monospace,Menlo,monospace" font-size="11.5" font-weight="700" fill="#b45309">4. Static Study Compiler</text>
  <text x="542" y="311" font-family="-apple-system,Helvetica,Arial,sans-serif" font-size="11" fill="#1e293b">Compiles KPIs, SVGs &amp; tables from CSVs</text>
</svg>
"""


def _render_generated_svg(
    svg_kind: str,
    capsule_rows: dict[str, list[dict[str, str]]],
    capsule_meta: dict[str, dict[str, Any]] | None = None,
) -> str:
    if svg_kind == "shredding_architecture":
        return _svg_shredding_diagram(capsule_rows)
    if svg_kind == "variant_read_comparison":
        return _svg_variant_read_comparison(capsule_rows)
    if svg_kind == "variant_write_frontier":
        return _svg_variant_write_frontier(capsule_rows)
    if svg_kind == "variant_rg_ucurve":
        return _svg_variant_rg_ucurve(capsule_rows)
    if svg_kind == "quack_thread_probe":
        return _svg_quack_thread_probe(capsule_rows)
    if svg_kind == "contribeross_graph_schema":
        return _svg_contribeross_graph_schema()
    if svg_kind == "contribeross_surfaces":
        return _svg_contribeross_surfaces()
    if svg_kind == "contribeross_dag_audit":
        return _svg_contribeross_dag_audit(capsule_rows)
    if svg_kind == "sqlbenchdag_pipeline":
        return _svg_sqlbenchdag_pipeline(capsule_rows, capsule_meta)
    if svg_kind == "sqlbenchdag_capsule_contract":
        return _svg_sqlbenchdag_capsule_contract(capsule_rows, capsule_meta)
    if svg_kind == "bluesky_rg_scaling":
        return _svg_bluesky_rg_scaling(capsule_rows, capsule_meta)
    if svg_kind == "bluesky_rss_tax":
        return _svg_bluesky_rss_tax(capsule_rows, capsule_meta)
    if svg_kind == "clickbench_s3_rg_cliff":
        return _svg_clickbench_s3_rg_cliff(capsule_rows, capsule_meta)
    if svg_kind == "clickbench_q23_engine_gap":
        return _svg_clickbench_q23_engine_gap(capsule_rows, capsule_meta)
    raise ContractError(f"Unsupported svg_kind {svg_kind!r}")


# ---------------------------------------------------------------------------
# CSV-Backed HTML Table Renderers (including generic zero-code renderer)
# ---------------------------------------------------------------------------


def _fmt_generic_cell(raw: str, fmt: str) -> tuple[str, bool]:
    if fmt == "code":
        return f"<code>{html.escape(raw)}</code>", False
    if fmt == "sec":
        return _fmt_sec(float(raw)), True
    if fmt == "ms":
        return f"{float(raw) * 1000:.2f} ms", True
    if fmt == "sec3":
        return f"{float(raw):.3f} s", True
    if fmt == "mib":
        return f"{int(raw) / (1024 * 1024):.1f} MiB", True
    if fmt == "int":
        return f"{int(float(raw)):,}", True
    if fmt == "float1":
        return f"{float(raw):.1f}", True
    return html.escape(raw), False


def _render_csv_table(
    block: dict[str, Any],
    capsule_rows: dict[str, list[dict[str, str]]],
    capsule_meta: dict[str, dict[str, Any]] | None = None,
) -> str:
    kind = block["table_kind"]
    cid = block["capsule"]

    if kind == "generic":
        cols = block.get("columns") or []
        if not cols:
            raise ContractError(f"generic csv_table for capsule {cid!r} requires non-empty columns")
        rows = list(capsule_rows[cid])
        sort_by = block.get("sort_by") or []
        if sort_by:
            rows.sort(key=lambda r: tuple(r.get(k, "") for k in sort_by))
        th_cells = []
        for c in cols:
            is_num = c.get("format", "text") in {"sec", "ms", "sec3", "mib", "int", "float1"}
            th_cells.append(f'<th{" class=\"num\"" if is_num else ""}>{html.escape(c["label"])}</th>')
        tr_rows = []
        for r in rows:
            tds = []
            for c in cols:
                formatted, is_num = _fmt_generic_cell(r.get(c["key"], ""), c.get("format", "text"))
                tds.append(f'<td{" class=\"num\"" if is_num else ""}>{formatted}</td>')
            tr_rows.append(f"<tr>{''.join(tds)}</tr>")
        heading = f'<h4>{html.escape(block["title"])}</h4>' if block.get("title") else ""
        return (
            f'{heading}<div class="table-wrap"><table class="data-table"><thead><tr>'
            f'{"".join(th_cells)}</tr></thead><tbody>{"".join(tr_rows)}</tbody></table></div>'
        )

    if kind == "variant_read_summary":
        nat_cid = block["secondary_capsule"]
        prefix = block.get("partition", "snappy_rg64k")
        rows_html = []
        for q in VARIANT_QUERIES:
            dfv_u = _select_cell(capsule_rows, {"capsule": cid, "partition": f"{prefix}_unshredded", "engine": "dfv", "query": q, "column": "Duration"})
            dfv_s = _select_cell(capsule_rows, {"capsule": cid, "partition": f"{prefix}_sparse", "engine": "dfv", "query": q, "column": "Duration"})
            d15_s = _select_cell(capsule_rows, {"capsule": cid, "partition": f"{prefix}_sparse", "engine": "duckdb_1_5", "query": q, "column": "Duration"})
            d20_s = _select_cell(capsule_rows, {"capsule": cid, "partition": f"{prefix}_sparse", "engine": "duckdb_2_0", "query": q, "column": "Duration"})
            nat = _select_cell(capsule_rows, {"capsule": nat_cid, "partition": "snappy_rg64k_unshredded", "engine": "duckdb_2_0", "query": q, "column": "Duration"})
            sp = dfv_u / dfv_s
            is_cliff = q in ("q2", "q7")
            timing_cls = "timing-row cliff-row" if is_cliff else "timing-row"
            wl_cls = "workload-row cliff-row" if is_cliff else "workload-row"
            rows_html.append(
                f'<tr class="{timing_cls}">'
                f'<td rowspan="2" class="q-cell"><code>{q.upper()}</code></td>'
                f'<td class="num">{_fmt_sec(dfv_u)}</td>'
                f'<td class="num"><strong>{_fmt_sec(dfv_s)}</strong> ({sp:.2f}×)</td>'
                f'<td class="num">{_fmt_sec(d15_s)}</td>'
                f'<td class="num">{_fmt_sec(d20_s)}</td>'
                f'<td class="num"><strong>{_fmt_sec(nat)}</strong></td>'
                "</tr>"
                f'<tr class="{wl_cls}">'
                f'<td colspan="5"><span class="wl-label">Workload:</span> {html.escape(VARIANT_QUERY_TITLES[q])}</td>'
                "</tr>"
            )
        return (
            '<div class="table-wrap"><table class="data-table grouped-read-table"><thead>'
            '<tr><th rowspan="2">Query</th>'
            f'<th colspan="5" class="group-hdr">Timing ({html.escape(prefix)}, 1M rows, mean of 3 reps) / Workload</th></tr>'
            '<tr><th class="num">dfv unshredded</th>'
            '<th class="num">dfv sparse (gain)</th><th class="num">DuckDB 1.5 ext</th>'
            '<th class="num">DuckDB 2.0 ext</th><th class="num">DuckDB 2.0 native</th></tr>'
            f'</thead><tbody>{"".join(rows_html)}</tbody></table></div>'
        )

    if kind in ("variant_write_matrix", "variant_fsync_check"):
        parsed = []
        for r in capsule_rows[cid]:
            codec, rg, shred = r["Partition"].split("_", 2)
            parsed.append((CODEC_ORDER.index(codec), RG_ORDER.index(rg), SHRED_ORDER.index(shred), codec, rg, shred, r))
        parsed.sort(key=lambda t: (t[0], t[1], t[2]))
        rows_html = []
        for _, _, _, codec, rg, shred, r in parsed:
            cls = ""
            if r["Partition"] == "zstd3_rg256k_sparse":
                cls = ' class="highlight"'
            elif r["Partition"] == "zstd3_rg256k_envelope":
                cls = ' class="cliff-row"'
            size_mib = int(r["Output_Bytes"]) / (1024 * 1024)
            rows_html.append(
                f"<tr{cls}><td><code>{html.escape(codec)}</code></td><td><code>{html.escape(rg)}</code></td>"
                f"<td><code>{html.escape(shred)}</code></td>"
                f'<td class="num">{float(r["Duration"]):.3f} s</td>'
                f'<td class="num">{float(r["Duration_Min"]):.3f}–{float(r["Duration_Max"]):.3f} s</td>'
                f'<td class="num">{size_mib:.1f} MiB</td>'
                f'<td class="num">{float(r["Peak_RSS_MB"]):.0f} MB</td></tr>'
            )
        title = "18-Cell Quiet-Host Write Matrix (5dd448c0)" if kind == "variant_write_matrix" else "NVMe fsync=true Durability Spot-Check (7c48de15)"
        return (
            f"<h4>{html.escape(title)}</h4>"
            '<div class="table-wrap"><table class="data-table"><thead><tr>'
            '<th>Codec</th><th>Row Group</th><th>Shredding</th>'
            '<th class="num">Mean Write</th><th class="num">Min–Max</th>'
            '<th class="num">File Size</th><th class="num">Peak RSS</th>'
            f'</tr></thead><tbody>{"".join(rows_html)}</tbody></table></div>'
        )

    if kind == "variant_rg_write_sweep":
        parsed = []
        for r in capsule_rows[cid]:
            _, rg, _ = r["Partition"].split("_", 2)
            parsed.append((RG_ORDER.index(rg), rg, r))
        parsed.sort(key=lambda t: t[0])
        rg_counts = {"rg16k": "64", "rg64k": "16", "rg128k": "8", "rg256k": "4", "rg1m": "1"}
        rows_html = []
        for _, rg, r in parsed:
            size_mib = int(r["Output_Bytes"]) / (1024 * 1024)
            cls = ' class="highlight"' if rg == "rg64k" else (' class="cliff-row"' if rg == "rg1m" else "")
            rows_html.append(
                f"<tr{cls}><td><code>{html.escape(rg)}</code></td><td class=\"num\">{rg_counts[rg]}</td>"
                f'<td class="num">{float(r["Duration"]):.3f} s</td>'
                f'<td class="num">{float(r["Duration_Min"]):.3f}–{float(r["Duration_Max"]):.3f} s</td>'
                f'<td class="num">{size_mib:.1f} MiB</td></tr>'
            )
        return (
            "<h4>5-Point Row-Group Write Sweep (02c9a581 · zstd3 + sparse)</h4>"
            '<div class="table-wrap"><table class="data-table"><thead><tr>'
            '<th>Row Group</th><th class="num">RGs (1M rows)</th><th class="num">Mean Write</th>'
            '<th class="num">Min–Max</th><th class="num">Output Size</th>'
            f'</tr></thead><tbody>{"".join(rows_html)}</tbody></table></div>'
        )

    if kind == "variant_rg_read_sweep":
        rows_html = []
        for q in VARIANT_QUERIES:
            vals = [
                _select_cell(capsule_rows, {"capsule": cid, "partition": f"zstd3_{rg}_sparse", "engine": "dfv", "query": q, "column": "Duration"})
                for rg in RG_ORDER
            ]
            d2_64 = _select_cell(capsule_rows, {"capsule": cid, "partition": "zstd3_rg64k_sparse", "engine": "duckdb_2_0", "query": q, "column": "Duration"})
            d2_1m = _select_cell(capsule_rows, {"capsule": cid, "partition": "zstd3_rg1m_sparse", "engine": "duckdb_2_0", "query": q, "column": "Duration"})
            cls = ' class="cliff-row"' if q == "q2" else ""
            cells = "".join(f'<td class="num">{_fmt_sec(v)}</td>' for v in vals)
            rows_html.append(
                f"<tr{cls}><td><code>{q.upper()}</code></td>{cells}"
                f'<td class="num">{_fmt_sec(d2_64)} → {_fmt_sec(d2_1m)}</td></tr>'
            )
        return (
            "<h4>Row-Group U-Curve Read Sweep (d60c474a · zstd3 + sparse · dfv &amp; DuckDB 2.0)</h4>"
            '<div class="table-wrap"><table class="data-table"><thead><tr>'
            '<th>Query</th><th class="num">dfv 16k</th><th class="num">dfv 64k</th><th class="num">dfv 128k</th>'
            '<th class="num">dfv 256k</th><th class="num">dfv 1M</th><th class="num">DuckDB 2.0 (64k → 1M)</th>'
            f'</tr></thead><tbody>{"".join(rows_html)}</tbody></table></div>'
        )

    if kind == "quack_head_to_head":
        rows_html = []
        for scale in QUACK_SCALES:
            d = _select_cell(capsule_rows, {"capsule": cid, "partition": scale, "engine": "duckdb", "column": "Duration"})
            qp = _select_cell(capsule_rows, {"capsule": cid, "partition": scale, "engine": "quack_pushdown", "column": "Duration"})
            pg = _select_cell(capsule_rows, {"capsule": cid, "partition": scale, "engine": "postgres", "column": "Duration"})
            cls = ' class="highlight"' if scale == "large" else ""
            rows_html.append(
                f"<tr{cls}><td><code>{QUACK_SCALE_LABELS[scale]}</code></td>"
                f'<td class="num">{_fmt_sec(d)}</td><td class="num">{_fmt_sec(qp)}</td>'
                f'<td class="num">{_fmt_sec(pg)}</td><td class="num"><strong>{pg / qp:.1f}×</strong></td></tr>'
            )
        return (
            "<h4>Quack Pushdown vs. PostgreSQL Head-to-Head (902d1277)</h4>"
            '<div class="table-wrap"><table class="data-table"><thead><tr>'
            '<th>Rows</th><th class="num">DuckDB in-proc</th><th class="num">Quack pushdown</th>'
            '<th class="num">PostgreSQL (Docker)</th><th class="num">Postgres / Pushdown</th>'
            f'</tr></thead><tbody>{"".join(rows_html)}</tbody></table></div>'
        )

    if kind == "quack_execution_modes":
        rows_html = []
        for scale in QUACK_SCALES:
            d = _select_cell(capsule_rows, {"capsule": cid, "partition": scale, "engine": "duckdb", "column": "Duration"})
            qp = _select_cell(capsule_rows, {"capsule": cid, "partition": scale, "engine": "quack_pushdown", "column": "Duration"})
            qa = _select_cell(capsule_rows, {"capsule": cid, "partition": scale, "engine": "quack", "column": "Duration"})
            cls = ' class="cliff-row"' if scale == "large" else ""
            rows_html.append(
                f"<tr{cls}><td><code>{QUACK_SCALE_LABELS[scale]}</code></td>"
                f'<td class="num">{_fmt_sec(d)}</td><td class="num">{_fmt_sec(qp)} ({qp / d:.1f}×)</td>'
                f'<td class="num"><strong>{_fmt_sec(qa)}</strong> ({qa / d:.1f}×)</td></tr>'
            )
        return (
            "<h4>Quack Execution Modes: Attach vs. Pushdown vs. In-Process (b8e2bfaf)</h4>"
            '<div class="table-wrap"><table class="data-table"><thead><tr>'
            '<th>Rows</th><th class="num">DuckDB in-proc</th><th class="num">Quack pushdown (ratio)</th>'
            '<th class="num">Quack attach (ratio)</th>'
            f'</tr></thead><tbody>{"".join(rows_html)}</tbody></table></div>'
        )

    if kind == "quack_thread_probe":
        rows_html = []
        for scale in ("medium", "large"):
            for t in (1, 2, 4, 8):
                part = f"{t}_{scale}"
                d = _select_cell(capsule_rows, {"capsule": cid, "partition": part, "engine": "duckdb", "column": "Duration"})
                qp = _select_cell(capsule_rows, {"capsule": cid, "partition": part, "engine": "quack_pushdown", "column": "Duration"})
                cls = ' class="highlight"' if (scale == "large" and t == 8) else ""
                rows_html.append(
                    f"<tr{cls}><td><code>{QUACK_SCALE_LABELS[scale]}</code></td><td class=\"num\">{t}</td>"
                    f'<td class="num">{_fmt_sec(d)}</td><td class="num">{_fmt_sec(qp)}</td>'
                    f'<td class="num">{qp / d:.2f}×</td></tr>'
                )
        return (
            "<h4>Thread-Scaling Probe (25b0e134 · 1M &amp; 10M Rows)</h4>"
            '<div class="table-wrap"><table class="data-table"><thead><tr>'
            '<th>Rows</th><th class="num">Client Threads</th><th class="num">DuckDB in-proc</th>'
            '<th class="num">Quack pushdown</th><th class="num">Pushdown / In-proc</th>'
            f'</tr></thead><tbody>{"".join(rows_html)}</tbody></table></div>'
        )

    if kind == "quack_selectivity":
        rows_html = []
        for scale in ("medium", "large"):
            for q_id, q_label in QUACK_SELECTIVITIES:
                d = _select_cell(capsule_rows, {"capsule": cid, "partition": scale, "engine": "duckdb", "query": q_id, "column": "Duration"})
                qp = _select_cell(capsule_rows, {"capsule": cid, "partition": scale, "engine": "quack_pushdown", "query": q_id, "column": "Duration"})
                qa = _select_cell(capsule_rows, {"capsule": cid, "partition": scale, "engine": "quack", "query": q_id, "column": "Duration"})
                pg = _select_cell(capsule_rows, {"capsule": cid, "partition": scale, "engine": "postgres", "query": q_id, "column": "Duration"})
                cls = ' class="cliff-row"' if (scale == "large" and q_id == "q_0_1_percent") else ""
                rows_html.append(
                    f"<tr{cls}><td><code>{QUACK_SCALE_LABELS[scale]}</code></td><td>{html.escape(q_label)}</td>"
                    f'<td class="num">{_fmt_sec(d)}</td><td class="num">{_fmt_sec(qp)}</td>'
                    f'<td class="num"><strong>{_fmt_sec(qa)}</strong> ({qa / qp:.1f}×)</td>'
                    f'<td class="num">{_fmt_sec(pg)}</td></tr>'
                )
        return (
            "<h4>Predicate Pushdown Selectivity Sweep (461beee8 · 48 cells)</h4>"
            '<div class="table-wrap"><table class="data-table"><thead><tr>'
            '<th>Rows</th><th>Selectivity</th><th class="num">DuckDB</th><th class="num">Quack pushdown</th>'
            '<th class="num">Quack attach (vs pushdown)</th><th class="num">PostgreSQL (B-tree)</th>'
            f'</tr></thead><tbody>{"".join(rows_html)}</tbody></table></div>'
        )

    if kind == "bluesky_16m_summary":
        present_qs = {r.get("_query", "") for r in capsule_rows.get(cid, [])}
        ordered_qs = [
            (q, q.upper())
            for q in ("q1", "q2", "q3", "q4", "q5", "q6", "q7")
            if q in present_qs
        ]
        rows_html = []
        for arm, arm_label in (("nvme_cold", "Cold NVMe"), ("s3_same_region", "Same-Region S3")):
            p64 = _resolve_part_key(capsule_rows, cid, arm, "16m", "rg64k")
            p256 = _resolve_part_key(capsule_rows, cid, arm, "16m", "rg256k")
            p1m = _resolve_part_key(capsule_rows, cid, arm, "16m", "rg1m")
            for qid, qlabel in ordered_qs:
                df64 = _select_cell(capsule_rows, {"capsule": cid, "partition": p64, "engine": "dfv", "query": qid, "column": "Duration"})
                df256 = _select_cell(capsule_rows, {"capsule": cid, "partition": p256, "engine": "dfv", "query": qid, "column": "Duration"})
                df1m = _select_cell(capsule_rows, {"capsule": cid, "partition": p1m, "engine": "dfv", "query": qid, "column": "Duration"})
                r1m = _select_cell(capsule_rows, {"capsule": cid, "partition": p1m, "engine": "dfv", "query": qid, "column": "Peak_RSS_MB"})
                dd64 = _select_cell(capsule_rows, {"capsule": cid, "partition": p64, "engine": "duckdb_2_0", "query": qid, "column": "Duration"})
                dd1m = _select_cell(capsule_rows, {"capsule": cid, "partition": p1m, "engine": "duckdb_2_0", "query": qid, "column": "Duration"})
                ddr1m = _select_cell(capsule_rows, {"capsule": cid, "partition": p1m, "engine": "duckdb_2_0", "query": qid, "column": "Peak_RSS_MB"})
                best_df = min(df64, df256, df1m)
                speedup = dd1m / df1m
                rows_html.append(
                    "<tr>"
                    f"<td>{html.escape(arm_label)}</td><td><code>{qlabel}</code></td>"
                    f'<td class="num">{"<strong>" + _fmt_sec(df64) + "</strong>" if df64 == best_df else _fmt_sec(df64)}</td>'
                    f'<td class="num">{"<strong>" + _fmt_sec(df256) + "</strong>" if df256 == best_df else _fmt_sec(df256)}</td>'
                    f'<td class="num">{"<strong>" + _fmt_sec(df1m) + "</strong>" if df1m == best_df else _fmt_sec(df1m)}<br><small>{r1m:,.0f} MB</small></td>'
                    f'<td class="num">{_fmt_sec(dd64)} → {_fmt_sec(dd1m)} ({speedup:.1f}×)<br><small>rg1m: {ddr1m:,.0f} MB</small></td>'
                    "</tr>"
                )
        return (
            f"<h4>16M Bluesky Summary ({html.escape(cid)} · Cold ABBA Median, Peak RSS &amp; DuckDB rg64k→rg1m)</h4>"
            '<div class="table-wrap"><table class="data-table"><thead><tr>'
            '<th>Storage Arm</th><th>Query</th><th class="num">dfv rg64k</th>'
            '<th class="num">dfv rg256k</th><th class="num">dfv rg1m</th><th class="num">DuckDB 2.0 (rg64k → rg1m · dfv lead)</th>'
            f'</tr></thead><tbody>{"".join(rows_html)}</tbody></table></div>'
        )

    if kind == "bluesky_physical_audit":
        meta = (capsule_meta or {}).get(cid, {})
        rows_html = []
        if meta.get("artifacts"):
            for art in meta["artifacts"]:
                rows_html.append(
                    "<tr>"
                    f'<td><code>{html.escape(art["scale"])}</code></td>'
                    f'<td><code>{html.escape(art["row_group"])}</code></td>'
                    f'<td class="num">{art["num_rows"]:,}</td>'
                    f'<td class="num"><strong>{art["num_row_groups"]}</strong></td>'
                    f'<td class="num">{art["min_rg_rows"]:,}–{art["max_rg_rows"]:,}</td>'
                    f'<td class="num">{art["file_mib"]:,.2f} MiB</td>'
                    f'<td class="num">{art["footer_kib"]:,.2f} KiB</td>'
                    "</tr>"
                )
        else:
            seen_files: set[tuple[int, int]] = set()
            unique_layouts: list[dict[str, Any]] = []
            for entry in meta.get("physical_layout", []):
                fkey = (int(entry["num_rows"]), int(entry["num_row_groups"]))
                if fkey in seen_files:
                    continue
                seen_files.add(fkey)
                unique_layouts.append(entry)
            unique_layouts.sort(key=lambda e: (int(e["num_rows"]), -int(e["num_row_groups"])))
            for art in unique_layouts:
                tokens = str(art.get("partition", "")).split("_")
                scale_tok = next((t for t in tokens if t in {"1m", "4m", "8m", "16m"}), f"{int(art['num_rows']) // 1_000_000}m")
                rg_tok = next((t for t in tokens if t.startswith("rg")), "—")
                rows_html.append(
                    "<tr>"
                    f'<td><code>{html.escape(scale_tok)}</code></td>'
                    f'<td><code>{html.escape(rg_tok)}</code></td>'
                    f'<td class="num">{int(art["num_rows"]):,}</td>'
                    f'<td class="num"><strong>{int(art["num_row_groups"])}</strong></td>'
                    f'<td class="num">{int(art["min_rows_per_rg"]):,}–{int(art["max_rows_per_rg"]):,}</td>'
                    f'<td class="num">{float(art["file_mib"]):,.2f} MiB</td>'
                    f'<td class="num">{float(art["footer_kib"]):,.2f} KiB</td>'
                    "</tr>"
                )
        return (
            f"<h4>Physical Parquet Audit (pq.ParquetFile · 12 Bluesky Variant Files · {html.escape(cid)})</h4>"
            '<div class="table-wrap"><table class="data-table"><thead><tr>'
            '<th>Scale</th><th>RG Knob</th><th class="num">Rows</th><th class="num">Actual RGs</th>'
            '<th class="num">Min–Max Rows/RG</th><th class="num">File MiB</th><th class="num">Footer KiB</th>'
            f'</tr></thead><tbody>{"".join(rows_html)}</tbody></table></div>'
        )

    if kind == "clickbench_16m_s3_summary":
        all_q_labels = [
            ("q0", "Q0 (COUNT(*) metadata)"),
            ("q1", "Q1 (1-col filter)"),
            ("q2", "Q2 (3-col global agg)"),
            ("q6", "Q6 (COUNT DISTINCT SearchPhrase)"),
            ("q9", "Q9 (4-col group)"),
            ("q19", "Q19 (UserID lookup)"),
            ("q20", "Q20 (URL LIKE)"),
            ("q23", "Q23 (SELECT * 105 cols)"),
        ]
        present_qs = {r.get("_query", "") for r in capsule_rows.get(cid, [])}
        q_labels = [(qid, lbl) for qid, lbl in all_q_labels if qid in present_qs]
        p64 = _resolve_part_key(capsule_rows, cid, "s3_same_region", "16m", "rg64k")
        p1m = _resolve_part_key(capsule_rows, cid, "s3_same_region", "16m", "rg1m")
        pln = _resolve_part_key(capsule_rows, cid, "s3_same_region", "16m", "lance_v2")
        rows_html = []
        for qid, qlabel in q_labels:
            df64 = _select_cell(capsule_rows, {"capsule": cid, "partition": p64, "engine": "datafusion", "query": qid, "column": "Duration"})
            df1m = _select_cell(capsule_rows, {"capsule": cid, "partition": p1m, "engine": "datafusion", "query": qid, "column": "Duration"})
            dd64 = _select_cell(capsule_rows, {"capsule": cid, "partition": p64, "engine": "duckdb_2_0", "query": qid, "column": "Duration"})
            dd1m = _select_cell(capsule_rows, {"capsule": cid, "partition": p1m, "engine": "duckdb_2_0", "query": qid, "column": "Duration"})
            ln = _select_cell(capsule_rows, {"capsule": cid, "partition": pln, "engine": "lance", "query": qid, "column": "Duration"})
            df1m_r = _select_cell(capsule_rows, {"capsule": cid, "partition": p1m, "engine": "datafusion", "query": qid, "column": "Peak_RSS_MB"})
            dd1m_r = _select_cell(capsule_rows, {"capsule": cid, "partition": p1m, "engine": "duckdb_2_0", "query": qid, "column": "Peak_RSS_MB"})
            ln_r = _select_cell(capsule_rows, {"capsule": cid, "partition": pln, "engine": "lance", "query": qid, "column": "Peak_RSS_MB"})
            best = min(df64, df1m, dd64, dd1m, ln)
            cls = ' class="cliff-row"' if qid == "q23" else ""
            rows_html.append(
                f"<tr{cls}><td>{html.escape(qlabel)}</td>"
                f'<td class="num">{_fmt_sec(df64)}</td>'
                f'<td class="num">{"<strong>" + _fmt_sec(df1m) + "</strong>" if df1m == best else _fmt_sec(df1m)} ({df64 / df1m:.2f}×)<br><small>{df1m_r:,.0f} MB</small></td>'
                f'<td class="num">{_fmt_sec(dd64)}</td>'
                f'<td class="num">{"<strong>" + _fmt_sec(dd1m) + "</strong>" if dd1m == best else _fmt_sec(dd1m)}<br><small>{dd1m_r:,.0f} MB</small></td>'
                f'<td class="num">{"<strong>" + _fmt_sec(ln) + "</strong>" if ln == best else _fmt_sec(ln)}<br><small>{ln_r:,.0f} MB</small></td>'
                "</tr>"
            )
        return (
            f"<h4>16M ClickBench Same-Region S3 Summary ({html.escape(cid)} · Cold ABBA Median &amp; VmHWM Peak RSS)</h4>"
            '<div class="table-wrap"><table class="data-table"><thead><tr>'
            '<th>Query</th><th class="num">DF 56 rg64k</th><th class="num">DF 56 rg1m (vs rg64k)</th>'
            '<th class="num">DuckDB 2.0 rg64k</th><th class="num">DuckDB 2.0 rg1m</th><th class="num">Lance 15 v2.2</th>'
            f'</tr></thead><tbody>{"".join(rows_html)}</tbody></table></div>'
        )

    if kind == "clickbench_physical_audit":
        meta = (capsule_meta or {}).get(cid, {})
        rows_html = []
        if meta.get("parquet_artifacts"):
            for art in meta["parquet_artifacts"]:
                rows_html.append(
                    "<tr>"
                    f'<td><code>{html.escape(art["scale"])}</code></td>'
                    f'<td>Parquet <code>{html.escape(art["row_group"])}</code></td>'
                    f'<td class="num">{art["num_row_groups"]} RGs</td>'
                    f'<td class="num">{art["file_mib"]:,.1f} MiB</td>'
                    f'<td class="num">{art["footer_kib"]:,.1f} KiB</td>'
                    f'<td class="num">{art["write_s"]:.2f} s</td>'
                    "</tr>"
                )
            for art in meta.get("lance_artifacts", []):
                rows_html.append(
                    "<tr>"
                    f'<td><code>{html.escape(art["scale"])}</code></td>'
                    f'<td>Lance <code>v{html.escape(art["storage_version"])}</code></td>'
                    f'<td class="num">{art["fragments"]} frags</td>'
                    f'<td class="num"><strong>{art["total_mib"]:,.1f} MiB</strong></td>'
                    '<td class="num">—</td>'
                    f'<td class="num"><strong>{art["write_s"]:.2f} s</strong></td>'
                    "</tr>"
                )
        else:
            seen_files = set()
            unique_layouts = []
            for entry in meta.get("physical_layout", []):
                fkey = (int(entry["num_rows"]), int(entry["num_row_groups"]))
                if fkey in seen_files:
                    continue
                seen_files.add(fkey)
                unique_layouts.append(entry)
            unique_layouts.sort(key=lambda e: (int(e["num_rows"]), -int(e["num_row_groups"])))
            for art in unique_layouts:
                tokens = str(art.get("partition", "")).split("_")
                scale_tok = next((t for t in tokens if t in {"1m", "4m", "8m", "16m"}), f"{int(art['num_rows']) // 1_000_000}m")
                rg_tok = next((t for t in tokens if t.startswith("rg")), "—")
                rows_html.append(
                    "<tr>"
                    f'<td><code>{html.escape(scale_tok)}</code></td>'
                    f'<td>Parquet <code>{html.escape(rg_tok)}</code></td>'
                    f'<td class="num">{int(art["num_row_groups"])} RGs</td>'
                    f'<td class="num">{float(art["file_mib"]):,.1f} MiB</td>'
                    f'<td class="num">{float(art["footer_kib"]):,.1f} KiB</td>'
                    '<td class="num">—</td>'
                    "</tr>"
                )
            for sc, frags in (("1m", 1), ("4m", 4), ("8m", 8), ("16m", 16)):
                l_rows = [
                    r for r in capsule_rows.get(cid, [])
                    if r.get("Engine") == "lance" and r.get("Partition", "").endswith(f"_{sc}")
                ]
                if not l_rows:
                    continue
                out_b = next((v for r in l_rows if (v := _parse_optional_float(r.get("Output_Bytes"))) is not None), None)
                w_s = next((v for r in l_rows if (v := _parse_optional_float(r.get("Write_Seconds"))) is not None), None)
                size_str = f"<strong>{out_b / (1024 * 1024):,.1f} MiB</strong>" if out_b else "—"
                w_str = f"<strong>{w_s:.2f} s</strong>" if w_s else "—"
                rows_html.append(
                    "<tr>"
                    f'<td><code>{sc}</code></td>'
                    '<td>Lance <code>v2.2</code></td>'
                    f'<td class="num">{frags} frags</td>'
                    f'<td class="num">{size_str}</td>'
                    '<td class="num">—</td>'
                    f'<td class="num">{w_str}</td>'
                    "</tr>"
                )
        return (
            f"<h4>Physical Storage Audit (12 Parquet + 4 Lance v2.2 Datasets · {html.escape(cid)})</h4>"
            '<div class="table-wrap"><table class="data-table"><thead><tr>'
            '<th>Scale</th><th>Format / Layout</th><th class="num">RGs / Frags</th>'
            '<th class="num">Size MiB</th><th class="num">Footer KiB</th><th class="num">Write Time</th>'
            f'</tr></thead><tbody>{"".join(rows_html)}</tbody></table></div>'
        )

    raise ContractError(f"Unsupported table_kind {kind!r}")


# ---------------------------------------------------------------------------
# Generic Block, Explorer & Auto-Derived Navigation Compilers
# ---------------------------------------------------------------------------


def _render_block(
    block: dict[str, Any],
    study_dir: pathlib.Path,
    fig_dir: pathlib.Path,
    spec: dict[str, Any],
    metrics: dict[str, str],
    capsule_rows: dict[str, list[dict[str, str]]],
    capsule_meta: dict[str, dict[str, Any]],
    capsule_seals: dict[str, str],
    explorers_by_id: dict[str, dict[str, Any]],
    scenarios_by_id: dict[str, dict[str, Any]] | None = None,
) -> str:
    btype = block["type"]
    src_label = f"data/studies/{spec['slug']}.yaml"

    if btype == "paragraph":
        return f"<p>{_interp(block['html'], metrics, src_label)}</p>"

    if btype == "bullets":
        li_html = "".join(f"<li>{_interp(item, metrics, src_label)}</li>" for item in block.get("items", []))
        return f'<ul class="study-list">{li_html}</ul>'

    if btype == "heading":
        return f"<h3>{html.escape(_interp(block['text'], metrics, src_label))}</h3>"

    if btype == "code_block":
        return f'<pre class="code-block"><code>{html.escape(block["text"])}</code></pre>'

    if btype == "callout":
        tone = block.get("tone", "accent")
        tone_cls = "" if tone == "accent" else f" {tone}"
        title = html.escape(_interp(block.get("title", ""), metrics, src_label))
        body = _interp(block["html"], metrics, src_label)
        prefix = f"<strong>{title}</strong> " if title else ""
        return f'<div class="callout{tone_cls}">{prefix}{body}</div>'

    if btype == "figure":
        _safe_study_asset(study_dir, block["src"])
        alt = html.escape(_interp(block["alt"], metrics, src_label), quote=True)
        cap = _interp(block["caption"], metrics, src_label)
        return (
            '<figure class="study-fig">'
            f'<img src="{html.escape(block["src"], quote=True)}" alt="{alt}" loading="lazy">'
            f"<figcaption>{cap}</figcaption></figure>"
        )

    if btype == "generated_svg":
        filename = block["filename"]
        if pathlib.Path(filename).name != filename or not filename.endswith(".svg"):
            raise ContractError(f"{src_label}: invalid generated SVG filename {filename!r}")
        svg_text = _render_generated_svg(block["svg_kind"], capsule_rows, capsule_meta)
        (fig_dir / filename).write_text(svg_text, encoding="utf-8")
        alt = html.escape(_interp(block["alt"], metrics, src_label), quote=True)
        cap = _interp(block["caption"], metrics, src_label)
        if block["svg_kind"] == "variant_write_frontier":
            return (
                '<figure class="study-fig scatter-interactive" data-scatter>'
                '  <div class="scatter-toolbar" role="group" aria-label="Filter write frontier points">'
                '    <button type="button" class="pill" data-scatter-filter="all" aria-pressed="true">All (18)</button>'
                '    <button type="button" class="pill" data-scatter-filter="shred:sparse" aria-pressed="false">sparse (6)</button>'
                '    <button type="button" class="pill" data-scatter-filter="shred:envelope" aria-pressed="false">envelope (6)</button>'
                '    <button type="button" class="pill" data-scatter-filter="shred:unshredded" aria-pressed="false">unshredded (6)</button>'
                '    <button type="button" class="pill" data-scatter-filter="rg:rg256k" aria-pressed="false">rg256k (circles)</button>'
                '    <button type="button" class="pill" data-scatter-filter="rg:rg64k" aria-pressed="false">rg64k (squares)</button>'
                "  </div>"
                f"  {svg_text}"
                '  <div class="scatter-readout" data-scatter-readout aria-live="polite">'
                "Hover or click any point to inspect exact write duration, min–max range, output size, and Peak RSS."
                "</div>"
                f"  <figcaption>{cap}</figcaption></figure>"
            )
        return (
            '<figure class="study-fig">'
            f'<img src="figures/{html.escape(filename, quote=True)}" alt="{alt}">'
            f"<figcaption>{cap}</figcaption></figure>"
        )

    if btype == "csv_table":
        return _render_csv_table(block, capsule_rows, capsule_meta)

    if btype == "explorer_mount":
        eid = block["explorer_id"]
        if eid not in explorers_by_id:
            raise ContractError(f"{src_label}: unknown explorer_id {eid!r}")
        bp_cube = (explorers_by_id[eid] or {}).get("_benchplot_cube")
        if bp_cube is not None:
            cube_json = json.dumps(bp_cube, separators=(",", ":"), sort_keys=True).replace("</", "<\\/")
            return (
                f'<div class="benchplot-host" id="{html.escape(eid, quote=True)}">'
                f'<bench-plot data-explorer-id="{html.escape(eid, quote=True)}" sync-hash>'
                f'<script type="application/json">{cube_json}</script>'
                "</bench-plot>"
                '<p class="benchplot-credit">'
                'Interactive plot built with '
                '<a href="https://pypi.org/project/benchplot/" target="_blank" rel="noopener"><code>benchplot</code></a>'
                ' &middot; '
                '<a href="https://github.com/rctruta/benchplot" target="_blank" rel="noopener">GitHub &nearr;</a>'
                ' &middot; '
                '<a href="https://ramonactruta.com/benchplot/" target="_blank" rel="noopener">Playground &nearr;</a>'
                "</p></div>"
            )
        return (
            f'<div class="explorer" id="{html.escape(eid, quote=True)}" data-explorer-id="{html.escape(eid, quote=True)}">'
            '  <div class="explorer-controls" data-controls></div>'
            '  <div class="explorer-secondary-slot" data-secondary></div>'
            '  <div class="explorer-summary">'
            '    <div class="explorer-headline" data-headline></div>'
            '    <div class="explorer-meta" data-meta></div>'
            "  </div>"
            '  <div class="bars-wrap" data-bars></div>'
            '  <div class="trend-wrap" data-trend style="display:none"></div>'
            '  <div class="sql-preview" data-sql></div>'
            "</div>"
        )

    if btype == "scenario_mount":
        sid = block["scenario_explorer_id"]
        if not scenarios_by_id or sid not in scenarios_by_id:
            raise ContractError(f"{src_label}: unknown scenario_explorer_id {sid!r}")
        sc_meta = scenarios_by_id[sid]
        left_label = html.escape(sc_meta.get("left_label") or "CLI Command")
        right_label = html.escape(sc_meta.get("right_label") or "Relate Cypher Pattern")
        return (
            f'<div class="explorer scenario-explorer" id="{html.escape(sid, quote=True)}" data-scenario-id="{html.escape(sid, quote=True)}">'
            '  <div class="explorer-controls" data-scenario-controls></div>'
            '  <div class="scenario-head">'
            '    <span class="scenario-verdict" data-scenario-verdict></span>'
            '    <span class="scenario-latency" data-scenario-latency></span>'
            "  </div>"
            '  <p class="scenario-summary" data-scenario-summary></p>'
            '  <div class="scenario-signal" data-scenario-signal></div>'
            '  <div class="scenario-grid">'
            f'    <div><div class="scenario-code-label">{left_label}</div><pre class="sql-preview" data-scenario-cmd></pre></div>'
            f'    <div><div class="scenario-code-label">{right_label}</div><pre class="sql-preview" data-scenario-cypher></pre></div>'
            "  </div>"
            "</div>"
        )

    if btype == "expand":
        summary = html.escape(_interp(block["summary"], metrics, src_label))
        badge = block.get("badge")
        badge_html = f'<span class="expand-badge">{html.escape(badge)}</span>' if badge else ""
        open_attr = " open" if block.get("open") else ""
        inner = "\n".join(
            _render_block(
                child, study_dir, fig_dir, spec, metrics, capsule_rows, capsule_meta, capsule_seals, explorers_by_id, scenarios_by_id
            )
            for child in block.get("blocks", [])
        )
        return (
            f'<details class="expand"{open_attr}>'
            f'<summary><span class="expand-title">{summary}</span>{badge_html}</summary>'
            f'<div class="expand-body">{inner}</div>'
            "</details>"
        )

    if btype == "errata":
        cards = []
        for entry in block.get("entries", []):
            before = html.escape(_interp(entry["before"], metrics, src_label))
            after = html.escape(_interp(entry["after"], metrics, src_label))
            caps = " ".join(f"<code>{html.escape(c)}</code>" for c in entry.get("capsules", []))
            cap_html = f'<div class="errata-caps">Updated capsules: {caps}</div>' if caps else ""
            link_html = ""
            if entry.get("link_url") and entry.get("link_label"):
                link_html = (
                    f' · <a href="{html.escape(entry["link_url"], quote=True)}" target="_blank" rel="noopener">'
                    f'{html.escape(entry["link_label"])} ↗</a>'
                )
            cards.append(
                '<div class="errata-card">'
                f'<div class="errata-head"><span class="errata-date">{html.escape(entry["date"])}</span>'
                f'<strong>{html.escape(entry["who"])}</strong> ({html.escape(entry["role"])}){link_html}</div>'
                f'<div class="errata-summary">{html.escape(entry["summary"])}</div>'
                '<div class="errata-diff">'
                f'<div class="errata-before"><span class="errata-tag">Initial assumption</span><p>{before}</p></div>'
                f'<div class="errata-after"><span class="errata-tag">Corrected &amp; verified</span><p>{after}</p></div>'
                "</div>"
                f"{cap_html}"
                "</div>"
            )
        return f'<div class="errata-list">{"".join(cards)}</div>'

    if btype == "capsules_verification":
        intro = f"<p>{_interp(block['html'], metrics, src_label)}</p>"
        rows_html = []
        verify_cmds = []
        seal_lines = []
        is_manual = spec.get("kind", "study") == "manual"
        for cap in spec["capsules"]:
            cid = cap["id"]
            meta = capsule_meta[cid]
            if "environment" in meta:
                env_info = meta["environment"]
                cores = env_info.get("cpu_count_logical") or env_info.get("cpus")
                ram = env_info.get("ram_total_gb") or env_info.get("ram_gb")
                gen = meta.get("generator") or f"ec2-c7gd.2xlarge · {meta.get('s3_info', {}).get('region', 'us-east-1')}"
                env_desc = (
                    f"{html.escape(str(env_info['os']))} {html.escape(str(env_info['machine']))}, "
                    f"{cores} cores, {ram} GB · "
                    f"<code>{html.escape(str(gen))}</code>"
                )
            else:
                parts = []
                if meta.get("platform"):
                    parts.append(html.escape(str(meta["platform"])))
                if meta.get("engine"):
                    parts.append(html.escape(str(meta["engine"])))
                elif meta.get("surface"):
                    parts.append(html.escape(str(meta["surface"])))
                pkg_name = str(meta.get("package", spec["package"]))
                pkg_ver = str(meta.get("version", "")).strip()
                ver = f"{pkg_name} v{pkg_ver}" if pkg_ver else pkg_name
                env_desc = f"{' · '.join(parts)} · <code>{html.escape(ver)}</code>" if parts else f"<code>{html.escape(ver)}</code>"
            ots_tag = ' <span class="ots-pill" title="OpenTimestamps Bitcoin anchor">OTS</span>' if cap.get("ots") else ""
            repo_link = ""
            if cap.get("repo_url"):
                repo_link = (
                    f' · <a href="{html.escape(cap["repo_url"], quote=True)}" target="_blank" rel="noopener">GitHub ↗</a>'
                )
            rows_html.append(
                "<tr>"
                f"<td><code>{html.escape(cid)}</code>{ots_tag}</td>"
                f"<td><strong>{html.escape(cap['role'])}</strong><br>{html.escape(_interp(cap['scope'], metrics, src_label))}</td>"
                f"<td>{env_desc}</td>"
                f'<td><a href="data/{html.escape(cap["csv"], quote=True)}">{html.escape(cap["csv"])}</a> · '
                f'<a href="data/{html.escape(cap["metadata"], quote=True)}">metadata</a> · '
                f'<a href="data/{html.escape(cap["seal"], quote=True)}">seal</a>{repo_link}</td>'
                "</tr>"
            )
            if is_manual:
                verify_cmds.append(f"shasum -a 256 studies/{spec['slug']}/data/{cap['csv']}")
            else:
                verify_cmds.append(f"uvx sqlbenchdag verify {cid}")
            seal_lines.append(f"<code>{html.escape(cid)}</code>: <code>{html.escape(capsule_seals[cid])}</code>")

        table_html = (
            '<div class="table-wrap"><table class="data-table"><thead><tr>'
            f"<th>{'Artifact' if is_manual else 'Capsule'}</th><th>Role &amp; Scope</th><th>Environment &amp; Version</th><th>Raw Files</th>"
            f'</tr></thead><tbody>{"".join(rows_html)}</tbody></table></div>'
        )
        verify_title = "Verify bundled CSV SHA-256 digests" if is_manual else "Verify locally without cloning"
        verify_html = (
            f"<h3>{verify_title}</h3>"
            f'<pre class="code-block"><code>{html.escape(chr(10).join(verify_cmds))}</code></pre>'
        )
        seals_drawer = (
            '<details class="expand">'
            f'<summary><span class="expand-title">Expand: Canonical SHA-256 integrity.seal digests</span>'
            f'<span class="expand-badge">{len(spec["capsules"])} seals</span></summary>'
            f'<div class="expand-body"><p class="seal-list">{"<br>".join(seal_lines)}</p></div>'
            "</details>"
        )
        return intro + table_html + verify_html + seals_drawer

    raise ContractError(f"Unsupported block type {btype!r}")


TONE_TO_HEX = {
    "accent": "#1c5d99",
    "amber": "#b45309",
    "emerald": "#047857",
    "indigo": "#4f46e5",
    "slate": "#475569",
}
ORDERED_DIM_KEYS = {"scale", "rg", "row_group", "selectivity", "threads"}


def _clean_slug_token(raw: str) -> str:
    chars = [ch if ch.isalnum() or ch in {"_", "-"} else "_" for ch in raw.lower()]
    s = "".join(chars).strip("_-")
    return s[:60] if len(s) >= 2 else "cube"


def _parse_optional_float(raw: str | None) -> float | None:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s or s.lower() == "none":
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _build_benchplot_cube(
    spec: dict[str, Any],
    exp_spec: dict[str, Any],
    data_dir: pathlib.Path,
    capsule_rows: dict[str, list[dict[str, str]]],
    capsule_seals: dict[str, str],
    metrics: dict[str, str] | None = None,
    src_label: str = "",
) -> dict[str, Any]:
    """Compile a frozen Pydantic-validated BenchPlotCube from a study explorer spec & sealed CSVs."""
    axes = exp_spec["axes"]
    part_tpl = exp_spec.get("partition_template")
    query_axis = exp_spec.get("query_axis")
    axis_keys = [a["key"] for a in axes]

    primary_cid = exp_spec["series"][0]["capsule"]
    cap_by_id = {c["id"]: c for c in spec["capsules"]}
    primary_cap = cap_by_id.get(primary_cid, {})

    combos: list[dict[str, str]] = [{}]
    for a in axes:
        combos = [{**c, a["key"]: v} for c in combos for v in a["values"]]

    # Detect constant_over per series (explicit ignore_axes OR omitted axis placeholder in series partition_template)
    series_const_map: dict[str, list[str]] = {}
    for s in exp_spec["series"]:
        const_dims = list(s.get("ignore_axes", []))
        s_tpl = s.get("partition_template", part_tpl)
        if part_tpl and s_tpl and s_tpl != part_tpl:
            for ak in axis_keys:
                if f"{{{ak}}}" in part_tpl and f"{{{ak}}}" not in s_tpl and ak not in const_dims:
                    const_dims.append(ak)
        series_const_map[s["id"]] = const_dims

    has_init = False
    has_rss = False
    raw_records: list[tuple[dict[str, str], str, dict[str, MetricPoint]]] = []
    seen_rec_keys: set[tuple[str, tuple[tuple[str, str], ...]]] = set()

    for combo in combos:
        for s in exp_spec["series"]:
            cid = s["capsule"]
            eng = s["engine"]
            const_dims = set(series_const_map[s["id"]])
            ignored = set(s.get("ignore_axes", []))
            want_q = combo[query_axis] if (query_axis and query_axis not in ignored) else None
            s_tpl = s.get("partition_template", part_tpl)
            if s_tpl and not any(f"{{{ig}}}" in s_tpl for ig in ignored):
                want_part: str | None = s_tpl.format_map(combo)
            else:
                want_part = None

            matches = [
                row
                for row in capsule_rows[cid]
                if row.get("Engine") == eng
                and (want_part is None or row.get("Partition") == want_part)
                and (want_q is None or row.get("_query") == want_q.lower())
            ]
            if len(matches) != 1:
                continue
            m = matches[0]
            dur = _parse_optional_float(m.get("Duration"))
            if dur is None:
                continue

            rec_dims = {k: combo[k] for k in axis_keys if k not in const_dims}
            dedup_key = (s["id"], tuple(sorted(rec_dims.items())))
            if dedup_key in seen_rec_keys:
                continue
            seen_rec_keys.add(dedup_key)

            pts: dict[str, MetricPoint] = {
                "duration": MetricPoint(
                    value=round(dur, 6),
                    min=_parse_optional_float(m.get("Duration_Min")),
                    max=_parse_optional_float(m.get("Duration_Max")),
                )
            }
            init_v = _parse_optional_float(m.get("Init_Seconds"))
            if init_v is not None:
                has_init = True
                pts["init"] = MetricPoint(value=round(init_v, 6))
            rss_v = _parse_optional_float(m.get("Peak_RSS_MB"))
            if rss_v is not None:
                has_rss = True
                pts["rss"] = MetricPoint(value=round(rss_v, 2))

            raw_records.append((rec_dims, s["id"], pts))

    metrics_specs = [
        MetricSpec(key="duration", label="Execution Time", unit="s", decimals=3, default=True),
    ]
    if has_init:
        metrics_specs.append(MetricSpec(key="init", label="Cold Open / Init", unit="s", decimals=3))
    if has_rss:
        metrics_specs.append(MetricSpec(key="rss", label="Peak Memory (RSS)", unit="MB", decimals=0))

    m_map = metrics or {}
    lbl_src = src_label or f"data/studies/{spec['slug']}.yaml"
    dim_specs = [
        DimensionSpec(
            key=a["key"],
            label=a["label"],
            ordered=a["key"] in ORDERED_DIM_KEYS,
            values=list(a["values"]),
            labels={k: _interp(str(v), m_map, lbl_src) for k, v in a.get("labels", {}).items()},
            default=a.get("default"),
        )
        for a in axes
    ]

    series_specs = []
    for s in exp_spec["series"]:
        const_dims = series_const_map[s["id"]]
        const_note = None
        if const_dims:
            if s["id"] == "lance" and "rg" in const_dims:
                const_note = "constant baseline — Lance v2.2 uses 1M-row fragments (no Parquet RG knob)"
            else:
                const_note = f"constant baseline — independent of {', '.join(const_dims)}"
        series_specs.append(
            SeriesSpec(
                id=s["id"],
                label=s["label"],
                color=TONE_TO_HEX.get(s.get("tone", "accent"), "#1c5d99"),
                constant_over=const_dims,
                constant_note=const_note,
            )
        )

    context_notes: dict[str, ContextNote] = {}
    ctx_axis = exp_spec.get("context_axis")
    q_titles = exp_spec.get("query_titles", {})
    q_files = exp_spec.get("query_files", {})
    if ctx_axis:
        for key in sorted(set(q_titles) | set(q_files)):
            sql_text = None
            if key in q_files:
                sql_text = _safe_under(data_dir, q_files[key]).read_text(encoding="utf-8").strip()
            context_notes[f"{ctx_axis}={key}"] = ContextNote(
                label=q_titles.get(key, key.upper()),
                code=sql_text,
            )

    default_x = exp_spec.get("trend_axis")
    if default_x not in axis_keys:
        ordered_multi = next((d.key for d in dim_specs if d.ordered and len(d.values) >= 2), None)
        default_x = ordered_multi or axis_keys[0]

    dp = spec.get("dataset_profile") or {}
    tags_set: list[str] = []
    for candidate in (
        spec.get("package", "").lower(),
        *[s["id"].lower().split("_")[0] for s in exp_spec["series"]],
        *[v.lower().split("_")[0] for a in axes if a["key"] == "arm" for v in a["values"]],
    ):
        if candidate and candidate not in tags_set:
            tags_set.append(candidate)

    cube = BenchPlotCube(
        meta=CubeMeta(
            cube_id=primary_cid,
            slug=_clean_slug_token(exp_spec["id"].replace("-explorer", "")),
            study_id=f"study-{spec['number']:02d}",
            dataset=_interp(dp["dataset_label"], m_map, lbl_src) if dp.get("dataset_label") else None,
            host=_interp(dp["host_and_regimes"], m_map, lbl_src) if dp.get("host_and_regimes") else None,
            seal_sha256=capsule_seals.get(primary_cid),
            source_uri=primary_cap.get("repo_url"),
            tags=tags_set,
        ),
        title=_interp(exp_spec["title"], m_map, lbl_src),
        subtitle=f"Capsule {primary_cid} · {len(raw_records)} verified cells · {spec['package']}",
        default_x=default_x,
        default_chart="auto",
        dimensions=dim_specs,
        series=series_specs,
        metrics=metrics_specs,
        records=[CubeRecord(dims=d, series=sid, values=pts) for d, sid, pts in raw_records],
        context_notes=context_notes,
    )
    return cube.model_dump(exclude_none=True)


def _build_explorer_payload(
    exp_spec: dict[str, Any],
    data_dir: pathlib.Path,
    capsule_rows: dict[str, list[dict[str, str]]],
) -> dict[str, Any]:
    """Compile a generic axis-driven JSON payload directly from bundled sealed CSVs."""
    axes = exp_spec["axes"]
    part_tpl = exp_spec.get("partition_template")
    query_axis = exp_spec.get("query_axis")

    axis_keys = [a["key"] for a in axes]
    combos: list[dict[str, str]] = [{}]
    for a in axes:
        next_combos = []
        for c in combos:
            for v in a["values"]:
                next_combos.append({**c, a["key"]: v})
        combos = next_combos

    records: dict[str, dict[str, dict[str, float]]] = {}
    for combo in combos:
        sig = "|".join(combo[k] for k in axis_keys)
        slice_map: dict[str, dict[str, float]] = {}
        for s in exp_spec["series"]:
            cid = s["capsule"]
            eng = s["engine"]
            ignored = set(s.get("ignore_axes", []))
            want_q = combo[query_axis] if (query_axis and query_axis not in ignored) else None
            series_part_tpl = s.get("partition_template", part_tpl)
            if series_part_tpl and not any(f"{{{ig}}}" in series_part_tpl for ig in ignored):
                want_part: str | None = series_part_tpl.format_map(combo)
            else:
                want_part = None

            matches = []
            for row in capsule_rows[cid]:
                if row.get("Engine") != eng:
                    continue
                if want_part is not None and row.get("Partition") != want_part:
                    continue
                if want_q is not None and row.get("_query") != want_q.lower():
                    continue
                matches.append(row)

            if len(matches) == 1:
                m = matches[0]
                if m.get("Duration") not in (None, "", "None"):
                    slice_map[s["id"]] = {
                        "duration": float(m["Duration"]),
                        "min": float(m["Duration_Min"]),
                        "max": float(m["Duration_Max"]),
                    }
        records[sig] = slice_map

    context_items: dict[str, dict[str, str]] = {}
    q_titles = exp_spec.get("query_titles", {})
    q_files = exp_spec.get("query_files", {})
    for key in sorted(set(q_titles) | set(q_files)):
        sql_text = ""
        if key in q_files:
            sql_path = _safe_under(data_dir, q_files[key])
            sql_text = sql_path.read_text(encoding="utf-8").strip()
        context_items[key] = {
            "title": q_titles.get(key, key.upper()),
            "sql": sql_text,
        }

    return {
        "id": exp_spec["id"],
        "title": exp_spec["title"],
        "secondary_label": exp_spec.get("secondary_label", "Secondary parameters"),
        "axes": axes,
        "series": [{"id": s["id"], "label": s["label"], "tone": s["tone"]} for s in exp_spec["series"]],
        "records": records,
        "ratio": exp_spec.get("ratio"),
        "context_axis": exp_spec.get("context_axis"),
        "trend_axis": exp_spec.get("trend_axis"),
        "context_items": context_items,
    }


def _derive_quick_links(
    spec: dict[str, Any],
    linked_articles: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Deterministically build the Jump To bar — zero manual curation drift.

    Mandatory (auto-derived):
      1. Hypothesis / Observed / Falsified card (#claim-summary)
      2. Every chapter mounting an interactive explorer
      3. Corrections & Feedback chapter (if an errata block exists)
      4. Sealed Capsules verification chapter (#evidence, or whichever chapter holds capsules_verification)
    Auto-joined via work_id FK:
      5. Any Substack / essay in data/writing.yaml referencing study.work_id
    Optional (declared in YAML):
      6. External upstream PR / issue links (upstream_links)
    """
    is_manual = spec.get("kind", "study") == "manual"
    links: list[dict[str, Any]] = [
        {
            "label": "Problem & Mechanism" if is_manual else "Hypothesis & Outcome",
            "href": "#claim-summary",
            "external": False,
        }
    ]
    seen_hrefs = {"#claim-summary"}

    def _has_block_type(blocks: list[dict[str, Any]], want: str) -> bool:
        for b in blocks:
            if b["type"] == want:
                return True
            if b["type"] == "expand" and _has_block_type(b.get("blocks", []), want):
                return True
        return False

    for ch in spec["chapters"]:
        href = f"#{ch['id']}"
        if (_has_block_type(ch["blocks"], "explorer_mount") or _has_block_type(ch["blocks"], "scenario_mount")) and href not in seen_hrefs:
            links.append({"label": ch["short_title"], "href": href, "external": False})
            seen_hrefs.add(href)
    for ch in spec["chapters"]:
        href = f"#{ch['id']}"
        if _has_block_type(ch["blocks"], "errata") and href not in seen_hrefs:
            links.append({"label": ch["short_title"], "href": href, "external": False})
            seen_hrefs.add(href)
    for ch in spec["chapters"]:
        href = f"#{ch['id']}"
        if _has_block_type(ch["blocks"], "capsules_verification") and href not in seen_hrefs:
            links.append({"label": "Verified Evidence" if is_manual else "Sealed Capsules", "href": href, "external": False})
            seen_hrefs.add(href)

    for art in linked_articles:
        links.append(
            {
                "label": f"{art['platform']} Essay",
                "href": art["url"],
                "external": True,
            }
        )

    for ext in spec.get("upstream_links", []):
        links.append({"label": ext["label"], "href": ext["href"], "external": True})

    return links


def load_and_validate_study_specs() -> list[dict[str, Any]]:
    """Load and schema-validate every data/studies/*.yaml file plus work_id FK and unique permanent numbers."""
    from generated.study_schema import PortfolioStudyDocument

    work_doc = read_document("work")
    work_ids = {item["id"] for sec in work_doc["sections"] for item in sec["items"]}

    specs: list[dict[str, Any]] = []
    seen_slugs: set[str] = set()
    seen_numbers: set[tuple[str, int]] = set()
    for path in sorted(DATA_STUDIES_DIR.glob("*.yaml")):
        rel = str(path.relative_to(ROOT))
        data = parse_yaml(path.read_text(encoding="utf-8"), rel)
        schema_validate(data, "study", rel)
        PortfolioStudyDocument.model_validate(data)
        if data["slug"] != path.stem:
            raise ContractError(f"{rel}: slug {data['slug']!r} must match filename stem {path.stem!r}")
        if data["slug"] in seen_slugs:
            raise ContractError(f"{rel}: duplicate study slug {data['slug']!r}")
        seen_slugs.add(data["slug"])
        doc_kind = data.get("kind", "study")
        num_key = (doc_kind, int(data["number"]))
        if num_key in seen_numbers:
            raise ContractError(f"{rel}: duplicate permanent {doc_kind} number {data['number']}")
        seen_numbers.add(num_key)
        if data["work_id"] not in work_ids:
            raise ContractError(f"{rel}: unknown work_id {data['work_id']!r}")
        if "[YOURS" in json.dumps(data):
            raise ContractError(f"{rel}: unapproved draft marker found in study spec")
        specs.append(data)

    if not specs:
        raise ContractError("No study specs found under data/studies/*.yaml")

    # Sort newest-first (descending by publication date, then descending permanent number)
    specs.sort(key=lambda s: (s["date"], s["number"]), reverse=True)
    return specs


def _file_version(path: pathlib.Path) -> str:
    """Short deterministic content hash for cache-busting static CSS/JS assets."""
    return hashlib.sha256(path.read_bytes()).hexdigest()[:8]


def _study_og_image(spec: dict[str, Any], site_url: str, fallback: str) -> str:
    """Resolve the first study PNG under ../../assets/ to an absolute URL for OpenGraph unfurls."""
    def _walk(blocks: list[dict[str, Any]]) -> str | None:
        for blk in blocks:
            btype = blk.get("type")
            if btype in {"image", "figure"}:
                src = str(blk.get("src", ""))
                if src.startswith("../../assets/") and src.lower().endswith((".png", ".jpg", ".jpeg")):
                    return f"{site_url}/{src.removeprefix('../../')}"
            elif btype == "expand":
                found = _walk(blk.get("blocks", []))
                if found:
                    return found
        return None

    for ch in spec.get("chapters", []):
        found = _walk(ch.get("blocks", []))
        if found:
            return found
    return fallback


def build_study(
    spec: dict[str, Any],
    env: Environment,
    site_config: dict[str, Any],
    articles_by_work_id: dict[str, list[dict[str, Any]]],
    css_v: str,
    js_v: str,
    bp_v: str,
) -> dict[str, Any]:
    slug = spec["slug"]
    studies_real = os.path.realpath(str(STUDIES_DIR))
    study_real = os.path.realpath(os.path.join(studies_real, slug))
    if not study_real.startswith(studies_real + os.sep):
        raise ContractError(f"Study slug {slug!r} escapes {STUDIES_DIR}")
    study_dir = pathlib.Path(study_real)
    data_dir = study_dir / "data"
    fig_dir = study_dir / "figures"
    fig_dir.mkdir(parents=True, exist_ok=True)

    capsule_rows: dict[str, list[dict[str, str]]] = {}
    capsule_meta: dict[str, dict[str, Any]] = {}
    capsule_seals: dict[str, str] = {}
    seen_cids: set[str] = set()
    for cap in spec["capsules"]:
        cid = cap["id"]
        if cid in seen_cids:
            raise ContractError(f"data/studies/{slug}.yaml: duplicate capsule ID {cid!r}")
        seen_cids.add(cid)
        csv_path = _safe_under(data_dir, cap["csv"])
        meta_path = _safe_under(data_dir, cap["metadata"])
        seal_path = _safe_under(data_dir, cap["seal"])
        capsule_rows[cid] = _load_capsule_rows(csv_path)
        capsule_meta[cid] = json.loads(meta_path.read_text(encoding="utf-8"))
        capsule_seals[cid] = seal_path.read_text(encoding="utf-8").strip()

    metrics = _compute_metrics(spec, capsule_rows, capsule_meta)
    src_label = f"data/studies/{slug}.yaml"

    explorers_by_id: dict[str, dict[str, Any]] = {}
    benchplot_cubes: list[dict[str, Any]] = []
    for exp_spec in spec.get("explorers", []):
        payload = _build_explorer_payload(exp_spec, data_dir, capsule_rows)
        cube_dict = _build_benchplot_cube(spec, exp_spec, data_dir, capsule_rows, capsule_seals, metrics, src_label)
        payload["_benchplot_cube"] = cube_dict
        explorers_by_id[exp_spec["id"]] = payload
        benchplot_cubes.append(cube_dict)

    scenarios_by_id: dict[str, dict[str, Any]] = {}
    for sc_spec in spec.get("scenario_explorers", []):
        sc_items = []
        for item in sc_spec["scenarios"]:
            measured_label = ""
            if item.get("capsule") and item.get("partition"):
                dur_s = _select_cell(
                    capsule_rows,
                    {
                        "capsule": item["capsule"],
                        "partition": item["partition"],
                        "engine": item.get("engine") or "relate_embedded",
                        "column": "Duration",
                    },
                )
                measured_label = f"{dur_s * 1000:.2f} ms (mean of 5 reps · {item['capsule']})"
            sc_items.append(
                {
                    "id": item["id"],
                    "label": item["label"],
                    "verdict": _interp(item["verdict"], metrics, src_label),
                    "tone": item["tone"],
                    "signal": _interp(item["signal"], metrics, src_label),
                    "summary": _interp(item["summary"], metrics, src_label),
                    "command": item["command"],
                    "cypher": item["cypher"],
                    "measured": measured_label,
                }
            )
        sc_entry: dict[str, Any] = {
            "id": sc_spec["id"],
            "title": sc_spec["title"],
            "subtitle": sc_spec.get("subtitle", ""),
            "default": sc_spec["default"],
            "scenarios": sc_items,
        }
        if sc_spec.get("left_label"):
            sc_entry["left_label"] = sc_spec["left_label"]
        if sc_spec.get("right_label"):
            sc_entry["right_label"] = sc_spec["right_label"]
        if sc_spec.get("signal_prefix"):
            sc_entry["signal_prefix"] = sc_spec["signal_prefix"]
        scenarios_by_id[sc_spec["id"]] = sc_entry

    chapters_rendered: list[dict[str, Any]] = []
    seen_ch_ids: set[str] = set()
    for idx, ch in enumerate(spec["chapters"], start=1):
        ch_id = ch["id"]
        if ch_id in seen_ch_ids:
            raise ContractError(f"{src_label}: duplicate chapter id {ch_id!r}")
        seen_ch_ids.add(ch_id)
        body_parts = [
            _render_block(
                blk,
                study_dir,
                fig_dir,
                spec,
                metrics,
                capsule_rows,
                capsule_meta,
                capsule_seals,
                explorers_by_id,
                scenarios_by_id,
            )
            for blk in ch["blocks"]
        ]
        chapters_rendered.append(
            {
                "id": ch_id,
                "num": f"{idx:02d}",
                "group": ch["group"],
                "short_title": ch["short_title"],
                "title": _interp(ch["title"], metrics, src_label),
                "body_html": "\n".join(body_parts),
            }
        )

    toc_groups_map: dict[str, list[dict[str, str]]] = {}
    for ch in chapters_rendered:
        toc_groups_map.setdefault(ch["group"], []).append(
            {"id": ch["id"], "num": ch["num"], "short_title": ch["short_title"]}
        )
    toc_groups = [{"label": lbl, "chapters": items} for lbl, items in toc_groups_map.items()]

    breakdown = [
        {"count": len(capsule_rows[item["capsule"]]), "label": item["label"], "capsule": item["capsule"]}
        for item in spec["matrix_breakdown"]
    ]

    stats = [
        {
            "value": _interp(s["value"], metrics, src_label),
            "tone": s["tone"],
            "label": _interp(s["label"], metrics, src_label),
        }
        for s in spec["stats"]
    ]

    def _interp_claim(val: str | list[str]) -> str | list[str]:
        if isinstance(val, list):
            return [_interp(item, metrics, src_label) for item in val]
        return _interp(val, metrics, src_label)

    claim_summary = {
        "hypothesis": _interp_claim(spec["claim_summary"]["hypothesis"]),
        "observed": _interp_claim(spec["claim_summary"]["observed"]),
        "falsified": _interp_claim(spec["claim_summary"]["falsified"]),
    }

    dataset_profile = None
    if spec.get("dataset_profile"):
        dp = spec["dataset_profile"]
        dataset_profile = {
            "real_data": bool(dp["real_data"]),
            "dataset_label": _interp(dp["dataset_label"], metrics, src_label),
            "source_url": dp.get("source_url"),
            "row_scale": _interp(dp["row_scale"], metrics, src_label),
            "group_math": _interp(dp["group_math"], metrics, src_label) if dp.get("group_math") else None,
            "schema_width": _interp(dp["schema_width"], metrics, src_label),
            "files_and_size": _interp(dp["files_and_size"], metrics, src_label),
            "host_and_regimes": _interp(dp["host_and_regimes"], metrics, src_label),
        }

    doc_kind = spec.get("kind", "study")
    if spec.get("triad_labels"):
        triad_labels = dict(spec["triad_labels"])
    elif doc_kind == "manual":
        triad_labels = {
            "first": "Problem",
            "second": "Graph Mechanism",
            "third": "Proof & Boundaries",
        }
    else:
        triad_labels = {
            "first": "Hypothesis",
            "second": "What Was Observed",
            "third": "What Was Falsified / Bounded",
        }

    linked_articles = articles_by_work_id.get(spec["work_id"], [])
    quick_links = _derive_quick_links(spec, linked_articles)
    date_label = fmt_month_year(spec["date"])
    num_label = f"{spec['number']:02d}"
    kind_word = "Manual" if doc_kind == "manual" else "Study"
    eyebrow = f"{spec['package']} · {kind_word} {num_label} · {date_label}"

    site_url = SITE_URL.rstrip("/")
    canonical_url = f"{site_url}/studies/{slug}/"
    og_image = _study_og_image(spec, site_url, SITE_IMAGE)

    # Strip internal _benchplot_cube before serializing legacy study-data JSON (preserves strict parity tests)
    explorers_public = {
        eid: {k: v for k, v in payload.items() if k != "_benchplot_cube"}
        for eid, payload in explorers_by_id.items()
    }

    study_ctx = {
        "slug": slug,
        "kind": doc_kind,
        "number": spec["number"],
        "number_label": num_label,
        "date": spec["date"],
        "date_label": date_label,
        "category": spec["category"],
        "subcategory": spec.get("subcategory"),
        "category_anchor": slugify(spec["category"]),
        "package": spec["package"],
        "work_id": spec["work_id"],
        "eyebrow": eyebrow,
        "canonical_url": canonical_url,
        "og_image": og_image,
        "css_v": css_v,
        "js_v": js_v,
        "bp_v": bp_v if benchplot_cubes else "",
        "title": _interp(spec["title"], metrics, src_label),
        "hero_title": _interp(spec["hero_title"], metrics, src_label),
        "description": _interp(spec["description"], metrics, src_label),
        "claim_summary": claim_summary,
        "triad_labels": triad_labels,
        "hero_lead": _interp(spec["hero_lead"], metrics, src_label),
        "hero_actions": spec["hero_actions"],
        "quick_links": quick_links,
        "hero_sql_kicker": _interp(spec["hero_sql"]["kicker"], metrics, src_label),
        "hero_sql_html": spec["hero_sql"]["sql_html"],
        "hero_sql_caption": _interp(spec["hero_sql"]["caption"], metrics, src_label),
        "matrix_breakdown": breakdown,
        "dataset_profile": dataset_profile,
        "capsules": [c["id"] for c in spec["capsules"]],
        "stats": stats,
        "toc_groups": toc_groups,
        "chapters": chapters_rendered,
        "explorers_json": json.dumps(explorers_public, separators=(",", ":"), sort_keys=True).replace("</", "<\\/"),
        "scenarios_json": json.dumps(scenarios_by_id, separators=(",", ":"), sort_keys=True).replace("</", "<\\/")
        if scenarios_by_id
        else "",
    }

    html_out = env.get_template("study.html").render(
        study=study_ctx,
        site=site_config["site"],
        navigation=site_config["navigation"],
    )
    html_clean = "\n".join(line.rstrip() for line in html_out.splitlines()) + "\n"
    (study_dir / "index.html").write_text(html_clean, encoding="utf-8")

    return {
        "slug": slug,
        "kind": doc_kind,
        "number_label": num_label,
        "date": spec["date"],
        "date_label": date_label,
        "category": spec["category"],
        "subcategory": spec.get("subcategory"),
        "category_anchor": slugify(spec["category"]),
        "package": spec["package"],
        "eyebrow": eyebrow,
        "title": study_ctx["title"],
        "claim_summary": claim_summary,
        "triad_labels": triad_labels,
        "summary": study_ctx["hero_lead"],
        "capsule_count": len(study_ctx["capsules"]),
        "breakdown": breakdown,
        "articles": linked_articles,
        "benchplot_cubes": benchplot_cubes,
    }


def _build_capsule_explorer(
    summaries: list[dict[str, Any]],
    env: Environment,
    site_config: dict[str, Any],
    css_v: str,
    js_v: str,
    bp_v: str,
) -> None:
    """Generate /studies/explorer/index.html, catalog.json, and validated cube JSON files."""
    exp_dir = STUDIES_DIR / "explorer"
    cubes_dir = exp_dir / "cubes"
    cubes_dir.mkdir(parents=True, exist_ok=True)

    catalog_entries: list[CatalogEntry] = []
    template_items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for s in summaries:
        for cube_dict in s.get("benchplot_cubes", []):
            meta = cube_dict.get("meta") or {}
            cid = meta.get("cube_id")
            if not cid or cid in seen_ids:
                continue
            seen_ids.add(cid)
            cube_filename = f"{cid}.json"
            (cubes_dir / cube_filename).write_text(
                json.dumps(cube_dict, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
            entry = CatalogEntry(
                cube_id=cid,
                slug=meta["slug"],
                title=cube_dict["title"],
                study_id=meta.get("study_id"),
                dataset=meta.get("dataset"),
                host=meta.get("host"),
                seal_sha256=meta.get("seal_sha256"),
                source_uri=meta.get("source_uri"),
                cube_path=f"cubes/{cube_filename}",
                dimensions=[d["key"] for d in cube_dict["dimensions"]],
                series=[sr["id"] for sr in cube_dict["series"]],
                metrics=[m["key"] for m in cube_dict["metrics"]],
                record_count=len(cube_dict["records"]),
                tags=meta.get("tags", []),
            )
            catalog_entries.append(entry)
            item_dict = entry.model_dump(exclude_none=True)
            item_dict["study_slug"] = s["slug"]
            template_items.append(item_dict)

    catalog = BenchPlotCatalog(cubes=catalog_entries)
    catalog_dump = catalog.model_dump(exclude_none=True)
    (exp_dir / "catalog.json").write_text(
        json.dumps(catalog_dump, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    exp_css_v = _file_version(exp_dir / "explorer.css")
    exp_js_v = _file_version(exp_dir / "explorer.js")
    site_url = SITE_URL.rstrip("/")
    explorer_ctx = {
        "canonical_url": f"{site_url}/studies/explorer/",
        "og_image": SITE_IMAGE,
        "css_v": css_v,
        "js_v": js_v,
        "bp_v": bp_v,
        "exp_css_v": exp_css_v,
        "exp_js_v": exp_js_v,
        "catalog": {"cubes": template_items},
        "catalog_json": json.dumps(catalog_dump, separators=(",", ":"), sort_keys=True).replace("</", "<\\/"),
    }
    html_out = env.get_template("capsule_explorer.html").render(
        explorer=explorer_ctx,
        site=site_config["site"],
        navigation=site_config["navigation"],
    )
    html_clean = "\n".join(line.rstrip() for line in html_out.splitlines()) + "\n"
    (exp_dir / "index.html").write_text(html_clean, encoding="utf-8")


def _write_studies_redirect() -> None:
    """Keep /studies/ resolving cleanly to /studies.html without duplicating the index page."""
    redirect_html = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Empirical Studies — Redirecting</title>
  <link rel="canonical" href="../studies.html">
  <meta http-equiv="refresh" content="0; url=../studies.html">
</head>
<body>
  <p>Redirecting to <a href="../studies.html">Empirical Studies</a>…</p>
</body>
</html>
"""
    (STUDIES_DIR / "index.html").write_text(redirect_html, encoding="utf-8")


def _write_sitemap(site_config: dict[str, Any], summaries: list[dict[str, Any]]) -> None:
    """Keep sitemap.xml deterministically synchronized with config.yaml navigation and all studies."""
    base = SITE_URL.rstrip("/")
    priorities = {
        "studies.html": ("weekly", "0.95"),
        "work.html": ("weekly", "0.9"),
        "writing.html": ("weekly", "0.9"),
        "speaking.html": ("monthly", "0.8"),
        "teaching.html": ("monthly", "0.8"),
        "tags.html": ("weekly", "0.7"),
        "contact.html": ("monthly", "0.7"),
    }
    entries: list[tuple[str, str, str]] = [(f"{base}/", "weekly", "1.0")]
    for nav in site_config["navigation"]:
        href = nav["href"]
        freq, prio = priorities.get(href, ("monthly", "0.7"))
        entries.append((f"{base}/{href}", freq, prio))
        if href == "studies.html":
            entries.append((f"{base}/studies/explorer/", "weekly", "0.9"))
            for s in summaries:
                entries.append((f"{base}/studies/{s['slug']}/", "monthly", "0.9"))

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
    ]
    for loc, freq, prio in entries:
        lines.extend(
            [
                "  <url>",
                f"    <loc>{html.escape(loc)}</loc>",
                f"    <changefreq>{freq}</changefreq>",
                f"    <priority>{prio}</priority>",
                "  </url>",
            ]
        )
    lines.append("</urlset>")
    (ROOT / "sitemap.xml").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    site_config = load_config()
    specs = load_and_validate_study_specs()

    writing_doc = read_document("writing")
    articles_by_work_id: dict[str, list[dict[str, Any]]] = {}
    for art in writing_doc:
        for wid in art.get("work_ids", []):
            articles_by_work_id.setdefault(wid, []).append(art)

    css_v = _file_version(STUDIES_DIR / "study.css")
    js_v = _file_version(STUDIES_DIR / "study.js")
    bp_v = _file_version(STUDIES_DIR / "benchplot.js")
    index_css_v = _file_version(STUDIES_DIR / "index.css")

    env = Environment(loader=FileSystemLoader(str(TEMPLATES_DIR)), autoescape=True)
    summaries = [build_study(spec, env, site_config, articles_by_work_id, css_v, js_v, bp_v) for spec in specs]
    _build_capsule_explorer(summaries, env, site_config, css_v, js_v, bp_v)

    # Group studies by category (and optional subcategory) while preserving newest-first order
    categories_map: dict[str, dict[str, Any]] = {}
    for s in summaries:
        cat = s["category"]
        entry = categories_map.setdefault(
            cat,
            {
                "name": cat,
                "anchor": s["category_anchor"],
                "packages": [],
                "studies": [],
                "_subgroups_map": {},
            },
        )
        entry["studies"].append(s)
        sub = s.get("subcategory") or ""
        entry["_subgroups_map"].setdefault(sub, []).append(s)
        if s["package"] not in entry["packages"]:
            entry["packages"].append(s["package"])
    categories = []
    for entry in categories_map.values():
        sub_map = entry.pop("_subgroups_map")
        entry["subgroups"] = [
            {"name": sub or None, "anchor": slugify(f"{entry['name']}-{sub}") if sub else None, "studies": items}
            for sub, items in sub_map.items()
        ]
        categories.append(entry)
    # Keep empirical study categories ahead of Field Manuals regardless of publication date
    categories.sort(key=lambda c: all(s["kind"] == "manual" for s in c["studies"]))

    subnav_links = [
        f'<a href="#{c["anchor"]}" data-tip="{html.escape(", ".join(c["packages"]), quote=True)}">{html.escape(c["name"])}</a>'
        for c in categories
    ]
    subnav_html = "\n".join(subnav_links)

    studies_page_html = render_template(
        "studies_index.html",
        title=f"Empirical Studies — {AUTHOR}",
        here_page="studies",
        generator_name="build_studies.py",
        source_yaml="studies/*.yaml",
        subnav_html=subnav_html,
        extra_head=f'\n<link rel="stylesheet" href="studies/index.css?v={index_css_v}">',
        studies=summaries,
        categories=categories,
    )
    (ROOT / "studies.html").write_text(studies_page_html, encoding="utf-8")
    _write_studies_redirect()
    _write_sitemap(site_config, summaries)
    print(f"studies: built {len(summaries)} declarative study page(s) + studies.html + sitemap.xml.")


if __name__ == "__main__":
    main()
