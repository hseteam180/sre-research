"""Label a prompt experiment around the production driver, outside the agent and grader."""

import argparse
import csv
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path("/opt/sregym")
DRIVER = ROOT / "clients/yandex_sre/driver.py"
VERSIONS = Path(__file__).resolve().parent / "prompts"
AGENT = "yandex_sre"
NATIVE_CSV = AGENT + "_ALL_results.csv"


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def json_file(path, data):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as out:
        json.dump(data, out, ensure_ascii=False, indent=2)
        out.write("\n")
    os.replace(out.name, path)


def label_csv(path, labels):
    mode = stat.S_IMODE(path.stat().st_mode)
    with path.open(newline="") as src:
        reader = csv.DictReader(src)
        if not reader.fieldnames:
            raise ValueError(f"Missing CSV header in {path.name}")
        fields = list(dict.fromkeys([*reader.fieldnames, *labels]))
        with tempfile.NamedTemporaryFile("w", newline="", dir=path.parent, delete=False) as out:
            writer = csv.DictWriter(out, fields)
            writer.writeheader()
            for row in reader:
                if any(row.get(k) not in (None, "", v) for k, v in labels.items()):
                    raise ValueError("This result already belongs to another prompt revision")
                writer.writerow(dict(row, **labels))
    os.chmod(out.name, mode)
    os.replace(out.name, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--problem")
    selection.add_argument("--suite")
    parser.add_argument("--n-attempts", type=int, default=1)
    parser.add_argument("--version", help="optional expected prompt revision")
    args = parser.parse_args()
    if args.n_attempts < 1:
        parser.error("--n-attempts must be positive")
    os.umask(0o077)
    command = [sys.executable, str(DRIVER)]
    prompt = subprocess.check_output(command + ["--print-system-prompt"])
    matches = [p.stem for p in VERSIONS.glob("*.txt") if p.read_bytes() == prompt]
    if len(matches) != 1 or (args.version and args.version != matches[0]):
        parser.error("The installed system prompt does not match the selected revision")
    version = matches[0]
    labels = {
        "optimization_tag": "prompt",
        "prompt_version": version,
        "prompt_sha256": hashlib.sha256(prompt).hexdigest(),
    }
    experiment = (
        datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + version + "-" + uuid.uuid4().hex[:8]
    )
    job = ROOT / ".deployment/prompt-experiments" / experiment
    job.mkdir(parents=True)
    flags = ["--problem", args.problem] if args.problem else ["--suite", args.suite]
    command += [*flags, "--n-attempts", str(args.n_attempts)]
    metadata = {
        **labels,
        "experiment": experiment,
        "benchmark": "linux" if (ROOT / "lab.py").is_file() else "sregym",
        "problem": args.problem,
        "suite": args.suite,
        "attempts": args.n_attempts,
        "started_utc": now(),
        "state": "starting",
    }
    json_file(job / "experiment.json", metadata)
    (job / "system-prompt.txt").write_bytes(prompt)
    print("Experiment:", job, flush=True)
    if metadata["benchmark"] == "sregym":
        image = os.environ.get("SREGYM_AGENT_IMAGE", "sregym-yandex-sre:0.4")
        metadata["image_id"] = subprocess.check_output(
            ["docker", "image", "inspect", "--format", "{{.Id}}", image], text=True
        ).strip()
        baked = subprocess.check_output(
            [
                "docker",
                "run",
                "--rm",
                "--network=none",
                "--entrypoint",
                "python3",
                image,
                str(DRIVER),
                "--print-system-prompt",
            ]
        )
        if baked != prompt:
            raise SystemExit("Container and host prompt hashes differ")
    results = ROOT / "results"
    before = {p.name for p in results.iterdir() if p.is_dir()}
    log = job / "console.log"
    with log.open("wb") as stream:
        proc = subprocess.Popen(
            command, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT
        )
        metadata.update(state="running", pid=proc.pid)
        json_file(job / "experiment.json", metadata)
        code = proc.wait()
    metadata.update(driver_exit_code=code, ended_utc=now(), state="driver_finished")
    json_file(job / "experiment.json", metadata)
    # Bind labels to the CSV named by this process, never to the globally latest run.
    reported = set()
    pattern = re.compile(r"results/([A-Za-z0-9_.-]+)/" + re.escape(NATIVE_CSV))
    with log.open(errors="replace") as stream:
        for line in stream:
            reported.update(pattern.findall(re.sub(r"\x1b\[[0-9;]*m", "", line)))
    folders = [p for p in results.iterdir() if p.name not in before and (p / NATIVE_CSV).is_file()]
    announced = [p for p in folders if p.name in reported]
    if len(announced) != 1:
        metadata.update(state="needs_result_link")
        json_file(job / "experiment.json", metadata)
        raise SystemExit("No unique native CSV in this run's log. Preserved the experiment record.")
    (native,) = announced
    metadata.update(state="finished", native_run=native.name)
    label_csv(native / NATIVE_CSV, labels)
    for per_problem in (native / AGENT).glob("*/*_results.csv"):
        label_csv(per_problem, labels)
    for filename in ("run.json", "status.json"):
        path = native / filename
        if path.is_file():
            json_file(path, {**json.loads(path.read_text()), **labels})
    json_file(native / "prompt-optimization.json", metadata)
    json_file(job / "experiment.json", metadata)
    print("Tagged results:", native / NATIVE_CSV, flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
