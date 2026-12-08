// Client-side data store: the snapshot, indexes, and every mutation.
// Mutations are optimistic: apply locally, re-render, then ask the server.
// The server either sends the change to OpenProject ("live", only for
// allow-listed projects) or logs it as a preview.

import { toast } from "./ui.js";
import { iso } from "./util.js";

const BASE = document.body.dataset.base;
const HDRS = { "Content-Type": "application/json", "X-Biscuits": "1" };

export const S = {
  snap: null,            // everything from the server besides the tasks
  fetchedAt: 0,          // the server's last sync with OpenProject
  since: null,           // the server revision this copy is at (#3473)
  rows: new Map(),       // id -> row
  kids: new Map(),       // parent id -> [child ids] (Asana/import order = id)
  statuses: new Map(),
  priorities: [],
  users: new Map(),      // id -> {id, name}
  projects: new Map(),
  archived: new Set(),   // project ids archived in biscuits
  sectionOrder: new Map(), // section id -> its stored position
  account: null,         // the signed-in biscuits account
  me: null, meId: null,
  writes: { mode: "preview", write_projects: [], all_projects: false },
  justDone: new Set(),   // completed this session: keep visible until view change
};

const listeners = new Set();
export const onChange = (fn) => listeners.add(fn);
export const emit = (ev = {}) => listeners.forEach((fn) => fn(ev));

async function api(path, opts = {}) {
  // A FormData body sets its own multipart Content-Type.
  const base = opts.body && !(opts.body instanceof FormData) ? HDRS : { "X-Biscuits": "1" };
  const res = await fetch(BASE + path, { ...opts, headers: { ...base, ...(opts.headers || {}) } });
  let body = {};
  try { body = await res.json(); } catch (_) {}
  if (body.code === "login") {
    location.href = `${BASE}/login?next=${encodeURIComponent(location.pathname + location.search)}`;
    return new Promise(() => {}); // the page is going away
  }
  if (body.code === "must_change") {
    location.href = `${BASE}/password`;
    return new Promise(() => {});
  }
  if (!res.ok || body.ok === false) {
    const err = new Error(body.error || `HTTP ${res.status}`);
    err.code = body.code;
    throw err;
  }
  return body;
}
export const getJSON = (p) => api(p);
export const post = (p, body) => api(p, { method: "POST", body: JSON.stringify(body) });

// ---------- loading ----------
// What comes with the tasks in every answer from the server.
function adoptState(body) {
  S.fetchedAt = body.fetched_at;
  S.since = body.since;
  if (body.writes) S.writes = body.writes;
  S.archived = new Set(body.archived_projects || []);
  S.sectionOrder = new Map((body.section_order || []).map((id, n) => [id, n]));
  if (body.account) S.account = body.account;
}

// Everything in S.snap besides the tasks: statuses, projects, people...
function adoptMeta() {
  S.me = S.snap.me; S.meId = S.snap.me_id;
  S.statuses = new Map(S.snap.statuses.map((s) => [s.id, s]));
  S.priorities = [...S.snap.priorities].sort((a, b) => a.position - b.position);
  S.projects = new Map(S.snap.projects.map((p) => [p.id, p]));
  S.users = new Map((S.snap.users || []).map((u) => [u.id, u]));
  // Fall back to names seen on tasks if /users wasn't readable.
  for (const r of S.rows.values()) {
    if (r.assignee_id && !S.users.has(r.assignee_id)) S.users.set(r.assignee_id, { id: r.assignee_id, name: r.assignee });
  }
}

// Rows the server's copy mustn't overwrite: unsaved and preview-edited rows, so
// preview edits don't silently vanish when fresh data arrives, and rows with a
// save under way or finished after `clock` (the server's answer may predate it).
const saving = new Set();
const savedAt = new Map(); // id -> writeClock when its last save came back
let writeClock = 0;
const ours = (r, clock) => r._local || r._preview || saving.has(r.id) || (savedAt.get(r.id) || 0) > clock;

export function adopt(body, clock = writeClock) {
  S.snap = body.data;
  adoptState(body);
  const keep = [...S.rows.values()].filter((r) => ours(r, clock));
  S.rows = new Map(S.snap.work_packages.map((r) => [r.id, r]));
  for (const r of keep) S.rows.set(r.id, r);
  delete S.snap.work_packages; // S.rows is the one list of tasks from here on
  adoptMeta();
  reindex();
}

// Fold in what changed since S.since (#3473). Returns what it touched.
function adoptChanges(body, clock) {
  adoptState(body);
  if (body.meta) { Object.assign(S.snap, body.meta); adoptMeta(); }
  const ids = [], gone = [];
  let structural = false;
  for (const srv of body.rows || []) {
    const r = S.rows.get(srv.id);
    if (!r) { S.rows.set(srv.id, srv); structural = true; ids.push(srv.id); continue; }
    if (ours(r, clock)) continue;
    if (r.parent_id !== srv.parent_id) structural = true;
    Object.assign(r, srv);
    ids.push(srv.id);
  }
  for (const id of body.gone || []) {
    const r = S.rows.get(id);
    if (!r || r._local) continue;
    S.rows.delete(id);
    S.justDone.delete(id);
    gone.push(id);
  }
  if (structural || gone.length) reindex();
  return { ids, gone, structural, meta: !!body.meta };
}

function reindex() {
  S.kids = new Map();
  for (const r of S.rows.values()) {
    if (r.parent_id && S.rows.has(r.parent_id)) {
      if (!S.kids.has(r.parent_id)) S.kids.set(r.parent_id, []);
      S.kids.get(r.parent_id).push(r.id);
    }
  }
  for (const arr of S.kids.values()) arr.sort(byOrder);
}
// Real ids in id order; unsaved local rows (negative ids) after, in creation order.
const byOrder = (a, b) => (a < 0) - (b < 0) || (a < 0 ? b - a : a - b);

export async function loadSnapshot() { adopt(await api("/api/snapshot")); }

// Bring the browser up to date (#3473). mode "due": the server syncs with
// OpenProject if its last sync is over a minute old; "now": it always does;
// "": no OpenProject call, just pick up the server's own changes. Only what
// changed comes back, unless the server says to take the whole copy.
let syncing = null;
export function sync(mode = "due") {
  // One at a time. A "due" sync can share the one under way; the others mean
  // "after what just happened", so they wait for it and then run.
  if (syncing) return mode === "due" ? syncing : syncing.then(() => sync(mode), () => sync(mode));
  const clock = writeClock;
  syncing = (async () => {
    const body = await api(`/api/changes?since=${encodeURIComponent(S.since || "")}&sync=${mode}`);
    if (body.full) {
      adopt(body, clock);
      emit({ type: "reload", sync: true, ids: [] });
      return { full: true, ids: [], gone: [] };
    }
    const d = adoptChanges(body, clock);
    if (d.gone.length) emit({ type: "delete", sync: true, ids: d.gone });
    if (d.structural || d.meta) emit({ type: "reload", sync: true, ids: d.ids });
    else if (d.ids.length) emit({ type: "update", sync: true, ids: d.ids });
    return d;
  })().finally(() => { syncing = null; });
  return syncing;
}

// Called after every change saved to OpenProject: main.js runs a quick sync
// soon after, which picks up side effects such as a parent's dates.
const writeHooks = new Set();
export const onWrite = (fn) => writeHooks.add(fn);
function wrote() { writeHooks.forEach((fn) => fn()); }

// Mark tasks as being saved while `promise` runs, so a sync can't put back older data.
async function whileSaving(ids, promise) {
  ids.forEach((id) => saving.add(id));
  try { return await promise; } finally {
    writeClock++;
    ids.forEach((id) => { saving.delete(id); savedAt.set(id, writeClock); });
  }
}

// ---------- queries ----------
export const row = (id) => S.rows.get(+id);
export const children = (id) => (S.kids.get(+id) || []).map((k) => S.rows.get(k));
export const allRows = () => [...S.rows.values()];
// Everyday views leave out tasks in archived projects. Search and the project itself still find them.
export const workingRows = () => allRows().filter((r) => !S.archived.has(r.project_id));
export function ancestors(r) {
  const out = [];
  let p = r && S.rows.get(r.parent_id);
  while (p && out.length < 20) { out.unshift(p); p = S.rows.get(p.parent_id); }
  return out;
}
export const isSection = (r) => !!(r && r.section != null && !r.parent_id);
export const sectionTitle = (r) => (r.section && r.section !== "Untitled section" ? r.section : "Untitled section");
// Stored positions first, then the rest in id order (see sections.py).
const positionOf = (r) => S.sectionOrder.get(r.id) ?? Number.MAX_SAFE_INTEGER;
export const sectionsOf = (pid) => allRows().filter((r) => r.project_id === pid && isSection(r))
  .sort((a, b) => positionOf(a) - positionOf(b) || a.id - b.id);
export const liveProject = (pid) => S.writes.mode === "live" && (S.writes.all_projects || S.writes.write_projects.includes(pid));
export const projectName = (pid) => (S.projects.get(pid) || {}).name || "";
const byName = (a, b) => a.name.localeCompare(b.name);
export const activeProjects = () => [...S.projects.values()].filter((p) => p.active && !S.archived.has(p.id)).sort(byName);
export const archivedProjects = () => [...S.projects.values()].filter((p) => p.active && S.archived.has(p.id)).sort(byName);
export const archivedInOP = () => [...S.projects.values()].filter((p) => !p.active).sort(byName);
export const openKids = (id) => children(id).filter((c) => !c.done).length;

// ---------- local application of a change ----------
const FIELDS = ["subject", "description", "start", "due", "status_id", "assignee_id", "priority_id", "parent_id"];

function applyLocal(r, ch) {
  if ("subject" in ch) {
    r.subject = ch.subject;
    if (r.section != null) r.section = (/^\[(.*)\]$/s.exec(r.subject) || [])[1]?.trim() ?? null;
  }
  if ("start" in ch) { r.start = ch.start || null; r.own_start = r.start; }
  if ("due" in ch) { r.due = ch.due || null; r.own_due = r.due; }
  if ("status_id" in ch) {
    const s = S.statuses.get(+ch.status_id) || {};
    r.status_id = +ch.status_id; r.status = s.name; r.status_color = s.color; r.done = !!s.done;
  }
  if ("assignee_id" in ch) {
    r.assignee_id = ch.assignee_id ? +ch.assignee_id : null;
    r.assignee = r.assignee_id ? (S.users.get(r.assignee_id) || {}).name : null;
  }
  if ("priority_id" in ch) {
    const p = S.priorities.find((x) => x.id === +ch.priority_id) || {};
    r.priority_id = p.id; r.priority = p.name; r.priority_pos = p.position;
  }
  if ("parent_id" in ch) {
    r.parent_id = ch.parent_id ? +ch.parent_id : null;
    const par = S.rows.get(r.parent_id);
    if (par) { r.project_id = par.project_id; r.project = par.project; }
    reindex();
  }
  if ("description" in ch) r._description = ch.description;
}

const snapshotOf = (r, keys) => Object.fromEntries(keys.map((k) => [k, k === "description" ? r._description : r[k]]));

function adoptServerRow(server) {
  const r = S.rows.get(server.id);
  if (!r) { S.rows.set(server.id, server); reindex(); return server; }
  const parentChanged = r.parent_id !== server.parent_id;
  Object.assign(r, server, { _preview: false });
  if (parentChanged) reindex();
  return r;
}

let previewNoticeShown = false;
function previewNotice(r, reason) {
  r._preview = true;
  if (previewNoticeShown) return;
  previewNoticeShown = true;
  toast(`Preview only: “${r.project}” isn't write-enabled, so this change stays in your browser and isn't saved to OpenProject.`, { kind: "warn", ms: 7000 });
}

// ---------- mutations ----------
export async function update(id, changes, opts = {}) {
  const r = row(id);
  if (!r) return;
  if (r.can_edit === false) {
    toast("You don't have permission to edit this task in OpenProject.", { kind: "warn" });
    emit({ type: "update", ids: [r.id] }); // puts back anything typed in place
    return;
  }
  const keys = Object.keys(changes).filter((k) => FIELDS.includes(k));
  if (!keys.length) return;
  const prev = snapshotOf(r, keys);
  applyLocal(r, changes);
  emit({ type: "update", ids: [r.id] });
  if (opts.undoLabel) {
    toast(opts.undoLabel, { action: "Undo", onAction: () => update(id, prev) });
  }
  if (r._local) return; // unsaved preview row: nothing to send
  try {
    const res = await whileSaving([r.id], api(`/api/wp/${r.id}`, { method: "POST", body: JSON.stringify({ changes }) }));
    if (res.sent && res.row) adoptServerRow(res.row);
    else if (!res.sent) previewNotice(r, res.reason);
    emit({ type: "update", ids: [r.id] });
    if (res.sent) wrote();
  } catch (e) {
    applyLocal(r, prev);
    emit({ type: "update", ids: [r.id] });
    toast(`Couldn't save: ${e.message}`, { kind: "error", ms: 8000 });
  }
}

// Several tasks at once (#3506 bulk edit, #3497 moving a selection): items are
// [{id, changes}]. Applied on screen first, like update(); the server then saves
// each task on its own, and any that fail are put back. Resolves to
// {saved, preview, failed: [{id, error}]}.
export async function bulkUpdate(items, opts = {}) {
  const undo = [], touched = [];
  for (const it of items) {
    const r = row(it.id);
    const keys = Object.keys(it.changes).filter((k) => FIELDS.includes(k));
    if (!r || !keys.length) continue;
    undo.push({ id: r.id, changes: snapshotOf(r, keys) });
    applyLocal(r, it.changes);
    touched.push({ id: r.id, changes: Object.fromEntries(keys.map((k) => [k, it.changes[k]])) });
  }
  const ids = touched.map((it) => it.id);
  const out = { saved: [], preview: [], failed: [] };
  if (!touched.length) return out;
  emit({ type: "update", ids });
  let results;
  try {
    results = (await whileSaving(ids, api("/api/wp/bulk", { method: "POST", body: JSON.stringify({ items: touched }) }))).results;
  } catch (e) {
    for (const u of undo) applyLocal(row(u.id), u.changes);
    emit({ type: "update", ids });
    out.failed = ids.map((id) => ({ id, error: e.message }));
    toast(`Couldn't save: ${e.message}`, { kind: "error", ms: 8000 });
    return out;
  }
  const back = new Map(undo.map((u) => [u.id, u.changes]));
  for (const res of results) {
    const r = row(res.id);
    if (!r) continue;
    if (!res.ok) { applyLocal(r, back.get(res.id)); out.failed.push({ id: res.id, error: res.error }); }
    else if (res.sent && res.row) { adoptServerRow(res.row); out.saved.push(res.id); }
    else { previewNotice(r, res.reason); out.preview.push(res.id); }
  }
  emit({ type: "update", ids });
  if (out.saved.length) wrote();
  const done = new Set([...out.saved, ...out.preview]);
  if (opts.undoLabel && done.size) {
    const label = typeof opts.undoLabel === "function" ? opts.undoLabel(done.size) : opts.undoLabel;
    toast(label, { action: "Undo", onAction: () => bulkUpdate(undo.filter((u) => done.has(u.id)), { undoLabel: (n) => `Undid the change to ${n} task${n === 1 ? "" : "s"}` }) });
  }
  return out;
}

export function toggleComplete(id) {
  const r = row(id);
  if (!r) return;
  if (r.done) {
    const back = r._reopenTo || S.snap.reopen_status_id;
    return update(id, { status_id: back }, { undoLabel: null });
  }
  r._reopenTo = r.status_id;
  S.justDone.add(r.id);
  return update(id, { status_id: S.snap.complete_status_id }, { undoLabel: `“${trim(r.subject)}” marked complete` });
}

let tmpId = -1;
export async function create({ project_id, parent_id, subject, assignee_id, due }) {
  subject = (subject || "").trim();
  if (!subject) return null;
  const par = parent_id ? row(parent_id) : null;
  project_id = par ? par.project_id : project_id;
  const id = tmpId--;
  // New tasks start today, in the person's own time zone (#3512). Worked out now,
  // not at page load, so a tab left open overnight still uses the right day. The
  // start can't come after the due date, so a due date already past wins.
  const today = iso(new Date());
  const start = due && due < today ? due : today;
  const def = S.statuses.get(S.snap.reopen_status_id) || {};
  const r = {
    id, subject, section: null, project_id, project: projectName(project_id),
    type: "Task", status_id: def.id, status: def.name, status_color: def.color, done: false,
    priority: "Normal", assignee_id: assignee_id || null,
    assignee: assignee_id ? (S.users.get(+assignee_id) || {}).name : null,
    author_id: S.meId, author: S.me,
    due: due || null, start, parent_id: parent_id || null, pct: null,
    created: today, _local: true, _saving: true,
  };
  S.rows.set(id, r); reindex();
  emit({ type: "create", ids: [id] });
  try {
    const res = await api("/api/wp", { method: "POST", body: JSON.stringify({ project_id, parent_id, subject, assignee_id, due, start }) });
    r._saving = false;
    if (res.sent && res.row) {
      // Swap the temp row for the real one.
      S.rows.delete(id);
      S.rows.set(res.row.id, res.row);
      reindex();
      emit({ type: "idchange", from: id, to: res.row.id, ids: [res.row.id] });
      wrote();
      return res.row.id;
    }
    previewNotice(r, res.reason);
    emit({ type: "update", ids: [id] });
    return id;
  } catch (e) {
    S.rows.delete(id); reindex();
    emit({ type: "update", ids: [] });
    toast(`Couldn't create task: ${e.message}`, { kind: "error", ms: 8000 });
    return null;
  }
}

export async function comment(id, text) {
  const r = row(id);
  if (r._local) return { sent: false };
  const res = await api(`/api/wp/${r.id}/comment`, { method: "POST", body: JSON.stringify({ text }) });
  if (!res.sent) previewNotice(r, res.reason);
  else wrote();
  return res;
}

// Delete one task in OpenProject, for good (#3464). Only after the person has
// confirmed, and only from the task pane. Nothing changes on screen until
// OpenProject has deleted it, since there's no undo. Resolves to true if deleted.
export async function deleteTask(id) {
  const r = row(id);
  if (!r || r._local) return false;
  try {
    const res = await api(`/api/wp/${r.id}/delete`, { method: "POST", body: "{}" });
    if (!res.sent) {
      toast(`Not deleted: “${r.project}” isn't write-enabled, so nothing was sent to OpenProject.`, { kind: "warn", ms: 7000 });
      return false;
    }
  } catch (e) {
    toast(`Couldn't delete: ${e.message}`, { kind: "error", ms: 8000 });
    return false;
  }
  S.rows.delete(r.id);
  S.justDone.delete(r.id);
  reindex();
  emit({ type: "delete", ids: [r.id] });
  toast(`Deleted #${r.id} “${r.subject.slice(0, 60)}”`);
  wrote();
  return true;
}

export async function setArchived(pid, archived) {
  const name = projectName(pid);
  try {
    const res = await api(`/api/project/${pid}/archive`, { method: "POST", body: JSON.stringify({ archived }) });
    S.archived = new Set(res.archived_projects);
    emit({ type: "reload" });
    toast(archived ? `“${name}” archived` : `“${name}” is back in your projects`, archived ? { action: "Undo", onAction: () => setArchived(pid, false) } : {});
  } catch (e) {
    toast(`Couldn't ${archived ? "archive" : "unarchive"} “${name}”: ${e.message}`, { kind: "error", ms: 8000 });
  }
}

// ---------- sections ----------
// A subject is capped at 255 characters, and the brackets count.
export const MAX_SECTION_NAME = 253;

export async function createSection(pid, name) {
  try {
    const res = await api(`/api/project/${pid}/sections`, { method: "POST", body: JSON.stringify({ name }) });
    if (!res.sent || !res.row) return toast("That section wasn't saved: this project isn't write-enabled.", { kind: "warn", ms: 8000 });
    S.rows.set(res.row.id, res.row);
    reindex();
    emit({ type: "create", ids: [res.row.id] });
    wrote();
  } catch (e) {
    toast(`Couldn't add the section: ${e.message}`, { kind: "error", ms: 8000 });
  }
}

export const renameSection = (id, name) => update(id, { subject: `[${name.slice(0, MAX_SECTION_NAME)}]` });

async function saveSectionOrder(pid, ids) {
  const before = S.sectionOrder;
  S.sectionOrder = new Map(before);
  ids.forEach((id, n) => S.sectionOrder.set(id, n));
  emit({ type: "update", ids: [] });
  try {
    await api(`/api/project/${pid}/sections/order`, { method: "POST", body: JSON.stringify({ order: ids }) });
    return true;
  } catch (e) {
    S.sectionOrder = before;
    emit({ type: "update", ids: [] });
    toast(`Couldn't move the section: ${e.message}`, { kind: "error", ms: 8000 });
    return false;
  }
}

// Move a section into another's place. Sections hidden from the current view keep their place too.
export async function moveSection(pid, id, targetId) {
  const before = sectionsOf(pid).map((s) => s.id);
  const to = before.indexOf(targetId);
  if (id === targetId || to < 0 || !before.includes(id)) return;
  const after = before.filter((s) => s !== id);
  after.splice(to, 0, id);
  if (await saveSectionOrder(pid, after)) {
    toast(`Moved “${trim(sectionTitle(row(id)))}”`, { action: "Undo", onAction: () => saveSectionOrder(pid, before) });
  }
}

export const detail = (id) => api(`/api/wp/${id}`);

// Upload one file to a task. Resolves to the server's answer: {sent, reason, attachment}.
export async function attach(id, file, name) {
  const fd = new FormData();
  fd.append("file", file, name || file.name || "file");
  return api(`/api/wp/${id}/attachments`, { method: "POST", body: fd });
}
export const writeLog = () => api("/api/writes");

const trim = (s, n = 48) => (s.length > n ? s.slice(0, n - 1) + "…" : s);
