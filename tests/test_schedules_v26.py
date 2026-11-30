"""2.6 #10: reboot schedules, one-off schedules (once_at) for every kind, scheduled rollbacks."""
import sys
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.auth import hash_password
from app.main import create_app, open_db
from app.models import RollbackIn, ScheduleIn, check_once_at
from app.rollback import RollbackError
from app.runner import NoTargets
from app.scheduler import Scheduler
from conftest import CHANGED, CHECKPOINT_MARKER, add_host, make_patch_job

HDR = {"X-Requested-With": "ansipatch"}


def future(**kw) -> str:
    return (datetime.now(timezone.utc) + timedelta(**(kw or {"hours": 2}))).strftime("%Y-%m-%dT%H:%M:%SZ")


# ----------------------------------------------------------------------------- validation
def test_schedule_needs_cron_xor_once_at():
    with pytest.raises(ValueError, match="either a cron"):
        ScheduleIn(name="x", kind="scan", params={"all_hosts": True})
    with pytest.raises(ValueError, match="either a cron"):
        ScheduleIn(name="x", kind="scan", cron="0 6 * * *", once_at=future(), params={"all_hosts": True})
    s = ScheduleIn(name="x", kind="reboot", once_at=future(), params={"all_hosts": True, "mode": "all"})
    assert s.row()["cron"] == "" and s.row()["once_at"].endswith("Z")
    assert s.job_params() == {"hosts": [], "groups": [], "all_hosts": True, "serial": 1, "force": False}
    forced = ScheduleIn(name="x", kind="reboot", once_at=future(), params={"all_hosts": True, "force": True})
    assert forced.job_params()["force"] is True
    assert "force" not in ScheduleIn(name="x", kind="patch", cron="0 6 * * *",
                                     params={"all_hosts": True, "force": True}).job_params()
    cron = ScheduleIn(name="x", kind="scan", cron=" 0  6 * * * ", params={"all_hosts": True})
    assert cron.row()["cron"] == "0 6 * * *" and cron.row()["once_at"] is None


def test_once_at_bounds():
    now = datetime(2026, 11, 25, 12, 0, tzinfo=timezone.utc)
    assert check_once_at(datetime(2026, 11, 25, 13, 0), now) == datetime(2026, 11, 25, 13, 0, tzinfo=timezone.utc)
    with pytest.raises(ValueError, match="future"):
        check_once_at(datetime(2026, 11, 25, 11, 0, tzinfo=timezone.utc), now)
    with pytest.raises(ValueError, match="one year"):
        check_once_at(datetime(2027, 12, 1, tzinfo=timezone.utc), now)
    past = "2020-01-01T00:00:00Z"
    with pytest.raises(ValueError, match="future"):
        ScheduleIn(name="x", kind="scan", once_at=past, params={"all_hosts": True})
    # a one-off that already ran (disabled) can still be renamed
    assert ScheduleIn(name="y", kind="scan", once_at=past, enabled=False, params={"all_hosts": True}).row()[
        "once_at"] == "2020-01-01T00:00:00Z"


def test_rollback_schedule_rules():
    with pytest.raises(ValueError, match="needs once_at and source_job_id"):
        ScheduleIn(name="x", kind="rollback", once_at=future(), params={})
    with pytest.raises(ValueError, match="needs once_at and source_job_id"):
        ScheduleIn(name="x", kind="rollback", cron="0 1 * * *", source_job_id=3, params={})
    with pytest.raises(ValueError, match="only used by rollback"):
        ScheduleIn(name="x", kind="scan", cron="0 1 * * *", source_job_id=3, params={"all_hosts": True})
    with pytest.raises(ValueError, match="invalid rollback options"):
        ScheduleIn(name="x", kind="rollback", once_at=future(), source_job_id=3, params={"mode": "all"})
    s = ScheduleIn(name="x", kind="rollback", once_at=future(), source_job_id=3, params={"dry_run": True})
    assert s.job_params() == {"hosts": [], "dry_run": True, "restart_services": True, "reboot": "never", "serial": 1,
                              "method": "packages", "allow_drift": False}
    with pytest.raises(ValueError, match="future"):
        RollbackIn(run_at="2020-01-01T00:00:00Z")
    assert RollbackIn(run_at=future(), name=" later ", method="fs").params() == {
        "hosts": [], "dry_run": False, "restart_services": True, "reboot": "never", "serial": 1, "method": "fs",
        "allow_drift": False}


# ----------------------------------------------------------------------------- Scheduler.fire (fake runner)
class FakeRunner:
    def __init__(self, error=None):
        self.calls, self.error = [], error

    def submit(self, kind, params, trigger="manual", name=None):
        self.calls.append(("submit", kind, params, trigger))
        if self.error:
            raise self.error
        return 41

    def submit_rollback(self, source_job_id, params, trigger="manual", name=None, strict=True):
        self.calls.append(("rollback", source_job_id, params, trigger, strict))
        if self.error:
            raise self.error
        return 42, []


def _schedule(db, **kw):
    data = {"name": "s", "cron": "", "kind": "scan", "params": {"all_hosts": True}, "enabled": True,
            "once_at": None, "source_job_id": None}
    data.update(kw)
    return db.create_schedule(data)


def test_fire_once_disables_and_keeps_the_job_link(db, tmp_path):
    runner = FakeRunner()
    sched = Scheduler(db, runner, tmp_path)
    sid = _schedule(db, kind="reboot", once_at=future(), params={"all_hosts": True, "serial": 2})
    assert sched.fire(sid) == 41
    s = db.get_schedule(sid)
    assert (s["enabled"], s["last_job_id"], s["last_error"]) == (False, 41, None) and s["last_run_at"]
    assert runner.calls == [("submit", "reboot", {"all_hosts": True, "serial": 2}, "schedule:s")]
    cron = _schedule(db, name="c", cron="0 6 * * *")
    assert sched.fire(cron) == 41 and db.get_schedule(cron)["enabled"] is True  # repeating: stays on


def test_fire_rollback_and_errors_go_to_last_error(db, tmp_path):
    runner = FakeRunner()
    sched = Scheduler(db, runner, tmp_path)
    job_id, _ = make_patch_job(db, [{"name": "web1", "changed": CHANGED, "checkpoint": CHECKPOINT_MARKER}])
    sid = _schedule(db, name="rollback of job #1", kind="rollback", once_at=future(), source_job_id=job_id,
                    params={"hosts": [], "dry_run": True})
    assert sched.fire(sid) == 42
    assert runner.calls[-1] == ("rollback", job_id, {"hosts": [], "dry_run": True}, "schedule:rollback of job #1",
                                False)  # planned at fire time, ineligible hosts left out
    assert db.get_schedule(sid)["enabled"] is False

    failing = Scheduler(db, FakeRunner(RollbackError(400, "nothing to roll back in job #1")), tmp_path)
    sid2 = _schedule(db, name="r2", kind="rollback", once_at=future(), source_job_id=job_id, params={})
    assert failing.fire(sid2) is None
    s = db.get_schedule(sid2)
    assert s["last_error"] == "nothing to roll back in job #1" and s["enabled"] is False and s["last_job_id"] is None

    no_hosts = Scheduler(db, FakeRunner(NoTargets("x")), tmp_path)
    sid3 = _schedule(db, name="c", cron="0 6 * * *", params={"groups": ["none"]})
    assert no_hosts.fire(sid3) is None
    s = db.get_schedule(sid3)
    assert s["last_error"] == "no host matches the schedule's targets" and s["enabled"] is True
    assert sched.fire(sid3) == 41 and db.get_schedule(sid3)["last_error"] is None  # a good run clears it

    db.execute("DELETE FROM jobs WHERE id = ?", (job_id,))  # the source job was purged
    sid4 = _schedule(db, name="r4", kind="rollback", once_at=future(), source_job_id=None, params={})
    assert sched.fire(sid4) is None and "no longer exists" in db.get_schedule(sid4)["last_error"]


def test_sync_registers_and_removes_date_triggers(db, tmp_path):
    from apscheduler.triggers.date import DateTrigger

    sched = Scheduler(db, FakeRunner(), tmp_path)  # not started: jobs stay pending, lookups still work
    sid = _schedule(db, once_at=future())
    sched.sync(sid)
    job = sched.sched.get_job(f"schedule-{sid}")
    assert isinstance(job.trigger, DateTrigger)
    db.update_schedule(sid, dict(db.get_schedule(sid), enabled=False))
    sched.sync(sid)
    assert sched.sched.get_job(f"schedule-{sid}") is None
    missed = _schedule(db, name="m", once_at="2026-01-01T00:00:00Z")
    sched.sync(missed)  # AnsiPatch was down at that time: disabled with a reason, not silently dropped
    s = db.get_schedule(missed)
    assert s["enabled"] is False and s["last_error"].startswith("missed:")
    assert sched.sched.get_job(f"schedule-{missed}") is None


# ----------------------------------------------------------------------------- API
@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "ansible_runner", None)
    db = open_db(tmp_path)
    db.create_user("admin", hash_password("pw-123456"), must_change=False)
    db.close()
    with TestClient(create_app(tmp_path)) as c:
        assert c.post("/api/login", json={"username": "admin", "password": "pw-123456"}).status_code == 200
        yield c


def test_api_once_and_reboot_schedules(client):
    client.post("/api/hosts", json={"name": "h1", "address": "192.0.2.1"}, headers=HDR)
    when = future(days=2)
    r = client.post("/api/schedules", json={"name": "Reboot once", "kind": "reboot", "once_at": when,
                                            "params": {"all_hosts": True}}, headers=HDR)
    assert r.status_code == 201
    s = r.json()
    assert (s["cron"], s["once_at"], s["next_run_at"], s["last_error"], s["source_job_id"]) == ("", when, when, None, None)
    r = client.post(f"/api/schedules/{s['id']}/run", headers=HDR)  # run now = its one run
    assert r.status_code == 201
    s = next(x for x in client.get("/api/schedules").json() if x["id"] == s["id"])
    assert s["enabled"] is False and s["last_job_id"] == r.json()["id"] and s["next_run_at"] is None
    assert client.post("/api/schedules", json={"name": "bad", "kind": "scan", "cron": "0 1 * * *",
                                               "once_at": when, "params": {"all_hosts": True}},
                       headers=HDR).status_code == 422
    assert client.post("/api/schedules", json={"name": "r", "kind": "rollback", "cron": "0 1 * * *",
                                               "source_job_id": 1, "params": {}}, headers=HDR).status_code == 422


def test_api_rollback_run_at_creates_a_one_off_schedule(client):
    db = client.app.state.db
    job_id, ids = make_patch_job(db, [{"name": "web1", "changed": CHANGED, "checkpoint": CHECKPOINT_MARKER}])
    when = future(hours=3)
    r = client.post(f"/api/jobs/{job_id}/rollback", json={"run_at": when, "dry_run": True}, headers=HDR)
    assert r.status_code == 201
    s = r.json()["schedule"]
    assert (s["name"], s["kind"], s["once_at"], s["source_job_id"], s["enabled"]) == (
        f"rollback of job #{job_id}", "rollback", when, job_id, True)
    assert s["params"]["dry_run"] is True and s["next_run_at"] == when
    assert client.get("/api/jobs", params={"kind": "rollback"}).json() == []  # nothing started now

    # refused early with the rollback API's own message
    r = client.post(f"/api/jobs/{job_id}/rollback", json={"run_at": when, "hosts": [999]}, headers=HDR)
    assert r.status_code == 400 and "not part of job" in r.json()["detail"]
    dry_id, _ = make_patch_job(db, [{"name": "web2", "changed": CHANGED, "checkpoint": CHECKPOINT_MARKER}],
                               dry_run=True)
    r = client.post(f"/api/jobs/{dry_id}/rollback", json={"run_at": when}, headers=HDR)
    assert r.status_code == 400 and "dry run" in r.json()["detail"]
    assert client.post(f"/api/jobs/{job_id}/rollback", json={"run_at": "2020-01-01T00:00:00Z"},
                       headers=HDR).status_code == 422

    # the host is gone when it fires: no job, last_error, disabled
    db.delete_host(ids["web1"])
    r = client.post(f"/api/schedules/{s['id']}/run", headers=HDR)
    assert r.status_code == 400 and "nothing to roll back" in r.json()["detail"]
    s = next(x for x in client.get("/api/schedules").json() if x["id"] == s["id"])
    assert s["enabled"] is False and "host was deleted" in s["last_error"]


def test_api_scheduled_rollback_fires_a_rollback_job(client):
    db = client.app.state.db
    job_id, ids = make_patch_job(db, [{"name": "web1", "changed": CHANGED, "checkpoint": CHECKPOINT_MARKER}])
    s = client.post(f"/api/jobs/{job_id}/rollback", json={"run_at": future(), "name": "Undo #1 tonight"},
                    headers=HDR).json()["schedule"]
    r = client.post(f"/api/schedules/{s['id']}/run", headers=HDR)
    assert r.status_code == 201
    for _ in range(200):
        job = client.get(f"/api/jobs/{r.json()['id']}").json()
        if job["status"] not in ("queued", "running"):
            break
        time.sleep(0.02)
    assert job["kind"] == "rollback" and job["source_job_id"] == job_id
    assert job["trigger"] == "schedule:Undo #1 tonight" and job["hosts"][0]["plan"]
    edited = client.put(f"/api/schedules/{s['id']}", json={
        "name": "renamed", "kind": "rollback", "once_at": s["once_at"], "source_job_id": job_id, "enabled": False,
        "params": s["params"]}, headers=HDR)
    assert edited.status_code == 200 and edited.json()["name"] == "renamed"
    assert client.put("/api/schedules/999", json={"name": "x", "kind": "scan", "cron": "0 1 * * *",
                                                  "params": {"all_hosts": True}}, headers=HDR).status_code == 404


# ----------------------------------------------------------------------------- F-13 / F-15
def test_one_off_fires_once_even_when_triggered_twice(db, tmp_path):
    """F-15: DateTrigger + "Run now" (or a crash and a restart): the one-off is claimed before its job."""
    runner = FakeRunner()
    sched = Scheduler(db, runner, tmp_path)
    sid = _schedule(db, kind="patch", once_at=future(), params={"all_hosts": True, "dry_run": True})
    assert sched.fire(sid) == 41
    assert sched.fire(sid) is None  # already consumed
    assert [c[0] for c in runner.calls] == ["submit"]
    assert db.claim_once_schedule(sid) is False
    cron = _schedule(db, name="c", cron="0 6 * * *")
    assert db.claim_once_schedule(cron) is False  # repeating schedules are never claimed
    assert sched.fire(cron) == 41 and sched.fire(cron) == 41


def test_claim_happens_before_the_job_is_queued(db, tmp_path):
    seen = []

    class Watching(FakeRunner):
        def submit(self, kind, params, trigger="manual", name=None):
            seen.append(db.get_schedule(sid)["enabled"])  # a crash here must not run it again
            return super().submit(kind, params, trigger, name)

    sched = Scheduler(db, Watching(), tmp_path)
    sid = _schedule(db, once_at=future())
    assert sched.fire(sid) == 41 and seen == [False]


def test_run_now_refuses_while_the_previous_job_is_active(db, tmp_path):
    from app.scheduler import ScheduleBusy

    sched = Scheduler(db, FakeRunner(), tmp_path)
    host_id = add_host(db, "h1")
    sid = _schedule(db, name="c", cron="0 6 * * *")
    job_id = db.create_job("scan", {"all_hosts": True}, [db.get_host(host_id)])
    db.mark_schedule_run(sid, job_id)
    with pytest.raises(ScheduleBusy, match=f"job #{job_id} of this schedule is still queued"):
        sched.run_now(sid)
    db.finish_job(job_id, "success", {})
    assert sched.run_now(sid) == 41
    sched._firing.add(sid)  # a fire of the same schedule in progress (double click / cron at the same time)
    with pytest.raises(ScheduleBusy, match="being started right now"):
        sched.run_now(sid)
    assert sched.fire(sid) is None
    sched._firing.discard(sid)
    with pytest.raises(KeyError):
        sched.run_now(9999)
    once = _schedule(db, name="o", once_at=future())
    assert sched.run_now(once) == 41
    with pytest.raises(ScheduleBusy, match="already ran or is disabled"):
        sched.run_now(once)


def test_api_run_now_conflicts(client):
    db = client.app.state.db
    client.post("/api/hosts", json={"name": "h1", "address": "192.0.2.1"}, headers=HDR)
    s = client.post("/api/schedules", json={"name": "Nightly patch", "kind": "patch", "cron": "0 2 * * *",
                                            "params": {"all_hosts": True, "dry_run": True}}, headers=HDR).json()
    busy_job = db.create_job("patch", {"all_hosts": True, "dry_run": True}, db.list_hosts())  # never dispatched
    db.mark_job_running(busy_job)
    db.mark_schedule_run(s["id"], busy_job)
    r = client.post(f"/api/schedules/{s['id']}/run", headers=HDR)
    assert r.status_code == 409 and f"job #{busy_job} of this schedule is still running" in r.json()["detail"]
    db.finish_job(busy_job, "success", {})
    assert client.post(f"/api/schedules/{s['id']}/run", headers=HDR).status_code == 201
    assert client.post("/api/schedules/999/run", headers=HDR).status_code == 404
    once = client.post("/api/schedules", json={"name": "Once", "kind": "scan", "once_at": future(),
                                               "params": {"all_hosts": True}}, headers=HDR).json()
    assert client.post(f"/api/schedules/{once['id']}/run", headers=HDR).status_code == 201
    r = client.post(f"/api/schedules/{once['id']}/run", headers=HDR)
    assert r.status_code == 409 and "already ran" in r.json()["detail"]


# ----------------------------------------------------------------------------- UI test B-10
def test_cron_that_never_fires_is_refused(client):
    from app.scheduler import NEVER_RUNS, validate_cron

    assert validate_cron("0 6 31 2 *") == NEVER_RUNS and validate_cron("0 6 31 4 *") == NEVER_RUNS
    assert validate_cron("0 6 29 2 *") is None  # leap day: every 4 years is fine
    pv = client.post("/api/schedules/preview", json={"cron": "0 6 31 2 *"}, headers=HDR).json()
    assert pv == {"valid": False, "error": NEVER_RUNS, "next_runs": []}
    body = {"name": "never", "kind": "scan", "cron": "0 6 31 2 *", "params": {"all_hosts": True}}
    r = client.post("/api/schedules", json=body, headers=HDR)
    assert r.status_code == 422 and "never runs" in str(r.json()["detail"])
    s = client.post("/api/schedules", json=dict(body, cron="0 6 * * *"), headers=HDR).json()
    r = client.put(f"/api/schedules/{s['id']}", json=body, headers=HDR)
    stored = {x["id"]: x for x in client.get("/api/schedules").json()}[s["id"]]
    assert r.status_code == 422 and stored["cron"] == "0 6 * * *"
