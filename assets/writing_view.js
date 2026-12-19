/* Single-source-of-truth view controller for writing.html:
 * toggles Chronological vs. By Topic (TAGS.yaml discipline facet) and handles
 * ?project=<work_id> deep links without duplicating article DOM IDs.
 */
(function () {
  "use strict";

  var metaEl = document.getElementById("writing-meta");
  var listEl = document.getElementById("writing-list");
  if (!metaEl || !listEl) return;

  var meta;
  try {
    meta = JSON.parse(metaEl.textContent || "{}");
  } catch (_err) {
    return;
  }

  var bannerEl = document.getElementById("writing-filter-banner");
  var bannerTextEl = document.getElementById("writing-filter-text");
  var resetBtn = document.getElementById("writing-filter-reset");
  var toggleBtns = Array.prototype.slice.call(
    document.querySelectorAll("[data-writing-view]")
  );
  var subnavWrap = document.querySelector("nav.subnav .wrap");

  // Capture each article node once in chronological order (DOM single source of truth).
  var articles = Array.prototype.slice.call(listEl.querySelectorAll(".proj")).map(function (node) {
    var rawWorks = (node.getAttribute("data-works") || "").trim();
    return {
      node: node,
      year: node.getAttribute("data-year") || "",
      topic: node.getAttribute("data-topic") || "",
      works: rawWorks ? rawWorks.split(",") : [],
    };
  });

  var params = new URLSearchParams(window.location.search);
  var initialProject = params.get("project");
  if (initialProject && (!meta.works || !Object.prototype.hasOwnProperty.call(meta.works, initialProject))) {
    initialProject = null;
  }
  var initialView = params.get("view") === "topic" ? "topic" : "chrono";

  var state = {
    mode: initialView,
    project: initialProject,
  };

  function syncUrl() {
    var next = new URLSearchParams(window.location.search);
    if (state.mode === "topic") {
      next.set("view", "topic");
    } else {
      next.delete("view");
    }
    if (state.project) {
      next.set("project", state.project);
    } else {
      next.delete("project");
    }
    var qs = next.toString();
    var target = window.location.pathname + (qs ? "?" + qs : "") + window.location.hash;
    window.history.replaceState(null, "", target);
  }

  function makeTopLink() {
    var p = document.createElement("p");
    p.className = "totop";
    var a = document.createElement("a");
    a.href = "#top";
    a.textContent = "\u2191 Top";
    p.appendChild(a);
    return p;
  }

  function renderSubnav(groups) {
    if (!subnavWrap) return;
    while (subnavWrap.firstChild) {
      subnavWrap.removeChild(subnavWrap.firstChild);
    }
    groups.forEach(function (g) {
      var a = document.createElement("a");
      a.href = "#" + g.anchor;
      a.textContent = g.navLabel;
      subnavWrap.appendChild(a);
    });
  }

  function render() {
    var visible = state.project
      ? articles.filter(function (a) { return a.works.indexOf(state.project) !== -1; })
      : articles;

    toggleBtns.forEach(function (btn) {
      var active = btn.getAttribute("data-writing-view") === state.mode;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", active ? "true" : "false");
    });

    if (bannerEl && bannerTextEl) {
      if (state.project) {
        var label = (meta.works && meta.works[state.project]) || state.project;
        var noun = visible.length === 1 ? "article" : "articles";
        bannerTextEl.textContent =
          "Showing " + visible.length + " " + noun + " for " + label + " (out of " + meta.total + ").";
        bannerEl.hidden = false;
      } else {
        bannerEl.hidden = true;
      }
    }

    var groups = [];
    if (state.mode === "topic") {
      (meta.topics || []).forEach(function (t) {
        var items = visible.filter(function (a) { return a.topic === t.id; });
        if (items.length > 0) {
          groups.push({
            anchor: "topic-" + t.id,
            heading: t.label,
            navLabel: t.label,
            note: t.note || "",
            items: items,
          });
        }
      });
    } else {
      (meta.years || []).forEach(function (y) {
        var items = visible.filter(function (a) { return a.year === y; });
        if (items.length > 0) {
          groups.push({
            anchor: "y" + y,
            heading: y,
            navLabel: y,
            note: "",
            items: items,
          });
        }
      });
    }

    while (listEl.firstChild) {
      listEl.removeChild(listEl.firstChild);
    }

    groups.forEach(function (g) {
      var wrap = document.createElement("div");
      wrap.className = "writing-group";
      var h2 = document.createElement("h2");
      h2.id = g.anchor;
      h2.textContent = g.heading;
      wrap.appendChild(h2);
      if (g.note) {
        var p = document.createElement("p");
        p.className = "sub small cat-note";
        p.textContent = g.note;
        wrap.appendChild(p);
      }
      g.items.forEach(function (item) {
        wrap.appendChild(item.node);
      });
      wrap.appendChild(makeTopLink());
      listEl.appendChild(wrap);
    });

    renderSubnav(groups);
  }

  toggleBtns.forEach(function (btn) {
    btn.addEventListener("click", function () {
      var nextMode = btn.getAttribute("data-writing-view");
      if (nextMode === "chrono" || nextMode === "topic") {
        state.mode = nextMode;
        syncUrl();
        render();
      }
    });
  });

  if (resetBtn) {
    resetBtn.addEventListener("click", function () {
      state.project = null;
      syncUrl();
      render();
    });
  }

  // Only mutate DOM on initial load if a non-default view or project filter is requested.
  if (state.mode !== "chrono" || state.project !== null) {
    render();
  }
})();
