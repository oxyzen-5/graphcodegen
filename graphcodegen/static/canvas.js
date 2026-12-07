"use strict";

// Canvas view: the node tree drawn left to right in SVG, with "uses" links as dashed arrows.
// Pan by dragging, zoom with the wheel, collapse subtrees, click a node to inspect/edit it,
// double-click to open it in the cards view. Loaded before app.js; uses its globals at call time.

const SVGNS = "http://www.w3.org/2000/svg";
const CV = { W: 210, H: 58, GX: 70, GY: 14, MIN_K: 0.2, MAX_K: 2.5 };

function svg(tag, attrs = {}, ...children) {
  const node = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}

const trunc = (s, n) => {
  const t = (s || "").split(/\s+/).join(" ").trim();
  return t.length > n ? t.slice(0, n - 1) + "…" : t;
};

function canvasState() {
  if (!state.canvas || state.canvas.slug !== state.slug) {
    state.canvas = { slug: state.slug, x: 20, y: 20, k: 1, collapsed: defaultCollapsed(), fitted: false };
  }
  return state.canvas;
}

// Small graphs show everything; big ones start two levels deep.
function defaultCollapsed() {
  const collapsed = new Set();
  if (state.graph.nodes.length <= 60) return collapsed;
  for (const n of state.graph.nodes) {
    if (n.children.length && ancestors(n.id).length >= 2) collapsed.add(n.id);
  }
  return collapsed;
}

// Tidy tree: leaves take consecutive rows, parents sit centred on their children.
function layoutTree(collapsed) {
  const pos = {};
  let row = 0;
  const place = (id, depth) => {
    const n = state.byId[id];
    const kids = collapsed.has(id) ? [] : n.children.filter((c) => state.byId[c]);
    let y;
    if (kids.length) {
      const ys = kids.map((c) => place(c, depth + 1));
      y = (ys[0] + ys[ys.length - 1]) / 2;
    } else {
      y = row++ * (CV.H + CV.GY);
    }
    pos[id] = { x: depth * (CV.W + CV.GX), y };
    return y;
  };
  place(state.graph.root, 0);
  return pos;
}

// ---------- live checks ----------

function graphChecks() {
  const out = [];
  for (const n of outlineOrder()) {
    if (n.status === "failed") out.push({ id: n.id, level: "error", msg: `${n.title}: last generation failed` });
    if (!n.spec.trim()) out.push({ id: n.id, level: "warn", msg: `${n.title}: no text yet, so Generate has nothing to go on` });
    if (n.hand_edited.length) out.push({ id: n.id, level: "info", msg: `${n.title}: code edited by hand; update its text from the code` });
  }
  // Cycles among "uses" links make generation order and contracts ambiguous.
  const color = {};
  const seen = new Set();
  const visit = (id, stack) => {
    color[id] = 1;
    stack.push(id);
    for (const l of state.byId[id].links) {
      if (!state.byId[l.to]) continue;
      if (color[l.to] === 1) {
        const cycle = stack.slice(stack.indexOf(l.to));
        const key = [...cycle].sort().join("|");
        if (!seen.has(key)) {
          seen.add(key);
          const names = [...cycle, l.to].map((x) => state.byId[x].title).join(" → ");
          out.push({ id: l.to, level: "warn", msg: `Link cycle: ${names}` });
        }
      } else if (!color[l.to]) {
        visit(l.to, stack);
      }
    }
    stack.pop();
    color[id] = 2;
  };
  for (const n of outlineOrder()) if (!color[n.id]) visit(n.id, []);
  return out;
}

// ---------- rendering ----------

function renderCanvas() {
  const cs = canvasState();
  renderCrumbs();
  const main = document.getElementById("main");
  const checks = graphChecks();
  const rank = { info: 0, warn: 1, error: 2 };
  const flagged = new Map();
  for (const c of checks) if (!flagged.has(c.id) || rank[c.level] > rank[flagged.get(c.id)]) flagged.set(c.id, c.level);
  const pos = layoutTree(cs.collapsed);

  const world = svg("g", { class: "cv-world" });
  const treeEdges = svg("g");
  const linkEdges = svg("g");
  const nodes = svg("g");

  for (const id of Object.keys(pos)) {
    const n = state.byId[id];
    if (n.parent && pos[n.parent]) {
      const p = pos[n.parent];
      const c = pos[id];
      treeEdges.append(svg("path", { class: "cv-tree", d: curve(p.x + CV.W, p.y + CV.H / 2, c.x, c.y + CV.H / 2) }));
    }
  }

  // A link into a collapsed subtree is drawn to its nearest visible ancestor.
  const visible = (id) => {
    let cur = id;
    while (cur && !pos[cur]) cur = state.byId[cur] ? state.byId[cur].parent : null;
    return cur;
  };
  // Collect visible edges; a pair linked both ways becomes one path with arrows at both ends.
  const edges = new Map();
  for (const n of state.graph.nodes) {
    for (const l of n.links) {
      if (!state.byId[l.to]) continue;
      const a = visible(n.id);
      const b = visible(l.to);
      if (!a || !b || a === b) continue;
      const label = `${n.title} ${l.kind} ${state.byId[l.to].title}`;
      const back = edges.get(`${b}>${a}`);
      if (back) {
        back.both = true;
        if (!back.labels.includes(label)) back.labels.push(label);
        continue;
      }
      const e = edges.get(`${a}>${b}`) || { a, b, both: false, labels: [] };
      if (!e.labels.includes(label)) e.labels.push(label);
      edges.set(`${a}>${b}`, e);
    }
  }
  // When the selected card has several links, each gets its own rainbow colour, ordered top to
  // bottom by the card at the other end, so crossing lines are easy to tell apart.
  const RAYS = 8;
  const selEdges = [...edges.values()].filter((e) => e.a === state.nodeId || e.b === state.nodeId);
  const other = (e) => pos[e.a === state.nodeId ? e.b : e.a];
  selEdges.sort((p, q) => other(p).y - other(q).y || other(p).x - other(q).x);
  const ray = new Map(selEdges.length > 1 ? selEdges.map((e, i) => [e, i % RAYS]) : []);
  for (const e of edges.values()) {
    const sel = e.a === state.nodeId || e.b === state.nodeId;
    const r = ray.get(e);
    const marker = `url(#cv-arrow${r !== undefined ? `-r${r}` : sel ? "-sel" : ""})`;
    // Selected one-way links march from source to target; two-way links keep their two arrowheads.
    const cls = `cv-link${sel ? " sel" : ""}${r !== undefined ? ` r${r}` : ""}${sel && !e.both ? " flow" : ""}`;
    linkEdges.append(svg("path", { class: cls, d: linkPath(pos[e.a], pos[e.b]),
      "marker-end": marker, "marker-start": e.both ? marker : null },
      svg("title", {}, e.labels.join("\n"))));
  }

  for (const [id, p] of Object.entries(pos)) nodes.append(nodeShape(state.byId[id], p, cs, flagged.get(id)));
  world.append(treeEdges, linkEdges, nodes);

  const defs = svg("defs", {},
    svg("marker", { id: "cv-arrow", viewBox: "0 0 10 10", refX: "9", refY: "5", markerWidth: "7", markerHeight: "7", orient: "auto-start-reverse" },
      svg("path", { d: "M0,0 L10,5 L0,10 z", class: "cv-arrowhead" })),
    svg("marker", { id: "cv-arrow-sel", viewBox: "0 0 10 10", refX: "9", refY: "5", markerWidth: "7", markerHeight: "7", orient: "auto-start-reverse" },
      svg("path", { d: "M0,0 L10,5 L0,10 z", class: "cv-arrowhead sel" })),
    Array.from({ length: RAYS }, (_, i) =>
      svg("marker", { id: `cv-arrow-r${i}`, viewBox: "0 0 10 10", refX: "9", refY: "5", markerWidth: "7", markerHeight: "7", orient: "auto-start-reverse" },
        svg("path", { d: "M0,0 L10,5 L0,10 z", class: `cv-arrowhead r${i}` }))));
  const board = svg("svg", { class: "cv", role: "img", "aria-label": `Graph of ${state.graph.project.name}` }, defs, world);
  const apply = () => world.setAttribute("transform", `translate(${cs.x},${cs.y}) scale(${cs.k})`);
  apply();
  enablePanZoom(board, cs, apply);

  const fit = () => fitView(board, pos, cs, apply);
  const toolbar = el("div", { class: "row cv-toolbar" },
    el("button", { onclick: fit }, "Fit"),
    el("button", { onclick: () => { cs.collapsed.clear(); renderCanvas(); } }, "Expand all"),
    el("button", { onclick: () => { collapseBelow(cs, 1); renderCanvas(); } }, "Top level only"),
    el("span", { class: "spacer" }),
    el("button", { onclick: copyMermaid, title: "Copy the graph as a Mermaid flowchart" }, "Copy Mermaid"),
    el("a", { class: "button", href: `/api/projects/${encodeURIComponent(state.slug)}/export/mermaid`, download: `${state.slug}.mmd` }, "Download .mmd"),
    el("button", { onclick: openExport, title: "Save the code and the graph to a folder or a .zip" }, "Export…"));

  const legend = el("div", { class: "row cv-legend meta" },
    ...["draft", "generated", "stale", "failed"].map((s) => el("span", { class: `pill ${s}` }, s)),
    el("span", {}, "— subnode"), el("span", { class: "cv-dash" }, "- - ›"), el("span", {}, "uses"));

  const checksPanel = el("section", { class: "panel cv-checks" },
    el("h3", {}, checks.length ? `Checks (${checks.length})` : "Checks"),
    checks.length
      ? el("ul", {}, ...checks.map((c) => el("li", { class: c.level },
          el("a", { href: "#", onclick: (e) => { e.preventDefault(); revealNode(c.id); } }, c.msg))))
      : el("p", { class: "muted" }, "No problems found."));

  const node = state.byId[state.nodeId];
  const inspector = el("div", { class: "cv-inspector" }, focusPanel(node),
    el("div", { class: "row" }, el("button", { onclick: () => go(state.slug, node.id, "cards") }, "Open in cards ›")));

  // The stage (toolbar + board) is kept across re-renders: replacing it would end full screen mode.
  let stage = document.getElementById("cv-stage");
  if (!stage || stage.parentNode !== main) {
    stage = el("div", { id: "cv-stage", class: "cv-stage" });
    main.replaceChildren(stage);
  }
  while (stage.nextSibling) stage.nextSibling.remove();
  while (stage.previousSibling) stage.previousSibling.remove();
  const banner = changesBanner();
  if (banner) main.insertBefore(banner, stage);
  // Maximized, the board fills the window below the top bar: leave room for the banner when there is one.
  if (banner) {
    const m = getComputedStyle(banner);
    stage.style.setProperty("--banner-h", `${banner.offsetHeight + parseFloat(m.marginTop) + parseFloat(m.marginBottom)}px`);
  } else stage.style.removeProperty("--banner-h");
  stage.classList.toggle("max", !!cs.max);
  document.body.classList.toggle("cv-maximized", !!cs.max);
  stage.replaceChildren(toolbar, el("div", { class: "cv-wrap" }, board, infoCard(node), cornerControls(cs), usageHint()));
  main.append(legend, el("div", { class: "cv-below" }, inspector, checksPanel));
  cs.refit = fit;
  // The top bar is hidden in full screen, so the search box moves into the toolbar there.
  mountSearch(isFullscreen() ? toolbar : document.getElementById("searchslot"));
  if (cs.focusEditor) {
    cs.focusEditor = false;
    requestAnimationFrame(focusEditor);
  }
  if (!cs.fitted) {
    cs.fitted = true;
    requestAnimationFrame(() => firstView(board, pos, cs, apply));
  }
}

function nodeShape(n, p, cs, flag) {
  const sel = n.id === state.nodeId;
  const found = cs.highlight && cs.highlight.has(n.id);
  const g = svg("g", { class: `cv-node st-${n.status}${sel ? " sel" : ""}${found ? " found" : ""}`, transform: `translate(${p.x},${p.y})`, tabindex: "0", role: "button",
    "aria-label": `${n.title}, ${n.status}`, "data-id": n.id,
    // Selecting re-renders the canvas, so a native dblclick would lose its target: time it ourselves.
    onclick: () => {
      if (cs.dragged) return;
      const now = Date.now();
      if (cs.lastClick && cs.lastClick.id === n.id && now - cs.lastClick.t < 400) return go(state.slug, n.id, "cards");
      cs.lastClick = { id: n.id, t: now };
      selectNode(n.id);
    },
    onkeydown: (e) => { if (e.key === "Enter") selectNode(n.id); } },
    svg("title", {}, `${n.title}\n\n${n.spec || "(no text)"}`),
    svg("rect", { class: "cv-box", width: CV.W, height: CV.H, rx: "8" }),
    svg("rect", { class: "cv-stripe", width: "5", height: CV.H - 16, x: "6", y: "8", rx: "2" }),
    svg("text", { class: "cv-title", x: "18", y: "24" }, trunc(n.title, 24)),
    svg("text", { class: "cv-sub", x: "18", y: "43" }, subText(n)));
  if (flag && flag !== "info") g.append(svg("text", { class: `cv-flag ${flag}`, x: CV.W - 14, y: "22", "text-anchor": "middle" }, "!"));
  if (n.hand_edited.length) g.append(svg("text", { class: "cv-hand", x: CV.W - (flag && flag !== "info" ? 30 : 14), y: "22", "text-anchor": "middle" }, "✎"));
  if (n.pending_below) g.append(svg("text", { class: "cv-below-count", x: CV.W - 14, y: "45", "text-anchor": "end" }, `${n.pending_below}↓`));

  const kids = n.children.filter((c) => state.byId[c]);
  if (kids.length) {
    const closed = cs.collapsed.has(n.id);
    const toggle = svg("g", { class: "cv-toggle", transform: `translate(${CV.W},${CV.H / 2})`, role: "button", tabindex: "0",
      "aria-label": `${closed ? "Expand" : "Collapse"} ${n.title}`,
      onclick: (e) => { e.stopPropagation(); if (!cs.dragged) toggleCollapse(cs, n.id); },
      onkeydown: (e) => { if (e.key === "Enter") { e.stopPropagation(); toggleCollapse(cs, n.id); } } },
      svg("circle", { r: "11" }),
      svg("text", { "text-anchor": "middle", y: "4" }, closed ? `+${kids.length}` : "−"));
    g.append(toggle);
  }
  return g;
}

function subText(n) {
  return n.spec.trim() ? trunc(n.spec, n.pending_below ? 25 : 30) : "no text yet";
}

function curve(x1, y1, x2, y2) {
  const mx = (x1 + x2) / 2;
  return `M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}`;
}

function linkPath(a, b) {
  const ay = a.y + CV.H / 2;
  const by = b.y + CV.H / 2;
  if (b.x >= a.x + CV.W) return curve(a.x + CV.W, ay, b.x, by);
  if (b.x + CV.W <= a.x) return curve(a.x, ay, b.x + CV.W, by);
  // Same column: bulge out to the right, attached below the collapse knob so they do not overlap.
  const off = CV.H / 2 - 10;
  const y1 = ay + off;
  const y2 = by + off;
  const bulge = CV.W + 40 + Math.min(80, Math.abs(y2 - y1) / 4);
  return `M${a.x + CV.W},${y1} C${a.x + bulge},${y1} ${b.x + bulge},${y2} ${b.x + CV.W},${y2}`;
}

// ---------- interaction ----------

function selectNode(id) {
  state.nodeId = id;
  history.replaceState(null, "", hashFor(state.slug, id, "canvas"));
  renderCanvas();
}

// Expand the ancestors of a node (so it is visible), select it and centre it.
function revealNode(id) {
  const cs = canvasState();
  for (const a of ancestors(id).slice(0, -1)) cs.collapsed.delete(a.id);
  selectNode(id);
  const board = document.querySelector("svg.cv");
  const p = layoutTree(cs.collapsed)[id];
  if (!board || !p) return;
  const r = board.getBoundingClientRect();
  cs.x = r.width / 2 - (p.x + CV.W / 2) * cs.k;
  cs.y = r.height / 2 - (p.y + CV.H / 2) * cs.k;
  board.querySelector(".cv-world").setAttribute("transform", `translate(${cs.x},${cs.y}) scale(${cs.k})`);
}

function toggleCollapse(cs, id) {
  if (cs.collapsed.has(id)) cs.collapsed.delete(id);
  else cs.collapsed.add(id);
  renderCanvas();
}

function collapseBelow(cs, depth) {
  cs.collapsed.clear();
  for (const n of state.graph.nodes) {
    if (n.children.length && ancestors(n.id).length - 1 >= depth) cs.collapsed.add(n.id);
  }
}

function fitView(board, pos, cs, apply) {
  const r = board.getBoundingClientRect();
  const ps = Object.values(pos);
  if (!r.width || !ps.length) return;
  const w = Math.max(...ps.map((p) => p.x)) + CV.W + 30; // + toggle knob
  const h = Math.max(...ps.map((p) => p.y)) + CV.H;
  cs.k = Math.max(CV.MIN_K, Math.min(1.2, (r.width - 40) / w, (r.height - 40) / h));
  cs.x = (r.width - w * cs.k) / 2;
  cs.y = (r.height - h * cs.k) / 2;
  apply();
}

// ---------- usage hint ----------

// After a page load the canvas shows how to use it for 15 seconds, then the hint fades away.
// The canvas re-renders often, so the hint is rebuilt with whatever time is left, not restarted.
const HINT_MS = 15000;
const HINT_FADE_MS = 1000;
let hintStart = null;

function usageHint() {
  if (hintStart === null) hintStart = Date.now();
  const left = HINT_MS - (Date.now() - hintStart);
  if (left <= 0) return null;
  const hint = el("div", { class: "cv-usage", role: "note" }, "Drag to pan · wheel to zoom · double-click opens cards");
  setTimeout(() => hint.classList.add("fade"), Math.max(0, left - HINT_FADE_MS));
  setTimeout(() => hint.remove(), left);
  return hint;
}

// ---------- maximize / full screen ----------

// Icons (fixed markup, no user text) for the buttons in the canvas's bottom-right corner.
const CV_ICONS = {
  maximize: '<rect x="3.5" y="3.5" width="13" height="13" rx="1.5"/><path d="M3.5 7h13"/>',
  restore: '<rect x="3.5" y="6.5" width="10" height="10" rx="1.5"/><path d="M6.5 6.5V4.5a1 1 0 0 1 1-1h8a1 1 0 0 1 1 1v8a1 1 0 0 1-1 1h-2"/>',
  fullscreen: '<path d="M3.5 7.5v-4h4M12.5 3.5h4v4M16.5 12.5v4h-4M7.5 16.5h-4v-4"/>',
  exitFullscreen: '<path d="M7.5 3.5v4h-4M16.5 7.5h-4v-4M12.5 16.5v-4h4M3.5 12.5h4v4"/>',
};

function iconButton(icon, label, onclick, pressed) {
  const b = el("button", { type: "button", class: "cv-icon", title: label, "aria-label": label, onclick,
    "aria-pressed": pressed === undefined ? null : String(pressed) });
  b.innerHTML = `<svg viewBox="0 0 20 20" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${CV_ICONS[icon]}</svg>`;
  return b;
}

// Maximize and full screen, floating in the bottom-right corner of the canvas.
function cornerControls(cs) {
  const fs = isFullscreen();
  return el("div", { class: "cv-corner", role: "group", "aria-label": "Canvas size" },
    fs ? null : iconButton(cs.max ? "restore" : "maximize", cs.max ? "Restore (shortcut: M)" : "Maximize: use the whole browser window (shortcut: M)",
      toggleMaximize, !!cs.max),
    iconButton(fs ? "exitFullscreen" : "fullscreen", fs ? "Exit full screen (shortcut: F or Esc)" : "Full screen (shortcut: F)", toggleFullscreen));
}

const isFullscreen = () => !!document.fullscreenElement;

function toggleMaximize() {
  const cs = canvasState();
  cs.max = !cs.max;
  // Maximizing tucks an open review panel into its bottom-right button, so the graph gets the full width.
  const run = state.lastRun;
  if (cs.max && run && !document.getElementById("runpanel").hidden) {
    setRunHidden(run.id);
    renderRun(run);
  }
  renderCanvas();
  requestAnimationFrame(() => cs.refit && cs.refit());
}

async function toggleFullscreen() {
  try {
    if (isFullscreen()) await document.exitFullscreen();
    // The whole page goes full screen and CSS lays the graph over it, so the review panel, its button
    // and toasts (which live outside the graph) stay visible above it.
    else await document.documentElement.requestFullscreen();
  } catch (err) {
    toast(`Full screen is not available here: ${err.message}`);
  }
}

// Entering or leaving full screen resizes the board: update the button and fit the graph.
document.addEventListener("fullscreenchange", () => {
  document.body.classList.toggle("cv-fs", isFullscreen());
  if (state.view !== "canvas" || !document.getElementById("cv-stage")) return;
  renderCanvas();
  requestAnimationFrame(() => state.canvas && state.canvas.refit && state.canvas.refit());
});

document.addEventListener("keydown", (e) => {
  if (state.view !== "canvas" || e.ctrlKey || e.metaKey || e.altKey) return;
  if (e.target.closest && e.target.closest("input, textarea, select, [contenteditable]")) return;
  if (e.key === "f" || e.key === "F") { e.preventDefault(); toggleFullscreen(); }
  else if (e.key === "m" || e.key === "M") { e.preventDefault(); if (!isFullscreen()) toggleMaximize(); }
});

// Floating card for the selected node in maximize / full screen: a summary, or the full editor in place.
function infoCard(node) {
  const cs = canvasState();
  if (cs.cardEditing) {
    return el("div", { class: "cv-info editing" },
      focusPanel(node),
      el("div", { class: "row" },
        el("button", { class: "primary", onclick: () => { cs.cardEditing = false; renderCanvas(); } }, "Done"),
        el("span", { class: "muted" }, "Changes save as you type")));
  }
  const owned = node.owns.length ? `${node.owns.length} file${node.owns.length === 1 ? "" : "s"}` : "no files yet";
  return el("div", { class: "cv-info" },
    el("div", { class: "row" }, el("strong", {}, node.title), el("span", { class: "spacer" }), statusPill(node.status)),
    el("div", { class: "cv-info-spec" }, node.spec || "No text yet."),
    el("div", { class: "meta" }, owned, node.hand_edited.length ? " · ✎ edited by hand" : ""),
    el("div", { class: "row" },
      el("button", { onclick: () => editSelected() }, "Edit"),
      el("button", { onclick: () => go(state.slug, node.id, "cards") }, "Open in cards")));
}

// Edit in place: the card becomes the node editor, staying in full screen / maximize.
function editSelected() {
  const cs = canvasState();
  cs.cardEditing = true;
  cs.focusEditor = true;
  renderCanvas();
}

function focusEditor() {
  const target = document.querySelector(".cv-info.editing textarea") || document.querySelector(".cv-inspector textarea");
  if (!target) return;
  target.scrollIntoView({ behavior: "smooth", block: "center" });
  target.focus({ preventScroll: true });
}

// Fit small graphs; for big ones keep text readable and start at the root instead (Fit shows all).
const READABLE_K = 0.75;
function firstView(board, pos, cs, apply) {
  fitView(board, pos, cs, apply);
  if (cs.k >= READABLE_K) return;
  const r = board.getBoundingClientRect();
  const root = pos[state.graph.root];
  cs.k = READABLE_K;
  cs.x = 24;
  cs.y = r.height / 2 - (root.y + CV.H / 2) * cs.k;
  apply();
}

function enablePanZoom(board, cs, apply) {
  board.addEventListener("wheel", (e) => {
    e.preventDefault();
    const r = board.getBoundingClientRect();
    const mx = e.clientX - r.left;
    const my = e.clientY - r.top;
    const k = Math.max(CV.MIN_K, Math.min(CV.MAX_K, cs.k * Math.exp(-e.deltaY * 0.0015)));
    cs.x = mx - ((mx - cs.x) * k) / cs.k;
    cs.y = my - ((my - cs.y) * k) / cs.k;
    cs.k = k;
    apply();
  }, { passive: false });

  let start = null;
  board.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    start = { x: e.clientX, y: e.clientY, cx: cs.x, cy: cs.y, id: e.pointerId };
    cs.dragged = false;
  });
  board.addEventListener("pointermove", (e) => {
    if (!start || e.pointerId !== start.id) return;
    const dx = e.clientX - start.x;
    const dy = e.clientY - start.y;
    if (!cs.dragged && Math.hypot(dx, dy) < 4) return;
    if (!cs.dragged) {
      // Capture only once it is a real drag, so plain clicks still reach the node under the pointer.
      cs.dragged = true;
      board.setPointerCapture(e.pointerId);
      board.classList.add("panning");
    }
    cs.x = start.cx + dx;
    cs.y = start.cy + dy;
    apply();
  });
  const end = () => {
    start = null;
    board.classList.remove("panning");
    // Let the click that follows a drag see `dragged`, then reset.
    setTimeout(() => (cs.dragged = false), 0);
  };
  board.addEventListener("pointerup", end);
  board.addEventListener("pointercancel", end);
}

async function copyMermaid() {
  try {
    const res = await fetch(`/api/projects/${encodeURIComponent(state.slug)}/export/mermaid`);
    if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
    const text = await res.text();
    await navigator.clipboard.writeText(text);
    toast("Mermaid flowchart copied.");
  } catch (err) {
    toast(`Could not copy: ${err.message}. Use Download .mmd instead.`);
  }
}

// Keep the drawn title in step with edits made in the inspector, without a full re-render.
function canvasRelabel(node) {
  const g = document.querySelector(`svg.cv g.cv-node[data-id="${CSS.escape(node.id)}"]`);
  if (!g) return;
  g.querySelector(".cv-title").textContent = trunc(node.title, 24);
  g.querySelector(".cv-sub").textContent = subText(node);
  g.querySelector("title").textContent = `${node.title}\n\n${node.spec || "(no text)"}`;
  g.setAttribute("class", `cv-node st-${node.status} sel`);
}
