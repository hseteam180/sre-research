"""Worker-only connection profiles. The browser never supplies credentials or paths."""

import hashlib
import os
import re
import stat
from pathlib import Path
from urllib.parse import urlsplit


def directory():
    return Path(os.getenv("RESEARCH_KEYS", str(Path.home() / ".local/share/sre-research/secure/providers")))


def profile_path(name):
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", name):
        raise ValueError("Unknown credential profile")
    return Path.home() / ".env" if name == "default" else directory() / (name + ".env")


def validate(values):
    url = values["BASE_URL"].strip().rstrip("/").removesuffix("/chat/completions")
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname not in {"ai.api.cloud.yandex.net", "llm.api.cloud.yandex.net"}
        or parsed.port not in (443, None)
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or not re.fullmatch(r"/[A-Za-z0-9._/-]*|", parsed.path)
        or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", values["PROJECT"])
        or not values["API_KEY"]
    ):
        raise ValueError("Invalid AI Studio profile")
    return dict(API_KEY=values["API_KEY"], PROJECT=values["PROJECT"], BASE_URL=url)


def fingerprint(values):
    # The key is deliberately excluded. Rotation is independent of the experiment.
    return hashlib.sha256((values["BASE_URL"] + "\n" + values["PROJECT"]).encode()).hexdigest()


def describe(config):
    try:
        values = resolve(config)
        return {"endpoint": values["BASE_URL"], "profile_sha256": fingerprint(values)}
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return {}


def resolve(config):
    from dotenv import dotenv_values

    f = profile_path(config["credential"])
    mode = f.lstat()
    if not stat.S_ISREG(mode.st_mode) or mode.st_uid != os.getuid() or mode.st_mode & 0o077:
        raise ValueError("Private credential file required")
    values = dotenv_values(f, interpolate=False)
    for k in ("project", "base_url"):
        if config.get(k):
            values[k.upper()] = config[k]
    result = validate(values)
    if config.get("profile_sha256") and config["profile_sha256"] != fingerprint(result):
        raise ValueError("AI Studio profile changed")
    return result


def available():
    names = ["default"] + [
        p.stem for p in directory().glob("*.env") if re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", p.stem)
    ]
    status = {}
    for name in names:
        try:
            resolve({"credential": name})
            status[name] = True
        except (ValueError, KeyError, TypeError, OSError, AttributeError):
            status[name] = False
    return status


def check_tls(config):
    """Only a TLS handshake to the validated endpoint. No HTTP, credentials or billing."""
    import socket
    import ssl

    try:
        host = urlsplit(resolve(config)["BASE_URL"]).hostname
        with socket.create_connection((host, 443), timeout=4) as connection:
            with ssl.create_default_context().wrap_socket(connection, server_hostname=host) as stream:
                return bool(stream.version())
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return False
