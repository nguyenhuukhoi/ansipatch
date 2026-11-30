"""Tests for the remote helper (ansible/files/ansipatch_helper.py) parsing logic."""
import json
import os
import stat

import pytest

from app.runner import parse_marker

APT_SIM = """NOTE: This is only a simulation!
      apt-get needs root privileges for real execution.
Reading package lists...
Building dependency tree...
Calculating upgrade...
The following NEW packages will be installed:
  linux-image-5.15.0-125-generic
5 upgraded, 1 newly installed, 1 to remove and 0 not upgraded.
Remv oldpkg [1.0-1]
Inst base-files [12ubuntu4.6] (12ubuntu4.7 Ubuntu:22.04/jammy-updates [amd64])
Inst libc6 [2.35-0ubuntu3.6] (2.35-0ubuntu3.8 Ubuntu:22.04/jammy-updates, Ubuntu:22.04/jammy-security [amd64]) []
Inst libssl3 [3.0.2-0ubuntu1.10] (3.0.2-0ubuntu1.18 Ubuntu:22.04/jammy-security [amd64])
Inst linux-image-5.15.0-125-generic (5.15.0-125.135 Ubuntu:22.04/jammy-updates, Ubuntu:22.04/jammy-security [amd64])
Inst libfoo:i386 [1.0] (1.1 Ubuntu:22.04/jammy-updates [i386])
Inst docker-ce [5:27.3.1-1~ubuntu.22.04~jammy] (5:27.4.0-1~ubuntu.22.04~jammy Docker CE:jammy/jammy [amd64])
Inst libssl3 [3.0.11-1~deb12u2] (3.0.15-1~deb12u1 Debian-Security:12/stable-security [amd64])
Inst curl [7.81.0-1ubuntu1.16] (7.81.0-1ubuntu1.18 UbuntuESMApps:22.04/jammy-apps-security [amd64])
Conf base-files (12ubuntu4.7 Ubuntu:22.04/jammy-updates [amd64])
Conf libc6 (2.35-0ubuntu3.8 Ubuntu:22.04/jammy-updates, Ubuntu:22.04/jammy-security [amd64])
"""


def test_parse_apt_simulation(helper):
    updates, removals = helper.parse_apt_simulation(APT_SIM)
    by_name = {}
    for u in updates:
        by_name.setdefault(u["name"], []).append(u)
    assert removals == ["oldpkg"]
    assert len(updates) == 8  # Conf/Remv/header lines ignored
    base = by_name["base-files"][0]
    assert base == {"name": "base-files", "current_version": "12ubuntu4.6", "new_version": "12ubuntu4.7",
                    "repo": "Ubuntu:22.04/jammy-updates", "is_security": False}
    assert by_name["libc6"][0]["is_security"] is True
    assert by_name["libc6"][0]["repo"] == "Ubuntu:22.04/jammy-updates, Ubuntu:22.04/jammy-security"
    kernel = by_name["linux-image-5.15.0-125-generic"][0]
    assert kernel["current_version"] is None and kernel["is_security"] is True
    assert by_name["libfoo:i386"][0]["new_version"] == "1.1"
    docker = by_name["docker-ce"][0]
    assert docker["repo"] == "Docker CE:jammy/jammy" and docker["new_version"] == "5:27.4.0-1~ubuntu.22.04~jammy"
    assert [u["is_security"] for u in by_name["libssl3"]] == [True, True]  # Ubuntu + Debian-Security
    assert by_name["curl"][0]["is_security"] is True  # ESM security pocket


def test_parse_apt_simulation_nothing_to_do(helper):
    assert helper.parse_apt_simulation("Reading package lists...\n0 upgraded, 0 newly installed.\n") == ([], [])


def test_parse_dpkg_query(helper):
    text = ("libc6:amd64\t2.35-0ubuntu3.8\tii \n"
            "libfoo:i386\t1.0\tii \n"
            "oldconf\t1.0\trc \n"
            "bash\t5.1-6ubuntu1\thi \n"
            "broken-line\n")
    assert helper.parse_dpkg_query(text, "amd64") == {
        "libc6": ["2.35-0ubuntu3.8"], "libfoo:i386": ["1.0"], "bash": ["5.1-6ubuntu1"]}


DNF_CHECK_UPDATE = """
kernel.x86_64                     5.14.0-427.13.1.el9_4            baseos
openssl-libs.x86_64               1:3.0.7-27.el9                   baseos
python3-some-very-long-package-name-that-wraps.noarch
                                  1.2.3-4.el9                      appstream
tzdata.noarch                     2024a-1.el9                      baseos
Obsoleting Packages
grub2-tools.x86_64                1:2.06-80.el9                    baseos
    grub2-tools.x86_64            1:2.06-70.el9                    @baseos
"""


def test_parse_dnf_check_update(helper):
    updates = helper.parse_dnf_check_update(DNF_CHECK_UPDATE)
    assert [u["name"] for u in updates] == [
        "kernel.x86_64", "openssl-libs.x86_64", "python3-some-very-long-package-name-that-wraps.noarch", "tzdata.noarch"]
    assert updates[1] == {"name": "openssl-libs.x86_64", "new_version": "1:3.0.7-27.el9", "repo": "baseos"}
    assert updates[2]["repo"] == "appstream"


def test_parse_dnf_security_and_nevra(helper):
    text = ("RHSA-2024:2264 Important/Sec.  openssl-libs-1:3.0.7-27.el9.x86_64\n"
            "RHSA-2024:2394 Important/Sec.  kernel-5.14.0-427.13.1.el9_4.x86_64\n"
            "garbage line\n")
    assert helper.parse_dnf_security(text) == {"openssl-libs.x86_64", "kernel.x86_64"}
    assert helper.nevra_to_name_arch("python3.11-libs-3.11.7-1.el9.x86_64") == "python3.11-libs.x86_64"
    assert helper.nevra_to_name_arch("UTC.") is None


def test_parse_rpm_query_keeps_multiple_kernels(helper):
    text = ("kernel.x86_64\t5.14.0-362.8.1.el9_3\n"
            "kernel.x86_64\t5.14.0-427.13.1.el9_4\n"
            "gpg-pubkey.(none)\tabc-123\n"
            "openssl-libs.x86_64\t1:3.0.7-24.el9\n")
    assert helper.parse_rpm_query(text) == {
        "kernel.x86_64": ["5.14.0-362.8.1.el9_3", "5.14.0-427.13.1.el9_4"],
        "openssl-libs.x86_64": ["1:3.0.7-24.el9"]}


def test_diff_installed(helper):
    before = {"a": ["1"], "kernel": ["5.1", "5.2"], "gone": ["1"], "same": ["1"]}
    after = {"a": ["2"], "kernel": ["5.1", "5.2", "5.3"], "new": ["1"], "same": ["1"]}
    assert helper.diff_installed(before, after) == [
        {"name": "a", "from": "1", "to": "2"},
        {"name": "gone", "from": "1", "to": None},
        {"name": "kernel", "from": "5.1, 5.2", "to": "5.3"},
        {"name": "new", "from": None, "to": "1"},
    ]


def test_select_targets(helper):
    updates = [{"name": "openssl.x86_64", "is_security": True}, {"name": "tzdata.noarch", "is_security": False},
               {"name": "libfoo:i386", "is_security": False}]
    warnings = []
    assert helper.select_targets(updates, "all", [], warnings) == ["openssl.x86_64", "tzdata.noarch", "libfoo:i386"]
    assert helper.select_targets(updates, "security", [], warnings) == ["openssl.x86_64"]
    assert helper.select_targets(updates, "packages", ["openssl", "libfoo", "nginx"], warnings) == \
        ["openssl.x86_64", "libfoo:i386"]
    assert warnings == ["not upgradable (not installed or already current): nginx"]


def test_emit_round_trips_through_backend_parser(helper, capsys):
    result = {"kind": "scan", "updates": [{"name": "pkg\nwith newline", "is_security": True}],
              "os": "Ubuntu é", "reboot_required": False}
    helper.emit(result)
    out = capsys.readouterr().out
    assert out.count("\n") == 1 and out.startswith("ANSIPATCH_RESULT {")  # exactly one line
    assert parse_marker(out) == result


def test_dpkg_install_times(helper, tmp_path):
    info = tmp_path / "info"
    info.mkdir()
    for fname, mtime in (("curl.list", 1759300000), ("tzdata.list", 1740000000), ("curl.md5sums", 1)):
        (info / fname).write_text("x")
        os.utime(info / fname, (mtime, mtime))
    assert helper.dpkg_list_mtimes(str(info)) == {"curl": 1759300000, "tzdata": 1740000000}
    assert helper.dpkg_install_times(["curl", "ghost"], "amd64", str(info)) == {"curl": 1759300000}
    assert helper.dpkg_install_times(["curl"], "amd64", str(tmp_path / "missing")) == {}
    # Multi-Arch: same packages use <pkg>:<arch>.list (no ':' in Windows file names, so a dict here)
    mtimes = {"curl": 1, "libc6:amd64": 2, "libfoo:i386": 3, "libbar": 4}
    assert helper.install_times_for(["curl", "libc6", "libfoo:i386", "libbar", "ghost"], "amd64", mtimes) == {
        "curl": 1, "libc6": 2, "libfoo:i386": 3, "libbar": 4}
    assert helper.install_times_for(["libc6"], None, mtimes) == {}


def test_snapshot_sources(helper):
    text = helper.snapshot_sources(["20250219T212000Z", "20251001T062640Z"], "noble", "https://snapshot.ubuntu.com/",
                                   "ubuntu", "/usr/share/keyrings/ubuntu-archive-keyring.gpg", 42)
    stanzas = text.strip().split("\n\n")
    assert len(stanzas) == 2 and text.endswith("\n")
    assert stanzas[0].splitlines()[0].startswith("# Snapshot-only sources of AnsiPatch rollback job 42")
    assert "URIs: https://snapshot.ubuntu.com/ubuntu/20250219T212000Z/" in stanzas[0]
    # -updates in every stanza; the (immutable) release pocket once, in the newest snapshot; no -security
    assert "Suites: noble-updates\n" in stanzas[0]
    assert "URIs: https://snapshot.ubuntu.com/ubuntu/20251001T062640Z/" in stanzas[1]
    assert "Suites: noble noble-updates\n" in stanzas[1]
    assert "security" not in text
    assert "Components: main restricted universe multiverse" in stanzas[1]
    assert stanzas[1].endswith("Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg")
    single = helper.snapshot_sources(["20251001T062640Z"], "noble", "https://x", "ubuntu", None)
    assert "Signed-By" not in single and "Suites: noble noble-updates" in single
    assert helper.snapshot_sources([], "noble", "https://x") == ""


def test_plan_rollback_has_no_normal_mirror_branch(helper):
    targets = [
        {"name": "curl", "version": "8.5.0-2ubuntu10.15", "snapshot": "20251001T062640Z", "auto": False},
        {"name": "libx11-6", "version": "2:1.8.7-1build1", "snapshot": "20240425T000000Z", "auto": True},  # base release
        {"name": "libfoo:i386", "version": "1.0", "snapshot": "20240425T000000Z", "auto": False},
        {"name": "jq", "version": "1.7.1-3build1", "snapshot": "20240425T000000Z", "auto": False},
        {"name": "linux-image-generic", "version": "6.8.0-85.85", "snapshot": None, "auto": False},
    ]
    now = {"curl": ["8.5.0-2ubuntu10.16"], "libx11-6": ["2:1.8.7-1ubuntu0.1"], "jq": ["1.7.1-3build1"]}
    actions, already, kernels = helper.plan_rollback(targets, now)
    assert [a["name"] for a in actions] == ["curl", "libx11-6", "libfoo:i386"]  # all served from snapshots
    assert actions[0]["current"] == "8.5.0-2ubuntu10.16" and actions[2]["current"] is None  # reinstall
    assert already == ["jq"] and kernels == ["linux-image-generic"]


def test_apt_missing_from_errors(helper):
    err = ("E: Version '8.5.0-2ubuntu10.15' for 'curl' was not found\n"
           "E: Version '1.0' for 'libfoo:i386' was not found\n"
           "E: Unable to locate package ghost\n"
           "E: Version '8.5.0-2ubuntu10.15' for 'curl' was not found\n")
    assert helper.apt_missing_from_errors(err) == ["curl=8.5.0-2ubuntu10.15", "libfoo:i386=1.0", "ghost"]
    assert helper.apt_missing_from_errors("E: Unable to correct problems, you have held broken packages.") == []


def test_load_targets_validates(helper, tmp_path):
    path = tmp_path / "t.json"
    path.write_text(json.dumps([{"name": "curl", "version": "1:8.5~rc1-2", "snapshot": "20251001T062640Z"}]))
    assert helper.load_targets(str(path)) == [
        {"name": "curl", "version": "1:8.5~rc1-2", "snapshot": "20251001T062640Z", "auto": False}]
    for bad in ([{"name": "-o", "version": "1"}], [{"name": "curl", "version": "--yes"}],
                [{"name": "curl", "version": "1", "snapshot": "now"}], {"name": "curl"}):
        path.write_text(json.dumps(bad))
        try:
            helper.load_targets(str(path))
        except helper.HelperError:
            continue
        raise AssertionError(f"accepted {bad!r}")


def test_kernels_os_release_and_kernel_names(helper, tmp_path):
    boot = tmp_path / "boot"
    boot.mkdir()
    for f in ("vmlinuz-6.8.0-85-generic", "vmlinuz-6.8.0-90-generic", "vmlinuz", "initrd.img-6.8.0-90-generic",
              "vmlinuz-0-rescue-abc"):
        (boot / f).write_text("")
    assert helper.installed_kernels(str(boot)) == ["6.8.0-85-generic", "6.8.0-90-generic"]
    rel = tmp_path / "os-release"
    rel.write_text('NAME="Ubuntu"\nVERSION_CODENAME=noble\nPRETTY_NAME="Ubuntu 24.04.3 LTS"\n')
    assert helper.os_release(str(rel))["VERSION_CODENAME"] == "noble"
    assert helper.os_release(str(tmp_path / "nope")) == {}
    assert helper.is_kernel_package("linux-modules-extra-6.8.0-90-generic")
    assert helper.is_kernel_package("linux-generic") and not helper.is_kernel_package("linux-libc-dev")
    assert helper.SNAPSHOT_RE.match(helper.snapshot_id(1759300000)) and helper.snapshot_id(0) == "19700101T000000Z"


def test_checkpoint_command_emits_marker(helper, monkeypatch, capsys, tmp_path):
    from app.checkpoints import normalize_checkpoint

    dpkg = "curl\t8.5.0-2ubuntu10.15\tii \nlibfoo:i386\t1.0\tii \nold\t1\trc \n"

    def fake_run(cmd, ok=(0,), timeout=None):
        if cmd[:2] == ["dpkg", "--print-architecture"]:
            return 0, "amd64\n", ""
        if cmd[0] == "dpkg-query":
            return 0, dpkg, ""
        if cmd[:2] == ["apt-mark", "showauto"]:
            return 0, "libfoo:i386\n", ""
        raise AssertionError(cmd)

    monkeypatch.setattr(helper, "run", fake_run)
    monkeypatch.setattr(helper, "dpkg_install_times", lambda names, native: {"curl": 1759300000})
    archive = tmp_path / "etc.tar.gz"
    archive.write_bytes(b"x" * 10)
    assert helper.main(["checkpoint", "--pkg-mgr", "apt", "--etc-archive", str(archive)]) == 0
    marker = parse_marker(capsys.readouterr().out)
    assert marker["kind"] == "checkpoint" and marker["manifest"] == ["curl=8.5.0-2ubuntu10.15", "libfoo:i386=1.0"]
    assert marker["auto"] == ["libfoo:i386"] and marker["etc_archive_bytes"] == 10 and marker["arch"] == "amd64"
    assert "install time unknown for 1 package(s)" in marker["warnings"]
    stored = normalize_checkpoint(marker)  # helper output is accepted by the backend as is
    assert stored is not None and stored["pkg_count"] == 2


def test_rollback_plan_command(helper, monkeypatch, capsys, tmp_path):
    targets = tmp_path / "targets.json"
    targets.write_text(json.dumps([
        {"name": "curl", "version": "8.5.0-2ubuntu10.15", "snapshot": "20251001T062640Z", "auto": False},
        {"name": "tzdata", "version": "2025b-0ubuntu0.24.04.1", "snapshot": "20250219T212000Z", "auto": True},
        {"name": "jq", "version": "1.7.1-3build1", "snapshot": "20250219T212000Z", "auto": False}]))
    state = tmp_path / "state.json"
    dpkg = "curl\t8.5.0-2ubuntu10.16\tii \ntzdata\t2025c-0ubuntu0.24.04.1\tii \njq\t1.7.1-3build1\tii \n"

    def fake_run(cmd, ok=(0,), timeout=None):
        if cmd[:2] == ["dpkg", "--print-architecture"]:
            return 0, "amd64\n", ""
        if cmd[0] == "dpkg-query":
            return 0, dpkg, ""
        raise AssertionError(cmd)  # no apt-cache madison / normal-mirror lookup any more

    monkeypatch.setattr(helper, "run", fake_run)
    monkeypatch.setattr(helper, "os_release", lambda: {"VERSION_CODENAME": "noble"})
    assert helper.main(["rollback-plan", "--targets", str(targets), "--state", str(state),
                        "--snapshot-url", "https://snapshot.ubuntu.com", "--job-id", "9"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["install"] == ["curl=8.5.0-2ubuntu10.15", "tzdata=2025b-0ubuntu0.24.04.1"] and out["already"] == 1
    assert "missing" not in out
    assert out["snapshots"] == ["20250219T212000Z", "20251001T062640Z"]  # one per action, none skipped
    assert "URIs: https://snapshot.ubuntu.com/ubuntu/20250219T212000Z/" in out["sources"]
    assert "URIs: https://snapshot.ubuntu.com/ubuntu/20251001T062640Z/" in out["sources"]
    assert "sources.list.d/ansipatch-rollback" not in out["sources"] and "job 9" in out["sources"]
    saved = json.loads(state.read_text())
    assert [a["name"] for a in saved["actions"]] == ["curl", "tzdata"]
    assert saved["installed"]["curl"] == ["8.5.0-2ubuntu10.16"]  # before-state for the report diff
    assert "already at the checkpoint version: jq" in saved["warnings"][0]

    # arm64 (no snapshot archive) or an action without snapshot id: refuse before changing anything
    monkeypatch.setattr(helper, "dpkg_native_arch", lambda: "arm64")
    assert helper.main(["rollback-plan", "--targets", str(targets), "--state", str(state)]) == 2
    assert "cannot serve this host (arch=arm64" in capsys.readouterr().err
    monkeypatch.setattr(helper, "dpkg_native_arch", lambda: "amd64")
    targets.write_text(json.dumps([{"name": "curl", "version": "8.5.0-2ubuntu10.15", "snapshot": None}]))
    assert helper.main(["rollback-plan", "--targets", str(targets), "--state", str(state)]) == 2
    assert "no snapshot id for: curl" in capsys.readouterr().err
    # nothing to do (all at checkpoint version): no snapshot needed, no error
    targets.write_text(json.dumps([{"name": "jq", "version": "1.7.1-3build1", "snapshot": None}]))
    assert helper.main(["rollback-plan", "--targets", str(targets), "--state", str(state)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["count"] == 0 and out["snapshots"] == [] and out["sources"] == ""


def test_rollback_check_command(helper, monkeypatch, capsys, tmp_path):
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"kind": "rollback", "installed": {}, "warnings": ["w0"], "actions": [
        {"name": "curl", "version": "8.5.0-2ubuntu10.15", "current": "8.5.0-2ubuntu10.16", "auto": False},
        {"name": "libcurl4t64", "version": "8.5.0-2ubuntu10.15", "current": "8.5.0-2ubuntu10.16", "auto": True}]}))
    sim = ("Inst curl [8.5.0-2ubuntu10.16] (8.5.0-2ubuntu10.15 Ubuntu:24.04/noble-security [amd64])\n"
           "Inst libcurl4t64 [8.5.0-2ubuntu10.16] (8.5.0-2ubuntu10.15 Ubuntu:24.04/noble-security [amd64])\n"
           "Inst libnghttp2-14 (1.59.0-1build4 Ubuntu:24.04/noble [amd64])\n")
    calls = []

    def fake_run(cmd, ok=(0,), timeout=None):
        calls.append(cmd)
        return 0, sim, ""

    monkeypatch.setattr(helper, "run", fake_run)
    universe = ["-o", "Dir::Etc::SourceList=/var/tmp/x-apt/sources.list", "-o", "Dir::State::Lists=/var/tmp/x-apt/lists"]
    monkeypatch.setenv("ANSIPATCH_APT_OPTS", json.dumps(universe))
    assert helper.main(["rollback-check", "--state", str(state)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["install"] == ["curl=8.5.0-2ubuntu10.15", "libcurl4t64=8.5.0-2ubuntu10.15"]
    assert out["auto"] == ["libcurl4t64"] and out["extra"] == ["libnghttp2-14 1.59.0-1build4"]
    assert "--no-remove" in calls[0] and "--allow-downgrades" in calls[0] and "-s" in calls[0]
    # the simulation sees the same snapshot-only universe as the install
    i = calls[0].index("Dir::Etc::SourceList=/var/tmp/x-apt/sources.list")
    assert calls[0][i - 1] == "-o" and calls[0].index("install") > i
    assert "apt also installs or changes: libnghttp2-14 1.59.0-1build4" in json.loads(state.read_text())["warnings"]

    monkeypatch.setattr(helper, "run", lambda cmd, ok=(0,), timeout=None: (
        100, "", "E: Version '8.5.0-2ubuntu10.15' for 'curl' was not found\n"))
    assert helper.main(["rollback-check", "--state", str(state)]) == 2
    assert "curl=8.5.0-2ubuntu10.15" in capsys.readouterr().err

    monkeypatch.setattr(helper, "run", lambda cmd, ok=(0,), timeout=None: (
        100, "", "Reading package lists...\nE: Packages need to be removed but remove is disabled.\n"))
    assert helper.main(["rollback-check", "--state", str(state)]) == 2
    err = capsys.readouterr().err
    assert "without removing or breaking packages: E: Packages need to be removed but remove is disabled." in err


def test_status_command_for_reboot_jobs(helper, monkeypatch, capsys):
    monkeypatch.setattr(helper, "reboot_state", lambda pkg_mgr, warnings: (False, True))
    monkeypatch.setattr(helper, "os_info", lambda: ("Rocky Linux 9.4 (Blue Onyx)", "5.14.0-427.13.1.el9_4.x86_64"))
    assert helper.main(["status", "--pkg-mgr", "dnf", "--rebooted", "yes"]) == 0
    marker = parse_marker(capsys.readouterr().out)
    assert marker == {"kind": "reboot", "pkg_mgr": "dnf", "os": "Rocky Linux 9.4 (Blue Onyx)",
                      "kernel": "5.14.0-427.13.1.el9_4.x86_64", "reboot_required": False, "rebooted": True,
                      "warnings": []}
    # 2.8: the reboot was skipped because the host did not need one
    assert helper.main(["status", "--pkg-mgr", "dnf", "--rebooted", "no", "--skipped", "yes"]) == 0
    marker = parse_marker(capsys.readouterr().out)
    assert marker["rebooted"] is False and marker["skipped"] is True and marker["reason"] == "no reboot required"
    assert marker["reboot_required"] is False and marker["kernel"] == "5.14.0-427.13.1.el9_4.x86_64"
    assert helper.main(["status", "--pkg-mgr", "dnf", "--rebooted", "yes", "--skipped", "no"]) == 0
    assert "skipped" not in parse_marker(capsys.readouterr().out)


def test_status_skipped_host_that_cannot_tell(helper, monkeypatch, capsys):
    """UI test UM-1: a dnf host without needs-restarting is skipped, but NOT as "no reboot required"."""
    monkeypatch.setattr(helper, "os_info", lambda: ("AlmaLinux 9.6", "5.14.0-570.el9.x86_64"))
    monkeypatch.setattr(helper, "run", lambda cmd, ok=(0,), timeout=None: (
        1, "", "No such command: needs-restarting. Please use /bin/dnf --help\n"))
    assert helper.main(["status", "--pkg-mgr", "dnf", "--rebooted", "no", "--skipped", "yes"]) == 0
    marker = parse_marker(capsys.readouterr().out)
    assert marker["skipped"] is True and marker["reason"] == "cannot tell if a reboot is needed"
    assert marker["reboot_required"] is False
    assert marker["warnings"] == ["cannot tell if a reboot is needed (install dnf-plugins-core: "
                                  "dnf-command(needs-restarting))"]
    # the check answered: the usual reason
    monkeypatch.setattr(helper, "run", lambda cmd, ok=(0,), timeout=None: (0, "No core libraries\n", ""))
    assert helper.main(["status", "--pkg-mgr", "dnf", "--rebooted", "no", "--skipped", "yes"]) == 0
    marker = parse_marker(capsys.readouterr().out)
    assert marker["reason"] == "no reboot required" and marker["warnings"] == []


def test_reboot_required_dnf_needs_restarting(helper, monkeypatch, capsys):
    """needs-restarting -r: rc 1 = reboot required; a missing plugin exits 1 too (measured on the lab)."""
    calls = []

    def fake(result):
        def run(cmd, ok=(0,), timeout=None):
            calls.append(cmd)
            return result
        return run

    monkeypatch.setattr(helper, "run", fake((1, "Core libraries or services have been updated since boot-up:\n"
                                               "  * kernel\n\nReboot is required to fully utilize these updates.\n", "")))
    warnings = []
    assert helper.reboot_required("dnf", warnings) is True and warnings == []
    assert calls[-1] == ["dnf", "-q", "needs-restarting", "-r"]
    monkeypatch.setattr(helper, "run", fake((0, "No core libraries or services have been updated since boot-up.\n", "")))
    assert helper.reboot_required("dnf", warnings) is False and warnings == []
    # dnf without the plugin: "No such command" + rc 1 -> NOT "reboot required", a warning instead
    monkeypatch.setattr(helper, "run", fake((1, "", "No such command: needs-restarting. Please use /bin/dnf --help\n"
                                                    "It could be a DNF plugin command, try: \"dnf install "
                                                    "'dnf-command(needs-restarting)'\"\n")))
    assert helper.reboot_required("dnf", warnings) is False
    assert warnings == ["cannot tell if a reboot is needed (install dnf-plugins-core: dnf-command(needs-restarting))"]
    assert helper.reboot_state("dnf", []) == (False, False)  # UM-1: "could not tell", not "no"
    # dnf missing / other exit code: same answer, the error in the warning
    def broken(cmd, ok=(0,), timeout=None):
        raise helper.HelperError("dnf -q needs-restarting -r failed (rc=2): boom")
    monkeypatch.setattr(helper, "run", broken)
    warnings = []
    assert helper.reboot_required("dnf", warnings) is False
    assert warnings[0].startswith("cannot tell if a reboot is needed (install dnf-plugins-core") and "boom" in warnings[0]
    assert helper.reboot_state("dnf", []) == (False, False)
    # the reboot-required command (reboot.yml, patch.yml) prints the answer and the warnings
    monkeypatch.setattr(helper, "run", fake((1, "", "No such command: needs-restarting. Please use /bin/dnf --help\n")))
    assert helper.main(["reboot-required", "--pkg-mgr", "dnf"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["reboot_required"] is False and len(out["warnings"]) == 1


def test_env_list(helper, monkeypatch):
    monkeypatch.setenv("ANSIPATCH_PACKAGES", json.dumps(["a", "b"]))
    assert helper.env_list("ANSIPATCH_PACKAGES") == ["a", "b"]
    monkeypatch.setenv("ANSIPATCH_PACKAGES", "not json")
    assert helper.env_list("ANSIPATCH_PACKAGES") == []
    monkeypatch.delenv("ANSIPATCH_PACKAGES")
    assert helper.env_list("ANSIPATCH_PACKAGES") == []


def test_rollback_check_names_the_snapshot_of_missing_versions(helper, monkeypatch, capsys, tmp_path):
    """Review 25/11 jobs #27/#28: the version exists in the archive, just not at that snapshot."""
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"kind": "rollback", "installed": {}, "warnings": [], "actions": [
        {"name": "openssl", "version": "3.0.13-0ubuntu3.15", "snapshot": "20261117T010138Z", "auto": False},
        {"name": "libssl3t64", "version": "3.0.13-0ubuntu3.15", "snapshot": "20261117T010138Z", "auto": True},
        {"name": "sudo", "version": "1.9.15p5-3ubuntu5.24.04.3", "snapshot": "20261001T000000Z", "auto": False},
        {"name": "tmux", "version": "3.4-1ubuntu0.1", "snapshot": "20260926T125447Z", "auto": False}]}))
    errors = ("E: Version '3.0.13-0ubuntu3.15' for 'openssl' was not found\n"
              "E: Version '3.0.13-0ubuntu3.15' for 'libssl3t64' was not found\n"
              "E: Version '1.9.15p5-3ubuntu5.24.04.3' for 'sudo' was not found\n")
    monkeypatch.setattr(helper, "run", lambda cmd, ok=(0,), timeout=None: (100, "", errors))
    assert helper.main(["rollback-check", "--state", str(state)]) == 2
    err = capsys.readouterr().err
    assert ("not found in snapshot 20261001T000000Z: sudo=1.9.15p5-3ubuntu5.24.04.3; "
            "not found in snapshot 20261117T010138Z: openssl=3.0.13-0ubuntu3.15, libssl3t64=3.0.13-0ubuntu3.15 "
            "- the version exists in the Ubuntu archive at another date; AnsiPatch could not determine when "
            "(enable Settings > Snapshot lookup, or add them to Rollback exclusions / downgrade by hand)") in err
    assert "tmux" not in err
    assert helper.missing_by_snapshot(["nosuch"], []) == "not found in snapshot ?: nosuch"


def test_checkpoint_command_writes_a_json_copy(helper, monkeypatch, capsys, tmp_path):
    """F-05: the same JSON as the marker, in a 0600 file that patch.yml fetches before changing packages."""
    def fake_run(cmd, ok=(0,), timeout=None):
        if cmd[:2] == ["dpkg", "--print-architecture"]:
            return 0, "amd64\n", ""
        if cmd[0] == "dpkg-query":
            return 0, "curl\t8.5.0-2ubuntu10.15\tii \n", ""
        if cmd[:2] == ["apt-mark", "showauto"]:
            return 0, "", ""
        raise AssertionError(cmd)

    monkeypatch.setattr(helper, "run", fake_run)
    monkeypatch.setattr(helper, "dpkg_install_times", lambda names, native: {"curl": 1759300000})
    out = tmp_path / "checkpoint.json"
    assert helper.main(["checkpoint", "--pkg-mgr", "apt", "--json-out", str(out)]) == 0
    marker = parse_marker(capsys.readouterr().out)
    assert json.loads(out.read_text()) == marker and marker["kind"] == "checkpoint"
    if os.name == "posix":
        assert stat.S_IMODE(out.stat().st_mode) == 0o600


# ----------------------------------------------------------------------------- 2.7 review F-22 drift
def test_load_targets_keeps_the_expected_version(helper, tmp_path):
    path = tmp_path / "t.json"
    path.write_text(json.dumps([{"name": "curl", "version": "1", "from": "2", "snapshot": None},
                                {"name": "gone", "version": "1", "from": None, "snapshot": None},
                                {"name": "old", "version": "1", "snapshot": None}]))
    loaded = helper.load_targets(str(path))
    assert loaded[0]["from"] == "2" and loaded[1]["from"] is None and "from" not in loaded[2]
    path.write_text(json.dumps([{"name": "curl", "version": "1", "from": "--yes", "snapshot": None}]))
    with pytest.raises(helper.HelperError, match="invalid expected version"):
        helper.load_targets(str(path))


def test_plan_rollback_refuses_drifted_hosts(helper):
    targets = [
        {"name": "curl", "version": "1.0", "from": "1.1", "snapshot": "20251001T062640Z", "auto": False},
        {"name": "gone", "version": "2.0", "from": None, "snapshot": "20251001T062640Z", "auto": False},
        {"name": "legacy", "version": "3.0", "snapshot": "20251001T062640Z", "auto": False},  # plan before 2.7
        {"name": "back", "version": "4.0", "from": "4.1", "snapshot": "20251001T062640Z", "auto": False},
    ]
    as_patched = {"curl": ["1.1"], "legacy": ["9.9"], "back": ["4.0"]}
    actions, already, _ = helper.plan_rollback(targets, as_patched)
    assert [a["name"] for a in actions] == ["curl", "gone", "legacy"] and already == ["back"]
    upgraded_since = {"curl": ["1.2"], "gone": ["2.5"], "back": ["4.0"]}
    with pytest.raises(helper.HelperError) as exc:
        helper.plan_rollback(targets, upgraded_since)
    message = str(exc.value)
    assert message.startswith("drifted since the patch")
    assert "curl: 1.2 installed, expected 1.1" in message
    assert "gone: 2.5 installed, expected not installed (the patch removed it)" in message
    assert "legacy" not in message  # no expected version: not checked
    actions, _, _ = helper.plan_rollback(targets, upgraded_since, allow_drift=True)
    assert [a["name"] for a in actions] == ["curl", "gone", "legacy"]


def test_rollback_plan_command_reports_drift(helper, monkeypatch, capsys, tmp_path):
    targets = tmp_path / "targets.json"
    targets.write_text(json.dumps([{"name": "curl", "version": "8.5.0-2ubuntu10.15", "from": "8.5.0-2ubuntu10.16",
                                    "snapshot": "20251001T062640Z", "auto": False}]))
    dpkg = "curl\t8.5.0-2ubuntu10.17\tii \n"

    def fake_run(cmd, ok=(0,), timeout=None):
        if cmd[:2] == ["dpkg", "--print-architecture"]:
            return 0, "amd64\n", ""
        if cmd[0] == "dpkg-query":
            return 0, dpkg, ""
        raise AssertionError(cmd)

    monkeypatch.setattr(helper, "run", fake_run)
    monkeypatch.setattr(helper, "os_release", lambda: {"VERSION_CODENAME": "noble"})
    state = tmp_path / "state.json"
    assert helper.main(["rollback-plan", "--targets", str(targets), "--state", str(state)]) == 2
    assert "drifted since the patch" in capsys.readouterr().err and not state.exists()
    assert helper.main(["rollback-plan", "--targets", str(targets), "--state", str(state),
                        "--allow-drift", "yes"]) == 0
