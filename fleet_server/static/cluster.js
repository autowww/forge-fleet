/* Fleet admin — Cluster tab (mesh nodes, containers, managed services). */
(function () {
  "use strict";

  var LS = "forgeFleetAdminToken";
  var POLL_MS = 10000;
  var pollTimer = null;
  var clusterTabActive = false;
  var lastCluster = null;
  var CLEANUP_TARGETS = [
    "rollout_backups",
    "migration_scratch",
    "job_workspaces",
    "docker_builder",
    "docker_images",
    "docker_images_unused",
    "legacy_backup_roots",
    "quarantined_volumes",
    "app_gc",
  ];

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

  function fleetApi(path, opts) {
    opts = opts || {};
    var headers = authHeaders();
    if (opts.headers) {
      Object.keys(opts.headers).forEach(function (k) {
        headers[k] = opts.headers[k];
      });
    }
    return fetch(path, {
      method: opts.method || "GET",
      headers: headers,
      body: opts.body != null ? opts.body : undefined,
      cache: "no-store",
    });
  }

  function fmtPct(v) {
    var n = Number(v);
    if (!isFinite(n)) return "—";
    return Math.round(n * 10) / 10 + "%";
  }

  function fmtBytes(n) {
    var x = Number(n);
    if (!isFinite(x) || x < 0) return "—";
    var u = ["B", "KiB", "MiB", "GiB", "TiB"];
    var i = 0;
    while (x >= 1024 && i < u.length - 1) {
      x /= 1024;
      i += 1;
    }
    return (i === 0 ? String(Math.round(x)) : x.toFixed(1)) + " " + u[i];
  }

  function nodeCap(node) {
    return node && node.capacity && typeof node.capacity === "object" ? node.capacity : {};
  }

  function maxGpuUtil(cap) {
    var gpu = cap.gpu;
    if (!Array.isArray(gpu) || !gpu.length) return null;
    var m = null;
    gpu.forEach(function (d) {
      var u = d && d.utilization_pct;
      if (u != null && !isNaN(Number(u))) m = m == null ? Number(u) : Math.max(m, Number(u));
    });
    return m;
  }

  function sumVramUsed(cap) {
    var gpu = cap.gpu;
    if (!Array.isArray(gpu)) return null;
    var sum = 0;
    var any = false;
    gpu.forEach(function (d) {
      if (d && d.vram_used_mb != null && !isNaN(Number(d.vram_used_mb))) {
        sum += Number(d.vram_used_mb);
        any = true;
      }
    });
    return any ? sum : null;
  }

  function serviceContainerMap(node) {
    var map = {};
    (node.services || []).forEach(function (svc) {
      var sid = String(svc.id || "");
      var st = svc.status;
      if (!st || !Array.isArray(st.services)) return;
      st.services.forEach(function (row) {
        var name = String((row && row.name) || "").trim();
        if (name && sid) map[name] = sid;
      });
    });
    return map;
  }

  function knownServiceIds(node) {
    var ids = {};
    (node.services || []).forEach(function (svc) {
      var sid = String(svc.id || "").trim();
      if (sid) ids[sid] = true;
    });
    return ids;
  }

  function renderMeshStrip(nodes) {
    var html = "";
    (nodes || []).forEach(function (node) {
      var cap = nodeCap(node);
      var cpu = cap.cpu || {};
      var mem = cap.memory || {};
      var stats = node.container_stats || {};
      var checks = node.checks || {};
      var cntUnknown = (checks.containers && checks.containers.unknown) || stats.containers == null;
      var svcUnknown = (checks.services && checks.services.unknown) || node.services == null;
      var cnt = cntUnknown ? "Unknown" : Array.isArray(stats.containers) ? stats.containers.length : 0;
      var svcN = svcUnknown ? "Unknown" : Array.isArray(node.services) ? node.services.length : 0;
      var badge = node.ok
        ? '<span class="badge text-bg-success">ok</span>'
        : '<span class="badge text-bg-danger" title="' + esc((node.errors || []).join("; ")) + '">degraded</span>';
      html +=
        '<div class="col-sm-6 col-lg-4 col-xl-3">' +
        '<div class="border border-secondary-subtle rounded p-2 h-100 small">' +
        '<div class="fw-semibold mb-1 d-flex flex-wrap align-items-center justify-content-between gap-2">' +
        '<span>' +
        esc(node.label || node.node_id || "node") +
        "</span> " +
        badge +
        "</div>" +
        '<div class="text-body-secondary fleet-mono">' +
        esc(node.role || "—") +
        " · CPU " +
        esc(fmtPct(cpu.used_pct)) +
        " · RAM " +
        esc(fmtPct(mem.used_pct)) +
        "<br>GPU " +
        esc(fmtPct(maxGpuUtil(cap))) +
        (sumVramUsed(cap) != null ? " · VRAM " + esc(String(sumVramUsed(cap)) + " MiB") : "") +
        "<br>" +
        esc(String(cnt)) +
        " containers · " +
        esc(String(svcN)) +
        " services" +
        "</div></div></div>";
    });
    return html || '<div class="col-12 text-body-secondary">No nodes.</div>';
  }

  function renderTotals(nodes) {
    var cores = 0;
    var ramMb = 0;
    var gpuN = 0;
    var containers = 0;
    var okNodes = 0;
    (nodes || []).forEach(function (node) {
      var checks = node.checks || {};
      if (checks.capacity && checks.capacity.unknown && checks.containers && checks.containers.unknown) return;
      if (!node.ok && node.inventory_unknown && !node.capacity) return;
      okNodes += 1;
      var cap = nodeCap(node);
      var cpu = cap.cpu || {};
      if (cpu.cores_logical) cores += Number(cpu.cores_logical) || 0;
      var mem = cap.memory || {};
      if (mem.total_mb) ramMb += Number(mem.total_mb) || 0;
      if (Array.isArray(cap.gpu)) gpuN += cap.gpu.length;
      var st = node.container_stats || {};
      if (Array.isArray(st.containers)) containers += st.containers.length;
    });
    if (!okNodes) return "No healthy nodes in this refresh.";
    return (
      "Totals (" +
      okNodes +
      " node" +
      (okNodes === 1 ? "" : "s") +
      "): " +
      cores +
      " logical cores · ~" +
      Math.round(ramMb / 1024) +
      " GiB RAM · " +
      gpuN +
      " GPU device(s) · " +
      containers +
      " running containers (capped per node)"
    );
  }

  function renderNodeSection(node) {
    var cap = nodeCap(node);
    var peerKey = node.scope === "peer" ? String(node.peer_id || "") : "";
    var sidMap = serviceContainerMap(node);
    var allowIds = knownServiceIds(node);
    var disabled = node.ok ? "" : " disabled";
    var gpuRows = "";
    (cap.gpu || []).forEach(function (d) {
      gpuRows +=
        "<tr><td>" +
        esc(d.vendor) +
        " #" +
        esc(d.index) +
        '</td><td class="fleet-mono">' +
        esc(d.name || "—") +
        '</td><td class="text-end">' +
        esc(fmtPct(d.utilization_pct)) +
        '</td><td class="text-end fleet-mono">' +
        esc(d.vram_used_mb != null ? d.vram_used_mb + " / " + (d.vram_total_mb || "?") + " MiB" : "—") +
        "</td></tr>";
    });
    if (!gpuRows) gpuRows = '<tr><td colspan="4" class="text-body-secondary">No GPU metrics</td></tr>';

    var svcRows = "";
    (node.services || []).forEach(function (svc) {
      var sid = String(svc.id || "");
      var st = svc.status || {};
      var running = st.services_running != null ? st.services_running : "—";
      var total = st.services_total != null ? st.services_total : "—";
      var err = st.last_error ? String(st.last_error).slice(0, 180) : "";
      var desc = String(svc.description || svc.type_description || svc.label || "");
      var acts =
        allowIds[sid] && node.ok
          ? '<button type="button" class="btn btn-sm btn-outline-success me-1 fleet-cluster-start"' +
            disabled +
            ' data-svc-id="' +
            esc(sid) +
            '" data-node-scope="' +
            esc(node.scope) +
            '" data-peer-id="' +
            esc(peerKey) +
            '" data-node-label="' +
            esc(node.label || "") +
            '">Start</button>' +
            '<button type="button" class="btn btn-sm btn-outline-warning fleet-cluster-stop"' +
            disabled +
            ' data-svc-id="' +
            esc(sid) +
            '" data-node-scope="' +
            esc(node.scope) +
            '" data-peer-id="' +
            esc(peerKey) +
            '" data-node-label="' +
            esc(node.label || "") +
            '">Stop</button>'
          : '<span class="text-body-secondary">—</span>';
      svcRows +=
        '<tr class="fleet-cluster-svc-row" role="button" tabindex="0"' +
        ' data-svc-id="' +
        esc(sid) +
        '" data-node-scope="' +
        esc(node.scope) +
        '" data-peer-id="' +
        esc(peerKey) +
        '">' +
        '<td class="fleet-mono">' +
        esc(svc.label || sid) +
        '<div class="small text-body-secondary">' +
        esc(sid) +
        (svc.type_id ? " · " + esc(svc.type_id) : "") +
        "</div></td>" +
        '<td class="small">' +
        esc(desc || "—") +
        "</td>" +
        '<td class="text-end fleet-mono">' +
        esc(String(running) + "/" + String(total)) +
        "</td>" +
        '<td class="small text-body-secondary">' +
        esc(err || "—") +
        "</td>" +
        '<td class="fleet-cluster-actions">' +
        acts +
        '<span class="fleet-mono small text-body-secondary ms-1 fleet-cluster-svc-msg" data-svc-id="' +
        esc(sid) +
        '"></span></td></tr>';
    });
    if (!svcRows) {
      var svcUnknown = (node.checks && node.checks.services && node.checks.services.unknown) || node.services == null;
      svcRows = svcUnknown
        ? '<tr><td colspan="5" class="text-warning">Unknown — managed services did not return</td></tr>'
        : '<tr><td colspan="5" class="text-body-secondary">No managed services</td></tr>';
    }

    var presenceRows = "";
    (node.presence || []).forEach(function (inst) {
      presenceRows +=
        "<tr>" +
        '<td class="fleet-mono">' +
        esc(inst.label || inst.id || "—") +
        "</td>" +
        "<td>" +
        esc(inst.kind || "—") +
        "</td>" +
        "<td>" +
        esc(inst.purpose || "—") +
        "</td>" +
        "<td>" +
        esc(inst.status || "—") +
        "</td>" +
        '<td class="small text-body-secondary">' +
        esc(inst.detail || inst.auth_label || inst.auth || "—") +
        "</td></tr>";
    });
    if (!presenceRows) {
      presenceRows = '<tr><td colspan="5" class="text-body-secondary">No presence announcements</td></tr>';
    }

    var containersUnknown =
      (node.checks && node.checks.containers && node.checks.containers.unknown) ||
      (node.container_stats && node.container_stats.containers == null);
    var containers = containersUnknown ? [] : (node.container_stats && node.container_stats.containers) || [];
    var cRows = "";
    containers.forEach(function (c) {
      var name = String(c.container_name || "");
      var svc = sidMap[name] || "—";
      var mem =
        c.mem_usage_bytes != null && c.mem_limit_bytes != null
          ? fmtBytes(c.mem_usage_bytes) + " / " + fmtBytes(c.mem_limit_bytes)
          : "—";
      cRows +=
        "<tr>" +
        '<td class="fleet-mono">' +
        esc(name) +
        "</td>" +
        '<td class="fleet-mono">' +
        esc(svc) +
        '</td><td class="text-end fleet-mono">' +
        esc(fmtPct(c.cpu_pct)) +
        '</td><td class="text-end fleet-mono">' +
        esc(mem) +
        (c.mem_pct != null ? " (" + esc(fmtPct(c.mem_pct)) + ")" : "") +
        '</td><td class="text-end fleet-mono">' +
        esc(c.pids != null ? String(c.pids) : "—") +
        "</td></tr>";
    });
    if (!cRows) {
      cRows = containersUnknown
        ? '<tr><td colspan="5" class="text-warning">Unknown — container inventory did not return</td></tr>'
        : '<tr><td colspan="5" class="text-body-secondary">No running containers</td></tr>';
    }
    var trunc =
      node.container_stats && node.container_stats.truncated
        ? '<p class="small text-warning mb-2">Container list truncated at 80 (reported ' +
          esc(String(node.container_stats.containers_total_reported || "?")) +
          " total).</p>"
        : "";

    return (
      '<section class="card border-secondary-subtle shadow-sm mb-3" data-fleet-cluster-node="' +
      esc(peerKey || "local") +
      '">' +
      '<div class="card-body">' +
      '<h3 class="h6 text-uppercase text-body-secondary mb-2">' +
      esc(node.label || node.node_id || "Node") +
      (node.scope === "peer" ? ' <span class="badge text-bg-secondary">peer</span>' : "") +
      (node.scope === "peer" && node.active_path
        ? ' <span class="badge ' +
          (node.active_path === "local" ? "text-bg-success" : "text-bg-info") +
          '">' +
          esc(node.active_path) +
          "</span>"
        : "") +
      "</h3>" +
      '<p class="small text-body-secondary fleet-mono mb-2">Route ' +
      esc(node.route_mode || "auto") +
      " · path " +
      esc(node.active_path || "public") +
      (node.local_url ? " · local " + esc(node.local_url) : "") +
      (node.public_url || node.base_url ? " · public " + esc(node.public_url || node.base_url) : "") +
      (node.local_ok === true ? " · local ok" : node.local_ok === false ? " · local down" : "") +
      (node.last_local_probe_at ? " · probe " + esc(String(node.last_local_probe_at)) : "") +
      (node.last_switch_reason ? " · " + esc(node.last_switch_reason) : "") +
      "</p>" +
      '<div class="d-flex flex-wrap gap-2 mb-2">' +
      (node.scope === "peer"
        ? '<button type="button" class="btn btn-sm btn-outline-danger fleet-cluster-delete-host" data-peer-id="' +
          esc(peerKey) +
          '" data-node-label="' +
          esc(node.label || peerKey) +
          '" data-local-url="' +
          esc(node.local_url || "") +
          '" data-public-url="' +
          esc(node.public_url || node.base_url || "") +
          '">Delete host</button>'
        : "") +
      '<button type="button" class="btn btn-sm btn-outline-secondary fleet-cluster-cleanup" data-node-scope="' +
      esc(node.scope || "local") +
      '" data-peer-id="' +
      esc(peerKey) +
      '" data-node-label="' +
      esc(node.label || "local") +
      '">Safe cleanup</button></div>' +
      (node.errors && node.errors.length
        ? '<p class="small text-danger mb-2">' + esc(node.errors.join("; ")) + "</p>"
        : "") +
      '<p class="small text-body-secondary fleet-mono mb-2">Host CPU ' +
      esc(fmtPct((cap.cpu || {}).used_pct)) +
      " · RAM " +
      esc(fmtPct((cap.memory || {}).used_pct)) +
      "</p>" +
      '<div class="table-responsive mb-3"><table class="table table-sm table-bordered mb-0 fleet-cluster-table"><thead><tr>' +
      "<th>GPU</th><th>Name</th><th class=\"text-end\">Util</th><th class=\"text-end\">VRAM</th></tr></thead><tbody>" +
      gpuRows +
      "</tbody></table></div>" +
      '<h4 class="h6 text-uppercase text-body-secondary mb-1">Managed services</h4>' +
      '<div class="table-responsive mb-3"><table class="table table-sm table-hover mb-0 fleet-cluster-table"><thead><tr>' +
      "<th>Service</th><th>Description</th><th class=\"text-end\">Running</th><th>Error</th><th>Actions</th></tr></thead><tbody>" +
      svcRows +
      "</tbody></table></div>" +
      '<h4 class="h6 text-uppercase text-body-secondary mb-1">Announced services</h4>' +
      '<div class="table-responsive mb-3"><table class="table table-sm table-hover mb-0 fleet-cluster-table"><thead><tr>' +
      "<th>Instance</th><th>Kind</th><th>Purpose</th><th>Status</th><th>Detail</th></tr></thead><tbody>" +
      presenceRows +
      "</tbody></table></div>" +
      '<h4 class="h6 text-uppercase text-body-secondary mb-1">Running containers</h4>' +
      trunc +
      '<div class="table-responsive"><table class="table table-sm table-hover mb-0 fleet-cluster-table"><thead><tr>' +
      "<th>Container</th><th>Service</th><th class=\"text-end\">CPU</th><th class=\"text-end\">Memory</th><th class=\"text-end\">PIDs</th>" +
      "</tr></thead><tbody>" +
      cRows +
      "</tbody></table></div></div></section>"
    );
  }

  function statusBadge(state) {
    var map = {
      running: "success",
      up: "success",
      partial: "warning",
      stopped: "secondary",
      registered: "secondary",
      absent: "light",
      error: "danger",
      down: "danger",
      unknown: "secondary",
    };
    var tone = map[state] || "secondary";
    var cls = tone === "light" ? "text-bg-light text-dark border" : "text-bg-" + tone;
    return '<span class="badge ' + cls + '">' + esc(state) + "</span>";
  }

  function renderEcosystem(eco) {
    var el = document.getElementById("fleet-cluster-ecosystem");
    if (!el) return;
    if (!eco || !Array.isArray(eco.components)) {
      el.innerHTML = "";
      return;
    }
    var byLayer = {};
    (eco.layers || []).forEach(function (layer) {
      byLayer[layer.id] = { label: layer.label, rows: [] };
    });
    eco.components.forEach(function (comp) {
      var bucket = byLayer[comp.layer] || (byLayer[comp.layer] = { label: comp.layer, rows: [] });
      bucket.rows.push(comp);
    });
    var html =
      '<h3 class="h6 text-uppercase text-body-secondary mb-2">Forge ecosystem</h3>' +
      '<p class="small text-body-secondary mb-3">Reference architecture with live placement. Each component lists every node on its own line.</p>';
    Object.keys(byLayer).forEach(function (id) {
      var layer = byLayer[id];
      if (!layer.rows.length) return;
      html += '<h4 class="small fw-semibold text-body mb-2">' + esc(layer.label) + "</h4>";
      html += '<div class="d-flex flex-column gap-2 mb-3">';
      layer.rows.forEach(function (comp) {
        var where = (comp.placements || []).length
          ? '<ul class="list-unstyled mb-0 fleet-eco-where">' +
            (comp.placements || [])
              .map(function (p) {
                var loc = esc(p.node_label || p.node_id || "node");
                var sid = p.service_id ? esc(p.service_id) : "";
                var counts =
                  p.services_running != null
                    ? esc(String(p.services_running)) + "/" + esc(String(p.services_total))
                    : "";
                return (
                  '<li class="d-flex flex-wrap align-items-center gap-2 mb-1">' +
                  '<span class="fw-semibold">' +
                  loc +
                  "</span>" +
                  statusBadge(p.state) +
                  (sid ? '<span class="fleet-mono text-body-secondary">' + sid + "</span>" : "") +
                  (counts ? '<span class="fleet-mono text-body-secondary">' + counts + "</span>" : "") +
                  "</li>"
                );
              })
              .join("") +
            "</ul>"
          : '<span class="text-body-secondary">Not on this mesh</span>';
        var links = (comp.connects_to || [])
          .map(function (edge) {
            return (
              '<li class="mb-1"><span class="fw-semibold">' +
              esc(edge.id) +
              '</span> <span class="text-body-secondary">' +
              esc(edge.via) +
              "</span></li>"
            );
          })
          .join("");
        html +=
          '<article class="fleet-eco-card border border-secondary-subtle rounded p-2">' +
          '<div class="d-flex flex-wrap align-items-center gap-2 mb-1">' +
          '<span class="fw-semibold">' +
          esc(comp.label) +
          "</span>" +
          statusBadge(comp.status) +
          "</div>" +
          '<p class="small text-body-secondary mb-2">' +
          esc(comp.summary || "") +
          "</p>" +
          '<div class="row g-2 small">' +
          '<div class="col-md-7"><div class="text-uppercase text-body-secondary mb-1">Where</div>' +
          where +
          '</div><div class="col-md-5"><div class="text-uppercase text-body-secondary mb-1">Connects to</div>' +
          (links ? '<ul class="list-unstyled mb-0">' + links + "</ul>" : "—") +
          "</div></div></article>";
      });
      html += "</div>";
    });
    if (eco.other_services && eco.other_services.length) {
      html += '<p class="small text-body-secondary mb-0">Other managed services: ' +
        eco.other_services
          .map(function (row) {
            return esc(row.node_label) + "/" + esc(row.service_id) + " (" + esc(row.state) + ")";
          })
          .join(", ") +
        "</p>";
    }
    el.innerHTML = html;
  }

  function renderCluster(doc) {
    renderEcosystem(doc && doc.ecosystem);
    var strip = document.getElementById("fleet-cluster-mesh-strip");
    var totals = document.getElementById("fleet-cluster-totals");
    var nodesEl = document.getElementById("fleet-cluster-nodes");
    var meta = document.getElementById("fleet-cluster-meta");
    if (!strip || !nodesEl) return;
    lastCluster = doc;
    var nodes = doc && doc.nodes ? doc.nodes : [];
    strip.innerHTML = renderMeshStrip(nodes);
    if (totals) totals.textContent = renderTotals(nodes);
    nodesEl.innerHTML = nodes.map(renderNodeSection).join("");
    if (meta) {
      var parts = ["observed " + new Date().toLocaleTimeString()];
      if (doc && doc.cached) parts.push("cached " + (doc.cache_age_s != null ? doc.cache_age_s + "s" : "?"));
      meta.textContent = parts.join(" · ");
    }
  }

  function refreshCluster(force) {
    var q = force ? "?refresh=1" : "";
    return fleetApi("/v1/cluster" + q)
      .then(function (res) {
        return res.json().then(function (doc) {
          return { res: res, doc: doc };
        });
      })
      .then(function (out) {
        var msg = document.getElementById("fleet-cluster-msg");
        if (!out.res.ok || !out.doc || out.doc.ok !== true) {
          if (msg) msg.textContent = "Cluster load failed.";
          return;
        }
        if (msg) msg.textContent = "";
        renderCluster(out.doc);
      })
      .catch(function (e) {
        var msg = document.getElementById("fleet-cluster-msg");
        if (msg) msg.textContent = String(e);
      });
  }

  function svcActionPath(scope, peerId, sid, action) {
    if (scope === "peer" && peerId) {
      return (
        "/v1/remote-peers/" +
        encodeURIComponent(peerId) +
        "/container-services/" +
        encodeURIComponent(sid) +
        "/" +
        action
      );
    }
    return "/v1/container-services/" + encodeURIComponent(sid) + "/" + action;
  }

  function setClusterMsg(text) {
    var msg = document.getElementById("fleet-cluster-msg");
    if (msg) msg.textContent = text || "";
  }

  function startStepUp(body) {
    return fleetApi("/v1/admin/step-up", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }).then(function (res) {
      return res.json().then(function (doc) {
        if (!res.ok || !doc || !doc.login_url) {
          throw new Error((doc && (doc.error || doc.detail)) || "step-up failed");
        }
        window.location.href = doc.login_url;
      });
    });
  }

  function findNode(scope, peerId) {
    var nodes = (lastCluster && lastCluster.nodes) || [];
    for (var i = 0; i < nodes.length; i += 1) {
      var node = nodes[i];
      if (scope === "peer" && String(node.peer_id || "") === String(peerId || "")) return node;
      if (scope !== "peer" && node.scope !== "peer") return node;
    }
    return null;
  }

  function jobMatches(job, sid, names) {
    var hay = [job.workload_title, job.argv_preview, job.kind, job.id].join(" ").toLowerCase();
    var meta = job.meta && typeof job.meta === "object" ? job.meta : {};
    if (String(meta.rollout_service_id || "").toLowerCase() === String(sid).toLowerCase()) return true;
    if (hay.indexOf(String(sid).toLowerCase()) >= 0) return true;
    for (var i = 0; i < names.length; i += 1) {
      if (names[i] && hay.indexOf(String(names[i]).toLowerCase()) >= 0) return true;
    }
    return false;
  }

  function scopedPath(scope, peerId, localPath, peerSuffix) {
    if (scope === "peer" && peerId) {
      return "/v1/remote-peers/" + encodeURIComponent(peerId) + peerSuffix;
    }
    return localPath;
  }

  function openServiceDetail(scope, peerId, sid) {
    var panel = document.getElementById("fleet-cluster-detail");
    var node = findNode(scope, peerId);
    if (!panel || !node) return;
    var svc = null;
    (node.services || []).forEach(function (row) {
      if (String(row.id || "") === sid) svc = row;
    });
    if (!svc) return;
    var names = [];
    var st = svc.status || {};
    (st.services || []).forEach(function (row) {
      if (row && row.name) names.push(String(row.name));
    });
    var containers = ((node.container_stats && node.container_stats.containers) || []).filter(function (c) {
      return names.indexOf(String(c.container_name || "")) >= 0;
    });
    panel.hidden = false;
    panel.innerHTML = "<p class=\"small text-body-secondary mb-0\">Loading " + esc(sid) + "…</p>";
    var snapPath = scopedPath(scope, peerId, "/v1/admin/snapshot?jobs_limit=40", "/snapshot?jobs_limit=40");
    var tel1 = scopedPath(scope, peerId, "/v1/telemetry?period=1h&limit=20", "/telemetry?period=1h&limit=20");
    var tel24 = scopedPath(scope, peerId, "/v1/telemetry?period=24h&limit=20", "/telemetry?period=24h&limit=20");
    var linksPath = scopedPath(scope, peerId, "/v1/mesh/links", "/mesh/links");
    var eventsPath = scopedPath(
      scope,
      peerId,
      "/v1/admin/security/events?period_sec=3600",
      "/admin/security/events?period_sec=3600"
    );
    Promise.all([
      fleetApi(snapPath).then(function (r) { return r.json(); }),
      fleetApi(tel1).then(function (r) { return r.json().catch(function () { return {}; }); }),
      fleetApi(tel24).then(function (r) { return r.json().catch(function () { return {}; }); }),
      fleetApi(linksPath).then(function (r) { return r.json().catch(function () { return {}; }); }),
      fleetApi(eventsPath).then(function (r) { return r.json().catch(function () { return {}; }); }),
    ])
      .then(function (parts) {
        var snap = parts[0] || {};
        var jobs = Array.isArray(snap.jobs_recent) ? snap.jobs_recent : [];
        var matched = [];
        var other = [];
        jobs.forEach(function (job) {
          if (jobMatches(job, sid, names)) matched.push(job);
          else other.push(job);
        });
        function jobTable(rows) {
          if (!rows.length) return '<p class="small text-body-secondary">None in the recent job window.</p>';
          var html = '<div class="table-responsive"><table class="table table-sm mb-0"><thead><tr><th>Job</th><th>Status</th><th>Updated</th></tr></thead><tbody>';
          rows.slice(0, 12).forEach(function (job) {
            html +=
              "<tr><td><button type=\"button\" class=\"btn btn-link btn-sm p-0 fleet-cluster-job\" data-job-id=\"" +
              esc(job.id || "") +
              "\" data-node-scope=\"" +
              esc(scope) +
              "\" data-peer-id=\"" +
              esc(peerId || "") +
              "\">" +
              esc(job.workload_title || job.id_short || job.id || "job") +
              "</button><div class=\"small text-body-secondary\">" +
              esc(job.argv_preview || "") +
              "</div></td><td>" +
              esc(job.status || "") +
              "</td><td class=\"fleet-mono small\">" +
              esc(job.updated || "") +
              "</td></tr>";
          });
          html += "</tbody></table></div>";
          return html;
        }
        var cHtml = containers.length
          ? containers
              .map(function (c) {
                return (
                  esc(c.container_name || "") +
                  " · CPU " +
                  esc(fmtPct(c.cpu_pct)) +
                  " · mem " +
                  esc(c.mem_usage_bytes != null ? fmtBytes(c.mem_usage_bytes) : "—") +
                  " · PIDs " +
                  esc(c.pids != null ? String(c.pids) : "—")
                );
              })
              .join("<br>")
          : "No running containers mapped to this service.";
        var llm = "";
        if (st.requests_1h != null || st.gateway_requests_24h != null) {
          llm =
            "<p class=\"small mb-2\">Gateway requests: 1h " +
            esc(st.requests_1h != null ? String(st.requests_1h) : "—") +
            " · 24h " +
            esc(st.gateway_requests_24h != null ? String(st.gateway_requests_24h) : "—") +
            "</p>";
        }
        var links = parts[3] || {};
        var linkRows = Array.isArray(links.edges)
          ? links.edges
          : Array.isArray(links.peers)
            ? links.peers
            : Array.isArray(links.links)
              ? links.links
              : [];
        var events = parts[4] && Array.isArray(parts[4].events) ? parts[4].events : [];
        panel.innerHTML =
          "<div class=\"d-flex justify-content-between gap-2 mb-2\"><h3 class=\"h6 mb-0\">" +
          esc(svc.label || sid) +
          " on " +
          esc(node.label || node.node_id || "host") +
          "</h3><button type=\"button\" class=\"btn btn-sm btn-outline-secondary\" id=\"fleet-cluster-detail-close\">Close</button></div>" +
          "<p class=\"small mb-2\">" +
          esc(svc.description || "") +
          "</p>" +
          "<p class=\"small text-body-secondary mb-2\">Host path " +
          esc(node.active_path || "public") +
          ". Fleet does not store a per-service local versus public request split.</p>" +
          llm +
          "<h4 class=\"h6\">Containers</h4><p class=\"small\">" +
          cHtml +
          "</p>" +
          "<h4 class=\"h6\">Jobs for this service</h4>" +
          jobTable(matched) +
          "<h4 class=\"h6 mt-3\">Other recent jobs on this host</h4>" +
          jobTable(other) +
          "<div id=\"fleet-cluster-job-detail\" class=\"small mt-2\"></div>" +
          "<h4 class=\"h6 mt-3\">Host telemetry</h4><p class=\"small text-body-secondary\">Host samples, not per-service counters. 1h rows: " +
          esc(String(((parts[1] && (parts[1].samples || parts[1].rows)) || []).length)) +
          " · 24h rows: " +
          esc(String(((parts[2] && (parts[2].samples || parts[2].rows)) || []).length)) +
          "</p>" +
          "<h4 class=\"h6\">Host links</h4><p class=\"small fleet-mono\">" +
          esc(linkRows.length ? JSON.stringify(linkRows.slice(0, 3)) : "No link samples in this response.") +
          "</p>" +
          "<h4 class=\"h6\">Host request guard events (1h)</h4><p class=\"small text-body-secondary\">" +
          esc(String(events.length)) +
          " events. These are Fleet guard decisions for the host, not product traffic.</p>";
      })
      .catch(function (e) {
        panel.innerHTML = "<p class=\"text-danger small mb-0\">" + esc(String(e)) + "</p>";
      });
  }

  function openJobDetail(scope, peerId, jobId) {
    var box = document.getElementById("fleet-cluster-job-detail");
    if (!box || !jobId) return;
    var path =
      scope === "peer" && peerId
        ? "/v1/remote-peers/" + encodeURIComponent(peerId) + "/jobs/" + encodeURIComponent(jobId)
        : "/v1/jobs/" + encodeURIComponent(jobId);
    box.textContent = "Loading job…";
    fleetApi(path)
      .then(function (r) { return r.json(); })
      .then(function (doc) {
        var job = doc && doc.job ? doc.job : doc;
        var argvText = job.argv_preview || (Array.isArray(job.argv) ? job.argv.join(" ") : "");
        var errText = String(job.stderr || "").slice(0, 400);
        var outText = String(job.stdout || "").slice(0, 400);
        box.innerHTML =
          "<div class=\"border rounded p-2\"><div class=\"fleet-mono\">" +
          esc(job.id || jobId) +
          "</div><div>status " +
          esc(job.status || "") +
          " · exit " +
          esc(job.exit_code != null ? String(job.exit_code) : "—") +
          " · kind " +
          esc(job.kind || "—") +
          "</div><div class=\"text-body-secondary\">" +
          esc(argvText) +
          "</div>" +
          (outText ? "<pre class=\"small mb-1\">" + esc(outText) + "</pre>" : "") +
          (errText ? "<pre class=\"small text-danger mb-0\">" + esc(errText) + "</pre>" : "") +
          "</div>";
      })
      .catch(function (e) {
        box.textContent = String(e);
      });
  }

  function postSvcAction(btn, action) {
    var sid = btn.getAttribute("data-svc-id");
    var scope = btn.getAttribute("data-node-scope") || "local";
    var peerId = btn.getAttribute("data-peer-id") || "";
    var label = btn.getAttribute("data-node-label") || "";
    if (!sid) return;
    if (action === "stop") {
      var typed = window.prompt(
        "Stop service " + sid + " on " + (label || scope) + ". Type the service id to continue."
      );
      if (typed !== sid) return;
      startStepUp({
        action: "stop_service",
        service_id: sid,
        scope: scope,
        peer_id: peerId,
        confirm: typed,
      }).catch(function (e) {
        setClusterMsg(String(e));
      });
      return;
    }
    var path = svcActionPath(scope, peerId, sid, action);
    var msgEl = document.querySelector('.fleet-cluster-svc-msg[data-svc-id="' + sid + '"]');
    fleetApi(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" })
      .then(function (res) {
        return res.json().then(function (doc) {
          return { res: res, doc: doc };
        });
      })
      .then(function (out) {
        if (msgEl) {
          msgEl.textContent = out.res.ok && out.doc && out.doc.ok !== false ? action + " ok" : action + " failed";
        }
        return refreshCluster(true);
      })
      .catch(function (e) {
        if (msgEl) msgEl.textContent = String(e);
      });
  }

  function deleteHost(btn) {
    var peerId = btn.getAttribute("data-peer-id") || "";
    var label = btn.getAttribute("data-node-label") || peerId;
    var node = findNode("peer", peerId);
    var services = ((node && node.services) || [])
      .map(function (svc) { return svc.id; })
      .join(", ");
    var typed = window.prompt(
      "Unlink " +
        label +
        " from this Fleet. The remote host keeps running. Local " +
        (btn.getAttribute("data-local-url") || "—") +
        " · public " +
        (btn.getAttribute("data-public-url") || "—") +
        ". Services that will leave this page: " +
        (services || "none") +
        ". Type the peer id " +
        peerId +
        " to continue."
    );
    if (typed !== peerId) return;
    startStepUp({ action: "unlink_peer", peer_id: peerId, confirm: typed }).catch(function (e) {
      setClusterMsg(String(e));
    });
  }

  function cleanupHost(btn) {
    var scope = btn.getAttribute("data-node-scope") || "local";
    var peerId = btn.getAttribute("data-peer-id") || "";
    var label = btn.getAttribute("data-node-label") || scope;
    var invPath = scopedPath(scope, peerId, "/v1/admin/cleanup-inventory", "/admin/cleanup-inventory");
    var cleanPath = scopedPath(scope, peerId, "/v1/admin/cleanup", "/admin/cleanup");
    setClusterMsg("Loading cleanup inventory for " + label + "…");
    fleetApi(invPath)
      .then(function (r) { return r.json(); })
      .then(function (inv) {
        var targets = {};
        CLEANUP_TARGETS.forEach(function (key) {
          targets[key] = {};
        });
        return fleetApi(cleanPath, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ dry_run: true, targets: targets }),
        }).then(function (r) {
          return r.json().then(function (dry) {
            return { inv: inv, dry: dry };
          });
        });
      })
      .then(function (out) {
        var hostKey = peerId || "local";
        var typed = window.prompt(
          "Safe cleanup on " +
            label +
            ". Dry run: " +
            JSON.stringify(out.dry).slice(0, 400) +
            ". Type " +
            hostKey +
            " to apply the existing safe cleanup targets."
        );
        if (typed !== hostKey) {
          setClusterMsg("Cleanup cancelled.");
          return;
        }
        return startStepUp({
          action: "cleanup",
          scope: scope,
          peer_id: peerId,
          confirm: typed,
          targets: (function () {
            var targets = {};
            CLEANUP_TARGETS.forEach(function (key) { targets[key] = {}; });
            return targets;
          })(),
        });
      })
      .catch(function (e) {
        setClusterMsg(String(e));
      });
  }

  function startPoll() {
    stopPoll();
    if (!clusterTabActive) return;
    pollTimer = window.setInterval(function () {
      refreshCluster(false);
    }, POLL_MS);
  }

  function stopPoll() {
    if (pollTimer != null) {
      window.clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  function onTabShown() {
    clusterTabActive = true;
    refreshCluster(false).then(startPoll);
  }

  function onTabHidden() {
    clusterTabActive = false;
    stopPoll();
  }

  function wireTab() {
    var btn = document.getElementById("fleet-tab-cluster-btn");
    var pane = document.getElementById("fleet-tab-cluster");
    if (!btn || !pane || typeof bootstrap === "undefined") return;
    btn.addEventListener("shown.bs.tab", onTabShown);
    document.querySelectorAll("#fleet-admin-tablist .nav-link").forEach(function (link) {
      if (link === btn) return;
      link.addEventListener("shown.bs.tab", function () {
        if (document.getElementById("fleet-console-root")) return;
        onTabHidden();
      });
    });
    if (pane.classList.contains("active") && pane.classList.contains("show")) onTabShown();
    if (document.getElementById("fleet-console-root")) onTabShown();
    var ref = document.getElementById("fleet-cluster-refresh-btn");
    if (ref) {
      ref.addEventListener("click", function () {
        refreshCluster(true);
      });
    }
    document.addEventListener("click", function (ev) {
      var t = ev.target;
      if (!t || !t.classList) return;
      if (t.classList.contains("fleet-cluster-start")) {
        ev.preventDefault();
        postSvcAction(t, "start");
      } else if (t.classList.contains("fleet-cluster-stop")) {
        ev.preventDefault();
        ev.stopPropagation();
        postSvcAction(t, "stop");
      } else if (t.classList.contains("fleet-cluster-delete-host")) {
        ev.preventDefault();
        deleteHost(t);
      } else if (t.classList.contains("fleet-cluster-cleanup")) {
        ev.preventDefault();
        cleanupHost(t);
      } else if (t.classList.contains("fleet-cluster-job")) {
        ev.preventDefault();
        openJobDetail(t.getAttribute("data-node-scope") || "local", t.getAttribute("data-peer-id") || "", t.getAttribute("data-job-id") || "");
      } else if (t.id === "fleet-cluster-detail-close") {
        var panel = document.getElementById("fleet-cluster-detail");
        if (panel) panel.hidden = true;
      } else {
        var row = t.closest ? t.closest(".fleet-cluster-svc-row") : null;
        if (row && !t.closest(".fleet-cluster-actions")) {
          openServiceDetail(
            row.getAttribute("data-node-scope") || "local",
            row.getAttribute("data-peer-id") || "",
            row.getAttribute("data-svc-id") || ""
          );
        }
      }
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", wireTab);
  } else {
    wireTab();
  }
})();