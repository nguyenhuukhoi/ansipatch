"""Dashboard aggregates."""
from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import APIRouter, Request

from ..db import iso, parse_ts
from .hosts import annotate

router = APIRouter(tags=["dashboard"])

HISTORY_DAYS = 14
ATTENTION_LIMIT = 10


def attention_category(h: dict) -> int | None:
    """Why a host needs attention, most urgent first (UI test UM-2): 0 unreachable, 1 security updates,
    2 reboot required, 3 stale - or None."""
    if h["unreachable"]:
        return 0
    if h["updates_security"]:
        return 1
    if h["reboot_required"]:
        return 2
    if h["stale"]:
        return 3
    return None


def attention_hosts(hosts: list[dict]) -> list[dict]:
    """Every host needing attention, by category (unreachable, security updates by count, reboot
    required, stale), then total updates and name - so a host that only needs a reboot is not pushed
    off the dashboard by hosts with security updates of their own."""
    return sorted((h for h in hosts if attention_category(h) is not None),
                  key=lambda h: (attention_category(h), -h["updates_security"], -h["updates_total"], h["name"]))


@router.get("/dashboard")
def dashboard(request: Request) -> dict:
    db = request.app.state.db
    settings = db.get_settings()
    hosts = annotate(db.list_hosts(), int(settings["stale_days"]))

    attention = attention_hosts(hosts)

    # Job history per local calendar day (server timezone), oldest first.
    local_today = datetime.now().astimezone().date()
    days = [local_today - timedelta(days=i) for i in range(HISTORY_DAYS - 1, -1, -1)]
    history = {d.isoformat(): {"date": d.isoformat(), "success": 0, "partial": 0, "failed": 0, "canceled": 0}
               for d in days}
    since = iso(datetime.combine(days[0], datetime.min.time()).astimezone())
    for job in db.jobs_since(since):
        day = parse_ts(job["created_at"]).astimezone().date().isoformat()
        if day in history and job["status"] in history[day]:
            history[day][job["status"]] += 1

    last_failed = db.list_jobs(limit=1, status="failed")
    last_partial = db.list_jobs(limit=1, status="partial")
    problem = max(last_failed + last_partial, key=lambda j: j["id"], default=None)

    return {
        "tiles": {
            "hosts": len(hosts),
            "up_to_date": sum(h["up_to_date"] for h in hosts),
            "with_security": sum(1 for h in hosts if h["updates_security"]),
            "security_updates": sum(h["updates_security"] for h in hosts),
            "pending_updates": sum(h["updates_total"] for h in hosts),
            "reboot_required": sum(h["reboot_required"] for h in hosts),
            "stale": sum(h["stale"] for h in hosts),
            "unreachable": sum(h["unreachable"] for h in hosts),
            "jobs_running": db.count_jobs(("running",)),
            "jobs_queued": db.count_jobs(("queued",)),
        },
        "stale_days": settings["stale_days"],
        "last_problem_job": problem,
        "attention": attention[:ATTENTION_LIMIT],
        "attention_total": len(attention),
        "updates_by_host": [
            {"id": h["id"], "name": h["name"], "total": h["updates_total"], "security": h["updates_security"]}
            for h in sorted(hosts, key=lambda h: (-h["updates_total"], h["name"])) if h["updates_total"]
        ][:20],
        "job_history": list(history.values()),
        "recent_jobs": db.list_jobs(limit=8),
    }
