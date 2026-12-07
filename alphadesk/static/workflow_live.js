/* The live Workflow view (WP 7D). Used by the Workflow page and the dashboard's compact graph.
 *
 *   AlphadeskLive.attach(cy, opts)        make an existing Cytoscape graph live; returns a controller
 *   AlphadeskLive.mountCompact(el, opts)  build the small dashboard graph and make it live
 *
 * It polls /workflow/state.json every 1.5 s (alphadesk/workflow_live.py) and:
 *   - plays new events one by one: the node pulses and the edge it came along animates, so a run lights up
 *     step by step even when all its events arrive in one poll;
 *   - marks node states with a border AND a word ("⚙ working", "⚠ caught", "✓ recent"): never colour alone;
 *   - draws caught attacks as red edges labelled "⚠ attack caught";
 *   - adds a node under the Rulebook for each rule the Risk agent writes, with a "new rule" link from the
 *     Risk agent (green and moving while it is new).
 * Replay ("follow one deal"): fetches /workflow/replay.json and lights the deal's steps in order.
 */
(function () {
  "use strict";

  const POLL_MS = 1500;
  const WORDS = {working: "⚙ working", alert: "⚠ caught", active: "✓ recent"};
  const META = {workflow: "🔗 LangGraph run", demo: "⟲ Demo reset", vectors: "Vector DB"};

  const LIVE_STYLE = [
    {selector: "node.live-active", style: {"border-width": 3, "border-style": "solid", "border-color": "#64748b"}},
    {selector: "node.live-working", style: {"border-width": 6, "border-style": "solid", "border-color": "#0f172a"}},
    {selector: "node.live-alert", style: {"border-width": 6, "border-style": "double", "border-color": "#dc2626"}},
    {selector: "node.pulse", style: {"overlay-color": "#facc15", "overlay-opacity": 0.45, "overlay-padding": 10}},
    {selector: "edge.flow-on", style: {"line-color": "#0f172a", "target-arrow-color": "#0f172a", "width": 5,
      "line-style": "dashed", "line-dash-pattern": [10, 6], "z-index": 20}},
    {selector: "edge.attack", style: {"line-color": "#dc2626", "target-arrow-color": "#dc2626", "width": 5,
      "line-style": "dashed", "line-dash-pattern": [10, 6], "label": "data(attack_label)", "color": "#b91c1c",
      "font-weight": 700, "z-index": 30}},
    {selector: "edge.attack-flash", style: {"width": 8}},
    {selector: "node.rule-node", style: {"shape": "round-rectangle", "background-color": "#fef3c7",
      "border-width": 2, "border-style": "solid", "border-color": "#d97706", "color": "#78350f", "width": 130,
      "height": 42, "font-size": 10, "font-weight": 600, "text-max-width": 124, "label": "data(label)"}},
    {selector: "node.rule-pending", style: {"border-style": "dashed"}},
    {selector: "edge.rule-edge", style: {"line-color": "#d97706", "target-arrow-color": "#d97706",
      "line-style": "dotted", "width": 2, "label": "data(label)", "font-size": 9}},
    {selector: "edge.rule-new", style: {"line-color": "#16a34a", "target-arrow-color": "#16a34a", "width": 4,
      "line-style": "dashed", "line-dash-pattern": [8, 5], "color": "#166534", "font-weight": 700}},
    {selector: "node.replay-dim", style: {"opacity": 0.18}},
    {selector: "edge.replay-dim", style: {"opacity": 0.15}},
    {selector: "node.replay-seen", style: {"opacity": 1, "border-width": 4, "border-style": "solid", "border-color": "#2563eb"}},
    {selector: "node.replay-current", style: {"overlay-color": "#2563eb", "overlay-opacity": 0.25, "overlay-padding": 10}},
    {selector: "edge.replay-edge", style: {"opacity": 1, "line-color": "#2563eb", "target-arrow-color": "#2563eb",
      "width": 5, "line-style": "dashed", "line-dash-pattern": [10, 6], "z-index": 20}},
    {selector: "edge.replay-edge.attack", style: {"line-color": "#dc2626", "target-arrow-color": "#dc2626", "z-index": 30}},
  ];

  function hhmmss(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    return isNaN(d) ? "" : d.toLocaleTimeString([], {hour: "2-digit", minute: "2-digit", second: "2-digit"});
  }

  function attach(cy, opts) {
    opts = opts || {};
    const stepMs = opts.stepMs || 450;
    let lastId = 0, queue = [], playing = false, mode = "live", timer = null, offset = 0;
    let replay = null, replayTimer = null;

    // ---- styles: appended after the page's own, so they win ----
    let style = cy.style();
    style = style.selector("node[status]").style("label", function (n) {
      const parts = [opts.compact ? n.data("label") : n.data("display")];
      const word = WORDS[n.data("live")];
      if (word) parts.push(word);
      if (!opts.compact && n.data("event_count")) parts.push(n.data("event_count") + " ev");
      return parts.join("\n");
    });
    LIVE_STYLE.forEach(function (rule) { style = style.selector(rule.selector).style(rule.style); });
    style.update();

    // ---- moving dashes on active, attack and new-rule edges ----
    // (a headless model, as on the Workflow page, is drawn by flow_canvas.js, which animates them in CSS)
    if (!cy.headless()) setInterval(function () {
      if (document.hidden) return;
      const moving = cy.edges(".flow-on, .attack, .rule-new, .replay-edge");
      if (!moving.length) return;
      offset = (offset - 2) % 1000;
      moving.style("line-dash-offset", offset);
    }, 60);

    function setStatus(text) { if (opts.status) opts.status.textContent = text; }

    function tick(ev) {
      if (!opts.ticker) return;
      const node = ev.node ? cy.getElementById(ev.node) : null;
      const li = document.createElement("li");
      li.className = "py-1 truncate" + (ev.attack ? " text-red-800 font-medium" : "");
      li.textContent = hhmmss(ev.ts) + " · " + (ev.attack ? "⚠ " : "") +
        (node && node.length ? node.data("label") : (META[ev.agent] || ev.agent)) + " · " + ev.message;
      li.title = ev.message;
      opts.ticker.prepend(li);
      while (opts.ticker.children.length > (opts.tickerSize || 8)) opts.ticker.lastElementChild.remove();
    }

    function flash(ev) {
      if (ev.node) {
        const n = cy.getElementById(ev.node);
        n.addClass("pulse");
        setTimeout(function () { n.removeClass("pulse"); }, 700);
      }
      if (ev.edge) {
        const e = cy.getElementById(ev.edge);
        e.addClass("flow-on");
        setTimeout(function () { e.removeClass("flow-on"); }, 1600);
      }
      (ev.attack_edges || []).forEach(function (id) {
        const e = cy.getElementById(id);
        e.data("attack_label", "⚠ attack caught").addClass("attack attack-flash");
        setTimeout(function () { e.removeClass("attack-flash"); }, 1600);
      });
      tick(ev);
    }

    function playNext() {
      if (!queue.length || mode !== "live") { playing = false; return; }
      playing = true;
      flash(queue.shift());
      setTimeout(playNext, queue.length > 20 ? 100 : stepMs);  // catch up when a scan logs hundreds
    }

    function applyNodes(nodes) {
      Object.keys(nodes).forEach(function (id) {
        const n = cy.getElementById(id);
        if (!n.length) return;
        const st = nodes[id];
        n.removeClass("live-working live-alert live-active");
        if (st.state !== "idle") n.addClass("live-" + st.state);
        n.data({live: st.state, event_count: st.count});
      });
    }

    function applyAttacks(attacks) {
      cy.edges(".attack").forEach(function (e) {
        if (!attacks[e.id()]) e.removeClass("attack attack-flash");
      });
      Object.keys(attacks).forEach(function (id) {
        cy.getElementById(id).data("attack_label", attacks[id].label).addClass("attack");
      });
    }

    function applyRules(rules) {
      const rulebook = cy.getElementById("rulebook");
      if (!rulebook.length) return;
      const keep = {};
      rules.forEach(function (r, k) {
        keep[r.node] = true;
        let n = cy.getElementById(r.node);
        const base = rulebook.position();
        const pos = {x: base.x + 160 + 140 * (k % 2), y: base.y - 25 + 50 * Math.floor(k / 2)};  // right of the Rulebook, 2 x 2
        if (!n.length) {
          const data = {id: r.node, label: r.label, rule_id: r.id};
          if (rulebook.data("parent")) data.parent = rulebook.data("parent");
          n = cy.add({group: "nodes", data: data, position: pos, classes: "rule-node"});
          cy.add({group: "edges", data: {id: "risk_agent->" + r.node, source: "risk_agent", target: r.node, label: "new rule"},
                  classes: "rule-edge"});
          cy.add({group: "edges", data: {id: r.node + "->rule_engine", source: r.node, target: "rule_engine", label: "enforced"},
                  classes: "rule-edge"});
        }
        n.position(pos);
        n.toggleClass("rule-pending", r.status === "pending_approval");
        cy.getElementById("risk_agent->" + r.node).toggleClass("rule-new", !!r.new);
      });
      cy.nodes(".rule-node").forEach(function (n) { if (!keep[n.id()]) n.remove(); });
    }

    function applyState(st) {
      if (lastId === 0) {
        lastId = st.last_event_id;  // start from now: old events are history, not live
      } else {
        lastId = Math.max(lastId, st.last_event_id);
        if (mode === "live") queue = queue.concat(st.events);
      }
      if (mode !== "live") return;
      applyNodes(st.nodes);
      applyAttacks(st.attacks);
      applyRules(st.rules);
      if (!playing) playNext();
      const working = Object.keys(st.nodes).filter(function (id) { return st.nodes[id].state === "working"; });
      setStatus("● Live · " + (working.length ? "working: " + working.map(function (id) {
        return cy.getElementById(id).data("label");
      }).join(", ") : "waiting for the next step") + (Object.keys(st.attacks).length ? " · ⚠ attack caught" : ""));
    }

    function poll() {
      if (document.hidden) { timer = setTimeout(poll, POLL_MS); return; }
      fetch(opts.stateUrl + "?since=" + lastId)
        .then(function (r) { return r.json(); })
        .then(applyState)
        .catch(function () { setStatus("⚠ Live view offline, retrying…"); })
        .finally(function () { timer = setTimeout(poll, POLL_MS); });
    }
    poll();

    // ---- replay: follow one deal or one suggestion ----
    function caption(text) { if (opts.caption) opts.caption.textContent = text; }

    function clearReplay() {
      clearInterval(replayTimer);
      replayTimer = null;
      cy.elements().removeClass("replay-dim replay-seen replay-current replay-edge");
      cy.edges(".flow-on").removeClass("flow-on");
    }

    function replayStep() {
      if (!replay) return false;
      if (replay.i >= replay.steps.length) {
        pause();
        caption("✓ End of replay: " + replay.steps.length + " steps. " + replay.title);
        return false;
      }
      const s = replay.steps[replay.i++];
      cy.nodes(".replay-current").removeClass("replay-current");
      const n = cy.getElementById(s.node);
      n.removeClass("replay-dim").addClass("replay-seen replay-current");
      if (s.edge) cy.getElementById(s.edge).removeClass("replay-dim").addClass("replay-edge");
      (s.attack_edges || []).forEach(function (id) {
        cy.getElementById(id).removeClass("replay-dim").data("attack_label", "⚠ attack caught").addClass("attack");
      });
      caption("Step " + s.n + " of " + replay.steps.length + (s.ts ? " · " + hhmmss(s.ts) : "") + " · " +
              (s.attack ? "⚠ " : "") + s.label + ": " + s.message);
      return true;
    }

    function play() {
      if (!replay) return;
      if (replay.i >= replay.steps.length) start(replay.kind, replay.id);
      clearInterval(replayTimer);
      replayTimer = setInterval(replayStep, opts.replayMs || 1100);
      setStatus("▶ Replaying " + replay.title);
    }

    function pause() {
      clearInterval(replayTimer);
      replayTimer = null;
      if (replay) setStatus("⏸ Replay paused · " + replay.title);
    }

    function start(kind, id) {
      return fetch(opts.replayUrl + "?" + kind + "=" + encodeURIComponent(id))
        .then(function (r) { return r.ok ? r.json() : Promise.reject(r.status); })
        .then(function (data) {
          mode = "replay";
          queue = [];
          clearReplay();
          cy.nodes("[status]").removeClass("live-working live-alert live-active pulse").data("live", null);
          cy.edges(".attack").removeClass("attack attack-flash");
          cy.nodes("[status], .rule-node").addClass("replay-dim");
          cy.edges().addClass("replay-dim");
          replay = {kind: kind, id: id, title: data.title, steps: data.steps, i: 0};
          caption(data.steps.length ? data.title + ": " + data.steps.length + " steps. Press ▶ Play or ⏭ Step." :
                  data.title + ": nothing logged for it yet.");
          if (opts.onMode) opts.onMode("replay");
          return data;
        })
        .catch(function () { caption("⚠ Couldn't load that replay."); });
    }

    function live() {
      clearReplay();
      replay = null;
      mode = "live";
      caption("");
      setStatus("● Live");
      if (opts.onMode) opts.onMode("live");
    }

    return {start: start, play: play, pause: pause, step: function () { pause(); replayStep(); }, live: live,
            mode: function () { return mode; }};
  }

  // ---- the dashboard's compact graph ----
  const COMPACT_STYLE = [
    {selector: "node", style: {"background-color": "data(color)", "shape": "data(shape)", "label": "data(label)",
      "color": "#fff", "font-size": 22, "font-weight": 700, "text-wrap": "wrap", "text-max-width": 150,
      "text-valign": "center", "text-halign": "center", "width": 160, "height": 64}},
    {selector: "node.not_built", style: {"background-opacity": 0.3, "color": "#334155"}},
    {selector: "node.lane", style: {"label": "data(label)", "shape": "round-rectangle", "background-color": "#f8fafc",
      "border-width": 1, "border-color": "#cbd5e1", "color": "#64748b", "font-size": 22, "text-valign": "top",
      "text-halign": "center", "padding": 20, "text-max-width": 900}},
    {selector: "node.lane_seller", style: {"background-color": "#f5f3ff", "border-style": "dashed", "border-color": "#7c3aed"}},
    {selector: "edge", style: {"curve-style": "bezier", "target-arrow-shape": "triangle", "width": 3,
      "line-color": "#cbd5e1", "target-arrow-color": "#cbd5e1", "arrow-scale": 1.2}},
  ];

  // dark mode for the compact graph: lanes, wires and the "working" border follow the page theme
  const COMPACT_DARK = [
    {selector: "node.not_built", style: {"color": "#cbd5e1"}},
    {selector: "node.lane", style: {"background-color": "#111a2b", "border-color": "#26334a", "color": "#8d9bb0"}},
    {selector: "node.lane_seller", style: {"background-color": "#1b1533", "border-color": "#8b5cf6"}},
    {selector: "edge", style: {"line-color": "#334155", "target-arrow-color": "#334155"}},
  ];
  const COMPACT_DARK_LIVE = [
    {selector: "node.live-active", style: {"border-color": "#94a3b8"}},
    {selector: "node.live-working", style: {"border-color": "#f8fafc"}},
    {selector: "edge.flow-on", style: {"line-color": "#f8fafc", "target-arrow-color": "#f8fafc"}},
  ];

  function themeCompact(cy) {
    // Cytoscape lets later rules win whatever the selector, so re-state everything in order:
    // base colours, then the live states on top (the label rule from attach() is left alone)
    const dark = window.AlphadeskTheme && window.AlphadeskTheme.isDark();
    let style = cy.style();
    COMPACT_STYLE.slice(1).concat(dark ? COMPACT_DARK : [], LIVE_STYLE, dark ? COMPACT_DARK_LIVE : [])
      .forEach(function (rule) { style = style.selector(rule.selector).style(rule.style); });
    style.update();
  }

  function mountCompact(el, opts) {
    if (typeof cytoscape === "undefined") {
      el.innerHTML = '<p class="p-4 text-sm text-slate-500">The graph library couldn\'t load. ' +
                     '<a class="underline" href="' + opts.pageUrl + '">Open the Workflow page</a>.</p>';
      return;
    }
    fetch(opts.graphUrl).then(function (r) { return r.json(); }).then(function (graph) {
      const cy = cytoscape({container: el, elements: graph.elements, style: COMPACT_STYLE,
        layout: {name: "preset", fit: true, padding: 8}, userZoomingEnabled: false, userPanningEnabled: false,
        boxSelectionEnabled: false, autoungrabify: true, autounselectify: true});
      cy.on("tap", function () { window.location = opts.pageUrl; });
      cy.on("mouseover", function () { el.style.cursor = "pointer"; });
      window.addEventListener("resize", function () { cy.fit(undefined, 8); });
      attach(cy, Object.assign({compact: true}, opts));
      themeCompact(cy);
      window.addEventListener("alphadesk:theme", function () { themeCompact(cy); });
      window.alphadeskCompact = cy;
    });
  }

  window.AlphadeskLive = {attach: attach, mountCompact: mountCompact};
})();
