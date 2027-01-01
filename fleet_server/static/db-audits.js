/**
 * db-audits.js — Fleet admin DB Audits panel
 *
 * Phases implemented:
 *  1. Nav badge (P0/P1 count), Refresh button, first-run empty CTA
 *  2. Run-history mode with cancel button
 *  3. Finding detail offcanvas drawer + disposition UI
 *  4. Filter buttons (status / level), client-side pagination, export dropdown
 *  5. Peer coverage map
 *  6. Catalog browser mode, Targets mode, enrollment modal
 *
 * API surface used:
 *  GET  /v1/admin/db-audits?include=targets[,runs,catalog]  → overview + bundles
 *  GET  /v1/admin/db-audits/runs/{id}                       → run detail (results)
 *  POST /v1/admin/db-audits/runs                            → start run
 *  POST /v1/admin/db-audits/runs/{id}/cancel                → cancel run
 *  GET  /v1/admin/db-audits/runs/{id}/export                → raw export blob
 *  POST /v1/admin/db-audits/findings/{id}/disposition       → record disposition
 *  POST /v1/admin/db-audits/targets                         → enroll target
 *  GET  /v1/admin/db-audits/schemas[/diff]                  → schema versions and changes
 *  POST /v1/admin/db-audits/schemas/approve                 → approve a baseline version
 *  GET  /v1/admin/db-audits/ai                              → models, usage, reviews
 *  POST /v1/admin/db-audits/ai/settings | ai/reviews        → preference or key, start a review
 */

(function () {
  "use strict";

  /* ─── State ────────────────────────────────────────────────── */
  var _s = {
    mode:           "latest",   // latest | history | catalog | targets
    overview:       null,
    targets:        [],
    run:            null,       // latest run detail object
    results:        [],         // all results from current run (post-filter source)
    runs:           null,       // history list; null = not yet loaded
    catalog:        null,       // catalog array; null = not yet loaded
    schemas:        null,       // schema version registries
    ai:             null,       // AI review state
    aiTimer:        null,
    filterStatus:   "all",
    filterLevel:    "all",
    page:           1,
    pageSize:       25,
    catalogFilter:  "all",
    loaded:         false,
    runningId:      null,       // id of an in-progress run
  };

  /* ─── Helpers ───────────────────────────────────────────────── */
  function $(id) { return document.getElementById(id); }
  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }
  function fmtTs(ts) {
    if (!ts) return "—";
    try { return new Date(Math.round(ts) * 1000).toLocaleString(); } catch (_) { return "—"; }
  }
  function fmtDur(startTs, endTs) {
    if (!startTs || !endTs) return "—";
    var s = Math.round(endTs - startTs);
    if (s < 60) return s + "s";
    return Math.floor(s / 60) + "m " + (s % 60) + "s";
  }

  function levelBadge(lvl) {
    var cls = { P0: "p0", P1: "p1", P2: "p2", P3: "p3" }[lvl] || "p3";
    return '<span class="fleet-db-level fleet-db-level--' + cls + '">' + esc(lvl || "—") + "</span>";
  }
  function statusChip(st) {
    var cls = {
      FINDING: "finding", PASS: "pass", UNKNOWN: "unknown", NOT_APPLICABLE: "na"
    }[st] || "unknown";
    return '<span class="fleet-db-status fleet-db-status--' + cls + '">' + esc(st || "—") + "</span>";
  }
  function targetModifier(status) {
    if (status === "ok") return "fleet-db-target--ok";
    if (status === "finding") return "fleet-db-target--finding";
    return "fleet-db-target--unknown";
  }
  function stateChip(state) {
    var map = {
      done: "success", error: "danger", cancelled: "warning",
      running: "info", pending: "secondary"
    };
    var cls = map[state] || "secondary";
    return '<span class="badge text-bg-' + cls + '">' + esc(state || "—") + "</span>";
  }

  var _LS_TOKEN = "forgeFleetAdminToken";
  function apiFetch(path, opts) {
    opts = opts || {};
    var token = (localStorage.getItem(_LS_TOKEN) || "").trim();
    var headers = Object.assign({ Accept: "application/json" }, opts.headers || {});
    if (token) headers["Authorization"] = "Bearer " + token;
    if (opts.body) headers["Content-Type"] = "application/json";
    return fetch(path, Object.assign({}, opts, { headers: headers }))
      .then(function (r) {
        return r.json().then(function (d) {
          if (!r.ok) throw new Error(d.detail || d.error || r.status);
          return d;
        });
      });
  }

  /* ─── DOM refs (lazy) ───────────────────────────────────────── */
  function el(id) { return $(id); }

  /* ─── Loading states ────────────────────────────────────────── */
  function setSpinner(on) {
    var sp = el("fleet-db-audit-spinner");
    if (sp) sp.classList.toggle("d-none", !on);
  }
  function showError(msg) {
    var e = el("fleet-db-audit-error");
    if (!e) return;
    if (msg) { e.textContent = msg; e.classList.remove("d-none"); }
    else       { e.textContent = ""; e.classList.add("d-none"); }
  }

  function showSkeleton() {
    /* metric tiles — show placeholder wave */
    ["coverage", "p0", "p1", "targets-count"].forEach(function (n) {
      var v = el("fleet-db-audit-" + n);
      if (v && !v.dataset.live) {
        v.innerHTML = '<span class="placeholder-wave"><span class="placeholder col-5"></span></span>';
      }
    });
  }

  /* ─── Nav badge ─────────────────────────────────────────────── */
  function updateNavBadge(p0, p1) {
    var b = el("fleet-db-audit-nav-badge");
    if (!b) return;
    var total = (p0 || 0) + (p1 || 0);
    if (total > 0) {
      b.textContent = total;
      b.classList.remove("d-none");
      b.title = (p0 || 0) + " P0, " + (p1 || 0) + " P1 open findings";
    } else {
      b.classList.add("d-none");
    }
  }

  /* ─── Cancel button visibility ──────────────────────────────── */
  function syncCancelBtn(runState) {
    var btn = el("fleet-db-audit-cancel");
    if (!btn) return;
    btn.classList.toggle("d-none", runState !== "running" && runState !== "pending");
  }

  /* ─── Metric tiles ──────────────────────────────────────────── */
  function renderMetrics(overview, run) {
    var covEl    = el("fleet-db-audit-coverage");
    var covHint  = el("fleet-db-audit-coverage-hint");
    var p0El     = el("fleet-db-audit-p0");
    var p1El     = el("fleet-db-audit-p1");
    var tgtEl    = el("fleet-db-audit-targets-count");
    var tgtHint  = el("fleet-db-audit-targets-hint");

    if (!covEl) return;

    /* mark tiles as having real data */
    [covEl, p0El, tgtEl].forEach(function (e) { if (e) e.dataset.live = "1"; });

    /* run is a _run_public object: {id, state, summary:{coverage_bp,...}, created, ...} */
    var summary = (run && run.summary) ? run.summary : {};
    var bp   = (summary.coverage_bp != null) ? summary.coverage_bp : null;
    var p0c  = overview ? (overview.p0 || 0)      : 0;
    var p1c  = overview ? (overview.p1 || 0)      : 0;
    var tgtc = overview ? (overview.targets || 0) : 0;

    covEl.textContent = bp != null ? bp + " bp" : "—";
    covEl.className   = "value" + (bp != null && bp < 5000 ? " text-warning" : "");
    if (covHint) covHint.textContent = bp != null ? (bp >= 9500 ? "Full coverage" : "Partial — some peers missing") : "";

    p0El.textContent  = p0c;
    p0El.className    = "value" + (p0c > 0 ? " text-danger" : "");

    tgtEl.textContent = tgtc;
    if (tgtHint) tgtHint.textContent = tgtc === 1 ? "1 enrolled" : tgtc + " enrolled";

    var p1El2 = el("fleet-db-audit-p1");
    if (p1El2) {
      p1El2.textContent = p1c;
      p1El2.className   = "value" + (p1c > 0 ? " text-warning" : "");
      p1El2.dataset.live = "1";
    }

    updateNavBadge(p0c, p1c);

    /* run badge — run is _run_public: {id, state, ...} */
    var rb = el("fleet-db-audit-run-badge");
    if (rb && run && run.state) {
      rb.textContent = run.state;
      rb.className   = "badge text-bg-" + ({
        done: "success", error: "danger", cancelled: "warning",
        running: "info", pending: "secondary"
      }[run.state] || "secondary");
      rb.classList.remove("d-none");
      syncCancelBtn(run.state);
    }
    /* _s.runningId updated from refresh(), not here (avoids double-assignment) */
  }

  /* ─── Target map ────────────────────────────────────────────── */
  /* ─── Schema Explorer helpers ───────────────────────────────── */

  function worstFindingLevel(findings) {
    var order = { P0: 0, P1: 1, P2: 2, P3: 3 };
    return findings.reduce(function (w, r) {
      return (order[r.level] != null && order[r.level] < order[w]) ? r.level : w;
    }, "P3");
  }

  function computeRAG(results) {
    var findings = (results || []).filter(function (r) { return r.status === "FINDING"; });
    if (!findings.length) {
      var unknowns = (results || []).filter(function (r) { return r.status === "UNKNOWN"; });
      if (!results.length || unknowns.length === results.length) return "unknown";
      return "ok";
    }
    var worst = worstFindingLevel(findings);
    return (worst === "P0" || worst === "P1") ? "critical" : "finding";
  }

  /* Format bytes as human-readable GB/MB/KB */
  function fmtBytes(n) {
    n = Number(n) || 0;
    if (n >= 1073741824) return (n / 1073741824).toFixed(2) + " GB";
    if (n >= 1048576)    return (n / 1048576).toFixed(1) + " MB";
    if (n >= 1024)       return (n / 1024).toFixed(0) + " KB";
    return n + " B";
  }

  /* Build the subject→results map and attach receipt (with schema) per DB subject */
  function buildSubjectMap(results, receipts) {
    var bySubject = {};
    (results || []).forEach(function (r) {
      var s = r.subject;
      if (!bySubject[s]) bySubject[s] = { results: [], receipt: null };
      bySubject[s].results.push(r);
    });
    (receipts || []).forEach(function (rec) {
      var tid = rec.target_id;
      if (tid) {
        if (!bySubject[tid]) bySubject[tid] = { results: [], receipt: null };
        bySubject[tid].receipt = rec;
      }
    });
    return bySubject;
  }

  function tableRag(t) {
    var f = t.findings || [];
    if (!f.length) return "ok";
    var hasCrit = f.some(function (x) { return x.level === "P0" || x.level === "P1"; });
    return hasCrit ? "critical" : "finding";
  }

  function fmtRowCount(n) {
    /* PostgreSQL reports -1 until the table has been analysed */
    return n == null || n < 0 ? "unknown" : Number(n).toLocaleString();
  }

  /* Render kit-style searchable table list with byte bars & finding counters */
  function renderTableExplorer(schema, filterQuery, filterMode) {
    var tables = (schema && schema.tables) || [];
    var fks    = (schema && schema.fks)    || [];
    if (!tables.length) {
      return '<p class="small text-body-secondary mb-0">No tables collected yet.</p>';
    }
    var fkCountByTable = {};
    fks.forEach(function (e) {
      fkCountByTable[e.from] = (fkCountByTable[e.from] || 0) + 1;
      fkCountByTable[e.to]   = (fkCountByTable[e.to]   || 0) + 1;
    });

    var q = (filterQuery || "").trim().toLowerCase();
    var filtered = tables.filter(function (t) {
      var k = t.schema + "." + t.table;
      if (filterMode === "findings" && !(t.findings && t.findings.length)) return false;
      if (filterMode === "parts"    && !t.partitions) return false;
      if (filterMode === "fks"      && !fkCountByTable[k]) return false;
      if (!q) return true;
      if (k.toLowerCase().indexOf(q) >= 0) return true;
      return (t.cols || []).some(function (c) { return (c.n || "").toLowerCase().indexOf(q) >= 0; });
    });

    var maxBytes = Math.max.apply(null, tables.map(function (t) { return t.bytes || 0; })) || 1;
    var shown = filtered.slice(0, 60);
    if (!shown.length) {
      return '<p class="small text-body-secondary mb-0">No tables match the current filter.</p>';
    }
    var rows = shown.map(function (t) {
      var k = t.schema + "." + t.table;
      var pct = Math.max(2, Math.round(((t.bytes || 0) / maxBytes) * 100));
      var schemaPrefix = t.schema !== "public" ? '<span class="text-body-secondary">' + esc(t.schema) + ".</span>" : "";
      var fCount = (t.findings || []).length;
      var badge = fCount
        ? " " + levelBadge(worstFindingLevel(t.findings)) + ' <span class="small text-body-secondary">' + fCount + "</span>"
        : "";
      var fkCnt = fkCountByTable[k] || 0;
      var meta = (t.cols || []).length + "c" + (t.partitions ? " · " + t.partitions + "p" : "") + (fkCnt ? " · " + fkCnt + " FK" : "");
      return '<button type="button" class="fleet-db-table-row w-100 border-0 bg-transparent text-start px-1" data-schema-table="' + esc(k) + '" style="cursor:pointer">'
        + '<div class="fleet-db-table-row__name">' + schemaPrefix + esc(t.table) + badge
        + ' <span class="small text-body-secondary ms-1">' + esc(meta) + "</span></div>"
        + '<div class="fleet-db-table-row__bar"><i style="width:' + pct + '%"></i></div>'
        + '<div class="fleet-db-table-row__size">' + esc(fmtBytes(t.bytes)) + "</div>"
        + "</button>";
    }).join("");
    var moreNote = filtered.length > shown.length
      ? '<div class="small text-body-secondary mt-1">Showing ' + shown.length + " of " + filtered.length + " matching tables (narrow with search).</div>"
      : "";
    return "<div>" + rows + "</div>" + moreNote;
  }

  /* Open popup modal with table findings, columns, and FK relationships */
  function openTableModal(subjectId, tableKey, schema, issues) {
    var tables = (schema && schema.tables) || [];
    var fks    = (schema && schema.fks)    || [];
    var t = tables.find(function (x) { return (x.schema + "." + x.table) === tableKey; });
    var modalEl = el("fleet-db-audit-subject-modal");
    var bodyEl  = el("fleet-db-audit-subject-body");
    var titleEl = el("fleet-db-audit-subject-title");
    if (!modalEl || !t) return;
    if (titleEl) titleEl.textContent = subjectId + " · " + tableKey;

    var outFks = fks.filter(function (e) { return e.from === tableKey; });
    var inFks  = fks.filter(function (e) { return e.to   === tableKey; });

    var html = '<div class="d-flex flex-wrap gap-3 small mb-3 pb-2 border-bottom">'
      + '<span><strong>Size:</strong> ' + esc(fmtBytes(t.bytes)) + "</span>"
      + '<span><strong>Est. rows:</strong> ' + esc(fmtRowCount(t.live_estimate)) + "</span>"
      + '<span><strong>Columns:</strong> ' + esc(String((t.cols || []).length)) + "</span>"
      + (t.partitions ? '<span><strong>Partitions:</strong> ' + esc(String(t.partitions)) + "</span>" : "")
      + "</div>";

    /* Findings */
    html += '<h6 class="small fw-semibold text-uppercase text-body-secondary mb-2">Findings (' + (t.findings || []).length + ")</h6>";
    if (t.findings && t.findings.length) {
      html += '<ul class="list-group list-group-flush mb-3 small">'
        + t.findings.map(function (f) {
            return '<li class="list-group-item px-0 py-1 d-flex align-items-center gap-2">'
              + levelBadge(f.level) + '<code class="small">' + esc(f.rule) + "</code>"
              + '<span>' + esc(f.reason) + "</span></li>";
          }).join("")
        + "</ul>";
    } else {
      html += '<p class="small text-body-secondary mb-3">No findings on this table.</p>';
    }

    var checks = (issues || []).filter(function (x) { return x.source === "check"; });
    if (checks.length) {
      html += '<h6 class="small fw-semibold text-uppercase text-body-secondary mb-2">Schema checks (' + checks.length + ")</h6>"
        + '<p class="small text-body-secondary mb-1">Worked out from the collected schema. Not audit findings.</p><ul class="small mb-3">'
        + checks.map(function (x) { return "<li>" + esc(x.text) + "</li>"; }).join("") + "</ul>";
    }

    /* Relationships */
    if (outFks.length || inFks.length) {
      html += '<h6 class="small fw-semibold text-uppercase text-body-secondary mb-2">Relationships (' + (outFks.length + inFks.length) + ")</h6>";
      html += '<ul class="list-unstyled small mb-3">';
      outFks.forEach(function (e) {
        var cols = (e.from_cols && e.from_cols.length) ? " <code>" + esc(e.from_cols.join(",")) + " → " + esc((e.to_cols || []).join(",")) + "</code>" : "";
        html += '<li><span class="badge text-bg-light border me-1">' + esc(e.card === "1:1" ? "1:1" : "1:N") + '</span> → <code>' + esc(e.to) + '</code>' + cols + ' <span class="text-body-secondary">(' + esc(e.name) + ")</span></li>";
      });
      inFks.forEach(function (e) {
        var cols = (e.from_cols && e.from_cols.length) ? " <code>" + esc(e.from_cols.join(",")) + " → " + esc((e.to_cols || []).join(",")) + "</code>" : "";
        html += '<li><span class="badge text-bg-light border me-1">' + esc(e.card === "1:1" ? "1:1" : "1:N") + '</span> ← <code>' + esc(e.from) + '</code>' + cols + ' <span class="text-body-secondary">(' + esc(e.name) + ")</span></li>";
      });
      html += "</ul>";
    }

    if (t.indexes && t.indexes.length) {
      html += '<h6 class="small fw-semibold text-uppercase text-body-secondary mb-2">Indexes (' + t.indexes.length + ")</h6>"
        + '<div class="table-responsive mb-3" style="max-height:200px"><table class="table table-sm mb-0 small"><thead><tr><th>Index</th><th>Definition</th><th>Size</th><th>Scans</th></tr></thead><tbody>'
        + t.indexes.map(function (i) {
            return '<tr><td class="fleet-mono text-break">' + esc(i.name) + (i.unique ? ' <span class="badge text-bg-secondary">unique</span>' : "") + (i.valid ? "" : ' <span class="badge text-bg-danger">invalid</span>')
              + '</td><td class="fleet-mono text-body-secondary">' + esc(i.cols) + "</td><td>" + esc(fmtBytes(i.bytes)) + "</td><td>" + esc(Number(i.scans).toLocaleString()) + "</td></tr>";
          }).join("") + "</tbody></table></div>";
    }

    /* Columns */
    var pkSet = {}; (t.pk || []).forEach(function (c) { pkSet[c] = true; });
    var fkSet = {}; (t.fk_cols || []).forEach(function (c) { fkSet[c] = true; });
    html += '<h6 class="small fw-semibold text-uppercase text-body-secondary mb-2">Columns (' + (t.cols || []).length + ")</h6>";
    if (t.cols && t.cols.length) {
      html += '<div class="table-responsive" style="max-height:240px"><table class="table table-sm mb-0 small">'
        + '<thead><tr><th>Column</th><th>Type</th></tr></thead><tbody>'
        + t.cols.map(function (c) {
            var isTextClock = c.t === "text" && c.n.endsWith("_at");
            var kBadges = (pkSet[c.n] ? ' <span class="badge text-bg-warning text-dark">PK</span>' : "")
              + (fkSet[c.n] ? ' <span class="badge text-bg-info text-dark">FK</span>' : "")
              + (isTextClock ? ' <span class="badge text-bg-warning">text *_at</span>' : "");
            return '<tr' + (isTextClock ? ' class="table-warning"' : "") + '>'
              + '<td class="fleet-mono">' + esc(c.n) + kBadges + "</td>"
              + '<td class="fleet-mono text-body-secondary">' + esc(c.t) + "</td></tr>";
          }).join("")
        + "</tbody></table></div>";
    } else {
      html += '<p class="small text-body-secondary mb-0">No columns exported.</p>';
    }

    if (bodyEl) bodyEl.innerHTML = html;
    bootstrap.Modal.getOrCreateInstance(modalEl).show();
  }

  /* Render one rule-check grid inside the detail pane for a subject */
  function renderRuleCanvas(subjectResults) {
    var rules = subjectResults || [];
    if (!rules.length) {
      return '<p class="small text-body-secondary mb-0">No rule results recorded for this subject.</p>';
    }
    var COLS  = Math.min(4, rules.length);
    var NODE_W = 144, NODE_H = 78, H_GAP = 16, V_GAP = 20, PAD = 8;
    var rows  = Math.ceil(rules.length / COLS);
    var canvasW = COLS * (NODE_W + H_GAP) - H_GAP + PAD * 2;
    var canvasH = rows * (NODE_H + V_GAP) - V_GAP + PAD * 2;

    var nodes = rules.map(function (r, i) {
      var col = i % COLS, row = Math.floor(i / COLS);
      var x   = PAD + col * (NODE_W + H_GAP);
      var y   = PAD + row * (NODE_H + V_GAP);
      var rag = r.status === "FINDING"
        ? ((r.level === "P0" || r.level === "P1") ? "critical" : "finding")
        : r.status === "PASS" ? "ok" : "unknown";
      var desc = r.rule || r.id || "—";
      var foot;
      if (r.status === "FINDING") {
        foot = levelBadge(r.level || "P3") + ' <span class="small ms-1">finding</span>';
      } else if (r.status === "PASS") {
        foot = statusChip("PASS");
      } else {
        foot = statusChip(r.status || "UNKNOWN");
      }
      var valLine = r.value != null
        ? '<div class="fleet-db-schema-node__sub">' + esc(String(r.value).substring(0, 22)) + "</div>"
        : "";
      return '<button type="button" class="fleet-db-schema-node fleet-db-schema-node--' + rag + '"'
        + ' data-schema-rule-idx="' + i + '"'
        + ' style="left:' + x + 'px;top:' + y + 'px;width:' + NODE_W + 'px;min-height:' + NODE_H + 'px"'
        + ' title="' + esc(desc) + ' — ' + esc(r.status || "") + '">'
        + '<div class="fleet-db-schema-node__label">' + esc(desc) + "</div>"
        + valLine
        + '<div class="fleet-db-schema-node__foot">' + foot + "</div>"
        + "</button>";
    }).join("");

    return '<div class="overflow-auto pb-1"><div class="fleet-db-schema-canvas" style="width:' + canvasW
      + 'px;height:' + canvasH + 'px">' + nodes + "</div></div>";
  }

  /* Render the right-panel detail for a selected subject */
  function renderSubjectDetail(subjectId) {
    var detail  = el("fleet-db-audit-schema-detail");
    if (!detail) return;
    var map     = buildSubjectMap(_s.results, _s.run ? _s.run.receipts : []);
    var entry   = map[subjectId] || { results: [], receipt: null };
    var results = entry.results;
    var receipt = entry.receipt;
    var schema  = receipt && (receipt.payload || {}).schema;
    var tgt     = (receipt && (receipt.payload || {}).target) || {};
    var isDb    = isDatabase(subjectId);

    /* header */
    var ragStr  = computeRAG(results);
    var ragDot  = '<span class="fleet-db-schema-subject__rag fleet-db-schema-subject__rag--' + ragStr + '"></span>';
    var metaParts = [tgt.adapter, tgt.cluster, tgt.node].filter(Boolean);
    if (schema) {
      metaParts.push(schema.table_count + " tables");
      metaParts.push(fmtBytes(schema.total_bytes));
      var listed = {};
      (schema.tables || []).forEach(function (t) { listed[t.schema + "." + t.table] = true; });
      var fkShown = (schema.fks || []).filter(function (e) { return listed[e.from] && listed[e.to]; }).length;
      if (fkShown) metaParts.push(fkShown + " foreign keys");
    }
    var profileStr = (tgt.profiles || []).map(function (p) {
      return '<span class="badge text-bg-secondary me-1">' + esc(p) + "</span>";
    }).join("");
    var findingsForSubject = results.filter(function (r) { return r.status === "FINDING"; });
    var summaryStr = findingsForSubject.length
      ? levelBadge(worstFindingLevel(findingsForSubject)) + " " + findingsForSubject.length + " finding" + (findingsForSubject.length !== 1 ? "s" : "")
      : results.length ? statusChip("PASS") : statusChip("UNKNOWN");

    var html = '<div class="fleet-db-schema-db-head">'
      + ragDot
      + '<div class="fleet-db-schema-db-head__name">' + esc(subjectId) + "</div>"
      + (metaParts.length ? '<div class="fleet-db-schema-db-head__meta">' + esc(metaParts.join(" · ")) + "</div>" : "")
      + (profileStr ? "<div>" + profileStr + "</div>" : "")
      + '<div class="ms-auto">' + summaryStr + "</div>"
      + "</div>";

    /* For database subjects: show Table Relationship Flowchart + Searchable Table List first */
    if (isDb) {
      html += '<div id="fleet-db-schema-version" class="border rounded p-2 mb-3 small"><span class="text-body-secondary">Loading schema version…</span></div>';
      html += '<h4 class="small fw-semibold text-body-secondary text-uppercase mb-2" style="letter-spacing:.05em;font-size:.7rem">Schema map</h4>';
      html += '<div id="fleet-db-schema-map">' + (schema && (schema.tables || []).length ? ""
        : '<p class="small text-body-secondary mb-2">No tables in this run yet. Select <strong>Run cluster audit</strong> to collect them.</p>') + "</div>";

      html += '<div class="d-flex flex-wrap align-items-center gap-2 mt-3 mb-2">'
        + '<h4 class="small fw-semibold text-body-secondary text-uppercase mb-0 me-auto" style="letter-spacing:.05em;font-size:.7rem">Tables' + (schema ? " (" + schema.table_count + ")" : "") + "</h4>"
        + '<input type="search" class="form-control form-control-sm" id="fleet-db-schema-table-search" placeholder="Find table or column…" style="max-width:210px">'
        + '<div class="btn-group btn-group-sm" id="fleet-db-schema-table-filter" role="group">'
        + '<button type="button" class="btn btn-secondary active" data-tf="all">All</button>'
        + '<button type="button" class="btn btn-outline-secondary" data-tf="findings">Findings</button>'
        + '<button type="button" class="btn btn-outline-secondary" data-tf="parts">Partitioned</button>'
        + '<button type="button" class="btn btn-outline-secondary" data-tf="fks">With FKs</button>'
        + "</div></div>";
      html += '<div id="fleet-db-schema-table-list">' + renderTableExplorer(schema, "", "all") + "</div>";
    }

    /* Audit rule checks */
    html += '<h4 class="small fw-semibold text-body-secondary text-uppercase mb-2 mt-4" style="letter-spacing:.05em;font-size:.7rem">Audit rule checks</h4>';
    html += renderRuleCanvas(results);

    detail.innerHTML = html;
    if (isDb) renderVersionStrip(subjectId);

    /* Wire table node & table row clicks → table popup modal */
    function bindTableClicks(root) {
      root.querySelectorAll("[data-schema-table]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          openTableModal(subjectId, btn.dataset.schemaTable, schema);
        });
      });
    }
    bindTableClicks(detail);

    var mapEl = el("fleet-db-schema-map");
    if (mapEl && schema && (schema.tables || []).length) {
      window.DbSchemaMap.mount(mapEl, schema, {
        unknown: (_s.results || []).filter(function (r) { return r.subject === subjectId && r.status === "UNKNOWN"; }).map(function (r) { return r.rule; }),
        onTable: function (key, issues) { openTableModal(subjectId, key, schema, issues); }
      });
    }

    /* Wire table search & filter chips */
    var searchInput = el("fleet-db-schema-table-search");
    var filterBar   = el("fleet-db-schema-table-filter");
    var listEl      = el("fleet-db-schema-table-list");
    var curFilter   = "all";
    function refreshTableList() {
      if (!listEl) return;
      listEl.innerHTML = renderTableExplorer(schema, searchInput ? searchInput.value : "", curFilter);
      bindTableClicks(listEl);
    }
    if (searchInput) searchInput.addEventListener("input", refreshTableList);
    if (filterBar) {
      filterBar.querySelectorAll("[data-tf]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          curFilter = btn.dataset.tf;
          filterBar.querySelectorAll("[data-tf]").forEach(function (b) {
            b.classList.toggle("active", b.dataset.tf === curFilter);
            b.classList.toggle("btn-secondary", b.dataset.tf === curFilter);
            b.classList.toggle("btn-outline-secondary", b.dataset.tf !== curFilter);
          });
          refreshTableList();
        });
      });
    }

    /* Wire rule-node clicks → rule detail modal */
    detail.querySelectorAll("[data-schema-rule-idx]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var idx = parseInt(btn.dataset.schemaRuleIdx, 10);
        var r = results[idx];
        if (r) openSubjectModal(subjectId, r);
      });
    });
  }

  /* ─── Schema versions ───────────────────────────────────────── */
  function isDatabase(s) { return !/^(fleet|node|peer|baseline)[.:]/.test(s); }
  function versionLabel(v) { return v && v.seq ? "v" + v.seq + " · " + String(v.fingerprint || "").slice(0, 8) : "—"; }
  function runPublic() { return (_s.run && _s.run.run) || {}; }
  function plural(n, word) { return n + " " + word + (n === 1 ? "" : "s"); }

  function ledgerText(ledger) {
    if (!ledger || !ledger.state) return "";
    if (ledger.state === "ok") return "Migration " + ledger.version;
    return ledger.state === "denied" ? "Migration number not readable by the audit role" : "No migration number";
  }

  function changesHtml(items, total) {
    if (!items.length) return '<p class="mb-0 mt-2">No structural changes.</p>';
    return '<ul class="list-unstyled mb-0 mt-2 overflow-auto" style="max-height:220px">' + items.map(function (c) {
      var tone = { added: "success", removed: "danger", changed: "warning" }[c.op] || "secondary";
      return '<li class="mb-1"><span class="badge text-bg-' + tone + ' me-1">' + esc(c.op) + "</span>" + esc(c.kind)
        + ' <code>' + esc(c.table) + "</code> " + esc(c.detail) + "</li>";
    }).join("") + "</ul>" + (total > items.length ? '<p class="mb-0">Showing ' + items.length + " of " + total + ".</p>" : "");
  }

  function loadSchemas(force) {
    if (_s.schemas && !force) return Promise.resolve(_s.schemas);
    return apiFetch("/v1/admin/db-audits/schemas").then(function (d) { _s.schemas = d.schemas || []; return _s.schemas; });
  }

  function renderVersionStrip(subjectId) {
    var box = el("fleet-db-schema-version");
    if (!box) return;
    var bound = (((runPublic().summary || {}).schema_versions) || {})[subjectId];
    if (!bound) {
      box.innerHTML = '<p class="mb-0 text-body-secondary">This run has no schema version. Run a new audit; if it stays empty, part of the structure could not be read.</p>';
      return;
    }
    loadSchemas().then(function (all) {
      if (!box.isConnected) return;
      var reg = all.find(function (x) { return x.target === subjectId; }) || { versions: [] };
      var row = reg.versions.find(function (x) { return x.seq === bound.seq; }) || {};
      var base = reg.approved;
      var options = function (chosen) {
        return reg.versions.slice().reverse().map(function (v) {
          return '<option value="' + v.seq + '"' + (v.seq === chosen ? " selected" : "") + ">v" + v.seq + " · " + esc(fmtTs(v.first_seen)) + "</option>";
        }).join("");
      };
      var facts = ["First seen " + fmtTs(row.first_seen), ledgerText(bound.ledger)];
      if (row.previous) facts.push(plural(row.changes || 0, "change") + " from v" + row.previous);
      var drift = !base ? '<span class="badge text-bg-secondary">No approved baseline</span>'
        : base.seq === bound.seq ? '<span class="badge text-bg-success">Approved baseline</span>'
        : '<span class="badge text-bg-warning">Differs from baseline v' + base.seq + "</span>";
      box.innerHTML = '<div class="d-flex flex-wrap align-items-center gap-2">'
        + '<strong class="fleet-mono" title="' + esc(bound.fingerprint) + '">Schema ' + esc(versionLabel(bound)) + "</strong>" + drift
        + '<span class="text-body-secondary">' + esc(facts.filter(Boolean).join(" · ")) + "</span>"
        + (base && base.seq === bound.seq ? "" : '<button type="button" class="btn btn-sm btn-outline-secondary ms-auto" data-version-act="approve-open">Approve as baseline</button>')
        + "</div>"
        + '<form class="d-none input-group input-group-sm mt-2" data-version-form><input class="form-control" name="reason" maxlength="400" required aria-label="Reason" placeholder="Why is this version correct?">'
        + '<button class="btn btn-primary">Approve v' + bound.seq + "</button></form>"
        + (reg.versions.length > 1 ? '<div class="d-flex flex-wrap align-items-center gap-2 mt-2"><label class="d-flex align-items-center gap-1">From <select class="form-select form-select-sm" data-version-from>' + options((base && base.seq !== bound.seq) ? base.seq : (row.previous || reg.versions[0].seq))
          + '</select></label><label class="d-flex align-items-center gap-1">to <select class="form-select form-select-sm" data-version-to>' + options(bound.seq)
          + '</select></label><button type="button" class="btn btn-sm btn-outline-secondary" data-version-act="compare">Compare</button></div>' : "")
        + '<div data-version-out aria-live="polite"></div>';
      var out = box.querySelector("[data-version-out]");
      var form = box.querySelector("[data-version-form]");
      function fail(e) { out.innerHTML = '<p class="text-danger mb-0 mt-2">' + esc(e.message) + "</p>"; }
      box.querySelectorAll("[data-version-act]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          if (btn.dataset.versionAct === "approve-open") { form.classList.remove("d-none"); form.reason.focus(); return; }
          out.innerHTML = '<p class="text-body-secondary mb-0 mt-2">Comparing…</p>';
          apiFetch("/v1/admin/db-audits/schemas/diff?target=" + encodeURIComponent(subjectId)
            + "&from=" + box.querySelector("[data-version-from]").value + "&to=" + box.querySelector("[data-version-to]").value)
            .then(function (d) { out.innerHTML = changesHtml(d.changes, d.count); }).catch(fail);
        });
      });
      form.addEventListener("submit", function (e) {
        e.preventDefault();
        apiFetch("/v1/admin/db-audits/schemas/approve", { method: "POST",
          body: JSON.stringify({ target: subjectId, version: bound.seq, reason: form.reason.value }) })
          .then(function () { return loadSchemas(true); })
          .then(function () { renderVersionStrip(subjectId); }).catch(fail);
      });
    }).catch(function (e) { box.textContent = "Could not load schema versions: " + e.message; });
  }

  /* ─── AI review ─────────────────────────────────────────────── */
  var AI_ERRORS = {
    ai_not_configured: "Add an Open WebUI API key in AI review first.",
    key_rejected: "Open WebUI rejected the API key.", limited: "The model reached its usage limit.",
    invalid: "The answer did not follow the required format.", unreachable: "Open WebUI could not be reached.",
    timeout: "The model took too long.", interrupted: "Fleet restarted during the review.", model_error: "The model returned an error."
  };
  function aiError(code) { return AI_ERRORS[code] || String(code || "unknown error").replace(/_/g, " "); }
  function reviewable(r) { return r.status === "FINDING" && (r.ai_route === "decision" || r.ai_route === "conflict"); }
  function providerName(id) {
    var p = ((_s.ai || {}).providers || []).find(function (x) { return x.id === id; });
    return p ? p.label : id;
  }
  function reviewFor(r) {
    var print = (r.schema_version || {}).fingerprint || null;
    return ((_s.ai || {}).reviews || []).find(function (x) {
      return x.rule === r.rule && x.subject === r.subject && ((x.schema_version || {}).fingerprint || null) === print;
    });
  }

  function reviewHtml(v) {
    if (v.state === "running") return '<p class="mb-0"><span class="spinner-border spinner-border-sm me-1" aria-hidden="true"></span>Waiting for an answer…</p>';
    if (v.state !== "done") return '<p class="mb-0 text-danger">No answer. ' + esc(aiError(v.error)) + "</p>";
    var a = v.advice, p = v.packet;
    var opt = function (id) { return p.options[id] || (id === "hold" ? "Hold, the facts are not enough" : "None"); };
    return '<p class="mb-1"><strong>' + esc(opt(a.choice)) + "</strong></p><p class=\"mb-1\">" + esc(a.rationale) + "</p>"
      + '<p class="mb-1"><span class="text-body-secondary">Uncertain:</span> ' + esc(a.uncertainty) + "</p>"
      + '<p class="mb-1"><span class="text-body-secondary">Alternative:</span> ' + esc(opt(a.alternative)) + "</p>"
      + '<p class="mb-1"><span class="text-body-secondary">Next check:</span> ' + esc(p.allowed_checks[a.next_check] || a.next_check) + "</p>"
      + '<p class="mb-1"><span class="text-body-secondary">Based on:</span> ' + esc(a.refs.map(function (f) { return p.facts[f] || f; }).join("; ")) + "</p>"
      + '<p class="mb-0 text-body-secondary">' + esc(providerName(v.provider) + " · " + fmtTs(v.finished)
        + (v.schema_version ? " · schema " + versionLabel(v.schema_version) : "")) + "</p>";
  }

  function loadAi() {
    return apiFetch("/v1/admin/db-audits/ai").then(function (d) { setAi(d); return d; });
  }
  function setAi(d) {
    _s.ai = d;
    renderAi();
    renderDrawerAi();
    clearTimeout(_s.aiTimer);
    if (d.reviews.some(function (x) { return x.state === "running"; })) {
      _s.aiTimer = setTimeout(function () { loadAi().catch(function () {}); }, 5000);
    }
  }
  function saveAi(body) {
    return apiFetch("/v1/admin/db-audits/ai/settings", { method: "POST", body: JSON.stringify(body) }).then(setAi)
      .catch(function (e) { showError("Could not save AI settings: " + aiError(e.message)); });
  }
  function askAi(list, force) {
    showError(null);
    return list.reduce(function (chain, r) {
      return chain.then(function () {
        return apiFetch("/v1/admin/db-audits/ai/reviews", { method: "POST",
          body: JSON.stringify({ run_id: runPublic().id, rule: r.rule, subject: r.subject, force: !!force }) });
      });
    }, Promise.resolve()).then(loadAi);
  }

  function renderAi() {
    var box = el("fleet-db-audit-ai-body"), ai = _s.ai;
    if (!box || !ai || _s.mode !== "ai") return;
    var typed = el("fleet-db-ai-key");
    if (typed && (typed.value || document.activeElement === typed)) { /* keep a key being typed */
      var list = el("fleet-db-ai-findings");
      if (list) list.innerHTML = aiFindingsHtml();
      return;
    }
    var now = Date.now() / 1000;
    var names = { auto: "Automatic", gpt: "Prefer ChatGPT", gemini: "Prefer Gemini" };
    var source = { environment: "Key set in the Fleet environment", saved: "Key saved", none: "No API key yet" }[ai.key_source];
    box.innerHTML = '<div class="row g-3 mb-3"><div class="col-lg-7"><section class="card border-secondary-subtle h-100"><div class="card-body small">'
      + '<h4 class="h6">Models</h4><div class="btn-group btn-group-sm mb-2" role="group" aria-label="Model preference">'
      + Object.keys(names).map(function (k) {
          var on = ai.preference === k;
          return '<button type="button" class="btn ' + (on ? "btn-secondary active" : "btn-outline-secondary") + '" aria-pressed="' + on + '" data-ai-pref="' + k + '">' + names[k] + "</button>";
        }).join("") + "</div>"
      + '<p class="text-body-secondary">' + (ai.preference === "auto"
          ? "Each review goes to the model that is available, least busy and least used today. Next: " + esc(providerName(ai.next)) + "."
          : "The other model is used only when this one fails or reaches its limit.") + "</p>"
      + '<div class="table-responsive"><table class="table table-sm mb-0"><thead><tr><th>Model</th><th>State</th><th>Requests, 24 h</th><th>Failed, 1 h</th></tr></thead><tbody>'
      + ai.providers.map(function (p) {
          var state = !ai.configured ? "Needs a key" : p.cooldown_until > now ? "Limited until " + fmtTs(p.cooldown_until) : p.running ? "Working" : p.last_used ? "Ready" : "Not used yet";
          return "<tr><td>" + esc(p.label) + ' <span class="text-body-secondary fleet-mono">' + esc(p.model) + "</span></td><td>" + esc(state) + "</td><td>" + p.used_24h + "</td><td>" + p.failed_1h + "</td></tr>";
        }).join("") + "</tbody></table></div></div></section></div>"
      + '<div class="col-lg-5"><section class="card border-secondary-subtle h-100"><div class="card-body small"><h4 class="h6">Open WebUI access</h4><p class="mb-2">'
      + '<span class="badge text-bg-' + (ai.configured ? "success" : "warning") + '">' + esc(source) + "</span></p>"
      + (ai.key_source === "environment" ? "" : '<p class="text-body-secondary mb-2">Create a key in Open WebUI under Settings, Account, API keys. It is stored on the Fleet host and never shown again.</p>'
        + '<form id="fleet-db-ai-key-form" class="input-group input-group-sm"><input type="password" class="form-control" id="fleet-db-ai-key" autocomplete="off" aria-label="Open WebUI API key" placeholder="' + (ai.configured ? "Replace the key" : "API key") + '"><button class="btn btn-primary">Save</button>'
        + (ai.configured ? '<button type="button" class="btn btn-outline-danger" data-ai-clear>Remove</button>' : "") + "</form>")
      + '</div></section></div></div><div id="fleet-db-ai-findings">' + aiFindingsHtml() + "</div>";
  }

  function aiFindingsHtml() {
    var rows = (_s.results || []).filter(reviewable), ai = _s.ai;
    var open = rows.filter(function (r) { var v = reviewFor(r); return !v || v.state === "failed"; });
    return '<section class="card border-secondary-subtle"><div class="card-body small"><div class="fleet-console-toolbar mb-2"><h4 class="h6 mb-0">Findings open to review (' + rows.length + ")</h4>"
      + '<button type="button" class="btn btn-sm btn-primary" data-ai-all' + (ai.configured && open.length ? "" : " disabled") + ">Review " + open.length + " without an answer</button></div>"
      + '<p class="text-body-secondary">The rule catalog decides which findings may be reviewed. Critical P0 findings never are.</p>'
      + (rows.length ? rows.map(function (r) {
          var v = reviewFor(r);
          return '<div class="border-top py-2"><div class="d-flex flex-wrap align-items-center gap-2 mb-1">' + levelBadge(r.level) + "<code>" + esc(r.rule) + "</code><span>" + esc(r.subject) + "</span>"
            + '<span class="text-body-secondary">value ' + esc(r.value) + (r.schema_version ? " · schema " + esc(versionLabel(r.schema_version)) : "") + "</span>"
            + '<button type="button" class="btn btn-sm btn-outline-secondary ms-auto" data-ai-ask="' + esc(r.rule + ":" + r.subject) + '"' + (!ai.configured || (v && v.state === "running") ? " disabled" : "") + ">" + (v ? "Ask again" : "Ask AI") + "</button></div>"
            + (v ? reviewHtml(v) : '<span class="text-body-secondary">' + esc(r.proposal || "") + "</span>") + "</div>";
        }).join("") : '<p class="mb-0">No finding in this run can be reviewed.</p>') + "</div></section>";
  }

  function findResult(id) {
    return (_s.results || []).find(function (r) { return r.rule + ":" + r.subject === id; });
  }

  function renderDrawerAi() {
    var box = el("fleet-db-drawer-ai");
    var r = box && findResult(box.dataset.for);
    if (!r || !_s.ai) return;
    var v = reviewFor(r);
    box.innerHTML = (v ? reviewHtml(v) : "")
      + (_s.ai.configured ? (v && v.state === "running" ? "" : '<button type="button" class="btn btn-sm btn-outline-secondary mt-2" data-ai-ask="' + esc(box.dataset.for) + '">' + (v ? "Ask again" : "Ask AI") + "</button>")
        : '<p class="mb-0 text-body-secondary">' + esc(AI_ERRORS.ai_not_configured) + "</p>");
  }

  function objectsHtml(r) {
    if (!r.objects || !r.objects.length) return "";
    return '<h6 class="small fw-semibold">Affected objects (' + r.objects.length + ')</h6><ul class="list-unstyled small mb-3 overflow-auto" style="max-height:220px">'
      + r.objects.map(function (o) { return '<li class="mb-1"><code>' + esc(o.table) + "</code> " + esc(o.detail) + "</li>"; }).join("") + "</ul>";
  }

  /* Populate the left sidebar with subject buttons */
  function renderSchema(results, overview) {
    var sidebarEl = el("fleet-db-audit-schema-subject-list");
    var metaEl    = el("fleet-db-audit-schema-meta");
    var detailEl  = el("fleet-db-audit-schema-detail");
    if (!sidebarEl) return;

    if (!results || !results.length) {
      sidebarEl.innerHTML = '<div class="fleet-db-schema-subject text-body-secondary">No audit data — run a cluster audit first.</div>';
      if (detailEl) detailEl.innerHTML = '<p class="small text-body-secondary ps-1 mb-0">Run a cluster audit to populate the schema explorer.</p>';
      if (metaEl) metaEl.textContent = "";
      return;
    }

    var bySubject = buildSubjectMap(results, _s.run ? _s.run.receipts : []);
    var subjects  = Object.keys(bySubject).sort();

    /* sort: databases first, then instances, then cluster */
    subjects.sort(function (a, b) {
      var layerOf = function(s) {
        if (s.startsWith("fleet.") || s.startsWith("baseline.")) return 2;
        if (s.startsWith("node.") || s.startsWith("node:") || s.startsWith("peer.")) return 1;
        return 0;
      };
      return layerOf(a) - layerOf(b) || a.localeCompare(b);
    });

    sidebarEl.innerHTML = subjects.map(function (s) {
      var entry = bySubject[s];
      var rag   = computeRAG(entry.results);
      var findings = entry.results.filter(function(r) { return r.status === "FINDING"; });
      var hint  = findings.length
        ? findings.length + " finding" + (findings.length !== 1 ? "s" : "")
        : entry.results.length ? "pass" : "unknown";
      return '<button type="button" class="fleet-db-schema-subject" data-schema-subject="' + esc(s) + '">'
        + '<span class="fleet-db-schema-subject__rag fleet-db-schema-subject__rag--' + rag + '"></span>'
        + esc(s)
        + '<span class="fleet-db-schema-subject__hint">' + esc(hint) + "</span>"
        + "</button>";
    }).join("");

    if (metaEl) {
      var dbSubjects = subjects.filter(isDatabase);
      metaEl.textContent = subjects.length + " subjects" + (dbSubjects.length ? " · " + dbSubjects.length + " databases" : "");
    }

    /* auto-select first DB subject */
    var firstDb = subjects.find(isDatabase)
      || subjects[0];
    if (firstDb) selectSchemaSubject(firstDb);
  }

  function selectSchemaSubject(subjectId) {
    var sidebarEl = el("fleet-db-audit-schema-subject-list");
    if (sidebarEl) {
      sidebarEl.querySelectorAll(".fleet-db-schema-subject").forEach(function (btn) {
        btn.classList.toggle("active", btn.dataset.schemaSubject === subjectId);
      });
    }
    renderSubjectDetail(subjectId);
  }

  /* Rule-detail modal (replaces old subject modal which showed full subject) */
  function openSubjectModal(subjectId, ruleResult) {
    var modalEl = el("fleet-db-audit-subject-modal");
    var bodyEl  = el("fleet-db-audit-subject-body");
    var titleEl = el("fleet-db-audit-subject-title");
    if (!modalEl) return;
    if (titleEl) titleEl.textContent = (ruleResult ? (ruleResult.rule || ruleResult.id || "Rule") : subjectId);
    if (bodyEl) {
      if (ruleResult) {
        /* show single rule detail */
        var rows = [
          ["Subject", esc(ruleResult.subject || subjectId)],
          ["Rule", esc(ruleResult.rule || "—")],
          ["Status", statusChip(ruleResult.status)],
          ["Level", levelBadge(ruleResult.level)],
          ["Value", esc(ruleResult.value != null ? String(ruleResult.value) : "—")],
          ["Proposal", esc(ruleResult.proposal || "—")],
        ];
        bodyEl.innerHTML = "<dl class=\"row small mb-0\">"
          + rows.map(function(r) {
            return "<dt class=\"col-sm-3 text-body-secondary\">" + r[0] + "</dt><dd class=\"col-sm-9 fleet-mono\">" + r[1] + "</dd>";
          }).join("")
          + "</dl>";
      } else {
        /* fallback: all results for subject */
        var results = (_s.results || []).filter(function(r) { return r.subject === subjectId; });
        bodyEl.innerHTML = results.length
          ? '<div class="table-responsive"><table class="table table-sm table-hover align-middle mb-0">'
            + '<thead><tr><th>Level</th><th>Status</th><th>Rule</th><th>Value</th><th>Proposal</th></tr></thead>'
            + "<tbody>" + results.map(function(r) {
              return "<tr><td>" + levelBadge(r.level) + "</td><td>" + statusChip(r.status) + "</td>"
                + '<td class="fleet-mono small">' + esc(r.rule || "—") + "</td>"
                + '<td class="small fleet-mono">' + esc(r.value != null ? String(r.value) : "—") + "</td>"
                + '<td class="small text-body-secondary">' + esc(r.proposal || "") + "</td></tr>";
            }).join("") + "</tbody></table></div>"
          : '<p class="text-body-secondary small mb-0">No results recorded for this subject.</p>';
      }
    }
    bootstrap.Modal.getOrCreateInstance(modalEl).show();
  }

  function makeTargetCard(t, resultsByTarget) {
    var res = resultsByTarget ? resultsByTarget[t.id] || [] : [];
    var findingCount  = res.filter(function (r) { return r.status === "FINDING"; }).length;
    var passCount     = res.filter(function (r) { return r.status === "PASS"; }).length;
    /* use computeRAG for correct critical/finding/ok/unknown distinction */
    var ragStr = res.length ? computeRAG(res) : "unknown";
    var modifier = t.status_hint || ragStr;
    var tags = (t.tags || []).map(function (g) {
      return '<span class="badge text-bg-secondary fleet-mono" style="font-size:.65rem">' + esc(g) + "</span>";
    }).join(" ");
    var foot = (findingCount + passCount > 0)
      ? findingCount + " findings · " + passCount + " pass"
      : (t.last_run ? "last: " + fmtTs(t.last_run) : "no run yet");
    return '<div class="fleet-db-target ' + esc(targetModifier(modifier)) + '">'
      + '<div class="fleet-db-target__name">' + esc(t.name || t.id) + "</div>"
      + (t.db_type ? '<div class="fleet-db-target__detail">' + esc(t.db_type) + "</div>" : "")
      + (tags ? '<div class="fleet-db-target__tags">' + tags + "</div>" : "")
      + '<div class="fleet-db-target__foot">' + esc(foot) + "</div>"
      + "</div>";
  }

  function buildResultsByTarget(results) {
    var map = {};
    /* results use r.subject as the key (e.g. "granite.forge_market") */
    (results || []).forEach(function (r) {
      var tid = r.target_id || r.target || r.subject || "";
      if (!map[tid]) map[tid] = [];
      map[tid].push(r);
    });
    return map;
  }

  function renderMap(targets, results) {
    var mapEl = el("fleet-db-audit-map");
    var cntEl = el("fleet-db-audit-map-count");
    if (!mapEl) return;
    if (!targets || !targets.length) {
      mapEl.innerHTML = '<p class="small text-body-secondary mb-0">No targets enrolled yet.</p>';
      if (cntEl) cntEl.textContent = "";
      return;
    }
    var byTarget = buildResultsByTarget(results);
    mapEl.innerHTML = '<div class="d-flex gap-2 flex-wrap">'
      + targets.map(function (t) { return makeTargetCard(t, byTarget); }).join("")
      + "</div>";
    if (cntEl) cntEl.textContent = targets.length;
  }

  function renderTargetsFull(targets) {
    var el2 = el("fleet-db-audit-targets-full");
    if (!el2) return;
    if (!targets || !targets.length) {
      el2.innerHTML = '<p class="small text-body-secondary mb-0">No targets enrolled yet. Click "+ Enroll target" to add one.</p>';
      return;
    }
    el2.innerHTML = '<div class="d-flex gap-2 flex-wrap">'
      + targets.map(function (t) { return makeTargetCard(t, null); }).join("")
      + "</div>";
  }

  /* ─── Needs attention (issues) ──────────────────────────────── */
  function renderIssues(results) {
    var box  = el("fleet-db-audit-issues");
    var cnt  = el("fleet-db-audit-issues-count");
    if (!box) return;
    var critical = (results || []).filter(function (r) {
      return r.status === "FINDING" && (r.level === "P0" || r.level === "P1");
    });
    if (cnt) cnt.textContent = critical.length || "0";
    if (!critical.length) {
      box.innerHTML = '<p class="small text-body-secondary mb-0 text-success">✓ No P0/P1 findings in latest run.</p>';
      return;
    }
    box.innerHTML = critical.slice(0, 12).map(function (r) {
      return '<button type="button" class="fleet-console-issue w-100 text-start mb-1" data-finding-id="' + esc(r.rule + ":" + r.subject) + '">'
        + levelBadge(r.level) + " "
        + '<span class="fleet-mono small">' + esc(r.rule) + "</span> "
        + '<span class="text-body-secondary small">— ' + esc(r.subject) + "</span>"
        + "</button>";
    }).join("")
    + (critical.length > 12 ? '<p class="small text-body-secondary mt-1 mb-0">+' + (critical.length - 12) + " more</p>" : "");
  }

  /* ─── Peer coverage ─────────────────────────────────────────── */
  function renderPeers(run) {
    var sec  = el("fleet-db-audit-peers-section");
    var map  = el("fleet-db-audit-peers");
    var sum  = el("fleet-db-audit-peers-summary");
    if (!sec || !map) return;
    /* run is _run_public: peer coverage is in summary.peer_coverage */
    var peers = run && run.summary && run.summary.peer_coverage;
    if (!peers || !Object.keys(peers).length) {
      sec.classList.add("d-none");
      return;
    }
    sec.classList.remove("d-none");
    var keys    = Object.keys(peers);
    var present = keys.filter(function (k) { return peers[k]; });
    if (sum) sum.textContent = present.length + "/" + keys.length + " peers reported";
    map.innerHTML = '<div class="d-flex gap-2 flex-wrap">'
      + keys.map(function (k) {
          var ok = peers[k];
          return '<div class="fleet-db-target ' + (ok ? "fleet-db-target--ok" : "fleet-db-target--unknown") + '">'
            + '<div class="fleet-db-target__name">' + esc(k) + "</div>"
            + '<div class="fleet-db-target__detail">' + (ok ? "✓ received" : "✗ missing") + "</div>"
            + "</div>";
        }).join("")
      + "</div>";
  }

  /* ─── Run meta ──────────────────────────────────────────────── */
  function renderRunMeta(run) {
    var m = el("fleet-db-audit-run-meta");
    if (!m) return;
    if (!run) { m.textContent = ""; return; }
    /* run is _run_public: {id, created, state, ...} */
    m.textContent = "run " + esc(run.id || "—") + " · " + fmtTs(run.created || run.updated);
  }

  /* ─── Findings (filtered + paginated) ──────────────────────── */
  function filteredResults() {
    return (_s.results || []).filter(function (r) {
      var okStatus = _s.filterStatus === "all" || r.status === _s.filterStatus;
      var okLevel  = _s.filterLevel  === "all" || r.level  === _s.filterLevel;
      return okStatus && okLevel;
    });
  }

  function renderFindings() {
    var tbody   = el("fleet-db-audit-findings");
    var pager   = el("fleet-db-audit-pager");
    var pInfo   = el("fleet-db-audit-pager-info");
    var pPrev   = el("fleet-db-audit-pager-prev");
    var pNext   = el("fleet-db-audit-pager-next");
    var cntEl   = el("fleet-db-audit-findings-count");
    if (!tbody) return;

    var rows = filteredResults();
    if (cntEl) cntEl.textContent = rows.length + " finding" + (rows.length !== 1 ? "s" : "");

    var total = rows.length;
    var pages = Math.ceil(total / _s.pageSize) || 1;
    _s.page   = Math.max(1, Math.min(_s.page, pages));
    var start = (_s.page - 1) * _s.pageSize;
    var slice = rows.slice(start, start + _s.pageSize);

    if (!slice.length) {
      tbody.innerHTML = '<tr><td colspan="7" class="text-body-secondary small">No findings match the current filter.</td></tr>';
      if (pager) pager.classList.add("d-none");
      return;
    }

    tbody.innerHTML = slice.map(function (r) {
      var fid = esc(r.rule + ":" + r.subject);
      return "<tr data-finding-id=\"" + fid + "\" style=\"cursor:pointer\">"
        + "<td>" + levelBadge(r.level)   + "</td>"
        + "<td>" + statusChip(r.status)  + "</td>"
        + "<td class=\"fleet-mono small\">" + esc(r.rule || "—")     + "</td>"
        + "<td class=\"fleet-mono small text-break\">" + esc(r.subject || "—") + "</td>"
        + "<td class=\"fleet-mono small text-nowrap\">" + esc(r.schema_version ? "v" + r.schema_version.seq : "—") + "</td>"
        + "<td class=\"small\">"  + esc(r.value != null ? r.value : "—")    + "</td>"
        + "<td class=\"small text-body-secondary\">" + esc(r.proposal || "") + "</td>"
        + "</tr>";
    }).join("");

    if (pager) {
      if (pages > 1) {
        pager.classList.remove("d-none");
        if (pInfo) pInfo.textContent = (start + 1) + "–" + Math.min(start + _s.pageSize, total) + " of " + total;
        if (pPrev) pPrev.disabled = _s.page <= 1;
        if (pNext) pNext.disabled = _s.page >= pages;
      } else {
        pager.classList.add("d-none");
      }
    }
  }

  /* ─── Run history mode ──────────────────────────────────────── */
  function renderHistory(runsList) {
    var tbody = el("fleet-db-audit-runs");
    var cnt   = el("fleet-db-audit-runs-count");
    if (!tbody) return;
    if (!runsList || !runsList.length) {
      tbody.innerHTML = '<tr><td colspan="8" class="text-body-secondary small">No run history available.</td></tr>';
      if (cnt) cnt.textContent = "0 runs";
      return;
    }
    if (cnt) cnt.textContent = runsList.length + " run" + (runsList.length !== 1 ? "s" : "");
    /* runs are _run_public objects: summary.coverage_bp, summary.p0, summary.p1 etc. */
    tbody.innerHTML = runsList.map(function (r) {
      var s = r.summary || {};
      var canCancel = r.state === "running" || r.state === "pending";
      return "<tr>"
        + "<td>" + stateChip(r.state) + "</td>"
        + "<td class=\"fleet-mono small\">" + (s.coverage_bp != null ? s.coverage_bp + " bp" : "—") + "</td>"
        + "<td class=\"text-danger\">"  + (s.p0 != null ? s.p0 : "—") + "</td>"
        + "<td class=\"text-warning\">" + (s.p1 != null ? s.p1 : "—") + "</td>"
        + "<td>" + (s.finding_count != null ? s.finding_count : (s.findings != null ? s.findings : "—")) + "</td>"
        + "<td class=\"small\">" + esc(fmtTs(r.created)) + "</td>"
        + "<td class=\"small\">" + esc(fmtDur(r.created, r.updated)) + "</td>"
        + "<td>"
        + (canCancel
            ? '<button class="btn btn-xs btn-outline-danger btn-sm py-0 px-1" data-cancel-run="' + esc(r.id) + '">Cancel</button>'
            : "")
        + "</td>"
        + "</tr>";
    }).join("");
  }

  /* ─── Catalog mode ──────────────────────────────────────────── */
  function renderCatalog(catalog, profileFilter) {
    var tbody    = el("fleet-db-audit-catalog-body");
    var filtersEl = el("fleet-db-audit-catalog-filters");
    var cntEl    = el("fleet-db-audit-catalog-count");
    if (!tbody || !catalog) return;

    /* build profile list */
    var profiles = ["all"];
    catalog.forEach(function (c) {
      if (c.profile && profiles.indexOf(c.profile) === -1) profiles.push(c.profile);
    });

    if (filtersEl && !filtersEl.dataset.built) {
      filtersEl.dataset.built = "1";
      filtersEl.innerHTML = profiles.map(function (p) {
        return '<button type="button" class="btn btn-sm '
          + (p === "all" ? "btn-secondary" : "btn-outline-secondary")
          + '" data-catalog-profile="' + esc(p) + '">' + esc(p) + "</button>";
      }).join("");
    }

    var rows = catalog.filter(function (c) {
      return profileFilter === "all" || !profileFilter || c.profile === profileFilter;
    });

    if (cntEl) cntEl.textContent = rows.length + " rule" + (rows.length !== 1 ? "s" : "") + " · read-only";

    tbody.innerHTML = rows.map(function (c) {
      return "<tr>"
        + "<td>" + levelBadge(c.level) + "</td>"
        + "<td><span class=\"badge text-bg-secondary fleet-mono\" style=\"font-size:.65rem\">" + esc(c.profile || "—") + "</span></td>"
        + "<td class=\"fleet-mono small\">" + esc(c.id || c.rule_id || "—") + "</td>"
        + "<td class=\"small\">"  + esc(c.source || "—")    + "</td>"
        + "<td class=\"small\">"  + esc(c.metric || "—")    + "</td>"
        + "<td class=\"small fleet-mono\">" + esc(c.predicate || "—") + "</td>"
        + "<td class=\"small text-body-secondary\">" + esc(c.proposal || c.remediation || "") + "</td>"
        + "</tr>";
    }).join("");
  }

  /* ─── Finding drawer ────────────────────────────────────────── */
  function openDrawer(findingId) {
    var drawerEl = el("fleet-db-audit-drawer");
    var bodyEl   = el("fleet-db-audit-drawer-body");
    var lbl      = el("fleet-db-audit-drawer-label");
    if (!drawerEl || !bodyEl) return;

    /* find result in current results */
    var r = null;
    var parts = (findingId || "").split(":");
    var ruleId  = parts[0] || "";
    var subject = parts.slice(1).join(":");
    (_s.results || []).forEach(function (x) {
      if (x.rule === ruleId && x.subject === subject) r = x;
    });

    if (lbl) lbl.textContent = findingId || "Finding detail";

    if (!r) {
      bodyEl.innerHTML = '<p class="text-body-secondary">Finding not found in current run results.</p>';
    } else {
      var dispositionHistory = r.dispositions || [];
      bodyEl.innerHTML =
        "<dl class=\"row small mb-3\">"
        + "<dt class=\"col-sm-4\">Rule</dt><dd class=\"col-sm-8 fleet-mono\">" + esc(r.rule) + "</dd>"
        + "<dt class=\"col-sm-4\">Subject</dt><dd class=\"col-sm-8 fleet-mono\">" + esc(r.subject || "—") + "</dd>"
        + "<dt class=\"col-sm-4\">Level</dt><dd class=\"col-sm-8\">" + levelBadge(r.level) + "</dd>"
        + "<dt class=\"col-sm-4\">Status</dt><dd class=\"col-sm-8\">" + statusChip(r.status) + "</dd>"
        + (r.schema_version ? "<dt class=\"col-sm-4\">Schema</dt><dd class=\"col-sm-8 fleet-mono\">" + esc(versionLabel(r.schema_version)) + "</dd>" : "")
        + (r.reason ? "<dt class=\"col-sm-4\">Reason</dt><dd class=\"col-sm-8\">" + esc(String(r.reason).replace(/_/g, " ")) + "</dd>" : "")
        + (r.value  != null ? "<dt class=\"col-sm-4\">Value</dt><dd class=\"col-sm-8 fleet-mono\">" + esc(r.value) + "</dd>" : "")
        + (r.predicate ? "<dt class=\"col-sm-4\">Predicate</dt><dd class=\"col-sm-8 fleet-mono\">" + esc(r.predicate) + "</dd>" : "")
        + (r.proposal ? "<dt class=\"col-sm-4\">Proposal</dt><dd class=\"col-sm-8\">" + esc(r.proposal) + "</dd>" : "")
        + (r.source   ? "<dt class=\"col-sm-4\">Source</dt><dd class=\"col-sm-8\">" + esc(r.source) + "</dd>" : "")
        + "</dl>"

        + objectsHtml(r)
        + (reviewable(r) ? '<h6 class="small fw-semibold">AI opinion</h6><div id="fleet-db-drawer-ai" class="border rounded p-2 mb-3" data-for="' + esc(findingId) + '">Loading…</div>' : "")

        /* receipts section */
        + (r.receipts && r.receipts.length
            ? "<h6 class=\"small fw-semibold\">Evidence receipts</h6><ul class=\"list-unstyled small mb-3\">"
              + r.receipts.map(function (x) {
                  return "<li class=\"mb-1\"><code class=\"small\">" + esc(JSON.stringify(x)) + "</code></li>";
                }).join("")
              + "</ul>"
            : "")

        /* disposition history */
        + (dispositionHistory.length
            ? "<h6 class=\"small fw-semibold\">Disposition history</h6><ul class=\"list-unstyled small mb-3\">"
              + dispositionHistory.map(function (d) {
                  return "<li class=\"mb-1\"><span class=\"badge text-bg-secondary\">" + esc(d.decision) + "</span>"
                    + " <span class=\"text-body-secondary\">" + esc(fmtTs(d.created)) + "</span>"
                    + (d.reason ? " — " + esc(d.reason) : "")
                    + "</li>";
                }).join("")
              + "</ul>"
            : "")

        /* disposition form */
        + (r.status !== "FINDING" ? "" : '<h6 class="small fw-semibold">Record a decision</h6><p class="text-body-secondary mb-2">It holds until the schema version or the value changes.</p>'
        + '<div id="fleet-db-drawer-disp-status" class="alert alert-success small d-none mb-2">Saved.</div>'
        + '<select class="form-select form-select-sm mb-2" id="fleet-db-drawer-decision">'
        + '<option value="">— choose —</option>'
        + '<option value="reviewed">Reviewed</option>'
        + '<option value="accepted_risk">Accept the risk</option>'
        + '<option value="open">Keep open</option>'
        + "</select>"
        + '<textarea class="form-control form-control-sm mb-2" id="fleet-db-drawer-reason" rows="2" placeholder="Reason (required)" aria-label="Reason"></textarea>'
        + '<button type="button" class="btn btn-sm btn-primary" id="fleet-db-drawer-disp-submit" data-finding-id="' + esc(findingId) + '">Save decision</button>');
      if (reviewable(r)) {
        if (_s.ai) renderDrawerAi();
        else loadAi().catch(function (e) { var b = el("fleet-db-drawer-ai"); if (b) b.textContent = "Could not load: " + e.message; });
      }
    }

    /* show offcanvas */
    var oc = bootstrap.Offcanvas.getOrCreateInstance(drawerEl);
    oc.show();
  }

  function submitDisposition(findingId) {
    var decision = el("fleet-db-drawer-decision");
    var reason   = el("fleet-db-drawer-reason");
    var status   = el("fleet-db-drawer-disp-status");
    var btn      = el("fleet-db-drawer-disp-submit");
    if (!decision || !decision.value) {
      if (decision) decision.classList.add("is-invalid");
      return;
    }
    decision.classList.remove("is-invalid");
    var noReason = !reason.value.trim();
    reason.classList.toggle("is-invalid", noReason);
    if (noReason) return;
    if (btn) btn.disabled = true;
    apiFetch("/v1/admin/db-audits/findings/" + encodeURIComponent(findingId) + "/disposition", {
      method: "POST",
      body: JSON.stringify({ decision: decision.value, reason: reason ? reason.value : "" })
    }).then(function () {
      if (status) { status.textContent = "Decision saved."; status.classList.replace("alert-danger", "alert-success"); status.classList.remove("d-none"); }
      if (btn) btn.disabled = false;
    }).catch(function (e) {
      if (status) { status.textContent = "Error: " + e.message; status.classList.replace("alert-success", "alert-danger"); status.classList.remove("d-none"); }
      if (btn) btn.disabled = false;
    });
  }

  /* ─── Export ────────────────────────────────────────────────── */
  function doExport(fmt) {
    if (fmt === "json") {
      /* fetch raw export from API */
      var run = runPublic();
      if (!run.id) { showError("No run loaded to export."); return; }
      apiFetch("/v1/admin/db-audits/runs/" + encodeURIComponent(run.id) + "/export")
        .then(function (d) { downloadBlob(JSON.stringify(d, null, 2), "audit-" + run.id + ".json", "application/json"); })
        .catch(function (e) { showError("Export failed: " + e.message); });
      return;
    }
    var rows = filteredResults();
    if (!rows.length) { showError("No findings to export."); return; }
    if (fmt === "csv") {
      var header = ["level", "status", "rule", "subject", "schema_version", "schema_fingerprint", "value", "proposal"];
      var lines = [header.join(",")].concat(rows.map(function (r) {
        return [r.level, r.status, r.rule, r.subject, (r.schema_version || {}).seq, (r.schema_version || {}).fingerprint, r.value, r.proposal]
          .map(function (v) { return '"' + String(v == null ? "" : v).replace(/"/g, '""') + '"'; }).join(",");
      }));
      downloadBlob(lines.join("\n"), "audit-findings.csv", "text/csv");
    } else if (fmt === "markdown") {
      var run = runPublic();
      var lines2 = ["# DB Audit Report"];
      if (run.id) {
        lines2.push("", "**Run ID:** `" + run.id + "`");
        lines2.push("**Started:** " + fmtTs(run.created));
        lines2.push("**State:** " + run.state);
        if ((run.summary || {}).coverage_bp != null) lines2.push("**Coverage:** " + run.summary.coverage_bp + " bp");
      }
      lines2.push("", "## Findings (" + rows.length + ")", "");
      lines2.push("| Level | Status | Rule | Subject | Schema | Value | Proposal |");
      lines2.push("|---|---|---|---|---|---|---|");
      rows.forEach(function (r) {
        lines2.push("| " + [r.level, r.status, r.rule, r.subject, r.schema_version ? versionLabel(r.schema_version) : "", r.value, r.proposal]
          .map(function (v) { return String(v == null ? "" : v).replace(/\|/g, "\\|"); }).join(" | ") + " |");
      });
      downloadBlob(lines2.join("\n"), "audit-report.md", "text/markdown");
    }
  }

  function downloadBlob(content, filename, mime) {
    var blob = new Blob([content], { type: mime });
    var url  = URL.createObjectURL(blob);
    var a    = document.createElement("a");
    a.href = url; a.download = filename; a.style.display = "none";
    document.body.appendChild(a); a.click();
    setTimeout(function () { document.body.removeChild(a); URL.revokeObjectURL(url); }, 1000);
  }

  /* ─── Mode switching ────────────────────────────────────────── */
  function setMode(mode) {
    _s.mode = mode;
    /* mode sections — map mode name → element id suffix */
    ["latest", "history", "schema", "catalog", "ai", "targets"].forEach(function (m) {
      var suffix = m === "targets" ? "targets-view" : m;
      var s = el("fleet-db-audit-" + suffix);
      if (s) s.classList.toggle("d-none", m !== mode);
    });
    /* mode bar buttons */
    var bar = el("fleet-db-audit-mode-bar");
    if (bar) {
      bar.querySelectorAll("[data-db-mode]").forEach(function (btn) {
        btn.classList.toggle("active",                btn.dataset.dbMode === mode);
        btn.classList.toggle("btn-secondary",         btn.dataset.dbMode === mode);
        btn.classList.toggle("btn-outline-secondary", btn.dataset.dbMode !== mode);
      });
    }
    /* lazy-load / render on first visit */
    if (mode === "history" && !_s.runs)   { loadHistory(); }
    if (mode === "catalog" && !_s.catalog) { loadCatalog(); }
    if (mode === "ai")       { renderAi(); loadAi().catch(function (e) { showError("Could not load AI review: " + e.message); }); }
    if (mode === "targets")  { renderTargetsFull(_s.targets); }
    if (mode === "schema")   { renderSchema(_s.results, _s.overview); }
  }

  /* ─── Lazy loaders ──────────────────────────────────────────── */
  function loadHistory() {
    apiFetch("/v1/admin/db-audits?include=runs")
      .then(function (d) {
        _s.runs = d.runs_list || [];
        renderHistory(_s.runs);
      })
      .catch(function (e) { showError("Could not load run history: " + e.message); });
  }

  function loadCatalog() {
    apiFetch("/v1/admin/db-audits?include=catalog")
      .then(function (d) {
        _s.catalog = (d.catalog || {}).rules || [];
        renderCatalog(_s.catalog, _s.catalogFilter);
      })
      .catch(function (e) { showError("Could not load catalog: " + e.message); });
  }

  /* ─── Main refresh ──────────────────────────────────────────── */
  function refresh(silent) {
    if (!silent) { showSkeleton(); setSpinner(true); showError(null); }

    apiFetch("/v1/admin/db-audits?include=targets")
      .then(function (d) {
        _s.overview = d;
        _s.targets  = d.targets_list || [];

        /*
         * d.latest_run is a _run_public object: {id, state, summary, created, ...}
         * NOT a plain string ID. Extract it here for clarity.
         */
        var latestRun = (d.latest_run && typeof d.latest_run === "object") ? d.latest_run
                      : null;

        /* Stage 1 — render overview + targets immediately */
        renderMetrics(d, latestRun);
        renderMap(_s.targets, _s.results || []);
        renderPeers(null);

        /* Show/hide empty CTA */
        var emptyEl = el("fleet-db-audit-empty");
        if (emptyEl) emptyEl.classList.toggle("d-none", !!latestRun);

        if (!latestRun || !latestRun.id) {
          setSpinner(false);
          renderIssues([]);
          renderFindings();
          renderRunMeta(null);
          return;
        }

        /* Stage 2 — fetch run detail for results + receipts */
        return apiFetch("/v1/admin/db-audits/runs/" + encodeURIComponent(latestRun.id))
          .then(function (detail) {
            /*
             * detail = {ok, run: _run_public, receipts: [...], results: [...]}
             * detail.run is the canonical run object; detail.results has the check rows.
             */
            var runObj    = detail.run || latestRun;
            var isNew     = runPublic().id !== runObj.id;
            _s.run        = detail;
            _s.results    = detail.results || [];
            _s.runningId  = (runObj.state === "running" || runObj.state === "pending") ? runObj.id : null;
            renderMetrics(d, runObj);
            renderMap(_s.targets, _s.results);
            renderIssues(_s.results);
            renderFindings();
            renderRunMeta(runObj);
            renderPeers(runObj);
            if (isNew) {
              _s.schemas = null;
              if (_s.mode === "schema") renderSchema(_s.results, _s.overview);
              renderAi();
            }
            setSpinner(false);
            /* poll while running */
            if (_s.runningId) {
              setTimeout(function () { refresh(true); }, 4000);
            }
          });
      })
      .catch(function (e) {
        showError("Could not load DB audit data: " + e.message);
        setSpinner(false);
      });
  }

  /* ─── Run actions ───────────────────────────────────────────── */
  function startRun() {
    var btn = el("fleet-db-audit-start");
    if (btn) btn.disabled = true;
    showError(null);
    apiFetch("/v1/admin/db-audits/runs", { method: "POST", body: "{}" })
      .then(function () { _s.runs = null; refresh(); if (btn) btn.disabled = false; })
      .catch(function (e) {
        showError("Could not start run: " + e.message);
        if (btn) btn.disabled = false;
      });
  }

  function cancelRun(runId) {
    apiFetch("/v1/admin/db-audits/runs/" + encodeURIComponent(runId) + "/cancel", { method: "POST", body: "{}" })
      .then(function () { _s.runningId = null; syncCancelBtn("done"); refresh(true); })
      .catch(function (e) { showError("Cancel failed: " + e.message); });
  }

  /* ─── Enrollment ────────────────────────────────────────────── */
  function enrollTarget() {
    var nameEl     = el("fleet-db-enroll-name");
    var profilesEl = el("fleet-db-enroll-profiles");
    var tagsEl     = el("fleet-db-enroll-tags");
    var errEl      = el("fleet-db-enroll-error");
    var submitBtn  = el("fleet-db-enroll-submit");
    if (!nameEl || !nameEl.value.trim()) {
      if (nameEl) nameEl.classList.add("is-invalid");
      return;
    }
    if (nameEl) nameEl.classList.remove("is-invalid");
    var payload = {
      name:     nameEl.value.trim(),
      profiles: profilesEl && profilesEl.value ? profilesEl.value.split(",").map(function(s){return s.trim();}).filter(Boolean) : [],
      tags:     tagsEl     && tagsEl.value     ? tagsEl.value.split(",").map(function(s){return s.trim();}).filter(Boolean)     : [],
    };
    if (submitBtn) submitBtn.disabled = true;
    if (errEl)    errEl.classList.add("d-none");
    apiFetch("/v1/admin/db-audits/targets", { method: "POST", body: JSON.stringify(payload) })
      .then(function () {
        var modal = bootstrap.Modal.getInstance(el("fleet-db-audit-enroll-modal"));
        if (modal) modal.hide();
        if (submitBtn) submitBtn.disabled = false;
        /* reset form */
        if (nameEl)     nameEl.value = "";
        if (profilesEl) profilesEl.value = "";
        if (tagsEl)     tagsEl.value = "";
        /* refresh targets */
        apiFetch("/v1/admin/db-audits?include=targets")
          .then(function (d) {
            _s.targets = d.targets_list || [];
            renderTargetsFull(_s.targets);
            renderMap(_s.targets, _s.results);
          });
      })
      .catch(function (e) {
        if (errEl) { errEl.textContent = e.message; errEl.classList.remove("d-none"); }
        if (submitBtn) submitBtn.disabled = false;
      });
  }

  /* ─── Filter sync helpers ────────────────────────────────────── */
  function syncFilterButtons(groupId, activeValue) {
    var g = el(groupId);
    if (!g) return;
    g.querySelectorAll("[data-filter-status],[data-filter-level]").forEach(function (btn) {
      var val = btn.dataset.filterStatus || btn.dataset.filterLevel;
      btn.classList.toggle("active",                val === activeValue);
      btn.classList.toggle("btn-secondary",         val === activeValue);
      btn.classList.toggle("btn-outline-secondary", val !== activeValue);
    });
  }

  /* ─── Event binding ──────────────────────────────────────────── */
  function bind() {
    var pane = el("fleet-tab-db-audits");
    if (!pane) return;

    /* Refresh */
    pane.addEventListener("click", function (e) {
      var t = e.target;

      /* mode bar */
      if (t.dataset.dbMode) {
        setMode(t.dataset.dbMode);
        return;
      }

      /* AI review */
      if (t.dataset.aiPref) { saveAi({ preference: t.dataset.aiPref }); return; }
      if (t.dataset.aiClear != null) { saveAi({ api_key: "" }); return; }
      if (t.dataset.aiAsk || t.dataset.aiAll != null) {
        var asked = t.dataset.aiAsk ? [findResult(t.dataset.aiAsk)]
          : (_s.results || []).filter(function (r) { var v = reviewable(r) && reviewFor(r); return reviewable(r) && (!v || v.state === "failed"); });
        t.disabled = true;
        askAi(asked, !!t.dataset.aiAsk && !!reviewFor(asked[0])).catch(function (e) {
          t.disabled = false;
          showError("Could not start the review: " + aiError(e.message));
        });
        return;
      }

      /* Refresh button */
      if (t.id === "fleet-db-audit-refresh") { refresh(); return; }

      /* Run audit */
      if (t.id === "fleet-db-audit-start" || t.id === "fleet-db-audit-start-cta") { startRun(); return; }

      /* Cancel run */
      if (t.id === "fleet-db-audit-cancel") {
        if (_s.runningId) cancelRun(_s.runningId);
        return;
      }
      if (t.dataset.cancelRun) { cancelRun(t.dataset.cancelRun); return; }

      /* export dropdown items */
      if (t.dataset.exportFmt) { doExport(t.dataset.exportFmt); return; }

      /* drawer disposition submit */
      if (t.id === "fleet-db-drawer-disp-submit") {
        submitDisposition(t.dataset.findingId);
        return;
      }

      /* finding row → open drawer */
      var row = t.closest("[data-finding-id]");
      if (row && row.dataset.findingId) {
        openDrawer(row.dataset.findingId);
        return;
      }

      /* pagination */
      if (t.id === "fleet-db-audit-pager-prev") {
        _s.page = Math.max(1, _s.page - 1); renderFindings(); return;
      }
      if (t.id === "fleet-db-audit-pager-next") {
        _s.page++; renderFindings(); return;
      }

      /* findings filter — status */
      if (t.dataset.filterStatus) {
        _s.filterStatus = t.dataset.filterStatus;
        _s.page = 1;
        syncFilterButtons("fleet-db-audit-filter-status", _s.filterStatus);
        renderFindings();
        return;
      }
      /* findings filter — level */
      if (t.dataset.filterLevel) {
        _s.filterLevel = t.dataset.filterLevel;
        _s.page = 1;
        syncFilterButtons("fleet-db-audit-filter-level", _s.filterLevel);
        renderFindings();
        return;
      }

      /* catalog profile filter */
      if (t.dataset.catalogProfile) {
        _s.catalogFilter = t.dataset.catalogProfile;
        /* sync catalog filter buttons */
        var cf = el("fleet-db-audit-catalog-filters");
        if (cf) cf.querySelectorAll("[data-catalog-profile]").forEach(function (b) {
          var v = b.dataset.catalogProfile;
          b.classList.toggle("active",                v === _s.catalogFilter);
          b.classList.toggle("btn-secondary",         v === _s.catalogFilter);
          b.classList.toggle("btn-outline-secondary", v !== _s.catalogFilter);
        });
        renderCatalog(_s.catalog, _s.catalogFilter);
        return;
      }

      /* schema sidebar subject button */
      var schemaSubjBtn = t.closest("[data-schema-subject]");
      if (schemaSubjBtn && schemaSubjBtn.classList.contains("fleet-db-schema-subject")) {
        selectSchemaSubject(schemaSubjBtn.dataset.schemaSubject);
        return;
      }
      /* schema canvas rule node → detail modal (handled inline in renderSubjectDetail, but fallback) */
      var schemaRuleNode = t.closest("[data-schema-rule-idx]");
      if (schemaRuleNode && schemaRuleNode.dataset.schemaRuleIdx) {
        /* handled by renderSubjectDetail addEventListener, so no-op here */
        return;
      }

      /* enrollment submit */
      if (t.id === "fleet-db-enroll-submit") { enrollTarget(); return; }
    });
  }

  document.addEventListener("submit", function (e) {
    if (e.target.id !== "fleet-db-ai-key-form") return;
    e.preventDefault();
    var input = el("fleet-db-ai-key"), key = input.value.trim();
    input.value = "";
    input.blur();
    if (key) saveAi({ api_key: key });
  });

  /* ─── Activation hook ───────────────────────────────────────── */
  function onActivate() {
    if (_s.loaded) {
      /* soft refresh when re-entering page */
      refresh(true);
      return;
    }
    _s.loaded = true;
    bind();
    refresh();
  }

  /* ─── Public surface ─────────────────────────────────────────── */
  window.dbAudits = { onActivate: onActivate, refresh: refresh };

})();
