import json

import pytest

from app.runner import (EventHub, JobContext, JobRunner, build_extravars, build_inventory, derive_job_status,
                        extract_marker, failure_message, loop_failure_message, normalize_result, parse_marker,
                        settle_host)
from conftest import ROOT, add_host

SCAN_RESULT = {
    "kind": "scan", "pkg_mgr": "apt", "os": "Ubuntu 24.04.1 LTS", "kernel": "6.8.0-45-generic",
    "reboot_required": True, "warnings": [],
    "updates": [
        {"name": "libssl3t64", "current_version": "3.0.13-0ubuntu3.1", "new_version": "3.0.13-0ubuntu3.4",
         "repo": "Ubuntu:24.04/noble-updates, Ubuntu:24.04/noble-security", "is_security": True},
        {"name": "tzdata", "current_version": "2024a", "new_version": "2024b", "repo": "Ubuntu:24.04/noble-updates",
         "is_security": False},
    ],
}


# ----------------------------------------------------------------------------- marker parsing
def test_parse_marker_basic():
    assert parse_marker('ANSIPATCH_RESULT {"a": 1}') == {"a": 1}


def test_parse_marker_with_noise_and_crlf():
    text = 'Warning: something\r\nANSIPATCH_RESULT {"kind":"scan","updates":[]}\r\ntrailing'
    assert parse_marker(text) == {"kind": "scan", "updates": []}


def test_parse_marker_prefix_on_same_line():
    assert parse_marker('[node1] ANSIPATCH_RESULT {"x": true}') == {"x": True}


@pytest.mark.parametrize("text", [None, 42, "", "no marker here", "ANSIPATCH_RESULT {broken",
                                  "ANSIPATCH_RESULT [1, 2]", "ANSIPATCH_RESULT"])
def test_parse_marker_rejects_garbage(text):
    assert parse_marker(text) is None


def test_parse_marker_skips_invalid_line_and_uses_next():
    text = 'ANSIPATCH_RESULT {oops\nANSIPATCH_RESULT {"ok": 1}'
    assert parse_marker(text) == {"ok": 1}


def test_extract_marker_sources():
    line = "ANSIPATCH_RESULT " + json.dumps(SCAN_RESULT)
    assert extract_marker({"event_data": {"res": {"stdout": line}}}) == SCAN_RESULT
    assert extract_marker({"event_data": {"res": {"stdout": "", "stdout_lines": ["x", line]}}}) == SCAN_RESULT
    assert extract_marker({"event_data": {"res": {"msg": line}}}) == SCAN_RESULT
    assert extract_marker({"stdout": f"ok: [h]\n{line}", "event_data": {}}) == SCAN_RESULT
    assert extract_marker({"event_data": {"res": {"stdout": "nothing"}}}) is None
    assert extract_marker({"event_data": None}) is None


def test_extract_marker_ignores_debug_style_escaped_json():
    # A debug task renders msg JSON-escaped in the display text - must not be mis-parsed.
    escaped = 'ok: [h] => {\n    "msg": "ANSIPATCH_RESULT {\\"a\\": 1}"\n}'
    assert extract_marker({"stdout": escaped, "event_data": {}}) is None


def test_normalize_result_trims_untrusted_payload():
    raw = {"updates": [{"name": "a" * 500, "is_security": 1}, {"no": "name"}, "junk"],
           "changed": [{"name": "b", "from": "1", "to": "2"}, None], "warnings": ["", "w"],
           "reboot_required": "yes", "kernel": None}
    out = normalize_result(raw)
    assert len(out["updates"]) == 1 and len(out["updates"][0]["name"]) == 200
    assert out["updates"][0]["is_security"] is True
    assert out["changed"] == [{"name": "b", "from": "1", "to": "2"}]
    assert out["warnings"] == ["w"] and out["reboot_required"] is True and out["kernel"] is None


def test_loop_failure_message_takes_the_first_failed_item():
    """2.7 F-2: the looped cleanup task of an unreachable host (Ansible 2.17 result shape)."""
    unreachable = {
        "changed": False, "msg": "All items completed", "unreachable": True,
        "results": [
            {"ansible_loop_var": "item", "item": "/var/lib/ansipatch/jobs/9012", "changed": False,
             "unreachable": True, "skip_reason": "Host t27-fake is unreachable",
             "msg": "Failed to connect to the host via ssh: ssh: connect to host 192.0.2.10 port 22: Connection timed out"},
            {"ansible_loop_var": "item", "item": "/var/lib/ansipatch/jobs/9012-apt", "changed": False,
             "unreachable": True, "msg": "second item"},
        ]}
    assert loop_failure_message(unreachable) == \
        "Failed to connect to the host via ssh: ssh: connect to host 192.0.2.10 port 22: Connection timed out"
    failed = {"changed": False, "failed": True, "msg": "One or more items failed", "results": [
        {"item": "/var/lib/ansipatch/jobs/7", "changed": True, "path": "/var/lib/ansipatch/jobs/7", "state": "absent"},
        {"item": "/var/lib/ansipatch/jobs/7-apt", "failed": True, "rc": 1,
         "msg": "rmtree failed: [Errno 30] Read-only file system"}]}
    assert loop_failure_message(failed) == "rmtree failed: [Errno 30] Read-only file system\n(rc=1)"
    # no item says more: the summary, as before
    assert loop_failure_message({"msg": "All items completed", "results": [{"item": "x", "changed": False}]}) == \
        "All items completed"
    assert loop_failure_message({"msg": "ssh: timed out"}) == "ssh: timed out"
    assert loop_failure_message(None) == "task failed"


def test_failure_message():
    assert failure_message({"msg": "non-zero return code", "stderr": "E: boom", "rc": 100}) == \
        "non-zero return code\nE: boom\n(rc=100)"
    assert failure_message({"msg": "Failed to connect: E: boom", "stderr": "E: boom"}) == "Failed to connect: E: boom"
    assert failure_message(None) == "task failed"
    assert failure_message({}) == "task failed"


# ----------------------------------------------------------------------------- inventory / vars
def test_build_inventory():
    hosts = [{"name": "n1", "address": "192.0.2.91", "ssh_user": "ubuntu", "ssh_port": 22},
             {"name": "n2", "address": "n2.lab", "ssh_user": "root", "ssh_port": "2222"}]
    inv = build_inventory(hosts, {"ssh_key_path": "/keys/lab", "ssh_common_args": "-o StrictHostKeyChecking=accept-new"})
    n1, n2 = inv["all"]["hosts"]["n1"], inv["all"]["hosts"]["n2"]
    assert n1 == {"ansible_host": "192.0.2.91", "ansible_user": "ubuntu", "ansible_port": 22, "ansible_become": True}
    assert n2["ansible_port"] == 2222 and n2["ansible_become"] is False
    assert inv["all"]["vars"]["ansible_ssh_private_key_file"] == "/keys/lab"
    assert inv["all"]["vars"]["ansible_ssh_common_args"] == "-o StrictHostKeyChecking=accept-new"
    json.dumps(inv)  # must be serialisable as hosts.json


def test_build_inventory_without_key():
    inv = build_inventory([], {"ssh_key_path": "", "ssh_common_args": ""})
    assert inv == {"all": {"hosts": {}, "vars": {"ansible_python_interpreter": "auto_silent"}}}


def test_build_extravars():
    settings = {"apt_lock_timeout": 300}
    assert build_extravars({"id": 7, "kind": "scan", "params": {}}, settings) == \
        {"ansipatch_job_id": 7, "apt_lock_timeout": 300}
    patch = build_extravars({"id": 8, "kind": "patch", "params": {
        "mode": "packages", "packages": ["openssl"], "reboot": "if-required", "autoremove": True,
        "dry_run": True, "serial": 2}}, settings)
    assert patch["patch_mode"] == "packages" and patch["packages"] == ["openssl"]
    assert patch["reboot_policy"] == "if-required" and patch["patch_serial"] == 2
    assert patch["dry_run"] is True and patch["autoremove"] is True


# ----------------------------------------------------------------------------- status derivation
@pytest.mark.parametrize("statuses,canceled,expected", [
    (["ok", "changed"], False, "success"),
    (["ok", "failed"], False, "partial"),
    (["failed", "failed"], False, "failed"),
    ([], False, "failed"),
    (["ok", "canceled"], True, "canceled"),
    (["ok", "ok"], True, "success"),  # cancel arrived after everything finished
    (["canceled"], True, "canceled"),
])
def test_derive_job_status(statuses, canceled, expected):
    assert derive_job_status(statuses, canceled) == expected


def test_settle_host():
    stats = {"dark": {"u": 1}, "failures": {"f": 1}, "processed": {"u": 1, "f": 1, "p": 1}}
    assert settle_host("ok", "x", stats, "failed", False) is None
    assert settle_host("running", "x", stats, "successful", True) == ("canceled", "job canceled")
    assert settle_host("running", "x", {}, "timeout", False)[0] == "failed"
    assert "unreachable" in settle_host("running", "u", stats, "failed", False)[1]
    assert "task failed" in settle_host("running", "f", stats, "failed", False)[1]
    assert "without a result" in settle_host("running", "p", stats, "successful", False)[1]
    assert "not processed" in settle_host("pending", "z", stats, "failed", False)[1]


# ----------------------------------------------------------------------------- event pipeline
def _ok(host, task, stdout_res="", display=None):
    return {"event": "runner_on_ok", "stdout": display or f"ok: [{host}]",
            "event_data": {"host": host, "task": task, "res": {"stdout": stdout_res, "changed": False}}}


def _setup(db, tmp_path, kind="scan", params=None):
    ids = [add_host(db, name) for name in ("h1", "h2", "h3")]
    job_id = db.create_job(kind, params or {"all_hosts": True}, [db.get_host(i) for i in ids])
    db.mark_job_running(job_id)
    runner = JobRunner(db, tmp_path, ROOT / "ansible", EventHub())  # not started: publish() is a no-op
    ctx = JobContext(runner, db.get_job(job_id), db.job_inventory_hosts(job_id))
    return runner, ctx, job_id, ids


def test_scan_events_end_to_end(db, tmp_path):
    runner, ctx, job_id, (h1, h2, h3) = _setup(db, tmp_path)
    db.apply_host_result(h1, {"updates": [{"name": "stale-row"}]})
    marker = "ANSIPATCH_RESULT " + json.dumps(SCAN_RESULT)
    events = [
        {"event": "playbook_on_task_start", "stdout": "\x1b[0;32mTASK [Gather minimal facts] ***\x1b[0m",
         "event_data": {"task": "Gather minimal facts"}},
        {"event": "runner_on_start", "stdout": "", "event_data": {"host": "h1", "task": "Gather minimal facts"}},
        _ok("h1", "Gather minimal facts"),
        {"event": "runner_on_unreachable", "stdout": "fatal: [h2]: UNREACHABLE!",
         "event_data": {"host": "h2", "task": "Gather minimal facts",
                        "res": {"msg": "Failed to connect to the host via ssh: Connection timed out",
                                "unreachable": True}}},
        _ok("h1", "Collect pending updates", marker),
        {"event": "playbook_on_stats", "stdout": "PLAY RECAP",
         "event_data": {"ok": {"h1": 7}, "dark": {"h2": 1}, "failures": {}, "changed": {}, "skipped": {},
                        "processed": {"h1": 1, "h2": 1}}},
    ]
    for ev in events:
        assert ctx.on_event(ev) is False  # never ask ansible-runner to write per-event files

    host1 = db.get_host(h1)
    assert [u["name"] for u in db.list_updates(h1)] == ["libssl3t64", "tzdata"]  # stale row replaced
    assert host1["updates_security"] == 1 and host1["reboot_required"] is True
    assert host1["kernel"] == "6.8.0-45-generic" and host1["last_contact_ok"] is True
    host2 = db.get_host(h2)
    assert host2["last_contact_ok"] is False and "Connection timed out" in host2["last_error"]

    runner._finalize(job_id, ctx, {"runner_status": "failed", "rc": 4})
    job = db.get_job(job_id)
    rows = {r["host_name"]: r for r in db.job_hosts(job_id)}
    assert job["status"] == "partial"
    assert rows["h1"]["status"] == "ok" and rows["h1"]["result"]["updates_security"] == 1
    assert rows["h1"]["recap"]["ok"] == 7
    assert rows["h2"]["status"] == "failed" and rows["h2"]["error"].startswith("UNREACHABLE")
    assert rows["h3"]["status"] == "failed" and "not processed" in rows["h3"]["error"]
    assert job["summary"]["hosts"] == {"ok": 1, "failed": 2}

    log = db.list_events(job_id)
    assert "\x1b" not in log[0]["stdout"]  # ANSI stripped
    assert any(e["event_type"] == "ansipatch_result" and "1 security" in e["stdout"] for e in log)
    assert log[-1]["event_type"] == "ansipatch_finished"


def test_patch_success_and_rescue_path(db, tmp_path):
    runner, ctx, job_id, (h1, h2, h3) = _setup(db, tmp_path, "patch", {"all_hosts": True, "mode": "all"})
    done = dict(SCAN_RESULT, kind="patch", updates=[], reboot_required=False, rebooted=True,
                changed=[{"name": "libssl3t64", "from": "3.0.13-0ubuntu3.1", "to": "3.0.13-0ubuntu3.4"}])
    ctx.on_event(_ok("h1", "Report result", "ANSIPATCH_RESULT " + json.dumps(done)))
    # h2: upgrade failed, rescue reported partial changes, then the explicit fail task
    ctx.on_event({"event": "runner_on_failed", "stdout": "fatal: [h2]: FAILED!",
                  "event_data": {"host": "h2", "task": "Upgrade all packages (apt dist-upgrade)",
                                 "res": {"msg": "dpkg error", "stderr": "E: Sub-process /usr/bin/dpkg returned an error code (1)", "rc": 100}}})
    failed_report = dict(done, failed=True, rebooted=False, changed=[{"name": "tzdata", "from": "a", "to": "b"}])
    ctx.on_event(_ok("h2", "Report state after failure", "ANSIPATCH_RESULT " + json.dumps(failed_report)))
    # h3: dry-run style result counts as ok, not changed
    ctx.on_event(_ok("h3", "Report result", "ANSIPATCH_RESULT " + json.dumps(dict(done, dry_run=True))))
    runner._finalize(job_id, ctx, {"runner_status": "failed", "rc": 2})

    rows = {r["host_name"]: r for r in db.job_hosts(job_id)}
    assert rows["h1"]["status"] == "changed" and rows["h1"]["result"]["rebooted"] is True
    assert rows["h2"]["status"] == "failed" and "dpkg" in rows["h2"]["error"]
    assert rows["h2"]["changed_pkgs"] == [{"name": "tzdata", "from": "a", "to": "b"}]
    assert rows["h3"]["status"] == "ok"
    job = db.get_job(job_id)
    assert job["status"] == "partial" and job["summary"]["changed_packages"] == 1
    assert db.get_host(h1)["updates_total"] == 0  # DB refreshed from the patch report, no rescan needed


def test_cancel_marks_unfinished_hosts(db, tmp_path):
    runner, ctx, job_id, _ = _setup(db, tmp_path)
    ctx.on_event(_ok("h1", "Collect pending updates", "ANSIPATCH_RESULT " + json.dumps(SCAN_RESULT)))
    runner._cancel.add(job_id)
    runner._finalize(job_id, ctx, {"runner_status": "canceled", "rc": 254})
    rows = {r["host_name"]: r["status"] for r in db.job_hosts(job_id)}
    assert rows == {"h1": "ok", "h2": "canceled", "h3": "canceled"}
    assert db.get_job(job_id)["status"] == "canceled"


def test_event_handler_survives_garbage(db, tmp_path):
    runner, ctx, job_id, _ = _setup(db, tmp_path)
    for ev in [{}, {"event": "runner_on_ok", "event_data": None}, {"event": "runner_on_failed"},
               {"event": "runner_on_ok", "event_data": {"host": "unknown-host", "res": {"stdout": "x"}}},
               {"event": "verbose", "stdout": None}]:
        assert ctx.on_event(ev) is False


def test_job_level_error_is_copied_to_hosts(db, tmp_path):
    runner, _, job_id, _ = _setup(db, tmp_path)
    runner._finalize(job_id, None, {"runner_status": "error", "error": "ansible-runner is not installed"})
    job = db.get_job(job_id)
    assert job["status"] == "failed" and job["summary"]["error"] == "ansible-runner is not installed"
    assert all(r["error"] == "ansible-runner is not installed" for r in db.job_hosts(job_id))


# ----------------------------------------------------------------------------- checkpoint durability (F-05)
def _checkpoint_marker():
    from conftest import CHECKPOINT_MARKER

    return dict(CHECKPOINT_MARKER)


def _fetch_checkpoint_copy(tmp_path, job_id, host, data):
    path = tmp_path / "checkpoints" / str(job_id) / host / "checkpoint.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))
    return path


def test_checkpoint_save_failure_is_recovered_from_the_fetched_copy(db, tmp_path, monkeypatch):
    runner, ctx, job_id, (h1, h2, h3) = _setup(db, tmp_path, "patch", {"all_hosts": True, "dry_run": True})
    marker = _checkpoint_marker()
    real_save = db.save_checkpoint

    def disk_full(*a, **kw):
        raise OSError(28, "database or disk is full")

    monkeypatch.setattr(db, "save_checkpoint", disk_full)
    ctx.on_event(_ok("h1", "Record checkpoint", "ANSIPATCH_RESULT " + json.dumps(marker)))  # never raises
    assert ctx.checkpoint_errors == {"h1": "[Errno 28] database or disk is full"}
    monkeypatch.setattr(db, "save_checkpoint", real_save)
    ctx.on_event(_ok("h2", "Record checkpoint", "ANSIPATCH_RESULT " + json.dumps(marker)))  # stored normally
    copy1 = _fetch_checkpoint_copy(tmp_path, job_id, "h1", marker)
    copy2 = _fetch_checkpoint_copy(tmp_path, job_id, "h2", marker)
    runner._finalize(job_id, ctx, {"runner_status": "successful", "rc": 0})

    stored = db.job_checkpoints(job_id)
    assert set(stored) == {"h1", "h2"} and stored["h1"]["pkg_count"] == stored["h2"]["pkg_count"] > 0
    assert not copy1.exists() and not copy2.exists()  # the copies go once the DB has the checkpoint
    job = db.get_job(job_id)
    assert "warnings" not in job["summary"]
    lines = [e["stdout"] for e in db.list_events(job_id)]
    assert any("checkpoint not stored yet ([Errno 28] database or disk is full)" in x for x in lines)
    assert any(x.startswith("[h1] checkpoint 20261116T080000Z (stored from the fetched copy):") for x in lines)


def test_checkpoint_not_stored_at_all_becomes_a_warning(db, tmp_path, monkeypatch):
    runner, ctx, job_id, (h1, h2, h3) = _setup(db, tmp_path, "patch", {"all_hosts": True, "dry_run": True})
    marker = _checkpoint_marker()

    def broken(*a, **kw):
        raise RuntimeError("disk I/O error")

    monkeypatch.setattr(db, "save_checkpoint", broken)
    ctx.on_event(_ok("h1", "Record checkpoint", "ANSIPATCH_RESULT " + json.dumps(marker)))
    ctx.on_event(_ok("h2", "Record checkpoint", "ANSIPATCH_RESULT " + json.dumps(marker)))
    copy = _fetch_checkpoint_copy(tmp_path, job_id, "h2", marker)  # h1: the fetch never happened
    _fetch_checkpoint_copy(tmp_path, job_id, "h3", {"kind": "scan"})  # not a checkpoint
    ctx.on_event(_ok("h1", "Report result", "ANSIPATCH_RESULT " + json.dumps(
        dict(SCAN_RESULT, kind="patch", changed=[], dry_run=True))))
    runner._finalize(job_id, ctx, {"runner_status": "successful", "rc": 0})

    warnings = db.get_job(job_id)["summary"]["warnings"]
    assert warnings == ["checkpoint of h1 not stored: disk I/O error (no fetched copy)",
                        "checkpoint of h2 not stored: disk I/O error",
                        "checkpoint of h3 not stored: fetched checkpoint.json is not a checkpoint"]
    assert copy.exists()  # kept for a manual look
    rows = {r["host_name"]: r for r in db.job_hosts(job_id)}
    assert rows["h1"]["result"]["warnings"][-1] == warnings[0]  # host warning next to its result
    events = [e for e in db.list_events(job_id) if e["event_type"] == "ansipatch_checkpoint"]
    assert any(e["host"] == "h2" and "cannot be rolled back with this job" in e["stdout"] for e in events)


def test_scan_jobs_do_not_look_for_checkpoints(db, tmp_path):
    runner, ctx, job_id, _ = _setup(db, tmp_path)
    assert ctx.recover_checkpoints() == []


def test_timed_out_patch_lists_the_running_hosts_for_a_rescan(db, tmp_path):
    """F-14: only hosts that were RUNNING (package step may have run) - not pending ones, not finished ones."""
    runner, ctx, job_id, (h1, h2, h3) = _setup(db, tmp_path, "patch", {"all_hosts": True, "dry_run": False})
    done = dict(SCAN_RESULT, kind="patch", updates=[], changed=[])
    ctx.on_event({"event": "runner_on_start", "event_data": {"host": "h1", "task": "Upgrade"}})
    ctx.on_event({"event": "runner_on_start", "event_data": {"host": "h2", "task": "Upgrade"}})
    ctx.on_event(_ok("h2", "Report result", "ANSIPATCH_RESULT " + json.dumps(done)))
    runner._finalize(job_id, ctx, {"runner_status": "timeout", "rc": 254})
    job = db.get_job(job_id)
    assert job["summary"]["rescan_hosts"] == [h1]  # h2 finished, h3 never started


def test_failed_patch_that_ended_on_its_own_gets_no_rescan(db, tmp_path):
    """An ordinary failure (a task failed, ansible-playbook ended on its own) is no reason for a rescan."""
    runner, ctx, job_id, _ = _setup(db, tmp_path, "patch", {"all_hosts": True, "dry_run": False})
    ctx.on_event({"event": "runner_on_start", "event_data": {"host": "h1", "task": "Upgrade"}})
    runner._finalize(job_id, ctx, {"runner_status": "failed", "rc": 2})
    assert "rescan_hosts" not in db.get_job(job_id)["summary"]


# ----------------------------------------------------------------------------- 2.7 review F-20 / F-35 bounds
def test_event_output_is_clipped_and_capped_per_job(db, tmp_path, monkeypatch):
    import app.runner as runner_mod
    monkeypatch.setattr(runner_mod, "MAX_EVENT_STDOUT", 20)
    monkeypatch.setattr(runner_mod, "MAX_JOB_EVENTS", 3)
    runner, ctx, job_id, (h1, _, _) = _setup(db, tmp_path)
    ctx.on_event({"event": "verbose", "stdout": "\x1b[0;32m" + "x" * 50, "event_data": {}})
    for i in range(5):
        ctx.on_event({"event": "verbose", "stdout": f"line {i}", "event_data": {}})
    ctx.on_event(_ok("h1", "Collect pending updates", "ANSIPATCH_RESULT " + json.dumps(SCAN_RESULT)))
    log = db.list_events(job_id)
    first = log[0]["stdout"]
    assert first.startswith("x" * 13) and "\x1b" not in first and "more characters not stored" in first
    assert [e["stdout"] for e in log[1:3]] == ["line 0", "line 1"]
    assert log[3]["event_type"] == "ansipatch_truncated" and "more than 3 lines" in log[3]["stdout"]
    assert sum(1 for e in log if e["event_type"] == "ansipatch_truncated") == 1
    # results still processed and their summary line stored after the cap
    assert db.job_hosts(job_id)[0]["status"] == "ok" and db.get_host(h1)["updates_total"] == 2
    assert log[-1]["event_type"] == "ansipatch_result"


def test_oversized_marker_is_ignored_with_a_warning(db, tmp_path, monkeypatch):
    import app.runner as runner_mod
    monkeypatch.setattr(runner_mod, "MAX_MARKER_BYTES", 100)
    runner, ctx, job_id, (h1, _, _) = _setup(db, tmp_path)
    ctx.on_event(_ok("h1", "Collect pending updates", "ANSIPATCH_RESULT " + json.dumps(SCAN_RESULT)))
    assert db.get_host(h1)["last_scan_at"] is None and db.job_hosts(job_id)[0]["status"] == "pending"
    warning = [e["stdout"] for e in db.list_events(job_id) if e["event_type"] == "ansipatch_result"]
    assert len(warning) == 1 and "limit 100" in warning[0] and "ignored" in warning[0]


def test_normalize_result_caps_lists(monkeypatch):
    import app.runner as runner_mod
    monkeypatch.setattr(runner_mod, "MAX_RESULT_ITEMS", 3)
    raw = {"updates": [{"name": f"p{i}"} for i in range(10)], "changed": [{"name": f"c{i}"} for i in range(10)]}
    out = normalize_result(raw)
    assert len(out["updates"]) == 3 and len(out["changed"]) == 3
    assert normalize_result({"updates": "not a list", "changed": {"a": 1}})["updates"] == []


# ----------------------------------------------------------------------------- reboot only when required (2.8)
REBOOT_DONE = {"kind": "reboot", "pkg_mgr": "apt", "os": "Ubuntu 24.04.3 LTS", "kernel": "6.8.0-90-generic",
               "reboot_required": False, "rebooted": True, "warnings": []}
REBOOT_SKIPPED = dict(REBOOT_DONE, kernel="6.8.0-85-generic", rebooted=False, skipped=True,
                      reason="no reboot required")
REBOOT_UNKNOWN = dict(REBOOT_SKIPPED, pkg_mgr="dnf", kernel="5.14.0-570.el9.x86_64",
                      reason="cannot tell if a reboot is needed",
                      warnings=["cannot tell if a reboot is needed (install dnf-plugins-core: "
                                "dnf-command(needs-restarting))"])


def test_normalize_result_reboot_skipped():
    out = normalize_result(dict(REBOOT_SKIPPED, reason="x" * 500))
    assert out["skipped"] is True and out["rebooted"] is False and len(out["reason"]) == 200
    plain = normalize_result(REBOOT_DONE)
    assert plain["skipped"] is False and plain["reason"] is None
    assert normalize_result({"skipped": "yes", "reason": 12})["reason"] == "12"


def test_result_summary_line_reboot_skipped():
    from app.runner import result_summary_line

    line = result_summary_line("h1", "reboot", normalize_result(REBOOT_SKIPPED))
    assert line == ("[h1] reboot: no reboot required - skipped (force reboot to reboot anyway); "
                    "running kernel 6.8.0-85-generic")
    warned = dict(REBOOT_SKIPPED, pkg_mgr="dnf", warnings=["cannot tell if a reboot is needed (install x)"])
    assert result_summary_line("h1", "reboot", normalize_result(warned)).endswith(
        "\n[h1] warning: cannot tell if a reboot is needed (install x)")
    assert result_summary_line("h1", "reboot", normalize_result(REBOOT_DONE)) == (
        "[h1] reboot: host rebooted; running kernel 6.8.0-90-generic; reboot still required: no")
    # UI test UM-1: skipped because the check could not tell - the line says so, not "no reboot required"
    unknown = dict(REBOOT_UNKNOWN, warnings=["cannot tell if a reboot is needed (install x)"])
    assert result_summary_line("h1", "reboot", normalize_result(unknown)) == (
        "[h1] reboot: cannot tell if a reboot is needed - skipped (force reboot to reboot anyway); "
        "running kernel 5.14.0-570.el9.x86_64\n[h1] warning: cannot tell if a reboot is needed (install x)")


def test_build_extravars_reboot_force():
    settings = {"apt_lock_timeout": 300}
    assert build_extravars({"id": 9, "kind": "reboot", "params": {"serial": 2, "force": True}},
                           settings)["force_reboot"] is True
    # a schedule saved before 2.8 has no "force": only the hosts that need a reboot
    assert build_extravars({"id": 9, "kind": "reboot", "params": {"serial": 2}}, settings)["force_reboot"] is False
    assert "force_reboot" not in build_extravars({"id": 9, "kind": "patch", "params": {"force": True}}, settings)


def test_reboot_skipped_hosts_are_ok_and_listed_in_the_summary(db, tmp_path):
    runner, ctx, job_id, (h1, h2, h3) = _setup(db, tmp_path, "reboot", {"all_hosts": True, "serial": 1, "force": False})
    db.apply_host_result(h2, {"kernel": "6.8.0-85-generic", "reboot_required": True, "pkg_mgr": "apt",
                              "updates": [{"name": "tzdata", "is_security": False}]})
    ctx.on_event(_ok("h3", "Report kernel and reboot-required state", "ANSIPATCH_RESULT " + json.dumps(REBOOT_DONE)))
    ctx.on_event(_ok("h2", "Report kernel and reboot-required state", "ANSIPATCH_RESULT " + json.dumps(REBOOT_SKIPPED)))
    ctx.on_event(_ok("h1", "Report kernel and reboot-required state", "ANSIPATCH_RESULT " + json.dumps(REBOOT_SKIPPED)))
    runner._finalize(job_id, ctx, {"runner_status": "successful", "rc": 0})
    rows = {r["host_name"]: r for r in db.job_hosts(job_id)}
    assert rows["h3"]["status"] == "changed" and rows["h3"]["result"]["rebooted"] is True
    assert rows["h3"]["result"]["skipped"] is False
    for name in ("h1", "h2"):
        assert rows[name]["status"] == "ok", name
        assert rows[name]["result"]["skipped"] is True and rows[name]["result"]["reason"] == "no reboot required"
    # the flag checked on the host replaces the (stale) scan value; pending updates are untouched
    host2 = db.get_host(h2)
    assert host2["reboot_required"] is False and host2["kernel"] == "6.8.0-85-generic"
    assert [u["name"] for u in db.list_updates(h2)] == ["tzdata"]
    job = db.get_job(job_id)
    assert job["status"] == "success"  # skipped hosts never make the job partial
    assert job["summary"]["rebooted"] == ["h3"] and job["summary"]["skipped"] == ["h1", "h2"]
    assert job["summary"]["unknown"] == []
    assert job["summary"]["force"] is False and job["summary"]["hosts"] == {"changed": 1, "ok": 2}
    log = [e["stdout"] for e in db.list_events(job_id)]
    assert any(line.startswith("[h1] reboot: no reboot required - skipped") for line in log)


def test_reboot_skipped_because_the_check_could_not_tell(db, tmp_path):
    """UI test UM-1: a dnf host without needs-restarting is skipped AND listed as unknown."""
    runner, ctx, job_id, _ = _setup(db, tmp_path, "reboot", {"all_hosts": True, "serial": 1, "force": False})
    ctx.on_event(_ok("h1", "Report kernel and reboot-required state", "ANSIPATCH_RESULT " + json.dumps(REBOOT_UNKNOWN)))
    ctx.on_event(_ok("h2", "Report kernel and reboot-required state", "ANSIPATCH_RESULT " + json.dumps(REBOOT_SKIPPED)))
    ctx.on_event(_ok("h3", "Report kernel and reboot-required state", "ANSIPATCH_RESULT " + json.dumps(REBOOT_DONE)))
    runner._finalize(job_id, ctx, {"runner_status": "successful", "rc": 0})
    rows = {r["host_name"]: r for r in db.job_hosts(job_id)}
    assert rows["h1"]["status"] == "ok" and rows["h1"]["result"]["skipped"] is True
    assert rows["h1"]["result"]["reason"] == "cannot tell if a reboot is needed"
    assert rows["h1"]["result"]["reboot_required"] is False
    job = db.get_job(job_id)
    assert job["status"] == "success"
    assert job["summary"]["skipped"] == ["h1", "h2"] and job["summary"]["unknown"] == ["h1"]
    log = [e["stdout"] for e in db.list_events(job_id)]
    assert any(line.startswith("[h1] reboot: cannot tell if a reboot is needed - skipped") for line in log)
    assert any(line.startswith("[h2] reboot: no reboot required - skipped") for line in log)


def test_forced_reboot_summary(db, tmp_path):
    runner, ctx, job_id, ids = _setup(db, tmp_path, "reboot", {"all_hosts": True, "serial": 3, "force": True})
    for name in ("h1", "h2"):
        ctx.on_event(_ok(name, "Report kernel and reboot-required state", "ANSIPATCH_RESULT " + json.dumps(REBOOT_DONE)))
    ctx.on_event({"event": "runner_on_failed", "stdout": "fatal: [h3]: FAILED!", "event_data": {
        "host": "h3", "task": "Check whether a reboot is required", "res": {"msg": "non-zero return code", "rc": 2}}})
    runner._finalize(job_id, ctx, {"runner_status": "failed", "rc": 2})
    job = db.get_job(job_id)
    assert job["status"] == "partial"
    assert job["summary"]["rebooted"] == ["h1", "h2"] and job["summary"]["skipped"] == []
    assert job["summary"]["unknown"] == []
    assert job["summary"]["force"] is True
    # other kinds carry no reboot summary
    scan_id = db.create_job("scan", {"all_hosts": True}, [db.get_host(i) for i in ids])
    db.mark_job_running(scan_id)
    runner._finalize(scan_id, JobContext(runner, db.get_job(scan_id), db.job_inventory_hosts(scan_id)),
                     {"runner_status": "successful", "rc": 0})
    assert "skipped" not in db.get_job(scan_id)["summary"]
