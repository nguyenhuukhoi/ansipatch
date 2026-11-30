"""Archive dates of old package versions from the Launchpad API (rollback snapshot lookup).

An Ubuntu pocket index lists one version per package, so a rollback must download an old version
from a snapshot.ubuntu.com timestamp at which ``<codename>-updates`` still listed it. Launchpad's
publishing history says exactly when that was:

    GET https://api.launchpad.net/1.0/ubuntu/+archive/primary?ws.op=getPublishedBinaries
        &binary_name=openssl&version=3.0.13-0ubuntu3.15&exact_match=true
        &distro_arch_series=https://api.launchpad.net/1.0/ubuntu/noble/amd64
    -> entries[]: pocket (Release|Updates|Security|Proposed|Backports), status,
       date_published, date_superseded, ...

Snapshot rule (docs/ROLLBACK-SNAPSHOT-HINTS-DESIGN.md section 2), on the Updates entry (else
Security): superseded with a window of at least 2 h -> ``date_superseded - 1 h``; shorter window
-> its middle; not superseded -> ``min(now, upper)``. A Release-only version needs no lookup (the
rollback lists the release pocket in its newest snapshot stanza); None is returned for it.

stdlib only (urllib); the proxy comes from HTTPS_PROXY/https_proxy of the AnsiPatch process.
Timeout 8 s per request, at most 8 requests in parallel, 15 s for a whole preview. When every
lookup of a preview failed (no route/proxy to Launchpad), the next BACKOFF_S seconds skip
Launchpad, so that each preview does not wait for the same timeout again.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterable

from . import __version__

API_ROOT = "https://api.launchpad.net/1.0"
TIMEOUT_S = 8
BUDGET_S = 15
MAX_WORKERS = 8
FULL_WINDOW = timedelta(hours=2)
SAFETY_MARGIN = timedelta(hours=1)
SNAPSHOT_POCKETS = ("Updates", "Security")  # served by the "-updates" stanza (security is copied there)
BACKOFF_S = 300
_unreachable_until = 0.0  # time.monotonic() before which Launchpad is not asked again

Key = tuple  # (name, version, codename, arch)


class LaunchpadError(Exception):
    """Launchpad could not be asked (network, HTTP, JSON): the caller falls back to install time."""


def query_url(name: str, version: str, codename: str, arch: str) -> str:
    """getPublishedBinaries URL; ``libfoo:i386`` is looked up as libfoo in the i386 series."""
    binary, _, pkg_arch = name.partition(":")
    params = {
        "ws.op": "getPublishedBinaries",
        "binary_name": binary,
        "version": version,
        "exact_match": "true",
        "distro_arch_series": f"{API_ROOT}/ubuntu/{codename}/{pkg_arch or arch}",
    }
    return f"{API_ROOT}/ubuntu/+archive/primary?{urllib.parse.urlencode(params)}"


def fetch_json(url: str, timeout: float = TIMEOUT_S) -> dict:
    """GET a Launchpad API URL (proxy from the environment). Raises LaunchpadError."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler())  # HTTPS_PROXY / NO_PROXY
    request = urllib.request.Request(url, headers={"Accept": "application/json",
                                                   "User-Agent": f"AnsiPatch/{__version__}"})
    try:
        with opener.open(request, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as exc:  # HTTPError is a URLError; timeouts are OSError
        raise LaunchpadError(str(exc)) from exc
    if not isinstance(data, dict):
        raise LaunchpadError("unexpected Launchpad answer")
    return data


def parse_time(value) -> datetime | None:
    """Launchpad timestamps: ``2026-08-25T19:07:47.123456+00:00`` (or with ``Z``)."""
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def snapshot_from_entries(entries: Iterable, upper: datetime, now: datetime | None = None) -> datetime | None:
    """When the version was listed in ``-updates`` (see module doc). None = no Updates/Security entry."""
    now = now or datetime.now(timezone.utc)
    usable = [e for e in entries if isinstance(e, dict) and parse_time(e.get("date_published"))]
    for pocket in SNAPSHOT_POCKETS:
        candidates = [e for e in usable if e.get("pocket") == pocket]
        if not candidates:
            continue
        entry = max(candidates, key=lambda e: parse_time(e["date_published"]))  # the latest publication
        published = parse_time(entry["date_published"])
        ended = parse_time(entry.get("date_superseded"))
        if ended is None and entry.get("status") not in (None, "Published", "Pending"):
            ended = parse_time(entry.get("date_removed"))  # deleted/obsolete without supersession
        if ended is None:
            return min(now, upper)
        if ended - published >= FULL_WINDOW:
            return ended - SAFETY_MARGIN
        return published + (ended - published) / 2
    return None


def lookup(key: Key, upper: datetime, fetch: Callable[[str], dict] = fetch_json,
           now: datetime | None = None) -> datetime | None:
    """Snapshot time for one (name, version, codename, arch). Raises LaunchpadError."""
    name, version, codename, arch = key
    data = fetch(query_url(name, version, codename, arch))
    return snapshot_from_entries(data.get("entries") or [], upper, now)


def lookup_many(keys: dict[Key, datetime], fetch: Callable[[str], dict] = fetch_json,
                budget: float = BUDGET_S, workers: int = MAX_WORKERS,
                now: datetime | None = None) -> tuple[dict[Key, datetime], set[Key], set[Key]]:
    """Look up many versions in parallel within ``budget`` seconds.

    ``keys`` maps each key to its upper bound (latest checkpoint time asking for it).
    Returns (found {key: snapshot time}, no_entry {keys without an Updates/Security publication},
    failed {keys whose lookup errored or did not finish in time}).
    """
    global _unreachable_until
    found: dict[Key, datetime] = {}
    no_entry: set[Key] = set()
    failed: set[Key] = set()
    if not keys:
        return found, no_entry, failed
    if time.monotonic() < _unreachable_until:
        return found, no_entry, set(keys)
    pool = ThreadPoolExecutor(max_workers=max(1, min(workers, len(keys))), thread_name_prefix="ansipatch-lp")
    futures = {pool.submit(lookup, key, upper, fetch, now): key for key, upper in keys.items()}
    try:
        done, pending = wait(futures, timeout=budget)
        for fut in done:
            key = futures[fut]
            try:
                when = fut.result()
            except Exception:  # LaunchpadError, or anything unexpected in the answer
                failed.add(key)
                continue
            if when is None:
                no_entry.add(key)
            else:
                found[key] = when
        failed.update(futures[f] for f in pending)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)  # stragglers end within TIMEOUT_S
    if failed and not found and not no_entry:
        _unreachable_until = time.monotonic() + BACKOFF_S
    return found, no_entry, failed
