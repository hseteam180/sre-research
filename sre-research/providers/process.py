"""Allowlist for child processes outside the web/database trust boundary."""

import os


def transport_environment():
    return {
        k: os.environ[k]
        for k in (
            "PATH",
            "LANG",
            "HOME",
            "USER",
            "SSH_AUTH_SOCK",
            "XDG_RUNTIME_DIR",
            "DOCKER_HOST",
            "DOCKER_CONTEXT",
        )
        if k in os.environ
    }
