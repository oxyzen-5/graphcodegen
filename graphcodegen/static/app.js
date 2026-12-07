"use strict";

// graphcodegen UI: no build step, no framework. All user text goes through textContent / value.

const state = {
  slug: null,
  nodeId: null,
  view: "canvas", // or "cards"; the canvas is the default
  canvas: null, // canvas pan/zoom/collapse state, see canvas.js
  proposal: null, // spec proposed from hand edits: {node_id, files, spec, changed, explanation}
  runHidden: loadPref("graphcodegen.runHidden"), // id of the run whose panel the user hid
  lastRun: null,
  graph: null,
  byId: {},
  runPoll: null,
};

// ---------- helpers ----------

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (k === "value") node.value = v;
    else node.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}

async function api(method, path, body) {
  const res = await fetch(path, {
    method,
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = res.status === 204 ? null : await res.json().catch(() => null);
  if (!res.ok) {
    const detail = data && data.detail;
    throw new Error(typeof detail === "string" ? detail : `${res.status} ${res.statusText}`);
  }
  return data;
}

let toastTimer = null;
function toast(msg) {
  const t = document.getElementById("toast");
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), 4000);
}

function debounce(fn, ms) {
  let timer = null;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
}

// Small per-browser preferences; storage may be unavailable (private mode), so never rely on it.
function loadPref(key) {
  try { return localStorage.getItem(key); } catch { return null; }
}
function savePref(key, value) {
  try { value == null ? localStorage.removeItem(key) : localStorage.setItem(key, value); } catch { /* ignore */ }
}

function setRunHidden(id) {
  state.runHidden = id;
  savePref("graphcodegen.runHidden", id);
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function waitJob(job, label, hint) {
  const progress = showBusy(label, hint);
  while (true) {
    const j = await api("GET", `/api/jobs/${job.id}`);
    if (j.progress && j.progress.length) progress.replaceChildren(...j.progress.slice(-6).map((p) => el("div", {}, p)));
    if (j.status === "done") return j;
    if (j.status === "failed") throw new Error(j.error || "job failed");
    await sleep(1500);
  }
}

function showBusy(label, hint) {
  const main = document.getElementById("main");
  const progress = el("div", { class: "progress busy-progress" });
  main.replaceChildren(
    el("div", { class: "overlay" }, el("div", {}, el("div", { class: "spinner" }), el("p", {}, label),
      el("p", { class: "muted" }, hint || "Claude Code is working; this usually takes 20 to 90 seconds."), progress))
  );
  return progress;
}

function statusPill(status) {
  return el("span", { class: `pill ${status}`, title: statusHelp[status] }, status);
}

const statusHelp = {
  draft: "No code generated yet",
  generated: "Code matches this text",
  stale: "Text changed since the code was generated; Generate to update the code",
  failed: "Last generation failed",
};

// ---------- routing ----------

function route() {
  const parts = location.hash.replace(/^#\/?/, "").split("/").filter(Boolean).map(decodeURIComponent);
  if (parts[0] === "p" && parts[1]) {
    openProject(parts[1], parts[2] || null, parts[3] === "cards" ? "cards" : "canvas");
  } else {
    renderHome();
  }
}
window.addEventListener("hashchange", route);

function hashFor(slug, nodeId, view = state.view) {
  return `#/p/${encodeURIComponent(slug)}/${encodeURIComponent(nodeId)}${view === "cards" ? "/cards" : ""}`;
}

function go(slug, nodeId, view = state.view) {
  location.hash = hashFor(slug, nodeId, view);
}

function renderViewSwitch() {
  const box = document.getElementById("viewswitch");
  mountSearch(state.slug ? document.getElementById("searchslot") : null);
  if (!state.slug) return box.replaceChildren();
  const btn = (view, label) => el("button", {
    "aria-pressed": String(state.view === view), class: state.view === view ? "on" : "",
    onclick: () => state.view !== view && go(state.slug, state.nodeId, view),
  }, label);
  box.replaceChildren(btn("cards", "Cards"), btn("canvas", "Canvas"));
}

// ---------- home ----------

const EXAMPLES = [
  { name: "TaskFlow", desc: "A team to-do app with projects, due dates, assignees and email reminders for overdue tasks." },
  { name: "Bookmarks", desc: "Save, tag and search web bookmarks; import from a browser HTML export; share a public list by link." },
  { name: "Inventory", desc: "Track stock for a small shop: products, suppliers, stock movements and a low-stock alert list." },
  { name: "Recipes", desc: "Store recipes with ingredients and steps, scale servings, and build a weekly shopping list." },
];

// A name suggested from the first two meaningful words of the description.
function suggestName(text) {
  const words = text.replace(/[^\p{L}\p{N}\s-]/gu, " ").split(/\s+/).filter((w) => w && !SEARCH_STOP.has(w.toLowerCase()));
  return words.slice(0, 2).map((w) => w[0].toUpperCase() + w.slice(1)).join(" ");
}

function folderName(path) {
  const base = path.trim().replace(/[\\/]+$/, "").split(/[\\/]/).pop() || "";
  return base.replace(/[-_]+/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
}

function timeAgo(seconds) {
  if (!seconds) return "";
  const d = Date.now() / 1000 - seconds;
  if (d < 60) return "just now";
  if (d < 3600) return `${Math.floor(d / 60)} min ago`;
  if (d < 86400) return `${Math.floor(d / 3600)} h ago`;
  if (d < 86400 * 30) return `${Math.floor(d / 86400)} d ago`;
  return new Date(seconds * 1000).toLocaleDateString();
}

// Ctrl/Cmd+Enter in any field of a form presses its main button.
function submitOnCtrlEnter(button, ...fields) {
  for (const f of fields) f.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && !button.disabled) { e.preventDefault(); button.click(); }
  });
}

function newAppForm() {
  const name = el("input", { placeholder: "App name, e.g. TaskFlow", maxlength: "80" });
  const desc = el("textarea", {
    rows: "5",
    placeholder: "Describe the app in a sentence or two: who uses it, what they can do, anything it must connect to.",
  });
  let nameTouched = false;
  name.addEventListener("input", () => { nameTouched = name.value.trim() !== ""; });
  const count = el("span", { class: "meta" });
  const refresh = () => {
    const words = desc.value.trim() ? desc.value.trim().split(/\s+/).length : 0;
    count.textContent = words ? `${words} word${words === 1 ? "" : "s"}${words < 8 ? " · a little more detail gives a better plan" : ""}` : "";
    if (!nameTouched) name.value = suggestName(desc.value);
  };
  desc.addEventListener("input", refresh);

  const examples = el("div", { class: "examples" }, el("span", { class: "meta" }, "Try an example:"),
    EXAMPLES.map((ex) => el("button", { type: "button", class: "chip-btn", title: ex.desc, onclick: () => {
      desc.value = ex.desc; name.value = ex.name; nameTouched = true; refresh(); desc.focus();
    } }, ex.name)));

  const create = el("button", { class: "primary" }, "Create graph");
  create.addEventListener("click", async () => {
    if (!desc.value.trim()) { desc.focus(); return toast("Describe what the app should do first."); }
    if (!name.value.trim()) name.value = suggestName(desc.value) || "My app";
    create.disabled = true;
    try {
      const res = await api("POST", "/api/projects", { name: name.value, description: desc.value });
      await waitJob(res.job, `Planning ${name.value.trim()}…`);
      go(res.slug, "app", "canvas");
    } catch (err) {
      toast(`Planning failed: ${err.message}`);
      create.disabled = false;
      if (!document.body.contains(create)) renderHome();
    }
  });
  submitOnCtrlEnter(create, name, desc);
  setTimeout(() => desc.focus(), 0);

  return el("div", { class: "newapp" },
    el("label", {}, "What should it do?", desc),
    examples,
    el("label", {}, el("span", {}, "Name ", el("span", { class: "meta" }, "(suggested from the description; change it if you like)")), name),
    el("div", { class: "row" }, create, el("span", { class: "meta" }, "Ctrl+Enter"), el("span", { class: "spacer" }), count));
}

function importForm() {
  const impPath = el("input", { placeholder: "Folder on this computer, e.g. ~/code/billing", spellcheck: "false" });
  const impName = el("input", { placeholder: "Name, e.g. Billing service", maxlength: "80" });
  let nameTouched = false;
  impName.addEventListener("input", () => { nameTouched = impName.value.trim() !== ""; });
  impPath.addEventListener("input", () => { if (!nameTouched) impName.value = folderName(impPath.value); });
  const impCopy = el("input", { type: "checkbox" });
  const where = el("p", { class: "meta" });
  const explain = () => {
    where.textContent = impCopy.checked
      ? "GraphCodeGen copies the code into its workspace and works there; your folder only gets graphcodegen_summary/."
      : "GraphCodeGen works in the folder itself: accepted diffs are committed to its current git branch. The graph is saved in graphcodegen_summary/, so importing it again is instant.";
  };
  impCopy.addEventListener("change", explain);
  explain();

  const imp = el("button", { class: "primary" }, "Import code");
  imp.addEventListener("click", async () => {
    if (!impPath.value.trim()) { impPath.focus(); return toast("Give the folder that holds the code."); }
    if (!impName.value.trim()) impName.value = folderName(impPath.value) || "Imported app";
    imp.disabled = true;
    try {
      const res = await api("POST", "/api/projects/import", { name: impName.value, path: impPath.value, work_on_copy: impCopy.checked });
      if (res.restored) toast("Reopened the saved graph for that folder (no re-scan). Changed files show as changed.");
      else await waitJob(res.job, `Reading ${impName.value.trim()}…`,
        "Claude Code reads the code (it never changes it) and maps it into nodes. Large codebases take a few minutes.");
      go(res.slug, "app", "canvas");
    } catch (err) {
      toast(`Import failed: ${err.message}`);
      imp.disabled = false;
      if (!document.body.contains(imp)) renderHome();
    }
  });
  submitOnCtrlEnter(imp, impPath, impName);
  setTimeout(() => impPath.focus(), 0);

  return el("div", { class: "newapp" },
    el("label", {}, "Folder", el("div", { class: "pathrow" }, impPath,
      el("button", { type: "button", title: "Pick the folder on this computer", onclick: () => browseFolder(impPath.value, (picked) => {
        impPath.value = picked;
        impPath.dispatchEvent(new Event("input"));
        impPath.focus();
      }) }, "📂 Browse…"))),
    el("label", {}, "Name", impName),
    el("label", { class: "check copy-opt" }, impCopy, el("span", { "aria-hidden": "true" }, "⚠"), "Work on a copy instead"),
    where,
    el("div", { class: "row" }, imp, el("span", { class: "meta" }, "Ctrl+Enter")));
}

// A folder picker backed by the server (a browser's own picker cannot reveal a folder's full path).
function browseFolder(start, onPick) {
  let current = null;
  let showHidden = false;
  const pathInput = el("input", { class: "fb-path", spellcheck: "false", "aria-label": "Folder path" });
  const list = el("div", { class: "fb-list", role: "listbox", "aria-label": "Subfolders" });
  const status = el("div", { class: "meta fb-status" });
  const up = el("button", { type: "button", title: "Parent folder (Backspace)" }, "⬆ Up");
  const home = el("button", { type: "button", title: "Home folder" }, "🏠 Home");
  const hidden = el("input", { type: "checkbox" });
  const use = el("button", { class: "primary", type: "button" }, "Use this folder");
  const cancel = el("button", { type: "button" }, "Cancel");
  const dialog = el("div", { class: "fb-dialog", role: "dialog", "aria-modal": "true", "aria-label": "Choose a folder" },
    el("div", { class: "row" }, el("strong", {}, "Choose the code folder"), el("span", { class: "spacer" }),
      el("label", { class: "check meta" }, hidden, "Show hidden")),
    el("div", { class: "row fb-nav" }, up, home, pathInput),
    list, status,
    el("div", { class: "row" }, el("span", { class: "meta" }, "Click to open a folder, Enter on the path to jump."),
      el("span", { class: "spacer" }), cancel, use));
  const backdrop = el("div", { class: "fb-backdrop" }, dialog);

  const close = () => { backdrop.remove(); document.removeEventListener("keydown", onKey, true); };
  const pick = () => { if (current) { close(); onPick(current.path); } };

  async function load(path) {
    status.textContent = "Loading…";
    try {
      const res = await api("GET", `/api/fs/dirs?path=${encodeURIComponent(path)}&hidden=${showHidden}`);
      current = res;
      pathInput.value = res.path;
      pathInput.scrollLeft = pathInput.scrollWidth; // show the end of a long path: the folder you are in
      up.disabled = !res.parent;
      list.replaceChildren(...(res.dirs.length ? res.dirs.map((d) =>
        el("button", { type: "button", class: "fb-item", role: "option", title: `${res.path}/${d.name}`,
          onclick: () => load(`${res.path.replace(/\/$/, "")}/${d.name}`) },
          el("span", {}, "📁 ", d.name),
          d.git ? el("span", { class: "chip" }, "git") : null,
          d.graph ? el("span", { class: "chip imported" }, "has graph") : null))
        : [el("div", { class: "muted fb-empty" }, "No subfolders here.")]));
      list.scrollTop = 0;
      status.textContent = res.git ? "This folder is a git repository." : "";
      use.textContent = `Use “${res.path.split("/").pop() || "/"}”`;
    } catch (err) {
      status.textContent = err.message;
    }
  }

  function onKey(e) {
    if (e.key === "Escape") { e.preventDefault(); close(); }
    else if (e.key === "Backspace" && document.activeElement !== pathInput && current && current.parent) { e.preventDefault(); load(current.parent); }
  }

  up.addEventListener("click", () => current && current.parent && load(current.parent));
  home.addEventListener("click", () => load("~"));
  hidden.addEventListener("change", () => { showHidden = hidden.checked; if (current) load(current.path); });
  pathInput.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); load(pathInput.value.trim() || "~"); } });
  cancel.addEventListener("click", close);
  use.addEventListener("click", pick);
  backdrop.addEventListener("mousedown", (e) => { if (e.target === backdrop) close(); });
  document.addEventListener("keydown", onKey, true);
  document.body.append(backdrop);
  load((start || "").trim() || "~").then(() => { if (current === null) load("~"); });
  use.focus();
}

function startPanel() {
  const body = el("div", {});
  const tabs = el("div", { class: "tabs", role: "tablist" });
  const show = (which) => {
    savePref("graphcodegen.startTab", which);
    for (const b of tabs.children) {
      const on = b.dataset.tab === which;
      b.setAttribute("aria-selected", String(on));
      b.classList.toggle("on", on);
    }
    body.replaceChildren(which === "import" ? importForm() : newAppForm());
  };
  const tab = (id, label) => el("button", { role: "tab", "data-tab": id, onclick: () => show(id) }, label);
  tabs.append(tab("new", "✨ Describe a new app"), tab("import", "📁 Import existing code"));
  show(loadPref("graphcodegen.startTab") === "import" ? "import" : "new");
  return el("section", { class: "panel start" }, tabs, body);
}

const STATUS_ORDER = ["generated", "stale", "failed", "draft"];

function statusBar(p) {
  if (!p.nodes) return el("div", { class: "meta" }, "No nodes yet");
  const title = STATUS_ORDER.filter((s) => p.counts[s]).map((s) => `${p.counts[s]} ${s}`).join(", ");
  return el("div", { class: "statusline", title },
    el("div", { class: "statusbar", "aria-hidden": "true" },
      STATUS_ORDER.filter((s) => p.counts[s]).map((s) => el("span", { class: `seg ${s}`, style: `flex:${p.counts[s]}` }))),
    el("span", { class: "meta" }, `${p.nodes} node${p.nodes === 1 ? "" : "s"} · ${title}`));
}

// The next step an app needs, as a short hint on its row.
function nextStep(p) {
  if (p.run === "review") return { text: "Run waiting for review", cls: "warn" };
  if (p.run === "running") return { text: "Generating…", cls: "busy" };
  if (p.counts && p.counts.failed) return { text: "Has failed nodes", cls: "bad" };
  if (p.counts && p.counts.stale) return { text: "Text changed: generate to update", cls: "warn" };
  if (p.nodes && p.counts.draft === p.nodes) return { text: "Ready to generate", cls: "" };
  return null;
}

function projectRow(p) {
  const open = (view) => `#/p/${encodeURIComponent(p.slug)}/app${view === "cards" ? "/cards" : ""}`;
  const hint = nextStep(p);
  return el("div", { class: "project-row", "data-search": `${p.name} ${p.description}`.toLowerCase() },
    el("a", { class: "project-main", href: open("canvas") },
      el("div", { class: "row" },
        el("strong", {}, p.name),
        p.imported_from ? el("span", { class: "chip imported", title: p.code_dir }, p.in_place ? "in place" : "imported copy") : null,
        hint ? el("span", { class: `hint ${hint.cls}` }, hint.text) : null,
        el("span", { class: "spacer" }),
        el("span", { class: "meta", title: p.updated ? new Date(p.updated * 1000).toLocaleString() : "" }, timeAgo(p.updated))),
      el("div", { class: "muted desc" }, p.description),
      statusBar(p)),
    el("div", { class: "project-actions" },
      el("a", { class: "btnlike", href: open("cards"), title: "Open as cards" }, "Cards"),
      el("button", { class: "remove", title: `Remove ${p.name} from this list (the code is kept)`,
        "aria-label": `Remove ${p.name} from the list`, onclick: () => removeProject(p) }, "✕")));
}

async function renderHome() {
  state.slug = null;
  renderViewSwitch();
  stopRunPoll();
  hideRunPanel();
  document.getElementById("crumbs").replaceChildren();
  const main = document.getElementById("main");

  const steps = el("ol", { class: "steps" },
    el("li", {}, el("strong", {}, "Describe"), el("span", {}, "Say what the app does, or point at existing code.")),
    el("li", {}, el("strong", {}, "Shape the cards"), el("span", {}, "Claude plans a graph of plain-language nodes. Edit their text.")),
    el("li", {}, el("strong", {}, "Generate & review"), el("span", {}, "Generate a node, read the diff and tests, then accept.")));

  const list = el("div", { class: "projects", id: "projects" }, el("span", { class: "muted" }, "Loading…"));
  const filter = el("input", { type: "search", class: "filter", placeholder: "Filter apps  ( / )", "aria-label": "Filter apps", hidden: true });
  const empty = el("p", { class: "muted", hidden: true }, "No app matches.");
  filter.addEventListener("input", () => {
    const q = filter.value.trim().toLowerCase();
    let shown = 0;
    for (const row of list.querySelectorAll(".project-row")) {
      const hit = !q || row.dataset.search.includes(q);
      row.hidden = !hit;
      shown += hit;
    }
    empty.hidden = shown > 0;
  });
  filter.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { const first = list.querySelector(".project-row:not([hidden]) a"); if (first) first.click(); }
    if (e.key === "Escape") { filter.value = ""; filter.dispatchEvent(new Event("input")); filter.blur(); }
  });
  const appsHead = el("div", { class: "row apps-head" }, el("h2", {}, "Your apps"), el("span", { class: "spacer" }), filter);
  const apps = el("section", { class: "apps" }, appsHead, list, empty);

  const home = el("div", { class: "home" },
    el("div", { class: "hero" }, el("h1", {}, "Build apps by editing plain-language cards"), steps),
    el("div", { class: "home-grid" }, startPanel(), apps));
  main.replaceChildren(home);

  try {
    const projects = await api("GET", "/api/projects");
    if (!document.body.contains(list)) return;
    home.classList.toggle("has-apps", projects.length > 0);
    filter.hidden = projects.length < 4;
    list.replaceChildren(
      ...(projects.length
        ? projects.map(projectRow)
        : [el("div", { class: "empty-apps" },
            el("p", {}, "No apps yet."),
            el("p", { class: "muted" }, "Describe one on the left, or pick an example to see how a plan looks."))])
    );
  } catch (err) {
    toast(err.message);
  }
}

// "/" jumps to the app filter on the home page.
document.addEventListener("keydown", (e) => {
  if (state.slug || e.key !== "/" || /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName)) return;
  const f = document.querySelector(".apps .filter");
  if (f && !f.hidden) { e.preventDefault(); f.focus(); }
});

// Remove an app from the list. Its code is never deleted.
async function removeProject(p) {
  const where = p.in_place
    ? `Its code in ${p.code_dir} is not touched (graphcodegen_summary/ stays too, so importing the folder again reopens the graph).`
    : "Its code is kept: it moves to the removed/ folder in GraphCodeGen's workspace.";
  if (!window.confirm(`Remove "${p.name}" from your apps?\n\n${where}`)) return;
  try {
    const res = await api("DELETE", `/api/projects/${encodeURIComponent(p.slug)}`);
    toast(res.kept_code ? `Removed. Code kept in ${res.kept_code}` : `Removed "${p.name}" from the list.`);
  } catch (err) {
    toast(`Could not remove: ${err.message}`);
  }
  renderHome();
}

// ---------- project ----------

async function loadGraph(slug) {
  const g = await api("GET", `/api/projects/${encodeURIComponent(slug)}`);
  state.graph = g;
  state.byId = Object.fromEntries(g.nodes.map((n) => [n.id, n]));
  return g;
}

async function openProject(slug, nodeId, view) {
  state.slug = slug;
  state.view = view;
  try {
    await loadGraph(slug);
  } catch (err) {
    toast(err.message);
    return renderHome();
  }
  state.nodeId = nodeId && state.byId[nodeId] ? nodeId : state.graph.root;
  renderViewSwitch();
  renderProject();
  const active = state.graph.active_run;
  if (active) showRun(active);
  else hideRunPanel();
}

function ancestors(id) {
  const chain = [];
  let cur = state.byId[id];
  while (cur) {
    chain.unshift(cur);
    cur = cur.parent ? state.byId[cur.parent] : null;
  }
  return chain;
}

function renderCrumbs() {
  const crumbs = document.getElementById("crumbs");
  const chain = ancestors(state.nodeId);
  const items = [];
  chain.forEach((n, i) => {
    if (i) items.push(el("span", { class: "sep" }, "›"));
    items.push(i === chain.length - 1
      ? el("span", { class: "here" }, n.title)
      : el("a", { href: hashFor(state.slug, n.id) }, n.title));
  });
  crumbs.replaceChildren(...items);
}

function renderProject() {
  if (state.view === "canvas") renderCanvas();
  else renderCards();
}

function renderCards() {
  if (state.focusSpec) {
    state.focusSpec = false;
    requestAnimationFrame(() => {
      const t = document.querySelector(".focus textarea");
      if (t) { t.scrollIntoView({ block: "center" }); t.focus({ preventScroll: true }); }
    });
  }
  const node = state.byId[state.nodeId];
  renderCrumbs();
  const main = document.getElementById("main");
  const children = node.children.map((id) => state.byId[id]).filter(Boolean);

  main.replaceChildren(
    ...[changesBanner()].filter(Boolean),
    focusPanel(node),
    el("h2", {}, children.length ? `Subnodes of ${node.title}` : "Subnodes"),
    el("div", { class: "grid" },
      ...children.map(card),
      el("div", { class: "card add", role: "button", tabindex: "0", onclick: () => addChild(node), onkeydown: (e) => e.key === "Enter" && addChild(node) }, "+ Add subnode"))
  );
  if (!children.length) {
    main.append(el("p", { class: "muted" },
      node.planned ? "No subnodes. Add one, or generate this node as a single unit." : "Subnodes not planned yet."));
  }
  // Mirrors the canvas's "Open in cards ›" button.
  main.append(el("div", { class: "row cards-foot" },
    el("button", { onclick: () => go(state.slug, node.id, "canvas") }, "Open in canvas ›")));
}

function focusPanel(node) {
  const title = el("input", { class: "title", value: node.title, "aria-label": "Node title", maxlength: "120" });
  const spec = el("textarea", { value: node.spec, "aria-label": `What ${node.title} does`, rows: "5" });
  const saving = el("div", { class: "saving" });
  const pill = statusPill(node.status);
  bindSave(node, title, spec, saving, pill);

  const isRoot = node.id === state.graph.root;
  const imported = !!state.graph.project.imported_from;
  const gen = el("button", { class: "primary", onclick: () => generate(node) },
    isRoot ? "Generate whole app" : `Generate ${node.title} + subnodes`);
  const plan = !node.planned || !node.children.length
    ? el("button", { onclick: () => expand(node) },
        imported ? "Split into subnodes from code" : node.children.length ? "Re-plan subnodes" : "Plan subnodes with Claude")
    : null;
  const replan = isRoot ? el("button", { onclick: () => replanApp(imported) }, imported ? "Re-scan code" : "Re-plan whole graph") : null;
  const exportBtn = isRoot ? el("button", { onclick: openExport, title: "Save the code and the graph to a folder or a .zip" }, "Export…") : null;
  const source = isRoot && imported ? el("div", { class: "meta" }, `Imported from ${state.graph.project.imported_from} · stack: ${state.graph.project.target}`) : null;
  const where = isRoot ? codeLocation() : null;
  const below = node.pending_below
    ? el("span", { class: "meta" }, `${node.pending_below} subnode${node.pending_below === 1 ? "" : "s"} not generated or stale`)
    : null;
  const owns = node.owns.length ? el("div", { class: "meta" }, `Owns: ${node.owns.join(", ")}`) : null;
  const links = linksEditor(node);
  const hand = handEditedBox(node);
  const contract = node.contract ? el("details", { class: "meta" }, el("summary", {}, "Contract"), el("pre", {}, node.contract)) : null;

  return el("section", { class: "panel focus" },
    el("div", { class: "row" }, pill, below, el("span", { class: "spacer" }), saving),
    title, spec, links, hand,
    el("div", { class: "row" }, gen, plan, replan, exportBtn),
    changeRequestBox(node),
    where, owns, contract, source);
}

// "Request a change": a one-off, precise change generated for this node and its subnodes. Claude also
// rewrites the card text to describe it, and Accept saves that text, so the card keeps matching the code.
function changeRequestBox(node) {
  const key = `graphcodegen.request.${state.slug}.${node.id}`;
  const text = el("textarea", {
    rows: "2", value: loadPref(key) || "", "aria-label": `Request a change to ${node.title}`,
    placeholder: "Describe one change, e.g. “Show the usage hint bottom-left in yellow for 15 s, then fade it out.”",
  });
  const go_ = el("button", { class: "primary" }, "Generate this change");
  const sync = () => { go_.disabled = !text.value.trim(); savePref(key, text.value.trim() ? text.value : null); };
  text.addEventListener("input", sync);
  go_.addEventListener("click", async () => {
    if (!text.value.trim()) return;
    go_.disabled = true;
    if (await generate(node, text.value.trim())) { text.value = ""; savePref(key, null); }
    sync();
  });
  submitOnCtrlEnter(go_, text);
  sync();
  return el("details", { class: "change-request", open: !!text.value.trim() || null },
    el("summary", {}, "✎ Request a change"),
    el("p", { class: "meta" }, `For small, precise changes. Claude changes the code of ${node.title}${node.children.length ? " or its subnodes" : ""}, then updates the card text to describe it; you review both before accepting.`),
    text,
    el("div", { class: "row" }, go_, el("span", { class: "meta" }, "Ctrl+Enter")));
}

// Where the app's code is saved on disk, with a copy button.
function codeLocation() {
  const g = state.graph;
  const files = g.code_files || 0;
  const copy = el("button", { class: "copy", title: "Copy the folder path" }, "Copy path");
  copy.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(g.code_dir);
      copy.textContent = "Copied";
      setTimeout(() => (copy.textContent = "Copy path"), 1500);
    } catch {
      toast(g.code_dir);
    }
  });
  if (g.in_place) {
    return el("div", { class: "code-location" },
      el("span", { class: "muted" }, "Working in place in"), el("code", {}, g.code_dir), copy,
      el("span", { class: "muted" }, `· accepted diffs are committed to branch ${g.branch}; the graph is saved in graphcodegen_summary/.`));
  }
  return el("div", { class: "code-location" },
    el("span", { class: "muted" }, files > 2 ? `Code (${files} files) is saved in` : "Code will be saved in"),
    el("code", {}, g.code_dir), copy,
    el("span", { class: "muted" }, "· a git repository with one commit per accepted generation; use Export… to save a copy elsewhere."));
}

// Code changed outside graphcodegen since the graph last matched it: which cards, and a rescan of just those.
function changesBanner() {
  const g = state.graph;
  const changed = g.nodes.filter((n) => n.hand_edited && n.hand_edited.length);
  const added = g.new_files || [];
  if (!changed.length && !added.length) return null;
  const parts = [];
  if (changed.length) parts.push(`${changed.length} card${changed.length === 1 ? "'s" : "s'"} code changed since the graph last matched it`);
  if (added.length) parts.push(`${added.length} new file${added.length === 1 ? "" : "s"}`);
  const list = [...changed.map((n) => `${n.title}: ${n.hand_edited.join(", ")}`), ...added.map((f) => `new: ${f}`)].join("\n");
  const btn = el("button", { onclick: rescanChanged, title: "Claude re-reads only the changed cards' code and updates their text; new files go to the root card" }, "Rescan changed");
  return el("div", { class: "changes-banner", title: list }, el("span", {}, "✎ ", parts.join(" · ")), btn);
}

async function rescanChanged() {
  try {
    const res = await api("POST", `/api/projects/${encodeURIComponent(state.slug)}/rescan-changed`);
    const job = await waitJob(res.job, "Re-reading the changed code…", "Only cards whose files changed are re-read.");
    const r = job.result || {};
    toast(`Updated ${(r.updated || []).length} card(s)` + ((r.failed || []).length ? `, ${(r.failed || []).length} failed` : "") + ".");
  } catch (err) {
    toast(`Rescan failed: ${err.message}`);
  }
  await loadGraph(state.slug);
  renderProject();
}

function card(node) {
  const title = el("input", { class: "title", value: node.title, "aria-label": "Node title", maxlength: "120" });
  const spec = el("textarea", { value: node.spec, "aria-label": `What ${node.title} does`, rows: "4" });
  const saving = el("div", { class: "saving" });
  const pill = statusPill(node.status);
  bindSave(node, title, spec, saving, pill);

  const deeper = node.children.length
    ? `Open (${node.children.length}) ›`
    : node.planned ? "Open ›" : "Open › plan subnodes";

  let armed = false;
  const del = el("button", { class: "danger", title: "Delete this node and its subnodes" }, "Delete");
  del.addEventListener("click", async () => {
    if (!armed) {
      armed = true;
      del.textContent = "Confirm delete";
      setTimeout(() => { armed = false; del.textContent = "Delete"; }, 3000);
      return;
    }
    try {
      await api("DELETE", `/api/projects/${encodeURIComponent(state.slug)}/nodes/${encodeURIComponent(node.id)}`);
      await loadGraph(state.slug);
      renderProject();
    } catch (err) {
      toast(err.message);
    }
  });

  return el("div", { class: `card st-${node.status}` },
    el("div", { class: "row" }, pill,
      node.pending_below ? el("span", { class: "meta" }, `${node.pending_below} below`) : null,
      el("span", { class: "spacer" }), saving),
    title, spec,
    linksEditor(node),
    node.hand_edited.length ? el("div", { class: "hand", title: node.hand_edited.join("\n") }, `✎ code edited by hand (${node.hand_edited.length} file${node.hand_edited.length === 1 ? "" : "s"})`) : null,
    el("div", { class: "actions" },
      el("button", { onclick: () => go(state.slug, node.id) }, deeper),
      el("button", { onclick: () => generate(node) }, "Generate"),
      del));
}

// Hand edits: files changed outside graphcodegen since generation, and a way to fold them into the text.
function handEditedBox(node) {
  const p = state.proposal && state.proposal.node_id === node.id ? state.proposal : null;
  if (!node.hand_edited.length && !p) return null;
  if (!p) {
    return el("div", { class: "hand-box" },
      el("div", {}, el("strong", {}, "✎ Code edited by hand: "), node.hand_edited.join(", ")),
      el("div", { class: "meta" }, "Generate keeps these edits where the text allows. To make them part of this node, update its text from the code."),
      el("div", { class: "row" }, el("button", { onclick: () => specFromCode(node) }, "Update text from code")));
  }
  const text = el("textarea", { value: p.spec, rows: "5", "aria-label": "Proposed text" });
  return el("div", { class: "hand-box" },
    el("strong", {}, p.changed ? "Proposed text that includes your hand edits" : "The hand edits don't change what this node does"),
    p.explanation ? el("div", { class: "meta" }, p.explanation) : null,
    text,
    el("div", { class: "row" },
      el("button", { class: "primary", onclick: () => adoptSpec(node, text.value) }, p.changed ? "Use this text" : "Mark edits as reviewed"),
      el("button", { onclick: () => { state.proposal = null; renderProject(); } }, "Discard")));
}

// ---------- search ----------
// One search box, mounted in the top bar (or in the canvas toolbar in full screen, where the top bar is hidden).
// Typing ranks nodes locally at once; Enter / "Ask Claude" asks the server, which also searches the code.

const search = { el: null, input: null, results: null, slug: null, local: [], ai: null, loading: false, seq: 0 };

function mountSearch(target) {
  if (!search.el) buildSearch();
  if (search.slug !== state.slug) {
    search.slug = state.slug;
    search.input.value = "";
    search.local = [];
    search.ai = null;
    closeSearch();
  }
  if (!target) return search.el.remove();
  if (search.el.parentNode !== target) target.append(search.el);
}

function buildSearch() {
  search.input = el("input", { type: "search", class: "search-input", "aria-label": "Search nodes or ask a question",
    placeholder: "Find a node, or ask: where do I change the background colour?" });
  const ask = el("button", { class: "search-ask", title: "Ask Claude which nodes this is about (Enter)" }, "Ask Claude");
  search.results = el("div", { class: "search-results", hidden: true });
  search.el = el("div", { class: "search", role: "search" }, search.input, ask, search.results);

  search.input.addEventListener("input", () => {
    search.ai = null;
    search.local = localSearch(search.input.value);
    renderSearchResults();
  });
  search.input.addEventListener("focus", () => search.input.value.trim() && renderSearchResults());
  search.input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); askClaude(); }
    else if (e.key === "Escape") { closeSearch(); search.input.blur(); }
    else if (e.key === "ArrowDown") {
      const first = search.results.querySelector(".search-item");
      if (first) { e.preventDefault(); first.focus(); }
    }
  });
  search.results.addEventListener("keydown", (e) => {
    const items = [...search.results.querySelectorAll(".search-item")];
    const i = items.indexOf(document.activeElement);
    if (e.key === "ArrowDown" && i < items.length - 1) { e.preventDefault(); items[i + 1].focus(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); (i > 0 ? items[i - 1] : search.input).focus(); }
    else if (e.key === "Escape") { closeSearch(); search.input.focus(); }
  });
  ask.addEventListener("click", askClaude);
  document.addEventListener("mousedown", (e) => {
    if (search.el && !search.el.contains(e.target)) closeSearch();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "/" || !state.slug || e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.target.closest && e.target.closest("input, textarea, select, [contenteditable]")) return;
    e.preventDefault();
    search.input.focus();
    search.input.select();
  });
}

function closeSearch() {
  if (search.results) search.results.hidden = true;
}

function nodePath(id) {
  return ancestors(id).slice(0, -1).map((n) => n.title).join(" › ");
}

// Filler words that would match almost every node ("I want to change the ... of the app").
const SEARCH_STOP = new Set(("a an and are as at be but by can could do does for from have how if in into is it its make me my " +
  "need of on or should so some that the their them then there these this to change want was we what when where which who why " +
  "will with would you your app page node nodes code show find thing things please like get set add remove use using used able").split(" "));

function localSearch(q) {
  const words = q.toLowerCase().split(/[^a-z0-9_.\-/]+/).filter((w) => w.length >= 2 && !SEARCH_STOP.has(w));
  if (!words.length || !state.graph) return [];
  const whole = q.trim().toLowerCase();
  const scored = state.graph.nodes.map((n) => {
    const title = n.title.toLowerCase();
    const spec = n.spec.toLowerCase();
    const files = n.owns.join(" ").toLowerCase();
    let score = title.includes(whole) ? 10 : 0;
    for (const w of words) score += 3 * title.includes(w) + 1 * spec.includes(w) + 2 * files.includes(w);
    return { id: n.id, score };
  });
  return scored.filter((s) => s.score > 0).sort((a, b) => b.score - a.score).slice(0, 6).map((s) => s.id);
}

async function askClaude() {
  const q = search.input.value.trim();
  if (!q || !state.slug) return;
  const seq = ++search.seq;
  search.loading = true;
  search.ai = null;
  renderSearchResults();
  try {
    const res = await api("POST", `/api/projects/${encodeURIComponent(state.slug)}/search`, { q });
    if (seq !== search.seq) return;
    search.ai = res;
    highlightNodes(res.matches.map((m) => m.id));
  } catch (err) {
    if (seq === search.seq) search.ai = { matches: [], answer: `Search failed: ${err.message}` };
  }
  if (seq === search.seq) {
    search.loading = false;
    renderSearchResults();
  }
}

function searchItem(id, reason) {
  const n = state.byId[id];
  if (!n) return null;
  const path = nodePath(id);
  return el("button", { class: "search-item", onclick: () => openSearchResult(id) },
    el("div", { class: "row" }, el("strong", {}, n.title), statusPill(n.status),
      n.hand_edited && n.hand_edited.length ? el("span", { class: "hand" }, "✎") : null),
    path ? el("div", { class: "meta" }, path) : null,
    el("div", { class: "search-why" }, reason || trimText(n.spec, 140)));
}

function trimText(s, n) {
  const t = (s || "").split(/\s+/).join(" ").trim();
  return t.length > n ? t.slice(0, n - 1) + "…" : t;
}

function renderSearchResults() {
  const box = search.results;
  const parts = [];
  if (search.loading) {
    parts.push(el("div", { class: "search-status" }, el("div", { class: "spinner small" }),
      "Claude is reading the graph and searching the code…"));
  } else if (search.ai) {
    if (search.ai.answer) parts.push(el("div", { class: "search-answer" }, search.ai.answer));
    if (search.ai.matches.length) {
      parts.push(el("div", { class: "search-head" }, "Claude suggests"), ...search.ai.matches.map((m) => searchItem(m.id, m.reason)));
    }
  }
  const aiIds = new Set(search.ai ? search.ai.matches.map((m) => m.id) : []);
  const local = search.local.filter((id) => !aiIds.has(id));
  if (local.length) parts.push(el("div", { class: "search-head" }, search.ai ? "Other text matches" : "Matching nodes"), ...local.map((id) => searchItem(id)));
  if (!parts.length && search.input.value.trim()) {
    parts.push(el("div", { class: "search-status" }, "No node names match. Press Enter to ask Claude: it understands questions and searches the code."));
  }
  box.replaceChildren(...parts.filter(Boolean));
  box.hidden = !parts.length;
}

// Go to a result: on the canvas, reveal and highlight it with its editor open; in cards, open its editor.
function openSearchResult(id) {
  closeSearch();
  if (state.view === "canvas") {
    const cs = canvasState();
    if (!cs.highlight || !cs.highlight.has(id)) highlightNodes([id]);
    cs.cardEditing = cs.max || isFullscreen();
    cs.focusEditor = true;
    revealNode(id);
  } else {
    state.focusSpec = true;
    if (state.nodeId === id) renderProject();
    else go(state.slug, id, "cards");
  }
}

function highlightNodes(ids) {
  if (state.view !== "canvas") return;
  const cs = canvasState();
  cs.highlight = new Set(ids);
  renderCanvas();
}

// ---------- export ----------

function openExport() {
  const name = state.graph.project.name;
  const path = el("input", { value: `~/graphcodegen-exports/${state.slug}`, "aria-label": "Folder to export to" });
  const result = el("div", { class: "meta export-result" });
  const save = el("button", { class: "primary" }, "Save to folder");
  const dlg = el("dialog", { class: "export-dialog", "aria-label": `Export ${name}` },
    el("h3", {}, `Export ${name}`),
    el("p", { class: "muted" },
      "Saves the app's code as a git repository (with its history) plus the graph in a .graphcodegen folder: ",
      "every node's text, links and files, and a Mermaid diagram. Import the folder later to reopen it here."),
    el("label", {}, "Folder (must be new or empty)", path),
    el("div", { class: "row" }, save,
      el("a", { class: "button", href: `/api/projects/${encodeURIComponent(state.slug)}/export.zip`, download: `${state.slug}.zip` }, "Download .zip"),
      el("span", { class: "spacer" }),
      el("button", { onclick: () => dlg.close() }, "Close")),
    result);
  save.addEventListener("click", async () => {
    save.disabled = true;
    result.className = "meta export-result";
    result.textContent = "Exporting…";
    try {
      const res = await api("POST", `/api/projects/${encodeURIComponent(state.slug)}/export`, { path: path.value });
      result.className = "export-result ok";
      result.textContent = `Saved to ${res.path}: ${res.code_files} code file${res.code_files === 1 ? "" : "s"}, ` +
        `${res.nodes} nodes (${res.generated} with generated code).`;
    } catch (err) {
      result.className = "export-result error";
      result.textContent = err.message;
    }
    save.disabled = false;
  });
  dlg.addEventListener("close", () => dlg.remove());
  // Inside the full-screen page, so the dialog shows there too.
  document.body.append(dlg);
  dlg.showModal();
  path.select();
}

async function specFromCode(node) {
  try {
    const res = await api("POST", `/api/projects/${encodeURIComponent(state.slug)}/nodes/${encodeURIComponent(node.id)}/spec-from-code`);
    const job = await waitJob(res.job, `Reading your edits to ${node.title}…`);
    state.proposal = job.result;
  } catch (err) {
    toast(`Could not update the text: ${err.message}`);
  }
  await loadGraph(state.slug);
  renderProject();
}

async function adoptSpec(node, spec) {
  if (!spec.trim()) return toast("The text can't be empty.");
  try {
    await api("POST", `/api/projects/${encodeURIComponent(state.slug)}/nodes/${encodeURIComponent(node.id)}/adopt-spec`, { spec });
    state.proposal = null;
    toast("Text updated; the hand edits are now part of this node.");
  } catch (err) {
    toast(err.message);
  }
  await loadGraph(state.slug);
  renderProject();
}

// "uses" links: chips with a remove button, plus a picker over every other node in outline order.
function linksEditor(node) {
  const linked = new Set(node.links.map((l) => l.to));
  const chips = node.links.filter((l) => state.byId[l.to]).map((l) => {
    const target = state.byId[l.to];
    return el("span", { class: "chip", title: target.id },
      l.kind && l.kind !== "uses" ? `${l.kind}: ${target.title}` : target.title,
      el("button", { class: "chip-x", "aria-label": `Remove link to ${target.title}`,
        onclick: () => saveLinks(node, node.links.filter((x) => x.to !== l.to)) }, "×"));
  });

  const picker = el("select", { class: "link-picker", "aria-label": `Add a node ${node.title} uses` },
    el("option", { value: "" }, "+ uses…"));
  for (const n of outlineOrder()) {
    if (n.id === node.id || linked.has(n.id)) continue;
    const depth = ancestors(n.id).length - 1;
    picker.append(el("option", { value: n.id }, `${"\u00a0\u00a0".repeat(depth)}${n.title}`));
  }
  picker.addEventListener("change", () => {
    if (picker.value) saveLinks(node, [...node.links, { to: picker.value, kind: "uses" }]);
  });
  return el("div", { class: "chips" }, el("span", { class: "muted" }, "uses:"), ...chips, picker);
}

function outlineOrder() {
  const out = [];
  const walk = (id) => {
    const n = state.byId[id];
    if (!n) return;
    out.push(n);
    n.children.forEach(walk);
  };
  walk(state.graph.root);
  return out;
}

async function saveLinks(node, links) {
  try {
    const res = await api("PATCH", `/api/projects/${encodeURIComponent(state.slug)}/nodes/${encodeURIComponent(node.id)}`, { links });
    node.links = res.links;
    renderProject();
  } catch (err) {
    toast(err.message);
  }
}

function bindSave(node, titleInput, specInput, savingEl, pillEl) {
  const save = debounce(async () => {
    const body = {};
    if (titleInput.value.trim() && titleInput.value !== node.title) body.title = titleInput.value;
    if (specInput.value !== node.spec) body.spec = specInput.value;
    if (!Object.keys(body).length) return;
    savingEl.textContent = "Saving…";
    try {
      const res = await api("PATCH", `/api/projects/${encodeURIComponent(state.slug)}/nodes/${encodeURIComponent(node.id)}`, body);
      if (body.title) node.title = body.title.trim();
      if (body.spec !== undefined) node.spec = body.spec;
      node.status = res.status;
      pillEl.replaceWith((pillEl = statusPill(res.status)));
      savingEl.textContent = "Saved";
      if (node.id === state.nodeId) renderCrumbs();
      if (state.view === "canvas") canvasRelabel(node);
    } catch (err) {
      savingEl.textContent = "Not saved";
      toast(err.message);
    }
  }, 600);
  titleInput.addEventListener("input", save);
  specInput.addEventListener("input", save);
}

async function addChild(parent) {
  try {
    const res = await api("POST", `/api/projects/${encodeURIComponent(state.slug)}/nodes`, {
      parent: parent.id, title: "New node", spec: "",
    });
    await loadGraph(state.slug);
    renderProject();
    const input = [...document.querySelectorAll(".card input.title")].find((i) => i.value === "New node");
    if (input) { input.focus(); input.select(); }
    return res;
  } catch (err) {
    toast(err.message);
  }
}

async function expand(node) {
  try {
    const res = await api("POST", `/api/projects/${encodeURIComponent(state.slug)}/nodes/${encodeURIComponent(node.id)}/expand`);
    await waitJob(res.job, `Planning subnodes of ${node.title}…`);
  } catch (err) {
    toast(`Planning failed: ${err.message}`);
  }
  await loadGraph(state.slug);
  renderProject();
}

async function replanApp(imported) {
  const what = imported ? "Re-scan replaces every node below the root with a fresh map of the code" : "Re-plan replaces every node below the root with a new plan";
  if (!window.confirm(`${what}. Continue?`)) return;
  try {
    const res = await api("POST", `/api/projects/${encodeURIComponent(state.slug)}/plan`);
    await waitJob(res.job, imported ? "Re-scanning the code…" : "Re-planning the whole app…");
  } catch (err) {
    toast(`Planning failed: ${err.message}`);
  }
  await loadGraph(state.slug);
  renderProject();
}

// ---------- generation runs ----------

async function generate(node, request) {
  try {
    const run = await api("POST", `/api/projects/${encodeURIComponent(state.slug)}/nodes/${encodeURIComponent(node.id)}/generate`,
      request ? { request } : undefined);
    showRun(run);
    return true;
  } catch (err) {
    toast(err.message);
    return false;
  }
}

function stopRunPoll() {
  if (state.runPoll) clearTimeout(state.runPoll);
  state.runPoll = null;
}

function showRun(run) {
  stopRunPoll();
  renderRun(run);
  if (run.status === "running" || run.testing) {
    const slug = state.slug;
    const poll = async () => {
      if (state.slug !== slug) return;
      try {
        const fresh = await api("GET", `/api/projects/${encodeURIComponent(slug)}/runs/${encodeURIComponent(run.id)}`);
        renderRun(fresh);
        if (fresh.status === "running" || fresh.testing) state.runPoll = setTimeout(poll, 1500);
        else if (fresh.status === "failed") { await loadGraph(slug); renderProject(); }
      } catch (err) {
        toast(err.message);
      }
    };
    state.runPoll = setTimeout(poll, 1500);
  }
}

function hideRunPanel() {
  document.getElementById("runpanel").hidden = true;
  document.getElementById("runpill").hidden = true;
}

// Hidden runs collapse to a small button at the bottom right that brings the panel back.
function renderRunPill(run, name) {
  const pill = document.getElementById("runpill");
  const label = { running: "generating…", review: run.testing ? "testing…" : "awaiting review" }[run.status] || run.status;
  pill.replaceChildren(el("span", { class: `dot ${run.status}` }), `${name}: ${label}`);
  pill.onclick = () => { setRunHidden(null); renderRun(state.lastRun); };
  pill.hidden = false;
}

function renderRun(run) {
  const panel = document.getElementById("runpanel");
  const node = state.byId[run.node_id];
  const name = node ? node.title : run.node_id;
  state.lastRun = run;
  if (state.runHidden === run.id) {
    panel.hidden = true;
    return renderRunPill(run, name);
  }
  document.getElementById("runpill").hidden = true;
  panel.hidden = false;
  const parts = [el("div", { class: "row" }, el("h3", {}, `Generate: ${name}`), el("span", { class: "spacer" }),
      el("button", { class: "hide-run", title: "Hide this panel; a button at the bottom right brings it back",
        onclick: () => { setRunHidden(run.id); renderRun(run); } }, "Hide")),
    el("div", { class: "meta" }, `${run.scope.length} node${run.scope.length === 1 ? "" : "s"} in scope · run ${run.id}`)];

  if (run.status === "running") {
    parts.push(el("div", { class: "row" }, el("div", { class: "spinner" }), el("span", {}, "Claude Code is writing code…")));
  }
  if (run.progress.length) {
    const prog = el("div", { class: "progress" }, ...run.progress.slice(-60).map((p) => el("div", {}, p)));
    parts.push(prog);
    setTimeout(() => (prog.scrollTop = prog.scrollHeight), 0);
  }
  if (run.request) parts.push(el("div", { class: "run-request" }, el("strong", {}, "Change requested"), el("div", {}, run.request)));
  if (run.error) parts.push(el("div", { class: "error" }, `Failed: ${run.error}`));
  if (run.summary) parts.push(el("p", {}, run.summary));
  if (run.request && run.status === "review") parts.push(specUpdatesView(run));
  if (run.spec_skipped && run.spec_skipped.length) {
    parts.push(el("div", { class: "warn" }, `Card text kept as you edited it during review (${run.spec_skipped.map((id) => (state.byId[id] || {}).title || id).join(", ")}); it now shows as stale.`));
  }
  if (run.out_of_scope.length) {
    parts.push(el("div", { class: "warn" }, `Touches files owned by other nodes: ${run.out_of_scope.join(", ")}`));
  }
  if (run.check_errors.length) {
    parts.push(el("div", { class: "error" }, `Syntax check failed:\n${run.check_errors.join("\n")}`));
  }

  if (run.hand_touched && run.hand_touched.length) {
    parts.push(el("div", { class: "warn" }, `Changes files you edited by hand: ${run.hand_touched.join(", ")}. Check the diff keeps your edits.`));
  }
  if (run.tests || run.testing) parts.push(testsView(run));
  if (run.status === "review" && run.blocked_by && run.blocked_by.length) {
    parts.push(el("div", { class: "blocked" },
      el("strong", {}, "Failures come from outside this node"),
      ...run.blocked_by.map((b) => el("div", { class: "row" },
        el("span", {}, `${b.title}: ${b.reason}`),
        el("button", { onclick: () => rejectAndGenerate(run, b.id) }, `Reject and generate ${b.title}`)))));
  }

  if (run.status === "review") {
    const broken = run.check_errors.length || (run.tests && ["failed", "error"].includes(run.tests.status));
    const busy = run.testing;
    parts.push(el("div", { class: "row" },
      el("button", { class: broken ? "" : "primary", disabled: busy, onclick: () => decide(run, "accept") }, broken ? "Accept anyway" : "Accept"),
      el("button", { disabled: busy, onclick: () => decide(run, "reject") }, "Reject"),
      broken ? el("button", { class: "primary", disabled: busy, title: "Send the failures back to Claude Code to repair the staged code",
        onclick: () => decide(run, "fix") }, run.fix_attempts ? `Fix again (${run.fix_attempts} tried)` : "Fix with Claude") : null,
      run.tests ? el("button", { disabled: busy, onclick: () => decide(run, "retest") }, "Re-run tests") : null));
    parts.push(el("div", { class: "meta" }, run.files.length ? `${run.files.length} file(s) changed` : "No file changes"));
    parts.push(diffView(run.diff));
  } else if (run.status !== "running") {
    if (run.status === "accepted" && state.graph && state.graph.code_dir) {
      parts.push(el("div", { class: "code-location" }, el("span", { class: "muted" }, "Saved in"), el("code", {}, state.graph.code_dir)));
    }
    parts.push(el("div", { class: "row" }, el("span", { class: "muted" }, `Run ${run.status}.`),
      el("button", { onclick: hideRunPanel }, "Close")));
  }
  panel.replaceChildren(...parts);
}

// Card text Claude proposes for the change request, editable before Accept saves it.
// Edits live in state.specEdits so the panel can re-render (tests finishing) without losing them.
function specUpdatesView(run) {
  if (!run.spec_updates || !run.spec_updates.length) {
    return el("div", { class: "warn" }, "Claude proposed no card text for this change. After accepting, add a sentence to the card yourself so it keeps describing the code.");
  }
  const edits = (state.specEdits = state.specEdits && state.specEdits.run === run.id ? state.specEdits : { run: run.id, specs: {} });
  return el("div", { class: "spec-updates" },
    el("strong", {}, "Card text after accept"),
    el("div", { class: "meta" }, "Saved to the card when you accept. Edit it here if you like."),
    ...run.spec_updates.map((u) => {
      const box = el("textarea", { rows: "5", value: u.id in edits.specs ? edits.specs[u.id] : u.spec, "aria-label": `New text for ${u.title}` });
      box.addEventListener("input", () => { edits.specs[u.id] = box.value; });
      return el("label", {}, el("span", { class: "meta" }, u.title), box,
        el("details", { class: "meta" }, el("summary", {}, "Previous text"), el("div", { class: "old-spec" }, u.old)));
    }));
}

function testsView(run) {
  const t = run.tests;
  if (run.testing || !t) {
    return el("div", { class: "tests" }, el("div", { class: "row" }, el("div", { class: "spinner" }), el("span", {}, "Running the app's tests…")));
  }
  const label = { passed: "tests pass", failed: "tests fail", error: "tests error", skipped: "no tests" }[t.status];
  const head = el("div", { class: "row" }, el("span", { class: `pill t-${t.status}` }, label),
    el("span", {}, t.summary), t.duration ? el("span", { class: "muted" }, `${t.duration}s`) : null);
  const details = t.output
    ? el("details", { open: t.status !== "passed" && t.status !== "skipped" }, el("summary", {}, "pytest output"), el("pre", { class: "testout" }, t.output))
    : null;
  return el("div", { class: `tests t-${t.status}` }, head, details);
}

function diffView(diff) {
  const box = el("div", { class: "diff" });
  for (const line of (diff || "").split("\n")) {
    let cls = "";
    if (line.startsWith("diff --git")) cls = "file";
    else if (line.startsWith("@@")) cls = "hunk";
    else if (line.startsWith("+") && !line.startsWith("+++")) cls = "add";
    else if (line.startsWith("-") && !line.startsWith("---")) cls = "del";
    box.append(el("div", { class: cls }, line || " "));
  }
  return box;
}

async function rejectAndGenerate(run, nodeId) {
  try {
    await api("POST", `/api/projects/${encodeURIComponent(state.slug)}/runs/${encodeURIComponent(run.id)}/reject`);
    await loadGraph(state.slug);
    const node = state.byId[nodeId];
    if (!node) return toast("That node no longer exists.");
    renderProject();
    await generate(node);
  } catch (err) {
    toast(err.message);
  }
}

async function decide(run, action) {
  try {
    const specs = action === "accept" && state.specEdits && state.specEdits.run === run.id ? state.specEdits.specs : null;
    const res = await api("POST", `/api/projects/${encodeURIComponent(state.slug)}/runs/${encodeURIComponent(run.id)}/${action}`,
      specs && Object.keys(specs).length ? { specs } : undefined);
    if (action === "fix" || action === "retest") return showRun(res);
    toast(action === "accept" ? `Code saved in ${state.graph.code_dir}` : "Changes discarded.");
    renderRun({ ...run, ...res, diff: "" });
    await loadGraph(state.slug);
    renderProject();
  } catch (err) {
    toast(err.message);
  }
}

route();
