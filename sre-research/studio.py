"""FastAPI entry point. Start with uvicorn studio:create_app --factory."""

import logging
import os
from collections.abc import Iterator
from pathlib import Path
from time import perf_counter
from typing import Annotated, Any

from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi import Depends, FastAPI, Header, Query, Request, Response
from fastapi.exceptions import RequestValidationError, ResponseValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import TypeAdapter
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteError
from starlette.middleware.trustedhost import TrustedHostMiddleware

import configuration
import http_history
import inference
import research
import schemas as s
from auth import Auth, require
from database import Archive, Database, Experiment, Problem, User, all_rows, one
from workspace import Workspace, now, worker_online

WEB = Path(__file__).resolve().parent / "studio"
STATIC = {"settings.js", "ui.js", "ui.css", "mark.svg"}
Key = Annotated[
    str,
    Header(
        alias="Idempotency-Key",
        min_length=8,
        max_length=100,
        pattern=r"^[a-zA-Z0-9._:-]+$",
        examples=["experiment-20261227-0001"],
        description="Уникальный ключ подтверждения. Повторите тот же ключ при сбое связи.",
    ),
]
READ = require("viewer")
WRITE = require("researcher")
ADMIN = require("admin")
ERRORS: dict[int | str, dict[str, Any]] = {
    code: {"model": s.ErrorResponse, "description": message}
    for code, message in (
        (400, "Недопустимая операция"),
        (401, "Требуется действующий JWT"),
        (403, "Недостаточно прав"),
        (404, "Запись не найдена"),
        (409, "Конфликт настроек или состояния"),
        (422, "Ошибка схемы"),
        (503, "Зависимость недоступна"),
    )
}


def error(code, message, issues=None):
    headers = {"WWW-Authenticate": "Bearer"} if code == 401 else {}
    return JSONResponse(
        s.ErrorResponse(error=message, issues=issues or []).model_dump(), code, headers=headers
    )


def create_app(database: Database | None = None, secret: str | None = None) -> FastAPI:
    database = database or Database()
    workspace = Workspace(database)
    head = ScriptDirectory.from_config(Config(str(WEB.parent / "alembic.ini"))).get_current_head()
    app = FastAPI(
        title="SRE Research",
        version="1.0",
        redoc_url=None,
        description="Влияние промпта и workflow на диагностику и устранение инцидентов. "
        "Получите JWT в POST /auth/token и вставьте access_token в Authorize. "
        "Запуск, оптимизация и /forward расходуют токены AI Studio. "
        "Доступ на чтение имеют участники одной исследовательской команды.",
        responses=ERRORS,
        swagger_ui_parameters={"persistAuthorization": False},
    )
    app.state.auth = Auth(database, secret or os.environ["JWT_SECRET"])
    hosts = os.getenv("ALLOWED_HOSTS", "127.0.0.1,localhost").split(",")
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[h.strip() for h in hosts], www_redirect=False)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.method in {"POST", "DELETE"}:
            gate = os.getenv("RESEARCH_WRITE_GATE")
            if (
                os.getenv("RESEARCH_PREVIEW") == "1" or (gate and not Path(gate).is_file())
            ) and request.url.path != "/auth/token":
                return error(403, "Предварительный просмотр. Изменения отключены до переноса истории.")
            origin = request.headers.get("origin")
            if origin and origin != f"{request.url.scheme}://{request.url.netloc}":
                return error(403, "Недопустимый источник")
            if request.headers.get("sec-fetch-site") not in (None, "none", "same-origin"):
                return error(403, "Недопустимый источник")
            length = request.headers.get("content-length", "0")
            if (
                not length.isdecimal()
                or len(length) > 8
                or int(length) > 262144
                or "transfer-encoding" in request.headers
            ):
                return error(413, "Слишком большой запрос")
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        if not request.url.path.startswith("/docs"):
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'; object-src 'none'"
            )
        return response

    @app.middleware("http")
    async def measure(request: Request, call_next):
        if request.url.path.rstrip("/") in {"/history", "/stats", "/health", "/healthz"}:
            return await call_next(request)
        start = perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            elapsed = (perf_counter() - start) * 1000
            route = getattr(request.scope.get("route"), "path", "<unknown>")
            await run_in_threadpool(http_history.record, database, request.method, route, status, elapsed)

    def read_session() -> Iterator[Session]:
        with database.session(False) as db:
            yield db

    def write_session() -> Iterator[Session]:
        with database.session() as db:
            yield db

    ReadSession = Annotated[Session, Depends(read_session, scope="function")]
    write_db = Depends(write_session, scope="function")

    @app.get("/stats", tags=["Сервис"])
    def stats(db: ReadSession, user: User = READ) -> s.HttpStats:
        return http_history.summary(db)

    @app.delete("/history", tags=["Сервис"], summary="Очистить только журнал HTTP-вызовов")
    def clear_history(user: User = ADMIN, db: Session = write_db) -> s.HistoryDeleted:
        return http_history.clear(db)

    @app.exception_handler(Problem)
    async def handled(request, exc):
        return error(exc.status, str(exc))

    @app.exception_handler(StarletteError)
    async def http_error(request, exc):
        return error(exc.status_code, str(exc.detail))

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        issues = [s.Issue(field=".".join(map(str, item["loc"])), reason=item["msg"]) for item in exc.errors()]
        return error(422, "Проверьте параметры запроса", issues)

    @app.exception_handler(ResponseValidationError)
    async def invalid_response(request, exc):
        logging.getLogger(__name__).error("Response failed validation at %s", request.scope["route"].path)
        return error(500, "Ошибка формата данных сервиса")

    @app.exception_handler(SQLAlchemyError)
    async def database_error(request, exc):
        logging.getLogger(__name__).error("Database error: %s", type(exc).__name__)
        if isinstance(exc, IntegrityError):
            return error(409, "Запись конфликтует с существующими данными")
        return error(503, "База данных недоступна")

    @app.get("/", include_in_schema=False)
    def home():
        return FileResponse(WEB / "index.html")

    @app.get("/info", tags=["Сервис"], summary="Задача исследования и модель")
    def info(db: ReadSession) -> s.ServiceInfo:
        model = configuration.current(db)["values"]["agent_model"]
        return s.ServiceInfo(
            service="SRE Research",
            model=model,
            methods=["prompt", "workflow"],
            research="Сравнение версий SRE-агентов на инцидентах SREGym",
            metric="End-to-End Success Rate — доля попыток с успешной диагностикой и исправлением",
        )

    @app.get("/healthz", include_in_schema=False)
    @app.get(
        "/health",
        tags=["Сервис"],
        summary="Готовность БД и доступность исполнителя",
        responses={503: {"model": s.Health, "description": "База данных или схема не готовы"}},
    )
    def health(response: Response) -> s.Health:
        try:
            with database.session(False) as db:
                ready = db.scalar(text("SELECT version_num FROM alembic_version")) == head
                db.execute(select(Experiment.id).limit(1))
                online = worker_online(db)
        except SQLAlchemyError:
            ready, online = False, False
        if not ready:
            response.status_code = 503
        return s.Health(ready=ready, worker_online=online)

    @app.post(
        "/auth/token",
        tags=["Вход"],
        summary="Получить JWT на один час",
        responses={429: {"model": s.ErrorResponse}},
    )
    def login(data: s.Login, request: Request) -> s.Token:
        return app.state.auth.login(data, request.client.host if request.client else "local")

    @app.get("/api/state", tags=["Интерфейс"], summary="Навигация без подробностей попыток")
    def state(user: User = READ) -> s.Snapshot:
        return workspace.state()

    @app.get("/agents", tags=["Агенты"])
    def agents(db: ReadSession, user: User = READ) -> list[s.Agent]:
        return all_rows(db, "agents")

    @app.post("/agents", tags=["Агенты"], status_code=201, summary="Создать агента и версию v0")
    def add_agent(body: s.NewAgent, user: User = WRITE) -> s.Agent:
        return workspace.action("agents", body.model_dump())

    @app.get("/agents/{id}/versions", tags=["Агенты"])
    def versions(db: ReadSession, id: int, user: User = READ) -> list[s.Version]:
        one(db, "agents", id)
        return [v for v in workspace.state()["versions"] if v["agent"] == id]

    @app.get("/versions/{id}", tags=["Агенты"])
    def version(db: ReadSession, id: int, user: User = READ) -> s.Version:
        return one(db, "versions", id)

    @app.post("/versions", tags=["Агенты"], status_code=201, summary="Создать версию на основе родительской")
    def add_version(body: s.NewVersion, user: User = WRITE) -> s.Version:
        return workspace.action("versions", body.model_dump())

    @app.get("/archives/{key}/attempts", tags=["Исследование"], summary="Оценки из архивного каталога")
    def archive_items(db: ReadSession, key: str, user: User = READ) -> list[s.Attempt]:
        row = db.get(Archive, key)
        if row is None:
            raise Problem("Архив не найден", 404)
        items = one(db, "runs", row.experiment)["items"] if row.experiment else row.content.get("items", [])
        return TypeAdapter(list[s.Attempt]).validate_python(items)

    @app.get("/settings", tags=["Настройки"])
    def settings(db: ReadSession, user: User = READ):
        return configuration.current(db)

    @app.post("/settings", tags=["Настройки"])
    def save_settings(body: configuration.EditSettings, user: User = ADMIN, db: Session = write_db):
        return configuration.update(db, body, now())

    @app.get("/stands", tags=["Настройки"])
    def stands(db: ReadSession, user: User = READ) -> list[s.Stand]:
        return all_rows(db, "stands")

    @app.post("/stands", tags=["Настройки"], summary="Сохранить настройки зарегистрированного стенда")
    def edit_stand(body: s.StandInput, user: User = ADMIN) -> s.Stand:
        return workspace.action("stands", body.model_dump())

    @app.get("/optimizer-templates", tags=["Настройки"])
    def templates(db: ReadSession, user: User = READ) -> list[s.Template]:
        return all_rows(db, "templates")

    @app.post("/optimizer-templates", tags=["Настройки"], status_code=201)
    def edit_template(body: s.TemplateInput, user: User = ADMIN) -> s.Template:
        return workspace.action("templates", body.model_dump())

    @app.get("/experiments", tags=["Исследование"], summary="Прогоны, планы, версии наборов и результаты")
    def experiments(
        db: ReadSession,
        agent_id: int | None = None,
        version_id: int | None = None,
        stand_id: int | None = None,
        target: str | None = None,
        dataset_version: str | None = None,
        purpose: s.Purpose | None = None,
        status: s.State | None = None,
        limit: int = Query(50, ge=1, le=200),
        offset: int = Query(0, ge=0),
        user: User = READ,
    ) -> s.ExperimentPage:
        return research.experiments(
            db,
            limit,
            offset,
            agent=agent_id,
            version=version_id,
            stand=stand_id,
            target=target,
            dataset_version=dataset_version,
            purpose=purpose,
            state=status,
        )

    @app.get("/experiments/{id}", tags=["Исследование"])
    def experiment(db: ReadSession, id: int, user: User = READ) -> s.Experiment:
        return research.describe(db, one(db, "runs", id))

    @app.get("/experiments/{id}/attempts", tags=["Исследование"])
    def attempts(id: int, problem: str | None = None, user: User = READ) -> list[s.Attempt]:
        return [item for item in workspace.run(id)["items"] if not problem or item["problem"] == problem]

    @app.get("/experiments/{id}/metrics", tags=["Исследование"], summary="Итоговые и посценарные метрики")
    def metrics(id: int, user: User = READ) -> s.Metrics:
        return research.metrics(workspace.run(id))

    @app.get("/models/compare", tags=["Исследование"], summary="Сравнить прогоны с первым в списке")
    def compare(
        db: ReadSession,
        experiment_ids: Annotated[list[int], Query(min_length=2, max_length=20)],
        strict: bool = True,
        user: User = READ,
    ) -> s.Comparison:
        """Повторите experiment_ids для каждого прогона. При strict=false несовместимые прогоны
        показаны рядом без вычисления разности. Пропущенный расход не приравнивается к нулю."""
        return research.compare(db, experiment_ids, strict)

    @app.post("/experiments", tags=["Запуск"], status_code=201, summary="Подтвердить реальный запуск SREGym")
    def launch(
        db: ReadSession, body: s.ExperimentCreate, response: Response, key: Key, user: User = WRITE
    ) -> s.Experiment:
        """Один цикл создаёт один прогон. Для автоматической серии закрепите template_id.
        Повтор того же Idempotency-Key возвращает исходный прогон без повторного запуска."""
        plan = body.model_dump(exclude={"version_id", "stand_id", "template_id"})
        plan.update(version=body.version_id, stand=body.stand_id, template=body.template_id)
        job = workspace.action("launch", plan, owner=user.id, request_key=key)
        first = db.scalars(select(Experiment).filter_by(job=job["id"], cycle=1)).one()
        response.headers["Location"] = f"/experiments/{first.id}"
        return research.describe(db, one(db, "runs", first.id))

    @app.post(
        "/optimizations", tags=["Запуск"], status_code=201, summary="Создать кандидата по выбранным трейсам"
    )
    def optimize(body: s.OptimizationCreate, key: Key, user: User = WRITE) -> s.Job:
        request = dict(
            version=body.version_id,
            template=body.template_id,
            method=body.method,
            confirm=body.confirm,
            runs=body.runs,
            settings_revision=body.settings_revision,
        )
        return workspace.action("optimize", request, owner=user.id, request_key=key)

    @app.get("/jobs", tags=["Задания"])
    def jobs(db: ReadSession, user: User = READ) -> list[s.Job]:
        return all_rows(db, "jobs")

    @app.get("/jobs/{id}", tags=["Задания"])
    def job(db: ReadSession, id: int, user: User = READ) -> s.Job:
        return one(db, "jobs", id)

    @app.post("/jobs/{id}/stop", tags=["Задания"], summary="Остановить серию после текущей операции")
    def stop(id: int, user: User = WRITE) -> s.Job:
        return workspace.action("stop", {"job": id}, owner=user.id, admin=user.role == "admin")

    @app.post("/forward", tags=["Запуск"], summary="Получить один ответ модели без выполнения команд")
    def forward(body: s.ForwardCreate, key: Key, user: User = WRITE) -> s.ForwardResult:
        """Отправляет описание инцидента в AI Studio. Не передавайте секреты. Не изменяет E2E."""
        prediction = inference.submit(database, user.id, key, body)
        return inference.result(database, prediction)

    @app.get("/{asset}", include_in_schema=False)
    def asset(asset: str):
        if asset not in STATIC:
            raise Problem("Страница не найдена", 404)
        return FileResponse(WEB / asset)

    return app
