"""Create independent Compose and worker environment files without printing secrets."""

import os
import secrets
from pathlib import Path


def main():
    directory = Path(__file__).resolve().parent
    api, worker = directory / ".env", directory / ".env.worker"
    if any(p.exists() or p.is_symlink() for p in (api, worker)):
        raise SystemExit("Конфигурация уже существует. Существующие файлы сохранены.")
    os.umask(0o077)
    common = f"POSTGRES_PASSWORD={secrets.token_urlsafe(36)}\nDB_PORT=55432\n"
    with api.open("x") as file:
        file.write(
            common + f"JWT_SECRET={secrets.token_urlsafe(48)}\n"
            "API_PORT=8000\nALLOWED_HOSTS=127.0.0.1,localhost\n"
        )
    with worker.open("x") as file:
        file.write(common + "DB_HOST=127.0.0.1\n")
    print("Созданы .env и .env.worker с правами 0600. Создайте первого администратора после старта API.")


if __name__ == "__main__":
    main()
