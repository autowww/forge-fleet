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

  function fmtRows(n) {
    n = Number(n) || 0;
    if (n >= 1000000000) return (n / 1000000000).toFixed(1) + "B rows";
    if (n >= 1000000)    return (n / 1000000).toFixed(1) + "M rows";
    if (n >= 1000)       return (n / 1000).toFixed(1) + "k rows";
    return n + " rows";
  }

  /* Render interactive ER / Table Relationship Flowchart for a DB's schema */
  function renderTableFlowchart(schema, scopeMode) {
    var tables = (schema && schema.tables) || [];
    var fks    = (schema && schema.fks)    || [];
    if (!tables.length) {
      return '<p class="small text-body-secondary mb-2">No table schema in this run yet. Click <strong>Run cluster audit</strong> to collect tables, columns, and FK relationships.</p>';
    }

    var byKey = {};
    tables.forEach(function (t) { byKey[t.schema + "." + t.table] = t; });

    var degree = {};
    var fkFiltered = [];
    fks.forEach(function (e) {
      if (byKey[e.from] && byKey[e.to] && e.from !== e.to) {
        degree[e.from] = (degree[e.from] || 0) + 1;
        degree[e.to]   = (degree[e.to]   || 0) + 1;
        fkFiltered.push(e);
      }
    });

    var chosenKeys = [];
    if (scopeMode === "findings") {
      chosenKeys = tables
        .filter(function (t) { return t.findings && t.findings.length; })
        .slice(0, 24)
        .map(function (t) { return t.schema + "." + t.table; });
    } else if (scopeMode === "largest") {
      chosenKeys = tables.slice(0, 18).map(function (t) { return t.schema + "." + t.table; });
    } else {
      /* default: connected hub tables */
      var connectedKeys = Object.keys(degree).sort(function (a, b) {
        return (degree[b] - degree[a]) || ((byKey[b].bytes || 0) - (byKey[a].bytes || 0));
      });
      chosenKeys = connectedKeys.slice(0, 20);
      if (chosenKeys.length < 12) {
        tables.forEach(function (t) {
          var k = t.schema + "." + t.table;
          if (chosenKeys.length < 16 && chosenKeys.indexOf(k) < 0) chosenKeys.push(k);
        });
      }
    }
    var chosenSet = {};
    chosenKeys.forEach(function (k) { chosenSet[k] = true; });

    var inDeg = {}, outDeg = {};
    chosenKeys.forEach(function (k) { inDeg[k] = 0; outDeg[k] = 0; });
    var visibleEdges = fkFiltered.filter(function (e) { return chosenSet[e.from] && chosenSet[e.to]; });
    visibleEdges.forEach(function (e) {
      outDeg[e.from] = (outDeg[e.from] || 0) + 1;
      inDeg[e.to]    = (inDeg[e.to]    || 0) + 1;
    });

    var tiers = [[], [], []]; /* 0: referenced parents, 1: bridges/hubs, 2: children/leaves */
    chosenKeys.forEach(function (k) {
      if (inDeg[k] > 0 && outDeg[k] === 0) tiers[0].push(k);
      else if (inDeg[k] > 0 && outDeg[k] > 0) tiers[1].push(k);
      else tiers[2].push(k);
    });
    var nonEmptyTiers = tiers.filter(function (t) { return t.length > 0; });

    /* Wider ER cards with generous vertical spacing so edge labels are readable */
    var MAX_PER_ROW = 5, NODE_W = 216, NODE_H = 112, H_GAP = 26, V_GAP = 64, PAD = 20;
    var positions = {};
    var curY = PAD;
    var maxW = 640;
    nonEmptyTiers.forEach(function (tier) {
      for (var start = 0; start < tier.length; start += MAX_PER_ROW) {
        var row = tier.slice(start, start + MAX_PER_ROW);
        var rowW = row.length * (NODE_W + H_GAP) - H_GAP + PAD * 2;
        if (rowW > maxW) maxW = rowW;
        row.forEach(function (k, idx) {
          positions[k] = { x: PAD + idx * (NODE_W + H_GAP), y: curY };
        });
        curY += NODE_H + V_GAP;
      }
    });
    var canvasH = Math.max(150, curY - V_GAP + PAD);

    /* SVG bezier FK edges + cardinality badges */
    var svgParts = visibleEdges.map(function (e, idx) {
      var fp = positions[e.from], tp = positions[e.to];
      if (!fp || !tp) return "";
      var x1 = fp.x + NODE_W / 2, y1 = fp.y + (fp.y > tp.y ? 0 : NODE_H);
      var x2 = tp.x + NODE_W / 2, y2 = tp.y + (tp.y > fp.y ? 0 : NODE_H);
      var midX = Math.round((x1 + x2) / 2);
      var midY = Math.round((y1 + y2) / 2);
      var card = e.card || "1:N";
      var colMap = (e.from_cols && e.from_cols.length)
        ? e.from_cols.join(",") + " → " + (e.to_cols || []).join(",")
        : e.name;
      var cardColor = card === "1:1" ? "#0d6efd" : card === "M:N" ? "#6f42c1" : "#6c757d";
      return '<g class="fleet-er-edge" data-from="' + esc(e.from) + '" data-to="' + esc(e.to) + '">'
        + '<path d="M' + x1 + ',' + y1 + ' C' + x1 + ',' + midY + ' ' + x2 + ',' + midY + ' ' + x2 + ',' + y2 + '"'
        + ' stroke="' + cardColor + '" stroke-opacity="0.45" stroke-width="1.5" fill="none">'
        + '<title>' + esc(e.from + " → " + e.to + " (" + card + ") " + colMap) + '</title></path>'
        + '<circle cx="' + x2 + '" cy="' + y2 + '" r="3.2" fill="' + cardColor + '" opacity="0.7"/>'
        + '<rect x="' + (midX - 15) + '" y="' + (midY - 9) + '" width="30" height="17" rx="4" fill="var(--bs-body-bg)" stroke="' + cardColor + '" stroke-width="1" opacity="0.85"/>'
        + '<text x="' + midX + '" y="' + (midY + 3) + '" text-anchor="middle" font-size="9.5" font-weight="700" fill="' + cardColor + '">' + esc(card) + '</text>'
        + '</g>';
    }).join("");

    /* ER table cards */
    var nodesHtml = chosenKeys.map(function (k) {
      var t = byKey[k];
      var pos = positions[k];
      if (!t || !pos) return "";
      var rag = tableRag(t);
      var fCount = (t.findings || []).length;
      var pkCols = t.pk || [];
      var fkCols = (t.fk_cols || []).filter(function (c) { return pkCols.indexOf(c) < 0; });
      var keyLines = [];
      if (pkCols.length) {
        keyLines.push('<span class="badge text-bg-warning text-dark me-1" style="font-size:0.62rem">PK</span><span class="fleet-mono">' + esc(pkCols.slice(0, 2).join(", ")) + (pkCols.length > 2 ? "…" : "") + '</span>');
      }
      if (fkCols.length) {
        keyLines.push('<span class="badge text-bg-info text-dark me-1" style="font-size:0.62rem">FK</span><span class="fleet-mono">' + esc(fkCols.slice(0, 2).join(", ")) + (fkCols.length > 2 ? " +" + (fkCols.length - 2) : "") + '</span>');
      }
      var keysHtml = keyLines.length
        ? '<div class="small text-truncate mt-1" style="font-size:0.68rem;line-height:1.35">' + keyLines.join('<br>') + '</div>'
        : '<div class="small text-body-secondary mt-1" style="font-size:0.68rem">' + (t.cols || []).length + ' cols · no keys</div>';

      var badgeHtml = fCount
        ? levelBadge(worstFindingLevel(t.findings)) + '<span class="small ms-1">' + fCount + '</span>'
        : '<span class="fleet-db-status fleet-db-status--pass">ok</span>';

      var schemaPrefix = t.schema !== "public" ? esc(t.schema) + "." : "";
      var statsText = fmtRows(t.live_estimate) + " · " + fmtBytes(t.bytes) + (t.partitions ? " · " + t.partitions + "p" : "");

      return '<button type="button" class="fleet-db-schema-node fleet-db-schema-node--' + rag + ' fleet-er-node"'
        + ' data-schema-table="' + esc(k) + '"'
        + ' style="left:' + pos.x + 'px;top:' + pos.y + 'px;width:' + NODE_W + 'px;min-height:' + NODE_H + 'px;transition:opacity 0.12s,box-shadow 0.12s"'
        + ' title="' + esc(k) + ' — click for findings, columns & FKs">'
        + '<div class="d-flex align-items-center justify-content-between gap-1 w-100">'
        +   '<span class="fleet-db-schema-node__label text-truncate" style="word-break:normal;max-width:140px">' + schemaPrefix + esc(t.table) + '</span>'
        +   '<span class="flex-shrink-0">' + badgeHtml + '</span>'
        + '</div>'
        + '<div class="fleet-db-schema-node__sub text-truncate">' + esc(statsText) + '</div>'
        + keysHtml
        + '</button>';
    }).join("");

    var caption = "Showing " + chosenKeys.length + " of " + tables.length + " tables"
      + (visibleEdges.length ? " · " + visibleEdges.length + " FK links (hover a table to highlight its links, click for details)" : " · no FK links in this subset");

    return '<div class="d-flex flex-wrap align-items-center gap-2 mb-2">'
      + '<div class="btn-group btn-group-sm" id="fleet-db-er-scope" role="group">'
      + '<button type="button" class="btn ' + (scopeMode === "connected" || !scopeMode ? "btn-secondary active" : "btn-outline-secondary") + '" data-er-scope="connected">Connected</button>'
      + '<button type="button" class="btn ' + (scopeMode === "largest" ? "btn-secondary active" : "btn-outline-secondary") + '" data-er-scope="largest">Largest</button>'
      + '<button type="button" class="btn ' + (scopeMode === "findings" ? "btn-secondary active" : "btn-outline-secondary") + '" data-er-scope="findings">With findings</button>'
      + '</div>'
      + '<div class="btn-group btn-group-sm ms-auto" id="fleet-db-er-zoom" role="group">'
      + '<button type="button" class="btn btn-outline-secondary" data-er-zoom="-0.15" title="Zoom out">−</button>'
      + '<button type="button" class="btn btn-outline-secondary" data-er-zoom="reset" id="fleet-db-er-zoom-lbl">100%</button>'
      + '<button type="button" class="btn btn-outline-secondary" data-er-zoom="0.15" title="Zoom in">+</button>'
      + '</div>'
      + '<span class="small text-body-secondary ms-2"><span class="badge text-bg-light border">1:1</span> <span class="badge text-bg-light border">1:N</span> <span class="badge text-bg-light border">M:N</span></span>'
      + '</div>'
      + '<div class="overflow-auto pb-2 border rounded p-2 bg-body-tertiary" id="fleet-db-er-viewport" style="max-height:520px">'
      + '<div class="fleet-db-schema-canvas" id="fleet-db-er-canvas" style="width:' + maxW + 'px;height:' + canvasH + 'px;transform-origin:top left">'
      + '<svg style="position:absolute;top:0;left:0;width:' + maxW + 'px;height:' + canvasH + 'px;pointer-events:none;overflow:visible" aria-hidden="true">'
      + svgParts + '</svg>'
      + nodesHtml
      + '</div></div>'
      + '<div class="small text-body-secondary mt-1 mb-3">' + esc(caption) + '</div>';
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
  function openTableModal(subjectId, tableKey, schema) {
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
      + '<span><strong>Est. rows:</strong> ' + esc(String(t.live_estimate || 0)) + "</span>"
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

    /* Relationships */
    if (outFks.length || inFks.length) {
      html += '<h6 class="small fw-semibold text-uppercase text-body-secondary mb-2">Relationships (' + (outFks.length + inFks.length) + ")</h6>";
      html += '<ul class="list-unstyled small mb-3">';
      outFks.forEach(function (e) {
        var cols = (e.from_cols && e.from_cols.length) ? " <code>" + esc(e.from_cols.join(",")) + " → " + esc((e.to_cols || []).join(",")) + "</code>" : "";
        html += '<li><span class="badge text-bg-light border me-1">' + esc(e.card || "1:N") + '</span> → <code>' + esc(e.to) + '</code>' + cols + ' <span class="text-body-secondary">(' + esc(e.name) + ")</span></li>";
      });
      inFks.forEach(function (e) {
        var cols = (e.from_cols && e.from_cols.length) ? " <code>" + esc(e.from_cols.join(",")) + " → " + esc((e.to_cols || []).join(",")) + "</code>" : "";
        html += '<li><span class="badge text-bg-light border me-1">' + esc(e.card || "1:N") + '</span> ← <code>' + esc(e.from) + '</code>' + cols + ' <span class="text-body-secondary">(' + esc(e.name) + ")</span></li>";
      });
      html += "</ul>";
    }

    /* Columns */
    var pkSet = {}; (t.pk || []).forEach(function (c) { pkSet[c] = true; });
    var fkSet = {}; (t.fk_cols || []).forEach(function (c) { fkSet[c] = true; });
    html += '<h6 class="small fw-semibold text-uppercase text-body-secondary mb-2">Columns (' + (t.cols || []).length + ")</h6>";
    if (t.cols && t.cols.length) {
      html += '<div class="table-responsive" style="max-height:240px"><table class="table table-sm mb-0 small">'
        + '<thead class="table-light"><tr><th>Column</th><th>Type</th></tr></thead><tbody>'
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
    var isDb    = !subjectId.startsWith("fleet.") && !subjectId.startsWith("node.") && !subjectId.startsWith("node:");

    /* header */
    var ragStr  = computeRAG(results);
    var ragDot  = '<span class="fleet-db-schema-subject__rag fleet-db-schema-subject__rag--' + ragStr + '"></span>';
    var metaParts = [tgt.adapter, tgt.cluster, tgt.node].filter(Boolean);
    if (schema) {
      metaParts.push(schema.table_count + " tables");
      metaParts.push(fmtBytes(schema.total_bytes));
      if (schema.fk_count) metaParts.push(schema.fk_count + " FKs");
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
      html += '<h4 class="small fw-semibold text-body-secondary text-uppercase mb-2" style="letter-spacing:.05em;font-size:.7rem">Table schema &amp; relationships flowchart</h4>';
      html += '<div id="fleet-db-er-container">' + renderTableFlowchart(schema, "connected") + "</div>";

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

    /* Wire table node & table row clicks → table popup modal */
    function bindTableClicks(root) {
      root.querySelectorAll("[data-schema-table]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          openTableModal(subjectId, btn.dataset.schemaTable, schema);
        });
      });
    }
    bindTableClicks(detail);

    /* Wire ER flowchart interactive zoom, scope switcher, and hover-focus highlight */
    function wireErFlowchart() {
      var container = el("fleet-db-er-container");
      if (!container) return;
      var zoom = 1;
      var canvas = el("fleet-db-er-canvas");
      var zoomLbl = el("fleet-db-er-zoom-lbl");

      var zoomBar = el("fleet-db-er-zoom");
      if (zoomBar && canvas) {
        zoomBar.querySelectorAll("[data-er-zoom]").forEach(function (btn) {
          btn.addEventListener("click", function () {
            var v = btn.dataset.erZoom;
            if (v === "reset") zoom = 1;
            else zoom = Math.min(1.6, Math.max(0.5, zoom + parseFloat(v)));
            canvas.style.transform = "scale(" + zoom.toFixed(2) + ")";
            if (zoomLbl) zoomLbl.textContent = Math.round(zoom * 100) + "%";
          });
        });
      }

      var scopeBar = el("fleet-db-er-scope");
      if (scopeBar) {
        scopeBar.querySelectorAll("[data-er-scope]").forEach(function (btn) {
          btn.addEventListener("click", function () {
            container.innerHTML = renderTableFlowchart(schema, btn.dataset.erScope);
            bindTableClicks(container);
            wireErFlowchart();
          });
        });
      }

      /* Hover-highlight: dim unrelated nodes & edges, light up direct neighbors */
      var nodes = container.querySelectorAll(".fleet-er-node");
      var edges = container.querySelectorAll(".fleet-er-edge");
      function clearHighlight() {
        nodes.forEach(function (n) { n.style.opacity = ""; });
        edges.forEach(function (e) {
          e.style.opacity = "";
          var p = e.querySelector("path");
          if (p) { p.setAttribute("stroke-width", "1.5"); p.setAttribute("stroke-opacity", "0.45"); }
        });
      }
      nodes.forEach(function (node) {
        node.addEventListener("mouseenter", function () {
          var key = node.dataset.schemaTable;
          var neighbors = {};
          neighbors[key] = true;
          edges.forEach(function (e) {
            var hit = (e.dataset.from === key || e.dataset.to === key);
            if (hit) {
              neighbors[e.dataset.from] = true;
              neighbors[e.dataset.to]   = true;
              e.style.opacity = "1";
              var p = e.querySelector("path");
              if (p) { p.setAttribute("stroke-width", "2.4"); p.setAttribute("stroke-opacity", "0.95"); }
            } else {
              e.style.opacity = "0.08";
            }
          });
          nodes.forEach(function (n) {
            n.style.opacity = neighbors[n.dataset.schemaTable] ? "1" : "0.25";
          });
        });
        node.addEventListener("mouseleave", clearHighlight);
      });
    }
    wireErFlowchart();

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
        if (s === "fleet.cluster" || s.startsWith("fleet.")) return 2;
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
      var dbSubjects = subjects.filter(function(s) { return !s.startsWith("fleet.") && !s.startsWith("node.") && !s.startsWith("node:"); });
      metaEl.textContent = subjects.length + " subjects" + (dbSubjects.length ? " · " + dbSubjects.length + " databases" : "");
    }

    /* auto-select first DB subject */
    var firstDb = subjects.find(function(s) { return !s.startsWith("fleet.") && !s.startsWith("node.") && !s.startsWith("node:"); })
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
            + '<thead class="table-light"><tr><th>Level</th><th>Status</th><th>Rule</th><th>Value</th><th>Proposal</th></tr></thead>'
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
      tbody.innerHTML = '<tr><td colspan="6" class="text-body-secondary small">No findings match the current filter.</td></tr>';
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
        + (r.value  != null ? "<dt class=\"col-sm-4\">Value</dt><dd class=\"col-sm-8 fleet-mono\">" + esc(r.value) + "</dd>" : "")
        + (r.predicate ? "<dt class=\"col-sm-4\">Predicate</dt><dd class=\"col-sm-8 fleet-mono\">" + esc(r.predicate) + "</dd>" : "")
        + (r.proposal ? "<dt class=\"col-sm-4\">Proposal</dt><dd class=\"col-sm-8\">" + esc(r.proposal) + "</dd>" : "")
        + (r.source   ? "<dt class=\"col-sm-4\">Source</dt><dd class=\"col-sm-8\">" + esc(r.source) + "</dd>" : "")
        + "</dl>"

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
        + '<h6 class="small fw-semibold">Record disposition</h6>'
        + '<div id="fleet-db-drawer-disp-status" class="alert alert-success small d-none mb-2">Saved.</div>'
        + '<select class="form-select form-select-sm mb-2" id="fleet-db-drawer-decision">'
        + '<option value="">— choose —</option>'
        + '<option value="accepted_risk">accepted_risk</option>'
        + '<option value="false_positive">false_positive</option>'
        + '<option value="wont_fix">wont_fix</option>'
        + '<option value="fixed">fixed</option>'
        + "</select>"
        + '<textarea class="form-control form-control-sm mb-2" id="fleet-db-drawer-reason" rows="2" placeholder="Optional reason…"></textarea>'
        + '<button type="button" class="btn btn-sm btn-primary" id="fleet-db-drawer-disp-submit" data-finding-id="' + esc(findingId) + '">Save disposition</button>';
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
    if (decision) decision.classList.remove("is-invalid");
    if (btn) btn.disabled = true;
    apiFetch("/v1/admin/db-audits/findings/" + encodeURIComponent(findingId) + "/disposition", {
      method: "POST",
      body: JSON.stringify({ decision: decision.value, reason: reason ? reason.value : "" })
    }).then(function () {
      if (status) { status.textContent = "Disposition saved."; status.classList.remove("d-none"); }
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
      var run = _s.run;
      if (!run || !run.id) { showError("No run loaded to export."); return; }
      apiFetch("/v1/admin/db-audits/runs/" + encodeURIComponent(run.id) + "/export")
        .then(function (d) { downloadBlob(JSON.stringify(d, null, 2), "audit-" + run.id + ".json", "application/json"); })
        .catch(function (e) { showError("Export failed: " + e.message); });
      return;
    }
    var rows = filteredResults();
    if (!rows.length) { showError("No findings to export."); return; }
    if (fmt === "csv") {
      var header = ["level", "status", "rule", "subject", "value", "proposal"];
      var lines = [header.join(",")].concat(rows.map(function (r) {
        return [r.level, r.status, r.rule, r.subject, r.value, r.proposal]
          .map(function (v) { return '"' + String(v == null ? "" : v).replace(/"/g, '""') + '"'; }).join(",");
      }));
      downloadBlob(lines.join("\n"), "audit-findings.csv", "text/csv");
    } else if (fmt === "markdown") {
      var run = _s.run;
      var lines2 = ["# DB Audit Report"];
      if (run) {
        lines2.push("", "**Run ID:** `" + run.id + "`");
        lines2.push("**Started:** " + fmtTs(run.started_at || run.created_at));
        lines2.push("**State:** " + run.state);
        if (run.coverage_bp != null) lines2.push("**Coverage:** " + run.coverage_bp + " bp");
      }
      lines2.push("", "## Findings (" + rows.length + ")", "");
      lines2.push("| Level | Status | Rule | Subject | Value | Proposal |");
      lines2.push("|---|---|---|---|---|---|");
      rows.forEach(function (r) {
        lines2.push("| " + [r.level, r.status, r.rule, r.subject, r.value, r.proposal]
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
    ["latest", "history", "schema", "catalog", "targets"].forEach(function (m) {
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
        _s.catalog = d.catalog || [];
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
            _s.run        = detail;
            _s.results    = detail.results || [];
            _s.runningId  = (runObj.state === "running" || runObj.state === "pending") ? runObj.id : null;
            renderMetrics(d, runObj);
            renderMap(_s.targets, _s.results);
            renderIssues(_s.results);
            renderFindings();
            renderRunMeta(runObj);
            renderPeers(runObj);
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
      .then(function () { refresh(); })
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

      /* drawer disposition submit */
      if (t.id === "fleet-db-drawer-disp-submit") {
        submitDisposition(t.dataset.findingId);
        return;
      }

      /* enrollment submit */
      if (t.id === "fleet-db-enroll-submit") { enrollTarget(); return; }
    });
  }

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
