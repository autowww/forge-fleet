/* Fleet console evidence helpers: unknown inventory is never zero. */
(function (root) {
  "use strict";

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function checks(node) {
    return node && node.checks && typeof node.checks === "object" ? node.checks : {};
  }

  function checkOk(node, name) {
    var row = checks(node)[name];
    if (row && typeof row === "object") return row.ok === true;
    if (name === "services") return Array.isArray(node && node.services);
    if (name === "containers") {
      var st = node && node.container_stats;
      return !!(st && st.ok && Array.isArray(st.containers));
    }
    if (name === "capacity") return !!(node && node.capacity);
    if (name === "presence") return Array.isArray(node && node.presence);
    return !!(node && node.ok);
  }

  function checkError(node, name) {
    var row = checks(node)[name];
    if (row && row.error) return String(row.error);
    var errors = (node && node.errors) || [];
    return errors.length ? String(errors[0]) : "";
  }

  function reporting(node) {
    return checkOk(node, "capacity") || checkOk(node, "services") || checkOk(node, "containers");
  }

  function servicesOf(node) {
    return checkOk(node, "services") && Array.isArray(node.services) ? node.services : null;
  }

  function containersOf(node) {
    if (!checkOk(node, "containers")) return null;
    var st = node.container_stats || {};
    return Array.isArray(st.containers) ? st.containers : [];
  }

  function presenceOf(node) {
    return checkOk(node, "presence") && Array.isArray(node.presence) ? node.presence : null;
  }

  function capOf(node) {
    return checkOk(node, "capacity") && node.capacity && typeof node.capacity === "object" ? node.capacity : null;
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

  function fmtObserved(doc) {
    var iso = doc && (doc.observed_at_iso || "");
    if (iso) {
      var d = new Date(iso);
      if (!isNaN(d.getTime())) {
        return d.toLocaleString(undefined, { timeZoneName: "short" });
      }
    }
    if (doc && doc.observed_at) {
      var d2 = new Date(Number(doc.observed_at) * 1000);
      if (!isNaN(d2.getTime())) return d2.toLocaleString(undefined, { timeZoneName: "short" });
    }
    return "—";
  }

  function serviceState(svc) {
    var st = (svc && svc.status) || {};
    var err = st.last_error ? String(st.last_error) : "";
    var running = st.services_running;
    var total = st.services_total;
    var r = Number(running);
    var t = Number(total);
    if (err && (!isFinite(t) || t <= 0 || st.ps_ok === false)) return "Error";
    if (!isFinite(t) || t <= 0) return err ? "Error" : "Registered";
    if (!isFinite(r) || r <= 0) return "Stopped";
    if (r >= t) return "Running";
    return "Partial";
  }

  function componentCounts(svc) {
    var st = (svc && svc.status) || {};
    if (st.last_error && (st.services_total == null || Number(st.services_total) <= 0)) return "Unknown";
    if (st.services_running == null && st.services_total == null) return "—";
    return String(st.services_running != null ? st.services_running : "—") + " / " + String(st.services_total != null ? st.services_total : "—");
  }

  function serviceContainerMap(node) {
    var map = {};
    (servicesOf(node) || []).forEach(function (svc) {
      var sid = String(svc.id || "");
      var st = svc.status || {};
      if (!sid || !Array.isArray(st.services)) return;
      st.services.forEach(function (row) {
        var name = String((row && row.name) || "").trim();
        if (name) map[name] = sid;
      });
    });
    return map;
  }

  function nodeKey(node) {
    return node && node.scope === "peer" ? String(node.peer_id || node.label || "") : "local";
  }

  function nodeLabel(node) {
    return String((node && (node.label || node.node_id || node.peer_id)) || "node");
  }

  function coverage(nodes) {
    var registered = (nodes || []).length;
    var reportingN = 0;
    var cores = 0;
    var ramMb = 0;
    var gpuN = 0;
    var containers = 0;
    var services = 0;
    var runningSvc = 0;
    var errorSvc = 0;
    var stoppedSvc = 0;
    (nodes || []).forEach(function (node) {
      if (reporting(node)) reportingN += 1;
      var cap = capOf(node);
      if (cap) {
        if (cap.cpu && cap.cpu.cores_logical) cores += Number(cap.cpu.cores_logical) || 0;
        if (cap.memory && cap.memory.total_mb) ramMb += Number(cap.memory.total_mb) || 0;
        if (Array.isArray(cap.gpu)) gpuN += cap.gpu.length;
      }
      var svcs = servicesOf(node);
      if (svcs) {
        services += svcs.length;
        svcs.forEach(function (svc) {
          var st = serviceState(svc);
          if (st === "Running") runningSvc += 1;
          else if (st === "Error") errorSvc += 1;
          else if (st === "Stopped") stoppedSvc += 1;
        });
      }
      var cons = containersOf(node);
      if (cons) containers += cons.length;
    });
    return {
      registered: registered,
      reporting: reportingN,
      cores: cores,
      ramGiB: Math.round(ramMb / 1024),
      gpus: gpuN,
      containers: containers,
      services: services,
      runningSvc: runningSvc,
      errorSvc: errorSvc,
      stoppedSvc: stoppedSvc,
    };
  }

  function flattenServices(nodes) {
    var rows = [];
    (nodes || []).forEach(function (node) {
      var svcs = servicesOf(node);
      if (!svcs) return;
      svcs.forEach(function (svc) {
        rows.push({ node: node, svc: svc, state: serviceState(svc) });
      });
    });
    return rows;
  }

  function flattenContainers(nodes) {
    var rows = [];
    (nodes || []).forEach(function (node) {
      var cons = containersOf(node);
      if (!cons) return;
      var map = serviceContainerMap(node);
      cons.forEach(function (c) {
        var name = String(c.container_name || "");
        rows.push({
          node: node,
          container: c,
          name: name,
          serviceId: map[name] || "",
          linked: !!map[name],
        });
      });
    });
    return rows;
  }

  function flattenPresence(nodes) {
    var rows = [];
    (nodes || []).forEach(function (node) {
      var list = presenceOf(node);
      if (!list) return;
      list.forEach(function (inst) {
        rows.push({ node: node, inst: inst });
      });
    });
    return rows;
  }

  function unknownNodes(nodes) {
    return (nodes || []).filter(function (node) {
      return !checkOk(node, "capacity") || !checkOk(node, "services") || !checkOk(node, "containers");
    });
  }

  root.FleetConsoleEvidence = {
    esc: esc,
    checks: checks,
    checkOk: checkOk,
    checkError: checkError,
    reporting: reporting,
    servicesOf: servicesOf,
    containersOf: containersOf,
    presenceOf: presenceOf,
    capOf: capOf,
    fmtPct: fmtPct,
    fmtBytes: fmtBytes,
    fmtObserved: fmtObserved,
    serviceState: serviceState,
    componentCounts: componentCounts,
    serviceContainerMap: serviceContainerMap,
    nodeKey: nodeKey,
    nodeLabel: nodeLabel,
    coverage: coverage,
    flattenServices: flattenServices,
    flattenContainers: flattenContainers,
    flattenPresence: flattenPresence,
    unknownNodes: unknownNodes,
  };
})(window);
