/* Fleet console Operations, Jobs/Capacity wrappers, search, export. */
(function (root) {
  "use strict";

  var E = root.FleetConsoleEvidence;

  function operationsView(state) {
    var mode = state.viewMode || "Maintenance";
    var html = '<div class="fleet-console-toolbar"><div class="btn-group btn-group-sm">';
    ["Maintenance", "Connections", "Catalog", "Activity"].forEach(function (m) {
      html += '<button type="button" class="btn btn-outline-secondary' + (mode === m ? " active" : "") + '" data-console-mode="' + m + '">' + m + "</button>";
    });
    html += '</div><button type="button" class="btn btn-sm btn-outline-secondary" data-console-settings="1">Settings</button></div>';
    html += '<p class="small text-body-secondary">Live actions keep the existing typed confirm and login.forgedc.net step-up. Review the target before submitting.</p>';
    if (mode === "Connections") {
      html += '<section class="card border-secondary-subtle"><div class="card-body"><h2 class="h6">Remote peers</h2>';
      ((state.cluster && state.cluster.nodes) || []).forEach(function (node) {
        if (node.scope !== "peer") return;
        html += '<div class="d-flex flex-wrap justify-content-between gap-2 border-bottom py-2"><div><strong>' + E.esc(E.nodeLabel(node)) + "</strong>";
        html += '<div class="small text-body-secondary">' + E.esc((node.active_path || "public") + " · " + (E.reporting(node) ? "Reporting" : E.checkError(node, "capacity") || "No data")) + "</div></div>";
        html +=
          '<button type="button" class="btn btn-sm btn-outline-danger fleet-cluster-delete-host" data-peer-id="' +
          E.esc(node.peer_id || "") +
          '" data-node-label="' +
          E.esc(E.nodeLabel(node)) +
          '" data-local-url="' +
          E.esc(node.local_url || "") +
          '" data-public-url="' +
          E.esc(node.public_url || node.base_url || "") +
          '">Delete host</button></div>';
      });
      html += '<p class="small text-body-secondary mt-2 mb-0">Add or edit peers with Manage peers in the header.</p></div></section>';
      return html;
    }
    if (mode === "Catalog") {
      html += '<p class="small text-body-secondary">Installed apps and the catalog stay below.</p>';
      html += '<p class="small mt-2"><button type="button" class="btn btn-sm btn-outline-secondary" data-console-go="containers" data-console-mode-go="Types">Container types</button> ';
      html += '<button type="button" class="btn btn-sm btn-outline-secondary" data-console-go="containers" data-console-mode-go="Templates">Requirement templates</button></p>';
      return html;
    }
    if (mode === "Activity") {
      var rows = state.activity || [];
      html += '<section class="card border-secondary-subtle"><div class="card-body"><h2 class="h6">Session activity</h2>';
      if (!rows.length) html += '<p class="small text-body-secondary mb-0">Reviewed issues and completed actions appear here for this tab only.</p>';
      rows.forEach(function (row) {
        html += '<div class="small border-bottom py-2"><strong>' + E.esc(row.title) + '</strong><div class="text-body-secondary">' + E.esc(row.kind + " · " + row.time) + "</div></div>";
      });
      html += "</div></section>";
      return html;
    }
    html += '<div class="row g-3"><div class="col-lg-6"><section class="card border-secondary-subtle h-100"><div class="card-body"><h2 class="h6">Service operations</h2>';
    html += '<p class="small text-body-secondary">Start and stop from Services. Stop still asks for the service id, then step-up.</p>';
    html += '<button type="button" class="btn btn-sm btn-outline-secondary" data-console-go="services">Open managed services</button></div></section></div>';
    html += '<div class="col-lg-6"><section class="card border-secondary-subtle h-100"><div class="card-body"><h2 class="h6">Resource management</h2>';
    html += '<p class="small text-body-secondary">Safe cleanup dry-runs first, then asks for the host key.</p>';
    ((state.cluster && state.cluster.nodes) || []).forEach(function (node) {
      html +=
        '<button type="button" class="btn btn-sm btn-outline-secondary me-1 mb-1 fleet-cluster-cleanup" data-node-scope="' +
        E.esc(node.scope || "local") +
        '" data-peer-id="' +
        E.esc(node.peer_id || "") +
        '" data-node-label="' +
        E.esc(E.nodeLabel(node)) +
        '">Safe cleanup · ' +
        E.esc(E.nodeLabel(node)) +
        "</button>";
    });
    html += '<div class="mt-2"><button type="button" class="btn btn-sm btn-outline-secondary" data-console-go="capacity">Guardians and policy</button></div>';
    html += "</div></section></div></div>";
    return html;
  }

  function jobsIntro(state) {
    var bs = (state.snapshot && state.snapshot.jobs_by_status) || {};
    var total = 0;
    Object.keys(bs).forEach(function (k) {
      total += Number(bs[k]) || 0;
    });
    var page = ((state.snapshot && state.snapshot.jobs_recent) || []).length;
    var hist = state.snapshot && state.snapshot.jobs_recent_total != null ? state.snapshot.jobs_recent_total : total;
    return (
      '<div class="alert alert-secondary small">Local job history. Totals cover ' +
      E.esc(String(hist)) +
      " records. This page shows " +
      E.esc(String(page)) +
      " recent rows. Missing logs stay explicit in job details.</div>"
    );
  }

  function capacityIntro(state) {
    var nodes = (state.cluster && state.cluster.nodes) || [];
    var html = '<section class="card border-secondary-subtle mb-3"><div class="card-body"><h2 class="h6">Resource use</h2>';
    html += '<p class="small text-body-secondary">Failed nodes stay unknown and are excluded from totals.</p>';
    html += '<div class="table-responsive"><table class="table table-sm mb-0"><thead><tr><th>Node</th><th>CPU</th><th>Memory</th><th>GPU</th><th>Containers</th></tr></thead><tbody>';
    nodes.forEach(function (node) {
      var cap = E.capOf(node);
      var cons = E.containersOf(node);
      var gpu = cap && Array.isArray(cap.gpu) && cap.gpu.length ? cap.gpu.length + " device(s)" : cap ? "No metrics" : "Unknown";
      html +=
        "<tr><td>" +
        E.esc(E.nodeLabel(node)) +
        "</td><td>" +
        (cap ? E.esc(E.fmtPct((cap.cpu || {}).used_pct)) : '<span class="fleet-console-unknown">Unknown</span>') +
        "</td><td>" +
        (cap ? E.esc(E.fmtPct((cap.memory || {}).used_pct)) : '<span class="fleet-console-unknown">Unknown</span>') +
        "</td><td>" +
        E.esc(gpu) +
        "</td><td>" +
        (cons ? String(cons.length) : '<span class="fleet-console-unknown">Unknown</span>') +
        "</td></tr>";
    });
    html += "</tbody></table></div></div></section>";
    return html;
  }

  function searchHits(state, q) {
    var term = String(q || "").trim().toLowerCase();
    if (!term) return [];
    var hits = [];
    ((state.cluster && state.cluster.nodes) || []).forEach(function (node) {
      var label = E.nodeLabel(node);
      if (label.toLowerCase().indexOf(term) >= 0 || String(node.peer_id || "").toLowerCase().indexOf(term) >= 0) {
        hits.push({ label: label, go: "nodes", node: E.nodeKey(node) });
      }
    });
    E.flattenServices((state.cluster && state.cluster.nodes) || []).forEach(function (row) {
      var sid = String(row.svc.id || "");
      if (sid.toLowerCase().indexOf(term) >= 0 || String(row.svc.label || "").toLowerCase().indexOf(term) >= 0) {
        hits.push({ label: (row.svc.label || sid) + " · " + E.nodeLabel(row.node), go: "services", node: E.nodeKey(row.node) });
      }
    });
    ((state.snapshot && state.snapshot.jobs_recent) || []).forEach(function (job) {
      var id = String(job.id || "");
      if (id.toLowerCase().indexOf(term) >= 0 || String(job.workload_title || "").toLowerCase().indexOf(term) >= 0) {
        hits.push({ label: job.workload_title || id, go: "jobs" });
      }
    });
    return hits.slice(0, 12);
  }

  function download(name, text, type) {
    var blob = new Blob([text], { type: type || "text/plain" });
    var a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = name;
    a.click();
    URL.revokeObjectURL(a.href);
  }

  function exportInventory(state, kind) {
    var nodes = (state.cluster && state.cluster.nodes) || [];
    if (kind === "nodes") {
      var lines = ["node,role,reporting,cpu,memory,services,containers"];
      nodes.forEach(function (node) {
        var cap = E.capOf(node);
        var svcs = E.servicesOf(node);
        var cons = E.containersOf(node);
        lines.push(
          [
            E.nodeLabel(node),
            node.role || "",
            E.reporting(node) ? "yes" : "no",
            cap ? (cap.cpu || {}).used_pct : "",
            cap ? (cap.memory || {}).used_pct : "",
            svcs ? svcs.length : "",
            cons ? cons.length : "",
          ].join(",")
        );
      });
      download("fleet-nodes.csv", lines.join("\n"), "text/csv");
      return;
    }
    if (kind === "containers") {
      var clines = ["node,container,service_id,cpu,pids"];
      E.flattenContainers(nodes).forEach(function (row) {
        clines.push([E.nodeLabel(row.node), row.name, row.serviceId, row.container.cpu_pct, row.container.pids].join(","));
      });
      download("fleet-containers.csv", clines.join("\n"), "text/csv");
      return;
    }
    var report = {
      observed_at: state.cluster && state.cluster.observed_at_iso,
      coverage: E.coverage(nodes),
      nodes: nodes.map(function (node) {
        return {
          label: E.nodeLabel(node),
          checks: node.checks || {},
          inventory_unknown: !!node.inventory_unknown,
        };
      }),
    };
    download("fleet-cluster-report.json", JSON.stringify(report, null, 2), "application/json");
  }

  root.FleetConsoleOps = {
    operationsView: operationsView,
    jobsIntro: jobsIntro,
    capacityIntro: capacityIntro,
    searchHits: searchHits,
    exportInventory: exportInventory,
  };
})(window);
