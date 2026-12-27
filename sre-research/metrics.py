"""Read the native grader CSV and measured token counters for the private workspace."""

import hashlib
import json
import math
import re
from collections import Counter
from urllib.parse import urlsplit

from server import (
    AGENT,
    SOURCE_NAME,
    partial_snapshot,
    progress_files,
    read_snapshot,
    structured,
)


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def flag(value):
    return {"true": True, "false": False, "1": True, "0": False}.get(str(value).lower())


def number(value):
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError):
        return None


def clean(text):
    # Only grader display fields are projected. Never expose raw requests or shell output.
    text = re.sub(r"(?i)(gpt://|https?://)[^\s]+", "[адрес]", text or "")
    text = re.sub(
        r"(?i)\b(authorization|api[-_ ]?key|bearer|password|token|secret|project)\b"
        r"""[\s"'=:]+[^\s,;]+""",
        r"\1 [скрыто]",
        text,
    )
    return re.sub(r"[\w+/=-]{48,}", "[скрыто]", text)[:4000]


def verify_version(folder, version, rows):
    """Check every recorded request, including calls with no reply."""
    meta_path = folder / "prompt-optimization.json"
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    for item in [meta, *rows]:
        if (
            item.get("prompt_sha256")
            and item["prompt_sha256"] != version["sha"]
            or item.get("prompt_version")
            and item["prompt_version"] != version["label"]
        ):
            raise ValueError("Метка прогона противоречит версии")
    verified = set()
    for file in (folder / AGENT).glob("*/run_*/steps/step_*/request.json"):
        if file.resolve() != file:
            raise ValueError("Небезопасный путь к трейсу")
        req = json.loads(file.read_text())
        systems = [m.get("content") for m in req["messages"] if m["role"] == "system"]
        if (
            systems != [version["prompt"]]
            or req.get("temperature") != version["temperature"]
            or req.get("max_tokens") != version["max_tokens"]
            or urlsplit(req.get("model", "")).path.lstrip("/") != version["model"]
        ):
            raise ValueError("Параметры запроса расходятся с версией")
        verified.add(file.parents[2])
    if not verified:
        raise ValueError("Нет подтверждённых вызовов модели")
    if any(
        not infra(r) and folder / AGENT / r["problem_id"] / ("run_" + r["attempt"]) not in verified
        for r in rows
    ):
        raise ValueError("Не все попытки можно связать с версией")


def infra(row):
    return flag(row.get("deploy_failed")) or row.get("run_status") in {
        "setup_error",
        "infrastructure_error",
        "interrupted",
    }


def measured(attempt):
    reports = list(attempt.glob("mini_sre_results_*.json"))
    if len(reports) != 1 or reports[0].resolve() != reports[0]:
        return None
    try:
        value = json.loads(reports[0].read_text()).get("usage_metrics", {}).get("total_tokens")
        if type(value) is int and value >= 0:
            return value
    except (OSError, ValueError, AttributeError):
        pass
    return None


def scenario(folder, row):
    problem = row["problem_id"]
    attempt = int(row["attempt"])
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,160}", problem) or attempt < 1:
        raise ValueError("Некорректный идентификатор попытки")
    directory = folder / AGENT / problem / f"run_{attempt}"
    diag, fix = flag(row.get("Diagnosis.success")), flag(row.get("Mitigation.success"))
    dims = structured(row.get("Diagnosis.dimensions"), dict)
    d1 = dims.get("D1") or {}
    loc = number(d1.get("score")) if d1.get("name") == "Fault Localization" else None
    state = row.get("run_status")
    if infra(row):
        status, success = "infra", None
    elif state == "incomplete" or flag(row.get("timed_out")):
        status, success = "incomplete", False
    elif diag is None or fix is None:
        status, success = "unknown", None
    else:
        status, success = "complete", diag and fix
    return dict(
        problem=problem,
        attempt=attempt,
        status=status,
        success=success,
        diagnosis=diag,
        mitigation=fix,
        localization=loc,
        accuracy=number(row.get("Diagnosis.accuracy")),
        tokens=measured(directory),
        ttl=number(row.get("TTL")),
        ttm=number(row.get("TTM")),
        submission=clean(row.get("Diagnosis.submission")),
        reason=clean(row.get("incomplete_reason") or row.get("Mitigation.reason")),
        phases=[
            dict(phase=k[6:-11], seconds=number(value))
            for k, value in row.items()
            if k.startswith("phase.") and k.endswith(".duration_s") and value
        ],
    )


def summarize(items):
    eligible = [r for r in items if r["success"] is not None]
    counts = Counter(r["status"] for r in items)

    def values(k):
        return [r[k] for r in eligible if r[k] is not None]

    def mean(k):
        v = values(k)
        return sum(v) / len(v) if v else None

    tokens = values("tokens")
    return dict(
        total=len(items),
        excluded=counts["infra"],
        unknown=counts["unknown"],
        n=len(eligible),
        wins=sum(values("success")),
        e2e=mean("success"),
        diagnosis=mean("diagnosis"),
        localization=mean("localization"),
        mitigation=mean("mitigation"),
        coverage={k: len(values(k)) for k in ("diagnosis", "mitigation", "localization", "tokens")},
        tokens=sum(tokens) if tokens else None,
        avg_tokens=mean("tokens"),
    )


def snapshot(folder, partial=False):
    current = None
    if partial:
        _, rows, current = partial_snapshot(sorted(progress_files(folder), reverse=True))
    else:
        rows = read_snapshot(folder / SOURCE_NAME)[2]
    items = [scenario(folder, row) for row in rows]
    if len(set((r["problem"], r["attempt"]) for r in items)) != len(items):
        raise ValueError("Повторяющиеся попытки в CSV")
    return {"items": items, "summary": summarize(items), "current": current}


def best(runs):
    """Rank completed runs of the selected benchmark plan. Missing token data cannot win ties."""

    def score(run):
        m = run["summary"]
        cost = m["avg_tokens"] if m["coverage"]["tokens"] == m["n"] else math.inf
        return m["e2e"], -cost, m["n"], run["id"]

    return max(
        (r for r in runs if r["state"] == "done" and r["summary"]["n"] and not r["summary"]["unknown"]),
        key=score,
        default=None,
    )
