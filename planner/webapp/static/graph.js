(function () {
  "use strict";
  var NS = "http://www.w3.org/2000/svg";
  var THEME = 22, YOU = 12, LEAF = 4, FAR = 34;

  function svg(tag, cls, attrs) {
    var n = document.createElementNS(NS, tag);
    if (cls) n.setAttribute("class", cls);
    Object.keys(attrs || {}).forEach(function (k) { n.setAttribute(k, attrs[k]); });
    return n;
  }

  function text(cls, x, y, words) {
    var t = svg("text", cls, { x: x, y: y, "text-anchor": "middle", "dominant-baseline": "central" });
    t.textContent = String(words);
    return t;
  }

  function put(g, x, y, scale, shown) {  // where a node stands: a CSS transform, so a change of focus moves it
    g.style.transform = "translate(" + x.toFixed(1) + "px, " + y.toFixed(1) + "px) scale(" + scale + ")";
    g.style.opacity = shown ? "1" : "0";
  }

  // box: the section the map fills (its width is the map's, one unit a pixel); graph: GET /api/memory/graph;
  // focus: a theme's id or null; onTheme(id): a theme was tapped. Returns {focus(id)}: the same nodes, moved.
  function draw(box, graph, focus, onTheme) {
    var w = Math.max(240, Math.round(box.clientWidth)), h = window.innerWidth <= 320 ? 220 : 240;
    var cx = w / 2, cy = h / 2, rx = w / 2 - 64, ry = h / 2 - 44, themes = graph.themes || [];
    var map = svg("svg", "graph", { viewBox: "0 0 " + w + " " + h, width: w, height: h, role: "group",
      "aria-label": "Карта памяти" });
    var edges = svg("g", "edges"), at = {}, leaves = [], nodes = {};
    var you = svg("g", "node you", { "aria-hidden": "true" });
    you.appendChild(svg("circle", null, { r: YOU }));

    themes.forEach(function (t, i) {
      var a = -Math.PI / 2 + 2 * Math.PI * i / themes.length;
      var x = cx + rx * Math.cos(a), y = cy + ry * Math.sin(a);
      var g = svg("g", "node theme", { role: "button", tabindex: "0" });
      var side = Math.sin(a) > 0.3 ? -1 : 1;
      g.appendChild(svg("circle", null, { r: THEME }));
      g.appendChild(text("count", 0, 0, t.count));
      g.appendChild(text("label", 0, side * (THEME + 12), t.title));
      g.addEventListener("click", function () { onTheme(t.id); });
      g.addEventListener("keydown", function (e) {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onTheme(t.id); }
      });
      nodes[t.id] = { g: g, x: x, y: y, a: a };
      t.points.forEach(function (p, j) {  // in the whole map: a fan outward from the theme, not a target
        var k = t.points.length, b = a + (k > 1 ? (j / (k - 1) - 0.5) * 1.6 : 0);
        var dot = svg("g", "node leaf " + p.kind, { "aria-hidden": "true" });
        dot.appendChild(svg("circle", null, { r: LEAF }));
        at[p.id] = { g: dot, theme: t.id, j: j, k: k, x: x + FAR * Math.cos(b), y: y + FAR * Math.sin(b) };
        leaves.push(at[p.id]);
      });
    });
    (graph.edges || []).forEach(function (e) {  // a fact names a subject: an arc through the middle
      var f = at[e[0]], s = at[e[1]];
      if (f && s) edges.appendChild(svg("path", null, { d: "M" + f.x + " " + f.y + " Q" + cx + " " + cy + " " + s.x + " " + s.y }));
    });
    map.appendChild(edges);
    map.appendChild(you);
    leaves.forEach(function (l) { map.appendChild(l.g); });
    themes.forEach(function (t) { map.appendChild(nodes[t.id].g); });

    function place(id) {
      edges.style.opacity = id ? "0" : "1";
      put(you, cx, cy, 1, !id);
      themes.forEach(function (t) {
        var n = nodes[t.id], on = t.id === id, away = !!id && !on;
        n.g.classList.toggle("focus", on);
        n.g.classList.toggle("away", away);
        n.g.setAttribute("aria-label", t.title + ", " + t.count + (on ? ", назад ко всей карте" : ""));
        n.g.setAttribute("aria-pressed", on ? "true" : "false");
        n.g.setAttribute("tabindex", away ? "-1" : "0");
        if (!id) put(n.g, n.x, n.y, 1, true);
        else if (on) put(n.g, cx, cy, 1, true);
        else put(n.g, cx + (w / 2 - 12) * Math.cos(n.a), cy + (h / 2 - 12) * Math.sin(n.a), 0.3, true);
      });
      leaves.forEach(function (l) {
        if (!id) return put(l.g, l.x, l.y, 1, true);
        if (l.theme !== id) return put(l.g, nodes[l.theme].x, nodes[l.theme].y, 0.3, false);
        var b = -Math.PI / 2 + 2 * Math.PI * (l.j + 0.5) / l.k, r = Math.min(cx, cy) - 24;
        put(l.g, cx + r * Math.cos(b), cy + r * Math.sin(b), 1.5, true);
      });
    }

    box.appendChild(map);
    place(focus);
    return { focus: place };
  }

  window.MemoryMap = { draw: draw };
})();
