/* benchplot v0.1.0 | MIT License | Zero-dependency <bench-plot> Web Component */

// --- state.js ---
/**
 * Pure, zero-dependency state, contract validation, slicing, permalink, and CSV engine
 * for <bench-plot>. Runs identically in browsers and Node tests.
 */

export const DEFAULT_PALETTE = [
  "#1c5d99",
  "#b45309",
  "#047857",
  "#4f46e5",
  "#be123c",
  "#0f766e",
  "#6d28d9",
  "#475569",
];

const HEX_COLOR_RE = /^#[0-9a-fA-F]{6}$/;
const CUBE_ID_RE = /^[a-zA-Z0-9_-]{4,64}$/;
const SLUG_RE = /^[a-z0-9][a-z0-9_-]{1,63}$/;
const SEAL_RE = /^[a-fA-F0-9]{16,64}$/;
export const BENCHPLOT_VERSION = "0.1.0";

/**
 * Deterministic, synchronous 8-hex-char FNV-1a hash (works identically in browser & Node).
 */
export function computeShortHash(input) {
  const s = String(input ?? "");
  let h = 0x811c9dc5;
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 0x01000193);
  }
  return (h >>> 0).toString(16).padStart(8, "0");
}

export function sanitizeToken(val, fallback = "item") {
  const clean = String(val ?? "")
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "_")
    .replace(/^_+/, "")
    .replace(/_+$/, "");
  return clean || fallback;
}

export function resolveCubeMeta(cube) {
  if (cube && cube.meta && typeof cube.meta === "object") {
    return {
      cube_id: cube.meta.cube_id,
      slug: cube.meta.slug,
      study_id: cube.meta.study_id || null,
      dataset: cube.meta.dataset || null,
      host: cube.meta.host || null,
      seal_sha256: cube.meta.seal_sha256 || null,
      source_uri: cube.meta.source_uri || null,
      tags: Array.isArray(cube.meta.tags) ? cube.meta.tags.slice() : [],
    };
  }
  const slug = sanitizeToken(cube?.title || "benchplot", "benchplot").slice(0, 32);
  const fingerprint = JSON.stringify({
    title: cube?.title,
    dims: (cube?.dimensions || []).map((d) => [d.key, d.values]),
    series: (cube?.series || []).map((s) => s.id),
    metrics: (cube?.metrics || []).map((m) => m.key),
    n: (cube?.records || []).length,
  });
  return {
    cube_id: computeShortHash(fingerprint),
    slug,
    study_id: null,
    dataset: null,
    host: null,
    seal_sha256: null,
    source_uri: null,
    tags: [],
  };
}

/**
 * Validate a BenchPlotCube object strictly against cube.schema.json invariants.
 * Throws an Error with a clear diagnostic on any contract violation.
 */
export function validateCube(cube) {
  if (!cube || typeof cube !== "object" || Array.isArray(cube)) {
    throw new Error("BenchPlotCube must be a JSON object");
  }
  if (cube.schema_version !== "1.0") {
    throw new Error(`Unsupported schema_version: ${String(cube.schema_version)} (expected "1.0")`);
  }
  if (typeof cube.title !== "string" || !cube.title.trim()) {
    throw new Error("BenchPlotCube.title must be a non-empty string");
  }
  if (cube.meta !== undefined) {
    if (!cube.meta || typeof cube.meta !== "object" || Array.isArray(cube.meta)) {
      throw new Error("BenchPlotCube.meta must be an object");
    }
    if (typeof cube.meta.cube_id !== "string" || !CUBE_ID_RE.test(cube.meta.cube_id)) {
      throw new Error(`Invalid meta.cube_id: ${String(cube.meta.cube_id)}`);
    }
    if (typeof cube.meta.slug !== "string" || !SLUG_RE.test(cube.meta.slug)) {
      throw new Error(`Invalid meta.slug: ${String(cube.meta.slug)}`);
    }
    if (cube.meta.seal_sha256 !== undefined && !SEAL_RE.test(String(cube.meta.seal_sha256))) {
      throw new Error(`Invalid meta.seal_sha256: ${String(cube.meta.seal_sha256)}`);
    }
  }
  if (!Array.isArray(cube.dimensions) || cube.dimensions.length === 0) {
    throw new Error("BenchPlotCube.dimensions must be a non-empty array");
  }
  if (!Array.isArray(cube.series) || cube.series.length === 0) {
    throw new Error("BenchPlotCube.series must be a non-empty array");
  }
  if (!Array.isArray(cube.metrics) || cube.metrics.length === 0) {
    throw new Error("BenchPlotCube.metrics must be a non-empty array");
  }
  if (!Array.isArray(cube.records) || cube.records.length === 0) {
    throw new Error("BenchPlotCube.records must be a non-empty array");
  }

  const dimKeys = new Set();
  for (const d of cube.dimensions) {
    if (!d || typeof d.key !== "string" || !d.key) {
      throw new Error("Each dimension requires a non-empty string 'key'");
    }
    if (dimKeys.has(d.key)) {
      throw new Error(`Duplicate dimension key: ${d.key}`);
    }
    dimKeys.add(d.key);
    if (typeof d.label !== "string" || !d.label) {
      throw new Error(`Dimension ${d.key} requires a non-empty 'label'`);
    }
    if (!Array.isArray(d.values) || d.values.length === 0) {
      throw new Error(`Dimension ${d.key} requires a non-empty 'values' array`);
    }
    if (d.default !== undefined && !d.values.includes(d.default)) {
      throw new Error(`Dimension ${d.key} default "${d.default}" is not in values`);
    }
  }

  const seriesIds = new Set();
  for (const s of cube.series) {
    if (!s || typeof s.id !== "string" || !s.id) {
      throw new Error("Each series requires a non-empty string 'id'");
    }
    if (seriesIds.has(s.id)) {
      throw new Error(`Duplicate series id: ${s.id}`);
    }
    seriesIds.add(s.id);
    if (s.color !== undefined && !HEX_COLOR_RE.test(s.color)) {
      throw new Error(`Series ${s.id} has invalid hex color: ${s.color}`);
    }
    if (Array.isArray(s.constant_over)) {
      for (const ck of s.constant_over) {
        if (!dimKeys.has(ck)) {
          throw new Error(`Series ${s.id} constant_over references unknown dimension: ${ck}`);
        }
      }
    }
  }

  const metricKeys = new Set();
  for (const m of cube.metrics) {
    if (!m || typeof m.key !== "string" || !m.key) {
      throw new Error("Each metric requires a non-empty string 'key'");
    }
    if (metricKeys.has(m.key)) {
      throw new Error(`Duplicate metric key: ${m.key}`);
    }
    metricKeys.add(m.key);
  }

  if (cube.default_x !== undefined && !dimKeys.has(cube.default_x)) {
    throw new Error(`default_x "${cube.default_x}" is not a declared dimension`);
  }

  for (let i = 0; i < cube.records.length; i++) {
    const rec = cube.records[i];
    if (!rec || typeof rec !== "object") {
      throw new Error(`Record #${i} must be an object`);
    }
    if (!seriesIds.has(rec.series)) {
      throw new Error(`Record #${i} references unknown series "${rec.series}"`);
    }
    if (!rec.dims || typeof rec.dims !== "object") {
      throw new Error(`Record #${i} missing 'dims' object`);
    }
    for (const dk of Object.keys(rec.dims)) {
      if (!dimKeys.has(dk)) {
        throw new Error(`Record #${i} references unknown dimension "${dk}"`);
      }
    }
    if (!rec.values || typeof rec.values !== "object" || Object.keys(rec.values).length === 0) {
      throw new Error(`Record #${i} must have at least one metric value`);
    }
    for (const [mk, pt] of Object.entries(rec.values)) {
      if (!metricKeys.has(mk)) {
        throw new Error(`Record #${i} references unknown metric "${mk}"`);
      }
      if (!pt || typeof pt.value !== "number" || !Number.isFinite(pt.value)) {
        throw new Error(`Record #${i} metric "${mk}" requires a finite numeric 'value'`);
      }
    }
  }

  return cube;
}

export function dimValueLabel(dim, val) {
  if (!dim) return String(val ?? "");
  return (dim.labels && dim.labels[val]) || String(val ?? "");
}

export function formatMetricValue(val, metric) {
  if (val === null || val === undefined || !Number.isFinite(val)) return "—";
  const unit = metric && metric.unit ? metric.unit : "";
  const dec = metric && typeof metric.decimals === "number" ? metric.decimals : 3;
  let formatted;
  if (dec === 0) {
    formatted = Math.round(val).toLocaleString("en-US");
  } else if (unit === "s") {
    if (val >= 10) formatted = val.toFixed(Math.min(2, dec));
    else if (val >= 1) formatted = val.toFixed(Math.min(2, dec));
    else formatted = val.toFixed(dec);
  } else {
    formatted = val.toFixed(dec);
  }
  return unit ? `${formatted} ${unit}` : formatted;
}

export function createInitialState(cube, overrides = {}) {
  const dims = {};
  for (const d of cube.dimensions) {
    dims[d.key] = d.default && d.values.includes(d.default) ? d.default : d.values[0];
  }
  if (overrides.dims && typeof overrides.dims === "object") {
    for (const d of cube.dimensions) {
      const ov = overrides.dims[d.key];
      if (ov !== undefined && d.values.includes(ov)) {
        dims[d.key] = ov;
      }
    }
  }

  const orderedMulti = cube.dimensions.find((d) => d.ordered && d.values.length >= 2);
  const anyMulti = cube.dimensions.find((d) => d.values.length >= 2);
  let xAxis = cube.default_x || (orderedMulti && orderedMulti.key) || (anyMulti && anyMulti.key) || cube.dimensions[0].key;
  if (overrides.xAxis && cube.dimensions.some((d) => d.key === overrides.xAxis)) {
    xAxis = overrides.xAxis;
  }

  const defaultMetric = cube.metrics.find((m) => m.default) || cube.metrics[0];
  let metric = defaultMetric.key;
  if (overrides.metric && cube.metrics.some((m) => m.key === overrides.metric)) {
    metric = overrides.metric;
  }

  let chartType = cube.default_chart || "auto";
  if (overrides.chartType && ["auto", "line", "bar"].includes(overrides.chartType)) {
    chartType = overrides.chartType;
  }

  return { dims, xAxis, metric, chartType };
}

export function encodeStateToHash(state, { prefix = "bp", cubeId = null } = {}) {
  const params = new URLSearchParams();
  if (cubeId) params.set(`${prefix}_id`, cubeId);
  params.set(`${prefix}_x`, state.xAxis);
  params.set(`${prefix}_m`, state.metric);
  params.set(`${prefix}_c`, state.chartType);
  for (const k of Object.keys(state.dims).sort()) {
    params.set(`${prefix}_d_${k}`, state.dims[k]);
  }
  return `#${params.toString()}`;
}

export function extractCubeIdFromHash(hash, prefix = "bp") {
  const raw = String(hash || "").replace(/^#/, "");
  if (!raw) return null;
  const params = new URLSearchParams(raw);
  return params.get(`${prefix}_id`) || null;
}

export function decodeStateFromHash(hash, cube, prefix = "bp") {
  const raw = String(hash || "").replace(/^#/, "");
  if (!raw) return {};
  const params = new URLSearchParams(raw);
  const hashCubeId = params.get(`${prefix}_id`);
  const resolvedMeta = resolveCubeMeta(cube);
  if (hashCubeId && hashCubeId !== resolvedMeta.cube_id) {
    return {};
  }
  const overrides = { dims: {} };
  const x = params.get(`${prefix}_x`);
  if (x) overrides.xAxis = x;
  const m = params.get(`${prefix}_m`);
  if (m) overrides.metric = m;
  const c = params.get(`${prefix}_c`);
  if (c) overrides.chartType = c;
  for (const d of cube.dimensions) {
    const dv = params.get(`${prefix}_d_${d.key}`);
    if (dv !== null) overrides.dims[d.key] = dv;
  }
  return overrides;
}

/**
 * Resolve the active slice into a renderer-agnostic PlotModel.
 */
export function buildPlotModel(cube, state) {
  const xDim = cube.dimensions.find((d) => d.key === state.xAxis) || cube.dimensions[0];
  const metric = cube.metrics.find((m) => m.key === state.metric) || cube.metrics[0];
  const chartMode =
    state.chartType === "auto"
      ? xDim.ordered && xDim.values.length >= 2
        ? "line"
        : "bar"
      : state.chartType;

  // Build fast lookup: seriesId -> matching records filtered by all pinned non-X dimensions
  const pinnedDims = cube.dimensions.filter((d) => d.key !== xDim.key);
  const xValues = xDim.values.slice();
  const xLabels = xValues.map((v) => dimValueLabel(xDim, v));

  const seriesModels = cube.series.map((s, idx) => {
    const color = s.color || DEFAULT_PALETTE[idx % DEFAULT_PALETTE.length];
    const explicitConstOver = Array.isArray(s.constant_over) ? s.constant_over : null;
    const isDeclaredConstant = Boolean(explicitConstOver && explicitConstOver.includes(xDim.key));

    const points = xValues.map((xv) => {
      // Exact match on all pinned dims + xDim (allowing series that omit constant_over dims)
      let match = null;
      for (const rec of cube.records) {
        if (rec.series !== s.id) continue;
        let ok = true;
        for (const pd of pinnedDims) {
          const recVal = rec.dims[pd.key];
          if (recVal === undefined) {
            if (!(explicitConstOver && explicitConstOver.includes(pd.key))) {
              ok = false;
              break;
            }
          } else if (recVal !== state.dims[pd.key]) {
            ok = false;
            break;
          }
        }
        if (!ok) continue;
        const recX = rec.dims[xDim.key];
        if (recX === xv || (recX === undefined && isDeclaredConstant)) {
          match = rec;
          break;
        }
      }
      if (!match || !match.values[metric.key]) return null;
      const pt = match.values[metric.key];
      return {
        xValue: xv,
        xLabel: dimValueLabel(xDim, xv),
        value: pt.value,
        min: typeof pt.min === "number" ? pt.min : null,
        max: typeof pt.max === "number" ? pt.max : null,
        n: typeof pt.n === "number" ? pt.n : null,
        display: formatMetricValue(pt.value, metric),
      };
    });

    const present = points.filter(Boolean);
    let isInferredConstant = false;
    if (explicitConstOver === null && present.length >= 2) {
      const first = present[0];
      isInferredConstant = present.every(
        (p) =>
          Math.abs(p.value - first.value) <= 1e-12 &&
          p.min === first.min &&
          p.max === first.max
      );
    }

    const isConstant = isDeclaredConstant || isInferredConstant;
    const constantNote = isConstant
      ? s.constant_note || `constant — independent of ${xDim.label}`
      : null;

    return {
      id: s.id,
      label: s.label,
      color,
      isConstant,
      constantNote,
      points,
    };
  }).filter((s) => s.points.some(Boolean));

  const pinnedSummary = pinnedDims
    .map((d) => `${d.label}: ${dimValueLabel(d, state.dims[d.key])}`)
    .join(" · ");

  // Active point summary at the currently selected X value
  const activeXVal = state.dims[xDim.key];
  const activeXIdx = Math.max(0, xValues.indexOf(activeXVal));
  const activeSliceRows = seriesModels
    .map((s) => {
      const p = s.points[activeXIdx];
      return p ? { id: s.id, label: s.label, color: s.color, isConstant: s.isConstant, ...p } : null;
    })
    .filter(Boolean);

  let headline = "";
  if (activeSliceRows.length >= 2 && metric.direction !== "neutral") {
    const sorted = activeSliceRows
      .slice()
      .sort((a, b) => (metric.direction === "higher_is_better" ? b.value - a.value : a.value - b.value));
    const best = sorted[0];
    const worst = sorted[sorted.length - 1];
    const ratio =
      metric.direction === "higher_is_better"
        ? worst.value > 0 ? best.value / worst.value : null
        : best.value > 0 ? worst.value / best.value : null;
    const ratioText = ratio && Number.isFinite(ratio) && ratio >= 1.02 ? ` (${ratio.toFixed(2)}× spread)` : "";
    headline = `${best.label} leads at ${dimValueLabel(xDim, activeXVal)} (${best.display})${ratioText}`;
  } else if (activeSliceRows.length === 1) {
    headline = `${activeSliceRows[0].label}: ${activeSliceRows[0].display}`;
  }

  // Collect matching context_notes for any currently selected dimension value
  const activeNotes = [];
  if (cube.context_notes && typeof cube.context_notes === "object") {
    for (const d of cube.dimensions) {
      const key = `${d.key}=${state.dims[d.key]}`;
      if (cube.context_notes[key]) {
        activeNotes.push({ dimKey: d.key, dimValue: state.dims[d.key], ...cube.context_notes[key] });
      }
    }
  }

  const meta = resolveCubeMeta(cube);
  const pinnedDimsSorted = pinnedDims
    .slice()
    .sort((a, b) => a.key.localeCompare(b.key))
    .map((d) => ({ key: d.key, value: state.dims[d.key] }));
  const pinnedDimsObj = {};
  for (const p of pinnedDimsSorted) {
    pinnedDimsObj[p.key] = p.value;
  }

  const canonicalParts = [
    `${sanitizeToken(meta.slug, "cube")}_${sanitizeToken(meta.cube_id, "00000000")}`,
    `${sanitizeToken(metric.key, "metric")}_by_${sanitizeToken(xDim.key, "x")}`,
    ...pinnedDimsSorted.map((p) => `${sanitizeToken(p.key)}-${sanitizeToken(p.value)}`),
    chartMode,
  ];
  const canonicalStem = canonicalParts.join("__");
  const sliceId = computeShortHash(canonicalStem);

  return {
    meta,
    sliceId,
    canonicalStem,
    pinnedDims: pinnedDimsObj,
    title: `${metric.label} across ${xDim.label}`,
    subtitle: pinnedSummary || cube.subtitle || cube.title,
    cubeTitle: cube.title,
    chartMode,
    xDim,
    xValues,
    xLabels,
    activeXValue: activeXVal,
    activeXIndex: activeXIdx,
    metric,
    series: seriesModels,
    activeSliceRows,
    headline,
    pinnedSummary,
    activeNotes,
  };
}

export function buildCanonicalArtifactName(plotModel, ext = "svg") {
  const cleanExt = sanitizeToken(ext, "svg");
  return `${plotModel.canonicalStem}.${cleanExt}`;
}

export function buildSliceMetadata(plotModel) {
  return {
    generator: `benchplot@${BENCHPLOT_VERSION}`,
    schema_version: "1.0",
    cube_id: plotModel.meta.cube_id,
    slug: plotModel.meta.slug,
    study_id: plotModel.meta.study_id,
    seal_sha256: plotModel.meta.seal_sha256,
    slice_id: plotModel.sliceId,
    canonical_stem: plotModel.canonicalStem,
    metric: plotModel.metric.key,
    x_axis: plotModel.xDim.key,
    pinned_dims: plotModel.pinnedDims,
    chart_mode: plotModel.chartMode,
    series: plotModel.series.map((s) => s.id),
  };
}

function escapeCsvCell(val) {
  const s = String(val ?? "");
  if (s.includes(",") || s.includes('"') || s.includes("\n") || s.includes("\r")) {
    return `"${s.replaceAll('"', '""')}"`;
  }
  return s;
}

export function exportSliceCsv(plotModel) {
  const header = [
    plotModel.xDim.key,
    "series_id",
    "series_label",
    plotModel.metric.key,
    "min",
    "max",
    "n",
    "is_constant",
  ];
  const lines = [header.map(escapeCsvCell).join(",")];
  for (let i = 0; i < plotModel.xValues.length; i++) {
    const xv = plotModel.xValues[i];
    for (const s of plotModel.series) {
      const p = s.points[i];
      if (!p) continue;
      lines.push(
        [
          xv,
          s.id,
          s.label,
          p.value,
          p.min ?? "",
          p.max ?? "",
          p.n ?? "",
          s.isConstant ? "true" : "false",
        ]
          .map(escapeCsvCell)
          .join(",")
      );
    }
  }
  return `${lines.join("\n")}\n`;
}

/**
 * RFC-4180 CSV parser (zero regexes, linear time).
 */
export function parseCsvRows(csvText) {
  const rows = [];
  let row = [];
  let field = "";
  let inQuotes = false;
  const text = String(csvText || "");
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (inQuotes) {
      if (ch === '"') {
        if (text[i + 1] === '"') {
          field += '"';
          i++;
        } else {
          inQuotes = false;
        }
      } else {
        field += ch;
      }
    } else if (ch === '"') {
      inQuotes = true;
    } else if (ch === ",") {
      row.push(field);
      field = "";
    } else if (ch === "\n" || ch === "\r") {
      if (ch === "\r" && text[i + 1] === "\n") i++;
      row.push(field);
      field = "";
      if (row.some((cell) => cell.trim() !== "")) {
        rows.push(row);
      }
      row = [];
    } else {
      field += ch;
    }
  }
  row.push(field);
  if (row.some((cell) => cell.trim() !== "")) {
    rows.push(row);
  }
  if (rows.length < 2) return [];
  const headers = rows[0].map((h) => h.trim());
  return rows.slice(1).map((r) => {
    const obj = {};
    for (let i = 0; i < headers.length; i++) {
      obj[headers[i]] = (r[i] ?? "").trim();
    }
    return obj;
  });
}

function median(nums) {
  const s = nums.slice().sort((a, b) => a - b);
  const mid = Math.floor(s.length / 2);
  return s.length % 2 === 1 ? s[mid] : (s[mid - 1] + s[mid]) / 2;
}

const SKIP_METRIC_COLS = new Set([
  "replication",
  "rep",
  "run",
  "trial",
  "iteration",
  "seed",
  "row_count",
  "num_rows",
  "num_row_groups",
  "num_rgs_or_frags",
  "file_bytes",
  "size_bytes",
  "footer_bytes",
]);

const PREFERRED_SERIES_COLS = ["engine", "series", "system", "model", "variant", "tool", "framework"];

/**
 * Convert an arbitrary tidy benchmark CSV into a validated BenchPlotCube.
 * Automatically infers series column, categorical/ordered dimensions, and numeric metrics
 * (aggregating replicates via median + min/max).
 */
export function parseCsvToCube(csvText, options = {}) {
  const rawRows = parseCsvRows(csvText);
  if (rawRows.length === 0) {
    throw new Error("CSV contains no data rows");
  }
  const headers = Object.keys(rawRows[0]);
  const numericCols = [];
  const catCols = [];

  for (const col of headers) {
    const vals = rawRows.map((r) => r[col]).filter((v) => v !== "");
    if (vals.length === 0) continue;
    const allNum = vals.every((v) => Number.isFinite(Number(v)));
    if (allNum) {
      if (!SKIP_METRIC_COLS.has(col.toLowerCase())) {
        numericCols.push(col);
      }
    } else {
      catCols.push(col);
    }
  }

  if (numericCols.length === 0) {
    throw new Error("No plottable numeric metric columns detected in CSV");
  }

  let seriesCol = options.seriesCol;
  if (!seriesCol) {
    seriesCol =
      catCols.find((c) => PREFERRED_SERIES_COLS.includes(c.toLowerCase())) ||
      catCols[0];
  }
  if (!seriesCol) {
    throw new Error("CSV needs at least one categorical column for series");
  }

  const dimCols = (options.dimCols || catCols.filter((c) => c !== seriesCol)).filter(Boolean);
  if (dimCols.length === 0) {
    throw new Error("CSV needs at least one dimension column besides the series column");
  }

  const uniqueOrdered = (col) => {
    const seen = new Set();
    const out = [];
    for (const r of rawRows) {
      const v = r[col];
      if (v && !seen.has(v)) {
        seen.add(v);
        out.push(v);
      }
    }
    return out;
  };

  const dimensions = dimCols.map((col) => {
    const vals = uniqueOrdered(col);
    const ordered = /scale|size|rg|row_group|rows|threads|cores|batch|width/i.test(col);
    return {
      key: col.toLowerCase(),
      label: col.replaceAll("_", " "),
      ordered,
      values: vals,
    };
  });

  const seriesVals = uniqueOrdered(seriesCol);
  const series = seriesVals.map((sv, idx) => ({
    id: sv,
    label: sv,
    color: DEFAULT_PALETTE[idx % DEFAULT_PALETTE.length],
  }));

  const metricCols = (options.metricCols || numericCols).slice(0, 8);
  const metrics = metricCols.map((col, idx) => {
    const lower = col.toLowerCase();
    let unit = "";
    let decimals = 3;
    if (lower.includes("second") || lower.endsWith("_s")) unit = "s";
    else if (lower.includes("ms")) { unit = "ms"; decimals = 1; }
    else if (lower.includes("rss") || lower.includes("_mb")) { unit = "MB"; decimals = 0; }
    else if (lower.includes("gb")) { unit = "GB"; decimals = 2; }
    else if (lower.includes("pct") || lower.includes("percent")) { unit = "%"; decimals = 1; }
    return {
      key: lower,
      label: col.replaceAll("_", " "),
      unit,
      direction: lower.includes("throughput") || lower.includes("qps") || lower.includes("score")
        ? "higher_is_better"
        : "lower_is_better",
      decimals,
      default: idx === 0,
    };
  });

  // Group replicates by (dim tuple, series)
  const grouped = new Map();
  for (const r of rawRows) {
    const sv = r[seriesCol];
    if (!sv) continue;
    const dimsObj = {};
    const parts = [sv];
    for (let i = 0; i < dimCols.length; i++) {
      const val = r[dimCols[i]];
      dimsObj[dimensions[i].key] = val;
      parts.push(val);
    }
    const key = parts.join("\u001f");
    if (!grouped.has(key)) {
      grouped.set(key, { dims: dimsObj, series: sv, buckets: {} });
    }
    const entry = grouped.get(key);
    for (let j = 0; j < metricCols.length; j++) {
      const num = Number(r[metricCols[j]]);
      if (!Number.isFinite(num)) continue;
      const mk = metrics[j].key;
      if (!entry.buckets[mk]) entry.buckets[mk] = [];
      entry.buckets[mk].push(num);
    }
  }

  const records = [];
  for (const entry of grouped.values()) {
    const values = {};
    for (const [mk, nums] of Object.entries(entry.buckets)) {
      if (nums.length === 0) continue;
      values[mk] = {
        value: Number(median(nums).toFixed(6)),
        min: Number(Math.min(...nums).toFixed(6)),
        max: Number(Math.max(...nums).toFixed(6)),
        n: nums.length,
      };
    }
    if (Object.keys(values).length > 0) {
      records.push({ dims: entry.dims, series: entry.series, values });
    }
  }

  return validateCube({
    schema_version: "1.0",
    title: options.title || "Uploaded Benchmark CSV",
    subtitle: `${rawRows.length} rows · ${records.length} aggregated cells`,
    dimensions,
    series,
    metrics,
    records,
  });
}

// --- renderers/vanilla_svg.js ---
/**
 * Pluggable Path 1 Renderer: Zero-dependency, geometry-safe deterministic SVG engine.
 *
 * Interface contract (shared with any future Path 2 adapter, e.g. Observable Plot):
 *   - computeLayout(plotModel, { width }) -> pure geometry layout descriptor
 *   - renderSvgString(plotModel, { width }) -> standalone SVG string (for download & Node tests)
 *   - renderSvgElement(plotModel, { width, doc, onSelectX, onHover }) -> interactive DOM SVGElement (zero innerHTML)
 *
 * Mechanical invariants verified by tests/geometry.test.mjs at 360px, 760px, and 1100px:
 *   1. Zero text-vs-text collisions.
 *   2. Zero text-vs-bar collisions.
 *   3. Zero viewBox clipping (every text bbox stays strictly inside [0, width] x [0, height]).
 */


const SVG_NS = "http://www.w3.org/2000/svg";
const SANS_FONT = "-apple-system,BlinkMacSystemFont,Segoe UI,Helvetica,Arial,sans-serif";
const MONO_FONT = "ui-monospace,SFMono-Regular,Menlo,Monaco,Consolas,monospace";

export function estimateTextPx(text, fontSize, { mono = false } = {}) {
  // Conservative width estimate slightly wider than actual glyphs so rendered text never clips.
  const factor = mono ? 0.64 : 0.58;
  return String(text || "").length * fontSize * factor;
}

export function truncateToWidth(text, maxPx, fontSize, { mono = false } = {}) {
  const s = String(text || "");
  if (estimateTextPx(s, fontSize, { mono }) <= maxPx) return s;
  const charPx = fontSize * (mono ? 0.64 : 0.58);
  const maxChars = Math.max(3, Math.floor(maxPx / charPx) - 1);
  return `${s.slice(0, maxChars).trimEnd()}…`;
}

export function wrapLabelLines(text, maxChars = 20) {
  const clean = String(text || "").trim().split(/\s+/).join(" ");
  if (clean.length <= maxChars) return [clean];
  // Prefer splitting cleanly right before an opening parenthesis
  const parenIdx = clean.indexOf(" (");
  if (parenIdx > 0 && parenIdx <= maxChars) {
    return [clean.slice(0, parenIdx).trim(), clean.slice(parenIdx + 1).trim()];
  }
  const words = clean.split(" ");
  if (words.length === 1) return [clean];
  let bestSplit = 1;
  let bestMax = clean.length;
  for (let i = 1; i < words.length; i++) {
    const l1 = words.slice(0, i).join(" ");
    const l2 = words.slice(i).join(" ");
    const m = Math.max(l1.length, l2.length);
    if (m < bestMax) {
      bestMax = m;
      bestSplit = i;
    }
  }
  return [words.slice(0, bestSplit).join(" "), words.slice(bestSplit).join(" ")];
}

export function resolveVerticalCollisions(items, { minY, maxY, minGap = 15 }) {
  if (!items || items.length === 0) return new Map();
  const ordered = items.slice().sort((a, b) => a.desiredY - b.desiredY);
  const ys = ordered.map((it) => Math.max(minY, Math.min(maxY, it.desiredY)));

  for (let i = 1; i < ys.length; i++) {
    if (ys[i] - ys[i - 1] < minGap) {
      ys[i] = ys[i - 1] + minGap;
    }
  }
  if (ys[ys.length - 1] > maxY) {
    const overflow = ys[ys.length - 1] - maxY;
    ys[ys.length - 1] -= overflow;
    for (let i = ys.length - 2; i >= 0; i--) {
      if (ys[i + 1] - ys[i] < minGap) {
        ys[i] = ys[i + 1] - minGap;
      }
    }
  }
  if (ys[0] < minY) {
    ys[0] = minY;
    for (let i = 1; i < ys.length; i++) {
      if (ys[i] - ys[i - 1] < minGap) {
        ys[i] = ys[i - 1] + minGap;
      }
    }
  }
  const out = new Map();
  for (let i = 0; i < ordered.length; i++) {
    out.set(ordered[i].id, ys[i]);
  }
  return out;
}

function niceCeiling(maxVal) {
  if (!Number.isFinite(maxVal) || maxVal <= 0) return 1;
  const padded = maxVal * 1.12;
  const exp = Math.floor(Math.log10(padded));
  const mag = 10 ** exp;
  const norm = padded / mag;
  let nice;
  if (norm <= 1.2) nice = 1.2;
  else if (norm <= 1.5) nice = 1.5;
  else if (norm <= 2) nice = 2;
  else if (norm <= 2.5) nice = 2.5;
  else if (norm <= 3) nice = 3;
  else if (norm <= 4) nice = 4;
  else if (norm <= 5) nice = 5;
  else if (norm <= 6) nice = 6;
  else if (norm <= 8) nice = 8;
  else nice = 10;
  return nice * mag;
}

function formatTickValue(val, metric) {
  const unit = metric && metric.unit ? metric.unit : "";
  let s;
  if (val === 0) s = "0";
  else if (Math.abs(val) >= 100) s = Math.round(val).toString();
  else if (Math.abs(val) >= 10) s = Number(val.toFixed(1)).toString();
  else if (Math.abs(val) >= 1) s = Number(val.toFixed(2)).toString();
  else s = Number(val.toFixed(3)).toString();
  return unit ? `${s}${unit}` : s;
}

function layoutHeaderAndLegend(plotModel, w) {
  const nodes = [];
  const padX = 18;
  const maxTextW = w - padX * 2;
  const titleFs = w < 440 ? 12.5 : 14;
  const titleMaxChars = Math.max(24, Math.floor(maxTextW / (titleFs * 0.58)));
  const titleLines = wrapLabelLines(plotModel.title, titleMaxChars).map((ln) =>
    truncateToWidth(ln, maxTextW, titleFs, { mono: false })
  );

  let cy = 24;
  for (const tl of titleLines) {
    nodes.push({
      tag: "text",
      attrs: { x: padX, y: cy, "font-family": SANS_FONT, "font-size": titleFs, "font-weight": "700", fill: "#0f172a" },
      text: tl,
    });
    cy += titleFs + 4;
  }

  if (plotModel.subtitle) {
    const subFs = w < 440 ? 10 : 11;
    const subTxt = truncateToWidth(plotModel.subtitle, maxTextW, subFs, { mono: false });
    nodes.push({
      tag: "text",
      attrs: { x: padX, y: cy + 1, "font-family": SANS_FONT, "font-size": subFs, fill: "#475569" },
      text: subTxt,
    });
    cy += subFs + 8;
  } else {
    cy += 4;
  }

  // Flow legend cleanly across 1..N rows inside [padX, w - padX]
  const legFs = w < 440 ? 10 : 11;
  const rowH = legFs + 8;
  let lx = padX;
  let ly = cy;
  const maxX = w - padX;

  for (const s of plotModel.series) {
    const suffix = s.isConstant ? " (constant)" : "";
    const fullLabel = truncateToWidth(`${s.label}${suffix}`, maxTextW - 22, legFs, { mono: false });
    const itemW = 16 + estimateTextPx(fullLabel, legFs, { mono: false }) + 18;
    if (lx > padX && lx + itemW > maxX) {
      lx = padX;
      ly += rowH;
    }
    if (s.isConstant) {
      nodes.push({
        tag: "line",
        attrs: {
          x1: lx,
          y1: ly + 5,
          x2: lx + 12,
          y2: ly + 5,
          stroke: s.color,
          "stroke-width": "2.2",
          "stroke-dasharray": "4,2",
        },
      });
    } else {
      nodes.push({
        tag: "rect",
        attrs: { x: lx, y: ly, width: 10, height: 10, rx: 2, fill: s.color },
      });
    }
    nodes.push({
      tag: "text",
      attrs: {
        x: lx + 15,
        y: ly + 9,
        "font-family": SANS_FONT,
        "font-size": legFs,
        "font-weight": "600",
        fill: "#0f172a",
      },
      text: fullLabel,
    });
    lx += itemW;
  }

  return { nodes, contentTop: ly + rowH + 8 };
}

function layoutLineChart(plotModel, w) {
  const { nodes: headNodes, contentTop } = layoutHeaderAndLegend(plotModel, w);
  const nodes = [...headNodes];

  let maxVal = 0;
  for (const s of plotModel.series) {
    for (const p of s.points) {
      if (!p) continue;
      maxVal = Math.max(maxVal, p.value, p.max ?? 0);
    }
  }
  const yCeil = niceCeiling(maxVal);
  const tickCount = 4;
  const ticks = [];
  for (let i = 0; i <= tickCount; i++) {
    ticks.push((yCeil * i) / tickCount);
  }
  const tickLabels = ticks.map((t) => formatTickValue(t, plotModel.metric));
  const tickFs = w < 440 ? 9.5 : 10;
  const maxTickPx = Math.max(...tickLabels.map((tl) => estimateTextPx(tl, tickFs, { mono: true })));
  const pl = Math.max(46, Math.ceil(16 + maxTickPx + 10));

  const endFs = w < 440 ? 9.5 : 10.5;
  const endDisplays = plotModel.series.map((s) => {
    const last = [...s.points].reverse().find(Boolean);
    return last ? last.display : "";
  });
  const maxEndPx = Math.max(36, ...endDisplays.map((d) => estimateTextPx(d, endFs, { mono: true })));
  const pr = Math.ceil(maxEndPx + 22);

  // Compute exact X coordinates first, then bound every X label strictly inside actual slot spacing
  const nX = plotModel.xValues.length;
  const plotW = Math.max(120, w - pl - pr);
  const edgePad = Math.min(22, Math.max(10, plotW * 0.08));
  const innerW = Math.max(80, plotW - edgePad * 2);
  const xs = plotModel.xValues.map((_, i) =>
    nX === 1 ? pl + plotW / 2 : pl + edgePad + (i / (nX - 1)) * innerW
  );
  const actualSlotW = nX > 1 ? xs[1] - xs[0] : plotW;
  const xFs = w < 440 ? 9.5 : 10.5;
  const maxXSlotPx = Math.max(24, actualSlotW - 8);
  const maxXChars = Math.max(4, Math.floor(maxXSlotPx / (xFs * 0.64)));

  const wrappedX = plotModel.xLabels.map((lbl) =>
    wrapLabelLines(lbl, maxXChars).map((ln) => truncateToWidth(ln, maxXSlotPx, xFs, { mono: true }))
  );
  const maxXLines = Math.max(...wrappedX.map((ls) => ls.length));
  const pb = maxXLines > 1 ? 46 : 32;

  const minPlotH = Math.max(175, plotModel.series.length * 24 + 40);
  const plotH = w < 440 ? Math.max(minPlotH, 190) : Math.max(minPlotH, 224);
  const pt = contentTop + 8;
  const h = Math.ceil(pt + plotH + pb);

  // Y gridlines & labels
  for (let i = 0; i <= tickCount; i++) {
    const ty = pt + plotH - (ticks[i] / yCeil) * plotH;
    nodes.push({
      tag: "line",
      attrs: {
        x1: pl.toFixed(1),
        y1: ty.toFixed(1),
        x2: (pl + plotW).toFixed(1),
        y2: ty.toFixed(1),
        stroke: i === 0 ? "#94a3b8" : "#e2e8f0",
        ...(i > 0 ? { "stroke-dasharray": "3,3" } : {}),
      },
    });
    nodes.push({
      tag: "text",
      attrs: {
        x: (pl - 8).toFixed(1),
        y: (ty + 3.5).toFixed(1),
        "text-anchor": "end",
        "font-family": MONO_FONT,
        "font-size": tickFs,
        fill: "#64748b",
      },
      text: tickLabels[i],
    });
  }

  // Ensure leftmost/rightmost X labels stay strictly inside [6, w - 6] without encroaching on neighbor slots
  for (let i = 0; i < nX; i++) {
    const isCur = plotModel.xValues[i] === plotModel.activeXValue;
    if (isCur) {
      nodes.push({
        tag: "line",
        attrs: {
          x1: xs[i].toFixed(1),
          y1: pt.toFixed(1),
          x2: xs[i].toFixed(1),
          y2: (pt + plotH).toFixed(1),
          stroke: "#1c5d99",
          "stroke-opacity": "0.22",
          "stroke-width": "2",
        },
      });
    }
    const lines = wrappedX[i];
    const baseY = pt + plotH + 17;
    for (let li = 0; li < lines.length; li++) {
      // Compute safe anchor/x so extreme left/right labels never clip past viewBox
      let anchor = "middle";
      let lx = xs[i];
      const halfW = estimateTextPx(lines[li], xFs, { mono: true }) / 2;
      if (lx - halfW < 6) {
        anchor = "start";
        lx = 6;
      } else if (lx + halfW > w - 6) {
        anchor = "end";
        lx = w - 6;
      }
      nodes.push({
        tag: "text",
        attrs: {
          x: lx.toFixed(1),
          y: (baseY + li * (xFs + 3)).toFixed(1),
          "text-anchor": anchor,
          "font-family": MONO_FONT,
          "font-size": xFs,
          "font-weight": isCur ? "700" : "600",
          fill: isCur ? "#1c5d99" : "#334155",
        },
        text: lines[li],
      });
    }
  }

  // Series lines, min-max whiskers, and interactive dots
  const endTargets = [];
  const endMeta = new Map();

  for (const s of plotModel.series) {
    const coords = [];
    for (let i = 0; i < nX; i++) {
      const p = s.points[i];
      if (!p) continue;
      const cy = pt + plotH - (p.value / yCeil) * plotH;
      const yMin = p.min !== null ? pt + plotH - (p.min / yCeil) * plotH : null;
      const yMax = p.max !== null ? pt + plotH - (p.max / yCeil) * plotH : null;
      coords.push({ x: xs[i], y: cy, yMin, yMax, point: p, xIndex: i });
    }
    if (coords.length === 0) continue;

    if (coords.length >= 2) {
      const ptsStr = coords.map((c) => `${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(" ");
      nodes.push({
        tag: "polyline",
        attrs: {
          fill: "none",
          stroke: s.color,
          "stroke-width": s.isConstant ? "2.0" : "2.5",
          ...(s.isConstant ? { "stroke-dasharray": "6,4", "stroke-opacity": "0.85" } : {}),
          points: ptsStr,
        },
      });
    }

    for (const c of coords) {
      // Min-max error whisker when spread is visible (> 1.5px)
      if (c.yMin !== null && c.yMax !== null && Math.abs(c.yMin - c.yMax) > 1.5) {
        nodes.push({
          tag: "line",
          attrs: {
            x1: c.x.toFixed(1),
            y1: c.yMax.toFixed(1),
            x2: c.x.toFixed(1),
            y2: c.yMin.toFixed(1),
            stroke: s.color,
            "stroke-width": "1.3",
            "stroke-opacity": "0.45",
          },
        });
      }
      const isCur = c.point.xValue === plotModel.activeXValue;
      const rangeStr =
        c.point.min !== null && c.point.max !== null
          ? ` (min–max ${formatTickValue(c.point.min, plotModel.metric)}–${formatTickValue(c.point.max, plotModel.metric)})`
          : "";
      const constStr = s.isConstant ? ` [${s.constantNote}]` : "";
      const tip = `${s.label} @ ${c.point.xLabel}: ${c.point.display}${rangeStr}${constStr}`;
      nodes.push({
        tag: "circle",
        attrs: {
          cx: c.x.toFixed(1),
          cy: c.y.toFixed(1),
          r: isCur ? "5.2" : "4.2",
          fill: s.isConstant ? "#ffffff" : s.color,
          stroke: s.isConstant ? s.color : "#ffffff",
          "stroke-width": isCur ? "2.2" : "1.5",
          class: "bp-point",
        },
        title: tip,
        interactive: { xValue: c.point.xValue, tip },
      });
    }

    const last = coords[coords.length - 1];
    endTargets.push({ id: s.id, desiredY: last.y });
    endMeta.set(s.id, { dotX: last.x, dotY: last.y, display: last.point.display, color: s.color });
  }

  // Collision-free right-margin endpoint callouts
  const placedEnd = resolveVerticalCollisions(endTargets, {
    minY: pt + 8,
    maxY: pt + plotH - 4,
    minGap: Math.max(14, endFs + 4.5),
  });
  const calloutX = pl + plotW + 10;
  for (const [sid, ly] of placedEnd.entries()) {
    const meta = endMeta.get(sid);
    if (Math.abs(ly - meta.dotY) > 2 || calloutX - meta.dotX > 12) {
      nodes.push({
        tag: "line",
        attrs: {
          x1: (meta.dotX + 5).toFixed(1),
          y1: meta.dotY.toFixed(1),
          x2: (calloutX - 3).toFixed(1),
          y2: (ly - 2).toFixed(1),
          stroke: meta.color,
          "stroke-width": "1",
          "stroke-opacity": "0.45",
        },
      });
    }
    nodes.push({
      tag: "text",
      attrs: {
        x: calloutX.toFixed(1),
        y: (ly + 3.5).toFixed(1),
        "font-family": MONO_FONT,
        "font-size": endFs,
        "font-weight": "700",
        fill: meta.color,
      },
      text: meta.display,
    });
  }

  return { width: w, height: h, nodes };
}

function layoutGroupedBarChart(plotModel, w) {
  const { nodes: headNodes, contentTop } = layoutHeaderAndLegend(plotModel, w);
  const nodes = [...headNodes];

  const labelFs = w < 440 ? 10 : 11;
  const valFs = w < 440 ? 9.5 : 10.5;
  const maxLeftBudget = Math.floor(w * (w < 440 ? 0.34 : 0.28));
  const maxLabelChars = Math.max(10, Math.floor((maxLeftBudget - 26) / (labelFs * 0.64)));

  const wrappedLabels = plotModel.xLabels.map((lbl) =>
    wrapLabelLines(lbl, maxLabelChars).map((ln) =>
      truncateToWidth(ln, maxLeftBudget - 26, labelFs, { mono: true })
    )
  );
  const maxLabelPx = Math.max(
    40,
    ...wrappedLabels.flatMap((ls) => ls.map((ln) => estimateTextPx(ln, labelFs, { mono: true })))
  );
  const left = Math.ceil(18 + maxLabelPx + 14);

  let maxVal = 0;
  let maxValPx = 40;
  for (const s of plotModel.series) {
    for (const p of s.points) {
      if (!p) continue;
      maxVal = Math.max(maxVal, p.value, p.max ?? 0);
      maxValPx = Math.max(maxValPx, estimateTextPx(p.display, valFs, { mono: true }));
    }
  }
  if (maxVal <= 0) maxVal = 0.1;
  const right = Math.ceil(maxValPx + 22);
  const plotW = Math.max(80, w - left - right);

  const barH = 12;
  const barGap = 4;
  const step = barH + barGap;
  const barsPerGroup = Math.max(1, plotModel.series.length);
  const rowH = Math.max(48, barsPerGroup * step + 18);
  const top = contentTop + 4;
  const h = Math.ceil(top + plotModel.xValues.length * rowH + 12);

  for (let gi = 0; gi < plotModel.xValues.length; gi++) {
    const xv = plotModel.xValues[gi];
    const isCur = xv === plotModel.activeXValue;
    const y = top + gi * rowH;

    if (isCur) {
      nodes.push({
        tag: "rect",
        attrs: {
          x: "10",
          y: (y + 2).toFixed(1),
          width: (w - 20).toFixed(1),
          height: (rowH - 4).toFixed(1),
          rx: "6",
          fill: "#f1f5f9",
        },
      });
    }
    nodes.push({
      tag: "line",
      attrs: { x1: "18", y1: y.toFixed(1), x2: (w - 18).toFixed(1), y2: y.toFixed(1), stroke: "#e2e8f0" },
    });

    const lines = wrappedLabels[gi];
    const midY = y + rowH / 2;
    if (lines.length === 1) {
      nodes.push({
        tag: "text",
        attrs: {
          x: "18",
          y: (midY + 4).toFixed(1),
          "font-family": MONO_FONT,
          "font-size": labelFs,
          "font-weight": "700",
          fill: isCur ? "#1c5d99" : "#0f172a",
        },
        text: lines[0],
      });
    } else {
      nodes.push({
        tag: "text",
        attrs: {
          x: "18",
          y: (midY - 3).toFixed(1),
          "font-family": MONO_FONT,
          "font-size": labelFs,
          "font-weight": "700",
          fill: isCur ? "#1c5d99" : "#0f172a",
        },
        text: lines[0],
      });
      nodes.push({
        tag: "text",
        attrs: {
          x: "18",
          y: (midY + 12).toFixed(1),
          "font-family": MONO_FONT,
          "font-size": Math.max(9, labelFs - 1),
          "font-weight": "600",
          fill: "#475569",
        },
        text: lines[1],
      });
    }

    const groupPoints = plotModel.series
      .map((s) => ({ series: s, point: s.points[gi] }))
      .filter((item) => item.point !== null);
    const blockH = groupPoints.length * step - barGap;
    const startBy = y + (rowH - blockH) / 2;

    for (let bi = 0; bi < groupPoints.length; bi++) {
      const { series: s, point: p } = groupPoints[bi];
      const by = startBy + bi * step;
      const bw = Math.max(4, (p.value / maxVal) * plotW);
      const constStr = s.isConstant ? ` [${s.constantNote}]` : "";
      const tip = `${s.label} @ ${p.xLabel}: ${p.display}${constStr}`;

      nodes.push({
        tag: "rect",
        attrs: {
          class: "data-bar bp-bar",
          x: left.toFixed(1),
          y: by.toFixed(1),
          width: bw.toFixed(1),
          height: barH,
          rx: "2.5",
          fill: s.color,
          ...(s.isConstant ? { "fill-opacity": "0.68", stroke: s.color, "stroke-dasharray": "4,2" } : {}),
        },
        title: tip,
        interactive: { xValue: xv, tip },
      });

      // Min-max whisker overlay if range exists
      if (p.min !== null && p.max !== null && p.max > p.min) {
        const wx0 = left + (p.min / maxVal) * plotW;
        const wx1 = left + (p.max / maxVal) * plotW;
        if (wx1 - wx0 > 2) {
          const wy = by + barH / 2;
          nodes.push({
            tag: "line",
            attrs: {
              x1: wx0.toFixed(1),
              y1: wy.toFixed(1),
              x2: wx1.toFixed(1),
              y2: wy.toFixed(1),
              stroke: "#0f172a",
              "stroke-width": "1.2",
              "stroke-opacity": "0.55",
            },
          });
        }
      }

      const labelX = Math.max(
        left + bw + 7,
        p.max !== null ? left + (p.max / maxVal) * plotW + 7 : left + bw + 7
      );
      nodes.push({
        tag: "text",
        attrs: {
          x: labelX.toFixed(1),
          y: (by + barH - 2).toFixed(1),
          "font-family": MONO_FONT,
          "font-size": valFs,
          "font-weight": "700",
          fill: "#0f172a",
        },
        text: p.display,
      });
    }
  }

  return { width: w, height: h, nodes };
}

export function computeLayout(plotModel, { width = 760 } = {}) {
  const w = Math.max(320, Math.min(1200, Math.round(width || 760)));
  const inner =
    plotModel.chartMode === "line" && plotModel.xValues.length >= 2
      ? layoutLineChart(plotModel, w)
      : layoutGroupedBarChart(plotModel, w);
  const bg = {
    tag: "rect",
    attrs: { width: inner.width, height: inner.height, rx: "10", fill: "#ffffff", stroke: "#cbd5e1" },
  };
  return {
    width: inner.width,
    height: inner.height,
    ariaLabel: `${plotModel.title} — ${plotModel.subtitle}`,
    nodes: [bg, ...inner.nodes],
  };
}

function escapeXml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

export function renderSvgString(plotModel, opts = {}) {
  const layout = computeLayout(plotModel, opts);
  const metaJson = JSON.stringify(buildSliceMetadata(plotModel));
  const lines = [
    `<svg xmlns="${SVG_NS}" viewBox="0 0 ${layout.width} ${layout.height}" width="${layout.width}" height="${layout.height}" role="img" aria-label="${escapeXml(layout.ariaLabel)}">`,
    `  <metadata data-benchplot="1">${escapeXml(metaJson)}</metadata>`,
  ];
  for (const n of layout.nodes) {
    const attrStr = Object.entries(n.attrs || {})
      .map(([k, v]) => `${k}="${escapeXml(v)}"`)
      .join(" ");
    if (n.text !== undefined) {
      lines.push(`  <${n.tag} ${attrStr}>${escapeXml(n.text)}</${n.tag}>`);
    } else if (n.title !== undefined) {
      lines.push(`  <${n.tag} ${attrStr}><title>${escapeXml(n.title)}</title></${n.tag}>`);
    } else {
      lines.push(`  <${n.tag} ${attrStr}/>`);
    }
  }
  lines.push("</svg>");
  return `${lines.join("\n")}\n`;
}

export function renderSvgElement(plotModel, { width = 760, doc = document, onSelectX, onHover } = {}) {
  const layout = computeLayout(plotModel, { width });
  const svg = doc.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", `0 0 ${layout.width} ${layout.height}`);
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", layout.ariaLabel);
  svg.classList.add("bp-svg");

  for (const n of layout.nodes) {
    const el = doc.createElementNS(SVG_NS, n.tag);
    for (const [k, v] of Object.entries(n.attrs || {})) {
      el.setAttribute(k, String(v));
    }
    if (n.text !== undefined) {
      el.textContent = n.text;
    }
    if (n.title !== undefined) {
      const titleEl = doc.createElementNS(SVG_NS, "title");
      titleEl.textContent = n.title;
      el.appendChild(titleEl);
    }
    if (n.interactive) {
      el.style.cursor = "pointer";
      if (onHover) {
        el.addEventListener("mouseenter", () => onHover(n.interactive.tip));
      }
      if (onSelectX) {
        el.addEventListener("click", () => onSelectX(n.interactive.xValue));
      }
    }
    svg.appendChild(el);
  }
  return svg;
}

export const vanillaSvgRenderer = {
  id: "vanilla-svg",
  computeLayout,
  renderSvgString,
  renderSvgElement,
};

// --- bench-plot.js ---
/**
 * <bench-plot> — Zero-dependency, Shadow-DOM Web Component for slicing, plotting,
 * and exporting multi-dimensional benchmark & experiment cubes.
 *
 * Strictly zero innerHTML (all DOM nodes created via createElement / createElementNS / textContent).
 * Supports pluggable renderers via `el.renderer = customRenderer` (defaults to vanillaSvgRenderer).
 */


const COMPONENT_CSS = `
:host {
  display: block;
  font-family: var(--bp-font, -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif);
  color: var(--bp-ink, #0f172a);
  --bp-accent-eff: var(--bp-accent, #1c5d99);
  --bp-bg-eff: var(--bp-bg, #ffffff);
  --bp-surface-eff: var(--bp-surface, #f8fafc);
  --bp-border-eff: var(--bp-border, #cbd5e1);
  --bp-muted-eff: var(--bp-muted, #475569);
  --bp-mono-eff: var(--bp-mono, ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace);
  --bp-radius-eff: var(--bp-radius, 12px);
}
* { box-sizing: border-box; }
.bp-card {
  background: var(--bp-bg-eff);
  border: 1px solid var(--bp-border-eff);
  border-radius: var(--bp-radius-eff);
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.bp-top {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: flex-start;
  gap: 8px 16px;
  border-bottom: 1px solid #e2e8f0;
  padding-bottom: 10px;
}
.bp-title-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.bp-title {
  margin: 0;
  font-size: 15px;
  font-weight: 700;
  line-height: 1.3;
  color: var(--bp-ink, #0f172a);
}
.bp-capsule-link {
  font-family: var(--bp-mono-eff);
  font-size: 11px;
  font-weight: 700;
  color: var(--bp-accent-eff);
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  border-radius: 999px;
  padding: 2px 8px;
  text-decoration: none;
}
.bp-capsule-link:hover {
  background: #dbeafe;
  text-decoration: underline;
}
.bp-subtitle {
  margin: 3px 0 0;
  font-size: 12px;
  color: var(--bp-muted-eff);
  line-height: 1.4;
}
.bp-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.bp-btn {
  appearance: none;
  border: 1px solid var(--bp-border-eff);
  background: var(--bp-surface-eff);
  color: var(--bp-ink, #0f172a);
  font-family: inherit;
  font-size: 11.5px;
  font-weight: 600;
  padding: 5px 10px;
  border-radius: 7px;
  cursor: pointer;
  transition: background 120ms ease, border-color 120ms ease;
}
.bp-btn:hover {
  background: #e2e8f0;
  border-color: #94a3b8;
}
.bp-controls {
  display: flex;
  flex-direction: column;
  gap: 8px;
  background: var(--bp-surface-eff);
  border: 1px solid #e2e8f0;
  border-radius: 9px;
  padding: 10px 12px;
}
.bp-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 8px;
}
.bp-row-label {
  font-size: 11px;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  color: var(--bp-muted-eff);
  min-width: 96px;
}
.bp-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}
.bp-pill {
  appearance: none;
  border: 1px solid var(--bp-border-eff);
  background: #ffffff;
  color: var(--bp-ink, #0f172a);
  font-family: inherit;
  font-size: 12px;
  font-weight: 600;
  padding: 4px 10px;
  border-radius: 999px;
  cursor: pointer;
  transition: background 120ms ease, color 120ms ease, border-color 120ms ease;
}
.bp-pill:hover {
  border-color: var(--bp-accent-eff);
}
.bp-pill[aria-pressed="true"] {
  background: var(--bp-accent-eff);
  border-color: var(--bp-accent-eff);
  color: #ffffff;
}
.bp-pill-subtle[aria-pressed="true"] {
  background: #0f172a;
  border-color: #0f172a;
  color: #ffffff;
}
.bp-divider {
  height: 1px;
  background: #e2e8f0;
  margin: 2px 0;
}
.bp-notice {
  font-size: 12px;
  color: #065f46;
  background: #ecfdf5;
  border: 1px solid #a7f3d0;
  border-radius: 8px;
  padding: 7px 10px;
  line-height: 1.4;
}
.bp-stage {
  width: 100%;
  overflow: hidden;
}
.bp-svg {
  display: block;
  width: 100%;
  height: auto;
}
.bp-footer {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 6px 14px;
  font-size: 12px;
  color: var(--bp-muted-eff);
  background: var(--bp-surface-eff);
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 8px 11px;
}
.bp-headline {
  font-weight: 700;
  color: var(--bp-ink, #0f172a);
}
.bp-readout {
  font-family: var(--bp-mono-eff);
  font-size: 11.5px;
}
.bp-note-box {
  background: var(--bp-surface-eff);
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 9px 12px;
  font-size: 12px;
}
.bp-note-box pre {
  margin: 6px 0 0;
  padding: 8px 10px;
  background: #0f172a;
  color: #e2e8f0;
  border-radius: 6px;
  font-family: var(--bp-mono-eff);
  font-size: 11.5px;
  overflow-x: auto;
  white-space: pre-wrap;
}
.bp-error {
  color: #991b1b;
  background: #fef2f2;
  border: 1px solid #fecaca;
  border-radius: 8px;
  padding: 10px 12px;
  font-size: 12.5px;
  font-family: var(--bp-mono-eff);
}
`;

function safeExternalHref(uri) {
  if (typeof uri !== "string" || !uri.trim()) return null;
  try {
    const parsed = new URL(uri.trim());
    if (parsed.protocol === "https:" || parsed.protocol === "http:") {
      return parsed.href;
    }
  } catch {
    return null;
  }
  return null;
}

function triggerDownload(filename, content, mimeType) {
  const blob = new Blob([content], { type: mimeType });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

const BaseHTMLElement = typeof HTMLElement !== "undefined" ? HTMLElement : class {};

export class BenchPlotElement extends BaseHTMLElement {
  static get observedAttributes() {
    return ["src", "sync-hash"];
  }

  constructor() {
    super();
    this._cube = null;
    this._state = null;
    this._renderer = vanillaSvgRenderer;
    this._width = 760;
    this._resizeObserver = null;
    this._hoverTip = "";
    this._shadow = this.attachShadow({ mode: "open" });

    const style = document.createElement("style");
    style.textContent = COMPONENT_CSS;
    this._shadow.appendChild(style);

    this._root = document.createElement("div");
    this._root.className = "bp-card";
    this._shadow.appendChild(this._root);
  }

  get renderer() {
    return this._renderer;
  }

  set renderer(r) {
    if (!r || typeof r.renderSvgElement !== "function" || typeof r.renderSvgString !== "function") {
      throw new Error("Renderer must implement renderSvgElement() and renderSvgString()");
    }
    this._renderer = r;
    this._render();
  }

  get data() {
    return this._cube;
  }

  set data(cube) {
    this._loadCubeObject(cube);
  }

  setCube(cube) {
    this._loadCubeObject(cube);
  }

  get state() {
    return this._state ? { ...this._state, dims: { ...this._state.dims } } : null;
  }

  loadCsv(csvText, options = {}) {
    try {
      const cube = parseCsvToCube(csvText, options);
      this._loadCubeObject(cube);
    } catch (err) {
      this._renderError(err.message || String(err));
    }
  }

  connectedCallback() {
    if (typeof ResizeObserver !== "undefined") {
      this._resizeObserver = new ResizeObserver((entries) => {
        const w = Math.round(entries[0]?.contentRect?.width || 0);
        if (w >= 280 && Math.abs(w - this._width) >= 12) {
          this._width = Math.max(320, w - 34);
          this._renderChartOnly();
        }
      });
      this._resizeObserver.observe(this);
    }

    if (!this._cube) {
      const inlineScript = this.querySelector('script[type="application/json"]');
      if (inlineScript && inlineScript.textContent && inlineScript.textContent.trim()) {
        try {
          this._loadCubeObject(JSON.parse(inlineScript.textContent));
          return;
        } catch (err) {
          this._renderError(`Invalid embedded JSON cube: ${err.message}`);
          return;
        }
      }
      const src = this.getAttribute("src");
      if (src) {
        this._fetchCube(src);
      }
    }
  }

  disconnectedCallback() {
    if (this._resizeObserver) {
      this._resizeObserver.disconnect();
      this._resizeObserver = null;
    }
  }

  attributeChangedCallback(name, oldVal, newVal) {
    if (name === "src" && newVal && newVal !== oldVal && this.isConnected) {
      this._fetchCube(newVal);
    }
  }

  async _fetchCube(url) {
    try {
      const res = await fetch(url);
      if (!res.ok) throw new Error(`HTTP ${res.status} fetching cube`);
      const json = await res.json();
      this._loadCubeObject(json);
    } catch (err) {
      this._renderError(`Failed to load cube: ${err.message}`);
    }
  }

  _loadCubeObject(cube) {
    try {
      this._cube = validateCube(cube);
      const useHash = this.hasAttribute("sync-hash");
      const hashOverrides =
        useHash && typeof window !== "undefined"
          ? decodeStateFromHash(window.location.hash, this._cube)
          : {};
      this._state = createInitialState(this._cube, hashOverrides);
      this._hoverTip = "";
      const rectW = Math.round(this.getBoundingClientRect().width || 0);
      if (rectW >= 320) this._width = Math.max(320, rectW - 34);
      this._render();
    } catch (err) {
      this._renderError(err.message || String(err));
    }
  }

  _emitChange(plotModel) {
    const meta = resolveCubeMeta(this._cube);
    if (this.hasAttribute("sync-hash") && typeof window !== "undefined" && window.history) {
      const hash = encodeStateToHash(this._state, { cubeId: meta.cube_id });
      window.history.replaceState(null, "", hash);
    }
    this.dispatchEvent(
      new CustomEvent("slice-change", {
        bubbles: true,
        composed: true,
        detail: {
          cubeId: meta.cube_id,
          sliceId: plotModel.sliceId,
          canonicalStem: plotModel.canonicalStem,
          state: this.state,
          plotModel,
        },
      })
    );
  }

  _renderError(msg) {
    const box = document.createElement("div");
    box.className = "bp-error";
    box.textContent = `bench-plot error: ${msg}`;
    this._root.replaceChildren(box);
  }

  _makePillRow(labelText, items, activeKey, onSelect, { subtle = false } = {}) {
    const row = document.createElement("div");
    row.className = "bp-row";
    const lbl = document.createElement("span");
    lbl.className = "bp-row-label";
    lbl.textContent = labelText;
    row.appendChild(lbl);

    const pills = document.createElement("div");
    pills.className = "bp-pills";
    for (const item of items) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = subtle ? "bp-pill bp-pill-subtle" : "bp-pill";
      btn.setAttribute("aria-pressed", item.key === activeKey ? "true" : "false");
      btn.textContent = item.label;
      btn.addEventListener("click", () => onSelect(item.key));
      pills.appendChild(btn);
    }
    row.appendChild(pills);
    return row;
  }

  _renderChartOnly() {
    if (!this._cube || !this._state || !this._stageEl) return;
    const plotModel = buildPlotModel(this._cube, this._state);
    const svgEl = this._renderer.renderSvgElement(plotModel, {
      width: this._width,
      doc: document,
      onSelectX: (xv) => {
        this._state.dims[plotModel.xDim.key] = xv;
        this._hoverTip = "";
        this._render();
      },
      onHover: (tip) => {
        this._hoverTip = tip;
        if (this._readoutEl) this._readoutEl.textContent = tip;
      },
    });
    this._stageEl.replaceChildren(svgEl);
  }

  _render() {
    if (!this._cube || !this._state) return;
    const plotModel = buildPlotModel(this._cube, this._state);
    const frag = document.createDocumentFragment();

    // Header + utility actions
    const top = document.createElement("div");
    top.className = "bp-top";

    const titles = document.createElement("div");
    const titleRow = document.createElement("div");
    titleRow.className = "bp-title-row";
    const h = document.createElement("h3");
    h.className = "bp-title";
    h.textContent = this._cube.title;
    titleRow.appendChild(h);

    const safeHref = safeExternalHref(plotModel.meta.source_uri);
    if (safeHref) {
      const link = document.createElement("a");
      link.className = "bp-capsule-link";
      link.href = safeHref;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = `${plotModel.meta.cube_id} ↗`;
      link.title = `Open source capsule ${plotModel.meta.cube_id}`;
      titleRow.appendChild(link);
    }
    titles.appendChild(titleRow);
    if (this._cube.subtitle) {
      const sub = document.createElement("p");
      sub.className = "bp-subtitle";
      sub.textContent = this._cube.subtitle;
      titles.appendChild(sub);
    }
    top.appendChild(titles);

    const actions = document.createElement("div");
    actions.className = "bp-actions";

    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className = "bp-btn";
    copyBtn.textContent = "Copy Link";
    copyBtn.addEventListener("click", async () => {
      const hash = encodeStateToHash(this._state, { cubeId: plotModel.meta.cube_id });
      const url = `${window.location.origin}${window.location.pathname}${window.location.search}${hash}`;
      if (window.history) window.history.replaceState(null, "", hash);
      try {
        if (navigator.clipboard) await navigator.clipboard.writeText(url);
        copyBtn.textContent = "Copied ✓";
        setTimeout(() => { copyBtn.textContent = "Copy Link"; }, 1400);
      } catch {
        copyBtn.textContent = "URL Updated";
        setTimeout(() => { copyBtn.textContent = "Copy Link"; }, 1400);
      }
    });
    actions.appendChild(copyBtn);

    const svgBtn = document.createElement("button");
    svgBtn.type = "button";
    svgBtn.className = "bp-btn";
    svgBtn.textContent = "Download SVG";
    svgBtn.addEventListener("click", () => {
      const svgStr = this._renderer.renderSvgString(plotModel, { width: Math.max(760, this._width) });
      const fname = buildCanonicalArtifactName(plotModel, "svg");
      triggerDownload(fname, svgStr, "image/svg+xml;charset=utf-8");
    });
    actions.appendChild(svgBtn);

    const csvBtn = document.createElement("button");
    csvBtn.type = "button";
    csvBtn.className = "bp-btn";
    csvBtn.textContent = "Download CSV";
    csvBtn.addEventListener("click", () => {
      const csvStr = exportSliceCsv(plotModel);
      const fname = buildCanonicalArtifactName(plotModel, "csv");
      triggerDownload(fname, csvStr, "text/csv;charset=utf-8");
    });
    actions.appendChild(csvBtn);

    top.appendChild(actions);
    frag.appendChild(top);

    // Controls block: Plot axes/metric/chart + pinned dimension filters
    const controls = document.createElement("div");
    controls.className = "bp-controls";

    const multiDims = this._cube.dimensions.filter((d) => d.values.length >= 2);
    if (multiDims.length > 1) {
      controls.appendChild(
        this._makePillRow(
          "Plot across",
          multiDims.map((d) => ({ key: d.key, label: d.label })),
          this._state.xAxis,
          (key) => {
            this._state.xAxis = key;
            this._hoverTip = "";
            this._render();
          },
          { subtle: true }
        )
      );
    }

    if (this._cube.metrics.length > 1) {
      controls.appendChild(
        this._makePillRow(
          "Metric",
          this._cube.metrics.map((m) => ({ key: m.key, label: m.unit ? `${m.label} (${m.unit})` : m.label })),
          this._state.metric,
          (key) => {
            this._state.metric = key;
            this._hoverTip = "";
            this._render();
          },
          { subtle: true }
        )
      );
    }

    controls.appendChild(
      this._makePillRow(
        "Chart type",
        [
          { key: "auto", label: `Auto (${plotModel.chartMode === "line" ? "Line" : "Bars"})` },
          { key: "line", label: "Line" },
          { key: "bar", label: "Grouped Bars" },
        ],
        this._state.chartType,
        (key) => {
          this._state.chartType = key;
          this._hoverTip = "";
          this._render();
        },
        { subtle: true }
      )
    );

    const pinnedDims = this._cube.dimensions.filter((d) => d.key !== plotModel.xDim.key && d.values.length > 1);
    if (pinnedDims.length > 0) {
      const div = document.createElement("div");
      div.className = "bp-divider";
      controls.appendChild(div);
      for (const d of pinnedDims) {
        controls.appendChild(
          this._makePillRow(
            d.label,
            d.values.map((v) => ({ key: v, label: dimValueLabel(d, v) })),
            this._state.dims[d.key],
            (val) => {
              this._state.dims[d.key] = val;
              this._hoverTip = "";
              this._render();
            }
          )
        );
      }
    }
    frag.appendChild(controls);

    // Constant-series explanation banner when applicable
    const constSeries = plotModel.series.filter((s) => s.isConstant);
    if (constSeries.length > 0) {
      const notice = document.createElement("div");
      notice.className = "bp-notice";
      notice.textContent = constSeries
        .map((s) => `${s.label}: ${s.constantNote}`)
        .join(" · ");
      frag.appendChild(notice);
    }

    // Responsive SVG chart stage
    const stage = document.createElement("div");
    stage.className = "bp-stage";
    this._stageEl = stage;
    frag.appendChild(stage);

    // Headline + live hover readout footer
    const footer = document.createElement("div");
    footer.className = "bp-footer";
    const headlineEl = document.createElement("span");
    headlineEl.className = "bp-headline";
    headlineEl.textContent = plotModel.headline || plotModel.pinnedSummary;
    const readoutEl = document.createElement("span");
    readoutEl.className = "bp-readout";
    readoutEl.textContent =
      this._hoverTip ||
      `Selected ${plotModel.xDim.label}: ${dimValueLabel(plotModel.xDim, plotModel.activeXValue)} (hover or click any point)`;
    this._readoutEl = readoutEl;
    footer.appendChild(headlineEl);
    footer.appendChild(readoutEl);
    frag.appendChild(footer);

    // Optional context notes / SQL block
    if (plotModel.activeNotes.length > 0) {
      for (const note of plotModel.activeNotes) {
        const box = document.createElement("div");
        box.className = "bp-note-box";
        const strong = document.createElement("strong");
        strong.textContent = note.label || `${note.dimKey} = ${note.dimValue}`;
        box.appendChild(strong);
        if (note.note) {
          const p = document.createElement("span");
          p.textContent = ` — ${note.note}`;
          box.appendChild(p);
        }
        if (note.code) {
          const pre = document.createElement("pre");
          pre.textContent = note.code;
          box.appendChild(pre);
        }
        frag.appendChild(box);
      }
    }

    this._root.replaceChildren(frag);
    this._renderChartOnly();
    this._emitChange(plotModel);
  }
}

export function registerBenchPlot(tagName = "bench-plot") {
  if (typeof customElements !== "undefined" && !customElements.get(tagName)) {
    customElements.define(tagName, BenchPlotElement);
  }
}

registerBenchPlot();
