"""SQLite storage layer (stdlib sqlite3, no ORM).

A single connection guarded by an RLock is shared by the FastAPI threadpool,
the asyncio loop and the ansible-runner event threads. SQLite has a single
writer anyway, and every statement here is short, so serialising access is
both the simplest and the safest option (no "database is locked" surprises).
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

from .checkpoints import install_time_hints, verified_hints
from .jobnames import auto_job_name
from .packages import base_package_name

log = logging.getLogger("ansipatch.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS hosts (
    id              INTEGER PRIMARY KEY,
    name            TEXT NOT NULL UNIQUE,
    address         TEXT NOT NULL,
    ssh_user        TEXT NOT NULL,
    ssh_port        INTEGER NOT NULL DEFAULT 22,
    groups          TEXT NOT NULL DEFAULT '',
    os              TEXT,
    kernel          TEXT,
    pkg_mgr         TEXT,
    last_scan_at    TEXT,
    last_seen_ok    TEXT,
    last_contact_at TEXT,
    last_contact_ok INTEGER,
    last_error      TEXT,
    reboot_required INTEGER NOT NULL DEFAULT 0,
    notes           TEXT NOT NULL DEFAULT '',
    last_pkg_sync_at TEXT
);

CREATE TABLE IF NOT EXISTS pending_updates (
    id              INTEGER PRIMARY KEY,
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    name            TEXT NOT NULL,
    current_version TEXT,
    new_version     TEXT,
    repo            TEXT,
    is_security     INTEGER NOT NULL DEFAULT 0,
    base_name       TEXT              -- name without :arch / .arch, joins installed_packages.name
);
CREATE INDEX IF NOT EXISTS ix_pending_host ON pending_updates(host_id);

-- v4: installed-package inventory, replaced per host after every scan (and patch/rollback report).
CREATE TABLE IF NOT EXISTS installed_packages (
    id      INTEGER PRIMARY KEY,
    host_id INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    name    TEXT NOT NULL,             -- base name; multi-arch copies are separate rows
    version TEXT NOT NULL,             -- "v1, v2" for rpm install-only packages (kernel)
    arch    TEXT NOT NULL DEFAULT '',
    UNIQUE (host_id, name, arch)
);
CREATE INDEX IF NOT EXISTS ix_installed_name ON installed_packages(name);
CREATE INDEX IF NOT EXISTS ix_installed_host ON installed_packages(host_id);

{jobs_ddl};
CREATE INDEX IF NOT EXISTS ix_jobs_created ON jobs(created_at);

{job_hosts_ddl};
CREATE INDEX IF NOT EXISTS ix_job_hosts_host ON job_hosts(host_id);

CREATE TABLE IF NOT EXISTS job_events (
    id         INTEGER PRIMARY KEY,
    job_id     INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    ts         TEXT NOT NULL,
    host       TEXT,
    event_type TEXT NOT NULL,
    task       TEXT,
    stdout     TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_job_events_job ON job_events(job_id, id);

{schedules_ddl};

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    must_change   INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

-- v2: per-host state captured by every patch job before it touches packages.
CREATE TABLE IF NOT EXISTS checkpoints (
    id                 INTEGER PRIMARY KEY,
    job_id             INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    host_id            INTEGER REFERENCES hosts(id) ON DELETE SET NULL,
    host_name          TEXT NOT NULL,
    created_at         TEXT NOT NULL,
    ts_snapshot        TEXT NOT NULL,              -- YYYYMMDDTHHMMSSZ (UTC, host clock)
    pkg_mgr            TEXT,
    os                 TEXT,
    codename           TEXT,
    arch               TEXT,
    pkg_count          INTEGER NOT NULL DEFAULT 0,
    manifest           TEXT NOT NULL DEFAULT '',   -- "name=version" lines
    install_times_json TEXT NOT NULL DEFAULT '{}', -- {name: epoch} when each version was unpacked
    auto_pkgs_json     TEXT NOT NULL DEFAULT '[]', -- packages marked "automatically installed"
    kernels_json       TEXT NOT NULL DEFAULT '[]',
    running_kernel     TEXT,
    etc_archive_path   TEXT,                       -- relative to the data dir; NULL = not kept
    etc_archive_size   INTEGER,
    fs_snapshot_json   TEXT,                       -- v7: filesystem snapshot probe/result (NULL = none)
    UNIQUE (job_id, host_name)
);
CREATE INDEX IF NOT EXISTS ix_checkpoints_created ON checkpoints(created_at);

{host_groups_ddl};

-- v5: which snapshot.ubuntu.com timestamp serves an old version (rollback). One row per
-- (package, version, codename, arch); precedence verified > launchpad > install-time
-- (see upsert_snapshot_hints and docs/ROLLBACK-SNAPSHOT-HINTS-DESIGN.md).
CREATE TABLE IF NOT EXISTS snapshot_hints (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,          -- package name as in the manifest (incl. :arch)
    version    TEXT NOT NULL,
    codename   TEXT NOT NULL,          -- noble, jammy ...
    arch       TEXT NOT NULL,          -- amd64, i386
    snapshot   TEXT NOT NULL,          -- YYYYMMDDTHHMMSSZ
    source     TEXT NOT NULL CHECK (source IN ('verified', 'launchpad', 'install-time')),
    seen_at    TEXT NOT NULL,
    UNIQUE (name, version, codename, arch)
);
"""

# v7: the valid kinds are checked in code, no longer by a CHECK constraint - adding a kind used to need
# a table rebuild (v2, v7). These tuples are the single source (review F-36): models.py builds its
# Literal types from them, tests check that runner.PLAYBOOKS has a playbook for every job kind.
JOB_KINDS = ("scan", "patch", "rollback", "reboot", "etc-diff", "etc-restore")
SCHEDULE_KINDS = ("scan", "patch", "reboot", "rollback")
FORM_JOB_KINDS = ("scan", "patch", "reboot")  # POST /api/jobs (the others have their own endpoints)
JOB_STATUSES = ("queued", "running", "success", "partial", "failed", "canceled")
JOBS_DDL = """CREATE TABLE IF NOT EXISTS jobs (
    id            INTEGER PRIMARY KEY,
    kind          TEXT NOT NULL,
    params_json   TEXT NOT NULL DEFAULT '{}',
    status        TEXT NOT NULL DEFAULT 'queued',
    trigger       TEXT NOT NULL DEFAULT 'manual',
    created_at    TEXT NOT NULL,
    started_at    TEXT,
    finished_at   TEXT,
    summary_json  TEXT NOT NULL DEFAULT '{}',
    source_job_id INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
    name          TEXT NOT NULL DEFAULT '',
    cleanup_pending INTEGER NOT NULL DEFAULT 0
)"""
# v6: cleanup_pending = 1 from the moment a job starts until its helper directories on the hosts
# are known to be gone (the playbook's own `always` block ran, or ansible/cleanup.yml did).
# v5: host_id became a foreign key (ON DELETE SET NULL) - a deleted host no longer leaves a
# dangling link in the job history; host_name keeps the name for display.
JOB_HOSTS_DDL = """CREATE TABLE IF NOT EXISTS job_hosts (
    id                INTEGER PRIMARY KEY,
    job_id            INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    host_id           INTEGER REFERENCES hosts(id) ON DELETE SET NULL,
    host_name         TEXT NOT NULL,
    status            TEXT NOT NULL DEFAULT 'pending',
    changed_pkgs_json TEXT NOT NULL DEFAULT '[]',
    result_json       TEXT NOT NULL DEFAULT '{}',
    recap_json        TEXT NOT NULL DEFAULT '{}',
    error             TEXT,
    plan_json         TEXT NOT NULL DEFAULT '[]',
    UNIQUE (job_id, host_name)
)"""
# v7: no CHECK on kind (SCHEDULE_KINDS in code); once_at = one-off schedule (ISO UTC, cron is then
# ''), source_job_id = the patch job a scheduled rollback undoes, last_error = why the last fire failed.
# last_job_id has NO foreign key (it predates v7): after retention purged that job it points nowhere -
# readers treat a missing job as "none" (scheduler.run_now, the UI link).
SCHEDULES_DDL = """CREATE TABLE IF NOT EXISTS schedules (
    id            INTEGER PRIMARY KEY,
    name          TEXT NOT NULL,
    cron          TEXT NOT NULL,
    kind          TEXT NOT NULL,
    params_json   TEXT NOT NULL DEFAULT '{}',
    enabled       INTEGER NOT NULL DEFAULT 1,
    last_run_at   TEXT,
    last_job_id   INTEGER,
    once_at       TEXT,
    source_job_id INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
    last_error    TEXT
)"""
# v3: registry of host groups. Hosts keep their labels in hosts.groups; the API only accepts
# labels registered here (INI import registers missing ones). "groups" is an SQL keyword.
# v7: names are lower-case (models.clean_groups) and UNIQUE ... COLLATE NOCASE backs that up.
HOST_GROUPS_DDL = """CREATE TABLE IF NOT EXISTS host_groups (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE COLLATE NOCASE,
    description TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL
)"""
SCHEMA = (SCHEMA.replace("{jobs_ddl}", JOBS_DDL).replace("{job_hosts_ddl}", JOB_HOSTS_DDL)
          .replace("{schedules_ddl}", SCHEDULES_DDL).replace("{host_groups_ddl}", HOST_GROUPS_DDL))
JOB_COLUMNS_V1 = "id, kind, params_json, status, trigger, created_at, started_at, finished_at, summary_json"
JOB_COLUMNS_V6 = JOB_COLUMNS_V1 + ", source_job_id, name, cleanup_pending"
SCHEDULE_COLUMNS_V6 = "id, name, cron, kind, params_json, enabled, last_run_at, last_job_id"
JOB_HOST_COLUMNS = ("id, job_id, host_id, host_name, status, changed_pkgs_json, result_json, recap_json, error, "
                    "plan_json")
# PRAGMA user_version after init_schema(). v1-v4 were detected from the DDL/columns (user_version
# stayed 0); from v5 on every schema change bumps this number and adds a step in _migrate().
SCHEMA_VERSION = 7

HINT_SOURCES = ("verified", "launchpad", "install-time")
# verified overwrites everything (the newest verification wins), launchpad overwrites
# install-time, install-time only replaces an install-time hint with an EARLIER snapshot.
_HINT_UPSERT = (
    "INSERT INTO snapshot_hints (name, version, codename, arch, snapshot, source, seen_at) "
    "VALUES (?, ?, ?, ?, ?, ?, ?) "
    "ON CONFLICT (name, version, codename, arch) DO UPDATE SET snapshot = excluded.snapshot, "
    "source = excluded.source, seen_at = excluded.seen_at WHERE "
    "(excluded.source = 'verified' AND (snapshot_hints.source <> 'verified' "
    " OR excluded.seen_at >= snapshot_hints.seen_at)) "
    "OR (excluded.source = 'launchpad' AND snapshot_hints.source <> 'verified') "
    "OR (excluded.source = 'install-time' AND snapshot_hints.source = 'install-time' "
    " AND excluded.snapshot < snapshot_hints.snapshot)"
)

# User-editable settings and their defaults. Values are stored JSON-encoded.
SETTING_DEFAULTS: dict[str, Any] = {
    "ssh_key_path": "",
    "ssh_common_args": "-o StrictHostKeyChecking=accept-new",
    "default_ssh_user": "ubuntu",
    "max_concurrent_jobs": 2,
    "stale_days": 7,
    "job_timeout_min": 180,
    "apt_lock_timeout": 300,
    "job_retention_days": 90,
    "reboot_timeout": 600,
    "rollback_exclude": "postgresql*, mysql*, mariadb*",
    "checkpoint_retention_days": 90,
    # Where a rollback looks up the archive date of an old version it has not used before:
    # "launchpad" (api.launchpad.net publishing history) or "off" (install time only).
    "snapshot_lookup": "launchpad",
    # Rollback: when a version is missing from its snapshot, the host tries up to this many earlier
    # snapshots (-1, -3, -7, -14, -30, -60 days) before failing. 0 = off.
    "snapshot_probe_max": 3,
    # 2.6: snapshot the root filesystem (LVM thin/thick, btrfs) with each patch checkpoint: auto | off
    "fs_snapshot": "auto",
    # size of a thick LVM snapshot, GiB (taken from the VG's free space; thin snapshots need none)
    "fs_snapshot_max_gb": 4,
}

DEFAULT_SCHEDULE = {
    "name": "Daily scan (all hosts)",
    "cron": "0 6 * * *",
    "kind": "scan",
    "params": {"all_hosts": True},
}

ACTIVE_JOB_STATUSES = ("queued", "running")
UNFINISHED_HOST_STATUSES = ("pending", "running")


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def split_groups(value: str | None) -> list[str]:
    return [g for g in (value or "").split(",") if g]


def join_groups(groups: list[str]) -> str:
    return ",".join(sorted(set(groups)))


class DBClosed(RuntimeError):
    """The database was closed (service shutdown): a late writer (runner thread, cleanup) gets this
    instead of sqlite3.ProgrammingError, and logs one line instead of a traceback (review F-24)."""


def _loads(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except ValueError:
        return default


class DB:
    def __init__(self, path: str):
        self.path = path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._closed = False

    # ------------------------------------------------------------------ core
    def close(self) -> None:
        """Close the connection (idempotent). Every later call raises DBClosed."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._conn.close()

    @property
    def closed(self) -> bool:
        return self._closed

    def _check_open(self) -> None:
        if self._closed:
            raise DBClosed("the database is closed (AnsiPatch is stopping)")

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """Run several statements atomically (BEGIN IMMEDIATE ... COMMIT).

        COMMIT is inside the protected block: a failed COMMIT (e.g. a deferred foreign key, disk
        full) can leave the shared connection inside the transaction, and every later BEGIN would
        then fail with "cannot start a transaction within a transaction". Any error rolls back
        when a transaction is still open and the ORIGINAL exception is re-raised."""
        with self._lock:
            self._check_open()
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
                self._conn.execute("COMMIT")
            except BaseException:
                if self._conn.in_transaction:
                    try:
                        self._conn.execute("ROLLBACK")
                    except sqlite3.Error:
                        log.exception("ROLLBACK failed after an error inside a transaction")
                raise

    @contextmanager
    def exclusive(self) -> Iterator[None]:
        """Hold the connection lock across several calls (check-then-act without a race): nothing else
        - e.g. create_job - can read or write in between. The calls inside may use tx() themselves."""
        with self._lock:
            yield

    def all(self, sql: str, params: tuple | list = ()) -> list[dict]:
        with self._lock:
            self._check_open()
            return [dict(r) for r in self._conn.execute(sql, params)]

    def one(self, sql: str, params: tuple | list = ()) -> dict | None:
        with self._lock:
            self._check_open()
            row = self._conn.execute(sql, params).fetchone()
            return dict(row) if row else None

    def execute(self, sql: str, params: tuple | list = ()) -> sqlite3.Cursor:
        with self._lock:
            self._check_open()
            return self._conn.execute(sql, params)

    def init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._migrate()
        with self.tx() as c:
            if c.execute("SELECT 1 FROM settings WHERE key = '_meta.seeded'").fetchone():
                return
            s = DEFAULT_SCHEDULE
            c.execute(
                "INSERT INTO schedules (name, cron, kind, params_json, enabled) VALUES (?, ?, ?, ?, 1)",
                (s["name"], s["cron"], s["kind"], json.dumps(s["params"])),
            )
            c.execute("INSERT INTO settings (key, value) VALUES ('_meta.seeded', '1')")

    def _migrate(self) -> None:
        """Bring any older database up to SCHEMA_VERSION, step by step (caller holds the lock; every
        step is idempotent - a new database runs them all too).

        v1 -> v2  ``jobs`` had ``CHECK (kind IN ('scan', 'patch'))``, which SQLite cannot alter: the
                  table is rebuilt following https://www.sqlite.org/lang_altertable.html#otheralter
                  (foreign keys off, copy, drop, rename) so ids, job_hosts and job_events are kept;
                  job_hosts.plan_json, ix_jobs_source.
        v3        jobs.name (+ backfill), host labels registered in host_groups.
        v4        hosts.last_pkg_sync_at, pending_updates.base_name (+ backfill, index).
        v5        job_hosts.host_id foreign key (rebuild), snapshot_hints backfill.
        v6        jobs.cleanup_pending.
        v7        _migrate_v7: no CHECK on kinds, schedules once_at/source_job_id/last_error,
                  host_groups NOCASE, checkpoints.fs_snapshot_json.
        v1-v4 are detected from the DDL/columns (user_version stayed 0); from v5 on by user_version.
        """
        c = self._conn
        # v1 = the 2.0 columns only (a v7 jobs table has no CHECK at all, so the DDL is not a test)
        if "source_job_id" not in {row[1] for row in c.execute("PRAGMA table_info(jobs)")}:
            c.execute("PRAGMA foreign_keys=OFF")  # no effect inside a transaction: set it first
            try:
                c.execute("BEGIN IMMEDIATE")
                try:
                    c.execute(JOBS_DDL.replace("CREATE TABLE IF NOT EXISTS jobs", "CREATE TABLE jobs_v2", 1))
                    c.execute(f"INSERT INTO jobs_v2 ({JOB_COLUMNS_V1}) SELECT {JOB_COLUMNS_V1} FROM jobs")
                    c.execute("DROP TABLE jobs")
                    c.execute("ALTER TABLE jobs_v2 RENAME TO jobs")
                    c.execute("CREATE INDEX IF NOT EXISTS ix_jobs_created ON jobs(created_at)")
                    broken = c.execute("PRAGMA foreign_key_check").fetchall()
                    if broken:
                        raise sqlite3.DatabaseError(f"foreign key check failed after migration: {broken[:5]}")
                    c.execute("COMMIT")
                except BaseException:
                    c.execute("ROLLBACK")
                    raise
            finally:
                c.execute("PRAGMA foreign_keys=ON")
        columns = {row[1] for row in c.execute("PRAGMA table_info(job_hosts)")}
        if "plan_json" not in columns:
            c.execute("ALTER TABLE job_hosts ADD COLUMN plan_json TEXT NOT NULL DEFAULT '[]'")
        c.execute("CREATE INDEX IF NOT EXISTS ix_jobs_source ON jobs(source_job_id)")
        # v3: job names (a constant default allows a plain ADD COLUMN; v1 got it from the rebuild)
        if "name" not in {row[1] for row in c.execute("PRAGMA table_info(jobs)")}:
            c.execute("ALTER TABLE jobs ADD COLUMN name TEXT NOT NULL DEFAULT ''")
        self._backfill_job_names()
        # v3: every label already on a host becomes a registered group (assignments unchanged).
        labels = sorted({g for (value,) in c.execute("SELECT groups FROM hosts") for g in split_groups(value)})
        self._register_groups(c, labels)
        # v4: package inventory. NULL last_pkg_sync_at = "no inventory yet" (not "nothing installed").
        if "last_pkg_sync_at" not in {row[1] for row in c.execute("PRAGMA table_info(hosts)")}:
            c.execute("ALTER TABLE hosts ADD COLUMN last_pkg_sync_at TEXT")
        if "base_name" not in {row[1] for row in c.execute("PRAGMA table_info(pending_updates)")}:
            c.execute("ALTER TABLE pending_updates ADD COLUMN base_name TEXT")
        rows = c.execute("SELECT id, name FROM pending_updates WHERE base_name IS NULL").fetchall()
        if rows:
            c.execute("BEGIN IMMEDIATE")
            c.executemany("UPDATE pending_updates SET base_name = ? WHERE id = ?",
                          [(base_package_name(r["name"]), r["id"]) for r in rows])
            c.execute("COMMIT")
        c.execute("CREATE INDEX IF NOT EXISTS ix_pending_base ON pending_updates(base_name)")
        # v5 (2.3.0): job_hosts.host_id foreign key + snapshot_hints backfill.
        if c.execute("PRAGMA user_version").fetchone()[0] < 5:
            self._rebuild_job_hosts()
            self._backfill_snapshot_hints()
            c.execute("PRAGMA user_version = 5")
        # v6 (2.5.0): jobs.cleanup_pending. Finished jobs are not cleaned up again (0); a job a dead
        # process left 'running' did start on its hosts, so recover_jobs() cleans it up (1).
        if c.execute("PRAGMA user_version").fetchone()[0] < 6:
            if "cleanup_pending" not in {row[1] for row in c.execute("PRAGMA table_info(jobs)")}:
                c.execute("ALTER TABLE jobs ADD COLUMN cleanup_pending INTEGER NOT NULL DEFAULT 0")
                c.execute("UPDATE jobs SET cleanup_pending = 1 WHERE status = 'running'")
            c.execute("PRAGMA user_version = 6")
        # v7 (2.6.0): one transaction - jobs/schedules without CHECK on kind, schedules.once_at/
        # source_job_id/last_error, host_groups NOCASE (case duplicates merged), checkpoints.fs_snapshot_json.
        if c.execute("PRAGMA user_version").fetchone()[0] < 7:
            self._migrate_v7()

    @staticmethod
    def _table_sql(c: sqlite3.Connection, name: str) -> str:
        row = c.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone()
        return row[0] if row else ""

    def _migrate_v7(self) -> None:
        """Schema v7 in one transaction (caller holds the lock). Every part checks before it changes,
        so a fresh database (already v7 DDL) only gets user_version = 7.

        Rebuilds keep ids (same procedure as v1 -> v2: foreign keys off BEFORE the transaction,
        create, copy, drop, rename, foreign_key_check)."""
        c = self._conn
        c.execute("PRAGMA foreign_keys=OFF")
        try:
            c.execute("BEGIN IMMEDIATE")
            try:
                if "CHECK" in self._table_sql(c, "jobs"):
                    c.execute(JOBS_DDL.replace("CREATE TABLE IF NOT EXISTS jobs", "CREATE TABLE jobs_v7", 1))
                    c.execute(f"INSERT INTO jobs_v7 ({JOB_COLUMNS_V6}) SELECT {JOB_COLUMNS_V6} FROM jobs")
                    c.execute("DROP TABLE jobs")
                    c.execute("ALTER TABLE jobs_v7 RENAME TO jobs")
                    c.execute("CREATE INDEX IF NOT EXISTS ix_jobs_created ON jobs(created_at)")
                    c.execute("CREATE INDEX IF NOT EXISTS ix_jobs_source ON jobs(source_job_id)")
                if "once_at" not in self._table_sql(c, "schedules"):
                    c.execute(SCHEDULES_DDL.replace("CREATE TABLE IF NOT EXISTS schedules",
                                                    "CREATE TABLE schedules_v7", 1))
                    c.execute(f"INSERT INTO schedules_v7 ({SCHEDULE_COLUMNS_V6}) "
                              f"SELECT {SCHEDULE_COLUMNS_V6} FROM schedules")
                    c.execute("DROP TABLE schedules")
                    c.execute("ALTER TABLE schedules_v7 RENAME TO schedules")
                if "NOCASE" not in self._table_sql(c, "host_groups"):
                    merged = self._merge_case_groups(c)
                    if merged:
                        log.warning("schema v7: merged %d host group(s) that differed only in case", merged)
                if "fs_snapshot_json" not in {row[1] for row in c.execute("PRAGMA table_info(checkpoints)")}:
                    c.execute("ALTER TABLE checkpoints ADD COLUMN fs_snapshot_json TEXT")
                # the rebuilt tables' own references (their children keep the same ids); rows another
                # table left dangling before 2.6 must not block the upgrade
                broken = [tuple(r) for t in ("jobs", "schedules")
                          for r in c.execute(f"PRAGMA foreign_key_check({t})").fetchall()]
                if broken:
                    raise sqlite3.DatabaseError(f"foreign key check failed after migration: {broken[:5]}")
                c.execute("PRAGMA user_version = 7")
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise
        finally:
            c.execute("PRAGMA foreign_keys=ON")

    @staticmethod
    def _merge_case_groups(c: sqlite3.Connection) -> int:
        """Lower-case every group name (registry, host labels, schedule targets) and merge names that
        differ only in case: the row with the smallest id stays (its description, or the first
        non-empty one). Rebuilds host_groups with UNIQUE ... COLLATE NOCASE. Returns rows merged."""
        keep: dict[str, dict] = {}
        merged = 0
        for row in c.execute("SELECT id, name, description, created_at FROM host_groups ORDER BY id").fetchall():
            key = row["name"].strip().lower()
            if key in keep:
                merged += 1
                if not keep[key]["description"]:
                    keep[key]["description"] = row["description"]
                continue
            keep[key] = dict(row, name=key)
        c.execute(HOST_GROUPS_DDL.replace("CREATE TABLE IF NOT EXISTS host_groups", "CREATE TABLE host_groups_v7", 1))
        c.executemany("INSERT INTO host_groups_v7 (id, name, description, created_at) VALUES (?, ?, ?, ?)",
                      [(r["id"], r["name"], r["description"], r["created_at"]) for r in keep.values()])
        c.execute("DROP TABLE host_groups")
        c.execute("ALTER TABLE host_groups_v7 RENAME TO host_groups")
        for h in c.execute("SELECT id, groups FROM hosts").fetchall():
            lowered = join_groups([g.lower() for g in split_groups(h["groups"])])
            if lowered != h["groups"]:
                c.execute("UPDATE hosts SET groups = ? WHERE id = ?", (lowered, h["id"]))
        for s in c.execute("SELECT id, params_json FROM schedules").fetchall():
            params = _loads(s["params_json"], {})
            groups = params.get("groups") if isinstance(params, dict) else None
            if groups:
                lowered = list(dict.fromkeys(str(g).lower() for g in groups))
                if lowered != groups:
                    params["groups"] = lowered
                    c.execute("UPDATE schedules SET params_json = ? WHERE id = ?", (json.dumps(params), s["id"]))
        return merged

    def _rebuild_job_hosts(self) -> None:
        """Give job_hosts.host_id its foreign key (SQLite cannot add one: rebuild, keeping ids).

        Rows of hosts deleted before v5 get host_id NULL - the state ON DELETE SET NULL produces.
        Same procedure as the v1 -> v2 jobs rebuild (caller holds the lock).
        """
        c = self._conn
        sql = c.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'job_hosts'").fetchone()[0]
        if "REFERENCES hosts" in sql:
            return
        c.execute("PRAGMA foreign_keys=OFF")
        try:
            c.execute("BEGIN IMMEDIATE")
            try:
                c.execute(JOB_HOSTS_DDL.replace("CREATE TABLE IF NOT EXISTS job_hosts", "CREATE TABLE job_hosts_v5", 1))
                select = JOB_HOST_COLUMNS.replace(
                    "host_id,", "CASE WHEN host_id IN (SELECT id FROM hosts) THEN host_id END,", 1)
                c.execute(f"INSERT INTO job_hosts_v5 ({JOB_HOST_COLUMNS}) SELECT {select} FROM job_hosts")
                c.execute("DROP TABLE job_hosts")
                c.execute("ALTER TABLE job_hosts_v5 RENAME TO job_hosts")
                c.execute("CREATE INDEX IF NOT EXISTS ix_job_hosts_host ON job_hosts(host_id)")
                broken = c.execute("PRAGMA foreign_key_check").fetchall()
                if broken:
                    raise sqlite3.DatabaseError(f"foreign key check failed after migration: {broken[:5]}")
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise
        finally:
            c.execute("PRAGMA foreign_keys=ON")

    def _backfill_snapshot_hints(self) -> None:
        """Hints from data stored before v5 (caller holds the lock; idempotent through the upsert rules).

        install-time: every checkpoint's unpack times. verified: the snapshots that successful
        rollbacks used (real run 'changed' or dry run 'ok'), for the versions they reported.
        """
        c = self._conn
        for cp in c.execute("SELECT created_at, codename, arch, manifest, install_times_json FROM checkpoints "
                            "WHERE codename IS NOT NULL AND arch IS NOT NULL ORDER BY id").fetchall():
            rows = install_time_hints(cp["manifest"], _loads(cp["install_times_json"], {}))
            self.upsert_snapshot_hints(cp["codename"], cp["arch"], rows, "install-time", cp["created_at"])
        for jh in c.execute(
                "SELECT jh.host_id, jh.host_name, jh.plan_json, jh.changed_pkgs_json, j.source_job_id, "
                "COALESCE(j.finished_at, j.created_at) AS seen FROM job_hosts jh JOIN jobs j ON j.id = jh.job_id "
                "WHERE j.kind = 'rollback' AND jh.status IN ('changed', 'ok') AND j.source_job_id IS NOT NULL "
                "ORDER BY j.id").fetchall():
            platform = self.source_checkpoint_platform(jh["source_job_id"], jh["host_id"], jh["host_name"])
            if platform:
                rows = verified_hints(_loads(jh["plan_json"], []), _loads(jh["changed_pkgs_json"], []))
                self.upsert_snapshot_hints(platform[0], platform[1], rows, "verified", jh["seen"])

    @staticmethod
    def _register_groups(c: sqlite3.Connection, names: list[str]) -> None:
        now = utcnow()
        c.executemany("INSERT OR IGNORE INTO host_groups (name, created_at) VALUES (?, ?)", [(n, now) for n in names])

    def _backfill_job_names(self) -> None:
        """Give every unnamed job (created before v3) its auto-name (caller holds the lock)."""
        c = self._conn
        jobs = c.execute(
            "SELECT id, kind, params_json, trigger, source_job_id FROM jobs WHERE name = '' OR name IS NULL"
        ).fetchall()
        if not jobs:
            return
        c.execute("BEGIN IMMEDIATE")
        try:
            for job in jobs:
                hosts = [{"id": r["host_id"], "name": r["host_name"], "groups": split_groups(r["groups"])}
                         for r in c.execute(
                             "SELECT jh.host_id, jh.host_name, h.groups FROM job_hosts jh "
                             "LEFT JOIN hosts h ON h.id = jh.host_id WHERE jh.job_id = ? ORDER BY jh.host_name",
                             (job["id"],))]
                name = auto_job_name(job["kind"], _loads(job["params_json"], {}), hosts, job["trigger"],
                                     job["source_job_id"])
                c.execute("UPDATE jobs SET name = ? WHERE id = ?", (name, job["id"]))
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise

    # -------------------------------------------------------------- settings
    def get_settings(self) -> dict[str, Any]:
        values = dict(SETTING_DEFAULTS)
        for row in self.all("SELECT key, value FROM settings"):
            if row["key"] in SETTING_DEFAULTS:
                values[row["key"]] = _loads(row["value"], SETTING_DEFAULTS[row["key"]])
        return values

    def update_settings(self, changes: dict[str, Any]) -> dict[str, Any]:
        with self.tx() as c:
            for key, value in changes.items():
                if key not in SETTING_DEFAULTS:
                    raise KeyError(key)
                c.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, json.dumps(value)),
                )
        return self.get_settings()

    # ------------------------------------------------------- users/sessions
    def count_users(self) -> int:
        return self.one("SELECT COUNT(*) AS n FROM users")["n"]

    def get_user(self, username: str) -> dict | None:
        return self.one("SELECT * FROM users WHERE username = ?", (username,))

    def create_user(self, username: str, password_hash: str, must_change: bool) -> int:
        cur = self.execute(
            "INSERT INTO users (username, password_hash, must_change) VALUES (?, ?, ?)",
            (username, password_hash, int(must_change)),
        )
        return cur.lastrowid

    def set_password(self, user_id: int, password_hash: str, must_change: bool) -> None:
        self.execute(
            "UPDATE users SET password_hash = ?, must_change = ? WHERE id = ?",
            (password_hash, int(must_change), user_id),
        )

    def change_password(self, user_id: int, password_hash: str, keep_token_hash: str | None = None,
                        must_change: bool = False, expected_password_hash: str | None = None) -> bool:
        """Set a new password and delete the user's other sessions in ONE transaction (review F-17):
        no request can see the new password with the old sessions still valid. ``keep_token_hash`` =
        the session that asked (stays signed in). ``expected_password_hash`` = the hash the caller
        verified the current password against: when it changed meanwhile (a concurrent change),
        nothing is written and False is returned."""
        with self.tx() as c:
            if expected_password_hash is None:
                cur = c.execute("UPDATE users SET password_hash = ?, must_change = ? WHERE id = ?",
                                (password_hash, int(must_change), user_id))
            else:
                cur = c.execute("UPDATE users SET password_hash = ?, must_change = ? WHERE id = ? AND password_hash = ?",
                                (password_hash, int(must_change), user_id, expected_password_hash))
            if cur.rowcount == 0:
                return False
            c.execute("DELETE FROM sessions WHERE user_id = ? AND token_hash != ?", (user_id, keep_token_hash or ""))
        return True

    def create_session(self, token_hash: str, user_id: int, ttl: timedelta,
                       expected_password_hash: str | None = None) -> bool:
        """Insert a session. With ``expected_password_hash`` (login, review F-17) the row is inserted only
        while the user's stored hash still equals the one the password was checked against: a login
        that overlapped a password change gets no session (False)."""
        now = datetime.now(timezone.utc)
        with self.tx() as c:
            c.execute("DELETE FROM sessions WHERE expires_at < ?", (iso(now),))
            if expected_password_hash is None:
                cur = c.execute(
                    "INSERT INTO sessions (token_hash, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                    (token_hash, user_id, iso(now), iso(now + ttl)),
                )
            else:
                cur = c.execute(
                    "INSERT INTO sessions (token_hash, user_id, created_at, expires_at) "
                    "SELECT ?, id, ?, ? FROM users WHERE id = ? AND password_hash = ?",
                    (token_hash, iso(now), iso(now + ttl), user_id, expected_password_hash),
                )
            return cur.rowcount > 0

    def session_user(self, token_hash: str) -> dict | None:
        return self.one(
            "SELECT u.id, u.username, u.must_change FROM sessions s JOIN users u ON u.id = s.user_id "
            "WHERE s.token_hash = ? AND s.expires_at > ?",
            (token_hash, utcnow()),
        )

    def delete_session(self, token_hash: str) -> None:
        self.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))

    def delete_user_sessions(self, user_id: int, keep: str | None = None) -> None:
        self.execute(
            "DELETE FROM sessions WHERE user_id = ? AND token_hash != ?", (user_id, keep or "")
        )

    # ----------------------------------------------------------------- hosts
    @staticmethod
    def _host_out(row: dict) -> dict:
        row["groups"] = split_groups(row.get("groups"))
        row["reboot_required"] = bool(row.get("reboot_required"))
        if row.get("last_contact_ok") is not None:
            row["last_contact_ok"] = bool(row["last_contact_ok"])
        return row

    _HOSTS_SQL = (
        "SELECT h.*, COALESCE(u.total, 0) AS updates_total, COALESCE(u.security, 0) AS updates_security "
        "FROM hosts h LEFT JOIN (SELECT host_id, COUNT(*) AS total, SUM(is_security) AS security "
        "FROM pending_updates GROUP BY host_id) u ON u.host_id = h.id"
    )

    def list_hosts(self) -> list[dict]:
        return [self._host_out(r) for r in self.all(self._HOSTS_SQL + " ORDER BY h.name")]

    def get_host(self, host_id: int) -> dict | None:
        row = self.one(self._HOSTS_SQL + " WHERE h.id = ?", (host_id,))
        return self._host_out(row) if row else None

    def create_host(self, data: dict) -> int:
        """Insert a host; its group labels are registered in host_groups (the API checks they exist first)."""
        with self.tx() as c:
            cur = c.execute(
                "INSERT INTO hosts (name, address, ssh_user, ssh_port, groups, notes) VALUES (?, ?, ?, ?, ?, ?)",
                (data["name"], data["address"], data["ssh_user"], data["ssh_port"],
                 join_groups(data.get("groups", [])), data.get("notes", "")),
            )
            self._register_groups(c, list(data.get("groups", [])))
        return cur.lastrowid

    def update_host(self, host_id: int, data: dict) -> bool:
        with self.tx() as c:
            cur = c.execute(
                "UPDATE hosts SET name = ?, address = ?, ssh_user = ?, ssh_port = ?, groups = ?, notes = ? WHERE id = ?",
                (data["name"], data["address"], data["ssh_user"], data["ssh_port"],
                 join_groups(data.get("groups", [])), data.get("notes", ""), host_id),
            )
            if cur.rowcount:
                self._register_groups(c, list(data.get("groups", [])))
        return cur.rowcount > 0

    def bulk_update_groups(self, host_ids: list[int], add: list[str], remove: list[str]) -> int:
        """Add/remove groups on many hosts in one transaction. Unknown ids -> KeyError, nothing changed.

        Returns how many hosts actually changed.
        """
        with self.tx() as c:
            marks = ",".join("?" * len(host_ids))
            rows = {r["id"]: r["groups"] for r in c.execute(
                f"SELECT id, groups FROM hosts WHERE id IN ({marks})", host_ids)}
            missing = [i for i in host_ids if i not in rows]
            if missing:
                raise KeyError(missing)
            self._register_groups(c, list(add))
            changed = 0
            for host_id, current in rows.items():
                groups = join_groups([g for g in split_groups(current) if g not in remove] + list(add))
                if groups != current:
                    c.execute("UPDATE hosts SET groups = ? WHERE id = ?", (groups, host_id))
                    changed += 1
        return changed

    # ---------------------------------------------------------------- groups
    def group_names(self) -> set[str]:
        return {r["name"] for r in self.all("SELECT name FROM host_groups")}

    def schedules_by_group(self) -> dict[str, list[dict]]:
        """{group: [{id, name}]} of the schedules that target each group."""
        out: dict[str, list[dict]] = {}
        for s in self.list_schedules():
            for g in s["params"].get("groups") or []:
                out.setdefault(g, []).append({"id": s["id"], "name": s["name"]})
        return out

    def list_groups(self) -> list[dict]:
        """Registered groups with host_count and the schedules that target them."""
        counts: dict[str, int] = {}
        for row in self.all("SELECT groups FROM hosts"):
            for g in split_groups(row["groups"]):
                counts[g] = counts.get(g, 0) + 1
        schedules = self.schedules_by_group()
        rows = self.all("SELECT id, name, description, created_at FROM host_groups ORDER BY name")
        for r in rows:
            r["host_count"] = counts.get(r["name"], 0)
            r["schedules"] = schedules.get(r["name"], [])
        return rows

    def get_group(self, group_id: int) -> dict | None:
        return next((g for g in self.list_groups() if g["id"] == group_id), None)

    def create_group(self, name: str, description: str = "") -> int:
        """Raises sqlite3.IntegrityError when the name exists."""
        cur = self.execute("INSERT INTO host_groups (name, description, created_at) VALUES (?, ?, ?)",
                           (name, description, utcnow()))
        return cur.lastrowid

    def rename_group(self, group_id: int, name: str, description: str) -> bool:
        """Rename/describe a group; hosts and schedules follow the new name (job history keeps the old one).

        Raises sqlite3.IntegrityError when the new name is taken.
        """
        with self.tx() as c:
            row = c.execute("SELECT name FROM host_groups WHERE id = ?", (group_id,)).fetchone()
            if row is None:
                return False
            old = row["name"]
            c.execute("UPDATE host_groups SET name = ?, description = ? WHERE id = ?", (name, description, group_id))
            if name != old:
                for h in c.execute("SELECT id, groups FROM hosts").fetchall():
                    groups = split_groups(h["groups"])
                    if old in groups:
                        c.execute("UPDATE hosts SET groups = ? WHERE id = ?",
                                  (join_groups([name if g == old else g for g in groups]), h["id"]))
                for s in c.execute("SELECT id, params_json FROM schedules").fetchall():
                    params = _loads(s["params_json"], {})
                    if old in (params.get("groups") or []):
                        params["groups"] = [name if g == old else g for g in params["groups"]]
                        c.execute("UPDATE schedules SET params_json = ? WHERE id = ?", (json.dumps(params), s["id"]))
        return True

    def delete_group(self, group_id: int) -> dict | None:
        """Delete a group and remove it from every host. Returns {name, hosts: number of hosts changed}."""
        with self.tx() as c:
            row = c.execute("SELECT name FROM host_groups WHERE id = ?", (group_id,)).fetchone()
            if row is None:
                return None
            name, changed = row["name"], 0
            for h in c.execute("SELECT id, groups FROM hosts").fetchall():
                groups = split_groups(h["groups"])
                if name in groups:
                    c.execute("UPDATE hosts SET groups = ? WHERE id = ?",
                              (join_groups([g for g in groups if g != name]), h["id"]))
                    changed += 1
            c.execute("DELETE FROM host_groups WHERE id = ?", (group_id,))
        return {"name": name, "hosts": changed}

    def delete_host(self, host_id: int) -> bool:
        return self.execute("DELETE FROM hosts WHERE id = ?", (host_id,)).rowcount > 0

    def resolve_targets(self, host_ids: list[int], groups: list[str], all_hosts: bool) -> list[dict]:
        wanted_ids, wanted_groups = set(host_ids), set(groups)
        return [
            h for h in self.list_hosts()
            if all_hosts or h["id"] in wanted_ids or wanted_groups.intersection(h["groups"])
        ]

    def list_updates(self, host_id: int) -> list[dict]:
        rows = self.all(
            "SELECT name, current_version, new_version, repo, is_security FROM pending_updates "
            "WHERE host_id = ? ORDER BY is_security DESC, name",
            (host_id,),
        )
        for r in rows:
            r["is_security"] = bool(r["is_security"])
        return rows

    def apply_host_result(self, host_id: int, result: dict) -> bool:
        """Store a scan/patch report: host facts + pending_updates replaced atomically."""
        now = utcnow()
        with self.tx() as c:
            if not c.execute("SELECT 1 FROM hosts WHERE id = ?", (host_id,)).fetchone():
                return False
            c.execute(
                "UPDATE hosts SET os = COALESCE(?, os), kernel = COALESCE(?, kernel), "
                "pkg_mgr = COALESCE(?, pkg_mgr), reboot_required = ?, last_scan_at = ?, "
                "last_seen_ok = ?, last_contact_at = ?, last_contact_ok = 1, last_error = NULL WHERE id = ?",
                (result.get("os"), result.get("kernel"), result.get("pkg_mgr"),
                 int(bool(result.get("reboot_required"))), now, now, now, host_id),
            )
            c.execute("DELETE FROM pending_updates WHERE host_id = ?", (host_id,))
            c.executemany(
                "INSERT INTO pending_updates (host_id, name, current_version, new_version, repo, is_security, "
                "base_name) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(host_id, u["name"], u.get("current_version"), u.get("new_version"), u.get("repo"),
                  int(bool(u.get("is_security"))), base_package_name(u["name"])) for u in result.get("updates", [])],
            )
        return True

    # ------------------------------------------------------- package inventory
    def replace_installed_packages(self, host_id: int, rows: list[dict]) -> int:
        """Replace a host's installed-package inventory atomically; sets last_pkg_sync_at."""
        with self.tx() as c:
            if not c.execute("SELECT 1 FROM hosts WHERE id = ?", (host_id,)).fetchone():
                return 0
            c.execute("DELETE FROM installed_packages WHERE host_id = ?", (host_id,))
            c.executemany("INSERT INTO installed_packages (host_id, name, version, arch) VALUES (?, ?, ?, ?)",
                          [(host_id, r["name"], r["version"], r.get("arch") or "") for r in rows])
            c.execute("UPDATE hosts SET last_pkg_sync_at = ? WHERE id = ?", (utcnow(), host_id))
        return len(rows)

    def hosts_without_inventory(self) -> list[dict]:
        """Hosts without a package inventory; ``last_scan_at`` tells "never scanned" (null) from "scanned
        before 2.2" apart."""
        return self.all("SELECT id, name, last_scan_at FROM hosts WHERE last_pkg_sync_at IS NULL ORDER BY name")

    def search_packages(self, pattern: str, scope: str, limit: int, offset: int,
                        exact: str | None = None) -> tuple[list[dict], int]:
        """Packages whose (base) name matches the LIKE pattern, aggregated over hosts with SQL.

        scope: all (installed or pending) | installed | pending | security (a pending update flagged
        security on at least one host; the per-row counts are not narrowed). Returns (page, total).
        """
        inst = "SELECT DISTINCT name FROM installed_packages WHERE name LIKE ? ESCAPE '\\'"
        pend = "SELECT DISTINCT base_name AS name FROM pending_updates WHERE base_name LIKE ? ESCAPE '\\'"
        if scope == "installed":
            names_sql, params = inst, [pattern]
        elif scope == "pending":
            names_sql, params = pend, [pattern]
        elif scope == "security":
            names_sql, params = f"{pend} AND is_security = 1", [pattern]
        else:
            names_sql, params = f"{inst} UNION {pend}", [pattern, pattern]
        total = self.one(f"SELECT COUNT(*) AS n FROM ({names_sql})", params)["n"]
        rows = self.all(
            "SELECT n.name, "
            "(SELECT COUNT(DISTINCT i.host_id) FROM installed_packages i WHERE i.name = n.name) AS installed_hosts, "
            "(SELECT COUNT(DISTINCT i.version) FROM installed_packages i WHERE i.name = n.name) AS version_count, "
            "(SELECT COUNT(DISTINCT p.host_id) FROM pending_updates p WHERE p.base_name = n.name) AS pending_hosts, "
            "(SELECT COUNT(DISTINCT p.host_id) FROM pending_updates p WHERE p.base_name = n.name "
            " AND p.is_security = 1) AS security_hosts "
            f"FROM ({names_sql}) n "
            "ORDER BY CASE WHEN lower(n.name) = lower(?) THEN 0 ELSE 1 END, n.name LIMIT ? OFFSET ?",
            params + [exact or "", limit, offset],
        )
        return rows, total

    def package_version_counts(self, names: list[str]) -> tuple[list[dict], list[dict]]:
        """(installed [{name, version, hosts}], pending new versions [{name, version, hosts}]) via GROUP BY."""
        if not names:
            return [], []
        marks = ",".join("?" * len(names))
        installed = self.all(
            f"SELECT name, version, COUNT(DISTINCT host_id) AS hosts FROM installed_packages "
            f"WHERE name IN ({marks}) GROUP BY name, version", names)
        pending = self.all(
            f"SELECT base_name AS name, new_version AS version, COUNT(DISTINCT host_id) AS hosts FROM pending_updates "
            f"WHERE base_name IN ({marks}) AND new_version IS NOT NULL GROUP BY base_name, new_version", names)
        return installed, pending

    def pending_release_rows(self, names: list[str]) -> list[dict]:
        """One row per pending update of these base names with the host's OS and package manager
        (newest pending version per OS release, review B-3)."""
        if not names:
            return []
        marks = ",".join("?" * len(names))
        return self.all(
            "SELECT p.base_name AS name, p.new_version AS version, p.host_id, h.os, h.pkg_mgr "
            f"FROM pending_updates p JOIN hosts h ON h.id = p.host_id WHERE p.base_name IN ({marks}) "
            "AND p.new_version IS NOT NULL", names)

    def package_rows(self, name: str) -> tuple[list[dict], list[dict]]:
        """All installed rows and pending rows of one base package name."""
        installed = self.all("SELECT host_id, version, arch FROM installed_packages WHERE name = ? ORDER BY arch",
                             (name,))
        pending = self.all(
            "SELECT host_id, name AS full_name, current_version, new_version, repo, is_security FROM pending_updates "
            "WHERE base_name = ? ORDER BY name", (name,))
        return installed, pending

    def host_packages(self, host_id: int, pattern: str | None, limit: int, offset: int) -> tuple[list[dict], int]:
        """A host's installed packages (optionally filtered) with its pending update for each, if any."""
        where, params = "i.host_id = ?", [host_id]
        if pattern:
            where += " AND i.name LIKE ? ESCAPE '\\'"
            params.append(pattern)
        total = self.one(f"SELECT COUNT(*) AS n FROM installed_packages i WHERE {where}", params)["n"]
        rows = self.all(
            "SELECT i.name, i.version, i.arch, "
            "(SELECT p.new_version FROM pending_updates p WHERE p.host_id = i.host_id AND p.base_name = i.name "
            " ORDER BY p.is_security DESC LIMIT 1) AS new_version, "
            "(SELECT MAX(p.is_security) FROM pending_updates p WHERE p.host_id = i.host_id AND p.base_name = i.name) "
            " AS is_security "
            f"FROM installed_packages i WHERE {where} ORDER BY i.name, i.arch LIMIT ? OFFSET ?",
            params + [limit, offset])
        for r in rows:
            r["is_security"] = bool(r["is_security"])
        return rows, total

    # ------------------------------------------------------- package history (2.6 #12)
    def package_job_rows(self, name: str, host_id: int | None = None) -> list[dict]:
        """job_hosts rows of patch/rollback jobs whose changed_pkgs mention ``name`` (substring
        prefilter: the exact match on the base name is done in Python, packages.package_history)."""
        where, params = "", [name]
        if host_id is not None:
            where, params = " AND jh.host_id = ?", [name, host_id]
        return self.all(
            "SELECT jh.host_id, jh.host_name, jh.status AS host_status, jh.changed_pkgs_json, j.id AS job_id, "
            "j.kind, j.name AS job_name, j.params_json, COALESCE(j.finished_at, j.started_at, j.created_at) AS at "
            "FROM job_hosts jh JOIN jobs j ON j.id = jh.job_id WHERE j.kind IN ('patch', 'rollback') "
            "AND jh.status IN ('ok', 'changed', 'failed') AND instr(jh.changed_pkgs_json, ?) > 0" + where
            + " ORDER BY j.id DESC", params)

    def package_checkpoint_rows(self, name: str, host_id: int | None = None) -> list[dict]:
        """Checkpoints whose manifest mentions ``name`` (substring prefilter)."""
        where, params = "", [name]
        if host_id is not None:
            where, params = " AND host_id = ?", [name, host_id]
        return self.all("SELECT id, job_id, host_id, host_name, created_at, manifest FROM checkpoints "
                        "WHERE instr(manifest, ?) > 0" + where + " ORDER BY id DESC", params)

    def host_package_state(self, host_id: int, name: str) -> tuple[list[dict], list[dict]]:
        """(installed [{version, arch}], pending [{name, current_version, new_version, repo, is_security}])."""
        installed = self.all("SELECT version, arch FROM installed_packages WHERE host_id = ? AND name = ? "
                             "ORDER BY arch", (host_id, name))
        pending = self.all("SELECT name, current_version, new_version, repo, is_security FROM pending_updates "
                           "WHERE host_id = ? AND base_name = ? ORDER BY name", (host_id, name))
        for r in pending:
            r["is_security"] = bool(r["is_security"])
        return installed, pending

    def apply_host_facts(self, host_id: int, result: dict) -> bool:
        """Store a reboot report: OS/kernel/reboot-required only (pending updates are kept)."""
        now = utcnow()
        cur = self.execute(
            "UPDATE hosts SET os = COALESCE(?, os), kernel = COALESCE(?, kernel), "
            "pkg_mgr = COALESCE(?, pkg_mgr), reboot_required = ?, last_seen_ok = ?, last_contact_at = ?, "
            "last_contact_ok = 1, last_error = NULL WHERE id = ?",
            (result.get("os"), result.get("kernel"), result.get("pkg_mgr"),
             int(bool(result.get("reboot_required"))), now, now, host_id),
        )
        return cur.rowcount > 0

    def touch_host_contact(self, host_id: int, ok: bool, error: str | None = None) -> None:
        now = utcnow()
        if ok:
            self.execute(
                "UPDATE hosts SET last_contact_at = ?, last_contact_ok = 1, last_seen_ok = ?, last_error = NULL "
                "WHERE id = ?",
                (now, now, host_id),
            )
        else:
            self.execute(
                "UPDATE hosts SET last_contact_at = ?, last_contact_ok = 0, last_error = ? WHERE id = ?",
                (now, (error or "")[:2000], host_id),
            )

    # ------------------------------------------------------------------ jobs
    @staticmethod
    def _job_out(row: dict) -> dict:
        row["params"] = _loads(row.pop("params_json", None), {})
        row["summary"] = _loads(row.pop("summary_json", None), {})
        if "cleanup_pending" in row:
            row["cleanup_pending"] = bool(row["cleanup_pending"])
        return row

    @staticmethod
    def _job_host_out(row: dict) -> dict:
        row["changed_pkgs"] = _loads(row.pop("changed_pkgs_json", None), [])
        row["result"] = _loads(row.pop("result_json", None), {})
        row["recap"] = _loads(row.pop("recap_json", None), {})
        row["plan"] = _loads(row.pop("plan_json", None), [])
        return row

    def create_job(self, kind: str, params: dict, hosts: list[dict], trigger: str = "manual",
                   source_job_id: int | None = None, plans: dict[int, list] | None = None,
                   name: str | None = None) -> int:
        """Queue a job. ``plans`` = per-host rollback plan keyed by host id (rollback jobs).

        ``name`` = cleaned user-given name; empty -> generated from kind/options/targets/trigger.
        """
        plans = plans or {}
        name = name or auto_job_name(kind, params, hosts, trigger, source_job_id)
        with self.tx() as c:
            cur = c.execute(
                "INSERT INTO jobs (kind, params_json, status, trigger, created_at, source_job_id, name) "
                "VALUES (?, ?, 'queued', ?, ?, ?, ?)",
                (kind, json.dumps(params), trigger, utcnow(), source_job_id, name),
            )
            job_id = cur.lastrowid
            c.executemany(
                "INSERT INTO job_hosts (job_id, host_id, host_name, plan_json) VALUES (?, ?, ?, ?)",
                [(job_id, h["id"], h["name"], json.dumps(plans.get(h["id"], []))) for h in hosts],
            )
        return job_id

    _JOBS_SQL = (
        "SELECT j.*, "
        "(SELECT COUNT(*) FROM job_hosts jh WHERE jh.job_id = j.id) AS host_count, "
        "(SELECT COUNT(*) FROM job_hosts jh WHERE jh.job_id = j.id AND jh.status = 'failed') AS failed_count "
        "FROM jobs j"
    )

    def get_job(self, job_id: int) -> dict | None:
        row = self.one(self._JOBS_SQL + " WHERE j.id = ?", (job_id,))
        return self._job_out(row) if row else None

    def list_jobs(self, limit: int = 50, offset: int = 0, kind: str | None = None,
                  status: str | None = None, host_id: int | None = None, q: str | None = None) -> list[dict]:
        """Newest first. ``q`` matches the name (case-insensitive substring) or the id ("12" / "#12")."""
        where, params = self._jobs_filter(kind, status, host_id, q)
        sql = self._JOBS_SQL + (" WHERE " + " AND ".join(where) if where else "")
        sql += " ORDER BY j.id DESC LIMIT ? OFFSET ?"
        return [self._job_out(r) for r in self.all(sql, params + [limit, offset])]

    def count_jobs_filtered(self, kind: str | None = None, status: str | None = None,
                            host_id: int | None = None, q: str | None = None) -> int:
        """Number of jobs ``list_jobs`` would page through with the same filters (Jobs pager total)."""
        where, params = self._jobs_filter(kind, status, host_id, q)
        sql = "SELECT COUNT(*) AS n FROM jobs j" + (" WHERE " + " AND ".join(where) if where else "")
        return self.one(sql, params)["n"]

    @staticmethod
    def _jobs_filter(kind: str | None, status: str | None, host_id: int | None,
                     q: str | None) -> tuple[list[str], list]:
        where, params = [], []
        q = (q or "").strip()
        if q:
            like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            number = q.lstrip("#")
            if number.isdigit():
                where.append("(j.id = ? OR j.name LIKE ? ESCAPE '\\')")
                params += [int(number), like]
            else:
                where.append("j.name LIKE ? ESCAPE '\\'")
                params.append(like)
        if kind:
            where.append("j.kind = ?")
            params.append(kind)
        if status:
            where.append("j.status = ?")
            params.append(status)
        if host_id is not None:
            where.append("j.id IN (SELECT job_id FROM job_hosts WHERE host_id = ?)")
            params.append(host_id)
        return where, params

    def jobs_since(self, since: str) -> list[dict]:
        return self.all("SELECT id, kind, status, created_at FROM jobs WHERE created_at >= ?", (since,))

    def count_jobs(self, statuses: tuple[str, ...]) -> int:
        marks = ",".join("?" * len(statuses))
        return self.one(f"SELECT COUNT(*) AS n FROM jobs WHERE status IN ({marks})", statuses)["n"]

    def job_hosts(self, job_id: int) -> list[dict]:
        rows = self.all("SELECT * FROM job_hosts WHERE job_id = ? ORDER BY host_name", (job_id,))
        return [self._job_host_out(r) for r in rows]

    def job_statuses(self, job_ids: list[int]) -> dict[int, str]:
        """{job id: status} (dispatcher, review F-23: one query for every waiting job)."""
        out: dict[int, str] = {}
        for i in range(0, len(job_ids), 500):
            chunk = job_ids[i:i + 500]
            marks = ",".join("?" * len(chunk))
            for r in self.all(f"SELECT id, status FROM jobs WHERE id IN ({marks})", chunk):
                out[r["id"]] = r["status"]
        return out

    def job_host_ids(self, job_id: int) -> dict[int, str]:
        """{host id: host name} of a job's rows whose host still exists (per-host exclusivity, F-03)."""
        rows = self.all("SELECT host_id, host_name FROM job_hosts WHERE job_id = ? AND host_id IS NOT NULL",
                        (job_id,))
        return {r["host_id"]: r["host_name"] for r in rows}

    def job_inventory_hosts(self, job_id: int) -> list[dict]:
        """Current connection data for the hosts of a job (hosts deleted meanwhile are skipped)."""
        return self.all(
            "SELECT h.id, h.name, h.address, h.ssh_user, h.ssh_port FROM job_hosts jh "
            "JOIN hosts h ON h.id = jh.host_id WHERE jh.job_id = ? ORDER BY h.name",
            (job_id,),
        )

    _JOB_HOST_FIELDS = {"status", "error", "changed_pkgs", "result", "recap"}

    def update_job_host(self, job_id: int, host_name: str, **fields: Any) -> None:
        sets, params = [], []
        for key, value in fields.items():
            if key not in self._JOB_HOST_FIELDS:
                raise KeyError(key)
            if key in ("changed_pkgs", "result", "recap"):
                sets.append(f"{key}_json = ?")
                params.append(json.dumps(value))
            else:
                sets.append(f"{key} = ?")
                params.append(value)
        if sets:
            self.execute(
                f"UPDATE job_hosts SET {', '.join(sets)} WHERE job_id = ? AND host_name = ?",
                params + [job_id, host_name],
            )

    def prepare_job_hosts(self, job_id: int) -> tuple[list[str], list[tuple[str, str]]]:
        """At job start: rows whose host is gone fail ("host was deleted"); the others take the
        host's CURRENT name, which is also the inventory name (a host renamed while the job was
        queued). Matched by host id, never by name. Returns (deleted names, [(old, new)])."""
        with self.tx() as c:
            rows = c.execute(
                "SELECT jh.id, jh.host_name, h.name AS current FROM job_hosts jh "
                "LEFT JOIN hosts h ON h.id = jh.host_id WHERE jh.job_id = ?", (job_id,)).fetchall()
            gone = [r for r in rows if r["current"] is None]
            c.executemany("UPDATE job_hosts SET status = 'failed', error = 'host was deleted' WHERE id = ?",
                          [(r["id"],) for r in gone])
            renamed = [r for r in rows if r["current"] is not None and r["current"] != r["host_name"]]
            # two steps: two hosts swapping names must not trip UNIQUE (job_id, host_name)
            c.executemany("UPDATE job_hosts SET host_name = ? WHERE id = ?",
                          [(f"\x00renaming-{r['id']}", r["id"]) for r in renamed])
            c.executemany("UPDATE job_hosts SET host_name = ? WHERE id = ?", [(r["current"], r["id"]) for r in renamed])
        return [r["host_name"] for r in gone], [(r["host_name"], r["current"]) for r in renamed]

    def mark_job_running(self, job_id: int) -> bool:
        """queued -> running. Also sets cleanup_pending: the playbook is about to create its helper
        directories on the hosts (/var/lib/ansipatch/jobs/<job>[-apt])."""
        cur = self.execute(
            "UPDATE jobs SET status = 'running', started_at = ?, cleanup_pending = 1 "
            "WHERE id = ? AND status = 'queued'",
            (utcnow(), job_id),
        )
        return cur.rowcount > 0

    def set_cleanup_pending(self, job_id: int, pending: bool) -> None:
        self.execute("UPDATE jobs SET cleanup_pending = ? WHERE id = ?", (1 if pending else 0, job_id))

    def update_job_summary(self, job_id: int, **fields: Any) -> None:
        """Merge fields into a job's summary (e.g. rescan_job_id, set after the job finished)."""
        with self.tx() as c:
            row = c.execute("SELECT summary_json FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                return
            summary = _loads(row["summary_json"], {})
            summary.update(fields)
            c.execute("UPDATE jobs SET summary_json = ? WHERE id = ?", (json.dumps(summary), job_id))

    def finish_job(self, job_id: int, status: str, summary: dict) -> None:
        self.execute(
            "UPDATE jobs SET status = ?, finished_at = ?, summary_json = ? WHERE id = ?",
            (status, utcnow(), json.dumps(summary), job_id),
        )

    def cancel_queued_job(self, job_id: int) -> bool:
        with self.tx() as c:
            cur = c.execute(
                "UPDATE jobs SET status = 'canceled', finished_at = ?, summary_json = ? "
                "WHERE id = ? AND status = 'queued'",
                (utcnow(), json.dumps({"error": "canceled before start"}), job_id),
            )
            if cur.rowcount == 0:
                return False
            c.execute(
                "UPDATE job_hosts SET status = 'canceled', error = 'job canceled' WHERE job_id = ?", (job_id,)
            )
        return True

    def recover_jobs(self) -> tuple[list[int], list[int]]:
        """On startup: jobs left 'running' by a dead process fail.

        Returns (queued job ids to re-queue, finished job ids whose helper directories may still be
        on the hosts - cleanup_pending, including the jobs just marked interrupted)."""
        with self.tx() as c:
            interrupted = [dict(r) for r in c.execute("SELECT id, kind, params_json FROM jobs WHERE status = 'running'")]
            for row in interrupted:
                job_id = row["id"]
                summary: dict[str, Any] = {"error": "interrupted: AnsiPatch was restarted while the job ran"}
                if row["kind"] in ("patch", "rollback") and not _loads(row["params_json"], {}).get("dry_run"):
                    # review F-14: hosts that were running may have changed packages -> rescan after cleanup
                    running = [r[0] for r in c.execute(
                        "SELECT host_id FROM job_hosts WHERE job_id = ? AND status = 'running' AND host_id IS NOT NULL",
                        (job_id,))]
                    if running:
                        summary["rescan_hosts"] = running
                c.execute(
                    "UPDATE jobs SET status = 'failed', finished_at = ?, summary_json = ? WHERE id = ?",
                    (utcnow(), json.dumps(summary), job_id),
                )
                c.execute(
                    "UPDATE job_hosts SET status = 'failed', error = 'interrupted by server restart' "
                    "WHERE job_id = ? AND status IN ('pending', 'running')",
                    (job_id,),
                )
            queued = [r[0] for r in c.execute("SELECT id FROM jobs WHERE status = 'queued' ORDER BY id")]
            cleanup = [r[0] for r in c.execute(
                "SELECT id FROM jobs WHERE cleanup_pending = 1 AND status NOT IN ('queued', 'running') ORDER BY id")]
            return queued, cleanup

    # Retention must never delete what something still uses (review F-07). Jobs/checkpoints that are:
    #   _ACTIVE_SOURCES       the source of a queued/running job (rollback, /etc compare/restore)
    #   _SCHEDULED_SOURCES    the source of an enabled schedule (a scheduled rollback)
    #   _ACTIVE_CHECKPOINTS   checkpoint ids in params.checkpoint_id of a queued/running job (/etc jobs)
    _ACTIVE_SOURCES = ("SELECT source_job_id FROM jobs WHERE status IN ('queued', 'running') "
                       "AND source_job_id IS NOT NULL")
    _SCHEDULED_SOURCES = "SELECT source_job_id FROM schedules WHERE enabled = 1 AND source_job_id IS NOT NULL"
    _ACTIVE_CHECKPOINTS = ("SELECT json_extract(params_json, '$.checkpoint_id') FROM jobs "
                           "WHERE status IN ('queued', 'running') "
                           "AND json_extract(params_json, '$.checkpoint_id') IS NOT NULL")

    def purge_jobs(self, older_than_days: int, checkpoint_retention_days: int | None = None) -> list[int]:
        """Delete jobs finished before the retention, except the ones still needed: cleanup pending
        (helper directories may still be on the hosts), source of an active job or of an enabled
        schedule, owner of a checkpoint younger than ``checkpoint_retention_days`` (deleting the job
        would cascade to it) or of a checkpoint an active job refers to."""
        if checkpoint_retention_days is None:
            checkpoint_retention_days = int(self.get_settings()["checkpoint_retention_days"])
        now = datetime.now(timezone.utc)
        cutoff = iso(now - timedelta(days=older_than_days))
        cp_cutoff = iso(now - timedelta(days=checkpoint_retention_days))
        with self.tx() as c:
            ids = [r[0] for r in c.execute(
                "SELECT j.id FROM jobs j WHERE j.finished_at IS NOT NULL AND j.finished_at < ? "
                "AND j.cleanup_pending = 0 "
                f"AND j.id NOT IN ({self._ACTIVE_SOURCES}) AND j.id NOT IN ({self._SCHEDULED_SOURCES}) "
                "AND NOT EXISTS (SELECT 1 FROM checkpoints c WHERE c.job_id = j.id AND (c.created_at >= ? "
                f"OR c.id IN ({self._ACTIVE_CHECKPOINTS})))",
                (cutoff, cp_cutoff))]
            c.executemany("DELETE FROM jobs WHERE id = ?", [(i,) for i in ids])
        return ids

    def list_rollbacks(self, source_job_id: int) -> list[dict]:
        rows = self.all(self._JOBS_SQL + " WHERE j.source_job_id = ? ORDER BY j.id DESC", (source_job_id,))
        return [self._job_out(r) for r in rows]

    def host_active_jobs(self, host_id: int) -> list[dict]:
        """Queued/running jobs that include the host."""
        return self.all(
            "SELECT j.id, j.kind, j.status FROM jobs j JOIN job_hosts jh ON jh.job_id = j.id "
            "WHERE jh.host_id = ? AND j.status IN ('queued', 'running') ORDER BY j.id", (host_id,))

    def host_jobs_after(self, host_id: int, job_id: int) -> list[dict]:
        """Jobs newer than ``job_id`` that changed packages on the host, or are still queued/running on it."""
        return self.all(
            "SELECT j.id, j.kind, j.status, jh.status AS host_status FROM jobs j "
            "JOIN job_hosts jh ON jh.job_id = j.id WHERE jh.host_id = ? AND j.id > ? AND ("
            "(jh.status = 'changed' AND j.kind IN ('patch', 'rollback')) OR j.status IN ('queued', 'running')"
            ") ORDER BY j.id",
            (host_id, job_id),
        )

    # ----------------------------------------------------------- checkpoints
    _CHECKPOINT_LIGHT = (
        "id, job_id, host_id, host_name, created_at, ts_snapshot, pkg_mgr, os, codename, arch, pkg_count, "
        "kernels_json, running_kernel, etc_archive_path, etc_archive_size, fs_snapshot_json"
    )

    @staticmethod
    def _checkpoint_out(row: dict) -> dict:
        row["kernels"] = _loads(row.pop("kernels_json", None), [])
        if "install_times_json" in row:
            row["install_times"] = _loads(row.pop("install_times_json"), {})
        if "auto_pkgs_json" in row:
            row["auto_pkgs"] = _loads(row.pop("auto_pkgs_json"), [])
        row["has_etc_archive"] = bool(row.get("etc_archive_path"))
        if "fs_snapshot_json" in row:
            row["fs_snapshot"] = _loads(row.pop("fs_snapshot_json"), None)
        return row

    def save_checkpoint(self, job_id: int, host_id: int | None, host_name: str, data: dict) -> int:
        """Insert (or replace) the checkpoint of one host of a job. ``data`` comes from normalize_checkpoint."""
        with self.tx() as c:
            c.execute("DELETE FROM checkpoints WHERE job_id = ? AND host_name = ?", (job_id, host_name))
            cur = c.execute(
                "INSERT INTO checkpoints (job_id, host_id, host_name, created_at, ts_snapshot, pkg_mgr, os, codename, "
                "arch, pkg_count, manifest, install_times_json, auto_pkgs_json, kernels_json, running_kernel, "
                "etc_archive_path, etc_archive_size, fs_snapshot_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (job_id, host_id, host_name, utcnow(), data["ts_snapshot"], data.get("pkg_mgr"), data.get("os"),
                 data.get("codename"), data.get("arch"), int(data.get("pkg_count") or 0), data.get("manifest", ""),
                 json.dumps(data.get("install_times") or {}), json.dumps(data.get("auto_pkgs") or []),
                 json.dumps(data.get("kernels") or []), data.get("running_kernel"),
                 data.get("etc_archive_path"), data.get("etc_archive_size"),
                 json.dumps(data["fs_snapshot"]) if data.get("fs_snapshot") else None),
            )
        return cur.lastrowid

    # ------------------------------------------------------ filesystem snapshots (2.6 #6)
    # A host keeps ONE AnsiPatch snapshot: the one of its newest checkpoint that recorded a snapshot
    # name. fs_snapshot_json gets used_at/used_by_job (merged by a rollback) or removed_at/removed_by_job.
    _FS_LIVE = ("json_extract(fs_snapshot_json, '$.name') IS NOT NULL "
                "AND json_extract(fs_snapshot_json, '$.used_at') IS NULL "
                "AND json_extract(fs_snapshot_json, '$.removed_at') IS NULL")

    def latest_fs_checkpoint(self, host_id: int) -> dict | None:
        """The checkpoint holding the host's current snapshot (newest with a snapshot name, not used/removed)."""
        newest = self.one(f"SELECT {self._CHECKPOINT_LIGHT} FROM checkpoints WHERE host_id = ? AND "
                          "json_extract(fs_snapshot_json, '$.name') IS NOT NULL ORDER BY id DESC LIMIT 1", (host_id,))
        if newest is None:
            return None
        cp = self._checkpoint_out(newest)
        fs = cp.get("fs_snapshot") or {}
        return None if fs.get("used_at") or fs.get("removed_at") else cp

    def fs_snapshot_keep(self, host_ids: list[int]) -> dict[int, list[int]]:
        """{host id: [job id]} of the snapshots the server still counts on (scan.yml prune keeps them)."""
        out: dict[int, list[int]] = {h: [] for h in host_ids}
        for host_id in host_ids:
            cp = self.latest_fs_checkpoint(host_id)
            if cp:
                out[host_id].append(cp["job_id"])
        return out

    def update_fs_snapshot(self, checkpoint_id: int, **fields: Any) -> None:
        """Merge fields (used_at, used_by_job, removed_at, removed_by_job) into fs_snapshot_json."""
        with self.tx() as c:
            row = c.execute("SELECT fs_snapshot_json FROM checkpoints WHERE id = ?", (checkpoint_id,)).fetchone()
            fs = _loads(row["fs_snapshot_json"], None) if row else None
            if not isinstance(fs, dict):
                return
            fs.update(fields)
            c.execute("UPDATE checkpoints SET fs_snapshot_json = ? WHERE id = ?", (json.dumps(fs), checkpoint_id))

    def mark_fs_snapshots_removed(self, host_id: int, job_ids: list[int], by_job: int) -> int:
        """The host reported these jobs' snapshots removed (scan prune / Remove snapshot)."""
        if not job_ids:
            return 0
        marks = ",".join("?" * len(job_ids))
        rows = self.all(f"SELECT id FROM checkpoints WHERE host_id = ? AND job_id IN ({marks}) AND {self._FS_LIVE}",
                        [host_id, *job_ids])
        for r in rows:
            self.update_fs_snapshot(r["id"], removed_at=utcnow(), removed_by_job=by_job)
        return len(rows)

    def list_checkpoints(self, job_id: int) -> list[dict]:
        """Checkpoints of a job without the (large) manifest."""
        rows = self.all(f"SELECT {self._CHECKPOINT_LIGHT} FROM checkpoints WHERE job_id = ? ORDER BY host_name",
                        (job_id,))
        return [self._checkpoint_out(r) for r in rows]

    def job_checkpoints(self, job_id: int) -> dict[str, dict]:
        """Full checkpoints of a job keyed by host name."""
        rows = self.all("SELECT * FROM checkpoints WHERE job_id = ?", (job_id,))
        return {r["host_name"]: self._checkpoint_out(r) for r in rows}

    def get_checkpoint(self, checkpoint_id: int) -> dict | None:
        row = self.one(f"SELECT {self._CHECKPOINT_LIGHT} FROM checkpoints WHERE id = ?", (checkpoint_id,))
        return self._checkpoint_out(row) if row else None

    def purge_checkpoints(self, older_than_days: int) -> list[dict]:
        """Delete checkpoints older than the retention; returns the deleted rows (for archive cleanup).

        Kept: a checkpoint an active job refers to (params.checkpoint_id: /etc compare/restore), and the
        checkpoints of a patch job that is the source of an active job or of an enabled schedule (a
        queued or scheduled rollback reads them when it runs)."""
        cutoff = iso(datetime.now(timezone.utc) - timedelta(days=older_than_days))
        with self.tx() as c:
            rows = [dict(r) for r in c.execute(
                "SELECT id, job_id, host_name, etc_archive_path FROM checkpoints WHERE created_at < ? "
                f"AND id NOT IN ({self._ACTIVE_CHECKPOINTS}) AND job_id NOT IN ({self._ACTIVE_SOURCES}) "
                f"AND job_id NOT IN ({self._SCHEDULED_SOURCES})", (cutoff,))]
            c.executemany("DELETE FROM checkpoints WHERE id = ?", [(r["id"],) for r in rows])
        return rows

    # -------------------------------------------------------- snapshot hints
    def upsert_snapshot_hints(self, codename: str | None, arch: str | None, rows: list[tuple[str, str, str]],
                              source: str, seen_at: str | None = None) -> int:
        """Record (name, version, snapshot) hints of one codename/arch in one transaction.

        Precedence (also for repeated calls): verified > launchpad > install-time; between two
        verified hints the newer ``seen_at`` wins; install-time keeps the EARLIEST snapshot.
        """
        if source not in HINT_SOURCES:
            raise ValueError(f"unknown snapshot hint source {source!r}")
        if not codename or not arch or not rows:
            return 0
        seen = seen_at or utcnow()
        with self.tx() as c:
            c.executemany(_HINT_UPSERT, [(n, v, codename, arch, s, source, seen) for n, v, s in rows])
        return len(rows)

    def upsert_snapshot_hint(self, name: str, version: str, codename: str, arch: str, snapshot: str,
                             source: str, seen_at: str | None = None) -> None:
        self.upsert_snapshot_hints(codename, arch, [(name, version, snapshot)], source, seen_at)

    def snapshot_hints(self, codename: str | None, arch: str | None,
                       pairs: list[tuple[str, str]]) -> dict[tuple[str, str], dict]:
        """Stored hints for (name, version) pairs of one codename/arch -> {(name, version): row}."""
        wanted = set(pairs)
        if not codename or not arch or not wanted:
            return {}
        names = sorted({n for n, _ in wanted})
        out: dict[tuple[str, str], dict] = {}
        for i in range(0, len(names), 500):
            chunk = names[i:i + 500]
            rows = self.all(
                f"SELECT name, version, snapshot, source, seen_at FROM snapshot_hints WHERE codename = ? "
                f"AND arch = ? AND name IN ({','.join('?' * len(chunk))})", [codename, arch, *chunk])
            for r in rows:
                if (r["name"], r["version"]) in wanted:
                    out[(r["name"], r["version"])] = r
        return out

    def source_checkpoint_platform(self, source_job_id: int | None, host_id: int | None,
                                   host_name: str) -> tuple[str, str] | None:
        """(codename, arch) of a host's checkpoint in a patch job (matched by id, else by name)."""
        if source_job_id is None:
            return None
        row = self.one(
            "SELECT codename, arch FROM checkpoints WHERE job_id = ? AND (host_id = ? OR host_name = ?) "
            "AND codename IS NOT NULL AND arch IS NOT NULL "
            "ORDER BY CASE WHEN host_id = ? THEN 0 ELSE 1 END, id DESC LIMIT 1",
            (source_job_id, host_id, host_name, host_id))
        return (row["codename"], row["arch"]) if row else None

    def add_event(self, job_id: int, host: str | None, event_type: str, task: str | None,
                  stdout: str, ts: str | None = None) -> int:
        cur = self.execute(
            "INSERT INTO job_events (job_id, ts, host, event_type, task, stdout) VALUES (?, ?, ?, ?, ?, ?)",
            (job_id, ts or utcnow(), host, event_type, task, stdout),
        )
        return cur.lastrowid

    def list_events(self, job_id: int, after_id: int = 0, limit: int = 20000) -> list[dict]:
        return self.all(
            "SELECT id, ts, host, event_type, task, stdout FROM job_events WHERE job_id = ? AND id > ? "
            "ORDER BY id LIMIT ?",
            (job_id, after_id, limit),
        )

    # ------------------------------------------------------------- schedules
    @staticmethod
    def _schedule_out(row: dict) -> dict:
        row["params"] = _loads(row.pop("params_json", None), {})
        row["enabled"] = bool(row["enabled"])
        return row

    def list_schedules(self) -> list[dict]:
        return [self._schedule_out(r) for r in self.all("SELECT * FROM schedules ORDER BY name")]

    def get_schedule(self, schedule_id: int) -> dict | None:
        row = self.one("SELECT * FROM schedules WHERE id = ?", (schedule_id,))
        return self._schedule_out(row) if row else None

    def create_schedule(self, data: dict) -> int:
        """``data`` = models.ScheduleIn.row() (cron '' for a one-off schedule)."""
        cur = self.execute(
            "INSERT INTO schedules (name, cron, kind, params_json, enabled, once_at, source_job_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (data["name"], data["cron"], data["kind"], json.dumps(data["params"]), int(data["enabled"]),
             data.get("once_at"), data.get("source_job_id")),
        )
        return cur.lastrowid

    def update_schedule(self, schedule_id: int, data: dict) -> bool:
        """Replace a schedule's definition; the last error is cleared (last run/job are kept)."""
        cur = self.execute(
            "UPDATE schedules SET name = ?, cron = ?, kind = ?, params_json = ?, enabled = ?, once_at = ?, "
            "source_job_id = ?, last_error = NULL WHERE id = ?",
            (data["name"], data["cron"], data["kind"], json.dumps(data["params"]), int(data["enabled"]),
             data.get("once_at"), data.get("source_job_id"), schedule_id),
        )
        return cur.rowcount > 0

    def delete_schedule(self, schedule_id: int) -> bool:
        return self.execute("DELETE FROM schedules WHERE id = ?", (schedule_id,)).rowcount > 0

    def mark_schedule_run(self, schedule_id: int, job_id: int | None, error: str | None = None,
                          disable: bool = False) -> None:
        """Record a fire: the job it queued (None = none) and why not. ``disable`` = a one-off
        schedule, which never fires again."""
        self.execute(
            "UPDATE schedules SET last_run_at = ?, last_job_id = ?, last_error = ?, "
            "enabled = CASE WHEN ? THEN 0 ELSE enabled END WHERE id = ?",
            (utcnow(), job_id, (error or None) and error[:2000], int(disable), schedule_id),
        )

    def claim_once_schedule(self, schedule_id: int) -> bool:
        """Consume a one-off schedule before its job is queued (review F-15): True for exactly one
        caller (DateTrigger or "Run now"), and a crash after this point never runs it again."""
        cur = self.execute("UPDATE schedules SET enabled = 0 WHERE id = ? AND enabled = 1 AND once_at IS NOT NULL",
                           (schedule_id,))
        return cur.rowcount > 0

    def disable_schedule(self, schedule_id: int, error: str | None = None) -> None:
        self.execute("UPDATE schedules SET enabled = 0, last_error = ? WHERE id = ?",
                     ((error or None) and error[:2000], schedule_id))
