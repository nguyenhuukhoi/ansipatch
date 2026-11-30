"""v2 rollback planning (manifest diff, exclusions, snapshots, preview), rollback/reboot job status, retention."""
import json
from datetime import datetime, timezone

import pytest

from app.checkpoints import archive_relpath, normalize_checkpoint, parse_manifest
from app.rollback import (SNAPSHOT_MIN, WARNINGS_APT, WARNINGS_DNF, RollbackError, assign_snapshots, build_preview, classify, is_kernel,
                          match_glob, parse_exclude, rollback_targets, split_hosts, validate_exclude)
from app.runner import EventHub, JobContext, JobRunner, build_extravars
from app.scheduler import run_housekeeping
from conftest import CHANGED, CHECKPOINT_MARKER, ROOT, T_OLD, T_RUN, T_TZ, add_host, make_patch_job

DEFAULT_EXCLUDE = ["postgresql*", "mysql*", "mariadb*"]


def sid(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y%m%dT%H%M%SZ")


# ----------------------------------------------------------------------------- exclusion globs
def test_parse_and_validate_exclude():
    assert parse_exclude("postgresql*, mysql*  mariadb*,,postgresql*") == DEFAULT_EXCLUDE
    assert parse_exclude(["a*", " b ", ""]) == ["a*", "b"]
    assert parse_exclude("") == [] and parse_exclude(None) == []
    assert validate_exclude(" redis-server ,  libpq5:amd64 mongodb-org-?  ") == "redis-server, libpq5:amd64, mongodb-org-?"
    for bad in ("foo;rm", "$(x)", "a/b"):
        with pytest.raises(ValueError):
            validate_exclude(bad)


def test_match_glob_and_kernel():
    assert match_glob("postgresql-16", DEFAULT_EXCLUDE) == "postgresql*"
    assert match_glob("mysql-server-8.0:amd64", DEFAULT_EXCLUDE) == "mysql*"  # :arch suffix ignored
    assert match_glob("libpq5", DEFAULT_EXCLUDE) is None
    assert match_glob("Postgresql", DEFAULT_EXCLUDE) is None  # case-sensitive like package names
    for name in ("linux-image-6.8.0-90-generic", "linux-generic", "linux-modules-extra-6.8.0-90-generic",
                 "linux-headers-generic", "linux-firmware"):
        assert is_kernel(name), name
    for name in ("linux-libc-dev", "linux-base", "libc6"):
        assert not is_kernel(name), name


# ----------------------------------------------------------------------------- manifest diff
def test_classify_changed_packages():
    manifest = parse_manifest(normalize_checkpoint(CHECKPOINT_MARKER)["manifest"])
    items = classify(CHANGED + [{"name": "curl", "to": "x"}, {"name": "same", "to": "1"}],
                     dict(manifest, same="1"), DEFAULT_EXCLUDE, {"libcurl4t64", "oldlib"})
    by = {i["name"]: i for i in items}
    assert [i["name"] for i in items] == ["curl", "libcurl4t64", "tzdata", "oldlib", "postgresql-16",
                                          "linux-image-generic", "linux-image-6.8.0-90-generic"]
    assert by["curl"]["action"] == "downgrade" and by["curl"]["from"] == "8.5.0-2ubuntu10.16"
    assert by["curl"]["to"] == "8.5.0-2ubuntu10.15" and by["curl"]["auto"] is False
    assert by["libcurl4t64"]["auto"] is True
    assert by["oldlib"]["action"] == "reinstall" and by["oldlib"]["from"] is None  # removed by the patch
    assert by["postgresql-16"]["action"] == "excluded" and "postgresql*" in by["postgresql-16"]["reason"]
    assert by["linux-image-generic"]["action"] == "kernel"
    assert by["linux-image-6.8.0-90-generic"]["action"] == "new"
    assert "same" not in by  # unchanged after all


def test_classify_rejects_unsafe_versions():
    items = classify([{"name": "curl", "to": "2"}], {"curl": "--force-yes"}, [])
    assert items[0]["action"] == "invalid"


def test_assign_snapshots_groups_apt_runs_and_clamps():
    items = classify(CHANGED, parse_manifest(normalize_checkpoint(CHECKPOINT_MARKER)["manifest"]), DEFAULT_EXCLUDE)
    times = {"curl": T_RUN, "libcurl4t64": T_RUN + 300, "tzdata": T_TZ, "oldlib": T_OLD}
    snaps = assign_snapshots(items, times, "20261116T080000Z")
    by = {i["name"]: i for i in items}
    # curl and libcurl4t64 were unpacked 5 minutes apart: same apt run -> the run's start
    assert by["curl"]["snapshot"] == by["libcurl4t64"]["snapshot"] == sid(T_RUN)
    assert by["tzdata"]["snapshot"] == sid(T_TZ) and by["oldlib"]["snapshot"] == sid(T_OLD)
    assert by["curl"]["installed_at"] == "2025-10-01T06:26:40Z"
    assert by["postgresql-16"]["snapshot"] is None  # excluded: no snapshot needed
    assert snaps == sorted({sid(T_RUN), sid(T_TZ), sid(T_OLD)})

    # unknown install time -> checkpoint time; before March 2023 -> first snapshot; future -> checkpoint
    items = classify(CHANGED[:2] + CHANGED[5:6], {"curl": "1", "libcurl4t64": "1", "tzdata": "1"}, [])
    assign_snapshots(items, {"curl": 1600000000, "tzdata": 1900000000}, "20261116T080000Z")
    by = {i["name"]: i for i in items}
    assert by["curl"]["snapshot"] == SNAPSHOT_MIN.strftime("%Y%m%dT%H%M%SZ") == "20230301T000000Z"
    assert by["libcurl4t64"]["snapshot"] == "20261116T080000Z" and by["libcurl4t64"]["installed_at"] is None
    assert by["tzdata"]["snapshot"] == "20261116T080000Z"


def test_every_actionable_item_gets_a_snapshot(db):
    """Job #12 fix: no "still published -> normal mirror" branch; base-release versions included."""
    marker = dict(CHECKPOINT_MARKER, manifest=CHECKPOINT_MARKER["manifest"] + ["libx11-6=2:1.8.7-1build1"],
                  install_times=dict(CHECKPOINT_MARKER["install_times"], **{"libx11-6": 1714000000}))  # image build
    changed = CHANGED + [{"name": "libx11-6", "from": "2:1.8.7-1build1", "to": "2:1.8.7-1ubuntu0.1"},
                         {"name": "jq", "from": None, "to": "1.7.1-3build1"}]  # new: nothing to go back to
    job_id, _ = make_patch_job(db, [{"name": "web1", "changed": changed, "checkpoint": marker}])
    host = build_preview(db, job_id)["hosts"][0]
    actionable = [i for i in host["items"] if i["action"] in ("downgrade", "reinstall")]
    assert {i["name"] for i in actionable} == {"curl", "libcurl4t64", "tzdata", "oldlib", "libx11-6"}
    assert all(i["snapshot"] and i["snapshot"] >= "20230301T000000Z" for i in actionable)
    assert {i["name"]: i["snapshot"] for i in actionable}["libx11-6"] == sid(1714000000)
    assert set(host["snapshots"]) == {i["snapshot"] for i in actionable}
    targets = rollback_targets(host["items"])
    assert len(targets) == 5 and all(t["snapshot"] for t in targets)


def test_preview_refuses_architectures_without_snapshots(db):
    job_id, _ = make_patch_job(db, [{"name": "arm1", "changed": CHANGED,
                                     "checkpoint": dict(CHECKPOINT_MARKER, arch="arm64")}])
    host = build_preview(db, job_id)["hosts"][0]
    assert host["refused"] and "amd64/i386 only" in host["error"] and "arm64" in host["error"]


def test_snapshot_runs_do_not_chain_across_gaps():
    items = [{"name": n, "action": "downgrade"} for n in ("a", "b", "c")]
    assign_snapshots(items, {"a": T_RUN, "b": T_RUN + 600, "c": T_RUN + 600 + 3600}, "20261116T080000Z")
    assert [i["snapshot"] for i in items] == [sid(T_RUN), sid(T_RUN), sid(T_RUN + 4200)]


def test_rollback_targets_only_actionable():
    items = [{"name": "curl", "from": "2", "to": "1", "action": "downgrade", "snapshot": "20251001T062640Z",
              "auto": False},
             {"name": "oldlib", "from": None, "to": "1.0-1", "action": "reinstall", "snapshot": None, "auto": True},
             {"name": "postgresql-16", "to": "16.10", "action": "excluded"}]
    assert rollback_targets(items) == [
        {"name": "curl", "version": "1", "from": "2", "snapshot": "20251001T062640Z", "auto": False},
        {"name": "oldlib", "version": "1.0-1", "from": None, "snapshot": None, "auto": True}]


# ----------------------------------------------------------------------------- preview
def _job(db, **kw):
    specs = [
        {"name": "web1", "changed": CHANGED, "checkpoint": CHECKPOINT_MARKER},
        {"name": "rhel1", "pkg_mgr": "dnf", "os": "Rocky Linux 9.4",
         "changed": [{"name": "openssl.x86_64", "from": "1", "to": "2"}],
         "checkpoint": dict(CHECKPOINT_MARKER, pkg_mgr="dnf", os="Rocky Linux 9.4", manifest=["openssl.x86_64=1"])},
        {"name": "deb1", "os": "Debian GNU/Linux 12 (bookworm)", "changed": CHANGED[:1],
         "checkpoint": dict(CHECKPOINT_MARKER, os="Debian GNU/Linux 12 (bookworm)")},
        {"name": "nocp", "changed": CHANGED[:1], "checkpoint": None, "status": "failed"},
        {"name": "quiet", "changed": [], "checkpoint": CHECKPOINT_MARKER, "status": "ok"},
        {"name": "kernonly", "changed": CHANGED[3:5], "checkpoint": CHECKPOINT_MARKER},
    ]
    return make_patch_job(db, specs, **kw)


def test_preview_per_host(db):
    job_id, ids = _job(db)
    pv = build_preview(db, job_id)
    hosts = {h["host_name"]: h for h in pv["hosts"]}
    assert pv["exclude_patterns"] == DEFAULT_EXCLUDE
    assert pv["warnings"][:6] == WARNINGS_APT and set(WARNINGS_DNF) <= set(pv["warnings"])  # apt + dnf hosts
    assert sorted(pv["eligible_hosts"]) == sorted([ids["web1"], ids["rhel1"]])

    web = hosts["web1"]
    assert web["eligible"] and not web["refused"] and web["error"] is None
    assert web["counts"] == {"downgrade": 3, "reinstall": 1, "excluded": 1, "kernel": 1, "new": 1, "invalid": 0}
    assert web["checkpoint"]["ts_snapshot"] == "20261116T080000Z" and web["checkpoint"]["pkg_count"] == 7
    assert len(web["snapshots"]) == 3
    assert {i["name"]: i["auto"] for i in web["items"]}["libcurl4t64"] is True

    rhel = hosts["rhel1"]  # 2.6: dnf hosts roll back from their enabled repositories (no snapshot)
    assert rhel["eligible"] and rhel["pkg_mgr"] == "dnf" and rhel["snapshots"] == []
    assert [(i["name"], i["action"], i["to"], i["snapshot"], i["snapshot_source"]) for i in rhel["items"]] == [
        ("openssl.x86_64", "downgrade", "1", None, "repo")]
    assert hosts["deb1"]["refused"] and "Ubuntu hosts only" in hosts["deb1"]["error"]
    assert hosts["nocp"]["refused"] and "no checkpoint" in hosts["nocp"]["error"]
    assert not hosts["quiet"]["eligible"] and not hosts["quiet"]["refused"]
    assert "changed no package" in hosts["quiet"]["error"]
    assert "new, a kernel or excluded" in hosts["kernonly"]["error"]

    eligible, left_out = split_hosts(pv)
    assert sorted(h["host_name"] for h in eligible) == ["rhel1", "web1"] and len(left_out) == 4

    only = build_preview(db, job_id, [ids["rhel1"]])
    assert [h["host_name"] for h in only["hosts"]] == ["rhel1"]
    with pytest.raises(RollbackError) as exc:
        build_preview(db, job_id, [9999])
    assert exc.value.status == 400


def test_preview_warnings_for_later_jobs_and_failures(db):
    job_id, ids = make_patch_job(db, [{"name": "web1", "changed": CHANGED, "checkpoint": CHECKPOINT_MARKER,
                                       "status": "failed"}], status="failed")
    later = db.create_job("patch", {}, [db.get_host(ids["web1"])])
    db.update_job_host(later, "web1", status="changed")
    db.finish_job(later, "success", {})
    queued = db.create_job("scan", {}, [db.get_host(ids["web1"])])
    other = db.create_job("patch", {}, [db.get_host(add_host(db, "other"))])  # another host: no warning
    db.update_job_host(other, "other", status="changed")
    warnings = build_preview(db, job_id)["hosts"][0]["warnings"]
    assert any("failure report" in w for w in warnings)
    assert any(f"job #{later} (patch) changed this host" in w for w in warnings)
    assert any(f"job #{queued} (scan) is queued" in w for w in warnings)
    assert not any(f"#{other}" in w for w in warnings)


def test_preview_deleted_host_and_custom_exclusions(db):
    job_id, ids = make_patch_job(db, [{"name": "web1", "changed": CHANGED, "checkpoint": CHECKPOINT_MARKER},
                                      {"name": "web2", "changed": CHANGED, "checkpoint": CHECKPOINT_MARKER}])
    db.delete_host(ids["web2"])
    db.update_settings({"rollback_exclude": "tzdata, curl"})
    hosts = {h["host_name"]: h for h in build_preview(db, job_id)["hosts"]}
    assert hosts["web2"]["refused"] and "deleted" in hosts["web2"]["error"]
    actions = {i["name"]: i["action"] for i in hosts["web1"]["items"]}
    assert actions["curl"] == "excluded" and actions["tzdata"] == "excluded"
    assert actions["postgresql-16"] == "downgrade"  # the default exclusion was replaced


@pytest.mark.parametrize("setup,status,text", [
    (lambda db: make_patch_job(db, [{"name": "a", "changed": CHANGED, "checkpoint": CHECKPOINT_MARKER}],
                               dry_run=True)[0], 400, "dry run"),
    (lambda db: make_patch_job(db, [{"name": "a", "changed": CHANGED, "checkpoint": None}])[0], 400, "no checkpoint"),
    (lambda db: db.create_job("scan", {}, [db.get_host(add_host(db, "a"))]), 400, "only patch jobs"),
    (lambda db: 4242, 404, "not found"),
])
def test_preview_refuses_jobs(db, setup, status, text):
    with pytest.raises(RollbackError) as exc:
        build_preview(db, setup(db))
    assert exc.value.status == status and text in exc.value.message


def test_preview_refuses_running_job(db):
    host = db.get_host(add_host(db, "a"))
    job_id = db.create_job("patch", {"dry_run": False}, [host])
    db.mark_job_running(job_id)
    with pytest.raises(RollbackError) as exc:
        build_preview(db, job_id)
    assert exc.value.status == 409


# ----------------------------------------------------------------------------- job status derivation
def _run_ctx(db, tmp_path, kind, params, names=("h1", "h2", "h3")):
    ids = [add_host(db, n) for n in names]
    job_id = db.create_job(kind, params, [db.get_host(i) for i in ids])
    db.mark_job_running(job_id)
    runner = JobRunner(db, tmp_path, ROOT / "ansible", EventHub())
    return runner, JobContext(runner, db.get_job(job_id), db.job_inventory_hosts(job_id)), job_id, ids


def _marker(host, task, result):
    return {"event": "runner_on_ok", "stdout": f"ok: [{host}]",
            "event_data": {"host": host, "task": task, "res": {"stdout": "ANSIPATCH_RESULT " + json.dumps(result)}}}


ROLLED = {"kind": "rollback", "pkg_mgr": "apt", "os": "Ubuntu 24.04.3 LTS", "kernel": "6.8.0-90-generic",
          "reboot_required": False, "warnings": [], "dry_run": False, "rebooted": False, "failed": False,
          "updates": [{"name": "curl", "current_version": "8.5.0-2ubuntu10.15", "new_version": "8.5.0-2ubuntu10.16",
                       "repo": "Ubuntu:24.04/noble-security", "is_security": True}],
          "changed": [{"name": "curl", "from": "8.5.0-2ubuntu10.16", "to": "8.5.0-2ubuntu10.15"}]}


def test_rollback_job_status_derivation(db, tmp_path):
    runner, ctx, job_id, (h1, h2, h3) = _run_ctx(db, tmp_path, "rollback", {"source_job_id": 1, "dry_run": False})
    ctx.on_event(_marker("h1", "Report result", ROLLED))
    ctx.on_event(_marker("h2", "Report result", dict(ROLLED, changed=[])))  # everything already rolled back
    ctx.on_event({"event": "runner_on_failed", "stdout": "fatal: [h3]: FAILED!", "event_data": {
        "host": "h3", "task": "Check that every version can be installed (apt simulation)",
        "res": {"msg": "non-zero return code", "rc": 2,
                "stderr": "ansipatch helper error: not available from any package source: curl=8.5.0-2ubuntu10.15"}}})
    runner._finalize(job_id, ctx, {"runner_status": "failed", "rc": 2})
    rows = {r["host_name"]: r for r in db.job_hosts(job_id)}
    assert rows["h1"]["status"] == "changed" and rows["h1"]["changed_pkgs"][0]["to"] == "8.5.0-2ubuntu10.15"
    assert rows["h2"]["status"] == "ok"
    assert rows["h3"]["status"] == "failed" and "not available" in rows["h3"]["error"]
    job = db.get_job(job_id)
    assert job["status"] == "partial" and job["summary"]["changed_packages"] == 1
    assert db.get_host(h1)["updates_total"] == 1  # scan logic ran: the downgraded package is pending again
    assert any("1 packages rolled back" in e["stdout"] for e in db.list_events(job_id))


def test_rollback_dry_run_is_ok_and_all_changed_is_success(db, tmp_path):
    runner, ctx, job_id, _ = _run_ctx(db, tmp_path, "rollback", {"dry_run": True}, names=("h1",))
    ctx.on_event(_marker("h1", "Report result", dict(ROLLED, dry_run=True)))
    runner._finalize(job_id, ctx, {"runner_status": "successful", "rc": 0})
    assert db.job_hosts(job_id)[0]["status"] == "ok" and db.get_job(job_id)["status"] == "success"
    assert any("would be rolled back (dry run)" in e["stdout"] for e in db.list_events(job_id))


REBOOTED = {"kind": "reboot", "pkg_mgr": "apt", "os": "Ubuntu 24.04.3 LTS", "kernel": "6.8.0-90-generic",
            "reboot_required": False, "rebooted": True, "warnings": []}


def test_reboot_job_status_and_host_facts(db, tmp_path):
    runner, ctx, job_id, (h1, h2, h3) = _run_ctx(db, tmp_path, "reboot", {"all_hosts": True, "serial": 1})
    db.apply_host_result(h1, {"kernel": "6.8.0-85-generic", "reboot_required": True, "pkg_mgr": "apt",
                              "updates": [{"name": "tzdata", "is_security": False}]})
    scanned_at = db.get_host(h1)["last_scan_at"]
    ctx.on_event(_marker("h1", "Report kernel and reboot-required state", REBOOTED))
    ctx.on_event(_marker("h2", "Report kernel and reboot-required state", dict(REBOOTED, rebooted=False)))
    ctx.on_event({"event": "runner_on_unreachable", "stdout": "fatal: [h3]: UNREACHABLE!", "event_data": {
        "host": "h3", "task": "Reboot and wait for the host to come back",
        "res": {"msg": "Timed out waiting for last boot time check (timeout=600)", "unreachable": True}}})
    runner._finalize(job_id, ctx, {"runner_status": "failed", "rc": 4})
    rows = {r["host_name"]: r for r in db.job_hosts(job_id)}
    assert rows["h1"]["status"] == "changed" and rows["h1"]["result"]["rebooted"] is True
    assert rows["h2"]["status"] == "ok"
    assert rows["h3"]["status"] == "failed" and "Timed out" in rows["h3"]["error"]
    assert db.get_job(job_id)["status"] == "partial"
    host = db.get_host(h1)
    assert host["kernel"] == "6.8.0-90-generic" and host["reboot_required"] is False
    assert [u["name"] for u in db.list_updates(h1)] == ["tzdata"]  # pending updates untouched
    assert host["last_scan_at"] == scanned_at
    assert any("host rebooted; running kernel 6.8.0-90-generic" in e["stdout"] for e in db.list_events(job_id))


def test_build_extravars_v2(tmp_path):
    settings = {"apt_lock_timeout": 300, "reboot_timeout": 900}
    patch = build_extravars({"id": 3, "kind": "patch", "params": {"mode": "all"}}, settings,
                            checkpoint_dir="/srv/data/checkpoints/3")
    assert patch["checkpoint_dir"] == "/srv/data/checkpoints/3" and patch["reboot_timeout"] == 900
    plan = {"web1": [{"name": "curl", "version": "1", "snapshot": None, "auto": False}]}
    rb = build_extravars({"id": 4, "kind": "rollback", "params": {"reboot": "if-required", "serial": 2,
                                                                  "restart_services": False, "dry_run": True}},
                         settings, rollback_plan=plan)
    assert rb["rollback_plan"] == plan and rb["reboot_policy"] == "if-required" and rb["patch_serial"] == 2
    assert rb["restart_services"] is False and rb["dry_run"] is True
    reboot = build_extravars({"id": 5, "kind": "reboot", "params": {"serial": 3}}, {"apt_lock_timeout": 300})
    assert reboot == {"ansipatch_job_id": 5, "apt_lock_timeout": 300, "patch_serial": 3, "reboot_timeout": 600,
                      "force_reboot": False}


# ----------------------------------------------------------------------------- retention
def test_housekeeping_prunes_checkpoints_and_archives(db, tmp_path):
    job_id, ids = make_patch_job(db, [{"name": "web1", "changed": CHANGED, "checkpoint": CHECKPOINT_MARKER},
                                      {"name": "web2", "changed": CHANGED, "checkpoint": CHECKPOINT_MARKER}])
    for name in ("web1", "web2"):
        rel = archive_relpath(job_id, name)
        (tmp_path / rel).parent.mkdir(parents=True)
        (tmp_path / rel).write_bytes(b"etc")
        db.execute("UPDATE checkpoints SET etc_archive_path = ? WHERE host_name = ?", (rel, name))
    db.execute("UPDATE checkpoints SET created_at = '2026-01-01T00:00:00Z' WHERE host_name = 'web1'")
    db.update_settings({"checkpoint_retention_days": 30})

    result = run_housekeeping(db, tmp_path)
    assert result["jobs"] == [] and len(result["checkpoints"]) == 1
    assert [c["host_name"] for c in db.list_checkpoints(job_id)] == ["web2"]
    assert not (tmp_path / archive_relpath(job_id, "web1")).exists()
    assert (tmp_path / archive_relpath(job_id, "web2")).exists()
    assert db.get_job(job_id) is not None  # the job itself follows job_retention_days

    # an old job is kept while it owns a checkpoint within checkpoint_retention_days (2.7, F-07)
    (tmp_path / "jobs" / str(job_id)).mkdir(parents=True)
    db.execute("UPDATE jobs SET finished_at = '2000-01-01T00:00:00Z' WHERE id = ?", (job_id,))
    db.set_cleanup_pending(job_id, False)  # its playbook ended on its own (make_patch_job leaves it set)
    assert run_housekeeping(db, tmp_path) == {"jobs": [], "checkpoints": []}
    # ... and goes, with its run dir, checkpoints and archives, once they expired
    db.execute("UPDATE checkpoints SET created_at = '2026-01-01T00:00:00Z' WHERE job_id = ?", (job_id,))
    result = run_housekeeping(db, tmp_path)
    assert result["jobs"] == [job_id] and len(result["checkpoints"]) == 1
    assert db.list_checkpoints(job_id) == []
    assert not (tmp_path / "checkpoints" / str(job_id)).exists() and not (tmp_path / "jobs" / str(job_id)).exists()


# ----------------------------------------------------------------------------- snapshot hints (v2.3)
def _hint(snapshot, source):
    return {"snapshot": snapshot, "source": source}


def test_assign_snapshots_source_priority_and_clamp():
    items = [{"name": n, "to": "1", "action": "downgrade"} for n in ("a", "b", "c", "d", "e", "f")]
    times = {"a": T_RUN, "b": T_RUN, "c": T_RUN, "d": T_RUN, "e": T_RUN}  # f: install time unknown
    hints = {
        ("a", "1"): _hint("20240101T000000Z", "verified"),
        ("b", "1"): _hint("20240101T000000Z", "launchpad"),
        ("c", "1"): _hint("20240101T000000Z", "install-time"),   # earlier than this host's run -> wins
        ("d", "1"): _hint("20261001T000000Z", "install-time"),   # later than this host's run -> ignored
        ("e", "2"): _hint("20240101T000000Z", "verified"),       # another version: not used
        ("f", "1"): _hint("20220101T000000Z", "launchpad"),      # before snapshot.ubuntu.com -> clamped
    }
    snaps = assign_snapshots(items, times, "20261116T080000Z", hints)
    by = {i["name"]: (i["snapshot"], i["snapshot_source"]) for i in items}
    assert by == {"a": ("20240101T000000Z", "verified"), "b": ("20240101T000000Z", "launchpad"),
                  "c": ("20240101T000000Z", "install-time"), "d": (sid(T_RUN), "install-time"),
                  "e": (sid(T_RUN), "install-time"), "f": ("20230301T000000Z", "launchpad")}
    assert snaps == sorted({"20240101T000000Z", sid(T_RUN), "20230301T000000Z"})

    # launchpad/install-time never go past the checkpoint; a verified snapshot is used as it is
    items = [{"name": n, "to": "1", "action": "downgrade"} for n in ("v", "l")]
    assign_snapshots(items, {}, "20261116T080000Z", {("v", "1"): _hint("20261120T000000Z", "verified"),
                                                     ("l", "1"): _hint("20261120T000000Z", "launchpad")})
    assert [i["snapshot"] for i in items] == ["20261120T000000Z", "20261116T080000Z"]


def test_preview_prefers_verified_hint_from_an_earlier_rollback(db):
    """Review 25/11 jobs #27/#28: the old version was re-installed by rollback #14 -> its install time lies."""
    marker = dict(CHECKPOINT_MARKER, install_times=dict(CHECKPOINT_MARKER["install_times"],
                                                        curl=1763341298))  # 2025-11-17: unpacked by a rollback
    job_id, _ = make_patch_job(db, [{"name": "grafana", "changed": CHANGED, "checkpoint": marker}])
    db.upsert_snapshot_hint("curl", "8.5.0-2ubuntu10.15", "noble", "amd64", "20250926T125410Z", "verified")
    host = build_preview(db, job_id)["hosts"][0]
    by = {i["name"]: i for i in host["items"]}
    assert (by["curl"]["snapshot"], by["curl"]["snapshot_source"]) == ("20250926T125410Z", "verified")
    assert by["libcurl4t64"]["snapshot_source"] == "install-time"
    assert by["postgresql-16"].get("snapshot_source") is None  # excluded: no snapshot
    assert "20250926T125410Z" in host["snapshots"]
    assert any(w.startswith("3 package(s) rely on the install time only (not verified): a version installed by "
                            "an earlier rollback or by hand may not be in that snapshot") for w in host["warnings"])
    assert "Launchpad not reachable: 3 package(s) rely on install time only" in host["warnings"]  # offline in tests
    # a hint of another codename/arch does not apply
    db.upsert_snapshot_hint("tzdata", "2025b-0ubuntu0.24.04.1", "jammy", "amd64", "20240101T000000Z", "verified")
    assert {i["name"]: i for i in build_preview(db, job_id)["hosts"][0]["items"]}["tzdata"]["snapshot_source"] \
        == "install-time"


def test_install_time_hint_is_the_earliest_across_checkpoints(db, tmp_path):
    # another host (another checkpoint) recorded an earlier apt run for the same version
    db.upsert_snapshot_hints("noble", "amd64", [("curl", "8.5.0-2ubuntu10.15", sid(T_TZ))], "install-time")
    job_id, _ = make_patch_job(db, [{"name": "web1", "changed": CHANGED, "checkpoint": CHECKPOINT_MARKER}])
    by = {i["name"]: i for i in build_preview(db, job_id)["hosts"][0]["items"]}
    assert (by["curl"]["snapshot"], by["curl"]["snapshot_source"]) == (sid(T_TZ), "install-time")
    assert by["curl"]["installed_at"] == "2025-10-01T06:26:40Z"  # this host's own unpack time is still shown


def test_checkpoint_report_writes_install_time_hints(db, tmp_path):
    runner, ctx, job_id, _ = _run_ctx(db, tmp_path, "patch", {"dry_run": True}, names=("h1",))
    ctx.on_event(_marker("h1", "Record checkpoint (package manifest, kernels, snapshot timestamp)", CHECKPOINT_MARKER))
    rows = {r["name"]: r for r in db.all("SELECT * FROM snapshot_hints")}
    # curl and libcurl4t64 are one apt run; postgresql-16 too (same time as curl)
    assert rows["curl"]["snapshot"] == rows["libcurl4t64"]["snapshot"] == rows["postgresql-16"]["snapshot"] == sid(T_RUN)
    assert rows["tzdata"]["snapshot"] == sid(T_TZ) and rows["oldlib"]["snapshot"] == sid(T_OLD)
    assert {r["source"] for r in rows.values()} == {"install-time"}
    assert {(r["codename"], r["arch"]) for r in rows.values()} == {("noble", "amd64")}
    assert "libfoo:i386" not in rows and "not-in-manifest" not in rows  # no valid install time


def test_successful_rollback_writes_verified_hints(db, tmp_path):
    patch_id, ids = make_patch_job(db, [{"name": "h1", "changed": CHANGED, "checkpoint": CHECKPOINT_MARKER}])
    items = build_preview(db, patch_id)["hosts"][0]["items"]
    curl = next(i for i in items if i["name"] == "curl")
    rb = db.create_job("rollback", {"dry_run": False}, [db.get_host(ids["h1"])], source_job_id=patch_id,
                       plans={ids["h1"]: items})
    db.mark_job_running(rb)
    runner = JobRunner(db, tmp_path, ROOT / "ansible", EventHub())
    ctx = JobContext(runner, db.get_job(rb), db.job_inventory_hosts(rb))
    ctx.on_event(_marker("h1", "Report result", ROLLED))  # only curl reported as changed
    hint = db.snapshot_hints("noble", "amd64", [("curl", "8.5.0-2ubuntu10.15"), ("tzdata", "2025b-0ubuntu0.24.04.1")])
    assert hint[("curl", "8.5.0-2ubuntu10.15")]["source"] == "verified"
    assert hint[("curl", "8.5.0-2ubuntu10.15")]["snapshot"] == curl["snapshot"]
    assert ("tzdata", "2025b-0ubuntu0.24.04.1") not in hint  # not reported -> not proven
    assert any("snapshot hints: 1 version(s) verified" in e["stdout"] for e in db.list_events(rb))

    # a failed host proves nothing
    rb2 = db.create_job("rollback", {"dry_run": True}, [db.get_host(ids["h1"])], source_job_id=patch_id,
                        plans={ids["h1"]: items})
    db.mark_job_running(rb2)
    ctx = JobContext(runner, db.get_job(rb2), db.job_inventory_hosts(rb2))
    ctx.on_event(_marker("h1", "Report state after failure", dict(ROLLED, dry_run=True, failed=True,
                                                                 changed=[{"name": "tzdata", "from": "x",
                                                                           "to": "2025b-0ubuntu0.24.04.1"}])))
    assert db.snapshot_hints("noble", "amd64", [("tzdata", "2025b-0ubuntu0.24.04.1")]) == {}
