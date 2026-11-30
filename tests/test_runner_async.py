"""Queue / dispatch / cancel / concurrency through the real app, with a fake ``ansible_runner``.

The fake follows the ansible-runner 2.x contract used by app/runner.py:
``run_async(**kwargs) -> (thread, runner)``; the thread calls ``event_handler`` per event and
polls ``cancel_callback``; ``runner.status`` / ``runner.rc`` are set when it ends.
"""
import json
import sys
import threading
import time
import types
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.auth import hash_password
from app.main import create_app, open_db

HDR = {"X-Requested-With": "ansipatch"}


class FakeAnsibleRunner:
    def __init__(self):
        self.calls = []
        self.gate = threading.Event()
        self.gate.set()
        self.slow = False
        self.start_events = False  # emit runner_on_start for every host first (hosts become "running")
        self.unreachable: set[str] = set()  # hosts the cleanup play cannot reach

    def module(self):
        mod = types.ModuleType("ansible_runner")
        mod.run_async = self.run_async
        return mod

    def run_async(self, **kw):
        self.calls.append(kw)
        runner = types.SimpleNamespace(status="running", rc=None)
        inventory = json.loads(Path(kw["inventory"]).read_text())

        def cleanup():  # ansible/cleanup.yml: one "Remove helper directories" result per host
            for host in inventory["all"]["hosts"]:
                if host in self.unreachable:  # a looped task: Ansible's summary msg + one result per item
                    items = [{"ansible_loop_var": "item", "item": f"/var/lib/ansipatch/jobs/{job}", "changed": False,
                              "unreachable": True, "skip_reason": f"Host {host} is unreachable",
                              "msg": f"Failed to connect to the host via ssh: ssh: connect to host {host} port 22: "
                                     "Connection timed out"} for job in ("1", "1-apt")]
                    kw["event_handler"]({"event": "runner_on_unreachable", "stdout": f"fatal: [{host}]: UNREACHABLE!",
                                         "event_data": {"host": host, "task": "Remove helper directories",
                                                        "res": {"changed": False, "msg": "All items completed",
                                                                "unreachable": True, "results": items}}})
                    continue
                kw["event_handler"]({"event": "runner_on_ok", "stdout": f"ok: [{host}]", "event_data": {
                    "host": host, "task": "Remove helper directories", "res": {"changed": True}}})
            runner.status, runner.rc = "successful", 0

        def work():
            self.gate.wait(10)
            if self.start_events:
                for host in inventory["all"]["hosts"]:
                    kw["event_handler"]({"event": "runner_on_start", "stdout": "", "event_data": {
                        "host": host, "task": "Upgrade packages"}})
            for host in inventory["all"]["hosts"]:
                for _ in range(40 if self.slow else 1):
                    if kw["cancel_callback"]():
                        runner.status, runner.rc = "canceled", 254
                        return
                    if self.slow:
                        time.sleep(0.05)
                result = {"kind": "scan", "pkg_mgr": "apt", "os": "Ubuntu 24.04", "kernel": "6.8",
                          "reboot_required": False, "warnings": [],
                          "updates": [{"name": "curl", "current_version": "1", "new_version": "2",
                                       "repo": "noble-security", "is_security": True}]}
                kw["event_handler"]({"event": "runner_on_ok", "stdout": f"ok: [{host}]", "event_data": {
                    "host": host, "task": "Collect pending updates",
                    "res": {"stdout": "ANSIPATCH_RESULT " + json.dumps(result)}}})
            kw["event_handler"]({"event": "playbook_on_stats", "stdout": "PLAY RECAP", "event_data": {
                "ok": {h: 5 for h in inventory["all"]["hosts"]}, "processed": {h: 1 for h in inventory["all"]["hosts"]}}})
            runner.status, runner.rc = "successful", 0

        thread = threading.Thread(target=cleanup if kw["playbook"] == "cleanup.yml" else work, daemon=True)
        thread.start()
        return thread, runner


@pytest.fixture
def env(tmp_path, monkeypatch):
    fake = FakeAnsibleRunner()
    monkeypatch.setitem(sys.modules, "ansible_runner", fake.module())
    db = open_db(tmp_path)
    db.create_user("admin", hash_password("pw-123456"), must_change=False)
    db.close()
    with TestClient(create_app(tmp_path)) as client:
        assert client.post("/api/login", json={"username": "admin", "password": "pw-123456"}).status_code == 200
        for name, addr, user in (("n1", "192.0.2.91", "ubuntu"), ("n2", "192.0.2.92", "root")):
            client.post("/api/hosts", json={"name": name, "address": addr, "ssh_user": user}, headers=HDR)
        yield client, fake, tmp_path


def wait_status(client, job_id, wanted, timeout=8.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in wanted:
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} stuck in {job['status']}")


def test_scan_job_through_fake_runner(env):
    client, fake, data_dir = env
    job_id = client.post("/api/jobs", json={"kind": "scan", "params": {"all_hosts": True}}, headers=HDR).json()["id"]
    job = wait_status(client, job_id, {"success", "partial", "failed"})
    assert job["status"] == "success", job
    assert {h["status"] for h in job["hosts"]} == {"ok"}

    kw = fake.calls[0]
    assert kw["playbook"] == "scan.yml" and Path(kw["project_dir"]).name == "ansible"
    assert kw["private_data_dir"] == str(data_dir / "jobs" / str(job_id))
    assert kw["extravars"]["ansipatch_job_id"] == job_id
    assert kw["envvars"]["ANSIBLE_HOST_KEY_CHECKING"] == "True" and kw["forks"] == 2
    inventory = json.loads(Path(kw["inventory"]).read_text())
    assert inventory["all"]["hosts"]["n1"] == {"ansible_host": "192.0.2.91", "ansible_user": "ubuntu",
                                               "ansible_port": 22, "ansible_become": True}
    assert inventory["all"]["hosts"]["n2"]["ansible_become"] is False

    hosts = {h["name"]: h for h in client.get("/api/hosts").json()}
    assert hosts["n1"]["updates_security"] == 1 and hosts["n1"]["last_scan_at"] and not hosts["n1"]["stale"]


def test_patch_job_passes_options(env):
    client, fake, _ = env
    params = {"hosts": [1], "mode": "security", "reboot": "if-required", "serial": 3, "dry_run": False}
    job_id = client.post("/api/jobs", json={"kind": "patch", "params": params}, headers=HDR).json()["id"]
    wait_status(client, job_id, {"success", "partial", "failed"})
    kw = fake.calls[0]
    assert kw["playbook"] == "patch.yml" and kw["forks"] == 3
    assert kw["extravars"]["patch_mode"] == "security" and kw["extravars"]["reboot_policy"] == "if-required"
    assert kw["extravars"]["packages"] == [] and kw["extravars"]["dry_run"] is False
    assert kw["timeout"] == 180 * 60


def test_concurrency_limit_and_queue(env):
    client, fake, _ = env
    client.put("/api/settings", json={"max_concurrent_jobs": 1}, headers=HDR)
    fake.gate.clear()  # first job blocks inside the runner thread
    first = client.post("/api/jobs", json={"kind": "scan", "params": {"hosts": [1]}}, headers=HDR).json()["id"]
    wait_status(client, first, {"running"})
    second = client.post("/api/jobs", json={"kind": "scan", "params": {"hosts": [2]}}, headers=HDR).json()["id"]
    time.sleep(0.3)
    assert client.get(f"/api/jobs/{second}").json()["status"] == "queued"
    fake.gate.set()
    assert wait_status(client, first, {"success"})["status"] == "success"
    assert wait_status(client, second, {"success"})["status"] == "success"


def test_scan_job_gets_packages_dir(env):
    client, fake, data_dir = env
    job_id = client.post("/api/jobs", json={"kind": "scan", "params": {"all_hosts": True}}, headers=HDR).json()["id"]
    wait_status(client, job_id, {"success", "partial", "failed"})
    pkg_dir = Path(fake.calls[0]["extravars"]["packages_dir"])
    assert pkg_dir == (data_dir / "jobs" / str(job_id) / "packages").resolve() and pkg_dir.is_dir()


def test_patch_job_gets_checkpoint_dir(env):
    client, fake, data_dir = env
    job_id = client.post("/api/jobs", json={"kind": "patch", "params": {"hosts": [1], "dry_run": True}},
                         headers=HDR).json()["id"]
    wait_status(client, job_id, {"success", "partial", "failed"})
    kw = fake.calls[0]
    ckpt = Path(kw["extravars"]["checkpoint_dir"])
    assert ckpt == (data_dir / "checkpoints" / str(job_id)).resolve() and ckpt.is_dir()
    assert kw["extravars"]["reboot_timeout"] == 600


def test_reboot_job_through_fake_runner(env):
    client, fake, _ = env
    client.put("/api/settings", json={"reboot_timeout": 1200}, headers=HDR)
    job_id = client.post("/api/jobs", json={"kind": "reboot", "params": {"all_hosts": True, "serial": 2}},
                         headers=HDR).json()["id"]
    job = wait_status(client, job_id, {"success", "partial", "failed"})
    assert job["status"] == "success"
    kw = fake.calls[0]
    assert kw["playbook"] == "reboot.yml" and kw["forks"] == 2
    assert kw["extravars"] == {"ansipatch_job_id": job_id, "apt_lock_timeout": 300, "patch_serial": 2,
                               "reboot_timeout": 1200, "force_reboot": False}
    hosts = {h["name"]: h for h in client.get("/api/hosts").json()}
    assert hosts["n1"]["updates_total"] == 0  # a reboot report never replaces pending updates


def test_rollback_job_through_fake_runner(env):
    from conftest import CHANGED, CHECKPOINT_MARKER
    from app.checkpoints import normalize_checkpoint

    client, fake, _ = env
    db = client.app.state.db
    patch_id = db.create_job("patch", {"hosts": [1, 2], "dry_run": False, "serial": 1}, [db.get_host(1), db.get_host(2)])
    db.mark_job_running(patch_id)
    for host_id, name in ((1, "n1"), (2, "n2")):
        db.apply_host_result(host_id, {"os": "Ubuntu 24.04.3 LTS", "pkg_mgr": "apt", "updates": []})
        db.update_job_host(patch_id, name, status="changed", changed_pkgs=CHANGED)
        db.save_checkpoint(patch_id, host_id, name, normalize_checkpoint(CHECKPOINT_MARKER))
    db.finish_job(patch_id, "success", {})
    db.update_host(2, {"name": "n2-renamed", "address": "192.0.2.92", "ssh_user": "root", "ssh_port": 22})

    r = client.post(f"/api/jobs/{patch_id}/rollback", json={"serial": 2, "reboot": "always"}, headers=HDR)
    assert r.status_code == 201, r.text
    job = wait_status(client, r.json()["id"], {"success", "partial", "failed"})
    kw = fake.calls[0]
    assert kw["playbook"] == "rollback.yml" and kw["forks"] == 2
    ev = kw["extravars"]
    assert ev["reboot_policy"] == "always" and ev["restart_services"] is True and ev["dry_run"] is False
    plan = ev["rollback_plan"]
    assert set(plan) == {"n1", "n2-renamed"}  # keyed by the current inventory name
    assert [t["name"] for t in plan["n1"]] == ["curl", "libcurl4t64", "tzdata", "oldlib"]
    assert {t["name"]: t["version"] for t in plan["n1"]}["curl"] == "8.5.0-2ubuntu10.15"
    assert all(t["snapshot"] for t in plan["n1"])
    assert not any(t["name"].startswith(("linux-", "postgresql")) for t in plan["n1"])
    assert job["source_job_id"] == patch_id


def test_cancel_queued_and_running(env):
    client, fake, _ = env
    client.put("/api/settings", json={"max_concurrent_jobs": 1}, headers=HDR)
    fake.slow = True
    running = client.post("/api/jobs", json={"kind": "scan", "params": {"all_hosts": True}}, headers=HDR).json()["id"]
    wait_status(client, running, {"running"})
    queued = client.post("/api/jobs", json={"kind": "scan", "params": {"all_hosts": True}}, headers=HDR).json()["id"]
    assert client.post(f"/api/jobs/{queued}/cancel", headers=HDR).json() == {"status": "canceled"}
    assert client.post(f"/api/jobs/{running}/cancel", headers=HDR).json() == {"status": "canceling"}
    job = wait_status(client, running, {"canceled", "success", "partial", "failed"})
    assert job["status"] == "canceled"
    assert {h["status"] for h in job["hosts"]} == {"canceled"}
    assert client.get(f"/api/jobs/{queued}").json()["status"] == "canceled"
    events = wait_event(client, running, "helper directories removed")
    # the canceled queued job never reached ansible-runner; the running one got a cleanup run
    assert [c["playbook"] for c in fake.calls] == ["scan.yml", "cleanup.yml"]
    assert any(e["stdout"] == "cleanup: helper directories removed on 2 host(s)" for e in events)
    assert client.get(f"/api/jobs/{running}").json()["status"] == "canceled"  # cleanup never changes the job


def wait_event(client, job_id, text, timeout=8.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        events = client.get(f"/api/jobs/{job_id}/events").json()
        if any(text in e["stdout"] for e in events):
            return events
        time.sleep(0.05)
    raise AssertionError(f"job {job_id}: no event with {text!r}")


def test_cancel_cleans_up_helper_directories(env):
    client, fake, data_dir = env
    fake.slow = True
    fake.unreachable = {"n2"}
    job_id = client.post("/api/jobs", json={"kind": "patch", "params": {"all_hosts": True, "serial": 2}},
                         headers=HDR).json()["id"]
    wait_status(client, job_id, {"running"})
    assert client.post(f"/api/jobs/{job_id}/cancel", headers=HDR).json() == {"status": "canceling"}
    assert wait_status(client, job_id, {"canceled", "success", "partial", "failed"})["status"] == "canceled"
    events = wait_event(client, job_id, "could not clean up")
    kw = fake.calls[1]
    assert kw["playbook"] == "cleanup.yml" and Path(kw["project_dir"]).name == "ansible"
    assert kw["private_data_dir"] == str(data_dir / "jobs" / str(job_id) / "cleanup")
    assert kw["extravars"] == {"ansipatch_job_id": job_id}
    assert kw["forks"] == 2 and kw["timeout"] == 120
    assert kw["cancel_callback"]() is False  # 2.7 (F-24): only a service stop cancels a cleanup run
    inventory = json.loads(Path(kw["inventory"]).read_text())
    assert set(inventory["all"]["hosts"]) == {"n1", "n2"}
    assert inventory["all"]["hosts"]["n1"]["ansible_become"] is True  # same become rules as the job
    lines = [e["stdout"] for e in events if e["event_type"] == "ansipatch_cleanup"]
    assert "cleanup: helper directories removed on 1 host(s)" in lines
    assert any(line.startswith("cleanup: could not clean up 1 host(s) - n2: unreachable: Failed to connect to the host "
                               "via ssh: ssh: connect to host n2") and
               f"/var/lib/ansipatch/jobs/{job_id}-apt" in line for line in lines)
    assert client.get(f"/api/jobs/{job_id}").json()["status"] == "canceled"


def test_finished_job_gets_no_cleanup_run(env):
    client, fake, _ = env
    job_id = client.post("/api/jobs", json={"kind": "scan", "params": {"all_hosts": True}}, headers=HDR).json()["id"]
    assert wait_status(client, job_id, {"success", "partial", "failed"})["status"] == "success"
    time.sleep(0.2)
    assert [c["playbook"] for c in fake.calls] == ["scan.yml"]


def test_host_renamed_while_queued(env):
    """Review 25/11 job #34: a rename while the job waited marked it FAILED 'host was deleted'.

    2.7 (F-04): the API refuses to edit a host with a queued/running job (409); the rename is done in
    the DB here so the start-of-job matching by host id (prepare_job_hosts) stays covered."""
    client, fake, _ = env
    client.put("/api/settings", json={"max_concurrent_jobs": 1}, headers=HDR)
    fake.gate.clear()
    first = client.post("/api/jobs", json={"kind": "scan", "params": {"hosts": [1]}}, headers=HDR).json()["id"]
    wait_status(client, first, {"running"})
    second = client.post("/api/jobs", json={"kind": "scan", "params": {"hosts": [2]}}, headers=HDR).json()["id"]
    assert client.get(f"/api/jobs/{second}").json()["hosts"][0]["host_name"] == "n2"
    r = client.put("/api/hosts/2", json={"name": "n2-renamed", "address": "192.0.2.92", "ssh_user": "root"},
                   headers=HDR)
    assert r.status_code == 409 and f"job #{second}" in r.json()["detail"], r.text
    client.app.state.db.update_host(2, {"name": "n2-renamed", "address": "192.0.2.92", "ssh_user": "root",
                                        "ssh_port": 22, "groups": [], "notes": ""})
    fake.gate.set()
    job = wait_status(client, second, {"success", "partial", "failed"})
    assert job["status"] == "success", job
    assert [(h["host_id"], h["host_name"], h["status"], h["error"]) for h in job["hosts"]] == [
        (2, "n2-renamed", "ok", None)]
    inventory = json.loads(Path(fake.calls[1]["inventory"]).read_text())
    assert list(inventory["all"]["hosts"]) == ["n2-renamed"]
    events = client.get(f"/api/jobs/{second}/events").json()
    assert any(e["stdout"] == "host renamed while the job was queued: n2 -> n2-renamed" for e in events)
    assert client.get("/api/hosts/2").json()["updates_total"] == 1  # the result reached the host


def test_deleted_host_keeps_history_without_link(env):
    client, fake, _ = env
    job_id = client.post("/api/jobs", json={"kind": "scan", "params": {"hosts": [2]}}, headers=HDR).json()["id"]
    wait_status(client, job_id, {"success"})
    assert client.delete("/api/hosts/2", headers=HDR).status_code == 200
    row = client.get(f"/api/jobs/{job_id}").json()["hosts"][0]
    assert row["host_id"] is None and row["host_name"] == "n2"  # ON DELETE SET NULL: plain name in the UI


def test_host_deleted_while_queued(env):
    client, fake, _ = env
    client.put("/api/settings", json={"max_concurrent_jobs": 1}, headers=HDR)
    fake.gate.clear()
    first = client.post("/api/jobs", json={"kind": "scan", "params": {"hosts": [1]}}, headers=HDR).json()["id"]
    wait_status(client, first, {"running"})
    second = client.post("/api/jobs", json={"kind": "scan", "params": {"all_hosts": True}}, headers=HDR).json()["id"]
    r = client.delete("/api/hosts/2", headers=HDR)  # 2.7 (F-04): refused while the host has a job
    assert r.status_code == 409 and f"job #{second} (scan, queued)" in r.json()["detail"], r.text
    assert client.app.state.db.delete_host(2)  # gone anyway (DB level): the job start copes with it
    fake.gate.set()
    job = wait_status(client, second, {"success", "partial", "failed"})
    rows = {h["host_name"]: h for h in job["hosts"]}
    assert job["status"] == "partial"
    assert rows["n2"]["status"] == "failed" and rows["n2"]["error"] == "host was deleted" and rows["n2"]["host_id"] is None
    assert rows["n1"]["status"] == "ok"


# --------------------------------------------------------------------------- per-host exclusivity (F-03)
def _scan(client, host_ids):
    r = client.post("/api/jobs", json={"kind": "scan", "params": {"hosts": host_ids}}, headers=HDR)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _playbook_jobs(fake):
    return [c["extravars"]["ansipatch_job_id"] for c in fake.calls if c["playbook"] != "cleanup.yml"]


def test_same_host_jobs_run_one_after_the_other(env):
    client, fake, _ = env
    client.put("/api/settings", json={"max_concurrent_jobs": 3}, headers=HDR)
    fake.gate.clear()
    first = _scan(client, [1])
    wait_status(client, first, {"running"})
    second = _scan(client, [1])     # same host: waits although slots are free
    other = _scan(client, [2])      # other host: not blocked by the waiting job
    wait_status(client, other, {"running"})
    job = client.get(f"/api/jobs/{second}").json()
    assert job["status"] == "queued" and job["waiting_for"] == [{"job_id": first, "host": "n1"}]
    rows = {r["id"]: r for r in client.get("/api/jobs").json()}
    assert rows[second]["waiting"] is True and rows[first]["waiting"] is False and rows[other]["waiting"] is False
    deadline = time.time() + 5  # "running" in the DB comes a moment before ansible-runner is called
    while len(_playbook_jobs(fake)) < 2 and time.time() < deadline:
        time.sleep(0.02)
    assert _playbook_jobs(fake) == [first, other]
    fake.gate.set()
    for job_id in (first, second, other):
        assert wait_status(client, job_id, {"success", "partial", "failed"})["status"] == "success"
    assert _playbook_jobs(fake) == [first, other, second]  # the second one started only after the first
    assert client.get(f"/api/jobs/{second}").json()["waiting_for"] == []


def test_waiting_job_keeps_per_host_order(env):
    """A job on n2 queued after a waiting job on n1+n2 waits for that one (it holds n2 in the line)."""
    client, fake, _ = env
    client.put("/api/settings", json={"max_concurrent_jobs": 3}, headers=HDR)
    fake.gate.clear()
    first = _scan(client, [1])
    wait_status(client, first, {"running"})
    both = _scan(client, [1, 2])
    later = _scan(client, [2])
    time.sleep(0.3)
    assert client.get(f"/api/jobs/{both}").json()["waiting_for"] == [{"job_id": first, "host": "n1"}]
    assert client.get(f"/api/jobs/{later}").json()["waiting_for"] == [{"job_id": both, "host": "n2"}]
    fake.gate.set()
    for job_id in (first, both, later):
        assert wait_status(client, job_id, {"success", "partial", "failed"})["status"] == "success"
    assert _playbook_jobs(fake) == [first, both, later]


def test_cancel_a_job_waiting_for_its_host(env):
    client, fake, _ = env
    client.put("/api/settings", json={"max_concurrent_jobs": 2}, headers=HDR)
    fake.gate.clear()
    first = _scan(client, [1])
    wait_status(client, first, {"running"})
    waiting = _scan(client, [1])
    behind = _scan(client, [1])
    time.sleep(0.2)
    assert client.get(f"/api/jobs/{waiting}").json()["waiting_for"] == [{"job_id": first, "host": "n1"}]
    assert client.post(f"/api/jobs/{waiting}/cancel", headers=HDR).json() == {"status": "canceled"}
    assert client.get(f"/api/jobs/{waiting}").json()["status"] == "canceled"
    deadline = time.time() + 5  # the job behind it now waits for the running one directly
    while client.get(f"/api/jobs/{behind}").json()["waiting_for"] != [{"job_id": first, "host": "n1"}]:
        assert time.time() < deadline
        time.sleep(0.05)
    fake.gate.set()
    assert wait_status(client, first, {"success"})["status"] == "success"
    assert wait_status(client, behind, {"success"})["status"] == "success"
    assert _playbook_jobs(fake) == [first, behind]  # the canceled job never reached ansible-runner


def test_max_concurrent_jobs_still_applies_with_host_exclusivity(env):
    client, fake, _ = env
    client.put("/api/settings", json={"max_concurrent_jobs": 1}, headers=HDR)
    fake.gate.clear()
    first = _scan(client, [1])
    wait_status(client, first, {"running"})
    second = _scan(client, [2])  # free host, but no free slot
    time.sleep(0.3)
    job = client.get(f"/api/jobs/{second}").json()
    assert job["status"] == "queued" and job["waiting_for"] == []  # waits for a slot, not for a host
    assert {r["id"]: r["waiting"] for r in client.get("/api/jobs").json()}[second] is False
    fake.gate.set()
    assert wait_status(client, second, {"success"})["status"] == "success"
    assert _playbook_jobs(fake) == [first, second]


# --------------------------------------------------------------------------- rescan after interruption (F-14)
def _wait_rescan(client, job_id, timeout=8.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["summary"].get("rescan_job_id"):
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {job_id}: no rescan queued")


def test_canceled_patch_gets_a_rescan_after_its_cleanup(env):
    client, fake, _ = env
    fake.slow, fake.start_events = True, True
    job_id = client.post("/api/jobs", json={"kind": "patch", "params": {"all_hosts": True, "dry_run": False}},
                         headers=HDR).json()["id"]
    wait_status(client, job_id, {"running"})
    deadline = time.time() + 5
    while not all(h["status"] == "running" for h in client.get(f"/api/jobs/{job_id}").json()["hosts"]):
        assert time.time() < deadline
        time.sleep(0.02)
    assert client.post(f"/api/jobs/{job_id}/cancel", headers=HDR).json() == {"status": "canceling"}
    job = _wait_rescan(client, job_id)
    assert job["status"] == "canceled" and sorted(job["summary"]["rescan_hosts"]) == [1, 2]
    rescan = wait_status(client, job["summary"]["rescan_job_id"], {"success", "partial", "failed"})
    assert rescan["kind"] == "scan" and rescan["trigger"] == "auto:rescan"
    assert rescan["name"] == f"Rescan after interrupted job #{job_id}" and sorted(rescan["params"]["hosts"]) == [1, 2]
    assert [c["playbook"] for c in fake.calls] == ["patch.yml", "cleanup.yml", "scan.yml"]  # after the cleanup
    events = client.get(f"/api/jobs/{job_id}/events").json()
    assert any(e["stdout"].startswith(f"rescan queued: job #{rescan['id']} on n1, n2") for e in events)


@pytest.mark.parametrize("kind,params", [("patch", {"all_hosts": True, "dry_run": True}),
                                         ("scan", {"all_hosts": True}), ("reboot", {"all_hosts": True})])
def test_no_rescan_for_dry_runs_and_other_kinds(env, kind, params):
    client, fake, _ = env
    fake.slow, fake.start_events = True, True
    job_id = client.post("/api/jobs", json={"kind": kind, "params": params}, headers=HDR).json()["id"]
    wait_status(client, job_id, {"running"})
    time.sleep(0.2)
    client.post(f"/api/jobs/{job_id}/cancel", headers=HDR)
    wait_event(client, job_id, "helper directories removed")
    time.sleep(0.3)
    job = client.get(f"/api/jobs/{job_id}").json()
    assert "rescan_hosts" not in job["summary"] and "rescan_job_id" not in job["summary"]
    assert [c["playbook"] for c in fake.calls][-1] == "cleanup.yml"


def test_finished_patch_gets_no_rescan(env):
    client, fake, _ = env
    fake.start_events = True
    job_id = client.post("/api/jobs", json={"kind": "patch", "params": {"all_hosts": True, "dry_run": False}},
                         headers=HDR).json()["id"]
    assert wait_status(client, job_id, {"success", "partial", "failed"})["status"] == "success"
    time.sleep(0.3)
    assert "rescan_hosts" not in client.get(f"/api/jobs/{job_id}").json()["summary"]
    assert [c["playbook"] for c in fake.calls] == ["patch.yml"]


# --------------------------------------------------------------------------- 2.7 review F-23 / F-29
def test_dispatcher_does_not_block_the_event_loop(env):
    """A runner thread holding the DB lock (big executemany) must not freeze the loop: the dispatcher
    reads the DB in the thread pool."""
    import asyncio

    client, fake, _ = env
    db, runner = client.app.state.db, client.app.state.runner
    held = threading.Event()

    def hold():
        with db._lock:
            held.set()
            time.sleep(1.0)

    holder = threading.Thread(target=hold)
    holder.start()
    assert held.wait(2)

    async def probe():
        runner.wake()  # the dispatcher wakes up and must re-read max_concurrent_jobs
        loop = asyncio.get_running_loop()
        start = loop.time()
        for _ in range(5):
            await asyncio.sleep(0.02)
        return loop.time() - start

    try:
        elapsed = client.portal.call(probe)
    finally:
        holder.join()
    assert elapsed < 0.6, elapsed


def test_max_concurrent_jobs_is_cached_and_refreshed_by_wake(env):
    client, fake, _ = env
    runner = client.app.state.runner
    client.put("/api/settings", json={"max_concurrent_jobs": 3}, headers=HDR)  # the API calls wake()
    job_id = _scan(client, [1])
    wait_status(client, job_id, {"success"})
    assert runner._max_jobs == 3 and runner._max_jobs_stale is False


def test_cancel_of_a_job_that_just_ended_does_not_stick(tmp_path):
    from app.db import DB
    from app.runner import EventHub, JobFinished, JobRunner
    from conftest import ROOT, add_host

    db = DB(str(tmp_path / "t.db"))
    db.init_schema()
    host = db.get_host(add_host(db, "h1"))
    job_id = db.create_job("scan", {}, [host])
    db.mark_job_running(job_id)
    db.finish_job(job_id, "success", {})
    real = db.get_job
    reads = []

    def get_job(i):  # the first two reads still see it running, the job then ended
        reads.append(i)
        job = real(i)
        return dict(job, status="running") if len(reads) <= 2 else job

    db.get_job = get_job
    runner = JobRunner(db, tmp_path, ROOT / "ansible", EventHub())
    with pytest.raises(JobFinished) as exc:
        runner.cancel(job_id)
    assert exc.value.status == "success" and not runner.is_canceling(job_id)
    db.close()
