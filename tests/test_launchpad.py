"""Launchpad snapshot lookup (app/launchpad.py): URL, entry parsing, snapshot rule, errors, budget, setting."""
import io
import json
import socket
import time
import urllib.error
import urllib.parse
from datetime import datetime, timezone

import pytest

from app import launchpad
from app.rollback import build_preview
from conftest import CHANGED, CHECKPOINT_MARKER, make_patch_job

UTC = timezone.utc
UPPER = datetime(2026, 11, 25, 8, 0, tzinfo=UTC)
NOW = datetime(2026, 11, 25, 9, 0, tzinfo=UTC)

# Measured 25/11/2026: getPublishedBinaries(openssl, 3.0.13-0ubuntu3.15, noble/amd64), trimmed.
OPENSSL_315 = {"start": 0, "total_size": 2, "entries": [
    {"display_name": "openssl 3.0.13-0ubuntu3.15 in noble amd64", "pocket": "Updates", "status": "Superseded",
     "date_published": "2026-08-25T19:07:47.998145+00:00", "date_superseded": "2026-09-29T19:40:22.896059+00:00",
     "date_removed": "2026-10-01T00:10:27.626293+00:00", "binary_package_version": "3.0.13-0ubuntu3.15"},
    {"display_name": "openssl 3.0.13-0ubuntu3.15 in noble amd64", "pocket": "Security", "status": "Superseded",
     "date_published": "2026-08-25T17:47:45.123456+00:00", "date_superseded": "2026-09-29T18:20:15.654321+00:00",
     "date_removed": "2026-10-01T00:10:27.626293+00:00", "binary_package_version": "3.0.13-0ubuntu3.15"},
]}


def sid(dt):
    return dt.strftime("%Y%m%dT%H%M%SZ")


# ----------------------------------------------------------------------------- URL + parsing
def test_query_url():
    url = launchpad.query_url("openssl", "3.0.13-0ubuntu3.15", "noble", "amd64")
    base, _, query = url.partition("?")
    assert base == "https://api.launchpad.net/1.0/ubuntu/+archive/primary"
    q = dict(urllib.parse.parse_qsl(query))
    assert q == {"ws.op": "getPublishedBinaries", "binary_name": "openssl", "version": "3.0.13-0ubuntu3.15",
                 "exact_match": "true", "distro_arch_series": "https://api.launchpad.net/1.0/ubuntu/noble/amd64"}
    q = dict(urllib.parse.parse_qsl(launchpad.query_url("libfoo:i386", "1:2.0+b1", "jammy", "amd64").partition("?")[2]))
    assert q["binary_name"] == "libfoo" and q["version"] == "1:2.0+b1"
    assert q["distro_arch_series"].endswith("/ubuntu/jammy/i386")  # the package's own arch


def test_parse_time():
    assert launchpad.parse_time("2026-08-25T19:07:47.998145+00:00") == datetime(2026, 8, 25, 19, 7, 47, 998145, UTC)
    assert launchpad.parse_time("2026-08-25T19:07:47Z") == datetime(2026, 8, 25, 19, 7, 47, tzinfo=UTC)
    assert launchpad.parse_time(None) is None and launchpad.parse_time("yesterday") is None


# ----------------------------------------------------------------------------- snapshot rule
def test_updates_entry_superseded_minus_one_hour():
    when = launchpad.snapshot_from_entries(OPENSSL_315["entries"], UPPER, NOW)
    assert sid(when) == "20260929T184022Z"  # Updates preferred over Security
    only_security = [e for e in OPENSSL_315["entries"] if e["pocket"] == "Security"]
    assert sid(launchpad.snapshot_from_entries(only_security, UPPER, NOW)) == "20260929T172015Z"


def test_short_window_uses_the_middle():
    entries = [{"pocket": "Updates", "status": "Superseded", "date_published": "2026-09-01T10:00:00+00:00",
                "date_superseded": "2026-09-01T11:30:00+00:00"}]
    assert sid(launchpad.snapshot_from_entries(entries, UPPER, NOW)) == "20260901T104500Z"
    entries[0]["date_superseded"] = "2026-09-01T12:00:00+00:00"  # exactly 2 h: end - 1 h
    assert sid(launchpad.snapshot_from_entries(entries, UPPER, NOW)) == "20260901T110000Z"


def test_not_superseded_uses_now_or_checkpoint():
    entries = [{"pocket": "Updates", "status": "Published", "date_published": "2026-09-01T10:00:00+00:00",
                "date_superseded": None}]
    assert launchpad.snapshot_from_entries(entries, UPPER, NOW) == UPPER
    assert launchpad.snapshot_from_entries(entries, NOW, UPPER) == UPPER  # min(now, upper)
    deleted = [dict(entries[0], status="Deleted", date_removed="2026-09-10T10:00:00+00:00")]
    assert sid(launchpad.snapshot_from_entries(deleted, UPPER, NOW)) == "20260910T090000Z"


def test_release_only_or_nothing_needs_no_snapshot():
    release = [{"pocket": "Release", "status": "Published", "date_published": "2024-04-20T10:00:00+00:00"}]
    assert launchpad.snapshot_from_entries(release, UPPER, NOW) is None
    assert launchpad.snapshot_from_entries([], UPPER, NOW) is None
    assert launchpad.snapshot_from_entries([{"pocket": "Updates"}, "junk"], UPPER, NOW) is None  # no dates


# ----------------------------------------------------------------------------- fetch errors
class FakeOpener:
    def __init__(self, outcome):
        self.outcome = outcome
        self.requests = []

    def open(self, request, timeout=None):
        self.requests.append((request, timeout))
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return io.BytesIO(self.outcome)


@pytest.mark.parametrize("outcome", [
    urllib.error.URLError("Name or service not known"),
    socket.timeout("timed out"),
    urllib.error.HTTPError("https://api.launchpad.net", 503, "Service Unavailable", {}, None),
    b"<html>not json</html>",
    b"[1, 2]",
])
def test_fetch_errors_raise(monkeypatch, outcome):
    monkeypatch.undo()  # the real fetch_json (conftest replaces it with an offline stub)
    monkeypatch.setattr(launchpad.urllib.request, "build_opener", lambda *handlers: FakeOpener(outcome))
    with pytest.raises(launchpad.LaunchpadError):
        launchpad.fetch_json("https://api.launchpad.net/1.0/x")


def test_fetch_ok_uses_timeout_and_environment_proxy(monkeypatch):
    monkeypatch.undo()
    opener = FakeOpener(json.dumps(OPENSSL_315).encode())
    handlers = []
    monkeypatch.setattr(launchpad.urllib.request, "build_opener", lambda *h: handlers.extend(h) or opener)
    assert launchpad.fetch_json("https://api.launchpad.net/1.0/x")["total_size"] == 2
    assert opener.requests[0][1] == 8
    assert isinstance(handlers[0], launchpad.urllib.request.ProxyHandler)  # HTTPS_PROXY / NO_PROXY honoured
    assert opener.requests[0][0].get_header("User-agent").startswith("AnsiPatch/")


# ----------------------------------------------------------------------------- parallel lookups
KEY = ("openssl", "3.0.13-0ubuntu3.15", "noble", "amd64")


def test_lookup_many_found_missing_failed():
    def fetch(url):
        q = dict(urllib.parse.parse_qsl(url.partition("?")[2]))
        if q["binary_name"] == "openssl":
            return OPENSSL_315
        if q["binary_name"] == "base-files":
            return {"entries": [{"pocket": "Release", "date_published": "2024-04-20T10:00:00+00:00"}]}
        raise launchpad.LaunchpadError("HTTP Error 502")

    keys = {KEY: UPPER, ("base-files", "13ubuntu10", "noble", "amd64"): UPPER, ("sudo", "1", "noble", "amd64"): UPPER}
    found, no_entry, failed = launchpad.lookup_many(keys, fetch=fetch, now=NOW)
    assert {k: sid(v) for k, v in found.items()} == {KEY: "20260929T184022Z"}
    assert no_entry == {("base-files", "13ubuntu10", "noble", "amd64")}
    assert failed == {("sudo", "1", "noble", "amd64")}


def test_lookup_many_budget_and_backoff():
    calls = []

    def slow(url):
        calls.append(url)
        time.sleep(1.0)
        raise launchpad.LaunchpadError("timed out")

    keys = {(f"pkg{i}", "1", "noble", "amd64"): UPPER for i in range(20)}
    started = time.monotonic()
    found, no_entry, failed = launchpad.lookup_many(keys, fetch=slow, budget=0.3, workers=8)
    assert time.monotonic() - started < 0.9  # the budget, not 20 x 1 s
    assert not found and not no_entry and failed == set(keys) and len(calls) <= 8
    # every lookup failed: Launchpad is skipped for a while instead of waiting again
    calls.clear()
    assert launchpad.lookup_many({KEY: UPPER}, fetch=slow)[2] == {KEY} and calls == []


# ----------------------------------------------------------------------------- preview integration
def _job(db):
    return make_patch_job(db, [{"name": "web1", "changed": CHANGED, "checkpoint": CHECKPOINT_MARKER}])


def test_setting_off_never_calls_launchpad(db, monkeypatch):
    calls = []
    monkeypatch.setattr(launchpad, "fetch_json", lambda url, timeout=8: calls.append(url) or OPENSSL_315)
    db.update_settings({"snapshot_lookup": "off"})
    job_id, _ = _job(db)
    host = build_preview(db, job_id)["hosts"][0]
    assert calls == []
    assert {i["snapshot_source"] for i in host["items"] if i["snapshot"]} == {"install-time"}
    assert any(w.startswith("4 package(s) rely on the install time only (not verified)") for w in host["warnings"])
    assert not any("Launchpad" in w for w in host["warnings"])


def test_preview_uses_and_caches_launchpad_answers(db, monkeypatch):
    calls = []

    def fetch(url, timeout=8):
        q = dict(urllib.parse.parse_qsl(url.partition("?")[2]))
        calls.append(q["binary_name"])
        if q["binary_name"] == "curl":
            return {"entries": [{"pocket": "Updates", "status": "Superseded",
                                 "date_published": "2025-09-01T10:00:00+00:00",
                                 "date_superseded": "2025-12-01T10:00:00+00:00"}]}
        if q["binary_name"] == "tzdata":
            return {"entries": [{"pocket": "Release", "date_published": "2024-04-20T10:00:00+00:00"}]}
        raise launchpad.LaunchpadError("HTTP Error 502")

    monkeypatch.setattr(launchpad, "fetch_json", fetch)
    job_id, _ = _job(db)
    host = build_preview(db, job_id)["hosts"][0]
    by = {i["name"]: i for i in host["items"]}
    assert sorted(calls) == ["curl", "libcurl4t64", "oldlib", "tzdata"]  # one request per actionable version
    assert (by["curl"]["snapshot"], by["curl"]["snapshot_source"]) == ("20251201T090000Z", "launchpad")
    assert by["tzdata"]["snapshot_source"] == "install-time"  # release pocket: install time is enough
    assert "Launchpad not reachable: 2 package(s) rely on install time only" in host["warnings"]
    # tzdata (release pocket) is safe: only libcurl4t64 + oldlib are "install time only"
    assert any(w.startswith("2 package(s) rely on the install time only") for w in host["warnings"])
    assert db.snapshot_hints("noble", "amd64", [("curl", "8.5.0-2ubuntu10.15")])[
        ("curl", "8.5.0-2ubuntu10.15")]["source"] == "launchpad"

    calls.clear()
    again = {i["name"]: i for i in build_preview(db, job_id)["hosts"][0]["items"]}
    assert "curl" not in calls  # the snapshot_hints table is the cache
    assert again["curl"]["snapshot"] == "20251201T090000Z"
