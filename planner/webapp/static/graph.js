// The map of «Память». A calm radial map the
// code lays out the same way at every opening: «ты» in the middle, up to six themes around it, their points as dots,
// a thin arc where a fact names a subject. A theme tapped is the focus: it stands in the middle, its points fan out
// around it, the other themes go to the edge as dots; the focused theme tapped again is the whole map (app.js adds
// «Вся карта» and Telegram's «Назад»). SVG, no library; server text only through textContent; the move is CSS
// (200 ms, none for reduced motion).
(function () {
  "use strict";
  var NS = "http://www.w3.org/2000/svg";
  var THEME = 22, YOU = 12, LEAF = 4, FAR = 32;  // radii: a theme is a zone of 44; a point lies 32 from it
  var NAME = THEME + 10, LINE = 14;  // a theme's name: its first line this far from the middle, the second a line on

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

  // A theme's name over (up) or under its circle. Two words are two lines: «Просил запомнить» in one is 120 px, and
  // six such names do not fit a phone's card side by side. The space stays in the text: it is read as one name
  function name(title, up) {
    var cut = title.indexOf(" "), lines = cut > 0 ? [title.slice(0, cut) + " ", title.slice(cut + 1)] : [title];
    var t = svg("text", "label", { "text-anchor": "middle" });
    lines.forEach(function (words, n) {
      var far = up ? lines.length - 1 - n : n, line = svg("tspan", null, { x: 0, "dominant-baseline": "central",
        y: (up ? -1 : 1) * (NAME + LINE * far) });
      line.textContent = words;
      t.appendChild(line);
    });
    return t;
  }

  function put(g, x, y, scale, shown) {  // where a node stands: a CSS transform, so a change of focus moves it
    g.style.transform = "translate(" + x.toFixed(1) + "px, " + y.toFixed(1) + "px) scale(" + scale + ")";
    g.style.opacity = shown ? "1" : "0";
  }

  // box: the section the map fills (its width is the map's, one unit a pixel); graph: GET /api/memory/graph;
  // focus: a theme's id or null; onTheme(id): a theme was tapped. Returns {focus(id)}: the same nodes, moved.
  function draw(box, graph, focus, onTheme) {
    var w = Math.max(240, Math.round(box.clientWidth)), h = window.innerWidth <= 320 ? 220 : 240;  // the map's height
    var cx = w / 2, cy = h / 2, rx = w / 2 - 56, ry = h / 2 - 42, themes = graph.themes || [];
    var map = svg("svg", "graph", { viewBox: "0 0 " + w + " " + h, width: w, height: h, role: "group",
      "aria-label": "Карта памяти" });
    var edges = svg("g", "edges"), at = {}, leaves = [], nodes = {};
    var you = svg("g", "node you", { "aria-hidden": "true" });
    you.appendChild(svg("circle", null, { r: YOU }));

    themes.forEach(function (t, i) {
      var a = -Math.PI / 2 + 2 * Math.PI * i / themes.length;
      var x = cx + rx * Math.cos(a), y = cy + ry * Math.sin(a);
      var g = svg("g", "node theme", { role: "button", tabindex: "0" });
      // The name stands where no other theme's does (the browser tests lay out every set of the six): toward the middle
      // for the top theme and the low ones, away from it for a theme at a side, whose neighbours above and
      // below leave the middle no room. Its points fan away from the name: up or down from the top and the bottom
      // theme, sideways from the rest
      var s = Math.sin(a), side = Math.abs(Math.cos(a)) > 0.01, up = i > 0 && (s < 0 || s > 0.6);
      var out = side ? (Math.cos(a) > 0 ? 0 : Math.PI) : a, spread = side ? 1 : 1.6;
      g.appendChild(svg("circle", null, { r: THEME }));
      g.appendChild(text("count", 0, 0, t.count));
      g.appendChild(name(t.title, up));
      g.addEventListener("click", function () { onTheme(t.id); });
      g.addEventListener("keydown", function (e) {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onTheme(t.id); }
      });
      nodes[t.id] = { g: g, x: x, y: y, a: a };
      t.points.forEach(function (p, j) {  // in the whole map: a fan outward from the theme, not a target
        var k = t.points.length, b = out + (k > 1 ? (j / (k - 1) - 0.5) * spread : 0);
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
        n.g.classList.toggle("away", away);  // a dot at the edge: no target, no tab stop
        n.g.setAttribute("aria-label", t.title + ", " + t.count + (on ? ", назад ко всей карте" : ""));
        n.g.setAttribute("aria-pressed", on ? "true" : "false");
        n.g.setAttribute("tabindex", away ? "-1" : "0");
        if (!id) put(n.g, n.x, n.y, 1, true);
        else if (on) put(n.g, cx, cy, 1, true);
        else put(n.g, cx + (w / 2 - 24) * Math.cos(n.a), cy + (h / 2 - 24) * Math.sin(n.a), 0.3, true);  // 16 from the card
      });
      leaves.forEach(function (l) {
        if (!id) return put(l.g, l.x, l.y, 1, true);
        if (l.theme !== id) return put(l.g, nodes[l.theme].x, nodes[l.theme].y, 0.3, false);
        // a ring around it: past its name's two lines, short of the themes at the edge
        var b = -Math.PI / 2 + 2 * Math.PI * (l.j + 0.5) / l.k, r = Math.min(cx, cy) - 40;
        put(l.g, cx + r * Math.cos(b), cy + r * Math.sin(b), 1.5, true);
      });
    }

    box.appendChild(map);
    place(focus);
    return { focus: place };
  }

  window.MemoryMap = { draw: draw };
})();
