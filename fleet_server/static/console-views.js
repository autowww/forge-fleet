/* Fleet console views: overview, nodes, services, containers, topology. */
(function (root) {
  "use strict";

  var E = root.FleetConsoleEvidence;

  function badge(text, tone) {
    return '<span class="badge text-bg-' + (tone || "secondary") + '">' + E.esc(text) + "</span>";
  }

  function stateBadge(state) {
    var map = { Running: "success", Partial: "warning", Stopped: "secondary", Error: "danger", Registered: "secondary", Unknown: "warning", Reporting: "success", "No data": "warning" };
    return badge(state, map[state] || "secondary");
  }

  function unknownCell() {
    return '<span class="fleet-console-unknown">Unknown</span>';
  }

  function metric(go, label, value, hint, tone) {
    return (
      '<button type="button" class="fleet-console-metric" data-console-go="' +
      E.esc(go) +
      '"><div class="label">' +
      E.esc(label) +
      '</div><div class="value">' +
      E.esc(value) +
      '</div><div class="hint ' +
      (tone || "text-body-secondary") +
      '">' +
      E.esc(hint) +
      "</div></button>"
    );
  }

  function findings(state) {
    var out = [];
    var nodes = (state.cluster && state.cluster.nodes) || [];
    nodes.forEach(function (node) {
      if (!E.checkOk(node, "capacity") || !E.checkOk(node, "services") || !E.checkOk(node, "containers")) {
        var bits = [];
        ["capacity", "services", "containers"].forEach(function (name) {
          if (!E.checkOk(node, name)) bits.push(name + ": " + (E.checkError(node, name) || "failed"));
        });
        out.push({
          id: "conn:" + E.nodeKey(node),
          title: E.nodeLabel(node) + " is not fully reporting",
          sub: bits.join(" · "),
          tone: "warning",
          go: "nodes",
          node: E.nodeKey(node),
        });
      }
      (E.servicesOf(node) || []).forEach(function (svc) {
        if (E.serviceState(svc) === "Error") {
          var err = ((svc.status || {}).last_error || "service error").toString();
          out.push({
            id: "svc:" + E.nodeKey(node) + ":" + svc.id,
            title: (svc.label || svc.id) + " failed on " + E.nodeLabel(node),
            sub: err,
            tone: "danger",
            go: "services",
            node: E.nodeKey(node),
          });
        }
      });
    });
    var host = state.snapshot && state.snapshot.host ? state.snapshot.host : {};
    var thermal = host.thermal && typeof host.thermal === "object" ? host.thermal : {};
    var temp = thermal.max_c != null ? Number(thermal.max_c) : host.temperature_c != null ? Number(host.temperature_c) : null;
    if (temp != null && isFinite(temp) && temp >= 90) {
      out.push({
        id: "temp:local",
        title: "Local CPU sensor read " + temp + "°C",
        sub: "Verify the package reading before a heavy workload",
        tone: "danger",
        go: "capacity",
      });
    }
    var jobs = (state.snapshot && state.snapshot.jobs_recent) || [];
    jobs.forEach(function (job) {
      if (String(job.status || "") === "failed") {
        out.push({
          id: "job:" + (job.id || ""),
          title: "Recent Local job failed",
          sub: job.workload_title || job.id || "job",
          tone: "danger",
          go: "jobs",
        });
      }
    });
    return out;
  }

  function overview(state) {
    var nodes = (state.cluster && state.cluster.nodes) || [];
    var cov = E.coverage(nodes);
    var issues = findings(state).filter(function (row) {
      return (state.reviewed || []).indexOf(row.id) < 0;
    });
    var jobs = (state.snapshot && state.snapshot.jobs_recent) || [];
    var html =
      '<div class="fleet-console-metrics">' +
      metric("nodes", "Nodes reporting", cov.reporting + " / " + cov.registered, cov.registered - cov.reporting + " with incomplete checks", cov.reporting < cov.registered ? "text-warning" : "") +
      metric("services", "Services running", String(cov.runningSvc), cov.errorSvc + " error, " + cov.stoppedSvc + " stopped") +
      metric("containers", "Running containers", String(cov.containers), "Across " + cov.reporting + " reporting node" + (cov.reporting === 1 ? "" : "s")) +
      metric("jobs", "Local job queue", String(((state.snapshot || {}).jobs_by_status || {}).queued || 0), ((state.snapshot || {}).active_workers || []).length + " active workers") +
      "</div>";
    html += '<div class="fleet-console-grid">';
    html += '<section class="card border-secondary-subtle"><div class="card-body"><div class="fleet-console-toolbar"><h2 class="h6 mb-0">Cluster map</h2>';
    html += '<div class="btn-group btn-group-sm" role="group" aria-label="Cluster display">';
    html += '<button type="button" class="btn btn-outline-secondary' + (state.mapMode === "list" ? "" : " active") + '" data-console-map="map">Map</button>';
    html += '<button type="button" class="btn btn-outline-secondary' + (state.mapMode === "list" ? " active" : "") + '" data-console-map="list">List</button></div></div>';
    if (state.mapMode === "list") {
      html += '<div class="table-responsive"><table class="table table-sm mb-0"><thead><tr><th>Node</th><th>Connection</th><th>CPU</th><th>RAM</th></tr></thead><tbody>';
      nodes.forEach(function (node) {
        var cap = E.capOf(node);
        html +=
          '<tr><td><button type="button" class="btn btn-link btn-sm p-0" data-console-node="' +
          E.esc(E.nodeKey(node)) +
          '">' +
          E.esc(E.nodeLabel(node)) +
          "</button></td><td>" +
          (E.reporting(node) ? stateBadge("Reporting") : stateBadge("No data")) +
          "</td><td>" +
          (cap ? E.esc(E.fmtPct((cap.cpu || {}).used_pct)) : unknownCell()) +
          "</td><td>" +
          (cap ? E.esc(E.fmtPct((cap.memory || {}).used_pct)) : unknownCell()) +
          "</td></tr>";
      });
      html += "</tbody></table></div>";
    } else {
      html += '<div class="fleet-console-map">';
      nodes.forEach(function (node) {
        html +=
          '<button type="button" class="fleet-console-node' +
          (E.reporting(node) ? "" : " lost") +
          '" data-console-node="' +
          E.esc(E.nodeKey(node)) +
          '"><div class="fw-semibold">' +
          E.esc(E.nodeLabel(node)) +
          '</div><div class="small">' +
          (E.reporting(node) ? "Reporting" : E.esc(E.checkError(node, "capacity") || E.checkError(node, "services") || "No data")) +
          "</div></button>";
      });
      html += "</div>";
    }
    html += '<p class="small text-body-secondary mt-2 mb-0">Totals use reporting nodes only. Failed inventories stay unknown.</p></div></section>';
    html += '<section class="card border-secondary-subtle"><div class="card-body"><div class="fleet-console-toolbar"><h2 class="h6 mb-0">Needs attention</h2><span class="badge text-bg-secondary">' + issues.length + "</span></div>";
    if (!issues.length) html += '<p class="small text-body-secondary mb-0">No open investigations in this refresh.</p>';
    issues.slice(0, 6).forEach(function (issue) {
      html +=
        '<button type="button" class="fleet-console-issue" data-console-issue="' +
        E.esc(issue.id) +
        '" data-console-go="' +
        E.esc(issue.go) +
        '"><span class="badge text-bg-' +
        issue.tone +
        '">!</span><span><strong>' +
        E.esc(issue.title) +
        '</strong><div class="small text-body-secondary">' +
        E.esc(issue.sub) +
        "</div></span></button>";
    });
    html += "</div></section></div>";
    html += '<section class="card border-secondary-subtle mt-3"><div class="card-body"><h2 class="h6">Recent Local jobs</h2>';
    html += '<p class="small text-body-secondary">History totals and this page of rows are separate. Open Jobs for pagination.</p>';
    if (!jobs.length) html += '<p class="small text-body-secondary mb-0">No recent jobs in this snapshot.</p>';
    else {
      html += '<div class="table-responsive"><table class="table table-sm mb-0"><thead><tr><th>Job</th><th>Status</th><th>Updated</th></tr></thead><tbody>';
      jobs.slice(0, 5).forEach(function (job) {
        html +=
          "<tr><td>" +
          E.esc(job.workload_title || job.id || "job") +
          "</td><td>" +
          E.esc(job.status || "") +
          "</td><td class=\"fleet-mono small\">" +
          E.esc(job.updated || "") +
          "</td></tr>";
      });
      html += "</tbody></table></div>";
    }
    html += "</div></section>";
    html += '<p class="small text-body-secondary mt-3 mb-0">Local resource history is below. Those samples are host telemetry, not the cluster check.</p>';
    return html;
  }

  function nodesView(state) {
    var nodes = (state.cluster && state.cluster.nodes) || [];
    var cov = E.coverage(nodes);
    var mode = state.viewMode || "Inventory";
    var html = '<div class="fleet-console-toolbar"><div class="btn-group btn-group-sm">';
    html += '<button type="button" class="btn btn-outline-secondary' + (mode === "Host processes" ? "" : " active") + '" data-console-mode="Inventory">Inventory</button>';
    html += '<button type="button" class="btn btn-outline-secondary' + (mode === "Host processes" ? " active" : "") + '" data-console-mode="Host processes">Host processes</button></div>';
    html += '<span class="small text-body-secondary">Local processes stay on this host. Mesh inventory ignores the scope dropdown.</span></div>';
    if (mode === "Host processes") {
      html += '<p class="small text-body-secondary">Top processes on Local, refreshed with the admin snapshot.</p>';
      return html;
    }
    html += '<section class="card border-secondary-subtle"><div class="card-body"><h2 class="h6">Node inventory</h2><div class="table-responsive"><table class="table table-sm table-hover mb-0"><thead><tr><th>Node</th><th>Connection</th><th>CPU</th><th>Memory</th><th>Services</th><th>Containers</th><th>Route</th></tr></thead><tbody>';
    nodes.forEach(function (node) {
      var cap = E.capOf(node);
      var svcs = E.servicesOf(node);
      var cons = E.containersOf(node);
      html +=
        '<tr><td><button type="button" class="btn btn-link btn-sm p-0" data-console-node="' +
        E.esc(E.nodeKey(node)) +
        '">' +
        E.esc(E.nodeLabel(node)) +
        '<div class="small text-body-secondary">' +
        E.esc(node.role || "") +
        "</div></button></td><td>" +
        (E.reporting(node) ? stateBadge("Reporting") : stateBadge("No data") + '<div class="small">' + E.esc(E.checkError(node, "capacity") || E.checkError(node, "services") || "") + "</div>") +
        "</td><td>" +
        (cap ? E.esc(E.fmtPct((cap.cpu || {}).used_pct)) : unknownCell()) +
        "</td><td>" +
        (cap ? E.esc(E.fmtPct((cap.memory || {}).used_pct)) : unknownCell()) +
        "</td><td>" +
        (svcs ? String(svcs.length) : unknownCell()) +
        "</td><td>" +
        (cons ? String(cons.length) : unknownCell()) +
        "</td><td>" +
        E.esc(node.active_path || node.route_mode || "—") +
        "</td></tr>";
    });
    html += "</tbody></table></div></div></section>";
    html += '<p class="small text-body-secondary mt-2">Reporting capacity: ' + cov.reporting + " of " + cov.registered + " nodes · " + cov.cores + " logical cores · ~" + cov.ramGiB + " GiB RAM · " + cov.gpus + " GPU device(s).</p>";
    html += nodeDrawer(state);
    return html;
  }

  function findNode(state, key) {
    var nodes = (state.cluster && state.cluster.nodes) || [];
    for (var i = 0; i < nodes.length; i += 1) {
      if (E.nodeKey(nodes[i]) === key) return nodes[i];
    }
    return null;
  }

  function nodeDrawer(state) {
    if (!state.selectedNode) return "";
    var node = findNode(state, state.selectedNode);
    if (!node) return "";
    var html = '<div class="fleet-console-drawer"><div class="d-flex justify-content-between gap-2"><h3 class="h6 mb-2">' + E.esc(E.nodeLabel(node)) + "</h3>";
    html += '<button type="button" class="btn btn-sm btn-outline-secondary" data-console-close="node">Close</button></div>';
    html += '<dl class="row small mb-2">';
    ["capacity", "services", "containers", "presence"].forEach(function (name) {
      html += "<dt class=\"col-sm-3\">" + E.esc(name) + "</dt><dd class=\"col-sm-9\">" + (E.checkOk(node, name) ? "Observed" : "Unknown · " + E.esc(E.checkError(node, name) || "failed")) + "</dd>";
    });
    html += "<dt class=\"col-sm-3\">Route</dt><dd class=\"col-sm-9 fleet-mono\">" + E.esc((node.route_mode || "auto") + " · " + (node.active_path || "public")) + "</dd>";
    html += "<dt class=\"col-sm-3\">Local URL</dt><dd class=\"col-sm-9 fleet-mono\">" + E.esc(node.local_url || "Not configured") + "</dd>";
    html += "<dt class=\"col-sm-3\">Public URL</dt><dd class=\"col-sm-9 fleet-mono\">" + E.esc(node.public_url || node.base_url || "—") + "</dd>";
    html += "</dl>";
    if (!E.reporting(node)) {
      html += '<p class="small text-warning mb-0">Fleet cannot verify this host’s workloads. Missing inventory does not prove the machine is idle.</p>';
    }
    html += "</div>";
    return html;
  }

  function filterBar(state, placeholder, filters) {
    var html = '<div class="fleet-console-toolbar"><input class="form-control form-control-sm fleet-console-search" type="search" data-console-term placeholder="' + E.esc(placeholder) + '" value="' + E.esc(state.term || "") + '">';
    html += '<select class="form-select form-select-sm w-auto" data-console-scope aria-label="Node filter"><option value="All">All nodes</option>';
    ((state.cluster && state.cluster.nodes) || []).forEach(function (node) {
      html += '<option value="' + E.esc(E.nodeKey(node)) + '"' + (state.scope === E.nodeKey(node) ? " selected" : "") + ">" + E.esc(E.nodeLabel(node)) + (E.reporting(node) ? "" : " · No data") + "</option>";
    });
    html += "</select>";
    if (filters) {
      html += '<select class="form-select form-select-sm w-auto" data-console-filter aria-label="Status filter"><option value="All">All</option>';
      filters.forEach(function (f) {
        html += '<option value="' + E.esc(f) + '"' + (state.filter === f ? " selected" : "") + ">" + E.esc(f) + "</option>";
      });
      html += "</select>";
    }
    html += "</div>";
    return html;
  }

  function scopedUnknown(state) {
    if (!state.scope || state.scope === "All") return null;
    var node = findNode(state, state.scope);
    if (node && !E.reporting(node)) return node;
    return null;
  }

  function servicesView(state) {
    var mode = state.viewMode || "Managed";
    var html = '<div class="fleet-console-toolbar"><div class="btn-group btn-group-sm">';
    html += '<button type="button" class="btn btn-outline-secondary' + (mode === "Heartbeats" ? "" : " active") + '" data-console-mode="Managed">Managed</button>';
    html += '<button type="button" class="btn btn-outline-secondary' + (mode === "Heartbeats" ? " active" : "") + '" data-console-mode="Heartbeats">Heartbeats</button></div>';
    html += '<button type="button" class="btn btn-sm btn-outline-secondary" data-console-go="topology">Service topology</button></div>';
    var blocked = scopedUnknown(state);
    html += filterBar(state, mode === "Heartbeats" ? "Find instances…" : "Find services…", mode === "Heartbeats" ? null : ["Running", "Stopped", "Error"]);
    if (blocked) {
      html += '<div class="alert alert-warning small">No inventory for ' + E.esc(E.nodeLabel(blocked)) + ". Workload counts are unknown.</div>";
      return html;
    }
    if (mode === "Heartbeats") {
      html += '<p class="small text-body-secondary">Heartbeats are self-reported. They can disagree with the reference map and managed stacks.</p>';
      html += '<div class="table-responsive"><table class="table table-sm table-hover mb-0"><thead><tr><th>Name</th><th>Node</th><th>Kind</th><th>Purpose</th><th>Status</th></tr></thead><tbody>';
      E.flattenPresence((state.cluster && state.cluster.nodes) || []).forEach(function (row) {
        if (state.scope && state.scope !== "All" && E.nodeKey(row.node) !== state.scope) return;
        var hay = [row.inst.label, row.inst.id, row.inst.kind, row.inst.purpose, E.nodeLabel(row.node)].join(" ").toLowerCase();
        if (state.term && hay.indexOf(state.term.toLowerCase()) < 0) return;
        html +=
          "<tr><td>" +
          E.esc(row.inst.label || row.inst.id || "—") +
          "</td><td>" +
          E.esc(E.nodeLabel(row.node)) +
          "</td><td>" +
          E.esc(row.inst.kind || "—") +
          "</td><td>" +
          E.esc(row.inst.purpose || "—") +
          "</td><td>" +
          E.esc(row.inst.status || "—") +
          "</td></tr>";
      });
      html += "</tbody></table></div>";
      html += '<p class="small text-body-secondary mt-3 mb-0">The presence matrix below keeps S/W/I chips and declared auth.</p>';
      return html;
    }
    html += '<p class="small text-body-secondary">A managed service is a registered stack. Failed nodes are omitted from this table and listed as unknown on Nodes.</p>';
    html += '<div class="table-responsive"><table class="table table-sm table-hover mb-0"><thead><tr><th>Service</th><th>Node</th><th>State</th><th>Components</th><th>Type</th><th>Actions</th></tr></thead><tbody>';
    E.flattenServices((state.cluster && state.cluster.nodes) || []).forEach(function (row) {
      if (state.scope && state.scope !== "All" && E.nodeKey(row.node) !== state.scope) return;
      if (state.filter && state.filter !== "All" && row.state !== state.filter) return;
      var hay = [row.svc.label, row.svc.id, row.svc.type_id, E.nodeLabel(row.node), row.state].join(" ").toLowerCase();
      if (state.term && hay.indexOf(state.term.toLowerCase()) < 0) return;
      var sid = String(row.svc.id || "");
      var peer = row.node.scope === "peer" ? String(row.node.peer_id || "") : "";
      html +=
        '<tr class="fleet-cluster-svc-row" role="button" tabindex="0" data-svc-id="' +
        E.esc(sid) +
        '" data-node-scope="' +
        E.esc(row.node.scope || "local") +
        '" data-peer-id="' +
        E.esc(peer) +
        '"><td>' +
        E.esc(row.svc.label || sid) +
        '<div class="small fleet-mono text-body-secondary">' +
        E.esc(sid) +
        "</div></td><td>" +
        E.esc(E.nodeLabel(row.node)) +
        "</td><td>" +
        stateBadge(row.state) +
        (row.state === "Error" ? '<div class="small text-danger">' + E.esc(((row.svc.status || {}).last_error || "").toString().slice(0, 120)) + "</div>" : "") +
        "</td><td class=\"fleet-mono\">" +
        E.esc(E.componentCounts(row.svc)) +
        "</td><td class=\"fleet-mono small\">" +
        E.esc(row.svc.type_id || "—") +
        '</td><td class="fleet-cluster-actions">';
      if (row.node.ok || E.checkOk(row.node, "services")) {
        html +=
          '<button type="button" class="btn btn-sm btn-outline-success me-1 fleet-cluster-start" data-svc-id="' +
          E.esc(sid) +
          '" data-node-scope="' +
          E.esc(row.node.scope || "local") +
          '" data-peer-id="' +
          E.esc(peer) +
          '" data-node-label="' +
          E.esc(E.nodeLabel(row.node)) +
          '">Start</button>';
        html +=
          '<button type="button" class="btn btn-sm btn-outline-warning fleet-cluster-stop" data-svc-id="' +
          E.esc(sid) +
          '" data-node-scope="' +
          E.esc(row.node.scope || "local") +
          '" data-peer-id="' +
          E.esc(peer) +
          '" data-node-label="' +
          E.esc(E.nodeLabel(row.node)) +
          '">Stop</button>';
      }
      html += "</td></tr>";
    });
    html += "</tbody></table></div>";
    html += discrepancyBlock(state);
    return html;
  }

  function discrepancyBlock(state) {
    var eco = (state.cluster && state.cluster.ecosystem) || {};
    var comps = eco.components || [];
    var notes = [];
    comps.forEach(function (comp) {
      var ref = comp.status;
      var live = (comp.placements || []).some(function (p) {
        return p.state === "running" || p.state === "up";
      });
      if ((ref === "absent" || ref === "stopped") && live) {
        notes.push(comp.label + ": reference says " + ref + ", a live source reports running.");
      }
    });
    if (!notes.length) return "";
    var html = '<section class="card border-secondary-subtle mt-3"><div class="card-body"><h2 class="h6">Cross-source discrepancies</h2><ul class="small mb-0">';
    notes.forEach(function (n) {
      html += "<li>" + E.esc(n) + "</li>";
    });
    html += "</ul></div></section>";
    return html;
  }

  function containersView(state) {
    var mode = state.viewMode || "Running";
    var html = '<div class="fleet-console-toolbar"><div class="btn-group btn-group-sm">';
    ["Running", "Types", "Templates"].forEach(function (m) {
      html += '<button type="button" class="btn btn-outline-secondary' + (mode === m ? " active" : "") + '" data-console-mode="' + m + '">' + m + "</button>";
    });
    html += '</div><span class="small text-body-secondary">Types and templates are Local definitions.</span></div>';
    if (mode !== "Running") {
      html += '<p class="small text-body-secondary">Local type and template editors stay below.</p>';
      return html;
    }
    var blocked = scopedUnknown(state);
    html += filterBar(state, "Find containers…", ["Linked", "Unlinked"]);
    if (blocked) {
      html += '<div class="alert alert-warning small">No inventory for ' + E.esc(E.nodeLabel(blocked)) + ". Container counts are unknown.</div>";
      return html;
    }
    html += '<p class="small text-body-secondary">Identity is node plus container name. Unlinked means Fleet supplied no managed service ID.</p>';
    html += '<div class="table-responsive"><table class="table table-sm table-hover mb-0"><thead><tr><th>Container</th><th>Node</th><th>Service ID</th><th>CPU</th><th>Memory</th><th>PIDs</th></tr></thead><tbody>';
    E.flattenContainers((state.cluster && state.cluster.nodes) || []).forEach(function (row) {
      if (state.scope && state.scope !== "All" && E.nodeKey(row.node) !== state.scope) return;
      var linkState = row.linked ? "Linked" : "Unlinked";
      if (state.filter && state.filter !== "All" && linkState !== state.filter) return;
      var hay = [row.name, E.nodeLabel(row.node), row.serviceId, linkState].join(" ").toLowerCase();
      if (state.term && hay.indexOf(state.term.toLowerCase()) < 0) return;
      var c = row.container;
      var mem = c.mem_usage_bytes != null ? E.fmtBytes(c.mem_usage_bytes) : "—";
      html +=
        "<tr><td class=\"fleet-mono\">" +
        E.esc(row.name) +
        "</td><td>" +
        E.esc(E.nodeLabel(row.node)) +
        "</td><td>" +
        (row.linked ? '<span class="fleet-mono">' + E.esc(row.serviceId) + "</span>" : '<span class="text-body-secondary">Unlinked</span>') +
        "</td><td>" +
        E.esc(E.fmtPct(c.cpu_pct)) +
        "</td><td>" +
        E.esc(mem) +
        "</td><td>" +
        E.esc(c.pids != null ? String(c.pids) : "—") +
        "</td></tr>";
    });
    html += "</tbody></table></div>";
    return html;
  }

  function topologyView(state) {
    var mode = state.viewMode || "Placement";
    var html = '<div class="fleet-console-toolbar"><div class="btn-group btn-group-sm">';
    ["Placement", "Dependencies", "Graph"].forEach(function (m) {
      html += '<button type="button" class="btn btn-outline-secondary' + (mode === m ? " active" : "") + '" data-console-mode="' + m + '">' + m + "</button>";
    });
    html += "</div></div>";
    if (mode === "Graph") {
      html += '<p class="small text-body-secondary">Live presence matrix from heartbeats.</p>';
      return html;
    }
    var eco = (state.cluster && state.cluster.ecosystem) || {};
    var nodes = (state.cluster && state.cluster.nodes) || [];
    if (mode === "Dependencies") {
      html += '<p class="small text-body-secondary">Links come from the reference architecture. They do not prove network connectivity.</p>';
      (eco.components || []).forEach(function (comp) {
        html += '<section class="card border-secondary-subtle mb-2"><div class="card-body"><div class="fw-semibold">' + E.esc(comp.label) + " " + stateBadge(comp.status === "running" ? "Running" : comp.status === "unknown" ? "Unknown" : String(comp.status || "")) + "</div>";
        html += '<p class="small text-body-secondary">' + E.esc(comp.summary || "") + "</p><ul class=\"small mb-0\">";
        (comp.connects_to || []).forEach(function (edge) {
          html += "<li>" + E.esc(edge.id) + " · " + E.esc(edge.via || "") + "</li>";
        });
        if (!(comp.connects_to || []).length) html += "<li class=\"text-body-secondary\">No reference link listed</li>";
        html += "</ul></div></section>";
      });
      return html;
    }
    html += '<p class="small text-body-secondary">Reference status, managed stacks, and heartbeats stay side by side. A dash means that source did not list an instance. Unknown means the node did not return inventory.</p>';
    html += '<div class="table-responsive"><table class="table table-sm mb-0"><thead><tr><th>Component</th><th>Reference</th>';
    nodes.forEach(function (node) {
      html += "<th>" + E.esc(E.nodeLabel(node)) + "</th>";
    });
    html += "</tr></thead><tbody>";
    (eco.components || []).forEach(function (comp) {
      html += "<tr><td>" + E.esc(comp.label) + "</td><td>" + E.esc(comp.status || "—") + "</td>";
      nodes.forEach(function (node) {
        if (!E.checkOk(node, "services") && comp.id !== "fleet") {
          html += "<td>" + unknownCell() + "</td>";
          return;
        }
        var hit = (comp.placements || []).filter(function (p) {
          return String(p.node_label || "") === E.nodeLabel(node) || String(p.peer_id || "") === String(node.peer_id || "");
        })[0];
        html += "<td>" + (hit ? E.esc(hit.state || "—") + (hit.service_id ? ' <span class="fleet-mono small">' + E.esc(hit.service_id) + "</span>" : "") : "—") + "</td>";
      });
      html += "</tr>";
    });
    html += "</tbody></table></div>";
    html += discrepancyBlock(state);
    return html;
  }

  root.FleetConsoleViews = {
    findings: findings,
    overview: overview,
    nodesView: nodesView,
    servicesView: servicesView,
    containersView: containersView,
    topologyView: topologyView,
    findNode: findNode,
  };
})(window);
