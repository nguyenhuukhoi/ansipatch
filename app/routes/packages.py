"""Package search across hosts: installed inventory (installed_packages) + pending updates."""
from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, HTTPException, Query, Request

from ..checkpoints import PKG_NAME_RE
from ..packages import (HISTORY_MAX, base_package_name, clean_query, like_pattern, max_version, package_history,
                        pending_by_release, sort_versions_desc)
from .hosts import annotate

router = APIRouter(tags=["packages"])


def _query(q: str | None) -> str:
    try:
        return clean_query(q)
    except ValueError as exc:
        raise HTTPException(422, str(exc))


def _distribution(rows: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for r in rows:
        out.setdefault(r["name"], []).append({"version": r["version"], "hosts": r["hosts"]})
    return {name: sort_versions_desc(items) for name, items in out.items()}


def _no_data(db) -> list[dict]:
    return db.hosts_without_inventory()


@router.get("/packages")
def search_packages(request: Request, q: Optional[str] = Query(None, max_length=100),
                    scope: Literal["all", "installed", "pending", "security"] = "all",
                    limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0)) -> dict:
    """Packages matching ``q`` (substring, or glob with * ?), aggregated per package name.

    An empty ``q`` lists every package in the scope (the UI opens on scope=pending, which is
    the short, interesting list). Hosts without an inventory yet (not scanned since v2.2) are
    listed in ``hosts_no_data``: they are unknown, not "not installed".
    """
    db = request.app.state.db
    if q is None or not q.strip():
        query, pattern, exact = "", "%", None
    else:
        query = _query(q)
        pattern = like_pattern(query)
        exact = None if ("*" in query or "?" in query) else query
    rows, total = db.search_packages(pattern, scope, limit, offset, exact=exact)
    installed, pending = db.package_version_counts([r["name"] for r in rows])
    versions, new_versions = _distribution(installed), _distribution(pending)
    by_release = pending_by_release(db.pending_release_rows([r["name"] for r in rows]))
    for r in rows:
        r["versions"] = versions.get(r["name"], [])
        r["new_versions"] = new_versions.get(r["name"], [])
        # newest across distributions is meaningless (B-3): kept for API compatibility, the UI shows
        # pending_versions = the newest version per OS release
        r["max_new_version"] = max_version([v["version"] for v in r["new_versions"]])
        r["pending_versions"] = by_release.get(r["name"], [])
    return {"query": query, "scope": scope, "total": total, "limit": limit, "offset": offset, "items": rows,
            "hosts_total": len(db.list_hosts()), "hosts_no_data": _no_data(db)}


@router.get("/packages/{name}")
def package_detail(name: str, request: Request) -> dict:
    """Every host that has the package installed or pending, with versions and freshness."""
    base = base_package_name(name)  # libfoo:i386 / openssl-libs.x86_64 -> base name
    if not PKG_NAME_RE.match(base):
        raise HTTPException(422, "invalid package name")
    db = request.app.state.db
    installed, pending = db.package_rows(base)
    hosts = {h["id"]: h for h in annotate(db.list_hosts(), int(db.get_settings()["stale_days"]))}
    per: dict[int, dict] = {}

    def entry(host_id: int) -> dict:
        if host_id not in per:
            h = hosts[host_id]
            per[host_id] = {
                "host_id": host_id, "host_name": h["name"], "groups": h["groups"], "pkg_mgr": h["pkg_mgr"],
                "os": h["os"], "last_pkg_sync_at": h["last_pkg_sync_at"], "last_scan_at": h["last_scan_at"],
                "stale": h["stale"], "has_inventory": h["last_pkg_sync_at"] is not None,
                "installed": [], "pending": [],
            }
        return per[host_id]

    for row in installed:
        if row["host_id"] in hosts:
            entry(row["host_id"])["installed"].append({"version": row["version"], "arch": row["arch"]})
    for row in pending:
        if row["host_id"] in hosts:
            entry(row["host_id"])["pending"].append({
                "name": row["full_name"], "current_version": row["current_version"],
                "new_version": row["new_version"], "repo": row["repo"], "is_security": bool(row["is_security"])})
    out = []
    for e in sorted(per.values(), key=lambda x: x["host_name"]):
        e["installed_version"] = ", ".join(dict.fromkeys(i["version"] for i in e["installed"])) or None
        e["pending_new_version"] = max_version([p["new_version"] for p in e["pending"]])
        e["is_security"] = any(p["is_security"] for p in e["pending"])
        e["repo"] = next((p["repo"] for p in e["pending"] if p["repo"]), None)
        out.append(e)

    versions: dict[str, set] = {}
    for e in out:
        for i in e["installed"]:
            versions.setdefault(i["version"], set()).add(e["host_id"])
    new_versions: dict[str, set] = {}
    for e in out:
        for p in e["pending"]:
            if p["new_version"]:
                new_versions.setdefault(p["new_version"], set()).add(e["host_id"])
    summary = {
        "installed_hosts": sum(1 for e in out if e["installed"]),
        "pending_hosts": sum(1 for e in out if e["pending"]),
        "security_hosts": sum(1 for e in out if e["is_security"]),
        "versions": sort_versions_desc([{"version": v, "hosts": len(s)} for v, s in versions.items()]),
        "new_versions": sort_versions_desc([{"version": v, "hosts": len(s)} for v, s in new_versions.items()]),
        "max_new_version": max_version(list(new_versions)),
        "pending_versions": pending_by_release([
            {"name": base, "version": p["new_version"], "host_id": e["host_id"], "os": e["os"], "pkg_mgr": e["pkg_mgr"]}
            for e in out for p in e["pending"]]).get(base, []),
    }
    return {"name": base, "hosts": out, "summary": summary, "hosts_total": len(hosts), "hosts_no_data": _no_data(db)}


@router.get("/hosts/{host_id}/packages")
def host_packages(host_id: int, request: Request, q: Optional[str] = Query(None, max_length=100),
                  limit: int = Query(200, ge=1, le=1000), offset: int = Query(0, ge=0)) -> dict:
    """Installed packages of one host (Host page > Installed tab), with its pending update if any."""
    db = request.app.state.db
    host = db.get_host(host_id)
    if not host:
        raise HTTPException(404, "host not found")
    pattern = like_pattern(_query(q)) if q and q.strip() else None
    rows, total = db.host_packages(host_id, pattern, limit, offset)
    return {"host_id": host_id, "last_pkg_sync_at": host["last_pkg_sync_at"], "total": total, "limit": limit,
            "offset": offset, "items": rows}


def _history_name(name: str) -> str:
    base = base_package_name(name)
    if not PKG_NAME_RE.match(base):
        raise HTTPException(422, "invalid package name")
    return base


@router.get("/hosts/{host_id}/packages/{name}/history")
def host_package_history(host_id: int, name: str, request: Request,
                         limit: int = Query(HISTORY_MAX, ge=1, le=HISTORY_MAX)) -> dict:
    """Versions of one package on one host over time: the patch/rollback jobs (not dry runs) that
    changed it, the version each checkpoint recorded, the installed version now and its pending update."""
    db = request.app.state.db
    host = db.get_host(host_id)
    if not host:
        raise HTTPException(404, "host not found")
    base = _history_name(name)
    installed, pending = db.host_package_state(host_id, base)
    events = package_history(base, db.package_job_rows(base, host_id), db.package_checkpoint_rows(base, host_id),
                             limit)
    return {"host": {"id": host["id"], "name": host["name"], "pkg_mgr": host["pkg_mgr"]}, "name": base,
            "current": installed, "pending": pending, "last_pkg_sync_at": host["last_pkg_sync_at"],
            "events": events}


@router.get("/packages/{name}/history")
def package_history_all_hosts(name: str, request: Request,
                              limit: int = Query(HISTORY_MAX, ge=1, le=HISTORY_MAX)) -> dict:
    """The same events for every host (each carries host_id / host_name): Package page > History."""
    db = request.app.state.db
    base = _history_name(name)
    events = package_history(base, db.package_job_rows(base), db.package_checkpoint_rows(base), limit)
    return {"name": base, "limit": limit, "events": events}
