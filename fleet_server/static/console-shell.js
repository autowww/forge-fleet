/* Fleet admin console shell: hash routes, live cluster/snapshot, legacy panes. */
(function () {
  "use strict";

  var E = window.FleetConsoleEvidence;
  var V = window.FleetConsoleViews;
  var O = window.FleetConsoleOps;
  var PAGES = ["overview", "nodes", "services", "containers", "jobs", "topology", "capacity", "operations", "benchmarks", "db-audits"];
  var LEGACY = {
    overview: "fleet-tab-overview-btn",
    jobs: "fleet-tab-jobs-btn",
    capacity: "fleet-tab-capacity-btn",
    benchmarks: "fleet-tab-benchmarks-btn",
    services: "fleet-tab-services-btn",
    containers: "fleet-tab-containers-btn",
    topology: "fleet-tab-graph-btn",
    operations: "fleet-tab-apps-btn",
    nodes: "fleet-tab-overview-btn",
    "db-audits": "fleet-tab-db-audits-btn",
  };
  var state = {
    page: "overview",
    scope: "All",
    viewMode: "",
    filter: "All",
    term: "",
    mapMode: "map",
    selectedNode: "",
    cluster: null,
    snapshot: null,
    reviewed: [],
    activity: [],
  };
  var pollTimer = null;

  function $(id) {
    return document.getElementById(id);
  }

  function authHeaders() {
    var t = (localStorage.getItem("forgeFleetAdminToken") || "").trim();
    var h = { Accept: "application/json" };
    if (t) h.Authorization = "Bearer " + t;
    return h;
  }

  function fleetApi(path) {
    return fetch(path, { headers: authHeaders(), cache: "no-store" }).then(function (res) {
      return res.json().then(function (doc) {
        return { res: res, doc: doc };
      });
    });
  }

  function parseHash() {
    var raw = (location.hash || "#overview").replace(/^#/, "");
    var parts = raw.split("?");
    var page = parts[0] || "overview";
    if (page === "cluster" || page === "graph") page = page === "graph" ? "topology" : "overview";
    if (page === "apps") page = "operations";
    if (PAGES.indexOf(page) < 0) page = "overview";
    var params = new URLSearchParams(parts[1] || "");
    state.page = page;
    state.scope = params.get("node") || "All";
    state.viewMode = params.get("view") || "";
    state.filter = params.get("filter") || "All";
  }

  function writeHash(replace) {
    var params = new URLSearchParams();
    if (state.scope && state.scope !== "All") params.set("node", state.scope);
    if (state.viewMode) params.set("view", state.viewMode);
    if (state.filter && state.filter !== "All") params.set("filter", state.filter);
    var h = "#" + state.page + (params.toString() ? "?" + params.toString() : "");
    if (location.hash !== h) {
      try {
        history[replace ? "replaceState" : "pushState"](null, "", h);
      } catch (_e) {
        location.hash = h;
      }
    }
  }

  function showLegacy(btnId) {
    var btn = $(btnId);
    if (btn && window.bootstrap && window.bootstrap.Tab) {
      window.bootstrap.Tab.getOrCreateInstance(btn).show();
    }
  }

  function placeLegacy() {
    var page = state.page;
    var content = $("fleet-admin-tab-content");
    if (content) {
      content.classList.toggle("fleet-console-jobs-processes", page === "nodes" && state.viewMode === "Host processes");
    }
    document.querySelectorAll("#fleet-admin-tab-content .tab-pane").forEach(function (pane) {
      pane.classList.remove("fleet-console-legacy-show");
    });
    var showIds = [];
    if (page === "overview") showIds.push("fleet-tab-overview");
    if (page === "jobs" || (page === "nodes" && state.viewMode === "Host processes")) showIds.push("fleet-tab-jobs");
    if (page === "capacity") showIds.push("fleet-tab-capacity");
    if (page === "benchmarks") showIds.push("fleet-tab-benchmarks");
    if (page === "containers" && (state.viewMode === "Types" || state.viewMode === "Templates")) showIds.push("fleet-tab-containers");
    if ((page === "topology" && (state.viewMode === "Graph" || !state.viewMode)) || (page === "services" && state.viewMode === "Heartbeats")) {
      if (page === "topology" && state.viewMode === "Graph") showIds.push("fleet-tab-graph");
      if (page === "services" && state.viewMode === "Heartbeats") showIds.push("fleet-tab-graph");
    }
    if (page === "operations" && state.viewMode === "Catalog") showIds.push("fleet-tab-apps");
    if (page === "services" || page === "operations" || page === "nodes") showIds.push("fleet-tab-cluster");
    if (page === "db-audits") showIds.push("fleet-tab-db-audits");
    showIds.forEach(function (id) {
      var pane = $(id);
      if (pane) pane.classList.add("fleet-console-legacy-show");
    });
    var clusterPane = $("fleet-tab-cluster");
    if (clusterPane) {
      clusterPane.classList.toggle("fleet-console-cluster-detail-only", page === "services" || page === "operations" || page === "nodes");
    }
  }

  function renderNav() {
    document.querySelectorAll("#fleet-console-nav [data-console-page]").forEach(function (btn) {
      var on = btn.getAttribute("data-console-page") === state.page;
      btn.classList.toggle("active", on);
      btn.setAttribute("aria-selected", on ? "true" : "false");
      btn.tabIndex = on ? 0 : -1;
    });
  }

  function renderMeta() {
    var meta = $("fleet-console-meta");
    if (!meta) return;
    var parts = ["observed " + E.fmtObserved(state.cluster)];
    if (state.cluster && state.cluster.cached) {
      parts.push("cached " + (state.cluster.cache_age_s != null ? state.cluster.cache_age_s + "s" : "?"));
    }
    meta.textContent = parts.join(" · ");
  }

  function render() {
    renderNav();
    renderMeta();
    var panel = $("fleet-console-panel");
    if (!panel) return;
    var html = "";
    if (state.page === "overview") html = V.overview(state);
    else if (state.page === "nodes") html = V.nodesView(state);
    else if (state.page === "services") html = V.servicesView(state);
    else if (state.page === "containers") html = V.containersView(state);
    else if (state.page === "topology") html = V.topologyView(state);
    else if (state.page === "operations") html = O.operationsView(state);
    else if (state.page === "jobs") html = O.jobsIntro(state);
    else if (state.page === "capacity") html = O.capacityIntro(state);
    else if (state.page === "benchmarks") html = '<p class="small text-body-secondary">Performance Intelligence studio. Runs stay on this Benchmarks view.</p>';
    else if (state.page === "db-audits") html = "";
    panel.innerHTML = html;
    placeLegacy();
    showLegacy(LEGACY[state.page] || "fleet-tab-overview-btn");
    if (state.page === "db-audits" && window.dbAudits) { window.dbAudits.onActivate(); }
    if (state.page === "topology" && state.viewMode === "Graph") showLegacy("fleet-tab-graph-btn");
    if (state.page === "containers" && state.viewMode !== "Running" && state.viewMode) {
      showLegacy("fleet-tab-containers-btn");
      var typesBtn = $("fleet-types-reload-btn");
      if (typesBtn) typesBtn.click();
    }
    if (state.page === "operations" && state.viewMode === "Catalog") showLegacy("fleet-tab-apps-btn");
    if (state.page === "nodes" && state.viewMode === "Host processes") showLegacy("fleet-tab-jobs-btn");
  }

  function refresh(force) {
    var q = force ? "?refresh=1" : "";
    return Promise.all([
      fleetApi("/v1/cluster" + q),
      fleetApi("/v1/admin/snapshot?jobs_limit=10"),
    ])
      .then(function (parts) {
        if (parts[0].res.ok && parts[0].doc && parts[0].doc.ok) state.cluster = parts[0].doc;
        if (parts[1].res.ok && parts[1].doc) state.snapshot = parts[1].doc;
        render();
      })
      .catch(function (e) {
        var msg = $("fleet-console-msg");
        if (msg) msg.textContent = String(e);
      });
  }

  function go(page, extra) {
    extra = extra || {};
    state.page = page;
    if (extra.scope != null) state.scope = extra.scope;
    if (extra.viewMode != null) state.viewMode = extra.viewMode;
    if (extra.filter != null) state.filter = extra.filter;
    if (extra.node) state.selectedNode = extra.node;
    writeHash(false);
    render();
  }

  function onClick(ev) {
    var t = ev.target.closest ? ev.target.closest("[data-console-page],[data-console-go],[data-console-map],[data-console-mode],[data-console-node],[data-console-close],[data-console-issue],[data-console-settings],[data-console-export]") : null;
    if (!t) return;
    if (t.hasAttribute("data-console-page")) {
      ev.preventDefault();
      state.term = "";
      state.filter = "All";
      state.viewMode = "";
      go(t.getAttribute("data-console-page"));
      return;
    }
    if (t.hasAttribute("data-console-go")) {
      ev.preventDefault();
      var modeGo = t.getAttribute("data-console-mode-go");
      go(t.getAttribute("data-console-go"), { viewMode: modeGo || "" });
      return;
    }
    if (t.hasAttribute("data-console-map")) {
      state.mapMode = t.getAttribute("data-console-map");
      render();
      return;
    }
    if (t.hasAttribute("data-console-mode")) {
      state.viewMode = t.getAttribute("data-console-mode");
      writeHash(false);
      render();
      return;
    }
    if (t.hasAttribute("data-console-node")) {
      state.selectedNode = t.getAttribute("data-console-node");
      if (state.page !== "nodes") go("nodes", { node: state.selectedNode });
      else render();
      return;
    }
    if (t.hasAttribute("data-console-close")) {
      state.selectedNode = "";
      render();
      return;
    }
    if (t.hasAttribute("data-console-issue")) {
      var id = t.getAttribute("data-console-issue");
      if (state.reviewed.indexOf(id) < 0) state.reviewed.push(id);
      state.activity.unshift({ title: "Reviewed " + id, kind: "Review", time: new Date().toLocaleTimeString() });
      go(t.getAttribute("data-console-go") || "overview");
      return;
    }
    if (t.hasAttribute("data-console-settings")) {
      var settings = $("fleet-connect-wizard-btn");
      if (settings) settings.click();
      return;
    }
    if (t.hasAttribute("data-console-export")) {
      O.exportInventory(state, t.getAttribute("data-console-export"));
    }
  }

  function onInput(ev) {
    var t = ev.target;
    if (!t) return;
    if (t.hasAttribute("data-console-term")) {
      state.term = t.value || "";
      render();
      var again = document.querySelector("[data-console-term]");
      if (again) {
        again.focus();
        again.setSelectionRange(again.value.length, again.value.length);
      }
    }
    if (t.hasAttribute("data-console-scope")) {
      state.scope = t.value || "All";
      writeHash(false);
      render();
    }
    if (t.hasAttribute("data-console-filter")) {
      state.filter = t.value || "All";
      writeHash(false);
      render();
    }
  }

  function onKey(ev) {
    if ((ev.ctrlKey || ev.metaKey) && String(ev.key).toLowerCase() === "k") {
      ev.preventDefault();
      var box = $("fleet-console-search");
      if (box) box.focus();
    }
    var nav = $("fleet-console-nav");
    if (!nav || !nav.contains(document.activeElement)) return;
    if (ev.key !== "ArrowRight" && ev.key !== "ArrowLeft") return;
    var buttons = Array.prototype.slice.call(nav.querySelectorAll("[data-console-page]"));
    var i = buttons.indexOf(document.activeElement);
    if (i < 0) return;
    ev.preventDefault();
    var next = buttons[(i + (ev.key === "ArrowRight" ? 1 : buttons.length - 1)) % buttons.length];
    next.focus();
  }

  function wireSearch() {
    var box = $("fleet-console-search");
    var panel = $("fleet-console-search-panel");
    if (!box || !panel) return;
    box.addEventListener("input", function () {
      var hits = O.searchHits(state, box.value);
      if (!hits.length) {
        panel.hidden = true;
        panel.innerHTML = "";
        return;
      }
      panel.hidden = false;
      panel.innerHTML = hits
        .map(function (hit) {
          return (
            '<button type="button" class="dropdown-item" data-console-go="' +
            E.esc(hit.go) +
            '"' +
            (hit.node ? ' data-console-node="' + E.esc(hit.node) + '"' : "") +
            ">" +
            E.esc(hit.label) +
            "</button>"
          );
        })
        .join("");
    });
  }

  function boot() {
    if (!$("fleet-console-root")) return;
    document.body.classList.add("fleet-console-on");
    parseHash();
    writeHash(true);
    document.addEventListener("click", onClick);
    document.addEventListener("input", onInput);
    document.addEventListener("change", onInput);
    document.addEventListener("keydown", onKey);
    window.addEventListener("hashchange", function () {
      parseHash();
      render();
    });
    var ref = $("fleet-console-refresh-btn");
    if (ref) ref.addEventListener("click", function () { refresh(true); });
    wireSearch();
    render();       /* show skeleton / initial pane immediately before API calls return */
    refresh(false); /* async — fills in data when ready */
    pollTimer = window.setInterval(function () { refresh(false); }, 10000);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})();
