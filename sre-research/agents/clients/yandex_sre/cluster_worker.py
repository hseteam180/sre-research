"""Candidate policy on SREGym's existing mini-sre execution and submission loop."""

import contextlib
import os
import signal
import subprocess
import time

from clients.yandex_sre.backend import YandexBackend
from clients.yandex_sre.driver import CANDIDATE_PROMPT

os.environ.setdefault("MINI_SRE_HARD_CAP", "8")
os.environ.setdefault("MINI_SRE_WRAP_UP_CALLS", "2")
os.environ.setdefault("MINI_SRE_DIAGNOSIS_SHARE", "0.55")
os.environ.setdefault("MINI_SRE_RETRY_WAIT_S", "2")
os.environ.setdefault("MINI_SRE_SESSION_REASONING", "0")

from clients.mini_sre import driver as base
from clients.mini_sre.tools import CommandResult

_original_run_stage = base.run_stage

MODEL_CREDENTIALS = {
    "API_KEY",
    "AGENT_API_KEY",
    "JUDGE_API_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
}
_backend = None


def make_backend(model, reasoning_effort=None):
    global _backend
    _backend = YandexBackend(model, reasoning_effort)
    return _backend


def safe_run_command(command, timeout, cwd=None):
    """Keep model credentials out of shell environments and redact tool output."""
    started = time.monotonic()
    shell_env = {k: v for k, v in os.environ.items() if k not in MODEL_CREDENTIALS}
    with subprocess.Popen(
        ["bash", "-lc", command],
        cwd=cwd,
        env=shell_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        text=True,
        errors="replace",
        start_new_session=True,
    ) as process:
        timed_out = False
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            stdout, stderr = process.communicate()
            stderr += "\n[command exceeded its time budget]"
        if _backend is not None:
            stdout, stderr = _backend.redact(stdout), _backend.redact(stderr)
        return CommandResult(
            stdout,
            stderr,
            124 if timed_out else process.returncode,
            round(time.monotonic() - started, 3),
            timed_out,
        )


def configure():
    base.make_backend = make_backend
    base.run_command = safe_run_command
    base.mini.system_text = lambda: CANDIDATE_PROMPT
    base.run_stage = budget_aware_run_stage


def budget_aware_run_stage(*args, **kwargs):
    result = _original_run_stage(*args, **kwargs)
    if result.termination_reason == "model_failure" and _backend is not None:
        reason = _backend.provider_stop_reason or _backend.budget_exhausted_reason
        if reason:
            result.termination_reason = reason
    return result


def run_preflight():
    configure()
    base.run_preflight()


def main():
    configure()
    base.main()
