"""Operator commands. An import never starts the worker or resubmits historical jobs."""

import argparse
import getpass
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import func, select, text

import schemas as s
from auth import ROLES, set_user
from database import MODELS, Database, one, save
from metrics import digest, summarize
from workspace import ACTIVE

IMPORT_ORDER = ("agents", "templates", "stands", "versions", "jobs", "runs")
CONTRACT = {
    "agents": s.Agent,
    "templates": s.Template,
    "stands": s.Stand,
    "versions": s.Version,
    "jobs": s.Job,
    "runs": s.Run,
}


def import_workspace(database, path, *, check_only=False, preview=False):
    if preview and (database.engine.url.database != "preview" or os.getenv("RESEARCH_PREVIEW") != "1"):
        raise ValueError("Активную серию можно отобразить только в изолированной копии")
    """Read an immutable operator snapshot. Validate in the destination transaction before committing."""
    totals = {}
    uri = Path(path).resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as source, database.session() as db:
        source.execute("BEGIN")
        if source.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("Исходный файл SQLite повреждён")
        if any(db.scalar(select(func.count()).select_from(cls)) for cls in MODELS.values()):
            raise ValueError("Требуется пустая база экспериментов. Пользователи могут существовать.")
        for table in IMPORT_ORDER:
            totals[table] = 0
            for key, raw in source.execute(f"SELECT id,data FROM {table} ORDER BY id"):
                row = dict(json.loads(raw), id=key)
                if row.get("state") in ACTIVE and not preview:
                    raise ValueError(f"{table} #{key} ещё активно. Дождитесь окончания и повторите экспорт.")
                if table in ("versions", "templates"):
                    body = row["prompt"] if table == "versions" else row["text"]
                    if digest(body) != row["sha"]:
                        raise ValueError(f"Контрольная сумма {table} #{key} не совпадает")
                if table == "runs":
                    if summarize(row["items"]) != row["summary"]:
                        raise ValueError(f"Расхождение метрик прогона #{key}")
                    for item in row["items"]:
                        s.Attempt.model_validate(item)
                CONTRACT[table].model_validate(row)
                save(db, table, row)
                verified = one(db, table, key)
                if any(
                    verified.get(k) != v
                    for k, v in row.items()
                    if k not in ("plan", "request_hash", "request_key")
                ):
                    raise ValueError(f"Не все поля {table} #{key} перенесены")
                if row.get("plan") and any(verified["plan"].get(k) != v for k, v in row["plan"].items()):
                    raise ValueError(f"Не перенесён план {table} #{key}")
                totals[table] += 1
        for job in db.scalars(select(MODELS["jobs"])):
            if job.run and one(db, "runs", job.run)["job"] != job.id:
                raise ValueError(f"Некорректная связь задания #{job.id}")
            for key in job.candidates:
                one(db, "versions", key)
            for key in job.sources or []:
                one(db, "runs", key)
        if check_only:
            db.rollback()
        elif database.engine.dialect.name == "postgresql":
            for cls in MODELS.values():
                name = cls.__tablename__
                db.execute(
                    text(
                        f"SELECT setval(pg_get_serial_sequence('{name}', 'id'), "
                        f"COALESCE(MAX(id), 1), MAX(id) IS NOT NULL) FROM {name}"
                    )
                )
    return totals


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("bootstrap")
    user = commands.add_parser("user", help="Создать пользователя или сменить пароль и роль")
    user.add_argument("username")
    user.add_argument("role", choices=ROLES)
    migration = commands.add_parser("import-sqlite")
    migration.add_argument("path", type=Path)
    migration.add_argument("--env-file", type=Path, help="Окружение PostgreSQL на хосте исполнителя")
    migration.add_argument("--check-only", action="store_true")
    args = parser.parse_args()
    if args.action == "import-sqlite" and args.env_file:
        if os.getenv("DATABASE_URL"):
            raise SystemExit("Заданы DATABASE_URL и --env-file. Оставьте только один источник.")
        if not load_dotenv(args.env_file.resolve(strict=True), interpolate=False, override=True):
            raise SystemExit("Не удалось загрузить параметры БД")
    database = Database()
    if args.action == "bootstrap":
        set_user(
            database, os.environ["ADMIN_USERNAME"], os.environ["ADMIN_PASSWORD"], "admin", create_only=True
        )
    elif args.action == "user":
        password = getpass.getpass("Пароль (12–256 символов): ")
        if password != getpass.getpass("Повторите пароль: "):
            raise SystemExit("Пароли не совпадают")
        set_user(database, args.username, password, args.role)
    else:
        try:
            print(json.dumps(import_workspace(database, args.path, check_only=args.check_only)))
        except Exception as exc:
            if type(exc) is ValueError:
                raise SystemExit(str(exc)) from None
            raise SystemExit(
                "Импорт отменён. Проверьте формат исходной базы и доступность PostgreSQL. "
                + type(exc).__name__
            ) from None


if __name__ == "__main__":
    main()
