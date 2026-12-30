/**
 * Interactive SQLBenchDAG Capsule Explorer controller (zero innerHTML, CodeQL-clean).
 * Drives <bench-plot> from generated catalog.json and supports #bp_id=<capsule> permalinks
 * plus local CSV/JSON file uploads.
 */

import { extractCubeIdFromHash } from "../benchplot.js";

const catalogEl = document.getElementById("catalog-data");
const plotEl = document.getElementById("capsule-benchplot");
const statusEl = document.getElementById("exp-status");
const searchEl = document.getElementById("exp-search");
const tagPillsEl = document.getElementById("exp-tag-pills");
const fileInput = document.getElementById("exp-file-input");

const catalog = catalogEl ? JSON.parse(catalogEl.textContent || '{"cubes":[]}') : { cubes: [] };
const entries = Array.isArray(catalog.cubes) ? catalog.cubes : [];
const byId = new Map(entries.map((e) => [e.cube_id, e]));
const cubeCache = new Map();

let activeTag = "all";

function safeHref(uri) {
  if (typeof uri !== "string" || !uri.trim()) return null;
  try {
    const u = new URL(uri.trim());
    if (u.protocol === "https:" || u.protocol === "http:") return u.href;
  } catch {
    return null;
  }
  return null;
}

function setStatusLoaded(cube, fallbackLabel) {
  if (!statusEl) return;
  statusEl.replaceChildren();
  const cid = cube && cube.meta ? cube.meta.cube_id : fallbackLabel;
  const href = cube && cube.meta ? safeHref(cube.meta.source_uri) : null;
  statusEl.appendChild(document.createTextNode("Loaded capsule "));
  if (href) {
    const a = document.createElement("a");
    a.href = href;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    a.textContent = `${cid} ↗`;
    statusEl.appendChild(a);
  } else {
    const s = document.createElement("strong");
    s.textContent = String(cid);
    statusEl.appendChild(s);
  }
  if (cube && Array.isArray(cube.records)) {
    statusEl.appendChild(
      document.createTextNode(
        ` · ${cube.records.length} aggregated cells · ${cube.dimensions.length} dimensions · ${cube.metrics.length} metric(s)`
      )
    );
  }
}

function markActiveCard(cubeId) {
  for (const card of document.querySelectorAll(".exp-card")) {
    card.classList.toggle("is-active", card.dataset.cubeId === cubeId);
  }
}

async function selectCube(cubeId) {
  const entry = byId.get(cubeId);
  if (!entry || !plotEl) return;
  markActiveCard(cubeId);
  if (statusEl) statusEl.textContent = `Loading capsule ${cubeId}…`;
  try {
    let cube = cubeCache.get(cubeId);
    if (!cube) {
      const res = await fetch(entry.cube_path);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      cube = await res.json();
      cubeCache.set(cubeId, cube);
    }
    plotEl.setCube(cube);
    setStatusLoaded(cube, cubeId);
  } catch (err) {
    if (statusEl) statusEl.textContent = `Failed to load capsule ${cubeId}: ${err.message}`;
  }
}

function applyFilters() {
  const q = (searchEl ? searchEl.value : "").trim().toLowerCase();
  for (const card of document.querySelectorAll(".exp-card")) {
    const entry = byId.get(card.dataset.cubeId);
    if (!entry) continue;
    const tags = Array.isArray(entry.tags) ? entry.tags : [];
    const tagOk = activeTag === "all" || tags.includes(activeTag);
    const haystack = [
      entry.cube_id,
      entry.slug,
      entry.title,
      entry.dataset || "",
      ...(entry.series || []),
      ...tags,
    ]
      .join(" ")
      .toLowerCase();
    const qOk = !q || haystack.includes(q);
    card.classList.toggle("is-hidden", !(tagOk && qOk));
  }
}

function initTags() {
  if (!tagPillsEl) return;
  const counts = new Map();
  for (const e of entries) {
    for (const t of e.tags || []) {
      counts.set(t, (counts.get(t) || 0) + 1);
    }
  }
  const topTags = [...counts.entries()]
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
    .slice(0, 8)
    .map(([t]) => t);

  const items = ["all", ...topTags];
  for (const tag of items) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "exp-tag-pill";
    btn.setAttribute("aria-pressed", tag === activeTag ? "true" : "false");
    btn.textContent = tag === "all" ? `All (${entries.length})` : tag;
    btn.addEventListener("click", () => {
      activeTag = tag;
      for (const b of tagPillsEl.querySelectorAll("button")) {
        b.setAttribute("aria-pressed", b === btn ? "true" : "false");
      }
      applyFilters();
    });
    tagPillsEl.appendChild(btn);
  }
}

for (const btn of document.querySelectorAll("[data-select-cube]")) {
  btn.addEventListener("click", () => selectCube(btn.dataset.selectCube));
}

if (searchEl) {
  searchEl.addEventListener("input", applyFilters);
}

if (fileInput) {
  fileInput.addEventListener("change", async (e) => {
    const file = e.target.files && e.target.files[0];
    if (!file || !plotEl) return;
    const text = await file.text();
    markActiveCard(null);
    if (file.name.toLowerCase().endsWith(".json")) {
      const parsed = JSON.parse(text);
      plotEl.setCube(parsed);
      setStatusLoaded(parsed, file.name);
    } else {
      plotEl.loadCsv(text, { title: file.name });
      setStatusLoaded(plotEl.data, file.name);
    }
  });
}

initTags();

const hashCubeId = extractCubeIdFromHash(window.location.hash);
if (hashCubeId && byId.has(hashCubeId)) {
  selectCube(hashCubeId);
} else if (entries.length > 0) {
  selectCube(entries[0].cube_id);
}
