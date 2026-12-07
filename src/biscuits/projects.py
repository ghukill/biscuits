"""Project management (#3469): reading a project's settings and members.

The changes themselves (create, edit, add/remove members, roles) are in
writes.py, which is still the only code that sends anything but GET. Everything
here uses the signed-in person's own key, so OpenProject decides what they see
and may change. biscuits only hides controls it knows they can't use.
"""

import json

from . import client, writes

# Roles that OpenProject keeps for itself and never gives to a member.
_BUILTIN_ROLES = {"Non member", "Anonymous"}


def _id(link):
    return writes._id((link or {}).get("href"))


def roles(op):
    """The roles a member can be given, in OpenProject's order."""
    flt = json.dumps([{"grantable": {"operator": "=", "values": ["t"]}},
                      {"unit": {"operator": "=", "values": ["project"]}}])
    try:
        els = op.get_all("/roles", {"filters": flt})
    except client.OPError as e:
        if e.status == 401:
            raise
        els = op.get_all("/roles")  # a build without those filters
    return [{"id": r["id"], "name": r.get("name")} for r in els if r.get("name") not in _BUILTIN_ROLES]


def _roles_or_none(op):
    try:
        return roles(op)
    except client.OPError as e:
        if e.status == 401:
            raise
        return []  # can't see the roles: the page still shows, without role pickers


def _member(m):
    links = m.get("_links") or {}
    principal = links.get("principal") or {}
    href = principal.get("href") or ""
    kind = "Group" if "/groups/" in href else "PlaceholderUser" if "/placeholder_users/" in href else "User"
    return {
        "id": m.get("id"),
        "principal_id": _id(principal),
        "principal_type": kind,
        "name": principal.get("title") or "Someone",
        "roles": [{"id": _id(r), "name": r.get("title")} for r in links.get("roles") or []],
        "can_edit": "update" in links or "updateImmediately" in links,
    }


def settings(op, pid, me_id):
    """Everything the Project settings page shows."""
    p = op.get(f"/projects/{int(pid)}")
    links = p.get("_links") or {}
    try:
        members = [_member(m) for m in writes.memberships(op, pid)]
        members_error = None
    except writes.WriteError as e:
        if e.status == 401:
            raise client.OPError(str(e), status=401) from e
        members, members_error = [], "You can't see who's in this project."
    can_manage = client.capable(op, "memberships/create", f"p{int(pid)}", me_id)
    if can_manage is None:  # OpenProject couldn't say: go by what it shows on the members
        can_manage = any(m["can_edit"] for m in members) if members else "update" in links
    return {
        "project": {"id": p["id"], "name": p.get("name"), "identifier": p.get("identifier"),
                    "description": (p.get("description") or {}).get("raw") or "",
                    "active": p.get("active", True)},
        "can_edit": "update" in links or "updateImmediately" in links,
        "can_manage_members": bool(can_manage) and members_error is None,
        "members": sorted(members, key=lambda m: (m["principal_type"] != "User", (m["name"] or "").lower())),
        "members_error": members_error,
        "roles": _roles_or_none(op) if can_manage else [],
        "admin_role": writes.PROJECT_ADMIN_ROLE,
        "live": writes.writable(int(pid)),
    }


def candidates(op, pid):
    """People and groups this person can see who aren't in the project yet."""
    taken = {(m["principal_type"], m["principal_id"]) for m in map(_member, writes.memberships(op, pid))}
    out = []
    for u in op.get_all("/principals"):
        kind = u.get("_type") or "User"
        if kind not in ("User", "Group") or u.get("status") in ("locked", "deleted"):
            continue
        if (kind, u.get("id")) in taken:
            continue
        out.append({"id": u["id"], "type": kind, "name": u.get("name") or f"#{u['id']}"})
    return sorted(out, key=lambda u: (u["type"] != "User", u["name"].lower()))


def create(op, fields, me_id):
    """Create a project; its creator ends up as its Project admin.

    OpenProject itself makes a non-admin creator a member (with the role set under
    Administration → Projects), but not an OpenProject admin. So afterwards, if the
    creator isn't a Project admin there yet, they're added or given the role.
    Returns (create outcome, note about the creator's membership or None)."""
    out = writes.create_project(op, fields)
    res = out.get("result")
    if not (out["sent"] and isinstance(res, dict) and res.get("id") and me_id):
        return out, None
    pid = res["id"]
    try:
        admin = next((r["id"] for r in roles(op) if r["name"] == writes.PROJECT_ADMIN_ROLE), None)
        if admin is None:
            return out, f"There's no {writes.PROJECT_ADMIN_ROLE} role, so check your role in Project settings."
        mine = next((m for m in map(_member, writes.memberships(op, pid))
                     if m["principal_type"] == "User" and m["principal_id"] == me_id), None)
        if mine is None:
            writes.add_member(op, pid, me_id, "User", [admin])
        elif admin not in [r["id"] for r in mine["roles"]]:
            writes.set_member_roles(op, mine["id"], [r["id"] for r in mine["roles"]] + [admin])
    except (writes.WriteError, client.OPError) as e:
        if getattr(e, "status", None) == 401:
            raise
        return out, f"The project was created, but you couldn't be made its {writes.PROJECT_ADMIN_ROLE}: {e}"
    return out, None
