"""2.6 #12: version history of a package (patch/rollback jobs + checkpoints), per host and across hosts."""
import sys

import pytest
from fastapi.testclient import TestClient

from app.auth import hash_password
from app.checkpoints import normalize_checkpoint
from app.main import create_app, open_db
from app.packages import package_history
from conftest import CHECKPOINT_MARKER, add_host


def _patch(db, host_id, changed, dry_run=False, status="changed", kind="patch", checkpoint=None, finished=None):
    host = db.get_host(host_id)
    job_id = db.create_job(kind, {"all_hosts": True, "dry_run": dry_run}, [host])
    db.mark_job_running(job_id)
    db.update_job_host(job_id, host["name"], status=status, changed_pkgs=changed)
    if checkpoint:
        db.save_checkpoint(job_id, host_id, host["name"], normalize_checkpoint(checkpoint))
    db.finish_job(job_id, "success", {})
    if finished:
        db.execute("UPDATE jobs SET finished_at = ? WHERE id = ?", (finished, job_id))
        db.execute("UPDATE checkpoints SET created_at = ? WHERE job_id = ?", (finished, job_id))
    return job_id


def test_history_merges_jobs_and_checkpoints(db):
    h = add_host(db, "web1")
    other = add_host(db, "web2")
    p1 = _patch(db, h, [{"name": "curl", "from": "8.5.0-2ubuntu10.15", "to": "8.5.0-2ubuntu10.16"},
                        {"name": "curl-dev", "from": "1", "to": "2"}],
                checkpoint=CHECKPOINT_MARKER, finished="2026-11-20T01:00:00Z")
    _patch(db, h, [{"name": "curl", "from": "8.5.0-2ubuntu10.16", "to": "8.5.0-2ubuntu10.17"}], dry_run=True,
           finished="2026-11-21T01:00:00Z")  # dry run: changed nothing
    rb = _patch(db, h, [{"name": "curl", "from": "8.5.0-2ubuntu10.16", "to": "8.5.0-2ubuntu10.15"}],
                kind="rollback", finished="2026-11-22T01:00:00Z")
    _patch(db, h, [{"name": "curl", "from": "x", "to": "y"}], status="pending", finished="2026-11-23T01:00:00Z")
    _patch(db, other, [{"name": "curl", "from": "a", "to": None}], finished="2026-11-19T01:00:00Z")

    events = package_history("curl", db.package_job_rows("curl", h), db.package_checkpoint_rows("curl", h))
    assert [(e["kind"], e["job_id"]) for e in events] == [("rollback", rb), ("patch", p1), ("checkpoint", p1)]
    assert events[0]["from"] == "8.5.0-2ubuntu10.16" and events[0]["to"] == "8.5.0-2ubuntu10.15"
    assert events[2]["version"] == "8.5.0-2ubuntu10.15" and events[2]["at"] == "2026-11-20T01:00:00Z"
    assert all(e["package"] == "curl" for e in events)  # curl-dev only matched the substring prefilter

    every = package_history("curl", db.package_job_rows("curl"), db.package_checkpoint_rows("curl"))
    assert [e["host_name"] for e in every][-1] == "web2" and every[-1]["to"] is None  # removed
    assert len(package_history("curl", db.package_job_rows("curl"), db.package_checkpoint_rows("curl"), limit=2)) == 2


def test_history_uses_base_names_for_arch_suffixes():
    jobs = [{"at": "2026-11-20T00:00:00Z", "kind": "patch", "job_id": 5, "host_id": 1, "host_name": "alma",
             "params_json": "{}", "host_status": "changed",
             "changed_pkgs_json": '[{"name": "openssl-libs.x86_64", "from": "1:3.0.7-24.el9", "to": "1:3.0.7-27.el9"},'
                                  ' {"name": "openssl-libs.i686", "from": "1:3.0.7-24.el9", "to": "1:3.0.7-27.el9"},'
                                  ' {"name": "openssl.x86_64", "from": "a", "to": "b"}]'}]
    cps = [{"id": 1, "job_id": 4, "host_id": 1, "host_name": "alma", "created_at": "2026-11-19T00:00:00Z",
            "manifest": "kernel-core.x86_64=5.14.0-1\nkernel-core.x86_64=5.14.0-2\nlibfoo:i386=2\nopenssl-libs.x86_64=1:3"}]
    ev = package_history("openssl-libs", jobs, cps)
    assert [e["package"] for e in ev] == ["openssl-libs.x86_64", "openssl-libs.i686", "openssl-libs.x86_64"]
    assert package_history("kernel-core", [], cps)[0]["version"] == "5.14.0-1, 5.14.0-2"
    assert package_history("libfoo", [], cps)[0]["package"] == "libfoo:i386"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "ansible_runner", None)
    db = open_db(tmp_path)
    db.create_user("admin", hash_password("pw-123456"), must_change=False)
    db.close()
    with TestClient(create_app(tmp_path)) as c:
        assert c.post("/api/login", json={"username": "admin", "password": "pw-123456"}).status_code == 200
        yield c


def test_history_api(client):
    db = client.app.state.db
    h = add_host(db, "web1")
    db.replace_installed_packages(h, [{"name": "curl", "version": "8.5.0-2ubuntu10.16", "arch": "amd64"}])
    db.apply_host_result(h, {"updates": [{"name": "curl", "current_version": "8.5.0-2ubuntu10.16",
                                          "new_version": "8.5.0-2ubuntu10.17", "is_security": True}]})
    job = _patch(db, h, [{"name": "curl", "from": "8.5.0-2ubuntu10.15", "to": "8.5.0-2ubuntu10.16"}],
                 checkpoint=CHECKPOINT_MARKER)
    r = client.get(f"/api/hosts/{h}/packages/curl/history")
    assert r.status_code == 200
    body = r.json()
    assert body["host"]["name"] == "web1" and body["name"] == "curl"
    assert body["current"] == [{"version": "8.5.0-2ubuntu10.16", "arch": "amd64"}]
    assert body["pending"][0]["new_version"] == "8.5.0-2ubuntu10.17" and body["pending"][0]["is_security"] is True
    assert [e["kind"] for e in body["events"]] == ["patch", "checkpoint"] and body["events"][0]["job_id"] == job
    assert client.get(f"/api/hosts/{h}/packages/curl:amd64/history").json()["name"] == "curl"
    every = client.get("/api/packages/curl/history", params={"limit": 1}).json()
    assert len(every["events"]) == 1 and every["events"][0]["host_name"] == "web1"
    assert client.get("/api/hosts/999/packages/curl/history").status_code == 404
    assert client.get(f"/api/hosts/{h}/packages/-bad/history").status_code == 422
    assert client.get("/api/packages/-bad/history").status_code == 422
    assert client.get("/api/packages/curl/history", params={"limit": 501}).status_code == 422
