"""2.5 (design A): jobs killed by a service stop -> 'interrupted' + helper cleanup at the next start,
jobs.cleanup_pending (schema v6) and ``python -m app.idle``."""
import json
import sqlite3
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import idle
from app.auth import hash_password
from app.db import DB
from app.main import create_app, open_db
from app.runner import INTERRUPTED_BY_KILL, INTERRUPTED_BY_STOP, EventHub, JobRunner
from conftest import add_host
from test_runner_async import HDR, FakeAnsibleRunner, wait_event, wait_status

ROOT = Path(__file__).resolve().parent.parent


def _running_job(db, names=("h1", "h2")):
    hosts = [db.get_host(add_host(db, n)) for n in names]
    job_id = db.create_job("scan", {"all_hosts": True}, hosts)
    assert db.mark_job_running(job_id)
    assert db.get_job(job_id)["cleanup_pending"] is True  # set the moment the job starts
    return job_id


def _runner(db, tmp_path):
    return JobRunner(db, tmp_path, ROOT / "ansible", EventHub())


# --------------------------------------------------------------------------- cleanup_pending state machine
@pytest.mark.parametrize("info, started, pending", [
    ({"runner_status": "successful", "rc": 0}, True, False),   # always blocks ran on the hosts
    ({"runner_status": "failed", "rc": 2}, True, False),       # host failures, playbook still ended itself
    ({"runner_status": "timeout", "rc": 254}, True, True),     # killed by ansible-runner
    ({"runner_status": "canceled", "rc": 254}, True, True),    # canceled through cancel_callback
    ({"runner_status": "failed", "rc": None}, True, True),     # ansible-playbook killed by a signal
    ({"runner_status": "error", "error": "internal error: boom"}, True, True),
    ({"runner_status": "error", "error": "none of the job's hosts exist"}, False, False),  # nothing ran
])
def test_cleanup_pending_after_finalize(db, tmp_path, info, started, pending):
    job_id = _running_job(db)
    runner = _runner(db, tmp_path)
    assert runner._finalize(job_id, None, dict(info), started) is pending
    assert db.get_job(job_id)["cleanup_pending"] is pending


def test_killed_playbook_is_reported_as_interrupted(db, tmp_path):
    job_id = _running_job(db)
    db.update_job_host(job_id, "h1", status="ok")  # h1 finished before the kill
    runner = _runner(db, tmp_path)
    assert runner._finalize(job_id, None, {"runner_status": "failed", "rc": None})
    job = db.get_job(job_id)
    assert job["status"] == "partial" and job["summary"]["error"] == INTERRUPTED_BY_KILL[0]
    rows = {r["host_name"]: r for r in db.job_hosts(job_id)}
    assert rows["h1"]["status"] == "ok" and rows["h2"]["status"] == "failed"
    assert rows["h2"]["error"] == INTERRUPTED_BY_KILL[1]  # not "not processed: the play stopped early"


@pytest.mark.parametrize("info", [{"runner_status": "failed", "rc": None},     # systemd killed it
                                  {"runner_status": "canceled", "rc": 254}])  # stop() canceled it
def test_finalize_while_stopping(db, tmp_path, info):
    job_id = _running_job(db)
    runner = _runner(db, tmp_path)
    runner._stopping = True
    assert runner._finalize(job_id, None, info) is True
    job = db.get_job(job_id)
    assert job["status"] == "failed" and job["cleanup_pending"] is True
    assert job["summary"]["error"] == "interrupted: AnsiPatch was stopped while the job ran" == INTERRUPTED_BY_STOP[0]
    assert {(r["status"], r["error"]) for r in db.job_hosts(job_id)} == {("failed", "interrupted by server restart")}
    finished = [e["stdout"] for e in db.list_events(job_id) if e["event_type"] == "ansipatch_finished"]
    assert finished == [f"Job #{job_id} finished: FAILED (failed=2) - {INTERRUPTED_BY_STOP[0]}"]


def test_user_cancel_still_wins_while_stopping(db, tmp_path):
    job_id = _running_job(db)
    runner = _runner(db, tmp_path)
    runner._cancel.add(job_id)
    runner._stopping = True
    assert runner._finalize(job_id, None, {"runner_status": "canceled", "rc": 254}) is True
    assert db.get_job(job_id)["status"] == "canceled"
    assert {r["status"] for r in db.job_hosts(job_id)} == {"canceled"}


# --------------------------------------------------------------------------- recover_jobs
def test_recover_jobs_returns_the_jobs_to_clean_up(db):
    h1 = db.get_host(add_host(db, "h1"))
    done = db.create_job("scan", {}, [h1])
    db.mark_job_running(done)
    db.set_cleanup_pending(done, False)
    db.finish_job(done, "success", {})                  # ended on its own: nothing to clean
    killed = db.create_job("scan", {}, [h1])
    db.mark_job_running(killed)
    db.finish_job(killed, "failed", {"error": INTERRUPTED_BY_STOP[0]})  # finalized during the stop
    dead = db.create_job("patch", {}, [h1])
    db.mark_job_running(dead)                           # process died with the job running
    queued = db.create_job("scan", {}, [h1])
    assert db.recover_jobs() == ([queued], [killed, dead])
    assert db.get_job(dead)["status"] == "failed" and db.get_job(queued)["cleanup_pending"] is False


# --------------------------------------------------------------------------- end to end (fake ansible-runner)
def _login(client):
    assert client.post("/api/login", json={"username": "admin", "password": "pw-123456"}).status_code == 200


def _app_dir(tmp_path, monkeypatch):
    fake = FakeAnsibleRunner()
    monkeypatch.setitem(sys.modules, "ansible_runner", fake.module())
    db = open_db(tmp_path)
    db.create_user("admin", hash_password("pw-123456"), must_change=False)
    return fake, db


def test_stop_interrupts_job_and_next_start_cleans_up(tmp_path, monkeypatch):
    fake, db = _app_dir(tmp_path, monkeypatch)
    db.close()
    with TestClient(create_app(tmp_path)) as client:
        _login(client)
        for name, addr in (("n1", "192.0.2.11"), ("n2", "192.0.2.12")):
            client.post("/api/hosts", json={"name": name, "address": addr, "ssh_user": "ubuntu"}, headers=HDR)
        fake.slow = True
        job_id = client.post("/api/jobs", json={"kind": "scan", "params": {"all_hosts": True}},
                             headers=HDR).json()["id"]
        wait_status(client, job_id, {"running"})
        client.app.state.runner._stopping = True  # what SIGTERM / the lifespan shutdown sets
        job = wait_status(client, job_id, {"failed", "partial", "success", "canceled"})
        assert job["status"] == "failed" and job["summary"]["error"] == INTERRUPTED_BY_STOP[0]
        assert {h["error"] for h in job["hosts"]} == {"interrupted by server restart"}
        assert job["cleanup_pending"] is True
        time.sleep(0.2)
        assert [c["playbook"] for c in fake.calls] == ["scan.yml"]  # no cleanup while stopping

    with TestClient(create_app(tmp_path)) as client:  # the next start
        _login(client)
        events = wait_event(client, job_id, "cleanup after restart: helper directories removed on 2 host(s)")
        assert any(e["stdout"].startswith("cleanup after restart: removing /var/lib/ansipatch/jobs/") for e in events)
        assert [c["playbook"] for c in fake.calls] == ["scan.yml", "cleanup.yml"]
        assert fake.calls[1]["extravars"] == {"ansipatch_job_id": job_id}
        deadline = time.time() + 5
        while client.get(f"/api/jobs/{job_id}").json()["cleanup_pending"] and time.time() < deadline:
            time.sleep(0.05)
        job = client.get(f"/api/jobs/{job_id}").json()
        assert job["cleanup_pending"] is False and job["status"] == "failed"  # cleanup never changes the result

    with TestClient(create_app(tmp_path)):  # cleaned once: not again
        time.sleep(0.2)
        assert len(fake.calls) == 2


def test_cleanup_after_restart_skips_deleted_hosts(tmp_path, monkeypatch):
    fake, db = _app_dir(tmp_path, monkeypatch)
    h1 = db.get_host(add_host(db, "gone"))
    job_id = db.create_job("scan", {}, [h1])
    db.mark_job_running(job_id)  # the process died here
    db.delete_host(h1["id"])
    db.close()
    with TestClient(create_app(tmp_path)) as client:
        _login(client)
        wait_event(client, job_id, "none of the job's hosts exist any more")
        assert client.get(f"/api/jobs/{job_id}").json()["cleanup_pending"] is False
        assert fake.calls == []


def test_queued_job_is_not_started_while_stopping(tmp_path, monkeypatch):
    fake, db = _app_dir(tmp_path, monkeypatch)
    db.close()
    with TestClient(create_app(tmp_path)) as client:
        _login(client)
        client.post("/api/hosts", json={"name": "n1", "address": "192.0.2.11", "ssh_user": "ubuntu"}, headers=HDR)
        client.app.state.runner._stopping = True
        job_id = client.post("/api/jobs", json={"kind": "scan", "params": {"all_hosts": True}},
                             headers=HDR).json()["id"]
        time.sleep(0.3)
        assert client.get(f"/api/jobs/{job_id}").json()["status"] == "queued" and fake.calls == []
    with TestClient(create_app(tmp_path)) as client:  # re-queued at the next start
        _login(client)
        assert wait_status(client, job_id, {"success", "failed"})["status"] == "success"


# --------------------------------------------------------------------------- migration v5 -> v6
def test_migration_v5_to_v6_keeps_data(tmp_path):
    path = str(tmp_path / "v5.db")
    db = DB(path)
    db.init_schema()
    h1 = db.get_host(add_host(db, "h1"))
    done = db.create_job("scan", {"all_hosts": True}, [h1], name="old scan")
    db.mark_job_running(done)
    db.update_job_host(done, "h1", status="ok")
    db.finish_job(done, "success", {"hosts": {"ok": 1}})
    running = db.create_job("patch", {}, [h1])
    db.mark_job_running(running)
    db.add_event(done, "h1", "runner_on_ok", "t", "ok: [h1]")
    db.close()
    raw = sqlite3.connect(path)  # back to the 2.4.0 layout
    raw.executescript("ALTER TABLE jobs DROP COLUMN cleanup_pending; PRAGMA user_version = 5;")
    raw.close()

    db = DB(path)
    db.init_schema()
    assert db.one("PRAGMA user_version")["user_version"] == 7
    old = db.get_job(done)
    assert (old["name"], old["status"], old["summary"], old["cleanup_pending"]) == (
        "old scan", "success", {"hosts": {"ok": 1}}, False)  # finished jobs are not cleaned up again
    assert db.job_hosts(done)[0]["status"] == "ok" and len(db.list_events(done)) == 1
    assert db.get_job(running)["cleanup_pending"] is True  # left running by 2.4: it did start on the host
    assert db.recover_jobs() == ([], [running])
    db.close()
    again = DB(path)  # idempotent
    again.init_schema()
    assert again.one("PRAGMA user_version")["user_version"] == 7
    again.close()


# --------------------------------------------------------------------------- python -m app.idle
def test_idle_exit_codes(tmp_path, capsys):
    assert idle.main(["--data-dir", str(tmp_path / "nothing-here")]) == 0  # no database yet
    db = open_db(tmp_path)
    assert idle.main(["--data-dir", str(tmp_path)]) == 0
    assert "idle: no queued or running job" in capsys.readouterr().out
    h1 = db.get_host(add_host(db, "h1"))
    queued = db.create_job("scan", {}, [h1], name="nightly scan")
    running = db.create_job("patch", {}, [h1])
    db.mark_job_running(running)
    assert idle.main(["--data-dir", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert out.startswith("BUSY: 2 job(s) queued or running")
    assert f"#{queued} queued" in out and "nightly scan" in out and f"#{running} running patch" in out
    db.cancel_queued_job(queued)
    db.finish_job(running, "success", {})
    assert idle.main(["--data-dir", str(tmp_path), "-q"]) == 0
    assert capsys.readouterr().out == ""
    db.close()


def test_idle_reads_the_env_data_dir_and_reports_a_broken_db(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ANSIPATCH_DATA_DIR", str(tmp_path))
    (tmp_path / "ansipatch.db").write_bytes(b"this is not a sqlite database" * 100)
    assert idle.main([]) == 2
    assert "cannot read" in capsys.readouterr().err


def test_patch_interrupted_by_a_stop_is_rescanned_after_the_restart_cleanup(tmp_path, monkeypatch):
    """F-14: no rescan while stopping; at the next start: cleanup, then "Rescan after interrupted job #N"."""
    fake, db = _app_dir(tmp_path, monkeypatch)
    db.close()
    with TestClient(create_app(tmp_path)) as client:
        _login(client)
        for name, addr in (("n1", "192.0.2.11"), ("n2", "192.0.2.12")):
            client.post("/api/hosts", json={"name": name, "address": addr, "ssh_user": "ubuntu"}, headers=HDR)
        fake.slow, fake.start_events = True, True
        job_id = client.post("/api/jobs", json={"kind": "patch", "params": {"all_hosts": True, "dry_run": False}},
                             headers=HDR).json()["id"]
        wait_status(client, job_id, {"running"})
        deadline = time.time() + 5
        while not all(h["status"] == "running" for h in client.get(f"/api/jobs/{job_id}").json()["hosts"]):
            assert time.time() < deadline
            time.sleep(0.02)
        client.app.state.runner._stopping = True
        job = wait_status(client, job_id, {"failed", "partial", "success", "canceled"})
        assert sorted(job["summary"]["rescan_hosts"]) == [1, 2] and "rescan_job_id" not in job["summary"]
        time.sleep(0.2)
        assert [c["playbook"] for c in fake.calls] == ["patch.yml"]

    with TestClient(create_app(tmp_path)) as client:
        _login(client)
        wait_event(client, job_id, "rescan queued: job #")
        rescan_id = client.get(f"/api/jobs/{job_id}").json()["summary"]["rescan_job_id"]
        assert wait_status(client, rescan_id, {"success", "partial", "failed"})["trigger"] == "auto:rescan"
        assert [c["playbook"] for c in fake.calls] == ["patch.yml", "cleanup.yml", "scan.yml"]


def test_recover_jobs_lists_running_hosts_of_package_jobs(db):
    """A crash (no _finalize): recover_jobs records the hosts that were running for the rescan."""
    h1, h2 = (db.get_host(add_host(db, n)) for n in ("a", "b"))
    patch = db.create_job("patch", {"dry_run": False}, [h1, h2])
    dry = db.create_job("patch", {"dry_run": True}, [h1])
    scan = db.create_job("scan", {}, [h1])
    for job_id in (patch, dry, scan):
        db.mark_job_running(job_id)
        db.update_job_host(job_id, "a", status="running")
    db.recover_jobs()
    assert db.get_job(patch)["summary"]["rescan_hosts"] == [h1["id"]]  # b was still pending
    assert "rescan_hosts" not in db.get_job(dry)["summary"] and "rescan_hosts" not in db.get_job(scan)["summary"]


# --------------------------------------------------------------------------- 2.7 review F-24 shutdown
def test_closed_database_raises_dbclosed(tmp_path):
    from app.db import DBClosed

    database = DB(str(tmp_path / "c.db"))
    database.init_schema()
    database.close()
    database.close()  # idempotent
    assert database.closed
    for call in (lambda: database.get_settings(), lambda: database.add_event(1, None, "x", None, "y"),
                 lambda: database.recover_jobs()):
        with pytest.raises(DBClosed):
            call()


def test_event_after_close_is_logged_not_raised(db, tmp_path, caplog):
    import logging

    from app import runner as runner_mod
    from app.runner import JobContext

    job_id = _running_job(db)
    runner = _runner(db, tmp_path)
    ctx = JobContext(runner, db.get_job(job_id), db.job_inventory_hosts(job_id))
    db.close()
    runner_mod.log.addHandler(caplog.handler)
    caplog.set_level(logging.INFO, logger="ansipatch.runner")
    try:
        for _ in range(3):
            assert ctx.on_event({"event": "verbose", "stdout": "late line", "event_data": {"host": "h1"}}) is False
    finally:
        runner_mod.log.removeHandler(caplog.handler)
    records = list({id(r): r for r in caplog.records if "database is closed" in r.getMessage()}.values())
    assert len(records) == 1 and records[0].levelname == "WARNING" and not records[0].exc_info


def test_stop_waits_at_most_the_stop_timeout(db, tmp_path, monkeypatch):
    import asyncio

    from app import runner as runner_mod

    monkeypatch.setattr(runner_mod, "STOP_TIMEOUT_S", 0.2)

    async def go():
        runner = _runner(db, tmp_path)
        runner._watch_shutdown_signals = lambda: None
        await runner.start()
        never = asyncio.create_task(asyncio.sleep(30))
        runner._running[999] = never
        loop = asyncio.get_running_loop()
        start = loop.time()
        await runner.stop()
        elapsed = loop.time() - start
        never.cancel()
        return elapsed, runner._dispatcher.done()

    elapsed, dispatcher_done = asyncio.run(go())
    assert 0.15 < elapsed < 2 and dispatcher_done


def test_cleanup_run_is_canceled_by_a_stop(tmp_path, monkeypatch):
    fake, db = _app_dir(tmp_path, monkeypatch)
    h1 = db.get_host(add_host(db, "n1"))
    job_id = db.create_job("scan", {}, [h1])
    db.mark_job_running(job_id)  # the process died here: cleaned up at the next start
    db.close()
    with TestClient(create_app(tmp_path)) as client:
        _login(client)
        wait_event(client, job_id, "cleanup after restart: helper directories removed")
        callback = fake.calls[-1]["cancel_callback"]
        runner = client.app.state.runner
        assert fake.calls[-1]["playbook"] == "cleanup.yml" and callback() is False
        runner._stopping = True
        assert callback() is True
        runner._stopping = False


# --------------------------------------------------------------------------- 2.7 review F-25 cleanup per host
def _wait_cleanup(client, job_id, attempts, timeout=8.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if (job["summary"].get("cleanup") or {}).get("attempts") == attempts:
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {job_id}: cleanup attempt {attempts} not recorded")


def test_cleanup_keeps_failed_hosts_pending_and_retries_only_them(tmp_path, monkeypatch):
    fake, db = _app_dir(tmp_path, monkeypatch)
    hosts = [db.get_host(add_host(db, n)) for n in ("n1", "n2")]
    job_id = db.create_job("scan", {}, hosts)
    db.mark_job_running(job_id)  # the process died here
    db.close()
    fake.unreachable = {"n2"}
    with TestClient(create_app(tmp_path)) as client:  # start 1: n2 cannot be cleaned
        _login(client)
        job = _wait_cleanup(client, job_id, 1)
        assert job["cleanup_pending"] is True
        assert job["summary"]["cleanup"]["done"] == ["n1"] and list(job["summary"]["cleanup"]["failed"]) == ["n2"]
        # F-2: the reason of the first unreachable item, not Ansible's loop summary
        assert job["summary"]["cleanup"]["failed"]["n2"] == ("unreachable: Failed to connect to the host via ssh: "
                                                             "ssh: connect to host n2 port 22: Connection timed out")
        events = wait_event(client, job_id, "Retried when AnsiPatch starts (attempt 1 of 3)")
    fake.unreachable = set()
    with TestClient(create_app(tmp_path)) as client:  # start 2: only n2 is visited, then done
        _login(client)
        job = _wait_cleanup(client, job_id, 2)
        inventory = json.loads(Path(fake.calls[-1]["inventory"]).read_text())
        assert list(inventory["all"]["hosts"]) == ["n2"]
        deadline = time.time() + 5
        while client.get(f"/api/jobs/{job_id}").json()["cleanup_pending"] and time.time() < deadline:
            time.sleep(0.05)
        job = client.get(f"/api/jobs/{job_id}").json()
        assert job["cleanup_pending"] is False
        assert job["summary"]["cleanup"] == {"done": ["n1", "n2"], "failed": {}, "attempts": 2}
    assert events


def test_cleanup_gives_up_after_three_attempts(tmp_path, monkeypatch):
    fake, db = _app_dir(tmp_path, monkeypatch)
    host = db.get_host(add_host(db, "n1"))
    job_id = db.create_job("scan", {}, [host])
    db.mark_job_running(job_id)
    db.close()
    fake.unreachable = {"n1"}
    for attempt in (1, 2, 3):
        with TestClient(create_app(tmp_path)) as client:
            _login(client)
            job = _wait_cleanup(client, job_id, attempt)
            events = wait_event(client, job_id, "giving up after 3 attempt(s)") if attempt == 3 else []
    with TestClient(create_app(tmp_path)) as client:  # a 4th start does not run cleanup.yml again
        _login(client)
        time.sleep(0.3)
        job = client.get(f"/api/jobs/{job_id}").json()
    assert job["summary"]["cleanup"]["gave_up"] is True and list(job["summary"]["cleanup"]["failed"]) == ["n1"]
    assert job["cleanup_pending"] is False and len(fake.calls) == 3
    assert any("giving up after 3 attempt(s)" in e["stdout"] and "by hand on n1" in e["stdout"] for e in events)
