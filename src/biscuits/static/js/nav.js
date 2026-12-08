// Tiny history-API router. Paths live under the blueprint prefix
// (data-base on <body>); ?task=<id> opens the detail pane on any view, and
// /task/<id> shows a task as a page of its own (#3467).

const BASE = document.body.dataset.base;
let handler = () => {};
export const setHandler = (fn) => { handler = fn; };

export function route() {
  const path = location.pathname.slice(BASE.length).replace(/\/+$/, "") || "/home";
  const q = new URLSearchParams(location.search);
  let m;
  if ((m = path.match(/^\/task\/(\d+)$/))) return { name: "task", id: +m[1], q };
  if ((m = path.match(/^\/project\/(\d+)$/))) return { name: "project", id: +m[1], q };
  if ((m = path.match(/^\/project\/(\d+)\/settings$/))) return { name: "settings", id: +m[1], q };
  if (path === "/projects/new") return { name: "newproject", q };
  if ((m = path.match(/^\/people\/(\d+)$/))) return { name: "people", id: +m[1], q };
  const name = path.slice(1) || "home";
  return { name: ["home", "my", "all", "search", "log", "archived", "admin", "account", "bulk"].includes(name) ? name : "home", q };
}

// The task shown as a page, if this is a task page.
export const taskPage = () => +(location.pathname.slice(BASE.length).match(/^\/task\/(\d+)\/?$/) || [])[1] || null;
export const currentTask = () => taskPage() || +new URLSearchParams(location.search).get("task") || null;

// Where a task page goes back to: the view it was opened from, kept in the
// history entry (so it survives a reload), else null.
const pageFrom = () => (history.state && history.state.from) || null;
const stripTask = (url) => {
  const u = new URL(url, location.origin);
  u.searchParams.delete("task");
  return u.pathname + u.search;
};

// Open a task as a page. From a view, remember that view to come back to.
export function openPage(id) {
  const from = taskPage() ? pageFrom() : stripTask(location.href);
  history.pushState({ from }, "", href(`/task/${id}`));
  handler({});
}

// Back from a task page to the view it came from, or to its project; with
// keepOpen, that view opens with the task in the side pane.
export function leavePage({ project = null, keepOpen = false, replace = false } = {}) {
  const id = taskPage();
  const back = pageFrom() || (project ? href(`/project/${project}`) : href("/home"));
  const u = new URL(back, location.origin);
  if (keepOpen && id) u.searchParams.set("task", id);
  (replace ? history.replaceState : history.pushState).call(history, {}, "", u.pathname + u.search);
  handler({});
}

export function href(path, params = {}) {
  const q = new URLSearchParams(params);
  for (const [k, v] of [...q]) if (v == null || v === "") q.delete(k);
  const s = q.toString();
  return BASE + path + (s ? "?" + s : "");
}

export function openTask(id, { replace = false } = {}) {
  if (taskPage()) {
    // On a task page, another task opens as a page too, and closing goes back.
    if (!id) return leavePage({ project: pageProject(), replace });
    (replace ? history.replaceState : history.pushState).call(history, { from: pageFrom() }, "", href(`/task/${id}`));
    return handler({});
  }
  const q = new URLSearchParams(location.search);
  if (id) q.set("task", id); else q.delete("task");
  const url = location.pathname + (q.toString() ? "?" + q : "");
  (replace || (!!id && !!currentTask()) ? history.replaceState : history.pushState).call(history, {}, "", url);
  handler({ paneOnly: true });
}
export const closeTask = () => openTask(null);

// Set by main.js: the project of the task on the page, for going back to it.
let pageProject = () => null;
export const setPageProject = (fn) => { pageProject = fn; };

export function go(path, params = {}, { keepTask = false } = {}) {
  if (keepTask && currentTask()) params.task = currentTask();
  history.pushState({}, "", href(path, params));
  handler({});
}

export function setParam(k, v) {
  const q = new URLSearchParams(location.search);
  if (v == null || v === "") q.delete(k); else q.set(k, v);
  history.replaceState({}, "", location.pathname + (q.toString() ? "?" + q : ""));
}

window.addEventListener("popstate", () => handler({}));
document.addEventListener("click", (e) => {
  const a = e.target.closest("a[data-nav]");
  if (!a || e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
  e.preventDefault();
  history.pushState({}, "", a.getAttribute("href"));
  handler({});
});
