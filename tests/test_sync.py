"""Keeping each person's copy in sync with OpenProject (#3473): paging in
parallel, quick syncs, the hourly full pull, and changes-only answers."""

import json
import time
from datetime import date, datetime, timedelta, timezone

import pytest

from biscuits import accounts, client, config, snapshot
from conftest import H, wp


@pytest.fixture
def web(write_config, web_as):
    write_config(mode="live", projects='"*"')
    return web_as()


def uid():
    return accounts.by_username("pat").id


def st():
    return snapshot._states[uid()]


def wp_gets(op):
    return [r for r in op.requests if r[0] == "GET" and r[1] == "/work_packages"]


def make_stale(seconds=snapshot.QUICK_SECONDS + 5, full=False):
    """Pretend the last sync (and, with full, the last full pull) was a while ago."""
    s = st()
    s.fetched_at -= seconds
    if full:
        s.full_at -= snapshot.FULL_SECONDS + 5


# ---------- paging ----------

def test_every_page_is_fetched_and_each_task_kept_once(write_config, op):
    write_config()
    op.extra_wps = [wp(n, 1) for n in range(10, 260)]  # 252 with tasks 1 and 2: 3 pages of 100
    rows = client.OP("k").get_all("/work_packages", {"filters": "[]"})
    assert sorted(e["id"] for e in rows) == [1, 2, *range(10, 260)]
    assert len(wp_gets(op)) == 3


def test_pages_that_overlap_mid_pull_dont_double_up():
    class Shifty(client.OP):
        def get(self, path, params=None, timeout=30):
            # Page 2 repeats the last task of page 1, as if one was added meanwhile.
            first = (params["offset"] - 1) * params["pageSize"] - (1 if params["offset"] > 1 else 0)
            ids = range(first + 1, min(first + 1 + params["pageSize"], 151))
            return {"total": 150, "_embedded": {"elements": [{"id": i} for i in ids]}}

    rows = Shifty("k").get_all("/work_packages")
    assert [e["id"] for e in rows] == list(range(1, 151))


def test_syncs_ask_for_a_stable_order(write_config, op):
    write_config()
    snapshot.refresh(3, client.OP("k"))
    snapshot.sync(3, client.OP("k"), force=True)
    assert op.wp_sorts == [snapshot.WP_ORDER] * 2 and len(op.updated_filters) == 1
    assert json.loads(snapshot.WP_ORDER) == [["id", "asc"]]


# ---------- quick and full syncs ----------

def test_a_quick_sync_asks_only_for_recent_changes(web, op):
    web.get("/api/snapshot")
    make_stale()
    last = st().fetched_at
    op.updated_wps = [wp(1, 1, subject="Renamed in OpenProject")]
    r = web.get(f"/api/changes?since={st().since()}&sync=due").json
    assert r["full"] is False
    assert [x["subject"] for x in r["rows"]] == ["Renamed in OpenProject"]
    (flt,) = op.updated_filters
    lo, hi = flt[0]["updatedAt"]["values"]
    assert flt[0]["updatedAt"]["operator"] == "<>d"
    assert lo == (datetime.fromtimestamp(last, timezone.utc) - timedelta(days=1)).date().isoformat()
    assert hi == (datetime.now(timezone.utc) + timedelta(days=1)).date().isoformat()
    assert r["fetched_at"] > last


def test_a_recent_sync_is_reused_unless_asked_for_now(web, op):
    web.get("/api/snapshot")
    before = len(wp_gets(op))
    since = st().since()
    r = web.get(f"/api/changes?since={since}&sync=due").json
    assert r == {**r, "full": False, "rows": [], "gone": [], "meta": None, "since": since}
    assert len(wp_gets(op)) == before  # nothing asked of OpenProject
    web.get(f"/api/changes?since={since}&sync=now")
    assert len(op.updated_filters) == 1


def test_without_sync_nothing_is_asked_of_openproject(web, op):
    web.get("/api/snapshot")
    make_stale()
    n = len(op.requests)
    web.get(f"/api/changes?since={st().since()}")
    assert len(op.requests) == n


def test_unchanged_tasks_from_a_quick_sync_are_not_sent_again(web, op):
    web.get("/api/snapshot")
    since = st().since()
    op.updated_wps = [wp(1, 1)]  # the same as the copy already has
    r = web.get(f"/api/changes?since={since}&sync=now").json
    assert r["rows"] == [] and r["since"] == since


def test_a_task_new_to_this_person_arrives_in_a_quick_sync(web, op):
    web.get("/api/snapshot")
    op.updated_wps = [wp(5, 1, subject="Brand new")]
    r = web.get(f"/api/changes?since={st().since()}&sync=now").json
    assert [x["id"] for x in r["rows"]] == [5]


def test_project_changes_come_with_a_quick_sync(web, op, monkeypatch):
    web.get("/api/snapshot")
    since = st().since()
    st().data["projects"][0]["name"] = "Old name"  # the copy is behind OpenProject's "P"
    r = web.get(f"/api/changes?since={since}&sync=now").json
    assert r["meta"]["projects"][0]["name"] == "P"
    assert r["meta"]["statuses"]


def test_a_full_pull_runs_at_least_hourly_and_notices_removed_tasks(web, op):
    web.get("/api/snapshot")
    since = st().since()
    op.hidden_wps = {2}  # deleted in OpenProject, or no longer visible to Pat
    make_stale(full=True)
    r = web.get(f"/api/changes?since={since}&sync=due").json
    assert r["full"] is False and r["gone"] == [2] and r["rows"] == []
    assert op.updated_filters == []  # a full pull, not a quick one
    assert r["full_at"] == pytest.approx(time.time(), abs=5)
    assert [x["id"] for x in web.get("/api/snapshot").json["data"]["work_packages"]] == [1]


def test_a_refused_filter_falls_back_to_a_full_pull(web, op):
    web.get("/api/snapshot")
    op.refuse_updated = True
    op.hidden_wps = {2}
    r = web.get(f"/api/changes?since={st().since()}&sync=now").json
    assert r["gone"] == [2]


def test_a_revoked_key_during_a_sync_drops_the_copy(write_config, op, web_as):
    write_config()
    op.people = {"pat-key": {"id": 7, "name": "Pat", "wps": [1, 2], "admin": True},
                 "other-key": {"id": 8, "name": "Sam", "wps": [1]}}  # an empty list lets any key in
    web = web_as(key="pat-key")
    web.get("/api/snapshot")
    del op.people["pat-key"]
    r = web.get("/api/changes?since=x:1&sync=now")
    assert r.status_code == 409 and r.json["code"] == "key_invalid"
    assert uid() not in snapshot._states
    assert not (config.load().snapshot_dir / f"{uid()}.json").exists()


# ---------- changes-only answers ----------

def test_an_unknown_or_old_token_gets_the_whole_copy(web, op):
    web.get("/api/snapshot")
    for since in ["", "nonsense", "other:1", f"{st().epoch}:{st().rev + 5}"]:
        r = web.get(f"/api/changes?since={since}").json
        assert r["full"] is True and len(r["data"]["work_packages"]) == 2, since
        assert r["since"] == st().since()


def test_a_live_edit_is_in_the_next_changes(web, op):
    web.get("/api/snapshot")
    since = st().since()
    assert web.post("/api/wp/1", json={"changes": {"subject": "Changed"}}, headers=H).json["sent"]
    r = web.get(f"/api/changes?since={since}").json
    assert [x["subject"] for x in r["rows"]] == ["Changed"]
    assert web.get(f"/api/changes?since={r['since']}").json["rows"] == []


def test_a_delete_is_in_the_next_changes(web, op):
    web.get("/api/snapshot")
    since = st().since()
    assert web.post("/api/wp/2/delete", json={}, headers=H).json["sent"]
    assert web.get(f"/api/changes?since={since}").json["gone"] == [2]


def test_too_many_removals_to_remember_means_the_whole_copy(web, op, monkeypatch):
    monkeypatch.setattr(snapshot, "MAX_GONE", 1)
    web.get("/api/snapshot")
    since = st().since()
    snapshot.drop(1)
    snapshot.drop(2)
    assert web.get(f"/api/changes?since={since}").json["full"] is True


# ---------- on disk ----------

def test_revisions_survive_a_restart(web, op):
    web.get("/api/snapshot")
    web.post("/api/wp/1", json={"changes": {"subject": "Changed"}}, headers=H)
    web.get(f"/api/changes?since={st().since()}&sync=now")  # saved after a sync
    since, epoch = st().since(), st().epoch
    snapshot._states.clear()  # a restart
    r = web.get(f"/api/changes?since={since}").json
    assert r["full"] is False and st().epoch == epoch and r["since"] == since


def test_a_copy_saved_before_revisions_is_shown_then_fully_refreshed(write_config, web_as, op):
    write_config()
    web = web_as()
    path = config.load().snapshot_dir / f"{uid()}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    old = {"work_packages": [snapshot.make_row(wp(1, 1, subject="From disk"), {}, {})],
           "projects": [], "statuses": [], "priorities": [], "types": [], "users": []}
    path.write_text(json.dumps({"fetched_at": time.time(), "data": old}))
    r = web.get("/api/snapshot").json
    assert [x["subject"] for x in r["data"]["work_packages"]] == ["From disk"]
    assert r["full_at"] == 0
    r = web.get(f"/api/changes?since={r['since']}&sync=due").json
    assert r["full"] is False and {x["id"] for x in r["rows"]} == {1, 2}  # the full pull replaced it
    assert r["full_at"] > 0 and op.updated_filters == []
    assert set(json.loads(path.read_text())["sync"]) >= {"epoch", "rev", "row_rev", "gone"}


def test_quick_filter_dates_cover_the_day_before_the_last_sync():
    last = datetime(2026, 12, 7, 0, 30, tzinfo=timezone.utc).timestamp()
    (f,) = json.loads(snapshot.quick_filter(last))
    lo, hi = f["updatedAt"]["values"]
    assert lo == "2026-12-06" and date.fromisoformat(hi) > date.today() - timedelta(days=1)
