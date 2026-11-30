"""Pydantic request schemas."""
from __future__ import annotations

import re
import shlex
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationError, field_validator, model_validator

from .db import FORM_JOB_KINDS, JOB_KINDS, JOB_STATUSES, SCHEDULE_KINDS
from .jobnames import clean_name

# Literal types built from the tuples in db.py (the single source of the valid values, review F-36)
JobKind = Literal[JOB_KINDS]
FormJobKind = Literal[FORM_JOB_KINDS]
ScheduleKind = Literal[SCHEDULE_KINDS]
JobStatus = Literal[JOB_STATUSES]

HOST_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")
GROUP_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,62}$")
ADDRESS_RE = re.compile(r"^[A-Za-z0-9.:_\[\]%-]{1,253}$")
SSH_USER_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,31}$")
# apt names (incl. :arch) and dnf names (incl. .arch); no globs or spaces.
PACKAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+_:~-]{0,199}$")
# settings.ssh_common_args (review F-30): only "-o Key=Value" with these keys. ProxyCommand,
# LocalCommand, PermitLocalCommand, KnownHostsCommand... would run commands on the AnsiPatch server.
SSH_OPTION_KEYS = (
    "StrictHostKeyChecking", "UserKnownHostsFile", "ConnectTimeout", "ConnectionAttempts", "ServerAliveInterval",
    "ServerAliveCountMax", "ProxyJump", "Port", "IdentitiesOnly", "PreferredAuthentications",
    "PubkeyAcceptedAlgorithms", "HostKeyAlgorithms", "KexAlgorithms", "Ciphers", "MACs", "LogLevel",
    "ControlMaster", "ControlPath", "ControlPersist",
)
_SSH_KEYS = {k.lower(): k for k in SSH_OPTION_KEYS}


def check_ssh_common_args(value: str) -> str:
    """Validate ssh_common_args: tokens ``-o Key=Value`` / ``-oKey=Value`` with Key in SSH_OPTION_KEYS
    (case-insensitive, as ssh). Raises ValueError naming the offending token."""
    try:
        tokens = shlex.split(value)
    except ValueError as exc:
        raise ValueError(f"ssh options cannot be parsed: {exc}")
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token == "-o":
            if i + 1 >= len(tokens):
                raise ValueError("'-o' needs a Key=Value after it")
            option, shown = tokens[i + 1], f"-o {tokens[i + 1]}"
            i += 2
        elif token.startswith("-o") and len(token) > 2:
            option, shown = token[2:], token
            i += 1
        else:
            raise ValueError(f"{token!r} is not allowed: only -o Key=Value options")
        key, sep, val = option.partition("=")
        if not sep or not val.strip():
            raise ValueError(f"{shown!r}: give the option as Key=Value")
        if key.strip().lower() not in _SSH_KEYS:
            raise ValueError(f"{shown!r} is not allowed: ssh option {key.strip()!r} is not in the allowed list "
                             f"({', '.join(SSH_OPTION_KEYS)})")
    return value.strip()


def clean_groups(groups: list[str]) -> list[str]:
    """Validated, de-duplicated group names, lower-cased (2.6: "Lab" and "lab" are one group)."""
    out = []
    for g in groups:
        g = g.strip().lower()
        if not g:
            continue
        if not GROUP_RE.match(g):
            raise ValueError(f"invalid group name {g!r} (letters, digits, _ . - only)")
        if g not in out:
            out.append(g)
    return out


class LoginIn(BaseModel):
    username: str = Field(max_length=100)
    password: str = Field(max_length=500)


class PasswordChangeIn(BaseModel):
    current_password: str = Field(max_length=500)
    new_password: str = Field(min_length=8, max_length=500)


class HostIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    address: str
    ssh_user: Optional[str] = None  # None -> settings.default_ssh_user
    ssh_port: int = Field(22, ge=1, le=65535)
    groups: list[str] = []
    notes: str = Field("", max_length=2000)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.strip()
        if not HOST_NAME_RE.match(v):
            raise ValueError("host name must be 1-63 chars: letters, digits, '.', '_' or '-'")
        return v

    @field_validator("address")
    @classmethod
    def _address(cls, v: str) -> str:
        v = v.strip()
        if not ADDRESS_RE.match(v):
            raise ValueError("address must be a hostname or IP address")
        return v

    @field_validator("ssh_user")
    @classmethod
    def _user(cls, v: Optional[str]) -> Optional[str]:
        if v is None or not v.strip():
            return None
        v = v.strip()
        if not SSH_USER_RE.match(v):
            raise ValueError("invalid ssh user name")
        return v

    @field_validator("groups")
    @classmethod
    def _groups(cls, v: list[str]) -> list[str]:
        return clean_groups(v)


class GroupIn(BaseModel):
    """Create or rename a host group."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(max_length=200)
    description: str = Field("", max_length=500)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.strip().lower()  # case-insensitive names (2.6), stored lower-case
        if not GROUP_RE.match(v):
            raise ValueError("group name must be 1-63 chars: letters, digits, '_', '.', '-' (not starting with '.' or '-')")
        return v

    @field_validator("description")
    @classmethod
    def _description(cls, v: str) -> str:
        return " ".join(v.split())


class BulkGroupsIn(BaseModel):
    """Add/remove existing groups on several hosts at once (Hosts page > Group)."""

    model_config = ConfigDict(extra="forbid")

    hosts: list[int] = Field(min_length=1, max_length=10000)
    add: list[str] = []
    remove: list[str] = []

    @field_validator("add", "remove")
    @classmethod
    def _groups(cls, v: list[str]) -> list[str]:
        return clean_groups(v)

    @model_validator(mode="after")
    def _check(self) -> "BulkGroupsIn":
        if not (self.add or self.remove):
            raise ValueError("nothing to do: give groups to add and/or remove")
        both = sorted(set(self.add) & set(self.remove))
        if both:
            raise ValueError(f"group(s) both added and removed: {', '.join(both)}")
        self.hosts = list(dict.fromkeys(self.hosts))
        return self


class HostImportIn(BaseModel):
    content: str = Field(max_length=1_000_000)
    update_existing: bool = False
    group: Optional[str] = None  # extra group added to every imported host

    @field_validator("group")
    @classmethod
    def _group(cls, v: Optional[str]) -> Optional[str]:
        groups = clean_groups([v or ""])
        return groups[0] if groups else None


class JobParams(BaseModel):
    """Targets plus patch options. Scan jobs only use the targets; reboot jobs the targets + serial + force."""

    model_config = ConfigDict(extra="forbid")

    hosts: list[int] = []
    groups: list[str] = []
    all_hosts: bool = False
    mode: Literal["all", "security", "packages"] = "security"
    packages: list[str] = []
    autoremove: bool = False
    reboot: Literal["never", "if-required", "always"] = "never"
    serial: int = Field(1, ge=1, le=100)
    dry_run: bool = False
    # reboot only (2.8): reboot every host, even one that does not need it (default: the playbook checks
    # each host and skips the ones that do not)
    force: bool = False

    @field_validator("groups")
    @classmethod
    def _groups(cls, v: list[str]) -> list[str]:
        return clean_groups(v)

    @field_validator("packages")
    @classmethod
    def _packages(cls, v: list[str]) -> list[str]:
        out = []
        for p in v:
            p = p.strip()
            if not p:
                continue
            if not PACKAGE_RE.match(p):
                raise ValueError(f"invalid package name {p!r}")
            if p not in out:
                out.append(p)
        return out

    @model_validator(mode="after")
    def _check(self) -> "JobParams":
        if not (self.all_hosts or self.hosts or self.groups):
            raise ValueError("select at least one host or group, or all hosts")
        return self

    def check_kind(self, kind: str) -> None:
        """Kind-specific rules; patch options are ignored (not validated) for other kinds."""
        if kind == "patch" and self.mode == "packages" and not self.packages:
            raise ValueError("mode 'packages' needs at least one package name")

    def for_kind(self, kind: str) -> dict:
        data = self.model_dump()
        targets = {k: data[k] for k in ("hosts", "groups", "all_hosts")}
        if kind == "scan":
            return targets
        if kind == "reboot":
            return dict(targets, serial=data["serial"], force=data["force"])
        data.pop("force")
        if data["mode"] != "packages":
            data["packages"] = []
        return data


class JobIn(BaseModel):
    kind: FormJobKind
    params: JobParams
    # Optional display name (trimmed, <= 100 chars); empty -> generated server-side.
    name: Optional[str] = Field(None, max_length=1000)

    @field_validator("name")
    @classmethod
    def _name(cls, v: Optional[str]) -> Optional[str]:
        return clean_name(v)

    @model_validator(mode="after")
    def _check(self) -> "JobIn":
        self.params.check_kind(self.kind)
        return self


class RollbackParams(BaseModel):
    """Options of a rollback job (also the params of a scheduled rollback). ``hosts`` empty = every
    host that can be rolled back."""

    model_config = ConfigDict(extra="forbid")

    hosts: list[int] = []
    dry_run: bool = False
    restart_services: bool = True
    reboot: Literal["never", "if-required", "always"] = "never"
    serial: int = Field(1, ge=1, le=100)
    # packages: downgrade what the patch changed (apt/dnf); fs: merge the root filesystem snapshot
    # taken with the checkpoint and reboot (2.6)
    method: Literal["packages", "fs"] = "packages"
    # packages: roll back a host even when a package is at neither the version the patch installed nor
    # the target (someone changed it since) - API only, off by default (review F-22)
    allow_drift: bool = False


class RollbackIn(RollbackParams):
    """Start a rollback of a patch job now, or at ``run_at`` (a one-off schedule).

    ``fingerprint`` = ``fingerprint`` (method packages) or ``fingerprint_fs`` (method fs) of the preview
    the operator approved: when the plan changed since (exclusions edited, another job patched the host,
    snapshot replaced...) the API answers 409 with the new preview (review F-22)."""

    name: Optional[str] = Field(None, max_length=1000)
    run_at: Optional[datetime] = None
    fingerprint: Optional[str] = Field(None, pattern=r"^[0-9a-f]{64}$")

    @field_validator("name")
    @classmethod
    def _name(cls, v: Optional[str]) -> Optional[str]:
        return clean_name(v)

    @field_validator("run_at")
    @classmethod
    def _run_at(cls, v: Optional[datetime]) -> Optional[datetime]:
        return None if v is None else check_once_at(v)

    def params(self) -> dict:
        return self.model_dump(exclude={"name", "run_at", "fingerprint"})


ONCE_MAX = timedelta(days=366)


def as_utc(value: datetime) -> datetime:
    """Naive datetimes are UTC (the UI sends ISO strings with Z)."""
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def check_once_at(value: datetime, now: datetime | None = None) -> datetime:
    """A one-off run time: in the future, at most a year ahead. Returns it in UTC."""
    value = as_utc(value)
    now = now or datetime.now(timezone.utc)
    if value <= now:
        raise ValueError("the run time must be in the future")
    if value > now + ONCE_MAX:
        raise ValueError("the run time must be within one year")
    return value.replace(microsecond=0)


def _first_error(exc: ValidationError) -> str:
    return "; ".join(f"{'.'.join(str(x) for x in e['loc'])}: {e['msg']}" if e["loc"] else e["msg"]
                     for e in exc.errors(include_url=False))


class ScheduleIn(BaseModel):
    """Repeating (``cron``) or one-off (``once_at``) schedule. Rollbacks are one-off only and need
    ``source_job_id`` (the patch job to undo); their params are RollbackParams."""

    model_config = ConfigDict(extra="forbid")

    # Also the name of the jobs this schedule starts (see jobnames.auto_job_name).
    name: str = Field(min_length=1, max_length=1000)
    kind: ScheduleKind
    cron: Optional[str] = Field(None, max_length=100)
    once_at: Optional[datetime] = None
    source_job_id: Optional[int] = Field(None, ge=1)
    params: dict[str, Any] = {}
    enabled: bool = True
    _job_params: dict = PrivateAttr(default_factory=dict)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        cleaned = clean_name(v)
        if not cleaned:
            raise ValueError("name must not be empty")
        return cleaned

    @field_validator("cron")
    @classmethod
    def _cron(cls, v: Optional[str]) -> Optional[str]:
        from .scheduler import validate_cron  # local import: keeps models free of APScheduler at import time

        if v is None or not v.strip():
            return None
        v = " ".join(v.split())
        error = validate_cron(v)
        if error:
            raise ValueError(error)
        return v

    @model_validator(mode="after")
    def _check(self) -> "ScheduleIn":
        if (self.cron is None) == (self.once_at is None):
            raise ValueError("give either a cron expression or a one-off time (once_at), not both")
        if self.once_at is not None:
            # a past time is fine for a disabled schedule (a one-off that already ran keeps its time)
            self.once_at = check_once_at(self.once_at) if self.enabled else as_utc(self.once_at).replace(microsecond=0)
        if self.kind == "rollback":
            if self.once_at is None or self.source_job_id is None:
                raise ValueError("a rollback schedule runs once: it needs once_at and source_job_id")
            try:
                self._job_params = RollbackParams(**self.params).model_dump()
            except ValidationError as exc:
                raise ValueError(f"invalid rollback options: {_first_error(exc)}")
        else:
            if self.source_job_id is not None:
                raise ValueError("source_job_id is only used by rollback schedules")
            try:
                params = JobParams(**self.params)
            except ValidationError as exc:
                raise ValueError(f"invalid job options: {_first_error(exc)}")
            params.check_kind(self.kind)
            self._job_params = params.for_kind(self.kind)
        return self

    def job_params(self) -> dict:
        """The params stored with the schedule (cleaned for its kind)."""
        return self._job_params

    def row(self) -> dict:
        """Columns of db.create_schedule / update_schedule ('' cron for a one-off schedule)."""
        return {"name": self.name, "cron": self.cron or "", "kind": self.kind, "params": self.job_params(),
                "enabled": self.enabled, "source_job_id": self.source_job_id,
                "once_at": self.once_at.strftime("%Y-%m-%dT%H:%M:%SZ") if self.once_at else None}


class EtcDiffIn(BaseModel):
    """Compare a checkpoint's /etc archive with the host's live /etc (job kind etc-diff)."""

    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = Field(None, max_length=1000)

    @field_validator("name")
    @classmethod
    def _name(cls, v: Optional[str]) -> Optional[str]:
        return clean_name(v)


class EtcRestoreIn(EtcDiffIn):
    """Write selected files of a checkpoint's /etc archive back to the host (job kind etc-restore)."""

    files: list[str] = Field(min_length=1, max_length=2000)

    @field_validator("files")
    @classmethod
    def _files(cls, v: list[str]) -> list[str]:
        from .etcdiff import member_name_problem  # local import: keeps models light

        out = []
        for f in v:
            name, why = member_name_problem(str(f).strip())
            if name is None or name == "etc":
                raise ValueError(f"invalid path {str(f)[:200]!r}: {why or 'not a file'} - give a file under etc/ "
                                 "(as listed by the compare job)")
            if name not in out:
                out.append(name)
        return out


class FsSnapshotRemoveIn(BaseModel):
    """Remove a host's filesystem snapshot: the checkpoint the operator saw (review F-12)."""

    model_config = ConfigDict(extra="forbid")

    checkpoint_id: int = Field(ge=1)


class CronPreviewIn(BaseModel):
    cron: str = Field(max_length=100)


class SettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ssh_key_path: Optional[str] = Field(None, max_length=500)
    ssh_common_args: Optional[str] = Field(None, max_length=1000)
    default_ssh_user: Optional[str] = None
    max_concurrent_jobs: Optional[int] = Field(None, ge=1, le=16)
    stale_days: Optional[int] = Field(None, ge=1, le=365)
    job_timeout_min: Optional[int] = Field(None, ge=5, le=1440)
    apt_lock_timeout: Optional[int] = Field(None, ge=30, le=3600)
    job_retention_days: Optional[int] = Field(None, ge=7, le=3650)
    reboot_timeout: Optional[int] = Field(None, ge=60, le=7200)
    rollback_exclude: Optional[str] = Field(None, max_length=2000)
    checkpoint_retention_days: Optional[int] = Field(None, ge=1, le=3650)
    # rollback: ask api.launchpad.net when an old version was in -updates (needs HTTPS out)
    snapshot_lookup: Optional[Literal["launchpad", "off"]] = None
    # rollback: earlier snapshots a host tries for a version missing from its snapshot (0 = off)
    snapshot_probe_max: Optional[int] = Field(None, ge=0, le=6)
    # patch: root filesystem snapshot with the checkpoint (LVM/btrfs) and the thick LVM size limit
    fs_snapshot: Optional[Literal["auto", "off"]] = None
    fs_snapshot_max_gb: Optional[int] = Field(None, ge=1, le=64)

    @field_validator("ssh_common_args")
    @classmethod
    def _ssh_args(cls, v: Optional[str]) -> Optional[str]:
        return None if v is None else check_ssh_common_args(v)

    @field_validator("rollback_exclude")
    @classmethod
    def _exclude(cls, v: Optional[str]) -> Optional[str]:
        from .rollback import validate_exclude  # local import: rollback imports db

        return None if v is None else validate_exclude(v)

    @field_validator("default_ssh_user")
    @classmethod
    def _user(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and not SSH_USER_RE.match(v.strip()):
            raise ValueError("invalid ssh user name")
        return v.strip() if v else v
