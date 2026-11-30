"""Job names (v3): auto-name generation, cleaning, migration backfill, API (accept/trim/reject), search."""
import sys
import time

import pytest
from fastapi.testclient import TestClient

from app.auth import hash_password
from app.db import DB
from app.jobnames import NAME_MAX, auto_job_name, clean_name, kind_label, targets_label
from app.main import create_app, open_db
from conftest import CHANGED, CHECKPOINT_MARKER, add_host, make_patch_job

HDR = {"X-Requested-With": "ansipatch"}


def H(id_, name, groups=()):
    return {"id": id_, "name": name, "groups": list(groups)}


NETBOX = H(1, "lab-netbox", ["lab"])
GRAFANA = H(2, "lab-grafana", ["lab"])
DB1 = H(3, "db1", ["db"])
WEB1 = H(4, "web1", ["web"])


# ----------------------------------------------------------------------------- generation
@pytest.mark.parametrize("kind,params,hosts,extra,expected", [
    ("patch", {"mode": "security", "hosts": [1]}, [NETBOX], {}, "Security patch · lab-netbox"),
    ("scan", {"all_hosts": True}, [NETBOX, GRAFANA, DB1], {}, "Scan · all hosts"),
    ("patch", {"mode": "packages", "packages": ["openssl", "libssl3t64", "curl"], "groups": ["lab"], "hosts": [1, 3, 4]},
     [NETBOX, GRAFANA, DB1, WEB1], {}, "Patch (3 pkgs) · lab +2 hosts"),  # lab-netbox is in "lab": not extra
    ("rollback", {"source_job_id": 6, "hosts": [1]}, [NETBOX], {"source_job_id": 6}, "Rollback of #6 · lab-netbox"),
    ("reboot", {"hosts": [1, 3], "serial": 1}, [NETBOX, DB1], {}, "Reboot · 2 hosts"),
    ("patch", {"mode": "all", "dry_run": True, "hosts": [1, 2, 3]}, [NETBOX, GRAFANA, DB1], {},
     "Full patch (dry run) · 3 hosts"),
    ("patch", {"mode": "packages", "packages": ["openssl"], "hosts": [4]}, [WEB1], {}, "Patch (openssl) · web1"),
    ("patch", {"mode": "packages", "packages": ["openssl", "curl"], "dry_run": True, "groups": ["web"]}, [WEB1], {},
     "Patch (openssl, curl, dry run) · web"),
    ("scan", {"groups": ["lab", "db", "web"]}, [NETBOX, GRAFANA, DB1, WEB1], {}, "Scan · lab, db +1 group"),
    ("scan", {"groups": ["lab"], "hosts": [3]}, [NETBOX, GRAFANA, DB1], {}, "Scan · lab +1 host"),
    ("rollback", {"source_job_id": 6, "hosts": [1, 2], "dry_run": True}, [NETBOX, GRAFANA], {"source_job_id": 6},
     "Rollback of #6 (dry run) · 2 hosts"),
    ("scan", {"hosts": []}, [], {}, "Scan · 0 hosts"),
])
def test_auto_job_name(kind, params, hosts, extra, expected):
    assert auto_job_name(kind, params, hosts, "manual", extra.get("source_job_id")) == expected


def test_schedule_triggered_names():
    assert auto_job_name("scan", {"all_hosts": True}, [NETBOX], "schedule:Daily scan (all hosts)") == \
        "Daily scan (all hosts)"
    assert auto_job_name("patch", {"mode": "security", "all_hosts": True}, [NETBOX], "schedule:Nightly") == \
        "Nightly · Security patch"  # kind added when the schedule name does not say it
    assert auto_job_name("patch", {"mode": "all"}, [NETBOX], "schedule:Weekly PATCH lab") == "Weekly PATCH lab"
    assert auto_job_name("scan", {"all_hosts": True}, [NETBOX], "schedule:") == "Scan · all hosts"
    long = auto_job_name("patch", {"mode": "security"}, [NETBOX], "schedule:" + "x" * 99)
    assert len(long) == NAME_MAX and long.endswith("…")


def test_labels_tolerate_missing_fields():
    assert kind_label("patch", {}) == "Security patch"  # default mode
    assert kind_label("rollback", {}) == "Rollback"
    assert targets_label({}, [{"id": 1, "name": "solo"}]) == "solo"  # host without "groups"
    assert targets_label({"groups": ["lab"], "hosts": [1]}, [{"id": 1, "name": "solo"}]) == "lab +1 host"


@pytest.mark.parametrize("raw,expected", [
    (None, None), ("", None), ("   \n\t ", None), ("  Nightly   security\npatch  ", "Nightly security patch"),
    ("x" * NAME_MAX, "x" * NAME_MAX), ("  " + "y" * NAME_MAX + "  ", "y" * NAME_MAX),
])
def test_clean_name(raw, expected):
    assert clean_name(raw) == expected


def test_clean_name_rejects_overlong():
    with pytest.raises(ValueError, match="at most 100"):
        clean_name("z" * (NAME_MAX + 1))


# ----------------------------------------------------------------------------- DB
def test_create_job_names(db):
    h1 = db.get_host(add_host(db, "lab-netbox", groups=["lab"]))
    auto = db.create_job("patch", {"mode": "security", "hosts": [h1["id"]]}, [h1])
    named = db.create_job("scan", {"all_hosts": True}, [h1], name="Before maintenance")
    sched = db.create_job("scan", {"all_hosts": True}, [h1], trigger="schedule:Daily scan (all hosts)")
    assert db.get_job(auto)["name"] == "Security patch · lab-netbox"
    assert db.get_job(named)["name"] == "Before maintenance"
    assert db.get_job(sched)["name"] == "Daily scan (all hosts)"
    rb = db.create_job("rollback", {"source_job_id": auto, "hosts": [h1["id"]]}, [h1], source_job_id=auto)
    assert db.list_rollbacks(auto)[0]["name"] == f"Rollback of #{auto} · lab-netbox"
    assert [j["id"] for j in db.list_jobs(q="maintenance")] == [named]
    assert [j["id"] for j in db.list_jobs(q="SECURITY PATCH")] == [auto]  # case-insensitive
    assert [j["id"] for j in db.list_jobs(q=f"#{rb}")] == [rb]
    assert [j["id"] for j in db.list_jobs(q=str(named))] == [named]
    assert db.list_jobs(q="100%") == [] and db.list_jobs(q="_") == []  # LIKE wildcards are literal
    assert len(db.list_jobs(q="  ")) == 4


def test_migration_v2_to_v3_backfills_names(tmp_path):
    path = str(tmp_path / "v2.db")
    db = DB(path)
    db.init_schema()
    netbox = db.get_host(add_host(db, "lab-netbox", groups=["lab"]))
    db_host = db.get_host(add_host(db, "db1", groups=["db"]))
    patch = db.create_job("patch", {"mode": "packages", "packages": ["a", "b", "c"], "groups": ["lab"],
                                    "hosts": [db_host["id"]]}, [netbox, db_host])
    sched = db.create_job("scan", {"all_hosts": True}, [netbox, db_host], trigger="schedule:Nightly")
    rb = db.create_job("rollback", {"source_job_id": patch, "hosts": [netbox["id"]]}, [netbox], source_job_id=patch)
    reboot = db.create_job("reboot", {"hosts": [netbox["id"], db_host["id"]], "serial": 1}, [netbox, db_host])
    db.execute("ALTER TABLE jobs DROP COLUMN name")  # back to the v2 layout
    # a deleted host still counts (job_hosts keeps its name). v2 had no foreign key on
    # job_hosts.host_id (v5 added ON DELETE SET NULL; the v3 backfill runs before that rebuild).
    db.execute("PRAGMA foreign_keys=OFF")
    db.delete_host(db_host["id"])
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA user_version = 0")  # back to a pre-v5 database
    db.close()

    db = DB(path)
    db.init_schema()
    names = {j["id"]: j["name"] for j in db.list_jobs()}
    assert names == {patch: "Patch (3 pkgs) · lab +1 host", sched: "Nightly · Scan",
                     rb: f"Rollback of #{patch} · lab-netbox", reboot: "Reboot · 2 hosts"}
    db.close()


# ----------------------------------------------------------------------------- API
@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "ansible_runner", None)
    db = open_db(tmp_path)
    db.create_user("admin", hash_password("pw-123456"), must_change=False)
    db.close()
    with TestClient(create_app(tmp_path)) as c:
        assert c.post("/api/login", json={"username": "admin", "password": "pw-123456"}).status_code == 200
        assert c.post("/api/groups", json={"name": "lab"}, headers=HDR).status_code == 201
        assert c.post("/api/hosts", json={"name": "lab-netbox", "address": "198.51.100.1", "groups": ["lab"]},
                      headers=HDR).status_code == 201
        yield c


def post_job(client, **body):
    return client.post("/api/jobs", json=dict({"kind": "scan", "params": {"all_hosts": True}}, **body), headers=HDR)


def test_api_job_name_accept_trim_reject(client):
    r = post_job(client, name="  Pre-upgrade   check \n ")
    assert r.status_code == 201
    assert client.get(f"/api/jobs/{r.json()['id']}").json()["name"] == "Pre-upgrade check"
    r = post_job(client, name="   ")
    assert client.get(f"/api/jobs/{r.json()['id']}").json()["name"] == "Scan · all hosts"
    r = post_job(client, kind="patch", params={"hosts": [1], "mode": "security", "dry_run": True})
    assert client.get(f"/api/jobs/{r.json()['id']}").json()["name"] == "Security patch (dry run) · lab-netbox"
    r = post_job(client, kind="reboot", params={"groups": ["lab"]}, name=None)
    assert client.get(f"/api/jobs/{r.json()['id']}").json()["name"] == "Reboot · lab"
    assert post_job(client, name="n" * (NAME_MAX + 1)).status_code == 422
    assert post_job(client, name="n" * NAME_MAX).status_code == 201
    assert post_job(client, name=123).status_code == 422  # not a string

    listed = client.get("/api/jobs", params={"q": "pre-UPGRADE"}).json()
    assert [j["name"] for j in listed] == ["Pre-upgrade check"]
    assert client.get("/api/jobs", params={"q": "x" * 101}).status_code == 422
    recent = client.get("/api/dashboard").json()["recent_jobs"]
    assert all(j["name"] for j in recent)
    assert all(j["name"] for j in client.get("/api/hosts/1").json()["recent_jobs"])  # host history


def test_api_rollback_names(client):
    db = client.app.state.db
    job_id, _ = make_patch_job(db, [{"name": "web1", "changed": CHANGED, "checkpoint": CHECKPOINT_MARKER}])
    auto = client.post(f"/api/jobs/{job_id}/rollback", json={"dry_run": True}, headers=HDR).json()["id"]
    named = client.post(f"/api/jobs/{job_id}/rollback", json={"name": " undo  curl "}, headers=HDR).json()["id"]
    assert client.get(f"/api/jobs/{auto}").json()["name"] == f"Rollback of #{job_id} (dry run) · web1"
    assert client.get(f"/api/jobs/{named}").json()["name"] == "undo curl"
    src = client.get(f"/api/jobs/{job_id}").json()
    assert {r["name"] for r in src["rollbacks"]} == {"undo curl", f"Rollback of #{job_id} (dry run) · web1"}
    assert client.get(f"/api/jobs/{named}").json()["source_job"]["name"] == src["name"]
    assert client.post(f"/api/jobs/{job_id}/rollback", json={"name": "r" * 101}, headers=HDR).status_code == 422


def test_api_schedule_names_flow_into_jobs(client):
    r = client.post("/api/schedules", json={"name": "  Weekly   security ", "cron": "0 2 * * 0", "kind": "patch",
                                            "params": {"groups": ["lab"]}}, headers=HDR)
    assert r.status_code == 201 and r.json()["name"] == "Weekly security"
    sched = r.json()["id"]
    job_id = client.post(f"/api/schedules/{sched}/run", headers=HDR).json()["id"]
    job = client.get(f"/api/jobs/{job_id}").json()
    assert job["name"] == "Weekly security · Security patch" and job["trigger"] == "schedule:Weekly security"
    assert client.post("/api/schedules", json={"name": "   ", "cron": "0 2 * * 0", "kind": "scan",
                                               "params": {"all_hosts": True}}, headers=HDR).status_code == 422
    assert client.post("/api/schedules", json={"name": "s" * 101, "cron": "0 2 * * 0", "kind": "scan",
                                               "params": {"all_hosts": True}}, headers=HDR).status_code == 422
    default = next(s for s in client.get("/api/schedules").json() if s["kind"] == "scan")
    job_id = client.post(f"/api/schedules/{default['id']}/run", headers=HDR).json()["id"]
    assert client.get(f"/api/jobs/{job_id}").json()["name"] == "Daily scan (all hosts)"
    for _ in range(100):  # let the queued jobs finish before the app shuts down
        if all(j["status"] not in ("queued", "running") for j in client.get("/api/jobs").json()):
            break
        time.sleep(0.02)
