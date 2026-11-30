import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.db import DB  # noqa: E402


@pytest.fixture(autouse=True)
def launchpad_offline(monkeypatch):
    """No test talks to api.launchpad.net: every lookup fails like an unreachable network.
    Tests that need answers patch ``app.launchpad.fetch_json`` themselves."""
    from app import launchpad

    def offline(url, timeout=launchpad.TIMEOUT_S):
        raise launchpad.LaunchpadError("network disabled in tests")

    monkeypatch.setattr(launchpad, "fetch_json", offline)
    monkeypatch.setattr(launchpad, "_unreachable_until", 0.0)


@pytest.fixture(autouse=True)
def netinfo_offline(monkeypatch):
    """No test runs `ip` or asks DNS: the server is 127.0.0.1/::1 and host names do not resolve.
    Tests of app.netinfo itself patch its helpers."""
    from app import netinfo

    netinfo.clear_cache()
    monkeypatch.setattr(netinfo, "_from_ip_command", lambda: ["127.0.0.1", "::1"])
    monkeypatch.setattr(netinfo, "_from_hostname", lambda: ["127.0.0.1", "::1"])
    monkeypatch.setattr(netinfo, "_resolve", lambda a: frozenset(filter(None, [netinfo.normalize_ip(a)])))
    yield
    netinfo.clear_cache()


@pytest.fixture
def db(tmp_path):
    database = DB(str(tmp_path / "test.db"))
    database.init_schema()
    yield database
    database.close()


@pytest.fixture(scope="session")
def helper():
    """The remote helper script (ansible/files/ansipatch_helper.py) loaded as a module."""
    path = ROOT / "ansible" / "files" / "ansipatch_helper.py"
    spec = importlib.util.spec_from_file_location("ansipatch_helper", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def add_host(db, name, address="198.51.100.1", user="ubuntu", port=22, groups=()):
    return db.create_host({"name": name, "address": address, "ssh_user": user, "ssh_port": port,
                           "groups": list(groups), "notes": ""})


# --------------------------------------------------------------------------- v2 rollback fixtures
# Install times (epoch): curl + libcurl4t64 unpacked 5 minutes apart (one apt run), tzdata and
# oldlib in earlier runs, postgresql-16 excluded by the default exclusion list.
T_RUN = 1759300000      # 2025-10-01 06:26:40 UTC
T_TZ = 1740000000       # 2025-02-19 21:20:00 UTC
T_OLD = 1700000000      # 2023-11-14 22:13:20 UTC

CHECKPOINT_MARKER = {
    "kind": "checkpoint", "pkg_mgr": "apt", "os": "Ubuntu 24.04.3 LTS", "codename": "noble", "arch": "amd64",
    "ts_snapshot": "20261116T080000Z",
    "manifest": ["curl=8.5.0-2ubuntu10.15", "libcurl4t64=8.5.0-2ubuntu10.15",
                 "postgresql-16=16.10-0ubuntu0.24.04.1", "linux-image-generic=6.8.0-85.85",
                 "tzdata=2025b-0ubuntu0.24.04.1", "oldlib=1.0-1", "libfoo:i386=2.0-1", "bad name=1", "-x=1"],
    "install_times": {"curl": T_RUN, "libcurl4t64": T_RUN + 300, "tzdata": T_TZ, "postgresql-16": T_RUN,
                      "oldlib": T_OLD, "not-in-manifest": 5, "libfoo:i386": "junk"},
    "auto": ["libcurl4t64", "oldlib", "bad name"],
    "kernels": ["6.8.0-85-generic"], "running_kernel": "6.8.0-85-generic", "warnings": [],
}

CHANGED = [
    {"name": "curl", "from": "8.5.0-2ubuntu10.15", "to": "8.5.0-2ubuntu10.16"},
    {"name": "libcurl4t64", "from": "8.5.0-2ubuntu10.15", "to": "8.5.0-2ubuntu10.16"},
    {"name": "postgresql-16", "from": "16.10-0ubuntu0.24.04.1", "to": "16.11-0ubuntu0.24.04.1"},
    {"name": "linux-image-generic", "from": "6.8.0-85.85", "to": "6.8.0-90.90"},
    {"name": "linux-image-6.8.0-90-generic", "from": None, "to": "6.8.0-90.90"},
    {"name": "tzdata", "from": "2025b-0ubuntu0.24.04.1", "to": "2025c-0ubuntu0.24.04.1"},
    {"name": "oldlib", "from": "1.0-1", "to": None},
]


def make_patch_job(db, specs, dry_run=False, status="success"):
    """A finished patch job. specs: [{name, pkg_mgr, os, changed, checkpoint (marker or None), status}]."""
    from app.checkpoints import normalize_checkpoint

    ids = {}
    for s in specs:
        host_id = add_host(db, s["name"])
        db.apply_host_result(host_id, {"os": s.get("os", "Ubuntu 24.04.3 LTS"), "pkg_mgr": s.get("pkg_mgr", "apt"),
                                       "kernel": "6.8.0-90-generic", "updates": []})
        ids[s["name"]] = host_id
    params = {"all_hosts": True, "mode": "security", "dry_run": dry_run, "serial": 1, "reboot": "never",
              "autoremove": False, "packages": [], "hosts": [], "groups": []}
    job_id = db.create_job("patch", params, [db.get_host(i) for i in ids.values()])
    db.mark_job_running(job_id)
    for s in specs:
        db.update_job_host(job_id, s["name"], status=s.get("status", "changed"), changed_pkgs=s.get("changed", []))
        if s.get("checkpoint") is not None:
            db.save_checkpoint(job_id, ids[s["name"]], s["name"], normalize_checkpoint(s["checkpoint"]))
    db.finish_job(job_id, status, {})
    return job_id, ids
