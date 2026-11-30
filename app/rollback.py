"""Rollback planning (server side): which packages a patch job changed and where to get them back.

A rollback brings the packages that one patch job changed back to the versions recorded in that
job's checkpoint (apt hosts: Ubuntu, old versions from snapshot.ubuntu.com; dnf hosts since 2.6:
``dnf downgrade name-EVR.arch`` from the host's enabled repositories, never ``dnf history undo`` -
measured on the lab: an undo of a transaction that brought a kernel wants to remove the running
kernel-core). It is planned here from data already in the database (checkpoint manifest +
the patch report's ``changed_pkgs``), so the mandatory preview needs no Ansible run; the
rollback playbook re-checks the live versions on each host before changing anything.

Where old versions come from
    An Ubuntu pocket index lists exactly one version per package, so the snapshot of the
    archive taken *at checkpoint time* already lists the new (pending) versions and not the
    installed ones (measured 16/11/2026: ``curl`` 8.5.0-2ubuntu10.16 only, 10.15 gone). Each
    old version is therefore fetched from a snapshot taken while ``-updates`` still listed it.
    Sources, by priority (docs/ROLLBACK-SNAPSHOT-HINTS-DESIGN.md, table ``snapshot_hints``):

    verified      a snapshot an earlier rollback (real, or a dry run that downloaded the .deb)
                  used successfully for this exact (name, version, codename, arch) - any host;
    launchpad     Launchpad's publishing history (app/launchpad.py), when Settings > Snapshot
                  lookup is on;
    install-time  when the old version was unpacked (dpkg ``.list`` mtime in the checkpoint;
                  times of one apt run are grouped, the group's earliest time is the snapshot),
                  the earliest such time any checkpoint recorded. WRONG when the old version was
                  installed after it had been superseded (by an earlier rollback, by hand, from
                  a cache) - review 25/11/2026 jobs #27/#28 - hence the two sources above.

    EVERY actionable item gets a snapshot ID, also versions the normal mirror still publishes
    (base-release versions carry the image-build date): job #12 failed when 7 such versions were
    fetched from a broken normal mirror. The playbook installs from a snapshot-only universe.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from fnmatch import fnmatchcase

from . import launchpad
from .checkpoints import (CLUSTER_GAP_S, PKG_NAME_RE, PKG_VERSION_RE, SNAPSHOT_TS_RE,  # noqa: F401 (re-export)
                          cluster_starts, parse_manifest)
from .db import ACTIVE_JOB_STATUSES, DB, iso
from .packages import base_package_name

# snapshot.ubuntu.com starts on 2023-03-01.
SNAPSHOT_MIN = datetime(2023, 3, 1, tzinfo=timezone.utc)
MANY_SNAPSHOTS = 8
ACTIONABLE = ("downgrade", "reinstall")
SNAPSHOT_SOURCES = ("verified", "launchpad", "install-time")
# Kernel images/modules/meta packages: never downgraded (the old kernel stays bootable).
KERNEL_GLOBS = (
    "linux-image-*", "linux-headers-*", "linux-modules-*", "linux-tools-*", "linux-cloud-tools-*",
    "linux-signed-*", "linux-objects-*", "linux-buildinfo-*", "linux-generic*", "linux-virtual*",
    "linux-kvm*", "linux-aws*", "linux-azure*", "linux-gcp*", "linux-oracle*", "linux-ibm*",
    "linux-lowlatency*", "linux-oem-*", "linux-hwe-*", "linux-firmware*",
    # RHEL family (matched on the name without .arch): kernel, kernel-core, kernel-modules*, kmod-*
    "kernel", "kernel-*", "kmod-*",
)
EXCLUDE_TOKEN_RE = re.compile(r"^[A-Za-z0-9.+_:~*?\[\]-]{1,100}$")

# Shown on every preview with an apt host (ROLLBACK-RESEARCH.md section 3).
WARNINGS_APT = [
    "Maintainer scripts are not reversed: users, enabled services and data migrations done by the "
    "newer packages' postinst scripts stay as they are.",
    "Database/schema migrations are not reversed: a downgraded database server may not read data "
    "already upgraded. Such packages are excluded (Settings > Rollback exclusions) - use application "
    "backups for them.",
    "Configuration files are not restored: the downgrade keeps the current /etc (including "
    ".dpkg-old/.dpkg-dist files). The /etc archive taken before the patch is kept on the AnsiPatch "
    "server for comparison or manual restore.",
    "Kernels are not touched: the new kernel stays installed and remains the default. Boot the previous "
    "kernel from the GRUB menu, or remove the new kernel package by hand.",
    "Running services keep the replaced libraries in memory until restarted: keep 'restart services' "
    "on (needrestart - this includes Docker, whose containers then restart) or reboot.",
    "Every old version is downloaded from snapshot.ubuntu.com only - never from the host's normal "
    "mirror (through the host's apt proxy; amd64/i386 only, history starts March 2023; the package "
    "lists of the release pocket are ~20 MB per host).",
]
STANDING_WARNINGS = WARNINGS_APT  # name before 2.6
# Shown on every preview with a dnf host.
WARNINGS_DNF = [
    "dnf: old versions must still be in the enabled repositories - AlmaLinux/Rocky keep them inside one "
    "point release; earlier point releases live on the vault repository and are not used.",
    "dnf: rpm scriptlets (%postun/%posttrans) of the newer packages are not reversed.",
    "dnf: /etc (including .rpmnew/.rpmsave files) is not restored - compare it with the checkpoint archive.",
    "Kernels are not touched: the new kernel stays installed and remains the default. Boot the previous "
    "kernel from the GRUB menu, or remove the new kernel package by hand.",
    "Running services keep the replaced libraries in memory until restarted: keep 'restart services' "
    "on (needs-restarting -s; sshd, dbus and systemd units are skipped) or reboot.",
]
SNAPSHOT_ARCHES = ("amd64", "i386")
PKG_MANAGERS = ("apt", "dnf")


class RollbackError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class PlanChanged(RollbackError):
    """POST rollback with a fingerprint that no longer matches the plan (review F-22): 409 + new preview."""

    def __init__(self, preview: dict):
        super().__init__(409, "the rollback plan changed since the preview - check it again before starting")
        self.preview = preview


# --------------------------------------------------------------------------- pure helpers
def parse_exclude(value: str | list | None) -> list[str]:
    """``"postgresql*, mysql*  mariadb*"`` -> ['postgresql*', 'mysql*', 'mariadb*'] (deduplicated)."""
    tokens = value if isinstance(value, list) else re.split(r"[\s,]+", value or "")
    out: list[str] = []
    for token in tokens:
        token = str(token).strip()
        if token and token not in out:
            out.append(token)
    return out


def validate_exclude(value: str) -> str:
    """Normalise the rollback_exclude setting; raises ValueError on a bad pattern."""
    patterns = parse_exclude(value)
    for p in patterns:
        if not EXCLUDE_TOKEN_RE.match(p):
            raise ValueError(f"invalid package pattern {p!r} (letters, digits, . + _ : ~ - and globs * ? [])")
    return ", ".join(patterns)


def base_name(name: str) -> str:
    """libfoo:i386 -> libfoo"""
    return name.split(":", 1)[0]


def match_glob(name: str, patterns: list[str] | tuple[str, ...]) -> str | None:
    """Return the first pattern matching the package (with or without its :arch / .arch suffix)."""
    names = {name, base_name(name), base_package_name(name)}
    for pattern in patterns:
        if any(fnmatchcase(n, pattern) for n in names):
            return pattern
    return None


def is_kernel(name: str) -> bool:
    return match_glob(name, KERNEL_GLOBS) is not None


def snapshot_id(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def parse_snapshot_id(value: str) -> datetime:
    return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)


def classify(changed: list[dict], manifest: dict[str, str], exclude: list[str],
             auto: set[str] | None = None) -> list[dict]:
    """Turn a patch report's changed packages into plan items.

    action: downgrade (back to the checkpoint version) | reinstall (removed by the patch) |
            excluded (matches rollback_exclude) | kernel (never touched) |
            new (installed by the patch, nothing to go back to) | invalid (unexpected name/version)
    """
    auto = auto or set()
    items: list[dict] = []
    seen: set[str] = set()
    for c in changed:
        name = str(c.get("name") or "")
        if not name or name in seen:
            continue
        seen.add(name)
        old = manifest.get(name)
        item = {"name": name, "from": c.get("to"), "to": old, "action": "downgrade", "reason": None,
                "snapshot": None, "snapshot_source": None, "installed_at": None, "auto": name in auto}
        if old is None:
            item["action"], item["reason"] = "new", "installed by the patch - no previous version to go back to"
        elif c.get("to") == old:
            continue  # nothing changed after all
        elif not PKG_NAME_RE.match(name) or not PKG_VERSION_RE.match(old):
            item["action"], item["reason"] = "invalid", "unexpected package name or version - skipped"
        elif is_kernel(name):
            item["action"], item["reason"] = "kernel", "kernel packages are not touched (boot the old kernel from GRUB)"
        elif (pattern := match_glob(name, exclude)):
            item["action"], item["reason"] = "excluded", f"matches rollback exclusion '{pattern}' (stateful package)"
        elif c.get("to") is None:
            item["action"] = "reinstall"
        items.append(item)
    order = {"downgrade": 0, "reinstall": 1, "excluded": 2, "kernel": 3, "new": 4, "invalid": 5}
    items.sort(key=lambda i: (order[i["action"]], i["name"]))
    return items


def assign_snapshots(items: list[dict], install_times: dict[str, int], ts_checkpoint: str,
                     hints: dict[tuple[str, str], dict] | None = None) -> list[str]:
    """Give each actionable item the snapshot ID to download its old version (``item["to"]``) from.

    Per item, ``hints`` ({(name, version): {snapshot, source}} from db.snapshot_hints) decide:
    verified > launchpad > install-time. install-time = the start of the apt run that unpacked
    the old version on this host (install times closer than CLUSTER_GAP_S are one run) or the
    earliest start any checkpoint recorded (install-time hint), whichever is earlier; without
    any install time, the checkpoint time. launchpad and install-time are clamped to
    [2023-03-01, checkpoint time]; a verified snapshot is used as is (it served this version).
    Sets ``snapshot``, ``snapshot_source`` and ``installed_at``; returns the distinct snapshot IDs.
    """
    hints = hints or {}
    upper = parse_snapshot_id(ts_checkpoint)
    actionable = [i for i in items if i["action"] in ACTIONABLE]
    starts = cluster_starts({i["name"]: install_times.get(i["name"]) for i in actionable})
    for item in actionable:
        source = "install-time"
        if item["name"] in starts:
            item["installed_at"] = iso(datetime.fromtimestamp(install_times[item["name"]], timezone.utc))
            when = datetime.fromtimestamp(starts[item["name"]], timezone.utc)
        else:
            when = upper
        hint = hints.get((item["name"], item.get("to")))
        if hint and hint.get("source") in ("verified", "launchpad") and SNAPSHOT_TS_RE.match(str(hint["snapshot"])):
            when, source = parse_snapshot_id(hint["snapshot"]), hint["source"]
        elif hint and hint.get("source") == "install-time" and SNAPSHOT_TS_RE.match(str(hint["snapshot"])):
            when = min(when, parse_snapshot_id(hint["snapshot"]))
        if source != "verified":
            when = min(max(when, SNAPSHOT_MIN), upper)
        item["snapshot"], item["snapshot_source"] = snapshot_id(when), source
    return sorted({i["snapshot"] for i in actionable})


def rollback_targets(items: list[dict]) -> list[dict]:
    """What the playbook gets for one host: only the packages to install. ``from`` = the version(s) the
    patch report says it installed (None: it removed the package); the helper refuses a host whose live
    version is neither that nor the target (review F-22)."""
    return [{"name": i["name"], "version": i["to"], "from": i.get("from"), "snapshot": i.get("snapshot"),
             "auto": bool(i.get("auto"))}
            for i in items if i.get("action") in ACTIONABLE]


def plan_fingerprint(hosts: list[dict], exclude: list[str], method: str) -> str:
    """sha256 of what the operator approves in a preview, for one method (review F-22).

    packages: per host (by id) eligible/refused + every plan item (name, action, from, to) and the
    exclusion patterns; fs: per host the snapshot it would merge. Snapshot ids, warnings and Launchpad
    results are left out: they may change between two previews without changing what is rolled back."""
    ordered = sorted(hosts, key=lambda h: (h["host_id"] is None, h["host_id"] or 0, h["host_name"]))
    if method == "fs":
        rows = [[h["host_id"], h["host_name"], bool(h["fs"]["available"]), h["fs"].get("snapshot"),
                 h["fs"].get("type")] for h in ordered]
        exclude = []
    else:
        rows = [[h["host_id"], h["host_name"], bool(h["eligible"]), bool(h["refused"]),
                 [[i["name"], i["action"], i.get("from"), i.get("to")] for i in h["items"]]] for h in ordered]
    text = json.dumps({"method": method, "exclude": list(exclude), "hosts": rows}, sort_keys=True,
                      separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def counts(items: list[dict]) -> dict[str, int]:
    out = {k: 0 for k in ("downgrade", "reinstall", "excluded", "kernel", "new", "invalid")}
    for i in items:
        out[i["action"]] = out.get(i["action"], 0) + 1
    return out


RUNNING_REASON = "the job is still queued or running"

FS_WARNING = ("Filesystem snapshot rollback: everything written on the root filesystem since the checkpoint is "
              "lost (logs, data under /, databases on /); separate mounts (/boot, /home, /var/lib/... on other "
              "volumes) are NOT reverted; the host reboots.")


def fs_availability(db: DB, host: dict | None, checkpoint: dict | None) -> dict:
    """Can this host be rolled back with the checkpoint's filesystem snapshot?

    Available when the checkpoint recorded a snapshot that is still the host's current one (a later
    patch replaces it: one AnsiPatch snapshot per host), was not used or removed, the root is not
    split (/usr, /var on other volumes) and no job is queued/running on the host."""
    fs = (checkpoint or {}).get("fs_snapshot") or {}
    out = {"available": False, "reason": None, "snapshot": fs.get("name"), "type": fs.get("type"),
           "boot_separate": bool(fs.get("boot_separate")), "kernel_at_checkpoint": fs.get("running_kernel"),
           "other_mounts": fs.get("other_mounts") or [], "replaced_by": None}

    def no(reason: str) -> dict:
        out["reason"] = reason
        return out

    if host is None:
        return no("the host was deleted from AnsiPatch")
    if checkpoint is None:
        return no("no checkpoint for this host")
    if not fs:
        return no("no filesystem snapshot (the checkpoint predates AnsiPatch 2.6)")
    if fs.get("split_mounts"):
        return no(f"{', '.join(fs['split_mounts'])} on another volume: a root snapshot would revert only part of the system")
    if not fs.get("name"):  # the stored reason / warning first (review F-33: a failed lvcreate is not "off")
        return no(fs.get("reason") or "; ".join(fs.get("warnings") or []) or (
            "filesystem snapshots are off or this was a dry run" if fs.get("supported")
            else "no filesystem snapshot was taken"))
    if fs.get("used_at"):
        return no(f"the snapshot was already merged by job #{fs.get('used_by_job')}")
    if fs.get("removed_at"):
        return no(f"the snapshot was removed (job #{fs.get('removed_by_job')})")
    current = db.latest_fs_checkpoint(host["id"])
    if current is None or current["id"] != checkpoint["id"]:
        if current is not None:
            out["replaced_by"] = current["job_id"]
        return no(f"filesystem snapshot replaced by job #{current['job_id']}" if current else
                  "the snapshot is no longer the host's current one")
    active = db.host_active_jobs(host["id"])
    if active:
        return no(f"job #{active[0]['id']} ({active[0]['kind']}) is {active[0]['status']} on this host")
    out["available"] = True
    return out


def fs_snapshot_label(fs: dict) -> str:
    """vg0/ansipatch-130 (LVM) or .ansipatch/snap-130 of @ (btrfs)."""
    if str(fs.get("type") or "").startswith("lvm"):
        return f"{fs.get('vg')}/{fs.get('name')}"
    return f".ansipatch/{fs.get('name')} of {fs.get('subvol')}"


def fs_plan(checkpoint: dict) -> dict:
    """What rollback-fs.yml gets for one host (helper load_fs_plan validates it again)."""
    fs = checkpoint.get("fs_snapshot") or {}
    return {"type": fs.get("type"), "vg": fs.get("vg"), "lv": fs.get("lv"), "name": fs.get("name"),
            "subvol": fs.get("subvol"), "device": fs.get("device"), "boot_separate": bool(fs.get("boot_separate")),
            "kernel": fs.get("running_kernel")}


def rollback_availability(job: dict, checkpoints: list[dict]) -> tuple[bool, str | None]:
    """Can a rollback be started from this (patch) job? -> (available, reason when not)."""
    if job["kind"] != "patch":
        return False, "only patch jobs can be rolled back"
    if job["params"].get("dry_run"):
        return False, "dry run - nothing was changed"
    if job["status"] in ACTIVE_JOB_STATUSES:
        return False, RUNNING_REASON
    if not checkpoints:
        return False, "no checkpoint was captured by this job (it predates AnsiPatch v2, or no host was reached)"
    return True, None


# --------------------------------------------------------------------------- preview
def _actionable_pairs(entry: dict) -> list[tuple[str, str]]:
    return [(i["name"], i["to"]) for i in entry["items"] if i["action"] in ACTIONABLE]


def _launchpad_lookups(db: DB, pending: list[tuple[dict, dict]], mode: str | None) -> tuple[set, set]:
    """Ask Launchpad for the versions without a verified/launchpad hint; store what it answers.

    Returns (keys Launchpad placed in the release pocket only, keys whose lookup failed).
    """
    want: dict[tuple, datetime] = {}
    for entry, cp in pending:
        codename, arch = cp.get("codename"), cp.get("arch")
        if not codename or not arch:
            continue
        pairs = _actionable_pairs(entry)
        known = db.snapshot_hints(codename, arch, pairs)
        upper = parse_snapshot_id(cp["ts_snapshot"])
        for name, version in pairs:
            if known.get((name, version), {}).get("source") in ("verified", "launchpad"):
                continue
            key = (name, version, codename, arch)
            want[key] = max(want.get(key, upper), upper)
    if mode != "launchpad" or not want:
        return set(), set()
    found, no_entry, failed = launchpad.lookup_many(want, fetch=launchpad.fetch_json)
    by_platform: dict[tuple[str, str], list] = {}
    for (name, version, codename, arch), when in found.items():
        by_platform.setdefault((codename, arch), []).append((name, version, snapshot_id(when)))
    for (codename, arch), rows in by_platform.items():
        db.upsert_snapshot_hints(codename, arch, rows, "launchpad")
    return no_entry, failed


def _assign_entry_snapshots(db: DB, entry: dict, checkpoint: dict, release_only: set, failed: set) -> None:
    """Snapshot per item from the stored hints + the checkpoint, and the warnings about it."""
    codename, arch = checkpoint.get("codename"), checkpoint.get("arch")
    hints = db.snapshot_hints(codename, arch, _actionable_pairs(entry))
    entry["snapshots"] = assign_snapshots(entry["items"], checkpoint.get("install_times") or {},
                                          checkpoint["ts_snapshot"], hints)
    actionable = [i for i in entry["items"] if i["action"] in ACTIONABLE]
    warnings = entry["warnings"]
    fallback = snapshot_id(min(max(parse_snapshot_id(checkpoint["ts_snapshot"]), SNAPSHOT_MIN),
                               parse_snapshot_id(checkpoint["ts_snapshot"])))
    unknown = sum(1 for i in actionable if i["snapshot_source"] == "install-time" and not i["installed_at"]
                  and i["snapshot"] == fallback)
    if unknown:
        warnings.append(f"install time unknown for {unknown} package(s): the checkpoint snapshot is used for them")
    unreachable = sum(1 for i in actionable if (i["name"], i["to"], codename, arch) in failed)
    if unreachable:
        warnings.append(f"Launchpad not reachable: {unreachable} package(s) rely on install time only")
    install_only = sum(1 for i in actionable if i["snapshot_source"] == "install-time"
                       and (i["name"], i["to"], codename, arch) not in release_only)
    if install_only:
        warnings.append(f"{install_only} package(s) rely on the install time only (not verified): a version "
                        "installed by an earlier rollback or by hand may not be in that snapshot")
    if len(entry["snapshots"]) > MANY_SNAPSHOTS:
        warnings.append(f"old versions span {len(entry['snapshots'])} snapshots (~5 MB of package lists each)")


def _host_entry(db: DB, job_id: int, jh: dict, checkpoint: dict | None, exclude: list[str]) -> dict:
    entry: dict = {
        "fs": {"available": False, "reason": "no checkpoint for this host", "snapshot": None, "type": None,
               "boot_separate": False, "kernel_at_checkpoint": None, "other_mounts": [], "replaced_by": None},
        "host_id": jh["host_id"], "host_name": jh["host_name"], "job_status": jh["status"],
        "eligible": False, "refused": False, "error": None, "warnings": [], "items": [],
        "counts": counts([]), "snapshots": [], "checkpoint": None, "pkg_mgr": None, "os": None,
        "method": "packages",
    }

    def refuse(message: str) -> dict:
        entry["refused"], entry["error"] = True, message
        return entry

    host = db.get_host(jh["host_id"]) if jh["host_id"] is not None else None
    if host is None:
        entry["fs"]["reason"] = "the host was deleted from AnsiPatch"
        return refuse("the host was deleted from AnsiPatch")
    entry["pkg_mgr"] = (checkpoint or {}).get("pkg_mgr") or host.get("pkg_mgr")
    entry["os"] = (checkpoint or {}).get("os") or host.get("os")
    if checkpoint is None:
        return refuse("no checkpoint for this host (it was not reached, the patch stopped before the "
                      "checkpoint, the checkpoint was pruned, or the job predates AnsiPatch v2)")
    entry["checkpoint"] = {k: checkpoint.get(k) for k in (
        "id", "created_at", "ts_snapshot", "pkg_count", "kernels", "running_kernel", "has_etc_archive",
        "etc_archive_size")}
    entry["fs"] = fs_availability(db, host, checkpoint)
    if entry["pkg_mgr"] not in PKG_MANAGERS:
        return refuse(f"unsupported package manager {entry['pkg_mgr']!r}: rollback supports apt and dnf")
    if entry["pkg_mgr"] == "apt" and not str(entry["os"] or "").startswith("Ubuntu"):
        return refuse(f"rollback downloads old versions from snapshot.ubuntu.com: Ubuntu hosts only "
                      f"(this host runs {entry['os'] or 'an unknown OS'})")
    if entry["pkg_mgr"] == "apt" and checkpoint.get("arch") and checkpoint["arch"] not in SNAPSHOT_ARCHES:
        return refuse(f"snapshot.ubuntu.com covers amd64/i386 only (Ubuntu primary archive) - this host is "
                      f"{checkpoint['arch']}: roll back by hand")

    items = classify(jh["changed_pkgs"], parse_manifest(checkpoint.get("manifest")), exclude,
                     set(checkpoint.get("auto_pkgs") or []))
    entry["items"], entry["counts"] = items, counts(items)
    if entry["pkg_mgr"] == "apt":
        entry["_classified"] = True  # snapshots are assigned by build_preview (after Launchpad lookups)
    else:  # dnf: the host's enabled repositories serve the old versions (no snapshot)
        for item in items:
            if item["action"] in ACTIONABLE:
                item["snapshot_source"] = "repo"
    actionable = entry["counts"]["downgrade"] + entry["counts"]["reinstall"]

    warnings = entry["warnings"]
    if jh["status"] == "failed":
        warnings.append("the patch failed on this host - the package list comes from its failure report")
    for later in db.host_jobs_after(jh["host_id"], job_id):
        if later["status"] in ACTIVE_JOB_STATUSES:
            warnings.append(f"job #{later['id']} ({later['kind']}) is {later['status']} on this host")
        else:
            warnings.append(f"job #{later['id']} ({later['kind']}) changed this host after job #{job_id}: "
                            "versions may differ - the rollback re-checks the live versions first")

    if not actionable:
        entry["error"] = ("nothing to roll back: the patch changed no package on this host" if not items else
                          "nothing to roll back: every changed package is new, a kernel or excluded")
        return entry
    entry["eligible"] = True
    return entry


def build_preview(db: DB, job_id: int, host_ids: list[int] | None = None) -> dict:
    """Per-host rollback plan of a patch job. Raises RollbackError for jobs that cannot be rolled back."""
    job = db.get_job(job_id)
    if job is None:
        raise RollbackError(404, "job not found")
    checkpoints = db.job_checkpoints(job_id)
    available, reason = rollback_availability(job, list(checkpoints.values()))
    if not available:
        raise RollbackError(409 if reason == RUNNING_REASON else 400, f"job #{job_id} cannot be rolled back: {reason}")
    rows = db.job_hosts(job_id)
    if host_ids:
        unknown = set(host_ids) - {r["host_id"] for r in rows}
        if unknown:
            raise RollbackError(400, f"host id(s) {sorted(unknown)} are not part of job #{job_id}")
        rows = [r for r in rows if r["host_id"] in set(host_ids)]
    settings = db.get_settings()
    exclude = parse_exclude(settings["rollback_exclude"])
    hosts, pending = [], []
    for r in rows:
        checkpoint = checkpoints.get(r["host_name"])
        entry = _host_entry(db, job_id, r, checkpoint, exclude)
        if entry.pop("_classified", False):
            pending.append((entry, checkpoint))
        hosts.append(entry)
    release_only, failed = _launchpad_lookups(db, pending, settings.get("snapshot_lookup"))
    for entry, checkpoint in pending:
        _assign_entry_snapshots(db, entry, checkpoint, release_only, failed)
    managers = {h["pkg_mgr"] for h in hosts if not h["refused"]}
    warnings = (WARNINGS_APT if "apt" in managers or not managers else []) + (
        [w for w in WARNINGS_DNF if w not in WARNINGS_APT] if "dnf" in managers else [])
    whole = not host_ids  # a fingerprint covers every host of the job (what the rollback dialog shows)
    return {
        "source_job": {k: job[k] for k in ("id", "kind", "status", "created_at", "finished_at", "params")},
        "exclude_patterns": exclude,
        "warnings": warnings,
        "fs_warning": FS_WARNING,
        "hosts": hosts,
        "eligible_hosts": [h["host_id"] for h in hosts if h["eligible"]],
        "eligible_hosts_fs": [h["host_id"] for h in hosts if h["fs"]["available"]],
        "fingerprint": plan_fingerprint(hosts, exclude, "packages") if whole else None,
        "fingerprint_fs": plan_fingerprint(hosts, exclude, "fs") if whole else None,
    }


def check_fingerprint(db: DB, job_id: int, method: str, fingerprint: str) -> dict:
    """The full preview when ``fingerprint`` (from an earlier preview) still matches it, else PlanChanged."""
    preview = build_preview(db, job_id)
    current = preview["fingerprint_fs"] if method == "fs" else preview["fingerprint"]
    if fingerprint != current:
        raise PlanChanged(preview)
    return preview


def restrict_preview(preview: dict, job_id: int, host_ids: list[int] | None) -> dict:
    """The preview limited to ``host_ids`` (same 400 as build_preview for ids not in the job)."""
    if not host_ids:
        return preview
    unknown = set(host_ids) - {h["host_id"] for h in preview["hosts"]}
    if unknown:
        raise RollbackError(400, f"host id(s) {sorted(unknown)} are not part of job #{job_id}")
    return dict(preview, hosts=[h for h in preview["hosts"] if h["host_id"] in set(host_ids)])


def split_hosts(preview: dict, method: str = "packages") -> tuple[list[dict], list[dict]]:
    """(hosts that can be rolled back, hosts left out with their reason) for the method."""
    if method == "fs":
        eligible = [h for h in preview["hosts"] if h["fs"]["available"]]
        left_out = [dict(h, error=h["fs"]["reason"]) for h in preview["hosts"] if not h["fs"]["available"]]
        return eligible, left_out
    eligible = [h for h in preview["hosts"] if h["eligible"]]
    left_out = [h for h in preview["hosts"] if not h["eligible"]]
    return eligible, left_out


def select_rollback_hosts(db: DB, job_id: int, params: dict, strict: bool = True,
                          fingerprint: str | None = None) -> tuple[list[dict], list[dict]]:
    """Preview + host selection shared by the API and scheduled rollbacks -> (selected, left out).

    ``params`` = models.RollbackParams. ``strict``: an explicit host list must be entirely
    eligible (the API); a scheduled rollback (strict=False) leaves out the hosts that are no longer
    eligible when it fires, like the API does for "every host". ``fingerprint`` (API): the plan must
    still be the one the operator previewed (PlanChanged otherwise). Raises RollbackError (400 when
    nothing is left to roll back)."""
    if fingerprint is not None:
        preview = check_fingerprint(db, job_id, params.get("method") or "packages", fingerprint)
        preview = restrict_preview(preview, job_id, params.get("hosts") or None)
    else:
        preview = build_preview(db, job_id, params.get("hosts") or None)
    selected, left_out = split_hosts(preview, params.get("method") or "packages")
    reasons = "; ".join(f"{h['host_name']}: {h['error']}" for h in left_out)
    if strict and params.get("hosts") and left_out:
        raise RollbackError(400, f"cannot roll back {reasons}")
    if not selected:
        raise RollbackError(400, f"nothing to roll back in job #{job_id}" + (f" - {reasons}" if reasons else ""))
    return selected, left_out
