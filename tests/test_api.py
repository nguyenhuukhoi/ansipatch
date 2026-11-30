"""HTTP API tests with FastAPI's TestClient (no ansible needed: ansible_runner is made unimportable)."""
import sys
import time

import pytest
from fastapi.testclient import TestClient

from app.auth import ensure_admin, hash_password, verify_password
from app.main import create_app, open_db

HDR = {"X-Requested-With": "ansipatch"}
PASSWORD = "initial-pass-123"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "ansible_runner", None)  # "import ansible_runner" -> ImportError
    db = open_db(tmp_path)
    db.create_user("admin", hash_password(PASSWORD), must_change=True)
    db.close()
    with TestClient(create_app(tmp_path)) as c:
        yield c


def login(c, password=PASSWORD):
    return c.post("/api/login", json={"username": "admin", "password": password})


def ready(c):
    """Log in and get past the forced password change."""
    assert login(c).status_code == 200
    r = c.post("/api/password", json={"current_password": PASSWORD, "new_password": "brand-new-pass"}, headers=HDR)
    assert r.status_code == 200
    return c


def test_ensure_admin_first_run(db, capsys):
    password = ensure_admin(db)
    assert password and password not in capsys.readouterr().out  # 2.7 (F-31): in data/initial-password.txt
    user = db.get_user("admin")
    assert user["must_change"] == 1 and verify_password(password, user["password_hash"])
    assert ensure_admin(db) is None


def test_password_hashing():
    stored = hash_password("s3cret")
    assert stored.startswith("pbkdf2_sha256$") and verify_password("s3cret", stored)
    assert not verify_password("wrong", stored)
    assert not verify_password("s3cret", "garbage")


def test_auth_flow(client):
    assert client.get("/api/hosts").status_code == 401
    assert client.get("/api/me").status_code == 401
    assert login(client, "wrong").status_code == 401
    r = login(client)
    assert r.status_code == 200 and r.json()["must_change"] is True
    assert client.get("/api/hosts").status_code == 403  # forced password change first
    assert client.post("/api/password", json={"current_password": "nope", "new_password": "brand-new-pass"},
                       headers=HDR).status_code == 400
    assert client.post("/api/password", json={"current_password": PASSWORD, "new_password": "brand-new-pass"}
                       ).status_code == 403  # missing CSRF header
    assert client.post("/api/password", json={"current_password": PASSWORD, "new_password": "brand-new-pass"},
                       headers=HDR).status_code == 200
    assert client.get("/api/hosts").status_code == 200
    assert client.get("/api/me").json() == {"username": "admin", "must_change": False}
    assert client.post("/api/logout", headers=HDR).status_code == 200
    assert client.get("/api/hosts").status_code == 401


def test_static_ui_is_public(client):
    r = client.get("/")
    assert r.status_code == 200 and "AnsiPatch" in r.text
    assert client.get("/static/app.js").status_code == 200


def test_cache_busting(client):
    """Review 25/11 §2.7: index.html loaded app.js?v=1.0.0 forever and /static had no Cache-Control."""
    from app import __version__

    r = client.get("/")
    assert r.headers["cache-control"] == "no-cache"
    assert f"/static/app.js?v={__version__}" in r.text and f"/static/style.css?v={__version__}" in r.text
    assert "__ANSIPATCH_VERSION__" not in r.text
    for path in ("/static/app.js", "/static/style.css", "/static/index.html"):
        static = client.get(path)
        assert static.status_code == 200 and static.headers["cache-control"] == "no-cache", path
        assert static.headers.get("etag")  # revalidation answers 304
        assert client.get(path, headers={"If-None-Match": static.headers["etag"]}).status_code == 304
    # one version source (app/__init__.py): the UI reads it from the meta tag "/" fills in
    assert f'<meta name="ansipatch-version" content="{__version__}">' in r.text
    app_js = client.get("/static/app.js").text
    assert 'const VERSION = "' not in app_js and 'meta[name="ansipatch-version"]' in app_js


def test_hosts_crud_and_import(client):
    ready(client)
    # v3: groups must exist before hosts can use them
    r = client.post("/api/hosts", json={"name": "lab-netbox", "address": "192.0.2.91", "groups": ["lab"]}, headers=HDR)
    assert r.status_code == 400 and "unknown group(s): lab" in r.json()["detail"]
    for group in ("lab", "netbox"):
        assert client.post("/api/groups", json={"name": group}, headers=HDR).status_code == 201
    r = client.post("/api/hosts", json={"name": "lab-netbox", "address": "192.0.2.91", "groups": ["lab"]}, headers=HDR)
    assert r.status_code == 201
    host = r.json()
    assert host["ssh_user"] == "ubuntu"  # settings.default_ssh_user
    assert client.post("/api/hosts", json={"name": "lab-netbox", "address": "x"}, headers=HDR).status_code == 409
    assert client.post("/api/hosts", json={"name": "bad name", "address": "x"}, headers=HDR).status_code == 422
    r = client.put(f"/api/hosts/{host['id']}", json={"name": "lab-netbox", "address": "192.0.2.91",
                                                     "ssh_user": "root", "groups": ["lab", "netbox"]}, headers=HDR)
    assert r.status_code == 200 and r.json()["groups"] == ["lab", "netbox"]
    assert client.get(f"/api/hosts/{host['id']}/updates").json() == []

    ini = "[lab]\nlab-netbox ansible_host=192.0.2.91\nlab-grafana ansible_host=192.0.2.93\nbad!name\n"
    r = client.post("/api/hosts/import", json={"content": ini, "group": "imported"}, headers=HDR)
    body = r.json()
    assert body["created"] == ["lab-grafana"] and body["skipped"] == ["lab-netbox"] and len(body["errors"]) == 1
    r = client.post("/api/hosts/import", json={"content": ini, "update_existing": True}, headers=HDR)
    assert set(r.json()["updated"]) == {"lab-netbox", "lab-grafana"}
    hosts = {h["name"]: h for h in client.get("/api/hosts").json()}
    assert hosts["lab-netbox"]["groups"] == ["lab", "netbox"]  # groups merged, not replaced
    assert hosts["lab-grafana"]["stale"] is True  # never scanned
    assert client.delete(f"/api/hosts/{host['id']}", headers=HDR).status_code == 200
    assert client.get(f"/api/hosts/{host['id']}").status_code == 404


def test_import_api_lists_rejected_lines_as_errors(client):
    ready(client)
    """Review 25/11 §2.10c: a line with stray tokens is an error, not a host 'bad'."""
    ini = "[lab]\nbad host name! ansible_host=198.51.100.5\nlab-ok ansible_host=198.51.100.6\n"
    body = client.post("/api/hosts/import", json={"content": ini}, headers=HDR).json()
    assert body["created"] == ["lab-ok"] and len(body["errors"]) == 1 and "line 2: host not imported" in body["errors"][0]
    assert [h["name"] for h in client.get("/api/hosts").json()] == ["lab-ok"]  # no host 'bad'
    r = client.post("/api/hosts/import", json={"content": "bad host name! ansible_host=198.51.100.5\n"}, headers=HDR)
    assert r.status_code == 400 and "line 1: host not imported" in r.json()["detail"]


def test_job_runs_and_fails_cleanly_without_ansible_runner(client):
    ready(client)
    assert client.post("/api/jobs", json={"kind": "scan", "params": {"groups": ["none"]}}, headers=HDR).status_code == 400
    assert client.post("/api/jobs", json={"kind": "scan", "params": {}}, headers=HDR).status_code == 422
    assert client.post("/api/jobs", json={"kind": "patch", "params": {"all_hosts": True, "mode": "packages"}},
                       headers=HDR).status_code == 422
    client.post("/api/hosts", json={"name": "h1", "address": "198.51.100.1"}, headers=HDR)
    r = client.post("/api/jobs", json={"kind": "patch", "params": {"all_hosts": True, "mode": "packages",
                                                                   "packages": ["openssl"], "dry_run": True}}, headers=HDR)
    assert r.status_code == 201
    job_id = r.json()["id"]
    for _ in range(100):
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] not in ("queued", "running"):
            break
        time.sleep(0.05)
    assert job["status"] == "failed"
    assert "ansible-runner is not installed" in job["summary"]["error"]
    assert job["hosts"][0]["status"] == "failed"
    assert job["params"]["packages"] == ["openssl"]
    events = client.get(f"/api/jobs/{job_id}/events").json()
    assert events[0]["event_type"] == "ansipatch_start" and events[-1]["event_type"] == "ansipatch_finished"

    with client.websocket_connect(f"/ws/jobs/{job_id}") as ws:  # finished job: replay + final status
        messages = []
        while True:
            msg = ws.receive_json()
            messages.append(msg)
            if msg["type"] == "job":
                break
    assert [m["type"] for m in messages].count("event") == len(events)
    assert messages[-1]["status"] == "failed"
    r = client.post(f"/api/jobs/{job_id}/cancel", headers=HDR)  # finished job: nothing to cancel
    assert r.status_code == 409 and "already finished (failed)" in r.json()["detail"]
    assert client.post("/api/jobs/9999/cancel", headers=HDR).status_code == 404
    dash = client.get("/api/dashboard").json()
    assert dash["tiles"]["hosts"] == 1 and dash["last_problem_job"]["id"] == job_id
    assert len(dash["job_history"]) == 14 and dash["job_history"][-1]["failed"] == 1


def test_dashboard_attention_order_and_total(client):
    """UI test UM-2: unreachable, then security updates (by count), then reboot required, then stale -
    a host that only needs a reboot is no longer pushed off by hosts with more security updates;
    attention_total says when the list of 10 is cut."""
    ready(client)
    db = client.app.state.db

    def host(name, sec=0, other=0, reboot=False, scanned=True, unreachable=False):
        hid = client.post("/api/hosts", json={"name": name, "address": "192.0.2.10"}, headers=HDR).json()["id"]
        if scanned:
            updates = ([{"name": f"s{i}", "is_security": True} for i in range(sec)]
                       + [{"name": f"o{i}", "is_security": False} for i in range(other)])
            db.apply_host_result(hid, {"reboot_required": reboot, "pkg_mgr": "apt", "updates": updates})
        if unreachable:
            db.touch_host_contact(hid, False, "ssh: connect timed out")
        return hid

    for i in range(1, 9):  # 8 hosts with 1..8 security updates
        host(f"sec{i}", sec=i)
    host("rb-big", other=30, reboot=True)
    host("rb-small", other=1, reboot=True)
    host("down", sec=2, unreachable=True)
    host("never-scanned", scanned=False)
    host("clean")
    dash = client.get("/api/dashboard").json()
    names = [x["name"] for x in dash["attention"]]
    assert names == ["down", "sec8", "sec7", "sec6", "sec5", "sec4", "sec3", "sec2", "sec1", "rb-big"]
    assert dash["attention_total"] == 12  # rb-small and never-scanned are cut, "clean" never listed
    assert dash["tiles"]["reboot_required"] == 2


def test_websocket_requires_session(client):
    with pytest.raises(Exception):
        with client.websocket_connect("/ws/jobs/1") as ws:
            ws.receive_json()


def test_schedules(client):
    ready(client)
    default = client.get("/api/schedules").json()
    assert len(default) == 1 and default[0]["next_run_at"]
    bad = {"name": "x", "cron": "0 6 1 * 1", "kind": "scan", "params": {"all_hosts": True}}
    assert client.post("/api/schedules", json=bad, headers=HDR).status_code == 422
    good = {"name": "Weekly patch", "cron": "0  2 * * 0", "kind": "patch",
            "params": {"groups": ["lab"], "mode": "security", "reboot": "if-required"}, "enabled": True}
    r = client.post("/api/schedules", json=good, headers=HDR)
    assert r.status_code == 201
    sched = r.json()
    assert sched["cron"] == "0 2 * * 0" and sched["next_run_at"]
    good["enabled"] = False
    r = client.put(f"/api/schedules/{sched['id']}", json=good, headers=HDR)
    assert r.json()["enabled"] is False and r.json()["next_run_at"] is None
    assert client.post(f"/api/schedules/{sched['id']}/run", headers=HDR).status_code == 400  # no host in "lab"
    preview = client.post("/api/schedules/preview", json={"cron": "*/30 * * * *"}, headers=HDR).json()
    assert preview["valid"] and len(preview["next_runs"]) == 3
    assert client.post("/api/schedules/preview", json={"cron": "nope"}, headers=HDR).json()["valid"] is False
    assert client.delete(f"/api/schedules/{sched['id']}", headers=HDR).status_code == 200


def test_settings(client, tmp_path):
    ready(client)
    assert client.get("/api/settings").json()["max_concurrent_jobs"] == 2
    r = client.put("/api/settings", json={"max_concurrent_jobs": 3, "stale_days": 3}, headers=HDR)
    assert r.json()["max_concurrent_jobs"] == 3 and r.json()["stale_days"] == 3
    assert client.put("/api/settings", json={"ssh_key_path": str(tmp_path / "missing")}, headers=HDR).status_code == 400
    key = tmp_path / "id_ed25519"
    key.write_text("dummy")
    assert client.put("/api/settings", json={"ssh_key_path": str(key)}, headers=HDR).status_code == 200
    assert client.put("/api/settings", json={"max_concurrent_jobs": 0}, headers=HDR).status_code == 422
    assert client.put("/api/settings", json={"unknown": 1}, headers=HDR).status_code == 422
    assert "python" in client.get("/api/system").json()


def test_import_expansion_budget_is_a_400(client):
    """2.7 review F-21: nothing is imported when the inventory would expand too far."""
    ready(client)
    r = client.post("/api/hosts/import", json={"content": "ok-host\nweb[1:999999]\n"}, headers=HDR)
    assert r.status_code == 400 and "expands to 999999 hosts" in r.json()["detail"]
    assert client.get("/api/hosts").json() == []


# --------------------------------------------------------------------------- 2.7 review F-30
@pytest.mark.parametrize("args", [
    "", "-o StrictHostKeyChecking=accept-new", "-oStrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null",
    "-o ProxyJump=admin@bastion:2222 -o ConnectTimeout=10 -o serveraliveinterval=30",
    "-o ControlMaster=auto -o ControlPersist=60s -o ControlPath=/tmp/ap-%C",
])
def test_ssh_common_args_allowed(client, args):
    ready(client)
    r = client.put("/api/settings", json={"ssh_common_args": args}, headers=HDR)
    assert r.status_code == 200 and r.json()["ssh_common_args"] == args


@pytest.mark.parametrize("args, token", [
    ("-o ProxyCommand=nc %h %p", "-o ProxyCommand=nc"),
    ("-o StrictHostKeyChecking=no -oLocalCommand=id", "-oLocalCommand=id"),
    ("-o PermitLocalCommand=yes", "PermitLocalCommand"),
    ("-F /tmp/evil_config", "'-F'"),
    ("-o", "needs a Key=Value"),
    ("-o StrictHostKeyChecking", "Key=Value"),
    ("-o 'KnownHostsCommand=/bin/sh -c x'", "KnownHostsCommand"),
])
def test_ssh_common_args_refused(client, args, token):
    ready(client)
    r = client.put("/api/settings", json={"ssh_common_args": args}, headers=HDR)
    assert r.status_code == 422 and token in str(r.json()["detail"])
    assert client.get("/api/settings").json()["ssh_common_args"] == "-o StrictHostKeyChecking=accept-new"


# --------------------------------------------------------------------------- 2.7 review F-35 / F-36
def test_job_filters_are_validated_and_hosts_come_back_annotated(client):
    ready(client)
    assert client.get("/api/jobs", params={"kind": "bogus"}).status_code == 422
    assert client.get("/api/jobs", params={"status": "done"}).status_code == 422
    assert client.get("/api/jobs", params={"kind": "etc-diff", "status": "canceled"}).status_code == 200
    created = client.post("/api/hosts", json={"name": "a1", "address": "192.0.2.10"}, headers=HDR)
    assert created.status_code == 201
    host = created.json()
    assert host["stale"] is True and host["unreachable"] is False and host["up_to_date"] is False
    updated = client.put(f"/api/hosts/{host['id']}", json={"name": "a1", "address": "192.0.2.11"}, headers=HDR).json()
    assert {"stale", "unreachable", "up_to_date"} <= set(updated) and updated["address"] == "192.0.2.11"


def test_kind_and_status_constants_are_the_single_source():
    from typing import get_args

    from app import models
    from app.db import FORM_JOB_KINDS, JOB_KINDS, JOB_STATUSES, SCHEDULE_KINDS
    from app.runner import PLAYBOOKS

    assert set(PLAYBOOKS) == set(JOB_KINDS)  # every job kind has a playbook (and nothing else)
    assert get_args(models.JobKind) == JOB_KINDS and get_args(models.JobStatus) == JOB_STATUSES
    assert get_args(models.JobIn.model_fields["kind"].annotation) == FORM_JOB_KINDS
    assert get_args(models.ScheduleIn.model_fields["kind"].annotation) == SCHEDULE_KINDS
    assert set(FORM_JOB_KINDS) <= set(SCHEDULE_KINDS) <= set(JOB_KINDS)
