"""A single model turn, isolated from tools and experimental metrics."""

import json
import time

from sqlalchemy import delete, select

import configuration
from database import Prediction, Problem, one
from metrics import digest
from workspace import worker_online


def submit(database, owner, key, request):
    if not request.confirm:
        raise Problem("Подтвердите расход токенов AI Studio")
    fingerprint = digest(request.model_dump_json())
    with database.session() as db:
        row = db.scalar(select(Prediction).filter_by(owner=owner, request_key=key))
        if row:
            if row.request_hash != fingerprint:
                raise Problem("Повторный ключ с другим запросом", 409)
            return row.id
        one(db, "versions", request.version_id)
        if not worker_online(db):
            raise Problem("Исполнитель недоступен", 503)
        if db.scalar(
            select(Prediction.id).where(
                Prediction.state.in_(["queued", "running"]), Prediction.deadline > time.time()
            )
        ):
            raise Problem("Дождитесь окончания предыдущего вызова", 409)
        message = json.dumps(
            {"incident": request.incident, "observations": request.observations}, ensure_ascii=False
        )
        row = Prediction(
            owner=owner,
            request_key=key,
            request_hash=fingerprint,
            version=request.version_id,
            configuration=configuration.pin(db, request.settings_revision),
            state="queued",
            deadline=time.time() + 90,
            message=message,
        )
        db.add(row)
        db.flush()
        return row.id


def result(database, key):
    # Short transactions. The worker must be able to publish while the API waits.
    until = time.monotonic() + 92
    while time.monotonic() < until:
        with database.session(False) as db:
            row = db.get(Prediction, key)
            if row and row.state == "done":
                return {"version_id": row.version, "response": row.reply, "tokens": row.tokens}
            if not row or row.deadline < time.time() or row.state == "failed":
                break
        time.sleep(0.35)
    raise Problem("Ответ AI Studio не получен. Перед повтором проверьте состояние исполнителя", 503)


def predict(version, message, config=None):
    # Imported only by the stand worker. The API container never receives AI Studio credentials.
    from pathlib import Path
    from urllib.parse import urlsplit

    import httpx
    from dotenv import dotenv_values

    from providers.yandex import resolve

    settings = resolve(config) if config else dotenv_values(Path.home() / ".env", interpolate=False)
    endpoint = urlsplit(settings["BASE_URL"].strip().rstrip("/"))
    if (
        endpoint.scheme != "https"
        or endpoint.hostname not in ("ai.api.cloud.yandex.net", "llm.api.cloud.yandex.net")
        or endpoint.username
        or endpoint.password
        or endpoint.port not in (443, None)
        or endpoint.query
        or endpoint.fragment
        or not settings["API_KEY"]
        or not settings["PROJECT"]
    ):
        raise ValueError("Invalid AI Studio configuration")
    url = endpoint.geturl().removesuffix("/chat/completions") + "/chat/completions"
    payload = {
        "model": "gpt://" + settings["PROJECT"] + "/" + version["model"],
        "temperature": version["temperature"],
        "max_tokens": version["max_tokens"],
        "messages": [{"role": "system", "content": version["prompt"]}, {"role": "user", "content": message}],
    }
    headers = {"Authorization": "Api-Key " + settings["API_KEY"], "OpenAI-Project": settings["PROJECT"]}
    response = httpx.post(
        url,
        json=payload,
        headers=headers,
        timeout=min(60, config["request_timeout"]) if config else 60,
        follow_redirects=False,
    )
    response.raise_for_status()
    data = response.json()
    answer = data["choices"][0]["message"]["content"].strip()
    if not answer or settings["API_KEY"] in answer or settings["PROJECT"] in answer:
        raise ValueError("Invalid response")
    return answer, (data.get("usage") or {}).get("total_tokens")


def work_once(database):
    with database.session() as db:
        db.execute(delete(Prediction).where(Prediction.deadline < time.time() - 86400))
        row = db.scalar(select(Prediction).filter_by(state="queued").order_by(Prediction.id))
        if not row:
            return False
        key, message = row.id, row.message
        row.message = None
        if row.deadline < time.time() + 65:
            row.state = "failed"
            return False
        row.state = "running"
        version = one(db, "versions", row.version)
        config = (row.configuration or {}).get("values")
    try:
        answer, tokens = predict(version, message, config)
    except Exception:
        # Never pass provider exceptions, request bodies or headers back to the client.
        answer, tokens = None, None
    with database.session() as db:
        row = db.get(Prediction, key)
        row.state = "done" if answer else "failed"
        row.reply, row.tokens = answer, tokens
    return True
