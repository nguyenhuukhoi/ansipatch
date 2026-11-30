import sqlite3
from datetime import timedelta

import pytest

from app.db import DB, SETTING_DEFAULTS
from conftest import add_host


def test_init_seeds_default_schedule_once(tmp_path):
    path = str(tmp_path / "x.db")
    first = DB(path)
    first.init_schema()
    first.init_schema()  # idempotent
    first.close()
    second = DB(path)
    second.init_schema()
    schedules = second.list_schedules()
    assert len(schedules) == 1
    assert schedules[0]["kind"] == "scan" and schedules[0]["params"] == {"all_hosts": True}
    second.close()


def test_settings_defaults_and_update(db):
    assert db.get_settings() == SETTING_DEFAULTS
    updated = db.update_settings({"max_concurrent_jobs": 4, "ssh_key_path": "/root/.ssh/id_ed25519"})
    assert updated["max_concurrent_jobs"] == 4
    assert updated["ssh_key_path"] == "/root/.ssh/id_ed25519"
    with pytest.raises(KeyError):
        db.update_settings({"bogus": 1})


def test_host_crud_and_unique_name(db):
    host_id = add_host(db, "node1", groups=["lab", "ubuntu"])
    host = db.get_host(host_id)
    assert host["groups"] == ["lab", "ubuntu"]
    assert host["updates_total"] == 0 and host["reboot_required"] is False
    with pytest.raises(sqlite3.IntegrityError):
        add_host(db, "node1")
    assert db.update_host(host_id, {"name": "node1b", "address": "198.51.100.9", "ssh_user": "root",
                                    "ssh_port": 2222, "groups": ["db"], "notes": "n"})
    assert db.get_host(host_id)["ssh_port"] == 2222
    assert db.delete_host(host_id)
    assert db.get_host(host_id) is None
    assert not db.delete_host(host_id)


def _updates(*names, security=()):
    return [{"name": n, "current_version": "1", "new_version": "2", "repo": "r", "is_security": n in security}
            for n in names]


def test_apply_host_result_replaces_pending_updates(db):
    host_id = add_host(db, "node1")
    db.apply_host_result(host_id, {"os": "Ubuntu 24.04", "kernel": "6.8", "pkg_mgr": "apt",
                                   "reboot_required": False, "updates": _updates("a", "b", "c")})
    db.apply_host_result(host_id, {"os": "Ubuntu 24.04", "kernel": "6.8", "pkg_mgr": "apt",
                                   "reboot_required": True, "updates": _updates("x", "y", security=("y",))})
    host = db.get_host(host_id)
    assert [u["name"] for u in db.list_updates(host_id)] == ["y", "x"]  # security first
    assert host["updates_total"] == 2 and host["updates_security"] == 1
    assert host["reboot_required"] is True and host["last_contact_ok"] is True
    assert host["last_scan_at"] and host["os"] == "Ubuntu 24.04"


def test_apply_host_result_is_atomic(db):
    host_id = add_host(db, "node1")
    db.apply_host_result(host_id, {"updates": _updates("keep1", "keep2")})
    broken = {"updates": [{"name": "ok"}, {"no_name": True}]}  # KeyError half-way through the insert
    with pytest.raises(KeyError):
        db.apply_host_result(host_id, broken)
    assert {u["name"] for u in db.list_updates(host_id)} == {"keep1", "keep2"}


def test_apply_host_result_for_deleted_host(db):
    assert db.apply_host_result(999, {"updates": _updates("a")}) is False


def test_touch_host_contact(db):
    host_id = add_host(db, "node1")
    db.touch_host_contact(host_id, ok=False, error="UNREACHABLE: timeout")
    host = db.get_host(host_id)
    assert host["last_contact_ok"] is False and host["last_error"] == "UNREACHABLE: timeout"
    assert host["last_seen_ok"] is None
    db.touch_host_contact(host_id, ok=True)
    host = db.get_host(host_id)
    assert host["last_contact_ok"] is True and host["last_error"] is None and host["last_seen_ok"]


def test_resolve_targets(db):
    a = add_host(db, "a", groups=["web"])
    b = add_host(db, "b", groups=["db"])
    c = add_host(db, "c", groups=["web", "db"])
    ids = lambda hosts: [h["id"] for h in hosts]  # noqa: E731
    assert ids(db.resolve_targets([], [], True)) == [a, b, c]
    assert ids(db.resolve_targets([], ["web"], False)) == [a, c]
    assert ids(db.resolve_targets([b], ["web"], False)) == [a, b, c]
    assert db.resolve_targets([], ["nope"], False) == []


def test_job_lifecycle(db):
    h1, h2 = add_host(db, "h1"), add_host(db, "h2")
    hosts = [db.get_host(h1), db.get_host(h2)]
    job_id = db.create_job("patch", {"mode": "security"}, hosts, trigger="manual")
    job = db.get_job(job_id)
    assert job["status"] == "queued" and job["host_count"] == 2 and job["params"] == {"mode": "security"}
    assert [r["status"] for r in db.job_hosts(job_id)] == ["pending", "pending"]
    assert db.mark_job_running(job_id)
    assert not db.mark_job_running(job_id)  # only from queued
    db.update_job_host(job_id, "h1", status="changed", changed_pkgs=[{"name": "a", "from": "1", "to": "2"}])
    db.update_job_host(job_id, "h2", status="failed", error="boom")
    db.finish_job(job_id, "partial", {"hosts": {"changed": 1, "failed": 1}})
    job = db.get_job(job_id)
    assert job["status"] == "partial" and job["failed_count"] == 1 and job["finished_at"]
    rows = {r["host_name"]: r for r in db.job_hosts(job_id)}
    assert rows["h1"]["changed_pkgs"][0]["to"] == "2"
    assert [j["id"] for j in db.list_jobs(host_id=h1)] == [job_id]
    assert db.list_jobs(status="failed") == []


def test_cancel_queued_job(db):
    h1 = add_host(db, "h1")
    job_id = db.create_job("scan", {}, [db.get_host(h1)])
    assert db.cancel_queued_job(job_id)
    assert db.get_job(job_id)["status"] == "canceled"
    assert db.job_hosts(job_id)[0]["status"] == "canceled"
    assert not db.cancel_queued_job(job_id)


def test_recover_jobs_after_restart(db):
    h1 = add_host(db, "h1")
    running = db.create_job("scan", {}, [db.get_host(h1)])
    db.mark_job_running(running)
    queued = db.create_job("scan", {}, [db.get_host(h1)])
    assert db.recover_jobs() == ([queued], [running])  # (re-queue, clean up)
    job = db.get_job(running)
    assert job["status"] == "failed" and "restarted" in job["summary"]["error"]
    assert db.job_hosts(running)[0]["status"] == "failed"


def test_events_and_purge(db):
    h1 = add_host(db, "h1")
    job_id = db.create_job("scan", {}, [db.get_host(h1)])
    first = db.add_event(job_id, None, "playbook_on_task_start", "t", "TASK [t]")
    db.add_event(job_id, "h1", "runner_on_ok", "t", "ok: [h1]")
    assert len(db.list_events(job_id)) == 2
    assert [e["stdout"] for e in db.list_events(job_id, after_id=first)] == ["ok: [h1]"]
    db.finish_job(job_id, "success", {})
    db.execute("UPDATE jobs SET finished_at = '2000-01-01T00:00:00Z' WHERE id = ?", (job_id,))
    assert db.purge_jobs(30) == [job_id]
    assert db.get_job(job_id) is None and db.list_events(job_id) == []  # cascade


def test_sessions(db):
    user_id = db.create_user("admin", "hash", must_change=True)
    db.create_session("tok", user_id, timedelta(hours=1))
    assert db.session_user("tok")["username"] == "admin"
    db.create_session("old", user_id, timedelta(seconds=-5))
    assert db.session_user("old") is None
    db.delete_user_sessions(user_id, keep="tok")
    assert db.session_user("tok") is not None
    db.delete_session("tok")
    assert db.session_user("tok") is None


# ----------------------------------------------------------------------------- v5 (2.3.0)
V4_JOB_HOSTS = """CREATE TABLE job_hosts (
    id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE, host_id INTEGER,
    host_name TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', changed_pkgs_json TEXT NOT NULL DEFAULT '[]',
    result_json TEXT NOT NULL DEFAULT '{}', recap_json TEXT NOT NULL DEFAULT '{}', error TEXT,
    plan_json TEXT NOT NULL DEFAULT '[]', UNIQUE (job_id, host_name))"""


def _to_v4(path):
    """Turn a fresh database into the 2.2.0 layout: no snapshot_hints, job_hosts.host_id without FK."""
    raw = sqlite3.connect(path)
    raw.executescript(f"""
        PRAGMA foreign_keys=OFF;
        DROP TABLE snapshot_hints;
        ALTER TABLE job_hosts RENAME TO job_hosts_v5;
        {V4_JOB_HOSTS};
        INSERT INTO job_hosts SELECT * FROM job_hosts_v5;
        DROP TABLE job_hosts_v5;
        CREATE INDEX ix_job_hosts_host ON job_hosts(host_id);
        PRAGMA user_version = 0;
    """)
    raw.close()


def test_migration_v4_to_v5(tmp_path):
    from app.checkpoints import normalize_checkpoint
    from conftest import CHECKPOINT_MARKER

    path = str(tmp_path / "v4.db")
    db = DB(path)
    db.init_schema()
    assert db.one("PRAGMA user_version")["user_version"] == 7
    h1, gone = add_host(db, "grafana"), add_host(db, "gone")
    patch = db.create_job("patch", {}, [db.get_host(h1), db.get_host(gone)])
    db.save_checkpoint(patch, h1, "grafana", normalize_checkpoint(CHECKPOINT_MARKER))
    plan = [{"name": "curl", "to": "8.5.0-2ubuntu10.15", "action": "downgrade", "snapshot": "20260926T125410Z"},
            {"name": "tzdata", "to": "2025b-0ubuntu0.24.04.1", "action": "downgrade", "snapshot": "20250219T212000Z"},
            {"name": "postgresql-16", "to": "16.10-0ubuntu0.24.04.1", "action": "excluded", "snapshot": None}]
    rb = db.create_job("rollback", {}, [db.get_host(h1)], source_job_id=patch, plans={h1: plan})
    db.update_job_host(rb, "grafana", status="changed", changed_pkgs=[
        {"name": "curl", "from": "8.5.0-2ubuntu10.16", "to": "8.5.0-2ubuntu10.15"}])  # tzdata not reported
    failed = db.create_job("rollback", {}, [db.get_host(h1)], source_job_id=patch,
                           plans={h1: [dict(plan[1], snapshot="20261117T010138Z")]})
    db.update_job_host(failed, "grafana", status="failed", changed_pkgs=[
        {"name": "tzdata", "from": "x", "to": "2025b-0ubuntu0.24.04.1"}])
    db.finish_job(rb, "success", {})
    db.close()
    _to_v4(path)
    raw = sqlite3.connect(path)
    raw.execute("DELETE FROM hosts WHERE id = ?", (gone,))  # 2.2.0 kept the dangling host id
    raw.commit()
    raw.close()

    db = DB(path)
    db.init_schema()
    assert db.one("PRAGMA user_version")["user_version"] == 7
    sql = db.one("SELECT sql FROM sqlite_master WHERE name = 'job_hosts'")["sql"]
    assert "REFERENCES hosts(id) ON DELETE SET NULL" in sql
    assert db.one("SELECT name FROM sqlite_master WHERE name = 'ix_job_hosts_host'") is not None
    rows = {r["host_name"]: r for r in db.job_hosts(patch)}
    assert rows["gone"]["host_id"] is None and rows["grafana"]["host_id"] == h1  # ids kept, dangling -> NULL
    assert db.job_hosts(rb)[0]["plan"][0]["name"] == "curl"
    hints = {r["name"]: r for r in db.all("SELECT * FROM snapshot_hints")}
    assert (hints["curl"]["snapshot"], hints["curl"]["source"]) == ("20260926T125410Z", "verified")
    assert hints["curl"]["seen_at"] == db.get_job(rb)["finished_at"]
    assert hints["tzdata"]["source"] == "install-time"  # not proven by a rollback (failed / not reported)
    assert hints["oldlib"]["source"] == "install-time" and len(hints) == 5  # backfill from the checkpoint
    assert db.one("PRAGMA foreign_key_check") is None
    db.delete_host(h1)
    assert db.job_hosts(rb)[0]["host_id"] is None  # ON DELETE SET NULL works after the rebuild
    db.close()

    again = DB(path)  # idempotent
    again.init_schema()
    assert again.one("SELECT COUNT(*) AS n FROM snapshot_hints")["n"] == 5
    assert again.one("PRAGMA user_version")["user_version"] == 7
    again.close()


def test_snapshot_hint_precedence(db):
    key = [("openssl", "3.0.13-0ubuntu3.15")]

    def put(snapshot, source, seen_at=None):
        db.upsert_snapshot_hint("openssl", "3.0.13-0ubuntu3.15", "noble", "amd64", snapshot, source, seen_at)
        row = db.snapshot_hints("noble", "amd64", key)[key[0]]
        return row["snapshot"], row["source"]

    assert put("20261117T010138Z", "install-time") == ("20261117T010138Z", "install-time")
    # a later install time never replaces an earlier one
    assert put("20261120T000000Z", "install-time") == ("20261117T010138Z", "install-time")
    assert put("20260926T125410Z", "install-time") == ("20260926T125410Z", "install-time")
    assert put("20260929T184022Z", "launchpad") == ("20260929T184022Z", "launchpad")
    # install-time never replaces launchpad
    assert put("20230301T000000Z", "install-time") == ("20260929T184022Z", "launchpad")
    assert put("20260926T125410Z", "verified", "2026-11-17T01:05:00Z") == ("20260926T125410Z", "verified")
    # launchpad never replaces verified
    assert put("20260930T000000Z", "launchpad") == ("20260926T125410Z", "verified")
    # between two verified hints the newest verification wins
    assert put("20260927T000000Z", "verified", "2026-11-01T00:00:00Z") == ("20260926T125410Z", "verified")
    assert put("20260928T000000Z", "verified", "2026-11-25T00:00:00Z") == ("20260928T000000Z", "verified")
    assert db.snapshot_hints("jammy", "amd64", key) == {} and db.snapshot_hints("noble", "i386", key) == {}
    with pytest.raises(ValueError):
        db.upsert_snapshot_hint("x", "1", "noble", "amd64", "20260101T000000Z", "guess")
    assert db.upsert_snapshot_hints(None, "amd64", [("x", "1", "20260101T000000Z")], "verified") == 0
    with pytest.raises(sqlite3.IntegrityError):  # the CHECK constraint backs the Python check
        db.execute("INSERT INTO snapshot_hints (name, version, codename, arch, snapshot, source, seen_at) "
                   "VALUES ('x', '1', 'noble', 'amd64', '20260101T000000Z', 'guess', 'now')")


def test_prepare_job_hosts_by_id(db):
    a, b, c = add_host(db, "a"), add_host(db, "b"), add_host(db, "c")
    job_id = db.create_job("scan", {}, [db.get_host(a), db.get_host(b), db.get_host(c)])
    # swap the names of a and b, delete c
    db.update_host(a, {"name": "tmp", "address": "198.51.100.1", "ssh_user": "u", "ssh_port": 22})
    db.update_host(b, {"name": "a", "address": "198.51.100.1", "ssh_user": "u", "ssh_port": 22})
    db.update_host(a, {"name": "b", "address": "198.51.100.1", "ssh_user": "u", "ssh_port": 22})
    db.delete_host(c)
    deleted, renamed = db.prepare_job_hosts(job_id)
    assert deleted == ["c"] and sorted(renamed) == [("a", "b"), ("b", "a")]
    rows = {r["host_id"]: r for r in db.job_hosts(job_id)}
    assert rows[a]["host_name"] == "b" and rows[b]["host_name"] == "a"
    assert rows[None]["host_name"] == "c" and rows[None]["status"] == "failed"
    assert rows[None]["error"] == "host was deleted"
    assert [h["name"] for h in db.job_inventory_hosts(job_id)] == ["a", "b"]
    assert db.prepare_job_hosts(job_id) == (["c"], [])  # nothing left to rename


def test_tx_commit_failure_rolls_back_and_keeps_connection_usable(db):
    """F-06: a COMMIT that fails (deferred foreign key) must not leave the shared connection
    inside the transaction; the original error is raised and the next transaction works."""
    host_id = add_host(db, "node1")
    with pytest.raises(sqlite3.IntegrityError):
        with db.tx() as c:
            c.execute("PRAGMA defer_foreign_keys = ON")  # FK checked at COMMIT, not per statement
            c.execute("INSERT INTO job_hosts (job_id, host_id, host_name) VALUES (?, ?, ?)", (999999, host_id, "x"))
    assert not db._conn.in_transaction
    assert db.one("SELECT COUNT(*) AS n FROM job_hosts")["n"] == 0
    with db.tx() as c:  # would raise "cannot start a transaction within a transaction" before the fix
        c.execute("UPDATE hosts SET notes = 'ok' WHERE id = ?", (host_id,))
    assert db.get_host(host_id)["notes"] == "ok"


def test_tx_statement_error_rolls_back(db):
    host_id = add_host(db, "node1")
    with pytest.raises(RuntimeError):
        with db.tx() as c:
            c.execute("UPDATE hosts SET notes = 'changed' WHERE id = ?", (host_id,))
            raise RuntimeError("boom")
    assert not db._conn.in_transaction
    assert db.get_host(host_id)["notes"] == ""


# --------------------------------------------------------------------------- retention exclusions (F-07)
OLD = "2000-01-01T00:00:00Z"


def _old_job(db, kind="patch", host="h1", **kw):
    from app.checkpoints import normalize_checkpoint
    from conftest import CHECKPOINT_MARKER

    host_id = (db.one("SELECT id FROM hosts WHERE name = ?", (host,)) or {}).get("id") or add_host(db, host)
    job_id = db.create_job(kind, kw.pop("params", {}), [db.get_host(host_id)], **kw)
    db.mark_job_running(job_id)
    if kind == "patch":
        db.save_checkpoint(job_id, host_id, host, normalize_checkpoint(CHECKPOINT_MARKER))
    db.finish_job(job_id, "success", {})
    db.set_cleanup_pending(job_id, False)
    db.execute("UPDATE jobs SET finished_at = ? WHERE id = ?", (OLD, job_id))
    db.execute("UPDATE checkpoints SET created_at = ? WHERE job_id = ?", (OLD, job_id))
    return job_id, host_id


def test_purge_jobs_baseline_old_patch_job_goes(db):
    job_id, _ = _old_job(db)
    assert db.purge_jobs(30, 30) == [job_id] and db.list_checkpoints(job_id) == []


def test_purge_jobs_keeps_cleanup_pending(db):
    job_id, _ = _old_job(db, kind="scan")
    db.set_cleanup_pending(job_id, True)
    assert db.purge_jobs(30, 30) == []
    db.set_cleanup_pending(job_id, False)
    assert db.purge_jobs(30, 30) == [job_id]


def test_purge_keeps_the_source_of_an_active_job(db):
    patch_id, host_id = _old_job(db)
    rollback = db.create_job("rollback", {"hosts": [host_id]}, [db.get_host(host_id)], source_job_id=patch_id)
    assert db.purge_checkpoints(30) == [] and db.purge_jobs(30, 30) == []
    assert db.get_job(rollback)["source_job_id"] == patch_id  # not set NULL by a purge
    db.mark_job_running(rollback)
    assert db.purge_checkpoints(30) == [] and db.purge_jobs(30, 30) == []
    db.finish_job(rollback, "success", {})
    assert len(db.purge_checkpoints(30)) == 1 and db.purge_jobs(30, 30) == [patch_id]


def test_purge_keeps_the_source_of_an_enabled_schedule(db):
    patch_id, host_id = _old_job(db)
    sched = db.create_schedule({"name": "rb", "cron": "", "kind": "rollback", "params": {}, "enabled": True,
                                "once_at": "2099-01-01T00:00:00Z", "source_job_id": patch_id})
    assert db.purge_checkpoints(30) == [] and db.purge_jobs(30, 30) == []
    db.disable_schedule(sched)
    assert len(db.purge_checkpoints(30)) == 1 and db.purge_jobs(30, 30) == [patch_id]


def test_purge_jobs_keeps_patch_jobs_with_checkpoints_in_retention(db):
    patch_id, _ = _old_job(db)
    db.execute("UPDATE checkpoints SET created_at = ? WHERE job_id = ?",
               ("2026-11-20T00:00:00Z", patch_id))  # job retention passed, checkpoint retention not
    assert db.purge_jobs(30, 10_000) == []
    assert db.purge_jobs(30, 1) == [patch_id]


def test_purge_keeps_checkpoints_an_active_etc_job_refers_to(db):
    patch_id, host_id = _old_job(db)
    cp_id = db.list_checkpoints(patch_id)[0]["id"]
    # an /etc compare queued without source_job_id: only params.checkpoint_id points at the checkpoint
    etc = db.create_job("etc-diff", {"checkpoint_id": cp_id, "hosts": [host_id]}, [db.get_host(host_id)])
    assert db.purge_checkpoints(30) == [] and db.purge_jobs(30, 30) == []
    db.cancel_queued_job(etc)
    assert [r["id"] for r in db.purge_checkpoints(30)] == [cp_id]
