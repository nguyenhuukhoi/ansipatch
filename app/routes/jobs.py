"""Jobs: create/list/detail/cancel, rollback preview/start, checkpoint archives, live WebSocket stream."""
from __future__ import annotations

import asyncio
from typing import Optional
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, PlainTextResponse, StreamingResponse

from ..auth import user_from_connection
from ..checkpoints import resolve_archive
from ..db import ACTIVE_JOB_STATUSES
from ..etcdiff import ArchiveError, check_restore_files
from ..models import EtcDiffIn, EtcRestoreIn, JobIn, JobKind, JobStatus, RollbackIn
from ..rollback import PlanChanged, RollbackError, build_preview, check_fingerprint, rollback_availability
from ..runner import JobFinished, NoTargets
from .schedules import check_rollback_schedule, schedule_out

router = APIRouter(tags=["jobs"])
ws_router = APIRouter()

_LINK_FIELDS = ("id", "name", "kind", "status", "created_at", "finished_at")
EVENT_PAGE = 2000  # events per database page: WebSocket replay and log download (review F-27)
WS_REVALIDATE_S = 60.0  # an open console re-checks its session this often (review F-18)


def _link(job: dict) -> dict:
    out = {k: job[k] for k in _LINK_FIELDS}
    out["dry_run"] = bool(job["params"].get("dry_run"))
    return out


@router.post("/jobs", status_code=201)
def create_job(body: JobIn, request: Request) -> dict:
    try:
        job_id = request.app.state.runner.submit(body.kind, body.params.for_kind(body.kind), name=body.name)
    except NoTargets as exc:
        raise HTTPException(400, str(exc))
    return {"id": job_id}


@router.get("/jobs/{job_id}/rollback-preview")
def rollback_preview(job_id: int, request: Request, host_id: list[int] = Query(default=[])) -> dict:
    """Per-host list of what a rollback of this patch job would change (no Ansible run)."""
    try:
        return build_preview(request.app.state.db, job_id, host_id or None)
    except RollbackError as exc:
        raise HTTPException(exc.status, exc.message)


@router.post("/jobs/{job_id}/rollback", status_code=201)
def create_rollback(job_id: int, body: RollbackIn, request: Request) -> dict:
    """Start a rollback job. An explicit host list must be entirely eligible (else 400 per host).

    With ``fingerprint`` (from the preview) a plan that changed since gives 409 with
    {"error", "preview": <new preview>} as detail (review F-22).
    With ``run_at`` nothing starts now: a one-off schedule is created instead (-> {"schedule": ...});
    it plans the rollback again when it fires."""
    db = request.app.state.db
    params = body.params()
    if body.run_at is not None:
        if body.fingerprint:
            try:
                check_fingerprint(db, job_id, params["method"], body.fingerprint)
            except PlanChanged as exc:
                raise HTTPException(409, {"error": exc.message, "preview": exc.preview})
            except RollbackError as exc:
                raise HTTPException(exc.status, exc.message)
        check_rollback_schedule(request, job_id, params)
        data = {"name": body.name or f"rollback of job #{job_id}", "cron": "", "kind": "rollback", "params": params,
                "enabled": True, "source_job_id": job_id, "once_at": body.run_at.strftime("%Y-%m-%dT%H:%M:%SZ")}
        schedule_id = db.create_schedule(data)
        request.app.state.scheduler.sync(schedule_id)
        return {"schedule": schedule_out(request, db.get_schedule(schedule_id))}
    try:
        new_id, skipped = request.app.state.runner.submit_rollback(job_id, params, name=body.name,
                                                                   fingerprint=body.fingerprint)
    except PlanChanged as exc:
        raise HTTPException(409, {"error": exc.message, "preview": exc.preview})
    except RollbackError as exc:
        raise HTTPException(exc.status, exc.message)
    return {"id": new_id, "skipped": skipped}


@router.get("/checkpoints/{checkpoint_id}/etc")
def download_etc_archive(checkpoint_id: int, request: Request) -> FileResponse:
    """The /etc archive taken before the patch (contains secrets: admin only, like the whole API)."""
    db = request.app.state.db
    cp = db.get_checkpoint(checkpoint_id)
    path = resolve_archive(request.app.state.data_dir, cp["etc_archive_path"]) if cp else None
    if path is None or not path.is_file():
        raise HTTPException(404, "no /etc archive stored for this checkpoint")
    name = f"etc-{cp['host_name']}-job{cp['job_id']}-{cp['ts_snapshot']}.tar.gz"
    return FileResponse(path, media_type="application/gzip", filename=name)


def _etc_checkpoint(request: Request, checkpoint_id: int) -> tuple[dict, dict, object]:
    """(checkpoint, host, archive path) for an /etc job; 404 without archive or host, 409 when the
    host already has a queued/running job."""
    db = request.app.state.db
    cp = db.get_checkpoint(checkpoint_id)
    if cp is None:
        raise HTTPException(404, "checkpoint not found")
    path = resolve_archive(request.app.state.data_dir, cp["etc_archive_path"])
    if path is None or not path.is_file():
        raise HTTPException(404, "no /etc archive stored for this checkpoint")
    host = db.get_host(cp["host_id"]) if cp["host_id"] is not None else None
    if host is None:
        raise HTTPException(404, "the checkpoint's host was deleted from AnsiPatch")
    active = db.host_active_jobs(host["id"])
    if active:
        raise HTTPException(409, f"{host['name']} has job #{active[0]['id']} ({active[0]['kind']}) "
                                 f"{active[0]['status']} - wait until it finished")
    return cp, host, path


@router.post("/checkpoints/{checkpoint_id}/etc-diff", status_code=201)
def create_etc_diff(checkpoint_id: int, request: Request, body: Optional[EtcDiffIn] = None) -> dict:
    """Job etc-diff: fetch the live /etc of the checkpoint's host and compare it with the archive."""
    cp, host, _ = _etc_checkpoint(request, checkpoint_id)
    params = {"checkpoint_id": cp["id"], "hosts": [host["id"]]}
    job_id = request.app.state.runner.submit_job("etc-diff", params, [host], source_job_id=cp["job_id"],
                                                 name=body.name if body else None)
    return {"id": job_id}


@router.post("/checkpoints/{checkpoint_id}/etc-restore", status_code=201)
def create_etc_restore(checkpoint_id: int, body: EtcRestoreIn, request: Request) -> dict:
    """Job etc-restore: write the selected files (regular files of the checkpoint archive) back."""
    cp, host, path = _etc_checkpoint(request, checkpoint_id)
    try:
        files, problems = check_restore_files(path, body.files)
    except ArchiveError as exc:
        raise HTTPException(400, f"checkpoint /etc archive: {exc}")
    if problems:
        raise HTTPException(400, "cannot restore: " + "; ".join(problems[:20]))
    params = {"checkpoint_id": cp["id"], "hosts": [host["id"]], "files": files}
    job_id = request.app.state.runner.submit_job("etc-restore", params, [host], source_job_id=cp["job_id"],
                                                 name=body.name)
    return {"id": job_id}


@router.get("/jobs/{job_id}/etc-diff/{path:path}", response_class=PlainTextResponse)
def etc_file_diff(job_id: int, path: str, request: Request) -> PlainTextResponse:
    """Unified diff of one file of an etc-diff job (text files up to 256 KB)."""
    db = request.app.state.db
    job = db.get_job(job_id)
    if job is None or job["kind"] != "etc-diff":
        raise HTTPException(404, "not an /etc compare job")
    for row in db.job_hosts(job_id):
        text = (row["result"].get("diffs") or {}).get(path)
        if isinstance(text, str):
            return PlainTextResponse(text)
    raise HTTPException(404, "no diff stored for this file (binary, too large, unchanged, or not compared)")


@router.get("/jobs")
def list_jobs(request: Request, response: Response, limit: int = Query(50, ge=1, le=500),
              offset: int = Query(0, ge=0), kind: Optional[JobKind] = None,
              status: Optional[JobStatus] = None, host_id: Optional[int] = None,
              q: Optional[str] = Query(None, max_length=100)) -> list[dict]:
    """``q`` searches the job name (substring, case-insensitive) or the id ("12" / "#12").
    ``kind``/``status`` outside db.JOB_KINDS / JOB_STATUSES -> 422 (review F-35).
    ``waiting`` = a queued job held back because one of its hosts is busy (F-03).
    Header ``X-Total-Count`` = number of jobs matching the filters (the body stays a bare list)."""
    db = request.app.state.db
    filters = {"kind": kind, "status": status, "host_id": host_id, "q": q}
    rows = db.list_jobs(limit=limit, offset=offset, **filters)
    response.headers["X-Total-Count"] = str(db.count_jobs_filtered(**filters))
    runner = request.app.state.runner
    for row in rows:
        row["waiting_for"] = runner.waiting_for(row["id"]) if row["status"] == "queued" else []
        row["waiting"] = bool(row["waiting_for"])
    return rows


@router.get("/jobs/{job_id}")
def get_job(job_id: int, request: Request) -> dict:
    db = request.app.state.db
    job = db.get_job(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    job["hosts"] = db.job_hosts(job_id)
    job["canceling"] = request.app.state.runner.is_canceling(job_id)
    # queued behind another job on the same host: [{"job_id", "host"}] (F-03)
    job["waiting_for"] = request.app.state.runner.waiting_for(job_id) if job["status"] == "queued" else []
    if job["kind"] == "patch":
        job["checkpoints"] = db.list_checkpoints(job_id)
        for cp in job["checkpoints"]:  # filesystem snapshot state for the Checkpoints panel
            fs = cp.get("fs_snapshot")
            if fs and fs.get("name") and not (fs.get("used_at") or fs.get("removed_at")) and cp["host_id"]:
                current = db.latest_fs_checkpoint(cp["host_id"])
                fs["current"] = bool(current and current["id"] == cp["id"])
                fs["replaced_by"] = current["job_id"] if current and current["id"] != cp["id"] else None
        job["rollbacks"] = [_link(r) for r in db.list_rollbacks(job_id)]
        job["rollback_available"], job["rollback_reason"] = rollback_availability(job, job["checkpoints"])
    elif job["kind"] in ("rollback", "etc-diff", "etc-restore"):
        source = db.get_job(job["source_job_id"]) if job.get("source_job_id") else None
        job["source_job"] = _link(source) if source else None
    if job["kind"] == "etc-diff":
        for row in job["hosts"]:  # diffs are fetched one file at a time (GET /jobs/{id}/etc-diff/{path})
            row["result"].pop("diffs", None)
    return job


@router.get("/jobs/{job_id}/events")
def job_events(job_id: int, request: Request, after_id: int = Query(0, ge=0)) -> list[dict]:
    """Stored events with id > after_id, oldest first, at most 20 000: page with the last id."""
    db = request.app.state.db
    if not db.get_job(job_id):
        raise HTTPException(404, "job not found")
    return db.list_events(job_id, after_id=after_id)


def _log_chunks(db, job_id: int):
    """The whole job log as text ("<ts> <stdout>" per event), read page by page (sync generator:
    Starlette runs it in the thread pool)."""
    after = 0
    while True:
        page = db.list_events(job_id, after_id=after, limit=EVENT_PAGE)
        if page:
            yield "".join(f"{ev['ts']} {ev['stdout']}\n" for ev in page).encode("utf-8")
            after = page[-1]["id"]
        if len(page) < EVENT_PAGE:
            return


@router.get("/jobs/{job_id}/log")
def job_log(job_id: int, request: Request) -> StreamingResponse:
    """Complete console log of a job as a text/plain download (review F-27: no event limit)."""
    db = request.app.state.db
    if not db.get_job(job_id):
        raise HTTPException(404, "job not found")
    return StreamingResponse(_log_chunks(db, job_id), media_type="text/plain; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="ansipatch-job-{job_id}.log"'})


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: int, request: Request) -> dict:
    """-> {"status": "canceled" (was queued) | "canceling" (running)}; 409 when the job already ended."""
    try:
        state = request.app.state.runner.cancel(job_id)
    except KeyError:
        raise HTTPException(404, "job not found")
    except JobFinished as exc:
        raise HTTPException(409, f"job #{job_id} already finished ({exc.status}) - nothing to cancel")
    return {"status": state}


def _same_origin(ws: WebSocket) -> bool:
    origin = ws.headers.get("origin")
    if not origin:
        return True  # non-browser client
    return urlparse(origin).netloc == ws.headers.get("host")


def _session_ok(ws: WebSocket) -> bool:
    user = user_from_connection(ws)
    return bool(user) and not user["must_change"]


async def _close(ws: WebSocket, code: int = 1000) -> None:
    try:
        await ws.close(code=code)
    except (WebSocketDisconnect, RuntimeError):  # Starlette 1.x raises WebSocketDisconnect after a client left
        pass


@ws_router.websocket("/ws/jobs/{job_id}")
async def job_stream(ws: WebSocket, job_id: int) -> None:
    """Replay stored events (page by page, all of them), then stream live ones until the job finishes.

    Messages: {"type": "event", id, ts, host, event_type, task, stdout},
              {"type": "host", host, status, error?}, {"type": "job", status, summary?},
              {"type": "gap"} (live messages were dropped for a slow client; the events after the
              last one sent were sent again from the database just before - reload the job state).
    Close codes: 4401 not signed in / session ended (checked again every WS_REVALIDATE_S) / password
    change pending / foreign Origin, 4404 unknown job. The socket is accepted first (review F-34):
    a close before accept() is an HTTP 403 for uvicorn and browsers only see code 1006."""
    user = await asyncio.to_thread(user_from_connection, ws)
    allowed = bool(user) and not user["must_change"] and _same_origin(ws)
    await ws.accept()
    if not allowed:
        await _close(ws, 4401)
        return
    db, hub = ws.app.state.db, ws.app.state.hub
    job = await asyncio.to_thread(db.get_job, job_id)
    if not job:
        await _close(ws, 4404)
        return
    queue = hub.subscribe(job_id)  # subscribe before the replay so nothing falls in between
    loop = asyncio.get_running_loop()

    async def wait_disconnect() -> None:
        try:
            while (await ws.receive())["type"] != "websocket.disconnect":
                pass
        except Exception:
            pass

    async def replay(after: int) -> int:
        """Send the stored events with id > after (review F-27: no 20 000 limit); returns the last id."""
        while True:
            page = await asyncio.to_thread(db.list_events, job_id, after, EVENT_PAGE)
            for event in page:
                await ws.send_json({"type": "event", **event})
                after = event["id"]
            if len(page) < EVENT_PAGE:
                return after

    reader = asyncio.create_task(wait_disconnect())
    getter: asyncio.Task | None = None
    code = 1000
    try:
        last_id = await replay(0)
        job = await asyncio.to_thread(db.get_job, job_id)
        await ws.send_json({"type": "job", "status": job["status"], "summary": job["summary"]})
        if job["status"] not in ACTIVE_JOB_STATUSES:
            return
        next_check = loop.time() + WS_REVALIDATE_S
        while True:
            if getter is None:
                getter = asyncio.create_task(queue.get())
            timeout = max(0.0, next_check - loop.time())
            done, _ = await asyncio.wait({getter, reader}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            if reader in done:
                return
            if getter in done:
                msg, getter = getter.result(), None
                if msg.get("type") == "gap":  # the hub dropped messages: resend from the database
                    last_id = await replay(last_id)
                    await ws.send_json(msg)
                    job = await asyncio.to_thread(db.get_job, job_id)
                    if job["status"] not in ACTIVE_JOB_STATUSES:  # its terminal message may be lost
                        await ws.send_json({"type": "job", "status": job["status"], "summary": job["summary"]})
                        return
                    continue
                if msg.get("type") == "event" and msg["id"] <= last_id:
                    continue  # already sent in the replay
                if msg.get("type") == "event":
                    last_id = msg["id"]
                await ws.send_json(msg)
                if msg.get("type") == "job" and msg.get("status") not in ACTIVE_JOB_STATUSES:
                    return
            if loop.time() >= next_check:  # review F-18: logout / password change / expiry ends the console
                if not await asyncio.to_thread(_session_ok, ws):
                    code = 4401
                    return
                next_check = loop.time() + WS_REVALIDATE_S
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        hub.unsubscribe(job_id, queue)
        reader.cancel()
        if getter is not None:
            getter.cancel()
        await _close(ws, code)
