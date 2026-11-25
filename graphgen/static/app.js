"use strict";

// graphgen UI: no build step, no framework. All user text goes through textContent / value.

const state = {
  slug: null,
  nodeId: null,
  view: "cards", // or "canvas"
  canvas: null, // canvas pan/zoom/collapse state, see canvas.js
  proposal: null, // spec proposed from hand edits: {node_id, files, spec, changed, explanation}
  runHidden: loadPref("graphgen.runHidden"), // id of the run whose panel the user hid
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
  savePref("graphgen.runHidden", id);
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
    openProject(parts[1], parts[2] || null, parts[3] === "canvas" ? "canvas" : "cards");
  } else {
    renderHome();
  }
}
window.addEventListener("hashchange", route);

function hashFor(slug, nodeId, view = state.view) {
  return `#/p/${encodeURIComponent(slug)}/${encodeURIComponent(nodeId)}${view === "canvas" ? "/canvas" : ""}`;
}

function go(slug, nodeId, view = state.view) {
  location.hash = hashFor(slug, nodeId, view);
}

function renderViewSwitch() {
  const box = document.getElementById("viewswitch");
  if (!state.slug) return box.replaceChildren();
  const btn = (view, label) => el("button", {
    "aria-pressed": String(state.view === view), class: state.view === view ? "on" : "",
    onclick: () => state.view !== view && go(state.slug, state.nodeId, view),
  }, label);
  box.replaceChildren(btn("cards", "Cards"), btn("canvas", "Canvas"));
}

// ---------- home ----------

async function renderHome() {
  state.slug = null;
  renderViewSwitch();
  stopRunPoll();
  hideRunPanel();
  document.getElementById("crumbs").replaceChildren();
  const main = document.getElementById("main");

  const name = el("input", { placeholder: "App name, e.g. TaskFlow", maxlength: "80" });
  const desc = el("textarea", {
    rows: "4",
    placeholder: "Describe the app, e.g. A team to-do app with projects, due dates and email reminders.",
  });
  const create = el("button", { class: "primary" }, "Create graph");
  create.addEventListener("click", async () => {
    if (!name.value.trim() || !desc.value.trim()) return toast("Give the app a name and a description.");
    create.disabled = true;
    try {
      const res = await api("POST", "/api/projects", { name: name.value, description: desc.value });
      await waitJob(res.job, `Planning ${name.value.trim()}…`);
      go(res.slug, "app");
    } catch (err) {
      toast(`Planning failed: ${err.message}`);
      create.disabled = false;
      // Keep what was typed when the form is still on screen (the request failed before the busy view).
      if (!document.body.contains(create)) renderHome();
    }
  });

  const impName = el("input", { placeholder: "Name, e.g. Billing service", maxlength: "80" });
  const impPath = el("input", { placeholder: "Folder on this computer, e.g. ~/code/billing" });
  const imp = el("button", {}, "Import code");
  imp.addEventListener("click", async () => {
    if (!impName.value.trim() || !impPath.value.trim()) return toast("Give the code a name and its folder.");
    imp.disabled = true;
    try {
      const res = await api("POST", "/api/projects/import", { name: impName.value, path: impPath.value });
      if (res.restored) toast("That folder is a graphgen export: reopened it with its graph.");
      else await waitJob(res.job, `Reading ${impName.value.trim()}…`,
        "Claude Code reads the code (it never changes it) and maps it into nodes. Large codebases take a few minutes.");
      go(res.slug, "app", "cards");
    } catch (err) {
      toast(`Import failed: ${err.message}`);
      imp.disabled = false;
      if (!document.body.contains(imp)) renderHome();
    }
  });

  main.replaceChildren(
    el("h1", {}, "New app"),
    el("div", { class: "panel newapp" },
      el("label", {}, "Name", name),
      el("label", {}, "What should it do?", desc),
      el("div", { class: "row" }, create,
        el("span", { class: "muted" }, "Claude Code plans a first graph of nodes; you edit their text and generate."))),
    el("h2", {}, "Or import existing code"),
    el("div", { class: "panel newapp" },
      el("label", {}, "Name", impName),
      el("label", {}, "Folder", impPath),
      el("div", { class: "row" }, imp,
        el("span", { class: "muted" }, "graphgen works on a copy; your folder is never changed. Editing a node's text then changes the code through reviewed diffs."))),
    el("h2", {}, "Your apps"),
    el("div", { class: "projects", id: "projects" }, el("span", { class: "muted" }, "Loading…"))
  );

  try {
    const projects = await api("GET", "/api/projects");
    const list = document.getElementById("projects");
    if (!list) return;
    list.replaceChildren(
      ...(projects.length
        ? projects.map((p) =>
            el("a", { href: `#/p/${encodeURIComponent(p.slug)}/app` },
              el("strong", {}, p.name), p.imported_from ? el("span", { class: "chip imported" }, "imported") : null,
              el("div", { class: "muted" }, p.description)))
        : [el("span", { class: "muted" }, "No apps yet.")])
    );
  } catch (err) {
    toast(err.message);
  }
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
  const node = state.byId[state.nodeId];
  renderCrumbs();
  const main = document.getElementById("main");
  const children = node.children.map((id) => state.byId[id]).filter(Boolean);

  main.replaceChildren(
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
    where, owns, contract, source);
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
  return el("div", { class: "code-location" },
    el("span", { class: "muted" }, files > 2 ? `Code (${files} files) is saved in` : "Code will be saved in"),
    el("code", {}, g.code_dir), copy,
    el("span", { class: "muted" }, "· a git repository with one commit per accepted generation; use Export… to save a copy elsewhere."));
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

// Hand edits: files changed outside graphgen since generation, and a way to fold them into the text.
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

// ---------- export ----------

function openExport() {
  const name = state.graph.project.name;
  const path = el("input", { value: `~/graphgen-exports/${state.slug}`, "aria-label": "Folder to export to" });
  const result = el("div", { class: "meta export-result" });
  const save = el("button", { class: "primary" }, "Save to folder");
  const dlg = el("dialog", { class: "export-dialog", "aria-label": `Export ${name}` },
    el("h3", {}, `Export ${name}`),
    el("p", { class: "muted" },
      "Saves the app's code as a git repository (with its history) plus the graph in a .graphgen folder: ",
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

async function generate(node) {
  try {
    const run = await api("POST", `/api/projects/${encodeURIComponent(state.slug)}/nodes/${encodeURIComponent(node.id)}/generate`);
    showRun(run);
  } catch (err) {
    toast(err.message);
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
  if (run.error) parts.push(el("div", { class: "error" }, `Failed: ${run.error}`));
  if (run.summary) parts.push(el("p", {}, run.summary));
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
    const res = await api("POST", `/api/projects/${encodeURIComponent(state.slug)}/runs/${encodeURIComponent(run.id)}/${action}`);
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
