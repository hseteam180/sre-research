"""Public API contracts. Raw traces and provider configuration never cross this boundary."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from configuration import ModelName

ModelId = Annotated[int, Field(gt=0, lt=2**53, strict=True)]
Count = Annotated[int, Field(ge=1, le=5, strict=True)]
Role = Literal["viewer", "researcher", "admin"]
Method = Literal["prompt", "workflow"]
Purpose = Literal["development", "evaluation", "history"]
State = Literal["queued", "building", "running", "optimizing", "failed", "stopped", "done"]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Issue(BaseModel):
    field: str
    reason: str


class ErrorResponse(BaseModel):
    error: str
    issues: list[Issue] = Field(default_factory=list)


class ServiceInfo(BaseModel):
    service: str
    research: str
    model: str
    methods: list[Method]
    metric: str


class Health(BaseModel):
    service: str = "sre-research-studio"
    ready: bool
    worker_online: bool


class Login(Input):
    username: str = Field(min_length=1, max_length=80)
    password: SecretStr = Field(min_length=1, max_length=256)


class Token(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    role: Role
    user_id: int


class Parameters(BaseModel):
    model: str
    label: str
    method: Literal["baseline", "manual", "workflow", "prompt"]
    temperature: float
    max_tokens: int
    sha: str


class VersionInput(Input):
    model: ModelName | None = None
    prompt: str = Field(min_length=1, max_length=32000)
    temperature: float = Field(ge=0, le=2)
    max_tokens: int = Field(ge=1, le=32768)


class NewAgent(VersionInput):
    name: str = Field(min_length=1, max_length=80)


class Agent(BaseModel):
    id: int
    name: str
    created: datetime


class NewVersion(VersionInput):
    parent: ModelId


class TemplateInput(Input):
    previous: ModelId
    method: Method
    text: str = Field(min_length=1, max_length=48000)


class Instruction(BaseModel):
    revision: int
    text: str
    method: Method
    sha: str


class Template(Instruction):
    id: int
    created: datetime


class Source(BaseModel):
    benchmark: str
    run: str
    problem: str
    attempt: int


class Change(BaseModel):
    refs: list[str]
    observation: str
    change: str
    check: str


class Report(BaseModel):
    changes: list[Change] = Field(default_factory=list)
    sources: dict[str, Source] = Field(default_factory=dict)
    optimizer_usage: dict[str, int] = Field(default_factory=dict)
    optimizer_model: str | None = None
    input_sha256: str | None = None
    template: Instruction | None = None
    available_traces: int | None = None
    job: int | None = None
    runs: list[int] = Field(default_factory=list)


class Version(Parameters):
    id: int
    agent: int
    parent: int | None
    prompt: str
    created: datetime
    report: Report
    best: int | None = None


class StandInput(Input):
    id: ModelId | None = None
    name: str = Field(min_length=1, max_length=80)
    engine: str = Field(min_length=1, max_length=100)
    enabled: bool
    target: str = Field(min_length=1, max_length=160)
    attempts: Count


class Stand(StandInput):
    id: ModelId


class Confirmed(Input):
    settings_revision: int | None = Field(None, ge=0)
    version_id: ModelId
    confirm: bool = Field(description="Явное согласие на расход токенов AI Studio")


class ExperimentCreate(Confirmed):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "version_id": 3,
                    "stand_id": 1,
                    "target": "network_policy_block",
                    "attempts": 1,
                    "purpose": "development",
                    "cycles": 1,
                    "confirm": False,
                },
                {
                    "version_id": 3,
                    "stand_id": 1,
                    "target": "sregym-lite",
                    "attempts": 2,
                    "cycles": 3,
                    "purpose": "development",
                    "method": "prompt",
                    "template_id": 1,
                    "confirm": False,
                },
            ]
        }
    )
    stand_id: ModelId
    target: str = Field(pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_-]{0,159}$", examples=["network_policy_block"])
    attempts: Count = 1
    purpose: Literal["development", "evaluation"]
    cycles: Count = 1
    method: Method | None = None
    template_id: ModelId | None = None

    @model_validator(mode="after")
    def check_cycles(self):
        if self.cycles > 1 and (self.purpose != "development" or not self.method or not self.template_id):
            raise ValueError("Для серии нужны учебный прогон, метод и редакция шаблона")
        if self.cycles == 1 and (self.method or self.template_id):
            raise ValueError("Для одного прогона метод и шаблон не нужны")
        return self


class OptimizationCreate(Confirmed):
    runs: list[ModelId] = Field(min_length=1, max_length=25)
    method: Method
    template_id: ModelId


class Plan(BaseModel):
    stand: int
    engine: str
    name: str
    target: str
    attempts: int
    total: int
    purpose: Purpose
    dataset_version: str | None = Field(
        default=None, description="Хеш определения набора задач. Для старых запусков может быть неизвестен"
    )


class Job(BaseModel):
    configuration: dict | None = None
    id: int
    owner: int | None = None
    kind: Literal["launch", "optimize"]
    version: int
    current: int
    cycle: int
    cycles: int
    state: State
    stop: bool
    candidates: list[int]
    created: datetime
    started: datetime | None = None
    ended: datetime | None = None
    run: int | None = None
    sources: list[int] | None = None
    method: Method | None = None
    template: int | None = None
    plan: Plan | None = None
    error: str | None = None


class Coverage(BaseModel):
    diagnosis: int
    mitigation: int
    localization: int
    tokens: int


class Summary(BaseModel):
    total: int
    n: int = Field(description="Знаменатель E2E, включая тайм-ауты агента")
    wins: int
    excluded: int
    unknown: int
    e2e: float | None = Field(description="Успешные диагноз и исправление в одной попытке, доля от 0 до 1")
    diagnosis: float | None
    mitigation: float | None
    localization: float | None
    tokens: int | None
    avg_tokens: float | None
    coverage: Coverage


class Progress(BaseModel):
    problem: str
    attempt: str
    stage: str


class Phase(BaseModel):
    phase: str
    seconds: float | None


class Attempt(BaseModel):
    problem: str
    attempt: int
    status: Literal["complete", "unknown", "incomplete", "infra"]
    success: bool | None
    diagnosis: bool | None
    mitigation: bool | None
    localization: float | None
    accuracy: float | None
    tokens: int | None
    ttl: float | None
    ttm: float | None
    submission: str
    reason: str
    phases: list[Phase]


class Run(BaseModel):
    configuration: dict | None = None
    id: int
    version: int
    plan: Plan
    job: int | None
    cycle: int
    state: State
    native: str | None
    created: datetime
    ended: datetime | None = None
    current: Progress | None = None
    summary: Summary
    error: str | None = None
    driver_exit: int | None = None


class Experiment(Run):
    parameters: Parameters


class ExperimentPage(BaseModel):
    total: int
    items: list[Experiment]


class ScenarioMetrics(BaseModel):
    problem: str
    summary: Summary


class Metrics(BaseModel):
    experiment_id: int
    is_final: bool
    summary: Summary
    scenarios: list[ScenarioMetrics]


class Comparison(BaseModel):
    comparable: bool
    warnings: list[str]
    experiments: list[Experiment]
    common_scenarios: list[str]
    common_metrics: list[Summary]
    delta_e2e: list[float | None] = Field(description="Разница с первым прогоном в долях, по порядку запроса")
    delta_avg_tokens: list[float | None]


class Snapshot(BaseModel):
    settings: dict
    worker: dict
    archives: list[dict]
    preview: bool = False
    agents: list[Agent]
    versions: list[Version]
    jobs: list[Job]
    runs: list[Run]
    stands: list[Stand]
    templates: list[Template]
    engines: dict[str, list[str]]


class ForwardCreate(Confirmed):
    incident: str = Field(min_length=1, max_length=4000)
    observations: list[Annotated[str, Field(min_length=1, max_length=1000)]] = Field(
        default_factory=list, max_length=8
    )


class ForwardResult(BaseModel):
    version_id: int
    response: str
    tokens: int | None


class Latency(BaseModel):
    mean: float
    p50: float
    p90: float
    p95: float
    p99: float


class HttpStats(BaseModel):
    total_requests: int
    successful_requests: int
    failed_requests: int
    requests_by_status: dict[int, int]
    requests_by_route: dict[str, int]
    response_time_ms: Latency | None


class HistoryDeleted(BaseModel):
    deleted: int
