"""Tests run against a stub OpenProject; nothing touches a real server."""

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from cryptography.fernet import Fernet

from biscuits import accounts, client, config, db, opadmin, snapshot
from biscuits.app import create_app

ADMIN_TOKEN = "secret-key-value"
USER_KEY = "user-key-value"
SECRET_KEY = "s" * 48
ENCRYPTION_KEY = Fernet.generate_key().decode()
PASSWORD = "correct horse battery"
H = {"X-Biscuits": "1"}


def wp(id=1, project=1, subject="A task", links=None):
    return {
        "_type": "WorkPackage", "id": id, "subject": subject, "lockVersion": 3,
        "createdAt": "2026-11-02T14:30:00Z",
        "_links": {
            "project": {"href": f"/api/v3/projects/{project}", "title": "P"},
            "status": {"href": "/api/v3/statuses/1", "title": "New"},
            "priority": {"href": "/api/v3/priorities/1", "title": "Normal"},
            "type": {"href": "/api/v3/types/1", "title": "Task"},
            "author": {"href": "/api/v3/users/9", "title": "Cass Creator"},
            **(links or {}),
        },
    }


def attachment(id=5, name="shot.png", ctype="image/png", size=4):
    return {"_type": "Attachment", "id": id, "fileName": name, "fileSize": size, "contentType": ctype,
            "createdAt": "2026-11-07T10:00:00Z",
            "_links": {"author": {"href": "/api/v3/users/7", "title": "Pat"},
                       "downloadLocation": {"href": f"/api/v3/attachments/{id}/content"}}}


def membership(id, project, user, name, role_ids, role_names=None, editable=True):
    names = role_names or {3: "Member", 5: "Project admin"}
    return {"_type": "Membership", "id": id,
            "_links": {"project": {"href": f"/api/v3/projects/{project}", "title": "P"},
                       "principal": {"href": f"/api/v3/users/{user}", "title": name},
                       "roles": [{"href": f"/api/v3/roles/{r}", "title": names.get(r)} for r in role_ids],
                       **({"update": {"href": f"/api/v3/memberships/{id}/form"}} if editable else {})}}


def collection(*els):
    return {"total": len(els), "_embedded": {"elements": list(els)}}


class StubOP:
    """Records every request, with the key it used, and answers the GETs biscuits makes.

    By default any key is user #7 "Pat", an admin who can see everything. Fill in
    .people to have only those keys work, each as its own non-admin user with its
    own visible work packages, like a real instance.
    """

    def __init__(self):
        self.requests = []       # (method, path, key)
        self.writes = []         # (method, path, body)
        self.people = {}         # key -> {"id", "name", "wps": [ids], "admin": bool}
        self.deny_writes = None  # an HTTP status to answer writes with
        self.activities = []
        self.project_links = {}
        self.extra_wps = []      # more elements for the /work_packages list
        self.wp_links = {}       # extra _links on a single work package (e.g. addAttachment)
        self.wp_description = None
        self.attachments = {}    # id -> (metadata, bytes); listed on every work package
        self.uploads = []        # (path, raw multipart body, content type)
        self.redirect_content = None  # send /content requests here instead
        # Project management (#3469)
        self.capabilities = {}   # (action, context) -> True/False; anything else: /capabilities is a 404
        self.roles = [{"id": 3, "name": "Member"}, {"id": 5, "name": "Project admin"},
                      {"id": 1, "name": "Non member"}]
        self.memberships = {}    # id -> membership element (see membership())
        self.role_filters_ok = True  # False: /roles refuses filters, like an older build
        # Syncing (#3473)
        self.hidden_wps = set()  # of work packages 1 and 2, the ones left out of the list
        self.updated_wps = []    # what a quick sync's updatedAt filter finds
        self.updated_filters = []  # the updatedAt filters asked for
        self.refuse_updated = False  # True: answer the updatedAt filter with a 400
        self.wp_sorts = []       # the sortBy of each /work_packages page asked for
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def _send(self, payload, status=200):
                body = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _query(self, name):
                from urllib.parse import parse_qs, urlsplit
                return (parse_qs(urlsplit(self.path).query).get(name) or [""])[0]

            def _key(self):
                raw = (self.headers.get("Authorization") or "").removeprefix("Basic ")
                return base64.b64decode(raw).decode().removeprefix("apikey:")

            def _person(self):
                """(known, person). person is None for the default admin Pat."""
                if not stub.people:
                    return True, None
                who = stub.people.get(self._key())
                return who is not None, who

            def do_GET(self):
                path = self.path.split("?")[0].removeprefix("/api/v3")
                stub.requests.append(("GET", path, self._key()))
                known, who = self._person()
                if not known:
                    return self._send({"message": "unauthorized"}, 401)
                sees = (lambda n: n in who["wps"]) if who else (lambda n: True)
                admin = who is None or who.get("admin")
                if path == "/work_packages":
                    flt = self._query("filters")
                    stub.wp_sorts.append(self._query("sortBy"))
                    if "updatedAt" in flt:
                        stub.updated_filters.append(json.loads(flt))
                        if stub.refuse_updated:
                            return self._send({"message": "bad filter"}, 400)
                        els = list(stub.updated_wps)
                    else:
                        els = [wp(n, n) for n in (1, 2) if sees(n) and n not in stub.hidden_wps] + stub.extra_wps
                    size = int(self._query("pageSize") or 0) or max(len(els), 1)
                    page = int(self._query("offset") or 1)
                    return self._send({"total": len(els),
                                       "_embedded": {"elements": els[(page - 1) * size:page * size]}})
                if path.startswith("/work_packages/"):
                    n = int(path.split("/")[2])
                    if not sees(n):
                        return self._send({"message": "not found"}, 404)
                    if path.endswith("/activities"):
                        return self._send(collection(*stub.activities))
                    if path.endswith("/attachments"):
                        return self._send(collection(*[m for m, _ in stub.attachments.values()]))
                    e = wp(n, project=n, links=stub.wp_links)  # WP n lives in project n
                    if stub.wp_description:
                        e["description"] = stub.wp_description
                    return self._send(e)
                if path.startswith("/attachments/"):
                    n = int(path.split("/")[2])
                    if n not in stub.attachments:
                        return self._send({"message": "not found"}, 404)
                    meta, data = stub.attachments[n]
                    if not path.endswith("/content"):
                        return self._send(meta)
                    if stub.redirect_content:
                        self.send_response(302)
                        self.send_header("Location", stub.redirect_content)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", meta["contentType"])
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    return self.wfile.write(data)
                if path == "/projects":
                    return self._send(collection({"id": 1, "name": "P", "active": True}))
                if path == "/capabilities":
                    flt = {k: v["values"][0] for f in json.loads(self._query("filters")) for k, v in f.items()}
                    key = (flt.get("action"), flt.get("context"))
                    if key not in stub.capabilities:
                        return self._send({"message": "not found"}, 404)
                    return self._send({"total": int(stub.capabilities[key]), "_embedded": {"elements": []}})
                if path == "/roles":
                    if self._query("filters") and not stub.role_filters_ok:
                        return self._send({"message": "bad filter"}, 400)
                    return self._send(collection(*stub.roles))
                if path == "/memberships":
                    flt = json.loads(self._query("filters") or "[]")
                    pid = int(flt[0]["project"]["values"][0]) if flt else None
                    return self._send(collection(*[m for m in stub.memberships.values()
                                                   if pid is None or m["_links"]["project"]["href"].endswith(f"/{pid}")]))
                if path.startswith("/memberships/"):
                    m = stub.memberships.get(int(path.split("/")[2]))
                    return self._send(m) if m else self._send({"message": "not found"}, 404)
                if path.startswith("/projects/") and path.endswith("/work_packages"):
                    return self._send(collection(*[wp(n, n) for n in (1, 2) if sees(n)]))
                if path.startswith("/projects/") and path.endswith("/available_assignees"):
                    return self._send(collection({"_type": "User", "id": 7, "name": "Pat"}))
                if path.startswith("/projects/"):
                    return self._send({"id": 1, "name": "P", "_links": stub.project_links})
                if path == "/statuses":
                    return self._send(collection({"id": 1, "name": "New"}))
                if path == "/priorities":
                    return self._send(collection({"id": 1, "name": "Normal"}))
                if path == "/types":
                    return self._send(collection({"id": 1, "name": "Task"}, {"id": 3, "name": "Summary task"}))
                if path == "/users":
                    if not admin:
                        return self._send({"message": "forbidden"}, 403)
                    return self._send(collection({"_type": "User", "id": 7, "name": "Pat"},
                                                 {"_type": "User", "id": 8, "name": "Old Author"}))
                if path == "/principals":
                    if who:
                        return self._send(collection({"_type": "User", "id": who["id"], "name": who["name"]},
                                                     {"_type": "Group", "id": 90, "name": "A group"}))
                    return self._send(collection({"_type": "User", "id": 7, "name": "Pat"},
                                                 {"_type": "Group", "id": 90, "name": "A group"},
                                                 {"_type": "User", "id": 8, "name": "Old Author", "status": "locked"},
                                                 {"_type": "User", "id": 11, "name": "Robin"}))
                if path == "/users/me":
                    if who:
                        return self._send({"id": who["id"], "name": who["name"], "admin": bool(who.get("admin"))})
                    return self._send({"id": 7, "name": "Pat", "admin": True})
                self._send({"message": "nope"}, 404)

            def _write(self):
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n)
                ctype = self.headers.get("Content-Type") or ""
                multipart = ctype.startswith("multipart/form-data")
                body = {"_multipart": len(raw)} if multipart else (json.loads(raw) if raw else None)
                stub.requests.append((self.command, self.path.removeprefix("/api/v3"), self._key()))
                known, _ = self._person()
                if not known:
                    return self._send({"message": "unauthorized"}, 401)
                if stub.deny_writes:
                    return self._send({"message": "denied"}, stub.deny_writes)
                if multipart:
                    stub.uploads.append((self.path, raw, ctype))
                    stub.writes.append((self.command, self.path, body))
                    return self._send(attachment(77, "shot.png", "image/png", len(raw)), 201)
                stub.writes.append((self.command, self.path, body))
                if self.command == "DELETE":  # OpenProject answers 204, with no body
                    self.send_response(204)
                    self.end_headers()
                    return
                if self.path.endswith("/users"):
                    return self._send({"_type": "User", "id": 50, "name": "New Person"})
                path = self.path.split("?")[0].removeprefix("/api/v3")
                if path == "/projects" and self.command == "POST":
                    return self._send({"_type": "Project", "id": 60, "name": body["name"], "active": True,
                                       "identifier": body["identifier"], "_links": {"update": {"href": "x"}}}, 201)
                if path.startswith("/projects/") and self.command == "PATCH":
                    return self._send({"_type": "Project", "id": int(path.split("/")[2]), "active": True,
                                       "name": body.get("name", "P"), "identifier": "p",
                                       "_links": {"update": {"href": "x"}}})
                if path == "/memberships" and self.command == "POST":
                    mid = max(stub.memberships, default=100) + 1
                    pid = int(body["_links"]["project"]["href"].rsplit("/", 1)[1])
                    uid = int(body["_links"]["principal"]["href"].rsplit("/", 1)[1])
                    names = {r["id"]: r["name"] for r in stub.roles}
                    stub.memberships[mid] = membership(mid, pid, uid, f"User {uid}",
                                                       [int(r["href"].rsplit("/", 1)[1]) for r in body["_links"]["roles"]], names)
                    return self._send(stub.memberships[mid], 201)
                if path.startswith("/memberships/"):
                    return self._send(stub.memberships.get(int(path.split("/")[2])) or {})
                self._send(wp(1, 1, subject="Changed"))

            do_PATCH = do_POST = do_DELETE = _write

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def keys_used_for(self, prefix):
        return {key for _, path, key in self.requests if path.startswith(prefix)}


@pytest.fixture
def op():
    stub = StubOP()
    yield stub
    stub.server.shutdown()


@pytest.fixture
def write_config(tmp_path, op):
    """Write a config file and point biscuits at it; call again to change it."""
    path = tmp_path / "config.toml"

    def write(mode="preview", projects="[]", extra="", url=None):
        path.write_text(
            f'[openproject]\nurl = "{url or op.url}"\nadmin_token = "{ADMIN_TOKEN}"\n'
            f'[writes]\nmode = "{mode}"\nprojects = {projects}\n'
            f'[auth]\nsecret_key = "{SECRET_KEY}"\nencryption_key = "{ENCRYPTION_KEY}"\n{extra}'
        )
        path.chmod(0o600)
        # Rewrites within a timestamp tick must still be noticed by the cache.
        config.set_path(path)
        return path

    yield write
    config.set_path(None)


@pytest.fixture(autouse=True)
def reset_state():
    snapshot._states.clear()
    opadmin._names, opadmin._names_at = {}, 0.0
    accounts.limiter = accounts.RateLimiter()


@pytest.fixture
def conn():
    """A connection like a signed-in user's, for testing writes directly."""
    return client.OP(USER_KEY, actor={"user_id": 1, "username": "pat", "op_user_id": 7})


def make_user(username="pat", key=USER_KEY, op_user_id=7, admin=True, must_change=False):
    """An account with a key already in place, without asking OpenProject about it."""
    user, _ = accounts.create(username, password=PASSWORD, is_admin=admin, op_user_id=op_user_id,
                              op_user_name=username.title(), must_change=must_change)
    if key:
        with db.session() as s:
            s.get(db.User, user.id).op_key_enc = accounts._fernet().encrypt(key.encode()).decode()
    return accounts.get(user.id)


def login(client_, username="pat", password=PASSWORD, prefix=""):
    return client_.post(f"{prefix}/api/login", json={"username": username, "password": password}, headers=H)


@pytest.fixture
def web_as():
    """A signed-in test client for an account made with make_user."""
    def build(username="pat", **kwargs):
        make_user(username, **kwargs)
        c = create_app().test_client()
        assert login(c, username).status_code == 200
        return c
    return build
