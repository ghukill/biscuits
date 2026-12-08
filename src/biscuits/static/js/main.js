// biscuits shell: boot, routing, sidebar, typeahead search, keyboard.

import { $, $$, esc, avatar, hue, isTyping, friendlyDate, ICON, debounce } from "./util.js";
import { S, post, loadSnapshot, sync, onWrite, onChange, activeProjects, archivedProjects, archivedInOP, workingRows, liveProject, row, toggleComplete } from "./store.js";
import { setHandler, route, currentTask, openTask, closeTask, go, href, taskPage, setPageProject } from "./nav.js";
import { renderPane, wirePane, hooks, paneOpen, followId, reloadPane, placePane } from "./pane.js";
import { viewHome, viewPeople, viewProject, viewSearch, viewLog, viewArchived, searchIndex } from "./views.js";
import { viewAll, patchAll, reselectAll, unmountAll } from "./all.js";
import { viewAccount, viewAdmin } from "./admin.js";
import { popoverOpen, closePopover, toast } from "./ui.js";
import { picked, onPicks, clearPicks, setPicks, paintPicks, unpick } from "./select.js";
import { viewBulk } from "./bulk.js";
import { viewNewProject, viewProjectSettings } from "./projects.js";

const view = $("#view");
let lastKey = "";

function routeKey(rt) { return `${rt.name}:${rt.id || ""}:${rt.name === "project" ? rt.q.get("view") || "" : ""}:${rt.name === "search" ? rt.q.get("q") : ""}`; }

// These fetch their own data and hold forms: store changes mustn't redraw them.
// The bulk edit screen holds a half-filled form too.
// So do the project settings screens (#3469).
// A task page is the pane itself, which redraws on its own (#3467).
const OWN_DATA = new Set(["log", "admin", "account", "bulk", "settings", "newproject", "task"]);

function renderView(rt) {
  if (rt.name !== "all") unmountAll();
  // The pane moves into the view on a task page, and back out before any other
  // view replaces what's there.
  placePane(rt.name === "task" ? view : null);
  switch (rt.name) {
    case "task": return; // renderPane fills it
    case "my": return viewPeople(view, S.meId, { mine: true });
    case "people": return rt.id === S.meId ? viewPeople(view, S.meId, { mine: true }) : viewPeople(view, rt.id);
    case "project": return viewProject(view, rt.id, rt.q);
    case "all": return viewAll(view);
    case "search": return viewSearch(view, rt.q);
    case "log": return viewLog(view);
    case "archived": return viewArchived(view);
    case "admin": return viewAdmin(view);
    case "account": return viewAccount(view);
    case "bulk": return viewBulk(view, rt.q);
    case "settings": return viewProjectSettings(view, rt.id, rt.q);
    case "newproject": return viewNewProject(view);
    default: return viewHome(view);
  }
}

// Set when the first load failed, e.g. an account with no OpenProject key yet.
let bootError = null;

function renderWithoutData(rt) {
  // The account and admin screens don't need task data, and an admin with no key
  // yet has to be able to reach the screen that gives them one.
  view.dataset.key = "";
  placePane(null);
  if (rt.name === "account" || rt.name === "admin") renderView(rt);
  else if (bootError) view.innerHTML = `<div class="error-box">${esc(bootError)}</div>`;
  document.title = titleFor(rt) + " · biscuits";
}

function render({ paneOnly } = {}) {
  const rt = route();
  if (!S.snap) { if (bootError) renderWithoutData(rt); return; }
  const key = routeKey(rt);
  if (key !== lastKey) {
    S.justDone.clear();
    // A selection belongs to the view it was made in, except on the way to and
    // back from its bulk edit screen.
    const wasBulk = lastKey.startsWith("bulk:");
    if (rt.name === "bulk") setPicks((rt.q.get("ids") || "").split(",").filter(Boolean).map(Number));
    else if (!wasBulk) clearPicks();
    lastKey = key;
    view.dataset.key = "";
    renderView(rt);
    document.title = titleFor(rt) + " · biscuits";
  } else if (paneOnly) {
    if (rt.name === "all") reselectAll();
    else $$(".tl-row, .bcard", view).forEach((el) => el.classList.toggle("sel", +el.dataset.id === currentTask()));
  } else if (!OWN_DATA.has(rt.name)) {
    renderView(rt);
  }
  renderPane(currentTask());
  paintSidebar(rt);
  paintBar();
  if (rt.name === "search") $("#q").value = rt.q.get("q") || "";
}

function titleFor(rt) {
  if (rt.name === "project") return (S.projects.get(rt.id) || {}).name || "Project";
  if (rt.name === "settings") return `${(S.projects.get(rt.id) || {}).name || "Project"} settings`;
  if (rt.name === "people") return (S.users.get(rt.id) || {}).name || "People";
  if (rt.name === "task") return (row(rt.id) || {}).subject || `Task #${rt.id}`;
  return { bulk: "Bulk edit", newproject: "New project", my: "My tasks", all: "All tasks", search: "Search", log: "Write log", archived: "Archived projects", admin: "Accounts", account: "My account" }[rt.name] || "Home";
}

// ---------- sidebar ----------
function paintSidebar(rt) {
  const open = new Map();
  const working = workingRows();
  for (const r of working) if (!r.done && r.section == null) open.set(r.project_id, (open.get(r.project_id) || 0) + 1);
  const mine = working.filter((r) => !r.done && r.section == null && r.assignee_id === S.meId).length;
  const link = (path, ic, label, active, extra = "") =>
    `<a href="${href(path)}" data-nav class="${active ? "active" : ""}">${ic}<span>${label}</span>${extra}</a>`;
  $("#side-main").innerHTML =
    link("/home", ICON.home, "Home", rt.name === "home") +
    link("/my", ICON.mine, "My tasks", rt.name === "my" || (rt.name === "people" && rt.id === S.meId), `<span class="n">${mine}</span>`) +
    link("/all", ICON.list, "All tasks", rt.name === "all");
  const projects = activeProjects().sort((a, b) => liveProject(b.id) - liveProject(a.id) || a.name.localeCompare(b.name));
  // Shown unless OpenProject says this person can't create projects (#3469).
  $("#side-new-project").innerHTML = S.snap.can_create_projects === false ? ""
    : `<a href="${href("/projects/new")}" data-nav class="side-h-btn ${rt.name === "newproject" ? "active" : ""}" title="New project" aria-label="New project">${ICON.plus}</a>`;
  $("#side-projects").innerHTML = projects.map((p) =>
    `<a href="${href(`/project/${p.id}`)}" data-nav class="${(rt.name === "project" || rt.name === "settings") && rt.id === p.id ? "active" : ""}" title="${esc(p.name)}">
      <span class="pdot" style="--h:${hue(p.name)}"></span><span class="nm">${esc(p.name)}</span>${liveProject(p.id) && !S.writes.all_projects ? `<span class="live-tag">live</span>` : ""}<span class="n">${open.get(p.id) || ""}</span></a>`).join("");
  const nArchived = archivedProjects().length + archivedInOP().length;
  $("#side-foot").innerHTML = (nArchived ? link("/archived", ICON.archive, "Archived projects", rt.name === "archived") : "") +
    link("/log", ICON.log, "Write log", rt.name === "log") +
    `<div class="mode-note ${S.writes.mode}">${S.writes.mode === "live"
      ? S.writes.all_projects ? "Changes are saved to OpenProject."
      : `Saving to OpenProject is on for <b>${S.writes.write_projects.map((id) => esc((S.projects.get(id) || {}).name || "#" + id)).join(", ")}</b>. Changes anywhere else are previews.`
      : "Preview mode: changes aren't saved to OpenProject."}</div>`;
}

// ---------- sync indicator ----------
function ago(sec) { return sec < 45 ? "just now" : sec < 90 ? "a minute ago" : sec < 3600 ? `${Math.round(sec / 60)} min ago` : `${Math.round(sec / 3600)} h ago`; }
function paintSync(state, msg) {
  const el = $("#sync");
  el.className = "sync " + (state || "");
  $("#sync-text").textContent = msg ?? `Synced ${ago(Date.now() / 1000 - S.fetchedAt)}`;
}
setInterval(() => { if ($("#sync").classList.contains("ok")) paintSync("ok"); }, 30000);

// Keeping up to date (#3473). The server does a quick sync with OpenProject (only
// what changed) and a full one at least hourly; the browser gets only what
// changed. It syncs every AUTO_MS while the tab is visible, on coming back to
// the tab, soon after each saved change, and on the Sync button.
const AUTO_MS = 90_000, BACK_MS = 30_000, AFTER_WRITE_MS = 2_000;
let lastTry = 0;
let booted = false;
async function runSync(mode, { manual = false } = {}) {
  if (!booted) return;
  lastTry = Date.now();
  if (manual) paintSync("busy", "Syncing…");
  try {
    await sync(mode);
    paintSync("ok");
    $("#sync").title = "";
  } catch (e) {
    if (e.code) return; // no key, or locked out: the store and views say so
    paintSync("err", "Sync failed");
    $("#sync").title = e.message;
  }
}
// Not while typing in the main view, or with a menu open: a redraw would lose it.
const busyHere = () => (isTyping() && view.contains(document.activeElement)) || popoverOpen();
function autoSync() { if (!document.hidden && !busyHere()) runSync("due"); }
setInterval(() => { if (Date.now() - lastTry >= AUTO_MS) autoSync(); }, 15_000);
document.addEventListener("visibilitychange", () => { if (!document.hidden && Date.now() - lastTry >= BACK_MS) autoSync(); });
onWrite(debounce(() => runSync("now"), AFTER_WRITE_MS));
$("#sync-btn").addEventListener("click", () => runSync("now", { manual: true }));

// ---------- typeahead search ----------
const q = $("#q"), ta = $("#typeahead");
let taItems = [], taIdx = 0;
function paintTA() {
  const v = q.value.trim();
  if (!v) { ta.hidden = true; return; }
  const res = searchIndex(v, { limit: 8 });
  taItems = [
    ...res.projects.slice(0, 3).map((p) => ({ kind: "Project", go: () => go(`/project/${p.id}`), html: `<span class="ptile-ic sm" style="--h:${hue(p.name)}">${ICON.list}</span><b>${esc(p.name)}</b>` })),
    ...res.people.slice(0, 3).map((u) => ({ kind: "Person", go: () => go(`/people/${u.id}`), html: `${avatar(u.name, "sm")}<b>${esc(u.name)}</b>` })),
    ...res.tasks.map((r) => ({ kind: "Task", go: () => openTask(r.id), html: `<span class="ta-t ${r.done ? "done" : ""}">${esc(r.subject)}</span><span class="muted">${esc(r.project || "")}${r.due ? " · " + esc(friendlyDate(r.due)) : ""}</span>` })),
  ];
  taIdx = Math.min(taIdx, Math.max(0, taItems.length - 1));
  ta.innerHTML = taItems.map((it, i) => `<div class="ta-item ${i === taIdx ? "focus" : ""}" data-i="${i}"><span class="stype">${it.kind}</span>${it.html}</div>`).join("") +
    `<div class="ta-item ta-all ${taIdx === taItems.length ? "focus" : ""}" data-i="${taItems.length}">${ICON.search} See all results for “${esc(v)}”${res.total ? ` <span class="muted">(${res.total} tasks)</span>` : ""}</div>`;
  ta.hidden = false;
}
const searchAll = () => { ta.hidden = true; go("/search", { q: q.value.trim() }); q.blur(); };
q.addEventListener("input", debounce(() => { taIdx = 0; paintTA(); }, 80));
q.addEventListener("focus", paintTA);
q.addEventListener("blur", () => setTimeout(() => (ta.hidden = true), 150));
q.addEventListener("keydown", (e) => {
  if (e.key === "ArrowDown") { taIdx = Math.min(taIdx + 1, taItems.length); paintTA(); e.preventDefault(); }
  else if (e.key === "ArrowUp") { taIdx = Math.max(taIdx - 1, 0); paintTA(); e.preventDefault(); }
  else if (e.key === "Enter") { e.preventDefault(); if (taIdx < taItems.length && taItems[taIdx]) { taItems[taIdx].go(); ta.hidden = true; q.blur(); } else searchAll(); }
  else if (e.key === "Escape") { q.value = ""; ta.hidden = true; q.blur(); }
});
ta.addEventListener("mousedown", (e) => {
  const it = e.target.closest(".ta-item");
  if (!it) return;
  e.preventDefault();
  const i = +it.dataset.i;
  if (i < taItems.length) { taItems[i].go(); ta.hidden = true; q.blur(); } else searchAll();
});

// ---------- keyboard ----------
function step(dir) {
  const rows = $$(".tl-row, .bcard, .tabulator-row", view)
    .map((el) => +(el.dataset.id || (el.querySelector(".wp-id") || {}).textContent?.slice(1)))
    .filter((id, i, a) => id && a.indexOf(id) === i);
  if (!rows.length) return;
  const cur = rows.indexOf(currentTask());
  const next = rows[cur < 0 ? (dir > 0 ? 0 : rows.length - 1) : Math.max(0, Math.min(rows.length - 1, cur + dir))];
  openTask(next, { replace: true });
  const el = view.querySelector(`.tl-row[data-id="${next}"], .bcard[data-id="${next}"]`);
  if (el) el.scrollIntoView({ block: "nearest" });
}
hooks.step = step;
setPageProject(() => (row(taskPage()) || {}).project_id);

document.addEventListener("keydown", (e) => {
  if (popoverOpen()) return;
  if (e.key === "/" && !isTyping()) { e.preventDefault(); q.focus(); q.select(); return; }
  if (e.key === "Escape") {
    if (isTyping()) { document.activeElement.blur(); return; }
    if (paneOpen()) { closeTask(); return; }
    if (picked.size && route().name !== "bulk") { clearPicks(); return; }
  }
  if (isTyping()) return;
  // On a task page there's no list to move through; the arrows scroll.
  if ((e.key === "ArrowDown" || e.key === "ArrowUp" || e.key === "j" || e.key === "k") && !e.altKey && !e.metaKey && !e.ctrlKey && !taskPage()) {
    e.preventDefault(); step(e.key === "ArrowDown" || e.key === "j" ? 1 : -1); return;
  }
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && currentTask()) { e.preventDefault(); toggleComplete(currentTask()); return; }
  if (e.key === "?" ) { toast("Shortcuts: / search · ↑↓ or j/k move between tasks · Ctrl+Enter complete · Esc close · double-click a name to rename · Ctrl/Cmd-click or Shift-click to select several", { ms: 9000 }); }
});

$("#logout").addEventListener("click", async () => {
  await post("/api/logout", {});
  location.href = href("/login");
});

$("#side-toggle").addEventListener("click", () => {
  document.body.classList.toggle("side-collapsed");
  localStorage.setItem("biscuits.side", document.body.classList.contains("side-collapsed") ? "0" : "1");
});
if (localStorage.getItem("biscuits.side") === "0") document.body.classList.add("side-collapsed");
view.addEventListener("rerender", () => render({}));

// ---------- selection bar (#3506) ----------
const bar = document.createElement("div");
bar.className = "pick-bar";
bar.hidden = true;
document.body.appendChild(bar);
function paintBar() {
  paintPicks(view);
  const n = picked.size;
  bar.hidden = !n || route().name === "bulk";
  if (bar.hidden) return;
  bar.innerHTML = `<span class="pick-n"><b>${n}</b> task${n === 1 ? "" : "s"} selected</span>
    <button class="btn sm primary" type="button" data-act="bulk">Bulk edit</button>
    <button class="btn sm ghost" type="button" data-act="clear">${ICON.x} Clear</button>`;
}
bar.addEventListener("click", (e) => {
  const act = e.target.closest("[data-act]")?.dataset.act;
  if (act === "clear") clearPicks();
  if (act === "bulk") go("/bulk", { ids: [...picked].join(","), from: location.pathname.slice(document.body.dataset.base.length) + location.search });
});
onPicks(paintBar);

// ---------- store -> UI ----------
onChange((ev) => {
  if (ev.type === "idchange") followId(ev.from, ev.to);
  // Someone changed the open task: fetch its description and activity again.
  if (ev.sync && ev.ids?.includes(currentTask())) reloadPane(currentTask());
  if (ev.type === "delete") {
    unpick(ev.ids);
    // Replace, so Back doesn't reopen a task that's gone.
    if (ev.ids.includes(currentTask())) openTask(null, { replace: true });
  }
  const rt = route();
  if (rt.name === "all") patchAll(ev);
  else if (!OWN_DATA.has(rt.name)) renderView(rt);
  renderPane(currentTask());
  paintSidebar(rt);
  paintPicks(view);
});

// ---------- boot ----------
async function boot() {
  wirePane();
  setHandler(render);
  paintSync("busy", "Loading…");
  try {
    await loadSnapshot();
  } catch (e) {
    bootError = e.code ? e.message : `Couldn't reach OpenProject: ${e.message}`;
    renderWithoutData(route());
    paintSync("err", e.code ? "Not connected" : "Offline");
    return;
  }
  paintSync("ok");
  render({});
  // The server answers with its saved copy straight away; now catch up.
  booted = true;
  runSync("due");
}
boot();
