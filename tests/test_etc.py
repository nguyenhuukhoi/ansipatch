"""2.6 #7: /etc compare (etc-diff) and restore (etc-restore): archives are untrusted, read in process."""
import io
import json
import os
import sys
import tarfile
import time

import pytest
from fastapi.testclient import TestClient

from app import etcdiff
from app.auth import hash_password
from app.checkpoints import archive_relpath
from app.etcdiff import (ArchiveError, build_restore_archive, check_restore_files, compare_archives,
                         safe_member_name)
from app.main import create_app, open_db
from app.runner import EventHub, JobContext, JobRunner
from conftest import CHANGED, CHECKPOINT_MARKER, ROOT, make_patch_job

HDR = {"X-Requested-With": "ansipatch"}
NOW = 1764000000


def make_tar(path, members):
    """members: [(name, kind, data_or_target, mode, uid)] kind = file|dir|symlink|hardlink."""
    with tarfile.open(str(path), "w:gz") as tf:
        for name, kind, data, mode, uid in members:
            info = tarfile.TarInfo(name)
            info.mode, info.uid, info.gid, info.mtime = mode, uid, 0, NOW
            info.uname, info.gname = ("root" if uid == 0 else f"u{uid}"), "root"
            if kind == "file":
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
            elif kind == "dir":
                info.type = tarfile.DIRTYPE
                tf.addfile(info)
            else:
                info.type = tarfile.SYMTYPE if kind == "symlink" else tarfile.LNKTYPE
                info.linkname = data
                tf.addfile(info)
    return path


OLD = [("etc", "dir", None, 0o755, 0), ("etc/hosts", "file", b"127.0.0.1 localhost\n", 0o644, 0),
       ("etc/removed.conf", "file", b"gone=1\n", 0o644, 0), ("etc/mode.conf", "file", b"x\n", 0o644, 0),
       ("etc/owner.conf", "file", b"y\n", 0o640, 0), ("etc/resolv.conf", "symlink", "../run/a", 0o777, 0),
       ("etc/same.conf", "file", b"same\n", 0o644, 0), ("etc/bin.dat", "file", b"\x00\x01", 0o644, 0),
       ("etc/shadow", "file", b"root:*:1::::::\n", 0o640, 0)]
NEW = [("etc", "dir", None, 0o755, 0), ("etc/hosts", "file", b"127.0.0.1 localhost\n192.0.2.9 new\n", 0o644, 0),
       ("etc/added.conf", "file", b"new=1\n", 0o644, 0), ("etc/mode.conf", "file", b"x\n", 0o600, 0),
       ("etc/owner.conf", "file", b"y\n", 0o640, 1000), ("etc/resolv.conf", "symlink", "../run/b", 0o777, 0),
       ("etc/same.conf", "file", b"same\n", 0o644, 0), ("etc/bin.dat", "file", b"\x00\x02", 0o644, 0),
       ("etc/shadow", "file", b"root:*:1::::::\n", 0o640, 0),
       ("../evil", "file", b"x", 0o644, 0), ("/etc/abs", "file", b"x", 0o644, 0),
       ("etc/../var/x", "file", b"x", 0o644, 0), ("var/x", "file", b"x", 0o644, 0)]


def test_safe_member_name():
    assert safe_member_name("etc/hosts") == "etc/hosts" and safe_member_name("./etc/ssh/") == "etc/ssh"
    assert safe_member_name("etc") == "etc"
    for bad in ("/etc/hosts", "../etc/x", "etc/../x", "etc//x", "var/lib/x", "etcx/y", "etc\\x", "etc/\x00",
                "", "etc/./x", "./../etc"):
        assert safe_member_name(bad) is None, bad


def test_compare_archives(tmp_path):
    old, new = make_tar(tmp_path / "old.tgz", OLD), make_tar(tmp_path / "new.tgz", NEW)
    r = compare_archives(old, new)
    by = {e["path"]: e for e in r["entries"]}
    assert "etc" not in by  # directories are skipped
    assert by["etc/hosts"]["status"] == "modified" and by["etc/hosts"]["changes"] == ["content"]
    assert by["etc/added.conf"]["status"] == "added" and not by["etc/added.conf"]["restorable"]
    assert by["etc/removed.conf"]["status"] == "removed" and by["etc/removed.conf"]["restorable"]
    assert by["etc/mode.conf"]["changes"] == ["mode"] and by["etc/mode.conf"]["mode_new"] == "0600"
    assert by["etc/owner.conf"]["changes"] == ["owner"] and by["etc/owner.conf"]["owner_new"] == "u1000:root"
    rl = by["etc/resolv.conf"]
    assert rl["type"] == "symlink" and rl["changes"] == ["target"] and rl["target_new"] == "../run/b"
    assert not rl["restorable"]
    assert by["etc/same.conf"]["status"] == "same"
    assert r["summary"] == {"added": 1, "removed": 1, "modified": 5, "same": 2}
    assert set(r["rejected"]) == {"../evil ('..' in the path)", "/etc/abs (absolute path)",
                                  "etc/../var/x ('..' in the path)", "var/x (outside etc/)"}
    assert not any(p.startswith(("var", "..", "/")) for p in by)
    diff = r["diffs"]["etc/hosts"]
    assert "+192.0.2.9 new" in diff and diff.startswith("--- checkpoint/etc/hosts")
    assert "etc/removed.conf" in r["diffs"] and "-gone=1" in r["diffs"]["etc/removed.conf"]
    assert by["etc/bin.dat"]["changes"] == ["content"] and not by["etc/bin.dat"]["diff"]  # binary: no diff
    assert "etc/bin.dat" not in r["diffs"]


def test_compare_limits(tmp_path, monkeypatch):
    big = b"line\n" * 60000  # 300 KB: over MAX_TEXT_BYTES, status only
    old = make_tar(tmp_path / "o.tgz", [("etc/big", "file", big, 0o644, 0), ("etc/a", "file", b"1\n", 0o644, 0),
                                        ("etc/b", "file", b"1\n", 0o644, 0)])
    new = make_tar(tmp_path / "n.tgz", [("etc/big", "file", big + b"x\n", 0o644, 0), ("etc/a", "file", b"2\n", 0o644, 0),
                                        ("etc/b", "file", b"2\n", 0o644, 0)])
    monkeypatch.setattr(etcdiff, "MAX_DIFF_TOTAL", 60)
    r = compare_archives(old, new)
    by = {e["path"]: e for e in r["entries"]}
    assert by["etc/big"]["changes"] == ["content"] and not by["etc/big"]["diff"]
    assert by["etc/a"]["diff"] and not by["etc/b"]["diff"] and r["diff_truncated"]  # 2 MB total cap
    monkeypatch.setattr(etcdiff, "MAX_ENTRIES", 2)
    assert compare_archives(old, new)["truncated"] is True
    monkeypatch.setattr(etcdiff, "MAX_TOTAL_BYTES", 1000)
    with pytest.raises(ArchiveError, match="expands beyond"):
        compare_archives(old, new)
    monkeypatch.setattr(etcdiff, "MAX_ARCHIVE_BYTES", 10)
    with pytest.raises(ArchiveError, match="too large"):
        compare_archives(old, new)
    (tmp_path / "junk.tgz").write_bytes(b"not a tar")
    monkeypatch.setattr(etcdiff, "MAX_ARCHIVE_BYTES", 1000)
    with pytest.raises(ArchiveError, match="not a tar.gz"):
        compare_archives(tmp_path / "junk.tgz", new)


def test_restore_archive_only_takes_regular_files(tmp_path):
    cp = make_tar(tmp_path / "cp.tgz", OLD + [("etc/hard", "hardlink", "etc/hosts", 0o644, 0)])
    files, problems = check_restore_files(cp, ["etc/hosts", "./etc/shadow", "etc/hosts"])
    assert files == ["etc/hosts", "etc/shadow"] and problems == []
    _, problems = check_restore_files(cp, ["etc/resolv.conf", "etc/hard", "etc/nope", "../etc/x", "etc"])
    assert len(problems) == 2 and "../etc/x" in problems[0]  # bad names are reported before reading
    _, problems = check_restore_files(cp, ["etc/resolv.conf", "etc/hard", "etc/nope"])
    assert [p.split(":")[0] for p in problems] == ["etc/resolv.conf", "etc/hard", "etc/nope"]
    with pytest.raises(ArchiveError):
        build_restore_archive(cp, ["etc/resolv.conf"], tmp_path / "r.tgz")
    written = build_restore_archive(cp, ["etc/shadow", "etc/hosts"], tmp_path / "r.tgz")
    assert sorted(written) == ["etc/hosts", "etc/shadow"]
    with tarfile.open(str(tmp_path / "r.tgz")) as tf:
        shadow = tf.getmember("etc/shadow")
        assert (shadow.mode, shadow.uid, shadow.mtime, shadow.isreg()) == (0o640, 0, NOW, True)
        assert tf.extractfile(shadow).read() == b"root:*:1::::::\n"
        assert len(tf.getmembers()) == 2


# ----------------------------------------------------------------------------- helper etc-restore
def test_helper_etc_restore(helper, tmp_path, capsys):
    root = tmp_path / "root"
    (root / "etc" / "ssh").mkdir(parents=True)
    (root / "etc" / "hosts").write_bytes(b"changed\n")
    (root / "etc" / "added-later.conf").write_text("keep me\n")  # never deleted
    outside = tmp_path / "outside.txt"
    outside.write_text("must not change\n")
    can_link = hasattr(os, "symlink")
    try:
        os.symlink(str(outside), str(root / "etc" / "resolv.conf"))
    except (OSError, NotImplementedError):
        can_link = False
    archive = make_tar(tmp_path / "restore.tgz", [
        ("etc/hosts", "file", b"127.0.0.1 localhost\n", 0o644, 0),
        ("etc/ssh/sshd_config", "file", b"PermitRootLogin no\n", 0o600, 0),
        ("etc/resolv.conf", "file", b"nameserver 192.0.2.53\n", 0o644, 0),
        ("etc/new.d/x.conf", "file", b"x\n", 0o644, 0)])
    backup = tmp_path / "backups" / "etc-restore-7.tar.gz"
    assert helper.main(["etc-restore", "--archive", str(archive), "--backup", str(backup), "--root", str(root)]) == 0
    from app.runner import parse_marker

    marker = parse_marker(capsys.readouterr().out)
    assert marker["kind"] == "etc-restore" and marker["backup"] == str(backup)
    assert marker["restored"] == ["etc/hosts", "etc/ssh/sshd_config", "etc/resolv.conf", "etc/new.d/x.conf"]
    assert (root / "etc" / "hosts").read_text() == "127.0.0.1 localhost\n"
    assert (root / "etc" / "added-later.conf").read_text() == "keep me\n"
    assert int((root / "etc" / "hosts").stat().st_mtime) == NOW
    assert outside.read_text() == "must not change\n"  # the symlink was replaced, not followed
    if can_link:
        assert not os.path.islink(root / "etc" / "resolv.conf")
    with tarfile.open(str(backup)) as tf:
        names = tf.getnames()
        assert "etc/hosts" in names and "etc/ssh/sshd_config" not in names  # only files that existed
        assert tf.extractfile("etc/hosts").read() == b"changed\n"
    assert not [p for p in (root / "etc").rglob(".ansipatch-restore-*")]  # no temp file left


@pytest.mark.parametrize("member,error", [
    (("../etc/x", "file", b"x", 0o644, 0), "outside etc/"),
    (("/etc/passwd", "file", b"x", 0o644, 0), "outside etc/"),
    (("var/x", "file", b"x", 0o644, 0), "outside etc/"),
    (("etc/link", "symlink", "/etc/shadow", 0o777, 0), "not a regular file"),
    (("etc/hard", "hardlink", "etc/hosts", 0o644, 0), "not a regular file"),
])
def test_helper_etc_restore_refuses_bad_members(helper, tmp_path, capsys, member, error):
    root = tmp_path / "root"
    (root / "etc").mkdir(parents=True)
    archive = make_tar(tmp_path / "bad.tgz", [("etc/hosts", "file", b"h\n", 0o644, 0), member])
    backup = tmp_path / "b.tgz"
    assert helper.main(["etc-restore", "--archive", str(archive), "--backup", str(backup), "--root", str(root)]) == 2
    assert error in capsys.readouterr().err
    assert not (root / "etc" / "hosts").exists() and not backup.exists()  # nothing written at all


def test_helper_etc_restore_refuses_symlinked_directories(helper, tmp_path, capsys):
    root = tmp_path / "root"
    (root / "etc").mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    try:
        os.symlink(str(elsewhere), str(root / "etc" / "ssh"), target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links not available")
    archive = make_tar(tmp_path / "r.tgz", [("etc/ssh/sshd_config", "file", b"x\n", 0o600, 0)])
    assert helper.main(["etc-restore", "--archive", str(archive), "--backup", str(tmp_path / "b.tgz"),
                        "--root", str(root)]) == 2
    assert "symbolic link" in capsys.readouterr().err and not list(elsewhere.iterdir())


# ----------------------------------------------------------------------------- runner + API
@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "ansible_runner", None)
    db = open_db(tmp_path)
    db.create_user("admin", hash_password("pw-123456"), must_change=False)
    db.close()
    with TestClient(create_app(tmp_path)) as c:
        assert c.post("/api/login", json={"username": "admin", "password": "pw-123456"}).status_code == 200
        yield c


def _seed(client, tmp_path):
    db = client.app.state.db
    job_id, ids = make_patch_job(db, [{"name": "web1", "changed": CHANGED, "checkpoint": CHECKPOINT_MARKER}])
    rel = archive_relpath(job_id, "web1")
    (tmp_path / rel).parent.mkdir(parents=True)
    make_tar(tmp_path / rel, OLD)
    db.execute("UPDATE checkpoints SET etc_archive_path = ?, etc_archive_size = 1 WHERE job_id = ?", (rel, job_id))
    return db.list_checkpoints(job_id)[0], ids["web1"]


def _wait(client, job_id):
    for _ in range(200):
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] not in ("queued", "running"):
            return job
        time.sleep(0.02)
    raise AssertionError(job["status"])


def test_etc_api_validation(client, tmp_path):
    cp, host_id = _seed(client, tmp_path)
    assert client.post("/api/checkpoints/999/etc-diff", headers=HDR).status_code == 404
    r = client.post(f"/api/checkpoints/{cp['id']}/etc-restore", json={"files": []}, headers=HDR)
    assert r.status_code == 422
    assert client.post(f"/api/checkpoints/{cp['id']}/etc-restore", json={"files": ["../etc/passwd"]},
                       headers=HDR).status_code == 422
    assert client.post(f"/api/checkpoints/{cp['id']}/etc-restore", json={"files": ["etc/x"] * 2001},
                       headers=HDR).status_code == 422
    r = client.post(f"/api/checkpoints/{cp['id']}/etc-restore", json={"files": ["etc/resolv.conf"]}, headers=HDR)
    assert r.status_code == 400 and "not a regular file" in r.json()["detail"]
    # a queued/running job on the host -> 409
    db = client.app.state.db
    busy = db.create_job("scan", {"hosts": [host_id]}, [db.get_host(host_id)])
    r = client.post(f"/api/checkpoints/{cp['id']}/etc-diff", headers=HDR)
    assert r.status_code == 409 and f"job #{busy}" in r.json()["detail"]
    db.finish_job(busy, "success", {})
    db.execute("UPDATE jobs SET status = 'success' WHERE id = ?", (busy,))
    r = client.post(f"/api/checkpoints/{cp['id']}/etc-restore", json={"files": ["etc/hosts", "etc/shadow"],
                                                                       "name": "put hosts back"}, headers=HDR)
    assert r.status_code == 201
    job = _wait(client, r.json()["id"])
    assert job["kind"] == "etc-restore" and job["name"] == "put hosts back" and job["source_job_id"] == cp["job_id"]
    assert job["params"] == {"checkpoint_id": cp["id"], "hosts": [host_id], "files": ["etc/hosts", "etc/shadow"]}
    assert job["source_job"]["id"] == cp["job_id"]
    db.execute("UPDATE checkpoints SET etc_archive_path = NULL")
    assert client.post(f"/api/checkpoints/{cp['id']}/etc-diff", headers=HDR).status_code == 404
    db.delete_host(host_id)
    assert client.post(f"/api/checkpoints/{cp['id']}/etc-diff", headers=HDR).status_code == 404


def test_etc_diff_job_compares_in_the_runner(client, tmp_path):
    cp, host_id = _seed(client, tmp_path)
    r = client.post(f"/api/checkpoints/{cp['id']}/etc-diff", headers=HDR)
    assert r.status_code == 201
    job_id = r.json()["id"]
    assert _wait(client, job_id)["name"] == f"Compare /etc (checkpoint {cp['id']}) · web1"
    # replay what etc.yml does: the live archive is fetched, then the helper reports
    db = client.app.state.db
    db.execute("UPDATE jobs SET status = 'running' WHERE id = ?", (job_id,))
    db.update_job_host(job_id, "web1", status="running")
    runner = JobRunner(db, tmp_path, ROOT / "ansible", EventHub())
    ctx = JobContext(runner, db.get_job(job_id), db.job_inventory_hosts(job_id))
    live = tmp_path / "jobs" / str(job_id) / "web1" / "etc-live.tar.gz"
    live.parent.mkdir(parents=True, exist_ok=True)
    make_tar(live, NEW)
    ctx.on_event({"event": "runner_on_ok", "stdout": "ok: [web1]", "event_data": {
        "host": "web1", "task": "Report the live /etc archive",
        "res": {"stdout": "ANSIPATCH_RESULT " + json.dumps({"kind": "etc-diff", "archive_bytes": 9})}}})
    runner._finalize(job_id, ctx, {"runner_status": "successful", "rc": 0})
    assert not live.exists()  # deleted after the compare
    job = client.get(f"/api/jobs/{job_id}").json()
    res = job["hosts"][0]["result"]
    assert job["status"] == "success" and res["kind"] == "etc-diff" and res["checkpoint_id"] == cp["id"]
    assert res["summary"]["modified"] == 5 and "diffs" not in res  # diffs one file at a time
    r = client.get(f"/api/jobs/{job_id}/etc-diff/etc/hosts")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain") and "+192.0.2.9" in r.text
    assert client.get(f"/api/jobs/{job_id}/etc-diff/etc/bin.dat").status_code == 404
    assert client.get(f"/api/jobs/{cp['job_id']}/etc-diff/etc/hosts").status_code == 404  # not an etc-diff job


def test_etc_restore_marker_and_build_extravars(db, tmp_path):
    from app.runner import build_extravars, normalize_etc_restore

    out = normalize_etc_restore({"restored": ["etc/hosts", 5, "etc/x"], "backup": "/var/backups/a.tgz",
                                 "warnings": ["w"] * 60})
    assert out["restored"] == ["etc/hosts", "etc/x"] and len(out["warnings"]) == 50
    ev = build_extravars({"id": 4, "kind": "etc-restore", "params": {}}, {"apt_lock_timeout": 300},
                         job_dir=str(tmp_path))
    assert ev["etc_mode"] == "restore" and ev["etc_restore_archive"].endswith("restore.tar.gz")
    ev = build_extravars({"id": 4, "kind": "etc-diff", "params": {}}, {"apt_lock_timeout": 300}, job_dir="/d/jobs/4")
    assert ev["etc_mode"] == "diff" and ev["etc_fetch_dir"] == "/d/jobs/4"


def test_etc_playbook():
    yaml = pytest.importorskip("yaml")
    play = yaml.safe_load((ROOT / "ansible" / "etc.yml").read_text(encoding="utf-8"))[0]
    block = play["tasks"][0]
    by = {t["name"]: t for t in block["block"]}
    fetch = by["Fetch the live /etc archive to the AnsiPatch server"]["ansible.builtin.fetch"]
    assert fetch["dest"] == "{{ etc_fetch_dir }}/{{ inventory_hostname }}/etc-live.tar.gz"
    restore = by["Restore the selected /etc files (backup first)"]["ansible.builtin.command"]["argv"]
    assert "etc-restore" in restore and "--backup" in restore
    assert play["vars"]["ansipatch_etc_backup"].startswith("/var/backups/ansipatch/etc-restore-")
    assert block["always"][0]["ansible.builtin.file"]["state"] == "absent"
    assert "rm " not in (ROOT / "ansible" / "etc.yml").read_text()  # never deletes files on the host


# ----------------------------------------------------------------------------- SELinux labels (F-11)
def test_selinux_relabel_runs_restorecon_per_file(helper, tmp_path):
    enforce = tmp_path / "enforce"
    calls = []

    def fake_run(cmd, ok=(0,), timeout=None):
        calls.append(cmd)
        if cmd[-1].endswith("broken"):
            raise helper.HelperError("restorecon: lstat failed")
        return 0, "", ""

    files = ["/etc/shadow", "/etc/ssh/sshd_config", "/etc/broken"]
    # SELinux disabled (no /sys/fs/selinux/enforce): nothing runs
    assert helper.selinux_relabel(files, fake_run, str(enforce), which=lambda n: "/usr/sbin/restorecon") == []
    assert calls == []
    enforce.write_text("1")
    warnings = helper.selinux_relabel(files, fake_run, str(enforce), which=lambda n: "/usr/sbin/restorecon")
    assert calls == [["/usr/sbin/restorecon", "-F", "/etc/shadow"], ["/usr/sbin/restorecon", "-F", "/etc/ssh/sshd_config"],
                     ["/usr/sbin/restorecon", "-F", "/etc/broken"]]
    assert warnings == ["restorecon -F /etc/broken failed: restorecon: lstat failed"]
    no_tool = helper.selinux_relabel(files, fake_run, str(enforce), which=lambda n: None)
    assert len(no_tool) == 1 and "restorecon was not found" in no_tool[0]


def test_etc_restore_relabels_the_written_files(helper, tmp_path, capsys, monkeypatch):
    root = tmp_path / "root"
    (root / "etc").mkdir(parents=True)
    (root / "etc" / "shadow").write_bytes(b"old\n")
    archive = make_tar(tmp_path / "restore.tgz", [("etc/shadow", "file", b"root:*:1::::::\n", 0o640, 0),
                                                  ("etc/hosts", "file", b"127.0.0.1 localhost\n", 0o644, 0)])
    enforce = tmp_path / "enforce"
    enforce.write_text("1")
    calls = []
    monkeypatch.setattr(helper, "SELINUX_ENFORCE", str(enforce))
    monkeypatch.setattr(helper.shutil, "which", lambda name: "/usr/sbin/restorecon" if name == "restorecon" else None)
    monkeypatch.setattr(helper, "run", lambda cmd, ok=(0,), timeout=None: calls.append(cmd) or (0, "", ""))
    assert helper.main(["etc-restore", "--archive", str(archive), "--backup", str(tmp_path / "b.tgz"),
                        "--root", str(root)]) == 0
    assert calls == [["/usr/sbin/restorecon", "-F", os.path.join(str(root), "etc", "shadow")],
                     ["/usr/sbin/restorecon", "-F", os.path.join(str(root), "etc", "hosts")]]


# --------------------------------------------------------------------------- 2.7 review F-19 / UI test B-7
SYSTEMD_NAME = "etc/systemd/system/dev-virtio\x2dports-org.qemu.guest_agent.0.device.wants/qemu-guest-agent.service"


def test_backslash_names_are_compared_and_restorable(tmp_path, helper):
    """B-7: systemd escapes '-' as \x2d; such a file is an ordinary /etc file."""
    old = make_tar(tmp_path / "old.tgz", [(SYSTEMD_NAME, "file", b"a\n", 0o644, 0)])
    new = make_tar(tmp_path / "new.tgz", [(SYSTEMD_NAME, "file", b"b\n", 0o644, 0)])
    r = compare_archives(old, new)
    assert r["rejected"] == [] and r["entries"][0]["path"] == SYSTEMD_NAME
    assert r["entries"][0]["restorable"] and r["entries"][0]["diff"]
    assert check_restore_files(old, [SYSTEMD_NAME]) == ([SYSTEMD_NAME], [])
    assert helper.etc_member_name(SYSTEMD_NAME) == SYSTEMD_NAME


def test_rejected_members_say_why_and_are_listed_once(tmp_path):
    bad = [("etc/ok", "file", b"x", 0o644, 0), ("var/x", "file", b"x", 0o644, 0), ("etc", "file", b"x", 0o644, 0),
           ("etc/" + "a" * 4100, "file", b"x", 0o644, 0)]
    old, new = make_tar(tmp_path / "o.tgz", bad), make_tar(tmp_path / "n.tgz", bad)
    r = compare_archives(old, new)
    assert r["rejected"] == ["var/x (outside etc/)", "etc (not a file under etc/)",
                             "etc/" + "a" * 296 + " (name longer than 4096 characters)"]
    from app.models import EtcRestoreIn
    with pytest.raises(ValueError, match="invalid path 'var/x': outside etc/"):
        EtcRestoreIn(files=["var/x"])
    assert EtcRestoreIn(files=[SYSTEMD_NAME]).files == [SYSTEMD_NAME]
    assert "'var/x': outside etc/" in check_restore_files(old, ["var/x"])[1][0]


def test_rejected_member_bytes_count_towards_the_limit(tmp_path, monkeypatch):
    """F-19: a member refused by name used to be skipped before the byte count."""
    monkeypatch.setattr(etcdiff, "MAX_TOTAL_BYTES", 20_000)
    archive = make_tar(tmp_path / "bomb.tgz", [("var/bomb", "file", b"\0" * 100_000, 0o644, 0)])
    with pytest.raises(ArchiveError, match="expands beyond 20000 bytes"):
        etcdiff.read_archive(archive)


def test_pax_header_bytes_count_towards_the_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(etcdiff, "MAX_TOTAL_BYTES", 20_000)
    path = tmp_path / "pax.tgz"
    with tarfile.open(str(path), "w:gz", format=tarfile.PAX_FORMAT) as tf:
        info = tarfile.TarInfo("etc/x")
        info.pax_headers = {"comment": "y" * 100_000}
        tf.addfile(info, io.BytesIO(b""))
    with pytest.raises(ArchiveError, match="expands beyond"):
        etcdiff.read_archive(path)


def test_every_member_header_counts_towards_max_entries(tmp_path, monkeypatch):
    monkeypatch.setattr(etcdiff, "MAX_ENTRIES", 5)
    members = [(f"etc/d{i}", "dir", None, 0o755, 0) for i in range(8)] + [("etc/f", "file", b"x", 0o644, 0)]
    r = etcdiff.read_archive(make_tar(tmp_path / "many.tgz", members))
    assert r["truncated"] is True and r["entries"] == {}


def test_not_a_gzip_archive_is_an_archive_error(tmp_path):
    path = tmp_path / "plain.tgz"
    path.write_bytes(b"this is not gzip" * 100)
    with pytest.raises(ArchiveError):
        etcdiff.read_archive(path)


# --------------------------------------------------------------------------- 2.7 review F-26 restore preflight
def _restore(helper, tmp_path, root, members):
    archive = make_tar(tmp_path / "r.tgz", members)
    backup = tmp_path / "backup" / "b.tgz"
    rc = helper.main(["etc-restore", "--archive", str(archive), "--backup", str(backup), "--root", str(root)])
    return rc, backup


def test_restore_checks_every_destination_before_writing(helper, tmp_path, capsys):
    root = tmp_path / "root"
    (root / "etc" / "ssh").mkdir(parents=True)
    (root / "etc" / "hosts").write_bytes(b"live\n")
    (root / "etc" / "ssh" / "sshd_config").mkdir()  # a directory where the 2nd file goes
    rc, backup = _restore(helper, tmp_path, root, [("etc/hosts", "file", b"old\n", 0o644, 0),
                                                   ("etc/ssh/sshd_config", "file", b"x\n", 0o600, 0)])
    assert rc == 2 and "a directory exists where the file goes" in capsys.readouterr().err
    assert (root / "etc" / "hosts").read_bytes() == b"live\n" and not backup.exists()  # the 1st file untouched


def test_restore_refuses_a_symlinked_parent_of_a_later_file(helper, tmp_path, capsys):
    root = tmp_path / "root"
    (root / "etc").mkdir(parents=True)
    (root / "etc" / "hosts").write_bytes(b"live\n")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    try:
        os.symlink(str(elsewhere), str(root / "etc" / "ssh"), target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links not available")
    rc, backup = _restore(helper, tmp_path, root, [("etc/hosts", "file", b"old\n", 0o644, 0),
                                                   ("etc/ssh/sshd_config", "file", b"x\n", 0o600, 0)])
    assert rc == 2 and "symbolic link" in capsys.readouterr().err
    assert (root / "etc" / "hosts").read_bytes() == b"live\n" and not list(elsewhere.iterdir()) and not backup.exists()


def test_restore_failing_part_way_reports_what_was_written(helper, tmp_path, capsys, monkeypatch):
    from app.runner import normalize_etc_restore, parse_marker

    root = tmp_path / "root"
    (root / "etc").mkdir(parents=True)
    real_replace = os.replace
    calls = []

    def replace(src, dst):
        calls.append(dst)
        if len(calls) == 2:
            raise OSError(28, "No space left on device")
        return real_replace(src, dst)

    monkeypatch.setattr(helper.os, "replace", replace)
    rc, backup = _restore(helper, tmp_path, root, [("etc/a.conf", "file", b"a\n", 0o644, 0),
                                                   ("etc/b.conf", "file", b"b\n", 0o644, 0),
                                                   ("etc/c.conf", "file", b"c\n", 0o644, 0)])
    out = capsys.readouterr()
    assert rc == 2 and "restore stopped at etc/b.conf" in out.err and "1 file(s) written before it, 1 not written" in out.err
    marker = normalize_etc_restore(parse_marker(out.out))
    assert marker["restored"] == ["etc/a.conf"] and "No space left" in marker["failed"]["etc/b.conf"]
    assert (root / "etc" / "a.conf").read_bytes() == b"a\n" and not (root / "etc" / "c.conf").exists()
    assert not [p for p in (root / "etc").iterdir() if p.name.startswith(".ansipatch-restore-")]  # temp removed


def test_runner_records_a_partial_restore(db, tmp_path):
    host_id = __import__("conftest").add_host(db, "h1")
    job_id = db.create_job("etc-restore", {"checkpoint_id": 1, "hosts": [host_id], "files": ["etc/a", "etc/b"]},
                           [db.get_host(host_id)])
    db.mark_job_running(job_id)
    runner = JobRunner(db, tmp_path, ROOT / "ansible", EventHub())
    ctx = JobContext(runner, db.get_job(job_id), db.job_inventory_hosts(job_id))
    marker = {"kind": "etc-restore", "restored": ["etc/a"], "failed": {"etc/b": "disk full"},
              "backup": "/var/backups/ansipatch/etc-restore-1.tar.gz", "warnings": []}
    ctx.on_event({"event": "runner_on_failed", "stdout": "fatal: [h1]: FAILED!", "event_data": {
        "host": "h1", "task": "Restore the selected /etc files (backup first)",
        "res": {"rc": 2, "stdout": "ANSIPATCH_RESULT " + json.dumps(marker),
                "stderr": "ansipatch helper error: restore stopped at etc/b: disk full"}}})
    row = db.job_hosts(job_id)[0]
    assert row["status"] == "failed" and "restore stopped at etc/b" in row["error"]
    assert row["result"]["restored"] == ["etc/a"] and row["result"]["failed"] == {"etc/b": "disk full"}
    log = [e["stdout"] for e in db.list_events(job_id)]
    assert any("NOT restored: etc/b: disk full" in line for line in log)
