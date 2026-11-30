"""Installed-package inventory (v2.2): dump parsing, search patterns, version ordering.

Collection: the playbooks run ``ansipatch_helper.py dump-packages`` on each host and ``fetch``
the file to ``<data>/jobs/<job>/packages/<host>.tsv``; the runner parses it here and replaces
the host's rows in ``installed_packages``. The list never goes through the ANSIPATCH_RESULT
marker (2 000 packages ~ 100 KB would end up in job_events).

Dump format (one header line, then tab-separated rows):
    # ansipatch-packages 1 apt        name[:arch] <TAB> version <TAB> arch <TAB> dpkg status (ii, rc, ...)
    # ansipatch-packages 1 dnf        name <TAB> [epoch:]version-release <TAB> arch
"""
from __future__ import annotations

import json
import re
from functools import cmp_to_key

from .checkpoints import PKG_NAME_RE, PKG_VERSION_RE

HEADER_RE = re.compile(r"^# ansipatch-packages (\d+) (apt|dnf)\s*$")
ARCH_RE = re.compile(r"^[A-Za-z0-9_-]{1,30}$")
RPM_ARCHES = {"x86_64", "noarch", "i686", "i386", "aarch64", "ppc64le", "s390x", "armv7hl", "src"}
SEARCH_RE = re.compile(r"^[A-Za-z0-9.+_:~*?-]+$")
MIN_QUERY = 2


# --------------------------------------------------------------------------- names
def base_package_name(name: str) -> str:
    """libfoo:i386 -> libfoo (apt), openssl-libs.x86_64 -> openssl-libs (dnf), other names unchanged."""
    if ":" in name:
        return name.split(":", 1)[0]
    if "." in name:
        stem, arch = name.rsplit(".", 1)
        if arch in RPM_ARCHES and stem:
            return stem
    return name


def parse_package_dump(text: str) -> tuple[str, list[dict]] | None:
    """Parse a fetched dump -> (pkg_mgr, [{name, version, arch}]); None when it is not a dump.

    Only installed apt packages are kept (dpkg status 'ii', 'hi', ...: second letter 'i').
    Several versions of one name+arch (rpm install-only packages such as kernel) are joined
    "v1, v2" - the convention used for current_version elsewhere.
    """
    lines = text.splitlines()
    if not lines:
        return None
    m = HEADER_RE.match(lines[0].strip())
    if not m:
        return None
    pkg_mgr = m.group(2)
    merged: dict[tuple[str, str], set[str]] = {}
    for line in lines[1:]:
        parts = line.rstrip("\r").split("\t")
        if pkg_mgr == "apt":
            if len(parts) < 4 or len(parts[3]) < 2 or parts[3][1] != "i":
                continue  # not installed (rc = config files only, half-installed, ...)
            raw_name, version, arch = parts[0], parts[1], parts[2]
            name = raw_name.split(":", 1)[0]
            if ":" in raw_name and not arch:
                arch = raw_name.split(":", 1)[1]
        else:
            if len(parts) < 3 or parts[2] == "(none)":
                continue  # gpg-pubkey entries have no arch
            name, version, arch = parts[0], parts[1], parts[2]
        if not PKG_NAME_RE.match(name) or not PKG_VERSION_RE.match(version) or not ARCH_RE.match(arch or ""):
            continue
        merged.setdefault((name, arch), set()).add(version)
    rows = [{"name": n, "arch": a, "version": ", ".join(sorted(v, key=cmp_to_key(compare_versions)))}
            for (n, a), v in sorted(merged.items())]
    return pkg_mgr, rows


# --------------------------------------------------------------------------- search
def clean_query(q: str | None) -> str:
    """Validate a search string: >= 2 chars, package-name characters plus globs * and ?.

    A ':arch' suffix is dropped: the inventory is searched by base name (all arches together).
    Raises ValueError with a user-facing message.
    """
    q = (q or "").strip()
    if ":" in q:
        q = q.split(":", 1)[0]
    if len(q) < MIN_QUERY:
        raise ValueError(f"type at least {MIN_QUERY} characters")
    if not SEARCH_RE.match(q):
        raise ValueError("search: letters, digits, . + _ - ~ and the globs * ? only")
    return q


def like_pattern(q: str) -> str:
    """Search string -> SQL LIKE pattern (ESCAPE '\\'), case-insensitive in SQLite for ASCII.

    'ssl'     -> '%ssl%'   (substring)
    'libssl*' -> 'libssl%' (a glob is anchored like a shell glob)
    'lib?ssl' -> 'lib_ssl'
    """
    escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    if "*" in q or "?" in q:
        return escaped.replace("*", "%").replace("?", "_")
    return f"%{escaped}%"


# --------------------------------------------------------------------------- versions
def _order(c: str) -> int:
    if c == "":
        return 0
    if c.isdigit():
        return 0
    if c.isalpha():
        return ord(c)
    if c == "~":
        return -1
    return ord(c) + 256


def _verrevcmp(a: str, b: str) -> int:
    """dpkg's verrevcmp (lib/dpkg/version.c)."""
    i = j = 0
    while i < len(a) or j < len(b):
        first_diff = 0
        while (i < len(a) and not a[i].isdigit()) or (j < len(b) and not b[j].isdigit()):
            ac = _order(a[i] if i < len(a) else "")
            bc = _order(b[j] if j < len(b) else "")
            if ac != bc:
                return ac - bc
            i += 1
            j += 1
        while i < len(a) and a[i] == "0":
            i += 1
        while j < len(b) and b[j] == "0":
            j += 1
        while i < len(a) and j < len(b) and a[i].isdigit() and b[j].isdigit():
            if not first_diff:
                first_diff = ord(a[i]) - ord(b[j])
            i += 1
            j += 1
        if i < len(a) and a[i].isdigit():
            return 1
        if j < len(b) and b[j].isdigit():
            return -1
        if first_diff:
            return first_diff
    return 0


def _split(version: str) -> tuple[int, str, str]:
    epoch, sep, rest = version.partition(":")
    if not sep or not epoch.isdigit():
        epoch, rest = "0", version
    upstream, dash, revision = rest.rpartition("-")
    if not dash:
        upstream, revision = rest, ""
    return int(epoch), upstream, revision


def compare_versions(a: str, b: str) -> int:
    """Debian version ordering (epoch, upstream, revision; '~' sorts first). Good enough for rpm EVRs."""
    ea, ua, ra = _split(a)
    eb, ub, rb = _split(b)
    if ea != eb:
        return -1 if ea < eb else 1
    return _verrevcmp(ua, ub) or _verrevcmp(ra, rb)


def max_version(versions: list[str]) -> str | None:
    versions = [v for v in versions if v]
    if not versions:
        return None
    best = versions[0]
    for v in versions[1:]:
        if compare_versions(v, best) > 0:
            best = v
    return best


def sort_versions_desc(items: list[dict], key: str = "version") -> list[dict]:
    return sorted(items, key=cmp_to_key(lambda x, y: compare_versions(y[key], x[key])))


# --------------------------------------------------------------------------- pending versions per release
# Versions of different distributions do not compare ("1:1.1.1k-19.el8_10" vs "3.0.13-0ubuntu3.16"):
# the newest pending version is computed per OS release (review B-3, 2.7).
_RELEASE_RE = re.compile(r"^(?P<name>[^\d(]*?)\s*(?P<major>\d+)(?:\.(?P<minor>\d+))?")


def os_release(os_name: str | None, pkg_mgr: str | None = None) -> str:
    """'Ubuntu 24.04.3 LTS' -> 'Ubuntu 24.04', 'Rocky Linux 9.4 (Blue Onyx)' -> 'Rocky Linux 9',
    'AlmaLinux 8.10 (Cerulean Leopard)' -> 'AlmaLinux 8'; unknown OS -> the package manager."""
    text = (os_name or "").strip()
    m = _RELEASE_RE.match(text)
    if not text or not m or not m.group("name").strip():
        return text or pkg_mgr or "unknown"
    name = m.group("name").strip()
    if name.lower().startswith("ubuntu") and m.group("minor"):
        return f"{name} {m.group('major')}.{m.group('minor')}"
    return f"{name} {m.group('major')}"


def pending_by_release(rows: list[dict]) -> dict[str, list[dict]]:
    """rows [{name, version, host_id, os, pkg_mgr}] (one per pending update) ->
    {name: [{release, pkg_mgr, newest, hosts}]}: the newest pending version within each OS release and
    the number of hosts of that release with an update, most hosts first."""
    groups: dict[tuple[str, str], dict] = {}
    for r in rows:
        if not r.get("version"):
            continue
        release = os_release(r.get("os"), r.get("pkg_mgr"))
        g = groups.setdefault((r["name"], release), {"pkg_mgr": r.get("pkg_mgr"), "versions": [], "hosts": set()})
        g["versions"].append(r["version"])
        g["hosts"].add(r["host_id"])
    out: dict[str, list[dict]] = {}
    for (name, release), g in groups.items():
        out.setdefault(name, []).append({"release": release, "pkg_mgr": g["pkg_mgr"],
                                         "newest": max_version(g["versions"]), "hosts": len(g["hosts"])})
    for items in out.values():
        items.sort(key=lambda x: (-x["hosts"], x["release"]))
    return out


# --------------------------------------------------------------------------- history (2.6 #12)
HISTORY_MAX = 500


def _json_list(value) -> list:
    try:
        out = json.loads(value or "[]")
    except ValueError:
        return []
    return out if isinstance(out, list) else []


def package_history(name: str, job_rows: list[dict], checkpoint_rows: list[dict],
                    limit: int = HISTORY_MAX) -> list[dict]:
    """Version events of one base package name, newest first (at most ``limit``).

    patch/rollback  {at, kind, job_id, job_name, host_id, host_name, package, from, to, host_status}
                    from real (not dry-run) jobs; to = None: removed, from = None: newly installed
    checkpoint      {at, kind: "checkpoint", job_id, checkpoint_id, host_id, host_name, package, version}
                    the version recorded before a patch (shows it even when no job changed it)
    ``package`` is the full name (``libfoo:i386``, ``openssl-libs.x86_64``): one base name may have several.
    """
    events: list[dict] = []
    for row in job_rows:
        try:
            params = json.loads(row.get("params_json") or "{}")
        except ValueError:
            params = {}
        if isinstance(params, dict) and params.get("dry_run"):
            continue
        for c in _json_list(row.get("changed_pkgs_json")):
            if not isinstance(c, dict) or base_package_name(str(c.get("name") or "")) != name:
                continue
            events.append({"at": row["at"], "kind": row["kind"], "job_id": row["job_id"],
                           "job_name": row.get("job_name"), "host_id": row["host_id"], "host_name": row["host_name"],
                           "package": c.get("name"), "from": c.get("from"), "to": c.get("to"),
                           "host_status": row.get("host_status")})
    for cp in checkpoint_rows:
        versions: dict[str, list[str]] = {}
        for line in (cp.get("manifest") or "").splitlines():
            pkg, sep, version = line.partition("=")
            if sep and base_package_name(pkg) == name:
                versions.setdefault(pkg, []).append(version)
        for pkg, vers in sorted(versions.items()):
            events.append({"at": cp["created_at"], "kind": "checkpoint", "job_id": cp["job_id"],
                           "checkpoint_id": cp["id"], "host_id": cp["host_id"], "host_name": cp["host_name"],
                           "package": pkg, "version": ", ".join(vers)})
    # newest first; a job sorts after (above) the checkpoint it took at the same time
    events.sort(key=lambda e: (e["at"] or "", e["job_id"] or 0, e["kind"] != "checkpoint"), reverse=True)
    return events[:limit]
