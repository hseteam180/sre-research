"""External adapter to upstream 5ed86a8f. Installed outside the checkout."""

import json
import os
import runpy
import sys
from pathlib import Path
from urllib.parse import urlsplit


def endpoint(url):
    p = urlsplit(url)
    if (
        p.scheme != "https"
        or p.hostname not in ("ai.api.cloud.yandex.net", "llm.api.cloud.yandex.net")
        or p.port not in (443, None)
        or p.username is not None
        or p.password is not None
        or p.query
        or p.fragment
    ):
        raise ValueError("Invalid provider")
    return url


def install_provider():
    from sregym.service import container_runner
    from sregym.service.internet_policy import EndpointRule

    original = container_runner.provider_endpoint_rules

    def rules(policy, environment, *, codex_subscription_auth=False):
        if policy.agent_name != "yandex_sre":
            return original(policy, environment, codex_subscription_auth=codex_subscription_auth)
        base = endpoint(environment.get("AGENT_API_BASE", ""))
        if not policy.is_filtered or base != os.environ["AGENT_API_BASE"]:
            raise ValueError("Require the selected filtered provider")
        return (EndpointRule.host_from_url(base),)

    # Scope the provider extension to this Python process. No writes to upstream.
    container_runner.provider_endpoint_rules = rules
    return rules


def registry(path, config):
    import yaml
    from sregym.agent_registry import list_agents

    original = Path("agents.yaml")
    data = yaml.safe_load(original.read_text())
    if "yandex_sre" in list_agents(original):
        raise ValueError("Conflicting registration")
    mapping = {
        "MINI_SRE_HARD_CAP": "command_cap",
        "MINI_SRE_WRAP_UP_CALLS": "wrap_up",
        "MINI_SRE_DIAGNOSIS_SHARE": "diagnosis_share",
        "MINI_SRE_RETRY_WAIT_S": "retry_wait",
        "MINI_SRE_COMMAND_TIMEOUT": "command_timeout",
        "MINI_SRE_ATTEMPT_S": "agent_timeout",
        "YC_SRE_MAX_MODEL_CALLS": "max_calls",
        "YC_SRE_MAX_OUTPUT_TOKENS": "max_tokens",
        "YC_SRE_CONTEXT_CHARS": "context_chars",
        "YC_SRE_TOKEN_BUDGET": "token_budget",
        "YC_SRE_REQUEST_TIMEOUT": "request_timeout",
        "YC_SRE_RETRIES": "retries",
    }
    data["agents"].append(
        dict(
            name="yandex_sre",
            kickoff_command="python3 /opt/sregym/clients/yandex_sre/driver.py",
            kickoff_workdir=".",
            container_isolation=True,
            kickoff_env={k: str(config[v]) for k, v in mapping.items()},
        )
    )
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    loaded = list_agents(path)
    if any(loaded[k] != v for k, v in list_agents(original).items()):
        raise ValueError("Changed upstream registration")
    os.environ["SREGYM_AGENT_REGISTRY"] = str(path)


def main():
    sys.path.insert(0, str(Path.cwd()))
    params = json.loads(sys.stdin.buffer.readline(100000))
    settings = params.pop("auth")
    base = endpoint(settings["BASE_URL"])
    config = params["config"]
    registry(Path(params["registry"]), config)
    model = "gpt://" + settings["PROJECT"] + "/"
    os.environ.update(
        AGENT_API_KEY=settings["API_KEY"],
        AGENT_API_BASE=base,
        JUDGE_API_KEY=settings["API_KEY"],
        JUDGE_API_BASE=base,
        OPENAI_PROJECT_ID=settings["PROJECT"],
        AGENT_MODEL_ID=model + config["agent_model"],
    )
    rules = install_provider()
    if params.get("check"):
        from sregym.agent_registry import list_agents, registry_path
        from sregym.service.internet_policy import InternetPolicy

        policy = InternetPolicy.from_mode(
            "filtered", agent_name="yandex_sre", model_id=model + config["agent_model"]
        )
        if len(rules(policy, os.environ)) != 1 or "yandex_sre" not in list_agents(registry_path(Path.cwd())):
            raise RuntimeError("Adapter check failed")
        sys.argv = ["main.py", "--help"]
        try:
            runpy.run_path("main.py", run_name="__main__")
        except SystemExit as exc:
            if exc.code != 0:
                raise
        print("checked")
        return
    target = params["target"]
    sys.argv = [
        "main.py",
        "--agent",
        "yandex_sre",
        "--internet-access",
        "filtered",
        "--model",
        model + config["agent_model"],
        "--judge-model",
        "openai/" + model + config["judge_model"],
        "--agent-timeout",
        str(config["agent_timeout"]),
        "--profile",
        config["profile"],
        "--n-attempts",
        str(params["attempts"]),
        "--suite" if target == "sregym-lite" else "--problem",
        target,
    ]
    runpy.run_path("main.py", run_name="__main__")


if __name__ == "__main__":
    main()
