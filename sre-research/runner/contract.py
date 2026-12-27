"""The complete set of non-secret controls accepted by the standalone runner."""

BOUNDS = {
    "agent_timeout": (60, 7200),
    "command_cap": (1, 100),
    "wrap_up": (1, 10),
    "diagnosis_share": (0.1, 0.9),
    "retry_wait": (0, 60),
    "command_timeout": (1, 600),
    "max_calls": (1, 256),
    "max_tokens": (1, 32768),
    "context_chars": (8000, 500000),
    "token_budget": (1000, 2000000),
    "request_timeout": (5, 600),
    "retries": (0, 5),
}


def parameters(settings):
    for k, (lo, hi) in BOUNDS.items():
        v = settings[k]
        if (type(v) is not int and not (k == "diagnosis_share" and type(v) is float)) or not lo <= v <= hi:
            raise ValueError("Invalid execution limit")
    return {k: settings[k] for k in (*BOUNDS, "agent_model", "judge_model", "profile")}
