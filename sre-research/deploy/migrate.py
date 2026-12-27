"""Migrate a sealed snapshot. Never initialize a legacy Workspace on the live database."""

import hashlib
import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from alembic import command
from alembic.config import Config
from dotenv import load_dotenv
from sqlalchemy import func, select

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from auth import set_user
from database import MODELS, Archive, Attempt, Database, Experiment, one
from manage import IMPORT_ORDER, import_workspace
from schemas import Snapshot
from storage.archive import archive_history, verified
from workspace import Workspace

APP = Path(__file__).resolve().parents[1]

ROOT = Path.home() / ".local/share/sre-research"


def check(database, snapshot, home):
    totals = {}
    with (
        closing(sqlite3.connect(snapshot.as_uri() + "?mode=ro", uri=True)) as old,
        database.session(False) as db,
    ):
        for table in IMPORT_ORDER:
            records = old.execute(f"SELECT id,data FROM {table} ORDER BY id").fetchall()
            totals[table] = len(records)
            if db.scalar(select(func.count()).select_from(MODELS[table])) != len(records):
                raise ValueError(f"{table} counter mismatch")
            for key, raw in records:
                new = one(db, table, key)
                for k, v in json.loads(raw).items():
                    if k == "plan" and v:
                        if any(new[k].get(field) != value for field, value in v.items()):
                            raise ValueError(f"plan mismatch in {table} {key}")
                    elif new.get(k) != v:
                        raise ValueError(f"{table} {key} {k} mismatch")
        attempts = db.scalar(select(func.count()).select_from(Attempt))
        if attempts != sum(len(json.loads(r[0])["items"]) for r in old.execute("SELECT data FROM runs")):
            raise ValueError("attempt counter mismatch")
        totals["attempts"] = attempts
        archives = list(db.scalars(select(Archive)))
        for row in archives:
            verified(home, row)
        totals["archives"] = len(archives)
        totals["native_files"] = sum(r.content["files"] for r in archives)
        totals["requests"] = sum(r.content["requests"] for r in archives)
    Snapshot.model_validate(Workspace(database).state())
    return totals


def main():
    os.umask(0o077)
    mode = sys.argv[1]
    if mode not in ("preview", "production", "check", "verify"):
        raise ValueError("Invalid mode")
    work = Path(sys.argv[2]).resolve(strict=True)
    file = work / "workspace.sqlite3"
    preview = mode == "preview"
    name = "preview" if preview else "research"
    home = ROOT / ("preview" if preview else "private")
    if preview:
        os.environ["RESEARCH_PREVIEW"] = "1"
    load_dotenv(ROOT / "secure" / (name + ".env"), interpolate=False, override=True)
    database = Database()
    if database.engine.url.database != name or database.engine.url.host != "127.0.0.1":
        raise RuntimeError("Unexpected database")
    command.upgrade(Config(str(APP / "alembic.ini")), "head")
    if mode == "verify":
        print(check(database, file, home))
        return
    with database.session(False) as db:
        existing = db.scalar(select(func.count()).select_from(Experiment))
    if not existing:
        totals = import_workspace(database, file, check_only=True, preview=preview)
        print("trial", totals)
        if mode == "check":
            return
        import_workspace(database, file, preview=preview)
    elif mode == "check":
        raise ValueError("Destination is not empty")
    set_user(
        database, "admin", (ROOT / "secure/admin-password").read_text().strip(), "admin", create_only=True
    )
    result = archive_history(database, home, work / "results", work / "logs")
    verified_counts = check(database, file, home)
    print("verified", verified_counts, result)
    report = dict(
        counts=verified_counts, native=result, sqlite_sha256=hashlib.sha256(file.read_bytes()).hexdigest()
    )
    (work / (name + "-verified.json")).write_text(json.dumps(report, indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        # Private data may occur in validation exceptions. Only show field locations.
        import traceback

        traceback.print_tb(e.__traceback__)
        print(type(e).__name__)
        if hasattr(e, "errors"):
            print([(v["loc"], v["type"]) for v in e.errors()])
        elif type(e) is ValueError and str(e).endswith(("mismatch", "differs", "exists")):
            print(str(e)[:100])
        sys.exit(1)
