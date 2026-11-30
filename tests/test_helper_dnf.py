"""2.6 #5: dnf rollback in the remote helper (rollback-plan / rollback-check --pkg-mgr dnf)."""
import json

import pytest

# dnf 4 (AlmaLinux 8), `dnf -q --refresh --assumeno downgrade curl-7.61.1-34.el8_10.18.x86_64 ...`
DNF_OK = """\
================================================================================
 Package           Architecture  Version                    Repository     Size
================================================================================
Downgrading:
 curl              x86_64        7.61.1-34.el8_10.18        baseos        352 k
 libcurl           x86_64        7.61.1-34.el8_10.18        baseos        304 k
Installing dependencies:
 libnghttp2-devel-with-a-really-long-name
                   x86_64        1.33.0-6.el8_10.1          appstream      58 k

Transaction Summary
================================================================================
Install    1 Package
Downgrade  2 Packages

Total download size: 714 k
"""
DNF_ABORTED_ERR = "Operation aborted.\n"
DNF_REMOVALS = """\
Downgrading:
 openssl-libs      x86_64        1:3.0.7-24.el9             baseos        2.1 M
Removing dependent packages:
 openssh-server    x86_64        8.7p1-38.el9               @baseos       1.0 M

Transaction Summary
"""
DNF_NOT_AVAILABLE_ERR = ("No match for argument: openssl-libs-1:3.0.7-24.el9.x86_64\n"
                         "Error: No packages marked for downgrade.\n")
DNF_DNF5_NOT_AVAILABLE = "Failed to resolve the transaction:\nNo package curl-7.61.1-34.el8_10.2.x86_64 available.\n"


def test_dnf_spec_and_kernel_names(helper):
    assert helper.dnf_spec("curl.x86_64", "7.61.1-34.el8_10.18") == "curl-7.61.1-34.el8_10.18.x86_64"
    assert helper.dnf_spec("openssl-libs.x86_64", "1:3.0.7-24.el9") == "openssl-libs-1:3.0.7-24.el9.x86_64"
    assert helper.dnf_spec("python3.12", "3.12.1-4.el9") == "python3.12-3.12.1-4.el9"  # no known arch suffix
    assert helper.rpm_split_arch("glibc.i686") == ("glibc", "i686")
    for name in ("kernel.x86_64", "kernel-core.x86_64", "kernel-modules-extra.x86_64", "kmod-kvdo.x86_64"):
        assert helper.is_kernel_package(name), name
    for name in ("kmod.x86_64", "kernelshark.x86_64", "curl.x86_64", "linux-libc-dev"):
        assert not helper.is_kernel_package(name), name


def test_parse_dnf_transaction(helper):
    table = helper.parse_dnf_transaction(DNF_OK)
    assert table == {"downgrade": ["curl.x86_64 7.61.1-34.el8_10.18", "libcurl.x86_64 7.61.1-34.el8_10.18"],
                     "install": ["libnghttp2-devel-with-a-really-long-name.x86_64 1.33.0-6.el8_10.1"]}
    assert helper.parse_dnf_transaction(DNF_REMOVALS)["remove"] == ["openssh-server.x86_64 8.7p1-38.el9"]
    assert helper.parse_dnf_transaction("Dependencies resolved.\nNothing to do.\nComplete!\n") == {}
    assert helper.dnf_missing(DNF_NOT_AVAILABLE_ERR) == ["openssl-libs-1:3.0.7-24.el9.x86_64"]
    assert helper.dnf_missing(DNF_DNF5_NOT_AVAILABLE) == ["curl-7.61.1-34.el8_10.2.x86_64"]


RPM_QA = ("curl.x86_64\t7.61.1-34.el8_10.21\nlibcurl.x86_64\t7.61.1-34.el8_10.21\n"
          "kernel-core.x86_64\t4.18.0-553.el8_10\nkernel-core.x86_64\t4.18.0-553.5.1.el8_10\n"
          "jq.x86_64\t1.6-9.el8_10\n")


def _plan(helper, monkeypatch, tmp_path, targets):
    path = tmp_path / "targets.json"
    path.write_text(json.dumps(targets))
    state = tmp_path / "state.json"
    monkeypatch.setattr(helper, "run", lambda cmd, ok=(0,), timeout=None: (0, RPM_QA, "") if cmd[0] == "rpm" else (_ for _ in ()).throw(AssertionError(cmd)))
    assert helper.main(["rollback-plan", "--pkg-mgr", "dnf", "--targets", str(path), "--state", str(state)]) == 0
    return state


def test_rollback_plan_dnf(helper, monkeypatch, capsys, tmp_path):
    state = _plan(helper, monkeypatch, tmp_path, [
        {"name": "curl.x86_64", "version": "7.61.1-34.el8_10.18", "snapshot": None, "auto": False},
        {"name": "libcurl.x86_64", "version": "7.61.1-34.el8_10.18", "snapshot": None},
        {"name": "jq.x86_64", "version": "1.6-9.el8_10", "snapshot": None},
        {"name": "kernel-core.x86_64", "version": "4.18.0-553.el8_10", "snapshot": None},
        {"name": "NetworkManager.x86_64", "version": "1:1.40.16-15.el8_10", "snapshot": None}])
    out = json.loads(capsys.readouterr().out)
    assert out["install"] == ["curl-7.61.1-34.el8_10.18.x86_64", "libcurl-7.61.1-34.el8_10.18.x86_64",
                              "NetworkManager-1:1.40.16-15.el8_10.x86_64"]
    assert out["already"] == 1 and out["snapshots"] == [] and out["sources"] == ""
    saved = json.loads(state.read_text())
    assert saved["pkg_mgr"] == "dnf" and saved["installed"]["curl.x86_64"] == ["7.61.1-34.el8_10.21"]
    by = {a["name"]: a for a in saved["actions"]}
    assert by["curl.x86_64"]["reinstall"] is False and by["NetworkManager.x86_64"]["reinstall"] is True
    assert any("kernel packages are never rolled back: kernel-core.x86_64" in w for w in saved["warnings"])

    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps([{"name": "curl.x86_64;rm", "version": "1"}]))
    assert helper.main(["rollback-plan", "--pkg-mgr", "dnf", "--targets", str(bad), "--state", str(state)]) == 2
    assert "invalid rollback target" in capsys.readouterr().err


@pytest.mark.parametrize("case", ["ok", "not-available", "removals", "error"])
def test_rollback_check_dnf(helper, monkeypatch, capsys, tmp_path, case):
    state = _plan(helper, monkeypatch, tmp_path, [
        {"name": "curl.x86_64", "version": "7.61.1-34.el8_10.18", "snapshot": None},
        {"name": "libcurl.x86_64", "version": "7.61.1-34.el8_10.18", "snapshot": None},
        {"name": "NetworkManager.x86_64", "version": "1:1.40.16-15.el8_10", "snapshot": None}])
    capsys.readouterr()
    answers = {
        "ok": (1, DNF_OK, DNF_ABORTED_ERR),
        "not-available": (1, "", DNF_NOT_AVAILABLE_ERR),
        "removals": (1, DNF_REMOVALS, DNF_ABORTED_ERR),
        "error": (1, "", "Error:\n Problem: conflicting requests\n  - nothing provides libfoo needed by curl\n"),
    }
    calls = []

    def fake_run(cmd, ok=(0,), timeout=None):
        calls.append(cmd)
        return answers[case]

    monkeypatch.setattr(helper, "run", fake_run)
    rc = helper.main(["rollback-check", "--pkg-mgr", "dnf", "--state", str(state)])
    captured = capsys.readouterr()
    if case == "ok":
        assert rc == 0
        out = json.loads(captured.out)
        assert out["downgrade"] == ["curl-7.61.1-34.el8_10.18.x86_64", "libcurl-7.61.1-34.el8_10.18.x86_64"]
        assert out["reinstall"] == ["NetworkManager-1:1.40.16-15.el8_10.x86_64"] and out["count"] == 3
        assert calls[0][:4] == ["dnf", "--refresh", "--assumeno", "downgrade"] and "-q" not in calls[0]
        assert calls[1][3] == "install" and calls[1][4:] == out["reinstall"]
        assert any("dnf also installs or changes: libnghttp2-devel" in w
                   for w in json.loads(state.read_text())["warnings"])
    elif case == "not-available":
        assert rc == 2 and "openssl-libs-1:3.0.7-24.el9.x86_64 is not in the enabled repositories" in captured.err
        assert "vault" in captured.err
    elif case == "removals":
        assert rc == 2 and "would remove packages: openssh-server.x86_64 8.7p1-38.el9" in captured.err
    else:
        assert rc == 2 and "dnf cannot apply the rollback" in captured.err and "nothing provides libfoo" in captured.err


def test_report_dnf_rollback_diffs_the_rpm_database(helper, monkeypatch, capsys, tmp_path):
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"kind": "rollback", "pkg_mgr": "dnf", "warnings": [],
                                 "installed": {"curl.x86_64": ["7.61.1-34.el8_10.21"]},
                                 "actions": [{"name": "curl.x86_64", "version": "7.61.1-34.el8_10.18",
                                              "current": "7.61.1-34.el8_10.21", "snapshot": None}]}))
    monkeypatch.setattr(helper, "collect", lambda pkg_mgr, warnings: {"pkg_mgr": pkg_mgr, "updates": []})
    monkeypatch.setattr(helper, "installed", lambda pkg_mgr: {"curl.x86_64": ["7.61.1-34.el8_10.18"]})
    assert helper.main(["report", "--pkg-mgr", "dnf", "--kind", "rollback", "--state", str(state)]) == 0
    from app.runner import parse_marker

    marker = parse_marker(capsys.readouterr().out)
    assert marker["changed"] == [{"name": "curl.x86_64", "from": "7.61.1-34.el8_10.21", "to": "7.61.1-34.el8_10.18"}]
    assert marker["snapshots_used"] == {}  # dnf: no snapshot


# Measured on lab-alma8 (AlmaLinux 8.10, dnf 4.7, LANG=C) WITHOUT -q: -q printed only
# "Operation aborted." (no table: the removal guard saw nothing) and hid the "No package" line.
ALMA8_OK = """\
Last metadata expiration check: 0:00:34 ago on Wed Nov 25 10:34:41 2026.
Dependencies resolved.
================================================================================
 Package        Architecture  Version                       Repository     Size
================================================================================
Downgrading:
 curl           x86_64        7.61.1-34.el8_10.18           baseos        355 k
 libcurl        x86_64        7.61.1-34.el8_10.18           baseos        308 k

Transaction Summary
================================================================================
Downgrade  2 Packages

Total download size: 663 k
Operation aborted.
"""
ALMA8_NOT_AVAILABLE = ("No package curl-7.61.1-34.el8_10.99.x86_64 available.\n",
                       "Error: No packages marked for downgrade.\n")
ALMA8_INSTALL_MISSING = ("No match for argument: tmux-9.9-9.el8.x86_64\n",
                         "Error: Unable to find a match: tmux-9.9-9.el8.x86_64\n")


def test_parse_alma8_table_skips_the_header_row(helper):
    assert helper.parse_dnf_transaction(ALMA8_OK) == {
        "downgrade": ["curl.x86_64 7.61.1-34.el8_10.18", "libcurl.x86_64 7.61.1-34.el8_10.18"]}


def _state(tmp_path, actions):
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"kind": "rollback", "pkg_mgr": "dnf", "installed": {}, "warnings": [],
                                 "actions": actions}))
    return state


CURL = [{"name": "curl.x86_64", "version": "7.61.1-34.el8_10.18", "nevra": "curl-7.61.1-34.el8_10.18.x86_64",
         "reinstall": False},
        {"name": "libcurl.x86_64", "version": "7.61.1-34.el8_10.18", "nevra": "libcurl-7.61.1-34.el8_10.18.x86_64",
         "reinstall": False}]


def test_rollback_check_dnf_alma8_outputs(helper, monkeypatch, capsys, tmp_path):
    state = _state(tmp_path, CURL)
    monkeypatch.setattr(helper, "run", lambda cmd, ok=(0,), timeout=None: (1, ALMA8_OK, ""))
    assert helper.main(["rollback-check", "--pkg-mgr", "dnf", "--state", str(state)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["downgrade"] == ["curl-7.61.1-34.el8_10.18.x86_64", "libcurl-7.61.1-34.el8_10.18.x86_64"]
    assert out["extra"] == [] and json.loads(state.read_text())["warnings"] == []  # no removal, nothing extra

    missing = _state(tmp_path, [dict(CURL[0], version="7.61.1-34.el8_10.99", nevra="curl-7.61.1-34.el8_10.99.x86_64")])
    monkeypatch.setattr(helper, "run", lambda cmd, ok=(0,), timeout=None: (1, ALMA8_NOT_AVAILABLE[0], ALMA8_NOT_AVAILABLE[1]))
    assert helper.main(["rollback-check", "--pkg-mgr", "dnf", "--state", str(missing)]) == 2
    assert "curl-7.61.1-34.el8_10.99.x86_64 is not in the enabled repositories" in capsys.readouterr().err
    # only the -q style error line left: every spec of the call is named
    monkeypatch.setattr(helper, "run", lambda cmd, ok=(0,), timeout=None: (1, "", ALMA8_NOT_AVAILABLE[1]))
    assert helper.main(["rollback-check", "--pkg-mgr", "dnf", "--state", str(missing)]) == 2
    assert "curl-7.61.1-34.el8_10.99.x86_64 is not in the enabled repositories" in capsys.readouterr().err

    tmux = _state(tmp_path, [{"name": "tmux.x86_64", "version": "9.9-9.el8", "nevra": "tmux-9.9-9.el8.x86_64",
                              "reinstall": True}])
    calls = []

    def fake(cmd, ok=(0,), timeout=None):
        calls.append(cmd)
        return 1, ALMA8_INSTALL_MISSING[0], ALMA8_INSTALL_MISSING[1]

    monkeypatch.setattr(helper, "run", fake)
    assert helper.main(["rollback-check", "--pkg-mgr", "dnf", "--state", str(tmux)]) == 2
    err = capsys.readouterr().err
    assert "tmux-9.9-9.el8.x86_64 is not in the enabled repositories" in err and err.count("tmux-9.9-9.el8") == 1
    assert calls[0][:4] == ["dnf", "--refresh", "--assumeno", "install"]
