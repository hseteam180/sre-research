"""Create a versioned SRE system prompt from selected development runs."""

import argparse
import csv
import hashlib
import http.client
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit


HERE = Path(__file__).resolve().parent
INSTRUCTION = HERE / "optimizer_prompt.txt"
MODEL = "deepseek-v4.1-flash/latest"
CSV_NAME = "yandex_sre_ALL_results.csv"

# Project arbitrary shell output and model text onto a closed vocabulary.
# The optimizer never needs original commands, connection strings or log lines.
CUES = re.compile(
    r"\b(?:startup|boot|started|starting|historical|current|retry|reproduce|"
    r"ready|readiness|health|running|failed|disabled|enabled|inactive|active|"
    r"refused|timeout|timed out|unreachable|denied|forbidden|permission|"
    r"unavailable|invalid|missing|authentication|credentials|not found|"
    r"resolve|dns|discovery|routing|network|polic(?:y|ies)|firewall|"
    r"endpoints?|selector|proxy|localhost|loopback|connectivity|"
    r"cpu|memory|disk|quota|oomkilled|pending|crashloopbackoff|"
    r"enospc|no space left|address already in use|connection reset|"
    r"client|config(?:uration)?|restart|rollback|recovered|persist|"
    r"verify|verified|unverified|unresolved|uncertain|could not|unable to|cannot|"
    r"http(?:/[\d.]+)? [1-5]\d\d|200|400|401|403|404|408|429|500|502|503|504)\b",
    re.I,
)
OPERATIONS = re.compile(
    r"\b(?:kubectl|get|describe|logs|events|exec|pods?|deploy(?:ment)?s?|"
    r"svc|services?|endpointslices?|networkpolic(?:y|ies)|configmaps?|"
    r"curl|wget|ping|nslookup|dig|nc|port-forward|patch|apply|scale|rollout|"
    r"delete|edit|run|restart|set|create|replace|submit|status)\b",
    re.I,
)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def terms(text, pattern=CUES):
    return sorted({word.lower() for word in pattern.findall(text or "")})


def flag(value):
    if value in ("", None):
        return None
    if value.lower() not in ("true", "false"):
        raise ValueError("Invalid boolean in results CSV")
    return value.lower() == "true"


def label(value):
    """Keep short machine codes, never free-form exception text."""
    if not value:
        return None
    return value if re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}", value) else "other"


def events(path):
    with path.open(encoding="utf-8") as stream:
        for line_no, line in enumerate(stream, 1):
            if line.strip():
                yield line_no, json.loads(line)


def linux_trace(path, row):
    timeline = []
    for line, event in events(path):
        item = {"line": line, "stage": event["stage"], "elapsed_s": event.get("elapsed_s")}
        if "action" in event:
            item.update(
                step=event["step"], action=label(event["action"]), observed=terms(event.get("output"))
            )
        elif "submitted_cause" in event:
            item.update(
                submit="diagnosis",
                observation=event["observation"],
                submission_cues=terms(event["submitted_cause"].replace("_", " ")),
            )
        elif "graded" in event:
            item.update(graded=event["graded"], reason=label(event.get("reason")))
        else:
            item["event"] = label(event.get("event"))
        timeline.append(item)
    counts = {
        key: int(row[key]) if row.get(key) else None
        for key in ("commands", "model_calls", "input_tokens", "output_tokens", "total_tokens")
    }
    return timeline, counts


def cluster_trace(folder, base_hash):
    timeline = []
    counts = {"logical_calls": 0, "requests": 0, "responses": 0, "commands": 0}
    last_action = None
    seen_commands = {}
    for line, event in events(folder / "mini_sre_transcript.jsonl"):
        kind = event["type"]
        item = {"line": line, "stage": event.get("stage"), "type": kind}
        if kind == "model_call":
            call = int(event["call"])
            counts["logical_calls"] += 1
            step = folder / "steps" / f"step_{call:02d}"
            item.update(
                call=call,
                history=event.get("messages"),
                n_actions=event.get("n_actions"),
                error=label(event.get("error")),
                latency_s=event.get("latency_s"),
                intent=terms((event.get("content") or "").partition("```")[0]),
                tokens=(event.get("usage") or {}).get("total_tokens"),
            )
            if (step / "request.json").is_file():
                messages = read_json(step / "request.json")["messages"]
                systems = [m["content"] for m in messages if m["role"] == "system"]
                if len(systems) != 1 or digest(systems[0].encode()) != base_hash:
                    raise ValueError(f"{folder}: system prompt mismatch at call {call}")
                counts["requests"] += 1
                item["sent"] = len(messages)
                if len(messages) > 2 and messages[-1]["role"] == "user":
                    item["last_user_cues"] = terms(messages[-1]["content"])
            if (step / "response.json").is_file():
                response = read_json(step / "response.json")
                counts["responses"] += 1
                item["finish"] = label(response["choices"][0].get("finish_reason"))
                item["tokens"] = (response.get("usage") or {}).get("total_tokens", item["tokens"])
            if (step / "budget.json").is_file():
                budget = read_json(step / "budget.json")
                counts["last_budget"] = {k: budget[k] for k in ("model_calls", "tokens_spent", "token_limit")}
            last_action = event.get("action")
        elif kind == "command":
            counts["commands"] += 1
            command = event["command"]
            # Commands and calls use independent counters. A malformed reply can skip a command.
            if last_action == command and timeline and timeline[-1]["type"] == "model_call":
                item["call"] = timeline[-1]["call"]
            last_action = None
            if command in seen_commands:
                item["repeat_of"] = seen_commands[command]
            seen_commands[command] = event["index"]
            streams = [event.get(name) or {} for name in ("stdout", "stderr")]
            # A disposable test pod created with --restart=Never is not a service restart.
            operation = re.sub(r"--restart(?:=|\s+)\S+", "", command)
            item.update(
                index=event["index"],
                exit_code=event["exit_code"],
                timed_out=event.get("timed_out"),
                duration_s=event.get("duration_s"),
                cues=terms(operation, OPERATIONS),
                observed=terms("\n".join(s.get("text", "") for s in streams)),
                truncated=any(s.get("stored_truncated") for s in streams),
            )
            if "/submit" in command:
                # The submitted diagnosis may itself quote shell commands.
                item["cues"] = ["submit"]
                item["submission_cues"] = terms(command)
        elif kind in ("end", "submit", "wrap_up"):
            item["reason"] = label(event.get("reason") or event.get("by"))
        else:
            continue
        timeline.append(item)
    return timeline, counts


def read_run(run, version, base_hash):
    """Join the grader CSV and attempt traces, checking provenance before aggregation."""
    meta_path = run / "prompt-optimization.json"
    meta = read_json(meta_path) if meta_path.exists() else {}
    if meta.get("native_run", run.name) != run.name:
        raise ValueError(f"Run ID mismatch in {meta_path}")
    with (run / CSV_NAME).open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    for row in rows:
        problem = row["problem_id"]
        attempt = int(row["attempt"])
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", problem) or attempt < 1:
            raise ValueError("Invalid problem or attempt number in CSV")
        for source in (row, meta):
            if source.get("prompt_version") and source["prompt_version"] != version:
                raise ValueError(f"{run.name}: expected {version}, found another prompt version")
            if source.get("prompt_sha256") and source["prompt_sha256"] != base_hash:
                raise ValueError(f"{run.name}: wrong prompt hash")
        status = row.get("run_status")
        if flag(row.get("deploy_failed")) or status in ("setup_error", "infrastructure_error", "interrupted"):
            print(f"Skipping {run.name}/{problem}/{attempt}: infrastructure or interruption", file=sys.stderr)
            continue
        if status not in ("complete", "incomplete"):
            raise ValueError(f"{run.name}/{problem}: unsupported or missing run status")
        linux_file = run / f"{problem}-{attempt}.jsonl"
        if linux_file.is_file():
            benchmark = "linux"
            timeline, counts = linux_trace(linux_file, row)
            if row.get("agent") not in ("", None, "yandex_sre"):
                raise ValueError(f"{run.name}: expected a yandex_sre trace")
        else:
            benchmark = "sregym"
            timeline, counts = cluster_trace(run / "yandex_sre" / problem / f"run_{attempt}", base_hash)
        if not (row.get("prompt_sha256") or meta.get("prompt_sha256") or counts.get("requests")):
            raise ValueError(f"{run.name}: cannot verify the prompt for {problem}/{attempt}")
        if not any("step" in e or "call" in e for e in timeline):
            raise ValueError(f"{run.name}: no agent activity for {problem}/{attempt}")
        result = {
            "status": status,
            "diagnosis": flag(row.get("Diagnosis.success") or row.get("diagnosis.success")),
            "mitigation": flag(row.get("Mitigation.success") or row.get("mitigation.success")),
            "reason": label(row.get("Mitigation.reason") or row.get("mitigation.reason")),
        }
        if row.get("Diagnosis.accuracy"):
            result["accuracy"] = float(row["Diagnosis.accuracy"])
        yield {
            "run": run.name,
            "problem": problem,
            "attempt": attempt,
            "benchmark": benchmark,
            "result": result,
            "counts": counts,
            "events": timeline,
        }


def collect(runs, evidence_paths, version, base_hash):
    traces = []
    for run in runs:
        traces.extend(read_run(run, version, base_hash))
    for path in evidence_paths:
        packet = json.load(sys.stdin) if str(path) == "-" else read_json(path)
        if (
            packet.get("schema") != 1
            or packet.get("base_sha256") != base_hash
            or packet.get("base_version") != version
        ):
            raise ValueError(f"{path}: incompatible evidence or base prompt")
        traces.extend(packet["traces"])
    if not traces:
        raise ValueError("No agent traces to optimize. Supply --run or --evidence.")
    seen = set()
    for trace in traces:
        key = (trace["benchmark"], trace["run"], trace["problem"], trace["attempt"])
        if not trace["events"]:
            raise ValueError("Empty trajectory")
        if key in seen:
            raise ValueError(f"Duplicate trace: {key}")
        seen.add(key)
    return {"schema": 1, "base_version": version, "base_sha256": base_hash, "traces": traces}


def check_features(fields):
    """Reject raw log content accidentally inserted into an exported feature packet."""
    for key, value in fields.items():
        if value is None or type(value) in (int, float, bool):
            continue
        if key == "last_budget" and isinstance(value, dict):
            check_features(value)
        elif key in ("intent", "observed", "last_user_cues", "submission_cues", "cues"):
            pattern = OPERATIONS if key == "cues" else CUES
            if not isinstance(value, list) or not all(pattern.fullmatch(word) for word in value):
                raise ValueError("Invalid trace features")
        elif (
            key not in ("stage", "type", "event", "status", "reason", "error", "submit", "action", "finish")
            or not isinstance(value, str)
            or not value
            or label(value) != value
        ):
            raise ValueError("Unexpected text in trace features")


def model_input(base, packet):
    """Keep incident identifiers in local provenance only. Rebase IDs after merging."""
    traces = []
    refs = set()
    for index, trace in enumerate(packet["traces"], 1):
        if trace["benchmark"] not in ("sregym", "linux"):
            raise ValueError("Unknown benchmark")
        check_features(trace["result"])
        check_features(trace["counts"])
        item = {key: trace[key] for key in ("benchmark", "result", "counts")}
        item["events"] = []
        for event in trace["events"]:
            check_features(event)
            ref = f"T{index}:{int(event['line'])}"
            if ref in refs:
                raise ValueError(f"Duplicate event {ref}")
            refs.add(ref)
            fields = {k: v for k, v in event.items() if k != "line" and v not in (None, [])}
            item["events"].append({**fields, "ref": ref})
        traces.append(item)
    payload = json.dumps(
        {"base_prompt": base, "traces": traces}, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    )
    if len(payload) > 180_000:
        raise ValueError("Evidence exceeds 180,000 characters. Select fewer development runs.")
    return payload, refs


def generate(instruction, payload, model, env_file):
    """Use the same Chat Completions endpoint as the candidate, with a separate instruction."""
    from dotenv import dotenv_values

    config = env_file if isinstance(env_file, dict) else {}
    if config:
        from providers.yandex import resolve

        settings = resolve(config)
    else:
        if not env_file.is_file():
            raise ValueError("Missing .env file for AI Studio")
        settings = dotenv_values(env_file, interpolate=False)
    if not all(settings.get(k) for k in ("API_KEY", "BASE_URL", "PROJECT")):
        raise ValueError("Missing API_KEY, BASE_URL or PROJECT in the AI Studio configuration")
    url = urlsplit(settings["BASE_URL"].strip().rstrip("/"))
    if (
        url.scheme != "https"
        or url.hostname not in ("ai.api.cloud.yandex.net", "llm.api.cloud.yandex.net")
        or url.port not in (None, 443)
        or url.username
        or url.password
        or url.query
        or url.fragment
    ):
        raise ValueError("Expected a Yandex Cloud AI Studio HTTPS endpoint")
    path = url.path.removesuffix("/chat/completions") + "/chat/completions"
    messages = [{"role": "system", "content": instruction}, {"role": "user", "content": payload}]
    body = {
        "model": f"gpt://{settings['PROJECT']}/{model}",
        "messages": messages,
        "temperature": config.get("optimizer_temperature", 0.1),
        "max_tokens": config.get("optimizer_max_tokens", 8192),
    }
    headers = {
        "Authorization": "Api-Key " + settings["API_KEY"],
        "OpenAI-Project": settings["PROJECT"],
        "Content-Type": "application/json",
    }
    conn = http.client.HTTPSConnection(url.hostname, timeout=config.get("optimizer_timeout", 180))
    try:
        try:
            conn.request("POST", path, body=json.dumps(body).encode(), headers=headers)
        except (ValueError, http.client.HTTPException):
            raise ValueError("Invalid AI Studio request or configuration") from None
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError(f"AI Studio returned HTTP {response.status}")
        data = json.loads(response.read(2_000_000))
    finally:
        conn.close()
    choice = data["choices"][0]
    if choice.get("finish_reason") != "stop":
        raise ValueError("AI Studio did not return a complete answer")
    content = (choice["message"].get("content") or "").strip()
    if settings["API_KEY"] in content or settings["PROJECT"] in content:
        raise ValueError("Provider identifier detected in the answer")
    if content.startswith("```json") and content.endswith("```"):
        content = content[7:-3].strip()
    usage = {k: v for k, v in (data.get("usage") or {}).items() if type(v) is int}
    return json.loads(content), usage


def validate(answer, refs, traces):
    prompt = answer["system_prompt"].strip()
    changes = answer["changes"]
    if not prompt or "```" in prompt or len(prompt.split()) > 350:
        raise ValueError("Expected a complete, plain-text prompt of at most 350 words")
    for term in (
        "bash",
        "diagnos",
        "mitigat",
        "submit",
        "read-only",
        "credential",
        "authentication",
        "network isolation",
    ):
        if term not in prompt.lower():
            raise ValueError(f"Missing agent requirement: {term}")
    if any(
        t["problem"].lower() in prompt.lower() or (len(t["run"]) >= 6 and t["run"] in prompt) for t in traces
    ):
        raise ValueError("The generated prompt mentions a training identifier")
    if not isinstance(changes, list) or not 1 <= len(changes) <= 5:
        raise ValueError("Expected one to five evidence-backed changes")
    for change in changes:
        if set(change) != {"refs", "observation", "change", "check"}:
            raise ValueError("Invalid change schema")
        if not isinstance(change["refs"], list) or not change["refs"] or not set(change["refs"]) <= refs:
            raise ValueError("A change cites missing evidence")
        if not all(
            isinstance(change[k], str) and change[k].strip() for k in ("observation", "change", "check")
        ):
            raise ValueError("Incomplete change description")
    return (prompt + "\n").encode("utf-8"), changes


def write_version(directory, version, prompt, report):
    """Publish the complete report first. Hard links never replace a concurrent version."""
    with tempfile.TemporaryDirectory(dir=directory) as work:
        staged = Path(work) / "prompt"
        staged.write_bytes(prompt)
        meta = Path(work) / "report"
        meta.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        destination = directory / f"{version}.json"
        os.link(meta, destination)
        try:
            os.link(staged, directory / f"{version}.txt")
        except OSError:
            destination.unlink()
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--base-version", required=True, help="existing version, e.g. v1")
    parser.add_argument("--run", type=Path, action="append", default=[], help="results/<run_id>, repeatable")
    parser.add_argument(
        "--evidence", type=Path, action="append", default=[], help="trusted --dry-run JSON, or - for stdin"
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--dry-run", action="store_true", help="export trace features to stdout without calling AI Studio"
    )
    mode.add_argument("--new-version", help="new candidate name, e.g. v2")
    parser.add_argument("--prompt-dir", type=Path, default=HERE / "prompts")
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--env-file", type=Path, default=Path.home() / ".env")
    args = parser.parse_args()
    version = args.new_version
    for name in (args.base_version, version):
        if name is not None and not re.fullmatch(r"v(?:0|[1-9]\d*)", name):
            parser.error("Use a version like v1")
    if version and int(version[1:]) <= int(args.base_version[1:]):
        parser.error("The new version must be higher than the base version")
    directory = args.prompt_dir
    if version and any((directory / f"{version}.{ext}").exists() for ext in ("txt", "json")):
        parser.error(f"{version} already exists. Choose a new version.")
    os.umask(0o077)
    base = (directory / f"{args.base_version}.txt").read_bytes()
    packet = collect(args.run, args.evidence, args.base_version, digest(base))
    payload, refs = model_input(base.decode("utf-8"), packet)
    if args.dry_run:
        print(json.dumps(packet, ensure_ascii=False))
        return
    instruction = INSTRUCTION.read_text(encoding="utf-8")
    answer, usage = generate(instruction, payload, args.model, args.env_file)
    prompt, changes = validate(answer, refs, packet["traces"])
    if any(p.read_bytes().strip() == prompt.strip() for p in directory.glob("*.txt")):
        raise ValueError("The optimizer reproduced an existing prompt")
    sources = {}
    for index, trace in enumerate(packet["traces"], 1):
        sources[f"T{index}"] = {
            key: trace[key] for key in ("benchmark", "run", "problem", "attempt", "result", "counts")
        }
    report = {
        "optimization_tag": "prompt",
        "prompt_version": version,
        "prompt_sha256": digest(prompt),
        "base_version": args.base_version,
        "base_sha256": digest(base),
        "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "optimizer_model": args.model,
        "optimizer_usage": usage,
        "instruction_sha256": digest(instruction.encode()),
        "input_sha256": digest(payload.encode()),
        "sources": sources,
        "changes": changes,
    }
    write_version(directory, version, prompt, report)
    print(f"Candidate: {directory / (version + '.txt')}\nReport: {directory / (version + '.json')}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, ImportError, http.client.HTTPException, csv.Error) as error:
        sys.exit(f"Optimization failed: {error}")
    except (KeyError, TypeError, IndexError, AttributeError):
        sys.exit("Optimization failed: invalid trace, provider response or optimizer JSON structure")
