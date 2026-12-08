"""Snapshot of the OpenProject data biscuits needs, cached in memory + on disk.

The whole instance is small (~2.2k WPs), so we keep all of it and do all
tree-building / filtering / sorting locally.

Each account has its own snapshot, fetched with its own key, so it holds exactly
what OpenProject lets that person see. A snapshot is only ever fetched during
that person's own requests.

Keeping it fresh (#3473):
- A *full* pull fetches everything (pages side by side, see client.get_all). It
  runs when there's no copy yet, and when the last one is over FULL_SECONDS old,
  since it's the only way to notice tasks deleted in OpenProject, or ones this
  person can no longer see.
- A *quick* sync in between asks only for tasks updated since the day before the
  last sync (OpenProject's `updatedAt` filter works in whole days), plus the
  project list. That's usually a page or less.
- Every change to the copy gets a revision number, so the browser can ask for
  just what changed since the revision it has (`changes()`), not the whole copy.
- On-disk copy (snapshots/<account id>.json in the data dir, mode 600) means a
  server restart shows data immediately.
- Only one sync per account runs at a time.
- After a live write, `upsert()` patches the affected row in place.
- If OpenProject stops accepting the key, the copy is dropped: someone locked in
  OpenProject must not go on reading a cached copy.
"""

import json
import os
import re
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from . import client, config

# A sync newer than this is reused when the browser asks for one in passing.
QUICK_SECONDS = 60
# The longest a copy goes without a full pull, while someone is using biscuits.
FULL_SECONDS = 3600
# How many removed tasks to remember for the browser; older ones mean a full reload.
MAX_GONE = 2000

# What the browser holds besides the tasks. Sent again whenever any of it changes.
META_KEYS = ("projects", "can_create_projects", "statuses", "priorities", "types", "users",
             "complete_status_id", "reopen_status_id", "op_url", "me", "me_id")

# Statuses that are not flagged isClosed in OP but that are used to mean
# "finished". Treated as done for the "hide finished" toggle.
DONE_STATUS_NAMES = {"completed"}

# Asana-style "Mark complete" / "reopen" map onto these OP statuses.
COMPLETE_STATUS_NAME = "Closed"
REOPEN_STATUS_NAME = "New"

# The Asana import turned each Asana *section* into a top-level
# "Summary task" whose subject is wrapped in [brackets].
SECTION_TYPE_NAME = "Summary task"
_SECTION_RE = re.compile(r"^\[(.*)\]$", re.S)

_lock = threading.Lock()
_states: dict[int, "_State"] = {}


class _State:
    def __init__(self):
        self.lock = threading.Lock()
        self.refreshing = threading.Lock()
        self.data = None
        self.fetched_at = 0.0  # the last successful sync, full or quick
        self.full_at = 0.0     # the last full pull
        self.error = None
        self.loaded = False    # the disk copy has been read
        # Revisions: what changed when, for changes(). A new epoch means the
        # browser's revision numbers no longer apply and it reloads everything.
        self.epoch = secrets.token_hex(4)
        self.rev = 0
        self.floor = 0         # changes at or below this may have been forgotten
        self.meta_rev = 0
        self.row_rev: dict[int, int] = {}
        self.gone: dict[int, int] = {}  # removed task id -> revision

    def since(self):
        return f"{self.epoch}:{self.rev}"


def _state(uid) -> _State:
    with _lock:
        return _states.setdefault(uid, _State())


def _id_from_href(href):
    if not href:
        return None
    try:
        return int(href.rstrip("/").rsplit("/", 1)[-1])
    except ValueError:
        return None


def _link(e, key):
    lk = (e.get("_links") or {}).get(key) or {}
    return _id_from_href(lk.get("href")), lk.get("title")


def section_name(subject):
    m = _SECTION_RE.match(subject or "")
    return m.group(1).strip() if m else None


def make_row(e, status_meta, prio_meta):
    pid, pname = _link(e, "project")
    sid, sname = _link(e, "status")
    prid, prname = _link(e, "priority")
    tid, tname = _link(e, "type")
    aid, aname = _link(e, "assignee")
    rid, rname = _link(e, "responsible")
    author_id, author = _link(e, "author")
    parent_id, _ = _link(e, "parent")
    sm = status_meta.get(sid, {})
    subject = e.get("subject") or ""
    sec = section_name(subject) if (not parent_id and tname == SECTION_TYPE_NAME) else None
    links = e.get("_links") or {}
    # OP keeps computing derived dates from subtasks even for a manually
    # scheduled parent. There, a blank own date means blank: it has to stay blank.
    rollup = not e.get("scheduleManually")
    return {
        "id": e["id"],
        "subject": subject,
        "section": sec,  # non-null => render as an Asana-style section header
        "project_id": pid, "project": pname,
        "type_id": tid, "type": tname,
        "status_id": sid, "status": sname,
        "status_color": sm.get("color"),
        "done": sm.get("done", False),
        "priority_id": prid, "priority": prname,
        "priority_pos": prio_meta.get(prid, {}).get("position"),
        "assignee_id": aid, "assignee": aname,
        "responsible_id": rid, "responsible": rname,
        "author_id": author_id, "author": author,  # who created the task
        "start": e.get("startDate") or (e.get("derivedStartDate") if rollup else None),
        "due": e.get("dueDate") or (e.get("derivedDueDate") if rollup else None),
        "own_start": e.get("startDate"), "own_due": e.get("dueDate"),
        "pct": e.get("percentageDone"),
        "updated": (e.get("updatedAt") or "")[:10],
        "updated_at": e.get("updatedAt"),
        "created": (e.get("createdAt") or "")[:10],
        "parent_id": parent_id,
        # What this person's OP permissions allow, so the UI can say so up front.
        "can_edit": "update" in links or "updateImmediately" in links,
        "can_comment": "addComment" in links,
        "can_delete": "delete" in links,
    }


def project_row(p):
    """A project as the UI needs it. can_manage: OpenProject lets this person edit it."""
    return {"id": p["id"], "name": p["name"], "identifier": p.get("identifier"),
            "active": p.get("active"),
            "can_manage": "update" in (p.get("_links") or {})}


def _metas(statuses, priorities):
    status_meta = {
        s["id"]: {
            "name": s["name"],
            "color": s.get("color"),
            "closed": bool(s.get("isClosed")),
            "done": bool(s.get("isClosed")) or s["name"].lower() in DONE_STATUS_NAMES,
            "position": s.get("position"),
        }
        for s in statuses
    }
    prio_meta = {p["id"]: {"name": p["name"], "position": p.get("position"),
                           "color": p.get("color")} for p in priorities}
    return status_meta, prio_meta


def _people(op):
    """Who this person can see. Only OP admins may list /users."""
    try:
        return op.get_all("/users")
    except client.OPError as e:
        if e.status == 401:
            raise
    try:
        return op.get_all("/principals")
    except client.OPError as e:
        if e.status == 401:
            raise
        return []


WP_ORDER = json.dumps([["id", "asc"]])


def _fetch(op):
    with ThreadPoolExecutor(max_workers=5) as ex:
        f_wps = ex.submit(op.get_all, "/work_packages", {"filters": "[]", "sortBy": WP_ORDER})
        f_projects = ex.submit(op.get_all, "/projects", {"filters": "[]"})
        f_statuses = ex.submit(op.get, "/statuses")
        f_priorities = ex.submit(op.get, "/priorities")
        f_types = ex.submit(op.get, "/types")
        f_users = ex.submit(_people, op)
        f_me = ex.submit(op.get, "/users/me")
        wps, projects = f_wps.result(), f_projects.result()
        statuses = f_statuses.result()["_embedded"]["elements"]
        priorities = f_priorities.result()["_embedded"]["elements"]
        types = f_types.result()["_embedded"]["elements"]
        users = f_users.result()
        me = f_me.result()

    status_meta, prio_meta = _metas(statuses, priorities)
    by_name = {v["name"]: k for k, v in status_meta.items()}
    people = {u["id"]: {"id": u["id"], "name": u["name"], "status": u.get("status")}
              for u in users if u.get("_type") == "User"}
    if me.get("id") is not None:
        people.setdefault(me["id"], {"id": me["id"], "name": me.get("name"), "status": me.get("status")})
    return {
        "work_packages": [make_row(e, status_meta, prio_meta) for e in wps],
        "projects": [project_row(p) for p in projects],
        # True, False, or None when OpenProject can't say (then the button shows
        # and OpenProject decides). #3469
        "can_create_projects": client.capable(op, "projects/create", "g", me.get("id")),
        "statuses": [dict(id=k, **v) for k, v in status_meta.items()],
        "priorities": [dict(id=k, **v) for k, v in prio_meta.items()],
        "types": [{"id": t["id"], "name": t["name"]} for t in types],
        "users": list(people.values()),
        "complete_status_id": by_name.get(COMPLETE_STATUS_NAME),
        "reopen_status_id": by_name.get(REOPEN_STATUS_NAME),
        "op_url": client.web_url(),
        "me": me.get("name"),
        "me_id": me.get("id"),
    }


def quick_filter(last_sync):
    """Tasks updated from the day before the last sync to tomorrow. Whole days,
    with a day to spare each side, so time zones and clock drift can't hide a
    change. Both ends are filled in: that's the form seen working here."""
    then = datetime.fromtimestamp(last_sync, timezone.utc) - timedelta(days=1)
    tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
    return json.dumps([{"updatedAt": {"operator": "<>d",
                                      "values": [then.date().isoformat(), tomorrow.date().isoformat()]}}])


def _fetch_quick(op, last_sync):
    with ThreadPoolExecutor(max_workers=2) as ex:
        f_wps = ex.submit(op.get_all, "/work_packages", {"filters": quick_filter(last_sync), "sortBy": WP_ORDER})
        f_projects = ex.submit(op.get_all, "/projects", {"filters": "[]"})
        return f_wps.result(), f_projects.result()


def _path(uid):
    return config.load().snapshot_dir / f"{int(uid)}.json"


def _load_disk(uid, st):
    st.loaded = True
    try:
        with open(_path(uid)) as f:
            blob = json.load(f)
        data, fetched_at = blob["data"], blob["fetched_at"]
    except (OSError, ValueError, KeyError):
        return
    st.data, st.fetched_at = data, fetched_at
    sync = blob.get("sync") or {}
    try:
        st.full_at = float(blob.get("full_at", 0))
        st.epoch, st.rev = str(sync["epoch"]), int(sync["rev"])
        st.floor, st.meta_rev = int(sync["floor"]), int(sync["meta_rev"])
        st.row_rev = {int(k): int(v) for k, v in sync["row_rev"].items()}
        st.gone = {int(k): int(v) for k, v in sync["gone"].items()}
    except (KeyError, TypeError, ValueError):
        # A copy from before #3473: show it, and start fresh revisions. Its age
        # isn't known for sure, so the next sync is a full one.
        st.full_at = 0.0
        st.rev = st.floor = st.meta_rev = 1
        st.row_rev = {r["id"]: 1 for r in data.get("work_packages", [])}
        st.gone = {}


def _save_disk(uid, st):
    with st.lock:
        if st.data is None:
            return
        blob = json.dumps({
            "fetched_at": st.fetched_at, "full_at": st.full_at, "data": st.data,
            "sync": {"epoch": st.epoch, "rev": st.rev, "floor": st.floor, "meta_rev": st.meta_rev,
                     "row_rev": st.row_rev, "gone": st.gone},
        })
    path = _path(uid)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = f"{path}.tmp.{threading.get_ident()}"
    # Task data is private: 0600 from the first byte.
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(blob)
    os.replace(tmp, path)


def forget(uid):
    """Drop an account's snapshot, in memory and on disk."""
    with _lock:
        _states.pop(uid, None)
    try:
        os.unlink(_path(uid))
    except OSError:
        pass


def _bump(st):
    """The next revision. Call with st.lock held."""
    st.rev += 1
    return st.rev


def _set_row(st, row, rev):
    """Put a row in the copy, if it differs. Call with st.lock held. True if changed."""
    wps = st.data["work_packages"]
    for i, r in enumerate(wps):
        if r["id"] == row["id"]:
            if r == row:
                return False
            wps[i] = row
            break
    else:
        wps.append(row)
    st.row_rev[row["id"]] = rev
    st.gone.pop(row["id"], None)
    return True


def _remove_row(st, wp_id, rev):
    """Take a row out of the copy. Call with st.lock held. True if it was there."""
    wps = st.data["work_packages"]
    keep = [r for r in wps if r["id"] != wp_id]
    if len(keep) == len(wps):
        return False
    st.data["work_packages"] = keep
    st.row_rev.pop(wp_id, None)
    st.gone[wp_id] = rev
    _trim_gone(st)
    return True


def _trim_gone(st):
    """Forget the oldest removals past MAX_GONE. A browser that might have missed
    one gets the whole copy instead (see changes())."""
    if len(st.gone) > MAX_GONE:
        oldest = sorted(st.gone.items(), key=lambda kv: kv[1])[: len(st.gone) - MAX_GONE]
        for k, v in oldest:
            del st.gone[k]
            st.floor = max(st.floor, v)


def _meta(data):
    return {k: data.get(k) for k in META_KEYS}


def _adopt_full(st, data, now):
    """Swap in a full pull, giving a new revision to whatever differs from the old copy."""
    with st.lock:
        old = st.data
        if old is None:
            st.rev = st.floor = st.meta_rev = _bump(st)
            st.row_rev = {r["id"]: st.rev for r in data["work_packages"]}
            st.gone = {}
            st.data = data
        else:
            rev = st.rev + 1
            before = {r["id"]: r for r in old["work_packages"]}
            after = {r["id"] for r in data["work_packages"]}
            changed = False
            for r in data["work_packages"]:
                if before.get(r["id"]) != r:
                    st.row_rev[r["id"]] = rev
                    st.gone.pop(r["id"], None)
                    changed = True
            for wp_id in before.keys() - after:
                st.row_rev.pop(wp_id, None)
                st.gone[wp_id] = rev
                changed = True
            if _meta(old) != _meta(data):
                st.meta_rev = rev
                changed = True
            if changed:
                st.rev = rev
            st.data = data
            _trim_gone(st)
        st.fetched_at = st.full_at = now
        st.error = None


def _adopt_quick(st, elements, projects, now):
    """Patch in the tasks and projects from a quick sync."""
    with st.lock:
        status_meta = {s["id"]: s for s in st.data.get("statuses", [])}
        prio_meta = {p["id"]: p for p in st.data.get("priorities", [])}
        rev = st.rev + 1
        changed = False
        for e in elements:
            changed |= _set_row(st, make_row(e, status_meta, prio_meta), rev)
        prows = [project_row(p) for p in projects]
        if prows != st.data.get("projects"):
            st.data["projects"] = prows
            st.meta_rev = rev
            changed = True
        if changed:
            st.rev = rev
        st.fetched_at = now
        st.error = None
        return changed


def _ensure_loaded(uid, st):
    """Read the disk copy once, before anything else touches this account's state."""
    if st.loaded:
        return
    with st.lock:
        if not st.loaded:
            _load_disk(uid, st)


def _run(uid, op, work):
    """Run one sync for this account. Someone else's sync in progress counts:
    wait for it rather than start another."""
    st = _state(uid)
    _ensure_loaded(uid, st)
    if not st.refreshing.acquire(blocking=False):
        with st.refreshing:  # someone else is fetching; wait for them
            return
    try:
        if work(st):
            with _lock:
                current = _states.get(uid) is st
            if current:  # not forgotten while we were fetching
                _save_disk(uid, st)
    except client.OPError as e:
        if e.status == 401:
            forget(uid)
        st.error = str(e)
        raise
    except Exception as e:  # keep serving the stale copy
        st.error = str(e)
        raise
    finally:
        st.refreshing.release()


def _full(op, st):
    t0 = time.time()
    data = _fetch(op)
    data["fetch_seconds"] = round(time.time() - t0, 2)
    _adopt_full(st, data, time.time())
    return True


def refresh(uid, op):
    """A full pull (blocking). Concurrent callers wait for one fetch."""
    _run(uid, op, lambda st: _full(op, st))


def sync(uid, op, force=False):
    """Bring this account's copy up to date: a full pull when there's no copy or
    the last full one is over FULL_SECONDS old, otherwise a quick one. Without
    `force`, a sync from the last QUICK_SECONDS is good enough."""
    def work(st):
        now = time.time()
        if st.data is None or now - st.full_at >= FULL_SECONDS:
            return _full(op, st)
        if not force and now - st.fetched_at < QUICK_SECONDS:
            return False
        try:
            elements, projects = _fetch_quick(op, st.fetched_at)
        except client.OPError as e:
            if e.status not in (400, 422):
                raise
            # OpenProject refused the filter: fall back to fetching everything.
            return _full(op, st)
        _adopt_quick(st, elements, projects, now)
        return True  # also saves the new sync time
    _run(uid, op, work)


def get(uid, op):
    """Return (data, fetched_at, error), fetching a first copy if there's none.
    Keeping it fresh is sync()'s job, which the browser asks for (#3473)."""
    st = _state(uid)
    _ensure_loaded(uid, st)
    if st.data is None:
        refresh(uid, op)  # nothing to show yet: must block
    return st.data, st.fetched_at, st.error


def changes(uid, since):
    """What changed in this account's copy after `since` (a "epoch:rev" token from
    an earlier answer). None when that can't be told, and the browser should
    take the whole copy instead. Otherwise {rows, gone, meta, since}; meta is
    None unless something besides the tasks changed."""
    st = _state(uid)
    try:
        epoch, rev = str(since).split(":")
        rev = int(rev)
    except ValueError:
        return None
    with st.lock:
        if st.data is None or epoch != st.epoch or rev < st.floor or rev > st.rev:
            return None
        return {
            "rows": [r for r in st.data["work_packages"] if st.row_rev.get(r["id"], 0) > rev],
            "gone": sorted(k for k, v in st.gone.items() if v > rev),
            "meta": _meta(st.data) if st.meta_rev > rev else None,
            "since": st.since(),
        }


def current(uid):
    """(data, fetched_at, error, since, full_at), read together so the since token
    can't be newer than the data. Later edits to the rows only make the browser
    see them twice, which is harmless."""
    st = _state(uid)
    with st.lock:
        return st.data, st.fetched_at, st.error, st.since(), st.full_at


def _row_from_element(uid, e):
    """Turn a WP HAL element into a biscuits row using the cached metadata."""
    data = _state(uid).data or {}
    status_meta = {s["id"]: s for s in data.get("statuses", [])}
    prio_meta = {p["id"]: p for p in data.get("priorities", [])}
    return make_row(e, status_meta, prio_meta)


def upsert(uid, e):
    """Patch (or add) one WP in this account's snapshot after a live write."""
    row = _row_from_element(uid, e)
    st = _state(uid)
    with st.lock:
        if st.data is not None and _set_row(st, row, st.rev + 1):
            st.rev += 1
    return row


def upsert_project(uid, p):
    """Patch (or add) one project in this account's snapshot after a live write."""
    prow = project_row(p)
    st = _state(uid)
    with st.lock:
        if st.data is not None:
            ps = st.data["projects"]
            for i, r in enumerate(ps):
                if r["id"] == prow["id"]:
                    ps[i] = prow
                    break
            else:
                ps.append(prow)
            st.meta_rev = _bump(st)
    return prow


def drop(wp_id):
    """Remove a deleted task from every account's cached snapshot. A task deleted in
    OpenProject is gone for everyone, so no one should keep seeing it until their
    next refresh."""
    with _lock:
        states = list(_states.items())
    for uid, st in states:
        with st.lock:
            if st.data is None or not _remove_row(st, wp_id, st.rev + 1):
                continue
            st.rev += 1
        _save_disk(uid, st)


def _safe_refresh(uid, op):
    try:
        refresh(uid, op)
    except Exception:
        pass
