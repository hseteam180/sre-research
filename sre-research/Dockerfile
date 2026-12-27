FROM docker.io/library/python:3.11-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir --disable-pip-version-check -r requirements.txt \
    && useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin research
COPY providers/ ./providers/
COPY configuration.py alembic.ini auth.py database.py http_history.py inference.py manage.py metrics.py research.py schemas.py server.py studio.py workspace.py ./
COPY migrations/ ./migrations/
COPY studio/ ./studio/
USER research
EXPOSE 8000
CMD ["sh", "-ec", "alembic upgrade head && exec uvicorn studio:create_app --factory --host 0.0.0.0 --port 8000 --no-access-log"]
