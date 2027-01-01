/**
 * db-schema-map.js — schema map for the Fleet DB audits panel.
 *
 * build(schema)  → pure: classify tables, detect areas, choose a layout per group, pack.
 * mount(el, schema, opts) → render the built map with pan, zoom, search and highlighting.
 *
 * Roles and areas are inferred from names, keys and size. Every inference keeps its
 * reason so the UI can show why a table was placed where it is.
 */
(function (root, factory) {
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.DbSchemaMap = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  var ROLES = {
    core:       { label: "Core entity",      hint: "What other tables point at" },
    data:       { label: "Data",             hint: "Detailed records and measurements" },
    summary:    { label: "Summary",          hint: "Totals, statistics and snapshots built from data" },
    dictionary: { label: "Dictionary",       hint: "Codes and allowed values" },
    junction:   { label: "Junction",         hint: "Joins two tables many-to-many" },
    process:    { label: "Runs & state",     hint: "Jobs, queues, status and progress" },
    history:    { label: "Events & history", hint: "Changes and events over time" },
    config:     { label: "Settings",         hint: "Configuration and metadata" },
    legacy:     { label: "Old or backup",    hint: "Replaced by a newer version, or a saved copy" }
  };

  /* First match wins. Databases with other naming fall back to keys, then shared prefixes. */
  var DOMAINS = [
    ["broker",      "Broker account",            /^broker_/],
    ["models",      "Models & trading",          /^(cm_(trading|mlx|model|ticker_model|policy|probability|operator)|rt_learn|ref_data_split)/],
    ["quality",     "Quality & KPIs",            /^(miq_|ref_miq|kpi_|ref_kpi|coverage_kpi)/],
    ["attribution", "Attribution & periods",     /^(cm_attr|cm_instrument_period|ref_attribution|ref_rollup_metric|ref_derived_metric|ref_instrument_)/],
    ["patterns",    "Patterns & motifs",         /^(cm_(pattern|motif|label|lifecycle|cluster|bar|occurrence|stage)|ref_pattern|ref_candle)/],
    ["pipeline",    "Pipeline control",          /^(cm_pipeline|cm_frontier|rollup_refresh|materialize|param_coverage|pipeline_)/],
    ["narrative",   "Narrative & news",          /^(narrative|sec_|ref_narrative|ref_novelty|market_news|analyst|issuer_tone)/],
    ["filings",     "Issuers, filings & facts",  /^(issuer|filing|ref_fact|ref_sec|ref_filing|ref_xbrl|observations|ref_observation|ref_fiscal|ref_claim|ref_derivation|ref_value_unit|ref_period_type|canonical_|ref_canonical|ticker_fiscal)/],
    ["harvest",     "Harvest & ingest",          /^(harvest|ibkr|ingest|hydration|enrichment|event_harvest|price_harvest|open_data|etf_seeker|ref_ingest|ref_job|ticker_ibkr)/],
    ["prices",      "Prices & bars",             /^(stock_|index_bar|bar_source|ref_bar|ref_chart_interval|ref_interval|ref_rollup_source|ref_anchor|rth_|ops_nvda|macro_|corporate_events|market_operational|time_series)/],
    ["identity",    "Instruments & listings",    /^(dim_|ticker_(listing|primary|reference|trading)|ref_market|ref_index|legacy_ticker|virtual_etf|instrument|listing|venue|provider|connector|source_(instrument|symbol))/],
    ["knowledge",   "Knowledge base",            /^(entit|page|blocks|relationship|wiki|change_set|evidence)/],
    ["research",    "Research & screening",      /^(scenario|hypoth|historical_exp|experiment|effect_|research|watch|universe|screen|ref_screen|ticker_screen|analysis_runs)/],
    ["platform",    "Platform & operations",     /^(studio|http_|storage|schema_migrations|meta$|analytics|data_rev)/]
  ];

  var WORDS = {
    config:  ["settings", "config", "credentials", "overrides", "controls", "meta", "migrations", "users", "catalog"],
    process: ["run", "runs", "job", "jobs", "queue", "lease", "attempts", "state", "status", "probe", "sync", "cursor",
              "gate", "retry", "tasks", "audit", "unscored", "cache", "scope", "session", "sessions", "empty", "fingerprint"],
    history: ["history", "event", "events", "revision", "revisions", "rev", "change", "changes", "ops", "alerts", "annotations", "message"],
    summary: ["daily", "day", "hour", "week", "month", "quarter", "stat", "stats", "summary", "count", "counts", "snapshot",
              "snapshots", "header", "metrics", "1m", "1h", "1d", "coverage", "completion", "calibration", "dist", "scorecard", "quality"]
  };
  var GRAINS = ["1m", "hour", "1h", "day", "1d", "daily", "week", "month", "quarter", "year"];

  function keyOf(t) { return t.schema + "." + t.table; }
  function shortName(k) { return k.replace(/^public\./, ""); }
  function tokens(name) { return name.split("_").filter(function (x) { return x && !/^v\d+$/.test(x); }); }
  function sameSet(a, b) {
    return a.length === b.length && a.every(function (x) { return b.indexOf(x) >= 0; });
  }
  function uniq(a) { return a.filter(function (x, i) { return a.indexOf(x) === i; }); }

  function singular(w) { return w.replace(/ies$/, "y").replace(/([^su])s$/, "$1"); }
  function endsWithStem(table, stem) {
    return ("_" + tokens(table).map(singular).join("_")).endsWith("_" + tokens(stem).map(singular).join("_"));
  }

  /* ── Links ─────────────────────────────────────────────── */
  function buildLinks(schema, by) {
    var links = [];
    (schema.fks || []).forEach(function (e) {
      var t = by[e.from];
      if (!t || !by[e.to]) return; /* partition children repeat their parent's key */
      var cols = e.from_cols || [];
      var one = cols.length && (sameSet(cols, t.pk || []) ||
        (t.uks || []).some(function (u) { return sameSet(cols, u); }));
      links.push({ from: e.from, to: e.to, cols: cols, toCols: e.to_cols || [], name: e.name,
        card: one ? "1:1" : "1:N", likely: false });
    });

    /* Likely links: the same column name already points at one table elsewhere. */
    var learned = {};
    links.forEach(function (l) {
      if (l.cols.length !== 1) return;
      var c = l.cols[0];
      (learned[c] = learned[c] || {})[l.to + "|" + l.toCols[0]] = true;
    });
    Object.keys(by).forEach(function (k) {
      var pk = by[k].pk || [];
      if (pk.length === 1 && /_(id|key|code)$/.test(pk[0]) && !learned[pk[0]]) {
        (learned["?" + pk[0]] = learned["?" + pk[0]] || {})[k + "|" + pk[0]] = true;
      }
    });
    function typeOf(k, c) {
      var hit = (by[k].cols || []).filter(function (x) { return x.n === c; })[0];
      return hit ? hit.t : "";
    }
    Object.keys(by).forEach(function (k) {
      (by[k].cols || []).forEach(function (c) {
        if (!/_(id|key|code)$/.test(c.n)) return;
        if (links.some(function (l) { return l.from === k && l.cols.indexOf(c.n) >= 0; })) return;
        var owners = Object.keys(learned[c.n] || learned["?" + c.n] || {});
        if (owners.length !== 1) return;
        var target = owners[0].split("|"), stem = c.n.replace(/_(id|key|code)$/, "");
        if (target[0] === k || typeOf(target[0], target[1]) !== c.t) return;
        /* Guess only when one table can be meant: three *_status tables make status_id ambiguous. */
        var known = links.filter(function (l) { return !l.likely && l.to === target[0] && l.cols[0] === c.n; }).length >= 3;
        var named = Object.keys(by).filter(function (o) { return endsWithStem(by[o].table, stem); });
        var exact = endsWithStem(stem, by[target[0]].table.replace(/^(ref|dim|lookup)_/, ""));
        if (!known && !exact && (named.length !== 1 || named[0] !== target[0])) return;
        /* entity_type + entity_id means the id can point at several tables. */
        if ((by[k].cols || []).some(function (o) { return o.n === stem + "_type" || o.n === stem + "_type_id" || o.n === stem + "_kind"; })) return;
        var unique = sameSet([c.n], by[k].pk || []);
        links.push({ from: k, to: target[0], cols: [c.n], toCols: [target[1]], name: "",
          card: unique ? "1:1" : "1:N", likely: true });
      });
    });
    return links;
  }

  /* ── Roles ─────────────────────────────────────────────── */
  function classify(t, k, by, links) {
    var name = t.table, tk = tokens(name), last = tk[tk.length - 1] || "", prev = tk[tk.length - 2] || "";
    var out = links.filter(function (l) { return l.from === k && !l.likely; });
    var inn = links.filter(function (l) { return l.to === k && !l.likely; });
    var targets = uniq(out.map(function (l) { return l.to; }));
    var fkCols = [];
    out.forEach(function (l) { fkCols = fkCols.concat(l.cols); });
    var pk = t.pk || [];

    var stem = name.replace(/_v\d+$/, ""), ver = Number((name.match(/_v(\d+)$/) || [0, 1])[1]);
    for (var v = ver + 1; v <= ver + 3; v++) {
      if (by[t.schema + "." + stem + "_v" + v]) return ["legacy", "a newer version exists: " + stem + "_v" + v];
    }
    if (/(^|_)(backup|legacy|hold|old|bak)(_|$)/.test(name)) return ["legacy", "the name marks a saved or legacy copy"];
    if (/^dim_/.test(name)) return ["core", "dimension table (dim_)"];
    if (/^(ref|lkp|lookup|dict|enum)_/.test(name) || /_types?$/.test(name)) return ["dictionary", "the name marks a reference list"];
    if (targets.length >= 2 && ((pk.length >= 2 && pk.every(function (c) { return fkCols.indexOf(c) >= 0; })) ||
        /^(map|mapping|links|relationships)$/.test(last))) {
      return ["junction", "joins " + targets.map(shortName).join(" and ")];
    }
    var order = ["config", "process", "history", "summary"];
    for (var i = 0; i < order.length; i++) {
      if (WORDS[order[i]].indexOf(last) >= 0) return [order[i], "the name ends in “" + last + "”"];
    }
    if (inn.length && !out.length && (t.cols || []).length <= 4 && t.live_estimate >= 0 && t.live_estimate <= 500) {
      return ["dictionary", "small list used by other tables"];
    }
    if (inn.length) return ["core", inn.length + " foreign key" + (inn.length > 1 ? "s point" : " points") + " here"];
    if (prev === "snapshot") return ["summary", "the name marks a snapshot"];
    return ["data", "holds detailed records"];
  }

  /* ── Areas ─────────────────────────────────────────────── */
  function assignAreas(nodes, links) {
    var all = Object.keys(nodes), titles = {};
    all.forEach(function (k) {
      var n = nodes[k];
      for (var i = 0; i < DOMAINS.length; i++) {
        if (DOMAINS[i][2].test(n.t.table)) {
          n.area = DOMAINS[i][0]; n.areaWhy = "table name"; titles[n.area] = DOMAINS[i][1];
          break;
        }
      }
      if (n.t.schema !== "public" && n.area !== "prices" && /^(ref|compat)$/.test(n.t.schema)) {
        n.area = "identity"; n.areaWhy = "schema “" + n.t.schema + "”"; titles.identity = "Instruments & listings";
      }
    });
    function vote(k, onlyUsers) {
      var score = {};
      links.forEach(function (l) {
        if (l.likely) return;
        var other = l.from === k ? (onlyUsers ? null : l.to) : l.to === k ? l.from : null;
        if (other && nodes[other].area) score[nodes[other].area] = (score[nodes[other].area] || 0) + 1;
      });
      return Object.keys(score).sort(function (a, b) { return score[b] - score[a] || (a < b ? -1 : 1); });
    }
    /* A dictionary used by exactly one area belongs beside its users. */
    all.forEach(function (k) {
      var v = nodes[k].role === "dictionary" ? vote(k, true) : [];
      if (v.length === 1 && v[0] !== nodes[k].area) { nodes[k].area = v[0]; nodes[k].areaWhy = "used only by this area"; }
    });
    for (var pass = 0; pass < 2; pass++) {
      all.forEach(function (k) {
        if (nodes[k].area) return;
        var v = vote(k, false);
        if (v.length) { nodes[k].area = v[0]; nodes[k].areaWhy = "foreign keys"; }
      });
    }
    var groups = {};
    all.forEach(function (k) {
      if (nodes[k].area) return;
      var p = tokens(nodes[k].t.table)[0] || "other";
      (groups[p] = groups[p] || []).push(k);
    });
    Object.keys(groups).forEach(function (p) {
      var big = groups[p].length >= 3, id = big ? "p:" + p : "other";
      titles[id] = big ? p.charAt(0).toUpperCase() + p.slice(1) : "Other tables";
      groups[p].forEach(function (k) { nodes[k].area = id; nodes[k].areaWhy = big ? "shared prefix “" + p + "_”" : "no clear match"; });
    });
    return titles;
  }

  /* ── Group layouts. Each returns {kind,w,h,pos,heads} with pos relative to 0,0 ── */
  var GX = 30, GY = 22;

  function normalise(kind, pos, size, heads) {
    var x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    Object.keys(pos).forEach(function (k) {
      x0 = Math.min(x0, pos[k].x); y0 = Math.min(y0, pos[k].y);
      x1 = Math.max(x1, pos[k].x + size(k).w); y1 = Math.max(y1, pos[k].y + size(k).h);
    });
    (heads || []).forEach(function (h) { x0 = Math.min(x0, h.x); y0 = Math.min(y0, h.y); });
    Object.keys(pos).forEach(function (k) { pos[k].x -= x0; pos[k].y -= y0; });
    (heads || []).forEach(function (h) { h.x -= x0; h.y -= y0; });
    return { kind: kind, w: x1 - x0, h: y1 - y0, pos: pos, heads: heads || [] };
  }

  function starLayout(center, sats, size) {
    var pos = {}, c = size(center), R = 90, ok = false;
    while (!ok && R < 1400) {
      R += 12;
      pos = {};
      pos[center] = { x: -c.w / 2, y: -c.h / 2 };
      sats.forEach(function (k, i) {
        var a = -Math.PI / 2 + (i + (sats.length % 2 ? 0 : 0.5)) * 2 * Math.PI / sats.length, s = size(k);
        pos[k] = { x: Math.cos(a) * R * 1.45 - s.w / 2, y: Math.sin(a) * R - s.h / 2 };
      });
      var ks = Object.keys(pos);
      ok = ks.every(function (a, i) {
        return ks.slice(i + 1).every(function (b) {
          var A = pos[a], B = pos[b], sa = size(a), sb = size(b);
          return A.x + sa.w + 18 <= B.x || B.x + sb.w + 18 <= A.x || A.y + sa.h + 18 <= B.y || B.y + sb.h + 18 <= A.y;
        });
      });
    }
    return normalise("star", pos, size);
  }

  /* Left-to-right tree. dir=-1 mirrors it for the left half of a mind map. */
  function sideTree(roots, kids, size, x, dir, pos) {
    var y = 0;
    function walk(k, px) {
      var s = size(k), ch = kids[k] || [], left = dir > 0 ? px : px - s.w, next = dir > 0 ? px + s.w + 64 : px - s.w - 64;
      if (!ch.length) { pos[k] = { x: left, y: y }; y += s.h + GY; return pos[k].y + s.h / 2; }
      var start = y, mids = ch.map(function (c) { return walk(c, next); });
      var mid = (mids[0] + mids[mids.length - 1]) / 2;
      pos[k] = { x: left, y: Math.max(start, mid - s.h / 2) };
      y = Math.max(y, pos[k].y + s.h + GY);
      return pos[k].y + s.h / 2;
    }
    roots.forEach(function (r) { walk(r, x); });
    return y - GY;
  }

  function orgLayout(rootKey, kids, size) {
    var pos = {}, x = 0;
    function walk(k, y) {
      var s = size(k), ch = kids[k] || [];
      if (!ch.length) { pos[k] = { x: x, y: y }; x += s.w + GX; return pos[k].x + s.w / 2; }
      var start = x, mids = ch.map(function (c) { return walk(c, y + s.h + 52); });
      pos[k] = { x: Math.max(start, (mids[0] + mids[mids.length - 1]) / 2 - s.w / 2), y: y };
      x = Math.max(x, pos[k].x + s.w + GX);
      return pos[k].x + s.w / 2;
    }
    walk(rootKey, 0);
    return normalise("org chart", pos, size);
  }

  function mindLayout(center, kids, size) {
    function weight(k) { return (kids[k] || []).reduce(function (n, c) { return n + weight(c); }, 0) || 1; }
    var L = [], R = [], wl = 0, wr = 0, c = size(center);
    (kids[center] || []).slice().sort(function (a, b) { return weight(b) - weight(a); }).forEach(function (k) {
      if (wr <= wl) { R.push(k); wr += weight(k); } else { L.push(k); wl += weight(k); }
    });
    var rp = {}, lp = {}, pos = {};
    var rh = sideTree(R, kids, size, c.w / 2 + 70, 1, rp), lh = L.length ? sideTree(L, kids, size, -c.w / 2 - 70, -1, lp) : 0;
    Object.keys(rp).forEach(function (k) { pos[k] = { x: rp[k].x, y: rp[k].y - rh / 2 }; });
    Object.keys(lp).forEach(function (k) { pos[k] = { x: lp[k].x, y: lp[k].y - lh / 2 }; });
    pos[center] = { x: -c.w / 2, y: -c.h / 2 };
    return normalise("mind map", pos, size);
  }

  function layeredLayout(keys, edges, size) {
    var level = {};
    function depth(k, seen) {
      if (level[k] != null) return level[k];
      if (seen[k]) return 0;
      seen[k] = true;
      var d = 0;
      edges.forEach(function (e) { if (e.from === k && e.to !== k) d = Math.max(d, depth(e.to, seen) + 1); });
      level[k] = d;
      return d;
    }
    keys.forEach(function (k) { depth(k, {}); });
    var cols = [];
    keys.forEach(function (k) { (cols[level[k]] = cols[level[k]] || []).push(k); });
    cols = cols.filter(Boolean);
    var order = {};
    function index() { cols.forEach(function (c) { c.forEach(function (k, i) { order[k] = (i + 0.5) / c.length; }); }); }
    index();
    for (var s = 0; s < 6; s++) {
      cols.forEach(function (c) {
        var bary = {};
        c.forEach(function (k) {
          var n = edges.filter(function (e) { return e.from === k || e.to === k; })
            .map(function (e) { return order[e.from === k ? e.to : e.from]; });
          bary[k] = n.length ? n.reduce(function (a, b) { return a + b; }, 0) / n.length : order[k];
        });
        c.sort(function (a, b) { return bary[a] - bary[b]; });
      });
      index();
    }
    var hs = cols.map(function (c) { return c.reduce(function (h, k) { return h + size(k).h + GY; }, -GY); });
    var H = Math.max.apply(null, hs), x = 0, pos = {};
    cols.forEach(function (c, i) {
      var y = (H - hs[i]) / 2, w = 0;
      c.forEach(function (k) { pos[k] = { x: x, y: y }; y += size(k).h + GY; w = Math.max(w, size(k).w); });
      x += w + 84;
    });
    return normalise("layers", pos, size);
  }

  function gridLayout(keys, size, title) {
    var cw = Math.max.apply(null, keys.map(function (k) { return size(k).w; }));
    var n = keys.length, cols = n <= 3 ? 1 : n <= 8 ? 2 : n <= 18 ? 3 : 4, pos = {}, ys = [];
    for (var i = 0; i < cols; i++) ys.push(26);
    keys.forEach(function (k) {
      var c = ys.indexOf(Math.min.apply(null, ys));
      pos[k] = { x: c * (cw + 16), y: ys[c] };
      ys[c] += size(k).h + 12;
    });
    return normalise("group", pos, size, [{ x: 0, y: 0, text: title }]);
  }

  function grainOf(name) {
    var tk = tokens(name), last = tk[tk.length - 1], i = GRAINS.indexOf(last);
    return i < 0 ? null : { stem: tk.slice(0, -1).join("_"), grain: last, i: i };
  }

  function matrixLayout(items, size, title) {
    var rows = uniq(items.map(function (x) { return x.g.stem; })).sort();
    var cols = uniq(items.map(function (x) { return x.g.grain; })).sort(function (a, b) { return GRAINS.indexOf(a) - GRAINS.indexOf(b); });
    var w = 0, h = 0, pos = {}, heads = [{ x: 0, y: 0, text: title }];
    items.forEach(function (x) { w = Math.max(w, size(x.k).w); h = Math.max(h, size(x.k).h); });
    cols.forEach(function (c, i) { heads.push({ x: i * (w + 14) + 4, y: 24, text: "per " + c.replace("daily", "day"), col: true }); });
    items.forEach(function (x) {
      pos[x.k] = { x: cols.indexOf(x.g.grain) * (w + 14), y: 46 + rows.indexOf(x.g.stem) * (h + 12) };
    });
    return normalise("matrix", pos, size, heads);
  }

  /* Choose the shape that fits the structure of one connected group. */
  function layoutComponent(keys, edges, size) {
    var nb = {}, out = {};
    keys.forEach(function (k) { nb[k] = []; out[k] = []; });
    edges.forEach(function (e) {
      if (e.from === e.to) return;
      if (nb[e.from].indexOf(e.to) < 0) { nb[e.from].push(e.to); nb[e.to].push(e.from); }
      if (out[e.from].indexOf(e.to) < 0) out[e.from].push(e.to);
    });
    var pairs = keys.reduce(function (n, k) { return n + nb[k].length; }, 0) / 2;
    var center = keys.slice().sort(function (a, b) { return nb[b].length - nb[a].length || (a < b ? -1 : 1); })[0];
    var tree = pairs === keys.length - 1;
    function spanning(r) {
      var kids = {}, seen = {}, q = [r], far = 0, d = {};
      seen[r] = true; d[r] = 0;
      while (q.length) {
        var k = q.shift();
        kids[k] = nb[k].filter(function (x) { return !seen[x]; }).sort();
        kids[k].forEach(function (x) { seen[x] = true; d[x] = d[k] + 1; far = Math.max(far, d[x]); q.push(x); });
      }
      return { kids: kids, depth: far };
    }
    if (tree && nb[center].length === keys.length - 1 && keys.length >= 4 && keys.length <= 9) {
      return starLayout(center, nb[center].slice().sort(), size);
    }
    var tops = keys.filter(function (k) { return !out[k].length; });
    if (tree && tops.length === 1 && keys.every(function (k) { return out[k].length <= 1; })) {
      var t = spanning(tops[0]), leaves = keys.filter(function (k) { return !t.kids[k].length; }).length;
      if (leaves <= 5) return orgLayout(tops[0], t.kids, size);
    }
    if (pairs - (keys.length - 1) <= Math.ceil(keys.length * 0.25) && nb[center].length >= 3) {
      return mindLayout(center, spanning(center).kids, size);
    }
    return layeredLayout(keys, edges, size);
  }

  /* Place boxes one by one against those already placed, near what they link to. */
  function pack(items, pull, gap, aspect) {
    var done = [];
    items.forEach(function (it, idx) {
      if (!idx) { it.x = -it.w / 2; it.y = -it.h / 2; done.push(it); return; }
      var tx = 0, ty = 0, tw = 0;
      done.forEach(function (d) {
        var p = pull(it, d);
        tx += p * (d.x + d.w / 2); ty += p * (d.y + d.h / 2); tw += p;
      });
      if (tw) { tx /= tw; ty /= tw; }
      var best = null;
      done.forEach(function (d) {
        var xs = [d.x, d.x + d.w - it.w, d.x + d.w / 2 - it.w / 2], ys = [d.y, d.y + d.h - it.h, d.y + d.h / 2 - it.h / 2];
        var cand = [];
        xs.forEach(function (x) { cand.push([x, d.y - gap - it.h], [x, d.y + d.h + gap]); });
        ys.forEach(function (y) { cand.push([d.x - gap - it.w, y], [d.x + d.w + gap, y]); });
        done.forEach(function (o) {
          cand.push([d.x + d.w + gap, o.y + o.h + gap], [d.x - gap - it.w, o.y + o.h + gap],
            [d.x + d.w + gap, o.y - gap - it.h], [d.x - gap - it.w, o.y - gap - it.h]);
        });
        cand.forEach(function (c) {
          var hit = done.some(function (o) {
            return c[0] < o.x + o.w + gap - 0.5 && o.x < c[0] + it.w + gap - 0.5 && c[1] < o.y + o.h + gap - 0.5 && o.y < c[1] + it.h + gap - 0.5;
          });
          if (hit) return;
          var cx = c[0] + it.w / 2, cy = c[1] + it.h / 2;
          var x0 = c[0], x1 = c[0] + it.w, y0 = c[1], y1 = c[1] + it.h;
          done.forEach(function (o) { x0 = Math.min(x0, o.x); x1 = Math.max(x1, o.x + o.w); y0 = Math.min(y0, o.y); y1 = Math.max(y1, o.y + o.h); });
          var score = Math.max(x1 - x0, (y1 - y0) * aspect) + 0.35 * Math.hypot(cx, cy * aspect) + (tw ? 0.3 * Math.hypot(cx - tx, cy - ty) : 0);
          if (!best || score < best.s) best = { s: score, x: c[0], y: c[1] };
        });
      });
      it.x = best.x; it.y = best.y;
      done.push(it);
    });
    var mx = Math.min.apply(null, done.map(function (d) { return d.x; })), my = Math.min.apply(null, done.map(function (d) { return d.y; }));
    done.forEach(function (d) { d.x -= mx; d.y -= my; });
    return {
      w: Math.max.apply(null, done.map(function (d) { return d.x + d.w; })),
      h: Math.max.apply(null, done.map(function (d) { return d.y + d.h; }))
    };
  }

  var HEAD = 138, PAD = 30;

  function build(schema) {
    var by = {}, nodes = {};
    (schema.tables || []).forEach(function (t) { by[keyOf(t)] = t; });
    var keys = Object.keys(by).sort();
    var links = buildLinks(schema, by);
    keys.forEach(function (k) {
      var r = classify(by[k], k, by, links);
      nodes[k] = { k: k, t: by[k], role: r[0], why: r[1], area: null };
      nodes[k].w = r[0] === "dictionary" ? 176 : 216;
      nodes[k].h = r[0] === "dictionary" ? 46 : 78;
    });
    var titles = assignAreas(nodes, links);

    /* A hub is used from many areas. Drawing every line to it would hide the rest. */
    var users = {};
    links.forEach(function (l) { if (l.from !== l.to) (users[l.to] = users[l.to] || {})[l.from] = true; });
    var hubs = keys.filter(function (k) {
      var u = Object.keys(users[k] || {});
      return u.length >= 8 && uniq(u.map(function (x) { return nodes[x].area; })).length >= 3;
    });
    hubs.forEach(function (k) { nodes[k].hub = Object.keys(users[k]).length; });
    links.forEach(function (l) { l.hub = hubs.indexOf(l.to) >= 0; l.inside = !l.hub && nodes[l.from].area === nodes[l.to].area; });

    function size(k) { return nodes[k]; }
    var areas = uniq(keys.map(function (k) { return nodes[k].area; })).map(function (id) {
      var mine = keys.filter(function (k) { return nodes[k].area === id; });
      var inside = links.filter(function (l) { return l.inside && nodes[l.from].area === id && l.from !== l.to; });
      var seen = {}, blocks = [], loose = [];
      mine.forEach(function (k) {
        if (seen[k]) return;
        var comp = [], st = [k];
        seen[k] = true;
        while (st.length) {
          var x = st.pop();
          comp.push(x);
          inside.forEach(function (l) {
            var o = l.from === x ? l.to : l.to === x ? l.from : null;
            if (o && !seen[o]) { seen[o] = true; st.push(o); }
          });
        }
        if (comp.length === 1) { loose.push(k); return; }
        blocks.push(layoutComponent(comp.sort(), inside.filter(function (l) { return comp.indexOf(l.from) >= 0; }), size));
      });

      /* Tables without links: time-grain matrices, then name families, then roles. */
      var fam = {};
      loose.filter(function (k) { return !nodes[k].hub && nodes[k].role !== "legacy"; }).forEach(function (k) {
        var g = grainOf(nodes[k].t.table);
        if (!g) return;
        var f = tokens(nodes[k].t.table).slice(0, 2).join("_");
        (fam[f] = fam[f] || []).push({ k: k, g: g });
      });
      Object.keys(fam).forEach(function (f) {
        if (fam[f].length < 3 || uniq(fam[f].map(function (x) { return x.g.grain; })).length < 2) return;
        blocks.push(matrixLayout(fam[f], size, f + "_* by time step"));
        loose = loose.filter(function (k) { return !fam[f].some(function (x) { return x.k === k; }); });
      });
      function bucket(list, fn) {
        var b = {};
        list.forEach(function (k) { var n = fn(k); (b[n] = b[n] || []).push(k); });
        return b;
      }
      loose.filter(function (k) { return nodes[k].hub; }).forEach(function (k) {
        blocks.unshift(gridLayout([k], size, "Shared by " + nodes[k].hub + " tables"));
      });
      loose = loose.filter(function (k) { return !nodes[k].hub; });
      var byRole = bucket(loose, function (k) { return nodes[k].role; });
      Object.keys(ROLES).forEach(function (r) {
        if (!byRole[r]) return;
        var list = byRole[r].sort(function (a, b) { return (by[b].bytes || 0) - (by[a].bytes || 0); });
        blocks.push(gridLayout(list, size, r === "data" ? "Data, no links" : ROLES[r].label));
      });

      blocks.sort(function (a, b) { return b.w * b.h - a.w * a.h; });
      var box = pack(blocks, function () { return 0; }, 44, 1.5);
      var a = { id: id, title: titles[id] || id, keys: mine, blocks: blocks, w: Math.max(box.w + PAD * 2, 430), h: box.h + HEAD + PAD,
        bytes: mine.reduce(function (n, k) { return n + (by[k].bytes || 0); }, 0),
        kinds: uniq(blocks.map(function (b) { return b.kind; })) };
      return a;
    });

    /* Bundle links between areas. */
    var flows = {};
    links.forEach(function (l) {
      var a = nodes[l.from].area, b = nodes[l.to].area;
      if (a === b) return;
      var id = a + ">" + b;
      (flows[id] = flows[id] || { from: a, to: b, n: 0, hub: 0, likely: 0 }).n++;
      if (l.hub) flows[id].hub++;
      if (l.likely) flows[id].likely++;
    });
    flows = Object.keys(flows).map(function (k) { return flows[k]; });
    var weight = {};
    flows.forEach(function (f) { weight[f.from] = (weight[f.from] || 0) + f.n; weight[f.to] = (weight[f.to] || 0) + f.n; });
    areas.sort(function (a, b) {
      var ha = a.keys.some(function (k) { return nodes[k].hub; }) ? 1 : 0, hb = b.keys.some(function (k) { return nodes[k].hub; }) ? 1 : 0;
      return hb - ha || b.w * b.h - a.w * a.h;
    });
    var world = pack(areas, function (x, y) {
      return flows.reduce(function (n, f) { return n + ((f.from === x.id && f.to === y.id) || (f.from === y.id && f.to === x.id) ? Math.sqrt(f.n) : 0); }, 0);
    }, 90, 1.75);

    areas.forEach(function (a) {
      a.blocks.forEach(function (b) {
        b.x += a.x + PAD; b.y += a.y + HEAD;
        b.heads.forEach(function (h) { h.x += b.x; h.y += b.y; });
        Object.keys(b.pos).forEach(function (k) { nodes[k].x = b.pos[k].x + b.x; nodes[k].y = b.pos[k].y + b.y; nodes[k].kind = b.kind; });
      });
    });
    return { nodes: nodes, links: links, areas: areas, flows: flows, hubs: hubs, w: world.w, h: world.h };
  }

  /* ── Heat ──────────────────────────────────────────────── */
  /* Audit findings keep their P-level. Checks are derived here from the collected schema and
     are never shown as audit findings. Both add weight; weight becomes a heat step 0-4. */
  var HEAT_KINDS = { column: "Columns", key: "Keys", index: "Indexes", link: "Links", table: "Size & stats" };
  var HEAT_LABELS = ["None", "Low", "Medium", "High", "Severe"];
  var LEVEL_WEIGHT = { P0: 16, P1: 8, P2: 4, P3: 2 };
  var RULE_KIND = { "CAT-001": "column", "CAT-004": "column", "CAT-007": "key", "CAT-008": "key", "CAT-009": "index", "CAT-010": "index" };

  function findIssues(schema, m) {
    var out = [];
    var keysKnown = (schema.tables || []).some(function (t) { return (t.pk || []).length; });
    function type(k, c) {
      var hit = (m.nodes[k].t.cols || []).filter(function (x) { return x.n === c; })[0];
      return hit ? hit.t : "";
    }
    Object.keys(m.nodes).forEach(function (k) {
      var t = m.nodes[k].t;
      (t.findings || []).forEach(function (f) {
        var w = LEVEL_WEIGHT[f.level] || 1;
        if (f.rule === "CAT-004") { /* more text dates in one table, more heat; at most double */
          var n = (t.cols || []).filter(function (c) { return c.t === "text" && /_at$/.test(c.n); }).length;
          w += Math.min(w, (n - 1) * 0.5);
        }
        out.push({ table: k, kind: RULE_KIND[f.rule] || "table", source: "audit", rule: f.rule, level: f.level, w: w, text: f.reason });
      });
      if (keysKnown && !(t.pk || []).length && (t.kind === "r" || t.kind === "p")) {
        out.push({ table: k, kind: "key", source: "check", w: 4, text: "No primary key" });
      }
      if (t.live_estimate < 0 && t.bytes >= 1048576) {
        out.push({ table: k, kind: "table", source: "check", w: 1, text: "Never analysed, so the row count is unknown" });
      }
    });
    m.links.forEach(function (l, i) {
      if (l.likely) {
        out.push({ table: l.from, link: i, kind: "link", source: "check", w: 1,
          text: "Likely link without a foreign key: " + l.cols.join(", ") + " → " + shortName(l.to) });
        return;
      }
      l.cols.forEach(function (c, n) {
        var a = type(l.from, c), b = type(l.to, l.toCols[n]);
        if (a && b && a !== b) {
          out.push({ table: l.from, link: i, kind: "link", source: "check", w: 4,
            text: "Foreign key types differ: " + c + " is " + a + ", " + shortName(l.to) + "." + l.toCols[n] + " is " + b });
        }
      });
    });
    return out;
  }

  function step(w) { return !w ? 0 : w <= 2 ? 1 : w <= 4 ? 2 : w < 8 ? 3 : 4; }

  /* on: {kind: bool}. Areas use the average per table, so a large area is not hot only for its size. */
  function heat(m, issues, on) {
    var h = { tables: {}, keys: {}, links: {}, areas: {}, flows: {} };
    issues.forEach(function (x) {
      if (on && !on[x.kind]) return;
      h.tables[x.table] = (h.tables[x.table] || 0) + x.w;
      if (x.kind === "key") h.keys[x.table] = (h.keys[x.table] || 0) + x.w;
      if (x.link != null) h.links[x.link] = (h.links[x.link] || 0) + x.w;
    });
    m.areas.forEach(function (a) {
      var hot = a.keys.filter(function (k) { return h.tables[k]; });
      var avg = hot.reduce(function (n, k) { return n + h.tables[k]; }, 0) / a.keys.length;
      var peak = Math.max.apply(null, [0].concat(hot.map(function (k) { return step(h.tables[k]); })));
      var s = !avg ? 0 : avg < 0.75 ? 1 : avg < 1.5 ? 2 : avg < 3 ? 3 : 4;
      h.areas[a.id] = { step: peak === 4 ? Math.max(s, 3) : s, hot: hot.length, avg: avg };
    });
    Object.keys(h.links).forEach(function (i) {
      var l = m.links[i], a = m.nodes[l.from].area, b = m.nodes[l.to].area;
      if (a === b) return;
      [a + "|" + b, b + "|" + a].forEach(function (k) { h.flows[k] = Math.max(h.flows[k] || 0, h.links[i]); });
    });
    return h;
  }

  /* ── Rendering ─────────────────────────────────────────── */
  function esc(s) {
    return String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }
  function fmtBytes(n) {
    n = Number(n) || 0;
    return n >= 1073741824 ? (n / 1073741824).toFixed(1) + " GB" : n >= 1048576 ? (n / 1048576).toFixed(1) + " MB" : Math.round(n / 1024) + " KB";
  }
  function fmtRows(n) {
    if (n == null || n < 0) return "rows unknown"; /* PostgreSQL reports -1 until the table is analysed */
    return (n >= 1e9 ? (n / 1e9).toFixed(1) + "B" : n >= 1e6 ? (n / 1e6).toFixed(1) + "M" : n >= 1e3 ? (n / 1e3).toFixed(1) + "k" : String(n)) + " rows";
  }
  function worst(f) { return f.map(function (x) { return x.level; }).sort()[0]; }

  function edgePoint(n, tx, ty) {
    var cx = n.x + n.w / 2, cy = n.y + n.h / 2, dx = tx - cx, dy = ty - cy;
    var s = Math.min(dx ? n.w / 2 / Math.abs(dx) : Infinity, dy ? n.h / 2 / Math.abs(dy) : Infinity);
    return isFinite(s) ? { x: cx + dx * s, y: cy + dy * s } : { x: cx, y: cy };
  }

  function linkSvg(m, l, i, cross) {
    var a = m.nodes[l.from], b = m.nodes[l.to], d, p, q;
    var acx = a.x + a.w / 2, acy = a.y + a.h / 2, bcx = b.x + b.w / 2, bcy = b.y + b.h / 2;
    if (!cross && a.kind === "org chart") {
      var up = bcy < acy;
      p = { x: acx, y: up ? a.y : a.y + a.h }; q = { x: bcx, y: up ? b.y + b.h : b.y };
      var my = up ? q.y + 26 : q.y - 26;
      d = "M" + p.x + "," + p.y + " V" + my + " H" + q.x + " V" + q.y;
    } else if (!cross && a.kind !== "star" && (a.x > b.x + b.w || b.x > a.x + a.w)) {
      var right = a.x > b.x;
      p = { x: right ? a.x : a.x + a.w, y: acy }; q = { x: right ? b.x + b.w : b.x, y: bcy };
      var mx = (p.x + q.x) / 2;
      d = "M" + p.x + "," + p.y + " C" + mx + "," + p.y + " " + mx + "," + q.y + " " + q.x + "," + q.y;
    } else {
      p = edgePoint(a, bcx, bcy); q = edgePoint(b, acx, acy);
      d = "M" + p.x + "," + p.y + " L" + q.x + "," + q.y;
    }
    function tag(pt, other, text) {
      var len = Math.hypot(other.x - pt.x, other.y - pt.y) || 1, off = Math.min(13, len / 3);
      var vx = (other.x - pt.x) / len, vy = (other.y - pt.y) / len;
      if (a.kind === "org chart" && !cross) { vx = 0; vy = other.y > pt.y ? 1 : -1; }
      else if (!cross && a.kind !== "star" && d.indexOf("C") > 0) { vx = other.x > pt.x ? 1 : -1; vy = 0; }
      return '<text x="' + (pt.x + vx * off - vy * 8) + '" y="' + (pt.y + vy * off + vx * 8 + 4 - (vx ? 14 : 0) * Math.abs(vx)) + '">' + text + "</text>";
    }
    return '<g class="fleet-schema-link' + (l.likely ? " is-likely" : "") + (cross ? " is-cross" : "") + '" data-i="' + i + '" data-heat="' + (l.heat || 0) + '"><path d="' + d + '"/>'
      + tag(p, q, l.card === "1:1" ? "1" : "N") + tag(q, p, "1") + "</g>";
  }

  function card(n, m) {
    var t = n.t, f = t.findings || [], fk = uniq((t.fk_cols || []));
    var title = shortName(n.k) + "\n" + ROLES[n.role].label + ": " + n.why + "\nArea: " + n.areaWhy
      + (n.issues.length ? "\n\n" + n.issues.map(function (x) { return (x.rule ? x.level + " " + x.rule : "Check") + ": " + x.text; }).join("\n") : "");
    var badge = f.length ? '<span class="fleet-schema-card__flag fleet-db-level fleet-db-level--' + worst(f).toLowerCase() + '">' + worst(f) + " · " + f.length + "</span>" : "";
    var keys = "";
    if (n.role !== "dictionary") {
      keys = '<span class="fleet-schema-card__keys">'
        + ((t.pk || []).length ? "<b>PK</b> " + esc(t.pk.join(", ")) : "no primary key")
        + (fk.length ? " <b>FK</b> " + esc(fk.join(", ")) : "") + "</span>";
    }
    return '<button type="button" class="fleet-schema-card' + (n.hub ? " is-hub" : "") + '" data-role="' + n.role + '" data-schema-table="' + esc(n.k)
      + '" style="left:' + n.x + "px;top:" + n.y + "px;width:" + n.w + "px;height:" + n.h + 'px" title="' + esc(title) + '">'
      + '<span class="fleet-schema-card__name">' + esc(shortName(n.k)) + "</span>" + badge
      + '<span class="fleet-schema-card__stats">' + esc(fmtRows(t.live_estimate) + " · " + fmtBytes(t.bytes) + (t.partitions ? " · " + t.partitions + " partitions" : "")) + "</span>"
      + keys + "</button>";
  }

  function mount(el, schema, opts) {
    opts = opts || {};
    if (el._schemaMapOff) el._schemaMapOff();
    var m = build(schema), areaBy = {};
    m.areas.forEach(function (a) { areaBy[a.id] = a; });
    var issues = findIssues(schema, m), kindOn = {}, kindCount = {};
    Object.keys(HEAT_KINDS).forEach(function (k) { kindOn[k] = true; kindCount[k] = 0; });
    Object.keys(m.nodes).forEach(function (k) { m.nodes[k].issues = []; });
    issues.forEach(function (x) { m.nodes[x.table].issues.push(x); kindCount[x.kind]++; });
    var unknown = opts.unknown || [];
    var counts = {};
    Object.keys(m.nodes).forEach(function (k) { counts[m.nodes[k].role] = (counts[m.nodes[k].role] || 0) + 1; });
    var likely = m.links.filter(function (l) { return l.likely; }).length;

    var flowsSvg = m.flows.map(function (f) {
      var a = areaBy[f.from], b = areaBy[f.to];
      var p = edgePoint(a, b.x + b.w / 2, b.y + b.h / 2), q = edgePoint(b, a.x + a.w / 2, a.y + a.h / 2);
      return '<g class="fleet-schema-flow" data-from="' + esc(f.from) + '" data-to="' + esc(f.to) + '"><path d="M' + p.x + "," + p.y + " L" + q.x + "," + q.y
        + '" stroke-width="' + (3 + Math.sqrt(f.n) * 2.5) + '"/></g>';
    }).join("");
    var html = '<div class="fleet-schema-map" data-ks-type="component" data-ks-name="fleet-schema-map">'
      + '<div class="fleet-schema-map__bar">'
      + '<input type="search" class="form-control form-control-sm fleet-schema-map__find" placeholder="Find a table or column" aria-label="Find a table or column">'
      + '<select class="form-select form-select-sm fleet-schema-map__areas" aria-label="Go to area"><option value="">Go to area…</option>'
      + m.areas.slice().sort(function (a, b) { return a.title < b.title ? -1 : 1; }).map(function (a) { return '<option value="' + esc(a.id) + '">' + esc(a.title) + " (" + a.keys.length + ")</option>"; }).join("") + "</select>"
      + '<label class="form-check form-check-inline small mb-0"><input class="form-check-input" type="checkbox" data-act="findings"> Findings only</label>'
      + (likely ? '<label class="form-check form-check-inline small mb-0" title="Same column name and type as a known key, but no foreign key in the database"><input class="form-check-input" type="checkbox" data-act="likely" checked> Likely links (' + likely + ")</label>" : "")
      + '<label class="form-check form-switch form-check-inline small mb-0"><input class="form-check-input" type="checkbox" role="switch" data-act="heat"> Heatmap</label>'
      + '<span class="btn-group btn-group-sm ms-auto"><button type="button" class="btn btn-outline-secondary" data-act="out" aria-label="Zoom out">−</button>'
      + '<button type="button" class="btn btn-outline-secondary" data-act="fit">Fit</button>'
      + '<button type="button" class="btn btn-outline-secondary" data-act="in" aria-label="Zoom in">+</button>'
      + '<button type="button" class="btn btn-outline-secondary" data-act="full">Full screen</button></span></div>'
      + '<div class="fleet-schema-map__roles">' + Object.keys(ROLES).filter(function (r) { return counts[r]; }).map(function (r) {
        return '<button type="button" data-role="' + r + '" aria-pressed="false" title="' + esc(ROLES[r].hint) + '"><i></i>' + esc(ROLES[r].label) + " <span>" + counts[r] + "</span></button>";
      }).join("") + "</div>"
      + '<div class="fleet-schema-heatbar" hidden><span class="fleet-schema-heatbar__scale">' + HEAT_LABELS.map(function (t, i) { return '<span><i data-heat="' + i + '"></i>' + t + "</span>"; }).join("") + "</span>"
      + '<span class="fleet-schema-heatbar__kinds" role="group" aria-label="Issue types">' + Object.keys(HEAT_KINDS).map(function (k) {
        return '<button type="button" data-heat-kind="' + k + '" aria-pressed="true"' + (kindCount[k] ? "" : " disabled") + ">" + esc(HEAT_KINDS[k]) + " <span>" + kindCount[k] + "</span></button>";
      }).join("") + "</span>"
      + '<span class="fleet-schema-heatbar__top"></span>'
      + '<p>Audit findings weigh by level (P0 most). Checks on keys, links and statistics come from the collected schema and are not audit findings.'
      + (unknown.length ? " <strong>No heat does not mean no problem:</strong> " + unknown.length + " audit rules have no data here (" + esc(unknown.join(", ")) + ")." : "") + "</p></div>"
      + '<div class="fleet-schema-map__view" tabindex="0" role="region" aria-label="Schema map"><div class="fleet-schema-map__world" style="width:' + m.w + "px;height:" + m.h + 'px">'
      + '<svg class="fleet-schema-map__flows" width="' + m.w + '" height="' + m.h + '" aria-hidden="true">' + flowsSvg + "</svg>"
      + m.areas.map(function (a) {
        return '<div class="fleet-schema-area" data-area="' + esc(a.id) + '" style="left:' + a.x + "px;top:" + a.y + "px;width:" + a.w + "px;height:" + a.h + 'px">'
          + '<button type="button" class="fleet-schema-area__head" data-goto="' + esc(a.id) + '"><strong>' + esc(a.title) + "</strong><span>" + a.keys.length + " tables · " + fmtBytes(a.bytes) + '<em></em></span></button></div>';
      }).join("")
      + '<div class="fleet-schema-heat" aria-hidden="true">' + Object.keys(m.nodes).filter(function (k) { return m.nodes[k].issues.length; }).map(function (k) {
        var n = m.nodes[k];
        return '<i data-blob="' + esc(k) + '" style="left:' + (n.x - 70) + "px;top:" + (n.y - 60) + "px;width:" + (n.w + 140) + "px;height:" + (n.h + 120) + 'px"></i>';
      }).join("") + "</div>"
      + '<svg class="fleet-schema-map__links" width="' + m.w + '" height="' + m.h + '" aria-hidden="true"><g data-layer="in">'
      + m.links.map(function (l, i) { return l.inside && l.from !== l.to ? linkSvg(m, l, i, false) : ""; }).join("") + "</g></svg>"
      + m.areas.map(function (a) {
        return a.blocks.map(function (b) {
          return b.heads.map(function (h) { return '<span class="fleet-schema-sub' + (h.col ? " is-col" : "") + '" style="left:' + h.x + "px;top:" + h.y + 'px">' + esc(h.text) + "</span>"; }).join("");
        }).join("");
      }).join("")
      + Object.keys(m.nodes).map(function (k) { return card(m.nodes[k], m); }).join("")
      + '<svg class="fleet-schema-map__links is-top" width="' + m.w + '" height="' + m.h + '" aria-hidden="true"><g data-layer="cross"></g></svg>'
      + "</div></div>"
      + '<p class="fleet-schema-map__note">Drag to move. Ctrl + scroll to zoom. Point at a table to trace its links, click it for columns and findings. Areas and roles are inferred from names, keys and size.</p></div>';
    el.innerHTML = html;

    var box = el.querySelector(".fleet-schema-map"), view = el.querySelector(".fleet-schema-map__view"), world = el.querySelector(".fleet-schema-map__world");
    var cards = {}, z = 1, x = 0, y = 0, role = null, onlyFindings = false, query = "";
    el.querySelectorAll(".fleet-schema-card").forEach(function (c) { cards[c.dataset.schemaTable] = c; });

    function apply() {
      world.style.transform = "translate(" + x + "px," + y + "px) scale(" + z + ")";
      world.style.setProperty("--title", Math.min(68, Math.max(22, 14 / z)) + "px");
      world.style.setProperty("--meta", Math.min(40, Math.max(14, 11 / z)) + "px");
      box.classList.toggle("is-far", z < 0.42);
    }
    function frame(r, max) {
      var w = view.clientWidth, h = view.clientHeight;
      z = Math.min(max || 1, Math.max(0.06, Math.min((w - 32) / r.w, (h - 32) / r.h)));
      x = (w - r.w * z) / 2 - r.x * z; y = (h - r.h * z) / 2 - r.y * z;
      apply();
    }
    function fit() { el.querySelector(".fleet-schema-map__areas").value = ""; frame({ x: 0, y: 0, w: m.w, h: m.h }); }
    function zoom(f, px, py) {
      var nz = Math.min(2, Math.max(0.06, z * f));
      if (px == null) { px = view.clientWidth / 2; py = view.clientHeight / 2; }
      x = px - (px - x) * nz / z; y = py - (py - y) * nz / z; z = nz;
      apply();
    }
    function filter() {
      var q = query.trim().toLowerCase(), hits = [];
      Object.keys(cards).forEach(function (k) {
        var n = m.nodes[k];
        var ok = (!role || n.role === role) && (!onlyFindings || (n.t.findings || []).length)
          && (!q || k.toLowerCase().indexOf(q) >= 0 || (n.t.cols || []).some(function (c) { return c.n.toLowerCase().indexOf(q) >= 0; }));
        cards[k].classList.toggle("is-dim", !ok);
        cards[k].classList.toggle("is-hit", !!(ok && q));
        if (ok) hits.push(n);
      });
      box.classList.toggle("is-filtered", !!(role || onlyFindings || q));
      return hits;
    }
    function paint() {
      var h = heat(m, issues, kindOn);
      m.links.forEach(function (l, i) { l.heat = step(h.links[i]); });
      Object.keys(cards).forEach(function (k) {
        cards[k].dataset.heat = step(h.tables[k]);
        cards[k].classList.toggle("has-key-heat", !!h.keys[k]);
      });
      el.querySelectorAll("[data-blob]").forEach(function (b) { b.dataset.heat = step(h.tables[b.dataset.blob]); });
      el.querySelectorAll(".fleet-schema-link").forEach(function (g) { g.dataset.heat = m.links[g.dataset.i].heat; });
      el.querySelectorAll(".fleet-schema-flow").forEach(function (g) { g.dataset.heat = step(h.flows[g.dataset.from + "|" + g.dataset.to]); });
      el.querySelectorAll(".fleet-schema-area").forEach(function (a) {
        var s = h.areas[a.dataset.area];
        a.dataset.heat = s.step;
        a.querySelector("em").textContent = " · " + s.hot + " with issues";
      });
      var top = Object.keys(h.tables).sort(function (a, b) { return h.tables[b] - h.tables[a] || (m.nodes[b].t.bytes || 0) - (m.nodes[a].t.bytes || 0); }).slice(0, 5);
      el.querySelector(".fleet-schema-heatbar__top").innerHTML = top.length ? "Hottest: " + top.map(function (k) {
        return '<button type="button" data-hot="' + esc(k) + '"><i data-heat="' + step(h.tables[k]) + '"></i>' + esc(shortName(k)) + "</button>";
      }).join("") : "No issues in the selected types";
    }
    function setHeat(on) {
      box.classList.toggle("is-heat", on);
      el.querySelector(".fleet-schema-heatbar").hidden = !on;
      el.querySelector('[data-act="heat"]').checked = on;
      try { localStorage.setItem("fleet.dbSchemaHeat", on ? "1" : "0"); } catch (e) { /* storage blocked */ }
    }
    function near(n) { frame({ x: n.x - 420, y: n.y - 260, w: n.w + 840, h: n.h + 520 }); }
    function trace(k) {
      var near = {}, top = "";
      near[k] = true;
      m.links.forEach(function (l, i) {
        if (l.from !== k && l.to !== k) return;
        if (l.likely && box.classList.contains("hide-likely")) return;
        near[l.from] = near[l.to] = true;
        if (!l.inside && l.from !== l.to) top += linkSvg(m, l, i, true);
      });
      el.querySelector('[data-layer="cross"]').innerHTML = top;
      el.querySelectorAll('[data-layer="in"] .fleet-schema-link').forEach(function (g) {
        var l = m.links[g.dataset.i];
        g.classList.toggle("is-on", l.from === k || l.to === k);
      });
      Object.keys(cards).forEach(function (c) { cards[c].classList.toggle("is-near", !!near[c]); });
      box.classList.add("is-tracing");
    }
    function untrace() {
      box.classList.remove("is-tracing");
      el.querySelector('[data-layer="cross"]').innerHTML = "";
    }

    var drag = null, moved = false;
    view.addEventListener("pointerdown", function (e) { if (e.button === 0) { drag = { x: e.clientX - x, y: e.clientY - y, sx: e.clientX, sy: e.clientY }; moved = false; } });
    function move(e) {
      if (!drag) return;
      if (!moved && Math.hypot(e.clientX - drag.sx, e.clientY - drag.sy) < 5) return;
      moved = true; view.classList.add("is-dragging");
      x = e.clientX - drag.x; y = e.clientY - drag.y;
      apply();
    }
    function up() { drag = null; view.classList.remove("is-dragging"); }
    function esckey(e) { if (e.key === "Escape" && box.classList.contains("is-full") && !document.querySelector(".modal.show")) full(false); }
    function full(on) {
      box.classList.toggle("is-full", on);
      el.querySelector('[data-act="full"]').textContent = on ? "Exit full screen" : "Full screen";
      fit();
    }
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
    window.addEventListener("keydown", esckey);
    el._schemaMapOff = function () {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      window.removeEventListener("keydown", esckey);
    };
    view.addEventListener("wheel", function (e) {
      if (!e.ctrlKey && !e.metaKey && !box.classList.contains("is-full")) return;
      e.preventDefault();
      var r = view.getBoundingClientRect();
      zoom(Math.exp(-e.deltaY * 0.0016), e.clientX - r.left, e.clientY - r.top);
    }, { passive: false });
    view.addEventListener("keydown", function (e) {
      var s = { ArrowLeft: [60, 0], ArrowRight: [-60, 0], ArrowUp: [0, 60], ArrowDown: [0, -60] }[e.key];
      if (s && e.target === view) { x += s[0]; y += s[1]; apply(); e.preventDefault(); }
      else if (e.key === "+" || e.key === "=") zoom(1.25);
      else if (e.key === "-") zoom(0.8);
    });
    /* Tabbing to an off-screen card would otherwise scroll the clipped view. */
    view.addEventListener("scroll", function () { view.scrollLeft = 0; view.scrollTop = 0; });

    el.addEventListener("mouseover", function (e) { var c = e.target.closest(".fleet-schema-card"); if (c && !drag) trace(c.dataset.schemaTable); });
    el.addEventListener("mouseout", function (e) { if (e.target.closest(".fleet-schema-card")) untrace(); });
    el.onclick = function (e) {
      var b = e.target.closest("button");
      if (!b || moved) { moved = false; return; }
      if (b.dataset.schemaTable) { if (opts.onTable) opts.onTable(b.dataset.schemaTable, m.nodes[b.dataset.schemaTable].issues); return; }
      if (b.dataset.hot) { near(m.nodes[b.dataset.hot]); return; }
      if (b.dataset.heatKind) {
        kindOn[b.dataset.heatKind] = !kindOn[b.dataset.heatKind];
        b.setAttribute("aria-pressed", String(kindOn[b.dataset.heatKind]));
        paint();
        return;
      }
      if (b.dataset.goto) { frame(areaBy[b.dataset.goto]); return; }
      if (b.dataset.role) {
        role = role === b.dataset.role ? null : b.dataset.role;
        el.querySelectorAll(".fleet-schema-map__roles button").forEach(function (o) { o.setAttribute("aria-pressed", String(o.dataset.role === role)); });
        filter();
        return;
      }
      var act = b.dataset.act;
      if (act === "in") zoom(1.3); else if (act === "out") zoom(1 / 1.3); else if (act === "fit") fit();
      else if (act === "full") full(!box.classList.contains("is-full"));
    };
    el.querySelector(".fleet-schema-map__areas").addEventListener("change", function (e) { if (e.target.value) frame(areaBy[e.target.value]); else fit(); });
    el.querySelectorAll("input[data-act]").forEach(function (c) {
      c.addEventListener("change", function () {
        if (c.dataset.act === "findings") { onlyFindings = c.checked; filter(); }
        else if (c.dataset.act === "heat") { setHeat(c.checked); fit(); }
        else box.classList.toggle("hide-likely", !c.checked);
      });
    });
    var find = el.querySelector(".fleet-schema-map__find");
    find.addEventListener("input", function () { query = find.value; filter(); });
    find.addEventListener("keydown", function (e) {
      if (e.key !== "Enter") return;
      var hits = filter(), q = query.trim().toLowerCase();
      var n = hits.filter(function (h) { return shortName(h.k).toLowerCase() === q; })[0] || hits.filter(function (h) { return h.k.toLowerCase().indexOf(q) >= 0; })[0] || hits[0];
      if (n) near(n);
    });
    paint();
    var saved = null;
    try { saved = localStorage.getItem("fleet.dbSchemaHeat"); } catch (e) { /* storage blocked */ }
    setHeat(saved === "1");
    fit();
    return m;
  }

  return { build: build, findIssues: findIssues, heat: heat, step: step, mount: mount, ROLES: ROLES };
});
