/* Fleet admin — Database audits tab. Read-only findings; no repair actions. */
(function () {
  "use strict";

  var LS = "forgeFleetAdminToken";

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

  function setText(id, value) {
    var el = document.getElementById(id);
    if (el) el.textContent = value;
  }

  function renderFindings(rows) {
    var body = document.getElementById("fleet-db-audit-findings");
    if (!body) return;
    if (!rows || !rows.length) {
      body.innerHTML = '<tr><td colspan="6" class="text-body-secondary">No open findings.</td></tr>';
      return;
    }
    body.innerHTML = rows
      .map(function (row) {
        return (
          "<tr><td>" +
          esc(row.level || "") +
          "</td><td class=\"fleet-mono\">" +
          esc(row.rule_id || row.rule || "") +
          "</td><td class=\"fleet-mono\">" +
          esc(row.subject || "") +
          "</td><td>" +
          esc(row.value == null ? "—" : row.value) +
          "</td><td>" +
          esc(row.predicate || "") +
          "</td><td>" +
          esc(row.proposal || row.status || "") +
          "</td></tr>"
        );
      })
      .join("");
  }

  function renderTargets(rows) {
    var el = document.getElementById("fleet-db-audit-targets");
    if (!el) return;
    if (!rows || !rows.length) {
      el.textContent = "No enrolled databases. Add a target before the first catalog run.";
      return;
    }
    el.innerHTML = rows
      .map(function (row) {
        return (
          "<div class=\"mb-1\"><span class=\"fleet-mono\">" +
          esc(row.id) +
          "</span> · " +
          esc(row.adapter) +
          " · " +
          esc(row.node || "local") +
          (row.peer_id ? " · peer " + esc(row.peer_id) : "") +
          "</div>"
        );
      })
      .join("");
  }

  function refresh() {
    var err = document.getElementById("fleet-db-audit-error");
    if (err) {
      err.classList.add("d-none");
      err.textContent = "";
    }
    Promise.all([
      api("/v1/admin/db-audits"),
      api("/v1/admin/db-audits/targets"),
      api("/v1/admin/db-audits/findings?status=open"),
    ])
      .then(function (parts) {
        var overview = parts[0] || {};
        var targets = parts[1] || {};
        var findings = parts[2] || {};
        var latest = overview.latest_run || {};
        var summary = latest.summary || {};
        setText("fleet-db-audit-coverage", summary.coverage_bp == null ? "—" : String(summary.coverage_bp));
        setText("fleet-db-audit-p0", String(overview.p0 || 0));
        setText("fleet-db-audit-p1", String(overview.p1 || 0));
        setText("fleet-db-audit-targets-count", String(overview.targets || 0));
        setText("fleet-db-audit-run-state", latest.state || "none");
        renderTargets(targets.targets || []);
        renderFindings(findings.findings || []);
      })
      .catch(function (ex) {
        if (err) {
          err.textContent = ex.message || String(ex);
          err.classList.remove("d-none");
        }
      });
  }

  function startRun() {
    api("/v1/admin/db-audits/runs", { method: "POST", body: { scope: "cluster" } })
      .then(function () {
        refresh();
      })
      .catch(function (ex) {
        var err = document.getElementById("fleet-db-audit-error");
        if (err) {
          err.textContent = ex.message || String(ex);
          err.classList.remove("d-none");
        }
      });
  }

  function exportLatest() {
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
        var err = document.getElementById("fleet-db-audit-error");
        if (err) {
          err.textContent = ex.message || String(ex);
          err.classList.remove("d-none");
        }
      });
  }

  function bind() {
    var start = document.getElementById("fleet-db-audit-start");
    var exp = document.getElementById("fleet-db-audit-export");
    var tab = document.getElementById("fleet-tab-db-audits-btn");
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
