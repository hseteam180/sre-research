"""Transactional research operations. This module never starts an executor."""

import json
import os
import time
from datetime import datetime, timezone

from sqlalchemy import select

import configuration
from database import Archive, Job, Problem, Worker, all_rows, one, record, save
from metrics import best, digest, summarize

MODEL = configuration.DEFAULT_MODEL
METHODS = ("prompt", "workflow")
ACTIVE = ("queued", "running", "optimizing", "building")
TABLES = ("agents", "versions", "runs", "jobs", "stands", "templates")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def string(value, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or "\0" in value:
        raise Problem(f"Заполните текстовое поле. Максимум {limit} символов.")
    return value.strip()


def integer(n, low, high):
    if type(n) is not int or not low <= n <= high:
        raise Problem(f"Требуется целое число от {low} до {high}")
    return n


def add_version(db, agent, config, parent=None, method="manual", report=None, **extra):
    temperature = config.get("temperature")
    if type(temperature) not in (int, float) or not 0 <= temperature <= 2:
        raise Problem("Температура должна быть от 0 до 2")
    limit = integer(config.get("max_tokens"), 1, 32768)
    prompt = string(config.get("prompt"), 32000) + "\n"
    model = config.get("model") or (
        parent["model"] if parent else configuration.current(db)["values"]["agent_model"]
    )
    if parent and (model, prompt, temperature, limit) == (
        parent["model"],
        parent["prompt"],
        parent["temperature"],
        parent["max_tokens"],
    ):
        raise Problem("Версия совпадает с исходной. Измените промпт или параметры.")
    count = sum(v["agent"] == agent for v in all_rows(db, "versions"))
    return save(
        db,
        "versions",
        dict(
            agent=agent,
            label=f"v{count}",
            method=method,
            model=model,
            prompt=prompt,
            sha=digest(prompt),
            temperature=temperature,
            max_tokens=limit,
            parent=parent and parent["id"],
            created=now(),
            report=report or {},
            **extra,
        ),
    )


def latest_template(db, method):
    if method not in METHODS:
        raise Problem("Неизвестный метод оптимизации")
    match = next((t for t in all_rows(db, "templates") if t["method"] == method), None)
    if match is None:
        raise Problem("Инструкции оптимизатора не загружены исполнителем", 503)
    return match


def worker_online(db):
    worker = db.get(Worker, "sregym")
    return bool(worker and time.time() - worker.heartbeat < 45)


def registry(db):
    worker = db.get(Worker, "sregym")
    return worker.installations if worker and time.time() - worker.heartbeat < 45 else {}


class Workspace:
    def __init__(self, database):
        self.database = database
        self.db = database.session

    def installations(self, db):
        return registry(db)

    def state(self):
        with self.db(False) as db:
            state = {k: all_rows(db, k) for k in TABLES}
            state["settings"] = configuration.current(db)
            worker = db.get(Worker, "sregym")
            state["worker"] = (worker.info or {}) if worker_online(db) else {}
            state["preview"] = os.getenv("RESEARCH_PREVIEW") == "1"
            state["archives"] = [
                dict(
                    key=r.key, experiment=r.experiment, **{k: v for k, v in r.content.items() if k != "items"}
                )
                for r in db.scalars(select(Archive).order_by(Archive.key.desc()))
            ]
            state["engines"] = {key: x["problems"] for key, x in self.installations(db).items()}
        for run in state["runs"]:
            run.pop("items", None)
        for v in state["versions"]:
            match = best(r for r in state["runs"] if r["version"] == v["id"])
            v["best"] = match["id"] if match else None
        return state

    def run(self, key):
        with self.db(False) as db:
            return one(db, "runs", key)

    def action(self, path, data, *, owner=None, admin=False, request_key=None):
        with self.db() as db:
            if path == "agents":
                name = string(data.get("name"), 80)
                if any(a["name"].casefold() == name.casefold() for a in all_rows(db, "agents")):
                    raise Problem("Агент с таким именем уже существует", 409)
                agent = save(db, "agents", dict(name=name, created=now()))
                add_version(db, agent["id"], data, method="baseline")
                return agent
            if path == "versions":
                parent = one(db, "versions", data.get("parent"))
                return add_version(db, parent["agent"], data, parent)
            if path == "templates":
                old = latest_template(db, data.get("method"))
                if data.get("previous") != old["id"]:
                    raise Problem("Шаблон уже изменён. Обновите страницу.", 409)
                text = string(data.get("text"), 48000) + "\n"
                if old["text"] == text:
                    return old
                return save(
                    db,
                    "templates",
                    dict(
                        method=old["method"],
                        revision=old["revision"] + 1,
                        text=text,
                        created=now(),
                        sha=digest(text),
                    ),
                )
            if path == "stands":
                return self.stand(db, data)
            if path == "stop":
                job = one(db, "jobs", data.get("job"))
                if not admin and job.get("owner") != owner:
                    raise Problem("Недостаточно прав для остановки чужого задания", 403)
                if job["state"] in ACTIVE:
                    job["stop"] = True
                    if job["state"] == "queued":
                        job.update(state="stopped", ended=now())
                        if job.get("run"):
                            run = one(db, "runs", job["run"])
                            save(db, "runs", dict(run, state="stopped", ended=now()))
                    save(db, "jobs", job)
                return job
            if path not in ("optimize", "launch"):
                raise Problem("Неизвестная операция")
            if data.get("confirm") is not True:
                raise Problem("Требуется ручное подтверждение")
            fingerprint = digest(json.dumps(data, sort_keys=True))
            if request_key:
                previous = db.scalar(select(Job).filter_by(owner=owner, kind=path, request_key=request_key))
                if previous:
                    if previous.request_hash != fingerprint:
                        raise Problem("Ключ запроса уже использован для другого плана", 409)
                    return record(previous)
            installations = self.installations(db)
            if not worker_online(db):
                raise Problem("Исполнитель недоступен. Проверьте службу worker.", 503)
            version = one(db, "versions", data.get("version"))
            frozen = configuration.pin(db, data.get("settings_revision"))
            frozen["values"].update(
                agent_model=version["model"],
                temperature=version["temperature"],
                max_tokens=version["max_tokens"],
            )
            job = dict(
                configuration=frozen,
                kind=path,
                owner=owner,
                request_key=request_key,
                request_hash=fingerprint,
                version=version["id"],
                current=version["id"],
                cycle=1,
                created=now(),
                state="queued",
                stop=False,
                cycles=1,
                candidates=[],
            )
            if path == "optimize":
                ids = data.get("runs")
                if (
                    not isinstance(ids, list)
                    or not 1 <= len(ids) <= 25
                    or not all(type(i) is int for i in ids)
                ):
                    raise Problem("Выберите от 1 до 25 прогонов этой версии")
                sources = [one(db, "runs", i) for i in dict.fromkeys(ids)]
                if any(
                    r["version"] != version["id"]
                    or r["state"] != "done"
                    or not r["summary"]["n"]
                    or r["plan"]["purpose"] == "evaluation"
                    for r in sources
                ):
                    raise Problem(
                        "Оптимизация доступна только по учебным или историческим прогонам одной версии"
                    )
                if any(
                    not db.scalar(select(Archive.key).where(Archive.experiment == s["id"])) for s in sources
                ):
                    raise Problem("Источник трейсов не подключён", 503)
                job["sources"] = [s["id"] for s in sources]
            else:
                stand = one(db, "stands", data.get("stand"))
                frozen["stand"] = (
                    (db.get(Worker, "sregym").info or {}).get("stands", {}).get(stand["engine"], {})
                )
                adapter = installations.get(stand["engine"])
                target = data.get("target")
                if not stand["enabled"] or not adapter or not adapter["problems"]:
                    raise Problem("Выберите доступный стенд в настройках")
                if target not in ["sregym-lite", *adapter["problems"]]:
                    raise Problem("Выберите сценарий со стенда")
                if data.get("purpose") not in ("development", "evaluation"):
                    raise Problem("Укажите назначение прогона")
                cycles = integer(data.get("cycles"), 1, 5)
                if cycles > 1 and data["purpose"] != "development":
                    raise Problem("Контрольные прогоны нельзя использовать в циклах оптимизации")
                if any(
                    j["state"] in ACTIVE and (j.get("plan") or {}).get("engine") == stand["engine"]
                    for j in all_rows(db, "jobs")
                ):
                    raise Problem("Стенд уже занят. Дождитесь окончания задания.", 409)
                attempts = integer(data.get("attempts"), 1, 5)
                total = attempts * (len(adapter["problems"]) if target == "sregym-lite" else 1)
                job.update(
                    plan=dict(
                        stand=stand["id"],
                        name=stand["name"],
                        engine=stand["engine"],
                        dataset_version=adapter["dataset_version"],
                        target=target,
                        attempts=attempts,
                        total=total,
                        purpose=data["purpose"],
                    ),
                    cycles=cycles,
                )
            if path == "optimize" or job["cycles"] > 1:
                tmpl = latest_template(db, data.get("method"))
                if tmpl["id"] != data.get("template"):
                    raise Problem("Шаблон изменился. Повторите подтверждение.", 409)
                job.update(method=tmpl["method"], template=tmpl["id"])
            save(db, "jobs", job)
            if path == "launch":
                self.enqueue_run(db, job)
            return job

    def stand(self, db, data):
        previous = one(db, "stands", data["id"]) if data.get("id") else {}
        engine = data.get("engine")
        installations = self.installations(db)
        if engine not in installations and engine != previous.get("engine"):
            raise Problem("Нужна зарегистрированная установка SREGym")
        adapter = installations.get(engine)
        enabled = data.get("enabled") is True
        if enabled and not (adapter and adapter["problems"]):
            raise Problem("Исполнитель этого стенда пока не подключён")
        name = string(data.get("name"), 80)
        if any(
            s["name"].casefold() == name.casefold() and s["id"] != previous.get("id")
            for s in all_rows(db, "stands")
        ):
            raise Problem("Это имя стенда уже используется", 409)
        target = data.get("target")
        if target != "sregym-lite" and (not adapter or target not in adapter["problems"]):
            raise Problem("Неизвестный сценарий")
        return save(
            db,
            "stands",
            dict(
                previous,
                name=name,
                engine=engine,
                enabled=enabled,
                target=target,
                attempts=integer(data.get("attempts"), 1, 5),
            ),
        )

    @staticmethod
    def enqueue_run(db, job):
        run = save(
            db,
            "runs",
            dict(
                version=job["current"],
                configuration=job["configuration"],
                plan=job["plan"],
                job=job["id"],
                cycle=job["cycle"],
                state="queued",
                native=None,
                created=now(),
                current=None,
                items=[],
                summary=summarize([]),
            ),
        )
        job["run"] = run["id"]
        save(db, "jobs", job)
