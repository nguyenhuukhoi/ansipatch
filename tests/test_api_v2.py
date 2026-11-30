"""v2 HTTP API: rollback preview/start (incl. dnf refusal), job links, /etc archive download, reboot jobs, settings."""
import sys
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.auth import hash_password
from app.checkpoints import archive_relpath
from app.main import create_app, open_db
from app.models import JobIn, ScheduleIn
from conftest import CHANGED, CHECKPOINT_MARKER, make_patch_job

HDR = {"X-Requested-With": "ansipatch"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "ansible_runner", None)  # jobs fail cleanly, nothing runs
    db = open_db(tmp_path)
    db.create_user("admin", hash_password("pw-123456"), must_change=False)
    db.close()
    with TestClient(create_app(tmp_path)) as c:
        assert c.post("/api/login", json={"username": "admin", "password": "pw-123456"}).status_code == 200
        yield c


def wait_done(client, job_id):
    for _ in range(200):
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] not in ("queued", "running"):
            return job
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} still {job['status']}")


def seed(client, **kw):
    db = client.app.state.db
    return make_patch_job(db, [
        {"name": "web1", "changed": CHANGED, "checkpoint": CHECKPOINT_MARKER},
        {"name": "web2", "changed": CHANGED[:2], "checkpoint": CHECKPOINT_MARKER},
        {"name": "rhel1", "pkg_mgr": "dnf", "os": "Rocky Linux 9.4",
         "changed": [{"name": "openssl.x86_64", "from": "1:3.0.7-24.el9", "to": "1:3.0.7-27.el9"}],
         "checkpoint": dict(CHECKPOINT_MARKER, pkg_mgr="dnf", os="Rocky Linux 9.4",
                            manifest=["openssl.x86_64=1:3.0.7-24.el9"])},
    ], **kw)


# ----------------------------------------------------------------------------- rollback
def test_rollback_preview(client):
    job_id, ids = seed(client)
    r = client.get(f"/api/jobs/{job_id}/rollback-preview")
    assert r.status_code == 200
    pv = r.json()
    hosts = {h["host_name"]: h for h in pv["hosts"]}
    assert pv["exclude_patterns"] == ["postgresql*", "mysql*", "mariadb*"] and pv["warnings"]
    assert sorted(pv["eligible_hosts"]) == sorted([ids["web1"], ids["web2"], ids["rhel1"]])  # 2.6: dnf too
    actions = {i["name"]: i["action"] for i in hosts["web1"]["items"]}
    assert actions["postgresql-16"] == "excluded" and actions["linux-image-generic"] == "kernel"
    assert hosts["rhel1"]["pkg_mgr"] == "dnf" and hosts["rhel1"]["items"][0]["snapshot_source"] == "repo"
    sub = client.get(f"/api/jobs/{job_id}/rollback-preview", params={"host_id": [ids["web2"]]}).json()
    assert [h["host_name"] for h in sub["hosts"]] == ["web2"]
    assert client.get("/api/jobs/999/rollback-preview").status_code == 404


def test_rollback_refuses_an_explicitly_selected_host_that_is_not_eligible(client):
    job_id, ids = seed(client)
    client.app.state.db.execute("UPDATE checkpoints SET pkg_mgr = 'zypper' WHERE host_name = 'rhel1'")
    r = client.post(f"/api/jobs/{job_id}/rollback", json={"hosts": [ids["web1"], ids["rhel1"]]}, headers=HDR)
    assert r.status_code == 400
    assert "rhel1: unsupported package manager 'zypper'" in r.json()["detail"] and "web1" not in r.json()["detail"]
    assert client.get("/api/jobs", params={"kind": "rollback"}).json() == []  # nothing was queued


def test_rollback_create_links_and_plan(client):
    job_id, ids = seed(client)
    assert client.post(f"/api/jobs/{job_id}/rollback", json={"bogus": 1}, headers=HDR).status_code == 422
    assert client.post(f"/api/jobs/{job_id}/rollback", json={}).status_code == 403  # CSRF header required
    r = client.post(f"/api/jobs/{job_id}/rollback",
                    json={"dry_run": True, "reboot": "if-required", "serial": 2, "restart_services": False}, headers=HDR)
    assert r.status_code == 201
    body = r.json()
    assert body["skipped"] == []  # 2.6: the dnf host is rolled back too
    rb = wait_done(client, body["id"])
    assert rb["kind"] == "rollback" and rb["source_job_id"] == job_id
    assert sorted(rb["params"].pop("hosts")) == sorted(ids.values())
    assert rb["params"] == {"source_job_id": job_id, "dry_run": True,
                            "restart_services": False, "reboot": "if-required", "serial": 2}
    assert rb["source_job"]["id"] == job_id and rb["source_job"]["kind"] == "patch"
    plans = {h["host_name"]: h["plan"] for h in rb["hosts"]}
    assert set(plans) == {"web1", "web2", "rhel1"}
    assert plans["rhel1"][0]["name"] == "openssl.x86_64" and plans["rhel1"][0]["snapshot"] is None
    assert [i["name"] for i in plans["web2"] if i["action"] == "downgrade"] == ["curl", "libcurl4t64"]
    assert "ansible-runner is not installed" in rb["summary"]["error"]  # no ansible here: clean failure

    src = client.get(f"/api/jobs/{job_id}").json()
    assert src["rollback_available"] is True and src["rollback_reason"] is None
    assert [r["id"] for r in src["rollbacks"]] == [body["id"]] and src["rollbacks"][0]["dry_run"] is True
    assert {c["host_name"] for c in src["checkpoints"]} == {"web1", "web2", "rhel1"}
    assert "manifest" not in src["checkpoints"][0]
    listed = client.get("/api/jobs", params={"kind": "rollback"}).json()
    assert [j["id"] for j in listed] == [body["id"]]


def test_rollback_refused_for_dry_run_scan_and_running_jobs(client):
    dry_id, _ = seed(client, dry_run=True)
    r = client.post(f"/api/jobs/{dry_id}/rollback", json={}, headers=HDR)
    assert r.status_code == 400 and "dry run" in r.json()["detail"]
    src = client.get(f"/api/jobs/{dry_id}").json()
    assert src["rollback_available"] is False and "dry run" in src["rollback_reason"]

    client.post("/api/hosts", json={"name": "solo", "address": "198.51.100.9"}, headers=HDR)
    scan_id = client.post("/api/jobs", json={"kind": "scan", "params": {"all_hosts": True}}, headers=HDR).json()["id"]
    wait_done(client, scan_id)
    assert client.post(f"/api/jobs/{scan_id}/rollback", json={}, headers=HDR).status_code == 400
    assert "checkpoints" not in client.get(f"/api/jobs/{scan_id}").json()


def test_rollback_nothing_to_do(client):
    db = client.app.state.db
    job_id, _ = make_patch_job(db, [{"name": "k1", "changed": CHANGED[3:5], "checkpoint": CHECKPOINT_MARKER}])
    r = client.post(f"/api/jobs/{job_id}/rollback", json={}, headers=HDR)
    assert r.status_code == 400 and "nothing to roll back" in r.json()["detail"]


def test_download_etc_archive(client, tmp_path):
    job_id, ids = seed(client)
    db = client.app.state.db
    rel = archive_relpath(job_id, "web1")
    (tmp_path / rel).parent.mkdir(parents=True)
    (tmp_path / rel).write_bytes(b"\x1f\x8b fake tar")
    db.execute("UPDATE checkpoints SET etc_archive_path = ?, etc_archive_size = 12 WHERE host_name = 'web1'", (rel,))
    cps = {c["host_name"]: c for c in client.get(f"/api/jobs/{job_id}").json()["checkpoints"]}
    r = client.get(f"/api/checkpoints/{cps['web1']['id']}/etc")
    assert r.status_code == 200 and r.content == b"\x1f\x8b fake tar"
    assert "etc-web1-job" in r.headers["content-disposition"]
    # 2.4: a download, never rendered; contains secrets, so never cached either
    assert r.headers["content-disposition"].startswith("attachment;")
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["cache-control"] == "no-store"
    assert client.get(f"/api/checkpoints/{cps['web2']['id']}/etc").status_code == 404  # no archive kept
    db.execute("UPDATE checkpoints SET etc_archive_path = '../ansipatch.db' WHERE host_name = 'web2'")
    assert client.get(f"/api/checkpoints/{cps['web2']['id']}/etc").status_code == 404  # path escape refused
    assert client.get("/api/checkpoints/999/etc").status_code == 404
    client.post("/api/logout", headers=HDR)
    assert client.get(f"/api/checkpoints/{cps['web1']['id']}/etc").status_code == 401


# ----------------------------------------------------------------------------- reboot jobs
def test_reboot_job_params_validation():
    junk = {"all_hosts": True, "mode": "packages", "packages": [], "reboot": "always", "dry_run": True, "serial": 3}
    job = JobIn(kind="reboot", params=junk)  # patch-only options are ignored, not validated
    assert job.params.for_kind("reboot") == {"hosts": [], "groups": [], "all_hosts": True, "serial": 3,
                                             "force": False}
    # 2.8: force (reboot only) is kept for reboot jobs and dropped for the other kinds
    forced = JobIn(kind="reboot", params=dict(junk, force=True))
    assert forced.params.for_kind("reboot") == {"hosts": [], "groups": [], "all_hosts": True, "serial": 3,
                                                "force": True}
    assert "force" not in forced.params.for_kind("scan")
    assert "force" not in JobIn(kind="patch", params={"all_hosts": True, "force": True}).params.for_kind("patch")
    with pytest.raises(ValueError):
        JobIn(kind="reboot", params={"all_hosts": True, "force": "maybe"})
    with pytest.raises(ValueError):
        JobIn(kind="patch", params=junk)  # ... but still enforced for patch
    with pytest.raises(ValueError):
        JobIn(kind="reboot", params={"serial": 1})  # targets are required for every kind
    with pytest.raises(ValueError):
        JobIn(kind="reboot", params={"all_hosts": True, "serial": 0})
    with pytest.raises(ValueError):
        JobIn(kind="rollback", params={"all_hosts": True})  # rollbacks only via /jobs/{id}/rollback
    with pytest.raises(ValueError):
        ScheduleIn(name="x", cron="0 6 * * *", kind="patch", params={"all_hosts": True, "mode": "packages"})


def test_reboot_job_api(client):
    client.post("/api/groups", json={"name": "lab"}, headers=HDR)
    for name in ("r1", "r2"):
        client.post("/api/hosts", json={"name": name, "address": "198.51.100.1", "groups": ["lab"]}, headers=HDR)
    r = client.post("/api/jobs", json={"kind": "reboot", "params": {
        "groups": ["lab"], "mode": "packages", "reboot": "always", "autoremove": True, "serial": 2}}, headers=HDR)
    assert r.status_code == 201
    job = wait_done(client, r.json()["id"])
    assert job["kind"] == "reboot" and job["params"] == {"hosts": [], "groups": ["lab"], "all_hosts": False,
                                                         "serial": 2, "force": False}
    assert job["host_count"] == 2 and job["status"] == "failed"  # no ansible-runner in the test env
    assert "checkpoints" not in job and "source_job" not in job
    assert client.post("/api/jobs", json={"kind": "reboot", "params": {"groups": ["none"]}}, headers=HDR).status_code == 400
    assert [j["id"] for j in client.get("/api/jobs", params={"kind": "reboot"}).json()] == [job["id"]]
    # 2.6: reboots can be scheduled (targets + serial only)
    r = client.post("/api/schedules", json={"name": "x", "cron": "0 6 * * *", "kind": "reboot",
                                            "params": {"all_hosts": True, "mode": "all", "serial": 2}}, headers=HDR)
    assert r.status_code == 201
    assert r.json()["params"] == {"hosts": [], "groups": [], "all_hosts": True, "serial": 2, "force": False}
    # 2.8: a reboot schedule keeps force (POST and PUT)
    sid = r.json()["id"]
    r = client.put(f"/api/schedules/{sid}", json={"name": "x", "cron": "0 6 * * *", "kind": "reboot",
                                                   "params": {"all_hosts": True, "serial": 2, "force": True}}, headers=HDR)
    assert r.status_code == 200 and r.json()["params"]["force"] is True
    r = client.post("/api/schedules", json={"name": "y", "cron": "0 7 * * *", "kind": "reboot",
                                            "params": {"all_hosts": True, "force": True}}, headers=HDR)
    assert r.status_code == 201 and r.json()["params"] == {"hosts": [], "groups": [], "all_hosts": True,
                                                           "serial": 1, "force": True}
    r = client.post("/api/jobs", json={"kind": "reboot", "params": {"groups": ["lab"], "force": True}}, headers=HDR)
    assert r.status_code == 201 and client.get(f"/api/jobs/{r.json()['id']}").json()["params"]["force"] is True


# ----------------------------------------------------------------------------- settings
def test_v2_settings(client):
    cfg = client.get("/api/settings").json()
    assert cfg["rollback_exclude"] == "postgresql*, mysql*, mariadb*"
    assert cfg["checkpoint_retention_days"] == 90 and cfg["reboot_timeout"] == 600
    r = client.put("/api/settings", json={"rollback_exclude": " postgresql* ,mysql*  redis-server ",
                                          "checkpoint_retention_days": 30, "reboot_timeout": 900}, headers=HDR)
    assert r.status_code == 200
    assert r.json()["rollback_exclude"] == "postgresql*, mysql*, redis-server"
    assert r.json()["checkpoint_retention_days"] == 30 and r.json()["reboot_timeout"] == 900
    assert client.put("/api/settings", json={"rollback_exclude": "foo;rm -rf"}, headers=HDR).status_code == 422
    assert client.put("/api/settings", json={"checkpoint_retention_days": 0}, headers=HDR).status_code == 422
    assert client.put("/api/settings", json={"reboot_timeout": 10}, headers=HDR).status_code == 422
    assert client.put("/api/settings", json={"rollback_exclude": ""}, headers=HDR).json()["rollback_exclude"] == ""


def test_snapshot_lookup_setting(client):
    assert client.get("/api/settings").json()["snapshot_lookup"] == "launchpad"
    assert client.put("/api/settings", json={"snapshot_lookup": "off"}, headers=HDR).json()["snapshot_lookup"] == "off"
    assert client.put("/api/settings", json={"snapshot_lookup": "dns"}, headers=HDR).status_code == 422
    assert client.put("/api/settings", json={"snapshot_lookup": "launchpad"}, headers=HDR).status_code == 200
    assert client.get("/api/settings").json()["snapshot_lookup"] == "launchpad"


def test_preview_items_carry_snapshot_source(client):
    job_id, _ = seed(client)
    hosts = {h["host_name"]: h for h in client.get(f"/api/jobs/{job_id}/rollback-preview").json()["hosts"]}
    items = {i["name"]: i for i in hosts["web1"]["items"]}
    assert items["curl"]["snapshot_source"] == "install-time" and items["curl"]["snapshot"]
    assert items["postgresql-16"]["snapshot_source"] is None  # excluded: no snapshot at all


def test_host_with_active_job_cannot_be_edited_or_deleted(client):
    """F-04: a queued/running job reads the host's connection data at start and writes results by id."""
    db = client.app.state.db
    r = client.post("/api/hosts", json={"name": "web9", "address": "192.0.2.9", "ssh_user": "ubuntu"}, headers=HDR)
    host_id = r.json()["id"]
    job_id = db.create_job("patch", {"hosts": [host_id]}, [db.get_host(host_id)])  # queued, never dispatched
    body = {"name": "web9", "address": "192.0.2.99", "ssh_user": "ubuntu"}
    r = client.put(f"/api/hosts/{host_id}", json=body, headers=HDR)
    assert r.status_code == 409 and r.json()["detail"] == (
        f"web9 is in job #{job_id} (patch, queued) - wait until it finished or cancel it")
    assert client.delete(f"/api/hosts/{host_id}", headers=HDR).status_code == 409
    ini = "[web]\nweb9 ansible_host=192.0.2.77\n"
    r = client.post("/api/hosts/import", json={"content": ini, "update_existing": True}, headers=HDR).json()
    assert r["updated"] == [] and any(e.startswith("web9: not updated - web9 is in job #") for e in r["errors"])
    assert db.get_host(host_id)["address"] == "192.0.2.9"
    db.mark_job_running(job_id)
    assert client.put(f"/api/hosts/{host_id}", json=body, headers=HDR).status_code == 409
    db.finish_job(job_id, "success", {})
    assert client.put(f"/api/hosts/{host_id}", json=body, headers=HDR).status_code == 200
    assert client.delete(f"/api/hosts/{host_id}", headers=HDR).status_code == 200
    assert client.delete(f"/api/hosts/{host_id}", headers=HDR).status_code == 404


# ----------------------------------------------------------------------------- 2.7 review F-22 fingerprint
def test_preview_fingerprint_binds_the_rollback_to_what_was_approved(client):
    job_id, ids = seed(client)
    pv = client.get(f"/api/jobs/{job_id}/rollback-preview").json()
    assert len(pv["fingerprint"]) == 64 and len(pv["fingerprint_fs"]) == 64 and pv["fingerprint"] != pv["fingerprint_fs"]
    again = client.get(f"/api/jobs/{job_id}/rollback-preview").json()
    assert again["fingerprint"] == pv["fingerprint"]  # stable while nothing changed
    sub = client.get(f"/api/jobs/{job_id}/rollback-preview", params={"host_id": [ids["web2"]]}).json()
    assert sub["fingerprint"] is None  # only a preview of the whole job can be approved
    assert client.post(f"/api/jobs/{job_id}/rollback", json={"fingerprint": "nothex"}, headers=HDR).status_code == 422

    # the exclusions change between preview and POST: tzdata leaves the plan -> 409 + new preview
    client.put("/api/settings", json={"rollback_exclude": "postgresql*, tzdata"}, headers=HDR)
    r = client.post(f"/api/jobs/{job_id}/rollback", json={"dry_run": True, "fingerprint": pv["fingerprint"]},
                    headers=HDR)
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert "changed since the preview" in detail["error"] and detail["preview"]["fingerprint"] != pv["fingerprint"]
    web1 = next(h for h in detail["preview"]["hosts"] if h["host_name"] == "web1")
    assert {i["name"]: i["action"] for i in web1["items"]}["tzdata"] == "excluded"
    assert client.get("/api/jobs", params={"kind": "rollback"}).json() == []  # nothing queued

    # with the new fingerprint (a subset of hosts is fine) it starts
    r = client.post(f"/api/jobs/{job_id}/rollback", json={"dry_run": True, "hosts": [ids["web2"]],
                                                          "fingerprint": detail["preview"]["fingerprint"]}, headers=HDR)
    assert r.status_code == 201
    rb = client.get(f"/api/jobs/{r.json()['id']}").json()
    assert "fingerprint" not in rb["params"] and "allow_drift" not in rb["params"]
    plan = rb["hosts"][0]["plan"]
    assert {i["name"]: i["from"] for i in plan if i["action"] == "downgrade"}["curl"] == "8.5.0-2ubuntu10.16"


def test_fs_fingerprint_and_scheduled_rollback_check(client):
    job_id, ids = seed(client)
    pv = client.get(f"/api/jobs/{job_id}/rollback-preview").json()
    run_at = (datetime.now(timezone.utc) + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    r = client.post(f"/api/jobs/{job_id}/rollback", json={"method": "fs", "fingerprint": pv["fingerprint"],
                                                          "run_at": run_at}, headers=HDR)
    assert r.status_code == 409  # the packages fingerprint does not approve a filesystem rollback
    client.put("/api/settings", json={"rollback_exclude": "tzdata"}, headers=HDR)
    r = client.post(f"/api/jobs/{job_id}/rollback", json={"fingerprint": pv["fingerprint"], "run_at": run_at},
                    headers=HDR)
    assert r.status_code == 409 and isinstance(r.json()["detail"]["preview"]["hosts"], list)


def test_allow_drift_reaches_the_playbook():
    from app.runner import build_extravars
    job = {"id": 5, "kind": "rollback", "params": {"allow_drift": True}}
    settings = {"apt_lock_timeout": 300}
    assert build_extravars(job, settings)["allow_drift"] is True
    assert build_extravars(dict(job, params={}), settings)["allow_drift"] is False


def test_jobs_list_total_count_header(client):
    """Um-16 (2.7): the Jobs pager shows "x-y of N" - X-Total-Count counts every job matching the filters."""
    db = client.app.state.db
    patch_id, ids = seed(client)
    hosts = [db.get_host(i) for i in ids.values()]
    names = ["nightly scan", "nightly scan", "weekly scan"]
    scan_ids = [db.create_job("scan", {"all_hosts": True}, hosts, name=n) for n in names]
    r = client.get("/api/jobs", params={"limit": 2})
    assert r.status_code == 200 and len(r.json()) == 2 and r.headers["X-Total-Count"] == "4"
    r = client.get("/api/jobs", params={"limit": 2, "offset": 2})
    assert [j["id"] for j in r.json()] == [scan_ids[0], patch_id] and r.headers["X-Total-Count"] == "4"
    assert client.get("/api/jobs", params={"kind": "scan"}).headers["X-Total-Count"] == "3"
    assert client.get("/api/jobs", params={"kind": "scan", "q": "nightly"}).headers["X-Total-Count"] == "2"
    assert client.get("/api/jobs", params={"q": f"#{patch_id}"}).headers["X-Total-Count"] == "1"
    assert client.get("/api/jobs", params={"status": "success"}).headers["X-Total-Count"] == "1"
    assert client.get("/api/jobs", params={"host_id": ids["web1"], "kind": "patch"}).headers["X-Total-Count"] == "1"
    r = client.get("/api/jobs", params={"kind": "reboot"})
    assert r.json() == [] and r.headers["X-Total-Count"] == "0"
