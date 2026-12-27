# SRE Research

Приложение для сравнения SRE-агентов на сценариях SREGym. В интерфейсе можно
создавать версии агентов, запускать эксперименты и оптимизировать системный
промпт по результатам попыток. Основная метрика — End-to-End Success Rate.

## Быстрый старт

Для локального запуска нужны Docker Compose v2 и Python 3.11+.

```bash
cd sre-research
python3 init_config.py
docker compose up --build --wait
docker compose exec api python manage.py user admin admin
```

Откройте [интерфейс](http://127.0.0.1:8000/). Для запуска бенчмарков
подключите Worker и Runner по инструкциям ниже.

- [Настройки, авторизация, API и тесты](sre-research/README.md)
- [Подключение SREGym](sre-research/docs/runner.md)
- [Миграция и восстановление истории](sre-research/docs/fastapi-migration.md)
- [Оптимизация промптов](sre-research/optimizers/README.md)

Ключи AI Studio, параметры SSH, выгрузки прогонов и резервные копии
хранятся у оператора. В репозитории есть шаблон конфигурации
[.env.example](sre-research/.env.example) и стартовые промпты.
