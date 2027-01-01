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
  function makeTargetCard(t, resultsByTarget) {
    var res = resultsByTarget ? resultsByTarget[t.id] || [] : [];
    var findingCount  = res.filter(function (r) { return r.status === "FINDING"; }).length;
    var passCount     = res.filter(function (r) { return r.status === "PASS"; }).length;
    var modifier = t.status_hint || (findingCount > 0 ? "finding" : passCount > 0 ? "ok" : "unknown");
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
    (results || []).forEach(function (r) {
      var tid = r.target_id || r.target || "";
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
    /* mode sections */
    ["latest", "history", "catalog", "targets"].forEach(function (m) {
      var s = el("fleet-db-audit-" + (m === "targets" ? "targets-view" : m));
      if (s) s.classList.toggle("d-none", m !== mode);
    });
    /* mode bar buttons */
    var bar = el("fleet-db-audit-mode-bar");
    if (bar) {
      bar.querySelectorAll("[data-db-mode]").forEach(function (btn) {
        btn.classList.toggle("active",         btn.dataset.dbMode === mode);
        btn.classList.toggle("btn-secondary",  btn.dataset.dbMode === mode);
        btn.classList.toggle("btn-outline-secondary", btn.dataset.dbMode !== mode);
      });
    }
    /* lazy-load on first visit */
    if (mode === "history" && !_s.runs) { loadHistory(); }
    if (mode === "catalog" && !_s.catalog) { loadCatalog(); }
    if (mode === "targets") { renderTargetsFull(_s.targets); }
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
