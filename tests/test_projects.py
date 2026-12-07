"""Project management (#3469): create and edit projects, and manage their members.
Against the stub OpenProject; nothing touches a real server."""

import pytest

from biscuits import client, snapshot, writes
from conftest import ADMIN_TOKEN, H, USER_KEY, membership


# ---------- creating a project ----------

def test_creating_a_project_sends_a_private_blank_project(write_config, op, conn):
    write_config("live", '"*"')
    out = writes.create_project(conn, {"name": "  Lab   notes ", "identifier": "lab-notes", "description": "Hi"})
    assert out["sent"] is True
    assert op.writes == [("POST", "/api/v3/projects",
                          {"name": "Lab notes", "identifier": "lab-notes", "public": False,
                           "description": {"raw": "Hi"}})]
    assert writes.recent(1)[0]["op"] == "create-project"


def test_a_new_project_needs_writes_on_for_every_project(write_config, op, conn):
    write_config("live", "[1, 56]")
    out = writes.create_project(conn, {"name": "X", "identifier": "x"})
    assert out["sent"] is False and "every project" in out["reason"]
    write_config("preview", '"*"')
    assert writes.create_project(conn, {"name": "X", "identifier": "x"})["reason"] == "preview mode"
    assert op.writes == []
    assert [e["sent"] for e in writes.recent(2)] == [False, False]  # both still logged


@pytest.mark.parametrize("ident", ["", "Lab", "1lab", "lab notes", "lab/notes", "l" * 101, "läb"])
def test_identifiers_follow_openprojects_rules(write_config, op, conn, ident):
    write_config("live", '"*"')
    with pytest.raises(writes.WriteError):
        writes.create_project(conn, {"name": "X", "identifier": ident})
    assert op.writes == []


def test_a_project_needs_a_name(write_config, op, conn):
    write_config("live", '"*"')
    with pytest.raises(writes.WriteError, match="name"):
        writes.create_project(conn, {"name": "   ", "identifier": "x"})


def test_a_blank_description_isnt_sent(write_config, op, conn):
    write_config("live", '"*"')
    writes.create_project(conn, {"name": "X", "identifier": "x", "description": "  "})
    assert "description" not in op.writes[0][2]


def test_the_creator_is_made_project_admin(write_config, op, web_as):
    write_config("live", '"*"')
    web = web_as()  # Pat, OP user 7: OpenProject doesn't add an admin creator itself
    web.get("/api/snapshot")
    res = web.post("/api/projects", json={"name": "Lab notes", "identifier": "lab-notes"}, headers=H).get_json()
    assert res["ok"] and res["sent"] and res["note"] is None
    assert res["project"] == {"id": 60, "name": "Lab notes", "identifier": "lab-notes", "active": True, "can_manage": True}
    method, path, body = op.writes[1]
    assert (method, path) == ("POST", "/api/v3/memberships")
    assert body["_links"]["project"]["href"] == "/api/v3/projects/60"
    assert body["_links"]["principal"]["href"] == "/api/v3/users/7"
    assert body["_links"]["roles"] == [{"href": "/api/v3/roles/5"}]
    assert body["_meta"] == {"sendNotification": False}
    # The new project is in the creator's snapshot straight away.
    snap = web.get("/api/snapshot").get_json()["data"]
    assert 60 in [p["id"] for p in snap["projects"]]


def test_a_creator_openproject_already_added_isnt_added_twice(write_config, op, web_as):
    write_config("live", '"*"')
    op.memberships[1] = membership(1, 60, 7, "Pat", [5])
    web = web_as()
    assert web.post("/api/projects", json={"name": "X", "identifier": "x"}, headers=H).get_json()["sent"]
    assert [w[:2] for w in op.writes] == [("POST", "/api/v3/projects")]


def test_a_creator_added_without_admin_gets_the_role_too(write_config, op, web_as):
    write_config("live", '"*"')
    op.memberships[1] = membership(1, 60, 7, "Pat", [3])
    web = web_as()
    web.post("/api/projects", json={"name": "X", "identifier": "x"}, headers=H)
    assert op.writes[1][:2] == ("PATCH", "/api/v3/memberships/1")
    assert op.writes[1][2]["_links"]["roles"] == [{"href": "/api/v3/roles/3"}, {"href": "/api/v3/roles/5"}]


def test_a_refused_project_is_a_json_error(write_config, op, web_as):
    write_config("live", '"*"')
    op.deny_writes = 422
    web = web_as()
    r = web.post("/api/projects", json={"name": "X", "identifier": "x"}, headers=H)
    assert r.status_code == 422 and r.get_json()["ok"] is False


def test_creating_a_project_needs_the_csrf_header(write_config, op, web_as):
    write_config("live", '"*"')
    web = web_as()
    assert web.post("/api/projects", json={"name": "X", "identifier": "x"}).status_code in (400, 403)
    assert op.writes == []


# ---------- editing a project ----------

def test_editing_name_and_description_is_a_gated_patch(write_config, op, conn):
    write_config("live", "[1]")
    out = writes.update_project(conn, 1, {"name": "New name", "description": "About"})
    assert out["sent"] is True
    assert op.writes == [("PATCH", "/api/v3/projects/1", {"name": "New name", "description": {"raw": "About"}})]
    entry = writes.recent(1)[0]
    assert (entry["op"], entry["name_before"], entry["projects"]) == ("update-project", "P", [1])
    assert writes.update_project(conn, 2, {"name": "x"})["sent"] is False  # project 2 isn't allow-listed


@pytest.mark.parametrize("changes", [{}, {"identifier": "new"}, {"public": True}, {"name": ""}])
def test_only_name_and_description_can_be_edited(write_config, op, conn, changes):
    write_config("live", '"*"')
    with pytest.raises(writes.WriteError):
        writes.update_project(conn, 1, changes)
    assert op.writes == []


def test_editing_a_project_updates_the_snapshot(write_config, op, web_as):
    write_config("live", '"*"')
    web = web_as()
    web.get("/api/snapshot")
    res = web.post("/api/project/1", json={"changes": {"name": "Renamed"}}, headers=H).get_json()
    assert res["project"]["name"] == "Renamed"
    assert [p["name"] for p in web.get("/api/snapshot").get_json()["data"]["projects"]] == ["Renamed"]


# ---------- members ----------

def test_adding_a_member(write_config, op, conn):
    write_config("live", "[1]")
    out = writes.add_member(conn, 1, 11, "User", [3], notify=True)
    assert out["sent"] is True
    body = op.writes[0][2]
    assert body["_links"]["principal"]["href"] == "/api/v3/users/11"
    assert body["_links"]["roles"] == [{"href": "/api/v3/roles/3"}]
    assert body["_meta"] == {"sendNotification": True}
    assert writes.add_member(conn, 2, 11, "User", [3])["sent"] is False  # gated by project


def test_a_group_is_added_as_a_group(write_config, op, conn):
    write_config("live", '"*"')
    writes.add_member(conn, 1, 90, "Group", [3])
    assert op.writes[0][2]["_links"]["principal"]["href"] == "/api/v3/groups/90"


@pytest.mark.parametrize("args", [(None, "User", [3]), (11, "Robot", [3]), (11, "User", []),
                                  (11, "User", ["3"]), (11, "User", None)])
def test_adding_needs_someone_and_a_role(write_config, op, conn, args):
    write_config("live", '"*"')
    with pytest.raises(writes.WriteError):
        writes.add_member(conn, 1, *args)
    assert op.writes == []


def test_changing_roles(write_config, op, conn):
    write_config("live", '"*"')
    op.memberships[1] = membership(1, 1, 11, "Robin", [3])
    writes.set_member_roles(conn, 1, [3, 5])
    assert op.writes == [("PATCH", "/api/v3/memberships/1",
                          {"_links": {"roles": [{"href": "/api/v3/roles/3"}, {"href": "/api/v3/roles/5"}]},
                           "_meta": {"sendNotification": False}})]
    assert writes.recent(1)[0]["principal"] == "Robin"


def test_role_changes_are_gated_by_the_memberships_project(write_config, op, conn):
    write_config("live", "[2]")
    op.memberships[1] = membership(1, 1, 11, "Robin", [3])
    assert writes.set_member_roles(conn, 1, [5])["sent"] is False
    assert writes.remove_member(conn, 1)["sent"] is False
    assert op.writes == []


def test_removing_a_member_is_a_bare_delete(write_config, op, conn):
    write_config("live", '"*"')
    op.memberships[1] = membership(1, 1, 11, "Robin", [3])
    out = writes.remove_member(conn, 1)
    assert out["sent"] is True
    assert op.writes == [("DELETE", "/api/v3/memberships/1", None)]
    entry = writes.recent(1)[0]
    assert (entry["op"], entry["membership"], entry["principal"]) == ("remove-member", 1, "Robin")


def test_the_last_project_admin_cant_be_removed_or_demoted(write_config, op, conn):
    write_config("live", '"*"')
    op.memberships[1] = membership(1, 1, 7, "Pat", [5])
    op.memberships[2] = membership(2, 1, 11, "Robin", [3])
    op.memberships[3] = membership(3, 2, 12, "Admin elsewhere", [5])  # another project's admin doesn't count
    with pytest.raises(writes.WriteError, match="at least one Project admin") as e:
        writes.remove_member(conn, 1)
    assert e.value.status == 409
    with pytest.raises(writes.WriteError, match="at least one Project admin"):
        writes.set_member_roles(conn, 1, [3])
    assert op.writes == []
    writes.set_member_roles(conn, 1, [3, 5])  # keeping the role is fine
    writes.remove_member(conn, 2)             # so is removing someone else
    assert [w[0] for w in op.writes] == ["PATCH", "DELETE"]


def test_with_two_admins_either_can_go(write_config, op, conn):
    write_config("live", '"*"')
    op.memberships[1] = membership(1, 1, 7, "Pat", [5])
    op.memberships[2] = membership(2, 1, 11, "Robin", [5, 3])
    writes.set_member_roles(conn, 2, [3])
    writes.remove_member(conn, 1)
    assert [w[0] for w in op.writes] == ["PATCH", "DELETE"]


def test_a_membership_openproject_wont_show_is_an_error(write_config, op, conn):
    write_config("live", '"*"')
    with pytest.raises(writes.WriteError) as e:
        writes.remove_member(conn, 999)
    assert e.value.status == 404
    assert op.writes == []


def test_member_routes(write_config, op, web_as):
    write_config("live", '"*"')
    op.memberships[1] = membership(1, 1, 7, "Pat", [5])
    op.memberships[2] = membership(2, 1, 11, "Robin", [3])
    web = web_as()
    r = web.post("/api/project/1/members", json={"principal_id": 90, "principal_type": "Group", "role_ids": [3]}, headers=H)
    assert r.get_json()["sent"] is True
    assert web.post("/api/membership/2", json={"role_ids": [5]}, headers=H).get_json()["sent"] is True
    assert web.post("/api/membership/2/remove", json={}, headers=H).get_json()["sent"] is True
    r = web.post("/api/membership/1/remove", json={}, headers=H)
    assert r.status_code == 409 and "Project admin" in r.get_json()["error"]
    assert [w[:2] for w in op.writes] == [("POST", "/api/v3/memberships"), ("PATCH", "/api/v3/memberships/2"),
                                          ("DELETE", "/api/v3/memberships/2")]


# ---------- the settings page ----------

def test_settings_lists_members_roles_and_permissions(write_config, op, web_as):
    write_config("live", '"*"')
    op.project_links = {"update": {"href": "x"}}
    op.capabilities[("memberships/create", "p1")] = True
    op.memberships[1] = membership(1, 1, 7, "Pat", [5])
    op.memberships[2] = membership(2, 1, 11, "Robin", [3])
    d = web_as().get("/api/project/1/settings").get_json()
    assert d["can_edit"] is True and d["can_manage_members"] is True and d["live"] is True
    assert [(m["name"], [r["name"] for r in m["roles"]]) for m in d["members"]] == [("Pat", ["Project admin"]), ("Robin", ["Member"])]
    assert [r["name"] for r in d["roles"]] == ["Member", "Project admin"]  # built-in roles left out
    assert d["admin_role"] == "Project admin"


def test_settings_say_when_openproject_refuses(write_config, op, web_as):
    write_config("live", '"*"')
    op.capabilities[("memberships/create", "p1")] = False
    op.memberships[1] = membership(1, 1, 7, "Pat", [5])
    d = web_as().get("/api/project/1/settings").get_json()
    assert d["can_edit"] is False and d["can_manage_members"] is False and d["roles"] == []


def test_without_capabilities_the_members_links_decide(write_config, op, web_as):
    write_config("live", '"*"')  # the stub has no capabilities, like an older build
    op.memberships[1] = membership(1, 1, 7, "Pat", [5], editable=False)
    web = web_as()
    assert web.get("/api/project/1/settings").get_json()["can_manage_members"] is False
    op.memberships[1] = membership(1, 1, 7, "Pat", [5])
    assert web.get("/api/project/1/settings").get_json()["can_manage_members"] is True


def test_roles_without_filters_on_an_older_build(write_config, op, conn):
    write_config("live", '"*"')
    from biscuits import projects
    op.role_filters_ok = False
    assert [r["name"] for r in projects.roles(conn)] == ["Member", "Project admin"]


def test_settings_preview_project_is_read_only(write_config, op, web_as):
    write_config("live", "[2]")
    op.memberships[1] = membership(1, 1, 7, "Pat", [5])
    assert web_as().get("/api/project/1/settings").get_json()["live"] is False


def test_candidates_leave_out_members_and_locked_people(write_config, op, web_as):
    write_config("live", '"*"')
    op.memberships[1] = membership(1, 1, 7, "Pat", [5])
    people = web_as().get("/api/project/1/candidates").get_json()["people"]
    assert people == [{"id": 11, "type": "User", "name": "Robin"}, {"id": 90, "type": "Group", "name": "A group"}]


# ---------- who's asking ----------

def test_capability_answers(op, conn, write_config):
    write_config()
    op.capabilities[("projects/create", "g")] = True
    assert client.capable(conn, "projects/create", "g", 7) is True
    op.capabilities[("projects/create", "g")] = False
    assert client.capable(conn, "projects/create", "g", 7) is False
    assert client.capable(conn, "memberships/create", "p1", 7) is None  # OpenProject can't say
    assert client.capable(conn, "projects/create", "g", None) is None


def test_snapshot_says_whether_this_person_can_create_projects(write_config, op, web_as):
    write_config("live", '"*"')
    op.capabilities[("projects/create", "g")] = False
    assert web_as().get("/api/snapshot").get_json()["data"]["can_create_projects"] is False


def test_project_management_never_uses_the_admin_token(write_config, op, web_as):
    write_config("live", '"*"')
    op.memberships[1] = membership(1, 1, 7, "Pat", [5])
    op.memberships[2] = membership(2, 1, 11, "Robin", [3])
    web = web_as()
    web.get("/api/project/1/settings")
    web.get("/api/project/1/candidates")
    web.post("/api/projects", json={"name": "X", "identifier": "x"}, headers=H)
    web.post("/api/project/1", json={"changes": {"name": "Y"}}, headers=H)
    web.post("/api/membership/2", json={"role_ids": [5]}, headers=H)
    web.post("/api/membership/2/remove", json={}, headers=H)
    for prefix in ("/projects", "/memberships", "/roles", "/principals", "/capabilities"):
        assert op.keys_used_for(prefix) <= {USER_KEY}, prefix
    assert ADMIN_TOKEN not in {key for _, _, key in op.requests}


def test_mcp_has_no_project_or_member_tools():
    from biscuits import mcp_schema
    names = " ".join(t["name"] for t in mcp_schema.TOOLS)
    assert "member" not in names and "create_project" not in names
