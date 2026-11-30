-- Schema v6 exactly as AnsiPatch 2.5.0 created it (sqlite_master dump); tests/test_schema_v7.py migrates it.
CREATE TABLE hosts (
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
CREATE TABLE pending_updates (
    id              INTEGER PRIMARY KEY,
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    name            TEXT NOT NULL,
    current_version TEXT,
    new_version     TEXT,
    repo            TEXT,
    is_security     INTEGER NOT NULL DEFAULT 0,
    base_name       TEXT              -- name without :arch / .arch, joins installed_packages.name
);
CREATE INDEX ix_pending_host ON pending_updates(host_id);
CREATE TABLE installed_packages (
    id      INTEGER PRIMARY KEY,
    host_id INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    name    TEXT NOT NULL,             -- base name; multi-arch copies are separate rows
    version TEXT NOT NULL,             -- "v1, v2" for rpm install-only packages (kernel)
    arch    TEXT NOT NULL DEFAULT '',
    UNIQUE (host_id, name, arch)
);
CREATE INDEX ix_installed_name ON installed_packages(name);
CREATE INDEX ix_installed_host ON installed_packages(host_id);
CREATE TABLE jobs (
    id            INTEGER PRIMARY KEY,
    kind          TEXT NOT NULL CHECK (kind IN ('scan', 'patch', 'rollback', 'reboot')),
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
);
CREATE INDEX ix_jobs_created ON jobs(created_at);
CREATE TABLE job_hosts (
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
);
CREATE INDEX ix_job_hosts_host ON job_hosts(host_id);
CREATE TABLE job_events (
    id         INTEGER PRIMARY KEY,
    job_id     INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    ts         TEXT NOT NULL,
    host       TEXT,
    event_type TEXT NOT NULL,
    task       TEXT,
    stdout     TEXT NOT NULL DEFAULT ''
);
CREATE INDEX ix_job_events_job ON job_events(job_id, id);
CREATE TABLE schedules (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    cron        TEXT NOT NULL,
    kind        TEXT NOT NULL CHECK (kind IN ('scan', 'patch')),
    params_json TEXT NOT NULL DEFAULT '{}',
    enabled     INTEGER NOT NULL DEFAULT 1,
    last_run_at TEXT,
    last_job_id INTEGER
);
CREATE TABLE settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE users (
    id            INTEGER PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    must_change   INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE sessions (
    token_hash TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE TABLE checkpoints (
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
    UNIQUE (job_id, host_name)
);
CREATE INDEX ix_checkpoints_created ON checkpoints(created_at);
CREATE TABLE host_groups (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL
);
CREATE TABLE snapshot_hints (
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
CREATE INDEX ix_jobs_source ON jobs(source_job_id);
CREATE INDEX ix_pending_base ON pending_updates(base_name);
