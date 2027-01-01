/* Fleet admin — Database audits tab. Read-only findings; no repair actions. */
(function () {
  "use strict";

  var LS = "forgeFleetAdminToken";

  /* ── helpers ─────────────────────────────────────────────────────────────── */

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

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

  function el(id) { return document.getElementById(id); }

  function setText(id, value) {
    var node = el(id);
    if (node) node.textContent = value;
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

  var STATUS_CLASS = {
    PASS: "pass",
    FINDING: "finding",
    UNKNOWN: "unknown",
    NOT_APPLICABLE: "na",
  };

  var LEVEL_CLASS = {
    P0: "p0", P1: "p1", P2: "p2", P3: "p3",
  };

  function statusChip(status) {
    var cls = STATUS_CLASS[status] || "unknown";
    return '<span class="fleet-db-status fleet-db-status--' + esc(cls) + '">' + esc(status || "—") + "</span>";
  }

  function levelBadge(level) {
    var cls = LEVEL_CLASS[level] || "p3";
    return '<span class="fleet-db-level fleet-db-level--' + esc(cls) + '">' + esc(level || "?") + "</span>";
  }

  /* ── renderMetrics ───────────────────────────────────────────────────────── */

  function renderMetrics(overview, run) {
    var summary = (run && run.summary) || {};

    // Coverage tile
    var coverage = summary.coverage_bp != null ? String(summary.coverage_bp) : "—";
    setText("fleet-db-audit-coverage", coverage);
    var coverageHint = run ? (run.state || "") : "";
    if (run && run.summary && run.summary.finished) {
      coverageHint += coverageHint ? " · " + fmtTs(run.summary.finished) : fmtTs(run.summary.finished);
    }
    setText("fleet-db-audit-coverage-hint", coverageHint);

    // P0 tile
    var p0 = overview.p0 || 0;
    setText("fleet-db-audit-p0", String(p0));
    var tileP0 = el("fleet-db-audit-tile-p0");
    if (tileP0) tileP0.querySelector(".hint").className = "hint " + (p0 > 0 ? "text-danger" : "text-body-secondary");

    // P1 tile
    var p1 = overview.p1 || 0;
    setText("fleet-db-audit-p1", String(p1));
    var tileP1 = el("fleet-db-audit-tile-p1");
    if (tileP1) tileP1.querySelector(".hint").className = "hint " + (p1 > 0 ? "text-warning" : "text-body-secondary");

    // Enrolled targets tile
    var enrolled = overview.targets || 0;
    setText("fleet-db-audit-targets-count", String(enrolled));
    var targetsHint = enrolled === 1 ? "1 database" : enrolled + " databases";
    setText("fleet-db-audit-targets-hint", enrolled > 0 ? targetsHint : "");

    // Run state badge in toolbar
    renderRunBadge(run);
  }

  /* ── renderRunBadge ──────────────────────────────────────────────────────── */

  function renderRunBadge(run) {
    var badge = el("fleet-db-audit-run-badge");
    if (!badge) return;
    if (!run || !run.state) {
      badge.classList.add("d-none");
      return;
    }
    var toneMap = { sealed: "success", partial: "warning", running: "primary", cancelled: "secondary", error: "danger" };
    var tone = toneMap[run.state] || "secondary";
    badge.className = "badge text-bg-" + tone;
    badge.textContent = run.state;
    badge.classList.remove("d-none");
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
    var hasF = r.some(function (x) { return x.subject === targetId && x.status === "FINDING"; });
    if (hasF) return "finding";
    var hasP = r.some(function (x) { return x.subject === targetId && x.status === "PASS"; });
    if (hasP) return "ok";
    return "unknown";
  }

  function renderMap(targets, results) {
    var map = el("fleet-db-audit-map");
    if (!map) return;
    var list = targets || [];
    if (!list.length) {
      map.innerHTML = '<p class="small text-body-secondary mb-0">No targets enrolled. Use <code>POST /v1/admin/db-audits/targets</code>.</p>';
      return;
    }
    map.innerHTML = list.map(function (t) {
      var state = resolveTargetState(t.id, results);
      var profiles = (t.profiles || []).map(function (p) {
        return '<span class="fleet-db-status fleet-db-status--pass">' + esc(p) + "</span>";
      }).join(" ");
      var observerIcon = t.observer_secret_configured
        ? '<span class="text-success">✓ observer</span>'
        : '<span class="text-warning">⚠ no observer</span>';
      var maintenance = t.maintenance
        ? ' <span class="badge text-bg-secondary">maintenance</span>'
        : "";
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
          "</span>" +
        "</button>"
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
      var val = row.value != null ? esc(String(row.value)) : "—";
      var proposal = row.proposal || "—";
      return (
        "<tr>" +
          "<td>" + levelBadge(row.level) + "</td>" +
          "<td>" + statusChip(row.status) + "</td>" +
          '<td class="fleet-mono small">' + esc(row.rule || "") + "</td>" +
          '<td class="fleet-mono small">' + esc(row.subject || "") + "</td>" +
          "<td>" + val + "</td>" +
          '<td class="small text-body-secondary">' + esc(proposal) + "</td>" +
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
    if (msg) {
      err.textContent = msg;
      err.classList.remove("d-none");
    } else {
      err.classList.add("d-none");
    }
  }

  /* ── refresh ─────────────────────────────────────────────────────────────── */

  function refresh() {
    showError(null);
    setSpinner(true);

    var overview, targets, run, results;

    api("/v1/admin/db-audits")
      .then(function (doc) {
        overview = doc || {};
        return api("/v1/admin/db-audits/targets");
      })
      .then(function (doc) {
        targets = (doc && doc.targets) || [];
        // Fetch results for the latest run if one exists
        var latest = overview.latest_run;
        if (latest && latest.id) {
          run = latest;
          return api("/v1/admin/db-audits/runs/" + encodeURIComponent(latest.id) + "/results");
        }
        return { results: [] };
      })
      .then(function (doc) {
        results = (doc && doc.results) || [];
        renderMetrics(overview, run || null);
        renderMap(targets, results);
        renderIssues(results);
        renderAllFindings(results);
        renderRunMeta(run || null);
      })
      .catch(function (ex) {
        showError(ex.message || String(ex));
      })
      .finally(function () {
        setSpinner(false);
      });
  }

  /* ── startRun ────────────────────────────────────────────────────────────── */

  function startRun() {
    showError(null);
    setSpinner(true);
    api("/v1/admin/db-audits/runs", { method: "POST", body: { scope: "cluster" } })
      .then(function () {
        refresh();
      })
      .catch(function (ex) {
        showError(ex.message || String(ex));
        setSpinner(false);
      });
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
      .catch(function (ex) {
        showError(ex.message || String(ex));
      });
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
