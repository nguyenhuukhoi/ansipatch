"""FastAPI application factory, static UI and a tiny CLI (``python -m app.main reset-password``)."""
from __future__ import annotations

import argparse
import logging
import os
import stat
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders

from . import __version__, auth, routes
from .db import DB
from .runner import EventHub, JobRunner
from .scheduler import Scheduler

BASE_DIR = Path(__file__).resolve().parent.parent
ANSIBLE_DIR = BASE_DIR / "ansible"
STATIC_DIR = BASE_DIR / "static"


VERSION_PLACEHOLDER = "__ANSIPATCH_VERSION__"

# Everything the UI needs comes from this origin: no inline script/style, no CDN, no framing.
# connect-src 'self' also covers the same-origin ws:// / wss:// job console (CSP Level 3).
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; "
    "connect-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
)
SECURITY_HEADERS = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


class SecurityHeadersMiddleware:
    """Adds SECURITY_HEADERS to every HTTP response (UI, static files, API, errors) and
    ``Cache-Control: no-store`` to the API: its answers (host data, /etc archives) must not be
    cached. Pure ASGI, so file responses keep streaming and WebSockets pass through untouched."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        no_store = scope["path"].startswith("/api/") or scope["path"] == "/openapi.json"

        async def send_with_headers(message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers[name] = value
                if no_store:
                    headers["Cache-Control"] = "no-store"
            await send(message)

        await self.app(scope, receive, send_with_headers)


class RevalidatedStaticFiles(StaticFiles):
    """/static with ``Cache-Control: no-cache``: browsers keep the files but revalidate them
    (ETag -> 304), so a deploy is picked up without Ctrl+F5. index.html adds ?v=<version> too."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


def default_data_dir() -> Path:
    return Path(os.environ.get("ANSIPATCH_DATA_DIR") or BASE_DIR / "data")


DATA_DIR_MODE = 0o700  # the data dir holds password/session hashes, /etc archives and /etc diffs
DB_FILE_MODE = 0o600   # ansipatch.db and its sidecars (-wal, -shm, backups named ansipatch.db.*)
log = logging.getLogger("ansipatch.main")


def secure_data_dir(data_dir: Path, posix: bool | None = None) -> list[str]:
    """chmod the data dir to 0700 and every ``ansipatch.db*`` file to 0600 (F-02).

    Installations made before 2.7 created them with the umask (0755/0644): other local users could
    read the database, which holds /etc diffs (shadow lines, private keys). Returns the paths whose
    mode changed. Never raises: on a non-POSIX system (Windows dev box) or when chmod fails it
    logs a warning and the server starts anyway."""
    if posix is None:
        posix = os.name == "posix"
    if not posix:
        log.warning("data dir %s: file permissions are not enforced on this platform (%s)", data_dir, os.name)
        return []
    changed: list[str] = []
    targets = [(data_dir, DATA_DIR_MODE)] + [(p, DB_FILE_MODE) for p in sorted(data_dir.glob("ansipatch.db*"))
                                              if p.is_file() and not p.is_symlink()]
    for path, mode in targets:
        try:
            if stat.S_IMODE(path.stat().st_mode) != mode:
                os.chmod(path, mode)
                changed.append(str(path))
        except OSError as exc:
            log.warning("cannot restrict the permissions of %s to %o: %s", path, mode, exc)
    return changed


def open_db(data_dir: Path) -> DB:
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "jobs").mkdir(exist_ok=True)
    changed = secure_data_dir(data_dir)  # before opening: SQLite gives new -wal/-shm the db file's mode
    db = DB(str(data_dir / "ansipatch.db"))
    db.init_schema()
    if os.name == "posix":  # sidecars created just now
        changed += [p for p in secure_data_dir(data_dir) if p not in changed]
    if changed:
        log.warning("restricted permissions (dir %o, files %o) of: %s", DATA_DIR_MODE, DB_FILE_MODE,
                    ", ".join(changed))
    return db


def _setup_logging() -> None:
    logger = logging.getLogger("ansipatch")
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False


def create_app(data_dir: str | Path | None = None) -> FastAPI:
    data_path = Path(data_dir) if data_dir else default_data_dir()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        _setup_logging()
        db = open_db(data_path)
        auth.ensure_admin(db)
        hub = EventHub()
        runner = JobRunner(db, data_path, ANSIBLE_DIR, hub)
        scheduler = Scheduler(db, runner, data_path)
        app.state.db, app.state.hub, app.state.runner = db, hub, runner
        app.state.scheduler, app.state.data_dir = scheduler, data_path
        await runner.start()
        scheduler.start()
        try:
            yield
        finally:
            scheduler.shutdown()
            await runner.stop()
            db.close()

    # Swagger/ReDoc pull assets from a CDN, which is unreachable behind the lab proxy. The schema
    # itself is served below behind the login, like the rest of the API (FastAPI's default is public).
    app = FastAPI(title="AnsiPatch", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None,
                  openapi_url=None)
    app.add_middleware(SecurityHeadersMiddleware)
    app.state.login_throttle = auth.LoginThrottle()
    app.include_router(auth.router)
    app.include_router(routes.api)
    app.include_router(routes.ws)
    app.mount("/static", RevalidatedStaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/", include_in_schema=False)
    def index() -> HTMLResponse:
        # read per request: a static-only update needs no restart; ?v= busts caches on every release
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8").replace(VERSION_PLACEHOLDER, __version__)
        return HTMLResponse(html, headers={"Cache-Control": "no-cache"})

    @app.get("/openapi.json", include_in_schema=False, dependencies=[Depends(auth.require_user)])
    def openapi_schema() -> dict:
        return app.openapi()

    return app


app = create_app()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m app.main", description="AnsiPatch maintenance commands")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("reset-password", help="generate a new admin password (printed once)")
    args = parser.parse_args(argv)
    if args.command == "reset-password":
        db = open_db(default_data_dir())
        try:
            auth.reset_admin_password(db)
        finally:
            db.close()


if __name__ == "__main__":
    main()
