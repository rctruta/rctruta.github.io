/* Shared zero-dependency interactive runtime for /studies/ pages.
   - Sticky TOC scroll-spy + mobile chapter jump menu
   - Generic axis-driven interactive matrix explorer (supports N explorers per page,
     pure DOM API, zero innerHTML, zero study-specific hardcoding) */
(() => {
  "use strict";

  function initNavigation() {
    const tocLinks = Array.from(document.querySelectorAll(".toc a[href^='#']"));
    const jump = document.getElementById("jump");
    const chapters = Array.from(document.querySelectorAll("section.chapter[id]"));

    if (jump) {
      jump.addEventListener("change", () => {
        const targetId = jump.value;
        if (!targetId || targetId === "top") {
          window.scrollTo({ top: 0, behavior: "smooth" });
          return;
        }
        const el = document.getElementById(targetId);
        if (el) el.scrollIntoView({ behavior: "smooth" });
      });
    }

    if (!chapters.length || !tocLinks.length || !("IntersectionObserver" in window)) {
      return;
    }

    const linkById = new Map();
    tocLinks.forEach((a) => {
      const id = a.getAttribute("href").slice(1);
      linkById.set(id, a);
    });

    const setActive = (id) => {
      tocLinks.forEach((a) => a.classList.remove("active"));
      const activeLink = linkById.get(id);
      if (activeLink) activeLink.classList.add("active");
      if (jump && Array.from(jump.options || []).some((opt) => opt.value === id)) {
        jump.value = id;
      }
    };

    const observer = new IntersectionObserver(
      (entries) => {
        const visible = entries
          .filter((e) => e.isIntersecting)
          .sort((a, b) => a.boundingClientRect.top - b.boundingClientRect.top);
        if (visible.length > 0) {
          setActive(visible[0].target.id);
        }
      },
      { rootMargin: "-18% 0px -68% 0px", threshold: 0.01 }
    );

    chapters.forEach((ch) => observer.observe(ch));
  }

  function clearNode(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function formatDuration(sec) {
    if (sec === null || sec === undefined) return "n/a";
    if (sec < 1.0) return `${(sec * 1000).toFixed(1)} ms`;
    return `${sec.toFixed(2)} s`;
  }

  function mountExplorer(root, payload) {
    const controlsEl = root.querySelector("[data-controls]");
    const secondaryEl = root.querySelector("[data-secondary]");
    const headlineEl = root.querySelector("[data-headline]");
    const metaEl = root.querySelector("[data-meta]");
    const barsEl = root.querySelector("[data-bars]");
    const trendEl = root.querySelector("[data-trend]");
    const sqlEl = root.querySelector("[data-sql]");

    const TONE_HEX = {
      accent: "#1c5d99",
      indigo: "#4f46e5",
      amber: "#b45309",
      emerald: "#047857",
      slate: "#475569",
    };

    function renderTrendChart() {
      if (!trendEl) return;
      clearNode(trendEl);
      const tAxisKey = payload.trend_axis;
      if (!tAxisKey) {
        trendEl.style.display = "none";
        return;
      }
      const tAxis = axes.find((a) => a.key === tAxisKey);
      if (!tAxis || !tAxis.values || tAxis.values.length < 2) {
        trendEl.style.display = "none";
        return;
      }
      trendEl.style.display = "block";
      const xVals = tAxis.values;
      const xLabels = xVals.map((v) => (tAxis.labels && tAxis.labels[v]) || v);

      const seriesData = (payload.series || [])
        .map((s) => {
          const pts = xVals.map((xv) => {
            const sl = (payload.records && payload.records[signatureFor({ [tAxisKey]: xv })]) || {};
            const r = sl[s.id];
            return r && typeof r.duration === "number" ? { xv, dur: r.duration, min: r.min, max: r.max } : null;
          });
          return { id: s.id, label: s.label, color: TONE_HEX[s.tone] || "#1c5d99", pts };
        })
        .filter((s) => s.pts.some(Boolean));

      if (!seriesData.length) {
        trendEl.style.display = "none";
        return;
      }

      const head = document.createElement("div");
      head.className = "trend-head";
      const titleEl = document.createElement("div");
      titleEl.className = "trend-title";
      titleEl.textContent = `Scaling Trend Across ${tAxis.label} (Click any point to inspect)`;
      const readoutEl = document.createElement("div");
      readoutEl.className = "trend-readout";
      readoutEl.textContent = `Selected: ${(tAxis.labels && tAxis.labels[state[tAxisKey]]) || state[tAxisKey]}`;
      head.appendChild(titleEl);
      head.appendChild(readoutEl);
      trendEl.appendChild(head);

      const NS = "http://www.w3.org/2000/svg";
      const el = (tag, attrs) => {
        const node = document.createElementNS(NS, tag);
        Object.entries(attrs || {}).forEach(([k, v]) => node.setAttribute(k, String(v)));
        return node;
      };

      const W = 760, H = 228, pl = 56, pr = 26, pt = 34, pb = 38;
      const pw = W - pl - pr, ph = H - pt - pb;
      let maxY = 0.05;
      seriesData.forEach((s) => s.pts.forEach((p) => { if (p) maxY = Math.max(maxY, p.dur); }));
      const yCeil = maxY < 1.0 ? Math.ceil(maxY * 10) / 10 : Math.ceil(maxY * 1.12);

      const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, class: "trend-svg", role: "img", "aria-label": `Scaling trend across ${tAxis.label}` });
      svg.appendChild(el("rect", { width: W, height: H, rx: 8, fill: "#ffffff", stroke: "#cbd5e1" }));

      // Inline legend
      let lx = 16;
      seriesData.forEach((s) => {
        svg.appendChild(el("rect", { x: lx, y: 10, width: 10, height: 10, rx: 2, fill: s.color }));
        const lt = el("text", { x: lx + 14, y: 19, "font-size": 10.5, "font-weight": 600, fill: "#0f172a", "font-family": "-apple-system,Helvetica,Arial,sans-serif" });
        lt.textContent = s.label;
        svg.appendChild(lt);
        lx += Math.min(250, s.label.length * 6.1 + 32);
      });

      // Y gridlines
      for (let step = 0; step <= 4; step++) {
        const val = (yCeil * step) / 4;
        const gy = pt + ph - (step / 4) * ph;
        svg.appendChild(el("line", { x1: pl, y1: gy.toFixed(1), x2: W - pr, y2: gy.toFixed(1), stroke: "#e2e8f0", "stroke-dasharray": "3,3" }));
        const yt = el("text", { x: pl - 8, y: (gy + 3.5).toFixed(1), "text-anchor": "end", "font-size": 10, fill: "#64748b", "font-family": "ui-monospace,Menlo,monospace" });
        yt.textContent = formatDuration(val);
        svg.appendChild(yt);
      }

      const xs = xVals.map((_, i) => pl + (i / (xVals.length - 1)) * pw);
      xVals.forEach((xv, i) => {
        const isCur = state[tAxisKey] === xv;
        if (isCur) {
          svg.appendChild(el("line", { x1: xs[i].toFixed(1), y1: pt, x2: xs[i].toFixed(1), y2: pt + ph, stroke: "#1c5d99", "stroke-opacity": "0.25", "stroke-width": 2 }));
        }
        const xt = el("text", { x: xs[i].toFixed(1), y: H - 14, "text-anchor": "middle", "font-size": 11, "font-weight": isCur ? 800 : 600, fill: isCur ? "#1c5d99" : "#334155", "font-family": "ui-monospace,Menlo,monospace" });
        xt.textContent = xLabels[i];
        svg.appendChild(xt);
      });

      seriesData.forEach((s) => {
        const coords = [];
        s.pts.forEach((p, i) => {
          if (!p) return;
          const cy = pt + ph - (p.dur / yCeil) * ph;
          coords.push({ x: xs[i], y: cy, p, label: xLabels[i] });
        });
        if (coords.length >= 2) {
          svg.appendChild(el("polyline", { fill: "none", stroke: s.color, "stroke-width": 2.4, points: coords.map((c) => `${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(" ") }));
        }
        coords.forEach((c) => {
          const isCur = state[tAxisKey] === c.p.xv;
          const dot = el("circle", {
            cx: c.x.toFixed(1),
            cy: c.y.toFixed(1),
            r: isCur ? 5.5 : 4.2,
            fill: s.color,
            stroke: "#ffffff",
            "stroke-width": isCur ? 2 : 1.3,
            class: "trend-dot",
          });
          const tipText = `${s.label} @ ${c.label}: ${formatDuration(c.p.dur)} (min–max ${formatDuration(c.p.min)}–${formatDuration(c.p.max)})`;
          const titleNode = el("title");
          titleNode.textContent = tipText;
          dot.appendChild(titleNode);
          dot.addEventListener("mouseenter", () => { readoutEl.textContent = tipText; });
          dot.addEventListener("click", () => {
            state[tAxisKey] = c.p.xv;
            render();
          });
          svg.appendChild(dot);
        });
      });

      trendEl.appendChild(svg);
    }

    const axes = payload.axes || [];
    const axisKeys = axes.map((a) => a.key);
    const state = {};
    axes.forEach((a) => {
      state[a.key] = a.default;
    });

    const buttonsByAxis = new Map();

    function makeAxisGroup(axis) {
      const grp = document.createElement("div");
      grp.className = "ctrl-group";
      const lbl = document.createElement("label");
      lbl.textContent = axis.label;
      grp.appendChild(lbl);

      const row = document.createElement("div");
      row.className = "pill-row";
      const btns = [];
      const labelMap = axis.labels || {};
      axis.values.forEach((val) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "pill";
        btn.textContent = labelMap[val] || val;
        btn.setAttribute("aria-pressed", String(state[axis.key] === val));
        btn.addEventListener("click", () => {
          state[axis.key] = val;
          render();
        });
        btns.push({ val, btn });
        row.appendChild(btn);
      });
      buttonsByAxis.set(axis.key, btns);
      grp.appendChild(row);
      return grp;
    }

    function buildControls() {
      clearNode(controlsEl);
      if (secondaryEl) clearNode(secondaryEl);

      const primaryAxes = axes.filter((a) => !a.secondary);
      const secondaryAxes = axes.filter((a) => Boolean(a.secondary));

      primaryAxes.forEach((axis) => {
        controlsEl.appendChild(makeAxisGroup(axis));
      });

      if (secondaryAxes.length > 0 && secondaryEl) {
        const details = document.createElement("details");
        details.className = "expand expand-compact";
        const summary = document.createElement("summary");
        const titleSpan = document.createElement("span");
        titleSpan.className = "expand-title";
        titleSpan.textContent = payload.secondary_label || "Secondary parameters";
        summary.appendChild(titleSpan);
        details.appendChild(summary);

        const body = document.createElement("div");
        body.className = "expand-body";
        secondaryAxes.forEach((axis) => {
          body.appendChild(makeAxisGroup(axis));
        });
        details.appendChild(body);
        secondaryEl.appendChild(details);
      }
    }

    function signatureFor(overrideMap) {
      return axisKeys
        .map((k) => (overrideMap && overrideMap[k] !== undefined ? overrideMap[k] : state[k]))
        .join("|");
    }

    function computeRatioNote(slice) {
      const ratio = payload.ratio;
      if (!ratio) return "";
      if (ratio.mode === "axis_baseline") {
        if (state[ratio.axis] === ratio.baseline) return "";
        const baseSlice = payload.records[signatureFor({ [ratio.axis]: ratio.baseline })] || {};
        const curRec = slice[ratio.series];
        const baseRec = baseSlice[ratio.series];
        if (curRec && baseRec && curRec.duration > 0) {
          const mult = baseRec.duration / curRec.duration;
          return ` · ${ratio.label}: ${mult.toFixed(2)}×`;
        }
      } else if (ratio.mode === "series_pair") {
        const numRec = slice[ratio.numerator_series];
        const denRec = slice[ratio.denominator_series];
        if (numRec && denRec && denRec.duration > 0) {
          const mult = numRec.duration / denRec.duration;
          return ` · ${ratio.label}: ${mult.toFixed(1)}×`;
        }
      }
      return "";
    }

    function render() {
      axes.forEach((axis) => {
        const list = buttonsByAxis.get(axis.key) || [];
        list.forEach(({ val, btn }) => {
          btn.setAttribute("aria-pressed", String(state[axis.key] === val));
        });
      });

      const sig = signatureFor(null);
      const slice = (payload.records && payload.records[sig]) || {};

      const rows = (payload.series || [])
        .map((s) => ({
          label: s.label,
          tone: s.tone || "accent",
          rec: slice[s.id],
        }))
        .filter((r) => r.rec && typeof r.rec.duration === "number");

      const maxDur = rows.reduce((m, r) => Math.max(m, r.rec.duration), 0.0001);

      const ctxAxis = payload.context_axis;
      const ctxKey = ctxAxis ? state[ctxAxis] : null;
      const ctxItem = ctxKey && payload.context_items ? payload.context_items[ctxKey] : null;

      if (headlineEl) {
        if (ctxItem && ctxItem.title) {
          headlineEl.textContent = ctxItem.title;
        } else {
          headlineEl.textContent = payload.title || "Matrix slice";
        }
      }
      if (metaEl) {
        const activePairs = axisKeys.map((k) => `${k}=${state[k]}`).join(" · ");
        metaEl.textContent = `${activePairs}${computeRatioNote(slice)}`;
      }

      clearNode(barsEl);
      if (rows.length === 0) {
        const emptyEl = document.createElement("div");
        emptyEl.className = "bars-empty";
        emptyEl.textContent = "No measured runs recorded for this parameter combination.";
        barsEl.appendChild(emptyEl);
      }
      rows.forEach((item) => {
        const rowEl = document.createElement("div");
        rowEl.className = "bar-row";

        const labelEl = document.createElement("div");
        labelEl.className = "bar-label";
        labelEl.textContent = item.label;

        const trackEl = document.createElement("div");
        trackEl.className = "bar-track";
        const fillEl = document.createElement("div");
        fillEl.className = `bar-fill ${item.tone}`;
        const pct = Math.max(1.5, (item.rec.duration / maxDur) * 100);
        fillEl.style.width = `${pct.toFixed(1)}%`;
        trackEl.appendChild(fillEl);

        const valEl = document.createElement("div");
        valEl.className = "bar-val";
        valEl.textContent = `${formatDuration(item.rec.duration)} (${formatDuration(item.rec.min)}–${formatDuration(item.rec.max)})`;

        rowEl.appendChild(labelEl);
        rowEl.appendChild(trackEl);
        rowEl.appendChild(valEl);
        barsEl.appendChild(rowEl);
      });

      renderTrendChart();

      if (sqlEl) {
        const sql = ctxItem && ctxItem.sql ? ctxItem.sql : "";
        sqlEl.textContent = sql;
        sqlEl.style.display = sql ? "block" : "none";
      }
    }

    buildControls();
    render();
  }

  function initExplorers() {
    const dataEl = document.getElementById("study-data");
    if (!dataEl) return;

    let allPayloads;
    try {
      allPayloads = JSON.parse(dataEl.textContent || "{}");
    } catch (_err) {
      return;
    }

    const roots = Array.from(document.querySelectorAll(".explorer[data-explorer-id]"));
    roots.forEach((root) => {
      const eid = root.getAttribute("data-explorer-id");
      if (eid && allPayloads[eid]) {
        mountExplorer(root, allPayloads[eid]);
      }
    });
  }

  function initScatters() {
    const wraps = Array.from(document.querySelectorAll("[data-scatter]"));
    wraps.forEach((wrap) => {
      const points = Array.from(wrap.querySelectorAll(".scatter-pt"));
      const readout = wrap.querySelector("[data-scatter-readout]");
      const filterBtns = Array.from(wrap.querySelectorAll("[data-scatter-filter]"));
      if (!points.length || !readout) return;

      const selectPoint = (pt) => {
        points.forEach((p) => p.classList.remove("is-active"));
        pt.classList.add("is-active");
        const part = pt.getAttribute("data-partition") || "";
        const dur = pt.getAttribute("data-dur") || "";
        const range = pt.getAttribute("data-range") || "";
        const mib = pt.getAttribute("data-mib") || "";
        const rss = pt.getAttribute("data-rss") || "";
        const shred = pt.getAttribute("data-shred") || "";
        const rg = pt.getAttribute("data-rg") || "";
        readout.textContent = `${part} · ${dur} (range ${range}) · ${mib} · Peak RSS ${rss} · ${shred} · ${rg}`;
      };

      points.forEach((pt) => {
        pt.addEventListener("mouseenter", () => selectPoint(pt));
        pt.addEventListener("focus", () => selectPoint(pt));
        pt.addEventListener("click", () => selectPoint(pt));
      });

      const initial = wrap.querySelector(".scatter-pt.is-active") || points[0];
      if (initial) selectPoint(initial);

      filterBtns.forEach((btn) => {
        btn.addEventListener("click", () => {
          const spec = btn.getAttribute("data-scatter-filter") || "all";
          filterBtns.forEach((b) => b.setAttribute("aria-pressed", String(b === btn)));
          points.forEach((pt) => {
            if (spec === "all") {
              pt.classList.remove("is-dim");
              return;
            }
            const [kind, val] = spec.split(":");
            const match = kind === "shred"
              ? pt.getAttribute("data-shred") === val
              : pt.getAttribute("data-rg") === val;
            pt.classList.toggle("is-dim", !match);
          });
        });
      });
    });
  }

  function initScenarioExplorers() {
    const dataEl = document.getElementById("scenario-data");
    if (!dataEl) return;

    let allScenarios;
    try {
      allScenarios = JSON.parse(dataEl.textContent || "{}");
    } catch (_err) {
      return;
    }

    const roots = Array.from(document.querySelectorAll(".scenario-explorer[data-scenario-id]"));
    roots.forEach((root) => {
      const sid = root.getAttribute("data-scenario-id");
      const payload = sid ? allScenarios[sid] : null;
      if (!payload || !Array.isArray(payload.scenarios) || !payload.scenarios.length) return;

      const controlsEl = root.querySelector("[data-scenario-controls]");
      const verdictEl = root.querySelector("[data-scenario-verdict]");
      const latencyEl = root.querySelector("[data-scenario-latency]");
      const summaryEl = root.querySelector("[data-scenario-summary]");
      const signalEl = root.querySelector("[data-scenario-signal]");
      const cmdEl = root.querySelector("[data-scenario-cmd]");
      const cypherEl = root.querySelector("[data-scenario-cypher]");

      let activeId = payload.default || payload.scenarios[0].id;
      const btns = [];

      function render() {
        const cur = payload.scenarios.find((s) => s.id === activeId) || payload.scenarios[0];
        btns.forEach(({ id, btn }) => {
          btn.setAttribute("aria-pressed", String(id === cur.id));
        });
        if (verdictEl) {
          verdictEl.className = `scenario-verdict tone-${cur.tone || "neutral"}`;
          verdictEl.textContent = cur.verdict || "";
        }
        if (latencyEl) {
          latencyEl.textContent = cur.measured || "";
          latencyEl.style.display = cur.measured ? "inline-block" : "none";
        }
        if (summaryEl) summaryEl.textContent = cur.summary || "";
        const sigPrefix = payload.signal_prefix || "Graph signal";
        if (signalEl) signalEl.textContent = cur.signal ? `${sigPrefix}: ${cur.signal}` : "";
        if (cmdEl) cmdEl.textContent = cur.command || "";
        if (cypherEl) cypherEl.textContent = cur.cypher || "";
      }

      if (controlsEl) {
        clearNode(controlsEl);
        const grp = document.createElement("div");
        grp.className = "ctrl-group";
        const lbl = document.createElement("label");
        lbl.textContent = payload.title || "Scenario";
        grp.appendChild(lbl);
        const row = document.createElement("div");
        row.className = "pill-row";
        payload.scenarios.forEach((sc) => {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "pill";
          btn.textContent = sc.label;
          btn.setAttribute("aria-pressed", String(sc.id === activeId));
          btn.addEventListener("click", () => {
            activeId = sc.id;
            render();
          });
          btns.push({ id: sc.id, btn });
          row.appendChild(btn);
        });
        grp.appendChild(row);
        controlsEl.appendChild(grp);
      }

      render();
    });
  }

  function initCopyrightYear() {
    const cy = new Date().getFullYear();
    document.querySelectorAll("[data-copy-year]").forEach((el) => {
      if (cy > Number(el.textContent)) el.textContent = String(cy);
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    initCopyrightYear();
    initNavigation();
    initExplorers();
    initScatters();
    initScenarioExplorers();
  });
})();
