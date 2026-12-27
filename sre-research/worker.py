"""Single stand worker. Only this process needs the agent sources, Docker and AI Studio."""

import csv
import json
import logging
import os
import threading
import time
from pathlib import Path

from sqlalchemy import select, text

import configuration
from adapters.sregym import SREGym
from database import (
    Archive,
    Database,
    Job,
    Problem,
    Worker,
    all_rows,
    one,
    record,
    save,
)
from executor import EXPERIMENTS, optimizer, propose, templates
from inference import work_once
from metrics import digest, snapshot, verify_version
from providers.yandex import available, check_tls, describe
from server import SOURCE_NAME, iso_time, read_snapshot
from storage.archive import NATIVE, store_run, verified
from workspace import ACTIVE, Workspace, add_version, now


class ResearchWorker(Workspace):
    def __init__(self, database, path, engines=None):
        super().__init__(database)
        self.home = Path(path).resolve()
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        if engines is None:
            registry = self.home / "connections.json"
            paths = json.loads(registry.read_text()) if registry.exists() else {"sregym": "local"}
            engines = {key: SREGym(profile) for key, profile in paths.items()}
        self.engines = engines
        self.last_check = time.monotonic()
        self.probe = None
        self.make_catalog()

    def make_catalog(self):
        seen = set()
        for engine in self.engines.values():
            identity = getattr(engine, "info", {}).get("cluster_id")
            if identity and identity in seen:
                engine.problems = []
                engine.info.update(online=False, duplicate=True)
            if identity:
                seen.add(identity)
        self.catalog = {
            key: {
                "problems": engine.problems,
                "dataset_version": getattr(engine, "dataset_version", None)
                or digest(json.dumps(engine.problems)),
            }
            for key, engine in self.engines.items()
            if engine.problems
        }

    def start(self):
        # Called by the singleton worker only, after taking the stand process lock.
        with self.db() as db:
            if not all_rows(db, "templates"):
                self.seed(db)
            interrupted = set()
            for table in ("jobs", "runs"):
                for r in all_rows(db, table):
                    if r["state"] in ("running", "building", "optimizing") or (
                        table == "runs" and r["state"] == "queued" and r["job"] in interrupted
                    ):
                        if table == "jobs":
                            interrupted.add(r["id"])
                        save(
                            db,
                            table,
                            dict(
                                r,
                                state="failed",
                                ended=now(),
                                error="Исполнитель перезапустился. Сверьте стенд перед повторным запуском.",
                            ),
                        )
        self.heartbeat()

    def heartbeat(self):
        if time.monotonic() - self.last_check > 50:
            for engine in self.engines.values():
                if hasattr(engine, "info"):
                    engine.refresh()
            self.make_catalog()
            self.last_check = time.monotonic()
        with self.db(False) as db:
            profile = configuration.current(db)
        real = any(hasattr(e, "info") for e in self.engines.values())
        if (
            self.probe is None
            or profile["revision"] != self.probe[0]
            or time.monotonic() - self.probe[1] > 60
        ):
            self.probe = (profile["revision"], time.monotonic(), real and check_tls(profile["values"]))
        info = {
            "credentials": available() if real else {},
            "tls": self.probe[2],
            "provider": describe(profile["values"]) if real else None,
            "settings_revision": self.probe[0],
            "stands": {k: getattr(e, "info", {}) for k, e in self.engines.items()},
        }
        with self.db() as db:
            db.merge(Worker(name="sregym", heartbeat=time.time(), installations=self.catalog, info=info))

    def seed(self, db):
        for method, instruction in templates().items():
            save(
                db,
                "templates",
                dict(method=method, revision=1, text=instruction, created=now(), sha=digest(instruction)),
            )
        stand = save(
            db,
            "stands",
            dict(name="SREGym · Kubernetes", engine="sregym", enabled=True, target="sregym-lite", attempts=1),
        )
        save(
            db,
            "stands",
            dict(name="Linux SRE Gym", engine="linux", enabled=False, target="sregym-lite", attempts=1),
        )
        if all_rows(db, "agents"):
            return
        agent = save(db, "agents", dict(name="Yandex SRE", created=now()))
        directory = EXPERIMENTS / "prompts"
        parent = None
        versions = {}
        for label, method in [("v0", "baseline"), ("v1", "prompt"), ("v2", "prompt")]:
            prompt = (directory / (label + ".txt")).read_text()
            report = {}
            if label == "v2":
                source = json.loads((directory / "v2.json").read_text())
                if source["prompt_sha256"] != digest(prompt) or source["base_sha256"] != parent["sha"]:
                    raise Problem("Не удалось подтвердить происхождение v2")
                report = {
                    k: source[k]
                    for k in ("changes", "sources", "optimizer_usage", "optimizer_model", "input_sha256")
                    if k in source
                }
                initial = optimizer.INSTRUCTION.read_text()
                if digest(initial) == source["instruction_sha256"]:
                    report["template"] = dict(text=initial, revision=0, sha=digest(initial), method="prompt")
            parent = add_version(
                db,
                agent["id"],
                dict(prompt=prompt, temperature=0.1, max_tokens=4096),
                parent,
                method,
                report,
                imported=True,
            )
            versions[label] = parent
        engine = self.engines.get(stand["engine"])
        if not engine or not engine.problems or not hasattr(engine, "results"):
            return
        # Native run IDs are private to the installation. Import only explicit matches.
        registry = self.home / "baseline-runs.json"
        if not registry.exists():
            return
        baselines = json.loads(registry.read_text())
        if not isinstance(baselines, dict) or any(
            not NATIVE.fullmatch(k) or not isinstance(v, str) or v not in versions
            for k, v in baselines.items()
        ):
            raise Problem("Некорректная привязка прогонов в baseline-runs.json")
        for native, label in baselines.items():
            if not (engine.results / native / SOURCE_NAME).is_file():
                continue
            try:
                folder = engine.folder(native)
                path = folder / SOURCE_NAME
                rows = read_snapshot(path)[2]
                version = versions[label]
                verify_version(folder, version, rows)
                result = snapshot(folder)
                if len(rows) == 1:
                    target = rows[0]["problem_id"]
                elif set(engine.problems) == {r["problem_id"] for r in rows}:
                    target = "sregym-lite"
                else:
                    continue
                stamp = iso_time(path.stat().st_mtime)
                plan = dict(
                    stand=stand["id"],
                    engine=stand["engine"],
                    name=stand["name"],
                    target=target,
                    attempts=1,
                    purpose="history",
                    total=len(rows),
                )
                save(
                    db,
                    "runs",
                    dict(
                        version=version["id"],
                        state="done",
                        native=native,
                        job=None,
                        plan=plan,
                        cycle=1,
                        created=stamp,
                        ended=stamp,
                        **result,
                    ),
                )
            except (OSError, ValueError, Problem, KeyError, csv.Error):
                logging.warning("Не удалось подтвердить исторический прогон %s", native)

    def tick(self):
        with self.db() as db:
            pending = db.scalar(select(Job).where(Job.state == "queued").order_by(Job.id).limit(1))
            if pending is None:
                return False
            job = record(pending)
            job.update(state="running", started=now())
            save(db, "jobs", job)
        try:
            self.process(job["id"])
        except Exception as exc:
            message = (
                str(exc)
                if isinstance(exc, Problem)
                else "Ошибка обработки задания. Проверьте конфигурацию стенда."
            )
            logging.error("Задание %d: %s", job["id"], type(exc).__name__)
            with self.db() as db:
                job = one(db, "jobs", job["id"])
                save(db, "jobs", dict(job, state="failed", error=message, ended=now()))
                if job.get("run"):
                    run = one(db, "runs", job["run"])
                    if run["state"] in ACTIVE:
                        save(db, "runs", dict(run, state="failed", error=message, ended=now()))
        return True

    def process(self, job_id):
        while True:
            with self.db() as db:
                job = one(db, "jobs", job_id)
                version = one(db, "versions", job["current"])
                if job["stop"]:
                    if job.get("run"):
                        run = one(db, "runs", job["run"])
                        if run["state"] == "queued":
                            save(db, "runs", dict(run, state="stopped", ended=now()))
                    save(db, "jobs", dict(job, state="stopped", ended=now()))
                    return
            if job["kind"] == "launch":
                self.benchmark(job_id, job["run"], version)
            with self.db() as db:
                job = one(db, "jobs", job_id)
                config = job["configuration"]["values"]
                threshold = config["stop_at_e2e"]
                achieved = (
                    job["kind"] == "launch"
                    and threshold > 0
                    and (one(db, "runs", job["run"])["summary"]["e2e"] or 0) * 100 >= threshold
                )
                if job["stop"] or achieved or (job["kind"] == "launch" and job["cycle"] == job["cycles"]):
                    save(db, "jobs", dict(job, state="stopped" if job["stop"] else "done", ended=now()))
                    return
                save(db, "jobs", dict(job, state="optimizing"))
                source_ids = job["sources"] if job["kind"] == "optimize" else [job["run"]]
                sources = [one(db, "runs", key) for key in source_ids]
                template = one(db, "templates", job["template"])
                archives = [db.scalar(select(Archive).filter_by(experiment=r["id"])) for r in sources]
            if any(not a for a in archives):
                raise Problem("Отсутствует проверенный архив прогона")
            folders = [verified(self.home, a) for a in archives]
            for f in folders:
                verify_version(f, version, read_snapshot(f / SOURCE_NAME)[2])
            prompt, report = propose(version, folders, template, config=config)
            with self.db() as db:
                job = one(db, "jobs", job_id)
                report.update(runs=source_ids, job=job_id)
                candidate = add_version(
                    db, version["agent"], dict(version, prompt=prompt), version, job["method"], report
                )
                job["candidates"].append(candidate["id"])
                job["current"] = candidate["id"]
                if job["kind"] == "optimize" or job["stop"]:
                    save(db, "jobs", dict(job, state="stopped" if job["stop"] else "done", ended=now()))
                    return
                job.update(cycle=job["cycle"] + 1, state="running")
                self.enqueue_run(db, job)

    def benchmark(self, job_id, run_id, version):
        def progress(stage, folder=None):
            partial = {}
            if folder:
                try:
                    partial = snapshot(folder, partial=True)
                except (ValueError, KeyError, OSError, csv.Error):
                    return
            with self.db() as db:
                job = one(db, "jobs", job_id)
                run = one(db, "runs", run_id)
                if job["state"] != stage:
                    save(db, "jobs", dict(job, state=stage))
                if run["state"] != stage or partial:
                    save(db, "runs", dict(run, state=stage, **partial))

        progress("building")
        run = self.run(run_id)
        plan = run["plan"]
        work = self.home / "runs" / str(run_id)
        work.mkdir(parents=True, mode=0o700)
        engine = self.engines[plan["engine"]]
        folder, code = engine.execute(version, dict(plan, configuration=run["configuration"]), work, progress)
        result = snapshot(folder)
        counts = result["summary"]
        expected = set(engine.problems) if plan["target"] == "sregym-lite" else {plan["target"]}
        actual = {(r["problem"], r["attempt"]) for r in result["items"]}
        coverage = actual == {(p, i + 1) for p in expected for i in range(plan["attempts"])}
        failed = (
            code not in (0, 2)
            or not coverage
            or counts["unknown"]
            or not counts["n"]
            or (code == 2 and not counts["excluded"])
        )
        with self.db() as db:
            # Persist the partial result even on failure. Never start another cycle on a broken run.
            updated = dict(
                run,
                state="failed" if failed else "done",
                ended=now(),
                native=folder.name,
                driver_exit=code,
                **result,
            )
            if failed:
                updated["error"] = "Прогон неполный или не все результаты подтверждены. Цепочка остановлена."
            save(db, "runs", updated)
        try:
            archive = store_run(self.home, folder, updated, version, work)
            verified(self.home, archive)
            with self.db() as db:
                db.add(archive)
        except Exception:
            with self.db() as db:
                save(db, "runs", dict(updated, state="failed", error="Ошибка проверки архива"))
            raise
        if hasattr(engine, "info") and hasattr(engine, "acknowledge"):
            try:
                engine.acknowledge(work, archive.content["sha256"])
            except Problem:
                logging.warning("Стенд не получил подтверждение сохранения прогона %s", run_id)
        if failed:
            raise Problem(updated["error"])


def main():
    import fcntl

    os.umask(0o077)
    data = Path(os.getenv("RESEARCH_HOME", str(Path.home() / ".local/share/sre-research/data")))
    database = Database()
    worker = ResearchWorker(database, data)
    with (data / "studio.lock").open("a") as lock, database.engine.connect() as control:
        # Coordinate both the local workspace and any legacy deployment.
        legacy = Path(os.getenv("RESEARCH_LEGACY_LOCK", str(data / "studio.lock")))
        legacy_lock = None
        if legacy.resolve() != (data / "studio.lock").resolve():
            legacy_lock = legacy.open("a")
            fcntl.flock(legacy_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if control.dialect.name == "postgresql":
            if not control.scalar(text("SELECT pg_try_advisory_lock(76203032)")):
                raise SystemExit("Для этой базы уже запущен исполнитель")
            control.commit()
        worker.start()

        def run_jobs():
            while True:
                if not worker.tick():
                    time.sleep(2)

        def run_predictions():
            while True:
                if not work_once(database):
                    time.sleep(1)

        threads = [threading.Thread(target=target, daemon=True) for target in (run_jobs, run_predictions)]
        for thread in threads:
            thread.start()
        while all(t.is_alive() for t in threads):
            control.execute(text("SELECT 1"))
            control.commit()
            worker.heartbeat()
            time.sleep(10)
        raise SystemExit("Поток исполнителя прерван")


if __name__ == "__main__":
    main()
