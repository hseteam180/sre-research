"""SQLAlchemy storage shared by the API, the stand worker and the one-time importer."""

from __future__ import annotations

import os
from contextlib import contextmanager
from copy import deepcopy

from pydantic import JsonValue
from sqlalchemy import (
    JSON,
    BigInteger,
    ForeignKey,
    UniqueConstraint,
    create_engine,
    event,
    select,
    text,
)
from sqlalchemy.engine import URL
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship


class Problem(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class Base(DeclarativeBase):
    pass


class Entity(Base):
    __abstract__ = True
    id: Mapped[int] = mapped_column(primary_key=True)


class User(Entity):
    __tablename__ = "users"
    username: Mapped[str] = mapped_column(unique=True)
    password_hash: Mapped[str]
    role: Mapped[str]
    enabled: Mapped[bool] = mapped_column(default=True)
    revision: Mapped[int] = mapped_column(default=1)


class Agent(Entity):
    __tablename__ = "agents"
    name: Mapped[str] = mapped_column(unique=True)
    created: Mapped[str]


class Version(Entity):
    __tablename__ = "agent_versions"
    __table_args__ = (UniqueConstraint("agent", "label"),)
    agent: Mapped[int] = mapped_column(ForeignKey("agents.id"))
    label: Mapped[str]
    parent: Mapped[int | None] = mapped_column(ForeignKey("agent_versions.id"))
    method: Mapped[str]
    model: Mapped[str]
    temperature: Mapped[float]
    max_tokens: Mapped[int]
    prompt: Mapped[str]
    sha: Mapped[str]
    created: Mapped[str]
    imported: Mapped[bool] = mapped_column(default=False)
    report: Mapped[dict[str, JsonValue]] = mapped_column(JSON)


class Stand(Entity):
    __tablename__ = "stands"
    name: Mapped[str] = mapped_column(unique=True)
    engine: Mapped[str]
    enabled: Mapped[bool]
    target: Mapped[str]
    attempts: Mapped[int]


class Template(Entity):
    __tablename__ = "optimizer_templates"
    __table_args__ = (UniqueConstraint("method", "revision"),)
    method: Mapped[str]
    revision: Mapped[int]
    text: Mapped[str]
    sha: Mapped[str]
    created: Mapped[str]


class Profile(Entity):
    __tablename__ = "profiles"
    created: Mapped[str]
    payload: Mapped[dict[str, JsonValue]] = mapped_column(JSON)


class Archive(Base):
    __tablename__ = "archives"
    key: Mapped[str] = mapped_column(primary_key=True)
    experiment: Mapped[int | None] = mapped_column(ForeignKey("experiments.id"), unique=True)
    content: Mapped[dict[str, JsonValue]] = mapped_column(JSON)


class Worker(Base):
    info: Mapped[dict[str, JsonValue] | None] = mapped_column(JSON)
    __tablename__ = "worker_status"
    name: Mapped[str] = mapped_column(primary_key=True)
    heartbeat: Mapped[float]
    installations: Mapped[dict[str, JsonValue]] = mapped_column(JSON)


class Job(Entity):
    __tablename__ = "jobs"
    configuration: Mapped[dict[str, JsonValue] | None] = mapped_column(JSON)
    __table_args__ = (UniqueConstraint("owner", "kind", "request_key"),)
    kind: Mapped[str]
    owner: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    request_key: Mapped[str | None]
    request_hash: Mapped[str | None]
    version: Mapped[int] = mapped_column(ForeignKey("agent_versions.id"))
    current: Mapped[int] = mapped_column(ForeignKey("agent_versions.id"))
    run: Mapped[int | None]
    state: Mapped[str] = mapped_column(index=True)
    stop: Mapped[bool]
    cycle: Mapped[int]
    cycles: Mapped[int]
    plan: Mapped[dict[str, JsonValue] | None] = mapped_column(JSON)
    template: Mapped[int | None] = mapped_column(ForeignKey("optimizer_templates.id"))
    method: Mapped[str | None]
    sources: Mapped[list[int] | None] = mapped_column(JSON)
    candidates: Mapped[list[int]] = mapped_column(JSON)
    created: Mapped[str]
    started: Mapped[str | None]
    ended: Mapped[str | None]
    error: Mapped[str | None]


class Experiment(Entity):
    __tablename__ = "experiments"
    configuration: Mapped[dict[str, JsonValue] | None] = mapped_column(JSON)
    __table_args__ = (UniqueConstraint("job", "cycle"), UniqueConstraint("engine", "native"))
    version: Mapped[int] = mapped_column(ForeignKey("agent_versions.id"), index=True)
    job: Mapped[int | None] = mapped_column(ForeignKey("jobs.id"))
    cycle: Mapped[int]
    state: Mapped[str] = mapped_column(index=True)
    native: Mapped[str | None]
    stand: Mapped[int] = mapped_column(ForeignKey("stands.id"))
    engine: Mapped[str]
    name: Mapped[str]
    target: Mapped[str] = mapped_column(index=True)
    purpose: Mapped[str]
    attempts: Mapped[int]
    total: Mapped[int]
    dataset_version: Mapped[str | None] = mapped_column(index=True)
    created: Mapped[str] = mapped_column(index=True)
    ended: Mapped[str | None]
    current: Mapped[dict[str, JsonValue] | None] = mapped_column(JSON)
    driver_exit: Mapped[int | None]
    error: Mapped[str | None]
    summary: Mapped[Metric] = relationship(cascade="all, delete-orphan", lazy="joined")
    items: Mapped[list[Attempt]] = relationship(cascade="all, delete-orphan", order_by="Attempt.position")


class Metric(Base):
    __tablename__ = "experiment_metrics"
    experiment_id: Mapped[int] = mapped_column(ForeignKey("experiments.id"), primary_key=True)
    total: Mapped[int]
    n: Mapped[int]
    excluded: Mapped[int]
    unknown: Mapped[int]
    wins: Mapped[int]
    e2e: Mapped[float | None]
    localization: Mapped[float | None]
    diagnosis: Mapped[float | None]
    mitigation: Mapped[float | None]
    tokens: Mapped[int | None] = mapped_column(BigInteger)
    avg_tokens: Mapped[float | None]
    coverage: Mapped[dict[str, JsonValue]] = mapped_column(JSON)


class Attempt(Base):
    __tablename__ = "attempts"
    experiment_id: Mapped[int] = mapped_column(ForeignKey("experiments.id"), primary_key=True)
    problem: Mapped[str] = mapped_column(primary_key=True)
    attempt: Mapped[int] = mapped_column(primary_key=True)
    position: Mapped[int]
    status: Mapped[str]
    success: Mapped[bool | None]
    diagnosis: Mapped[bool | None]
    mitigation: Mapped[bool | None]
    localization: Mapped[float | None]
    accuracy: Mapped[float | None]
    tokens: Mapped[int | None] = mapped_column(BigInteger)
    ttl: Mapped[float | None]
    ttm: Mapped[float | None]
    submission: Mapped[str]
    reason: Mapped[str]
    phases: Mapped[list[dict[str, JsonValue]]] = mapped_column(JSON)


class Prediction(Entity):
    """Short-lived request to the stand process. Never used as a benchmark attempt."""

    __tablename__ = "predictions"
    configuration: Mapped[dict[str, JsonValue] | None] = mapped_column(JSON)
    __table_args__ = (UniqueConstraint("owner", "request_key"),)
    owner: Mapped[int] = mapped_column(ForeignKey("users.id"))
    request_key: Mapped[str]
    request_hash: Mapped[str]
    version: Mapped[int] = mapped_column(ForeignKey("agent_versions.id"))
    state: Mapped[str]
    deadline: Mapped[float]
    message: Mapped[str | None]
    reply: Mapped[str | None]
    tokens: Mapped[int | None]


MODELS = {
    "agents": Agent,
    "versions": Version,
    "stands": Stand,
    "templates": Template,
    "jobs": Job,
    "runs": Experiment,
}
PLAN = ("stand", "engine", "name", "target", "purpose", "attempts", "total", "dataset_version")


def db_url():
    if os.getenv("DATABASE_URL"):
        return os.environ["DATABASE_URL"]
    return URL.create(
        "postgresql+psycopg",
        username="research",
        password=os.environ["POSTGRES_PASSWORD"],
        host=os.getenv("DB_HOST", "127.0.0.1"),
        port=int(os.getenv("DB_PORT", "55432")),
        database="research",
    )


class Database:
    def __init__(self, url=None):
        self.engine = create_engine(url or db_url(), pool_pre_ping=True, hide_parameters=True)
        if self.engine.dialect.name == "sqlite":

            @event.listens_for(self.engine, "connect")
            def enable_foreign_keys(connection, _):
                connection.execute("PRAGMA foreign_keys=ON")

    @contextmanager
    def session(self, write=True):
        with Session(self.engine, expire_on_commit=False) as db, db.begin():
            if write:
                # Single short critical section for enqueue/claim, version numbering and stop.
                # No model call or subprocess is allowed inside a transaction.
                if self.engine.dialect.name == "postgresql":
                    db.execute(text("SELECT pg_advisory_xact_lock(76203031)"))
                else:
                    db.execute(text("BEGIN IMMEDIATE"))
            yield db


def values(row, *skip):
    return {
        col.name: deepcopy(getattr(row, col.name)) for col in row.__table__.columns if col.name not in skip
    }


def record(row, details=True):
    data = values(row, "request_key", "request_hash")
    if isinstance(row, Experiment):
        data["plan"] = {key: data.pop(key) for key in PLAN}
        data["summary"] = values(row.summary, "experiment_id")
        if details:
            data["items"] = [values(item, "experiment_id", "position") for item in row.items]
    return data


def one(db, table, key):
    if type(key) is not int or not 1 <= key < 2**53:
        raise Problem("Некорректный ID", 422)
    row = db.get(MODELS[table], key)
    if row is None:
        raise Problem("Запись не найдена", 404)
    return record(row)


def all_rows(db, table):
    model = MODELS[table]
    return [record(row, False) for row in db.scalars(select(model).order_by(model.id.desc()))]


def save(db, table, data):
    model = MODELS[table]
    row = db.get(model, data["id"]) if data.get("id") else None
    if row is None:
        row = model()
        db.add(row)
    attrs = deepcopy(data)
    if table == "runs":
        attrs.update(attrs.pop("plan"))
        summary = attrs.pop("summary")
        if row.summary is None:
            row.summary = Metric()
        for key, value in summary.items():
            setattr(row.summary, key, value)
        if "items" in attrs:
            existing = {(i.problem, i.attempt): i for i in row.items}
            items = []
            for index, item in enumerate(attrs.pop("items")):
                obj = existing.get((item["problem"], item["attempt"]), Attempt())
                obj.position = index
                for key, value in item.items():
                    setattr(obj, key, value)
                items.append(obj)
            row.items = items
    for key, value in attrs.items():
        if key not in model.__table__.columns:
            raise ValueError(f"Unknown column {table}.{key}")
        setattr(row, key, value)
    db.flush()
    data["id"] = row.id
    return data


class HttpCall(Base):
    __tablename__ = "http_calls"

    id: Mapped[int] = mapped_column(primary_key=True)
    method: Mapped[str]
    route: Mapped[str]
    status: Mapped[int]
    elapsed_ms: Mapped[float]
