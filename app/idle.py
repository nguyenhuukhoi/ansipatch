"""Deploy check: is AnsiPatch idle? ``python -m app.idle [--data-dir DIR]``

Reads the SQLite database directly (read-only, no login, no running service needed) and lists the
jobs that are queued or running. Exit code 0 = idle, safe to restart the service; 1 = busy (a
restart would interrupt the running jobs); 2 = the database could not be read.

    python -m app.idle && sudo systemctl restart ansipatch
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
ACTIVE = ("queued", "running")


def default_data_dir() -> Path:
    """Same rule as app.main.default_data_dir (not imported: that would build the whole app)."""
    return Path(os.environ.get("ANSIPATCH_DATA_DIR") or BASE_DIR / "data")


def active_jobs(db_path: Path) -> list[dict]:
    """Queued/running jobs, oldest first. A missing database has no job (fresh install)."""
    if not db_path.is_file():
        return []
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    try:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT id, kind, status, name, trigger, created_at, started_at FROM jobs "
            "WHERE status IN (?, ?) ORDER BY id", ACTIVE).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.idle",
                                     description="exit 0 when no AnsiPatch job is queued or running")
    parser.add_argument("--data-dir", type=Path, default=None,
                        help="AnsiPatch data directory (default: $ANSIPATCH_DATA_DIR or ./data)")
    parser.add_argument("-q", "--quiet", action="store_true", help="print nothing when idle")
    args = parser.parse_args(argv)
    db_path = (args.data_dir or default_data_dir()) / "ansipatch.db"
    try:
        jobs = active_jobs(db_path)
    except sqlite3.Error as exc:
        print(f"cannot read {db_path}: {exc}", file=sys.stderr)
        return 2
    if not jobs:
        if not args.quiet:
            print(f"idle: no queued or running job ({db_path})")
        return 0
    print(f"BUSY: {len(jobs)} job(s) queued or running - do not restart AnsiPatch now")
    for j in jobs:
        since = j["started_at"] or j["created_at"]
        print(f"  #{j['id']} {j['status']:<7} {j['kind']:<8} since {since} ({j['trigger']}) {j['name']}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
