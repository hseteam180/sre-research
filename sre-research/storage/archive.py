"""Private, verified, append-only archives. Keep the native directory name for the optimizer."""

import csv
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import select

from database import Archive, Problem, one
from metrics import digest, snapshot, verify_version
from server import SOURCE_NAME, read_snapshot

NATIVE = re.compile(r"[0-9]{4}_[0-9]{4}(?:_[0-9]+)?")


def hashes(folder):
    result = {}
    if not folder.is_dir() or folder.is_symlink():
        raise ValueError("Invalid archive root")
    for p in sorted(folder.rglob("*")):
        mode = p.lstat().st_mode
        if stat.S_ISDIR(mode):
            continue
        if not stat.S_ISREG(mode):
            raise ValueError("Invalid archive entry")
        with p.open("rb") as stream:
            result[str(p.relative_to(folder))] = hashlib.file_digest(stream, "sha256").hexdigest()
    return result


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + "\n")


def location(home, native, run_id):
    if not NATIVE.fullmatch(native):
        raise ValueError("Invalid native ID")
    return Path(home) / "storage" / ("experiments" if run_id else "history") / str(run_id or native)


def store_run(home, source, run=None, version=None, logs=None):
    """Stage in the same filesystem. Only publish after a byte-for-byte comparison."""
    native = source.name
    ident = run and run["id"]
    root = location(home, native, ident)
    root.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    source_hash = hashes(source)
    with tempfile.TemporaryDirectory(dir=root.parent) as temp:
        stage = Path(temp) / "stage"
        target = stage / "native" / native
        shutil.copytree(source, target, symlinks=True)
        if hashes(target) != source_hash or hashes(source) != source_hash:
            raise ValueError("Source changed during copy")
        summary = None
        items = []
        if (target / SOURCE_NAME).exists():
            try:
                report = snapshot(target)
                summary, items = report["summary"], report["items"]
            except (ValueError, TypeError, OSError, KeyError, csv.Error):
                if run and run["state"] == "done":
                    raise
        if run:
            if run["state"] == "done":
                if not version or summary != run["summary"] or items != run["items"]:
                    raise ValueError("Archive metrics or attempts differ")
                verify_version(target, version, read_snapshot(target / SOURCE_NAME)[2])
            write_json(
                stage / "configuration.json", dict(plan=run["plan"], configuration=run.get("configuration"))
            )
            write_json(
                stage / "agent.json",
                {
                    k: version[k]
                    for k in ("id", "agent", "model", "temperature", "max_tokens", "label", "sha", "method")
                },
            )
            (stage / "system_prompt.txt").write_text(version["prompt"])
            write_json(stage / "metrics.json", run["summary"])
            if logs and logs.is_dir():
                (stage / "execution").mkdir()
                for file in logs.iterdir():
                    if file.is_symlink():
                        raise ValueError("Execution symlink")
                    if file.is_file() and file.name != "transfer.tar.gz":
                        copy = stage / "execution" / file.name
                        shutil.copyfile(file, copy)
                        if (
                            hashlib.sha256(copy.read_bytes()).digest()
                            != hashlib.sha256(file.read_bytes()).digest()
                        ):
                            raise ValueError("Execution log copy mismatch")
        index = hashes(stage)
        write_json(stage / "manifest.json", index)
        checksum = digest((stage / "manifest.json").read_text())
        if root.exists():
            if hashes(root) != hashes(stage):
                raise ValueError("An archive with different contents exists")
        else:
            os.rename(stage, root)
    review = {}
    if run and run.get("configuration"):
        for setting in ("trace_days", "log_days", "artifact_days"):
            days = run["configuration"]["values"][setting]
            if days:
                review[setting] = (
                    (datetime.fromisoformat(run["ended"]) + timedelta(days=days)).date().isoformat()
                )
    return Archive(
        key="experiment-" + str(ident) if ident else "legacy-" + native,
        experiment=ident,
        content=dict(
            native=native,
            review=review,
            files=len(source_hash),
            sha256=checksum,
            summary=summary,
            items=[] if run else items,
            traces=sum(p.endswith("mini_sre_transcript.jsonl") for p in source_hash),
            requests=sum(p.endswith("/request.json") for p in source_hash),
        ),
    )


def verified(home, row):
    root = location(home, row.content["native"], row.experiment)
    manifest = root / "manifest.json"
    if manifest.is_symlink() or not manifest.is_file():
        raise Problem("Нет описи файлов архива")
    text = manifest.read_text()
    actual = hashes(root)
    actual.pop("manifest.json")
    if digest(text) != row.content["sha256"] or json.loads(text) != actual:
        raise Problem("Нарушена целостность архива. Проверьте резервную копию.")
    return root / "native" / row.content["native"]


def archive_history(database, home, results, old_logs):
    """Import every native folder, even incomplete pilots with no corresponding experiment."""
    from database import Experiment

    folders = {p.name: p for p in results.iterdir() if NATIVE.fullmatch(p.name)}
    with database.session() as db:
        linked = {}
        for obj in db.scalars(select(Experiment)):
            if not obj.native:
                continue
            if obj.native in linked or obj.native not in folders:
                raise ValueError("Missing or duplicate native ID")
            linked[obj.native] = one(db, "runs", obj.id)
        for native, folder in sorted(folders.items()):
            run = linked.get(native)
            version = one(db, "versions", run["version"]) if run else None
            row = store_run(home, folder, run, version, old_logs / str(run["id"]) if run else None)
            verified(home, row)
            existing = db.get(Archive, row.key)
            if (
                existing
                and dict({"review": {}, "items": row.content["items"]}, **existing.content) != row.content
            ):
                raise ValueError("Archive index conflict")
            db.merge(row)
    return dict(native=len(folders), linked=len(linked), unlinked=len(folders) - len(linked))
