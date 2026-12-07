/* The Workflow page's node editor: draws the agent graph as HTML cards and SVG wires that you can drag,
 * zoom, search, filter and trace, like a node-based tool.
 *
 *   AlphadeskFlow.mount(container, cy, opts) -> controller
 *
 * `cy` is a *headless* Cytoscape graph (the model): /workflow/graph.json fills it, and static/workflow_live.js
 * changes it (classes for live states, replay and attacks, rule nodes added and removed). This file only listens
 * to the model's add / remove / data / class / position events and redraws, so the live logic is the same as
 * the dashboard's compact graph.
 *
 * opts:
 *   onOpen(id)          a node was clicked (or chosen in search / the context menu): open its side panel
 *   onRule(id)          a rule card (added by the Risk agent) was clicked
 *   onEscape()          Esc with nothing of ours left to close: the page closes its side panel
 *   fullscreenTarget    element to show full screen (default: the container)
 *   storageKey          localStorage key for the dragged layout and view settings
 *
 * Mouse: drag a card to move it (it snaps to the grid; hold Alt for free moves), drag a lane's title to move
 * the whole lane, drag the background to pan, scroll to zoom, Shift-drag to select several, right-click a card
 * for trace upstream / downstream, click a wire for what it carries. Keys: press ? on the canvas.
 * Layout changes are saved in this browser only; "Reset layout" goes back to alphadesk/workflow_graph.py.
 */
(function () {
  "use strict";

  const SX = 1.25, SY = 1.3;            // model (workflow_graph.py preset) -> canvas pixels
  const SIZE = {node: [212, 76], rule: [164, 50]};
  const GRID = 20, SNAP = 10, TOP = 60;  // TOP: room for the search bar when fitting
  const MIN_K = 0.25, MAX_K = 2.5;
  const KIND = {
    agent: {label: "AI agent", icon: "🤖"}, code: {label: "Code", icon: "⚙️"}, store: {label: "Data store", icon: "🗄️"},
    sim: {label: "Simulated / outside", icon: "🌐"}, human: {label: "Human", icon: "🧑"},
  };
  const STATUS = {built: "✓ built", partial: "◐ partly built", not_built: "○ not built"};
  const LIVE = {working: "⚙ working", alert: "⚠ caught", active: "✓ recent"};
  const WIRE = {flow: "Work flow", guard: "Untrusted text through the Guard", approval: "Human approval",
                data: "Reads / writes data", seller: "Seller Sim message", rule: "Rule from the Risk agent"};
  const MARKERS = ["flow", "guard", "approval", "data", "seller", "rule", "rulenew", "active", "attack", "replay", "hl"];
  const SVGNS = "http://www.w3.org/2000/svg";
  const OFF = 3000;                     // the wire layer spans -OFF..+2*OFF so wires stay hit-testable
  const reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  function h(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function s(tag, attrs) {
    const e = document.createElementNS(SVGNS, tag);
    Object.keys(attrs || {}).forEach(function (k) { e.setAttribute(k, attrs[k]); });
    return e;
  }
  function clamp(v, a, b) { return Math.max(a, Math.min(b, v)); }
  function load(key, fallback) {
    try { const v = JSON.parse(localStorage.getItem(key)); return v == null ? fallback : v; } catch (e) { return fallback; }
  }
  function save(key, value) {
    try { if (value == null) localStorage.removeItem(key); else localStorage.setItem(key, JSON.stringify(value)); } catch (e) { /* ignore */ }
  }

  function mount(container, cy, opts) {
    opts = opts || {};
    const KEY = opts.storageKey || "alphadesk-flow";
    const prefs = Object.assign({labels: true, minimap: true, snap: true, locked: false}, load(KEY + "-ui", {}));
    const preset = {};
    const nodes = new Map();   // id -> {el, w, h, cx, cy, rule}
    const edges = new Map();   // id -> {g, line, hit, dot, label, order}
    const lanes = new Map();   // id -> {el, head, rect}
    const selected = new Set();
    const hiddenKinds = new Set();
    let view = {x: 0, y: 0, k: 1}, rightInset = 0, dirty = false, animId = 0, edgeOrder = 0;
    let hover = null, trace = null, drag = null, menu = null, pop = null, helpOpen = false;

    // ---------------------------------------------------------------- DOM
    container.innerHTML = "";
    container.classList.add("afc");
    container.tabIndex = 0;
    container.setAttribute("role", "region");
    container.setAttribute("aria-roledescription", "node editor");
    container.setAttribute("aria-label", "Workflow node editor. Tab moves between nodes, Enter opens one, press ? for all keys.");
    container.classList.toggle("no-labels", !prefs.labels);

    const world = h("div", "afc-world");
    const laneLayer = h("div", "afc-lanes");
    const svg = s("svg", {class: "afc-wires", width: 3 * OFF, height: 3 * OFF, "aria-hidden": "true"});
    svg.style.left = svg.style.top = -OFF + "px";
    const defs = s("defs");
    MARKERS.forEach(function (m) {
      const mk = s("marker", {id: "afc-m-" + m, viewBox: "0 0 10 10", refX: "9", refY: "5", markerWidth: "7",
                              markerHeight: "7", orient: "auto-start-reverse", markerUnits: "userSpaceOnUse"});
      mk.setAttribute("markerWidth", "12");
      mk.setAttribute("markerHeight", "12");
      const p = s("path", {d: "M 0 1 L 10 5 L 0 9 z", class: "afc-arrow afc-arrow-" + m});
      mk.appendChild(p);
      defs.appendChild(mk);
    });
    svg.appendChild(defs);
    const wireLayer = s("g", {transform: "translate(" + OFF + " " + OFF + ")"});
    svg.appendChild(wireLayer);
    const labelLayer = h("div", "afc-labels");
    const nodeLayer = h("div", "afc-nodes");
    world.append(laneLayer, svg, labelLayer, nodeLayer);
    container.appendChild(world);

    // overlay UI (not zoomed)
    const top = h("div", "afc-ui afc-top");
    const searchWrap = h("div", "afc-search");
    const search = h("input");
    search.type = "search";
    search.placeholder = "Search nodes…  ( / )";
    search.setAttribute("aria-label", "Search nodes");
    search.setAttribute("role", "combobox");
    search.setAttribute("aria-expanded", "false");
    search.setAttribute("aria-controls", "afc-results");
    search.autocomplete = "off";
    const results = h("ul", "afc-results");
    results.id = "afc-results";
    results.setAttribute("role", "listbox");
    results.hidden = true;
    searchWrap.append(h("span", "afc-search-icon", "⌕"), search, results);
    const chips = h("div", "afc-chips");
    chips.setAttribute("role", "group");
    chips.setAttribute("aria-label", "Show or hide a kind of node");
    Object.keys(KIND).forEach(function (k) {
      const b = h("button", "afc-chip k-" + k);
      b.type = "button";
      b.dataset.kind = k;
      b.setAttribute("aria-pressed", "true");
      b.title = "Show / hide " + KIND[k].label + " nodes";
      b.append(h("span", "afc-chip-dot"), document.createTextNode(KIND[k].label));
      chips.appendChild(b);
    });
    top.append(searchWrap, chips);

    const tools = h("div", "afc-ui afc-tools");
    tools.setAttribute("role", "toolbar");
    tools.setAttribute("aria-label", "Canvas controls");
    function tool(id, icon, label, keyHint) {
      const b = h("button", "afc-tool", icon);
      b.type = "button";
      b.dataset.tool = id;
      b.title = label + (keyHint ? "  (" + keyHint + ")" : "");
      b.setAttribute("aria-label", label);
      tools.appendChild(b);
      return b;
    }
    tool("zoom-in", "+", "Zoom in", "+");
    tool("zoom-out", "−", "Zoom out", "−");
    const zoomLabel = tool("zoom-reset", "100%", "Zoom to 100%", "0");
    zoomLabel.classList.add("afc-zoom");
    tool("fit", "⤢", "Fit everything", "F");
    tools.appendChild(h("span", "afc-sep"));
    const lockBtn = tool("lock", "🔓", "Lock the layout (no dragging)", "K");
    const labelBtn = tool("labels", "🏷", "Show wire labels", "L");
    const mapBtn = tool("minimap", "🗺", "Show the minimap", "M");
    const snapBtn = tool("snap", "#", "Snap to grid", "G");
    tool("reset", "↺", "Reset layout", "");
    tool("fullscreen", "⛶", "Full screen", "Shift+F");
    tool("help", "?", "Keyboard and mouse help", "?");

    const minimap = h("canvas", "afc-ui afc-minimap");
    minimap.setAttribute("role", "img");
    minimap.setAttribute("aria-label", "Minimap: the whole graph and the part on screen. Click or drag to move there.");
    const hint = h("div", "afc-ui afc-hint",
      "Drag cards to arrange · drag the background to pan · scroll to zoom · Shift-drag to select · right-click a card to trace");
    const marquee = h("div", "afc-marquee");
    marquee.hidden = true;
    const help = h("div", "afc-ui afc-help");
    help.hidden = true;
    help.setAttribute("role", "dialog");
    help.setAttribute("aria-label", "Keyboard and mouse help");
    help.innerHTML =
      '<div class="afc-help-head"><strong>Keyboard and mouse</strong><button type="button" data-tool="help" aria-label="Close help">✕</button></div>' +
      "<dl>" +
      [["Click a card", "open its side panel"], ["Drag a card / lane title", "move it (Alt: no snapping)"],
       ["Drag background · scroll", "pan · zoom"], ["Shift-drag · Shift-click", "select several, then drag them together"],
       ["Right-click a card", "trace what feeds it / what it affects"], ["Click a wire", "what it carries"],
       ["Double-click", "zoom to a card · fit (background)"], ["Tab · Enter", "move between cards · open one"],
       ["Arrow keys", "nudge the selected cards (Shift: more), or pan"], ["/ or Ctrl+K", "search"],
       ["F · 0 · + −", "fit · 100% · zoom"], ["L · M · G · K", "labels · minimap · snap · lock"],
       ["Shift+F", "full screen"], ["Esc", "close menus, clear the trace, close the panel"]]
        .map(function (r) { return "<dt>" + r[0] + "</dt><dd>" + r[1] + "</dd>"; }).join("") + "</dl>";
    container.append(top, tools, minimap, hint, marquee, help);

    // ---------------------------------------------------------------- model -> DOM
    function isLane(n) { return n.hasClass("lane"); }
    function canvasPos(n) { const p = n.position(); return {x: p.x * SX, y: p.y * SY}; }

    function makeNode(n) {
      if (isLane(n)) return makeLane(n);
      const id = n.id(), rule = n.hasClass("rule-node");
      const size = rule ? SIZE.rule : SIZE.node;
      const el = h("div");
      el.dataset.id = id;
      el.tabIndex = 0;
      el.setAttribute("role", "button");
      if (rule) {
        el.appendChild(h("span", "afc-rule-text"));  // the label from workflow_live.js starts with 📜
      } else {
        const kind = n.data("kind");
        el.style.setProperty("--kc", n.data("color") || "#64748b");
        const head = h("div", "afc-head");
        const titles = h("div", "afc-titles");
        titles.append(h("div", "afc-title", n.data("label")),
                      h("div", "afc-sub", (KIND[kind] ? KIND[kind].label : kind) + " · WP " + (n.data("wp") || "?")));
        head.append(h("span", "afc-icon", n.data("icon") || (KIND[kind] ? KIND[kind].icon : "•")), titles);
        const foot = h("div", "afc-foot");
        foot.append(h("span", "afc-badge afc-status", STATUS[n.data("status")] || ""),
                    h("span", "afc-badge afc-live"), h("span", "afc-count"));
        el.append(head, foot);
      }
      ["t", "r", "b", "l"].forEach(function (side) { el.appendChild(h("i", "afc-port " + side)); });
      nodeLayer.appendChild(el);
      nodes.set(id, {el: el, w: size[0], h: size[1], cx: 0, cy: 0, rule: rule});
      if (!rule && !(id in preset)) preset[id] = Object.assign({}, n.position());
      updateNode(n);
    }

    function makeLane(n) {
      const el = h("div", "afc-lane " + n.id());
      const head = h("div", "afc-lane-head");
      head.append(h("span", "afc-grip", "⠿"), document.createTextNode(n.data("label")));
      head.title = "Drag to move the whole lane";
      el.appendChild(head);
      el.dataset.lane = n.id();
      laneLayer.appendChild(el);
      lanes.set(n.id(), {el: el, head: head, rect: null});
    }

    function makeEdge(e) {
      const id = e.id();
      const g = s("g", {class: "afc-edge"});
      g.dataset.id = id;
      const pid = "afc-p-" + (++edgeOrder);
      const hit = s("path", {class: "afc-hit"});
      const line = s("path", {class: "afc-line", id: pid});
      const dot = s("circle", {class: "afc-dot", r: "4.5"});
      if (!reduceMotion) {
        const anim = s("animateMotion", {dur: "1.3s", repeatCount: "indefinite"});
        const mp = s("mpath");
        mp.setAttributeNS("http://www.w3.org/1999/xlink", "href", "#" + pid);
        mp.setAttribute("href", "#" + pid);
        anim.appendChild(mp);
        dot.appendChild(anim);
      }
      g.append(hit, line, dot);
      wireLayer.appendChild(g);
      const label = h("span", "afc-elabel");
      label.dataset.id = id;
      labelLayer.appendChild(label);
      edges.set(id, {g: g, line: line, hit: hit, dot: dot, label: label, order: edgeOrder});
      updateEdge(e);
    }

    function updateNode(n) {
      const rec = nodes.get(n.id());
      if (!rec) return;
      const d = n.data();
      if (rec.rule) {
        rec.el.querySelector(".afc-rule-text").textContent = d.label || "Rule";
        rec.el.title = (d.label || "Rule") + " · click to open the Rulebook";
        rec.el.setAttribute("aria-label", (d.label || "Rule") + ", a rule from the Risk agent. Opens the Rulebook.");
      } else {
        const live = LIVE[d.live] || "";
        rec.el.querySelector(".afc-live").textContent = live;
        rec.el.querySelector(".afc-count").textContent = d.event_count ? d.event_count + " ev" : "";
        rec.el.title = d.label + " · " + (d.does || "");
        rec.el.setAttribute("aria-label", d.label + ", " + (KIND[d.kind] ? KIND[d.kind].label : d.kind) + ", " +
          (d.status_word || STATUS[d.status] || "") + ", " + (d.event_count || 0) + " events" + (live ? ", " + live : ""));
      }
      nodeClass(n.id());
    }

    function updateEdge(e) {
      const rec = edges.get(e.id());
      if (!rec) return;
      const text = e.hasClass("attack") ? (e.data("attack_label") || "⚠ attack caught") : (e.data("label") || "");
      rec.label.textContent = text;
      rec.label.hidden = !text;
      edgeClass(e.id());
    }

    function kindOf(id) { const n = cy.getElementById(id); return n.length ? n.data("kind") : null; }

    function nodeClass(id) {
      const rec = nodes.get(id), n = cy.getElementById(id);
      if (!rec || !n.length) return;
      const kind = n.data("kind");
      const c = ["afc-node", rec.rule ? "afc-rule" : "k-" + kind, rec.rule ? "" : "s-" + n.data("status")];
      n.classes().forEach(function (x) { c.push(x); });
      if (selected.has(id)) c.push("sel");
      if (hover && hover.nodes.has(id)) c.push(hover.id === id ? "hov" : "nb");
      if (kind && hiddenKinds.has(kind)) c.push("kind-off");
      if (trace) c.push(trace.nodes.has(id) ? (trace.root === id ? "trace-root" : "trace-on") : "trace-dim");
      rec.el.className = c.join(" ");
    }

    function edgeClass(id) {
      const rec = edges.get(id), e = cy.getElementById(id);
      if (!rec || !e.length) return;
      const kind = e.data("kind") || (e.hasClass("rule-edge") ? "rule" : "flow");
      const c = ["afc-edge", "k-" + kind];
      e.classes().forEach(function (x) { c.push(x); });
      if (hover && hover.edges.has(id)) c.push("hl");
      if (hiddenKinds.has(kindOf(e.data("source"))) || hiddenKinds.has(kindOf(e.data("target")))) c.push("kind-off");
      if (trace) c.push(trace.edges.has(id) ? "trace-on" : "trace-dim");
      if (pop && pop.id === id) c.push("picked-wire");
      const cls = c.join(" ");
      rec.g.setAttribute("class", cls);
      rec.label.className = "afc-elabel " + cls.replace("afc-edge", "");
    }

    function refreshAll() {
      nodes.forEach(function (_, id) { nodeClass(id); });
      edges.forEach(function (_, id) { edgeClass(id); });
      container.classList.toggle("afc-hovering", !!hover);
      container.classList.toggle("afc-tracing", !!trace);
      schedule();
    }

    cy.nodes().forEach(makeNode);
    cy.edges().forEach(makeEdge);

    // the saved layout (model coordinates); rule cards follow the Rulebook, so they are never saved
    const saved = load(KEY + "-layout", {});
    Object.keys(saved).forEach(function (id) {
      const n = cy.getElementById(id);
      if (n.length && nodes.has(id) && !nodes.get(id).rule) n.position(saved[id]);
    });

    cy.on("add", function (evt) {
      const t = evt.target;
      if (t.isNode()) makeNode(t); else makeEdge(t);
      schedule();
    });
    cy.on("remove", function (evt) {
      const t = evt.target, id = t.id();
      const map = t.isNode() ? nodes : edges;
      const rec = map.get(id);
      if (rec) {
        (rec.el || rec.g).remove();
        if (rec.label) rec.label.remove();
        map.delete(id);
        selected.delete(id);
      }
      schedule();
    });
    cy.on("data", function (evt) { const t = evt.target; if (t.isNode()) updateNode(t); else updateEdge(t); });
    cy.on("class", function (evt) {
      const t = evt.target;
      if (t.isNode()) nodeClass(t.id()); else updateEdge(t);
    });
    cy.on("position", schedule);

    // ---------------------------------------------------------------- geometry
    function schedule() {
      if (dirty) return;
      dirty = true;
      requestAnimationFrame(render);
    }

    const NORMAL = {l: [-1, 0], r: [1, 0], t: [0, -1], b: [0, 1]};

    function sidePoint(rec, side, off) {
      if (side === "l") return [rec.cx - rec.w / 2, rec.cy + off];
      if (side === "r") return [rec.cx + rec.w / 2, rec.cy + off];
      if (side === "t") return [rec.cx + off, rec.cy - rec.h / 2];
      return [rec.cx + off, rec.cy + rec.h / 2];
    }

    function render() {
      dirty = false;
      nodes.forEach(function (rec, id) {
        const n = cy.getElementById(id);
        if (!n.length) return;
        const p = canvasPos(n);
        rec.cx = p.x;
        rec.cy = p.y;
        rec.el.style.left = (p.x - rec.w / 2) + "px";
        rec.el.style.top = (p.y - rec.h / 2) + "px";
      });
      // lanes wrap their nodes
      lanes.forEach(function (rec, laneId) {
        let x1 = Infinity, y1 = Infinity, x2 = -Infinity, y2 = -Infinity;
        nodes.forEach(function (nr, id) {
          if (cy.getElementById(id).data("parent") !== laneId) return;
          x1 = Math.min(x1, nr.cx - nr.w / 2); y1 = Math.min(y1, nr.cy - nr.h / 2);
          x2 = Math.max(x2, nr.cx + nr.w / 2); y2 = Math.max(y2, nr.cy + nr.h / 2);
        });
        if (x1 === Infinity) { rec.el.hidden = true; rec.rect = null; return; }
        rec.el.hidden = false;
        rec.rect = {x: x1 - 26, y: y1 - 46, w: x2 - x1 + 52, h: y2 - y1 + 72};
        Object.assign(rec.el.style, {left: rec.rect.x + "px", top: rec.rect.y + "px",
                                     width: rec.rect.w + "px", height: rec.rect.h + "px"});
      });
      // wires: pick the facing sides, spread several wires along one side, then a cubic curve
      const sides = new Map();
      const live = [];
      edges.forEach(function (rec, id) {
        const e = cy.getElementById(id);
        const a = nodes.get(e.data("source")), b = nodes.get(e.data("target"));
        if (!e.length || !a || !b) { rec.g.style.display = "none"; rec.label.hidden = true; return; }
        rec.g.style.display = "";
        const dx = b.cx - a.cx, dy = b.cy - a.cy;
        const gx = Math.abs(dx) - (a.w + b.w) / 2, gy = Math.abs(dy) - (a.h + b.h) / 2;
        if (gx >= gy) { rec.ss = dx >= 0 ? "r" : "l"; rec.ts = dx >= 0 ? "l" : "r"; }
        else { rec.ss = dy >= 0 ? "b" : "t"; rec.ts = dy >= 0 ? "t" : "b"; }
        [[e.data("source"), rec.ss, "p0", b], [e.data("target"), rec.ts, "p3", a]].forEach(function (x) {
          const key = x[0] + "|" + x[1];
          if (!sides.has(key)) sides.set(key, []);
          sides.get(key).push({rec: rec, end: x[2], other: x[3]});
        });
        live.push(rec);
      });
      sides.forEach(function (list, key) {
        const parts = key.split("|"), rec = nodes.get(parts[0]), side = parts[1];
        const across = side === "t" || side === "b";
        list.sort(function (p, q) {
          return (across ? p.other.cx - q.other.cx : p.other.cy - q.other.cy) || (p.rec.order - q.rec.order);
        });
        const span = (across ? rec.w : rec.h) * (across ? 0.6 : 0.56);
        list.forEach(function (it, i) {
          const off = list.length === 1 ? 0 : -span / 2 + span * i / (list.length - 1);
          it.rec[it.end] = sidePoint(rec, side, off);
        });
      });
      live.forEach(function (rec) {
        const p0 = rec.p0, p3 = rec.p3, n0 = NORMAL[rec.ss], n3 = NORMAL[rec.ts];
        const c = clamp(Math.hypot(p3[0] - p0[0], p3[1] - p0[1]) * 0.42, 28, 160);
        const c1 = [p0[0] + n0[0] * c, p0[1] + n0[1] * c], c2 = [p3[0] + n3[0] * c, p3[1] + n3[1] * c];
        const d = "M" + p0[0] + " " + p0[1] + " C" + c1[0] + " " + c1[1] + " " + c2[0] + " " + c2[1] + " " + p3[0] + " " + p3[1];
        rec.line.setAttribute("d", d);
        rec.hit.setAttribute("d", d);
        const mx = 0.125 * p0[0] + 0.375 * c1[0] + 0.375 * c2[0] + 0.125 * p3[0];
        const my = 0.125 * p0[1] + 0.375 * c1[1] + 0.375 * c2[1] + 0.125 * p3[1];
        rec.label.style.left = mx + "px";
        rec.label.style.top = my + "px";
      });
      drawMinimap();
    }

    function contentBounds() {
      let x1 = Infinity, y1 = Infinity, x2 = -Infinity, y2 = -Infinity;
      nodes.forEach(function (r) {
        x1 = Math.min(x1, r.cx - r.w / 2); y1 = Math.min(y1, r.cy - r.h / 2);
        x2 = Math.max(x2, r.cx + r.w / 2); y2 = Math.max(y2, r.cy + r.h / 2);
      });
      lanes.forEach(function (l) {
        if (!l.rect) return;
        x1 = Math.min(x1, l.rect.x); y1 = Math.min(y1, l.rect.y);
        x2 = Math.max(x2, l.rect.x + l.rect.w); y2 = Math.max(y2, l.rect.y + l.rect.h);
      });
      if (x1 === Infinity) return {x: 0, y: 0, w: 100, h: 100};
      return {x: x1, y: y1, w: x2 - x1, h: y2 - y1};
    }

    // ---------------------------------------------------------------- view
    function applyView() {
      world.style.transform = "translate(" + view.x + "px," + view.y + "px) scale(" + view.k + ")";
      const g = GRID * view.k;
      container.style.backgroundSize = g + "px " + g + "px";
      container.style.backgroundPosition = view.x + "px " + view.y + "px";
      container.classList.toggle("afc-far", view.k < 0.55);
      zoomLabel.textContent = Math.round(view.k * 100) + "%";
      drawMinimap();
    }

    let goal = null;  // where a running animation is heading, so a second move builds on it
    function animateTo(to, ms) {
      cancelAnimationFrame(animId);
      goal = null;
      if (reduceMotion || ms === 0) { view = to; applyView(); return; }
      goal = to;
      const from = Object.assign({}, view), t0 = performance.now(), dur = ms || 300;
      function step(t) {
        const p = Math.min(1, (t - t0) / dur), e = 1 - Math.pow(1 - p, 3);
        view = {x: from.x + (to.x - from.x) * e, y: from.y + (to.y - from.y) * e, k: from.k + (to.k - from.k) * e};
        applyView();
        if (p < 1) animId = requestAnimationFrame(step); else goal = null;
      }
      animId = requestAnimationFrame(step);
    }

    function visible() {
      return {w: Math.max(200, container.clientWidth - rightInset), h: container.clientHeight};
    }

    function fit(ms) {
      render();
      const b = contentBounds(), v = visible();
      const k = clamp(Math.min((v.w - 80) / b.w, (v.h - TOP - 50) / b.h), MIN_K, 1.15);
      animateTo({k: k, x: (v.w - b.w * k) / 2 - b.x * k, y: TOP + (v.h - TOP - b.h * k) / 2 - b.y * k}, ms);
    }

    function zoomAt(px, py, k, ms) {
      k = clamp(k, MIN_K, MAX_K);
      const wx = (px - view.x) / view.k, wy = (py - view.y) / view.k;
      animateTo({k: k, x: px - wx * k, y: py - wy * k}, ms);
    }

    function zoomBy(f) { const v = visible(); zoomAt(v.w / 2, v.h / 2, view.k * f, 180); }

    function centerOn(id, k) {
      const rec = nodes.get(id);
      if (!rec) return;
      render();
      const v = visible();
      k = k || (goal || view).k;
      animateTo({k: k, x: v.w / 2 - rec.cx * k, y: (v.h + TOP) / 2 - rec.cy * k});
    }

    function reveal(id) {
      const rec = nodes.get(id);
      if (!rec) return;
      render();
      const v = visible(), m = 30, at = goal || view;
      const x1 = rec.cx * at.k + at.x - rec.w * at.k / 2, x2 = x1 + rec.w * at.k;
      const y1 = rec.cy * at.k + at.y - rec.h * at.k / 2, y2 = y1 + rec.h * at.k;
      if (x1 < m || x2 > v.w - m || y1 < TOP || y2 > v.h - m) centerOn(id);
    }

    // ---------------------------------------------------------------- minimap
    let colors = {};
    function readColors() {
      const cs = getComputedStyle(container);
      ["--afc-lane", "--afc-lane-border", "--afc-sel", "--afc-card", "--afc-card-border"].forEach(function (v) {
        colors[v] = cs.getPropertyValue(v).trim();
      });
    }
    function drawMinimap() {
      if (!prefs.minimap || !minimap.width) return;
      const ctx = minimap.getContext("2d"), dpr = window.devicePixelRatio || 1;
      const W = minimap.width / dpr, H = minimap.height / dpr;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, W, H);
      const b = contentBounds(), v = visible();
      const vp = {x: -view.x / view.k, y: -view.y / view.k, w: v.w / view.k, h: v.h / view.k};
      const x1 = Math.min(b.x, vp.x), y1 = Math.min(b.y, vp.y);
      const x2 = Math.max(b.x + b.w, vp.x + vp.w), y2 = Math.max(b.y + b.h, vp.y + vp.h);
      const sc = Math.min((W - 12) / (x2 - x1), (H - 12) / (y2 - y1));
      const ox = (W - (x2 - x1) * sc) / 2 - x1 * sc, oy = (H - (y2 - y1) * sc) / 2 - y1 * sc;
      minimap._map = {sc: sc, ox: ox, oy: oy};
      lanes.forEach(function (l) {
        if (!l.rect) return;
        ctx.fillStyle = colors["--afc-lane"] || "#eee";
        ctx.strokeStyle = colors["--afc-lane-border"] || "#ccc";
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.rect(l.rect.x * sc + ox, l.rect.y * sc + oy, l.rect.w * sc, l.rect.h * sc);
        ctx.fill();
        ctx.stroke();
      });
      nodes.forEach(function (r, id) {
        const n = cy.getElementById(id);
        const off = r.el.classList.contains("kind-off") || r.el.classList.contains("faded") ||
                    r.el.classList.contains("trace-dim") || r.el.classList.contains("replay-dim");
        ctx.globalAlpha = off ? 0.25 : 1;
        ctx.fillStyle = r.rule ? "#d97706" : (n.data("color") || "#64748b");
        ctx.fillRect((r.cx - r.w / 2) * sc + ox, (r.cy - r.h / 2) * sc + oy, Math.max(2, r.w * sc), Math.max(2, r.h * sc));
        if (r.el.classList.contains("live-alert")) {
          ctx.strokeStyle = "#ef4444";
          ctx.lineWidth = 2;
          ctx.strokeRect((r.cx - r.w / 2) * sc + ox - 2, (r.cy - r.h / 2) * sc + oy - 2, r.w * sc + 4, r.h * sc + 4);
        }
      });
      ctx.globalAlpha = 1;
      ctx.strokeStyle = colors["--afc-sel"] || "#2563eb";
      ctx.lineWidth = 1.5;
      ctx.fillStyle = "rgba(37, 99, 235, 0.08)";
      ctx.fillRect(vp.x * sc + ox, vp.y * sc + oy, vp.w * sc, vp.h * sc);
      ctx.strokeRect(vp.x * sc + ox, vp.y * sc + oy, vp.w * sc, vp.h * sc);
    }
    function sizeMinimap() {
      const dpr = window.devicePixelRatio || 1;
      minimap.width = 220 * dpr;
      minimap.height = 140 * dpr;
    }
    function minimapJump(e) {
      const m = minimap._map;
      if (!m) return;
      const r = minimap.getBoundingClientRect();
      const wx = (e.clientX - r.left - m.ox) / m.sc, wy = (e.clientY - r.top - m.oy) / m.sc;
      const v = visible();
      animateTo({k: view.k, x: v.w / 2 - wx * view.k, y: v.h / 2 - wy * view.k}, 0);
    }
    minimap.addEventListener("pointerdown", function (e) {
      e.stopPropagation();
      minimap.setPointerCapture(e.pointerId);
      minimapJump(e);
      const move = function (ev) { minimapJump(ev); };
      const up = function () { minimap.removeEventListener("pointermove", move); minimap.removeEventListener("pointerup", up); };
      minimap.addEventListener("pointermove", move);
      minimap.addEventListener("pointerup", up);
    });

    // ---------------------------------------------------------------- selection, hover, trace, filters
    function select(ids, add) {
      if (!add) selected.clear();
      ids.forEach(function (id) { if (nodes.has(id)) selected.add(id); });
      refreshAll();
    }
    function clearSelection() { selected.clear(); refreshAll(); }

    function setHover(id, edgeId) {
      if (!id && !edgeId) { if (hover) { hover = null; refreshAll(); } return; }
      const ns = new Set(), es = new Set();
      if (id) {
        const n = cy.getElementById(id);
        ns.add(id);
        n.connectedEdges().forEach(function (e) { es.add(e.id()); ns.add(e.data("source")); ns.add(e.data("target")); });
      } else {
        const e = cy.getElementById(edgeId);
        es.add(edgeId);
        ns.add(e.data("source"));
        ns.add(e.data("target"));
      }
      hover = {id: id, nodes: ns, edges: es};
      refreshAll();
    }

    function setTrace(id, dir) {
      const n = cy.getElementById(id);
      if (!n.length) return;
      const reach = dir === "up" ? n.predecessors() : n.successors();
      const ns = new Set([id]), es = new Set();
      reach.forEach(function (x) { if (x.isNode()) ns.add(x.id()); else es.add(x.id()); });
      trace = {root: id, dir: dir, nodes: ns, edges: es};
      refreshAll();
      announce((dir === "up" ? "Upstream of " : "Downstream of ") + n.data("label") + ": " + (ns.size - 1) +
               " node" + (ns.size === 2 ? "" : "s") + ". Esc clears.");
    }
    function clearTrace() { if (trace) { trace = null; refreshAll(); announce(""); } }

    const status = h("div", "afc-ui afc-toast");
    status.setAttribute("role", "status");
    status.setAttribute("aria-live", "polite");
    status.hidden = true;
    container.appendChild(status);
    function announce(text) { status.textContent = text; status.hidden = !text; }

    chips.addEventListener("click", function (e) {
      const b = e.target.closest(".afc-chip");
      if (!b) return;
      const k = b.dataset.kind;
      if (hiddenKinds.has(k)) hiddenKinds.delete(k); else hiddenKinds.add(k);
      b.setAttribute("aria-pressed", hiddenKinds.has(k) ? "false" : "true");
      refreshAll();
    });

    // ---------------------------------------------------------------- pointer
    function toWorld(e) {
      const r = container.getBoundingClientRect();
      return {x: (e.clientX - r.left - view.x) / view.k, y: (e.clientY - r.top - view.y) / view.k,
              sx: e.clientX - r.left, sy: e.clientY - r.top};
    }

    function startNodesDrag(e, ids, kind) {
      const orig = {};
      ids.forEach(function (id) { orig[id] = Object.assign({}, cy.getElementById(id).position()); });
      return {type: kind, ids: ids, orig: orig, sx: e.clientX, sy: e.clientY, moved: false};
    }

    container.addEventListener("pointerdown", function (e) {
      if (e.button === 2) return;
      if (e.target.closest(".afc-ui")) return;
      closeMenus();
      container.focus({preventScroll: true});
      const card = e.target.closest(".afc-node");
      const laneHead = e.target.closest(".afc-lane-head");
      const wire = e.target.closest(".afc-edge, .afc-elabel");
      if (e.button === 1) {
        drag = {type: "pan", sx: e.clientX, sy: e.clientY, orig: Object.assign({}, view), moved: false};
      } else if (card) {
        const id = card.dataset.id;
        if (e.shiftKey || e.ctrlKey || e.metaKey) {
          if (selected.has(id)) selected.delete(id); else selected.add(id);
          refreshAll();
        } else if (!selected.has(id)) {
          select([id]);
        }
        const ids = Array.from(selected).filter(function (x) { return nodes.has(x) && !nodes.get(x).rule; });
        drag = prefs.locked || !ids.length
          ? {type: "pan", sx: e.clientX, sy: e.clientY, orig: Object.assign({}, view), moved: false, click: id}
          : Object.assign(startNodesDrag(e, ids, "nodes"), {click: id, additive: e.shiftKey || e.ctrlKey || e.metaKey});
      } else if (laneHead && !prefs.locked) {
        const laneId = laneHead.parentElement.dataset.lane;
        const ids = [];
        nodes.forEach(function (r, id) { if (!r.rule && cy.getElementById(id).data("parent") === laneId) ids.push(id); });
        drag = startNodesDrag(e, ids, "lane");
      } else if (wire) {
        drag = {type: "wire", id: wire.dataset.id || wire.closest("[data-id]").dataset.id, sx: e.clientX, sy: e.clientY,
                orig: Object.assign({}, view), moved: false};
      } else if (e.shiftKey) {
        const p = toWorld(e);
        drag = {type: "marquee", sx: e.clientX, sy: e.clientY, x0: p.sx, y0: p.sy, moved: false};
      } else {
        drag = {type: "pan", sx: e.clientX, sy: e.clientY, orig: Object.assign({}, view), moved: false, background: true};
      }
      container.setPointerCapture(e.pointerId);
      container.classList.add("afc-dragging-" + drag.type);
    });

    container.addEventListener("pointermove", function (e) {
      if (!drag) return;
      const dx = e.clientX - drag.sx, dy = e.clientY - drag.sy;
      if (!drag.moved && Math.hypot(dx, dy) < 4) return;
      drag.moved = true;
      if (drag.type === "pan" || drag.type === "wire") {
        cancelAnimationFrame(animId);
        goal = null;
        view = {x: drag.orig.x + dx, y: drag.orig.y + dy, k: view.k};
        applyView();
      } else if (drag.type === "nodes" || drag.type === "lane") {
        const snap = prefs.snap && !e.altKey;
        cy.batch(function () {
          drag.ids.forEach(function (id, i) {
            const o = drag.orig[id];
            let x = o.x * SX + dx / view.k, y = o.y * SY + dy / view.k;
            if (snap && i === 0) {  // snap the first card, move the rest by the same amount
              drag.snapDx = Math.round(x / SNAP) * SNAP - x;
              drag.snapDy = Math.round(y / SNAP) * SNAP - y;
            }
            if (snap) { x += drag.snapDx; y += drag.snapDy; }
            cy.getElementById(id).position({x: x / SX, y: y / SY});
          });
        });
      } else if (drag.type === "marquee") {
        const r = container.getBoundingClientRect();
        const x = Math.min(drag.x0, e.clientX - r.left), y = Math.min(drag.y0, e.clientY - r.top);
        const w = Math.abs(e.clientX - r.left - drag.x0), hh = Math.abs(e.clientY - r.top - drag.y0);
        Object.assign(marquee.style, {left: x + "px", top: y + "px", width: w + "px", height: hh + "px"});
        marquee.hidden = false;
        const wx1 = (x - view.x) / view.k, wy1 = (y - view.y) / view.k;
        const wx2 = (x + w - view.x) / view.k, wy2 = (y + hh - view.y) / view.k;
        selected.clear();
        nodes.forEach(function (rr, id) {
          if (rr.cx + rr.w / 2 > wx1 && rr.cx - rr.w / 2 < wx2 && rr.cy + rr.h / 2 > wy1 && rr.cy - rr.h / 2 < wy2) selected.add(id);
        });
        refreshAll();
      }
    });

    function endDrag(e) {
      if (!drag) return;
      const d = drag;
      drag = null;
      container.classList.remove("afc-dragging-" + d.type);
      marquee.hidden = true;
      if ((d.type === "nodes" || d.type === "lane") && d.moved) saveLayout();
      if (!d.moved && e && e.type === "pointerup") {
        if (d.click) {
          const rec = nodes.get(d.click);
          if (!d.additive) {
            if (rec && rec.rule) { if (opts.onRule) opts.onRule(d.click); }
            else if (opts.onOpen) opts.onOpen(d.click);
          }
        } else if (d.type === "wire") {
          openWire(d.id, e);
        } else if (d.background) {
          clearSelection();
        }
      }
    }
    container.addEventListener("pointerup", endDrag);
    container.addEventListener("pointercancel", endDrag);

    container.addEventListener("wheel", function (e) {
      if (e.target.closest(".afc-results, .afc-help")) return;
      e.preventDefault();
      const r = container.getBoundingClientRect();
      const f = Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : 0.0016));
      cancelAnimationFrame(animId);
      goal = null;
      const k = clamp(view.k * f, MIN_K, MAX_K), px = e.clientX - r.left, py = e.clientY - r.top;
      const wx = (px - view.x) / view.k, wy = (py - view.y) / view.k;
      view = {k: k, x: px - wx * k, y: py - wy * k};
      applyView();
    }, {passive: false});

    container.addEventListener("dblclick", function (e) {
      if (e.target.closest(".afc-ui")) return;
      const card = e.target.closest(".afc-node");
      if (card) centerOn(card.dataset.id, Math.max(view.k, 1.2)); else if (!e.target.closest(".afc-edge, .afc-elabel")) fit();
    });

    container.addEventListener("mouseover", function (e) {
      if (drag) return;
      const card = e.target.closest(".afc-node");
      const wire = e.target.closest(".afc-edge, .afc-elabel");
      if (card) { if (!hover || hover.id !== card.dataset.id) setHover(card.dataset.id); }
      else if (wire) { const id = wire.dataset.id; if (!hover || !hover.edges.has(id) || hover.id) setHover(null, id); }
      else if (hover) setHover(null);
    });
    container.addEventListener("mouseleave", function () { if (!drag) setHover(null); });

    // ---------------------------------------------------------------- context menu and wire popover
    function closeMenus() {
      if (menu) { menu.remove(); menu = null; }
      if (pop) { pop.el.remove(); pop = null; refreshAll(); }
    }

    function placeAt(el, e) {
      const r = container.getBoundingClientRect();
      container.appendChild(el);
      const x = clamp(e.clientX - r.left, 8, container.clientWidth - el.offsetWidth - 8);
      const y = clamp(e.clientY - r.top, 8, container.clientHeight - el.offsetHeight - 8);
      el.style.left = x + "px";
      el.style.top = y + "px";
    }

    function openMenu(e, id) {
      closeMenus();
      const el = h("div", "afc-ui afc-menu");
      el.setAttribute("role", "menu");
      const items = id ? [
        ["Open details", function () { if (nodes.get(id).rule) { if (opts.onRule) opts.onRule(id); } else if (opts.onOpen) opts.onOpen(id); }],
        ["Zoom to it", function () { centerOn(id, Math.max(view.k, 1.2)); }],
        ["⬆ Trace upstream (what feeds it)", function () { setTrace(id, "up"); }],
        ["⬇ Trace downstream (what it affects)", function () { setTrace(id, "down"); }],
      ] : [
        ["Fit everything", function () { fit(); }],
        ["Select all", function () { select(Array.from(nodes.keys())); }],
        ["Reset layout", resetLayout],
      ];
      if (trace) items.push(["Clear the trace", clearTrace]);
      items.forEach(function (it) {
        const b = h("button", "afc-menu-item", it[0]);
        b.type = "button";
        b.setAttribute("role", "menuitem");
        b.addEventListener("click", function () { closeMenus(); container.focus({preventScroll: true}); it[1](); });
        el.appendChild(b);
      });
      placeAt(el, e);
      menu = el;
      const first = el.querySelector("button");
      if (first) first.focus({preventScroll: true});
    }

    container.addEventListener("contextmenu", function (e) {
      if (e.target.closest(".afc-ui")) return;
      e.preventDefault();
      const card = e.target.closest(".afc-node");
      if (card && !selected.has(card.dataset.id)) select([card.dataset.id]);
      openMenu(e, card ? card.dataset.id : null);
    });

    function openWire(id, e) {
      closeMenus();
      const edge = cy.getElementById(id);
      if (!edge.length) return;
      const a = cy.getElementById(edge.data("source")), b = cy.getElementById(edge.data("target"));
      const kind = edge.data("kind") || (edge.hasClass("rule-edge") ? "rule" : "flow");
      const el = h("div", "afc-ui afc-pop k-" + kind);
      el.setAttribute("role", "dialog");
      el.setAttribute("aria-label", "Wire " + a.data("label") + " to " + b.data("label"));
      const title = h("div", "afc-pop-title");
      title.append(h("span", "", a.data("label")), h("span", "afc-pop-arrow", " → "), h("span", "", b.data("label")));
      const what = h("div", "afc-pop-what", "“" + (edge.data("label") || "") + "”");
      const kindEl = h("div", "afc-pop-kind");
      kindEl.append(h("span", "afc-pop-swatch"), document.createTextNode(WIRE[kind] || kind));
      el.append(title, what, kindEl);
      if (edge.hasClass("attack")) el.appendChild(h("div", "afc-pop-attack", edge.data("attack_label") || "⚠ attack caught on this wire"));
      const row = h("div", "afc-pop-row");
      [a, b].forEach(function (n) {
        if (n.hasClass("rule-node")) return;
        const btn = h("button", "afc-pop-btn", "Open " + n.data("label"));
        btn.type = "button";
        btn.addEventListener("click", function () { closeMenus(); container.focus({preventScroll: true}); if (opts.onOpen) opts.onOpen(n.id()); });
        row.appendChild(btn);
      });
      el.appendChild(row);
      placeAt(el, e);
      pop = {el: el, id: id};
      refreshAll();
    }

    // ---------------------------------------------------------------- search
    let hits = [], hitIndex = 0;
    function runSearch() {
      const q = search.value.trim().toLowerCase();
      results.innerHTML = "";
      hits = [];
      if (!q) { results.hidden = true; search.setAttribute("aria-expanded", "false"); return; }
      nodes.forEach(function (r, id) {
        const n = cy.getElementById(id), d = n.data();
        const hay = [d.label, d.kind, KIND[d.kind] ? KIND[d.kind].label : "", id, (d.agents || []).join(" "), d.does || ""]
          .join(" ").toLowerCase();
        const at = (d.label || "").toLowerCase().indexOf(q);
        if (hay.indexOf(q) >= 0) hits.push({id: id, d: d, rank: at === 0 ? 0 : at > 0 ? 1 : 2});
      });
      hits.sort(function (a, b) { return a.rank - b.rank || String(a.d.label).localeCompare(String(b.d.label)); });
      hits = hits.slice(0, 8);
      hitIndex = 0;
      hits.forEach(function (hit, i) {
        const li = h("li", "afc-result");
        li.id = "afc-hit-" + i;
        li.setAttribute("role", "option");
        li.dataset.id = hit.id;
        li.append(h("span", "afc-result-icon", hit.d.icon || (hit.d.kind ? KIND[hit.d.kind].icon : "📌")),
                  h("span", "afc-result-label", hit.d.label),
                  h("span", "afc-result-kind", KIND[hit.d.kind] ? KIND[hit.d.kind].label : "rule"));
        li.addEventListener("pointerdown", function (ev) { ev.preventDefault(); choose(hit.id); });
        results.appendChild(li);
      });
      if (!hits.length) results.appendChild(h("li", "afc-result afc-none", "No node matches “" + search.value + "”"));
      results.hidden = false;
      search.setAttribute("aria-expanded", "true");
      markHit();
    }
    function markHit() {
      Array.prototype.forEach.call(results.children, function (li, i) { li.setAttribute("aria-selected", i === hitIndex ? "true" : "false"); });
      if (hits.length) search.setAttribute("aria-activedescendant", "afc-hit-" + hitIndex); else search.removeAttribute("aria-activedescendant");
    }
    function choose(id) {
      search.value = "";
      runSearch();
      select([id]);
      centerOn(id, Math.max(view.k, 1));
      const rec = nodes.get(id);
      if (rec && rec.rule) { if (opts.onRule) opts.onRule(id); } else if (opts.onOpen) opts.onOpen(id);
      search.blur();
    }
    search.addEventListener("input", runSearch);
    search.addEventListener("keydown", function (e) {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        if (hits.length) { hitIndex = (hitIndex + (e.key === "ArrowDown" ? 1 : hits.length - 1)) % hits.length; markHit(); }
      } else if (e.key === "Enter") {
        e.preventDefault();
        if (hits[hitIndex]) choose(hits[hitIndex].id);
      } else if (e.key === "Escape") {
        e.stopPropagation();
        search.value = "";
        runSearch();
        container.focus({preventScroll: true});
      }
    });
    search.addEventListener("blur", function () { setTimeout(function () { results.hidden = true; }, 150); });
    search.addEventListener("focus", function () { if (search.value) runSearch(); });

    // ---------------------------------------------------------------- toolbar
    function syncTools() {
      lockBtn.textContent = prefs.locked ? "🔒" : "🔓";
      lockBtn.setAttribute("aria-pressed", String(prefs.locked));
      labelBtn.setAttribute("aria-pressed", String(prefs.labels));
      mapBtn.setAttribute("aria-pressed", String(prefs.minimap));
      snapBtn.setAttribute("aria-pressed", String(prefs.snap));
      container.classList.toggle("no-labels", !prefs.labels);
      container.classList.toggle("afc-locked", prefs.locked);
      minimap.hidden = !prefs.minimap;
      save(KEY + "-ui", prefs);
      drawMinimap();
    }
    function toggle(name) { prefs[name] = !prefs[name]; syncTools(); }

    function fullscreen() {
      const target = opts.fullscreenTarget || container;
      if (document.fullscreenElement) document.exitFullscreen();
      else if (target.requestFullscreen) target.requestFullscreen();
    }
    document.addEventListener("fullscreenchange", function () { setTimeout(function () { fit(0); }, 60); });

    function onTool(name) {
      if (name === "zoom-in") zoomBy(1.25);
      else if (name === "zoom-out") zoomBy(0.8);
      else if (name === "zoom-reset") { const v = visible(); zoomAt(v.w / 2, v.h / 2, 1, 200); }
      else if (name === "fit") fit();
      else if (name === "lock") toggle("locked");
      else if (name === "labels") toggle("labels");
      else if (name === "minimap") toggle("minimap");
      else if (name === "snap") toggle("snap");
      else if (name === "reset") resetLayout();
      else if (name === "fullscreen") fullscreen();
      else if (name === "help") { helpOpen = !helpOpen; help.hidden = !helpOpen; }
    }
    container.addEventListener("click", function (e) {
      const b = e.target.closest("[data-tool]");
      if (b) onTool(b.dataset.tool);
    });

    function saveLayout() {
      const out = {};
      nodes.forEach(function (r, id) {
        if (r.rule || !(id in preset)) return;
        const p = cy.getElementById(id).position(), o = preset[id];
        if (Math.abs(p.x - o.x) > 0.5 || Math.abs(p.y - o.y) > 0.5) out[id] = {x: Math.round(p.x * 10) / 10, y: Math.round(p.y * 10) / 10};
      });
      save(KEY + "-layout", Object.keys(out).length ? out : null);
    }

    function resetLayout() {
      cy.batch(function () {
        Object.keys(preset).forEach(function (id) { const n = cy.getElementById(id); if (n.length) n.position(preset[id]); });
      });
      save(KEY + "-layout", null);
      fit();
      announce("Layout reset to the one in alphadesk/workflow_graph.py.");
      setTimeout(function () { announce(""); }, 2500);
    }

    // ---------------------------------------------------------------- keyboard
    function typing(t) { return t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT" || t.isContentEditable); }

    document.addEventListener("keydown", function (e) {
      if (typing(e.target)) return;
      if ((e.key === "/" && !e.ctrlKey && !e.metaKey) || ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k")) {
        e.preventDefault();
        search.focus();
        search.select();
      }
    });

    container.addEventListener("keydown", function (e) {
      if (typing(e.target) || e.ctrlKey || e.metaKey || e.altKey) return;
      const card = e.target.closest ? e.target.closest(".afc-node") : null;
      const k = e.key;
      if (menu && (k === "ArrowDown" || k === "ArrowUp")) {
        e.preventDefault();
        const items = Array.prototype.slice.call(menu.querySelectorAll("button"));
        const i = items.indexOf(document.activeElement);
        items[(i + (k === "ArrowDown" ? 1 : items.length - 1)) % items.length].focus();
        return;
      }
      if (k === "Escape") {
        e.preventDefault();
        if (menu || pop) { closeMenus(); container.focus({preventScroll: true}); return; }
        if (helpOpen) { onTool("help"); return; }
        if (trace) { clearTrace(); return; }
        if (selected.size) { clearSelection(); }
        if (opts.onEscape) opts.onEscape();
        return;
      }
      if (card && (k === "Enter" || k === " ")) {
        e.preventDefault();
        select([card.dataset.id]);
        const rec = nodes.get(card.dataset.id);
        if (rec.rule) { if (opts.onRule) opts.onRule(card.dataset.id); } else if (opts.onOpen) opts.onOpen(card.dataset.id);
        return;
      }
      if (card && (k === "ContextMenu" || (k === "F10" && e.shiftKey))) {
        e.preventDefault();
        const r = card.getBoundingClientRect();
        select([card.dataset.id]);
        openMenu({clientX: r.left + r.width / 2, clientY: r.bottom}, card.dataset.id);
        return;
      }
      if (k.indexOf("Arrow") === 0) {
        e.preventDefault();
        const step = e.shiftKey ? 50 : 10;
        const dx = k === "ArrowLeft" ? -step : k === "ArrowRight" ? step : 0;
        const dy = k === "ArrowUp" ? -step : k === "ArrowDown" ? step : 0;
        const movable = Array.from(selected).filter(function (id) { return nodes.has(id) && !nodes.get(id).rule; });
        if (movable.length && !prefs.locked) {
          cy.batch(function () {
            movable.forEach(function (id) {
              const n = cy.getElementById(id), p = n.position();
              n.position({x: p.x + dx / SX, y: p.y + dy / SY});
            });
          });
          saveLayout();
        } else {
          animateTo({x: view.x - dx * 4, y: view.y - dy * 4, k: view.k}, 120);
        }
        return;
      }
      const map = {"f": "fit", "0": "zoom-reset", "+": "zoom-in", "=": "zoom-in", "-": "zoom-out", "_": "zoom-out",
                   "l": "labels", "m": "minimap", "g": "snap", "k": "lock", "?": "help"};
      if (k === "F" && e.shiftKey) { e.preventDefault(); fullscreen(); return; }
      const name = map[k.length === 1 ? k.toLowerCase() : k] || map[k];
      if (name) { e.preventDefault(); onTool(name); }
    });

    // keyboard focus on a card brings it into view
    nodeLayer.addEventListener("focusin", function (e) {
      const card = e.target.closest(".afc-node");
      if (card) reveal(card.dataset.id);
    });

    document.addEventListener("pointerdown", function (e) {
      if ((menu || pop) && !container.contains(e.target)) closeMenus();
    });

    // focusing a card or a menu must never scroll the canvas box itself (it is overflow: hidden, but focus can)
    [container, opts.fullscreenTarget].forEach(function (box) {
      if (box) box.addEventListener("scroll", function () { box.scrollTop = 0; box.scrollLeft = 0; });
    });

    // ---------------------------------------------------------------- theme, resize, start
    window.addEventListener("alphadesk:theme", function () { readColors(); drawMinimap(); });
    if (window.ResizeObserver) new ResizeObserver(function () { drawMinimap(); }).observe(container);

    readColors();
    sizeMinimap();
    syncTools();
    render();
    fit(0);
    refreshAll();

    return {
      fit: fit,
      zoomTo: function (id) { centerOn(id, Math.max(view.k, 1.2)); },
      reveal: reveal,
      select: function (id) { select(id ? [id] : []); },
      clearSelection: clearSelection,
      trace: setTrace,
      clearTrace: clearTrace,
      resetLayout: resetLayout,
      setRightInset: function (px) {
        rightInset = px || 0;
        container.style.setProperty("--afc-right", rightInset + "px");
        container.classList.toggle("afc-inset", rightInset > 0);
        drawMinimap();
      },
      view: function () { return Object.assign({}, view); },
      nodeElement: function (id) { const r = nodes.get(id); return r ? r.el : null; },
    };
  }

  window.AlphadeskFlow = {mount: mount};
})();
