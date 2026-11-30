"""Job names: user-given (cleaned) or generated from the job's kind, options and targets.

Examples
    Security patch · lab-netbox          Scan · all hosts
    Patch (3 pkgs) · lab +2 hosts        Rollback of #6 · lab-netbox
    Reboot · 2 hosts                     Daily scan (all hosts)   <- schedule-triggered

Pure functions (no DB import): used by db.create_job and by the v2 -> v3 backfill.
"""
from __future__ import annotations

from typing import Any

NAME_MAX = 100
SEP = " · "
KIND_WORDS = {"scan": "scan", "patch": "patch", "rollback": "rollback", "reboot": "reboot",
              "etc-diff": "/etc", "etc-restore": "/etc"}


def clean_name(value: Any) -> str | None:
    """Trim + collapse whitespace; None when empty. Raises ValueError when longer than NAME_MAX."""
    if value is None:
        return None
    text = " ".join(str(value).split())
    if not text:
        return None
    if len(text) > NAME_MAX:
        raise ValueError(f"name must be at most {NAME_MAX} characters (got {len(text)})")
    return text


def _truncate(text: str) -> str:
    return text if len(text) <= NAME_MAX else text[: NAME_MAX - 1].rstrip() + "…"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def kind_label(kind: str, params: dict, source_job_id: int | None = None) -> str:
    """"Security patch", "Patch (3 pkgs, dry run)", "Rollback of #6", "Scan", "Reboot"."""
    params = params or {}
    extras: list[str] = []
    if kind == "patch":
        mode = params.get("mode", "security")
        if mode == "security":
            base = "Security patch"
        elif mode == "all":
            base = "Full patch"
        else:
            base = "Patch"
            pkgs = list(params.get("packages") or [])
            extras.append(", ".join(pkgs) if 0 < len(pkgs) <= 2 else f"{len(pkgs)} pkgs")
    elif kind == "rollback":
        src = source_job_id or params.get("source_job_id")
        base = f"Rollback of #{src}" if src else "Rollback"
    elif kind == "etc-diff":
        base = "Compare /etc"
        if params.get("checkpoint_id"):
            extras.append(f"checkpoint {params['checkpoint_id']}")
    elif kind == "etc-restore":
        base = "Restore /etc"
        extras.append(_plural(len(params.get("files") or []), "file"))
    else:
        base = kind.capitalize() if kind else "Job"
    if kind in ("patch", "rollback") and params.get("dry_run"):
        extras.append("dry run")
    return base + (f" ({', '.join(extras)})" if extras else "")


def targets_label(params: dict, hosts: list[dict]) -> str:
    """"all hosts", "lab-netbox", "3 hosts", "lab", "lab, web +1 host", "lab +2 groups"."""
    params = params or {}
    if params.get("all_hosts"):
        return "all hosts"
    groups = [g for g in (params.get("groups") or []) if g]
    if groups:
        label = ", ".join(groups[:2]) + (f" +{_plural(len(groups) - 2, 'group')}" if len(groups) > 2 else "")
        wanted = set(params.get("hosts") or [])
        extra = [h for h in hosts if h.get("id") in wanted and not set(h.get("groups") or []) & set(groups)]
        return label + (f" +{_plural(len(extra), 'host')}" if extra else "")
    if len(hosts) == 1:
        return hosts[0]["name"]
    return _plural(len(hosts), "host")


def auto_job_name(kind: str, params: dict, hosts: list[dict], trigger: str | None = "manual",
                  source_job_id: int | None = None) -> str:
    """Descriptive default name. ``hosts`` = the job's hosts as dicts with id, name and (optionally) groups."""
    label = kind_label(kind, params, source_job_id)
    if trigger and trigger.startswith("schedule:"):
        schedule = trigger.split(":", 1)[1].strip()
        if schedule:
            word = KIND_WORDS.get(kind, kind)
            return _truncate(schedule if word in schedule.lower() else f"{schedule}{SEP}{label}")
    return _truncate(f"{label}{SEP}{targets_label(params, hosts)}")
