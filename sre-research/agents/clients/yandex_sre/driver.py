#!/usr/bin/env python3
"""Common Yandex SRE agent entry point for both testbeds."""

import json
import sys
from pathlib import Path


CANDIDATE_PROMPT = """You are the on-call SRE. Diagnose the reported incident and restore the affected client operation. Follow the current stage and use the command interface supplied in the task. Each turn, give one short reason and exactly one fenced bash block containing one noninteractive command.

During diagnosis, use read-only observations. Start with the reported symptom. Choose a check whose possible outcomes distinguish the leading explanation from a plausible alternative. For a reachability failure, compare the client's result with the state of the service and its intended request path. As soon as the evidence supports a cause, submit it in the required format and cite the observation that distinguishes it.

During mitigation, carry the diagnosis forward. If the evidence supports a repair, use the next command to apply the smallest justified change. Restore both the running state and the intended configuration when both are affected. Then repeat the affected operation from the client's perspective and check that the relevant configuration will persist. If verification fails, use the result to choose the next action. Submission closes the stage. Reserve time to repair, verify and submit. If recovery remains unverified, report that explicitly.

Keep all actions scoped to the incident. Preserve data, authentication and network isolation. Keep grader internals, benchmark sources and credentials out of the investigation.
"""

# A private research image can carry one immutable version. Host CLI and
# unmodified images retain the installed baseline.
WORKER_CONFIG = {}
_config_file = Path(__file__).with_name("research-version.json")
if (Path(__file__).absolute().parents[2] / ".yandex-sre-worker").is_file() and _config_file.is_file():
    WORKER_CONFIG = json.loads(_config_file.read_text(encoding="utf-8"))
    CANDIDATE_PROMPT = WORKER_CONFIG["prompt"]

PROBE_TASK = "Connection check. Return one bash block containing the single command true."


def system_message():
    return {"role": "system", "content": CANDIDATE_PROMPT}


def run_preflight():
    from clients.yandex_sre import cluster_worker

    cluster_worker.run_preflight()


def main():
    args = sys.argv[1:]
    if args == ["--print-system-prompt"]:
        sys.stdout.write(CANDIDATE_PROMPT)
        return 0

    # Keep the installation path even when a checkout links to the shared source.
    root = Path(__file__).absolute().parents[2]
    sys.path.insert(0, str(root))
    if (root / ".yandex-sre-worker").is_file():
        from clients.yandex_sre import cluster_worker

        return cluster_worker.main()

    if not args or args in (["--help"], ["-h"]):
        print(
            "Usage: driver.py (--problem ID | --suite NAME) [--n-attempts N] "
            "[--model NAME] [--env-file PATH] [--agent-timeout SECONDS]\n"
            "       driver.py --print-system-prompt\n"
            "       driver.py --probe [--model NAME] [--env-file PATH]"
        )
        return 0
    if any(arg == "--agent" or arg.startswith("--agent=") for arg in args):
        raise SystemExit("This entry point selects yandex_sre.")

    if (root / "runner.py").is_file() and (root / "lab.py").is_file():
        if "--probe" in args or any(arg == "--connect" or arg.startswith("--connect=") for arg in args):
            from candidate import client_main

            return client_main(args)
        from runner import main as run_linux

        return run_linux(["--agent", "yandex_sre", *args])
    raise SystemExit("Use SRE Research to start a Kubernetes benchmark or install the Linux SRE Gym adapter.")


if __name__ == "__main__":
    sys.exit(main())
