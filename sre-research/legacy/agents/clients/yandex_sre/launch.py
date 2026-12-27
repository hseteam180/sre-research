"""Load only the requested home .env fields in memory, then start SREGym."""

import argparse
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values


def load_settings(path: Path, model: str, judge_model: str):
    values = dotenv_values(path, interpolate=False)
    required = ("API_KEY", "PROJECT", "BASE_URL")
    missing = [key for key in required if not values.get(key)]
    if missing:
        raise ValueError("Missing configuration fields: " + ", ".join(missing))
    project = (values["PROJECT"] or "").strip()
    base = (values["BASE_URL"] or "").rstrip("/")
    if base.endswith("/chat/completions"):
        base = base[: -len("/chat/completions")]
    uri = urlsplit(base)
    if uri.scheme != "https" or not uri.hostname or uri.username or uri.password or uri.query or uri.fragment:
        raise ValueError("Expected a plain HTTPS API endpoint")

    def qualified(name):
        name = name.removeprefix("openai/")
        return name if name.startswith("gpt://") else f"gpt://{project}/{name}"

    return {
        "key": values["API_KEY"],
        "project": project,
        "base": base,
        "model": qualified(model),
        "judge": "openai/" + qualified(judge_model),
    }


def main():
    parser = argparse.ArgumentParser(
        description="Run the Yandex AI Studio SRE candidate using the home .env file"
    )
    parser.add_argument("--env-file", type=Path, default=Path.home() / ".env")
    parser.add_argument("--model", default="deepseek-v4.1-flash/latest")
    parser.add_argument("--judge-model", default="deepseek-v4.1-flash/latest")
    parser.add_argument("--probe", action="store_true")
    args, remaining = parser.parse_known_args()
    if "--agent" in remaining:
        parser.error("This launcher selects yandex_sre; use stand for other agents")
    try:
        settings = load_settings(args.env_file, args.model, args.judge_model)
    except (ValueError, OSError):
        raise SystemExit(
            "Could not load AI Studio settings; verify API_KEY, PROJECT and BASE_URL in the requested file"
        )
    os.environ.update(
        {
            "AGENT_API_KEY": settings["key"],
            "AGENT_API_BASE": settings["base"],
            "JUDGE_API_KEY": settings["key"],
            "JUDGE_API_BASE": settings["base"],
            "OPENAI_PROJECT_ID": settings["project"],
            "AGENT_MODEL_ID": settings["model"],
        }
    )
    if args.probe:
        import tempfile
        from clients.yandex_sre.backend import YandexBackend
        from clients.yandex_sre.driver import PROBE_TASK

        backend = YandexBackend(settings["model"])
        backend.max_tokens = 512
        with tempfile.TemporaryDirectory(prefix="yc-sre-probe-") as folder:
            reply = backend.complete([{"role": "user", "content": PROBE_TASK}], step_dir=Path(folder))
        if reply.error or not reply.content.strip():
            raise SystemExit("AI Studio candidate probe failed: " + (reply.error or "empty response"))
        print("AI Studio candidate probe: OK")
        return
    command = [
        sys.executable,
        "main.py",
        "--agent",
        "yandex_sre",
        "--model",
        settings["model"],
        "--judge-model",
        settings["judge"],
        "--allow-agent-endpoint",
        settings["base"],
        "--agent-timeout",
        "900",
        *remaining,
    ]
    if not remaining:
        print("Specify --problem <id> or --suite sregym-lite; no evaluation was started.")
        return
    os.environ.setdefault("SREGYM_AGENT_IMAGE", "sregym-yandex-sre:0.4")
    print("Starting yandex_sre; credentials loaded in memory from the selected user .env file.", flush=True)
    os.execv(sys.executable, command)


if __name__ == "__main__":
    main()
