#!/usr/bin/env python3
"""Single-stand runner. One versioned JSON request on stdin, JSON or tar on stdout.
No PostgreSQL, SSH keys, optimization code, user-selected paths or shell commands.
"""

import ast
import base64
import hashlib
import ipaddress
import json
from typing import TYPE_CHECKING
import os
import re
import signal
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
ROOT = BASE / "sregym"
RUNTIME = BASE / "runtime"
RESULTS = ROOT / "results"
PIN = "5ed86a8fdfa98637dbd3c8bac6a9a6228ed5d5c0"
NAME = r"[0-9]{4}_[0-9]{4}(?:_[0-9]+)?"
CSV = "yandex_sre_ALL_results.csv"


def checked(condition):
    if not condition:
        raise ValueError("Invalid request or inconsistent installation")


def command(*args):
    return subprocess.check_output(args, cwd=ROOT, text=True, timeout=20, stderr=subprocess.DEVNULL).strip()


def capabilities():
    checked(
        command("git", "rev-parse", "HEAD") == PIN
        and not command("git", "status", "--porcelain", "--untracked-files=no")
    )
    data = (ROOT / "sregym/conductor/problem_sets.py").read_text()
    problems = next(
        ast.literal_eval(n.value)
        for n in ast.parse(data).body
        if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", None) == "SREGYM_LITE_PROBLEMS"
    )
    checked(len(set(problems)) == 17 and (RUNTIME / "venv/bin/python").is_file() and RESULTS.is_dir())
    cluster = command(
        BASE / "tools/bin/kubectl",
        "--kubeconfig",
        RUNTIME / "kubeconfig",
        "--request-timeout=8s",
        "get",
        "namespace",
        "kube-system",
        "-o",
        "jsonpath={.metadata.uid}",
    )
    checked(cluster and command("docker", "version", "--format", "{{.Server.Version}}"))
    return dict(
        problems=problems,
        dataset_version="sregym-" + hashlib.sha256(data.encode()).hexdigest(),
        upstream=PIN,
        cluster_id=cluster,
        protocol=1,
    )


def environment(image):
    gateway = ipaddress.IPv4Address(
        command("docker", "network", "inspect", "bridge", "-f", "{{(index .IPAM.Config 0).Gateway}}")
    )
    checked(gateway.is_private and not gateway.is_unspecified and not gateway.is_loopback)
    return dict(
        PATH=f"{HERE}/bin:{BASE}/tools/bin:{RUNTIME}/venv/bin:/usr/local/bin:/usr/bin:/bin",
        HOME=str(Path.home()),
        LANG="C.UTF-8",
        KUBECONFIG=str(RUNTIME / "kubeconfig"),
        KIND_CLUSTER_NAME="sregym",
        SREGYM_CACHE_DIR=str(RUNTIME / "cache"),
        WAIT_FOR_POD_READY_TIMEOUT="1200",
        API_BIND_HOST=str(gateway),
        SREGYM_AGENT_IMAGE=image,
        COLUMNS="260",
        NO_COLOR="1",
        PYTHONUNBUFFERED="1",
        PYTHONDONTWRITEBYTECODE="1",
    )


def write(path, obj):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as out:
        json.dump(obj, out)
    os.replace(out.name, path)


def load(path):
    return json.loads(path.read_text())


def folder(native):
    checked(re.fullmatch(NAME, native))
    p = RESULTS / native
    checked(p.is_dir() and not p.is_symlink())
    return p


def files(path):
    checked(not path.is_symlink())
    for p in sorted(path.rglob("*")):
        checked(not p.is_symlink())
        if not p.is_dir():
            checked(p.is_file())
            yield p


def manifest(path):
    result = {}
    for p in files(path):
        with p.open("rb") as f:
            result[str(p.relative_to(path))] = hashlib.file_digest(f, "sha256").hexdigest()
    return result


def ticks(pid):
    return Path(f"/proc/{int(pid)}/stat").read_text().rsplit(")", 1)[1].split()[19]


def check_plan(plan):
    checked(set(plan) == {"image", "dataset_version", "target", "attempts", "config", "cluster_id"})
    caps = capabilities()
    checked(plan["cluster_id"] == caps["cluster_id"] and plan["dataset_version"] == caps["dataset_version"])
    checked(plan["target"] in ["sregym-lite", *caps["problems"]])
    checked(type(plan["attempts"]) is int and 1 <= plan["attempts"] <= 5)
    checked(re.fullmatch("sha256:[a-f0-9]{64}", plan["image"]))
    checked(command("docker", "image", "inspect", "-f", "{{.Id}}", plan["image"]) == plan["image"])
    if TYPE_CHECKING or __package__:
        from .contract import parameters
    else:
        from contract import parameters
    c = plan["config"]
    checked(c == parameters(c))
    for field in ("agent_model", "judge_model"):
        checked(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,80}(/[a-zA-Z0-9_.-]{1,60})?", c[field]))
    checked(
        c["profile"] in ("full", "svelte")
        and type(c["agent_timeout"]) is int
        and 60 <= c["agent_timeout"] <= 7200
    )


def invoke(work, plan, credentials, check=False):
    before = set(p.name for p in RESULTS.iterdir())
    proc = subprocess.Popen(
        [RUNTIME / "venv/bin/python", "-B", HERE / "entry.py"],
        env=environment(plan["image"]),
        cwd=ROOT,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    state = dict(state="running", pid=proc.pid, ticks=ticks(proc.pid))
    write(work / "status.json", state)
    payload = dict(plan, auth=credentials, registry=str(work / "registry.yaml"), check=check)
    proc.stdin.write(json.dumps(payload).encode() + b"\n")
    proc.stdin.close()
    announced = set()
    pattern = re.compile("results/(" + NAME + ")/" + re.escape(CSV))
    with (work / "driver.log").open("xb") as log:
        for line in proc.stdout:
            safe = line.replace(credentials["API_KEY"].encode(), b"[redacted]").replace(
                credentials["PROJECT"].encode(), b"[project]"
            )
            log.write(safe)
            announced.update(pattern.findall(re.sub(r"\x1b\[[0-9;]*m", "", safe.decode(errors="replace"))))
            if not state.get("native"):
                new = [
                    p.name for p in RESULTS.iterdir() if p.name not in before and re.fullmatch(NAME, p.name)
                ]
                if len(new) == 1:
                    state["native"] = new[0]
                    write(work / "status.json", state)
    code = proc.wait()
    if check:
        checked(code == 0)
        return {"adapter": True}
    checked(len(announced - before) == 1)
    native = (announced - before).pop()
    path = folder(native)
    checked((path / CSV).is_file())
    state = dict(state="finished", native=native, exit=code, manifest=manifest(path))
    write(work / "status.json", state)
    return state


def status(work):
    state = load(work / "status.json")
    if state["state"] == "running" and state.get("native"):
        path = folder(state["native"])
        progress = []
        for p in files(path):
            rel = str(p.relative_to(path))
            if re.fullmatch(
                r"yandex_sre/[\w-]+/(?:[\w-]+_results\.csv|phases_attempt\d+\.jsonl|run_\d+/mini_sre_results_[\w.-]+\.json)",
                rel,
            ):
                if p.stat().st_size <= 4_000_000:
                    progress.append((rel, p.stat().st_mtime_ns, base64.b64encode(p.read_bytes()).decode()))
        state["progress"] = progress
    return state


def dispatch(request):
    import fcntl

    checked(request.get("protocol") == 1)
    op = request["op"]
    checked(op in ("health", "capabilities", "prepare", "run", "status", "collect", "cancel", "cleanup"))
    if op in ("health", "capabilities"):
        return capabilities()
    key = request["execution"]
    checked(re.fullmatch("[a-f0-9]{32}", key))
    work = RUNTIME / "jobs" / key
    if op == "prepare":
        plan = request["plan"]
        check_plan(plan)
        work.mkdir(parents=True, mode=0o700)
        write(work / "plan.json", plan)
        write(work / "status.json", dict(state="prepared"))
        return dict(state="prepared")
    if op == "status":
        return status(work)
    if op == "cancel":
        state = load(work / "status.json")
        if state["state"] == "running" and ticks(state["pid"]) == state["ticks"]:
            os.kill(state["pid"], signal.SIGINT)
        return dict(state="stopping" if state["state"] == "running" else state["state"])
    with (RUNTIME / "cluster.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = load(work / "status.json")
        if op == "run":
            checked(state["state"] == "prepared")
            plan = load(work / "plan.json")
            check_plan(plan)
            write(work / "status.json", dict(state="starting"))
            return invoke(work, plan, request["auth"])
        checked(state["state"] == "finished")
        path = folder(state["native"])
        checked(manifest(path) == state["manifest"])
        if op == "collect":
            with tarfile.open(fileobj=sys.stdout.buffer, mode="w|gz") as tar:
                tar.add(path, arcname=path.name)
                tar.add(work / "driver.log", arcname="driver.log")
            return None
        checked(re.fullmatch("[0-9a-f]{64}", request["receipt"]))
        write(work / "receipt.json", dict(archive=request["receipt"]))
        # R1 never deletes native history. Only discard the temporary registration.
        (work / "registry.yaml").unlink(missing_ok=True)
        return dict(state="archived")


if __name__ == "__main__":
    os.umask(0o077)
    try:
        result = dispatch(json.loads(sys.stdin.buffer.readline(180000)))
        if result is not None:
            print(json.dumps(result))
    except Exception as exc:
        print(type(exc).__name__, file=sys.stderr)
        sys.exit(1)
