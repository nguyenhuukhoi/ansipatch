"""Job execution: asyncio queue + ansible-runner (run_async); events go to SQLite and WebSocket.

Threading model
- The dispatcher and job coroutines live on the asyncio loop.
- ansible-runner runs each playbook in its own thread and calls ``JobContext.on_event``
  from that thread; DB access is lock-protected and WebSocket publishing hops back to the
  loop with ``call_soon_threadsafe``.
- Cancelling sets a flag that ansible-runner polls through ``cancel_callback`` (~every 5 s).
  Killing ansible-playbook skips the playbooks' ``always`` cleanup, so a canceled or timed-out
  job is followed by ansible/cleanup.yml (helper directories), outside the job slots.
- ``jobs.cleanup_pending`` (schema v6) is 1 from job start until the helper directories are known
  to be gone. A job interrupted by a service stop keeps it (systemd kills ansible-playbook with the
  service; there is no time to clean up then) and is cleaned up at the next start.
  Per host (2.7, review F-25): a cleanup run that could not clean every host (unreachable, failed)
  keeps cleanup_pending = 1 and records ``summary.cleanup = {done, failed: {host: reason}, attempts}``;
  the next start retries the failed hosts only, at most MAX_CLEANUP_ATTEMPTS runs in all, then gives
  up (cleanup_pending = 0, ``gave_up``: remove the directories by hand).
- Rescan after an interrupted package job (2.7, review F-14): apt/dnf finish their transaction even
  when ansible-playbook dies (measured on the lab), so a patch/rollback host that was RUNNING when the
  job was canceled, timed out or interrupted may have changed packages that the job never reported.
  Such hosts are listed in ``summary.rescan_hosts`` and a scan job "Rescan after interrupted job #N"
  (trigger ``auto:rescan``) is queued after the cleanup run (``summary.rescan_job_id``); after a
  restart, after the cleanup of the next start. Never while the service is stopping.
- Per-host exclusivity (2.7, review F-03): a queued job starts only when none of its hosts is in a
  running job, nor in a job queued before it that is still waiting. A job held back that way stays
  ``queued`` (cancel works as for any queued job) and does not block later jobs on other hosts;
  ``waiting_for()`` says which host/job it waits for. ``max_concurrent_jobs`` still applies, in
  queue order.
- The event loop never waits on the database (2.7, review F-23): the DB connection is shared behind
  one lock, and a runner thread can hold it for a large executemany. Every DB call of the
  dispatcher, job and cleanup coroutines goes through ``asyncio.to_thread``; ``max_concurrent_jobs``
  is cached (re-read by the dispatcher after ``wake()``, which the settings API calls).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import signal
import sys
import threading
from collections import Counter
from pathlib import Path
from typing import Any

from .checkpoints import (CHECKPOINT_JSON_NAME, PKG_NAME_RE, SNAPSHOT_TS_RE, archive_relpath, fetched_checkpoint_path,
                          human_size, install_time_hints, job_checkpoint_dir, normalize_checkpoint, remove_archive,
                          remove_job_checkpoint_dirs, resolve_archive, verified_hints)
from .db import DB, SETTING_DEFAULTS, UNFINISHED_HOST_STATUSES, DBClosed, utcnow
from .etcdiff import (MAX_RESTORE_FILES, RESTORE_ARCHIVE_NAME, ArchiveError, build_restore_archive, compare_archives,
                      live_archive_path)
from .packages import parse_package_dump
from .rollback import fs_plan, fs_snapshot_label, rollback_targets, select_rollback_hosts

log = logging.getLogger("ansipatch.runner")

MARKER = "ANSIPATCH_RESULT"
PLAYBOOKS = {"scan": "scan.yml", "patch": "patch.yml", "rollback": "rollback.yml", "reboot": "reboot.yml",
             "etc-diff": "etc.yml", "etc-restore": "etc.yml"}
ETC_KINDS = ("etc-diff", "etc-restore")
PACKAGE_JOB_KINDS = ("patch", "rollback")  # kinds whose host status is "changed" when packages changed
FS_ROLLBACK_PLAYBOOK = "rollback-fs.yml"  # rollback jobs with params.method = "fs"
OK_HOST_STATUSES = ("ok", "changed")
STATS_KEYS = ("ok", "changed", "failures", "dark", "skipped", "rescued", "ignored", "processed")
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
MAX_FORKS = 25
INVENTORY_KINDS = ("scan", "patch", "rollback")  # playbooks that fetch the installed-package list
CLEANUP_PLAYBOOK = "cleanup.yml"
CLEANUP_TIMEOUT_S = 120
MAX_CLEANUP_ATTEMPTS = 3  # cleanup runs per job (the job's own run + retries at the next starts)
# stop() waits this long for running jobs and cleanup runs (all together) before the lifespan closes the
# database; systemd's TimeoutStopSec=60 (deploy/ansipatch.service) leaves room for uvicorn (review F-24)
STOP_TIMEOUT_S = 40
MAX_CHECKPOINT_JSON_BYTES = 64 * 1024 * 1024  # a fetched checkpoint.json (manifest of every package)
# Output of a managed host is untrusted and bounded (review F-20):
MAX_DUMP_BYTES = 32 * 1024 * 1024      # installed-package dump read per host (the rest is cut, warning)
MAX_MARKER_BYTES = 4 * 1024 * 1024     # one ANSIPATCH_RESULT payload (larger = ignored, warning)
MAX_EVENT_STDOUT = 64 * 1024           # characters of one stored job event
MAX_JOB_EVENTS = 50_000                # Ansible output events stored per job run (then one "log truncated")
MAX_RESULT_ITEMS = 20_000              # entries of a marker's updates / changed lists (review F-35)
SNAPSHOT_PROBE_MAX_DEFAULT = SETTING_DEFAULTS["snapshot_probe_max"]
# (job summary error, host error) of a run that ended without ansible-playbook finishing on its own
INTERRUPTED_BY_STOP = ("interrupted: AnsiPatch was stopped while the job ran", "interrupted by server restart")
INTERRUPTED_BY_KILL = ("interrupted: ansible-playbook was killed by a signal before it finished",
                       "interrupted: ansible-playbook was killed")
RESCAN_TRIGGER = "auto:rescan"


def job_packages_dir(data_dir: Path, job_id: int) -> Path:
    """Where the playbooks fetch each host's installed-package dump (<host>.tsv)."""
    return Path(data_dir) / "jobs" / str(job_id) / "packages"


class NoTargets(ValueError):
    """Raised when a job's target selection matches no host."""


class JobFinished(Exception):
    """Raised when canceling a job that already finished; ``status`` is its final status."""

    def __init__(self, status: str):
        super().__init__(status)
        self.status = status


# --------------------------------------------------------------------------- pure helpers
class MarkerTooLarge(ValueError):
    """An ANSIPATCH_RESULT payload above MAX_MARKER_BYTES (not parsed)."""


def parse_marker(text: Any) -> dict | None:
    """Return the JSON object of the first ``ANSIPATCH_RESULT {...}`` line in ``text``.
    Raises MarkerTooLarge for a payload above MAX_MARKER_BYTES (never json-parsed, review F-20)."""
    if not isinstance(text, str) or MARKER not in text:
        return None
    for line in text.splitlines():
        idx = line.find(MARKER)
        if idx < 0:
            continue
        payload = line[idx + len(MARKER):].strip()
        if len(payload) > MAX_MARKER_BYTES:
            raise MarkerTooLarge(f"result marker of {len(payload)} characters (limit {MAX_MARKER_BYTES})")
        try:
            obj = json.loads(payload)
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def _marker_texts(event: dict) -> list[Any]:
    data = event.get("event_data") or {}
    res = data.get("res")
    candidates: list[Any] = []
    if isinstance(res, dict):
        candidates.append(res.get("stdout"))
        lines = res.get("stdout_lines")
        if isinstance(lines, list) and len(lines) <= 100_000:
            candidates.append("\n".join(str(x) for x in lines))
        candidates.append(res.get("msg"))
    candidates.append(event.get("stdout"))
    return candidates


def find_marker(event: dict) -> tuple[dict | None, str | None]:
    """(marker, None) or (None, why an oversized marker was ignored) - see extract_marker."""
    too_large = None
    for text in _marker_texts(event):
        try:
            found = parse_marker(text)
        except MarkerTooLarge as exc:
            too_large = str(exc)
            continue
        if found is not None:
            return found, None
    return None, too_large


def extract_marker(event: dict) -> dict | None:
    """Find a result marker in an ansible-runner event (res.stdout, res.stdout_lines, res.msg, stdout)."""
    return find_marker(event)[0]


def clip_stdout(text: str) -> str:
    """Event output as stored: ANSI colours removed, at most MAX_EVENT_STDOUT characters (review F-20)."""
    extra = len(text) - MAX_EVENT_STDOUT
    if extra > 0:
        text = text[:MAX_EVENT_STDOUT]
    text = ANSI_RE.sub("", text).rstrip()
    if extra > 0:
        text += f"\n... [{extra} more characters not stored]"
    return text


def _s(value: Any, limit: int = 300) -> str | None:
    if value is None or value == "":
        return None
    return str(value)[:limit]


def _items(value: Any) -> list:
    """The first MAX_RESULT_ITEMS entries of a marker list (anything else: none)."""
    return value[:MAX_RESULT_ITEMS] if isinstance(value, list) else []


def normalize_result(raw: dict) -> dict:
    """Validate/trim a marker payload coming from a managed host (never trust its shape)."""
    updates = []
    for u in _items(raw.get("updates")):
        if isinstance(u, dict) and u.get("name"):
            updates.append({
                "name": _s(u["name"], 200),
                "current_version": _s(u.get("current_version")),
                "new_version": _s(u.get("new_version")),
                "repo": _s(u.get("repo")),
                "is_security": bool(u.get("is_security")),
            })
    changed = []
    for c in _items(raw.get("changed")):
        if isinstance(c, dict) and c.get("name"):
            changed.append({"name": _s(c["name"], 200), "from": _s(c.get("from")), "to": _s(c.get("to"))})
    snapshots_used = {}  # rollback: package -> the snapshot that really served it (after probing)
    used = raw.get("snapshots_used")
    if isinstance(used, dict):
        for name, ts in list(used.items())[:5000]:
            if PKG_NAME_RE.match(str(name)) and SNAPSHOT_TS_RE.match(str(ts)):
                snapshots_used[str(name)] = str(ts)
    return {
        "kind": _s(raw.get("kind"), 20),
        "os": _s(raw.get("os"), 200),
        "kernel": _s(raw.get("kernel"), 200),
        "pkg_mgr": _s(raw.get("pkg_mgr"), 20),
        "reboot_required": bool(raw.get("reboot_required")),
        "rebooted": bool(raw.get("rebooted")),
        "dry_run": bool(raw.get("dry_run")),
        "failed": bool(raw.get("failed")),
        "updates": updates,
        "changed": changed,
        "removals": [str(x)[:200] for x in (raw.get("removals") or [])][:500],
        "warnings": [str(w)[:1000] for w in (raw.get("warnings") or []) if w][:50],
        "snapshots_used": snapshots_used,
        "method": "fs" if raw.get("method") == "fs" else None,
        "fs_merged": bool(raw.get("fs_merged")),
        "fs_removed": [int(j) for j in (raw.get("fs_removed") or []) if isinstance(j, int) and j > 0][:100],
        # reboot (2.8): the host did not need a reboot and was left alone (no force)
        "skipped": bool(raw.get("skipped")),
        "reason": _s(raw.get("reason"), 200),
    }


def failure_message(res: Any) -> str:
    """Human readable error out of an Ansible task result."""
    if not isinstance(res, dict):
        return str(res or "task failed")[:3000]
    parts: list[str] = []
    msg = res.get("msg")
    if msg:
        parts.append(str(msg))
    stderr = str(res.get("stderr") or "").strip()
    if stderr and not (parts and stderr in parts[0]):
        parts.append(stderr[-1500:])
    if not parts and res.get("stdout"):
        parts.append(str(res["stdout"])[-1500:])
    rc = res.get("rc")
    if rc not in (0, None):
        parts.append(f"(rc={rc})")
    return "\n".join(parts)[:3000] or "task failed"


def loop_failure_message(res: Any) -> str:
    """failure_message of a looped task (2.7 F-2): the top-level ``msg`` is only Ansible's loop
    summary ("All items completed"), the first failed or unreachable item says what went wrong."""
    items = res.get("results") if isinstance(res, dict) else None
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and (item.get("failed") or item.get("unreachable")):
                return failure_message(item)
    return failure_message(res)


def build_inventory(hosts: list[dict], settings: dict) -> dict:
    """YAML/JSON inventory for one job. Non-root users escalate with sudo."""
    host_vars = {}
    for h in hosts:
        host_vars[h["name"]] = {
            "ansible_host": h["address"],
            "ansible_user": h["ssh_user"],
            "ansible_port": int(h["ssh_port"]),
            "ansible_become": h["ssh_user"] != "root",
        }
    all_vars: dict[str, Any] = {"ansible_python_interpreter": "auto_silent"}
    if settings.get("ssh_key_path"):
        all_vars["ansible_ssh_private_key_file"] = os.path.expanduser(settings["ssh_key_path"])
    if settings.get("ssh_common_args"):
        all_vars["ansible_ssh_common_args"] = settings["ssh_common_args"]
    return {"all": {"hosts": host_vars, "vars": all_vars}}


def build_extravars(job: dict, settings: dict, checkpoint_dir: str | None = None,
                    rollback_plan: dict[str, list] | None = None, packages_dir: str | None = None,
                    job_dir: str | None = None, fs_rollback: dict[str, dict] | None = None,
                    fs_keep: dict[str, list[int]] | None = None) -> dict:
    """Extra vars for the job's playbook.

    checkpoint_dir  patch jobs: absolute controller directory the /etc archives are fetched to
    rollback_plan   rollback jobs: {inventory host name: [{name, version, from, snapshot, auto}]}
    packages_dir    scan/patch/rollback: absolute controller directory for the installed-package dumps
    """
    extravars: dict[str, Any] = {
        "ansipatch_job_id": job["id"],
        "apt_lock_timeout": int(settings["apt_lock_timeout"]),
    }
    if packages_dir and job["kind"] in INVENTORY_KINDS:
        extravars["packages_dir"] = packages_dir
    p = job["params"]
    reboot_timeout = int(settings.get("reboot_timeout") or 600)
    if job["kind"] == "patch":
        extravars.update(
            patch_mode=p.get("mode", "security"),
            packages=list(p.get("packages") or []),
            reboot_policy=p.get("reboot", "never"),
            autoremove=bool(p.get("autoremove")),
            dry_run=bool(p.get("dry_run")),
            patch_serial=int(p.get("serial") or 1),
            reboot_timeout=reboot_timeout,
            fs_snapshot="auto" if settings.get("fs_snapshot", "auto") == "auto" else "off",
            fs_snapshot_max_gb=int(settings.get("fs_snapshot_max_gb") or SETTING_DEFAULTS["fs_snapshot_max_gb"]),
        )
        if checkpoint_dir:
            extravars["checkpoint_dir"] = checkpoint_dir
    elif job["kind"] == "rollback" and p.get("method") == "fs":
        extravars.update(fs_rollback=fs_rollback or {}, dry_run=bool(p.get("dry_run")),
                         patch_serial=int(p.get("serial") or 1), reboot_timeout=reboot_timeout,
                         fs_source_job_id=int(job.get("source_job_id") or p.get("source_job_id") or 0))
    elif job["kind"] == "rollback":
        extravars.update(
            rollback_plan=rollback_plan or {},
            reboot_policy=p.get("reboot", "never"),
            restart_services=bool(p.get("restart_services", True)),
            dry_run=bool(p.get("dry_run")),
            patch_serial=int(p.get("serial") or 1),
            reboot_timeout=reboot_timeout,
            snapshot_probe_max=int(settings.get("snapshot_probe_max", SNAPSHOT_PROBE_MAX_DEFAULT)),
            allow_drift=bool(p.get("allow_drift")),
        )
    elif job["kind"] == "reboot":
        extravars.update(patch_serial=int(p.get("serial") or 1), reboot_timeout=reboot_timeout,
                         force_reboot=bool(p.get("force")))
    elif job["kind"] == "scan":
        if fs_keep is not None:
            extravars["fs_snapshot_keep"] = fs_keep
        if p.get("fs_snapshot_remove"):
            extravars["fs_snapshot_remove"] = int(p["fs_snapshot_remove"])
    elif job["kind"] == "etc-diff":
        extravars.update(etc_mode="diff", etc_fetch_dir=job_dir or "")
    elif job["kind"] == "etc-restore":
        extravars.update(etc_mode="restore",
                         etc_restore_archive=str(Path(job_dir) / RESTORE_ARCHIVE_NAME) if job_dir else "")
    return extravars


def normalize_etc_restore(raw: dict) -> dict:
    """The etc-restore marker of a host (untrusted): restored paths, failed {path: reason} (a restore
    stopped part-way, review F-26), backup path, warnings."""
    restored = [str(x)[:4096] for x in _items(raw.get("restored")) if isinstance(x, str)][:MAX_RESTORE_FILES]
    failed_raw = raw.get("failed") if isinstance(raw.get("failed"), dict) else {}
    failed = {str(k)[:4096]: str(v)[:1000] for k, v in list(failed_raw.items())[:MAX_RESTORE_FILES]}
    return {"kind": "etc-restore", "restored": restored, "failed": failed, "backup": _s(raw.get("backup"), 4096),
            "warnings": [str(w)[:1000] for w in (raw.get("warnings") or []) if w][:50]}


def settle_host(status: str, host: str, stats: dict, runner_status: str | None,
                canceled: bool, interrupted: str | None = None) -> tuple[str, str] | None:
    """Final (status, error) for a host still pending/running when the run ended; None = keep."""
    if status not in UNFINISHED_HOST_STATUSES:
        return None
    if canceled:
        return "canceled", "job canceled"
    if interrupted:
        return "failed", interrupted
    if runner_status == "timeout":
        return "failed", "job timed out (see Settings > job timeout)"
    if host in (stats.get("dark") or {}):
        return "failed", "host unreachable"
    if host in (stats.get("failures") or {}):
        return "failed", "a task failed (see log)"
    if host in (stats.get("processed") or {}):
        return "failed", "playbook finished without a result for this host (see log)"
    return "failed", "not processed: the play stopped early (an earlier batch failed or ansible-playbook errored)"


def derive_job_status(statuses: list[str], canceled: bool = False) -> str:
    """success = every host ok/changed, partial = some, failed = none (or no hosts)."""
    good = sum(1 for s in statuses if s in OK_HOST_STATUSES)
    if statuses and good == len(statuses):
        return "success"
    if canceled:
        return "canceled"
    return "partial" if good else "failed"


# reason of a host a reboot job left alone (helper status): the check said "no", or could not tell
REBOOT_REASON_NOT_REQUIRED = "no reboot required"
REBOOT_REASON_UNKNOWN = "cannot tell if a reboot is needed"


def reboot_summary(rows: list[dict], params: dict | None) -> dict:
    """Reboot job (2.8): hosts rebooted / skipped (sorted names) - ``unknown`` = the skipped hosts whose
    check could not tell (UI test UM-1; they are in ``skipped`` too) - and whether the job forced the
    reboot. Skipped hosts are "ok", so they never make the job partial."""
    rebooted, skipped, unknown = [], [], []
    for r in rows:
        res = r.get("result") or {}
        if r.get("status") == "changed" and res.get("rebooted"):
            rebooted.append(r["host_name"])
        elif r.get("status") == "ok" and res.get("skipped"):
            skipped.append(r["host_name"])
            if res.get("reason") == REBOOT_REASON_UNKNOWN:
                unknown.append(r["host_name"])
    return {"rebooted": sorted(rebooted), "skipped": sorted(skipped), "unknown": sorted(unknown),
            "force": bool((params or {}).get("force"))}


def fs_verified(plan: dict | None, result: dict) -> dict:
    """What a filesystem rollback did on one host (UI test UM-8): the snapshot it checked, whether a dry
    run would merge it, whether it was merged and the host rebooted."""
    plan = plan or {}
    return {"snapshot": fs_snapshot_label(plan) if plan.get("name") else None, "type": plan.get("type"),
            "would_merge": bool(result["dry_run"] and not result["failed"]),
            "merged": bool(result["fs_merged"]), "rebooted": bool(result["rebooted"])}


def result_summary_line(host: str, kind: str, result: dict, fs: dict | None = None) -> str:
    """One log line per host result. ``fs`` = fs_verified() of a filesystem rollback: the line names the
    snapshot instead of package counts (a dry run downloads/changes no package)."""
    sec = sum(1 for u in result["updates"] if u["is_security"])
    reboot = "yes" if result["reboot_required"] else "no"
    if kind == "rollback" and fs is not None:
        snap = fs["snapshot"] or "?"
        if fs["merged"]:
            done = "merged and rebooted" if fs["rebooted"] else "merged - host NOT rebooted yet"
        elif fs["would_merge"]:
            done = "verified \u2013 would merge and reboot (dry run)"
        else:
            done = "NOT merged"
        line = f"[{host}] rollback: snapshot {snap} {done}"
        for w in result["warnings"]:
            line += f"\n[{host}] warning: {w}"
        return line
    if kind == "scan":
        line = f"[{host}] scan: {len(result['updates'])} pending updates ({sec} security), reboot required: {reboot}"
    elif kind == "reboot" and result.get("skipped") and not result["rebooted"]:
        line = (f"[{host}] reboot: {result.get('reason') or REBOOT_REASON_NOT_REQUIRED} - skipped "
                f"(force reboot to reboot anyway); running kernel {result['kernel'] or '?'}")
    elif kind == "reboot":
        line = (f"[{host}] reboot: {'host rebooted' if result['rebooted'] else 'host NOT rebooted'}; "
                f"running kernel {result['kernel'] or '?'}; reboot still required: {reboot}")
    else:
        if kind == "rollback":
            verb = "would be rolled back (dry run)" if result["dry_run"] else "rolled back"
        else:
            verb = "would be upgraded (dry run)" if result["dry_run"] else "changed"
        line = (f"[{host}] {kind}: {len(result['changed'])} packages {verb}; still pending: "
                f"{len(result['updates'])} ({sec} security); reboot required: {reboot}"
                + ("; host was rebooted" if result["rebooted"] else ""))
    for w in result["warnings"]:
        line += f"\n[{host}] warning: {w}"
    return line


# --------------------------------------------------------------------------- websocket hub
class EventHub:
    """Fan-out of job messages to WebSocket subscribers (loop thread only).

    A subscriber that falls QUEUE_SIZE messages behind loses its backlog: the queue is emptied and
    gets ``{"type": "gap"}`` followed by the new message (review F-27). The WebSocket then resends the
    stored events from the database and the client reloads the job state - never a silent loss."""

    QUEUE_SIZE = 20000

    def __init__(self) -> None:
        self._subs: dict[int, set[asyncio.Queue]] = {}

    def subscribe(self, job_id: int) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=self.QUEUE_SIZE)
        self._subs.setdefault(job_id, set()).add(q)
        return q

    def unsubscribe(self, job_id: int, q: asyncio.Queue) -> None:
        subs = self._subs.get(job_id)
        if subs:
            subs.discard(q)
            if not subs:
                del self._subs[job_id]

    def publish(self, job_id: int, msg: dict) -> None:
        for q in list(self._subs.get(job_id, ())):
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:  # a stalled client: drop its backlog, mark the gap
                while not q.empty():
                    q.get_nowait()
                q.put_nowait({"type": "gap"})
                q.put_nowait(msg)  # QUEUE_SIZE >= 2


# --------------------------------------------------------------------------- per-job event handling
class JobContext:
    """State of one running playbook; ``on_event`` runs in the ansible-runner thread."""

    def __init__(self, runner: "JobRunner", job: dict, hosts: list[dict]):
        self.runner = runner
        self.db = runner.db
        self.job_id = job["id"]
        self.kind = job["kind"]
        self.dry_run = bool((job.get("params") or {}).get("dry_run"))
        self.packages_dir = job_packages_dir(runner.data_dir, job["id"]).resolve()
        # inventory name -> host id; job_hosts.host_name was set to the same names at job start
        self.host_ids = {h["name"]: h["id"] for h in hosts}
        self.status = {name: "pending" for name in self.host_ids}
        self.contacted: set[str] = set()
        self.stats: dict = {}
        self.source_job_id = job.get("source_job_id")
        self.plans: dict[str, list] = {}
        if self.kind == "rollback":
            self.plans = {r["host_name"]: r["plan"] for r in self.db.job_hosts(self.job_id)}
        self.params = job.get("params") or {}
        self.method = self.params.get("method") or "packages"
        self.fs_plans: dict[str, dict] = {}  # filesystem rollback: inventory name -> fs_plan of its checkpoint
        if self.kind == "rollback" and self.method == "fs" and self.source_job_id:
            by_id = {cp.get("host_id"): cp for cp in self.db.job_checkpoints(self.source_job_id).values()}
            self.fs_plans = {name: fs_plan(by_id[hid]) for name, hid in self.host_ids.items() if hid in by_id}
        self.job_dir = Path(runner.data_dir) / "jobs" / str(job["id"])
        # patch: host -> why its checkpoint marker could not be stored (retried in recover_checkpoints)
        self.checkpoint_errors: dict[str, str] = {}
        self.output_events = 0  # Ansible output events stored (MAX_JOB_EVENTS)
        self.output_truncated = False
        self.db_closed_logged = False

    def on_event(self, event: dict) -> bool:
        try:
            self._handle(event)
        except DBClosed:  # service shutdown: the playbook still runs out (review F-24)
            if not self.db_closed_logged:
                self.db_closed_logged = True
                log.warning("job %s: the database is closed (shutdown) - later events are dropped", self.job_id)
        except Exception:  # an exception here would kill the ansible-runner thread
            log.exception("job %s: failed to handle event %s", self.job_id, event.get("event"))
        return False  # events are stored in SQLite; skip ansible-runner's per-event JSON files

    def _handle(self, event: dict) -> None:
        etype = event.get("event") or ""
        data = event.get("event_data") or {}
        host = data.get("host")
        raw = event.get("stdout")
        stdout = clip_stdout(raw) if isinstance(raw, str) and raw else ""
        if stdout:
            self._output(host, etype, data.get("task"), stdout)

        if etype == "playbook_on_stats":
            self.stats = {k: data.get(k) or {} for k in STATS_KEYS}
            return
        if host not in self.host_ids:
            return
        host_id = self.host_ids[host]
        res = data.get("res")

        if etype == "runner_on_start":
            if self.status[host] == "pending":
                self._set(host, "running")
        elif etype == "runner_on_ok":
            self._contact_ok(host, host_id)
            if isinstance(res, dict) and res.get("dest"):  # an ansible fetch: maybe the package dump
                self._packages(host, host_id, res["dest"])
            marker, too_large = find_marker(event)
            if too_large:
                self.runner.log_event(self.job_id, host, "ansipatch_result", None,
                                      f"[{host}] warning: {too_large} ignored - the host's report is not used")
            if marker is not None and marker.get("kind") == "checkpoint":
                self._checkpoint(host, host_id, marker)
            elif marker is not None and self.kind in ETC_KINDS:
                self._etc(host, marker)
            elif marker is not None:
                self._apply(host, host_id, marker)
        elif etype == "runner_on_failed" and not data.get("ignore_errors"):
            self._contact_ok(host, host_id)
            self._set(host, "failed", error=f"{data.get('task') or 'task'}: {failure_message(res)}")
            if self.kind == "etc-restore":  # a restore stopped part-way still reports what it wrote
                marker, _ = find_marker(event)
                if marker is not None and marker.get("kind") == "etc-restore":
                    self._etc(host, marker)
        elif etype == "runner_on_unreachable":
            msg = "UNREACHABLE: " + failure_message(res)
            self.db.touch_host_contact(host_id, ok=False, error=msg)
            self._set(host, "failed", error=msg)

    def _output(self, host: str | None, etype: str, task: str | None, stdout: str) -> None:
        """Store + publish one line of Ansible output, at most MAX_JOB_EVENTS per run (review F-20):
        after that one "log truncated" event; results and statuses are still processed and logged."""
        if self.output_events >= MAX_JOB_EVENTS:
            if not self.output_truncated:
                self.output_truncated = True
                self.runner.log_event(self.job_id, None, "ansipatch_truncated", None,
                                      f"log truncated: more than {MAX_JOB_EVENTS} lines of Ansible output - "
                                      "the rest is not stored (host results and statuses still are)")
            return
        self.output_events += 1
        self.runner.log_event(self.job_id, host, etype, task, stdout)

    def _contact_ok(self, host: str, host_id: int) -> None:
        if host not in self.contacted:
            self.contacted.add(host)
            self.db.touch_host_contact(host_id, ok=True)

    def _set(self, host: str, status: str, **fields: Any) -> None:
        self.status[host] = status
        self.db.update_job_host(self.job_id, host, status=status, **fields)
        msg = {"type": "host", "host": host, "status": status}
        if "error" in fields:
            msg["error"] = fields["error"]
        self.runner.publish(self.job_id, msg)

    def _apply(self, host: str, host_id: int, raw: dict) -> None:
        result = normalize_result(raw)
        facts_only = self.kind == "reboot" or result["kind"] == "reboot"
        if facts_only:
            self.db.apply_host_facts(host_id, result)  # a reboot does not change pending updates
        else:
            self.db.apply_host_result(host_id, result)  # pending_updates replaced atomically
        info = {k: result[k] for k in ("os", "kernel", "pkg_mgr", "reboot_required", "rebooted", "dry_run",
                                       "warnings", "removals")}
        if not facts_only:
            info["updates_total"] = len(result["updates"])
            info["updates_security"] = sum(1 for u in result["updates"] if u["is_security"])
        if self.kind == "rollback":
            info["snapshots_used"] = result["snapshots_used"]  # apt: the snapshot that served each version
        if self.kind == "scan":
            info["fs_removed"] = result["fs_removed"]  # job ids whose filesystem snapshot the prune removed
        if self.kind == "reboot":  # 2.8: left alone because it did not need a reboot (host stays "ok")
            info["skipped"], info["reason"] = result["skipped"] and not result["rebooted"], result["reason"]
        fs = None
        if self.kind == "rollback" and self.method == "fs":
            fs = info["fs_verified"] = fs_verified(self.fs_plans.get(host), result)
        if self.status[host] == "failed" or result["failed"]:
            # Report emitted from the rescue path: keep the host failed but record what REALLY changed -
            # a failed dry run changed nothing (older helpers listed the plan there).
            changed = [] if result["dry_run"] else result["changed"]
            self.db.update_job_host(self.job_id, host, changed_pkgs=changed, result=info)
        else:
            if self.kind == "reboot":
                changed = result["rebooted"]
            elif self.kind == "rollback" and self.method == "fs":
                changed = result["fs_merged"] and not result["dry_run"]
            else:
                changed = self.kind in PACKAGE_JOB_KINDS and bool(result["changed"]) and not result["dry_run"]
            if result["method"]:
                info["method"], info["fs_merged"] = result["method"], result["fs_merged"]
            self._set(host, "changed" if changed else "ok", error=None, changed_pkgs=result["changed"],
                      result=info)
            if self.kind == "rollback" and self.method == "fs":
                if result["fs_merged"]:
                    self._fs_used(host, host_id)
            elif self.kind == "rollback" and result["pkg_mgr"] in (None, "apt"):  # dnf: no snapshots
                self._verified_hints(host, host_id, result["changed"], result["snapshots_used"])
        if self.kind == "scan" and result["fs_removed"]:
            n = self.db.mark_fs_snapshots_removed(host_id, result["fs_removed"], self.job_id)
            self.runner.log_event(self.job_id, host, "ansipatch_fs", None,
                                  f"[{host}] filesystem snapshot(s) of job(s) "
                                  f"{', '.join('#' + str(j) for j in result['fs_removed'])} removed ({n} checkpoint(s))")
        self.runner.log_event(self.job_id, host, "ansipatch_result", None,
                              result_summary_line(host, self.kind, result, fs))

    def _fs_used(self, host: str, host_id: int) -> None:
        """A merged snapshot is gone: its checkpoint can no longer be rolled back that way."""
        cps = self.db.job_checkpoints(self.source_job_id).values() if self.source_job_id else []
        cp = next((c for c in cps if c.get("host_id") == host_id), None)
        if cp:
            self.db.update_fs_snapshot(cp["id"], used_at=utcnow(), used_by_job=self.job_id)

    def _etc(self, host: str, raw: dict) -> None:
        """etc-diff: compare the fetched live /etc with the checkpoint archive (in process, never
        extracted), store entries + diffs in job_hosts.result, delete the live archive.
        etc-restore: record what the host wrote and where its backup is."""
        if self.kind == "etc-restore":
            result = normalize_etc_restore(raw)
            if self.status[host] == "failed" or raw.get("failed"):
                self.db.update_job_host(self.job_id, host, result=result)
            else:
                self._set(host, "changed" if result["restored"] else "ok", error=None, result=result)
            line = (f"[{host}] /etc restore: {len(result['restored'])} file(s) written"
                    + (f", previous versions saved in {result['backup']}" if result["backup"] else "")
                    + " - restart the affected services or reboot")
            for path, why in result["failed"].items():
                line += f"\n[{host}] NOT restored: {path}: {why} (the files after it were not written either)"
            for w in result["warnings"]:
                line += f"\n[{host}] warning: {w}"
            self.runner.log_event(self.job_id, host, "ansipatch_result", None, line)
            return
        live = live_archive_path(self.job_dir, host)
        cp = self.db.get_checkpoint(int(self.params.get("checkpoint_id") or 0))
        old = resolve_archive(self.runner.data_dir, cp["etc_archive_path"]) if cp else None
        try:
            if old is None or not old.is_file():
                raise ArchiveError("the checkpoint's /etc archive is gone from the AnsiPatch server")
            result = compare_archives(old, live)
        except ArchiveError as exc:
            self._set(host, "failed", error=f"/etc compare: {exc}")
            return
        finally:
            try:
                live.unlink()
            except OSError:
                pass
        result.update(kind="etc-diff", checkpoint_id=cp["id"])
        self._set(host, "ok", error=None, result=result)
        s = result["summary"]
        line = (f"[{host}] /etc compared with checkpoint #{cp['id']}: {s['modified']} modified, {s['added']} added, "
                f"{s['removed']} removed, {s['same']} unchanged")
        if result["truncated"]:
            line += " (entry limit reached: list truncated)"
        if result["diff_truncated"]:
            line += " (diff size limit reached: some files show no diff)"
        if result["rejected"]:
            line += (f"\n[{host}] warning: {len(result['rejected'])} archive member(s) ignored: "
                     + "; ".join(result["rejected"][:5]))
        self.runner.log_event(self.job_id, host, "ansipatch_result", None, line)

    def _verified_hints(self, host: str, host_id: int, changed: list[dict],
                        snapshots_used: dict[str, str] | None = None) -> None:
        """A rollback host that succeeded (real: installed, dry run: downloaded) proves that each
        snapshot of its plan serves the version reported -> 'verified' snapshot hints. The helper's
        ``snapshots_used`` wins over the plan: snapshot probing found the version elsewhere."""
        rows = verified_hints(self.plans.get(host) or [], changed, snapshots_used)
        platform = self.db.source_checkpoint_platform(self.source_job_id, host_id, host) if rows else None
        if platform:
            self.db.upsert_snapshot_hints(platform[0], platform[1], rows, "verified")
            self.runner.log_event(self.job_id, host, "ansipatch_hints", None,
                                  f"[{host}] snapshot hints: {len(rows)} version(s) verified on their snapshot")

    def _packages(self, host: str, host_id: int, dest: Any) -> None:
        """Ingest <packages_dir>/<host>.tsv once ansible fetch wrote it (other fetches are ignored)."""
        expected = self.packages_dir / f"{host}.tsv"
        try:
            if Path(str(dest)).resolve() != expected:
                return
            with open(expected, "rb") as fh:
                data = fh.read(MAX_DUMP_BYTES + 1)
        except OSError as exc:
            self.runner.log_event(self.job_id, host, "ansipatch_packages", None,
                                  f"[{host}] installed package list not readable: {exc}")
            return
        if len(data) > MAX_DUMP_BYTES:  # review F-20: never read an unbounded file into memory
            data = data[:MAX_DUMP_BYTES]
            data = data[:data.rfind(b"\n") + 1]  # whole lines only
            self.runner.log_event(self.job_id, host, "ansipatch_packages", None,
                                  f"[{host}] warning: installed package list larger than {MAX_DUMP_BYTES} bytes - "
                                  "only its beginning is used (inventory incomplete)")
        text = data.decode("utf-8", errors="replace")
        parsed = parse_package_dump(text)
        if parsed is None or not parsed[1]:
            # never wipe a host's inventory with an empty or foreign file
            self.runner.log_event(self.job_id, host, "ansipatch_packages", None,
                                  f"[{host}] installed package list is empty or invalid - inventory kept as is")
            return
        count = self.db.replace_installed_packages(host_id, parsed[1])
        try:
            expected.unlink()
        except OSError:
            pass
        self.runner.log_event(self.job_id, host, "ansipatch_packages", None,
                              f"[{host}] installed package inventory synced: {count} packages ({parsed[0]})")

    def _checkpoint(self, host: str, host_id: int, raw: dict) -> None:
        """Store the pre-patch checkpoint; the /etc archive was fetched by the task before.

        Never raises (review F-05): a failure is remembered in ``checkpoint_errors`` and the job end
        retries with the copy patch.yml fetched (recover_checkpoints)."""
        try:
            data = self._store_checkpoint(host, host_id, raw)
        except Exception as exc:
            self.checkpoint_errors[host] = str(exc) or type(exc).__name__
            log.exception("job %s: checkpoint of %s not stored", self.job_id, host)
            try:
                self.runner.log_event(self.job_id, host, "ansipatch_checkpoint", None,
                                      f"[{host}] checkpoint not stored yet ({self.checkpoint_errors[host]}) - "
                                      "retried from the fetched copy when the job ends")
            except Exception:
                log.exception("job %s: cannot log the checkpoint error", self.job_id)
            return
        self._checkpoint_logged(host, data)

    def _store_checkpoint(self, host: str, host_id: int | None, raw: dict) -> dict:
        """Normalize + save one checkpoint (marker or fetched file). Raises ValueError when invalid."""
        data = normalize_checkpoint(raw, self.job_id)
        if data is None:
            raise ValueError("checkpoint report is invalid (rollback impossible)")
        data_dir = self.runner.data_dir
        rel = archive_relpath(self.job_id, host)
        if self.dry_run:
            # patch.yml does not archive /etc on a dry run (nothing changes, nothing to restore).
            # Remove anything an older playbook may still have fetched.
            remove_archive(data_dir, rel)
            size = None
            etc_note = "/etc archive skipped (dry run)"
        else:
            path = resolve_archive(data_dir, rel)
            size = path.stat().st_size if path is not None and path.is_file() else None
            etc_note = (f"/etc archive {human_size(size)}" if size is not None
                        else "/etc archive missing on the AnsiPatch server")
        data["etc_archive_path"] = rel if size is not None else None
        data["etc_archive_size"] = size
        data["etc_note"] = etc_note
        self.db.save_checkpoint(self.job_id, host_id, host, data)
        return data

    def _checkpoint_logged(self, host: str, data: dict, how: str = "") -> None:
        fs = data.get("fs_snapshot") or {}
        if fs.get("name"):
            where = f"{fs['vg']}/{fs['name']}" if fs["type"].startswith("lvm") else f".ansipatch/{fs['name']} of {fs['subvol']}"
            fs_note = f", filesystem snapshot {where} ({fs['type']})"
        elif fs:
            fs_note = f", no filesystem snapshot ({fs.get('reason') or 'off or dry run'})"
        else:
            fs_note = ""
        self.runner.log_event(
            self.job_id, host, "ansipatch_checkpoint", None,
            f"[{host}] checkpoint {data['ts_snapshot']}{how}: {data['pkg_count']} packages, "
            f"{len(data['kernels'])} kernel(s) installed (running {data['running_kernel'] or '?'}), "
            f"{data['etc_note']}{fs_note}")
        for warning in data.get("warnings") or []:  # review F-33: includes the filesystem snapshot's warnings
            self.runner.log_event(self.job_id, host, "ansipatch_checkpoint", None, f"[{host}] checkpoint warning: {warning}")
        # install-time snapshot hints (the earliest run start per version wins across checkpoints)
        self.db.upsert_snapshot_hints(data.get("codename"), data.get("arch"),
                                      install_time_hints(data["manifest"], data["install_times"]), "install-time")

    def recover_checkpoints(self) -> list[str]:
        """Job end of a patch: store from the fetched checkpoint.json every checkpoint the marker path
        could not store; remove the fetched copies of stored ones. Returns warnings (host not stored)."""
        if self.kind != "patch":
            return []
        failed: dict[str, str] = {}  # host -> why its checkpoint is not stored
        try:
            stored = {c["host_name"] for c in self.db.list_checkpoints(self.job_id)}
        except Exception as exc:
            log.exception("job %s: cannot list checkpoints", self.job_id)
            return [f"checkpoints not checked: {exc}"]
        for host, host_id in self.host_ids.items():
            path = fetched_checkpoint_path(self.runner.data_dir, self.job_id, host)
            if host in stored:
                self._unlink(path)
                continue
            error = self.checkpoint_errors.get(host)
            if path is None or not path.is_file():
                if error:  # the marker came but was not stored, and no copy arrived
                    failed[host] = f"{error} (no fetched copy)"
                continue
            try:
                if path.stat().st_size > MAX_CHECKPOINT_JSON_BYTES:
                    raise ValueError(f"fetched {CHECKPOINT_JSON_NAME} is larger than {MAX_CHECKPOINT_JSON_BYTES} bytes")
                raw = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(raw, dict) or raw.get("kind") != "checkpoint":
                    raise ValueError(f"fetched {CHECKPOINT_JSON_NAME} is not a checkpoint")
                data = self._store_checkpoint(host, host_id, raw)
            except Exception as exc:
                log.exception("job %s: checkpoint of %s not stored from the fetched copy", self.job_id, host)
                failed[host] = str(exc) or type(exc).__name__
                continue
            self._unlink(path)
            self.checkpoint_errors.pop(host, None)
            try:
                self._checkpoint_logged(host, data, " (stored from the fetched copy)")
            except Exception:
                log.exception("job %s: checkpoint of %s stored, logging failed", self.job_id, host)
        warnings = []
        for host, why in failed.items():
            text = f"checkpoint of {host} not stored: {why}"
            warnings.append(text)
            try:
                self.runner.log_event(self.job_id, host, "ansipatch_checkpoint", None,
                                      f"[{host}] warning: {text} - this host cannot be rolled back with this job")
                row = next((r for r in self.db.job_hosts(self.job_id) if r["host_name"] == host), None)
                if row is not None:  # host warning, shown with the host's result
                    result = dict(row["result"] or {})
                    result["warnings"] = list(result.get("warnings") or []) + [text]
                    self.db.update_job_host(self.job_id, host, result=result)
            except Exception:
                log.exception("job %s: cannot record %r", self.job_id, text)
        return warnings

    @staticmethod
    def _unlink(path: Path | None) -> None:
        if path is not None:
            try:
                path.unlink()
            except OSError:
                pass


# --------------------------------------------------------------------------- queue + runner
class JobRunner:
    def __init__(self, db: DB, data_dir: Path, ansible_dir: Path, hub: EventHub):
        self.db = db
        self.data_dir = Path(data_dir)
        self.ansible_dir = Path(ansible_dir)
        self.hub = hub
        self._loop: asyncio.AbstractEventLoop | None = None
        self._changed: asyncio.Event | None = None  # set when the dispatcher should look at _waiting again
        self._dispatcher: asyncio.Task | None = None
        self._waiting: list[int] = []  # queued jobs not started yet, in queue order (loop thread only)
        self._host_ids: dict[int, dict[int, str]] = {}  # job id -> {host id: name} of waiting/running jobs
        self._running: dict[int, asyncio.Task] = {}
        self._cancel: set[int] = set()  # jobs the USER asked to cancel
        self._cleanups: set[asyncio.Task] = set()  # cleanup runs (not job slots)
        self._stopping = False  # the service is shutting down: no new job, no cleanup run
        self._max_jobs = 2  # settings.max_concurrent_jobs, cached (review F-23)
        self._max_jobs_stale = True  # re-read it before the next dispatch (set by wake())

    # ---------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._changed = asyncio.Event()
        self._waiting = []
        self._stopping = False
        self._watch_shutdown_signals()
        queued, cleanup = await asyncio.to_thread(self.db.recover_jobs)
        for job_id in queued:
            self._enqueue(job_id)
        self._dispatcher = asyncio.create_task(self._dispatch(), name="ansipatch-dispatcher")
        if cleanup:
            self._track_cleanup(asyncio.create_task(self._cleanup_after_restart(cleanup),
                                                    name="ansipatch-cleanup-after-restart"))

    async def stop(self) -> None:
        """Lifespan shutdown: running playbooks and cleanup runs are canceled through their
        cancel_callback; wait for them (finalize records "interrupted") at most STOP_TIMEOUT_S in all.
        Whatever is still running after that writes into a closed database: DBClosed, one log line."""
        self._stopping = True
        if self._dispatcher:
            self._dispatcher.cancel()
            await asyncio.gather(self._dispatcher, return_exceptions=True)
        tasks = list(self._running.values()) + list(self._cleanups)
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=STOP_TIMEOUT_S)
            if pending:
                log.warning("stop: %d job/cleanup run(s) still busy after %d s - their late results are not "
                            "recorded (jobs: interrupted, cleaned up at the next start)", len(pending), STOP_TIMEOUT_S)

    def _watch_shutdown_signals(self) -> None:
        """Set ``_stopping`` as soon as SIGTERM/SIGINT arrives, then hand the signal on.

        ``systemctl stop`` signals the whole control group at once: ansible-playbook usually dies
        BEFORE uvicorn runs the lifespan shutdown (stop()), and its job would be finalized as an
        ordinary failure (the case of job #48). Only chains an existing Python handler (uvicorn's)
        and only from the main thread; anything else keeps the default behaviour."""
        if threading.current_thread() is not threading.main_thread():
            return
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                previous = signal.getsignal(sig)
                if not callable(previous) or getattr(previous, "_ansipatch_chained", False):
                    continue

                def handler(signum, frame, previous=previous):
                    self._stopping = True
                    previous(signum, frame)

                handler._ansipatch_chained = True
                signal.signal(sig, handler)
            except (ValueError, OSError):  # not the main interpreter thread / unsupported signal
                return

    # ---------------------------------------------------------------- public API (thread-safe)
    def submit(self, kind: str, params: dict, trigger: str = "manual", name: str | None = None) -> int:
        hosts = self.db.resolve_targets(params.get("hosts") or [], params.get("groups") or [],
                                        bool(params.get("all_hosts")))
        if not hosts:
            raise NoTargets("no hosts match the selected targets")
        return self.submit_job(kind, params, hosts, trigger, name=name)

    def submit_job(self, kind: str, params: dict, hosts: list[dict], trigger: str = "manual",
                   source_job_id: int | None = None, plans: dict[int, list] | None = None,
                   name: str | None = None) -> int:
        """Queue a job on an explicit host list (rollback jobs carry a per-host plan). No name = auto-name."""
        job_id = self.db.create_job(kind, params, hosts, trigger, source_job_id=source_job_id, plans=plans,
                                    name=name)
        self._loop.call_soon_threadsafe(self._enqueue, job_id)
        log.info("job %s queued (%s, %d hosts, trigger=%s)", job_id, kind, len(hosts), trigger)
        return job_id

    def submit_rollback(self, source_job_id: int, params: dict, trigger: str = "manual", name: str | None = None,
                        strict: bool = True, fingerprint: str | None = None) -> tuple[int, list[dict]]:
        """Queue a rollback of a patch job (POST /jobs/{id}/rollback and scheduled rollbacks). The plan
        is computed now, from the preview (see rollback.select_rollback_hosts for ``strict`` and
        ``fingerprint``). Raises rollback.RollbackError (PlanChanged when the fingerprint no longer
        matches). Returns (job id, [{host_name, error}] of the hosts left out)."""
        selected, left_out = select_rollback_hosts(self.db, source_job_id, params, strict=strict,
                                                   fingerprint=fingerprint)
        hosts = [self.db.get_host(h["host_id"]) for h in selected]
        job_params = {"source_job_id": source_job_id, "hosts": [h["id"] for h in hosts],
                      "dry_run": bool(params.get("dry_run")),
                      "restart_services": bool(params.get("restart_services", True)),
                      "reboot": params.get("reboot") or "never", "serial": int(params.get("serial") or 1)}
        if params.get("method") == "fs":
            job_params["method"] = "fs"
        elif params.get("allow_drift"):
            job_params["allow_drift"] = True
        plans = {h["host_id"]: h["items"] for h in selected}
        job_id = self.submit_job("rollback", job_params, hosts, trigger, source_job_id=source_job_id, plans=plans,
                                 name=name)
        skipped = [{"host_name": h["host_name"], "error": h["error"]} for h in left_out]
        if skipped and params.get("hosts"):  # an explicit host that is no longer eligible (strict=False)
            self.log_event(job_id, None, "ansipatch_start", None, "left out (no longer eligible): " + "; ".join(
                f"{h['host_name']}: {h['error']}" for h in skipped))
        return job_id, skipped

    def cancel(self, job_id: int) -> str:
        """Cancel a queued or running job. Returns the resulting state ("canceled" | "canceling").

        Raises KeyError for an unknown job, JobFinished when it already ended.
        """
        job = self.db.get_job(job_id)
        if job is None:
            raise KeyError(job_id)
        if job["status"] == "queued" and self.db.cancel_queued_job(job_id):
            self.publish(job_id, {"type": "job", "status": "canceled"})
            self.wake()  # jobs waiting behind it (same host) may start now
            return "canceled"
        status = self.db.get_job(job_id)["status"]  # it may have just moved queued -> running
        if status == "running":
            if job_id not in self._cancel:
                self._cancel.add(job_id)
                # review F-29: the job may have ended between the read above and the add (its _run
                # already discarded the id): the id would stay in _cancel ("canceling" for ever)
                status = self.db.get_job(job_id)["status"]
                if status != "running":
                    self._cancel.discard(job_id)
                    raise JobFinished(status)
                self.log_event(job_id, None, "ansipatch_cancel", None,
                               "Cancel requested - stopping ansible-playbook (takes up to ~5 s)...")
            return "canceling"
        raise JobFinished(status)

    def wake(self) -> None:
        """Re-evaluate the waiting jobs (a slot or a host became free, max_concurrent_jobs changed:
        the dispatcher re-reads it). Callable from any thread."""
        self._max_jobs_stale = True
        if self._loop and not self._loop.is_closed() and self._changed is not None:
            self._loop.call_soon_threadsafe(self._changed.set)

    def waiting_for(self, job_id: int) -> list[dict]:
        """[{"job_id", "host"}]: the hosts that keep a queued job from starting and the job holding
        each (running, or queued before it and waiting too). [] = not held back by a host (it may
        still wait for a free slot). Callable from any thread (works on copies)."""
        waiting = list(self._waiting)
        if job_id not in waiting:
            return []
        holders: dict[int, int] = {}
        for other in list(self._running) + waiting[:waiting.index(job_id)]:
            for host_id in self._hosts_of(other):
                holders.setdefault(host_id, other)
        mine = self._hosts_of(job_id)
        return [{"job_id": holders[h], "host": name} for h, name in sorted(mine.items(), key=lambda x: x[1])
                if h in holders]

    def is_canceling(self, job_id: int) -> bool:
        return job_id in self._cancel

    def publish(self, job_id: int, msg: dict) -> None:
        if self._loop and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self.hub.publish, job_id, msg)

    def log_event(self, job_id: int, host: str | None, etype: str, task: str | None, text: str) -> None:
        ts = utcnow()
        event_id = self.db.add_event(job_id, host, etype, task, text, ts)
        self.publish(job_id, {"type": "event", "id": event_id, "ts": ts, "host": host,
                              "event_type": etype, "task": task, "stdout": text})

    # ---------------------------------------------------------------- internals
    def _read_max_jobs(self) -> int:
        """settings.max_concurrent_jobs (thread pool; the dispatcher caches it)."""
        try:
            return max(1, int(self.db.get_settings()["max_concurrent_jobs"]))
        except Exception:
            return 2

    async def _notify(self) -> None:
        if self._changed is not None:
            self._changed.set()

    def _enqueue(self, job_id: int) -> None:
        """Loop thread: a new (or recovered) queued job joins the end of the line."""
        if job_id not in self._waiting:
            self._waiting.append(job_id)
        self._changed.set()

    def _hosts_of(self, job_id: int) -> dict[int, str]:
        hosts = self._host_ids.get(job_id)
        if hosts is None:
            hosts = self._host_ids[job_id] = self.db.job_host_ids(job_id)
        return hosts

    async def _dispatch(self) -> None:
        while True:
            await self._changed.wait()
            self._changed.clear()  # whatever happens while we look sets it again
            try:
                await self._start_ready()
            except Exception:
                log.exception("dispatcher failed")

    def _dispatch_state(self, waiting: list[int], unknown: list[int]) -> tuple[dict[int, str], dict[int, dict]]:
        """Thread pool: ({job id: status} of the waiting jobs, {job id: {host id: name}} of ``unknown``)."""
        return self.db.job_statuses(waiting), {j: self.db.job_host_ids(j) for j in unknown}

    async def _start_ready(self) -> None:
        """Start every waiting job that may run now, in queue order (loop thread; the DB is read in the
        thread pool, review F-23).

        A job may start when a slot is free and none of its hosts is held: by a running job, or by a
        job queued before it that is still waiting (per-host order is kept: a patch queued before a
        scan of the same host runs first). A held job does not block jobs on other hosts."""
        if self._stopping:
            return  # they stay queued in the DB: recover_jobs() re-queues them at the next start
        if self._max_jobs_stale:
            self._max_jobs_stale = False
            self._max_jobs = await asyncio.to_thread(self._read_max_jobs)
        waiting = list(self._waiting)
        if not waiting:
            return
        unknown = [j for j in waiting + list(self._running) if j not in self._host_ids]
        statuses, loaded = await asyncio.to_thread(self._dispatch_state, waiting, unknown)
        for job_id, hosts in loaded.items():
            self._host_ids.setdefault(job_id, hosts)
        held: set[int] = set()
        for running in list(self._running):
            held.update(self._host_ids.get(running) or {})
        for job_id in waiting:
            if job_id not in self._waiting or self._stopping:
                continue
            if statuses.get(job_id) != "queued":  # canceled while queued
                self._waiting.remove(job_id)
                self._host_ids.pop(job_id, None)
                continue
            hosts = self._host_ids.get(job_id) or {}
            if len(self._running) < self._max_jobs and not held.intersection(hosts):
                self._waiting.remove(job_id)
                if not await asyncio.to_thread(self.db.mark_job_running, job_id):  # canceled meanwhile
                    self._host_ids.pop(job_id, None)
                    continue
                self._running[job_id] = asyncio.create_task(self._run(job_id), name=f"ansipatch-job-{job_id}")
            held.update(hosts)

    async def _run(self, job_id: int) -> None:
        try:
            await self._execute(job_id)
        except DBClosed:
            log.warning("job %s: the database was closed before the job was recorded (shutdown) - "
                        "it is marked interrupted at the next start", job_id)
        except Exception as exc:
            log.exception("job %s crashed", job_id)
            try:
                pending = await asyncio.to_thread(self._finalize, job_id, None,
                                                  {"runner_status": "error", "error": f"internal error: {exc}"})
                hosts = await asyncio.to_thread(self.db.job_inventory_hosts, job_id)
                if pending and hosts and not self._stopping:
                    self._start_cleanup(job_id, hosts, await asyncio.to_thread(self.db.get_settings))
                elif not self._stopping:
                    await asyncio.to_thread(self._queue_rescan, job_id)
            except DBClosed:
                log.warning("job %s: the database is closed - crash not recorded", job_id)
            except Exception:
                log.exception("job %s: could not record the crash", job_id)
        finally:
            self._running.pop(job_id, None)
            self._host_ids.pop(job_id, None)
            self._cancel.discard(job_id)
            await self._notify()

    def _envvars(self) -> dict[str, str]:
        # ansible-playbook lives next to the interpreter when installed in a venv.
        path = os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("PATH", "")])
        return {
            "PATH": path,
            "ANSIBLE_NOCOLOR": "1",
            "ANSIBLE_FORCE_COLOR": "0",
            # ansible-runner defaults this to False; we keep checking on and rely on
            # StrictHostKeyChecking=accept-new (settings.ssh_common_args) for first contact.
            "ANSIBLE_HOST_KEY_CHECKING": "True",
            "ANSIBLE_PIPELINING": "True",
            "ANSIBLE_TIMEOUT": "20",
            "ANSIBLE_DEPRECATION_WARNINGS": "False",
            "ANSIBLE_LOCALHOST_WARNING": "False",
        }

    async def _execute(self, job_id: int) -> None:
        prep = await asyncio.to_thread(self._prepare, job_id)
        if "finalize" in prep:  # nothing to run (no host, canceled, no ansible-runner, no archive)
            await asyncio.to_thread(self._finalize, job_id, prep.get("ctx"), prep["finalize"], False)
            return
        ansible_runner, hosts, settings = prep["ansible_runner"], prep["hosts"], prep["settings"]
        try:
            thread, runner = await asyncio.to_thread(ansible_runner.run_async, **prep["kwargs"])
        except Exception as exc:
            log.exception("job %s: ansible-runner failed to start", job_id)
            await asyncio.to_thread(self._finalize, job_id, prep["ctx"], {
                "runner_status": "error", "error": f"could not start ansible-runner: {exc}"}, False)
            return
        await asyncio.to_thread(thread.join)
        status = runner.status if runner.status in ("successful", "failed", "timeout", "canceled") else "error"
        pending = await asyncio.to_thread(self._finalize, job_id, prep["ctx"],
                                          {"runner_status": status, "rc": runner.rc})
        if pending and not self._stopping:  # stopping: the next start cleans up (recover_jobs)
            self._start_cleanup(job_id, hosts, settings)  # queues the rescan when it is done
        elif not self._stopping:
            await asyncio.to_thread(self._queue_rescan, job_id)

    def _prepare(self, job_id: int) -> dict:
        """Thread pool (review F-23): everything a run needs from the DB and the disk, before
        ansible-runner starts. -> {"finalize": info[, "ctx"]} when nothing must run, else
        {ansible_runner, hosts, settings, ctx, kwargs}."""
        job = self.db.get_job(job_id)
        settings = self.db.get_settings()
        # By host id: deleted hosts fail, renamed ones (while queued) take their current name.
        _, renamed = self.db.prepare_job_hosts(job_id)
        hosts = self.db.job_inventory_hosts(job_id)
        self.publish(job_id, {"type": "job", "status": "running"})
        what = job["kind"] + (f" of job #{job['source_job_id']}" if job.get("source_job_id") else "")
        self.log_event(job_id, None, "ansipatch_start", None,
                       f"Job #{job_id} \"{job.get('name') or ''}\" ({what}) started on {len(hosts)} host(s): "
                       + ", ".join(h["name"] for h in hosts))
        for old, new in renamed:
            self.log_event(job_id, new, "ansipatch_start", None, f"host renamed while the job was queued: {old} -> {new}")
        if not hosts:
            return {"finalize": {"runner_status": "error", "error": "none of the job's hosts exist"}}
        if job_id in self._cancel:
            return {"finalize": {"runner_status": "canceled"}}
        try:
            import ansible_runner
        except ImportError:
            return {"finalize": {"runner_status": "error",
                                 "error": "ansible-runner is not installed in AnsiPatch's Python environment"}}

        private_dir = self.data_dir / "jobs" / str(job_id)
        (private_dir / "inventory").mkdir(parents=True, exist_ok=True)
        inventory_path = private_dir / "inventory" / "hosts.json"
        inventory_path.write_text(json.dumps(build_inventory(hosts, settings), indent=2))
        os.chmod(private_dir, 0o700)

        checkpoint_dir = None
        rollback_plan = None
        packages_dir = None
        fs_rollback = None
        fs_keep = None
        if job["kind"] == "etc-restore":
            cp = self.db.get_checkpoint(int(job["params"].get("checkpoint_id") or 0))
            source = resolve_archive(self.data_dir, cp["etc_archive_path"]) if cp else None
            try:
                if source is None or not source.is_file():
                    raise ArchiveError("the checkpoint's /etc archive is gone from the AnsiPatch server")
                build_restore_archive(source, list(job["params"].get("files") or []),
                                      private_dir / RESTORE_ARCHIVE_NAME)
            except ArchiveError as exc:
                return {"finalize": {"runner_status": "error", "error": f"cannot build the restore archive: {exc}"}}
        if job["kind"] in INVENTORY_KINDS:
            pkg_dir = job_packages_dir(self.data_dir, job_id)
            pkg_dir.mkdir(parents=True, exist_ok=True)
            packages_dir = str(pkg_dir.resolve())
        if job["kind"] == "patch":
            ckpt = job_checkpoint_dir(self.data_dir, job_id)
            ckpt.mkdir(parents=True, exist_ok=True)
            os.chmod(ckpt.parent, 0o700)  # /etc archives contain secrets (shadow, private keys)
            os.chmod(ckpt, 0o700)
            checkpoint_dir = str(ckpt.resolve())
        elif job["kind"] == "rollback" and job["params"].get("method") == "fs":
            names = {h["id"]: h["name"] for h in hosts}
            by_host = {cp["host_id"]: cp for cp in self.db.job_checkpoints(job.get("source_job_id") or 0).values()}
            fs_rollback = {names[h["id"]]: fs_plan(by_host[h["id"]]) for h in hosts if h["id"] in by_host}
        elif job["kind"] == "rollback":
            names = {h["id"]: h["name"] for h in hosts}  # current inventory names
            rollback_plan = {names[r["host_id"]]: rollback_targets(r["plan"])
                             for r in self.db.job_hosts(job_id) if r["host_id"] in names}
        elif job["kind"] == "scan":
            keep = self.db.fs_snapshot_keep([h["id"] for h in hosts])
            fs_keep = {h["name"]: keep.get(h["id"], []) for h in hosts}

        ctx = JobContext(self, job, hosts)
        forks = len(hosts) if job["kind"] == "scan" else int(job["params"].get("serial") or 1)
        kwargs = dict(
            private_data_dir=str(private_dir),
            project_dir=str(self.ansible_dir),
            playbook=(FS_ROLLBACK_PLAYBOOK if job["kind"] == "rollback" and job["params"].get("method") == "fs"
                      else PLAYBOOKS[job["kind"]]),
            inventory=str(inventory_path),
            extravars=build_extravars(job, settings, checkpoint_dir=checkpoint_dir, rollback_plan=rollback_plan,
                                      packages_dir=packages_dir, job_dir=str(private_dir.resolve()),
                                      fs_rollback=fs_rollback, fs_keep=fs_keep),
            envvars=self._envvars(),
            event_handler=ctx.on_event,
            cancel_callback=lambda: job_id in self._cancel or self._stopping,
            ident="run",
            quiet=True,
            forks=max(1, min(forks, MAX_FORKS)),
            timeout=int(settings["job_timeout_min"]) * 60,
        )
        return {"ansible_runner": ansible_runner, "hosts": hosts, "settings": settings, "ctx": ctx, "kwargs": kwargs}

    # ---------------------------------------------------------------- cleanup after cancel/timeout/kill
    def _track_cleanup(self, task: asyncio.Task) -> None:
        self._cleanups.add(task)
        task.add_done_callback(self._cleanups.discard)

    def _start_cleanup(self, job_id: int, hosts: list[dict], settings: dict) -> None:
        """Run ansible/cleanup.yml in the background (it does not hold a job slot), then the rescan."""
        async def cleanup_then_rescan() -> None:
            try:
                await self._cleanup(job_id, hosts, settings)
                if not self._stopping:
                    await asyncio.to_thread(self._queue_rescan, job_id)
            except DBClosed:
                log.warning("job %s: cleanup not recorded - the database is closed (shutdown)", job_id)

        self._track_cleanup(asyncio.create_task(cleanup_then_rescan(), name=f"ansipatch-cleanup-{job_id}"))

    def _queue_rescan(self, job_id: int) -> int | None:
        """Queue "Rescan after interrupted job #N" for the job's summary.rescan_hosts (F-14), once.
        Hosts deleted meanwhile are skipped. Never raises (it runs after the job is settled)."""
        try:
            job = self.db.get_job(job_id)
            summary = (job or {}).get("summary") or {}
            if self._stopping or not summary.get("rescan_hosts") or summary.get("rescan_job_id"):
                return None
            hosts = [h for h in (self.db.get_host(int(i)) for i in summary["rescan_hosts"]) if h]
            if not hosts:
                return None
            ids = [h["id"] for h in hosts]
            rescan = self.submit_job("scan", {"hosts": ids, "groups": [], "all_hosts": False}, hosts,
                                     trigger=RESCAN_TRIGGER, name=f"Rescan after interrupted job #{job_id}")
            self.db.update_job_summary(job_id, rescan_job_id=rescan)
            self.log_event(job_id, None, "ansipatch_rescan", None,
                           f"rescan queued: job #{rescan} on {', '.join(h['name'] for h in hosts)} - the job was "
                           "interrupted while packages may have been changing (apt/dnf finish their transaction)")
            self.publish(job_id, {"type": "job", "status": job["status"], "summary": dict(summary,
                                                                                          rescan_job_id=rescan)})
            return rescan
        except Exception:
            log.exception("job %s: could not queue the rescan", job_id)
            return None

    async def _cleanup_after_restart(self, job_ids: list[int]) -> None:
        """At startup: clean up, one job after the other, the finished jobs still marked
        cleanup_pending (interrupted by a stop, or the process died). Hosts deleted since are skipped."""
        settings = await asyncio.to_thread(self.db.get_settings)
        for job_id in job_ids:
            if self._stopping:
                return
            try:
                hosts = await asyncio.to_thread(self._hosts_to_clean, job_id)
                if not hosts:
                    continue
                await self._cleanup(job_id, hosts, settings, after_restart=True)
                if not self._stopping:
                    await asyncio.to_thread(self._queue_rescan, job_id)
            except DBClosed:
                log.warning("job %s: cleanup after restart not recorded - the database is closed", job_id)
                return
            except Exception:  # one broken job must not stop the others
                log.exception("job %s: cleanup after restart failed", job_id)

    def _hosts_to_clean(self, job_id: int) -> list[dict]:
        """Thread pool, at startup: the hosts a pending cleanup still has to visit - the ones an earlier
        cleanup run could not clean (summary.cleanup.failed), else every host of the job. [] = nothing
        to do (cleanup_pending cleared) or MAX_CLEANUP_ATTEMPTS reached (gives up)."""
        hosts = self.db.job_inventory_hosts(job_id)
        record = ((self.db.get_job(job_id) or {}).get("summary") or {}).get("cleanup") or {}
        if record.get("failed"):
            hosts = [h for h in hosts if h["name"] in record["failed"]]
        if not hosts:
            self.db.set_cleanup_pending(job_id, False)
            self.log_event(job_id, None, "ansipatch_cleanup", None,
                           "cleanup after restart: none of the job's hosts exist any more - nothing to do")
            return []
        if int(record.get("attempts") or 0) >= MAX_CLEANUP_ATTEMPTS:
            self._give_up_cleanup(job_id, record, "cleanup after restart")
            return []
        return hosts

    def _give_up_cleanup(self, job_id: int, record: dict, label: str) -> None:
        paths = f"/var/lib/ansipatch/jobs/{job_id} and /var/lib/ansipatch/jobs/{job_id}-apt"
        self.db.update_job_summary(job_id, cleanup=dict(record, gave_up=True))
        self.db.set_cleanup_pending(job_id, False)
        self.log_event(job_id, None, "ansipatch_cleanup", None,
                       f"{label}: giving up after {record.get('attempts')} attempt(s) - remove {paths} by hand on "
                       + ", ".join(sorted(record.get("failed") or {})))

    async def _cleanup(self, job_id: int, hosts: list[dict], settings: dict, after_restart: bool = False) -> None:
        """Remove /var/lib/ansipatch/jobs/<job> and -apt: killing ansible-playbook skipped the playbook's
        own ``always`` cleanup (a canceled patch leaves the /etc archive behind). Never fails the job.
        Clears cleanup_pending once the play ran to its end, even when some hosts could not be
        cleaned (they are listed in the job log); a run cut short by a stop is retried at the next start."""
        paths = f"/var/lib/ansipatch/jobs/{job_id} and /var/lib/ansipatch/jobs/{job_id}-apt"
        label = "cleanup after restart" if after_restart else "cleanup"
        try:
            import ansible_runner
        except ImportError:  # no ansible-runner: no job ever ran either
            await asyncio.to_thread(self.db.set_cleanup_pending, job_id, False)
            return
        removed: set[str] = set()
        errors: dict[str, str] = {}

        def on_event(event: dict) -> bool:
            data = event.get("event_data") or {}
            host, etype = data.get("host"), event.get("event")
            if host and etype == "runner_on_ok":
                removed.add(host)
            elif host and etype == "runner_on_failed":  # the cleanup task loops over the directories
                errors[host] = loop_failure_message(data.get("res"))
            elif host and etype == "runner_on_unreachable":
                errors[host] = "unreachable: " + loop_failure_message(data.get("res"))
            return False

        try:
            private_dir = self.data_dir / "jobs" / str(job_id) / "cleanup"
            (private_dir / "inventory").mkdir(parents=True, exist_ok=True)
            inventory_path = private_dir / "inventory" / "hosts.json"
            inventory_path.write_text(json.dumps(build_inventory(hosts, settings), indent=2))
            await asyncio.to_thread(self.log_event, job_id, None, "ansipatch_cleanup", None,
                                    f"{label}: removing {paths} on {len(hosts)} host(s)...")
            thread, runner = await asyncio.to_thread(
                ansible_runner.run_async,
                private_data_dir=str(private_dir), project_dir=str(self.ansible_dir), playbook=CLEANUP_PLAYBOOK,
                inventory=str(inventory_path), extravars={"ansipatch_job_id": job_id}, envvars=self._envvars(),
                event_handler=on_event, ident="run", quiet=True, forks=max(1, min(len(hosts), MAX_FORKS)),
                timeout=CLEANUP_TIMEOUT_S, cancel_callback=lambda: self._stopping)  # stop() does not wait 120 s
            await asyncio.to_thread(thread.join)
        except DBClosed:
            raise
        except Exception as exc:  # never let the cleanup touch the job's result
            log.exception("job %s: cleanup failed", job_id)
            await asyncio.to_thread(self._cleanup_done, job_id, hosts, label, paths, set(),
                                    {h["name"]: f"cleanup run failed: {exc}" for h in hosts})
            return
        if self._stopping or runner.rc is None:  # cut short by a service stop: retry at the next start
            await asyncio.to_thread(self.log_event, job_id, None, "ansipatch_cleanup", None,
                                    f"{label}: interrupted - it runs again when AnsiPatch starts")
            return
        await asyncio.to_thread(self._cleanup_done, job_id, hosts, label, paths, removed, errors)

    def _cleanup_done(self, job_id: int, hosts: list[dict], label: str, paths: str, removed: set[str],
                      errors: dict[str, str]) -> None:
        """Thread pool: record the outcome of a cleanup run per host (review F-25): cleanup_pending is
        cleared only when every host was cleaned; summary.cleanup = {done, failed, attempts[, gave_up]}."""
        done = sorted(removed - set(errors))
        problems = {h["name"]: (errors.get(h["name"]) or "no result (cleanup timed out?)")[:1000]
                    for h in hosts if h["name"] not in done}
        previous = ((self.db.get_job(job_id) or {}).get("summary") or {}).get("cleanup") or {}
        record = {"done": sorted(set(previous.get("done") or []) | set(done)), "failed": problems,
                  "attempts": int(previous.get("attempts") or 0) + 1}
        self.db.update_job_summary(job_id, cleanup=record)
        self.db.set_cleanup_pending(job_id, bool(problems))
        if done:
            self.log_event(job_id, None, "ansipatch_cleanup", None,
                           f"{label}: helper directories removed on {len(done)} host(s)")
        if problems:
            listed = "; ".join(f"{name}: {msg.splitlines()[0][:200] if msg else '?'}"
                               for name, msg in sorted(problems.items()))
            if record["attempts"] >= MAX_CLEANUP_ATTEMPTS:
                self.log_event(job_id, None, "ansipatch_cleanup", None,
                               f"{label}: could not clean up {len(problems)} host(s) - {listed}")
                self._give_up_cleanup(job_id, record, label)
            else:
                self.log_event(job_id, None, "ansipatch_cleanup", None,
                               f"{label}: could not clean up {len(problems)} host(s) - {listed}. Retried when "
                               f"AnsiPatch starts (attempt {record['attempts']} of {MAX_CLEANUP_ATTEMPTS}); or "
                               f"remove {paths} on them by hand")
        log.info("job %s: %s done on %d host(s), %d problem(s)", job_id, label, len(done), len(problems))

    def _interruption(self, job_id: int, info: dict) -> tuple[str, str] | None:
        """(summary error, host error) when ansible-playbook did not end on its own, None otherwise.

        rc is None = ansible-playbook died from a signal (ansible-runner reports status 'failed');
        status 'canceled' without a user cancel = stop() canceled it through cancel_callback."""
        if job_id in self._cancel or "rc" not in info:
            return None
        status, rc = info.get("runner_status"), info.get("rc")
        if self._stopping and (rc is None or status == "canceled"):
            return INTERRUPTED_BY_STOP
        if status == "failed" and rc is None:
            return INTERRUPTED_BY_KILL
        return None

    def _finalize(self, job_id: int, ctx: JobContext | None, info: dict, started: bool = True) -> bool:
        """Settle hosts and the job. ``started`` = False: no ansible-playbook ran (nothing on the hosts).

        Returns True when the hosts may still hold the job's helper directories (cleanup_pending):
        everything except a playbook that ended on its own (successful/failed with an exit code),
        whose ``always`` blocks removed them."""
        interrupted = self._interruption(job_id, info)
        canceled = job_id in self._cancel or (info.get("runner_status") == "canceled" and interrupted is None)
        stats = ctx.stats if ctx else {}
        warnings = ctx.recover_checkpoints() if ctx else []
        # F-14: package job cut short (cancel, timeout, stop/kill) while a host was running its tasks
        cut_short = canceled or interrupted is not None or info.get("runner_status") == "timeout"
        rescan_candidate = (started and ctx is not None and cut_short and ctx.kind in PACKAGE_JOB_KINDS
                            and not ctx.dry_run)
        rescan_hosts: list[int] = []
        for row in self.db.job_hosts(job_id):
            name = row["host_name"]
            if rescan_candidate and row["status"] == "running" and row["host_id"] is not None:
                rescan_hosts.append(row["host_id"])
            fields: dict[str, Any] = {}
            settled = settle_host(row["status"], name, stats, info.get("runner_status"), canceled,
                                  interrupted[1] if interrupted else None)
            if settled:
                fields["status"], fields["error"] = settled
                if info.get("error") and not canceled:
                    fields["error"] = info["error"]
            if stats:
                fields["recap"] = {k: stats[k].get(name, 0) for k in STATS_KEYS if k != "processed"}
            if fields:
                self.db.update_job_host(job_id, name, **fields)
            if settled:
                self.publish(job_id, {"type": "host", "host": name, "status": fields["status"],
                                      "error": fields["error"]})

        rows = self.db.job_hosts(job_id)
        status = derive_job_status([r["status"] for r in rows], canceled)
        summary = dict(info)
        summary["hosts"] = dict(Counter(r["status"] for r in rows))
        summary["changed_packages"] = sum(len(r["changed_pkgs"]) for r in rows if r["status"] == "changed")
        if interrupted:
            summary["error"] = interrupted[0]
        if warnings:
            summary["warnings"] = list(summary.get("warnings") or []) + warnings
        if rescan_hosts:
            summary["rescan_hosts"] = rescan_hosts
        job = {"kind": ctx.kind, "params": ctx.params} if ctx else (self.db.get_job(job_id) or {})
        if job.get("kind") == "reboot":
            summary.update(reboot_summary(rows, job.get("params")))
        if status not in ("success", "canceled") and "error" not in summary and info.get("rc") not in (0, None):
            summary["error"] = f"ansible-playbook exited with rc={info['rc']} ({info.get('runner_status')})"
        ended_alone = (interrupted is None and info.get("runner_status") in ("successful", "failed")
                       and info.get("rc") is not None)
        pending = started and not ended_alone
        self.db.set_cleanup_pending(job_id, pending)
        self.db.finish_job(job_id, status, summary)
        counts = ", ".join(f"{k}={v}" for k, v in sorted(summary["hosts"].items()))
        self.log_event(job_id, None, "ansipatch_finished", None,
                       f"Job #{job_id} finished: {status.upper()} ({counts})"
                       + (f" - {summary['error']}" if summary.get("error") else ""))
        self.publish(job_id, {"type": "job", "status": status, "summary": summary})
        log.info("job %s finished: %s %s", job_id, status, counts)
        return pending


def remove_job_dirs(data_dir: Path, job_ids: list[int]) -> None:
    """Remove the run directories and checkpoint archives of purged jobs."""
    for job_id in job_ids:
        shutil.rmtree(Path(data_dir) / "jobs" / str(job_id), ignore_errors=True)
    remove_job_checkpoint_dirs(data_dir, job_ids)
