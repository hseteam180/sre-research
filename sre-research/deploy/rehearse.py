"""Offline release rehearsal. No SREGym task, operator credentials, production DB writes or model calls."""

import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from alembic import command
from alembic.config import Config
from dotenv import load_dotenv
from sqlalchemy import select
from sqlalchemy.engine import make_url

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from adapters.sregym import SREGym
from database import Archive, Database, one
from deploy import switch
from deploy.migrate import check
from executor import evidence, optimizer
from manage import import_workspace
from storage.archive import NATIVE, archive_history, verified
from worker import ResearchWorker

APP = Path(__file__).resolve().parents[1]

R = switch.R
STAND = R / "stand"


def check_rollback(root, backup):
    old = root / "old"
    subprocess.run(["git", "clone", "-q", "--local", str(STAND / "sregym"), old], check=True)
    subprocess.run(["tar", "-xf", backup / "stand.tar", "-C", old], check=True)
    (old / ".tools").mkdir()
    rollback = root / "rollback"
    rollback.mkdir()
    with patch.object(switch, "LEGACY", old):
        diff = switch.git("diff", "HEAD")
        assert diff == (backup / "legacy.patch").read_bytes()
        (rollback / "legacy.patch").write_bytes(diff)
        before = switch.git("status", "--porcelain")
        switch.clean_legacy(rollback)
        assert not switch.git("status", "--porcelain")
        switch.restore_legacy(rollback)
        assert switch.git("status", "--porcelain") == before and switch.git("diff", "HEAD") == diff
    print("Checkout clean and restore verified")


def check_import(root, backup):
    # Rehearse a strictly inactive migration on a copy of the historical subset.
    # The independent preview check covers every row, including the active series.
    dbfile = root / "finished.sqlite3"
    shutil.copyfile(backup / "workspace.sqlite3", dbfile)
    stopped = []
    assert not switch.freeze(dbfile, lambda: stopped.append(True)) and not stopped
    with sqlite3.connect(dbfile) as old:
        old.execute("DELETE FROM runs WHERE json_extract(data,'$.state')='running'")
        old.execute("DELETE FROM jobs WHERE json_extract(data,'$.state')='running'")
    assert switch.freeze(dbfile, lambda: stopped.append(True)) and stopped == [True]
    load_dotenv(R / "secure/preview.env", interpolate=False, override=True)
    name = "rehearsal_" + os.urandom(6).hex()
    subprocess.run(["docker", "exec", "sre-research-r1-db", "createdb", "-U", "research", name], check=True)
    url = make_url(os.environ["DATABASE_URL"]).set(database=name)
    os.environ["DATABASE_URL"] = url.render_as_string(hide_password=False)
    command.upgrade(Config("alembic.ini"), "head")
    db = Database()
    import_workspace(db, dbfile, check_only=True)
    import_workspace(db, dbfile)
    archive_history(db, root / "private", backup / "results", backup / "logs")
    print("Rehearsal counters", check(db, dbfile, root / "private"))
    with db.session(False) as session:
        v = one(session, "versions", 2)
        archives = [
            verified(root / "private", session.scalar(select(Archive).filter_by(experiment=i)))
            for i in [2, 3]
        ]
    packet = optimizer.collect(archives, [], v["label"], v["sha"])
    payload, refs, traces = evidence(v["prompt"], packet)
    assert len(packet["traces"]) == 17 and traces and refs
    print("Offline optimizer input", len(packet["traces"]), len(traces), len(payload))
    return db


def check_run(root, db, backup):
    # Real SREGym capabilities, image build, runner protocol, PostgreSQL, collector and metrics.
    # Substitute only the long-running service entry point with a historical one-attempt fixture.
    isolated = root / "fixture"
    shutil.copytree(APP / "runner", isolated / "runner")
    (isolated / "tools").symlink_to(STAND / "tools")
    (isolated / "runtime").mkdir()
    for name in ("kubeconfig", "venv"):
        (isolated / "runtime" / name).symlink_to(STAND / "runtime" / name)
    subprocess.run(["git", "clone", "-q", "--local", STAND / "sregym", isolated / "sregym"], check=True)
    (isolated / "sregym/results").mkdir()
    (isolated / "runner/entry.py").write_text("""
import sys,shutil,json,csv
from pathlib import Path
params=json.loads(sys.stdin.readline())
assert params["auth"]["API_KEY"]=="fake-key" and params["target"]=="network_policy_block"
source=Path(__file__).resolve().parents[2]/'sample'
dest=Path("results/0101_0110")
shutil.copytree(source,dest)
print("Benchmark complete! Results for yandex_sre written to results/0101_0110/yandex_sre_ALL_results.csv")
""")
    with db.session(False) as session:
        native = one(session, "runs", 2)["native"]
    if not native or not NATIVE.fullmatch(native):
        raise ValueError("Invalid fixture ID in snapshot")
    shutil.copytree(backup / "results" / native, root / "sample")
    import csv

    for p in (root / "sample").rglob("*results.csv"):
        with p.open(newline="") as src:
            reader = csv.DictReader(src)
            rows = list(reader)
        with p.open("w", newline="") as out:
            w = csv.DictWriter(out, reader.fieldnames)
            w.writeheader()
            w.writerows([{k: v for k, v in row.items() if not k.startswith("research_")} for row in rows])
    with patch("adapters.sregym.SERVICE", str(isolated / "runner/service.py")):
        engine = SREGym()
    assert len(engine.problems) == 17
    worker = ResearchWorker(db, root / "private", {"sregym": engine})
    with (
        patch("worker.check_tls", return_value=True),
        patch("worker.available", return_value={"default": True}),
    ):
        worker.start()
    job = worker.action(
        "launch",
        dict(
            stand=1,
            version=2,
            target="network_policy_block",
            purpose="development",
            confirm=True,
            cycles=1,
            attempts=1,
        ),
    )
    with patch(
        "adapters.sregym.resolve",
        return_value=dict(API_KEY="fake-key", BASE_URL="https://example.invalid", PROJECT="fake"),
    ):
        worker.tick()
    run = worker.run(job["run"])
    if run["state"] != "done":
        raise RuntimeError("Rehearsal failed: " + str(run.get("error")))
    assert run["summary"] == worker.run(2)["summary"]
    assert run["configuration"]["stand"]["upstream"] == switch.PIN
    assert len(list((isolated / "runtime/jobs").glob("*/receipt.json"))) == 1
    print("Runner, image, collection, archive receipt and original E2E verified")
    db.engine.dispose()


def check_worker(root, db):
    from workspace import Workspace

    assert re.fullmatch("rehearsal_[a-f0-9]{12}", db.engine.url.database)
    env = dict(os.environ, RESEARCH_HOME=str(root / "private"))
    env.pop("RESEARCH_LEGACY_LOCK", None)
    env.pop("RESEARCH_PREVIEW", None)
    # This database has no active or queued work. Verify the actual standalone worker loop.
    with db.session() as session:
        from database import Worker

        status = session.get(Worker, "sregym")
        if status:
            status.heartbeat = 0
    proc = subprocess.Popen([sys.executable, "-B", "worker.py"], env=env)
    try:
        for i in range(50):
            state = Workspace(db).state()
            if state["worker"].get("credentials", {}).get("default"):
                break
            if proc.poll() is not None:
                raise RuntimeError("Worker startup failed")
            time.sleep(0.5)
        assert len(state["engines"]["sregym"]) == 17 and state["worker"]["tls"]
        print("Runner, standalone worker, PostgreSQL and TLS ready")
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=10)
        db.engine.dispose()


if __name__ == "__main__":
    os.umask(0o077)
    snapshot = Path(switch.INITIAL.read_text().strip())
    with tempfile.TemporaryDirectory(dir=switch.V) as folder:
        root = Path(folder)
        check_rollback(root, snapshot)
        db = check_import(root, snapshot)
        check_run(root, db, snapshot)
        check_worker(root, db)
        # Discard only the randomly named rehearsal database created above.
        if re.fullmatch(r"rehearsal_[0-9a-f]{12}", db.engine.url.database):
            subprocess.run(
                ["docker", "exec", "sre-research-r1-db", "dropdb", "-U", "research", db.engine.url.database],
                check=True,
            )
