"""One-shot cutover. No writes or restarts during a committed series, no automatic retry after a failed migration."""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapters.sregym import SREGym
from providers.yandex import available
from runner.service import PIN
from storage.archive import hashes
from workspace import ACTIVE

APP = Path(__file__).resolve().parents[1]

HOME = Path.home()
R = HOME / ".local/share/sre-research"
V = R / "releases/r1"
DATA = R / "data"
LEGACY = Path("/opt/sregym")
OLD = "sre-research-studio.service"
API = "sre-research-r1-api.service"
WORKER = "sre-research-r1-worker.service"
DB = DATA / "workspace.sqlite3"
INITIAL = V / "initial-backup"
LIVE = V / "live"
READY = V / "verified"
BLOCKED = V / "blocked"
EXTRAS = (
    ".deployment",
    ".tools",
    "Dockerfile.candidate",
    "agent-registration.yaml",
    "agent-status",
    "build-candidate.sh",
    "candidate.json",
    "clients/yandex_sre",
    "enable-yandex-provider.py",
    "experiments",
    "probe-container.py",
    "run-yandex",
    "run-yandex.sh",
    "stand",
    "stand-status",
)
TRACKED = ("agents.yaml", "sregym/service/mcp_server.py", "sregym/service/provider_endpoints.py")


def run(*cmd, **kwargs):
    return subprocess.run(cmd, check=True, timeout=240, **kwargs)


def system(*args):
    run("systemctl", "--user", *args)


def git(*args):
    return subprocess.check_output(["git", "-C", LEGACY, *args], timeout=30)


def active(db):
    return any(
        json.loads(row[0]).get("state") in ACTIVE
        for t in ("jobs", "runs")
        for row in db.execute(f"SELECT data FROM {t}")
    )


def idle(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return not active(db)


def freeze(path, stop):
    # The legacy API commits enqueues atomically. Hold the writer reservation across the idle check and stop.
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=15)) as db:
        db.execute("BEGIN IMMEDIATE")
        if active(db):
            return False
        stop()
        db.rollback()
    return True


def compatible():
    initial = Path(INITIAL.read_text().strip())
    if (
        git("rev-parse", "HEAD").decode().strip() != PIN
        or git("diff", "HEAD") != (initial / "legacy.patch").read_bytes()
    ):
        raise ValueError("Unexpected local changes")
    if git("diff", "--cached", "--name-only"):
        raise ValueError("Staged changes")
    if not available().get("default") or len(SREGym().problems) != 17:
        raise RuntimeError("Stand or profile unavailable")
    run("docker", "exec", "sre-research-r1-db", "pg_isready", "-U", "research")
    system("is-active", "--quiet", OLD)


def backup(folder):
    with (
        closing(sqlite3.connect(DB.as_uri() + "?mode=ro", uri=True)) as src,
        closing(sqlite3.connect(folder / "workspace.sqlite3")) as target,
    ):
        src.backup(target)
        if active(target) or target.execute("pragma integrity_check").fetchone()[0] != "ok":
            raise ValueError("Unsafe snapshot")
    for source, name in ((LEGACY / "results", "results"), (DATA / "runs", "logs")):
        old = hashes(source)
        shutil.copytree(source, folder / name, symlinks=True)
        if old != hashes(folder / name) or old != hashes(source):
            raise ValueError("Backup integrity failure")
        (folder / (name + ".sha256.json")).write_text(json.dumps(old, sort_keys=True))
    run("tar", "-cf", folder / "research.tar", "-C", R, "app", "-C", HOME, ".config/systemd/user/" + OLD)
    run(
        "tar",
        "-cf",
        folder / "stand.tar",
        "--exclude=.git",
        "--exclude=.venv",
        "--exclude=results",
        "--exclude=.tools",
        "--exclude=__pycache__",
        "-C",
        LEGACY,
        ".",
    )
    for name in ("research.tar", "stand.tar"):
        run("tar", "tf", folder / name, stdout=subprocess.DEVNULL)
    (folder / "legacy.patch").write_bytes(git("diff", "HEAD"))
    with (folder / "images.txt").open("xb") as out:
        run("docker", "images", "--no-trunc", "--format", "{{.Repository}}:{{.Tag}} {{.ID}}", stdout=out)


def clean_legacy(folder):
    """Move add-ons without deleting them. Keep the public reports and original .venv in place."""
    if git("diff", "HEAD") != (folder / "legacy.patch").read_bytes():
        raise ValueError("Installation changed")
    for item in (*TRACKED, *EXTRAS):
        source = LEGACY / item
        dest = folder / "legacy-tree" / item
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not (source.exists() or source.is_symlink()):
            raise ValueError("Missing original file")
        if item in TRACKED:
            replacement = folder / "upstream" / item
            replacement.parent.mkdir(parents=True, exist_ok=True)
            replacement.write_bytes(git("show", "HEAD:" + item))
            shutil.copymode(source, replacement)
        source.rename(dest)
        if item in TRACKED:
            replacement.rename(source)
    if git("status", "--porcelain"):
        raise RuntimeError("Expected unmodified upstream checkout")


def restore_legacy(folder):
    for item in reversed((*TRACKED, *EXTRAS)):
        dest = LEGACY / item
        src = folder / "legacy-tree" / item
        if not src.exists() and not src.is_symlink():
            continue
        if dest.exists() or dest.is_symlink():
            if item not in TRACKED or dest.read_bytes() != git("show", "HEAD:" + item):
                raise ValueError("Conflict on rollback")
        src.replace(dest)


def migration(folder):
    for mode in ("check", "production", "verify"):
        run(sys.executable, "-B", APP / "deploy/migrate.py", mode, folder)
    with (folder / "research.pg").open("xb") as out:
        run(
            "docker", "exec", "sre-research-r1-db", "pg_dump", "-U", "research", "-Fc", "research", stdout=out
        )
    with (folder / "research.pg").open("rb") as stream:
        run(
            "docker",
            "exec",
            "-i",
            "sre-research-r1-db",
            "pg_restore",
            "-l",
            stdin=stream,
            stdout=subprocess.DEVNULL,
        )


def switch():
    import fcntl

    if LIVE.exists() or READY.exists() or BLOCKED.exists():
        return
    if not idle(DB):
        print("Active job, continuing legacy service")
        return
    compatible()
    folder = Path(tempfile.mkdtemp(prefix="r1-final.", dir=R / "backups"))
    with (LEGACY / ".deployment/research.lock").open("a") as cluster:
        fcntl.flock(cluster, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            if not freeze(DB, lambda: system("stop", OLD)):
                return
            backup(folder)
            migration(folder)
            clean_legacy(folder)
            READY.write_text(str(folder))
            system("start", API)
            run(sys.executable, "-B", APP / "deploy/check_api.py", "production", folder)
            system("start", WORKER)
            run(sys.executable, "-B", APP / "deploy/check_api.py", "production", folder, "worker")
            system("enable", API, WORKER)
            system("disable", OLD)
            LIVE.write_text(str(folder))
            print("Migration verified, write access enabled", folder)
        except Exception:
            BLOCKED.write_text(str(folder))
            if not LIVE.exists():
                try:
                    system("disable", "--now", WORKER, API)
                finally:
                    READY.unlink(missing_ok=True)
                    restore_legacy(folder)
                    system("enable", "--now", OLD)
            raise
    if LIVE.exists():
        system("disable", "--now", "sre-research-r1-preview.service")
        system("disable", "--now", "sre-research-r1-switch.timer")


if __name__ == "__main__":
    import fcntl

    os.umask(0o077)
    with (V / "migration.lock").open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        switch()
