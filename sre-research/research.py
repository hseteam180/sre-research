"""Comparable experiment reads for the UI and the public API contract."""

from collections import defaultdict

from sqlalchemy import func, select

from database import Experiment, Problem, Version, one, record, values
from metrics import summarize
from workspace import ACTIVE


def describe(db, run):
    return {**run, "parameters": values(db.get(Version, run["version"]))}


def experiments(db, limit, offset, **filters):
    query = select(Experiment, Version).join(Version, Experiment.version == Version.id)
    for name, value in filters.items():
        if value is not None:
            column = Version.agent if name == "agent" else getattr(Experiment, name)
            query = query.where(column == value)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    return {
        "total": total,
        "items": [
            {**record(run, False), "parameters": values(version)}
            for run, version in db.execute(query.order_by(Experiment.id.desc()).offset(offset).limit(limit))
        ],
    }


def metrics(run):
    groups = defaultdict(list)
    for item in run["items"]:
        groups[item["problem"]].append(item)
    return {
        "experiment_id": run["id"],
        "is_final": run["state"] not in ACTIVE,
        "summary": run["summary"],
        "scenarios": [{"problem": p, "summary": summarize(items)} for p, items in groups.items()],
    }


def compare(db, ids, strict):
    if len(set(ids)) != len(ids):
        raise Problem("Выберите разные эксперименты")
    runs = [describe(db, one(db, "runs", i)) for i in ids]
    if any(r["state"] != "done" for r in runs):
        raise Problem("Для сравнения нужны завершённые прогоны", 409)
    warnings = []
    for group, fields in [
        (
            "plan",
            {
                "stand": "стенд",
                "engine": "исполнитель",
                "target": "набор сценариев",
                "purpose": "назначение",
                "attempts": "число попыток",
                "dataset_version": "версия набора",
            },
        ),
        ("parameters", {"model": "модель", "temperature": "температура", "max_tokens": "лимит вывода"}),
    ]:
        for field, label in fields.items():
            selected = {r[group].get(field) for r in runs}
            if len(selected) != 1 or None in selected:
                warnings.append("Различается или отсутствует поле «" + label + "»")

    # Compare measured execution conditions, not optimization and storage settings.
    if any(r.get("configuration") for r in runs):
        for field in (
            "judge_model",
            "profile",
            "max_calls",
            "token_budget",
            "context_chars",
            "command_cap",
            "wrap_up",
            "diagnosis_share",
            "agent_timeout",
            "command_timeout",
            "request_timeout",
            "retries",
            "retry_wait",
            "base_url",
            "credential",
            "profile_sha256",
            "project",
        ):
            if len({(r.get("configuration") or {}).get("values", {}).get(field) for r in runs}) > 1:
                warnings.append("Различаются параметры запуска · " + field)
        for field in ("upstream", "cluster_id"):
            if len({(r.get("configuration") or {}).get("stand", {}).get(field) for r in runs}) > 1:
                warnings.append("Различается стенд · " + field)

    def eligible(run):
        return {(i["problem"], i["attempt"]) for i in run["items"] if i["success"] is not None}

    sets = [eligible(r) for r in runs]
    common = set.intersection(*sets)
    if not common or any(s != common for s in sets):
        warnings.append("Оценённые попытки не совпадают или отсутствуют")
    if strict and warnings:
        raise Problem("Условия сравнения не совпадают. " + ". ".join(warnings), 409)
    matched = [summarize([i for i in run["items"] if (i["problem"], i["attempt"]) in common]) for run in runs]

    def delta(m, field):
        base = matched[0]
        if warnings or m[field] is None or base[field] is None:
            return None
        if field == "avg_tokens" and any(row["coverage"]["tokens"] != row["n"] for row in (m, base)):
            return None
        return m[field] - base[field]

    return {
        "comparable": not warnings,
        "warnings": warnings,
        "experiments": runs,
        "common_scenarios": sorted({key[0] for key in common}),
        "common_metrics": matched,
        "delta_e2e": [delta(m, "e2e") for m in matched],
        "delta_avg_tokens": [delta(m, "avg_tokens") for m in matched],
    }
