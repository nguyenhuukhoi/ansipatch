"""Schedules (APScheduler 3.x): repeating (cron) and one-off (once_at), + daily housekeeping.

A one-off schedule (any kind; the only form a rollback can take, its source is one patch job) is
disabled once it fired, whatever the outcome; last_run_at / last_job_id / last_error stay for review.
It is claimed (enabled 1 -> 0, one UPDATE) BEFORE its job is queued: of a DateTrigger and a "Run now"
at the same moment only one queues a job, and a crash in between never runs it twice (review F-15).
"Run now" is refused while the schedule's previous job is still queued/running (F-13/F-15) or while
the same schedule is being fired.
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger

from .db import DB, iso, parse_ts

log = logging.getLogger("ansipatch.scheduler")

# Standard cron numbering: 0 (and 7) = Sunday. APScheduler numbers 0 = Monday, so numeric
# day-of-week fields are converted to names before reaching APScheduler.
DOW_NAMES = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"]


def _dow_number(token: str) -> int:
    token = token.strip().lower()
    if token[:3] in DOW_NAMES and token.isalpha():
        return DOW_NAMES.index(token[:3])
    if token.isdigit() and 0 <= int(token) <= 7:
        return int(token)
    raise ValueError(f"invalid day-of-week value {token!r}")


def convert_dow(field: str) -> str:
    """Translate a cron day-of-week field (0/7=Sun, ranges, lists, steps) into APScheduler names."""
    if field == "*":
        return "*"
    days: set[int] = set()
    for part in field.split(","):
        step = 1
        base = part
        if "/" in part:
            base, step_text = part.split("/", 1)
            if not step_text.isdigit() or int(step_text) < 1:
                raise ValueError(f"invalid step in day-of-week {part!r}")
            step = int(step_text)
        if base == "*":
            lo, hi = 0, 6
        elif "-" in base:
            a, b = base.split("-", 1)
            lo, hi = _dow_number(a), _dow_number(b)
            if lo == 7:
                lo = 0
            if lo > hi:
                raise ValueError(f"day-of-week range {base!r} goes backwards")
        else:
            lo = _dow_number(base)
            hi = 6 if "/" in part else lo  # "5/2" = from Friday every 2 days
        days.update(d % 7 for d in range(lo, hi + 1, step))
    if len(days) == 7:
        return "*"
    return ",".join(DOW_NAMES[d] for d in sorted(days))


def to_trigger(expr: str, timezone=None) -> CronTrigger:
    fields = expr.split()
    if len(fields) != 5:
        raise ValueError("cron needs 5 fields: minute hour day-of-month month day-of-week")
    minute, hour, dom, month, dow = fields
    if dom != "*" and dow != "*":
        raise ValueError("restrict either day-of-month or day-of-week, not both (cron would OR them)")
    return CronTrigger(minute=minute, hour=hour, day=dom, month=month, day_of_week=convert_dow(dow),
                       timezone=timezone)


NEVER_HORIZON = timedelta(days=5 * 366)  # a cron with no run in this window "never runs" (UI test B-10)
NEVER_RUNS = "this schedule never runs (no run time in the next 5 years)"


def validate_cron(expr: str, now: datetime | None = None) -> str | None:
    """Return an error message, or None when the expression is valid AND fires within NEVER_HORIZON
    (``0 6 31 2 *`` - February 31st - is syntactically fine but never fires, UI test B-10)."""
    try:
        trigger = to_trigger(expr)
    except (ValueError, TypeError) as exc:
        return f"invalid cron expression: {exc}"
    now = now or datetime.now(trigger.timezone)
    first = trigger.get_next_fire_time(None, now)
    if first is None or first - now > NEVER_HORIZON:
        return NEVER_RUNS
    return None


def next_runs(expr: str, count: int = 3, now: datetime | None = None, timezone=None) -> list[datetime]:
    trigger = to_trigger(expr, timezone=timezone)
    now = now or datetime.now(trigger.timezone)
    runs: list[datetime] = []
    previous = None
    for _ in range(count):
        nxt = trigger.get_next_fire_time(previous, now)
        if nxt is None:
            break
        runs.append(nxt)
        previous, now = nxt, nxt
    return runs


MISFIRE_GRACE_S = 3600


class ScheduleBusy(Exception):
    """"Run now" refused: the schedule's previous job is still active, it is being fired right now,
    or it is a one-off that already ran / is disabled."""


class Scheduler:
    def __init__(self, db: DB, runner, data_dir: Path):
        self.db = db
        self.runner = runner
        self.data_dir = Path(data_dir)
        self.sched = AsyncIOScheduler(job_defaults={"coalesce": True, "max_instances": 1,
                                                    "misfire_grace_time": MISFIRE_GRACE_S})
        self._guard = threading.Lock()
        self._firing: set[int] = set()  # schedules being fired now (APScheduler thread or a request)

    def start(self) -> None:
        self.sched.start()
        for s in self.db.list_schedules():
            self.sync(s["id"])
        self.sched.add_job(self._housekeeping, CronTrigger(hour=3, minute=17), id="housekeeping")

    def shutdown(self) -> None:
        if self.sched.running:
            self.sched.shutdown(wait=False)

    @staticmethod
    def _key(schedule_id: int) -> str:
        return f"schedule-{schedule_id}"

    def sync(self, schedule_id: int) -> None:
        """(Re)register one schedule after it was created, edited, toggled or deleted."""
        key = self._key(schedule_id)
        if self.sched.get_job(key):
            self.sched.remove_job(key)
        s = self.db.get_schedule(schedule_id)
        if not s or not s["enabled"]:
            return
        if s.get("once_at"):
            when = parse_ts(s["once_at"])
            if when < datetime.now(timezone.utc) - timedelta(seconds=MISFIRE_GRACE_S):
                # AnsiPatch was not running at that time (APScheduler would drop it silently)
                log.warning("one-off schedule %r missed its time %s - disabled", s["name"], s["once_at"])
                self.db.disable_schedule(schedule_id, f"missed: AnsiPatch was not running at {s['once_at']}")
                return
            trigger = DateTrigger(run_date=when)
        else:
            try:
                trigger = to_trigger(s["cron"])
            except ValueError as exc:
                log.error("schedule %s has an invalid cron %r: %s", schedule_id, s["cron"], exc)
                return
        self.sched.add_job(self.fire, trigger, args=[schedule_id], id=key, name=s["name"])

    def next_run(self, schedule_id: int) -> str | None:
        job = self.sched.get_job(self._key(schedule_id))
        return iso(job.next_run_time) if job and job.next_run_time else None

    def _enter(self, schedule_id: int) -> bool:
        with self._guard:
            if schedule_id in self._firing:
                return False
            self._firing.add(schedule_id)
            return True

    def _leave(self, schedule_id: int) -> None:
        with self._guard:
            self._firing.discard(schedule_id)

    def fire(self, schedule_id: int) -> int | None:
        """Queue the schedule's job now (APScheduler). Returns the job id; None when nothing was queued -
        the reason is stored in last_error (no host matched, a rollback that is not possible any more),
        or logged (a one-off already consumed, the same schedule being fired right now)."""
        if not self._enter(schedule_id):
            log.warning("schedule %s is being fired already - skipped", schedule_id)
            return None
        try:
            return self._fire(schedule_id)
        finally:
            self._leave(schedule_id)

    def run_now(self, schedule_id: int) -> int | None:
        """"Run now" from the UI. KeyError = unknown schedule; ScheduleBusy = refused (409)."""
        if not self._enter(schedule_id):
            raise ScheduleBusy("this schedule is being started right now")
        try:
            s = self.db.get_schedule(schedule_id)
            if not s:
                raise KeyError(schedule_id)
            if s.get("once_at") and not s["enabled"]:
                raise ScheduleBusy("this one-off schedule already ran or is disabled"
                                   + (f" (job #{s['last_job_id']})" if s.get("last_job_id") else "")
                                   + " - create a new one")
            last = self.db.get_job(s["last_job_id"]) if s.get("last_job_id") else None
            if last and last["status"] in ("queued", "running"):
                raise ScheduleBusy(f"job #{last['id']} of this schedule is still {last['status']} - "
                                   "wait until it finished or cancel it")
            return self._fire(schedule_id)
        finally:
            self._leave(schedule_id)

    def _fire(self, schedule_id: int) -> int | None:
        from .rollback import RollbackError
        from .runner import NoTargets

        s = self.db.get_schedule(schedule_id)
        if not s:
            return None
        once = bool(s.get("once_at"))
        if once and not self.db.claim_once_schedule(schedule_id):
            log.warning("one-off schedule %r was already consumed (disabled) - not fired again", s["name"])
            return None
        trigger = f"schedule:{s['name']}"
        job_id, error = None, None
        try:
            if s["kind"] == "rollback":
                if not s.get("source_job_id"):
                    raise RollbackError(400, "the patch job to roll back no longer exists")
                job_id, _ = self.runner.submit_rollback(s["source_job_id"], s["params"], trigger=trigger, strict=False)
            else:
                job_id = self.runner.submit(s["kind"], s["params"], trigger=trigger)
        except NoTargets:
            error = "no host matches the schedule's targets"
        except RollbackError as exc:
            error = exc.message
        except Exception as exc:  # never let one schedule break the scheduler thread
            log.exception("schedule %r failed to fire", s["name"])
            error = f"internal error: {exc}"
        if error:
            log.warning("schedule %r fired but queued no job: %s", s["name"], error)
        self.db.mark_schedule_run(schedule_id, job_id, error=error, disable=once)
        if once:
            self.sync(schedule_id)  # removes it from APScheduler (a manual "run now" of a one-off)
        return job_id

    def _housekeeping(self) -> None:
        run_housekeeping(self.db, self.data_dir)


def run_housekeeping(db: DB, data_dir: Path) -> dict:
    """Daily cleanup: old jobs (+ run dirs and archives) and old checkpoints (+ /etc archives)."""
    from .checkpoints import remove_checkpoint_files
    from .runner import remove_job_dirs

    settings = db.get_settings()
    job_days = int(settings["job_retention_days"])
    cp_days = int(settings["checkpoint_retention_days"])
    # Checkpoints first: a job whose last checkpoint expires tonight can go tonight too. Both skip
    # what queued/running jobs, enabled schedules and pending cleanups still need (review F-07).
    pruned = db.purge_checkpoints(cp_days)
    remove_checkpoint_files(data_dir, pruned)
    if pruned:
        log.info("housekeeping: removed %d checkpoints older than %d days", len(pruned), cp_days)
    purged = db.purge_jobs(job_days, cp_days)  # remaining checkpoints of purged jobs go with them (CASCADE)
    remove_job_dirs(data_dir, purged)
    if purged:
        log.info("housekeeping: removed %d jobs older than %d days", len(purged), job_days)
    return {"jobs": purged, "checkpoints": [r["id"] for r in pruned]}
