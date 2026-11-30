"""HTTP/WebSocket routes. Every router here requires an authenticated session."""
from fastapi import APIRouter, Depends

from ..auth import require_user

from . import dashboard, groups, hosts, jobs, packages, schedules, settings

api = APIRouter(prefix="/api", dependencies=[Depends(require_user)])
for _module in (dashboard, groups, hosts, jobs, packages, schedules, settings):
    api.include_router(_module.router)

ws = jobs.ws_router  # WebSocket auth is checked inside the endpoint (cookies, origin)
