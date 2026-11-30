"""Settings + system information."""
from __future__ import annotations

import os
import shutil
import sys
from importlib import metadata
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from .. import __version__, netinfo
from ..models import SettingsIn

router = APIRouter(tags=["settings"])


@router.get("/settings")
def get_settings(request: Request) -> dict:
    return request.app.state.db.get_settings()


@router.put("/settings")
def update_settings(body: SettingsIn, request: Request) -> dict:
    changes = body.model_dump(exclude_none=True)
    key_path = changes.get("ssh_key_path", "").strip()
    if "ssh_key_path" in changes:
        changes["ssh_key_path"] = key_path
        if key_path and not os.path.isfile(os.path.expanduser(key_path)):
            raise HTTPException(400, f"SSH key file not found on the AnsiPatch server: {key_path}")
    result = request.app.state.db.update_settings(changes)
    request.app.state.runner.wake()  # max_concurrent_jobs may have changed
    return result


def _version(dist: str) -> str | None:
    try:
        return metadata.version(dist)
    except metadata.PackageNotFoundError:
        return None


@router.get("/system")
def system_info(request: Request) -> dict:
    search_path = os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("PATH", "")])
    return {
        "version": __version__,
        "python": sys.version.split()[0],
        "data_dir": str(request.app.state.data_dir),
        "ansible_runner": _version("ansible-runner"),
        "ansible_core": _version("ansible-core"),
        "ansible_playbook": shutil.which("ansible-playbook", path=search_path),
        # this server's IPv4/IPv6 addresses (hosts with one of them have is_server: true, UI test UM-5)
        "local_addresses": netinfo.local_addresses(),
    }
