"""Host inventory: CRUD, INI import, pending updates."""
from __future__ import annotations

import re
import shlex
import sqlite3
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException, Request
from pydantic import ValidationError

from .. import netinfo
from ..db import DB, parse_ts
from ..models import BulkGroupsIn, FsSnapshotRemoveIn, HostImportIn, HostIn
from .groups import check_groups_exist

router = APIRouter(tags=["hosts"])

_RANGE_RE = re.compile(r"\[(\d+):(\d+)(?::(\d+))?\]")
# Expansion budget of an INI import (review F-21): a few bytes like web[1:999999][1:999999] must not
# allocate millions of names. Checked BEFORE expanding.
MAX_IMPORT_HOSTS = 5000      # hosts of one import, and of one line
MAX_RANGES_PER_LINE = 2


class InventoryTooLarge(ValueError):
    """An INI import that would expand beyond the budget (the API answers 400)."""


def range_count(pattern: str) -> int:
    """How many names ``pattern`` expands to, computed without expanding it."""
    total = 1
    for start, end, step in _RANGE_RE.findall(pattern):
        total *= len(range(int(start), int(end) + 1, max(int(step or 1), 1)))
    return total


def _expand_range(pattern: str) -> list[str]:
    """Expand Ansible numeric host ranges: web[01:03] -> web01, web02, web03."""
    m = _RANGE_RE.search(pattern)
    if not m:
        return [pattern]
    start, end, step = m.group(1), m.group(2), int(m.group(3) or 1)
    width = len(start) if start.startswith("0") else 0
    out = []
    for i in range(int(start), int(end) + 1, max(step, 1)):
        out.extend(_expand_range(pattern[:m.start()] + str(i).zfill(width) + pattern[m.end():]))
    return out


def parse_ini_inventory(text: str) -> tuple[list[dict], list[str]]:
    """Parse an Ansible INI inventory into host dicts.

    Understands ``[group]``, ``[group:vars]`` (ansible_host/user/port), ``[all:vars]``,
    ``host:port`` and numeric ranges. ``[group:children]`` sections are ignored.
    A host line is ``name [key=value ...]``: a line with any other token (``bad host name! x=y``)
    is rejected as a whole - Ansible would read ``bad`` as the host and fail on the rest, and
    importing ``bad`` would only create a junk host. Returns (hosts, problems): every rejected or
    unparsable line is a problem (the import API lists them as errors).
    Raises InventoryTooLarge (nothing imported) for a line with more than MAX_RANGES_PER_LINE ranges
    or more than MAX_IMPORT_HOSTS names, or an import of more than MAX_IMPORT_HOSTS hosts.
    """
    hosts: dict[str, dict] = {}
    group_vars: dict[str, dict] = {}
    problems: list[str] = []
    section, kind = "ungrouped", "hosts"
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line[0] in "#;":
            continue
        if line.startswith("[") and line.endswith("]"):
            section, _, kind = line[1:-1].strip().partition(":")
            kind = kind or "hosts"
            continue
        if kind == "vars":
            key, sep, value = line.partition("=")
            if sep:
                group_vars.setdefault(section, {})[key.strip()] = value.strip().strip("'\"")
            continue
        if kind != "hosts":
            continue
        try:
            tokens = shlex.split(line, comments=True)
        except ValueError as exc:
            problems.append(f"line {lineno}: {exc}")
            continue
        if not tokens:
            continue
        host_vars, stray = {}, []
        for token in tokens[1:]:
            key, sep, value = token.partition("=")
            if sep and key:
                host_vars[key] = value
            else:
                stray.append(token)
        if stray:
            problems.append(f"line {lineno}: host not imported - {', '.join(repr(t) for t in stray)} "
                            f"{'is' if len(stray) == 1 else 'are'} not key=value (a host line is: name [key=value ...])")
            continue
        name_pattern = tokens[0]
        bare = _RANGE_RE.sub("", name_pattern)  # web[01:03]:2222 - the range's colon is not a port
        if bare.count(":") == 1 and bare.rsplit(":", 1)[1].isdigit():  # (IPv6 has several colons)
            name_pattern, port = name_pattern.rsplit(":", 1)
            host_vars.setdefault("ansible_port", port)
        ranges = len(_RANGE_RE.findall(name_pattern))
        if ranges > MAX_RANGES_PER_LINE:
            raise InventoryTooLarge(f"line {lineno}: {ranges} host ranges - at most {MAX_RANGES_PER_LINE} per line")
        count = range_count(name_pattern)
        if count > MAX_IMPORT_HOSTS:
            raise InventoryTooLarge(f"line {lineno}: {name_pattern[:100]} expands to {count} hosts - at most "
                                    f"{MAX_IMPORT_HOSTS} per import")
        if len(hosts) + count > MAX_IMPORT_HOSTS and len(set(hosts) | set(_expand_range(name_pattern))) > MAX_IMPORT_HOSTS:
            raise InventoryTooLarge(f"line {lineno}: the import would hold more than {MAX_IMPORT_HOSTS} hosts - "
                                    "split it into several imports")
        for name in _expand_range(name_pattern):
            entry = hosts.setdefault(name, {"vars": {}, "groups": []})
            entry["vars"].update(host_vars)
            if section not in ("ungrouped", "all") and section not in entry["groups"]:
                entry["groups"].append(section)

    out = []
    for name, entry in hosts.items():
        merged = dict(group_vars.get("all", {}))
        for group in entry["groups"]:
            merged.update(group_vars.get(group, {}))
        merged.update(entry["vars"])
        port = str(merged.get("ansible_port") or merged.get("ansible_ssh_port") or "")
        out.append({
            "name": name,
            "address": merged.get("ansible_host") or merged.get("ansible_ssh_host") or name,
            "ssh_user": merged.get("ansible_user") or merged.get("ansible_ssh_user"),
            "ssh_port": int(port) if port.isdigit() else 22,
            "groups": entry["groups"],
        })
    return out, problems


def annotate(hosts: list[dict], stale_days: int) -> list[dict]:
    """Add derived flags used by the UI and the dashboard. ``is_server``: the host's address is one of
    the AnsiPatch server's own addresses (UI test UM-5: rebooting/patching it kills the job)."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=stale_days)
    server = netinfo.server_flags([h["address"] for h in hosts]) if hosts else {}
    for h in hosts:
        scanned = parse_ts(h["last_scan_at"])
        h["stale"] = scanned is None or scanned < cutoff
        h["unreachable"] = h["last_contact_ok"] is False
        h["up_to_date"] = scanned is not None and h["updates_total"] == 0
        h["is_server"] = server.get(h["address"], False)
    return hosts


def _db(request: Request) -> DB:
    return request.app.state.db


def _host_payload(body: HostIn, db: DB) -> dict:
    data = body.model_dump()
    data["ssh_user"] = data["ssh_user"] or db.get_settings()["default_ssh_user"]
    return data


@router.get("/hosts")
def list_hosts(request: Request) -> list[dict]:
    db = _db(request)
    return annotate(db.list_hosts(), int(db.get_settings()["stale_days"]))


@router.post("/hosts", status_code=201)
def create_host(body: HostIn, request: Request) -> dict:
    db = _db(request)
    check_groups_exist(db, body.groups)
    try:
        host_id = db.create_host(_host_payload(body, db))
    except sqlite3.IntegrityError:
        raise HTTPException(409, f"a host named {body.name!r} already exists")
    return _annotated(db, db.get_host(host_id))  # same shape as GET /hosts (review F-35)


def _annotated(db: DB, host: dict) -> dict:
    return annotate([host], int(db.get_settings()["stale_days"]))[0]


@router.get("/hosts/{host_id}")
def get_host(host_id: int, request: Request) -> dict:
    db = _db(request)
    host = db.get_host(host_id)
    if not host:
        raise HTTPException(404, "host not found")
    annotate([host], int(db.get_settings()["stale_days"]))
    host["recent_jobs"] = db.list_jobs(limit=10, host_id=host_id)
    host["fs_snapshot"] = fs_snapshot_out(db.latest_fs_checkpoint(host_id))
    return host


def fs_snapshot_out(cp: dict | None) -> dict | None:
    """The host's current AnsiPatch filesystem snapshot (from its newest checkpoint that has one)."""
    if not cp:
        return None
    fs = cp["fs_snapshot"]
    return {"checkpoint_id": cp["id"], "job_id": cp["job_id"], "created_at": cp["created_at"], "name": fs["name"],
            "type": fs["type"], "vg": fs.get("vg"), "lv": fs.get("lv"), "subvol": fs.get("subvol"),
            "size_bytes": fs.get("size_bytes"), "boot_separate": fs.get("boot_separate"),
            "kernel": fs.get("running_kernel")}


@router.post("/hosts/{host_id}/fs-snapshot/remove", status_code=201)
def remove_fs_snapshot(host_id: int, body: FsSnapshotRemoveIn, request: Request) -> dict:
    """Remove the host's AnsiPatch filesystem snapshot: a scan job that also prunes it (no new kind).

    ``checkpoint_id`` = the snapshot the operator confirmed; 409 when another patch replaced it since
    (review F-12: never delete a snapshot nobody looked at)."""
    db = _db(request)
    with db.exclusive():  # the checks and the job creation see the same state
        host = db.get_host(host_id)
        if not host:
            raise HTTPException(404, "host not found")
        cp = db.latest_fs_checkpoint(host_id)
        if cp is None:
            raise HTTPException(404, "this host has no AnsiPatch filesystem snapshot")
        if cp["id"] != body.checkpoint_id:
            raise HTTPException(409, f"the host's snapshot changed (now job #{cp['job_id']}) - reload the page "
                                     "and check it before removing")
        active = db.host_active_jobs(host_id)
        if active:
            raise HTTPException(409, f"job #{active[0]['id']} ({active[0]['kind']}) is {active[0]['status']} "
                                     "on this host")
        job_id = request.app.state.runner.submit_job(
            "scan", {"hosts": [host_id], "groups": [], "all_hosts": False, "fs_snapshot_remove": cp["job_id"]},
            [host], name=f"Remove filesystem snapshot of job #{cp['job_id']} · {host['name']}")
    return {"id": job_id}


def busy_message(db, host_id: int, name: str) -> str | None:
    """Why a host must not be edited/deleted now: it is in a queued/running job (F-04). The job reads the
    host's address/user/port when it starts and writes its results by host id - an edit would point it
    at another machine, a delete + re-create could hand the old results to a new host (ids are reused)."""
    active = db.host_active_jobs(host_id)
    if not active:
        return None
    a = active[0]
    more = f" (+{len(active) - 1} more)" if len(active) > 1 else ""
    return f"{name} is in job #{a['id']} ({a['kind']}, {a['status']}){more} - wait until it finished or cancel it"


@router.put("/hosts/{host_id}")
def update_host(host_id: int, body: HostIn, request: Request) -> dict:
    db = _db(request)
    check_groups_exist(db, body.groups)
    with db.exclusive():  # no job can be queued on the host between the check and the update
        current = db.get_host(host_id)
        if not current:
            raise HTTPException(404, "host not found")
        busy = busy_message(db, host_id, current["name"])
        if busy:
            raise HTTPException(409, busy)
        try:
            found = db.update_host(host_id, _host_payload(body, db))
        except sqlite3.IntegrityError:
            raise HTTPException(409, f"a host named {body.name!r} already exists")
    if not found:
        raise HTTPException(404, "host not found")
    return _annotated(db, db.get_host(host_id))


@router.delete("/hosts/{host_id}")
def delete_host(host_id: int, request: Request) -> dict:
    db = _db(request)
    with db.exclusive():  # no job can be queued on the host between the check and the delete
        host = db.get_host(host_id)
        if not host:
            raise HTTPException(404, "host not found")
        busy = busy_message(db, host_id, host["name"])
        if busy:
            raise HTTPException(409, busy)
        if not db.delete_host(host_id):
            raise HTTPException(404, "host not found")
    return {"ok": True}


@router.get("/hosts/{host_id}/updates")
def host_updates(host_id: int, request: Request) -> list[dict]:
    db = _db(request)
    if not db.get_host(host_id):
        raise HTTPException(404, "host not found")
    return db.list_updates(host_id)


@router.post("/hosts/bulk-groups")
def bulk_groups(body: BulkGroupsIn, request: Request) -> dict:
    """Add/remove existing groups on the selected hosts atomically (all or nothing)."""
    check_groups_exist(_db(request), body.add + body.remove)
    try:
        changed = _db(request).bulk_update_groups(body.hosts, body.add, body.remove)
    except KeyError as exc:
        raise HTTPException(404, f"unknown host id(s): {exc.args[0]}")
    return {"hosts": len(body.hosts), "changed": changed, "added": body.add, "removed": body.remove}


@router.post("/hosts/import")
def import_hosts(body: HostImportIn, request: Request) -> dict:
    db = _db(request)
    try:
        parsed, problems = parse_ini_inventory(body.content)
    except InventoryTooLarge as exc:
        raise HTTPException(400, f"inventory not imported: {exc}")
    if not parsed:
        raise HTTPException(400, "no hosts found in the inventory"
                            + (": " + "; ".join(problems[:5]) if problems else ""))
    groups_before = db.group_names()  # import is explicit: its sections create missing groups
    existing = {h["name"]: h for h in db.list_hosts()}
    created, updated, skipped, errors = [], [], [], list(problems)
    for item in parsed:
        if body.group and body.group not in item["groups"]:
            item["groups"].append(body.group)
        try:
            host = HostIn(**item)
        except ValidationError as exc:
            errors.append(f"{item['name']}: " + "; ".join(e["msg"] for e in exc.errors()))
            continue
        data = _host_payload(host, db)
        old = existing.get(host.name)
        if old is None:
            db.create_host(data)
            created.append(host.name)
        elif body.update_existing:
            data["groups"] = sorted(set(old["groups"]) | set(data["groups"]))
            data["notes"] = old["notes"]
            with db.exclusive():
                busy = busy_message(db, old["id"], host.name)
                if busy:
                    errors.append(f"{host.name}: not updated - {busy}")
                    continue
                db.update_host(old["id"], data)
            updated.append(host.name)
        else:
            skipped.append(host.name)
    groups_created = sorted(db.group_names() - groups_before)
    return {"created": created, "updated": updated, "skipped": skipped, "errors": errors,
            "groups_created": groups_created}
