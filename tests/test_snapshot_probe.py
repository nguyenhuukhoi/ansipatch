"""2.5 (design C, BACKLOG #15): rollback-check probes earlier snapshots for a version missing from
its snapshot; the report says which snapshot served it; the server records that as 'verified'."""
import json
from pathlib import Path

import pytest

from app.runner import EventHub, JobContext, JobRunner, build_extravars, normalize_result
from app.rollback import build_preview
from conftest import CHANGED, CHECKPOINT_MARKER, make_patch_job

ROOT = Path(__file__).resolve().parent.parent
OPENSSL = {"name": "openssl", "version": "3.0.13-0ubuntu3.4", "snapshot": "20261117T010138Z", "auto": False}
LIBSSL = {"name": "libssl3t64", "version": "3.0.13-0ubuntu3.4", "snapshot": "20261117T010138Z", "auto": True}
CURL = {"name": "curl", "version": "8.5.0-2ubuntu10.15", "snapshot": "20261001T062640Z", "auto": False}
NOT_FOUND = "E: Version '3.0.13-0ubuntu3.4' for '{}' was not found\n"
SIM_OK = ("Inst openssl [3.0.13-0ubuntu3.6] (3.0.13-0ubuntu3.4 Ubuntu:24.04/noble-updates [amd64])\n"
          "Inst libssl3t64 [3.0.13-0ubuntu3.6] (3.0.13-0ubuntu3.4 Ubuntu:24.04/noble-updates [amd64])\n"
          "Inst curl [8.5.0-2ubuntu10.16] (8.5.0-2ubuntu10.15 Ubuntu:24.04/noble-updates [amd64])\n")


def _state(tmp_path, actions):
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"kind": "rollback", "installed": {}, "warnings": [], "codename": "noble",
                                 "actions": [dict(a) for a in actions]}))
    (tmp_path / "apt" / "sources.list.d").mkdir(parents=True)
    return state


def _check(helper, state, tmp_path, probe_max):
    return helper.main(["rollback-check", "--state", str(state), "--probe-max", str(probe_max),
                        "--apt-root", str(tmp_path / "apt"), "--snapshot-url", "https://snapshot.ubuntu.com",
                        "--job-id", "77"])


class FakeApt:
    """apt-get: openssl/libssl3t64 exist only once ``found_at`` is in the universe."""

    def __init__(self, tmp_path, found_at=None):
        self.parts = tmp_path / "apt" / "sources.list.d"
        self.found_at = found_at
        self.calls = []

    def __call__(self, cmd, ok=(0,), timeout=None):
        self.calls.append(cmd)
        if cmd[-1] == "update":
            return 0, "Hit:1 https://snapshot.ubuntu.com ...\n", ""
        probed = {p.name for p in self.parts.iterdir()}
        if self.found_at and f"probe-{self.found_at}.sources" in probed:
            return 0, SIM_OK, ""
        return 100, "", NOT_FOUND.format("openssl") + NOT_FOUND.format("libssl3t64")


def test_snapshot_shift_and_candidates(helper):
    assert helper.snapshot_shift("20261117T010138Z", 1) == "20261116T010138Z"
    assert helper.snapshot_shift("20260301T000000Z", 1) == "20260228T000000Z"  # month/leap handling by time
    order, per = helper.probe_candidates([OPENSSL, LIBSSL, CURL], 2)
    # first candidate of every action, then the second; the same snapshot is probed once
    assert order == ["20261116T010138Z", "20260930T062640Z", "20261114T010138Z", "20260928T062640Z"]
    assert per["openssl"] == per["libssl3t64"] == {"20261116T010138Z", "20261114T010138Z"}
    assert helper.probe_candidates([OPENSSL], 6)[0][-1] == "20260918T010138Z"  # -60 days
    assert helper.probe_candidates([OPENSSL], 0) == ([], {"openssl": set()})


def test_probe_finds_the_version_in_an_earlier_snapshot(helper, monkeypatch, capsys, tmp_path):
    state = _state(tmp_path, [OPENSSL, LIBSSL])
    apt = FakeApt(tmp_path, found_at="20261114T010138Z")  # -3 days
    monkeypatch.setattr(helper, "run", apt)
    keyring = tmp_path / "ubuntu-archive-keyring.gpg"
    keyring.write_bytes(b"k")
    monkeypatch.setattr(helper, "UBUNTU_KEYRING", str(keyring))
    monkeypatch.setenv("ANSIPATCH_APT_OPTS", json.dumps(["-o", "Dir::State::Lists=/x/lists"]))
    assert _check(helper, state, tmp_path, 3) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["count"] == 2 and out["probed"] == ["20261116T010138Z", "20261114T010138Z"]
    # sim, (update, sim) for -1 day, (update, sim) for -3 days; the update sees the same universe
    assert [c[-1] if c[-1] == "update" else "sim" for c in apt.calls] == ["sim", "update", "sim", "update", "sim"]
    assert apt.calls[1][:2] == ["apt-get", "-q"] and "Dir::State::Lists=/x/lists" in apt.calls[1]
    saved = json.loads(state.read_text())
    assert {a["name"]: a["snapshot"] for a in saved["actions"]} == {"openssl": "20261114T010138Z",
                                                                    "libssl3t64": "20261114T010138Z"}
    assert ("snapshot probing: openssl=3.0.13-0ubuntu3.4 found at 20261114T010138Z "
            "(hint 20261117T010138Z was wrong)") in saved["warnings"]
    source = (tmp_path / "apt" / "sources.list.d" / "probe-20261114T010138Z.sources").read_text()
    assert "URIs: https://snapshot.ubuntu.com/ubuntu/20261114T010138Z/" in source
    assert "Suites: noble-updates\n" in source and "Signed-By: " + helper.UBUNTU_KEYRING in source
    assert "job 77" in source
    assert sorted(p.name for p in (tmp_path / "apt" / "sources.list.d").iterdir()) == [
        "probe-20261114T010138Z.sources", "probe-20261116T010138Z.sources"]  # stay for the download/install


def test_probe_exhausted_still_fails_and_says_so(helper, monkeypatch, capsys, tmp_path):
    state = _state(tmp_path, [OPENSSL, LIBSSL])
    apt = FakeApt(tmp_path, found_at=None)
    monkeypatch.setattr(helper, "run", apt)
    assert _check(helper, state, tmp_path, 2) == 2
    err = capsys.readouterr().err
    assert ("not found in snapshot 20261117T010138Z: openssl=3.0.13-0ubuntu3.4, libssl3t64=3.0.13-0ubuntu3.4 "
            "after probing 2 earlier snapshot(s) - the version exists in the Ubuntu archive") in err
    assert sum(1 for c in apt.calls if c[-1] == "update") == 2


def test_probe_off_keeps_the_old_behaviour(helper, monkeypatch, capsys, tmp_path):
    state = _state(tmp_path, [OPENSSL, LIBSSL])
    apt = FakeApt(tmp_path, found_at="20261116T010138Z")
    monkeypatch.setattr(helper, "run", apt)
    assert _check(helper, state, tmp_path, 0) == 2
    err = capsys.readouterr().err
    assert ("not found in snapshot 20261117T010138Z: openssl=3.0.13-0ubuntu3.4, libssl3t64=3.0.13-0ubuntu3.4"
            " - the version exists") in err
    assert "after probing" not in err
    assert len(apt.calls) == 1 and list((tmp_path / "apt" / "sources.list.d").iterdir()) == []
    with pytest.raises(SystemExit):  # argparse: 0-6
        helper.main(["rollback-check", "--state", str(state), "--probe-max", "7"])
    capsys.readouterr()


def test_probe_only_touches_missing_packages(helper, monkeypatch, capsys, tmp_path):
    state = _state(tmp_path, [CURL, OPENSSL])
    calls = []

    def run(cmd, ok=(0,), timeout=None):
        calls.append(cmd)
        if cmd[-1] == "update":
            return 0, "", ""
        if len(calls) == 1:
            return 100, "", NOT_FOUND.format("openssl")
        return 0, SIM_OK, ""

    monkeypatch.setattr(helper, "run", run)
    assert _check(helper, state, tmp_path, 3) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["probed"] == ["20261116T010138Z"]  # openssl's candidate only - not curl's
    saved = {a["name"]: a["snapshot"] for a in json.loads(state.read_text())["actions"]}
    assert saved == {"curl": "20261001T062640Z", "openssl": "20261116T010138Z"}


def test_report_lists_snapshots_used(helper, monkeypatch, capsys, tmp_path):
    from app.runner import parse_marker

    state = tmp_path / "state.json"
    state.write_text(json.dumps({"kind": "rollback", "installed": {}, "warnings": [],
                                 "actions": [dict(OPENSSL, snapshot="20261114T010138Z", current="3.0.13-0ubuntu3.6"),
                                             dict(CURL, current="8.5.0-2ubuntu10.16")]}))
    monkeypatch.setattr(helper, "collect", lambda pkg_mgr, warnings: {
        "os": "Ubuntu 24.04", "kernel": "6.8", "pkg_mgr": "apt", "reboot_required": False, "updates": []})
    assert helper.main(["report", "--pkg-mgr", "apt", "--kind", "rollback", "--state", str(state),
                        "--dry-run", "yes"]) == 0
    marker = parse_marker(capsys.readouterr().out)
    assert marker["snapshots_used"] == {"openssl": "20261114T010138Z", "curl": "20261001T062640Z"}
    norm = normalize_result(dict(marker, snapshots_used=dict(marker["snapshots_used"], **{
        "bad name": "20261114T010138Z", "tmux": "yesterday"})))  # untrusted: invalid entries dropped
    assert norm["snapshots_used"] == {"openssl": "20261114T010138Z", "curl": "20261001T062640Z"}
    assert normalize_result({"kind": "scan"})["snapshots_used"] == {}


# --------------------------------------------------------------------------- server side
def test_verified_hint_uses_the_snapshot_the_host_reports(db, tmp_path):
    patch_id, ids = make_patch_job(db, [{"name": "h1", "changed": CHANGED, "checkpoint": CHECKPOINT_MARKER}])
    items = build_preview(db, patch_id)["hosts"][0]["items"]
    planned = next(i for i in items if i["name"] == "curl")["snapshot"]
    rb = db.create_job("rollback", {"dry_run": True}, [db.get_host(ids["h1"])], source_job_id=patch_id,
                       plans={ids["h1"]: items})
    db.mark_job_running(rb)
    runner = JobRunner(db, tmp_path, ROOT / "ansible", EventHub())
    ctx = JobContext(runner, db.get_job(rb), db.job_inventory_hosts(rb))
    result = {"kind": "rollback", "pkg_mgr": "apt", "os": "Ubuntu 24.04.3 LTS", "dry_run": True, "updates": [],
              "changed": [{"name": "curl", "from": "8.5.0-2ubuntu10.16", "to": "8.5.0-2ubuntu10.15"},
                          {"name": "tzdata", "from": "x", "to": "2025b-0ubuntu0.24.04.1"}],
              "snapshots_used": {"curl": "20250901T000000Z"}}  # probing moved curl; tzdata as planned
    ctx.on_event({"event": "runner_on_ok", "stdout": "ok: [h1]", "event_data": {
        "host": "h1", "task": "Report result", "res": {"stdout": "ANSIPATCH_RESULT " + json.dumps(result)}}})
    hints = db.snapshot_hints("noble", "amd64", [("curl", "8.5.0-2ubuntu10.15"), ("tzdata", "2025b-0ubuntu0.24.04.1")])
    assert planned != "20250901T000000Z"
    assert (hints[("curl", "8.5.0-2ubuntu10.15")]["snapshot"], hints[("curl", "8.5.0-2ubuntu10.15")]["source"]) == (
        "20250901T000000Z", "verified")
    tz_planned = next(i for i in items if i["name"] == "tzdata")["snapshot"]
    assert hints[("tzdata", "2025b-0ubuntu0.24.04.1")]["snapshot"] == tz_planned
    # the next preview uses the probed snapshot straight away (no probing again)
    by = {i["name"]: i for i in build_preview(db, patch_id)["hosts"][0]["items"]}
    assert (by["curl"]["snapshot"], by["curl"]["snapshot_source"]) == ("20250901T000000Z", "verified")


def test_probe_max_setting_and_extravar(db):
    assert db.get_settings()["snapshot_probe_max"] == 3
    job = {"id": 4, "kind": "rollback", "params": {"dry_run": True}}
    assert build_extravars(job, {"apt_lock_timeout": 300})["snapshot_probe_max"] == 3  # default
    assert build_extravars(job, {"apt_lock_timeout": 300, "snapshot_probe_max": 0})["snapshot_probe_max"] == 0
    assert "snapshot_probe_max" not in build_extravars(dict(job, kind="patch"), {"apt_lock_timeout": 300})


def test_probe_max_setting_validation(tmp_path, monkeypatch):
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
        assert c.post("/api/login", json={"username": "admin", "password": "pw-123456"}).status_code == 200
        assert c.get("/api/settings").json()["snapshot_probe_max"] == 3
        for bad in (-1, 7, "three"):
            assert c.put("/api/settings", json={"snapshot_probe_max": bad}, headers=hdr).status_code == 422
        for good in (0, 6, 3):
            assert c.put("/api/settings", json={"snapshot_probe_max": good}, headers=hdr).json()[
                "snapshot_probe_max"] == good
    assert 'snapshot_probe_max: num("snapshot_probe_max", 0, 6)' in (  # Settings input range (2.7: num())
        ROOT / "static" / "app.js").read_text(encoding="utf-8")
