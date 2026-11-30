"""Pre-patch checkpoints: validation of the host report, /etc archives on disk, retention.

A patch job captures, per host and before any package changes (patch.yml):
- the full package manifest (``name=version`` lines) and when each version was unpacked,
- the snapshot timestamp (UTC, ``YYYYMMDDTHHMMSSZ``), installed kernels and the running kernel,
- a ``tar.gz`` of ``/etc`` fetched to ``<data>/checkpoints/<job_id>/<host>/etc.tar.gz`` (not on a dry run),
- the root filesystem snapshot taken with it, or why there is none (``fs_snapshot``, LVM/btrfs).

The host reports the metadata through the usual ``ANSIPATCH_RESULT`` marker with
``"kind": "checkpoint"``; patch.yml also fetches the same JSON to
``<data>/checkpoints/<job_id>/<host>/checkpoint.json`` before any package changes, so the server can store
the checkpoint from that copy when storing the marker failed. This module validates that untrusted payload.
"""
from __future__ import annotations

import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SNAPSHOT_TS_RE = re.compile(r"^\d{8}T\d{6}Z$")
# Debian package names (+ optional :arch) and rpm name.arch; versions incl. epoch and ~.
PKG_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9+._-]{0,199}(:[a-z0-9-]{1,30})?$")
PKG_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+~:_-]{0,199}$")
MAX_PACKAGES = 50_000
ARCHIVE_NAME = "etc.tar.gz"
# Unpack times closer than this belong to the same apt run (one snapshot for all of them).
CLUSTER_GAP_S = 15 * 60


def _s(value: Any, limit: int = 200) -> str | None:
    if value is None or value == "":
        return None
    return str(value)[:limit]


def split_manifest_line(line: Any) -> tuple[str, str] | None:
    if not isinstance(line, str):
        return None
    name, sep, version = line.strip().partition("=")
    if not sep or not PKG_NAME_RE.match(name) or not PKG_VERSION_RE.match(version):
        return None
    return name, version


def parse_manifest(text: str | None) -> dict[str, str]:
    """``name=version`` lines -> {name: version}. apt has one version per name; an rpm install-only
    package (kernel-core.x86_64) has one line per installed version: the FIRST line is kept (such
    packages are kernels, which a rollback never touches)."""
    out: dict[str, str] = {}
    for line in (text or "").splitlines():
        pair = split_manifest_line(line)
        if pair:
            out.setdefault(pair[0], pair[1])
    return out


def cluster_starts(install_times: dict[str, int]) -> dict[str, int]:
    """{name: unpack epoch} -> {name: start of its apt run}.

    Unpack times closer than CLUSTER_GAP_S to the previous one belong to the same apt run; the
    run starts at its earliest time. Non-integer times are ignored.
    """
    times = sorted({t for t in install_times.values() if isinstance(t, int) and not isinstance(t, bool)})
    run_start: dict[int, int] = {}
    start = prev = None
    for t in times:
        if prev is None or t - prev > CLUSTER_GAP_S:
            start = t
        run_start[t] = start
        prev = t
    return {name: run_start[t] for name, t in install_times.items()
            if isinstance(t, int) and not isinstance(t, bool)}


def epoch_snapshot_id(epoch: int) -> str:
    """Unix time -> snapshot.ubuntu.com timestamp YYYYMMDDTHHMMSSZ (UTC)."""
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y%m%dT%H%M%SZ")


# --------------------------------------------------------------------------- snapshot hints
# Rows for db.upsert_snapshot_hints: (name, version, snapshot id). Pure functions so that the
# DB migration (backfill) and the runner (live writes) derive exactly the same hints.
ACTIONABLE_ACTIONS = ("downgrade", "reinstall")


def install_time_hints(manifest: str | None, install_times: dict) -> list[tuple[str, str, str]]:
    """install-time hints of one checkpoint: the start of the apt run that unpacked each version.

    Clustering runs over ALL the checkpoint's unpack times (not only the packages one patch job
    changed), so the same version gets the same run start whichever job asks.
    """
    versions = parse_manifest(manifest)
    starts = cluster_starts({n: t for n, t in (install_times or {}).items() if n in versions})
    return [(name, versions[name], epoch_snapshot_id(start)) for name, start in sorted(starts.items())]


def verified_hints(plan: list, changed: list, snapshots_used: dict | None = None) -> list[tuple[str, str, str]]:
    """verified hints of one successful rollback host: the plan items whose version the host
    reported as installed (real run) or downloaded (dry run) - i.e. served by item["snapshot"], or
    by ``snapshots_used[name]`` when the host reports another one (snapshot probing found it there)."""
    done = {(c.get("name"), c.get("to")) for c in changed or [] if isinstance(c, dict)}
    used = snapshots_used if isinstance(snapshots_used, dict) else {}
    out = []
    for item in plan or []:
        if not isinstance(item, dict) or item.get("action") not in ACTIONABLE_ACTIONS:
            continue
        name, version = item.get("name"), item.get("to")
        snap = str(used.get(name) or item.get("snapshot") or "")
        if (name, version) in done and SNAPSHOT_TS_RE.match(snap) and PKG_NAME_RE.match(str(name)) \
                and PKG_VERSION_RE.match(str(version)):
            out.append((name, version, snap))
    return out


FS_TYPES = ("lvm-thin", "lvm-thick", "btrfs", "none")
LVM_NAME_RE = re.compile(r"^[A-Za-z0-9+_.-]{1,127}$")
SUBVOL_RE = re.compile(r"^(?!\.\.?(/|$))[A-Za-z0-9@._+-]+(/(?!\.\.?(/|$))[A-Za-z0-9@._+-]+){0,15}$")  # no . / .. parts
DEVICE_RE = re.compile(r"^/dev/[A-Za-z0-9/_.:+-]{1,200}$")
FS_SNAPSHOT_NAME_RE = re.compile(r"^(ansipatch|snap)-(\d{1,12})$")
MOUNT_RE = re.compile(r"^/[^\x00-\x1f]{0,299}$")


def _match(regex: re.Pattern, value: Any) -> str | None:
    return value if isinstance(value, str) and regex.match(value) else None


def normalize_fs_snapshot(raw: Any, job_id: int | None = None) -> dict | None:
    """Validate the ``fs_snapshot`` object of a checkpoint marker (helper fs-snapshot create|probe).

    The snapshot name must carry this job's id (ansipatch-<job> / snap-<job>): a stale or foreign
    name is dropped, so the checkpoint is recorded without a usable snapshot."""
    if not isinstance(raw, dict) or raw.get("type") not in FS_TYPES:
        return None
    name = _match(FS_SNAPSHOT_NAME_RE, raw.get("name"))
    if name and job_id is not None and FS_SNAPSHOT_NAME_RE.match(name).group(2) != str(job_id):
        name = None
    kind = raw["type"]
    out = {
        "type": kind, "supported": bool(raw.get("supported")), "reason": _s(raw.get("reason"), 1000), "name": name,
        "vg": _match(LVM_NAME_RE, raw.get("vg")), "lv": _match(LVM_NAME_RE, raw.get("lv")),
        "pool": _match(LVM_NAME_RE, raw.get("pool")), "subvol": _match(SUBVOL_RE, raw.get("subvol")),
        "device": _match(DEVICE_RE, raw.get("device")),
        "size_bytes": raw["size_bytes"] if isinstance(raw.get("size_bytes"), int) and raw["size_bytes"] >= 0 else None,
        "boot_separate": bool(raw.get("boot_separate")),
        "running_kernel": _s(raw.get("running_kernel")),
        "boot_kernels": [str(k)[:200] for k in (raw.get("boot_kernels") or []) if k][:64],
        "split_mounts": [m for m in (raw.get("split_mounts") or []) if _match(MOUNT_RE, m)][:50],
        "other_mounts": [m for m in (raw.get("other_mounts") or []) if _match(MOUNT_RE, m)][:50],
        "replaced": [str(r)[:40] for r in (raw.get("replaced") or []) if _match(FS_SNAPSHOT_NAME_RE, r)][:20],
        # why no snapshot was taken / what went wrong around it (review F-33: kept, shown in the preview)
        "warnings": [str(w)[:1000] for w in (raw.get("warnings") if isinstance(raw.get("warnings"), list) else [])
                     if w][:20],
    }
    if out["reason"] is None and not out["name"] and out["warnings"]:
        out["reason"] = out["warnings"][0]
    # a usable snapshot needs the names a rollback passes to lvconvert / btrfs
    if name and (kind == "none" or (kind == "btrfs" and not (out["subvol"] and out["device"]))
                 or (kind.startswith("lvm") and not (out["vg"] and out["lv"]))):
        out["name"] = None
    return out


def normalize_checkpoint(raw: dict, job_id: int | None = None) -> dict | None:
    """Validate/trim a checkpoint marker from a managed host. None = unusable report."""
    ts = str(raw.get("ts_snapshot") or "")
    if not SNAPSHOT_TS_RE.match(ts):
        return None
    lines: list[str] = []
    names: set[str] = set()
    for line in (raw.get("manifest") or [])[:MAX_PACKAGES]:
        pair = split_manifest_line(line)
        if pair:
            lines.append(f"{pair[0]}={pair[1]}")
            names.add(pair[0])
    times_raw = raw.get("install_times")
    install_times = {}
    if isinstance(times_raw, dict):
        for name, value in times_raw.items():
            if name in names and isinstance(value, int) and not isinstance(value, bool) and value > 0:
                install_times[name] = value
    auto = sorted({a for a in (raw.get("auto") or []) if isinstance(a, str) and PKG_NAME_RE.match(a)})
    kernels = [str(k)[:200] for k in (raw.get("kernels") or []) if k][:64]
    return {
        "ts_snapshot": ts,
        "pkg_mgr": _s(raw.get("pkg_mgr"), 20),
        "os": _s(raw.get("os")),
        "codename": _s(raw.get("codename"), 50),
        "arch": _s(raw.get("arch"), 30),
        "manifest": "\n".join(sorted(lines)),
        "pkg_count": len(names),
        "install_times": install_times,
        "auto_pkgs": auto,
        "kernels": kernels,
        "running_kernel": _s(raw.get("running_kernel")),
        "warnings": [str(w)[:1000] for w in (raw.get("warnings") or []) if w][:50],
        "fs_snapshot": normalize_fs_snapshot(raw.get("fs_snapshot"), job_id),
    }


# --------------------------------------------------------------------------- files
def job_checkpoint_dir(data_dir: Path, job_id: int) -> Path:
    return Path(data_dir) / "checkpoints" / str(job_id)


def archive_relpath(job_id: int, host_name: str) -> str:
    """Where patch.yml fetches the /etc archive, relative to the data dir (host names are validated)."""
    return f"checkpoints/{job_id}/{host_name}/{ARCHIVE_NAME}"


CHECKPOINT_JSON_NAME = "checkpoint.json"


def fetched_checkpoint_path(data_dir: Path, job_id: int, host_name: str) -> Path | None:
    """Where patch.yml fetches the host's checkpoint JSON (review F-05); None if it would leave checkpoints/."""
    return resolve_archive(data_dir, f"checkpoints/{job_id}/{host_name}/{CHECKPOINT_JSON_NAME}")


def resolve_archive(data_dir: Path, relpath: str | None) -> Path | None:
    """Absolute path of a stored archive, refusing anything outside ``<data>/checkpoints``."""
    if not relpath:
        return None
    root = (Path(data_dir) / "checkpoints").resolve()
    path = (Path(data_dir) / relpath).resolve()
    if root not in path.parents:
        return None
    return path


def human_size(size: int | None) -> str:
    if size is None:
        return "-"
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def _prune_empty_dirs(path: Path, stop: Path) -> None:
    while path != stop and stop in path.parents:
        try:
            path.rmdir()  # only succeeds when empty
        except OSError:
            return
        path = path.parent


def remove_archive(data_dir: Path, relpath: str | None) -> None:
    path = resolve_archive(data_dir, relpath)
    if path is None:
        return
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    _prune_empty_dirs(path.parent, (Path(data_dir) / "checkpoints").resolve())


def remove_checkpoint_files(data_dir: Path, rows: list[dict]) -> None:
    """Delete the archives of pruned checkpoint rows (and directories left empty)."""
    for row in rows:
        remove_archive(data_dir, row.get("etc_archive_path"))


def remove_job_checkpoint_dirs(data_dir: Path, job_ids: list[int]) -> None:
    for job_id in job_ids:
        shutil.rmtree(job_checkpoint_dir(data_dir, job_id), ignore_errors=True)
