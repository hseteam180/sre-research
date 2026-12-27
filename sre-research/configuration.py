"""Versioned research settings. Only an opaque credential name crosses the API."""

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select

from database import Problem, Profile, Worker

DEFAULT_MODEL = "deepseek-v4.1-flash/latest"
ModelName = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,80}(/[a-zA-Z0-9_.-]{1,60})?$")]
KeyName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,39}$")]
Endpoint = Annotated[
    str,
    Field(
        pattern=r"^$|^https://(ai|llm)\.api\.cloud\.yandex\.net(/v1|/foundationModels/v1|/v1/chat/completions)?/?$"
    ),
]


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    credential: KeyName = "default"
    base_url: Endpoint = ""
    project: str = Field("", pattern=r"^$|^[a-z0-9]{20}$")
    agent_model: ModelName = DEFAULT_MODEL
    judge_model: ModelName = DEFAULT_MODEL
    temperature: float = Field(0.1, ge=0, le=2)
    max_tokens: int = Field(4096, ge=1, le=32768)
    max_calls: int = Field(32, ge=1, le=256)
    token_budget: int = Field(120000, ge=1000, le=2000000)
    context_chars: int = Field(24000, ge=8000, le=500000)
    command_cap: int = Field(8, ge=1, le=100)
    wrap_up: int = Field(2, ge=1, le=10)
    diagnosis_share: float = Field(0.55, ge=0.1, le=0.9)
    agent_timeout: int = Field(900, ge=60, le=7200)
    command_timeout: int = Field(60, ge=1, le=600)
    request_timeout: int = Field(120, ge=5, le=600)
    retries: int = Field(2, ge=0, le=5)
    retry_wait: int = Field(2, ge=0, le=60)
    optimizer_model: ModelName = DEFAULT_MODEL
    optimizer_temperature: float = Field(0.1, ge=0, le=2)
    optimizer_max_tokens: int = Field(8192, ge=512, le=32768)
    optimizer_timeout: int = Field(180, ge=5, le=900)
    cycles: int = Field(1, ge=1, le=5)
    parallelism: Literal[1] = 1
    stop_at_e2e: int = Field(0, ge=0, le=100)
    profile: Literal["full", "svelte"] = "full"
    log_days: int = Field(0, ge=0, le=3650)
    trace_days: int = Field(0, ge=0, le=3650)
    artifact_days: int = Field(0, ge=0, le=3650)

    @model_validator(mode="after")
    def limits(self):
        if self.token_budget <= self.max_tokens or self.agent_timeout < max(
            self.command_timeout, self.request_timeout
        ):
            raise ValueError("Проверьте бюджет токенов и таймауты")
        if self.project and re.match("^(?:y0|y1|t1|aqad)", self.project):
            raise ValueError("Введите идентификатор проекта")
        return self


class EditSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    previous: int = Field(ge=0)
    values: Settings


def current(db):
    row = db.scalar(select(Profile).order_by(Profile.id.desc()).limit(1))
    return dict(
        revision=row.id if row else 0, values=Settings.model_validate(row.payload if row else {}).model_dump()
    )


def freeze(db, expected=None):
    config = current(db)
    if expected is not None and config["revision"] != expected:
        raise Problem("Настройки изменились. Проверьте план перед подтверждением.", 409)
    return config


def pin(db, expected):
    config = freeze(db, expected)
    info = db.get(Worker, "sregym").info or {}
    if info.get("provider") is not None:
        if info.get("settings_revision") != config["revision"]:
            raise Problem(
                "Исполнитель проверяет новые настройки. Повторите подтверждение через несколько секунд.", 409
            )
        provider = info["provider"]
        if not provider.get("profile_sha256"):
            raise Problem("Профиль доступа к AI Studio недоступен", 503)
        config["values"].update(base_url=provider["endpoint"], profile_sha256=provider["profile_sha256"])
    return config


def update(db, change, now):
    old = freeze(db, change.previous)
    worker = db.get(Worker, "sregym")
    credentials = (worker.info or {}).get("credentials", {}) if worker else {}
    if (
        change.values.credential != old["values"]["credential"]
        and change.values.credential not in credentials
    ):
        raise Problem("Неизвестный профиль доступа")
    obj = Profile(payload=change.values.model_dump(), created=now)
    db.add(obj)
    db.flush()
    return current(db)
