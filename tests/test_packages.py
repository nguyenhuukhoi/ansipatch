"""v2.2 package inventory + search: dump parsing, versions, per-host replace, migration, ingest, API."""
import json
import sys

import pytest
from fastapi.testclient import TestClient

from app.auth import hash_password
from app.db import DB
from app.main import create_app, open_db
from app.packages import (base_package_name, clean_query, compare_versions, like_pattern, max_version,
                          os_release, parse_package_dump, pending_by_release)
from app.runner import EventHub, JobContext, JobRunner, build_extravars, job_packages_dir
from conftest import ROOT, add_host

HDR = {"X-Requested-With": "ansipatch"}

APT_DUMP = "# ansipatch-packages 1 apt\n" + "\n".join([
    "curl\t8.5.0-2ubuntu10.15\tamd64\tii ",
    "libssl3t64:amd64\t3.0.13-0ubuntu3.4\tamd64\tii ",
    "libssl3t64:i386\t3.0.13-0ubuntu3.4\ti386\tii ",
    "oldpkg\t1.0\tamd64\trc ",        # removed, config files only
    "held\t2.0\tall\thi ",            # held but installed
    "bad name\t1\tamd64\tii ",
    "-evil\t1\tamd64\tii ",
    "short\t1",
]) + "\n"

DNF_DUMP = ("# ansipatch-packages 1 dnf\r\n"
            "kernel\t5.14.0-427.13.1.el9_4\tx86_64\r\n"
            "kernel\t5.14.0-362.8.1.el9_3\tx86_64\r\n"
            "openssl-libs\t1:3.0.7-27.el9\tx86_64\r\n"
            "openssl-libs\t1:3.0.7-27.el9\ti686\r\n"
            "gpg-pubkey\tabc-123\t(none)\r\n")


# ----------------------------------------------------------------------------- parsing
def test_parse_apt_dump():
    pkg_mgr, rows = parse_package_dump(APT_DUMP)
    assert pkg_mgr == "apt"
    assert rows == [
        {"name": "curl", "arch": "amd64", "version": "8.5.0-2ubuntu10.15"},
        {"name": "held", "arch": "all", "version": "2.0"},
        {"name": "libssl3t64", "arch": "amd64", "version": "3.0.13-0ubuntu3.4"},  # :arch stripped, kept apart
        {"name": "libssl3t64", "arch": "i386", "version": "3.0.13-0ubuntu3.4"},
    ]


def test_parse_dnf_dump_merges_install_only_packages():
    pkg_mgr, rows = parse_package_dump(DNF_DUMP)
    assert pkg_mgr == "dnf"
    assert rows == [
        {"name": "kernel", "arch": "x86_64", "version": "5.14.0-362.8.1.el9_3, 5.14.0-427.13.1.el9_4"},
        {"name": "openssl-libs", "arch": "i686", "version": "1:3.0.7-27.el9"},
        {"name": "openssl-libs", "arch": "x86_64", "version": "1:3.0.7-27.el9"},
    ]


@pytest.mark.parametrize("text", ["", "curl\t1\tamd64\tii\n", "# ansipatch-packages 1 zypper\nx\t1\tx\n",
                                  "# something else\n"])
def test_parse_rejects_foreign_files(text):
    assert parse_package_dump(text) is None


def test_base_package_name():
    assert base_package_name("libfoo:i386") == "libfoo"
    assert base_package_name("openssl-libs.x86_64") == "openssl-libs"
    assert base_package_name("python3.11-libs.noarch") == "python3.11-libs"
    assert base_package_name("python3.12") == "python3.12"  # apt name with a dot, no arch
    assert base_package_name("curl") == "curl"


# ----------------------------------------------------------------------------- search patterns
@pytest.mark.parametrize("q,pattern", [
    ("ssl", "%ssl%"), ("libssl*", "libssl%"), ("*ssl", "%ssl"), ("lib?ssl", "lib_ssl"),
    ("lib_ssl", "%lib\\_ssl%"), ("libssl3t64:i386", "%libssl3t64%"), ("  curl ", "%curl%"),
])
def test_like_pattern(q, pattern):
    assert like_pattern(clean_query(q)) == pattern


@pytest.mark.parametrize("q", [None, "", "s", " s ", ":i386", "ss l", "100%", "a;b", "x' OR 1=1"])
def test_clean_query_rejects(q):
    with pytest.raises(ValueError):
        clean_query(q)


# ----------------------------------------------------------------------------- versions
@pytest.mark.parametrize("a,b,expected", [
    ("1.0", "1.0", 0), ("1.0~rc1", "1.0", -1), ("8.5.0-2ubuntu10.16", "8.5.0-2ubuntu10.9", 1),
    ("1:1.0", "2.0", 1), ("1.0-1", "1.0-1ubuntu1", -1), ("3.0.13-0ubuntu3.4", "3.0.13-0ubuntu3.16", -1),
    ("2.39-0ubuntu8.12", "2.39-0ubuntu8.9", 1), ("1.0a", "1.0", 1), ("1.0+b1", "1.0", 1), ("1.0", "1.0.1", -1),
    ("1:3.0.7-29.el9", "1:3.0.7-27.el9", 1), ("2025c-0ubuntu0.24.04.1", "2025b-0ubuntu0.24.04.1", 1),
])
def test_compare_versions(a, b, expected):
    sign = lambda n: (n > 0) - (n < 0)  # noqa: E731
    assert sign(compare_versions(a, b)) == expected
    assert sign(compare_versions(b, a)) == -expected


def test_max_version():
    assert max_version(["8.5.0-2ubuntu10.9", "8.5.0-2ubuntu10.16", "8.5.0-2ubuntu10.10"]) == "8.5.0-2ubuntu10.16"
    assert max_version([None, ""]) is None and max_version([]) is None


# ----------------------------------------------------------------------------- DB
def test_replace_installed_packages_per_host(db):
    h1, h2 = add_host(db, "h1"), add_host(db, "h2")
    assert db.get_host(h1)["last_pkg_sync_at"] is None
    rows = parse_package_dump(APT_DUMP)[1]
    assert db.replace_installed_packages(h1, rows) == 4
    db.replace_installed_packages(h2, [{"name": "curl", "version": "1", "arch": "amd64"}])
    assert db.get_host(h1)["last_pkg_sync_at"] is not None
    assert db.replace_installed_packages(h1, rows[:1]) == 1  # replaced, not merged
    assert db.host_packages(h1, None, 50, 0)[1] == 1 and db.host_packages(h2, None, 50, 0)[1] == 1
    with pytest.raises(KeyError):  # broken row half-way: the whole replace is rolled back
        db.replace_installed_packages(h1, [{"name": "a", "version": "1"}, {"name": "b"}])
    assert [r["name"] for r in db.host_packages(h1, None, 50, 0)[0]] == ["curl"]
    assert db.replace_installed_packages(999, rows) == 0
    db.delete_host(h1)
    assert db.one("SELECT COUNT(*) AS n FROM installed_packages WHERE host_id = ?", (h1,))["n"] == 0  # cascade
    assert [h["name"] for h in db.hosts_without_inventory()] == []


def test_pending_updates_get_base_name(db):
    h1 = add_host(db, "h1")
    db.apply_host_result(h1, {"updates": [{"name": "openssl-libs.x86_64"}, {"name": "libfoo:i386"},
                                          {"name": "python3.12"}]})
    assert {r["name"]: r["base_name"] for r in db.all("SELECT name, base_name FROM pending_updates")} == {
        "openssl-libs.x86_64": "openssl-libs", "libfoo:i386": "libfoo", "python3.12": "python3.12"}


def test_migration_v3_to_v4(tmp_path):
    path = str(tmp_path / "v3.db")
    db = DB(path)
    db.init_schema()
    h1 = add_host(db, "h1")
    db.apply_host_result(h1, {"updates": [{"name": "openssl-libs.x86_64", "new_version": "2"}]})
    db.execute("DROP TABLE installed_packages")
    db.execute("DROP INDEX ix_pending_base")
    db.execute("ALTER TABLE pending_updates DROP COLUMN base_name")
    db.execute("ALTER TABLE hosts DROP COLUMN last_pkg_sync_at")
    db.close()

    db = DB(path)
    db.init_schema()
    assert db.one("SELECT base_name FROM pending_updates")["base_name"] == "openssl-libs"  # backfilled
    assert db.get_host(h1)["last_pkg_sync_at"] is None
    assert [h["name"] for h in db.hosts_without_inventory()] == ["h1"]  # "no data", not "not installed"
    assert db.replace_installed_packages(h1, [{"name": "openssl-libs", "version": "1", "arch": "x86_64"}]) == 1
    db.init_schema()  # idempotent
    db.close()


# ----------------------------------------------------------------------------- runner ingest
def _ctx(db, tmp_path, kind="scan"):
    h1 = add_host(db, "h1")
    job_id = db.create_job(kind, {"all_hosts": True}, [db.get_host(h1)])
    db.mark_job_running(job_id)
    runner = JobRunner(db, tmp_path, ROOT / "ansible", EventHub())
    ctx = JobContext(runner, db.get_job(job_id), db.job_inventory_hosts(job_id))
    pkg_dir = job_packages_dir(tmp_path, job_id)
    pkg_dir.mkdir(parents=True)
    return ctx, job_id, h1, pkg_dir


def _fetched(host, dest):
    return {"event": "runner_on_ok", "stdout": f"changed: [{host}]", "event_data": {
        "host": host, "task": "Fetch installed package list to the AnsiPatch server",
        "res": {"changed": True, "dest": str(dest), "checksum": "x"}}}


def test_fetched_dump_is_ingested(db, tmp_path):
    ctx, job_id, h1, pkg_dir = _ctx(db, tmp_path)
    dump = pkg_dir / "h1.tsv"
    dump.write_text(APT_DUMP, encoding="utf-8")
    ctx.on_event(_fetched("h1", dump))
    assert db.host_packages(h1, None, 50, 0)[1] == 4 and not dump.exists()
    assert any("inventory synced: 4 packages (apt)" in e["stdout"] for e in db.list_events(job_id))
    assert db.job_hosts(job_id)[0]["status"] == "pending"  # the scan marker decides the host result


def test_other_fetches_and_bad_dumps_are_ignored(db, tmp_path):
    ctx, job_id, h1, pkg_dir = _ctx(db, tmp_path, kind="patch")
    db.replace_installed_packages(h1, [{"name": "keep", "version": "1", "arch": "all"}])
    other = tmp_path / "checkpoints" / str(job_id) / "h1" / "etc.tar.gz"
    other.parent.mkdir(parents=True)
    other.write_bytes(b"\x1f\x8b")
    ctx.on_event(_fetched("h1", other))  # the /etc archive fetch: not a package dump
    (pkg_dir / "h1.tsv").write_text("# ansipatch-packages 1 apt\n", encoding="utf-8")  # header only
    ctx.on_event(_fetched("h1", pkg_dir / "h1.tsv"))
    (pkg_dir / "h2.tsv").write_text(APT_DUMP, encoding="utf-8")
    ctx.on_event(_fetched("h1", pkg_dir / "h2.tsv"))  # another host's file name
    assert [r["name"] for r in db.host_packages(h1, None, 50, 0)[0]] == ["keep"]  # never wiped
    assert any("empty or invalid" in e["stdout"] for e in db.list_events(job_id))


def test_extravars_packages_dir():
    settings = {"apt_lock_timeout": 300}
    for kind in ("scan", "patch", "rollback"):
        assert build_extravars({"id": 1, "kind": kind, "params": {}}, settings, packages_dir="/d")["packages_dir"] == "/d"
    assert "packages_dir" not in build_extravars({"id": 1, "kind": "reboot", "params": {}}, settings, packages_dir="/d")


def test_helper_dump_packages(helper, monkeypatch, tmp_path, capsys):
    calls = []

    def fake_run(cmd, ok=(0,), timeout=None):
        calls.append(cmd)
        return 0, "curl\t8.5.0-2ubuntu10.15\tamd64\tii \n", ""

    monkeypatch.setattr(helper, "run", fake_run)
    out = tmp_path / "packages.tsv"
    assert helper.main(["dump-packages", "--pkg-mgr", "apt", "--out", str(out)]) == 0
    assert calls[0][:2] == ["dpkg-query", "-W"] and "${Architecture}" in calls[0][3]
    assert parse_package_dump(out.read_text()) == ("apt", [{"name": "curl", "arch": "amd64", "version": "8.5.0-2ubuntu10.15"}])
    assert json.loads(capsys.readouterr().out)["lines"] == 1
    helper.main(["dump-packages", "--pkg-mgr", "dnf", "--out", str(out)])
    assert calls[1][:3] == ["rpm", "-qa", "--qf"] and out.read_text().startswith("# ansipatch-packages 1 dnf\n")


# ----------------------------------------------------------------------------- API
@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "ansible_runner", None)
    db = open_db(tmp_path)
    db.create_user("admin", hash_password("pw-123456"), must_change=False)
    db.close()
    with TestClient(create_app(tmp_path)) as c:
        assert c.post("/api/login", json={"username": "admin", "password": "pw-123456"}).status_code == 200
        seed(c.app.state.db)
        yield c


def seed(db):
    ids = {n: add_host(db, n, groups=["lab"]) for n in ("h1", "h2", "h3", "h4")}
    sec = "Ubuntu:24.04/noble-security"
    db.apply_host_result(ids["h1"], {"pkg_mgr": "apt", "updates": [
        {"name": "libssl3t64", "current_version": "3.0.13-0ubuntu3.4", "new_version": "3.0.13-0ubuntu3.16",
         "repo": sec, "is_security": True},
        {"name": "openssl", "current_version": "3.0.13-0ubuntu3.4", "new_version": "3.0.13-0ubuntu3.16",
         "repo": sec, "is_security": True}]})
    db.replace_installed_packages(ids["h1"], [
        {"name": "curl", "version": "8.5.0-2ubuntu10.15", "arch": "amd64"},
        {"name": "libssl3t64", "version": "3.0.13-0ubuntu3.4", "arch": "amd64"},
        {"name": "libssl3t64", "version": "3.0.13-0ubuntu3.4", "arch": "i386"},
        {"name": "openssl", "version": "3.0.13-0ubuntu3.4", "arch": "amd64"}])
    db.replace_installed_packages(ids["h2"], [
        {"name": "libssl3t64", "version": "3.0.13-0ubuntu3.16", "arch": "amd64"},
        {"name": "openssl", "version": "3.0.13-0ubuntu3.16", "arch": "amd64"},
        {"name": "ssl-cert", "version": "1.1.2ubuntu1", "arch": "all"}])
    db.apply_host_result(ids["h3"], {"pkg_mgr": "dnf", "updates": [
        {"name": "openssl-libs.x86_64", "current_version": "1:3.0.7-27.el9", "new_version": "1:3.0.7-29.el9",
         "repo": "baseos", "is_security": False}]})
    db.replace_installed_packages(ids["h3"], [
        {"name": "openssl", "version": "1:3.0.7-27.el9", "arch": "x86_64"},
        {"name": "openssl-libs", "version": "1:3.0.7-27.el9", "arch": "x86_64"}])
    # h4: scanned before v2.2 -> pending updates but no inventory
    db.apply_host_result(ids["h4"], {"pkg_mgr": "apt", "updates": [
        {"name": "openssl", "current_version": "3.0.13-0ubuntu3.1", "new_version": "3.0.13-0ubuntu3.16",
         "repo": sec, "is_security": True},
        {"name": "sslscan", "current_version": "2.0", "new_version": "2.1", "repo": "x", "is_security": False}]})
    return ids


def search(client, **params):
    r = client.get("/api/packages", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def test_search_substring_aggregates(client):
    res = search(client, q="ssl")
    assert res["total"] == 5 and res["hosts_total"] == 4
    assert [h["name"] for h in res["hosts_no_data"]] == ["h4"]
    items = {i["name"]: i for i in res["items"]}
    assert list(items) == ["libssl3t64", "openssl", "openssl-libs", "ssl-cert", "sslscan"]
    lib = items["libssl3t64"]
    assert (lib["installed_hosts"], lib["version_count"], lib["pending_hosts"], lib["security_hosts"]) == (2, 2, 1, 1)
    assert lib["versions"] == [{"version": "3.0.13-0ubuntu3.16", "hosts": 1}, {"version": "3.0.13-0ubuntu3.4", "hosts": 1}]
    ossl = items["openssl"]
    assert (ossl["installed_hosts"], ossl["pending_hosts"], ossl["security_hosts"]) == (3, 2, 2)
    assert ossl["max_new_version"] == "3.0.13-0ubuntu3.16" and ossl["new_versions"] == [
        {"version": "3.0.13-0ubuntu3.16", "hosts": 2}]
    assert items["openssl-libs"]["pending_hosts"] == 1  # dnf "openssl-libs.x86_64" joined by base name
    assert items["sslscan"]["installed_hosts"] == 0 and items["sslscan"]["pending_hosts"] == 1


def test_search_exact_first_glob_scope_pagination(client):
    assert [i["name"] for i in search(client, q="openssl")["items"]] == ["openssl", "openssl-libs"]
    assert [i["name"] for i in search(client, q="OpenSSL")["items"]][0] == "openssl"  # case-insensitive
    assert [i["name"] for i in search(client, q="libssl*")["items"]] == ["libssl3t64"]
    assert [i["name"] for i in search(client, q="*ssl")["items"]] == ["openssl"]
    assert [i["name"] for i in search(client, q="?url")["items"]] == ["curl"]
    assert [i["name"] for i in search(client, q="libssl3t64:i386")["items"]] == ["libssl3t64"]
    assert [i["name"] for i in search(client, q="ssl", scope="installed")["items"]] == [
        "libssl3t64", "openssl", "openssl-libs", "ssl-cert"]
    assert [i["name"] for i in search(client, q="ssl", scope="pending")["items"]] == [
        "libssl3t64", "openssl", "openssl-libs", "sslscan"]
    page1 = search(client, q="ssl", limit=2)
    page3 = search(client, q="ssl", limit=2, offset=4)
    assert page1["total"] == page3["total"] == 5
    assert [i["name"] for i in page1["items"]] == ["libssl3t64", "openssl"]
    assert [i["name"] for i in page3["items"]] == ["sslscan"]
    assert search(client, q="nothing-like-this")["items"] == []
    for bad in ({"q": "s"}, {"q": "ss l"}, {"q": "50%"}, {"q": "ssl", "scope": "everything"},
                {"q": "ssl", "limit": 0}, {"q": "x" * 101}):
        assert client.get("/api/packages", params=bad).status_code == 422, bad
    # No q = browse the whole scope (the UI opens on scope=pending).
    browse = search(client, scope="pending")
    assert browse["query"] == "" and browse["total"] == len(browse["items"]) > 0
    assert all(i["pending_hosts"] for i in browse["items"])
    assert search(client, q="  ")["total"] == search(client)["total"]


def test_search_scope_security(client):
    """2.3.1: scope=security = a pending update flagged security on at least one host."""
    res = search(client, q="ssl", scope="security")
    assert res["scope"] == "security" and res["total"] == 2
    # openssl-libs (dnf, not security) and sslscan (not security) are pending but left out
    assert [i["name"] for i in res["items"]] == ["libssl3t64", "openssl"]
    every = {i["name"]: i for i in search(client, q="ssl")["items"]}
    for item in res["items"]:  # per-row counts are the same as in the other scopes
        for key in ("installed_hosts", "version_count", "pending_hosts", "security_hosts", "max_new_version"):
            assert item[key] == every[item["name"]][key], (item["name"], key)
    browse = search(client, scope="security")  # no q: every package with a security update
    assert [i["name"] for i in browse["items"]] == ["libssl3t64", "openssl"] and all(
        i["security_hosts"] > 0 for i in browse["items"])
    assert search(client, q="openssl-libs", scope="security")["items"] == []
    assert client.get("/api/packages", params={"scope": "Security"}).status_code == 422  # exact values only


def test_package_detail(client):
    r = client.get("/api/packages/libssl3t64")
    assert r.status_code == 200
    d = r.json()
    hosts = {h["host_name"]: h for h in d["hosts"]}
    assert set(hosts) == {"h1", "h2"}
    h1 = hosts["h1"]
    assert h1["installed"] == [{"version": "3.0.13-0ubuntu3.4", "arch": "amd64"},
                               {"version": "3.0.13-0ubuntu3.4", "arch": "i386"}]
    assert h1["installed_version"] == "3.0.13-0ubuntu3.4" and h1["pending_new_version"] == "3.0.13-0ubuntu3.16"
    assert h1["is_security"] is True and h1["repo"] == "Ubuntu:24.04/noble-security" and h1["groups"] == ["lab"]
    assert hosts["h2"]["pending"] == [] and hosts["h2"]["is_security"] is False
    assert d["summary"] == {"installed_hosts": 2, "pending_hosts": 1, "security_hosts": 1,
                            "versions": [{"version": "3.0.13-0ubuntu3.16", "hosts": 1},
                                         {"version": "3.0.13-0ubuntu3.4", "hosts": 1}],
                            "new_versions": [{"version": "3.0.13-0ubuntu3.16", "hosts": 1}],
                            "max_new_version": "3.0.13-0ubuntu3.16",
                            "pending_versions": [{"release": "apt", "pkg_mgr": "apt", "newest": "3.0.13-0ubuntu3.16",
                                                  "hosts": 1}]}

    d = client.get("/api/packages/openssl").json()
    h4 = next(h for h in d["hosts"] if h["host_name"] == "h4")
    assert h4["has_inventory"] is False and h4["installed"] == [] and h4["pending_new_version"] == "3.0.13-0ubuntu3.16"
    assert d["summary"]["installed_hosts"] == 3 and [h["name"] for h in d["hosts_no_data"]] == ["h4"]
    assert client.get("/api/packages/openssl-libs.x86_64").json()["name"] == "openssl-libs"
    assert client.get("/api/packages/libssl3t64:i386").json()["summary"]["installed_hosts"] == 2
    assert client.get("/api/packages/not-installed-anywhere").json()["hosts"] == []
    assert client.get("/api/packages/-x").status_code == 422


def test_host_packages_tab(client):
    r = client.get("/api/hosts/1/packages")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 4 and body["last_pkg_sync_at"]
    rows = [(i["name"], i["arch"], i["new_version"], i["is_security"]) for i in body["items"]]
    assert rows == [("curl", "amd64", None, False),
                    ("libssl3t64", "amd64", "3.0.13-0ubuntu3.16", True),
                    ("libssl3t64", "i386", "3.0.13-0ubuntu3.16", True),
                    ("openssl", "amd64", "3.0.13-0ubuntu3.16", True)]
    assert client.get("/api/hosts/1/packages", params={"q": "ssl"}).json()["total"] == 3
    page = client.get("/api/hosts/1/packages", params={"limit": 1, "offset": 1}).json()
    assert page["total"] == 4 and [i["name"] for i in page["items"]] == ["libssl3t64"]
    h4 = client.get("/api/hosts/4/packages").json()
    assert h4["total"] == 0 and h4["last_pkg_sync_at"] is None
    assert client.get("/api/hosts/999/packages").status_code == 404
    assert client.get("/api/hosts/1/packages", params={"q": "s"}).status_code == 422


def test_oversized_dump_is_cut_with_a_warning(db, tmp_path, monkeypatch):
    """2.7 review F-20: the dump is read up to MAX_DUMP_BYTES (whole lines), never entirely."""
    import app.runner as runner_mod
    ctx, job_id, h1, pkg_dir = _ctx(db, tmp_path)
    dump = pkg_dir / "h1.tsv"
    dump.write_text("# ansipatch-packages 1 dnf\n" + "".join(f"pkg{i}\t1.0-1\tx86_64\n" for i in range(100)))
    monkeypatch.setattr(runner_mod, "MAX_DUMP_BYTES", 27 + 10 * 19 + 5)  # header + 10 lines + a partial one
    ctx.on_event(_fetched("h1", dump))
    assert db.host_packages(h1, None, 500, 0)[1] == 10
    log = [e["stdout"] for e in db.list_events(job_id)]
    assert any("larger than" in line and "inventory incomplete" in line for line in log)


# ----------------------------------------------------------------------------- pending versions per release (B-3)
@pytest.mark.parametrize("os_name,pkg_mgr,release", [
    ("Ubuntu 24.04.3 LTS", "apt", "Ubuntu 24.04"), ("Ubuntu 22.04 LTS", "apt", "Ubuntu 22.04"),
    ("Rocky Linux 9.4 (Blue Onyx)", "dnf", "Rocky Linux 9"), ("AlmaLinux 8.10 (Cerulean Leopard)", "dnf", "AlmaLinux 8"),
    ("Debian GNU/Linux 13 (trixie)", "apt", "Debian GNU/Linux 13"), (None, "dnf", "dnf"), ("", None, "unknown"),
    ("Arch Linux", "pacman", "Arch Linux"),
])
def test_os_release(os_name, pkg_mgr, release):
    assert os_release(os_name, pkg_mgr) == release


def test_pending_by_release_never_compares_across_distributions():
    rows = [
        {"name": "openssl", "version": "3.0.13-0ubuntu3.6", "host_id": 1, "os": "Ubuntu 24.04.3 LTS", "pkg_mgr": "apt"},
        {"name": "openssl", "version": "3.0.13-0ubuntu3.4", "host_id": 2, "os": "Ubuntu 24.04.1 LTS", "pkg_mgr": "apt"},
        {"name": "openssl", "version": "1:1.1.1k-19.el8_10", "host_id": 3, "os": "AlmaLinux 8.10 (Cerulean Leopard)",
         "pkg_mgr": "dnf"},
        {"name": "openssl", "version": "1:1.1.1k-19.el8_10", "host_id": 3, "os": "AlmaLinux 8.10 (Cerulean Leopard)",
         "pkg_mgr": "dnf"},  # two arches on one host: one host
        {"name": "curl", "version": None, "host_id": 1, "os": "Ubuntu 24.04.3 LTS", "pkg_mgr": "apt"},
    ]
    assert max_version([r["version"] for r in rows[:3]]) == "1:1.1.1k-19.el8_10"  # the old, meaningless maximum
    assert pending_by_release(rows) == {"openssl": [
        {"release": "Ubuntu 24.04", "pkg_mgr": "apt", "newest": "3.0.13-0ubuntu3.6", "hosts": 2},
        {"release": "AlmaLinux 8", "pkg_mgr": "dnf", "newest": "1:1.1.1k-19.el8_10", "hosts": 1}]}


def test_api_pending_versions_per_release(client):
    db = client.app.state.db
    h5 = add_host(db, "h5")
    db.apply_host_result(h5, {"pkg_mgr": "dnf", "os": "AlmaLinux 8.10 (Cerulean Leopard)", "updates": [
        {"name": "openssl.x86_64", "current_version": "1:1.1.1k-12.el8_9", "new_version": "1:1.1.1k-19.el8_10",
         "repo": "baseos", "is_security": True}]})
    for h in ("h1", "h4"):
        db.apply_host_result(next(x["id"] for x in db.list_hosts() if x["name"] == h),
                             {"pkg_mgr": "apt", "os": "Ubuntu 24.04.3 LTS", "updates": [
                                 {"name": "openssl", "current_version": "3.0.13-0ubuntu3.4",
                                  "new_version": "3.0.13-0ubuntu3.16", "repo": "x", "is_security": True}]})
    expected = [{"release": "Ubuntu 24.04", "pkg_mgr": "apt", "newest": "3.0.13-0ubuntu3.16", "hosts": 2},
                {"release": "AlmaLinux 8", "pkg_mgr": "dnf", "newest": "1:1.1.1k-19.el8_10", "hosts": 1}]
    item = next(i for i in search(client, q="openssl")["items"] if i["name"] == "openssl")
    assert item["pending_versions"] == expected
    assert client.get("/api/packages/openssl").json()["summary"]["pending_versions"] == expected
    # hosts without an inventory say whether they were ever scanned (B-8 / Um-14)
    no_data = {h["name"]: h for h in search(client, q="openssl")["hosts_no_data"]}
    assert no_data["h4"]["last_scan_at"] and no_data["h5"]["last_scan_at"]
    add_host(db, "never")
    no_data = {h["name"]: h for h in search(client, q="openssl")["hosts_no_data"]}
    assert no_data["never"]["last_scan_at"] is None
