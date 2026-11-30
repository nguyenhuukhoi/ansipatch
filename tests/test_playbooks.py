"""Structure of the playbooks (no ansible run on the dev box): YAML parses, safety-critical ordering holds.

PyYAML comes with ansible-core on the AnsiPatch server; elsewhere these tests are skipped.
"""
import pytest

from app.runner import PLAYBOOKS
from conftest import ROOT

yaml = pytest.importorskip("yaml")
ANSIBLE = ROOT / "ansible"


def load(name):
    return yaml.safe_load((ANSIBLE / name).read_text(encoding="utf-8"))


def flat(tasks):
    """Task list in execution order of the main path (blocks inlined, rescue/always excluded)."""
    out = []
    for t in tasks or []:
        out.append(t)
        if "block" in t:
            out.extend(flat(t["block"]))
    return out


def names(tasks):
    return [t.get("name") for t in flat(tasks)]


def test_every_job_kind_has_a_parseable_playbook():
    for kind, playbook in PLAYBOOKS.items():
        plays = load(playbook)
        assert isinstance(plays, list) and plays[0]["hosts"] == "all", kind
    assert isinstance(load("tasks/common.yml"), list)


def test_patch_captures_checkpoint_before_any_change():
    play = load("patch.yml")[0]
    order = names(play["tasks"])
    first_change = min(order.index(n) for n in order if n and n.startswith(("Upgrade", "Remove unused")))
    for step in ("Archive /etc for the checkpoint", "Fetch /etc archive to the AnsiPatch server",
                 "Record checkpoint (package manifest, kernels, snapshot timestamp)"):
        assert order.index(step) < first_change, step
    assert order.index("Prepare host") < order.index("Archive /etc for the checkpoint")  # waits for apt locks
    block = next(t for t in flat(play["tasks"]) if t.get("name") == "Capture checkpoint before any package change")
    assert "dry_run" not in block["when"]  # the manifest is captured on dry runs too
    by_name = {t.get("name"): t for t in flat(play["tasks"])}
    fetch = by_name["Fetch /etc archive to the AnsiPatch server"]
    assert fetch["ansible.builtin.fetch"]["dest"].startswith("{{ checkpoint_dir }}/{{ inventory_hostname }}/")
    # review 25/11 §2.10h: no /etc tar + fetch on a dry run, and the helper is not told about an archive
    for step in ("Archive /etc for the checkpoint", "Fetch /etc archive to the AnsiPatch server"):
        assert by_name[step]["when"] == "not dry_run | bool", step
    record = by_name["Record checkpoint (package manifest, kernels, snapshot timestamp)"]["ansible.builtin.command"]["argv"]
    assert "'checkpoint'" in record and "([] if dry_run | bool else ['--etc-archive', ansipatch_etc_archive])" in record


def test_rollback_playbook_order_and_cleanup():
    play = load("rollback.yml")[0]
    main = play["tasks"][0]
    order = names(play["tasks"])
    assert order.index("Prepare host") < order.index("Compare live versions with the checkpoint")
    assert order.index("Refuse hosts that are not Ubuntu with apt") < order.index("Downgrade packages to the checkpoint versions")
    assert (order.index("Write snapshot.ubuntu.com sources (every old version comes from there)")
            < order.index("Download the snapshot package lists (snapshot sources only)")
            < order.index("Check that every version can be installed (apt simulation)")
            < order.index("Download the old versions without installing them (dry run)")
            < order.index("Downgrade packages to the checkpoint versions")
            < order.index("Remove the snapshot-only apt universe")
            < order.index("Refresh the normal package index (apt-get update, failure tolerated)")
            < order.index("Report result"))
    assert any(t["name"] == "Prepare host" and t["ansible.builtin.import_tasks"] == "tasks/common.yml"
               for t in main["block"])
    by_name = {t["name"]: t for t in flat(main["block"])}

    # job #12 fix: one snapshot-only universe for update, simulation, download and install
    opts = play["vars"]["ansipatch_rb_apt_opts"]
    root = play["vars"]["ansipatch_rb_apt_root"]
    assert root.startswith("/var/lib/ansipatch/jobs/") and root != play["vars"]["ansipatch_dir"]  # 0755 tree for _apt
    joined = " ".join(opts)
    for opt in ("Dir::Etc::SourceList={{ ansipatch_rb_apt_root }}/sources.list",
                "Dir::Etc::SourceParts={{ ansipatch_rb_apt_root }}/sources.list.d",
                "Dir::State::Lists={{ ansipatch_rb_apt_root }}/lists",  # /var/lib/apt/lists untouched
                "Dir::Cache::archives={{ ansipatch_rb_apt_root }}/archives",  # §2.10j: no .debs left behind
                "Dir::Cache::pkgcache=", "Dir::Cache::srcpkgcache="):
        assert opt in opts, opt
    assert {"{{ ansipatch_rb_apt_root }}/archives", "{{ ansipatch_rb_apt_root }}/archives/partial"} <= set(
        by_name["Create the snapshot-only apt universe"]["loop"])
    assert all(opts[i] == "-o" for i in range(0, len(opts), 2)), joined
    assert "ansipatch_rb_apt_opts" in by_name["Download the snapshot package lists (snapshot sources only)"][
        "ansible.builtin.command"]["argv"]
    assert by_name["Check that every version can be installed (apt simulation)"]["environment"][
        "ANSIPATCH_APT_OPTS"] == "{{ ansipatch_rb_apt_opts | to_json }}"
    for task in ("Download the old versions without installing them (dry run)",
                 "Downgrade packages to the checkpoint versions"):
        assert "ansipatch_rb_apt_opts" in by_name[task]["ansible.builtin.command"]["argv"], task
    downgrade = by_name["Downgrade packages to the checkpoint versions"]
    assert {"--allow-downgrades", "--no-remove", "-y"} <= set(downgrade["vars"]["ansipatch_rb_apt_install"])
    assert "not dry_run" in downgrade["when"]
    assert "--download-only" in by_name["Download the old versions without installing them (dry run)"][
        "ansible.builtin.command"]["argv"]
    # sources are written into the universe, never under /etc/apt
    write = by_name["Write snapshot.ubuntu.com sources (every old version comes from there)"]["ansible.builtin.copy"]
    assert write["dest"].startswith("{{ ansipatch_rb_apt_root }}/sources.list.d/")
    assert "/etc/apt" not in (ANSIBLE / "rollback.yml").read_text().split("tasks:", 1)[1]
    # a broken normal mirror must not fail a rollback that succeeded
    assert by_name["Refresh the normal package index (apt-get update, failure tolerated)"]["failed_when"] is False
    # the universe is removed on every path; no normal-index "restore" in rescue (it was never touched)
    for section in ("rescue", "always"):
        assert any(t.get("ansible.builtin.file", {}).get("path") == "{{ ansipatch_rb_apt_root }}"
                   and t["ansible.builtin.file"]["state"] == "absent" for t in main[section]), section
    assert not any("apt-get" in str(t) for t in main["rescue"])
    fail_msg = next(t for t in main["rescue"] if t["name"] == "Mark host failed")["ansible.builtin.fail"]["msg"]
    assert "stderr_lines" in fail_msg and "[-1200:]" not in fail_msg  # first lines, not a tail slice
    report = by_name["Report result"]
    argv = report["ansible.builtin.command"]["argv"]
    assert argv[argv.index("--kind") + 1] == "rollback"


@pytest.mark.parametrize("playbook,marker_task", [
    ("scan.yml", "Collect pending updates"), ("patch.yml", "Report result"), ("rollback.yml", "Report result")])
def test_inventory_refreshed_before_the_final_report(playbook, marker_task):
    order = names(load(playbook)[0]["tasks"])
    assert order.index("Refresh installed package inventory") < order.index(marker_task)
    imp = next(t for t in flat(load(playbook)[0]["tasks"]) if t.get("name") == "Refresh installed package inventory")
    assert imp["ansible.builtin.import_tasks"] == "tasks/packages.yml"
    assert load(playbook)[0]["vars"]["packages_dir"] == ""  # off unless AnsiPatch passes it
    if playbook != "scan.yml":  # after the reboot, so the inventory matches the running state
        assert order.index("Reboot host") < order.index("Refresh installed package inventory")


def test_inventory_tasks_never_fail_the_host():
    tasks = load("tasks/packages.yml")
    by_name = {t["name"]: t for t in tasks}
    assert by_name["Dump installed package list"]["ignore_errors"] is True
    fetch = by_name["Fetch installed package list to the AnsiPatch server"]
    assert fetch["ignore_errors"] is True
    assert fetch["ansible.builtin.fetch"]["dest"] == "{{ packages_dir }}/{{ inventory_hostname }}.tsv"
    assert "ansipatch_pkg_warnings" in by_name["Record package inventory errors"]["ansible.builtin.set_fact"]


def test_reboot_playbook_reports_after_reboot():
    play = load("reboot.yml")[0]
    order = names(play["tasks"])
    assert order.index("Reboot and wait for the host to come back") < order.index("Report kernel and reboot-required state")
    reboot = next(t for t in flat(play["tasks"]) if t.get("name") == "Reboot and wait for the host to come back")
    assert reboot["ansible.builtin.reboot"]["reboot_timeout"] == "{{ reboot_timeout | int }}"
    assert play["serial"] == "{{ patch_serial | default(1) | int }}"
    assert "tasks/common.yml" not in (ANSIBLE / "reboot.yml").read_text()  # no apt locks / apt-get update


def test_reboot_playbook_reboots_only_hosts_that_need_it():
    """2.8: the helper is uploaded and asked BEFORE the reboot; force_reboot skips the check."""
    play = load("reboot.yml")[0]
    order = names(play["tasks"])
    by_name = {t.get("name"): t for t in flat(play["tasks"])}
    assert play["vars"]["force_reboot"] is False  # runs without the extra var: only hosts that need it
    assert (order.index("Create helper directory (root-owned, under /var/lib/ansipatch)")
            < order.index("Upload AnsiPatch helper")
            < order.index("Check whether a reboot is required")
            < order.index("Reboot and wait for the host to come back")
            < order.index("Report kernel and reboot-required state"))
    check = by_name["Check whether a reboot is required"]
    assert check["when"] == "not force_reboot | bool" and "failed_when" not in check and "ignore_errors" not in check
    assert check["ansible.builtin.command"]["argv"][2:4] == ["reboot-required", "--pkg-mgr"]
    assert check["register"] == "ansipatch_reboot_check"
    reboot = by_name["Reboot and wait for the host to come back"]
    assert "force_reboot" in reboot["when"]
    assert "(ansipatch_reboot_check.stdout | from_json).reboot_required" in reboot["when"]
    status = by_name["Report kernel and reboot-required state"]["ansible.builtin.command"]["argv"]
    assert status[2] == "status"
    assert status[status.index("--skipped") + 1] == "{{ (ansipatch_reboot is skipped) | ternary('yes', 'no') }}"
    assert status[status.index("--rebooted") + 1] == "{{ (ansipatch_reboot.rebooted | default(false)) | ternary('yes', 'no') }}"


def test_cleanup_playbook_removes_the_job_directories():
    """Run after a canceled / timed-out job (runner.CLEANUP_PLAYBOOK): never fails, same paths as the jobs."""
    from app.runner import CLEANUP_PLAYBOOK

    play = load(CLEANUP_PLAYBOOK)[0]
    assert play["hosts"] == "all" and play["gather_facts"] is False and play["ignore_unreachable"] is True
    (task,) = play["tasks"]
    assert task["ansible.builtin.file"] == {"path": "{{ item }}", "state": "absent"} and task["ignore_errors"] is True
    assert task["loop"] == ["/var/lib/ansipatch/jobs/{{ ansipatch_job_id }}",
                            "/var/lib/ansipatch/jobs/{{ ansipatch_job_id }}-apt",
                            # jobs started by 2.6 and older (cleanup after restart across the upgrade)
                            "/var/tmp/ansipatch-{{ ansipatch_job_id }}", "/var/tmp/ansipatch-{{ ansipatch_job_id }}-apt"]
    for playbook in PLAYBOOKS.values():
        assert load(playbook)[0]["vars"]["ansipatch_dir"] == task["loop"][0], playbook
    assert load("rollback.yml")[0]["vars"]["ansipatch_rb_apt_root"] == task["loop"][1]


def test_lock_wait_is_reported_in_the_console():
    tasks = load("tasks/common.yml")
    order = [t["name"] for t in tasks]
    wait = order.index("Wait for apt/dpkg locks to be released (apt-daily, unattended-upgrades)")
    assert tasks[wait]["register"] == "ansipatch_lock_wait"
    report = tasks[wait + 1]
    assert report["name"] == "Report the apt/dpkg lock wait" and report["when"] == tasks[wait]["when"]
    assert "ansipatch_lock_wait.stdout" in report["ansible.builtin.debug"]["msg"]


def test_rollback_playbook_has_an_apt_and_a_dnf_branch():
    """2.6 #5: apt tasks only on apt hosts, dnf downgrade from the enabled repositories on dnf hosts."""
    main = load("rollback.yml")[0]["tasks"][0]
    blocks = {t["name"]: t for t in main["block"] if "block" in t}
    apt, dnf = blocks["Roll back with apt (snapshot.ubuntu.com)"], blocks["Roll back with dnf (enabled repositories)"]
    assert apt["when"] == "ansible_facts.pkg_mgr == 'apt'" and dnf["when"] == "ansible_facts.pkg_mgr == 'dnf'"
    apt_names = [t["name"] for t in apt["block"]]
    assert "Downgrade packages to the checkpoint versions" in apt_names
    assert "Restart services that still use replaced libraries (needrestart)" in apt_names
    by_name = {t["name"]: t for t in dnf["block"]}
    order = [t["name"] for t in dnf["block"]]
    assert (order.index("Check that every version can be installed (dnf --assumeno)")
            < order.index("Download the old versions without installing them (dnf dry run)")
            < order.index("Downgrade packages to the checkpoint versions (dnf)")
            < order.index("Restart services that still use replaced libraries (needs-restarting)"))
    check = by_name["Check that every version can be installed (dnf --assumeno)"]["ansible.builtin.command"]["argv"]
    assert check[2:5] == ["rollback-check", "--pkg-mgr", "dnf"]
    real = by_name["Downgrade packages to the checkpoint versions (dnf)"]
    assert real["ansible.builtin.dnf"]["allow_downgrade"] is True and "not dry_run" in real["when"]
    dry = by_name["Download the old versions without installing them (dnf dry run)"]["ansible.builtin.command"]["argv"]
    assert "'--downloadonly'" in dry and "ansipatch_dir ~ '/rpms'" in dry  # removed with the helper dir
    restart = by_name["Restart services that still use replaced libraries (needs-restarting)"]
    assert restart["failed_when"] is False and "sshd" in restart["ansible.builtin.shell"]
    assert "dbus" in restart["ansible.builtin.shell"] and "systemd-*" in restart["ansible.builtin.shell"]
    assert "history undo" not in str(dnf)
    # no "apt/Ubuntu only" refusal any more, only Ubuntu-for-apt
    refuse = next(t for t in main["block"] if t["name"] == "Refuse hosts that are not Ubuntu with apt")
    assert refuse["when"] == "ansible_facts.pkg_mgr == 'apt'"
    plan = next(t for t in main["block"] if t["name"] == "Compare live versions with the checkpoint")
    argv = plan["ansible.builtin.command"]["argv"]
    assert argv[argv.index("--pkg-mgr") + 1] == "{{ ansible_facts.pkg_mgr }}"
    report = next(t for t in main["block"] if t["name"] == "Report result")["ansible.builtin.command"]["argv"]
    assert report[report.index("--pkg-mgr") + 1] == "{{ ansible_facts.pkg_mgr }}"


HELPER_DIR_PLAYBOOKS = ("scan.yml", "patch.yml", "rollback.yml", "reboot.yml", "etc.yml", "rollback-fs.yml")


def _imports(tasks):
    out = []
    for t in tasks or []:
        if "ansible.builtin.import_tasks" in t:
            out.append(t["ansible.builtin.import_tasks"])
        for section in ("block", "rescue", "always"):
            out.extend(_imports(t.get(section)))
    return out


def test_helper_dir_is_root_owned_under_var_lib():
    """F-01: no helper directory in world-writable /var/tmp; root-owned parents, no symlink, 0700 job dir."""
    tasks = load("tasks/helper_dir.yml")
    by_name = {t["name"]: t for t in tasks}
    order = [t["name"] for t in tasks]
    inspect = by_name["Inspect the AnsiPatch state directories"]
    assert inspect["ansible.builtin.stat"]["follow"] is False
    assert inspect["loop"] == ["/var/lib/ansipatch", "/var/lib/ansipatch/jobs", "{{ ansipatch_dir }}"]
    refuse = by_name["Refuse a symlinked or foreign AnsiPatch state directory"]["ansible.builtin.assert"]["that"]
    assert refuse == ["not item.stat.exists or (item.stat.isdir and not item.stat.islnk and item.stat.uid == 0)"]
    parents = by_name["Create the AnsiPatch state directories (root only)"]
    assert parents["loop"] == ["/var/lib/ansipatch", "/var/lib/ansipatch/jobs"]
    # 0711: only root writes there; _apt may traverse to the rollback's <job>-apt universe
    assert parents["ansible.builtin.file"] == {"path": "{{ item }}", "state": "directory", "owner": "root",
                                               "group": "root", "mode": "0711", "follow": False}
    job = by_name["Create helper directory"]["ansible.builtin.file"]
    assert job == {"path": "{{ ansipatch_dir }}", "state": "directory", "owner": "root", "group": "root",
                   "mode": "0700", "follow": False}
    check = by_name["Refuse a helper directory that is not root's"]["ansible.builtin.assert"]["that"]
    assert "not ansipatch_dir_check.stat.islnk" in check and "ansipatch_dir_check.stat.uid == 0" in check
    assert (order.index("Inspect the AnsiPatch state directories")
            < order.index("Refuse a symlinked or foreign AnsiPatch state directory")
            < order.index("Create the AnsiPatch state directories (root only)")
            < order.index("Create helper directory") < order.index("Refuse a helper directory that is not root's"))
    assert "helper_dir.yml" in _imports(load("tasks/common.yml"))
    for playbook in HELPER_DIR_PLAYBOOKS:
        play = load(playbook)[0]
        assert play["vars"]["ansipatch_dir"] == "/var/lib/ansipatch/jobs/{{ ansipatch_job_id }}", playbook
        assert set(_imports(play["tasks"])) & {"tasks/common.yml", "tasks/helper_dir.yml"}, playbook
        body = (ANSIBLE / playbook).read_text(encoding="utf-8").split("tasks:", 1)[1]
        # every helper directory comes from tasks/helper_dir.yml (no plain `state: directory` on it)
        assert 'path: "{{ ansipatch_dir }}"\n            state: directory' not in body, playbook
    for path in [*(ANSIBLE.glob("*.yml")), *(ANSIBLE / "tasks").glob("*.yml")]:
        text = "\n".join(line for line in path.read_text(encoding="utf-8").splitlines()
                         if not line.lstrip().startswith("#"))
        if path.name not in ("cleanup.yml", "rollback-fs.yml"):  # those also remove 2.6 leftovers
            assert "/var/tmp" not in text, path.name


def test_upload_tasks_follow_the_helper_dir():
    """The helper is uploaded only after the directory checks (common.yml order)."""
    tasks = load("tasks/common.yml")
    order = [t["name"] for t in tasks]
    assert order.index("Create helper directory (root-owned, under /var/lib/ansipatch)") < order.index("Upload AnsiPatch helper")


def test_patch_fetches_the_checkpoint_copy_before_any_change():
    """F-05: checkpoint.json reaches the server before the first package change (a failed fetch fails the host)."""
    play = load("patch.yml")[0]
    order = names(play["tasks"])
    by_name = {t.get("name"): t for t in flat(play["tasks"])}
    first_change = min(order.index(n) for n in order if n and n.startswith(("Upgrade", "Remove unused")))
    assert (order.index("Record checkpoint (package manifest, kernels, snapshot timestamp)")
            < order.index("Fetch checkpoint to the AnsiPatch server") < first_change)
    fetch = by_name["Fetch checkpoint to the AnsiPatch server"]
    assert fetch["ansible.builtin.fetch"] == {"src": "{{ ansipatch_checkpoint_json }}", "flat": True,
                                             "dest": "{{ checkpoint_dir }}/{{ inventory_hostname }}/checkpoint.json"}
    assert "when" not in fetch and "ignore_errors" not in fetch and "failed_when" not in fetch  # dry runs too
    record = by_name["Record checkpoint (package manifest, kernels, snapshot timestamp)"]["ansible.builtin.command"]["argv"]
    assert "'--json-out', ansipatch_checkpoint_json" in record
    assert play["vars"]["ansipatch_checkpoint_json"] == "{{ ansipatch_dir }}/checkpoint.json"
