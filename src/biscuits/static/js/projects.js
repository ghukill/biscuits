// Project management (#3469): create a project, and each project's settings page
// (name, description, members and their roles). OpenProject decides what each
// person may do; these screens only hide what we know they can't.

import { $, esc, hue, avatar, ICON } from "./util.js";
import { S, getJSON, post, loadSnapshot, emit } from "./store.js";
import { go, href } from "./nav.js";
import { toast } from "./ui.js";

const MAX_IDENTIFIER = 100;

// "Lab Notes 2" -> "lab-notes-2". OpenProject's rule: a lower-case letter first,
// then lower-case letters, digits, - and _.
export function suggestIdentifier(name) {
  let s = String(name || "").toLowerCase().normalize("NFKD").replace(/[̀-ͯ]/g, "")
    .replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");
  if (s && !/^[a-z]/.test(s)) s = "p-" + s;
  return s.slice(0, MAX_IDENTIFIER).replace(/-+$/, "");
}

function head(title, sub, tools = "", h = 0) {
  return `<div class="vhead"><div class="vtitle"><span class="ptile-ic big" style="--h:${h}">${ICON.gear}</span><div><h1>${esc(title)}</h1><div class="muted">${sub}</div></div></div><div class="vtools">${tools}</div></div>`;
}

// After a project write, pick up the server's patched snapshot so the sidebar
// and project view show the change without a full refresh from OpenProject.
async function reloadProjects() {
  try { await loadSnapshot(); emit({ type: "reload" }); } catch (_) { /* the next refresh will have it */ }
}

const notSaved = (res) => `Not saved to OpenProject: ${res.reason || "preview"}.`;

// ============ New project ============
export function viewNewProject(el) {
  el.dataset.key = "projects-new";
  const openForAll = S.writes.mode === "live" && S.writes.all_projects;
  el.innerHTML = head("New project", "A blank project. You'll be its Project admin, and can add people next.", "", 30) + `
    <div class="vbody">
      ${S.snap.can_create_projects === false ? `<div class="p-banner warn">OpenProject says you can't create projects. Ask an OpenProject admin for the "Create project" permission.</div>` : ""}
      ${openForAll ? "" : `<div class="p-banner warn">biscuits isn't saving changes to every project, so a new project would only be a preview and wouldn't be created.</div>`}
      <form class="card admin-card admin-form proj-form" id="new-project">
        <label>Name <input name="name" maxlength="255" autocomplete="off" required></label>
        <label>Identifier <input name="identifier" maxlength="${MAX_IDENTIFIER}" autocomplete="off" autocapitalize="none" spellcheck="false" pattern="[a-z][a-z0-9_\\-]*" required>
          <span class="muted field-note">Used in OpenProject's web addresses. Lower-case letters, digits, - and _, starting with a letter. It can't be changed later from biscuits.</span></label>
        <label>Description <textarea name="description" rows="5" placeholder="What is this project for? (optional)"></textarea></label>
        <div class="admin-actions"><button class="btn sm primary" type="submit">Create project</button><a class="btn sm ghost" href="${href("/home")}" data-nav>Cancel</a></div>
      </form>
    </div>`;
  const form = $("#new-project", el);
  const { name, identifier } = form.elements;
  let touched = false;
  name.addEventListener("input", () => { if (!touched) identifier.value = suggestIdentifier(name.value); });
  identifier.addEventListener("input", () => { touched = identifier.value !== ""; });
  name.focus();
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = form.querySelector("button[type=submit]");
    btn.disabled = true;
    try {
      const f = Object.fromEntries(new FormData(form));
      const res = await post("/api/projects", f);
      if (!res.sent) { toast(notSaved(res), { kind: "error", ms: 8000 }); return; }
      await reloadProjects();
      if (res.note) toast(res.note, { kind: "error", ms: 10000 });
      else toast(`Created ${res.project.name}.`);
      go(`/project/${res.project.id}/settings`, { created: 1 });
    } catch (err) {
      toast(err.message, { kind: "error", ms: 9000 });
    } finally {
      btn.disabled = false;
    }
  });
}

// ============ Project settings ============
const roleNames = (m) => m.roles.map((r) => r.name).join(", ") || "No role";

function memberRow(m, d) {
  const editable = d.can_manage_members && d.live && d.roles.length > 0;
  return `<div class="member" data-member="${m.id}">
    <div class="member-main">${m.principal_type === "Group" ? `<span class="avatar sm grp" title="Group">${ICON.people}</span>` : avatar(m.name, "sm")}
      <b>${esc(m.name)}</b>${m.principal_type === "Group" ? `<span class="tag">group</span>` : ""}${m.principal_id === S.meId && m.principal_type === "User" ? `<span class="tag">you</span>` : ""}
      <span class="member-roles">${m.roles.map((r) => `<span class="pill ${r.name === d.admin_role ? "ok" : ""}">${esc(r.name)}</span>`).join("") || `<span class="muted">No role</span>`}</span>
      ${editable ? `<span class="member-acts"><button class="btn sm" type="button" data-act="roles">Change role</button><button class="btn sm ghost" type="button" data-act="remove">Remove</button></span>` : ""}
    </div>
    <div class="admin-slot"></div>
  </div>`;
}

function rolesForm(d, chosen, action) {
  return `<form class="admin-form" data-form="roles">
    <div class="role-picks">${d.roles.map((r) => `<label class="toggle"><input type="checkbox" name="role" value="${r.id}" ${chosen.includes(r.id) ? "checked" : ""}> ${esc(r.name)}</label>`).join("")}</div>
    <div class="admin-actions"><button class="btn sm primary" type="submit">${esc(action)}</button><button class="btn sm ghost" type="button" data-act="cancel">Cancel</button></div>
  </form>`;
}

export async function viewProjectSettings(el, pid, q) {
  el.dataset.key = `settings:${pid}`;
  const p = S.projects.get(pid);
  const backTo = `<a class="btn sm" href="${href(`/project/${pid}`)}" data-nav>${ICON.list} Back to the project</a>`;
  el.innerHTML = head(p ? p.name : "Project settings", "Project settings", backTo, p ? hue(p.name) : 0) + `<div class="vbody" id="psettings"><div class="tl-empty shimmer">Loading the project's settings…</div></div>`;
  const box = $("#psettings", el);
  let d;

  const load = async () => {
    d = await getJSON(`/api/project/${pid}/settings`);
    paint();
  };

  function paint() {
    const pr = d.project;
    const editDetails = d.can_edit && d.live;
    const manage = d.can_manage_members && d.live && d.roles.length > 0;
    box.innerHTML = `
      ${q.get("created") ? `<div class="p-banner">${ICON.check} <b>${esc(pr.name)}</b> is ready. Add the people who'll work in it below.</div>` : ""}
      ${!d.live ? `<div class="p-banner warn">biscuits isn't saving changes to this project, so its settings are read-only here.</div>` : ""}
      <section class="card admin-card">
        <h2>Details</h2>
        <form class="admin-form proj-form" id="pdetails">
          <label>Name <input name="name" maxlength="255" value="${esc(pr.name)}" ${editDetails ? "" : "disabled"} required></label>
          <label>Identifier <input value="${esc(pr.identifier || "")}" disabled><span class="muted field-note">Set when the project was made. Change it in OpenProject if you really need to.</span></label>
          <label>Description <textarea name="description" rows="5" ${editDetails ? "" : "disabled"}>${esc(pr.description)}</textarea></label>
          ${editDetails ? `<div class="admin-actions"><button class="btn sm primary" type="submit">Save details</button></div>`
            : d.can_edit ? "" : `<p class="muted card-note">You can't edit this project's details. That takes the "Edit project" permission in OpenProject.</p>`}
        </form>
      </section>
      <section class="card admin-card">
        <div class="admin-user-head"><h2>Members</h2><span class="gcount">${d.members.length}</span>
          ${manage ? `<button class="btn sm primary admin-seen" type="button" data-act="add">${ICON.plus} Add member</button>` : ""}</div>
        <div class="admin-slot" id="add-slot"></div>
        ${d.members_error ? `<p class="muted">${esc(d.members_error)}</p>` : ""}
        <div class="members">${d.members.map((m) => memberRow(m, d)).join("") || (d.members_error ? "" : `<p class="muted">No one is in this project yet.</p>`)}</div>
        ${d.can_manage_members ? `<p class="muted card-note">A project always keeps at least one ${esc(d.admin_role)}. Removing someone doesn't change their tasks; they just can't see this project any more.</p>`
          : `<p class="muted card-note">You can't change who's in this project. That takes the "Manage members" permission in OpenProject.</p>`}
      </section>`;
  }

  const find = (id) => d.members.find((m) => m.id === +id);
  const run = async (fn) => { try { await fn(); } catch (err) { toast(err.message, { kind: "error", ms: 9000 }); } };

  box.addEventListener("submit", async (e) => {
    e.preventDefault();
    const form = e.target;
    if (form.id === "pdetails") {
      const changes = {};
      if (form.elements.name.value.trim() !== d.project.name) changes.name = form.elements.name.value;
      if (form.elements.description.value !== d.project.description) changes.description = form.elements.description.value;
      if (!Object.keys(changes).length) { toast("Nothing has changed."); return; }
      return run(async () => {
        const res = await post(`/api/project/${pid}`, { changes });
        if (!res.sent) return toast(notSaved(res), { kind: "error", ms: 8000 });
        await reloadProjects();
        await load();
        $(".vtitle h1", el).textContent = d.project.name;
        toast("Details saved.");
      });
    }
    if (form.dataset.form === "add") {
      const f = new FormData(form);
      const [type, id] = String(f.get("who") || "").split(":");
      const role = +f.get("role");
      if (!id || !role) return toast("Choose someone and a role.", { kind: "error" });
      return run(async () => {
        const res = await post(`/api/project/${pid}/members`, { principal_id: +id, principal_type: type, role_ids: [role], notify: f.get("notify") === "on" });
        if (!res.sent) return toast(notSaved(res), { kind: "error", ms: 8000 });
        await load();
        toast("Added to the project.");
      });
    }
    if (form.dataset.form === "roles") {
      const m = find(form.closest("[data-member]").dataset.member);
      const ids = [...form.querySelectorAll("input[name=role]:checked")].map((i) => +i.value);
      if (!ids.length) return toast("Pick at least one role. To take someone out, use Remove.", { kind: "error" });
      return run(async () => {
        const res = await post(`/api/membership/${m.id}`, { role_ids: ids });
        if (!res.sent) return toast(notSaved(res), { kind: "error", ms: 8000 });
        await load();
        toast(`${m.name}'s role changed.`);
      });
    }
  });

  box.addEventListener("click", async (e) => {
    const b = e.target.closest("[data-act]");
    if (!b) return;
    const act = b.dataset.act;
    if (act === "cancel") { b.closest(".admin-slot").innerHTML = ""; return; }
    if (act === "add") {
      const slot = $("#add-slot", box);
      if (slot.innerHTML) { slot.innerHTML = ""; return; }
      slot.innerHTML = `<div class="muted">Loading people…</div>`;
      return run(async () => {
        const { people } = await getJSON(`/api/project/${pid}/candidates`);
        const deflt = (d.roles.find((r) => r.name === "Member") || d.roles[0] || {}).id;
        slot.innerHTML = people.length ? `<form class="admin-form" data-form="add">
          <label>Person <select name="who" required><option value="">Choose…</option>${people.map((u) => `<option value="${esc(u.type)}:${u.id}">${esc(u.name)}${u.type === "Group" ? " (group)" : ""}</option>`).join("")}</select></label>
          <label>Role <select name="role" required>${d.roles.map((r) => `<option value="${r.id}" ${r.id === deflt ? "selected" : ""}>${esc(r.name)}</option>`).join("")}</select></label>
          <label class="toggle"><input type="checkbox" name="notify"> Email them that they've been added</label>
          <div class="admin-actions"><button class="btn sm primary" type="submit">Add to project</button><button class="btn sm ghost" type="button" data-act="cancel">Cancel</button></div>
        </form>` : `<p class="muted">Everyone you can see in OpenProject is already in this project. Someone new needs an OpenProject account first: ask a biscuits admin.</p>`;
      });
    }
    const m = b.closest("[data-member]") && find(b.closest("[data-member]").dataset.member);
    if (!m) return;
    const slot = $(".admin-slot", b.closest("[data-member]"));
    if (act === "roles") { slot.innerHTML = rolesForm(d, m.roles.map((r) => r.id), "Save role"); return; }
    if (act === "remove") {
      const self = m.principal_type === "User" && m.principal_id === S.meId;
      slot.innerHTML = `<div class="admin-form"><p>Remove <b>${esc(m.name)}</b> (${esc(roleNames(m))}) from <b>${esc(d.project.name)}</b>?
        Their tasks stay as they are, but they won't see this project any more.${self ? ` <b>That's you:</b> you may lose access to this project.` : ""}</p>
        <div class="admin-actions"><button class="btn sm danger" type="button" data-act="remove-go">Remove</button><button class="btn sm ghost" type="button" data-act="cancel">Cancel</button></div></div>`;
      slot.querySelector("[data-act=cancel]").focus();
      return;
    }
    if (act === "remove-go") {
      return run(async () => {
        const res = await post(`/api/membership/${m.id}/remove`, {});
        if (!res.sent) return toast(notSaved(res), { kind: "error", ms: 8000 });
        await load();
        toast(`${m.name} is no longer in the project.`);
      });
    }
  });

  try { await load(); } catch (e) { box.innerHTML = `<div class="error-box">${esc(e.message)}</div>`; }
}

