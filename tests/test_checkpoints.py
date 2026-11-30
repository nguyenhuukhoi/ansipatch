"""v2 checkpoints: marker validation, storage, the runner pipeline (archive kept / discarded), migration."""
import json
import sqlite3

import pytest

from app.checkpoints import (archive_relpath, normalize_checkpoint, parse_manifest, remove_archive,
                             resolve_archive)
from app.db import DB
from app.runner import EventHub, JobContext, JobRunner
from conftest import CHECKPOINT_MARKER, ROOT, T_RUN, add_host


# ----------------------------------------------------------------------------- validation
def test_normalize_checkpoint_filters_untrusted_payload():
    cp = normalize_checkpoint(CHECKPOINT_MARKER)
    lines = cp["manifest"].splitlines()
    assert "bad name=1" not in lines and "-x=1" not in lines  # would become apt-get options/garbage
    assert "libfoo:i386=2.0-1" in lines and cp["pkg_count"] == 7
    assert lines == sorted(lines)
    assert cp["install_times"]["curl"] == T_RUN
    assert "not-in-manifest" not in cp["install_times"] and "libfoo:i386" not in cp["install_times"]
    assert cp["auto_pkgs"] == ["libcurl4t64", "oldlib"]
    assert cp["kernels"] == ["6.8.0-85-generic"] and cp["codename"] == "noble"


@pytest.mark.parametrize("ts", [None, "", "2026-11-16T08:00:00Z", "20261116T0800Z", "../../etc"])
def test_normalize_checkpoint_rejects_bad_timestamp(ts):
    assert normalize_checkpoint(dict(CHECKPOINT_MARKER, ts_snapshot=ts)) is None


def test_parse_manifest():
    assert parse_manifest("curl=8.5.0-2ubuntu10.15\nlibfoo:i386=1:2.0~rc1-1\njunk\n=1\n") == {
        "curl": "8.5.0-2ubuntu10.15", "libfoo:i386": "1:2.0~rc1-1"}
    assert parse_manifest(None) == {}


def test_archive_paths_stay_inside_checkpoints_dir(tmp_path):
    rel = archive_relpath(7, "lab-netbox")
    assert rel == "checkpoints/7/lab-netbox/etc.tar.gz"
    assert resolve_archive(tmp_path, rel) == (tmp_path / rel).resolve()
    assert resolve_archive(tmp_path, "checkpoints/../ansipatch.db") is None
    assert resolve_archive(tmp_path, "../outside.tar.gz") is None
    assert resolve_archive(tmp_path, None) is None


def test_remove_archive_prunes_empty_dirs(tmp_path):
    rel = archive_relpath(3, "h1")
    path = tmp_path / rel
    path.parent.mkdir(parents=True)
    path.write_bytes(b"x")
    (tmp_path / "checkpoints" / "3" / "h2").mkdir()  # another host of the same job stays
    remove_archive(tmp_path, rel)
    assert not path.exists() and not path.parent.exists()
    assert (tmp_path / "checkpoints" / "3").is_dir()
    remove_archive(tmp_path, rel)  # idempotent


# ----------------------------------------------------------------------------- storage
def test_save_list_get_checkpoint(db):
    h1 = add_host(db, "h1")
    job_id = db.create_job("patch", {}, [db.get_host(h1)])
    data = normalize_checkpoint(CHECKPOINT_MARKER)
    data.update(etc_archive_path=archive_relpath(job_id, "h1"), etc_archive_size=1234)
    db.save_checkpoint(job_id, h1, "h1", dict(data, pkg_count=1))
    second = db.save_checkpoint(job_id, h1, "h1", data)  # re-run of the same job/host replaces
    assert len(db.list_checkpoints(job_id)) == 1 and db.list_checkpoints(job_id)[0]["pkg_count"] == 7
    light = db.list_checkpoints(job_id)[0]
    assert "manifest" not in light and light["has_etc_archive"] and light["etc_archive_size"] == 1234
    assert light["kernels"] == ["6.8.0-85-generic"] and light["ts_snapshot"] == "20261116T080000Z"
    full = db.job_checkpoints(job_id)["h1"]
    assert "curl=8.5.0-2ubuntu10.15" in full["manifest"] and full["install_times"]["curl"] == T_RUN
    assert db.get_checkpoint(second)["host_name"] == "h1" and db.get_checkpoint(999) is None
    db.delete_host(h1)
    assert db.list_checkpoints(job_id)[0]["host_id"] is None  # ON DELETE SET NULL, history kept
    db.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
    assert db.list_checkpoints(job_id) == []  # cascades with its job


# ----------------------------------------------------------------------------- runner pipeline
def _ctx(db, tmp_path, dry_run):
    h1 = add_host(db, "h1")
    job_id = db.create_job("patch", {"all_hosts": True, "mode": "all", "dry_run": dry_run}, [db.get_host(h1)])
    db.mark_job_running(job_id)
    runner = JobRunner(db, tmp_path, ROOT / "ansible", EventHub())
    ctx = JobContext(runner, db.get_job(job_id), db.job_inventory_hosts(job_id))
    archive = tmp_path / archive_relpath(job_id, "h1")
    archive.parent.mkdir(parents=True)
    archive.write_bytes(b"\x1f\x8b" + b"0" * 2048)  # what ansible fetch left there
    return ctx, job_id, h1, archive


def _checkpoint_event(host="h1", marker=None):
    line = "ANSIPATCH_RESULT " + json.dumps(marker or CHECKPOINT_MARKER)
    return {"event": "runner_on_ok", "stdout": f"ok: [{host}]",
            "event_data": {"host": host, "task": "Record checkpoint", "res": {"stdout": line}}}


def test_checkpoint_marker_is_stored_not_applied_as_scan(db, tmp_path):
    ctx, job_id, h1, archive = _ctx(db, tmp_path, dry_run=False)
    db.apply_host_result(h1, {"updates": [{"name": "keep-me"}]})
    ctx.on_event(_checkpoint_event())
    cp = db.list_checkpoints(job_id)[0]
    assert cp["etc_archive_path"] == archive_relpath(job_id, "h1") and cp["etc_archive_size"] == 2050
    assert archive.exists()
    assert [u["name"] for u in db.list_updates(h1)] == ["keep-me"]  # pending updates untouched
    assert db.job_hosts(job_id)[0]["status"] == "pending"  # a checkpoint is not the host's result
    log = [e["stdout"] for e in db.list_events(job_id) if e["event_type"] == "ansipatch_checkpoint"]
    assert "7 packages" in log[0] and "2.0 KB" in log[0]


def test_dry_run_checkpoint_skips_archive(db, tmp_path):
    """Review 25/11 §2.10h: a dry run records the manifest but no /etc archive (patch.yml skips it)."""
    ctx, job_id, _, archive = _ctx(db, tmp_path, dry_run=True)
    ctx.on_event(_checkpoint_event())
    cp = db.list_checkpoints(job_id)[0]
    # a file left by an older playbook is not kept either
    assert not archive.exists() and cp["etc_archive_path"] is None and cp["etc_archive_size"] is None
    assert cp["pkg_count"] == 7 and not cp["has_etc_archive"]  # manifest kept: preview/rollback data unchanged
    log = [e["stdout"] for e in db.list_events(job_id) if e["event_type"] == "ansipatch_checkpoint"]
    assert log[0].endswith("/etc archive skipped (dry run)") and "missing" not in log[0]


def test_real_run_checkpoint_without_archive_is_reported(db, tmp_path):
    ctx, job_id, _, archive = _ctx(db, tmp_path, dry_run=False)
    archive.unlink()
    ctx.on_event(_checkpoint_event())
    cp = db.list_checkpoints(job_id)[0]
    assert cp["etc_archive_path"] is None and cp["etc_archive_size"] is None
    log = [e["stdout"] for e in db.list_events(job_id) if e["event_type"] == "ansipatch_checkpoint"]
    assert log[0].endswith("/etc archive missing on the AnsiPatch server")


def test_invalid_checkpoint_marker_is_logged_not_stored(db, tmp_path):
    ctx, job_id, _, _ = _ctx(db, tmp_path, dry_run=False)
    ctx.on_event(_checkpoint_event(marker=dict(CHECKPOINT_MARKER, ts_snapshot="yesterday")))
    assert db.list_checkpoints(job_id) == []
    assert any("invalid" in e["stdout"] for e in db.list_events(job_id))


# ----------------------------------------------------------------------------- v1 -> v2 migration
V1_SCHEMA = """
CREATE TABLE hosts (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, address TEXT NOT NULL,
    ssh_user TEXT NOT NULL, ssh_port INTEGER NOT NULL DEFAULT 22, groups TEXT NOT NULL DEFAULT '', os TEXT,
    kernel TEXT, pkg_mgr TEXT, last_scan_at TEXT, last_seen_ok TEXT, last_contact_at TEXT, last_contact_ok INTEGER,
    last_error TEXT, reboot_required INTEGER NOT NULL DEFAULT 0, notes TEXT NOT NULL DEFAULT '');
CREATE TABLE jobs (id INTEGER PRIMARY KEY, kind TEXT NOT NULL CHECK (kind IN ('scan', 'patch')),
    params_json TEXT NOT NULL DEFAULT '{}', status TEXT NOT NULL DEFAULT 'queued', trigger TEXT NOT NULL DEFAULT 'manual',
    created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT, summary_json TEXT NOT NULL DEFAULT '{}');
CREATE INDEX ix_jobs_created ON jobs(created_at);
CREATE TABLE job_hosts (id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    host_id INTEGER, host_name TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
    changed_pkgs_json TEXT NOT NULL DEFAULT '[]', result_json TEXT NOT NULL DEFAULT '{}',
    recap_json TEXT NOT NULL DEFAULT '{}', error TEXT, UNIQUE (job_id, host_name));
CREATE TABLE job_events (id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    ts TEXT NOT NULL, host TEXT, event_type TEXT NOT NULL, task TEXT, stdout TEXT NOT NULL DEFAULT '');
INSERT INTO hosts (id, name, address, ssh_user) VALUES (1, 'h1', '198.51.100.1', 'ubuntu');
INSERT INTO jobs (id, kind, params_json, status, created_at, finished_at)
    VALUES (5, 'patch', '{"mode": "all"}', 'success', '2026-11-01T00:00:00Z', '2026-11-01T00:10:00Z');
INSERT INTO job_hosts (job_id, host_id, host_name, status, changed_pkgs_json)
    VALUES (5, 1, 'h1', 'changed', '[{"name": "curl", "from": "1", "to": "2"}]');
INSERT INTO job_events (job_id, ts, event_type, stdout) VALUES (5, '2026-11-01T00:00:01Z', 'ansipatch_start', 'go');
"""


def test_migrates_v1_database(tmp_path):
    path = str(tmp_path / "v1.db")
    raw = sqlite3.connect(path)
    raw.executescript(V1_SCHEMA)
    raw.close()

    db = DB(path)
    db.init_schema()
    jobs_sql = db.one("SELECT sql FROM sqlite_master WHERE name = 'jobs'")["sql"]
    assert "CHECK" not in jobs_sql and "source_job_id" in jobs_sql  # v7: kinds are checked in code
    job = db.get_job(5)
    assert job["kind"] == "patch" and job["params"] == {"mode": "all"} and job["source_job_id"] is None
    assert job["name"] == "Full patch · h1"  # v3 backfill also runs after the v1 rebuild
    assert db.job_hosts(5)[0]["changed_pkgs"][0]["name"] == "curl" and db.job_hosts(5)[0]["plan"] == []
    assert len(db.list_events(5)) == 1
    assert db.one("PRAGMA foreign_keys")["foreign_keys"] == 1

    rb = db.create_job("rollback", {"source_job_id": 5}, [db.get_host(1)], source_job_id=5,
                       plans={1: [{"name": "curl", "action": "downgrade"}]})
    assert db.job_hosts(rb)[0]["plan"][0]["name"] == "curl"
    assert [r["id"] for r in db.list_rollbacks(5)] == [rb]
    db.create_job("reboot", {"serial": 1}, [db.get_host(1)])
    db.execute("DELETE FROM jobs WHERE id = 5")
    assert db.job_hosts(5) == [] and db.list_events(5) == []  # cascades still work after the rebuild
    assert db.get_job(rb)["source_job_id"] is None  # ON DELETE SET NULL
    db.close()

    again = DB(path)  # idempotent
    again.init_schema()
    assert again.get_job(rb)["kind"] == "rollback"
    again.close()
