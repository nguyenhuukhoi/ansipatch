"""Host groups registry: hosts can only be put in groups that exist here (INI import creates them)."""
from __future__ import annotations

import sqlite3

from fastapi import APIRouter, HTTPException, Request

from ..db import DB
from ..models import GroupIn

router = APIRouter(tags=["groups"])


def _db(request: Request) -> DB:
    return request.app.state.db


def check_groups_exist(db: DB, groups: list[str]) -> None:
    """400 naming every group that has not been created."""
    unknown = sorted(set(groups) - db.group_names())
    if unknown:
        raise HTTPException(400, f"unknown group(s): {', '.join(unknown)} - create them first (Hosts > Groups)")


@router.get("/groups")
def list_groups(request: Request) -> list[dict]:
    """Groups with host_count and the schedules targeting them."""
    return _db(request).list_groups()


@router.post("/groups", status_code=201)
def create_group(body: GroupIn, request: Request) -> dict:
    db = _db(request)
    try:
        group_id = db.create_group(body.name, body.description)
    except sqlite3.IntegrityError:
        raise HTTPException(409, f"group {body.name!r} already exists")
    return db.get_group(group_id)


@router.put("/groups/{group_id}")
def update_group(group_id: int, body: GroupIn, request: Request) -> dict:
    """Rename / re-describe. Hosts and schedules follow the new name; job history keeps the old one."""
    db = _db(request)
    try:
        found = db.rename_group(group_id, body.name, body.description)
    except sqlite3.IntegrityError:
        raise HTTPException(409, f"group {body.name!r} already exists")
    if not found:
        raise HTTPException(404, "group not found")
    return db.get_group(group_id)


@router.delete("/groups/{group_id}")
def delete_group(group_id: int, request: Request) -> dict:
    """Delete a group and remove it from all its hosts. Schedules targeting it are reported (and flagged)."""
    db = _db(request)
    result = db.delete_group(group_id)
    if result is None:
        raise HTTPException(404, "group not found")
    result["schedules"] = db.schedules_by_group().get(result["name"], [])
    return dict(result, ok=True)
