/* Fleet admin — Database audits tab. Progressive loading, bundled API, no repair actions. */
(function () {
  "use strict";

  var LS = "forgeFleetAdminToken";

  /* ── helpers ─────────────────────────────────────────────────────────────── */

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  function el(id) { return document.getElementById(id); }
  function setText(id, v) { var n = el(id); if (n) n.textContent = v; }

  function authHeaders() {
    var t = (localStorage.getItem(LS) || "").trim();
    var h = { Accept: "application/json" };
    if (t) h.Authorization = "Bearer " + t;
    return h;
  }

  function api(path, opts) {
    opts = opts || {};
    var headers = authHeaders();
    if (opts.body) headers["Content-Type"] = "application/json";
    return fetch(path, {
      method: opts.method || "GET",
      headers: headers,
      body: opts.body ? JSON.stringify(opts.body) : undefined,
      cache: "no-store",
    }).then(function (r) {
      return r.json().then(function (j) {
        if (!r.ok) throw new Error((j && j.error) || r.statusText);
        return j;
      });
    });
  }

  function fmtTs(epoch) {
    if (!epoch) return "";
    try {
      return new Date(epoch * 1000).toLocaleString(undefined, {
        month: "short", day: "numeric", hour: "2-digit", minute: "2-digit",
      });
    } catch (_) { return ""; }
  }

  /* ── status / level helpers ──────────────────────────────────────────────── */

  var STATUS_CLS = { PASS: "pass", FINDING: "finding", UNKNOWN: "unknown", NOT_APPLICABLE: "na" };
  var LEVEL_CLS  = { P0: "p0", P1: "p1", P2: "p2", P3: "p3" };

  function statusChip(s) {
    var c = STATUS_CLS[s] || "unknown";
    return '<span class="fleet-db-status fleet-db-status--' + c + '">' + esc(s || "—") + "</span>";
  }

  function levelBadge(l) {
    var c = LEVEL_CLS[l] || "p3";
    return '<span class="fleet-db-level fleet-db-level--' + c + '">' + esc(l || "?") + "</span>";
  }

  /* ── skeleton helpers ────────────────────────────────────────────────────── */

  // Bootstrap .placeholder gives a shimmer "ghost" element
  function skelLine(w) {
    return '<span class="placeholder placeholder-wave rounded col-' + (w || 8) + '" aria-hidden="true"></span>';
  }

  function skelSpinner(label) {
    return (
      '<span class="d-inline-flex align-items-center gap-2 small text-body-secondary">' +
        '<span class="spinner-border spinner-border-sm" role="status" aria-hidden="true"></span>' +
        esc(label || "Loading…") +
      "</span>"
    );
  }

  /* ── showSkeleton — called immediately on tab open ───────────────────────── */

  function showSkeleton() {
    // Metric tiles: show shimmer value + dimmed label hint
    ["coverage", "p0", "p1"].forEach(function (key) {
      setText("fleet-db-audit-" + key, "");
      var tileEl = el("fleet-db-audit-tile-" + (key === "coverage" ? "coverage" : key));
      if (tileEl) {
        var v = tileEl.querySelector(".value");
        var h = tileEl.querySelector(".hint");
        if (v) v.innerHTML = '<span class="placeholder placeholder-wave rounded col-6" style="height:1.6rem;display:block" aria-hidden="true"></span>';
        if (h) h.innerHTML = skelLine(5);
      }
    });
    setText("fleet-db-audit-targets-count", "");
    var tileT = el("fleet-db-audit-tile-targets");
    if (tileT) {
      var vt = tileT.querySelector(".value");
      if (vt) vt.innerHTML = '<span class="placeholder placeholder-wave rounded col-6" style="height:1.6rem;display:block" aria-hidden="true"></span>';
    }

    // Enrolled targets map
    var map = el("fleet-db-audit-map");
    if (map) map.innerHTML = skelSpinner("Loading targets…");

    // Needs attention
    var issues = el("fleet-db-audit-issues");
    if (issues) issues.innerHTML = skelSpinner("Loading findings…");
    setText("fleet-db-audit-issues-count", "");

    // Findings table
    var body = el("fleet-db-audit-findings");
    if (body) {
      body.innerHTML =
        '<tr><td colspan="6">' + skelSpinner("Loading…") + "</td></tr>";
    }

    // Run meta
    setText("fleet-db-audit-run-meta", "");
    var badge = el("fleet-db-audit-run-badge");
    if (badge) badge.classList.add("d-none");
  }

  /* ── renderMetrics ───────────────────────────────────────────────────────── */

  function renderMetrics(overview, run) {
    var summary = (run && run.summary) || {};

    // Coverage tile
    var coverage = summary.coverage_bp != null ? String(summary.coverage_bp) : "—";
    var tileC = el("fleet-db-audit-tile-coverage");
    if (tileC) {
      var vc = tileC.querySelector(".value");
      var hc = tileC.querySelector(".hint");
      if (vc) vc.textContent = coverage;
      if (hc) {
        var hint = run ? (run.state || "") : "";
        if (run && summary.finished) hint = (hint ? hint + " · " : "") + fmtTs(summary.finished);
        hc.textContent = hint;
        hc.className = "hint text-body-secondary";
      }
    }

    // P0 tile
    var p0 = overview.p0 || 0;
    var tileP0 = el("fleet-db-audit-tile-p0");
    if (tileP0) {
      var vp0 = tileP0.querySelector(".value"); if (vp0) vp0.textContent = String(p0);
      var hp0 = tileP0.querySelector(".hint");
      if (hp0) hp0.className = "hint " + (p0 > 0 ? "text-danger" : "text-body-secondary");
    }

    // P1 tile
    var p1 = overview.p1 || 0;
    var tileP1 = el("fleet-db-audit-tile-p1");
    if (tileP1) {
      var vp1 = tileP1.querySelector(".value"); if (vp1) vp1.textContent = String(p1);
      var hp1 = tileP1.querySelector(".hint");
      if (hp1) hp1.className = "hint " + (p1 > 0 ? "text-warning" : "text-body-secondary");
    }

    // Enrolled targets tile
    var enrolled = overview.targets || 0;
    var tileE = el("fleet-db-audit-tile-targets");
    if (tileE) {
      var ve = tileE.querySelector(".value"); if (ve) ve.textContent = String(enrolled);
      var he = tileE.querySelector(".hint");
      if (he) he.textContent = enrolled === 1 ? "1 database" : enrolled > 0 ? enrolled + " databases" : "";
    }

    // Run badge
    var badge = el("fleet-db-audit-run-badge");
    if (badge) {
      if (run && run.state) {
        var toneMap = { sealed: "success", partial: "warning", running: "primary", cancelled: "secondary", error: "danger" };
        badge.className = "badge text-bg-" + (toneMap[run.state] || "secondary");
        badge.textContent = run.state;
        badge.classList.remove("d-none");
      } else {
        badge.classList.add("d-none");
      }
    }
  }

  /* ── renderRunMeta ───────────────────────────────────────────────────────── */

  function renderRunMeta(run) {
    var meta = el("fleet-db-audit-run-meta");
    if (!meta) return;
    if (!run) { meta.textContent = ""; return; }
    var parts = ["Run " + (run.id || "").slice(0, 8)];
    if (run.state) parts.push(run.state);
    if (run.summary && run.summary.finished) parts.push(fmtTs(run.summary.finished));
    var missing = (run.summary && run.summary.missing_ids) || [];
    if (missing.length) parts.push(missing.length + " peer(s) missing");
    meta.textContent = parts.join(" · ");
  }

  /* ── renderMap ───────────────────────────────────────────────────────────── */

  function resolveTargetState(targetId, results) {
    var r = results || [];
    if (r.some(function (x) { return x.subject === targetId && x.status === "FINDING"; })) return "finding";
    if (r.some(function (x) { return x.subject === targetId && x.status === "PASS"; })) return "ok";
    return "unknown";
  }

  function renderMap(targets, results) {
    var map = el("fleet-db-audit-map");
    if (!map) return;
    if (!targets || !targets.length) {
      map.innerHTML = '<p class="small text-body-secondary mb-0">No targets enrolled. Use <code>POST /v1/admin/db-audits/targets</code>.</p>';
      return;
    }
    map.innerHTML = targets.map(function (t) {
      var state = resolveTargetState(t.id, results);
      var profiles = (t.profiles || []).map(function (p) {
        return '<span class="fleet-db-status fleet-db-status--pass">' + esc(p) + "</span>";
      }).join(" ");
      var observerIcon = t.observer_secret_configured
        ? '<span class="text-success">✓ observer</span>'
        : '<span class="text-warning">⚠ no observer</span>';
      var maintenance = t.maintenance ? ' <span class="badge text-bg-secondary">maintenance</span>' : "";
      return (
        '<article class="fleet-db-target fleet-db-target--' + esc(state) + '">' +
          '<div class="fleet-db-target__name fleet-mono">' + esc(t.id) + "</div>" +
          '<div class="fleet-db-target__detail">' + esc(t.container || t.instance || "—") + " &middot; " + esc(t.adapter || "—") + "</div>" +
          (profiles ? '<div class="fleet-db-target__tags">' + profiles + "</div>" : "") +
          '<div class="fleet-db-target__foot">' + observerIcon + maintenance + "</div>" +
        "</article>"
      );
    }).join("");
  }

  /* ── renderIssues ────────────────────────────────────────────────────────── */

  function renderIssues(results) {
    var issues = el("fleet-db-audit-issues");
    var countBadge = el("fleet-db-audit-issues-count");
    if (!issues) return;
    var r = (results || []).filter(function (x) {
      return x.status === "FINDING" && (x.level === "P0" || x.level === "P1");
    });
    if (countBadge) {
      countBadge.textContent = String(r.length);
      countBadge.className = "badge " + (r.length > 0 ? "text-bg-warning" : "text-bg-secondary");
    }
    if (!r.length) {
      issues.innerHTML = '<p class="small text-body-secondary mb-0">No open P0 / P1 findings.</p>';
      return;
    }
    issues.innerHTML = r.map(function (row) {
      var desc = row.proposal || row.predicate || "";
      return (
        '<button type="button" class="fleet-console-issue">' +
          levelBadge(row.level) +
          '<span><strong>' + esc(row.rule) + ": " + esc(row.subject || "cluster") + "</strong>" +
            (desc ? '<div class="small text-body-secondary">' + esc(desc) + "</div>" : "") +
          "</span></button>"
      );
    }).join("");
  }

  /* ── renderAllFindings ───────────────────────────────────────────────────── */

  function renderAllFindings(results) {
    var body = el("fleet-db-audit-findings");
    if (!body) return;
    var r = results || [];
    if (!r.length) {
      body.innerHTML = '<tr><td colspan="6" class="text-body-secondary small">No findings in this run.</td></tr>';
      return;
    }
    body.innerHTML = r.map(function (row) {
      return (
        "<tr>" +
          "<td>" + levelBadge(row.level) + "</td>" +
          "<td>" + statusChip(row.status) + "</td>" +
          '<td class="fleet-mono small">' + esc(row.rule || "") + "</td>" +
          '<td class="fleet-mono small">' + esc(row.subject || "") + "</td>" +
          "<td>" + (row.value != null ? esc(String(row.value)) : "—") + "</td>" +
          '<td class="small text-body-secondary">' + esc(row.proposal || "—") + "</td>" +
        "</tr>"
      );
    }).join("");
  }

  /* ── setSpinner ──────────────────────────────────────────────────────────── */

  function setSpinner(on) {
    var spinner = el("fleet-db-audit-spinner");
    var btn = el("fleet-db-audit-start");
    if (spinner) spinner.classList.toggle("d-none", !on);
    if (btn) btn.disabled = on;
  }

  /* ── showError ───────────────────────────────────────────────────────────── */

  function showError(msg) {
    var err = el("fleet-db-audit-error");
    if (!err) return;
    if (msg) { err.textContent = msg; err.classList.remove("d-none"); }
    else { err.classList.add("d-none"); }
  }

  /* ── refresh — progressive, parallel, bundled ────────────────────────────── */

  function refresh() {
    showError(null);
    showSkeleton();
    setSpinner(true);

    // ── Stage 1: bundled overview + targets in one call ──────────────────────
    // ?include=targets returns both the metrics summary AND the enrolled target
    // list in a single round-trip, eliminating the separate /targets fetch.
    api("/v1/admin/db-audits?include=targets")
      .then(function (overview) {
        // Render metric tiles immediately — no need to wait for run detail
        var latestRun = overview.latest_run || null;
        renderMetrics(overview, latestRun);

        // Render target map with what we have so far (no result state yet —
        // targets render in their default "unknown" state until run detail loads)
        var targets = overview.targets_list || [];
        renderMap(targets, []);

        // If no run exists yet, clear remaining skeletons and stop
        if (!latestRun || !latestRun.id) {
          renderIssues([]);
          renderAllFindings([]);
          renderRunMeta(null);
          setSpinner(false);
          return;
        }

        // ── Stage 2: run detail (results only available here) ─────────────────
        // Show "loading findings…" skeleton in the issues + table sections while
        // this second fetch is in flight.
        var runId = latestRun.id;
        api("/v1/admin/db-audits/runs/" + encodeURIComponent(runId))
          .then(function (detail) {
            var results = detail.results || [];
            var run = detail.run || latestRun;

            // Re-render metric tiles with full run detail (coverage, state badge)
            renderMetrics(overview, run);
            // Re-render map now that we have result states per target
            renderMap(targets, results);
            // Render attention section and full table
            renderIssues(results);
            renderAllFindings(results);
            renderRunMeta(run);
          })
          .catch(function (ex) {
            // Run detail failed — show partial data (metrics + map already rendered)
            renderIssues([]);
            renderAllFindings([]);
            showError("Could not load run detail: " + (ex.message || String(ex)));
          })
          .finally(function () { setSpinner(false); });
      })
      .catch(function (ex) {
        showError(ex.message || String(ex));
        // Clear skeletons on total failure
        renderMap([], []);
        renderIssues([]);
        renderAllFindings([]);
        setSpinner(false);
      });
  }

  /* ── startRun ────────────────────────────────────────────────────────────── */

  function startRun() {
    showError(null);
    setSpinner(true);
    api("/v1/admin/db-audits/runs", { method: "POST", body: { scope: "cluster" } })
      .then(function () { refresh(); })
      .catch(function (ex) { showError(ex.message || String(ex)); setSpinner(false); });
  }

  /* ── exportLatest ────────────────────────────────────────────────────────── */

  function exportLatest() {
    showError(null);
    api("/v1/admin/db-audits/runs")
      .then(function (doc) {
        var run = (doc.runs || [])[0];
        if (!run) throw new Error("no_runs");
        return api("/v1/admin/db-audits/runs/" + encodeURIComponent(run.id) + "/export?format=markdown");
      })
      .then(function (doc) {
        var blob = new Blob([doc.markdown || ""], { type: "text/markdown" });
        var a = document.createElement("a");
        a.href = URL.createObjectURL(blob);
        a.download = "fleet-db-audit.md";
        a.click();
      })
      .catch(function (ex) { showError(ex.message || String(ex)); });
  }

  /* ── bind ────────────────────────────────────────────────────────────────── */

  function bind() {
    var start = el("fleet-db-audit-start");
    var exp = el("fleet-db-audit-export");
    var tab = el("fleet-tab-db-audits-btn");
    if (start) start.addEventListener("click", startRun);
    if (exp) exp.addEventListener("click", exportLatest);
    if (tab) tab.addEventListener("shown.bs.tab", refresh);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bind);
  } else {
    bind();
  }

  window.FleetDbAudits = { refresh: refresh };
})();
