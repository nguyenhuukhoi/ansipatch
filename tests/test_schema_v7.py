"""Schema v7 (2.6.0): one migration step from a real 2.5.0 (v6) database, which keeps every row.

tests/fixtures/schema_v6.sql is the sqlite_master dump of a database created by 2.5.0.
"""
import json
import sqlite3

import pytest

from app.db import DB, SCHEMA_VERSION
from app.models import GroupIn, HostIn, clean_groups
from conftest import ROOT

V6_SQL = (ROOT / "tests" / "fixtures" / "schema_v6.sql").read_text(encoding="utf-8")

V6_ROWS = """
INSERT INTO hosts (id, name, address, ssh_user, groups) VALUES
    (1, 'web1', '192.0.2.11', 'ubuntu', 'Lab,web'),
    (2, 'web2', '192.0.2.12', 'ubuntu', 'lab,LAB'),
    (3, 'db1', '192.0.2.13', 'ubuntu', 'DB');
INSERT INTO host_groups (id, name, description, created_at) VALUES
    (1, 'Lab', '', '2026-11-01T00:00:00Z'),
    (2, 'web', 'web tier', '2026-11-01T00:00:00Z'),
    (3, 'lab', 'the lab', '2026-11-02T00:00:00Z'),
    (4, 'LAB', 'third copy', '2026-11-03T00:00:00Z'),
    (5, 'DB', 'databases', '2026-11-03T00:00:00Z');
INSERT INTO jobs (id, kind, params_json, status, trigger, created_at, finished_at, summary_json, name, cleanup_pending)
    VALUES (10, 'patch', '{"mode": "all", "groups": ["Lab"]}', 'success', 'manual', '2026-11-20T00:00:00Z',
            '2026-11-20T00:10:00Z', '{"hosts": {"changed": 1}}', 'Full patch · Lab', 0);
INSERT INTO jobs (id, kind, params_json, status, trigger, created_at, source_job_id, name, cleanup_pending)
    VALUES (11, 'rollback', '{"source_job_id": 10}', 'failed', 'manual', '2026-11-21T00:00:00Z', 10, 'Rollback of #10', 1);
INSERT INTO job_hosts (id, job_id, host_id, host_name, status, changed_pkgs_json)
    VALUES (100, 10, 1, 'web1', 'changed', '[{"name": "curl", "from": "1", "to": "2"}]');
INSERT INTO job_events (job_id, ts, event_type, stdout) VALUES (10, '2026-11-20T00:00:01Z', 'ansipatch_start', 'go');
INSERT INTO checkpoints (id, job_id, host_id, host_name, created_at, ts_snapshot, pkg_mgr, manifest)
    VALUES (7, 10, 1, 'web1', '2026-11-20T00:00:00Z', '20261120T000000Z', 'apt', 'curl=1');
INSERT INTO schedules (id, name, cron, kind, params_json, enabled, last_run_at, last_job_id) VALUES
    (1, 'Daily scan (all hosts)', '0 6 * * *', 'scan', '{"all_hosts": true}', 1, NULL, NULL),
    (2, 'Lab patch', '0 2 * * 0', 'patch', '{"groups": ["Lab", "LAB", "web"], "mode": "security"}', 0,
     '2026-11-22T02:00:00Z', 10);
INSERT INTO settings (key, value) VALUES ('_meta.seeded', '1'), ('max_concurrent_jobs', '3');
PRAGMA user_version = 6;
"""


@pytest.fixture
def v6_path(tmp_path):
    path = str(tmp_path / "v6.db")
    raw = sqlite3.connect(path)
    raw.executescript(V6_SQL + V6_ROWS)
    raw.close()
    return path


def test_migration_v6_to_v7_keeps_data(v6_path, caplog):
    db = DB(v6_path)
    db.init_schema()
    assert db.one("PRAGMA user_version")["user_version"] == SCHEMA_VERSION == 7
    assert db.one("PRAGMA foreign_key_check") is None
    assert db.one("PRAGMA foreign_keys")["foreign_keys"] == 1
    for table in ("jobs", "schedules"):
        assert "CHECK" not in db.one("SELECT sql FROM sqlite_master WHERE name = ?", (table,))["sql"], table
    assert "COLLATE NOCASE" in db.one("SELECT sql FROM sqlite_master WHERE name = 'host_groups'")["sql"]
    assert db.one("SELECT name FROM sqlite_master WHERE name = 'ix_jobs_created'") is not None

    # jobs: ids, names, params, links and the per-host/event rows are untouched
    patch, rb = db.get_job(10), db.get_job(11)
    assert (patch["kind"], patch["name"], patch["params"], patch["summary"]) == (
        "patch", "Full patch · Lab", {"mode": "all", "groups": ["Lab"]}, {"hosts": {"changed": 1}})
    assert rb["source_job_id"] == 10 and rb["cleanup_pending"] is True
    assert db.job_hosts(10)[0]["changed_pkgs"] == [{"name": "curl", "from": "1", "to": "2"}]
    assert len(db.list_events(10)) == 1
    assert db.job_checkpoints(10)["web1"]["fs_snapshot"] is None

    # schedules: rows kept, new columns empty, group targets lower-cased and de-duplicated
    s1, s2 = db.get_schedule(1), db.get_schedule(2)
    assert (s1["cron"], s1["kind"], s1["enabled"], s1["once_at"], s1["source_job_id"], s1["last_error"]) == (
        "0 6 * * *", "scan", True, None, None, None)
    assert s2["params"] == {"groups": ["lab", "web"], "mode": "security"}
    assert (s2["enabled"], s2["last_run_at"], s2["last_job_id"]) == (False, "2026-11-22T02:00:00Z", 10)

    # groups: Lab/lab/LAB merged into the smallest id, first non-empty description kept
    groups = {g["name"]: g for g in db.list_groups()}
    assert set(groups) == {"lab", "web", "db"}
    assert groups["lab"]["id"] == 1 and groups["lab"]["description"] == "the lab"
    assert groups["lab"]["host_count"] == 2 and groups["db"]["description"] == "databases"
    assert db.get_host(1)["groups"] == ["lab", "web"] and db.get_host(2)["groups"] == ["lab"]
    assert db.get_host(3)["groups"] == ["db"]
    assert [s["name"] for s in groups["lab"]["schedules"]] == ["Lab patch"]
    assert any("merged 2 host group(s)" in r.getMessage() for r in caplog.records)
    assert db.get_settings()["max_concurrent_jobs"] == 3 and len(db.list_schedules()) == 2  # no reseed

    # the rebuilt tables still enforce their constraints
    with pytest.raises(sqlite3.IntegrityError):
        db.create_group("WEB")
    db.execute("DELETE FROM jobs WHERE id = 10")
    assert db.job_hosts(10) == [] and db.get_job(11)["source_job_id"] is None
    db.create_job("etc-diff", {"checkpoint_id": 7}, [db.get_host(1)])  # no CHECK on kind any more
    db.close()

    again = DB(v6_path)  # idempotent
    again.init_schema()
    assert again.one("PRAGMA user_version")["user_version"] == 7
    assert {g["name"] for g in again.list_groups()} == {"lab", "web", "db"}
    again.close()


def test_fresh_database_is_v7(db):
    assert db.one("PRAGMA user_version")["user_version"] == 7
    cols = {r["name"] for r in db.all("PRAGMA table_info(schedules)")}
    assert {"once_at", "source_job_id", "last_error"} <= cols
    assert "fs_snapshot_json" in {r["name"] for r in db.all("PRAGMA table_info(checkpoints)")}


def test_failed_v7_migration_leaves_v6_untouched(v6_path, monkeypatch):
    raw = sqlite3.connect(v6_path)  # a dangling jobs.source_job_id makes foreign_key_check(jobs) fail
    raw.executescript("PRAGMA foreign_keys=OFF; INSERT INTO jobs (id, kind, created_at, source_job_id) "
                      "VALUES (12, 'rollback', '2026-11-20T00:00:00Z', 999);")
    raw.close()
    db = DB(v6_path)
    with pytest.raises(sqlite3.DatabaseError, match="foreign key check failed"):
        db.init_schema()
    assert db.one("PRAGMA user_version")["user_version"] == 6
    assert "CHECK" in db.one("SELECT sql FROM sqlite_master WHERE name = 'jobs'")["sql"]
    assert {r["name"] for r in db.all("SELECT name FROM host_groups")} == {"Lab", "web", "lab", "LAB", "DB"}
    db.close()


# ----------------------------------------------------------------------------- #9 case-insensitive groups
def test_clean_groups_lower_cases():
    assert clean_groups(["Lab", "LAB", " web "]) == ["lab", "web"]
    assert GroupIn(name=" Web ").name == "web"
    assert HostIn(name="h", address="192.0.2.1", groups=["Lab", "lab"]).groups == ["lab"]


def test_group_api_is_case_insensitive(tmp_path, monkeypatch):
    import sys

    from fastapi.testclient import TestClient

    from app.auth import hash_password
    from app.main import create_app, open_db

    monkeypatch.setitem(sys.modules, "ansible_runner", None)
    db = open_db(tmp_path)
    db.create_user("admin", hash_password("pw-123456"), must_change=False)
    db.close()
    hdr = {"X-Requested-With": "ansipatch"}
    with TestClient(create_app(tmp_path)) as c:
        c.post("/api/login", json={"username": "admin", "password": "pw-123456"})
        r = c.post("/api/groups", json={"name": "Web"}, headers=hdr)
        assert r.status_code == 201 and r.json()["name"] == "web"
        assert c.post("/api/groups", json={"name": "web"}, headers=hdr).status_code == 409
        assert c.post("/api/groups", json={"name": "WEB"}, headers=hdr).status_code == 409
        r = c.post("/api/hosts", json={"name": "h1", "address": "192.0.2.5", "groups": ["WEB"]}, headers=hdr)
        assert r.status_code == 201 and r.json()["groups"] == ["web"]
        r = c.post("/api/schedules", json={"name": "s", "cron": "0 1 * * *", "kind": "scan",
                                           "params": {"groups": ["Web"]}}, headers=hdr)
        assert r.json()["params"]["groups"] == ["web"] and r.json()["missing_groups"] == []
        imported = c.post("/api/hosts/import", json={"content": "[Web]\nh2 ansible_host=192.0.2.6\n"},
                          headers=hdr).json()
        assert imported["created"] == ["h2"] and imported["groups_created"] == []
        assert json.loads(json.dumps(c.get("/api/hosts").json()))[1]["groups"] == ["web"]
