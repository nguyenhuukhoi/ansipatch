"""Schedules: repeating (cron) scan/patch/reboot jobs and one-off (once_at) jobs of any kind,
including rollbacks (also created by POST /jobs/{id}/rollback with run_at)."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from ..db import iso
from ..models import CronPreviewIn, ScheduleIn
from ..rollback import RollbackError, select_rollback_hosts
from ..scheduler import ScheduleBusy, next_runs, validate_cron

router = APIRouter(tags=["schedules"])


def schedule_out(request: Request, schedule: dict, known_groups: set[str] | None = None) -> dict:
    schedule["next_run_at"] = request.app.state.scheduler.next_run(schedule["id"])
    if known_groups is None:
        known_groups = request.app.state.db.group_names()
    # Flag targets that point at deleted (or never created) groups: they match no host.
    schedule["missing_groups"] = [g for g in schedule["params"].get("groups") or [] if g not in known_groups]
    return schedule


_out = schedule_out


def check_rollback_schedule(request: Request, source_job_id: int, params: dict) -> None:
    """Refuse a scheduled rollback that could not run now (same 4xx and message as the rollback API).
    It is planned again when it fires: hosts that are no longer eligible then are left out."""
    try:
        select_rollback_hosts(request.app.state.db, source_job_id, params)
    except RollbackError as exc:
        raise HTTPException(exc.status, exc.message)


def _payload(body: ScheduleIn, request: Request) -> dict:
    if body.kind == "rollback" and body.enabled:
        check_rollback_schedule(request, body.source_job_id, body.job_params())
    return body.row()


@router.get("/schedules")
def list_schedules(request: Request) -> list[dict]:
    db = request.app.state.db
    known = db.group_names()
    return [_out(request, s, known) for s in db.list_schedules()]


@router.post("/schedules", status_code=201)
def create_schedule(body: ScheduleIn, request: Request) -> dict:
    db = request.app.state.db
    schedule_id = db.create_schedule(_payload(body, request))
    request.app.state.scheduler.sync(schedule_id)
    return _out(request, db.get_schedule(schedule_id))


@router.put("/schedules/{schedule_id}")
def update_schedule(schedule_id: int, body: ScheduleIn, request: Request) -> dict:
    db = request.app.state.db
    if not db.get_schedule(schedule_id):
        raise HTTPException(404, "schedule not found")
    if not db.update_schedule(schedule_id, _payload(body, request)):
        raise HTTPException(404, "schedule not found")
    request.app.state.scheduler.sync(schedule_id)
    return _out(request, db.get_schedule(schedule_id))


@router.delete("/schedules/{schedule_id}")
def delete_schedule(schedule_id: int, request: Request) -> dict:
    if not request.app.state.db.delete_schedule(schedule_id):
        raise HTTPException(404, "schedule not found")
    request.app.state.scheduler.sync(schedule_id)
    return {"ok": True}


@router.post("/schedules/{schedule_id}/run", status_code=201)
def run_schedule_now(schedule_id: int, request: Request) -> dict:
    """Queue the schedule's job now (201 like every endpoint that creates a job, review F-35). 409 while
    its previous job is still queued/running, while it is being fired, or for a one-off that already
    ran (review F-13/F-15)."""
    try:
        job_id = request.app.state.scheduler.run_now(schedule_id)
    except KeyError:
        raise HTTPException(404, "schedule not found")
    except ScheduleBusy as exc:
        raise HTTPException(409, str(exc))
    if job_id is None:
        error = (request.app.state.db.get_schedule(schedule_id) or {}).get("last_error")
        raise HTTPException(400, error or "the schedule queued no job")
    return {"id": job_id}


@router.post("/schedules/preview")
def preview_cron(body: CronPreviewIn, request: Request) -> dict:
    """{valid, error, next_runs}; a cron that never fires is invalid ("this schedule never runs")."""
    expr = " ".join(body.cron.split())
    error = validate_cron(expr)
    if error:
        return {"valid": False, "error": error, "next_runs": []}
    return {"valid": True, "error": None, "next_runs": [iso(t) for t in next_runs(expr, 3)]}
