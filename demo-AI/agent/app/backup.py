"""Online SQLite snapshots and a restore rehearsal for the agent database only."""

from __future__ import annotations

import argparse
import os
import re
import sqlite3
import sys
import tempfile
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy.engine import make_url

from .config import get_settings

REQUIRED_TABLES = {"company_goals", "work_packets", "bridge_sessions", "operations_runs"}


def verify(db: sqlite3.Connection) -> None:
    if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
        raise ValueError("Database integrity check failed.")
    tables = {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not REQUIRED_TABLES.issubset(tables):
        raise ValueError("This is not a supported agent database.")


def restore_fences(db: sqlite3.Connection) -> None:
    """Do not trust old worker leases or repeat release requests after a restore."""
    with db:
        db.execute("UPDATE bridge_sessions SET status='offline'")
        db.execute(
            """UPDATE work_packets SET
               payload=json_set(COALESCE(payload, '{}'), '$._lease', NULL),
               updated_at='1970-01-01 00:00:00.000000' WHERE status='claimed'"""
        )
        db.execute(
            """UPDATE operations_runs SET state='interrupted', active_key=NULL,
               finished_at=?, options=json_remove(COALESCE(options, '{}'), '$.lease'),
               evidence=json_set(COALESCE(evidence, '{}'), '$.message',
               'Restored from backup. Reconcile actual Cloud Run state before issuing a new request.')
               WHERE kind='release' AND state IN ('queued', 'running')""",
            (datetime.now(timezone.utc).isoformat(sep=" "),),
        )


def copy_db(source: Path, destination: Path, *, restoring: bool = False) -> Path:
    source = source.resolve(strict=True)
    if not source.is_file():
        raise ValueError("Source database must be a regular file.")
    if os.path.lexists(destination):
        raise FileExistsError("Destination exists; this command never overwrites a database.")
    folder = destination.parent.resolve(strict=True)
    destination = folder / destination.name
    with tempfile.NamedTemporaryFile(dir=folder, prefix=".agent-snapshot-", delete=False) as temp:
        scratch = Path(temp.name)
    deadline = time.monotonic() + 120

    def progress(_state, _remaining, _total):
        if time.monotonic() >= deadline:
            raise TimeoutError("Snapshot did not complete in two minutes.")

    try:
        with closing(sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True, timeout=5)) as active:
            with closing(sqlite3.connect(scratch)) as snapshot:
                active.backup(snapshot, pages=128, progress=progress, sleep=0.1)
                verify(snapshot)
                if restoring:
                    restore_fences(snapshot)
                    verify(snapshot)
                if snapshot.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                    raise ValueError("Could not produce a standalone database file.")
        with scratch.open("rb") as handle:
            os.fsync(handle.fileno())
        os.link(scratch, destination)  # Atomic publish without replacing an existing file.
        if os.name == "posix":
            directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        return destination
    finally:
        scratch.unlink(missing_ok=True)


def active_db() -> Path:
    url = make_url(get_settings().database_url)
    if url.drivername != "sqlite" or not url.database or url.database == ":memory:" or url.query:
        raise ValueError("This command supports the agent's file-backed SQLite deployment only.")
    return Path(url.database)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_subparsers(dest="action", required=True)
    backup = action.add_parser("backup")
    backup.add_argument("--directory", type=Path, default=get_settings().data_path / "backups")
    backup.add_argument("--keep", type=int, choices=range(1, 366), metavar="1..365")
    restore = action.add_parser("restore")
    restore.add_argument("snapshot", type=Path)
    restore.add_argument("destination", type=Path)
    args = parser.parse_args()
    try:
        if args.action == "restore":
            print(copy_db(args.snapshot, args.destination, restoring=True))
        else:
            args.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            name = datetime.now(timezone.utc).strftime("agent-%Y%m%dT%H%M%S%fZ.db")
            print(copy_db(active_db(), args.directory / name))
            if args.keep:
                snapshots = sorted(
                    (path for path in args.directory.iterdir() if re.fullmatch(r"agent-\d{8}T\d{12}Z\.db", path.name)
                     and not path.is_symlink() and path.is_file()),
                    reverse=True,
                )
                for expired in snapshots[args.keep:]:
                    expired.unlink()
        return 0
    except (OSError, sqlite3.Error, ValueError) as exc:
        print(f"Agent database {args.action} failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
